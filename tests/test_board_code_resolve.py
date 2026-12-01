# -*- coding: utf-8 -*-
"""板块对照收口：成分反查替代名字对照链（2026-10-08 13:08 拍板）。

背景：申万名→THS/东财名的人工对照表猜错 3/6（电气设备→电网设备 实为
光伏设备；电器仪表→其他电子 实为电工仪器仪表；软件服务→软件开发 实为
IT服务）。名字对照的精度天花板=对照表维护质量，猜永远猜不准。

收口方案（实测依据）：
- emweb F10 CompanySurvey 的 EM2016 字段 = 东财自家行业分类（三段式
  「电子设备-光电子器件-光学元件」），emweb 域名活着 urllib 可用；
- bkzj 成分接口 code=b:BKxxxx 返回板块全部成分股（f12 股票码）；
- 末段名→候选板块（池内同名/含名匹配）→ 逐个拉成分验证票在不在 →
  命中即真实归属，board_code 落库；
- 之后每轮快照按 board_code 直查 pct_map（board_index 的 value.code），
  code 在任何源里唯一——彻底消灭名字体系问题。

DB 变更：watchlist_stocks 加 board_code 列（空=未反查，反查成功回写）。
降级链不变：board_code 命中 > f100 实时值 > 申万对照链 > 无对照。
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


def _seed_watch(db, code="002980", name="华盛昌", industry="电器仪表"):
    conn = sqlite3.connect(db)
    wm._ensure_table(conn)
    conn.execute(
        "INSERT INTO watchlist_stocks (code, name, industry, added_at) "
        "VALUES (?, ?, ?, '2026-10-08T13:00:00')", (code, name, industry))
    conn.commit()
    conn.close()


# ---------------------------------------------------------------- EM2016 候选


def test_em2016_candidates_from_tail_segment():
    """EM2016 三段式取末段与中段生成候选（末段优先，池内名匹配）。"""
    cands = wm._em2016_candidates("电子设备-光电子器件-光学元件")
    assert "光学元件" in cands
    assert "光电子器件" in cands


def test_em2016_malformed_safe():
    assert wm._em2016_candidates("") == []
    assert wm._em2016_candidates(None) == []
    assert wm._em2016_candidates("单段") == ["单段"]


# ---------------------------------------------------------------- 成分反查


def test_resolve_board_by_constituents_hit(monkeypatch):
    """候选板块逐个验成分：票在 → 返回该板块（name, code）。"""
    pool = {
        "仪器仪表": "BK0458",
        "电工仪器仪表": "BK1308",   # 真实归属（末段候选命中的细分名）
    }
    members = {
        "BK0458": {"600519"},                    # 不含目标票
        "BK1308": {"002980", "300863"},          # 含目标票
    }
    monkeypatch.setattr(wm, "_bkzj_pool_codes", lambda: pool)
    monkeypatch.setattr(
        wm, "_bkzj_board_members",
        lambda bk: {("002980", "股A"), ("300863", "股B")} if bk == "BK1308" else {("600519", "茅台")})

    resolved = wm._resolve_board_by_constituents("002980", ["仪器仪表", "电工仪器仪表"])
    assert resolved == {"name": "电工仪器仪表", "code": "BK1308"}


def test_resolve_board_constituents_miss_returns_none(monkeypatch):
    """候选全不含票 → None（宁缺勿猜，行级降级不显示）。"""
    monkeypatch.setattr(wm, "_bkzj_pool_codes", lambda: {"仪器仪表": "BK0458"})
    monkeypatch.setattr(wm, "_bkzj_board_members", lambda bk: {("600519", "茅台")})
    assert wm._resolve_board_by_constituents("002980", ["仪器仪表"]) is None


# ---------------------------------------------------------------- 落库与快照


def test_fill_board_codes_writes_db(monkeypatch, tmp_path):
    """反查成功 → watchlist_stocks.board_code 回写，下次零成本。

    用非身份覆盖票（605577 龙版传媒）验证 EM2016 反查路径——002980 有
    _WATCH_BOARD_OVERRIDES 走覆盖路径不进这里。"""
    db = _wire_db(monkeypatch, tmp_path)
    _seed_watch(db, code="605577", name="龙版传媒", industry="出版业")

    monkeypatch.setattr(wm, "_fetch_em2016", lambda code: "文化传媒-平面媒体-出版")
    monkeypatch.setattr(wm, "_bkzj_pool_codes", lambda: {"出版": "BK1218"})
    monkeypatch.setattr(
        wm, "_bkzj_board_members", lambda bk: {("605577", "龙版传媒")})

    watch = wm.list_watchlist()
    filled = wm._fill_board_codes(watch)

    assert filled[0]["board_code"] == "BK1218"
    assert filled[0]["industry"] == "出版", "行业名同步修正为真实归属"
    rows = sqlite3.connect(db).execute(
        "SELECT board_code, industry FROM watchlist_stocks WHERE code='605577'"
    ).fetchall()
    assert rows[0][0] == "BK1218"


def test_fill_board_codes_em2016_down_keeps_old(monkeypatch, tmp_path):
    """F10/bkzj 挂 → 保留原 industry/board_code 不动，绝不打掉快照。

    用非身份覆盖票（605577）验证——002980 有 _WATCH_BOARD_OVERRIDES，
    覆盖路径不依赖 F10，挂了也照常归分。"""
    db = _wire_db(monkeypatch, tmp_path)
    _seed_watch(db, code="605577", name="龙版传媒", industry="出版业")

    def boom(code):
        raise RuntimeError("emweb 断供")

    monkeypatch.setattr(wm, "_fetch_em2016", boom)
    watch = wm.list_watchlist()
    filled = wm._fill_board_codes(watch)
    assert not filled[0].get("board_code"), "反查失败 board_code 保持空"
    assert filled[0]["industry"] == "出版业", "原值保留"


def test_lookup_board_pct_prefers_code(monkeypatch):
    """board_code 命中优先于名字链：code 对齐是唯一可信通道。"""
    # pct_map 以 name→pct 形态给（board_index value 里有 code）
    board_idx = {
        "电工仪器仪表": {"code": "BK1308", "pct": -2.13, "fund_yi": None},
        "仪器仪表": {"code": "BK0458", "pct": 9.9, "fund_yi": None},
    }
    pct_map = {n: v["pct"] for n, v in board_idx.items()}
    assert wm._lookup_board_pct("仪器仪表", pct_map, board_code="BK1308",
                                board_idx=board_idx) == -2.13
