"""Wave 3（2026-12-08 进化审）实证法庭 §2 回归测试：
1. #19 姿态精确日期 fail-closed（绝不借用前日姿态）、退潮期白名单（#19/#27）与 #24/#30 强制影子轨；
2. decision_engine.evaluate_verdict_signals 严格按交易日历对齐，板块断档即停算、禁用借前日基准；
3. radar_ledger.compute_stats 按 signal_type 持有期恢复单日 hot_money_watch 战绩，顶层隔离 tradable=0；
4. screener_regime_router 过滤 sample_kind='live' 并要求交易日数 days >= MIN_BUCKET_DAYS；
5. screener_api.sweep_archived_screener_evals 清扫现役未结算器 + _evaluate_pick 终结 T+1 停牌僵尸票；
6. scripts/edge_audit.py row_line n<2 报「样本不足」、shadow 仅认 live、分姿态段校交易日数。
"""
import json
import sqlite3
import tempfile
from pathlib import Path
from unittest import mock

import pytest

import db
import decision_engine as de
import eval_engine
import radar_ledger as rl
import screener_api
import screener_base as sb
import screener_regime_router as rrr


def test_screener_base_exact_posture_and_retreat_whitelist(monkeypatch):
    # 1) #24 与 #30 永远影子轨
    assert 24 in sb.ALWAYS_SHADOW_SCREENER_IDS
    assert 30 in sb.ALWAYS_SHADOW_SCREENER_IDS
    assert sb.shadow_note_for_screener(24, "2026-12-08", "无门票").startswith("影子·")
    assert sb.shadow_note_for_screener(30, "2026-12-08", "弱市吸筹").startswith("影子·")

    # 2) #19 当日姿态未落库（exact=True 返回空）→ 保守转影子，绝不借昨日 defend
    monkeypatch.setattr(
        rrr, "get_pulse_for_date",
        lambda d, exact=True: ("", "") if exact else ("defend", "混沌期"),
    )
    assert sb.shadow_note_for_screener(19, "2026-12-08", "首板").startswith("影子·")

    # 3) 退潮期：显式白名单 #19（defend下）/#27 出 live，其余如 #28/#26 一律转影子
    monkeypatch.setattr(
        rrr, "get_pulse_for_date",
        lambda d, exact=True: ("defend", "退潮期"),
    )
    assert sb.shadow_note_for_screener(19, "2026-12-08", "首板") == "首板"
    assert sb.shadow_note_for_screener(27, "2026-12-08", "活口") == "活口"
    assert sb.shadow_note_for_screener(28, "2026-12-08", "窗口首板").startswith("影子·")
    assert sb.shadow_note_for_screener(26, "2026-12-08", "2进3").startswith("影子·")


def test_evaluate_verdict_signals_strict_calendar_no_gap_compression(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        db_path = str(Path(tmp) / "reviews.db")
        monkeypatch.setattr(db, "DB_PATH", db_path)
        db.init_db()
        de._ensure_storage()
        with sqlite3.connect(db_path) as conn:
            # 信号日 08-06；08-07 有活跃记录 +2%；08-10 板块淡出无记录；08-25 隔三周再次活跃 +10%
            conn.executemany(
                "INSERT INTO sector_decision_history (trade_date, sector, decision_state, sector_pct) VALUES (?,?,?,?)",
                [
                    ("2026-08-06", "激光雷达", "contrarian", 3.0),
                    ("2026-08-07", "激光雷达", "contrarian", 2.0),
                    ("2026-08-25", "激光雷达", "contrarian", 10.0),
                ],
            )
            conn.execute(
                """INSERT INTO radar_signals
                   (ts_code, signal_type, instrument_type, sector, signal_date, settled, tradable)
                   VALUES ('BK01', 'contrarian_mainline', 'sector', '激光雷达', '2026-08-06', 0, 0)"""
            )
            conn.commit()

        bench = {
            "2026-08-06": 100.0,
            "2026-08-07": 101.0,
            "2026-08-10": 100.5,
            "2026-08-11": 100.0,
            "2026-08-12": 99.5,
            "2026-08-13": 99.0,
            "2026-08-25": 90.0,
        }
        monkeypatch.setattr(rl, "_benchmark_by_date", lambda *a, **kw: bench)

        updated = de.evaluate_verdict_signals(hold_days=5)
        assert updated == 1
        with sqlite3.connect(db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = dict(conn.execute("SELECT day_returns, end_return_pct, end_excess_pct, settled FROM radar_signals").fetchone())
        # 遇 08-10 断档即停算：仅保留连续的 08-07 (+2.0%)，绝不把 08-25 (+10%) 压进来算成 +12.2%
        assert json.loads(row["day_returns"]) == [2.0]
        assert row["end_return_pct"] == 2.0
        assert row["end_excess_pct"] == 1.0  # 2.0 - (101-100)/100*100
        assert row["settled"] == 0


def test_radar_ledger_restores_hot_money_watch_and_isolates_non_tradable():
    rows = [
        # 不可交易板块指数行（tradable=0，超额 +15%）：绝不得混入顶层可交易均值
        {
            "day_returns": "[3, 6, 9, 12, 15]", "day_excess": "[3, 6, 9, 12, 15]",
            "role": "科技", "stage": "launch", "signal_type": "contrarian_mainline",
            "settled": 1, "tradable": 0,
            "max_return_pct": 15, "end_return_pct": 15, "next_day_return_pct": 3,
            "max_excess_pct": 15, "end_excess_pct": 15, "next_day_excess_pct": 3,
            "max_drawdown_pct": 0, "t1_end_return_pct": None,
        },
        # 可交易单日游资个股信号（hot_money_watch，len(day_returns)=1，tradable=1）
        {
            "day_returns": "[-1.5]", "day_excess": "[-1.0]",
            "role": "游资", "stage": "watch", "signal_type": "hot_money_watch",
            "settled": 1, "tradable": 1,
            "max_return_pct": -1.5, "end_return_pct": -1.5, "next_day_return_pct": -1.5,
            "max_excess_pct": -1.0, "end_excess_pct": -1.0, "next_day_excess_pct": -1.0,
            "max_drawdown_pct": -1.5, "t1_end_return_pct": -1.2,
        },
    ]
    stats = rl.compute_stats(rows, "all")
    # 顶层仅统计 tradable=1 的 hot_money_watch，不再被 tradable=0 的 +15% 拉成正数
    assert stats["settled_signals"] == 1
    assert stats["avg_end_return"] == -1.5
    assert stats["avg_end_excess"] == -1.0
    hm = next(g for g in stats["by_signal_type"] if g["key"] == "hot_money_watch")
    assert hm["settled"] == 1
    assert hm["t1_avg_end_return"] == -1.2


def test_regime_router_filters_rebuilt_batches_and_requires_min_days(monkeypatch, tmp_path):
    db_path = tmp_path / "r.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE screeners (id INTEGER PRIMARY KEY, name TEXT, sort_order INTEGER DEFAULT 0, archived INTEGER DEFAULT 0)")
        conn.execute("CREATE TABLE market_pulse_history (trade_date TEXT PRIMARY KEY, posture_class TEXT, phase TEXT)")
        conn.execute("CREATE TABLE scan_batches (screener_id INTEGER, pick_date TEXT, sample_kind TEXT)")
        conn.execute(
            """CREATE TABLE screener_picks (
                id INTEGER PRIMARY KEY AUTOINCREMENT, screener_id INTEGER, pick_date TEXT,
                end_excess_pct REAL, settled INTEGER, unbuyable INTEGER, note TEXT
            )"""
        )
        conn.execute("INSERT INTO screeners VALUES (19, '一进二', 1, 0), (29, '老周期', 2, 0)")
        # 12 个防守日
        days = [f"2026-11-{d:02d}" for d in range(1, 13)]
        for d in days:
            conn.execute("INSERT INTO market_pulse_history VALUES (?, 'defend', '退潮期')", (d,))
        # #19：10 天 20 票 live 均值 +0.2%（中性）+ 2 天 10 票 rebuilt 均值 +5.0%（若混入会误判 recommend）
        for i in range(20):
            d = days[i % 10]
            conn.execute("INSERT INTO screener_picks (screener_id,pick_date,end_excess_pct,settled,unbuyable,note) VALUES (19,?,0.2,1,0,'')", (d,))
            conn.execute("INSERT INTO scan_batches VALUES (19, ?, 'live')", (d,))
        for d in days[10:12]:
            for _ in range(5):
                conn.execute("INSERT INTO screener_picks (screener_id,pick_date,end_excess_pct,settled,unbuyable,note) VALUES (19,?,5.0,1,0,'')", (d,))
            conn.execute("INSERT INTO scan_batches VALUES (19, ?, 'rebuilt')", (d,))
        # #29：仅 3 天 24 票 live 均值 +4.0%（笔数够 20 但交易日 3 < 10 → 必须归 collecting 攒样本）
        for i in range(24):
            d = days[i % 3]
            conn.execute("INSERT INTO screener_picks (screener_id,pick_date,end_excess_pct,settled,unbuyable,note) VALUES (29,?,4.0,1,0,'')", (d,))
            conn.execute("INSERT INTO scan_batches VALUES (29, ?, 'live')", (d,))
        conn.commit()

    def _conn():
        c = sqlite3.connect(db_path)
        c.row_factory = sqlite3.Row
        return c

    monkeypatch.setattr(rrr, "get_conn", _conn)
    labels = rrr.compute_regime_labels()
    assert labels[19]["buckets"]["defend"]["label"] == "neutral"
    assert labels[19]["buckets"]["defend"]["avg_excess"] == 0.2
    assert labels[29]["buckets"]["defend"]["label"] == "collecting"
    assert labels[29]["buckets"]["defend"]["days"] == 3


def test_sweep_evaluates_active_screeners_and_blocks_t_word_limit_open(monkeypatch, tmp_path):
    # 1) _evaluate_pick：T+1 T字板涨停开盘（o == h == 涨停价但 l < o）同样判 unbuyable=True, settled=True
    bars = [
        {"date": "2026-11-03", "open": 10.0, "high": 10.2, "low": 9.9, "close": 10.0},
        {"date": "2026-11-04", "open": 11.0, "high": 11.0, "low": 10.5, "close": 11.0},
    ]
    monkeypatch.setattr(screener_api.tc, "get_kline", lambda *a, **kw: bars)
    monkeypatch.setattr(eval_engine, "market_trade_dates_after", lambda d, n: ["2026-11-04"][:n])
    res = screener_api._evaluate_pick("002813", "2026-11-03", 2, bench_by_date={})
    assert res is not None
    assert res[8] is True   # settled
    assert res[10] is True  # unbuyable

    # 2) sweep_archived_screener_evals 也清扫 archived=0 的现役选股器
    db_path = tmp_path / "sweep.db"
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    db.init_db()
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO screeners (id, name, hold_days, benchmark, archived) VALUES (11, '趋势', 2, '000300.SH', 0)"
        )
        conn.execute(
            "INSERT INTO screener_picks (screener_id, pick_date, symbol, settled) VALUES (11, '2026-12-02', '600519', 0)"
        )
        conn.commit()
    monkeypatch.setattr(screener_api, "get_conn", db.get_conn)
    monkeypatch.setattr(screener_api, "_latest_trade_date_iso", lambda: "2026-12-08")
    monkeypatch.setattr(screener_api, "_benchmark_by_date", lambda *a: {})
    evaluated_ids = []
    monkeypatch.setattr(
        screener_api, "_ensure_in_progress_evaluated",
        lambda conn, sid, hold_days, today, bench: evaluated_ids.append(sid),
    )
    assert screener_api.sweep_archived_screener_evals() == 1
    assert evaluated_ids == [11]
