# -*- coding: utf-8 -*-
"""板块资金生命周期盘中提醒（2026-11-22，任务 11-22-sector-fund-lifecycle-alert）。

跨日追踪板块：D0 资金潜伏（可选标签）→ D1 发动（涨停数按 D1 情绪相位分档）→
D2 盘中延续检验；D2 冲高回落时按「龙头资金 × 跟风资金」四象限诊断。

- 观察信号：不推飞书、不接任何交易/纪律/情绪闸门；
- 跟风腿 = 盘中整板主力净额 − 龙头主力净额（东财同口径；不依赖成分股接口），
  D1 同板其他涨停股逐股主力只作辅证标签；
- 任一腿缺档、快照滞后、相位缺失 → 「判不了」，绝不默认正常（fail-closed）；
- 每次诊断入台账，T+1 开→T+1 收扣往返成本结算，14:50 对照臂同口径。

阈值全部为 2026-11-22 预注册的待回测假设，改动需同步测试与 design.md。
"""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from contextlib import closing
from datetime import datetime
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

CN_TZ = ZoneInfo("Asia/Shanghai")
RULE_VERSION = 1
SNAPSHOT_SOURCE = "eastmoney_sector_fund_flow"

# 预注册阈值（2026-11-22）
HOT_PHASES = frozenset({"ferment", "climax"})
COLD_PHASES = frozenset({"ice", "repair", "divergence", "retreat"})
LAUNCH_MIN_LIMIT_HOT = 5
LAUNCH_MIN_LIMIT_COLD = 2
D0_MIN_PCT = 0.0
D0_MAX_PCT = 2.0
D0_MAX_LIMIT = 1
# D0 收盘档该板缺涨幅/净额时回退到当天最后一个有效档；早于 13:00 的点代表不了收盘资金留存
D0_FALLBACK_MIN_MINUTE = 13 * 60
PULLBACK_MIN_HIGH_PCT = 1.0
PULLBACK_GIVEBACK = 0.5
CONTINUE_MIN_PCT = 1.0
LEADER_OUT_MIN_YUAN = 1e7
LEADER_OUT_FLOAT_PCT = 0.05
FOLLOW_OUT_MIN_YI = 0.5
SECTOR_MAX_LAG_MINUTES = 20
# 开盘段覆盖闸（2026-11-23 实况）：首个有效涨幅点晚于 10:00 = 开盘冲高没采到，
# 最高点不可信，冲高回落与低走分不开 → 判不了
OPEN_HIGH_MAX_MINUTE = 10 * 60
ROUND_TRIP_COST_PCT = 0.3
WATCH_START_MINUTE = 9 * 60 + 40
WATCH_END_MINUTE = 14 * 60 + 57
CONTROL_MINUTE = 14 * 60 + 50
TICK_SECONDS = 60
RUN_TIMEOUT_SECONDS = 120
DISCLAIMER = "观察提醒，不是交易指令"

QUADRANT_CODES = ("retreat", "diverge", "rotate", "washout")
DIAGNOSES = {
    "retreat": {
        "label": "退潮 / 一日游",
        "action": "冲高减或清，不抄回落，板块冷却 3–5 天",
        "invalidation": "龙头回封或整板资金转正",
    },
    "diverge": {
        "label": "分化：板块 β 结束，龙头独撑",
        "action": "先卖跟风；龙头看次日能否弱转强，不加仓",
        "invalidation": "跟风资金回流、整板净额转正",
    },
    "rotate": {
        "label": "高低切",
        "action": "龙头减；补涨只做有承接的，轻仓",
        "invalidation": "龙头资金回流或跟风同步转流出",
    },
    "washout": {
        "label": "分歧换手 / 洗盘",
        "action": "持有观察，不追；回踩不破均价线再看",
        "invalidation": "龙头或整板转为净流出",
    },
}
STATE_LABELS = {
    "unknown": "判不了", "pullback": "冲高回落", "continue": "延续", "weak": "低走",
}
TIER_LABELS = {"hot": "情绪大好", "cold": "情绪不高"}

_LEDGER_SQL = """
CREATE TABLE IF NOT EXISTS sector_lifecycle_ledger (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_date    TEXT NOT NULL,
    board_code    TEXT NOT NULL,
    board_name    TEXT DEFAULT '',
    bucket        TEXT DEFAULT '',
    d2_state      TEXT DEFAULT '',
    diagnosis     TEXT NOT NULL,
    phase_d1      TEXT DEFAULT '',
    d0_tag        TEXT DEFAULT '',
    role          TEXT NOT NULL,
    ts_code       TEXT NOT NULL,
    price         REAL,
    detail_json   TEXT DEFAULT '{}',
    t1_ret_net    REAL,
    settled       INTEGER DEFAULT 0,
    created_at    TEXT DEFAULT '',
    UNIQUE(trade_date, board_code, diagnosis, ts_code)
)
"""


# ---------------------------------------------------------------- 纯函数

def _num(value) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _minutes(value: str | None) -> int | None:
    text = str(value or "").strip().split(" ")[-1]
    try:
        hour, minute = (int(part) for part in text[-5:].split(":"))
    except (TypeError, ValueError):
        return None
    return hour * 60 + minute if 0 <= hour <= 23 and 0 <= minute <= 59 else None


def sentiment_tier(phase: str | None) -> str | None:
    if phase in HOT_PHASES:
        return "hot"
    if phase in COLD_PHASES:
        return "cold"
    return None


def launch_threshold(tier: str) -> int:
    return LAUNCH_MIN_LIMIT_HOT if tier == "hot" else LAUNCH_MIN_LIMIT_COLD


def sentiment_tags(tier: str | None) -> list[str]:
    if tier == "hot":
        return ["高潮次日"]
    if tier == "cold":
        return ["低情绪·看资金留存"]
    return []


def _board_key(item: dict) -> str:
    return str(item.get("board_code") or item.get("sector") or item.get("board_name") or "")


def map_limit_ups(limit_rows: list[dict], items: list[dict]) -> dict[str, dict]:
    """涨停股按 digest_fund_boards 归到资金快照板块（sector / board_name 同名即命中）。"""
    by_name: dict[str, dict] = {}
    for it in items or []:
        key = _board_key(it)
        if not key:
            continue
        for name in (it.get("sector"), it.get("board_name")):
            if name:
                by_name.setdefault(str(name), it)
    boards: dict[str, dict] = {}
    for row in limit_rows or []:
        hit_keys: set[str] = set()
        for name in row.get("digest_fund_boards") or []:
            it = by_name.get(str(name))
            if it is None:
                continue
            key = _board_key(it)
            if key in hit_keys:
                continue
            hit_keys.add(key)
            board = boards.setdefault(key, {
                "board_code": key,
                "board_name": str(it.get("board_name") or it.get("sector") or key),
                "amount_yi": _num(it.get("amount_yi")),
                "limit_ups": [],
            })
            board["limit_ups"].append(row)
    return boards


def pick_leader(rows: list[dict]) -> dict:
    def key(row: dict):
        streak = _num(row.get("streak")) or 1
        first = str(row.get("first_limit_time") or "") or "99:99"
        return (-streak, first, str(row.get("ts_code") or row.get("symbol") or ""))
    return sorted(rows, key=key)[0]


def launched_boards(boards: dict[str, dict], tier: str) -> list[dict]:
    """过发动门槛的板块；同龙头同涨停集合的别名板块合并（涨停数→成交额优先）。"""
    need = launch_threshold(tier)
    groups: dict[tuple, list[dict]] = {}
    for board in boards.values():
        rows = board["limit_ups"]
        if len(rows) < need:
            continue
        leader = pick_leader(rows)
        ident = (str(leader.get("ts_code")), frozenset(str(r.get("ts_code")) for r in rows))
        groups.setdefault(ident, []).append({**board, "leader": leader})
    out = []
    for members in groups.values():
        members.sort(key=lambda b: (-len(b["limit_ups"]), -(b["amount_yi"] or 0.0), b["board_code"]))
        keep = dict(members[0])
        keep["aliases"] = [m["board_name"] for m in members[1:]]
        out.append(keep)
    out.sort(key=lambda b: (-len(b["limit_ups"]), -(b["amount_yi"] or 0.0), b["board_code"]))
    return out


def d0_tag(item: dict | None, limit_count: int | None) -> str:
    if item is None or limit_count is None:
        return "未知"
    net, pct = _num(item.get("today_net_yi")), _num(item.get("pct_chg"))
    if net is None or pct is None:
        return "未知"
    if net > 0 and D0_MIN_PCT <= pct <= D0_MAX_PCT and limit_count <= D0_MAX_LIMIT:
        return "有潜伏"
    return "无潜伏"


def d0_point(series: list[tuple[str, list[dict]]], key: str) -> tuple[dict | None, str | None]:
    """D0 该板最后一个涨幅+净额齐全的档（收盘档优先，降级时往前回退，最早 13:00）。"""
    for snap_key, items in reversed(series):
        bucket = snap_key.split(" ")[-1]
        minute = _minutes(bucket)
        if minute is None or minute < D0_FALLBACK_MIN_MINUTE:
            break
        it = next((x for x in items if _board_key(x) == key), None)
        if it is not None and _num(it.get("pct_chg")) is not None \
                and _num(it.get("today_net_yi")) is not None:
            return it, bucket
    return None, None


def d2_state(points: list[dict], now_minute: int) -> dict:
    """points=D2 当日该板快照序列（升序，≤now）。优先级：判不了>冲高回落>延续>低走。"""
    out = {"state": "unknown", "high_pct": None, "cur_pct": None, "net_yi": None,
           "bucket": None, "reason": ""}
    if not points:
        out["reason"] = "D2 无该板快照"
        return out
    last = points[-1]
    out["bucket"] = last.get("bucket")
    last_minute = _minutes(last.get("bucket"))
    if last_minute is None or now_minute - last_minute > SECTOR_MAX_LAG_MINUTES:
        out["reason"] = f"板块快照滞后超过 {SECTOR_MAX_LAG_MINUTES} 分钟"
        return out
    cur, net = _num(last.get("pct_chg")), _num(last.get("today_net_yi"))
    if cur is None or net is None:
        out["reason"] = "最新快照缺涨幅或主力净额"
        return out
    valid = [x for x in points if _num(x.get("pct_chg")) is not None]
    first_minute = _minutes(valid[0].get("bucket"))
    if first_minute is None or first_minute > OPEN_HIGH_MAX_MINUTE:
        out["reason"] = f"开盘段缺板块涨幅（首个有效档 {valid[0].get('bucket')}），冲高与否无法判断"
        return out
    high = max(_num(x.get("pct_chg")) for x in valid)
    out.update(high_pct=high, cur_pct=cur, net_yi=net)
    if high >= PULLBACK_MIN_HIGH_PCT and cur <= high * PULLBACK_GIVEBACK:
        out["state"] = "pullback"
    elif cur >= CONTINUE_MIN_PCT:
        out["state"] = "continue"
    else:
        out["state"] = "weak"
    return out


def leader_outflow(main_yuan: float, float_mv_yi: float | None) -> bool:
    if main_yuan >= 0:
        return False
    amount = -main_yuan
    if amount < LEADER_OUT_MIN_YUAN:
        return False
    float_mv = (float_mv_yi or 0) * 1e8
    return not float_mv or amount >= float_mv * LEADER_OUT_FLOAT_PCT / 100


def follower_outflow(board_net_yi: float, leader_main_yuan: float) -> tuple[float, bool]:
    residual = round(board_net_yi - leader_main_yuan / 1e8, 4)
    return residual, residual <= -FOLLOW_OUT_MIN_YI


def quadrant(leader_out: bool, follow_out: bool) -> str:
    if leader_out:
        return "retreat" if follow_out else "rotate"
    return "diverge" if follow_out else "washout"


def in_watch_window(now: datetime) -> bool:
    minute = now.hour * 60 + now.minute
    return WATCH_START_MINUTE <= minute <= WATCH_END_MINUTE


# ---------------------------------------------------------------- 读库

def _close_dates_before(conn, trade_date: str, n: int = 2) -> list[str]:
    rows = conn.execute(
        "SELECT DISTINCT trade_date FROM market_sector_snapshots "
        "WHERE source=? AND trade_date<? AND snapshot_key=trade_date || ' 15:00' "
        "ORDER BY trade_date DESC LIMIT ?",
        (SNAPSHOT_SOURCE, trade_date, n),
    ).fetchall()
    return [str(r[0]) for r in rows]


def _payload_items(text: str | None) -> list[dict] | None:
    try:
        payload = json.loads(text or "")
    except (TypeError, ValueError):
        return None
    # degraded = 东财板块报价失败、同花顺兜底：档可用，但多数板块涨幅/净额为空，
    # 逐板在取点时按字段过滤（与 market_sources 收档口径一致）
    status = str(payload.get("status") or "")
    if status and status not in ("ready", "partial", "degraded"):
        return None
    return [it for it in payload.get("items") or [] if isinstance(it, dict)]


def _close_items(conn, trade_date: str) -> list[dict] | None:
    row = conn.execute(
        "SELECT payload FROM market_sector_snapshots WHERE source=? AND snapshot_key=?",
        (SNAPSHOT_SOURCE, f"{trade_date} 15:00"),
    ).fetchone()
    return _payload_items(row[0]) if row else None


def _day_series(conn, trade_date: str, upto_key: str) -> list[tuple[str, list[dict]]]:
    rows = conn.execute(
        "SELECT snapshot_key, payload FROM market_sector_snapshots "
        "WHERE source=? AND trade_date=? AND snapshot_key<=? ORDER BY snapshot_key",
        (SNAPSHOT_SOURCE, trade_date, upto_key),
    ).fetchall()
    out = []
    for key, text in rows:
        items = _payload_items(text)
        if items is not None:
            out.append((str(key), items))
    return out


def _limit_rows(conn, trade_date: str) -> list[dict] | None:
    rows = conn.execute(
        "SELECT payload FROM market_limit_pool_details WHERE trade_date=? AND direction='up'",
        (trade_date,),
    ).fetchall()
    out = []
    for (text,) in rows:
        try:
            out.append(json.loads(text))
        except (TypeError, ValueError):
            continue
    return out or None


def _phase(conn, trade_date: str) -> str | None:
    row = conn.execute(
        "SELECT emotion_phase FROM market_pulse_history WHERE trade_date=?", (trade_date,),
    ).fetchone()
    return str(row[0]) if row and row[0] else None


# ---------------------------------------------------------------- 编排

def _stock_brief(row: dict) -> dict:
    return {
        "symbol": str(row.get("symbol") or str(row.get("ts_code") or "")[:6]),
        "ts_code": str(row.get("ts_code") or ""),
        "name": str(row.get("name") or ""),
        "streak": row.get("streak"),
        "first_limit_time": row.get("first_limit_time"),
        "float_mv_yi": _num(row.get("float_mv_yi")),
    }


def _latest_main(flow_fetcher, symbol: str) -> float | None:
    try:
        points = flow_fetcher(symbol) or []
    except Exception:
        logger.warning("sector_lifecycle_flow_failed code=%s", symbol, exc_info=True)
        return None
    for point in reversed(points):
        value = _num(point.get("main"))
        if value is not None:
            return value
    return None


def _diagnose(board: dict, tier: str, live: bool, flow_fetcher) -> dict:
    d2 = board["d2"]
    base = {"diagnosis": None, "diagnosis_label": "", "action": "", "invalidation": "",
            "leader_net_yi": None, "follower_residual_yi": None, "reason": d2.get("reason", "")}
    if d2["state"] != "pullback":
        return base
    if not live:
        return {**base, "diagnosis": "unknown", "diagnosis_label": "判不了",
                "reason": "仅当日盘中有分钟资金"}
    leader = board["leader"]
    leader_main = _latest_main(flow_fetcher, leader["symbol"])
    if leader_main is None:
        return {**base, "diagnosis": "unknown", "diagnosis_label": "判不了",
                "reason": "龙头分钟资金缺失"}
    residual, follow_out = follower_outflow(d2["net_yi"], leader_main)
    code = quadrant(leader_outflow(leader_main, leader.get("float_mv_yi")), follow_out)
    tags = list(sentiment_tags(tier))
    follower_nets = [_latest_main(flow_fetcher, f["symbol"]) for f in board["followers"]]
    valid = [v for v in follower_nets if v is not None]
    if valid and sum(1 for v in valid if v < 0) * 2 > len(valid):
        tags.append("跟风逐股过半流出")
    if len(valid) < len(follower_nets):
        tags.append(f"跟风逐股缺 {len(follower_nets) - len(valid)} 只")
    info = DIAGNOSES[code]
    action = info["action"]
    if tier == "hot" and code in ("retreat", "diverge"):
        action = f"{action}（高潮次日，从严）"
    return {
        "diagnosis": code, "diagnosis_label": info["label"], "action": action,
        "invalidation": info["invalidation"], "tags": tags,
        "leader_net_yi": round(leader_main / 1e8, 4), "follower_residual_yi": residual,
        "reason": "",
    }


def _empty(trade_date: str, live: bool, reason: str, status: str = "unavailable") -> dict:
    return {
        "status": status, "rule_version": RULE_VERSION, "trade_date": trade_date,
        "is_today_live": live, "d1_date": None, "d0_date": None, "phase_d1": None,
        "tier": None, "tier_label": "", "threshold": None, "as_of_bucket": None,
        "boards": [], "gaps": [reason] if reason else [], "reason": reason,
        "disclaimer": DISCLAIMER,
    }


def build_sector_fund_lifecycle(
    trade_date: str | None = None,
    now: datetime | None = None,
    *,
    conn_factory=None,
    flow_fetcher=None,
) -> dict:
    current = now or datetime.now(CN_TZ)
    trade_date = trade_date or current.date().isoformat()
    live = trade_date == current.date().isoformat()
    if conn_factory is None:
        from db import get_conn as conn_factory
    if flow_fetcher is None:
        import pull_trap_verdict

        flow_fetcher = pull_trap_verdict.fetch_minute_flow
    try:
        with closing(conn_factory()) as conn:
            return _build(conn, trade_date, current, live, flow_fetcher)
    except sqlite3.Error:
        logger.warning("sector_lifecycle_db_failed", exc_info=True)
        return _empty(trade_date, live, "本地档案不可读")


def _build(conn, trade_date: str, current: datetime, live: bool, flow_fetcher) -> dict:
    dates = _close_dates_before(conn, trade_date, 2)
    if not dates:
        return _empty(trade_date, live, "无前一交易日收盘板块快照")
    d1 = dates[0]
    d0 = dates[1] if len(dates) > 1 else None
    phase = _phase(conn, d1)
    tier = sentiment_tier(phase)
    if tier is None:
        return {**_empty(trade_date, live, f"D1（{d1}）情绪相位缺失"), "d1_date": d1, "d0_date": d0}
    d1_items = _close_items(conn, d1)
    d1_limits = _limit_rows(conn, d1)
    if d1_items is None or d1_limits is None:
        return {**_empty(trade_date, live, f"D1（{d1}）板块收盘快照或涨停池缺档"),
                "d1_date": d1, "d0_date": d0}

    payload = _empty(trade_date, live, "", status="ok")
    payload.update(d1_date=d1, d0_date=d0, phase_d1=phase, tier=tier,
                   tier_label=TIER_LABELS[tier], threshold=launch_threshold(tier))
    boards = launched_boards(map_limit_ups(d1_limits, d1_items), tier)
    if not boards:
        return payload

    d0_items = _close_items(conn, d0) if d0 else None
    d0_limits = _limit_rows(conn, d0) if d0 else None
    d0_series = _day_series(conn, d0, f"{d0} 15:00") if d0 and d0_items is not None else []
    # D0 涨停池无行视为缺档（A 股不存在全天零涨停）→ 标签「未知」，不当 0 家
    d0_counts = ({k: len(v["limit_ups"]) for k, v in map_limit_ups(d0_limits, d0_items).items()}
                 if d0_items is not None and d0_limits is not None else None)

    # 2026-12-08 Wave A：午休（11:31-12:59）钳位至 11:30、盘后（>15:00）钳位至 15:00，
    # 防止非连续交易时段被 20 分钟滞后闸全盘误判为 unknown
    if live:
        hhmm_now = current.strftime("%H:%M")
        if "11:30" < hhmm_now < "13:00":
            upto = "11:30"
        elif hhmm_now > "15:00":
            upto = "15:00"
        else:
            upto = hhmm_now
    else:
        upto = "15:00"
    series = _day_series(conn, trade_date, f"{trade_date} {upto}")
    payload["as_of_bucket"] = series[-1][0] if series else None
    now_minute = _minutes(upto) or 0

    for board in boards:
        key = board["board_code"]
        points = []
        for snap_key, items in series:
            it = next((x for x in items if _board_key(x) == key), None)
            # 只收字段齐全的点：降级档里的空值点跳过，滞后由 d2_state 的 20 分钟闸兜住
            if it is not None and _num(it.get("pct_chg")) is not None \
                    and _num(it.get("today_net_yi")) is not None:
                points.append({"bucket": snap_key.split(" ")[-1], "pct_chg": it.get("pct_chg"),
                               "today_net_yi": it.get("today_net_yi")})
        leader = _stock_brief(board["leader"])
        followers = [_stock_brief(r) for r in board["limit_ups"]
                     if str(r.get("ts_code")) != leader["ts_code"]]
        d2 = d2_state(points, now_minute)
        d2["state_label"] = STATE_LABELS[d2["state"]]
        d0_item, d0_bucket = d0_point(d0_series, key)
        tag = d0_tag(d0_item, None if d0_counts is None else d0_counts.get(key, 0))
        if d0_item is not None and d0_bucket != "15:00" and tag != "未知":
            tag += f"（截至{d0_bucket}）"
        entry = {
            "board_code": key, "board_name": board["board_name"], "aliases": board["aliases"],
            "limit_up_count": len(board["limit_ups"]),
            "d0_tag": tag,
            "leader": leader, "followers": followers, "d2": d2, "tags": [],
        }
        entry.update(_diagnose(entry, tier, live, flow_fetcher))
        payload["boards"].append(entry)
    return payload


# ---------------------------------------------------------------- 台账

def _default_price(symbol: str) -> float | None:
    import pull_trap_verdict

    try:
        bars = pull_trap_verdict.fetch_trends(symbol)
    except Exception:
        return None
    return _num(bars[-1].get("close")) if bars else None


def record_events(conn_factory, payload: dict, now: datetime, *, price_fetcher=None) -> int:
    """诊断当日首次出现时为龙头+跟风涨停股各记一行；14:50 起记延续/低走对照臂。"""
    if not payload or payload.get("status") != "ok" or not payload.get("is_today_live"):
        return 0
    price_fetcher = price_fetcher or _default_price
    minute = now.hour * 60 + now.minute
    rows = []
    for board in payload.get("boards") or []:
        code = board.get("diagnosis")
        state = (board.get("d2") or {}).get("state")
        if code in QUADRANT_CODES:
            diagnosis = code
        elif code is None and state in ("continue", "weak") and minute >= CONTROL_MINUTE:
            diagnosis = f"control_{state}"
        else:
            continue
        detail = json.dumps({
            "tags": board.get("tags") or [], "leader_net_yi": board.get("leader_net_yi"),
            "follower_residual_yi": board.get("follower_residual_yi"),
            "high_pct": (board.get("d2") or {}).get("high_pct"),
            "cur_pct": (board.get("d2") or {}).get("cur_pct"),
            "aliases": board.get("aliases") or [],
        }, ensure_ascii=False)
        stocks = [("leader", board["leader"])] + [("follower", f) for f in board.get("followers") or []]
        for role, stock in stocks:
            rows.append((
                payload["trade_date"], board["board_code"], board.get("board_name", ""),
                (board.get("d2") or {}).get("bucket") or "", state or "", diagnosis,
                payload.get("phase_d1") or "", board.get("d0_tag", ""), role, stock["ts_code"],
                price_fetcher(stock["symbol"]), detail, now.isoformat(timespec="seconds"),
            ))
    if not rows:
        return 0
    with closing(conn_factory()) as conn:
        conn.execute(_LEDGER_SQL)
        before = conn.total_changes
        conn.executemany(
            "INSERT OR IGNORE INTO sector_lifecycle_ledger (trade_date, board_code, board_name, bucket,"
            " d2_state, diagnosis, phase_d1, d0_tag, role, ts_code, price, detail_json, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
        conn.commit()
        return conn.total_changes - before


def settle_ledger(conn_factory, bars_fetcher=None, *, trade_dates_after=None, elapsed_through=None) -> dict:
    """T+1 开盘口径：T+1 开→T+1 收扣往返成本；停牌/缺价/未到期不结算不顺延。已结算行不再更新。"""
    import eval_engine

    if bars_fetcher is None:
        import pull_trap_verdict

        bars_fetcher = pull_trap_verdict._default_bars
    with closing(conn_factory()) as conn:
        conn.execute(_LEDGER_SQL)
        pending = conn.execute(
            "SELECT id, trade_date, ts_code FROM sector_lifecycle_ledger WHERE settled=0"
        ).fetchall()
        settled = 0
        cache: dict[tuple[str, str], list] = {}
        for row_id, date, ts_code in pending:
            symbol = str(ts_code)[:6]
            key = (symbol, date)
            if key not in cache:
                try:
                    cache[key] = bars_fetcher(symbol, date) or []
                except Exception:
                    logger.warning("sector_lifecycle_settle_bars_failed code=%s", symbol, exc_info=True)
                    cache[key] = []
            kwargs = {}
            if trade_dates_after is not None:
                kwargs["trade_dates_after"] = trade_dates_after(date, 1)
            if elapsed_through is not None:
                kwargs["elapsed_through"] = elapsed_through()
            result = eval_engine.evaluate_forward(cache[key], date, 1, baseline="t1_open", **kwargs)
            if result is None or not result.day_returns or result.day_returns[0] is None:
                continue
            conn.execute(
                "UPDATE sector_lifecycle_ledger SET t1_ret_net=?, settled=1 WHERE id=? AND settled=0",
                (round(result.day_returns[0] - ROUND_TRIP_COST_PCT, 2), row_id),
            )
            settled += 1
        conn.commit()
        return {"pending": len(pending), "settled": settled}


# ---------------------------------------------------------------- 调度

def run_check(now: datetime, *, conn_factory=None) -> dict:
    payload = build_sector_fund_lifecycle(now.date().isoformat(), now, conn_factory=conn_factory)
    if conn_factory is None:
        from db import get_conn as conn_factory
    recorded = record_events(conn_factory, payload, now)
    return {"status": payload.get("status"), "boards": len(payload.get("boards") or []),
            "recorded": recorded, "as_of_bucket": payload.get("as_of_bucket")}


async def run_sector_fund_lifecycle_scheduler(stop_event: asyncio.Event) -> None:
    """交易日 09:40–14:57 每 60s 一跳；台账去重由唯一键保证（重启幂等）。"""
    import market_sources
    import scheduler_health

    while not stop_event.is_set():
        try:
            now = datetime.now(CN_TZ)
            if in_watch_window(now) and await asyncio.to_thread(
                market_sources._is_calendar_trading_day, now
            ):
                await asyncio.wait_for(asyncio.to_thread(run_check, now), timeout=RUN_TIMEOUT_SECONDS)
                await asyncio.to_thread(scheduler_health.record_success, "sector_fund_lifecycle")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("sector_fund_lifecycle_failed")
            await asyncio.to_thread(scheduler_health.record_failure, "sector_fund_lifecycle", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=TICK_SECONDS)
        except asyncio.TimeoutError:
            continue
