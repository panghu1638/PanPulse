# -*- coding: utf-8 -*-
"""盘中判词：真拉 / 存疑 / 疑似诱多 / 判不了 / 未拉升（2026-11-03 立项）；
回落侧 疑似出货 / 疑似洗盘 / 回落存疑（2026-11-11 P2）。

判据来源：淘股吧专题蒸馏（任务 research/tgb-pull-vs-trap-criteria.md），只收
「多源 + 盘中可观测」四条——资金背离、均价承接、量价配合、板块共振；当日触板
的票改看封板质量。判词是观察信号，不进任何买卖/纪律闸门，逐次入台账按
T+1 开盘口径结算证伪。

fail-closed：分钟数据缺、有效票不足一律「判不了」，绝不默认真拉。
未拉升（2026-11-10）：常规分支窗口涨幅在 (−PB_DROP_MIN_PCT, RISE_MIN_PCT) 时不谈真假拉，
资金票不出场，不进 T+1 结算（原先资金票恒 0 掉进「存疑」，整屏存疑误导）。
回落（2026-11-11）：窗口跌幅 ≥PB_DROP_MIN_PCT 走对称判据（个股2/3/10，见 P2 任务 prd）。

数据源：
- 分钟价/均价/量：东财 trends2（ndays=1，取最新交易日切片）；
- 分钟主力累计净额：东财 fflow/kline klt=1（2026-11-03 实测 600519 当日 213 根，
  列序 时间,主力,小单,中单,大单,超大单，累计值，元）。
两者各 60s 缓存；任一失败只影响该票判词。
"""
from __future__ import annotations

import json
import logging
import threading
import time

logger = logging.getLogger(__name__)

# 全局开关：测试环境由根 conftest 默认关闭（防既有快照测试打真网络），
# 生产恒开。新测试显式打开。
VERDICT_ENABLED = True

# ---- 预注册阈值（2026-11-03 假设，待台账证伪；改动需另开任务复评）----
WINDOW = 30                  # 判据窗口：最近 30 根分钟线
MIN_BARS = 15                # 不足 15 根 → 判不了
RISE_MIN_PCT = 1.0           # 窗口涨幅 ≥1% 才谈资金背离
FLOW_RATIO = 8.0             # Δ主力 / 窗口成交额 ≥ ±8%
FLOW_MAX_LAG_MIN = 2         # 资金点最多落后分时 2 分钟（实测常态落后 1 根）
VWAP_BELOW_FRAC = 0.6        # 窗口内 ≥60% 分钟收在均价下 → 承接弱
VWAP_TOLERANCE = 0.995       # 每分钟最低价 ≥ 均价×0.995 → 均价托底
VOLUME_RATIO_UP = 1.5        # 上涨分钟量 / 下跌分钟量
VOLUME_RATIO_DOWN = 0.67
LONELY_PCT = 3.0             # 个股涨 ≥3% 而板块 ≤0 → 孤拉
SEAL_BROKEN_MIN = 10         # 炸板持续 ≥10 分钟未回封
SEAL_SHRINK_BAD = 40.0       # 封单较峰值缩水 ≥40%
SEAL_LATE_HHMM = "14:30"
SEAL_SMALL_YUAN = 0.5e8
# 2026-12-14 L2 审计退役 SEAL_SHRINK_OK / SEAL_EARLY_HHMM（seal=+1 实盘反向已降级为中性 0）
VERDICT_ROUND_TRIP_COST_PCT = 0.3   # 佣金+印花税+滑点（预注册）

# ---- 回落判据预注册阈值（2026-11-11 用户确认开工；改动需另开任务复评）----
PB_DROP_MIN_PCT = 1.0        # 窗口跌幅 ≥1% 才走回落判据
PB_FLOW_OUT = 8.0            # Δ主力 / 窗口成交额 ≤ −8% → 出货
PB_FLOW_HELD = 0.0           # 2026-12-14 L2 审计收紧（原 2.0 允许净流出 -2% 投 +1）：≥ 0% 才算主力未出
PB_VOLUME_QUIET = 1.0        # 下跌分钟量 / 上涨分钟量 ≤1.0 → 跌时缩量
PB_VOLUME_HEAVY = 1.5        # ≥1.5 → 跌时放量
PB_RECLAIM_BARS = 10         # 最后 10 根收盘全部高于均价 → 收回均价
PB_VWAP_BELOW_FRAC = 0.8     # ≥80% 分钟收在均价下 → 压制
PB_FOLLOW_EXCESS = -1.0      # 板块跌且超额 ≥ −1pp → 跟随
PB_LONELY_EXCESS = -3.0      # 板块不跌而超额 ≤ −3pp → 独跌

MINUTE_CACHE_TTL = 60.0
# 五域链（2026-11-11）：双主域逐请求被掐时编号域常活（当日 163 次
# verdict_trends_failed），与 watchlist_monitor._ULIST_HOSTS 同族同序
_EM_HOSTS = (
    "https://push2.eastmoney.com",
    "https://push2delay.eastmoney.com",
    "https://1.push2.eastmoney.com",
    "https://12.push2.eastmoney.com",
    "https://15.push2.eastmoney.com",
)

_LABELS = {
    "real": ("真拉", "up"),
    "doubt": ("存疑", "warn"),
    "trap": ("疑似诱多", "down"),
    "unknown": ("判不了", "warn"),
    "flat": ("未拉升", "flat"),
    "dump": ("疑似出货", "down"),
    # 2026-12-14 L2 审计：28 天实盘 washout 股日去重 n=23 T+1=-1.01% 胜率 34.8% 证伪，
    # 不再新产出，历史行展示由看多 up 降级为中性警示 warn
    "washout": ("疑似洗盘(已降级)", "warn"),
    "pullback_doubt": ("回落存疑", "warn"),
}
ACTIONABLE_VERDICTS = ("real", "trap", "dump")
NON_SETTLED_VERDICTS = ("unknown", "flat")
_VOTE_NAMES = {"flow": "资金", "vwap": "均价", "volume": "量价", "sector": "板块", "seal": "封板"}


# ---------------------------------------------------------------- 纯函数：判词

def _at_limit(price: float | None, limit_up: float | None) -> bool:
    return price is not None and limit_up is not None and price >= limit_up - 0.005


def _minutes(hhmm: str) -> int:
    return int(hhmm[:2]) * 60 + int(hhmm[3:5])


def _flow_at(flow: list[dict], hhmm: str) -> float | None:
    """不晚于 hhmm 的最近资金点；落后超过 FLOW_MAX_LAG_MIN 视为缺。
    （2026-11-03 冒烟实测：fflow 比 trends2 晚一根，精确对齐会整票失效）"""
    target = _minutes(hhmm)
    best = None
    for point in flow:
        t = _minutes(point["t"])
        if t <= target and (best is None or t > best[0]):
            best = (t, point["main"])
    if best is None or target - best[0] > FLOW_MAX_LAG_MIN:
        return None
    return best[1]


def _vote_flow(window: list[dict], flow: list[dict] | None) -> int | None:
    if not flow:
        return None
    p0, p1 = window[0]["close"], window[-1]["close"]
    if not p0:
        return None
    if (p1 / p0 - 1) * 100 < RISE_MIN_PCT:
        return 0
    m0, m1 = _flow_at(flow, window[0]["t"]), _flow_at(flow, window[-1]["t"])
    if m0 is None or m1 is None:
        return None
    amount = sum(b["amount"] or 0 for b in window[1:])
    if amount <= 0:
        return None
    ratio = (m1 - m0) / amount * 100
    if ratio <= -FLOW_RATIO:
        return -1
    if ratio >= FLOW_RATIO:
        return 1
    return 0


def _vote_vwap(window: list[dict]) -> int | None:
    if any(b.get("avg") is None for b in window):
        return None
    below = sum(1 for b in window if b["close"] < b["avg"]) / len(window)
    if below >= VWAP_BELOW_FRAC:
        return -1
    if all(b["low"] >= b["avg"] * VWAP_TOLERANCE for b in window) and window[-1]["close"] > window[-1]["avg"]:
        return 1
    return 0


def _vote_volume(window: list[dict]) -> int:
    up = down = 0.0
    for prev, cur in zip(window, window[1:]):
        if cur["close"] > prev["close"]:
            up += cur["vol"] or 0
        elif cur["close"] < prev["close"]:
            down += cur["vol"] or 0
    if down == 0:
        return 1 if up > 0 else 0
    ratio = up / down
    if ratio >= VOLUME_RATIO_UP:
        return 1
    if ratio <= VOLUME_RATIO_DOWN:
        return -1
    return 0


def _vote_sector(row: dict) -> int | None:
    board_pct, excess, pct = row.get("board_pct"), row.get("excess"), row.get("pct_chg")
    if board_pct is None or excess is None or pct is None:
        return None
    if excess >= 0 and board_pct > 0:
        return 1
    if pct >= LONELY_PCT and board_pct <= 0:
        return -1
    return 0


def _window_delta(window: list[dict], flow: list[dict] | None) -> float | None:
    """窗口内 Δ主力 / 成交额（%）；资金点缺或成交额为 0 → None。"""
    if not flow:
        return None
    m0, m1 = _flow_at(flow, window[0]["t"]), _flow_at(flow, window[-1]["t"])
    amount = sum(b["amount"] or 0 for b in window[1:])
    if m0 is None or m1 is None or amount <= 0:
        return None
    return (m1 - m0) / amount * 100


def _vote_pb_flow(window: list[dict], flow: list[dict] | None) -> int | None:
    ratio = _window_delta(window, flow)
    if ratio is None:
        return None
    if ratio <= -PB_FLOW_OUT:
        return -1
    if ratio >= -PB_FLOW_HELD:
        return 1
    return 0


def _vote_pb_vwap(window: list[dict]) -> int | None:
    if any(b.get("avg") is None for b in window):
        return None
    # 2026-12-14 L2 审计修复：须在窗口前段真正跌破过均价后再站回均价，
    # 避免高位急跌尚未砸穿均价的半山腰票被误标「收回均价 +1」
    reclaimed = (
        any(b["close"] < b["avg"] for b in window[:-PB_RECLAIM_BARS])
        and all(b["close"] > b["avg"] for b in window[-PB_RECLAIM_BARS:])
    )
    if reclaimed:
        return 1
    below = sum(1 for b in window if b["close"] < b["avg"]) / len(window)
    return -1 if below >= PB_VWAP_BELOW_FRAC else 0


def _vote_pb_volume(window: list[dict]) -> int:
    up = down = 0.0
    for prev, cur in zip(window, window[1:]):
        if cur["close"] > prev["close"]:
            up += cur["vol"] or 0
        elif cur["close"] < prev["close"]:
            down += cur["vol"] or 0
    if up == 0:
        return -1 if down > 0 else 0
    ratio = down / up
    if ratio <= PB_VOLUME_QUIET:
        return 1
    if ratio >= PB_VOLUME_HEAVY:
        return -1
    return 0


def _vote_pb_sector(row: dict) -> int | None:
    board_pct, excess = row.get("board_pct"), row.get("excess")
    if board_pct is None or excess is None:
        return None
    if board_pct < 0 and excess >= PB_FOLLOW_EXCESS:
        return 1
    if board_pct >= 0 and excess <= PB_LONELY_EXCESS:
        return -1
    return 0


def _vote_seal(bars: list[dict], row: dict) -> int:
    """封板质量票（2026-12-14 L2 审计降级 seal=+1）：
    保留全部 -1 炸板/大幅缩水/尾盘小封单风控判据（供 sealed trap 与 watch_takeprofit 消费）；
    28 天实盘验证 seal=+1 反向（leader sealed real n=45 T+1=-1.91% 胜率 28.9%、全库去重 n=81
    T+1=-0.60% 劣于 seal=0/-1），取消 +1 看多加分，正常封板一律返回 0 中性观测。"""
    limit = row.get("limit_up")
    sealed = [_at_limit(b["close"], limit) for b in bars]
    if not any(sealed):
        # 只触板未收在板上：按炸板处理（从首次触板算持续时长）
        first_touch = next((i for i, b in enumerate(bars) if _at_limit(b["high"], limit)), None)
        if first_touch is None:   # 只有快照 high 触板、分钟线没捕到：时长不可判
            return 0
        return -1 if len(bars) - 1 - first_touch >= SEAL_BROKEN_MIN else 0
    first_seal = sealed.index(True)
    last_seal = len(sealed) - 1 - sealed[::-1].index(True)
    now_sealed = sealed[-1]
    seal_amount = row.get("seal_amount")
    shrink = row.get("seal_shrink_pct")

    if not now_sealed and len(bars) - 1 - last_seal >= SEAL_BROKEN_MIN:
        return -1
    if shrink is not None and shrink >= SEAL_SHRINK_BAD:
        return -1
    if (now_sealed and bars[first_seal]["t"] >= SEAL_LATE_HHMM
            and seal_amount is not None and seal_amount < SEAL_SMALL_YUAN):
        return -1
    return 0


def compute_verdict(bars: list[dict], flow: list[dict] | None, row: dict) -> dict:
    """bars=当日分钟线（升序），flow=分钟主力累计，row=快照行。返回判词字典。"""
    last = bars[-1] if bars else None
    out = {
        "verdict": "unknown",
        "votes": {},
        "branch": "normal",
        "hhmm": last["t"] if last else "",
        "price": row.get("price") if row.get("price") is not None else (last["close"] if last else None),
    }
    if len(bars) < MIN_BARS:
        return out
    window = bars[-WINDOW:]
    limit = row.get("limit_up")
    if limit is None:   # 分不清封板/普通分支：fail-closed，不让封板票混进普通判据
        return out
    touched = _at_limit(row.get("high"), limit) or any(_at_limit(b["high"], limit) for b in bars)

    if touched:
        out["branch"] = "sealed"
        votes = {"seal": _vote_seal(bars, row), "vwap": _vote_vwap(window), "sector": _vote_sector(row)}
        key_negative = votes["seal"] == -1
    else:
        p0, p1 = window[0]["close"], window[-1]["close"]
        change = (p1 / p0 - 1) * 100 if p0 else 0.0
        if change <= -PB_DROP_MIN_PCT:
            return _pullback_verdict(out, window, flow, row)
        if change < RISE_MIN_PCT:
            out["votes"] = {"vwap": _vote_vwap(window), "volume": _vote_volume(window),
                            "sector": _vote_sector(row)}
            out["verdict"] = "flat"
            return out
        votes = {"flow": _vote_flow(window, flow), "vwap": _vote_vwap(window),
                 "volume": _vote_volume(window), "sector": _vote_sector(row)}
        key_negative = votes["flow"] == -1
    out["votes"] = votes

    valid = [v for v in votes.values() if v is not None]
    if len(valid) < 3 or (out["branch"] == "normal" and votes["flow"] is None):
        return out
    negatives = valid.count(-1)
    if key_negative and negatives >= 2:
        out["verdict"] = "trap"
    elif valid.count(1) >= 3 and negatives == 0:
        out["verdict"] = "real"
    else:
        out["verdict"] = "doubt"
    return out


def _pullback_verdict(out: dict, window: list[dict], flow: list[dict] | None, row: dict) -> dict:
    """回落判词（2026-11-11 P2；2026-12-14 L2 审计降级 washout）：
    资金− 且 ≥2 票− → 疑似出货；其余回落统一归回落存疑（28天实盘 washout n=23 股日
    obs=-1.01% / T+1=-1.01% 证伪，不再产出看多 washout）；有效票 <3 或资金票缺 → 判不了。"""
    out["branch"] = "pullback"
    votes = {"flow": _vote_pb_flow(window, flow), "vwap": _vote_pb_vwap(window),
             "volume": _vote_pb_volume(window), "sector": _vote_pb_sector(row)}
    out["votes"] = votes
    valid = [v for v in votes.values() if v is not None]
    if len(valid) < 3 or votes["flow"] is None:
        return out
    negatives = valid.count(-1)
    if votes["flow"] == -1 and negatives >= 2:
        out["verdict"] = "dump"
    else:
        out["verdict"] = "pullback_doubt"
    return out


def verdict_signal(verdict: dict) -> dict:
    """判词 → WatchSignal（key 固定 verdict，由调用方插到 signals[0]）。"""
    label, level = _LABELS[verdict["verdict"]]
    parts = []
    for key, value in (verdict.get("votes") or {}).items():
        mark = "?" if value is None else {1: "+", 0: "0", -1: "−"}[value]
        parts.append(f"{_VOTE_NAMES[key]}{mark}")
    return {"key": "verdict", "label": label, "level": level, "detail": " ".join(parts)}


# ---------------------------------------------------------------- 分钟数据

def parse_trends(payload: dict) -> list[dict]:
    lines = ((payload or {}).get("data") or {}).get("trends") or []
    rows = [str(line).split(",") for line in lines]
    rows = [r for r in rows if len(r) >= 8]
    if not rows:
        raise ValueError("empty trends")
    latest = max(r[0][:10] for r in rows)
    out = []
    for r in rows:
        if r[0][:10] != latest:
            continue
        o, c, h, lo, v, a, avg = (float(x) for x in r[1:8])
        out.append({"t": r[0][11:16], "open": o, "close": c, "high": h, "low": lo,
                    "vol": v, "amount": a, "avg": avg})
    return out


def parse_minute_flow(payload: dict) -> list[dict]:
    lines = ((payload or {}).get("data") or {}).get("klines") or []
    out = []
    for line in lines:
        parts = str(line).split(",")
        if len(parts) < 2:
            continue
        # 小/中/大/超大单列（f53–f56，请求本就带回）：撤退提醒看筹码去向用，缺列为 None
        sizes = [float(x) if x not in ("", "-") else None for x in parts[2:6]]
        sizes += [None] * (4 - len(sizes))
        out.append({"t": parts[0][11:16], "main": float(parts[1]),
                    "small": sizes[0], "mid": sizes[1], "large": sizes[2], "xlarge": sizes[3]})
    if not out:
        raise ValueError("empty minute flow")
    return out


def _secid(code: str) -> str:
    return f"{'1' if code.startswith(('6', '5', '9')) else '0'}.{code}"


# 2026-12-14 L2 审查修复：失败短负缓存（15s）+ singleflight，消除单次 /watchlist/snapshot
# 内 pull_trap_verdict / t0_v31_engine / watch_takeprofit 三连调导致的 12× 失败雪崩放大。
NEGATIVE_CACHE_TTL = 15.0
_NEG_SENTINEL = object()
_minute_cache: dict[tuple[str, str], tuple] = {}
_minute_inflight: dict[tuple[str, str], threading.Event] = {}
_minute_lock = threading.Lock()


def _cached(kind: str, code: str, loader):
    key = (kind, code)
    while True:
        with _minute_lock:
            hit = _minute_cache.get(key)
            if hit is not None:
                now_mono = time.monotonic()
                if len(hit) == 3 and hit[1] is _NEG_SENTINEL:
                    if now_mono - hit[0] < NEGATIVE_CACHE_TTL:
                        raise hit[2]
                elif now_mono - hit[0] < MINUTE_CACHE_TTL:
                    return hit[1]
            waiter = _minute_inflight.get(key)
            if waiter is None:
                my_event = threading.Event()
                _minute_inflight[key] = my_event
                break
        if not waiter.wait(timeout=15.0):
            raise TimeoutError(f"minute_cache inflight timeout: {kind}:{code}")

    try:
        value = loader()
    except Exception as exc:
        with _minute_lock:
            _minute_cache[key] = (time.monotonic(), _NEG_SENTINEL, exc)
            if _minute_inflight.get(key) is my_event:
                _minute_inflight.pop(key, None)
        my_event.set()
        raise
    except BaseException:
        with _minute_lock:
            if _minute_inflight.get(key) is my_event:
                _minute_inflight.pop(key, None)
        my_event.set()
        raise

    with _minute_lock:
        _minute_cache[key] = (time.monotonic(), value)
        if _minute_inflight.get(key) is my_event:
            _minute_inflight.pop(key, None)
    my_event.set()
    return value


def _trends_from_tx(code: str) -> list[dict]:
    """东财 trends2 整族被掐时的腾讯 minute 兜底（2026-12-09，可用源三族铁律）。

    bars 行 = [HH:MM, 收, 高|None, 低|None, 量(手), 额(元)]（minute_archive.parse_tx_minute
    已把 09:30 竞价并入 09:31、逐分钟差分还原）。腾讯无高低价与均价：高/低缺用收
    兜底，open 取 close；均价按累计额÷累计量(手)×100 递推，无额则 sum(收×量)/sum(量)，
    仍为 0 用 close。返回与 parse_trends 同形，调用方无感。
    """
    import minute_archive

    _trade_date, bars = minute_archive.fetch_tx(code)
    if not bars:
        raise ValueError("empty tx trends")
    out: list[dict] = []
    cum_vol = cum_amount = 0.0
    notional = 0.0
    for bar in bars:
        t, close, high, low, vol, amount = list(bar[:6]) + [None] * max(0, 6 - len(bar))
        c = float(close)
        v = float(vol or 0.0)
        a = float(amount or 0.0)
        cum_vol += v
        cum_amount += a
        notional += c * v
        avg = c
        if cum_amount > 0 and cum_vol > 0:
            avg = cum_amount / cum_vol / 100.0
        elif notional > 0:
            avg = notional / cum_vol
        out.append({"t": str(t), "open": c, "close": c,
                    "high": float(high) if high is not None else c,
                    "low": float(low) if low is not None else c,
                    "vol": v, "amount": a, "avg": avg})
    return out


def fetch_trends(code: str) -> list[dict]:
    """东财 trends2 五域链 → 腾讯 minute 兜底；两族都失败才抛（抛东财原异常）。"""
    import emhttp

    def load():
        try:
            payload = emhttp.get_json_first_ok(
                [f"{h}/api/qt/stock/trends2/get" for h in _EM_HOSTS],
                params={"secid": _secid(code), "fields1": "f1,f2,f3",
                        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58", "iscr": "0", "ndays": "1"},
                timeout=8, validate=parse_trends,
            )
            return parse_trends(payload)
        except Exception as em_exc:
            try:
                bars = _trends_from_tx(code)
            except Exception as tx_exc:
                logger.info("verdict_trends_tx_fallback_failed code=%s err=%s: %s",
                            code, type(tx_exc).__name__, str(tx_exc)[:160])
                raise em_exc
            logger.info("verdict_trends_tx_fallback code=%s bars=%d", code, len(bars))
            return bars
    return _cached("trends", code, load)


def fetch_minute_flow(code: str) -> list[dict]:
    import emhttp

    def load():
        # 2026-12-14 L2 审查修复：fflow/kline klt=1 传 lmt=0 实测 100% RemoteDisconnected
        # 且会在半开期反复重锁 emhttp push2 全局桶；改 250 完整覆盖全日 241 分钟。
        payload = emhttp.get_json_first_ok(
            [f"{h}/api/qt/stock/fflow/kline/get" for h in _EM_HOSTS],
            params={"secid": _secid(code), "lmt": "250", "klt": "1", "fields1": "f1,f2,f3,f7",
                    "fields2": "f51,f52,f53,f54,f55,f56"},
            timeout=8, validate=parse_minute_flow,
        )
        return parse_minute_flow(payload)
    return _cached("flow", code, load)


_LOG_THROTTLE_SECONDS = 60.0
_log_throttle_lock = threading.Lock()
_log_throttle_last: dict[str, float] = {}


def _is_expected_source_error(exc: BaseException) -> bool:
    import http.client
    from urllib.error import URLError
    import emhttp

    return isinstance(
        exc,
        (emhttp.EastmoneyCircuitOpen, URLError, TimeoutError, OSError, http.client.HTTPException),
    )


def _warn_throttled(kind: str, code: str, exc: BaseException) -> None:
    """东财熔断/断连降级为节流单行日志（2026-12-08 Wave 1 止血 204MB traceback 刷屏）。"""
    if not _is_expected_source_error(exc):
        logger.warning("%s code=%s", kind, code, exc_info=True)
        return
    now = time.monotonic()
    with _log_throttle_lock:
        last = _log_throttle_last.get(kind, 0.0)
        if now - last < _LOG_THROTTLE_SECONDS:
            return
        _log_throttle_last[kind] = now
    logger.warning("%s code=%s err=%s: %s", kind, code, type(exc).__name__, str(exc)[:160])


def _fallback_ths_minute_flow(code: str, trade_date: str | None = None) -> list[dict] | None:
    """东财 fflow 断供时，复用本地同花顺分钟采样（watch_flow_samples family='ths'）构造同形序列。

    严禁与东财序列混算：仅在东财 fflow 整体失败时启用；每分钟保留最后一个采样点，
    映射到 HH:MM 供 _flow_at 按窗口差分。无有效样本返回 None（fail-closed）。
    """
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo
        import watch_takeprofit
        import watchlist_monitor as wm

        today_iso = str(trade_date or datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat())
        samples = wm.get_ths_flow_samples(code, today_iso)
        if len(samples) < 2:
            return None
        by_min: dict[str, float] = {}
        for ts_sec, val in samples:
            hhmm = watch_takeprofit.ts_seconds_to_hhmm(float(ts_sec), today_iso)
            by_min[hhmm] = float(val)
        if len(by_min) < 2:
            return None
        return [
            {"t": hhmm, "main": by_min[hhmm], "small": None, "mid": None, "large": None, "xlarge": None}
            for hhmm in sorted(by_min)
        ]
    except Exception:
        logger.debug("verdict_ths_flow_fallback_failed code=%s", code, exc_info=True)
        return None


def verdict_for_row(row: dict, trade_date: str | None = None) -> tuple[dict, bool]:
    """单票判词。返回 (verdict, data_gap)。分时失败 → 判不了；资金失败先走 THS 采样兜底，仍缺才置 flow=None。"""
    code = str(row["code"])
    try:
        bars = fetch_trends(code)
    except Exception as exc:
        _warn_throttled("verdict_trends_failed", code, exc)
        return compute_verdict([], None, row), True
    gap = False
    flow_source: str | None = None
    try:
        flow = fetch_minute_flow(code)
    except Exception as exc:
        _warn_throttled("verdict_flow_failed", code, exc)
        ths_flow = _fallback_ths_minute_flow(code, trade_date)
        if ths_flow:
            flow = ths_flow
            flow_source = "ths_sample"
            # 检查窗口首尾是否真能对齐，对齐不上仍诚实标 gap=True
            win = bars[-WINDOW:] if len(bars) >= MIN_BARS else []
            if not win or _flow_at(flow, win[0]["t"]) is None or _flow_at(flow, win[-1]["t"]) is None:
                gap = True
        else:
            flow, gap = None, True
    verdict = compute_verdict(bars, flow, row)
    if flow_source:
        verdict["flow_source"] = flow_source
    return verdict, gap


def attach_verdicts(stocks: list[dict], payload: dict, source: str, conn_factory, *,
                    emit_signal: bool = True) -> None:
    """快照行附判词（row.verdict）+ 可选 chip（signals[0]）+ 台账。只在交易时段跑；
    整体异常静默降级。emit_signal=False（2026-12-09 自选页）：判词只落 row 与台账，
    不占 signals 行位——自选页信号行位让给做T v3.1 引擎。"""
    if not VERDICT_ENABLED or not payload.get("in_session"):
        return
    from concurrent.futures import ThreadPoolExecutor

    active = [r for r in stocks if not r.get("suspended") and r.get("price") is not None]
    if not active:
        return
    today_iso = str(payload.get("today") or "") or None
    with ThreadPoolExecutor(max_workers=6, thread_name_prefix="verdict") as pool:
        results = list(pool.map(lambda r: verdict_for_row(r, today_iso), active))
    entries = []
    any_gap = False
    for row, (verdict, gap) in zip(active, results):
        any_gap = any_gap or gap
        row["verdict"] = verdict
        # 2026-11-10「信号灯要实用」：只有真拉/疑似诱多上行，其余只留 row.verdict 与台账
        if emit_signal and verdict["verdict"] in ACTIONABLE_VERDICTS:
            row["signals"] = [verdict_signal(verdict)] + list(row.get("signals") or [])
        entries.append({"code": row["code"], "name": row.get("name") or "", "verdict": verdict})
    if any_gap and "minute_data" not in payload.setdefault("source_gaps", []):
        payload["source_gaps"].append("minute_data")
    try:
        record_verdicts(entries, payload["today"], source, conn_factory)
    except Exception:
        logger.exception("verdict_ledger_failed")


# ---------------------------------------------------------------- 台账

_LEDGER_SQL = """
CREATE TABLE IF NOT EXISTS watch_verdict_ledger (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    date          TEXT NOT NULL,
    code          TEXT NOT NULL,
    name          TEXT DEFAULT '',
    source        TEXT NOT NULL,
    hhmm          TEXT DEFAULT '',
    verdict       TEXT NOT NULL,
    price         REAL,
    branch        TEXT DEFAULT '',
    votes_json    TEXT DEFAULT '{}',
    obs_ret_close REAL,
    t1_ret_net    REAL,
    settled       INTEGER DEFAULT 0
)
"""

_last_verdict: dict[tuple[str, str, str], str] = {}
_hydrated: set[tuple[str, str]] = set()
_ledger_lock = threading.Lock()


def reset_ledger_memory() -> None:
    with _ledger_lock:
        _last_verdict.clear()
        _hydrated.clear()


def record_verdicts(entries: list[dict], date_iso: str, source: str, conn_factory) -> int:
    """判词变化才追加一行（同判词重复轮询不写）。重启后从当日台账水化。"""
    conn = conn_factory()
    try:
        conn.execute(_LEDGER_SQL)
        with _ledger_lock:
            if (date_iso, source) not in _hydrated:
                for r in conn.execute(
                    "SELECT code, verdict FROM watch_verdict_ledger WHERE date=? AND source=? ORDER BY id",
                    (date_iso, source),
                ):
                    _last_verdict[(date_iso, source, r[0])] = r[1]
                _hydrated.add((date_iso, source))
            fresh = []
            for e in entries:
                key = (date_iso, source, str(e["code"]))
                v = e["verdict"]
                if _last_verdict.get(key) == v["verdict"]:
                    continue
                _last_verdict[key] = v["verdict"]
                fresh.append((date_iso, str(e["code"]), e.get("name") or "", source, v.get("hhmm") or "",
                              v["verdict"], v.get("price"), v.get("branch") or "",
                              json.dumps(v.get("votes") or {}, ensure_ascii=False)))
        if fresh:
            conn.executemany(
                "INSERT INTO watch_verdict_ledger (date, code, name, source, hhmm, verdict, price, branch, votes_json)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                fresh,
            )
            conn.commit()
        return len(fresh)
    finally:
        conn.close()


def _default_bars(code: str, date_iso: str) -> list[dict]:
    import eval_engine
    import tushare_client as tc

    return tc.get_kline(code, days=eval_engine.kline_days_needed(1, date_iso), date_iso=None) or []


def settle_verdicts(conn_factory, bars_fetcher=None, *, trade_dates_after=None,
                    elapsed_through=None) -> dict:
    """T+1 开盘口径结算：T+1 开→T+1 收，扣往返成本；停牌/缺价/未到期不结算不顺延。
    观察口径 obs_ret_close（判词价→当日收盘，不可交易）单列。已结算行不再更新。"""
    import eval_engine

    bars_fetcher = bars_fetcher or _default_bars
    conn = conn_factory()
    try:
        conn.execute(_LEDGER_SQL)
        pending = [dict(r) for r in conn.execute(
            "SELECT id, date, code, price FROM watch_verdict_ledger"
            f" WHERE settled=0 AND verdict NOT IN {NON_SETTLED_VERDICTS!r}"
        )]
        settled = 0
        bars_cache: dict[tuple[str, str], list] = {}
        for row in pending:
            key = (row["code"], row["date"])
            if key not in bars_cache:
                try:
                    bars_cache[key] = bars_fetcher(row["code"], row["date"])
                except Exception:
                    logger.warning("verdict_settle_bars_failed code=%s", row["code"], exc_info=True)
                    bars_cache[key] = []
            bars = bars_cache[key]
            kwargs = {}
            if trade_dates_after is not None:
                kwargs["trade_dates_after"] = trade_dates_after(row["date"], 1)
            if elapsed_through is not None:
                kwargs["elapsed_through"] = elapsed_through()
            result = eval_engine.evaluate_forward(bars, row["date"], 1, baseline="t1_open", **kwargs)
            if result is None or not result.day_returns or result.day_returns[0] is None:
                continue
            day_close = next((b.get("close") for b in bars if b.get("date") == row["date"]), None)
            obs = (round((day_close / row["price"] - 1) * 100, 2)
                   if day_close and row["price"] else None)
            conn.execute(
                "UPDATE watch_verdict_ledger SET t1_ret_net=?, obs_ret_close=?, settled=1"
                " WHERE id=? AND settled=0",
                (round(result.day_returns[0] - VERDICT_ROUND_TRIP_COST_PCT, 2), obs, row["id"]),
            )
            settled += 1
        conn.commit()
        return {"pending": len(pending), "settled": settled}
    finally:
        conn.close()


def verdict_stats(conn_factory) -> dict:
    """按判词分档战绩。同股同日同判词只计首行（同一 T+1 结果不重复计数）。
    零已结算样本时均值/胜率为 None，不编造。"""
    conn = conn_factory()
    try:
        conn.execute(_LEDGER_SQL)
        rows = [dict(r) for r in conn.execute(
            "SELECT date, code, verdict, settled, t1_ret_net, obs_ret_close FROM watch_verdict_ledger"
            " WHERE id IN (SELECT MIN(id) FROM watch_verdict_ledger GROUP BY date, code, verdict)"
        )]
    finally:
        conn.close()
    by_verdict = {}
    for verdict in _LABELS:
        group = [r for r in rows if r["verdict"] == verdict]
        done = [r for r in group if r["settled"] and r["t1_ret_net"] is not None]
        nets = [r["t1_ret_net"] for r in done]
        obs = [r["obs_ret_close"] for r in done if r["obs_ret_close"] is not None]
        by_verdict[verdict] = {
            "label": _LABELS[verdict][0],
            "n_settled": len(done),
            "n_pending": len(group) - len(done) if verdict not in NON_SETTLED_VERDICTS else 0,
            "n_total": len(group),
            "days": len({r["date"] for r in done}),
            "mean_t1_net": round(sum(nets) / len(nets), 2) if nets else None,
            "win_rate": round(sum(1 for n in nets if n > 0) / len(nets) * 100, 1) if nets else None,
            "mean_obs_close": round(sum(obs) / len(obs), 2) if obs else None,
        }
    return {"by_verdict": by_verdict, "cost_pct": VERDICT_ROUND_TRIP_COST_PCT}
