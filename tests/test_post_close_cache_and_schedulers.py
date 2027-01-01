"""Unit 1-3 回归护栏：盘后调度幂等止血、SingleFlight/盘后冻结缓存、无效外部探测消除。"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
import sqlite3
import sys
import threading
import time
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import cache_utils
import db
import decision_engine
import etf_share_review as esr
import hot_money
import linkage_fund_radar as lfr
import market_verdict
import radar_ledger
import sector_alias
import sector_history
import signal_screener
import stocks_api
import tushare_client as tc


SH_TZ = ZoneInfo("Asia/Shanghai")


# ---------------- cache_utils: SingleFlight & post_close_ttl ----------------

def test_singleflight_coalesces_concurrent_calls_and_propagates_errors():
    sf = cache_utils.SingleFlight()
    gate = threading.Event()
    calls = 0

    def compute():
        nonlocal calls
        calls += 1
        gate.wait(timeout=2.0)
        return {"v": calls}

    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [pool.submit(sf.do, "k1", compute) for _ in range(4)]
        time.sleep(0.05)
        gate.set()
        results = [f.result(timeout=3.0) for f in futs]

    assert calls == 1
    assert results == [{"v": 1}] * 4

    # 异常正确传播且不阻塞下一次重试
    err_calls = 0

    def boom():
        nonlocal err_calls
        err_calls += 1
        time.sleep(0.03)
        raise RuntimeError("upstream down")

    with ThreadPoolExecutor(max_workers=3) as pool:
        futs = [pool.submit(sf.do, "k_err", boom) for _ in range(3)]
        errors = []
        for f in futs:
            with pytest.raises(RuntimeError, match="upstream down"):
                f.result(timeout=3.0)
            errors.append(True)
    assert err_calls == 1
    assert len(errors) == 3
    assert sf.do("k_err", lambda: "recovered") == "recovered"


def test_post_close_ttl_respects_session_and_archive_ready():
    intraday = datetime(2026, 12, 22, 14, 30, tzinfo=SH_TZ)
    post_close = datetime(2026, 12, 22, 23, 20, tzinfo=SH_TZ)

    # 盘中当日 → 短 TTL
    assert cache_utils.post_close_ttl("2026-12-22", live_ttl=120, archive_ready=True, now=intraday) == 120.0
    # 盘后当日但归档未就绪 → 短 TTL（负向：防锁死旧态）
    assert cache_utils.post_close_ttl("2026-12-22", live_ttl=120, archive_ready=False, now=post_close) == 120.0
    # 盘后当日且归档就绪 → 冻结长 TTL
    assert cache_utils.post_close_ttl("2026-12-22", live_ttl=120, archive_ready=True, now=post_close) == 6 * 3600.0
    # 历史日且归档就绪（即使盘中时刻）→ 冻结长 TTL
    assert cache_utils.post_close_ttl("20261221", live_ttl=120, archive_ready=True, now=intraday) == 6 * 3600.0
    # 历史日归档未就绪 → 短 TTL
    assert cache_utils.post_close_ttl("2026-12-21", live_ttl=120, archive_ready=False, now=post_close) == 120.0


# ---------------- Unit 1: 后台死循环收敛 ----------------

def test_hot_money_frame_to_bar_map_handles_missing_cols_and_nans():
    df = pd.DataFrame({
        "ts_code": ["000001.SZ", "600519.SH"],
        "open": [10.0, float("nan")],
        "pct_chg": [5.2, -1.3],
        "close": [10.5, 1500.0],
    })
    bars = hot_money._frame_to_bar_map(df)
    assert bars["000001.SZ"] == {
        "open": 10.0, "pre_close": None, "pct_chg": 5.2,
        "close": 10.5, "high": None, "low": None,
    }
    assert bars["600519.SH"]["open"] is None
    assert bars["600519.SH"]["pct_chg"] == -1.3


def test_hot_money_evaluate_pending_returns_converges_and_skips_unfillable_bj(tmp_path, monkeypatch):
    db_file = tmp_path / "lhb_eval.db"
    monkeypatch.setattr(db, "DB_PATH", str(db_file))
    db.init_db()
    hot_money._ensure_tables()
    hot_money._eval_exhausted_dates.clear()

    with db.get_conn() as conn:
        # 2026-12-10 同时包含正常票 000001.SZ 与永远缺日K的北交所票 920981.BJ
        for code in ("000001.SZ", "920981.BJ"):
            conn.execute(
                """INSERT INTO dragon_tiger_records
                   (trade_date, ts_code, stock_name, industry, seat, period, buy_yi, sell_yi, net_yi)
                   VALUES ('2026-12-10', ?, '测试', '科技', '拉萨', '当日榜', 1.0, 0.2, 0.8)""",
                (code,),
            )
            conn.execute(
                """INSERT INTO dragon_tiger_stocks (trade_date, ts_code, name, close, pct_chg)
                   VALUES ('2026-12-10', ?, '测试', 10.0, 10.0)""",
                (code,),
            )
        conn.commit()

    frame_calls = []

    def fake_daily(compact: str) -> pd.DataFrame:
        frame_calls.append(compact)
        return pd.DataFrame([{
            "ts_code": "000001.SZ", "open": 10.2, "pre_close": 10.0,
            "pct_chg": 3.0, "close": 10.3, "high": 10.5, "low": 10.1,
        }])

    open_days = ["20261210", "20261211", "20261212", "20261215"]
    with patch.object(tc, "resolve_trade_date", return_value="20261215"), \
         patch.object(tc, "_recent_trade_dates", return_value=open_days), \
         patch.object(tc, "_get_stock_daily_frame", side_effect=fake_daily):
        first = hot_money.evaluate_pending_returns(max_dates=40)
        assert first == 1  # 仅更新 000001.SZ，不再把所有票计入
        calls_after_first = len(frame_calls)

        # 第 2 轮：000001.SZ 已填满，920981.BJ 无日K可填 → 返回 0 并标记该日穷尽
        second = hot_money.evaluate_pending_returns(max_dates=40)
        assert second == 0

        # 第 3 轮：命中 exhausted 缓存，连日K帧都不再拉取
        calls_before_third = len(frame_calls)
        third = hot_money.evaluate_pending_returns(max_dates=40)
        assert third == 0
        assert len(frame_calls) == calls_before_third
        assert calls_after_first == 3

        # 负向：残缺小帧（<4000股）只记当前 latest_iso 哨兵而非永久 '*'，
        # 新交易日推进（resolve_trade_date 变新）时会自动重试，不被限流空帧永久毒化
        assert any(k[1] == "2026-12-10" and k[2] == "2026-12-15" for k in hot_money._eval_exhausted_dates)
        assert not any(k[1] == "2026-12-10" and k[2] == "*" for k in hot_money._eval_exhausted_dates)

        # 负向：若该日被重新采集，exhausted 必须失效以允许重新评估
        hot_money._invalidate_eval_exhausted("2026-12-10")
        fourth = hot_money.evaluate_pending_returns(max_dates=40)
        assert fourth == 0
        assert len(frame_calls) == calls_before_third + 3


def test_decision_evaluate_verdict_signals_skips_unchanged_rewrites_and_preserves_court_contract(
    tmp_path, monkeypatch,
):
    db_file = tmp_path / "verdict_eval.db"
    monkeypatch.setattr(db, "DB_PATH", str(db_file))
    db.init_db()
    decision_engine._ensure_storage()

    with db.get_conn() as conn:
        # 两条信号：old 已有 5 个后续交易日但 T+3 起板块淡出断档；recent 仅走过 2 个后续交易日
        conn.execute(
            """INSERT INTO radar_signals
               (signal_date, ts_code, name, sector, signal_type, settled)
               VALUES ('2026-12-01', 'VERDICT:A', '板块A', '板块A', 'decision_verdict', 0),
                      ('2026-12-07', 'VERDICT:B', '板块B', '板块B', 'decision_verdict', 0)""",
        )
        # 板块A 只有 T+1(12-02) 与 T+2(12-03)，T+3(12-04) 断档；板块B 有 T+1(12-08) 与 T+2(12-09)
        conn.executemany(
            """INSERT INTO sector_decision_history (trade_date, sector, decision_state, sector_pct)
               VALUES (?, ?, 'mainline', ?)""",
            [
                ("2026-12-02", "板块A", 2.0),
                ("2026-12-03", "板块A", 1.0),
                ("2026-12-08", "板块B", 3.0),
                ("2026-12-09", "板块B", 1.5),
            ],
        )
        conn.commit()

    bench = {
        "2026-12-01": 4000.0, "2026-12-02": 4010.0, "2026-12-03": 4020.0,
        "2026-12-04": 4030.0, "2026-12-05": 4040.0, "2026-12-06": 4050.0,
        "2026-12-07": 4060.0, "2026-12-08": 4070.0, "2026-12-09": 4080.0,
    }
    with patch.object(radar_ledger, "_benchmark_by_date", return_value=bench):
        first = decision_engine.evaluate_verdict_signals(hold_days=5)
        assert first == 2

        with db.get_conn() as conn:
            rows = {
                r["sector"]: r["settled"]
                for r in conn.execute("SELECT sector, settled FROM radar_signals").fetchall()
            }
        # Wave 3 实证法庭硬契约：断档未满 5 日保持 settled=0，不混入满窗样本
        assert rows["板块A"] == 0
        assert rows["板块B"] == 0

        # 第 2 轮无新行情变化：跳过空写，返回 0（消除 539 条历史断档重复重写）
        second = decision_engine.evaluate_verdict_signals(hold_days=5)
        assert second == 0

        # 负向：次日（12-10）有新板块行情进来时，板块B 必须正常增量更新
        with db.get_conn() as conn:
            conn.execute(
                """INSERT INTO sector_decision_history (trade_date, sector, decision_state, sector_pct)
                   VALUES ('2026-12-10', '板块B', 'mainline', 2.0)""",
            )
            conn.commit()
        bench["2026-12-10"] = 4090.0
        third = decision_engine.evaluate_verdict_signals(hold_days=5)
        assert third == 1


# ---------------- Unit 2: SingleFlight + 盘后冻结 + 写入精准失效 ----------------

def test_etf_review_singleflight_and_archive_invalidation(tmp_path, monkeypatch):
    db_file = tmp_path / "etf_sf.db"
    monkeypatch.setattr(db, "DB_PATH", str(db_file))
    db.init_db()
    esr._review_cache.clear()
    esr._basic_cache = None

    with db.get_conn() as conn:
        esr.ensure_tables(conn)
        conn.executemany(
            "INSERT INTO etf_share_days VALUES (?,?,?,?,?)",
            [
                ("20261221", "ready", 1, None, "2026-12-21T23:00:00+08:00"),
                ("20261222", "ready", 1, None, "2026-12-22T23:00:00+08:00"),
            ],
        )
        conn.executemany(
            "INSERT INTO etf_share_daily VALUES (?,?,?,?,?)",
            [
                ("20261221", "510300.SH", 100000.0, 4.0, 1e9),
                ("20261222", "510300.SH", 110000.0, 4.1, 1.2e9),
            ],
        )
        conn.commit()

    basic_df = pd.DataFrame([{
        "ts_code": "510300.SH", "name": "沪深300ETF", "benchmark": "沪深300指数",
        "fund_type": "股票型", "list_date": "20120504",
    }])
    gate = threading.Event()
    sql_calls = 0
    orig_read_sql = esr.pd.read_sql_query

    def slow_read_sql(*args, **kwargs):
        nonlocal sql_calls
        sql_calls += 1
        gate.wait(timeout=2.0)
        return orig_read_sql(*args, **kwargs)

    with patch.object(esr, "_trade_days", return_value=["20261221", "20261222"]), \
         patch.object(esr, "_get_basic", return_value=basic_df), \
         patch.object(esr, "_sector_pct", return_value={}), \
         patch.object(esr.pd, "read_sql_query", side_effect=slow_read_sql):
        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(esr.build_review, "20261222") for _ in range(4)]
            time.sleep(0.05)
            gate.set()
            results = [f.result(timeout=5.0) for f in futs]

    assert sql_calls == 1
    assert all(r["trade_date"] == "20261222" for r in results)

    # 负向：新一日归档写入（archive_day）清空缓存后，必须立即反映新日期
    with patch.object(esr, "_fetch_share", return_value=pd.DataFrame(
        [{"ts_code": f"51{i:04d}.SH", "fd_share": 100000.0} for i in range(500)]
    )), patch.object(esr, "_fetch_daily", return_value=pd.DataFrame(
        [{"ts_code": f"51{i:04d}.SH", "close": 4.2, "amount": 1e8} for i in range(500)]
    )):
        esr.archive_day("20261223")
    assert esr._review_cache == {}


def test_linkage_radar_cache_invalidated_on_new_close_snapshot(tmp_path, monkeypatch):
    db_file = tmp_path / "linkage_inv.db"
    monkeypatch.setattr(db, "DB_PATH", str(db_file))
    db.init_db()
    lfr.invalidate_cache()
    lfr._CACHE["radar:2026-12-22"] = (time.time(), {"trade_date": "2026-12-22", "available": True})
    lfr._CACHE["radar:latest"] = (time.time(), {"trade_date": "2026-12-22", "available": True})

    snap = {
        "trade_date": "2026-12-22",
        "schema_version": 2,
        "status": "ready",
        "generated_at": "2026-12-22T15:01:00+08:00",
        "items": [{"sector": "半导体", "board_code": "BK1036", "pct_chg": 2.0, "today_net_yi": 10.0}],
    }
    changed = sector_history.persist_sector_close_snapshot(snap)
    assert changed is True
    assert "radar:2026-12-22" not in lfr._CACHE
    assert "radar:latest" not in lfr._CACHE


def test_decision_workbench_intraday_cache_does_not_freeze_post_close():
    decision_engine._workbench_cache.clear()
    # 模拟 14:55 盘中算出的缓存（captured_post_close=False），到 15:20 已超过 120s 必须失效重算
    decision_engine._workbench_cache["2026-12-22"] = (time.monotonic() - 180.0, {"items": [1]}, False)
    with patch.object(
        cache_utils, "post_close_ttl",
        wraps=cache_utils.post_close_ttl,
    ):
        # 23:20 盘后查看盘中缓存：archive_ready=False → TTL=120s → 180s 前的盘中缓存已过期
        assert decision_engine._workbench_cache_get("2026-12-22") is None

    # 模拟 15:20 盘后算出的缓存（captured_post_close=True），180s 后仍命中 6h 长缓存
    decision_engine._workbench_cache["2026-12-22"] = (time.monotonic() - 180.0, {"items": [2]}, True)
    post_close = datetime(2026, 12, 22, 23, 20, tzinfo=SH_TZ)
    with patch.object(cache_utils, "datetime") as mock_dt:
        mock_dt.now.return_value = post_close
        hit = decision_engine._workbench_cache_get("2026-12-22")
    assert hit == {"items": [2]}


def test_market_verdict_post_close_freezes_and_invalidate_clears():
    market_verdict.invalidate_verdict_cache()
    post_close = datetime(2026, 12, 22, 23, 20, tzinfo=SH_TZ)
    market_verdict._verdict_cache["2026-12-22"] = (
        time.monotonic() - 600.0,
        {"trade_date": "2026-12-22", "is_preview": False},
    )
    hit = market_verdict._verdict_cache_get("2026-12-22", "2026-12-22", False, post_close)
    assert hit is not None and hit["trade_date"] == "2026-12-22"

    # 17:25 主力资金落库触发 invalidate → 立即失效
    market_verdict.invalidate_verdict_cache("2026-12-22")
    assert market_verdict._verdict_cache_get("2026-12-22", "2026-12-22", False, post_close) is None


# ---------------- Unit 3: 砍掉盘后无效外部探测 ----------------

def test_technology_flow_close_basis_skips_live_overlay_when_archive_exists(monkeypatch):
    archive = {
        "trade_date": "2026-12-22", "status": "ready", "basis": "close_archive",
        "items": [{"sector": "算力", "board_code": "BK1001"}],
    }
    captured_kwargs = []

    def fake_tech(date=None, *, include_live_overlay=True):
        captured_kwargs.append((date, include_live_overlay))
        return {"trade_date": "2026-12-22", "items": []}

    monkeypatch.setattr(stocks_api, "_close_archive_snapshot", lambda td: archive if td == "2026-12-22" else None)
    monkeypatch.setattr(stocks_api.tc, "get_technology_flow_7d", fake_tech)
    monkeypatch.setattr(stocks_api.tc.market_sources, "build_source_routing", lambda snap: [])
    monkeypatch.setattr(stocks_api.sector_alias, "decorate_response", lambda resp: resp)
    monkeypatch.setattr(stocks_api, "_with_score_pctile", lambda resp: resp)

    res = stocks_api.market_technology_flow_7d(date="2026-12-22", basis="close")
    assert captured_kwargs == [("2026-12-22", False)]
    assert res["direct_sector_funds"]["basis"] == "close_archive"

    # 负向：无收盘档时仍走 include_live_overlay=True
    captured_kwargs.clear()
    stocks_api.market_technology_flow_7d(date="2026-12-23", basis="close")
    assert captured_kwargs == [("2026-12-23", True)]

    # 负向：内部 TypeError 必须原样上抛，绝不被兼容层吞掉重试
    def broken_tech(date=None, *, include_live_overlay=True):
        raise TypeError("internal bug")

    monkeypatch.setattr(stocks_api.tc, "get_technology_flow_7d", broken_tech)
    with pytest.raises(TypeError, match="internal bug"):
        stocks_api._call_technology_flow_7d("2026-12-22", skip_live_overlay=True)


def test_market_boards_caches_radar_fallback_for_300s():
    tc._cache.pop(tc._MARKET_BOARDS_CACHE_KEY, None)
    archive = {
        "trade_date": "2026-12-22",
        "boards": [{"code": "BK0907", "name": "转基因", "kind": "concept", "pct_chg": 2.0}],
    }
    raw_calls = 0
    archive_calls = 0
    streak_calls = 0

    def fail_raw():
        nonlocal raw_calls
        raw_calls += 1
        raise RuntimeError("push2 circuit open")

    def fake_archive():
        nonlocal archive_calls
        archive_calls += 1
        return archive

    def fake_streaks():
        nonlocal streak_calls
        streak_calls += 1
        return {"转基因": 3}

    try:
        with patch.object(tc, "_market_boards_raw", side_effect=fail_raw), \
             patch.object(tc, "_market_boards_from_radar_archive", side_effect=fake_archive), \
             patch.object(tc, "_board_hot_streaks", side_effect=fake_streaks), \
             patch.object(sector_alias, "display_names", side_effect=lambda names: dict.fromkeys(names, "")):
            r1 = tc.get_market_boards()
            r2 = tc.get_market_boards()
    finally:
        tc._cache.pop(tc._MARKET_BOARDS_CACHE_KEY, None)

    assert r1["source"] == "sector_radar_history_fallback"
    assert r2["source"] == "sector_radar_history_fallback"
    assert r2["boards"][0]["hot_streak_days"] == 3
    # 第 2 次命中 300s 降级缓存，不再重复撞东财/扫 66 天快照/重算连榜
    assert raw_calls == 1
    assert archive_calls == 1
    assert streak_calls == 1


def test_signal_screener_sector_guest_rejected_enters_cooldown_while_normal_failure_retries(monkeypatch):
    signal_screener._sector_guest_cooldown_until.clear()
    sector_calls = 0
    other_calls = 0

    def fail_sector(_compact):
        nonlocal sector_calls
        sector_calls += 1
        raise RuntimeError("thsdk returned no sector data")

    def fail_other(_compact):
        nonlocal other_calls
        other_calls += 1
        raise RuntimeError("transient error")

    monkeypatch.setattr(
        signal_screener,
        "_get_scan_schedule",
        lambda: [
            ("sector", "板块异动", fail_sector, 15 * 60 + 50, False),
            ("market_main_fund", "主力资金", fail_other, 17 * 60 + 25, False),
        ],
    )
    monkeypatch.setattr(signal_screener, "_ths_tcp_guest_rejected", lambda: True)

    asyncio.run(signal_screener._run_due_scans(18 * 60, "20261222", "2026-12-22", {}))
    asyncio.run(signal_screener._run_due_scans(18 * 60 + 5, "20261222", "2026-12-22", {}))

    assert sector_calls == 1  # 游客被拒 → 冷却跳过，不再每 5 分钟狂试
    assert other_calls == 2   # 普通失败 → 保持即时重试契约
    signal_screener._sector_guest_cooldown_until.clear()


def test_decision_archived_sweep_returns_false_on_failure_so_scheduler_retries(monkeypatch):
    """Codex P2-1 回归：归档结算清扫遇瞬时异常返回 False，不误标当日已完成清扫。"""
    import screener_api

    monkeypatch.setattr(
        screener_api,
        "sweep_archived_screener_evals",
        lambda: (_ for _ in ()).throw(RuntimeError("sqlite locked")),
    )
    assert asyncio.run(decision_engine._sweep_archived_screener_evals_once("2026-12-22")) is False

    monkeypatch.setattr(screener_api, "sweep_archived_screener_evals", lambda: {21: 3})
    assert asyncio.run(decision_engine._sweep_archived_screener_evals_once("2026-12-22")) is True
