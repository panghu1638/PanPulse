"""老周期·前排回捞选股器（#28，2026-10-17 淘股吧蒸馏落地）。

口径来源（小土堆十月剧本，七月实证复用）：
「结构没有反转出新题材新周期前，二次分歧甚至三次分歧了，去找情绪再次
做冰点回捞，没有新题材出现时注意可以是老周期（前排辨识度）」——
农业金健/消费国芳/传媒文轩式老周期前排，分歧日回捞博修复反抽。

规则 v1（攒样本口径，量化可复现）：
- 老周期板块 = 昨日判词 decision_state ∈ {retreat(主动撤退),
  distribution(冲高兑现)} 的板块（退潮/兑现中的主线=老周期）；
- 前排辨识度票 = 昨日 up 池票（含连板）且其行业/概念板块落在老周期板块
  集内（板块名与池票 industry/board_display 前缀包含匹配，双向）；
- 分歧环境门控 = 昨日全体连板溢价 < 0（market_pulse，打板生态冰点才有
  「二次分歧回捞」语义；溢价为正说明生态健康，不适用本剧本）；
- 今日该票未涨停（回落中=回捞位）且今日跌幅 ∈ [-9%, -1%]（深水但不跌停，
  跌停=补跌潮恶化不接）。
评估：T+1 开盘买入持有 2 天，沪深300超额；预注册 n≥30 后裁决
（该剧本主观成分最高——分歧环境不出票即自动歇菜，不硬出）。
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

SCREENER_NAME = "老周期·前排回捞"
HOLD_DAYS = 2
TARGET_PCT = 8.0
BENCHMARK = "000300.SH"
MAX_DAILY_PICKS = 6
MAX_DROP_PCT = -1.0   # 今日跌幅 ≥1%（真回落）
MIN_DROP_PCT = -9.0   # 但不深于 -9%（近跌停=补跌潮恶化不接）


def _old_cycle_sectors(prev_iso: str) -> dict[str, str]:
    """昨日判词退潮/兑现的板块 → {板块名: 状态}。"""
    with closing(get_conn()) as conn:
        rows = conn.execute(
            """SELECT sector, decision_state, decision_label FROM sector_decision_history
               WHERE trade_date=? AND decision_state IN ('retreat', 'distribution')""",
            (prev_iso,),
        ).fetchall()
    return {str(r[0]): str(r[2] or r[1]) for r in rows}


def _sector_of_stock(stock: dict) -> str:
    return str(stock.get("board_display") or stock.get("industry") or "")


def _ts_code(symbol: str) -> str:
    return f"{symbol}.SH" if symbol.startswith("6") else f"{symbol}.SZ"


def _matches_old_cycle(stock_sector: str, old_sectors: dict[str, str]) -> str | None:
    """前缀包含匹配（判词板块名 vs 池票行业/概念，双向）。"""
    if not stock_sector:
        return None
    for sector in old_sectors:
        if sector in stock_sector or stock_sector in sector:
            return sector
    return None


def _prev_premium_negative(td_iso: str) -> float | None:
    """昨日全体连板溢价（market_pulse）；None=数据缺。"""
    import market_pulse

    rows = market_pulse._read_rows([td_iso])
    row = rows.get(td_iso)
    if not row or row.get("next_day_premium_pct") is None:
        return None
    return float(row["next_day_premium_pct"])


def select_old_cycle_pullbacks(
    prev_pool: list[dict], old_sectors: dict[str, str],
    today_pct_by_symbol: dict[str, float], prev_premium: float | None,
    max_picks: int = MAX_DAILY_PICKS,
) -> dict:
    """纯函数：老周期前排辨识度票 + 分歧环境 + 今日回捞位。"""
    gate = {
        "old_cycle_sector_count": len(old_sectors),
        "prev_premium": prev_premium,
        "ok": bool(old_sectors) and prev_premium is not None and prev_premium < 0,
        "reason": "",
    }
    if not old_sectors:
        gate["reason"] = "昨日无退潮/兑现判词板块（无老周期），不出票"
    elif prev_premium is None:
        gate["reason"] = "昨日连板溢价数据缺失，不出票"
    elif prev_premium >= 0:
        gate["reason"] = f"昨日连板溢价 {prev_premium}% ≥0（生态健康，非二分回捞局），不出票"

    picks = []
    if gate["ok"]:
        for s in prev_pool:
            symbol = str(s.get("symbol") or "")
            name = str(s.get("name") or "")
            if is_stock_excluded(symbol, name):
                continue
            if symbol.startswith(("30", "68")):
                continue
            sector = _matches_old_cycle(_sector_of_stock(s), old_sectors)
            if not sector:
                continue
            yesterday_streak = int(s.get("streak") or 1)
            pct = today_pct_by_symbol.get(_ts_code(symbol))
            if pct is None or not (MIN_DROP_PCT <= pct <= MAX_DROP_PCT):
                continue  # 今日未回落或近跌停：不是回捞位
            picks.append({
                "symbol": symbol, "name": name,
                "sector": sector, "state_label": old_sectors[sector],
                "yesterday_streak": yesterday_streak,
                "today_pct": round(pct, 2),
            })
        # 前排优先：昨日板数高者优先（辨识度），同板数深水优先
        picks.sort(key=lambda p: (-p["yesterday_streak"], p["today_pct"]))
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


def sync_old_cycle_pullback_today(trade_date_compact: str | None = None) -> dict:
    td = trade_date_compact or tc.resolve_trade_date(None, force=True)
    td_iso = compact_to_iso(td)
    dates = tc._get_recent_trade_dates(td, 2)
    if len(dates) < 2:
        raise ScanDataUnavailable("交易日历缺昨日")
    prev_iso = compact_to_iso(dates[0])

    sid = ensure_screener(
        SCREENER_NAME,
        "老周期·前排回捞(10-17淘股吧蒸馏:小土堆十月剧本'二三次分歧找情绪老周期前排辨识度"
        "冰点回捞')：老周期=昨日判词退潮/兑现板块；前排=昨涨停池该板块票；门控=昨日全体连板"
        "溢价<0(二分环境)；回捞位=今日跌1%~9%未跌停；T+1开盘买持有2天沪深300超额；"
        "预注册n≥30裁决,分歧环境不出票即自动歇菜",
        hold_days=HOLD_DAYS, target_pct=TARGET_PCT, benchmark=BENCHMARK,
        sort_order=28,
    )

    old_sectors = _old_cycle_sectors(prev_iso)
    prev_pool = _load_up_pool(prev_iso)
    prev_premium = _prev_premium_negative(td_iso)
    pct_map = tc.get_daily_pct_map(td)
    if not pct_map:
        raise ScanDataUnavailable(f"当日个股日线缺失：{td_iso}")
    scan = select_old_cycle_pullbacks(prev_pool, old_sectors, pct_map, prev_premium)
    picks = scan["picks"]
    close_map = tc.get_daily_close_map(td)

    with closing(get_conn()) as conn:
        replace_today_picks(
            sid, td_iso, picks,
            lambda p: (
                p["symbol"], p["name"], close_map.get(_ts_code(p["symbol"])),
                td_iso,
                (f"老周期回捞·{p['sector']}({p['state_label']})·昨{p['yesterday_streak']}板"
                 f"·今{p['today_pct']}%·二分环境溢价{prev_premium}%"),
                p["sector"], "老周期前排回捞",
            ),
            conn,
        )
        evaluate_in_progress(sid, HOLD_DAYS, td_iso, BENCHMARK, conn, "old_cycle_pullback")
        total = count_picks(sid, conn)

    logger.info("old_cycle_pullback_synced date=%s gate_ok=%s added=%s total=%s",
                td_iso, scan["gate"]["ok"], len(picks), total)
    return {"date": td_iso, "screener_id": sid, "gate": scan["gate"],
            "added": len(picks), "total": total, "new_picks": picks}
