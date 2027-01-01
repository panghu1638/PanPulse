# -*- coding: utf-8 -*-
"""自选盯单规则化（2026-10-02 中改 v1）——契约实现侧（design.md 四契约）。

1. watch_rules 每票规则表：五要素（价格线/阈值=metric+op+value/灵敏度=滞回带/
   启停/类型）+ 三级分级 + 档白名单 + 时段掩码 + 防噪音模式；
2. rule_events 落账：suppressed（被冷却吞掉的边沿）也落账——噪音量可观测是
   调阈值/调冷却的前提，不落账=黑盒猜；
3. 纯函数族 evaluate（电平+未命中留痕）→ reduce（边沿+滞回+冷却状态机）→
   build_rule_section（快照三键 session/rule_events/rules_status）；
4. sync_review_rules：复盘 stop/trigger 价 → 次日盯单规则幂等同步（「昨日决策
   的今日执行」，当日盘中改复盘次日生效）。

口径约定：
- 时间基一律 epoch 秒（T8：11:29 激活→午休轮询停→13:01 快照恢复不重响，
  repeat 跨午休按真实间隔判——非轮次基）；
- 档位刻度单源 regime_stats（缺档 (None,None) 不借邻日）：带白名单规则
  fail-closed 留痕 inert，无白名单规则档位无关永不被缺档静音（止损线）；
- 状态机在后端单点：rule_events 落账要求冷却判定有权威侧，Mac/iPad feed 一致。
"""
from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime
from uuid import uuid4

from db import get_conn

logger = logging.getLogger(__name__)

# pattern 白名单（只引用 compute_signals 既有 key，不新造形态语言）
# 2026-11-10 信号精简：删 bid_strong/ask_heavy/beat_board/lag_board/flow_streak/volume_surge
PATTERN_KEYS = frozenset({
    "seal_up", "zha_ban", "seal_down", "seal_decay", "surge", "dive",
})
# 指标白名单：全部来自快照行已有字段（评估零新增上游请求）
METRIC_KEYS = frozenset({
    "price", "pct_chg", "volume_ratio", "speed_5m", "commit_ratio", "excess",
    "main_delta_1m", "main_delta_5m", "main_net_pct", "seal_shrink_pct",
})
# 2026-11-13 拍板：内部个股流出指标由盯单快照推导，手动规则 API 不开放。
INTERNAL_METRIC_KEYS = frozenset({
    "outflow_10m_confirmed", "outflow_5m_escape", "outflow_unknown",
})
SEVERITIES = frozenset({"info", "important", "urgent"})
DIRECTIONS = frozenset({"up", "down", "warn"})
NOISE_MODES = frozenset({"first", "rearm", "repeat"})
OPS = frozenset({">=", "<="})
KINDS = frozenset({"price_line", "threshold", "pattern"})
ORIGINS = frozenset({"manual", "review_sync"})
# sessions 缺省 = 连续竞价（morning/afternoon）；竞价/午休/尾盘须显式声明才评估
DEFAULT_SESSIONS = ("morning", "afternoon")
SESSION_TAGS = frozenset({
    "pre_open", "auction", "transition", "morning", "lunch",
    "afternoon", "closing", "post_close",
})
# 档位刻度单源 regime_stats.regime_of_pct；此处仅是入参校验白名单（同四档刻度）
REGIME_TAGS = frozenset({"大跌", "弱势", "震荡", "普涨"})

# 快照 feed 段与落账查询上限（新→旧；feed 是声音/列表数据源，落账供复盘调阈值）
RULE_EVENTS_FEED_CAP = 200
RULE_EVENTS_QUERY_CAP = 500

_CODE_RE = re.compile(r"^\d{6}$")
# 北交所前缀同 watchlist_monitor 口径（4/8/92 段）：自选池进不了这些码，规则也拒
_BJ_CODE_PREFIXES = ("4", "8", "92")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# 复盘同步规则的缺省冷却：rearm 再响间隔 300s（2026-10-02 v1 拍板，与 DDL 缺省一致）
SYNC_DEFAULT_COOLDOWN_S = 300


# ---------------------------------------------------------------- 建表（契约 1/2）


def ensure_tables(conn) -> None:
    """watch_rules / rule_events 两张表（IF NOT EXISTS 幂等，随用随建）。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS watch_rules (
            id          TEXT PRIMARY KEY,   -- manual:{uuid} | auto:stop:{code} | auto:trigger:{code}
            code        TEXT NOT NULL,      -- v1 每票规则，不做全表通配（自选 ≤60 只）
            kind        TEXT NOT NULL CHECK (kind IN ('price_line','threshold','pattern')),
            name        TEXT NOT NULL,
            severity    TEXT NOT NULL CHECK (severity IN ('info','important','urgent')),
            direction   TEXT NOT NULL CHECK (direction IN ('up','down','warn')),
            metric      TEXT,
            op          TEXT CHECK (op IN ('>=','<=')),
            value       REAL,
            pattern     TEXT,
            regimes     TEXT,               -- JSON 数组档白名单；NULL=全档（档位无关）
            sessions    TEXT,               -- JSON 数组时段掩码；NULL=缺省连续竞价
            noise_mode  TEXT NOT NULL DEFAULT 'first' CHECK (noise_mode IN ('first','rearm','repeat')),
            cooldown_s  INTEGER NOT NULL DEFAULT 300,
            sensitivity REAL NOT NULL DEFAULT 0,
            enabled     INTEGER NOT NULL DEFAULT 1,
            origin      TEXT NOT NULL DEFAULT 'manual' CHECK (origin IN ('manual','review_sync')),
            review_date TEXT,
            created_at  TEXT NOT NULL,
            updated_at  TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_watch_rules_code ON watch_rules(code, enabled)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS rule_events (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            trade_date     TEXT NOT NULL,
            ts             TEXT NOT NULL,
            code           TEXT NOT NULL,
            rule_id        TEXT NOT NULL,
            severity       TEXT NOT NULL,
            fired_kind     TEXT NOT NULL CHECK (fired_kind IN ('first','rearm','repeat')),
            dedup_key      TEXT NOT NULL,
            cooldown_state TEXT NOT NULL CHECK (cooldown_state IN ('fired','suppressed')),
            detail         TEXT DEFAULT '',
            created_at     TEXT NOT NULL,
            UNIQUE (dedup_key)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_rule_events_day ON rule_events(trade_date, ts)"
    )
    conn.commit()


# ---------------------------------------------------------------- 时段（契约 3.1）


def session_of_minute(weekday: int, minute: int) -> str:
    """后端钟单源：周内分钟 → 时段标签（前端不自算规则时段）。

    weekday 口径：1-5=周一..周五、0=周日/6=周六（isoweekday()%7，契约测试
    锁定 0/6 为周末）；555=9:15 集合竞价起 / 565=9:25 定型窗 / 570=9:30 连续
    竞价 / 690=11:30 午休 / 780=13:00 午后 / 897=14:57 尾盘集合竞价 /
    900=15:00 收盘后。周末整日 closed。
    """
    if weekday <= 0 or weekday >= 6:
        return "closed"
    if minute < 555:
        return "pre_open"
    if minute < 565:
        return "auction"
    if minute < 570:
        return "transition"
    if minute < 690:
        return "morning"
    if minute < 780:
        return "lunch"
    if minute < 897:
        return "afternoon"
    if minute < 900:
        return "closing"
    return "post_close"


# ---------------------------------------------------------------- 电平评估（契约 3.2）


def evaluate_watch_rules(rows, rules, ctx):
    """电平评估（纯函数，每轮快照一次）：门控全过且取值非 None 才出 probe。

    返回 (probes, skips)：未触发电平也带 value（滞回带要读值）；每个未过门控的
    规则留一条 skip 痕（silently skipping 是 spec 禁止项）。门控次序：
    enabled → 票在快照行内 → 非交易日 → 时段掩码 → 档白名单 → 指标取值/形态白名单。
    """
    probes: list[dict] = []
    skips: list[dict] = []
    rows_by_code = {str(r.get("code") or ""): r for r in rows or []}
    is_trading_day = bool(ctx.get("is_trading_day"))
    session = ctx.get("session")
    regime = ctx.get("regime")

    for rule in rules or []:
        rule_id = str(rule.get("id") or "")
        code = str(rule.get("code") or "")

        def _skip(reason: str) -> None:
            skips.append({"rule_id": rule_id, "code": code, "reason": reason})

        if not rule.get("enabled"):
            _skip("disabled")
            continue
        row = rows_by_code.get(code)
        if row is None:
            # 规则票不在快照行（含已移出自选）：留痕不误响
            _skip("no_row")
            continue
        if not is_trading_day:
            # 非交易日整体 inert：rule_events 不增
            _skip("not_trading_day")
            continue
        sessions = rule.get("sessions") or DEFAULT_SESSIONS
        if session not in sessions:
            _skip("session_mask")
            continue
        regimes = rule.get("regimes")
        if regimes:
            # 档位条件子句 fail-closed（spec《Regime-Conditional Rules》）：
            # 缺档 inert 留痕；无白名单=档位无关，永不受缺档影响
            if regime is None:
                _skip("regime_missing")
                continue
            if regime not in regimes:
                _skip("regime_mismatch")
                continue

        name = str(row.get("name") or "")
        kind = str(rule.get("kind") or "threshold")
        if kind == "pattern":
            pattern = rule.get("pattern")
            if pattern not in PATTERN_KEYS:
                _skip("pattern_unknown")
                continue
            triggered = any(
                str(s.get("key") or "") == str(pattern)
                for s in (row.get("signals") or [])
                if isinstance(s, dict)
            )
            probes.append({
                "rule_id": rule_id, "code": code, "name": name,
                "metric": rule.get("metric"), "value": None, "triggered": triggered,
            })
            continue

        metric = rule.get("metric")
        value = row.get(metric) if metric else None
        threshold = rule.get("value")
        if (
            metric not in METRIC_KEYS | INTERNAL_METRIC_KEYS
            or value is None
            or threshold is None
        ):
            # 数据源降级（腾讯备源缺 f62/f100 等）：留痕静默跳过，不误触（T10）
            _skip("metric_missing")
            continue
        op = str(rule.get("op") or ">=")
        triggered = value >= threshold if op != "<=" else value <= threshold
        probe = {
            "rule_id": rule_id, "code": code, "name": name,
            "metric": metric, "value": value, "triggered": triggered,
        }
        cumulative_passes = bool(
            (row.get("main_net") or 0.0) <= -300_000_000.0
            and (row.get("main_net_pct") or 0.0) <= -3.0
        )
        if metric == "outflow_10m_confirmed":
            probe["detail"] = (
                f"当日主力 {(row.get('main_net') or 0) / 1e8:+.2f}亿"
                if cumulative_passes
                else (
                    f"近10分 {(row.get('main_delta_10m') or 0) / 1e8:+.2f}亿，"
                    f"前一10分窗 {(row.get('main_delta_10m_prev') or 0) / 1e8:+.2f}亿"
                )
            )
        elif metric == "outflow_5m_escape":
            probe["detail"] = f"近5分 {(row.get('main_delta_5m') or 0) / 1e8:+.2f}亿"
        elif metric == "outflow_unknown":
            probe["detail"] = "5/10分钟主力增量判不了"
        probes.append(probe)
    return probes, skips


# ---------------------------------------------------------------- 状态机（契约 3.3）


def dedup_key_for(trade_date, code, rule_id, mode, arm_seq, ts_epoch, cooldown_s, state) -> str:
    """幂等去重键：同桶重放零重复账；末尾 :f/:s 由冷却状态决定（fired 与
    suppressed 同桶不互吞——各自留痕）。"""
    suffix = "f" if str(state) == "fired" else "s"
    base = f"{trade_date}:{code}:{rule_id}"
    mode = str(mode)
    if mode == "first":
        return f"{base}:first:{suffix}"
    if mode == "rearm":
        # arm_seq=当日上升沿尝试序号（含被吞的 suppressed 尝试，首臂 0）
        return f"{base}:r{int(arm_seq)}:{suffix}"
    cooldown = int(cooldown_s) if cooldown_s else 0
    bucket = int(ts_epoch) // cooldown if cooldown > 0 else 0
    return f"{base}:c{bucket}:{suffix}"


def _detail_for(rule: dict, value, triggered: bool) -> str:
    kind = str(rule.get("kind") or "")
    if kind == "pattern":
        return f"形态{rule.get('pattern') or ''}"
    if value is None:
        return ""
    if str(rule.get("metric") or "") == "price":
        return f"现价{value:g}"
    return f"{rule.get('metric') or ''}={value:g}"


def reduce_rule_fires(probes, rules_by_id, state, now_epoch, trade_date):
    """边沿 + 滞回 + 冷却状态机（纯函数）：probes → (events, new_state)。

    - 滞回带：'>=' 出带须跌破 value−sensitivity；'<=' 出带须升破 value+sensitivity；
      pattern 型无 value，triggered 即电平（sensitivity 不适用）；
    - 跨日（state.day != trade_date）整体重置：新交易日首次触发重新算 first；
    - 任一模式当日首沿都是 first；rearm 出带后再沿过冷却再响（arm_seq 递增，
      suppressed 尝试同样消耗 arm_seq——重放时去重键稳定）；repeat 每 cooldown_s
      一响（冷却桶去重）；被冷却吞掉的尝试产出 suppressed 事件（留痕不进 feed）。
    """
    if not isinstance(state, dict) or state.get("day") != trade_date:
        state = {"day": trade_date, "arms": {}}
    events: list[dict] = []
    for probe in probes or []:
        rule_id = str(probe.get("rule_id") or "")
        rule = rules_by_id.get(rule_id)
        if not rule:
            continue
        code = str(probe.get("code") or "")
        arm = state["arms"].setdefault(
            f"{code}:{rule_id}",
            {"active": False, "arm_seq": 0, "last_fire_epoch": None, "left_epoch": None},
        )
        value = probe.get("value")
        threshold = rule.get("value")
        triggered = bool(probe.get("triggered"))
        was_active = bool(arm.get("active"))

        # 电平判定（滞回带在状态机内，非评估器职责——评估器只给电平与值）
        if value is None or threshold is None:
            new_active = triggered  # pattern 型：triggered 即电平
        elif triggered:
            new_active = True
        elif str(rule.get("op") or ">=") == "<=":
            new_active = was_active and value <= threshold + float(rule.get("sensitivity") or 0.0)
        else:
            new_active = was_active and value >= threshold - float(rule.get("sensitivity") or 0.0)
        arm["active"] = new_active
        if was_active and not new_active:
            arm["left_epoch"] = now_epoch

        rising = triggered and not was_active
        mode = str(rule.get("noise_mode") or "first")
        cooldown_s = int(rule.get("cooldown_s") or 0)
        last_fire = arm.get("last_fire_epoch")

        def _emit(kind: str, arm_seq: int, cooldown_state: str) -> None:
            events.append({
                "code": code,
                "name": str(probe.get("name") or ""),
                "rule_id": rule_id,
                "rule_name": str(rule.get("name") or ""),
                "severity": str(rule.get("severity") or "info"),
                "direction": str(rule.get("direction") or "warn"),
                "fired_kind": kind,
                "dedup_key": dedup_key_for(
                    trade_date, code, rule_id, kind, arm_seq,
                    now_epoch, cooldown_s, cooldown_state),
                "ts": datetime.fromtimestamp(now_epoch).astimezone().isoformat(timespec="seconds"),
                "detail": probe.get("detail") or _detail_for(rule, value, triggered),
                "cooldown_state": cooldown_state,
            })

        if mode == "repeat":
            if last_fire is None:
                if rising:
                    _emit("first", int(arm.get("arm_seq") or 0), "fired")
                    arm["last_fire_epoch"] = now_epoch
            elif new_active:
                # 持续真：每 cooldown_s 一响（时间基，跨午休按真实间隔）；出带即停
                if now_epoch - float(last_fire) >= cooldown_s:
                    _emit("repeat", int(arm.get("arm_seq") or 0), "fired")
                    arm["last_fire_epoch"] = now_epoch
                else:
                    _emit("repeat", int(arm.get("arm_seq") or 0), "suppressed")
        elif mode == "rearm":
            if rising and last_fire is None:
                _emit("first", int(arm.get("arm_seq") or 0), "fired")
                arm["last_fire_epoch"] = now_epoch
            elif rising:
                arm_seq = int(arm.get("arm_seq") or 0) + 1
                arm["arm_seq"] = arm_seq
                if now_epoch - float(last_fire) >= cooldown_s:
                    _emit("rearm", arm_seq, "fired")
                    arm["last_fire_epoch"] = now_epoch
                else:
                    # 未过冷却：suppressed 留痕（同样消耗 arm_seq，重放键稳定）
                    _emit("rearm", arm_seq, "suppressed")
        else:  # first：当日只响一次
            if rising and last_fire is None:
                _emit("first", int(arm.get("arm_seq") or 0), "fired")
                arm["last_fire_epoch"] = now_epoch
            elif rising:
                # 出带后再沿：当日不再响，但留 suppressed 痕（噪音量可观测）
                _emit("first", int(arm.get("arm_seq") or 0), "suppressed")
    return events, state


# ---------------------------------------------------------------- 落账（契约 2/3.4）


def persist_rule_events(conn, events) -> int:
    """逐条 INSERT OR IGNORE（命中 UNIQUE dedup_key 即跳过），返回实插行数。

    同一桶重放不产生重复账；suppressed 与 fired 同公式落账（:s 后缀）各自去重。
    trade_date 缺省从 dedup_key 前缀取（键首段即交易日，无冒号）。
    """
    inserted = 0
    now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
    for event in events or []:
        dedup_key = str(event.get("dedup_key") or "")
        if not dedup_key:
            continue
        trade_date = str(event.get("trade_date") or dedup_key.split(":", 1)[0])
        cursor = conn.execute(
            "INSERT OR IGNORE INTO rule_events "
            "(trade_date, ts, code, rule_id, severity, fired_kind, dedup_key, "
            " cooldown_state, detail, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                trade_date,
                str(event.get("ts") or ""),
                str(event.get("code") or ""),
                str(event.get("rule_id") or ""),
                str(event.get("severity") or "info"),
                str(event.get("fired_kind") or "first"),
                dedup_key,
                str(event.get("cooldown_state") or "fired"),
                str(event.get("detail") or ""),
                now_iso,
            ),
        )
        inserted += max(cursor.rowcount or 0, 0)
    conn.commit()
    return inserted


def rule_event_rows(date_iso: str, limit: int = RULE_EVENTS_QUERY_CAP) -> list[dict]:
    """当日落账（含 suppressed，供复盘调阈值），新→旧，cap 500（API 查询口径）。"""
    conn = get_conn()
    try:
        ensure_tables(conn)
        safe_limit = max(1, min(int(limit or RULE_EVENTS_QUERY_CAP), RULE_EVENTS_QUERY_CAP))
        rows = conn.execute(
            "SELECT id, trade_date, ts, code, rule_id, severity, fired_kind, "
            "cooldown_state, detail, dedup_key, created_at FROM rule_events "
            "WHERE trade_date = ? ORDER BY id DESC LIMIT ?",
            (str(date_iso), safe_limit),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def rule_fire_counts(conn, date_iso: str) -> dict[str, dict[str, int]]:
    """今日每规则触发计数 {rule_id: {fired: n, suppressed: n}}（GET /rules 附带）。"""
    ensure_tables(conn)
    counts: dict[str, dict[str, int]] = {}
    for r in conn.execute(
        "SELECT rule_id, cooldown_state, COUNT(*) AS n FROM rule_events "
        "WHERE trade_date = ? GROUP BY rule_id, cooldown_state",
        (str(date_iso),),
    ):
        bucket = counts.setdefault(str(r["rule_id"]), {"fired": 0, "suppressed": 0})
        bucket[str(r["cooldown_state"])] = int(r["n"])
    return counts


# ---------------------------------------------------------------- 读取与快照段（契约 3.4）


def _json_list(raw):
    """JSON 列 → list | None（'null'/空串/坏值都按 None=缺省处理，不炸评估）。"""
    if raw is None:
        return None
    try:
        parsed = json.loads(str(raw))
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, list) and parsed else None


def _parse_rule_row(row) -> dict:
    d = dict(row)
    d["regimes"] = _json_list(d.get("regimes"))
    d["sessions"] = _json_list(d.get("sessions"))
    d["enabled"] = 1 if d.get("enabled") else 0
    return d


_RULE_SELECT = (
    "id, code, kind, name, severity, direction, metric, op, value, pattern, "
    "regimes, sessions, noise_mode, cooldown_s, sensitivity, enabled, origin, "
    "review_date, created_at, updated_at"
)


def load_rules(conn) -> list[dict]:
    """全部规则（含 disabled），JSON 列已解析为 list/None（评估/CRUD 共用口径）。"""
    ensure_tables(conn)
    rows = conn.execute(
        f"SELECT {_RULE_SELECT} FROM watch_rules ORDER BY code, id"
    ).fetchall()
    return [_parse_rule_row(r) for r in rows]


def _hydrate_first_mode_state(conn, rules_by_id, state, trade_date) -> dict:
    """重启后按当日已响事件恢复 first 模式，防止破线状态直接补响。"""
    if not isinstance(state, dict) or state.get("day") != trade_date:
        state = {"day": trade_date, "arms": {}}
    rows = conn.execute(
        "SELECT code, rule_id, ts FROM rule_events "
        "WHERE trade_date = ? AND cooldown_state = 'fired' ORDER BY id",
        (trade_date,),
    ).fetchall()
    for row in rows:
        rule = rules_by_id.get(str(row["rule_id"]))
        if not rule or str(rule.get("noise_mode")) != "first":
            continue
        try:
            fired_epoch = datetime.fromisoformat(str(row["ts"])).timestamp()
        except (TypeError, ValueError):
            continue
        arm = state["arms"].setdefault(
            f"{row['code']}:{row['rule_id']}",
            {"active": False, "arm_seq": 0, "last_fire_epoch": None,
             "left_epoch": None},
        )
        if arm.get("last_fire_epoch") is None:
            arm["last_fire_epoch"] = fired_epoch
    return state


def build_rule_section(rules, rows, state, conn, ctx):
    """编排 evaluate → reduce → persist → section；返回 (section, new_state)。

    section 三键即快照增量：session（后端钟单源）/ rule_events（今日 fired 事件
    新→旧 cap 200，feed 与声音数据源）/ rules_status。rules 为空 → rule_events==[]
    且不触碰 stocks 行（T9 零回归：规则层纯增量）。
    """
    ensure_tables(conn)
    trade_date = str(ctx.get("trade_date") or "")
    rules = list(rules or [])
    rules_by_id = {str(r.get("id")): r for r in rules}
    state = _hydrate_first_mode_state(conn, rules_by_id, state, trade_date)

    probes, skips = evaluate_watch_rules(rows, rules, ctx)
    if skips:
        # 留痕（spec《Regime-Conditional Rules》缺档/inert 不可无声）：section 契约
        # 三键不含 skips，落 debug 日志供排查——noop 稳态（disabled/no_row）与
        # 降级（regime_missing/metric_missing）一眼可分
        logger.debug("watch_rule_skips %s",
                     ",".join(f"{s.get('rule_id')}:{s.get('reason')}" for s in skips))
    events, new_state = reduce_rule_fires(
        probes, rules_by_id, state, time.time(), trade_date)
    try:
        persist_rule_events(conn, events)
    except Exception:
        logger.warning("watch_rule_persist_failed", exc_info=True)

    # feed 读落账（非本轮内存事件）：跨轮累积、id 供前端 lastMaxId 差分出声
    # 2026-12-21 进化审 Shape A：仅返回当前仍在自选(rows)内的事件，已移出自选的票不再留残影，
    # 底层 rule_events 落账表保持完整供审计接口查询。
    names = {str(r.get("code") or ""): str(r.get("name") or "") for r in rows or [] if r.get("code")}
    active_codes = sorted(names.keys())
    feed: list[dict] = []
    if active_codes:
        try:
            marks = ",".join("?" for _ in active_codes)
            for r in conn.execute(
                "SELECT id, ts, code, rule_id, severity, fired_kind, detail "
                f"FROM rule_events WHERE trade_date = ? AND cooldown_state = 'fired' AND code IN ({marks}) "
                "ORDER BY id DESC LIMIT ?",
                (trade_date, *active_codes, RULE_EVENTS_FEED_CAP),
            ):
                rule = rules_by_id.get(str(r["rule_id"])) or {}
                feed.append({
                    "id": int(r["id"]), "ts": str(r["ts"]), "code": str(r["code"]),
                    "name": names.get(str(r["code"]), ""),
                    "rule_id": str(r["rule_id"]),
                    "rule_name": str(rule.get("name") or ""),
                    "severity": str(r["severity"]),
                    "direction": str(rule.get("direction") or "warn"),
                    "fired_kind": str(r["fired_kind"]),
                    "detail": str(r["detail"] or ""),
                })
        except Exception:
            logger.warning("watch_rule_feed_read_failed", exc_info=True)

    fired_today = suppressed_today = 0
    try:
        for r in conn.execute(
            "SELECT cooldown_state, COUNT(*) AS n FROM rule_events "
            "WHERE trade_date = ? GROUP BY cooldown_state",
            (trade_date,),
        ):
            if str(r["cooldown_state"]) == "suppressed":
                suppressed_today = int(r["n"])
            else:
                fired_today = int(r["n"])
    except Exception:
        logger.warning("watch_rule_status_read_failed", exc_info=True)

    section = {
        "session": ctx.get("session"),
        "rule_events": feed,
        "rules_status": {
            "enabled": sum(1 for r in rules if r.get("enabled")),
            "fired_today": fired_today,
            "suppressed_today": suppressed_today,
        },
    }
    return section, new_state


# ---------------------------------------------------------------- 复盘同步（契约 4）

# 撤除/更新比对字段：id 稳定（auto:stop:{code} / auto:trigger:{code} 不随日期变），
# 最新复盘胜出；任一漂移才 UPDATE——稳态重跑零写零账
_SYNC_COMPARE_FIELDS = (
    "kind", "name", "severity", "direction", "metric", "op", "value",
    "noise_mode", "cooldown_s", "sensitivity", "enabled", "review_date",
)


def _auto_spec(rid: str, code: str, op: str, price: float, severity: str,
               direction: str, noise_mode: str, review_date: str, label: str) -> dict:
    return {
        "id": rid, "code": code, "kind": "price_line", "metric": "price",
        "name": f"{label}{price:g}", "severity": severity, "direction": direction,
        "op": op, "value": float(price), "regimes": None, "sessions": None,
        "noise_mode": noise_mode, "cooldown_s": SYNC_DEFAULT_COOLDOWN_S,
        "sensitivity": 0.0, "enabled": 1, "origin": "review_sync",
        "review_date": review_date,
    }


def sync_review_rules(today_iso: str, conn, watch_codes) -> dict:
    """复盘 stop/trigger 价 → 次日盯单规则（幂等重建）。

    取每票 latest review_date < 今日（严格小于：当日盘中改复盘次日生效——盯单
    规则是「昨日决策的今日执行」）；exited 不生成（退出票无次日纪律）；不在自选
    的复盘票进 skipped 清单回报（不自动加自选——写闸语义不变）；origin=review_sync
    且已无合格复盘行的规则撤除，手工规则永不被动。
    """
    ensure_tables(conn)
    report = {
        "created": 0, "updated": 0, "removed": 0,
        "skipped_not_in_watch": [], "sources": 0,
    }
    # ORDER BY review_date → 后见（最新复盘）胜出；ISO 日期字符串序即时间序
    rows = conn.execute(
        "SELECT symbol, name, review_date, trigger_price, stop_price, position_status "
        "FROM reviews WHERE review_date < ? ORDER BY review_date",
        (str(today_iso),),
    ).fetchall()
    latest: dict[str, dict] = {}
    for r in rows:
        latest[str(r["symbol"])] = dict(r)
    report["sources"] = len(latest)

    watch = {str(c) for c in (watch_codes or set())}
    desired: dict[str, dict] = {}
    for code, r in latest.items():
        if str(r.get("position_status") or "") == "exited":
            continue
        if code not in watch:
            report["skipped_not_in_watch"].append(code)
            continue
        review_date = str(r.get("review_date") or "")
        trigger = r.get("trigger_price")
        stop = r.get("stop_price")
        if isinstance(trigger, (int, float)) and trigger > 0:
            rid = f"auto:trigger:{code}"
            desired[rid] = _auto_spec(
                rid, code, ">=", float(trigger), "important", "up", "first",
                review_date, "触发")
        if isinstance(stop, (int, float)) and stop > 0:
            rid = f"auto:stop:{code}"
            # 止损线 urgent/down/first（2026-11-13 用户拍板：同票同日只提醒一次）；
            # regimes NULL=档位无关，永不被缺档静音
            desired[rid] = _auto_spec(
                rid, code, "<=", float(stop), "urgent", "down", "first",
                review_date, "破止损")

    existing: dict[str, dict] = {}
    for r in conn.execute(
        "SELECT * FROM watch_rules WHERE origin = 'review_sync'"
    ).fetchall():
        existing[str(r["id"])] = dict(r)

    now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
    for rid, spec in desired.items():
        current = existing.get(rid)
        if current is None:
            _insert_rule(conn, spec, now_iso)
            report["created"] += 1
            continue
        drifted = any(
            _sync_value(current.get(f)) != _sync_value(spec.get(f))
            for f in _SYNC_COMPARE_FIELDS
        ) or _json_list(current.get("regimes")) != spec["regimes"] \
            or _json_list(current.get("sessions")) != spec["sessions"]
        if drifted:
            _update_rule(conn, rid, spec, now_iso)
            report["updated"] += 1
    for rid in existing:
        if rid not in desired:
            # 票已无合格复盘行（exited/无价/删复盘/移出自选）：撤自动规则
            conn.execute("DELETE FROM watch_rules WHERE id = ?", (rid,))
            report["removed"] += 1
    conn.commit()
    report["skipped_not_in_watch"].sort()
    return report


def internal_outflow_rules(codes) -> list[dict]:
    """当前自选票的两条内部监控规则（只供评估/同步，不经手动 API 创建）。

    2026-12-09 撤掉 gap（主力分钟源判不了）自动规则：新加票前 10 分钟无增量基线属常态
    warm-up 而非源故障，旧规则一加票就推「判不了」打扰；存量 auto:outflow:gap:* 行由
    sync_outflow_rules 顺手清除。"""
    if isinstance(codes, str):
        codes = [codes]
    specs = (
        ("10m", "10分钟持续主力流出", "important", "outflow_10m_confirmed", 600),
        ("5m", "5分钟主力急撤", "urgent", "outflow_5m_escape", 600),
    )
    rules: list[dict] = []
    for suffix, name, severity, metric, cooldown_s in specs:
        for code in codes:
            rules.append({
                "id": f"auto:outflow:{suffix}:{code}",
                "code": code,
                "kind": "threshold",
                "name": name,
                "severity": severity,
                "direction": "down",
                "metric": metric,
                "op": ">=",
                "value": 1.0,
                "regimes": None,
                "sessions": None,
                "noise_mode": "repeat",
                "cooldown_s": cooldown_s,
                "sensitivity": 0.0,
                "enabled": 1,
                "origin": "manual",
                "review_date": None,
            })
    return rules


def sync_outflow_rules(conn, watch_codes) -> None:
    """内部流出规则跟随实时自选：新增幂等入库，删除票同步移除；禁用态不被覆盖。"""
    normalized = [str(code).strip() for code in watch_codes or []]
    codes = sorted({
        code for code in normalized
        if _CODE_RE.match(code) and not code.startswith(_BJ_CODE_PREFIXES)
    })
    now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
    for rule in internal_outflow_rules(codes):
        exists = conn.execute(
            "SELECT 1 FROM watch_rules WHERE id = ?", (rule["id"],)
        ).fetchone()
        if not exists:
            _insert_rule(conn, rule, now_iso)
    if codes:
        marks = ",".join("?" for _ in codes)
        conn.execute(
            "DELETE FROM watch_rules WHERE id LIKE 'auto:outflow:%' "
            f"AND code NOT IN ({marks})",
            codes,
        )
    else:
        conn.execute("DELETE FROM watch_rules WHERE id LIKE 'auto:outflow:%'")
    # 2026-12-09：gap 规则已撤，存量行随同步清除
    conn.execute("DELETE FROM watch_rules WHERE id LIKE 'auto:outflow:gap:%'")
    conn.commit()


def _sync_value(raw):
    """比对归一：数值转 float（DB REAL 与内存 int 同价），None 保持 None。"""
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return str(raw)


def _insert_rule(conn, spec: dict, now_iso: str) -> None:
    conn.execute(
        f"INSERT INTO watch_rules ({_RULE_SELECT}) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            spec["id"], spec["code"], spec.get("kind") or "threshold",
            spec.get("name") or "", spec.get("severity") or "info",
            spec.get("direction") or "warn", spec.get("metric"),
            spec.get("op"), spec.get("value"), spec.get("pattern"),
            _dump_json_list(spec.get("regimes")),
            _dump_json_list(spec.get("sessions")),
            spec.get("noise_mode") or "first", int(spec.get("cooldown_s") or 0),
            float(spec.get("sensitivity") or 0.0),
            1 if spec.get("enabled", 1) else 0, spec.get("origin") or "manual",
            spec.get("review_date"), now_iso, now_iso,
        ),
    )


def _update_rule(conn, rule_id: str, spec: dict, now_iso: str) -> None:
    conn.execute(
        "UPDATE watch_rules SET kind=?, name=?, severity=?, direction=?, metric=?, "
        "op=?, value=?, pattern=?, noise_mode=?, cooldown_s=?, sensitivity=?, "
        "enabled=?, regimes=?, sessions=?, review_date=?, updated_at=? WHERE id=?",
        (
            spec.get("kind") or "threshold", spec.get("name") or "",
            spec.get("severity") or "info", spec.get("direction") or "warn",
            spec.get("metric"), spec.get("op"), spec.get("value"),
            spec.get("pattern"), spec.get("noise_mode") or "first",
            int(spec.get("cooldown_s") or 0),
            float(spec.get("sensitivity") or 0.0),
            1 if spec.get("enabled", 1) else 0,
            _dump_json_list(spec.get("regimes")),
            _dump_json_list(spec.get("sessions")),
            spec.get("review_date"), now_iso, rule_id,
        ),
    )


def _dump_json_list(value):
    """list → JSON 文本；None/空 → NULL（NULL=缺省语义，非 'null' 字符串）。"""
    if isinstance(value, list) and value:
        return json.dumps(value, ensure_ascii=False)
    return None


# ---------------------------------------------------------------- 规则 CRUD（API 侧）


# PATCH 可改字段（启停/改参）；id/code/kind/origin/review_date 不可改（语义漂移）
PATCHABLE_FIELDS = frozenset({
    "name", "severity", "direction", "metric", "op", "value", "pattern",
    "regimes", "sessions", "noise_mode", "cooldown_s", "sensitivity", "enabled",
})
IMMUTABLE_FIELDS = frozenset({"id", "code", "kind", "origin", "review_date"})


def _validate_enum(value, allowed: frozenset, label: str) -> str:
    if value not in allowed:
        raise ValueError(f"{label} 须为 {'/'.join(sorted(allowed))} 之一")
    return str(value)


def _validate_payload(rule: dict, *, partial: bool = False) -> dict:
    """字段校验（partial=PATCH 局部校验）：坏值 ValueError → API 400。

    刻度单源：档白名单只收 regime_stats 四档、时段只收 session_of_minute 八档、
    pattern/metric 只收白名单——契约外语言 v1 一律拒绝。
    """
    out: dict = {}

    def _need(key):
        if rule.get(key) is None:
            raise ValueError(f"缺少必填字段 {key}")
        return rule.get(key)

    if not partial or rule.get("code") is not None:
        code = str(_need("code") if not partial else rule.get("code") or "").strip()
        if not _CODE_RE.match(code):
            raise ValueError("股票代码须为 6 位数字")
        if code.startswith(_BJ_CODE_PREFIXES):
            raise ValueError("暂不支持北交所个股（与自选池同口径）")
        out["code"] = code
    if not partial or rule.get("kind") is not None:
        out["kind"] = _validate_enum(_need("kind"), KINDS, "kind")

    kind = out.get("kind")
    if not partial or rule.get("severity") is not None:
        out["severity"] = _validate_enum(_need("severity"), SEVERITIES, "severity")
    if not partial or rule.get("direction") is not None:
        out["direction"] = _validate_enum(_need("direction"), DIRECTIONS, "direction")
    if not partial or rule.get("noise_mode") is not None:
        out["noise_mode"] = _validate_enum(
            rule.get("noise_mode") or "first", NOISE_MODES, "noise_mode")

    if kind == "pattern":
        if not partial or rule.get("pattern") is not None:
            pattern = str(_need("pattern"))
            if pattern not in PATTERN_KEYS:
                raise ValueError("pattern 须引用既有信号 key（白名单外拒绝）")
            out["pattern"] = pattern
        out["metric"] = None
        out["op"] = None
        out["value"] = None
    else:
        # 价格线指标恒为 price（kind 决定口径）；阈值规则收白名单指标
        metric = rule.get("metric") or ("price" if kind == "price_line" else None)
        if not partial or rule.get("metric") is not None or kind == "price_line":
            if metric not in METRIC_KEYS:
                raise ValueError("metric 须为快照行已有指标（白名单外拒绝）")
            out["metric"] = str(metric)
        if not partial or rule.get("op") is not None:
            out["op"] = _validate_enum(rule.get("op") or ">=", OPS, "op")
        if not partial or rule.get("value") is not None:
            value = _need("value")
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                raise ValueError("value 须为数值（价格线=元，阈值=指标单位）")
            out["value"] = float(value)

    if rule.get("regimes") is not None:
        regimes = rule["regimes"]
        if not isinstance(regimes, list) or not regimes or \
                any(str(r) not in REGIME_TAGS for r in regimes):
            raise ValueError("regimes 须为非空数组且取值限于 大跌/弱势/震荡/普涨")
        out["regimes"] = [str(r) for r in regimes]
    elif not partial:
        out["regimes"] = None
    if rule.get("sessions") is not None:
        sessions = rule["sessions"]
        if not isinstance(sessions, list) or not sessions or \
                any(str(s) not in SESSION_TAGS for s in sessions):
            raise ValueError("sessions 须为非空数组且取值限于后端时段标签")
        out["sessions"] = [str(s) for s in sessions]
    elif not partial:
        out["sessions"] = None

    if rule.get("cooldown_s") is not None:
        try:
            cooldown = int(rule["cooldown_s"])
        except (TypeError, ValueError):
            raise ValueError("cooldown_s 须为非负整数（秒）")
        if cooldown < 0:
            raise ValueError("cooldown_s 须为非负整数（秒）")
        out["cooldown_s"] = cooldown
    if rule.get("sensitivity") is not None:
        sensitivity = rule["sensitivity"]
        if not isinstance(sensitivity, (int, float)) or isinstance(sensitivity, bool) \
                or sensitivity < 0:
            raise ValueError("sensitivity 须为非负数值（与 metric 同单位的滞回带）")
        out["sensitivity"] = float(sensitivity)
    if rule.get("enabled") is not None:
        out["enabled"] = 1 if rule["enabled"] else 0
    if rule.get("name") is not None:
        out["name"] = str(rule["name"]).strip() or None
    return out


def create_manual_rule(payload: dict) -> dict:
    """手工建规则（Mac 本机写闸已在 API 层过）：id=manual:{uuid} 幂等不撞 auto。"""
    fields = _validate_payload(payload or {})
    metric = fields.get("metric")
    name = fields.get("name") or _default_name(fields)
    spec = {
        "id": f"manual:{uuid4().hex[:12]}",
        "code": fields["code"],
        "kind": fields["kind"],
        "name": name,
        "severity": fields["severity"],
        "direction": fields["direction"],
        "metric": metric,
        "op": fields.get("op"),
        "value": fields.get("value"),
        "pattern": fields.get("pattern"),
        "regimes": fields.get("regimes"),
        "sessions": fields.get("sessions"),
        "noise_mode": fields["noise_mode"],
        "cooldown_s": fields.get("cooldown_s", SYNC_DEFAULT_COOLDOWN_S),
        "sensitivity": fields.get("sensitivity", 0.0),
        "enabled": fields.get("enabled", 1),
        "origin": "manual",
        "review_date": None,
    }
    conn = get_conn()
    try:
        ensure_tables(conn)
        now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
        _insert_rule(conn, spec, now_iso)
        conn.commit()
        return _parse_rule_row(conn.execute(
            "SELECT * FROM watch_rules WHERE id = ?", (spec["id"],)).fetchone())
    finally:
        conn.close()


def _default_name(fields: dict) -> str:
    if fields["kind"] == "pattern":
        return f"形态{fields.get('pattern')}"
    op = fields.get("op") or ">="
    value = fields.get("value")
    return f"{fields['code']}{op}{value:g}" if value is not None else fields["code"]


def get_rule(rule_id: str) -> dict | None:
    conn = get_conn()
    try:
        ensure_tables(conn)
        row = conn.execute(
            f"SELECT {_RULE_SELECT} FROM watch_rules WHERE id = ?", (str(rule_id),)
        ).fetchone()
        return _parse_rule_row(row) if row is not None else None
    finally:
        conn.close()


def patch_manual_rule(rule_id: str, payload: dict) -> dict:
    """改手工规则（启停/改参）。复盘同步规则（origin=review_sync）禁手工改删——
    由复盘价驱动，改复盘次日生效；手工改会破坏幂等重建的比对基准。"""
    rule_id = str(rule_id or "")
    unknown = set(payload or {}) - PATCHABLE_FIELDS - IMMUTABLE_FIELDS
    if unknown:
        raise ValueError(f"不支持的字段: {', '.join(sorted(unknown))}")
    touched_immutable = set(payload or {}) & IMMUTABLE_FIELDS
    if touched_immutable:
        raise ValueError(
            f"以下字段不可修改: {', '.join(sorted(touched_immutable))}")
    conn = get_conn()
    try:
        ensure_tables(conn)
        row = conn.execute(
            f"SELECT {_RULE_SELECT} FROM watch_rules WHERE id = ?", (rule_id,)
        ).fetchone()
        if row is None:
            raise LookupError("规则不存在")
        if str(row["origin"]) == "review_sync":
            raise PermissionError("复盘同步规则由复盘价驱动，改复盘价次日自动生效，不可手工修改")
        if str(row["id"]).startswith("auto:outflow:"):
            if set(payload or {}) != {"enabled"}:
                raise PermissionError("内部流出规则只允许启停，参数由盯单同步驱动")
            now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
            enabled = 1 if payload["enabled"] else 0
            current = _parse_rule_row(row)
            _update_rule(conn, rule_id, {
                "kind": current["kind"], "name": current["name"],
                "severity": current["severity"], "direction": current["direction"],
                "metric": current["metric"], "op": current["op"],
                "value": current["value"], "pattern": current["pattern"],
                "noise_mode": current["noise_mode"],
                "cooldown_s": current["cooldown_s"],
                "sensitivity": current["sensitivity"],
                "enabled": enabled, "regimes": current["regimes"],
                "sessions": current["sessions"],
                "review_date": current["review_date"],
            }, now_iso)
            conn.commit()
            return _parse_rule_row(conn.execute(
                f"SELECT {_RULE_SELECT} FROM watch_rules WHERE id = ?", (rule_id,)
            ).fetchone())
        fields = _validate_payload(payload or {}, partial=True)
        current = _parse_rule_row(row)
        merged = {**current, **{k: v for k, v in fields.items() if k != "code"}}
        # 交叉校验：pattern 之外的 metric/op/value 必须齐（局部 patch 后仍完整）
        if merged["kind"] != "pattern":
            if merged.get("metric") not in METRIC_KEYS or merged.get("value") is None:
                raise ValueError("threshold/price_line 规则须同时具备 metric 与 value")
            _validate_enum(merged.get("op") or ">=", OPS, "op")
        else:
            _validate_enum(merged.get("severity"), SEVERITIES, "severity")
        now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
        _update_rule(conn, rule_id, {
            "kind": merged["kind"], "name": merged.get("name") or "",
            "severity": merged["severity"], "direction": merged["direction"],
            "metric": merged.get("metric"), "op": merged.get("op"),
            "value": merged.get("value"), "pattern": merged.get("pattern"),
            "noise_mode": merged.get("noise_mode") or "first",
            "cooldown_s": merged.get("cooldown_s") or 0,
            "sensitivity": merged.get("sensitivity") or 0.0,
            "enabled": merged.get("enabled", 1), "regimes": merged.get("regimes"),
            "sessions": merged.get("sessions"),
            "review_date": merged.get("review_date"),
        }, now_iso)
        conn.commit()
        return _parse_rule_row(conn.execute(
            f"SELECT {_RULE_SELECT} FROM watch_rules WHERE id = ?", (rule_id,)
        ).fetchone())
    finally:
        conn.close()


def delete_manual_rule(rule_id: str) -> bool:
    """删手工规则；复盘同步规则禁删（PermissionError），撤除走复盘/同步。"""
    rule_id = str(rule_id or "")
    conn = get_conn()
    try:
        ensure_tables(conn)
        row = conn.execute(
            "SELECT id, origin FROM watch_rules WHERE id = ?", (rule_id,)
        ).fetchone()
        if row is None:
            raise LookupError("规则不存在")
        if str(row["origin"]) == "review_sync":
            raise PermissionError("复盘同步规则随复盘自动撤除，不可手工删除")
        if str(row["id"]).startswith("auto:outflow:"):
            raise PermissionError("内部流出规则随自选清单同步，不可手工删除")
        conn.execute("DELETE FROM watch_rules WHERE id = ?", (rule_id,))
        conn.commit()
        return True
    finally:
        conn.close()


def list_rules_with_counts(today_iso: str) -> list[dict]:
    """全部规则（含 disabled）+ 今日触发计数（GET /api/watchlist/rules）。"""
    conn = get_conn()
    try:
        rules = load_rules(conn)
        counts = rule_fire_counts(conn, str(today_iso))
    finally:
        conn.close()
    out = []
    for rule in rules:
        bucket = counts.get(str(rule["id"])) or {"fired": 0, "suppressed": 0}
        out.append({**rule, "fired_today": bucket["fired"],
                    "suppressed_today": bucket["suppressed"]})
    return out
