# -*- coding: utf-8 -*-
"""板块对照缺源披露契约（2026-10-03 复查驱动）。

复查结论（10/2-10/3 两天实测 + 代码史）：EM 板块池断供与休市无关——同花顺
兜底正是 2026-09-30（交易日）断供时加的，「行情可见但板块对照缺失」在交易
日同样发生。行级要区分「板块缺源」与「无板块对照」，数据侧必须披露板块源
状态：
- board_index 在 EM 拉取失败时记 em_down 旗（THS 兜底接住的降级态也要记——
  90/881 部分覆盖对多数行等于缺源）；
- _build_snapshot 读旗标把 "board_index" 追加进 source_gaps（前端状态条已有
  该披露通道，行级据此显示「板块缺源」）；
- board 双源全挂（board_pct_map raise）不得打掉整页快照——行情端点活着
  （quotes 与板块池不同源），板块列降级，快照主体照常出。
"""
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import watchlist_monitor as wm


def _wire_db(monkeypatch, tmp_path):
    db = tmp_path / "watch.db"

    def fake_get_conn():
        conn = sqlite3.connect(db)
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr(wm, "get_conn", fake_get_conn)


def _seed_watch_row(tmp_path, code="600519"):
    conn = sqlite3.connect(tmp_path / "watch.db")
    wm._ensure_table(conn)
    conn.execute(
        "INSERT INTO watchlist_stocks (code, name, industry, added_at) "
        "VALUES (?, ?, ?, ?)",
        (code, "贵州茅台", "白酒", "2026-10-03T09:00:00"),
    )
    conn.commit()
    conn.close()


def _seed_sector_snapshots(tmp_path):
    """同花顺兜底源：上一交易日的 881 行业快照（此处两条足矣）。"""
    conn = sqlite3.connect(tmp_path / "watch.db")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS sector_snapshots ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT, trade_date TEXT NOT NULL, "
        " sector_name TEXT NOT NULL, pct_chg REAL, main_net_inflow REAL)"
    )
    conn.executemany(
        "INSERT INTO sector_snapshots (trade_date, sector_name, pct_chg, main_net_inflow)"
        " VALUES (?, ?, ?, ?)",
        [
            ("2026-09-30", "白酒", -2.0, -1.5e8),
            ("2026-09-30", "半导体", 1.0, 2.0e8),
        ],
    )
    conn.commit()
    conn.close()


def _stub_snapshot_sources(monkeypatch, *, board_map):
    """快照构建的行情/盘口/资金流三路打桩（板块对照按用例注入）。"""
    monkeypatch.setattr(
        wm, "_batch_quotes",
        lambda codes: {
            "600519": {
                "f2": 1258.0, "f3": -1.16, "f6": 3.1e9, "f10": 1.2, "f12": "600519",
                "f14": "贵州茅台", "f15": 1271.0, "f21": 1.6e12, "f11": -0.05,
                "f62": -116319232.0, "f100": "白酒Ⅱ", "f184": -3.52,
            },
        },
    )
    if isinstance(board_map, Exception):
        def blow_up():
            raise board_map
        monkeypatch.setattr(wm, "board_index", blow_up)
    else:
        monkeypatch.setattr(
            wm, "board_index",
            lambda: {name: {"code": "", "pct": pct, "fund_yi": None}
                     for name, pct in board_map.items()})
    # board_code 成分反查打桩：空 map 让 _fill_board_codes 静默跳过
    monkeypatch.setattr(wm, "_fill_board_codes", lambda watch: watch)
    monkeypatch.setattr(wm.emhttp, "get_json_first_ok", lambda urls, **kw: {"data": {}})
    monkeypatch.setattr(
        wm, "flow_history",
        lambda code: [{"date": "2026-09-30", "main_net": -1.0e8}],
    )
    wm._snapshot_cache["at"] = 0.0
    wm._snapshot_cache["payload"] = None


def _fresh_boards_cache(**over):
    cache = {"at": 0.0, "index": None, "em_down": False}
    cache.update(over)
    return cache


# ---------------------------------------------------------------- em_down 旗标


def test_board_index_marks_em_down_when_fetch_fails(monkeypatch, tmp_path):
    """板块双源（bkzj 主源+push2 兜底）拉取失败 → em_down 旗为 True（THS
    兜底接住也要记：部分覆盖对失配行等于缺源，状态必须可披露）。

    2026-10-08 主源倒置：本测试语义升级为「bkzj+push2 双挂」——两源桩全炸，
    THS 接住且旗照记。"""
    import tushare_client as tc

    _wire_db(monkeypatch, tmp_path)
    _seed_sector_snapshots(tmp_path)
    monkeypatch.setattr(wm, "_boards_cache", _fresh_boards_cache())

    def em_down_rows(kind, **kw):
        raise RuntimeError("东财板块池断供")

    monkeypatch.setattr(
        wm, "_bkzj_board_rows",
        lambda kind: (_ for _ in ()).throw(RuntimeError("bkzj 断供")))
    monkeypatch.setattr(tc, "_eastmoney_board_rows", em_down_rows)
    idx = wm.board_index()
    assert wm._boards_cache["em_down"] is True
    assert len(idx) > 0, "THS 兜底仍要出数据（降级不等于空）"


def test_board_index_em_ok_clears_flag(monkeypatch, tmp_path):
    """主源健康 → 旗为 False（恢复后 source_gaps 自动摘除，自愈）。

    2026-10-08 倒置后主源=bkzj：bkzj 活着即旗 False，push2 挂不挂无所谓。"""
    import tushare_client as tc

    _wire_db(monkeypatch, tmp_path)
    monkeypatch.setattr(wm, "_boards_cache", _fresh_boards_cache())
    monkeypatch.setattr(
        wm, "_bkzj_board_rows",
        lambda kind: [{"name": "白酒", "code": "BK0477", "pct_chg": -2.0, "fund_yi": None}],
    )
    monkeypatch.setattr(
        tc, "_eastmoney_board_rows",
        lambda kind, **kw: (_ for _ in ()).throw(RuntimeError("push2 仍断供（不影响主源健康）")),
    )
    wm.board_index()
    assert wm._boards_cache["em_down"] is False


# ---------------------------------------------------------------- 快照披露


def test_snapshot_discloses_board_gap_when_em_down(monkeypatch, tmp_path):
    """em_down → source_gaps 含 board_index；THS 兜底命中的行照常出对照值
    （部分覆盖：命中的显示，失配的行级显示缺源）。"""
    _wire_db(monkeypatch, tmp_path)
    _seed_watch_row(tmp_path)
    _stub_snapshot_sources(monkeypatch, board_map={"白酒": -5.0})
    monkeypatch.setattr(
        wm, "_boards_cache", _fresh_boards_cache(em_down=True))

    payload = wm._build_snapshot()

    assert "board_index" in payload["source_gaps"]
    row = payload["stocks"][0]
    assert row["board_pct"] == -5.0, "兜底命中的对照值照常出，缺口不冒充无数据"


def test_snapshot_no_board_gap_when_healthy(monkeypatch, tmp_path):
    """EM 健康 → 不披露 board_index（正常态不多嘴）。"""
    _wire_db(monkeypatch, tmp_path)
    _seed_watch_row(tmp_path)
    _stub_snapshot_sources(monkeypatch, board_map={"白酒": -5.0})
    monkeypatch.setattr(wm, "_boards_cache", _fresh_boards_cache(em_down=False))

    payload = wm._build_snapshot()
    assert "board_index" not in payload["source_gaps"]


def test_snapshot_survives_total_board_failure(monkeypatch, tmp_path):
    """board 双源全挂（board_pct_map raise）不得打掉整页快照：行情端点活着，
    板块列降级为缺源（source_gaps 披露），快照主体照常出。"""
    _wire_db(monkeypatch, tmp_path)
    _seed_watch_row(tmp_path)
    _stub_snapshot_sources(
        monkeypatch, board_map=RuntimeError("board_pct_map 两路均失败"))
    monkeypatch.setattr(
        wm, "_boards_cache", _fresh_boards_cache(em_down=True))

    payload = wm._build_snapshot()

    assert payload["stocks"], "快照主体必须活着（行情与板块池不同源）"
    row = payload["stocks"][0]
    assert row["price"] == 1258.0 and row["board_pct"] is None
    assert "board_index" in payload["source_gaps"]
