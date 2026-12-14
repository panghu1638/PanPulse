# -*- coding: utf-8 -*-
"""持仓结论（2026-11-11 P3 预注册）：清仓 / 减仓 / 持有 / 持有·警惕 / 判不了。

锁的是合成语义：纪律红线压过一切（只降不升）、理由优先级、缺两层不给持有；
不锁阈值的「正确性」——那由台账 T+1 开盘口径结算证伪。
"""
import sqlite3

import pytest

import position_verdict as pvd

TODAY = "2026-11-11"


def _holding(**kw):
    base = {"status": "ok", "held": True, "cost": 10.0, "price": 10.5, "pnl_pct": 5.0, "stop": 9.5,
            "stop_gap_pct": -9.5, "entry_date": "2026-11-10", "holding_days": 2, "max_holding_days": 3,
            "logic_status": "valid"}
    base.update(kw)
    return base


def _flow(*nets, live=True):
    days = [{"date": f"2026-11-{9 + i:02d}", "main_net": n, "float_pct": n / 1e8, "live": False}
            for i, n in enumerate(nets)]
    if days:
        days[-1]["live"] = live
    return {"status": "ok", "days": days}


def _health(holding=None, flow=None, verdict="doubt", sector=None, market=None):
    return {
        "holding": holding or _holding(),
        "flow": flow or _flow(1e7, 2e7, 3e7),
        "intraday": {"status": "ok", "verdict": {"verdict": verdict} if verdict else None},
        "sector": sector or {"status": "ok", "board_pct": 0.5, "excess": 0.5, "decision": None},
        "market": market or {"status": "ok", "posture": "只做核心", "sentiment": {"available": True, "factor": 1.0}},
    }


BAD_FLOW = _flow(-1e7, -2e7, -3e7)
BAD_SECTOR = {"status": "ok", "board_pct": -1.0, "excess": -3.5, "decision": None}
BAD_MARKET = {"status": "ok", "posture": "防守等待", "sentiment": {"available": True, "factor": 1.0}}
MISSING = {"status": "missing", "reason": "x"}


def _c(**kw):
    return pvd.compute_conclusion(_health(**kw))


# ---------------------------------------------------------------- 各层投票

def test_flow_vote_needs_two_outflow_days_and_still_flowing_out_today():
    assert _c(flow=_flow(-1e7, -2e7, -3e7))["votes"]["flow"] == -1
    assert _c(flow=_flow(1e7, -2e7, -3e7))["votes"]["flow"] == -1
    assert _c(flow=_flow(-1e7, -2e7, 3e7))["votes"]["flow"] == 0       # 今日转流入
    assert _c(flow=_flow(1e7, 2e7, -3e7))["votes"]["flow"] == 0        # 只有今日流出
    assert _c(flow=_flow(-3e7))["votes"]["flow"] is None               # 不足 2 日
    assert _c(flow=MISSING)["votes"]["flow"] is None


def test_intraday_vote_from_verdict():
    assert _c(verdict="trap")["votes"]["intraday"] == -1
    assert _c(verdict="dump")["votes"]["intraday"] == -1
    assert _c(verdict="real")["votes"]["intraday"] == 0
    assert _c(verdict=None)["votes"]["intraday"] is None               # 非交易时段无判词


def test_sector_vote_retreat_decision_or_weak_excess():
    retreat = {"status": "ok", "board_pct": 0.5, "excess": 0.5,
               "decision": {"state": "retreat", "label": "主动撤退"}}
    assert _c(sector=retreat)["votes"]["sector"] == -1
    assert _c(sector=BAD_SECTOR)["votes"]["sector"] == -1
    assert _c(sector={"status": "ok", "board_pct": None, "excess": None, "decision": None})["votes"]["sector"] is None


def test_market_vote_posture_or_ice_sentiment():
    assert _c(market=BAD_MARKET)["votes"]["market"] == -1
    ice = {"status": "ok", "posture": "只做核心", "sentiment": {"available": True, "factor": 0.0}}
    assert _c(market=ice)["votes"]["market"] == -1
    blank = {"status": "ok", "posture": "", "sentiment": {"available": False}}
    assert _c(market=blank)["votes"]["market"] is None


# ---------------------------------------------------------------- 合成

def test_not_held_or_holding_missing_gives_none():
    assert pvd.compute_conclusion(_health(holding={"status": "ok", "held": False})) is None
    assert pvd.compute_conclusion(_health(holding=MISSING)) is None


def test_clear_on_stop_break_even_when_everything_else_is_bullish():
    c = _c(holding=_holding(price=9.4), verdict="real")
    assert (c["verdict"], c["reason"]) == ("clear", "破防守价")


def test_clear_on_invalid_logic():
    assert _c(holding=_holding(logic_status="invalid"))["reason"] == "逻辑失效"


def test_clear_on_dump_with_sector_and_market_negative():
    c = _c(verdict="dump", sector=BAD_SECTOR, market=BAD_MARKET)
    assert (c["verdict"], c["reason"]) == ("clear", "疑似出货·板块大盘共振")


def test_reduce_on_time_stop():
    c = _c(holding=_holding(holding_days=3, max_holding_days=3, price=9.9))
    assert (c["verdict"], c["reason"]) == ("reduce", "时间止损")


def test_time_stop_hit_at_exactly_cost():
    """「未站上成本」= 现价 ≤ 成本（与 discipline.ts / 服务端 _validate_holding_discipline 同口径）。"""
    c = _c(holding=_holding(holding_days=3, max_holding_days=3, price=10.0))
    assert (c["verdict"], c["reason"]) == ("reduce", "时间止损")


def test_time_stop_not_hit_when_above_cost():
    assert _c(holding=_holding(holding_days=5, max_holding_days=3, price=10.5))["verdict"] == "hold"


def test_reduce_without_stop():
    assert _c(holding=_holding(stop=None))["reason"] == "未设防守价"


def test_reduce_on_dump_alone():
    c = _c(verdict="dump")
    assert (c["verdict"], c["reason"]) == ("reduce", "疑似出货")


def test_reduce_on_three_negative_layers_reason_by_priority():
    c = _c(flow=BAD_FLOW, sector=BAD_SECTOR, market=BAD_MARKET)
    assert (c["verdict"], c["reason"]) == ("reduce", "主力连流出")
    c = _c(verdict="trap", sector=BAD_SECTOR, market=BAD_MARKET)
    assert (c["verdict"], c["reason"]) == ("reduce", "疑似诱多")


def test_unknown_when_two_layers_missing():
    c = _c(flow=MISSING, verdict=None)
    assert (c["verdict"], c["label"]) == ("unknown", "判不了")
    assert c["reason"] == "按纪律执行"


def test_red_line_beats_missing_layers():
    c = _c(holding=_holding(price=9.0), flow=MISSING, verdict=None)
    assert c["verdict"] == "clear"


def test_hold_when_clean():
    c = _c()
    assert (c["verdict"], c["label"], c["reason"]) == ("hold", "持有", "")


def test_single_negative_layer_downgrades_to_hold_watch_with_reason():
    """2026-12-14 L2 审计：任意单层为负（大盘防守/弱于板块/疑似诱多）均不再给绿色无理由 hold。"""
    c_mkt = _c(market=BAD_MARKET)
    assert (c_mkt["verdict"], c_mkt["reason"]) == ("hold_watch", "大盘防守")
    c_trap = _c(verdict="trap")
    assert (c_trap["verdict"], c_trap["reason"]) == ("hold_watch", "疑似诱多")
    c_sec = _c(sector=BAD_SECTOR)
    assert (c_sec["verdict"], c_sec["reason"]) == ("hold_watch", "弱于板块")


def test_flow_or_trap_plus_second_negative_upgrades_to_reduce():
    """2026-12-14 L2 审计：主力连流出或疑似诱多叠加任意第二负票直降减仓。"""
    c1 = _c(flow=BAD_FLOW, sector=BAD_SECTOR)
    assert (c1["verdict"], c1["reason"]) == ("reduce", "主力连流出、弱于板块")
    c2 = _c(verdict="trap", market=BAD_MARKET)
    assert (c2["verdict"], c2["reason"]) == ("reduce", "疑似诱多、大盘防守")


def test_hold_watch_when_flow_negative():
    c = _c(flow=BAD_FLOW)
    assert (c["verdict"], c["label"], c["reason"]) == ("hold_watch", "持有·警惕", "主力连流出")


def test_hold_watch_lists_two_negatives():
    c = _c(sector=BAD_SECTOR, market=BAD_MARKET)
    assert (c["verdict"], c["reason"]) == ("hold_watch", "弱于板块、大盘防守")


# ---------------------------------------------------------------- 台账

@pytest.fixture()
def conn_factory(tmp_path):
    path = tmp_path / "pv.db"

    def factory():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        return conn
    return factory


def _entry(code="600001", verdict="reduce", price=10.0):
    return {"code": code, "name": "甲", "price": price,
            "conclusion": {"verdict": verdict, "reason": "主力连流出", "votes": {"flow": -1}}}


def _rows(factory):
    conn = factory()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM position_verdict_ledger ORDER BY id")]
    finally:
        conn.close()


def test_record_only_from_1450_and_once_per_day(conn_factory):
    assert pvd.record_conclusions([_entry()], TODAY, "14:49", conn_factory) == 0
    assert pvd.record_conclusions([_entry()], TODAY, "14:50", conn_factory) == 1
    assert pvd.record_conclusions([_entry(verdict="clear")], TODAY, "14:55", conn_factory) == 0
    rows = _rows(conn_factory)
    assert [(r["verdict"], r["hhmm"], r["reason"]) for r in rows] == [("reduce", "14:50", "主力连流出")]


def test_record_skips_unknown(conn_factory):
    assert pvd.record_conclusions([_entry(verdict="unknown")], TODAY, "14:50", conn_factory) == 0


def test_record_skips_consecutive_zombie_clear_but_records_new_trade_or_recovery(conn_factory):
    """2026-12-14 L2 审计：同一笔持仓未平仓连日破防守价不重复写僵尸 clear；
    恢复非 clear 后再破位、或平仓重开新 entry_date 再破位则正常入账。"""
    e1 = {**_entry(verdict="clear"), "entry_date": "2026-11-10"}
    assert pvd.record_conclusions([e1], "2026-11-13", "14:50", conn_factory) == 1
    assert pvd.record_conclusions([e1], "2026-11-16", "14:50", conn_factory) == 0   # 同笔僵尸续记跳过
    # 期间平仓后新开一笔持仓（entry_date 晚于上次 clear）再破位 → 正常记账
    e_new = {**_entry(verdict="clear"), "entry_date": "2026-11-17"}
    assert pvd.record_conclusions([e_new], "2026-11-18", "14:50", conn_factory) == 1
    # 恢复 hold 后再次转 clear → 正常记账
    assert pvd.record_conclusions([_entry(verdict="hold")], "2026-11-19", "14:50", conn_factory) == 1
    assert pvd.record_conclusions([e_new], "2026-11-20", "14:50", conn_factory) == 1
    assert [(r["date"], r["verdict"]) for r in _rows(conn_factory)] == [
        ("2026-11-13", "clear"), ("2026-11-18", "clear"), ("2026-11-19", "hold"), ("2026-11-20", "clear"),
    ]


def _bars(*rows):
    return lambda code, date_iso: [{"date": d, "open": o, "close": c} for d, o, c in rows]


def _cal(after, elapsed):
    return {"trade_dates_after": lambda d, n: after[:n], "elapsed_through": lambda: elapsed}


def test_settle_t1_then_t3_net_of_cost(conn_factory):
    pvd.record_conclusions([_entry()], TODAY, "14:50", conn_factory)
    bars = _bars((TODAY, 9.8, 10.0), ("2026-11-12", 10.0, 10.2), ("2026-11-13", 10.3, 10.4),
                 ("2026-11-16", 10.5, 9.9))
    dates = ["2026-11-12", "2026-11-13", "2026-11-16"]
    pvd.settle_conclusions(conn_factory, bars, **_cal(dates, "2026-11-12"))
    row = _rows(conn_factory)[0]
    assert row["t1_ret_net"] == pytest.approx(2.0 - pvd.ROUND_TRIP_COST_PCT)
    assert row["t3_ret_net"] is None and row["settled"] == 0                    # T+3 未到
    pvd.settle_conclusions(conn_factory, bars, **_cal(dates, "2026-11-16"))
    row = _rows(conn_factory)[0]
    assert row["t3_ret_net"] == pytest.approx(-1.0 - pvd.ROUND_TRIP_COST_PCT)  # T+1 开 10.0 → T+3 收 9.9
    assert row["settled"] == 1


def test_settle_t3_suspended_is_dropped_not_rolled(conn_factory):
    pvd.record_conclusions([_entry()], TODAY, "14:50", conn_factory)
    bars = _bars((TODAY, 9.8, 10.0), ("2026-11-12", 10.0, 10.2), ("2026-11-13", 10.3, 10.4),
                 ("2026-11-17", 10.5, 12.0))                                  # T+3(11-16) 停牌
    dates = ["2026-11-12", "2026-11-13", "2026-11-16"]
    pvd.settle_conclusions(conn_factory, bars, **_cal(dates, "2026-11-17"))
    row = _rows(conn_factory)[0]
    assert row["settled"] == 1 and row["t3_ret_net"] is None                    # 弃计，不顺延到 11-17


def _seed_settled(factory, pairs):
    """pairs: [(date, code, verdict, t1, t3)] 直接写已结算行。"""
    pvd.record_conclusions([], TODAY, "14:50", factory)   # 建表
    conn = factory()
    for date, code, verdict, t1, t3 in pairs:
        conn.execute(
            "INSERT INTO position_verdict_ledger (date, code, name, hhmm, verdict, reason, price, votes_json,"
            " t1_ret_net, t3_ret_net, settled) VALUES (?, ?, '', '14:50', ?, '', 10, '{}', ?, ?, 1)",
            (date, code, verdict, t1, t3))
    conn.commit()
    conn.close()


def test_stats_groups_and_sample_gate(conn_factory):
    _seed_settled(conn_factory, [
        ("2026-11-03", "600001", "reduce", -1.0, -2.0),
        ("2026-11-03", "600002", "clear", -3.0, None),
        ("2026-11-04", "600001", "hold", 1.0, 2.0),
        ("2026-11-04", "600003", "hold_watch", 0.0, 1.0),
    ])
    stats = pvd.conclusion_stats(conn_factory)
    exit_g, hold_g = stats["groups"]["exit"], stats["groups"]["hold"]
    assert (exit_g["n"], exit_g["days"], exit_g["mean_t1_net"], exit_g["mean_t3_net"]) == (2, 1, -2.0, -2.0)
    assert (hold_g["n"], hold_g["days"], hold_g["mean_t1_net"], hold_g["mean_t3_net"]) == (2, 1, 0.5, 1.5)
    assert stats["verdict"] == "样本不足" and stats["min_days"] == pvd.MIN_DAYS
    assert "ci_t1" not in exit_g


def test_stats_bootstrap_when_enough_days(conn_factory, monkeypatch):
    monkeypatch.setattr(pvd, "MIN_DAYS", 3)
    rows = []
    for i, day in enumerate(["2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06"]):
        rows += [(day, "600001", "reduce", -1.0 - i * 0.1, None), (day, "600002", "hold", 1.0 + i * 0.1, None)]
    _seed_settled(conn_factory, rows)
    stats = pvd.conclusion_stats(conn_factory)
    lo, hi = stats["groups"]["exit"]["ci_t1"]
    assert lo <= -1.15 <= hi < 0                                              # 日均 −1.0…−1.3
    assert stats["verdict"] == "已达样本门槛"


def test_stats_empty(conn_factory):
    stats = pvd.conclusion_stats(conn_factory)
    assert stats["groups"]["exit"] == {"n": 0, "days": 0, "mean_t1_net": None, "mean_t3_net": None}
    assert stats["verdict"] == "样本不足"
    assert stats["zombie_clears_skipped"] == 0


def test_stats_dedups_consecutive_zombie_clears(conn_factory):
    """2026-12-14 L2 审计：同票连日未平仓僵尸 clear 只计首次转入，避免底部反弹污染 exit 组。"""
    _seed_settled(conn_factory, [
        ("2026-11-13", "600001", "clear", -7.0, -9.0),     # 首次破防守价 → 计入
        ("2026-11-16", "600001", "clear", +1.0, +4.0),     # 僵尸续记 → 跳过
        ("2026-11-17", "600001", "clear", +5.0, +12.0),    # 僵尸续记 → 跳过
        ("2026-11-18", "600001", "hold", -2.0, -5.0),      # 恢复 hold → 计入
        ("2026-11-19", "600001", "clear", -3.0, -5.0),     # 恢复后再破位 → 计入
    ])
    stats = pvd.conclusion_stats(conn_factory)
    assert stats["zombie_clears_skipped"] == 2
    assert stats["groups"]["exit"] == {"n": 2, "days": 2, "mean_t1_net": -5.0, "mean_t3_net": -7.0}
    assert stats["groups"]["hold"] == {"n": 1, "days": 1, "mean_t1_net": -2.0, "mean_t3_net": -5.0}


def test_stats_keeps_reentered_trade_and_unsettled_recovery_clear(conn_factory):
    """2026-12-14 codex_review P1 回归：
    1. 15 日内平仓重开新 entry_date 再破位，统计端须保留为独立 clear；
    2. 两次 clear 之间存在未结算(settled=0)的 hold 恢复行，后一次 clear 须保留。"""
    pvd.record_conclusions([], TODAY, "14:50", conn_factory)
    conn = conn_factory()
    # 场景 1：600001 11-13 clear（11-10建仓）→ 11-18 新开仓(entry_date=11-17) 再 clear
    conn.execute(
        "INSERT INTO position_verdict_ledger (date, code, name, hhmm, verdict, reason, price, votes_json,"
        " entry_date, t1_ret_net, t3_ret_net, settled) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        ("2026-11-13", "600001", "", "14:50", "clear", "", 10, "{}", "2026-11-10", -4.0, -6.0, 1))
    conn.execute(
        "INSERT INTO position_verdict_ledger (date, code, name, hhmm, verdict, reason, price, votes_json,"
        " entry_date, t1_ret_net, t3_ret_net, settled) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        ("2026-11-18", "600001", "", "14:50", "clear", "", 10, "{}", "2026-11-17", -2.0, -4.0, 1))
    # 场景 2：600002 11-13 clear(settled=1) → 11-16 hold(settled=0) → 11-17 clear(settled=1)
    conn.execute(
        "INSERT INTO position_verdict_ledger (date, code, name, hhmm, verdict, reason, price, votes_json,"
        " entry_date, t1_ret_net, t3_ret_net, settled) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        ("2026-11-13", "600002", "", "14:50", "clear", "", 10, "{}", "", -5.0, -7.0, 1))
    conn.execute(
        "INSERT INTO position_verdict_ledger (date, code, name, hhmm, verdict, reason, price, votes_json,"
        " entry_date, t1_ret_net, t3_ret_net, settled) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        ("2026-11-16", "600002", "", "14:50", "hold", "", 10, "{}", "", None, None, 0))
    conn.execute(
        "INSERT INTO position_verdict_ledger (date, code, name, hhmm, verdict, reason, price, votes_json,"
        " entry_date, t1_ret_net, t3_ret_net, settled) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        ("2026-11-17", "600002", "", "14:50", "clear", "", 10, "{}", "", -1.0, -3.0, 1))
    conn.commit()
    conn.close()

    stats = pvd.conclusion_stats(conn_factory)
    assert stats["zombie_clears_skipped"] == 0
    assert stats["groups"]["exit"] == {"n": 4, "days": 3, "mean_t1_net": -3.0, "mean_t3_net": -5.0}


def test_legacy_ledger_table_auto_migrates_entry_date(conn_factory):
    """老库缺失 entry_date 列时自动迁移，不报错且正确去重。"""
    conn = conn_factory()
    conn.execute("""
        CREATE TABLE position_verdict_ledger (
            id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT NOT NULL, code TEXT NOT NULL,
            name TEXT DEFAULT '', hhmm TEXT DEFAULT '', verdict TEXT NOT NULL, reason TEXT DEFAULT '',
            price REAL, votes_json TEXT DEFAULT '{}', t1_ret_net REAL, t3_ret_net REAL,
            settled INTEGER DEFAULT 0, UNIQUE(date, code)
        )
    """)
    conn.execute(
        "INSERT INTO position_verdict_ledger (date, code, verdict, t1_ret_net, t3_ret_net, settled)"
        " VALUES ('2026-11-13', '600001', 'clear', -6.0, -8.0, 1),"
        "        ('2026-11-16', '600001', 'clear', +2.0, +5.0, 1)")
    conn.commit()
    conn.close()

    stats = pvd.conclusion_stats(conn_factory)
    assert stats["zombie_clears_skipped"] == 1
    assert stats["groups"]["exit"]["n"] == 1
    assert stats["groups"]["exit"]["mean_t1_net"] == -6.0


# ---------------------------------------------------------------- 快照接入

def _reviews_db(factory, *rows):
    conn = factory()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS reviews (id INTEGER PRIMARY KEY, symbol TEXT, review_date TEXT,
            position_status TEXT, holding_cost REAL, stop_price REAL, entry_date TEXT,
            max_holding_days INTEGER, logic_status TEXT);
        CREATE TABLE IF NOT EXISTS sector_decision_history (trade_date TEXT, sector TEXT, decision_state TEXT,
            decision_label TEXT, board_code TEXT, evidence TEXT);
    """)
    for r in rows:
        conn.execute("INSERT INTO reviews VALUES (?,?,?,?,?,?,?,?,?)", r)
    conn.commit()
    conn.close()


@pytest.fixture()
def quiet_sources(monkeypatch):
    import watch_health as wh

    monkeypatch.setattr(wh, "_default_market_verdict", lambda: {"posture": "只做核心"})
    monkeypatch.setattr(wh, "_default_sentiment", lambda d: {"available": True, "factor": 1.0})
    monkeypatch.setattr(wh, "_default_trade_dates_after", lambda d, n: [])


def _stock(code, price, **kw):
    return {"code": code, "name": code, "price": price, "suspended": False, "industry": "电力",
            "board_pct": 0.5, "excess": 0.5, "float_mv": 50e8,
            "flow_days": [{"date": "2026-11-10", "main_net": 1e7}, {"date": TODAY, "main_net": 2e7}],
            "verdict": {"verdict": "trap", "votes": {}, "branch": "normal"},
            "signals": [{"key": "verdict", "label": "疑似诱多"}, {"key": "dive", "label": "跳水"}], **kw}


def test_attach_only_touches_held_rows(conn_factory, quiet_sources, monkeypatch):
    _reviews_db(conn_factory,
                (1, "600001", "2026-11-10", "holding", 10.0, 9.5, "2026-11-10", 3, "valid"),
                (2, "600002", "2026-11-09", "holding", 10.0, 9.5, "2026-11-09", 3, "valid"),
                (3, "600002", "2026-11-10", "exited", 10.0, 9.5, "2026-11-09", 3, "valid"))
    monkeypatch.setattr(pvd, "_now_hhmm", lambda: "10:30")
    stocks = [_stock("600001", 9.4), _stock("600002", 10.5)]
    pvd.attach_position_verdicts(stocks, {"today": TODAY, "in_session": True}, conn_factory)

    held, gone = stocks
    assert held["position_verdict"]["verdict"] == "clear"
    assert held["signals"][0] == {"key": "holding:clear", "label": "清仓", "level": "down", "detail": "破防守价"}
    assert [s["key"] for s in held["signals"][1:]] == ["dive"]          # 判词 chip 折入结论，突发事件保留
    assert "position_verdict" not in gone and gone["signals"][0]["key"] == "verdict"
    assert _rows(conn_factory) == []                                     # 未到 14:50 不入账


def test_attach_records_ledger_after_1450_in_session(conn_factory, quiet_sources, monkeypatch):
    _reviews_db(conn_factory, (1, "600001", "2026-11-10", "holding", 10.0, 9.5, "2026-11-10", 3, "valid"))
    monkeypatch.setattr(pvd, "_now_hhmm", lambda: "14:51")
    pvd.attach_position_verdicts([_stock("600001", 10.5)], {"today": TODAY, "in_session": True}, conn_factory)
    assert [(r["date"], r["code"], r["hhmm"]) for r in _rows(conn_factory)] == [(TODAY, "600001", "14:51")]
    pvd.attach_position_verdicts([_stock("600001", 10.5)], {"today": TODAY, "in_session": False}, conn_factory)
    assert len(_rows(conn_factory)) == 1


def test_attach_noop_without_holdings(conn_factory, quiet_sources):
    _reviews_db(conn_factory)
    stocks = [_stock("600001", 10.5)]
    pvd.attach_position_verdicts(stocks, {"today": TODAY, "in_session": True}, conn_factory)
    assert stocks[0]["signals"][0]["key"] == "verdict"


@pytest.mark.parametrize("verdict,level", [
    ("clear", "down"), ("reduce", "down"), ("hold", "up"), ("hold_watch", "warn"), ("unknown", "flat"),
])
def test_conclusion_signal_levels(verdict, level):
    sig = pvd.conclusion_signal({"verdict": verdict, "label": pvd.LABELS[verdict], "reason": "x"})
    assert sig == {"key": f"holding:{verdict}", "label": pvd.LABELS[verdict], "level": level, "detail": "x"}


def test_health_payload_carries_conclusion(conn_factory, quiet_sources):
    import watch_health as wh

    _reviews_db(conn_factory, (1, "600001", "2026-11-10", "holding", 10.0, 9.5, "2026-11-10", 3, "valid"))
    out = wh.build_health("600001", snapshot={"today": TODAY, "stocks": [_stock("600001", 9.4)]},
                          conn_factory=conn_factory)
    assert out["conclusion"]["verdict"] == "clear"
    out = wh.build_health("600001", snapshot={"today": TODAY, "stocks": [_stock("600001", 10.5)]},
                          conn_factory=lambda: sqlite3.connect(":memory:"))
    assert out["conclusion"] is None                                     # 持仓层缺档 → 不下结论


def test_held_codes_matches_suffixed_variants_and_uses_true_latest_status(conn_factory):
    """2026-12-14 L2 审计：_held_codes 与 watch_health._holding_layer 同源支持 .SH/.SZ 后缀，
    且跨裸码/带后缀多行按真正最新复盘日裁定持仓状态。"""
    _reviews_db(conn_factory,
                (1, "600001.SH", "2026-11-10", "holding", 10.0, 9.5, "2026-11-10", 3, "valid"),
                (2, "000001", "2026-11-09", "holding", 10.0, 9.5, "2026-11-09", 3, "valid"),
                (3, "000001.SZ", "2026-11-10", "exited", 10.0, 9.5, "2026-11-09", 3, "valid"))
    assert pvd._held_codes(["600001", "000001"], conn_factory) == {"600001"}


def test_stats_route(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import watchlist_api

    monkeypatch.setattr(pvd, "conclusion_stats", lambda factory: {"verdict": "样本不足"})
    app = FastAPI()
    app.include_router(watchlist_api.router, prefix="/api/watchlist")
    resp = TestClient(app).get("/api/watchlist/position-verdict-stats")
    assert resp.status_code == 200 and resp.json() == {"verdict": "样本不足"}
