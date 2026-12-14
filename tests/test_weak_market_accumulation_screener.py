"""弱市·止跌吸筹影子选股器：扫描/入库/结算全部离线（tmp sqlite + monkeypatch 数据源）。"""
import sqlite3
from datetime import date, timedelta

import pandas as pd
import pytest

import weak_market_accumulation_screener as wma


def idx_rows(closes, start=date(2026, 3, 2)):
    out, d = [], start
    for c in closes:
        while d.weekday() >= 5:
            d += timedelta(days=1)
        out.append({"date": d.isoformat(), "close": c})
        d += timedelta(days=1)
    return out


# 0..9 涨到 104.5（第 9 天高点），之后 103 / 102 / 101.5
IDX = idx_rows([100 + 0.5 * k for k in range(10)] + [103, 102, 101.5])


# ---------------------------------------------------------------- 弱势判定


def test_market_state_weak_drawdown_and_ma():
    st = wma.market_state(IDX, IDX[12]["date"])
    assert st["weak"] is True
    assert st["high_date"] == IDX[9]["date"]
    assert st["dd"] == pytest.approx(101.5 / 104.5 - 1)
    assert st["weak_days"] == 2 and st["episode_start"] == IDX[11]["date"]
    assert st["idx_pct"][IDX[12]["date"]] == pytest.approx((101.5 / 102 - 1) * 100)
    assert wma.market_state(IDX, IDX[10]["date"])["weak"] is False   # 回撤 −1.4%


def test_market_state_missing_day_or_short_history():
    assert wma.market_state(IDX, "2026-12-31") is None
    assert wma.market_state(IDX[:5], IDX[4]["date"]) is None


# ---------------------------------------------------------------- S 规则


BASE = dict(pcts=(0.0, 1.0), idx_pcts=(-0.97, -0.49), mains=(-1.0, 2.0, 2.0), run=-0.0102)


def test_stop_turn_passes_and_each_rule_blocks():
    assert wma.evaluate_stop_turn(**BASE) is True
    assert wma.evaluate_stop_turn(**{**BASE, "pcts": (-1.0, 1.0)}) is False        # T−1 没跑赢
    assert wma.evaluate_stop_turn(**{**BASE, "pcts": (-0.5, 0.2)}) is False        # 两日复合 < 0
    assert wma.evaluate_stop_turn(**{**BASE, "mains": (1.0, 2.0, 2.0)}) is False   # T−2 已流入，非由出转入
    assert wma.evaluate_stop_turn(**{**BASE, "mains": (-1.0, 0.0, 2.0)}) is False  # T−1 未流入
    assert wma.evaluate_stop_turn(**{**BASE, "pcts": (0.0, 5.5)}) is False         # T 日 > 5%
    assert wma.evaluate_stop_turn(**{**BASE, "run": 0.11}) is False                 # 自高点 > +10%
    assert wma.evaluate_stop_turn(**{**BASE, "mains": (-1.0, None, 2.0)}) is False  # 缺数据不判


def test_strength_and_tier():
    assert wma.strength(2079.47, 64.53) == pytest.approx(2079.47 / 645300)   # 中京 11-18 ≈ 0.32%
    assert wma.tier(0.005) == "强" and wma.tier(0.00499) == "常"
    assert wma.strength(100.0, 0) is None and wma.strength(None, 50) is None


# ---------------------------------------------------------------- 卖法 / 结局


def bars(*rows):
    return [{"open": o, "high": h, "low": lo, "close": c} for o, h, lo, c in rows]


FLAT = (10, 10, 10, 10)


def test_exit_not_on_buy_day_then_stop():
    b = bars((10, 10.1, 9.0, 9.8), (9.8, 9.9, 9.4, 9.6), FLAT, FLAT, FLAT)
    r = wma.simulate_exit(b, up_limit_t1=11.0)
    assert r["exit_reason"] == "stop" and r["exit_px"] == pytest.approx(9.5) and r["hold_days"] == 2
    assert r["exit_net"] == pytest.approx(9.5 / 10 - 1 - 0.003)


def test_exit_gap_no_rise_and_max_hold():
    b = bars((10, 10.5, 10, 10.4), (10.4, 10.6, 10.1, 10.5), (9.2, 9.3, 9.0, 9.1), FLAT, FLAT)
    assert wma.simulate_exit(b, 11.0)["exit_reason"] == "stop_gap"
    b = bars((10, 10.2, 9.8, 10.1), (10.1, 10.2, 9.7, 9.9), FLAT, FLAT, FLAT)
    assert wma.simulate_exit(b, 11.0)["exit_reason"] == "no_rise_2d"
    b = bars((10, 11, 10, 11), (11, 12.1, 11, 12.1), (12.1, 13, 12, 12.8), (12.8, 13, 12.5, 12.9),
             (12.9, 13.5, 12.8, 13.2))
    r = wma.simulate_exit(b, 11.0)
    assert r["exit_reason"] == "max_hold" and r["exit_px"] == pytest.approx(13.2) and r["hold_days"] == 5


def test_exit_untradable_at_limit_open():
    b = bars((11.0, 11.0, 11.0, 11.0), FLAT, FLAT, FLAT, FLAT)
    assert wma.simulate_exit(b, 11.0)["tradable"] == 0


def test_launch_and_hit():
    b = bars((10, 10, 10, 10), (10, 10.8, 10, 10.5), FLAT, FLAT, FLAT, FLAT, (10, 11.1, 10, 11), FLAT, FLAT, FLAT)
    r = wma.launch_hit(b, entry=10.0)
    assert r["launch3"] == 1 and r["hit10"] == 1 and r["max_up10"] == pytest.approx(0.11)
    r = wma.launch_hit(bars(*[FLAT] * 10), entry=10.0)
    assert r["launch3"] == 0 and r["hit10"] == 0


# ---------------------------------------------------------------- 行业展示（剔自身）


def test_industry_context_excludes_self():
    df = pd.DataFrame({
        "symbol": ["000001", "000002", "000003"], "industry": ["元件", "元件", "银行"],
        "main_wan": [500.0, -100.0, 50.0], "limit_up": [1, 0, 1],
    })
    ctx = wma.industry_context(df)
    assert ctx["000001"] == {"industry_main_wan": -100.0, "industry_limit_ups": 0}
    assert ctx["000002"] == {"industry_main_wan": 500.0, "industry_limit_ups": 1}


# ---------------------------------------------------------------- 台账


def _conn_factory(tmp_path):
    path = tmp_path / "w.db"

    def factory():
        c = sqlite3.connect(path)
        c.row_factory = sqlite3.Row
        return c
    return factory


def test_ledger_insert_ignore_and_settle_only_unsettled(tmp_path):
    factory = _conn_factory(tmp_path)
    pick = {"code": "002579", "ts_code": "002579.SZ", "name": "中京电子", "tier": "常", "strength": 0.0032,
            "mkt_dd": -0.028, "weak_days": 3, "mkt_up_ratio": 0.6}
    assert wma.record_ledger(factory, "2026-11-18", [pick]) == 1
    assert wma.record_ledger(factory, "2026-11-18", [pick]) == 0
    seq = bars((12.0, 13.2, 11.9, 13.2), (13.4, 14.5, 13.3, 14.5), FLAT, FLAT, FLAT, FLAT, FLAT, FLAT, FLAT, FLAT)
    fetch = lambda ts_code, after, n: ([{**b, "up_limit": 13.2} for b in seq[:n]], None)  # noqa: E731
    assert wma.settle_ledger(factory, bars_fetcher=fetch) == 1
    row = dict(factory().execute("SELECT * FROM weak_accum_ledger").fetchone())
    assert row["status"] == "ok" and row["tradable"] == 1 and row["launch3"] == 1
    assert row["settled_at"]
    assert wma.settle_ledger(factory, bars_fetcher=fetch) == 0     # 已结算不再改


def test_settle_waits_for_ten_days_and_voids_on_gap(tmp_path):
    factory = _conn_factory(tmp_path)
    pick = {"code": "600001", "ts_code": "600001.SH", "name": "x", "tier": "强", "strength": 0.01,
            "mkt_dd": -0.03, "weak_days": 1, "mkt_up_ratio": 0.3}
    wma.record_ledger(factory, "2026-11-18", [pick])
    short = lambda ts_code, after, n: ([{**b, "up_limit": 11.0} for b in bars(*[FLAT] * 6)], None)  # noqa: E731
    assert wma.settle_ledger(factory, bars_fetcher=short) == 0       # T+10 未到
    gap = lambda ts_code, after, n: (None, "suspended")  # noqa: E731
    assert wma.settle_ledger(factory, bars_fetcher=gap) == 1
    assert factory().execute("SELECT status FROM weak_accum_ledger").fetchone()[0] == "void"


def test_settle_ledger_releases_sqlite_write_lock_during_fetch_and_caches_trade_cal(tmp_path, monkeypatch):
    """Wave 1 回归：外网取数期间不得持有 SQLite 写锁，且默认路径跨行仅查一次 trade_cal。"""
    factory = _conn_factory(tmp_path)
    picks = [
        {"code": "000001", "ts_code": "000001.SZ", "name": "a", "tier": "强", "strength": 0.01,
         "mkt_dd": -0.03, "weak_days": 1, "mkt_up_ratio": 0.4},
        {"code": "000002", "ts_code": "000002.SZ", "name": "b", "tier": "常", "strength": 0.003,
         "mkt_dd": -0.03, "weak_days": 1, "mkt_up_ratio": 0.4},
    ]
    assert wma.record_ledger(factory, "2026-11-18", picks) == 2

    # 1) 验证 bars_fetcher 执行期间（包含第一行结算完之后的第二行）不持有写锁：
    # 另开零超时连接做写事务必须立即成功，绝不触发 database is locked
    seq = bars((12.0, 13.2, 11.9, 13.2), (13.4, 14.5, 13.3, 14.5),
               FLAT, FLAT, FLAT, FLAT, FLAT, FLAT, FLAT, FLAT)
    concurrent_writes = 0

    def fetch_with_concurrent_writer(ts_code, after, n):
        nonlocal concurrent_writes
        c2 = sqlite3.connect(tmp_path / "w.db", timeout=0.05)
        try:
            c2.execute("CREATE TABLE IF NOT EXISTS probe_lock (k INTEGER)")
            c2.execute("INSERT INTO probe_lock VALUES (?)", (concurrent_writes,))
            c2.commit()
            concurrent_writes += 1
        finally:
            c2.close()
        return [{**b, "up_limit": 13.2} for b in seq[:n]], None

    assert wma.settle_ledger(factory, bars_fetcher=fetch_with_concurrent_writer) == 2
    assert concurrent_writes == 2

    # 2) 验证默认取数路径对多行未结算记录只调一次 trade_cal
    picks2 = [
        {"code": "600001", "ts_code": "600001.SH", "name": "c", "tier": "强", "strength": 0.01,
         "mkt_dd": -0.03, "weak_days": 2, "mkt_up_ratio": 0.4},
        {"code": "600002", "ts_code": "600002.SH", "name": "d", "tier": "常", "strength": 0.003,
         "mkt_dd": -0.03, "weak_days": 2, "mkt_up_ratio": 0.4},
    ]
    assert wma.record_ledger(factory, "2026-11-19", picks2) == 2

    trade_cal_calls = 0

    class _CountingPro:
        def trade_cal(self, **kw):
            nonlocal trade_cal_calls
            trade_cal_calls += 1
            return pd.DataFrame({
                "cal_date": [f"202611{d:02d}" for d in range(20, 30)],
                "is_open": [1] * 10,
            })

        def daily(self, ts_code, start_date, end_date, fields):
            return pd.DataFrame({
                "trade_date": [f"202611{d:02d}" for d in range(20, 30)],
                "open": [10.0] * 10,
                "high": [10.5] * 10,
                "low": [9.8] * 10,
                "close": [10.2] * 10,
            })

        def stk_limit(self, ts_code, start_date, end_date, fields):
            return pd.DataFrame({"trade_date": [start_date], "up_limit": [11.0]})

    import tushare_client as tc

    monkeypatch.setattr(tc, "pro", _CountingPro())
    assert wma.settle_ledger(factory) == 2
    assert trade_cal_calls == 1


# ---------------------------------------------------------------- 扫描（离线假数据源）


class FakePro:
    def __init__(self, days, daily, limits):
        self.days, self._daily, self._limits = days, daily, limits

    def trade_cal(self, exchange, end_date=None, limit=None, start_date=None):
        return pd.DataFrame({"cal_date": self.days, "is_open": 1})

    def daily(self, trade_date=None, fields=None, **kw):
        return self._daily[self._daily.trade_date == trade_date].copy()

    def stk_limit(self, trade_date=None, fields=None, **kw):
        return self._limits[self._limits.trade_date == trade_date][["ts_code", "up_limit"]].copy()


def _wire_scan(monkeypatch, index_closes, star_pcts, star_mains, other_mains=-1.0):
    rows_idx = idx_rows(index_closes)
    days = [r["date"].replace("-", "") for r in rows_idx]
    codes = ["600001.SH", "600002.SH", "000003.SZ"]
    daily, limits, flows = [], [], {d: {} for d in days}
    for k, d in enumerate(days):
        for c in codes:
            pct = star_pcts[k] if c == "600001.SH" else 0.0
            # 600002 两日形态相同但资金一直流出；000003 普通票
            if c == "600002.SH":
                pct = star_pcts[k]
            close = 10 * (1 + pct / 100)
            daily.append({"ts_code": c, "trade_date": d, "open": 10.0, "high": max(10, close),
                          "low": min(10, close), "close": close, "pre_close": 10.0, "pct_chg": pct})
            limits.append({"ts_code": c, "trade_date": d, "up_limit": 11.0})
            main = star_mains[k] if c == "600001.SH" else other_mains
            flows[d][c.split(".")[0]] = {"main": main}
    for d in days:  # 满足 MIN_FLOW_ROWS 的填充行
        flows[d].update({f"9{i:05d}": {"main": 0.0} for i in range(wma.MIN_FLOW_ROWS)})
    fake = FakePro(days, pd.DataFrame(daily), pd.DataFrame(limits))
    monkeypatch.setattr(wma.tc, "pro", fake)
    monkeypatch.setattr(wma, "require_market_frame", lambda *a, **k: None)  # 假数据只有 3 行
    monkeypatch.setattr(wma.tc, "get_index_daily", lambda code, days=40, date_iso=None: rows_idx)
    monkeypatch.setattr(wma.tc, "get_moneyflow_by_date", lambda d: flows[d])
    monkeypatch.setattr(wma, "bulk_mv_and_names", lambda td, expected_codes=(): {
        "600001.SH": {"circ_mv": 10.0, "name": "甲", "industry": "元件"},
        "600002.SH": {"circ_mv": 10.0, "name": "乙", "industry": "元件"},
        "000003.SZ": {"circ_mv": 10.0, "name": "丙", "industry": "银行"}})
    monkeypatch.setattr(wma.tc, "_get_stock_list", lambda: pd.DataFrame(
        {"ts_code": codes, "list_date": ["20200101"] * 3}))
    return days


IDX_CLOSES = [100 + 0.5 * k for k in range(10)] + [103, 102, 101.5]
STAR_PCTS = [0.0] * 11 + [0.0, 1.0]
STAR_MAINS = [0.0] * 10 + [-1.0, 30.0, 30.0]


def test_scan_weak_day_picks_and_sorting(monkeypatch):
    days = _wire_scan(monkeypatch, IDX_CLOSES, STAR_PCTS, STAR_MAINS)
    res = wma.scan_weak_market_accumulation(days[-1])
    assert res["market"]["weak"] is True
    assert [p["code"] for p in res["results"]] == ["600001"]          # 600002 资金不跟 → 不选
    p = res["results"][0]
    assert p["strength"] == pytest.approx(60.0 / 100000) and p["tier"] == "常"
    assert p["industry_main_wan"] == pytest.approx(-1.0)                # 元件里剔自身只剩 600002
    assert wma._note(p).startswith("影子·止跌吸筹·常")
    assert wma.scan_weak_market_accumulation(days[-1], {"600001"})["results"] == []   # 同段去重


def test_scan_non_weak_day_and_unpublished_flow(monkeypatch):
    days = _wire_scan(monkeypatch, [100 + 0.5 * k for k in range(13)], STAR_PCTS, STAR_MAINS)
    res = wma.scan_weak_market_accumulation(days[-1])
    assert res["market"]["weak"] is False and res["results"] == []
    days = _wire_scan(monkeypatch, IDX_CLOSES, STAR_PCTS, STAR_MAINS)
    monkeypatch.setattr(wma.tc, "get_moneyflow_by_date", lambda d: {})
    with pytest.raises(wma.ScanDataUnavailable):
        wma.scan_weak_market_accumulation(days[-1])


# ---------------------------------------------------------------- 挂接


def test_wiring_signal_chain_api_and_settle_hook():
    import signal_screener
    import screener_api

    sched = {key: (label, minute, needs_index) for key, label, _fn, minute, needs_index in signal_screener._get_scan_schedule()}
    assert sched["weak_market_accumulation"] == ("弱市止跌吸筹", 17 * 60 + 50, True)
    assert screener_api._SCAN_KEYS_BY_SCREENER_NAME["弱市·止跌吸筹"] == ("weak_market_accumulation",)
    paths = {r.path for r in screener_api.router.routes}
    assert any(p.endswith("/scan/weak-market-accumulation") for p in paths)
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "backend" / "zt_archive_tushare.py").read_text()
    assert "_wma.settle_ledger" in src
