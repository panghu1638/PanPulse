# -*- coding: utf-8 -*-
"""通达信《双层智能做T v3.1》第一层核心：盘中高抛/回补观察灯（2026-12-09 立项）。

纯观察信号：只往自选快照行写 row["t0"] 与 signals chip，**不进任何买卖/纪律闸链**，
不触发盯单规则与飞书推送；按 t0_signal_ledger 影子台账攒证据，样本过
MIN_FORWARD_DAYS 个交易日后另开任务按 T+1 口径结算证伪。

递推口径（逐根递推、零未来函数）：
- 首根 px=(开×2+收)/3，其余 px=收；均价 vwap=Σ(px×量)/Σ量（全 0 回退 bar.avg）；
- 均价升 := 均价 > EMA(均价, 8)×1.0008，与涨幅 >2% 且在昨收上共同构成「强势」；
- 轨道线 rail = vwap + eff%×昨收，eff=max(基准轨, 振幅×0.35)，强势时 ≥ 扩展轨；
- 早盘高抛（第 3~45 根，全日至多一次）：贴近近日高点（HHVBARS 1~3）、拐头向下、仍在轨道上 → 卖；
- 回补：常单回到均价下方且 ≤ 卖价×0.994 拐头向上；弱单（卖时在昨收下）需深补
  （偏离 ≤ deep_thr 且 ≤ 卖价×0.988）或尾盘（第 215 根起）≤ 卖价×0.994。
- 逼空停手闸：全市场上涨占比 > 62% 或涨幅中位数 > 0.5% 时只记 blocked_sell，不出卖点
  （逼空日做T卖飞是主亏源）。

数据源复用 pull_trap_verdict.fetch_trends（东财 trends2 → 腾讯 minute 兜底，60s 缓存）。
"""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

logger = logging.getLogger(__name__)

# 全局开关：测试环境由根 conftest 默认关闭（防既有快照测试打真网络），生产恒开。
T0_ENGINE_ENABLED = True
SQUEEZE_UP_RATIO_PCT = 62.0     # 上涨占比 > 62% 视为逼空，停手不出卖点
SQUEEZE_MEDIAN_PCT = 0.5        # 涨幅中位数 > 0.5% 同上
MIN_FORWARD_DAYS = 20           # 影子台账攒满 20 个交易日再结算，样本不足不下结论

EMA8_ALPHA = 2.0 / 9.0
SELL_SEQ_MAX = 45               # 早盘高抛只在第 3~45 根（约 09:33~10:15）
WEAK_TAIL_SEQ = 215             # 弱单尾盘回补起始根（约 14:25）
COVER_PCT = 0.994               # 常单回补：≤ 卖价 ×0.994（扣成本仍有价差）
DEEP_COVER_PCT = 0.988          # 弱单深补：≤ 卖价 ×0.988

_BREADTH_TTL = 60.0
_breadth_cache: dict[str, tuple[float, dict | None]] = {}
_breadth_lock = threading.Lock()

_REGIME_LABELS = {"strong": "强·护主升", "neutral": "震·宜倒T", "weak": "弱·防接刀"}


def _thresholds(code: str) -> tuple[bool, float, float, float, float]:
    """20cm 票（30/68 开头）轨道与涨幅上限整体放宽，与 10cm 票分档。"""
    is_20 = code.startswith(("30", "68"))
    base_thr = 2.6 if is_20 else 1.5
    ext_thr = 4.5 if is_20 else 2.8
    deep_thr = -2.0 if is_20 else -1.2
    cap_gain = 18.8 if is_20 else 9.4
    return is_20, base_thr, ext_thr, deep_thr, cap_gain


def _squeeze_blocked(market_breadth: dict | None) -> bool:
    if not market_breadth:
        return False
    up_ratio = market_breadth.get("up_ratio_pct")
    median = market_breadth.get("median_pct_chg")
    try:
        if up_ratio is not None and float(up_ratio) > SQUEEZE_UP_RATIO_PCT:
            return True
        if median is not None and float(median) > SQUEEZE_MEDIAN_PCT:
            return True
    except (TypeError, ValueError):
        return False
    return False


def _f(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def evaluate_t0_v31(code: str, bars: list[dict], prev_close: float, *, open_price: float | None = None,
                    live_high: float | None = None, market_breadth: dict | None = None) -> dict:
    """纯函数：当日分钟线（升序）→ 做T v3.1 状态。bars 为空或昨收非法抛 ValueError。"""
    code = str(code)
    if not bars:
        raise ValueError("t0: empty bars")
    prev_close = float(prev_close)
    if not prev_close > 0:
        raise ValueError("t0: prev_close must be positive")
    _, base_thr, ext_thr, deep_thr, cap_gain = _thresholds(code)
    squeeze_blocked = _squeeze_blocked(market_breadth)

    closes: list[float] = []
    cum_pv = cum_vol = 0.0
    ema8: float | None = None
    ch = cl = None
    cc = -float("inf")
    cc_idx = 0
    sell: dict | None = None
    cover: dict | None = None
    blocked_sell: dict | None = None

    amp = gain = dev = eff = rail_price = 0.0
    vwap = None
    hb = 0
    near_hi = turn_dn = turn_up = on_rail = strong = weak = False
    last_t = ""
    last_c = float(prev_close)

    for i, b in enumerate(bars):
        seq = i + 1
        c = float(b["close"])
        v = float(b.get("vol") or 0.0)
        last_t, last_c = str(b.get("t") or ""), c
        op = _f(open_price) if (i == 0 and open_price is not None) else _f(b.get("open"))
        if op is None:
            op = c
        px = (op * 2.0 + c) / 3.0 if i == 0 else c
        closes.append(c)
        cum_pv += px * v
        cum_vol += v
        if cum_vol > 0:
            vwap = cum_pv / cum_vol
        else:
            vwap = _f(b.get("avg")) or c
        ema8 = vwap if ema8 is None else ema8 + EMA8_ALPHA * (vwap - ema8)   # EMA(均价, 8)
        hi = _f(b.get("high"))
        lo = _f(b.get("low"))
        if i == len(bars) - 1 and live_high is not None:
            live = _f(live_high)
            if live is not None and (hi is None or live > hi):
                hi = live
        ch = c if ch is None else max(ch, hi if hi is not None else c)
        cl = c if cl is None else min(cl, lo if lo is not None else c)
        if c > cc:
            cc, cc_idx = c, i
        hb = i - cc_idx                                  # HHVBARS(C, 0)
        amp = (ch - cl) / prev_close * 100.0
        dyn = max(base_thr, amp * 0.35)
        gain = (c / prev_close - 1.0) * 100.0
        dev = (c - vwap) / prev_close * 100.0
        strong = bool(c > prev_close and vwap > ema8 * 1.0008 and gain > 2.0)
        weak = bool(c < prev_close)
        eff = max(dyn, ext_thr) if strong else dyn
        rail_price = vwap + eff / 100.0 * prev_close
        near_hi = 1 <= hb <= 3
        turn_dn = seq >= 3 and c < closes[i - 1]
        turn_up = seq >= 3 and closes[i - 1] < closes[i - 2] and c > closes[i - 1]
        on_rail = c >= rail_price

        # 早盘高抛全日至多一次（对齐通达信 COUNT(一卖原, 0)=1）：回补闭环后不再二卖
        if sell is None and SELL_SEQ_MAX >= seq >= 3 and gain < cap_gain and near_hi and turn_dn and on_rail:
            if squeeze_blocked:
                if blocked_sell is None:
                    blocked_sell = {"time": last_t, "price": c, "gain_pct": round(gain, 2)}
            else:
                sell = {"time": last_t, "price": c, "weak": weak, "gain_pct": round(gain, 2), "seq": seq}
        elif sell is not None and cover is None and turn_up:
            if not sell["weak"]:
                if c <= vwap and c <= sell["price"] * COVER_PCT:
                    cover = {"time": last_t, "price": c, "kind": "cover"}
            else:
                deep = dev <= deep_thr and c <= sell["price"] * DEEP_COVER_PCT
                tail = seq >= WEAK_TAIL_SEQ and c <= sell["price"] * COVER_PCT
                if deep or tail:
                    cover = {"time": last_t, "price": c, "kind": "deep_cover"}
            if cover is not None:
                cover["profit_pct"] = round((sell["price"] - c) / sell["price"] * 100.0, 2)
                cover["seq"] = seq

    if strong:
        regime = "strong"
    elif weak:
        regime = "weak"
    else:
        regime = "neutral"
    if sell is not None and cover is None:
        state = "sold_wait_cover"
    elif cover is not None:
        state = "closed"
    elif blocked_sell is not None:
        state = "blocked_squeeze"
    else:
        state = "idle"

    signals: list[dict] = []
    if state == "sold_wait_cover" and sell is not None:
        signals.append({
            "key": "t0_sell", "label": "高抛·验", "level": "down",
            "detail": f"{sell['price']:.2f} {'弱单待深补' if sell['weak'] else '待均价补'}",
        })
    elif state == "closed" and cover is not None:
        deep = cover["kind"] == "deep_cover"
        signals.append({
            "key": "t0_deep_cover" if deep else "t0_cover",
            "label": "深补·验" if deep else "回补·验", "level": "up",
            "detail": f"{cover['price']:.2f} 锁盈+{cover['profit_pct']:.1f}%",
        })

    return {
        "version": "v3.1",
        "regime": regime,
        "regime_label": _REGIME_LABELS[regime],
        "rail_pct": round(eff, 2),
        "rail_price": round(rail_price, 2),
        "dev_pct": round(dev, 2),
        "vwap": round(vwap, 2) if vwap is not None else None,
        "on_rail": bool(on_rail),
        "squeeze_blocked": bool(squeeze_blocked),
        "market_up_ratio_pct": (market_breadth or {}).get("up_ratio_pct"),
        "state": state,
        "sell": sell,
        "cover": cover,
        "blocked_sell": blocked_sell,
        "signals": signals,
        # 观测辅助字段（前端不展示也不影响判词）
        "hhmm": last_t,
        "price": last_c,
        "bar_count": len(bars),
        "amp_pct": round(amp, 2),
        "gain_pct": round(gain, 2),
        "hhv_bars": hb,
        "strong": bool(strong),
        "weak": bool(weak),
    }


# ---------------------------------------------------------------- 影子台账

_LEDGER_SQL = """
CREATE TABLE IF NOT EXISTS t0_signal_ledger (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_date    TEXT NOT NULL,
    code          TEXT NOT NULL,
    name          TEXT DEFAULT '',
    signal_kind   TEXT NOT NULL,
    hhmm          TEXT DEFAULT '',
    price         REAL,
    profit_pct    REAL,
    regime        TEXT DEFAULT '',
    rail_pct      REAL,
    dev_pct       REAL,
    detail        TEXT DEFAULT '',
    created_at    TEXT DEFAULT '',
    UNIQUE(trade_date, code, signal_kind)
)
"""


def ensure_table(conn) -> None:
    conn.execute(_LEDGER_SQL)


def record_signals(entries: list[dict], today_iso: str, conn_factory) -> int:
    """按 (trade_date, code, signal_kind) 幂等落库（同日同票同信号只记首条）。返回新写入行数。"""
    if not entries:
        return 0
    conn = conn_factory()
    try:
        ensure_table(conn)
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%S")
        before = conn.total_changes
        conn.executemany(
            "INSERT OR IGNORE INTO t0_signal_ledger (trade_date, code, name, signal_kind, hhmm, price,"
            " profit_pct, regime, rail_pct, dev_pct, detail, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (today_iso, str(e["code"]), e.get("name") or "", str(e["signal_kind"]),
                 e.get("hhmm") or "", e.get("price"), e.get("profit_pct"), e.get("regime") or "",
                 e.get("rail_pct"), e.get("dev_pct"), e.get("detail") or "", now_iso)
                for e in entries
            ],
        )
        conn.commit()
        return conn.total_changes - before
    finally:
        conn.close()


# ---------------------------------------------------------------- 市场广度

def _get_market_breadth(today_iso: str) -> dict | None:
    """全市场涨跌家数/中位数（复用 sector 快照里的 THS 广度），60s 缓存；任何异常返回 None。"""
    key = str(today_iso)
    now = time.monotonic()
    with _breadth_lock:
        hit = _breadth_cache.get(key)
        if hit and now - hit[0] < _BREADTH_TTL:
            return hit[1]
    value = None
    try:
        import market_sources

        rows = market_sources._read_sector_snapshots(key, limit=1) or []
        # 入参是快照行（函数内部自取 row["payload"]），不是 payload 本身
        value = market_sources._resolve_intraday_market_breadth(rows[0] if rows else None, key)
        if not isinstance(value, dict):
            value = None
    except Exception:
        logger.info("t0_market_breadth_failed", exc_info=True)
        value = None
    with _breadth_lock:
        _breadth_cache[key] = (now, value)
    return value


# ---------------------------------------------------------------- 快照接入

def _prev_close(row: dict) -> float | None:
    price, pct = _f(row.get("price")), _f(row.get("pct_chg"))
    if price is None or pct is None or price <= 0 or 1.0 + pct / 100.0 <= 0:
        return None
    return price / (1.0 + pct / 100.0)


def attach_t0_signals(stocks: list[dict], payload: dict, conn_factory) -> None:
    """自选快照行附做T v3.1 观察灯。开关关/非交易时段直接返回；逐票异常隔离不拖垮快照。"""
    if not T0_ENGINE_ENABLED or not payload.get("in_session"):
        return
    today_iso = str(payload.get("today") or "")
    if not today_iso:
        return
    market_breadth = _get_market_breadth(today_iso)
    payload["market_breadth"] = market_breadth
    active = [r for r in stocks if not r.get("suspended") and r.get("price") is not None]
    if not active:
        return
    with ThreadPoolExecutor(max_workers=6, thread_name_prefix="t0") as pool:
        results = list(pool.map(lambda r: _evaluate_row(r, market_breadth), active))
    entries: list[dict] = []
    for row, res in zip(active, results):
        if res is None:
            continue
        row["t0"] = res
        row["signals"] = list(row.get("signals") or []) + list(res["signals"])
        for sig in res["signals"]:
            entries.append({
                "code": str(row["code"]), "name": row.get("name") or "",
                "signal_kind": sig["key"], "hhmm": res.get("hhmm") or "",
                "price": (res.get("cover") or res.get("sell") or {}).get("price"),
                "profit_pct": (res.get("cover") or {}).get("profit_pct"),
                "regime": res.get("regime") or "", "rail_pct": res.get("rail_pct"),
                "dev_pct": res.get("dev_pct"), "detail": sig.get("detail") or "",
            })
    if not entries:
        return
    try:
        record_signals(entries, today_iso, conn_factory)
    except Exception:
        logger.exception("t0_signal_ledger_failed")


def _evaluate_row(row: dict, market_breadth: dict | None) -> dict | None:
    """单票评估；分时失败/昨收反推失败返回 None（逐票隔离，不拖垮快照）。"""
    import pull_trap_verdict

    try:
        prev_close = _prev_close(row)
        if prev_close is None:
            return None
        bars = pull_trap_verdict.fetch_trends(str(row["code"]))
        return evaluate_t0_v31(
            str(row["code"]), bars, prev_close,
            open_price=_f(row.get("open")),
            live_high=_f(row.get("high")),
            market_breadth=market_breadth,
        )
    except Exception as exc:
        logger.info("t0_evaluate_failed code=%s err=%s: %s",
                    row.get("code"), type(exc).__name__, str(exc)[:160])
        return None
