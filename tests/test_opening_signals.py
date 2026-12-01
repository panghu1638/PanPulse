"""开盘预警带测试（规则 v1 见 design-opening-band.md §2）。"""
from __future__ import annotations

import pytest

import opening_signals as osig


def seat(symbol="600001", streak=3, seal=10.0, name="甲"):
    return {"symbol": symbol, "ts_code": f"{symbol}.SH", "name": name,
            "streak": streak, "sealed_amount_yi": seal}


def quote(code="600001", open_price=9.0, pre_close=10.0, now_pct=9.5):
    return {"f12": code, "f14": "甲", "f17": open_price, "f18": pre_close,
            "f3": now_pct, "f2": open_price}


class TestLeaders:
    def test_sort_by_streak_then_seal(self, monkeypatch):
        pool = {"stocks": [
            seat("600001", streak=2, seal=50.0, name="低席"),
            seat("600002", streak=5, seal=1.0, name="同板小封单"),
            seat("600003", streak=5, seal=9.0, name="同板大封单"),
            seat("600004", streak=4, seal=99.0, name="四板巨封单"),
        ]}
        monkeypatch.setattr(osig, "_quotes_for", lambda symbols, secids: {})
        result = osig._build_leaders(pool)
        # (lbc 降序, 封单额降序)：5板大封单 > 5板小封单 > 4板巨封单（板数优先）
        assert [s["name"] for s in result["seats"]] == ["同板大封单", "同板小封单", "四板巨封单"]

    def test_low_open_boundaries(self, monkeypatch):
        pool = {"stocks": [seat("600001"), seat("600002", streak=2)]}
        # 600001 开盘 -2.00%（恰等于阈值不算 deep）；600002 开盘约 -1.88%（low）
        monkeypatch.setattr(osig, "_quotes_for", lambda symbols, secids: {
            "600001": quote("600001", open_price=9.80, pre_close=10.0),
            "600002": quote("600002", open_price=9.90, pre_close=10.09),
        })
        seats = {s["symbol"]: s for s in osig._build_leaders(pool)["seats"]}
        assert seats["600001"]["low_open"] is True
        assert seats["600001"]["deep_low_open"] is False  # -2.00 恰等值不触发
        assert seats["600002"]["low_open"] is True

    def test_deep_low_open(self, monkeypatch):
        pool = {"stocks": [seat("600001")]}
        monkeypatch.setattr(osig, "_quotes_for", lambda symbols, secids: {
            "600001": quote("600001", open_price=9.7, pre_close=10.0),  # -3%
        })
        s = osig._build_leaders(pool)["seats"][0]
        assert s["deep_low_open"] is True
        assert s["low_open"] is True

    def test_intra_weak_detection(self, monkeypatch):
        pool = {"stocks": [seat("600001")]}
        monkeypatch.setattr(osig, "_quotes_for", lambda symbols, secids: {
            "600001": quote("600001", open_price=10.0, pre_close=10.0, now_pct=-1.2),  # 开盘0% 盘中-1.2%
        })
        s = osig._build_leaders(pool)["seats"][0]
        assert s["intra_weak"] is True  # now < open - 1.0

    def test_duplicate_upstream_rows_do_not_repeat_leader(self, monkeypatch):
        pool = {"stocks": [
            seat("600001", streak=5, seal=9.0, name="甲"),
            seat("600001", streak=5, seal=9.0, name="甲"),
            seat("600002", streak=4, seal=99.0, name="乙"),
            seat("600003", streak=3, seal=50.0, name="丙"),
            seat("600004", streak=2, seal=10.0, name="丁"),
        ]}
        monkeypatch.setattr(osig, "_quotes_for", lambda symbols, secids: {})
        result = osig._build_leaders(pool)
        assert [s["symbol"] for s in result["seats"]] == ["600001", "600002", "600003"]


class TestSelloffWave:
    def _prev(self):
        return {"stocks": [
            seat("600001", streak=3, name="甲"),
            seat("600002", streak=2, name="乙"),
            seat("600003", streak=1, name="丙"),
            seat("600004", streak=1, name="丁"),
        ]}

    def _down(self, rows):
        return {"stocks": [
            {"symbol": sym, "ts_code": f"{sym}.SH", "name": n, "first_limit_time": t}
            for sym, n, t in rows
        ]}

    def test_time_gate_and_severe_by_lianban(self):
        wave = osig._build_selloff_wave(
            self._prev(),
            self._down([("600001", "甲", "09:31"), ("600002", "乙", "09:35"),
                        ("600003", "丙", "10:05"), ("600009", "外人", "09:40")]),
        )
        # 10:05 的丙过门槛被剔除；外人不昨池不计 → wave_count=2（甲乙）
        assert wave["wave_count"] == 2
        assert wave["wave_lianban"] == 2  # 甲3板乙2板
        assert wave["severe"] is True  # 连板≥2 → severe

    def test_severe_by_count(self):
        wave = osig._build_selloff_wave(
            self._prev(),
            self._down([("600001", "甲", "09:31"), ("600003", "丙", "09:32"),
                        ("600004", "丁", "09:33")]),
        )
        assert wave["wave_count"] == 3
        assert wave["wave_lianban"] == 1
        assert wave["severe"] is True  # count≥3 分支

    def test_mild(self):
        wave = osig._build_selloff_wave(
            self._prev(), self._down([("600003", "丙", "09:40")]),
        )
        assert wave["severe"] is False and wave["mild"] is True

    def test_empty_is_neutral(self):
        wave = osig._build_selloff_wave(self._prev(), {"stocks": []})
        assert wave["wave_count"] == 0 and wave["mild"] is False

    def test_missing_first_limit_down_time_fails_closed(self):
        wave = osig._build_selloff_wave(
            self._prev(),
            self._down([("600001", "甲", None), ("600002", "乙", "09:35")]),
        )
        assert wave["status"] == "degraded"
        assert wave["reason"] == "missing_first_limit_down_time"
        assert wave["wave_count"] == 0
        assert wave["wave_lianban"] == 0
        assert wave["severe"] is False and wave["mild"] is False
        assert wave["hits"] == []


class TestVerdict:
    def _leaders(self, low=False, deep=False):
        return {"seats": [{"low_open": low, "deep_low_open": deep}]}

    def test_defend_on_deep_low_open(self):
        assert osig._verdict(self._leaders(deep=True), {"severe": False},
                             {"red_ratio": 0.8}) == "defend"

    def test_defend_on_severe_wave_or_low_plus_severe(self):
        assert osig._verdict(self._leaders(), {"severe": True}, {"red_ratio": None}) == "defend"
        assert osig._verdict(self._leaders(low=True), {"severe": True}, {}) == "defend"

    def test_defend_on_green_trend(self):
        assert osig._verdict(self._leaders(), {"severe": False}, {"red_ratio": 0.25}) == "defend"

    def test_attack_requires_red_trend_and_clean_leaders(self):
        v = osig._verdict(self._leaders(), {"severe": False, "mild": False}, {"red_ratio": 0.75})
        assert v == "attack"
        # 有低开即不 attack
        assert osig._verdict(self._leaders(low=True), {"severe": False}, {"red_ratio": 0.75}) == "neutral"

    def test_neutral_default(self):
        assert osig._verdict(self._leaders(), {"severe": False}, {"red_ratio": 0.5}) == "neutral"


class TestCircuitBreaker:
    def test_two_failures_open_circuit_then_direct_tencent(self, monkeypatch):
        import emhttp

        calls = {"em": 0, "tx": 0}

        def em_down(*args, **kwargs):
            calls["em"] += 1
            raise RuntimeError("eastmoney down")

        def tx_ok(symbols):
            calls["tx"] += 1
            return {"600001": {"f12": "600001", "f14": "甲", "f3": 1.0,
                               "f17": 10.0, "f18": 10.0}}

        monkeypatch.setattr(emhttp, "get_json_first_ok", em_down)
        monkeypatch.setattr(osig, "_quotes_tx", tx_ok)
        monkeypatch.setattr(osig, "_em_fail_streak", 0, raising=False)
        monkeypatch.setattr(osig, "_em_circuit_until", 0.0, raising=False)

        osig._quotes_for(["600001"], ["1.600001"])  # 第1次：东财挂→腾讯，计数1
        osig._quotes_for(["600001"], ["1.600001"])  # 第2次：再挂→计数2，熔断打开
        result = osig._quotes_for(["600001"], ["1.600001"])  # 第3次：熔断期内直走腾讯

        assert calls["em"] == 2      # 熔断后不再空转东财
        assert calls["tx"] == 3
        assert result["600001"]["f14"] == "甲"
        assert osig._em_fail_streak >= osig._EM_FAIL_THRESHOLD
        assert osig._em_circuit_until > 0

    def test_success_resets_streak(self, monkeypatch):
        import emhttp

        monkeypatch.setattr(
            emhttp, "get_json_first_ok",
            lambda *a, **k: {"data": {"diff": [
                {"f12": "600001", "f14": "甲", "f3": 1.0, "f17": 10.0, "f18": 10.0},
            ]}},
        )
        monkeypatch.setattr(osig, "_em_fail_streak", 1, raising=False)
        osig._quotes_for(["600001"], ["1.600001"])
        assert osig._em_fail_streak == 0  # 成功即清零


class TestOpenPct:
    def test_boundary_and_missing(self):
        assert osig._open_pct_of(quote(open_price=9.8, pre_close=10.0)) == -2.0
        assert osig._open_pct_of({"f17": "-", "f18": 10.0}) is None


class TestTrendFailureIsolation:
    """2026-10-17 审查修复回归：trend 原料失败只降级本块，不得污染已成功的盟主/补跌潮。

    实拍案例：tushare daily 限频 → _build_strong_trend_open 抛异常 → 落进 prev_pool
    外层 except → leaders 被覆盖为 seats=[]（屏幕显示"昨日池暂不可用"），而 wave 保留
    ok+昨池61 —— 同屏自相矛盾，且日志误报"昨日涨停池失败"。"""

    def test_trend_exception_keeps_leaders_and_wave(self, monkeypatch):
        import datetime as _dt
        import opening_signals as osig
        import tushare_client as tc

        def boom(*a, **k):
            raise RuntimeError("tushare daily 限频")

        monkeypatch.setattr(osig, "_build_strong_trend_open", boom)
        monkeypatch.setattr(tc, "_cache_get", lambda k: None)
        monkeypatch.setattr(tc, "_cache_set", lambda *a, **k: None)
        monkeypatch.setattr(tc, "resolve_live_trade_date", lambda d=None: "20261016")
        monkeypatch.setattr(tc, "resolve_trade_date", lambda d=None: "20261016")
        monkeypatch.setattr(tc, "_get_recent_trade_dates", lambda d, n: ["20261015", "20261016"])
        monkeypatch.setattr(
            tc, "get_market_limit_pool",
            lambda d, **k: ({"stocks": [{"symbol": "000001", "ts_code": "000001.SZ",
                                         "name": "X", "streak": 3, "sealed_amount_yi": 9}]}
                            if d == "2026-10-15" else {"stocks": []}),
        )
        monkeypatch.setattr(osig, "_quotes_for", lambda *a, **k: {})

        class _FakeDateTime:
            @staticmethod
            def now():
                return _dt.datetime(2026, 10, 16, 10)
        monkeypatch.setattr(osig, "datetime", _FakeDateTime)

        r = osig.get_opening_signals("2026-10-16")

        # 盟主不被 trend 失败污染：seats 保留（行情缺失也应有 3 席 quote_missing）
        assert r["leaders"]["seats"], "trend 失败不得清空盟主席位"
        assert r["leaders"]["status"] == "ok"
        # 补跌潮保留 ok + 昨池计数
        assert r["selloff_wave"]["status"] == "ok"
        assert r["selloff_wave"]["total_prev_limit_up"] == 1
        # trend 单独降级且 reason 真实
        assert r["strong_trend_open"]["status"] == "degraded"
        assert r["strong_trend_open"]["reason"] == "trend_build"


class TestReversalWarningAttachment:
    @staticmethod
    def _pin_sources(monkeypatch):
        import datetime as _dt
        import fund_feedback as ff
        import fund_momentum as fm
        import tushare_client as tc

        monkeypatch.setattr(tc, "_cache_get", lambda k: None)
        monkeypatch.setattr(tc, "resolve_live_trade_date", lambda d=None: "20261016")
        monkeypatch.setattr(tc, "resolve_trade_date", lambda d=None: "20261016")
        monkeypatch.setattr(tc, "_get_recent_trade_dates", lambda d, n: ["20261015", "20261016"])
        monkeypatch.setattr(
            tc, "get_market_limit_pool",
            lambda d, **k: ({"stocks": [{"symbol": "000001", "ts_code": "000001.SZ",
                                         "name": "X", "streak": 3, "sealed_amount_yi": 9}]}
                            if d == "2026-10-15" else {"stocks": []}),
        )
        monkeypatch.setattr(osig, "_quotes_for", lambda *a, **k: {})
        monkeypatch.setattr(
            osig, "_build_strong_trend_open",
            lambda *a, **k: {"status": "ok", "red_ratio": 0.5},
        )
        monkeypatch.setattr(
            fm, "build_fund_momentum_warning",
            lambda date: {"status": "ok", "stage": "none", "trade_date": date},
        )
        monkeypatch.setattr(
            ff, "build_fund_feedback",
            lambda date: {"status": "ok", "stage": "none", "trade_date": date},
        )
        import sector_fund_lifecycle as sfl

        monkeypatch.setattr(
            sfl, "build_sector_fund_lifecycle",
            lambda date: {"status": "ok", "trade_date": date, "boards": []},
        )

        class _FakeDateTime:
            @staticmethod
            def now():
                return _dt.datetime(2026, 10, 16, 10)

        monkeypatch.setattr(osig, "datetime", _FakeDateTime)

    def test_attaches_block_before_cache(self, monkeypatch):
        import reversal_warning as rw

        self._pin_sources(monkeypatch)
        cached: list[dict] = []
        import tushare_client as tc

        monkeypatch.setattr(tc, "_cache_set", lambda k, v, ttl: cached.append(v))
        monkeypatch.setattr(
            rw, "build_reversal_warning",
            lambda date: {"status": "ok", "stage": "watch", "trade_date": date},
        )

        result = osig.get_opening_signals("2026-10-16")

        assert result["reversal_warning"]["stage"] == "watch"
        assert cached and cached[0]["reversal_warning"]["stage"] == "watch"
        assert result["leaders"]["status"] == "ok"

    def test_build_failure_only_degrades_block(self, monkeypatch):
        import reversal_warning as rw

        self._pin_sources(monkeypatch)

        def boom(*a, **k):
            raise RuntimeError("reversal failed")

        monkeypatch.setattr(rw, "build_reversal_warning", boom)

        result = osig.get_opening_signals("2026-10-16")

        assert result["reversal_warning"]["stage"] == "unavailable"
        assert result["reversal_warning"]["status"] == "degraded"
        assert result["leaders"]["status"] == "ok"
        assert result["selloff_wave"]["status"] == "ok"


class TestFundMomentumAttachment:
    @staticmethod
    def _pin_sources(monkeypatch):
        TestReversalWarningAttachment._pin_sources(monkeypatch)

    def test_attaches_block_before_cache(self, monkeypatch):
        import fund_momentum as fm
        import tushare_client as tc

        self._pin_sources(monkeypatch)
        cached: list[dict] = []
        monkeypatch.setattr(tc, "_cache_set", lambda k, v, ttl: cached.append(v))
        monkeypatch.setattr(
            fm, "build_fund_momentum_warning",
            lambda date: {"status": "ok", "stage": "decay", "trade_date": date},
        )

        result = osig.get_opening_signals("2026-10-16")

        assert result["fund_momentum"]["stage"] == "decay"
        assert cached and cached[0]["fund_momentum"]["stage"] == "decay"
        assert result["leaders"]["status"] == "ok"

    def test_build_failure_only_degrades_block(self, monkeypatch):
        import fund_momentum as fm

        self._pin_sources(monkeypatch)

        def boom(*a, **k):
            raise RuntimeError("fund momentum failed")

        monkeypatch.setattr(fm, "build_fund_momentum_warning", boom)

        result = osig.get_opening_signals("2026-10-16")

        assert result["fund_momentum"]["stage"] == "unavailable"
        assert result["fund_momentum"]["status"] == "degraded"
        assert result["leaders"]["status"] == "ok"
        assert result["selloff_wave"]["status"] == "ok"


class TestFundFeedbackAttachment:
    @staticmethod
    def _pin_sources(monkeypatch):
        TestReversalWarningAttachment._pin_sources(monkeypatch)

    def test_attaches_block_before_cache(self, monkeypatch):
        import fund_feedback as ff
        import tushare_client as tc

        self._pin_sources(monkeypatch)
        cached: list[dict] = []
        monkeypatch.setattr(tc, "_cache_set", lambda k, v, ttl: cached.append(v))
        monkeypatch.setattr(
            ff, "build_fund_feedback",
            lambda date: {
                "status": "ok",
                "stage": "inflow_confirm",
                "trade_date": date,
            },
        )

        result = osig.get_opening_signals("2026-10-16")

        assert result["fund_feedback"]["stage"] == "inflow_confirm"
        assert cached and cached[0]["fund_feedback"]["stage"] == "inflow_confirm"
        assert result["fund_momentum"]["stage"] == "none"
        assert result["leaders"]["status"] == "ok"

    def test_build_failure_only_degrades_block(self, monkeypatch):
        import fund_feedback as ff

        self._pin_sources(monkeypatch)

        def boom(*a, **k):
            raise RuntimeError("fund feedback failed")

        monkeypatch.setattr(ff, "build_fund_feedback", boom)

        result = osig.get_opening_signals("2026-10-16")

        assert result["fund_feedback"]["stage"] == "unavailable"
        assert result["fund_feedback"]["status"] == "degraded"
        assert result["fund_feedback"]["reason"] == "fund_feedback_failed"
        assert result["fund_momentum"]["stage"] == "none"
        assert result["leaders"]["status"] == "ok"
        assert result["selloff_wave"]["status"] == "ok"


class TestEndpointDegradedContract:
    def test_internal_error_keeps_frontend_required_shape(self, monkeypatch):
        def boom(date=None):
            raise RuntimeError("internal failure")

        monkeypatch.setattr(osig, "get_opening_signals", boom)
        payload = osig.opening_signals_endpoint("2026-10-16")

        assert payload["status"] == "degraded"
        assert payload["reason"] == "internal_error"
        for key in ("trade_date", "rule_version", "is_today_live", "verdict", "verdict_label"):
            assert key in payload
        assert payload["leaders"]["status"] == "unavailable"
        assert payload["leaders"]["seats"] == []
        wave = payload["selloff_wave"]
        for key in (
            "status", "reason", "wave_count", "wave_lianban",
            "total_prev_limit_up", "severe", "mild", "hits", "time_gate",
        ):
            assert key in wave
        trend = payload["strong_trend_open"]
        for key in ("status", "reason", "red_ratio"):
            assert key in trend


class TestSectorLifecycleAttachment:
    def test_attaches_block_before_cache(self, monkeypatch):
        import sector_fund_lifecycle as sfl
        import tushare_client as tc

        TestReversalWarningAttachment._pin_sources(monkeypatch)
        cached: list[dict] = []
        monkeypatch.setattr(tc, "_cache_set", lambda k, v, ttl: cached.append(v))
        monkeypatch.setattr(
            sfl, "build_sector_fund_lifecycle",
            lambda date: {"status": "ok", "trade_date": date,
                          "boards": [{"board_code": "BK1", "diagnosis": "retreat"}]},
        )

        result = osig.get_opening_signals("2026-10-16")

        assert result["sector_fund_lifecycle"]["boards"][0]["diagnosis"] == "retreat"
        assert cached and cached[0]["sector_fund_lifecycle"]["trade_date"] == "2026-10-16"
        assert result["fund_feedback"]["stage"] == "none"

    def test_build_failure_only_degrades_block(self, monkeypatch):
        import sector_fund_lifecycle as sfl

        TestReversalWarningAttachment._pin_sources(monkeypatch)

        def boom(*a, **k):
            raise RuntimeError("lifecycle failed")

        monkeypatch.setattr(sfl, "build_sector_fund_lifecycle", boom)

        result = osig.get_opening_signals("2026-10-16")

        block = result["sector_fund_lifecycle"]
        assert block["status"] == "degraded"
        assert block["reason"] == "sector_fund_lifecycle_failed"
        assert block["boards"] == []
        assert result["fund_feedback"]["stage"] == "none"
        assert result["leaders"]["status"] == "ok"


class TestHistoryAndPreOpenGuards:
    """2026-11-27 审查 P0-4 回归：历史日与盘前未竞价时段禁止打实时东财 ulist。"""

    def test_history_day_uses_daily_quote_never_live_ulist(self, monkeypatch):
        import datetime as _dt
        import tushare_client as tc

        TestReversalWarningAttachment._pin_sources(monkeypatch)
        monkeypatch.setattr(
            osig, "_quotes_for",
            lambda *a, **k: (_ for _ in ()).throw(AssertionError("历史日不应调用实时 _quotes_for")),
        )
        monkeypatch.setattr(
            tc, "get_quote",
            lambda sym, d: {
                "trade_date": d, "name": "X",
                "open": 9.6, "pre_close": 10.0, "close": 9.8, "pct_chg": -2.0,
            },
        )

        class _NextMorning:
            @staticmethod
            def now():
                return _dt.datetime(2026, 10, 17, 4, 30)  # 次日凌晨查昨日 2026-10-16

        monkeypatch.setattr(osig, "datetime", _NextMorning)
        result = osig.get_opening_signals("2026-10-16")
        assert result["is_today_live"] is False
        seat0 = result["leaders"]["seats"][0]
        assert seat0["open_pct"] == -4.0
        assert seat0["now_pct"] == -2.0
        assert seat0["deep_low_open"] is True

    def test_today_before_0915_skips_live_quotes_and_intraday_pools(self, monkeypatch):
        import datetime as _dt

        TestReversalWarningAttachment._pin_sources(monkeypatch)
        monkeypatch.setattr(
            osig, "_quotes_for",
            lambda *a, **k: (_ for _ in ()).throw(AssertionError("09:15 前竞价未开不应拉实时快照")),
        )
        monkeypatch.setattr(
            osig, "_build_strong_trend_open",
            lambda *a, **k: (_ for _ in ()).throw(AssertionError("09:15 前不应算强趋红开")),
        )

        class _PreOpen:
            @staticmethod
            def now():
                return _dt.datetime(2026, 10, 16, 8, 50)

        monkeypatch.setattr(osig, "datetime", _PreOpen)
        result = osig.get_opening_signals("2026-10-16")
        assert result["is_today_live"] is True
        assert result["leaders"]["seats"][0]["quote_missing"] is True
