"""财经快讯多源直连采集、巨潮 T0 法定公告与个股行情/连板身位富化（2026-12-20 P0+P1）。

设计原则（对齐 docs/data-source-stability-2026-10-19.md 与架构宪法）：
1. 全部采用公开免费 HTTP 接口，零反爬绕过、零第三方单点锁定；
2. 每个信源拥有独立熔断桶（连续失败 3 次冷却 180s，半开单探针），互不连坐；
3. 原生重要级（importance_level: 0=普通, 1=编辑红标/重要, 2=特级突发）在各直连源入口提取，
   彻底恢复此前经 NewsNow 聚合被丢弃的财联社/金十/见闻/东财/同花顺/新浪/格隆汇原生分级；
4. 巨潮法定公告（source_tier="T0"）采用 PIT 时间戳夹紧：次日见报公告（announcementTime > now）
   把入库 timestamp 夹紧至 now_ms，正文标注「次日见报（YYYY-MM-DD）」，防止破坏 before_ms 与今日窗；
5. 个股芯片行情走三族稳源腾讯 qt.gtimg.cn（带行情真实日期 quote_date 披露），
   连板身位纯读本地 market_limit_snapshots 尾桶（零额外上游请求）。
"""
from __future__ import annotations

import html
import json
import logging
import os
import re
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
from contextlib import closing
from datetime import datetime, timedelta, timezone

import db

logger = logging.getLogger(__name__)

_CN_TZ = timezone(timedelta(hours=8))
_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
_MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)

# ---------------- 直连端点常量 ----------------
_CLS_DIRECT_URL = (
    "https://m.cls.cn/nodeapi/telegraphs"
    "?refresh_type=1&rn=40&last_time=&app=CailianpressWeb&sv=7.7.5"
)
_JIN10_DIRECT_URL = "https://flash-api.jin10.com/get_flash_list?channel=-8200&vip=1"
_WSCN_DIRECT_URLS = (
    "https://api-one-wscn.awtmt.com/apiv1/content/lives?channel=global-channel&limit=50",
    "https://api-one.wallstcn.com/apiv1/content/lives?channel=global-channel&limit=50",
)
_THS_724_URL = (
    "https://news.10jqka.com.cn/tapp/news/push/stock/"
    "?page=1&tag=&track=website&pagesize=40"
)
_SINA_724_URL = (
    "https://zhibo.sina.com.cn/api/zhibo/feed"
    "?page=1&page_size=40&zhibo_id=152&tag_id=0&dire=f&dpc=1"
)
_GELONGHUI_DIRECT_URL = (
    "https://www.gelonghui.com/api/live-channels/all/lives/v4?category=all&limit=40"
)
_CNINFO_QUERY_URL = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
_CNINFO_PDF_BASE = "https://static.cninfo.com.cn/"

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_BRACKET_TITLE_RE = re.compile(r"^\s*【([^】]{2,100})】\s*(.*)$", re.S)
_A_SHARE_CODE_RE = re.compile(r"^\d{6}$")

# 巨潮法定公告高影响事项词：命中即标原生重要级 importance_level=1（仅作分级，不替代风控方向）
_CNINFO_IMPORTANT_RE = re.compile(
    r"(立案|行政处罚|问询函|监管函|关注函|警示函|澄清|减持|司法冻结|轮候冻结|"
    r"退市|终止上市|风险提示|异常波动|严重异常波动|停牌|复牌|"
    r"重大资产重组|发行股份购买|要约收购|控股权变更|实际控制人变更|"
    r"回购|增持|中标|重大合同|战略合作|业绩预增|业绩预告|业绩快报|扭亏|预亏|首亏|"
    r"向特定对象发行|定增|股权激励|获批|注册证|重整)"
)


def _clean_html(text: str) -> str:
    if not text:
        return ""
    unescaped = html.unescape(str(text))
    cleaned = _HTML_TAG_RE.sub("", unescaped)
    return re.sub(r"\s+", " ", cleaned).strip()


def _split_bracket_title(raw_text: str) -> tuple[str, str]:
    """把【标题】正文 格式拆成 (title, detail)；无【】时首句截断作标题。"""
    clean = _clean_html(raw_text)
    if not clean:
        return "", ""
    m = _BRACKET_TITLE_RE.match(clean)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    if len(clean) <= 90:
        return clean, ""
    for sep in ("。", "！", "？", "；"):
        idx = clean.find(sep)
        if 10 <= idx <= 90:
            return clean[:idx + 1].strip(), clean[idx + 1:].strip()
    return clean[:88].strip() + "…", clean


def _ts_to_cn_str(ts_ms: int) -> str:
    if ts_ms <= 0:
        return ""
    return datetime.fromtimestamp(ts_ms / 1000.0, _CN_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _sec_code_to_ts_code(code: str) -> str:
    clean = str(code or "").strip()
    if not _A_SHARE_CODE_RE.match(clean):
        return clean
    if clean.startswith(("6", "9")):
        if clean.startswith("92"):
            return f"{clean}.BJ"
        return f"{clean}.SH"
    if clean.startswith(("8", "4")):
        return f"{clean}.BJ"
    return f"{clean}.SZ"


def _http_get_json(url: str, *, headers: dict[str, str] | None = None, timeout: float = 6.0) -> dict | list:
    req_headers = {"Accept": "application/json", "User-Agent": _BROWSER_UA}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _http_post_form_json(
    url: str,
    form_data: dict[str, str],
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 8.0,
) -> dict:
    encoded = urllib.parse.urlencode(form_data).encode("utf-8")
    req_headers = {
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        "User-Agent": _BROWSER_UA,
    }
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=encoded, headers=req_headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


# ---------------- 分源独立熔断桶（互不连坐） ----------------
_CIRCUIT_FAIL_THRESHOLD = 3
_CIRCUIT_COOLDOWN_SECONDS = 180.0
_CIRCUIT_LOCK = threading.Lock()
_CIRCUITS: dict[str, dict] = {}


def reset_source_circuits() -> None:
    with _CIRCUIT_LOCK:
        _CIRCUITS.clear()


def circuit_allow(source_id: str, *, now: float | None = None) -> bool:
    """分源熔断放行判定：冷却期内拦截；冷却到期放行单次半开探针。"""
    t = time.monotonic() if now is None else float(now)
    with _CIRCUIT_LOCK:
        st = _CIRCUITS.get(source_id)
        if not st:
            return True
        open_until = float(st.get("open_until") or 0.0)
        if open_until <= 0.0:
            return True
        if t < open_until:
            return False
        if st.get("half_open_in_flight"):
            return False
        st["half_open_in_flight"] = True
        return True


def circuit_record_ok(source_id: str, *, latency_ms: float = 0.0, count: int = 0) -> None:
    with _CIRCUIT_LOCK:
        _CIRCUITS[source_id] = {
            "failures": 0,
            "open_until": 0.0,
            "half_open_in_flight": False,
            "last_ok_at": datetime.now(_CN_TZ).strftime("%Y-%m-%d %H:%M:%S"),
            "last_error": "",
            "last_latency_ms": round(latency_ms, 1),
            "last_count": count,
        }


def circuit_record_fail(source_id: str, err: str, *, now: float | None = None) -> None:
    t = time.monotonic() if now is None else float(now)
    with _CIRCUIT_LOCK:
        st = _CIRCUITS.setdefault(source_id, {"failures": 0, "open_until": 0.0})
        failures = int(st.get("failures") or 0) + 1
        st["failures"] = failures
        st["half_open_in_flight"] = False
        st["last_error"] = str(err)[:160]
        if failures >= _CIRCUIT_FAIL_THRESHOLD:
            st["open_until"] = t + _CIRCUIT_COOLDOWN_SECONDS


def source_health_snapshot(*, now: float | None = None) -> dict[str, dict]:
    t = time.monotonic() if now is None else float(now)
    out: dict[str, dict] = {}
    with _CIRCUIT_LOCK:
        for sid, st in _CIRCUITS.items():
            open_until = float(st.get("open_until") or 0.0)
            cooling = open_until > t
            out[sid] = {
                "status": "cooling" if cooling else ("degraded" if int(st.get("failures") or 0) > 0 else "ok"),
                "failures": int(st.get("failures") or 0),
                "cooldown_remaining_sec": round(max(0.0, open_until - t), 1) if cooling else 0.0,
                "last_ok_at": st.get("last_ok_at") or "",
                "last_error": st.get("last_error") or "",
                "last_latency_ms": st.get("last_latency_ms") or 0.0,
                "last_count": st.get("last_count") or 0,
            }
    return out


# ---------------- 7 个直连快讯源 + 巨潮 T0 法定公告 ----------------
def fetch_cls_direct() -> list[dict]:
    """财联社移动端公开电报接口（免签名，完整保留原生 level=A/B/C 红标级别）。"""
    data = _http_get_json(
        _CLS_DIRECT_URL,
        headers={"User-Agent": _MOBILE_UA, "Referer": "https://m.cls.cn/telegraph"},
        timeout=6.0,
    )
    roll = ((data.get("data") or {}).get("roll_data") or []) if isinstance(data, dict) else []
    items: list[dict] = []
    for raw in roll:
        if not isinstance(raw, dict):
            continue
        raw_title = _clean_html(raw.get("title") or "")
        raw_brief = _clean_html(raw.get("brief") or raw.get("content") or "")
        if raw_title:
            title = raw_title
            detail = raw_brief
        else:
            title, detail = _split_bracket_title(raw_brief)
        if not title:
            continue
        ctime = raw.get("ctime")
        ts_ms = int(float(ctime) * 1000) if isinstance(ctime, (int, float)) and ctime > 0 else 0
        if ts_ms <= 0:
            continue
        raw_id = str(raw.get("id") or "").strip()
        level = str(raw.get("level") or "").strip().upper()
        imp = 2 if level == "A" else (1 if level == "B" else 0)
        url = str(raw.get("shareurl") or "").strip() or (f"https://www.cls.cn/detail/{raw_id}" if raw_id else "")
        items.append({
            "source": "财联社电报",
            "source_item_id": raw_id,
            "title": title,
            "detail": detail,
            "url": url,
            "pub_date": _ts_to_cn_str(ts_ms),
            "timestamp": ts_ms,
            "importance_level": imp,
            "source_tier": "T1",
        })
    return items


def fetch_jin10_direct() -> list[dict]:
    """金十数据官方快讯接口直连（免 Key，原生 important=0|1）。"""
    data = _http_get_json(
        _JIN10_DIRECT_URL,
        headers={
            "x-app-id": "SO1EJGmNgCtmpcPF",
            "x-version": "1.0.0",
            "Origin": "https://www.jin10.com",
            "Referer": "https://www.jin10.com/",
        },
        timeout=6.0,
    )
    rows = (data.get("data") or []) if isinstance(data, dict) else []
    items: list[dict] = []
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        inner = raw.get("data") or {}
        if not isinstance(inner, dict):
            continue
        raw_title = _clean_html(inner.get("title") or "")
        raw_content = _clean_html(inner.get("content") or "")
        if not raw_title and not raw_content:
            continue
        if raw_title:
            title, detail = raw_title, raw_content
        else:
            title, detail = _split_bracket_title(raw_content)
        if not title:
            continue
        dt_str = str(raw.get("time") or "").strip()
        ts_ms = 0
        try:
            ts_ms = int(
                datetime.strptime(dt_str, "%Y-%m-%d %H:%M:%S")
                .replace(tzinfo=_CN_TZ)
                .timestamp()
                * 1000
            )
        except ValueError:
            pass
        if ts_ms <= 0:
            continue
        raw_id = str(raw.get("id") or "").strip()
        imp = 1 if int(raw.get("important") or 0) >= 1 else 0
        items.append({
            "source": "金十数据",
            "source_item_id": raw_id,
            "title": title,
            "detail": detail,
            "url": f"https://www.jin10.com/flash/{raw_id}" if raw_id else "",
            "pub_date": dt_str,
            "timestamp": ts_ms,
            "importance_level": imp,
            "source_tier": "T1",
        })
    return items


def fetch_wallstreetcn_direct() -> list[dict]:
    """华尔街见闻官方快讯直连（优先 CDN 域名 awtmt，保留原生 score>=2 重要标）。"""
    last_exc: Exception | None = None
    data = None
    for endpoint in _WSCN_DIRECT_URLS:
        try:
            data = _http_get_json(
                endpoint,
                headers={"Referer": "https://wallstreetcn.com/"},
                timeout=6.0,
            )
            break
        except Exception as exc:
            last_exc = exc
    if data is None:
        raise last_exc or RuntimeError("wallstreetcn_direct_failed")

    rows = ((data.get("data") or {}).get("items") or []) if isinstance(data, dict) else []
    items: list[dict] = []
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        raw_title = _clean_html(raw.get("title") or "")
        raw_content = _clean_html(raw.get("content_text") or raw.get("content") or "")
        if raw_title:
            title, detail = raw_title, raw_content
        else:
            title, detail = _split_bracket_title(raw_content)
        if not title:
            continue
        ts_s = raw.get("display_time")
        ts_ms = int(float(ts_s) * 1000) if isinstance(ts_s, (int, float)) and ts_s > 0 else 0
        if ts_ms <= 0:
            continue
        raw_uri = str(raw.get("uri") or "").strip()
        raw_id = str(raw.get("id") or raw_uri or "").strip()
        score = int(raw.get("score") or 1)
        imp = 2 if score >= 3 else (1 if score >= 2 else 0)
        items.append({
            "source": "华尔街见闻",
            "source_item_id": raw_id,
            "title": title,
            "detail": detail,
            "url": raw_uri,
            "pub_date": _ts_to_cn_str(ts_ms),
            "timestamp": ts_ms,
            "importance_level": imp,
            "source_tier": "T1",
        })
    return items


def fetch_ths_724_direct() -> list[dict]:
    """同花顺 7×24 快讯直连（免 Key，color='2' 对应原生红标）。"""
    data = _http_get_json(
        _THS_724_URL,
        headers={"Referer": "https://news.10jqka.com.cn/realtimenews.html"},
        timeout=6.0,
    )
    rows = ((data.get("data") or {}).get("list") or []) if isinstance(data, dict) else []
    items: list[dict] = []
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        title = _clean_html(raw.get("title") or "")
        detail = _clean_html(raw.get("digest") or "")
        if not title:
            continue
        raw_ts = raw.get("ctime") or raw.get("rtime")
        try:
            ts_val = float(raw_ts)
        except (TypeError, ValueError):
            ts_val = 0.0
        ts_ms = int(ts_val * 1000) if 0 < ts_val < 1e12 else int(ts_val)
        if ts_ms <= 0:
            continue
        raw_id = str(raw.get("seq") or raw.get("id") or "").strip()
        imp = 1 if str(raw.get("color") or "1").strip() == "2" else 0
        items.append({
            "source": "同花顺7×24",
            "source_item_id": raw_id,
            "title": title,
            "detail": detail,
            "url": str(raw.get("url") or raw.get("shareUrl") or "").strip(),
            "pub_date": _ts_to_cn_str(ts_ms),
            "timestamp": ts_ms,
            "importance_level": imp,
            "source_tier": "T1",
        })
    return items


def fetch_sina_724_direct() -> list[dict]:
    """新浪财经 7×24 快讯直连（免 Key，焦点标签/置顶标为原生重要）。"""
    data = _http_get_json(
        _SINA_724_URL,
        headers={"Referer": "https://finance.sina.com.cn/7x24/"},
        timeout=6.0,
    )
    rows = (
        ((((data.get("result") or {}).get("data") or {}).get("feed") or {}).get("list") or [])
        if isinstance(data, dict)
        else []
    )
    items: list[dict] = []
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        title, detail = _split_bracket_title(raw.get("rich_text") or "")
        if not title:
            continue
        dt_str = str(raw.get("create_time") or "").strip()
        ts_ms = 0
        try:
            ts_ms = int(
                datetime.strptime(dt_str, "%Y-%m-%d %H:%M:%S")
                .replace(tzinfo=_CN_TZ)
                .timestamp()
                * 1000
            )
        except ValueError:
            pass
        if ts_ms <= 0:
            continue
        tags = raw.get("tag") or []
        tag_names = {
            str(t.get("name") or "").strip()
            for t in tags
            if isinstance(t, dict)
        }
        imp = 1 if (int(raw.get("top_value") or 0) > 0 or "焦点" in tag_names) else 0
        raw_id = str(raw.get("id") or "").strip()
        items.append({
            "source": "新浪7×24",
            "source_item_id": raw_id,
            "title": title,
            "detail": detail,
            "url": str(raw.get("docurl") or "").strip(),
            "pub_date": dt_str,
            "timestamp": ts_ms,
            "importance_level": imp,
            "source_tier": "T1",
        })
    return items


def fetch_gelonghui_direct() -> list[dict]:
    """格隆汇 7×24 直连（免 Key，level>=1 为原生重要）。"""
    data = _http_get_json(
        _GELONGHUI_DIRECT_URL,
        headers={"Referer": "https://www.gelonghui.com/live"},
        timeout=6.0,
    )
    rows = (data.get("result") or []) if isinstance(data, dict) else []
    items: list[dict] = []
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        raw_title = _clean_html(raw.get("title") or "")
        raw_content = _clean_html(raw.get("content") or "")
        if raw_title:
            title, detail = raw_title, raw_content
        else:
            title, detail = _split_bracket_title(raw_content)
        if not title:
            continue
        ts_val = raw.get("createTimestamp") or raw.get("updateTimestamp")
        try:
            ts_f = float(ts_val)
        except (TypeError, ValueError):
            ts_f = 0.0
        ts_ms = int(ts_f * 1000) if 0 < ts_f < 1e12 else int(ts_f)
        if ts_ms <= 0:
            continue
        route = str(raw.get("route") or "").strip()
        if route and route.startswith("/"):
            url = f"https://www.gelonghui.com{route}"
        else:
            url = route
        raw_id = str(raw.get("id") or "").strip()
        imp = 1 if int(raw.get("level") or 0) >= 1 else 0
        items.append({
            "source": "格隆汇",
            "source_item_id": raw_id,
            "title": title,
            "detail": detail,
            "url": url,
            "pub_date": _ts_to_cn_str(ts_ms),
            "timestamp": ts_ms,
            "importance_level": imp,
            "source_tier": "T1",
        })
    return items


def fetch_cninfo_t0_direct(*, page_size: int = 60, now_ms: float | None = None) -> list[dict]:
    """巨潮资讯法定公告直连（T0 级权威信披，覆沪深京全市场）。

    PIT 防前视守卫：晚间发布的次日见报公告 announcementTime 为次日 00:00:00，
    若直接当 timestamp 入库会导致 before_ms 与「今天」窗漏查；统一夹紧至
    min(announcementTime, now_ms)，并在正文保留「次日见报（YYYY-MM-DD）」标注。
    """
    cur_ms = float(now_ms) if now_ms is not None else time.time() * 1000.0
    data = _http_post_form_json(
        _CNINFO_QUERY_URL,
        {
            "pageNum": "1",
            "pageSize": str(page_size),
            "column": "szse",
            "tabName": "fulltext",
            "plate": "sz;sh;bj",
            "stock": "",
            "searchkey": "",
            "secid": "",
            "category": "",
            "trade": "",
            "seDate": "",
            "sortName": "",
            "sortType": "",
            "isHLtitle": "false",
        },
        headers={
            "Referer": "https://www.cninfo.com.cn/new/commonUrl/pageOfSearch?url=disclosure/list/search",
            "X-Requested-With": "XMLHttpRequest",
        },
        timeout=8.0,
    )
    anns = (data.get("announcements") or []) if isinstance(data, dict) else []
    items: list[dict] = []
    for raw in anns:
        if not isinstance(raw, dict):
            continue
        sec_code = str(raw.get("secCode") or "").strip()
        sec_name = _clean_html(raw.get("secName") or "")
        raw_title = _clean_html(raw.get("announcementTitle") or "")
        ann_id = str(raw.get("announcementId") or raw.get("id") or "").strip()
        if not raw_title or not sec_code or not _A_SHARE_CODE_RE.match(sec_code):
            continue
        try:
            ann_ms = int(float(raw.get("announcementTime") or 0))
        except (TypeError, ValueError):
            ann_ms = 0
        if ann_ms <= 0:
            ann_ms = int(cur_ms)
        ann_date = _ts_to_cn_str(ann_ms)[:10]
        is_next_day = ann_ms > cur_ms + 60_000
        eff_ts = int(min(ann_ms, cur_ms))
        adjunct = str(raw.get("adjunctUrl") or "").strip().lstrip("/")
        pdf_url = f"{_CNINFO_PDF_BASE}{adjunct}" if adjunct else ""
        ts_code = _sec_code_to_ts_code(sec_code)
        title = f"[{sec_name}] {raw_title}" if sec_name else raw_title
        prefix = f"次日见报（{ann_date}）" if is_next_day else f"法定公告（{ann_date}）"
        detail = f"{prefix} · {sec_name}({sec_code})" if sec_name else f"{prefix} · {sec_code}"
        imp = 1 if _CNINFO_IMPORTANT_RE.search(raw_title) else 0
        items.append({
            "source": "巨潮公告",
            "source_item_id": f"cninfo:{ann_id}" if ann_id else "",
            "title": title,
            "detail": detail,
            "url": pdf_url,
            "pub_date": _ts_to_cn_str(eff_ts),
            "timestamp": eff_ts,
            "importance_level": imp,
            "source_tier": "T0",
            "stock_hits": [{"ts_code": ts_code, "name": sec_name or sec_code}],
        })
    return items


# ---------------- 个股芯片富化：腾讯实时行情 + 本地连板身位 ----------------
_QUOTE_CACHE_LOCK = threading.Lock()
_QUOTE_CACHE: dict[str, tuple[float, dict]] = {}
_QUOTE_FAILED_AT = 0.0
_QUOTE_FAIL_COOLDOWN = 60.0

_STREAK_CACHE_LOCK = threading.Lock()
_STREAK_CACHE: tuple[float, str, dict[str, int]] = (0.0, "", {})


def _is_intraday_window(now: datetime | None = None) -> bool:
    ref = now or datetime.now(_CN_TZ)
    if ref.weekday() >= 5:
        return False
    mins = ref.hour * 60 + ref.minute
    return (9 * 60 + 15) <= mins <= (11 * 60 + 35) or (12 * 60 + 55) <= mins <= (15 * 60 + 5)


def _bare_code(code: str) -> str:
    clean = str(code or "").strip().upper()
    clean = re.sub(r"^(?:SH|SZ|BJ)", "", clean)
    return clean.split(".")[0]


def _tx_secid(code: str) -> str:
    c = _bare_code(code)
    if c.startswith(("8", "4", "92")):
        return f"bj{c}"
    if c.startswith("6"):
        return f"sh{c}"
    return f"sz{c}"


def _parse_tx_quote_date(raw_ts: str) -> str:
    digits = re.sub(r"\D", "", str(raw_ts or ""))
    if len(digits) >= 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return ""


def _fetch_tencent_chip_quotes(codes: list[str]) -> dict[str, dict]:
    """腾讯 qt.gtimg.cn 批量行情（三族稳源 ⭐⭐⭐），返回 bare_code -> {price, pct_chg, quote_date}。"""
    clean_codes = sorted({
        _bare_code(c) for c in codes if _A_SHARE_CODE_RE.match(_bare_code(c))
    })
    if not clean_codes:
        return {}
    out: dict[str, dict] = {}
    for offset in range(0, len(clean_codes), 60):
        chunk = clean_codes[offset:offset + 60]
        secids = ",".join(_tx_secid(c) for c in chunk)
        req = urllib.request.Request(
            f"https://qt.gtimg.cn/q={secids}",
            headers={"User-Agent": _BROWSER_UA, "Referer": "https://gu.qq.com/"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=3.5) as resp:
            raw = resp.read().decode("gbk", errors="replace")
        for line in raw.split(";"):
            line = line.strip()
            if not line or '="' not in line:
                continue
            body = line.split('="', 1)[1].rstrip('"')
            parts = body.split("~")
            if len(parts) < 33 or not parts[2]:
                continue
            code = str(parts[2]).strip()
            try:
                price = float(parts[3]) if parts[3] and parts[3] != "-" else None
            except ValueError:
                price = None
            try:
                pct = float(parts[32]) if parts[32] and parts[32] != "-" else None
            except ValueError:
                pct = None
            quote_date = _parse_tx_quote_date(parts[30]) if len(parts) > 30 else ""
            out[code] = {
                "price": price,
                "pct_chg": round(pct, 2) if pct is not None else None,
                "quote_date": quote_date,
            }
    return out


def get_stock_chip_quotes(codes: list[str], *, allow_network: bool = True) -> dict[str, dict]:
    """带盘中 15s / 非盘中 300s 缓存与失败冷却的个股芯片行情查询。"""
    global _QUOTE_FAILED_AT
    clean_codes = sorted({
        _bare_code(c) for c in codes if _A_SHARE_CODE_RE.match(_bare_code(c))
    })
    if not clean_codes:
        return {}
    now_mono = time.monotonic()
    ttl = 15.0 if _is_intraday_window() else 300.0
    result: dict[str, dict] = {}
    missing: list[str] = []
    with _QUOTE_CACHE_LOCK:
        for code in clean_codes:
            cached = _QUOTE_CACHE.get(code)
            if cached and now_mono - cached[0] < ttl:
                result[code] = dict(cached[1])
            else:
                missing.append(code)
        cooling = (now_mono - _QUOTE_FAILED_AT) < _QUOTE_FAIL_COOLDOWN

    # CI / 单元测试默认避免静默发外网，仅在明确允许或被单测 mock 时执行
    if not missing or not allow_network or cooling:
        return result
    if os.environ.get("TUSHARE_TOKEN") == "ci-test-token":
        return result

    try:
        fetched = _fetch_tencent_chip_quotes(missing)
    except Exception as exc:
        logger.warning("news_chip_quotes_failed err=%s", exc)
        with _QUOTE_CACHE_LOCK:
            _QUOTE_FAILED_AT = time.monotonic()
        return result

    ts_now = time.monotonic()
    with _QUOTE_CACHE_LOCK:
        for code, info in fetched.items():
            _QUOTE_CACHE[code] = (ts_now, dict(info))
            result[code] = dict(info)
    return result


def get_latest_limit_streaks() -> tuple[str, dict[str, int]]:
    """纯读本地 market_limit_snapshots 最新交易日尾桶连板身位（零上游请求）。"""
    global _STREAK_CACHE
    now_mono = time.monotonic()
    with _STREAK_CACHE_LOCK:
        cached_ts, cached_date, cached_map = _STREAK_CACHE
        if cached_ts > 0 and now_mono - cached_ts < 30.0:
            return cached_date, dict(cached_map)

    streak_date = ""
    streaks_out: dict[str, int] = {}
    try:
        with closing(db.get_conn()) as conn:
            has_tbl = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='market_limit_snapshots'"
            ).fetchone()
            if has_tbl:
                row = conn.execute(
                    """SELECT trade_date, streaks FROM market_limit_snapshots
                       WHERE direction = 'up'
                       ORDER BY trade_date DESC, bucket_ts DESC LIMIT 1"""
                ).fetchone()
                if row and row["streaks"]:
                    streak_date = str(row["trade_date"] or "")
                    parsed = json.loads(row["streaks"])
                    if isinstance(parsed, dict):
                        for raw_code, raw_cnt in parsed.items():
                            try:
                                cnt = int(raw_cnt)
                            except (TypeError, ValueError):
                                continue
                            if cnt <= 0:
                                continue
                            bare = _bare_code(str(raw_code))
                            if bare:
                                streaks_out[bare] = cnt
    except (sqlite3.Error, ValueError, TypeError) as exc:
        logger.debug("news_streak_snapshot_unavailable err=%s", exc)

    with _STREAK_CACHE_LOCK:
        _STREAK_CACHE = (time.monotonic(), streak_date, dict(streaks_out))
    return streak_date, streaks_out


def format_streak_label(streak: int | None) -> str:
    if not streak or streak <= 0:
        return ""
    return "首板" if streak == 1 else f"{streak}连板"


def enrich_stock_hits_market_context(
    items: list[dict],
    *,
    allow_network_quotes: bool = True,
) -> tuple[str, str]:
    """就地为条目内 stock_hits 附加即时涨跌幅、行情日期与连板身位，返回 (quote_date, streak_date)。"""
    codes: set[str] = set()
    for item in items:
        for hit in item.get("stock_hits") or []:
            if isinstance(hit, dict):
                code = _bare_code(str(hit.get("ts_code") or hit.get("symbol") or ""))
                if code:
                    codes.add(code)
    if not codes:
        streak_date, _ = get_latest_limit_streaks()
        return "", streak_date

    quotes = get_stock_chip_quotes(sorted(codes), allow_network=allow_network_quotes)
    streak_date, streaks = get_latest_limit_streaks()
    quote_date = ""
    for info in quotes.values():
        qd = str(info.get("quote_date") or "")
        if qd > quote_date:
            quote_date = qd

    for item in items:
        enriched_hits: list[dict] = []
        for hit in item.get("stock_hits") or []:
            if not isinstance(hit, dict):
                continue
            entry = dict(hit)
            bare = _bare_code(str(entry.get("ts_code") or entry.get("symbol") or ""))
            q = quotes.get(bare)
            if q:
                if q.get("pct_chg") is not None:
                    entry["pct_chg"] = q["pct_chg"]
                if q.get("price") is not None:
                    entry["price"] = q["price"]
                if q.get("quote_date"):
                    entry["quote_date"] = q["quote_date"]
            streak = streaks.get(bare)
            if streak:
                entry["limit_streak"] = streak
                entry["streak_label"] = format_streak_label(streak)
                if streak_date:
                    entry["streak_date"] = streak_date
            enriched_hits.append(entry)
        item["stock_hits"] = enriched_hits

    return quote_date, streak_date
