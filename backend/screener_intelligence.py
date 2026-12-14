# -*- coding: utf-8 -*-
"""选股跟踪证据层：跨器交叉命中 + 候选证据分层（读取时现算，2026-10-02 拍板）。

三件事（全部读取侧编排，不改任何器的判据与出票）：
1. cross_hits：同票当日被哪些其他现役器选中——器间交互的可见层（单器每日
   入选里可见他器证据，弥补此前只有总览合并层可见的断层）。
2. 器证据卡：准入分级（screener_tiers）× 现行代 T+1 超额战绩 × 信号日行情档
   切片（档位口径复用 regime_stats 的沪深300 四档）。
3. 证据分层：候选按「强证据/正证据/弱证据」分层，红线票降层+风险旗。

预注册口径（防拍脑袋，对齐 regime_stats / screener_tiers 文化）：
- 战绩 = 现行代样本（settled、剔一字、剔「旧规·」「影子·」前缀）的 T+1 超额
  （次日收盘 vs T+1 开盘买入基准扣基准指数）——家族默认「次日走」退出纪律
  （2026-09-16 审计：除 #17 外 T+1 均值普遍好于终局），评估反馈最快。
- 强证据 = A 级器 且 信号档切片 n≥10 且 档内T+1胜率≥50% 且 档内中位超额>0；
  正证据 = 档切片达标（同上阈值）或 全样本 n≥30 且 胜率≥50% 且 中位>0；
  弱证据 = 其余（数字照给，n<30 明示样本不足——标注是信息层，不拦截）。
- 红线票（note 含「红线」标记）：至多弱证据层 + 风险旗——调控红线距离是
  流动性风险（redline_alert 口径），不是胜率信号，不与战绩混算。
- 通用档位失效警示（2026-10-02 拍板，#23 大跌档 27.3%/-1.97 n=33 直接动因）：
  器的当前信号日档切片被结算数据证伪（n≥30 且 T+1 胜率<45% 或 中位<0）→
  该器在该档位自动降弱证据 + chip 带「⚠档位失效」标注。纯信息层降权
  （排序靠后、如实展示），不动任何器的判据与出票；警示含修复前历史样本，
  随结算数据自熄——修复生效后新样本进入、切片战绩好转警示自动消失，
  这本身就是「修复是否有效」的可见验证。
- 多器命中不加分：只作线索展示（9/8 总览口径不变，多器可能共用数据源）。
- 分层只服务观察排序，不构成买卖指令。
"""
from __future__ import annotations

import logging
import time
from contextlib import closing

from db import get_conn

logger = logging.getLogger(__name__)

REGIME_FLOOR = 10    # 档切片最低样本（低于它档切片不参与分层，只展示）
ALL_FLOOR = 30       # 全样本预注册纪律线（对齐 regime_stats.SAMPLE_FLOOR）
WIN_FLOOR = 50.0     # 胜率线（%）
# 档位失效线（2026-10-02 复盘口径，T+1）：n≥30 且（胜率<45% 或 中位<0）视为
# 该档切片被证伪。样本不足不冒充失效（n<30 不判定）；警示随结算自熄——无手动开关。
FAILURE_N_FLOOR = 30
FAILURE_WIN_FLOOR = 45.0  # 证伪胜率线（%），与复盘失效线一致
REDLINE_MARK = "红线"  # 与 redline_alert._BADGE_MARK 同词

STRENGTH_RANK = {"strong": 0, "positive": 1, "weak": 2}
STRENGTH_LABEL = {"strong": "强证据", "positive": "正证据", "weak": "弱证据"}

# 证据缓存（进程内 TTL）：证据随结算每日更新，落库快照会过时（regime_stats
# 同款约束）；总览/票面同请求内逐器复用靠调用方传入的 memo dict。
_evidence_cache: dict[int, tuple[float, dict]] = {}
_EVIDENCE_TTL_SECONDS = 600.0


def _median(values: list[float]) -> float:
    ys = sorted(values)
    n = len(ys)
    return ys[(n - 1) // 2] if n % 2 else (ys[n // 2 - 1] + ys[n // 2]) / 2


def _stats_of(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "win": None, "med": None}
    return {
        "n": len(values),
        "win": round(sum(1 for v in values if v > 0) / len(values) * 100, 0),
        "med": round(_median(values), 2),
    }


def strength_of(tier: str, all_stats: dict, regime_stats: dict | None) -> str:
    """纯函数：器证据 → 强/正/弱（红线降层在调用方做，见 item_strength）。"""
    regime_ok = bool(
        regime_stats
        and regime_stats.get("n", 0) >= REGIME_FLOOR
        and (regime_stats.get("win") or 0) >= WIN_FLOOR
        and (regime_stats.get("med") or 0) > 0
    )
    all_ok = bool(
        all_stats.get("n", 0) >= ALL_FLOOR
        and (all_stats.get("win") or 0) >= WIN_FLOOR
        and (all_stats.get("med") or 0) > 0
    )
    if tier == "A" and regime_ok:
        return "strong"
    if regime_ok or all_ok:
        return "positive"
    return "weak"


def regime_failure(regime: dict | None) -> tuple[bool, str]:
    """纯函数：档切片失效判定（T+1 口径，2026-10-02 复盘失效线）。

    n≥FAILURE_N_FLOOR 且（win<FAILURE_WIN_FLOOR 或 med<0）→ (True, 警示文本)；
    档缺失/样本<30 → (False, "")——无数据无结论，不冒充失效也不隐瞒数字
    （与 SAMPLE_FLOOR 哲学一致）。警示基于已结算历史（含修复前样本），随结算
    数据自熄：修复生效后新样本进入、切片战绩好转警示自动消失。仅信息层降权，
    不构成买卖指令。
    """
    if not regime:
        return False, ""
    n = int(regime.get("n") or 0)
    if n < FAILURE_N_FLOOR:
        return False, ""
    win = regime.get("win")
    med = regime.get("med")
    # 字段残缺（win/med 任一缺失）：无数据无结论，不判定（evidence_for 路径
    # _stats_of 在 n≥30 时必全；此守卫防外源字典触发下方格式化 TypeError）
    if win is None or med is None:
        return False, ""
    if win < FAILURE_WIN_FLOOR or med < 0:
        return True, f"⚠档位失效 n={n} 胜{win:.0f}% 中位{med:+.1f}"
    return False, ""


def item_strength(strengths: list[str], redline: bool) -> str:
    """候选级分层 = 各策略最优；红线票至多弱证据（流动性风险优先于战绩）。"""
    if not strengths:
        return "weak"
    best = min(strengths, key=lambda s: STRENGTH_RANK.get(s, 2))
    if redline:
        return "weak"
    return best


def note_has_redline(note: str | None) -> bool:
    return REDLINE_MARK in str(note or "")


def screener_t1_stats(conn, screener_id: int) -> dict:
    """该器现行代 T+1 超额战绩：{all:{n,win,med}, regimes:{档:{n,win,med}}}。

    2026-12-08 进化审 Wave 3：存在 scan_batches 表时仅计 sample_kind='live'
    （剔除 rebuilt 回填污染），并与 screener_metrics.in_scope 保持单源一致。
    """
    import regime_stats
    from screener_metrics import has_scan_batches_table, in_scope

    use_batches = has_scan_batches_table(conn)
    if use_batches:
        rows = conn.execute(
            """SELECT p.pick_date, p.next_day_excess_pct, p.settled, p.unbuyable, p.note,
                      COALESCE(b.sample_kind, 'none') AS sample_kind
               FROM screener_picks p
               LEFT JOIN scan_batches b
                 ON b.screener_id = p.screener_id AND b.pick_date = p.pick_date
               WHERE p.screener_id=?""",
            (screener_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            """SELECT pick_date, next_day_excess_pct, settled, unbuyable, note
               FROM screener_picks WHERE screener_id=?""",
            (screener_id,),
        ).fetchall()
    bench = regime_stats._load_bench()
    all_values: list[float] = []
    buckets: dict[str, list[float]] = {}
    for row in rows:
        if not in_scope(row, require_live=use_batches):
            continue
        value = row["next_day_excess_pct"]
        if value is None:
            continue
        value = float(value)
        all_values.append(value)
        tag = regime_stats.regime_of_pct(bench.get(str(row["pick_date"])))
        if tag is not None:
            buckets.setdefault(tag, []).append(value)
    return {"all": _stats_of(all_values), "regimes": {t: _stats_of(v) for t, v in buckets.items()}}


def evidence_for(conn, screener_id: int, date_iso: str, memo: dict | None = None) -> dict:
    """器证据卡（含信号日档位切片）。memo：同请求内逐器复用 {sid: 卡}。"""
    if memo is not None and screener_id in memo:
        return memo[screener_id]
    import regime_stats
    import screener_tiers

    now = time.monotonic()
    cached = _evidence_cache.get(int(screener_id))
    if cached and now - cached[0] < _EVIDENCE_TTL_SECONDS:
        card = dict(cached[1])
    else:
        stats = screener_t1_stats(conn, screener_id)
        card = {"all": stats["all"], "regimes": stats["regimes"]}
        _evidence_cache[int(screener_id)] = (now, card)
        card = dict(card)
    tier = screener_tiers.tier_of(screener_id)
    tag, _pct = regime_stats.regime_of_date(str(date_iso or ""))
    regime = card["regimes"].get(tag) if tag else None
    strength = strength_of(tier, card["all"], regime)
    # 档位失效覆盖（2026-10-02）：信号日档切片被结算证伪 → 无论全样本多好
    # 都降弱证据 + chip 警示；随结算数据自熄（见 regime_failure docstring）
    fail, fail_text = regime_failure(regime)
    if fail:
        strength = "weak"
    chip = evidence_chip(tier, screener_tiers.TIER_LABELS.get(tier, "观察"), tag, regime, card["all"])
    if fail:
        chip = f"{chip} · {fail_text}"
    out = {
        "tier": tier,
        "tier_label": screener_tiers.TIER_LABELS.get(tier, "观察"),
        "strength": strength,
        "strength_label": STRENGTH_LABEL[strength],
        "regime_tag": tag,
        "regime": regime,
        "all": card["all"],
        "chip": chip,
        "regime_failure": fail,
        # T+1 口径显式标注（2026-10-17 Phase 1-C）：与盘面路由 T+2 终局口径的
        # 分裂是待拍板的设计不一致，本轮只标注不统一
        "exit_basis": "t1",
    }
    if memo is not None:
        memo[screener_id] = out
    return out


def evidence_chip(tier: str, tier_label: str, regime_tag: str | None,
                  regime: dict | None, all_stats: dict) -> str:
    """纯函数：证据 chip 文案——档切片优先（n≥1 即给数字），全样本兜底。"""
    del tier  # 文案里用 tier_label（现役/观察），字母留给结构化字段
    if regime and regime.get("n"):
        text = (f"{tier_label}·{regime_tag}档 n={regime['n']} "
                f"胜{regime['win']:.0f}% 中位{regime['med']:+.1f}")
        if regime["n"] < REGIME_FLOOR:
            text += "（档样本不足）"
        return text
    if all_stats.get("n"):
        text = (f"{tier_label}·全样本 n={all_stats['n']} "
                f"胜{all_stats['win']:.0f}% 中位{all_stats['med']:+.1f}")
        if all_stats["n"] < ALL_FLOOR:
            text += "（样本不足）"
        return text
    return f"{tier_label}·暂无已结算样本"


def cross_hits_map(conn, date_iso: str) -> dict[str, list[dict]]:
    """当日同票跨器命中：{symbol: [{screener_id,name,tier,shadow}]}（现役器）。

    影子票保留可见（防守段证据仍在积累），带 shadow 标由前端弱化展示；
    总览合并层既有 SQL 已排除影子，本映射供单器票行交叉 chip 用。
    """
    import screener_tiers

    rows = conn.execute(
        """SELECT p.screener_id, p.symbol, p.note, s.name AS screener_name
           FROM screener_picks p JOIN screeners s ON s.id=p.screener_id
           WHERE p.pick_date=? AND s.archived=0
           ORDER BY s.sort_order, p.id""",
        (str(date_iso),),
    ).fetchall()
    out: dict[str, list[dict]] = {}
    for r in rows:
        out.setdefault(str(r["symbol"]), []).append({
            "screener_id": int(r["screener_id"]),
            "name": str(r["screener_name"] or ""),
            "tier": screener_tiers.tier_of(int(r["screener_id"])),
            "shadow": str(r["note"] or "").startswith("影子·"),
        })
    return out


def annotate_overview_items(conn, date_iso: str, items: list[dict]) -> list[dict]:
    """总览候选项就地附证据（tier/分层/chip）并返回新列表。

    items 为 today_overview 已合并的结构（strategies 内含 note）。多器命中
    不加分：分层取各策略最优，策略数只作排序次键（线索）。
    """
    memo: dict[int, dict] = {}
    for item in items:
        strengths: list[str] = []
        redline = False
        for st in item.get("strategies", []):
            ev = evidence_for(conn, int(st["screener_id"]), date_iso, memo)
            st["tier"] = ev["tier"]
            st["tier_label"] = ev["tier_label"]
            st["evidence"] = {
                "strength": ev["strength"],
                "strength_label": ev["strength_label"],
                "chip": ev["chip"],
                "regime_tag": ev["regime_tag"],
                "n_regime": (ev["regime"] or {}).get("n", 0),
                "win_regime": (ev["regime"] or {}).get("win"),
                "med_regime": (ev["regime"] or {}).get("med"),
                "n_all": ev["all"].get("n", 0),
                "win_all": ev["all"].get("win"),
                "med_all": ev["all"].get("med"),
            }
            strengths.append(ev["strength"])
            if note_has_redline(st.get("note")):
                st["redline"] = True
                redline = True
        item["redline"] = redline
        item["evidence_tier"] = item_strength(strengths, redline)
        note_parts = [STRENGTH_LABEL[item["evidence_tier"]]]
        # 红线降层时仍展示降层前的最优器证据（说明为什么它本来排得高）
        raw_best_rank = min(STRENGTH_RANK.get(s, 2) for s in strengths) if strengths else 2
        raw_best = [st for st in item.get("strategies", [])
                    if STRENGTH_RANK.get(st.get("evidence", {}).get("strength", "weak"), 2) == raw_best_rank]
        if raw_best:
            note_parts.append(raw_best[0]["evidence"]["chip"])
        if redline:
            note_parts.append("红线风险降层")
        item["evidence_note"] = " · ".join(note_parts)
    return items


def attach_cross_hits(conn, picks: list[dict], self_screener_id: int,
                      max_hits: int = 4) -> None:
    """单器 picks 列表就地附 cross_hits（排除本器；同日其他现役器命中）。"""
    by_date: dict[str, list[dict]] = {}
    for p in picks:
        by_date.setdefault(str(p.get("pick_date")), []).append(p)
    for date_iso, group in by_date.items():
        hits = cross_hits_map(conn, date_iso)
        for p in group:
            others = [h for h in hits.get(str(p.get("symbol")), [])
                      if h["screener_id"] != self_screener_id]
            p["cross_hits"] = others[:max_hits]
            p["cross_hit_count"] = len(others)
            p["redline"] = note_has_redline(p.get("note"))


__all__ = [
    "cross_hits_map", "evidence_for", "evidence_chip", "strength_of",
    "regime_failure", "item_strength", "screener_t1_stats",
    "annotate_overview_items", "attach_cross_hits", "note_has_redline",
    "STRENGTH_LABEL",
]
