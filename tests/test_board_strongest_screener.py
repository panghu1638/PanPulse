# -*- coding: utf-8 -*-
"""#17 头牌·板块最强 假摔门重画测试（2026-10-02，#24 四桶证据复盘驱动）。

四桶对齐口径（沪深300 信号日涨跌幅，regime_stats 单源，与证据层同切法）：
- 大跌 ≤-1%    解锁出票，note「深跌·」前缀分轨（进主口径结算，不被排除 SQL 误伤）
- 浅跌 (-1,0]  全拦——零出票 + scan_gate_blocks 留痕（kind=dip_shallow）
- 涨日 >0      无门（2026-09-30 拆门拍板不变，涨日 note 前缀回归锁）
- 基准缺失     fail-closed 零出票 + 留痕（kind=bench_missing），不借邻日
旧三阈值（-0.9%/25%红盘/40家）降级 note 遥测（照算照写，不再拦截）。

造数口径：bench 直灌 regime_stats._bench_cache（单源打桩，TTL 置新防真拉），
市场侧（日线/指数/股票表/板块发现）全 mock，门拦落库走内存 sqlite。
"""
import contextlib
import sqlite3
import sys
import unittest
from unittest import mock
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import board_strongest_screener as bs17  # noqa: E402
import regime_stats  # noqa: E402
import tushare_client as tc  # noqa: E402

TD_ISO = "2026-09-30"
TD = "20260930"
PREV_ISO = "2026-09-29"
PREV = "20260929"
WINDOW = ["20260924", "20260925", "20260928", PREV, TD]

# 角色票（当日）：红盘额大者优先；600003 绿盘额再大也被红盘筛剔；
# 600005/600006 涨停（只进涨停家数特征，非板块成分）
SPECIAL = [
    # sym,     close, pct_today, amount(千元)
    ("600001", 11.0, 5.0, 8e6),    # 红·额8亿 → 板块内第1
    ("600002", 21.0, 3.0, 5e6),    # 红·额5亿 → 第2
    ("600003", 31.0, -2.0, 99e6),  # 绿 → 剔（抗跌不成立）
    ("600004", 41.0, 1.0, 3e6),    # 红·额3亿（第3不入）
    ("600005", 5.0, 10.05, 2e6),   # 涨停（涨停家数特征）
    ("600006", 6.0, 10.02, 2e6),   # 涨停
]
PCT_BY_DAY = {
    "600001": [1.0, 2.0, 1.0, 1.0, 5.0],
    "600002": [1.0, 1.0, 1.0, 1.0, 3.0],
    "600003": [2.0, 2.0, 2.0, 2.0, -2.0],
    "600004": [0.5, 0.5, 0.5, 0.5, 1.0],
}
FILLERS = 4100  # 过 require_market_frame 4000 行闸的填充票


def _big_today(red_fillers: int) -> pd.DataFrame:
    """全市场日线：角色票 + FILLERS 张填充票（前 red_fillers 张红盘，其余绿盘）。"""
    rows = [(f"{s}.SH", TD, c, p, a) for s, c, p, a in SPECIAL]
    for i in range(FILLERS):
        pct = 0.5 if i < red_fillers else -0.5
        rows.append((f"{600100 + i}.SH", TD, 10.0, pct, 1000.0))
    return pd.DataFrame(rows, columns=["ts_code", "trade_date", "close", "pct_chg", "amount"])


def _small_day(day: str) -> pd.DataFrame:
    return pd.DataFrame({
        "ts_code": [f"{s}.SH" for s in PCT_BY_DAY],
        "pct_chg": [PCT_BY_DAY[s][WINDOW.index(day)] for s in PCT_BY_DAY],
    })


def _expected_red_pct(red_fillers: int) -> float:
    """角色票里红盘 5 只（600001/2/4/5/6）+ 红盘填充票。"""
    total = len(SPECIAL) + FILLERS
    red = 5 + red_fillers
    return red / total * 100.0


def _harness(bench: dict, *, index_pct, prev_pct, red_fillers: int):
    """装 #17 扫描市场侧桩，返回 contextlib.ExitStack。

    bench 直灌 regime_stats._bench_cache（新判据单源）；index_daily 桩仅供
    旧实现（自算 tushare 指数口径）走通红期对照，index_pct=None 时当日返回
    空 DataFrame（模拟指数未发布/基准缺当日档）。
    """
    boards = [{"board": "PCB", "limit_count": 4,
               "constituents": ["600001", "600002", "600003", "600004"]}]

    def fake_index_daily(**kw):
        if kw.get("trade_date") == TD:
            if index_pct is None:
                return pd.DataFrame()
            return pd.DataFrame({"pct_chg": [index_pct]})
        hist = {"trade_date": [], "pct_chg": []}
        if prev_pct is not None:
            hist["trade_date"].append(PREV)
            hist["pct_chg"].append(prev_pct)
        if index_pct is not None:
            hist["trade_date"].append(TD)
            hist["pct_chg"].append(index_pct)
        return pd.DataFrame(hist)

    def fake_daily(**kw):
        if "close" in (kw.get("fields") or ""):
            return _big_today(red_fillers)
        return _small_day(kw.get("trade_date"))

    stocks = pd.DataFrame({
        "ts_code": [f"{s}.SH" for s, *_ in SPECIAL],
        "name": ["甲", "乙", "丙", "丁", "戊", "己"],
    })

    stack = contextlib.ExitStack()
    stack.enter_context(mock.patch.object(tc.pro, "index_daily", side_effect=fake_index_daily))
    stack.enter_context(mock.patch.object(tc.pro, "daily", side_effect=fake_daily))
    stack.enter_context(mock.patch.object(tc, "_recent_trade_dates", return_value=list(WINDOW)))
    stack.enter_context(mock.patch.object(tc, "_get_stock_list", return_value=stocks))
    stack.enter_context(mock.patch.object(bs17, "_discover_boards", return_value=boards))
    # bench 单源直灌（TTL 置新 → _load_bench 不真拉 tushare，也不被前序用例缓存污染）
    stack.enter_context(mock.patch.object(regime_stats, "_bench_cache", dict(bench)))
    stack.enter_context(mock.patch.object(regime_stats, "_bench_cache_at", __import__("time").monotonic()))
    return stack


def _sync_mocks(stack: contextlib.ExitStack, note_spy: list):
    """sync 层依赖打桩：入库/评估/计数全 mock，get_conn 指内存库。note_fn 落 note_spy。"""
    def fake_get_conn():
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute(
            "CREATE TABLE IF NOT EXISTS screeners "
            "(id INTEGER PRIMARY KEY, name TEXT, archived INTEGER DEFAULT 0)")
        return conn

    rp = stack.enter_context(mock.patch.object(
        bs17, "replace_today_picks",
        side_effect=lambda sid, td, picks, note_fn, conn: note_spy.extend(
            note_fn(p) for p in picks) or None))
    stack.enter_context(mock.patch.object(bs17, "evaluate_in_progress"))
    stack.enter_context(mock.patch.object(bs17, "count_picks", return_value=0))
    stack.enter_context(mock.patch.object(bs17, "_ensure_screener", return_value=17))
    stack.enter_context(mock.patch.object(bs17, "get_conn", fake_get_conn))
    return rp


# ---------- ① 纯规则：四态门 ----------

class DipGateByRegimeTest(unittest.TestCase):
    """dip_gate_by_regime 四态（allow_deep/block_shallow/allow_up/fail_closed）。

    端点含入与 regime_stats.regime_of_pct 同切法：大跌≤-1%、弱势(-1,0]、
    涨日>0（0.0 归浅跌拦区——四档口径，非 9/30 版「≥0 算涨日」）。
    """

    def test_four_states_and_boundaries(self):
        from board_strongest_screener import dip_gate_by_regime

        self.assertEqual(dip_gate_by_regime(-1.5)["state"], "allow_deep")
        self.assertEqual(dip_gate_by_regime(-1.0)["state"], "allow_deep")    # ≤-1% 含端点
        self.assertEqual(dip_gate_by_regime(-0.999)["state"], "block_shallow")
        self.assertEqual(dip_gate_by_regime(-0.5)["state"], "block_shallow")
        self.assertEqual(dip_gate_by_regime(-0.01)["state"], "block_shallow")
        self.assertEqual(dip_gate_by_regime(0.0)["state"], "block_shallow")  # (−1,0] 含 0
        self.assertEqual(dip_gate_by_regime(0.001)["state"], "allow_up")
        self.assertEqual(dip_gate_by_regime(0.5)["state"], "allow_up")
        self.assertEqual(dip_gate_by_regime(3.0)["state"], "allow_up")
        self.assertEqual(dip_gate_by_regime(None)["state"], "fail_closed")
        self.assertEqual(dip_gate_by_regime(float("nan"))["state"], "fail_closed")

    def test_block_kinds_for_gate_blocks(self):
        from board_strongest_screener import dip_gate_by_regime

        self.assertEqual(dip_gate_by_regime(-0.5)["kind"], "dip_shallow")
        self.assertIn("dip_shallow", dip_gate_by_regime(-0.5)["reason"])
        self.assertEqual(dip_gate_by_regime(None)["kind"], "bench_missing")
        self.assertIn("bench_missing", dip_gate_by_regime(None)["reason"])

    def test_preregistered_exit_clauses_pinned_in_docstring(self):
        """预注册退出条款必须写死在门函数 docstring（PRD R3），不许口头放宽。"""
        from board_strongest_screener import dip_gate_by_regime

        doc = dip_gate_by_regime.__doc__ or ""
        self.assertIn("n≥30", doc)
        self.assertIn("回滚", doc)   # ①深跌分轨失效 → 回滚大跌档解锁
        self.assertIn("复议", doc)   # ②#24 弱势桶转正 → 复议浅跌全拦

    def test_old_three_thresholds_retired_to_telemetry(self):
        """旧三阈值降级遥测：dip_telemetry_note 只产标注字符串，红盘/连跌/涨停照算。"""
        from board_strongest_screener import dip_telemetry_note

        # 深跌+宽度塌+池缩：旧门会拦的三特征齐活 → 遥测照写不拦截
        out = dip_telemetry_note(-1.5, -0.32, 8, 36)
        self.assertIn("涨停36家", out)
        self.assertIn("旧门判段:中继", out)   # 旧 dip_quality_rule 判段原样落遥测
        self.assertIn("昨-0.32%", out)       # 连跌判读输入照写
        # 昨档缺失：标「无昨档」，不抛错不拦截
        self.assertIn("无昨档", dip_telemetry_note(-1.5, None, 8, 36))


# ---------- ② 大跌档解锁（出票 + 「深跌·」前缀 + 遥测入 note） ----------

class DeepDayUnlockTest(unittest.TestCase):
    def test_deep_day_picks_with_deep_prefix_note(self):
        """大跌日（bench=-1.5）解锁出票：note 前缀「深跌·」，旧三阈值遥测在 note。"""
        with _harness({PREV_ISO: 0.58, TD_ISO: -1.5},
                      index_pct=-1.5, prev_pct=0.58, red_fillers=1220):
            scan = bs17.scan_board_strongest(TD_ISO)
            self.assertEqual(scan.get("gate_state"), "allow_deep")
            self.assertEqual([r["code"] for r in scan["results"]], ["600001", "600002"])
            self.assertEqual(scan["results"][0]["day_kind"], "深跌")

            note_spy: list = []
            stack = contextlib.ExitStack()
            with stack:
                _sync_mocks(stack, note_spy)
                result = bs17.sync_board_strongest_today(TD)
            self.assertEqual(result["added"], 2)
            self.assertNotIn("skipped_reason", result)  # 出票日不写门拦留痕
            self.assertTrue(note_spy, "深跌日应出票")
            code, name, close, td_iso, note, board, tag = note_spy[0]
            self.assertTrue(note.startswith("深跌·红盘"),
                            f"「深跌·」前缀缺失: {note}")
            self.assertIn("涨停2家", note)        # 涨停家数遥测
            self.assertIn("旧门判段:中继", note)  # 旧三阈值判段遥测（-1.5≤-0.9 旧门判中继）
            self.assertIn("板块内第1名", note)

    def test_deep_day_low_breadth_still_picks(self):
        """大跌日红盘仅~9%（旧门宽度塌必拦）仍出票——旧三阈值不再拦截。"""
        red_fillers = 350
        red_pct = _expected_red_pct(red_fillers)
        self.assertLess(red_pct, 25)  # 前置：旧门宽度条件确实触发
        from board_strongest_screener import dip_quality_rule
        self.assertFalse(dip_quality_rule(-1.5, 0.58, red_pct, 2)["ok"])  # 旧门对照：会拦
        with _harness({PREV_ISO: 0.58, TD_ISO: -1.5},
                      index_pct=-1.5, prev_pct=0.58, red_fillers=red_fillers):
            scan = bs17.scan_board_strongest(TD_ISO)
            self.assertEqual(scan.get("gate_state"), "allow_deep")
            self.assertEqual([r["code"] for r in scan["results"]], ["600001", "600002"])


# ---------- ③ 浅跌档全拦 ----------

class ShallowDayBlockedTest(unittest.TestCase):
    def test_shallow_day_zero_picks_with_dip_shallow_gate_block(self):
        """浅跌日（bench=-0.5，红盘~9% 旧门宽度塌也会拦）零出票 + dip_shallow 留痕。"""
        with _harness({PREV_ISO: -0.3, TD_ISO: -0.5},
                      index_pct=-0.5, prev_pct=-0.3, red_fillers=350):
            scan = bs17.scan_board_strongest(TD_ISO)
            self.assertEqual(scan["results"], [])
            self.assertEqual(scan.get("gate_state"), "block_shallow")
            self.assertEqual(scan.get("gate_kind"), "dip_shallow")
            self.assertIn("dip_shallow", scan["reason"])

    def test_shallow_day_old_gate_would_allow_still_blocked(self):
        """浅跌且红盘~30%（8/25 式假摔画像，旧门会放）仍零出票——语义反转的核心用例。"""
        red_fillers = 1220
        red_pct = _expected_red_pct(red_fillers)
        self.assertGreaterEqual(red_pct, 25)  # 前置：旧门宽度条件不触发
        from board_strongest_screener import dip_quality_rule
        # 旧门对照：浅跌-0.5 昨涨+1.24 红盘30% 池2 → 判「假摔」放行
        self.assertTrue(dip_quality_rule(-0.5, 1.24, red_pct, 2)["ok"])
        with _harness({PREV_ISO: 1.24, TD_ISO: -0.5},
                      index_pct=-0.5, prev_pct=1.24, red_fillers=red_fillers):
            scan = bs17.scan_board_strongest(TD_ISO)
            self.assertEqual(scan["results"], [], "浅跌档全拦：旧门放行的日子也零出票")
            self.assertEqual(scan.get("gate_kind"), "dip_shallow")

    def test_zero_pct_day_counts_as_shallow(self):
        """pct=0.0 归浅跌拦区（四档口径），非 9/30 版「≥0 算涨日」。"""
        with _harness({PREV_ISO: 0.58, TD_ISO: 0.0},
                      index_pct=0.0, prev_pct=0.58, red_fillers=1220):
            scan = bs17.scan_board_strongest(TD_ISO)
            self.assertEqual(scan["results"], [])
            self.assertEqual(scan.get("gate_state"), "block_shallow")


# ---------- ④ 涨日无门（回归锁） ----------

class UpDayRegressionTest(unittest.TestCase):
    def test_up_day_picks_note_prefix_unchanged(self):
        """涨日（bench=+0.5）无门出票，note「涨日·红盘X%|」格式不变、无深跌遥测段。"""
        with _harness({PREV_ISO: 0.58, TD_ISO: 0.5},
                      index_pct=0.5, prev_pct=0.58, red_fillers=1220):
            scan = bs17.scan_board_strongest(TD_ISO)
            self.assertEqual(scan.get("gate_state"), "allow_up")
            self.assertEqual([r["code"] for r in scan["results"]], ["600001", "600002"])
            self.assertEqual(scan["results"][0]["day_kind"], "涨日")

            note_spy: list = []
            stack = contextlib.ExitStack()
            with stack:
                _sync_mocks(stack, note_spy)
                result = bs17.sync_board_strongest_today(TD)
            self.assertNotIn("skipped_reason", result)
            note = note_spy[0][4]
            self.assertTrue(note.startswith(f"涨日·红盘{note.split('红盘')[1].split('%')[0]}%"),
                            f"涨日前缀格式走样: {note}")
            self.assertNotIn("旧门判段", note)   # 遥测只落深跌日
            self.assertNotIn("深跌", note)


# ---------- ⑤ 基准缺失 fail-closed ----------

class BenchMissingFailClosedTest(unittest.TestCase):
    def test_bench_missing_fail_closed_no_neighbor_borrow(self):
        """bench 有 9/29 无 9/30 → 9/30 fail-closed 零出票+bench_missing 留痕，
        不借邻日（gate=None 而非 9/29 的 +0.5），不抛错（旧语义是 raise 走重试）。"""
        with _harness({PREV_ISO: 0.5}, index_pct=None, prev_pct=0.5, red_fillers=1220):
            try:
                scan = bs17.scan_board_strongest(TD_ISO)
            except Exception as exc:  # 旧语义：ScanDataUnavailable 抛错重试
                self.fail(f"基准缺失应 fail-closed 返回零票结果，旧语义抛了 {type(exc).__name__}: {exc}")
            self.assertEqual(scan["results"], [])
            self.assertEqual(scan.get("gate_state"), "fail_closed")
            self.assertEqual(scan.get("gate_kind"), "bench_missing")
            self.assertIn("bench_missing", scan["reason"])
            self.assertIsNone(scan.get("gate"))  # 不借邻日：不是 9/29 的 +0.5


# ---------- ⑥ 门拦留痕落库（scan_gate_blocks） ----------

class GateBlockRecordingTest(unittest.TestCase):
    """sync 结果 skipped_reason → decision_engine 记账包装 → scan_gate_blocks 行。"""

    def _record_to_memdb(self, sync_result):
        import decision_engine
        from screener_base import record_gate_block

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        with mock.patch.object(
            decision_engine, "_GATE_BLOCK_RECORDER",
            lambda sid, td, reason: record_gate_block(sid, td, reason, conn),
        ):
            decision_engine._record_gate_block_from_result(sync_result, TD_ISO)
        return conn.execute(
            "SELECT blocked_reason FROM scan_gate_blocks WHERE screener_id=17 AND pick_date=?",
            (TD_ISO,),
        ).fetchone()

    def test_shallow_block_reason_reaches_scan_gate_blocks(self):
        with _harness({PREV_ISO: 1.24, TD_ISO: -0.5},
                      index_pct=-0.5, prev_pct=1.24, red_fillers=1220):
            note_spy: list = []
            stack = contextlib.ExitStack()
            with stack:
                _sync_mocks(stack, note_spy)
                result = bs17.sync_board_strongest_today(TD)
        self.assertIn("skipped_reason", result)
        self.assertIn("dip_shallow", result["skipped_reason"])
        row = self._record_to_memdb(result)
        self.assertIsNotNone(row, "浅跌拦截必须落 scan_gate_blocks")
        self.assertIn("dip_shallow", row["blocked_reason"])

    def test_bench_missing_reason_reaches_scan_gate_blocks(self):
        with _harness({PREV_ISO: 0.5}, index_pct=None, prev_pct=0.5, red_fillers=1220):
            note_spy: list = []
            stack = contextlib.ExitStack()
            with stack:
                _sync_mocks(stack, note_spy)
                result = bs17.sync_board_strongest_today(TD)
        self.assertIn("skipped_reason", result)
        self.assertIn("bench_missing", result["skipped_reason"])
        row = self._record_to_memdb(result)
        self.assertIsNotNone(row, "基准缺失拦截必须落 scan_gate_blocks")
        self.assertIn("bench_missing", row["blocked_reason"])


# ---------- ⑦ 「深跌·」前缀进现行代口径 ----------

class DeepPrefixSettlementTest(unittest.TestCase):
    """排除 SQL 只剔「旧规·」「影子·」——「深跌·」是新前缀体系，必须进主口径。"""

    def _memdb(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute(
            """CREATE TABLE screener_picks (
                id INTEGER PRIMARY KEY, screener_id INTEGER, pick_date TEXT,
                symbol TEXT, name TEXT DEFAULT '', entry_close REAL,
                entry_trade_date TEXT DEFAULT '', note TEXT DEFAULT '',
                sector TEXT DEFAULT '', risk_level TEXT DEFAULT '',
                day_returns TEXT DEFAULT '', day_excess TEXT DEFAULT '',
                max_return_pct REAL, end_return_pct REAL, next_day_return_pct REAL,
                max_excess_pct REAL, end_excess_pct REAL, next_day_excess_pct REAL,
                settled INTEGER DEFAULT 0, unbuyable INTEGER DEFAULT 0,
                evaluated_at TEXT DEFAULT '', created_at TEXT DEFAULT '')
            """
        )
        return conn

    def test_deep_prefix_not_excluded_from_current_generation_stats(self):
        conn = self._memdb()
        rows = [
            # (pick_date, end_excess, note)
            (TD_ISO, 2.0, "深跌·红盘23%·涨停36家·旧门判段:中继·昨+0.58%|PCB·5日+45%·今日+3.0%"),
            (TD_ISO, -5.0, "旧规·x"),    # 旧规前缀 → 剔
            (TD_ISO, -4.0, "影子·defend·x"),  # 影子前缀 → 剔
            ("2026-09-21", 1.0, "涨日·红盘80%|PCB·5日+9%·今日+5.0%"),
        ]
        conn.executemany(
            """INSERT INTO screener_picks
               (screener_id, pick_date, symbol, note, settled, unbuyable, end_excess_pct)
               VALUES (17, ?, ?, ?, 1, 0, ?)""",
            [(d, f"60{i:05d}", n, e) for i, (d, e, n) in enumerate(rows)],
        )
        conn.commit()
        with mock.patch.object(regime_stats, "_bench_cache",
                               {"2026-09-30": -1.5, "2026-09-21": 0.5}), \
             mock.patch.object(regime_stats, "_bench_cache_at", __import__("time").monotonic()):
            stats = regime_stats.screener_regime_stats(conn, 17)
        # 「深跌·」票进主口径（大跌档 n=1），旧规/影子被剔，涨日照常
        self.assertEqual(stats.get("大跌", {}).get("n"), 1)
        self.assertEqual(stats.get("大跌", {}).get("win"), 100.0)
        self.assertEqual(stats.get("震荡", {}).get("n"), 1)
        self.assertNotIn("弱势", stats)


if __name__ == "__main__":
    unittest.main()
