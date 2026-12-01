"""三指数盘中分时条（03 作战一屏 · 阶段 2，2026-10-02）。

上证指数 / 深证成指 / 创业板指最近一个交易时段的 1 分钟分时（东财
trends2，secid 索引口径）。指数盘中行情此前显式留白（前端
StyleIndexesStrip 注释「盘中价以看盘软件为准」），本端点是「作战一屏」
任务**唯一获批的新上游**——盘中决策刚需获批新增这一路，SSE 事件总线
立项后直接复用，不再扩第二批。

口径（design.md 阶段 2 拍板 + 阶段 2 遗留补丁 2026-10-02）：
- session=live：数据末点日期=今天且未过 15:05（当日线仍在走）；
- session=closed：非交易时段，trends2(ndays=1) 自然返回最近交易日全天线
  （数据自身带日期，无需交易日历——源返回哪天就是最近交易日）；
- 东财 trends2 主源 → 腾讯 minute 备源（逐指数回退；东财 urllib 被掐连时
  自愈——先例：stock_indicators._fetch_tx_minute 个股分时同款跨厂冗余，
  沿用既有 emhttp 封装与 ifzq minute 接口，不算新上游）。备源命中时顶层
  source 标注 tencent，混供标注 eastmoney+tencent；
- 失败/失配降级：HTTP 200 + degraded{reason}（market-source-degradation
  spec 的 degraded parity：降级与完整负载同构；任一指数双源全败或三指数
  交易日不一致整条降级，不补零、不半指数混真）；
- 60s 内存缓存贴既有模块级 TTL 缓存模式（stock_indicators._trends_cache
  同款：只缓存成功结果，失败/降级不落缓存——上游恢复即自愈）。
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import emhttp

logger = logging.getLogger(__name__)

_CN_TZ = ZoneInfo("Asia/Shanghai")

# ts_code（响应 code）→ 东财 secid → 展示名。指数 secid 与个股 secid 空间
# 不相交（上证指数 1.000001 ≠ 平安银行 0.000001），不与个股分时缓存冲突。
_INDEXES: tuple[tuple[str, str, str], ...] = (
    ("000001.SH", "1.000001", "上证指数"),
    ("399001.SZ", "0.399001", "深证成指"),
    ("399006.SZ", "0.399006", "创业板指"),
)

# 与 stock_indicators._TRENDS_HOSTS 同款三主机回退（push2his 历史 + push2/
# push2delay 双主机）；HTTP 层完全走 emhttp 既有封装，不新写 HTTP 代码。
_TRENDS_HOSTS = (
    "https://push2his.eastmoney.com",
    "https://push2.eastmoney.com",
    "https://push2delay.eastmoney.com",
)

# 腾讯 minute 备源（2026-09-30 实测：东财 push2 对本进程 TLS 指纹全天掐连，
# urllib 全被 RemoteDisconnected——个股侧已回退腾讯）。备源沿用既有封装与
# 接口（先例：stock_indicators._TX_MINUTE_URL / _fetch_tx_minute），不算
# 新上游；指数符号与个股同空间：上证 sh000001 / 深成 sz399001 / 创业板
# sz399006（与东财 secid 的 1.000001 指数口径一一对应）。
_TX_MINUTE_URL = "https://web.ifzq.gtimg.cn/appstock/app/minute/query"

SOURCE = "eastmoney"
SOURCE_TENCENT = "tencent"
SOURCE_MIXED = "eastmoney+tencent"
SOURCE_NOTE = "东财 trends2 分时（作战一屏唯一获批新上游）；非交易时段为最近交易日全天线"
# 完整负载的 source_note 随实际命中的源走（降级负载恒用主源口径——失败时
# 无从谈起命中哪个源，degraded parity 只要求字段在场）
_SOURCE_NOTES = {
    SOURCE: SOURCE_NOTE,
    SOURCE_TENCENT: "腾讯 minute 分时（东财掐连备源，先例：个股分时同款跨厂冗余）；非交易时段为最近交易日全天线",
    SOURCE_MIXED: "东财 trends2 + 腾讯 minute 备源混供（部分指数东财掐连走备源）；非交易时段为最近交易日全天线",
}

_CACHE_TTL_SECONDS = 60.0
_cache_lock = threading.Lock()
_cache: tuple[float, dict] | None = None  # (写入时刻, 完整 payload)

# 当日线可能仍在走的截止时刻：15:00 收盘 +5 分钟缓冲（对齐 5 分钟桶快照惯例）
_LIVE_CUTOFF_HHMM = "1505"


def _fetch_index_trend(secid: str) -> dict:
    """单指数 trends2（ndays=1：盘中=当日已走线，盘后=最近交易日全天线）。"""
    def _has_trends(payload: dict) -> None:
        data = payload.get("data")
        if not (isinstance(data, dict) and data.get("trends")):
            raise ValueError("empty trends")

    payload = emhttp.get_json_first_ok(
        [f"{host}/api/qt/stock/trends2/get" for host in _TRENDS_HOSTS],
        params={
            "secid": secid,
            "fields1": "f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13",
            "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
            "iscr": "0",
            "ndays": "1",
        },
        timeout=8,
        validate=_has_trends,
    )
    return payload.get("data") or {}


def _tx_symbol(ts_code: str) -> str:
    """ts_code → 腾讯符号：000001.SH→sh000001 / 399001.SZ→sz399001。"""
    code, _, suffix = str(ts_code).partition(".")
    return f"{'sh' if suffix.upper() == 'SH' else 'sz'}{code}"


def _fetch_index_trend_tx(ts_code: str) -> tuple[str, list[dict], float]:
    """腾讯 minute 备源单指数：返回 (交易日ISO, [{t,price}], 昨收)，失败抛异常。

    行格式与个股同款 "HHMM 价格 成交量(手) 成交额(元)"（解析口径照贴
    stock_indicators._parse_tx_minute_rows 先例，指数同样只留 09:30-15:00
    连续竞价分钟）；昨收取 qt 数组第 4 位（qt[4]，与个股 _fetch_tx_minute
    同位）。昨收缺失/非法即抛错——涨跌幅不可算的线不冒充成功（零补零）。
    """
    tx_symbol = _tx_symbol(ts_code)
    payload = emhttp.get_json(_TX_MINUTE_URL, params={"code": tx_symbol}, timeout=8)
    node = ((payload or {}).get("data") or {}).get(tx_symbol) or {}
    data_node = node.get("data") or {}
    points: list[dict] = []
    for line in data_node.get("data") or []:
        parts = str(line).split()
        if len(parts) < 2:
            continue
        try:
            hhmm = f"{int(parts[0]):04d}"
            price = float(parts[1])
        except ValueError:
            continue
        hh_mm = f"{hhmm[:2]}:{hhmm[2:]}"
        if not ("09:30" <= hh_mm <= "15:00"):
            continue
        points.append({"t": hh_mm, "price": price})
    date_compact = str(data_node.get("date") or "")
    if not points or len(date_compact) != 8:
        raise ValueError("empty tx index minute data")
    qt = ((node.get("qt") or {}).get(tx_symbol)) or []
    try:
        prev_close = float(qt[4])
    except (ValueError, TypeError, IndexError):
        raise ValueError("tx qt prev_close missing") from None
    if prev_close <= 0:
        raise ValueError("tx prev_close invalid")
    trade_day = f"{date_compact[:4]}-{date_compact[4:6]}-{date_compact[6:]}"
    return trade_day, points, prev_close


def _parse_trend_lines(data: dict) -> tuple[str, list[dict]]:
    """trends2 行 → (交易日ISO, [{t,price}])。

    行格式与个股分时同源："YYYY-MM-DD HH:MM,open,price,high,low,vol,amount,avg"
    （price=parts[2]，见 stock_indicators.get_stock_intraday）。ndays=1 正常
    只含一日；防御性按日分组取最新日，异常多日不混线。
    """
    by_date: dict[str, list[dict]] = {}
    for line in data.get("trends") or []:
        parts = str(line).split(",")
        if len(parts) < 8:
            continue
        try:
            price = float(parts[2])
        except ValueError:
            continue
        stamp = parts[0]
        by_date.setdefault(stamp[:10], []).append({"t": stamp[-5:], "price": price})
    if not by_date:
        raise ValueError("trends 无可解析行")
    latest_day = max(by_date)
    return latest_day, by_date[latest_day]


def _degraded(reasons: list[str], now: datetime) -> dict:
    """降级 payload：与完整负载同构（degraded parity），indexes 空、不补零。"""
    return {
        "source": SOURCE,
        "source_note": SOURCE_NOTE,
        "session": "closed",
        "trade_date": "",
        "indexes": [],
        "degraded": {
            "reason": reasons[0] if reasons else "fetch_failed",
            "reasons": list(reasons) or ["fetch_failed"],
            "note": "指数分时源不可用（东财 trends2 与腾讯 minute 备源均故障），不补零不伪造线，请稍后重试",
        },
        "generated_at": now.isoformat(timespec="seconds"),
    }


def get_index_trends(now: datetime | None = None) -> dict:
    """三指数分时主入口（60s 内存缓存；失败/失配返回同构 degraded）。"""
    global _cache
    resolved_now = (now or datetime.now(_CN_TZ)).astimezone(_CN_TZ)
    with _cache_lock:
        cached = _cache
    if cached and time.monotonic() - cached[0] < _CACHE_TTL_SECONDS:
        return cached[1]

    results: list[dict] = []
    days: set[str] = set()
    used_sources: set[str] = set()
    reasons: list[str] = []
    for ts_code, secid, name in _INDEXES:
        item_source = SOURCE
        try:
            try:
                data = _fetch_index_trend(secid)
                trade_day, points = _parse_trend_lines(data)
                prev_close = float(data.get("preClose") or 0)
                if prev_close <= 0:
                    raise ValueError("preClose 缺失/非法，涨跌幅不可算")
            except Exception as em_exc:
                # 东财挂（掐连/空线/昨收缺失）→ 腾讯 minute 备源逐指数回退
                # （先例：stock_indicators.get_stock_intraday 同款优先级）
                trade_day, points, prev_close = _fetch_index_trend_tx(ts_code)
                item_source = SOURCE_TENCENT
                logger.info(
                    "index_trends_tx_backup code=%s em_err=%s", ts_code, em_exc,
                )
            last = points[-1]["price"]
            days.add(trade_day)
            used_sources.add(item_source)
            results.append({
                "code": ts_code,
                "name": name,
                "points": points,
                "last": last,
                "prev_close": prev_close,
                "pct_chg": round((last / prev_close - 1) * 100, 2),
            })
        except Exception as exc:  # noqa: BLE001 - 双源全败进降级 reasons
            logger.warning("index_trends_fetch_failed code=%s err=%s", ts_code, exc)
            reasons.append(f"{ts_code}:fetch_failed")

    # 三指数必须同一交易日：单源滞留昨日（跨日混线）不许合成一条「大盘」
    if len(days) > 1:
        reasons.append(f"date_mismatch:{','.join(sorted(days))}")
    if reasons or not results:
        return _degraded(reasons, resolved_now)

    source_value = (
        next(iter(used_sources)) if len(used_sources) == 1 else SOURCE_MIXED
    )
    trade_day = next(iter(days))
    session = (
        "live"
        if trade_day == resolved_now.strftime("%Y-%m-%d")
        and resolved_now.strftime("%H%M") <= _LIVE_CUTOFF_HHMM
        else "closed"
    )
    payload = {
        "source": source_value,
        "source_note": _SOURCE_NOTES[source_value],
        "session": session,
        "trade_date": trade_day,
        "indexes": [{**item, "session": session} for item in results],
        "degraded": None,
        "generated_at": resolved_now.isoformat(timespec="seconds"),
    }
    with _cache_lock:
        _cache = (time.monotonic(), payload)
    return payload
