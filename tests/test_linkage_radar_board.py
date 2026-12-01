# -*- coding: utf-8 -*-
"""联动雷达决策板的纯函数、数据库读取与接口降级契约。"""
import sqlite3
from contextlib import closing
from unittest.mock import patch

import pytest
from fastapi import HTTPException

import linkage_radar_board as board
import stocks_api


def _snapshot(trade_date: str, items: dict[str, dict]) -> dict:
    return {"trade_date": trade_date, "items": items}


def test_classify_sectors_matches_boundaries_and_skips_incomplete_rows():
    snapshots = [
        _snapshot("2026-10-22", {
            "A": {"pct_chg": 0.8}, "B": {"pct_chg": 0.5},
            "C": {"pct_chg": 0.3}, "D": {"pct_chg": 0.0},
            "E": {"pct_chg": 0.0},
        }),
        _snapshot("2026-10-23", {
            "A": {"pct_chg": 0.0, "lifecycle": "mainline", "decision_state": "mainline"},
            "B": {"pct_chg": -0.5},
            "C": {"pct_chg": 1.0},
            "D": {"pct_chg": -0.1},
            "E": {"pct_chg": 0.1},
            "F": {"pct_chg": 3.0},
            "G": {"pct_chg": None},
        }),
    ]

    result = {row["sector"]: row for row in board.classify_sectors(snapshots)}

    assert result["A"]["bucket"] == "mainline"
    assert result["A"]["prev_pct"] == 0.8
    assert result["A"]["lifecycle"] == "mainline"
    assert result["B"]["bucket"] == "risk"
    assert result["C"]["bucket"] == "new_start"
    assert result["D"]["bucket"] == "weak"
    assert result["E"]["bucket"] == "flat"
    assert "F" not in result
    assert "G" not in result


def test_new_start_requires_excess_over_latest_pool_median():
    """C 类不能再按普涨日绝对涨幅灌票：今日涨幅必须比池中位数多 0.5pct。"""
    snapshots = [
        _snapshot("2026-10-22", {
            "启动未超额": {"pct_chg": 0.1},
            "启动超额": {"pct_chg": 0.1},
            "普涨样本": {"pct_chg": 0.0},
        }),
        _snapshot("2026-10-23", {
            "启动未超额": {"pct_chg": 1.2},
            "启动超额": {"pct_chg": 1.8},
            "普涨样本": {"pct_chg": 0.6},
            "中位锚一": {"pct_chg": 1.0},
            "中位锚二": {"pct_chg": 1.1},
        }),
    ]

    result = {
        row["sector"]: row
        for row in board.classify_sectors(snapshots)
    }

    assert result["启动未超额"]["bucket"] == "flat"
    assert result["启动未超额"]["excess_pct"] == 0.1
    assert result["启动超额"]["bucket"] == "new_start"
    assert result["启动超额"]["excess_pct"] == 0.7


def test_mainline_requires_overview_mainline_state_even_when_prior_window_is_strong():
    snapshots = [
        _snapshot("2026-10-22", {
            "总览主线": {"pct_chg": 1.2},
            "仅前强": {"pct_chg": 1.2},
        }),
        _snapshot("2026-10-23", {
            "总览主线": {"pct_chg": 1.0, "decision_state": "mainline"},
            "仅前强": {"pct_chg": 1.0, "decision_state": "watch"},
        }),
    ]

    result = {row["sector"]: row for row in board.classify_sectors(snapshots)}

    assert result["总览主线"]["bucket"] == "mainline"
    assert result["仅前强"]["bucket"] == "flat"


def test_overview_mainline_low_start_is_excluded_from_new_start():
    snapshots = [
        _snapshot("2026-10-22", {"低位总览主线": {"pct_chg": 0.1}}),
        _snapshot("2026-10-23", {
            "低位总览主线": {"pct_chg": 2.0, "decision_state": "mainline"},
            "中位锚一": {"pct_chg": 0.0},
            "中位锚二": {"pct_chg": 0.3},
            "中位锚三": {"pct_chg": 0.5},
        }),
    ]

    result = {row["sector"]: row for row in board.classify_sectors(snapshots)}

    assert result["低位总览主线"]["bucket"] == "flat"
    assert result["低位总览主线"]["bucket"] != "new_start"


def test_overview_mainline_without_today_pct_does_not_crash():
    snapshots = [
        _snapshot("2026-10-22", {"缺今日涨幅主线": {"pct_chg": 0.9}}),
        _snapshot("2026-10-23", {
            "缺今日涨幅主线": {"pct_chg": None, "decision_state": "mainline"},
        }),
    ]

    result = {row["sector"]: row for row in board.classify_sectors(snapshots)}

    assert result["缺今日涨幅主线"]["bucket"] == "flat"


def test_low_base_without_today_pct_does_not_crash():
    snapshots = [
        _snapshot("2026-10-22", {"缺今日低位": {"pct_chg": 0.1}}),
        _snapshot("2026-10-23", {
            "缺今日低位": {"pct_chg": None, "decision_state": "watch"},
        }),
    ]

    result = {row["sector"]: row for row in board.classify_sectors(snapshots)}

    assert result["缺今日低位"]["bucket"] == "flat"


def test_strong_non_mainline_without_today_pct_does_not_crash():
    snapshots = [
        _snapshot("2026-10-22", {"缺今日前强": {"pct_chg": 0.9}}),
        _snapshot("2026-10-23", {
            "缺今日前强": {"pct_chg": None, "decision_state": "watch"},
        }),
    ]

    result = {row["sector"]: row for row in board.classify_sectors(snapshots)}

    assert result["缺今日前强"]["bucket"] == "flat"


def test_pool_median_ignores_none_and_averages_even_samples():
    snapshots = [
        _snapshot("2026-10-23", {
            "甲": {"pct_chg": 1.0},
            "乙": {"pct_chg": None},
            "丙": {"pct_chg": -1.0},
            "丁": {"pct_chg": 3.0},
        }),
    ]

    assert board._pool_median(snapshots) == 1.0


def test_statistical_sectors_are_excluded_from_classification_and_pool_median():
    snapshots = [
        _snapshot("2026-10-22", {
            "大盘成长": {"pct_chg": 2.0},
            "红利": {"pct_chg": 2.0},
            "交易板块": {"pct_chg": 0.1},
            "中位锚": {"pct_chg": 0.4},
            "第二名": {"pct_chg": 0.5},
        }),
        _snapshot("2026-10-23", {
            "大盘成长": {"pct_chg": 2.0, "decision_state": "mainline"},
            "红利": {"pct_chg": -2.0},
            "交易板块": {"pct_chg": 2.0},
            "中位锚": {"pct_chg": 0.6},
            "第二名": {"pct_chg": 0.7},
        }),
    ]

    records = {row["sector"]: row for row in board.classify_sectors(snapshots)}

    assert "大盘成长" not in records
    assert "红利" not in records
    assert records["交易板块"]["bucket"] == "new_start"
    assert board._pool_median(snapshots) == 0.7


def test_classify_sectors_marks_dropped_sectors_and_only_alerts_prior_leaders():
    snapshots = [
        _snapshot("2026-10-22", {
            "前强掉池": {"pct_chg": 0.6},
            "普通掉池": {"pct_chg": 0.1},
        }),
        _snapshot("2026-10-23", {
            "今日新入池": {"pct_chg": 1.0},
        }),
    ]

    result = {row["sector"]: row for row in board.classify_sectors(snapshots)}

    assert result["前强掉池"]["bucket"] == "risk"
    assert result["前强掉池"]["dropped"] is True
    assert result["前强掉池"]["today_pct"] is None
    assert result["前强掉池"]["excess_pct"] is None
    assert result["普通掉池"]["bucket"] == "flat"
    assert result["普通掉池"]["dropped"] is True
    assert result["普通掉池"]["today_pct"] is None
    assert "今日新入池" not in result


def test_classify_sectors_does_not_alert_dropped_sector_without_yesterday_pct():
    snapshots = [
        _snapshot("2026-10-21", {"缺值掉池": {"pct_chg": 0.8}}),
        _snapshot("2026-10-22", {"缺值掉池": {"pct_chg": None}}),
        _snapshot("2026-10-23", {"在场板块": {"pct_chg": 1.0}}),
    ]

    result = {row["sector"]: row for row in board.classify_sectors(snapshots)}

    assert result["缺值掉池"]["dropped"] is True
    assert result["缺值掉池"]["prev_pct"] is None
    assert result["缺值掉池"]["bucket"] == "flat"


def test_classify_sectors_ignores_stale_exits_absent_since_before_yesterday():
    """终审拍板（2026-10-26）：只在窗口早期出现过、昨今都不在池的旧板块
    不产生任何信号——否则 risk 桶被并集灌爆、天天误报退潮。"""
    snapshots = [
        _snapshot("2026-10-16", {"一周前旧板块": {"pct_chg": 3.0}}),
        _snapshot("2026-10-22", {"在场板块": {"pct_chg": 1.0, "decision_state": "mainline"}}),
        _snapshot("2026-10-23", {"在场板块": {"pct_chg": 1.2, "decision_state": "mainline"}}),
    ]

    result = {row["sector"]: row for row in board.classify_sectors(snapshots)}

    assert "一周前旧板块" not in result  # 非新鲜退出：不进任何桶
    assert result["在场板块"]["bucket"] == "mainline"


def test_classify_sectors_risk_counts_only_fresh_exits_not_union_size():
    """唯一退潮信号 = 昨在今掉的前强：risk 应为 1，而不是并集规模。"""
    snapshots = [
        _snapshot("2026-10-21", {f"旧板块{i}": {"pct_chg": 2.0} for i in range(8)}),
        _snapshot("2026-10-22", {
            "新鲜掉池": {"pct_chg": 0.8},
            "主线": {"pct_chg": 1.5},
        }),
        _snapshot("2026-10-23", {"主线": {"pct_chg": 1.2}}),
    ]

    records = board.classify_sectors(snapshots)
    risk = [r for r in records if r["bucket"] == "risk"]

    assert len(risk) == 1
    assert risk[0]["sector"] == "新鲜掉池"


def test_annotate_pairs_uses_latest_fire_for_countdown_and_rejects_expired_fire():
    snapshots = [
        _snapshot("2026-10-20", {
            "leader": {"pct_chg": 2.0}, "fresh_follower": {"pct_chg": 0.0},
            "old_leader": {"pct_chg": 2.0}, "old_follower": {"pct_chg": 0.0},
        }),
        _snapshot("2026-10-21", {
            "leader": {"pct_chg": 0.2}, "fresh_follower": {"pct_chg": 0.1},
            "old_leader": {"pct_chg": -0.2}, "old_follower": {"pct_chg": 0.0},
        }),
        _snapshot("2026-10-22", {
            "leader": {"pct_chg": 1.8}, "fresh_follower": {"pct_chg": 0.5},
            "old_leader": {"pct_chg": 0.3}, "old_follower": {"pct_chg": 0.0},
        }),
    ]
    records = [
        {"sector": "fresh_follower", "bucket": "new_start"},
        {"sector": "old_follower", "bucket": "weak"},
    ]
    overview = {
        "pairs": [
            {"leader": "leader", "follower": "fresh_follower", "best_lag": 2,
             "corr": 0.8, "follow_prob": 0.7},
            {"leader": "old_leader", "follower": "old_follower", "best_lag": 1,
             "corr": 0.6, "follow_prob": 0.5},
        ],
    }

    with patch.object(board.sector_linkage, "get_linkage_overview", return_value=overview):
        pairs = board._annotate_pairs(records, snapshots)

    fresh, old = pairs
    assert fresh["leader_today_pct"] == 1.8
    assert fresh["leader_fired"] is True
    assert fresh["days_since_fire"] == 0
    assert fresh["countdown"] == 2
    assert fresh["follower_bucket"] == "new_start"
    assert old["leader_fired"] is False
    assert old["days_since_fire"] == 2
    assert old["countdown"] is None
    assert old["follower_bucket"] == "weak"


def test_board_caps_lists_but_keeps_full_counts_and_marks_mainline_picks(monkeypatch):
    monkeypatch.setattr(board, "_load_snapshots", lambda **kwargs: [
        _snapshot("2026-10-23", {"占位": {"pct_chg": 1.0}}),
    ])
    records = []
    for i in range(9):
        records.append({
            "sector": f"主线{i}", "early_pct": 2.0 - i / 10,
            "today_pct": 1.0, "prev_pct": 1.0, "bucket": "mainline",
            "lifecycle": "", "lifecycle_label": "", "decision_state": "",
            "decision_label": "",
        })
    records.extend([
        {"sector": "分歧", "early_pct": 1.0, "today_pct": -1.0, "prev_pct": 1.0,
         "bucket": "risk", "lifecycle": "", "lifecycle_label": "",
         "decision_state": "", "decision_label": ""},
        {"sector": "新启动", "early_pct": 0.1, "today_pct": 2.0, "prev_pct": 0.1,
         "bucket": "new_start", "lifecycle": "", "lifecycle_label": "",
         "decision_state": "", "decision_label": ""},
    ])
    monkeypatch.setattr(board, "classify_sectors", lambda snapshots: records)
    monkeypatch.setattr(board, "_annotate_pairs", lambda rows, snapshots, **kwargs: [])
    monkeypatch.setattr(board, "_latest_laggard_picks", lambda: {
        "pick_date": "2026-10-23",
        "archived": True,
        "picks": [
            {"symbol": "600001", "name": "甲", "sector": "主线0",
             "entry_close": 10.0, "note": "", "risk_level": ""},
            {"symbol": "600002", "name": "乙", "sector": "其他",
             "entry_close": 10.0, "note": "", "risk_level": ""},
        ],
    })
    board._cache.clear()

    view = board.get_linkage_radar_board()

    assert view["available"] is True
    assert len(view["mainline"]) == board.MAX_BUCKET_OUT
    assert view["counts"] == {
        "mainline": 9, "risk": 1, "new_start": 1, "weak": 0,
    }
    assert view["laggard_picks"]["picks"][0]["in_mainline"] is True
    assert view["laggard_picks"]["picks"][1]["in_mainline"] is False
    assert view["laggard_picks"]["archived"] is True
    assert view["pool_median_pct"] == 1.0


def test_board_builds_plan_stocks_with_mainline_priority_dedup_and_cap(monkeypatch):
    """明日计划票只取 A 类 + 已点火且尚有余量的跟随板块；主线优先、去重、上限12。"""

    def record(name: str, bucket: str = "mainline") -> dict:
        return {
            "sector": name, "early_pct": 1.0, "today_pct": 1.0, "prev_pct": 1.0,
            "bucket": bucket, "lifecycle": "", "lifecycle_label": "",
            "decision_state": "", "decision_label": "", "dropped": False,
        }

    records = [record(f"主线{i}") for i in range(1, 7)]
    records.extend([
        record("跟随一", "new_start"),
        record("跟随二", "new_start"),
        record("未点火跟随", "new_start"),
        record("倒计时零", "new_start"),
    ])
    latest_items = {
        "主线1": {"pct_chg": 1.0, "top_contributors": [
            {"code": "600001", "name": "主线一", "net_yi": 8},
            {"code": "600002", "name": "主线二", "net_yi": 4},
            {"code": "600003", "name": "主线三", "net_yi": 2},
        ]},
        "主线2": {"pct_chg": 1.0, "top_contributors": [
            {"code": "600004", "name": "主线四", "net_yi": 1},
        ]},
        "主线3": {"pct_chg": 1.0, "top_contributors": [
            {"code": "600005", "name": "主线五", "net_yi": 0.5},
        ]},
        "主线4": {"pct_chg": 1.0, "top_contributors": [
            {"code": "600006", "name": "主线六", "net_yi": 0.4},
        ]},
        "主线5": {"pct_chg": 1.0},
        "主线6": {"pct_chg": 1.0},
        "跟随一": {"pct_chg": 0.5, "top_contributors": [
            {"code": "600002", "name": "主线二", "net_yi": 9},
            {"code": "600007", "name": "跟随七", "net_yi": 7},
            {"code": "600008", "name": "跟随八", "net_yi": 6},
            {"code": "600009", "name": "跟随九", "net_yi": 5},
        ]},
        "跟随二": {"pct_chg": 0.5, "top_contributors": [
            {"code": "600010", "name": "跟随十", "net_yi": 4},
            {"code": "600011", "name": "跟随十一", "net_yi": 3},
            {"code": "600012", "name": "跟随十二", "net_yi": 2},
            {"code": "600013", "name": "跟随十三", "net_yi": 1},
        ]},
        "未点火跟随": {"pct_chg": 0.5, "top_contributors": [
            {"code": "600014", "name": "不该入选", "net_yi": 99},
        ]},
        "倒计时零": {"pct_chg": 0.5, "top_contributors": [
            {"code": "600015", "name": "也不该入选", "net_yi": 98},
        ]},
        "领涨甲": {"pct_chg": 2.0, "top_contributors": [
            {"code": "600016", "name": "领涨票不直接入计划", "net_yi": 100},
        ]},
    }
    pairs = [
        {"leader": "领涨甲", "follower": "跟随一", "leader_fired": True, "countdown": 2},
        {"leader": "领涨乙", "follower": "跟随二", "leader_fired": True, "countdown": 1},
        {"leader": "领涨丙", "follower": "未点火跟随", "leader_fired": False, "countdown": None},
        {"leader": "领涨丁", "follower": "倒计时零", "leader_fired": True, "countdown": 0},
        {"leader": "领涨戊", "follower": "池外跟随", "leader_fired": True, "countdown": 2},
    ]
    monkeypatch.setattr(board, "_load_snapshots", lambda **kwargs: [
        _snapshot("2026-10-23", latest_items),
    ])
    monkeypatch.setattr(board, "classify_sectors", lambda snapshots: records)
    monkeypatch.setattr(board, "_annotate_pairs", lambda rows, snapshots, **kwargs: pairs)
    monkeypatch.setattr(board, "_latest_laggard_picks", lambda: {
        "pick_date": "", "picks": [], "archived": True,
    })
    board._cache.clear()

    plan = board.get_linkage_radar_board()["plan_stocks"]
    codes = [stock["code"] for stock in plan]
    by_code = {stock["code"]: stock for stock in plan}

    assert len(plan) == 12
    assert codes[:6] == ["600001", "600002", "600003", "600004", "600005", "600006"]
    assert codes[6:] == ["600007", "600008", "600009", "600010", "600011", "600012"]
    assert len(codes) == len(set(codes))
    assert by_code["600002"]["source"] == "mainline"
    assert by_code["600002"]["net_yi"] == 4
    assert by_code["600007"]["source"] == "follower"
    assert by_code["600007"]["sector"] == "跟随一"
    assert "600013" not in by_code
    assert "600014" not in by_code
    assert "600015" not in by_code
    assert "600016" not in by_code


def test_plan_stocks_mainline_source_is_capped_to_display_top(monkeypatch):
    """F1（2026-10-26 复审）：计划票主线宇宙 = A 榜展示前 MAX_BUCKET_OUT。

    10 个 A 类板块时，第 9/10 弱的板块即使贡献前排净流入也不入计划票
    （页面不展示、盘中验证条也验不到的板块不该出票）。"""

    def record(name: str, early: float) -> dict:
        return {
            "sector": name, "early_pct": early, "today_pct": 1.0, "prev_pct": 1.0,
            "bucket": "mainline", "lifecycle": "", "lifecycle_label": "",
            "decision_state": "", "decision_label": "", "dropped": False,
        }

    records = [record(f"主线{i}", 3.0 - i * 0.5) for i in range(10)]  # 主线0最强…主线9最弱
    latest_items = {
        f"主线{i}": {
            "pct_chg": 1.0,
            "top_contributors": [{"code": f"90000{i}", "name": f"票{i}", "net_yi": 90 - i}],
        }
        for i in range(10)
    }
    monkeypatch.setattr(board, "_load_snapshots", lambda **kwargs: [
        _snapshot("2026-10-23", latest_items),
    ])
    monkeypatch.setattr(board, "classify_sectors", lambda snapshots: records)
    monkeypatch.setattr(board, "_annotate_pairs", lambda rows, snapshots, **kwargs: [])
    monkeypatch.setattr(board, "_latest_laggard_picks", lambda: {
        "pick_date": "", "picks": [], "archived": True,
    })
    board._cache.clear()

    view = board.get_linkage_radar_board()
    codes = [s["code"] for s in view["plan_stocks"]]

    assert len(view["mainline"]) == board.MAX_BUCKET_OUT == 8
    assert len(codes) == 8
    assert codes == [f"90000{i}" for i in range(8)]
    # A 榜第 9/10 名的板块即使贡献在场也不出票（验证条同宇宙，验不到即不列）
    assert "900008" not in codes
    assert "900009" not in codes
    assert all(s["sector"] != "主线8" and s["sector"] != "主线9" for s in view["plan_stocks"])


def test_plan_stocks_skips_dropped_mainline_records_defensively(monkeypatch):
    """DS 第8轮 #1：dropped 主线记录即便混进 mainline 桶也不得入计划票（防御性过滤）。"""

    def record(name: str, dropped: bool = False) -> dict:
        return {
            "sector": name, "early_pct": 1.0, "today_pct": 1.0, "prev_pct": 1.0,
            "bucket": "mainline", "lifecycle": "", "lifecycle_label": "",
            "decision_state": "", "decision_label": "", "dropped": dropped,
        }

    records = [record("存活主线"), record("掉池主线", dropped=True)]
    latest_items = {
        "存活主线": {"pct_chg": 1.0, "top_contributors": [
            {"code": "900100", "name": "存活票", "net_yi": 5},
        ]},
        "掉池主线": {"pct_chg": 1.0, "top_contributors": [
            {"code": "900101", "name": "不该入选", "net_yi": 99},
        ]},
    }
    monkeypatch.setattr(board, "_load_snapshots", lambda **kwargs: [
        _snapshot("2026-10-23", latest_items),
    ])
    monkeypatch.setattr(board, "classify_sectors", lambda snapshots: records)
    monkeypatch.setattr(board, "_annotate_pairs", lambda rows, snapshots, **kwargs: [])
    monkeypatch.setattr(board, "_latest_laggard_picks", lambda: {
        "pick_date": "", "picks": [], "archived": True,
    })
    board._cache.clear()

    plan = board.get_linkage_radar_board()["plan_stocks"]

    assert [s["code"] for s in plan] == ["900100"]
    assert all(s["sector"] != "掉池主线" for s in plan)


def test_latest_laggard_picks_reads_only_newest_pick_date(tmp_path, monkeypatch):
    path = tmp_path / "radar.db"

    def connect():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        return conn

    with closing(connect()) as conn:
        conn.executescript("""
            CREATE TABLE screeners (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
            CREATE TABLE screener_picks (
                id INTEGER PRIMARY KEY, screener_id INTEGER, pick_date TEXT,
                symbol TEXT, name TEXT, sector TEXT, entry_close REAL,
                note TEXT, risk_level TEXT
            );
            INSERT INTO screeners VALUES (21, '补涨·卡位轮动');
            INSERT INTO screener_picks VALUES
                (1, 21, '2026-10-22', '600001', '旧票', '旧板块', 9.0, '', '');
            INSERT INTO screener_picks VALUES
                (2, 21, '2026-10-23', '600002', '新票', '新板块', 10.0, '备注', '中');
        """)
    monkeypatch.setattr(board, "get_conn", connect)

    result = board._latest_laggard_picks()

    assert result["pick_date"] == "2026-10-23"
    assert result["picks"] == [{
        "symbol": "600002", "name": "新票", "sector": "新板块",
        "entry_close": 10.0, "note": "备注", "risk_level": "中",
    }]
    assert result["archived"] is False


def test_load_snapshots_pins_close_key_and_exclusive_cutoff(tmp_path, monkeypatch):
    path = tmp_path / "radar.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE sector_radar_history ("
        "trade_date TEXT, snapshot_key TEXT, status TEXT, payload TEXT)"
    )
    dates = [f"2026-10-{day:02d}" for day in (16, 19, 20, 21, 22, 23)]
    for index, trade_date in enumerate(dates):
        payload = f'{{"items":[{{"sector":"板块{index}","pct_chg":1.0}}]}}'
        conn.execute(
            "INSERT INTO sector_radar_history VALUES (?,'close','ready',?)",
            (trade_date, payload),
        )
        # Future intraday keys must never consume the six-session row cap.
        conn.execute(
            "INSERT INTO sector_radar_history VALUES (?,'intraday','ready',?)",
            (trade_date, payload),
        )
    conn.commit()
    conn.close()

    def connect():
        connection = sqlite3.connect(path)
        connection.row_factory = sqlite3.Row
        return connection

    monkeypatch.setattr(board, "get_conn", connect)

    latest = board._load_snapshots()
    replay = board._load_snapshots(before_date="2026-10-23")

    assert [snap["trade_date"] for snap in latest] == dates
    assert [snap["trade_date"] for snap in replay] == dates[:-1]
    assert [len(snap["items"]) for snap in latest] == [1] * len(dates)


def test_expected_trade_date_uses_backend_calendar_and_formats_iso(monkeypatch):
    calls = []

    def resolve(date_iso=None):
        calls.append(date_iso)
        return "20261023"

    monkeypatch.setattr(board.tushare_client, "resolve_calendar_trade_date", resolve)

    assert board._expected_trade_date() == "2026-10-23"
    assert calls == [None]


def test_latest_laggard_picks_exposes_archived_screener(tmp_path, monkeypatch):
    path = tmp_path / "radar.db"

    def connect():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        return conn

    with closing(connect()) as conn:
        conn.executescript("""
            CREATE TABLE screeners (
                id INTEGER PRIMARY KEY, name TEXT NOT NULL, archived INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE screener_picks (
                id INTEGER PRIMARY KEY, screener_id INTEGER, pick_date TEXT,
                symbol TEXT, name TEXT, sector TEXT, entry_close REAL,
                note TEXT, risk_level TEXT
            );
            INSERT INTO screeners VALUES (21, '补涨·卡位轮动', 1);
            INSERT INTO screener_picks VALUES
                (1, 21, '2026-09-15', '600001', '旧票', '旧板块', 9.0, '', '');
        """)
    monkeypatch.setattr(board, "get_conn", connect)

    result = board._latest_laggard_picks()

    assert result["pick_date"] == "2026-09-15"
    assert result["picks"][0]["name"] == "旧票"
    assert result["archived"] is True


def test_board_replays_latest_close_before_exclusive_cutoff_and_isolates_cache(monkeypatch):
    calls = []

    def load(*, before_date=None):
        calls.append(before_date)
        if before_date == "2026-10-24":
            return [_snapshot("2026-10-23", {"甲": {"pct_chg": 1.0}})]
        if before_date == "2026-10-23":
            return [_snapshot("2026-10-22", {"甲": {"pct_chg": 0.8}})]
        return [_snapshot("2026-10-23", {"甲": {"pct_chg": 1.0}})]

    monkeypatch.setattr(board, "_load_snapshots", load)
    monkeypatch.setattr(board, "_annotate_pairs", lambda rows, snapshots, **kwargs: [])
    monkeypatch.setattr(board, "_latest_laggard_picks", lambda: {
        "pick_date": "", "picks": [], "archived": True,
    })
    monkeypatch.setattr(board, "_expected_trade_date", lambda: "2026-10-24")
    board._cache.clear()

    latest = board.get_linkage_radar_board()
    replay = board.get_linkage_radar_board("2026-10-24")
    prior = board.get_linkage_radar_board("2026-10-23")
    cached_latest = board.get_linkage_radar_board()

    assert latest["as_of"] is False
    assert latest["as_of_date"] == ""
    assert latest["expected_trade_date"] == "2026-10-24"
    assert replay["trade_date"] == "2026-10-23"
    assert replay["as_of"] is True
    assert replay["as_of_date"] == "2026-10-24"
    assert prior["trade_date"] == "2026-10-22"
    assert cached_latest["trade_date"] == "2026-10-23"
    assert calls == [None, "2026-10-24", "2026-10-23", None]
    assert set(board._cache) == {
        "2026-10-23:latest",
        "2026-10-23:2026-10-24",
        "2026-10-22:2026-10-23",
    }


def test_board_unavailable_before_cutoff_keeps_requested_context(monkeypatch):
    monkeypatch.setattr(board, "_load_snapshots", lambda **kwargs: [])
    monkeypatch.setattr(board, "_expected_trade_date", lambda: "2026-10-24")
    board._cache.clear()

    result = board.get_linkage_radar_board("2026-10-24")

    assert result == {
        "available": False,
        "reason": "暂无雷达快照",
        "trade_date": "",
        "as_of": True,
        "as_of_date": "2026-10-24",
        "expected_trade_date": "2026-10-24",
    }


def test_replay_conduction_pairs_use_the_exclusive_cutoff(monkeypatch):
    monkeypatch.setattr(board, "_load_snapshots", lambda **kwargs: [
        _snapshot("2026-10-23", {"领涨": {"pct_chg": 2.0}, "跟随": {"pct_chg": 0.5}}),
    ])
    monkeypatch.setattr(board, "classify_sectors", lambda snapshots: [])
    monkeypatch.setattr(board, "_latest_laggard_picks", lambda: {
        "pick_date": "", "picks": [], "archived": True,
    })
    monkeypatch.setattr(board, "_expected_trade_date", lambda: "2026-10-24")
    load_calls = []

    def load_series(*, before_date=None):
        load_calls.append(before_date)
        return {"领涨": {"2026-10-23": 2.0}, "跟随": {"2026-10-23": 0.5}}, ["2026-10-23"]

    monkeypatch.setattr(board.sector_linkage, "load_sector_pct_series", load_series)
    monkeypatch.setattr(
        board.sector_linkage,
        "build_conduction_pairs",
        lambda series: [{
            "leader": "领涨", "follower": "跟随", "best_lag": 2,
            "corr": 0.8, "follow_prob": 0.7,
        }],
    )

    def latest_only(_trade_date):
        raise AssertionError("replay must not consume the latest conduction cache")

    monkeypatch.setattr(board.sector_linkage, "get_linkage_overview", latest_only)
    board._cache.clear()

    view = board.get_linkage_radar_board("2026-10-24")

    assert load_calls == ["2026-10-24"]
    assert view["transmission"][0]["follower_today_pct"] == 0.5


def test_current_day_missing_contributors_uses_fail_closed_ths_dde_fallback(monkeypatch):
    latest_items = {
        "主线": {"pct_chg": 1.0},
        "跟随": {"pct_chg": 0.5},
    }
    records = [
        {"sector": "主线", "early_pct": 1.0, "today_pct": 1.0, "prev_pct": 1.0,
         "bucket": "mainline", "lifecycle": "", "lifecycle_label": "",
         "decision_state": "", "decision_label": "", "dropped": False},
        {"sector": "跟随", "early_pct": 0.1, "today_pct": 0.5, "prev_pct": 0.1,
         "bucket": "new_start", "lifecycle": "", "lifecycle_label": "",
         "decision_state": "", "decision_label": "", "dropped": False},
    ]
    pairs = [{"leader": "领涨", "follower": "跟随", "leader_fired": True, "countdown": 2}]
    monkeypatch.setattr(board, "_load_snapshots", lambda **kwargs: [
        _snapshot("2026-10-23", latest_items),
    ])
    monkeypatch.setattr(board, "classify_sectors", lambda snapshots: records)
    monkeypatch.setattr(board, "_annotate_pairs", lambda rows, snapshots, **kwargs: pairs)
    monkeypatch.setattr(board, "_latest_laggard_picks", lambda: {
        "pick_date": "", "picks": [], "archived": True,
    })
    monkeypatch.setattr(board, "_expected_trade_date", lambda: "2026-10-23")
    monkeypatch.setattr(
        board.sector_linkage, "lookup_board_code_for_drilldown",
        lambda sector: {"主线": "BK0001", "跟随": "BK0002"}[sector],
    )
    monkeypatch.setattr(
        board.concept_overlay, "get_board_constituents",
        lambda board_code, trade_date: {
            "BK0001": ["600001", "600002"], "BK0002": ["600002", "600003"],
        }[board_code],
    )
    monkeypatch.setattr(
        board.watchlist_monitor, "_ths_mainnet_map",
        lambda today: {"600001": 100_000_000, "600002": 300_000_000, "600003": 200_000_000},
    )
    monkeypatch.setattr(
        board.tushare_client, "get_stock_name",
        lambda code: {"600001": "主线一", "600002": "重复票", "600003": "跟随票"}[code],
    )
    board._cache.clear()

    view = board.get_linkage_radar_board()
    plan = view["plan_stocks"]

    assert [(stock["code"], stock["source"], stock["fund_source"]) for stock in plan] == [
        ("600002", "mainline", "ths_dde"),
        ("600001", "mainline", "ths_dde"),
        ("600003", "follower", "ths_dde"),
    ]
    assert [stock["name"] for stock in plan] == ["重复票", "主线一", "跟随票"]
    assert [stock["net_yi"] for stock in plan] == [3.0, 1.0, 2.0]


@pytest.mark.parametrize("failed_source", ["ths", "mapping", "constituents", "name"])
def test_ths_dde_fallback_fails_closed_when_any_source_is_missing(monkeypatch, failed_source):
    monkeypatch.setattr(
        board.sector_linkage, "lookup_board_code_for_drilldown",
        lambda sector: None if failed_source == "mapping" else "BK0001",
    )
    monkeypatch.setattr(
        board.concept_overlay, "get_board_constituents",
        lambda board_code, trade_date: [] if failed_source == "constituents" else ["600001"],
    )
    monkeypatch.setattr(
        board.watchlist_monitor, "_ths_mainnet_map",
        lambda today: None if failed_source == "ths" else {"600001": 100_000_000},
    )
    monkeypatch.setattr(
        board.tushare_client, "get_stock_name",
        lambda code: "" if failed_source == "name" else "计划票",
    )
    snapshots = [_snapshot("2026-10-23", {"主线": {"pct_chg": 1.0}})]

    result = board._build_plan_stocks(
        ["主线"], snapshots, [], allow_current_day_fallback=True
    )

    assert result == []


def test_ths_dde_fallback_keeps_only_positive_main_net(monkeypatch):
    monkeypatch.setattr(
        board.sector_linkage, "lookup_board_code_for_drilldown", lambda sector: "BK0001"
    )
    monkeypatch.setattr(
        board.concept_overlay, "get_board_constituents",
        lambda board_code, trade_date: ["600001", "600002", "600003"],
    )
    monkeypatch.setattr(
        board.watchlist_monitor, "_ths_mainnet_map",
        lambda today: {"600001": 200_000_000, "600002": -100_000_000, "600003": 0},
    )
    monkeypatch.setattr(
        board.tushare_client, "get_stock_name",
        lambda code: {"600001": "净流入", "600002": "净流出", "600003": "持平"}[code],
    )
    snapshots = [_snapshot("2026-10-23", {"主线": {"pct_chg": 1.0}})]

    result = board._build_plan_stocks(
        ["主线"], snapshots, [], allow_current_day_fallback=True
    )

    assert [stock["code"] for stock in result] == ["600001"]
    assert [stock["net_yi"] for stock in result] == [2.0]

    monkeypatch.setattr(
        board.watchlist_monitor, "_ths_mainnet_map",
        lambda today: {"600001": -200_000_000, "600002": -100_000_000, "600003": 0},
    )
    assert board._build_plan_stocks(
        ["主线"], snapshots, [], allow_current_day_fallback=True
    ) == []


def test_ths_dde_fallback_fails_closed_and_never_runs_for_replay(monkeypatch):
    latest_items = {"主线": {"pct_chg": 1.0}}
    records = [{
        "sector": "主线", "early_pct": 1.0, "today_pct": 1.0, "prev_pct": 1.0,
        "bucket": "mainline", "lifecycle": "", "lifecycle_label": "",
        "decision_state": "", "decision_label": "", "dropped": False,
    }]
    monkeypatch.setattr(board, "_load_snapshots", lambda **kwargs: [
        _snapshot("2026-10-23", latest_items),
    ])
    monkeypatch.setattr(board, "classify_sectors", lambda snapshots: records)
    monkeypatch.setattr(board, "_annotate_pairs", lambda rows, snapshots, **kwargs: [])
    monkeypatch.setattr(board, "_latest_laggard_picks", lambda: {
        "pick_date": "", "picks": [], "archived": True,
    })
    monkeypatch.setattr(board, "_expected_trade_date", lambda: "2026-10-23")
    fallback_calls = []
    monkeypatch.setattr(
        board.watchlist_monitor, "_ths_mainnet_map",
        lambda today: fallback_calls.append(today) or None,
    )
    board._cache.clear()

    current = board.get_linkage_radar_board()
    replay = board.get_linkage_radar_board("2026-10-24")

    assert current["plan_stocks"] == []
    assert fallback_calls == ["2026-10-23"]
    assert replay["plan_stocks"] == []
    assert fallback_calls == ["2026-10-23"]


def test_radar_api_passes_date_and_converts_failures_to_500(monkeypatch):
    calls = []
    monkeypatch.setattr(
        stocks_api.linkage_radar_board, "get_linkage_radar_board",
        lambda date: calls.append(date) or {"available": True},
    )
    assert stocks_api.market_linkage_radar_board("2026-10-23") == {"available": True}
    assert calls == ["2026-10-23"]

    def boom(_date):
        raise RuntimeError("db unavailable")

    monkeypatch.setattr(stocks_api.linkage_radar_board, "get_linkage_radar_board", boom)
    with pytest.raises(HTTPException) as exc:
        stocks_api.market_linkage_radar_board(None)
    assert exc.value.status_code == 500
    assert exc.value.detail == "获取联动雷达决策板失败，请稍后重试"
