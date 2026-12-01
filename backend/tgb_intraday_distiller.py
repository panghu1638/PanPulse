"""淘股吧题材淘金·盘中蒸馏：结构化 API 直取 + openclaw 语义蒸馏增强。

背景（2026-10-26 拍板）：复盘工作台已交付，盘中买点发现缺「人气/情绪」维度。
淘股吧题材淘金榜（/ticai/getTiCaiList，公开 JSON 无需登录）自带盘中结构化
信号：sort/sortHistory 排名跃升、materialAmountRatio 实时量比、limitUpStocks
涨停数、popularValue 人气值、humanDragon 人气龙头（含「6天3板」高度标签）。

两层蒸馏分工（吸取「能 API 不爬页」三族铁律）：
- 结构层：python 直取 JSON + 规则打分（detect_theme_buy_points 纯函数），
  信号存活不依赖任何 LLM；
- 语义层：openclaw agent（GLM-5.3，`openclaw agent --json`）把信号蒸馏成
  盘中操作叙述（题材逻辑/龙头观察点/风险），失败静默跳过——narrative 缺席
  只降展示丰富度，不出假信号。

调度：market_sources.run_intraday_snapshot_scheduler 盘中窗口节流轮询；
API（/market/tgb-intraday）惰性兜底触发，前端盘中页打开即自动蒸馏一轮。
推送：score≥4 的信号当日每 kind+name 只推一次飞书（表内 pushed 位去重）。
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
from contextlib import closing
from datetime import datetime, timedelta

import requests

from db import get_conn

logger = logging.getLogger(__name__)

THEME_LIST_URL = "https://www.tgb.cn/ticai/getTiCaiList"
M_HOME_URL = "https://m.tgb.cn/"
_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/126.0 Safari/537.36"),
    "Content-Type": "application/json",
    "Referer": "https://www.tgb.cn/ticai/ranking",
}
_M_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) "
                   "AppleWebKit/605.1.15 Mobile Safari/604.1"),
}
_TIMEOUT = 15
_OPENCLAW_TIMEOUT_S = 240

# 打分阈值（2026-10-26 盘后实测：游戏题材 sort 57→1 跃升 56 位、人气第一、
# 量比 1.05 是当日最强信号；阈值按该量级校准，宁可漏报不可噪音轰炸）
SIGNAL_SCORE_MIN = 4
STRONG_SCORE_MIN = 6

_THEMES_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS tgb_intraday_themes (
  trade_date TEXT NOT NULL,
  captured_at TEXT NOT NULL,
  material_name TEXT NOT NULL,
  sort INTEGER,
  sort_history INTEGER,
  rank_jump INTEGER,
  amount_ratio REAL,
  limit_ups INTEGER,
  up_num INTEGER,
  down_num INTEGER,
  popular_value REAL,
  popular_rank INTEGER,
  dragon_code TEXT,
  dragon_name TEXT,
  dragon_label TEXT,
  rate_label TEXT,
  score REAL,
  raw TEXT DEFAULT '',
  PRIMARY KEY (trade_date, captured_at, material_name)
)
"""

_SIGNALS_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS tgb_intraday_signals (
  trade_date TEXT NOT NULL,
  kind TEXT NOT NULL,
  name TEXT NOT NULL,
  score REAL NOT NULL,
  strong INTEGER NOT NULL DEFAULT 0,
  reason TEXT DEFAULT '',
  narrative TEXT DEFAULT '',
  resonance TEXT DEFAULT '',
  pushed INTEGER NOT NULL DEFAULT 0,
  captured_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (trade_date, kind, name)
)
"""

_WEB_REPORTS_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS tgb_web_reports (
  trade_date TEXT NOT NULL PRIMARY KEY,
  report TEXT DEFAULT '',
  feed_json TEXT DEFAULT '',
  updated_at TEXT NOT NULL
)
"""


def is_intraday_window(now: datetime | None = None) -> bool:
    """盘中蒸馏窗口：交易日（由调度保证，这里只看钟）9:35-11:35 / 13:00-14:50。"""
    now = now or datetime.now()
    if now.weekday() >= 5:
        return False
    minute = now.hour * 60 + now.minute
    return 9 * 60 + 35 <= minute <= 11 * 60 + 35 or 13 * 60 <= minute <= 14 * 60 + 50


def _norm_theme(item: dict, popular_rank: int | None) -> dict:
    """原始条目 → 规范化（字段缺失一律 None，纯函数可测）。"""
    msg = (item.get("listMsg") or [{}])[0] or {}
    dragon = msg.get("humanDragon") or {}

    def _f(key: str, src: dict | None = None) -> float | None:
        v = (src or item).get(key)
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    def _i(key: str) -> int | None:
        v = item.get(key)
        try:
            return int(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    sort_h = _i("sortHistory")
    sort = _i("sort")
    jump = (sort_h - sort) if (sort_h is not None and sort is not None and sort_h > sort) else 0
    return {
        "material_name": str(item.get("materialName") or "").strip(),
        "label": item.get("label") or "",
        "sort": sort,
        "sort_history": sort_h,
        "rank_jump": jump,
        "amount_ratio": _f("materialAmountRatio"),
        "limit_ups": _i("limitUpStocks"),
        "up_num": _i("upNum"),
        "down_num": _i("downNum"),
        "popular_value": _f("popularValue", msg),
        "popular_rank": popular_rank,
        "dragon_code": (dragon.get("fullCode") or "")[-6:] or None,
        "dragon_name": dragon.get("stockName") or None,
        "dragon_label": dragon.get("label") or None,
        "middle_troops": (msg.get("middleTroops") or {}).get("stockName") or None,
        "day_dragon": (msg.get("dayDragon") or {}).get("stockName") or None,
        "rate_label": item.get("rateLabel") or None,
        "material_rate": _f("materialRate", msg),
    }


def fetch_theme_ranking(page_size: int = 30) -> list[dict]:
    """题材淘金榜快照（公开 API）。失败返回空列表不抛错（沿 tgb_client 风格）。"""
    try:
        resp = requests.post(
            THEME_LIST_URL,
            headers=_HEADERS,
            json={"type": "1", "pageNum": 1, "pageSize": page_size},
            timeout=_TIMEOUT,
        )
        resp.raise_for_status()
        payload = resp.json()
    except Exception:
        logger.exception("tgb_theme_fetch_failed")
        return []
    items = ((payload.get("dto") or {}).get("list")) or []
    if not items:
        logger.warning("tgb_theme_parse_empty——接口结构可能已变，需人工核")
        return []
    # 人气值降序定 rank（缺人气值的排尾部）
    ranked = sorted(
        range(len(items)),
        key=lambda i: _pop_of(items[i]) or -1.0,
        reverse=True,
    )
    popular_rank = {idx: pos + 1 for pos, idx in enumerate(ranked) if _pop_of(items[idx])}
    return [_norm_theme(items[i], popular_rank.get(i)) for i in range(len(items))]


def _pop_of(item: dict) -> float | None:
    msg = (item.get("listMsg") or [{}])[0] or {}
    v = (msg.get("popularValue") if msg else None) or item.get("popularValue")
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def detect_theme_buy_points(themes: list[dict]) -> list[dict]:
    """纯函数打分：排名跃升/量比/涨停/人气/龙头高度 → 题材买点信号。

    规则（每项独立可解释，拼进 reason）：
    - 跃升：sort_history>sort，jump≥20 +2 分、jump≥8 +1 分；
    - 量比：≥2.0 +2、≥1.3 +1（None/0 不计）；
    - 涨停：≥3 +2、==2 +1；
    - 人气：榜内人气值前 5 +1；
    - 龙头：humanDragon 带 label（高度/连板标签）+1。
    score≥4 出信号，≥6 标 strong。
    """
    signals: list[dict] = []
    for t in themes:
        name = str(t.get("material_name") or "").strip()
        if not name:
            continue
        score = 0.0
        parts: list[str] = []

        jump = int(t.get("rank_jump") or 0)
        if jump >= 20:
            score += 2
            parts.append(f"排名{t.get('sort_history')}→{t.get('sort')}（跃升{jump}位）")
        elif jump >= 8:
            score += 1
            parts.append(f"排名{t.get('sort_history')}→{t.get('sort')}（升{jump}位）")

        ratio = t.get("amount_ratio")
        if ratio is not None and ratio >= 2.0:
            score += 2
            parts.append(f"量比{ratio:.1f}放大")
        elif ratio is not None and ratio >= 1.3:
            score += 1
            parts.append(f"量比{ratio:.1f}")

        ups = t.get("limit_ups")
        if ups is not None and ups >= 3:
            score += 2
            parts.append(f"涨停{ups}家")
        elif ups is not None and ups == 2:
            score += 1
            parts.append("涨停2家")

        pr = t.get("popular_rank")
        if pr is not None and pr <= 5:
            score += 1
            parts.append(f"人气第{pr}")

        dname, dlabel = t.get("dragon_name"), t.get("dragon_label")
        if dname and dlabel:
            score += 1
            parts.append(f"龙头{dname}（{dlabel}）")

        if score < SIGNAL_SCORE_MIN:
            continue
        signals.append({
            "kind": "theme_buy",
            "name": name,
            "score": score,
            "strong": score >= STRONG_SCORE_MIN,
            "reason": "｜".join(parts),
            "dragon_code": t.get("dragon_code"),
            "dragon_name": dname,
            "dragon_label": dlabel,
            "rank_jump": jump,
            "amount_ratio": ratio,
            "limit_ups": ups,
            "popular_rank": pr,
        })
    signals.sort(key=lambda s: (-s["score"], -s.get("rank_jump") or 0))
    return signals


def annotate_mainline_resonance(signals: list[dict], mainline_sectors: list[str]) -> None:
    """就地标记信号与联动雷达当日 A 类主线的共振（双向子串模糊匹配）。"""
    for s in signals:
        hit = ""
        for sector in mainline_sectors:
            if sector and (sector in s["name"] or s["name"] in sector):
                hit = sector
                break
        if hit:
            s["resonance"] = hit
            s["score"] = float(s["score"]) + 1.0
            s["strong"] = s["score"] >= STRONG_SCORE_MIN


# ---------------------------------------------------------------- openclaw 语义蒸馏

def build_distill_prompt(signals: list[dict]) -> str:
    brief = [
        {
            "题材": s["name"],
            "信号": s["reason"],
            "共振主线": s.get("resonance") or "无",
            "龙头": f"{s.get('dragon_name') or ''}({s.get('dragon_label') or '无标签'})",
        }
        for s in signals[:8]
    ]
    return (
        "你是A股盘中买点蒸馏器。下面是淘股吧题材淘金榜的盘中结构化信号。"
        "对每个信号写不超过80字的盘中观察叙述：题材逻辑一句话、人气龙头的介入"
        "观察点（低吸/打板/回避，不确定就写观察）、主要风险一句。"
        '只输出JSON：{"narratives":{"<题材名>":"<叙述>"}}，不要输出其他文字。\n'
        f"信号：{json.dumps(brief, ensure_ascii=False)}"
    )


def extract_openclaw_text(payload: dict) -> str:
    """openclaw agent --json 输出 → agent 回复文本（多路径探测，纯函数可测）。

    实测 2026-10-27 openclaw 回复正文在 result.payloads[].text；
    terminalReply/result.text 等旧形状保留兜底。"""
    result = payload.get("result") or {}
    payloads = result.get("payloads")
    if isinstance(payloads, list):
        joined = "\n".join(
            p.get("text") for p in payloads
            if isinstance(p, dict) and str(p.get("text") or "").strip()
        ).strip()
        if joined:
            return joined
    for probe in (
        ((result.get("terminalReply") or {}).get("text")),
        ((payload.get("terminalReply") or {}).get("text")),
        result.get("text"),
        payload.get("text"),
    ):
        if isinstance(probe, str) and probe.strip():
            return probe.strip()
    return ""


def parse_narrative_json(text: str) -> dict[str, str]:
    """蒸馏回复 → {题材: 叙述}。提取 ```json 围栏或首个 {…} 块；坏输出返回空。"""
    if not text:
        return {}
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    raw = fenced.group(1).strip() if fenced else text
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end <= start:
        return {}
    try:
        data = json.loads(raw[start:end + 1])
    except (ValueError, TypeError):
        return {}
    narratives = data.get("narratives") if isinstance(data, dict) else None
    if not isinstance(narratives, dict):
        return {}
    return {str(k): str(v).strip() for k, v in narratives.items() if str(v).strip()}


def _resolve_openclaw_bin() -> str | None:
    """openclaw 可执行路径：PATH 优先，缺则常见安装位兜底。

    2026-10-27 实测：launchd 后端 PATH 不含 /opt/homebrew/bin，
    shutil.which 恒 None → 叙述/网站两层整上午被静默跳过（结构层无恙）。
    """
    found = shutil.which("openclaw")
    if found:
        return found
    for cand in ("/opt/homebrew/bin/openclaw", "/usr/local/bin/openclaw"):
        if os.path.exists(cand):
            return cand
    return None


_OPENCLAW_BIN = _resolve_openclaw_bin()

# openclaw 启动器是 #!/usr/bin/env node，node 也在 homebrew——launchd 默认
# PATH（/usr/bin:/bin:…）下 env 找不到 node 直接 rc=127（2026-10-27 上午
# 11:04 起实锤）。子进程必须自带注入的 PATH，不依赖父进程环境。
def _build_openclaw_env() -> dict:
    return {
        **os.environ,
        "PATH": "/opt/homebrew/bin:/usr/local/bin:" + os.environ.get("PATH", ""),
    }


_OPENCLAW_ENV = _build_openclaw_env()


def distill_via_openclaw(signals: list[dict]) -> dict[str, str]:
    """openclaw agent 蒸馏（语义增强层）。任何失败返回 {} 不抛错——
    信号本身不依赖本层存活。"""
    if not signals:
        return {}
    if not _OPENCLAW_BIN:
        logger.info("tgb_distill_skipped: openclaw 未安装")
        return {}
    try:
        proc = subprocess.run(
            [_OPENCLAW_BIN, "agent", "--json", "--session-key", "gpgzt-tgb-distill",
             "-m", build_distill_prompt(signals)],
            capture_output=True, text=True, timeout=_OPENCLAW_TIMEOUT_S,
            env=_OPENCLAW_ENV,
        )
    except subprocess.TimeoutExpired:
        logger.warning("tgb_distill_timeout %ss", _OPENCLAW_TIMEOUT_S)
        return {}
    except Exception:
        logger.exception("tgb_distill_spawn_failed")
        return {}
    if proc.returncode != 0:
        logger.warning("tgb_distill_rc=%s stderr=%s", proc.returncode,
                       (proc.stderr or "")[-300:])
        return {}
    try:
        payload = json.loads(proc.stdout)
    except (ValueError, TypeError):
        logger.warning("tgb_distill_stdout_not_json")
        return {}
    out = parse_narrative_json(extract_openclaw_text(payload))
    if not out:
        logger.info("tgb_distill_narrative_empty（LLM 输出未含 narratives）")
    return out


# ---------------------------------------------------------------- 网站内容层（m.tgb.cn 热帖流+大众持仓）

def _recent_mmdd(now: datetime | None = None, days: int = 4) -> set[str]:
    """近 N 个自然日的 MM-DD 集合（feed 日期无年份，热帖只留新鲜贴）。"""
    now = now or datetime.now()
    out = set()
    for back in range(days):
        d = now - timedelta(days=back)
        out.add(d.strftime("%m-%d"))
    return out


def parse_m_feed(html: str, keep_mmdd: set[str] | None = None) -> list[dict]:
    """m.tgb.cn 首页热帖流解析（服务端渲染，纯函数可测）。

    结构（2026-10-27 实测）：div.index-content-lists 内
    .listscontent-user a span=作者 / .listscontent-tittle a=标题 /
    .listscontent-zaiyao=摘要 / .listscontent-data=阅读·评论·MM-DD。
    keep_mmdd 过滤陈旧常青贴（feed 混排老贴）。
    """
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    items: list[dict] = []
    for div in soup.select("div.index-content-lists"):
        user = div.select_one(".listscontent-user a span")
        title = div.select_one(".listscontent-tittle a")
        if not (user and title):
            continue
        data = div.select_one(".listscontent-data")
        data_text = data.get_text(" ", strip=True) if data else ""
        m = re.search(r"([\d.]+万?)\s*阅读", data_text)
        reads = m.group(1) if m else ""
        m = re.search(r"(\d+)\s*评论", data_text)
        comments = m.group(1) if m else ""
        m = re.search(r"(\d{2}-\d{2})\b", data_text)
        date = m.group(1) if m else ""
        if keep_mmdd is not None and date and date not in keep_mmdd:
            continue
        zaiyao = div.select_one(".listscontent-zaiyao")
        items.append({
            "date": date, "author": user.get_text(strip=True),
            "title": title.get_text(strip=True),
            "reads": reads, "comments": comments,
            "summary": (zaiyao.get_text(" ", strip=True)[:160]
                        if zaiyao else ""),
        })
    return items


def fetch_web_feed(max_items: int = 14) -> list[dict]:
    """m.tgb.cn 热帖流（近4日新鲜贴）。失败返回空列表不抛错。"""
    try:
        resp = requests.get(M_HOME_URL, headers=_M_HEADERS, timeout=_TIMEOUT)
        resp.raise_for_status()
        resp.encoding = "utf-8"
    except Exception:
        logger.exception("tgb_web_feed_fetch_failed")
        return []
    items = parse_m_feed(resp.text, keep_mmdd=_recent_mmdd())
    if not items:
        logger.warning("tgb_web_feed_parse_empty——页面结构可能已变，需人工核")
    return items[:max_items]


def build_web_distill_context(td_iso: str, feed: list[dict],
                              crowd: list[dict], signals: list[dict]) -> str:
    """openclaw 网站蒸馏的输入快照（精修：feed 摘要+大众持仓+top信号）。"""
    lines = [f"# 淘股吧网站内容快照（{td_iso} 蒸馏轮实时抓取）", ""]
    lines.append("## 一、热帖流（近4日，按相关度）")
    for it in feed:
        stats = f"{it['reads']}阅读/{it['comments']}评" if it["reads"] or it["comments"] else ""
        lines.append(f"- 【{it['author']}】（{it['date']} {stats}）{it['title']}")
        if it["summary"]:
            lines.append(f"  摘要：{it['summary']}")
    lines.append("")
    if crowd:
        lines.append("## 二、实盘圈大众持仓Top5（拥挤度信号）")
        lines.append("｜".join(
            f"{c.get('name')} {c.get('buyers')}人" for c in crowd[:5]))
        lines.append("")
    if signals:
        lines.append("## 三、题材淘金结构化信号（top6）")
        for s in signals[:6]:
            lines.append(f"- {s['name']}（{s['score']:.0f}分）{s.get('reason') or ''}")
        lines.append("")
    lines.append("## 待蒸馏问题")
    lines.append(
        "从以上淘股吧网站内容蒸馏：1)当前社区共识主线与核心票（引用作者+观点做证据，"
        "不许编造快照外信息）；2)社区聚焦票与结构化信号的交叉验证；"
        "3)今日盘中买点操作卡：盯什么票/什么时点看什么信号/共识失效信号。")
    return "\n".join(lines)


def distill_web_via_openclaw(td_iso: str, feed: list[dict],
                             crowd: list[dict], signals: list[dict]) -> str:
    """openclaw 网站内容蒸馏（自由 markdown 报告）。任何失败返回空串。"""
    if not feed:
        return ""
    if not _OPENCLAW_BIN:
        logger.info("tgb_web_distill_skipped: openclaw 未安装")
        return ""
    context = build_web_distill_context(td_iso, feed, crowd, signals)
    prompt = (
        "你是A股短线情报蒸馏器。下面是淘股吧网站内容快照（热帖流+大众持仓+结构化信号），"
        "按快照末尾「待蒸馏问题」输出盘中买点蒸馏报告。要求：引用具体帖子作者+观点做证据，"
        "不许编造快照里没有的信息；中文输出600字以内直接给干货。\n\n" + context
    )
    try:
        proc = subprocess.run(
            [_OPENCLAW_BIN, "agent", "--json", "--session-key",
             "gpgzt-tgb-web-distill", "-m", prompt],
            capture_output=True, text=True, timeout=_OPENCLAW_TIMEOUT_S,
            env=_OPENCLAW_ENV,
        )
    except subprocess.TimeoutExpired:
        logger.warning("tgb_web_distill_timeout %ss", _OPENCLAW_TIMEOUT_S)
        return ""
    except Exception:
        logger.exception("tgb_web_distill_spawn_failed")
        return ""
    if proc.returncode != 0:
        logger.warning("tgb_web_distill_rc=%s stderr=%s", proc.returncode,
                       (proc.stderr or "")[-300:])
        return ""
    try:
        payload = json.loads(proc.stdout)
    except (ValueError, TypeError):
        logger.warning("tgb_web_distill_stdout_not_json")
        return ""
    return extract_openclaw_text(payload)


def store_web_report(td_iso: str, report: str, feed: list[dict]) -> None:
    with closing(get_conn()) as conn:
        _ensure_schema(conn)
        conn.execute(
            """INSERT OR REPLACE INTO tgb_web_reports
               (trade_date, report, feed_json, updated_at)
               VALUES (?,?,?,datetime('now','localtime'))""",
            (td_iso, report, json.dumps(feed, ensure_ascii=False)),
        )
        conn.commit()


def distill_web_layer(td_iso: str, signals: list[dict]) -> str:
    """网站内容蒸馏编排：热帖流+大众持仓 → openclaw → 报告落库。

    供调度链在信号落库后调用；本层任何失败都不影响结构化信号链。
    """
    try:
        feed = fetch_web_feed()
        if not feed:
            return ""
        crowd: list[dict] = []
        try:
            import tgb_client
            crowd = tgb_client.fetch_crowd_top5()
        except Exception:
            logger.info("tgb_web_crowd_unavailable", exc_info=True)
        report = distill_web_via_openclaw(td_iso, feed, crowd, signals)
        if report:
            store_web_report(td_iso, report, feed)
        return report
    except Exception:
        logger.warning("tgb_web_distill_layer_failed", exc_info=True)
        return ""


# ---------------------------------------------------------------- 落库与调度

def _ensure_schema(conn) -> None:
    conn.execute(_THEMES_CREATE_SQL)
    conn.execute(_SIGNALS_CREATE_SQL)
    conn.execute(_WEB_REPORTS_CREATE_SQL)


def store_themes(td_iso: str, captured_at: str, themes: list[dict],
                 score_by_name: dict[str, float]) -> int:
    with closing(get_conn()) as conn:
        _ensure_schema(conn)
        for t in themes:
            if not t.get("material_name"):
                continue
            conn.execute(
                """INSERT OR REPLACE INTO tgb_intraday_themes
                   (trade_date, captured_at, material_name, sort, sort_history,
                    rank_jump, amount_ratio, limit_ups, up_num, down_num,
                    popular_value, popular_rank, dragon_code, dragon_name,
                    dragon_label, rate_label, score, raw)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (td_iso, captured_at, t["material_name"], t.get("sort"),
                 t.get("sort_history"), t.get("rank_jump"), t.get("amount_ratio"),
                 t.get("limit_ups"), t.get("up_num"), t.get("down_num"),
                 t.get("popular_value"), t.get("popular_rank"),
                 t.get("dragon_code"), t.get("dragon_name"),
                 t.get("dragon_label"), t.get("rate_label"),
                 score_by_name.get(t["material_name"]),
                 json.dumps(t, ensure_ascii=False)),
            )
        conn.commit()
    return len(themes)


def store_signals(td_iso: str, captured_at: str, signals: list[dict],
                  narratives: dict[str, str]) -> list[dict]:
    """信号落库（当日 kind+name 幂等更新，narrative 只补不覆盖非空旧值）。

    返回本轮**新出现**的信号（供推送去重：DB 里 pushed 位负责跨轮/跨重启）。"""
    fresh: list[dict] = []
    with closing(get_conn()) as conn:
        _ensure_schema(conn)
        for s in signals:
            row = conn.execute(
                """SELECT narrative, pushed FROM tgb_intraday_signals
                   WHERE trade_date=? AND kind=? AND name=?""",
                (td_iso, s["kind"], s["name"]),
            ).fetchone()
            existed = row is not None
            narrative = narratives.get(s["name"]) or (
                row["narrative"] if row and row["narrative"] else "")
            pushed = bool(row["pushed"]) if row else False
            conn.execute(
                """INSERT OR REPLACE INTO tgb_intraday_signals
                   (trade_date, kind, name, score, strong, reason, narrative,
                    resonance, pushed, captured_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,datetime('now','localtime'))""",
                (td_iso, s["kind"], s["name"], s["score"],
                 1 if s["strong"] else 0, s["reason"], narrative,
                 s.get("resonance") or "", 1 if pushed else 0,
                 captured_at),
            )
            if not existed:
                fresh.append({**s, "narrative": narrative})
        conn.commit()
    return fresh


def _push_new_signals(td_iso: str, fresh: list[dict]) -> int:
    """新信号推飞书并落 pushed 位（无 webhook 只记日志，沿 intraday_alerts 风格）。"""
    if not fresh:
        return 0
    try:
        from intraday_alerts import push_feishu
    except Exception:
        logger.warning("tgb_push_feishu_unavailable")
        return 0
    lines = [f"淘股吧题材蒸馏·盘中买点 {td_iso}"]
    for s in fresh[:6]:
        tag = "强" if s["strong"] else "关注"
        res = f"｜共振主线:{s['resonance']}" if s.get("resonance") else ""
        lines.append(
            f"[{tag}] {s['name']}（{s['score']:.0f}分）{s['reason']}{res}")
        if s.get("narrative"):
            lines.append(f"  ↳ {s['narrative']}")
    ok = push_feishu("\n".join(lines))
    with closing(get_conn()) as conn:
        _ensure_schema(conn)
        for s in fresh:
            conn.execute(
                """UPDATE tgb_intraday_signals SET pushed=1
                   WHERE trade_date=? AND kind=? AND name=?""",
                (td_iso, s["kind"], s["name"]),
            )
        conn.commit()
    if not ok:
        logger.info("tgb_intraday_push_log_only date=%s fresh=%s", td_iso, len(fresh))
    return len(fresh)


def _mainline_sectors_today(td_iso: str) -> list[str]:
    """当日联动雷达 A 类主线板块名（读缓存接口，失败返回空）。"""
    try:
        import linkage_radar_board as lrb
        board_data = lrb.get_linkage_radar_board()
        return [r["sector"] for r in board_data.get("mainline", [])
                if r.get("sector")]
    except Exception:
        logger.info("tgb_resonance_mainline_unavailable", exc_info=True)
        return []


# 同步防重入（API 惰性触发与调度轮可能撞车：重复抓取无害但浪费，直接跳过）
_sync_lock = threading.Lock()


def sync_intraday(trade_date_compact: str | None = None, *,
                  push: bool = True, distill: bool = True) -> dict:
    """调度入口：抓榜 → 打分 → 主线共振 → 落库 → openclaw 蒸馏 → 推送。

    题材榜是「当前时点」数据，日期取调度链传入 compact（钳日教训同
    tgb_client）；未传时用自然日（周末/节假日由调用方窗口保证不触发）。
    distill=False 跳过 openclaw 语义层（API 惰性触发用，避免请求阻塞在
    LLM 超时上；叙述由下一轮调度补）。
    """
    if not _sync_lock.acquire(blocking=False):
        logger.info("tgb_intraday_sync_skipped: 上一轮还在跑")
        return {"skipped": True, "themes": 0, "signals": 0, "fresh": 0}
    try:
        return _sync_intraday_locked(trade_date_compact, push=push,
                                     distill=distill)
    finally:
        _sync_lock.release()


def _sync_intraday_locked(trade_date_compact: str | None, *,
                          push: bool, distill: bool) -> dict:
    td = trade_date_compact or datetime.now().strftime("%Y%m%d")
    td_iso = f"{td[:4]}-{td[4:6]}-{td[6:8]}"
    captured_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    themes = fetch_theme_ranking()
    if not themes:
        logger.info("tgb_intraday_synced date=%s themes=0（源失败或空）", td_iso)
        return {"date": td_iso, "themes": 0, "signals": 0, "fresh": 0}

    signals = detect_theme_buy_points(themes)
    if signals:
        annotate_mainline_resonance(signals, _mainline_sectors_today(td_iso))
    score_by_name = {t["material_name"]: 0.0 for t in themes}
    for s in signals:
        score_by_name[s["name"]] = float(s["score"])
    store_themes(td_iso, captured_at, themes, score_by_name)

    narratives = distill_via_openclaw(signals) if distill else {}
    fresh = store_signals(td_iso, captured_at, signals, narratives)
    pushed = _push_new_signals(td_iso, fresh) if push and fresh else 0
    web_report = distill_web_layer(td_iso, signals) if distill else ""
    logger.info("tgb_intraday_synced date=%s themes=%s signals=%s fresh=%s pushed=%s web=%s",
                td_iso, len(themes), len(signals), len(fresh), pushed,
                "ok" if web_report else "skip")
    return {"date": td_iso, "themes": len(themes), "signals": len(signals),
            "fresh": len(fresh), "pushed": pushed}


def get_intraday_snapshot() -> dict:
    """API 读库：最近一轮快照 + 当日全部信号（narrative 补齐后版本）。"""
    try:
        with closing(get_conn()) as conn:
            _ensure_schema(conn)
            # 信号可独立于题材快照存活（如蒸馏失败但信号已落）：两表各取
            # 自己的最新轮次，外层时间戳取两者较新者（展示「更新于」用）。
            latest = conn.execute(
                """SELECT trade_date, captured_at FROM tgb_intraday_themes
                   ORDER BY captured_at DESC LIMIT 1""").fetchone()
            latest_sig = conn.execute(
                """SELECT trade_date, captured_at FROM tgb_intraday_signals
                   ORDER BY captured_at DESC LIMIT 1""").fetchone()
            web_latest = conn.execute(
                """SELECT trade_date, updated_at FROM tgb_web_reports
                   ORDER BY updated_at DESC LIMIT 1""").fetchone()
            if not (latest or latest_sig or web_latest):
                return {"available": False, "trade_date": "", "captured_at": "",
                        "themes": [], "signals": [], "web_report": ""}
            stamps = [r["captured_at"] for r in (latest, latest_sig) if r]
            captured_at = max(stamps) if stamps else web_latest["updated_at"]
            td_iso = (latest or latest_sig or web_latest)["trade_date"]
            themes = [dict(r) for r in conn.execute(
                """SELECT material_name, sort, sort_history, rank_jump,
                          amount_ratio, limit_ups, up_num, down_num,
                          popular_value, popular_rank, dragon_code,
                          dragon_name, dragon_label, rate_label, score
                   FROM tgb_intraday_themes
                   WHERE trade_date=? AND captured_at=?
                   ORDER BY score DESC, popular_value DESC NULLS LAST""",
                (td_iso, captured_at)).fetchall()]
            signals = [dict(r) for r in conn.execute(
                """SELECT kind, name, score, strong, reason, narrative,
                          resonance, pushed, captured_at
                   FROM tgb_intraday_signals
                   WHERE trade_date=?
                   ORDER BY strong DESC, score DESC""", (td_iso,)).fetchall()]
            web_row = conn.execute(
                """SELECT report FROM tgb_web_reports WHERE trade_date=?""",
                (td_iso,)).fetchone()
        return {"available": True, "trade_date": td_iso,
                "captured_at": captured_at, "themes": themes,
                "signals": signals, "web_report": web_row["report"] if web_row else ""}
    except Exception:
        logger.exception("tgb_intraday_snapshot_failed")
        return {"available": False, "trade_date": "", "captured_at": "",
                "themes": [], "signals": [], "web_report": ""}


if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1 and sys.argv[1] == "sync":
        print(json.dumps(sync_intraday(), ensure_ascii=False, indent=1))
    else:
        print(json.dumps(get_intraday_snapshot(), ensure_ascii=False, indent=1))
