# -*- coding: utf-8 -*-
"""盯单 14:30 / 14:50 主力撤退飞书提醒（2026-11-10 用户拍板，任务 11-10-watch-outflow-alert）。

持仓票尾盘前判断主力是否在撤，帮用户决定收盘前要不要卖、规避次日风险。
口径（用户原话：涨跌不能说明资金，可能在偷偷卖）：
- **资金决定要不要提醒**：由正转负 / 高位回吐 / 午后持续流出 / 尾段急撤 / 边拉边卖 /
  全天净流出（2026-11-11 加：下跌中主力净额 ≤ −10% 成交额）；
- **价格只做分型**：拉高出货 / 托价出货（最隐蔽）/ 明撤；
- 加重：散户接盘（小单镜像接走）、连续流出；降级：一笔砸（可能是单笔大单/对倒/噪声）；
- 涨停封板中资金流失真不判；数据缺失「判不了」，绝不当正常。

观察信号，不进任何买卖/纪律闸门。逐档逐票入台账（含正常票作对照臂），
T+1 开盘口径扣往返成本结算证伪。

数据零新增请求类型：分钟价/均价/额 = 东财 trends2，分钟资金（主力/小/中/大/超大单累计）
= 东财 fflow klt=1，均经 pull_trap_verdict 五域链 + 60s 缓存；行上下文复用
watchlist_monitor._assemble_rows（涨停价/封单/流通市值/近日资金/板块资金窗）。
推送复用 intraday_alerts 持久化告警（同日同档只推一次、失败重试、未配 webhook 只记日志）。
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

_CN_TZ = ZoneInfo("Asia/Shanghai")

# ---- 预注册阈值（2026-11-10 假设，待台账证伪；改动需另开任务复评）----
MIN_FLOW_POINTS = 30            # 资金点不足 → 判不了
MIN_OUT_YUAN = 1e7              # 规模门槛：≥1000 万
MIN_OUT_FLOAT_PCT = 0.05        # 且 ≥ 流通市值 0.05%（缺流通市值只看金额）
GIVEBACK_PCT = 50.0             # 高位回吐：回吐 ≥ 峰值 50%
PM_OUT_FRAC = 0.65              # 午后持续流出：流出分钟占比 ≥65%
TAIL_BARS = 30                  # 尾段窗口：最近 30 分钟
TAIL_RATIO_PCT = 8.0            # 尾段急撤：流出 ≥ 该段成交额 8%（与 pull_trap FLOW_RATIO 同口径）
DIVERGE_PCT = 2.0               # 边拉边卖：全天主力为负而涨幅 ≥2%
DAY_OUT_RATIO_PCT = 10.0        # 全天净流出（2026-11-11 用户拍板加）：主力净额 ≤ −10% 当日成交额（=东财主力
                                # 净占比口径；实盘 8% 档 7 只持仓响 4 只太吵，取 10%）
RETAIL_ABSORB = 0.5             # 散户接盘：午后小单净流入 ≥ 主力流出 50%
XLARGE_LEAD = 0.5               # 超大单领跑：午后超大单流出 ≥ 主力流出 50%
SPIKE_SHARE = 0.6               # 一笔砸：最大单分钟降幅 ≥ 流出额 60%
CONSECUTIVE_DAYS = 2            # 近 2 个完整交易日主力都为负 → 连续流出
SEAL_SHRINK_PCT = 40.0          # 封板中封单较峰值缩水 ≥40%
STEADY_DRAWDOWN_PCT = 2.0       # 托价：距日内高点回落 <2% 且不破均价
PULL_UP_PCT = 1.0               # 拉高：最近 30 分钟涨 ≥1%
ROUND_TRIP_COST_PCT = 0.3       # 佣金+印花税+滑点（与判词台账同口径）
PM_BASE_HHMM = "13:00"

# 检查档：(档名, 起始分钟, 截止分钟[不含])，北京时间
SLOTS = (("14:30", 14 * 60 + 30, 14 * 60 + 45), ("14:50", 14 * 60 + 50, 15 * 60))
_LEVEL_RANK = {"none": 0, "unknown": 0, "yellow": 1, "red": 2}
_LEVEL_ICON = {"red": "🔴", "yellow": "🟡"}
DISCLAIMER = "—— 风险提示，不是卖出指令"


# ---------------------------------------------------------------- 纯函数：判定

def _passes_gate(amount: float, float_mv: float | None) -> bool:
    if amount < MIN_OUT_YUAN:
        return False
    return not float_mv or amount >= float_mv * MIN_OUT_FLOAT_PCT / 100


def _delta(points: list[dict], key: str, base: dict) -> float | None:
    cur, ref = points[-1].get(key), base.get(key)
    if cur is None or ref is None:
        return None
    return cur - ref


def _unknown(reason: str) -> dict:
    return {"level": "unknown", "pattern": "", "flags": [], "boosts": [], "notes": [],
            "metrics": {}, "reason": reason}


def assess(bars: list[dict], flow: list[dict] | None, row: dict, *, checkpoint: str, today: str) -> dict:
    """bars=当日分时（升序），flow=分钟资金累计（升序），row=快照行。只看 ≤checkpoint 的点。"""
    bars = [b for b in bars or [] if b["t"] <= checkpoint]
    flow = [p for p in flow or [] if p["t"] <= checkpoint]
    if not bars:
        return _unknown("分时缺")
    if len(flow) < MIN_FLOW_POINTS:
        return _unknown("分钟资金缺")
    limit_up = row.get("limit_up")
    if limit_up is None:
        return _unknown("涨停价缺，分不清封板")

    price = bars[-1]["close"]
    high = max([b["high"] for b in bars] + ([row["high"]] if row.get("high") else []))
    pct_chg = row.get("pct_chg")
    prev_close = price / (1 + pct_chg / 100) if pct_chg is not None else None
    metrics: dict = {
        "pct_chg": pct_chg,
        "high_pct": round((high / prev_close - 1) * 100, 2) if prev_close else None,
    }
    result = {"level": "none", "pattern": "", "flags": [], "boosts": [], "notes": [], "metrics": metrics}

    if price >= limit_up - 0.005:      # 封板中：买单排队不成交，主力净额失真
        shrink = row.get("seal_shrink_pct")
        metrics["seal_shrink_pct"] = shrink
        result["notes"].append("封板中")
        if shrink is not None and shrink >= SEAL_SHRINK_PCT:
            result.update(level="yellow", pattern="封单缩水")
        return result

    float_mv = row.get("float_mv")
    mains = [p["main"] for p in flow]
    peak_i = max(range(len(mains)), key=lambda i: mains[i])
    peak, cur = mains[peak_i], mains[-1]
    # 峰值本身过规模门槛才算「流入过」（实盘：开盘 +92 万小尖曾被算成回吐 34373%）
    real_peak = peak > 0 and _passes_gate(peak, float_mv)
    giveback = peak - cur if real_peak else 0.0
    metrics.update(peak_main=peak, peak_t=flow[peak_i]["t"], cur_main=cur, giveback=giveback,
                   giveback_pct=round(giveback / peak * 100, 1) if real_peak else None)

    flags = result["flags"]
    if real_peak and cur < 0 and _passes_gate(giveback, float_mv):
        flags.append("由正转负")
    elif real_peak and giveback / peak * 100 >= GIVEBACK_PCT and _passes_gate(giveback, float_mv):
        flags.append("高位回吐")

    base = next((p for p in reversed(flow) if p["t"] <= PM_BASE_HHMM), None)
    pm_main = None
    if base is not None and flow[-1]["t"] > PM_BASE_HHMM:
        pm_points = [p for p in flow if p["t"] >= base["t"]]
        diffs = [b["main"] - a["main"] for a, b in zip(pm_points, pm_points[1:])]
        pm_main = cur - base["main"]
        out_frac = sum(1 for d in diffs if d < 0) / len(diffs) if diffs else 0.0
        metrics.update(pm_main=pm_main, pm_out_frac=round(out_frac, 2),
                       pm_small=_delta(flow, "small", base), pm_xlarge=_delta(flow, "xlarge", base))
        if pm_main < 0 and _passes_gate(-pm_main, float_mv) and out_frac >= PM_OUT_FRAC:
            flags.append("午后持续流出")

    d30 = None
    if len(flow) > TAIL_BARS:
        d30 = cur - mains[-1 - TAIL_BARS]
        amount_30 = sum(b.get("amount") or 0 for b in bars[-TAIL_BARS:])
        metrics["d30"] = d30
        if d30 < 0 and -d30 >= MIN_OUT_YUAN and amount_30 > 0 and -d30 / amount_30 * 100 >= TAIL_RATIO_PCT:
            flags.append("尾段急撤")

    day_amount = sum(b.get("amount") or 0 for b in bars)
    metrics["day_ratio_pct"] = round(cur / day_amount * 100, 1) if day_amount > 0 else None
    if cur < 0 and _passes_gate(-cur, float_mv):
        if pct_chg is not None and pct_chg >= DIVERGE_PCT:
            flags.append("边拉边卖")
        elif metrics["day_ratio_pct"] is not None and -metrics["day_ratio_pct"] >= DAY_OUT_RATIO_PCT:
            flags.append("全天净流出")

    if not flags:
        return result

    # 加重 / 标注
    if pm_main is not None and pm_main < 0:
        small, xlarge = metrics.get("pm_small"), metrics.get("pm_xlarge")
        if small is not None and small >= RETAIL_ABSORB * -pm_main:
            result["boosts"].append("散户接盘")
        if xlarge is not None and -xlarge >= XLARGE_LEAD * -pm_main:
            result["notes"].append("超大单领跑")
    prev_days = [d for d in row.get("flow_days") or [] if d.get("date") != today][-CONSECUTIVE_DAYS:]
    if len(prev_days) == CONSECUTIVE_DAYS and all((d.get("main_net") or 0) < 0 for d in prev_days):
        result["boosts"].append("连续流出")
    board = row.get("board_flow_window_yi")
    if board is not None and board > 0:
        result["notes"].append("个股独撤")
    elif board is not None and board < 0:
        result["notes"].append("板块同撤")

    out_ref = max([giveback] + [-x for x in (pm_main, d30, cur) if x is not None and x < 0])
    max_drop = max((a - b for a, b in zip(mains, mains[1:])), default=0.0)
    spike = out_ref > 0 and max_drop >= SPIKE_SHARE * out_ref
    if spike:
        result["notes"].append("一笔砸")

    red = "由正转负" in flags or len(flags) >= 2 or bool(result["boosts"])
    result["level"] = "yellow" if spike or not red else "red"

    # 价格分型（只做标签）
    avg = bars[-1].get("avg")
    rise30 = ((price / bars[-1 - TAIL_BARS]["close"] - 1) * 100
              if len(bars) > TAIL_BARS and bars[-1 - TAIL_BARS]["close"] else 0.0)
    drawdown = (high - price) / high * 100 if high else 0.0
    if rise30 >= PULL_UP_PCT:
        result["pattern"] = "拉高出货"
    elif avg is not None and price >= avg and drawdown < STEADY_DRAWDOWN_PCT:
        result["pattern"] = "托价出货"
    else:
        result["pattern"] = "明撤"
    return result


# ---------------------------------------------------------------- 纯函数：消息

def _fmt_amt(x: float | None) -> str:
    if x is None:
        return "--"
    if abs(x) >= 1e8:
        return f"{x / 1e8:+.2f}亿"
    return f"{x / 1e4:+.0f}万"


def _fmt_pct(x: float | None) -> str:
    return "--" if x is None else f"{x:+.1f}%"


def compare_to_prev(cur: str, prev: str | None) -> str:
    c, p = _LEVEL_RANK.get(cur, 0), _LEVEL_RANK.get(prev or "", 0)
    if c == 0:
        return "已缓和" if p > 0 else ""
    if p == 0:
        return "新增"
    return "升级" if c > p else "持续"


def _stock_lines(r: dict, tag: str) -> list[str]:
    m = r.get("metrics") or {}
    head = (f"{_LEVEL_ICON[r['level']]} {r.get('pattern') or ''}｜{r['name']} {r['code']} "
            f"现 {_fmt_pct(m.get('pct_chg'))}（最高 {_fmt_pct(m.get('high_pct'))}）")
    lines = [head + (f" [{tag}]" if tag else "")]
    if m.get("giveback_pct") is not None:
        gb = (f"，回吐 {_fmt_amt(m['giveback']).lstrip('+')}（{m['giveback_pct']:.0f}%）"
              if m.get("giveback") else "")
        lines.append(f"  主力峰值 {_fmt_amt(m['peak_main'])}（{m.get('peak_t')}）→ 现 "
                     f"{_fmt_amt(m.get('cur_main'))}{gb}")
    elif m.get("cur_main") is not None:
        ratio = f"（占成交 {m['day_ratio_pct']:.0f}%）" if m.get("day_ratio_pct") is not None else ""
        lines.append(f"  今日主力 {_fmt_amt(m['cur_main'])}{ratio}")
    elif m.get("seal_shrink_pct") is not None:
        lines.append(f"  封单较峰值缩水 {m['seal_shrink_pct']:.0f}%")
    if r.get("flags"):
        boosts = f"｜加重：{'、'.join(r['boosts'])}" if r.get("boosts") else ""
        lines.append(f"  判据：{'、'.join(r['flags'])}{boosts}")
    detail = []
    if m.get("pm_out_frac") is not None:
        detail.append(f"午后流出分钟 {m['pm_out_frac'] * 100:.0f}%")
    if m.get("pm_small") is not None:
        detail.append(f"小单 {_fmt_amt(m['pm_small'])}")
    if m.get("pm_xlarge") is not None:
        detail.append(f"超大单 {_fmt_amt(m['pm_xlarge'])}")
    if detail:
        lines.append("  " + "｜".join(detail))
    tail = [n for n in r.get("notes") or [] if n != "封板中"]
    if r.get("flow_dirs"):
        tail.append(f"近3日主力 {' '.join(r['flow_dirs'])}")
    if tail:
        lines.append("  " + "｜".join(tail))
    holding = r.get("holding") or {}
    if holding.get("cost") is not None or holding.get("stop") is not None:
        cost = f"{holding['cost']:.2f}" if holding.get("cost") is not None else "--"
        stop = f"{holding['stop']:.2f}" if holding.get("stop") is not None else "--"
        lines.append(f"  持仓成本 {cost} / 止损 {stop}")
    return lines


def format_message(slot: str, trade_date: str, results: list[dict], prev: dict[str, str] | None) -> str:
    """汇总飞书文本。prev=14:30 档 {code: level}（14:50 复查对照用）。"""
    title = f"【盯单 {slot} 主力撤退{'复查' if prev is not None else '体检'}】{trade_date}"
    alerts = [r for r in results if r["level"] in ("red", "yellow")]
    alerts.sort(key=lambda r: (-_LEVEL_RANK[r["level"]], r.get("pattern") != "托价出货", r["code"]))
    unknown = [r for r in results if r["level"] == "unknown"]
    normal = [r for r in results if r["level"] == "none"]
    lines = []
    if not alerts and not unknown:
        lines.append(f"{title} 监控 {len(results)} 只均无撤退迹象")
    else:
        lines.append(f"{title} 监控 {len(results)} 只")
        for r in alerts:
            lines.extend(_stock_lines(r, compare_to_prev(r["level"], (prev or {}).get(r["code"]))
                                      if prev is not None else ""))
        if unknown:
            lines.append("判不了：" + "、".join(
                f"{r['name']} {r['code']}（{r.get('reason') or '数据缺'}）" for r in unknown))
        if normal:
            lines.append(f"其余 {len(normal)} 只正常")
    if prev is not None:
        eased = [r for r in normal if compare_to_prev("none", prev.get(r["code"])) == "已缓和"]
        if eased:
            lines.append("已缓和（14:30 有提醒）：" + "、".join(f"{r['name']} {r['code']}" for r in eased))
    lines.append(DISCLAIMER)
    return "\n".join(lines)


# ---------------------------------------------------------------- 调度窗口

def due_slot(now: datetime) -> str | None:
    cn = now.astimezone(_CN_TZ)
    minute = cn.hour * 60 + cn.minute
    for slot, start, end in SLOTS:
        if start <= minute < end:
            return slot
    return None


def pending_slot(now: datetime, done: set, *, is_trading_day, recorded) -> str | None:
    """当前应跑的档；已跑（内存/台账）、非交易日返回 None。"""
    slot = due_slot(now)
    if slot is None:
        return None
    today = now.astimezone(_CN_TZ).date().isoformat()
    if (today, slot) in done or not is_trading_day(now) or recorded(today, slot):
        return None
    return slot


# ---------------------------------------------------------------- 台账

_LEDGER_SQL = """
CREATE TABLE IF NOT EXISTS watch_outflow_ledger (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    date          TEXT NOT NULL,
    slot          TEXT NOT NULL,
    code          TEXT NOT NULL,
    name          TEXT DEFAULT '',
    level         TEXT NOT NULL,
    pattern       TEXT DEFAULT '',
    detail_json   TEXT DEFAULT '{}',
    price         REAL,
    obs_ret_close REAL,
    t1_ret_net    REAL,
    settled       INTEGER DEFAULT 0,
    UNIQUE(date, slot, code)
)
"""


def slot_recorded(conn_factory, date_iso: str, slot: str) -> bool:
    conn = conn_factory()
    try:
        conn.execute(_LEDGER_SQL)
        return conn.execute("SELECT 1 FROM watch_outflow_ledger WHERE date=? AND slot=? LIMIT 1",
                            (date_iso, slot)).fetchone() is not None
    finally:
        conn.close()


def _record(conn_factory, date_iso: str, slot: str, results: list[dict]) -> None:
    conn = conn_factory()
    try:
        conn.execute(_LEDGER_SQL)
        conn.executemany(
            "INSERT OR IGNORE INTO watch_outflow_ledger (date, slot, code, name, level, pattern, detail_json, price)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(date_iso, slot, r["code"], r["name"], r["level"], r.get("pattern") or "",
              json.dumps({k: r.get(k) for k in ("flags", "boosts", "notes", "metrics", "reason")},
                         ensure_ascii=False), r.get("price")) for r in results],
        )
        conn.commit()
    finally:
        conn.close()


def _slot_levels(conn_factory, date_iso: str, slot: str) -> dict[str, str]:
    conn = conn_factory()
    try:
        conn.execute(_LEDGER_SQL)
        return {str(r[0]): str(r[1]) for r in conn.execute(
            "SELECT code, level FROM watch_outflow_ledger WHERE date=? AND slot=?", (date_iso, slot))}
    finally:
        conn.close()


def settle_ledger(conn_factory, bars_fetcher=None, *, trade_dates_after=None, elapsed_through=None) -> dict:
    """T+1 开盘口径结算（与判词台账同口径）：T+1 开→T+1 收扣往返成本；停牌/缺价/未到期
    不结算不顺延；判不了不结算；正常票作对照臂同口径结算。已结算行不再更新。"""
    import eval_engine
    import pull_trap_verdict

    bars_fetcher = bars_fetcher or pull_trap_verdict._default_bars
    conn = conn_factory()
    try:
        conn.execute(_LEDGER_SQL)
        pending = [dict(r) for r in conn.execute(
            "SELECT id, date, code, price FROM watch_outflow_ledger WHERE settled=0 AND level != 'unknown'")]
        settled = 0
        cache: dict[tuple[str, str], list] = {}
        for row in pending:
            key = (row["code"], row["date"])
            if key not in cache:
                try:
                    cache[key] = bars_fetcher(row["code"], row["date"])
                except Exception:
                    logger.warning("outflow_settle_bars_failed code=%s", row["code"], exc_info=True)
                    cache[key] = []
            bars = cache[key]
            kwargs = {}
            if trade_dates_after is not None:
                kwargs["trade_dates_after"] = trade_dates_after(row["date"], 1)
            if elapsed_through is not None:
                kwargs["elapsed_through"] = elapsed_through()
            result = eval_engine.evaluate_forward(bars, row["date"], 1, baseline="t1_open", **kwargs)
            if result is None or not result.day_returns or result.day_returns[0] is None:
                continue
            day_close = next((b.get("close") for b in bars if b.get("date") == row["date"]), None)
            obs = round((day_close / row["price"] - 1) * 100, 2) if day_close and row["price"] else None
            conn.execute(
                "UPDATE watch_outflow_ledger SET t1_ret_net=?, obs_ret_close=?, settled=1 WHERE id=? AND settled=0",
                (round(result.day_returns[0] - ROUND_TRIP_COST_PCT, 2), obs, row["id"]),
            )
            settled += 1
        conn.commit()
        return {"pending": len(pending), "settled": settled}
    finally:
        conn.close()


# ---------------------------------------------------------------- 编排

def _targets(conn_factory) -> list[dict]:
    """当前监控宇宙；最新持仓复盘只用于补成本/止损元数据。"""
    conn = conn_factory()
    try:
        rows = conn.execute(
            "SELECT w.code, w.name AS name, "
            "CASE WHEN r.position_status='holding' THEN r.holding_cost END AS holding_cost, "
            "CASE WHEN r.position_status='holding' THEN r.stop_price END AS stop_price "
            "FROM watchlist_stocks w "
            "LEFT JOIN reviews r ON r.id = (SELECT r2.id FROM reviews r2 "
            "WHERE r2.symbol=w.code ORDER BY r2.review_date DESC, r2.id DESC LIMIT 1) "
            "ORDER BY w.added_at, w.code"
        ).fetchall()
    finally:
        conn.close()
    return [{"code": str(r[0]), "name": r[1] or "", "cost": r[2], "stop": r[3]} for r in rows]


def _default_rows(holdings: list[dict], today: str) -> dict[str, dict]:
    import watchlist_monitor as wm

    payload: dict = {"source_gaps": [], "is_trading_day": True}
    watch = [{"code": h["code"], "name": h["name"], "industry": ""} for h in holdings]
    _, stocks = wm._assemble_rows(watch, payload, today, today.replace("-", ""))
    return {str(r["code"]): r for r in stocks}


def _default_minute(code: str) -> tuple[list[dict], list[dict]]:
    import pull_trap_verdict as pv

    return pv.fetch_trends(code), pv.fetch_minute_flow(code)


def _flow_dirs(row: dict, today: str) -> str:
    days = [d for d in row.get("flow_days") or [] if d.get("main_net") is not None][-3:]
    return "".join("+" if d["main_net"] >= 0 else "-" for d in days)


def _assess_one(h: dict, row: dict | None, minute_fetcher, checkpoint: str, today: str) -> dict:
    if row is None or row.get("suspended") or row.get("price") is None:
        result = _unknown("行情缺/停牌")
    else:
        try:
            bars, flow = minute_fetcher(h["code"])
        except Exception:
            logger.warning("watch_outflow_minute_failed code=%s", h["code"], exc_info=True)
            bars, flow = [], None
        result = assess(bars, flow, row, checkpoint=checkpoint, today=today)
    return {**result, "code": h["code"], "name": h["name"] or (row or {}).get("name") or "",
            "price": (row or {}).get("price"), "holding": {"cost": h["cost"], "stop": h["stop"]},
            "flow_dirs": _flow_dirs(row or {}, today)}


def run_check(slot: str, now: datetime, *, conn_factory=None, rows_builder=None, minute_fetcher=None) -> dict:
    """跑一档：持仓 → 判定 → 台账 → 飞书汇总（同日同档只推一次）。"""
    from concurrent.futures import ThreadPoolExecutor

    import intraday_alerts

    if conn_factory is None:
        from db import get_conn as conn_factory
    rows_builder = rows_builder or _default_rows
    minute_fetcher = minute_fetcher or _default_minute
    cn = now.astimezone(_CN_TZ)
    today, checkpoint = cn.date().isoformat(), cn.strftime("%H:%M")

    holdings = _targets(conn_factory)
    if not holdings:
        logger.info("watch_outflow_no_holdings slot=%s", slot)
        return {"slot": slot, "holdings": 0, "alerts": 0}
    try:
        rows = rows_builder(holdings, today)
    except Exception:
        logger.warning("watch_outflow_rows_failed", exc_info=True)
        rows = {}
    with ThreadPoolExecutor(max_workers=6, thread_name_prefix="outflow") as pool:
        results = list(pool.map(
            lambda h: _assess_one(h, rows.get(h["code"]), minute_fetcher, checkpoint, today), holdings))

    prev = _slot_levels(conn_factory, today, SLOTS[0][0]) if slot != SLOTS[0][0] else None
    _record(conn_factory, today, slot, results)
    message = format_message(slot, today, results, prev)
    alerts = sum(1 for r in results if r["level"] in ("red", "yellow"))
    level = "severe" if any(r["level"] == "red" for r in results) else "hit"
    alert_key = f"watch_outflow:{slot}"
    claim = intraday_alerts._claim_alert(today, alert_key, level=level, event_key=alert_key, message=message)
    intraday_alerts._handle_claim(today, alert_key, claim)
    logger.info("watch_outflow_checked slot=%s holdings=%s alerts=%s", slot, len(results), alerts)
    return {"slot": slot, "holdings": len(results), "alerts": alerts}


# ---------------------------------------------------------------- 调度

_TICK_SECONDS = 30
_RUN_TIMEOUT_SECONDS = 120
_done: set[tuple[str, str]] = set()


async def run_watch_outflow_scheduler(stop_event) -> None:
    """交易日北京时间 14:30–14:45 / 14:50–15:00 各跑一档；当日该档台账已有行即跳过（重启幂等）。"""
    import asyncio

    import market_sources
    import scheduler_health
    from db import get_conn

    while not stop_event.is_set():
        try:
            now = datetime.now(_CN_TZ)
            slot = pending_slot(
                now, _done,
                is_trading_day=market_sources._is_calendar_trading_day,
                recorded=lambda d, s: slot_recorded(get_conn, d, s),
            )
            if slot:
                await asyncio.wait_for(asyncio.to_thread(run_check, slot, now), timeout=_RUN_TIMEOUT_SECONDS)
                _done.add((now.date().isoformat(), slot))
                await asyncio.to_thread(scheduler_health.record_success, "watch_outflow_alert")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("watch_outflow_failed")
            await asyncio.to_thread(scheduler_health.record_failure, "watch_outflow_alert", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=_TICK_SECONDS)
        except asyncio.TimeoutError:
            continue
