# -*- coding: utf-8 -*-
"""盯单 14:30 / 14:50 主力撤退提醒（2026-11-10）：判定纯函数、消息、调度窗口、台账结算。

阈值是预注册假设（见 backend/watch_outflow_alert.py 顶部），本文件锁语义不锁阈值正确性。
"""
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import pull_trap_verdict as pv
import watch_outflow_alert as wo

CN = ZoneInfo("Asia/Shanghai")
TODAY = "2026-11-10"


# ---------------------------------------------------------------- 夹具

def _times(end="14:30"):
    """交易分钟：09:31–11:30、13:01–end。"""
    out = []
    for h, m0, m1 in ((9, 31, 59), (10, 0, 59), (11, 0, 30), (13, 1, 59), (14, 0, 59)):
        for m in range(m0, m1 + 1):
            t = f"{h:02d}:{m:02d}"
            if t <= end:
                out.append(t)
    return out


def _series(times, points):
    """分段线性：points=[(hhmm, value), ...]，times 上逐分钟插值。"""
    idx = {t: i for i, t in enumerate(times)}
    anchors = [(idx[t], v) for t, v in points]
    out = []
    for i in range(len(times)):
        for (i0, v0), (i1, v1) in zip(anchors, anchors[1:]):
            if i0 <= i <= i1:
                out.append(v0 + (v1 - v0) * (i - i0) / (i1 - i0) if i1 > i0 else v1)
                break
        else:
            out.append(anchors[-1][1] if i > anchors[-1][0] else anchors[0][1])
    return out


def _day(main_pts, price_pts, *, small_pts=None, xlarge_pts=None, avg=None, end="14:30",
         amount_per=2e6):
    times = _times(end)
    mains = _series(times, main_pts)
    prices = _series(times, price_pts)
    smalls = _series(times, small_pts) if small_pts else [None] * len(times)
    xlarges = _series(times, xlarge_pts) if xlarge_pts else [None] * len(times)
    bars = [{"t": t, "close": p, "high": p, "amount": amount_per,
             "avg": (avg if avg is not None else p)} for t, p in zip(times, prices)]
    flow = [{"t": t, "main": m, "small": s, "mid": None, "large": None, "xlarge": x}
            for t, m, s, x in zip(times, mains, smalls, xlarges)]
    return bars, flow


def _row(price, *, prev_close=10.0, **kw):
    base = {"price": price, "pct_chg": round((price / prev_close - 1) * 100, 2), "high": None,
            "limit_up": round(prev_close * 1.1, 2), "float_mv": 50e8, "seal_shrink_pct": None,
            "flow_days": [], "board_flow_window_yi": None}
    base.update(kw)
    return base


def _assess(bars, flow, row, checkpoint="14:30"):
    return wo.assess(bars, flow, row, checkpoint=checkpoint, today=TODAY)


# ---------------------------------------------------------------- 资金判据

def test_user_case_peak_8000w_left_3000w_is_giveback():
    """用户原例：最多流入 8000 万，下午剩 3000 万 → 跑了 5000 万。"""
    bars, flow = _day([("09:31", 0), ("10:12", 8e7), ("13:01", 8e7), ("14:30", 3e7)],
                      [("09:31", 10.0), ("10:12", 10.6), ("14:30", 10.4)], avg=10.3)
    out = _assess(bars, flow, _row(10.4))
    assert "高位回吐" in out["flags"]
    assert out["metrics"]["peak_main"] == pytest.approx(8e7)
    assert out["metrics"]["peak_t"] == "10:12"
    assert out["metrics"]["giveback"] == pytest.approx(5e7)
    assert out["metrics"]["giveback_pct"] == pytest.approx(62.5)
    assert out["level"] in ("red", "yellow")


def test_turn_negative_is_red():
    bars, flow = _day([("09:31", 0), ("10:00", 5e7), ("13:01", 4e7), ("14:30", -2e7)],
                      [("09:31", 10.0), ("10:00", 10.5), ("14:30", 10.2)], avg=10.3)
    out = _assess(bars, flow, _row(10.2))
    assert "由正转负" in out["flags"]
    assert "高位回吐" not in out["flags"]          # 互斥：转负已涵盖回吐
    assert out["level"] == "red"


def test_price_held_while_main_leaves_is_stealth_distribution():
    """价格托着不跌（不破均价、贴近高点），主力午后持续流出 → 托价出货。"""
    bars, flow = _day([("09:31", 0), ("10:30", 6e7), ("13:01", 6e7), ("14:30", 1e7)],
                      [("09:31", 10.0), ("10:30", 10.5), ("14:30", 10.5)], avg=10.4)
    out = _assess(bars, flow, _row(10.5))
    assert out["flags"]
    assert out["pattern"] == "托价出货"
    assert "午后持续流出" in out["flags"]


def test_price_drop_but_main_stays_is_not_alerted():
    """价跌而主力没走（洗盘/散户恐慌）→ 不提醒。"""
    bars, flow = _day([("09:31", 0), ("10:00", 6e7), ("14:30", 6.2e7)],
                      [("09:31", 10.0), ("10:00", 10.6), ("14:30", 10.1)], avg=10.3)
    out = _assess(bars, flow, _row(10.1))
    assert out["flags"] == []
    assert out["level"] == "none"


def test_selling_into_rally_all_day():
    """全天主力为负而涨幅 ≥2% → 边拉边卖。"""
    bars, flow = _day([("09:31", 0), ("14:30", -4e7)],
                      [("09:31", 10.0), ("14:30", 10.5)], avg=10.3)
    out = _assess(bars, flow, _row(10.5))
    assert "边拉边卖" in out["flags"]


def test_falling_with_heavy_day_outflow_is_alerted():
    """2026-11-11 用户拍板：下跌中全天主力净流出也提醒（宇晶股份实盘 −9068 万 / 6.41 亿 = −14%）。
    上午流完、下午平，只此一条 → 🟡。"""
    bars, flow = _day([("09:31", 0), ("11:30", -9e7), ("14:30", -9e7)],
                      [("09:31", 10.0), ("14:30", 9.7)], avg=9.8, amount_per=3e6)
    out = _assess(bars, flow, _row(9.7))
    assert out["flags"] == ["全天净流出"]
    assert out["metrics"]["day_ratio_pct"] == pytest.approx(-14.3, abs=0.1)
    assert out["level"] == "yellow"
    msg = wo.format_message("14:30", TODAY, [{**out, "code": "002943", "name": "宇晶", "holding": {},
                                              "flow_dirs": ""}], prev=None)
    assert "今日主力 -9000万（占成交 -14%）" in msg


def test_day_outflow_below_ratio_is_not_alerted():
    """−4000 万 / 6.3 亿 ≈ −6%，未到 10% → 不报（实盘 8% 档 7 只持仓响 4 只，太吵）。"""
    bars, flow = _day([("09:31", 0), ("11:30", -4e7), ("14:30", -4e7)],
                      [("09:31", 10.0), ("14:30", 9.8)], avg=9.9, amount_per=3e6)
    assert _assess(bars, flow, _row(9.8))["flags"] == []


def test_rising_day_outflow_stays_selling_into_rally():
    """涨 ≥2% 的全天净流出归「边拉边卖」，不重复记「全天净流出」。"""
    bars, flow = _day([("09:31", 0), ("11:30", -9e7), ("14:30", -9e7)],
                      [("09:31", 10.0), ("14:30", 10.4)], avg=10.2, amount_per=3e6)
    out = _assess(bars, flow, _row(10.4))
    assert "边拉边卖" in out["flags"] and "全天净流出" not in out["flags"]


def test_tail_fast_exit_last_30_minutes():
    bars, flow = _day([("09:31", 0), ("10:00", 3e7), ("14:00", 3e7), ("14:30", 1e7)],
                      [("09:31", 10.0), ("10:00", 10.4), ("14:30", 10.3)], avg=10.2, amount_per=5e6)
    out = _assess(bars, flow, _row(10.3))
    assert "尾段急撤" in out["flags"]               # 2000 万 / 1.5 亿 = 13% ≥ 8%


def test_size_gate_blocks_small_amounts():
    """回吐 60% 但只有 300 万 → 规模门槛挡掉。"""
    bars, flow = _day([("09:31", 0), ("10:00", 5e6), ("14:30", 2e6)],
                      [("09:31", 10.0), ("10:00", 10.5), ("14:30", 10.4)], avg=10.3)
    assert _assess(bars, flow, _row(10.4))["flags"] == []


def test_tiny_opening_peak_is_not_a_peak():
    """2026-11-10 实盘冒烟：600519 开盘 +92 万小尖 → 收盘 −3 亿，被算成「由正转负、回吐 34373%」。
    峰值本身过规模门槛才谈回吐/转负；全天净流出交给其他判据。"""
    bars, flow = _day([("09:31", 0), ("09:32", 9.2e5), ("14:30", -3e8)],
                      [("09:31", 10.0), ("14:30", 10.1)], avg=10.2)
    out = _assess(bars, flow, _row(10.1))
    assert "由正转负" not in out["flags"] and "高位回吐" not in out["flags"]
    assert out["metrics"]["giveback"] == 0
    assert out["flags"]                                   # 午后持续流出等照常报
    msg = wo.format_message("14:30", TODAY, [{**out, "code": "600519", "name": "茅", "holding": {},
                                              "flow_dirs": ""}], prev=None)
    assert "主力峰值" not in msg and "今日主力 -3.00亿" in msg


def test_size_gate_scales_with_float_market_cap():
    """500 亿流通盘：2000 万回吐 < 0.05% 流通市值（2500 万）→ 不报。"""
    bars, flow = _day([("09:31", 0), ("10:00", 3e7), ("14:30", 1e7)],
                      [("09:31", 10.0), ("10:00", 10.5), ("14:30", 10.4)], avg=10.3)
    assert _assess(bars, flow, _row(10.4, float_mv=500e8))["flags"] == []
    assert "高位回吐" in _assess(bars, flow, _row(10.4, float_mv=50e8))["flags"]


# ---------------------------------------------------------------- 加重 / 降级 / 标注

def test_retail_absorbing_boosts_to_red():
    """单条判据 + 散户接盘（小单午后净流入 ≥ 主力流出 50%）→ 🔴。"""
    bars, flow = _day([("09:31", 0), ("10:00", 6e7), ("13:01", 6e7), ("14:30", 2.5e7)],
                      [("09:31", 10.0), ("10:00", 10.5), ("14:30", 10.1)], avg=10.3,
                      small_pts=[("09:31", 0), ("13:01", 0), ("14:30", 3e7)],
                      xlarge_pts=[("09:31", 0), ("13:01", 0), ("14:30", -3e7)])
    out = _assess(bars, flow, _row(10.1))
    assert "散户接盘" in out["boosts"]
    assert "超大单领跑" in out["notes"]
    assert out["level"] == "red"


def test_single_block_drop_downgrades_red_to_yellow():
    """回吐集中在一分钟 → 一笔砸，🔴 降 🟡。"""
    times = _times()
    bars, flow = _day([("09:31", 0), ("10:00", 6e7), ("14:30", 6e7)],
                      [("09:31", 10.0), ("10:00", 10.5), ("14:30", 10.4)], avg=10.3)
    i = times.index("14:10")
    for p in flow[i:]:
        p["main"] = -1e7                              # 14:10 一分钟砸掉 7000 万并转负
    out = _assess(bars, flow, _row(10.4))
    assert "由正转负" in out["flags"]
    assert "一笔砸" in out["notes"]
    assert out["level"] == "yellow"


def test_consecutive_outflow_days_boost():
    bars, flow = _day([("09:31", 0), ("10:00", 6e7), ("14:30", 2.5e7)],
                      [("09:31", 10.0), ("10:00", 10.5), ("14:30", 10.1)], avg=10.3)
    days = [{"date": "2026-11-06", "main_net": -1e7}, {"date": "2026-11-07", "main_net": -2e7},
            {"date": TODAY, "main_net": 2.5e7}]
    out = _assess(bars, flow, _row(10.1, flow_days=days))
    assert "连续流出" in out["boosts"]
    assert out["level"] == "red"


def test_single_flag_is_yellow_and_boost_lifts_to_red():
    """上午已跑完、下午平：只有高位回吐一条 → 🟡；叠加连续流出 → 🔴。"""
    bars, flow = _day([("09:31", 0), ("10:00", 6e7), ("11:30", 2.5e7), ("14:30", 2.5e7)],
                      [("09:31", 10.0), ("10:00", 10.5), ("14:30", 10.1)], avg=10.3)
    alone = _assess(bars, flow, _row(10.1))
    assert alone["flags"] == ["高位回吐"] and alone["boosts"] == []
    assert alone["level"] == "yellow"
    days = [{"date": "2026-11-06", "main_net": -1e7}, {"date": "2026-11-07", "main_net": -2e7}]
    assert _assess(bars, flow, _row(10.1, flow_days=days))["level"] == "red"


def test_board_inflow_marks_lonely_exit():
    bars, flow = _day([("09:31", 0), ("10:00", 6e7), ("14:30", 2.5e7)],
                      [("09:31", 10.0), ("10:00", 10.5), ("14:30", 10.1)], avg=10.3)
    assert "个股独撤" in _assess(bars, flow, _row(10.1, board_flow_window_yi=1.2))["notes"]
    assert "板块同撤" in _assess(bars, flow, _row(10.1, board_flow_window_yi=-1.2))["notes"]


# ---------------------------------------------------------------- 特殊情况

def test_sealed_at_limit_skips_fund_rules():
    bars, flow = _day([("09:31", 0), ("10:00", 6e7), ("14:30", -3e7)],
                      [("09:31", 10.0), ("10:00", 11.0), ("14:30", 11.0)], avg=10.8)
    out = _assess(bars, flow, _row(11.0))
    assert out["flags"] == [] and out["level"] == "none"
    assert "封板中" in out["notes"]
    shrink = _assess(bars, flow, _row(11.0, seal_shrink_pct=55.0))
    assert shrink["level"] == "yellow" and shrink["pattern"] == "封单缩水"


@pytest.mark.parametrize("mutate", [
    lambda b, f, r: ([], f, r),                       # 分时缺
    lambda b, f, r: (b, None, r),                     # 资金缺
    lambda b, f, r: (b, f[:20], r),                   # 资金点不足
    lambda b, f, r: (b, f, {**r, "limit_up": None}),  # 分不清封板
])
def test_missing_data_is_unknown(mutate):
    bars, flow = _day([("09:31", 0), ("10:00", 6e7), ("14:30", -3e7)],
                      [("09:31", 10.0), ("14:30", 10.4)])
    b, f, r = mutate(bars, flow, _row(10.4))
    assert _assess(b, f, r)["level"] == "unknown"


def test_checkpoint_ignores_later_points():
    bars, flow = _day([("09:31", 0), ("10:00", 6e7), ("14:30", 6e7), ("14:50", -3e7)],
                      [("09:31", 10.0), ("10:00", 10.5), ("14:50", 10.4)], avg=10.3, end="14:50")
    assert _assess(bars, flow, _row(10.4), checkpoint="14:30")["level"] == "none"
    assert _assess(bars, flow, _row(10.4), checkpoint="14:50")["level"] == "red"


# ---------------------------------------------------------------- 消息

def _result(code, level, **kw):
    base = {"code": code, "name": f"票{code}", "level": level, "pattern": "明撤", "flags": ["高位回吐"],
            "boosts": [], "notes": [], "metrics": {"pct_chg": 4.0, "high_pct": 6.0, "peak_main": 8e7,
                                                   "peak_t": "10:12", "cur_main": 3e7, "giveback": 5e7,
                                                   "giveback_pct": 62.5},
            "holding": {"cost": 12.3, "stop": 11.8}, "flow_dirs": "++-"}
    base.update(kw)
    return base


def test_message_lists_alerts_red_first_with_disclaimer():
    msg = wo.format_message("14:30", TODAY, [
        _result("600002", "yellow"), _result("600001", "red", pattern="托价出货"),
        _result("600003", "none"), _result("600004", "unknown", reason="分钟资金缺"),
    ], prev=None)
    assert msg.index("600001") < msg.index("600002")
    assert "托价出货" in msg and "8000万" in msg and "62%" in msg
    assert "成本 12.30" in msg and "止损 11.80" in msg
    assert "判不了" in msg and "600004" in msg
    assert "其余 1 只正常" in msg
    assert msg.rstrip().endswith("风险提示，不是卖出指令")


def test_message_all_normal_is_short():
    msg = wo.format_message("14:30", TODAY, [_result("600001", "none")], prev=None)
    assert "监控 1 只均无撤退迹象" in msg
    assert "风险提示，不是卖出指令" in msg


def test_recheck_tags_against_1430():
    msg = wo.format_message("14:50", TODAY, [
        _result("600001", "red"), _result("600002", "red"), _result("600003", "yellow"),
        _result("600004", "none"),
    ], prev={"600001": "yellow", "600002": "red", "600004": "red"})
    line ={c: next(ln for ln in msg.splitlines() if c in ln) for c in ("600001", "600002", "600003")}
    assert "[升级]" in line["600001"]
    assert "[持续]" in line["600002"]
    assert "[新增]" in line["600003"]
    assert "已缓和" in msg and "600004" in msg


# ---------------------------------------------------------------- 调度窗口

@pytest.mark.parametrize("hhmm,slot", [
    ("14:29", None), ("14:30", "14:30"), ("14:44", "14:30"), ("14:45", None),
    ("14:50", "14:50"), ("14:59", "14:50"), ("15:00", None),
])
def test_due_slot_in_beijing_time(hhmm, slot):
    h, m = map(int, hhmm.split(":"))
    assert wo.due_slot(datetime(2026, 11, 10, h, m, tzinfo=CN)) == slot


def test_due_slot_converts_foreign_timezone():
    """后端进程可能跑在美西：按北京时间判断窗口。"""
    pst = datetime(2026, 11, 9, 22, 35, tzinfo=ZoneInfo("America/Los_Angeles"))   # = 北京 11-10 14:35
    assert wo.due_slot(pst) == "14:30"


def test_pending_slot_skips_done_recorded_and_holidays():
    now = datetime(2026, 11, 10, 14, 31, tzinfo=CN)
    yes, no = (lambda *_: True), (lambda *_: False)
    assert wo.pending_slot(now, set(), is_trading_day=yes, recorded=no) == "14:30"
    assert wo.pending_slot(now, {(TODAY, "14:30")}, is_trading_day=yes, recorded=no) is None
    assert wo.pending_slot(now, set(), is_trading_day=no, recorded=no) is None
    assert wo.pending_slot(now, set(), is_trading_day=yes, recorded=yes) is None


# ---------------------------------------------------------------- 编排 + 台账

@pytest.fixture
def conn_factory(tmp_path):
    db = tmp_path / "t.db"
    conn = sqlite3.connect(db)
    conn.execute("""CREATE TABLE reviews (id INTEGER PRIMARY KEY, symbol TEXT, name TEXT,
                    review_date TEXT, position_status TEXT, holding_cost REAL, stop_price REAL)""")
    conn.execute("""CREATE TABLE watchlist_stocks (
                    code TEXT PRIMARY KEY, name TEXT, industry TEXT, added_at TEXT)""")
    conn.executemany(
        "INSERT INTO reviews (symbol, name, review_date, position_status, holding_cost, stop_price)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        [("600001", "持仓甲", "2026-11-05", "holding", 10.0, 9.5),
         ("600002", "已清乙", "2026-11-05", "holding", 8.0, 7.5),
         ("600002", "已清乙", "2026-11-07", "exited", None, None),
         ("600003", "持仓丙", "2026-11-06", "holding", 20.0, 18.0),
         ("600006", "已删丁", "2026-11-05", "holding", 30.0, 28.0)],
    )
    conn.executemany(
        "INSERT INTO watchlist_stocks (code, name, industry, added_at) VALUES (?, ?, ?, ?)",
        [("600001", "持仓甲", "", "2026-11-05T09:00:00+08:00"),
         ("600003", "持仓丙", "", "2026-11-06T09:00:00+08:00"),
         ("600004", "新增观察", "", "2026-11-10T09:00:00+08:00")],
    )
    conn.commit()
    conn.close()

    def factory():
        c = sqlite3.connect(db)
        c.row_factory = sqlite3.Row
        return c
    return factory


def _alert_stub(monkeypatch):
    import intraday_alerts

    sent = []

    def claim(trade_date, alert_key, level, event_key, message, now=None):
        sent.append({"date": trade_date, "key": alert_key, "level": level, "message": message})
        return {"action": "send", "message": message}
    monkeypatch.setattr(intraday_alerts, "_claim_alert", claim)
    monkeypatch.setattr(intraday_alerts, "_handle_claim", lambda *a, **k: "send")
    return sent


def _fetchers():
    out_bars, out_flow = _day([("09:31", 0), ("10:00", 6e7), ("13:01", 6e7), ("14:30", 1e7)],
                              [("09:31", 10.0), ("10:00", 10.5), ("14:30", 10.5)], avg=10.4)
    ok_bars, ok_flow = _day([("09:31", 0), ("14:30", 3e7)], [("09:31", 20.0), ("14:30", 20.4)])

    def minute(code):
        if code == "600001":
            return out_bars, out_flow
        return ok_bars, ok_flow

    def rows(holdings, today):
        return {"600001": _row(10.5), "600003": _row(20.4, prev_close=20.0),
                "600004": _row(30.6, prev_close=30.0)}
    return rows, minute


def _ledger(factory):
    c = factory()
    try:
        return [dict(r) for r in c.execute("SELECT * FROM watch_outflow_ledger ORDER BY id")]
    finally:
        c.close()


def test_run_check_current_watchlist_ledger_and_single_push(conn_factory, monkeypatch):
    sent = _alert_stub(monkeypatch)
    rows, minute = _fetchers()
    now = datetime(2026, 11, 10, 14, 30, 20, tzinfo=CN)
    summary = wo.run_check("14:30", now, conn_factory=conn_factory, rows_builder=rows,
                           minute_fetcher=minute)
    ledger = _ledger(conn_factory)
    assert {r["code"] for r in ledger} == {"600001", "600003", "600004"}
    lv = {r["code"]: r["level"] for r in ledger}
    assert lv["600001"] in ("red", "yellow") and lv["600003"] == "none"
    assert len(sent) == 1 and sent[0]["key"] == "watch_outflow:14:30"
    assert "持仓甲" in sent[0]["message"] and "成本 10.00" in sent[0]["message"]
    assert summary["alerts"] == 1
    assert wo.slot_recorded(conn_factory, TODAY, "14:30")


def test_targets_follow_current_watchlist_instead_of_stale_holdings(conn_factory):
    targets = wo._targets(conn_factory)

    assert [target["code"] for target in targets] == ["600001", "600003", "600004"]
    assert targets[0]["cost"] == 10.0 and targets[0]["stop"] == 9.5
    assert targets[2]["name"] == "新增观察"
    assert targets[2]["cost"] is None and targets[2]["stop"] is None

    conn = conn_factory()
    conn.executemany(
        "INSERT INTO reviews (symbol, name, review_date, position_status, holding_cost, stop_price)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        [("600005", "复盘旧名", "2026-11-05", "holding", 8.0, 7.5),
         ("600005", "复盘旧名", "2026-11-07", "exited", 8.0, 7.5)],
    )
    conn.execute(
        "INSERT INTO watchlist_stocks (code, name, industry, added_at)"
        " VALUES ('600005', '当前监控名', '', '2026-11-10T10:00:00+08:00')"
    )
    conn.commit()
    conn.close()
    targets = wo._targets(conn_factory)

    exited = next(target for target in targets if target["code"] == "600005")
    assert exited["name"] == "当前监控名"
    assert exited["cost"] is None and exited["stop"] is None


def test_run_check_recheck_reads_1430_ledger(conn_factory, monkeypatch):
    sent = _alert_stub(monkeypatch)
    rows, minute = _fetchers()
    wo.run_check("14:30", datetime(2026, 11, 10, 14, 30, tzinfo=CN), conn_factory=conn_factory,
                 rows_builder=rows, minute_fetcher=minute)
    wo.run_check("14:50", datetime(2026, 11, 10, 14, 50, tzinfo=CN), conn_factory=conn_factory,
                 rows_builder=rows, minute_fetcher=minute)
    assert sent[1]["key"] == "watch_outflow:14:50"
    assert "[持续]" in sent[1]["message"]


def test_run_check_fetch_failure_is_unknown(conn_factory, monkeypatch):
    sent = _alert_stub(monkeypatch)
    rows, _ = _fetchers()

    def boom(code):
        raise RuntimeError("push2 down")
    wo.run_check("14:30", datetime(2026, 11, 10, 14, 30, tzinfo=CN), conn_factory=conn_factory,
                 rows_builder=rows, minute_fetcher=boom)
    assert {r["level"] for r in _ledger(conn_factory)} == {"unknown"}
    assert "判不了" in sent[0]["message"]


def test_settle_t1_open_net_of_cost_skips_unknown(conn_factory, monkeypatch):
    _alert_stub(monkeypatch)
    rows, minute = _fetchers()
    wo.run_check("14:30", datetime(2026, 11, 10, 14, 30, tzinfo=CN), conn_factory=conn_factory,
                 rows_builder=rows, minute_fetcher=minute)
    c = conn_factory()
    c.execute("INSERT INTO watch_outflow_ledger (date, slot, code, name, level, price)"
              " VALUES (?, '14:30', '600009', '缺', 'unknown', 10.0)", (TODAY,))
    c.commit()
    c.close()
    bars = {code: [{"date": TODAY, "open": 10.0, "close": 10.2},
                   {"date": "2026-11-11", "open": 10.0, "close": 9.5}]
            for code in ("600001", "600003", "600004", "600009")}
    out = wo.settle_ledger(conn_factory, lambda code, d: bars[code],
                           trade_dates_after=lambda d, n: ["2026-11-11"][:n],
                           elapsed_through=lambda: "2026-11-11")
    assert out == {"pending": 3, "settled": 3}
    by = {r["code"]: r for r in _ledger(conn_factory)}
    assert by["600001"]["t1_ret_net"] == pytest.approx(-5.0 - wo.ROUND_TRIP_COST_PCT)
    assert by["600009"]["settled"] == 0


# ---------------------------------------------------------------- 分钟资金多列解析

def test_parse_minute_flow_keeps_order_size_columns():
    flow = pv.parse_minute_flow({"data": {"klines": [
        "2026-11-04 09:31,63832592.0,-14700.0,-63965588.0,11570020.0,52262572.0",
        "2026-11-04 09:32,62391011.0",
    ]}})
    assert flow[0] == {"t": "09:31", "main": 63832592.0, "small": -14700.0, "mid": -63965588.0,
                       "large": 11570020.0, "xlarge": 52262572.0}
    assert flow[1]["small"] is None and flow[1]["main"] == 62391011.0
