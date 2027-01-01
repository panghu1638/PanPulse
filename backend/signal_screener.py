"""盘后错峰调度链：#2 板块异动 / #8 超跌反转 / #11 趋势确立 按时刻错峰执行。

X_44 底部反转选股系统 2026-09-02 移除（主池「X_44 买入信号 ∨ 距30日低<8% 贴底」
天然互斥从未选出票，溢出池长期无链挂载、库中无此选股器）——指标算法
compute_indicator 迁至 stock_indicators.py 供个股复盘页主图使用，
本模块只保留调度器。
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import tushare_client as tc
from pyutil import scheduler_may_run
import scheduler_health  # P0-4：调度链健康账本（静默失败可观测）
from scan_state_store import reseed_runs_from_snapshot, save_chain_state, seed_chain_state
from screener_base import compact_to_iso, record_gate_block

logger = logging.getLogger(__name__)


async def _record_gate_block_from_result(result: dict, td_iso: str) -> None:
    """门拦留痕（2026-09-27 门控审查 P1）：扫描结果带 skipped_reason
    （情绪门拦/retired）时写 scan_gate_blocks，失败不阻塞记账。
    经模块属性查找（record_gate_block 的 monkeypatch 生效于测试）。"""
    try:
        reason = str(result.get("skipped_reason") or "")
        sid = result.get("screener_id")
        if reason and sid:
            await asyncio.to_thread(
                globals()["record_gate_block"], sid, td_iso, reason,
            )
    except Exception:
        logger.exception("gate_block_record_failed sid=%s date=%s",
                         result.get("screener_id"), td_iso)

# ---------------- 盘后调度（错峰执行） ----------------

def _scheduler_may_run(now: datetime) -> bool:
    return scheduler_may_run(now, 15 * 60 + 40)  # 周末随时可跑


# 多套选股错峰执行：每套有自己的起始时刻（当前相邻间隔 50/20 分钟），
# 避免同时拉行情卡顿。数据未就绪时 sync 报错或空手而归，调度器不记账、下轮重试。
def _get_scan_schedule():
    """[(key, label, sync_fn(compact)->dict, 起始时刻分钟, 是否需要当日指数日线)]。"""
    schedule = []
    try:
        # 2026-11-03 终审拍板（联动雷达审查 P1-1）：#2 板块异动器已退役（C3
        # 归档自守），但 sector_snapshots（ths 行业日档）归档不能连坐停更——
        # 槽位改挂独立归档器（不读写 screeners，与 archived 状态无关）。
        # 选股器本体 sync_sector_today 保留手动 API /scan/sector（自守照旧）。
        from ths_industry_archive import archive_ths_industry_daily as sector_sync
        schedule.append(("sector", "板块异动·ths日档", sector_sync, 15 * 60 + 50, False))  # 15:50
    except Exception as exc:
        logger.warning("ths_industry_archive unavailable: %s", exc)
    try:
        from oversold_rebound_screener import sync_oversold_rebound_today as oversold_sync
        schedule.append(("oversold_rebound", "超跌反转", oversold_sync, 16 * 60 + 40, False))  # 16:40
    except Exception as exc:
        logger.warning("oversold_rebound_screener unavailable: %s", exc)
    try:
        # 趋势确立的门控本体就是指数状态（000300 站上 MA20 计窗），指数缺当日
        # K 线时宁可等发布也不能降级先行——昨日收盘判窗等于错日判段
        from trend_confirm_screener import sync_trend_confirm_today as trend_sync
        schedule.append(("trend_confirm", "趋势确立", trend_sync, 17 * 60 + 0, True))  # 17:00
    except Exception as exc:
        logger.warning("trend_confirm_screener unavailable: %s", exc)
    try:
        # 埋伏·资金吸筹：全市场资金自证（moneyflow 批量档 15:30~17:00
        # 发布，17:20 起跑未发布则抛错不记账下轮重试；姿态闸用指数故同 needs
        # _index_bar）。9/8 二次拍板从不读板块判词的资金维度器，归本链（O3 属主）
        from fund_accumulation_screener import sync_fund_accumulation_today as fund_sync
        schedule.append(("fund_accumulation", "主力吸筹", fund_sync, 17 * 60 + 20, True))  # 17:20
    except Exception as exc:
        logger.warning("fund_accumulation_screener unavailable: %s", exc)
    try:
        # 全市场主力资金日档（2026-11-13 盘面总览 7/20/60 日）：排在 17:20 主力吸筹
        # （moneyflow 已发布）之后；未就绪抛错不记账下轮重试，并顺带补近 60 日缺档
        from market_main_fund import sync_main_fund_today as main_fund_sync
        schedule.append(("market_main_fund", "全市场主力资金", main_fund_sync, 17 * 60 + 25, False))  # 17:25
    except Exception as exc:
        logger.warning("market_main_fund unavailable: %s", exc)
    try:
        # 逐股资金日档（2026-11-04 03 证据区子任务 2）：东财为主、整板 Tushare 兜底，
        # 排在 17:20 主力吸筹（moneyflow 已发布）之后；未就绪抛错不记账下轮补齐
        from stock_fund_archive import archive_stock_fund_daily as stock_fund_sync
        schedule.append(("stock_fund_archive", "逐股资金归档", stock_fund_sync, 17 * 60 + 30, False))  # 17:30
    except Exception as exc:
        logger.warning("stock_fund_archive unavailable: %s", exc)
    try:
        # ETF 份额日档：fund_share 晚间/T+1 发布，18:15 首拉、23:00 兜底一次；
        # 两次未发布则等待下一交易日 backfill
        from etf_share_review import sync_etf_share_close_chain as etf_share_sync
        schedule.append(("etf_share_archive", "ETF份额归档", etf_share_sync, 18 * 60 + 15, False))  # 18:15
    except Exception as exc:
        logger.warning("etf_share_review unavailable: %s", exc)
    try:
        # 打新底仓清单器：慢变量清单+漂移监控，每日静默跑（无变化零输出），
        # 不走 screener_base 出票/T+2 结算；基准内部自带回落（指数估值慢变量），
        # 故 needs_index_bar=False 不吃 probe_fallback 挂起
        from dxc_screener import sync_dxc
        schedule.append(("dxc_base", "打新底仓", sync_dxc, 17 * 60 + 35, False))  # 17:35
    except Exception as exc:
        logger.warning("dxc_screener unavailable: %s", exc)
    try:
        # 右坡·V形确认：深跌后右侧爬坡首次确认日（stock_daily_archive 日档
        # 增量同步，当日未发布完整抛错重试）。不读判词、纯个股日线，故
        # needs_index_bar=False 不吃 probe_fallback 挂起（dxc 同款）
        from v_rebound_screener import sync_v_rebound_today as v_rebound_sync
        schedule.append(("v_rebound", "V形右坡", v_rebound_sync, 17 * 60 + 45, False))  # 17:45
    except Exception as exc:
        logger.warning("v_rebound_screener unavailable: %s", exc)
    try:
        # 弱市·止跌吸筹（2026-11-23 影子实验器，研究 11-22-green-board-standout-backtest v4-v7）：
        # moneyflow 17:00 前发布完（#22 17:20 先例），上证日线判弱势故 needs_index_bar=True
        from weak_market_accumulation_screener import sync_weak_market_accumulation_today as weak_accum_sync
        schedule.append(("weak_market_accumulation", "弱市止跌吸筹", weak_accum_sync, 17 * 60 + 50, True))  # 17:50
    except Exception as exc:
        logger.warning("weak_market_accumulation_screener unavailable: %s", exc)
    try:
        # 蓄势·地量启动(#25)：超跌+地量横盘+启动日+主力留守的 T-1 埋伏
        # （9/22 Phase0 过审口径a 73%/+3.06%，判据固化见模块 docstring）。
        # moneyflow 批量 17:00 后发布（#22 17:20 先例），17:55 档错峰于 #23。
        # 纯个股+资金不读判词/指数门，故 needs_index_bar=False
        from oversold_launch_screener import sync_oversold_launch_today as launch_sync
        schedule.append(("oversold_launch", "蓄势启动", launch_sync, 17 * 60 + 55, False))  # 17:55
    except Exception as exc:
        logger.warning("oversold_launch_screener unavailable: %s", exc)
    try:
        # 节点·2进3攻击窗(#27，10-17淘股吧蒸馏)：当日2板票明日攻击3板。
        # 只依赖当日涨停池+情绪门（池内自算），个股日线不必须 → 18:05 档
        from node_2to3_screener import sync_2to3_node_today as node_2to3_sync
        schedule.append(("node_2to3", "2进3攻击窗", node_2to3_sync, 18 * 60 + 5, False))  # 18:05
    except Exception as exc:
        logger.warning("node_2to3_screener unavailable: %s", exc)
    try:
        # 活口·该弱不弱(#29，10-17淘股吧蒸馏)：退潮日主动封死活口。
        # 只依赖当日涨停池（门控取反池内自算）→ 18:10 档
        from alive_stock_screener import sync_alive_stock_today as alive_sync
        schedule.append(("alive_stock", "退潮活口", alive_sync, 18 * 60 + 10, False))  # 18:10
    except Exception as exc:
        logger.warning("alive_stock_screener unavailable: %s", exc)
    try:
        # 转折·窗口首板(#26，10-17淘股吧蒸馏)：转折判定依赖当日 pulse 落库
        # （判词链/脉搏链 17~18 点写入），未就绪抛 ScanDataUnavailable 下轮重试
        # → 18:30 档，needs_index_bar=True（pulse 链含指数口径）
        from turning_first_board_screener import sync_turning_first_board_today as turning_fb_sync
        schedule.append(("turning_first_board", "转折窗口首板", turning_fb_sync, 18 * 60 + 30, True))  # 18:30
    except Exception as exc:
        logger.warning("turning_first_board_screener unavailable: %s", exc)
    try:
        # 老周期·前排回捞(#28，10-17淘股吧蒸馏)：昨日判词退潮/兑现板块+
        # 昨日全体连板溢价(pulse)+当日个股日线 → 依赖最多，18:50 收尾档
        from old_cycle_pullback_screener import sync_old_cycle_pullback_today as old_cycle_sync
        schedule.append(("old_cycle_pullback", "老周期回捞", old_cycle_sync, 18 * 60 + 50, True))  # 18:50
    except Exception as exc:
        logger.warning("old_cycle_pullback_screener unavailable: %s", exc)
    try:
        # 贴线·核心低吸(#31，2026-12-10 拍板预注册)：当日涨停聚集最强线内紧贴 MA5 的
        # 未涨停核心标的（不读判词，随涨停聚集自动轮动）。退潮分轨依赖当日脉搏行落库
        # （P0 前置闸：未落库抛 ScanDataUnavailable 走链式重试，绝不盲出 live 票），
        # 故排 18:35 档（#26 转折窗口首板 18:30 之后、脉搏链之后），
        # needs_index_bar=True（脉搏链含指数口径，指数未发布不吃 probe_fallback 挂起）
        from ma5_core_screener import sync_ma5_core_today as ma5_core_sync
        schedule.append(("ma5_core", "贴线核心低吸", ma5_core_sync, 18 * 60 + 35, True))  # 18:35
    except Exception as exc:
        logger.warning("ma5_core_screener unavailable: %s", exc)
    return schedule


SCAN_TIMEOUT_SECONDS = 600  # 单套扫描上限：tushare 限流时拉全A日线可能较久
_SECTOR_GUEST_COOLDOWN_SECONDS = 3600.0
_sector_guest_cooldown_until: dict[str, float] = {}


def _ths_tcp_guest_rejected() -> bool:
    """判定 thsdk TCP 桶是否因无账号游客会话被拒而连败（避免每 5 分钟刷屏 ERROR）。"""
    try:
        import ths_session

        health = ths_session.get_ths_health()
        return (
            health.get("auth_mode") == "guest"
            and int(health.get("tcp_consecutive_failures") or 0) >= 2
            and "session_rejected" in str(health.get("tcp_last_error") or "")
        )
    except Exception:
        return False


async def _run_due_scans(
    now_minute: int,
    compact: str,
    td_iso: str,
    last_runs: dict[str, str],
    probe_fallback: bool = False,
) -> dict[str, str]:
    """错峰执行所有到期的选股扫描，返回更新后的 last_runs。

    每个扫描独立跟踪"当日是否已跑"；未到起始时刻或已跑过则跳过。
    单套扫描设独立超时，防止某个数据源卡死拖垮其余选股器。
    扫描失败/超时不推进 last_runs，下轮自动重试（龙虎榜等晚间数据依赖此机制）。
    probe_fallback=True 表示本轮 compact 来自个股日线降级探针（指数日线未发布）：
    需要当日指数的扫描挂起不记账，等指数发布后的轮次再跑。
    """
    for key, _label, sync_fn, start_minute, needs_index_bar in _get_scan_schedule():
        if sync_fn is None:
            continue
        if now_minute < start_minute:
            continue  # 还没到该扫描的起始时刻，错峰等待
        if last_runs.get(key) == td_iso:
            continue  # 今日已跑过
        if key == "sector":
            cool_until = _sector_guest_cooldown_until.get(td_iso, 0.0)
            if cool_until > time.monotonic() and _ths_tcp_guest_rejected():
                continue
        if probe_fallback and needs_index_bar:
            logger.info(
                "screener_scan_deferred_index key=%s date=%s (指数日线未发布，等发布后重试)",
                key, td_iso,
            )
            continue
        logger.info("screener_scan_started key=%s date=%s", key, td_iso)
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(sync_fn, compact),
                timeout=SCAN_TIMEOUT_SECONDS,
            )
            if result.get("deferred_until"):
                logger.info(
                    "screener_scan_deferred key=%s date=%s until=%s reason=%s",
                    key, td_iso, result.get("deferred_until"), result.get("reason"),
                )
                continue
            if result.get("archive_status") == "failed":
                logger.warning(
                    "screener_scan_completed_with_failure key=%s date=%s reason=%s",
                    key, td_iso, result.get("reason"),
                )
            if result.get("date") != td_iso:
                logger.warning("screener_scan_wrong_date key=%s expected=%s actual=%s",
                               key, td_iso, result.get("date"))
                continue
            await _record_gate_block_from_result(result, td_iso)
            last_runs[key] = td_iso
            if key == "sector":
                _sector_guest_cooldown_until.pop(td_iso, None)
            logger.info(
                "screener_scan_done key=%s date=%s added=%s total=%s",
                key, td_iso, result.get("added"), result.get("total"),
            )
        except asyncio.TimeoutError:
            logger.warning(
                "screener_scan_timeout key=%s date=%s timeout=%ss",
                key, td_iso, SCAN_TIMEOUT_SECONDS,
            )
        except Exception:
            if key == "sector" and _ths_tcp_guest_rejected():
                _sector_guest_cooldown_until[td_iso] = (
                    time.monotonic() + _SECTOR_GUEST_COOLDOWN_SECONDS
                )
                logger.warning(
                    "screener_scan_sector_guest_cooldown date=%s cooldown_s=%d "
                    "(thsdk TCP 游客会话被拒，降频至每小时探针一次)",
                    td_iso, int(_SECTOR_GUEST_COOLDOWN_SECONDS),
                )
            else:
                logger.exception("screener_scan_failed key=%s date=%s", key, td_iso)
    return last_runs


# 调度链状态快照：内存为主 + scan_state_store 落库（F7：重启后读取方自动回填昨夜快照）
_scan_state: dict = {
    "updated_at": "", "today": "", "state": "starting",
    "probe_date": "", "reason": "", "last_runs": {},
}


def get_scan_status() -> dict:
    """错峰链调度状态（signal_screener 视角）。重启后用库内快照回填（F7）。"""
    return seed_chain_state(_scan_state, "signal_chain")


def _record_scan_state(state: str, now: datetime, *, probe_date: str = "",
                       reason: str = "", last_runs: dict[str, str] | None = None) -> None:
    _scan_state.update({
        "updated_at": now.isoformat(timespec="seconds"),
        "today": now.date().isoformat(),
        "state": state,
        "probe_date": probe_date,
        "reason": reason,
        "last_runs": dict(last_runs or _scan_state.get("last_runs") or {}),
    })
    save_chain_state("signal_chain", dict(_scan_state))


def _init_boot_runs() -> dict[str, str]:
    boot_compact = ""
    try:
        boot_compact = tc.resolve_trade_date(None, force=True)
    except Exception:
        logger.exception("signal_chain_boot_target_resolve_failed")
    return dict(reseed_runs_from_snapshot(
        "signal_chain", datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat(),
        scan_target_iso=compact_to_iso(boot_compact) if boot_compact else "",
    ))


def _resolve_scan_readiness(
    now: datetime, last_runs: dict[str, str], wait_logged_date: str,
) -> tuple[str, str, bool, bool, str, str]:
    """线程侧同步解析目标交易日与降级探针，避免阻塞 FastAPI 主事件循环。"""
    compact = tc.resolve_trade_date(None, force=True)
    if not compact:
        return "", "", False, False, "", wait_logged_date
    td_iso = compact_to_iso(compact)
    if not td_iso:
        return "", "", False, False, "", wait_logged_date
    scan_ready = True
    probe_fallback = False
    stale_iso = ""
    if tc.awaiting_today_bar(now, compact):
        today_compact = now.strftime("%Y%m%d")
        if tc.stock_daily_published(today_compact):
            probe_fallback = True
            stale_iso = td_iso
            logger.info(
                "screener_scan_probe_fallback stale_index=%s scan_date=%s",
                td_iso, compact_to_iso(today_compact),
            )
            compact = today_compact
            td_iso = compact_to_iso(today_compact)
        else:
            scan_ready = False
            if wait_logged_date != td_iso and any(
                last_runs.get(key) != td_iso
                for key, *_rest in _get_scan_schedule()
            ):
                wait_logged_date = td_iso
                logger.info(
                    "screener_scan_waiting_today_bar stale_date=%s", td_iso,
                )
            _record_scan_state(
                "waiting_bar", now, probe_date=td_iso,
                reason=(f"等待今日行情发布（数据源最新到 {td_iso}），"
                        "发布后自动扫描"),
                last_runs=last_runs,
            )
    return compact, td_iso, scan_ready, probe_fallback, stale_iso, wait_logged_date


async def run_signal_screener_scheduler(stop_event: asyncio.Event) -> None:
    """收盘后错峰自动扫描各选股器并入库；每个新交易日各扫描只同步一次。

    指数日线晚到时降级：个股 daily 已发布即按当日扫个股依赖的选股器
    （#2 板块异动 / #8 超跌反转），指数依赖的（#11 趋势确立）与判词链
    （#12/#13/#17/#18）继续等指数发布后自动补跑。
    """
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=45)
        return
    except asyncio.TimeoutError:
        pass
    # 当天重启回填已记账扫描（2026-09-10 审查：内存账重启即清=当天全部重放，
    # pick id 全换、手工 note 丢失；快照是今天写的才回填，且只回填今天的记账）。
    # 2026-09-18 二轮审查：快照记账日也可能是「现在会扫的目标交易日」
    # （周末/盘前重启 resolve 仍指上一交易日），按目标日一并回填——
    # 9/13 周日重启曾把 9/11 六器批次全部先删后插重放
    last_runs: dict[str, str] = await asyncio.to_thread(_init_boot_runs)
    wait_logged_date = ""
    while not stop_event.is_set():
        try:
            now = datetime.now(ZoneInfo("Asia/Shanghai"))
            if _scheduler_may_run(now):
                (
                    compact, td_iso, scan_ready, probe_fallback, stale_iso, wait_logged_date,
                ) = await asyncio.to_thread(
                    _resolve_scan_readiness, now, last_runs, wait_logged_date,
                )
                if compact and td_iso and scan_ready:
                    now_minute = now.hour * 60 + now.minute
                    last_runs = await _run_due_scans(
                        now_minute, compact, td_iso, last_runs, probe_fallback,
                    )
                    # 到期扫描全部记账才算 done；错峰未到点/挂起/失败的算 scanning
                    due_pending = [
                        key for key, _label, _fn, start, needs_idx in _get_scan_schedule()
                        if now_minute >= start
                        and not (probe_fallback and needs_idx)
                        and last_runs.get(key) != td_iso
                    ]
                    # 降级期一律标 probe_fallback（指数未发布是核心信息）；
                    # 正常路径到期扫描全部记账才算 done
                    if probe_fallback:
                        state = "probe_fallback"
                    else:
                        state = "done" if not due_pending else "scanning"
                    await asyncio.to_thread(
                        lambda: _record_scan_state(
                            state,
                            now,
                            probe_date=stale_iso,
                            reason=(
                                f"指数日线未发布（最新到 {stale_iso}），已按个股日线"
                                "降级先行扫描；指数依赖的选股器（趋势确立）与判词链"
                                "等发布后自动补跑" if probe_fallback else
                                "今日扫描按错峰计划进行/已完成"
                            ),
                            last_runs=last_runs,
                        )
                    )
                await asyncio.to_thread(scheduler_health.record_success, "signal_screener")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("signal_screener_scheduler_failed")
            await asyncio.to_thread(scheduler_health.record_failure, "signal_screener", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=300)
        except asyncio.TimeoutError:
            continue
