# -*- coding: utf-8 -*-
"""bkzj 升主源契约（2026-10-08 12:53 拍板）。

实测依据：data.eastmoney getbkzj f3/f62 双请求各 ~0.25s、fund 覆盖
496/496，且不受 push2 家族的 TLS 指纹封锁——push2 clist 在断供期反而
是慢路径（两 kind 各 12s 超时才失败）。主源倒置：
- bkzj（主源）：f3+f62 双请求按 f12 合并 → {name, pct, fund_yi}
- push2 clist（兜底）：bkzj 挂才走（保留原 _eastmoney_board_rows）
- THS 隔档（保底）：双挂时最后防线
em_down 旗语义不变：bkzj 成功=主源健康=False；push2 兜底/THS 保底=True。
"""
import sys
import sqlite3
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


def _fresh_boards_cache(**over):
    cache = {"at": 0.0, "index": None, "em_down": False}
    cache.update(over)
    return cache


# ---------------------------------------------------------------- f62 合并


def test_bkzj_board_rows_merges_f3_and_f62(monkeypatch):
    """主源拉取：f3（涨跌幅）+ f62（主力净额）双请求按 f12 合并。"""
    captured = {"urls": []}

    def fake_get_json(url, *, params=None, **kw):
        captured["urls"].append((url, params.get("key"), params.get("code")))
        if params.get("key") == "f3":
            return {"data": {"diff": [
                {"f12": "BK1033", "f14": "电池", "f3": 380},
                {"f12": "BK0477", "f14": "白酒", "f3": -200},
            ]}}
        # f62 榜：f3 榜外的板块（蓄电池）不该混进结果；榜内缺 f62 的置 None
        return {"data": {"diff": [
            {"f12": "BK1033", "f14": "电池", "f62": 3218286080},
            {"f12": "BK9999", "f14": "榜外板块", "f62": 100},
        ]}}

    monkeypatch.setattr(wm.emhttp, "get_json", fake_get_json)
    rows = wm._bkzj_board_rows("industry")

    by_name = {r["name"]: r for r in rows}
    assert by_name["电池"]["pct_chg"] == 3.8
    assert by_name["电池"]["fund_yi"] == pytest.approx(32.18, abs=0.01)  # 元→亿
    assert by_name["白酒"]["fund_yi"] is None   # f62 榜缺 → None（宁缺勿猜）
    assert "榜外板块" not in by_name            # f3 榜为准，f62 只补资金
    assert {u[1] for u in captured["urls"]} == {"f3", "f62"}


def test_bkzj_board_rows_concept_pool_code(monkeypatch):
    """概念池 code=m:90+s:4（文档 code=m:90+t:3 主题池实控行数少，用 s:4）。"""
    seen = {}

    def fake_get_json(url, *, params=None, **kw):
        seen[params.get("key")] = params.get("code")
        return {"data": {"diff": [
            {"f12": "BK1", "f14": "CPO概念", "f3": 100},
        ]}}

    monkeypatch.setattr(wm.emhttp, "get_json", fake_get_json)
    wm._bkzj_board_rows("concept")
    assert seen["f3"] == "m:90+s:4"


# ---------------------------------------------------------------- 主源倒置


def test_board_index_bkzj_is_primary(monkeypatch, tmp_path):
    """bkzj 主源成功 → 不碰 push2，em_down=False（主源健康）。"""
    import tushare_client as tc

    _wire_db(monkeypatch, tmp_path)
    monkeypatch.setattr(wm, "_boards_cache", _fresh_boards_cache())
    monkeypatch.setattr(
        wm, "_bkzj_board_rows",
        lambda kind: {"industry": [
            {"name": "电池", "pct_chg": 3.8, "fund_yi": 32.18, "code": "BK1033"},
        ], "concept": [
            {"name": "CPO概念", "pct_chg": 1.2, "fund_yi": None, "code": "BK1"},
        ], "theme": [
            {"name": "光通信模块", "pct_chg": 2.0, "fund_yi": 1.5, "code": "BK1136"},
        ]}[kind],
    )
    push2_called = {"n": 0}
    monkeypatch.setattr(
        tc, "_eastmoney_board_rows",
        lambda kind, **kw: push2_called.__setitem__("n", push2_called["n"] + 1) or [],
    )

    idx = wm.board_index()

    assert push2_called["n"] == 0, "bkzj 活着就不该碰 push2"
    assert idx["电池"]["pct"] == 3.8
    assert idx["电池"]["fund_yi"] == 32.18
    assert idx["光通信模块"]["pct"] == 2.0, "主题池进对照宇宙"
    assert wm._boards_cache["em_down"] is False


def test_board_index_bkzj_down_falls_to_push2(monkeypatch, tmp_path):
    """bkzj 挂 → push2 clist 兜底（断供期它也挂，正常期它该接住）。"""
    import tushare_client as tc

    _wire_db(monkeypatch, tmp_path)
    monkeypatch.setattr(wm, "_boards_cache", _fresh_boards_cache())

    def bkzj_boom(kind):
        raise RuntimeError("bkzj 挂")

    monkeypatch.setattr(wm, "_bkzj_board_rows", bkzj_boom)
    monkeypatch.setattr(
        tc, "_eastmoney_board_rows",
        lambda kind, **kw: [{"name": "白酒", "code": "BK0477", "pct_chg": 2.0}],
    )

    idx = wm.board_index()
    assert idx["白酒"]["pct"] == 2.0
    assert wm._boards_cache["em_down"] is True, "走兜底路径=降级态，照披露"


def test_board_index_all_down_falls_to_ths(monkeypatch, tmp_path):
    """bkzj + push2 双挂 → THS 隔档保底（第三线原样保留）。"""
    import tushare_client as tc

    _wire_db(monkeypatch, tmp_path)
    monkeypatch.setattr(wm, "_boards_cache", _fresh_boards_cache())
    monkeypatch.setattr(
        wm, "_bkzj_board_rows",
        lambda kind: (_ for _ in ()).throw(RuntimeError("bkzj 挂")),
    )
    monkeypatch.setattr(
        tc, "_eastmoney_board_rows",
        lambda kind, **kw: (_ for _ in ()).throw(RuntimeError("push2 挂")),
    )

    conn = sqlite3.connect(tmp_path / "watch.db")
    conn.execute(
        "CREATE TABLE sector_snapshots (id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " trade_date TEXT, sector_name TEXT, pct_chg REAL, main_net_inflow REAL)")
    conn.execute(
        "INSERT INTO sector_snapshots (trade_date, sector_name, pct_chg, main_net_inflow)"
        " VALUES ('2026-09-30', '白酒', -2.0, -1.5e8)")
    conn.commit()
    conn.close()

    idx = wm.board_index()
    assert idx.get("白酒", {}).get("pct") == -2.0
    assert wm._boards_cache["em_down"] is True
