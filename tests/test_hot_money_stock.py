"""个股龙虎榜档案查询（get_stock_dragon_tiger）单测：临时库造数锁口径。"""

import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import hot_money


def _insert_day(conn, trade_date, net_amount_yi, reason="日涨幅偏离值达7%的证券", name="测试股"):
    conn.execute(
        """INSERT INTO dragon_tiger_stocks
           (trade_date, ts_code, name, close, pct_chg, turnover_rate, amount_yi,
            l_buy_yi, l_sell_yi, net_amount_yi, net_rate, float_ratio_pct, reason)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (trade_date, "600869.SH", name, 10.0, 9.98, 15.0, 100.0,
         3.0, 1.0, net_amount_yi, 2.0, 1.5, reason),
    )


def _insert_seat(conn, trade_date, seat, buy_yi, sell_yi, net_yi, period="当日榜",
                 t1_pct=None, t3_pct=None, pct_chg=9.98):
    conn.execute(
        """INSERT INTO dragon_tiger_records
           (trade_date, ts_code, stock_name, industry, seat, period,
            buy_yi, sell_yi, net_yi, reason, pct_chg, t1_pct, t3_pct)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (trade_date, "600869.SH", "测试股", "电网设备", seat, period,
         buy_yi, sell_yi, net_yi, "日涨幅偏离值达7%的证券", pct_chg, t1_pct, t3_pct),
    )


class StockDragonTigerTests(unittest.TestCase):
    def setUp(self):
        # 模块用 closing(get_conn()) 每次调用开关一次连接：临时文件库
        # 才能在多次连接间共享状态，与生产 sqlite 文件行为一致。
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp.name) / "dragon.db")

        def _connect():
            conn = sqlite3.connect(self.db_path, timeout=10)
            conn.row_factory = sqlite3.Row
            return conn

        patcher = mock.patch.object(hot_money, "get_conn", side_effect=_connect)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)
        # 建表必须在 mock 生效后执行，落在临时库而非生产库
        hot_money._ensure_tables()
        self.conn = sqlite3.connect(self.db_path, timeout=10)
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)

    def _seed(self):
        with closing(self.conn) as conn:
            _insert_day(conn, "2026-09-04", 4.73)
            _insert_day(conn, "2026-08-30", 12.31)
            # 华鑫席位两个日期都出现；3日榜与当日榜同日并存
            _insert_seat(conn, "2026-09-04", "华鑫证券有限责任公司上海分公司",
                         1.2, 0.2, 1.0, t1_pct=3.5, t3_pct=6.0)
            _insert_seat(conn, "2026-09-04", "华鑫证券有限责任公司上海分公司",
                         0.8, 0.1, 0.7, period="3日榜", t1_pct=3.5)
            _insert_seat(conn, "2026-08-30", "华鑫证券有限责任公司上海分公司",
                         2.0, 1.5, 0.5, t1_pct=-1.2)
            _insert_seat(conn, "2026-08-30", "沪股通专用",
                         5.0, 4.5, 0.5, t1_pct=-1.2)
            # 排除项：含「宛平南路」的华鑫席位不归入量化观察档案
            _insert_seat(conn, "2026-08-30", "华鑫证券有限责任公司上海宛平南路证券营业部",
                         0.4, 0.1, 0.3, t1_pct=-1.2)
            conn.commit()

    def test_summary_days_and_seat_aggregation(self):
        self._seed()
        result = hot_money.get_stock_dragon_tiger("600869")

        self.assertEqual(result["ts_code"], "600869.SH")
        self.assertTrue(result["available"])
        self.assertEqual(result["name"], "测试股")
        summary = result["summary"]
        self.assertEqual(summary["list_count"], 2)
        self.assertEqual(summary["latest_date"], "2026-09-04")
        self.assertEqual(summary["net_total_yi"], round(4.73 + 12.31, 2))
        # 两个上榜日的 t1 均有回填：(3.5 + -1.2) / 2
        self.assertEqual(summary["t1_sample"], 2)
        self.assertEqual(summary["avg_t1_pct"], round((3.5 - 1.2) / 2, 2))

        days = result["list_days"]
        self.assertEqual([day["trade_date"] for day in days], ["2026-09-04", "2026-08-30"])
        self.assertEqual(days[0]["t1_pct"], 3.5)
        self.assertEqual(days[0]["t3_pct"], 6.0)

        seats = {seat["seat"]: seat for seat in result["seats"]}
        huaxin = seats["华鑫证券有限责任公司上海分公司"]
        self.assertEqual(huaxin["appearances"], 3)
        self.assertEqual(huaxin["first_date"], "2026-08-30")
        self.assertEqual(huaxin["last_date"], "2026-09-04")
        self.assertEqual(huaxin["total_net_yi"], round(1.0 + 0.7 + 0.5, 2))
        self.assertEqual(sorted(huaxin["periods"]), ["3日榜", "当日榜"])
        self.assertEqual(huaxin["profile"]["key"], "quant-huaxin")
        # 最近一次（2026-09-04）当日榜+3日榜净买合并 1.7 亿、当日 +9.98% → 强势加仓
        self.assertEqual(huaxin["latest_behavior"], "强势加仓")
        # 公共通道无档案归因；宛平南路席位被华鑫档案排除后落入炒股养家档案
        self.assertIsNone(seats["沪股通专用"]["profile"])
        self.assertEqual(
            seats["华鑫证券有限责任公司上海宛平南路证券营业部"]["profile"]["key"],
            "yangjia",
        )

    def test_never_listed_stock_returns_empty_state_with_notes(self):
        result = hot_money.get_stock_dragon_tiger("600000")
        self.assertEqual(result["ts_code"], "600000.SH")
        self.assertFalse(result["available"])
        self.assertEqual(result["list_days"], [])
        self.assertEqual(result["seats"], [])
        self.assertEqual(result["summary"]["list_count"], 0)
        self.assertIsNone(result["summary"]["avg_t1_pct"])
        self.assertEqual(len(result["notes"]), 2)

    def test_records_without_stock_rows_still_mark_available(self):
        # top_inst 有席位行而 top_list 汇总缺失时（披露源不同步），仍视为有档案
        with closing(self.conn) as conn:
            _insert_seat(conn, "2026-09-04", "沪股通专用", 1.0, 0.4, 0.6)
            conn.commit()
        result = hot_money.get_stock_dragon_tiger("600869")
        self.assertTrue(result["available"])
        self.assertEqual(result["summary"]["list_count"], 0)
        self.assertEqual(result["seats"][0]["seat"], "沪股通专用")


if __name__ == "__main__":
    unittest.main()
