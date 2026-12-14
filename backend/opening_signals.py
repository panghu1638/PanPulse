"""开盘预警带（2026-10-17 下杀蒸馏 #2/#3/#4 打包）。

三信号（规则 v1 全部量化，见 design-opening-band.md §2）：
- 盟主低开：昨日涨停池前3席（lbc+封单额）今竞价/开盘表现——空空龙
  7.17/8.19/9.28/10-15 四次开盘定性退潮的同一信号族
- 辨识度补跌潮：今跌停池 ∩ 昨涨停池，10:00 前首次跌停计数（9-28 案例
  1 分钟内十只秒跌停）
- 强趋红开：近10日累计涨幅 top50 的开盘红盘占比——橘子洲 10-16
  「强趋全线红开=进攻环境」口径

盘中 60s 缓存；任一原料失败只降级对应块（market-source-degradation 规范）。
"""
from __future__ import annotations

import logging
from contextlib import closing
from datetime import datetime
import re

from fastapi import APIRouter, Query

from db import get_conn

logger = logging.getLogger("opening_signals")

router = APIRouter()

RULE_VERSION = 1
LEADER_SEATS = 3
DEEP_LOW_OPEN_PCT = -2.0
INTRA_WEAK_DROP_PCT = 1.0
WAVE_TIME_GATE = "10:00"
WAVE_SEVERE_COUNT = 3
WAVE_SEVERE_LIANBAN = 2
TREND_WINDOW_DAYS = 10
TREND_MIN_PRESENT = 6
TREND_POOL_SIZE = 50
TREND_MIN_PRICE = 3.0
RED_ATTACK_RATIO = 0.70
RED_DEFEND_RATIO = 0.30
CACHE_TTL_INTRADAY = 60.0

# 东财 ulist 熔断器：连续全失败达到阈值后短路窗口期内直接走腾讯，
# 避免被封期间每 60s 轮询都白等两轮重试（东财封锁常以小时计）
_EM_FAIL_THRESHOLD = 2
_EM_CIRCUIT_SECONDS = 600.0
_em_fail_streak = 0
_em_circuit_until = 0.0


def _quotes_tx(codes: list[str]) -> dict[str, dict]:
    """腾讯批量行情 → 东财 ulist 同形 dict（开盘预警带专用：含 f17/f18）。

    东财 push2 全客户端封锁期间兑底（2026-10-17 实测）；腾讯字段：
    f[1]=名称 f[2]=代码 f[3]=现价 f[4]=昨收 f[5]=今开 f[32]=涨跌%。"""
    import urllib.request

    def _num(v: str) -> float | None:
        try:
            s = str(v).strip()
            return float(s) if s and s != "-" else None
        except ValueError:
            return None

    out: dict[str, dict] = {}
    for i in range(0, len(codes), 60):
        chunk = codes[i:i + 60]
        secids = ",".join(
            f"sh{c}" if c.startswith(("6", "9")) else f"sz{c}" for c in chunk
        )
        req = urllib.request.Request(
            f"https://qt.gtimg.cn/q={secids}",
            headers={"User-Agent": "Mozilla/5.0"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("gbk", errors="replace")
        for line in raw.split(";"):
            line = line.strip()
            if not line or '="' not in line:
                continue
            body = line.split('="', 1)[1].rstrip('"')
            f = body.split("~")
            if len(f) < 33 or not f[2]:
                continue
            out[str(f[2])] = {
                "f12": str(f[2]), "f14": str(f[1]),
                "f2": _num(f[3]), "f3": _num(f[32]),
                "f17": _num(f[5]), "f18": _num(f[4]),
                "quote_source": "tencent",
            }
    if not out:
        raise RuntimeError(f"腾讯批量行情空响应: {len(codes)} 只")
    return out


def _quotes_for(symbols: list[str], secids: list[str]) -> dict[str, dict]:
    """批量快照：东财 ulist 主源 → 腾讯 qt.gtimg 兑底（含今开/昨收）。

    东财 push2 TLS 指纹间歇摊连是常态路径：双主机+单源重试，两轮全挂
    则腾讯整批兑底（watchlist_monitor._batch_quotes 同款降级链）；
    连续两次全挂后熔断 10 分钟，窗口期内直接走腾讯。"""
    import time as _time

    import emhttp

    global _em_fail_streak, _em_circuit_until
    circuit_open = _time.monotonic() < _em_circuit_until
    if not circuit_open:
        try:
            out: dict[str, dict] = {}
            for i in range(0, len(secids), 40):
                chunk = secids[i:i + 40]
                payload = emhttp.get_json_first_ok(
                    [f"{host}/api/qt/ulist.np/get" for host in emhttp.PUSH2_HOSTS],
                    params={"secids": ",".join(chunk),
                            "fields": "f2,f3,f12,f14,f17,f18", "fltt": 2, "invt": 2},
                    timeout=12, retries=1,
                )
                diff = (payload.get("data") or {}).get("diff") if isinstance(payload.get("data"), dict) else None
                items = ([v for v in diff.values() if isinstance(v, dict)]
                         if isinstance(diff, dict) else (diff or []))
                for item in items:
                    code = str(item.get("f12") or "")
                    if code:
                        out[code] = item
            if out:
                _em_fail_streak = 0  # 成功即清零熔断计数
                return out
            raise RuntimeError("东财 ulist 空响应")
        except Exception:
            _em_fail_streak += 1
            if _em_fail_streak >= _EM_FAIL_THRESHOLD:
                _em_circuit_until = _time.monotonic() + _EM_CIRCUIT_SECONDS
                logger.warning(
                    "开盘预警带：东财 ulist 连续 %d 次全挂，熔断 %.0f 分钟直走腾讯",
                    _em_fail_streak, _EM_CIRCUIT_SECONDS / 60,
                )
            else:
                logger.warning("开盘预警带：东财 ulist 失败，转腾讯兑底", exc_info=True)
    return _quotes_tx(symbols)


def _open_pct_of(quote: dict) -> float | None:
    def _f(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    open_price, pre_close = _f(quote.get("f17")), _f(quote.get("f18"))
    if open_price and pre_close:
        return round((open_price / pre_close - 1) * 100, 2)
    return None


def _now_pct_of(quote: dict) -> float | None:
    try:
        v = float(quote.get("f3"))
        return round(v, 2)
    except (TypeError, ValueError):
        return None


def _valid_hhmm(value: str | None) -> bool:
    return bool(re.fullmatch(r"\d{2}:\d{2}", str(value or "")))


def _history_quotes_for(symbols: list[str], trade_date_iso: str) -> dict[str, dict]:
    """历史日盟主行情：读目标交易日日线，绝不拿当前盘中实时快照冒充历史开盘价。"""
    import tushare_client as tc

    out: dict[str, dict] = {}
    for sym in symbols:
        try:
            q = tc.get_quote(sym, trade_date_iso) or {}
        except Exception:
            q = {}
        if str(q.get("trade_date") or "") != trade_date_iso:
            continue
        out[sym] = {
            "f12": sym,
            "f14": q.get("name") or "",
            "f2": q.get("close"),
            "f3": q.get("pct_chg"),
            "f17": q.get("open"),
            "f18": q.get("pre_close"),
            "quote_source": "history_daily",
        }
    return out


def _build_leaders(
    prev_pool: dict,
    *,
    trade_date_iso: str = "",
    is_today: bool = True,
    intraday_started: bool = True,
) -> dict:
    stocks_by_symbol = {}
    for stock in prev_pool.get("stocks", []):
        symbol = str(stock.get("symbol") or "")
        if symbol:
            stocks_by_symbol.setdefault(symbol, stock)
    stocks = sorted(
        stocks_by_symbol.values(),
        key=lambda s: (-(s.get("streak") or 1), -(s.get("sealed_amount_yi") or 0)),
    )[:LEADER_SEATS]
    if not stocks:
        return {"status": "unavailable", "reason": "prev_pool_empty", "seats": []}
    secids = [
        f"{0 if str(s.get('ts_code') or '').endswith(('.SZ', '.BJ')) else 1}.{s['symbol']}"
        for s in stocks
    ]
    if not is_today:
        quotes = _history_quotes_for([s["symbol"] for s in stocks], trade_date_iso) if trade_date_iso else {}
    elif not intraday_started:
        # 当日 09:15 集合竞价前尚无今日开盘价，禁止拉昨日残值冒充今日竞价且防凌晨撞东财熔断
        quotes = {}
    else:
        try:
            quotes = _quotes_for([s["symbol"] for s in stocks], secids)
        except Exception:
            logger.warning("开盘预警带：盟主行情批量失败（席位降级为无行情）", exc_info=True)
            quotes = {}
    seats = []
    for s in stocks:
        q = quotes.get(s["symbol"]) or {}
        open_pct = _open_pct_of(q)
        now_pct = _now_pct_of(q)
        seats.append({
            "symbol": s["symbol"], "ts_code": s.get("ts_code") or "",
            "name": s.get("name") or "", "yesterday_streak": s.get("streak") or 1,
            "open_pct": open_pct, "now_pct": now_pct,
            "low_open": open_pct is not None and open_pct < 0,
            "deep_low_open": open_pct is not None and open_pct < DEEP_LOW_OPEN_PCT,
            "intra_weak": (
                open_pct is not None and now_pct is not None
                and now_pct < open_pct - INTRA_WEAK_DROP_PCT
            ),
            "quote_missing": open_pct is None and now_pct is None,
        })
    return {"status": "ok", "seats": seats}


def _build_prev_limit_premium(
    prev_pool: dict,
    *,
    trade_date_iso: str = "",
    is_today: bool = True,
    intraday_started: bool = True,
) -> dict:
    """昨日涨停 / 昨连板盘中实时溢价率（2026-12-08：接力赚钱效应体温计）。

    盘中实盘复用 prev_pool + _quotes_for（东财→腾讯 qt.gtimg.cn 兜底，60只/批）；
    历史日直读 market_pulse_history 已归档口径，绝不拿今日实时价冒充历史日。
    """
    import statistics

    if not is_today:
        try:
            with closing(get_conn()) as conn:
                row = conn.execute(
                    "SELECT previous_limit_up_count, next_day_premium_pct, lianban_premium_pct "
                    "FROM market_pulse_history WHERE trade_date=?",
                    (trade_date_iso,),
                ).fetchone()
        except Exception:
            row = None
        if not row or row["next_day_premium_pct"] is None:
            return {"status": "unavailable", "reason": "history_missing"}
        avg_pct = round(float(row["next_day_premium_pct"]), 2)
        lb_pct = round(float(row["lianban_premium_pct"]), 2) if row["lianban_premium_pct"] is not None else None
        tone, label = (
            ("strong", "接力吃肉") if avg_pct >= 2.0
            else ("warm", "温和溢价") if avg_pct >= 0.0
            else ("weak", "接力偏弱") if avg_pct >= -1.5
            else ("cold", "核按钮承压")
        )
        return {
            "status": "ok",
            "source": "pulse_archive",
            "prev_count": int(row["previous_limit_up_count"] or 0),
            "sampled": int(row["previous_limit_up_count"] or 0),
            "avg_pct": avg_pct,
            "median_pct": None,
            "red_ratio_pct": None,
            "lianban_count": None,
            "lianban_avg_pct": lb_pct,
            "big_loss_count": None,
            "tone": tone,
            "label": label,
        }

    if not intraday_started:
        return {"status": "unavailable", "reason": "pre_open"}

    stocks_by_symbol: dict[str, dict] = {}
    for stock in prev_pool.get("stocks", []):
        sym = str(stock.get("symbol") or "")
        if sym:
            stocks_by_symbol.setdefault(sym, stock)
    stocks = list(stocks_by_symbol.values())
    if not stocks:
        return {"status": "unavailable", "reason": "prev_pool_empty"}

    # 批量拉现价（每批 60 只走 _quotes_for 三级兜底链）
    quotes: dict[str, dict] = {}
    batch_size = 60
    for i in range(0, len(stocks), batch_size):
        chunk = stocks[i:i + batch_size]
        syms = [s["symbol"] for s in chunk]
        secids = [
            f"{0 if str(s.get('ts_code') or '').endswith(('.SZ', '.BJ')) else 1}.{s['symbol']}"
            for s in chunk
        ]
        try:
            quotes.update(_quotes_for(syms, secids))
        except Exception:
            logger.warning("昨涨停实时溢价：批次行情拉取失败", exc_info=True)

    pcts: list[float] = []
    lb_pcts: list[float] = []
    for s in stocks:
        q = quotes.get(s["symbol"]) or {}
        now_pct = _now_pct_of(q)
        if now_pct is None:
            continue
        pcts.append(now_pct)
        if int(s.get("streak") or 1) >= 2:
            lb_pcts.append(now_pct)

    if not pcts:
        return {"status": "degraded", "reason": "quotes_empty", "prev_count": len(stocks), "sampled": 0}

    avg_pct = round(sum(pcts) / len(pcts), 2)
    median_pct = round(statistics.median(pcts), 2)
    red_ratio = round(sum(1 for v in pcts if v > 0) / len(pcts) * 100.0, 1)
    big_loss = sum(1 for v in pcts if v <= -5.0)
    lb_avg = round(sum(lb_pcts) / len(lb_pcts), 2) if lb_pcts else None
    tone, label = (
        ("strong", "接力吃肉") if avg_pct >= 2.0
        else ("warm", "温和溢价") if avg_pct >= 0.0
        else ("weak", "接力偏弱") if avg_pct >= -1.5
        else ("cold", "核按钮承压")
    )
    return {
        "status": "ok",
        "source": "live_quotes",
        "prev_count": len(stocks),
        "sampled": len(pcts),
        "avg_pct": avg_pct,
        "median_pct": median_pct,
        "red_ratio_pct": red_ratio,
        "lianban_count": len(lb_pcts),
        "lianban_avg_pct": lb_avg,
        "big_loss_count": big_loss,
        "tone": tone,
        "label": label,
    }


def _build_selloff_wave(prev_pool: dict, today_down_pool: dict) -> dict:
    prev_by_symbol = {
        s["symbol"]: s for s in prev_pool.get("stocks", []) if s.get("symbol")
    }
    prev_lianban = {
        sym for sym, s in prev_by_symbol.items() if (s.get("streak") or 1) >= 2
    }
    hits = []
    missing_first_limit_down_time = False
    for s in today_down_pool.get("stocks", []):
        sym = s.get("symbol")
        prev = prev_by_symbol.get(sym)
        if not prev:
            continue
        fbt = s.get("first_limit_time") or ""
        if not _valid_hhmm(fbt):
            missing_first_limit_down_time = True
            break
        hits.append({
            "symbol": sym, "ts_code": s.get("ts_code") or prev.get("ts_code", ""),
            "name": s.get("name") or prev.get("name") or "",
            "yesterday_streak": prev.get("streak") or 1,
            "first_limit_down_time": fbt,
        })
    if missing_first_limit_down_time:
        return {
            "status": "degraded",
            "reason": "missing_first_limit_down_time",
            "wave_count": 0,
            "wave_lianban": 0,
            "total_prev_limit_up": len(prev_by_symbol),
            "severe": False,
            "mild": False,
            "hits": [],
            "time_gate": WAVE_TIME_GATE,
        }
    gated = [h for h in hits if h["first_limit_down_time"] <= WAVE_TIME_GATE]
    wave_lianban = sum(1 for h in gated if h["yesterday_streak"] >= 2)
    wave_count = len(gated)
    severe = wave_count >= WAVE_SEVERE_COUNT or wave_lianban >= WAVE_SEVERE_LIANBAN
    return {
        "status": "ok",
        "wave_count": wave_count,
        "wave_lianban": wave_lianban,
        "total_prev_limit_up": len(prev_by_symbol),
        "severe": severe,
        "mild": not severe and wave_count >= 1,
        "hits": gated[:8],
        "time_gate": WAVE_TIME_GATE,
    }


def _build_strong_trend_open(trade_date_compact: str, prev_compact: str) -> dict:
    import tushare_client as tc

    dates = tc._get_recent_trade_dates(trade_date_compact, TREND_WINDOW_DAYS + 1)
    window = [d for d in (dates or []) if d < trade_date_compact][-TREND_WINDOW_DAYS:]
    if len(window) < TREND_WINDOW_DAYS:
        return {"status": "unavailable", "reason": "daily_frames_short", "red_ratio": None}
    sums: dict[str, dict] = {}
    for td in window:
        frame = tc._cache_get(f"stock-daily-frame:{td}")
        cols = getattr(frame, "columns", ()) if frame is not None else ()
        if frame is None or "close" not in cols or "pct_chg" not in cols:
            frame = tc.pro.daily(
                trade_date=td, fields="ts_code,trade_date,close,pct_chg,amount",
            )
            if frame is None or len(frame) == 0:
                return {"status": "unavailable", "reason": f"daily_frame_missing:{td}", "red_ratio": None}
            tc._cache_set(f"stock-daily-frame:{td}", frame)
        for row in frame.itertuples(index=False):
            ts_code = str(row.ts_code)
            if ts_code.endswith(".BJ"):
                continue
            try:
                close = float(row.close)
                pct = float(row.pct_chg)
            except (TypeError, ValueError):
                continue
            if close <= TREND_MIN_PRICE:
                continue
            rec = sums.setdefault(ts_code.split(".")[0], {"sum": 0.0, "days": 0, "last_close": close})
            rec["sum"] += pct
            rec["days"] += 1
            rec["last_close"] = close
    pool = sorted(
        ((k, v) for k, v in sums.items() if v["days"] >= TREND_MIN_PRESENT),
        key=lambda kv: -kv[1]["sum"],
    )[:TREND_POOL_SIZE]
    if len(pool) < 10:
        return {"status": "unavailable", "reason": "trend_pool_too_small", "red_ratio": None}
    secids = [
        f"{1 if code.startswith(('6', '9')) else 0}.{code}" for code, _ in pool
    ]
    quotes = _quotes_for([code for code, _ in pool], secids)
    opens = [_open_pct_of(quotes.get(code) or {}) for code, _ in pool]
    valid = [o for o in opens if o is not None]
    if len(valid) < len(pool) * 0.6:
        return {"status": "degraded", "reason": "quotes_partial", "red_ratio": None,
                "pool_size": len(pool), "sampled": len(valid)}
    red = sum(1 for o in valid if o > 0)
    ratio = round(red / len(valid), 4) if valid else None
    return {
        "status": "ok",
        "pool_size": len(pool),
        "sampled": len(valid),
        "red_count": red,
        "red_ratio": ratio,
        "attack_env": ratio is not None and ratio >= RED_ATTACK_RATIO,
        "defend_env": ratio is not None and ratio <= RED_DEFEND_RATIO,
    }


def _verdict(leaders: dict, wave: dict, trend: dict) -> str:
    seats = leaders.get("seats") or []
    any_low = any(s.get("low_open") for s in seats)
    any_deep = any(s.get("deep_low_open") for s in seats)
    severe = bool(wave.get("severe"))
    ratio = trend.get("red_ratio")
    if any_deep or (any_low and severe) or severe:
        return "defend"
    if (ratio is not None and ratio >= RED_ATTACK_RATIO
            and not any_low and not severe):
        return "attack"
    if ratio is not None and ratio <= RED_DEFEND_RATIO:
        return "defend"
    return "neutral"


def _fetch_prev_limit_pool_resilient(prev_iso: str) -> dict:
    """读取昨日涨停池：常规源优先，瞬时异常自动兜底本地 market_limit_snapshots。"""
    import tushare_client as tc

    try:
        pool = tc.get_market_limit_pool(prev_iso, direction="up", limit=1000)
        if isinstance(pool, dict) and pool.get("stocks"):
            return pool
    except Exception:
        logger.warning(
            "开盘预警带：常规源取昨日涨停池失败，尝试本地快照兜底 date=%s",
            prev_iso,
            exc_info=True,
        )
    try:
        import limit_pool_snapshots

        fallback = limit_pool_snapshots.get_latest_bucket_pool(prev_iso, "up", 1000)
        if isinstance(fallback, dict) and fallback.get("stocks"):
            return fallback
    except Exception:
        logger.warning(
            "开盘预警带：本地快照兜底昨日涨停池失败 date=%s",
            prev_iso,
            exc_info=True,
        )
    raise RuntimeError(f"prev_pool_unavailable:{prev_iso}")


def get_prev_limit_premium_fast(date: str | None = None) -> dict:
    """轻量读取昨日涨停/昨连板实时溢价率（优先复用缓存，否则直算不跑慢链路 strong_trend_open）。"""
    from zoneinfo import ZoneInfo

    import tushare_client as tc

    try:
        now_dt = datetime.now(ZoneInfo("Asia/Shanghai"))
    except TypeError:
        now_dt = datetime.now()
    now_minutes = now_dt.hour * 60 + now_dt.minute
    today_compact = now_dt.strftime("%Y%m%d")
    today_iso = now_dt.strftime("%Y-%m-%d")

    try:
        td = tc.resolve_live_trade_date(date)
    except Exception:
        td = tc.resolve_trade_date(date)
    trade_date_compact = str(td)
    if (
        (not date or date == today_iso)
        and (9 * 60 + 15) <= now_minutes < (9 * 60 + 25)
        and trade_date_compact != today_compact
    ):
        try:
            if tc.resolve_calendar_trade_date(today_iso) == today_compact:
                trade_date_compact = today_compact
        except Exception:
            pass
    is_today = trade_date_compact == today_compact
    intraday_started = now_minutes >= (9 * 60 + 15)
    post_close_frozen = is_today and now_minutes >= (15 * 60 + 5)

    # 1. 优先复用 opening-signals 现成缓存（零额外成本）
    full_cached = tc._cache_get(f"opening-signals:{trade_date_compact}")
    if isinstance(full_cached, dict):
        prem_cached = full_cached.get("prev_limit_premium")
        if isinstance(prem_cached, dict) and prem_cached.get("status") == "ok":
            return dict(prem_cached)

    # 2. 独立轻量缓存
    fast_key = f"prev-limit-premium:{trade_date_compact}"
    fast_cached = tc._cache_get(fast_key)
    if isinstance(fast_cached, dict):
        return dict(fast_cached)

    def iso(c: str) -> str:
        return f"{c[:4]}-{c[4:6]}-{c[6:]}"

    trade_iso = iso(trade_date_compact)
    if not is_today:
        res = _build_prev_limit_premium(
            {"stocks": []},
            trade_date_iso=trade_iso,
            is_today=False,
            intraday_started=True,
        )
        tc._cache_set(fast_key, res, ttl=300.0 if res.get("status") == "ok" else 30.0)
        return res

    if not intraday_started:
        return {"status": "unavailable", "reason": "pre_open"}

    prev_compact = None
    try:
        dates = tc._get_recent_trade_dates(trade_date_compact, 2)
        prev_compact = dates[0] if len(dates) >= 2 and dates[0] < trade_date_compact else None
    except Exception:
        logger.warning("昨涨停溢价快链：日历取昨日失败", exc_info=True)
    if not prev_compact:
        return {"status": "unavailable", "reason": "calendar"}

    try:
        prev_pool = _fetch_prev_limit_pool_resilient(iso(prev_compact))
    except Exception:
        return {"status": "degraded", "reason": "prev_pool"}

    res = _build_prev_limit_premium(
        prev_pool,
        trade_date_iso=trade_iso,
        is_today=True,
        intraday_started=intraday_started,
    )
    ttl = 300.0 if (post_close_frozen and res.get("status") == "ok") else (
        CACHE_TTL_INTRADAY if res.get("status") == "ok" else 30.0
    )
    tc._cache_set(fast_key, res, ttl=ttl)
    return res


def get_opening_signals(date_iso: str | None = None) -> dict:
    from zoneinfo import ZoneInfo

    import tushare_client as tc

    try:
        now_dt = datetime.now(ZoneInfo("Asia/Shanghai"))
    except TypeError:
        now_dt = datetime.now()
    now_minutes = now_dt.hour * 60 + now_dt.minute
    today_compact = now_dt.strftime("%Y%m%d")
    today_iso = now_dt.strftime("%Y-%m-%d")
    try:
        td = tc.resolve_live_trade_date(date_iso)
    except Exception:
        td = tc.resolve_trade_date(date_iso)
    trade_date_compact = str(td)
    # 2026-12-08 Wave A：09:15-09:24 竞价窗内 resolve_live_trade_date 尚未切日，
    # 若今天本身是交易日且未显式请求历史日，切换到今日以便实时看竞价盟主与开盘信号
    if (
        (not date_iso or date_iso == today_iso)
        and (9 * 60 + 15) <= now_minutes < (9 * 60 + 25)
        and trade_date_compact != today_compact
    ):
        try:
            if tc.resolve_calendar_trade_date(today_iso) == today_compact:
                trade_date_compact = today_compact
        except Exception:
            pass
    is_today = trade_date_compact == today_compact
    intraday_started = now_minutes >= (9 * 60 + 15)
    post_close_frozen = is_today and now_minutes >= (15 * 60 + 5)

    cache_key = f"opening-signals:{trade_date_compact}"
    cached = tc._cache_get(cache_key)
    if cached is not None:
        return cached

    prev_compact = None
    try:
        dates = tc._get_recent_trade_dates(trade_date_compact, 2)
        prev_compact = dates[0] if len(dates) >= 2 and dates[0] < trade_date_compact else None
    except Exception:
        logger.warning("开盘预警带：日历取昨日失败", exc_info=True)

    def iso(c: str) -> str:
        return f"{c[:4]}-{c[4:6]}-{c[6:]}"

    leaders = {"status": "unavailable", "reason": "calendar", "seats": []}
    wave = {"status": "unavailable", "reason": "calendar", "wave_count": 0,
            "wave_lianban": 0, "severe": False, "mild": False, "hits": []}
    trend = {"status": "unavailable", "reason": "history_day", "red_ratio": None}
    prev_limit_premium = {"status": "unavailable", "reason": "calendar"}

    if prev_compact:
        try:
            prev_pool = _fetch_prev_limit_pool_resilient(iso(prev_compact))
            leaders = _build_leaders(
                prev_pool,
                trade_date_iso=iso(trade_date_compact),
                is_today=is_today,
                intraday_started=intraday_started,
            )
            try:
                prev_limit_premium = _build_prev_limit_premium(
                    prev_pool,
                    trade_date_iso=iso(trade_date_compact),
                    is_today=is_today,
                    intraday_started=intraday_started,
                )
            except Exception:
                logger.warning("开盘预警带：昨涨停实时溢价构建失败（单独降级）", exc_info=True)
                prev_limit_premium = {"status": "degraded", "reason": "premium_failed"}
            if is_today and intraday_started:
                try:
                    down_pool = tc.get_market_limit_pool(iso(trade_date_compact), direction="down", limit=1000)
                    wave = _build_selloff_wave(prev_pool, down_pool)
                except Exception:
                    fallback_down = None
                    try:
                        import limit_pool_snapshots

                        fallback_down = limit_pool_snapshots.get_latest_bucket_pool(
                            iso(trade_date_compact), "down", 1000,
                        )
                    except Exception:
                        fallback_down = None
                    if fallback_down is not None:
                        wave = _build_selloff_wave(prev_pool, fallback_down)
                        wave["source_fallback"] = "intraday_bucket_fallback"
                    else:
                        logger.warning("开盘预警带：补跌潮原料失败", exc_info=True)
                        wave = {"status": "degraded", "reason": "down_pool", "wave_count": 0,
                                "wave_lianban": 0, "severe": False, "mild": False, "hits": []}
            if is_today and intraday_started:
                try:
                    trend = _build_strong_trend_open(trade_date_compact, prev_compact)
                except Exception:
                    # 2026-10-17 审查修复：trend 原料（tushare daily 10日循环，限频高发）失败
                    # 只降级本块——此前落在 prev_pool 外层 except 里，会把已成功的盟主
                    # 覆盖成“昨日池暂不可用”、日志误报“昨日涨停池失败”（屏幕实拍复现）
                    logger.warning("开盘预警带：强趋红开原料失败（trend 单独降级）", exc_info=True)
                    trend = {"status": "degraded", "reason": "trend_build", "red_ratio": None}
        except Exception:
            logger.warning("开盘预警带：昨日涨停池失败", exc_info=True)
            leaders = {"status": "degraded", "reason": "prev_pool", "seats": []}
            prev_limit_premium = {"status": "degraded", "reason": "prev_pool"}

    degraded_signals = [
        name
        for name, block in (
            ("leaders", leaders),
            ("selloff_wave", wave),
            ("strong_trend_open", trend),
        )
        if block.get("status") == "degraded"
    ]
    verdict_val = _verdict(leaders, wave, trend)
    result = {
        "trade_date": iso(trade_date_compact),
        "rule_version": RULE_VERSION,
        "is_today_live": is_today,
        "leaders": leaders,
        "selloff_wave": wave,
        "strong_trend_open": trend,
        "prev_limit_premium": prev_limit_premium,
        "verdict": verdict_val,
        "verdict_label": {"defend": "防守", "attack": "进攻", "neutral": "中性"}[verdict_val],
        "degraded_signals": degraded_signals,
        "status": "degraded" if len(degraded_signals) == 3 else "ok",
    }
    # 接力失败/冲高回落是独立附加块：构建失败只降级本块，保留三信号。
    try:
        import reversal_warning

        result["reversal_warning"] = reversal_warning.build_reversal_warning(
            iso(trade_date_compact),
        )
    except Exception:
        logger.warning("开盘预警带：接力失败预警构建失败（单独降级）", exc_info=True)
        result["reversal_warning"] = {
            "status": "degraded",
            "rule_version": RULE_VERSION,
            "trade_date": iso(trade_date_compact),
            "is_today_live": is_today,
            "stage": "unavailable",
            "stage_label": "不可用",
            "reason": "reversal_warning_failed",
            "prev_day": None,
            "open_reception": None,
            "index_structure": [],
            "limit_ecology": {
                "peak_up": None,
                "current_up": None,
                "current_broken": None,
                "broken_rate": None,
                "broken_rate_at_high": None,
                "broken_rate_delta_pp": None,
                "new_broken_30m": None,
            },
            "main_net_yi": None,
            "reasons": ["接力失败预警构建失败"],
            "actions": [],
            "gaps": ["接力失败预警构建失败"],
            "cases": [],
            "case_summary": {
                "status": "insufficient",
                "n": 0,
                "negative_n": 0,
                "deep_drop_n": 0,
                "median_next_index_pct": None,
            },
        }
    # 资金动能衰减是独立附加块：构建失败只降级本块，保留三信号与接力预警。
    try:
        import fund_momentum

        result["fund_momentum"] = fund_momentum.build_fund_momentum_warning(
            iso(trade_date_compact),
        )
    except Exception:
        logger.warning("开盘预警带：资金动能衰减构建失败（单独降级）", exc_info=True)
        result["fund_momentum"] = {
            "status": "degraded",
            "rule_version": RULE_VERSION,
            "trade_date": iso(trade_date_compact),
            "is_today_live": is_today,
            "stage": "unavailable",
            "stage_label": "不可用",
            "reason": "fund_momentum_failed",
            "peak_net_yi": None,
            "peak_bucket": None,
            "current_net_yi": None,
            "current_bucket": None,
            "trigger_bucket": None,
            "giveback_pct": None,
            "consecutive_down": None,
            "weak_index_count": None,
            "index_structure": [],
            "series_tail": [],
            "reasons": ["资金动能衰减构建失败"],
            "actions": [],
            "gaps": ["资金动能衰减构建失败"],
            "case_summary": {
                "status": "insufficient",
                "n": 0,
                "continued_n": 0,
                "recovered_n": 0,
            },
            "cases": [],
        }
    # 资金正向反馈是独立附加块：与 fund_momentum 并列，失败只降级本块。
    try:
        import fund_feedback

        result["fund_feedback"] = fund_feedback.build_fund_feedback(
            iso(trade_date_compact),
        )
    except Exception:
        logger.warning("开盘预警带：资金正向反馈构建失败（单独降级）", exc_info=True)
        result["fund_feedback"] = {
            "status": "degraded",
            "rule_version": RULE_VERSION,
            "trade_date": iso(trade_date_compact),
            "is_today_live": is_today,
            "stage": "unavailable",
            "stage_label": "不可用",
            "reason": "fund_feedback_failed",
            "current_net_yi": None,
            "current_bucket": None,
            "trigger_yi": None,
            "trigger_bucket": None,
            "rise_steps": None,
            "peak_net_yi": None,
            "peak_bucket": None,
            "giveback_pct": None,
            "breadth": None,
            "sector": None,
            "strong_index_count": 0,
            "index_structure": [],
            "series_tail": [],
            "reasons": ["资金正向反馈构建失败"],
            "actions": [],
            "gaps": ["资金正向反馈构建失败"],
            "case_summary": {
                "status": "insufficient",
                "n": 0,
                "continued_n": 0,
                "fade_n": 0,
                "range_n": 0,
                "scope": "fund_leg",
            },
            "cases": [],
        }
    # 板块资金生命周期（2026-11-22）：独立附加块，失败只降级本块。
    try:
        import sector_fund_lifecycle

        result["sector_fund_lifecycle"] = sector_fund_lifecycle.build_sector_fund_lifecycle(
            iso(trade_date_compact),
        )
    except Exception:
        logger.warning("开盘预警带：板块资金生命周期构建失败（单独降级）", exc_info=True)
        result["sector_fund_lifecycle"] = {
            "status": "degraded",
            "rule_version": 1,
            "trade_date": iso(trade_date_compact),
            "is_today_live": is_today,
            "reason": "sector_fund_lifecycle_failed",
            "boards": [],
            "gaps": ["板块资金生命周期构建失败"],
            "disclaimer": "观察提醒，不是交易指令",
        }
    # 退潮日盘中真反转 5 闸试错解禁（2026-12-08 拍板）：独立附加块，失败只降级本块。
    try:
        import intraday_reversal_unlock

        severe_wave = bool((result.get("selloff_wave") or {}).get("severe"))
        result["intraday_reversal_unlock"] = (
            intraday_reversal_unlock.build_intraday_reversal_unlock(
                iso(trade_date_compact),
                selloff_wave_severe=severe_wave,
                persist_ledger=is_today,
            )
        )
    except Exception:
        logger.warning("开盘预警带：盘中反转5闸评估构建失败（单独降级）", exc_info=True)
        result["intraday_reversal_unlock"] = {
            "status": "degraded",
            "rule_version": 1,
            "trade_date": iso(trade_date_compact),
            "is_today_live": is_today,
            "in_retreat_context": False,
            "stage": "unavailable",
            "stage_label": "盘中反转评估缺档",
            "unlocked": False,
            "trial_cap_pct": 0.0,
            "passed_count": 0,
            "total_gates": 5,
            "headline": "盘中反转评估缺档，按 fail-closed 维持禁止开仓",
            "gates": [],
            "metrics": {},
            "curve_markers": {},
            "empirical_note": {
                "status": "validating",
                "sample_days": 20,
                "strong_sample_days": 6,
                "target_days": 50,
                "label": "实证积累中 (20/50日) · 限 16.7% 轻仓试错",
            },
        }
    ttl = 3600.0 if post_close_frozen else (CACHE_TTL_INTRADAY if is_today else 300.0)
    if degraded_signals or prev_limit_premium.get("status") == "degraded":
        ttl = min(ttl, 30.0)
    tc._cache_set(cache_key, result, ttl=ttl)
    return result


@router.get("/market/opening-signals")
def opening_signals_endpoint(
    date: str = Query(None, description="YYYY-MM-DD，默认最近交易日（三信号仅当日有效）"),
):
    try:
        return get_opening_signals(date)
    except Exception:
        logger.exception("开盘预警带读取失败")
        fallback_date = date or datetime.now().strftime("%Y-%m-%d")
        return {
            "trade_date": fallback_date,
            "rule_version": RULE_VERSION,
            "is_today_live": fallback_date == datetime.now().strftime("%Y-%m-%d"),
            "status": "degraded",
            "reason": "internal_error",
            "verdict": "neutral",
            "verdict_label": "中性",
            "leaders": {"status": "unavailable", "reason": "internal_error", "seats": []},
            "selloff_wave": {
                "status": "unavailable",
                "reason": "internal_error",
                "wave_count": 0,
                "wave_lianban": 0,
                "total_prev_limit_up": 0,
                "severe": False,
                "mild": False,
                "hits": [],
                "time_gate": WAVE_TIME_GATE,
            },
            "strong_trend_open": {
                "status": "unavailable",
                "reason": "internal_error",
                "red_ratio": None,
            },
        }


if __name__ == "__main__":  # 手动运维入口
    import json
    import sys

    print(json.dumps(get_opening_signals(sys.argv[1] if len(sys.argv) > 1 else None),
                     ensure_ascii=False, indent=1))
