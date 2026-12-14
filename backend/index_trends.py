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
from urllib.error import HTTPError
from zoneinfo import ZoneInfo

import emhttp

logger = logging.getLogger(__name__)

_CN_TZ = ZoneInfo("Asia/Shanghai")

# ts_code（响应 code）→ 东财 secid → 展示名。指数 secid 与个股 secid 空间
# 不相交（上证指数 1.000001 ≠ 平安银行 0.000001），不与个股分时缓存冲突。
# 2026-12-08 拍板：补入上证50（000016.SH）权重防雷锚 + 中证1000（000852.SH）小盘题材锚。
_INDEXES: tuple[tuple[str, str, str], ...] = (
    ("000001.SH", "1.000001", "上证指数"),
    ("399001.SZ", "0.399001", "深证成指"),
    ("399006.SZ", "0.399006", "创业板指"),
    ("000016.SH", "1.000016", "上证50"),
    ("000852.SH", "1.000852", "中证1000"),
)

STYLE_SPREAD_THRESHOLD_PCT = 0.80  # 大小盘剪刀差显著阈值（%）


def _build_style_spread(indexes: list[dict]) -> dict | None:
    """大小盘风格剪刀差：中证1000 涨幅 − 上证50 涨幅（2026-12-08）。"""
    by_code = {str(item.get("code") or ""): item for item in indexes}
    small = by_code.get("000852.SH")
    large = by_code.get("000016.SH")
    if not small or not large:
        return None
    try:
        small_pct = float(small["pct_chg"])
        large_pct = float(large["pct_chg"])
    except (KeyError, TypeError, ValueError):
        return None
    spread = round(small_pct - large_pct, 2)
    if spread >= STYLE_SPREAD_THRESHOLD_PCT:
        regime, label = "small_lead", "小盘题材占优"
    elif spread <= -STYLE_SPREAD_THRESHOLD_PCT:
        regime, label = "large_lead", "权重压小盘"
    else:
        regime, label = "balanced", "大小盘均衡"
    return {
        "small_code": "000852.SH",
        "large_code": "000016.SH",
        "small_pct": round(small_pct, 2),
        "large_pct": round(large_pct, 2),
        "spread_pct": spread,
        "regime": regime,
        "label": label,
    }

# 与 stock_indicators._TRENDS_HOSTS 同款三主机回退（push2his 历史 + push2/
# push2delay 双主机）；HTTP 层完全走 emhttp 既有封装，不新写 HTTP 代码。
_TRENDS_HOSTS = (
    "https://push2his.eastmoney.com",
    "https://push2.eastmoney.com",
    "https://push2delay.eastmoney.com",
)

# 腾讯 minute 备源（2026-12-14 L2 审查收口）：统一走 emhttp.get_tx_minute_json
# （ifzq → proxy.finance.qq → web.ifzq 多域回退 + 分域 WAF 501 熔断，去东财 Referer）；
# 指数符号与个股同空间：上证 sh000001 / 深成 sz399001 / 创业板 sz399006 /
# 上证50 sh000016 / 中证1000 sh000852。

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
_CLOSED_CACHE_TTL_SECONDS = 300.0
# 2026-12-14 L2 审查修复：短负缓存（15s）+ singleflight 阻断 opening-signals 四连调与
# 并发轮询在故障期把请求放大 7.5× 持续续封腾讯云 WAF；过期后仍能快速自愈，不钉死 60s。
_DEGRADED_CACHE_TTL_SECONDS = 15.0
_cache_lock = threading.Lock()
_cache: tuple[float, dict] | None = None  # (写入时刻, payload；正常与降级同槽，清空 _cache 即全清)
_inflight_event: threading.Event | None = None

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
    payload = emhttp.get_tx_minute_json(tx_symbol, timeout=8)
    node = ((payload or {}).get("data") or {}).get(tx_symbol) or {}
    data_node = node.get("data") or {}
    points: list[dict] = []
    prev_cum_vol: float | None = None
    weighted_sum = 0.0
    total_dvol = 0.0
    price_sum = 0.0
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
        # 腾讯分钟线第 3 列为当日累计成交量（手），差分计算指数分时价量加权均线；
        # 不可用时退化为时间加权均价（绝不用成交额/成交量，指数口径不适用）。
        dvol = 0.0
        if len(parts) >= 3:
            try:
                cum_vol = float(parts[2])
                if prev_cum_vol is None:
                    dvol = max(cum_vol, 0.0)
                else:
                    dvol = max(cum_vol - prev_cum_vol, 0.0)
                prev_cum_vol = cum_vol
            except ValueError:
                pass
        if dvol > 0:
            weighted_sum += price * dvol
            total_dvol += dvol
        price_sum += price
        avg_price = (
            weighted_sum / total_dvol
            if total_dvol > 0
            else price_sum / (len(points) + 1)
        )
        points.append({"t": hh_mm, "price": price, "avg": round(avg_price, 2)})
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
    sums_by_date: dict[str, tuple[float, int]] = {}
    for line in data.get("trends") or []:
        parts = str(line).split(",")
        if len(parts) < 8:
            continue
        try:
            price = float(parts[2])
        except ValueError:
            continue
        stamp = parts[0]
        day_key = stamp[:10]
        prev_sum, prev_cnt = sums_by_date.get(day_key, (0.0, 0))
        cur_sum, cur_cnt = prev_sum + price, prev_cnt + 1
        sums_by_date[day_key] = (cur_sum, cur_cnt)
        try:
            raw_avg = float(parts[7])
            # 防御性校验：东财 avg 应贴近指数点位，异常（<=0 或偏离 >15%）则退化为简单均价
            avg_price = (
                raw_avg
                if raw_avg > 0 and abs(raw_avg - price) / max(price, 1e-6) <= 0.15
                else cur_sum / cur_cnt
            )
        except ValueError:
            avg_price = cur_sum / cur_cnt
        by_date.setdefault(day_key, []).append(
            {"t": stamp[-5:], "price": price, "avg": round(avg_price, 2)}
        )
    if not by_date:
        raise ValueError("trends 无可解析行")
    latest_day = max(by_date)
    return latest_day, by_date[latest_day]


def _short_err(exc: BaseException) -> str:
    if isinstance(exc, emhttp.EastmoneyCircuitOpen):
        return "东财熔断冷却"
    if isinstance(exc, emhttp.TencentCircuitOpen):
        return "腾讯分时熔断冷却"
    if isinstance(exc, HTTPError):
        return f"HTTP {exc.code}"
    return type(exc).__name__


def _is_paused_session(resolved_now: datetime) -> bool:
    """非连续竞价时段：周末、盘前(<09:15)、午休(11:31–12:59)、盘后(>=15:05)。"""
    hhmm = resolved_now.strftime("%H%M")
    return (
        resolved_now.weekday() >= 5
        or hhmm >= "1505"
        or hhmm < "0915"
        or "1131" <= hhmm <= "1259"
    )


def _cache_ttl_for(cached_payload: dict, resolved_now: datetime) -> float:
    if cached_payload.get("degraded") is not None:
        return _DEGRADED_CACHE_TTL_SECONDS
    if _is_paused_session(resolved_now):
        hhmm = resolved_now.strftime("%H%M")
        # 15:05 收盘缓冲刚过时若缓存仍是 live 态，维持 60s 以便尽快刷新终态 closed；
        # 午休或已落定 closed 终态一律走 300s，避免下游显式传 now=as_of 把缓存退化回 60s。
        if cached_payload.get("session") == "closed" or "1131" <= hhmm <= "1259":
            return _CLOSED_CACHE_TTL_SECONDS
    return _CACHE_TTL_SECONDS


def _degraded(
    reasons: list[str],
    now: datetime,
    details: list[str] | None = None,
) -> dict:
    """降级 payload：与完整负载同构（degraded parity），indexes 空、不补零。"""
    unique_details = list(dict.fromkeys(d for d in (details or []) if d))
    detail_text = "；".join(unique_details[:2])
    if any(r.startswith("date_mismatch:") for r in reasons):
        note = "指数分时跨日失配（各指数返回交易日不一致），不补零不伪造线，请稍后重试"
    elif detail_text:
        note = f"指数分时源不可用（{detail_text}），不补零不伪造线，请稍后重试"
    else:
        note = "指数分时源不可用（东财 trends2 与腾讯 minute 备源均故障），不补零不伪造线，请稍后重试"
    degraded_block: dict = {
        "reason": reasons[0] if reasons else "fetch_failed",
        "reasons": list(reasons) or ["fetch_failed"],
        "note": note,
    }
    if detail_text:
        degraded_block["detail"] = detail_text
    return {
        "source": SOURCE,
        "source_note": SOURCE_NOTE,
        "session": "closed",
        "trade_date": "",
        "indexes": [],
        "style_spread": None,
        "degraded": degraded_block,
        "generated_at": now.isoformat(timespec="seconds"),
    }


def get_index_trends(now: datetime | None = None) -> dict:
    """五指数分时主入口（盘中 60s / 午休与盘后 300s / 降级 15s 短负缓存 + singleflight 防雪崩）。"""
    global _cache, _inflight_event
    from concurrent.futures import ThreadPoolExecutor

    resolved_now = (now or datetime.now(_CN_TZ)).astimezone(_CN_TZ)
    while True:
        with _cache_lock:
            cached = _cache
            if cached and time.monotonic() - cached[0] < _cache_ttl_for(cached[1], resolved_now):
                return cached[1]
            waiter = _inflight_event
            if waiter is None:
                my_event = threading.Event()
                _inflight_event = my_event
                break
        if not waiter.wait(timeout=20.0):
            with _cache_lock:
                cached = _cache
                if cached and time.monotonic() - cached[0] < _cache_ttl_for(cached[1], resolved_now):
                    return cached[1]
            return _degraded(["inflight_timeout"], resolved_now, ["上游并发等待超时"])

    def _fetch_one(spec: tuple[str, str, str]):
        ts_code, secid, name = spec
        item_source = SOURCE
        em_exc: Exception | None = None
        try:
            try:
                data = _fetch_index_trend(secid)
                trade_day, points = _parse_trend_lines(data)
                prev_close = float(data.get("preClose") or 0)
                if prev_close <= 0:
                    raise ValueError("preClose 缺失/非法，涨跌幅不可算")
            except Exception as err:
                em_exc = err
                trade_day, points, prev_close = _fetch_index_trend_tx(ts_code)
                item_source = SOURCE_TENCENT
                logger.info(
                    "index_trends_tx_backup code=%s em_err=%s", ts_code, em_exc,
                )
            last = points[-1]["price"]
            last_avg = points[-1].get("avg")
            return (
                {
                    "code": ts_code,
                    "name": name,
                    "points": points,
                    "last": last,
                    "avg": last_avg,
                    "prev_close": prev_close,
                    "pct_chg": round((last / prev_close - 1) * 100, 2),
                },
                trade_day,
                item_source,
                None,
                None,
            )
        except Exception as exc:  # noqa: BLE001
            detail = (
                f"东财:{_short_err(em_exc)} / 腾讯:{_short_err(exc)}"
                if em_exc is not None
                else _short_err(exc)
            )
            logger.warning(
                "index_trends_fetch_failed code=%s em_err=%s tx_err=%s",
                ts_code, em_exc, exc,
            )
            return (None, None, None, f"{ts_code}:fetch_failed", detail)

    try:
        results: list[dict] = []
        days: set[str] = set()
        used_sources: set[str] = set()
        reasons: list[str] = []
        details: list[str] = []
        with ThreadPoolExecutor(max_workers=len(_INDEXES)) as pool:
            for item, trade_day, item_source, err, detail in pool.map(_fetch_one, _INDEXES):
                if item is not None:
                    results.append(item)
                    if trade_day:
                        days.add(trade_day)
                    if item_source:
                        used_sources.add(item_source)
                elif err:
                    reasons.append(err)
                    if detail:
                        details.append(detail)

        # 五指数必须同一交易日：单源滞留昨日（跨日混线）不许合成一条「大盘」
        if len(days) > 1:
            reasons.append(f"date_mismatch:{','.join(sorted(days))}")
        if reasons or not results:
            payload = _degraded(reasons, resolved_now, details)
        else:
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
            final_indexes = [{**item, "session": session} for item in results]
            payload = {
                "source": source_value,
                "source_note": _SOURCE_NOTES[source_value],
                "session": session,
                "trade_date": trade_day,
                "indexes": final_indexes,
                "style_spread": _build_style_spread(final_indexes),
                "degraded": None,
                "generated_at": resolved_now.isoformat(timespec="seconds"),
            }
        with _cache_lock:
            _cache = (time.monotonic(), payload)
        return payload
    finally:
        with _cache_lock:
            if _inflight_event is my_event:
                _inflight_event = None
        my_event.set()
