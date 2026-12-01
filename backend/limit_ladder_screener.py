"""接力·连板晋级选股器：涨停池梯队全景 + 低位健康晋级票（2026-08-28 立项）。

口径（7~8月 43 个交易日 3487 条涨停记录 + 57 只 4 板股实证，全部门槛可溯源）：
- 数据：market_limit_pool_details 当日 up 池收盘终态（缺档自动补拉东财池），
  streak/换手/开板数/首封时间/流通市值直接取自存档 payload；
- 情绪门控（判段自动化第一步）：当日涨停 ≥40 家（宽度回暖）或最高板 ≥4
  （有高度标杆）才出票——冰点/退潮期零出票（8-19 冰点 38 家、晋级率 4% 实证）；
- 候选只做低位：streak ∈ {1,2}。3 板以上不接力——4 板+样本里支线 4 板顶、
  断板多在 3→4 板触发，追 3 板=接刀；20cm 创业板无 4 板先例，整板剔除；
- 健康晋级（断板信号反选）：末板开板 ≤2 次 且 换手 <15%（断板组末板换手
  全部 ≥18% 或开板 ≥5 次；晋级组全部 ≤13.5%/≤2 次，楚天龙 8-27 开 19 次次日断）；
- 冷门启动基因：首板换手 ≤15%（冷门点火画像 2~8%，滤掉誉衡式 23% 天量首板）、
  流通市值 ≤80亿（金螳螂 116 亿 4 板日成交 27.8 亿资金接不动）、
  首封 ≤10:30（早盘板硬，盘中板多为分歧）；
- 主线聚集：同题材（concept 缺失回退 industry）当日涨停 ≥2 家才入选——
  主线出高度、孤板是支线一日游（澳洋/天洋 4 板顶实证）；
- 排序：题材聚集家数 → 板数 → 封单/流通市值比（封板硬度），取前 8；
- 铁律落 note：T+1 一字开盘弃（买不进）；任何票末板换手 >20% 或开板 ≥5 次
  次日不接力（断板预警，梯队全景里标 ⚠）。
评估：与其他器统一——T+1 开盘买入持有 2 天（T+2 家族口径），沪深300 超额口径自动结算。
"""
from __future__ import annotations

import logging
from contextlib import closing

from db import get_conn
from limit_pool_details import load_pool, sync_archive_day
from screener_base import (
    ScanDataUnavailable,
    GATE_MIN_POOL,
    GATE_MIN_TOP_STREAK,
    compact_to_iso,
    count_picks,
    ensure_screener,
    is_screener_retired,
    evaluate_in_progress,
    is_stock_excluded,
    replace_today_picks,
)

logger = logging.getLogger(__name__)

SCREENER_NAME = "接力·连板晋级"
# 持有期2天：2026-09-06 全部选股器 T+3→T+2（用户拍板：短线时效）；
# 已结算历史按 T+3 口径保留（证据链），不回改。
HOLD_DAYS = 2
TARGET_PCT = 10.0
BENCHMARK = "000300.SH"

MAX_DAILY_PICKS = 8
MIN_POOL_FOR_ENTRY = GATE_MIN_POOL      # 宽度门：当日涨停 ≥40 家（共享口径）
MIN_TOP_STREAK = GATE_MIN_TOP_STREAK    # 高度门：或全市场最高板 ≥4（有标杆）
CAND_STREAKS = (1, 2)        # 只做首板/二板
MAX_OPEN_COUNT = 2           # 末板开板 ≤2 次
MAX_TURNOVER = 15.0          # 末板换手 <15%（断板警戒线以下）
MAX_FIRST_TURNOVER = 15.0    # 首板冷门基因：换手 ≤15%
MAX_FLOAT_MV = 80.0          # 流通市值 ≤80亿
MAX_FIRST_LIMIT_TIME = "10:30"  # 早盘封板
MIN_THEME_CLUSTER = 2        # 同题材当日涨停 ≥2 家
WARN_TURNOVER = 20.0         # 断板预警：换手 >20%
WARN_OPEN_COUNT = 5          # 断板预警：开板 ≥5 次


# ---------------- 纯规则（单测入口） ----------------

def _theme_of(s: dict) -> str:
    """题材标签：concept 优先，但伞/属性概念不算线（2026-09-03 全局清查：
    池子 concept 字段是东财自己标的，乡村振兴/央企国企改革这类政策伞聚 16
    家也不构成一条线）——伞概念回退行业。"""
    import concept_overlay

    concept = str(s.get("concept") or "")
    if concept and not concept_overlay.is_umbrella_concept(concept):
        return concept
    return str(s.get("industry") or "")


def _cluster_counts(pool: list[dict]) -> dict[str, int]:
    """同题材聚集家数：concept 缺失或为伞/属性回退 industry。"""
    counts: dict[str, int] = {}
    for s in pool:
        theme = _theme_of(s)
        if theme:
            counts[theme] = counts.get(theme, 0) + 1
    return counts


def _health_flags(s: dict) -> list[str]:
    """断板预警标记（梯队全景展示用；候选直接被健康线过滤）。"""
    flags = []
    turnover = s.get("turnover_pct") or 0
    opens = s.get("open_count") or 0
    if turnover > WARN_TURNOVER:
        flags.append(f"换手{turnover:.0f}%>20%")
    if opens >= WARN_OPEN_COUNT:
        flags.append(f"开板{opens}次")
    return flags


def select_ladder_picks(pool: list[dict], max_picks: int = MAX_DAILY_PICKS) -> dict:
    """pool=[当日 up 池 payload 列表]。返回 {gate, ladder, picks}。

    gate 不满足时 picks 为空并给出 reason；ladder 始终输出（streak≥2 全景+预警）。
    """
    if not pool:
        return {"gate": {"pool_size": 0, "top_streak": 0, "ok": False,
                         "reason": "涨停池为空"},
                "ladder": [], "picks": []}

    top_streak = max(int(s.get("streak") or 1) for s in pool)
    pool_size = len(pool)
    gate_ok = pool_size >= MIN_POOL_FOR_ENTRY or top_streak >= MIN_TOP_STREAK
    gate = {
        "pool_size": pool_size, "top_streak": top_streak, "ok": gate_ok,
        "reason": "" if gate_ok else
        f"冰点/退潮：涨停{pool_size}<40家且最高{top_streak}板<4，不出票",
    }

    ladder = []
    for s in sorted(pool, key=lambda x: (-(x.get("streak") or 1),
                                         -(x.get("amount_yi") or 0))):
        streak = int(s.get("streak") or 1)
        if streak < 2:
            continue
        flags = _health_flags(s)
        ladder.append({
            "symbol": s.get("symbol"), "name": s.get("name"),
            "streak": streak, "theme": _theme_of(s),
            "turnover": round(s.get("turnover_pct") or 0, 1),
            "open_count": s.get("open_count") or 0,
            "warn": "⚠" + "+".join(flags) if flags else "",
        })

    clusters = _cluster_counts(pool)
    picks = []
    if gate_ok:
        for s in pool:
            symbol = s.get("symbol") or ""
            name = s.get("name") or ""
            if is_stock_excluded(symbol, name):
                continue
            if symbol.startswith("30"):  # 创业板 20cm 无 4 板先例，整板剔除
                continue
            streak = int(s.get("streak") or 1)
            if streak not in CAND_STREAKS:
                continue
            turnover = s.get("turnover_pct") or 0
            opens = s.get("open_count") or 0
            first_time = s.get("first_limit_time") or ""
            float_mv = s.get("float_mv_yi") or 0
            theme = _theme_of(s)
            cluster = clusters.get(theme, 0)
            if opens > MAX_OPEN_COUNT or turnover >= MAX_TURNOVER:
                continue
            if streak == 1 and (
                turnover > MAX_FIRST_TURNOVER
                or float_mv > MAX_FLOAT_MV
                or not first_time or first_time > MAX_FIRST_LIMIT_TIME
            ):
                continue
            if cluster < MIN_THEME_CLUSTER:
                continue
            seal_ratio = (s.get("sealed_amount_yi") or 0) / float_mv if float_mv else 0
            picks.append({
                "symbol": symbol, "name": name, "streak": streak,
                "theme": theme, "cluster": cluster,
                "turnover": round(turnover, 1), "open_count": opens,
                "first_time": first_time,
                "float_mv": round(float_mv, 1),
                "seal_ratio": round(seal_ratio, 3),
                "amount_yi": round(s.get("amount_yi") or 0, 1),
                "price": s.get("price"),
            })
        picks.sort(key=lambda p: (-p["cluster"], -p["streak"], -p["seal_ratio"]))
        picks = picks[:max_picks]

    return {"gate": gate, "ladder": ladder, "picks": picks}


# ---------------- 扫描 + 入库 ----------------

def _load_up_pool(td_iso: str) -> list[dict]:
    pool = load_pool(td_iso, "up")
    if pool is not None:
        return pool
    logger.info("limit_ladder_archive_missing date=%s，补拉东财池", td_iso)
    sync_archive_day(td_iso.replace("-", ""))
    pool = load_pool(td_iso, "up")
    if pool is None:
        raise ScanDataUnavailable(f"涨停池缺失：{td_iso}")
    return pool


def scan_limit_ladder(td_iso: str) -> dict:
    """读当日涨停池终态，跑梯队+低位健康筛选。td_iso=信号日（ISO）。"""
    pool = _load_up_pool(td_iso)
    return select_ladder_picks(pool)


SCREENER_DESC = (
    "连板梯队跟踪(8/28立项,7~8月43日3487条涨停实证)：情绪门控(涨停≥40家或最高板"
    "≥4)通过后，只做 streak≤2 的低位票——末板开板≤2次且换手<15%(断板组末板全部"
    "≥18%换手或≥5次开板)、首板另需冷门启动(换手≤15%/市值≤80亿/首封≤10:30)、同题材"
    "当日涨停≥2家(主线出高度,孤板一日游)；按题材聚集>板数>封单硬度取前8；"
    "梯队全景随扫描输出,末板换手>20%或开板≥5次标⚠次日不接力；"
    "T+1一字开盘弃(买不进)；20cm创业板无4板先例整板剔除；持有2天沪深300超额结算(2026-09-06起T+3改T+2)；"
    "一字率观测(9/2审查F4)：一字开盘即void不计战绩，累计一字率持续>20%时"
    "「选出来的买不进」须重审可交易性，sync日志按日记录当前值"
)


def _ensure_screener() -> int:
    return ensure_screener(
        SCREENER_NAME, SCREENER_DESC,
        hold_days=HOLD_DAYS, target_pct=TARGET_PCT, benchmark=BENCHMARK, sort_order=13,
    )


def sync_limit_ladder_today(trade_date_compact: str | None = None) -> dict:
    """主入口：涨停池终态存档 → 梯队+低位健康票入库 + 前向评估。"""
    import tushare_client as tc

    td = trade_date_compact or tc.resolve_trade_date(None, force=True)
    td_iso = compact_to_iso(td)

    sid = _ensure_screener()
    if is_screener_retired(sid):
        # C级退役守卫（2026-09-16 拍板C）：archived=1 后链上/手动入口都不再扫描，
        # 已有票由判词链尾的 sweep_archived_screener_evals 照常结算。复活=拍板后
        # UPDATE screeners SET archived=0 WHERE id=?，无需改代码
        logger.info("limit_ladder_retired date=%s", td_iso)
        return {"date": td_iso, "screener_id": sid, "added": 0, "total": 0,
                "skipped_reason": "C级退役（2026-09-16 准入分级拍板），链上停扫；复活=拍板后 archived=0",
                "funnel": {}, "new_picks": []}
    # ensure 先于扫描（6ef64f1 家族同款）：scan 抛异常时 desc/参数仍刷新
    sid = _ensure_screener()
    scan = scan_limit_ladder(td_iso)
    picks = scan["picks"]

    with closing(get_conn()) as conn:
        replace_today_picks(
            sid, td_iso, picks,
            lambda p: (
                p["symbol"], p["name"], p["price"], td_iso,
                (f"{p['streak']}板·{p['theme']}聚集{p['cluster']}家·换手{p['turnover']}%"
                 f"·开板{p['open_count']}次·市值{p['float_mv']}亿·{p['first_time']}封"
                 f"·一字开盘弃"),
                p["theme"], f"{p['streak']}板低位",
            ),
            conn,
        )
        evaluate_in_progress(sid, HOLD_DAYS, td_iso, BENCHMARK, conn, "limit_ladder")
        total = count_picks(sid, conn)
        vr = conn.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(unbuyable), 0) v FROM screener_picks WHERE screener_id=?",
            (sid,),
        ).fetchone()
        void_rate = round(vr["v"] / vr["n"] * 100, 1) if vr["n"] else 0.0

    logger.info(
        "limit_ladder_synced date=%s gate=%s added=%s total=%s ladder=%s void_rate=%s%%",
        td_iso, scan["gate"], len(picks), total, len(scan["ladder"]), void_rate,
    )
    if void_rate > 20:
        logger.warning(
            "limit_ladder_void_rate_high date=%s rate=%s%% total=%s —— "
            "一字开盘弃占比超20%%，可交易性需重审（9/2 审查 F4 观测线）",
            td_iso, void_rate, vr["n"],
        )
    return {
        "date": td_iso,
        "screener_id": sid,
        "gate": scan["gate"],
        "void_rate": void_rate,
        "added": len(picks),
        "total": total,
        "ladder": scan["ladder"],
        "new_picks": [
            {"symbol": p["symbol"], "name": p["name"], "streak": p["streak"],
             "theme": p["theme"], "cluster": p["cluster"],
             "turnover": p["turnover"], "float_mv": p["float_mv"],
             "entry_close": p["price"]}
            for p in picks
        ],
    }


if __name__ == "__main__":
    import json as _json
    import sys

    date = sys.argv[1] if len(sys.argv) > 1 else None
    result = sync_limit_ladder_today(date)
    print(_json.dumps(result, ensure_ascii=False, indent=2))
