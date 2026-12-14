"""盘面路由器（2026-10-17 用户提议 × 小土堆语料产品化）。

口径来源：小土堆「行情匹配战法，不再乱做硬做：行情强势侧重接力，震荡
退潮侧重低点埋伏，不同行情匹配对应的战法」——同一选股器在不同市场
姿态下战绩天差地别（2026-10-17 实测：#17 头牌 trial 超额 +0.6% vs
defend -0.8%；#19 一进二 defend +1.6% 反而强于 trial——冰点首板质量高，
印证偶特慢慢转折窗口逻辑）。

规则 v1（数据驱动标签，阈值固化）：
- 分桶 = 器 × 出票日 posture_class（market_pulse_history），剔 void/
  未结算/旧规·/影子·/一字（样本资格单源 screener_metrics.in_scope）；
- 均超额 ≥ +0.5% 且 n ≥ 20 → 该姿态下「推荐」；
- 均超额 ≤ -0.5% 且 n ≥ 20 → 该姿态下「歇菜」；
- 其余 → 中性；n < 20 → 攒样本（不表态）；
- 今日路由 = 今日 posture 下各器标签分组；v1 只提示不拦截出票
  （路由标签先跑一轮验证，v2 再做出票闸——分层降风险）。

淘汰三器（2026-10-17 联审 PASS，预注册纪律执行）：#8 点火·超跌首板
（54 票双姿态全负）、#2 板块·右侧异动（23 票双负）、#25 蓄势·地量启动
（10 票 10% 胜率）——archived=1 经 is_screener_retired 守卫全链停扫。
"""
from __future__ import annotations

import logging
from collections import defaultdict
from contextlib import closing

from fastapi import APIRouter, Query

from db import get_conn

logger = logging.getLogger(__name__)

router = APIRouter()

EXCESS_RECOMMEND = 0.5   # 均超额 ≥ +0.5% → 推荐
EXCESS_REST = -0.5       # 均超额 ≤ -0.5% → 歇菜
MIN_BUCKET_N = 20        # 分桶样本笔数门槛（不足=攒样本不表态）
MIN_BUCKET_DAYS = 10     # 2026-12-08 进化审 Wave 3：分桶最低交易日数（防单日/数日极端爆发误判推荐）
POSTURE_LABELS = {"attack": "进攻", "trial": "试错", "defend": "防守"}


def compute_regime_labels(*, min_days: int = MIN_BUCKET_DAYS) -> dict:
    """全器 × 姿态分桶 → 标签表。返回 {screener_id: {name, buckets: {posture: {n, days, avg_exc, label}}}}。

    样本资格单源（2026-10-17 Phase 1-C + 2026-12-08 Wave 3）：
    - 收敛到 screener_metrics.in_scope，仅保留 archived=0 活跃器宇宙；
    - 存在 scan_batches 表时仅认 sample_kind='live'（剔除 rebuilt 历史回填混入）；
    - 同时要求 n ≥ MIN_BUCKET_N 且去重交易日 days ≥ min_days 才表态，否则归 collecting。
    """
    from screener_metrics import has_scan_batches_table, in_scope

    with closing(get_conn()) as conn:
        posts = {r[0]: (r[1] or "") for r in conn.execute(
            "SELECT trade_date, posture_class FROM market_pulse_history")}
        use_batches = has_scan_batches_table(conn)
        if use_batches:
            rows = conn.execute(
                """
                SELECT s.id, s.name, p.pick_date, p.end_excess_pct,
                       p.settled, p.unbuyable, p.note,
                       COALESCE(b.sample_kind, 'none') AS sample_kind
                FROM screeners s
                JOIN screener_picks p ON p.screener_id = s.id
                LEFT JOIN scan_batches b
                  ON b.screener_id = p.screener_id AND b.pick_date = p.pick_date
                WHERE s.archived = 0
                """
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT s.id, s.name, p.pick_date, p.end_excess_pct,
                       p.settled, p.unbuyable, p.note
                FROM screeners s JOIN screener_picks p ON p.screener_id = s.id
                WHERE s.archived = 0
                """
            ).fetchall()
    buckets: dict[int, dict[str, list[tuple[str, float]]]] = defaultdict(lambda: defaultdict(list))
    names: dict[int, str] = {}
    for r in rows:
        sid, name = r["id"], r["name"]
        if not in_scope(r, require_live=use_batches):
            continue
        exc = r["end_excess_pct"]
        names[sid] = name
        posture = posts.get(r["pick_date"], "")
        if posture and exc is not None:
            buckets[sid][posture].append((str(r["pick_date"]), float(exc)))
    out: dict[int, dict] = {}
    for sid, name in names.items():
        per_posture = {}
        for posture, pairs in buckets[sid].items():
            values = [v for _, v in pairs]
            n = len(values)
            days = len({d for d, _ in pairs})
            avg = round(sum(values) / n, 2)
            if n < MIN_BUCKET_N or days < min_days:
                label = "collecting"
            elif avg >= EXCESS_RECOMMEND:
                label = "recommend"
            elif avg <= EXCESS_REST:
                label = "rest"
            else:
                label = "neutral"
            per_posture[posture] = {
                "n": n, "days": days, "avg_excess": avg, "label": label,
                "label_text": {"recommend": "推荐", "rest": "歇菜",
                               "neutral": "中性", "collecting": "攒样本"}[label],
            }
        out[sid] = {"id": sid, "name": name, "buckets": per_posture}
    return out


def get_pulse_for_date(date_iso: str, *, exact: bool = True) -> tuple[str, str]:
    """轻量读取指定日期的 (posture_class, phase)，不重算全库选股器战绩。

    2026-12-08 Wave 3：供 screener_base 分轨守卫高频调用（<0.2ms）；exact=True 时
    当日未落库直接返回 ("", "")，绝不静默借用前日姿态污染分轨。"""
    with closing(get_conn()) as conn:
        if exact:
            row = conn.execute(
                "SELECT posture_class, phase FROM market_pulse_history "
                "WHERE trade_date = ? LIMIT 1",
                (date_iso,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT posture_class, phase FROM market_pulse_history "
                "WHERE trade_date <= ? ORDER BY trade_date DESC LIMIT 1",
                (date_iso,),
            ).fetchone()
    if not row:
        return "", ""
    return str(row[0] or ""), str(row[1] or "")


def get_today_route(date_iso: str | None = None, *, exact: bool = False) -> dict:
    """今日盘面 → 各器路由分组（推荐/歇菜/中性/攒样本）。

    exact=True（2026-12-08 Wave 3）：严格查 trade_date = date_iso，当日未落库直接
    返回 status='unavailable'，绝不静默借用前一日姿态污染分轨（修复 #19 8 日全错轨）。
    """
    with closing(get_conn()) as conn:
        if date_iso and exact:
            row = conn.execute(
                "SELECT trade_date, posture_class, phase FROM market_pulse_history "
                "WHERE trade_date = ? LIMIT 1",
                (date_iso,),
            ).fetchone()
        elif date_iso:
            row = conn.execute(
                "SELECT trade_date, posture_class, phase FROM market_pulse_history "
                "WHERE trade_date <= ? ORDER BY trade_date DESC LIMIT 1",
                (date_iso,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT trade_date, posture_class, phase FROM market_pulse_history "
                "ORDER BY trade_date DESC LIMIT 1",
            ).fetchone()
        # 零票活跃器（如刚上线的新器）也进路由体系：归攒样本组不打标签
        zero_rows = conn.execute(
            "SELECT id, name FROM screeners WHERE archived=0 ORDER BY sort_order, id"
        ).fetchall()
    if not row:
        return {"status": "unavailable", "reason": "pulse_history_empty"}
    trade_date, posture, phase = row[0], row[1] or "", row[2] or ""

    labels = compute_regime_labels()
    seen_ids = set(labels)
    for sid, name in zero_rows:
        if sid not in seen_ids:
            labels[sid] = {"id": sid, "name": name, "buckets": {}}

    recommend, rest, neutral, collecting = [], [], [], []
    for sid, info in sorted(labels.items(), key=lambda kv: kv[0]):
        bucket = info["buckets"].get(posture)
        entry = {"id": sid, "name": info["name"],
                 "n": bucket["n"] if bucket else 0,
                 "days": bucket.get("days", 0) if bucket else 0,
                 "avg_excess": bucket["avg_excess"] if bucket else None}
        if not bucket:
            collecting.append(entry)  # 今日姿态下零样本
        elif bucket["label"] == "recommend":
            recommend.append(entry)
        elif bucket["label"] == "rest":
            rest.append(entry)
        elif bucket["label"] == "collecting":
            collecting.append(entry)
        else:
            neutral.append(entry)
    return {
        "status": "ok",
        "trade_date": trade_date,
        "posture": posture,
        "posture_label": POSTURE_LABELS.get(posture, posture or "未标注"),
        "phase": phase,
        "exit_basis": "end",  # T+2 终局口径（与证据卡 T+1 双口径分裂待拍板，先显式标注）
        "recommend": recommend,
        "rest": rest,
        "neutral": neutral,
        "collecting": collecting,
        "rule": {
            "excess_recommend_min": EXCESS_RECOMMEND,
            "excess_rest_max": EXCESS_REST,
            "min_bucket_n": MIN_BUCKET_N,
            "min_bucket_days": MIN_BUCKET_DAYS,
            "mode": "v1-提示不拦截",
        },
    }


@router.get("/regime-route")
def regime_route_endpoint(date: str = Query(None, description="YYYY-MM-DD，默认最新交易日")):
    """盘面路由：今日市场姿态 → 各选股器 推荐/歇菜 分组（v1 只提示）。"""
    try:
        return get_today_route(date)
    except Exception:
        logger.exception("盘面路由读取失败")
        return {"status": "degraded", "reason": "internal_error",
                "recommend": [], "rest": [], "neutral": [], "collecting": []}
