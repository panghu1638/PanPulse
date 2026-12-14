# -*- coding: utf-8 -*-
"""做T v3.1 第一层核心（2026-12-09）：纯函数递推语义 + 影子台账幂等 + 快照接入隔离。

本文件锁的是「逐根递推零未来函数」「逼空停手闸」「常单/弱单回补分轨」「异常不拖垮快照」，
不锁阈值「正确性」——阈值是预注册假设，由 t0_signal_ledger 攒样本后另开任务证伪。
"""
from __future__ import annotations

import sqlite3

import pytest

import t0_v31_engine as t0


# ---------------------------------------------------------------- 夹具

def _bars(closes, *, vols=None, highs=None, lows=None, start=(9, 31), first_open=None):
    """按收盘价序列造分钟线；量默认 100 手，高/低默认=收盘，均价列不用（引擎自算）。"""
    h, m = start
    out = []
    for i, c in enumerate(closes):
        out.append({
            "t": f"{h:02d}:{m:02d}",
            "open": first_open if (i == 0 and first_open is not None) else c,
            "close": float(c),
            "high": float(highs[i]) if highs else float(c),
            "low": float(lows[i]) if lows else float(c),
            "vol": float(vols[i]) if vols else 100.0,
            "amount": 0.0,
            "avg": None,
        })
        m += 1
        if m == 60:
            h, m = h + 1, 0
    return out


# 早盘急拉后拐头：第 6 根（10.9）贴近日高、拐头向下、仍在轨道上 → 高抛
_RALLY_THEN_TURN = [10.0, 10.1, 10.3, 10.6, 11.0, 10.9]
# 弱单：昨收 10 下方冲高拐头（卖时 c < 昨收）
_WEAK_RALLY_THEN_TURN = [9.5, 9.5, 9.5, 9.75, 9.85, 9.8]


def _conn_factory(path):
    def factory():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        return conn
    return factory


def _rows(path):
    with sqlite3.connect(path) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute("SELECT * FROM t0_signal_ledger ORDER BY id")]


@pytest.fixture(autouse=True)
def _clear_breadth_cache():
    t0._breadth_cache.clear()


# ---------------------------------------------------------------- 阈值分档

@pytest.mark.parametrize("code,expected", [
    ("300001", (True, 2.6, 4.5, -2.0, 18.8)),
    ("688981", (True, 2.6, 4.5, -2.0, 18.8)),
    ("600519", (False, 1.5, 2.8, -1.2, 9.4)),
    ("000001", (False, 1.5, 2.8, -1.2, 9.4)),
])
def test_thresholds_split_by_20cm(code, expected):
    assert t0._thresholds(code) == expected
    assert t0.SQUEEZE_UP_RATIO_PCT == 62.0 and t0.SQUEEZE_MEDIAN_PCT == 0.5
    assert t0.MIN_FORWARD_DAYS == 20


# ---------------------------------------------------------------- 纯函数

def test_flat_open_is_idle_with_no_signals():
    res = t0.evaluate_t0_v31("600001", _bars([10.0] * 30), 10.0)
    assert res["version"] == "v3.1"
    assert res["state"] == "idle" and res["signals"] == []
    assert res["sell"] is None and res["cover"] is None and res["blocked_sell"] is None
    assert res["regime"] == "neutral" and res["regime_label"] == "震·宜倒T"
    assert res["vwap"] == 10.0 and res["dev_pct"] == 0.0
    assert res["rail_pct"] == 1.5 and res["rail_price"] == 10.15
    assert res["on_rail"] is False and res["squeeze_blocked"] is False
    assert res["market_up_ratio_pct"] is None


def test_first_bar_blends_open_and_ema8_recurses():
    bars = _bars([10.3, 10.6], first_open=10.0)
    res = t0.evaluate_t0_v31("600001", bars, 10.0)
    # 首根 px=(10×2+10.3)/3=10.1，vwap=(10.1×100+10.6×100)/200=10.35
    assert res["vwap"] == pytest.approx(10.35)
    # open_price 关键字覆盖首根开盘：px=(9×2+10.3)/3=9.4333 → vwap=10.0167 → round 2位=10.02
    res2 = t0.evaluate_t0_v31("600001", bars, 10.0, open_price=9.0)
    assert res2["vwap"] == pytest.approx(round(((9.0 * 2 + 10.3) / 3 + 10.6) / 2, 2))
    assert res2["price"] == 10.6 and res2["hhmm"] == "09:32" and res2["bar_count"] == 2


def test_zero_volume_falls_back_to_bar_avg_then_close():
    bars = _bars([10.0, 10.4], vols=[0, 0])
    bars[0]["avg"] = 9.9
    bars[1]["avg"] = None
    res = t0.evaluate_t0_v31("600001", bars, 10.0)
    assert res["vwap"] == 10.4          # 全 0 量：首根用 bar.avg，末根 avg 缺用 close


def test_live_high_extends_intraday_amplitude_on_last_bar():
    bars = _bars([10.0, 10.1], highs=[10.0, 10.1])
    base = t0.evaluate_t0_v31("600001", bars, 10.0)
    bumped = t0.evaluate_t0_v31("600001", bars, 10.0, live_high=10.6)
    assert base["amp_pct"] == pytest.approx(1.0)
    assert bumped["amp_pct"] == pytest.approx(6.0)   # (10.6−10.0)/10
    assert bumped["rail_pct"] == pytest.approx(2.1)  # max(1.5, 6×0.35)


def test_early_sell_then_vwap_cover_closes_with_profit():
    closes = _RALLY_THEN_TURN + [10.7, 10.4, 10.45]
    res = t0.evaluate_t0_v31("600001", _bars(closes), 10.0)
    assert res["state"] == "closed"
    assert res["sell"]["price"] == 10.9 and res["sell"]["time"] == "09:36"
    assert res["sell"]["weak"] is False and res["sell"]["seq"] == 6
    assert res["cover"]["kind"] == "cover" and res["cover"]["price"] == 10.45
    assert res["cover"]["profit_pct"] == pytest.approx(4.13)
    assert res["signals"] == [{"key": "t0_cover", "label": "回补·验", "level": "up",
                               "detail": "10.45 锁盈+4.1%"}]
    assert res["blocked_sell"] is None


def test_sold_without_cover_waits_with_down_chip():
    res = t0.evaluate_t0_v31("600001", _bars(_RALLY_THEN_TURN), 10.0)
    assert res["state"] == "sold_wait_cover"
    assert res["cover"] is None
    assert res["signals"] == [{"key": "t0_sell", "label": "高抛·验", "level": "down",
                               "detail": "10.90 待均价补"}]


def test_weak_sell_needs_deep_cover():
    closes = _WEAK_RALLY_THEN_TURN + [9.3, 9.2, 9.1, 9.2]
    res = t0.evaluate_t0_v31("600001", _bars(closes), 10.0)
    assert res["sell"]["weak"] is True and res["sell"]["price"] == 9.8
    # 弱单常单条件（仅 ≤ 卖价×0.994 且 ≤ vwap）不够：第 10 根偏离 ≤ −1.2 才深补
    assert res["state"] == "closed"
    assert res["cover"]["kind"] == "deep_cover" and res["cover"]["price"] == 9.2
    assert res["cover"]["profit_pct"] == pytest.approx(6.12)
    assert res["signals"][0]["key"] == "t0_deep_cover"
    assert res["signals"][0]["detail"] == "9.20 锁盈+6.1%"


def test_weak_sell_without_deep_dip_stays_waiting():
    closes = _WEAK_RALLY_THEN_TURN + [9.7, 9.6, 9.65]     # 回到均价但偏离不够深
    res = t0.evaluate_t0_v31("600001", _bars(closes), 10.0)
    assert res["state"] == "sold_wait_cover"
    assert res["signals"] == [{"key": "t0_sell", "label": "高抛·验", "level": "down",
                               "detail": "9.80 弱单待深补"}]


def test_weak_sell_tail_cover_after_seq_215():
    # 早盘第 6 根水下弱单高抛 @9.8，中途一直高于深补位不回补，拖到第 216 根尾盘（seq>=215）放宽至 ≤卖价×0.994 拐上回补
    closes = _WEAK_RALLY_THEN_TURN + [9.75] * 208 + [9.72, 9.73]
    res = t0.evaluate_t0_v31("600001", _bars(closes), 10.0)
    assert res["sell"]["weak"] is True and res["sell"]["seq"] == 6
    assert res["state"] == "closed" and res["cover"]["kind"] == "deep_cover"
    assert res["cover"]["seq"] == 216


def test_early_sell_fires_at_most_once_even_after_quick_cover():
    # 第 6 根高抛 → 第 9 根回补 → 第 13 根再冲高拐头（仍在早盘 <=45 根）：不得重复二次高抛
    closes = _RALLY_THEN_TURN + [10.7, 10.4, 10.45, 10.9, 11.2, 11.5, 11.4]
    res = t0.evaluate_t0_v31("600001", _bars(closes), 10.0)
    assert res["state"] == "closed"
    assert res["sell"]["seq"] == 6 and res["cover"]["seq"] == 9


def test_squeeze_blocks_sell_and_records_blocked_point():
    closes = _RALLY_THEN_TURN
    breadth = {"up_ratio_pct": 70.0, "median_pct_chg": 0.2}
    res = t0.evaluate_t0_v31("600001", _bars(closes), 10.0, market_breadth=breadth)
    assert res["squeeze_blocked"] is True and res["market_up_ratio_pct"] == 70.0
    assert res["state"] == "blocked_squeeze" and res["signals"] == []
    assert res["sell"] is None and res["cover"] is None
    assert res["blocked_sell"] == {"time": "09:36", "price": 10.9, "gain_pct": 9.0}

    # 中位数触发同样停手；恰好等于阈值不停手
    assert t0.evaluate_t0_v31("600001", _bars(closes), 10.0,
                              market_breadth={"median_pct_chg": 0.6})["squeeze_blocked"] is True
    assert t0.evaluate_t0_v31("600001", _bars(closes), 10.0,
                              market_breadth={"up_ratio_pct": 62.0, "median_pct_chg": 0.5})["state"] == "sold_wait_cover"


def test_regime_labels_follow_last_bar():
    up = t0.evaluate_t0_v31("600001", _bars([10.0, 10.1, 10.2, 10.3, 10.4, 10.5]), 10.0)
    assert up["regime"] == "strong" and up["regime_label"] == "强·护主升"
    down = t0.evaluate_t0_v31("600001", _bars([10.0] * 30 + [9.7]), 10.0)
    assert down["regime"] == "weak" and down["regime_label"] == "弱·防接刀"


def test_no_sell_before_seq_3_or_after_seq_45():
    # 第 2 根就拐头不算（seq<3 无 turn_dn）
    res = t0.evaluate_t0_v31("600001", _bars([10.0, 11.0, 10.9]), 10.0)
    assert res["sell"] is None
    # 第 46 根起不再早盘高抛
    closes = [10.0] * 45 + [10.5, 10.6, 10.9, 11.0, 10.95]
    res = t0.evaluate_t0_v31("600001", _bars(closes), 10.0)
    assert res["sell"] is None and res["state"] == "idle"


def test_cap_gain_blocks_sell_near_limit():
    closes = [10.0, 10.3, 10.7, 10.94]                    # 第 4 根涨 9.4% ≥ cap_gain
    res = t0.evaluate_t0_v31("600001", _bars(closes), 10.0)
    assert res["sell"] is None
    # 同涨幅段对 20cm 票 cap_gain=18.8，只要在极值轨(4.5%)上拐头照样可卖
    closes20 = [10.0, 10.1, 10.2, 11.1, 10.95]
    res20 = t0.evaluate_t0_v31("300001", _bars(closes20), 10.0)
    assert res20["sell"] is not None and res20["sell"]["price"] == 10.95


def test_invalid_inputs_raise():
    with pytest.raises(ValueError):
        t0.evaluate_t0_v31("600001", [], 10.0)
    with pytest.raises(ValueError):
        t0.evaluate_t0_v31("600001", _bars([10.0]), 0.0)


# ---------------------------------------------------------------- 影子台账

def test_ledger_is_idempotent_per_day_code_kind(tmp_path):
    path = tmp_path / "t0.db"
    factory = _conn_factory(path)
    entries = [
        {"code": "600001", "name": "甲", "signal_kind": "t0_sell", "hhmm": "09:36",
         "price": 10.9, "profit_pct": None, "regime": "range", "rail_pct": 1.5,
         "dev_pct": 2.0, "detail": "10.90 待均价补"},
        {"code": "600001", "name": "甲", "signal_kind": "t0_cover", "hhmm": "09:40",
         "price": 10.45, "profit_pct": 4.13, "regime": "range", "rail_pct": 1.5,
         "dev_pct": -1.0, "detail": "10.45 锁盈+4.1%"},
    ]
    assert t0.record_signals(entries, "2026-12-09", factory) == 2
    assert t0.record_signals(entries, "2026-12-09", factory) == 0      # 同日同票同信号幂等
    assert t0.record_signals(entries[:1], "2026-12-10", factory) == 1  # 跨交易日重新记
    rows = _rows(path)
    assert [(r["trade_date"], r["code"], r["signal_kind"], r["price"], r["profit_pct"]) for r in rows] == [
        ("2026-12-09", "600001", "t0_sell", 10.9, None),
        ("2026-12-09", "600001", "t0_cover", 10.45, 4.13),
        ("2026-12-10", "600001", "t0_sell", 10.9, None),
    ]
    assert t0.record_signals([], "2026-12-09", factory) == 0


# ---------------------------------------------------------------- 市场广度

def test_market_breadth_reads_latest_sector_snapshot_with_cache(monkeypatch):
    import market_sources

    calls = []
    breadth = {"up_ratio_pct": 55.0, "median_pct_chg": 0.3, "source": "ths_full_market"}

    def fake_snapshots(trade_date, limit=48):
        calls.append((trade_date, limit))
        return [{"payload": {"stock_level": {"market": {"market_breadth": breadth}}}}]

    monkeypatch.setattr(market_sources, "_read_sector_snapshots", fake_snapshots)
    assert t0._get_market_breadth("2026-12-09") == breadth
    assert t0._get_market_breadth("2026-12-09") == breadth
    assert calls == [("2026-12-09", 1)]                    # 60s 缓存内只读一次
    assert t0._get_market_breadth("2026-12-10") == breadth  # 换日另读
    assert calls[-1] == ("2026-12-10", 1)


def test_market_breadth_failure_returns_none(monkeypatch):
    import market_sources

    def boom(trade_date, limit=48):
        raise RuntimeError("db locked")

    monkeypatch.setattr(market_sources, "_read_sector_snapshots", boom)
    assert t0._get_market_breadth("2026-12-09") is None
    monkeypatch.setattr(market_sources, "_read_sector_snapshots", lambda d, limit=48: [])
    t0._breadth_cache.clear()
    assert t0._get_market_breadth("2026-12-09") is None


# ---------------------------------------------------------------- 快照接入

def _enable(monkeypatch, trends_by_code):
    import pull_trap_verdict as pv

    monkeypatch.setattr(t0, "T0_ENGINE_ENABLED", True)

    def trends(code):
        value = trends_by_code[code]
        if isinstance(value, Exception):
            raise value
        return value
    monkeypatch.setattr(pv, "fetch_trends", trends)
    monkeypatch.setattr(
        t0, "_get_market_breadth",
        lambda today: {"up_ratio_pct": 51.0, "median_pct_chg": 0.1},
    )


def test_attach_disabled_or_outside_session_is_noop(monkeypatch, tmp_path):
    monkeypatch.setattr(t0, "_get_market_breadth", lambda today: pytest.fail("不该取广度"))
    stocks = [{"code": "600001", "name": "甲", "price": 10.9, "pct_chg": 9.0, "signals": []}]
    payload = {"today": "2026-12-09", "in_session": True}
    t0.attach_t0_signals(stocks, payload, _conn_factory(tmp_path / "t0.db"))   # conftest 默认关
    assert stocks[0] == {"code": "600001", "name": "甲", "price": 10.9, "pct_chg": 9.0, "signals": []}
    assert "market_breadth" not in payload

    monkeypatch.setattr(t0, "T0_ENGINE_ENABLED", True)
    payload_off = {"today": "2026-12-09", "in_session": False}
    t0.attach_t0_signals(stocks, payload_off, _conn_factory(tmp_path / "t0.db"))
    assert "t0" not in stocks[0] and "market_breadth" not in payload_off


def test_attach_writes_t0_appends_signals_exposes_breadth_and_ledgers(monkeypatch, tmp_path):
    sold = _bars(_RALLY_THEN_TURN)                                        # 高抛未补
    closed = _bars(_RALLY_THEN_TURN + [10.7, 10.4, 10.45])                # 高抛后回补
    _enable(monkeypatch, {"600001": sold, "600002": closed})
    path = tmp_path / "t0.db"
    stocks = [
        {"code": "600001", "name": "甲", "price": 10.9, "pct_chg": 9.0, "high": 11.0,
         "suspended": False, "signals": [{"key": "surge"}]},
        {"code": "600002", "name": "乙", "price": 10.45, "pct_chg": 4.5, "suspended": False, "signals": []},
        {"code": "600003", "name": "停", "suspended": True, "signals": []},
    ]
    payload = {"today": "2026-12-09", "in_session": True, "stocks": stocks}
    t0.attach_t0_signals(stocks, payload, _conn_factory(path))

    assert payload["market_breadth"] == {"up_ratio_pct": 51.0, "median_pct_chg": 0.1}
    assert stocks[0]["t0"]["state"] == "sold_wait_cover"
    assert stocks[0]["t0"]["sell"]["price"] == 10.9
    assert stocks[0]["signals"] == [{"key": "surge"},
                                    {"key": "t0_sell", "label": "高抛·验", "level": "down",
                                     "detail": "10.90 待均价补"}]
    assert stocks[1]["t0"]["state"] == "closed"
    assert [s["key"] for s in stocks[1]["signals"]] == ["t0_cover"]
    assert "t0" not in stocks[2]                                          # 停牌不评估
    rows = _rows(path)
    assert [(r["code"], r["signal_kind"], r["price"], r["profit_pct"]) for r in rows] == [
        ("600001", "t0_sell", 10.9, None), ("600002", "t0_cover", 10.45, 4.13),
    ]
    # 第二轮同日重跑：台账幂等，不重复落库
    t0.attach_t0_signals(stocks, payload, _conn_factory(path))
    assert len(_rows(path)) == 2


def test_attach_isolates_per_row_failures_and_ledger_errors(monkeypatch, tmp_path):
    good = _bars([10.0] * 30)
    _enable(monkeypatch, {"600001": good, "600002": RuntimeError("trends 全挂"), "600003": good})
    stocks = [
        {"code": "600001", "name": "甲", "price": 10.0, "pct_chg": 0.0, "suspended": False, "signals": []},
        {"code": "600002", "name": "乙", "price": 10.0, "pct_chg": 0.0, "suspended": False, "signals": []},
        # 昨收反推不了（缺 pct_chg）→ 跳过不抛
        {"code": "600003", "name": "丙", "price": 10.0, "suspended": False, "signals": []},
    ]
    payload = {"today": "2026-12-09", "in_session": True}
    t0.attach_t0_signals(stocks, payload, _conn_factory(tmp_path / "t0.db"))
    assert stocks[0]["t0"]["state"] == "idle"
    assert "t0" not in stocks[1] and stocks[1]["signals"] == []
    assert "t0" not in stocks[2]

    # 台账写失败不拖垮快照：行上信号照常写入
    def broken_factory():
        raise RuntimeError("db locked")

    sold = _bars(_RALLY_THEN_TURN)
    _enable(monkeypatch, {"600001": sold})
    stocks = [{"code": "600001", "name": "甲", "price": 10.9, "pct_chg": 9.0, "suspended": False, "signals": []}]
    payload = {"today": "2026-12-09", "in_session": True}
    t0.attach_t0_signals(stocks, payload, broken_factory)
    assert [s["key"] for s in stocks[0]["signals"]] == ["t0_sell"]


def test_build_snapshot_wires_t0_after_verdict_without_verdict_chip(monkeypatch, tmp_path):
    import market_sources
    import pull_trap_verdict as pv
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
                 "VALUES ('600519', '贵州茅台', '白酒', '2026-12-01T09:00:00')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(market_sources, "_is_calendar_trading_day", lambda now: True)
    monkeypatch.setattr(market_sources, "_is_intraday_window", lambda now: True)
    monkeypatch.setattr(wm, "_batch_quotes", lambda codes: {"600519": {
        "f2": 10.9, "f3": 9.0, "f12": "600519", "f14": "贵州茅台", "f100": "白酒Ⅱ"}})
    monkeypatch.setattr(wm, "board_index", lambda: {"白酒": {"code": "", "pct": 1.0, "fund_yi": None}})
    monkeypatch.setattr(wm, "_fill_board_codes", lambda watch: watch)
    monkeypatch.setattr(wm, "fetch_order_book", lambda code, timeout=8.0: {
        "limit_up": 11.0, "limit_down": 9.0, "avg_price": 10.5,
    })
    monkeypatch.setattr(wm, "minute_flow_for", lambda code, today: {})
    monkeypatch.setattr(wm, "flow_history", lambda code: [])
    monkeypatch.setattr(wm, "board_fund_window_map", lambda: {})
    monkeypatch.setattr(wm, "_line_sector_for", lambda industry, today: None)
    monkeypatch.setattr(wm, "_attach_rule_section", lambda *a, **k: None)
    pv.reset_ledger_memory()
    # 判词：单边拉升 + 压在均价下 + 资金背离 → 疑似诱多（原先会插 signals[0] chip）
    closes = [round(10.0 + 0.03 * i, 3) for i in range(30)]
    verdict_bars = [{"t": f"10:{i:02d}", "open": closes[i - 1] if i else closes[0], "close": c,
                     "high": c, "low": c, "vol": 100.0, "amount": 1e7, "avg": round(c + 0.05, 3)}
                    for i, c in enumerate(closes)]
    flow = [{"t": b["t"], "main": 0.0 - i * (0.5e8 / 29)} for i, b in enumerate(verdict_bars)]
    monkeypatch.setattr(pv, "VERDICT_ENABLED", True)
    monkeypatch.setattr(pv, "fetch_minute_flow", lambda code: flow)
    _enable(monkeypatch, {"600519": verdict_bars})
    monkeypatch.setattr(t0, "_get_market_breadth", lambda today: None)

    payload = wm._build_snapshot()
    row = payload["stocks"][0]
    assert row["verdict"]["verdict"] == "trap"
    assert "verdict" not in {s["key"] for s in row["signals"]}      # emit_signal=False
    assert row["t0"]["version"] == "v3.1"
    assert payload["market_breadth"] is None
    with sqlite3.connect(db) as check:
        assert check.execute("SELECT COUNT(*) FROM watch_verdict_ledger").fetchone()[0] == 1
