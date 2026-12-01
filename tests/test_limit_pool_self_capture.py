# -*- coding: utf-8 -*-
"""盘中三池快照服务端自采调度器测试（2026-09-28 复盘修复）。

背景：9/25（服务宕机）与 9/28（无人开页）两日 market_limit_snapshots 零落档，
1b 时间机器回放缺档。快照此前是纯懒采集（前端开页拉 limit-pools-bundle 才落
档），本调度器补「服务端兜底」：盘中每桶首 tick 查档，缺档才采（前端在采时
零额外请求）。
"""
from __future__ import annotations

import asyncio
import unittest
from datetime import datetime
from unittest.mock import patch

import intraday_alerts
import market_sources


class SelfCaptureDueTests(unittest.TestCase):
    """_limit_pool_self_capture_due：时段闸门 + 交易日闸门（盘中语义与
    limit_pool_snapshots.should_record 对齐：9:15-11:30 / 13:00-15:10）。"""

    def _due(self, now: datetime, trading_day: bool = True) -> bool:
        return market_sources._limit_pool_self_capture_due(now, trading_day)

    def test_weekend_morning_not_due(self):
        # 2026-09-26 周六：非交易日盘中不采
        self.assertFalse(self._due(datetime(2026, 9, 26, 9, 30), trading_day=False))

    def test_holiday_not_due(self):
        # 节假日盘中（日历判定非交易日）不采
        self.assertFalse(self._due(datetime(2026, 10, 1, 10, 0), trading_day=False))

    def test_session_boundaries(self):
        # 2026-09-28 周一
        cases = [
            (datetime(2026, 9, 28, 9, 14), False),
            (datetime(2026, 9, 28, 9, 15), True),
            (datetime(2026, 9, 28, 9, 30), True),
            (datetime(2026, 9, 28, 11, 30), True),
            (datetime(2026, 9, 28, 11, 31), False),
            (datetime(2026, 9, 28, 12, 0), False),
            (datetime(2026, 9, 28, 12, 59), False),
            (datetime(2026, 9, 28, 13, 0), True),
            (datetime(2026, 9, 28, 15, 10), True),
            (datetime(2026, 9, 28, 15, 11), False),
            (datetime(2026, 9, 28, 20, 0), False),
        ]
        for now, expected in cases:
            self.assertEqual(
                self._due(now), expected, msg=f"{now:%H:%M} expected due={expected}"
            )


class BucketMissingTests(unittest.TestCase):
    """_limit_snapshot_bucket_missing：当前桶 up 主档存在与否（前端已在采
    则服务端跳过，避免双倍请求）。"""

    def test_missing_when_no_row(self):
        with patch.object(market_sources, "_snapshot_bucket_has_up", return_value=False):
            self.assertTrue(
                market_sources._limit_snapshot_bucket_missing(
                    datetime(2026, 9, 28, 9, 35)
                )
            )

    def test_present_when_row_exists(self):
        with patch.object(market_sources, "_snapshot_bucket_has_up", return_value=True):
            self.assertFalse(
                market_sources._limit_snapshot_bucket_missing(
                    datetime(2026, 9, 28, 9, 35)
                )
            )


class CaptureRoundTests(unittest.TestCase):
    """_capture_limit_pool_snapshots_once：只有当前桶 up 已落库才检测告警。"""

    def test_all_pools_captured(self):
        calls = []

        def fake_pool(date_iso, direction, limit=200):
            calls.append(direction)
            return {"trade_date": "2026-09-28", "direction": direction,
                    "total": 0, "stocks": [], "source": "test"}

        with patch.object(
            market_sources, "_fetch_limit_pool_for_self_capture", side_effect=fake_pool
        ), patch.object(market_sources, "_snapshot_bucket_has_up", return_value=True), \
                patch.object(intraday_alerts, "on_limit_pool_bucket") as hook:
            ok = market_sources._capture_limit_pool_snapshots_once()
        self.assertTrue(ok)
        self.assertEqual(calls, ["up", "down", "broken"])
        hook.assert_called_once()

    def test_up_failure_is_not_ready_even_when_other_pools_succeed(self):
        def fake_pool(date_iso, direction, limit=200):
            if direction == "up":
                raise ValueError("真实涨跌停池暂不可用")
            return {"trade_date": "2026-09-28", "direction": direction,
                    "total": 0, "stocks": [], "source": "test"}

        with patch.object(
            market_sources, "_fetch_limit_pool_for_self_capture", side_effect=fake_pool
        ), patch.object(market_sources, "_snapshot_bucket_has_up", return_value=False), \
                patch.object(intraday_alerts, "on_limit_pool_bucket") as hook:
            ok = market_sources._capture_limit_pool_snapshots_once()
        self.assertFalse(ok)
        hook.assert_not_called()

    def test_up_row_not_landed_does_not_trigger_alert(self):
        def fake_pool(date_iso, direction, limit=200):
            return {"trade_date": "2026-09-28", "direction": direction,
                    "total": 0, "stocks": [], "source": "test"}

        with patch.object(
            market_sources, "_fetch_limit_pool_for_self_capture", side_effect=fake_pool
        ), patch.object(market_sources, "_snapshot_bucket_has_up", return_value=False), \
                patch.object(intraday_alerts, "on_limit_pool_bucket") as hook:
            ok = market_sources._capture_limit_pool_snapshots_once()
        self.assertFalse(ok)
        hook.assert_not_called()

    def test_all_failure_returns_false(self):
        with patch.object(
            market_sources,
            "_fetch_limit_pool_for_self_capture",
            side_effect=ValueError("真实涨跌停池暂不可用"),
        ), patch.object(market_sources, "_snapshot_bucket_has_up", return_value=False):
            ok = market_sources._capture_limit_pool_snapshots_once()
        self.assertFalse(ok)

    def test_up_readiness_db_failure_does_not_trigger_alert(self):
        with patch.object(
            market_sources, "_fetch_limit_pool_for_self_capture",
            return_value={"total": 0, "stocks": []},
        ), patch.object(
            market_sources, "_snapshot_bucket_has_up",
            side_effect=RuntimeError("db down"),
        ), patch.object(intraday_alerts, "on_limit_pool_bucket") as hook:
            ok = market_sources._capture_limit_pool_snapshots_once()
        self.assertFalse(ok)
        hook.assert_not_called()


class LimitPoolSchedulerAlertTest(unittest.TestCase):
    def test_frontend_captured_up_still_reaches_alert_hook(self):
        with patch.object(
            market_sources, "_is_calendar_trading_day", return_value=True,
        ), patch.object(
            market_sources, "_limit_pool_self_capture_due", return_value=True,
        ), patch.object(
            market_sources, "_limit_snapshot_bucket_missing", return_value=False,
        ), patch.object(
            market_sources, "_capture_limit_pool_snapshots_once",
        ) as capture, patch.object(
            intraday_alerts, "on_limit_pool_bucket",
        ) as hook:
            async def run():
                stop = asyncio.Event()
                task = asyncio.create_task(
                    market_sources.run_limit_pool_self_capture_scheduler(stop))
                await asyncio.sleep(0.1)
                stop.set()
                await asyncio.wait_for(task, timeout=5)

            asyncio.run(run())
        capture.assert_not_called()
        hook.assert_called_once()


if __name__ == "__main__":
    unittest.main()
