"""低位修复雷达 · 信号账本。

雷达每天对每只代表 ETF 喊出 first_repair(首次修复) / repair_confirmed(修复确认)，
且前一天还不是这两个阶段（即"新触发"）时，落库一条信号；之后以信号日收盘为基准，
回算 T+1..T+5 涨幅（绝对 + 扣沪深300 超额），汇总成雷达的真实命中率，按阵营/阶段拆分。

只依赖 tushare_client（数据层）+ db，与 screener_api 解耦；评估算法与选股跟踪保持一致。
"""

# PEP 604 注解（X | None）惰性化：线上 venv 3.12 原生支持，系统 python3.9
# 会在定义期求值报 TypeError（2026-10-17 统一根治，3.12 零行为变化）
from __future__ import annotations

import json
import logging
import statistics
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
from typing import List, Optional
from zoneinfo import ZoneInfo
from urllib.parse import urlencode
from urllib.request import Request as UrlRequest, urlopen

import concept_overlay  # 仅用 is_umbrella_concept（伞/属性板块不产生雷达信号）

from fastapi import APIRouter, Query, Request

from db import get_conn
from local_security import require_local_write
from schemas import RadarSignalOut, RadarLedgerStatsOut
import sector_alias
from sector_history import persist_sector_close_snapshot
import eval_engine
import tushare_client as tc
from pyutil import to_float

logger = logging.getLogger(__name__)

router = APIRouter()

RADAR_HOLD_DAYS = 5
RADAR_BENCHMARK = "000300.SH"
SIGNAL_STAGES = ("first_repair", "repair_confirmed")
# 退役信号类型（2026-11-03 edge 体检拍板，audit_reports/edge-audit-2026-11.md）：
# 落账入口停记新信号；历史信号照常结算、展示。复活=从本集合移除
RETIRED_SIGNAL_TYPES = frozenset({"etf_repair", "sector_mainline"})
# 2026-11-27 宪法第 2.2 条：板块指数/大盘姿态等非个股口径一律 tradable=0，不得与可交易收益混算
NON_TRADABLE_SIGNAL_TYPES = frozenset({
    "decision_verdict", "contrarian_mainline", "market_posture", "sector_mainline",
})
SIGNAL_TYPE_LABELS = {
    "etf_repair": "低位ETF", "sector_mainline": "板块主线",
    "decision_verdict": "判词战绩", "market_posture": "大盘姿态",
    "contrarian_mainline": "逆势主线", "hot_money_watch": "明日清单",
}

CAMP_LABELS = {"科技": "科技", "防守": "防守", "其他": "其他"}
SIDE_LABELS = {
    "technology": "科技", "defense": "防守", "finance": "金融",
    "cyclical": "周期", "healthcare": "医药", "newenergy": "新能源",
    "military": "军工", "auto": "汽车", "emerging": "动态新方向",
}
STAGE_LABELS = {
    "first_repair": "首次修复", "repair_confirmed": "修复确认",
    "launch": "启动", "strengthening": "加强", "warming": "异动",
    "divergence": "分歧", "retreat": "退潮", "dormant": "潜伏",
    "mainline": "共振确认", "reflow": "主动回流", "repair": "首次修复",
    "absorption": "被动承接", "watch": "等待确认", "distribution": "冲高兑现",
    "divergence_benign": "良性分歧", "divergence_malign": "恶性分歧",
    "retreat_warning": "退潮前兆", "contrarian": "逆势抗跌",
    "defend": "防守", "trial": "试错", "attack": "进攻",
    "ice": "冰点", "ferment": "发酵", "climax": "高潮",
    "focus": "明日关注", "caution": "冲高谨慎", "avoid": "回避追高",
}
BENCHMARK_NAMES = {
    "000300.SH": "沪深300", "000001.SH": "上证指数",
    "000905.SH": "中证500", "399006.SZ": "创业板指",
}


# ---------------- 工具 ----------------

def _raw_float(value):
    return to_float(value)


def _parse_series(raw) -> list[float | None]:
    """day_returns/day_excess 的 JSON 数组（T+1..T+N）。null=停牌/缺价
    占位（10-05 口径）：保留位置不压缩——滤掉 None 会让后续日顶进空槽。
    """
    if not raw:
        return []
    try:
        data = json.loads(raw)
        return [float(v) if v is not None else None for v in data]
    except (TypeError, ValueError, json.JSONDecodeError):
        return []


def _parse_text_list(raw) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(value) for value in raw if value]
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            return [str(value) for value in data if value]
    except (TypeError, ValueError, json.JSONDecodeError):
        pass
    return [str(raw)]


def _latest_trade_date_iso() -> str:
    try:
        # Use the latest session with published bars.  A calendar-only date can
        # point at Monday before Monday's close exists and would suppress the
        # real post-close evaluation for the rest of that day.
        td = tc.resolve_trade_date(None, force=True)
        return f"{td[:4]}-{td[4:6]}-{td[6:8]}" if td else ""
    except Exception:
        return ""


def _benchmark_by_date(benchmark: str, span_days: int = 400) -> dict:
    if not benchmark:
        return {}
    try:
        rows = tc.get_index_daily(benchmark, days=span_days, date_iso=None)
    except Exception:
        return {}
    return {row["date"]: row["close"] for row in rows if row.get("close")}


def _lookup_close(by_date: dict, target_date: str):
    if not by_date or not target_date:
        return None
    if target_date in by_date:
        return by_date[target_date]
    prior = max((d for d in by_date if d < target_date), default=None)
    return by_date[prior] if prior else None


# 2026-12-08 进化审 Wave 3：按信号类型定义完整结算所需交易日数（唯一真源），
# 修复此前硬编码 len(day_returns) >= 5 将单日口径的 hot_money_watch（346 条）全数抹零的缺陷
HOLD_DAYS_BY_SIGNAL_TYPE: dict[str, int] = {
    "hot_money_watch": 1,
    "market_posture": 1,
}


def _required_hold_days(signal_type: str | None) -> int:
    return HOLD_DAYS_BY_SIGNAL_TYPE.get(str(signal_type or ""), RADAR_HOLD_DAYS)


def _signal_out(row) -> dict:
    day_returns = _parse_series(row["day_returns"])
    day_excess = _parse_series(row["day_excess"])
    signal_type = row["signal_type"] or "etf_repair"
    req_days = _required_hold_days(signal_type)
    price_settled = bool(row["settled"]) and len(day_returns) >= req_days
    return {
        "id": row["id"],
        "ts_code": row["ts_code"],
        "signal_type": signal_type,
        "instrument_type": row["instrument_type"] or "etf",
        "board_code": row["board_code"] or "",
        "name": row["name"] or "",
        "sector": row["sector"] or "",
        "role": row["role"] or "其他",
        "signal_date": row["signal_date"],
        "stage": row["stage"] or "",
        "score": _raw_float(row["score"]),
        "confidence": _raw_float(row["confidence"]),
        "coverage": _raw_float(row["coverage"]),
        "evidence": _parse_text_list(row["evidence"]),
        "invalidation": row["invalidation"] or "",
        "snapshot_at": row["snapshot_at"] or "",
        "trigger_close": _raw_float(row["trigger_close"]),
        "sector_relative_pct": _raw_float(row["sector_relative_pct"]),
        "flow_3d_yi": _raw_float(row["flow_3d_yi"]),
        "large_order_net_yi": _raw_float(row["large_order_net_yi"]),
        "sector_up_ratio": _raw_float(row["sector_up_ratio"]),
        "day_returns": day_returns,
        "max_return_pct": _raw_float(row["max_return_pct"]),
        "end_return_pct": _raw_float(row["end_return_pct"]),
        "next_day_return_pct": _raw_float(row["next_day_return_pct"]),
        "day_excess": day_excess,
        "max_excess_pct": _raw_float(row["max_excess_pct"]),
        "end_excess_pct": _raw_float(row["end_excess_pct"]),
        "next_day_excess_pct": _raw_float(row["next_day_excess_pct"]),
        "max_drawdown_pct": _raw_float(row["max_drawdown_pct"]),
        "price_settled": price_settled,
        "settled": price_settled and len(day_excess) >= req_days,
        # P0-2：T+1 开盘可交易口径双轨列；tradable=0 纯指数/情绪口径
        "t1_end_return_pct": _raw_float(row["t1_end_return_pct"]) if "t1_end_return_pct" in row.keys() else None,
        "t1_next_day_return_pct": _raw_float(row["t1_next_day_return_pct"]) if "t1_next_day_return_pct" in row.keys() else None,
        "t1_max_drawdown_pct": _raw_float(row["t1_max_drawdown_pct"]) if "t1_max_drawdown_pct" in row.keys() else None,
        "tradable": int(row["tradable"]) if "tradable" in row.keys() and row["tradable"] is not None else 1,
        "evaluated_at": row["evaluated_at"] or "",
        "created_at": row["created_at"] or "",
    }


def _window_rows(conn, window: str):
    if window == "all":
        return conn.execute(
            "SELECT * FROM radar_signals ORDER BY signal_date DESC, id DESC"
        ).fetchall()
    cutoff = (datetime.now(ZoneInfo("Asia/Shanghai")) - timedelta(days=int(window))).strftime("%Y-%m-%d")
    return conn.execute(
        "SELECT * FROM radar_signals WHERE signal_date>=? ORDER BY signal_date DESC, id DESC",
        (cutoff,),
    ).fetchall()


# ---------------- 落库（新触发信号） ----------------

def record_fresh_signals(items, trade_date: str) -> int:
    """只记录"新触发"信号：今日 stage ∈ 信号阶段，且 previous_stage 不在信号阶段。"""
    if "etf_repair" in RETIRED_SIGNAL_TYPES:
        return 0
    if not items or not trade_date:
        return 0
    inserted = 0
    with closing(get_conn()) as conn:
        for item in items:
            stage = item.get("stage")
            previous_stage = item.get("previous_stage")
            if stage not in SIGNAL_STAGES:
                continue
            if previous_stage in SIGNAL_STAGES:
                continue
            # 伞/属性板块不产生雷达信号（2026-09-03 全局清查第10层）：乡村振兴/
            # 央企国企改革/专精特新这类不是一条线，雷达页不该出现伞信号行
            _sector = str(item.get("sector") or "")
            if _sector and concept_overlay.is_umbrella_concept(_sector):
                continue
            ts_code = item.get("ts_code")
            if not ts_code:
                continue
            conn.execute(
                """INSERT INTO radar_signals
                (ts_code, name, sector, role, signal_date, stage, trigger_close,
                 sector_relative_pct, flow_3d_yi, large_order_net_yi, sector_up_ratio, tradable)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                ON CONFLICT(ts_code, signal_date) DO UPDATE SET
                  name=CASE WHEN excluded.name!='' THEN excluded.name ELSE radar_signals.name END,
                  sector=CASE WHEN excluded.sector!='' THEN excluded.sector ELSE radar_signals.sector END,
                  role=CASE WHEN excluded.role!='' THEN excluded.role ELSE radar_signals.role END,
                  stage=excluded.stage,
                  trigger_close=COALESCE(excluded.trigger_close, radar_signals.trigger_close),
                  sector_relative_pct=COALESCE(excluded.sector_relative_pct, radar_signals.sector_relative_pct),
                  flow_3d_yi=COALESCE(excluded.flow_3d_yi, radar_signals.flow_3d_yi),
                  large_order_net_yi=COALESCE(excluded.large_order_net_yi, radar_signals.large_order_net_yi),
                  sector_up_ratio=COALESCE(excluded.sector_up_ratio, radar_signals.sector_up_ratio),
                  updated_at=datetime('now','localtime')""",
                (
                    ts_code, item.get("name") or "", item.get("sector") or "", item.get("role") or "其他",
                    trade_date, stage, _raw_float(item.get("close")),
                    _raw_float(item.get("sector_relative_pct")), _raw_float(item.get("flow_3d_yi")),
                    _raw_float(item.get("large_order_net_yi")), _raw_float(item.get("sector_up_ratio")),
                ),
            )
            inserted += 1
        conn.commit()
    return inserted


def _sector_signal_evidence(item: dict) -> list[str]:
    supplied = item.get("evidence")
    if supplied:
        return _parse_text_list(supplied)
    evidence = []
    if item.get("today_net_yi") is not None:
        evidence.append(f"当日主力净额 {float(item['today_net_yi']):+.2f} 亿")
    if item.get("pct_chg") is not None:
        evidence.append(f"板块涨跌 {float(item['pct_chg']):+.2f}%")
    if item.get("up_ratio") is not None:
        evidence.append(f"上涨覆盖 {float(item['up_ratio']):.1f}%")
    lifecycle = item.get("lifecycle_label") or item.get("lifecycle")
    if lifecycle:
        evidence.append(f"生命周期：{lifecycle}")
    return evidence


def record_sector_mainline_signals(snapshot: dict, trade_date: str = "") -> int:
    """Record one signal per board/day from the production mainline/entry lanes."""
    if "sector_mainline" in RETIRED_SIGNAL_TYPES:
        return 0
    trade_date = trade_date or str(snapshot.get("trade_date") or "")
    radar = snapshot.get("radar") or {}
    candidates = [
        *(radar.get("mainlines") or []),
        *(radar.get("new_entries") or []),
        *(radar.get("re_entries") or []),
    ]
    seen: set[str] = set()
    items = []
    for item in candidates:
        identity = str(item.get("board_code") or item.get("sector") or "")
        if not identity or identity in seen:
            continue
        seen.add(identity)
        items.append(item)
    if not trade_date or not items:
        return 0
    snapshot_coverage = _raw_float(snapshot.get("coverage"))
    changed = 0
    with closing(get_conn()) as conn:
        for item in items:
            if (
                item.get("state") == "insufficient"
                or item.get("eligible") is False
                or item.get("eligible_for_spotlight") is False
            ):
                continue
            board_code = str(item.get("board_code") or "").strip()
            sector = str(item.get("sector") or item.get("board_name") or "").strip()
            if not board_code and not sector:
                continue
            # 伞/属性板块不产生雷达板块信号（2026-09-03，同个股信号口径）
            if sector and concept_overlay.is_umbrella_concept(sector):
                continue
            signal_code = f"SECTOR:{board_code or sector}"
            lifecycle = str(item.get("lifecycle") or "warming")
            confidence = _raw_float(
                item.get("confidence_score")
                if item.get("confidence_score") is not None
                else item.get("confidence")
            )
            coverage = _raw_float(item.get("coverage"))
            evidence = _sector_signal_evidence(item)
            invalidation = str(
                item.get("invalidation")
                or "共振评分跌破主线门槛，或生命周期转为退潮/持续流出"
            )
            before = conn.total_changes
            conn.execute(
                """INSERT INTO radar_signals
                (ts_code, signal_type, instrument_type, board_code, name, sector, role,
                 signal_date, stage, score, confidence, coverage, evidence, invalidation,
                 snapshot_at, trigger_close, sector_relative_pct, flow_3d_yi,
                 large_order_net_yi, sector_up_ratio, tradable)
                VALUES (?, 'sector_mainline', 'sector', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                ON CONFLICT(ts_code, signal_date) DO UPDATE SET
                  signal_type='sector_mainline', instrument_type='sector',
                  board_code=excluded.board_code,
                  name=excluded.name, sector=excluded.sector, role=excluded.role,
                  stage=excluded.stage, score=excluded.score,
                  confidence=COALESCE(excluded.confidence, radar_signals.confidence),
                  coverage=COALESCE(excluded.coverage, radar_signals.coverage),
                  evidence=excluded.evidence, invalidation=excluded.invalidation,
                  snapshot_at=excluded.snapshot_at,
                  trigger_close=COALESCE(excluded.trigger_close, radar_signals.trigger_close),
                  sector_relative_pct=COALESCE(excluded.sector_relative_pct, radar_signals.sector_relative_pct),
                  flow_3d_yi=COALESCE(excluded.flow_3d_yi, radar_signals.flow_3d_yi),
                  large_order_net_yi=COALESCE(excluded.large_order_net_yi, radar_signals.large_order_net_yi),
                  sector_up_ratio=COALESCE(excluded.sector_up_ratio, radar_signals.sector_up_ratio),
                  tradable=0,
                  updated_at=datetime('now','localtime')""",
                (
                    signal_code, board_code, sector, sector,
                    SIDE_LABELS.get(str(item.get("side") or ""), str(item.get("side") or "其他")),
                    trade_date, lifecycle, _raw_float(item.get("score")), confidence,
                    coverage if coverage is not None else snapshot_coverage,
                    json.dumps(evidence, ensure_ascii=False), invalidation,
                    str(snapshot.get("generated_at") or ""),
                    _raw_float(item.get("close") or item.get("board_close")),
                    _raw_float(item.get("relative_strength_pct")),
                    _raw_float(item.get("five_day_net_yi")),
                    _raw_float(item.get("today_net_yi")),
                    _raw_float(item.get("up_ratio")),
                ),
            )
            changed += 1 if conn.total_changes > before else 0
        conn.commit()
    return changed


def backfill_sector_mainline_signals() -> int:
    """用收盘档案回放主线/新启动车道，幂等补记账本（档案有多深补多深）。"""
    from sector_history import list_sector_close_snapshots

    recorded = 0
    for snapshot in list_sector_close_snapshots():
        if str(snapshot.get("status") or "") not in ("ready", "partial"):
            continue
        trade_date = str(snapshot.get("trade_date") or "")
        if not trade_date:
            continue
        recorded += record_sector_mainline_signals(snapshot, trade_date)
    return recorded


def evaluate_sector_mainline_signals(hold_days: int = RADAR_HOLD_DAYS) -> int:
    """雷达信号本地评估：收盘档案的板块涨跌序列 + 交易日历严格对齐。

    push2his 板块K线在本机网络不可用；收盘档案与信号宇宙按构造一致
    （含子板块与动态板块），档案缺板块时回落 sector_decision_history。
    对齐用基准指数日历：下一交易日在序列里缺失即停止累计，宁缺毋滥。
    """
    with closing(get_conn()) as conn:
        pending = [
            dict(row) for row in conn.execute(
                """SELECT id, board_code, sector, signal_date FROM radar_signals
                   WHERE signal_type='sector_mainline' AND settled=0""",
            ).fetchall()
        ]
    if not pending:
        return 0
    from sector_history import list_sector_close_snapshots

    archive: dict[str, dict[str, float]] = {}
    for snapshot in list_sector_close_snapshots():
        trade_date = str(snapshot.get("trade_date") or "")
        if not trade_date:
            continue
        for item in snapshot.get("items") or []:
            pct = item.get("pct_chg")
            if pct is None:
                continue
            for key in (str(item.get("board_code") or ""), str(item.get("sector") or "")):
                if key:
                    archive.setdefault(key, {})[trade_date] = float(pct)
    fallback: dict[str, dict[str, float]] = {}
    with closing(get_conn()) as conn:
        try:
            for row in conn.execute(
                """SELECT trade_date, sector, sector_pct FROM sector_decision_history
                   WHERE sector_pct IS NOT NULL""",
            ).fetchall():
                fallback.setdefault(str(row["sector"]), {})[str(row["trade_date"])] = float(row["sector_pct"])
        except Exception:
            pass

    benchmark = _benchmark_by_date(RADAR_BENCHMARK)
    calendar = sorted(benchmark)
    evaluated_at = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    updates = []
    for signal in pending:
        series = (
            archive.get(str(signal["board_code"] or ""))
            or archive.get(str(signal["sector"] or ""))
            or fallback.get(str(signal["sector"] or ""))
        )
        if not series:
            continue
        signal_date = str(signal["signal_date"])
        expected_dates = [value for value in calendar if value > signal_date][:hold_days]
        day_returns: list[float] = []
        day_excess: list[float] = []
        cumulative = 1.0
        bench_base = _lookup_close(benchmark, signal_date)
        benchmark_ok = bool(bench_base and bench_base > 0)
        for pct_date in expected_dates:
            pct = series.get(pct_date)
            if pct is None:
                break
            cumulative *= 1 + pct / 100
            value = round((cumulative - 1) * 100, 2)
            day_returns.append(value)
            if benchmark_ok:
                bench_close = _lookup_close(benchmark, pct_date)
                if bench_close and bench_close > 0:
                    bench_ret = (bench_close - bench_base) / bench_base * 100
                    day_excess.append(round(value - bench_ret, 2))
                else:
                    benchmark_ok = False
        if not benchmark_ok or len(day_excess) != len(day_returns):
            day_excess = []
        if not day_returns:
            continue
        settled = len(day_returns) >= hold_days
        updates.append((
            json.dumps(day_returns, ensure_ascii=False),
            max(day_returns), day_returns[-1], day_returns[0],
            json.dumps(day_excess, ensure_ascii=False),
            max(day_excess) if day_excess else None,
            day_excess[-1] if day_excess else None,
            day_excess[0] if day_excess else None,
            _max_drawdown_from_returns(day_returns), 1 if settled else 0,
            evaluated_at,
            # P0-2 / 2026-11-27 宪法第 2.2 条：sector_mainline 为板块指数（非个股不可交易），
            # tradable=0；t1 三列 COALESCE 保留已回填值
            None, None, None, 0, signal["id"],
        ))
    _write_signal_updates(updates)
    return len(updates)


_MIN_MAINLINE_SAMPLES = 20


def get_sector_mainline_stats() -> dict | None:
    """雷达主线/新启动信号战绩：沪深300超额口径，样本不足不给胜率。"""
    with closing(get_conn()) as conn:
        rows = conn.execute(
            """SELECT next_day_excess_pct, end_excess_pct FROM radar_signals
               WHERE signal_type='sector_mainline' AND next_day_excess_pct IS NOT NULL""",
        ).fetchall()
    t1_values = [float(row["next_day_excess_pct"]) for row in rows]
    if not t1_values:
        return None
    t5_values = [
        float(row["end_excess_pct"]) for row in rows if row["end_excess_pct"] is not None
    ]
    sample = len(t1_values)
    win_rate = (
        round(sum(1 for value in t1_values if value > 0) / sample * 100, 1)
        if sample >= _MIN_MAINLINE_SAMPLES else None
    )
    return {
        "sample_count": sample,
        "avg_t1_excess_pct": round(sum(t1_values) / sample, 2),
        "t1_win_rate_pct": win_rate,
        "avg_t5_excess_pct": round(sum(t5_values) / len(t5_values), 2) if t5_values else None,
        "note": (
            None if win_rate is not None
            else f"样本{sample}次，不足{_MIN_MAINLINE_SAMPLES}次不给胜率"
        ),
    }


# ---------------- 评估 ----------------

def _get_board_kline(board_code: str, span_days: int = 400) -> list[dict]:
    clean_code = str(board_code or "").upper().strip()
    if not clean_code:
        return []
    query = urlencode({
        "secid": f"90.{clean_code}", "klt": "101", "fqt": "1",
        "lmt": str(max(30, min(span_days, 1000))), "end": "20500101",
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
        "ut": "fa5fd1943c7b386f172d6893dbfba10b",
    })
    request = UrlRequest(
        f"https://push2his.eastmoney.com/api/qt/stock/kline/get?{query}",
        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"},
    )
    with urlopen(request, timeout=12) as response:
        payload = json.load(response)
    rows = ((payload or {}).get("data") or {}).get("klines") or []
    result = []
    for raw in rows:
        parts = str(raw).split(",")
        if len(parts) < 6:
            continue
        try:
            result.append({
                "date": parts[0], "open": float(parts[1]), "close": float(parts[2]),
                "high": float(parts[3]), "low": float(parts[4]),
            })
        except (TypeError, ValueError):
            continue
    result.sort(key=lambda item: item["date"])
    return result


def _max_drawdown_from_returns(day_returns: list[float]) -> float | None:
    return eval_engine.max_drawdown_from_returns(day_returns)


def _evaluate_signal(
    ts_code: str,
    signal_date_iso: str,
    hold_days: int,
    bench_by_date: dict | None = None,
    signal_type: str = "etf_repair",
    board_code: str = "",
    baseline: str = "t0_close",
):
    """Evaluate ETF and sector-board signals on one shared T+1..T+5 contract.

    P0-2（2026-11-03 全局优化路线图）：baseline 参数化——"t0_close"（旧口径，
    信号日收盘基准，历史可比）与 "t1_open"（T+1 开盘买入可交易口径，
    edge 判定主口径）共用同一引擎与日历定位。
    防御（第0步查实）：CONTRA:/VERDICT: 等带前缀的合成代码只属于
    decision_engine 本地序列评估，若误喂本函数会掉进 tc.get_kline 报错
    或拿到朝涂乱数据——直接返回 empty，不许静默评估。
    """
    empty = ([], None, None, None, [], None, None, None, None, False)
    if not signal_date_iso:
        return empty
    if ":" in ts_code and signal_type not in ("sector_mainline", "decision_verdict"):
        return empty
    days_needed = eval_engine.kline_days_needed(hold_days, signal_date_iso)
    try:
        bars = (
            _get_board_kline(board_code or ts_code.split(":", 1)[-1], days_needed)
            if signal_type in ("sector_mainline", "decision_verdict")
            else tc.get_kline(ts_code, days=days_needed, date_iso=None)
        )
    except Exception:
        bars = []
    result = eval_engine.evaluate_forward(
        bars, signal_date_iso, hold_days, bench_by_date,
        baseline=baseline, want_drawdown=True,
    )
    if result is None:
        return empty
    return (
        result.day_returns, result.max_ret, result.end_ret, result.next_ret,
        result.day_excess, result.max_exc, result.end_exc, result.next_exc,
        result.max_drawdown,
        result.settled,
    )


def _compute_signal_update(row, today_iso: str, bench_by_date: dict | None = None) -> tuple:
    """双口径评估一行信号：旧列（t0_close）+ t1_* 三列（T+1 开盘）。

    P0-2：同一行跑两次 evaluate_forward（K线只拉一次的优化由调用方缓存
    层承担；评估纯计算开销可忽略），返回 16 列 UPDATE 参数——尾部
    (t1_end, t1_next, t1_drawdown, tradable)。t1 不可评估（T+1 停牌/
    未发生）时 t1 三列 None；tradable 由信号类型决定（本函数只服务
    _evaluate_signal 体系：etf/sector_board K线口径，恒 1；
    decision_verdict/contrarian_mainline 不走本函数，见
    decision_engine.evaluate_verdict_signals）。"""
    signal_type = row["signal_type"] or "etf_repair"
    (day_returns, max_ret, end_ret, next_ret,
     day_excess, max_exc, end_exc, next_exc, max_drawdown, settled) = _evaluate_signal(
        row["ts_code"], row["signal_date"], RADAR_HOLD_DAYS, bench_by_date,
        signal_type, row["board_code"] or "", baseline="t0_close",
    )
    t1 = _evaluate_signal(
        row["ts_code"], row["signal_date"], RADAR_HOLD_DAYS, bench_by_date,
        signal_type, row["board_code"] or "", baseline="t1_open",
    )
    # t1 不可评估（T+1 停牌/未发生/缺日历）→ empty 元组，三列自然为 None
    t1_end, t1_next, t1_drawdown = t1[2], t1[3], t1[8]
    tradable = 0 if signal_type in NON_TRADABLE_SIGNAL_TYPES else 1
    return (
        json.dumps(day_returns, ensure_ascii=False), max_ret, end_ret, next_ret,
        json.dumps(day_excess, ensure_ascii=False), max_exc, end_exc, next_exc,
        max_drawdown, 1 if settled else 0, today_iso,
        t1_end, t1_next, t1_drawdown, tradable, row["id"],
    )


def _write_signal_updates(updates: list[tuple]) -> None:
    """统一写入（P0-2 扩为 16 列）：旧 12 列 + t1 三列 + tradable。

    调用方（必须同步 16 列）：radar_ledger._compute_signal_update（t1 双轨）、
    evaluate_sector_mainline_signals / decision_engine.evaluate_verdict_signals /
    market_verdict（无开盘价路径，t1 传 None）/ hot_money（t1 未接入）。
    t1 三列 COALESCE：None 保留原值——无开盘价路径重评不得抹掉
    _backfill_t1_columns 已回填的板块K线 t1 值；tradable 直接覆盖（打标语义）。
    """
    if not updates:
        return
    with closing(get_conn()) as conn:
        conn.executemany(
            """UPDATE radar_signals
            SET day_returns=?, max_return_pct=?, end_return_pct=?, next_day_return_pct=?,
                day_excess=?, max_excess_pct=?, end_excess_pct=?, next_day_excess_pct=?,
                max_drawdown_pct=?, settled=?, evaluated_at=?,
                t1_end_return_pct=COALESCE(?, t1_end_return_pct),
                t1_next_day_return_pct=COALESCE(?, t1_next_day_return_pct),
                t1_max_drawdown_pct=COALESCE(?, t1_max_drawdown_pct),
                tradable=?,
                updated_at=datetime('now','localtime')
            WHERE id=?""",
            updates,
        )
        conn.commit()


def refresh_pending_signal_evaluations(force: bool = False) -> int:
    """Recompute signal paths outside read-only GET handlers."""
    today_iso = _latest_trade_date_iso()
    benchmark = _benchmark_by_date(RADAR_BENCHMARK)
    # decision_verdict/contrarian_mainline 由 decision_engine 用本地板块涨跌序列评估，
    # market_posture 由 market_verdict 用次日脉搏数据评估，
    # sector_mainline 由 evaluate_sector_mainline_signals 用收盘档案评估，
    # hot_money_watch 由 hot_money.evaluate_watch_signals 本地评估，均跳过以免覆盖。
    query = (
        "SELECT * FROM radar_signals WHERE signal_type NOT IN "
        "('decision_verdict', 'market_posture', 'contrarian_mainline', 'sector_mainline', 'hot_money_watch')"
        if force
        else """SELECT * FROM radar_signals
                WHERE signal_type NOT IN
                  ('decision_verdict', 'market_posture', 'contrarian_mainline',
                   'sector_mainline', 'hot_money_watch')
                  AND (settled=0 OR day_returns='' OR day_returns IS NULL
                   OR day_excess='' OR day_excess IS NULL)"""
    )
    with closing(get_conn()) as conn:
        rows = conn.execute(query).fetchall()
    pending = [
        row for row in rows
        if force or not (today_iso and row["evaluated_at"] == today_iso)
    ]
    if not pending:
        return 0
    # 网络抓取阶段不持有数据库连接，适度并发（上限4），随后短事务批量落库。
    with ThreadPoolExecutor(max_workers=min(4, len(pending))) as executor:
        updates = list(executor.map(
            lambda row: _compute_signal_update(row, today_iso, benchmark),
            pending,
        ))
    _write_signal_updates(updates)
    if force:
        # P0-2：强制刷新时同步回填历史已结算行的 t1_* 列与纯指数打标
        # （旧列不动）；失败不阻断主刷新结果
        try:
            backfilled = _backfill_t1_columns()
            if backfilled:
                logger.info("radar_t1_backfill_done rows=%s", backfilled)
        except Exception:
            logger.exception("radar_t1_backfill_failed")
    return len(updates)


def _backfill_t1_columns() -> int:
    """P0-2：历史已结算行的 t1_* 回填 + 纯指数信号 tradable=0 打标。

    只服务走 _evaluate_signal 体系的类型（etf_repair / sector_mainline）且
    旧列已结算但 t1 列为 NULL 的行；旧列一律不动（契约：回填不改历史值）。
    decision_verdict / contrarian_mainline / market_posture 无开盘价纯指数
    口径 → UPDATE tradable=0（幂等）；t1 三列保持 NULL。hot_money_watch
    个股可交易，维持默认 1。返回回填行数（含打标行）。
    """
    from db import get_conn as db_get_conn

    benchmark = _benchmark_by_date(RADAR_BENCHMARK)
    filled = 0
    with closing(db_get_conn()) as conn:
        pending = conn.execute(
            """SELECT id, ts_code, signal_type, board_code, signal_date
               FROM radar_signals
               WHERE signal_type IN ('etf_repair', 'sector_mainline')
                 AND settled=1 AND t1_end_return_pct IS NULL""",
        ).fetchall()
    # 网络抓取阶段不持有数据库连接（同 refresh_pending_signal_evaluations），
    # 避免逐行拉K线期间长时间占住 SQLite 写锁
    t1_updates = []
    for row in pending:
        t1 = _evaluate_signal(
            row["ts_code"], row["signal_date"], RADAR_HOLD_DAYS, benchmark,
            row["signal_type"] or "etf_repair", row["board_code"] or "",
            baseline="t1_open",
        )
        t1_updates.append((t1[2], t1[3], t1[8], row["id"]))
        filled += 1
    with closing(db_get_conn()) as conn:
        conn.execute(
            "UPDATE radar_signals SET tradable=0, "
            "updated_at=datetime('now','localtime') "
            "WHERE signal_type IN ('decision_verdict', 'contrarian_mainline', "
            "'market_posture', 'sector_mainline') AND (tradable IS NULL OR tradable!=0)",
        )
        labelled = conn.total_changes
        if t1_updates:
            conn.executemany(
                """UPDATE radar_signals
                   SET t1_end_return_pct=?, t1_next_day_return_pct=?,
                       t1_max_drawdown_pct=?,
                       updated_at=datetime('now','localtime')
                   WHERE id=?""",
                t1_updates,
            )
        conn.commit()
    return filled + (1 if labelled else 0)


_auto_refresh_lock = threading.Lock()
_auto_refresh_date = ""


def _has_unevaluated_signals() -> bool:
    try:
        with closing(get_conn()) as conn:
            row = conn.execute(
                "SELECT 1 FROM radar_signals "
                "WHERE evaluated_at IS NULL OR evaluated_at='' LIMIT 1"
            ).fetchone()
        return row is not None
    except Exception:
        return False


def schedule_daily_evaluation_refresh() -> bool:
    """每日首次触达时在后台补算未结算信号，评估不再依赖手动刷新。

    从未评估过的信号（例如回看历史日期时补录的）不受当日节流限制，
    否则它们要等到下一个交易日才会拿到 T+1..T+5 路径。
    """
    global _auto_refresh_date
    today_iso = _latest_trade_date_iso()
    if not today_iso:
        return False
    with _auto_refresh_lock:
        if _auto_refresh_date == today_iso and not _has_unevaluated_signals():
            return False
        _auto_refresh_date = today_iso

    def _run():
        try:
            updated = refresh_pending_signal_evaluations()
            if updated:
                logger.info("雷达账本自动评估完成，更新 %s 条信号", updated)
        except Exception:
            logger.exception("雷达账本自动评估失败")

    threading.Thread(target=_run, daemon=True, name="radar-eval-refresh").start()
    return True


def sector_live_stats(signal_type: str = "etf_repair") -> dict[str, dict]:
    """按方向聚合真实信号的结算战绩，供雷达面板逐行展示。"""
    with closing(get_conn()) as conn:
        rows = conn.execute(
            """SELECT sector, signal_date, settled, end_return_pct, end_excess_pct
               FROM radar_signals
               WHERE COALESCE(NULLIF(signal_type, ''), 'etf_repair') = ?""",
            (signal_type,),
        ).fetchall()
    grouped: dict[str, dict] = {}
    for row in rows:
        sector = str(row["sector"] or "")
        if not sector:
            continue
        entry = grouped.setdefault(sector, {
            "signal_count": 0,
            "last_signal_date": "",
            "ends": [],
            "excesses": [],
        })
        entry["signal_count"] += 1
        entry["last_signal_date"] = max(entry["last_signal_date"], str(row["signal_date"] or ""))
        end_return = _raw_float(row["end_return_pct"])
        if bool(row["settled"]) and end_return is not None:
            entry["ends"].append(end_return)
            end_excess = _raw_float(row["end_excess_pct"])
            if end_excess is not None:
                entry["excesses"].append(end_excess)
    result: dict[str, dict] = {}
    for sector, entry in grouped.items():
        ends = entry["ends"]
        result[sector] = {
            "signal_count": entry["signal_count"],
            "settled_count": len(ends),
            "last_signal_date": entry["last_signal_date"],
            "win_rate_pct": round(sum(value > 0 for value in ends) / len(ends) * 100, 1) if ends else None,
            "median_end_pct": round(statistics.median(ends), 2) if ends else None,
            "median_end_excess_pct": (
                round(statistics.median(entry["excesses"]), 2) if entry["excesses"] else None
            ),
        }
    return result


# ---------------- 统计 ----------------

def _group_stat(key: str, label: str, g: dict) -> dict:
    ends = g["ends"]
    t1_ends = g["t1_ends"]
    tradable_n = g["tradable"]
    # P0-2：edge 结论以 t1（T+1 开盘可交易）口径为准；tradable=0 纯指数
    # 口径买不到，一律「不可交易口径，不计 edge」——严谨裁决归 edge-audit
    # 聚类 bootstrap，这里只做口径分诊，不给正/负 edge 判词
    if g["total"] and tradable_n == 0:
        edge_verdict = "不可交易口径，不计 edge"
    elif t1_ends:
        edge_verdict = f"t1样本{len(t1_ends)}条，均值{round(sum(t1_ends) / len(t1_ends), 2)}%"
    else:
        edge_verdict = "t1样本不足，暂不下结论"
    return {
        "key": key,
        "label": label,
        "total": g["total"],
        "settled": g["settled"],
        "win_end_excess": round(sum(1 for v in ends if v > 0) / len(ends) * 100, 1) if ends else None,
        "avg_end_excess": round(sum(ends) / len(ends), 2) if ends else None,
        "t1_avg_end_return": round(sum(t1_ends) / len(t1_ends), 2) if t1_ends else None,
        "t1_win_rate": round(sum(1 for v in t1_ends if v > 0) / len(t1_ends) * 100, 1) if t1_ends else None,
        "tradable_n": tradable_n,
        "edge_verdict": edge_verdict,
    }


def compute_stats(rows, window: str) -> dict:
    hold_days = RADAR_HOLD_DAYS
    abs_curve_buckets: list[list[float]] = [[] for _ in range(hold_days)]
    matched_abs_curve_buckets: list[list[float]] = [[] for _ in range(hold_days)]
    exc_curve_buckets: list[list[float]] = [[] for _ in range(hold_days)]
    abs_max: list[float] = []
    abs_end: list[float] = []
    abs_next: list[float] = []
    exc_max: list[float] = []
    exc_end: list[float] = []
    exc_next: list[float] = []
    max_drawdowns: list[float] = []
    settled_count = 0
    price_settled_count = 0
    sector_total = 0
    sector_settled = 0
    camp_groups: dict[str, dict] = {}
    stage_groups: dict[str, dict] = {}
    signal_type_groups: dict[str, dict] = {}

    def bump(groups, key):
        g = groups.setdefault(
            key, {"total": 0, "settled": 0, "ends": [], "t1_ends": [], "tradable": 0},
        )
        g["total"] += 1
        return g

    def _row_value(row, key):
        """旧库行/旧测试 dict 可能缺 t1_*/tradable 键：缺键当 None。"""
        try:
            return row[key]
        except (KeyError, IndexError):
            return None

    for row in rows:
        day_returns = _parse_series(row["day_returns"])
        day_excess = _parse_series(row["day_excess"])
        role = row["role"] or "其他"
        stage = row["stage"] or "unknown"
        signal_type = row["signal_type"] or "etf_repair"
        req_days = _required_hold_days(signal_type)
        if signal_type == "sector_mainline":
            sector_total += 1
        # P0-2 / 2026-12-08 Wave 3（宪法 §2.2 隔离）：
        # 顶层可交易曲线与收益均值严禁混入 tradable=0 的板块指数/情绪行；
        # by_signal_type 仍全组展示以便分别观测可交易轨与参考轨。缺键/NULL 同 DB 默认按 1。
        raw_tradable = _row_value(row, "tradable")
        row_tradable = 1 if raw_tradable is None else int(raw_tradable)
        type_g = bump(signal_type_groups, signal_type)
        camp_g = bump(camp_groups, role) if row_tradable == 1 else None
        stage_g = bump(stage_groups, stage) if row_tradable == 1 else None
        if row_tradable == 1:
            camp_g["tradable"] += 1
            stage_g["tradable"] += 1
            type_g["tradable"] += 1
            # None=停牌/缺价占位（10-05）：位置保留但不进均值/胜率桶
            for i, ret in enumerate(day_returns):
                if ret is not None and i < hold_days:
                    abs_curve_buckets[i].append(ret)
            for i, ret in enumerate(day_excess):
                if ret is not None and i < hold_days:
                    exc_curve_buckets[i].append(ret)
                    if i < len(day_returns) and day_returns[i] is not None:
                        matched_abs_curve_buckets[i].append(day_returns[i])
        price_complete = bool(int(row["settled"])) and len(day_returns) >= req_days
        excess_complete = price_complete and len(day_excess) >= req_days
        if price_complete and row_tradable == 1:
            price_settled_count += 1
            for src, dst in (
                ("max_return_pct", abs_max), ("end_return_pct", abs_end),
                ("next_day_return_pct", abs_next),
            ):
                value = _raw_float(row[src])
                if value is not None:
                    dst.append(value)
            drawdown = _raw_float(row["max_drawdown_pct"])
            if drawdown is not None:
                max_drawdowns.append(drawdown)
        if excess_complete:
            if signal_type == "sector_mainline":
                sector_settled += 1
            type_g["settled"] += 1
            end_exc = _raw_float(row["end_excess_pct"])
            if end_exc is not None:
                type_g["ends"].append(end_exc)
            if row_tradable == 1:
                settled_count += 1
                camp_g["settled"] += 1
                stage_g["settled"] += 1
                for src, dst in (
                    ("max_excess_pct", exc_max), ("end_excess_pct", exc_end),
                    ("next_day_excess_pct", exc_next),
                ):
                    value = _raw_float(row[src])
                    if value is not None:
                        dst.append(value)
                if end_exc is not None:
                    camp_g["ends"].append(end_exc)
                    stage_g["ends"].append(end_exc)
                # P0-2：t1 可交易口径桶（旧库行/旧 dict 缺键 → None 不进桶）
                t1_end = _raw_float(_row_value(row, "t1_end_return_pct"))
                if t1_end is not None:
                    camp_g["t1_ends"].append(t1_end)
                    stage_g["t1_ends"].append(t1_end)
                    type_g["t1_ends"].append(t1_end)

    def build_curve(buckets):
        curve = []
        for day_index in range(hold_days):
            bucket = buckets[day_index]
            if bucket:
                avg = round(sum(bucket) / len(bucket), 2)
                win = round(sum(1 for v in bucket if v > 0) / len(bucket) * 100, 1)
            else:
                avg, win = 0.0, 0.0
            curve.append({"day": day_index + 1, "avg_ret": avg, "win_rate": win, "sample": len(bucket)})
        return curve

    def mean(values):
        return round(sum(values) / len(values), 2) if values else None

    def frac(values, predicate):
        return round(sum(1 for v in values if predicate(v)) / len(values) * 100, 1) if values else None

    camp_order = [k for k in ("科技", "防守", "其他") if k in camp_groups] + [k for k in camp_groups if k not in ("科技", "防守", "其他")]
    stage_order = [k for k in ("first_repair", "repair_confirmed") if k in stage_groups] + [k for k in stage_groups if k not in ("first_repair", "repair_confirmed")]
    # P0-2：信号类型组不再只列 sector_mainline/etf_repair 两种——全组上桌，
    # 排序以 t1 均值降序（None 沉底），不可交易组排最后
    def _t1_mean(group):
        values = group["t1_ends"]
        return round(sum(values) / len(values), 2) if values else None

    type_order = sorted(
        signal_type_groups,
        key=lambda k: (
            signal_type_groups[k]["tradable"] == 0,
            -(_t1_mean(signal_type_groups[k]) if _t1_mean(signal_type_groups[k]) is not None else float("-inf")),
            k,
        ),
    )
    abs_curve = build_curve(abs_curve_buckets)
    matched_abs_curve = build_curve(matched_abs_curve_buckets)
    exc_curve = build_curve(exc_curve_buckets)
    horizons = []
    for day in (1, 3, 5):
        abs_point = matched_abs_curve[day - 1]
        exc_point = exc_curve[day - 1]
        horizons.append({
            "day": day,
            "sample": exc_point["sample"],
            "avg_return": abs_point["avg_ret"] if abs_point["sample"] else None,
            "avg_excess": exc_point["avg_ret"] if exc_point["sample"] else None,
            "win_rate": exc_point["win_rate"] if exc_point["sample"] else None,
        })
    history_ready = sector_settled >= 10
    history_message = (
        f"板块主线已有 {sector_settled} 条完整 T+5 样本，可开始观察统计稳定性。"
        if history_ready
        else f"板块主线已记录 {sector_total} 条、完整结算 {sector_settled} 条；至少 10 条 T+5 样本后再评价规则。"
    )

    return {
        "window": window,
        "total_signals": len(rows),
        "settled_signals": settled_count,
        "price_settled_signals": price_settled_count,
        "hold_days": hold_days,
        "benchmark_name": BENCHMARK_NAMES.get(RADAR_BENCHMARK, RADAR_BENCHMARK),
        "curve": abs_curve,
        "curve_excess": exc_curve,
        "horizon_metrics": horizons,
        "history_ready": history_ready,
        "history_message": history_message,
        "avg_max_return": mean(abs_max),
        "avg_end_return": mean(abs_end),
        "avg_next_day_return": mean(abs_next),
        "win_end": frac(abs_end, lambda v: v > 0),
        "win_max": frac(abs_max, lambda v: v > 0),
        "win_next": frac(abs_next, lambda v: v > 0),
        "avg_max_excess": mean(exc_max),
        "avg_end_excess": mean(exc_end),
        "avg_next_excess": mean(exc_next),
        "win_end_excess": frac(exc_end, lambda v: v > 0),
        "win_max_excess": frac(exc_max, lambda v: v > 0),
        "win_next_excess": frac(exc_next, lambda v: v > 0),
        "avg_max_drawdown": mean(max_drawdowns),
        "worst_max_drawdown": min(max_drawdowns) if max_drawdowns else None,
        "by_camp": [_group_stat(k, CAMP_LABELS.get(k, k), camp_groups[k]) for k in camp_order],
        "by_stage": [_group_stat(k, STAGE_LABELS.get(k, k), stage_groups[k]) for k in stage_order],
        "by_signal_type": [
            _group_stat(k, SIGNAL_TYPE_LABELS.get(k, k), signal_type_groups[k])
            for k in type_order
        ],
    }


# ---------------- 接口 ----------------

@router.get("/ledger", response_model=List[RadarSignalOut])
def list_signals(
    window: str = Query("all", pattern="^(7|30|all)$"),
    limit: int = Query(50, ge=1, le=300),
):
    with closing(get_conn()) as conn:
        rows = _window_rows(conn, window)
    items = [_signal_out(row) for row in rows[:limit]]
    name_map = sector_alias.display_names([item["sector"] for item in items if item.get("sector")])
    for item in items:
        if item.get("sector"):
            item["sector_display"] = name_map.get(item["sector"]) or item["sector"]
    return items


@router.get("/ledger/stats", response_model=RadarLedgerStatsOut)
def get_stats(window: str = Query("all", pattern="^(7|30|all)$")):
    with closing(get_conn()) as conn:
        rows = _window_rows(conn, window)
    return compute_stats(rows, window)


@router.post("/sector-mainlines/capture")
def capture_sector_mainlines(
    request: Request,
    date: Optional[str] = Query(None, description="YYYY-MM-DD，自动回退到最近交易日"),
):
    """Capture the actual production mainline bucket into the validation ledger."""
    require_local_write(request)
    overview = tc.get_technology_flow_7d(date)
    snapshot = overview.get("direct_sector_funds") or {}
    trade_date = str(snapshot.get("trade_date") or overview.get("trade_date") or "")
    captured = record_sector_mainline_signals(snapshot, trade_date)
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    current_date = now.date().isoformat()
    should_persist_close = bool(
        trade_date
        and (trade_date < current_date or (trade_date == current_date and now.hour * 60 + now.minute >= 905))
    )
    persisted = persist_sector_close_snapshot(snapshot) if should_persist_close else False
    return {
        "trade_date": trade_date,
        "captured": captured,
        "persisted_close": persisted,
        "status": snapshot.get("status") or "unavailable",
        "coverage": snapshot.get("coverage"),
    }


@router.post("/ledger/refresh", response_model=RadarLedgerStatsOut)
def refresh(request: Request, window: str = Query("all", pattern="^(7|30|all)$")):
    """强制用最新行情重算全部信号（含已结算），再返回统计。"""
    require_local_write(request)
    refresh_pending_signal_evaluations(force=True)
    with closing(get_conn()) as conn:
        rows = _window_rows(conn, window)
    return compute_stats(rows, window)
