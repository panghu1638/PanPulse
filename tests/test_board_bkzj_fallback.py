# -*- coding: utf-8 -*-
"""board_index 的 data.eastmoney bkzj 实时兜底（2026-10-08 断供期挖出）。

东财封锁按子域精确打击：push2 家族（clist 板块池主源）对 urllib 掐 TLS，
但 data.eastmoney.com 的 dataapi 系列活着。getbkzj 接口：
- key=f3 按**实时涨跌幅**排行返回，f3 单位=百分×100（546=5.46%）
- code=m:90+t:2 行业池（496 行）、m:90+s:4 概念池（128 行）
- pageSize=500 一次拿全，无跨页漂移问题（clist f3 排序的老坑不存在）
- 行业名带 Ⅱ/Ⅲ 原后缀，与 clist 口径一致——剥后与既有 board_index 键规
  则完全兼容，东财恢复后无缝切回
- key=f62 可同源拿主力净额（本次只接 pct，fund 推送宇宙侧再评估）

契约：bkzj 成功 ≠ EM 板块池恢复——source_gaps 仍按 em_down 旗披露，
只是把「THS 隔档静态值」升级成「bkzj 实时值」。
"""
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
        import sqlite3

        conn = sqlite3.connect(db)
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr(wm, "get_conn", fake_get_conn)


def _fresh_boards_cache(**over):
    cache = {"at": 0.0, "index": None, "em_down": False}
    cache.update(over)
    return cache


def _stub_bkzj(monkeypatch, rows):
    """打桩 _bkzj_board_rows：返回 (name, pct_int) 列表形态。"""
    monkeypatch.setattr(wm, "_bkzj_board_rows", lambda kind: rows)


# ---------------------------------------------------------------- bkzj 解析


def test_bkzj_rows_parse_and_scale():
    """getbkzj 响应 → 板块行：f3 整数（百分×100）→ pct 浮点，剥Ⅱ/Ⅲ。"""
    rows = wm._parse_bkzj_rows({
        "data": {"total": 3, "diff": [
            {"f12": "BK1033", "f14": "电池", "f3": 380},
            {"f12": "BK1492", "f14": "焦炭Ⅲ", "f3": 399},
            {"f12": "BK1627", "f14": "综合Ⅲ", "f3": 123},  # 与综合Ⅱ同基名：后见胜出
        ]},
    })
    by_name = {r["name"]: r for r in rows}
    assert by_name["电池"]["pct_chg"] == 3.8
    assert by_name["焦炭"]["pct_chg"] == 3.99   # Ⅱ/Ⅲ 剥掉
    assert by_name["综合"]["pct_chg"] == 1.23


def test_bkzj_rows_empty_and_malformed_safe():
    assert wm._parse_bkzj_rows({}) == []
    assert wm._parse_bkzj_rows({"data": None}) == []
    assert wm._parse_bkzj_rows({"data": {"diff": None}}) == []
    # f3 缺失/非数值的行跳过
    rows = wm._parse_bkzj_rows({"data": {"diff": [
        {"f12": "BK1", "f14": "白酒", "f3": "-"},
        {"f12": "BK2", "f14": "证券", "f3": 25},
    ]}})
    assert len(rows) == 1 and rows[0]["pct_chg"] == 0.25


# ---------------------------------------------------------------- 主源倒置后语义更新


def test_board_index_bkzj_primary_overrides_push2(monkeypatch, tmp_path):
    """（原「push2 挂 bkzj 兜底」→ 主源倒置后）bkzj 主源直接供数，
    push2 挂不挂都不影响：实时值、行业/概念双池名齐、em_down=False。"""
    import tushare_client as tc

    _wire_db(monkeypatch, tmp_path)
    monkeypatch.setattr(wm, "_boards_cache", _fresh_boards_cache())

    def push2_boom(kind, **kw):
        raise RuntimeError("push2 掐连接")

    monkeypatch.setattr(tc, "_eastmoney_board_rows", push2_boom)
    _stub_bkzj(monkeypatch, [
        {"name": "电池", "pct_chg": 3.8, "code": "BK1033", "fund_yi": None},
        {"name": "仪器仪表", "pct_chg": -2.13, "code": "BK1034", "fund_yi": None},
    ])

    idx = wm.board_index()

    assert idx["电池"]["pct"] == 3.8
    assert idx["仪器仪表"]["pct"] == -2.13
    assert wm._boards_cache["em_down"] is False, "bkzj 主源健康=非降级态"


def test_board_index_push2_fallback_kept_for_bkzj_outage(monkeypatch, tmp_path):
    """（原「push2 活 bkzj 不掺和」→ 倒置后）bkzj 挂 → push2 接住=降级态。
    push2 的值必须能用（兜底不是摆设）。"""
    import tushare_client as tc

    _wire_db(monkeypatch, tmp_path)
    monkeypatch.setattr(wm, "_boards_cache", _fresh_boards_cache())
    monkeypatch.setattr(
        tc, "_eastmoney_board_rows",
        lambda kind, **kw: [{"name": "白酒", "code": "BK0477", "pct_chg": 2.0, "fund_yi": 1.5}],
    )
    monkeypatch.setattr(
        wm, "_bkzj_board_rows",
        lambda kind: (_ for _ in ()).throw(RuntimeError("bkzj 挂")),
    )

    idx = wm.board_index()
    assert idx["白酒"]["pct"] == 2.0
    assert wm._boards_cache["em_down"] is True


def test_board_index_bkzj_also_down_falls_to_ths(monkeypatch, tmp_path):
    """push2 + bkzj 双挂 → THS 隔档保底（原第三线不动）。"""
    import tushare_client as tc
    import sqlite3

    _wire_db(monkeypatch, tmp_path)
    monkeypatch.setattr(wm, "_boards_cache", _fresh_boards_cache())
    monkeypatch.setattr(
        tc, "_eastmoney_board_rows",
        lambda kind, **kw: (_ for _ in ()).throw(RuntimeError("push2 挂")),
    )

    def bkzj_boom(kind):
        raise RuntimeError("bkzj 也挂")

    monkeypatch.setattr(wm, "_bkzj_board_rows", bkzj_boom)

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
