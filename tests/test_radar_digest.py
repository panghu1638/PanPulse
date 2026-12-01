import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import tushare_client as tc


def item(sector, *, cluster="", pct=1.0, five=10.0, today=2.0, up_ratio=70.0, score=80):
    return {
        "sector": sector,
        "board_code": sector,
        "board_name": sector,
        "cluster": cluster,
        "pct_chg": pct,
        "amount_yi": 100.0,
        "today_net_yi": today,
        "five_day_net_yi": five,
        "up_ratio": up_ratio,
        "up": 7,
        "down": 2,
        "flat": 1,
        "score": score,
        "state_label": "持续流入",
        "lifecycle_label": "加强",
        "leading_subsector": None,
    }


class RadarDigestTests(unittest.TestCase):
    def test_digest_uses_radar_risks_and_keeps_quality_metadata(self):
        snapshot = {
            "schema_version": tc.market_sources._SNAPSHOT_SCHEMA_VERSION,
            "status": "ready",
            "status_label": "板块雷达正常",
            "trade_date": "2026-08-07",
            "generated_at": "2026-08-08T01:43:15+08:00",
            "detail": "固定板块38/38，动态发现37个",
            "coverage": 97.9,
            "confidence": "high",
            "snapshot_age_seconds": 120,
            "items": [
                item("主线A", cluster="科技"),
                item("当日跌幅", cluster="金融", pct=-4.0, five=12.0),
                item("风险A", cluster="金融", pct=-2.0, five=-20.0),
            ],
            "radar": {
                "mainlines": [item("主线A", cluster="科技")],
                "new_entries": [],
                "risks": [item("风险A", cluster="金融", pct=-2.0, five=-20.0)],
            },
        }

        with patch.object(tc.market_sources, "_read_sector_snapshots", return_value=[
            {"payload": snapshot},
        ]):
            strong, weak, source, digest = tc._radar_mainline_industries(
                "2026-08-07", include_digest=True,
            )

        self.assertEqual(source, "radar")
        self.assertEqual([row["name"] for row in strong], ["主线A"])
        self.assertEqual([row["name"] for row in weak], ["风险A"])
        self.assertNotIn("当日跌幅", [row["name"] for row in weak])
        self.assertEqual(digest["status"], "ready")
        self.assertEqual(digest["coverage"], 97.9)
        self.assertIsNotNone(digest["snapshot_age_seconds"])

    def test_digest_recomputes_snapshot_age_from_generated_at(self):
        snapshot = {
            "status": "ready",
            "generated_at": "2026-10-23T14:51:43+08:00",
            "items": [item("主线A")],
            "radar": {"mainlines": [item("主线A")], "new_entries": [], "risks": []},
        }

        original_age = tc.market_sources._snapshot_age_seconds
        with patch.object(
            tc.market_sources,
            "_snapshot_age_seconds",
            side_effect=lambda value, now=None: original_age(
                value,
                now=now or datetime.fromisoformat("2026-10-24T02:36:00+08:00"),
            ),
        ):
            digest = tc._build_radar_digest(snapshot, "radar")

        self.assertTrue(40000 < digest["snapshot_age_seconds"] < 44000)

        missing_time = {**snapshot, "generated_at": None}
        self.assertIsNone(tc._build_radar_digest(missing_time, "radar")["snapshot_age_seconds"])

    def test_digest_limits_related_items_per_cluster(self):
        snapshot = {
            "status": "ready",
            "status_label": "板块雷达正常",
            "trade_date": "2026-08-07",
            "generated_at": "2026-08-08T01:43:15+08:00",
            "items": [
                item("A", cluster="科技", score=90),
                item("B", cluster="科技", score=89),
                item("C", cluster="科技", score=88),
                item("D", cluster="金融", score=87),
            ],
            "radar": {
                "mainlines": [
                    item("A", cluster="科技", score=90),
                    item("B", cluster="科技", score=89),
                    item("C", cluster="科技", score=88),
                    item("D", cluster="金融", score=87),
                ],
                "new_entries": [],
                "risks": [],
            },
        }

        digest = tc._build_radar_digest(snapshot, "radar", limit=10)

        names = [row["name"] for row in digest["mainlines"]]
        self.assertEqual(names, ["A", "B", "D"])


    def test_risk_lane_wins_when_a_sector_is_in_multiple_legacy_lanes(self):
        shared = item("重叠方向", cluster="科技", pct=-1.0, five=-5.0)
        snapshot = {
            "status": "ready",
            "items": [shared],
            "radar": {
                "mainlines": [shared],
                "new_entries": [],
                "risks": [shared],
            },
        }

        digest = tc._build_radar_digest(snapshot, "radar")

        self.assertEqual([row["name"] for row in digest["risks"]], ["重叠方向"])
        self.assertEqual(digest["mainlines"], [])

    def test_item_fallback_is_marked_partial(self):
        snapshot = {
            "status": "ready",
            "items": [item("资金三确认", pct=2.0, five=12.0, up_ratio=80.0)],
            "radar": {"mainlines": [], "new_entries": [], "risks": []},
        }

        digest = tc._build_radar_digest(snapshot, "items")

        self.assertEqual(digest["status"], "partial")
        self.assertEqual(digest["status_label"], "主线分类待确认")


def _digest_entry(name: str, score: float = 88.0) -> dict:
    return {
        "name": name,
        "sector": name,
        "board_code": name,
        "pct_chg": 2.0,
        "amount_yi": 100.0,
        "today_net_yi": 3.0,
        "five_day_net_yi": 12.0,
        "up_ratio": 70.0,
        "state_label": "持续流入",
        "score": score,
        "member_count": 1,
    }


class AlignOverviewVerdictTests(unittest.TestCase):
    """判词降级路由（tushare_client._align_overview_with_verdicts）：

    共振确认留主线；回流/吸收降观察；撤退/兑现降「兑现·撤退」——与作战条
    buildCanonicalRadarGroups 组别同口径，撤退票不得混进回流观察组。
    """

    def test_demoted_mainlines_route_by_verdict_state(self):
        import decision_engine as de

        result = {
            "radar_digest": {
                "mainlines": [
                    _digest_entry("共振家族"),
                    _digest_entry("回流家族"),
                    _digest_entry("撤退家族"),
                    _digest_entry("兑现家族"),
                    _digest_entry("无判词家族"),
                ],
                "watch": [_digest_entry("原观察")],
                "risks": [],
            },
        }
        verdict_map = {
            "共振家族": {
                "state": "mainline", "state_label": "共振确认",
                "pct_chg": 3.0, "five_day_net_yi": 20.0,
                "member_count": 2, "members": ["A", "B"],
            },
            "回流家族": {"state": "reflow", "state_label": "轮动强势"},
            "撤退家族": {"state": "retreat", "state_label": "主动撤退"},
            "兑现家族": {"state": "distribution", "state_label": "冲高兑现"},
        }

        with patch.object(de, "get_family_verdict_map", return_value=verdict_map):
            tc._align_overview_with_verdicts("2026-09-04", result)

        digest = result["radar_digest"]
        self.assertEqual([row["name"] for row in digest["mainlines"]], ["共振家族"])
        # 回流判词与无判词条目降观察组；无判词必须显式标注，不得顶雷达原文案
        self.assertEqual(
            [row["name"] for row in digest["watch"]],
            ["回流家族", "无判词家族", "原观察"],
        )
        self.assertEqual(digest["watch"][0]["state_label"], "轮动强势")
        self.assertEqual(digest["watch"][1]["state_label"], "未获判词确认")
        # 撤退/兑现判词条目进风险组，观察与风险两组互不串味
        self.assertEqual(
            [(row["name"], row["state_label"]) for row in digest["risks"]],
            [("撤退家族", "主动撤退"), ("兑现家族", "冲高兑现")],
        )
        self.assertEqual(
            [family["name"] for family in result["confirmed_mainlines"]],
            ["共振家族"],
        )

    def test_empty_verdict_map_keeps_radar_groups(self):
        import decision_engine as de

        digest = {
            "mainlines": [_digest_entry("结构主线")],
            "watch": [],
            "risks": [],
        }
        result = {"radar_digest": dict(digest, mainlines=list(digest["mainlines"]))}

        with patch.object(de, "get_family_verdict_map", return_value={}):
            tc._align_overview_with_verdicts("2026-09-04", result)

        self.assertEqual(
            [row["name"] for row in result["radar_digest"]["mainlines"]],
            ["结构主线"],
        )
        self.assertNotIn("confirmed_mainlines", result)

    def test_strong_industries_align_with_confirmed_mainlines(self):
        import decision_engine as de

        def industry(name: str) -> dict:
            return {
                **_digest_entry(name),
                "decision_label": "主线确认",
                "lifecycle_label": "加强",
            }

        result = {
            "radar_digest": {"mainlines": [], "watch": [], "risks": []},
            "strong_industries": [industry(f"家族{i}") for i in range(6)],
            "weak_industries": [],
        }
        verdict_map = {
            f"家族{i}": {"state": "reflow", "state_label": "轮动强势"}
            for i in range(6)
        }

        with patch.object(de, "get_family_verdict_map", return_value=verdict_map):
            tc._align_overview_with_verdicts("2026-10-23", result)

        labels = [row["decision_label"] for row in result["strong_industries"]]
        self.assertEqual(labels.count("主线确认"), len(result["confirmed_mainlines"]))
        self.assertEqual(labels, ["轮动强势"] * 6)
        self.assertEqual([row["lifecycle_label"] for row in result["strong_industries"]], ["加强"] * 6)

    def test_strong_industries_keep_one_confirmed_family(self):
        import decision_engine as de

        def industry(name: str) -> dict:
            return {**_digest_entry(name), "decision_label": "主线确认"}

        result = {
            "radar_digest": {"mainlines": [], "watch": [], "risks": []},
            "strong_industries": [industry("确认家族"), industry("回流家族")],
            "weak_industries": [],
        }
        verdict_map = {
            "确认家族": {"state": "mainline", "state_label": "共振确认"},
            "回流家族": {"state": "reflow", "state_label": "轮动强势"},
        }

        with patch.object(de, "get_family_verdict_map", return_value=verdict_map):
            tc._align_overview_with_verdicts("2026-10-23", result)

        labels = [row["decision_label"] for row in result["strong_industries"]]
        self.assertEqual(labels.count("主线确认"), len(result["confirmed_mainlines"]))
        self.assertEqual(labels, ["主线确认", "轮动强势"])

    def test_strong_industries_normalize_stale_mainline_label_without_raise(self):
        import decision_engine as de

        def industry(name: str) -> dict:
            return {**_digest_entry(name), "decision_label": "主线确认"}

        result = {
            "radar_digest": {"mainlines": [], "watch": [], "risks": []},
            "strong_industries": [industry("家族A")],
            "weak_industries": [],
        }
        verdict_map = {"家族A": {"state": "reflow"}}

        with patch.object(de, "get_family_verdict_map", return_value=verdict_map):
            tc._align_overview_with_verdicts("2026-10-23", result)

        self.assertEqual(
            [row["decision_label"] for row in result["strong_industries"]],
            ["未获判词确认"],
        )
        self.assertEqual(
            [row["state_label"] for row in result["strong_industries"]],
            ["未获判词确认"],
        )


if __name__ == "__main__":
    unittest.main()
