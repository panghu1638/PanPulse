"""自动题材雷达：候选发现、确认入档与生命周期合并。"""
from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from unittest import mock


def _series():
    dates = [f"2026-10-{i:02d}" for i in range(1, 10)]
    return {
        "银行": {d: (4.2 if d == dates[-1] else 0.2) for d in dates},
        "种植业": {"2026-10-08": 1.2, "2026-10-09": 5.84},
        "粮食概念": {"2026-10-09": 3.96},
        "液冷服务器": {d: (0.2 if i < 8 else 3.2) for i, d in enumerate(dates, 1)},
    }, dates


class ThemeCandidateTests(unittest.TestCase):
    def test_candidates_group_new_surging_sectors_and_exclude_watched(self):
        import sector_linkage as sl

        series, dates = _series()
        watched = [{
            "name": "液冷观察",
            "trigger": "old",
            "since": "2026-10-07",
            "proxies": ["液冷服务器"],
        }]
        result = sl.build_theme_candidates(series, dates, watched)
        self.assertEqual(len(result["candidates"]), 1)
        candidate = result["candidates"][0]
        self.assertEqual(candidate["name"], "种植业题材")
        self.assertEqual(candidate["proxies"], ["种植业", "粮食概念"])
        self.assertEqual(candidate["since"], "2026-10-08")
        self.assertEqual(candidate["top_pct"], 5.84)
        self.assertEqual(candidate["days_in_window"], 1)
        self.assertIn("集体异动", candidate["trigger"])
        self.assertEqual(candidate["status"], "candidate")

    def test_build_theme_watch_accepts_registry_specs_and_marks_source(self):
        import sector_linkage as sl

        series, dates = _series()
        specs = [
            {"name": "粮食安全", "trigger": "auto", "since": "2026-10-08",
             "proxies": ["种植业", "粮食概念"], "source": "auto"},
        ]
        result = sl.build_theme_watch(series, dates, specs)
        self.assertEqual(result["themes"][0]["source"], "auto")
        self.assertEqual(result["themes"][0]["status"], "active")


class ThemeRegistryTests(unittest.TestCase):
    def _patch_conn(self, module, path):
        def connect():
            conn = sqlite3.connect(path)
            conn.row_factory = sqlite3.Row
            return conn

        return mock.patch.object(module, "get_conn", side_effect=connect)

    def test_confirm_is_idempotent_and_lists_auto_theme(self):
        import theme_watch_registry as registry

        fd, path = tempfile.mkstemp(suffix=".sqlite3")
        os.close(fd)
        self.addCleanup(os.unlink, path)
        candidate = {
            "name": "种植业题材",
            "trigger": "种植业/粮食概念 2026-10-09 集体异动",
            "since": "2026-10-08",
            "proxies": ["种植业", "粮食概念"],
            "status": "candidate",
        }
        with self._patch_conn(registry, path):
            first = registry.confirm_theme_candidate(candidate)
            second = registry.confirm_theme_candidate(candidate)
            rows = registry.list_theme_watches()
        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "种植业题材")
        self.assertEqual(rows[0]["source"], "auto")
        self.assertEqual(rows[0]["proxies"], ["种植业", "粮食概念"])

    def test_confirm_rejects_empty_or_invalid_payload(self):
        import theme_watch_registry as registry

        fd, path = tempfile.mkstemp(suffix=".sqlite3")
        os.close(fd)
        self.addCleanup(os.unlink, path)
        with self._patch_conn(registry, path), self.assertRaises(ValueError):
            registry.confirm_theme_candidate({"name": "", "proxies": []})


    def test_confirm_with_horizon_roundtrip(self):
        """horizon（叙事兑现时点）随确认入档、随列表读出（预期型题材元信息）。"""
        import theme_watch_registry as registry

        fd, path_ = tempfile.mkstemp(suffix=".sqlite3")
        os.close(fd)
        self.addCleanup(os.unlink, path_)
        candidate = {
            "name": "氮肥预期",
            "trigger": "播客先行登记，板块未异动",
            "since": "2026-10-11",
            "proxies": ["化肥"],
            "horizon": "实体传导2027H1",
        }
        with self._patch_conn(registry, path_):
            registry.confirm_theme_candidate(candidate)
            rows = registry.list_theme_watches()
        self.assertEqual(rows[0]["horizon"], "实体传导2027H1")

    def test_confirm_rejects_overlong_horizon(self):
        """horizon 超 60 字符拒绝（防把长篇叙事塞进标签位）。"""
        import theme_watch_registry as registry

        fd, path_ = tempfile.mkstemp(suffix=".sqlite3")
        os.close(fd)
        self.addCleanup(os.unlink, path_)
        candidate = {
            "name": "x", "trigger": "t", "since": "2026-10-11",
            "proxies": ["化肥"], "horizon": "长" * 61,
        }
        with self._patch_conn(registry, path_), self.assertRaises(ValueError):
            registry.confirm_theme_candidate(candidate)

    def test_legacy_table_without_horizon_column_migrates(self):
        """老库无 horizon 列：ensure 时自动迁移，list 正常返回空 horizon。"""
        import theme_watch_registry as registry

        fd, path_ = tempfile.mkstemp(suffix=".sqlite3")
        os.close(fd)
        self.addCleanup(os.unlink, path_)
        conn = sqlite3.connect(path_)
        conn.execute(
            """CREATE TABLE theme_watch_registry (
                name TEXT PRIMARY KEY, trigger TEXT NOT NULL, since TEXT NOT NULL,
                proxies TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'auto',
                created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
            )"""
        )
        conn.execute(
            "INSERT INTO theme_watch_registry (name, trigger, since, proxies, source) "
            "VALUES ('老题材', 't', '2026-10-08', '[]', 'auto')"
        )
        conn.commit()
        conn.close()
        with self._patch_conn(registry, path_):
            rows = registry.list_theme_watches()
        self.assertEqual(rows[0]["name"], "老题材")
        self.assertEqual(rows[0]["horizon"], "")

    def test_confirm_api_is_registered(self):
        import stocks_api

        paths = {route.path for route in stocks_api.router.routes}
        self.assertIn("/market/sector-linkage-theme-candidates/confirm", paths)


if __name__ == "__main__":
    unittest.main()
