"""联动雷达·主线三分类决策板：前几天涨 × 今天涨 × 今天跌 的前因后果视图。

口径（测试先行，tests/test_linkage_radar_board.py 为准）：
- 数据源：sector_radar_history 每日 ready 快照 payload 的 items[]（只读）；
- 前几天 = 最新交易日之前的前 LOOKBACK_SESSIONS-1 个交易日（默认 6 日窗口取前 5），
  early_pct = 前几日涨幅均值，today_pct = 最新交易日涨幅；
- 三分类（纯函数 classify_sectors，阈值单一定义处）：
  · A 主线延续：early_pct >= MAINLINE_EARLY_PCT 且 today_pct >= CONTINUE_TODAY_PCT；
  · B 高位分歧（退潮警戒）：early_pct >= RISK_EARLY_PCT 且 today_pct <= RISK_TODAY_PCT；
  · C 新启动（补涨候选）：early_pct <= NEWSTART_EARLY_PCT 且 today_pct >= NEWSTART_TODAY_PCT；
  · 其余今日下跌者列为 weak（弱者剔除，不算风险信号）；
- 传导对：复用 sector_linkage.get_linkage_overview 的 pairs（板块级传导结构），
  逐对标注领涨板今日涨幅、滞后板今日涨幅、领涨板近 lag 日内是否已点火
  （pct_chg >= 领涨闸 1.5%）与剩余兑现倒计时（lag - 距最近点火日）；
- 卡位票：screener_picks 中「补涨·卡位轮动」最新 pick_date 的票，
  标注其板块是否落在 A 类主线内（主线内的卡位票优先级最高）。

决策用法（页面上按此叙事）：
  A 类确认主线健康 → 传导对找「火还没烧完」的跟随板块 →
  在跟随/A类板块里买刚启动的卡位票 → B 类出现即整链减仓。
"""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from contextlib import closing

import sector_linkage
import concept_overlay
import tushare_client
import watchlist_monitor
from sector_linkage import LEAD_THRESHOLD_PCT as LEAD_FIRE_PCT  # 点火闸单一定义处（P2-1，防两处漂移）
from sector_family import is_statistical_sector
from db import get_conn

logger = logging.getLogger("linkage_radar_board")

# ---------------- 口径常量（单一定义处） ----------------
LOOKBACK_SESSIONS = 6        # 分类窗口（含最新日）
MAINLINE_EARLY_PCT = 0.8     # A类：前几日均值下限
CONTINUE_TODAY_PCT = 0.0     # A类：今日仍涨下限
RISK_EARLY_PCT = 0.5         # B类：前几日均值下限（曾强）
RISK_TODAY_PCT = -0.5        # B类：今日转跌上限
NEWSTART_EARLY_PCT = 0.3     # C类：前几日均值上限（没动过）
NEWSTART_TODAY_PCT = 1.0     # C类：今日启动下限（有力度）
NEWSTART_EXCESS_PCT = 0.5    # C类：今日涨幅须超最新池中位数（防普涨日灌票）
OVERVIEW_MAINLINE_STATE = "mainline"  # 盘面总览「主线确认」判词（去重终裁 2026-10-26）
MAX_BUCKET_OUT = 8           # 每类榜单容量
MAX_PAIRS_OUT = 6            # 传导对标注容量
MAX_PLAN_STOCKS = 12         # 明日计划票容量
LAGGARD_SCREENER_NAME = "补涨·卡位轮动"
CACHE_TTL_SECONDS = 10 * 60  # 结果缓存 TTL（按日派生内容）

_cache: dict[str, tuple[float, dict]] = {}


def _load_snapshots(
    n: int = LOOKBACK_SESSIONS, *, before_date: str | None = None
) -> list[dict]:
    """取 cutoff 前最近 n 个 ready close 快照，按日期升序返回。

    返回项：{"trade_date", "items": {sector: item_dict}}。
    """
    query = (
        "SELECT trade_date, payload FROM sector_radar_history "
        "WHERE status='ready' AND snapshot_key='close'"
    )
    params: list[object] = []
    if before_date:
        query += " AND trade_date < ?"
        params.append(before_date)
    query += " ORDER BY trade_date DESC LIMIT ?"
    params.append(n)
    with closing(get_conn()) as conn:
        rows = conn.execute(query, params).fetchall()
    out: list[dict] = []
    for trade_date, payload in rows:
        try:
            items = json.loads(payload).get("items", [])
        except (TypeError, ValueError):
            logger.warning("快照解析失败 date=%s，跳过", trade_date)
            continue
        out.append({"trade_date": trade_date, "items": {it["sector"]: it for it in items if it.get("sector")}})
    out.reverse()  # 升序：旧 → 新
    return out


def _pool_median(snapshots: list[dict]) -> float | None:
    """最新快照池内 pct_chg 中位数（奇数取中间，偶数取中间均值）。"""
    if not snapshots:
        return None
    pool_pcts = sorted(
        v
        for sector, item in snapshots[-1]["items"].items()
        if not is_statistical_sector(sector)
        for v in (item.get("pct_chg"),)
        if v is not None
    )
    n = len(pool_pcts)
    if n == 0:
        return None
    return pool_pcts[n // 2] if n % 2 == 1 else (pool_pcts[n // 2 - 1] + pool_pcts[n // 2]) / 2


def classify_sectors(snapshots: list[dict]) -> list[dict]:
    """纯函数：快照序列 → 板块三分类记录。

    输入 snapshots 为升序（末位=最新交易日）。每条输出：
    {sector, early_pct, today_pct, prev_pct, lifecycle, decision_state, bucket, dropped}
    bucket ∈ {"mainline", "risk", "new_start", "weak", "flat"}。

    掉池口径（终审拍板 2026-10-26）：只认**昨日在池、今日不在池**的
    板块（新鲜退出=退潮形态）；今日与昨日都不在池的直接跳过——
    一周前出现过一次的旧板块不算信号，否则 risk 桶被并集灌爆、
    天天误报退潮。掉池进 risk 还需 prev_pct 非空（昨日确有涨幅值），
    只靠在池那几天的均值不能单算前强。

    与盘面总览统一口径（去重终裁 2026-10-26）：
    - A 类 = 总览判词 decision_state=="mainline"（主线确认）∩ 前 5 日强 ∩ 今涨，
      不再自设一套主线判则，两页结论不再打架；
    - C 类排除总览已判主线的板块（否则一边说补涨候选、一边说主线确认），
      被排除者落 flat；总览判主线但前 5 日不强的，也不进 A，按原分支下判。
    """
    if not snapshots:
        return []
    latest = snapshots[-1]
    early_snaps = snapshots[:-1]
    last_items = early_snaps[-1]["items"] if early_snaps else {}
    pool_median = _pool_median(snapshots)  # 普涨日的启动闸基准
    # 并集保持确定性顺序（按板块名排序）
    universe = sorted({
        sector
        for snap in snapshots
        for sector in snap["items"]
        if not is_statistical_sector(sector)
    })
    records: list[dict] = []
    for sector in universe:
        item = latest["items"].get(sector)
        in_yesterday = sector in last_items
        if item is None and not in_yesterday:
            # 昨日也不在池：非新鲜退出，不产生任何信号
            continue
        today_pct = item.get("pct_chg") if item else None
        early_values: list[float] = []
        prev_pct = None
        for snap in early_snaps:
            v = snap["items"].get(sector, {}).get("pct_chg")
            if v is None:
                continue
            early_values.append(v)
            if in_yesterday and snap is early_snaps[-1]:
                prev_pct = v
        if not early_values:
            # 仅今日出现（首日新入池）：无历史基线，与雷达 V3 口径一致不入分类。
            continue
        early_pct = sum(early_values) / len(early_values)
        dropped = item is None
        excess_pct = round(today_pct - pool_median, 2) if (today_pct is not None and pool_median is not None) else None
        overview_state = (item.get("decision_state") or "") if item else ""
        overview_mainline = overview_state == OVERVIEW_MAINLINE_STATE
        if dropped:
            # 新鲜掉池：前强（均值达标且昨日有值）→ risk；否则不进展示桶。
            strong = early_pct >= RISK_EARLY_PCT and prev_pct is not None
            bucket = "risk" if strong else "flat"
        elif today_pct is None:
            # 池内但缺今日涨幅（快照字段缺失）：不参与三分类比较，降级 flat（2026-10-26 去重轮终裁）
            bucket = "flat"
        elif overview_mainline and early_pct >= MAINLINE_EARLY_PCT and today_pct >= CONTINUE_TODAY_PCT:
            # A 类 = 盘面总览「主线确认」∩ 前 5 日强 ∩ 今涨（去重终裁）
            bucket = "mainline"
        elif early_pct >= RISK_EARLY_PCT and today_pct <= RISK_TODAY_PCT:
            bucket = "risk"
        elif (
            early_pct <= NEWSTART_EARLY_PCT
            and today_pct >= NEWSTART_TODAY_PCT
            and excess_pct is not None
            and excess_pct >= NEWSTART_EXCESS_PCT
            and not overview_mainline  # C 类排除总览已判主线（去重终裁），被排除者落 flat
        ):
            bucket = "new_start"
        elif today_pct is not None and today_pct < 0:
            bucket = "weak"
        else:
            bucket = "flat"
        records.append({
            "sector": sector,
            "early_pct": round(early_pct, 2),
            "today_pct": today_pct,
            "prev_pct": prev_pct,
            "excess_pct": None if dropped else excess_pct,
            "lifecycle": (item.get("lifecycle") or "") if item else "",
            "lifecycle_label": (item.get("lifecycle_label") or "") if item else "",
            "decision_state": (item.get("decision_state") or "") if item else "",
            "decision_label": (item.get("decision_label") or "") if item else "",
            "bucket": bucket,
            "dropped": dropped,
        })
    return records


def _annotate_pairs(
    records: list[dict], snapshots: list[dict], *, before_date: str | None = None
) -> list[dict]:
    """给传导对标注今日两侧涨幅、点火状态与兑现倒计时。"""
    if not snapshots:
        return []
    latest = snapshots[-1]
    dates_desc = [s["trade_date"] for s in snapshots][::-1]  # 新 → 旧
    by_sector = {r["sector"]: r for r in records}
    pairs_out: list[dict] = []
    try:
        if before_date:
            series, _ = sector_linkage.load_sector_pct_series(before_date=before_date)
            pairs = sector_linkage.build_conduction_pairs(series)
        else:
            overview = sector_linkage.get_linkage_overview(latest["trade_date"])
            pairs = overview.get("pairs") or []
    except Exception:
        logger.warning("传导榜读取失败（决策板降级为不含传导标注）", exc_info=True)
        pairs = []
    for pair in pairs[:MAX_PAIRS_OUT]:
        leader, follower = pair.get("leader"), pair.get("follower")
        lag = int(pair.get("best_lag") or 0)
        leader_today = latest["items"].get(leader, {}).get("pct_chg")
        follower_today = latest["items"].get(follower, {}).get("pct_chg")
        # 点火检测：领涨板在最近 lag 个交易日（含当日，当日=前因刚发生）
        # 是否有 pct_chg >= LEAD_FIRE_PCT；days_since_fire=0 即今日刚点火。
        days_since_fire = None
        for offset, date in enumerate(dates_desc):
            v = None
            for snap in snapshots:
                if snap["trade_date"] == date:
                    v = snap["items"].get(leader, {}).get("pct_chg")
                    break
            if v is not None and v >= LEAD_FIRE_PCT:
                days_since_fire = offset
                break
        fired = days_since_fire is not None and days_since_fire <= lag
        # 过期点火（days_since_fire > lag）不算兑现窗：countdown 置 None，
        # 避免「点火=False 但倒计时=-1」的自相矛盾输出。
        countdown = (lag - days_since_fire) if fired else None
        pairs_out.append({
            "leader": leader,
            "follower": follower,
            "lag": lag,
            "corr": pair.get("corr"),
            "follow_prob": pair.get("follow_prob"),
            "leader_today_pct": leader_today,
            "follower_today_pct": follower_today,
            "leader_fired": fired,
            "days_since_fire": days_since_fire,
            "countdown": countdown,
            "follower_bucket": by_sector.get(follower, {}).get("bucket", ""),
        })
    return pairs_out


def _latest_laggard_picks() -> dict:
    """「补涨·卡位轮动」最新 pick_date 的票 + 扫描器退役状态（P1-1）。

    扫描器 archived=1（C级退役，2026-09-16 拍板）时仍返回最后快照
    供审计，但前端必须按 retired 展示降级横幅、不再列票。
    """
    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT p.pick_date FROM screener_picks p JOIN screeners s ON s.id=p.screener_id "
            "WHERE s.name=? ORDER BY p.pick_date DESC LIMIT 1",
            (LAGGARD_SCREENER_NAME,),
        ).fetchone()
        if not row:
            return {"pick_date": "", "picks": [], "archived": False}
        pick_date = row[0]
        # archived 列防御式读取：旧库/测试夹具缺列时降级为未退役（P1-1）
        try:
            archived_row = conn.execute(
                "SELECT archived FROM screeners WHERE name=?", (LAGGARD_SCREENER_NAME,)
            ).fetchone()
            archived = bool(archived_row[0]) if archived_row else False
        except sqlite3.OperationalError:
            archived = False
        rows = conn.execute(
            "SELECT p.symbol, p.name, p.sector, p.entry_close, p.note, p.risk_level "
            "FROM screener_picks p JOIN screeners s ON s.id=p.screener_id "
            "WHERE s.name=? AND p.pick_date=? ORDER BY p.id",
            (LAGGARD_SCREENER_NAME, pick_date),
        ).fetchall()
    picks = [
        {
            "symbol": r["symbol"], "name": r["name"], "sector": r["sector"],
            "entry_close": r["entry_close"], "note": r["note"] or "",
            "risk_level": r["risk_level"] or "",
        }
        for r in rows
    ]
    return {"pick_date": pick_date, "picks": picks, "archived": archived}


def _expected_trade_date() -> str:
    """后端交易日历口径的期望收盘日；日历失败时返回空并关闭当日兜底/旧档警告。"""
    try:
        return tushare_client._format_date(tushare_client.resolve_calendar_trade_date(None))
    except Exception:
        logger.warning("决策板期望交易日解析失败", exc_info=True)
        return ""


def _ths_dde_fallback_for_sector(
    sector: str, trade_date: str, mainnet: dict[str, float]
) -> list[dict]:
    """当日 THS DDE 兜底；任一数据源缺档时该板块整体 fail-closed。"""
    try:
        board_code = sector_linkage.lookup_board_code_for_drilldown(sector)
        if not board_code:
            return []
        constituents = concept_overlay.get_board_constituents(board_code, trade_date)
        if not constituents:
            return []
        stocks: list[dict] = []
        for code in constituents:
            net_yuan = mainnet.get(str(code))
            name = tushare_client.get_stock_name(str(code))
            if net_yuan is None or not name:
                return []
            if net_yuan <= 0:
                continue
            stocks.append({
                "code": str(code),
                "name": name,
                "net_yi": round(net_yuan / 1e8, 3),
                "sector": sector,
                "fund_source": "ths_dde",
            })
        return sorted(stocks, key=lambda stock: -stock["net_yi"])
    except Exception:
        logger.warning("THS DDE计划票兜底失败 sector=%s date=%s", sector, trade_date, exc_info=True)
        return []


def _build_plan_stocks(
    mainline_names: list[str],
    snapshots: list[dict],
    pairs: list[dict],
    *,
    allow_current_day_fallback: bool = False,
) -> list[dict]:
    """明日计划票（终审契约 2026-10-26；口径统一 2026-10-26 复审）：

    - 源一：A 类主线板块的最新快照 top_contributors（source=mainline），
      主线宇宙 = A 榜展示的前 MAX_BUCKET_OUT 个（排序后截断）——与页面
      展示、盘中验证条（linkage_plan_check 消费同一批 view 列表）同源，
      杜绝「计划票来自 A 榜第 9 名开外、验证条却验不到」的口径漂移；
    - 源二：传导对 leader_fired 且 countdown>=1、且仍在池内的跟随板块
      的 top_contributors（source=follower）；
    - 同源按 net_yi 降序，主线源整体在前；按 code 去重（先到先得，
      因此主线的低 net_yi 票也会压过跟随的高 net_yi 重复票）；上限 12。
    """
    if not snapshots:
        return []
    latest_items = snapshots[-1]["items"]
    follower_names = [
        p["follower"] for p in pairs
        if p.get("leader_fired") and (p.get("countdown") or 0) >= 1 and p["follower"] in latest_items
    ]
    source_names = (("mainline", mainline_names), ("follower", follower_names))
    fallback_by_sector: dict[str, list[dict]] = {}
    if allow_current_day_fallback:
        missing_names = {
            name
            for _, names in source_names
            for name in names
            if not (latest_items.get(name) or {}).get("top_contributors")
        }
        if missing_names:
            mainnet = watchlist_monitor._ths_mainnet_map(snapshots[-1]["trade_date"])
            if mainnet is not None:
                fallback_by_sector = {
                    name: _ths_dde_fallback_for_sector(name, snapshots[-1]["trade_date"], mainnet)
                    for name in sorted(missing_names)
                }

    def contributors(names: list[str]) -> list[dict]:
        stocks: list[dict] = []
        for name in names:
            item = latest_items.get(name) or {}
            snapshot_contributors = item.get("top_contributors") or []
            if snapshot_contributors:
                for c in snapshot_contributors:
                    code = c.get("code")
                    if not code:
                        continue
                    stocks.append({
                        "code": code,
                        "name": c.get("name") or "",
                        "net_yi": c.get("net_yi"),
                        "sector": name,
                        "fund_source": "snapshot",
                    })
            else:
                stocks.extend(fallback_by_sector.get(name) or [])
        return sorted(stocks, key=lambda s: -(s["net_yi"] if s["net_yi"] is not None else -1e18))

    plan: list[dict] = []
    seen: set[str] = set()
    for source, names in source_names:
        for s in contributors(names):
            if s["code"] in seen:
                continue
            seen.add(s["code"])
            plan.append({**s, "source": source})
            if len(plan) >= MAX_PLAN_STOCKS:
                return plan
    return plan


def get_linkage_radar_board(trade_date: str | None = None) -> dict:
    """联动雷达决策板总装：三分类 + 传导对标注 + 卡位票。"""
    snapshots = _load_snapshots(before_date=trade_date)
    expected_trade_date = _expected_trade_date()
    if not snapshots:
        return {
            "available": False,
            "reason": "暂无雷达快照",
            "trade_date": "",
            "as_of": bool(trade_date),
            "as_of_date": trade_date or "",
            "expected_trade_date": expected_trade_date,
        }
    latest_date = snapshots[-1]["trade_date"]
    cache_key = f"{latest_date}:{trade_date or 'latest'}"
    now = time.time()
    cached = _cache.get(cache_key)
    if cached and now - cached[0] < CACHE_TTL_SECONDS:
        return cached[1]

    records = classify_sectors(snapshots)
    buckets: dict[str, list[dict]] = {"mainline": [], "risk": [], "new_start": [], "weak": []}
    for r in records:
        if r["bucket"] in buckets:
            buckets[r["bucket"]].append(r)
    buckets["mainline"].sort(key=lambda x: -(x["early_pct"] + (x["today_pct"] or 0)))
    # 掉出雷达的（today_pct=None）按最差处理：它们是退潮最强形态，排 risk 榜首
    buckets["risk"].sort(key=lambda x: ((x["today_pct"] if x["today_pct"] is not None else -99.0)) - x["early_pct"])
    buckets["new_start"].sort(key=lambda x: -x["today_pct"])
    buckets["weak"].sort(key=lambda x: x["today_pct"])

    pairs = _annotate_pairs(records, snapshots, before_date=trade_date)
    laggard = _latest_laggard_picks()
    picks = laggard["picks"]
    pick_date = laggard["pick_date"]
    # A 榜展示宇宙 = 排序后前 MAX_BUCKET_OUT；计划票主线源与验证条同用这份，
    # 三处（展示/计划票/盘中验证）板块宇宙单一定义（2026-10-26 复审 F1）。
    mainline_display = buckets["mainline"][:MAX_BUCKET_OUT]
    mainline_names = {r["sector"] for r in mainline_display}
    for p in picks:
        p["in_mainline"] = p.get("sector") in mainline_names

    view = {
        "available": True,
        "trade_date": latest_date,
        "window_sessions": len(snapshots),
        "mainline": mainline_display,
        "risk": buckets["risk"][:MAX_BUCKET_OUT],
        "new_start": buckets["new_start"][:MAX_BUCKET_OUT],
        "weak": buckets["weak"][:MAX_BUCKET_OUT],
        "transmission": pairs,
        "laggard_picks": {"pick_date": pick_date, "picks": picks, "archived": laggard.get("archived", False)},
        "counts": {k: len(v) for k, v in buckets.items()},
        "pool_median_pct": _pool_median(snapshots),
        "plan_stocks": _build_plan_stocks(
            [r["sector"] for r in mainline_display if not r.get("dropped")],
            snapshots,
            pairs,
            allow_current_day_fallback=(
                trade_date is None and expected_trade_date == latest_date
            ),
        ),
        "as_of": bool(trade_date),
        "as_of_date": trade_date or "",
        "expected_trade_date": expected_trade_date,
    }
    _cache[cache_key] = (now, view)
    return view
