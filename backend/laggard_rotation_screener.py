"""补涨·卡位轮动选股器：有高度标杆的主线板块内「还没动」的低位票。

口径来源（2026-09-06 淘股吧头部选手方法论）：
- 见山1999(+359%)《信号流教你如何锁定补涨龙头》：主线走出高度后，板内
  低位同题材票的补涨是主要超额来源之一；
- 小七哥/来无影(+287%)《卡位黄金窗口》：卡位=主线标杆立住后低位票的轮动
  上车窗口；同时警告「没有主线时低位票最先死」——主线存在性是铁前提。
- 与 #12 的区别：#12 选已涨停/游资合力的**前排**，本器选同板块**未启动的
  低位票**（当日未涨停、近5日几乎没涨），赚轮动补涨的钱。

规则（纯规则见 evaluate_laggard，单测入口）：
- 板块闸（硬前提）：判词主线/回流板块的成分中，当日涨停 ≥3 家，或出现
  ≥3 板高度标杆——两者皆无 = 主线不存在，零出票；
- 候选：同板块成分、当日未涨停（还没动）、近5日涨幅 <3%（未启动）、
  收盘 > MA20（自身在上升趋势，下跌中继的低位票是接刀）、
  距近45日高点回撤 ≤25%（趋势内回撤，非腰斩票）、总市值 ≤150亿
  （补涨票画像=小票，见山1999篮子全为主板小票）、换手率 3%~15%
  （有活跃度非死水、又不爆量出货）；
- 剔 ST/退、科创板、北交所；价格条件前复权。
门控：情绪门控同家族口径（涨停≥40家或最高板≥4）。
排序：板块涨停聚集 > 市值小 > 量比。
评估：T+1 开盘买入持有 2 天（T+2 家族口径），沪深300 超额口径自动结算。
预注册判据：n≥30 且胜率≥50% 且均超额≥+1% → 转正；<45% → 证伪归档。
"""
from __future__ import annotations

import logging
from contextlib import closing

import tushare_client as tc
from db import get_conn
from screener_base import (
    ScanDataUnavailable,
    require_market_frame,
    board_full_members,
    dedup_picks_by_board,
    bulk_daily_panel as _base_bulk_daily_panel,
    compact_to_iso,
    count_picks,
    ensure_screener,
    is_screener_retired,
    evaluate_in_progress,
    is_stock_excluded,
    replace_today_picks,
    sentiment_gate_retryable,
    universe_boards as _universe_boards,
)

logger = logging.getLogger(__name__)

SCREENER_NAME = "补涨·卡位轮动"
HOLD_DAYS = 2  # 2026-09-06 全家族 T+3→T+2（ab3e7ad 同步）
TARGET_PCT = 10.0
BENCHMARK = "000300.SH"
LOOKBACK = 45            # 45日高点回撤窗
MIN_CLUSTER = 3          # 板块涨停聚集门槛（板内当日涨停家数）
BENCH_STREAK = 3         # 板块高度标杆门槛（板内最高板）
MAX_RET_5D = 3.0         # 近5日涨幅上限（未启动）
MAX_TOTAL_MV = 150.0     # 总市值上限（亿）
TURNOVER_LO = 3.0        # 换手下限（活跃度）
TURNOVER_HI = 15.0       # 换手上限（防爆量）
MAX_DRAWDOWN_45D = 25.0  # 距45日高点回撤上限
MAX_DAILY_PICKS = 8

LAGGARD_BOARD_STATES = ("mainline", "reflow")


def board_benchmark(up_entries: list[dict]) -> dict:
    """板块闸（纯函数）：成分当日涨停聚集与高度标杆。

    up_entries=[{symbol, streak}]（已按成分过滤）。ok = 聚集≥MIN_CLUSTER
    或最高板≥BENCH_STREAK——两者皆无 = 主线不存在，该板块不出票。
    """
    cluster = len(up_entries)
    top_streak = max((int(e.get("streak") or 0) for e in up_entries), default=0)
    ok = cluster >= MIN_CLUSTER or top_streak >= BENCH_STREAK
    return {"ok": ok, "cluster": cluster, "top_streak": top_streak}


def evaluate_laggard(rows: list[dict], turnover_pct: float,
                     total_mv: float) -> dict | None:
    """低位补涨候选判定（纯函数，单测入口）。rows=升序日线(qfq)字典列表。"""
    if len(rows) < 21:
        return None
    closes = [float(r["close"]) for r in rows]
    highs = [float(r["high"]) for r in rows]
    close = closes[-1]
    ret5 = (close / closes[-6] - 1) * 100 if len(closes) >= 6 else 0.0
    if ret5 > MAX_RET_5D:
        return None  # 已启动的不是补涨候选
    ma20 = sum(closes[-20:]) / 20
    if close <= ma20:
        return None  # 下跌中继的低位票=接刀
    high_45d = max(highs[-LOOKBACK:])
    drawdown = (close / high_45d - 1) * 100 if high_45d > 0 else 0.0
    if drawdown < -MAX_DRAWDOWN_45D:
        return None  # 腰斩深跌票不是趋势内补涨
    if not (TURNOVER_LO <= turnover_pct <= TURNOVER_HI):
        return None
    if total_mv > MAX_TOTAL_MV or total_mv <= 0:
        return None
    vol5 = sum(float(r["vol"]) for r in rows[-5:]) / 5
    vol20 = sum(float(r["vol"]) for r in rows[-20:]) / 20
    vr = vol5 / vol20 if vol20 > 0 else 0.0
    return {
        "ret_5d": round(ret5, 1),
        "drawdown_45d": round(drawdown, 1),
        "close": round(close, 2),
        "ma20": round(ma20, 2),
        "vol_ratio": round(vr, 2),
        "total_mv": round(total_mv, 0),
        "turnover": round(turnover_pct, 1),
    }


# ---------------- 扫描 ----------------

def scan_laggard_rotation(td_compact: str) -> dict:
    """有高度标杆的主线/回流板块内低位补涨候选。"""
    td_iso = compact_to_iso(td_compact)
    boards = _universe_boards(td_iso, LAGGARD_BOARD_STATES)
    # F3（2026-09-08 外部审查）：聚集门控/板内口径用每板完整成分，不用展示
    # 归属去重表（跨板票会在次优板蒸发，聚集计数失真）；同票跨板只在出票层去重
    by_board = board_full_members(boards, td_iso)
    funnel = {"boards": len(boards),
              "universe": sum(len(i["members"]) for i in by_board.values()),
              "bench_boards": 0, "matched": 0}
    results: list[dict] = []
    if not by_board:
        return {"date": td_iso, "funnel": funnel, "results": results}

    cal = tc.pro.trade_cal(exchange="SSE", end_date=td_compact, limit=LOOKBACK * 2)
    cal = cal[cal["is_open"] == 1].sort_values("cal_date", ascending=False)
    dates = sorted(cal[cal["cal_date"] <= td_compact]["cal_date"].head(LOOKBACK).tolist())
    panel = _base_bulk_daily_panel(dates, iso_dates=False, adjust=True)
    if panel.empty:
        raise ScanDataUnavailable(f"日线面板缺失：{td_compact}")
    panel = panel.sort_values(["ts_code", "date"]).reset_index(drop=True)

    basic = tc.pro.daily_basic(trade_date=td_compact, fields="ts_code,total_mv,turnover_rate")
    target_codes = panel.loc[panel["date"].eq(td_compact), "ts_code"]
    require_market_frame(basic, "市值换手", positive=("total_mv",),
                         nonnegative=("turnover_rate",), expected_codes=target_codes)
    mv = {str(r.ts_code): float(r.total_mv) / 1e4 for r in basic.itertuples() if r.total_mv}
    to = {str(r.ts_code): float(r.turnover_rate or 0) for r in basic.itertuples()}
    stocks = tc._get_stock_list()
    require_market_frame(stocks, "股票名称", text=("name",), expected_codes=target_codes)
    names = {str(r.ts_code): getattr(r, "name", "") or "" for r in stocks.itertuples()}

    # 当日 up 池（成分交集用）：直接读东财池存档
    from limit_pool_details import load_pool
    up_pool = load_pool(td_iso, "up")
    if up_pool is None:
        raise ScanDataUnavailable(f"涨停池缺失：{td_iso}")
    up_by_symbol = {str(s.get("symbol") or ""): s for s in up_pool}

    for sector, board_info in by_board.items():
        members = board_info["members"]
        up_entries = [
            {"symbol": sym, "streak": up_by_symbol[sym].get("streak") or 1}
            for sym in members if sym in up_by_symbol
        ]
        bench = board_benchmark(up_entries)
        if not bench["ok"]:
            continue  # 主线不存在（无聚集无标杆）——低位票最先死，整板放弃
        funnel["bench_boards"] += 1
        for sym in members:
            if sym in up_by_symbol:
                continue  # 当日已涨停=已启动，不是补涨候选
            grp = panel[panel["ts_code"].str.startswith(sym + ".")]
            if grp.empty:
                continue
            code = str(grp["ts_code"].iloc[0])
            name = names.get(code, "")
            if is_stock_excluded(sym, name):
                continue
            rows = grp.to_dict("records")
            if str(rows[-1].get("date")) != str(td_compact):
                continue  # 当日停牌旧信号不记今日票
            metrics = evaluate_laggard(rows, to.get(code, 0.0), mv.get(code, 0.0))
            if metrics is None:
                continue
            funnel["matched"] += 1
            results.append({
                "code": sym, "name": name, "sector": sector,
                "cluster": bench["cluster"], "top_streak": bench["top_streak"],
                **metrics,
            })

    results.sort(key=lambda p: (-p["cluster"], p["total_mv"], -p["vol_ratio"]))
    results = dedup_picks_by_board(
        results, {sector: info["rank"] for sector, info in by_board.items()},
    )
    return {"date": td_iso, "funnel": funnel, "results": results[:MAX_DAILY_PICKS]}


# ---------------- 入库 ----------------

SCREENER_DESC = (
    "补涨·卡位轮动(9/6淘股吧:见山1999'锁定补涨龙头'+小七哥'卡位黄金窗口')："
    "硬前提=板块当日涨停≥3家或≥3板标杆(主线一撤低位票最先死,无标杆零出票)；"
    "候选=同板块成分·当日未涨停·近5日涨幅<3%(还没动)·收盘>MA20·距45日高点回撤"
    "≤25%·总市值≤150亿·换手3~15%；排序=聚集>市值小>量比；与#12互补(#12选已涨停"
    "前排,本器选未启动低位)；情绪门控同口径；持有2天沪深300超额(T+2家族口径,ab3e7ad)；预注册:n≥30"
    "胜率≥50%超额+1%转正/<45%证伪归档；价格前复权"
)


def _ensure_screener() -> int:
    return ensure_screener(
        SCREENER_NAME, SCREENER_DESC,
        hold_days=HOLD_DAYS, target_pct=TARGET_PCT, benchmark=BENCHMARK, sort_order=15,
    )


def sync_laggard_rotation_today(trade_date_compact: str | None = None) -> dict:
    """主入口：情绪门控 → 板块标杆闸 → 低位补涨扫描入库+前向评估。"""
    # 只信调度链传入的 compact（2026-09-10 钳日事故，同 #13/#20）：重解析会被
    # tushare 指数发布闸钳回昨日，显式传参=调用方对日期负责，无参才保守解析
    td = trade_date_compact or tc.resolve_trade_date(None, force=True)
    td_iso = compact_to_iso(td)

    sid = _ensure_screener()
    if is_screener_retired(sid):
        # C级退役守卫（2026-09-16 拍板C）：archived=1 后链上/手动入口都不再扫描，
        # 已有票由判词链尾的 sweep_archived_screener_evals 照常结算。复活=拍板后
        # UPDATE screeners SET archived=0 WHERE id=?，无需改代码
        logger.info("laggard_rotation_retired date=%s", td_iso)
        return {"date": td_iso, "screener_id": sid, "added": 0, "total": 0,
                "skipped_reason": "C级退役（2026-09-16 准入分级拍板），链上停扫；复活=拍板后 archived=0",
                "funnel": {}, "new_picks": []}

    gate = sentiment_gate_retryable(td_iso)
    if not gate.get("ok"):
        sid = _ensure_screener()
        logger.info("laggard_rotation_blocked date=%s gate=%s", td_iso, gate)
        return {"date": td_iso, "screener_id": sid, "added": 0, "total": 0,
                "skipped_reason": f"情绪门控拦截：{gate.get('reason')}",
                "funnel": {}, "new_picks": []}

    # ensure 先于扫描（6ef64f1 家族同款）：scan 抛异常时 desc/参数仍刷新
    sid = _ensure_screener()
    scan = scan_laggard_rotation(td)
    picks = scan["results"]

    with closing(get_conn()) as conn:
        replace_today_picks(
            sid, td_iso, picks,
            lambda p: (
                p["code"], p["name"], p["close"], td_iso,
                (f"{p['sector']}聚集{p['cluster']}家·最高{p['top_streak']}板·"
                 f"近5日{p['ret_5d']:+.1f}%·回撤{p['drawdown_45d']:.0f}%·"
                 f"换手{p['turnover']}%·市值{p['total_mv']:.0f}亿·"
                 f"MA20上方持有,破位即弃"),
                p["sector"], "补涨卡位",
            ),
            conn,
        )
        evaluate_in_progress(sid, HOLD_DAYS, td_iso, BENCHMARK, conn, "laggard_rotation")
        total = count_picks(sid, conn)

    logger.info("laggard_rotation_synced date=%s added=%s total=%s funnel=%s",
                td_iso, len(picks), total, scan["funnel"])
    return {
        "date": td_iso, "screener_id": sid, "added": len(picks), "total": total,
        "funnel": scan["funnel"],
        "new_picks": [
            {"symbol": p["code"], "name": p["name"], "sector": p["sector"],
             "entry_close": p["close"], "ret_5d": p["ret_5d"],
             "cluster": p["cluster"], "total_mv": p["total_mv"],
             "risk_level": "补涨卡位"}
            for p in picks
        ],
    }


if __name__ == "__main__":
    import sys, json as _json
    date = sys.argv[1] if len(sys.argv) > 1 else None
    print(_json.dumps(sync_laggard_rotation_today(date), ensure_ascii=False, indent=2))
