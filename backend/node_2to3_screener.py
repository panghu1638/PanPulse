"""节点·2进3攻击窗选股器（#27，2026-10-17 淘股吧蒸馏落地）。

口径来源：
- 战神只做龙头：「接力基本卡在2进3，不超过3板，专在低位捕龙，把一招
  2进3练到肌肉记忆」；
- 偶特慢慢 43 日统计：真正的龙头辨识度大多在 1进2、2进3 阶段完成确认；
- 空空龙国庆长文量价质量标准：换手 5%~15% 健康（>20% 爆量抛压过重）、
  开板次数少=封板质量高。

规则：
- 候选 = 当日 up 池 streak==2 票（今日封2板，明日攻击 3 板=2进3 窗口）；
- 情绪门控与 #18/#19 同口径（涨停≥40家 或 最高板≥4）；
- 质量：换手 5%~20%、开板 ≤2 次、同题材聚集 ≥2 家；
- 剔 ST/科创/北交所/创业板20cm（家族口径一致）；
- 一字开盘弃（首封≤09:25）不计战绩铁律同家族。
评估：T+1 开盘买入持有 2 天，沪深300 超额口径；预注册 n≥30 后裁决。
"""
from __future__ import annotations

import logging
from contextlib import closing

import tushare_client as tc
from db import get_conn
from limit_ladder_screener import _cluster_counts, _theme_of
from limit_pool_details import load_pool, sync_archive_day
from screener_base import (
    GATE_MIN_POOL,
    GATE_MIN_TOP_STREAK,
    ScanDataUnavailable,
    compact_to_iso,
    count_picks,
    ensure_screener,
    evaluate_in_progress,
    is_stock_excluded,
    replace_today_picks,
    sentiment_gate_rule,
)

logger = logging.getLogger(__name__)

SCREENER_NAME = "节点·2进3攻击窗"
HOLD_DAYS = 2
TARGET_PCT = 10.0
BENCHMARK = "000300.SH"
MAX_DAILY_PICKS = 8
TURNOVER_LO = 5.0
TURNOVER_HI = 20.0
MAX_OPEN_COUNT = 2
MIN_THEME_CLUSTER = 2


def select_2to3_nodes(pool: list[dict], max_picks: int = MAX_DAILY_PICKS) -> dict:
    """纯函数：当日 2 板票 → 2进3 攻击窗候选（单测入口）。"""
    if not pool:
        return {"gate": {"pool_size": 0, "top_streak": 0, "ok": False,
                         "reason": "涨停池为空"}, "picks": []}
    top_streak = max(int(s.get("streak") or 1) for s in pool)
    pool_size = len(pool)
    gate_ok = sentiment_gate_rule(pool_size, top_streak,
                                  min_pool=GATE_MIN_POOL,
                                  min_top_streak=GATE_MIN_TOP_STREAK)
    gate = {"pool_size": pool_size, "top_streak": top_streak, "ok": gate_ok,
            "reason": "" if gate_ok else
            f"冰点/退潮：涨停{pool_size}<40家且最高{top_streak}板<4，不出票"}
    clusters = _cluster_counts(pool)
    picks = []
    reject_reasons: dict[str, int] = {}

    def _reject(reason: str) -> None:
        reject_reasons[reason] = reject_reasons.get(reason, 0) + 1

    if gate_ok:
        for s in pool:
            symbol = str(s.get("symbol") or "")
            name = str(s.get("name") or "")
            if int(s.get("streak") or 1) != 2:
                continue  # 非 2 板候选不计死因（非本器目标）
            if is_stock_excluded(symbol, name):
                _reject("ST/北交")
                continue
            if symbol.startswith(("30", "68")):
                _reject("创业/科创")  # 创业板20cm/科创 整板不选（家族口径）
                continue
            first_time = str(s.get("first_limit_time") or "")
            if not first_time or first_time <= "09:25":
                _reject("一字/无首封")  # 一字开盘弃
                continue
            if int(s.get("open_count") or 0) > MAX_OPEN_COUNT:
                _reject(f"开板>{MAX_OPEN_COUNT}")
                continue
            turnover = float(s.get("turnover_pct") or 0)
            if not (TURNOVER_LO <= turnover <= TURNOVER_HI):
                _reject(f"换手带外[{TURNOVER_LO:g}~{TURNOVER_HI:g}]")
                continue
            theme = _theme_of(s)
            if clusters.get(theme, 0) < MIN_THEME_CLUSTER:
                _reject(f"题材聚集<{MIN_THEME_CLUSTER}")
                continue
            float_mv = float(s.get("float_mv_yi") or 0)
            seal_ratio = (float(s.get("sealed_amount_yi") or 0) / float_mv
                          if float_mv else 0)
            picks.append({
                "symbol": symbol, "name": name, "theme": theme,
                "cluster": clusters.get(theme, 0),
                "turnover": round(turnover, 1),
                "open_count": int(s.get("open_count") or 0),
                "first_time": first_time,
                "seal_ratio": round(seal_ratio, 3),
                "price": s.get("price"),
            })
        picks.sort(key=lambda p: (-p["cluster"], -p["seal_ratio"]))
        picks = picks[:max_picks]
    return {"gate": gate, "picks": picks,
            "reject_reasons": reject_reasons,
            "candidates": sum(reject_reasons.values()) + len(picks)}


def _load_up_pool(td_iso: str) -> list[dict]:
    pool = load_pool(td_iso, "up")
    if pool is not None:
        return pool
    sync_archive_day(td_iso.replace("-", ""))
    pool = load_pool(td_iso, "up")
    if pool is None:
        raise ScanDataUnavailable(f"涨停池缺失：{td_iso}")
    return pool


def sync_2to3_node_today(trade_date_compact: str | None = None) -> dict:
    td = trade_date_compact or tc.resolve_trade_date(None, force=True)
    td_iso = compact_to_iso(td)
    sid = ensure_screener(
        SCREENER_NAME,
        "节点·2进3攻击窗(10-17淘股吧蒸馏:战神'接力卡在2进3专低位捕龙'+偶特慢慢"
        "'龙头辨识在1进2/2进3完成'+空空龙量价标准)：当日2板票+情绪门控(涨停≥40或"
        "高度≥4)+换手5%~20%+开板≤2+题材聚集≥2，明日攻击3板；剔ST/科创/北交/创业"
        "20cm，一字开盘弃；T+1开盘买持有2天沪深300超额；预注册n≥30裁决",
        hold_days=HOLD_DAYS, target_pct=TARGET_PCT, benchmark=BENCHMARK,
        sort_order=27,
    )
    pool = _load_up_pool(td_iso)
    scan = select_2to3_nodes(pool)
    picks = scan["picks"]

    with closing(get_conn()) as conn:
        replace_today_picks(
            sid, td_iso, picks,
            lambda p: (
                p["symbol"], p["name"], p["price"], td_iso,
                (f"2进3窗·{p['theme']}聚集{p['cluster']}家·{p['first_time']}封"
                 f"·换手{p['turnover']}%·开板{p['open_count']}次·封单比{p['seal_ratio']}"),
                p["theme"], "2进3攻击窗",
            ),
            conn,
        )
        evaluate_in_progress(sid, HOLD_DAYS, td_iso, BENCHMARK, conn, "node_2to3")
        total = count_picks(sid, conn)

    logger.info("node_2to3_synced date=%s gate=%s added=%s total=%s"
                "%s", td_iso, scan["gate"]["ok"], len(picks), total,
                (f" candidates={scan['candidates']}"
                 f" rejected={scan['reject_reasons']}"
                 if scan.get("candidates") else ""))
    return {"date": td_iso, "screener_id": sid, "gate": scan["gate"],
            "added": len(picks), "total": total, "new_picks": picks}
