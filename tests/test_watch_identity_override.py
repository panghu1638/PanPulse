# -*- coding: utf-8 -*-
"""盯单板块对照接交易身份（2026-10-08 15:22 用户拍板：华盛昌=光模块）。

背景：成分反查（abee902）按 EM2016 官方行业归分——华盛昌归了「电工仪器
仪表」。但用户交易身份认知是 CPO/光模块（参考盘中节奏/推送的
_STOCK_INDUSTRY_OVERRIDES 惯例：天洋新材→光模块、英维克→液冷服务器，
均为用户拍板的 identity）。实测华盛昌 ∈ 光通信模块(BK1136, 121只)，
不在 CPO概念(BK1128)——对照应挂光通信模块。

两处改动契约：
1. _WATCH_BOARD_OVERRIDES：code → 板块名（用户拍板的交易身份表，identity
   语义永续）；_fill_board_codes 里身份覆盖优先于 EM2016 官方行业反查，
   且覆盖已有 board_code（身份变更时改表即生效）；
2. 主题池（m:90+t:3, 504 板块：光通信模块/CPO概念/液冷服务器/PCB…）
   进 board_index 对照宇宙——光通信模块的实时涨跌幅从此可查。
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
    return db


# ---------------------------------------------------------------- 主题池


def test_bkzj_rows_support_theme_pool(monkeypatch):
    """theme kind → m:90+t:3（504 板块：光通信模块/CPO概念/液冷…）。"""
    captured = {}

    def fake_get_json(url, *, params=None, **kw):
        captured[params.get("key")] = params.get("code")
        if params.get("key") == "f3":
            return {"data": {"diff": [{"f12": "BK1136", "f14": "光通信模块", "f3": 321}]}}
        return {"data": {"diff": [{"f12": "BK1136", "f62": 1e9}]}}

    monkeypatch.setattr(wm.emhttp, "get_json", fake_get_json)
    rows = wm._bkzj_board_rows("theme")
    assert captured["f3"] == "m:90+t:3"
    assert rows[0]["name"] == "光通信模块"
    assert rows[0]["pct_chg"] == 3.21


def test_board_index_includes_theme_pool(monkeypatch, tmp_path):
    """board_index 拉三池：概念/主题/行业——主题板块名可查（光通信模块）。"""
    import tushare_client as tc

    _wire_db(monkeypatch, tmp_path)
    monkeypatch.setattr(wm, "_boards_cache", {"at": 0.0, "index": None, "em_down": False})
    pools = {
        "concept": [{"name": "液冷概念X", "pct_chg": 1.0, "fund_yi": None, "code": "BK1"}],
        "theme": [{"name": "光通信模块", "pct_chg": 3.2, "fund_yi": 5.0, "code": "BK1136"}],
        "industry": [{"name": "电工仪器仪表", "pct_chg": -2.1, "fund_yi": None, "code": "BK1308"}],
    }
    monkeypatch.setattr(wm, "_bkzj_board_rows", lambda kind: pools[kind])
    monkeypatch.setattr(
        tc, "_eastmoney_board_rows",
        lambda kind, **kw: (_ for _ in ()).throw(RuntimeError("push2 挂")))

    idx = wm.board_index()
    assert idx["光通信模块"]["pct"] == 3.2
    assert idx["光通信模块"]["fund_yi"] == 5.0
    assert wm._boards_cache["em_down"] is False


# ---------------------------------------------------------------- 身份覆盖


def test_identity_override_takes_precedence(monkeypatch, tmp_path):
    """用户拍板身份（华盛昌→光通信模块）优先于 EM2016 官方行业——
    EM2016 反查不该被调用；已有 board_code 被覆盖改写。"""
    db = _wire_db(monkeypatch, tmp_path)
    conn = sqlite3.connect(db)
    wm._ensure_table(conn)
    conn.execute(
        "INSERT INTO watchlist_stocks (code, name, industry, board_code, added_at) "
        "VALUES ('002980', '华盛昌', '电工仪器仪表', 'BK1308', '2026-10-08T13:00:00')")
    conn.commit()
    conn.close()

    em2016_called = {"n": 0}
    monkeypatch.setattr(
        wm, "_fetch_em2016",
        lambda code: em2016_called.__setitem__("n", em2016_called["n"] + 1) or "机械设备-通用设备-仪器仪表")
    monkeypatch.setattr(
        wm, "_bkzj_pool_codes", lambda: {"光通信模块": "BK1136", "电工仪器仪表": "BK1308"})

    filled = wm._fill_board_codes(wm.list_watchlist())

    assert em2016_called["n"] == 0, "身份覆盖票不走 EM2016 反查"
    assert filled[0]["board_code"] == "BK1136"
    assert filled[0]["industry"] == "光通信模块", "行业显示交易身份"
    rows = sqlite3.connect(db).execute(
        "SELECT board_code, industry FROM watchlist_stocks WHERE code='002980'").fetchall()
    assert rows[0] == ("BK1136", "光通信模块")


def test_identity_override_stable_after_persist(monkeypatch, tmp_path):
    """覆盖落库后下一轮：code 已对齐 → 不写 DB、industry 保持（池查询是
    board_index 缓存内的正常成本，stale 判断需要名字→code 解析）。"""
    db = _wire_db(monkeypatch, tmp_path)
    conn = sqlite3.connect(db)
    wm._ensure_table(conn)
    conn.execute(
        "INSERT INTO watchlist_stocks (code, name, industry, board_code, added_at) "
        "VALUES ('002980', '华盛昌', '光通信模块', 'BK1136', '2026-10-08T13:00:00')")
    conn.commit()
    conn.close()

    monkeypatch.setattr(wm, "_bkzj_pool_codes", lambda: {"光通信模块": "BK1136"})

    filled = wm._fill_board_codes(wm.list_watchlist())
    assert filled[0]["board_code"] == "BK1136"
    assert filled[0]["industry"] == "光通信模块"
    # 不写 DB：updates 空（无 UPDATE 落库）——用 rowcount 侧证难，直接验行为一致性
    rows = sqlite3.connect(db).execute(
        "SELECT board_code, industry FROM watchlist_stocks WHERE code='002980'").fetchall()
    assert rows[0] == ("BK1136", "光通信模块"), "对齐后 DB 不被无谓改写"


def test_identity_override_pool_miss_keeps_old(monkeypatch, tmp_path):
    """覆盖目标不在池（池切换期）→ 保留原值，不打掉快照。"""
    db = _wire_db(monkeypatch, tmp_path)
    conn = sqlite3.connect(db)
    wm._ensure_table(conn)
    conn.execute(
        "INSERT INTO watchlist_stocks (code, name, industry, board_code, added_at) "
        "VALUES ('002980', '华盛昌', '电工仪器仪表', 'BK1308', '2026-10-08T13:00:00')")
    conn.commit()
    conn.close()

    monkeypatch.setattr(wm, "_bkzj_pool_codes", lambda: {})  # 池空
    filled = wm._fill_board_codes(wm.list_watchlist())
    assert filled[0]["board_code"] == "BK1308", "池失配保留旧值"
