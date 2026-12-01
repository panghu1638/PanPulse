"""转折·窗口首板选股器（#26，2026-10-17 淘股吧蒸馏落地）。

口径来源：
- 偶特慢慢 43 交易日全量统计：新龙首板/二板诞生在情绪转折窗口（冰转暖/
  二冰/共振强阳），混沌期首板高度大打折扣；
- 与 turning_point_pool 面板闭环：同一判定（rule_version=1），面板看池、
  本器出战绩——转折日首板全量入池，T+1 开盘买入持有 2 天（家族 T+2
  口径）沪深300超额自动结算。

规则：
- gate = 转折窗口日（冰转暖/二冰/共振强阳 且 炸板率<0.30）；
- picks = 转折日 up 池 streak==1 全量（不预筛——池子本身就是统计对象，
  攒样本要全量口径；剔 ST/科创/北交所、一字开盘弃铁律同家族）；
- 非转折日不出票（gate 关闭而非降级）。

预注册判据：转折日累计 n≥30 后对照基准（同期自然晋级率）——本器 T+2
超额胜率 ≥50% 且平均超额 ≥+1% 才考虑转正，否则保留观察。
"""
from __future__ import annotations

import logging
from contextlib import closing

import tushare_client as tc
from db import get_conn
from limit_pool_details import load_pool, sync_archive_day
from screener_base import (
    ScanDataUnavailable,
    compact_to_iso,
    count_picks,
    ensure_screener,
    evaluate_in_progress,
    is_stock_excluded,
    replace_today_picks,
)

logger = logging.getLogger(__name__)

SCREENER_NAME = "转折·窗口首板"
HOLD_DAYS = 2
TARGET_PCT = 10.0
BENCHMARK = "000300.SH"
MAX_DAILY_PICKS = 12


def scan_turning_first_boards(td_iso: str, pool: list[dict], is_turning: bool,
                              turn_type: str) -> dict:
    """纯函数：转折日 → up 池 streak==1 全量入池。"""
    gate = {
        "is_turning": is_turning, "turn_type": turn_type,
        "ok": is_turning,
        "reason": "" if is_turning else "非转折窗口日（冰转暖/二冰/共振强阳 且 炸板率<30%），不出票",
    }
    picks = []
    if is_turning:
        for s in pool:
            symbol = str(s.get("symbol") or "")
            name = str(s.get("name") or "")
            if is_stock_excluded(symbol, name):
                continue
            if int(s.get("streak") or 1) != 1:
                continue
            first_time = str(s.get("first_limit_time") or "")
            if first_time and first_time <= "09:25":
                continue  # 一字开盘弃铁律（首封≤09:25=集合竞价一字）
            picks.append({
                "symbol": symbol, "name": name,
                "theme": str(s.get("industry") or s.get("board_display") or ""),
                "first_time": first_time,
                "turnover": round(float(s.get("turnover_pct") or 0), 1),
                "price": s.get("price"),
            })
        picks.sort(key=lambda p: p["first_time"] or "99:99")
        picks = picks[:MAX_DAILY_PICKS]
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


def sync_turning_first_board_today(trade_date_compact: str | None = None) -> dict:
    """主入口：转折判定（与面板同源）→ 转折日首板入库 + 前向评估。"""
    import turning_point_pool as tpp

    td = trade_date_compact or tc.resolve_trade_date(None, force=True)
    td_iso = compact_to_iso(td)
    refresh = tpp.refresh_day(td_iso)
    if refresh.get("status") != "ok":
        raise ScanDataUnavailable(
            f"转折判定数据未就绪（{refresh.get('reason')}），等 pulse 落库后重试")
    is_turning = bool(refresh.get("is_turning"))
    turn_type = str(refresh.get("turn_type") or "")

    from screener_base import ensure_screener as _ensure
    sid = _ensure(
        SCREENER_NAME,
        "转折·窗口首板(10-17淘股吧蒸馏:偶特慢慢43日统计'新龙首板诞生在转折窗口')："
        "转折日(冰转暖/二冰/共振强阳且炸板率<30%)首板全量入池，与转折池面板同源同判定；"
        "T+1开盘买持有2天沪深300超额结算；剔ST/科创/北交，一字开盘弃；"
        "预注册:转折日n≥30后对照自然晋级率，胜率≥50%且超额≥+1%才转正",
        hold_days=HOLD_DAYS, target_pct=TARGET_PCT, benchmark=BENCHMARK,
        sort_order=26,
    )
    pool = _load_up_pool(td_iso)
    scan = scan_turning_first_boards(td_iso, pool, is_turning, turn_type)
    picks = scan["picks"]

    with closing(get_conn()) as conn:
        replace_today_picks(
            sid, td_iso, picks,
            lambda p: (
                p["symbol"], p["name"], p["price"], td_iso,
                (f"转折窗({ {'ice_warm':'冰转暖','two_ice':'二冰','resonant_up':'共振强阳'}.get(turn_type, turn_type) })"
                 f"·{p['first_time'] or '--'}封·换手{p['turnover']}%"
                 f"·{p['theme'] or '未分类'}"),
                p["theme"], "转折窗口首板",
            ),
            conn,
        )
        evaluate_in_progress(sid, HOLD_DAYS, td_iso, BENCHMARK, conn, "turning_first_board")
        total = count_picks(sid, conn)

    logger.info("turning_first_board_synced date=%s turning=%s added=%s total=%s",
                td_iso, is_turning, len(picks), total)
    return {"date": td_iso, "screener_id": sid, "gate": scan["gate"],
            "added": len(picks), "total": total,
            "new_picks": picks}
