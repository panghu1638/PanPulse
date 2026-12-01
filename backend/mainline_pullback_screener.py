"""回调·核心低吸选股器：主线/回流家族核心票的浅回调右侧低吸。

口径来源（2026-09-06 淘股吧官方年赛头部实盘选手交割单逐一还原，全赛 2560 人
平均 -13%，头部正收益选手的共同主食形态）：
- 来无影(+287%，近30日+69%当下最热)："医药主线核心标的反复震荡，留意修复机会"
  —— 主线核心票回调即买回，非破位不弃；
- 见山1999(+359%)：3-4 只主线核心小票篮子 T+1~T+2 滚动，日波动 ±3% 累出 +29%/30日；
- 与 #13 左侧企稳互补：#13 做"深跌 12%~20% 后横住"的左侧票，本器做"强势票
  浅回调 5%~15%"的右侧票——头部选手的主食恰是全家此前未覆盖的形态。

规则：
- 票池：当日判词主线/回流家族（repair 不算核心，浅回调需要板块自身强）；
- 核心票 = 近60日内板内最高板（高度核心，2026-10-09 拍板 10→60 日——回测 35 信号日
  全面占优，60 日窗能捞到上月高度核心冷却进回调带的票）∪ 当日板内成交额前3（地位核心）；
- 浅回调：现价距近10日高点回调 5%~15%（回撤<5%=追高、>15%=走弱疑破位）；
- 趋势未破：收盘 ≥ MA10（核心票回调不破十日线=趋势内低吸，破了就是 #13 的事）；
- 当日未涨停（涨停当日不追——T+1 高开吃利润，淘股吧选手同理次日低吸）；
- 末板健康：该票最近一次涨停的换手 ≤20% 且开板 <5 次（#18 断板信号口径，
  高换手多开板的"核心"是分歧票不是核心）；
- 流通市值 30~300 亿（选手核心票多为中大市值：士兰微/通富微电/华大智造画像）；
- 剔 ST/退、科创板、北交所（家族统一口径）；价格条件前复权。
门控：情绪门控（涨停≥40家或最高板≥4）+ 大盘姿态 ≥ 试错（防守日核心票
回调低吸同样负期望，与 #12 同款姿态闸）。
评估：T+1 开盘买入，次日收盘卖出（2026-10-24 拍板），沪深300 超额口径自动结算。
预注册判据（防事后合理化）：n≥30 且胜率≥50% 且均超额≥+1% → 转正；
n≥30 且胜率<45% → 证伪归档；不足 30 只攒样本不结论。
"""
from __future__ import annotations

import logging
from contextlib import closing

import tushare_client as tc
from db import get_conn
from screener_base import (
    ScanDataUnavailable,
    board_full_members,
    dedup_picks_by_board,
    bulk_daily_panel as _base_bulk_daily_panel,
    bulk_mv_and_names,
    compact_to_iso,
    count_picks,
    ensure_screener,
    evaluate_in_progress,
    is_close_limit,
    is_stock_excluded,
    replace_today_picks,
    require_verdict_date,
    SHADOW_PREFIX,
    sentiment_gate_retryable,
    universe_boards as _universe_boards,
)

logger = logging.getLogger(__name__)

SCREENER_NAME = "回调·核心低吸"
HOLD_DAYS = 1  # 2026-10-24 拍板：T+1 收盘卖出
TARGET_PCT = 10.0
BENCHMARK = "000300.SH"
LOOKBACK = 30            # 拉取交易日数（10日高点+MA10+5日窗够用）
CORE_WINDOW = 60         # 核心票认定窗口：近60个交易日（2026-10-09 拍板 10→60：
                         # 回测 35 信号日 T+2 -0.52%→-0.07%、T+5 -2.67%→-0.56% 全面占优；
                         # 60日窗能捞到上月高度核心冷却进回调带的票）
MIN_PULLBACK = -15.0     # 距10日高点回调下限（更深=走弱疑破位，交给#13）
MAX_PULLBACK = -5.0      # 距10日高点回调上限（更浅=追高）
MIN_CIRC_MV = 30         # 流通市值下限（亿）
MAX_CIRC_MV = 300        # 流通市值上限（亿）
AMOUNT_TOP_N = 3         # 当日板内成交额前N=地位核心
MAX_LAST_TURNOVER = 20.0 # 末板换手上限（#18 断板警戒口径）
MAX_LAST_OPENS = 4       # 末板开板次数上限（<5，#18 断板警戒口径）
MAX_DAILY_PICKS = 8

# 票池状态：主线/回流（repair 的"核心"不成核心，浅回调需要板块自身强）
CORE_BOARD_STATES = ("mainline", "reflow")


def _pool_history(td_iso: str, window: int = CORE_WINDOW) -> tuple[list[dict], int]:
    """近 window 个交易日的涨停档 → (条目列表, 覆盖交易日数)。

    2026-10-09 窗口 10→60 拍板同步换源：market_limit_pool_details 只保留 15 个
    交易日（maintenance 保留策略），60 日窗拿不到；改读 market_limit_tushare
    （zt_archive_tushare 滚动存档不清理，streak 交易所精确口径）。字段差异：
    turnover→turnover_rate 同义；open_count tushare 档无 → 置 0，末板健康的
    开板检查在 60 日档上失效（换手检查仍有效，#18 断板口径退化为单因子）。
    覆盖不足时有多少用多少（days_covered 透出 funnel，P1-2 同款留痕）。
    """
    with closing(get_conn()) as conn:
        rows = conn.execute(
            """SELECT trade_date, ts_code, name, industry, streak, turnover_rate
               FROM market_limit_tushare
               WHERE trade_date <= ?
               ORDER BY trade_date DESC LIMIT 12000""",
            (td_iso.replace("-", ""),),
        ).fetchall()
    out = []
    dates_seen: list[str] = []
    for r in rows:
        d = str(r["trade_date"])
        if d not in dates_seen:
            if len(dates_seen) >= window:
                break
            dates_seen.append(d)
        out.append({
            "date": d,
            "symbol": str(r["ts_code"] or "")[:6],
            "streak": int(r["streak"] or 0),
            "turnover": float(r["turnover_rate"] or 0),
            "opens": 0,  # tushare 档无开板数：健康检查退化为只查换手
        })
    return out, len(dates_seen)


def select_core_symbols(pool_history: list[dict], constituents: set[str],
                        amount_map: dict[str, float],
                        window: int = CORE_WINDOW,
                        top_n: int = AMOUNT_TOP_N) -> dict[str, list[str]]:
    """核心票认定（纯函数，单测入口）。

    pool_history 升序或降序均可（取窗口内极值）。返回 {symbol: [标签]}：
    - 高度核心：窗口内 constituents 中最高 streak 的票（并列全收）；
    - 地位核心：当日板内成交额前 top_n。
    """
    recent_dates = sorted({e["date"] for e in pool_history}, reverse=True)[:window]
    in_window = [e for e in pool_history
                 if e["date"] in recent_dates and e["symbol"] in constituents]
    tags: dict[str, list[str]] = {}
    if in_window:
        top_streak = max(e["streak"] for e in in_window)
        if top_streak >= 2:  # 1板不叫高度核心
            for e in in_window:
                if e["streak"] == top_streak:
                    tags.setdefault(e["symbol"], []).append(f"{top_streak}板高度核心")
    ranked = sorted(
        ((sym, amt) for sym, amt in amount_map.items() if sym in constituents),
        key=lambda kv: -kv[1],
    )[:top_n]
    for sym, amt in ranked:
        if amt > 0:
            tags.setdefault(sym, []).append("板内成交额前3")
    return tags


def evaluate_pullback(rows: list[dict], symbol: str,
                      last_pool: dict | None = None) -> dict | None:
    """核心票浅回调判定（纯函数，单测入口）。rows=升序日线(qfq)字典列表。

    返回指标 dict 或 None。末板健康（last_pool 携带该票最近涨停的换手/开板）
    不满足直接 None——高换手多开板的"核心"是分歧票不是核心。
    """
    if len(rows) < 20:
        return None
    closes = [float(r["close"]) for r in rows]
    highs = [float(r["high"]) for r in rows]
    close = closes[-1]
    high_core = max(highs[-CORE_WINDOW:])
    if high_core <= 0:
        return None
    pullback = (close / high_core - 1) * 100
    if pullback > MAX_PULLBACK or pullback < MIN_PULLBACK:
        return None
    ma10 = sum(closes[-10:]) / 10
    if close < ma10:
        return None
    if last_pool is not None:
        if float(last_pool.get("turnover") or 0) > MAX_LAST_TURNOVER:
            return None
        if int(last_pool.get("opens") or 0) > MAX_LAST_OPENS:
            return None
    vol5 = sum(float(r["vol"]) for r in rows[-5:]) / 5
    vol20 = sum(float(r["vol"]) for r in rows[-20:]) / 20
    vr = vol5 / vol20 if vol20 > 0 else 0.0
    return {
        "pullback": round(pullback, 1),
        "off_high_10d": round((close / high_core - 1) * 100, 1),
        "close": round(close, 2),
        "ma10": round(ma10, 2),
        "vol_ratio": round(vr, 2),
    }


# ---------------- 扫描 ----------------

def scan_mainline_pullback(td_compact: str) -> dict:
    """主线/回流家族核心票 × 浅回调。"""
    td_iso = compact_to_iso(td_compact)
    boards = _universe_boards(td_iso, CORE_BOARD_STATES)
    # F3（2026-09-08 外部审查）：板内成交额前 N 与核心口径用每板完整成分，
    # 不用展示归属去重表；同票跨板只在出票层去重
    by_board = board_full_members(boards, td_iso)
    all_members = set().union(*(i["members"] for i in by_board.values())) if by_board else set()
    funnel = {"boards": len(boards),
              "universe": len(all_members),
              "core": 0, "matched": 0}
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

    mv_map = bulk_mv_and_names(td_compact, expected_codes=panel.loc[panel["date"].eq(td_compact), "ts_code"])
    hist, pool_days_covered = _pool_history(td_iso)
    # P1-2（2026-09-24 审查）：核心窗退化必须留痕——存档断层后重启时
    # 「高度核心」可能在残窗上认定，funnel 透出覆盖天数供前端/日志判读
    funnel["pool_days_covered"] = pool_days_covered
    if pool_days_covered < CORE_WINDOW:
        logger.warning(
            "pullback_pool_window_degraded date=%s covered=%s/%s —— "
            "高度核心认定在残窗上进行",
            td_iso, pool_days_covered, CORE_WINDOW,
        )

    # 板内成交额（今日，亿元）
    amount_today: dict[str, float] = {}
    for code, grp in panel.groupby("ts_code"):
        if str(grp["date"].iloc[-1]) != td_compact:
            continue
        sym = str(code).split(".")[0]
        if sym in all_members:
            amount_today[sym] = float(grp["amount"].iloc[-1]) / 1e5  # 千元→亿

    for sector, board_info in by_board.items():
        members = board_info["members"]
        core = select_core_symbols(hist, members, amount_today)
        funnel["core"] += len(core)
        for sym, tags in core.items():
            grp = panel[panel["ts_code"].str.startswith(sym + ".")]
            if grp.empty:
                continue
            code = str(grp["ts_code"].iloc[0])
            info = mv_map.get(str(code)) or {}
            cmv = info.get("circ_mv") or 0
            name = info.get("name") or ""
            if not name or cmv < MIN_CIRC_MV or cmv > MAX_CIRC_MV:
                continue
            if is_stock_excluded(sym, name):
                continue
            rows = grp.to_dict("records")
            if str(rows[-1].get("date")) != str(td_compact):
                continue  # 当日停牌旧信号不记今日票
            # 当日未涨停（涨停不追）
            pre = float(rows[-2]["close"]) if len(rows) >= 2 else 0.0
            if pre > 0 and is_close_limit(sym, float(rows[-1]["close"]), pre):
                continue
            last_pool = next(
                ({"turnover": e["turnover"], "opens": e["opens"]}
                 for e in hist if e["symbol"] == sym),
                None,
            )
            metrics = evaluate_pullback(rows, sym, last_pool)
            if metrics is None:
                continue
            funnel["matched"] += 1
            results.append({
                "code": sym, "name": name, "sector": sector,
                "tags": tags, **metrics,
                "circ_mv": round(cmv, 0),
            })

    results.sort(key=lambda p: (-len(p["tags"]), -p["vol_ratio"]))
    results = dedup_picks_by_board(
        results, {sector: info["rank"] for sector, info in by_board.items()},
    )
    return {"date": td_iso, "funnel": funnel,
            "results": results[:MAX_DAILY_PICKS]}


# ---------------- 入库 ----------------

SCREENER_DESC = (
    "主线/回流家族核心票浅回调右侧低吸(9/6淘股吧年赛头部交割还原:来无影+287%近30日"
    "+69%'主线核心反复震荡低吸'/见山1999+359%三票篮子滚动——与#13深跌左侧互补,"
    "头部选手主食形态)：核心=近60日板内最高板(高度,2026-10-09拍板10→60,回测全面占优)"
    "∪当日板内成交额前3(地位)；"
    "回调5%~15%(距10日高点)+收盘≥MA10+当日未涨停(不追)+末板健康(换手≤20%且开板"
    "<5次,#18断板口径)+流通市值30~300亿(中大市值核心画像)；情绪门控+姿态≥试错；"
    "次日收盘卖出沪深300超额(T+1口径,2026-10-24)；"
    "预注册:n≥30胜率≥50%超额+1%转正/<45%证伪归档；价格前复权"
)


def _ensure_screener() -> int:
    return ensure_screener(
        SCREENER_NAME, SCREENER_DESC,
        hold_days=HOLD_DAYS, target_pct=TARGET_PCT, benchmark=BENCHMARK, sort_order=14,
    )


def sync_mainline_pullback_today(trade_date_compact: str | None = None) -> dict:
    """主入口：情绪门控+姿态闸 → 核心票浅回调扫描入库+前向评估。"""
    import battle_plan
    import market_verdict

    # 只信调度链传入的 compact（2026-09-10 钳日事故，同 #13）：重解析会被 tushare
    # 指数发布闸钳回昨日，显式传参=调用方对日期负责，无参才保守解析
    td = trade_date_compact or tc.resolve_trade_date(None, force=True)
    td_iso = compact_to_iso(td)

    def _blocked(reason: str) -> dict:
        sid = _ensure_screener()
        logger.info("mainline_pullback_blocked date=%s reason=%s", td_iso, reason)
        return {"date": td_iso, "screener_id": sid, "added": 0, "total": 0,
                "skipped_reason": reason, "funnel": {}, "new_picks": []}

    gate = sentiment_gate_retryable(td_iso)
    if not gate.get("ok"):
        return _blocked(f"情绪门控拦截：{gate.get('reason')}")
    verdict = market_verdict.get_market_verdict(td_iso)
    # 判词日期守卫（2026-09-10 钳日事故）：get_market_verdict 内部 resolve 非
    # force，备源先行窗内返回上一日判词——昨日姿态闸今日票，日期不符抛错重试
    require_verdict_date(td_iso, verdict)
    posture = str(verdict.get("posture_class") or "")
    tier = battle_plan._TIER_BY_POSTURE.get(posture, 0)
    # 影子轨（2026-09-16 拍板A）：防守日不再直接拦截——继续扫描、票面标「影子·」，
    # 结算照常、主口径统计剔除（note 前缀分轨，同「旧规·」先例）。低吸器的边际
    # 恰在弱势段（9/16 审计：#20 弱势档 56%/+2.30），防御段样本由此开始积累
    shadow = tier < 1

    # ensure 先于扫描（6ef64f1 家族同款）：scan 抛异常时 desc/参数仍刷新
    sid = _ensure_screener()
    scan = scan_mainline_pullback(td)
    picks = scan["results"]

    with closing(get_conn()) as conn:
        replace_today_picks(
            sid, td_iso, picks,
            lambda p: (
                p["code"], p["name"], p["close"], td_iso,
                (f"{SHADOW_PREFIX if shadow else ''}"
                 f"{'·'.join(p['tags'])}·距10日高点{p['pullback']:.0f}%·"
                 f"MA10上方·量比{p['vol_ratio']}·市值{p['circ_mv']:.0f}亿·"
                 f"回调不破MA10持有,破位即弃"),
                p["sector"], "回调低吸",
            ),
            conn,
        )
        evaluate_in_progress(sid, HOLD_DAYS, td_iso, BENCHMARK, conn, "mainline_pullback")
        total = count_picks(sid, conn)

    logger.info("mainline_pullback_synced date=%s added=%s total=%s shadow=%s funnel=%s",
                td_iso, len(picks), total, shadow, scan["funnel"])
    return {
        "date": td_iso, "screener_id": sid, "added": len(picks), "total": total,
        "shadow": shadow,
        "funnel": scan["funnel"],
        "new_picks": [
            {"symbol": p["code"], "name": p["name"], "sector": p["sector"],
             "entry_close": p["close"], "pullback": p["pullback"],
             "vol_ratio": p["vol_ratio"], "circ_mv": p["circ_mv"],
             "risk_level": "回调低吸"}
            for p in picks
        ],
    }


if __name__ == "__main__":
    import sys, json as _json
    date = sys.argv[1] if len(sys.argv) > 1 else None
    print(_json.dumps(sync_mainline_pullback_today(date), ensure_ascii=False, indent=2))
