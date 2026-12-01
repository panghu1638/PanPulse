"""盘后判词链调度兜底测试：选股器失败重试、单套超时、回填止损。"""
import asyncio
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))

import decision_engine


class BackfillGiveUpTest(unittest.TestCase):
    """回填止损：证据行永远写不齐的日期连续 N 次后放弃，不再每 5 分钟空转。"""

    def setUp(self):
        decision_engine._backfill_empty_attempts.clear()
        decision_engine._backfill_abandoned_dates.clear()
        self.compute = mock.patch.object(
            decision_engine, "compute_and_persist",
            side_effect=lambda *a, **k: None,
        ).start()
        self.recorded = mock.patch.object(
            decision_engine, "_recorded_dates", return_value=set(),
        ).start()
        import tushare_client as tc

        mock.patch.object(tc, "resolve_trade_date", return_value="20260821").start()
        mock.patch.object(
            tc, "_recent_trade_dates",
            return_value=["20260821", "20260820", "20260805"],
        ).start()

    def tearDown(self):
        mock.patch.stopall()
        decision_engine._backfill_empty_attempts.clear()
        decision_engine._backfill_abandoned_dates.clear()

    def test_gives_up_after_max_empty_attempts(self):
        stuck = "2026-08-05"
        limit = decision_engine._BACKFILL_MAX_EMPTY_ATTEMPTS
        for _ in range(limit):
            self.assertIsNone(decision_engine.backfill_one_missing_day())
        self.assertEqual(self.compute.call_count, limit)
        self.assertIn(stuck, decision_engine._backfill_abandoned_dates)
        # 放弃后转试下一缺失日（2026-08-20），不再被永远填不上的日期阻塞
        self.assertIsNone(decision_engine.backfill_one_missing_day())
        self.assertEqual(self.compute.call_count, limit + 1)
        self.assertEqual(self.compute.call_args[0][0], "2026-08-20")

    def test_success_resets_attempt_counter(self):
        stuck = "2026-08-05"
        done: set[str] = set()
        self.recorded.side_effect = lambda: set(done)

        def fill_on_third_attempt(date_iso, backfill=False):
            if self.compute.call_count >= 3:
                done.add(date_iso)  # 第 3 次尝试起证据行写齐

        self.compute.side_effect = fill_on_third_attempt
        self.assertIsNone(decision_engine.backfill_one_missing_day())
        self.assertIsNone(decision_engine.backfill_one_missing_day())
        self.assertEqual(decision_engine.backfill_one_missing_day(), stuck)
        self.assertNotIn(stuck, decision_engine._backfill_empty_attempts)
        self.assertNotIn(stuck, decision_engine._backfill_abandoned_dates)


class PostVerdictRetryTest(unittest.TestCase):
    """判词链选股器：失败/超时不记账、下轮重试，当日成功后只跑一次。"""

    def test_failed_then_retry_succeeds(self):
        calls = []

        def flaky(compact):
            calls.append(compact)
            if len(calls) == 1:
                raise RuntimeError("数据未就绪")
            return {"date": "2026-08-21", "added": 2}

        with mock.patch.object(
            decision_engine, "_post_verdict_tasks", return_value=[("flaky", flaky)],
        ):
            runs = asyncio.run(decision_engine._run_post_verdict_tasks("20260821", "2026-08-21", {}))
            self.assertEqual(runs, {})  # 失败不记账
            runs = asyncio.run(decision_engine._run_post_verdict_tasks("20260821", "2026-08-21", runs))
            self.assertEqual(runs, {"flaky": "2026-08-21"})  # 重试成功记账
            # 当日已成功：再触发不再调用
            asyncio.run(decision_engine._run_post_verdict_tasks("20260821", "2026-08-21", runs))
            self.assertEqual(len(calls), 2)

    def test_timeout_not_recorded_then_retried(self):
        state = {"n": 0}

        def slow_then_fast(compact):
            state["n"] += 1
            if state["n"] == 1:
                time.sleep(0.3)
            return {"date": "2026-08-21", "added": 0}

        with mock.patch.object(
            decision_engine, "_post_verdict_tasks", return_value=[("slow", slow_then_fast)],
        ), mock.patch.object(decision_engine, "SCHEDULER_TASK_TIMEOUT_SECONDS", 0.05):
            runs = asyncio.run(decision_engine._run_post_verdict_tasks("20260821", "2026-08-21", {}))
            self.assertEqual(runs, {})  # 超时不记账、不向外抛
            runs = asyncio.run(decision_engine._run_post_verdict_tasks("20260821", "2026-08-21", runs))
            self.assertEqual(runs, {"slow": "2026-08-21"})


class ResultDateCheckTest(unittest.TestCase):
    """结果日期核对（2026-09-10 钳日事故）：下游被钳回昨日时绝不记今日账。"""

    def test_wrong_result_date_not_recorded_then_retried(self):
        calls = []

        def clamped(compact):
            calls.append(compact)
            return {"date": "2026-08-20", "added": 5}  # 备源先行窗内被钳回昨日

        with mock.patch.object(
            decision_engine, "_post_verdict_tasks", return_value=[("clamped", clamped)],
        ):
            runs = asyncio.run(decision_engine._run_post_verdict_tasks("20260821", "2026-08-21", {}))
            self.assertEqual(runs, {})  # 日期不符不记账
            asyncio.run(decision_engine._run_post_verdict_tasks("20260821", "2026-08-21", runs))
            self.assertEqual(len(calls), 2)  # 未记账 → 下轮重试

    def test_non_dict_result_still_recorded(self):
        # redline 标注返回 int，无日期可核——按原样记账（核对只对 dict 生效）
        def annotator(compact):
            return 3

        with mock.patch.object(
            decision_engine, "_post_verdict_tasks", return_value=[("redline", annotator)],
        ):
            runs = asyncio.run(decision_engine._run_post_verdict_tasks("20260821", "2026-08-21", {}))
            self.assertEqual(runs, {"redline": "2026-08-21"})


class ReseedRunsTest(unittest.TestCase):
    """当天重启回填：库内快照是今天写的才回填，且只回填今天的记账。"""

    def test_same_day_snapshot_seeds_today_entries_only(self):
        import scan_state_store

        snap = {
            "today": "2026-09-10",
            "last_runs": {"offense": "2026-09-10", "left_consolidation": "2026-09-10",
                          "sector": "2026-09-09"},
        }
        with mock.patch.object(scan_state_store, "load_chain_state", return_value=snap):
            seeded = scan_state_store.reseed_runs_from_snapshot("decision_chain", "2026-09-10")
        self.assertEqual(seeded, {"offense": "2026-09-10", "left_consolidation": "2026-09-10"})

    def test_stale_snapshot_seeds_nothing(self):
        import scan_state_store

        snap = {"today": "2026-09-09", "last_runs": {"offense": "2026-09-09"}}
        with mock.patch.object(scan_state_store, "load_chain_state", return_value=snap):
            seeded = scan_state_store.reseed_runs_from_snapshot("decision_chain", "2026-09-10")
        self.assertEqual(seeded, {})

    def test_load_failure_returns_empty(self):
        import scan_state_store

        with mock.patch.object(scan_state_store, "load_chain_state", side_effect=RuntimeError("db")):
            seeded = scan_state_store.reseed_runs_from_snapshot("decision_chain", "2026-09-10")
        self.assertEqual(seeded, {})


class ChainOwnershipTest(unittest.TestCase):
    """O3 防回归闸：两链自动扫描 key 必须无交集（单一属主制）。

    不读判词的选股器（板块异动/超跌反转/趋势确立）只归 signal_screener
    错峰链；读判词的（主线前排/左侧企稳/板块内最强/连板梯队）归判词链。
    2026-09-01 拆掉判词链里的三份历史重复注册后立此闸——任何一边再加注册
    撞车，本测试当场红（重复注册=每晚同函数同数据原样重放两遍，重置当日
    批次评估还换 pick id）。
    """

    def test_no_scan_registered_in_both_chains(self):
        import signal_screener

        decision_keys = {key for key, _fn in decision_engine._post_verdict_tasks()}
        signal_keys = {key for key, *_rest in signal_screener._get_scan_schedule()}

        overlap = decision_keys & signal_keys
        self.assertEqual(overlap, set(), f"两链重复注册: {overlap}")
        # 判词链：读判词的四套选股器 + redline 标注兜底（不是选股器）
        self.assertLessEqual(
            {"offense", "left_consolidation", "board_strongest", "limit_ladder", "redline"},
            decision_keys,
        )
        # 错峰链：不读判词的三套
        self.assertLessEqual(
            {"sector", "oversold_rebound", "trend_confirm"},
            signal_keys,
        )


if __name__ == "__main__":
    unittest.main()
