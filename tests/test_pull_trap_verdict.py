# -*- coding: utf-8 -*-
"""盘中判词（真拉/存疑/疑似诱多/判不了）：纯函数 + 分钟资金解析 + 台账结算。

阈值是 2026-11-03 预注册假设（见 backend/pull_trap_verdict.py 顶部），
本文件锁的是判词合成语义与 fail-closed 行为，不锁阈值的「正确性」。
"""
import sqlite3

import pytest

import pull_trap_verdict as pv


# ---------------------------------------------------------------- 夹具

def _bars(closes, *, avgs=None, vols=None, lows=None, highs=None, start=(10, 0), amount_per=1e7):
    """按收盘价序列造分钟线；均价默认=收盘，量默认 100。"""
    h, m = start
    out = []
    prev = closes[0]
    for i, c in enumerate(closes):
        t = f"{h:02d}:{m:02d}"
        out.append({
            "t": t,
            "open": prev,
            "close": c,
            "high": (highs[i] if highs else max(prev, c)),
            "low": (lows[i] if lows else min(prev, c)),
            "vol": (vols[i] if vols else 100.0),
            "amount": amount_per,
            "avg": (avgs[i] if avgs else c),
        })
        prev = c
        m += 1
        if m == 60:
            h, m = h + 1, 0
    return out


def _flow(bars, mains):
    return [{"t": b["t"], "main": v} for b, v in zip(bars, mains)]


def _row(**kw):
    base = {"price": None, "pct_chg": 4.0, "board_pct": 1.5, "excess": 2.5,
            "limit_up": 11.0, "high": None, "seal_amount": None, "seal_shrink_pct": None}
    base.update(kw)
    return base


def _rising(n=30, start=10.0, step=0.01):
    return [round(start + step * i, 3) for i in range(n)]


# ---------------------------------------------------------------- 常规分支

def test_trap_when_price_up_but_main_force_exits_and_loses_vwap():
    closes = _rising()                                   # 窗口涨 2.9%
    avgs = [c + 0.05 for c in closes]                    # 全程压在均价下
    bars = _bars(closes, avgs=avgs)
    # 窗口成交额 29×1e7=2.9亿，主力累计 −0.5亿 → −17% ≤ −8%
    flow = _flow(bars, [0.0 - i * (0.5e8 / 29) for i in range(30)])
    v = pv.compute_verdict(bars, flow, _row(price=closes[-1], high=closes[-1]))
    assert v["branch"] == "normal"
    assert v["votes"]["flow"] == -1
    assert v["votes"]["vwap"] == -1
    assert v["verdict"] == "trap"


def test_real_when_flow_volume_vwap_and_sector_all_agree():
    closes = []
    vols = []
    p = 10.0
    for i in range(30):                                  # 涨 2 跌 1，上涨放量回调缩量
        p = round(p + (0.03 if i % 3 != 2 else -0.01), 3)
        closes.append(p)
        vols.append(300.0 if i % 3 != 2 else 100.0)
    avgs = [c - 0.1 for c in closes]                     # 均价托底
    bars = _bars(closes, avgs=avgs, vols=vols)
    flow = _flow(bars, [i * (0.5e8 / 29) for i in range(30)])
    v = pv.compute_verdict(bars, flow, _row(price=closes[-1], high=closes[-1]))
    assert v["votes"] == {"flow": 1, "vwap": 1, "volume": 1, "sector": 1}
    assert v["verdict"] == "real"


def test_flow_lagging_one_minute_still_votes():
    """实测（2026-11-03 冒烟）：fflow 分钟资金比 trends2 晚一根（14:57 vs 14:58）。
    取不晚于该分钟的最近资金点，不得因精确对齐失败退化成判不了。"""
    closes = _rising()
    bars = _bars(closes, avgs=[c + 0.05 for c in closes])
    flow = _flow(bars, [0.0 - i * (0.5e8 / 29) for i in range(30)])[:-1]   # 少最后一分钟
    v = pv.compute_verdict(bars, flow, _row(price=closes[-1], high=closes[-1]))
    assert v["votes"]["flow"] == -1
    assert v["verdict"] == "trap"


def test_flow_too_stale_is_none():
    closes = _rising()
    bars = _bars(closes)
    flow = _flow(bars, [0.0] * 30)[:20]                                        # 落后 10 分钟
    v = pv.compute_verdict(bars, flow, _row(price=closes[-1], high=closes[-1]))
    assert v["votes"]["flow"] is None


def test_unknown_when_minute_flow_missing_in_normal_branch():
    bars = _bars(_rising())
    v = pv.compute_verdict(bars, None, _row(price=bars[-1]["close"]))
    assert v["votes"]["flow"] is None
    assert v["verdict"] == "unknown"


def test_unknown_when_too_few_bars():
    bars = _bars(_rising(10))
    v = pv.compute_verdict(bars, _flow(bars, [0.0] * 10), _row())
    assert v["verdict"] == "unknown"


def test_doubt_on_mixed_signals():
    closes = _rising()
    bars = _bars(closes, avgs=[c - 0.1 for c in closes])          # 均价托底 +1
    flow = _flow(bars, [0.0 - i * (0.5e8 / 29) for i in range(30)])  # 资金背离 −1
    v = pv.compute_verdict(bars, flow, _row(price=closes[-1], high=closes[-1]))
    assert v["votes"]["flow"] == -1
    assert v["votes"]["vwap"] == 1
    assert v["verdict"] == "doubt"   # 只有资金一票 −1，不够判诱多


def test_flat_price_is_not_rallying_and_skips_flow_vote():
    """2026-11-10：窗口没拉升 ≥1% 时不谈真拉/诱多，另标「未拉升」，资金票不出场
    （原先恒为 0 后掉进「存疑」，整屏存疑误导）。"""
    closes = [10.0] * 30
    avgs = [10.05] * 30                                           # 全程压在均价下
    bars = _bars(closes, avgs=avgs)
    flow = _flow(bars, [0.0 - i * 1e7 for i in range(30)])
    v = pv.compute_verdict(bars, flow, _row(price=10.0, pct_chg=0.0))
    assert v["verdict"] == "flat"
    assert "flow" not in v["votes"]
    assert v["votes"]["vwap"] == -1                               # 其余三票照常给出
    assert set(v["votes"]) == {"vwap", "volume", "sector"}


def test_rise_just_below_threshold_is_flat_even_without_minute_flow():
    closes = _rising(step=0.003)                                  # 窗口涨 0.87% < 1%
    bars = _bars(closes)
    v = pv.compute_verdict(bars, None, _row(price=closes[-1]))
    assert v["verdict"] == "flat"                                 # 价格事实，不依赖资金数据


def test_small_dip_is_still_flat():
    closes = [round(10.0 - 0.002 * i, 3) for i in range(30)]          # 窗口跌 0.58% > −1%
    bars = _bars(closes)
    v = pv.compute_verdict(bars, _flow(bars, [0.0] * 30), _row(price=closes[-1], pct_chg=-0.5))
    assert v["verdict"] == "flat"


# ---------------------------------------------------------------- 回落分支（2026-11-11 P2 预注册）

def _falling(n=30, start=10.0, step=0.01):
    return [round(start - step * i, 3) for i in range(n)]


def _dip_row(**kw):
    return _row(**{"pct_chg": -2.0, "board_pct": -1.5, "excess": -0.5, **kw})


def test_dump_when_main_force_exits_on_the_way_down():
    closes = _falling()                                                # 窗口跌 2.9%
    bars = _bars(closes, avgs=[c + 0.05 for c in closes])              # 全程压在均价下
    flow = _flow(bars, [0.0 - i * (0.5e8 / 29) for i in range(30)])    # −0.5亿 / 2.9亿 = −17%
    v = pv.compute_verdict(bars, flow, _dip_row(price=closes[-1]))
    assert v["branch"] == "pullback"
    assert v["votes"]["flow"] == -1 and v["votes"]["vwap"] == -1
    assert v["verdict"] == "dump"


def _quiet_dip_bars(*, dipped_below_vwap=True):
    closes, vols, p = [], [], 10.0
    for i in range(30):                                                # 跌 2 涨 1：跌时缩量、涨时放量
        p = round(p + (0.01 if i % 3 == 2 else -0.03), 3)
        closes.append(p)
        vols.append(300.0 if i % 3 == 2 else 100.0)
    # dipped_below_vwap=True：前段曾跌破均价、后 10 根收回均价；False：全程悬在均价上方的高位回落
    if dipped_below_vwap:
        avgs = [c + 0.05 if i < 5 else c - 0.1 for i, c in enumerate(closes)]
    else:
        avgs = [c - 0.1 for c in closes]
    return closes, _bars(closes, avgs=avgs, vols=vols)


def test_washout_downgraded_to_pullback_doubt_even_when_all_votes_positive():
    """2026-12-14 L2 审计：回落分支实盘证伪 washout，即使四票全 +1 也统一归回落存疑，不再贴看多洗盘。"""
    closes, bars = _quiet_dip_bars(dipped_below_vwap=True)
    flow = _flow(bars, [0.0] * 30)                                     # 主力零流出 → +1
    v = pv.compute_verdict(bars, flow, _dip_row(price=closes[-1]))
    assert v["votes"] == {"flow": 1, "vwap": 1, "volume": 1, "sector": 1}
    assert v["verdict"] == "pullback_doubt"


def test_pullback_vwap_requires_actual_break_before_reclaim():
    """高位急跌但全程未跌破均价不是「收回均价」，vwap 应为中性 0 而非 +1。"""
    closes, bars = _quiet_dip_bars(dipped_below_vwap=False)
    v = pv.compute_verdict(bars, _flow(bars, [0.0] * 30), _dip_row(price=closes[-1]))
    assert v["votes"]["vwap"] == 0
    assert v["verdict"] == "pullback_doubt"


def test_pullback_doubt_on_mixed_votes():
    closes, bars = _quiet_dip_bars(dipped_below_vwap=True)             # 量价 + 均价 + 板块 +
    flow = _flow(bars, [0.0 - i * (0.5e8 / 29) for i in range(30)])    # 资金 −
    v = pv.compute_verdict(bars, flow, _dip_row(price=closes[-1]))
    assert v["votes"] == {"flow": -1, "vwap": 1, "volume": 1, "sector": 1}
    assert v["verdict"] == "pullback_doubt"                            # 只有资金一票 −，不够判出货


def test_pullback_unknown_without_minute_flow():
    bars = _bars(_falling())
    v = pv.compute_verdict(bars, None, _dip_row(price=bars[-1]["close"]))
    assert v["branch"] == "pullback" and v["votes"]["flow"] is None
    assert v["verdict"] == "unknown"


def test_pullback_flow_mild_outflow_is_neutral():
    bars = _bars(_falling())
    # −1.4% 轻微流出亦应为中性 0，不再投 +1
    flow = _flow(bars, [0.0 - i * (0.04e8 / 29) for i in range(30)])   # −0.04亿 / 2.9亿 = −1.4%
    v = pv.compute_verdict(bars, flow, _dip_row(price=bars[-1]["close"]))
    assert v["votes"]["flow"] == 0


def test_pullback_volume_only_down_minutes_counts_as_heavy_selling():
    bars = _bars(_falling())                                           # 只有下跌分钟有量
    v = pv.compute_verdict(bars, _flow(bars, [0.0] * 30), _dip_row(price=bars[-1]["close"]))
    assert v["votes"]["volume"] == -1


def test_pullback_lonely_drop_votes_negative_sector():
    bars = _bars(_falling())
    v = pv.compute_verdict(bars, _flow(bars, [0.0] * 30),
                           _dip_row(price=bars[-1]["close"], board_pct=0.5, excess=-3.5))
    assert v["votes"]["sector"] == -1


def test_pullback_sector_missing_is_none():
    bars = _bars(_falling())
    v = pv.compute_verdict(bars, _flow(bars, [0.0] * 30), _dip_row(price=bars[-1]["close"], board_pct=None))
    assert v["votes"]["sector"] is None


def test_lonely_pull_votes_negative_sector():
    bars = _bars(_rising())
    v = pv.compute_verdict(bars, _flow(bars, [0.0] * 30),
                           _row(pct_chg=5.0, board_pct=-0.5, excess=5.5))
    assert v["votes"]["sector"] == -1


def test_sector_missing_is_none():
    bars = _bars(_rising())
    v = pv.compute_verdict(bars, _flow(bars, [0.0] * 30), _row(board_pct=None, excess=None))
    assert v["votes"]["sector"] is None


# ---------------------------------------------------------------- 涨停分支

def _sealed_series(pattern, limit=11.0, start=(10, 0)):
    """pattern: 每分钟 'S'=收在涨停 / 'B'=收在涨停下（炸板）/ 'U'=未触板上涨段。"""
    closes = []
    for i, ch in enumerate(pattern):
        if ch == "S":
            closes.append(limit)
        elif ch == "B":
            closes.append(round(limit - 0.15, 2))
        else:
            closes.append(round(10.5 + 0.01 * i, 3))
    avgs = [10.6] * len(closes)
    return _bars(closes, avgs=avgs, start=start)


def test_sealed_branch_broken_for_ten_minutes_votes_negative():
    bars = _sealed_series("U" * 10 + "S" * 8 + "B" * 12)
    v = pv.compute_verdict(bars, None, _row(price=bars[-1]["close"], high=11.0))
    assert v["branch"] == "sealed"
    assert v["votes"]["seal"] == -1
    assert "flow" not in v["votes"] and "volume" not in v["votes"]


def test_sealed_branch_quick_reseal_is_neutral_after_downgrade():
    """2026-12-14 L2 审计：取消 seal=+1 看多加分，快速回封与早盘稳封均归中性 0，不误发真拉。"""
    bars = _sealed_series("U" * 10 + "S" * 5 + "B" * 4 + "S" * 11)
    v = pv.compute_verdict(bars, None, _row(price=11.0, high=11.0, seal_amount=2e8))
    assert v["votes"]["seal"] == 0
    assert v["verdict"] == "doubt"


def test_sealed_branch_shrinking_seal_votes_negative():
    bars = _sealed_series("U" * 10 + "S" * 20)
    v = pv.compute_verdict(bars, None, _row(price=11.0, high=11.0, seal_amount=1e8,
                                            seal_shrink_pct=45.0))
    assert v["votes"]["seal"] == -1


def test_sealed_branch_late_small_seal_votes_negative():
    bars = _sealed_series("U" * 25 + "S" * 5, start=(14, 10))   # 14:35 首封
    v = pv.compute_verdict(bars, None, _row(price=11.0, high=11.0, seal_amount=0.3e8))
    assert v["votes"]["seal"] == -1


def test_sealed_branch_early_stable_seal_is_neutral_not_real():
    bars = _sealed_series("U" * 5 + "S" * 25, start=(9, 40))
    v = pv.compute_verdict(bars, None, _row(price=11.0, high=11.0, seal_amount=3e8,
                                            seal_shrink_pct=5.0))
    assert v["votes"]["seal"] == 0
    assert v["verdict"] == "doubt"


def test_sealed_trap_needs_second_negative():
    bars = _sealed_series("U" * 10 + "S" * 8 + "B" * 12)
    v = pv.compute_verdict(bars, None, _row(price=bars[-1]["close"], high=11.0,
                                            pct_chg=8.0, board_pct=-1.0, excess=9.0))
    assert v["votes"]["seal"] == -1 and v["votes"]["sector"] == -1
    assert v["verdict"] == "trap"


# ---------------------------------------------------------------- chip 映射

@pytest.mark.parametrize("verdict,label,level", [
    ("real", "真拉", "up"), ("doubt", "存疑", "warn"),
    ("trap", "疑似诱多", "down"), ("unknown", "判不了", "warn"), ("flat", "未拉升", "flat"),
    ("dump", "疑似出货", "down"), ("washout", "疑似洗盘(已降级)", "warn"), ("pullback_doubt", "回落存疑", "warn"),
])
def test_signal_mapping(verdict, label, level):
    sig = pv.verdict_signal({"verdict": verdict, "votes": {"flow": -1, "vwap": None},
                             "branch": "normal"})
    assert sig["key"] == "verdict"
    assert sig["label"] == label and sig["level"] == level
    assert "资金−" in sig["detail"] and "均价?" in sig["detail"]


# ---------------------------------------------------------------- 分钟数据解析

def test_parse_minute_flow_and_trends():
    flow = pv.parse_minute_flow({"data": {"klines": [
        "2026-11-04 09:31,63832592.0,-14700.0,-63965588.0,11570020.0,52262572.0",
        "2026-11-04 09:32,62391011.0,-62067.0,-62624924.0,51208179.0,11182832.0",
    ]}})
    assert [{"t": p["t"], "main": p["main"]} for p in flow] == [
        {"t": "09:31", "main": 63832592.0}, {"t": "09:32", "main": 62391011.0}]
    bars = pv.parse_trends({"data": {"trends": [
        "2026-11-03 14:59,9.0,9.1,9.2,8.9,100,1e6,9.05",
        "2026-11-04 09:30,10.0,10.1,10.2,9.9,200,2e6,10.05",
        "2026-11-04 09:31,10.1,10.2,10.3,10.0,300,3e6,10.1",
    ]}})
    assert [b["t"] for b in bars] == ["09:30", "09:31"]      # 只取最新交易日
    assert bars[-1] == {"t": "09:31", "open": 10.1, "close": 10.2, "high": 10.3,
                        "low": 10.0, "vol": 300.0, "amount": 3e6, "avg": 10.1}


def test_parse_minute_flow_rejects_empty():
    with pytest.raises(ValueError):
        pv.parse_minute_flow({"data": {"klines": []}})


# ---------------------------------------------------------------- 台账

@pytest.fixture
def conn_factory(tmp_path):
    db = tmp_path / "ledger.db"

    def factory():
        conn = sqlite3.connect(db)
        conn.row_factory = sqlite3.Row
        return conn
    pv.reset_ledger_memory()
    return factory


def _entry(code="600001", verdict="trap", hhmm="10:30", price=10.0):
    return {"code": code, "name": "测试", "verdict": {"verdict": verdict, "votes": {"flow": -1},
                                                     "branch": "normal", "hhmm": hhmm, "price": price}}


def _rows(factory):
    conn = factory()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM watch_verdict_ledger ORDER BY id")]
    finally:
        conn.close()


def test_ledger_appends_only_on_change(conn_factory):
    pv.record_verdicts([_entry()], "2026-11-03", "watch", conn_factory)
    pv.record_verdicts([_entry(hhmm="10:31")], "2026-11-03", "watch", conn_factory)
    pv.record_verdicts([_entry(verdict="doubt", hhmm="10:32")], "2026-11-03", "watch", conn_factory)
    rows = _rows(conn_factory)
    assert [r["verdict"] for r in rows] == ["trap", "doubt"]
    assert rows[0]["hhmm"] == "10:30"


def test_ledger_hydrates_after_restart(conn_factory):
    pv.record_verdicts([_entry()], "2026-11-03", "watch", conn_factory)
    pv.reset_ledger_memory()                         # 模拟进程重启
    pv.record_verdicts([_entry(hhmm="10:40")], "2026-11-03", "watch", conn_factory)
    assert len(_rows(conn_factory)) == 1


def test_ledger_sources_are_independent(conn_factory):
    pv.record_verdicts([_entry()], "2026-11-03", "watch", conn_factory)
    pv.record_verdicts([_entry()], "2026-11-03", "leader", conn_factory)
    assert [r["source"] for r in _rows(conn_factory)] == ["watch", "leader"]


# ---------------------------------------------------------------- 结算

def _bars_by_code(table):
    return lambda code, date_iso: table.get(code, [])


def _cal(after, elapsed):
    return {"trade_dates_after": lambda d, n: after[:n], "elapsed_through": lambda: elapsed}


def test_settle_t1_open_net_of_cost(conn_factory):
    pv.record_verdicts([_entry(price=10.0)], "2026-11-03", "watch", conn_factory)
    bars = {"600001": [
        {"date": "2026-11-03", "open": 9.8, "close": 10.5},
        {"date": "2026-11-04", "open": 10.0, "close": 10.2},
    ]}
    out = pv.settle_verdicts(conn_factory, _bars_by_code(bars),
                             **_cal(["2026-11-04"], "2026-11-04"))
    assert out == {"pending": 1, "settled": 1}
    row = _rows(conn_factory)[0]
    assert row["settled"] == 1
    assert row["t1_ret_net"] == pytest.approx(2.0 - pv.VERDICT_ROUND_TRIP_COST_PCT)
    assert row["obs_ret_close"] == pytest.approx(5.0)   # 判词价 10 → 当日收 10.5，观察口径单列


def test_settle_skips_suspended_t1_without_rolling(conn_factory):
    pv.record_verdicts([_entry()], "2026-11-03", "watch", conn_factory)
    bars = {"600001": [
        {"date": "2026-11-03", "open": 9.8, "close": 10.5},
        {"date": "2026-11-05", "open": 10.0, "close": 10.2},   # T+1(11-04) 停牌，后一日不得顶替
    ]}
    out = pv.settle_verdicts(conn_factory, _bars_by_code(bars),
                             **_cal(["2026-11-04", "2026-11-05"], "2026-11-05"))
    assert out["settled"] == 0
    assert _rows(conn_factory)[0]["settled"] == 0


def test_settle_skips_flat_like_unknown(conn_factory):
    """未拉升不是判断，不进 T+1 结算；战绩里单列计数。"""
    pv.record_verdicts([_entry(verdict="flat")], "2026-11-03", "watch", conn_factory)
    bars = {"600001": [{"date": "2026-11-03", "open": 9.8, "close": 10.5},
                       {"date": "2026-11-04", "open": 10.0, "close": 10.2}]}
    out = pv.settle_verdicts(conn_factory, _bars_by_code(bars), **_cal(["2026-11-04"], "2026-11-04"))
    assert out == {"pending": 0, "settled": 0}
    flat = pv.verdict_stats(conn_factory)["by_verdict"]["flat"]
    assert flat["label"] == "未拉升" and flat["n_total"] == 1 and flat["n_pending"] == 0


def test_settled_rows_are_immutable(conn_factory):
    pv.record_verdicts([_entry()], "2026-11-03", "watch", conn_factory)
    good = {"600001": [{"date": "2026-11-03", "open": 9.8, "close": 10.5},
                       {"date": "2026-11-04", "open": 10.0, "close": 10.2}]}
    pv.settle_verdicts(conn_factory, _bars_by_code(good), **_cal(["2026-11-04"], "2026-11-04"))
    bad = {"600001": [{"date": "2026-11-03", "open": 9.8, "close": 10.5},
                      {"date": "2026-11-04", "open": 10.0, "close": 5.0}]}
    pv.settle_verdicts(conn_factory, _bars_by_code(bad), **_cal(["2026-11-04"], "2026-11-04"))
    assert _rows(conn_factory)[0]["t1_ret_net"] == pytest.approx(2.0 - pv.VERDICT_ROUND_TRIP_COST_PCT)


# ---------------------------------------------------------------- 战绩

def test_stats_zero_settled_reports_pending_and_null_rates(conn_factory):
    pv.record_verdicts([_entry()], "2026-11-03", "watch", conn_factory)
    stats = pv.verdict_stats(conn_factory)
    trap = stats["by_verdict"]["trap"]
    assert trap["n_settled"] == 0 and trap["n_pending"] == 1
    assert trap["mean_t1_net"] is None and trap["win_rate"] is None


def test_stats_aggregate_settled(conn_factory):
    pv.record_verdicts([_entry(code="600001"), _entry(code="600002")], "2026-11-03", "watch",
                       conn_factory)
    bars = {
        "600001": [{"date": "2026-11-03", "open": 9.8, "close": 10.0},
                   {"date": "2026-11-04", "open": 10.0, "close": 10.2}],
        "600002": [{"date": "2026-11-03", "open": 9.8, "close": 10.0},
                   {"date": "2026-11-04", "open": 10.0, "close": 9.8}],
    }
    pv.settle_verdicts(conn_factory, _bars_by_code(bars), **_cal(["2026-11-04"], "2026-11-04"))
    trap = pv.verdict_stats(conn_factory)["by_verdict"]["trap"]
    assert trap["n_settled"] == 2 and trap["days"] == 1
    assert trap["mean_t1_net"] == pytest.approx(0.0 - pv.VERDICT_ROUND_TRIP_COST_PCT)
    assert trap["win_rate"] == pytest.approx(50.0)


# ---------------------------------------------------------------- 快照接入

def _enable(monkeypatch, trends_by_code, flow_by_code):
    monkeypatch.setattr(pv, "VERDICT_ENABLED", True)

    def trends(code):
        value = trends_by_code[code]
        if isinstance(value, Exception):
            raise value
        return value

    def flow(code):
        value = flow_by_code[code]
        if isinstance(value, Exception):
            raise value
        return value
    monkeypatch.setattr(pv, "fetch_trends", trends)
    monkeypatch.setattr(pv, "fetch_minute_flow", flow)


def test_attach_verdicts_prepends_chip_and_discloses_gap(monkeypatch, conn_factory):
    closes = _rising()
    bars = _bars(closes, avgs=[c + 0.05 for c in closes])        # 压在均价下
    _enable(monkeypatch,
            {"600001": bars, "600002": bars},
            {"600001": _flow(bars, [0.0 - i * (0.5e8 / 29) for i in range(30)]),   # 资金背离 → 诱多
             "600002": RuntimeError("fflow 断供")})
    stocks = [
        {"code": "600001", "name": "甲", "price": 10.29, "suspended": False, "pct_chg": 2.0,
         "board_pct": 1.0, "excess": 1.0, "limit_up": 11.0, "signals": [{"key": "surge"}]},
        {"code": "600002", "name": "乙", "price": 10.29, "suspended": False, "pct_chg": 2.0,
         "board_pct": 1.0, "excess": 1.0, "signals": []},
        {"code": "600003", "name": "停", "suspended": True, "signals": []},
    ]
    payload = {"today": "2026-11-03", "in_session": True, "source_gaps": []}
    pv.attach_verdicts(stocks, payload, "watch", conn_factory)

    assert stocks[0]["signals"][0]["key"] == "verdict"
    assert stocks[0]["signals"][0]["label"] == "疑似诱多"
    assert stocks[0]["signals"][1] == {"key": "surge"}            # 原信号不动，只前插
    assert stocks[1]["verdict"]["verdict"] == "unknown"           # 资金失败 → fail-closed
    assert stocks[1]["signals"] == []                             # 判不了不占行位（2026-11-10）
    assert stocks[2]["signals"] == []                              # 停牌不判
    assert payload["source_gaps"] == ["minute_data"]
    assert {r["code"] for r in _rows(conn_factory)} == {"600001", "600002"}


def test_attach_verdicts_keeps_non_actionable_verdicts_off_the_row(monkeypatch, conn_factory):
    """2026-11-10「信号灯要实用」：存疑/未拉升/判不了只写 row.verdict 与台账，不占行位。"""
    flat = _bars([10.0] * 30)
    _enable(monkeypatch, {"600001": flat}, {"600001": _flow(flat, [0.0] * 30)})
    stocks = [{"code": "600001", "name": "甲", "price": 10.0, "suspended": False, "pct_chg": 0.0,
               "board_pct": 0.5, "excess": -0.5, "limit_up": 11.0, "signals": [{"key": "dive"}]}]
    payload = {"today": "2026-11-03", "in_session": True, "source_gaps": []}
    pv.attach_verdicts(stocks, payload, "watch", conn_factory)
    assert stocks[0]["verdict"]["verdict"] == "flat"
    assert stocks[0]["signals"] == [{"key": "dive"}]
    assert [r["verdict"] for r in _rows(conn_factory)] == ["flat"]


def test_attach_verdicts_dump_lights_up_washout_stays_off(monkeypatch, conn_factory):
    dump_closes = _falling()
    dump = _bars(dump_closes, avgs=[c + 0.05 for c in dump_closes])
    calm = _bars(_falling())
    _enable(monkeypatch, {"600001": dump, "600002": calm},
            {"600001": _flow(dump, [0.0 - i * (0.5e8 / 29) for i in range(30)]),
             "600002": _flow(calm, [0.0] * 30)})
    base = {"price": 9.71, "suspended": False, "pct_chg": -2.0, "board_pct": -1.5, "excess": -0.5,
            "limit_up": 11.0, "signals": []}
    stocks = [{"code": "600001", "name": "甲", **base}, {"code": "600002", "name": "乙", **base}]
    pv.attach_verdicts(stocks, {"today": "2026-11-11", "in_session": True, "source_gaps": []},
                       "watch", conn_factory)
    assert stocks[0]["signals"][0]["label"] == "疑似出货"
    assert stocks[1]["verdict"]["branch"] == "pullback"
    assert stocks[1]["verdict"]["verdict"] in {"washout", "pullback_doubt"}
    assert stocks[1]["signals"] == []


def test_attach_verdicts_emit_signal_false_keeps_row_and_ledger_only(monkeypatch, conn_factory):
    """2026-12-09 自选页 emit_signal=False：可执行判词也不插 chip，row.verdict 与台账照旧
    （自选页 signals 行位让给做T v3.1 引擎）；龙头页默认 True 不变。"""
    closes = _rising()
    bars = _bars(closes, avgs=[c + 0.05 for c in closes])
    flow = _flow(bars, [0.0 - i * (0.5e8 / 29) for i in range(30)])
    _enable(monkeypatch, {"600001": bars}, {"600001": flow})
    base = {"price": closes[-1], "suspended": False, "pct_chg": 2.0, "board_pct": 1.0,
            "excess": 1.0, "limit_up": 11.0, "signals": [{"key": "t0_sell"}]}
    quiet = [{"code": "600001", "name": "甲", **base}]
    pv.attach_verdicts(quiet, {"today": "2026-12-09", "in_session": True, "source_gaps": []},
                       "watch", conn_factory, emit_signal=False)
    assert quiet[0]["verdict"]["verdict"] == "trap"
    assert quiet[0]["signals"] == [{"key": "t0_sell"}]

    loud = [{"code": "600001", "name": "甲", **base}]
    pv.reset_ledger_memory()
    pv.attach_verdicts(loud, {"today": "2026-12-09", "in_session": True, "source_gaps": []},
                       "leader", conn_factory)
    assert [s["key"] for s in loud[0]["signals"]] == ["verdict", "t0_sell"]
    assert {r["verdict"] for r in _rows(conn_factory)} == {"trap"}


def test_stats_have_pullback_buckets(conn_factory):
    by = pv.verdict_stats(conn_factory)["by_verdict"]
    assert {by[k]["label"] for k in ("dump", "washout", "pullback_doubt")} == {"疑似出货", "疑似洗盘(已降级)", "回落存疑"}


def test_attach_verdicts_skips_outside_session(monkeypatch, conn_factory):
    bars = _bars(_rising())
    _enable(monkeypatch, {"600001": bars}, {"600001": _flow(bars, [0.0] * 30)})
    stocks = [{"code": "600001", "price": 10.0, "suspended": False, "signals": []}]
    pv.attach_verdicts(stocks, {"today": "2026-11-03", "in_session": False}, "watch", conn_factory)
    assert stocks[0]["signals"] == []


def test_attach_verdicts_disabled_by_default_in_tests(conn_factory):
    stocks = [{"code": "600001", "price": 10.0, "suspended": False, "signals": []}]
    pv.attach_verdicts(stocks, {"today": "2026-11-03", "in_session": True}, "watch", conn_factory)
    assert stocks[0]["signals"] == []


def test_build_snapshot_carries_verdict(monkeypatch, tmp_path):
    import market_sources
    import watchlist_monitor as wm

    db = tmp_path / "watch.db"

    def fake_conn():
        conn = sqlite3.connect(db)
        conn.row_factory = sqlite3.Row
        return conn
    monkeypatch.setattr(wm, "get_conn", fake_conn)
    conn = sqlite3.connect(db)
    wm._ensure_table(conn)
    conn.execute("INSERT INTO watchlist_stocks (code, name, industry, added_at) "
                 "VALUES ('600519', '贵州茅台', '白酒', '2026-11-03T09:00:00')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(market_sources, "_is_calendar_trading_day", lambda now: True)
    monkeypatch.setattr(market_sources, "_is_intraday_window", lambda now: True)
    monkeypatch.setattr(wm, "_batch_quotes", lambda codes: {"600519": {
        "f2": 10.29, "f3": 2.0, "f12": "600519", "f14": "贵州茅台", "f100": "白酒Ⅱ"}})
    monkeypatch.setattr(wm, "board_index", lambda: {"白酒": {"code": "", "pct": 1.0, "fund_yi": None}})
    monkeypatch.setattr(wm, "_fill_board_codes", lambda watch: watch)
    monkeypatch.setattr(wm, "fetch_order_book", lambda code, timeout=8.0: {
        "limit_up": 11.0, "limit_down": 9.0, "avg_price": 10.2,
    })
    monkeypatch.setattr(wm, "minute_flow_for", lambda code, today: {})
    monkeypatch.setattr(wm, "flow_history", lambda code: [])
    monkeypatch.setattr(wm, "board_fund_window_map", lambda: {})
    monkeypatch.setattr(wm, "_line_sector_for", lambda industry, today: None)
    monkeypatch.setattr(wm, "_attach_rule_section", lambda *a, **k: None)
    pv.reset_ledger_memory()
    bars = _bars(_rising())
    _enable(monkeypatch, {"600519": bars}, {"600519": _flow(bars, [0.0] * 30)})

    payload = wm._build_snapshot()
    row = payload["stocks"][0]
    assert row["verdict"]["verdict"] in {"real", "doubt", "trap", "unknown", "flat"}
    # 2026-12-09：自选页 emit_signal=False，判词只落 row.verdict 与台账，不再插 chip
    assert "verdict" not in {s["key"] for s in row["signals"]}
    assert {r["verdict"] for r in _rows(fake_conn)} == {row["verdict"]["verdict"]}


def test_minute_fetch_walks_numbered_push2_domains(monkeypatch):
    """判词分时/分钟资金流域链（2026-11-11 盘中实测：push2/push2delay 双主域
    逐请求被掐、判词当日 163 次 verdict_trends_failed，而 1/12/15.push2 编号域
    活）——与盯单 ulist 同款五域链，任一域通即出判词；腾讯兜底也挂才抛。"""
    import emhttp
    import minute_archive

    seen: list[list[str]] = []

    def fake_first_ok(urls, **kwargs):
        seen.append(list(urls))
        raise RuntimeError("全挂")

    monkeypatch.setattr(emhttp, "get_json_first_ok", fake_first_ok)
    monkeypatch.setattr(minute_archive, "fetch_tx", lambda code: (_ for _ in ()).throw(RuntimeError("tx 挂")))
    monkeypatch.setattr(pv, "_minute_cache", {})
    for fetch in (pv.fetch_trends, pv.fetch_minute_flow):
        with pytest.raises(RuntimeError):
            fetch("300189")
    for urls in seen:
        hosts = {u.split("/api/")[0] for u in urls}
        assert {
            "https://push2.eastmoney.com", "https://push2delay.eastmoney.com",
            "https://1.push2.eastmoney.com", "https://12.push2.eastmoney.com",
            "https://15.push2.eastmoney.com",
        } <= hosts


# ---------------------------------------------------------------- 腾讯 minute 兜底（2026-12-09）

def _tx_bars():
    # [HH:MM, 收, 高|None, 低|None, 量(手), 额(元)]；09:30 竞价已并入 09:31
    return [
        ["09:31", 10.0, None, None, 100.0, 100_000.0],
        ["09:32", 10.2, 10.3, 10.1, 200.0, 204_000.0],
    ]


def test_trends_from_tx_shapes_like_parse_trends(monkeypatch):
    import minute_archive

    monkeypatch.setattr(minute_archive, "fetch_tx", lambda code: ("2026-12-09", _tx_bars()))
    bars = pv._trends_from_tx("600001")
    assert bars == [
        # 累计额÷累计量(手)÷100：100000÷100÷100 = 10.0；高/低缺用收兜底，open=close
        {"t": "09:31", "open": 10.0, "close": 10.0, "high": 10.0, "low": 10.0,
         "vol": 100.0, "amount": 100_000.0, "avg": 10.0},
        # (100000+204000)÷300÷100 = 10.1333…；有高低价照用
        {"t": "09:32", "open": 10.2, "close": 10.2, "high": 10.3, "low": 10.1,
         "vol": 200.0, "amount": 204_000.0, "avg": pytest.approx(10.1333, abs=1e-4)},
    ]
    # 判词纯函数可直接消费兜底形态
    v = pv.compute_verdict(bars, None, _row(price=10.2))
    assert v["verdict"] == "unknown" and v["hhmm"] == "09:32"   # 不足 15 根 fail-closed


def test_trends_from_tx_avg_fallbacks_without_amount(monkeypatch):
    import minute_archive

    no_amount = [["09:31", 10.0, None, None, 100.0, 0.0], ["09:32", 10.2, None, None, 200.0, 0.0]]
    monkeypatch.setattr(minute_archive, "fetch_tx", lambda code: ("2026-12-09", no_amount))
    bars = pv._trends_from_tx("600001")
    assert bars[0]["avg"] == 10.0
    assert bars[1]["avg"] == pytest.approx((10.0 * 100 + 10.2 * 200) / 300)

    dead = [["09:31", 10.0, None, None, 0.0, 0.0], ["09:32", 10.2, None, None, 0.0, 0.0]]
    monkeypatch.setattr(minute_archive, "fetch_tx", lambda code: ("2026-12-09", dead))
    assert [b["avg"] for b in pv._trends_from_tx("600001")] == [10.0, 10.2]


@pytest.mark.parametrize("tx_value, message", [
    (("2026-12-09", []), "empty tx trends"),
    (ValueError("empty tx minute"), "empty tx minute"),
])
def test_trends_from_tx_empty_raises(monkeypatch, tx_value, message):
    import minute_archive

    def fake_fetch(code):
        if isinstance(tx_value, Exception):
            raise tx_value
        return tx_value
    monkeypatch.setattr(minute_archive, "fetch_tx", fake_fetch)
    with pytest.raises(ValueError, match=message):
        pv._trends_from_tx("600001")


def test_fetch_trends_falls_back_to_tx_when_eastmoney_down(monkeypatch):
    import emhttp
    import minute_archive

    calls = {"em": 0, "tx": 0}

    def fake_first_ok(urls, **kwargs):
        calls["em"] += 1
        raise OSError("push2 全族被掐")

    def fake_fetch_tx(code):
        calls["tx"] += 1
        return ("2026-12-09", _tx_bars())

    monkeypatch.setattr(emhttp, "get_json_first_ok", fake_first_ok)
    monkeypatch.setattr(minute_archive, "fetch_tx", fake_fetch_tx)
    monkeypatch.setattr(pv, "_minute_cache", {})
    bars = pv.fetch_trends("600001")
    assert [b["t"] for b in bars] == ["09:31", "09:32"]
    assert calls == {"em": 1, "tx": 1}
    assert pv.fetch_trends("600001") is bars          # 兜底结果同样走 60s 缓存
    assert calls == {"em": 1, "tx": 1}


def test_fetch_trends_both_families_down_raises_eastmoney_error(monkeypatch):
    import emhttp
    import minute_archive

    monkeypatch.setattr(emhttp, "get_json_first_ok", lambda urls, **kw: (_ for _ in ()).throw(OSError("em")))
    monkeypatch.setattr(minute_archive, "fetch_tx", lambda code: (_ for _ in ()).throw(ValueError("tx")))
    monkeypatch.setattr(pv, "_minute_cache", {})
    with pytest.raises(OSError, match="em"):
        pv.fetch_trends("600001")
    verdict, gap = pv.verdict_for_row({"code": "600001", "price": 10.0})
    assert verdict["verdict"] == "unknown" and gap is True   # fail-closed 不默认真拉
