"""宽度开关标注·前向验证（2026-11-19 审查拍板，只标注不拦截）。

开关 = 信号日 T 及之前共 WINDOW 个交易日（含 T）上涨家数占比均值 ≥ THRESHOLD → 开，否则关。
上涨家数占比 = up/(up+flat+down)，单源 market_pulse_history（收盘后日档）。

依据（审查回测，全市场等权 2026-02~11-02）：N=10 在场 24%，回撤 -24.2%→-4.3%，
但信号循环平移安慰剂 p=0.21（滞后1日口径）未显著——价值来自少在场，尚未证明能识别
窗口，按「n<30 只标注不拦截」纪律做前向验证。参数已预注册，改参=新任务。

设计约束（同 regime_stats 先例）：
- 读取时现算、不落库、不改任何器的 note/出票/闸链。
- 只用 ≤T 的行（无未来函数）；T 当日无档/窗口不足/家数不全/跨度异常 → 未知，绝不借邻日。
- pulse 行若被事后改写，历史标注随之变化（收盘后日档，接受）。
- 预注册裁决只对前向期（≥FORWARD_START）合并总账出文案，不自动改任何闸；
  升格为全器总闸需用户拍板另立任务。
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import date

from screener_metrics import in_scope

logger = logging.getLogger(__name__)

WINDOW = 10            # 交易日窗口（含 T）
THRESHOLD = 0.50       # 均值 ≥ 50% 判开（端点含入）
MIN_TOTAL = 3000       # 单日总家数下限，低于视为半截档
MAX_SPAN_DAYS = 24     # 窗口首尾日历跨度上限：常态 ≤16 天，春节/国庆长假 ≤24，超出疑似缺档
FORWARD_START = "2026-11-20"   # 前向期起点（含）；之前为回测期·样本内，不计裁决
VERDICT_MIN_DAYS = 30          # 前向「开」交易日数门槛
VERDICT_MIN_WIN = 50.0         # 胜率 ≥ 50%
STATES = ("开", "关", "未知")

_PULSE_SQL = "SELECT trade_date, up, flat, down FROM market_pulse_history"


def _unknown(reason: str) -> dict:
    return {"state": None, "avg_ratio": None, "reason": reason}


def switch_of_rows(rows, date_iso: str) -> dict:
    """纯函数：rows=按日期降序的 (trade_date, up, flat, down)，取最近 WINDOW 行判定。"""
    window = list(rows)[:WINDOW]
    if not window or str(window[0][0]) != date_iso:
        return _unknown(f"信号日 {date_iso} 无宽度档（不借邻日）")
    if len(window) < WINDOW:
        return _unknown(f"窗口不足 {len(window)}/{WINDOW} 个交易日")
    ratios = []
    for d, up, flat, down in window:
        total = int(up or 0) + int(flat or 0) + int(down or 0)
        if total < MIN_TOTAL:
            return _unknown(f"{d} 总家数 {total}<{MIN_TOTAL}（半截档）")
        ratios.append(int(up or 0) / total)
    span = (date.fromisoformat(str(window[0][0])) - date.fromisoformat(str(window[-1][0]))).days
    if span > MAX_SPAN_DAYS:
        return _unknown(f"窗口跨度 {span} 天>{MAX_SPAN_DAYS}（疑似缺档）")
    avg = sum(ratios) / len(ratios)
    state = "开" if avg >= THRESHOLD else "关"
    return {"state": state, "avg_ratio": avg,
            "reason": f"{WINDOW}日均上涨占比 {avg * 100:.1f}%{'≥' if state == '开' else '<'}{THRESHOLD * 100:.0f}%"}


def _load_pulse_desc(conn) -> list[tuple] | None:
    try:
        return [tuple(r) for r in conn.execute(f"{_PULSE_SQL} ORDER BY trade_date DESC").fetchall()]
    except sqlite3.OperationalError:
        logger.warning("breadth_switch_pulse_table_missing")
        return None


def switch_of_date(conn, date_iso: str) -> dict:
    """信号日开关状态；表缺失 → 未知。"""
    try:
        rows = conn.execute(
            f"{_PULSE_SQL} WHERE trade_date <= ? ORDER BY trade_date DESC LIMIT ?",
            (date_iso, WINDOW),
        ).fetchall()
    except sqlite3.OperationalError:
        return _unknown("宽度表缺失")
    return switch_of_rows([tuple(r) for r in rows], date_iso)


def switch_map(conn) -> dict[str, str | None]:
    """{日期: 开/关/None}：一次读全表滑窗计算，供账本批量用。"""
    rows = _load_pulse_desc(conn)
    if not rows:
        return {}
    return {str(rows[i][0]): switch_of_rows(rows[i:i + WINDOW], str(rows[i][0]))["state"]
            for i in range(len(rows))}


def _median(xs: list[float]) -> float:
    ys = sorted(xs)
    n = len(ys)
    return ys[n // 2] if n % 2 else (ys[n // 2 - 1] + ys[n // 2]) / 2


def _stat(items: list[tuple[str, float]]) -> dict:
    xs = [x for _, x in items]
    return {
        "n": len(xs),
        "days": len({d for d, _ in items}),
        "win": round(sum(1 for x in xs if x > 0) / len(xs) * 100, 1),
        "avg": round(sum(xs) / len(xs), 2),
        "med": round(_median(xs), 2),
    }


def _book(buckets: dict) -> dict:
    return {period: {state: _stat(items) for state, items in states.items() if items}
            for period, states in buckets.items()}


def ledger(conn) -> dict:
    """现役器样本（in_scope + end_excess_pct 非空）按 开/关/未知 × 回测期/前向期 分账。"""
    smap = switch_map(conn)
    rows = conn.execute(
        """SELECT p.screener_id, s.name, s.sort_order, p.pick_date, p.end_excess_pct,
                  p.settled, p.unbuyable, p.note
           FROM screener_picks p JOIN screeners s ON s.id = p.screener_id
           WHERE s.archived = 0"""
    ).fetchall()

    def empty() -> dict:
        return {"backtest": {k: [] for k in STATES}, "forward": {k: [] for k in STATES}}

    total = empty()
    per: dict[int, dict] = {}
    for row in rows:
        if not in_scope(row) or row["end_excess_pct"] is None:
            continue
        d = str(row["pick_date"])
        state = smap.get(d) or "未知"
        period = "forward" if d >= FORWARD_START else "backtest"
        item = (d, float(row["end_excess_pct"]))
        total[period][state].append(item)
        sid = int(row["screener_id"])
        entry = per.setdefault(sid, {"screener_id": sid, "name": str(row["name"] or ""),
                                     "sort_order": int(row["sort_order"] or 0), "buckets": empty()})
        entry["buckets"][period][state].append(item)
    per_screener = [
        {"screener_id": e["screener_id"], "name": e["name"], **_book(e["buckets"])}
        for e in sorted(per.values(), key=lambda e: (e["sort_order"], e["screener_id"]))
    ]
    return {"total": _book(total), "per_screener": per_screener}


def verdict(forward_on: dict | None) -> dict:
    """纯函数：预注册裁决（前向期·合并总账·开）。只出文案，不改任何闸。"""
    days = int((forward_on or {}).get("days") or 0)
    if days < VERDICT_MIN_DAYS:
        return {"status": "collecting",
                "text": f"攒样本中：前向开日 {days}/{VERDICT_MIN_DAYS}（样本不足，不作判断）"}
    win = float(forward_on.get("win") or 0)
    med = float(forward_on.get("med") or 0)
    if win >= VERDICT_MIN_WIN and med > 0:
        return {"status": "pass",
                "text": f"达标：前向开日 {days} 天·胜率 {win:.1f}%·中位超额 {med:+.2f}%——可提请升格为全器总闸（需拍板另立任务）"}
    return {"status": "fail",
            "text": f"未达标：前向开日 {days} 天·胜率 {win:.1f}%·中位超额 {med:+.2f}%——开关无判别力，维持标注或下线"}
