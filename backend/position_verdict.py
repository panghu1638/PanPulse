# -*- coding: utf-8 -*-
"""持仓结论：清仓 / 减仓 / 持有 / 持有·警惕 / 判不了（2026-11-11 P3，任务 11-10-position-hold-sell-verdict）。

规则 2026-11-11 用户确认「按草案开工」，即为预注册值；改动须另开任务复评。
输入是 watch_health.build_health 的五层载荷，结论是**观察信号**：
不进服务端买卖闸链、不出加仓、备注不参与。纪律红线压过一切（只降不升），
四层中缺两层不给持有（fail-closed）。逐日 14:50 入台账，按 T+1 开盘口径结算证伪。
"""
from __future__ import annotations

from datetime import date
import json
import logging

logger = logging.getLogger(__name__)

# ---- 预注册阈值（2026-11-11）----
FLOW_OUT_DAYS = 2                          # 最近 3 日中 ≥2 日主力净流出（且最后一日仍流出）
SECTOR_WEAK_EXCESS = -3.0                  # 个股超额 ≤ −3pp
MARKET_DEFENSIVE_POSTURES = ("防守等待", "等待拐点")
MISSING_LAYERS_UNKNOWN = 2                 # 四层中缺 ≥2 层 → 判不了
NEGATIVE_LAYERS_REDUCE = 3                 # 四层中 ≥3 层为 − → 减仓
ZOMBIE_CLEAR_MAX_GAP_DAYS = 15             # 无 entry_date 时，连续 clear 间隔 ≤15 自然日视为僵尸续记
INTRADAY_NEGATIVE = {"trap": "疑似诱多", "dump": "疑似出货"}
RECORD_FROM_HHMM = "14:50"                 # 每日 14:50 起首个快照入台账
ROUND_TRIP_COST_PCT = 0.3                  # 与盘中判词台账同口径
SETTLE_DAYS = 3                            # T+1 开盘买入 → T+1 收 / T+3 收
MIN_DAYS = 50                              # 任一组交易日 <50 → 样本不足（edge_audit.MIN_N 口径）
BOOT = 10000
BOOT_SEED = 20261111
EXIT_VERDICTS = ("clear", "reduce")
HOLD_VERDICTS = ("hold", "hold_watch")

LABELS = {"clear": "清仓", "reduce": "减仓", "hold": "持有", "hold_watch": "持有·警惕", "unknown": "判不了"}
_LAYERS = ("intraday", "flow", "sector", "market")   # 亦是理由优先级（纪律红线另行优先）


def _ok(layer: dict | None) -> bool:
    return bool(layer) and layer.get("status") == "ok"


def _vote_flow(layer: dict) -> int | None:
    if not _ok(layer):
        return None
    days = layer.get("days") or []
    if len(days) < 2:
        return None
    outflow = sum(1 for d in days if (d.get("main_net") or 0) < 0)
    return -1 if outflow >= FLOW_OUT_DAYS and (days[-1].get("main_net") or 0) < 0 else 0


def _vote_intraday(layer: dict) -> int | None:
    verdict = (layer or {}).get("verdict") if _ok(layer) else None
    if not verdict:
        return None
    return -1 if verdict.get("verdict") in INTRADAY_NEGATIVE else 0


def _sector_bearish(layer: dict) -> bool:
    from sector_family import FAMILY_BEARISH_WEIGHT

    decision = layer.get("decision") or {}
    return decision.get("state") in FAMILY_BEARISH_WEIGHT


def _vote_sector(layer: dict) -> int | None:
    if not _ok(layer):
        return None
    excess = layer.get("excess")
    if excess is None and not layer.get("decision"):
        return None
    if _sector_bearish(layer) or (excess is not None and excess <= SECTOR_WEAK_EXCESS):
        return -1
    return 0


def _vote_market(layer: dict) -> int | None:
    if not _ok(layer):
        return None
    posture = layer.get("posture") or ""
    posture_class = layer.get("posture_class") or ""
    sentiment = layer.get("sentiment") or {}
    if not posture and not posture_class and not sentiment.get("available"):
        return None
    # 2026-12-08 进化审 Wave 2：优先按结构化 posture_class == "defend" 判防守，兼容旧中文文案兜底
    is_defensive = posture_class == "defend" or posture in MARKET_DEFENSIVE_POSTURES
    if is_defensive or (sentiment.get("available") and sentiment.get("factor") == 0):
        return -1
    return 0


def _layer_reason(name: str, health: dict) -> str:
    if name == "intraday":
        return INTRADAY_NEGATIVE[health["intraday"]["verdict"]["verdict"]]
    if name == "flow":
        return "主力连流出"
    if name == "sector":
        return "板块撤退" if _sector_bearish(health["sector"]) else "弱于板块"
    return "大盘防守"


def _red_line(h: dict) -> tuple[str, str] | None:
    price, stop, cost = h.get("price"), h.get("stop"), h.get("cost")
    if price is not None and stop and price <= stop:
        return "clear", "破防守价"
    # 2026-12-08 进化审 Wave 2：补齐 5% 最大亏损价格止损红线（与复盘纪律同口径）
    if price is not None and cost and price <= cost * 0.95 + 1e-9:
        return "clear", "亏损达5%止损线"
    if h.get("logic_status") == "invalid":
        return "clear", "逻辑失效"
    return None


def _discipline_reduce(h: dict) -> str | None:
    price, cost = h.get("price"), h.get("cost")
    days, limit = h.get("holding_days"), h.get("max_holding_days")
    # 「未站上成本」= 现价 ≤ 成本（2026-11-11 对齐 discipline.ts 与服务端 _validate_holding_discipline）
    if days is not None and limit and days >= limit and price is not None and cost and price <= cost:
        return "时间止损"
    if not h.get("stop"):
        return "未设防守价"
    return None


def compute_conclusion(health: dict) -> dict | None:
    """五层载荷 → 结论；非持仓或持仓层缺档 → None。"""
    holding = health.get("holding") or {}
    if not _ok(holding) or not holding.get("held"):
        return None
    votes = {
        "intraday": _vote_intraday(health.get("intraday")),
        "flow": _vote_flow(health.get("flow")),
        "sector": _vote_sector(health.get("sector")),
        "market": _vote_market(health.get("market")),
    }

    def done(verdict: str, reason: str) -> dict:
        return {"verdict": verdict, "label": LABELS[verdict], "reason": reason, "votes": votes}

    red = _red_line(holding)
    if red:
        return done(*red)
    dump = ((health.get("intraday") or {}).get("verdict") or {}).get("verdict") == "dump"
    if dump and votes["sector"] == -1 and votes["market"] == -1:
        return done("clear", "疑似出货·板块大盘共振")
    discipline = _discipline_reduce(holding)
    if discipline:
        return done("reduce", discipline)
    if dump:
        return done("reduce", "疑似出货")
    # 2026-12-14 L2 实盘审计拍板（53条台账复核）：
    # 1. 主力连流出(flow=-1)或疑似诱多(intraday=-1)叠加任一其他负票(≥2层负)直降 reduce；
    # 2. 任一单层为负均降 hold_watch 并列明风险原因，仅四层零负票给绿色 hold（不再粉饰诱多/弱板块）。
    negatives = [name for name in _LAYERS if votes[name] == -1]
    if len(negatives) >= NEGATIVE_LAYERS_REDUCE:
        return done("reduce", _layer_reason(negatives[0], health))
    if (votes["flow"] == -1 or votes["intraday"] == -1) and len(negatives) >= 2:
        return done("reduce", "、".join(_layer_reason(n, health) for n in negatives))
    if sum(1 for v in votes.values() if v is None) >= MISSING_LAYERS_UNKNOWN:
        return done("unknown", "按纪律执行")
    if not negatives:
        return done("hold", "")
    return done("hold_watch", "、".join(_layer_reason(n, health) for n in negatives))


_SIGNAL_LEVELS = {"clear": "down", "reduce": "down", "hold": "up", "hold_watch": "warn", "unknown": "flat"}
_CN_TZ_NAME = "Asia/Shanghai"


def conclusion_signal(conclusion: dict) -> dict:
    """结论 → 行上 chip。key 随结论变（holding:<verdict>），结论翻转即是新提醒键。"""
    verdict = conclusion["verdict"]
    return {"key": f"holding:{verdict}", "label": conclusion["label"], "level": _SIGNAL_LEVELS[verdict],
            "detail": conclusion.get("reason") or ""}


def _now_hhmm() -> str:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    return datetime.now(ZoneInfo(_CN_TZ_NAME)).strftime("%H:%M")


def _held_codes(codes: list[str], conn_factory) -> set[str]:
    """reviews 中每票最新一条为 holding 的代码（2026-12-14 对齐 watch_health._holding_layer 后缀变体）。"""
    if not codes:
        return set()
    from reviews_api import _symbol_variants

    variant_to_code: dict[str, str] = {}
    for code in codes:
        for variant in _symbol_variants(code):
            variant_to_code[variant] = code
    variants = list(variant_to_code)
    conn = conn_factory()
    try:
        marks = ",".join("?" for _ in variants)
        rows = conn.execute(
            f"SELECT symbol, position_status FROM reviews WHERE symbol IN ({marks})"
            " ORDER BY review_date DESC, id DESC",
            variants,
        ).fetchall()
    finally:
        conn.close()
    latest: dict[str, str] = {}
    for sym, status in rows:
        canon = variant_to_code.get(str(sym))
        if canon and canon not in latest:
            latest[canon] = str(status or "")
    return {code for code, status in latest.items() if status == "holding"}


def attach_position_verdicts(stocks: list[dict], payload: dict, conn_factory) -> None:
    """快照编排：只动持仓行——判词 chip 折入结论、前插结论 chip；盘中 14:50 起入台账。"""
    import watch_health

    held = _held_codes([str(r.get("code")) for r in stocks if not r.get("suspended")], conn_factory)
    if not held:
        return
    snapshot = {"today": payload.get("today"), "stocks": stocks}
    entries = []
    for row in stocks:
        code = str(row.get("code"))
        if code not in held:
            continue
        health = watch_health.build_health(code, snapshot=snapshot, conn_factory=conn_factory)
        conclusion = health["conclusion"]
        row["position_verdict"] = conclusion
        if conclusion is None:
            continue
        others = [s for s in row.get("signals") or [] if s.get("key") != "verdict"]
        row["signals"] = [conclusion_signal(conclusion)] + others
        entries.append({"code": code, "name": row.get("name") or "", "price": row.get("price"),
                        "entry_date": (health.get("holding") or {}).get("entry_date") or "",
                        "conclusion": conclusion})
    if payload.get("in_session") and entries:
        record_conclusions(entries, payload["today"], _now_hhmm(), conn_factory)


# ---------------------------------------------------------------- 台账

_LEDGER_SQL = """
CREATE TABLE IF NOT EXISTS position_verdict_ledger (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    date        TEXT NOT NULL,
    code        TEXT NOT NULL,
    name        TEXT DEFAULT '',
    hhmm        TEXT DEFAULT '',
    verdict     TEXT NOT NULL,
    reason      TEXT DEFAULT '',
    price       REAL,
    votes_json  TEXT DEFAULT '{}',
    entry_date  TEXT DEFAULT '',
    t1_ret_net  REAL,
    t3_ret_net  REAL,
    settled     INTEGER DEFAULT 0,
    UNIQUE(date, code)
)
"""


def _ensure_ledger_schema(conn) -> None:
    conn.execute(_LEDGER_SQL)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(position_verdict_ledger)").fetchall()}
    if "entry_date" not in cols:
        conn.execute("ALTER TABLE position_verdict_ledger ADD COLUMN entry_date TEXT DEFAULT ''")
        conn.commit()


def _day_gap(prev_iso: str, cur_iso: str) -> int:
    try:
        return (date.fromisoformat(cur_iso) - date.fromisoformat(prev_iso)).days
    except ValueError:
        return ZOMBIE_CLEAR_MAX_GAP_DAYS + 1


def _dedup_zombie_clears(rows: list[dict]) -> tuple[list[dict], int]:
    """2026-12-14 L2 审计修复：在全量台账行上按 (code, date) 剔除同笔持仓连续僵尸 clear。
    有 entry_date 时按 prev_date >= entry_date 精确判同笔持仓（新开仓即使 ≤15 日亦保留）；
    历史旧行缺 entry_date 时退化为相邻 clear 间隔 ≤15 自然日。返回 (保留行, 其中已结算跳过数)。"""
    ordered = sorted(rows, key=lambda r: (str(r.get("code") or ""), str(r.get("date") or "")))
    kept: list[dict] = []
    skipped_settled = 0
    prev_by_code: dict[str, tuple[str, str]] = {}
    for row in ordered:
        code = str(row.get("code") or "")
        day = str(row.get("date") or "")
        verdict = str(row.get("verdict") or "")
        entry_date = str(row.get("entry_date") or "")
        prev = prev_by_code.get(code)
        is_zombie = False
        if code and verdict == "clear" and prev is not None and prev[1] == "clear":
            if entry_date:
                is_zombie = prev[0] >= entry_date
            else:
                is_zombie = _day_gap(prev[0], day) <= ZOMBIE_CLEAR_MAX_GAP_DAYS
        if is_zombie:
            if row.get("settled") == 1:
                skipped_settled += 1
            prev_by_code[code] = (day, verdict)
            continue
        kept.append(row)
        if code:
            prev_by_code[code] = (day, verdict)
    return kept, skipped_settled


def record_conclusions(entries: list[dict], date_iso: str, hhmm: str, conn_factory) -> int:
    """14:50 起首个快照每票每日一行（INSERT OR IGNORE）；判不了与同笔持仓僵尸续记 clear 不入账。"""
    conn = conn_factory()
    try:
        _ensure_ledger_schema(conn)
        if hhmm < RECORD_FROM_HHMM:
            return 0
        written = 0
        for e in entries:
            c = e["conclusion"]
            if c["verdict"] == "unknown":
                continue
            code = str(e["code"])
            entry_date = str(e.get("entry_date") or "")
            # 2026-12-14 L2 审计：同票上一条已是 clear 且仍属同一持仓（无新 entry_date）不再重复入账
            if c["verdict"] == "clear":
                prev = conn.execute(
                    "SELECT date, verdict FROM position_verdict_ledger"
                    " WHERE code=? AND date<? ORDER BY date DESC LIMIT 1",
                    (code, date_iso),
                ).fetchone()
                if prev is not None and prev[1] == "clear":
                    prev_date = str(prev[0] or "")
                    same_trade = (not entry_date) or (prev_date >= entry_date)
                    if same_trade:
                        continue
            cur = conn.execute(
                "INSERT OR IGNORE INTO position_verdict_ledger"
                " (date, code, name, hhmm, verdict, reason, price, votes_json, entry_date)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (date_iso, code, e.get("name") or "", hhmm, c["verdict"], c.get("reason") or "",
                 e.get("price"), json.dumps(c.get("votes") or {}, ensure_ascii=False), entry_date),
            )
            written += cur.rowcount
        conn.commit()
        return written
    finally:
        conn.close()


def settle_conclusions(conn_factory, bars_fetcher=None, *, trade_dates_after=None, elapsed_through=None) -> dict:
    """T+1 开盘口径：t1=T+1 开→T+1 收，t3=T+1 开→T+3 收，均扣往返成本。
    窗口满 3 日即 settled；目标日停牌留 None 弃计，不顺延。已结算行不再更新。"""
    import eval_engine
    import pull_trap_verdict

    bars_fetcher = bars_fetcher or pull_trap_verdict._default_bars
    conn = conn_factory()
    try:
        _ensure_ledger_schema(conn)
        pending = [dict(r) for r in conn.execute(
            "SELECT id, date, code FROM position_verdict_ledger WHERE settled=0")]
        settled = 0
        for row in pending:
            try:
                bars = bars_fetcher(row["code"], row["date"])
            except Exception:
                logger.warning("position_settle_bars_failed code=%s", row["code"], exc_info=True)
                continue
            kwargs = {}
            if trade_dates_after is not None:
                kwargs["trade_dates_after"] = trade_dates_after(row["date"], SETTLE_DAYS)
            if elapsed_through is not None:
                kwargs["elapsed_through"] = elapsed_through()
            result = eval_engine.evaluate_forward(bars, row["date"], SETTLE_DAYS, baseline="t1_open", **kwargs)
            if result is None or not result.day_returns:
                continue
            rets = result.day_returns

            def net(i):
                return round(rets[i] - ROUND_TRIP_COST_PCT, 2) if len(rets) > i and rets[i] is not None else None

            done = len(rets) >= SETTLE_DAYS
            conn.execute(
                "UPDATE position_verdict_ledger SET t1_ret_net=?, t3_ret_net=?, settled=? WHERE id=? AND settled=0",
                (net(0), net(SETTLE_DAYS - 1), 1 if done else 0, row["id"]),
            )
            settled += int(done)
        conn.commit()
        return {"pending": len(pending), "settled": settled}
    finally:
        conn.close()


def _boot_ci(pairs: list[tuple[str, float]], alpha: float) -> list[float]:
    """按交易日聚类 bootstrap（同日多笔不当独立试验，与 scripts/edge_audit.py 同法）。"""
    import numpy as np

    sums: dict[str, float] = {}
    counts: dict[str, int] = {}
    for day, value in pairs:
        sums[day] = sums.get(day, 0.0) + value
        counts[day] = counts.get(day, 0) + 1
    days = sorted(sums)
    s = np.array([sums[d] for d in days])
    c = np.array([counts[d] for d in days], dtype=float)
    idx = np.random.default_rng(BOOT_SEED).integers(0, len(days), size=(BOOT, len(days)))
    means = s[idx].sum(axis=1) / c[idx].sum(axis=1)
    return [round(float(np.quantile(means, alpha / 2)), 2), round(float(np.quantile(means, 1 - alpha / 2)), 2)]


def conclusion_stats(conn_factory) -> dict:
    """「减/清」组 vs「持有/持有·警惕」组；先在全量行上剔除僵尸 clear 再滤 settled=1；任一组交易日 <MIN_DAYS → 样本不足。"""
    conn = conn_factory()
    try:
        _ensure_ledger_schema(conn)
        all_rows = [dict(r) for r in conn.execute(
            "SELECT date, code, verdict, entry_date, t1_ret_net, t3_ret_net, settled"
            " FROM position_verdict_ledger")]
    finally:
        conn.close()

    deduped, zombie_skipped = _dedup_zombie_clears(all_rows)
    rows = [r for r in deduped if r["settled"] == 1]

    def mean(values):
        return round(sum(values) / len(values), 2) if values else None

    groups = {}
    for name, verdicts in (("exit", EXIT_VERDICTS), ("hold", HOLD_VERDICTS)):
        g = [r for r in rows if r["verdict"] in verdicts]
        groups[name] = {"n": len(g), "days": len({r["date"] for r in g}),
                        "mean_t1_net": mean([r["t1_ret_net"] for r in g if r["t1_ret_net"] is not None]),
                        "mean_t3_net": mean([r["t3_ret_net"] for r in g if r["t3_ret_net"] is not None])}
    enough = all(groups[k]["days"] >= MIN_DAYS for k in groups)
    if enough:
        alpha = 0.05 / len(groups)   # 两组同时检验：Bonferroni
        for name, verdicts in (("exit", EXIT_VERDICTS), ("hold", HOLD_VERDICTS)):
            g = [r for r in rows if r["verdict"] in verdicts]
            for key, col in (("ci_t1", "t1_ret_net"), ("ci_t3", "t3_ret_net")):
                pairs = [(r["date"], r[col]) for r in g if r[col] is not None]
                if len({d for d, _ in pairs}) >= 2:
                    groups[name][key] = _boot_ci(pairs, alpha)
    return {"groups": groups, "min_days": MIN_DAYS, "cost_pct": ROUND_TRIP_COST_PCT,
            "verdict": "已达样本门槛" if enough else "样本不足",
            "zombie_clears_skipped": zombie_skipped}
