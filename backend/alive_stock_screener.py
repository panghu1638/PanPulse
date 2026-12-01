"""活口·该弱不弱选股器（#29，2026-10-17 淘股吧蒸馏落地）。

口径来源（空空龙 8.19/10.15 两次退潮日实证）：
「顶着退潮去做涨停的才是真强」「该弱不弱视为强，一定会有资金去做这种
活口突围的东西」——10-15 泥沙俱下日，资金仍主动做阳光乳业/远大控股
（避险回首掏）；这种逆势封死的活口是退潮日的唯一进攻信号。

规则 v1：
- gate = 退潮/防守日（涨停<40家 且 最高板<4——#18/#19 情绪门的 FAIL 条件
  取反；正常情绪日不适用「该弱不弱」逻辑，不出票）；
- picks = 当日 up 池主动早封且封死的票：首封 ≤10:30（主动进攻非尾盘偷袭）
  且 开板次数 ==0（从未开板=封死）且 换手 ≤15%（锁仓不爆量）；
- 剔 ST/科创/北交所/创业板20cm；一字开盘（首封≤09:25）保留——退潮日的
  一字=资金头铁顶单，正是「该弱不弱」最强形态（与家族一字弃铁律相反，
  本器语义不同：不计战绩仍弃一字开盘买不进的票，但 note 标注）。
  v1 取舍：一字开盘弃战绩铁律与家族一致（买不进=不可执行），票面标注
  「一字活口」供观察。
评估：T+1 开盘买入持有 2 天，沪深300超额；预注册 n≥30 后裁决。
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

SCREENER_NAME = "活口·该弱不弱"
HOLD_DAYS = 2
TARGET_PCT = 10.0
BENCHMARK = "000300.SH"
MAX_DAILY_PICKS = 6
MAX_FIRST_TIME = "10:30"   # 主动早封（尾盘偷袭不算活口）
MAX_TURNOVER = 15.0        # 锁仓不爆量


def select_alive_stocks(pool: list[dict], max_picks: int = MAX_DAILY_PICKS) -> dict:
    """纯函数：退潮日仍主动封死的活口票（单测入口）。"""
    if not pool:
        return {"gate": {"pool_size": 0, "top_streak": 0, "ok": False,
                         "reason": "涨停池为空"}, "picks": []}
    top_streak = max(int(s.get("streak") or 1) for s in pool)
    pool_size = len(pool)
    # 门控取反：正常情绪日（#18 情绪门通过）不出票——「该弱不弱」只在退潮日成立
    normal_ok = sentiment_gate_rule(pool_size, top_streak,
                                    min_pool=GATE_MIN_POOL,
                                    min_top_streak=GATE_MIN_TOP_STREAK)
    gate = {"pool_size": pool_size, "top_streak": top_streak,
            "ok": not normal_ok,
            "reason": "" if not normal_ok else
            f"正常情绪日（涨停{pool_size}≥40或最高{top_streak}板≥4），「该弱不弱」逻辑不适用，不出票"}
    clusters = _cluster_counts(pool)
    picks = []
    if gate["ok"]:
        for s in pool:
            symbol = str(s.get("symbol") or "")
            name = str(s.get("name") or "")
            if is_stock_excluded(symbol, name):
                continue
            if symbol.startswith(("30", "68")):
                continue
            first_time = str(s.get("first_limit_time") or "")
            if not first_time or first_time > MAX_FIRST_TIME:
                continue  # 尾盘/盘中后段封板不算主动活口
            if int(s.get("open_count") or 0) != 0:
                continue  # 开过板=分歧过，不是封死
            turnover = float(s.get("turnover_pct") or 0)
            if turnover > MAX_TURNOVER:
                continue
            theme = _theme_of(s)
            picks.append({
                "symbol": symbol, "name": name, "theme": theme,
                "cluster": clusters.get(theme, 0),
                "first_time": first_time,
                "turnover": round(turnover, 1),
                "is_yizi": first_time <= "09:25",
                "price": s.get("price"),
            })
        # 早封优先，一字活口排最前（最强形态）
        picks.sort(key=lambda p: (not p["is_yizi"], p["first_time"]))
        picks = picks[:max_picks]
    return {"gate": gate, "picks": picks}


def _load_up_pool(td_iso: str) -> list[dict]:
    pool = load_pool(td_iso, "up")
    if pool is not None:
        return pool
    sync_archive_day(td_iso.replace("-", ""))
    pool = load_pool(td_iso, "up")
    if pool is None:
        raise ScanDataUnavailable(f"涨停池缺失：{td_iso}")
    return pool


def sync_alive_stock_today(trade_date_compact: str | None = None) -> dict:
    td = trade_date_compact or tc.resolve_trade_date(None, force=True)
    td_iso = compact_to_iso(td)
    sid = ensure_screener(
        SCREENER_NAME,
        "活口·该弱不弱(10-17淘股吧蒸馏:空空龙8.19/10.15实证'顶着退潮去做涨停的才是真强,"
        "该弱不弱视为强')：门控=退潮日(涨停<40且高度<4,与#18情绪门取反)；票=首封≤10:30"
        "主动早封+开板0次封死+换手≤15%；一字=最强活口形态但按家族铁律弃战绩仅标注观察；"
        "剔ST/科创/北交/创业20cm；T+1开盘买持有2天沪深300超额；预注册n≥30裁决",
        hold_days=HOLD_DAYS, target_pct=TARGET_PCT, benchmark=BENCHMARK,
        sort_order=29,
    )
    pool = _load_up_pool(td_iso)
    scan = select_alive_stocks(pool)
    # 一字活口买不进：不入战绩池，只在返回值里报告（家族一字弃铁律）
    picks = [p for p in scan["picks"] if not p["is_yizi"]]
    yizi_report = [p for p in scan["picks"] if p["is_yizi"]]

    with closing(get_conn()) as conn:
        replace_today_picks(
            sid, td_iso, picks,
            lambda p: (
                p["symbol"], p["name"], p["price"], td_iso,
                (f"活口突围·{p['theme']}聚集{p['cluster']}家·{p['first_time']}封死"
                 f"·换手{p['turnover']}%·退潮日({scan['gate']['pool_size']}家/{scan['gate']['top_streak']}板)"),
                p["theme"], "退潮活口",
            ),
            conn,
        )
        evaluate_in_progress(sid, HOLD_DAYS, td_iso, BENCHMARK, conn, "alive_stock")
        total = count_picks(sid, conn)

    logger.info("alive_stock_synced date=%s gate_ok=%s added=%s yizi=%s total=%s",
                td_iso, scan["gate"]["ok"], len(picks), len(yizi_report), total)
    return {"date": td_iso, "screener_id": sid, "gate": scan["gate"],
            "added": len(picks), "total": total, "new_picks": picks,
            "yizi_alive_report": yizi_report}
