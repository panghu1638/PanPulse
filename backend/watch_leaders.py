# -*- coding: utf-8 -*-
"""盯单页「板块龙头区」（2026-11-03 用户拍板）。

板块口径与推送引擎强度档一致：live 涨停池按认知行业聚合，涨停家数 ≥2 的行业
按家数降序取前 6（同家数按板块内最早首封）。每板块一只龙头：连板数最高，同
高度取首封最早；涨停池与炸板池都参与（炸板的最高板正是要盯的诱多候选）。

行数据复用 watchlist_monitor._assemble_rows（与自选同一条行情/盘口/资金/信号链），
再附判词（pull_trap_verdict.attach_verdicts，台账 source=leader）。不占自选 60
只上限、不进自选表，与已下线的推送区块无关。
"""
from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from datetime import datetime

from db import get_conn

logger = logging.getLogger(__name__)

TOP_SECTORS = 6
MIN_SECTOR_LIMITS = 2
LEADERS_TTL = 30.0

_cache: dict = {"at": 0.0, "payload": None}
_cache_lock = threading.Lock()
_build_lock = threading.Lock()


def _time_key(value) -> str:
    return str(value) if value else "99:99:99"   # 缺首封时刻排最后


def pick_leaders(up_rows: list[dict], broken_rows: list[dict], top: int = TOP_SECTORS) -> list[dict]:
    counts: Counter[str] = Counter()
    earliest: dict[str, str] = {}
    for s in up_rows:
        industry = str(s.get("industry") or "")
        if not industry:
            continue
        counts[industry] += 1
        earliest[industry] = min(earliest.get(industry, "99:99:99"), _time_key(s.get("first_limit_time")))
    sectors = [name for name, n in counts.items() if n >= MIN_SECTOR_LIMITS]
    sectors.sort(key=lambda name: (-counts[name], earliest[name]))

    candidates = [(s, "sealed") for s in up_rows] + [(s, "broken") for s in broken_rows]
    leaders = []
    for name in sectors[:top]:
        pool = [(s, state) for s, state in candidates if str(s.get("industry") or "") == name]
        best, state = min(pool, key=lambda item: (-(item[0].get("streak") or 0),
                                                  _time_key(item[0].get("first_limit_time"))))
        leaders.append({
            "code": str(best.get("symbol") or ""),
            "name": str(best.get("name") or ""),
            "sector": name,
            "sector_count": counts[name],
            "streak": int(best.get("streak") or 0),
            "first_limit_time": best.get("first_limit_time"),
            "state": state,
        })
    return leaders


def _load_pools() -> tuple[list[dict], list[dict]]:
    import tushare_client as tc

    up = tc.get_market_limit_pool(direction="up", limit=1000).get("stocks") or []
    broken = tc.get_market_limit_pool(direction="broken", limit=1000).get("stocks") or []
    return up, broken


def _build() -> dict:
    import pull_trap_verdict
    import watchlist_monitor as wm

    now = datetime.now().astimezone()
    today_iso = now.date().isoformat()
    payload: dict = {
        "today": today_iso,
        "generated_at": now.isoformat(timespec="seconds"),
        "sectors": [],
        "stocks": [],
        "source_gaps": [],
    }
    try:
        import market_sources

        payload["is_trading_day"] = market_sources._is_calendar_trading_day(now)
        payload["in_session"] = market_sources._is_intraday_window(now)
    except Exception:
        logger.exception("leaders_trading_state_failed")
    try:
        up, broken = _load_pools()
    except Exception:
        logger.exception("leaders_limit_pool_failed")
        payload["reason"] = "涨停池暂不可用"
        payload["source_gaps"].append("limit_pool")
        return payload

    leaders = pick_leaders(up, broken)
    if not leaders:
        payload["reason"] = f"暂无涨停 ≥{MIN_SECTOR_LIMITS} 家的板块"
        return payload
    payload["sectors"] = [{"name": x["sector"], "limit_count": x["sector_count"]} for x in leaders]
    metas = [{"code": x["code"], "name": x["name"], "industry": x["sector"], "board_code": "",
              "added_at": None} for x in leaders]
    _, stocks = wm._assemble_rows(metas, payload, today_iso, today_iso.replace("-", ""))
    by_code = {x["code"]: x for x in leaders}
    for row in stocks:
        row["leader"] = by_code.get(row["code"])
    payload["stocks"] = stocks
    try:
        pull_trap_verdict.attach_verdicts(stocks, payload, "leader", get_conn)
    except Exception:
        logger.exception("leaders_verdict_failed")
    return payload


def get_leaders_snapshot() -> dict:
    with _cache_lock:
        cached = _cache["payload"]
        if cached is not None and time.monotonic() - _cache["at"] < LEADERS_TTL:
            return cached
    # singleflight：并发只放一个构建者，其余等锁后读新缓存
    with _build_lock:
        with _cache_lock:
            cached = _cache["payload"]
            if cached is not None and time.monotonic() - _cache["at"] < LEADERS_TTL:
                return cached
        payload = _build()
        with _cache_lock:
            _cache.update({"at": time.monotonic(), "payload": payload})
        return payload
