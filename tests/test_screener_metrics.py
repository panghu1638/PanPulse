# -*- coding: utf-8 -*-
"""样本资格单源锁（2026-10-17 Phase 1-C，brief 验收第 4 节）。

锁定三件事：
1. screener_metrics.in_scope / exclusion_reason 的资格语义（settled/一字/
   旧规·/影子·），兼容 dict 与 sqlite3.Row；
2. aggregate 纯函数边界（n=0 / n=1 / 全 null / 重复 symbol / group_by）；
3. 五个消费方（_compute_stats / _group_attribution / regime_stats /
   screener_t1_stats / compute_regime_labels）对同一 fixture 的在池计数
   必须一致——P2-10（commit f00de80）与 router 无旧规/影子过滤（197 票
   混入 active 器路由标签）都是资格逻辑手抄件漏配的实锤。

不碰网络与真实库（项目惯例）；消费方各自的 null 值丢弃/分桶差异属
「聚合口径」本轮原样保留，仅锁资格一致性。
"""
import json
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import screener_metrics as sm


def _mk_row(**over):
    base = {"settled": 1, "unbuyable": 0, "note": ""}
    base.update(over)
    return base


class InScopeTest(unittest.TestCase):
    def test_eligible_default(self):
        self.assertTrue(sm.in_scope(_mk_row()))

    def test_unsettled_excluded(self):
        self.assertFalse(sm.in_scope(_mk_row(settled=0)))
        # require_settled=False：曲线口径（_compute_stats）不要求已结算
        self.assertTrue(sm.in_scope(_mk_row(settled=0), require_settled=False))

    def test_unbuyable_variants(self):
        self.assertFalse(sm.in_scope(_mk_row(unbuyable=1)))
        self.assertTrue(sm.in_scope(_mk_row(unbuyable=None)))   # NULL 一字=可买
        self.assertTrue(sm.in_scope(_mk_row(unbuyable=0)))
        row = _mk_row()
        del row["unbuyable"]                                    # 缺列=可买
        self.assertTrue(sm.in_scope(row))

    def test_note_track_exclusion(self):
        self.assertFalse(sm.in_scope(_mk_row(note="旧规·旧参数批")))
        self.assertFalse(sm.in_scope(_mk_row(note="影子·姿态闸冻结")))
        self.assertTrue(sm.in_scope(_mk_row(note=None)))         # NULL note=干净
        row = _mk_row()
        del row["note"]
        self.assertTrue(sm.in_scope(row))                        # 缺列=干净

    def test_exclusion_reason_precedence(self):
        self.assertEqual(sm.exclusion_reason(_mk_row(note="旧规·x", unbuyable=1)), "legacy")
        self.assertEqual(sm.exclusion_reason(_mk_row(note="影子·x", unbuyable=1)), "shadow")
        self.assertEqual(sm.exclusion_reason(_mk_row(unbuyable=1)), "unbuyable")
        self.assertIsNone(sm.exclusion_reason(_mk_row()))

    def test_sqlite_row_compatible(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE t (settled INT, unbuyable INT, note TEXT)")
        conn.execute("INSERT INTO t VALUES (1, 1, NULL)")
        row = conn.execute("SELECT * FROM t").fetchone()
        self.assertFalse(sm.in_scope(row))
        conn.close()


class AggregateTest(unittest.TestCase):
    def _rows(self, vals, sector="银行"):
        return [{"symbol": f"60000{i}", "v": v, "sector": sector} for i, v in enumerate(vals)]

    def test_empty(self):
        self.assertEqual(sm.aggregate([], "v")["n"], 0)
        self.assertIsNone(sm.aggregate([], "v")["win"])

    def test_single(self):
        out = sm.aggregate(self._rows([2.0]), "v")
        self.assertEqual(out["n"], 1)
        self.assertEqual(out["win"], 100.0)
        self.assertEqual(out["median"], 2.0)

    def test_all_null_dropped(self):
        self.assertEqual(sm.aggregate(self._rows([None, None]), "v")["n"], 0)

    def test_duplicate_symbols_counted(self):
        # 资格与聚合都不按 symbol 去重——同一票两批信号是两行样本
        rows = [{"symbol": "600001", "v": 1.0}, {"symbol": "600001", "v": 3.0}]
        self.assertEqual(sm.aggregate(rows, "v")["n"], 2)
        self.assertEqual(sm.aggregate(rows, "v")["median"], 2.0)

    def test_unrounded_output(self):
        out = sm.aggregate(self._rows([1.0, 2.0, 2.0]), "v")
        self.assertAlmostEqual(out["mean"], 5 / 3)      # 1.666…不舍入，消费方自 round
        self.assertEqual(out["win"], 100.0)
        self.assertEqual(sm.aggregate(self._rows([1.0, -1.0]), "v")["win"], 50.0)

    def test_group_by(self):
        rows = self._rows([1.0, -2.0]) + self._rows([3.0], sector="白酒")
        out = sm.aggregate(rows, "v", group_by="sector")
        self.assertEqual(set(out), {"银行", "白酒"})
        self.assertEqual(out["银行"]["n"], 2)
        self.assertEqual(out["白酒"]["win"], 100.0)

    def test_group_by_drops_empty_key(self):
        rows = [{"v": 1.0, "sector": None}, {"v": 2.0, "sector": ""}, {"v": 3.0, "sector": "银行"}]
        self.assertEqual(set(sm.aggregate(rows, "v", group_by="sector")), {"银行"})


def _fixture_conn() -> sqlite3.Connection:
    """在池×3 + 旧规×1 + 影子×1 + 一字×1 + 未结算×1（全部带满值/档位/行业）。"""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE screener_picks (
        id INTEGER PRIMARY KEY, screener_id INT, pick_date TEXT, symbol TEXT,
        note TEXT DEFAULT '', settled INT DEFAULT 0, unbuyable INT DEFAULT 0,
        end_excess_pct REAL, next_day_excess_pct REAL, end_return_pct REAL,
        sector TEXT DEFAULT '银行', risk_level TEXT DEFAULT '', day_returns TEXT,
        day_excess TEXT, max_return_pct REAL, max_excess_pct REAL,
        next_day_return_pct REAL, evaluated_at TEXT, entry_close REAL,
        entry_trade_date TEXT)""")
    conn.execute("CREATE TABLE screeners (id INT, name TEXT, archived INT DEFAULT 0, sort_order INT DEFAULT 0)")
    conn.execute("INSERT INTO screeners VALUES (99, '测试器', 0, 1)")
    conn.execute("CREATE TABLE market_pulse_history (trade_date TEXT, posture_class TEXT)")
    conn.execute("INSERT INTO market_pulse_history VALUES ('2026-10-15', 'trial')")
    rows = [
        # (symbol, note, settled, unbuyable) —— 在池三票
        ("600001", "", 1, 0), ("600002", "", 1, 0), ("600003", None, 1, None),
        # 排除四票：旧规 / 影子 / 一字 / 未结算
        ("600004", "旧规·旧参数批", 1, 0), ("600005", "影子·姿态闸冻结", 1, 0),
        ("600006", "", 1, 1), ("600007", "", 0, 0),
    ]
    for i, (sym, note, settled, unb) in enumerate(rows):
        conn.execute(
            "INSERT INTO screener_picks (screener_id, pick_date, symbol, note, settled,"
            " unbuyable, end_excess_pct, next_day_excess_pct, end_return_pct, sector,"
            " day_returns, day_excess, max_return_pct, max_excess_pct, next_day_return_pct)"
            " VALUES (99,'2026-10-15',?,?,?, ?,1.5,0.8,1.2,'银行','[1.0,1.5]','[0.5,1.0]',2.0,1.8,0.9)",
            (sym, note, settled, unb))
    conn.commit()
    return conn


class FiveConsumersConsistencyTest(unittest.TestCase):
    """同一 fixture 下五消费方的在池（资格）计数必须一致 = 3。"""

    N_IN_SCOPE = 3

    def setUp(self):
        self.conn = _fixture_conn()

    def tearDown(self):
        self.conn.close()

    def test_in_scope_direct_count(self):
        rows = self.conn.execute("SELECT * FROM screener_picks WHERE screener_id=99").fetchall()
        self.assertEqual(sum(1 for r in rows if sm.in_scope(r)), self.N_IN_SCOPE)

    def test_regime_stats(self):
        import regime_stats
        orig_pct, orig_bench = regime_stats.regime_of_pct, regime_stats._load_bench
        regime_stats.regime_of_pct = lambda pct: "震荡"
        regime_stats._load_bench = lambda: {}
        try:
            out = regime_stats.screener_regime_stats(self.conn, 99)
        finally:
            regime_stats.regime_of_pct = orig_pct
            regime_stats._load_bench = orig_bench
        self.assertEqual(out["震荡"]["n"], self.N_IN_SCOPE)

    def test_t1_stats(self):
        import regime_stats
        import screener_intelligence as si
        orig_pct, orig_bench = regime_stats.regime_of_pct, regime_stats._load_bench
        regime_stats.regime_of_pct = lambda pct: "震荡"
        regime_stats._load_bench = lambda: {}
        try:
            out = si.screener_t1_stats(self.conn, 99)
        finally:
            regime_stats.regime_of_pct = orig_pct
            regime_stats._load_bench = orig_bench
        self.assertEqual(out["all"]["n"], self.N_IN_SCOPE)

    def test_regime_router_labels(self):
        import screener_regime_router as rr
        rr.get_conn = lambda: self.conn
        out = rr.compute_regime_labels()
        total = sum(b["n"] for info in out.values() for b in info["buckets"].values())
        self.assertEqual(total, self.N_IN_SCOPE)
        self.assertIn(99, out)

    def test_group_attribution(self):
        from screener_api import _group_attribution
        rows = self.conn.execute("SELECT * FROM screener_picks WHERE screener_id=99").fetchall()
        out = _group_attribution(rows, "sector")
        self.assertEqual(sum(g["count"] for g in out), self.N_IN_SCOPE)

    def test_compute_stats_counters(self):
        from screener_api import _compute_stats
        rows = self.conn.execute("SELECT * FROM screener_picks WHERE screener_id=99").fetchall()
        screener = {"id": 99, "name": "测试器", "hold_days": 2, "target_pct": 10.0, "benchmark": "000300.SH"}
        out = _compute_stats(screener, rows, "all")
        self.assertEqual(out["settled_picks"], self.N_IN_SCOPE)
        self.assertEqual(out["legacy_excluded"], 1)
        self.assertEqual(out["shadow_excluded"], 1)
        # total_picks = len(rows) - legacy - shadow（一字票不计战绩但不从总数扣，既有公式）
        self.assertEqual(out["total_picks"], 5)


if __name__ == "__main__":
    unittest.main()
