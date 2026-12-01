# -*- coding: utf-8 -*-
"""盘口/板块池断供兜底（2026-10-08 盘中实锤驱动）。

当天 10:18 起东财 push2 家族对 urllib 全端点掐连接（同秒 curl 偶通、
urllib 连死，非指纹差异可解释），盯单快照三处显形：
- order_book 列 6/6 全挂：fetch_order_book 只试 push2/push2delay；
- board_index 缺源：_eastmoney_board_rows 硬编码 push2delay 单主机；
- 行业对照失配：10-02 休市加票恰逢断供走腾讯备源，f100 没存上，
  industry 空串即使板块池活着也对不上。

修复契约（本文件锁死）：
1. 盘口腾讯兜底：qt.gtimg 主行情串自带五档/内外盘/涨跌停/均价，单股
   请求即可恢复东财同形 dict；EM 双主机挂 → 腾讯兜底，双挂 → 照旧
   raise（source_gaps 披露）；
2. 行业空值补源：快照构建时对 industry 空的票用 tushare stock_basic
   补齐并回写 DB（一次补源，终身受益——watchlist_stocks.industry 是
   静态属性，日间不变）；
3. 板块池主机轮询：push2delay 单主机 → PUSH2_HOSTS 逐主机尝试，单页
   失败换下一家，全页全主机挂才认断供。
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


# 水晶光电 2026-10-08 10:44 qt.gtimg 实测响应（python split('~') 0-based
# 位序直读锁定：6 总量(手) 7 外盘 8 内盘 | 9-18 买一~买五 价量成对 |
# 19-28 卖一~卖五 | 29 空 30 时间戳 | 35 均价三元组 | 47 涨停 48 跌停 49 量比）
TX_QUOTE_RAW = (
    'v_sz002273="'
    + "~".join([
        "51", "水晶光电", "002273", "23.62", "24.40", "24.39", "361003", "159901",
        "201033",
        "23.62", "5", "23.61", "179", "23.60", "779", "23.59", "57", "23.58", "273",
        "23.63", "73", "23.64", "54", "23.65", "234", "23.66", "144", "23.67", "17",
        "", "20261008104409", "-0.78", "-3.20", "24.69", "23.61",
        "23.62/361003/871888192", "361003", "87189", "2.64", "27.46", "",
        "24.69", "23.61", "4.43", "322.67", "328.47", "3.26",
        "26.84", "21.96", "2.70",
    ])
    + '~";'
)


def _tx_resp(raw: str):
    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return raw.encode("gbk")

    return _Resp()


def _wire_db(monkeypatch, tmp_path):
    db = tmp_path / "watch.db"

    def fake_get_conn():
        conn = sqlite3.connect(db)
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr(wm, "get_conn", fake_get_conn)


# ---------------------------------------------------------------- 盘口腾讯兜底


def test_order_book_tencent_fallback_parses_five_levels(monkeypatch):
    """腾讯主行情串 → 东财盘口同形 dict：五档/内外盘/涨跌停/均价/封单。"""
    import urllib.request

    monkeypatch.setattr(
        urllib.request, "urlopen",
        lambda req, timeout=None: _tx_resp(TX_QUOTE_RAW),
    )
    book = wm._order_book_tencent("002273")

    assert book["bid_vol"] == 5 + 179 + 779 + 57 + 273
    assert book["ask_vol"] == 73 + 54 + 234 + 144 + 17
    # 位 6 是总量（=位 36 的 361003，2026-11-11 原始串逐位核对），外盘位 7、内盘位 8
    assert book["outer"] == 159901
    assert book["inner"] == 201033
    assert book["limit_up"] == 26.84   # split 索引 47
    assert book["limit_down"] == 21.96
    assert book["seal_amount"] == 23.62 * 5 * 100   # 买一价×量×100
    assert book["quote_source"] == "tencent"
    # 均价：位 35「现价/总量/总额」取总额÷总量÷100（元/手→元/股）
    assert book["avg_price"] == pytest.approx(871888192 / 361003 / 100, rel=1e-3)


def test_fetch_order_book_falls_back_to_tencent(monkeypatch):
    """EM 双主机挂 → 腾讯兜底照常出盘口，不再整列缺源。"""
    import urllib.request

    def boom(*a, **kw):
        raise RuntimeError("push2 掐连接")

    monkeypatch.setattr(wm.emhttp, "get_json_first_ok", boom)
    monkeypatch.setattr(
        urllib.request, "urlopen",
        lambda req, timeout=None: _tx_resp(TX_QUOTE_RAW),
    )
    book = wm.fetch_order_book("002273")
    assert book is not None
    assert book["quote_source"] == "tencent"
    assert book["limit_up"] == 26.84


def test_fetch_order_book_both_down_still_raises(monkeypatch):
    """双源全挂照旧 raise：source_gaps 披露 order_book，不冒充空盘口。"""
    import urllib.request

    monkeypatch.setattr(
        wm.emhttp, "get_json_first_ok",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("EM 断供")),
    )

    def tx_boom(req, timeout=None):
        raise RuntimeError("腾讯也挂")

    monkeypatch.setattr(urllib.request, "urlopen", tx_boom)
    with pytest.raises(RuntimeError):
        wm.fetch_order_book("002273")


# ---------------------------------------------------------------- 行业空值补源


def test_fill_missing_industry_via_stock_basic(monkeypatch, tmp_path):
    """industry 空的票：tushare stock_basic 补齐 + 回写 DB，下轮零成本。"""
    _wire_db(monkeypatch, tmp_path)
    conn = sqlite3.connect(tmp_path / "watch.db")
    wm._ensure_table(conn)
    conn.execute(
        "INSERT INTO watchlist_stocks (code, name, industry, added_at) "
        "VALUES ('002273', '水晶光电', '', '2026-10-02T18:45:21+08:00')"
    )
    conn.commit()
    conn.close()

    import tushare_client as tc

    monkeypatch.setattr(
        tc, "_get_stock_list",
        lambda: _stock_list_df([("002273.SZ", "002273", "光学光电子")]),
    )
    filled = wm._fill_missing_industries([
        {"code": "002273", "name": "水晶光电", "industry": ""},
    ])
    assert filled[0]["industry"] == "光学光电子"
    # 回写 DB：新增票不再依赖 stock_basic
    rows = sqlite3.connect(tmp_path / "watch.db").execute(
        "SELECT industry FROM watchlist_stocks WHERE code='002273'"
    ).fetchall()
    assert rows[0][0] == "光学光电子"


def test_fill_missing_industry_silent_when_stock_basic_down(monkeypatch, tmp_path):
    """stock_basic 挂 → 行业留空照旧，绝不打掉快照（补源是增强不是依赖）。"""
    _wire_db(monkeypatch, tmp_path)
    import tushare_client as tc

    def boom():
        raise RuntimeError("tushare 断供")

    monkeypatch.setattr(tc, "_get_stock_list", boom)
    filled = wm._fill_missing_industries([
        {"code": "002273", "name": "水晶光电", "industry": ""},
    ])
    assert filled[0]["industry"] == ""


def _stock_list_df(rows):
    import pandas as pd

    return pd.DataFrame(
        rows, columns=["ts_code", "symbol", "industry"]
    )


# ---------------------------------------------------------------- 板块池主机轮询


def test_board_rows_rotates_hosts_on_failure(monkeypatch):
    """首主机挂 → 换下一家出数据：单主机硬编码不再放大成整池断供。"""
    import tushare_client as tc

    calls = {"hosts": []}
    pages = {
        "https://push2delay.eastmoney.com": [
            {"f12": "BK0477", "f14": "白酒", "f3": 2.0, "f6": 1e9, "f62": 1e8, "f8": 1.5},
        ],
    }

    def fake_get_json(url, *, params=None, **kw):
        host = url.split("/api/")[0]
        calls["hosts"].append(host)
        if host.endswith("push2.eastmoney.com"):
            raise RuntimeError("push2 掐连接")
        rows = pages[host]
        total = len(rows)
        return {"data": {"diff": rows[: params["pz"]], "total": total}}

    monkeypatch.setattr(tc.emhttp, "get_json", fake_get_json)
    boards = tc._eastmoney_board_rows("industry", sort_fid="f12")
    assert boards and boards[0]["name"] == "白酒"
    # 轮询契约：首主机失败（push2 先试）→ 换 push2delay 出数据
    assert calls["hosts"][0] == "https://push2.eastmoney.com"
    assert "https://push2delay.eastmoney.com" in calls["hosts"]
