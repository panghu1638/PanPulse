"""板块异动右侧信号：信号逻辑 + 快照存储 + 历史查询 单元测试。"""
import sqlite3
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import sector_screener as sector
from sector_screener import (  # noqa: E402
    _ensure_snapshots_table,
    _fetch_ths_sector_data,
    _is_stock_excluded,
    _recent_avg_limit_ups,
    _store_snapshots,
    evaluate_sector_signal,
    MIN_LIMIT_UPS,
    MAX_5D_AVG_LIMIT_UPS,
    MIN_UP_RATIO,
)


def _snapshot(limit_ups=3, up_count=70, down_count=30, inflow=1e8, **kw):
    s = {
        "sector_code": "URFI881129",
        "sector_name": "通信设备",
        "limit_ups": limit_ups,
        "down_limits": 0,
        "up_count": up_count,
        "down_count": down_count,
        "up_ratio": up_count / (up_count + down_count) if (up_count + down_count) > 0 else 0,
        "total_amount": 1e10,
        "pct_chg": 3.0,
        "main_net_inflow": inflow,
        "leading_stock": "300711",
    }
    s.update(kw)
    return s


class EvaluateSignalTests(unittest.TestCase):
    def test_all_conditions_met_triggers(self):
        """涨停>=3 + 前5日均<1 + 上涨比>=70% -> 触发。"""
        ok, reason = evaluate_sector_signal(_snapshot(), avg_5d_limit_ups=0.2)
        self.assertTrue(ok)
        self.assertIn("涨停3", reason)

    def test_insufficient_limit_ups_rejected(self):
        """涨停<3 -> 不触发。"""
        ok, reason = evaluate_sector_signal(_snapshot(limit_ups=2), avg_5d_limit_ups=0)
        self.assertFalse(ok)

    def test_persistent_active_sector_rejected(self):
        """前5日均涨停>=1（持续活跃）-> 不触发，排除非骤增。"""
        ok, reason = evaluate_sector_signal(_snapshot(), avg_5d_limit_ups=1.5)
        self.assertFalse(ok)
        self.assertIn("前5日", reason)

    def test_low_up_ratio_rejected(self):
        """上涨比<70%（非普涨）-> 不触发。"""
        ok, _ = evaluate_sector_signal(_snapshot(up_count=50, down_count=50), avg_5d_limit_ups=0)
        self.assertFalse(ok)

    def test_boundary_3_limit_ups_passes(self):
        """涨停恰好3只 -> 触发（边界值）。"""
        ok, _ = evaluate_sector_signal(_snapshot(limit_ups=3), avg_5d_limit_ups=0.5)
        self.assertTrue(ok)

    def test_boundary_5d_avg_just_below_1_passes(self):
        """前5日均涨停恰好0.99 -> 触发（边界值）。"""
        ok, _ = evaluate_sector_signal(_snapshot(), avg_5d_limit_ups=0.99)
        self.assertTrue(ok)

    def test_zero_up_count_no_limit_ups_safe(self):
        """上涨/下跌均为0 且涨停=0 时不除零、不触发。"""
        ok, _ = evaluate_sector_signal(
            _snapshot(up_count=0, down_count=0, limit_ups=0), avg_5d_limit_ups=0,
        )
        self.assertFalse(ok)

    def test_stale_up_count_skips_ratio_check(self):
        """盘后 thsdk 上涨家数重置为0（数据不全）时，涨停>=3 仍可触发。"""
        ok, reason = evaluate_sector_signal(
            _snapshot(up_count=0, down_count=0, limit_ups=3), avg_5d_limit_ups=0,
        )
        self.assertTrue(ok)
        self.assertIn("数据不全", reason)


class RecentAvgLimitUpsTest(unittest.TestCase):
    """2026-09-02 回归锁：前5日均必须是真5日窗（原 SQL 把 LIMIT 放在聚合
    外层失效，算成全历史日均，8/24-9/1 错拦 5 个板块-日）。"""

    def _conn_with_history(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        _ensure_snapshots_table(conn)
        # 10 天历史：更早 5 天各 3 家涨停（旧活跃），最近 5 天全 0（冷却）
        for i, d in enumerate(range(1, 11)):
            conn.execute(
                "INSERT INTO sector_snapshots (trade_date, sector_code, sector_name, limit_ups) "
                "VALUES (?, 'URFI881129', '通信设备', ?)",
                (f"2026-08-{d:02d}", 3 if i < 5 else 0),
            )
        conn.commit()
        return conn

    def test_true_five_day_window_not_all_history(self):
        conn = self._conn_with_history()
        avg = _recent_avg_limit_ups(conn, "URFI881129", "2026-08-11")
        self.assertEqual(avg, 0.0)  # 真5日均=0（全历史均=1.5，旧bug下会拦）

    def test_fewer_than_five_days_averages_available(self):
        conn = self._conn_with_history()
        # 8-03 前只有 2 天历史（各3家）→ 均=3
        avg = _recent_avg_limit_ups(conn, "URFI881129", "2026-08-03")
        self.assertEqual(avg, 3.0)

    def test_no_history_returns_zero(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        _ensure_snapshots_table(conn)
        self.assertEqual(_recent_avg_limit_ups(conn, "URFI881129", "2026-08-11"), 0.0)


class InflowTriStateTest(unittest.TestCase):
    """主力净流入三态（2026-09-02 晚修正：>0 确认 / <0 拒 / ==0 = thsdk
    未提供资金数据旁路——9/1 十八板块十一个原始值恰为 0，零值=字段缺失）。"""

    def test_positive_inflow_triggers(self):
        ok, reason = evaluate_sector_signal(_snapshot(inflow=5e7), avg_5d_limit_ups=0.2)
        self.assertTrue(ok)
        self.assertIn("主力", reason)

    def test_zero_inflow_bypasses_as_missing_data(self):
        # 0 = thsdk 未提供资金字段：旁路放行，reason 标「资金数据缺」
        ok, reason = evaluate_sector_signal(_snapshot(inflow=0), avg_5d_limit_ups=0.2)
        self.assertTrue(ok)
        self.assertIn("资金数据缺", reason)

    def test_negative_inflow_rejected(self):
        ok, reason = evaluate_sector_signal(_snapshot(inflow=-2e8), avg_5d_limit_ups=0.2)
        self.assertFalse(ok)
        self.assertIn("主力净流出", reason)

    def test_partial_data_bypasses_inflow_too(self):
        # 盘前/凌晨数据不全（up_count=0）：不因缺数据拒，流入旁路同普涨
        ok, reason = evaluate_sector_signal(
            _snapshot(up_count=0, down_count=0, limit_ups=3, inflow=0), avg_5d_limit_ups=0,
        )
        self.assertTrue(ok)
        self.assertIn("数据不全", reason)


class FetchThsSectorDataTests(unittest.TestCase):
    def test_fetch_reads_up_count_field(self):
        """thsdk 字段为“上涨家数”，解析后不应被误判为数据不全。"""
        class FakeResponse:
            def __init__(self, payload):
                self.payload = payload
                self.success = bool(payload.get("success"))
                self.data = payload.get("data")

            def to_dict(self):
                return self.payload

        class FakeTHS:
            def connect(self, max_retries=1):
                return FakeResponse({"success": True})

            def disconnect(self):
                pass

            def ths_industry(self):
                return FakeResponse({
                    "success": True,
                    "data": [{"代码": "881001", "名称": "测试行业"}],
                })

            def market_data_block(self, code, query_key):
                if query_key == "基础数据":
                    return FakeResponse({
                        "success": True,
                        "data": [{
                            "上涨家数": 70,
                            "下跌家数": 30,
                            "涨停家数": 3,
                            "跌停家数": 0,
                            "总金额": 1e10,
                            "领涨股": "300711",
                        }],
                    })
                return FakeResponse({
                    "success": True,
                    "data": [{"涨幅": 3.2, "主力净流入": 2e8}],
                })

        import ths_session

        original = sys.modules.get("thsdk")
        fake_module = type(sys)("thsdk")
        fake_module.THS = FakeTHS
        ths_session.ths_reset()
        sys.modules["thsdk"] = fake_module
        try:
            rows = _fetch_ths_sector_data()
        finally:
            ths_session.ths_reset()
            if original is None:
                sys.modules.pop("thsdk", None)
            else:
                sys.modules["thsdk"] = original

        self.assertEqual(rows[0]["up_count"], 70)
        self.assertEqual(rows[0]["down_count"], 30)
        self.assertAlmostEqual(rows[0]["up_ratio"], 0.7)


class StockExclusionTests(unittest.TestCase):
    """领涨股排除规则：科创板(688) / 北交所 / ST。"""

    def test_star_market_excluded(self):
        self.assertTrue(_is_stock_excluded("688981"))

    def test_bse_8xx_excluded(self):
        self.assertTrue(_is_stock_excluded("832000"))

    def test_bse_4xx_excluded(self):
        self.assertTrue(_is_stock_excluded("430047"))

    def test_bse_9xx_excluded(self):
        self.assertTrue(_is_stock_excluded("920002"))

    def test_st_excluded(self):
        self.assertTrue(_is_stock_excluded("600000", "ST海马"))

    def test_normal_stock_passes(self):
        self.assertFalse(_is_stock_excluded("300711", "广哈通信"))

    def test_prefix_checked_before_name(self):
        """688 即使名称不含 ST 也排除。"""
        self.assertTrue(_is_stock_excluded("688981", "中芯国际"))

    def test_empty_name_passes_for_normal_code(self):
        self.assertFalse(_is_stock_excluded("002594"))


class SnapshotStorageTests(unittest.TestCase):
    def _conn(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        _ensure_snapshots_table(conn)
        return conn

    def test_store_and_avg_query(self):
        """存储5天快照后，日均涨停查询正确。"""
        conn = self._conn()
        td_iso = "2026-08-05"
        # 前5天各涨停 0,1,0,0,2 -> 均0.6
        for i, lu in enumerate([0, 1, 0, 0, 2]):
            d = f"2026-07-{29+i:02d}"
            s = _snapshot(limit_ups=lu)
            s["sector_code"] = "SC"
            _store_snapshots(conn, d, [s])
        avg = _recent_avg_limit_ups(conn, "SC", td_iso, days=5)
        self.assertAlmostEqual(avg, 0.6, places=1)
        conn.close()

    def test_avg_returns_zero_when_no_history(self):
        """无历史快照时返回0（首日运行）。"""
        conn = self._conn()
        avg = _recent_avg_limit_ups(conn, "NEW", "2026-08-05")
        self.assertEqual(avg, 0.0)
        conn.close()

    def test_replace_same_date(self):
        """同日重复存储只保留最新。"""
        conn = self._conn()
        s1 = _snapshot(limit_ups=3)
        s1["sector_code"] = "SC"
        _store_snapshots(conn, "2026-08-05", [s1])
        s2 = _snapshot(limit_ups=8)
        s2["sector_code"] = "SC"
        _store_snapshots(conn, "2026-08-05", [s2])
        row = conn.execute(
            "SELECT limit_ups FROM sector_snapshots WHERE sector_code='SC' AND trade_date='2026-08-05'"
        ).fetchone()
        self.assertEqual(row["limit_ups"], 8)
        conn.close()

    def test_avg_excludes_today(self):
        """日均查询只取 trade_date < 目标日，不含当天。"""
        conn = self._conn()
        s = _snapshot(limit_ups=5)
        s["sector_code"] = "SC"
        _store_snapshots(conn, "2026-08-05", [s])
        avg = _recent_avg_limit_ups(conn, "SC", "2026-08-05", days=5)
        self.assertEqual(avg, 0.0)
        conn.close()


if __name__ == "__main__":
    unittest.main()


class UmbrellaSectorFilterTest(unittest.TestCase):
    """2026-09-03：伞/属性板块不触发 #2 信号（跨行业大杂烩涨停骤增不是一条线）。"""

    def test_umbrella_variants_recognized(self):
        from sector_screener import _is_umbrella_sector
        for name in ("乡村振兴", "央国企改革", "央企国企改革", "海南自贸区", "超跌股", "互联网金融"):
            self.assertTrue(_is_umbrella_sector(name), name)
        for name in ("影视院线", "AI应用", "液冷概念"):
            self.assertFalse(_is_umbrella_sector(name), name)


class SnapshotTradeDayTest(unittest.TestCase):
    """F5（2026-09-08 外部审查）：快照归属日按日历+时钟判定，与指数发布解耦。"""

    def _at(self, s):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        return datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo("Asia/Shanghai"))

    def test_post_close_today_preopen_previous_weekend_previous(self):
        from unittest import mock
        import tushare_client as tc

        cal = {"None": "20260908", "20260907": "20260907"}
        with mock.patch.object(
            tc, "resolve_calendar_trade_date",
            side_effect=lambda d=None: cal.get(d or "None"),
        ):
            self.assertEqual(sector._resolve_snapshot_trade_day(self._at("2026-09-08 15:05")), "20260908")
            self.assertEqual(sector._resolve_snapshot_trade_day(self._at("2026-09-08 08:30")), "20260907")
            with self.assertRaises(sector.ScanDataUnavailable):
                sector._resolve_snapshot_trade_day(self._at("2026-09-08 10:30"))
        with mock.patch.object(tc, "resolve_calendar_trade_date", return_value="20260911"):
            self.assertEqual(sector._resolve_snapshot_trade_day(self._at("2026-09-12 15:30")), "20260911")


class RetiredSyncReturnsSkipsTest(unittest.TestCase):
    """深审 P1（2026-11-03）：archived=1 的退役分支必须完整返回 skipped 结果。

    C3 自守分支曾因 count_picks(sid) 漏传 conn 而 TypeError——手动 API
    POST /scan/sector 自 2026-10-30 起从未成功过，本用例锁死回归。"""

    def test_retired_branch_returns_skips_without_raising(self):
        from unittest import mock

        # shared-cache 内存库：record_gate_block/count_picks 各自开连接且自关，
        # keeper 维持库存活供断言查询
        uri = "file:retired_sync_test?mode=memory&cache=shared"
        keeper = sqlite3.connect(uri, uri=True)
        keeper.row_factory = sqlite3.Row
        keeper.execute("CREATE TABLE screeners (id INTEGER PRIMARY KEY, name TEXT, archived INTEGER)")
        keeper.execute("INSERT INTO screeners VALUES (2, '板块·右侧异动', 1)")
        keeper.execute(
            "CREATE TABLE screener_picks (id INTEGER PRIMARY KEY, screener_id INTEGER, "
            "pick_date TEXT, symbol TEXT, name TEXT, sector TEXT)"
        )
        keeper.executemany(
            "INSERT INTO screener_picks (screener_id, pick_date, symbol) VALUES (2, ?, ?)",
            [("2026-10-28", "600001"), ("2026-10-29", "600002")],
        )
        keeper.commit()

        def new_conn():
            c = sqlite3.connect(uri, uri=True)
            c.row_factory = sqlite3.Row
            return c

        try:
            with mock.patch.object(sector, "_resolve_snapshot_trade_day", return_value="20261102"), \
                 mock.patch.object(sector, "_ensure_sector_screener", return_value=2), \
                 mock.patch.object(sector, "get_conn", side_effect=new_conn), \
                 mock.patch("screener_base.get_conn", side_effect=new_conn):
                result = sector.sync_sector_today("20261102")
            self.assertEqual(result["date"], "2026-11-02")
            self.assertEqual(result["added"], 0)
            self.assertEqual(result["total"], 2)  # count_picks 真跑（含 conn 链路）
            self.assertIn("已停用归档", result["skipped_reason"])
            # 门拦留痕真落一行（record_gate_block 自建表，列名 blocked_reason/pick_date）
            blocks = keeper.execute(
                "SELECT blocked_reason FROM scan_gate_blocks WHERE screener_id=2 AND pick_date='2026-11-02'"
            ).fetchall()
            self.assertEqual(len(blocks), 1)
            self.assertIn("已停用归档", blocks[0]["blocked_reason"])
        finally:
            keeper.close()
