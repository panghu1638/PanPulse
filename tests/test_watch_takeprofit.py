# -*- coding: utf-8 -*-
"""2026-12-10 全天按分类止盈播报 + 盘中资金动向 + 4 条底层兜底链离线回归锁。"""
from __future__ import annotations

import sqlite3
from datetime import datetime

import pytest

import fund_momentum as fm
import pull_trap_verdict as ptv
import sector_balance_timeline as sbt
import watch_takeprofit as wt


def _bar(t: str, close: float, avg: float, *, high: float | None = None, low: float | None = None,
         vol: float = 500.0, amount: float = 7_000_000.0) -> dict:
    return {
        "t": t,
        "open": close,
        "close": close,
        "high": high if high is not None else close,
        "low": low if low is not None else close,
        "vol": vol,
        "amount": amount,
        "avg": avg,
    }


def test_classify_trade_category_four_buckets():
    assert wt.classify_trade_category("半导体材料") == ("offense", "进攻科技")
    assert wt.classify_trade_category("通信") == ("offense", "进攻科技")
    assert wt.classify_trade_category("证券") == ("offense", "进攻科技")
    assert wt.classify_trade_category("白酒") == ("consumer", "内需消费")
    assert wt.classify_trade_category("银行") == ("defense", "防御红利")
    assert wt.classify_trade_category("电力") == ("defense", "防御红利")
    assert wt.classify_trade_category("机械设备") == ("cyclical", "周期制造")


def test_replay_20261210_xiandao_zha_ban_breaks_squeeze_and_emits_takeprofit():
    """真实回放 2026-12-10 13:50：全市场红盘 81% 但炸板 39% + 先导基电炸板均差 -1.30% + 诱多。"""
    row = {
        "code": "600641",
        "name": "先导基电",
        "industry": "半导体材料",
        "price": 31.79,
        "pct_chg": 3.85,
        "high": 33.67,
        "limit_up": 33.67,
        "avg_dev_pct": -1.30,
        "signals": [{"key": "zha_ban", "label": "炸板回落", "level": "warn", "detail": ""}],
        "verdict": {"verdict": "trap", "votes": {"seal": -1, "vwap": -1, "sector": 1}, "hhmm": "13:45"},
    }
    board_info = {"pullback_pct": 4.51, "delta_pct_chg": -0.59, "window_flow_yi": -0.04}
    market_ctx = {"broken_rate_pct": 39.8, "reversal_revoked": True, "tech_pullback_pct": 6.93}

    res = wt.evaluate_takeprofit(row, bars=[], flow_samples=[], board_info=board_info, market_ctx=market_ctx)
    assert res["category"] == "offense"
    assert res["market_broken"] is True
    assert res["shield_broken"] is True
    assert "反转证伪" in (res["market_broken_reason"] or "")
    keys = [s["key"] for s in res["signals"]]
    assert "tp_zha_ban" in keys
    # 避免和 tp_verdict_risk 重复刷屏
    assert "tp_verdict_risk" not in keys


def test_replay_20261210_taichenguang_1301_spike_diverge_on_cpo_drop():
    """真实回放 2026-12-10 13:01-13:02：太辰光 10 倍量孤拉 148.82(均差+4.03%) 拐头 + CPO 板块跳水。"""
    bars = [
        _bar(f"11:{20 + i:02d}", 145.0 + 0.1 * i, 142.8, amount=9_000_000.0)
        for i in range(10)
    ]
    bars.append(_bar("13:01", 148.71, 142.95, high=148.82, vol=6696, amount=98_710_000.0))
    bars.append(_bar("13:02", 148.00, 143.02, high=148.50, vol=2749, amount=40_780_000.0))

    row = {
        "code": "300570",
        "name": "太辰光",
        "industry": "通信",
        "price": 148.00,
        "pct_chg": 6.77,
        "high": 148.82,
        "limit_up": 166.34,
        "avg_dev_pct": 3.48,
        "signals": [],
        "t0": {"rail_pct": 2.60},
    }
    board_info = {"delta_pct_chg": -1.10, "pullback_pct": 1.76}
    res = wt.evaluate_takeprofit(row, bars=bars, flow_samples=[], board_info=board_info, market_ctx={})
    keys = [s["key"] for s in res["signals"]]
    assert "tp_spike_diverge" in keys
    sig = next(s for s in res["signals"] if s["key"] == "tp_spike_diverge")
    assert "倍爆量" in sig["detail"] or "板块" in sig["detail"]


def test_true_breakout_with_strong_sector_and_no_divergence_does_not_false_sell():
    """真突破主升：板块同步放量走强、不爆量滞涨、大盘未破盾 → 不误触发高抛卖飞。"""
    bars = [
        _bar(f"11:{20 + i:02d}", 145.0 + 0.1 * i, 142.8, amount=20_000_000.0)
        for i in range(10)
    ]
    bars.append(_bar("13:01", 147.20, 142.95, high=147.25, amount=25_000_000.0))
    bars.append(_bar("13:02", 147.00, 143.00, high=147.15, amount=18_000_000.0))
    row = {
        "code": "300570",
        "name": "太辰光",
        "industry": "通信",
        "price": 147.00,
        "pct_chg": 6.0,
        "high": 147.25,
        "limit_up": 166.34,
        "avg_dev_pct": 2.8,
        "signals": [],
        "t0": {"rail_pct": 2.60},
    }
    board_info = {"delta_pct_chg": 0.80, "pullback_pct": 0.10}
    res = wt.evaluate_takeprofit(row, bars=bars, flow_samples=[], board_info=board_info, market_ctx={"broken_rate_pct": 12.0})
    assert "tp_spike_diverge" not in [s["key"] for s in res["signals"]]


def test_replay_20261210_taichenguang_1350_to_1420_flow_giveback():
    """真实回放 2026-12-10 13:50→14:20：太辰光主力累计仍正(+3.34亿)，但自峰值+3.96亿连撤 6200 万且回落。"""
    row = {
        "code": "300570",
        "name": "太辰光",
        "industry": "通信",
        "price": 143.30,
        "pct_chg": 3.37,
        "high": 148.82,
        "limit_up": 166.34,
        "avg_dev_pct": -0.06,
        "main_net": 334_000_000.0,
        "main_delta_10m": -10_390_000.0,
        "main_delta_10m_prev": -23_010_000.0,
        "signals": [],
    }
    samples = [
        (7260.0, 354_000_000.0),
        (10235.0, 396_000_000.0),
        (11400.0, 334_000_000.0),
    ]
    res = wt.evaluate_takeprofit(row, bars=[], flow_samples=samples, board_info={}, market_ctx={})
    keys = [s["key"] for s in res["signals"]]
    assert "tp_flow_giveback" in keys


def test_replay_20261210_icbc_defense_pulse_and_huangtai_lag_sector():
    """工商银行科技回撤时护盘脉冲 → tp_defense_pulse；皇台酒业弱于白酒主线破均 → tp_lag_sector。"""
    icbc = {
        "code": "601398",
        "name": "工商银行",
        "industry": "银行",
        "price": 8.92,
        "pct_chg": 1.25,
        "high": 8.93,
        "limit_up": 9.69,
        "avg_dev_pct": 1.13,
        "signals": [],
    }
    res_icbc = wt.evaluate_takeprofit(
        icbc,
        board_info={"delta_pct_chg": 0.44, "pullback_pct": 0.0},
        market_ctx={"tech_pullback_pct": 6.68, "broken_rate_pct": 39.8},
    )
    assert res_icbc["category"] == "defense"
    assert [s["key"] for s in res_icbc["signals"]] == ["tp_defense_pulse"]

    ht = {
        "code": "000995",
        "name": "皇台酒业",
        "industry": "白酒",
        "price": 17.00,
        "pct_chg": 1.67,
        "high": 17.49,
        "limit_up": 18.39,
        "avg_dev_pct": -0.45,
        "board_pct": 3.76,
        "excess": -2.09,
        "signals": [],
    }
    res_ht = wt.evaluate_takeprofit(ht, board_info={"pullback_pct": 0.8}, market_ctx={})
    assert res_ht["category"] == "consumer"
    assert [s["key"] for s in res_ht["signals"]] == ["tp_lag_sector"]


def test_speed_5m_fallback_and_ledger_idempotent(tmp_path):
    bars = [_bar(f"10:{i:02d}", 10.0 + 0.05 * i, 10.1) for i in range(6)]
    assert wt.compute_speed_5m_from_bars(bars) == 2.5

    db_path = tmp_path / "tp.db"

    def conn_factory():
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    entries = [{
        "code": "600641", "name": "先导基电", "category": "offense",
        "signal_kind": "tp_zha_ban", "hhmm": "13:45", "price": 31.79,
        "reason": "均差-1.3%", "board_pullback_pct": 4.5,
    }]
    assert wt.record_signals(entries, "2026-12-10", conn_factory) == 1
    assert wt.record_signals(entries, "2026-12-10", conn_factory) == 0


def test_pull_trap_verdict_ths_sample_fallback_when_fflow_down(monkeypatch):
    """东财 fflow 断供时，复用本地 THS 采样差分兜底，消除非触板票 unknown 致盲。"""
    import watchlist_monitor as wm

    # 构造 30 根分钟线（13:30-13:59 下跌 -2.0%，跌时放量且收在均价下）
    bars = []
    for i in range(30):
        c = round(100.0 - 0.07 * i, 2)
        bars.append({
            "t": f"13:{30 + i:02d}", "open": c, "close": c, "high": c, "low": c,
            "vol": 2000.0, "amount": 20_000_000.0, "avg": 100.2,
        })
    # 对应交易秒数：13:30 = 7200 + 1800 = 9000s，每分钟净流出 -300万（30分共流出 -9000万 / 成交 6亿 = -15% <= -8%）
    ths_samples = [(9000.0 + i * 60.0, 200_000_000.0 - i * 3_000_000.0) for i in range(30)]

    monkeypatch.setattr(ptv, "fetch_trends", lambda code: bars)
    monkeypatch.setattr(ptv, "fetch_minute_flow", lambda code: (_ for _ in ()).throw(RuntimeError("em down")))
    monkeypatch.setattr(wm, "get_ths_flow_samples", lambda code, td: ths_samples)

    row = {"code": "300570", "price": 97.97, "high": 100.0, "limit_up": 120.0, "board_pct": 1.0, "excess": -3.1}
    verdict, gap = ptv.verdict_for_row(row, trade_date="2026-12-10")
    assert gap is False
    assert verdict["flow_source"] == "ths_sample"
    assert verdict["verdict"] == "dump"


def test_fund_momentum_large_peak_giveback_and_preserves_100_to_70_none():
    """大峰值回吐补充档：581.7→458.0 亿连降触发 decay，且不破坏原 100→70 为 none 的边界。"""
    series_today = [
        ("13:00", 581.7),
        ("13:10", 571.6),
        ("13:20", 546.5),
        ("13:30", 541.8),
        ("13:40", 505.3),
        ("13:50", 490.2),
        ("14:00", 477.8),
        ("14:10", 458.0),
    ]
    weak_idx = [
        {"code": "000001.SH", "name": "上证指数", "drawdown_pct": -0.60},
        {"code": "399001.SZ", "name": "深证成指", "drawdown_pct": -1.10},
        {"code": "399006.SZ", "name": "创业板指", "drawdown_pct": -1.80},
    ]
    res = fm.classify_fund_momentum(series_today, weak_idx, now=datetime(2026, 12, 10, 14, 10))
    assert res["stage"] == "decay"
    assert res["peak_net_yi"] == pytest.approx(581.7)
    assert res["giveback_pct"] >= 20.0

    # 原 100→70 边界零回归
    res_old = fm.classify_fund_momentum(
        [("10:00", 100.0), ("10:10", 90.0), ("10:20", 80.0), ("10:30", 70.0)],
        weak_idx,
        now=datetime(2026, 12, 10, 10, 30),
    )
    assert res_old["stage"] == "none"


def test_balance_timeline_off_board_flag_and_fund_shift_defense_replay():
    """验证动态板离榜标 off_board=True，且 13:50 半导体撤+银行翻红触发 shift_to_defense(P0)。"""
    frames = [
        {
            "time": "13:00", "missing": False, "future": False, "quote_degraded": False,
            "captured_at": "2026-12-10T13:00:00+08:00", "backfilled": False,
            "market_main_net_yi": 581.7, "broken_count": 23,
            "items": [
                {"sector": "半导体设备", "sector_display": "半导体设备", "board_code": "BK1326",
                 "board_kind": "industry", "side": "technology", "is_dynamic": False,
                 "is_broad_concept": False, "is_overlap_clone": False, "pct_chg": 7.50,
                 "today_net_yi": 43.2, "flow_rate_pct": 8.0, "amount_yi": 500.0, "peak_pct": 10.0,
                 "peak_time": "11:00", "pullback_pct": 2.50, "peak_net_yi": 45.3, "flow_giveback_yi": 2.1},
                {"sector": "银行", "sector_display": "银行", "board_code": "BK0475",
                 "board_kind": "industry", "side": "defense", "is_dynamic": False,
                 "is_broad_concept": False, "is_overlap_clone": False, "pct_chg": -0.34,
                 "today_net_yi": -6.6, "flow_rate_pct": -3.0, "amount_yi": 200.0, "peak_pct": -0.16,
                 "peak_time": "09:30", "pullback_pct": 0.18, "peak_net_yi": 0.3, "flow_giveback_yi": 6.9},
            ],
        },
        {
            "time": "13:40", "missing": False, "future": False, "quote_degraded": False,
            "captured_at": "2026-12-10T13:40:00+08:00", "backfilled": False,
            "market_main_net_yi": 505.3, "broken_count": 36,
            "items": [
                {"sector": "半导体设备", "sector_display": "半导体设备", "board_code": "BK1326",
                 "board_kind": "industry", "side": "technology", "is_dynamic": False,
                 "is_broad_concept": False, "is_overlap_clone": False, "pct_chg": 3.97,
                 "today_net_yi": 44.14, "flow_rate_pct": 7.69, "amount_yi": 580.0, "peak_pct": 10.0,
                 "peak_time": "11:00", "pullback_pct": 6.03, "peak_net_yi": 45.3, "flow_giveback_yi": 1.16},
                {"sector": "银行", "sector_display": "银行", "board_code": "BK0475",
                 "board_kind": "industry", "side": "defense", "is_dynamic": False,
                 "is_broad_concept": False, "is_overlap_clone": False, "pct_chg": -0.08,
                 "today_net_yi": -4.85, "flow_rate_pct": -2.1, "amount_yi": 220.0, "peak_pct": 0.0,
                 "peak_time": "13:40", "pullback_pct": 0.08, "peak_net_yi": 0.3, "flow_giveback_yi": 5.15},
            ],
        },
        {
            "time": "14:00", "missing": False, "future": False, "quote_degraded": False,
            "captured_at": "2026-12-10T14:00:00+08:00", "backfilled": False,
            "market_main_net_yi": 477.8, "broken_count": 35,
            "items": [
                {"sector": "半导体设备", "sector_display": "半导体设备", "board_code": "BK1326",
                 "board_kind": "industry", "side": "technology", "is_dynamic": False,
                 "is_broad_concept": False, "is_overlap_clone": False, "pct_chg": 3.32,
                 "today_net_yi": 44.50, "flow_rate_pct": 7.38, "amount_yi": 603.2, "peak_pct": 10.0,
                 "peak_time": "11:00", "pullback_pct": 6.68, "peak_net_yi": 45.3, "flow_giveback_yi": 0.80},
                {"sector": "银行", "sector_display": "银行", "board_code": "BK0475",
                 "board_kind": "industry", "side": "defense", "is_dynamic": False,
                 "is_broad_concept": False, "is_overlap_clone": False, "pct_chg": 0.36,
                 "today_net_yi": -2.97, "flow_rate_pct": -1.2, "amount_yi": 240.0, "peak_pct": 0.36,
                 "peak_time": "14:00", "pullback_pct": 0.0, "peak_net_yi": 0.3, "flow_giveback_yi": 3.27},
            ],
        },
    ]
    # 拼入 26 槽位结构供 build_intraday_balance_delta 定位
    by_t = {f["time"]: f for f in frames}
    full_frames = [
        by_t.get(slot, {"time": slot, "missing": True, "future": slot > "14:00", "quote_degraded": False, "items": []})
        for slot in sbt.BALANCE_TIME_SLOTS
    ]
    timeline = {
        "trade_date": "2026-12-10", "as_of": "14:00", "status": "ready", "degraded": False,
        "available_frames": 3, "elapsed_frames": 20, "quote_degraded_frames": 0, "total_frames": 26,
        "missing_times": [], "broad_concept_count": 0, "inflections": [], "frames": full_frames,
    }
    shift = sbt.build_intraday_fund_shift(timeline)
    assert shift["status"] == "ready"
    assert shift["regime"] == "shift_to_defense"
    assert shift["priority"] == "p0"
    assert "资金切防守" in shift["speech"]
    assert "半导体设备" in shift["headline"]
    assert "银行" in shift["headline"]


def test_fund_shift_giveback_three_states_and_no_over_100_pct():
    """2026-12-16 实盘回归：防微弱正脉冲分母爆炸(-877%)、翻负去>100%、补全天负值流出披露。"""
    import sector_balance_timeline as sbt

    def _make_timeline(points: list[tuple[str, float]]) -> dict:
        sample_item = {
            "sector": "半导体设备", "sector_display": "半导体设备", "board_code": "BK1036",
            "board_kind": "industry", "side": "technology", "is_dynamic": False,
            "is_broad_concept": False, "is_overlap_clone": False, "pct_chg": 1.35,
            "today_net_yi": 5.33, "flow_rate_pct": 1.0, "amount_yi": 100.0,
            "peak_pct": 2.0, "peak_time": "10:00", "pullback_pct": 0.65,
            "peak_net_yi": 6.0, "flow_giveback_yi": 0.67,
        }
        by_t = {
            slot: {
                "time": slot, "missing": False, "future": False, "quote_degraded": False,
                "captured_at": f"2026-12-16T{slot}:00+08:00", "backfilled": False,
                "market_main_net_yi": val, "broken_count": 5, "items": [sample_item],
            }
            for slot, val in points
        }
        last_slot = points[-1][0]
        full_frames = [
            by_t.get(
                slot,
                {"time": slot, "missing": slot <= last_slot, "future": slot > last_slot,
                 "quote_degraded": False, "items": []},
            )
            for slot in sbt.BALANCE_TIME_SLOTS
        ]
        return {
            "trade_date": "2026-12-16", "as_of": last_slot, "status": "ready", "degraded": False,
            "available_frames": len(points), "elapsed_frames": len(points),
            "quote_degraded_frames": 0, "total_frames": len(sbt.BALANCE_TIME_SLOTS),
            "missing_times": [], "broad_concept_count": 0, "inflections": [],
            "frames": full_frames,
        }

    # 1. 复刻 2026-12-16 10:30 实盘：09:30 微脉冲 +19.31 → 10:30 -150.04（不得出现 -877% / 峰后回吐）
    s_live = sbt.build_intraday_fund_shift(_make_timeline([
        ("09:30", 19.31), ("09:40", -26.75), ("09:50", -77.41),
        ("10:00", -85.24), ("10:10", -102.54), ("10:20", -124.01), ("10:30", -150.04),
    ]))
    assert s_live["market_giveback_pct"] is None
    assert "877" not in s_live["headline"]
    assert "峰后回吐" not in s_live["headline"]
    assert "主力净流出-150亿" in s_live["headline"]

    # 2. 全天单边负值（2026-11-16：-17.4 → -935.9）：补齐静默盲区，诚实披露净流出
    s_neg = sbt.build_intraday_fund_shift(_make_timeline([
        ("09:30", -17.4), ("10:00", -210.0), ("10:30", -935.9),
    ]))
    assert s_neg["market_giveback_pct"] is None
    assert "主力净流出-936亿" in s_neg["headline"]

    # 3. 有效正峰后由正转负（2026-12-04：+143.4 → -1002.5）：不显 >100% 百分比，显峰→转流出
    s_cross = sbt.build_intraday_fund_shift(_make_timeline([
        ("09:40", 143.4), ("10:00", 50.0), ("10:30", -1002.5),
    ]))
    assert s_cross["market_giveback_pct"] is None
    assert "主力峰+143亿→转流出-1002亿" in s_cross["headline"]

    # 4. 有效正峰刚翻负 -0.3亿：不得格式化为 "-0亿"
    s_tiny_neg = sbt.build_intraday_fund_shift(_make_timeline([
        ("09:40", 164.5), ("10:00", 80.0), ("10:30", -0.3),
    ]))
    assert s_tiny_neg["market_giveback_pct"] is None
    assert "-0亿" not in s_tiny_neg["headline"]
    assert "转流出-0.3亿" in s_tiny_neg["headline"]

    # 5. 有效正峰仍在正值回吐（2026-12-10：+581.7 → +477.5）：正常显示 0–100% 且无双重负号
    s_pos = sbt.build_intraday_fund_shift(_make_timeline([
        ("10:00", 581.7), ("10:10", 540.0), ("10:20", 500.0), ("10:30", 477.5),
    ]))
    assert s_pos["market_giveback_pct"] == 17.9
    assert "主力峰后回吐104亿(18%)" in s_pos["headline"]
    assert "回吐-" not in s_pos["headline"]

    # 6. 大峰连撤翻负（peak≥150 亿连降 3 档且翻负）：large_giveback 不因 giveback_pct=None 漏报
    s_big_cross = sbt.build_intraday_fund_shift(_make_timeline([
        ("09:40", 180.0), ("09:50", 120.0), ("10:00", 40.0), ("10:10", -20.0),
    ]))
    assert s_big_cross["market_giveback_pct"] is None
    assert s_big_cross["regime"] == "market_giveback"
    assert s_big_cross["priority"] == "p0"

