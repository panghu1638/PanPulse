"""板块判词引擎：后端唯一事实源。

原前端 shared.ts 的 buildDecisionItems 判词瀑布在此逐条移植；前端不再计算判词，
只做展示。每日收盘后由调度器计算并落库（sector_decision_history 扩展列），
可操作判词同步记入 radar_signals(signal_type='decision_verdict') 复用账本的
沪深300超额评估，从而让每类判词、分歧质检与退潮前兆都有可核验的战绩。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime, time as dtime
from threading import Lock
from zoneinfo import ZoneInfo

from config import DB_PATH
from cache_utils import SingleFlight, post_close_ttl
from db import get_conn as db_get_conn
import scheduler_health  # P0-4：调度链健康账本（静默失败可观测）
from pyutil import scheduler_may_run, to_float
from scan_state_store import reseed_runs_from_snapshot, save_chain_state, seed_chain_state


logger = logging.getLogger("decision_engine")

_BACKFILL_TARGET_SESSIONS = 60
_LIFECYCLE_WINDOW_DAYS = 60
_MIN_SAMPLES_FOR_WINRATE = 20
_INTRADAY_OUTFLOW_ALERT_YI = 1.0

_DIVERGENCE_STATES = {"watch", "reflow", "absorption", "repair"}
_RETREAT_STATES = {"retreat", "distribution"}
_LEDGER_STATES = {"mainline", "reflow", "repair", "distribution", "retreat"}

# ---- 主线称号收紧三道门（2026-08-21 拍板 L1/L2/L3）----
# L1 相位门：只有主升相位（情绪=高潮 或 regime=主升期）才允许发「共振确认」；
#   发酵期降「主线酝酿」，其余相位降「轮动强势」——修复/退潮期不该有主线称号。
# L2 规模门+家族名额：主升相位下也只有 5 日主力净额前 5 的板块能拿主线；
#   家族级「确认主线」每日最多 2 个（按家族 5 日净额取头部，超出降回流）。
# L3 避险语义：黄金/银行/白酒等避险阵营走强标「避险强势」，永不领主线称号
#   ——避险强本身是 risk-off 证据，与进攻主线是两件事。饰品/珠宝=金价下游
#   外延（2026-08-22 拍板归集），与黄金同语义。
_MAINLINE_UNLOCK_PHASES = {"climax"}
_MAINLINE_UNLOCK_REGIMES = {"主升期"}
_MAINLINE_SCALE_TOP_N = 5
_FAMILY_MAINLINE_QUOTA = 2
_HAVEN_KEYWORDS = ("黄金", "白银", "贵金属", "饰品", "珠宝", "首饰", "银行", "保险", "白酒", "红利", "高股息")


def _is_haven_board(sector: str) -> bool:
    """避险/防守阵营板块：走强是 risk-off 行为，不参与主线称号竞争。"""
    name = str(sector or "")
    return any(keyword in name for keyword in _HAVEN_KEYWORDS)

STATE_LABELS = {
    "mainline": "共振确认", "reflow": "主动回流", "repair": "首次修复",
    "absorption": "被动承接", "watch": "等待确认", "distribution": "冲高兑现",
    "retreat": "主动撤退",
}

_DIRECT_OVERLAP_ALIASES = {
    "汽车整车": "乘用车",
    "商用车": "乘用车",
    "酿酒概念": "白酒",
    # 以下为成分股 Jaccard/包含度实证的重叠对（2026-08-15 全量板块成分分析）：
    # 体外诊断概念↔精准诊断 J=0.64；5G概念↔通信技术 J=0.63；特色药↔独家药品 J=0.54；
    # 电力↔绿色电力 J=0.46；调味发酵品Ⅱ↔调味品概念 J=0.33/含=0.80
    "精准诊断": "体外诊断概念",
    "通信技术": "5G概念",
    "独家药品": "特色药",
    "绿色电力": "电力",
    "调味品概念": "调味发酵品Ⅱ",
}

# 统计/风格类板块：不是可交易的主线板块，判词与其重复的信号已由 01 大盘判词
# （涨停/接力/亏钱效应 KPI）与风格轮动面板覆盖；踢出判词宇宙，避免刷屏与污染验收样本。
# 判定实现在 sector_family.is_statistical_sector（下方统一 import）。


# ---------------- 主题家族：判词计数层单位（账本边界） ----------------
# 规则与推导的唯一事实源在 sector_family.py（独立模块，供 tushare_client 的
# 雷达摘要/确认主线与判词引擎共用口径）；此处仅保留本模块内的引用别名。
# 逐板块判词保留为执行层（成分股/ETF 挂在板上）；计数、验收与信号记账以家族为单位，
# 解决同主题多板块刷屏（13 条医药共振实为 1 个仓位决策，验收样本被相关怔回灌）。
from sector_family import (
    FAMILY_BEARISH_WEIGHT as _FAMILY_BEARISH_WEIGHT,
    FAMILY_BULLISH_WEIGHT as _FAMILY_BULLISH_WEIGHT,
    FAMILY_STATE_RANK as _FAMILY_STATE_RANK,
    canonical_overlap_key as _canonical_overlap_key,
    family_of as _family_of,
    family_representative as _family_representative,
    family_side_members as _family_side_members,
    family_verdict as _family_verdict,
    is_broad_concept as _is_broad_concept,
    is_statistical_sector as _is_statistical_sector,
    sector_matches_industry as _sector_matches_industry,
)


def _f(value) -> float | None:
    return to_float(value)


# ---------------- ETF 验证代理：概念板块 → 标准行业 ETF ----------------
# ETF 申赎/低位数据按标准行业键（通信/半导体/稀土…）聚合，而判词板块是东财真实板名
# （CPO、光通信模块、存储芯片…），逐名相等匹配永远对不上，ETF 验证列常年“无对应ETF”。
# 解析链：精确同名 → 板名主题关键词 → 家族默认；命中即挂该标准行业的代表 ETF，
# 并以 etf_match 标记匹配方式（exact/theme/family），前端如实展示口径。
_BOARD_ETF_SECTOR_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    # 通信/算力硬件规则必须放最前：铜缆/液冷等互连词先于资源类裸词（铜）命中
    ("通信", ("cpo", "光通信", "光模块", "f5g", "6g", "5g", "铜缆", "高速连接", "液冷", "算力", "通信", "ipv6", "数据中心", "卫星导航", "量子通信", "射频")),
    # 医药类先于化工：化学制药是医药 sw 行业，裸词“化学”会把它劫持到化工 ETF
    ("医疗", ("医疗器械", "医疗服务", "医疗", "眼科", "牙科")),
    ("创新药", ("创新药", "生物制药", "化学制药", "疫苗", "car-t", "细胞治疗", "基因治疗", "cxo")),
    ("医药", ("医药", "中药", "制药", "药店", "减肥药")),
    ("稀土", ("稀土", "永磁")),
    ("黄金", ("黄金", "贵金属")),
    ("有色金属", ("有色", "稀缺资源", "小金属", "铜", "铝", "锌", "镍", "钴")),
    ("煤炭", ("煤炭", "焦煤", "动力煤")),
    ("石油", ("石油", "油气", "油服", "页岩")),
    ("钢铁", ("钢铁", "特钢", "普钢")),
    ("化工", ("化工", "化学", "化纤", "氟化工", "磷化工", "农药", "化肥", "氦", "工业气体")),
    ("农业", ("农业", "种业", "粮食", "农机")),
    ("养殖", ("养殖", "生猪", "鸡苗", "水产")),
    ("白酒", ("白酒", "啤酒", "黄酒")),
    ("食品饮料", ("食品", "饮料", "乳业", "调味", "预制菜", "人造肉")),
    ("家电", ("家电", "家用电器")),
    ("人工智能", ("人工智能", "aigc", "大模型", "ai应用", "ai智能体", "智能体")),
    ("计算机", ("计算机", "软件", "信创", "网络安全", "大数据", "云计算", "数字经济", "数据要素", "区块链")),
    ("机器人", ("机器人", "人形机器人", "减速器", "工业母机", "机床", "丝杠")),
    ("半导体", ("半导体", "芯片", "存储", "内存", "pcb", "被动元件", "光刻", "先进封装", "晶圆", "元器件", "面板", "led", "印制电路", "igbt")),
    # 裸词 ar/vr 会误吸 CAR-T 等：AR/VR 板用“眼镜/虚拟现实”等整词承接
    ("消费电子", ("消费电子", "苹果", "手机", "可穿戴", "智能音箱", "虚拟现实", "元宇宙", "ar概念", "vr概念", "眼镜", "折叠屏", "耳机", "智能穿戴")),
    ("军工", ("军工", "航天", "航空", "无人机", "大飞机", "船舶", "国防", "商业航天")),
    ("光伏", ("光伏", "硅片", "硅料", "逆变器", "topcon", "hjt", "组件")),
    ("锂电池", ("锂电池", "电池", "电解液", "固态电池", "正极", "负极", "锂矿")),
    ("新能源汽车", ("新能源汽车", "新能源车", "智能驾驶", "自动驾驶", "汽车零部件", "乘用车", "商用车", "汽车整车", "汽车")),
    ("储能", ("储能",)),
    # 风电并入电力：全市场无风电主题 ETF（有指数无跟踪产品），电力/绿电 ETF 承接
    ("电力", ("电力", "电网", "特高压", "虚拟电厂", "核电", "水电", "火电", "绿电", "充电桩", "风电", "风机", "海风", "海上风电")),
    ("证券", ("证券", "券商", "多元金融")),
    ("银行", ("银行",)),
    ("保险", ("保险", "保费")),
    ("房地产", ("房地产", "地产", "物业")),
    ("建材", ("建材", "水泥", "玻璃", "装修")),
    ("交通运输", ("交通运输", "物流", "港口", "机场", "航运", "铁路", "高速公路")),
    ("环保", ("环保", "水务", "固废", "污水")),
    ("游戏", ("游戏", "电竞")),
    ("传媒", ("传媒", "影视", "广告", "出版", "短剧")),
    ("旅游", ("旅游", "酒店", "景区", "免税")),
    ("消费", ("消费", "零售", "商业百货")),
)

# 异构家族（资源周期/金融地产）不设默认：煤炭/黄金/稀土各有专属 ETF，
# 一个默认键会把完全不同的资金证据挂到同一张 ETF 上，宁可留空也不硬凑。
_FAMILY_ETF_SECTOR_DEFAULTS: dict[str, str] = {
    "通信算力": "通信",
    "半导体电子": "半导体",
    "医药医疗": "医药",
    "军工航天": "军工",
    "汽车": "新能源汽车",
    "新能源电力": "电力",
    "消费白酒": "食品饮料",
    "基建制造": "机器人",
}


def _surrogate_etf_sector(sector: str) -> tuple[str, str] | None:
    """返回 (标准行业键, 匹配方式 theme|family)；都 miss 才返回 None。"""
    normalized = str(sector or "").strip().lower()
    if normalized:
        for canonical, keywords in _BOARD_ETF_SECTOR_RULES:
            if any(keyword in normalized for keyword in keywords):
                return canonical, "theme"
    fallback = _FAMILY_ETF_SECTOR_DEFAULTS.get(_family_of(sector))
    if fallback:
        return fallback, "family"
    return None


def _direct_overlap_key(item: dict) -> str:
    # 2026-12-09 L2 进化审单源收敛：复用 sector_family.canonical_overlap_key，
    # 统一折叠「芯片概念/半导体概念→半导体」「黄金概念→黄金」等克隆板
    sector = str(item.get("sector") or "").strip()
    mapped = _DIRECT_OVERLAP_ALIASES.get(sector, sector)
    return _canonical_overlap_key(mapped)


def _direct_representative_rank(item: dict) -> tuple[int, int, int]:
    completeness = sum(
        _f(item.get(field)) is not None
        for field in ("pct_chg", "up_ratio", "today_net_yi", "five_day_net_yi")
    )
    return completeness, int(not item.get("is_dynamic")), int(bool(item.get("board_code")))


def _collapse_overlapping_direct_items(items: list[dict]) -> list[dict]:
    """Keep one non-additive representative for overlapping execution boards."""
    representatives: dict[str, dict] = {}
    order: list[str] = []
    for item in items:
        key = _direct_overlap_key(item)
        if key not in representatives:
            representatives[key] = item
            order.append(key)
            continue
        if _direct_representative_rank(item) > _direct_representative_rank(representatives[key]):
            representatives[key] = item
    return [representatives[key] for key in order]


# ---------------- 判词状态机（shared.ts buildDecisionItems 的逐条移植） ----------------

def _rotation_relative_strength_5d(item: dict | None) -> float | None:
    if not item:
        return None
    days = [
        day for day in (item.get("days") or [])
        if _f(day.get("sector_pct")) is not None and _f(day.get("all_a_pct")) is not None
    ][-5:]
    if len(days) < 5:
        return None
    sector_return = 1.0
    all_a_return = 1.0
    for day in days:
        sector_return *= 1 + _f(day.get("sector_pct")) / 100
        all_a_return *= 1 + _f(day.get("all_a_pct")) / 100
    return round((sector_return - all_a_return) * 100, 2)


def _resolve_camp(rotation: dict | None, direct: dict | None, repair: dict | None) -> str:
    if rotation and rotation.get("side") == "technology":
        return "technology"
    if rotation and rotation.get("side") == "defense":
        return "defense"
    if direct and direct.get("side") == "technology":
        return "technology"
    if direct and direct.get("side") == "defense":
        return "defense"
    if repair and repair.get("role") == "科技":
        return "technology"
    if repair and repair.get("role") == "防守":
        return "defense"
    return "other"


def build_decision_states(
    validation_items: list[dict],
    rotation_overview: dict | None,
    repair_overview: dict | None,
    direct_fallback: dict | None = None,
    market_phase: str | None = None,
    regime_phase: str | None = None,
    *,
    phase_gate_failed: bool = False,
) -> list[dict]:
    """与原 TS 判词瀑布逐分支等价；输出各板块判词与证据数值。

    ``market_phase``/``regime_phase`` 来自大盘判词（情绪相位键 + 趋势环境中文标签），
    驱动 L1 相位门：非主升相位不发「共振确认」。
    # 2026-12-09 L2 进化审 P0-4：线上调用传入 phase_gate_failed=True 时严格 fail-closed
    （锁定不发主线），仅兼容旧单测显式未传 phase 时保持默认放行。
    """
    rotation_items = [
        *((rotation_overview or {}).get("items") or []),
        *((rotation_overview or {}).get("defense_items") or []),
    ]
    rotation_by = {str(item.get("sector")): item for item in rotation_items}
    repair_items = (repair_overview or {}).get("items") or []
    repair_by = {str(item.get("sector")): item for item in repair_items}
    validation_by = {str(item.get("sector")): item for item in (validation_items or [])}
    # 历史日期时东财实时快照会返回 status=unavailable 的非空 dict，
    # 必须按状态判断而不是 truthiness，否则档案兜底永远不生效。
    rotation_direct = (rotation_overview or {}).get("direct_sector_funds") or {}
    direct_snapshot = (
        rotation_direct if rotation_direct.get("status") in ("ready", "partial", "degraded")
        else (direct_fallback or rotation_direct)
    )
    # 2026-12-09 L2 进化审 P0-1：统一走 sector_family.is_broad_concept 单源过滤：
    # - 固定核心板（is_dynamic=False，含红利/消费）不再被统计正则误杀；
    # - 动态宽概念（回购计划/央国企改革/专精特新/股东户数增减/大盘成长等）全部踢出判词宇宙。
    direct_items = _collapse_overlapping_direct_items([
        item for item in (direct_snapshot.get("items") or [])
        if isinstance(item, dict)
        and item.get("taxonomy_level") != "child"
        and not _is_broad_concept(
            str(item.get("sector") or ""),
            is_dynamic=bool(item.get("is_dynamic")),
            board_kind=str(item.get("board_kind") or ""),
        )
        and (
            not bool(item.get("is_dynamic"))
            or not _is_statistical_sector(str(item.get("sector") or ""))
        )
    ])
    direct_by = {str(item.get("sector")): item for item in direct_items}

    # ETF 代表字典：标准行业键 → 代表 ETF（验证源优先 5 日口径，低位修复源补缺 3 日口径），
    # 供概念板块代理匹配（板名对不上标准行业键时按主题/家族挂对应 ETF）
    etf_reps: dict[str, dict] = {}
    for row in validation_items or []:
        key = str((row or {}).get("sector") or "")
        if key and key not in etf_reps and str((row or {}).get("ts_code") or ""):
            etf_reps[key] = {
                "ts_code": str(row.get("ts_code")),
                "name": str(row.get("name") or ""),
                "flow_yi": row.get("etf_net_inflow_5d_yi"),
                "window": "5日",
            }
    for row in repair_items:
        key = str((row or {}).get("sector") or "")
        if key and key not in etf_reps and str((row or {}).get("ts_code") or ""):
            etf_reps[key] = {
                "ts_code": str(row.get("ts_code")),
                "name": str(row.get("name") or ""),
                "flow_yi": row.get("flow_3d_yi"),
                "window": "3日",
            }

    # Execution decisions are actual-board decisions. ETF and stock-level
    # evidence may validate a matching board, but cannot create a board row.
    sectors = [str(item.get("sector")) for item in direct_items if item.get("sector")]

    # L1 相位门 + L2 规模门预扫描：主升相位解锁后，也只给 5 日主力净额最强的
    # 头部板块（前 _MAINLINE_SCALE_TOP_N）发主线，其余降「主线酝酿」
    phase_known = market_phase is not None or regime_phase is not None
    if phase_gate_failed:
        mainline_unlocked = False
    else:
        mainline_unlocked = (
            market_phase in _MAINLINE_UNLOCK_PHASES
            or regime_phase in _MAINLINE_UNLOCK_REGIMES
        )
        if not phase_known:
            mainline_unlocked = True
    mainline_scale_floor = None
    if mainline_unlocked:
        inflow_candidates = sorted(
            (
                (sector, _f((direct_by.get(sector) or {}).get("five_day_net_yi")) or 0.0)
                for sector in sectors
                if str((direct_by.get(sector) or {}).get("state") or "") == "sustained_inflow"
                and not _is_haven_board(sector)
            ),
            key=lambda pair: pair[1],
            reverse=True,
        )
        if len(inflow_candidates) > _MAINLINE_SCALE_TOP_N:
            mainline_scale_floor = inflow_candidates[_MAINLINE_SCALE_TOP_N - 1][1]

    results = []
    for sector in sectors:
        item = validation_by.get(sector)
        rotation = rotation_by.get(sector)
        repair = repair_by.get(sector)
        direct = direct_by.get(sector)
        camp = _resolve_camp(rotation, direct, repair)
        camp_label = "科技" if camp == "technology" else "防守" if camp == "defense" else "其他"

        current_sector_pct = next(
            (v for v in (
                _f(direct.get("pct_chg")) if direct else None,
                _f(rotation.get("latest_sector_pct")) if rotation else None,
                _f(repair.get("sector_pct")) if repair else None,
                _f(item.get("sector_pct_chg")) if item else None,
            ) if v is not None), None,
        )
        current_breadth = next(
            (v for v in (
                _f(direct.get("up_ratio")) if direct else None,
                _f(rotation.get("latest_up_ratio")) if rotation else None,
                _f(repair.get("sector_up_ratio")) if repair else None,
                _f(item.get("sector_up_ratio")) if item else None,
            ) if v is not None), None,
        )
        large_order_net_yi = next(
            (v for v in (
                _f(rotation.get("latest_large_order_net_yi")) if rotation else None,
                _f(repair.get("large_order_net_yi")) if repair else None,
            ) if v is not None), None,
        )
        large_order_net_ratio = next(
            (v for v in (
                _f(rotation.get("latest_large_order_net_ratio")) if rotation else None,
                _f(repair.get("large_order_net_ratio")) if repair else None,
            ) if v is not None), None,
        )
        direct_today = _f(direct.get("today_net_yi")) if direct else None
        direct_five = _f(direct.get("five_day_net_yi")) if direct else None
        recent_etf_flow = next(
            (v for v in (
                _f(rotation.get("recent_3d_flow_yi")) if rotation else None,
                _f(repair.get("flow_3d_yi")) if repair else None,
                _f(item.get("etf_net_inflow_5d_yi")) if item else None,
            ) if v is not None), None,
        )
        etf_flow_window = "3日" if (rotation or repair) else "5日"
        etf_code = str((item or {}).get("ts_code") or (repair or {}).get("ts_code") or "")
        etf_name = str((item or {}).get("name") or (repair or {}).get("name") or "")
        etf_match = "exact" if etf_code else ""
        if not etf_code:
            surrogate = _surrogate_etf_sector(sector)
            rep = etf_reps.get(surrogate[0]) if surrogate else None
            if rep:
                etf_code = rep["ts_code"]
                etf_name = rep["name"]
                etf_match = surrogate[1]
                if recent_etf_flow is None:
                    recent_etf_flow = _f(rep.get("flow_yi"))
                if not (rotation or repair):
                    etf_flow_window = rep["window"]
        relative_strength = (
            _f(item.get("relative_strength_5d")) if item and _f(item.get("relative_strength_5d")) is not None
            else _rotation_relative_strength_5d(rotation)
        )
        direct_state = str(direct.get("state") or "") if direct else ""
        structure_state = str(direct.get("structure_state") or "") if direct else ""
        amount_yi = _f(direct.get("amount_yi")) if direct else None

        state, label = "watch", "等待确认"
        if structure_state in ("localized_lead", "divergent"):
            state, label = "absorption", str(direct.get("structure_label") or "内部分化")
        elif direct_state in ("active_retreat", "persistent_outflow"):
            state, label = "retreat", "主动撤退"
        elif direct_state == "profit_taking":
            state, label = "distribution", "冲高兑现"
        elif direct_state == "passive_absorption":
            state, label = "absorption", "被动承接"
        elif direct_state == "sustained_inflow":
            if _is_haven_board(sector):
                # L3：避险阵营走强是 risk-off 行为，永不领主线称号
                state, label = "reflow", "避险强势"
            elif mainline_unlocked and (mainline_scale_floor is None or (direct_five or 0.0) >= mainline_scale_floor):
                state, label = "mainline", "共振确认"
            elif mainline_unlocked or market_phase == "ferment":
                # 主升相位但规模不够 / 发酵相位：主线在酝酿，未到发称号的时候
                state, label = "reflow", "主线酝酿"
            else:
                # L1：修复/分歧/退潮/冰点相位不给主线称号——修复期天天有主线
                # 等于没有主线（2026-08-21 拍板收紧）
                state, label = "reflow", "轮动强势"
        elif direct_state == "active_reflow":
            state, label = "reflow", "主动回流"

        def _flow_text(value: float | None) -> str:
            return "--" if value is None else f"{'+' if value > 0 else ''}{value:.1f}亿"

        def _signed_text(value: float | None) -> str:
            return "--" if value is None else f"{'+' if value > 0 else ''}{value:.2f}%"

        direct_evidence = (
            f" · 板块主力今日{_flow_text(direct_today)}/5日{_flow_text(direct_five)}" if direct else ""
        )
        evidence = (
            f"今日{_signed_text(current_sector_pct)}"
            f" · 上涨{'--' if current_breadth is None else f'{current_breadth:.0f}%'}"
            f" · 大单{_flow_text(large_order_net_yi)}{direct_evidence}"
        )

        results.append({
            "sector": sector,
            "ts_code": str((item or {}).get("ts_code") or (repair or {}).get("ts_code") or ""),
            "name": str(direct.get("board_name") or sector),
            "etf_code": etf_code,
            "etf_name": etf_name,
            "etf_match": etf_match,
            "camp": camp,
            "camp_label": camp_label,
            "decision_state": state,
            "decision_label": label,
            # L3 避险标记：前端/摘要可用于 risk-off 提示（避险强≠主线）
            "haven_board": _is_haven_board(sector),
            "evidence": evidence,
            "board_code": str(direct.get("board_code") or "") if direct else "",
            "board_kind": str(direct.get("board_kind") or "") if direct else "",
            "is_dynamic": bool(direct.get("is_dynamic")) if direct else False,
            "data_basis": "actual_board",
            "relative_strength_5d": relative_strength,
            "current_sector_pct": current_sector_pct,
            "current_breadth": current_breadth,
            "large_order_net_yi": large_order_net_yi,
            "large_order_net_ratio": large_order_net_ratio,
            "direct_today_net_yi": direct_today,
            "direct_five_day_net_yi": direct_five,
            "direct_flow_rate_pct": _f(direct.get("flow_rate_pct")),
            # 5日净额/当日成交额（%）：无量纲资金外流率，方向排序的单一事实源
            # （绝对净额让巨型板块靠体量霸榜、纯比率让小成交板块抢跑，消费方按判词梯队+此率排同级）
            "flow_rate_5d_pct": (
                round(direct_five / amount_yi * 100, 2)
                if direct_five is not None and amount_yi else None
            ),
            "recent_etf_flow_yi": recent_etf_flow,
            "etf_flow_window": etf_flow_window,
            "amount_yi": amount_yi,
            "direct_ten_day_net_yi": _f(direct.get("ten_day_net_yi")) if direct else None,
            "direct_state": direct_state,
            "direct_state_label": str(direct.get("state_label") or ""),
            "direct_lifecycle": str(direct.get("lifecycle") or ""),
            "direct_lifecycle_label": str(direct.get("lifecycle_label") or ""),
            "direct_score": _f(direct.get("score")),
            "flow_trend_label": str(
                (item or {}).get("flow_trend_label")
                or (rotation or {}).get("state_label")
                or (repair or {}).get("stage_label")
                or "等待更多数据"
            ),
        })
    return results


# ---------------- 落库与生命周期 ----------------

_EXTRA_COLUMNS = {
    "board_code": "TEXT DEFAULT ''",
    "evidence": "TEXT DEFAULT ''",
    "relative_strength_5d": "REAL",
    "sector_pct": "REAL",
    "breadth": "REAL",
    "large_order_net_yi": "REAL",
    "large_order_net_ratio": "REAL",
    "today_net_yi": "REAL",
    "five_day_net_yi": "REAL",
    "etf_flow_yi": "REAL",
    "amount_yi": "REAL",
    "source": "TEXT DEFAULT 'live'",
    "family": "TEXT DEFAULT ''",
}

_family_migration_done = False


def _migrate_family_storage(conn) -> None:
    """一次性迁移：统计板脏行清理 + 家族列回填 + 历史板块判词信号按家族收敛。

    - 统计/风格板（小盘成长、昨日连板等）在剔除过滤上线前曾 upsert 落库，
      且按板块 upsert 不清旧账，必须物理删除，否则今日界面上仍挂假判词。
    - 同一交易日同家族的多条板块判词信号（13 条医药共振=13 条信号）收敛为
      代表板一条，历史战绩样本才与家族口径一致。
    """
    global _family_migration_done
    if _family_migration_done:
        return
    sectors = [
        str(row[0]) for row in conn.execute(
            "SELECT DISTINCT sector FROM sector_decision_history"
        ).fetchall()
    ]
    dirty = [sector for sector in sectors if _is_statistical_sector(sector)]
    if dirty:
        placeholders = ",".join("?" for _ in dirty)
        conn.execute(
            f"DELETE FROM sector_decision_history WHERE sector IN ({placeholders})",
            dirty,
        )
        try:
            conn.execute(
                f"""DELETE FROM radar_signals
                    WHERE signal_type='decision_verdict' AND sector IN ({placeholders})""",
                dirty,
            )
        except sqlite3.OperationalError:
            pass
    stale = [sector for sector in sectors if sector not in set(dirty)]
    if stale:
        conn.executemany(
            "UPDATE sector_decision_history SET family=? WHERE sector=? AND family=''",
            [(_family_of(sector), sector) for sector in stale],
        )
    try:
        verdict_rows = conn.execute(
            """SELECT id, ts_code, sector, signal_date FROM radar_signals
               WHERE signal_type='decision_verdict' AND ts_code LIKE 'VERDICT:%'"""
        ).fetchall()
    except sqlite3.OperationalError:
        verdict_rows = []
    if verdict_rows:
        fam_rows = conn.execute(
            """SELECT signal_date, sector FROM radar_signals
               WHERE signal_type='decision_verdict' AND ts_code LIKE 'VERDICTFAM:%'"""
        ).fetchall()
        existing_fam: set[tuple[str, str]] = set()
        for row in fam_rows:
            sector = str(row[1] or "")
            if sector and not _is_statistical_sector(sector):
                existing_fam.add((str(row[0] or ""), _family_of(sector)))
        by_day_family: dict[tuple[str, str], list[tuple[int, str, str]]] = {}
        for row in verdict_rows:
            sector = str(row[2] or "")
            if not sector or _is_statistical_sector(sector):
                continue
            by_day_family.setdefault(
                (str(row[3] or ""), _family_of(sector)), [],
            ).append((int(row[0]), str(row[1] or ""), sector))
        collapse_ids: list[int] = []
        for (day, family), members in by_day_family.items():
            if (day, family) in existing_fam:
                # 家族信号已由新引擎写过（如迁移后旧进程又补写板块级信号）：
                # 全部按重复清除，保留新口径
                collapse_ids.extend(member[0] for member in members)
                continue
            # 保留 id 最大（最新一次写入）的为代表信号，其余删除；
            # ts_code 前缀统一改为 VERDICTFAM 标记家族口径，避免重复迁移
            members.sort()
            keeper = members[-1]
            conn.execute(
                "UPDATE radar_signals SET ts_code=? WHERE id=?",
                (f"VERDICTFAM:{keeper[1].split(':', 1)[-1]}", keeper[0]),
            )
            collapse_ids.extend(member[0] for member in members[:-1])
        if collapse_ids:
            placeholders = ",".join("?" for _ in collapse_ids)
            conn.execute(f"DELETE FROM radar_signals WHERE id IN ({placeholders})", collapse_ids)
    _family_migration_done = True


def _ensure_storage() -> None:
    import sector_lifecycle

    sector_lifecycle._ensure_storage()
    import db

    with closing(db_get_conn()) as conn:
        db.ensure_columns(conn, "sector_decision_history", _EXTRA_COLUMNS)
        conn.commit()
        _migrate_family_storage(conn)
        conn.commit()


def persist_decision_states(trade_date: str, states: list[dict], source: str = "live") -> int:
    _ensure_storage()
    rows = [
        (
            trade_date, item["sector"], item["decision_state"], item["decision_label"],
            item["camp"], item.get("board_code") or "", item.get("evidence") or "",
            item.get("relative_strength_5d"), item.get("current_sector_pct"),
            item.get("current_breadth"), item.get("large_order_net_yi"),
            item.get("large_order_net_ratio"), item.get("direct_today_net_yi"),
            item.get("direct_five_day_net_yi"), item.get("recent_etf_flow_yi"),
            item.get("amount_yi"), source, _family_of(item["sector"]),
        )
        for item in states
    ]
    if not rows:
        return 0
    # 当日先删后插（单事务）：判词宇宙收缩（统计板剔除/别名折叠）后，
    # 按板块 upsert 会给旧板块留永不过期的残留行
    with closing(db_get_conn()) as conn:
        conn.execute("DELETE FROM sector_decision_history WHERE trade_date=?", (trade_date,))
        conn.executemany(
            """INSERT INTO sector_decision_history
               (trade_date, sector, decision_state, decision_label, camp, board_code,
                evidence, relative_strength_5d, sector_pct, breadth, large_order_net_yi,
                large_order_net_ratio, today_net_yi, five_day_net_yi, etf_flow_yi,
                amount_yi, source, family, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,datetime('now','localtime'))""",
            rows,
        )
        conn.commit()
    return len(rows)


def _load_history_rows(end_date: str, days: int = _LIFECYCLE_WINDOW_DAYS) -> list[dict]:
    _ensure_storage()
    with closing(db_get_conn()) as conn:
        dates = [
            str(row["trade_date"]) for row in conn.execute(
                """SELECT DISTINCT trade_date FROM sector_decision_history
                   WHERE trade_date <= ? ORDER BY trade_date DESC LIMIT ?""",
                (end_date, days),
            ).fetchall()
        ]
        if not dates:
            return []
        placeholders = ",".join("?" for _ in dates)
        rows = conn.execute(
            f"""SELECT * FROM sector_decision_history
                WHERE trade_date IN ({placeholders}) ORDER BY trade_date ASC""",
            dates,
        ).fetchall()
    return [dict(row) for row in rows]


def build_lifecycle(records: list[dict], current_date: str) -> dict | None:
    """sectorLifecycle.ts 的等价移植：主线第N天 / 首次分歧 / 退潮。"""
    ordered = sorted(
        (record for record in records if record["trade_date"] <= current_date),
        key=lambda record: record["trade_date"],
    )
    today_index = next(
        (index for index, record in enumerate(ordered) if record["trade_date"] == current_date),
        -1,
    )
    if today_index < 0:
        return None
    today = ordered[today_index]

    def run_ending_at(end_index: int) -> int:
        run = 0
        for index in range(end_index, -1, -1):
            if ordered[index]["decision_state"] != "mainline":
                break
            run += 1
        return run

    if today["decision_state"] == "mainline":
        run = run_ending_at(today_index)
        return {
            "stage": "mainline" if run >= 3 else "brewing",
            "label": f"主线第{run}天",
            "mainline_days": run,
            "start_date": ordered[today_index - run + 1]["trade_date"],
            "first_divergence": False,
        }
    previous_run = run_ending_at(today_index - 1) if today_index > 0 else 0
    if previous_run < 1:
        return None
    start_date = ordered[today_index - previous_run]["trade_date"]
    if today["decision_state"] in _DIVERGENCE_STATES:
        return {
            "stage": "divergence",
            "label": f"主线{previous_run}天后首次分歧",
            "mainline_days": previous_run,
            "start_date": start_date,
            "first_divergence": True,
        }
    if today["decision_state"] in _RETREAT_STATES:
        return {
            "stage": "retreat",
            "label": f"主线{previous_run}天后退潮",
            "mainline_days": previous_run,
            "start_date": start_date,
            "first_divergence": False,
        }
    return None


# ---------------- 分歧质检与退潮前兆 ----------------

def assess_divergence(today: dict, yesterday: dict | None) -> dict:
    """首次分歧日的良性/恶性质检：量、主力方向与广度三票。"""
    amount_today = _f(today.get("amount_yi"))
    amount_prev = _f((yesterday or {}).get("amount_yi"))
    amount_shrink = (
        amount_today is not None and amount_prev is not None and amount_today < amount_prev
    )
    net = _f(today.get("today_net_yi")) or 0.0
    ratio = _f(today.get("large_order_net_ratio"))
    breadth = _f(today.get("breadth")) or 0.0
    pct = _f(today.get("sector_pct")) or 0.0
    fund_ok = net >= 0 or (ratio is not None and ratio >= 0)
    if fund_ok and breadth >= 40 and (amount_shrink or pct > -2):
        quality, label = "benign", "良性分歧 · 可看分歧转一致"
    elif net < 0 and breadth < 40:
        quality, label = "malign", "恶性分歧 · 按退潮预案处理"
    else:
        quality, label = "neutral", "分歧观察 · 等次日承接"
    reasons = [
        f"{'缩量' if amount_shrink else '未缩量' if amount_prev is not None else '量能缺前值'}",
        f"主力{'+' if net >= 0 else ''}{net:.1f}亿",
        f"广度{breadth:.0f}%",
    ]
    return {"quality": quality, "label": label, "reasons": reasons}


def assess_retreat_warning(row: dict, intraday_outflow_yi: float | None) -> dict | None:
    """主线/回流板块的恶化信号计数：≥2 个给退潮前兆。"""
    signals = []
    five = _f(row.get("five_day_net_yi"))
    today_net = _f(row.get("today_net_yi"))
    ratio = _f(row.get("large_order_net_ratio"))
    etf = _f(row.get("etf_flow_yi"))
    if five is not None and five < 0:
        signals.append("5日主力转负")
    if today_net is not None and today_net < 0:
        signals.append(f"当日主力流出{abs(today_net):.1f}亿")
    if ratio is not None and ratio < 0:
        signals.append("大单主动占比转负")
    if etf is not None and etf < 0:
        signals.append(f"ETF资金流出{abs(etf):.1f}亿")
    if intraday_outflow_yi is not None and intraday_outflow_yi <= -_INTRADAY_OUTFLOW_ALERT_YI:
        signals.append(f"最近30分钟窗口流出{abs(intraday_outflow_yi):.1f}亿")
    if len(signals) < 2:
        return None
    return {"signal_count": len(signals), "reasons": signals}


# ---------------- 账本记录与战绩 ----------------

def _record_ledger_signal(
    conn, prefix: str, board_code: str, sector: str, camp_label: str,
    trade_date: str, stage: str, evidence: dict,
) -> None:
    conn.execute(
        """INSERT INTO radar_signals
           (ts_code, signal_type, instrument_type, board_code, name, sector, role,
            signal_date, stage, evidence, invalidation, snapshot_at, tradable)
           VALUES (?, 'decision_verdict', 'sector', ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
           ON CONFLICT(ts_code, signal_date) DO UPDATE SET
             signal_type='decision_verdict', instrument_type='sector',
             board_code=excluded.board_code, sector=excluded.sector,
             role=excluded.role, stage=excluded.stage,
             evidence=excluded.evidence, tradable=0,
             updated_at=datetime('now','localtime')""",
        (
            f"{prefix}:{board_code}", board_code, sector, sector, camp_label,
            trade_date, stage, json.dumps(evidence, ensure_ascii=False),
            "判词次日失效即按新判词处理", trade_date,
        ),
    )


def record_verdict_signals(trade_date: str, enriched: list[dict]) -> int:
    """把可操作判词（家族级）、分歧质检与退潮前兆记入账本，复用其超额评估。

    判词信号以家族为单位记账（同主题多板块=1 个仓位决策，不重复计数），
    挂在代表板上——超额评估按板块涨跌序列结算，代表板即实际可执行标的。
    分歧质检与退潮前兆保持逐板块：它们本来就是单板块的诊断证据。
    """
    # 第二道统计板防线：build_decision_states 入口已滤一次，这里再拦一道，
    # 防上游口径变化或新形态统计板（如「最近多板」「央视50_」）再漏网入库
    enriched = [
        item for item in enriched
        if not _is_statistical_sector(str(item.get("sector") or ""))
    ]

    recorded = 0
    with closing(db_get_conn()) as conn:
        # 当日先删后插：家族收敛迁移保留的旧信号与重算结果可能代表板不同，
        # 不清理会造成同日同家族双行
        conn.execute(
            """DELETE FROM radar_signals
               WHERE signal_type='decision_verdict'
                 AND signal_date=? AND ts_code LIKE 'VERDICTFAM:%'""",
            (trade_date,),
        )
        family_members: dict[str, list[dict]] = {}
        for item in enriched:
            family_members.setdefault(
                str(item.get("family") or "") or _family_of(item["sector"]), [],
            ).append(item)
        for family, members in family_members.items():
            # 伞/属性伪家族不产生 VERDICTFAM 镜像信号（2026-09-04 拍板第11层：
            # 9/3、9/4 连续两晚审查实锤 超跌股/新材料/央国企改革 落伞信号行，
            # 与 get_family_verdict_map / radar_ledger 的过滤口径对齐）
            import concept_overlay as _co_umb

            if family and _co_umb.is_umbrella_concept(family):
                continue
            # 家族判词直接用 enrich_states 的收敛结果（含 L2 名额降级）：
            # 此处若重算，名额降级的家族会绕过配额重新以 mainline 入账
            family_state = next(
                (str(member.get("family_state") or "") for member in members if member.get("family_state")),
                "",
            )
            family_direction = next(
                (str(member.get("family_direction") or "") for member in members if member.get("family_direction")),
                "",
            )
            verdict = (
                {"direction": family_direction, "state": family_state}
                if family_state and family_direction
                else _family_verdict([member["decision_state"] for member in members])
            )
            if verdict is None:
                continue
            representative = _family_representative(members, verdict["direction"])
            if representative is None:
                continue
            board_code = str(representative.get("board_code") or "")
            if not board_code:
                continue
            lifecycle = representative.get("lifecycle") or {}
            _record_ledger_signal(
                conn, "VERDICTFAM", board_code, representative["sector"],
                representative["camp_label"], trade_date, verdict["state"],
                {
                    "family": family,
                    "decision_label": STATE_LABELS.get(verdict["state"], verdict["state"]),
                    "member_count": len(members),
                    "members": [member["sector"] for member in members],
                    "representative": representative["sector"],
                    "lifecycle_day": lifecycle.get("mainline_days") if verdict["state"] == "mainline" else None,
                },
            )
            recorded += 1
        for item in enriched:
            board_code = str(item.get("board_code") or "")
            if not board_code:
                continue
            lifecycle = item.get("lifecycle") or {}
            divergence = item.get("divergence_check")
            if divergence and divergence["quality"] in ("benign", "malign"):
                _record_ledger_signal(
                    conn, "DIVQC", board_code, item["sector"], item["camp_label"],
                    trade_date, f"divergence_{divergence['quality']}",
                    {"reasons": divergence["reasons"], "mainline_days": lifecycle.get("mainline_days")},
                )
                recorded += 1
            warning = item.get("retreat_warning")
            if warning:
                _record_ledger_signal(
                    conn, "RETWARN", board_code, item["sector"], item["camp_label"],
                    trade_date, "retreat_warning",
                    {"reasons": warning["reasons"]},
                )
                recorded += 1
        conn.commit()
    return recorded


def _mainline_bucket(day) -> str:
    try:
        value = int(day)
    except (TypeError, ValueError):
        return "全部"
    if value <= 2:
        return "第1-2天"
    if value <= 5:
        return "第3-5天"
    return "第6天+"


def get_verdict_stats() -> list[dict]:
    """判词战绩：沪深300超额口径，主线按生命周期天数分桶，样本不足不给胜率。"""
    from db import get_conn

    _ensure_storage()
    with closing(get_conn()) as conn:
        rows = conn.execute(
            """SELECT ts_code, stage, evidence, next_day_excess_pct, end_excess_pct
               FROM radar_signals
               WHERE signal_type='decision_verdict'
                 AND next_day_excess_pct IS NOT NULL""",
        ).fetchall()
    groups: dict[tuple[str, str], dict] = {}
    for row in rows:
        stage = str(row["stage"] or "")
        prefix = str(row["ts_code"] or "").split(":", 1)[0]
        if prefix in ("VERDICT", "VERDICTFAM") and stage == "mainline":
            try:
                day = (json.loads(row["evidence"] or "{}") or {}).get("lifecycle_day")
            except (TypeError, json.JSONDecodeError):
                day = None
            bucket = _mainline_bucket(day)
        else:
            bucket = "全部"
        entry = groups.setdefault((stage, bucket), {"t1": [], "t5": []})
        entry["t1"].append(float(row["next_day_excess_pct"]))
        if row["end_excess_pct"] is not None:
            entry["t5"].append(float(row["end_excess_pct"]))
    stage_labels = {
        **STATE_LABELS,
        "divergence_benign": "良性分歧", "divergence_malign": "恶性分歧",
        "retreat_warning": "退潮前兆",
    }
    stats = []
    for (stage, bucket), entry in sorted(groups.items()):
        sample = len(entry["t1"])
        win_rate = (
            round(sum(1 for value in entry["t1"] if value > 0) / sample * 100, 1)
            if sample >= _MIN_SAMPLES_FOR_WINRATE else None
        )
        stats.append({
            "stage": stage,
            "stage_label": stage_labels.get(stage, stage),
            "bucket": bucket,
            "sample_count": sample,
            "avg_t1_excess_pct": round(sum(entry["t1"]) / sample, 2) if sample else None,
            "t1_win_rate_pct": win_rate,
            "win_rate_note": None if win_rate is not None else f"样本{sample}次，不足{_MIN_SAMPLES_FOR_WINRATE}次不给胜率",
            "avg_t5_excess_pct": (
                round(sum(entry["t5"]) / len(entry["t5"]), 2) if entry["t5"] else None
            ),
        })
    return stats


_BULLISH_LEDGER_STATES = {"mainline", "reflow", "repair"}

# |今日涨跌|≤该阈值记平，不计入命中率分母：板块日内噪声远大于此，符号翻转无信息量
_NEUTRAL_BAND_PCT = 0.5


def _audit_outcome(direction: str, today_pct: float | None) -> tuple[bool | None, str]:
    """符号验收含中性带：平不计分母，无数据待出。"""
    if today_pct is None:
        return None, "pending"
    if abs(float(today_pct)) <= _NEUTRAL_BAND_PCT:
        return None, "flat"
    hit = today_pct > 0 if direction == "bullish" else today_pct < 0
    return hit, "hit" if hit else "miss"


def _verdict_audit(trade_date: str, live_pct_by_sector: dict[str, float | None]) -> dict:
    """昨日可操作判词 vs 今日实际：家族级对照与命中汇总，供验收卡呈现。

    验收单位=主题家族（同主题多板块是 1 个仓位决策，不是 N 个独立样本）：
    家族方向由成员加权多数决定，代表板（胜方成交额最大者）的今日涨跌结算输赢，
    成员明细折叠在下钻里。今日涨跌优先取收盘落库行；盘中闸门下当日未落库时
    回退实时判词数值（标注 pending_close），收盘后自动转为正式口径。
    命中按看多/看空与状态分列，各附当日视野基准（板块涨/跌占比）——
    命中率对照基准才有意义，否则只是市场 beta 的复读。
    """
    history = _load_history_rows(trade_date, days=3)
    previous_date = next(
        (str(row["trade_date"]) for row in reversed(history) if str(row["trade_date"]) < trade_date),
        None,
    )
    if not previous_date:
        return {
            "trade_date": trade_date,
            "previous_date": None, "rows": [], "hit_count": 0, "total": 0,
            "hit_rate_pct": None, "by_state": [], "pending_close": False,
        }
    today_rows = {
        str(row["sector"]): row
        for row in history if str(row["trade_date"]) == trade_date
    }
    pending_close = len(today_rows) == 0
    board_rows = []
    for row in history:
        if str(row["trade_date"]) != previous_date or row["decision_state"] not in _LEDGER_STATES:
            continue
        if _is_statistical_sector(str(row["sector"])):
            continue
        sector = str(row["sector"])
        today_row = today_rows.get(sector)
        if today_row and today_row["sector_pct"] is not None:
            today_pct: float | None = today_row["sector_pct"]
            pct_source = "history"
        else:
            today_pct = live_pct_by_sector.get(sector)
            pct_source = "live"
        bullish = row["decision_state"] in _BULLISH_LEDGER_STATES
        direction = "bullish" if bullish else "bearish"
        hit, outcome = _audit_outcome(direction, today_pct)
        board_rows.append({
            "sector": sector,
            "board_code": str(row["board_code"] or ""),
            "family": str(row["family"] or "") or _family_of(sector),
            "amount_yi": _f(row["amount_yi"]),
            "state": row["decision_state"],
            "state_label": row["decision_label"] or STATE_LABELS.get(row["decision_state"], row["decision_state"]),
            "direction": direction,
            "previous_pct": row["sector_pct"],
            "today_pct": today_pct,
            "pct_source": pct_source,
            "hit": hit,
            "outcome": outcome,
            "today_state": today_row["decision_state"] if today_row else None,
            "today_state_label": today_row["decision_label"] if today_row else None,
        })
    # 退场板块补价：板块掉出今日快照（活跃度不足）时按东财板块行情结算；
    # 仅对最新交易日生效，历史回看不用今日行情追认历史。
    if board_rows:
        try:
            import tushare_client as tc
            compact = tc.resolve_trade_date(None)
            latest_trade_date = f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"
        except Exception:
            latest_trade_date = None
        if trade_date == latest_trade_date:
            missing_codes = sorted({
                row["board_code"] for row in board_rows
                if row["today_pct"] is None and row["board_code"]
            })
            if missing_codes:
                try:
                    import market_sources
                    quotes = market_sources.get_board_pct_by_code(missing_codes)
                except Exception:
                    quotes = {}
                    logger.warning("退场板块补价失败，验收按待出处理", exc_info=True)
                for row in board_rows:
                    if row["today_pct"] is not None:
                        continue
                    pct = quotes.get(row["board_code"])
                    if pct is None:
                        continue
                    row["today_pct"] = round(float(pct), 2)
                    row["pct_source"] = "board_quote"
                    row["hit"], row["outcome"] = _audit_outcome(row["direction"], row["today_pct"])

    # ---- 家族聚合：N 个同主题板块 → 1 条家族判词，代表板结算 ----
    families: dict[str, list[dict]] = {}
    for row in board_rows:
        families.setdefault(row["family"], []).append(row)
    rows = []
    for family, members in families.items():
        verdict = _family_verdict([member["state"] for member in members])
        if verdict is None:
            # 家族内部多空平票=分歧，不构成可操作判词，也不进验收
            continue
        representative = _family_representative(members, verdict["direction"]) or members[0]
        rows.append({
            "family": family,
            "representative": representative["sector"],
            "board_code": representative["board_code"],
            "member_count": len(members),
            "members": [
                {key: member[key] for key in (
                    "sector", "board_code", "state", "state_label", "direction",
                    "previous_pct", "today_pct", "pct_source", "hit", "outcome",
                    "today_state", "today_state_label",
                )}
                for member in members
            ],
            "state": verdict["state"],
            "state_label": STATE_LABELS.get(verdict["state"], verdict["state"]),
            "direction": verdict["direction"],
            "previous_pct": representative["previous_pct"],
            "today_pct": representative["today_pct"],
            "pct_source": representative["pct_source"],
            "hit": representative["hit"],
            "outcome": representative["outcome"],
            "today_state": representative["today_state"],
            "today_state_label": representative["today_state_label"],
        })
    scored = [item for item in rows if item["outcome"] in ("hit", "miss")]

    def _split_rate(direction: str) -> dict:
        subset = [item for item in scored if item["direction"] == direction]
        hits = sum(1 for item in subset if item["outcome"] == "hit")
        return {
            "scored": len(subset),
            "hits": hits,
            "hit_rate_pct": round(hits / len(subset) * 100, 1) if subset else None,
        }

    # 按状态分列：共振/回流/修复/兑现/撤退各自的命中率，对照同方向基准——
    # 哪类判词有真含金量、哪类是行情复读，让数字自己持续作证，不预写结论
    by_state = []
    for state in ("mainline", "reflow", "repair", "distribution", "retreat"):
        subset = [item for item in scored if item["state"] == state]
        if not subset:
            continue
        hits = sum(1 for item in subset if item["outcome"] == "hit")
        by_state.append({
            "state": state,
            "state_label": STATE_LABELS.get(state, state),
            "direction": "bullish" if state in _BULLISH_LEDGER_STATES else "bearish",
            "scored": len(subset),
            "hits": hits,
            "hit_rate_pct": round(hits / len(subset) * 100, 1),
        })

    # 当日视野基准：今日落库板块涨跌占比（盘中回退实时值）。
    # 看多命中率对照上涨占比、看空对照下跌占比，剥离当日市场环境。
    baseline_pct: dict[str, float] = {
        str(name): float(item["sector_pct"])
        for name, item in today_rows.items() if item["sector_pct"] is not None
    }
    for name, value in live_pct_by_sector.items():
        if value is not None and name not in baseline_pct:
            baseline_pct[name] = float(value)
    baseline_values = list(baseline_pct.values())
    baseline_count = len(baseline_values)
    baseline_up_pct = (
        round(sum(1 for value in baseline_values if value > 0) / baseline_count * 100, 1)
        if baseline_count else None
    )
    baseline_down_pct = (
        round(sum(1 for value in baseline_values if value < 0) / baseline_count * 100, 1)
        if baseline_count else None
    )

    hit_count = sum(1 for item in scored if item["outcome"] == "hit")
    rows.sort(key=lambda item: (
        item["hit"] is not True,
        -(item["today_pct"] if item["today_pct"] is not None else -9999.0),
    ))
    return {
        "trade_date": trade_date,
        "previous_date": previous_date,
        "rows": rows,
        "hit_count": hit_count,
        "total": len(scored),
        "hit_rate_pct": round(hit_count / len(scored) * 100, 1) if scored else None,
        "bull": _split_rate("bullish"),
        "bear": _split_rate("bearish"),
        "by_state": by_state,
        "neutral_count": sum(1 for item in rows if item["outcome"] == "flat"),
        "baseline_count": baseline_count,
        "baseline_up_pct": baseline_up_pct,
        "baseline_down_pct": baseline_down_pct,
        "pending_close": pending_close,
    }


def evaluate_verdict_signals(hold_days: int = 5) -> int:
    """用本地板块涨跌序列评估判词信号（T+1..T+5 与沪深300超额）。

    外部板块K线接口在当前网络环境不可用；sector_decision_history 回填后
    自带每日 sector_pct，评估完全离线可算，口径与账本其余信号一致。
    """
    import radar_ledger as rl
    from db import get_conn

    _ensure_storage()
    with closing(get_conn()) as conn:
        pct_rows = conn.execute(
            """SELECT trade_date, sector, sector_pct FROM sector_decision_history
               WHERE sector_pct IS NOT NULL ORDER BY trade_date ASC""",
        ).fetchall()
        pending = [
            dict(row) for row in conn.execute(
                """SELECT id, ts_code, sector, signal_date, day_returns, day_excess, settled
                   FROM radar_signals
                   WHERE signal_type IN ('decision_verdict', 'contrarian_mainline')
                     AND settled=0""",
            ).fetchall()
        ]
    if not pending:
        return 0
    series: dict[str, list[tuple[str, float]]] = {}
    for row in pct_rows:
        series.setdefault(str(row["sector"]), []).append(
            (str(row["trade_date"]), float(row["sector_pct"])),
        )
    benchmark = rl._benchmark_by_date(rl.RADAR_BENCHMARK)
    calendar = sorted(benchmark)
    today_iso = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    updates = []
    for signal in pending:
        sector_series = series.get(str(signal["sector"]), [])
        sector_by_date = {d: pct for d, pct in sector_series}
        signal_date = str(signal["signal_date"])
        # 2026-12-08 进化审 Wave 3（对齐 radar_ledger.evaluate_sector_mainline_signals）：
        # 严格按基准交易日历取信号日后连续 hold_days 个交易日；遇板块非活跃缺日即停算，
        # 严禁跨数周空档把稀疏活跃日压缩连乘成「5日收益」并拿远期沪深300相减虚增超额；
        # 基准收盘精确查当日（benchmark.get），禁用 _lookup_close 借前日价。
        expected_dates = [d for d in calendar if d > signal_date][:hold_days]
        if not expected_dates:
            continue
        day_returns: list[float] = []
        day_excess: list[float] = []
        cumulative = 1.0
        bench_base = benchmark.get(signal_date)
        benchmark_ok = bool(bench_base and bench_base > 0)
        for pct_date in expected_dates:
            pct = sector_by_date.get(pct_date)
            if pct is None:
                break
            cumulative *= 1 + pct / 100
            value = round((cumulative - 1) * 100, 2)
            day_returns.append(value)
            if benchmark_ok:
                bench_close = benchmark.get(pct_date)
                if bench_close and bench_close > 0:
                    bench_ret = (bench_close - bench_base) / bench_base * 100
                    day_excess.append(round(value - bench_ret, 2))
                else:
                    benchmark_ok = False
        if not benchmark_ok or len(day_excess) != len(day_returns):
            day_excess = []
        if not day_returns:
            continue
        # 仅当连续 hold_days 个市场交易日全有板块记录才算完整结算（Wave 3 实证法庭硬契约：
        # 中间断档保持 settled=0 不混入满窗样本）；2026-12-22 进化审：与库内已有
        # day_returns/day_excess/settled 一致时跳过空写，消除历史断档重复重写。
        settled = len(day_returns) >= hold_days
        returns_json = json.dumps(day_returns, ensure_ascii=False)
        excess_json = json.dumps(day_excess, ensure_ascii=False)
        settled_flag = 1 if settled else 0
        if (
            signal.get("day_returns") == returns_json
            and signal.get("day_excess") == excess_json
            and int(signal.get("settled") or 0) == settled_flag
        ):
            continue
        max_drawdown = rl._max_drawdown_from_returns(day_returns)
        updates.append((
            returns_json,
            max(day_returns), day_returns[-1], day_returns[0],
            excess_json,
            max(day_excess) if day_excess else None,
            day_excess[-1] if day_excess else None,
            day_excess[0] if day_excess else None,
            max_drawdown, settled_flag, today_iso,
            # P0-2：sector_pct 累乘无开盘价 → t1 三列 NULL + 纯指数不可交易
            None, None, None, 0, signal["id"],
        ))
    if updates:
        rl._write_signal_updates(updates)
    return len(updates)


# ---------------- 输入采集（实时与回填共用生产函数） ----------------

def _gather_inputs(date_iso: str, backfill: bool = False) -> tuple[list[dict], dict | None, dict | None, dict | None]:
    """判词入参取数。三源互不依赖，并发拉取（2026-08-30 超时整改）：

    串行链冷缓存实测 49s（techflow-7d → etfs → overview 逐段相加），前端 20s
    即超时降级；并发后墙钟 = 最长单段。单源失败仍按原口径独立吞掉记日志。"""
    from concurrent.futures import ThreadPoolExecutor

    import tushare_client as tc

    def _rotation() -> dict | None:
        try:
            return tc.get_technology_flow_7d(date_iso)
        except Exception:
            logger.exception("decision_inputs_rotation_failed date=%s", date_iso)
            return None

    def _repair() -> dict | None:
        try:
            return tc.get_low_position_etfs(date_iso)
        except Exception:
            logger.exception("decision_inputs_repair_failed date=%s", date_iso)
            return None

    def _validation() -> list[dict]:
        if backfill:
            return []
        try:
            market = tc.get_market_overview(date_iso)
            return market.get("sector_flow_validation") or []
        except Exception:
            logger.exception("decision_inputs_market_failed date=%s", date_iso)
            return []

    with ThreadPoolExecutor(max_workers=3) as pool:
        rotation_future = pool.submit(_rotation)
        repair_future = pool.submit(_repair)
        validation_future = pool.submit(_validation)
        rotation = rotation_future.result()
        repair = repair_future.result()
        validation = validation_future.result()
    direct_fallback = None
    direct = (rotation or {}).get("direct_sector_funds") or {}
    if direct.get("status") not in ("ready", "partial", "degraded"):
        try:
            from sector_history import list_sector_close_snapshots

            archived = list_sector_close_snapshots(start=date_iso, end=date_iso)
            direct_fallback = archived[0] if archived else None
        except Exception:
            logger.exception("decision_inputs_archive_failed date=%s", date_iso)
    return validation, rotation, repair, direct_fallback


def _latest_intraday_outflows(trade_date: str) -> dict[str, float]:
    """最近一个30分钟窗口的板块资金增量（仅当日快照可用时）。"""
    try:
        import market_sources as ms

        rows = ms._read_sector_snapshots(trade_date, limit=2)
        if len(rows) < 2:
            return {}
        latest = {
            str(item.get("sector")): _f(item.get("today_net_yi"))
            for item in rows[0]["payload"].get("items", [])
            if isinstance(item, dict)
        }
        previous = {
            str(item.get("sector")): _f(item.get("today_net_yi"))
            for item in rows[1]["payload"].get("items", [])
            if isinstance(item, dict)
        }
        deltas = {}
        for sector, value in latest.items():
            before = previous.get(sector)
            if value is not None and before is not None:
                deltas[sector] = round(value - before, 2)
        return deltas
    except Exception:
        return {}


def _is_intraday_now(trade_date: str) -> bool:
    """当日且未收盘：判词只算不落库，避免盘中口径覆盖收盘档案污染账本。"""
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    return trade_date == now.date().isoformat() and now.time() < dtime(15, 0)


def may_write_decision_archive(trade_date: str, *, backfill: bool = False) -> bool:
    """判词档案写闸（2026-09-18 二轮审查 P1-1）。

    此前唯一闸是 _is_intraday_now（今天且 15:00 前不写），任何历史日/
    昨日一律放行先删后插：9/17 的 67 行判词被 9/18 09:26 开机预热整批
    重写（此刻盘中，但日期解析到昨日，盘中闸失效）、周日浏览重写 9/2-9/3
    档案均为生产实锤。规则：
      - 显式 backfill 修复路径豁免（手动端点/修复脚本）；
      - 非最新可写交易日一律只算不写；
      - 最新交易日的既有档案只允许「当日」写入/重写（当晚调度与重试），
        跨日重算一律只读——盘前(<09:25)解析仍指向上一交易日，昨夜据以
        决策的判词不能被今晨更全的数据（当日 ETF 份额等）静默替换。
    """
    if backfill:
        return True
    import tushare_client as tc

    if not tc.may_persist_trade_date(trade_date):
        return False
    try:
        with closing(db_get_conn()) as conn:
            row = conn.execute(
                "SELECT MAX(updated_at) FROM sector_decision_history WHERE trade_date=?",
                (trade_date,),
            ).fetchone()
    except Exception:
        logger.warning("decision_archive_gate_check_failed date=%s", trade_date, exc_info=True)
        return False
    last_write = str(row[0] or "")[:10] if row else ""
    today_iso = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    return not last_write or last_write == today_iso


def compute_and_persist(date_iso: str, backfill: bool = False) -> list[dict]:
    """计算一个交易日的判词、落库并记账本；返回富化后的判词项。"""
    from concurrent.futures import ThreadPoolExecutor

    def _phases() -> tuple[str | None, str | None, bool]:
        # 2026-12-09 L2 进化审 P0-4：线上相位源故障/缺相时 fail-closed 锁定不发主线
        try:
            import market_verdict

            verdict = market_verdict.get_market_verdict(date_iso)
            m_phase = str(verdict.get("phase") or "") or None
            r_phase = str((verdict.get("regime") or {}).get("phase") or "") or None
            return m_phase, r_phase, (m_phase is None and r_phase is None)
        except Exception:
            logger.warning("主线相位门取大盘判词失败，fail-closed 锁定主线 date=%s", date_iso, exc_info=True)
            return None, None, True

    # 相位门独立于三源取数，并发跑（2026-08-30 超时整改的最后一环）
    with ThreadPoolExecutor(max_workers=1) as gate_pool:
        phases_future = gate_pool.submit(_phases)
        validation, rotation, repair, direct_fallback = _gather_inputs(date_iso, backfill)
        market_phase, regime_phase, phase_gate_failed = phases_future.result()
    states = build_decision_states(
        validation, rotation, repair, direct_fallback,
        market_phase=market_phase, regime_phase=regime_phase,
        phase_gate_failed=phase_gate_failed,
    )
    if not states:
        return []
    intraday_live = not backfill and _is_intraday_now(date_iso)
    # 写闸（2026-09-18 二轮 P1-1）：浏览/GET/开机预热重算历史日只算不写；
    # 显式 backfill 修复路径豁免。判词与账本（radar_signals）同一闸。
    may_write = may_write_decision_archive(date_iso, backfill=backfill)
    if not intraday_live and may_write:
        persist_decision_states(date_iso, states, source="backfill" if backfill else "live")
        with _workbench_cache_lock:
            _workbench_cache.pop(date_iso, None)
    enriched = enrich_states(date_iso, states)
    if not intraday_live and may_write:
        record_verdict_signals(date_iso, enriched)
    return enriched


def _synthetic_today_rows(trade_date: str, states: list[dict]) -> list[dict]:
    """盘中闸门下当日未落库时的临时行，字段与 persist_decision_states 同名同义。"""
    return [
        {
            "trade_date": trade_date,
            "sector": item["sector"],
            "decision_state": item["decision_state"],
            "decision_label": item.get("decision_label"),
            "camp": item.get("camp"),
            "board_code": item.get("board_code") or "",
            "evidence": item.get("evidence") or "",
            "relative_strength_5d": item.get("relative_strength_5d"),
            "sector_pct": item.get("current_sector_pct"),
            "breadth": item.get("current_breadth"),
            "large_order_net_yi": item.get("large_order_net_yi"),
            "large_order_net_ratio": item.get("large_order_net_ratio"),
            "today_net_yi": item.get("direct_today_net_yi"),
            "five_day_net_yi": item.get("direct_five_day_net_yi"),
            "etf_flow_yi": item.get("recent_etf_flow_yi"),
            "amount_yi": item.get("amount_yi"),
            "family": str(item.get("family") or "") or _family_of(item["sector"]),
        }
        for item in states
    ]


def enrich_states(trade_date: str, states: list[dict]) -> list[dict]:
    """补生命周期、分歧质检、退潮前兆与上一交易日状态。"""
    history = _load_history_rows(trade_date)
    if not any(row["trade_date"] == trade_date for row in history):
        # 盘中闸门：当日行未落库时合成临时行，生命周期/前状态口径与收盘一致
        history = sorted(
            history + _synthetic_today_rows(trade_date, states),
            key=lambda row: (row["trade_date"], str(row["sector"])),
        )
    by_sector: dict[str, list[dict]] = {}
    for row in history:
        by_sector.setdefault(str(row["sector"]), []).append(row)
    recorded_dates = sorted({str(row["trade_date"]) for row in history})
    previous_date = next(
        (value for value in reversed(recorded_dates) if value < trade_date), None,
    )
    intraday_deltas = (
        _latest_intraday_outflows(trade_date)
        if trade_date == datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
        else {}
    )
    enriched = []
    # 家族判词（当日/上一交易日）：计数与切换含金量以家族为单位，
    # 同主题多板块同日切换只计 1 次；字段挂在每个成员上，前端按家族去重取用
    family_states: dict[str, dict | None] = {}
    family_previous_states: dict[str, dict | None] = {}
    if states:
        grouped: dict[str, list[dict]] = {}
        for item in states:
            grouped.setdefault(str(item.get("family") or "") or _family_of(item["sector"]), []).append(item)
        for family, members in grouped.items():
            family_states[family] = _family_verdict([member["decision_state"] for member in members])
        # L2 家族名额：确认主线每日最多 2 个（按家族 5 日主力净额取头部）。
        # 超出的降回流——账本/摘要/计数都经 family_state，一处收敛全链路收窄
        mainline_families = [
            (family, verdict) for family, verdict in family_states.items()
            if verdict and verdict.get("state") == "mainline"
        ]
        if len(mainline_families) > _FAMILY_MAINLINE_QUOTA:

            def _family_flow(family_name: str) -> float:
                return sum(
                    _f(member.get("direct_five_day_net_yi")) or 0.0
                    for member in grouped.get(family_name, [])
                )

            ranked = sorted(
                mainline_families,
                key=lambda pair: _family_flow(pair[0]),
                reverse=True,
            )
            for family, verdict in ranked[_FAMILY_MAINLINE_QUOTA:]:
                family_states[family] = {
                    "direction": verdict.get("direction"),
                    "state": "reflow",
                    "quota_demoted": True,
                }
        if previous_date:
            previous_rows: dict[str, list[str]] = {}
            for row in history:
                if str(row["trade_date"]) != previous_date:
                    continue
                previous_rows.setdefault(
                    str(row["family"] or "") or _family_of(str(row["sector"])), [],
                ).append(str(row["decision_state"]))
            for family, member_states in previous_rows.items():
                family_previous_states[family] = _family_verdict(member_states)
        family_member_counts = {
            family: len(members) for family, members in grouped.items()
        }
    else:
        family_member_counts = {}
    for item in states:
        records = by_sector.get(item["sector"], [])
        lifecycle = build_lifecycle(records, trade_date)
        today_row = next(
            (row for row in records if row["trade_date"] == trade_date), None,
        )
        previous_row = next(
            (row for row in reversed(records) if row["trade_date"] < trade_date), None,
        )
        divergence_check = None
        if lifecycle and lifecycle.get("first_divergence") and today_row:
            divergence_check = assess_divergence(today_row, previous_row)
        retreat_warning = None
        if item["decision_state"] in ("mainline", "reflow") and today_row:
            retreat_warning = assess_retreat_warning(
                today_row, intraday_deltas.get(item["sector"]),
            )
        family = str(item.get("family") or "") or _family_of(item["sector"])
        family_verdict_today = family_states.get(family)
        family_verdict_previous = family_previous_states.get(family)
        family_quota_demoted = bool((family_verdict_today or {}).get("quota_demoted"))
        family_state_label = (
            STATE_LABELS.get(family_verdict_today["state"], family_verdict_today["state"])
            if family_verdict_today else None
        )
        if family_quota_demoted:
            family_state_label = "候选主线（当日名额满）"
        enriched.append({
            **item,
            "family": family,
            "family_state": family_verdict_today["state"] if family_verdict_today else None,
            "family_state_label": family_state_label,
            "family_direction": family_verdict_today["direction"] if family_verdict_today else None,
            "family_quota_demoted": family_quota_demoted,
            "family_previous_state": family_verdict_previous["state"] if family_verdict_previous else None,
            "family_member_count": family_member_counts.get(family, 1),
            "lifecycle": lifecycle,
            "divergence_check": divergence_check,
            "retreat_warning": retreat_warning,
            "previous_state": previous_row["decision_state"] if previous_row else None,
            "previous_label": previous_row["decision_label"] if previous_row else None,
            "intraday_window_net_yi": intraday_deltas.get(item["sector"]),
        })
    return enriched


# ---------------- 联动：游资合力与板块龙头 ----------------

def _hot_money_tags(trade_date: str, sectors: list[str]) -> dict[str, str]:
    """游资合力票映射到判词板块（家族相等匹配 + 概念叠加修正壳行业票）。"""
    try:
        import concept_overlay
        import hot_money

        overview = hot_money.get_hot_money_overview(trade_date)
        if overview.get("trade_date") != trade_date:
            return {}
        family_pcts, family_members = _family_tables(trade_date)
        stocks = overview.get("synergy_stocks") or []
        if family_pcts and stocks:
            concept_overlay.prefetch_concepts(
                [str(s.get("ts_code") or "").split(".")[0] for s in stocks],
                trade_date,
            )
        sector_families = [(sector, _family_of(sector)) for sector in sectors]
        tags: dict[str, list[str]] = {}
        for stock in stocks:
            family, concept = concept_overlay.effective_family(
                str(stock.get("ts_code") or "").split(".")[0],
                str(stock.get("industry") or ""),
                _f(stock.get("pct_chg")),
                family_pcts,
                trade_date,
                family_members=family_members,
            )
            for sector, sector_family in sector_families:
                if sector_family == family:
                    label = f"{stock['stock_name']}({stock['seat_count']}席位)"
                    if concept:
                        label += f"·跟涨{concept}"
                    tags.setdefault(sector, []).append(label)
        return {
            sector: f"游资合力：{'、'.join(names[:2])}"
            for sector, names in tags.items()
        }
    except Exception:
        logger.exception("decision_hot_money_tags_failed")
        return {}


def _family_tables(trade_date: str) -> tuple[dict[str, float | None], dict[str, list[str]]]:
    """家族 → (当日代表板涨幅, 成员板清单)，概念改判的对齐依据与择据表。

    取不到时返回 ({}, {})，调用方维持行业家族。
    """
    try:
        verdict_map = get_family_verdict_map(trade_date)
        return (
            {family: verdict.get("pct_chg") for family, verdict in verdict_map.items()},
            {family: verdict.get("members") or [] for family, verdict in verdict_map.items()},
        )
    except Exception:
        logger.exception("decision_family_tables_failed")
        return {}, {}


def _sector_leaders(trade_date: str, sectors: list[str]) -> dict[str, list[dict]]:
    """板块内连板龙头（涨停池按家族相等匹配 + 概念叠加修正壳行业票）。

    壳行业票（莲花控股：食品行业壳、实际跟算力概念）会把家族判词证据带偏，
    家族涨幅解释不了个股涨停时按 F10 精确概念改挂，concept 字段留改判依据。
    """
    try:
        import concept_overlay
        import tushare_client as tc

        pool = tc.get_market_limit_pool(trade_date, "up", limit=200)
        family_pcts, family_members = _family_tables(trade_date)

        prepared = [
            (
                stock,
                _family_of(str(stock.get("industry") or "")),
                _f(stock.get("pct_chg")),
            )
            for stock in pool.get("stocks", [])
        ]
        # 只对「行业家族解释不了涨停」的票并行预热 F10 概念，普票零额外请求；
        # 东财口径行业可能自成单板家族（判词无账），当日 ≥5% 也算解释不了
        def _needs_arbitration(stock: dict, ind_family: str, pct: float | None) -> bool:
            if not family_pcts or pct is None:
                return False
            ind_pct = family_pcts.get(ind_family)
            if ind_pct is None:
                return pct >= concept_overlay.DIVERGE_ABS_MIN_PCT
            return pct - ind_pct >= concept_overlay.DIVERGE_MIN_GAP

        diverging = [
            str(stock.get("symbol") or "")
            for stock, ind_family, pct in prepared
            if _needs_arbitration(stock, ind_family, pct)
        ]
        if diverging:
            concept_overlay.prefetch_concepts(diverging, trade_date)

        sector_families = [(sector, _family_of(sector)) for sector in sectors]
        leaders: dict[str, list[dict]] = {}
        for stock, ind_family, pct in prepared:
            family, concept = concept_overlay.effective_family(
                str(stock.get("symbol") or ""), ind_family, pct,
                family_pcts, trade_date, family_members=family_members,
            )
            for sector, sector_family in sector_families:
                if sector_family == family:
                    leaders.setdefault(sector, []).append({
                        "ts_code": str(stock.get("ts_code") or ""),
                        "symbol": str(stock.get("symbol") or ""),
                        "name": str(stock.get("name") or ""),
                        "streak": int(stock.get("streak") or 1),
                        "pct_chg": pct,
                        "concept": concept,
                    })
        return {
            sector: sorted(items, key=lambda item: -item["streak"])[:3]
            for sector, items in leaders.items()
        }
    except Exception:
        logger.exception("decision_sector_leaders_failed")
        return {}


def get_family_verdict_map(trade_date: str) -> dict[str, dict]:
    """已落库日期的家族判词速查：{family: {state, state_label, direction, member_count, members, five_day_net_yi, pct_chg}}。

    供雷达摘要/确认主线对齐判词口径——「确认主线」必须是判词引擎的共振确认
    （当日+5日+10日资金+价格+广度全确认），雷达结构口径的宽桶不再单独声称确认。
    盘中闸门下当日未落库时返回 {}，调用方回退雷达口径。
    """
    rows = [
        row for row in _load_history_rows(trade_date, days=2)
        if str(row["trade_date"]) == trade_date
    ]
    if not rows:
        return {}
    # 伞/属性伪家族不进家族判词（2026-09-03 全局清查）：判词照录板块本身，
    # 但 央企国企改革/乡村振兴 这类政策伞自成伪家族若共振确认，会把伞当
    # 主线家族宣布给 确认主线/#12/hot_money——家族层一律跳过（板块级照旧）
    import concept_overlay as _co

    groups: dict[str, list[dict]] = {}
    for row in rows:
        family = str(row["family"] or "") or _family_of(str(row["sector"]))
        if family and _co.is_umbrella_concept(family):
            continue
        groups.setdefault(family, []).append(row)
    result: dict[str, dict] = {}
    for family, members in groups.items():
        verdict = _family_verdict([str(member["decision_state"]) for member in members])
        if verdict is None:
            continue
        representative = _family_representative(members, verdict["direction"]) or members[0]
        # 确认资金只加共振态成员（sustained_inflow 定义即当日+5日+10日全正）；
        # 胜方里的回流成员 5 日仍可能为负，混入会让共振家族显示净流出
        five_day = sum(
            _f(member.get("five_day_net_yi")) or 0
            for member in members
            if str(member["decision_state"]) == "mainline"
        )
        result[family] = {
            "state": verdict["state"],
            "state_label": STATE_LABELS.get(verdict["state"], verdict["state"]),
            "direction": verdict["direction"],
            "member_count": len(members),
            "members": [str(member["sector"]) for member in members],
            "five_day_net_yi": round(five_day, 2) if five_day else None,
            "pct_chg": representative.get("sector_pct"),
        }
    return result


# ---------------- 总览接口 ----------------

_workbench_cache: dict[str, tuple[float, dict, bool]] = {}
_workbench_cache_lock = Lock()
_workbench_flight = SingleFlight()
_WORKBENCH_CACHE_TTL_SECONDS = 120
# 历史日期及当日收盘后落库判词不可变：按小时缓存（2026-08-30 超时整改 / 2026-12-22 进化审）。
# 仅盘中实时档（或缓存生成时尚在盘中）维持 120s，跨 15:15 收盘自动重算收盘版再冻结。
_WORKBENCH_CACHE_TTL_HISTORY_SECONDS = 6 * 3600


def _workbench_cache_ttl(trade_date: str, *, captured_post_close: bool = True) -> float:
    return post_close_ttl(
        trade_date,
        live_ttl=_WORKBENCH_CACHE_TTL_SECONDS,
        archive_ready=captured_post_close,
        frozen_ttl=_WORKBENCH_CACHE_TTL_HISTORY_SECONDS,
    )


def _attach_board_leaders(
    enriched: list[dict], leaders: dict[str, list[dict]], trade_date: str,
) -> None:
    """板块成分核验：为「板块内龙头」过滤家族池（中国稀土不是煤炭股）。

    board_leaders=本板 BK 成分内的涨停票；成分接口失败时不写字段，
    前端回退显示家族池并标「家族前排」。leaders 保持家族池口径不动
    （选股器候选按家族=仓位单位算，不受此展示层核验影响）。
    """
    try:
        from concurrent.futures import ThreadPoolExecutor

        import concept_overlay

        wanted: dict[str, list[str]] = {}  # board_code -> [sector, ...]
        for item in enriched:
            code = str(item.get("board_code") or "")
            if code.startswith("BK") and leaders.get(item.get("sector")):
                wanted.setdefault(code, []).append(str(item.get("sector")))
        if not wanted:
            return

        def _fetch(code: str) -> tuple[str, list[str]]:
            return code, concept_overlay.get_board_constituents(code, trade_date)

        with ThreadPoolExecutor(max_workers=6) as pool:
            fetched = dict(pool.map(_fetch, wanted))
        for code, sector_names in wanted.items():
            members = set(fetched.get(code) or [])
            if not members:
                continue  # 接口失败：不写 board_leaders，前端用家族前排标注
            for sector in sector_names:
                pool_leaders = leaders.get(sector) or []
                board_only = [
                    leader for leader in pool_leaders
                    if str(leader.get("symbol") or "") in members
                ]
                if board_only or pool_leaders:
                    _set_item_board_leaders(enriched, sector, board_only)
    except Exception:
        logger.exception("decision_board_leaders_failed")


def _set_item_board_leaders(
    enriched: list[dict], sector: str, board_leaders: list[dict],
) -> None:
    for item in enriched:
        if str(item.get("sector")) == sector:
            item["board_leaders"] = list(board_leaders)
            return


def _workbench_cache_get(trade_date: str) -> dict | None:
    with _workbench_cache_lock:
        cached = _workbench_cache.get(trade_date)
    if not cached:
        return None
    ts, payload = cached[0], cached[1]
    captured_post_close = cached[2] if len(cached) >= 3 else True
    if time.monotonic() - ts < _workbench_cache_ttl(trade_date, captured_post_close=captured_post_close):
        return payload
    return None


def get_decision_workbench(date_iso: str | None = None) -> dict:
    """判词工作台总览：判词项（含生命周期/质检/前兆/联动）+ 战绩。"""
    import tushare_client as tc

    trade_date_compact = tc.resolve_trade_date(date_iso)
    trade_date = f"{trade_date_compact[:4]}-{trade_date_compact[4:6]}-{trade_date_compact[6:8]}"
    hit = _workbench_cache_get(trade_date)
    if hit is not None:
        return hit

    return _workbench_flight.do(trade_date, lambda: _build_decision_workbench_cached(trade_date))


def _build_decision_workbench_cached(trade_date: str) -> dict:
    hit = _workbench_cache_get(trade_date)
    if hit is not None:
        return hit

    captured_post_close = not _is_intraday_now(trade_date)
    enriched = compute_and_persist(trade_date)
    sectors = [item["sector"] for item in enriched]
    # 游资标签与板块龙头互不依赖（2026-08-30 超时整改：冷缓存各含外部取数，并发）
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=2) as pool:
        hot_future = pool.submit(_hot_money_tags, trade_date, sectors)
        leaders_future = pool.submit(_sector_leaders, trade_date, sectors)
        hot_tags = hot_future.result()
        leaders = leaders_future.result()
    for item in enriched:
        item["hot_money_tag"] = hot_tags.get(item["sector"])
        item["leaders"] = leaders.get(item["sector"], [])
        alert = item.get("intraday_window_net_yi")
        item["intraday_alert"] = (
            f"最近30分钟窗口流出{abs(alert):.1f}亿"
            if alert is not None and alert <= -_INTRADAY_OUTFLOW_ALERT_YI
            else None
        )
    _attach_board_leaders(enriched, leaders, trade_date)
    recorded_dates = sorted({
        str(row["trade_date"]) for row in _load_history_rows(trade_date, days=5)
    })
    previous_date = next(
        (value for value in reversed(recorded_dates) if value < trade_date), None,
    )
    result = {
        "trade_date": trade_date,
        "previous_trade_date": previous_date,
        "items": enriched,
        "verdict_stats": get_verdict_stats(),
        "verdict_audit": _verdict_audit(
            trade_date,
            {item["sector"]: item.get("current_sector_pct") for item in enriched},
        ),
        "stats_note": (
            f"战绩为沪深300超额口径；样本不足{_MIN_SAMPLES_FOR_WINRATE}次不给胜率；"
            "回填样本以 backfill 标记，证据口径与实时略有差异。"
        ),
    }
    with _workbench_cache_lock:
        _workbench_cache[trade_date] = (time.monotonic(), result, captured_post_close and bool(enriched))
        while len(_workbench_cache) > 8:
            _workbench_cache.pop(next(iter(_workbench_cache)))
    return result


# ---------------- 调度器与回填 ----------------

def _recorded_dates() -> set[str]:
    """已用新引擎完整记录的日期。

    新引擎写的行都带 evidence；有收盘档案的日期还应带 board_code——
    仅有旧格式行或降级结果（无东财证据）的日期视为缺失，等待重算。
    """
    _ensure_storage()
    with closing(db_get_conn()) as conn:
        rows = conn.execute(
            """SELECT trade_date,
                      MAX(CASE WHEN evidence != '' THEN 1 ELSE 0 END) AS has_new,
                      MAX(CASE WHEN board_code != '' THEN 1 ELSE 0 END) AS has_board
               FROM sector_decision_history GROUP BY trade_date""",
        ).fetchall()
        try:
            archive_dates = {
                str(row[0]) for row in conn.execute(
                    "SELECT trade_date FROM sector_radar_history WHERE snapshot_key='close'",
                ).fetchall()
            }
        except sqlite3.OperationalError:
            archive_dates = set()
    return {
        str(trade_date) for trade_date, has_new, has_board in rows
        if has_new and (has_board or str(trade_date) not in archive_dates)
    }


# 同一缺失日连续"跑完却写不进证据行"的次数上限：超过即视为数据源已无存量，
# 本进程内放弃，防止每个调度刻度空转重算并卡住更近的缺失日。重启后各日重获尝试配额。
_BACKFILL_MAX_EMPTY_ATTEMPTS = 5
_backfill_empty_attempts: dict[str, int] = {}
_backfill_abandoned_dates: set[str] = set()


def backfill_one_missing_day() -> str | None:
    """回填最近缺失的一个交易日（新→旧），无缺失返回 None。

    单次尝试以 `_recorded_dates` 复核是否真的写齐（evidence + board_code），
    写不齐算无效尝试；连续无效达上限后放弃该日（进程内），本轮转试下一缺失日。
    """
    import tushare_client as tc

    latest_compact = tc.resolve_trade_date(None)
    targets = [
        f"{value[:4]}-{value[4:6]}-{value[6:8]}"
        for value in tc._recent_trade_dates(latest_compact, _BACKFILL_TARGET_SESSIONS)
    ]
    done = _recorded_dates()
    for date_iso in reversed(targets):
        if date_iso in done or date_iso in _backfill_abandoned_dates:
            continue
        try:
            compute_and_persist(date_iso, backfill=True)
        except Exception:
            logger.exception("decision_backfill_attempt_failed date=%s", date_iso)
        if date_iso in _recorded_dates():
            _backfill_empty_attempts.pop(date_iso, None)
            return date_iso
        _backfill_empty_attempts[date_iso] = _backfill_empty_attempts.get(date_iso, 0) + 1
        if _backfill_empty_attempts[date_iso] >= _BACKFILL_MAX_EMPTY_ATTEMPTS:
            _backfill_abandoned_dates.add(date_iso)
            logger.warning(
                "decision_backfill_abandoned date=%s attempts=%s "
                "(证据行始终写不齐，本进程内放弃)",
                date_iso, _BACKFILL_MAX_EMPTY_ATTEMPTS,
            )
        return None
    return None


def _scheduler_may_run(now: datetime) -> bool:
    return scheduler_may_run(now, 15 * 60 + 15)


# ---------------- 盘后判词链选股器（串行补跑 + 失败重试 + 单套超时） ----------------

SCHEDULER_TASK_TIMEOUT_SECONDS = 600  # 单个盘后任务上限：防数据源卡死冻结整个调度循环

# ---- 指数备源先行（2026-09-08 拍板）----
_INDEX_BACKUP_DRIFT_TOLERANCE = 0.0005  # 备源收盘核对阈：0.05%（拍板日三家源收盘实测逐位一致）

# 备源先行日的核对账：{compact: {"sh_close": 备源上证收盘, "checked": bool}}。
# 进程内状态，重启即清（重启后 tushare 多半已发布，核对退化为无对象）。
_backup_index_pending: dict[str, dict] = {}


def _compare_backup_close(backup_close, tushare_close) -> str:
    """备源与 tushare 收盘比对三态：verified / drift / unavailable（缺数据不比）。"""
    if backup_close is None or tushare_close is None or tushare_close <= 0:
        return "unavailable"
    drift = abs(tushare_close - backup_close) / tushare_close
    return "drift" if drift > _INDEX_BACKUP_DRIFT_TOLERANCE else "verified"


def _plan_backup_degrade(
    now: datetime, backup_bar: dict | None, last_live_date: str,
) -> tuple[bool, str, str]:
    """备源先行降级规划：返回 (是否重算判词, compact, trade_date)。

    口径始终翻到今日（任务/done 块照常走）；是否重算两道闸——
    ① 备源 bar 收盘价缺失（None）→ 不降级重算（get_index_daily 追加侧
    同款闸，缺 close 时判词拿不到当日bar，算出来是错日判段）；
    ② 当日判词已算过（last_live_date==今日）→ 不重算。外层判重用的是
    tushare 口径（昨日≠今日恒真），降级覆写成今日后每轮都会重复进入，
    不拦会在整个发布窗口每 5 分钟白拉一轮全量判词数据（9/8 复审修复）。
    """
    today_compact = now.strftime("%Y%m%d")
    trade_date = f"{today_compact[:4]}-{today_compact[4:6]}-{today_compact[6:8]}"
    recompute = (
        trade_date != last_live_date
        and backup_bar is not None
        and backup_bar.get("close") is not None
    )
    return recompute, today_compact, trade_date


async def _verify_backup_index_once(tc, resolved_compact: str) -> None:
    """tushare 指数发布到备源先行日后，核对当日上证收盘口径（每日一次）。

    一致→info 留痕；偏差超阈→warning 并重算当日判词（compute_and_persist 按日
    upsert 幂等；选股任务不重跑，防换 pick id 重置批次评估）。tushare 暂无该日
    （发布中/闪断）→ 不标 checked，下轮再试。
    """
    for compact, info in list(_backup_index_pending.items()):
        if info.get("checked") or compact != resolved_compact:
            continue
        tushare_close = tc.index_close_published("000001.SH", compact)
        state = _compare_backup_close(info.get("sh_close"), tushare_close)
        if state == "unavailable":
            continue
        trade_date = f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"
        if state == "drift":
            logger.warning(
                "decision_backup_index_drift date=%s tushare_close=%s backup_close=%s "
                "tolerance=%.4f → 重算当日判词",
                trade_date, tushare_close, info.get("sh_close"), _INDEX_BACKUP_DRIFT_TOLERANCE,
            )
            await asyncio.wait_for(
                asyncio.to_thread(compute_and_persist, trade_date),
                timeout=SCHEDULER_TASK_TIMEOUT_SECONDS,
            )
        else:
            logger.info(
                "decision_backup_index_verified date=%s close=%s (备源口径与 tushare 一致)",
                trade_date, tushare_close,
            )
        info["checked"] = True


def _GATE_BLOCK_RECORDER(sid, td_iso: str, reason: str):
    """门拦留痕落库（可测试替换点，默认走 screener_base.record_gate_block）。"""
    from screener_base import record_gate_block

    record_gate_block(sid, td_iso, reason)


def _record_gate_block_from_result(result, td_iso: str) -> None:
    """门拦留痕（2026-09-27 门控审查 P1）：任务结果带 skipped_reason
    （情绪门拦/姿态闸/retired）时写 scan_gate_blocks，失败不阻塞记账。
    与 signal_screener._record_gate_block_from_result 同语义（本链同步上下文）。"""
    try:
        if not isinstance(result, dict):
            return
        reason = str(result.get("skipped_reason") or "")
        sid = result.get("screener_id")
        if reason and sid:
            _GATE_BLOCK_RECORDER(sid, td_iso, reason)
    except Exception:
        logger.exception("gate_block_record_failed sid=%s date=%s",
                         getattr(result, "get", lambda _k: None)("screener_id"), td_iso)


def _post_verdict_tasks() -> list:
    """[(key, sync_fn)]：判词落库后要自动跑的选股器与标注。

    与 signal_screener 错峰链同一套约定：导入失败只降级对应任务，不影响其余调度。
    """
    tasks = []
    try:
        # 共振·主线进攻：收盘后自动扫描入账，次日收益由选股跟踪评估机结算
        from offense_screener import sync_mainline_offense_today

        tasks.append(("offense", sync_mainline_offense_today))
    except Exception as exc:
        logger.warning("offense_screener unavailable: %s", exc)
    try:
        # 企稳·支撑低吸：共振确认/回流/修复板块的左侧企稳小票
        from left_consolidation_screener import sync_left_consolidation_today

        tasks.append(("left_consolidation", sync_left_consolidation_today))
    except Exception as exc:
        logger.warning("left_consolidation_screener unavailable: %s", exc)
    # 抗跌·逆势核心(#15) 2026-08-31 停用归档：可买口径负期望(剔一字 34%/-0.16%)+
    # 回测宣称不可复现+姿态双版本污染样本。代码保留在 contrarian_core_screener.py，
    # 复活时恢复本段注册并 UPDATE screeners SET archived=0 WHERE id=15。
    try:
        # 头牌·板块最强：板块最强选股法
        # （四桶门控 2026-10-02 重画：大跌≤-1%解锁「深跌·」分轨/浅跌(-1,0]全拦
        #  留痕/涨日无门/基准缺失 fail-closed；涨停聚集线内5日前5∩红盘∩额前2）
        from board_strongest_screener import sync_board_strongest_today

        tasks.append(("board_strongest", sync_board_strongest_today))
    except Exception as exc:
        logger.warning("board_strongest_screener unavailable: %s", exc)
    try:
        # 头牌·无门实验(#24)：#17 三步选法拆门天天跑，桶标注攒样本给 #17 重画门
        # （9/21 拍板 B；战绩采集器非买入指令，判据见模块 docstring）
        from board_strongest_open_screener import sync_board_strongest_open_today

        tasks.append(("board_strongest_open", sync_board_strongest_open_today))
    except Exception as exc:
        logger.warning("board_strongest_open_screener unavailable: %s", exc)
    try:
        # 接力·连板晋级：情绪门控+低位健康晋级票（读涨停池终态存档，缺档自动补拉）
        from limit_ladder_screener import sync_limit_ladder_today

        tasks.append(("limit_ladder", sync_limit_ladder_today))
    except Exception as exc:
        logger.warning("limit_ladder_screener unavailable: %s", exc)
    # ── 2026-09-06 淘股吧实盘选手方法论三器（用户拍板「都做」）：
    # 头部正收益交割还原，证据链见各器模块 docstring ──
    try:
        # 回调·核心低吸：主线/回流家族核心票浅回调右侧低吸（来无影/见山1999主食）
        from mainline_pullback_screener import sync_mainline_pullback_today

        tasks.append(("mainline_pullback", sync_mainline_pullback_today))
    except Exception as exc:
        logger.warning("mainline_pullback_screener unavailable: %s", exc)
    try:
        # 补涨·卡位轮动：有高度标杆的主线板块内未启动低位票（见山1999/小七哥）
        from laggard_rotation_screener import sync_laggard_rotation_today

        tasks.append(("laggard_rotation", sync_laggard_rotation_today))
    except Exception as exc:
        logger.warning("laggard_rotation_screener unavailable: %s", exc)
    try:
        # 一进二·换手首板：充分换手盘中首板，与#18冷门臂双流派对照（小七哥实证）
        from first_board_liquid_screener import sync_first_board_liquid_today

        tasks.append(("first_board_liquid", sync_first_board_liquid_today))
    except Exception as exc:
        logger.warning("first_board_liquid_screener unavailable: %s", exc)
    try:
        # 淘股吧大众持仓Top5：拥挤度反指数据源（公开页，无需登录）
        from tgb_client import sync_crowd

        tasks.append(("tgb_crowd", sync_crowd))
    except Exception as exc:
        logger.warning("tgb_client unavailable: %s", exc)
    # ── 属主划分（2026-09-01 O3 审查拍板）：不读判词的选股器只归
    # signal_screener 错峰链——板块异动#2(15:50)/超跌反转#8(16:40)/趋势确立#11
    # (17:00 等指数发布)，那边失败不记账 5 分钟重试、重启自动补当日。
    # 此链曾重复注册这三个扫描（历史停车位，当年"不进链=触发日白丢"），每晚
    # 判词后原样重放一遍：同函数同数据源零增量（三者均不依赖龙虎榜等晚间数据），
    # 还重置当日批次评估、换掉 pick id。不要以「兜底」名义加回——错峰链的
    # 重试机制就是兜底；tests 的两链无交集断言会把再次撞车当场打红。
    try:
        # 调控红线：当日全部选股票面补 10日100%/30日200% 距离预警（扫描端点尽力各补，这里每晚兜底）
        from redline_alert import annotate_date

        tasks.append(("redline", lambda compact: annotate_date(
            f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}",
        )))
    except Exception as exc:
        logger.warning("redline_alert unavailable: %s", exc)
    try:
        # #2 防守日分轨后置标注（2026-09-27 门控审查 P1）：#2 在信号链 15:50
        # 早于判词落库跑，defend 姿态判词出来后给当日票补「防·」note 前缀。
        # 判词未落抛 ScanDataUnavailable 走链重试——本任务注册在本链正好
        # 保证「判词已落」是前置条件
        from sector_screener import tag_defend_day_picks

        tasks.append(("sector_defend_tag", tag_defend_day_picks))
    except Exception as exc:
        logger.warning("sector_defend_tag unavailable: %s", exc)
    return tasks


async def _sweep_archived_screener_evals_once(td_iso: str) -> bool:
    """执行归档选股器结算清扫，仅成功时返回 True，失败返回 False 允许调度器下轮重试。"""
    try:
        import screener_api

        swept = await asyncio.to_thread(screener_api.sweep_archived_screener_evals)
        if swept:
            logger.info("archived_eval_swept date=%s screeners=%s", td_iso, swept)
        return True
    except Exception:
        logger.exception("archived_eval_sweep_wrapper_failed date=%s", td_iso)
        return False


async def _run_post_verdict_tasks(
    compact: str, td_iso: str, task_runs: dict[str, str], *, run_archived_sweep: bool = True,
) -> dict[str, str]:
    """判词就绪后串行补跑各选股器，返回更新后的 task_runs。

    每套独立记账"当日是否已成功"；失败/超时不记账、下轮（5 分钟后）自动
    重试，单套卡死也不拖累其余选股器与后续的判词回填、战绩结算。
    """
    for key, sync_fn in _post_verdict_tasks():
        if task_runs.get(key) == td_iso:
            continue
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(sync_fn, compact),
                timeout=SCHEDULER_TASK_TIMEOUT_SECONDS,
            )
            if isinstance(result, dict) and result.get("date") != td_iso:
                # 结果日期核对（2026-09-10 钳日事故，9/9 实锤）：备源先行把链的
                # compact 翻到今日后，下游若再被 tushare 指数发布闸钳回昨日，
                # 会把昨日票先删后插重写一遍还记今日账（三器 15:52 重写前日批）。
                # 与 signal_screener._run_due_scans 同款闸：日期不符不记账，下轮重试
                logger.warning(
                    "post_verdict_task_wrong_date key=%s expected=%s actual=%s",
                    key, td_iso, result.get("date"),
                )
                continue
            _record_gate_block_from_result(result, td_iso)
            task_runs[key] = td_iso
            added = result.get("added") if isinstance(result, dict) else result
            logger.info("post_verdict_task_done key=%s date=%s added=%s", key, td_iso, added)
        except asyncio.TimeoutError:
            logger.warning(
                "post_verdict_task_timeout key=%s date=%s timeout=%ss",
                key, td_iso, SCHEDULER_TASK_TIMEOUT_SECONDS,
            )
        except Exception:
            logger.exception("post_verdict_task_failed key=%s date=%s", key, td_iso)
    # 归档器结算清扫（2026-09-16 拍板C 配套）：退役器（#21/#13/#18）链上不再
    # 扫描、跟踪页默认不显示，但已有未结算票仍须走 T+2 结算保证据链完整
    # （例：#18 退役当天上午的 8 只票）。每日判词链跑完顺手扫一遍，失败只记日志
    if run_archived_sweep:
        await _sweep_archived_screener_evals_once(td_iso)
    return task_runs


# 判词链状态快照：内存为主 + scan_state_store 落库（F7：重启后读取方自动回填昨夜快照）
# （#12/#13/#17/#18 挂在判词链后串行补跑）。
_chain_state: dict = {
    "updated_at": "", "today": "", "state": "starting",
    "probe_date": "", "reason": "", "last_runs": {},
}


def get_chain_status() -> dict:
    """判词链调度状态（decision_engine 视角）。重启后用库内快照回填（F7）。"""
    return seed_chain_state(_chain_state, "decision_chain")


def _record_chain_state(state: str, now: datetime, *, probe_date: str = "",
                        reason: str = "", last_runs: dict[str, str] | None = None) -> None:
    _chain_state.update({
        "updated_at": now.isoformat(timespec="seconds"),
        "today": now.date().isoformat(),
        "state": state,
        "probe_date": probe_date,
        "reason": reason,
        "last_runs": dict(last_runs or _chain_state.get("last_runs") or {}),
    })
    save_chain_state("decision_chain", dict(_chain_state))


async def run_decision_state_scheduler(stop_event: asyncio.Event) -> None:
    """收盘后自动计算当日判词并回填缺失历史，判词账本随后由评估循环结算。

    判词落库后选股器串行补跑：每套独立记账当日是否成功，失败/超时下轮
    自动重试，单套 600 秒超时兜底（对齐 signal_screener 错峰链的口径）。
    """
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=35)
        return
    except asyncio.TimeoutError:
        pass
    last_live_date = ""
    last_eval_date = ""
    last_sweep_date = ""
    backfilled_since_eval = 0
    # 当天重启回填昨晚/今晚已记账任务（2026-09-10 审查：内存账重启即清会把
    # 当天已扫的器先删后插重放一遍——pick id 全换、手工 note 丢失）。
    # 2026-09-18 二轮审查：快照记账日也可能是「现在会扫的目标交易日」
    # （周末/盘前重启 resolve 仍指上一交易日），按目标日一并回填，
    # 否则周末重启会把上一交易日的判词链任务整体重放。
    boot_target = ""
    try:
        import tushare_client as _tc_boot

        boot_compact = _tc_boot.resolve_trade_date(None, force=True)
        if boot_compact:
            boot_target = f"{boot_compact[:4]}-{boot_compact[4:6]}-{boot_compact[6:8]}"
    except Exception:
        logger.warning("decision_chain_boot_target_resolve_failed", exc_info=True)
    task_runs: dict[str, str] = dict(reseed_runs_from_snapshot(
        "decision_chain", datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat(),
        scan_target_iso=boot_target,
    ))
    wait_logged_date = ""
    while not stop_event.is_set():
        try:
            now = datetime.now(ZoneInfo("Asia/Shanghai"))
            if _scheduler_may_run(now):
                import tushare_client as tc

                compact = tc.resolve_trade_date(None, force=True)
                trade_date = f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}" if compact else ""
                if _backup_index_pending and compact:
                    await _verify_backup_index_once(tc, compact)
                if trade_date and trade_date != last_live_date:
                    proceed = True
                    if tc.awaiting_today_bar(now, compact):
                        # 交易日收盘后日线未发布：compact 停在上一日，此时算的
                        # 是昨天（重启后内存账已清才会走到这），等发布后算今天。
                        # 指数备源先行（2026-09-08 拍板）：判词与相位门吃大盘指数
                        # 口径，原设计宁可等 tushare 发布（常拖到 16-17 点，全家
                        # 白等约一小时）。备源（东财 push2his/腾讯）收盘即有当日
                        # bar 且三家收盘实测逐位一致——备源探到当日 bar 即按今天
                        # 算判词，tushare 发布后 _verify_backup_index_once 核对
                        # 口径，超阈重算判词（不重跑选股任务，防换 pick id）。
                        backup_bar = tc.fetch_index_daily_backup_bar(
                            "000001.SH", now.strftime("%Y%m%d"),
                        )
                        # 降级还需个股日线已发布（2026-09-08 外部审查 F4 复核补）：
                        # 判词后任务族立即开跑，若个股日线未出（~15:35-15:50），
                        # 多个器是「正常返回零票」而非抛错——会被记账为当日已
                        # 完成且不再重试。备源先行的收益是跳过等指数（16 点+），
                        # 等个股日线到位再降级不损失这个收益。
                        stock_ready = tc.stock_daily_published(now.strftime("%Y%m%d"))
                        if (
                            backup_bar is None
                            or backup_bar.get("close") is None
                            or not stock_ready
                        ):
                            proceed = False
                            if wait_logged_date != trade_date:
                                wait_logged_date = trade_date
                                logger.info(
                                    "decision_states_waiting_today_bar stale_date=%s", trade_date,
                                )
                            _record_chain_state(
                                "waiting_bar", now, probe_date=trade_date,
                                reason=(f"等待指数日线发布后计算判词（数据源最新到 "
                                        f"{trade_date}；备源先行需备源bar与个股日线均已发布）"),
                                last_runs=task_runs,
                            )
                        else:
                            recompute, compact, trade_date = _plan_backup_degrade(
                                now, backup_bar, last_live_date,
                            )
                            if recompute:
                                _backup_index_pending[compact] = {
                                    "sh_close": backup_bar.get("close"),
                                    "checked": False,
                                }
                                logger.info(
                                    "decision_states_backup_index date=%s sh_close=%s "
                                    "(tushare 指数未发布，备源先行算判词)",
                                    trade_date, backup_bar.get("close"),
                                )
                            else:
                                # 当日已按备源算过：只翻口径，等发布后核对，勿重算
                                proceed = False
                    if proceed:
                        enriched = await asyncio.wait_for(
                            asyncio.to_thread(compute_and_persist, trade_date),
                            timeout=SCHEDULER_TASK_TIMEOUT_SECONDS,
                        )
                        if enriched:
                            last_live_date = trade_date
                            logger.info(
                                "decision_states_recorded date=%s sectors=%s",
                                trade_date, len(enriched),
                            )
                            # 日特征宽表增量（2026-09-27 最终方案第 1 步）：
                            # 判词落库后同步聚合当日特征+滞后回填前一日 next_* 列。
                            # 失败只记日志不影响判词链（宽表是增益数据面）
                            try:
                                import daily_regime_features as _drf

                                _drf.sync_daily_features(compact)
                            except Exception:
                                logger.exception("daily_features_sync_failed date=%s", trade_date)
                if trade_date and trade_date == last_live_date:
                    task_runs = await _run_post_verdict_tasks(
                        compact, trade_date, task_runs, run_archived_sweep=False,
                    )
                    if last_sweep_date != trade_date and await _sweep_archived_screener_evals_once(trade_date):
                        last_sweep_date = trade_date
                    done_reason = "今日判词已落库，选股链扫描已完成或按重试机制进行中"
                    pending_check = _backup_index_pending.get(now.strftime("%Y%m%d"))
                    if pending_check is not None and not pending_check.get("checked"):
                        done_reason += "（指数当日bar来自备源先行，tushare 发布后自动核对口径）"
                    _record_chain_state(
                        "done", now, probe_date=trade_date,
                        reason=done_reason,
                        last_runs=task_runs,
                    )
                filled = await asyncio.wait_for(
                    asyncio.to_thread(backfill_one_missing_day),
                    timeout=SCHEDULER_TASK_TIMEOUT_SECONDS,
                )
                if filled:
                    backfilled_since_eval += 1
                    logger.info("decision_states_backfilled date=%s", filled)
                if backfilled_since_eval >= 5 or (
                    filled is None and (backfilled_since_eval > 0 or (trade_date and last_eval_date != trade_date))
                ):
                    import battle_plan

                    rebuilt = await asyncio.wait_for(
                        asyncio.to_thread(battle_plan.backfill_contrarian_signals),
                        timeout=SCHEDULER_TASK_TIMEOUT_SECONDS,
                    )
                    if rebuilt:
                        logger.info("contrarian_signals_backfilled rows=%s", rebuilt)
                    evaluated = await asyncio.wait_for(
                        asyncio.to_thread(evaluate_verdict_signals),
                        timeout=SCHEDULER_TASK_TIMEOUT_SECONDS,
                    )
                    backfilled_since_eval = 0
                    if trade_date:
                        last_eval_date = trade_date
                    if evaluated:
                        logger.info("decision_verdict_evaluated rows=%s", evaluated)
            else:
                _record_chain_state(
                    "before_window", now,
                    reason="未到盘后调度窗口（交易日 9:00-15:15 静默）",
                )
            await asyncio.to_thread(scheduler_health.record_success, "decision_state")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("decision_state_scheduler_failed")
            await asyncio.to_thread(scheduler_health.record_failure, "decision_state", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=300)
        except asyncio.TimeoutError:
            continue
