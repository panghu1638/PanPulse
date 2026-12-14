"""分时均价偏离回归·前向验证（2026-11-20 任务 vwap-fade-forward-validation）单测。

纯函数直测 + 临时库行为测试；不触生产库（db.DB_PATH → tmp_path）、不触网络。
"""
from __future__ import annotations

import hashlib
from contextlib import closing
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import db
import minute_archive as ma
import vwap_fade as vf

CN = ZoneInfo("Asia/Shanghai")


@pytest.fixture()
def tmp_db(tmp_path, monkeypatch):
    path = tmp_path / "t.db"
    monkeypatch.setattr(db, "DB_PATH", str(path))
    db.init_db()
    return path


def _bars(closes, amp=None, vol=100.0):
    """按收盘价造 1 分钟 bars：[hhmm, c, h, l, 手, 元]；成交额=价×手×100。"""
    out = []
    for i, c in enumerate(closes):
        t = 9 * 60 + 31 + i
        if t > 11 * 60 + 30:
            t += 90
        out.append([f"{t // 60:02d}:{t % 60:02d}", c, c, c, vol, c * vol * 100])
    return out


def _legacy_shares_bars(bars):
    """把「手」口径 bars 改写为 2026-12-10 修复前腾讯科创板入库的「股」口径（量 ×100，额不变）。"""
    return [[b[0], b[1], b[2], b[3], b[4] * 100.0, b[5]] for b in bars]


# ---------------- 解析 ----------------

class TestParse:
    def test_tx_vol_is_shares_judges_by_dimension_not_prefix(self):
        # 2026-12-10：股口径 ratio≈1、手口径≈100，按中位比率判定；无有效行默认手；单行异常不翻转
        shares = [(15.18, 62700, 950129), (15.06, 48009, 724492), (15.11, 69900, 1053811)]   # 688811 真实行
        hands = [(1452.90, 1346, 195712740.10), (1450.00, 436, 63283303.63)]                # 600519 真实行
        assert ma.tx_vol_is_shares(shares) is True
        assert ma.tx_vol_is_shares(hands) is False
        assert ma.tx_vol_is_shares([]) is False                                   # 停牌零量 → 默认手
        assert ma.tx_vol_is_shares([(15.18, 0, 0), (0, 100, 100), (15.18, 100, 0)]) is False
        assert ma.tx_vol_is_shares(shares + [(10.0, 100, 100000)]) is True      # 一行手口径异常不翻转
        assert ma.tx_vol_is_shares(hands + [(10.0, 1000, 10000)]) is False      # 一行股口径异常不翻转

    def test_em_trends_merges_auction_into_0931(self):
        lines = [
            "2026-11-20 09:30,0.00,10.00,10.00,10.00,200,200000.00,10.000",
            "2026-11-20 09:31,0.00,10.20,10.30,9.90,100,102000.00,10.007",
            "2026-11-20 09:32,0.00,10.10,10.20,10.05,50,50500.00,10.0",
            "2026-11-19 09:31,0.00,9.00,9.10,8.90,10,9000.00,9.0",
        ]
        out = ma.parse_em_trends(lines)
        assert set(out) == {"2026-11-20", "2026-11-19"}
        first = out["2026-11-20"][0]
        assert first == ["09:31", 10.20, 10.30, 9.90, 300.0, 302000.0]
        assert len(out["2026-11-20"]) == 2

    def test_tx_cumulative_is_differenced_and_post_close_dropped(self):
        rows = [
            "0930 1450.89 235 34095914.67",
            "0931 1452.90 1346 195712740.10",
            "0932 1450.00 1782 258968043.73",
            "1500 1485.75 67241 9798036465.92",
            "1530 1485.75 67241 9798036465.92",
        ]
        bars = ma.parse_tx_minute(rows)
        assert [b[0] for b in bars] == ["09:31", "09:32", "15:00"]
        assert bars[0][4] == pytest.approx(1346)            # 竞价 235 + 0931 的 1111
        assert bars[1][4] == pytest.approx(1782 - 1346)
        assert bars[0][2] is None and bars[0][3] is None    # 腾讯无高低价

    def test_tx_star_market_cumulative_shares_normalized_to_hands(self):
        # 2026-12-10 修复：腾讯 minute 对科创板累计量按「股」返回（生产库 644/644 行实证；688811
        # 2026-12-09 归档首根 0931 = 收 15.18 / 62700 / 950129 即股口径），主板才是「手」。旧逻辑
        # 原样差分入库，bar[4] 名为手实为股 → _vwap 缩水 100 倍。现整组判定后 /100 归一，契约恒为手。
        rows = [
            "0930 15.10 3600 54360",             # 竞价 3600 股 / 54360 元 → 36 手
            "0931 15.18 66300 1004489",          # 当分钟 62700 股 / 950129 元 → 627 手
            "0932 15.06 114309 1728981",         # 当分钟 48009 股 / 724492 元 → 480.09 手
            "1500 15.07 151463 2288892",
            "1530 15.07 151463 2288892",
        ]
        bars = ma.parse_tx_minute(rows)
        assert [b[0] for b in bars] == ["09:31", "09:32", "15:00"]
        assert [b[4] for b in bars] == pytest.approx([663.0, 480.09, 371.54])   # 竞价 36 + 0931 的 627
        assert bars[0][5] == pytest.approx(1004489.0)                          # 额不受单位影响（54360 + 950129）
        for b in bars:                                                          # 额/(手×100) ≈ 收盘
            assert b[5] / (b[4] * 100) == pytest.approx(b[1], rel=0.01)


# ---------------- 研究样本 ----------------

class TestUniverse:
    def test_sample_is_md5_mod_10(self):
        for code in ("600519", "000001", "300750", "688981"):
            want = int(hashlib.md5(code.encode()).hexdigest(), 16) % 10 == 0
            assert ma.in_research_sample(code) is want

    def test_filters_st_bj_and_new_listing(self, monkeypatch):
        monkeypatch.setattr(ma, "in_research_sample", lambda code: True)
        rows = [
            {"ts_code": "600001.SH", "name": "甲", "list_date": "20200101"},
            {"ts_code": "600002.SH", "name": "*ST乙", "list_date": "20200101"},
            {"ts_code": "830001.BJ", "name": "丙", "list_date": "20200101"},
            {"ts_code": "600003.SH", "name": "丁", "list_date": "20261001"},
        ]
        assert ma.research_universe(rows, "2026-11-20") == ["600001"]


# ---------------- 信号 ----------------

class TestSignals:
    def test_sell_fixed3_needs_turn_down_and_first_only(self):
        # 均价被前段低价压住，后段冲高 >3% 后拐下两次，只取首个
        closes = [10.0] * 30 + [10.5, 10.6, 10.55, 10.6, 10.5] + [10.4] * 10
        sig = vf.signals_for_day(_bars(closes), prev_close=10.0, amp3=None)
        sells = [s for s in sig if s["arm"] == "sell_fixed3"]
        assert len(sells) == 1 and sells[0]["idx"] == 32
        assert not [s for s in sig if s["arm"].endswith("_norm")]  # amp3 缺档 norm 臂不出

    def test_buy_norm_threshold_scales_with_amp3(self):
        closes = [10.0] * 30 + [9.8, 9.7, 9.75] + [9.8] * 10
        hit = vf.signals_for_day(_bars(closes), prev_close=10.0, amp3=0.04)  # 阈值 2%
        miss = vf.signals_for_day(_bars(closes), prev_close=10.0, amp3=0.08)  # 阈值 4%
        assert [s["idx"] for s in hit if s["arm"] == "buy_norm"] == [32]
        assert not [s for s in miss if s["arm"] == "buy_norm"]

    def test_no_signal_in_last_two_bars(self):
        closes = [10.0] * 30 + [10.6, 10.7, 10.65]
        sig = vf.signals_for_day(_bars(closes), prev_close=10.0, amp3=None)
        assert not sig  # 拐下发生在倒数第 1 根

    def test_star_market_bars_hands_or_legacy_shares_no_false_deviation(self):
        # 2026-12-10 修复：科创板腾讯 bars 两种口径都得算对——新归一（手）与修复前存量 blob（股，
        # 量 ×100）。旧 _vwap 写死 ×100：对「股」口径均价缩水 100 倍 → 全天 dev ≈ +104%，
        # 平淡日拐下即触发假 sell_fixed3（生产账本 688 共 1285 条假信号）。
        quiet = [15.0] * 30 + [15.3, 15.4] + [15.2] * 12          # 最高偏离仅 +2.5%，不到 3% 阈值
        spike = [15.0] * 30 + [15.5, 15.6, 15.55, 15.5] + [15.2] * 5   # 冲高 >3% 后拐下
        for closes, hit in ((quiet, False), (spike, True)):
            hands = _bars(closes, vol=600.0)
            legacy = _legacy_shares_bars(hands)
            assert legacy[0][5] / (legacy[0][4] * legacy[0][1]) == pytest.approx(1.0)   # 确为股口径
            ref = vf.signals_for_day(hands, prev_close=15.0, amp3=None)
            assert vf.signals_for_day(legacy, prev_close=15.0, amp3=None) == ref
            assert vf._vwap(legacy) == pytest.approx(vf._vwap(hands))
            assert all(14.9 < v < 15.6 for v in vf._vwap(legacy))                        # 绝非 0.15
            if hit:
                assert [(s["arm"], s["idx"]) for s in ref] == [("sell_fixed3", 32)]
                assert ref[0]["dev_pct"] == pytest.approx(100 * 0.5 / 15)              # +3.33%，非 +104%
            else:
                assert ref == []   # 旧代码对「股」口径会在 09:32 拐下处出假 sell_fixed3


# ---------------- 账本 ----------------

def _day_inputs(codes, up=11.0, down=9.0, amp3=0.04):
    return {c: {"prev_close": 10.0, "up_limit": up, "down_limit": down, "amp3": amp3} for c in codes}


class TestLedger:
    def test_returns_base_excess_and_sell_sign(self):
        sell_day = [10.0] * 30 + [10.5, 10.6, 10.55, 10.5] + [10.2] * 5
        flat_day = [10.0] * 39
        rows, base = vf.evaluate_day(
            {"600001": _bars(sell_day), "600002": _bars(flat_day)},
            _day_inputs(["600001", "600002"]), research={"600001", "600002"},
        )
        r = next(x for x in rows if x["code"] == "600001" and x["arm"] == "sell_fixed3")
        assert r["entry_price"] == 10.5 and r["close_price"] == 10.2
        raw = 10.2 / 10.5 - 1
        assert r["ret_pct"] == pytest.approx(-raw * 100)
        assert r["excess_pct"] == pytest.approx(-(raw - base) * 100)
        assert r["tradable"] == 1 and r["in_universe"] == 1

    def test_limit_up_entry_not_tradable_and_watch_extra_out_of_universe(self):
        closes = [10.0] * 30 + [9.8, 9.6, 9.7] + [9.9] * 5
        rows, _ = vf.evaluate_day(
            {"600009": _bars(closes)}, _day_inputs(["600009"], up=9.7), research=set(),
        )
        r = next(x for x in rows if x["arm"] == "buy_norm")
        assert r["tradable"] == 0 and r["reason"] == "limit_up_entry"
        assert r["in_universe"] == 0

    def test_rebuild_is_idempotent(self, tmp_db, monkeypatch):
        closes = [10.0] * 30 + [10.5, 10.6, 10.55, 10.5] + [10.2] * 5
        with closing(db.get_conn()) as conn:
            ma.store_bars(conn, "2026-11-20", "600001", "em", _bars(closes))
            conn.commit()
        monkeypatch.setattr(ma, "in_research_sample", lambda code: True)
        loader = lambda d: _day_inputs(["600001"])  # noqa: E731
        n1 = vf.rebuild_ledger("2026-11-20", inputs_loader=loader)
        n2 = vf.rebuild_ledger("2026-11-20", inputs_loader=loader)
        with closing(db.get_conn()) as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM vwap_fade_signals").fetchone()[0]
        assert n1 == n2 == cnt > 0

    def test_rebuild_recomputes_legacy_star_market_shares_blob(self, tmp_db, monkeypatch):
        # 2026-12-10：修复前入库的科创板腾讯 bars 量列为「股」（存量 644 行），_vwap 按量纲自适应后
        # 无需改写 blob 即可精准重算——同一根走势以「股」/「手」两种口径入库，账本结果必须一致且偏离合理
        closes = [15.0] * 30 + [15.5, 15.6, 15.55, 15.5] + [15.2] * 5
        legacy = _legacy_shares_bars(_bars(closes, vol=600.0))
        hands = _bars(closes, vol=600.0)
        monkeypatch.setattr(ma, "in_research_sample", lambda code: True)
        loader = lambda d: {"688811": {"prev_close": 15.0, "up_limit": 16.5, "down_limit": 13.5, "amp3": None}}  # noqa: E731
        got = []
        for bars in (legacy, hands):
            with closing(db.get_conn()) as conn:
                ma.store_bars(conn, "2026-12-09", "688811", "tx", bars)
                conn.commit()
            assert vf.rebuild_ledger("2026-12-09", inputs_loader=loader) == 1
            with closing(db.get_conn()) as conn:
                got.append([tuple(r) for r in conn.execute(
                    "SELECT arm, bar_time, dev_pct, ret_pct, tradable FROM vwap_fade_signals")])
        assert got[0] == got[1]
        assert got[0][0][0] == "sell_fixed3" and got[0][0][2] == pytest.approx(3.3333, abs=1e-3)


# ---------------- 归档 ----------------

class TestArchive:
    def test_skips_archived_and_falls_back_to_tx_today(self, tmp_db):
        with closing(db.get_conn()) as conn:
            ma.store_bars(conn, "2026-11-20", "600001", "em", _bars([10.0] * 5))
            conn.commit()
        calls = []

        def fetch_em(code):
            calls.append(code)
            raise RuntimeError("em blocked")

        def fetch_tx(code):
            return "2026-11-20", _bars([10.0] * 5)

        s = ma.archive_round(["2026-11-20"], ["600001", "600002"], {"600001", "600002"},
                             "2026-11-20", fetch_em=fetch_em, fetch_tx=fetch_tx)
        assert calls == ["600002"]
        assert s["2026-11-20"]["coverage"] == 1.0
        with closing(db.get_conn()) as conn:
            src = conn.execute("SELECT source FROM minute_bar_archive WHERE code='600002'").fetchone()[0]
        assert src == "tx"

    def test_low_coverage_is_reported(self, tmp_db):
        def boom(code):
            raise RuntimeError("down")

        s = ma.archive_round(["2026-11-20"], ["600001", "600002"], {"600001", "600002"},
                             "2026-11-20", fetch_em=boom, fetch_tx=boom)
        assert ma.low_coverage(s, "2026-11-20") is True

    def test_run_once_after_midnight_uses_tx_fallback_for_latest_close_day(self, tmp_db, monkeypatch):
        # 2026-11-27 审查 P0-4 回归：周五凌晨 04:28 补跑周四 11-26 归档时，
        # 东财限流失败仍须走腾讯兜底补齐 11-26（而非拿自然日 11-27 匹配导致旁路）
        import tushare_client as tc
        import watchlist_monitor as wm

        monkeypatch.setattr(tc, "resolve_calendar_trade_date", lambda d: "20261127")
        monkeypatch.setattr(tc, "_recent_trade_dates", lambda c, n: [
            "20261120", "20261123", "20261124", "20261125", "20261126", "20261127",
        ])
        monkeypatch.setattr(ma, "load_research_universe", lambda d: ["600001"])
        monkeypatch.setattr(wm, "list_watchlist", lambda: [])
        monkeypatch.setattr(ma, "fetch_em", lambda c: (_ for _ in ()).throw(RuntimeError("em blocked")))
        monkeypatch.setattr(ma, "fetch_tx", lambda c: ("2026-11-26", _bars([10.0] * 5)))
        monkeypatch.setattr(vf, "rebuild_ledger", lambda d: 1)

        out = ma.run_once(datetime(2026, 11, 27, 4, 28, tzinfo=CN))
        assert out["latest"] == "2026-11-26"
        assert out["summary"]["2026-11-26"]["coverage"] == 1.0


# ---------------- 审计 ----------------

def _audit_rows(days, excess, arm="buy_norm", base=-0.5, start="2026-11-23", ret=None):
    out = []
    for i in range(days):
        d = f"2026-12-{i + 1:02d}" if start == "2026-11-23" else f"2026-11-{16 + i:02d}"
        for _ in range(3):
            out.append({"trade_date": d, "arm": arm, "excess_pct": excess, "base_pct": base,
                        "ret_pct": excess + base if ret is None else ret,
                        "tradable": 1, "in_universe": 1})
    return out


class TestAudit:
    def test_in_sample_excluded_and_collecting_below_min_days(self):
        rows = _audit_rows(5, 1.0, start="2026-11-16") + _audit_rows(10, 1.0)
        s = vf.audit_summary(rows)["buy_norm"]
        assert s["in_sample"]["n"] == 15 and s["forward"]["n"] == 30
        assert s["verdict"].startswith("攒样本中（10/20")

    def test_up_down_day_split(self):
        rows = _audit_rows(3, 1.0, base=0.3) + [
            {**r, "trade_date": r["trade_date"].replace("12-0", "12-1")} for r in _audit_rows(2, 1.0, base=-0.3)
        ]
        s = vf.audit_summary(rows)["buy_norm"]
        assert s["up_days"]["days"] == 3 and s["down_days"]["days"] == 2

    def test_absolute_return_reported_beside_excess(self):
        # 下跌日：跑赢基准 +0.8%，但做T真实盈亏 −0.7%——超额正不等于赚钱
        rows = _audit_rows(3, 0.8, base=-1.5, start="2026-11-16") + _audit_rows(4, 0.8, base=-1.5)
        s = vf.audit_summary(rows, cost=0.2)["buy_norm"]
        assert s["forward"]["mean"] == pytest.approx(0.6)
        assert s["forward_abs"]["mean"] == pytest.approx(-0.9)
        assert s["in_sample_abs"]["mean"] == pytest.approx(-0.9)
        assert s["in_sample_abs"]["n"] == 9 and s["forward_abs"]["n"] == 12


# ---------------- 盯单实验灯 ----------------

def _t(hh, mm, ss=0):
    return datetime(2026, 11, 23, hh, mm, ss, tzinfo=CN)


class TestLive:
    def test_sell_light_on_turn_down_then_expires_and_once_per_day(self):
        tr = vf.LiveTracker()
        seq = [(_t(10, 0), 10.50), (_t(10, 1), 10.60), (_t(10, 2), 10.55)]
        got = []
        for now, px in seq:
            got = tr.observe("600001", px, avg_price=10.0, prev_close=10.0, amp3=None, now=now)
        assert [s["key"] for s in got] == ["vwap_fade_sell"]
        assert tr.observe("600001", 10.55, 10.0, 10.0, None, _t(10, 4)) != []   # 180s 内仍亮
        assert tr.observe("600001", 10.55, 10.0, 10.0, None, _t(10, 6)) == []   # 熄灭
        for now, px in [(_t(10, 7), 10.7), (_t(10, 8), 10.6)]:
            got = tr.observe("600001", px, 10.0, 10.0, None, now)
        assert got == []  # 同日同臂只一次

    def test_buy_light_closed(self):
        # 2026-11-20 关灯：下跌日低吸=接飞刀，前向验证通过前不亮（影子账本照记）
        tr = vf.LiveTracker()
        for now, px in [(_t(10, 0), 9.8), (_t(10, 1), 9.7), (_t(10, 2), 9.75)]:
            got = tr.observe("600001", px, avg_price=10.0, prev_close=10.0, amp3=0.04, now=now)
        assert got == []
        assert "buy_norm" in vf.ARMS


class TestWiring:
    def test_live_signals_wrapper_derives_prev_close(self, monkeypatch):
        monkeypatch.setattr(vf, "LIVE_ENABLED", True)
        monkeypatch.setattr(vf, "_TRACKER", vf.LiveTracker())
        monkeypatch.setattr(vf, "amp3_map", lambda d: {})
        got = []
        for now, px in [(_t(10, 0), 10.50), (_t(10, 1), 10.60), (_t(10, 2), 10.55)]:
            row = {"code": "600001", "price": px, "avg_price": 10.0, "pct_chg": (px / 10.0 - 1) * 100}
            got = vf.live_signals(row, "2026-11-23", now=now)
        assert [s["key"] for s in got] == ["vwap_fade_sell"]

    def test_live_signals_off_or_missing_fields(self, monkeypatch):
        assert vf.live_signals({"code": "600001", "price": 10.0}, "2026-11-23") == []  # 测试环境默认关
        monkeypatch.setattr(vf, "LIVE_ENABLED", True)
        assert vf.live_signals({"code": "600001", "price": 10.0, "pct_chg": 1.0}, "2026-11-23") == []

    def test_audit_script_renders_verdicts(self):
        import sys
        from pathlib import Path

        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
        import vwap_fade_audit

        text = vwap_fade_audit.render(_audit_rows(3, 1.0))
        assert "低吸·归一(0.5×振幅) 裁决** | 攒样本中（3/20 交易日）" in text
        assert text.count("## 成本") == 3
        assert "低吸·归一(0.5×振幅)·前向·绝对 |" in text

    def test_new_signal_keys_not_in_feishu_whitelist(self):
        import watch_rules

        assert not {"vwap_fade_buy", "vwap_fade_sell"} & watch_rules.PATTERN_KEYS


class TestBreaker:
    def test_source_breaker_stops_hammering(self, tmp_db, monkeypatch):
        monkeypatch.setattr(ma, "FETCH_PAUSE", 0)
        calls = {"em": 0, "tx": 0}

        def em(code):
            calls["em"] += 1
            raise RuntimeError("blocked")

        def tx(code):
            calls["tx"] += 1
            raise RuntimeError("501")

        codes = [f"6{i:05d}" for i in range(200)]
        s = ma.archive_round(["2026-11-20"], codes, set(codes), "2026-11-20", fetch_em=em, fetch_tx=tx)
        assert calls["em"] <= ma.BREAKER_STREAK + ma.FETCH_WORKERS
        assert calls["tx"] <= ma.BREAKER_STREAK + ma.FETCH_WORKERS
        assert ma.low_coverage(s, "2026-11-20")

    def test_success_resets_streak(self, tmp_db, monkeypatch):
        monkeypatch.setattr(ma, "FETCH_PAUSE", 0)
        monkeypatch.setattr(ma, "FETCH_WORKERS", 1)
        n = {"i": 0}

        def em(code):
            n["i"] += 1
            if n["i"] % 10 == 0:
                return {"2026-11-20": _bars([10.0] * 5)}
            raise RuntimeError("flaky")

        codes = [f"6{i:05d}" for i in range(100)]
        s = ma.archive_round(["2026-11-20"], codes, set(codes), "2026-11-20",
                             fetch_em=em, fetch_tx=lambda c: (_ for _ in ()).throw(RuntimeError("x")))
        assert n["i"] == 100 and s["2026-11-20"]["archived"] == 10
