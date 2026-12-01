# -*- coding: utf-8 -*-
"""证据层单测（2026-10-02）：交叉命中 / 器证据卡 / 分层边界 / 红线降层 / 端点附着。

纯函数直测 + 临时库行为测试；不触生产库（db.DB_PATH 指向 tmp_path）。
"""
import sqlite3
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import db  # noqa: E402
import regime_stats  # noqa: E402
import screener_intelligence as si  # noqa: E402
from screener_base import SHADOW_PREFIX  # noqa: E402


# ---------------- 纯函数：分层边界 ----------------

class TestStrengthOf:
    def test_strong_requires_a_tier_and_regime_floor(self):
        regime = {"n": si.REGIME_FLOOR, "win": 55.0, "med": 0.4}
        all_ok = {"n": si.ALL_FLOOR, "win": 60.0, "med": 0.5}
        # A 级 + 档切片达标 = 强
        assert si.strength_of("A", all_ok, regime) == "strong"
        # B 级同样证据只到正（强证据专属 A 级）
        assert si.strength_of("B", all_ok, regime) == "positive"

    def test_regime_n_below_floor_not_counted(self):
        regime = {"n": si.REGIME_FLOOR - 1, "win": 80.0, "med": 2.0}
        all_stats = {"n": 5, "win": 40.0, "med": -0.2}
        assert si.strength_of("A", all_stats, regime) == "weak"

    def test_all_sample_floor_path(self):
        all_ok = {"n": si.ALL_FLOOR, "win": 52.0, "med": 0.1}
        assert si.strength_of("B", all_ok, None) == "positive"
        # n=29 不达线：弱，且数字照给（样本不足不拦截）
        all_short = {"n": si.ALL_FLOOR - 1, "win": 70.0, "med": 1.0}
        assert si.strength_of("A", all_short, None) == "weak"

    def test_negative_median_blocks(self):
        regime = {"n": 20, "win": 60.0, "med": -0.1}
        all_stats = {"n": 40, "win": 55.0, "med": 0.2}
        # 档切片中位为负不达标；全样本达标仍可到正
        assert si.strength_of("B", all_stats, regime) == "positive"
        assert si.strength_of("A", {"n": 0, "win": None, "med": None}, regime) == "weak"


class TestItemStrengthAndRedline:
    def test_best_of_strategies(self):
        assert si.item_strength(["weak", "positive", "weak"], False) == "positive"
        assert si.item_strength(["weak"], False) == "weak"

    def test_redline_degrades_to_weak(self):
        # 红线=流动性风险优先于战绩：至多弱证据层
        assert si.item_strength(["strong"], True) == "weak"
        assert si.item_strength(["positive"], True) == "weak"

    def test_note_has_redline(self):
        assert si.note_has_redline("前排票·红线10日92%⚠") is True
        assert si.note_has_redline("普通票·换手12%") is False
        assert si.note_has_redline(None) is False


class TestEvidenceChip:
    def test_regime_chip_with_insufficient_mark(self):
        regime = {"n": 5, "win": 60.0, "med": 0.8}
        text = si.evidence_chip("A", "现役", "弱势", regime, {"n": 40, "win": 51.0, "med": 0.2})
        assert "弱势档" in text and "n=5" in text and "样本不足" in text

    def test_fallback_to_all_sample(self):
        text = si.evidence_chip("B", "观察", None, None, {"n": 35, "win": 53.0, "med": 0.3})
        assert "全样本" in text and "n=35" in text and "样本不足" not in text

    def test_no_sample(self):
        text = si.evidence_chip("B", "观察", "震荡", None, {"n": 0, "win": None, "med": None})
        assert "暂无已结算样本" in text


# ---------------- 临时库：证据卡 / 交叉命中 / 总览附着 ----------------

def _make_db(tmp_path, monkeypatch):
    path = tmp_path / "reviews.db"
    monkeypatch.setattr(db, "DB_PATH", str(path))
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE screeners (
            id INTEGER PRIMARY KEY, name TEXT, description TEXT DEFAULT '',
            hold_days INTEGER DEFAULT 2, target_pct REAL DEFAULT 10,
            benchmark TEXT DEFAULT '000300.SH', color TEXT DEFAULT '',
            sort_order INTEGER DEFAULT 0, archived INTEGER DEFAULT 0,
            created_at TEXT DEFAULT '', updated_at TEXT DEFAULT ''
        );
        CREATE TABLE screener_picks (
            id INTEGER PRIMARY KEY, screener_id INTEGER, pick_date TEXT,
            symbol TEXT, name TEXT DEFAULT '', entry_close REAL,
            entry_trade_date TEXT DEFAULT '', note TEXT DEFAULT '',
            sector TEXT DEFAULT '', risk_level TEXT DEFAULT '',
            day_returns TEXT DEFAULT '', day_excess TEXT DEFAULT '',
            max_return_pct REAL, end_return_pct REAL, next_day_return_pct REAL,
            max_excess_pct REAL, end_excess_pct REAL, next_day_excess_pct REAL,
            settled INTEGER DEFAULT 0, unbuyable INTEGER DEFAULT 0,
            evaluated_at TEXT DEFAULT '', created_at TEXT DEFAULT ''
        );
        """
    )
    return conn


def _inject_bench(monkeypatch, mapping):
    monkeypatch.setattr(regime_stats, "_bench_cache", dict(mapping))
    monkeypatch.setattr(regime_stats, "_bench_cache_at", time.monotonic())
    # 证据卡有进程内 TTL 缓存：测试间必须清，防止跨用例污染
    monkeypatch.setattr(si, "_evidence_cache", {})


def _pick(sid, date, symbol, next_exc, note="", settled=1):
    return (sid, date, symbol, f"票{symbol}", None, date, note, "", "",
            "[]", "[]", None, next_exc, next_exc, next_exc, next_exc, next_exc,
            settled, 0, "", "")


def _insert_picks(conn, rows):
    conn.executemany(
        """INSERT INTO screener_picks
           (screener_id, pick_date, symbol, name, entry_close, entry_trade_date,
            note, sector, risk_level, day_returns, day_excess, max_return_pct,
            end_return_pct, next_day_return_pct, max_excess_pct, end_excess_pct,
            next_day_excess_pct, settled, unbuyable, evaluated_at, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        rows,
    )
    conn.commit()


class TestT1Stats:
    def test_current_gen_filter_and_buckets(self, tmp_path, monkeypatch):
        conn = _make_db(tmp_path, monkeypatch)
        conn.execute("INSERT INTO screeners (id, name) VALUES (19, '一进二·换手首板')")
        conn.commit()
        _inject_bench(monkeypatch, {"2026-09-14": -0.5, "2026-09-15": 0.5})
        _insert_picks(conn, [
            _pick(19, "2026-09-14", "600001", 1.0),   # 弱势 · 计入
            _pick(19, "2026-09-14", "600002", 3.0),   # 弱势 · 计入
            _pick(19, "2026-09-15", "600003", -1.0),  # 震荡 · 计入
            _pick(19, "2026-09-14", "600004", 9.0, note="旧规·x"),     # 分轨剔除
            _pick(19, "2026-09-14", "600005", 9.0, note=f"{SHADOW_PREFIX}d"),  # 分轨剔除
            _pick(19, "2026-09-14", "600006", 9.0, settled=0),         # 未结算剔除
        ])
        stats = si.screener_t1_stats(conn, 19)
        assert stats["all"]["n"] == 3
        assert stats["regimes"]["弱势"]["n"] == 2
        assert stats["regimes"]["震荡"]["n"] == 1
        assert stats["regimes"]["弱势"]["win"] == 100.0


class TestEvidenceFor:
    def test_card_shape_and_tier(self, tmp_path, monkeypatch):
        conn = _make_db(tmp_path, monkeypatch)
        conn.execute("INSERT INTO screeners (id, name) VALUES (19, '一进二·换手首板')")
        conn.commit()
        _inject_bench(monkeypatch, {"2026-09-14": -0.5})
        _insert_picks(conn, [_pick(19, "2026-09-14", f"60000{i}", 1.0) for i in range(12)])
        card = si.evidence_for(conn, 19, "2026-09-14")
        # A 级 + 弱势档 n=12 胜100% 中位+1.0 → 强证据
        assert card["tier"] == "A"
        assert card["regime_tag"] == "弱势"
        assert card["strength"] == "strong"
        assert "弱势档" in card["chip"]
        # memo 复用：同请求内第二张卡同引用语义（不重复算库）
        memo: dict = {}
        si.evidence_for(conn, 19, "2026-09-14", memo)
        assert 19 in memo


class TestCrossHits:
    def test_map_excludes_archived_and_marks_shadow(self, tmp_path, monkeypatch):
        conn = _make_db(tmp_path, monkeypatch)
        conn.executemany(
            "INSERT INTO screeners (id, name, sort_order, archived) VALUES (?,?,?,?)",
            [(19, "一进二·换手首板", 0, 0), (22, "埋伏·资金吸筹", 1, 0), (13, "企稳·支撑低吸", 2, 1)],
        )
        conn.commit()
        _insert_picks(conn, [
            _pick(19, "2026-09-14", "600100", 1.0),
            _pick(22, "2026-09-14", "600100", 1.0, note=f"{SHADOW_PREFIX}defend"),
            _pick(13, "2026-09-14", "600100", 1.0),   # 退役器：不可见
            _pick(22, "2026-09-14", "600200", 1.0),
        ])
        hits = si.cross_hits_map(conn, "2026-09-14")
        assert [h["screener_id"] for h in hits["600100"]] == [19, 22]
        assert hits["600100"][1]["shadow"] is True
        assert "600100" in hits and 13 not in [h["screener_id"] for h in hits["600100"]]

    def test_attach_excludes_self_and_flags_redline(self, tmp_path, monkeypatch):
        conn = _make_db(tmp_path, monkeypatch)
        conn.executemany(
            "INSERT INTO screeners (id, name, sort_order, archived) VALUES (?,?,?,?)",
            [(19, "一进二·换手首板", 0, 0), (22, "埋伏·资金吸筹", 1, 0)],
        )
        conn.commit()
        _insert_picks(conn, [
            _pick(19, "2026-09-14", "600100", 1.0, note="前排票·红线10日92%⚠"),
            _pick(22, "2026-09-14", "600100", 1.0),
        ])
        picks = [{"pick_date": "2026-09-14", "symbol": "600100", "note": "前排票·红线10日92%⚠"}]
        si.attach_cross_hits(conn, picks, 19)
        assert picks[0]["cross_hit_count"] == 1
        assert picks[0]["cross_hits"][0]["screener_id"] == 22
        assert picks[0]["redline"] is True


class TestAnnotateOverviewItems:
    def test_tiers_and_evidence_note(self, tmp_path, monkeypatch):
        conn = _make_db(tmp_path, monkeypatch)
        conn.executemany(
            "INSERT INTO screeners (id, name, sort_order, archived) VALUES (?,?,?,?)",
            [(19, "一进二·换手首板", 0, 0), (22, "埋伏·资金吸筹", 1, 0)],
        )
        conn.commit()
        _inject_bench(monkeypatch, {"2026-09-14": -0.5})
        # #19：A 级，弱势档 12 只全胜 → 强证据；#22：零样本 → 弱
        _insert_picks(conn, [_pick(19, "2026-09-14", f"60000{i}", 1.0) for i in range(12)])
        items = [{
            "symbol": "600100", "name": "票", "sector": "", "latest_cum": None,
            "best_sort": 0,
            "strategies": [
                {"screener_id": 19, "screener_name": "一进二·换手首板", "note": "", "risk": ""},
                {"screener_id": 22, "screener_name": "埋伏·资金吸筹", "note": "5日净额+2.1亿", "risk": ""},
            ],
        }]
        out = si.annotate_overview_items(conn, "2026-09-14", items)
        st19, st22 = out[0]["strategies"]
        assert st19["tier"] == "A" and st19["evidence"]["strength"] == "strong"
        assert st22["tier"] == "C" and st22["evidence"]["strength"] == "weak"  # #22 于 2026-11-03 退役
        assert out[0]["evidence_tier"] == "strong"
        assert "强证据" in out[0]["evidence_note"] and "现役" in out[0]["evidence_note"]
        assert out[0]["redline"] is False

    def test_redline_strategy_degrades_item(self, tmp_path, monkeypatch):
        conn = _make_db(tmp_path, monkeypatch)
        conn.execute("INSERT INTO screeners (id, name) VALUES (19, '一进二·换手首板')")
        conn.commit()
        _inject_bench(monkeypatch, {"2026-09-14": -0.5})
        _insert_picks(conn, [_pick(19, "2026-09-14", f"60000{i}", 1.0) for i in range(12)])
        items = [{
            "symbol": "600100", "name": "票", "sector": "", "latest_cum": None, "best_sort": 0,
            "strategies": [{
                "screener_id": 19, "screener_name": "一进二·换手首板",
                "note": "前排票·红线30日188%⚠", "risk": "",
            }],
        }]
        out = si.annotate_overview_items(conn, "2026-09-14", items)
        assert out[0]["evidence_tier"] == "weak"
        assert out[0]["redline"] is True
        assert out[0]["strategies"][0]["redline"] is True
        assert "红线风险降层" in out[0]["evidence_note"]
        # 降层后仍展示原最优器证据：A级+档位战绩可见
        assert "现役" in out[0]["evidence_note"]


# ---------------- 端点附着：today_overview / list_picks ----------------

def _workbench_request():
    """本机脚本请求桩（2026-10-30 审查 C2）：直调 list_picks 等带惰性评估的
    GET handler 时，用 marker+代理密钥头模拟本机工作台触发条件。"""
    import types

    import local_security

    class _Headers(dict):
        def __init__(self, src):
            super().__init__({k.lower(): v for k, v in src.items()})

        def get(self, key, default=None):
            return super().get(key.lower(), default)

    headers = {"X-Stock-Review-Client": "decision-workbench"}
    if local_security._PROXY_SECRET:
        headers[local_security.PROXY_SECRET_HEADER] = local_security._PROXY_SECRET
    return types.SimpleNamespace(headers=_Headers(headers))


class TestEndpointAttachment:
    def test_today_overview_carries_evidence(self, tmp_path, monkeypatch):
        import screener_api

        conn = _make_db(tmp_path, monkeypatch)
        conn.executemany(
            "INSERT INTO screeners (id, name, sort_order, archived) VALUES (?,?,?,0)",
            [(19, "一进二·换手首板", 0), (22, "埋伏·资金吸筹", 1)],
        )
        _inject_bench(monkeypatch, {"2026-09-14": -0.5})
        # #19 弱势档 12 只全胜（A 级强证据）；当日两只候选：600100 双器命中
        _insert_picks(conn, [
            *[_pick(19, "2026-09-14", f"60000{i}", 1.0) for i in range(12)],
            _pick(19, "2026-09-14", "600100", 1.0, settled=0),
            _pick(22, "2026-09-14", "600100", 1.0, settled=0),
        ])
        conn.close()

        db_path = str(tmp_path / "reviews.db")

        def _factory():
            c = sqlite3.connect(db_path)
            c.row_factory = sqlite3.Row
            return c

        monkeypatch.setattr(screener_api, "get_conn", _factory)
        out = screener_api.today_overview("2026-09-14")
        item = next(it for it in out["items"] if it["symbol"] == "600100")
        assert item["evidence_tier"] == "strong"
        assert len(item["strategies"]) == 2
        assert item["strategies"][0]["tier"] == "A"
        assert item["strategies"][0]["evidence"]["chip"]

    def test_list_picks_carries_cross_hits(self, tmp_path, monkeypatch):
        import screener_api

        conn = _make_db(tmp_path, monkeypatch)
        conn.executemany(
            "INSERT INTO screeners (id, name, sort_order, archived) VALUES (?,?,?,0)",
            [(19, "一进二·换手首板", 0), (22, "埋伏·资金吸筹", 1)],
        )
        _insert_picks(conn, [
            _pick(19, "2026-09-14", "600100", 1.0, settled=0, note="前排·红线10日92%⚠"),
            _pick(22, "2026-09-14", "600100", 1.0, settled=0),
        ])
        conn.close()

        db_path = str(tmp_path / "reviews.db")

        def _factory():
            c = sqlite3.connect(db_path)
            c.row_factory = sqlite3.Row
            return c

        monkeypatch.setattr(screener_api, "get_conn", _factory)
        monkeypatch.setattr(screener_api, "_latest_trade_date_iso", lambda: "2026-09-14")
        monkeypatch.setattr(screener_api, "_benchmark_by_date", lambda *a, **k: {})
        monkeypatch.setattr(screener_api, "_ensure_in_progress_evaluated", lambda *a, **k: None)
        out = screener_api.list_picks(19, None, request=_workbench_request())
        assert len(out) == 1
        assert out[0]["cross_hit_count"] == 1
        assert out[0]["cross_hits"][0]["screener_id"] == 22
        assert out[0]["redline"] is True


# ---------------- v2（2026-10-02）：条件跟踪全器通用化 + 盘面适配榜 ----------------

class TestGenericThesis:
    def test_generic_evaluator_thresholds(self):
        import pick_thesis as pt

        # 数据不足：无逐日收益
        assert pt._eval_generic({"note": ""}, [])[0] == "数据不足"
        # 条件失效：最深 ≤ -5（破位线与前端 PICK_BREAK_PCT 同源）
        assert pt._eval_generic({}, [-5.0])[0] == "条件失效"
        assert pt._eval_generic({}, [1.0, -5.1])[0] == "条件失效"
        # 走弱：-5 < 最深 ≤ -3
        assert pt._eval_generic({}, [-3.0])[0] == "走弱"
        # 符合预期：未触走弱线且最新累计 ≥ 0
        assert pt._eval_generic({}, [-1.0, 2.0])[0] == "符合预期"
        # 待验证：最新为负但未触走弱线
        assert pt._eval_generic({}, [-1.0])[0] == "待验证"
        # detail 明示价格代理口径
        assert "价格代理" in pt._eval_generic({}, [-1.0])[1]

    def test_thesis_for_row_falls_back_to_generic(self):
        import pick_thesis as pt

        row = {"note": "题材聚集3家·10:12封"}
        status, detail = pt._thesis_for_row(row, [2.0], False, "一进二·换手首板")
        assert status == "符合预期"
        assert "价格代理" in detail
        # 专用评估器优先：#22 同器再入选仍走资金持续代理
        status22, _ = pt._thesis_for_row({"note": "5日净额+2亿"}, [0.5], True, "埋伏·资金吸筹")
        assert status22 == "符合预期"

    def test_refresh_covers_screener_without_specific_evaluator(self, tmp_path, monkeypatch):
        import pick_thesis as pt

        conn = _make_db(tmp_path, monkeypatch)
        conn.execute("INSERT INTO screeners (id, name, archived) VALUES (19, '一进二·换手首板', 0)")
        # 未结算票 + 逐日收益：day_returns="[1.0, 2.5]"
        _insert_picks(conn, [
            (19, "2026-09-14", "600100", "票", None, "2026-09-14", "", "", "",
             "[1.0, 2.5]", "[]", None, 2.5, 2.5, 2.5, 2.5, 2.5, 0, 0, "", ""),
        ])
        updated = pt.refresh_thesis_statuses(19, conn)
        assert updated == 1
        got = pt.get_thesis_map(19, conn)
        assert got["600100@2026-09-14"]["status"] == "符合预期"
        assert "价格代理" in got["600100@2026-09-14"]["detail"]

    def test_list_picks_attaches_thesis_for_all_screeners(self, tmp_path, monkeypatch):
        import screener_api

        conn = _make_db(tmp_path, monkeypatch)
        conn.execute("INSERT INTO screeners (id, name, archived) VALUES (19, '一进二·换手首板', 0)")
        _insert_picks(conn, [
            (19, "2026-09-14", "600100", "票", None, "2026-09-14", "", "", "",
             "[]", "[]", None, None, None, None, None, None, 0, 0, "", ""),
        ])
        conn.close()
        db_path = str(tmp_path / "reviews.db")

        def _factory():
            c = sqlite3.connect(db_path)
            c.row_factory = sqlite3.Row
            return c

        monkeypatch.setattr(screener_api, "get_conn", _factory)
        monkeypatch.setattr(screener_api, "_latest_trade_date_iso", lambda: "2026-09-14")
        monkeypatch.setattr(screener_api, "_benchmark_by_date", lambda *a, **k: {})
        monkeypatch.setattr(screener_api, "_ensure_in_progress_evaluated", lambda *a, **k: None)
        out = screener_api.list_picks(19, None, request=_workbench_request())
        # v2：非 #13/#18/#22 的器也带条件状态（价格代理口径）
        assert out[0]["thesis"] is not None
        assert out[0]["thesis"]["status"] == "数据不足"


class TestRegimeFitEndpoint:
    def test_fit_board_sorted_and_tagged(self, tmp_path, monkeypatch):
        import screener_api

        conn = _make_db(tmp_path, monkeypatch)
        conn.executemany(
            "INSERT INTO screeners (id, name, sort_order, archived) VALUES (?,?,?,0)",
            [(19, "一进二·换手首板", 0), (22, "埋伏·资金吸筹", 1)],
        )
        _inject_bench(monkeypatch, {"2026-09-14": -0.5, "2026-09-15": 0.5})
        # #19 弱势档 12 只全胜（A级→强）；#22 零样本（弱）；另有一条 9-15 的票拉高信号日
        _insert_picks(conn, [
            *[_pick(19, "2026-09-14", f"60000{i}", 1.0) for i in range(12)],
            _pick(22, "2026-09-15", "600200", 1.0),
        ])
        conn.close()
        db_path = str(tmp_path / "reviews.db")

        def _factory():
            c = sqlite3.connect(db_path)
            c.row_factory = sqlite3.Row
            return c

        monkeypatch.setattr(screener_api, "get_conn", _factory)
        monkeypatch.setattr(screener_api, "_latest_trade_date_iso", lambda: "2026-09-15")
        out = screener_api.screener_regime_fit()
        # 信号日取最大 pick_date=2026-09-15（震荡档）；排序：强在前
        assert out["date"] == "2026-09-15"
        assert out["regime_tag"] == "震荡"
        assert out["items"][0]["screener_id"] == 19
        # 震荡档零切片 → 回落全样本（n=12<30 明示样本不足）→ 弱证据（诚实降级）
        assert out["items"][0]["strength"] == "weak"
        assert "全样本" in out["items"][0]["chip"]
        assert all("chip" in it and it["chip"] for it in out["items"])
        # 10-02 契约2 数据源：行携带结构化档切片（前端拼 ScreenerRegimeStatsMap
        # 做盘面感知排序；chip 是文案不可机读，故必须有结构化字段）
        for it in out["items"]:
            ev = it["evidence"]
            assert set(ev.keys()) >= {"regime_tag", "regime", "all"}
            assert ev["regime_tag"] in ("大跌", "弱势", "震荡", "普涨", None)
            for slice_key in ("regime", "all"):
                slice_ = ev[slice_key]
                if slice_ is not None:
                    assert set(slice_.keys()) >= {"n", "win", "med"}
                    assert isinstance(slice_["n"], int)

    def test_empty_db_degrades_gracefully(self, tmp_path, monkeypatch):
        import screener_api

        _make_db(tmp_path, monkeypatch)
        db_path = str(tmp_path / "reviews.db")

        def _factory():
            c = sqlite3.connect(db_path)
            c.row_factory = sqlite3.Row
            return c

        monkeypatch.setattr(screener_api, "get_conn", _factory)
        monkeypatch.setattr(screener_api, "_latest_trade_date_iso", lambda: "2026-09-14")
        monkeypatch.setattr(regime_stats, "_bench_cache", {})
        monkeypatch.setattr(regime_stats, "_bench_cache_at", time.monotonic())
        out = screener_api.screener_regime_fit()
        assert out["items"] == [] and out["count"] == 0

    def test_real_exception_raises_not_fake_empty(self, tmp_path, monkeypatch):
        """失败态≠空态（Codex 复查 2026-10-02 必修项）。

        证据计算故障必须显式 500——旧行为把异常伪装成「暂无现役选股器」
        空榜，恰好骗过最需要知道故障的日子。
        """
        import screener_api
        from fastapi import HTTPException

        conn = _make_db(tmp_path, monkeypatch)
        conn.execute(
            "INSERT INTO screeners (id, name, sort_order, archived) VALUES (19,'一进二·换手首板',0,0)",
        )
        conn.commit()
        conn.close()
        db_path = str(tmp_path / "reviews.db")

        def _factory():
            c = sqlite3.connect(db_path)
            c.row_factory = sqlite3.Row
            return c

        def _boom(*_a, **_k):
            raise RuntimeError("模拟证据计算故障")

        monkeypatch.setattr(screener_api, "get_conn", _factory)
        monkeypatch.setattr(screener_api, "_latest_trade_date_iso", lambda: "2026-09-15")
        monkeypatch.setattr(regime_stats, "_bench_cache", {})
        monkeypatch.setattr(regime_stats, "_bench_cache_at", time.monotonic())
        monkeypatch.setattr(si, "evidence_for", _boom)
        with pytest.raises(HTTPException) as ei:
            screener_api.screener_regime_fit()
        assert ei.value.status_code == 500
        assert "器适配榜读取失败" in str(ei.value.detail)
        # 公开版脱敏：原始异常文本只进服务端日志，不回传客户端
        assert "模拟证据计算故障" not in str(ei.value.detail)

    def test_true_empty_keeps_real_context_not_failure_blank(self, tmp_path, monkeypatch):
        """真空态（无现役器）：items 空但 date/档位为真实计算值——与失败态的空串 date 可区分。"""
        import screener_api

        _make_db(tmp_path, monkeypatch)
        db_path = str(tmp_path / "reviews.db")

        def _factory():
            c = sqlite3.connect(db_path)
            c.row_factory = sqlite3.Row
            return c

        monkeypatch.setattr(screener_api, "get_conn", _factory)
        monkeypatch.setattr(screener_api, "_latest_trade_date_iso", lambda: "2026-09-14")
        _inject_bench(monkeypatch, {"2026-09-14": -0.5})
        out = screener_api.screener_regime_fit()
        assert out["items"] == [] and out["count"] == 0
        assert out["date"] == "2026-09-14"       # 真空态仍有真实日期（旧行为 date="" 只属失败态）
        assert out["regime_tag"] == "弱势"


# ---------------- v3（2026-10-02）：档位失效警示（通用失效降权，#23 大跌档动因） ----------------

def _picks_with_values(sid, date, values, start=0):
    return [_pick(sid, date, f"60{i:04d}", v) for i, v in enumerate(values, start)]


class TestRegimeFailurePure:
    """纯函数：档切片失效判定（n≥30 且 win<45% 或 med<0，T+1 口径、随结算自熄）。"""

    def test_failure_slice_triggers_with_text(self):
        ok, text = si.regime_failure({"n": 30, "win": 40.0, "med": -1.0})
        assert ok is True
        assert "⚠档位失效" in text and "n=30" in text
        assert "胜40%" in text and "中位-1.0" in text

    def test_n_below_floor_not_judged(self):
        # 样本门：n=29 同样烂也不冒充失效（与 SAMPLE_FLOOR 哲学一致）
        assert si.regime_failure({"n": 29, "win": 20.0, "med": -3.0}) == (False, "")

    def test_neutral_band_not_flagged(self):
        # win∈[45,50) 且 med>0：中性带——不警示（升级与否是 strength_of 的事）
        assert si.regime_failure({"n": 40, "win": 46.0, "med": 0.2}) == (False, "")

    def test_negative_median_triggers_even_with_good_win(self):
        ok, text = si.regime_failure({"n": 40, "win": 55.0, "med": -0.1})
        assert ok is True and "档位失效" in text

    def test_self_extinguish_on_recovered_stats(self):
        # 自熄：切片战绩好转后重算 → 警示自动消失（无手动开关、无粘滞状态）
        failing = {"n": 33, "win": 27.0, "med": -1.97}
        assert si.regime_failure(failing)[0] is True
        recovered = {"n": 60, "win": 55.0, "med": 0.3}  # 修复后新样本进入摊薄旧样本
        assert si.regime_failure(recovered) == (False, "")

    def test_none_or_empty_regime_not_judged(self):
        assert si.regime_failure(None) == (False, "")
        assert si.regime_failure({}) == (False, "")

    def test_partial_fields_not_judged(self):
        # 字段残缺（win/med 任一缺失）：无数据无结论——纯函数对外源字典
        # 不得因单字段触线而在警示文本格式化上崩溃
        assert si.regime_failure({"n": 40, "win": None, "med": -1.0}) == (False, "")
        assert si.regime_failure({"n": 40, "win": 30.0, "med": None}) == (False, "")


class TestEvidenceForRegimeFailure:
    """证据卡降级：档切片失效 → strength 覆盖 weak + chip 警示（#23 场景）。"""

    def test_failure_overrides_good_all_sample(self, tmp_path, monkeypatch):
        conn = _make_db(tmp_path, monkeypatch)
        conn.execute("INSERT INTO screeners (id, name) VALUES (23, 'V形确认·首板企稳')")
        conn.commit()
        # 大跌档 30 只：12 胜(+1.0) / 18 负(-2.0) → n=30 胜40% 中位-2.0（失效）；
        # 震荡档 10 只全胜 → 全样本 n=40 胜55% 中位+1.0（达标）
        _inject_bench(monkeypatch, {"2026-09-14": -2.0, "2026-09-15": 0.5})
        _insert_picks(conn, [
            *_picks_with_values(23, "2026-09-14", [1.0] * 12 + [-2.0] * 18),
            *_picks_with_values(23, "2026-09-15", [1.0] * 10, start=100),
        ])
        card = si.evidence_for(conn, 23, "2026-09-14")
        # 基线语义零改动：若无失效覆盖，B 级 + 全样本达标 = 正证据
        assert si.strength_of("B", card["all"], card["regime"]) == "positive"
        # 失效覆盖：档切片证伪 → 弱证据 + 警示 chip + 结构化旗标
        assert card["strength"] == "weak"
        assert card["strength_label"] == "弱证据"
        assert "⚠档位失效 n=30" in card["chip"]
        assert card["regime_failure"] is True

    def test_n29_bad_slice_not_flagged(self, tmp_path, monkeypatch):
        conn = _make_db(tmp_path, monkeypatch)
        conn.execute("INSERT INTO screeners (id, name) VALUES (23, 'V形确认·首板企稳')")
        conn.commit()
        _inject_bench(monkeypatch, {"2026-09-14": -2.0})
        _insert_picks(conn, _picks_with_values(23, "2026-09-14", [1.0] * 6 + [-2.0] * 23))
        card = si.evidence_for(conn, 23, "2026-09-14")
        assert card["regime"]["n"] == 29
        assert card["regime_failure"] is False
        assert "⚠档位失效" not in card["chip"]
        assert "n=29" in card["chip"]  # 数字照给（样本不足不冒充失效，也不隐瞒）

    def test_missing_regime_slice_not_judged(self, tmp_path, monkeypatch):
        conn = _make_db(tmp_path, monkeypatch)
        conn.execute("INSERT INTO screeners (id, name) VALUES (22, '埋伏·资金吸筹')")
        conn.commit()
        # 只有大跌档样本；信号日为震荡 → 档切片缺失，不判定、无警示
        _inject_bench(monkeypatch, {"2026-09-14": -2.0, "2026-09-15": 0.5})
        _insert_picks(conn, _picks_with_values(22, "2026-09-14", [1.0] * 12))
        card = si.evidence_for(conn, 22, "2026-09-15")
        assert card["regime"] is None
        assert card["regime_failure"] is False
        assert "⚠档位失效" not in card["chip"]


class TestRegimeFailurePropagation:
    """传导：总览项 / regime-fit 行自动降级（annotate 与端点零改动即可见）。"""

    def test_overview_item_degrades_on_failure_day(self, tmp_path, monkeypatch):
        conn = _make_db(tmp_path, monkeypatch)
        conn.execute("INSERT INTO screeners (id, name) VALUES (23, 'V形确认·首板企稳')")
        conn.commit()
        _inject_bench(monkeypatch, {"2026-09-14": -2.0})
        _insert_picks(conn, [
            *_picks_with_values(23, "2026-09-14", [1.0] * 12 + [-2.0] * 18),
            _pick(23, "2026-09-14", "600999", 1.0, settled=0),  # 当日候选（未结算不入战绩）
        ])
        items = [{
            "symbol": "600999", "name": "票", "sector": "", "latest_cum": None, "best_sort": 0,
            "strategies": [{"screener_id": 23, "screener_name": "V形确认·首板企稳", "note": "", "risk": ""}],
        }]
        out = si.annotate_overview_items(conn, "2026-09-14", items)
        assert out[0]["evidence_tier"] == "weak"
        assert out[0]["strategies"][0]["evidence"]["strength"] == "weak"
        assert "⚠档位失效 n=30" in out[0]["strategies"][0]["evidence"]["chip"]

    def test_regime_fit_row_flags_failure(self, tmp_path, monkeypatch):
        import screener_api

        conn = _make_db(tmp_path, monkeypatch)
        conn.executemany(
            "INSERT INTO screeners (id, name, sort_order, archived) VALUES (?,?,?,0)",
            [(19, "一进二·换手首板", 0), (23, "V形确认·首板企稳", 1)],
        )
        _inject_bench(monkeypatch, {"2026-09-14": -2.0})
        # #19 大跌档 12 只全胜（A级→强，排前）；#23 大跌档失效切片 → 弱 + 警示 chip
        _insert_picks(conn, [
            *_picks_with_values(19, "2026-09-14", [1.0] * 12),
            *_picks_with_values(23, "2026-09-14", [1.0] * 12 + [-2.0] * 18, start=100),
        ])
        conn.close()
        db_path = str(tmp_path / "reviews.db")

        def _factory():
            c = sqlite3.connect(db_path)
            c.row_factory = sqlite3.Row
            return c

        monkeypatch.setattr(screener_api, "get_conn", _factory)
        monkeypatch.setattr(screener_api, "_latest_trade_date_iso", lambda: "2026-09-14")
        out = screener_api.screener_regime_fit()
        assert out["regime_tag"] == "大跌"
        row19 = next(it for it in out["items"] if it["screener_id"] == 19)
        row23 = next(it for it in out["items"] if it["screener_id"] == 23)
        assert row19["strength"] == "strong" and "⚠档位失效" not in row19["chip"]
        assert row23["strength"] == "weak" and row23["strength_label"] == "弱证据"
        assert "⚠档位失效 n=30" in row23["chip"]
        # 失效器排在同证据层之外：强证据器在前
        assert out["items"].index(row19) < out["items"].index(row23)
