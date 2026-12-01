"""板块资金加速度（2026-10-11，疯投圈「增速加速度」框架 → 雷达标注层）。

口径：5日净额**截面**百分位的时间差分（lag=5 交易日）。纯函数两层
（每日百分位 → 差分），观察层永不进评分。
"""
import unittest


def snap(day, items):
    return (day, list(items))


class DailyCrossPercentilesTests(unittest.TestCase):
    def test_percentile_matches_radar_convention(self):
        """截面百分位=低于该值占比（与雷达 _percentile_rank 同口径）。"""
        import flow_acceleration as fa

        daily = fa.daily_cross_percentiles([
            snap("2026-10-01", [("甲", 10.0), ("乙", 20.0), ("丙", 30.0)]),
        ])
        self.assertEqual(daily["2026-10-01"], {"甲": 0.0, "乙": 50.0, "丙": 100.0})

    def test_duplicate_values_use_average_rank(self):
        """重复值取雷达 _percentile_rank 的平均秩，不偏向首个重复值。"""
        import flow_acceleration as fa

        daily = fa.daily_cross_percentiles([
            snap("2026-10-01", [("甲", 10.0), ("乙", 20.0), ("丙", 20.0), ("丁", 20.0), ("戊", 30.0)]),
        ])
        self.assertEqual(daily["2026-10-01"], {"甲": 0.0, "乙": 50.0, "丙": 50.0, "丁": 50.0, "戊": 100.0})

    def test_single_board_day_skipped(self):
        """宇宙只有一块时不给百分位（n<=1 无截面意义）。"""
        import flow_acceleration as fa

        daily = fa.daily_cross_percentiles([snap("2026-10-01", [("甲", 10.0)])])
        self.assertEqual(daily, {})


class AccelerationTests(unittest.TestCase):
    def _daily(self):
        import flow_acceleration as fa

        days = [f"2026-09-{d:02d}" for d in range(1, 7)]  # 6 日，lag=5 恰够
        # 甲：截面顶尖 → 垫底（动量衰竭）；乙：垫底 → 顶尖（接棒加速）
        seqs = {
            "甲": [("甲", 30.0), ("甲", 28.0), ("甲", 22.0), ("甲", 12.0), ("甲", 4.0), ("甲", -8.0)],
            "乙": [("乙", -8.0), ("乙", 4.0), ("乙", 12.0), ("乙", 22.0), ("乙", 28.0), ("乙", 30.0)],
        }
        snapshots = [
            snap(day, [("甲", seqs["甲"][i][1]), ("乙", seqs["乙"][i][1])])
            for i, day in enumerate(days)
        ]
        return fa.daily_cross_percentiles(snapshots)

    def test_fading_vs_accelerating(self):
        """衰竭方向为负、加速方向为正，幅度对称。"""
        import flow_acceleration as fa

        result = fa.acceleration_from_percentiles(self._daily(), lag=5)
        self.assertTrue(result["meta"]["ready"])
        self.assertEqual(result["by_sector"]["甲"]["accel_pp"], -100.0)
        self.assertEqual(result["by_sector"]["乙"]["accel_pp"], 100.0)
        self.assertEqual(result["meta"]["trade_date"], "2026-09-06")
        self.assertEqual(result["meta"]["base_date"], "2026-09-01")

    def test_board_missing_either_side_gets_no_accel(self):
        """末日或基期不在场的板块不给差分（首日动态板天然无加速度）。"""
        import flow_acceleration as fa

        daily = self._daily()
        daily["2026-09-01"]["丙"] = 50.0  # 基期在场、末日不在
        daily["2026-09-06"]["丁"] = 50.0  # 末日新板、基期不在
        result = fa.acceleration_from_percentiles(daily, lag=5)
        self.assertNotIn("丙", result["by_sector"])
        self.assertNotIn("丁", result["by_sector"])

    def test_insufficient_history_not_ready(self):
        """快照不足 lag+1 日：ready=False 不给任何差分（35日库早期场景）。"""
        import flow_acceleration as fa

        daily = fa.daily_cross_percentiles([
            snap("2026-10-01", [("甲", 1.0), ("乙", 2.0)]),
            snap("2026-10-02", [("甲", 1.0), ("乙", 2.0)]),
        ])
        result = fa.acceleration_from_percentiles(daily, lag=5)
        self.assertFalse(result["meta"]["ready"])
        self.assertEqual(result["by_sector"], {})


class SnapshotLoadingTests(unittest.TestCase):
    def setUp(self):
        import flow_acceleration as fa

        fa._accel_cache.clear()

    def test_valid_partial_close_snapshot_joins_history(self):
        """partial 但 five_day_net_yi 齐全的 close 档参与 lag 窗口。"""
        import json
        import sqlite3
        from unittest import mock

        import flow_acceleration as fa

        rows = []
        for day, status in [
            ("2026-09-21", "ready"), ("2026-09-22", "ready"),
            ("2026-09-23", "ready"), ("2026-09-24", "ready"),
            ("2026-09-28", "partial"), ("2026-09-29", "ready"),
            ("2026-09-30", "ready"), ("2026-10-08", "ready"),
            ("2026-10-09", "ready"),
        ]:
            payload = {"items": [
                {"sector": "甲", "five_day_net_yi": 10.0, "state": "insufficient"},
                {"sector": "乙", "five_day_net_yi": 20.0, "state": "insufficient"},
            ]}
            rows.append((day, status, json.dumps(payload)))
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE sector_radar_history (trade_date TEXT, snapshot_key TEXT, status TEXT, payload TEXT)")
        conn.executemany("INSERT INTO sector_radar_history VALUES (?, 'close', ?, ?)", rows)
        with mock.patch.object(fa, "get_conn", return_value=conn):
            result = fa.compute_flow_acceleration()
        conn.close()
        self.assertTrue(result["meta"]["ready"])
        self.assertEqual(result["meta"]["base_date"], "2026-09-24")
        self.assertEqual(set(result["by_sector"]), {"甲", "乙"})


class ReplayThroughDateTests(unittest.TestCase):
    def setUp(self):
        import flow_acceleration as fa

        fa._accel_cache.clear()

    def _history_conn(self):
        import json
        import sqlite3

        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE sector_radar_history (trade_date TEXT, snapshot_key TEXT, status TEXT, payload TEXT)")
        days = [
            "2026-09-21", "2026-09-22", "2026-09-23", "2026-09-24",
            "2026-09-28", "2026-09-29", "2026-09-30",
            "2026-10-08", "2026-10-09",
        ]
        conn.executemany(
            "INSERT INTO sector_radar_history VALUES (?, 'close', 'ready', ?)",
            [(day, json.dumps({"items": [
                {"sector": "甲", "five_day_net_yi": 10.0},
                {"sector": "乙", "five_day_net_yi": 20.0},
            ]})) for day in days],
        )
        return conn

    @staticmethod
    def _insert_close(conn, day):
        import json

        conn.execute(
            "INSERT INTO sector_radar_history VALUES (?, 'close', 'ready', ?)",
            (day, json.dumps({"items": [
                {"sector": "甲", "five_day_net_yi": 30.0},
                {"sector": "乙", "five_day_net_yi": 40.0},
            ]})),
        )

    def test_replay_requested_close_is_included_without_lookahead(self):
        """历史回放包含 requested 当日 close 档，且不读取其后快照。"""
        from unittest import mock

        import flow_acceleration as fa

        conn = self._history_conn()
        self._insert_close(conn, "2026-10-12")
        payload = {"trade_date": "2026-10-09", "items": [{"sector": "甲"}]}
        with mock.patch.object(fa, "get_conn", return_value=conn):
            out = fa.annotate_radar_snapshot(payload, "2026-10-09")
        conn.close()
        self.assertEqual(out["flow_accel"]["trade_date"], "2026-10-09")
        self.assertEqual(out["flow_accel"]["base_date"], "2026-09-24")
        self.assertIn("flow_accel_pp", out["items"][0])

    def test_market_radar_replay_passes_requested_date(self):
        """API 历史回放把 requested 作为含当日边界传给加速度。"""
        from pathlib import Path

        source = (Path(__file__).resolve().parents[1] / "backend" / "stocks_api.py").read_text()
        self.assertIn(
            "accel_through_date = None if requested == latest else tc._format_date(requested)",
            source,
        )
        self.assertIn("annotate_radar_snapshot(snapshot, accel_through_date)", source)

    def test_replay_missing_close_is_not_annotated(self):
        """requested 无 close 档时不把上一档冒充该日。"""
        from unittest import mock

        import flow_acceleration as fa

        conn = self._history_conn()
        payload = {"trade_date": "2026-10-10", "items": [{"sector": "甲"}]}
        with mock.patch.object(fa, "get_conn", return_value=conn):
            out = fa.annotate_radar_snapshot(payload, "2026-10-10")
        conn.close()
        self.assertNotIn("flow_accel_pp", out["items"][0])
        self.assertNotIn("flow_accel", out)


class AnnotateTests(unittest.TestCase):
    def test_annotate_injects_fields_and_meta(self):
        """标注注入 item 字段与顶层口径 meta；未命中板块不硬塞。"""
        from unittest import mock

        import flow_acceleration as fa

        payload = {"trade_date": "2026-10-09", "items": [
            {"sector": "半导体", "today_net_yi": 1.0},
            {"sector": "电池", "today_net_yi": 2.0},
        ]}
        with mock.patch.object(
            fa, "compute_flow_acceleration",
            return_value={
                "by_sector": {"半导体": {"pct_today": 10.8, "accel_pp": -82.9}},
                "meta": {"ready": True, "sessions": 35, "lag": 5,
                         "trade_date": "2026-10-09", "base_date": "2026-09-30"},
            },
        ):
            out = fa.annotate_radar_snapshot(payload)
        self.assertEqual(out["items"][0]["flow_accel_pp"], -82.9)
        self.assertEqual(out["items"][0]["flow_accel_pct"], 10.8)
        self.assertNotIn("flow_accel_pp", out["items"][1])
        self.assertEqual(out["flow_accel"]["lag"], 5)

    def test_annotate_skips_mismatched_trade_date(self):
        """盘中上一收盘日的加速度不得冒充当前快照今日。"""
        from unittest import mock

        import flow_acceleration as fa

        payload = {"trade_date": "2026-10-10", "items": [{"sector": "半导体"}]}
        with mock.patch.object(
            fa, "compute_flow_acceleration",
            return_value={
                "by_sector": {"半导体": {"pct_today": 10.8, "accel_pp": -82.9}},
                "meta": {"ready": True, "sessions": 35, "lag": 5,
                         "trade_date": "2026-10-09", "base_date": "2026-09-30"},
            },
        ):
            out = fa.annotate_radar_snapshot(payload)
        self.assertEqual(out, payload)
        self.assertNotIn("flow_accel_pp", out["items"][0])
        self.assertNotIn("flow_accel", out)

    def test_annotate_degrades_gracefully(self):
        """加速度计算异常时原快照原样返回（不拦雷达主流程）。"""
        from unittest import mock

        import flow_acceleration as fa

        payload = {"items": [{"sector": "甲"}]}
        with mock.patch.object(
            fa, "compute_flow_acceleration", side_effect=RuntimeError("db down")
        ):
            out = fa.annotate_radar_snapshot(payload)
        self.assertEqual(out, payload)
        self.assertNotIn("flow_accel", out)


if __name__ == "__main__":
    unittest.main()
