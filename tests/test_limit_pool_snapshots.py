"""limit_pool_snapshots 单测：桶切分、当日守卫、落库聚合与 baseline 语义。"""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from datetime import datetime
from os import path
from unittest import mock

import limit_pool_snapshots as lps


class LimitPoolSnapshotTests(unittest.TestCase):
    def setUp(self):
        # 模块用 closing(get_conn()) 每次调用开关一次连接：临时文件库
        # 才能在多次连接间共享状态，与生产 sqlite 文件行为一致。
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = path.join(self._tmp.name, "snap.db")
        self.conn = sqlite3.connect(self.db_path, timeout=10)
        lps._ensure_table(self.conn)
        patcher = mock.patch.object(lps, "get_conn", side_effect=lambda: sqlite3.connect(self.db_path, timeout=10))
        self.mocked_get_conn = patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(self.conn.close)

    def test_bucket_of_floors_to_five_minutes(self):
        self.assertEqual(lps.bucket_of(datetime(2026, 8, 17, 10, 3, 41)), "2026-08-17 10:00")
        self.assertEqual(lps.bucket_of(datetime(2026, 8, 17, 10, 5, 0)), "2026-08-17 10:05")
        self.assertEqual(lps.bucket_of(datetime(2026, 8, 17, 14, 59, 59)), "2026-08-17 14:55")

    def test_should_record_today_only(self):
        now = datetime(2026, 8, 17, 10, 0)
        self.assertTrue(lps.should_record("20260817", now))
        self.assertFalse(lps.should_record("20260814", now))

    def test_should_record_trading_windows_only(self):
        # 两段式交易时段：9:15–11:30 / 13:00–15:10；午休与盘后开页面不落假桶
        cases = [
            (datetime(2026, 8, 17, 9, 15), True),
            (datetime(2026, 8, 17, 11, 30), True),
            (datetime(2026, 8, 17, 11, 31), False),
            (datetime(2026, 8, 17, 12, 30), False),
            (datetime(2026, 8, 17, 12, 59), False),
            (datetime(2026, 8, 17, 13, 0), True),
            (datetime(2026, 8, 17, 15, 10), True),
            (datetime(2026, 8, 17, 15, 11), False),
            (datetime(2026, 8, 17, 20, 0), False),
        ]
        for moment, expected in cases:
            with self.subTest(moment=moment):
                self.assertEqual(lps.should_record("20260817", moment), expected)

    def test_record_and_view_aggregates_buckets(self):
        with mock.patch.object(lps, "bucket_of", return_value="2026-08-17 09:35"):
            lps.record_snapshot("2026-08-17", "up", [
                {"ts_code": "000936.SZ", "streak": 3},
                {"ts_code": "605179.SH", "streak": 1},
            ])
            lps.record_snapshot("2026-08-17", "broken", [{"ts_code": "300862.SZ", "streak": 2}])
        with mock.patch.object(lps, "bucket_of", return_value="2026-08-17 09:40"):
            lps.record_snapshot("2026-08-17", "up", [{"ts_code": "000936.SZ", "streak": 4}])
        view = lps.get_snapshot_view("2026-08-17", current_bucket="2026-08-17 09:45")
        self.assertEqual(view["latest_bucket"], "2026-08-17 09:40")
        self.assertEqual([b["bucket"] for b in view["buckets"]], ["2026-08-17 09:35", "2026-08-17 09:40"])
        first = view["buckets"][0]
        self.assertEqual((first["up"], first["broken"]), (2, 1))
        self.assertAlmostEqual(first["broken_rate"], 1 / 3, places=4)
        self.assertEqual(first["highest_board"], 3)
        self.assertEqual(view["buckets"][1]["highest_board"], 4)

    def test_bucket_pace_new_and_gone_counts(self):
        # 封板节奏：相邻桶 up 池身份集对比——新进=本桶新封板，退出=炸板/回落
        series = [
            ("09:35", ["A", "B"], None, None),          # 首桶无上一桶可比
            ("09:40", ["B", "C"], 1, 1),                # C 新进、A 退出
            ("09:45", ["B", "C", "D"], 1, 0),           # D 新进、无退出
        ]
        for bucket, codes, _, _ in series:
            with mock.patch.object(lps, "bucket_of", return_value=f"2026-08-17 {bucket}"):
                lps.record_snapshot("2026-08-17", "up", [{"ts_code": c, "streak": 1} for c in codes])
        view = lps.get_snapshot_view("2026-08-17", current_bucket="2026-08-17 09:50")
        pace = [(b["new_up"], b["gone_up"]) for b in view["buckets"]]
        self.assertEqual(pace, [(None, None), (1, 1), (1, 0)])

    def test_new_up_symbols_and_first_pool_seed(self):
        # 每桶新进代码列表（供前端按板块聚合时段分布）+ 首桶池种子（识别回封）
        series = [
            ("09:35", ["A", "B"]),           # 首桶整池视为当天首波
            ("09:40", ["B", "C"]),           # C 新进、A 退出
            ("09:45", ["A", "B", "C"]),      # A 回流（再进）
        ]
        for bucket, codes in series:
            with mock.patch.object(lps, "bucket_of", return_value=f"2026-08-17 {bucket}"):
                lps.record_snapshot("2026-08-17", "up", [{"ts_code": c, "streak": 1} for c in codes])
        view = lps.get_snapshot_view("2026-08-17", current_bucket="2026-08-17 09:50")
        self.assertEqual(view["first_up_pool"], ["A", "B"])
        symbols = [b["new_up_symbols"] for b in view["buckets"]]
        self.assertEqual(symbols, [[], ["C"], ["A"]])

    def test_new_broken_symbols_empty_pool_morning(self):
        # 炸板节奏镜像涨停口径。早盘炸板池常空——空集是有效状态：若把空集
        # 当「缺行」保留旧 prev=None，首个非空桶的新炸会整段丢失
        series = [
            ("09:35", []),           # 空池
            ("09:40", ["X"]),        # X 首次炸板
            ("09:45", []),           # X 回封，炸板池清空
            ("09:50", ["X"]),        # X 回封后再炸（再进，前端标「再炸」）
        ]
        for bucket, codes in series:
            with mock.patch.object(lps, "bucket_of", return_value=f"2026-08-17 {bucket}"):
                lps.record_snapshot("2026-08-17", "broken", [{"ts_code": c, "streak": 1} for c in codes])
        view = lps.get_snapshot_view("2026-08-17", current_bucket="2026-08-17 09:55")
        self.assertEqual(view["first_broken_pool"], [])
        symbols = [b["new_broken_symbols"] for b in view["buckets"]]
        self.assertEqual(symbols, [[], ["X"], [], ["X"]])
        self.assertEqual([b["new_broken"] for b in view["buckets"]], [None, 1, 0, 1])

    def test_first_broken_pool_seeded_from_first_bucket(self):
        with mock.patch.object(lps, "bucket_of", return_value="2026-08-17 09:35"):
            lps.record_snapshot("2026-08-17", "broken", [{"ts_code": "X", "streak": 1}])
        with mock.patch.object(lps, "bucket_of", return_value="2026-08-17 09:40"):
            lps.record_snapshot("2026-08-17", "broken", [{"ts_code": "Y", "streak": 1}])
        view = lps.get_snapshot_view("2026-08-17", current_bucket="2026-08-17 09:45")
        self.assertEqual(view["first_broken_pool"], ["X"])
        self.assertEqual(view["buckets"][1]["new_broken_symbols"], ["Y"])

    def test_partial_bucket_without_broken_row_keeps_prev(self):
        # 缺 broken 行的桶（并行落库竞态）：该桶 new_broken 置 None 不臆测，
        # prev 不被抹空——下一桶照常与最近已知炸板池 diff
        with mock.patch.object(lps, "bucket_of", return_value="2026-08-17 09:35"):
            lps.record_snapshot("2026-08-17", "broken", [{"ts_code": "X", "streak": 1}])
        with mock.patch.object(lps, "bucket_of", return_value="2026-08-17 09:40"):
            lps.record_snapshot("2026-08-17", "up", [{"ts_code": "A", "streak": 1}])
        with mock.patch.object(lps, "bucket_of", return_value="2026-08-17 09:45"):
            lps.record_snapshot("2026-08-17", "broken", [{"ts_code": "X", "streak": 1}])
        view = lps.get_snapshot_view("2026-08-17", current_bucket="2026-08-17 09:50")
        self.assertIsNone(view["buckets"][1]["new_broken"])
        self.assertEqual(view["buckets"][2]["new_broken_symbols"], [])

    def test_baseline_is_strictly_before_current_bucket(self):
        for bucket, streak in (("09:35", 2), ("09:40", 3), ("09:45", 4)):
            with mock.patch.object(lps, "bucket_of", return_value=f"2026-08-17 {bucket}"):
                lps.record_snapshot("2026-08-17", "up", [{"ts_code": "000936.SZ", "streak": streak}])
        view = lps.get_snapshot_view("2026-08-17", current_bucket="2026-08-17 09:45")
        # 09:45 桶的拉取已把当前桶写库，baseline 必须取严格早于它的 09:40
        self.assertEqual(view["baseline"]["bucket"], "2026-08-17 09:40")
        self.assertEqual(view["baseline"]["up"], ["000936.SZ"])
        self.assertEqual(view["baseline"]["streaks"], {"000936.SZ": 3})

    def test_baseline_without_current_bucket_takes_latest(self):
        with mock.patch.object(lps, "bucket_of", return_value="2026-08-17 14:55"):
            lps.record_snapshot("2026-08-17", "down", [{"ts_code": "605179.SH", "streak": 1}])
        view = lps.get_snapshot_view("2026-08-17", current_bucket=None)
        self.assertEqual(view["baseline"]["bucket"], "2026-08-17 14:55")
        self.assertEqual(view["baseline"]["down"], ["605179.SH"])

    def test_same_bucket_upsert_is_idempotent(self):
        for _ in range(2):
            with mock.patch.object(lps, "bucket_of", return_value="2026-08-17 10:05"):
                lps.record_snapshot("2026-08-17", "up", [{"ts_code": "000936.SZ", "streak": 3}])
        rows = self.conn.execute(
            "SELECT COUNT(*) FROM market_limit_snapshots WHERE bucket_ts='2026-08-17 10:05'"
        ).fetchone()[0]
        self.assertEqual(rows, 1)

    def test_empty_view_shape(self):
        view = lps.get_snapshot_view("2026-08-14")
        self.assertEqual(view["trade_date"], "2026-08-14")
        self.assertIsNone(view["latest_bucket"])
        self.assertEqual(view["buckets"], [])
        self.assertIsNone(view["baseline"])

    def test_record_rejects_unknown_direction(self):
        self.assertEqual(lps.record_snapshot("2026-08-17", "sideways", []), "")

    def test_partial_bucket_without_up_row_hides_broken_rate(self):
        # 三池并行落库非原子：某桶只有 broken/down 行（up 行未落/抓取失败）时，
        # broken/(0+broken)=100% 是读侧幻觉，炸板率必须置 None 不给前端画
        with mock.patch.object(lps, "bucket_of", return_value="2026-08-17 09:35"):
            lps.record_snapshot("2026-08-17", "up", [{"ts_code": "A", "streak": 1}])
        with mock.patch.object(lps, "bucket_of", return_value="2026-08-17 09:40"):
            lps.record_snapshot("2026-08-17", "broken", [{"ts_code": "B", "streak": 1}])
            lps.record_snapshot("2026-08-17", "down", [{"ts_code": "C", "streak": 1}])
        view = lps.get_snapshot_view("2026-08-17", current_bucket="2026-08-17 09:45")
        partial = view["buckets"][1]
        self.assertEqual((partial["up"], partial["broken"]), (0, 1))
        self.assertIsNone(partial["broken_rate"])

    def test_zero_up_with_broken_also_hidden(self):
        # up 行 total=0 且 broken>0：5 分钟内全部撤封不可能，同样不可信
        with mock.patch.object(lps, "bucket_of", return_value="2026-08-17 09:35"):
            lps.record_snapshot("2026-08-17", "up", [{"ts_code": "A", "streak": 1}])
        with mock.patch.object(lps, "bucket_of", return_value="2026-08-17 09:40"):
            lps.record_snapshot("2026-08-17", "up", [])
            lps.record_snapshot("2026-08-17", "broken", [{"ts_code": "B", "streak": 1}])
        view = lps.get_snapshot_view("2026-08-17", current_bucket="2026-08-17 09:45")
        self.assertIsNone(view["buckets"][1]["broken_rate"])

    def test_record_persists_seal_amounts(self):
        # 封单流水：sealed_amount_yi 缺失的票不进 seals（保持 JSON 紧凑）
        with mock.patch.object(lps, "bucket_of", return_value="2026-08-17 09:35"):
            lps.record_snapshot("2026-08-17", "up", [
                {"ts_code": "000936.SZ", "name": "华西能源", "streak": 3, "sealed_amount_yi": 2.5},
                {"ts_code": "605179.SH", "name": "新亚电子", "streak": 1},
            ])
        seals_json = self.conn.execute(
            "SELECT seals FROM market_limit_snapshots WHERE bucket_ts='2026-08-17 09:35'"
        ).fetchone()[0]
        self.assertEqual(json.loads(seals_json), {"000936.SZ": {"n": "华西能源", "a": 2.5}})

    def test_seal_decay_ranks_only_shrinking_sealed_stocks(self):
        # 衰减榜语义：仍在涨停池的票，封单较全天峰值的缩水排行。
        # 增长不报、峰值低于门槛不报、最新桶新进无衰减不报、已炸板不在池不报
        with mock.patch.object(lps, "bucket_of", return_value="2026-08-17 09:35"):
            lps.record_snapshot("2026-08-17", "up", [
                {"ts_code": "A.SZ", "name": "甲", "streak": 3, "sealed_amount_yi": 3.0},
                {"ts_code": "B.SZ", "name": "乙", "streak": 2, "sealed_amount_yi": 0.8},
                {"ts_code": "C.SZ", "name": "丙", "streak": 1, "sealed_amount_yi": 0.2},
            ])
        with mock.patch.object(lps, "bucket_of", return_value="2026-08-17 10:00"):
            lps.record_snapshot("2026-08-17", "up", [
                {"ts_code": "A.SZ", "name": "甲", "streak": 3, "sealed_amount_yi": 1.5},
                {"ts_code": "B.SZ", "name": "乙", "streak": 2, "sealed_amount_yi": 1.0},
                {"ts_code": "C.SZ", "name": "丙", "streak": 1, "sealed_amount_yi": 0.1},
                {"ts_code": "D.SZ", "name": "丁", "streak": 1, "sealed_amount_yi": 5.0},
            ])
        view = lps.get_seal_decay_view("2026-08-17")
        self.assertEqual(view["latest_bucket"], "2026-08-17 10:00")
        self.assertEqual([row["ts_code"] for row in view["items"]], ["A.SZ"])
        row = view["items"][0]
        self.assertEqual(row["name"], "甲")
        self.assertEqual(row["streak"], 3)
        self.assertEqual(row["peak_yi"], 3.0)
        self.assertEqual(row["peak_bucket"], "09:35")
        self.assertEqual(row["latest_yi"], 1.5)
        self.assertEqual(row["shrink_pct"], 50.0)

    def test_seal_decay_exits_pool_not_listed(self):
        # 最新桶已不在涨停池 = 已炸板/回落，事件归节奏图管，不进衰减榜
        with mock.patch.object(lps, "bucket_of", return_value="2026-08-17 09:35"):
            lps.record_snapshot("2026-08-17", "up", [
                {"ts_code": "A.SZ", "name": "甲", "streak": 2, "sealed_amount_yi": 3.0},
            ])
        with mock.patch.object(lps, "bucket_of", return_value="2026-08-17 10:00"):
            lps.record_snapshot("2026-08-17", "up", [
                {"ts_code": "B.SZ", "name": "乙", "streak": 1, "sealed_amount_yi": 1.0},
            ])
        view = lps.get_seal_decay_view("2026-08-17")
        self.assertEqual(view["items"], [])

    def test_seal_decay_excludes_st_from_board(self):
        # 上榜口径（8/23 拍板）：*ST/ST 不进衰减榜（查看体验），数据照存不丢
        with mock.patch.object(lps, "bucket_of", return_value="2026-08-17 09:35"):
            lps.record_snapshot("2026-08-17", "up", [
                {"ts_code": "A.SZ", "name": "*ST甲", "streak": 2, "sealed_amount_yi": 3.0},
                {"ts_code": "B.SZ", "name": "乙", "streak": 1, "sealed_amount_yi": 2.0},
            ])
        with mock.patch.object(lps, "bucket_of", return_value="2026-08-17 10:00"):
            lps.record_snapshot("2026-08-17", "up", [
                {"ts_code": "A.SZ", "name": "*ST甲", "streak": 2, "sealed_amount_yi": 1.0},
                {"ts_code": "B.SZ", "name": "乙", "streak": 1, "sealed_amount_yi": 1.0},
            ])
        view = lps.get_seal_decay_view("2026-08-17")
        # *ST甲缩水 66.7% 比 乙的 50% 更猛，但不上榜
        self.assertEqual([row["ts_code"] for row in view["items"]], ["B.SZ"])
        self.assertEqual(view["items"][0]["shrink_pct"], 50.0)
        # 封单池计数仍是 2：数据保留，只是榜上不显示
        self.assertEqual(view["sealed_count"], 2)

    def test_seal_decay_without_seal_rows_is_empty(self):
        # 旧桶（封单流水上线前）与无桶日：诚实空态，note 说明口径
        view = lps.get_seal_decay_view("2026-08-14")
        self.assertIsNone(view["latest_bucket"])
        self.assertEqual(view["items"], [])
        self.assertIn("封单", view["note"])

    def test_baseline_keeps_each_direction_latest(self):
        # 方向桶号不齐（up 最新在 09:40、broken 在 09:45）：baseline 各留各的
        # 最新集合；若按最大桶号对齐丢弃 up，会抹空 baseline.up 致下桶全量误报新进
        with mock.patch.object(lps, "bucket_of", return_value="2026-08-17 09:35"):
            lps.record_snapshot("2026-08-17", "up", [{"ts_code": "A", "streak": 1}])
            lps.record_snapshot("2026-08-17", "broken", [{"ts_code": "B", "streak": 1}])
        with mock.patch.object(lps, "bucket_of", return_value="2026-08-17 09:40"):
            lps.record_snapshot("2026-08-17", "up", [{"ts_code": "A", "streak": 2}])
        with mock.patch.object(lps, "bucket_of", return_value="2026-08-17 09:45"):
            lps.record_snapshot("2026-08-17", "broken", [{"ts_code": "B", "streak": 1}])
        view = lps.get_snapshot_view("2026-08-17", current_bucket="2026-08-17 09:50")
        self.assertEqual(view["baseline"]["bucket"], "2026-08-17 09:45")
        self.assertEqual(view["baseline"]["up"], ["A"])
        self.assertEqual(view["baseline"]["streaks"], {"A": 2})
        self.assertEqual(view["baseline"]["broken"], ["B"])


if __name__ == "__main__":
    unittest.main()


class MissingBrokenRowTest(unittest.TestCase):
    """盘中节奏审查 #6（2026-09-08）：缺炸板行的桶炸板率=未知(None)，不是 0%。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = path.join(self._tmp.name, "snap.db")
        conn = sqlite3.connect(self.db_path, timeout=10)
        lps._ensure_table(conn)
        conn.close()
        patcher = mock.patch.object(lps, "get_conn", side_effect=lambda: sqlite3.connect(self.db_path, timeout=10))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def test_missing_broken_row_yields_none_rate(self):
        with mock.patch.object(lps, "bucket_of", return_value="2026-09-08 10:00"):
            lps.record_snapshot("2026-09-08", "up", [{"ts_code": "600001.SH", "streak": 1}])
        view = lps.get_snapshot_view("2026-09-08")
        bucket = view["buckets"][0]
        self.assertIsNone(bucket["broken_rate"])
        # 对照：broken 行已采集且为零 → 真实 0%
        with mock.patch.object(lps, "bucket_of", return_value="2026-09-08 10:05"):
            lps.record_snapshot("2026-09-08", "up", [{"ts_code": "600001.SH", "streak": 1}])
            lps.record_snapshot("2026-09-08", "broken", [])
        view = lps.get_snapshot_view("2026-09-08")
        self.assertEqual(view["buckets"][1]["broken_rate"], 0.0)


class SameBucketSealPeakTest(unittest.TestCase):
    """盘中节奏审查 #7（2026-09-08）：同桶覆盖不丢已观测封单峰值。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = path.join(self._tmp.name, "snap.db")
        conn = sqlite3.connect(self.db_path, timeout=10)
        lps._ensure_table(conn)
        conn.close()
        patcher = mock.patch.object(lps, "get_conn", side_effect=lambda: sqlite3.connect(self.db_path, timeout=10))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def test_peak_survives_same_bucket_overwrite(self):
        big = {"ts_code": "600001.SH", "name": "甲", "streak": 1, "sealed_amount_yi": 10.0}
        small = {"ts_code": "600001.SH", "name": "甲", "streak": 1, "sealed_amount_yi": 2.0}
        later = {"ts_code": "600001.SH", "name": "甲", "streak": 1, "sealed_amount_yi": 1.0}
        with mock.patch.object(lps, "bucket_of", return_value="2026-09-08 10:00"):
            lps.record_snapshot("2026-09-08", "up", [big])
            lps.record_snapshot("2026-09-08", "up", [small])  # 同桶急撤
        with mock.patch.object(lps, "bucket_of", return_value="2026-09-08 10:05"):
            lps.record_snapshot("2026-09-08", "up", [later])
        decay = lps.get_seal_decay_view("2026-09-08")
        top = decay["items"][0]
        self.assertEqual(round(top["peak_yi"], 1), 10.0)  # 覆盖前已见 10 亿
        self.assertEqual(round(top["latest_yi"], 1), 1.0)
