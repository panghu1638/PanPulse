# -*- coding: utf-8 -*-
"""盯单信号灯修复回归锁（2026-11-08）。

R1：speed_5m 必须取东财 f11（5 分钟涨跌），f22 与分钟线实算对不上。
R2：涨跌停价当日不变，盘口单帧失败不得让封板灯消失；从未取到涨停价时判词 fail-closed。
"""
import pull_trap_verdict as ptv
import watchlist_monitor as wm
import watchlist_push as wp

TODAY = "2026-11-10"
META = [{"code": "600519", "name": "贵州茅台", "industry": "白酒", "board_code": "", "added_at": None}]
BOOK = {"limit_up": 11.0, "limit_down": 9.0, "bid_vol": 50000, "ask_vol": 0, "seal_amount": 2.3e8}


def _reset_limits():
    wm._limit_prices.clear()
    wm._limit_day = ""
    wm._seal_peaks.clear()
    wm._seal_day = ""


def _quote(**kw):
    base = {"f2": 11.0, "f3": 10.0, "f10": 1.0, "f11": 1.5, "f12": "600519", "f14": "贵州茅台",
            "f15": 11.0, "f21": 1e10, "f22": 0.1, "f62": 1e7, "f100": "白酒Ⅱ", "f184": 1.0}
    base.update(kw)
    return base


def _wire(monkeypatch, books, quote=None):
    """books 依次作为每帧的盘口返回值。"""
    frames = iter(books)
    monkeypatch.setattr(wm, "_batch_quotes", lambda codes: {"600519": quote or _quote()})
    monkeypatch.setattr(wm, "board_index", lambda: {})
    monkeypatch.setattr(wm, "board_fund_window_map", lambda: {})
    monkeypatch.setattr(wm, "flow_history", lambda code: [])
    monkeypatch.setattr(wm, "_line_sector_for", lambda name, today: None)
    monkeypatch.setattr(wm, "_safe_order_book", lambda code: next(frames))


def _frame(today=TODAY):
    payload = {"source_gaps": [], "is_trading_day": True}
    _, rows = wm._assemble_rows(META, payload, today, today.replace("-", ""))
    return rows[0]


def _keys(row):
    return [s["key"] for s in row["signals"]]


# ---------------------------------------------------------------- R1


def test_watch_quote_requests_f11_not_f22():
    fields = wm._ULIST_FIELDS.split(",")
    assert "f11" in fields
    assert "f22" not in fields


def test_watch_speed_uses_f11(monkeypatch):
    _reset_limits()
    _wire(monkeypatch, [dict(BOOK)], _quote(f11=1.5, f22=0.1))
    row = _frame()
    assert row["speed_5m"] == 1.5
    assert "surge" in _keys(row)


def test_push_member_requests_f11_not_f22():
    fields = wp._MEMBER_FIELDS.split(",")
    assert "f11" in fields
    assert "f22" not in fields


def test_push_candidate_speed_uses_f11():
    member = {"f12": "000001", "f14": "平安银行", "f2": 10.0, "f3": 5.0, "f6": 5e8, "f10": 2.5,
              "f11": -1.2, "f15": 10.8, "f21": 30e8, "f22": 0.2, "f62": 1e8, "f184": 20.0}
    picked = wp._pick_from_members([member], "银行", set())
    assert picked[0]["speed_5m"] == -1.2


def test_tencent_placeholders_name_f11():
    """腾讯/同花顺兜底的占位键跟随取值字段，防止 KeyError 式的语义漂移。"""
    import inspect

    assert '"f11": None' in inspect.getsource(wm._batch_quotes_tencent)
    assert '"f22"' not in inspect.getsource(wm._batch_quotes_tencent)


# ---------------------------------------------------------------- R2 涨跌停价


def test_record_limits_merges_and_returns_known_values():
    _reset_limits()
    assert wm.record_limits("600519", 11.0, 9.0, TODAY) == {"limit_up": 11.0, "limit_down": 9.0}
    assert wm.record_limits("600519", None, None, TODAY) == {"limit_up": 11.0, "limit_down": 9.0}


def test_record_limits_empty_when_never_seen():
    _reset_limits()
    assert wm.record_limits("600519", None, None, TODAY) == {}


def test_record_limits_cleared_across_days():
    _reset_limits()
    wm.record_limits("600519", 11.0, 9.0, TODAY)
    assert wm.record_limits("600519", None, None, "2026-11-11") == {}


def test_sealed_signal_survives_single_book_failure(monkeypatch):
    _reset_limits()
    _wire(monkeypatch, [dict(BOOK), None])
    assert "seal_up" in _keys(_frame())
    row = _frame()
    assert row["limit_up"] == 11.0
    assert "seal_up" in _keys(row)


def test_no_limit_signal_when_limits_never_known(monkeypatch):
    _reset_limits()
    _wire(monkeypatch, [None])
    row = _frame()
    assert row.get("limit_up") is None
    assert "seal_up" not in _keys(row)


# ---------------------------------------------------------------- R2 判词 fail-closed


def _bars(n=30):
    return [{"t": f"10:{i:02d}", "open": 10.0, "close": 10.0 + i * 0.01, "high": 10.0 + i * 0.01,
             "low": 9.99, "vol": 100, "amount": 1e6, "avg": 9.9} for i in range(n)]


def test_verdict_unknown_when_limit_up_missing():
    bars = _bars()
    flow = [{"t": b["t"], "main": i * 1e6} for i, b in enumerate(bars)]
    row = {"price": 10.29, "pct_chg": 4.0, "board_pct": 1.5, "excess": 2.5, "limit_up": None, "high": 10.29}
    verdict = ptv.compute_verdict(bars, flow, row)
    assert verdict["verdict"] == "unknown"
    assert verdict["votes"] == {}


def test_verdict_still_judged_when_limit_up_known():
    bars = _bars()
    flow = [{"t": b["t"], "main": i * 1e6} for i, b in enumerate(bars)]
    row = {"price": 10.29, "pct_chg": 4.0, "board_pct": 1.5, "excess": 2.5, "limit_up": 11.0, "high": 10.29}
    assert ptv.compute_verdict(bars, flow, row)["verdict"] != "unknown"
