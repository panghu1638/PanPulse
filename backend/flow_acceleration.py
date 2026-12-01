"""板块资金加速度：5日净额截面百分位的时间变化（5交易日 lag）。

缘起（2026-10-11，疯投圈「增速加速度」框架 × 六档播客事件研究）：
雷达评分是**当日截面**百分位（今日60%+5日25%+10日15%），只有位置没有
变化速度。「业绩还在涨但加速度转负=股价风险最大时刻」在板块层的对应物：
5日净额截面百分位仍高、但较 5 个交易日前大幅回落 = 动量衰竭（泡泡玛特
时刻）；低位百分位快速抬升 = 接棒加速。2026-10-09 真实数据首跑区分度：
半导体 -82.9pp（93.7→10.8）vs 电池 +77.8pp，一屏分开退潮与接棒。

口径纪律：
- 百分位 = 板块 five_day_net_yi 在**当日快照宇宙**内的截面百分位
  （不是时间序列分位）；加速度 = 截面百分位的时间差分（lag=5 交易日）；
- 数据源 sector_radar_history 每日 close 快照（35 日起，lag=5 够用）；
- 回放（through_date）包含该日及之前快照，历史只读；
- 观察层：永不参与评分/判词，只做标注（防口径悄悄混入评分）。
"""
from __future__ import annotations

import json
import logging
import time
from contextlib import closing

from db import get_conn

logger = logging.getLogger("flow_acceleration")

ACCEL_LAG_SESSIONS = 5          # 差分 lag（交易日）
ACCEL_CACHE_TTL_SECONDS = 30 * 60  # 按日派生计算，防重复扫全表


def daily_cross_percentiles(
    snapshots: list[tuple[str, list[tuple[str, float]]]]
) -> dict[str, dict[str, float]]:
    """每日快照 → {日期: {板块: five_day_net_yi 截面百分位}}（纯函数，单测入口）。

    snapshots: [(trade_date, [(板块名, five_day_net_yi), ...]), ...]，日期升序。
    百分位口径与雷达 _percentile_rank 一致（低于该值的占比，0~100）。
    """
    out: dict[str, dict[str, float]] = {}
    for trade_date, items in snapshots:
        values = sorted(v for _, v in items)
        if len(values) <= 1:
            continue
        n = len(values)
        by_name: dict[str, float] = {}
        for name, v in items:
            lower = sum(1 for x in values if x < v)
            equal = sum(1 for x in values if x == v)
            average_index = lower + (equal - 1) / 2
            by_name[name] = round(average_index / (n - 1) * 100, 2)
        out[trade_date] = by_name
    return out


def acceleration_from_percentiles(
    daily: dict[str, dict[str, float]], lag: int = ACCEL_LAG_SESSIONS
) -> dict:
    """百分位序列 → {板块: {pct_today, accel_pp}}（纯函数，单测入口）。

    末日与 lag 日前**都在场**的板块才给加速度（缺任一侧=样本不足，
    不给差分防假信号——首日动态板天然无加速度，是特性不是缺陷）。
    """
    dates = sorted(daily)
    if len(dates) < lag + 1:
        return {"by_sector": {}, "meta": {"sessions": len(dates), "lag": lag, "ready": False}}
    now_day, past_day = dates[-1], dates[-1 - lag]
    now, past = daily[now_day], daily[past_day]
    by_sector: dict[str, dict] = {}
    for name, pct_now in now.items():
        pct_past = past.get(name)
        if pct_past is None:
            continue
        by_sector[name] = {
            "pct_today": pct_now,
            "accel_pp": round(pct_now - pct_past, 1),
        }
    return {
        "by_sector": by_sector,
        "meta": {
            "sessions": len(dates),
            "lag": lag,
            "ready": True,
            "trade_date": now_day,
            "base_date": past_day,
        },
    }


def _load_snapshots(through_date: str | None = None) -> list[tuple[str, list[tuple[str, float]]]]:
    query = """SELECT trade_date, payload FROM sector_radar_history
               WHERE snapshot_key='close' AND status IN ('ready', 'partial')"""
    params: tuple = ()
    if through_date:
        query += " AND trade_date <= ?"
        params = (through_date,)
    query += " ORDER BY trade_date"
    with closing(get_conn()) as conn:
        rows = conn.execute(query, params).fetchall()
    snapshots: list[tuple[str, list[tuple[str, float]]]] = []
    for trade_date, payload in rows:
        try:
            snap = json.loads(payload)
        except (TypeError, json.JSONDecodeError):
            continue
        items = [
            (str(item.get("sector") or ""), float(item.get("five_day_net_yi")))
            for item in (snap.get("items") or [])
            if item.get("sector") and item.get("five_day_net_yi") is not None
        ]
        if items:
            snapshots.append((str(trade_date), items))
    return snapshots


_accel_cache: dict[str, tuple[float, dict]] = {}


def compute_flow_acceleration(through_date: str | None = None) -> dict:
    """入口（含 30 分钟 TTL 缓存；through_date 变体独立缓存）。"""
    key = f"accel:{through_date or 'latest'}"
    now = time.time()
    cached = _accel_cache.get(key)
    if cached and now - cached[0] < ACCEL_CACHE_TTL_SECONDS:
        return cached[1]
    result = acceleration_from_percentiles(
        daily_cross_percentiles(_load_snapshots(through_date))
    )
    _accel_cache[key] = (now, result)
    return result


def annotate_radar_snapshot(snapshot: dict, through_date: str | None = None) -> dict:
    """给雷达快照 items 注入加速度字段（降级不拦主流程，纯标注不进评分）。

    - item.flow_accel_pct：末日 5 日净额截面百分位；
    - item.flow_accel_pp：百分位较 lag 个交易日前的变化（pp）；
    - 快照顶层 flow_accel meta（口径注+窗口），读失败仅记日志；
    - 加速度归属日与快照交易日不一致时整体跳过，防止盘中把上一收盘日
      冒充「今日」。
    """
    try:
        accel = compute_flow_acceleration(through_date)
    except Exception:
        logger.warning("资金加速度计算失败（雷达照常返回）", exc_info=True)
        return snapshot
    accel_trade_date = str(accel.get("meta", {}).get("trade_date") or "")
    snapshot_trade_date = str(snapshot.get("trade_date") or "")
    if accel_trade_date != snapshot_trade_date:
        return snapshot
    by_sector = accel.get("by_sector") or {}
    for item in snapshot.get("items") or []:
        hit = by_sector.get(str(item.get("sector") or ""))
        if hit:
            item["flow_accel_pct"] = hit["pct_today"]
            item["flow_accel_pp"] = hit["accel_pp"]
    if accel.get("meta", {}).get("ready"):
        snapshot["flow_accel"] = accel["meta"]
    return snapshot
