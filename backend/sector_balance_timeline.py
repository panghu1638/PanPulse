# -*- coding: utf-8 -*-
"""板块多空制衡力场（Balance Bubbles）只读分时聚合模块。

纯读本地 SQLite（market_sector_snapshots + market_limit_snapshots），零外部网络请求，
严守 AGENTS.md 可用源三族铁律与 fail-closed 缺档诚实态：
- 仅作为只读复盘透镜，不参与任何服务端买入/仓位/情绪闸链判断；
- 2026-12-09 L2 进化审单源加固：
  1. 宽概念与重叠克隆板统一复用 sector_family.is_broad_concept / canonical_overlap_key；
  2. 盘中时段区分 future（未到时点）与 missing（已过时点确缺档），不再对未来档误报缺档；
  3. 拦截行情降级空帧（pct_chg 覆盖率 <50%，56 日实测 22 天/137 帧）：标 quote_degraded=True，
     绝不把 None 抹零、不污染前缀峰值与拐点；
  4. 缺炸板桶标 broken_count=None（绝不插值/前填，且不得因 broken 缺失把有效板块帧标 missing）。
- 2026-12-10 盘中特别版（IntradayBalanceRadar）与实证法庭 Shadow 特征：
  1. get_intraday_balance_delta：只回最新有效帧 + 边际增量（近 10/20/30 分钟），单次 JSON < 60KB；
     最新帧行情降级时诚实返回降级帧，绝不拿更早帧伪装最新；
  2. compute_daily_balance_shadow_features：供 daily_regime_features 单源调用的 4 个只读 shadow 列；
  3. 盘中 tech_peak 标 provisional（实盘重绘率 58.3%，收盘前不得当「见顶」用）。

实证法庭预注册登记（AGENTS.md §2.1 登记位置待补，暂记于此；只攒样本、不出 live 票、不入任何闸链）：
- 假设 H-2026-12-10-a「20m 全市场同步普吐」：连续两个有效帧（交易槽位差 2 档=20 分钟）公共纯行业
  板块 ≥10，纯行业均涨跌边际 ≤ -0.6% 且全市场主力净额边际 ≤ -80 亿；
- 收益口径：触发时点 → 当日 15:00 的纯行业公共板块均涨跌（describe 性 fwd_pct，非可交易收益，
  不得与 edge_audit 的 T+1 开盘口径混算）；
- 样本门槛：按交易日计（每日至多 1 个样本=首次触发），未过 edge_audit.MIN_N 只报「样本不足」；
- 假设 H-2026-12-10-b「权重-成长撕裂度」：15:00 权重基准板块均涨 − 非权重非避险板块均涨。
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from db import get_conn
from intraday_alerts import main_force_net_from_payload
import sector_alias
from sector_family import canonical_overlap_key, is_broad_concept

CN_TZ = ZoneInfo("Asia/Shanghai")
SNAPSHOT_SOURCE = "eastmoney_sector_fund_flow"
QUOTE_COVERAGE_MIN_RATIO = 0.5

# 标准 A 股 26 档 10 分钟检查点格网（上午 13 档 + 下午 13 档）
BALANCE_TIME_SLOTS: tuple[str, ...] = (
    "09:30", "09:40", "09:50", "10:00", "10:10", "10:20", "10:30",
    "10:40", "10:50", "11:00", "11:10", "11:20", "11:30",
    "13:00", "13:10", "13:20", "13:30", "13:40", "13:50", "14:00",
    "14:10", "14:20", "14:30", "14:40", "14:50", "15:00",
)
_SLOT_SET = frozenset(BALANCE_TIME_SLOTS)

# 2026-12-10 拍板：实证法庭只读口径常量，与前端 balanceModel.ts 的
# WEIGHT_BENCHMARK_SECTORS / HAVEN_FALLBACK_SECTORS 单源对齐（改值须两侧同步并补边界测试）。
WEIGHT_BENCHMARK_SECTORS: frozenset[str] = frozenset({
    "银行", "白酒", "保险", "证券", "电力", "石油", "红利", "煤炭", "消费", "互联网金融",
})
HAVEN_SECTORS: frozenset[str] = frozenset({
    "黄金", "银行", "白酒", "红利", "电力", "石油", "煤炭", "保险",
})

# 20m 同步普吐 shadow 预注册阈值（见模块头预注册登记）
SYNC_FADE_MIN_SECTORS = 10
SYNC_FADE_AVG_DELTA_PCT = -0.6
SYNC_FADE_MARKET_DELTA_NET_YI = -80.0
SYNC_FADE_SCAN_SLOT_RANGE = range(2, 20)  # 09:50~14:00
MIN_VALID_FRAMES = 10
SLOT_MINUTES = 10

# 九大互斥阵营（与 market_sources._CAMP_ORDER / SectorMainlineRadar.tsx 对齐）
VALID_SIDES = frozenset({
    "technology",
    "defense",
    "finance",
    "cyclical",
    "healthcare",
    "newenergy",
    "military",
    "auto",
    "emerging",
})


def _safe_float(value: Any, digits: int | None = None) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num != num:  # NaN guard
        return None
    return round(num, digits) if digits is not None else num


def _extract_hhmm(raw_ts: Any) -> str | None:
    text = str(raw_ts or "").strip()
    if not text:
        return None
    tail = text.split()[-1]
    if len(tail) >= 5 and tail[2] == ":":
        hhmm = tail[:5]
        return hhmm if hhmm in _SLOT_SET else None
    return None


def _validate_date(trade_date: str | None) -> str | None:
    if trade_date is None:
        return None
    text = str(trade_date).strip()
    if not text:
        return None
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"date 参数需为 YYYY-MM-DD 格式，收到: {text!r}") from exc
    return text


def _dedup_priority(raw: dict[str, Any]) -> tuple[int, int, float]:
    """同帧同名 sector 去重优先级：固定板块 > 行业板 > 成交额更大。"""
    is_dynamic = bool(raw.get("is_dynamic"))
    board_kind = str(raw.get("board_kind") or "").strip().lower()
    amount = _safe_float(raw.get("amount_yi"))
    return (
        1 if not is_dynamic else 0,
        1 if board_kind == "industry" else 0,
        amount if amount is not None else -1.0,
    )


def _normalize_frame_items(raw_items: Any) -> list[dict[str, Any]]:
    """清洗、同名去重并标记宽概念与重叠克隆板（如 半导体概念/芯片概念 -> 半导体）。"""
    if not isinstance(raw_items, list):
        return []
    best_by_sector: dict[str, tuple[tuple[int, int, float], dict[str, Any]]] = {}
    order: list[str] = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        sector = str(raw.get("sector") or raw.get("board_name") or "").strip()
        if not sector:
            continue
        prio = _dedup_priority(raw)
        if sector not in best_by_sector:
            order.append(sector)
            best_by_sector[sector] = (prio, raw)
        elif prio > best_by_sector[sector][0]:
            best_by_sector[sector] = (prio, raw)

    normalized: list[dict[str, Any]] = []
    for sector in order:
        raw = best_by_sector[sector][1]
        is_dynamic = bool(raw.get("is_dynamic"))
        board_kind = str(raw.get("board_kind") or "").strip().lower()
        side_raw = str(raw.get("side") or "").strip().lower()
        side = side_raw if side_raw in VALID_SIDES else "emerging"
        pct_chg = _safe_float(raw.get("pct_chg"), 2)
        today_net_yi = _safe_float(raw.get("today_net_yi"), 2)
        amount_yi = _safe_float(raw.get("amount_yi"), 2)
        up_ratio = _safe_float(raw.get("up_ratio"), 1)
        flow_rate_pct = _safe_float(raw.get("flow_rate_pct"), 2)
        if flow_rate_pct is None and today_net_yi is not None and amount_yi is not None and amount_yi > 0:
            flow_rate_pct = round(today_net_yi / amount_yi * 100.0, 2)
        broad = is_broad_concept(sector, is_dynamic=is_dynamic, board_kind=board_kind)
        normalized.append({
            "sector": sector,
            "board_code": str(raw.get("board_code") or "").strip(),
            "board_kind": board_kind,
            "side": side,
            "taxonomy_level": str(raw.get("taxonomy_level") or "").strip(),
            "parent_sector": raw.get("parent_sector") or None,
            "is_dynamic": is_dynamic,
            "is_broad_concept": broad,
            "is_overlap_clone": False,
            "pct_chg": pct_chg,
            "today_net_yi": today_net_yi,
            "flow_rate_pct": flow_rate_pct,
            "amount_yi": amount_yi,
            "up_ratio": up_ratio,
        })

    # 标记重叠克隆板：同 canonical_overlap_key 下已有固定/核心代表板时，动态克隆板
    # （如 半导体概念/芯片概念/黄金概念/CPO概念）标 is_overlap_clone=True，防三倍占榜。
    best_by_overlap: dict[str, tuple[tuple[int, int, float], str]] = {}
    for item in normalized:
        if item["is_broad_concept"] or item["taxonomy_level"] == "child":
            continue
        okey = canonical_overlap_key(item["sector"])
        if not okey:
            continue
        rank = (
            1 if not item["is_dynamic"] else 0,
            1 if item["board_kind"] == "industry" else 0,
            item["amount_yi"] if item["amount_yi"] is not None else -1.0,
        )
        cur = best_by_overlap.get(okey)
        if cur is None or rank > cur[0]:
            best_by_overlap[okey] = (rank, item["sector"])

    for item in normalized:
        if item["is_broad_concept"] or not item["is_dynamic"] or item["taxonomy_level"] == "child":
            continue
        okey = canonical_overlap_key(item["sector"])
        rep = best_by_overlap.get(okey)
        if rep is not None and rep[1] != item["sector"]:
            item["is_overlap_clone"] = True

    return normalized


def is_pure_industry_item(item: dict[str, Any]) -> bool:
    """「纯行业去重」口径的单一判定（与前端 filterItemsByScope(..., "pure_industry") 严格一致）：
    剔除宽概念、剔除重叠克隆板、剔除非 industry 的动态板。"""
    if item.get("is_broad_concept") or item.get("is_overlap_clone"):
        return False
    is_dynamic = bool(item.get("is_dynamic"))
    board_kind = str(item.get("board_kind") or "").strip().lower()
    return (not is_dynamic) or board_kind == "industry"


def _is_clean_frame(frame: dict[str, Any]) -> bool:
    """有效帧 = 已到时点、有板块快照且行情未降级（future 帧 missing=False，必须显式排除）。"""
    return (not frame.get("missing")) and (not frame.get("future")) and (not frame.get("quote_degraded"))


def _detect_inflections(frames: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """自动识别三类盘中拐点：主力穿零、科技见顶、炸板飙升（跳过缺档/未来档/行情降级帧）。

    2026-12-10：每条拐点附 backfilled（来源帧是否补采）；盘中（存在 future 帧）tech_peak 标
    provisional=True / 「科技暂峰」——实盘中科技峰重绘率 58.3%，收盘前不得当「见顶」用。"""
    inflections: list[dict[str, Any]] = []
    has_future = any(bool(frame.get("future")) for frame in frames)

    # 1) 全市场主力穿零（仅比较相邻非空值，最多取前 2 次穿零）
    prev_net: tuple[str, float] | None = None
    zero_cross_count = 0
    for frame in frames:
        if frame["missing"] or frame.get("future"):
            continue
        cur_net = frame.get("market_main_net_yi")
        if cur_net is None:
            continue
        if prev_net is not None and zero_cross_count < 2:
            prev_t, prev_v = prev_net
            if prev_v < 0 <= cur_net:
                inflections.append({
                    "time": frame["time"],
                    "kind": "main_cross_zero",
                    "label": "主力穿零翻正",
                    "detail": f"全市场主力由 {prev_t} 的 {prev_v:+.1f} 亿翻正至 {cur_net:+.1f} 亿",
                    "backfilled": bool(frame.get("backfilled")),
                })
                zero_cross_count += 1
            elif prev_v > 0 >= cur_net:
                inflections.append({
                    "time": frame["time"],
                    "kind": "main_cross_zero",
                    "label": "主力穿零翻负",
                    "detail": f"全市场主力由 {prev_t} 的 {prev_v:+.1f} 亿转负至 {cur_net:+.1f} 亿",
                    "backfilled": bool(frame.get("backfilled")),
                })
                zero_cross_count += 1
        prev_net = (frame["time"], cur_net)

    # 2) 科技见顶（固定科技非宽概念等权均涨幅达到全日最高点，且之后出现 >=0.5% 回撤）
    tech_series: list[tuple[str, float, dict[str, Any]]] = []
    for frame in frames:
        if frame["missing"] or frame.get("future") or frame.get("quote_degraded"):
            continue
        tech_pcts = [
            it["pct_chg"]
            for it in frame["items"]
            if it["side"] == "technology"
            and not it["is_dynamic"]
            and not it["is_broad_concept"]
            and it["pct_chg"] is not None
        ]
        if tech_pcts:
            tech_series.append((frame["time"], sum(tech_pcts) / len(tech_pcts), frame))
    if len(tech_series) >= 2:
        peak_idx = max(range(len(tech_series)), key=lambda i: tech_series[i][1])
        peak_time, peak_avg, peak_frame = tech_series[peak_idx]
        after = tech_series[peak_idx + 1 :]
        if after:
            min_after_time, min_after_avg, _min_after_frame = min(after, key=lambda x: x[1])
            drawdown = round(peak_avg - min_after_avg, 2)
            if drawdown >= 0.5:
                detail = (
                    f"固定科技均涨于 {peak_time} 达峰 {peak_avg:+.2f}%，"
                    f"至 {min_after_time} 回撤 -{drawdown:.2f}%"
                )
                if has_future:
                    detail += "（盘中暂定峰，收盘前可能重绘）"
                inflections.append({
                    "time": peak_time,
                    "kind": "tech_peak",
                    # 盘中未收盘=暂峰（可能被后续帧重绘）；已收盘才是「见顶」
                    "label": "科技暂峰" if has_future else "科技见顶",
                    "detail": detail,
                    "provisional": bool(has_future),
                    "backfilled": bool(peak_frame.get("backfilled")),
                })

    # 3) 炸板飙升（仅在相邻两个非空 broken_count 间比较，严禁将 None 当 0）
    prev_broken: tuple[str, int] | None = None
    surge_count = 0
    for frame in frames:
        if frame.get("future"):
            continue
        cur_broken = frame.get("broken_count")
        if cur_broken is None:
            continue
        if prev_broken is not None and surge_count < 2:
            prev_t, prev_b = prev_broken
            delta = cur_broken - prev_b
            ratio_hit = prev_b > 0 and (cur_broken / prev_b) >= 1.5 and delta >= 5
            if cur_broken >= 15 and (delta >= 6 or ratio_hit):
                inflections.append({
                    "time": frame["time"],
                    "kind": "broken_surge",
                    "label": f"炸板飙升({cur_broken})",
                    "detail": f"炸板家数由 {prev_t} 的 {prev_b} 家跳升至 {frame['time']} 的 {cur_broken} 家（+{delta}）",
                    "backfilled": bool(frame.get("backfilled")),
                })
                surge_count += 1
        prev_broken = (frame["time"], cur_broken)

    slot_index = {slot: idx for idx, slot in enumerate(BALANCE_TIME_SLOTS)}
    inflections.sort(key=lambda x: slot_index.get(x["time"], 999))
    return inflections


def _empty_unavailable(trade_date: str) -> dict[str, Any]:
    return {
        "trade_date": trade_date,
        "as_of": None,
        "status": "unavailable",
        "degraded": True,
        "available_frames": 0,
        "elapsed_frames": len(BALANCE_TIME_SLOTS),
        "quote_degraded_frames": 0,
        "total_frames": len(BALANCE_TIME_SLOTS),
        "missing_times": list(BALANCE_TIME_SLOTS),
        "broad_concept_count": 0,
        "inflections": [],
        "frames": [
            {
                "time": slot,
                "missing": True,
                "future": False,
                "quote_degraded": False,
                "captured_at": None,
                "backfilled": False,
                "market_main_net_yi": None,
                "broken_count": None,
                "items": [],
            }
            for slot in BALANCE_TIME_SLOTS
        ],
        "summary": {},
    }


def _fetch_snapshot_rows(conn: sqlite3.Connection, trade_date: str) -> list[tuple[str, Any, Any]]:
    """读取板块快照行 (snapshot_key, payload, created_at)。

    created_at 仅作 captured_at 的兜底（优先 payload.captured_at / generated_at）；
    旧库缺该列时回退两列查询，不因审计列缺失把整段时序误判 unavailable。
    """
    try:
        return [
            (row[0], row[1], row[2] if len(row) > 2 else None)
            for row in conn.execute(
                "SELECT snapshot_key, payload, created_at FROM market_sector_snapshots "
                "WHERE trade_date = ? AND source = ? ORDER BY snapshot_key",
                (trade_date, SNAPSHOT_SOURCE),
            ).fetchall()
        ]
    except sqlite3.OperationalError:
        try:
            return [
                (row[0], row[1], None)
                for row in conn.execute(
                    "SELECT snapshot_key, payload FROM market_sector_snapshots "
                    "WHERE trade_date = ? AND source = ? ORDER BY snapshot_key",
                    (trade_date, SNAPSHOT_SOURCE),
                ).fetchall()
            ]
        except sqlite3.OperationalError:
            return []


def _resolve_captured_at(block: dict[str, Any], created_at: Any) -> str | None:
    """帧实采时刻：payload.captured_at / generated_at 优先，其次表 created_at；皆无则 None（诚实缺档）。"""
    for candidate in (block.get("captured_at"), block.get("generated_at"), created_at):
        if candidate is None or isinstance(candidate, bool):
            continue
        text = str(candidate).strip()
        if text:
            return text
    return None


def _query_timeline(
    conn: sqlite3.Connection,
    trade_date: str | None,
    *,
    now_shanghai: datetime | None = None,
) -> dict[str, Any]:
    resolved_date = _validate_date(trade_date)
    if resolved_date is None:
        try:
            row = conn.execute(
                "SELECT MAX(trade_date) FROM market_sector_snapshots WHERE source = ?",
                (SNAPSHOT_SOURCE,),
            ).fetchone()
            resolved_date = str(row[0]).strip() if row and row[0] else ""
        except sqlite3.OperationalError:
            resolved_date = ""
        if not resolved_date:
            return _empty_unavailable("")

    now_cn = now_shanghai.astimezone(CN_TZ) if now_shanghai else datetime.now(CN_TZ)
    is_today = resolved_date == now_cn.strftime("%Y-%m-%d")
    now_hhmm = now_cn.strftime("%H:%M")

    # 读取板块快照（按 10 分钟格网聚合，同格多条保留最后一条；附实采时刻与补采标记）
    slot_payloads: dict[str, dict[str, Any]] = {}
    slot_meta: dict[str, dict[str, Any]] = {}
    rows = _fetch_snapshot_rows(conn, resolved_date)

    for snapshot_key, payload_raw, created_at in rows:
        slot = _extract_hhmm(snapshot_key)
        if slot is None:
            continue
        try:
            block = json.loads(payload_raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        if not isinstance(block, dict):
            continue
        slot_payloads[slot] = block
        slot_meta[slot] = {
            "captured_at": _resolve_captured_at(block, created_at),
            # 2026-12-10 拍板：补采标记只做事后诚实标注，不参与任何放行/归类判断
            "backfilled": bool(block.get("backfilled")),
        }

    # 读取炸板家数（精确 HH:MM 匹配，缺失为 None，绝不插值）
    broken_by_slot: dict[str, int] = {}
    try:
        broken_rows = conn.execute(
            "SELECT bucket_ts, total FROM market_limit_snapshots "
            "WHERE trade_date = ? AND direction = 'broken' ORDER BY bucket_ts",
            (resolved_date,),
        ).fetchall()
    except sqlite3.OperationalError:
        broken_rows = []

    for bucket_ts, total in broken_rows:
        slot = _extract_hhmm(bucket_ts)
        if slot is None or total is None:
            continue
        try:
            broken_by_slot[slot] = int(total)
        except (TypeError, ValueError):
            continue

    # 沿 26 档顺序组装帧 + 维护防前视前缀峰值 + 区分未到时点 vs 真缺档 vs 行情降级帧
    running_peaks: dict[str, dict[str, Any]] = {}
    latest_sector_state: dict[str, dict[str, Any]] = {}
    frames: list[dict[str, Any]] = []
    missing_times: list[str] = []
    available_frames = 0
    elapsed_frames = 0
    quote_degraded_frames = 0
    as_of: str | None = None
    broad_sectors: set[str] = set()

    for slot in BALANCE_TIME_SLOTS:
        broken_count = broken_by_slot.get(slot)
        block = slot_payloads.get(slot)
        meta = slot_meta.get(slot) or {"captured_at": None, "backfilled": False}
        is_future_slot = is_today and slot > now_hhmm and block is None

        if is_future_slot:
            frames.append({
                "time": slot,
                "missing": False,
                "future": True,
                "quote_degraded": False,
                "captured_at": None,
                "backfilled": False,
                "market_main_net_yi": None,
                "broken_count": None,
                "items": [],
            })
            continue

        elapsed_frames += 1

        if block is None or str(block.get("status") or "").strip().lower() == "unavailable":
            missing_times.append(slot)
            frames.append({
                "time": slot,
                "missing": True,
                "future": False,
                "quote_degraded": False,
                "captured_at": meta["captured_at"],
                "backfilled": meta["backfilled"],
                "market_main_net_yi": None,
                "broken_count": broken_count,
                "items": [],
            })
            continue

        items = _normalize_frame_items(block.get("items"))
        if not items:
            missing_times.append(slot)
            frames.append({
                "time": slot,
                "missing": True,
                "future": False,
                "quote_degraded": False,
                "captured_at": meta["captured_at"],
                "backfilled": meta["backfilled"],
                "market_main_net_yi": None,
                "broken_count": broken_count,
                "items": [],
            })
            continue

        non_broad = [it for it in items if not it["is_broad_concept"]]
        check_pool = non_broad or items
        valid_pct_count = sum(1 for it in check_pool if it["pct_chg"] is not None)
        quote_degraded = (valid_pct_count / len(check_pool)) < QUOTE_COVERAGE_MIN_RATIO
        if quote_degraded:
            quote_degraded_frames += 1

        available_frames += 1
        as_of = slot
        market_main_net = main_force_net_from_payload(block)
        market_main_net_yi = round(market_main_net, 2) if market_main_net is not None else None

        enriched_items: list[dict[str, Any]] = []
        for item in items:
            sector = item["sector"]
            if item["is_broad_concept"]:
                broad_sectors.add(sector)
            peak_state = running_peaks.setdefault(
                sector,
                {"peak_pct": None, "peak_time": None, "peak_net_yi": None},
            )
            pct = item["pct_chg"]
            net = item["today_net_yi"]
            if not quote_degraded and pct is not None:
                if peak_state["peak_pct"] is None or pct > peak_state["peak_pct"]:
                    peak_state["peak_pct"] = pct
                    peak_state["peak_time"] = slot
            if net is not None:
                if peak_state["peak_net_yi"] is None or net > peak_state["peak_net_yi"]:
                    peak_state["peak_net_yi"] = net

            peak_pct = peak_state["peak_pct"]
            peak_time = peak_state["peak_time"]
            peak_net_yi = peak_state["peak_net_yi"]
            pullback_pct = (
                round(max(0.0, peak_pct - pct), 2)
                if not quote_degraded and peak_pct is not None and pct is not None
                else None
            )
            flow_giveback_yi = (
                round(max(0.0, peak_net_yi - net), 2)
                if peak_net_yi is not None and net is not None
                else None
            )

            enriched = {
                **item,
                "peak_pct": peak_pct,
                "peak_time": peak_time,
                "pullback_pct": pullback_pct,
                "peak_net_yi": peak_net_yi,
                "flow_giveback_yi": flow_giveback_yi,
            }
            enriched_items.append(enriched)
            if not quote_degraded or sector not in latest_sector_state:
                latest_sector_state[sector] = enriched

        frames.append({
            "time": slot,
            "missing": False,
            "future": False,
            "quote_degraded": quote_degraded,
            "captured_at": meta["captured_at"],
            "backfilled": meta["backfilled"],
            "market_main_net_yi": market_main_net_yi,
            "broken_count": broken_count,
            "items": enriched_items,
        })

    if available_frames == 0:
        status = "unavailable"
        degraded = elapsed_frames > 0
    elif available_frames < elapsed_frames or quote_degraded_frames > 0:
        status = "partial"
        degraded = True
    else:
        status = "ready"
        degraded = False

    # 最新有效帧在榜集合（2026-12-10 L2 审查修复）：动态板块若已离榜，不能把几小时前的旧价
    # 误判为「当前零回撤抗跌」，显式标 off_board=True 供下游排除。
    latest_valid_frame = next(
        (f for f in reversed(frames) if not f.get("missing") and not f.get("future")),
        None,
    )
    latest_frame_sectors = {
        str(it.get("sector") or "")
        for it in (latest_valid_frame or {}).get("items") or []
    }

    display_map = sector_alias.display_names(list(latest_sector_state.keys()))
    summary: dict[str, dict[str, Any]] = {}
    for sector, last_item in latest_sector_state.items():
        off_board = bool(last_item["is_dynamic"]) and bool(latest_valid_frame) and (sector not in latest_frame_sectors)
        summary[sector] = {
            "sector": sector,
            "sector_display": display_map.get(sector) or sector,
            "board_code": last_item["board_code"],
            "board_kind": last_item["board_kind"],
            "side": last_item["side"],
            "is_dynamic": last_item["is_dynamic"],
            "off_board": off_board,
            "is_broad_concept": last_item["is_broad_concept"],
            "is_overlap_clone": last_item["is_overlap_clone"],
            "peak_pct": last_item["peak_pct"],
            "peak_time": last_item["peak_time"],
            "pullback_pct": last_item["pullback_pct"],
            "peak_net_yi": last_item["peak_net_yi"],
            "flow_giveback_yi": last_item["flow_giveback_yi"],
            "close_pct_chg": last_item["pct_chg"],
            "close_net_yi": last_item["today_net_yi"],
            "close_amount_yi": last_item["amount_yi"],
        }

    return {
        "trade_date": resolved_date,
        "as_of": as_of,
        "status": status,
        "degraded": degraded,
        "available_frames": available_frames,
        "elapsed_frames": elapsed_frames,
        "quote_degraded_frames": quote_degraded_frames,
        "total_frames": len(BALANCE_TIME_SLOTS),
        "missing_times": missing_times,
        "broad_concept_count": len(broad_sectors),
        "inflections": _detect_inflections(frames),
        "frames": frames,
        "summary": summary,
    }


def get_sector_balance_timeline(
    trade_date: str | None = None,
    conn: sqlite3.Connection | None = None,
    *,
    now_shanghai: datetime | None = None,
) -> dict[str, Any]:
    """返回指定交易日 26 档板块多空制衡时序与回落汇总（只读本地库）。"""
    if conn is not None:
        return _query_timeline(conn, trade_date, now_shanghai=now_shanghai)
    with closing(get_conn()) as owned_conn:
        return _query_timeline(owned_conn, trade_date, now_shanghai=now_shanghai)


# ---------------- 盘中特别版：边际增量 + Shadow 观测（只读，不入任何闸链） ----------------

DELTA_META_KEYS = (
    "trade_date", "as_of", "degraded", "available_frames", "elapsed_frames",
    "quote_degraded_frames", "total_frames", "missing_times", "broad_concept_count",
)
DELTA_EVENT_KINDS = frozenset({"main_cross_zero", "broken_surge"})


def _empty_sync_fade() -> dict[str, Any]:
    return {"triggered": False, "avg_delta_pct": None, "delta_market_net_yi": None, "sample_sectors": None}


def _empty_weight_tear() -> dict[str, Any]:
    return {"weight_avg_pct": None, "weight_net_yi": None, "growth_avg_pct": None, "tear_pct": None}


def _empty_shadow_metrics() -> dict[str, Any]:
    return {"market_sync_fade_20m": _empty_sync_fade(), "weight_growth_tear": _empty_weight_tear()}


def _pure_industry_map(frame: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {it["sector"]: it for it in frame.get("items") or [] if is_pure_industry_item(it)}


def _mean2(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 2) if values else None


def _market_sync_fade(cur_frame: dict[str, Any], prev_frame: dict[str, Any]) -> dict[str, Any]:
    """20m 全市场同步普吐（预注册 H-2026-12-10-a，只读观测）：
    两帧均有效、公共纯行业板块 >=10 时，纯行业均涨跌边际与全市场主力净额边际；缺项诚实 None。"""
    out = _empty_sync_fade()
    if not (_is_clean_frame(cur_frame) and _is_clean_frame(prev_frame)):
        return out
    cur_pure = _pure_industry_map(cur_frame)
    prev_pure = _pure_industry_map(prev_frame)
    common = [sector for sector in cur_pure if sector in prev_pure]
    if len(common) < SYNC_FADE_MIN_SECTORS:
        return out
    deltas = []
    for sector in common:
        cur_pct = cur_pure[sector].get("pct_chg")
        prev_pct = prev_pure[sector].get("pct_chg")
        if cur_pct is not None and prev_pct is not None:
            deltas.append(cur_pct - prev_pct)
    cur_net = cur_frame.get("market_main_net_yi")
    prev_net = prev_frame.get("market_main_net_yi")
    delta_net = round(cur_net - prev_net, 2) if (cur_net is not None and prev_net is not None) else None
    avg_delta = _mean2(deltas)
    triggered = bool(
        avg_delta is not None
        and avg_delta <= SYNC_FADE_AVG_DELTA_PCT
        and delta_net is not None
        and delta_net <= SYNC_FADE_MARKET_DELTA_NET_YI
    )
    return {
        "triggered": triggered,
        "avg_delta_pct": avg_delta,
        "delta_market_net_yi": delta_net,
        "sample_sectors": len(common),
    }


def _weight_growth_tear(frame: dict[str, Any]) -> dict[str, Any]:
    """权重-成长撕裂度（预注册 H-2026-12-10-b，只读观测）：
    纯行业口径下权重基准板块均涨 − 非权重非避险板块均涨；行情降级或任一组为空时对应项 None。"""
    out = _empty_weight_tear()
    if not _is_clean_frame(frame):
        return out
    pure = [it for it in frame.get("items") or [] if is_pure_industry_item(it)]
    weights = [it for it in pure if it["sector"] in WEIGHT_BENCHMARK_SECTORS]
    growth = [
        it for it in pure
        if it["sector"] not in WEIGHT_BENCHMARK_SECTORS and it["sector"] not in HAVEN_SECTORS
    ]
    weight_avg = _mean2([it["pct_chg"] for it in weights if it.get("pct_chg") is not None])
    growth_avg = _mean2([it["pct_chg"] for it in growth if it.get("pct_chg") is not None])
    weight_nets = [it["today_net_yi"] for it in weights if it.get("today_net_yi") is not None]
    return {
        "weight_avg_pct": weight_avg,
        "weight_net_yi": round(sum(weight_nets), 2) if weight_nets else None,
        "growth_avg_pct": growth_avg,
        "tear_pct": (
            round(weight_avg - growth_avg, 2)
            if weight_avg is not None and growth_avg is not None
            else None
        ),
    }


def _frame_with_marginal_items(
    latest_frame: dict[str, Any],
    compare_frame: dict[str, Any] | None,
) -> dict[str, Any]:
    """给最新帧每个板块注入近 N 分钟边际字段（绝不抹零：任一侧缺值即 None）。

    2026-12-10 终审返修：涨跌口径与资金口径分开关闸——
    - 只要最新帧或对比帧任一方 quote_degraded，prev_pct_chg / delta_pct_chg 一律 None
      （行情覆盖率 <50% 的帧，涨跌不可信，严守 fail-closed）；
    - prev_today_net_yi / delta_net_yi / prev_flow_rate_pct / delta_flow_rate_pct 照常由两帧
      真实资金流差分计算（today_net_yi 不依赖行情覆盖率，降级帧依然有效），任一侧缺值即 None。
    """
    pct_blocked = bool(latest_frame.get("quote_degraded")) or (
        compare_frame is not None and bool(compare_frame.get("quote_degraded"))
    )
    prev_by_sector = (
        {it["sector"]: it for it in compare_frame.get("items") or []}
        if compare_frame is not None
        else {}
    )
    items: list[dict[str, Any]] = []
    for item in latest_frame.get("items") or []:
        prev = prev_by_sector.get(item["sector"])
        prev_pct = prev.get("pct_chg") if (prev and not pct_blocked) else None
        prev_net = prev.get("today_net_yi") if prev else None
        prev_flow = prev.get("flow_rate_pct") if prev else None
        cur_pct = item.get("pct_chg")
        cur_net = item.get("today_net_yi")
        cur_flow = item.get("flow_rate_pct")
        items.append({
            **item,
            "prev_pct_chg": prev_pct,
            "prev_today_net_yi": prev_net,
            "prev_flow_rate_pct": prev_flow,
            "delta_pct_chg": (
                round(cur_pct - prev_pct, 2)
                if (not pct_blocked and cur_pct is not None and prev_pct is not None)
                else None
            ),
            "delta_net_yi": (
                round(cur_net - prev_net, 2)
                if (cur_net is not None and prev_net is not None)
                else None
            ),
            "delta_flow_rate_pct": (
                round(cur_flow - prev_flow, 2)
                if (cur_flow is not None and prev_flow is not None)
                else None
            ),
        })
    return {**latest_frame, "items": items}


def build_intraday_balance_delta(timeline: dict[str, Any]) -> dict[str, Any]:
    """由 26 档时序折叠出盘中特别版精简载荷（纯函数，便于离线单测）。

    - latest_frame：最后一个已到时点且非缺档的帧；若它本身行情降级，仍诚实返回并标
      quote_degraded=True（绝不拿更早的帧伪装最新）；
    - compare_frame：按 [latest-2, latest-1, latest-3] 槽位顺序取第一个对比帧，
      compare_window_minutes = 槽位差 × 10（跨午休 11:30→13:00 按交易槽位精确计 10 分钟）。
      最新帧正常时对比帧须未降级（涨跌与资金边际都可信）；最新帧已降级时对比帧只须有快照
      （资金 today_net_yi 不依赖行情覆盖率，依然可差分；涨跌口径在注入时单独关闸）；
    - events：只保留 main_cross_zero / broken_surge（盘中重绘率 58.3% 的 tech_peak 彻底剔除）；
    - shadow_metrics：只读观测，绝不参与买入/仓位/情绪闸链。
    """
    frames: list[dict[str, Any]] = timeline.get("frames") or []
    payload: dict[str, Any] = {
        "mode": "intraday_delta",
        "trade_date": timeline.get("trade_date"),
        **{key: timeline.get(key) for key in DELTA_META_KEYS},
        "status": timeline.get("status"),
        "captured_at": None,
        "backfilled": False,
        "compare_time": None,
        "compare_window_minutes": 0,
        "latest_frame": None,
        # 因果事件来自全天已发生拐点（含 backfilled 诚实标注），不因最新帧缺档而抹掉
        "events": [
            {
                "time": inf.get("time"),
                "kind": inf.get("kind"),
                "label": inf.get("label"),
                "detail": inf.get("detail"),
                "backfilled": bool(inf.get("backfilled")),
            }
            for inf in timeline.get("inflections") or []
            if inf.get("kind") in DELTA_EVENT_KINDS
        ],
        "shadow_metrics": _empty_shadow_metrics(),
    }

    slot_index = {slot: idx for idx, slot in enumerate(BALANCE_TIME_SLOTS)}
    latest_idx = next(
        (idx for idx in range(len(frames) - 1, -1, -1)
         if not frames[idx].get("missing") and not frames[idx].get("future")),
        None,
    )
    if latest_idx is None:
        payload["status"] = "unavailable"
        return payload

    latest_frame = frames[latest_idx]
    payload["captured_at"] = latest_frame.get("captured_at")
    payload["backfilled"] = bool(latest_frame.get("backfilled"))

    compare_idx = None
    latest_slot = slot_index.get(latest_frame["time"])
    if latest_slot is not None:
        latest_degraded = bool(latest_frame.get("quote_degraded"))
        for offset in (2, 1, 3):  # 严格按 [latest-2, latest-1, latest-3] 顺序
            cand = latest_slot - offset
            if cand < 0:
                continue
            cand_frame = frames[cand]
            comparable = (
                not cand_frame.get("missing")
                and not cand_frame.get("future")
                and (latest_degraded or not cand_frame.get("quote_degraded"))
            )
            if comparable:
                compare_idx = cand
                break

    compare_frame = frames[compare_idx] if compare_idx is not None else None
    if compare_frame is not None:
        payload["compare_time"] = compare_frame["time"]
        payload["compare_window_minutes"] = (latest_slot - compare_idx) * SLOT_MINUTES

    payload["latest_frame"] = _frame_with_marginal_items(latest_frame, compare_frame)
    if _is_clean_frame(latest_frame):
        sync = (
            _market_sync_fade(latest_frame, compare_frame)
            if payload["compare_window_minutes"] == 20
            else _empty_sync_fade()
        )
        payload["shadow_metrics"] = {
            "market_sync_fade_20m": sync,
            "weight_growth_tear": _weight_growth_tear(latest_frame),
        }
    return payload


def get_intraday_balance_delta(
    trade_date: str | None = None,
    conn: sqlite3.Connection | None = None,
    *,
    now_shanghai: datetime | None = None,
) -> dict[str, Any]:
    """盘中特别版轻量载荷：最新有效帧 + 近 10/20/30 分钟边际增量 + 因果事件 + Shadow 观测。

    纯读本地库、零外部请求；只作只读防守透镜，不触碰任何服务端纪律闸链。
    """
    if conn is not None:
        timeline = _query_timeline(conn, trade_date, now_shanghai=now_shanghai)
    else:
        with closing(get_conn()) as owned_conn:
            timeline = _query_timeline(owned_conn, trade_date, now_shanghai=now_shanghai)
    return build_intraday_balance_delta(timeline)


# ---------------- 盘中资金动向单源聚合（2026-12-10 · 供 /intraday 顶部微条与语音播报） ----------------

# 2026-12-16 拍板（62 日实证校准）：
# 全市场早盘 <50 亿小正脉冲多为开盘噪音随即翻负（20/62 日），须峰值 ≥50 亿才算有效正峰；
# 由正转负后不再计算 >100% 的畸变回吐百分比，改显「峰+X亿→转流出-Y亿」；
# 无有效正峰但单边净流出 ≤-50 亿（含 13/62 日全天负值）诚实披露「主力净流出-Y亿」。
_FUND_SHIFT_MIN_PEAK_YI = 50.0
_FUND_SHIFT_OUTFLOW_DISPLAY_YI = 50.0

_FUND_SHIFT_CAMP_LABELS = {
    "offense_tech": "进攻科技",
    "broker": "券商",
    "consumer": "内需消费",
    "cyclical": "周期制造",
    "defense": "防御红利",
}


def _fund_shift_camp_of(sector: str) -> str:
    import watch_takeprofit as wt

    name = str(sector or "").strip()
    if "证券" in name or "券商" in name:
        return "broker"
    cat, _ = wt.classify_trade_category(name)
    if cat == "offense":
        return "offense_tech"
    return cat


def _fmt_signed_outflow_yi(val: float) -> str:
    """格式化净流出亿元，避免 -0.3 四舍五入为 '-0'。"""
    return f"{val:.1f}" if abs(val) < 10.0 else f"{val:.0f}"


def _market_giveback_stats(frames: list[dict[str, Any]]) -> dict[str, Any]:
    """统计全天主力净额截至当前峰值、回吐额/比例与尾段连续下降档数。"""
    pts = [
        (str(f["time"]), float(f["market_main_net_yi"]))
        for f in frames
        if not f.get("missing") and not f.get("future") and f.get("market_main_net_yi") is not None
    ]
    if not pts:
        return {
            "peak_net_yi": None,
            "cur_net_yi": None,
            "peak_valid": False,
            "giveback_yi": None,
            "giveback_pct": None,
            "down_steps": 0,
            "delta_20m_net_yi": None,
        }
    peak_idx = max(range(len(pts)), key=lambda i: pts[i][1])
    peak_val = pts[peak_idx][1]
    cur_val = pts[-1][1]
    down_steps = 0
    for i in range(len(pts) - 1, peak_idx, -1):
        if pts[i][1] < pts[i - 1][1]:
            down_steps += 1
        else:
            break
    has_valid_peak = peak_val >= _FUND_SHIFT_MIN_PEAK_YI
    giveback_raw = max(0.0, peak_val - cur_val) if has_valid_peak else 0.0
    giveback_yi = round(giveback_raw, 1)
    # 仅有效正峰且当前仍 ≥0 时回吐百分比落在 [0, 100]；翻负或微脉冲置 None 防 >100% 畸变
    giveback_pct = (
        round(giveback_raw / peak_val * 100.0, 1)
        if (has_valid_peak and cur_val >= 0.0)
        else None
    )
    delta_20m = None
    if len(pts) >= 3:
        delta_20m = round(pts[-1][1] - pts[-3][1], 1)
    elif len(pts) >= 2:
        delta_20m = round(pts[-1][1] - pts[-2][1], 1)
    return {
        "peak_net_yi": round(peak_val, 1),
        "cur_net_yi": round(cur_val, 1),
        "peak_valid": has_valid_peak,
        "giveback_yi": giveback_yi,
        "giveback_pct": giveback_pct,
        "down_steps": down_steps,
        "delta_20m_net_yi": delta_20m,
    }


def build_intraday_fund_shift(
    timeline: dict[str, Any],
    delta_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """由 26 档时序与最新 20m 边际聚合出「盘中资金动向」摘要（纯函数，只读观察）。"""
    delta = delta_payload if delta_payload is not None else build_intraday_balance_delta(timeline)
    latest_frame = delta.get("latest_frame")
    frames = timeline.get("frames") or []
    mstats = _market_giveback_stats(frames)

    if not latest_frame or delta.get("status") == "unavailable":
        return {
            "status": "unavailable",
            "as_of": delta.get("as_of"),
            "compare_window_minutes": int(delta.get("compare_window_minutes") or 0),
            "regime": "balanced",
            "priority": "none",
            "headline": "",
            "speech": "",
            "outflow_top": [],
            "inflow_top": [],
            "market_peak_net_yi": mstats["peak_net_yi"],
            "market_cur_net_yi": mstats["cur_net_yi"],
            "market_giveback_yi": mstats["giveback_yi"],
            "market_giveback_pct": mstats["giveback_pct"],
            "camps": [],
        }

    # 只采最新帧中非宽概念、非重叠克隆板（纯行业与固定跟踪板优先）
    raw_items = [
        it for it in (latest_frame.get("items") or [])
        if not it.get("is_broad_concept") and not it.get("is_overlap_clone")
    ]
    pure_items = [it for it in raw_items if is_pure_industry_item(it)]
    active_items = pure_items if len(pure_items) >= 5 else raw_items

    by_camp: dict[str, list[dict[str, Any]]] = {k: [] for k in _FUND_SHIFT_CAMP_LABELS}
    for it in active_items:
        camp = _fund_shift_camp_of(str(it.get("sector") or ""))
        by_camp.setdefault(camp, []).append(it)

    camps: list[dict[str, Any]] = []
    camp_map: dict[str, dict[str, Any]] = {}
    for camp_key, label in _FUND_SHIFT_CAMP_LABELS.items():
        members = by_camp.get(camp_key) or []
        deltas = [float(m["delta_pct_chg"]) for m in members if m.get("delta_pct_chg") is not None]
        nets = [float(m["delta_net_yi"]) for m in members if m.get("delta_net_yi") is not None]
        pcts = [float(m["pct_chg"]) for m in members if m.get("pct_chg") is not None]
        pbs = [float(m["pullback_pct"]) for m in members if m.get("pullback_pct") is not None]
        top_up = max(members, key=lambda m: float(m.get("delta_pct_chg") or -999.0)) if members else None
        top_dn = min(members, key=lambda m: float(m.get("delta_pct_chg") or 999.0)) if members else None
        entry = {
            "camp": camp_key,
            "label": label,
            "count": len(members),
            "avg_delta_pct": _mean2(deltas),
            "sum_delta_net_yi": round(sum(nets), 2) if nets else None,
            "avg_pct_chg": _mean2(pcts),
            "max_pullback_pct": round(max(pbs), 2) if pbs else None,
            "top_inflow_sector": (top_up.get("sector_display") or top_up.get("sector")) if top_up else None,
            "top_outflow_sector": (top_dn.get("sector_display") or top_dn.get("sector")) if top_dn else None,
        }
        camps.append(entry)
        camp_map[camp_key] = entry

    with_delta = [it for it in active_items if it.get("delta_pct_chg") is not None]
    outflow_sorted = sorted(
        [it for it in with_delta if float(it["delta_pct_chg"]) < 0],
        key=lambda it: (float(it["delta_pct_chg"]), float(it.get("delta_net_yi") or 0.0)),
    )[:2]
    inflow_sorted = sorted(
        [it for it in with_delta if float(it["delta_pct_chg"]) > 0],
        key=lambda it: (float(it["delta_pct_chg"]), float(it.get("delta_net_yi") or 0.0)),
        reverse=True,
    )[:2]

    def _brief(it: dict[str, Any]) -> dict[str, Any]:
        return {
            "sector": it.get("sector_display") or it.get("sector"),
            "delta_pct_chg": it.get("delta_pct_chg"),
            "delta_net_yi": it.get("delta_net_yi"),
            "pct_chg": it.get("pct_chg"),
            "pullback_pct": it.get("pullback_pct"),
            "camp": _fund_shift_camp_of(str(it.get("sector") or "")),
        }

    outflow_top = [_brief(it) for it in outflow_sorted]
    inflow_top = [_brief(it) for it in inflow_sorted]

    tech = camp_map["offense_tech"]
    defense = camp_map["defense"]
    bank_item = next((it for it in active_items if str(it.get("sector") or "") == "银行"), None)

    tech_retreating = (
        (tech["avg_delta_pct"] is not None and tech["avg_delta_pct"] <= -0.35)
        or (tech["max_pullback_pct"] is not None and tech["max_pullback_pct"] >= 2.5)
    )
    defense_lifting = (
        (defense["avg_delta_pct"] is not None and defense["avg_delta_pct"] >= 0.20)
        or (
            bank_item is not None
            and bank_item.get("delta_pct_chg") is not None and float(bank_item["delta_pct_chg"]) >= 0.25
            and bank_item.get("pct_chg") is not None and float(bank_item["pct_chg"]) > 0
        )
    )
    large_giveback = (
        mstats["peak_net_yi"] is not None and mstats["peak_net_yi"] >= 150.0
        and mstats["down_steps"] >= 3
        and mstats["giveback_yi"] is not None and mstats["giveback_yi"] >= 50.0
        and (
            (mstats["cur_net_yi"] is not None and mstats["cur_net_yi"] < 0)
            or (mstats["giveback_pct"] is not None and mstats["giveback_pct"] >= 20.0)
        )
    )

    out_name = outflow_top[0]["sector"] if outflow_top else (tech["top_outflow_sector"] or "科技")
    in_name = inflow_top[0]["sector"] if inflow_top else (defense["top_inflow_sector"] or "防御")

    regime = "balanced"
    priority = "none"
    speech = ""

    if tech_retreating and defense_lifting:
        regime = "shift_to_defense"
        priority = "p0"
        def_name = "银行" if (bank_item and (bank_item.get("delta_pct_chg") or 0) >= 0.25) else in_name
        speech = f"资金切防守，{out_name}回落，{def_name}护盘，进攻票先止盈"
    elif large_giveback:
        regime = "market_giveback"
        priority = "p0"
        speech = f"主力连撤，峰后回吐{round(mstats['giveback_yi'])}亿，防回落"
    else:
        max_any_pb = max((c["max_pullback_pct"] or 0.0) for c in camps) if camps else 0.0
        non_def_lift = [
            c for c in camps
            if c["camp"] != "defense" and c["avg_delta_pct"] is not None and c["avg_delta_pct"] >= 0.20
        ]
        if max_any_pb >= 3.0 and (non_def_lift or (inflow_top and (inflow_top[0]["delta_pct_chg"] or 0) >= 0.25)):
            regime = "shift_internal_split"
            priority = "p1"
            speech = f"资金高低切，{out_name}回吐，流向{in_name}"
        elif (
            mstats["delta_20m_net_yi"] is not None and mstats["delta_20m_net_yi"] >= 80.0
            and tech["avg_delta_pct"] is not None and tech["avg_delta_pct"] >= 0.5
        ):
            regime = "shift_risk_on"
            priority = "p1"
            speech = f"资金切进攻，主力涌入{in_name}"

    out_txt = " · ".join(f"{x['sector']}{x['delta_pct_chg']:+.2f}%" for x in outflow_top) if outflow_top else "无明显急撤"
    in_txt = " · ".join(f"{x['sector']}{x['delta_pct_chg']:+.2f}%" for x in inflow_top) if inflow_top else "无明显领拉"
    peak_yi = mstats["peak_net_yi"]
    cur_yi = mstats["cur_net_yi"]
    if mstats.get("peak_valid") and peak_yi is not None and cur_yi is not None and cur_yi < 0:
        give_txt = f" ｜ 主力峰+{peak_yi:.0f}亿→转流出{_fmt_signed_outflow_yi(cur_yi)}亿"
    elif (
        mstats.get("peak_valid")
        and mstats["giveback_yi"] is not None and mstats["giveback_yi"] >= 30.0
        and mstats["giveback_pct"] is not None
    ):
        give_txt = f" ｜ 主力峰后回吐{mstats['giveback_yi']:.0f}亿({mstats['giveback_pct']:.0f}%)"
    elif cur_yi is not None and cur_yi <= -_FUND_SHIFT_OUTFLOW_DISPLAY_YI:
        give_txt = f" ｜ 主力净流出{_fmt_signed_outflow_yi(cur_yi)}亿"
    else:
        give_txt = ""
    headline = f"撤出[{out_txt}] → 流向[{in_txt}]{give_txt}"

    return {
        "status": "ready",
        "as_of": delta.get("as_of"),
        "compare_window_minutes": int(delta.get("compare_window_minutes") or 0),
        "regime": regime,
        "priority": priority,
        "headline": headline,
        "speech": speech,
        "outflow_top": outflow_top,
        "inflow_top": inflow_top,
        "market_peak_net_yi": mstats["peak_net_yi"],
        "market_cur_net_yi": mstats["cur_net_yi"],
        "market_giveback_yi": mstats["giveback_yi"],
        "market_giveback_pct": mstats["giveback_pct"],
        "camps": camps,
    }


def get_intraday_fund_shift(
    trade_date: str | None = None,
    conn: sqlite3.Connection | None = None,
    *,
    now_shanghai: datetime | None = None,
) -> dict[str, Any]:
    """只读本地库获取当日盘中资金动向摘要（供 get_intraday_state 复用）。"""
    if conn is not None:
        timeline = _query_timeline(conn, trade_date, now_shanghai=now_shanghai)
    else:
        with closing(get_conn()) as owned_conn:
            timeline = _query_timeline(owned_conn, trade_date, now_shanghai=now_shanghai)
    return build_intraday_fund_shift(timeline)


def compute_daily_balance_shadow_features(conn: sqlite3.Connection, trade_date: str) -> dict[str, Any]:
    """实证法庭 4 个只读 shadow 特征（供 daily_regime_features 单源调用）。

    - sync_fade_20m_triggered / _time / _fwd_pct：扫描 09:50~14:00 找首次 20m 同步普吐；
      fwd_pct = 触发时点 → 15:00 的纯行业公共板块均涨跌（describe 性，非可交易收益）；
      全天有效帧 >=10 且未触发记 0；有效帧 <10 诚实全 None；
    - weight_growth_tear_pct：15:00 纯行业口径 权重均涨 − 成长均涨；
    - fail-closed：15:00 收盘帧缺失/行情降级（含盘中未收盘）时四项全 None，不拿半日数据入档。
    """
    empty = {
        "sync_fade_20m_triggered": None,
        "sync_fade_20m_time": None,
        "sync_fade_20m_fwd_pct": None,
        "weight_growth_tear_pct": None,
    }
    timeline = _query_timeline(conn, trade_date)
    frames: list[dict[str, Any]] = timeline.get("frames") or []
    slot_index = {slot: idx for idx, slot in enumerate(BALANCE_TIME_SLOTS)}
    close_idx = slot_index["15:00"]
    if close_idx >= len(frames):
        return empty
    close_frame = frames[close_idx]
    if not _is_clean_frame(close_frame):
        return empty

    empty["weight_growth_tear_pct"] = _weight_growth_tear(close_frame)["tear_pct"]
    clean_frames = sum(1 for frame in frames if _is_clean_frame(frame))
    if clean_frames < MIN_VALID_FRAMES:
        return empty

    close_pure = _pure_industry_map(close_frame)
    for idx in SYNC_FADE_SCAN_SLOT_RANGE:
        if idx >= len(frames):
            break
        cur_frame = frames[idx]
        prev_frame = frames[idx - 2]
        if not _market_sync_fade(cur_frame, prev_frame)["triggered"]:
            continue
        cur_pure = _pure_industry_map(cur_frame)
        fwd = [
            close_pure[sector]["pct_chg"] - cur_pure[sector]["pct_chg"]
            for sector in cur_pure
            if sector in close_pure
            and cur_pure[sector].get("pct_chg") is not None
            and close_pure[sector].get("pct_chg") is not None
        ]
        return {
            "sync_fade_20m_triggered": 1,
            "sync_fade_20m_time": cur_frame["time"],
            "sync_fade_20m_fwd_pct": _mean2(fwd),
            "weight_growth_tear_pct": empty["weight_growth_tear_pct"],
        }

    return {
        "sync_fade_20m_triggered": 0,
        "sync_fade_20m_time": None,
        "sync_fade_20m_fwd_pct": None,
        "weight_growth_tear_pct": empty["weight_growth_tear_pct"],
    }
