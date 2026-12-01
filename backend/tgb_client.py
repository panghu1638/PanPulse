"""淘股吧实盘数据采集：大众持仓 Top5（公开）+ 年赛榜单（需 cookie，可选）。

背景（2026-09-06 用户拍板「都做」）：爬淘股吧官方实盘大赛正收益头部选手的
票与想法出新选股器（已出 #19/#20/#21 三器 + auction_veto 否决层），本模块
把当日手工路径固化为长期基建：
- fetch_crowd_top5：实盘比赛首页「昨日Top5看买入/卖出」聚合——**公开页无需
  登录**。2500+ 参赛者平均收益 -13%，大众集体持仓是拥挤度反指：我们的出票
  与其重叠时在次日建议卡 veto_notes 上挂「拥挤度反指」预警；
- fetch_leaderboard：26年官方年赛收益风云榜前N（matchAll 需登录态）——
  TGB_COOKIE 环境变量可选启用，无 cookie 静默跳过不报错。

调度：decision_engine 判词后串行链尾部（tgb_crowd 任务）；失败只记日志。
"""
from __future__ import annotations

import json
import logging
import os
import re
from contextlib import closing

import requests
from bs4 import BeautifulSoup

import tushare_client as tc
from db import get_conn

logger = logging.getLogger(__name__)

SPMATCH_INDEX = "https://www.tgb.cn/spmatch/index/"
MATCH_ALL_URL = "https://www.tgb.cn/spmatch/matchAll?tid=2nPcAoCrpCL"
_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/126.0 Safari/537.36"),
}
_TIMEOUT = 15

_CROWD_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS tgb_crowd_top5 (
  trade_date TEXT NOT NULL,
  symbol TEXT NOT NULL,
  name TEXT NOT NULL DEFAULT '',
  pct_chg REAL,
  buyers INTEGER,
  rank INTEGER,
  raw TEXT DEFAULT '',
  updated_at TEXT NOT NULL,
  PRIMARY KEY (trade_date, symbol)
)
"""

_BOARD_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS tgb_leaderboard (
  trade_date TEXT NOT NULL,
  rank INTEGER NOT NULL,
  name TEXT NOT NULL,
  user_id TEXT,
  ret_pct REAL,
  PRIMARY KEY (trade_date, rank)
)
"""


def parse_crowd_html(html: str) -> list[dict]:
    """公开页大众持仓解析（纯函数，单测入口）。

    页面结构（2026-09-06 实测）：#hotStockModule 下每个 .hot-shock-list 块 =
    一条（a[href=/quotes/szXXXXXX] 名称 + p 价格/涨跌% + div N人买入）。
    """
    soup = BeautifulSoup(html, "html.parser")
    entries: list[dict] = []
    for block in soup.select("#hotStockModule .hot-shock-list"):
        a = block.find("a", href=re.compile(r"^/quotes/[a-z]{2}\d{6}"))
        if not a:
            continue
        m = re.search(r"/quotes/[a-z]{2}(\d{6})", a["href"])
        if not m:
            continue
        text = block.get_text(" ", strip=True)
        pct = re.search(r"([+-]?\d+(?:\.\d+)?)%", text)
        buyers = re.search(r"(\d+)人买", text)
        entries.append({
            "symbol": m.group(1),
            "name": a.get_text(strip=True),
            "pct_chg": float(pct.group(1)) if pct else None,
            "buyers": int(buyers.group(1)) if buyers else None,
        })
    return entries


def fetch_crowd_top5() -> list[dict]:
    """实盘圈大众持仓 Top5（公开页，无需登录）。失败返回空列表不抛错。"""
    try:
        resp = requests.get(SPMATCH_INDEX, headers=_HEADERS, timeout=_TIMEOUT)
        resp.raise_for_status()
        resp.encoding = "utf-8"
    except Exception:
        logger.exception("tgb_crowd_fetch_failed")
        return []
    entries = parse_crowd_html(resp.text)
    if not entries:
        logger.warning("tgb_crowd_parse_empty——页面结构可能已变，需人工核")
    return entries


def store_crowd_top5(td_iso: str, entries: list[dict]) -> int:
    """落库（trade_date 全量替换）。"""
    with closing(get_conn()) as conn:
        conn.execute(_CROWD_CREATE_SQL)
        conn.execute("DELETE FROM tgb_crowd_top5 WHERE trade_date=?", (td_iso,))
        for i, e in enumerate(entries):
            conn.execute(
                """INSERT OR REPLACE INTO tgb_crowd_top5
                   (trade_date, symbol, name, pct_chg, buyers, rank, raw, updated_at)
                   VALUES (?,?,?,?,?,?,?,datetime('now','localtime'))""",
                (td_iso, e["symbol"], e.get("name") or "", e.get("pct_chg"),
                 e.get("buyers"), i + 1,
                 json.dumps(e, ensure_ascii=False)),
            )
        conn.commit()
    return len(entries)


def crowd_top5_symbols(td_iso: str) -> set[str]:
    try:
        with closing(get_conn()) as conn:
            conn.execute(_CROWD_CREATE_SQL)
            rows = conn.execute(
                "SELECT symbol, name FROM tgb_crowd_top5 WHERE trade_date=?",
                (td_iso,),
            ).fetchall()
        return {str(r["symbol"]) for r in rows}
    except Exception:
        return set()


def crowding_note(td_iso: str) -> str | None:
    """拥挤度反指注记（纯读库）：当日全部选股器出票 ∩ 大众持仓Top5。

    依据：26年官方年赛 2560 人累计平均收益 -13%（9/6 实测），大众集体
    重仓的票是拥挤度信号；命中即提示，不改变出票与权限。
    """
    syms = crowd_top5_symbols(td_iso)
    if not syms:
        return None
    try:
        with closing(get_conn()) as conn:
            rows = conn.execute(
                """SELECT DISTINCT p.symbol, p.name FROM screener_picks p
                   JOIN screeners s ON s.id=p.screener_id
                   WHERE p.pick_date=? AND s.archived=0 AND p.symbol IN
                     (SELECT symbol FROM tgb_crowd_top5 WHERE trade_date=?)""",
                (td_iso, td_iso),
            ).fetchall()
    except Exception:
        return None
    if not rows:
        return None
    names = "、".join(f"{r['name'] or r['symbol']}" for r in rows[:4])
    return (f"出票拥挤预警：{names}与淘股吧大众持仓Top5重叠"
            f"（大赛人均-13%，拥挤=反指，注意次日承接）")


def fetch_leaderboard(top_n: int = 50) -> list[dict]:
    """26年官方年赛收益榜前N（需 TGB_COOKIE 环境变量；无则返回空）。

    cookie 取法：浏览器登录 tgb.cn 后 F12 复制整串 Cookie 头。解析
    风云榜/选手列表行：排名 / 笔名 / 总收益%。结构变化时记日志返回空。
    """
    cookie = os.environ.get("TGB_COOKIE", "").strip()
    if not cookie:
        return []
    try:
        resp = requests.get(MATCH_ALL_URL,
                            headers={**_HEADERS, "Cookie": cookie},
                            timeout=_TIMEOUT)
        resp.raise_for_status()
        resp.encoding = "utf-8"
    except Exception:
        logger.exception("tgb_leaderboard_fetch_failed")
        return []
    soup = BeautifulSoup(resp.text, "html.parser")
    out: list[dict] = []
    for a in soup.find_all("a", href=re.compile(r"lookeUserID=(\d+)")):
        uid = re.search(r"lookeUserID=(\d+)", a["href"])
        name = a.get_text(strip=True)
        if not (uid and name):
            continue
        # 行文本里找 +NNN.NN% 形态的总收益
        row_text = " ".join(a.parent.get_text(" ", strip=True).split()
                            ) if a.parent else name
        m = re.search(r"([+-]\d+(?:\.\d+)?)%", row_text)
        out.append({
            "name": name, "user_id": uid.group(1),
            "ret_pct": float(m.group(1)) if m else None,
        })
    # 去重保序（风云选手栏与选手列表同名重复）
    seen: set[str] = set()
    uniq = [e for e in out if not (e["name"] in seen or seen.add(e["name"]))]
    return uniq[:top_n]


def sync_crowd(trade_date_compact: str | None = None) -> dict:
    """调度入口：抓大众持仓Top5 → 按最新交易日落库。

    只信调度链传入的 compact（2026-09-10 钳日事故，同 #13/#20/#21）：备源先行
    窗内重解析会被 tushare 指数发布闸钳回昨日——9/9 15:56 实锤把 9/8 行重写、
    9/9 行漏到深夜重启重放才补。页面抓取是「当前时点」数据，落在链给的今日。"""
    td = trade_date_compact or tc.resolve_trade_date(None, force=True)
    td_iso = f"{td[:4]}-{td[4:6]}-{td[6:8]}"
    entries = fetch_crowd_top5()
    n = store_crowd_top5(td_iso, entries) if entries else 0
    logger.info("tgb_crowd_synced date=%s entries=%s", td_iso, n)
    return {"date": td_iso, "entries": n,
            "symbols": [e["symbol"] for e in entries]}


if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1 and sys.argv[1] == "board":
        print(json.dumps(fetch_leaderboard(), ensure_ascii=False, indent=1))
    else:
        print(json.dumps(sync_crowd(), ensure_ascii=False, indent=1))
