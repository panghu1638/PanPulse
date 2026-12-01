"""盘中紧急通知测试（intraday_alerts.py，清单定稿 2026-10-20）。

覆盖纯检测阈值、持久化状态机、跨重启去重、升级不二推、有限重试、
tier 连续断供、涨停池 up 门与盘后只记日志。
"""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from threading import Barrier
from unittest import mock

import db
import intraday_alerts as ia


class AlertDbTestCase(unittest.TestCase):
    """每个用例用独立 SQLite，避免碰生产 reviews.db。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = os.path.join(self.tmp.name, "alerts.db")
        self.conn_patcher = mock.patch.object(ia, "get_conn", side_effect=self._connect)
        self.conn_patcher.start()
        self.addCleanup(self.conn_patcher.stop)
        self.env_patcher = mock.patch.dict(
            os.environ, {"FEISHU_WEBHOOK_URL": "http://test.invalid"}, clear=False,
        )
        self.env_patcher.start()
        self.addCleanup(self.env_patcher.stop)

    def _connect(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    def _fetch_state(self, trade_date: str, alert_key: str):
        with self._connect() as conn:
            return conn.execute(
                "SELECT * FROM intraday_alert_state WHERE trade_date=? AND alert_key=?",
                (trade_date, alert_key),
            ).fetchone()


class DetectFundOutflowLadderTest(unittest.TestCase):
    def test_boundaries(self):
        self.assertIsNone(ia.detect_fund_outflow_ladder(-49.9))
        self.assertEqual(ia.detect_fund_outflow_ladder(-50.0)["level"], "l1")
        self.assertEqual(ia.detect_fund_outflow_ladder(-150.0)["level"], "l2")
        self.assertEqual(ia.detect_fund_outflow_ladder(-300.0)["level"], "l3")
        self.assertEqual(ia.detect_fund_outflow_ladder(-500.0)["level"], "l4")

    def test_direct_jump_returns_highest_tier_only(self):
        hit = ia.detect_fund_outflow_ladder(-501.0)
        self.assertEqual(hit["alert_key"], "fund_outflow_l4")
        self.assertEqual(hit["threshold_yi"], 500.0)

    def test_none_input(self):
        self.assertIsNone(ia.detect_fund_outflow_ladder(None))


class FundOutflowEpisodeTest(unittest.TestCase):
    def test_two_soft_or_one_strong_recovery_points_rearm(self):
        cases = [
            ([("09:50", -60.0), ("10:00", -20.0), ("10:10", -20.0)], 2),
            ([("09:50", -60.0), ("10:00", 30.0)], 2),
            ([("09:50", -60.0), ("10:00", -40.0), ("10:10", -60.0)], 1),
        ]
        for series, episode in cases:
            with self.subTest(series=series):
                self.assertEqual(
                    ia.derive_fund_outflow_episode(series)["episode"], episode,
                )


class ConsecutiveTierBucketTest(unittest.TestCase):
    def test_same_session_adjacent_bucket(self):
        self.assertTrue(ia.is_consecutive_tier_bucket("11:20", "11:30"))
        self.assertTrue(ia.is_consecutive_tier_bucket("13:00", "13:10"))

    def test_gap_or_lunch_boundary_is_not_consecutive(self):
        self.assertFalse(ia.is_consecutive_tier_bucket("11:30", "13:00"))
        self.assertFalse(ia.is_consecutive_tier_bucket("bad", "10:00"))

    def test_exact_tier_gap_same_session(self):
        self.assertTrue(ia.is_tier_bucket_gap("10:00", "10:20", gap_minutes=20))
        self.assertTrue(ia.is_tier_bucket_gap("11:10", "11:30", gap_minutes=20))
        self.assertFalse(ia.is_tier_bucket_gap("10:00", "10:30", gap_minutes=20))
        self.assertFalse(ia.is_tier_bucket_gap("11:30", "13:00", gap_minutes=20))
        self.assertFalse(ia.is_tier_bucket_gap("bad", "10:00", gap_minutes=20))


class BacktestFundOutflowReplayTest(unittest.TestCase):
    @staticmethod
    def _load_script():
        import importlib.util
        path = Path(__file__).resolve().parents[1] / "scripts/backtest_intraday_alerts.py"
        spec = importlib.util.spec_from_file_location("backtest_intraday_alerts", path)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        return module

    def test_tier_curve_days_uses_main_force_and_cutover_gate(self):
        script = self._load_script()
        rows = [
            ("2026-10-22", "2026-10-22 10:00", json.dumps({
                "trade_date": "2026-10-22",
                "stock_level": {"market": {
                    "tier_method": "ths_market_v1",
                    "super_large_net_yi": -100.0,
                    "large_net_yi": -50.0,
                }},
            })),
            ("2026-10-22", "2026-10-22 10:10", json.dumps({
                "trade_date": "2026-10-22",
                "stock_level": {"market": {
                    "super_large_net_yi": -80.0,
                    "large_net_yi": -80.0,
                }},
            })),
            ("2026-10-21", "2026-10-21 10:00", json.dumps({
                "trade_date": "2026-10-21",
                "stock_level": {"market": {
                    "super_large_net_yi": -70.0,
                    "large_net_yi": -30.0,
                }},
            })),
        ]
        conn = mock.MagicMock()
        conn.execute.return_value.fetchall.return_value = rows
        with mock.patch.object(script.sqlite3, "connect", return_value=conn):
            days = script.tier_curve_days()
        self.assertEqual(days, {
            "2026-10-22": {"10:00": -150.0},
            "2026-10-21": {"10:00": -100.0},
        })

    def test_backtest_tier_counts_each_reached_tier_once(self):
        script = self._load_script()
        days = {
            "progression": {
                "09:30": -60.0, "09:40": -160.0, "09:50": -310.0,
                "10:00": -510.0,
            },
            "direct-jump": {"09:40": -350.0},
            "background-miss": {"09:40": -49.9},
        }
        result, first_hits = script.backtest_tier(days)
        self.assertEqual(result["L1预估消息档"][0], 1)
        self.assertEqual(result["L2预估消息档"][0], 1)
        self.assertEqual(result["L3预估消息档"][0], 2)
        self.assertEqual(result["L4预估消息档"][0], 1)
        self.assertEqual(result["L1阈值可达日"][0], 2)
        self.assertEqual(result["L2阈值可达日"][0], 2)
        self.assertEqual(result["L3阈值可达日"][0], 2)
        self.assertEqual(result["L4阈值可达日"][0], 1)
        self.assertEqual(result["预估消息数"], 5)
        self.assertEqual(
            [(hit["date"], hit["bucket"], hit["level"]) for hit in first_hits],
            [
                ("progression", "09:30", "l1"),
                ("progression", "09:40", "l2"),
                ("progression", "09:50", "l3"),
                ("progression", "10:00", "l4"),
                ("direct-jump", "09:40", "l3"),
            ],
        )

    def test_backtest_tier_does_not_reset_after_recovery(self):
        script = self._load_script()
        result, first_hits = script.backtest_tier({
            "recovery": {
                "09:30": -160.0, "09:40": -20.0, "09:50": -20.0,
                "10:00": -160.0,
            },
        })
        self.assertEqual(result["L2预估消息档"][0], 2)
        self.assertEqual(result["L2阈值可达日"][0], 1)
        self.assertEqual(result["预估消息数"], 2)
        self.assertEqual(
            [(hit["date"], hit["bucket"], hit["episode"]) for hit in first_hits],
            [("recovery", "09:30", 1), ("recovery", "10:00", 2)],
        )


class DetectLimitCrashTest(unittest.TestCase):
    def test_crash_from_peak(self):
        seq = [3, 8, 10, 5]
        hit = ia.detect_limit_crash(seq)
        self.assertEqual(hit, {"peak": 10, "now": 5, "drop_pct": 50.0})

    def test_peak_below_min_ignored(self):
        self.assertIsNone(ia.detect_limit_crash([2, 7, 4]))

    def test_mild_drop_ignored(self):
        self.assertIsNone(ia.detect_limit_crash([8, 10, 9]))


class DetectTopBreakTest(unittest.TestCase):
    def test_height_falls(self):
        seqs = [{"A": 5, "B": 2}, {"B": 2, "C": 1}]
        self.assertEqual(ia.detect_top_break(seqs), {"prev_top": 5, "cur_top": 2})

    def test_low_board_ignored(self):
        self.assertIsNone(ia.detect_top_break([{"A": 3}, {"A": 1}]))

    def test_height_fall_is_detected_for_later_dedup(self):
        seqs = [{"A": 5}, {"A": 3}]
        self.assertEqual(ia.detect_top_break(seqs)["prev_top"], 5)


class FeishuFailClosedTest(unittest.TestCase):
    def test_no_webhook_env_no_crash(self):
        with mock.patch.dict(os.environ, {}, clear=False), \
                mock.patch.object(os, "getenv", return_value=""):
            self.assertFalse(ia.push_feishu("test"))

    def test_push_alert_never_raises(self):
        with mock.patch.object(ia, "_push_feishu_result", side_effect=RuntimeError):
            ia._push_alert("测试", ["行1"])

    def test_http200_but_body_error_rejected(self):
        import io
        bad = io.BytesIO(b'{"code": 9499, "msg": "Bad Request"}')
        bad.status = 200
        good = io.BytesIO(b'{"code": 0, "msg": "success"}')
        good.status = 200
        with mock.patch.dict("os.environ", {"FEISHU_WEBHOOK_URL": "http://x"}), \
                mock.patch.object(ia, "urlopen", side_effect=[bad, good]):
            self.assertFalse(ia.push_feishu("t"))
            self.assertTrue(ia.push_feishu("t"))

    def test_legacy_status_code_field(self):
        import io
        good = io.BytesIO(b'{"StatusCode": 0}')
        good.status = 200
        with mock.patch.dict("os.environ", {"FEISHU_WEBHOOK_URL": "http://x"}), \
                mock.patch.object(ia, "urlopen", return_value=good):
            self.assertTrue(ia.push_feishu("t"))

    def test_http200_without_result_code_is_not_sent(self):
        import io
        malformed = io.BytesIO(b'{}')
        malformed.status = 200
        with mock.patch.dict("os.environ", {"FEISHU_WEBHOOK_URL": "http://x"}), \
                mock.patch.object(ia, "urlopen", return_value=malformed):
            self.assertFalse(ia.push_feishu("t"))

    def test_webhook_secret_is_not_logged(self):
        secret = "https://example.invalid/webhook/secret-token"
        with mock.patch.dict(os.environ, {"FEISHU_WEBHOOK_URL": secret}), \
                mock.patch.object(
                    ia, "urlopen", side_effect=RuntimeError(f"failed {secret}"),
                ), mock.patch.object(ia.logger, "warning") as warning:
            self.assertFalse(ia.push_feishu("t"))
        logged = " ".join(
            str(call.args) + str(call.kwargs) for call in warning.call_args_list
        )
        self.assertNotIn(secret, logged)


class AlertStateSchemaTest(unittest.TestCase):
    def test_init_db_creates_alert_state_and_retry_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "schema.db")
            with mock.patch.object(db, "DB_PATH", path):
                db.init_db()
                db.init_db()
            with sqlite3.connect(path) as conn:
                table = conn.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type='table' AND name='intraday_alert_state'"
                ).fetchone()
                index = conn.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type='index' AND name='idx_intraday_alert_retry'"
                ).fetchone()
            self.assertIsNotNone(table)
            self.assertIsNotNone(index)


class PersistentAlertStateTest(AlertDbTestCase):
    def test_tier_capture_with_stale_series_does_not_claim_alert(self):
        with mock.patch.object(
            ia,
            "_tier_series_from_db",
            return_value=[("10:00", -10.0), ("10:10", -70.0)],
        ), mock.patch.object(ia, "_claim_alert") as claim:
            ia.on_tier_captured("2026-10-26", "10:20")
        claim.assert_not_called()

    def test_sent_state_survives_new_connection_and_blocks_replay(self):
        with mock.patch.object(ia, "_push_feishu_result", return_value=(True, "")) as push:
            first = ia._claim_alert(
                "2026-10-26", "fund_escape", "escape", "10:10", "first",
            )
            self.assertEqual(first["action"], "send")
            ia._deliver_claim("2026-10-26", "fund_escape", first["message"])

            # 模拟进程重启：无内存状态，下一实例只靠 SQLite 判定。
            second = ia._claim_alert(
                "2026-10-26", "fund_escape", "escape", "10:10", "first",
            )
        self.assertEqual(second["action"], "sent")
        self.assertEqual(push.call_count, 1)
        row = self._fetch_state("2026-10-26", "fund_escape")
        self.assertEqual(row["status"], "sent")
        self.assertEqual(row["level"], "escape")
        self.assertEqual(row["attempts"], 1)
        self.assertTrue(row["sent_at"])

    def test_new_trade_date_has_independent_state(self):
        with mock.patch.object(ia, "_push_feishu_result", return_value=(True, "")):
            first = ia._claim_alert("2026-10-26", "fund_escape", "escape", "10:10", "d1")
            ia._deliver_claim("2026-10-26", "fund_escape", first["message"])
            second = ia._claim_alert("2026-10-27", "fund_escape", "escape", "10:10", "d2")
        self.assertEqual(second["action"], "send")

    def test_concurrent_claims_allow_only_one_sender(self):
        barrier = Barrier(2)

        def claim():
            barrier.wait(timeout=2)
            return ia._claim_alert(
                "2026-10-26", "fund_escape", "escape", "10:10", "message",
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _index: claim(), range(2)))
        self.assertEqual(sorted(result["action"] for result in results), ["send", "wait"])
        row = self._fetch_state("2026-10-26", "fund_escape")
        self.assertEqual(row["status"], "sending")
        self.assertEqual(row["attempts"], 1)

    def test_direct_jump_claims_only_highest_tier(self):
        with mock.patch.object(
            ia,
            "_tier_series_from_db",
            return_value=[("09:40", -350.0)],
        ), mock.patch.object(ia, "_push_feishu_result", return_value=(True, "")) as push:
            ia.on_tier_captured("2026-10-29", "09:40")
        self.assertEqual(push.call_count, 1)
        self.assertIsNotNone(self._fetch_state("2026-10-29", "fund_outflow_l3"))
        self.assertIsNone(self._fetch_state("2026-10-29", "fund_outflow_l2"))
        self.assertIsNone(self._fetch_state("2026-10-29", "fund_outflow_l1"))

    def test_2026_10_29_sequence_and_speed_copy(self):
        with mock.patch.object(
            ia,
            "_tier_series_from_db",
            side_effect=[
                [("09:30", 9.8)],
                [("09:30", 9.8), ("09:40", -191.4)],
                [("09:30", 9.8), ("09:40", -191.4), ("09:50", -309.0)],
            ],
        ), mock.patch.object(ia, "_claim_alert") as claim, \
                mock.patch.object(ia, "_handle_claim"):
            ia.on_tier_captured("2026-10-29", "09:30")
            ia.on_tier_captured("2026-10-29", "09:40")
            ia.on_tier_captured("2026-10-29", "09:50")
        self.assertEqual(
            [call.args[1] for call in claim.call_args_list],
            ["fund_outflow_l2", "fund_outflow_l3"],
        )
        self.assertIn("剧烈撤逃", claim.call_args_list[0].args[4])
        self.assertIn("当日累计主力净额 -191.4 亿", claim.call_args_list[0].args[4])
        self.assertIn("口径: 主力=超大单+大单", claim.call_args_list[0].args[4])

    def test_2026_11_12_sequence_rearms_second_episode(self):
        series = [
            [("09:50", -53.4)],
            [("09:50", -53.4), ("10:30", 102.1)],
            [("09:50", -53.4), ("10:30", 102.1), ("11:30", -56.0)],
            [
                ("09:50", -53.4), ("10:30", 102.1), ("11:30", -56.0),
                ("13:10", -203.0),
            ],
            [
                ("09:50", -53.4), ("10:30", 102.1), ("11:30", -56.0),
                ("13:10", -203.0), ("13:20", -205.0),
            ],
        ]
        with mock.patch.object(
            ia, "_tier_series_from_db", side_effect=series,
        ), mock.patch.object(
            ia, "_push_feishu_result", return_value=(True, ""),
        ) as push:
            for bucket in ("09:50", "10:30", "11:30", "13:10", "13:20"):
                ia.on_tier_captured("2026-11-12", bucket)
        self.assertEqual(
            [
                self._fetch_state("2026-11-12", key)["alert_key"]
                for key in (
                    "fund_outflow_l1", "fund_outflow_l1_e2", "fund_outflow_l2_e2",
                )
            ],
            ["fund_outflow_l1", "fund_outflow_l1_e2", "fund_outflow_l2_e2"],
        )
        self.assertEqual(push.call_count, 3)
        second_message = push.call_args_list[1].args[0]
        self.assertIn("二次触发 / 第 2 轮", second_message)
        self.assertIn("10:30 峰值 +102.1亿 → 11:30 -56.0亿，回落 158.1亿", second_message)

    def test_second_episode_same_tier_dedupes_across_restart(self):
        series = [
            [("09:50", -60.0)],
            [("09:50", -60.0), ("10:30", 30.0)],
            [("09:50", -60.0), ("10:30", 30.0), ("11:30", -60.0)],
            [
                ("09:50", -60.0), ("10:30", 30.0), ("11:30", -60.0),
                ("11:40", -61.0),
            ],
        ]
        with mock.patch.object(
            ia, "_tier_series_from_db", side_effect=series,
        ), mock.patch.object(
            ia, "_push_feishu_result", return_value=(True, ""),
        ) as push:
            for bucket in ("09:50", "10:30", "11:30", "11:40"):
                ia.on_tier_captured("2026-11-12", bucket)
        self.assertEqual(push.call_count, 2)
        self.assertIsNotNone(self._fetch_state("2026-11-12", "fund_outflow_l1"))
        self.assertIsNotNone(self._fetch_state("2026-11-12", "fund_outflow_l1_e2"))

    def test_non_adjacent_bucket_still_triggers_but_omits_speed_copy(self):
        with mock.patch.object(
            ia,
            "_tier_series_from_db",
            return_value=[("10:00", -300.0), ("10:30", -370.0)],
        ), mock.patch.object(ia, "_claim_alert") as claim, \
                mock.patch.object(ia, "_handle_claim"):
            ia.on_tier_captured("2026-10-26", "10:30")
        claim.assert_called_once()
        self.assertEqual(
            claim.call_args.args[:4],
            ("2026-10-26", "fund_outflow_l3", "l3", "10:30"),
        )
        self.assertNotIn("10分钟", claim.call_args.args[4])
        self.assertNotIn("急撤", claim.call_args.args[4])

    def test_recovery_delta_does_not_get_speed_copy(self):
        with mock.patch.object(
            ia,
            "_tier_series_from_db",
            return_value=[("10:00", -600.0), ("10:10", -350.0)],
        ), mock.patch.object(ia, "_claim_alert") as claim, \
                mock.patch.object(ia, "_handle_claim"):
            ia.on_tier_captured("2026-10-26", "10:10")
        self.assertEqual(claim.call_args.args[1], "fund_outflow_l3")
        self.assertNotIn("10分钟", claim.call_args.args[4])
        self.assertNotIn("急撤", claim.call_args.args[4])

    def test_same_tier_dedupes_across_restart_and_recovery_does_not_reset(self):
        series = [
            [("10:00", -160.0)],
            [("10:00", -160.0), ("10:10", -60.0)],
            [("10:00", -160.0), ("10:10", -60.0), ("10:20", -160.0)],
        ]
        with mock.patch.object(
            ia, "_tier_series_from_db", side_effect=series,
        ), mock.patch.object(
            ia, "_push_feishu_result", return_value=(True, ""),
        ) as push:
            ia.on_tier_captured("2026-10-26", "10:00")
            ia.on_tier_captured("2026-10-26", "10:10")
            ia.on_tier_captured("2026-10-26", "10:20")
        self.assertEqual(push.call_count, 1)
        row = self._fetch_state("2026-10-26", "fund_outflow_l2")
        self.assertEqual(row["status"], "sent")

    def test_lower_pending_is_superseded_by_higher_claim(self):
        # 先制造 L1 发送失败，再直接恶化到 L3；L1 不得被后台重试补发。
        series = [
            [("10:00", -60.0)],
            [("10:00", -60.0), ("10:10", -310.0)],
        ]
        with mock.patch.object(
            ia, "_tier_series_from_db", side_effect=series,
        ), mock.patch.object(
            ia, "_push_feishu_result", return_value=(False, "network"),
        ):
            ia.on_tier_captured("2026-10-26", "10:00")
            ia.on_tier_captured("2026-10-26", "10:10")
        lower = self._fetch_state("2026-10-26", "fund_outflow_l1")
        higher = self._fetch_state("2026-10-26", "fund_outflow_l3")
        self.assertEqual(lower["status"], "superseded")
        self.assertEqual(higher["status"], "pending")
        with mock.patch.object(
            ia, "_push_feishu_result", return_value=(True, ""),
        ) as push:
            self.assertEqual(
                ia.retry_pending(
                    "2026-10-26",
                    now=datetime.now() + timedelta(seconds=61),
                ),
                1,
            )
        push.assert_called_once()
        self.assertIn("L3 撤退", push.call_args.args[0])

    def test_second_episode_supersession_is_episode_scoped(self):
        series = [
            [("09:50", -60.0)],
            [("09:50", -60.0), ("10:30", 30.0)],
            [("09:50", -60.0), ("10:30", 30.0), ("11:30", -70.0)],
            [
                ("09:50", -60.0), ("10:30", 30.0), ("11:30", -70.0),
                ("13:10", -310.0),
            ],
        ]
        with mock.patch.object(
            ia, "_tier_series_from_db", side_effect=series,
        ), mock.patch.object(
            ia, "_push_feishu_result", return_value=(False, "network"),
        ):
            for bucket in ("09:50", "10:30", "11:30", "13:10"):
                ia.on_tier_captured("2026-11-12", bucket)
        first_l1 = self._fetch_state("2026-11-12", "fund_outflow_l1")
        second_l1 = self._fetch_state("2026-11-12", "fund_outflow_l1_e2")
        higher = self._fetch_state("2026-11-12", "fund_outflow_l3_e2")
        self.assertEqual(first_l1["status"], "pending")
        self.assertEqual(second_l1["status"], "superseded")
        self.assertEqual(higher["status"], "pending")

    def test_no_webhook_ladder_is_disabled_without_retry(self):
        with mock.patch.object(
            ia,
            "_tier_series_from_db",
            return_value=[("10:00", -160.0)],
        ), mock.patch.dict(os.environ, {"FEISHU_WEBHOOK_URL": ""}), \
                mock.patch.object(ia, "_push_feishu_result") as push:
            ia.on_tier_captured("2026-10-26", "10:00")
            retried = ia.retry_pending("2026-10-26")
        self.assertEqual(retried, 0)
        push.assert_not_called()
        row = self._fetch_state("2026-10-26", "fund_outflow_l2")
        self.assertEqual(row["status"], "disabled")
        self.assertEqual(row["attempts"], 0)

    def test_no_webhook_is_disabled_without_retry(self):
        with mock.patch.dict(os.environ, {"FEISHU_WEBHOOK_URL": ""}), \
                mock.patch.object(ia, "_push_feishu_result") as push:
            claim = ia._claim_alert(
                "2026-10-26", "fund_escape", "escape", "10:10", "message",
            )
            retried = ia.retry_pending("2026-10-26")
        self.assertEqual(claim["action"], "disabled")
        self.assertEqual(retried, 0)
        push.assert_not_called()
        row = self._fetch_state("2026-10-26", "fund_escape")
        self.assertEqual(row["status"], "disabled")
        self.assertEqual(row["attempts"], 0)


class AlertRetryTest(AlertDbTestCase):
    BASE = datetime(2026, 10, 26, 10, 0, 0)

    def test_failure_stays_pending_then_retry_succeeds_once(self):
        with mock.patch.object(ia, "_push_feishu_result", return_value=(False, "http_status=500")) as push:
            claim = ia._claim_alert(
                "2026-10-26", "fund_escape", "escape", "10:10", "message",
                now=self.BASE,
            )
            self.assertEqual(claim["action"], "send")
            ia._deliver_claim(
                "2026-10-26", "fund_escape", claim["message"], now=self.BASE,
            )
            self.assertEqual(push.call_count, 1)
        row = self._fetch_state("2026-10-26", "fund_escape")
        self.assertEqual(row["status"], "pending")
        self.assertEqual(row["attempts"], 1)
        self.assertTrue(row["next_retry_at"])

        with mock.patch.object(ia, "_push_feishu_result") as not_due_push:
            self.assertEqual(
                ia.retry_pending("2026-10-26", now=self.BASE + timedelta(seconds=30)), 0,
            )
            not_due_push.assert_not_called()
        with mock.patch.object(ia, "_push_feishu_result", return_value=(True, "")) as push:
            self.assertEqual(
                ia.retry_pending("2026-10-26", now=self.BASE + timedelta(seconds=61)), 1,
            )
            self.assertEqual(push.call_count, 1)
        row = self._fetch_state("2026-10-26", "fund_escape")
        self.assertEqual(row["status"], "sent")
        self.assertEqual(row["attempts"], 2)

    def test_three_failures_become_exhausted(self):
        with mock.patch.object(ia, "_push_feishu_result", return_value=(False, "network")) as push:
            claim = ia._claim_alert(
                "2026-10-26", "fund_escape", "escape", "10:10", "message",
                now=self.BASE,
            )
            ia._deliver_claim(
                "2026-10-26", "fund_escape", claim["message"], now=self.BASE,
            )
            ia.retry_pending("2026-10-26", now=self.BASE + timedelta(seconds=61))
            ia.retry_pending("2026-10-26", now=self.BASE + timedelta(seconds=181))
            ia.retry_pending("2026-10-26", now=self.BASE + timedelta(seconds=1000))
        self.assertEqual(push.call_count, 3)
        row = self._fetch_state("2026-10-26", "fund_escape")
        self.assertEqual(row["status"], "exhausted")
        self.assertEqual(row["attempts"], ia.INTRADAY_ALERT_MAX_ATTEMPTS)
        self.assertFalse(row["next_retry_at"])
        with mock.patch.object(ia, "_push_feishu_result") as later_push:
            later = ia._claim_alert(
                "2026-10-26", "fund_escape", "severe", "10:20", "later message",
            )
        self.assertEqual(later["action"], "exhausted")
        later_push.assert_not_called()

    def test_pending_upgrade_retries_with_latest_severe_message(self):
        with mock.patch.object(ia, "_push_feishu_result", return_value=(False, "network")):
            claim = ia._claim_alert(
                "2026-10-26", "fund_escape", "escape", "10:10", "escape message",
                now=self.BASE,
            )
            ia._deliver_claim(
                "2026-10-26", "fund_escape", claim["message"], now=self.BASE,
            )
            upgraded = ia._claim_alert(
                "2026-10-26", "fund_escape", "severe", "10:20", "severe message",
                now=self.BASE + timedelta(seconds=1),
            )
        self.assertEqual(upgraded["action"], "wait")
        with mock.patch.object(ia, "_push_feishu_result", return_value=(True, "")) as push:
            ia.retry_pending("2026-10-26", now=self.BASE + timedelta(seconds=61))
        self.assertEqual(push.call_count, 1)
        self.assertEqual(push.call_args.args[0], "severe message")
        row = self._fetch_state("2026-10-26", "fund_escape")
        self.assertEqual(row["level"], "severe")
        self.assertEqual(row["status"], "sent")

    def test_expired_sending_lease_is_retried_but_future_lease_is_not(self):
        with mock.patch.object(ia, "_push_feishu_result", return_value=(False, "network")):
            claim = ia._claim_alert(
                "2026-10-26", "fund_escape", "escape", "10:10", "message",
                now=self.BASE,
            )
            self.assertEqual(claim["action"], "send")

        with mock.patch.object(ia, "_push_feishu_result") as early_push:
            self.assertEqual(
                ia.retry_pending("2026-10-26", now=self.BASE + timedelta(seconds=30)),
                0,
            )
            early_push.assert_not_called()

        with mock.patch.object(ia, "_push_feishu_result", return_value=(True, "")) as push:
            self.assertEqual(
                ia.retry_pending("2026-10-26", now=self.BASE + timedelta(seconds=61)),
                1,
            )
            push.assert_called_once_with("message")
        row = self._fetch_state("2026-10-26", "fund_escape")
        self.assertEqual(row["status"], "sent")
        self.assertEqual(row["attempts"], 2)

    def test_concurrent_expired_sending_recovery_has_one_sender(self):
        ia._claim_alert(
            "2026-10-26", "fund_escape", "escape", "10:10", "message",
            now=self.BASE,
        )
        with mock.patch.object(
            ia, "_push_feishu_result", return_value=(True, ""),
        ) as push, ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(
                lambda _index: ia.retry_pending(
                    "2026-10-26", now=self.BASE + timedelta(seconds=61),
                ),
                range(2),
            ))
        self.assertEqual(sum(results), 1)
        self.assertEqual(push.call_count, 1)
        row = self._fetch_state("2026-10-26", "fund_escape")
        self.assertEqual(row["status"], "sent")


class TierOutageStateTest(AlertDbTestCase):
    def test_same_bucket_counts_once_and_two_buckets_push_once(self):
        with mock.patch.object(ia, "_push_feishu_result", return_value=(True, "")) as push:
            ia.on_tier_missing("2026-10-26", "10:00")
            ia.on_tier_missing("2026-10-26", "10:00")
            ia.on_tier_missing("2026-10-26", "10:10")
            ia.on_tier_missing("2026-10-26", "10:20")
        self.assertEqual(push.call_count, 1)
        row = self._fetch_state("2026-10-26", "__tier_outage_progress__")
        self.assertEqual(row["status"], "active")
        self.assertEqual(row["attempts"], 3)
        self.assertEqual(row["event_key"], "10:20")

    def test_success_resets_and_new_episode_can_push_again(self):
        with mock.patch.object(ia, "_push_feishu_result", return_value=(True, "")) as push:
            ia.on_tier_missing("2026-10-26", "10:00")
            ia.on_tier_missing("2026-10-26", "10:10")
            ia.on_tier_healthy("2026-10-26", "10:20")
            ia.on_tier_missing("2026-10-26", "14:00")
            ia.on_tier_missing("2026-10-26", "14:10")
        self.assertEqual(push.call_count, 2)
        progress = self._fetch_state("2026-10-26", "__tier_outage_progress__")
        self.assertEqual(progress["attempts"], 2)
        first = self._fetch_state(
            "2026-10-26", "tier_outage:2026-10-26 10:00",
        )
        second = self._fetch_state(
            "2026-10-26", "tier_outage:2026-10-26 14:00",
        )
        self.assertEqual(first["status"], "sent")
        self.assertEqual(second["status"], "sent")

    def test_non_consecutive_single_missing_does_not_alert(self):
        with mock.patch.object(ia, "_push_feishu_result", return_value=(True, "")) as push:
            ia.on_tier_missing("2026-10-26", "10:00")
            ia.on_tier_healthy("2026-10-26", "10:10")
            ia.on_tier_missing("2026-10-26", "14:00")
        push.assert_not_called()

    def test_source_outage_uses_independent_key(self):
        evidence = {
            "eastmoney": "status=unavailable",
            "ths": "tier missing",
            "tencent": "probe failed",
        }
        with mock.patch.object(ia, "_push_feishu_result", return_value=(True, "")) as push:
            ia.on_source_outage("2026-10-26", "10:10", evidence)
            ia.on_source_outage("2026-10-26", "10:20", evidence)
        self.assertEqual(push.call_count, 1)
        self.assertIsNotNone(self._fetch_state("2026-10-26", "source_outage"))

    def test_full_bucket_is_normalized_to_single_episode_date(self):
        with mock.patch.object(ia, "_push_feishu_result", return_value=(True, "")):
            ia.on_tier_missing("2026-10-26", "2026-10-26 10:00")
            ia.on_tier_missing("2026-10-26", "2026-10-26 10:10")
        row = self._fetch_state(
            "2026-10-26", "tier_outage:2026-10-26 10:00",
        )
        self.assertIsNotNone(row)
        progress = self._fetch_state("2026-10-26", "__tier_outage_progress__")
        self.assertEqual(progress["event_key"], "10:10")


class LimitPoolGateTest(AlertDbTestCase):
    def setUp(self):
        super().setUp()
        with self._connect() as conn:
            conn.execute(
                "CREATE TABLE market_limit_snapshots ("
                "trade_date TEXT NOT NULL, bucket_ts TEXT NOT NULL, "
                "direction TEXT NOT NULL, streaks TEXT NOT NULL, "
                "PRIMARY KEY (trade_date, bucket_ts, direction))"
            )
        ia.on_limit_pool_bucket.__dict__.pop("_last", None)
        self.addCleanup(ia.on_limit_pool_bucket.__dict__.pop, "_last", None)

    def _insert_up(self, bucket: str, streaks: dict):
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO market_limit_snapshots VALUES (?, ?, 'up', ?)",
                ("2026-10-26", bucket, json.dumps(streaks)),
            )

    def test_missing_up_does_not_consume_bucket_or_alert(self):
        with mock.patch.object(ia, "_push_feishu_result", return_value=(True, "")) as push:
            ia.on_limit_pool_bucket("2026-10-26", "10:10")
        push.assert_not_called()
        self.assertNotIn("_last", ia.on_limit_pool_bucket.__dict__)

        # 下一轮 up 补齐后，同桶仍可检测并只推一次。
        self._insert_up("2026-10-26 10:00", {"A": 5, "B": 2})
        self._insert_up("2026-10-26 10:10", {"B": 2, "C": 1})
        with mock.patch.object(ia, "_push_feishu_result", return_value=(True, "")) as push:
            ia.on_limit_pool_bucket("2026-10-26", "10:10")
            ia.on_limit_pool_bucket.__dict__.pop("_last", None)
            ia.on_limit_pool_bucket("2026-10-26", "10:10")
        self.assertEqual(push.call_count, 1)

    def test_db_failure_does_not_consume_bucket(self):
        with mock.patch.object(ia, "get_conn", side_effect=sqlite3.OperationalError("down")):
            ia.on_limit_pool_bucket("2026-10-26", "10:10")
        self.assertNotIn("_last", ia.on_limit_pool_bucket.__dict__)


class TierSeriesCutoverGateTest(unittest.TestCase):
    @staticmethod
    def _row(key, market, trade_date="2026-10-22"):
        return (key, json.dumps({
            "trade_date": trade_date, "stock_level": {"market": market},
        }))

    def test_post_cutover_union_value_excluded(self):
        rows = [
            self._row("2026-10-22 09:40", {
                "tier_method": "ths_market_v1",
                "super_large_net_yi": -10.0,
                "large_net_yi": -20.0,
            }),
            self._row("2026-10-22 09:50", {
                "super_large_net_yi": -80.0,
                "large_net_yi": -80.0,
            }),
            self._row("2026-10-22 10:00", {
                "tier_method": "ths_market_v1",
                "super_large_net_yi": -30.0,
                "large_net_yi": -40.0,
            }),
        ]
        with mock.patch.object(ia, "get_conn") as conn_cls:
            conn_cls.return_value.execute.return_value.fetchall.return_value = rows
            series = ia._tier_series_from_db("2026-10-22")
        conn_cls.return_value.close.assert_called_once()
        self.assertEqual([v for _, v in series], [-30.0, -70.0])

    def test_post_cutover_missing_main_component_drops_bucket(self):
        rows = [
            self._row("2026-10-22 09:40", {
                "tier_method": "ths_market_v1", "super_large_net_yi": -10.0,
            }),
            self._row("2026-10-22 09:50", {
                "tier_method": "ths_market_v1", "large_net_yi": -20.0,
            }),
        ]
        with mock.patch.object(ia, "get_conn") as conn_cls:
            conn_cls.return_value.execute.return_value.fetchall.return_value = rows
            series = ia._tier_series_from_db("2026-10-22")
        self.assertEqual(series, [])

    def test_pre_cutover_legacy_values_kept(self):
        rows = [
            self._row("2026-10-21 09:40", {
                "super_large_net_yi": -70.0,
                "large_net_yi": -30.0,
            },
                      trade_date="2026-10-21"),
        ]
        with mock.patch.object(ia, "get_conn") as conn_cls:
            conn_cls.return_value.execute.return_value.fetchall.return_value = rows
            series = ia._tier_series_from_db("2026-10-21")
        conn_cls.return_value.close.assert_called_once()
        self.assertEqual([v for _, v in series], [-100.0])

    def test_post_cutover_ths_fallback_main_value_kept(self):
        row = self._row("2026-10-22 09:40", {
            "super_large_net_yi": -80.0,
            "large_net_yi": -80.0,
        })
        payload = json.loads(row[1])
        payload["stock_level_fallback_ths"] = {
            "method": "ths_market_v1",
            "super_large_net_yi": -10.0,
            "large_net_yi": -20.0,
        }
        row = (row[0], json.dumps(payload))
        with mock.patch.object(ia, "get_conn") as conn_cls:
            conn_cls.return_value.execute.return_value.fetchall.return_value = [row]
            series = ia._tier_series_from_db("2026-10-22")
        self.assertEqual(series, [("09:40", -30.0)])


class PostCloseTierAuditTest(unittest.TestCase):
    @staticmethod
    def _payload(market=None, ths_fb=None, trade_date="2026-10-21"):
        d = {"trade_date": trade_date, "stock_level": {"market": market or {}}}
        if ths_fb is not None:
            d["stock_level_fallback_ths"] = ths_fb
        return (json.dumps(d),)

    def _mock_db(self, rows):
        conn = mock.MagicMock()
        conn.execute.return_value.fetchone.return_value = rows
        m = mock.patch.object(ia, "get_conn")
        cm = m.start()
        cm.return_value = conn
        self.addCleanup(m.stop)
        return conn

    def _mock_tushare(self, elg_net_wan):
        import pandas as pd
        df = pd.DataFrame({
            "buy_elg_amount": [elg_net_wan if elg_net_wan > 0 else 0.0],
            "sell_elg_amount": [0.0 if elg_net_wan > 0 else -elg_net_wan],
        })
        import types
        tsm = types.SimpleNamespace(pro=mock.MagicMock())
        tsm.pro.moneyflow.return_value = df
        m = mock.patch.dict("sys.modules", {"tushare_client": tsm})
        m.start()
        self.addCleanup(m.stop)
        return tsm.pro.moneyflow

    def test_passed_same_direction_within_dev(self):
        self._mock_db(("2026-10-21",) + self._payload(
            market={"tier_method": "ths_market_v1", "super_large_net_yi": 9.5}))
        self._mock_tushare(12.1e4)
        with mock.patch.object(ia, "_claim_audit_only", return_value="claimed"), \
                mock.patch.object(ia, "_push_alert") as push:
            ia.post_close_tier_audit("2026-10-22")
        push.assert_not_called()

    def test_abnormal_audit_logs_but_never_pushes(self):
        db_conn = self._mock_db(("2026-10-21",) + self._payload(
            market={"tier_method": "ths_market_v1", "super_large_net_yi": -42.0}))
        self._mock_tushare(50e4)
        with mock.patch.object(ia, "_claim_audit_only", return_value="claimed"), \
                mock.patch.object(ia, "_push_alert") as push_alert, \
                mock.patch.object(ia, "push_feishu") as push_feishu, \
                mock.patch.object(ia, "_push_feishu_result") as push_result, \
                mock.patch.object(ia.logger, "warning") as warning:
            ia.post_close_tier_audit("2026-10-22")
        push_alert.assert_not_called()
        push_feishu.assert_not_called()
        push_result.assert_not_called()
        db_conn.close.assert_called_once()
        self.assertTrue(any(
            "post_close_tier_audit_failed" in str(call.args)
            for call in warning.call_args_list
        ))

    def test_deadzone_pass(self):
        self._mock_db(("2026-10-21",) + self._payload(
            market={"tier_method": "ths_market_v1", "super_large_net_yi": -3.0}))
        self._mock_tushare(2e4)
        with mock.patch.object(ia, "_claim_audit_only", return_value="claimed"), \
                mock.patch.object(ia, "_push_alert") as push:
            ia.post_close_tier_audit("2026-10-22")
        push.assert_not_called()

    def test_audits_previous_trade_date_via_tushare_only(self):
        self._mock_db(("2026-10-21",) + self._payload(
            market={"tier_method": "ths_market_v1", "super_large_net_yi": 9.5}))
        moneyflow = self._mock_tushare(12.1e4)
        with mock.patch.object(ia, "_claim_audit_only", return_value="claimed"), \
                mock.patch.object(ia, "_push_feishu_result") as push:
            ia.post_close_tier_audit("2026-10-22")
        moneyflow.assert_called_once_with(trade_date="20261021")
        push.assert_not_called()

    def test_malformed_payload_logs_failure_without_push(self):
        self._mock_db(("2026-10-21", "not-json"))
        with mock.patch.object(ia, "_claim_audit_only", return_value="claimed"), \
                mock.patch.object(ia, "_push_feishu_result") as push, \
                mock.patch.object(ia.logger, "warning") as warning:
            ia.post_close_tier_audit("2026-10-22")
        push.assert_not_called()
        self.assertTrue(any(
            "post_close_tier_audit_failed" in str(call.args)
            for call in warning.call_args_list
        ))

    def test_audit_claim_db_failure_is_retryable_without_push(self):
        with mock.patch.object(ia, "_claim_audit_only", return_value="error"), \
                mock.patch.object(ia, "_push_feishu_result") as push:
            completed = ia.post_close_tier_audit("2026-10-22")
        self.assertFalse(completed)
        push.assert_not_called()

    def test_skip_when_no_ths_value(self):
        self._mock_db(("2026-10-21",) + self._payload(market={"super_large_net_yi": 9.5}))
        with mock.patch.object(ia, "_claim_audit_only", return_value="claimed"), \
                mock.patch.object(ia, "_push_alert") as push:
            ia.post_close_tier_audit("2026-10-22")
        push.assert_not_called()

    def test_tushare_failure_silent_no_alert(self):
        self._mock_db(("2026-10-21",) + self._payload(
            market={"tier_method": "ths_market_v1", "super_large_net_yi": 9.5}))
        import types
        tsm = types.SimpleNamespace(pro=mock.MagicMock())
        tsm.pro.moneyflow.side_effect = RuntimeError("down")
        m = mock.patch.dict("sys.modules", {"tushare_client": tsm})
        m.start()
        self.addCleanup(m.stop)
        with mock.patch.object(ia, "_claim_audit_only", return_value="claimed"), \
                mock.patch.object(ia, "_push_alert") as push:
            ia.post_close_tier_audit("2026-10-22")
        push.assert_not_called()

    def test_audit_state_is_claimed_once_and_never_enters_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "audit.db")

            def connect():
                conn = sqlite3.connect(path)
                conn.row_factory = sqlite3.Row
                return conn

            with mock.patch.object(ia, "get_conn", side_effect=connect):
                self.assertEqual(ia._claim_audit_only(
                    "2026-10-22", "post_close_tier_audit",
                ), "claimed")
                self.assertEqual(ia._claim_audit_only(
                    "2026-10-22", "post_close_tier_audit",
                ), "exists")
                self.assertEqual(ia.retry_pending("2026-10-22"), 0)
                with connect() as conn:
                    row = conn.execute(
                        "SELECT status, attempts FROM intraday_alert_state "
                        "WHERE trade_date=? AND alert_key=?",
                        ("2026-10-22", "post_close_tier_audit"),
                    ).fetchone()
        self.assertEqual(row["status"], "audit_only")
        self.assertEqual(row["attempts"], 0)
