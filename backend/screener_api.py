"""选股跟踪：自定义选股器 + 每日手动录入入选票 + 入选后 N 个交易日的强弱统计。

口径（绝对 + 相对双口径，一起算出来，前端可切换）：
- 绝对：入选后 T+1..T+N 逐日累计涨幅%、胜率(>0)、达标率(≥target_pct)。
- 相对（超额）：扣除基准指数（默认沪深300）同期涨幅后的超额%；胜率=跑赢大盘占比。
基准价 = 入选日（T）前复权收盘；个股涨幅在同一条 qfq 日线序列内计算，避免除权跳变；
超额 = 个股累计涨幅 − 基准指数同期累计涨幅（基准日同为入选日 entry_trade_date）。
"""

# PEP 604 注解（X | None）惰性化：线上 venv 3.12 原生支持，系统 python3.9
# 会在定义期求值报 TypeError（2026-10-17 统一根治，3.12 零行为变化）
from __future__ import annotations

import json
import logging
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import List, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from db import get_conn
from local_security import require_local_write
from local_security import _proxy_secret_ok
import screener_metrics as metrics
from schemas import (
    TodayOverviewOut,
    RegimeFitOut,
    BreadthSwitchOut,
    ScreenerCreate, ScreenerUpdate, ScreenerOut,
    ScreenerPickBatchCreate, ScreenerPickUpdate, ScreenerPickOut,
    ScreenerStatsOut,
)
import eval_engine
import tushare_client as tc
from pyutil import to_float
from screener_base import is_close_limit, resolve_pick_entry
from screener_base import (
    clear_screener_tombstone,
    screener_tombstoned,
    shadow_note_for_screener,
    write_screener_tombstone,
)

router = APIRouter()

logger = logging.getLogger(__name__)


def _may_lazy_evaluate(request: Request) -> bool:
    """惰性评估/付费行情拉取只允许本机工作台触发（2026-10-30 安全审查 C2）。

    GET 在远程只读门禁里永远放行，而 /picks、/stats、/attribution×2 四个 GET
    会触发 _ensure_in_progress_evaluated：付费 tushare 逐票拉取（线程池
    fan-out）+ screener_picks 批量 UPDATE 落库——远程只读设备一次 GET 就能花
    配额、写共享库。门控只认 per-install 代理密钥（本机直连脚本的真实凭据）：
    - 白名单 Origin 不作为本机证明（2026-10-30 挑刺二轮：代理会原样保留
      Origin，且非浏览器客户端可任意伪造 Origin: http://localhost:3000——
      远程设备经 :3000 伪造白名单 Origin 即可复活付费 fan-out。本机浏览器
      的同源 GET 本就不带 Origin，砍掉 Origin 分支不损失真实场景）；
    - 公开 marker 单独不放行（marker 是 JS bundle 里的公开常量，同理可伪造）；
    - 密钥不经代理（frontend/middleware.ts 一律剥离）、不进任何 bundle，
      是唯一不可伪造的本机凭据。
    新鲜度由写入路径（POST picks 录入即评估、POST stats/refresh 强制刷新）、
    note 编辑钩子（update_pick）与夜间调度链兜底。
    request=None（函数直调/无 HTTP 上下文）按非本机处理，只读不评估。"""
    if request is None:
        return False
    return _proxy_secret_ok(request)


# ---------------------------------------------------------------------------
# note 分类标记写入口校验（2026-10-30 安全审查 C5）：旧规·/影子· 前缀与
# 「红线」字样是代码所有的样本分轨/降档标记（扫描器/红线告警/ops 回填写入，
# screener_metrics.in_scope、today-overview SQL、screener_intelligence 据此
# 分类），此前写入 API 原样存调用方 note——一次 PATCH 即可把亏损票剔出胜率
# 统计或伪造红线降档。规则：新 note 不得引入保留前缀/关键字；带标记的行
# 编辑时必须保留标记（防剥除回灌统计）。
# ---------------------------------------------------------------------------
RESERVED_NOTE_PREFIXES = ("旧规·", "影子·")
REDLINE_KEYWORD = "红线"  # 与 screener_intelligence.REDLINE_MARK / redline_alert 徽章同字


def _reserved_prefix_of(note: str) -> str | None:
    for prefix in RESERVED_NOTE_PREFIXES:
        if note.startswith(prefix):
            return prefix
    return None


def _sanitize_caller_note(new_note: str, old_note: str = "") -> str:
    text = str(new_note or "")
    old = str(old_note or "")
    # 前缀按「同值」匹配（2026-10-30 挑刺二轮：集合级 startswith 会放过
    # 影子·↔旧规·互换——两条分轨的统计语义不同，换轨=改判，必须同前缀
    # 才放行）
    old_prefix = _reserved_prefix_of(old)
    new_prefix = _reserved_prefix_of(text)
    if new_prefix and new_prefix != old_prefix:
        raise HTTPException(
            status_code=400,
            detail="note 前缀「旧规·/影子·」是扫描器分轨标记（代码所有），不允许手动写入或换轨",
        )
    if old_prefix and not new_prefix:
        raise HTTPException(
            status_code=400,
            detail="该票带扫描器分轨前缀（旧规·/影子·，代码所有），编辑 note 不得剥除前缀",
        )
    if REDLINE_KEYWORD in text and REDLINE_KEYWORD not in old:
        raise HTTPException(
            status_code=400,
            detail="note 含「红线」会触发证据降档，该标记由红线告警自动添加，不允许手动写入",
        )
    if REDLINE_KEYWORD in old and REDLINE_KEYWORD not in text:
        raise HTTPException(
            status_code=400,
            detail="该票带红线徽章（代码所有），编辑 note 不得剥除——降档解除由红线告警自动过期",
        )
    return text

BENCHMARK_NAMES = {
    "000300.SH": "沪深300",
    "000001.SH": "上证指数",
    "000905.SH": "中证500",
    "399006.SZ": "创业板指",
    "000852.SH": "中证1000",
    "399303.SZ": "国证2000",
}

# scan-status 的归属表按稳定策略名而非自增 ID 建立：重建库后 ensure_screener
# 会按同名重建，ID 漂移不会把「今日已扫描但零出票」误报成缺批次。历史链
# key（sector_momentum/mainline_offense）保留兼容旧 last_runs。
_SCAN_KEYS_BY_SCREENER_NAME: dict[str, tuple[str, ...]] = {
    "板块·右侧异动": ("sector", "sector_momentum"),
    "点火·超跌首板": ("oversold_rebound",),
    "趋势·右侧确立": ("trend_confirm",),
    "共振·主线进攻": ("offense", "mainline_offense"),
    "企稳·支撑低吸": ("left_consolidation",),
    "头牌·板块最强": ("board_strongest",),
    "接力·连板晋级": ("limit_ladder",),
    "一进二·换手首板": ("first_board_liquid",),
    "回调·核心低吸": ("mainline_pullback",),
    "补涨·卡位轮动": ("laggard_rotation",),
    "埋伏·资金吸筹": ("fund_accumulation",),
    "右坡·V形确认": ("v_rebound",),
    "头牌·无门实验": ("board_strongest_open",),
    "蓄势·地量启动": ("oversold_launch",),
    "转折·窗口首板": ("turning_first_board",),
    "节点·2进3攻击窗": ("node_2to3",),
    "老周期·前排回捞": ("old_cycle_pullback",),
    "活口·该弱不弱": ("alive_stock",),
    "弱市·止跌吸筹": ("weak_market_accumulation",),
    "贴线·核心低吸": ("ma5_core",),
}

# ---------------- 工具函数 ----------------

def _annotate_redline(date_iso: str | None) -> None:
    """扫描/录入后给当日票面补调控红线标注（10日100%/30日200%距离≥85%⚠）。

    best-effort：标注失败不影响扫描结果，调度器每晚也会全量补一遍。
    """
    if not date_iso:
        return
    try:
        import redline_alert

        redline_alert.annotate_date(date_iso)
    except Exception:
        logger.exception("redline_annotate_failed date=%s", date_iso)


def _raw_float(value):
    return to_float(value)


def _parse_day_returns(raw) -> list[float | None]:
    """day_returns/day_excess 存的是 JSON 数组（T+1..T+N 逐日累计涨幅%）。

    停牌/缺价日存 null 占位（10-05 口径）：这里必须保留位置——滤掉
    None 会把后续日顶进空槽，正是评估端修掉的压缩 bug 在读侧复发。
    """
    if not raw:
        return []
    try:
        data = json.loads(raw)
        return [float(v) if v is not None else None for v in data]
    except (TypeError, ValueError, json.JSONDecodeError):
        return []


def _latest_trade_date_iso() -> str:
    """最新交易日，ISO 格式 YYYY-MM-DD；取不到返回空串。"""
    try:
        td = tc.resolve_calendar_trade_date(None)  # YYYYMMDD
        return f"{td[:4]}-{td[4:6]}-{td[6:8]}" if td else ""
    except Exception:
        return ""


def _benchmark_by_date(
    benchmark: str,
    span_days: int = 400,
    force_refresh: bool = False,
) -> dict:
    """基准指数 {日期: 收盘}。取不到返回空字典，超额口径自动退化为绝对口径。"""
    if not benchmark:
        return {}
    try:
        rows = tc.get_index_daily(
            benchmark,
            days=span_days,
            date_iso=None,
            force_refresh=force_refresh,
        )
    except Exception:
        return {}
    return {row["date"]: {"open": row.get("open"), "close": row.get("close")} for row in rows if row.get("close")}


def _screener_out(conn, row) -> dict:
    import screener_tiers

    count = conn.execute(
        "SELECT COUNT(*) FROM screener_picks WHERE screener_id=?", (row["id"],)
    ).fetchone()[0]
    tier = screener_tiers.tier_of(int(row["id"]))
    return {
        "id": row["id"],
        "name": row["name"],
        "description": row["description"] or "",
        "hold_days": int(row["hold_days"]),
        "target_pct": float(row["target_pct"]),
        "benchmark": row["benchmark"] or "000300.SH",
        "color": row["color"] or "",
        "sort_order": int(row["sort_order"] or 0),
        "archived": bool(row["archived"]),
        "tier": tier,
        "tier_label": screener_tiers.TIER_LABELS.get(tier, "观察"),
        "pick_count": int(count),
        "created_at": row["created_at"] or "",
        "updated_at": row["updated_at"] or "",
    }


def _pick_out(row, regime: dict | None = None) -> dict:
    day_returns = _parse_day_returns(row["day_returns"])
    regime = regime or {}
    return {
        "id": row["id"],
        "screener_id": int(row["screener_id"]),
        "pick_date": row["pick_date"],
        "symbol": row["symbol"],
        "name": row["name"] or "",
        "entry_close": _raw_float(row["entry_close"]),
        "entry_trade_date": row["entry_trade_date"] or "",
        "note": row["note"] or "",
        "sector": row["sector"] or "",
        "risk_level": row["risk_level"] or "",
        "regime_tag": regime.get("regime"),
        "regime_badge": regime.get("badge") or "",
        "day_returns": day_returns,
        "max_return_pct": _raw_float(row["max_return_pct"]),
        "end_return_pct": _raw_float(row["end_return_pct"]),
        "next_day_return_pct": _raw_float(row["next_day_return_pct"]),
        "day_excess": _parse_day_returns(row["day_excess"]),
        "max_excess_pct": _raw_float(row["max_excess_pct"]),
        "end_excess_pct": _raw_float(row["end_excess_pct"]),
        "next_day_excess_pct": _raw_float(row["next_day_excess_pct"]),
        "settled": bool(row["settled"]),
        "unbuyable": bool(row["unbuyable"]) if "unbuyable" in row.keys() else False,
        "available_days": sum(1 for value in day_returns if value is not None),
        "evaluated_at": row["evaluated_at"] or "",
        "created_at": row["created_at"] or "",
    }


def _window_picks(conn, screener_id: int, window: str):
    if window == "all":
        return conn.execute(
            "SELECT * FROM screener_picks WHERE screener_id=? ORDER BY pick_date DESC, id DESC",
            (screener_id,),
        ).fetchall()
    cutoff = (datetime.now(ZoneInfo("Asia/Shanghai")) - timedelta(days=int(window))).strftime("%Y-%m-%d")
    return conn.execute(
        "SELECT * FROM screener_picks WHERE screener_id=? AND pick_date>=? ORDER BY pick_date DESC, id DESC",
        (screener_id, cutoff),
    ).fetchall()


# ---------------- 强弱评估 ----------------

def _evaluate_pick(
    symbol: str,
    entry_trade_date: str,
    hold_days: int,
    bench_by_date: dict | None = None,
    force_refresh: bool = False,
):
    """返回 (day_returns, max_ret, end_ret, next_ret, day_excess, max_exc, end_exc, next_exc, settled, entry_price, unbuyable)。

    口径：T+1 开盘买入 → T+N 收盘卖出。T+1 = 信号日后的首个市场交易日
    （日历定位，不取K线邻位）；entry_trade_date = T0（信号触发日）。
    day_returns[0] = T+1 收盘相对 T+1 开盘的涨幅（买入当天浮盈）。
    day_returns[N-1] = T+N 收盘相对 T+1 开盘的累计涨幅（持有到期卖出）。
    unbuyable=True：T+1 当日一字涨停（open==high==low 且达到涨停幅度）
    ——返回空收益且 settled=True。「一字开盘弃」铁律落地：买不进的票
    不计胜率（2026-08-31，#15 汉森制药 +21.7% 假超额实录：涨停类选股器
    最强"赢家"恰是一字票）。一字判断用日历 T+1 当日bar——更晚交易日的
    涨停不能顶替原定买入日（10-05：停牌顺延曾把 T+2 一字误判成 T+1）。
    """
    empty = None  # 「不可评估」：返回 None 让调用方跳过落库（2026-09-18 P2-9）
    if not entry_trade_date:
        return empty
    try:
        bars = tc.get_kline(
            symbol,
            days=eval_engine.kline_days_needed(hold_days, entry_trade_date),
            date_iso=None,
            force_refresh=force_refresh,
        )
    except Exception:
        bars = []
    if not bars:
        return empty
    idx = eval_engine.find_bar_index(bars, entry_trade_date)
    if idx is not None:
        t1_dates = eval_engine.market_trade_dates_after(entry_trade_date, 1)
        if t1_dates:
            t1_date = t1_dates[0]
            t1_bar = next((b for b in bars if b.get("date") == t1_date), None)
            if t1_bar is not None:
                o, h, l = t1_bar.get("open"), t1_bar.get("high"), t1_bar.get("low")
                # 2026-12-08 Wave 3（宪法 §2.2）：开盘即涨停且封死开盘价（一字/T字板）均不可买入
                if o and h and l and o == h and is_close_limit(symbol, o, bars[idx].get("close") or 0):
                    return ([], None, None, None, [], None, None, None, True, float(o), True)
    result = eval_engine.evaluate_forward(
        bars, entry_trade_date, hold_days, bench_by_date,
        baseline="t1_open", want_drawdown=False,
    )
    if result is None:
        return empty
    return (
        result.day_returns, result.max_ret, result.end_ret, result.next_ret,
        result.day_excess, result.max_exc, result.end_exc, result.next_exc,
        result.settled, result.baseline_price, False,
    )


def _compute_pick_update(
    row,
    hold_days: int,
    today_iso: str,
    bench_by_date: dict | None = None,
    force_refresh: bool = False,
) -> tuple | None:
    """网络抓取 + 纯计算，返回批量 UPDATE 参数；不访问数据库。

    返回 None=本行不可评估（行情抓取失败/窗口未达），调用方跳过落库
    （2026-09-18 P2-9：refresh_stats 强制重算曾把失败行成批清空落库，
    settled 归 0、逐日收益置 null 且旧值不保留——治病变致病）。
    """
    entry_trade_date = row["entry_trade_date"] or ""
    entry_close = _raw_float(row["entry_close"])
    if not entry_trade_date:
        # 录入时行情没取到（例如停牌/接口异常），刷新时补回入选日基准
        close, entry_trade_date = resolve_pick_entry(row["symbol"], row["pick_date"])
        entry_close = _raw_float(close) or entry_close
    evaluated = _evaluate_pick(
        row["symbol"], entry_trade_date, hold_days, bench_by_date, force_refresh,
    )
    if evaluated is None:
        return None
    (day_returns, max_ret, end_ret, next_ret,
     day_excess, max_exc, end_exc, next_exc, settled, entry_price, unbuyable) = evaluated
    # entry_close 存 T+1 开盘价（实际买入价）；评估未返回时保留原值
    new_entry_close = round(entry_price, 4) if entry_price else entry_close
    # 16 元组：与 _apply_pick_updates 的 UPDATE 占位符严格同序（0181bb5 曾把
    # 补齐参数追加到末尾，WHERE id 绑到 unbuyable 值上，评估全线静默落空）
    return (
        json.dumps(day_returns, ensure_ascii=False), max_ret, end_ret, next_ret,
        json.dumps(day_excess, ensure_ascii=False), max_exc, end_exc, next_exc,
        1 if settled else 0, today_iso,
        new_entry_close, entry_trade_date, entry_trade_date,
        1 if unbuyable else 0,
        1 if unbuyable else 0,  # note 追加「一字未买」的开关，与 unbuyable 同源
        row["id"],
    )


def _compute_pick_updates(
    rows,
    hold_days: int,
    today_iso: str,
    bench_by_date: dict | None = None,
    force_refresh: bool = False,
) -> list[tuple]:
    """先并发完成全部网络抓取（上限4），再由调用方在短事务里批量落库。

    不可评估的行返回 None 并在此过滤（P2-9）：绝不把失败结果写成空收益落库。"""
    if not rows:
        return []
    with ThreadPoolExecutor(max_workers=min(4, len(rows))) as executor:
        return [
            update for update in executor.map(
                lambda row: _compute_pick_update(
                    row, hold_days, today_iso, bench_by_date, force_refresh,
                ),
                rows,
            )
            if update is not None
        ]


def _apply_pick_updates(conn, updates: list[tuple]) -> None:
    if not updates:
        return
    # updates 已是 16 元组、与 UPDATE 的 16 个占位符严格同序（见 _compute_pick_update）
    conn.executemany(
        """UPDATE screener_picks
        SET day_returns=?, max_return_pct=?, end_return_pct=?, next_day_return_pct=?,
            day_excess=?, max_excess_pct=?, end_excess_pct=?, next_day_excess_pct=?,
            settled=?, evaluated_at=?,
            entry_close=COALESCE(?, entry_close),
            entry_trade_date=CASE WHEN ?!='' THEN ? ELSE entry_trade_date END,
            unbuyable=?,
            note=CASE WHEN ?=1 AND instr(note,'一字未买')=0
                      THEN note||'·一字未买(不计战绩)' ELSE note END,
            updated_at=datetime('now','localtime')
        WHERE id=?""",
        updates,
    )
    conn.commit()


def _subsequent_close_count(bench_dates: list[str], entry: str, data_through: str) -> int:
    """入选日之后、数据截止日之前的收盘日数（= day_returns 应有长度）。"""
    if not entry:
        return 0
    return sum(1 for date in bench_dates if entry < date <= data_through)


def _ensure_in_progress_evaluated(conn, screener_id: int, hold_days: int, today_iso: str, bench_by_date: dict | None = None):
    """重算未结算、或尚未算超额的入选；评估章记「数据截止日」而非当天。

    旧口径按交易日盖章+同日跳过：凌晨访问会在收盘数据落地前提前盖当天的
    章，把当晚正式评估挤掉（T+2 冻结到下一交易日）。现在章记基准最新
    收盘日（data_through），且只有「章≥数据截止日 且逐日收益已覆盖到
    数据截止日」才跳过——收盘后新数据落地即允许重评，旧坏章自动治愈。

    2026-09-08 外部审查 F1 修复：超额口径改为「基准缺失即清空（'[]'）」，
    选取条件补 day_excess='[]'；已结算但超额为空、且基准现已覆盖窗口的
    行强制进重算（needs_excess）——基准补齐后自动补真超额，不再被
    already_current 章短路。
    """
    rows = [
        row for row in conn.execute(
            """SELECT * FROM screener_picks WHERE screener_id=?
               AND (settled=0 OR day_excess='' OR day_excess IS NULL OR day_excess='[]')""",
            (screener_id,),
        ).fetchall()
        if "unbuyable" not in row.keys() or not int(row["unbuyable"] or 0)
    ]
    bench_dates = sorted(bench_by_date or {})
    data_through = bench_dates[-1] if bench_dates else today_iso
    pending = []
    for row in rows:
        stamp = str(row["evaluated_at"] or "")
        returns = _parse_day_returns(row["day_returns"])
        covered = _subsequent_close_count(
            bench_dates, str(row["entry_trade_date"] or ""), data_through,
        )
        already_current = stamp >= data_through if stamp else False
        not_due = bool(
            today_iso
            and row["entry_trade_date"]
            and row["entry_trade_date"] >= today_iso
        )
        # 应结未结也要重算：章可能是旧 hold_days 口径盖的（如 T+3→T+2 变更当天），
        # 数据再新也不能短路，否则新口径的结算被旧章压住永不生效
        due_unsettled = bool(not row["settled"] and len(returns) >= hold_days)
        # 已结算但超额被清空（基准当时缺失）：基准现已覆盖窗口 → 必须重算补真超额
        # （bench_dates 为空时无基准可补，不空转）
        needs_excess = bool(
            row["settled"] and not _parse_day_returns(row["day_excess"])
            and bench_dates and len(returns) >= hold_days and len(returns) >= covered
        )
        if (not due_unsettled and not needs_excess and already_current
                and (len(returns) >= covered or not_due)):
            continue
        pending.append(row)
    updates = _compute_pick_updates(pending, hold_days, data_through, bench_by_date)
    _apply_pick_updates(conn, updates)


def _compute_stats(screener, rows, window: str) -> dict:
    hold_days = int(screener["hold_days"])
    target = float(screener["target_pct"] or 0)
    benchmark = screener["benchmark"] or "000300.SH"

    abs_curve_buckets: list[list[float]] = [[] for _ in range(hold_days)]
    exc_curve_buckets: list[list[float]] = [[] for _ in range(hold_days)]
    abs_max: list[float] = []
    abs_end: list[float] = []
    abs_next: list[float] = []
    exc_max: list[float] = []
    exc_end: list[float] = []
    exc_next: list[float] = []
    settled_count = 0
    legacy_excluded = 0
    shadow_excluded = 0
    abs_drawdowns: list[float] = []
    day2_margins: list[float] = []
    by_regime: dict[str, dict] = {}
    # 日均口径（2026-09-27 负反馈日审查方法论沉淀）：先算每个信号日的当日
    # 均值、再对日平均——按票聚合会让大票量日（如 9/21 出 151 票）对均值的
    # 权重 5 倍于安静日，两口径同数据可给反向结论。与按票口径并排展示。
    end_excess_by_day: dict[str, list[float]] = {}
    try:
        from contextlib import closing as _closing

        with _closing(get_conn()) as _pc:
            regime_map = {
                str(r["trade_date"]): str(r["posture_class"] or "")
                for r in _pc.execute(
                    "SELECT trade_date, posture_class FROM market_pulse_history")
            }
    except Exception:
        regime_map = {}

    field_buckets = (
        ("max_return_pct", abs_max), ("end_return_pct", abs_end), ("next_day_return_pct", abs_next),
        ("max_excess_pct", exc_max), ("end_excess_pct", exc_end), ("next_day_excess_pct", exc_next),
    )

    for row in rows:
        # 样本资格单源（2026-10-17 Phase 1-C）：旧规/影子/一字剔除非则收敛到
        # screener_metrics.exclusion_reason——此前本函数是资格逻辑的第一份手抄件
        # （分计数保留，供接口返回 legacy_excluded/shadow_excluded）。
        # 旧规分轨史（F2 2026-09-02 + 9/8 全家补标）：①旧参数批 #11 旧排序132只/
        # #12 情绪门控前16只/#13 ≤9/1共181只；②旧持有期批（9/8 补标 248 行）
        # pick_date<9/2 按T+3结算、9/2起T+2；影子分轨（2026-09-16 拍板A）姿态闸
        # 冻结段照常出票结算但主口径剔除——归因/批次明细仍全量可见，仅统计剔除。
        reason = metrics.exclusion_reason(row)
        if reason == "legacy":
            legacy_excluded += 1
            continue
        if reason == "shadow":
            shadow_excluded += 1
            continue
        if reason:
            continue  # unbuyable：一字未买不计战绩（原因细分见 exclusion_reason）
        day_returns = _parse_day_returns(row["day_returns"])
        # 2026-09-08 外部审查 F1：不再「缺超额退化为绝对」——那会把绝对收益冒充
        # 超额灌进胜率口径。基准缺失的行超额统计剔除（惰性评估补齐后自动回归），
        # 绝对口径照常计入。
        day_excess = _parse_day_returns(row["day_excess"])
        # None=停牌/缺价占位（10-05）：位置保留但不得进均值/分位桶
        for i, ret in enumerate(day_returns):
            if ret is not None and i < hold_days:
                abs_curve_buckets[i].append(ret)
        for i, ret in enumerate(day_excess):
            if ret is not None and i < hold_days:
                exc_curve_buckets[i].append(ret)
        if int(row["settled"]) and len(day_returns) >= hold_days:
            settled_count += 1
            # ① T+1 退出纪律的数据面：第2日边际=终局超额−次日超额（负=拿到 T+2
            # 反而吐回，9/16 审计全家普遍为负的横切指标）
            _nd = _raw_float(row["next_day_excess_pct"])
            _ed = _raw_float(row["end_excess_pct"])
            if _nd is not None and _ed is not None:
                day2_margins.append(_ed - _nd)
            # 块1c：期间最大回撤（相对买入价的逐日累计最低点，读时算不动库）
            dd = eval_engine.max_drawdown_from_returns(day_returns)
            if dd is not None:
                abs_drawdowns.append(dd)
            # 块3：环境分组——信号日市场姿态（market_pulse_history.posture_class）
            end_abs = _raw_float(row["end_return_pct"])
            if end_abs is not None:
                _pd = str(row["pick_date"]) if "pick_date" in row.keys() else ""
                bucket = by_regime.setdefault(regime_map.get(_pd, ""), {"n": 0, "win": 0, "sum": 0.0})
                bucket["n"] += 1
                bucket["sum"] += end_abs
                if end_abs > 0:
                    bucket["win"] += 1
            for src, dst in field_buckets:
                value = _raw_float(row[src])
                if value is not None:
                    dst.append(value)
            # 日均口径收集：已结算且带终局超额的票按信号日归桶
            _ed_ex = _raw_float(row["end_excess_pct"])
            if _ed_ex is not None:
                _pd_key = str(row["pick_date"]) if "pick_date" in row.keys() else ""
                end_excess_by_day.setdefault(_pd_key, []).append(_ed_ex)

    def build_curve(buckets):
        import statistics as _st

        curve = []
        for day_index in range(hold_days):
            bucket = buckets[day_index]
            if bucket:
                avg = round(sum(bucket) / len(bucket), 2)
                win = round(sum(1 for v in bucket if v > 0) / len(bucket) * 100, 1)
                if len(bucket) >= 2:
                    median = round(_st.median(bucket), 2)
                    p25 = round(_st.quantiles(bucket, n=4)[0], 2)
                    p75 = round(_st.quantiles(bucket, n=4)[2], 2)
                else:
                    median, p25, p75 = avg, avg, avg
            else:
                avg, win, median, p25, p75 = 0.0, 0.0, 0.0, 0.0, 0.0
            curve.append({
                "day": day_index + 1, "avg_ret": avg, "win_rate": win,
                "sample": len(bucket), "median": median, "p25": p25, "p75": p75,
            })
        return curve

    def mean(values):
        return round(sum(values) / len(values), 2) if values else None

    def frac(values, predicate):
        return round(sum(1 for v in values if predicate(v)) / len(values) * 100, 1) if values else None

    def _median(values):
        import statistics as _st
        return round(_st.median(values), 2) if len(values) >= 2 else (round(values[0], 2) if values else None)

    def _best_exit_day(curve_list):
        if not curve_list:
            return None
        best = max(curve_list, key=lambda p: p["avg_ret"])
        return best["day"] if best["sample"] > 0 else None

    curve = build_curve(abs_curve_buckets)
    curve_excess = build_curve(exc_curve_buckets)
    # 日均口径：每日均值 → 对日平均（与按票 avg_end_excess 并排，供解读
    # 「大票量日是否主导了均值」；天数<2 时无意义返回 None）
    day_means = [sum(v) / len(v) for v in end_excess_by_day.values() if v]
    avg_end_excess_by_day = (
        round(sum(day_means) / len(day_means), 2) if len(day_means) >= 2 else None
    )
    return {
        "screener_id": int(screener["id"]),
        "name": screener["name"],
        "hold_days": hold_days,
        "target_pct": target,
        "benchmark": benchmark,
        "benchmark_name": BENCHMARK_NAMES.get(benchmark, benchmark),
        "window": window,
        "total_picks": len(rows) - legacy_excluded - shadow_excluded,
        "settled_picks": settled_count,
        "legacy_excluded": legacy_excluded,
        "shadow_excluded": shadow_excluded,
        "avg_day2_margin": mean(day2_margins),
        "avg_max_drawdown": mean(abs_drawdowns),
        "by_regime": [
            {
                "regime": {"attack": "进攻", "trial": "试错", "defend": "防守"}.get(key, "未标注"),
                "n": val["n"],
                "win_rate": round(val["win"] / val["n"] * 100, 1) if val["n"] else None,
                "avg_end": round(val["sum"] / val["n"], 2) if val["n"] else None,
            }
            for key, val in sorted(by_regime.items(), key=lambda kv: {"attack": 0, "trial": 1, "defend": 2, "": 3}.get(kv[0], 3))
        ],
        "curve": curve,
        "curve_excess": curve_excess,
        "avg_max_return": mean(abs_max),
        "avg_end_return": mean(abs_end),
        "avg_next_day_return": mean(abs_next),
        "win_end": frac(abs_end, lambda v: v > 0),
        "win_max": frac(abs_max, lambda v: v > 0),
        "win_next": frac(abs_next, lambda v: v > 0),
        "hit_end": frac(abs_end, lambda v: v >= target),
        "hit_max": frac(abs_max, lambda v: v >= target),
        "hit_next": frac(abs_next, lambda v: v >= target),
        "avg_max_excess": mean(exc_max),
        "avg_end_excess": mean(exc_end),
        "avg_end_excess_by_day": avg_end_excess_by_day,
        "days_in_day_avg": len(day_means),
        "avg_next_excess": mean(exc_next),
        "win_end_excess": frac(exc_end, lambda v: v > 0),
        "win_max_excess": frac(exc_max, lambda v: v > 0),
        "win_next_excess": frac(exc_next, lambda v: v > 0),
        "hit_end_excess": frac(exc_end, lambda v: v >= target),
        "hit_max_excess": frac(exc_max, lambda v: v >= target),
        "hit_next_excess": frac(exc_next, lambda v: v >= target),
        "median_end_return": _median(abs_end),
        "median_end_excess": _median(exc_end),
        "best_exit_day": _best_exit_day(curve_excess),
    }


# ---------------- 选股器 CRUD ----------------

@router.get("", response_model=List[ScreenerOut])
def list_screeners(include_archived: bool = Query(False)):
    conn = get_conn()
    if include_archived:
        rows = conn.execute("SELECT * FROM screeners ORDER BY archived, sort_order, id").fetchall()
    else:
        rows = conn.execute("SELECT * FROM screeners WHERE archived=0 ORDER BY sort_order, id").fetchall()
    out = [_screener_out(conn, row) for row in rows]
    conn.close()
    return out


@router.post("", response_model=ScreenerOut, dependencies=[Depends(require_local_write)])
def create_screener(body: ScreenerCreate):
    conn = get_conn()
    try:
        # 同名重建 = 用户显式复活被删除的器（2026-10-30 审查 C4）→ 清墓碑
        clear_screener_tombstone(body.name.strip(), conn)
        conn.execute(
            """INSERT INTO screeners (name, description, hold_days, target_pct, benchmark, color, sort_order)
            VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (body.name.strip(), body.description, body.hold_days, body.target_pct, body.benchmark, body.color, body.sort_order),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        raise HTTPException(status_code=400, detail="选股器名字已存在")
    row = conn.execute("SELECT * FROM screeners WHERE id=last_insert_rowid()").fetchone()
    out = _screener_out(conn, row)
    conn.close()
    return out


@router.get("/today-overview", response_model=TodayOverviewOut)
def today_overview(date: Optional[str] = Query(None)):
    """今日候选总览（2026-09-08 块4）：跨器按股票合并——一行一票，展开看各策略证据。

    多策略命中只作线索（多器可能共用同一份资金/板块数据），不构成胜率加成；
    settled/一字票不进总览（是历史不是候选）。
    """
    conn = get_conn()
    try:
        if not date:
            row = conn.execute(
                "SELECT MAX(p.pick_date) AS d FROM screener_picks p "
                "JOIN screeners s ON s.id=p.screener_id WHERE s.archived=0"
            ).fetchone()
            date = row["d"] if row else None
        if not date:
            return {"date": None, "items": []}
        rows = conn.execute(
            """SELECT p.screener_id, p.symbol, p.name, p.note, p.risk_level,
                      p.day_returns, p.sector, s.name AS screener_name, s.sort_order
               FROM screener_picks p JOIN screeners s ON s.id=p.screener_id
               WHERE p.pick_date=? AND s.archived=0 AND p.settled=0 AND p.unbuyable=0
                 AND p.note NOT LIKE '影子·%'
               ORDER BY s.sort_order, p.id""",
            (date,),
        ).fetchall()
        import pick_thesis

        thesis_maps: dict[int, dict] = {}
        for sid in {int(r["screener_id"]) for r in rows}:
            thesis_maps[sid] = pick_thesis.get_thesis_map(sid, conn)
        merged: dict[str, dict] = {}
        for r in rows:
            sym = str(r["symbol"])
            entry = merged.setdefault(sym, {
                "symbol": sym, "name": r["name"] or sym, "sector": r["sector"] or "",
                "strategies": [], "latest_cum": None, "best_sort": r["sort_order"],
            })
            try:
                dr = _parse_day_returns(r["day_returns"])
                # 末个有效值：末位是 null 占位（停牌）时不能把 latest_cum 顶丢
                latest = next((v for v in reversed(dr) if v is not None), None)
            except Exception:
                latest = None
            if latest is not None and (entry["latest_cum"] is None):
                entry["latest_cum"] = latest
            entry["strategies"].append({
                "screener_id": r["screener_id"], "screener_name": r["screener_name"],
                "note": r["note"] or "", "risk": r["risk_level"] or "",
                "thesis": thesis_maps.get(r["screener_id"], {}).get(f"{sym}@{date}"),
            })
        items = sorted(merged.values(), key=lambda x: (x["best_sort"], x["symbol"]))
        # 证据层（2026-10-02）：每策略附 tier/证据卡，候选附分层与红线旗——
        # 读取时现算（战绩随结算更新），多器命中不加分只作排序次键
        try:
            import screener_intelligence

            items = screener_intelligence.annotate_overview_items(conn, str(date), items)
        except Exception:
            logger.exception("overview_evidence_annotate_failed date=%s", date)
        return {"date": date, "items": items, "count": len(items)}
    finally:
        conn.close()


@router.get("/family-exit-discipline")
def get_family_exit_discipline():
    """① T+1 退出纪律（2026-09-16 拍板）：第2日边际按器现算，建议卡「退出」行数据源。"""
    conn = get_conn()
    try:
        import regime_stats

        return regime_stats.family_exit_discipline(conn)
    except Exception:
        logger.exception("family_exit_discipline_failed")
        return {"text": "口径：信号T→T+1开盘买入→最早T+2可卖（T+1收盘仅浮盈观察）。默认最早可卖日兑现离场、不恋战（全家第2日边际普遍为负）",
                "exceptions": [], "rule_note": ""}
    finally:
        conn.close()


@router.get("/regime-fit", response_model=RegimeFitOut)
def screener_regime_fit():
    """今日盘面 × 器适配榜（2026-10-02 拍板，读取时现算）。

    回答「今天这个盘面该优先看哪些器」：以最新信号日的沪深300 四档为当前
    盘面，给每个现役器出证据卡（分级×现行代 T+1 战绩×该档切片），按
    强→正→弱、A→B 排序。仅排序观察非买卖指令；n 不足在 chip 里明示。
    """
    conn = get_conn()
    try:
        import regime_stats
        import screener_intelligence as si
        import screener_tiers

        row = conn.execute(
            "SELECT MAX(p.pick_date) AS d FROM screener_picks p "
            "JOIN screeners s ON s.id=p.screener_id WHERE s.archived=0",
        ).fetchone()
        date_iso = str(row["d"]) if row and row["d"] else _latest_trade_date_iso()
        tag, pct = regime_stats.regime_of_date(date_iso)
        screeners = conn.execute(
            "SELECT id, name, sort_order FROM screeners WHERE archived=0 ORDER BY sort_order, id",
        ).fetchall()
        memo: dict = {}
        items = []
        for s in screeners:
            sid = int(s["id"])
            ev = si.evidence_for(conn, sid, date_iso, memo)
            items.append({
                "screener_id": sid,
                "name": str(s["name"] or ""),
                "tier": ev["tier"],
                "tier_label": ev["tier_label"],
                "strength": ev["strength"],
                "strength_label": ev["strength_label"],
                "chip": ev["chip"],
                "sort_order": int(s["sort_order"] or 0),
                # 10-02 契约2 数据源：结构化档切片（chip 是文案不可机读）——
                # 前端据 bench_pct+此切片拼 ScreenerRegimeStatsMap 做盘面感知排序
                "evidence": {
                    "regime_tag": ev["regime_tag"],
                    "regime": ev["regime"],
                    "all": ev["all"],
                    "exit_basis": ev["exit_basis"],
                },
            })
        items.sort(key=lambda x: (
            si.STRENGTH_RANK.get(x["strength"], 2),
            screener_tiers.TIER_RANK.get(x["tier"], 1),
            x["sort_order"], x["screener_id"],
        ))
        return {
            "date": date_iso,
            "regime_tag": tag,
            "bench_pct": pct,
            "items": items,
            "count": len(items),
        }
    except Exception as exc:
        # 失败态必须与空态区分（Codex 复查 2026-10-02）：真实异常显式 500，
        # 不伪装成「暂无现役选股器」空结果——同文件板块异动/超跌反转路由同款。
        logger.exception("regime_fit_failed")
        raise HTTPException(status_code=500, detail="器适配榜读取失败，请稍后重试") from exc
    finally:
        conn.close()


@router.get("/breadth-switch", response_model=BreadthSwitchOut)
def screener_breadth_switch():
    """宽度开关·前向验证（2026-11-19 拍板，只标注不拦截，读取时现算）。

    今日状态取最新现役信号日（同 /regime-fit 取法）；总账/分器按 开/关/未知 ×
    回测期/前向期 分账；裁决只对前向期合并总账「开」出文案，不改任何闸。
    宽度表缺失 → 状态未知（模块内降级）；其它真实异常显式 500（同 regime-fit 口径）。
    """
    import breadth_switch as bs

    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT MAX(p.pick_date) AS d FROM screener_picks p "
            "JOIN screeners s ON s.id=p.screener_id WHERE s.archived=0",
        ).fetchone()
        date_iso = str(row["d"]) if row and row["d"] else _latest_trade_date_iso()
        book = bs.ledger(conn)
        return {
            "date": date_iso or None,
            "today": bs.switch_of_date(conn, date_iso) if date_iso else bs._unknown("无信号日"),
            "params": {"window": bs.WINDOW, "threshold": bs.THRESHOLD,
                       "forward_start": bs.FORWARD_START, "verdict_min_days": bs.VERDICT_MIN_DAYS},
            "total": book["total"],
            "per_screener": book["per_screener"],
            "verdict": bs.verdict(book["total"].get("forward", {}).get("开")),
        }
    except Exception as exc:
        logger.exception("breadth_switch_failed")
        raise HTTPException(status_code=500, detail="宽度开关读取失败，请稍后重试") from exc
    finally:
        conn.close()


def sweep_archived_screener_evals() -> int:
    """全库未结算选股器清扫（2026-09-16 拍板C + 2026-12-08 进化审 Wave 3 扩面）。

    不仅清扫退役器（archived=1），也覆盖因后续交易日被门控拦截而提前 return
    跳过 evaluate_in_progress() 的现役器（实锤 #11/#17 滞留未结算），保证全库
    证据链不因门控停扫而停摆。保留原函数名兼容既有调用方。
    """
    swept = 0
    conn = get_conn()
    try:
        today_iso = _latest_trade_date_iso()
        rows = conn.execute(
            """SELECT s.id, s.hold_days, s.benchmark FROM screeners s
               WHERE EXISTS(
                 SELECT 1 FROM screener_picks p
                 WHERE p.screener_id=s.id AND p.settled=0)""",
        ).fetchall()
        for row in rows:
            try:
                bench = _benchmark_by_date(row["benchmark"])
                _ensure_in_progress_evaluated(
                    conn, int(row["id"]), int(row["hold_days"]), today_iso, bench)
                swept += 1
            except Exception:
                logger.exception("pending_eval_sweep_failed sid=%s", row["id"])
        return swept
    finally:
        conn.close()


sweep_pending_screener_evals = sweep_archived_screener_evals


@router.get("/scan-status")
def get_scan_status():
    """两条盘后调度链的当日状态：为什么今天还没更新 / 已经扫到哪。

    - signal_chain：错峰链（#2 板块异动 / #8 超跌反转 / #11 趋势确立），
      指数日线晚到时按个股日线降级先行（#11 需指数，挂起等发布）。
    - decision_chain：判词链（判词 → #12/#13/#17/#18 串行补跑），
      刻意等指数日线发布，不降级。
    - screeners：每个选股器最新批次日期，供前端对照"今天缺谁"。
    """
    import decision_engine
    import signal_screener

    # 「今日」按交易日口径（周末/节假日=最近开市日）：两条链的 last_runs 记的
    # 都是交易日，拿自然日对比会把休息日 15 点后全天误报成「今日尚无批次」
    today = _latest_trade_date_iso() or datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    signal_status = signal_screener.get_scan_status()
    decision_status = decision_engine.get_chain_status()
    last_runs = {
        **(signal_status.get("last_runs") or {}),
        **(decision_status.get("last_runs") or {}),
    }
    screeners_out = []
    try:
        conn = get_conn()
        try:
            rows = conn.execute(
                """SELECT s.id, s.name, s.archived, MAX(p.pick_date) AS latest
                   FROM screeners s
                   LEFT JOIN screener_picks p ON p.screener_id = s.id
                   GROUP BY s.id, s.name, s.archived
                   ORDER BY s.id""",
            ).fetchall()
            screeners_out = [
                {
                    "id": int(row["id"]),
                    "name": row["name"],
                    "archived": bool(row["archived"]),
                    "latest_pick_date": row["latest"] or "",
                    "scanned_today": any(
                        last_runs.get(key) == today
                        for key in _SCAN_KEYS_BY_SCREENER_NAME.get(str(row["name"]), ())
                    ),
                }
                for row in rows
            ]
        finally:
            conn.close()
    except Exception:
        logger.exception("scan_status_screeners_failed")
    return {
        "today": today,
        "signal_chain": signal_status,
        "decision_chain": decision_status,
        "screeners": screeners_out,
    }


def _resolve_scan_date_or_400(date: Optional[str]) -> Optional[str]:
    """scan 端点日期守卫（2026-09-23 全板块审查 P1-G）。

    显式传「今日」但日线未发布时，resolve_trade_date(force=True) 会静默钳回
    上一已发布日，随后 replace_today_picks 把那一日的批次 DELETE 重插、评估
    状态重置——用户以为在补扫今日，实际破坏了昨日数据。与 add_picks 的
    入选日守卫同款口径：钳日即 400 拒扫，不带 date 走各器默认（内部对齐
    最新已发布交易日，无覆盖风险）。
    """
    if not date:
        return None
    try:
        compact = tc.resolve_trade_date(date, force=True)
    except tc.TushareTokenRequiredError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception:
        logger.exception("解析扫描日期失败 date=%s", date)
        raise HTTPException(
            status_code=400,
            detail=f"无法确认 {date} 是否为已发布交易日，请稍后重试",
        )
    requested = str(date).replace("-", "")
    if compact != requested:
        raise HTTPException(
            status_code=400,
            detail=(f"{date} 行情未发布（最近已发布 "
                    f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}）——"
                    "补扫未发布日会静默覆盖上一交易日的批次，已拒绝；"
                    "不带 date 参数则按最新已发布交易日扫描"),
        )
    return compact


def _run_scan_sync(label: str, sync_fn, date: Optional[str]):
    """统一执行选股器同步：Token 缺失返回 503，其余异常记日志并返回脱敏 500。"""
    compact = _resolve_scan_date_or_400(date)
    try:
        result = sync_fn(compact)
        _annotate_redline(result.get("date"))
        return result
    except tc.TushareTokenRequiredError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception:
        logger.exception("%s同步失败 date=%s", label, date)
        raise HTTPException(status_code=500, detail=f"{label}同步失败，请稍后重试")


@router.post("/scan/sector", dependencies=[Depends(require_local_write)])
def scan_sector(date: Optional[str] = Query(None)):
    """手动触发：扫描今日「板块·右侧异动」信号，自动入库专用选股器。"""
    import sector_screener
    return _run_scan_sync("板块异动扫描", sector_screener.sync_sector_today, date)


@router.post("/scan/oversold-rebound", dependencies=[Depends(require_local_write)])
def scan_oversold_rebound(date: Optional[str] = Query(None)):
    """手动触发：扫描今日「点火·超跌首板」票，自动入库专用选股器。"""
    import oversold_rebound_screener
    return _run_scan_sync("超跌反转扫描", oversold_rebound_screener.sync_oversold_rebound_today, date)


@router.post("/scan/trend-confirm", dependencies=[Depends(require_local_write)])
def scan_trend_confirm(date: Optional[str] = Query(None)):
    """手动触发：扫描今日「趋势·右侧确立」票，自动入库专用选股器。"""
    import trend_confirm_screener
    return _run_scan_sync("趋势确立扫描", trend_confirm_screener.sync_trend_confirm_today, date)


@router.post("/scan/mainline-offense", dependencies=[Depends(require_local_write)])
def scan_mainline_offense(date: Optional[str] = Query(None)):
    """手动触发：扫描今日「共振·主线进攻」票（共振家族龙头∪游资合力），自动入库专用选股器。"""
    import offense_screener
    return _run_scan_sync("主线前排扫描", offense_screener.sync_mainline_offense_today, date)


@router.post("/scan/left-consolidation", dependencies=[Depends(require_local_write)])
def scan_left_consolidation(date: Optional[str] = Query(None)):
    """手动触发：扫描今日「企稳·支撑低吸」票（主线/回流/修复板块小票深跌后3天不新低），自动入库专用选股器。"""
    import left_consolidation_screener
    return _run_scan_sync("左侧企稳扫描", left_consolidation_screener.sync_left_consolidation_today, date)


@router.post("/scan/contrarian-core", dependencies=[Depends(require_local_write)])
def scan_contrarian_core(date: Optional[str] = Query(None)):
    """手动触发：扫描「抗跌·逆势核心」票（防守日逆市上涨板块的逆市涨停核心），自动入库专用选股器。"""
    import contrarian_core_screener
    return _run_scan_sync("逆势抗跌核心扫描", contrarian_core_screener.sync_contrarian_core_today, date)


@router.post("/scan/board-strongest", dependencies=[Depends(require_local_write)])
def scan_board_strongest(date: Optional[str] = Query(None)):
    """手动触发：扫描「头牌·板块最强」票（下跌日涨停聚集线的5日前5∩红盘∩成交额最大），自动入库专用选股器。"""
    import board_strongest_screener
    return _run_scan_sync("板块内最强扫描", board_strongest_screener.sync_board_strongest_today, date)


@router.post("/scan/board-strongest-open", dependencies=[Depends(require_local_write)])
def scan_board_strongest_open(date: Optional[str] = Query(None)):
    """手动触发：扫描「头牌·无门实验」票（#17 三步选法拆门天天跑，四桶标注攒样本给 #17 重画门，实验器非买入指令）。"""
    import board_strongest_open_screener
    return _run_scan_sync("头牌无门实验扫描", board_strongest_open_screener.sync_board_strongest_open_today, date)


@router.post("/scan/limit-ladder", dependencies=[Depends(require_local_write)])
def scan_limit_ladder(date: Optional[str] = Query(None)):
    """手动触发：扫描「接力·连板晋级」票（情绪门控+低位健康晋级），自动入库专用选股器。"""
    import limit_ladder_screener
    return _run_scan_sync("连板梯队扫描", limit_ladder_screener.sync_limit_ladder_today, date)


@router.post("/scan/mainline-pullback", dependencies=[Depends(require_local_write)])
def scan_mainline_pullback(date: Optional[str] = Query(None)):
    """手动触发：扫描「回调·核心低吸」票（主线/回流家族核心票浅回调右侧低吸），自动入库专用选股器。"""
    import mainline_pullback_screener
    return _run_scan_sync("主线核心回调低吸扫描", mainline_pullback_screener.sync_mainline_pullback_today, date)


@router.post("/scan/laggard-rotation", dependencies=[Depends(require_local_write)])
def scan_laggard_rotation(date: Optional[str] = Query(None)):
    """手动触发：扫描「补涨·卡位轮动」票（有高度标杆的主线板块内未启动低位票），自动入库专用选股器。"""
    import laggard_rotation_screener
    return _run_scan_sync("主线补涨卡位轮动扫描", laggard_rotation_screener.sync_laggard_rotation_today, date)


@router.post("/scan/first-board-liquid", dependencies=[Depends(require_local_write)])
def scan_first_board_liquid(date: Optional[str] = Query(None)):
    """手动触发：扫描「一进二·换手首板」票（充分换手盘中首板，与#18冷门臂双流派对照），自动入库专用选股器。"""
    import first_board_liquid_screener
    return _run_scan_sync("首板换手对照观察扫描", first_board_liquid_screener.sync_first_board_liquid_today, date)


@router.post("/scan/turning-first-board", dependencies=[Depends(require_local_write)])
def scan_turning_first_board_ep(date: Optional[str] = Query(None)):
    """手动触发：扫描「转折·窗口首板」（转折日首板全量，与转折池面板同源）。"""
    import turning_first_board_screener
    return _run_scan_sync("转折窗口首板扫描", turning_first_board_screener.sync_turning_first_board_today, date)


@router.post("/scan/node-2to3", dependencies=[Depends(require_local_write)])
def scan_node_2to3_ep(date: Optional[str] = Query(None)):
    """手动触发：扫描「节点·2进3攻击窗」（当日2板票+量价质量标注）。"""
    import node_2to3_screener
    return _run_scan_sync("2进3攻击窗扫描", node_2to3_screener.sync_2to3_node_today, date)


@router.post("/scan/old-cycle-pullback", dependencies=[Depends(require_local_write)])
def scan_old_cycle_pullback_ep(date: Optional[str] = Query(None)):
    """手动触发：扫描「老周期·前排回捞」（二分环境下老周期前排回捞位）。"""
    import old_cycle_pullback_screener
    return _run_scan_sync("老周期前排回捞扫描", old_cycle_pullback_screener.sync_old_cycle_pullback_today, date)


@router.post("/scan/alive-stock", dependencies=[Depends(require_local_write)])
def scan_alive_stock_ep(date: Optional[str] = Query(None)):
    """手动触发：扫描「活口·该弱不弱」（退潮日主动封死的活口突围票）。"""
    import alive_stock_screener
    return _run_scan_sync("退潮活口扫描", alive_stock_screener.sync_alive_stock_today, date)


@router.post("/scan/fund-accumulation", dependencies=[Depends(require_local_write)])
def scan_fund_accumulation_ep(date: Optional[str] = Query(None)):
    """手动触发：扫描「埋伏·资金吸筹」票（主力连续净流入+散户交筹、尚未涨停），自动入库专用选股器。"""
    import fund_accumulation_screener
    return _run_scan_sync("主力吸筹埋伏扫描", fund_accumulation_screener.sync_fund_accumulation_today, date)


@router.post("/scan/weak-market-accumulation", dependencies=[Depends(require_local_write)])
def scan_weak_market_accumulation_ep(date: Optional[str] = Query(None)):
    """手动触发：扫描「弱市·止跌吸筹」影子票（弱势日止跌转折+主力由出转入，实验器非买入指令）。"""
    import weak_market_accumulation_screener
    return _run_scan_sync("弱市止跌吸筹扫描", weak_market_accumulation_screener.sync_weak_market_accumulation_today, date)


@router.post("/scan/ma5-core", dependencies=[Depends(require_local_write)])
def scan_ma5_core_ep(date: Optional[str] = Query(None)):
    """手动触发：扫描「贴线·核心低吸」票（涨停聚集线内紧贴 MA5 的未涨停核心标的，退潮期自动转 shadow 轨）。"""
    import ma5_core_screener
    return _run_scan_sync("贴线核心低吸扫描", ma5_core_screener.sync_ma5_core_today, date)


@router.post("/scan/v-rebound", dependencies=[Depends(require_local_write)])
def scan_v_rebound_ep(date: Optional[str] = Query(None)):
    """手动触发：扫描「右坡·V形确认」票（深跌+右坡首次确认），自动入库专用选股器。"""
    import v_rebound_screener
    return _run_scan_sync("V形右坡确认扫描", v_rebound_screener.sync_v_rebound_today, date)


@router.post("/scan/oversold-launch", dependencies=[Depends(require_local_write)])
def scan_oversold_launch_ep(date: Optional[str] = Query(None)):
    """手动触发：扫描「蓄势·地量启动」票（超跌+地量横盘+启动日+主力留守，T-1 埋伏观察票非买入指令），自动入库专用选股器。"""
    import oversold_launch_screener
    return _run_scan_sync("蓄势地量启动扫描", oversold_launch_screener.sync_oversold_launch_today, date)


# ---- 打新底仓（半年冻结池 + 每日便宜度，观察清单非买卖指令）----

@router.get("/dxc")
def get_dxc_base():
    """当前半年底仓池 + 每日便宜度读数。错峰链 17:35 每日静默刷新。"""
    import dxc_screener
    return dxc_screener.get_dxc_overview()


@router.post("/dxc/refresh", dependencies=[Depends(require_local_write)])
def refresh_dxc_base():
    """手动刷新底仓读数；同日重跑覆盖每日指标，不重复记账。"""
    import dxc_screener
    try:
        result = dxc_screener.sync_dxc()
        return {**result, "overview": dxc_screener.get_dxc_overview()}
    except tc.TushareTokenRequiredError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception:
        logger.exception("dxc_refresh_failed")
        raise HTTPException(status_code=500, detail="打新底仓刷新失败，请稍后重试")


# ---- 单源实证法庭与交易可执行性显微镜（2026-12-09 深度重构，纯只读不联网）----

@router.get("/court")
def get_screener_court(
    cost: float = Query(0.2, ge=0.0, le=2.0),
    include_archived: bool = Query(False),
    stop_loss_pct: float = Query(-5.0, ge=-20.0, le=-0.5),
):
    """全家族选股器单源实证法庭（聚类 Bootstrap + 全历史试验空间多重检验校正 + 微观结构损耗）。"""
    import screener_court
    conn = get_conn()
    try:
        return screener_court.get_cached_court(
            conn,
            cost=cost,
            include_archived=include_archived,
            stop_loss_pct=stop_loss_pct,
        )
    finally:
        conn.close()


@router.get("/court/snapshots")
def get_screener_court_snapshots(limit: int = Query(20, ge=1, le=100)):
    """查询不可变前向预注册快照列表。"""
    import screener_court
    conn = get_conn()
    try:
        return {"items": screener_court.list_court_snapshots(conn, limit=limit)}
    finally:
        conn.close()


@router.post("/court/snapshot", dependencies=[Depends(require_local_write)])
def create_screener_court_snapshot(cost: float = Query(0.2, ge=0.0, le=2.0)):
    """固化一条带版本哈希与 SHA-256 摘要的不可变前向预注册快照。"""
    import screener_court
    conn = get_conn()
    try:
        return screener_court.record_court_snapshot(conn, cost=cost)
    finally:
        conn.close()


@router.get("/{screener_id}/court-detail")
def get_screener_court_detail(
    screener_id: int,
    cost: float = Query(0.2, ge=0.0, le=2.0),
    stop_loss_pct: float = Query(-5.0, ge=-20.0, le=-0.5),
):
    """单选股器深度显微镜：损耗瀑布、MFE/MAE、同基线等权反事实、时间衰退与三档成本敏感性。"""
    import screener_court
    conn = get_conn()
    try:
        detail = screener_court.evaluate_screener_court_detail(
            conn, screener_id, cost=cost, stop_loss_pct=stop_loss_pct,
        )
        if detail is None:
            raise HTTPException(status_code=404, detail="选股器不存在")
        return detail
    finally:
        conn.close()


@router.patch("/{screener_id}", response_model=ScreenerOut, dependencies=[Depends(require_local_write)])
def update_screener(screener_id: int, body: ScreenerUpdate):
    conn = get_conn()
    row = conn.execute("SELECT * FROM screeners WHERE id=?", (screener_id,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="选股器不存在")
    data = body.model_dump(exclude_unset=True)
    if "archived" in data and data["archived"] is not None:
        data["archived"] = 1 if data["archived"] else 0
    if data.get("name"):
        data["name"] = data["name"].strip()
    if data:
        # 改名撞墓碑名 → 拒（2026-10-30 挑刺四轮：改名清碑后改走，墓碑丢失、
        # 夜间链可复活被删器）。唯一清碑路径 = POST 同名显式重建。
        if data.get("name") and screener_tombstoned(data["name"], conn):
            conn.close()
            raise HTTPException(
                status_code=400,
                detail="该名字属于已删除的选股器（墓碑在册）：改名占用会让删除防复活失效。"
                       "如需复活请删除后用 POST 同名重建，或换一个名字",
            )
        assignments = ",".join(f"{key}=?" for key in data)
        try:
            conn.execute(
                f"UPDATE screeners SET {assignments}, updated_at=datetime('now','localtime') WHERE id=?",
                [*data.values(), screener_id],
            )
            conn.commit()
        except sqlite3.IntegrityError:
            conn.close()
            raise HTTPException(status_code=400, detail="选股器名字已存在")
    row = conn.execute("SELECT * FROM screeners WHERE id=?", (screener_id,)).fetchone()
    out = _screener_out(conn, row)
    conn.close()
    return out


@router.delete("/{screener_id}", dependencies=[Depends(require_local_write)])
def delete_screener(screener_id: int):
    conn = get_conn()
    row = conn.execute(
        "SELECT id, name FROM screeners WHERE id=?", (screener_id,)
    ).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="选股器不存在")
    conn.execute("DELETE FROM screener_picks WHERE screener_id=?", (screener_id,))
    # 卫星表级联（2026-10-30 审查 C4）：此前只级联 picks+screeners，scan_batches/
    # scan_gate_blocks/pick_thesis_status 死 id 行永久孤儿。卫星表按需惰性建表，
    # 新库可能无表——无表即无行可删。
    for table in ("scan_batches", "scan_gate_blocks", "pick_thesis_status"):
        try:
            conn.execute(f"DELETE FROM {table} WHERE screener_id=?", (screener_id,))
        except sqlite3.OperationalError:
            pass
    # 墓碑（2026-10-30 审查 C4）：夜间链 ensure_screener 按名 get-or-create，
    # 无墓碑则删掉的器当晚以新 id 空历史复活；见碑即拒，显式复活=同名重建
    write_screener_tombstone(str(row["name"]), conn)
    conn.execute("DELETE FROM screeners WHERE id=?", (screener_id,))
    conn.commit()
    conn.close()
    return {"deleted": screener_id}


# ---------------- 每日入选录入 ----------------

@router.get("/{screener_id}/picks", response_model=List[ScreenerPickOut])
def list_picks(screener_id: int, date: Optional[str] = Query(None), *, request: Request = None):
    conn = get_conn()
    screener = conn.execute("SELECT * FROM screeners WHERE id=?", (screener_id,)).fetchone()
    if not screener:
        conn.close()
        raise HTTPException(status_code=404, detail="选股器不存在")
    # 惰性评估/付费拉取/thesis 落库只对本机工作台触发（2026-10-30 审查 C2）：
    # 远程只读设备的 GET 只读，不写库不花配额（新鲜度由写入路径+夜间链兜底）
    if _may_lazy_evaluate(request):
        today_iso = _latest_trade_date_iso()
        bench = _benchmark_by_date(screener["benchmark"])
        _ensure_in_progress_evaluated(conn, screener_id, int(screener["hold_days"]), today_iso, bench)
    if date:
        rows = conn.execute(
            "SELECT * FROM screener_picks WHERE screener_id=? AND pick_date=? ORDER BY id DESC",
            (screener_id, date),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM screener_picks WHERE screener_id=? ORDER BY pick_date DESC, id DESC",
            (screener_id,),
        ).fetchall()
    out = [_pick_out(row) for row in rows]
    # ③ 行情档标注（2026-09-16 拍板）：信号日档位 × 本器该档战绩，批次头/票面
    # 直接展示；一次战绩查询逐日复用。基准缺失只标「未知」，不阻塞列表
    try:
        import regime_stats

        annotations = regime_stats.annotate_dates(
            conn, screener_id, [row["pick_date"] for row in rows])
        for item in out:
            ann = annotations.get(item.get("pick_date"))
            if ann:
                item["regime_tag"] = ann.get("regime")
                item["regime_badge"] = ann.get("badge") or ""
    except Exception:
        logger.exception("regime_annotate_failed sid=%s", screener_id)
    # 块1b：批次标记透出——重建样本（补扫/周末重放）前端打徽章、统计可分轨
    try:
        kinds = dict(conn.execute(
            "SELECT pick_date, sample_kind FROM scan_batches WHERE screener_id=?",
            (screener_id,)).fetchall())
        for item in out:
            item["sample_kind"] = kinds.get(item.get("pick_date"), "live")
    except Exception:
        pass
    # 块2：入选条件状态附带（v2 2026-10-02 全器通用：专用评估器优先，无则价格代理）。
    # 惰性刷新与懒评估同路径同门控（2026-10-30 审查 C2）：GET 里的 DB 写只对
    # 本机工作台生效；note 编辑后的刷新改由 update_pick 写路径钩子承担
    if _may_lazy_evaluate(request):
        try:
            import pick_thesis

            pick_thesis.refresh_thesis_statuses(screener_id, conn)
        except Exception:
            logger.exception("thesis_lazy_refresh_failed sid=%s", screener_id)
    try:
        import pick_thesis

        thesis = pick_thesis.get_thesis_map(screener_id, conn)
        for item in out:
            item["thesis"] = thesis.get(f"{item.get('symbol')}@{item.get('pick_date')}")
    except Exception:
        pass
    # 证据层（2026-10-02）：同票当日他器命中 + 红线旗——器间交互在单器列表可见
    try:
        import screener_intelligence

        screener_intelligence.attach_cross_hits(conn, out, screener_id)
    except Exception:
        logger.exception("picks_cross_hits_failed sid=%s", screener_id)
    conn.close()
    return out


@router.post("/{screener_id}/picks", response_model=List[ScreenerPickOut], dependencies=[Depends(require_local_write)])
def add_picks(screener_id: int, body: ScreenerPickBatchCreate):
    conn = get_conn()
    screener = conn.execute("SELECT * FROM screeners WHERE id=?", (screener_id,)).fetchone()
    if not screener:
        conn.close()
        raise HTTPException(status_code=404, detail="选股器不存在")
    symbols = list(dict.fromkeys(str(s).strip() for s in body.symbols if str(s).strip()))
    if not symbols:
        conn.close()
        raise HTTPException(status_code=400, detail="请至少输入一个股票代码")
    # 入选日必须是已发布交易日（2026-09-10 审查）：周末/未发布日录入后
    # resolve_pick_entry 永远拿不到当日基准，行内 entry 字段常空、每次惰性
    # 评估都为它重拉行情+备源、永不结算=僵尸行
    pick_compact = str(body.pick_date or "").replace("-", "")
    if len(pick_compact) != 8 or not pick_compact.isdigit():
        conn.close()
        raise HTTPException(status_code=400, detail=f"入选日格式应为 YYYY-MM-DD（收到 {body.pick_date!r}）")
    try:
        resolved_compact = tc.resolve_trade_date(pick_compact, force=True)
    except tc.TushareTokenRequiredError as exc:
        conn.close()
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception:
        logger.exception("resolve_pick_date_failed date=%s", body.pick_date)
        conn.close()
        raise HTTPException(
            status_code=400,
            detail=f"无法确认入选日 {body.pick_date} 是否为已发布交易日，请稍后重试",
        )
    if resolved_compact != pick_compact:
        conn.close()
        raise HTTPException(
            status_code=400,
            detail=(f"{body.pick_date} 不是已发布交易日（最近已发布 "
                    f"{resolved_compact[:4]}-{resolved_compact[4:6]}-{resolved_compact[6:8]}）——"
                    "非交易日录入会生成永不结算的僵尸行，请改选已发布交易日"),
        )
    today_iso = _latest_trade_date_iso()

    # note 分类标记写入口校验 + 影子分轨对齐（2026-10-30 审查 C5）：调用方
    # note 不得伪造/剥除 旧规·/影子· 前缀与「红线」字样；ALWAYS_SHADOW 器的
    # 手录票与扫描票同轨（自动补 影子· 前缀，此前手录漏配直进主样本）。
    # 重录既有票（upsert 覆盖 note）逐票对照旧行（2026-10-30 挑刺四轮：非空
    # 普通 note 覆盖旧行即剥除标记）：旧行带标记 → 新 note 须同前缀/含红线；
    # 新行（该日该票首录）才做影子自动分轨。前缀/红线判定全部逐票做——
    # 顶层预检会把「同前缀合法覆盖」误判成伪造。
    caller_note = str(body.note or "")
    old_notes: dict[str, str] = {
        str(r["symbol"]): str(r["note"] or "")
        for r in conn.execute(
            "SELECT symbol, note FROM screener_picks WHERE screener_id=? AND pick_date=?",
            (screener_id, body.pick_date),
        )
    }

    def _fetch_entry(symbol: str):
        name = tc.get_stock_name(symbol)
        close, entry_date = resolve_pick_entry(symbol, body.pick_date)
        return symbol, name, close, entry_date

    # 行情逐只串行是批量录入的延迟大头：并发拉取（与评估机同款 4 线程上限），
    # 入库仍在主线程单事务内完成（sqlite 连接不可跨线程用）
    with ThreadPoolExecutor(max_workers=min(4, len(symbols))) as executor:
        fetched = list(executor.map(_fetch_entry, symbols))
    for symbol, name, close, entry_trade_date in fetched:
        entry_close = _raw_float(close)
        if symbol in old_notes:
            # 旧行存在：非空 note 覆盖须保分类（同前缀/同红线）；空 note=不动
            # note（upsert CASE 保旧值），不触发防剥除校验
            row_note = _sanitize_caller_note(caller_note, old_notes[symbol]) if caller_note else ""
        else:
            row_note = shadow_note_for_screener(
                screener_id, body.pick_date, _sanitize_caller_note(caller_note))
        conn.execute(
            """INSERT INTO screener_picks
            (screener_id, pick_date, symbol, name, entry_close, entry_trade_date, note)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(screener_id, pick_date, symbol) DO UPDATE SET
              name=CASE WHEN excluded.name != '' THEN excluded.name ELSE screener_picks.name END,
              entry_close=COALESCE(excluded.entry_close, screener_picks.entry_close),
              entry_trade_date=CASE WHEN excluded.entry_trade_date != ''
                                    THEN excluded.entry_trade_date ELSE screener_picks.entry_trade_date END,
              note=CASE WHEN excluded.note != '' THEN excluded.note ELSE screener_picks.note END,
              day_returns='', day_excess='', settled=0,
              updated_at=datetime('now','localtime')""",
            (screener_id, body.pick_date, symbol, name, entry_close, entry_trade_date, row_note),
        )
    conn.commit()
    bench = _benchmark_by_date(screener["benchmark"])
    _ensure_in_progress_evaluated(conn, screener_id, int(screener["hold_days"]), today_iso, bench)
    rows = conn.execute(
        "SELECT * FROM screener_picks WHERE screener_id=? AND pick_date=? ORDER BY id DESC",
        (screener_id, body.pick_date),
    ).fetchall()
    out = [_pick_out(row) for row in rows]
    conn.close()
    _annotate_redline(body.pick_date)
    return out


@router.patch("/picks/{pick_id}", response_model=ScreenerPickOut, dependencies=[Depends(require_local_write)])
def update_pick(pick_id: int, body: ScreenerPickUpdate):
    conn = get_conn()
    # (pick_id,) 参数元组（2026-10-30 审查 C5 回归测试挖出：原 (pick_id) 是裸
    # int，sqlite3 直接 ProgrammingError——PATCH /picks 此前无测试无前端调用，
    # 一直是坏的）
    row = conn.execute("SELECT * FROM screener_picks WHERE id=?", (pick_id,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="入选记录不存在")
    data = body.model_dump(exclude_unset=True)
    if "note" in data:
        # note=null 显式传参直接拒（2026-10-30 挑刺：NULL 会绕过 sanitize 落
        # UPDATE note=NULL，把影子/红线标记剥掉）；清空请传空串（走 sanitize）
        if data["note"] is None:
            conn.close()
            raise HTTPException(status_code=400, detail="note 不允许显式置 null（会剥除分类标记）；清空请传空字符串")
        # 分类标记防伪造/防剥除（2026-10-30 审查 C5）：对照旧行校验保留前缀
        data["note"] = _sanitize_caller_note(data["note"], str(row["note"] or ""))
    if data:
        assignments = ",".join(f"{key}=?" for key in data)
        conn.execute(
            f"UPDATE screener_picks SET {assignments}, updated_at=datetime('now','localtime') WHERE id=?",
            [*data.values(), pick_id],
        )
        conn.commit()
        if "note" in data:
            # note 编辑后补一次 thesis 刷新（写路径，本机权限内）：GET 惰性刷新
            # 已按 2026-10-30 审查 C2 收口，note 改动的状态联动改由这里承担
            try:
                import pick_thesis

                pick_thesis.refresh_thesis_statuses(int(row["screener_id"]), conn)
            except Exception:
                logger.exception("thesis_refresh_after_note_edit_failed sid=%s", row["screener_id"])
    row = conn.execute("SELECT * FROM screener_picks WHERE id=?", (pick_id,)).fetchone()
    out = _pick_out(row)
    conn.close()
    return out


@router.delete("/picks/{pick_id}", dependencies=[Depends(require_local_write)])
def delete_pick(pick_id: int):
    conn = get_conn()
    deleted = conn.execute("DELETE FROM screener_picks WHERE id=?", (pick_id,)).rowcount
    conn.commit()
    conn.close()
    if not deleted:
        raise HTTPException(status_code=404, detail="入选记录不存在")
    return {"deleted": pick_id}


# ---------------- 强弱统计 ----------------

@router.get("/{screener_id}/stats", response_model=ScreenerStatsOut)
def get_stats(
    screener_id: int,
    window: str = Query("all", pattern="^(7|30|all)$"),
    *,
    request: Request = None,
):
    conn = get_conn()
    screener = conn.execute("SELECT * FROM screeners WHERE id=?", (screener_id,)).fetchone()
    if not screener:
        conn.close()
        raise HTTPException(status_code=404, detail="选股器不存在")
    # 惰性评估只对本机工作台触发（2026-10-30 审查 C2）；远程 GET 只读现值
    if _may_lazy_evaluate(request):
        bench = _benchmark_by_date(screener["benchmark"])
        _ensure_in_progress_evaluated(conn, screener_id, int(screener["hold_days"]), _latest_trade_date_iso(), bench)
    rows = _window_picks(conn, screener_id, window)
    stats = _compute_stats(screener, rows, window)
    conn.close()
    return stats


@router.post("/{screener_id}/stats/refresh", response_model=ScreenerStatsOut, dependencies=[Depends(require_local_write)])
def refresh_stats(
    screener_id: int,
    window: str = Query("all", pattern="^(7|30|all)$"),
):
    """强制用最新行情重算该选股器全部入选（含已结算），再返回统计。"""
    conn = get_conn()
    screener = conn.execute("SELECT * FROM screeners WHERE id=?", (screener_id,)).fetchone()
    if not screener:
        conn.close()
        raise HTTPException(status_code=404, detail="选股器不存在")
    today_iso = _latest_trade_date_iso()
    hold_days = int(screener["hold_days"])
    bench = _benchmark_by_date(screener["benchmark"], force_refresh=True)
    rows = conn.execute(
        "SELECT * FROM screener_picks WHERE screener_id=?", (screener_id,)
    ).fetchall()
    updates = _compute_pick_updates(
        rows, hold_days, today_iso, bench, force_refresh=True,
    )
    _apply_pick_updates(conn, updates)
    rows = _window_picks(conn, screener_id, window)
    stats = _compute_stats(screener, rows, window)
    conn.close()
    return stats


# ---------------- 信号归因 ----------------

def _group_attribution(rows, key_field: str) -> list[dict]:
    """按字段（行业/风险池）对已结算入选分组，算平均到期超额/胜率/平均到期涨幅。

    只统计 settled（满观察期）的样本；样本 < 2 的组噪音太大直接丢弃。
    """
    groups: dict[str, dict] = {}
    for row in rows:
        # 样本资格单源（2026-10-17 Phase 1-C；此处曾是第五份手抄件，9/18 P2-10
        # （commit f00de80）影子票漏配混进归因即发生在此）：settled+剔旧规/影子/一字
        if not metrics.in_scope(row):
            continue
        key = str(row[key_field] or "").strip() or "未知"
        if key == "未知":
            continue
        end_excess = _raw_float(row["end_excess_pct"])
        end_ret = _raw_float(row["end_return_pct"])
        d = groups.setdefault(key, {"count": 0, "excess": [], "ret": []})
        d["count"] += 1
        if end_excess is not None:
            d["excess"].append(end_excess)
        if end_ret is not None:
            d["ret"].append(end_ret)

    out: list[dict] = []
    for key, d in groups.items():
        if d["count"] < 2:
            continue
        n_exc = len(d["excess"])
        n_ret = len(d["ret"])
        out.append({
            "key": key,
            "count": d["count"],
            "avg_end_excess": round(sum(d["excess"]) / n_exc, 2) if n_exc else None,
            "win_rate_excess": round(sum(1 for v in d["excess"] if v > 0) / n_exc * 100, 1) if n_exc else None,
            "avg_end_return": round(sum(d["ret"]) / n_ret, 2) if n_ret else None,
            "win_rate": round(sum(1 for v in d["ret"] if v > 0) / n_ret * 100, 1) if n_ret else None,
        })
    out.sort(key=lambda x: -x["count"])
    return out


@router.get("/attribution")
def screeners_attribution(window: str = Query("all", pattern="^(7|30|all)$"), *, request: Request = None):
    """跨选股器归因：每套选股器的关键强弱指标，横向比谁强谁弱。"""
    conn = get_conn()
    screeners = conn.execute(
        "SELECT * FROM screeners WHERE archived=0 ORDER BY sort_order, id"
    ).fetchall()
    today_iso = _latest_trade_date_iso()
    # 惰性评估只对本机工作台触发（2026-10-30 审查 C2）：该接口循环全部现役器，
    # 是远程付费 fan-out 放大最狠的入口
    lazy = _may_lazy_evaluate(request)
    out = []
    for s in screeners:
        if lazy:
            bench = _benchmark_by_date(s["benchmark"])
            try:
                _ensure_in_progress_evaluated(conn, s["id"], int(s["hold_days"]), today_iso, bench)
            except Exception:
                pass
        rows = _window_picks(conn, s["id"], window)
        stats = _compute_stats(s, rows, window)
        import screener_tiers

        out.append({
            "id": s["id"],
            "name": s["name"],
            "hold_days": int(s["hold_days"]),
            "target_pct": float(s["target_pct"] or 0),
            "benchmark_name": stats["benchmark_name"],
            "tier": screener_tiers.tier_of(int(s["id"])),
            "total_picks": stats["total_picks"],
            "settled_picks": stats["settled_picks"],
            "avg_end_excess": stats["avg_end_excess"],
            "win_end_excess": stats["win_end_excess"],
            "avg_max_excess": stats["avg_max_excess"],
            "win_max_excess": stats["win_max_excess"],
            "avg_end_return": stats["avg_end_return"],
            "win_end": stats["win_end"],
            "hit_end": stats["hit_end"],
            "hit_end_excess": stats["hit_end_excess"],
        })
    conn.close()
    return out


@router.get("/{screener_id}/attribution")
def screener_attribution_detail(
    screener_id: int,
    window: str = Query("all", pattern="^(7|30|all)$"),
    *,
    request: Request = None,
):
    """单套选股器归因：按行业、按风险池(主池/过热)拆，看哪类入选后续强。"""
    conn = get_conn()
    screener = conn.execute("SELECT * FROM screeners WHERE id=?", (screener_id,)).fetchone()
    if not screener:
        conn.close()
        raise HTTPException(status_code=404, detail="选股器不存在")
    # 惰性评估只对本机工作台触发（2026-10-30 审查 C2）
    if _may_lazy_evaluate(request):
        today_iso = _latest_trade_date_iso()
        bench = _benchmark_by_date(screener["benchmark"])
        _ensure_in_progress_evaluated(conn, screener_id, int(screener["hold_days"]), today_iso, bench)
    rows = _window_picks(conn, screener_id, window)
    result = {
        "sector": _group_attribution(rows, "sector"),
        "risk": _group_attribution(rows, "risk_level"),
    }
    conn.close()
    return result
