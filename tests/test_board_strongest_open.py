import os
import sys
import unittest

import pytest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))

import pandas as pd

from board_strongest_open_screener import (
    BUCKET_DEEP,
    BUCKET_SHALLOW_BLOCKED,
    BUCKET_SHALLOW_OK,
    BUCKET_UP,
    build_open_note,
    classify_day_bucket,
    scan_board_strongest_open,
)
from board_strongest_screener import scan_board_strongest
from screener_base import ScanDataUnavailable


class ClassifyDayBucketTest(unittest.TestCase):
    """四桶互斥完备：涨/深跌边界含端点，浅跌按 dip_quality_rule 细分。"""

    def test_up_day_includes_zero(self):
        self.assertEqual(classify_day_bucket(0.0, -0.3, 80, 60)["bucket"], BUCKET_UP)
        up = classify_day_bucket(1.06, 0.5, 90, 70)
        self.assertEqual(up["bucket"], BUCKET_UP)
        self.assertEqual(up["kind"], "涨")

    def test_deep_day_includes_boundary(self):
        self.assertEqual(classify_day_bucket(-0.9, 0.5, 60, 60)["bucket"], BUCKET_DEEP)
        deep = classify_day_bucket(-2.9, -0.3, 8, 36)
        self.assertEqual(deep["bucket"], BUCKET_DEEP)
        self.assertEqual(deep["kind"], "深跌")

    def test_shallow_fake_dip_bucket(self):
        # 8/25 实录特征：假摔放行 → 假摔桶（= #17 现行开门区）
        out = classify_day_bucket(-0.24, -1.21, 76, 65)
        self.assertEqual(out["bucket"], BUCKET_SHALLOW_OK)
        self.assertEqual(out["kind"], "假摔")

    def test_shallow_blocked_width_collapse(self):
        # 8/13 实录：浅跌但红盘 21% → 拦区桶（#17 宽度塌拦区）
        out = classify_day_bucket(-0.57, 0.58, 21, 59)
        self.assertEqual(out["bucket"], BUCKET_SHALLOW_BLOCKED)
        self.assertEqual(out["kind"], "宽度塌")

    def test_shallow_blocked_ebb(self):
        # 连跌且涨停 30<40 → 退潮拦区桶
        out = classify_day_bucket(-0.3, -0.5, 45, 30)
        self.assertEqual(out["bucket"], BUCKET_SHALLOW_BLOCKED)
        self.assertEqual(out["kind"], "退潮")


class BuildOpenNoteTest(unittest.TestCase):
    """note 前缀格式锁：桶标签必须最前（统计按前缀过滤），特征值随后。"""

    def test_note_prefix_bucket_then_features(self):
        note = build_open_note(BUCKET_UP, 61.0, 42, "PCB", 45.2, 5.1, 8.0, 1)
        self.assertTrue(note.startswith("无门·涨|"))
        self.assertIn("|红盘61%·涨停42家|", note)
        self.assertIn("PCB·5日+45%", note)
        self.assertIn("板块内第1名", note)
        self.assertIn("非买入指令", note)

    def test_note_open_reception_annotation(self):
        """承接标注（9/27 审查）：有档标「承接N家」，无档标「承接无档」；
        桶前缀语义不变——四桶统计按前缀过滤不受追加特征影响。"""
        with_reception = build_open_note(
            BUCKET_UP, 61.0, 42, "PCB", 45.2, 5.1, 8.0, 1, open_reception=19,
        )
        self.assertTrue(with_reception.startswith("无门·涨|"))
        self.assertIn("·承接19家·", with_reception)
        no_reception = build_open_note(
            BUCKET_DEEP, 20.0, 30, "PCB", -10.0, -3.0, 5.0, 2, open_reception=None,
        )
        self.assertTrue(no_reception.startswith("无门·深跌|"))
        self.assertIn("·承接无档·", no_reception)

    def test_note_intraday_rally_annotation(self):
        """冲高标注（9/27 缩量冲高回落验证）：日内上攻幅度=(high-open)/open。
        亏损日共同体征=冲高<0.3%（9/23 实测 +0.00%）；带正负号一位小数。"""
        note = build_open_note(
            BUCKET_UP, 61.0, 42, "PCB", 45.2, 5.1, 8.0, 1,
            open_reception=4, intraday_rally_pct=0.01,
        )
        self.assertIn("·承接4家·", note)
        self.assertIn("·冲高+0.0%·", note)
        # 赚钱的真冲高回落日画像（9/17：冲高+0.72%）
        note2 = build_open_note(
            BUCKET_UP, 61.0, 47, "PCB", 45.2, 5.1, 8.0, 1,
            open_reception=19, intraday_rally_pct=0.72,
        )
        self.assertIn("·冲高+0.7%·", note2)
        # 老档缺 OHLC：标「冲高无档」不参与分桶
        note3 = build_open_note(
            BUCKET_UP, 61.0, 42, "PCB", 45.2, 5.1, 8.0, 1,
            open_reception=None, intraday_rally_pct=None,
        )
        self.assertIn("·冲高无档·", note3)

    def test_open_reception_width_reads_first_bucket(self):
        """open_reception_width：取当日 up 方向首个桶的 total；无档返回 None。
        用内存库隔离（reviews.db 不入库，真实库断言在换机/清库后必挂）；
        get_conn 返回一次性连接工厂——生产路径 closing() 会关连接。"""
        import sqlite3
        from unittest import mock as _mock

        import limit_pool_snapshots as lps

        rows = [
            ("2026-09-17", "2026-09-17 09:35", "up", 19, "[]", "{}", "t"),
            ("2026-09-17", "2026-09-17 10:00", "up", 35, "[]", "{}", "t"),
            ("2026-09-17", "2026-09-17 09:35", "broken", 3, "[]", "{}", "t"),
        ]

        def make_conn():
            mem = sqlite3.connect(":memory:")
            mem.execute(
                "CREATE TABLE market_limit_snapshots ("
                "trade_date TEXT, bucket_ts TEXT, direction TEXT, total INTEGER,"
                "symbols TEXT, streaks TEXT, updated_at TEXT,"
                "PRIMARY KEY (trade_date, bucket_ts, direction))"
            )
            mem.executemany(
                "INSERT INTO market_limit_snapshots VALUES (?,?,?,?,?,?,?)", rows,
            )
            return mem

        with _mock.patch.object(lps, "get_conn", side_effect=make_conn):
            # 首桶 up=19（9/17 缩圈强承接画像），非末桶、非其他方向
            self.assertEqual(lps.open_reception_width("2026-09-17", "up"), 19)
            # 无档日期返回 None（标注「承接无档」不参与承接分桶）
            self.assertIsNone(lps.open_reception_width("2026-01-01", "up"))


class MissingDataRaisesTest(unittest.TestCase):
    """数据完整性是无门器唯一的门：缺指数当日值/昨值都抛错走链重试，
    不记账不落库（与 #17 F4 同款理由：空返回会被记账+先删后插清空当日票）。"""

    def _idx_side_effect(self, daily_df, hist_df):
        def fake(**kw):
            if kw.get("trade_date"):
                return daily_df
            return hist_df
        return fake

    def test_missing_today_index_raises(self):
        import tushare_client as tc

        with mock.patch.object(
            tc.pro, "index_daily",
            side_effect=self._idx_side_effect(pd.DataFrame(), pd.DataFrame()),
        ):
            with self.assertRaises(ScanDataUnavailable):
                scan_board_strongest_open("2026-09-08")

    @pytest.mark.external_data
    def test_prev_index_missing_raises(self):
        import tushare_client as tc

        today = pd.DataFrame({"pct_chg": [-0.4]})
        one_row_hist = pd.DataFrame({"trade_date": ["20260907"], "pct_chg": [0.5]})
        with mock.patch.object(
            tc.pro, "index_daily",
            side_effect=self._idx_side_effect(today, one_row_hist),
        ):
            with self.assertRaises(ScanDataUnavailable):
                scan_board_strongest_open("2026-09-08")


TD = "20260921"
WINDOW = ["20260915", "20260916", "20260917", "20260918", TD]
# 角色票（当日）：红盘额大者优先；600003 绿盘额再大也被红盘筛剔
SPECIAL = [
    # sym,     close, pct_today, amount(千元)
    ("600001", 11.0, 5.0, 8e6),    # 红·额8亿 → 板块内第1
    ("600002", 21.0, 3.0, 5e6),    # 红·额5亿 → 第2
    ("600003", 31.0, -2.0, 99e6),  # 绿 → 剔（抗跌不成立）
    ("600004", 41.0, 1.0, 3e6),    # 红·额3亿（第3不入）
    ("600005", 5.0, 10.05, 2e6),   # 涨停（只进涨停家数特征）
    ("600006", 6.0, 10.02, 2e6),   # 涨停
]
# 5 日窗口涨幅（pct_chg，复利口径由 compute_pct5 处理）
PCT_BY_DAY = {
    "600001": [1.0, 2.0, 1.0, 1.0, 5.0],
    "600002": [1.0, 1.0, 1.0, 1.0, 3.0],
    "600003": [2.0, 2.0, 2.0, 2.0, -2.0],
    "600004": [0.5, 0.5, 0.5, 0.5, 1.0],
}


def _big_today() -> pd.DataFrame:
    """全市场日线（过 require_market_frame 的 4000 行闸）：角色票+填充票。"""
    rows = [(f"{s}.SH", TD, c, p, a) for s, c, p, a in SPECIAL]
    rows += [(f"{600100 + i}.SH", TD, 10.0, 0.5, 1000.0) for i in range(4100)]
    return pd.DataFrame(rows, columns=["ts_code", "trade_date", "close", "pct_chg", "amount"])


def _small_day(day: str) -> pd.DataFrame:
    return pd.DataFrame({
        "ts_code": [f"{s}.SH" for s in PCT_BY_DAY],
        "pct_chg": [PCT_BY_DAY[s][WINDOW.index(day)] for s in PCT_BY_DAY],
    })


def _install_market_mocks():
    import tushare_client as tc
    import board_strongest_screener as bs17
    import board_strongest_open_screener as bs24

    boards = [{"board": "PCB", "limit_count": 4,
               "constituents": ["600001", "600002", "600003", "600004"]}]

    def fake_index_daily(**kw):
        if kw.get("trade_date") == TD:
            # open/high 列供冲高标注（9/27）；只回 pct_chg 的旧 mock 形态
            # 由 _idx_side_effect 系测试覆盖降级路径
            return pd.DataFrame({"open": [4000.0], "high": [4040.0], "pct_chg": [1.2]})  # 涨日：#17 收跌门拦，冲高+1.0%
        if "close" in (kw.get("fields") or ""):
            # regime_stats._load_bench（2026-10-10 P1 修复后的新调用形态）：
            # 带 close 供备源推算前收；测试按 tushare 已发布当日处理（close 齐）
            return pd.DataFrame({
                "trade_date": ["20260918", TD],
                "close": [3980.0, 4027.6],
                "pct_chg": [-0.3, 1.2],
            })
        return pd.DataFrame({"trade_date": ["20260918", TD], "pct_chg": [-0.3, 1.2]})

    def fake_daily(**kw):
        if "close" in (kw.get("fields") or ""):
            return _big_today()
        return _small_day(kw.get("trade_date"))

    stocks = pd.DataFrame({
        "ts_code": [f"{s}.SH" for s, *_ in SPECIAL],
        "name": ["甲", "乙", "丙", "丁", "戊", "己"],
    })

    return (
        mock.patch.object(tc.pro, "index_daily", side_effect=fake_index_daily),
        mock.patch.object(tc.pro, "daily", side_effect=fake_daily),
        mock.patch.object(tc, "_recent_trade_dates", return_value=list(WINDOW)),
        mock.patch.object(tc, "_get_stock_list", return_value=stocks),
        mock.patch.object(bs17, "_discover_boards", return_value=boards),
        mock.patch.object(bs24, "_discover_boards", return_value=boards),
    )


class UpDayOpenGateTest(unittest.TestCase):
    """无门行为（同一天 #17 vs #24）：9/30 拆收跌门后两器涨日都出票。

    #17 涨日票 note 带「涨日·红盘X%」前缀（台账分轨统计）；#24 桶标注照旧。
    """

    def test_up_day_both_pick_with_day_kind_prefix(self):
        patches = _install_market_mocks()
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            base = scan_board_strongest("2026-09-21")
            # 拆门后涨日不再零出票：三步过滤正常出票
            self.assertEqual([r["code"] for r in base["results"]], ["600001", "600002"])
            self.assertEqual(base["results"][0]["day_kind"], "涨日")
            self.assertGreaterEqual(base["results"][0]["red_pct"], 0)

            opened = scan_board_strongest_open("2026-09-21")
            self.assertEqual(opened["bucket"], BUCKET_UP)
            self.assertEqual(opened["bucket_detail"]["kind"], "涨")
            syms = [r["code"] for r in opened["results"]]
            self.assertEqual(syms, ["600001", "600002"])
            self.assertEqual([r["rank"] for r in opened["results"]], [1, 2])
            for r in opened["results"]:
                self.assertTrue(r["note"].startswith("无门·涨|"),
                                f"桶前缀缺失: {r['note']}")
            self.assertIn("涨停2家", opened["results"][0]["note"])

    def test_up_day_note_prefix_for_ledger_split(self):
        """sync 层 note 模板：涨日票必须带「涨日·红盘X%|」前缀（台账按前缀分轨）。"""
        class CloseableDummyConnection:
            def execute(self, *_args, **_kwargs):
                return self

            def fetchone(self):
                return None

            def close(self):
                pass

        from board_strongest_screener import sync_board_strongest_today
        patches = _install_market_mocks()
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], \
             mock.patch("board_strongest_screener.get_conn", return_value=CloseableDummyConnection()), \
             mock.patch("board_strongest_screener.replace_today_picks") as rp, \
             mock.patch("board_strongest_screener.evaluate_in_progress"), \
             mock.patch("board_strongest_screener.count_picks", return_value=0), \
             mock.patch("board_strongest_screener._ensure_screener", return_value=17):
            sync_board_strongest_today("20260921")
        note_fn = rp.call_args[0][3]
        code, name, close, td_iso, note, board, tag = note_fn(
            {"code": "600001", "name": "甲", "close": 11.0, "board": "PCB",
             "pct5": 9.4, "pct_today": 5.0, "amount_yi": 8.0, "rank": 1,
             "day_kind": "涨日", "red_pct": 83},
        )
        self.assertTrue(note.startswith("涨日·红盘83%|"), f"分轨前缀缺失: {note}")
        self.assertIn("板块内第1名", note)


if __name__ == "__main__":
    unittest.main()
