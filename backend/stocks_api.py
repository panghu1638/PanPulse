"""行情相关接口：搜索、当日行情、K线、资金流。"""

# PEP 604 注解（X | None）惰性化：线上 venv 3.12 原生支持，系统 python3.9
# 会在定义期求值报 TypeError（2026-10-17 统一根治，3.12 零行为变化）
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Literal, Optional
from fastapi import APIRouter, Body, Depends, HTTPException, Path, Query, Request

import tushare_client as tc
import market_pulse
import radar_ledger
import sector_lifecycle
import sector_alias
import sector_linkage
import linkage_signals
import linkage_radar_board
import linkage_plan_check
import linkage_fund_radar
import theme_watch_registry
from local_security import require_local_write
from seat_scope import DEFAULT_WINDOW_DAYS as SEAT_WINDOW_DAYS
from seat_scope import MAX_WINDOW_DAYS as SEAT_MAX_WINDOW_DAYS

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/market/overview")
def market_overview(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，自动回退到最近交易日"),
):
    """市场宽度、成交额及行业强弱。"""
    try:
        return sector_alias.decorate_response(tc.get_market_overview_resilient(date))
    except tc.TushareTokenRequiredError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception:
        logger.exception("获取市场概览失败")
        raise HTTPException(status_code=500, detail="获取市场概览失败，请稍后重试")


@router.get("/market/pulse")
def market_pulse_history(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，自动回退到最近交易日"),
    days: int = Query(20, ge=5, le=60),
):
    """近 N 个交易日的市场脉搏序列：涨跌停、连板高度、宽度、量能与判词预案。"""
    try:
        return market_pulse.get_market_pulse(date, days)
    except tc.TushareTokenRequiredError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception:
        logger.exception("获取市场脉搏失败")
        raise HTTPException(status_code=500, detail="获取市场脉搏失败，请稍后重试")


@router.get("/market/tgb-intraday")
def tgb_intraday_snapshot(
    refresh: bool = Query(False, description="盘中窗口内惰性补一轮蒸馏（跳过语义层）"),
):
    """淘股吧题材淘金·盘中买点快照：最近一轮题材榜 + 当日全部买点信号。

    refresh=True 且处于盘中窗口时惰性补采一轮（不带 openclaw 语义层防请求
    阻塞，叙述由调度轮补齐）；非窗口或上一轮还在跑时直接读库。
    """
    try:
        import tgb_intraday_distiller

        if refresh and tgb_intraday_distiller.is_intraday_window():
            tgb_intraday_distiller.sync_intraday(push=False, distill=False)
        return tgb_intraday_distiller.get_intraday_snapshot()
    except Exception:
        logger.exception("获取淘股吧盘中蒸馏失败")
        raise HTTPException(status_code=500, detail="获取淘股吧盘中蒸馏失败")


@router.get("/market/opening-dashboard")
def market_opening_dashboard(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，默认最新有档日"),
):
    """开盘决策仪表盘：情绪周期四数+近12日趋势、题材聚集轮动、断板高危名单。

    全部读本地库（tushare 涨停日档 + 东财池明细），无网络依赖。
    """
    try:
        import sentiment_cycle

        return sentiment_cycle.get_opening_dashboard(date)
    except Exception:
        logger.exception("获取开盘决策仪表盘失败")
        raise HTTPException(status_code=500, detail="获取开盘决策仪表盘失败，请稍后重试")


@router.get("/market/verdict")
def market_verdict_view(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，自动回退到最近交易日"),
):
    """大盘判词（两层）：情绪相位+趋势环境、姿态与解锁条件、姿态战绩与相位迁移统计。"""
    try:
        import market_verdict

        return market_verdict.get_market_verdict(date)
    except Exception:
        logger.exception("获取大盘判词失败")
        raise HTTPException(status_code=500, detail="获取大盘判词失败，请稍后重试")


@router.get("/market/gps")
def market_gps_view(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，缺省=最新有档日"),
):
    """市场GPS：情绪相位罗盘（market_pulse_history 判词列权威源）+ 相似日推演
    Top5 + 判词验收聚合 + coverage。纯读本地表，无写操作。"""
    try:
        import market_gps

        return market_gps.get_market_gps(date)
    except Exception:
        logger.exception("获取市场GPS失败")
        raise HTTPException(status_code=500, detail="获取市场GPS失败，请稍后重试")


@router.get("/market/skyeye")
def market_skyeye_feed(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，缺省=最新有档日"),
    kinds: Optional[str] = Query(
        None,
        description="逗号分隔事件类型过滤（auction/limit/broken/reseal/sector/push），缺省=全部",
    ),
):
    """天眼流：全市场异动事件时间线（竞价抢筹/新涨停/炸板/回封/板块新起·接力/推票首见）。

    纯读本地表（三池5分钟桶/竞价行/推票台账）零上游采集；历史可回放，
    超保留窗或缺档的 kind 在 kinds_coverage 显性标注，全部不可用时返回
    同构 degraded payload（不伪造事件）。
    """
    import skyeye_feed

    try:
        return skyeye_feed.get_skyeye_feed(date, kinds)
    except ValueError as invalid_kind:
        raise HTTPException(status_code=400, detail=str(invalid_kind))
    except Exception:
        logger.exception("获取天眼流失败")
        raise HTTPException(status_code=500, detail="获取天眼流失败，请稍后重试")


@router.get("/market/battle-plan")
def market_battle_plan_view(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，自动回退到最近交易日"),
):
    """今日作战单：大盘姿态×主线判词×游资合力的读取层交集，含执行档位盖帽与逆势主线。"""
    try:
        import battle_plan

        return sector_alias.decorate_response(battle_plan.get_battle_plan(date))
    except Exception:
        logger.exception("获取作战单失败")
        raise HTTPException(status_code=500, detail="获取作战单失败，请稍后重试")


@router.get("/market/decision-workbench")
def market_decision_workbench(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，自动回退到最近交易日"),
):
    """后端判词工作台：判词、生命周期、分歧质检、退潮前兆、战绩与联动标记。"""
    try:
        import decision_engine

        return sector_alias.decorate_response(decision_engine.get_decision_workbench(date))
    except Exception:
        logger.exception("获取判词工作台失败")
        raise HTTPException(status_code=500, detail="获取判词工作台失败，请稍后重试")


@router.get("/market/sector-balance-timeline")
def market_sector_balance_timeline(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，默认最新板块快照日"),
    mode: str = Query("full", description="full=26档全量 | intraday_delta=盘中轻量边际增量"),
):
    """板块多空制衡力场（Balance Bubbles）只读 26 档分时快照与峰谷回落聚合。

    纯读本地 reviews.db（market_sector_snapshots + market_limit_snapshots），零外部源。
    mode=full：26 档全量（主页原版，缓存键 sector-balance-timeline:* 不变）；
    mode=intraday_delta：盘中特别版精简载荷（最新有效帧 + 近 20 分钟边际，单次 JSON < 60KB）。
    """
    resolved_mode = mode if isinstance(mode, str) else "full"
    if resolved_mode not in ("full", "intraday_delta"):
        raise HTTPException(status_code=400, detail="mode 仅支持 full 或 intraday_delta")
    try:
        import sector_balance_timeline

        if resolved_mode == "intraday_delta":
            payload = sector_balance_timeline.get_intraday_balance_delta(date)
        else:
            # 原版路径原样保留：仅传位置参数 date，不追加关键字（既有单测直接调用兼容）
            payload = sector_balance_timeline.get_sector_balance_timeline(date)
        return sector_alias.decorate_response(payload)
    except ValueError as invalid:
        raise HTTPException(status_code=400, detail=str(invalid))
    except Exception:
        logger.exception("获取板块多空制衡时序失败")
        raise HTTPException(status_code=500, detail="获取板块多空制衡时序失败，请稍后重试")


@router.get("/market/verification-matrix")
def market_verification_matrix(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，自动回退到最近交易日"),
):
    """03 核验矩阵：02 参与向（可攻/试错）× 风格/板块/个股/数据四层 + 异动发现（描述性，不构成买点）。"""
    try:
        import verification_matrix

        return sector_alias.decorate_response(verification_matrix.build_verification_matrix(date))
    except Exception:
        logger.exception("获取核验矩阵失败")
        raise HTTPException(status_code=500, detail="获取核验矩阵失败，请稍后重试")


@router.get("/market/decision-history")
def market_decision_history(
    date: str = Query(..., description="YYYY-MM-DD"),
    days: int = Query(40, ge=5, le=120),
):
    """近 N 个已记录交易日的板块决策状态序列，用于主线生命周期档案。"""
    try:
        return sector_lifecycle.get_history(date, days)
    except Exception:
        logger.exception("获取板块状态历史失败")
        raise HTTPException(status_code=500, detail="获取板块状态历史失败，请稍后重试")


@router.post("/market/decision-history/capture")
def capture_decision_history(
    request: Request,
    payload: dict = Body(...),
):
    """落存一个交易日的板块决策状态（本地工作台自动上报）。"""
    require_local_write(request)
    try:
        recorded = sector_lifecycle.record_states(
            str(payload.get("trade_date") or ""),
            payload.get("items") or [],
        )
        return {"trade_date": payload.get("trade_date"), "recorded": recorded}
    except ValueError as invalid:
        raise HTTPException(status_code=422, detail=str(invalid))
    except Exception:
        logger.exception("落存板块状态失败")
        raise HTTPException(status_code=500, detail="落存板块状态失败，请稍后重试")


@router.get("/market/boards")
def market_boards():
    """热门行业、概念细分板块。"""
    try:
        return tc.get_market_boards()
    except Exception:
        logger.exception("获取细分板块失败")
        raise HTTPException(status_code=500, detail="获取细分板块失败，请稍后重试")


@router.get("/market/boards/{board_code}/stocks")
def market_board_stocks(
    board_code: str,
    limit: int = Query(12, ge=5, le=30),
):
    """指定细分板块的当日领涨个股。

    2026-12-09 L2 进化审 P0-1：当东财实时源冷却且本地成分无归档时，返回结构化
    降级空态（degraded=True, stocks=[]）而非抛 500 刷屏报错。
    """
    try:
        return tc.get_market_board_stocks(board_code, limit)
    except ValueError as invalid:
        raise HTTPException(status_code=400, detail=str(invalid))
    except RuntimeError as degraded_err:
        msg = str(degraded_err)
        if "板块成分无档" in msg or "cooldown" in msg.lower():
            clean_code = str(board_code or "").upper().strip()
            logger.warning("market_board_stocks_degraded_empty board=%s detail=%s", clean_code, msg)
            return {
                "board_code": clean_code,
                "total": 0,
                "stocks": [],
                "source": "unavailable",
                "degraded": True,
                "detail": "实时源冷却且本地成分无归档，暂无法展开该板成分股",
            }
        logger.exception("获取板块个股失败")
        raise HTTPException(status_code=500, detail="获取板块个股失败，请稍后重试")
    except Exception:
        logger.exception("获取板块个股失败")
        raise HTTPException(status_code=500, detail="获取板块个股失败，请稍后重试")


def _overlay_limit_pool_boards(pool: dict) -> None:
    """涨停池板块归属：当日同线聚集口径（实现见 concept_overlay.overlay_limit_pool_boards）。

    壳行业票（莲花控股·食品壳跟算力）显示概念名的目标不变，但证据换成
    池内聚集：旧的家族 diff 改判在涨停池几乎票票触发（涨停普遍 +10%），
    单板自家族（北交所概念/央国企改革/啤酒概念）以微弱正涨幅即可赢得
    改判——8/20 京投发展·北交所概念等六票实锤。只读概念缓存，冷缓存
    自然回退行业口径，不发起网络请求，接口延迟不受影响。个股覆盖表
    生效中的 symbol 传给 overlay 保护：身份已人工拍板，概念簇不得抢走
    （8/26 同宇新材/上海洗霸错位案）。
    """
    try:
        raw_date = str(pool.get("trade_date") or "")
        if not raw_date:
            return
        td_iso = (
            f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:8]}"
            if "-" not in raw_date else raw_date
        )
        member_boards: set[str] = set()
        try:
            import decision_engine
            _, members = decision_engine._family_tables(td_iso)
            for boards in (members or {}).values():
                member_boards.update(boards or [])
        except Exception:
            logger.exception("涨停池富化成员板预热失败")
        import concept_overlay
        protected_symbols: set[str] = set()
        try:
            protected_symbols = set(tc.active_stock_override_symbols(td_iso))
        except Exception:
            logger.exception("涨停池覆盖保护集预热失败")
        concept_overlay.overlay_limit_pool_boards(pool, td_iso, member_boards, protected_symbols)
    except Exception:
        logger.exception("涨停池板块富化失败")


def _archived_limit_pool_fallback(date: str | None, direction: str, limit: int) -> dict | None:
    """显式历史日期的本地存档兜底；无 date 或无存档返回 None。

    存档是收盘终态（含概念富化），source 标 local_archive，
    调用方据此跳过重复富化。
    """
    if not date:
        return None
    raw = str(date)[:10]
    td_iso = raw if "-" in raw else f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}"
    try:
        import limit_pool_details

        stocks = limit_pool_details.load_pool(td_iso, direction)
    except Exception:
        logger.exception("读取涨停池存档失败 date=%s direction=%s", td_iso, direction)
        return None
    if not stocks:
        return None
    return {
        "trade_date": td_iso,
        "direction": direction,
        "total": len(stocks),
        "stocks": stocks[:limit],
        "source": "local_archive",
    }


def _prev_open_trade_date(requested_iso: str | None) -> str:
    """请求日的上一开市日（ISO）：竞价窗「昨日断板高危」与新旧对照条的锚点。

    前端原用自然日减一＋后端回退解析，周一/节假日语义靠碰巧对（盘中节奏
    审查 2026-09-10 方案2）；交易日历一次说清。相对「请求日」而非池归属日
    计算——竞价窗内 9:25 后端切日时池归属从昨日跳到今天，请求日语义全程
    稳定不跳变。无请求日按今天。
    """
    anchor = (requested_iso or datetime.now().strftime("%Y-%m-%d"))[:10]
    day_before = (datetime.strptime(anchor, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
    compact = tc.resolve_calendar_trade_date(day_before)
    return f"{compact[:4]}-{compact[4:6]}-{compact[6:]}"


def _limit_pool_response(date: str | None, direction: str, limit: int) -> dict:
    """单方向池：东财 live → 本地存档兜底 → 空池历史日存档兜底 → up 池板块富化。"""
    try:
        pool = tc.get_market_limit_pool(date, direction, limit)
    except Exception:
        # 东财断供（熔断或历史日期超出回看窗口）：依次回退本地收盘存档 → 当日 5 分钟桶末桶
        pool = _archived_limit_pool_fallback(date, direction, limit)
        if pool is None and date:
            try:
                import limit_pool_snapshots

                pool = limit_pool_snapshots.get_latest_bucket_pool(date[:10], direction, limit)
            except Exception:
                pool = None
        if pool is None:
            raise
    if not pool.get("total") and date:
        # 空池且是显式历史日期：大概率超出回看窗口，存档兜底
        archived = _archived_limit_pool_fallback(date, direction, limit)
        if archived is not None:
            pool = archived
    if direction == "up" and pool.get("source") != "local_archive":
        _overlay_limit_pool_boards(pool)
    _assign_digest_boards(pool, direction)
    return pool


def _assign_digest_boards(pool: dict, direction: str) -> None:
    """定格分组键 digest_board（实现见 concept_overlay.assign_digest_boards）。

    三池公共路径：失败只缺字段（前端回退旧分组），不阻断池数据。
    收盘存档已带的分组原样保留（收盘口径不回写）。
    """
    try:
        stocks = pool.get("stocks") or []
        raw_date = str(pool.get("trade_date") or "")
        if not stocks or not raw_date:
            return
        td_iso = raw_date if "-" in raw_date else f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:8]}"
        import concept_overlay
        import skyeye_feed

        protected: set[str] = set()
        if direction == "up":
            try:
                protected = set(tc.active_stock_override_symbols(td_iso))
            except Exception:
                logger.exception("定格分组覆盖保护集预热失败")
        concept_overlay.assign_digest_boards(
            stocks, td_iso, direction, skyeye_feed.load_ths_l1_map(td_iso), protected,
            keep_existing=pool.get("source") == "local_archive",
        )
    except Exception:
        logger.exception("定格分组富化失败 direction=%s", direction)


@router.get("/market/limit-pool")
def market_limit_pool(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，自动回退到最近交易日"),
    direction: str = Query("up", pattern="^(up|down|broken)$"),
    limit: int = Query(200, ge=10, le=1000),
):
    """真实涨停或跌停个股池，用于核心梯队和风险传导观察。"""
    try:
        pool = _limit_pool_response(date, direction, limit)
        try:
            pool["prev_trade_date"] = _prev_open_trade_date(date)
        except Exception:
            # 锦上添花字段，日历查询失败不毁主数据
            logger.exception("解析上一交易日失败，prev_trade_date 缺省")
            pool.setdefault("prev_trade_date", "")
        return pool
    except Exception:
        logger.exception("获取涨跌停个股池失败")
        raise HTTPException(status_code=500, detail="获取涨跌停个股池失败，请稍后重试")


@router.get("/market/limit-pools-bundle")
def market_limit_pools_bundle(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，自动回退到最近交易日"),
):
    """三池＋桶快照打包（2026-09-10 方案3）：盘中页每分钟轮询 4 请求并为 1。

    关键保证：三池与快照共用同一次交易日解析——9:25 切日瞬间不会出现
    涨停池已是今天、炸板池还是昨天的错配；并带 prev_trade_date（请求日的
    上一开市日，竞价窗全程稳定）。
    """
    try:
        import limit_pool_snapshots

        compact = tc.resolve_live_trade_date(date, force=True)
        trade_iso = f"{compact[:4]}-{compact[4:6]}-{compact[6:]}"
        pools = {direction: _limit_pool_response(trade_iso, direction, 1000) for direction in ("up", "down", "broken")}
        current_bucket = None
        if trade_iso == datetime.now().strftime("%Y-%m-%d"):
            current_bucket = limit_pool_snapshots.bucket_of()
        snapshots = limit_pool_snapshots.get_snapshot_view(trade_iso, current_bucket)
        try:
            prev_trade_date = _prev_open_trade_date(date)
        except Exception:
            logger.exception("打包接口解析上一交易日失败，prev_trade_date 缺省")
            prev_trade_date = ""
        return {
            "trade_date": trade_iso,
            "prev_trade_date": prev_trade_date,
            "up": pools["up"],
            "down": pools["down"],
            "broken": pools["broken"],
            "snapshots": snapshots,
        }
    except Exception:
        logger.exception("获取涨跌停三池打包失败")
        raise HTTPException(status_code=500, detail="获取涨跌停三池打包失败，请稍后重试")


@router.get("/market/limit-snapshots")
def market_limit_snapshots_view(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，自动回退到最近交易日"),
):
    """盘中5分钟桶快照：全天趋势序列 + 前一桶 diff 基线（供核心梯队徽章）。"""
    try:
        import limit_pool_snapshots

        compact = tc.resolve_live_trade_date(date, force=True)
        trade_iso = f"{compact[:4]}-{compact[4:6]}-{compact[6:]}"
        current_bucket = None
        if trade_iso == datetime.now().strftime("%Y-%m-%d"):
            current_bucket = limit_pool_snapshots.bucket_of()
        return limit_pool_snapshots.get_snapshot_view(trade_iso, current_bucket)
    except Exception:
        logger.exception("获取涨跌停池快照失败")
        raise HTTPException(status_code=500, detail="获取涨跌停池快照失败，请稍后再试")


@router.get("/market/seal-decay")
def market_seal_decay(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，自动回退到最近交易日"),
    size: int = Query(10, ge=1, le=30),
):
    """涨停封单衰减榜：仍在池票的封单较全天峰值缩水排行（准炸板前兆）。"""
    try:
        import limit_pool_snapshots

        compact = tc.resolve_live_trade_date(date, force=True)
        trade_iso = f"{compact[:4]}-{compact[4:6]}-{compact[6:]}"
        return limit_pool_snapshots.get_seal_decay_view(trade_iso, size)
    except Exception:
        logger.exception("获取封单衰减榜失败")
        raise HTTPException(status_code=500, detail="获取封单衰减榜失败，请稍后再试")


@router.get("/market/hot-money")
def market_hot_money(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，自动回退到最近交易日"),
    lookback: int = Query(6, ge=1, le=10),
):
    """公开归因游资席位的近期龙虎榜活动、超额战绩与明日清单。"""
    try:
        import hot_money

        return sector_alias.decorate_response(hot_money.get_hot_money_overview(date, lookback))
    except Exception:
        logger.exception("获取游资龙虎榜失败")
        raise HTTPException(status_code=500, detail="获取游资龙虎榜失败，请稍后重试")


@router.post("/market/hot-money/refresh")
def refresh_market_hot_money(
    request: Request,
    date: Optional[str] = Query(None, description="YYYY-MM-DD，自动回退到最近交易日"),
    lookback: int = Query(6, ge=1, le=10),
):
    """跳过等待窗口，立即重新核验指定交易日的龙虎榜。"""
    require_local_write(request)
    try:
        import hot_money

        return hot_money.refresh_hot_money_overview(date, lookback)
    except Exception:
        logger.exception("重新核验游资龙虎榜失败")
        raise HTTPException(status_code=500, detail="重新核验失败，请稍后重试")


# ---------------- 席位显微镜（10-01-seat-scope）：龙虎榜席位级自由查 ----------------

@router.get("/hot-money/seats")
def hot_money_seat_search(
    q: str = Query(..., description="席位名模糊匹配关键字（至少2字符）"),
    days: int = Query(SEAT_WINDOW_DAYS, ge=1, le=SEAT_MAX_WINDOW_DAYS,
                      description="统计窗口（交易日），默认120，上限=表保留期365"),
):
    """席位显微镜：席位名模糊匹配 → 候选列表（窗口内上榜统计 + 归因装饰）。"""
    try:
        import seat_scope

        return seat_scope.search_seats(q, days)
    except Exception:
        logger.exception("席位搜索失败 q=%s", q)
        raise HTTPException(status_code=500, detail="席位搜索失败，请稍后重试")


@router.get("/hot-money/seats/profile")
def hot_money_seat_profile(
    seat: str = Query(..., min_length=1, description="席位全名（候选列表返回的 seat 值）"),
    days: int = Query(SEAT_WINDOW_DAYS, ge=1, le=SEAT_MAX_WINDOW_DAYS,
                      description="统计窗口（交易日），默认120，上限=表保留期365"),
):
    """席位显微镜：席位档案（hot_money 画像口径统计 + 近期动向）。"""
    try:
        import seat_scope

        return seat_scope.get_seat_profile(seat, days)
    except Exception:
        logger.exception("获取席位档案失败 seat=%s", seat)
        raise HTTPException(status_code=500, detail="获取席位档案失败，请稍后重试")


@router.get("/hot-money/stocks/{code}/seats")
def hot_money_stock_seats(
    code: str,
    days: int = Query(SEAT_WINDOW_DAYS, ge=1, le=SEAT_MAX_WINDOW_DAYS,
                      description="统计窗口（交易日），默认120，上限=表保留期365"),
):
    """席位显微镜：个股反查——窗口内每次上榜的席位明细 + 跟踪高亮 + 合力标注。"""
    try:
        import seat_scope

        return seat_scope.get_stock_seats(code, days)
    except Exception:
        logger.exception("个股席位反查失败 code=%s", code)
        raise HTTPException(status_code=500, detail="个股席位反查失败，请稍后重试")


@router.get("/hot-money/tracked-seats")
def hot_money_tracked_seats_view(
    recent_days: int = Query(5, ge=1, le=30, description="速览窗口（交易日）"),
):
    """席位显微镜：跟踪席位聚合视图（近 N 日动向合并时间线）。"""
    try:
        import seat_scope

        return seat_scope.get_tracked_seats_view(recent_days)
    except Exception:
        logger.exception("获取跟踪席位视图失败")
        raise HTTPException(status_code=500, detail="获取跟踪席位视图失败，请稍后重试")


@router.post("/hot-money/tracked-seats", dependencies=[Depends(require_local_write)])
def hot_money_tracked_seat_add(payload: dict = Body(...)):
    """加入跟踪席位（幂等）：body 传 {"name": 席位全名, "note": 备注(可选)}。"""
    import seat_scope

    name = str((payload or {}).get("name") or "")
    note = str((payload or {}).get("note") or "")
    try:
        return seat_scope.add_tracked_seat(name, note)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:
        logger.exception("加入跟踪席位失败 name=%s", name)
        raise HTTPException(status_code=500, detail="加入跟踪席位失败，请稍后重试")


@router.delete("/hot-money/tracked-seats", dependencies=[Depends(require_local_write)])
def hot_money_tracked_seat_remove(
    seat: str = Query(..., description="席位全名（query 传参：席位名含路径分隔字符）"),
):
    """移出跟踪席位；不在名单时 404。"""
    import seat_scope

    try:
        return seat_scope.remove_tracked_seat(seat)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception:
        logger.exception("移出跟踪席位失败 seat=%s", seat)
        raise HTTPException(status_code=500, detail="移出跟踪席位失败，请稍后重试")


@router.get("/market/low-position-etfs")
def market_low_position_etfs(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，自动回退到最近交易日"),
    limit: int = Query(24, ge=10, le=40),
):
    """低位ETF修复触发、确认与次日承接验证。"""
    try:
        result = tc.get_low_position_etfs(date, limit)
    except Exception:
        logger.exception("获取低位ETF观察池失败")
        raise HTTPException(status_code=500, detail="获取低位ETF观察池失败，请稍后重试")
    return sector_alias.decorate_response(result)


@router.post("/market/low-position-etfs/capture")
def capture_low_position_etf_signals(
    request: Request,
    date: Optional[str] = Query(None, description="YYYY-MM-DD，自动回退到最近交易日"),
    limit: int = Query(24, ge=10, le=40),
):
    """显式捕获当日新触发的低位 ETF 雷达信号。"""
    require_local_write(request)
    try:
        result = tc.get_low_position_etfs(date, limit)
        captured = radar_ledger.record_fresh_signals(
            result.get("items", []),
            result.get("trade_date", ""),
        )
        return {"trade_date": result.get("trade_date", ""), "captured": captured}
    except Exception:
        logger.exception("捕获低位ETF信号失败")
        raise HTTPException(status_code=500, detail="捕获低位ETF信号失败，请稍后重试")


def _close_archive_snapshot(trade_date: str) -> dict | None:
    """盘面总览收盘口径（2026-11-03 用户拍板）：T 日收盘档（sector_radar_history），
    没有返回 None 由调用方走原路径；只在路由层生效，不改直连快照核心函数。"""
    if not trade_date:
        return None
    try:
        import sector_history

        archive = sector_history.get_close_snapshot(trade_date)
    except Exception:
        logger.warning("读取板块收盘档失败（回落原路径）", exc_info=True)
        return None
    return {**archive, "basis": "close_archive"} if archive else None


def _with_score_pctile(result: dict) -> dict:
    """03 明细表强度列：给 direct_sector_funds 挂截面百分位（观察字段，失败不拦主流程）。"""
    direct = result.get("direct_sector_funds")
    if not direct:
        return result
    try:
        import sector_radar_scoring

        return {**result, "direct_sector_funds": sector_radar_scoring.attach_score_pctile(direct)}
    except Exception:
        logger.warning("板块截面百分位计算失败（照常返回）", exc_info=True)
        return result


def _call_technology_flow_7d(date: Optional[str], *, skip_live_overlay: bool) -> dict:
    """调用 tc.get_technology_flow_7d，通过签名检查兼容 1 参单测 mock（不吞内部 TypeError）。"""
    if not skip_live_overlay:
        return tc.get_technology_flow_7d(date)
    import inspect

    fn = tc.get_technology_flow_7d
    params = inspect.signature(fn).parameters
    supports_kw = (
        "include_live_overlay" in params
        or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    )
    if supports_kw:
        return fn(date, include_live_overlay=False)
    return fn(date)


@router.get("/market/technology-flow-7d")
def market_technology_flow_7d(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，自动回退到最近交易日"),
    basis: Optional[Literal["close"]] = Query(None, description="close=有T日收盘档则用收盘档替换直连快照（盘面总览复盘口径）"),
):
    """科技六方向与防守八方向的7个交易日资金跷跷板。"""
    try:
        # 2026-12-22 L2 进化审：basis=close 且该日已有收盘档时直接跳过东财 live overlay，
        # 避免先打一遍东财直连快照再被收盘档覆盖丢弃。
        pre_archive = (
            _close_archive_snapshot(date)
            if basis == "close" and date and len(date) == 10
            else None
        )
        skipped_overlay = pre_archive is not None
        result = _call_technology_flow_7d(date, skip_live_overlay=skipped_overlay)
        result_td = str(result.get("trade_date") or "")
        if basis == "close":
            archive = (
                pre_archive
                if pre_archive is not None and (not result_td or result_td == date)
                else _close_archive_snapshot(result_td)
            )
            if archive is not None:
                result = {
                    **result,
                    "direct_sector_funds": archive,
                    "source_routing": tc.market_sources.build_source_routing(archive),
                }
            elif skipped_overlay and "direct_sector_funds" not in result and result_td:
                result = tc._attach_rotation_source_overlay(result, result_td.replace("-", ""))
        return sector_alias.decorate_response(_with_score_pctile(result))
    except tc.TushareTokenRequiredError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception:
        logger.exception("获取科技防守7日资金跷跷板失败")
        raise HTTPException(status_code=500, detail="获取科技防守7日资金跷跷板失败，请稍后重试")


@router.get("/market/style-audit")
def market_style_audit(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，自动回退到最近交易日"),
    window_days: int = Query(60, ge=30, le=120, description="回看交易日窗口"),
):
    """风格引擎历史验收：接管确认信号之后科技/防守篮子的相对表现统计。"""
    try:
        return tc.get_style_rotation_audit(date, window_days)
    except ValueError as error:
        raise HTTPException(status_code=503, detail=str(error))
    except Exception:
        logger.exception("获取风格引擎验收失败")
        raise HTTPException(status_code=500, detail="获取风格引擎验收失败，请稍后重试")


@router.get("/market/sector-radar")
def market_sector_radar(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，自动回退到最近交易日"),
    basis: Optional[Literal["close"]] = Query(None, description="close=有T日收盘档则用收盘档（盘面总览复盘口径）"),
):
    """Lightweight fixed-plus-dynamic sector radar without the full rotation model."""
    try:
        requested = tc.resolve_calendar_trade_date(date)
        latest = tc.resolve_calendar_trade_date(None)
        snapshot = _close_archive_snapshot(tc._format_date(requested)) if basis == "close" else None
        if snapshot is None:
            snapshot = tc.market_sources.get_eastmoney_sector_fund_snapshot(
                tc._format_date(requested),
                tc._format_date(latest),
            )
        # 资金加速度（观察层标注，不进评分）：回放日包含 requested 当日 close，只读历史
        accel_through_date = None if requested == latest else tc._format_date(requested)
        try:
            import flow_acceleration

            snapshot = flow_acceleration.annotate_radar_snapshot(snapshot, accel_through_date)
        except Exception:
            logger.warning("资金加速度标注失败（雷达照常返回）", exc_info=True)
        try:
            from radar_ledger import get_sector_mainline_stats

            return sector_alias.decorate_response({**snapshot, "mainline_stats": get_sector_mainline_stats()})
        except Exception:
            logger.exception("附加雷达战绩失败")
            return sector_alias.decorate_response(snapshot)
    except Exception:
        logger.exception("获取板块主线雷达失败")
        raise HTTPException(status_code=500, detail="获取板块主线雷达失败，请稍后重试")


@router.get("/market/sector-linkage")
def market_sector_linkage(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，缺省取最新"),
):
    """板块传导榜：领涨板→滞后板的历史传导关系（板块级，60日滚动窗口）。"""
    try:
        overview = sector_linkage.get_linkage_overview(date)
        # 只读派生计算，顺手落当日缓存（写闸内部把关，历史日不落）
        if overview.get("pairs"):
            try:
                sector_linkage.persist_cache(overview.get("trade_date") or "", overview)
            except Exception:
                logger.warning("传导榜缓存落库失败（不影响响应）", exc_info=True)
        return overview
    except Exception:
        logger.exception("获取板块传导榜失败")
        raise HTTPException(status_code=500, detail="获取板块传导榜失败，请稍后重试")


@router.get("/market/sector-linkage-graph")
def market_sector_linkage_graph(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，缺省取最新"),
    seat_days: int = Query(10, ge=1, le=60, description="席位网络回看龙虎榜交易日数"),
):
    """联动图谱三层总览：家族相关矩阵 + 产业链 + 席位网络 + 传导榜。"""
    try:
        return sector_linkage.get_linkage_graph(date, seat_days=seat_days)
    except Exception:
        logger.exception("获取联动图谱失败")
        raise HTTPException(status_code=500, detail="获取联动图谱失败，请稍后重试")


@router.get("/market/fund-flow-sector-linkage")
def market_fund_flow_sector_linkage(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，自动回退到最近交易日"),
    top_n: int = Query(15, ge=1, le=30, description="净流入板块数量"),
    mode: Literal["today", "5d"] = Query("today", description="today=当日主力，5d=近5日主力"),
    max_lag: int = Query(3, ge=1, le=5, description="传导候选最大滞后交易日"),
):
    """资金-板块-个股联动桑基：板块净流入、个股贡献与传导候选。"""
    try:
        return sector_linkage.get_linkage_fund_flow(
            date, mode=mode, top_n=top_n, max_lag=max_lag
        )
    except Exception:
        logger.exception("获取资金联动桑基失败")
        raise HTTPException(status_code=500, detail="获取资金联动桑基失败，请稍后重试")


@router.post(
    "/market/sector-linkage-theme-candidates/confirm",
    dependencies=[Depends(require_local_write)],
)
def market_sector_linkage_theme_candidate_confirm(payload: dict = Body(...)):
    """把自动题材候选确认进本机题材观察登记表。"""
    try:
        result = theme_watch_registry.confirm_theme_candidate(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:
        logger.exception("确认自动题材候选失败")
        raise HTTPException(status_code=500, detail="确认自动题材候选失败")
    # 图谱有 30 分钟派生缓存；确认后必须失效，下一轮请求立即进入正式观察。
    sector_linkage._graph_cache.clear()
    sector_linkage._linkage_cache.clear()
    return result


@router.get("/market/linkage-radar-board")
def market_linkage_radar_board(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，exclusive cutoff；读取该日期前最新close档"),
):
    """联动雷达决策板：前几天涨×今天涨×今天跌三分类 + 传导对标注 + 卡位票。"""
    try:
        return linkage_radar_board.get_linkage_radar_board(date)
    except Exception:
        logger.exception("获取联动雷达决策板失败")
        raise HTTPException(status_code=500, detail="获取联动雷达决策板失败，请稍后重试")


@router.get("/market/linkage-plan-check")
def market_linkage_plan_check():
    """盘中联动计划验证条：盘后主线/传导计划 × 实时板块快照四态判决。"""
    try:
        return linkage_plan_check.get_linkage_plan_check()
    except Exception:
        logger.exception("获取联动计划验证失败")
        raise HTTPException(status_code=500, detail="获取联动计划验证失败，请稍后重试")


@router.get("/market/linkage-fund-radar")
def market_linkage_fund_radar(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，回放档；缺省取最新 ready 收盘快照"),
):
    """联动雷达（2026-11-02 重做）：盘面资金 × 板块资金 × 风险提示，单 as_of 口径。"""
    try:
        return linkage_fund_radar.get_linkage_fund_radar(date)
    except Exception:
        logger.exception("获取联动雷达失败 date=%s", date)
        raise HTTPException(status_code=500, detail="获取联动雷达失败，请稍后重试")


@router.get("/market/linkage-fund-radar/sectors/{board_code}/stocks")
def market_linkage_fund_radar_stocks(
    board_code: str = Path(..., min_length=4, description="东财板块代码，如 BK1330"),
    date: Optional[str] = Query(None, description="仅支持最新交易日；回放档 fail-closed"),
):
    """联动雷达个股资金层：点击板块展开成分股（复用既有三级降级链）。"""
    try:
        return linkage_fund_radar.get_linkage_fund_radar_stocks(board_code, date)
    except Exception:
        logger.exception("获取联动雷达个股层失败 board=%s date=%s", board_code, date)
        raise HTTPException(status_code=500, detail="获取联动雷达个股层失败，请稍后重试")


@router.get("/market/sector-linkage-signals")
def market_sector_linkage_signals(limit: int = Query(50, ge=10, le=200)):
    """联动图谱 T+1 信号账本与战绩。"""
    try:
        return linkage_signals.get_linkage_signal_view(limit=limit)
    except Exception:
        logger.exception("获取联动图谱信号失败")
        raise HTTPException(status_code=500, detail="获取联动图谱信号失败，请稍后重试")


@router.get("/market/sector-stocks")
def market_sector_stocks(
    sector: str = Query(..., min_length=1, description="板块名（图谱 payload 原名）"),
    limit: int = Query(200, ge=5, le=200),
):
    """板块个股下钻（2026-09-30）：图谱点板块 → 个股列表（涨幅/主力净流入排序在前端）。"""
    try:
        return sector_linkage.sector_drilldown_stocks(sector, limit=limit)
    except Exception:
        logger.exception("板块个股下钻失败 sector=%s", sector)
        raise HTTPException(status_code=500, detail="板块个股获取失败，请稍后重试")


@router.get("/market/intraday-state")
def market_intraday_state(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，自动回退到最近交易日"),
    include_band_timeline: bool = Query(False, description="是否附带30分钟节奏带聚合序列（默认省略）"),
):
    """Persist and compare 30-minute technology/defense snapshots during trading hours."""
    try:
        requested = tc.resolve_calendar_trade_date(date)
        latest = tc.resolve_calendar_trade_date(None)
        monitor = tc.market_sources.get_intraday_sector_monitor(
            tc._format_date(requested),
            tc._format_date(latest),
            include_band_timeline=include_band_timeline,
        )
        # current_snapshot 与 /market/sector-radar 同源，但该路由合并了 mainline_stats
        # 并做板块别名装饰，这里不补的话：前端盘中轮询用本路由覆盖 radarSnapshot 后，
        # 战绩行恒显兜底文案、板块名显示原始名（与 03 区别名不一致）
        snapshot = monitor.get("current_snapshot")
        if isinstance(snapshot, dict):
            try:
                from radar_ledger import get_sector_mainline_stats

                monitor["current_snapshot"] = {**snapshot, "mainline_stats": get_sector_mainline_stats()}
            except Exception:
                logger.exception("附加盘中雷达战绩失败")
        # 今天是否交易日（交易日历口径）：前端用它判定「请求今天却回退到上一日」
        # 是节假日正常回退（展示上一日）还是数据未就绪（提示等待），
        # 前端本地只判周末不知道法定节假日
        monitor["today_is_trading_day"] = (
            latest == datetime.now().astimezone().strftime("%Y%m%d")
        )
        return sector_alias.decorate_response(monitor)
    except Exception:
        logger.exception("获取盘中状态变化失败")
        raise HTTPException(status_code=500, detail="获取盘中状态变化失败，请稍后重试")

@router.get("/market/index-trends")
def market_index_trends():
    """四指数盘中分时条（上证/深成/创业板/上证50，东财 trends2 主源 + 腾讯 minute 备源）。

    03 作战一屏阶段 2（2026-10-02）**唯一获批的新上游**：60s 内存缓存；
    2026-12-08 拍板补入上证50（000016.SH）及分时均线。
    盘中返回当日线（session=live），非交易时段返回最近交易日全天线
    （session=closed）；失败/失配 HTTP 200 + 同构 degraded（不补零、
    不半指数混真——market-source-degradation spec）。
    """
    import index_trends

    try:
        return index_trends.get_index_trends()
    except Exception:
        logger.exception("获取指数分时失败")
        raise HTTPException(status_code=500, detail="获取指数分时失败，请稍后重试")


@router.get("/market/intraday-reversal-unlock")
def market_intraday_reversal_unlock(
    date: str = Query(None, description="YYYY-MM-DD，默认当日"),
    cutoff: str = Query(None, description="可选回放截断时刻 HH:MM"),
):
    """退潮日盘中真反转 5 闸试错解禁评估（2026-12-08 拍板）。"""
    import intraday_reversal_unlock

    try:
        return intraday_reversal_unlock.build_intraday_reversal_unlock(
            trade_date=date,
            cutoff_hhmm=cutoff,
            persist_ledger=cutoff is None,
        )
    except tc.TushareTokenRequiredError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception:
        logger.exception("获取盘中反转5闸评估失败")
        raise HTTPException(status_code=500, detail="获取盘中反转评估失败，请稍后重试")


@router.get("/market/openclaw-intraday-brief")
def market_openclaw_intraday_brief(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，默认最近交易日"),
    cutoff: Optional[str] = Query(None, description="可选截断时刻 HH:MM（如 11:30）"),
):
    """盘中单源轻量只读简报（2026-12-08 P1）。"""
    import openclaw_brief

    try:
        return openclaw_brief.build_openclaw_intraday_brief(date=date, cutoff=cutoff)
    except tc.TushareTokenRequiredError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception:
        logger.exception("获取盘中轻量简报失败")
        raise HTTPException(status_code=500, detail="获取盘中简报失败，请稍后重试")


@router.get("/market/daily-plan-sync")
def market_daily_plan_sync(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，默认今日"),
    moment: Optional[str] = Query(None, description="可选时点标记 0925/0940/1030/1400"),
):
    """跨日作战计划唯一真源只读对照 + Plan A/B1/B2/C 应对状态机（2026-12-14 Shape B）。"""
    import daily_plan_sync

    try:
        return daily_plan_sync.build_daily_plan_sync(date=date, moment=moment, persist_shadow=False)
    except tc.TushareTokenRequiredError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception:
        logger.exception("获取跨日作战计划实时对照失败")
        raise HTTPException(status_code=500, detail="获取跨日作战计划对照失败，请稍后重试")


@router.post("/market/daily-plan", dependencies=[Depends(require_local_write)])
def market_daily_plan_save(payload: dict = Body(...)):
    """写入跨日作战计划至唯一真源 daily_battle_plans（仅本机写防护放行）。"""
    import daily_plan_sync

    try:
        return daily_plan_sync.save_daily_plan(payload)
    except tc.TushareTokenRequiredError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:
        logger.exception("写入跨日作战计划失败")
        raise HTTPException(status_code=500, detail="写入跨日作战计划失败，请稍后重试")


# ---------------- 形态猎人（10-01-shape-hunter）：全市场形态实验室 ----------------

@router.get("/shape-hunter/patterns")
def shape_hunter_patterns():
    """形态猎人目录：五个纯 high/low/close 可判定形态（口径近似说明与参数 schema 同源）。"""
    import shape_hunter

    return shape_hunter.patterns_catalog()


@router.get("/shape-hunter/scan")
def shape_hunter_scan(request: Request):
    """形态猎人扫描：选形态 → 全市场日档历史扫描 → T+N 收盘对收盘收益分布。

    纯读本地 stock_daily_archive（零上游）；query 传 pattern + 形态参数 + t。
    未知形态 404、参数缺失/非数字/未知键 422、数值范围越界钳制；日档为空或
    样本 < 下限返回 HTTP 200 的同构 degraded payload（不伪造空统计）。
    """
    import shape_hunter

    try:
        return shape_hunter.run_scan(request.query_params)
    except shape_hunter.PatternNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except shape_hunter.InvalidScanParams as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except Exception:
        logger.exception("形态猎人扫描失败")
        raise HTTPException(status_code=500, detail="形态扫描失败，请稍后重试")


@router.get("/search")
def search(keyword: str = Query(..., min_length=1), limit: int = Query(20, le=50)):
    """按代码或名称模糊搜索股票和 ETF。"""
    try:
        return tc.search_stocks(keyword, limit)
    except tc.TushareTokenRequiredError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception:
        logger.exception("搜索失败")
        raise HTTPException(status_code=500, detail="搜索失败，请稍后重试")


@router.get("/{symbol}/quote")
def quote(symbol: str, date: str = Query(..., description="YYYY-MM-DD")):
    """股票或 ETF 当日行情；ETF 不返回估值和市值字段。"""
    try:
        return tc.get_quote(symbol, date)
    except tc.TushareTokenRequiredError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception:
        logger.exception("获取行情失败")
        raise HTTPException(status_code=500, detail="获取行情失败，请稍后重试")


@router.get("/{symbol}/kline")
def kline(
    symbol: str,
    days: int = Query(120, ge=10, le=500),
    date: Optional[str] = Query(None, description="截止日期 YYYY-MM-DD，留空=至今"),
):
    """前复权日K线 + 成交量。"""
    try:
        return tc.get_kline(symbol, days, date)
    except tc.TushareTokenRequiredError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception:
        logger.exception("获取K线失败")
        raise HTTPException(status_code=500, detail="获取K线失败，请稍后重试")


@router.get("/{symbol}/moneyflow")
def moneyflow(
    symbol: str,
    days: int = Query(20, ge=1, le=60),
    date: Optional[str] = Query(None, description="截止日期 YYYY-MM-DD"),
):
    """个股资金流（小/中/大/特大单，净流入额）。"""
    try:
        return tc.get_moneyflow(symbol, days, date)
    except tc.TushareTokenRequiredError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception:
        logger.exception("获取资金流失败")
        raise HTTPException(status_code=500, detail="获取资金流失败，请稍后重试")


@router.get("/{symbol}/dragon-tiger")
def stock_dragon_tiger(symbol: str):
    """个股龙虎榜档案：近一年上榜日明细与参与席位画像。

    供「个股复盘」工作台使用。数据取自每日盘后自动落库的 Tushare
    top_list/top_inst 明细（席位归因与 T+1/T+3 表现均已回填）。
    """
    try:
        import hot_money

        return hot_money.get_stock_dragon_tiger(symbol)
    except tc.TushareTokenRequiredError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception:
        logger.exception("获取个股龙虎榜失败")
        raise HTTPException(status_code=500, detail="获取个股龙虎榜失败，请稍后重试")


@router.get("/{symbol}/strength")
def stock_strength(
    symbol: str,
    date: Optional[str] = Query(None, description="YYYY-MM-DD，自动回退到最近交易日"),
):
    """个股强度档案：所属板块强弱、主力资金近3/5/7日流入、量能均线与三维相对强弱、综合判词。

    供「个股复盘」工作台使用。板块资金明细仅最新交易日可用，历史日期降级为行业价格强度。
    """
    try:
        import stock_strength

        return stock_strength.get_stock_strength(symbol, date)
    except tc.TushareTokenRequiredError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception:
        logger.exception("获取个股强度失败")
        raise HTTPException(status_code=500, detail="获取个股强度失败，请稍后重试")


@router.get("/{symbol}/indicators")
def stock_indicators(
    symbol: str,
    days: int = Query(160, ge=30, le=500),
    date: Optional[str] = Query(None, description="截止日期 YYYY-MM-DD，留空=至今"),
):
    """X_44 主图指标：X3趋势线、买/卖信号点、支撑(10日低)、短压(5日高)、前高(120日)、量比。

    用 stock_indicators.compute_indicator()（2026-09-02 自 signal_screener 迁入，
    X_44 选股系统已移除、本端点为该算法唯一消费方）。
    """
    try:
        import stock_indicators

        return stock_indicators.get_stock_indicators(symbol, days, date)
    except tc.TushareTokenRequiredError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception:
        logger.exception("获取个股指标失败")
        raise HTTPException(status_code=500, detail="获取个股指标失败，请稍后重试")


@router.get("/{symbol}/intraday")
def stock_intraday(
    symbol: str,
    date: Optional[str] = Query(None, description="YYYY-MM-DD，留空=最近交易日"),
):
    """个股当日 1 分钟分时（价格+均价+分时量），东财 trends2 免费接口。

    仅最近约 5 个交易日可回溯，更早日期返回 available=false。
    """
    try:
        import stock_indicators

        return stock_indicators.get_stock_intraday(symbol, date)
    except tc.TushareTokenRequiredError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception:
        logger.exception("获取个股分时失败")
        raise HTTPException(status_code=500, detail="获取个股分时失败，请稍后重试")


@router.get("/{symbol}/sector-rank")
def sector_rank(
    symbol: str,
    date: Optional[str] = Query(None, description="YYYY-MM-DD，自动回退到最近交易日"),
):
    """同行业当日排名：涨幅 / 成交额 / 主力净额三维度位次 + 前五名单。"""
    try:
        import stock_indicators

        return stock_indicators.get_sector_rank(symbol, date)
    except tc.TushareTokenRequiredError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception:
        logger.exception("获取同板块排名失败")
        raise HTTPException(status_code=500, detail="获取同板块排名失败，请稍后重试")
