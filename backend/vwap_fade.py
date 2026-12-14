"""分时均价偏离回归·前向验证（2026-11-20 任务 vwap-fade-forward-validation）。

来源：分时指标实证——复盘图靠 CONST/DYNAINFO 重绘造假胜率，盘中真实信号里只有
「远离均价后拐头」有边际；升级研究（400 股 × 5 日，训练 3/样本外 2）未证实，只能前向攒样本。

2026-11-20 预注册（上线后不改参；改参 = 新臂 + 新前向起点）：
- dev = 价 − 当日累计均价；amp3 = 前 3 个交易日 (高−低)/昨收 均值；拐点按 1 分钟收盘。
- 四臂，每臂每股每日只取首个信号，信号须在倒数第 3 根及以前（保证 t+1 入场）：
  buy_norm  dev < −0.5·amp3·昨收 且拐上   sell_norm   dev > 0.5·amp3·昨收 且拐下
  buy_fixed3 dev < −3%·昨收 且拐上       sell_fixed3 dev > 3%·昨收 且拐下
- 入场 = 信号后下一分钟收盘；结算 = 当日收盘。卖臂收益取反。
- 基准 = 同日研究样本「任一分钟入场持有到收盘」均值；超额 = 臂向 ×（收益 − 基准）。
- 买入价 ≥ 涨停 / 卖出价 ≤ 跌停 / ST → tradable=0，不混算。
只标注不拦截：不进闸链、不推飞书（盯单灯 key 不在 watch_rules 白名单）。
"""
from __future__ import annotations

import logging
import sys
import threading
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import minute_archive as ma
from db import get_conn

logger = logging.getLogger(__name__)

CN_TZ = ZoneInfo("Asia/Shanghai")
K_NORM = 0.5
FIXED = 0.03
AMP_DAYS = 3
FORWARD_START = "2026-11-23"   # 之前（11-16~11-20）为设计用样本内，不入裁决
MIN_DAYS = 20
N_TESTS = 4
LIVE_HOLD_SECONDS = 180
LIVE_ENABLED = True
ARMS = ("buy_norm", "sell_norm", "buy_fixed3", "sell_fixed3")
# 2026-11-20 关「均价低吸·验」灯：样本内 +0.83% 是「相对基准」，5 天全是下跌日、绝对收益为负，
# 盘面即单边下跌接飞刀；影子账本 buy_norm 照记，前向验证（看绝对收益）通过前不亮。
LIVE_ARMS = {
    "sell_fixed3": ("vwap_fade_sell", "均价高抛·验", "down"),
}


# ---------------- 纯函数 ----------------

def _arm_hit(arm: str, dev: float, prev_close: float, amp3: float | None,
             turn_up: bool, turn_dn: bool) -> bool:
    side, kind = arm.split("_")
    if kind == "norm":
        if not amp3 or amp3 <= 0:
            return False
        thr = K_NORM * amp3 * prev_close
    else:
        thr = FIXED * prev_close
    return (dev < -thr and turn_up) if side == "buy" else (dev > thr and turn_dn)


def _vwap(bars: list[list]) -> list[float]:
    # 2026-12-10 修复：腾讯 minute 对科创板累计量按「股」返回（主板为「手」），修复前已入库的
    # 688 行 bar[4] 实为股，写死 ×100 使均价缩水 100 倍 → dev_pct 假偏离 +104%。这里按量纲
    # 对整组 bars 判定一次 shares_per_unit（股=1 / 手=100），存量 blob 不改写即可精准重算；
    # 新入库数据已由 parse_tx_minute 归一为手（零量行如停牌判为手，cv=0 时取 close 不受影响）。
    shares_per_unit = 1.0 if ma.tx_vol_is_shares((b[1], b[4], b[5]) for b in bars) else 100.0
    out, cv, ca = [], 0.0, 0.0
    for b in bars:
        cv += b[4]
        ca += b[5]
        out.append(ca / (cv * shares_per_unit) if cv > 0 else b[1])
    return out


def signals_for_day(bars: list[list], prev_close: float, amp3: float | None) -> list[dict]:
    closes = [b[1] for b in bars]
    vwap = _vwap(bars)
    n = len(closes)
    out = []
    for arm in ARMS:
        for t in range(2, n - 2):
            c0, c1, c2 = closes[t], closes[t - 1], closes[t - 2]
            dev = c0 - vwap[t]
            if _arm_hit(arm, dev, prev_close, amp3, c1 < c2 and c0 > c1, c1 > c2 and c0 < c1):
                out.append({"arm": arm, "idx": t, "dev_pct": dev / prev_close * 100})
                break
    return out


def _base_of(bars: list[list]) -> float | None:
    closes = [b[1] for b in bars]
    if len(closes) < 3:
        return None
    last = closes[-1]
    vals = [last / c - 1 for c in closes[1:-1] if c > 0]
    return sum(vals) / len(vals) if vals else None


def evaluate_day(bars_by_code: dict[str, list[list]], inputs: dict[str, dict],
                 research: set[str]) -> tuple[list[dict], float | None]:
    bases = []
    for code in research:
        if code in bars_by_code and code in inputs and not inputs[code].get("st"):
            b = _base_of(bars_by_code[code])
            if b is not None:
                bases.append(b)
    base = sum(bases) / len(bases) if bases else None
    rows = []
    for code, bars in bars_by_code.items():
        inp = inputs.get(code)
        if not inp or not inp.get("prev_close") or len(bars) < 5:
            continue
        for s in signals_for_day(bars, inp["prev_close"], inp.get("amp3")):
            t = s["idx"]
            entry, close = bars[t + 1][1], bars[-1][1]
            sign = 1 if s["arm"].startswith("buy") else -1
            raw = close / entry - 1
            reason = ""
            if inp.get("st"):
                reason = "st"
            elif sign > 0 and inp.get("up_limit") and entry >= inp["up_limit"] - 1e-6:
                reason = "limit_up_entry"
            elif sign < 0 and inp.get("down_limit") and entry <= inp["down_limit"] + 1e-6:
                reason = "limit_down_entry"
            rows.append({
                "code": code, "arm": s["arm"], "bar_time": bars[t][0],
                "signal_price": bars[t][1], "entry_price": entry, "close_price": close,
                "dev_pct": round(s["dev_pct"], 4),
                "ret_pct": sign * raw * 100,
                "base_pct": base * 100 if base is not None else None,
                "excess_pct": sign * (raw - base) * 100 if base is not None else None,
                "tradable": 0 if reason else 1,
                "in_universe": int(code in research),
                "reason": reason,
            })
    return rows, base


# ---------------- 日级输入（tushare） ----------------

_amp_cache: dict[str, tuple[float, dict]] = {}
_amp_lock = threading.Lock()
_AMP_NEG_TTL = 600.0


def _iso(compact: str) -> str:
    return f"{compact[:4]}-{compact[4:6]}-{compact[6:]}"


def amp3_map(trade_date_iso: str) -> dict[str, float]:
    """trade_date 之前 3 个交易日 (高−低)/昨收 均值；3 日不全的票不给（fail-closed）。日内缓存。"""
    with _amp_lock:
        hit = _amp_cache.get(trade_date_iso)
        if hit and (hit[1] or time.monotonic() - hit[0] < _AMP_NEG_TTL):
            return hit[1]
    out: dict[str, float] = {}
    try:
        import tushare_client as tc

        compact = trade_date_iso.replace("-", "")
        days = [d for d in tc._recent_trade_dates(compact, AMP_DAYS + 1) if d < compact][-AMP_DAYS:]
        acc: dict[str, list[float]] = {}
        for d in days:
            df = tc.pro.daily(trade_date=d)
            for r in df.itertuples(index=False):
                if r.pre_close and r.pre_close > 0:
                    acc.setdefault(str(r.ts_code).split(".")[0], []).append((r.high - r.low) / r.pre_close)
        if len(days) == AMP_DAYS:
            out = {c: sum(v) / len(v) for c, v in acc.items() if len(v) == AMP_DAYS}
    except Exception:
        logger.warning("vwap_fade_amp3_failed date=%s", trade_date_iso, exc_info=True)
    with _amp_lock:
        _amp_cache[trade_date_iso] = (time.monotonic(), out)
    return out


def daily_inputs(trade_date_iso: str) -> dict[str, dict]:
    import tushare_client as tc

    compact = trade_date_iso.replace("-", "")
    daily = tc.pro.daily(trade_date=compact)
    if daily is None or len(daily) == 0:
        raise RuntimeError(f"tushare daily missing {compact}")
    limits = tc.pro.stk_limit(trade_date=compact)
    lim = {str(r.ts_code).split(".")[0]: (r.up_limit, r.down_limit) for r in limits.itertuples(index=False)}
    amp = amp3_map(trade_date_iso)
    out = {}
    for r in daily.itertuples(index=False):
        code = str(r.ts_code).split(".")[0]
        up, down = lim.get(code, (None, None))
        pc = float(r.pre_close) if r.pre_close else None
        out[code] = {
            "prev_close": pc, "up_limit": up, "down_limit": down, "amp3": amp.get(code),
            "st": bool(up and pc and up / pc - 1 < 0.06),   # 5% 涨跌幅 = ST
        }
    return out


# ---------------- 影子账本 ----------------

def _is_research(code: str) -> bool:
    return ma.in_research_sample(code) and not code.startswith(("8", "4", "92"))


def rebuild_ledger(trade_date_iso: str, inputs_loader=daily_inputs) -> int:
    """重放某日影子账本（同日删后重写，幂等）；返回写入行数。"""
    with closing(get_conn()) as conn:
        bars = ma.load_day(conn, trade_date_iso)
    if not bars:
        return 0
    inputs = inputs_loader(trade_date_iso)
    research = {c for c in bars if _is_research(c)}
    rows, _ = evaluate_day(bars, inputs, research)
    with closing(get_conn()) as conn:
        conn.execute("DELETE FROM vwap_fade_signals WHERE trade_date=?", (trade_date_iso,))
        conn.executemany(
            """INSERT INTO vwap_fade_signals
               (trade_date, code, arm, bar_time, signal_price, entry_price, close_price, dev_pct,
                ret_pct, base_pct, excess_pct, tradable, in_universe, reason)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            [(trade_date_iso, r["code"], r["arm"], r["bar_time"], r["signal_price"], r["entry_price"],
              r["close_price"], r["dev_pct"], r["ret_pct"], r["base_pct"], r["excess_pct"],
              r["tradable"], r["in_universe"], r["reason"]) for r in rows],
        )
        conn.commit()
    return len(rows)


# ---------------- 审计 ----------------

def _edge_audit():
    scripts = Path(__file__).resolve().parent.parent / "scripts"
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    import edge_audit

    return edge_audit


def audit_summary(rows: list[dict], cost: float | None = None) -> dict[str, dict]:
    ea = _edge_audit()
    cost = ea.DEFAULT_COST if cost is None else cost
    out = {}
    for arm in ARMS:
        ok = [r for r in rows if r["arm"] == arm and r.get("tradable") and r.get("in_universe")
              and r.get("excess_pct") is not None]
        ins_rows = [r for r in ok if r["trade_date"] < FORWARD_START]
        ins = [(r["trade_date"], r["excess_pct"]) for r in ins_rows]
        fw_rows = [r for r in ok if r["trade_date"] >= FORWARD_START]
        fw = [(r["trade_date"], r["excess_pct"]) for r in fw_rows]
        st_fw = ea.stats(fw, cost, N_TESTS)
        days = len({d for d, _ in fw})
        if days < MIN_DAYS:
            verdict = f"攒样本中（{days}/{MIN_DAYS} 交易日）"
        else:
            verdict = ea.verdict(st_fw, "blo", "bhi")
        out[arm] = {
            "in_sample": ea.stats(ins, cost, N_TESTS),
            "forward": st_fw,
            # 绝对收益 = 做T真实盈亏（卖臂已取反）；超额为正而绝对为负 = 只是「比随便买少亏」
            "in_sample_abs": ea.stats([(r["trade_date"], r["ret_pct"]) for r in ins_rows], cost, N_TESTS),
            "forward_abs": ea.stats([(r["trade_date"], r["ret_pct"]) for r in fw_rows], cost, N_TESTS),
            "verdict": verdict,
            "up_days": ea.stats([(r["trade_date"], r["excess_pct"]) for r in fw_rows
                                 if (r.get("base_pct") or 0) >= 0], cost, N_TESTS),
            "down_days": ea.stats([(r["trade_date"], r["excess_pct"]) for r in fw_rows
                                   if (r.get("base_pct") or 0) < 0], cost, N_TESTS),
        }
    return out


# ---------------- 盯单实验灯 ----------------

class LiveTracker:
    """进程内按分钟缓存现价判拐点（前两分钟收盘 + 当前价，等价通达信最后一根）。"""

    def __init__(self) -> None:
        self._state: dict[str, dict] = {}
        self._lock = threading.Lock()

    def observe(self, code: str, price: float, avg_price: float, prev_close: float,
                amp3: float | None, now: datetime) -> list[dict]:
        day, minute, epoch = now.strftime("%Y-%m-%d"), now.strftime("%H:%M"), now.timestamp()
        with self._lock:
            st = self._state.get(code)
            if not st or st["date"] != day:
                st = self._state[code] = {"date": day, "minutes": {}, "fired": {}}
            st["minutes"][minute] = price
            closes = [st["minutes"][k] for k in sorted(st["minutes"])]
            if len(closes) >= 3:
                c0, c1, c2 = closes[-1], closes[-2], closes[-3]
                dev = price - avg_price
                for arm in LIVE_ARMS:
                    if arm not in st["fired"] and _arm_hit(
                        arm, dev, prev_close, amp3, c1 < c2 and c0 > c1, c1 > c2 and c0 < c1,
                    ):
                        st["fired"][arm] = (epoch, dev / prev_close * 100)
            out = []
            for arm, (fired_at, dev_pct) in st["fired"].items():
                if 0 <= epoch - fired_at <= LIVE_HOLD_SECONDS:
                    key, label, level = LIVE_ARMS[arm]
                    out.append({"key": key, "label": label, "level": level,
                                "detail": f"偏离{dev_pct:+.1f}%·实验"})
            return out


_TRACKER = LiveTracker()


def live_signals(row: dict, today_iso: str, now: datetime | None = None) -> list[dict]:
    """自选快照行 → 实验灯（异常/缺字段一律不亮）。"""
    if not LIVE_ENABLED:
        return []
    price, avg, pct = row.get("price"), row.get("avg_price"), row.get("pct_chg")
    if not price or not avg or pct is None or pct <= -100:
        return []
    prev_close = price / (1 + pct / 100)
    amp3 = amp3_map(today_iso).get(str(row.get("code")))
    return _TRACKER.observe(str(row.get("code")), price, avg, prev_close, amp3, now or datetime.now(CN_TZ))
