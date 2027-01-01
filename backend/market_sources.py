"""Optional market-data adapters used to cross-check the core Tushare model.

Eastmoney is used as a current-session confirmation source. THSDK supplies the
auction snapshot through its built-in guest connection; MX Data remains opt-in.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import math
import os
import re
import sqlite3

import db
from db import get_conn as db_get_conn
import scheduler_health  # P0-4：调度链健康账本（静默失败可观测）
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError, as_completed
from contextlib import closing, suppress
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
from threading import Event, Lock
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from sector_radar_scoring import (  # noqa: F401 拆分后旧名保持可用
    _build_sector_radar,
    _clamp,
    _conservative_overlap_aggregate,
    _DECISION_LABELS,
    _overlap_weights,
    _score_direct_sector_item,
    _weighted_overlap_values,
    _with_decision_semantics,
)
from config import DB_PATH
import sector_alias


logger = logging.getLogger("market_sources")
_INTRADAY_INTERVAL_MINUTES = 30
_LEGACY_WINDOW_START_MINUTES = (570, 600, 630, 660, 780, 810, 840, 870)
_INTRADAY_WINDOW_START_MINUTES = _LEGACY_WINDOW_START_MINUTES
# 10 分钟采样网格（2026-10-13 联审拍板，用户诉求 10 分钟粒度）：早盘 9:35-11:30
# + 午后 13:30-15:00，共 23 档；690=11:30 收早盘档保留，900=15:00 收盘档保留。
# 9:25 竞价档走独立路径不动（_AUCTION_CHECKPOINT_MINUTE）。
# V1 30 分钟制保留供历史日读侧网格判定：按切换日常量选档
# （_GRID_V1_START_DATE/_GRID_V2_START_DATE，见 _checkpoint_grid_of_trade_date）。
# 均匀 10 分钟网格（2026-10-14 盘中急修）：早盘 570-690 + 午后 780-900，共 26 档。
# A股午后 13:00 开盘（2026-10-14 用户抓硬伤修正：原错设午后首档 13:30）。
# 午休=11:30-13:00。不做 780 补采（联审分歧：claude 提议升级时补采，
# pi-advisor 否决——13:2x 补的数标 13:00 是伪造数据；今天午后首档照旧
# 13:30 起，明天起全网格）。
_INTRADAY_CHECKPOINT_MINUTES = (
    570, 580, 590, 600, 610, 620, 630, 640, 650, 660, 670, 680, 690,
    780, 790, 800, 810, 820, 830, 840, 850, 860, 870, 880, 890, 900,
)
_INTRADAY_CHECKPOINT_MINUTES_V1 = (575, 600, 630, 660, 690, 810, 840, 870, 900)
# ±1 分钟容忍（claude 抓的实施要点）：精确分钟匹配在 10 分钟制下 miss 率
# 高——拉取延迟/秒级抖动会让实际 key 偶发 09:34 或 09:36，容忍窗锁住
_CHECKPOINT_MINUTE_TOLERANCE = 1
# 采样制式切换日常量（终审 2026-11-03 拍板：不再按留档行推断——均匀 10
# 分钟网格已含 600/630/660，行推断的「V1 独占分钟」实际只剩 575，V1 日
# 9:35 档一旦漏采整日即被误判 V2：_previous_intraday_bucket_key 邻档断链
# changes 全丢、expected/missing_count 虚高。生产库逐档核对：09-14 起为
# 检查点制 V1（30 分钟 9 档）；10-13 盘后才部署 10 分钟制、10-14 盘中急修
# 定稿均匀网格，10-14 为混档过渡日（上午留有 585/595/… 旧键，按 V2 读
# 与推断时代行为一致），故 V2 切换日=2026-10-14。
_GRID_V1_START_DATE = "2026-09-14"
_GRID_V2_START_DATE = "2026-10-14"
_AUCTION_CHECKPOINT_MINUTE = 565
_CHECKPOINT_MODE = "checkpoints"
_CHECKPOINT_PAYLOAD_MODE = "checkpoint_v2"
_LEGACY_MODE = "legacy_windows"
_AUCTION_SOURCE = "thsdk_auction_wencai"
_SECTOR_SOURCE = "eastmoney_sector_fund_flow"
_SOURCE_CACHE_TTL_SECONDS = _INTRADAY_INTERVAL_MINUTES * 60
_PARTIAL_CACHE_TTL_SECONDS = 45
_SNAPSHOT_REPAIR_MAX_AGE_SECONDS = 45 * 60
_UNAVAILABLE_CACHE_TTL_SECONDS = 20
_SOURCE_REQUEST_TIMEOUT_SECONDS = 5
_SOURCE_GLOBAL_TIMEOUT_SECONDS = 14
# 资金分层替补源独立预算铁律（2026-10-20 09:40 断线教训）：任何新接
# 分层源不得继承主源共享 deadline——push2delay 脉冲封锁期主源把共享预算
# 耗尽，替补 0 预算起步必挂。分层曲线 2026-10-22 已换源 ths 单源主采
# （见 _TIER_THS_CUTOVER_DATE 注释），东财 union/bkzj 踢出曲线链。
_TIER_FALLBACK_TIMEOUT_SECONDS = 8
# tier 断供补采窗（2026-10-20 14:00 断点）：ready 收货时三源全空 → 拒收
# 触发 60s 退避重试，但仅限 bucket 后 9 分钟内（跨入下一 bucket 前放弃），
# 防尾盘/闭市后永远收不了货的活锁——超窗照常收货，断线披露交前端
_INTRADAY_TIER_RETRY_WINDOW_MINUTES = 9
# 第三兜底（2026-10-20 拍板双替补链）：同花顺 wencai 全市场逐股四档。
# 独立预算 12s（游客会话 connect 重试1次+查询实测 1.5~2s，余量充足）。
_TIER_THS_TIMEOUT_SECONDS = 12
_TIER_SINA_TIMEOUT_SECONDS = 10
_THS_MARKET_METHOD = "ths_market_v1"
_SINA_MARKET_METHOD = "sina_moneyflow_v1"
_SINA_TIER_MIN_ROWS = 3500
_SINA_MONEYFLOW_URL = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.ssl_bkzj_ssggzj"
_SINA_PAGE_SIZE = 2000
_SINA_MAX_PAGES = 5
_SINA_ASHARE_PREFIXES = ("sh60", "sh68", "sz00", "sz30")
# 分层曲线换源日（2026-10-22 用户拍板）：此后档位曲线只认 ths 注入
# （market.tier_method 标注），东财 union/bkzj 不再作为曲线源；
# 历史档按旧优先级兼容读取（断线披露红线：历史不造假回填）。
_TIER_THS_CUTOVER_DATE = "2026-10-22"
_THS_TIER_MIN_ROWS = 4000  # 沪深有效行门槛（竞价 partial 同阈值），不足 fail-closed
_THS_TIER_QUERY = "今日超大单净额，今日大单净额，今日中单净额，今日小单净额"
_THS_TIER_COLUMN_PREFIXES = {
    "super_large_net_yi": "特大单净额",
    "large_net_yi": "dde大单净额",
    "mid_net_yi": "中单净额",
    "small_net_yi": "小单净额",
}


def _snapshot_tier_missing(snapshot: dict) -> bool:
    """分层四档断供检测（2026-10-22 换源后：ths wencai 单源主采）。

    纯查已采块不发请求：ths 采集成功时四档完整注入主块 market 且
    tier_method=ths_market_v1；任一字段缺失即断供。
    东财 union/bkzj 不再参与曲线判定（用户拍板踢出曲线链）。
    调度器 ready 收货前调，断供则补采窗内拒收重试（重铸 ths 预算重拉）。
    """
    market = ((snapshot.get("stock_level") or {}).get("market")) or {}
    if str(market.get("tier_method") or "") == _THS_MARKET_METHOD:
        totals = {tier: market.get(tier) for tier in _TIER_FLOW_KEYS}
        if all(value is not None for value in totals.values()):
            return False
    return True


_source_outage_probe_cache: dict[tuple[str, str], dict] = {}
_source_outage_probe_lock = Lock()


def _classify_source_family_health(
    fresh: bool,
    eastmoney_down: bool,
    ths_down: bool,
    tencent_down: bool,
) -> dict:
    """P0-4 纯矩阵：仅新鲜快照下三族同刻均不可用才放行。"""
    em_down = bool(fresh and eastmoney_down)
    ths_unavailable = bool(fresh and ths_down)
    tencent_unavailable = bool(fresh and tencent_down)
    return {
        "fresh": bool(fresh),
        "eastmoney_down": em_down,
        "ths_down": ths_unavailable,
        "tencent_down": tencent_unavailable,
        "all_down": bool(em_down and ths_unavailable and tencent_unavailable),
    }


def _probe_tencent_family(trade_date: str, bucket: str) -> dict:
    """东财+THS 同档均失败时探测腾讯；同档缓存，避免 5 秒 tick 风暴。"""
    cache_key = (trade_date, bucket)
    with _source_outage_probe_lock:
        stale_keys = [key for key in _source_outage_probe_cache if key[0] != trade_date]
        for key in stale_keys:
            _source_outage_probe_cache.pop(key, None)
        cached = _source_outage_probe_cache.get(cache_key)
    if cached is not None:
        return dict(cached)
    try:
        session_date, minutes = _tencent_amount_minutes("sh000001")
        available = bool(session_date == trade_date and minutes)
        detail = f"session_date={session_date or 'missing'} minutes={len(minutes)}"
    except Exception as exc:
        available = False
        detail = f"probe_error={type(exc).__name__}"
        logger.warning("source_outage_tencent_probe_failed bucket=%s error_type=%s",
                       bucket, type(exc).__name__)
    result = {"available": available, "detail": detail}
    with _source_outage_probe_lock:
        _source_outage_probe_cache[cache_key] = dict(result)
    return result


def _tier_fallback_deadline(
    shared_deadline: float | None,
    budget_seconds: float = _TIER_FALLBACK_TIMEOUT_SECONDS,
) -> float | None:
    """替补源起跑预算：独立铸币，绝不继承共享 deadline。

    参数值不用，仅作 None 闸门（手动路径无共享预算时维持旧语义：
    None=逐请求默认超时）；联审 2026-10-20 建议显式说明，防误读为继承。
    budget_seconds 由各替补源自带（bkzj 8s / ths 12s）。

    共享预算被主源耗尽正是触发替补的时刻（覆盖率不足），继承它=替补
    0 预算起步必挂——2026-10-20 09:40/10:00 断线根因，回归测试锁死。
    """
    if shared_deadline is None:
        return None
    return time.monotonic() + budget_seconds
_SOURCE_CACHE_MAX_ITEMS = 256
_SNAPSHOT_SCHEMA_VERSION = 10
# v8 起条目附带四档资金净额（f66/f72/f78/f84）；v9 起附带个股级精确聚合
# （stock_level 并集 + top_contributors/CR3）。旧版本快照缺这些字段，
# 聚合层用 .get 容忍缺失，读取层也要继续放行。
# v10 起动态板带「今日净额保送」（today_fast_track），宇宙构成变了——
# 旧版快照缺整块板而非缺可选富化字段，故不再复用 v9 及更早的行。
_SNAPSHOT_REUSABLE_VERSIONS = (10,)
_DYNAMIC_POSITIVE_LIMIT = 18
_DYNAMIC_RISK_LIMIT = 8
# 今日净额保送：今日主力净额绝对榜前N的板无视多日加权分直进宇宙。
# 判例 8/25 液冷服务器 +86.5亿=全场第1、5日-235亿 → 加权分65.5排正面第120名，
# 单日最强板在作战条查无此人。保送只管进宇宙，判词引擎照常定性（大概率主动回流）。
_DYNAMIC_TODAY_TOP_FAST_TRACK = 5
_source_cache: dict[str, tuple[float, dict]] = {}
_source_cache_lock = Lock()
_snapshot_flights: dict[str, Event] = {}
_snapshot_flights_lock = Lock()

_CATEGORY_CODES = {
    "industry": "m:90+s:4",
    "subindustry": "m:90+t:2",
    "theme": "m:90+t:3",
}

# Logical camps cover the whole A-share market, not just a tech-vs-defense
# seesaw. Board names must match Eastmoney's industry/theme list exactly,
# otherwise the spec is silently skipped and the partial-match count rises.
_CAMP_ORDER: tuple[tuple[str, str], ...] = (
    ("technology", "科技"),
    ("defense", "防守"),
    ("finance", "金融"),
    ("cyclical", "周期"),
    ("healthcare", "医药"),
    ("newenergy", "新能源"),
    ("military", "军工"),
    ("auto", "汽车"),
    ("emerging", "动态新方向"),
)
_CAMP_LABELS: dict[str, str] = dict(_CAMP_ORDER)
_CAMP_RANK: dict[str, int] = {camp: idx for idx, (camp, _) in enumerate(_CAMP_ORDER)}

# 四档资金净额字段（东财 f66/f72/f78/f84，单位亿）：超大单/大单/中单/小单。
# 主力净额 = 超大单 + 大单；中单+小单≈散户对手盘。
_TIER_FLOW_KEYS = ("super_large_net_yi", "large_net_yi", "mid_net_yi", "small_net_yi")

# 个股级精确聚合：按板块成分股拉个股资金流，阵营/子组按唯一个股加总，
# 彻底消除板块成分重叠带来的重复计账（排名折扣只是压低而非消除）。
# 成分股加总与板块级 f62/f66 实测一致（通信设备 118.73亿/107.03亿 分毫不差）。
# v4：口径收紧为沪深A股，剔除北交所成分（单日实测 270 只混入，四档虚增约 2 亿）。
_STOCK_LEVEL_METHOD = "stock_level_union_v4"
_STOCK_LEVEL_MAX_BOARDS = 120
_STOCK_LEVEL_WORKERS = 12
_STOCK_LEVEL_COVERAGE_THRESHOLD = 0.85
# 东财 clist 游客口径单页上限 100 行（pz>100 静默截断），必须翻页拉全成分。
# 页数上限兜底极端超大板块：fid=f62 是带符号降序，若在最大净流出股之前
# 截断，四档净额会系统性偏正。16 页=1600 只覆盖现存最大概念板块（约1400只）；
# 配合 total 核对（constituent_count 取 max(抓到, total)），真超限时覆盖率
# 门槛会把该板判为「不发布精确值」而不是发布偏正的假精确值。
_STOCK_LEVEL_PAGE_SIZE = 100
_STOCK_LEVEL_MAX_PAGES = 16
# 东财 clist 轮询域名链（niuone 仓库引路，2026-10-20 实测验证）：编号域
# N.push2 与 push2delay 同协议同字段（f62/f66/f72/f78/f84 四档齐全），当日实测
# 1/2/10/12/13/15/16/17/18 活、82 半死（TLS 握手成但无响应体）；编号域存活随
# 时间漂移，选 3 个头部+主域共 4 域（当日实测首响应最快且响应体完整），挂了顺位
# 下一个；存活名单漂移时按本坑实测方法复测扩链。防的是单域名脉冲封锁
# （2026-10-20 14:00 Remote end closed：同域重试全废，换域即活）；族级封锁
# 仍需 bkzj/ths 替补（已知坑 #8），此链只是主源内加固。
_EASTMONEY_CLIST_HOSTS = (
    "https://push2delay.eastmoney.com",
    "https://1.push2.eastmoney.com",
    "https://12.push2.eastmoney.com",
    "https://15.push2.eastmoney.com",
)
# clist 瞬断常见且可恢复；仅在该请求边界有限重试，rc=102 仍立即拉黑。
_STOCK_LEVEL_REQUEST_RETRIES = 2
# 整轮全部连接类失败＝源级持续拒连（2026-10-12 实测：限流封禁期间每分钟
# 200+ 请求会不断给封禁续期）：进入全局冷却，期内不发请求、板块照记失败
# 保持覆盖率口径；到期后下一轮即探测，恢复自愈。连续触发按 5 分钟起步
# 指数退避，封顶 30 分钟；任一板成功即清零升级计数。
_CLIST_COOLDOWN_BASE_SECONDS = 300.0
_CLIST_COOLDOWN_MAX_SECONDS = 1800.0
_CLIST_COOLDOWN_MIN_BOARDS = 8
_CLIST_PROBE_BOARDS = 3  # 恢复探测最多试几个板（防单板确定性空结果误判软封禁）
_clist_cooldown_until = 0.0
_clist_cooldown_streak = 0
_clist_breaker_lock = Lock()


# 东财 push2 clist 熔断的共享读写口（2026-11-23）：板块成分归档（stock_fund_archive）
# 与下钻 f62 资金榜（sector_linkage）同属 push2 clist，封禁是源级的，必须共用同一
# 冷却——此前两处绕开熔断照打，限流期每晚 70+ 板连打给封禁续期。
def clist_blocked() -> bool:
    return time.monotonic() < _clist_cooldown_until


def clist_cooldown_remaining() -> float:
    return max(0.0, _clist_cooldown_until - time.monotonic())


def clist_probing() -> bool:
    """冷却已到期但尚未确认恢复：调用方只许发一个探测请求。"""
    return _clist_cooldown_streak > 0 and not clist_blocked()


def clist_trip(reason: str) -> int:
    """记一次源级拒连：5 分钟起步指数退避、封顶 30 分钟。返回冷却秒数。"""
    global _clist_cooldown_until, _clist_cooldown_streak
    with _clist_breaker_lock:
        _clist_cooldown_streak += 1
        seconds = min(
            _CLIST_COOLDOWN_BASE_SECONDS * (2 ** (_clist_cooldown_streak - 1)),
            _CLIST_COOLDOWN_MAX_SECONDS,
        )
        _clist_cooldown_until = time.monotonic() + seconds
    logger.warning("东财 clist 源级拒连（%s），冷却 %d 秒后单请求探测", reason, int(seconds))
    return int(seconds)


def clist_record_success() -> None:
    global _clist_cooldown_until, _clist_cooldown_streak
    with _clist_breaker_lock:
        _clist_cooldown_streak = 0
        _clist_cooldown_until = 0.0
# clist fs=b: 恒拒答(rc=102)的板块进程级拉黑：首轮识破后本轮起直接跳过，
# 不再每轮扫描每板块刷 WARNING（2026-09-16 审查 P2-1：消费风格/红利股/
# 东方财富热股等 8 板块，每天 130 条告警全是它们）
_unservable_boards: set[str] = set()
_unservable_boards_lock = Lock()
# 北交所个股（43/83/87/88/92 开头）常挂在沪深行业/概念板块名下，但其涨跌停
# 幅度与流动性结构和沪深差异大，混入会污染四档资金口径，个股级聚合一律跳过。
_BEIJING_EXCHANGE_CODE_PREFIXES = ("43", "83", "87", "88", "92")


def _is_beijing_exchange_code(code: str) -> bool:
    return str(code).startswith(_BEIJING_EXCHANGE_CODE_PREFIXES)

_CAMP_FLOW_SUBGROUPS = {
    "technology": (
        ("semiconductor", "半导体产业链", ("半导体产业链",), ("半导体", "芯片", "封装", "光刻", "存储", "集成电路")),
        ("computing", "算力硬件", ("算力硬件", "光通信", "算力材料"), ("算力", "CPO", "光模块", "光通信", "光纤", "服务器", "液冷", "PCB", "通信")),
        ("ai_application", "AI应用", ("AI应用", "软件设备"), ("AI", "人工智能", "大模型", "数据", "软件", "云计算", "信创", "计算机")),
        ("smart_manufacturing", "智能制造", ("智能制造", "高端制造"), ("机器人", "工业母机", "机器视觉", "自动化", "智能制造")),
        ("electronic_terminal", "电子终端", ("电子终端", "硬件终端"), ("消费电子", "元件", "射频", "电子终端")),
    ),
    "defense": (
        ("resource", "资源防守", ("资源防守",), ("电力", "煤炭", "石油", "油气", "黄金", "贵金属")),
        ("dividend", "高股息", ("高股息", "高股息防守"), ("银行", "红利", "高股息")),
        ("consumer", "消费防守", ("消费防守",), ("消费", "白酒", "食品", "饮料", "零售", "家电", "养殖", "农业")),
    ),
}

# One primary Eastmoney board per logical direction. This avoids double counting
# overlapping concept universes while still exposing CPO and PCB separately.
_DIRECT_BOARD_SPECS = (
    {"sector": "半导体", "side": "technology", "cluster": "科技核心", "kind": "industry", "names": ("半导体",), "taxonomy_level": "parent"},
    {"sector": "半导体设备", "side": "technology", "cluster": "半导体产业链", "kind": "subindustry", "board_kind": "industry", "names": ("半导体设备",), "taxonomy_level": "child", "parent_sector": "半导体"},
    {"sector": "半导体材料", "side": "technology", "cluster": "半导体产业链", "kind": "subindustry", "board_kind": "industry", "names": ("半导体材料",), "taxonomy_level": "child", "parent_sector": "半导体"},
    {"sector": "数字芯片设计", "side": "technology", "cluster": "半导体产业链", "kind": "subindustry", "board_kind": "industry", "names": ("数字芯片设计",), "taxonomy_level": "child", "parent_sector": "半导体"},
    {"sector": "模拟芯片设计", "side": "technology", "cluster": "半导体产业链", "kind": "subindustry", "board_kind": "industry", "names": ("模拟芯片设计",), "taxonomy_level": "child", "parent_sector": "半导体"},
    {"sector": "集成电路封测", "side": "technology", "cluster": "半导体产业链", "kind": "subindustry", "board_kind": "industry", "names": ("集成电路封测",), "taxonomy_level": "child", "parent_sector": "半导体"},
    {"sector": "CPO", "side": "technology", "cluster": "光通信", "kind": "theme", "names": ("CPO概念",)},
    {"sector": "PCB", "side": "technology", "cluster": "算力材料", "kind": "theme", "names": ("PCB",)},
    {"sector": "人工智能", "side": "technology", "cluster": "科技核心", "kind": "theme", "names": ("人工智能",)},
    {"sector": "通信", "side": "technology", "cluster": "科技核心", "kind": "industry", "names": ("通信设备",)},
    {"sector": "机器人", "side": "technology", "cluster": "高端制造", "kind": "theme", "names": ("机器人概念",)},
    {"sector": "计算机", "side": "technology", "cluster": "软件设备", "kind": "industry", "names": ("计算机设备",)},
    {"sector": "消费电子", "side": "technology", "cluster": "硬件终端", "kind": "industry", "names": ("消费电子",)},
    {"sector": "电力", "side": "defense", "cluster": "资源防守", "kind": "industry", "names": ("电力",)},
    {"sector": "煤炭", "side": "defense", "cluster": "资源防守", "kind": "industry", "names": ("煤炭开采",)},
    {"sector": "石油", "side": "defense", "cluster": "资源防守", "kind": "industry", "names": ("油气开采Ⅱ", "炼化及贸易")},
    {"sector": "黄金", "side": "defense", "cluster": "资源防守", "kind": "industry", "names": ("贵金属",)},
    {"sector": "银行", "side": "defense", "cluster": "高股息", "kind": "industry", "names": ("银行Ⅱ",)},
    {"sector": "红利", "side": "defense", "cluster": "高股息", "kind": "theme", "names": ("红利股",)},
    {"sector": "消费", "side": "defense", "cluster": "消费防守", "kind": "theme", "names": ("消费风格",)},
    {"sector": "白酒", "side": "defense", "cluster": "消费防守", "kind": "industry", "names": ("白酒Ⅱ",)},
    {"sector": "证券", "side": "finance", "cluster": "非银金融", "kind": "industry", "names": ("证券Ⅱ",)},
    {"sector": "保险", "side": "defense", "cluster": "高股息", "kind": "industry", "names": ("保险Ⅱ",)},
    {"sector": "多元金融", "side": "finance", "cluster": "非银金融", "kind": "industry", "names": ("多元金融",)},
    {"sector": "钢铁", "side": "cyclical", "cluster": "周期资源", "kind": "industry", "names": ("普钢",)},
    {"sector": "有色", "side": "cyclical", "cluster": "周期资源", "kind": "industry", "names": ("工业金属",)},
    {"sector": "化工", "side": "cyclical", "cluster": "周期资源", "kind": "industry", "names": ("化学制品",)},
    {"sector": "机械", "side": "cyclical", "cluster": "周期制造", "kind": "industry", "names": ("工程机械",)},
    {"sector": "化学制药", "side": "healthcare", "cluster": "医药核心", "kind": "industry", "names": ("化学制药",)},
    {"sector": "中药", "side": "healthcare", "cluster": "医药核心", "kind": "industry", "names": ("中药Ⅱ",)},
    {"sector": "医疗器械", "side": "healthcare", "cluster": "医药核心", "kind": "industry", "names": ("医疗器械",)},
    {"sector": "电池", "side": "newenergy", "cluster": "新能源", "kind": "industry", "names": ("电池",)},
    {"sector": "光伏", "side": "newenergy", "cluster": "新能源", "kind": "industry", "names": ("光伏设备",)},
    {"sector": "风电", "side": "newenergy", "cluster": "新能源", "kind": "industry", "names": ("风电设备",)},
    {"sector": "航空装备", "side": "military", "cluster": "军工", "kind": "industry", "names": ("航空装备Ⅱ",)},
    {"sector": "军工电子", "side": "military", "cluster": "军工", "kind": "industry", "names": ("军工电子Ⅱ",)},
    {"sector": "乘用车", "side": "auto", "cluster": "汽车", "kind": "industry", "names": ("乘用车",)},
    {"sector": "汽车零部件", "side": "auto", "cluster": "汽车", "kind": "industry", "names": ("汽车零部件",)},
)

_DYNAMIC_BOARD_RULES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("technology", "算力硬件", ("算力", "CPO", "光模块", "光通信", "光纤", "服务器", "液冷", "PCB", "高速连接")),
    ("technology", "半导体产业链", ("半导体", "芯片", "封装", "光刻", "存储", "内存", "碳化硅", "中芯", "海思", "集成电路")),
    ("technology", "AI应用", ("人工智能", "AI", "大模型", "数据要素", "软件", "云计算", "鸿蒙", "信创", "移动支付")),
    ("technology", "智能制造", ("机器人", "工业母机", "机器视觉", "自动化", "专用设备")),
    ("technology", "电子终端", ("消费电子", "元件", "电子", "毫米波", "射频", "通信", "5G")),
    # 避险阵营动态板（金价链+高股息）：与 02 区 L3 避险名单同一语义——
    # 此前"黄金概念"挂 cyclical 有色资源、"银行/保险概念"挂 finance 大金融，
    # 与直连板黄金=defense 同屏两个阵营（2026-08-22 口径对齐收口）
    ("defense", "避险防守", ("黄金", "贵金属", "白银", "珠宝", "饰品", "银行", "保险", "红利", "高股息")),
    ("finance", "大金融", ("证券", "金融", "期货", "互联金融", "多元金融")),
    ("cyclical", "有色资源", ("有色", "金属", "稀土", "铜", "铝")),
    ("cyclical", "传统周期", ("煤炭", "钢铁", "化工", "石油", "油气", "氦气", "水泥", "建材", "航运")),
    ("healthcare", "医药医疗", ("医", "药", "疗", "疫", "病毒", "肝", "癌", "瘤", "CXO", "CRO", "CDMO", "GLP", "CAR-T", "病原体", "免疫", "透析", "蛋白", "基因", "细胞", "抗体", "靶向", "阿兹海默", "核药", "青蒿", "减肥")),
    ("newenergy", "新能源", ("新能源", "光伏", "风电", "储能", "锂电", "电池", "充电桩", "氢能")),
    ("military", "国防军工", ("军工", "国防", "航空", "航天", "兵装", "船舶", "卫星", "无人机")),
    ("auto", "汽车产业链", ("汽车", "整车", "零部件", "智能驾驶", "无人驾驶", "车联网")),
    ("defense", "消费防守", ("消费", "白酒", "食品", "饮料", "零售", "家电", "养殖", "农业")),
    ("defense", "高股息防守", ("红利", "高股息", "公用事业", "电力", "燃气")),
)

_DYNAMIC_EXCLUDED_KEYWORDS = (
    "昨日", "涨停", "跌停", "融资融券", "沪股通", "深股通", "基金重仓",
    "机构重仓", "QFII", "MSCI", "富时罗素", "标普", "预亏", "预减",
    "转债标的", "参股", "高送转", "破净股", "百元股", "历史新高",
    "近期新高", "中报", "年报", "季报", "上证", "深成", "沪深", "中证",
    "深证", "创业板", "科创板", "大盘股", "中盘股", "小盘股", "微盘股",
    "证金持股", "成份股", "指数", "综指", "风格", "标准普尔", "地域板块",
    "昨日连板", "昨日首板", "HS300", "SZ50", "100R",
)


def _cache_ttl_for(value: dict) -> int:
    status = value.get("status")
    if status == "partial":
        return _PARTIAL_CACHE_TTL_SECONDS
    if status == "unavailable":
        return _UNAVAILABLE_CACHE_TTL_SECONDS
    return _SOURCE_CACHE_TTL_SECONDS


def _cache_get(key: str) -> dict | None:
    with _source_cache_lock:
        value = _source_cache.get(key)
        if value and time.time() - value[0] < _cache_ttl_for(value[1]):
            return value[1]
        if value:
            _source_cache.pop(key, None)
    return None


def _cache_set(key: str, value: dict) -> None:
    with _source_cache_lock:
        _source_cache[key] = (time.time(), value)
        if len(_source_cache) > _SOURCE_CACHE_MAX_ITEMS:
            oldest = sorted(_source_cache.items(), key=lambda entry: entry[1][0])
            for stale_key, _ in oldest[:len(_source_cache) - _SOURCE_CACHE_MAX_ITEMS]:
                _source_cache.pop(stale_key, None)


def _singleflight_enter(key: str) -> tuple[bool, Event]:
    with _snapshot_flights_lock:
        event = _snapshot_flights.get(key)
        if event is not None:
            return False, event
        event = Event()
        _snapshot_flights[key] = event
        return True, event


def _singleflight_leave(key: str, event: Event) -> None:
    with _snapshot_flights_lock:
        current = _snapshot_flights.get(key)
        if current is event:
            _snapshot_flights.pop(key, None)
            event.set()


_snapshot_storage_lock = Lock()
# 每库每进程只补一次建表（终审 2026-11-03：原先每次读写都跑一遍 DDL+commit，
# 盘中轮询持续抢 reviews.db 写锁）；按目标库路径记忆，测试热切换 db.DB_PATH
# 到临时库时仍会为新库各补一次。
_snapshot_storage_ensured_paths: set[str] = set()


def _ensure_snapshot_storage() -> None:
    path = str(db.DB_PATH)
    if path in _snapshot_storage_ensured_paths:
        return
    with _snapshot_storage_lock:
        if path in _snapshot_storage_ensured_paths:
            return
        with closing(db_get_conn()) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS market_sector_snapshots (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    trade_date    TEXT NOT NULL,
                    snapshot_key  TEXT NOT NULL,
                    source        TEXT NOT NULL,
                    payload       TEXT NOT NULL,
                    created_at    TEXT DEFAULT (datetime('now','localtime')),
                    UNIQUE(trade_date, snapshot_key, source)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_market_sector_snapshots_date "
                "ON market_sector_snapshots(trade_date, snapshot_key DESC)"
            )
            conn.commit()
        _snapshot_storage_ensured_paths.add(path)


def _is_intraday_window(now: datetime | None = None) -> bool:
    now = now or datetime.now().astimezone()
    if now.weekday() >= 5:
        return False
    minute_of_day = now.hour * 60 + now.minute
    return (570 <= minute_of_day <= 690) or (780 <= minute_of_day <= 900)


def _is_intraday_display_window(now: datetime | None = None) -> bool:
    now = now or datetime.now().astimezone()
    if now.weekday() >= 5:
        return False
    minute_of_day = now.hour * 60 + now.minute
    return _AUCTION_CHECKPOINT_MINUTE <= minute_of_day <= 900


def _is_live_trade_date(trade_date: str, now: datetime | None = None) -> bool:
    now = now or datetime.now().astimezone()
    return trade_date == now.date().isoformat() and _is_intraday_window(now)


def _thirty_minute_bucket(now: datetime | None = None) -> str:
    now = (now or datetime.now().astimezone()).replace(second=0, microsecond=0)
    minute = now.minute - now.minute % _INTRADAY_INTERVAL_MINUTES
    return now.replace(minute=minute).strftime("%Y-%m-%d %H:%M")


_PERSIST_GRACE_SECONDS = 90
_PERSIST_CATCHUP_GRACE_SECONDS = 600
_SESSION_WINDOW_END_MINUTES = (690, 900)


def _persist_bucket_key(now: datetime | None = None) -> str | None:
    """Return the fixed checkpoint currently inside its short capture window."""
    return _intraday_capture_due(now)


def _is_thirty_minute_snapshot(snapshot_key: str) -> bool:
    try:
        snapshot_at = datetime.strptime(snapshot_key, "%Y-%m-%d %H:%M")
        minute_of_day = snapshot_at.hour * 60 + snapshot_at.minute
        return minute_of_day in _INTRADAY_WINDOW_START_MINUTES
    except (TypeError, ValueError):
        return False


def _is_supported_sector_snapshot(snapshot_key: str, payload: dict) -> bool:
    try:
        snapshot_at = datetime.strptime(snapshot_key, "%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return False
    minute_of_day = snapshot_at.hour * 60 + snapshot_at.minute
    if payload.get("snapshot_mode") == _CHECKPOINT_PAYLOAD_MODE:
        # 10 分钟制 V2 + 历史 V1 并存判定（±1 分钟容忍）：新日新档 + 切换日前
        # 留档的 30 分钟旧档都合法，避免切换日历史行被误滤掉
        return _minute_near_any_checkpoint(minute_of_day, _INTRADAY_CHECKPOINT_MINUTES) \
            or _minute_near_any_checkpoint(minute_of_day, _INTRADAY_CHECKPOINT_MINUTES_V1)
    return minute_of_day in _LEGACY_WINDOW_START_MINUTES


def _minute_near_any_checkpoint(minute_of_day: int, checkpoints: tuple) -> bool:
    """±_CHECKPOINT_MINUTE_TOLERANCE 分钟内命中任一采样点。"""
    return any(
        abs(minute_of_day - checkpoint) <= _CHECKPOINT_MINUTE_TOLERANCE
        for checkpoint in checkpoints
    )


def _checkpoint_grid_of_trade_date(trade_date: str) -> tuple | None:
    """按交易日选采样网格（终审 2026-11-03：切换日常量定档，替代按留档行推断）。

    ≥_GRID_V2_START_DATE → 均匀 10 分钟制 26 档；V1 时代 → 30 分钟制 9 档；
    更早（无检查点留档）→ None，读侧回落 legacy 窗口口径。10-14 混档
    过渡日按 V2 读，与推断时代行为一致。
    """
    if trade_date >= _GRID_V2_START_DATE:
        return _INTRADAY_CHECKPOINT_MINUTES
    if trade_date >= _GRID_V1_START_DATE:
        return _INTRADAY_CHECKPOINT_MINUTES_V1
    return None


def _snapshot_generated_at(snapshot: dict) -> datetime | None:
    try:
        value = datetime.fromisoformat(str(snapshot.get("generated_at") or ""))
        if value.tzinfo is None:
            value = value.replace(tzinfo=datetime.now().astimezone().tzinfo)
        return value
    except (TypeError, ValueError):
        return None


def _is_late_capture(captured_at: str | None, planned_at: str | None) -> bool:
    market_tz = ZoneInfo("Asia/Shanghai")
    try:
        captured = datetime.fromisoformat(str(captured_at))
        if captured.tzinfo is None:
            captured = captured.replace(tzinfo=market_tz)
        planned = datetime.strptime(str(planned_at), "%Y-%m-%d %H:%M")
        planned = planned.replace(tzinfo=market_tz)
        return (captured - planned).total_seconds() > _PERSIST_GRACE_SECONDS
    except (TypeError, ValueError):
        return False


def _snapshot_age_seconds(snapshot: dict, now: datetime | None = None) -> int | None:
    generated_at = _snapshot_generated_at(snapshot)
    if generated_at is None:
        return None
    current = now or datetime.now().astimezone()
    return max(0, int((current - generated_at.astimezone(current.tzinfo)).total_seconds()))


def _with_snapshot_age(snapshot: dict) -> dict:
    age = _snapshot_age_seconds(snapshot)
    return {**snapshot, "snapshot_age_seconds": age, "snapshot_age": age}


def _snapshot_tier_rank(snapshot: dict) -> int:
    """2026-12-18 进化审：分层资金质量等级（THS=3 > 东财bkzj=2 > 新浪=1 > 缺档=0）。

    防止同档补采拿到有效主源或容灾分层后，因动态板块数偶然少 1 个而被旧空档拒覆盖，
    同时也防止后续空档覆盖掉已落库的 THS/容灾快照。
    """
    if not _snapshot_tier_missing(snapshot):
        return 3
    _, fb_source = _extract_post_cutover_fallback_tier(snapshot)
    if fb_source == _INDUSTRY_PARTITION_METHOD:
        return 2
    if fb_source == _SINA_MARKET_METHOD:
        return 1
    return 0


def _snapshot_quality(snapshot: dict) -> tuple[int, int, float, int, float]:
    status_rank = {"unavailable": 0, "partial": 1, "degraded": 1, "ready": 2}.get(
        str(snapshot.get("status") or ""), 0,
    )
    tier_rank = _snapshot_tier_rank(snapshot)
    coverage = float(snapshot.get("coverage") or 0.0)
    complete_count = sum(
        1 for item in snapshot.get("items", [])
        if isinstance(item, dict) and item.get("eligible_for_spotlight")
    )
    generated_at = _snapshot_generated_at(snapshot)
    generated_ts = generated_at.timestamp() if generated_at is not None else 0.0
    return status_rank, tier_rank, coverage, complete_count, generated_ts


def _persist_sector_snapshot(snapshot: dict) -> bool:
    now = datetime.now().astimezone()
    bucket_key = _persist_bucket_key(now)
    if (
        bucket_key is None
        or str(snapshot.get("trade_date") or "") != now.date().isoformat()
        or snapshot.get("status") not in ("ready", "partial", "degraded")
        or not snapshot.get("items")
    ):
        return False
    try:
        _ensure_snapshot_storage()
        trade_date = str(snapshot.get("trade_date") or "")
        snapshot_key = bucket_key
        source = str(snapshot.get("source") or _SECTOR_SOURCE)
        captured_at = snapshot.get("generated_at") or datetime.now().astimezone().isoformat()
        stored_snapshot = {
            **snapshot,
            "snapshot_mode": _CHECKPOINT_PAYLOAD_MODE,
            "planned_at": snapshot_key,
            "captured_at": captured_at,
            "backfilled": _is_late_capture(captured_at, snapshot_key),
        }
        with closing(db_get_conn()) as conn:
            existing_row = conn.execute(
                """SELECT payload FROM market_sector_snapshots
                   WHERE trade_date=? AND snapshot_key=? AND source=?""",
                (trade_date, snapshot_key, source),
            ).fetchone()
            if existing_row:
                try:
                    existing = json.loads(existing_row[0])
                except (TypeError, json.JSONDecodeError):
                    existing = {}
                same_schema = existing.get("schema_version") == stored_snapshot.get("schema_version")
                if same_schema and _snapshot_quality(stored_snapshot) < _snapshot_quality(existing):
                    return False
            conn.execute(
                """
                INSERT INTO market_sector_snapshots
                    (trade_date, snapshot_key, source, payload)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(trade_date, snapshot_key, source) DO UPDATE SET
                    payload=excluded.payload,
                    created_at=datetime('now','localtime')
                """,
                (
                    trade_date,
                    snapshot_key,
                    source,
                    json.dumps(stored_snapshot, ensure_ascii=False, separators=(",", ":")),
                ),
            )
            conn.commit()
        return True
    except Exception:
        # Persistence must never make a live data request fail.
        logger.exception("sector_snapshot_persist_failed")
        return False


_payload_memo: dict[str, dict] = {}
_PAYLOAD_MEMO_MAX_ITEMS = 512
_payload_memo_lock = Lock()


def _memoized_payload(memo_key: str, raw: str) -> dict | None:
    """Parse a persisted snapshot payload once per (row, created_at) version.

    Cached payloads are shared across requests and must be treated read-only.
    """
    with _payload_memo_lock:
        hit = _payload_memo.get(memo_key)
    if hit is not None:
        return hit
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(value, dict):
        return None
    with _payload_memo_lock:
        _payload_memo[memo_key] = value
        while len(_payload_memo) > _PAYLOAD_MEMO_MAX_ITEMS:
            _payload_memo.pop(next(iter(_payload_memo)))
    return value


def _read_sector_snapshots(trade_date: str, limit: int = 48) -> list[dict]:
    try:
        _ensure_snapshot_storage()
        # Read the full session so legacy 5-minute rows can be reduced to
        # trading-hours-only 30-minute points without losing the close.
        query_limit = 240
        with closing(db_get_conn()) as conn:
            rows = conn.execute(
                """
                SELECT snapshot_key, payload, created_at
                FROM market_sector_snapshots
                WHERE trade_date = ? AND source = ?
                ORDER BY snapshot_key DESC
                LIMIT ?
                """,
                (trade_date, _SECTOR_SOURCE, query_limit),
            ).fetchall()
        result = []
        for snapshot_key, payload, created_at in rows:
            try:
                if not str(snapshot_key).startswith(f"{trade_date} "):
                    continue
                memo_key = f"{snapshot_key}|{created_at}|{len(payload or '')}"
                value = _memoized_payload(memo_key, payload)
                if value is not None and _is_supported_sector_snapshot(snapshot_key, value):
                    result.append({
                        "snapshot_key": snapshot_key,
                        "payload": value,
                        "created_at": created_at,
                    })
                    if len(result) >= limit:
                        break
            except (TypeError, json.JSONDecodeError):
                continue
        # 历史时间线与最新快照共用这份读取结果；同日前一可用检查点能把
        # 报价/个股级富化补回来，不能只在 technology-flow 出口修一次。
        # 回补源必须是原本有效的同 schema 直连档；已被 THS 回补过的档不再
        # 作为下一档来源，避免同一份近似报价沿时间线级联扩散。
        needs_repair = any(_snapshot_all_insufficient(row["payload"]) for row in result)
        ths_quotes = _ths_quote_fallback_by_name(trade_date) if needs_repair else {}
        for index in range(len(result) - 1, -1, -1):
            target = result[index]["payload"]
            if not _snapshot_all_insufficient(target):
                continue
            prior = next((
                row["payload"] for row in result[index + 1:]
                if _is_snapshot_repair_source(target, row["payload"])
            ), None)
            result[index]["payload"] = _repair_persisted_snapshot_quotes(
                target, prior, ths_quotes=ths_quotes,
            )
        return result
    except Exception:
        logger.exception("sector_snapshot_read_failed trade_date=%s", trade_date)
        return []


def _auction_column(row: dict, prefix: str, trade_date: str):
    compact_date = trade_date.replace("-", "")
    exact = f"{prefix}[{compact_date}]"
    if exact in row:
        return row.get(exact)
    return next((value for key, value in row.items() if str(key).startswith(f"{prefix}[")), None)


def _summarize_auction_rows(rows: list[dict], trade_date: str, captured_at: str) -> dict:
    # 口径拍板（8/23 终版）：ST/北交所只过滤「上榜」（_auction_boards 三榜），
    # 汇总资金保持全市场原样——用户明确「资金该是多少就是多少」，勿再扩大过滤面
    normalized = []
    industries: dict[str, dict] = {}
    for row in rows:
        amount_raw = _auction_column(row, "竞价金额", trade_date)
        pct_raw = _auction_column(row, "竞价涨幅", trade_date)
        try:
            amount_yi = round(float(amount_raw) / 100_000_000, 6)
            pct_chg = float(pct_raw)
        except (TypeError, ValueError):
            continue
        if amount_yi < 0:
            continue
        industry_path = str(row.get("所属同花顺行业") or "未分类").strip() or "未分类"
        industry = industry_path.split("-", 1)[0]
        item = {
            "code": str(row.get("股票代码") or ""),
            "name": str(row.get("股票简称") or ""),
            "industry": industry,
            "industry_path": industry_path,
            "amount_yi": amount_yi,
            "pct_chg": pct_chg,
        }
        normalized.append(item)
        bucket = industries.setdefault(industry, {
            "industry": industry,
            "total_amount_yi": 0.0,
            "strong_amount_yi": 0.0,
            "weak_amount_yi": 0.0,
            "up_count": 0,
            "down_count": 0,
            "flat_count": 0,
        })
        bucket["total_amount_yi"] += amount_yi
        if pct_chg > 0:
            bucket["strong_amount_yi"] += amount_yi
            bucket["up_count"] += 1
        elif pct_chg < 0:
            bucket["weak_amount_yi"] += amount_yi
            bucket["down_count"] += 1
        else:
            bucket["flat_count"] += 1

    for bucket in industries.values():
        for key in ("total_amount_yi", "strong_amount_yi", "weak_amount_yi"):
            bucket[key] = round(bucket[key], 2)
        bucket["balance_yi"] = round(
            bucket["strong_amount_yi"] - bucket["weak_amount_yi"], 2,
        )
    industry_rows = sorted(
        industries.values(),
        key=lambda item: (abs(item["balance_yi"]), item["total_amount_yi"], item["industry"]),
        reverse=True,
    )
    strong_amount = sum(item["amount_yi"] for item in normalized if item["pct_chg"] > 0)
    weak_amount = sum(item["amount_yi"] for item in normalized if item["pct_chg"] < 0)
    total_amount = sum(item["amount_yi"] for item in normalized)
    balance = strong_amount - weak_amount
    balance_ratio = balance / total_amount if total_amount else 0.0
    sentiment = "strong" if balance_ratio >= 0.08 else "weak" if balance_ratio <= -0.08 else "balanced"
    sentiment_labels = {"strong": "竞价偏强", "weak": "竞价偏弱", "balanced": "竞价均衡"}
    return {
        "status": "ready" if normalized else "unavailable",
        "status_label": "竞价数据已记录" if normalized else "竞价数据不可用",
        "point_kind": "auction",
        "source": _AUCTION_SOURCE,
        "source_label": "THSDK竞价",
        "trade_date": trade_date,
        "planned_at": f"{trade_date} 09:25",
        "captured_at": captured_at,
        "row_count": len(rows),
        "valid_count": len(normalized),
        "coverage": round(len(normalized) / len(rows) * 100, 1) if rows else 0.0,
        "total_amount_yi": round(total_amount, 2),
        "strong_amount_yi": round(strong_amount, 2),
        "weak_amount_yi": round(weak_amount, 2),
        "balance_yi": round(balance, 2),
        "up_count": sum(item["pct_chg"] > 0 for item in normalized),
        "down_count": sum(item["pct_chg"] < 0 for item in normalized),
        "flat_count": sum(item["pct_chg"] == 0 for item in normalized),
        "sentiment": sentiment,
        "sentiment_label": sentiment_labels[sentiment],
        "industries": industry_rows,
        "strong_industries": sorted(
            (item for item in industry_rows if item["balance_yi"] > 0),
            key=lambda item: item["balance_yi"], reverse=True,
        )[:6],
        "weak_industries": sorted(
            (item for item in industry_rows if item["balance_yi"] < 0),
            key=lambda item: item["balance_yi"],
        )[:6],
        "items": normalized,
    }


def _persist_auction_snapshot(snapshot: dict) -> bool:
    if snapshot.get("status") not in ("ready", "partial", "degraded") or not snapshot.get("items"):
        return False
    try:
        _ensure_snapshot_storage()
        trade_date = str(snapshot.get("trade_date") or "")
        snapshot_key = f"{trade_date} 09:25"
        with closing(db_get_conn()) as conn:
            conn.execute(
                """
                INSERT INTO market_sector_snapshots (trade_date, snapshot_key, source, payload)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(trade_date, snapshot_key, source) DO UPDATE SET
                    payload=excluded.payload,
                    created_at=datetime('now','localtime')
                """,
                (
                    trade_date,
                    snapshot_key,
                    _AUCTION_SOURCE,
                    json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")),
                ),
            )
            conn.commit()
        return True
    except Exception:
        logger.exception("auction_snapshot_persist_failed")
        return False


def _read_auction_snapshot(trade_date: str) -> dict | None:
    try:
        _ensure_snapshot_storage()
        with closing(db_get_conn()) as conn:
            row = conn.execute(
                """SELECT payload, created_at FROM market_sector_snapshots
                   WHERE trade_date=? AND snapshot_key=? AND source=?""",
                (trade_date, f"{trade_date} 09:25", _AUCTION_SOURCE),
            ).fetchone()
        if not row:
            return None
        return _memoized_payload(
            f"auction:{trade_date}|{row[1]}|{len(row[0] or '')}", row[0],
        )
    except Exception:
        logger.exception("auction_snapshot_read_failed trade_date=%s", trade_date)
        return None


def _unavailable_auction_snapshot(trade_date: str, detail: str, status: str = "unavailable") -> dict:
    return {
        "status": status,
        "status_label": "等待09:25竞价" if status == "waiting" else "竞价数据不可用",
        "point_kind": "auction",
        "source": _AUCTION_SOURCE,
        "source_label": "THSDK竞价",
        "trade_date": trade_date,
        "planned_at": f"{trade_date} 09:25",
        "captured_at": None,
        "detail": detail,
        "row_count": 0,
        "valid_count": 0,
        "coverage": 0.0,
        "industries": [],
        "strong_industries": [],
        "weak_industries": [],
    }


def _fetch_thsdk_auction_snapshot(trade_date: str) -> dict:
    if importlib.util.find_spec("thsdk") is None:
        return _unavailable_auction_snapshot(trade_date, "THSDK未安装。")
    date_value = datetime.strptime(trade_date, "%Y-%m-%d")
    query = (
        f"{date_value.year}年{date_value.month}月{date_value.day}日竞价金额，"
        f"{date_value.year}年{date_value.month}月{date_value.day}日竞价涨幅，所属同花顺行业"
    )
    from ths_session import ths_query

    data = ths_query("wencai_nlp", query)
    if not isinstance(data, list):
        raise RuntimeError("THSDK竞价查询无有效返回（共享会话两试全败）")
    captured_at = datetime.now().astimezone().isoformat()
    snapshot = _summarize_auction_rows(data, trade_date, captured_at)
    snapshot["backfilled"] = not captured_at.startswith(f"{trade_date}T09:25")
    if snapshot["row_count"] < 4000 or snapshot["coverage"] < 90:
        snapshot["status"] = "partial"
        snapshot["status_label"] = "竞价数据部分可用"
    return snapshot


def get_thsdk_auction_snapshot(trade_date: str, force_refresh: bool = False) -> dict:
    persisted = _read_auction_snapshot(trade_date)
    if persisted and not force_refresh:
        return persisted
    now = datetime.now().astimezone()
    try:
        target_date = datetime.strptime(trade_date, "%Y-%m-%d").date()
    except ValueError:
        return _unavailable_auction_snapshot(trade_date, "交易日期格式无效。")
    if target_date > now.date():
        return _unavailable_auction_snapshot(trade_date, "未来日期尚无竞价数据。", status="waiting")
    if target_date == now.date() and now.hour * 60 + now.minute < _AUCTION_CHECKPOINT_MINUTE:
        return _unavailable_auction_snapshot(trade_date, "尚未到09:25。", status="waiting")
    cache_key = f"thsdk-auction:{trade_date}"
    if not force_refresh:
        cached = _cache_get(cache_key)
        if cached is not None:
            return cached
    try:
        snapshot = _fetch_thsdk_auction_snapshot(trade_date)
    except Exception as exc:
        logger.exception("thsdk_auction_fetch_failed trade_date=%s", trade_date)
        snapshot = _unavailable_auction_snapshot(trade_date, str(exc)[:160])
    if snapshot.get("status") == "unavailable" and persisted:
        _cache_set(cache_key, persisted)
        return persisted
    if snapshot.get("status") in ("ready", "partial", "degraded"):
        _persist_auction_snapshot(snapshot)
    _cache_set(cache_key, snapshot)
    return snapshot


def _auction_boards(items: list[dict], size: int = 10) -> dict:
    """竞价异动三榜（开盘啦「竞价异动」页对标）：抢筹=高开×竞价额、高开榜、低开风险榜。

    items 是 09:25 快照的全量个股明细（code/name/industry/amount_yi/pct_chg），
    缺额或缺幅的行跳过——三榜都必须同时看到钱和方向才有判断价值。
    北交所（.BJ）剔出三榜：30%涨跌幅+新股无限制会把高开榜占成新股榜，
    与资金分层曲线「口径纯沪深」同一约定（f7dc489 剔北交所先例）。
    ST 股剔出三榜（8/23 拍板）：5%涨跌幅与主板口径不可比，*ST/ST 同剔。
    """
    valid = [
        item for item in items
        if not str(item.get("code", "")).endswith(".BJ")
        and "ST" not in str(item.get("name", "")).upper()
        and item.get("amount_yi") is not None and item.get("pct_chg") is not None
    ]

    def row(item: dict) -> dict:
        return {
            "code": item["code"], "name": item["name"], "industry": item["industry"],
            "amount_yi": item["amount_yi"], "pct_chg": item["pct_chg"],
        }

    return {
        "grab": [
            row(item) for item in sorted(
                (i for i in valid if i["pct_chg"] > 0),
                key=lambda i: (-i["amount_yi"], i["code"]),
            )[:size]
        ],
        "gap_up": [
            row(item) for item in sorted(valid, key=lambda i: (-i["pct_chg"], i["code"]))[:size]
        ],
        "gap_down": [
            row(item) for item in sorted(valid, key=lambda i: (i["pct_chg"], i["code"]))[:size]
        ],
    }


def _public_auction_snapshot(snapshot: dict) -> dict:
    # 全量 items（数千行）不外发；竞价异动三榜在后端精修成 top 榜再给前端
    public = {key: value for key, value in snapshot.items() if key != "items"}
    if snapshot.get("status") in ("ready", "partial", "degraded"):
        public["boards"] = _auction_boards(snapshot.get("items") or [])
    return public


def _read_recent_daily_sector_snapshots(trade_date: str, limit: int = 10) -> list[dict]:
    """Return the best persisted closing snapshot for each prior trading session."""
    try:
        _ensure_snapshot_storage()
        with closing(db_get_conn()) as conn:
            rows = conn.execute(
                """
                SELECT trade_date, snapshot_key, payload
                FROM market_sector_snapshots
                WHERE trade_date < ? AND source = 'eastmoney_sector_fund_flow'
                ORDER BY trade_date DESC, snapshot_key DESC
                LIMIT ?
                """,
                (trade_date, max(limit * 64, 128)),
            ).fetchall()
        best_by_date: dict[str, dict] = {}
        for row_trade_date, snapshot_key, payload in rows:
            try:
                value = json.loads(payload)
            except (TypeError, json.JSONDecodeError):
                continue
            if not isinstance(value, dict) or not _is_thirty_minute_snapshot(snapshot_key):
                continue
            candidate = {
                "trade_date": str(row_trade_date),
                "snapshot_key": str(snapshot_key),
                "payload": value,
            }
            existing = best_by_date.get(str(row_trade_date))
            candidate_rank = (_snapshot_quality(value), str(snapshot_key))
            existing_rank = (
                _snapshot_quality(existing["payload"]), existing["snapshot_key"],
            ) if existing else None
            if existing_rank is None or candidate_rank > existing_rank:
                best_by_date[str(row_trade_date)] = candidate
        return [best_by_date[key] for key in sorted(best_by_date, reverse=True)[:limit]]
    except Exception:
        logger.exception("sector_daily_snapshot_read_failed trade_date=%s", trade_date)
        return []


def _remaining_request_timeout(deadline: float | None) -> float:
    if deadline is None:
        return float(_SOURCE_REQUEST_TIMEOUT_SECONDS)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("sector radar global deadline exceeded")
    return max(0.5, min(float(_SOURCE_REQUEST_TIMEOUT_SECONDS), remaining))


class _EastmoneyResponseError(ValueError):
    """东财业务层拒答（rc≠0）：rc=102=clist 不服务该板块（风格/策略板块常驻），
    重试与再请求无意义，调用方可据此进进程级拉黑（2026-09-16 审查 P2-1）。"""

    def __init__(self, rc, message: str):
        super().__init__(message)
        self.rc = rc


def _request_json(url: str, timeout: float = _SOURCE_REQUEST_TIMEOUT_SECONDS) -> dict:
    import emhttp

    payload = emhttp.get_json(url, timeout=timeout)
    if not isinstance(payload, dict) or int(payload.get("rc", 0)) != 0:
        rc = payload.get("rc") if isinstance(payload, dict) else "invalid"
        raise _EastmoneyResponseError(rc, f"Eastmoney response error: {rc}")
    return payload


def _fetch_category_rows(
    key: str,
    kind: str,
    deadline: float | None = None,
) -> dict[str, dict]:
    query = urlencode({"key": key, "code": _CATEGORY_CODES[kind]})
    payload = _request_json(
        f"https://data.eastmoney.com/dataapi/bkzj/getbkzj?{query}",
        timeout=_remaining_request_timeout(deadline),
    )
    rows = (payload.get("data") or {}).get("diff") or []
    return {
        str(row.get("f14") or ""): row
        for row in rows
        if isinstance(row, dict) and row.get("f14")
    }


_BOARD_PCT_CACHE: dict[tuple[str, ...], tuple[float, dict[str, float]]] = {}


def _board_pct_cache_ttl(now: datetime | None = None) -> float:
    current = now or datetime.now(ZoneInfo("Asia/Shanghai"))
    if current.weekday() < 5 and (9 * 60 + 20) <= (current.hour * 60 + current.minute) <= (15 * 60 + 15):
        return 60.0
    return 600.0


def get_board_pct_by_code(board_codes: list[str]) -> dict[str, float]:
    """按东财板块代码批量取最新交易日涨跌幅（%）。

    用于验收补价：昨日判词板块今日掉出雷达快照（活跃度不足）时，
    仍可用板块行情结算命中，避免"待出"悬空。
    """
    codes = [str(code) for code in board_codes if code]
    if not codes:
        return {}
    # 2026-12-09 L2 进化审 P1：盘后重复查 decision-workbench 不必反复外调 41 个板块报价
    cache_key = tuple(sorted(set(codes)))
    hit = _BOARD_PCT_CACHE.get(cache_key)
    if hit and (time.monotonic() - hit[0]) < _board_pct_cache_ttl():
        return dict(hit[1])
    quotes = _fetch_board_quotes(codes)
    result: dict[str, float] = {}
    for code, row in quotes.items():
        value = row.get("f3")
        if isinstance(value, (int, float)):
            result[str(code)] = float(value)
    if result:
        _BOARD_PCT_CACHE[cache_key] = (time.monotonic(), dict(result))
    return result


# bkzj 报价兜底（2026-11-23）：push2 全域被东财断连（Remote end closed）时，
# data.eastmoney.com 的 bkzj 数据接口仍通——它按排序键 key 返回该字段，换 key 即可
# 取到板块涨跌幅/涨跌平家数/成交额，东财同口径。百分比字段是 ×100 整数（f3=-67 即
# -0.67%，已用 f2/f18 交叉验算）。四档资金/换手率是展示字段，兜底不补（留空不猜）。
_BKZJ_URL = "https://data.eastmoney.com/dataapi/bkzj/getbkzj"
_BKZJ_PCT_KEYS = frozenset({"f3"})
_BKZJ_QUOTE_KEYS = ("f3", "f6", "f104", "f105", "f106")
_BKZJ_CONCEPT_KEYS = ("f3", "f6", "f62", "f104", "f105", "f106")
_BKZJ_CACHE_SECONDS = 60.0
_bkzj_cache: dict[tuple[str, str], tuple[float, dict[str, dict]]] = {}


def _bkzj_field(code: str, key: str, deadline: float | None = None) -> dict[str, dict]:
    hit = _bkzj_cache.get((code, key))
    if hit and time.monotonic() - hit[0] < _BKZJ_CACHE_SECONDS:
        return hit[1]
    payload = _request_json(
        f"{_BKZJ_URL}?{urlencode({'key': key, 'code': code})}",
        timeout=_remaining_request_timeout(deadline),
    )
    rows = {
        str(row["f12"]): row
        for row in (payload.get("data") or {}).get("diff") or []
        if isinstance(row, dict) and row.get("f12")
    }
    if not rows:
        raise RuntimeError(f"bkzj {code}/{key} 返回空")
    _bkzj_cache[(code, key)] = (time.monotonic(), rows)
    return rows


def _bkzj_board_table(
    codes: tuple[str, ...], keys: tuple[str, ...], deadline: float | None = None,
) -> dict[str, dict]:
    """bkzj 多键合成 ulist 形状的板块行（f3 还原成 %）；任一键失败整体抛，不拼半张表。"""
    tasks = [(code, key) for code in codes for key in keys]
    with ThreadPoolExecutor(max_workers=min(8, len(tasks))) as executor:
        results = list(executor.map(lambda task: (task, _bkzj_field(*task, deadline)), tasks))
    table: dict[str, dict] = {}
    for (_code, key), rows in results:
        for board_code, row in rows.items():
            out = table.setdefault(
                board_code, {"f12": board_code, "f14": row.get("f14"), "_quote_source": "bkzj"},
            )
            value = row.get(key)
            if key in _BKZJ_PCT_KEYS and isinstance(value, (int, float)):
                value = round(value / 100, 2)
            out[key] = value
    return table


def _fetch_board_quotes(
    board_codes: list[str],
    deadline: float | None = None,
) -> dict[str, dict]:
    if not board_codes:
        return {}
    # f66/f72/f78/f84 = 超大单/大单/中单/小单当日累计净额（ulist 批量支持，
    # 与 f62 主力净额同一响应，零额外请求）。
    fields = "f2,f3,f6,f8,f12,f14,f62,f66,f72,f78,f84,f104,f105,f106"
    result: dict[str, dict] = {}
    errors = []
    missing: list[str] = []
    import emhttp

    circuit_open = False
    for offset in range(0, len(board_codes), 45):
        chunk = board_codes[offset:offset + 45]
        if circuit_open:
            missing.extend(chunk)
            continue
        query = urlencode({
            "fltt": 2,
            "fields": fields,
            "secids": ",".join(f"90.{code}" for code in chunk),
            "_": int(time.time() * 1000),
        })
        chunk_loaded = False
        # push2 is intermittently closed by the network; the delay endpoint has
        # the same fields and is sufficient for a 30-minute confirmation snapshot.
        for host in (
            "https://push2delay.eastmoney.com",
            "https://push2.eastmoney.com",
            "https://1.push2.eastmoney.com",
            "https://push2his.eastmoney.com",
        ):
            try:
                payload = _request_json(
                    f"{host}/api/qt/ulist.np/get?{query}",
                    timeout=_remaining_request_timeout(deadline),
                )
                rows = (payload.get("data") or {}).get("diff") or []
                result.update({
                    str(row.get("f12") or ""): row
                    for row in rows
                    if isinstance(row, dict) and row.get("f12")
                })
                chunk_loaded = True
                break
            except emhttp.EastmoneyCircuitOpen as exc:
                # 2026-12-09 L2 进化审 P0-2：push2 全族已熔断时立即短路跳出 4 域与后续分块，
                # 直接交由下方 bkzj 兜底，消除 4 域×N 分块的重复 WARNING 日志风暴。
                logger.warning("东方财富板块报价熔断短路，直转 bkzj 兜底: %s", exc)
                errors.append(f"push2_circuit_open: {str(exc)[:100]}")
                circuit_open = True
                break
            except Exception as exc:
                logger.warning("东方财富板块报价数据源降级(%s): %s", host, exc)
                errors.append(f"{host.removeprefix('https://')}: {str(exc)[:100]}")
        if not chunk_loaded:
            missing.extend(chunk)
    if missing:
        try:
            # 2026-12-08 进化审 Wave 1（docs/data-source-stability 已知坑 #7 独立预算铁律）：
            # 主源 4 域轮询可能已耗尽共享 deadline，替补 bkzj 必须拥有独立预算，绝不 0 预算起步。
            bkzj_budget = time.monotonic() + 8.0
            bkzj_deadline = max(deadline, bkzj_budget) if deadline is not None else bkzj_budget
            table = _bkzj_board_table(tuple(_CATEGORY_CODES.values()), _BKZJ_QUOTE_KEYS, bkzj_deadline)
        except Exception as exc:
            errors.append(f"bkzj: {str(exc)[:100]}")
            raise RuntimeError("东方财富板块报价接口均失败；" + "；".join(errors[-3:])) from exc
        filled = [code for code in missing if code in table]
        result.update({code: table[code] for code in filled})
        logger.warning("board_quotes_bkzj_fallback filled=%d/%d", len(filled), len(missing))
    return result


def get_board_quote_pcts(board_codes: list[str], timeout_seconds: float = 4.0) -> dict[str, float]:
    """按东财板块代码（BKxxxx）批量取实时涨跌幅 f3；源全挂时抛异常，由调用方降级。"""
    quotes = _fetch_board_quotes(list(board_codes), deadline=time.monotonic() + timeout_seconds)
    result: dict[str, float] = {}
    for code, row in quotes.items():
        try:
            result[code] = float(row.get("f3"))
        except (TypeError, ValueError):
            continue  # 停牌/无行情回 "-"，不猜值
    return result


def _fetch_board_stock_flows(
    board_codes: list[str],
    deadline: float | None = None,
) -> tuple[dict[str, dict], list[str]]:
    """Fetch per-board constituent stock flows (fs=b:{code}) in parallel.

    Each board returns its full constituent list with individual fund flows
    (f62 主力净 + f66/f72/f78/f84 四档), so camp aggregation can union stocks
    and dedupe board overlap exactly. Per-board failures are tolerated — the
    board simply drops out of the stock-level view and coverage falls.
    Returns ({board_code: {...sums, stocks}}, [failed_board_codes]).
    """
    if not board_codes:
        return {}, []
    if clist_blocked():
        # 冷却期内不发请求；与恒失败同口径进 failed，覆盖率分母语义不变
        return {}, list(board_codes[:_STOCK_LEVEL_MAX_BOARDS])
    result: dict[str, dict] = {}
    failed: list[str] = []
    connection_fails: list[str] = []
    lock = Lock()

    def fetch_one(board_code: str, retries: int = _STOCK_LEVEL_REQUEST_RETRIES) -> None:
        with _unservable_boards_lock:
            is_unservable = board_code in _unservable_boards
        if is_unservable:
            # 与既往「恒失败」同口径进 failed：覆盖率分母语义不变，只是不再发请求
            with lock:
                failed.append(board_code)
            return
        stocks = []
        seen_codes: set[str] = set()
        reported_total = 0
        for page in range(1, _STOCK_LEVEL_MAX_PAGES + 1):
            clist_path = (
                "/api/qt/clist/get"
                f"?pn={page}&pz={_STOCK_LEVEL_PAGE_SIZE}&po=1&np=1&fltt=2&invt=2"
                f"&fid=f62&fs=b:{board_code}"
                "&fields=f12,f14,f62,f66,f72,f78,f84"
            )
            for attempt in range(retries + 1):
                # 域名轮换：脉冲封锁期同域重试大概率再挂，每次 attempt 换下一个域
                url = _EASTMONEY_CLIST_HOSTS[attempt % len(_EASTMONEY_CLIST_HOSTS)] + clist_path
                try:
                    payload = _request_json(
                        url, timeout=_remaining_request_timeout(deadline),
                    )
                    break
                except Exception as exc:
                    if isinstance(exc, _EastmoneyResponseError) and str(exc.rc) == "102":
                        # 定版拒答：拉黑到进程结束，只留一条 info 不再刷 WARNING
                        with _unservable_boards_lock:
                            _unservable_boards.add(board_code)
                        with lock:
                            failed.append(board_code)
                        logger.info("板块成分股资金：clist 不服务该板块(%s)，本轮起跳过", board_code)
                        return
                    if isinstance(exc, TimeoutError):
                        # 2026-12-08 进化审 Wave 1：共享 deadline 耗尽不是东财源级拒连，
                        # 计入 failed 但绝不计入 connection_fails 误触发 clist_trip 熔断 5~30 分钟。
                        logger.warning("板块成分股资金抓取预算耗尽(%s): %s", board_code, exc)
                        with lock:
                            failed.append(board_code)
                        return
                    if attempt == retries:
                        logger.warning("板块成分股资金抓取降级(%s): %s", board_code, exc)
                        with lock:
                            failed.append(board_code)
                            connection_fails.append(board_code)
                        return
                    logger.warning(
                        "板块成分股资金抓取瞬断(%s)，重试 %d/%d: %s",
                        board_code, attempt + 1, retries, exc,
                    )
            data = payload.get("data") or {}
            rows = data.get("diff") or []
            try:
                reported_total = max(reported_total, int(data.get("total") or 0))
            except (TypeError, ValueError):
                pass
            for row in rows:
                if not isinstance(row, dict):
                    continue
                code = str(row.get("f12") or "").strip()
                if not code or code in seen_codes:
                    continue
                if _is_beijing_exchange_code(code):
                    continue
                seen_codes.add(code)
                stocks.append({
                    "code": code,
                    "name": str(row.get("f14") or "").strip(),
                    "net_yi": _yi(row.get("f62")),
                    "super_large_net_yi": _yi(row.get("f66")),
                    "large_net_yi": _yi(row.get("f72")),
                    "mid_net_yi": _yi(row.get("f78")),
                    "small_net_yi": _yi(row.get("f84")),
                })
            if len(rows) < _STOCK_LEVEL_PAGE_SIZE:
                break
        if not stocks:
            with lock:
                failed.append(board_code)
            return
        # total 含被剔除的北交所成分，作分母略保守——宁可覆盖率略低，
        # 也不能把「翻页截断的偏正子集」当成精确全口径发布
        summary = {"stocks": stocks, "constituent_count": max(len(stocks), reported_total)}
        for key in ("net_yi", *_TIER_FLOW_KEYS):
            summary[key] = round(
                sum(float(s[key]) for s in stocks if s.get(key) is not None), 2,
            )
        with lock:
            result[board_code] = summary

    codes = board_codes[:_STOCK_LEVEL_MAX_BOARDS]
    pending = codes
    if clist_probing():
        # 冷却到期的恢复探测逐板单请求（无重试）：拿到真实成分才算恢复、放行整轮；
        # 拒连或连续空结果（软封禁）就立刻加倍冷却，不整轮重打
        # （2026-11-23 实测：到期整轮 66 板×3 次≈200 请求给封禁续期）
        candidates = [c for c in codes if c not in _unservable_boards][:_CLIST_PROBE_BOARDS]
        probed: list[str] = []
        for probe in candidates:
            probed.append(probe)
            fetch_one(probe, retries=0)
            if probe in result or probe in connection_fails:
                break
        if candidates and not any(p in result for p in probed):
            clist_trip(f"恢复探测 {probed} 未取得成分")
            return result, sorted(set(codes))
        pending = [c for c in codes if c not in probed]
    executor = ThreadPoolExecutor(max_workers=max(1, min(_STOCK_LEVEL_WORKERS, len(pending))))
    futures = [executor.submit(fetch_one, code) for code in pending]
    try:
        timeout = max(0.1, deadline - time.monotonic()) if deadline else 8.0
        for future in as_completed(futures, timeout=timeout):
            future.result()
    except FuturesTimeoutError:
        logger.warning("板块成分股资金抓取全局超时：%d/%d 完成", len(result), len(codes))
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
    if (
        len(connection_fails) == len(codes)
        and len(codes) >= _CLIST_COOLDOWN_MIN_BOARDS
    ):
        # 只有「请求的每一板都死于连接异常」才判源级拒连；rc=102 拉黑板与
        # 空结果板不算，部分成功也不算——部分流通时继续常态抓取。
        clist_trip(f"板块成分股资金整轮 {len(connection_fails)}/{len(codes)} 全部连接失败")
    elif result:
        clist_record_success()
    return result, failed


def _fetch_category_matrix(deadline: float) -> tuple[dict[tuple[str, str], dict[str, dict]], list[str]]:
    tasks = [(key, kind) for key in ("f62", "f164", "f174") for kind in _CATEGORY_CODES]
    rows_by_key_kind: dict[tuple[str, str], dict[str, dict]] = {}
    errors: list[str] = []
    executor = ThreadPoolExecutor(max_workers=len(tasks))
    futures = {
        executor.submit(_fetch_category_rows, key, kind, deadline): (key, kind)
        for key, kind in tasks
    }
    try:
        timeout = max(0.1, deadline - time.monotonic())
        for future in as_completed(futures, timeout=timeout):
            pair = futures[future]
            try:
                rows_by_key_kind[pair] = future.result()
            except Exception as exc:
                logger.warning("板块资金矩阵数据源降级(%s/%s): %s", pair[0], pair[1], exc)
                rows_by_key_kind[pair] = {}
                errors.append(f"{pair[0]}/{pair[1]}: {exc}")
    except FuturesTimeoutError:
        logger.warning("板块资金矩阵数据源降级: 全局超时")
        errors.append("category matrix: global timeout")
    finally:
        for future, pair in futures.items():
            if pair not in rows_by_key_kind:
                rows_by_key_kind[pair] = {}
                future.cancel()
        executor.shutdown(wait=False, cancel_futures=True)
    return rows_by_key_kind, errors


def _float(value) -> float | None:
    try:
        return float(value) if value not in (None, "", "-") else None
    except (TypeError, ValueError):
        return None


def _yi(value) -> float | None:
    number = _float(value)
    return round(number / 100_000_000, 2) if number is not None else None


def _calculate_up_ratio(up: int, down: int, flat: int) -> float | None:
    total = up + down + flat
    return round(up / total * 100, 1) if total > 0 else None


# ---------------- P0 兜底：ulist 报价断供时用同花顺行业快照补 pct_chg/up_ratio ----------------
# 2026-09-30 断供审查：push2 ulist.np 板块报价全挂时 _classify_direct_sector_flow
# 因 pct_chg/up_ratio 缺失把全部板块判 insufficient → 判词全 watch → #2/#12/#20
# 三器连锁哑火 4 个交易日（合法状态伪装，零报错）。sector_snapshots（同花顺
# 881 行业口径，90 行/天）在断供全窗口正常落库且自带 pct_chg/up_ratio——
# 行业名与东财板块名多数同名可直接对上（半导体/通信设备…），兜底后判词恢复。
# 兜底是同行业口径近似：quote_source 标注来源，confidence 不变（P1 另有告警）。

_THS_QUOTE_FALLBACK_FIELDS = ("pct_chg", "up_ratio", "up_count", "down_count")


def _ths_table_rows(trade_date: str) -> list:
    with closing(db_get_conn()) as conn:
        return conn.execute(
            "SELECT sector_name, pct_chg, up_ratio, up_count, down_count, total_amount "
            "FROM sector_snapshots WHERE trade_date=?",
            (trade_date,),
        ).fetchall()


def _ths_quote_fallback_by_name(trade_date: str, *, live: bool = False) -> dict[str, dict]:
    """读当日 sector_snapshots（同花顺行业），返回 {归一行业名: 报价dict}。

    失败/无档返回 {}（调用方拿到空 dict 后保持 insufficient 原语义）。
    up/down 家数从 up_ratio×total 反推不精确，这里只兜 pct_chg/up_ratio——
    _classify_direct_sector_flow 只吃这两个值，f104/f105/f106 展示字段缺就缺。
    """
    source = "ths_fallback"
    try:
        rows = _ths_table_rows(trade_date)
    except Exception:
        logger.warning("ths_quote_fallback_read_failed", exc_info=True)
        rows = []
    if not rows and live:
        # 2026-11-23：sector_snapshots 只在收盘后落库（sector_screener 盘中拒扫），
        # 盘中这张表恒空、兜底命中恒 0——盘中改拉同花顺实时行业（约 13s，只在
        # push2 与 bkzj 都没补上时才走到这里）
        try:
            import sector_screener

            rows = sector_screener._fetch_ths_sector_data()
            source = "ths_live"
        except Exception:
            logger.warning("ths_live_quote_fallback_failed", exc_info=True)
            return {}
    fallback: dict[str, dict] = {}
    for row in rows:
        name = _normalize_board_name(row["sector_name"] or "")
        # 同花顺 881 名不带罗马尾缀（银行 vs 判词侧申万名 银行Ⅱ）——
        # 归一化剥 Ⅰ/Ⅱ/Ⅲ 后缀让两侧同名直接对上（2026-09-30 实测 39%→更高）
        stripped = re.sub(r"[ⅠⅡⅢIVX]+$", "", name)
        for key in {name, stripped}:
            if key:
                fallback[key] = {
                    "f3": row["pct_chg"] if isinstance(row["pct_chg"], (int, float)) else None,
                    "up_ratio": row["up_ratio"] * 100.0
                    if isinstance(row["up_ratio"], (int, float)) else None,
                    "amount_yi": round(row["total_amount"] / 100_000_000.0, 2)
                    if isinstance(row["total_amount"], (int, float)) else None,
                    "quote_source": source,
                }
    return fallback


# 判词板块 → 同花顺行业 的人工兜底映射（2026-09-30 实测三级自动匹配的
# 10 个残余缺口，逐一人工核对语义后拍板）：风格/主题板取语义最近的行业
# （红利→银行、消费→饮料制造为弱近似，quote_source=ths_fallback 已标注，
# 判词消费侧时会意识到口径差异）；行业板是纯名字差（煤炭开采加工/油气
# 开采及服务/汽车整车/军工装备为同花顺 881 的实名）。
_THS_FALLBACK_MANUAL_MAP = {
    "CPO": "通信设备",
    "PCB": "元件",
    "人工智能": "软件开发",
    "机器人": "自动化设备",
    "煤炭": "煤炭开采加工",
    "石油": "油气开采及服务",
    "红利": "银行",
    "消费": "饮料制造",
    "航空装备": "军工装备",
    "乘用车": "汽车整车",
}


def _ths_fallback_lookup(
    spec: dict, ths_quotes: dict[str, dict],
) -> dict | None:
    """按 spec 找同花顺兜底报价：人工映射 → sector 名 → names 别名 → 父级。

    四级匹配（2026-09-30 实测 38 固定板块 100% 命中）：①人工映射表（10 个
    自动匹配不到的语义/名字差）；②sector 同名（半导体/电池…）；③names
    别名表即申万二级名，剥罗马尾缀后与同花顺 881 名单同源（银行Ⅱ→银行、
    煤炭开采、贵金属、光伏设备…）；④child 子行业用 parent_sector 兜
    （半导体设备/材料/封测 归 半导体——粒度变粗但方向正确，判词对 child
    板块的 state 本就带父级结构注记）。
    """
    manual = _THS_FALLBACK_MANUAL_MAP.get(str(spec.get("sector") or ""))
    tried = [manual] if manual else []
    tried.append(spec.get("sector") or "")
    tried.extend(str(n) for n in (spec.get("names") or ()))
    parent = spec.get("parent_sector")
    if parent:
        tried.append(str(parent))
    for name in tried:
        if not name:
            continue
        for key in (_normalize_board_name(name),
                    re.sub(r"[ⅠⅡⅢIVX]+$", "", _normalize_board_name(name))):
            hit = ths_quotes.get(key)
            if hit and isinstance(hit.get("f3"), (int, float)):
                return hit
    return None




def _normalize_board_name(name: str) -> str:
    value = unicodedata.normalize("NFKC", str(name or "")).strip()
    return re.sub(r"\s+", "", value).upper()



def _fetch_concept_boards(deadline: float | None = None) -> list[dict]:
    """Fetch Eastmoney concept boards (m:90 t:3) with pct_chg, fund flow, up/down.

    Returns items sorted by pct_chg descending. Each item has:
      name, board_code, pct_chg, fund_yi, amount_yi, up, down, flat
      plus four-tier net flows (super_large/large/mid/small) from f66/f72/f78/f84.
    """
    clist_path = (
        "/api/qt/clist/get"
        "?pn=1&pz=100&po=1&np=1&fltt=2&invt=2&fid=f3"
        "&fs=m:90+t:3"
        "&fields=f2,f3,f4,f6,f12,f14,f62,f66,f72,f78,f84,f104,f105,f106"
    )
    payload = None
    for host in _EASTMONEY_CLIST_HOSTS:
        try:
            payload = _request_json(
                host + clist_path, timeout=_remaining_request_timeout(deadline),
            )
            break
        except Exception as exc:
            logger.warning("concept_board_fetch_failed(%s): %s", host, exc)
    if payload is None:
        # push2 clist 全挂 → bkzj 概念表（同 m:90+t:3，按涨幅降序取前 100，与 clist 同口径）
        try:
            table = _bkzj_board_table((_CATEGORY_CODES["theme"],), _BKZJ_CONCEPT_KEYS, deadline)
        except Exception as exc:
            logger.warning("concept_board_bkzj_failed: %s", exc)
            return []
        rows = sorted(
            (row for row in table.values() if isinstance(row.get("f3"), (int, float))),
            key=lambda row: row["f3"], reverse=True,
        )[:100]
        logger.warning("concept_board_bkzj_fallback rows=%d", len(rows))
        payload = {"data": {"diff": rows}}
    rows = (payload.get("data") or {}).get("diff") or []
    items: list[dict] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = str(row.get("f14") or "").strip()
        code = str(row.get("f12") or "").strip()
        if not name or not code or _normalize_board_name(name) in seen:
            continue
        pct = _float(row.get("f3"))
        if pct is None:
            continue
        seen.add(_normalize_board_name(name))
        items.append({
            "name": name,
            "board_code": code,
            "pct_chg": pct,
            "fund_yi": _yi(row.get("f62")),
            "super_large_net_yi": _yi(row.get("f66")),
            "large_net_yi": _yi(row.get("f72")),
            "mid_net_yi": _yi(row.get("f78")),
            "small_net_yi": _yi(row.get("f84")),
            "amount_yi": _yi(row.get("f6")),
            "up": int(_float(row.get("f104")) or 0),
            "down": int(_float(row.get("f105")) or 0),
            "flat": int(_float(row.get("f106")) or 0),
        })
    items.sort(key=lambda x: float(x["pct_chg"] or 0), reverse=True)
    return items

# Sectors from concept boards that are pure noise and should be filtered
_CONCEPT_EXCLUDED_NAMES = frozenset({
    "融资融券", "沪股通", "深股通", "MSCI中国", "标准普尔", "富时罗素",
    "上证50", "沪深300", "中证500", "创业板指", "科创50",
    "机构重仓", "基金重仓", "社保重仓", "QFII重仓", "国家大基金",
    "百元股", "低价股", "破净股", "高价股", "中盘股", "小盘股",
    "昨日涨停", "昨日连板", "昨日首板", "昨日触板",
    "2026中报预增", "2026中报预亏", "中报预增", "中报预亏",
    "东方财富热股", "同花顺热股", "百日新高", "近期新高",
})
_CONCEPT_NOISE_NAMES = frozenset({
    "行业龙头", "宁组合", "茅指数", "AH股", "权重股", "次新股",
    "中字头", "互联网服务", "上证180", "深证100R", "中证1000",
    "中证800", "创业板50", "低价股", "高价股", "破发股",
    "百元股", "微盘股", "大盘股", "中盘股", "小盘股",
})
_CONCEPT_EXCLUDED_ALL = _CONCEPT_EXCLUDED_NAMES | _CONCEPT_NOISE_NAMES
def _dynamic_board_identity(name: str) -> tuple[str, str]:
    normalized = _normalize_board_name(name)
    for side, cluster, keywords in _DYNAMIC_BOARD_RULES:
        if any(_normalize_board_name(keyword) in normalized for keyword in keywords):
            return side, cluster
    return "emerging", "动态新题材"


def _is_statistical_board(name: str) -> bool:
    # 单一事实源：联动雷达统计/风格板口径（sector_family + 模块增量正则）。
    # 函数内导入：linkage_fund_radar → tushare_client → market_sources 成环
    import linkage_fund_radar

    return linkage_fund_radar._is_statistical(name)


def _is_noisy_dynamic_board(name: str) -> bool:
    normalized = _normalize_board_name(name)
    if len(normalized) < 2:
        return True
    if _is_statistical_board(name):
        return True
    if any(_normalize_board_name(keyword) in normalized for keyword in _DYNAMIC_EXCLUDED_KEYWORDS):
        return True
    return bool(re.search(r"(?:^|[^0-9])20\d{2}(?:年|Q[1-4]|H[12])", normalized))


def _percentile_rank(values: list[float], value: float) -> float:
    if len(values) <= 1:
        return 100.0
    lower = sum(1 for candidate in values if candidate < value)
    equal = sum(1 for candidate in values if candidate == value)
    average_index = lower + max(equal - 1, 0) / 2
    return round(average_index / (len(values) - 1) * 100, 2)


def _pick_dynamic_board_specs(
    rows_by_key_kind: dict[tuple[str, str], dict[str, dict]],
    fixed_codes: set[str],
    fixed_names: set[str],
) -> list[tuple[dict, dict]]:
    normalized_fixed_names = {_normalize_board_name(name) for name in fixed_names}
    candidates: list[dict] = []
    for kind in ("industry", "theme"):
        today_rows = rows_by_key_kind.get(("f62", kind), {})
        five_rows = rows_by_key_kind.get(("f164", kind), {})
        ten_rows = rows_by_key_kind.get(("f174", kind), {})
        for name, row in today_rows.items():
            board_code = str(row.get("f12") or "")
            if (
                not board_code
                or board_code in fixed_codes
                or _normalize_board_name(name) in normalized_fixed_names
                or _is_noisy_dynamic_board(name)
            ):
                continue
            today_yi = _yi(row.get("f62"))
            if today_yi is None or today_yi == 0:
                continue
            five_raw = _yi((five_rows.get(name) or {}).get("f164"))
            ten_raw = _yi((ten_rows.get(name) or {}).get("f174"))
            five_yi = five_raw or 0.0
            ten_yi = ten_raw or 0.0
            candidates.append({
                "name": name,
                "kind": kind,
                "row": row,
                "today_yi": today_yi,
                "five_yi": five_yi,
                "ten_yi": ten_yi,
                "discovery_coverage": round(
                    sum(value is not None for value in (today_yi, five_raw, ten_raw)) / 3 * 100, 1,
                ),
            })

    today_values = [item["today_yi"] for item in candidates]
    five_values = [item["five_yi"] for item in candidates]
    ten_values = [item["ten_yi"] for item in candidates]
    for item in candidates:
        today_rank = _percentile_rank(today_values, item["today_yi"])
        five_rank = _percentile_rank(five_values, item["five_yi"])
        ten_rank = _percentile_rank(ten_values, item["ten_yi"])
        if item["today_yi"] > 0:
            rank_score = today_rank * 0.60 + five_rank * 0.25 + ten_rank * 0.15
        else:
            rank_score = (100 - today_rank) * 0.65 + (100 - five_rank) * 0.25 + (100 - ten_rank) * 0.10
        item["dynamic_rank_score"] = round(rank_score, 2)

    positive = sorted(
        (item for item in candidates if item["today_yi"] > 0),
        key=lambda item: (item["dynamic_rank_score"], item["today_yi"]),
        reverse=True,
    )[:_DYNAMIC_POSITIVE_LIMIT]
    positive_keys = {
        (str(item["row"].get("f12") or ""), _normalize_board_name(item["name"]))
        for item in positive
    }
    today_top = sorted(
        (item for item in candidates if item["today_yi"] > 0),
        key=lambda item: item["today_yi"],
        reverse=True,
    )[:_DYNAMIC_TODAY_TOP_FAST_TRACK]
    fast_tracked = [
        {**item, "today_fast_track": True}
        for item in today_top
        if (str(item["row"].get("f12") or ""), _normalize_board_name(item["name"])) not in positive_keys
    ]
    risks = sorted(
        (item for item in candidates if item["today_yi"] < 0),
        key=lambda item: (item["dynamic_rank_score"], -item["today_yi"]),
        reverse=True,
    )[:_DYNAMIC_RISK_LIMIT]
    selected = positive + fast_tracked + risks
    result: list[tuple[dict, dict]] = []
    seen_codes: set[str] = set()
    seen_names: set[str] = set()
    for item in selected:
        row = item["row"]
        board_code = str(row.get("f12") or "")
        normalized_name = _normalize_board_name(item["name"])
        if board_code in seen_codes or normalized_name in seen_names:
            continue
        seen_codes.add(board_code)
        seen_names.add(normalized_name)
        side, cluster = _dynamic_board_identity(item["name"])
        result.append(({
            "sector": item["name"],
            "side": side,
            "cluster": cluster,
            "kind": item["kind"],
            "names": (item["name"],),
            "is_dynamic": True,
            "dynamic_rank_score": item["dynamic_rank_score"],
            "today_fast_track": bool(item.get("today_fast_track")),
            "discovery_coverage": item["discovery_coverage"],
            "taxonomy_confidence": "mapped" if side != "emerging" else "emerging",
        }, row))
    return result


def _item_identity(item: dict) -> str:
    board_code = str(item.get("board_code") or "").strip()
    board_kind = str(item.get("board_kind") or "").strip()
    if board_code:
        return f"{board_kind or 'unknown'}:{board_code}"
    return f"name:{_normalize_board_name(item.get('sector') or item.get('board_name') or '')}"


def _snapshot_item_map(snapshot: dict) -> dict[str, dict]:
    return {
        _item_identity(item): item
        for item in snapshot.get("items", [])
        if isinstance(item, dict) and _item_identity(item)
    }


def _comparison_baseline_items(
    is_live: bool,
    latest_persisted: dict | None,
    prior_daily_rows: list[dict],
) -> dict[str, dict]:
    """边际变化/生命周期的比较基准。

    盘中：同日上一份 30 分钟时段档（较上一时段）。
    收盘（含 15:01-15:10 补采）：上一交易日收盘档（较上一交易日）。2026-11-04 修复前
    收盘也取同日最近档=15:00 收盘档自身，flow_delta 自减为 0、「启动」永不命中；
    无上一交易日档时返回空（flow_delta=None），禁止回落同日档。
    """
    if is_live:
        return _snapshot_item_map(latest_persisted or {})
    if not prior_daily_rows:
        return {}
    return _snapshot_item_map(prior_daily_rows[0].get("payload") or {})


def _effective_snapshot_coverage(snapshot: dict) -> float:
    if snapshot.get("coverage") is not None:
        return float(snapshot.get("coverage") or 0.0)
    items = [item for item in snapshot.get("items", []) if isinstance(item, dict)]
    if not items:
        return 0.0
    complete = sum(1 for item in items if item.get("state") != "insufficient")
    return round(complete / len(items) * 100, 1)


def _history_row_date(row: dict) -> str:
    return str(
        row.get("trade_date")
        or (row.get("payload") or {}).get("trade_date")
        or str(row.get("snapshot_key") or "")[:10]
    )


def _trusted_history_row(row: dict, require_close: bool = False) -> bool:
    payload = row.get("payload") or {}
    if payload.get("status") != "ready" or _effective_snapshot_coverage(payload) < 80:
        return False
    if require_close:
        snapshot_time = str(row.get("snapshot_key") or "")[11:16]
        return snapshot_time >= "14:30"
    return True


def _derive_appearance_semantics(
    item: dict,
    trade_date: str,
    current_rows: list[dict],
    prior_daily_rows: list[dict],
) -> dict:
    identity = _item_identity(item)
    trusted_current = [row for row in current_rows if _trusted_history_row(row)]
    trusted_prior = [row for row in prior_daily_rows if _trusted_history_row(row, require_close=True)]
    reference = trusted_current[0] if trusted_current else trusted_prior[0] if trusted_prior else None
    all_rows = [*current_rows, *prior_daily_rows]
    first_seen_candidates = []
    for row in all_rows:
        matched = _snapshot_item_map(row.get("payload") or {}).get(identity)
        if not matched:
            continue
        if matched.get("first_seen"):
            first_seen_candidates.append(str(matched["first_seen"]))
        row_date = _history_row_date(row)
        if row_date:
            first_seen_candidates.append(row_date)

    entry_type = "unknown"
    if reference is not None:
        reference_has_item = identity in _snapshot_item_map(reference.get("payload") or {})
        if reference_has_item:
            entry_type = "continuing"
        else:
            older_trusted = [
                row for row in [*trusted_current, *trusted_prior]
                if row is not reference
            ]
            seen_before = any(
                identity in _snapshot_item_map(row.get("payload") or {})
                for row in older_trusted
            )
            entry_type = "reentry" if seen_before else "new"
    if not item.get("is_dynamic") and entry_type in ("new", "reentry"):
        entry_type = "unknown"

    consecutive_appearances = 1
    for row in current_rows:
        if identity not in _snapshot_item_map(row.get("payload") or {}):
            break
        consecutive_appearances += 1
    consecutive_days = 1
    for row in trusted_prior:
        if identity not in _snapshot_item_map(row.get("payload") or {}):
            break
        consecutive_days += 1

    first_seen = min(first_seen_candidates) if first_seen_candidates else trade_date
    return {
        "first_seen": first_seen,
        "daily_new": entry_type == "new",
        "re_entry": entry_type == "reentry",
        "is_reentry": entry_type == "reentry",
        "entry_type": entry_type,
        "entry_reference_date": _history_row_date(reference) if reference else None,
        "entry_reference_snapshot_at": reference.get("snapshot_key") if reference else None,
        "entry_lookback_sessions": len(trusted_prior),
        "history_start_date": _history_row_date(trusted_prior[-1]) if trusted_prior else None,
        "consecutive_appearances": consecutive_appearances,
        "consecutive_days": consecutive_days,
    }












def _conservative_overlap_aggregate_multi(
    members: list[dict],
    keys: tuple[str, ...],
    primary_key: str = "today_net_yi",
) -> dict[str, dict]:
    """Aggregate several flow keys under one shared rank-discount weighting.

    Weights are derived from ``primary_key`` (主力净额) so that at any
    aggregation level 超大单 + 大单 ≈ 主力净 holds after the overlap discount.
    """
    weighted = _overlap_weights(members, primary_key)
    result: dict[str, dict] = {}
    for key in keys:
        values = [
            (float(item.get(key)), weight)
            for item, weight in weighted
            if item.get(key) is not None
        ]
        if not values:
            result[key] = {"raw": None, "adjusted": None, "discount_ratio": None}
            continue
        raw = sum(value for value, _ in values)
        adjusted = sum(value * weight for value, weight in values)
        gross = sum(abs(value) for value, _ in values)
        result[key] = {
            "raw": round(raw, 2),
            "adjusted": round(adjusted, 2),
            "discount_ratio": round(abs(adjusted) / gross, 3) if gross else 1.0,
        }
    return result


def _annotate_sector_hierarchy(items: list[dict]) -> list[dict]:
    """Summarize non-overlapping child industries and gate broad parent signals."""
    annotated = [dict(item) for item in items]
    children_by_parent: dict[str, list[dict]] = {}
    for item in annotated:
        parent_sector = str(item.get("parent_sector") or "").strip()
        if item.get("taxonomy_level") == "child" and parent_sector:
            children_by_parent.setdefault(parent_sector, []).append(item)

    for index, parent in enumerate(annotated):
        if parent.get("taxonomy_level") != "parent":
            continue
        children = children_by_parent.get(str(parent.get("sector") or ""), [])
        eligible = [
            item for item in children
            if item.get("eligible_for_spotlight") and item.get("pct_chg") is not None
        ]
        if not eligible:
            continue
        ranked = sorted(
            eligible,
            key=lambda item: (float(item.get("score") or 0), float(item.get("pct_chg") or 0)),
            reverse=True,
        )
        leader = ranked[0]
        strong = [
            item for item in eligible
            if item.get("state") in ("active_reflow", "sustained_inflow")
            and float(item.get("score") or 0) >= 56
            and float(item.get("pct_chg") or 0) > 0
        ]
        positive_count = sum(float(item.get("pct_chg") or 0) > 0 for item in eligible)
        required_majority = max(2, (len(eligible) + 1) // 2)
        chain_resonance = bool(
            len(strong) >= required_majority
            and parent.get("state") in ("active_reflow", "sustained_inflow")
            and float(parent.get("pct_chg") or 0) > 0
        )
        pct_values = [float(item.get("pct_chg") or 0) for item in eligible]
        dispersion = round(max(pct_values) - min(pct_values), 2)
        leader_pct = float(leader.get("pct_chg") or 0)
        localized_lead = bool(
            not chain_resonance
            and leader_pct >= 2
            and float(leader.get("score") or 0) >= 56
        )
        if chain_resonance:
            structure_state = "chain_resonance"
            structure_label = "产业链共振"
            conclusion = (
                f"{len(strong)}/{len(eligible)}个细分转强，"
                f"{leader.get('sector')}领涨，产业链形成共振。"
            )
        elif localized_lead:
            structure_state = "localized_lead"
            structure_label = "内部强分化"
            conclusion = (
                f"{leader.get('sector')}{leader_pct:+.2f}%领涨，"
                f"仅{len(strong)}/{len(eligible)}个细分转强，父级不判产业链共振。"
            )
        elif dispersion >= 2:
            structure_state = "divergent"
            structure_label = "内部分化"
            conclusion = (
                f"{leader.get('sector')}相对领先，但细分涨跌差{dispersion:.2f}个百分点，"
                "等待扩散确认。"
            )
        else:
            structure_state = "mixed"
            structure_label = "结构未确认"
            conclusion = f"{positive_count}/{len(eligible)}个细分上涨，尚未形成清晰领涨结构。"

        parent_update = {
            **parent,
            "structure_state": structure_state,
            "structure_label": structure_label,
            "structure_conclusion": conclusion,
            "leading_subsector": leader.get("sector"),
            "leading_subsector_board_code": leader.get("board_code"),
            "leading_subsector_pct": round(leader_pct, 2),
            "strong_subsector_count": len(strong),
            "positive_subsector_count": positive_count,
            "subsector_count": len(eligible),
            "subsector_dispersion_pct": dispersion,
            "subsectors": [
                {
                    "sector": item.get("sector"),
                    "board_code": item.get("board_code"),
                    "pct_chg": item.get("pct_chg"),
                    "up_ratio": item.get("up_ratio"),
                    "today_net_yi": item.get("today_net_yi"),
                    "score": item.get("score"),
                    "state": item.get("state"),
                    "state_label": item.get("state_label"),
                }
                for item in ranked
            ],
            "conclusion": conclusion,
        }
        if structure_state == "localized_lead":
            parent_update.update({
                "decision_state": "watch",
                "decision_label": _DECISION_LABELS["watch"],
                "decision_tags": [
                    tag for tag in parent_update.get("decision_tags", [])
                    if tag not in ("mainline", "daily_new", "new_entry", "risk")
                ],
                "spotlight_bucket": None,
                "is_new_entry": False,
            })
        elif not chain_resonance and parent_update.get("decision_state") in ("mainline", "new_entry"):
            parent_update.update({
                "decision_state": "watch",
                "decision_label": _DECISION_LABELS["watch"],
                "decision_tags": [
                    tag for tag in parent_update.get("decision_tags", [])
                    if tag not in ("mainline", "daily_new", "new_entry")
                ],
                "spotlight_bucket": None,
                "is_new_entry": False,
            })
        annotated[index] = parent_update
    return annotated




def _classify_direct_sector_flow(
    today_yi: float | None,
    five_day_yi: float | None,
    ten_day_yi: float | None,
    pct_chg: float | None,
    up_ratio: float | None,
) -> tuple[str, str, str]:
    if today_yi is None or pct_chg is None or up_ratio is None:
        return "insufficient", "数据不足", "直连资金、价格或上涨家数不完整。"
    if today_yi < 0 and pct_chg < 0 and up_ratio < 40:
        if five_day_yi is not None and five_day_yi < 0:
            return "persistent_outflow", "持续撤退", "当日与5日资金同时流出，价格和上涨家数继续走弱。"
        return "active_retreat", "主动撤退", "价格、上涨家数与当日主力净额同向转弱。"
    if today_yi > 0 and pct_chg <= 0:
        return "passive_absorption", "被动承接", "主力净流入尚未带动价格转强，只按承接观察。"
    if today_yi < 0 and pct_chg > 0:
        return "profit_taking", "冲高兑现", "价格上涨但主力资金流出，强势中存在兑现。"
    if today_yi > 0 and pct_chg > 0 and up_ratio >= 50:
        if (
            five_day_yi is not None and five_day_yi > 0
            and ten_day_yi is not None and ten_day_yi > 0
        ):
            return "sustained_inflow", "持续流入", "当日、5日和10日资金均为正，价格与广度确认。"
        return "active_reflow", "主动回流", "当日主力资金、价格与上涨家数同步转强，等待连续性。"
    if today_yi < 0 and five_day_yi is not None and five_day_yi < 0:
        return "persistent_outflow", "持续流出", "当日与5日资金均为负，尚未看到有效回流。"
    return "mixed", "方向反复", "资金、价格和上涨家数尚未形成一致方向。"


def _unavailable_snapshot(trade_date: str, detail: str) -> dict:
    snapshot = {
        "schema_version": _SNAPSHOT_SCHEMA_VERSION,
        "status": "unavailable",
        "status_label": "直连资金暂不可用",
        "trade_date": trade_date,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "source": "eastmoney_sector_fund_flow",
        "source_label": "东方财富板块主力资金",
        "method": "当日/5日/10日主力净额 + 板块涨跌 + 上涨家数",
        "detail": detail,
        "coverage": 0.0,
        "coverage_pct": 0.0,
        "critical_coverage_pct": 0.0,
        "confidence": "low",
        "confidence_score": 0.0,
        "items": [],
        "radar": {
            "headline": "板块雷达暂不可用",
            "mainlines": [],
            "new_entries": [],
            "re_entries": [],
            "entry_events": [],
            "risks": [],
            "clusters": [],
            "fixed_count": 0,
            "dynamic_count": 0,
            "bucket_policy": "exclusive:risk>daily_new>mainline>watch; re_entry is an explicit tag",
            "overlap_method": "conservative_rank_discount_v1",
        },
    }
    return _with_snapshot_age(snapshot)


def _snapshot_all_insufficient(snapshot: dict | None) -> bool:
    items = [item for item in (snapshot or {}).get("items", []) if isinstance(item, dict)]
    return bool(items) and all(item.get("state") == "insufficient" for item in items)


def _is_snapshot_repair_source(target: dict, candidate: dict | None) -> bool:
    """Only an earlier, compatible, genuinely usable checkpoint may repair target."""
    if not candidate or candidate.get("quote_repair"):
        return False
    if not _persisted_snapshot_reusable(candidate, is_live=False):
        return False
    if str(candidate.get("trade_date") or "") != str(target.get("trade_date") or ""):
        return False
    target_at = _snapshot_generated_at(target)
    candidate_at = _snapshot_generated_at(candidate)
    if target_at is None or candidate_at is None:
        return False
    age = (target_at - candidate_at).total_seconds()
    if age <= 0 or age > _SNAPSHOT_REPAIR_MAX_AGE_SECONDS:
        return False
    return bool(_snapshot_item_map(candidate))


def _persisted_snapshot_reusable(snapshot: dict | None, is_live: bool) -> bool:
    if not snapshot or snapshot.get("schema_version") not in _SNAPSHOT_REUSABLE_VERSIONS:
        return False
    # 与 _summarize_snapshot 同一道口径防线：个股级口径不符的存量行
    # 不得当作「当前口径的可用快照」回给调用方
    block = snapshot.get("stock_level")
    if isinstance(block, dict) and str(block.get("method") or "") != _STOCK_LEVEL_METHOD:
        return False
    # 2026-09-30 15:00 旧进程落过 status=partial 但报价全断的档；这样的行
    # 不能在历史复盘中继续冒充可用证据。
    if _snapshot_all_insufficient(snapshot):
        return False
    if not is_live:
        return snapshot.get("status") in ("ready", "partial", "degraded")
    if snapshot.get("status") == "ready":
        return True
    if snapshot.get("status") == "partial":
        age = _snapshot_age_seconds(snapshot)
        return age is not None and age <= _PARTIAL_CACHE_TTL_SECONDS
    return False


def _repair_persisted_snapshot_quotes(
    snapshot: dict,
    prior_snapshot: dict | None,
    ths_quotes: dict[str, dict] | None = None,
) -> dict:
    """Repair an all-insufficient historical snapshot from same-day evidence.

    2026-09-30's close row was written by an old process: Eastmoney quotes failed,
    every item became insufficient, and status remained ``partial``.  The current
    process must not reuse that row as-is.  Prefer quote fields from the latest
    prior ready snapshot; use the THS close snapshot for remaining fixed boards.
    """
    if prior_snapshot is not None and not _is_snapshot_repair_source(snapshot, prior_snapshot):
        prior_snapshot = None
    source_items = [item for item in snapshot.get("items", []) if isinstance(item, dict)]
    insufficient = [item for item in source_items if item.get("state") == "insufficient"]
    if not insufficient:
        return snapshot

    prior_by_identity = _snapshot_item_map(prior_snapshot or {})
    items = [dict(item) for item in source_items]
    pending_indices = [index for index, item in enumerate(items) if item.get("state") == "insufficient"]
    repaired_count = 0

    for index in pending_indices:
        item = items[index]
        prior = prior_by_identity.get(_item_identity(item))
        if prior and prior.get("pct_chg") is not None and prior.get("up_ratio") is not None:
            for key in (
                "pct_chg", "up", "down", "flat", "up_ratio", "amount_yi", "turnover_pct",
                "super_large_net_yi", "large_net_yi", "mid_net_yi", "small_net_yi",
                "top_contributors", "flow_concentration_cr3", "constituent_count",
            ):
                if item.get(key) is None and prior.get(key) is not None:
                    item[key] = prior.get(key)
            item["quote_source"] = "prior_snapshot"
            item["quote_source_snapshot_at"] = (prior_snapshot or {}).get("generated_at")

    prior_stock_level = (prior_snapshot or {}).get("stock_level") or {}
    if (
        str((snapshot.get("stock_level") or {}).get("method") or "") != _STOCK_LEVEL_METHOD
        and str(prior_stock_level.get("method") or "") == _STOCK_LEVEL_METHOD
    ):
        snapshot = {**snapshot, "stock_level": prior_stock_level}

    # 替补口径同款修复：坏档缺四档维度时，同日前档的分区替补值也一并
    # 保留——tier 曲线的消费维度不能在修复中静默丢失（ths 第三兜底同款）
    prior_fallback = (prior_snapshot or {}).get("stock_level_fallback") or {}
    if (
        not (snapshot.get("stock_level_fallback") or None)
        and str(prior_fallback.get("method") or "") == _INDUSTRY_PARTITION_METHOD
    ):
        snapshot = {**snapshot, "stock_level_fallback": prior_fallback}
    prior_fallback_ths = (prior_snapshot or {}).get("stock_level_fallback_ths") or {}
    if (
        not (snapshot.get("stock_level_fallback_ths") or None)
        and str(prior_fallback_ths.get("method") or "") == _THS_MARKET_METHOD
    ):
        snapshot = {**snapshot, "stock_level_fallback_ths": prior_fallback_ths}

    remaining_indices = [
        index for index in pending_indices
        if items[index].get("pct_chg") is None or items[index].get("up_ratio") is None
    ]
    if remaining_indices and ths_quotes is None:
        ths_quotes = _ths_quote_fallback_by_name(str(snapshot.get("trade_date") or ""))
    ths_quotes = ths_quotes or {}
    for index in remaining_indices:
        item = items[index]
        spec = {
            "sector": item.get("sector"),
            "names": (item.get("board_name"),),
            "parent_sector": item.get("parent_sector"),
        }
        fallback = _ths_fallback_lookup(spec, ths_quotes)
        if not fallback:
            continue
        ratio = fallback.get("up_ratio")
        up_count = round(float(ratio)) if isinstance(ratio, (int, float)) else None
        item.update({
            "pct_chg": fallback.get("f3"),
            "up": up_count,
            "down": (100 - up_count) if up_count is not None else None,
            "flat": 0,
            "up_ratio": ratio,
            "amount_yi": fallback.get("amount_yi") if item.get("amount_yi") is None else item.get("amount_yi"),
            "quote_source": "ths_fallback",
        })

    for index in pending_indices:
        item = items[index]
        if item.get("pct_chg") is None or item.get("up_ratio") is None:
            continue
        state, label, conclusion = _classify_direct_sector_flow(
            item.get("today_net_yi"), item.get("five_day_net_yi"), item.get("ten_day_net_yi"),
            item.get("pct_chg"), item.get("up_ratio"),
        )
        item.update({"state": state, "state_label": label, "conclusion": conclusion})
        prior = prior_by_identity.get(_item_identity(item))
        items[index] = _score_direct_sector_item(item, prior, item)
        repaired_count += 1

    if not repaired_count:
        return snapshot

    items = _annotate_sector_hierarchy(items)
    insufficient_count = sum(item.get("state") == "insufficient" for item in items)
    insufficient_ratio = insufficient_count / max(len(items), 1)
    coverage = round(
        sum(float(item.get("coverage") or 0.0) for item in items) / max(len(items), 1), 1,
    ) if items else 0.0
    eligible_count = sum(bool(item.get("eligible_for_spotlight")) for item in items)
    critical_coverage = round(eligible_count / max(len(items), 1) * 100.0, 1) if items else 0.0
    errors = list(snapshot.get("source_errors") or [])
    status = (
        "ready" if items and not errors and insufficient_ratio <= 0.8
        else "partial" if items and insufficient_ratio <= 0.8
        else "degraded"
    )
    confidence_score = round(coverage if status == "ready" else coverage * 0.72, 1)
    confidence = "high" if confidence_score >= 85 else "medium" if confidence_score >= 60 else "low"
    return {
        **snapshot,
        "status": status,
        "status_label": {
            "ready": "板块雷达正常",
            "partial": "板块雷达部分可用",
            "degraded": "板块报价降级（历史档回补）",
        }[status],
        "coverage": coverage,
        "coverage_pct": coverage,
        "critical_coverage_pct": critical_coverage,
        "confidence": confidence,
        "confidence_score": confidence_score,
        "detail": f'{snapshot.get("detail") or ""}；历史档报价回补{repaired_count}个',
        "quote_repair": {
            "count": repaired_count,
            "unrepaired_count": insufficient_count,
            "prior_snapshot_at": (prior_snapshot or {}).get("generated_at"),
        },
        "items": items,
        "radar": _build_sector_radar(items),
    }


def get_eastmoney_sector_fund_snapshot(
    trade_date: str,
    latest_trade_date: str,
    force_refresh: bool = False,
) -> dict:
    """Return a fixed-plus-dynamic Eastmoney sector radar for the latest session.

    ``force_refresh`` bypasses the bucket cache during live sessions so the
    intraday scheduler can re-sample at the end of each 30-minute window.
    """
    if trade_date != latest_trade_date:
        return _unavailable_snapshot(
            trade_date,
            "东方财富该接口只返回最新快照，历史日期继续使用Tushare连续序列。",
        )

    now = datetime.now().astimezone()
    is_live = _is_live_trade_date(trade_date, now)
    # 会话末补采（11:31-11:40 / 15:01-15:10）：is_live 已关窗但 _persist_bucket_key
    # 仍在 600s 补采窗内。调度器追补末班快照时必须真抓最新数据，
    # 否则早退返回上一时点的落库行会把 15:00 首采失败变成永久缺口
    catchup_refresh = (
        force_refresh
        and not is_live
        and trade_date == now.date().isoformat()
        and _persist_bucket_key(now) is not None
    )
    force_refresh = (force_refresh and is_live) or catchup_refresh
    prefetched = _PREFETCHED_SECTOR_ROWS.get()
    if prefetched is not None and prefetched[0] == trade_date:
        rows = prefetched[1][:48]
    else:
        rows = _read_sector_snapshots(trade_date, limit=48)
    latest_persisted = rows[0]["payload"] if rows else None
    prior_persisted = next((
        row["payload"] for row in rows[1:]
        if _is_snapshot_repair_source(latest_persisted or {}, row["payload"])
    ), None)
    if latest_persisted is not None:
        latest_persisted = _repair_persisted_snapshot_quotes(latest_persisted, prior_persisted)
    if (
        not is_live
        and not force_refresh
        and latest_persisted
        and _persisted_snapshot_reusable(latest_persisted, is_live=False)
    ):
        return _with_snapshot_age(latest_persisted)

    bucket = _thirty_minute_bucket() if is_live else "latest-close"
    cache_key = f"eastmoney-sector-radar-v{_SNAPSHOT_SCHEMA_VERSION}:{trade_date}:{bucket}"
    if not force_refresh:
        cached = _cache_get(cache_key)
        if cached is not None:
            return _with_snapshot_age(cached)
        if (
            is_live
            and rows
            and rows[0]["snapshot_key"] == bucket
            and _persisted_snapshot_reusable(latest_persisted, is_live=True)
        ):
            _cache_set(cache_key, latest_persisted)
            return _with_snapshot_age(latest_persisted)

    leader, flight_event = _singleflight_enter(cache_key)
    if not leader:
        flight_event.wait(
            _SOURCE_GLOBAL_TIMEOUT_SECONDS
            + _TIER_FALLBACK_TIMEOUT_SECONDS
            + _TIER_THS_TIMEOUT_SECONDS
            + _TIER_SINA_TIMEOUT_SECONDS
            + 2
        )
        shared = _cache_get(cache_key)
        if shared is not None:
            return _with_snapshot_age(shared)
        refreshed_rows = _read_sector_snapshots(trade_date, limit=1)
        if refreshed_rows:
            refreshed = refreshed_rows[0]["payload"]
            if _persisted_snapshot_reusable(refreshed, is_live=is_live):
                return _with_snapshot_age(refreshed)
        return _unavailable_snapshot(trade_date, "同一雷达快照刷新仍在等待或已超时，请稍后重试。")

    started_at = time.monotonic()
    try:
        deadline = started_at + _SOURCE_GLOBAL_TIMEOUT_SECONDS
        rows_by_key_kind, errors = _fetch_category_matrix(deadline)

        matched_fixed_specs: list[tuple[dict, dict]] = []
        for spec in _DIRECT_BOARD_SPECS:
            today_rows = rows_by_key_kind.get(("f62", spec["kind"]), {})
            match = next((today_rows[name] for name in spec["names"] if name in today_rows), None)
            if match:
                matched_fixed_specs.append(({**spec, "is_dynamic": False}, match))

        fixed_codes = {
            str(row.get("f12") or "")
            for _, row in matched_fixed_specs
            if row.get("f12")
        }
        fixed_names = {name for spec in _DIRECT_BOARD_SPECS for name in spec["names"]}
        dynamic_specs = _pick_dynamic_board_specs(rows_by_key_kind, fixed_codes, fixed_names)
        matched_specs = matched_fixed_specs + dynamic_specs

        try:
            quote_by_code = _fetch_board_quotes([
                str(row.get("f12")) for _, row in matched_specs if row.get("f12")
            ], deadline=deadline)
        except Exception as exc:
            logger.warning("板块行情报价数据源降级: %s", exc)
            quote_by_code = {}
            errors.append(f"quote: {exc}")

        prior_daily_rows = _read_recent_daily_sector_snapshots(trade_date, limit=10)
        previous_items = _comparison_baseline_items(is_live, latest_persisted, prior_daily_rows)
        # P0 兜底（2026-09-30 断供审查）：ulist 报价挂时用同花顺行业快照补
        # pct_chg/up_ratio，避免全板块 insufficient→判词全 watch→三器哑火
        # 懒加载：只有 ulist 与 bkzj 都没给出涨跌幅时才读/拉同花顺（盘中实时拉取约 13s）
        ths_quotes: dict[str, dict] | None = None
        quote_fallback_hits = 0
        items = []
        for spec, today_row in matched_specs:
            board_name = str(today_row.get("f14") or "")
            board_code = str(today_row.get("f12") or "")
            five_row = rows_by_key_kind.get(("f164", spec["kind"]), {}).get(board_name, {})
            ten_row = rows_by_key_kind.get(("f174", spec["kind"]), {}).get(board_name, {})
            quote = quote_by_code.get(board_code, {})
            quote_source = quote.get("_quote_source") or "ulist"
            if not isinstance(quote.get("f3"), (int, float)):
                if ths_quotes is None:
                    ths_quotes = _ths_quote_fallback_by_name(
                        trade_date, live=is_live or catchup_refresh,
                    )
                # ulist 无涨跌 → 同花顺行业兜底（同名→names别名→父级 三级匹配）。
                # f3/f104/f105/f106 四件套一起注入：分类器要 pct_chg+up_ratio，
                # up/down 家数由 up_ratio 反推（up=round(ratio), down=100-up，
                # flat=0——只影响展示与 up_ratio 复算一致性，占比本身直传）
                fb = _ths_fallback_lookup(spec, ths_quotes)
                if fb:
                    ratio = fb.get("up_ratio")
                    up_n = round(ratio) if isinstance(ratio, (int, float)) else None
                    quote = {**quote, "f3": fb["f3"],
                             "f104": up_n,
                             "f105": (100 - up_n) if up_n is not None else None,
                             "f106": 0}
                    quote_source = fb.get("quote_source") or "ths_fallback"
                    quote_fallback_hits += 1
            today_yi = _yi(today_row.get("f62"))
            five_day_yi = _yi(five_row.get("f164"))
            ten_day_yi = _yi(ten_row.get("f174"))
            pct_chg = _float(quote.get("f3"))
            up = int(_float(quote.get("f104")) or 0)
            down = int(_float(quote.get("f105")) or 0)
            flat = int(_float(quote.get("f106")) or 0)
            up_ratio = _calculate_up_ratio(up, down, flat)
            state, state_label, conclusion = _classify_direct_sector_flow(
                today_yi, five_day_yi, ten_day_yi, pct_chg, up_ratio,
            )
            item = {
            "sector": spec["sector"],
            "taxonomy_level": spec.get("taxonomy_level", "standalone"),
            "parent_sector": spec.get("parent_sector"),
            "side": spec["side"],
            "cluster": spec["cluster"],
            "board_code": board_code,
            "board_name": board_name,
            "board_kind": spec.get("board_kind", spec["kind"]),
            "today_net_yi": today_yi,
            "super_large_net_yi": _yi(quote.get("f66")),
            "large_net_yi": _yi(quote.get("f72")),
            "mid_net_yi": _yi(quote.get("f78")),
            "small_net_yi": _yi(quote.get("f84")),
            "five_day_net_yi": five_day_yi,
            "ten_day_net_yi": ten_day_yi,
            "pct_chg": pct_chg,
            "amount_yi": _yi(quote.get("f6")),
            "turnover_pct": _float(quote.get("f8")),
            "up": up,
            "down": down,
            "flat": flat,
            "up_ratio": up_ratio,
            "state": state,
            "state_label": state_label,
            "conclusion": conclusion,
            "quote_source": quote_source,
                "is_dynamic": bool(spec.get("is_dynamic")),
                "dynamic_rank_score": spec.get("dynamic_rank_score"),
                "today_fast_track": bool(spec.get("today_fast_track")),
                "discovery_coverage": spec.get("discovery_coverage"),
                "taxonomy_confidence": spec.get("taxonomy_confidence"),
            }
            identity = _item_identity(item)
            previous = previous_items.get(identity)
            appearance = _derive_appearance_semantics(item, trade_date, rows, prior_daily_rows)
            items.append(_score_direct_sector_item(item, previous, appearance))

        # ---- Concept boards from Eastmoney m:90 t:3 ----
        concept_boards = _fetch_concept_boards(deadline)
        existing_sector_names = {_normalize_board_name(item.get("sector") or item.get("board_name") or "") for item in items}
        theme_today_rows = rows_by_key_kind.get(("f62", "theme"), {})
        theme_5d_rows = rows_by_key_kind.get(("f164", "theme"), {})
        theme_10d_rows = rows_by_key_kind.get(("f174", "theme"), {})
        _CONCEPT_CLUSTER_CAP = 2
        _cluster_concept_count: dict[str, int] = {}
        for cb in concept_boards[:80]:
            cb_norm = _normalize_board_name(cb["name"])
            if (
                cb_norm in existing_sector_names
                or cb_norm in _CONCEPT_EXCLUDED_ALL
                or _is_statistical_board(cb["name"])
            ):
                continue
            # 政策伞概念也不上概念榜（2026-09-03 统一）：子串根拦变体
            # （央国企改革/央企国企改革），与梯队/改挂/选股器各路径同口径
            try:
                import concept_overlay

                if concept_overlay.is_umbrella_concept(cb_norm):
                    continue
            except Exception:
                pass
            if len(cb_norm) < 2:
                continue
            side, cluster = _dynamic_board_identity(cb["name"])
            if _cluster_concept_count.get(cluster, 0) >= _CONCEPT_CLUSTER_CAP:
                continue
            _cluster_concept_count[cluster] = _cluster_concept_count.get(cluster, 0) + 1
            cb_name_raw = cb["name"]
            up = cb.get("up") or 0
            down = cb.get("down") or 0
            flat = cb.get("flat") or 0
            up_ratio = _calculate_up_ratio(up, down, flat) or 0.0
            today_yi = cb.get("fund_yi")
            five_yi = _yi((theme_5d_rows.get(cb_name_raw) or {}).get("f164"))
            ten_yi = _yi((theme_10d_rows.get(cb_name_raw) or {}).get("f174"))
            pct = cb.get("pct_chg") or 0.0
            state, state_label, conclusion = _classify_direct_sector_flow(
                today_yi, five_yi, ten_yi, pct, up_ratio,
            )
            cb_item = {
                "sector": cb["name"],
                "taxonomy_level": "concept",
                "parent_sector": None,
                "side": side,
                "cluster": cluster,
                "board_code": cb["board_code"],
                "board_name": cb["name"],
                "board_kind": "concept",
                "today_net_yi": today_yi,
                "super_large_net_yi": cb.get("super_large_net_yi"),
                "large_net_yi": cb.get("large_net_yi"),
                "mid_net_yi": cb.get("mid_net_yi"),
                "small_net_yi": cb.get("small_net_yi"),
                "five_day_net_yi": five_yi,
                "ten_day_net_yi": ten_yi,
                "pct_chg": pct,
                "amount_yi": cb.get("amount_yi"),
                "turnover_pct": None,
                "up": up,
                "down": down,
                "flat": flat,
                "up_ratio": up_ratio,
                "state": state,
                "state_label": state_label,
                "conclusion": conclusion,
                "is_dynamic": True,
                "dynamic_rank_score": None,
                "discovery_coverage": 57.1,
                "taxonomy_confidence": 50.0,
            }
            appearance = {
                "first_seen": None,
                "daily_new": False,
                "re_entry": False,
                "is_reentry": False,
                "entry_type": "unknown",
                "consecutive_appearances": 1,
                "consecutive_days": 1,
            }
            items.append(_score_direct_sector_item(cb_item, None, appearance))
        items = _annotate_sector_hierarchy(items)
        stock_level_block = _enrich_stock_level(items, deadline)
        # 分层曲线主源（2026-10-22 用户拍板换源）：ths wencai 单源，每档无
        # 条件双采；四档值直接注入 stock_level.market（tier_method 标注），
        # 下游曲线/检测/tier_source 披露自动跟随。东财 clist 并集与 bkzj
        # 替补踢出曲线链——今晨 10:00 档 push2 族断连 8 分钟致主力撤逃通知
        # 延迟是换源导火索；东财 clist 富化仅保留贡献明细职责。
        # ths 独立预算 12s 不继承共享 deadline（2026-10-20 断线教训）。
        # 2026-12-18 进化审：同日 09:30 连续竞价前 wencai「今日四档」固定 0 行
        # （今日 00:02-09:24 实测 20 次全返 0 有效行），盘前跳过避免无效打点。
        stock_level_fallback_ths_block = (
            _ths_market_tier_totals(
                _tier_fallback_deadline(deadline, _TIER_THS_TIMEOUT_SECONDS)
            )
            if _is_ths_tier_fetch_window(trade_date, now)
            else None
        )
        ths_tier_ok = False
        if stock_level_fallback_ths_block is not None:
            ths_totals = {
                tier: stock_level_fallback_ths_block.get(tier)
                for tier in _TIER_FLOW_KEYS
            }
            if not all(value is None for value in ths_totals.values()):
                ths_tier_ok = all(value is not None for value in ths_totals.values())
                market = dict((stock_level_block or {}).get("market") or {})
                market.update(ths_totals)
                market["tier_method"] = _THS_MARKET_METHOD
                if isinstance(stock_level_fallback_ths_block.get("market_breadth"), dict):
                    market["market_breadth"] = stock_level_fallback_ths_block["market_breadth"]
                # 东财 clist 同档失败时 market 空壳——构造最小覆盖达标块，
                # 让 _market_tier_totals 覆盖率门槛通过（四档已由 ths 提供真值）
                market.setdefault("total_boards", 1)
                market.setdefault("covered_boards", 1)
                # 读取端口径防线要求 method 匹配（宁断点不混口径）——东财
                # clist 同档挂时构造的最小块补上；market.tier_method 已单独
                # 标注四档真实来源（ths），不与个股级聚合口径混淆
                merged = {**(stock_level_block or {}), "market": market}
                merged.setdefault("method", _STOCK_LEVEL_METHOD)
                stock_level_block = merged

        # 2026-12-18 拍板：三族独立容灾轨（L1 THS → L2 东财 bkzj 128 板 → L3 新浪 MoneyFlow）。
        # 仅在 L1 缺失且处于 09:30+ 采集窗时触发，各享独立预算；结果写入独立容灾字段，
        # 绝不注入 stock_level.market / tier_totals，避免污染既有告警与五闸硬判定。
        stock_level_fallback_block = None
        stock_level_fallback_sina_block = None
        if not ths_tier_ok and _is_ths_tier_fetch_window(trade_date, now):
            stock_level_fallback_block = _industry_partition_tier_totals(
                _tier_fallback_deadline(deadline, _TIER_FALLBACK_TIMEOUT_SECONDS)
            )
            if stock_level_fallback_block is None:
                stock_level_fallback_sina_block = _sina_market_tier_totals(
                    _tier_fallback_deadline(deadline, _TIER_SINA_TIMEOUT_SECONDS)
                )

        items.sort(key=lambda item: (
            _CAMP_RANK.get(item.get("side"), 99),
            bool(item.get("is_dynamic")),
            -int(item.get("score") or 0),
            str(item.get("sector") or ""),
        ))
        missing_count = len(_DIRECT_BOARD_SPECS) - len(matched_fixed_specs)
        eligible_count = sum(1 for item in items if item.get("eligible_for_spotlight"))
        # P1 告警（2026-09-30 断供审查）：insufficient 全占 = 报价/资金流断供
        # 伪装成「市场无主线」。>80% 即在快照与日志双侧显性化，判词链/人工
        # 复盘都能看见——不再让三器连锁哑火 4 天无人知晓。
        insufficient_count = sum(
            1 for item in items if item.get("state") == "insufficient"
        )
        insufficient_ratio = insufficient_count / max(len(items), 1)
        quote_degraded = insufficient_ratio > 0.8
        if quote_degraded:
            logger.error(
                "sector_snapshot_quote_degraded date=%s insufficient=%d/%d "
                "quote_fallback_hits=%d——板块报价/资金流疑似断供，判词将全 watch",
                trade_date, insufficient_count, len(items), quote_fallback_hits,
            )
        coverage = round(
            sum(float(item.get("coverage") or 0) for item in items) / max(len(items), 1), 1,
        ) if items else 0.0
        critical_coverage = round(eligible_count / max(len(items), 1) * 100, 1) if items else 0.0
        status = (
            "ready" if items and not errors and missing_count == 0 and eligible_count == len(items)
            else "partial" if items
            else "unavailable"
        )
        if quote_degraded:
            # 报价降级不是 partial 语义（资金流主数据可能在），单列 degraded
            # 让前端/判词消费方能区分「部分板块缺失」vs「报价维度断供」
            status = "degraded"
        confidence_score = round(coverage if status == "ready" else coverage * 0.72, 1)
        confidence = "high" if confidence_score >= 85 else "medium" if confidence_score >= 60 else "low"
        radar = _build_sector_radar(items)
        generated_at = datetime.now().astimezone().isoformat(timespec="seconds")
        result = {
        "schema_version": _SNAPSHOT_SCHEMA_VERSION,
        "status": status,
        "status_label": {
            "ready": "板块雷达正常",
            "partial": "板块雷达部分可用",
            "degraded": "板块报价降级（同花顺兜底）",
            "unavailable": "板块雷达暂不可用",
        }[status],
        "trade_date": trade_date,
        "generated_at": generated_at,
        "source": "eastmoney_sector_fund_flow",
        "source_label": "东方财富板块主力资金",
        "snapshot_interval_minutes": _INTRADAY_INTERVAL_MINUTES,
        "method": "固定板块连续跟踪 + 动态板块标准化发现 + 完整性硬门槛 + 重叠折扣聚合",
        "detail": (
            f"固定板块{len(matched_fixed_specs)}/{len(_DIRECT_BOARD_SPECS)}，动态发现{radar['dynamic_count']}个"
            + (f"；报价兜底命中{quote_fallback_hits}个（同花顺口径）" if quote_fallback_hits else "")
            + (f"；{len(errors)}项请求降级（{'; '.join(errors)[:180]}）" if errors else "")
        ),
            "coverage": coverage,
            "coverage_pct": coverage,
            "critical_coverage_pct": critical_coverage,
            "confidence": confidence,
            "confidence_score": confidence_score,
            "snapshot_age_seconds": 0,
            "snapshot_age": 0,
            "source_errors": errors,
            "fetch_elapsed_ms": round((time.monotonic() - started_at) * 1000),
            "entry_lookback_sessions": len(prior_daily_rows),
            "stock_level": stock_level_block,
            # 2026-12-18 三族独立容灾轨（L1 THS 缺失时落库，不污染 tier_totals/硬闸）
            "stock_level_fallback": stock_level_fallback_block,
            "stock_level_fallback_sina": stock_level_fallback_sina_block,
            "stock_level_fallback_ths": stock_level_fallback_ths_block,
            "items": items,
            "radar": radar,
        }
        _persist_sector_snapshot(result)
        _cache_set(cache_key, result)
        return _with_snapshot_age(result)
    finally:
        _singleflight_leave(cache_key, flight_event)


def _camp_flow_subgroup(item: dict, camp: str) -> str | None:
    specs = _CAMP_FLOW_SUBGROUPS.get(camp)
    if not specs:
        return None
    cluster = str(item.get("cluster") or "")
    name = f"{item.get('sector') or ''} {item.get('board_name') or ''}".upper()
    for key, _, clusters, keywords in specs:
        if cluster in clusters or any(keyword.upper() in name for keyword in keywords):
            return key
    return specs[-1][0]


_SUBGROUP_FLOW_KEYS = ("today_net_yi", *_TIER_FLOW_KEYS)


def _stock_level_member_items(items: list[dict]) -> list[dict]:
    """Member items eligible for camp aggregation — same filter as
    _summarize_snapshot: parent boards with annotated children are excluded
    (their universe is covered by the children)."""
    return [
        item for item in items
        if not (item.get("taxonomy_level") == "parent" and item.get("subsector_count"))
    ]


def _enrich_stock_level(items: list[dict], deadline: float | None) -> dict | None:
    """Fetch constituent stock flows and derive the stock-level view.

    Mutates items with top_contributors / flow_concentration_cr3 /
    constituent_count / flow_rate_pct, and returns the payload block with
    per-camp and per-subgroup union sums over unique stocks. Returns None
    when no board data could be fetched (caller keeps the rank-discount view).
    """
    members = _stock_level_member_items(items)
    ranked = sorted(
        members,
        key=lambda item: abs(float(item.get("today_net_yi") or 0.0)),
        reverse=True,
    )[:_STOCK_LEVEL_MAX_BOARDS]
    codes = []
    seen = set()
    for item in ranked:
        code = str(item.get("board_code") or "")
        if code and code not in seen:
            seen.add(code)
            codes.append(code)
    if not codes:
        return None
    flows_by_board, failed = _fetch_board_stock_flows(codes, deadline=deadline)
    if not flows_by_board:
        return None

    # ---- per-board derived stats（写回 item，供 cue/成员展示） ----
    for item in items:
        data = flows_by_board.get(str(item.get("board_code") or ""))
        if not data:
            continue
        stocks = data["stocks"]
        board_net = float(item.get("today_net_yi") or 0.0)
        ranked_stocks = sorted(
            (s for s in stocks if s.get("net_yi") is not None),
            key=lambda s: float(s["net_yi"]),
            reverse=board_net >= 0,
        )
        top3 = ranked_stocks[:3]
        gross = sum(abs(float(s["net_yi"])) for s in stocks if s.get("net_yi") is not None)
        item["constituent_count"] = data["constituent_count"]
        item["top_contributors"] = [
            {"code": s["code"], "name": s["name"], "net_yi": s["net_yi"]} for s in top3
        ]
        item["flow_concentration_cr3"] = (
            round(sum(abs(float(s["net_yi"])) for s in top3) / gross, 3) if gross else None
        )
        amount = item.get("amount_yi")
        if item.get("today_net_yi") is not None and amount:
            item["flow_rate_pct"] = round(float(item["today_net_yi"]) / float(amount) * 100, 2)

    # ---- camp / subgroup 唯一个股并集 ----
    def union_sums(board_items: list[dict]) -> dict | None:
        unique: dict[str, dict] = {}
        covered = 0
        total = 0
        for item in board_items:
            if item.get("today_net_yi") is None:
                continue
            total += 1
            data = flows_by_board.get(str(item.get("board_code") or ""))
            if not data:
                continue
            covered += 1
            for stock in data["stocks"]:
                unique.setdefault(stock["code"], stock)
        if not total:
            return None
        result = {"covered_boards": covered, "total_boards": total, "unique_stocks": len(unique)}
        for key in ("net_yi", *_TIER_FLOW_KEYS):
            result["flow_yi" if key == "net_yi" else key] = round(
                sum(float(s[key]) for s in unique.values() if s.get(key) is not None), 2,
            )
        return result

    camps: dict[str, dict] = {}
    subgroups: dict[str, dict] = {}
    per_camp: dict[str, list[dict]] = {}
    for item in members:
        per_camp.setdefault(str(item.get("side") or ""), []).append(item)
    for camp, camp_items in per_camp.items():
        camp_sum = union_sums(camp_items)
        if camp_sum:
            camps[camp] = camp_sum
        specs = _CAMP_FLOW_SUBGROUPS.get(camp)
        if not specs:
            continue
        per_subgroup: dict[str, list[dict]] = {}
        for item in camp_items:
            subgroup = _camp_flow_subgroup(item, camp)
            if subgroup is not None:
                per_subgroup.setdefault(subgroup, []).append(item)
        for subgroup, sub_items in per_subgroup.items():
            sub_sum = union_sums(sub_items)
            if sub_sum:
                subgroups[f"{camp}|{subgroup}"] = sub_sum

    return {
        "method": _STOCK_LEVEL_METHOD,
        "board_count": len(flows_by_board),
        "failed_board_count": len(failed),
        "market": union_sums(members),
        "camps": camps,
        "subgroups": subgroups,
    }


def _summarize_camp_subgroups(camp: str, bucket: dict, parent_flow: float | None) -> list[dict]:
    specs = _CAMP_FLOW_SUBGROUPS.get(camp)
    if not specs:
        return []
    rising_states = {"active_reflow", "sustained_inflow"}
    falling_states = {"active_retreat", "persistent_outflow"}
    grouped = {
        key: {
            "valid": 0, "reflow": 0, "retreat": 0, "items": 0,
            "flows": {flow_key: {"raw": 0.0, "adjusted": 0.0, "count": 0} for flow_key in _SUBGROUP_FLOW_KEYS},
        }
        for key, _, _, _ in specs
    }
    for item in bucket["all_members"]:
        subgroup = _camp_flow_subgroup(item, camp)
        if subgroup is None:
            continue
        group = grouped[subgroup]
        group["items"] += 1
        if item.get("today_net_yi") is not None:
            group["valid"] += 1
        if item.get("state") in rising_states:
            group["reflow"] += 1
        elif item.get("state") in falling_states:
            group["retreat"] += 1
    for item, weight in _overlap_weights(bucket["members"], "today_net_yi"):
        subgroup = _camp_flow_subgroup(item, camp)
        if subgroup is None:
            continue
        flows = grouped[subgroup]["flows"]
        # 排名折扣权重（第三项）同样作用于四档，保证子组加总≈阵营口径。
        for flow_key in _SUBGROUP_FLOW_KEYS:
            value = item.get(flow_key)
            if value is None:
                continue
            flows[flow_key]["raw"] += float(value)
            flows[flow_key]["adjusted"] += float(value) * weight
            flows[flow_key]["count"] += 1

    result = []
    for key, label, _, _ in specs:
        group = grouped[key]
        entry = {
            "subgroup": key,
            "subgroup_label": label,
            "flow_yi": None,
            "raw_flow_yi": None,
            "reflow_count": group["reflow"],
            "retreat_count": group["retreat"],
            "item_count": group["items"],
        }
        if group["valid"]:
            entry["flow_yi"] = round(group["flows"]["today_net_yi"]["adjusted"], 2)
            entry["raw_flow_yi"] = round(group["flows"]["today_net_yi"]["raw"], 2)
            for tier_key in _TIER_FLOW_KEYS:
                tier = group["flows"][tier_key]
                entry[tier_key] = round(tier["adjusted"], 2) if tier["count"] else None
        result.append(entry)

    populated = [entry for entry in result if entry["flow_yi"] is not None]
    if parent_flow is not None and populated:
        # 与阵营口径对齐的残差全部记到最大子组，四档同组消化，保持层内可加和。
        residual = round(float(parent_flow) - sum(float(entry["flow_yi"]) for entry in populated), 2)
        if residual:
            largest = max(populated, key=lambda entry: abs(float(entry["flow_yi"])))
            largest["flow_yi"] = round(float(largest["flow_yi"]) + residual, 2)
    return result


def _summarize_dynamic_members(bucket: dict) -> list[dict]:
    members = []
    for item in bucket["all_members"]:
        sector = str(item.get("sector") or item.get("board_name") or "--")
        member = {
            "member_key": _item_identity(item),
            "sector": sector,
            "sector_display": sector_alias.display_name(sector),
            "board_code": str(item.get("board_code") or ""),
            "board_kind": item.get("board_kind"),
            "flow_yi": item.get("today_net_yi"),
            "pct_chg": item.get("pct_chg"),
            "state": item.get("state") or "mixed",
            "state_label": item.get("state_label") or "方向反复",
            "top_contributors": item.get("top_contributors"),
            "flow_concentration_cr3": item.get("flow_concentration_cr3"),
            "flow_rate_pct": item.get("flow_rate_pct"),
            "constituent_count": item.get("constituent_count"),
        }
        for tier_key in _TIER_FLOW_KEYS:
            member[tier_key] = item.get(tier_key)
        members.append(member)
    return sorted(
        members,
        key=lambda entry: (
            entry["flow_yi"] is not None,
            float(entry["flow_yi"] or 0.0),
            entry["sector"],
        ),
        reverse=True,
    )


def _summarize_snapshot(snapshot: dict) -> dict:
    """Aggregate per-camp fund flow so the intraday read reflects the whole market."""
    items = [item for item in snapshot.get("items", []) if isinstance(item, dict)]
    rising_states = {"active_reflow", "sustained_inflow"}
    falling_states = {"active_retreat", "persistent_outflow"}
    per_camp: dict[str, dict] = {
        camp: {"members": [], "all_members": [], "valid": 0, "reflow": 0, "retreat": 0, "items": 0}
        for camp, _ in _CAMP_ORDER
    }
    for item in items:
        if item.get("taxonomy_level") == "parent" and item.get("subsector_count"):
            continue
        bucket = per_camp.get(item.get("side") or "")
        if not bucket:
            continue
        bucket["all_members"].append(item)
        bucket["items"] += 1
        net = item.get("today_net_yi")
        if net is not None:
            bucket["members"].append(item)
            bucket["valid"] += 1
        state = item.get("state")
        if state in rising_states:
            bucket["reflow"] += 1
        elif state in falling_states:
            bucket["retreat"] += 1

    stock_level = snapshot.get("stock_level") or {}
    # 口径防线：个股级聚合口径变更（v2/v3/v4）后，旧口径行的四档数值与新口径
    # 不可比——同日混连会制造假的资金流速信号（8/17 的 -50.9亿/30m 教训）。
    # 口径不符一律按「无个股级数据」处理：宁可断点，不可混口径
    if str(stock_level.get("method") or "") != _STOCK_LEVEL_METHOD:
        stock_level = {}
    camp_stock = stock_level.get("camps") or {}
    subgroup_stock = stock_level.get("subgroups") or {}

    def _attach_stock_level(target: dict, source: dict | None) -> None:
        """Copy union sums onto an entry, gated by board coverage.

        覆盖率不足时不发布个股级数值——宁可继续用排名折扣口径，也不给一个
        残缺的"精确值"。unique_stocks/coverage 始终带上用于诊断。
        """
        if not source:
            return
        total = int(source.get("total_boards") or 0)
        covered = int(source.get("covered_boards") or 0)
        target["stock_level_unique_stocks"] = source.get("unique_stocks")
        if total:
            target["stock_level_coverage"] = round(covered / total, 3)
        if total and covered / total < _STOCK_LEVEL_COVERAGE_THRESHOLD:
            return
        target["stock_level_flow_yi"] = source.get("flow_yi")
        for tier_key in _TIER_FLOW_KEYS:
            target[f"stock_level_{tier_key}"] = source.get(tier_key)

    camp_flows = []
    for camp, label in _CAMP_ORDER:
        bucket = per_camp[camp]
        flow_stats = _conservative_overlap_aggregate(bucket["members"], "today_net_yi")
        tier_stats = (
            _conservative_overlap_aggregate_multi(bucket["members"], _TIER_FLOW_KEYS)
            if bucket["valid"] else {}
        )
        flow = flow_stats["adjusted"] if bucket["valid"] else None
        entry = {
            "camp": camp,
            "camp_label": label,
            "flow_yi": round(flow, 2) if flow is not None else None,
            "raw_flow_yi": flow_stats["raw"] if bucket["valid"] else None,
            "overlap_discount_ratio": flow_stats["discount_ratio"] if bucket["valid"] else None,
            "overlap_method": flow_stats["method"],
            "reflow_count": bucket["reflow"],
            "retreat_count": bucket["retreat"],
            "item_count": bucket["items"],
        }
        for tier_key in _TIER_FLOW_KEYS:
            tier_adjusted = tier_stats.get(tier_key, {}).get("adjusted")
            entry[tier_key] = round(tier_adjusted, 2) if tier_adjusted is not None else None
        _attach_stock_level(entry, camp_stock.get(camp))
        subgroups = _summarize_camp_subgroups(camp, bucket, entry["flow_yi"])
        if subgroups:
            for subgroup_entry in subgroups:
                _attach_stock_level(
                    subgroup_entry, subgroup_stock.get(f"{camp}|{subgroup_entry['subgroup']}"),
                )
            entry["subgroups"] = subgroups
        if camp == "emerging":
            entry["members"] = _summarize_dynamic_members(bucket)
        camp_flows.append(entry)

    scored = [
        entry for entry in camp_flows
        if entry["item_count"] and entry["flow_yi"] is not None
    ]
    advancing = sorted(scored, key=lambda e: (e["flow_yi"], e["reflow_count"] - e["retreat_count"]), reverse=True)
    advancing = [e for e in advancing if e["flow_yi"] > 0]
    declining = sorted(scored, key=lambda e: (e["flow_yi"], e["reflow_count"] - e["retreat_count"]))
    declining = [e for e in declining if e["flow_yi"] < 0]

    active_camps = sum(1 for e in camp_flows if e["item_count"])
    positive_camps = sum(1 for e in camp_flows if (e["flow_yi"] or 0) > 0)
    negative_camps = sum(1 for e in camp_flows if (e["flow_yi"] or 0) < 0)
    technology = next(entry for entry in camp_flows if entry["camp"] == "technology")
    defense = next(entry for entry in camp_flows if entry["camp"] == "defense")
    if (
        technology["item_count"] and defense["item_count"]
        and (technology["flow_yi"] or 0) < 0 < (defense["flow_yi"] or 0)
        and technology["retreat_count"] > technology["reflow_count"]
        and defense["reflow_count"] > defense["retreat_count"]
    ):
        market_state, market_label = "defense_rotation", "科技退潮 · 防守回流"
    elif (
        technology["item_count"] and defense["item_count"]
        and (defense["flow_yi"] or 0) < 0 < (technology["flow_yi"] or 0)
        and defense["retreat_count"] > defense["reflow_count"]
        and technology["reflow_count"] > technology["retreat_count"]
    ):
        market_state, market_label = "technology_rotation", "防守退潮 · 科技回流"
    elif active_camps >= 3 and positive_camps >= active_camps - 1:
        market_state, market_label = "broad_advance", "多板块共振走强"
    elif active_camps >= 3 and negative_camps >= active_camps - 1:
        market_state, market_label = "broad_decline", "多板块共振走弱"
    else:
        up = "、".join(e["camp_label"] for e in advancing[:3])
        down = "、".join(e["camp_label"] for e in declining[:3])
        if up and down:
            market_state, market_label = "structured_divergence", f"{up} 领涨 · {down} 承压"
        elif up:
            market_state, market_label = "structured_divergence", f"{up} 资金回流"
        elif down:
            market_state, market_label = "structured_divergence", f"{down} 资金承压"
        else:
            market_state, market_label = "mixed", "资金方向未确认"

    tier_totals = _market_tier_totals(stock_level)
    market_block = (stock_level or {}).get("market") or {}
    snap_date = str(snapshot.get("trade_date") or "")
    # 换源后（>=2026-10-22）新档：曲线只认 ths 注入（tier_method 标注），
    # 东财 union 值不入曲线链（用户拍板踢出）——极端 ths 断供超窗收货的档
    # 宁可断线披露。历史档无 tier_method，沿用旧优先级兼容读取。
    post_cutover = snap_date >= _TIER_THS_CUTOVER_DATE
    if (
        tier_totals is not None and post_cutover
        and str(market_block.get("tier_method") or "") != _THS_MARKET_METHOD
    ):
        tier_totals = None
    tier_source = (
        _THS_MARKET_METHOD
        if tier_totals is not None
        and str(market_block.get("tier_method") or "") == _THS_MARKET_METHOD
        else ("stock_level_union_v4" if tier_totals is not None else None)
    )
    if tier_totals is None and not post_cutover:
        # 历史档（换源前）兼容：申万二级行业分区替补（bkzj）优先于 ths——
        # 同刻双采成功时用 bkzj（东财口径连续性更好），tier_source 逐点披露。
        fallback = snapshot.get("stock_level_fallback") or {}
        if str(fallback.get("method") or "") == _INDUSTRY_PARTITION_METHOD:
            fallback_totals = {tier: fallback.get(tier) for tier in _TIER_FLOW_KEYS}
            if not all(value is None for value in fallback_totals.values()):
                tier_totals = fallback_totals
                tier_source = _INDUSTRY_PARTITION_METHOD
    if tier_totals is None:
        # 历史档第三兜底 + **换源日当天档**：ths wencai 块。换源日（注入机制
        # 上线前落的档）今晨东财降级时双采的 ths 块在——读它让换源日全天曲线
        # 统一 THS 口径，消除同日东财残值/THS 混画的 400 亿台阶（2026-10-22
        # 实测：10:40 东财残值 -174 vs 同刻 THS -429）；跨日台阶留在换源日
        # 边界，前端脚注已披露。
        ths_fallback = snapshot.get("stock_level_fallback_ths") or {}
        if str(ths_fallback.get("method") or "") == _THS_MARKET_METHOD:
            ths_totals = {tier: ths_fallback.get(tier) for tier in _TIER_FLOW_KEYS}
            if not all(value is None for value in ths_totals.values()):
                tier_totals = ths_totals
                tier_source = _THS_MARKET_METHOD

    if tier_totals is not None:
        sl = tier_totals.get("super_large_net_yi")
        lg = tier_totals.get("large_net_yi")
        md = tier_totals.get("mid_net_yi")
        sm = tier_totals.get("small_net_yi")
        main_val = round(float(sl) + float(lg), 2) if (sl is not None and lg is not None) else None
        retail_val = round(float(md) + float(sm), 2) if (md is not None and sm is not None) else None
        gap_val = (
            round(main_val - retail_val, 2)
            if (main_val is not None and retail_val is not None)
            else None
        )
        tier_totals = {
            **tier_totals,
            "main_net_yi": main_val,
            "retail_net_yi": retail_val,
            "force_gap_yi": gap_val,
        }

    fallback_tier_totals, fallback_tier_source = (
        _extract_post_cutover_fallback_tier(snapshot)
        if tier_totals is None and post_cutover
        else (None, None)
    )

    return {
        "market_state": market_state,
        "market_state_label": market_label,
        "camp_flows": camp_flows,
        "tier_totals": tier_totals,
        "tier_source": tier_source,
        "fallback_tier_totals": fallback_tier_totals,
        "fallback_tier_source": fallback_tier_source,
        "leader_camps": [e["camp_label"] for e in advancing[:3]],
        "laggard_camps": [e["camp_label"] for e in declining[:3]],
    }


_WINDOW_FLOW_THRESHOLD_YI = 1.0
_TIMELINE_CUE_LIMIT = 5
_TIMELINE_CHANGE_LIMIT = 6
_CUE_MAX_PER_CLUSTER = 2
_TAXONOMY_CUE_RANK = {"child": 0, "standalone": 1, "parent": 2}


def _taxonomy_cue_rank(item: dict) -> int:
    return _TAXONOMY_CUE_RANK.get(str(item.get("taxonomy_level") or "standalone"), 1)


def _drop_redundant_parents(entries: list, item_of) -> list:
    """同列内父板块让位给达标子行业。

    父子分属走强/走弱两列时双方都保留——链内分化是独立事实，只有
    同方向的父子才是同一件事说两遍。
    """
    child_parents = {
        str(item_of(entry).get("parent_sector"))
        for entry in entries
        if item_of(entry).get("taxonomy_level") == "child" and item_of(entry).get("parent_sector")
    }
    return [
        entry for entry in entries
        if not (
            item_of(entry).get("taxonomy_level") == "parent"
            and str(item_of(entry).get("sector") or "") in child_parents
        )
    ]


def _cap_cluster_slots(entries: list, item_of, limit: int) -> list:
    """每列每个 cluster 最多占 _CUE_MAX_PER_CLUSTER 格。

    动态发现板块与固定细分常有近重复（如先进封装 vs 集成电路封测），
    不是父子关系但同属一个 cluster——上限保住榜单广度。
    """
    counts: dict[str, int] = {}
    picked: list = []
    for entry in entries:
        cluster = str(item_of(entry).get("cluster") or "")
        if cluster:
            if counts.get(cluster, 0) >= _CUE_MAX_PER_CLUSTER:
                continue
            counts[cluster] = counts.get(cluster, 0) + 1
        picked.append(entry)
        if len(picked) >= limit:
            break
    return picked


def _timeline_sector_cue(
    item: dict,
    window_net_yi: float | None = None,
    window_pct_chg: float | None = None,
    window_tiers: dict[str, float] | None = None,
) -> dict:
    from sector_family import family_of

    sector = str(item.get("sector") or "--")
    cue = {
        "sector": sector,
        "sector_display": sector_alias.display_name(sector),
        # 细分行业板（如数字芯片设计）不在判词宇宙：下钻落地按主题家族回退选代表板
        "family": family_of(sector),
        "side": item.get("side"),
        "state": item.get("state") or "mixed",
        "state_label": item.get("state_label") or "方向反复",
        "pct_chg": item.get("pct_chg"),
        "today_net_yi": item.get("today_net_yi"),
        "window_net_yi": window_net_yi,
        "window_pct_chg": window_pct_chg,
    }
    for tier_key in _TIER_FLOW_KEYS:
        cue[tier_key] = item.get(tier_key)
        window_value = (window_tiers or {}).get(tier_key)
        cue[f"window_{tier_key}"] = round(window_value, 2) if window_value is not None else None
    cue["top_contributors"] = item.get("top_contributors")
    cue["flow_concentration_cr3"] = item.get("flow_concentration_cr3")
    cue["flow_rate_pct"] = item.get("flow_rate_pct")
    return cue


def _float_or_none(value) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result


def _summarize_timeline_point(
    snapshot: dict,
    previous_snapshot: dict | None = None,
    baseline_zero: bool = False,
) -> dict:
    """Extract sector cues for one 30-minute point.

    With a previous snapshot, "走强/走弱" means what changed inside the window
    (cumulative main-fund delta over the last 30 minutes), not the all-day
    state. The opening window uses zero as its cumulative-flow baseline.
    """
    items = [item for item in snapshot.get("items", []) if isinstance(item, dict)]
    previous_by_sector = {
        str(item.get("sector")): item
        for item in (previous_snapshot or {}).get("items", [])
        if isinstance(item, dict) and item.get("sector")
    }

    if previous_by_sector or baseline_zero:
        cue_basis = "window"
        deltas: list[tuple[float, float | None, dict, dict[str, float]]] = []
        for item in items:
            previous = previous_by_sector.get(str(item.get("sector") or ""))
            if not previous and not baseline_zero:
                continue
            today = _float_or_none(item.get("today_net_yi"))
            before = _float_or_none(previous.get("today_net_yi")) if previous else 0.0
            if today is None or before is None:
                continue
            window_net = today - before
            pct_now = _float_or_none(item.get("pct_chg"))
            pct_before = _float_or_none(previous.get("pct_chg")) if previous else None
            window_pct = pct_now - pct_before if pct_now is not None and pct_before is not None else None
            # 四档窗口增量：与主力净额同一差分口径（当日累计相减）。
            window_tiers: dict[str, float] = {}
            for tier_key in _TIER_FLOW_KEYS:
                tier_now = _float_or_none(item.get(tier_key))
                tier_before = (
                    _float_or_none(previous.get(tier_key))
                    if previous else (0.0 if baseline_zero else None)
                )
                if tier_now is not None and tier_before is not None:
                    window_tiers[tier_key] = tier_now - tier_before
            deltas.append((window_net, window_pct, item, window_tiers))
        rising_all = _drop_redundant_parents(sorted(
            (d for d in deltas if d[0] >= _WINDOW_FLOW_THRESHOLD_YI),
            key=lambda d: (d[0], d[1] or 0.0),
            reverse=True,
        ), lambda d: d[2])
        falling_all = _drop_redundant_parents(sorted(
            (d for d in deltas if d[0] <= -_WINDOW_FLOW_THRESHOLD_YI),
            key=lambda d: (d[0], d[1] or 0.0),
        ), lambda d: d[2])
        rising = [
            _timeline_sector_cue(item, round(net, 2), round(pct, 2) if pct is not None else None, tiers)
            for net, pct, item, tiers in _cap_cluster_slots(rising_all, lambda d: d[2], _TIMELINE_CUE_LIMIT)
        ]
        falling = [
            _timeline_sector_cue(item, round(net, 2), round(pct, 2) if pct is not None else None, tiers)
            for net, pct, item, tiers in _cap_cluster_slots(falling_all, lambda d: d[2], _TIMELINE_CUE_LIMIT)
        ]
        rising_total = len(rising_all)
        falling_total = len(falling_all)
    else:
        cue_basis = "daily"
        rising_states = {"active_reflow", "sustained_inflow"}
        falling_states = {"active_retreat", "persistent_outflow"}

        def sort_key(item: dict) -> tuple[float, float]:
            return (
                _float_or_none(item.get("pct_chg")) or 0.0,
                _float_or_none(item.get("today_net_yi")) or 0.0,
            )

        rising_items = _drop_redundant_parents(sorted(
            (item for item in items if item.get("state") in rising_states),
            key=sort_key,
            reverse=True,
        ), lambda item: item)
        falling_items = _drop_redundant_parents(sorted(
            (item for item in items if item.get("state") in falling_states),
            key=sort_key,
        ), lambda item: item)
        rising = [
            _timeline_sector_cue(item)
            for item in _cap_cluster_slots(rising_items, lambda item: item, _TIMELINE_CUE_LIMIT)
        ]
        falling = [
            _timeline_sector_cue(item)
            for item in _cap_cluster_slots(falling_items, lambda item: item, _TIMELINE_CUE_LIMIT)
        ]
        rising_total = len(rising_items)
        falling_total = len(falling_items)

    state_changes = []
    for item in items:
        sector = str(item.get("sector") or "")
        previous = previous_by_sector.get(sector)
        if (
            not sector
            or not previous
            or previous.get("state") in (None, "insufficient")
            or item.get("state") in (None, "insufficient")
            or previous.get("state") == item.get("state")
        ):
            continue
        state_changes.append(({
            "sector": sector,
            "sector_display": sector_alias.display_name(sector),
            "side": item.get("side"),
            "from_state": previous.get("state"),
            "from_label": previous.get("state_label") or "--",
            "to_state": item.get("state"),
            "to_label": item.get("state_label") or "--",
        }, _taxonomy_cue_rank(item)))

    # 细分优先：同阵营内子行业事件排在父板块前（事件本身不去重）。
    state_changes.sort(key=lambda pair: (
        _CAMP_RANK.get(pair[0].get("side"), 99), pair[1], pair[0].get("sector", ""),
    ))
    state_changes = [change for change, _ in state_changes]
    return {
        "cue_basis": cue_basis,
        "rising": rising,
        "falling": falling,
        "rising_total": rising_total,
        "falling_total": falling_total,
        "state_changes": state_changes[:_TIMELINE_CHANGE_LIMIT],
        "state_changes_total": len(state_changes),
    }


_summary_memo: dict[str, dict] = {}
_SUMMARY_MEMO_MAX_ITEMS = 512
_summary_memo_lock = Lock()


def _memoized_point(memo_key: str, factory) -> dict:
    """Cache per-snapshot summaries — past buckets are immutable, so each
    (snapshot_key, generated_at) version only needs to be computed once.
    Cached values are shared across requests and must be treated read-only."""
    with _summary_memo_lock:
        hit = _summary_memo.get(memo_key)
    if hit is not None:
        return hit
    value = factory()
    with _summary_memo_lock:
        _summary_memo[memo_key] = value
        while len(_summary_memo) > _SUMMARY_MEMO_MAX_ITEMS:
            _summary_memo.pop(next(iter(_summary_memo)))
    return value


def _row_version(row: dict | None) -> str:
    if not row:
        return "none"
    # created_at 也要进版本键：库内修补（如替补值回填）只改 payload 与
    # created_at，不动 generated_at——不含它的话进程内 memo 会永远服务
    # 修补前的旧摘要，必须重启才生效
    return f"{row['snapshot_key']}|{row['payload'].get('generated_at')}|{row.get('created_at')}"


def _row_summary(row: dict) -> dict:
    return _memoized_point(f"sum:{_row_version(row)}", lambda: _summarize_snapshot(row["payload"]))


def _row_cues(row: dict, previous_row: dict | None, baseline_zero: bool = False) -> dict:
    return _memoized_point(
        f"cues:{_row_version(row)}<{_row_version(previous_row)}|zero={baseline_zero}",
        lambda: _summarize_timeline_point(
            row["payload"], previous_row["payload"] if previous_row else None,
            baseline_zero=baseline_zero,
        ),
    )


# 窗口差分覆盖的字段：主力净额 + 四档净额 + 个股级并集净额（当前值与上一
# 时点都是当日累计，相减即本段增量）。key → window_<key>。
_WINDOW_DELTA_KEYS = (
    "flow_yi", *_TIER_FLOW_KEYS,
    "stock_level_flow_yi",
    "stock_level_super_large_net_yi",
    "stock_level_large_net_yi",
    "stock_level_mid_net_yi",
    "stock_level_small_net_yi",
)


def _attach_flow_windows(
    flows: list[dict],
    previous_flows: list[dict] | None,
    identity_key: str,
    baseline_zero: bool = False,
) -> list[dict]:
    previous_by_key = {
        str(entry.get(identity_key)): entry for entry in (previous_flows or [])
    }
    result = []
    for entry in flows:
        previous = previous_by_key.get(str(entry.get(identity_key)))
        windows: dict[str, float | None] = {}
        for key in _WINDOW_DELTA_KEYS:
            current_flow = entry.get(key)
            before_flow = previous.get(key) if previous else None
            windows[f"window_{key}"] = (
                round(float(current_flow) - float(before_flow), 2)
                if current_flow is not None and before_flow is not None
                else round(float(current_flow), 2)
                if baseline_zero and current_flow is not None
                else None
            )
        result.append({**entry, **windows})
    return result


def _market_tier_totals(stock_level: dict | None) -> dict[str, float | None] | None:
    """全视野四档累计合计（亿）：跨阵营唯一个股全局去重并集。

    市场级只能用个股级全局去重——同一只股票可同时在科技与动态新方向等
    多个阵营的板块里，按阵营并集相加会重复计数约一倍；板块级口径的跨板
    重复同样无法在市场级消重，所以覆盖率不足时整体缺失，不回退虚报。
    """
    market = (stock_level or {}).get("market") or {}
    total = int(market.get("total_boards") or 0)
    if not total:
        return None
    covered = int(market.get("covered_boards") or 0)
    if covered / total < _STOCK_LEVEL_COVERAGE_THRESHOLD:
        return None
    totals = {tier: market.get(tier) for tier in _TIER_FLOW_KEYS}
    if all(value is None for value in totals.values()):
        return None
    return totals


# 资金分层替补源：clist 个股级不可用时用东财 bkzj 数据域（data.eastmoney
# dataapi，与 push2 家族不同服务）按申万二级叶子行业全集分区求和。
# m:90+s:4 实测 128 板全是二级叶子（一级行业不在表内、Ⅱ/Ⅲ 为 SW 消歧义
# 后缀），每只沪深股票恰属一个二级行业——分区求和无跨板双计，不触碰
# 514fd95 定下的「板块级不回退」红线（那条红线禁的是重叠板块相加）。
# 口径差（须以 tier_source 披露）：全集=全市场 vs 主源前120板块并集，
# 且含主源剔除的微量北交所/未分类成分（实测四档零和残差 ~1-2%）。
_INDUSTRY_PARTITION_METHOD = "industry_partition_v1"
_INDUSTRY_PARTITION_MIN_BOARDS = 100
_BKZJ_FIELD_BY_TIER = {
    "super_large_net_yi": "f66",
    "large_net_yi": "f72",
    "mid_net_yi": "f78",
    "small_net_yi": "f84",
}


def _industry_partition_tier_totals(deadline: float | None = None) -> dict | None:
    """替补源四档累计（亿）：四档字段各拉一遍申万二级行业全集再求和。

    只在采集时调用、结果随快照持久化——bkzj 只有当前累计值，读取时现拉
    会把最新数值错标到历史时点。四档字段返回的板名集合须一致（交集不足
    100 板或任一档抓取失败都判替补不可用，继续 fail-closed）。
    """
    rows_by_tier: dict[str, dict[str, dict]] = {}
    total = 0
    for tier, field in _BKZJ_FIELD_BY_TIER.items():
        try:
            rows = _fetch_category_rows(field, "industry", deadline)
        except Exception as exc:
            logger.warning("资金分层替补源抓取降级(%s): %s", field, exc)
            return None
        total = max(total, len(rows))
        rows_by_tier[tier] = rows
    common = set.intersection(*(set(rows) for rows in rows_by_tier.values()))
    if total < _INDUSTRY_PARTITION_MIN_BOARDS or len(common) < _INDUSTRY_PARTITION_MIN_BOARDS:
        logger.warning(
            "资金分层替补源覆盖不足：四档交集 %d 板（门槛 %d），继续 fail-closed",
            len(common), _INDUSTRY_PARTITION_MIN_BOARDS,
        )
        return None
    block: dict = {
        "method": _INDUSTRY_PARTITION_METHOD,
        "boards": len(common),
        "total_boards": total,
        "captured_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    for tier, rows in rows_by_tier.items():
        field = _BKZJ_FIELD_BY_TIER[tier]
        raw = sum(
            float(rows[name].get(field) or 0)
            for name in common
            if isinstance(rows[name].get(field), (int, float))
        )
        block[tier] = round(raw / 1e8, 2)
    return block


def _summarize_ths_tier_rows(rows: list[dict], trade_date: str, captured_at: str) -> dict | None:
    """同花顺全市场逐股四档 → 市场累计合计（亿）。

    wencai 一条查询返回全市场每股一行——天然去重，无跨板双计，比按板块
    拉更干净。口径披露（tier_source=ths_market_v1）：THS 分档阈值与东财
    不同，跨源混画有台阶；仅 .SH/.SZ（剔北交所，f7dc489 口径先例），
    ST 照常计入（587f156：汇总资金恢复全市场）。任一档列缺失/非数值的
    行整体跳过；沪深有效行 < 门槛整判不可用，继续 fail-closed。
    """
    totals = {tier: 0.0 for tier in _TIER_FLOW_KEYS}
    valid = 0
    pct_values: list[float] = []
    up_count = 0
    down_count = 0
    flat_count = 0
    for row in rows:
        code = str(row.get("股票代码") or "")
        if not (code.endswith(".SH") or code.endswith(".SZ")):
            continue
        try:
            values = {
                tier: float(_auction_column(row, prefix, trade_date))
                for tier, prefix in _THS_TIER_COLUMN_PREFIXES.items()
            }
        except (TypeError, ValueError):
            continue
        valid += 1
        for tier, value in values.items():
            totals[tier] += value
        raw_pct = row.get("最新涨跌幅")
        if raw_pct is not None:
            try:
                pct = float(raw_pct)
                if math.isfinite(pct):
                    pct_values.append(pct)
                    if pct > 0:
                        up_count += 1
                    elif pct < 0:
                        down_count += 1
                    else:
                        flat_count += 1
            except (TypeError, ValueError):
                pass
    if valid < _THS_TIER_MIN_ROWS:
        logger.warning(
            "资金分层ths源覆盖不足：%d 有效行（门槛 %d），继续 fail-closed",
            valid, _THS_TIER_MIN_ROWS,
        )
        return None
    block: dict = {
        "method": _THS_MARKET_METHOD,
        "rows": valid,
        "captured_at": captured_at,
    }
    for tier, total in totals.items():
        block[tier] = round(total / 1e8, 2)
    if len(pct_values) >= _THS_TIER_MIN_ROWS:
        pct_values.sort()
        mid = len(pct_values) // 2
        median_pct = (
            pct_values[mid]
            if len(pct_values) % 2 == 1
            else (pct_values[mid - 1] + pct_values[mid]) / 2.0
        )
        block["market_breadth"] = {
            "source": "ths_full_market",
            "up_count": up_count,
            "down_count": down_count,
            "flat_count": flat_count,
            "total_count": len(pct_values),
            "up_ratio_pct": round(up_count / len(pct_values) * 100.0, 1),
            "median_pct_chg": round(median_pct, 2),
            "captured_at": captured_at,
        }
    return block


def _finite_yi(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return round(num, 2) if math.isfinite(num) else None


def _extract_post_cutover_fallback_tier(snapshot: dict) -> tuple[dict | None, str | None]:
    """2026-12-18 独立容灾轨读取：L2 东财 bkzj → L3 新浪 MoneyFlow（不触碰 tier_totals）。"""
    fb_bkzj = snapshot.get("stock_level_fallback") or {}
    if isinstance(fb_bkzj, dict) and str(fb_bkzj.get("method") or "") == _INDUSTRY_PARTITION_METHOD:
        vals = {tier: _finite_yi(fb_bkzj.get(tier)) for tier in _TIER_FLOW_KEYS}
        sl = vals["super_large_net_yi"]
        lg = vals["large_net_yi"]
        md = vals["mid_net_yi"]
        sm = vals["small_net_yi"]
        if sl is not None and lg is not None and md is not None and sm is not None:
            main_val = round(sl + lg, 2)
            retail_val = round(md + sm, 2)
            return {
                **vals,
                "main_net_yi": main_val,
                "retail_net_yi": retail_val,
                "force_gap_yi": round(main_val - retail_val, 2),
            }, _INDUSTRY_PARTITION_METHOD
    fb_sina = snapshot.get("stock_level_fallback_sina") or {}
    if isinstance(fb_sina, dict) and str(fb_sina.get("method") or "") == _SINA_MARKET_METHOD:
        main_val = _finite_yi(fb_sina.get("main_net_yi"))
        retail_val = _finite_yi(fb_sina.get("retail_net_yi"))
        if main_val is not None and retail_val is not None:
            return {
                "super_large_net_yi": None,
                "large_net_yi": None,
                "mid_net_yi": None,
                "small_net_yi": None,
                "main_net_yi": main_val,
                "retail_net_yi": retail_val,
                "raw_small_net_yi": _finite_yi(fb_sina.get("raw_small_net_yi")),
                "total_net_yi": _finite_yi(fb_sina.get("total_net_yi")),
                "force_gap_yi": round(main_val - retail_val, 2),
            }, _SINA_MARKET_METHOD
    return None, None


def _summarize_sina_tier_rows(rows: list[dict], captured_at: str) -> dict | None:
    """新浪 MoneyFlow 全市场逐股汇总（L3 第二容灾，2026-12-18）。

    仅保留沪深 A 股（sh60/sh68/sz00/sz30）去重且成交额 > 0 行，剔除北交所、
    ETF 与 B 股。口径为主买−主卖（非零和）：main = r0_net（主力/大单净额），
    retail = netamount - r0_net（非主力/中小单净额），raw_small = r3_net（极小单）。
    """
    seen: set[str] = set()
    main_total = 0.0
    retail_total = 0.0
    net_total = 0.0
    raw_small_total = 0.0
    valid = 0
    pct_values: list[float] = []
    up_count = 0
    down_count = 0
    flat_count = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        sym = str(row.get("symbol") or "").strip().lower()
        if not sym.startswith(_SINA_ASHARE_PREFIXES) or sym in seen:
            continue
        seen.add(sym)
        try:
            amount = float(row.get("amount"))
            r0_net = float(row.get("r0_net"))
            netamount = float(row.get("netamount"))
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(amount) and math.isfinite(r0_net) and math.isfinite(netamount)):
            continue
        if amount <= 0:
            continue
        raw_r3 = row.get("r3_net")
        r3_net = 0.0
        if raw_r3 is not None:
            try:
                parsed_r3 = float(raw_r3)
                if math.isfinite(parsed_r3):
                    r3_net = parsed_r3
            except (TypeError, ValueError):
                pass
        valid += 1
        main_total += r0_net
        net_total += netamount
        retail_total += netamount - r0_net
        raw_small_total += r3_net
        raw_chg = row.get("changeratio")
        if raw_chg is not None:
            try:
                chg = float(raw_chg)
                if math.isfinite(chg):
                    pct = chg * 100.0
                    pct_values.append(pct)
                    if chg > 0:
                        up_count += 1
                    elif chg < 0:
                        down_count += 1
                    else:
                        flat_count += 1
            except (TypeError, ValueError):
                pass
    if valid < _SINA_TIER_MIN_ROWS:
        logger.warning(
            "资金分层新浪源覆盖不足：%d 有效行（门槛 %d），继续 fail-closed",
            valid, _SINA_TIER_MIN_ROWS,
        )
        return None
    main_yi = round(main_total / 1e8, 2)
    retail_yi = round(retail_total / 1e8, 2)
    block: dict = {
        "method": _SINA_MARKET_METHOD,
        "rows": valid,
        "captured_at": captured_at,
        "super_large_net_yi": None,
        "large_net_yi": None,
        "mid_net_yi": None,
        "small_net_yi": None,
        "main_net_yi": main_yi,
        "retail_net_yi": retail_yi,
        "raw_small_net_yi": round(raw_small_total / 1e8, 2),
        "total_net_yi": round(net_total / 1e8, 2),
        "force_gap_yi": round(main_yi - retail_yi, 2),
    }
    if len(pct_values) >= _SINA_TIER_MIN_ROWS:
        pct_values.sort()
        mid = len(pct_values) // 2
        median_pct = (
            pct_values[mid]
            if len(pct_values) % 2 == 1
            else (pct_values[mid - 1] + pct_values[mid]) / 2.0
        )
        block["market_breadth"] = {
            "source": "sina_full_market",
            "up_count": up_count,
            "down_count": down_count,
            "flat_count": flat_count,
            "total_count": len(pct_values),
            "up_ratio_pct": round(up_count / len(pct_values) * 100.0, 1),
            "median_pct_chg": round(median_pct, 2),
            "captured_at": captured_at,
        }
    return block


def _sina_market_tier_totals(deadline: float | None = None) -> dict | None:
    """L3 第二容灾：新浪 MoneyFlow.ssl_bkzj_ssggzj 全市场分页抓取（4 页实测 ~2.6s）。

    任一页失败、超时或超出最大页数截断均 fail-closed 返回 None，绝不汇总半套市场。
    """
    effective_deadline = (
        time.monotonic() + _TIER_SINA_TIMEOUT_SECONDS if deadline is None else deadline
    )
    if effective_deadline - time.monotonic() <= 0:
        logger.warning("资金分层新浪源起跑预算已耗尽，跳过")
        return None
    import emhttp

    all_rows: list[dict] = []
    truncated = False
    try:
        for page in range(1, _SINA_MAX_PAGES + 1):
            timeout = _remaining_request_timeout(effective_deadline)
            batch = emhttp.get_json_list(
                _SINA_MONEYFLOW_URL,
                params={"page": page, "num": _SINA_PAGE_SIZE, "sort": "symbol", "asc": 1},
                timeout=timeout,
            )
            if not batch:
                break
            all_rows.extend(batch)
            if len(batch) < _SINA_PAGE_SIZE:
                break
        else:
            truncated = True
    except Exception as exc:
        logger.warning("资金分层新浪源抓取降级: %s", exc)
        return None
    if truncated:
        logger.warning("资金分层新浪源超最大页数(%d)疑似截断，继续 fail-closed", _SINA_MAX_PAGES)
        return None
    return _summarize_sina_tier_rows(
        all_rows, datetime.now().astimezone().isoformat(timespec="seconds"),
    )


def _is_ths_tier_fetch_window(trade_date: str, now: datetime) -> bool:
    """同日 09:30 连续竞价前 wencai「今日四档」固定 0 行，跳过无效打点（统一按北京时间判定）。"""
    from zoneinfo import ZoneInfo

    now_cn = now.astimezone(ZoneInfo("Asia/Shanghai"))
    return not (
        trade_date == now_cn.date().isoformat()
        and (now_cn.hour * 60 + now_cn.minute) < 570
    )


def _ths_market_tier_totals(deadline: float | None = None) -> dict | None:
    """分层曲线主源：同花顺 wencai 全市场四档（2026-10-22 换源主采；共享
    会话池见 ths_session.py——游客注册限流是当日 19% 缺口率主因）。

    只在采集时调用、结果随快照持久化——wencai 只有当前累计值，读取时现拉
    会把最新数值错标到历史时点（bkzj 同红线）。独立预算不继承共享 deadline
    （2026-10-20 断线教训，见 _tier_fallback_deadline）。任一步失败
    fail-closed 返回 None，绝不虚报（联审 2026-10-20：会话竞争/失效
    靠本层异常吞并，不炸采集主链）。
    """
    if importlib.util.find_spec("thsdk") is None:
        return None
    if deadline is not None and deadline - time.monotonic() <= 0:
        logger.warning("资金分层ths源起跑预算已耗尽，跳过")
        return None
    from ths_session import ths_query

    data = ths_query("wencai_nlp", _THS_TIER_QUERY)
    if not isinstance(data, list):
        logger.warning("资金分层ths源查询无有效返回（共享会话两试全败）")
        return None
    now = datetime.now().astimezone()
    return _summarize_ths_tier_rows(
        data, now.date().isoformat(), now.isoformat(timespec="seconds"),
    )


def _attach_window_flows(
    camp_flows: list[dict],
    previous_flows: list[dict] | None,
    baseline_zero: bool = False,
) -> list[dict]:
    """Copy camp details, then add deltas from the compatible prior point."""
    result = _attach_flow_windows(
        camp_flows, previous_flows, "camp", baseline_zero=baseline_zero,
    )
    previous_by_camp = {
        str(entry.get("camp")): entry for entry in (previous_flows or [])
    }
    for entry in result:
        subgroups = entry.get("subgroups")
        previous = previous_by_camp.get(str(entry.get("camp")))
        if subgroups:
            entry["subgroups"] = _attach_flow_windows(
                subgroups,
                previous.get("subgroups") if previous else None,
                "subgroup",
                baseline_zero=baseline_zero,
            )
        members = entry.get("members")
        if members is not None:
            previous_members = previous.get("members") if previous else None
            attached = _attach_flow_windows(
                members, previous_members, "member_key", baseline_zero=baseline_zero,
            )
            previous_keys = {
                str(member.get("member_key")) for member in (previous_members or [])
            }
            attached_members = [{
                **member,
                "new_in_window": bool(
                    previous_members is not None
                    and str(member.get("member_key")) not in previous_keys
                ),
            } for member in attached]
            entry["members"] = sorted(
                attached_members,
                key=lambda member: (
                    member.get("window_flow_yi") is not None,
                    float(member.get("window_flow_yi") or 0.0),
                    float(member.get("flow_yi") or 0.0),
                ),
                reverse=True,
            )
    return result


def _timeline_mode(rows: list[dict]) -> str:
    return _CHECKPOINT_MODE if any(
        row.get("payload", {}).get("snapshot_mode") == _CHECKPOINT_PAYLOAD_MODE for row in rows
    ) else _LEGACY_MODE


def _previous_intraday_bucket_key(
    snapshot_key: str,
    mode: str = _LEGACY_MODE,
    grid: tuple | None = None,
) -> str | None:
    try:
        snapshot_at = datetime.strptime(snapshot_key, "%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return None
    minute_of_day = snapshot_at.hour * 60 + snapshot_at.minute
    points = (
        grid if grid is not None
        else _INTRADAY_CHECKPOINT_MINUTES if mode == _CHECKPOINT_MODE
        else _LEGACY_WINDOW_START_MINUTES
    )
    try:
        index = points.index(minute_of_day)
    except ValueError:
        # V1 兜底（混合日兼容，2026-10-13 联审）：切换日前的留档行不在 V2 网格
        # 用旧网格找邻档；读侧网格按切换日常量定档（_checkpoint_grid_of_trade_date）
        if mode == _CHECKPOINT_MODE and minute_of_day in _INTRADAY_CHECKPOINT_MINUTES_V1:
            points = _INTRADAY_CHECKPOINT_MINUTES_V1
            index = points.index(minute_of_day)
        else:
            return None
    if index == 0:
        return None
    previous = points[index - 1]
    return f"{snapshot_at.date().isoformat()} {previous // 60:02d}:{previous % 60:02d}"


def _expected_intraday_buckets(
    trade_date: str,
    now: datetime | None = None,
    mode: str = _LEGACY_MODE,
    grid: tuple | None = None,
) -> list[tuple[str, str]]:
    """Expected point keys with their gap kind when absent.

    2026-10-14 盘中急修（用户报'曲线显示不全'）：当日 timeline 固定发全天
    网格（9:30→15:00 全部档位），未来时点=pending 占位——前端已会断线
    渲染，x 轴从此固定全天、曲线随时间右长。不再跳过未来档。
    `grid`（按日推断）可显式传入 V1/V2。
    """
    now = now or datetime.now().astimezone()
    starts = (
        grid if grid is not None
        else _INTRADAY_CHECKPOINT_MINUTES if mode == _CHECKPOINT_MODE
        else _LEGACY_WINDOW_START_MINUTES
    )
    live = _is_live_trade_date(trade_date, now)
    minute_now = now.hour * 60 + now.minute
    buckets: list[tuple[str, str]] = []
    for start in starts:
        key = f"{trade_date} {start // 60:02d}:{start % 60:02d}"
        if mode == _CHECKPOINT_MODE:
            if start > minute_now:
                kind = "pending"    # 未来时点=占位，不跳过
            else:
                target = now.replace(hour=start // 60, minute=start % 60, second=0, microsecond=0)
                elapsed = (now - target).total_seconds()
                kind = "pending" if live and elapsed <= _PERSIST_CATCHUP_GRACE_SECONDS else "gap"
        else:
            window_end = next(end for end in _SESSION_WINDOW_END_MINUTES if start <= end)
            capture_minute = min(start + _INTRADAY_INTERVAL_MINUTES - 1, window_end)
            kind = "pending" if live and minute_now <= capture_minute + 1 else "gap"
        buckets.append((key, kind))
    return buckets


def _checkpoint_trading_minutes(snapshot_time: str) -> int | None:
    """首见时刻 → 该档累计交易分钟数（x 轴口径，均匀 10 分钟制 + V1 兼容）。

    2026-10-14 盘中急修：A股午后 13:00 开盘（原错设 13:30）。
    早盘 570..690 → 0,10,...,120；午后 780..900 → 120+(m-780) = 120,130,...,240
    （午后通式：780→120，810→150，900→240 与现值兼容）。
    V1 口径保留：历史日 30 分钟制读侧。
    """
    value = snapshot_time[-5:]
    minute_of_day = int(value[:2]) * 60 + int(value[3:5]) if len(value) >= 5 and value[2] == ":" else -1
    # 均匀 V2 网格：早盘 570..690 步10 → 累计=距开盘
    if 570 <= minute_of_day <= 690 and (minute_of_day - 570) % 10 == 0:
        return minute_of_day - 570
    # 午后 780..900 步10 → 累计=120+(距午后开盘)
    if 780 <= minute_of_day <= 900 and (minute_of_day - 780) % 10 == 0:
        return 120 + (minute_of_day - 780)
    # V1 30 分钟网格兼容（历史日）
    if value == "09:35":
        return 5
    if value == "10:00":
        return 25
    return 30 if value in {
        "10:30", "11:00", "14:30",
    } else None


def _missing_timeline_point(snapshot_at: str, gap_kind: str, mode: str = _LEGACY_MODE) -> dict:
    return {
        "snapshot_at": snapshot_at,
        "planned_at": snapshot_at,
        "captured_at": None,
        "point_kind": "checkpoint" if mode == _CHECKPOINT_MODE else "legacy_window",
        "trading_minutes": _checkpoint_trading_minutes(snapshot_at) if mode == _CHECKPOINT_MODE else 30,
        "missing": True,
        "gap_kind": gap_kind,
        "market_state": "missing",
        "market_state_label": "等待采集" if gap_kind == "pending" else "未采集",
        "camp_flows": [],
        "cue_basis": "window",
        "rising": [],
        "falling": [],
        "rising_total": 0,
        "falling_total": 0,
        "state_changes": [],
        "state_changes_total": 0,
        "previous_snapshot_at": None,
    }


def _sector_state_map(payload: dict) -> dict[str, str]:
    return {
        str(item.get("sector")): str(item.get("state") or "")
        for item in payload.get("items", [])
        if isinstance(item, dict) and item.get("sector")
    }


def _annotate_change_confirmations(points: list[dict], state_maps: list[dict[str, str]]) -> None:
    """Debounce: a switch only counts as confirmed once the next snapshot holds it."""
    labels = {"confirmed": "已确认", "reverted": "已反复", "pending": "待确认"}
    for index, point in enumerate(points):
        next_map = state_maps[index + 1] if index + 1 < len(state_maps) else None
        annotated = []
        for change in point.get("state_changes", []):
            # 盘中节奏审查 #5（2026-09-08）：只有下一检查点「明确等于新状态」才
            # 确认——下一快照缺该板块/insufficient/转第三态都不算确认（原逻辑
            # 只排除回到旧状态，无证据与已失效的切换全被标成已确认）
            next_state = next_map.get(change.get("sector")) if next_map else None
            if next_map is None or next_state is None:
                confirmation = "pending"
            elif next_state == change.get("from_state"):
                confirmation = "reverted"
            elif next_state == change.get("to_state"):
                confirmation = "confirmed"
            else:
                confirmation = "pending"
            annotated.append({
                **change,
                "confirmation": confirmation,
                "confirmation_label": labels[confirmation],
            })
        point["state_changes"] = annotated


# 轮动与分歧两套状态机词汇在此合流：都是"谁在领涨、谁在承压"的结构类时点，
# 用领涨/承压集合做叙事身份，避免同一行情因词汇切换被拆成多段全文复述。
_RHYTHM_STRUCTURED_STATES = (
    "structured_divergence", "technology_rotation", "defense_rotation",
)


def _rhythm_identity(point: dict) -> tuple:
    """时点的叙事身份。结构类用（类别, 领涨集合, 承压集合），集合相等即同段
    （纯排序变化不算事件）；结构类但缺集合的旧数据退化为按判词文本识别。"""
    state = str(point.get("market_state") or "")
    if state in _RHYTHM_STRUCTURED_STATES:
        leaders = frozenset(str(v) for v in (point.get("leader_camps") or []))
        laggards = frozenset(str(v) for v in (point.get("laggard_camps") or []))
        if not leaders and not laggards:
            return ("structured_text", str(point.get("market_state_label") or ""))
        return ("structured", leaders, laggards)
    return (state or "unknown",)


def _rhythm_ordered(keep: frozenset, source: list[str]) -> str:
    return "、".join(v for v in source if v in keep)


def _rhythm_diff_phrase(
    prev_leaders_list: list[str],
    leaders_list: list[str],
    prev_laggards_list: list[str],
    laggards_list: list[str],
) -> str:
    prev_leaders = frozenset(prev_leaders_list)
    leaders = frozenset(leaders_list)
    prev_laggards = frozenset(prev_laggards_list)
    laggards = frozenset(laggards_list)
    lead_add = leaders - prev_leaders
    lead_rm = prev_leaders - leaders
    lag_add = laggards - prev_laggards
    lag_rm = prev_laggards - laggards
    parts = []
    promoted = lead_add & lag_rm
    if promoted:
        parts.append(f"{_rhythm_ordered(promoted, leaders_list)}由承压转入领涨")
    demoted = lead_rm & lag_add
    if demoted:
        parts.append(f"{_rhythm_ordered(demoted, laggards_list)}由领涨转入承压")
    if lead_add - promoted:
        parts.append(f"{_rhythm_ordered(lead_add - promoted, leaders_list)}加入领涨")
    if lead_rm - demoted:
        parts.append(f"{_rhythm_ordered(lead_rm - demoted, prev_leaders_list)}退出领涨")
    if lag_add - demoted:
        parts.append(f"{_rhythm_ordered(lag_add - demoted, laggards_list)}转入承压")
    if lag_rm - promoted:
        parts.append(f"{_rhythm_ordered(lag_rm - promoted, prev_laggards_list)}离开承压")
    return "；".join(parts)


def _build_intraday_rhythm_summary(points: list[dict]) -> str:
    """全天节奏：差分式叙事——首时点给完整判词，之后只报变化，不重复罗列。

    相邻时点领涨/承压集合不变（含纯排序变化）时静默合并；集合有增删时用
    转移/加入/退出短语描述差异；集合完全不重叠或状态类别切换时才给完整
    判词（转为 …）。尾部连续 3 个及以上时点未变时补一句格局稳定提示。
    """
    real_points = [
        point for point in points
        if isinstance(point, dict)
        and not point.get("missing")
        and point.get("market_state_label")
    ]
    if not real_points:
        return ""

    events: list[str] = []
    prev_identity = None
    prev_leaders_list: list[str] = []
    prev_laggards_list: list[str] = []
    stable_run = 0
    for point in real_points:
        hm = str(point.get("snapshot_at") or "")[11:16]
        identity = _rhythm_identity(point)
        label = str(point.get("market_state_label") or "")
        leaders_list = [str(v) for v in (point.get("leader_camps") or [])]
        laggards_list = [str(v) for v in (point.get("laggard_camps") or [])]
        if prev_identity is None:
            events.append(f"{hm} {label}")
            stable_run = 1
        elif identity == prev_identity:
            stable_run += 1
        elif (
            identity[0] == "structured"
            and prev_identity[0] == "structured"
            and (
                identity[1] & prev_identity[1]
                or (not identity[1] and not prev_identity[1])
            )
        ):
            phrase = _rhythm_diff_phrase(
                prev_leaders_list, leaders_list,
                prev_laggards_list, laggards_list,
            )
            if phrase:
                events.append(f"{hm} {phrase}")
                stable_run = 1
            else:
                stable_run += 1
        else:
            events.append(f"{hm} 转为 {label}")
            stable_run = 1
        prev_identity = identity
        prev_leaders_list = leaders_list
        prev_laggards_list = laggards_list

    if stable_run >= 3:
        tail_start = str(
            real_points[len(real_points) - stable_run].get("snapshot_at") or ""
        )[11:16]
        events.append(f"（{tail_start}起连续{stable_run}个时点格局未变）")
    return "；".join(events)


def _resolve_intraday_market_breadth(latest_row: dict | None, trade_date: str) -> dict | None:
    """全市场真实涨跌家数与涨幅中位数（2026-12-08）。

    优先级：
    1. 最新快照自带的 THS 全市场实时广度（ths_full_market，含中位数）；
    2. 同日 market_pulse_history 已归档的真实涨跌家数（pulse_archive，无中位数则置 None）；
    3. 均无则返回 None（不伪造零值）。
    """
    payload = (latest_row or {}).get("payload") if isinstance(latest_row, dict) else None
    if isinstance(payload, dict):
        market_block = (payload.get("stock_level") or {}).get("market") or {}
        if isinstance(market_block.get("market_breadth"), dict):
            return dict(market_block["market_breadth"])
        ths_fb = payload.get("stock_level_fallback_ths") or {}
        if isinstance(ths_fb.get("market_breadth"), dict):
            return dict(ths_fb["market_breadth"])
        sina_fb = payload.get("stock_level_fallback_sina") or {}
        if isinstance(sina_fb.get("market_breadth"), dict):
            return dict(sina_fb["market_breadth"])
    if trade_date:
        try:
            with closing(db_get_conn()) as conn:
                row = conn.execute(
                    "SELECT up, flat, down FROM market_pulse_history WHERE trade_date=?",
                    (trade_date,),
                ).fetchone()
            if row and (row["up"] is not None or row["down"] is not None):
                up_c = int(row["up"] or 0)
                flat_c = int(row["flat"] or 0)
                down_c = int(row["down"] or 0)
                tot = up_c + flat_c + down_c
                if tot > 0:
                    return {
                        "source": "pulse_archive",
                        "up_count": up_c,
                        "down_count": down_c,
                        "flat_count": flat_c,
                        "total_count": tot,
                        "up_ratio_pct": round(up_c / tot * 100.0, 1),
                        "median_pct_chg": None,
                        "captured_at": None,
                    }
        except Exception:
            pass
    return None


def _build_intraday_verdict(
    latest_summary: dict, real_points: list[dict],
    ordered_timeline: list[dict] | None = None,
) -> tuple[str, str, int]:
    """顶部盘中判词：主导阵营 + 连续时点数 + 本段资金方向。

    分歧兜底分支原来的判词只是罗列领涨/承压前三名，改为"X主导 · 连续N时点"
    的真判词，阵营明细放进结论小字；轮动/普涨/普跌/未确认保留原有短语。
    streak 为主导阵营连续出现在领涨集合中的尾部时点数（跨轮动/分歧词汇统一
    计数）。方向为主导阵营最近一段窗口净额与前一段相比（加速/衰减）。
    """
    state = str(latest_summary.get("market_state") or "")
    label = str(latest_summary.get("market_state_label") or "")
    leaders = [str(v) for v in (latest_summary.get("leader_camps") or [])]
    laggards = [str(v) for v in (latest_summary.get("laggard_camps") or [])]
    if state == "technology_rotation":
        dominant = "科技"
    elif state == "defense_rotation":
        dominant = "防守"
    elif leaders:
        dominant = leaders[0]
    else:
        dominant = ""

    # 盘中节奏审查 #8（2026-09-08）：连续计数走完整检查点时间轴（含 missing
    # 占位）——原读压缩后的 real_points，中间断档会被表达成「连续 N 时点」
    streak_source = ordered_timeline if ordered_timeline is not None else real_points
    streak = 0
    if dominant:
        for point in reversed(streak_source):
            if dominant in [str(v) for v in (point.get("leader_camps") or [])]:
                streak += 1
            else:
                break

    direction_note = ""
    if dominant and len(real_points) >= 2:
        def _window_flow(point: dict) -> float | None:
            for camp in point.get("camp_flows") or []:
                if str(camp.get("camp_label") or "") == dominant:
                    return camp.get("window_flow_yi")
            return None

        latest_window = _window_flow(real_points[-1])
        previous_window = _window_flow(real_points[-2])
        if (
            latest_window is not None
            and previous_window is not None
            and latest_window != previous_window
        ):
            direction_note = (
                "，最近一段资金仍在加速"
                if latest_window > previous_window
                else "，最近一段资金有所衰减"
            )

    verdict_label = label
    if state == "structured_divergence" and dominant:
        verdict_label = f"{dominant}主导 · 结构分化"
        if streak >= 2:
            verdict_label += f"（连续{streak}时点）"

    conclusion = f"资金主线：{'、'.join(leaders) or '无明显领涨'}"
    if streak >= 2:
        conclusion += f"（连续{streak}个时点居前{direction_note}）"
    elif direction_note:
        conclusion += direction_note
    conclusion += f"；承压端：{'、'.join(laggards) or '无明显承压'}。"
    return verdict_label, conclusion, streak


# ---------------- 盘中量能（当时的两市成交额 + 昨日同期对比） ----------------
# 东财 push2delay trends2 分钟线：上证指数+深证综指逐分钟成交额求和，与全市场
# 逐股加总实测偏差 <1%（2026-08-17：23875 vs 24025 亿）。历史分时在 push2his
# （TLS 指纹拦截）拿不到，所以当日分钟额按日留档本地文件，从留档次一交易日起
# 提供精确到分钟的「较昨日同期」对比——顺带回答盘中是增量还是缩量。
_AMOUNT_TTL_SECONDS = 55
_AMOUNT_HISTORY_PATH = Path(__file__).with_name("market_amount_history.json")
_AMOUNT_HISTORY_KEEP_DAYS = 30
_amount_cache_lock = Lock()
_amount_cache: tuple[float, str, dict] | None = None  # (抓取时刻, 交易日ISO, pulse)


def _tencent_amount_minutes(code: str) -> tuple[str, dict[str, float]]:
    """腾讯分时量能兑底（2026-10-22 东财族级封锁现场接入；2026-12-14 收口至 emhttp 单源多域）。

    腾讯 minute/query 行格式「HHMM 现价 累计量 累计额(元)」——
    累计额需行间差分转当分钟额；分钟键统一 HH:mm 与东财 trends2 口径一致。
    节假日会返回最近交易日，非请求日上抛交由上层校验拦截。
    """
    import emhttp

    payload = emhttp.get_tx_minute_json(code, timeout=8)
    node = (payload.get("data") or {}).get(code) or {}
    data_node = node.get("data") or {}
    rows = data_node.get("data") or []
    session_date = ""
    raw = str(data_node.get("date") or "")[:8]
    if len(raw) == 8 and raw.isdigit():
        session_date = f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}"
    minutes: dict[str, float] = {}
    prev_cum = 0.0
    for line in rows:
        parts = str(line).split(" ")
        if len(parts) < 4:
            continue
        try:
            hhmm = parts[0]
            cum_yuan = float(parts[3])
        except ValueError:
            continue
        if len(hhmm) != 4:
            continue
        minute = f"{hhmm[:2]}:{hhmm[2:]}"
        minutes[minute] = round((cum_yuan - prev_cum) / 1e8, 4)
        prev_cum = cum_yuan
    if not minutes or not session_date:
        raise ValueError(f"腾讯分时量能不可用({code})")
    return session_date, minutes


def _fetch_market_amount_minutes(trade_date: str) -> tuple[str, dict[str, float]]:
    """Return (session_date, {minute: 两市合计成交额(亿)}) for the latest session."""
    amounts: dict[str, float] = {}
    session_date = ""
    per_market: dict[str, tuple[str, dict[str, float]]] = {}
    for market, secid in (("sh", "1.000001"), ("sz", "0.399106")):
        trends_path = (
            "/api/qt/stock/trends2/get"
            f"?secid={secid}&fields1=f1,f2,f3,f7,f8&fields2=f51,f53,f56,f57,f58&iscr=0&ndays=1"
        )
        import emhttp

        payload = None
        for host in _EASTMONEY_CLIST_HOSTS:
            try:
                payload = _request_json(host + trends_path, timeout=8)
                break
            except emhttp.EastmoneyCircuitOpen as exc:
                # 2026-12-09 L2 进化审 P0-2：push2 全族熔断期间直接跳出 4 域轮询切腾讯分时，
                # 消除 4 域×2 市的 8 条重复告警刷屏。
                logger.warning("market_amount_minutes_circuit_open(%s): %s", market, exc)
                break
            except Exception as exc:
                logger.warning("market_amount_minutes_fetch_failed(%s, %s): %s", market, host, exc)
        if payload is None:
            # 东财全域名失败 → 腾讯分时兑底（2026-10-22 接入；两市校验逻辑
            # 下方共用，腾讯非请求日同样被拦截）。腾讯也挂才 fail-closed。
            try:
                date_t, minutes_t = _tencent_amount_minutes(
                    "sh000001" if market == "sh" else "sz399106")
                per_market[market] = (date_t, minutes_t)
                logger.info("market_amount_minutes_tencent_fallback(%s)", market)
                continue
            except Exception:
                logger.warning("market_amount_minutes_tencent_failed(%s)", market,
                               exc_info=True)
            # fail-closed：单市全域名失败必须上抛——若跳过会让另一市被当
            # 两市合计（盘中节奏审查 #4 红线），域名链只救脉冲封锁不掩盖断供
            raise ValueError(f"{market} 市分钟线全域名拉取失败")
        trends = (payload.get("data") or {}).get("trends") or []
        market_minutes: dict[str, float] = {}
        market_date = ""
        for line in trends:
            parts = str(line).split(",")
            if len(parts) < 4:
                continue
            try:
                amount_yuan = float(parts[3])
            except ValueError:
                continue
            market_date = parts[0][:10]
            market_minutes[parts[0][-5:]] = market_minutes.get(parts[0][-5:], 0.0) + amount_yuan / 1e8
        per_market[market] = (market_date, market_minutes)
    # 盘中节奏审查 #4（2026-09-08）：两路各自解析后校验——单市空响应/两市
    # 交易日不一致/任一路非请求日都不许合成"两市合计"（原按 HH:mm 盲加，
    # 沪前日+深当日会混加成当日总额且照常留档）
    dates = {date for date, _ in per_market.values()}
    if len(dates) != 1 or next(iter(dates)) != trade_date:
        raise ValueError(f"两市分钟线交易日不一致或非当日: {per_market.keys()}->{dates}")
    if any(not minutes for _, minutes in per_market.values()):
        raise ValueError("任一市场分钟线为空，两市合计不可用")
    amounts: dict[str, float] = {}
    for _, market_minutes in per_market.values():
        for minute, value in market_minutes.items():
            amounts[minute] = amounts.get(minute, 0.0) + value
    return next(iter(dates)), amounts


def _load_amount_history() -> dict:
    try:
        history = json.loads(_AMOUNT_HISTORY_PATH.read_text(encoding="utf-8"))
        return history if isinstance(history, dict) else {}
    except Exception:
        return {}


def _save_amount_history(history: dict) -> None:
    try:
        for stale_date in sorted(history)[: -_AMOUNT_HISTORY_KEEP_DAYS]:
            history.pop(stale_date, None)
        temp_path = _AMOUNT_HISTORY_PATH.with_suffix(".tmp")
        temp_path.write_text(json.dumps(history, ensure_ascii=False), encoding="utf-8")
        temp_path.replace(_AMOUNT_HISTORY_PATH)
    except Exception:
        logger.warning("量能历史留档写入失败", exc_info=True)


# 量能同期对比口径闸：基准分钟必须追平当日 as_of（±3 分钟容忍分钟网格抖动）。
# 基准日断档（如 8/26 只录到 13:11）硬比 8/28 全天会出「+62.8% 增量」假信号（2026-08-29 实证）
_AMOUNT_COMPARE_TOLERANCE_MIN = 3


def _minute_of_day(text: str) -> int:
    try:
        hh, mm = str(text).split(":")
        return int(hh) * 60 + int(mm)
    except (ValueError, AttributeError):
        return -1


def compute_amount_pulse(
    today_minutes: dict[str, float],
    history: dict,
    trade_date: str,
) -> dict:
    """当日累计成交额 vs 上一留档日同期（对齐到同一分钟；午休取最近已收盘分钟）。

    基准日留档没录到当日口径分钟（断档/后端缺席）时停用对比并标注
    previous_incomplete——绝不拿 13:11 的半日量硬比全天量。
    """
    ordered = sorted(today_minutes.items())
    if not ordered:
        return {"status": "unavailable"}
    minute = ordered[-1][0]
    result = {
        "status": "ready",
        "trade_date": trade_date,
        "as_of_minute": minute,
        "is_full_day": minute >= "15:00",
        "cumulative_yi": round(sum(value for _, value in ordered), 1),
        "previous_date": None,
        "previous_minute": None,
        "previous_yi": None,
        "change_pct": None,
        "trend": None,
        "previous_incomplete": False,
    }
    previous_dates = sorted(date for date in history if date < trade_date)
    if not previous_dates:
        return result
    result["previous_date"] = previous_dates[-1]
    previous_rows = history.get(previous_dates[-1]) or []
    prefix = 0.0
    previous_minute = None
    previous_yi = None
    for row in previous_rows:
        try:
            row_minute, row_value = str(row[0]), float(row[1])
        except (TypeError, ValueError, IndexError):
            continue
        if row_minute > minute:
            break
        prefix += row_value
        previous_minute = row_minute
        previous_yi = prefix
    if previous_minute is not None:
        result["previous_minute"] = previous_minute
        result["previous_yi"] = round(previous_yi, 1) if previous_yi else None
    if previous_minute is None or not previous_yi:
        return result
    if _minute_of_day(minute) - _minute_of_day(previous_minute) > _AMOUNT_COMPARE_TOLERANCE_MIN:
        # 基准只录到更早分钟：与本期不可比，如实标注停比
        result["previous_incomplete"] = True
        return result
    change_pct = (
        round((result["cumulative_yi"] - previous_yi) / previous_yi * 100, 1)
        if previous_yi > 0 else None
    )
    result.update({
        "change_pct": change_pct,
        "trend": (
            None if change_pct is None
            else "平量" if abs(change_pct) < 1
            else "增量" if change_pct > 0
            else "缩量"
        ),
    })
    return result


def get_market_amount_pulse(trade_date: str) -> dict | None:
    """Live two-market turnover pulse with yesterday same-time comparison.

    Live fetch only for today's session (cached ~1min); historical dates are
    served from the archived minute file when present.
    """
    global _amount_cache
    now_dt = datetime.now().astimezone()
    today_iso = now_dt.date().isoformat()
    post_close = now_dt.weekday() >= 5 or now_dt.strftime("%H%M") >= "1505"
    ttl = 3600.0 if post_close else _AMOUNT_TTL_SECONDS
    if trade_date == today_iso:
        # 2026-12-08 Wave A：先查内存缓存再读盘上 138KB history JSON，盘后冻结避免每 60s 重复写盘
        with _amount_cache_lock:
            if (
                _amount_cache
                and _amount_cache[1] == trade_date
                and time.time() - _amount_cache[0] < ttl
            ):
                return _amount_cache[2]
    history = _load_amount_history()
    if trade_date != today_iso:
        stored = history.get(trade_date)
        if not stored:
            return None
        minutes = {}
        for row in stored:
            try:
                minutes[str(row[0])] = float(row[1])
            except (TypeError, ValueError, IndexError):
                continue
        return compute_amount_pulse(minutes, history, trade_date)
    fallback = None
    with _amount_cache_lock:
        if _amount_cache and _amount_cache[1] == trade_date:
            fallback = _amount_cache[2]
    try:
        session_date, minutes = _fetch_market_amount_minutes(trade_date)
        if session_date != trade_date or not minutes:
            return fallback
        history[trade_date] = [
            [minute, round(value, 3)] for minute, value in sorted(minutes.items())
        ]
        _save_amount_history(history)
        pulse = compute_amount_pulse(minutes, history, trade_date)
        with _amount_cache_lock:
            _amount_cache = (time.time(), trade_date, pulse)
        return pulse
    except Exception:
        logger.warning("盘中量能抓取失败", exc_info=True)
        return fallback


from contextvars import ContextVar

_PREFETCHED_SECTOR_ROWS: ContextVar[tuple[str, list[dict]] | None] = ContextVar(
    "_PREFETCHED_SECTOR_ROWS", default=None,
)


def _compact_timeline_camp_flows(camp_flows: list[dict] | None) -> list[dict]:
    """2026-12-08 Wave A：历史时间轴/节奏带节点剥离前端未消费的 members/subgroups，
    将 /intraday-state 载荷从 ~1.2MB 压至 ~350KB，同时避免 30 分钟锚混入 10 分钟子明细。"""
    if not camp_flows:
        return []
    return [
        {k: v for k, v in cf.items() if k not in ("members", "subgroups")}
        for cf in camp_flows
    ]


def _build_board_window_flows(
    latest_row: dict | None,
    previous_row: dict | None,
    *,
    baseline_zero: bool = False,
) -> dict:
    """全板块窗口资金单源（2026-12-11 方案 A 配套，P0-2 同族盲区修复）。

    camp_flows.members 只挂 emerging 阵营的动态概念，其余核心行业板块不在档——
    前端 boardFundMap 因此拿不到窗口差分，定格组头资金窗与三源串联闸被静默
    拦截（归入 intersection）。这里按最新留档行的全部板块输出当日累计 + 相邻
    检查点差分（不剔 parent、不调 _drop_redundant_parents：定格组头候选按东财
    原名精确查，剔板块会让该组资金档凭空消失）。口径 fail-closed，绝不补零：
    - 无留档行 → waiting；
    - 开盘首档（上一档键不存在）→ baseline_zero，窗口=当日累计；
    - 上一档键存在但行缺失 → gap，全部窗口置 None（绝不跨缺口差分）；
    - 上一档存在 → ready，同名板块差分；盘中新入选（上档无同名）置 None。
    sector_display 不在这里填：由 stocks_api 的 sector_alias.decorate_response
    按列表撞名规则统一装饰。结果进进程 memo 跨请求共享，调用方只读。
    """
    if not latest_row:
        return {"status": "waiting", "from": None, "to": None, "items": []}

    def _factory() -> dict:
        previous_net: dict[str, float] = {}
        for item in (previous_row["payload"].get("items", []) if previous_row else []):
            if not isinstance(item, dict):
                continue
            sector = str(item.get("sector") or "").strip()
            net = _float_or_none(item.get("today_net_yi"))
            if sector and net is not None and math.isfinite(net):
                previous_net[sector] = net
        if previous_row:
            status = "ready"
        elif baseline_zero:
            status = "baseline_zero"
        else:
            status = "gap"
        items = []
        for item in latest_row["payload"].get("items", []):
            if not isinstance(item, dict):
                continue
            sector = str(item.get("sector") or "").strip()
            current = _float_or_none(item.get("today_net_yi"))
            if not sector or current is None or not math.isfinite(current):
                continue
            if previous_row:
                before = previous_net.get(sector)
                window = round(current - before, 2) if before is not None else None
            elif baseline_zero:
                window = round(current, 2)
            else:
                window = None
            items.append({
                "sector": sector,
                "today_net_yi": round(current, 2),
                "window_net_yi": window,
                "state_label": item.get("state_label") or None,
                "taxonomy_level": item.get("taxonomy_level") or None,
                "parent_sector": item.get("parent_sector") or None,
            })
        return {
            "status": status,
            "from": previous_row["snapshot_key"] if previous_row else None,
            "to": latest_row["snapshot_key"],
            "items": items,
        }

    # 版本键 = snapshot_key + generated_at(=captured_at) + created_at（_row_version
    # 既有口径）：同桶重采/库内修补都会换版本，不会服务旧差分
    return _memoized_point(
        f"bwf:{_row_version(latest_row)}<{_row_version(previous_row)}|zero={baseline_zero}",
        _factory,
    )


def get_intraday_sector_monitor(
    trade_date: str, latest_trade_date: str, *, include_band_timeline: bool = False,
) -> dict:
    """Read checkpoint snapshots while preserving legacy-window history.

    2026-12-11 方案 A：节奏带已从 /intraday 挂载下线，band_timeline（~112KB/分钟）
    默认不再计算与返回；仅 include_band_timeline=True 时附带（回退/留档用）。
    """
    rows = _read_sector_snapshots(trade_date)
    if trade_date == latest_trade_date:
        token = _PREFETCHED_SECTOR_ROWS.set((trade_date, rows))
        try:
            current = get_eastmoney_sector_fund_snapshot(trade_date, latest_trade_date)
        finally:
            _PREFETCHED_SECTOR_ROWS.reset(token)
    else:
        current = rows[0]["payload"] if rows else get_eastmoney_sector_fund_snapshot(
            trade_date, latest_trade_date,
        )
    mode = _timeline_mode(rows)
    if mode == _CHECKPOINT_MODE:
        rows = [
            row for row in rows
            if row.get("payload", {}).get("snapshot_mode") == _CHECKPOINT_PAYLOAD_MODE
        ]
    # 采样网格按切换日常量定档（终审 2026-11-03：V1 日按旧网格读、V2 日按新
    # 网格读；不再按留档行推断——V1 日 9:35 档漏采不再误判成 V2）
    grid = _checkpoint_grid_of_trade_date(trade_date) if mode == _CHECKPOINT_MODE else None
    auction_snapshot = _public_auction_snapshot(get_thsdk_auction_snapshot(trade_date))
    routing = build_source_routing(current)
    try:
        market_amount = get_market_amount_pulse(trade_date)
    except Exception:
        market_amount = None
        logger.warning("盘中量能脉冲计算失败", exc_info=True)
    if trade_date != latest_trade_date and not rows:
        return {
            "status": "historical_unavailable",
            "status_label": "历史日期不读取盘中快照",
            "trade_date": trade_date,
            "current_snapshot": current,
            "snapshot_count": 0,
            "missing_count": 0,
            "latest_snapshot_at": None,
            "previous_snapshot_at": None,
            "market_state": "mixed",
            "market_state_label": "历史日期不判盘中变化",
            "market_conclusion": "历史日期继续使用收盘后的7日序列，不用当前盘中接口覆盖。",
            "rhythm_summary": "",
            "camp_flows": [],
            "board_window_flows": {"status": "waiting", "from": None, "to": None, "items": []},
            "overall_change": None,
            "changes": [],
            "changes_total": 0,
            "timeline": [],
            "timeline_mode": mode,
            "auction_snapshot": auction_snapshot,
            "market_amount": market_amount,
            # 终审修正（2026-11-03）：不再写死 V2 网格——按切换日常量选当日
            # 制式（V2=26 档 / V1=9 档 / legacy 时代=8 窗口）
            "expected_point_count": len(
                _checkpoint_grid_of_trade_date(trade_date) or _LEGACY_WINDOW_START_MINUTES
            ),
            "recorded_point_count": 0,
            "source_routing": routing,
            "is_intraday_session": False,
            "refresh_interval_minutes": _INTRADAY_INTERVAL_MINUTES,
        }

    now = datetime.now().astimezone()
    is_intraday_session = _is_live_trade_date(trade_date, now)
    is_intraday_display = (
        trade_date == now.date().isoformat()
        and _is_intraday_display_window(now)
    )
    rows_by_key = {row["snapshot_key"]: row for row in rows}
    latest_row = rows[0] if rows else None
    previous_row = (
        rows_by_key.get(_previous_intraday_bucket_key(latest_row["snapshot_key"], mode, grid))
        if latest_row else None
    )
    latest_payload = latest_row["payload"] if latest_row else current
    latest_summary = _row_summary(latest_row) if latest_row else _summarize_snapshot(latest_payload)
    previous_summary = _row_summary(previous_row) if previous_row else None
    changes = []
    prior_row = (
        rows_by_key.get(_previous_intraday_bucket_key(previous_row["snapshot_key"], mode, grid))
        if previous_row else None
    )
    prior_state_map = _sector_state_map(prior_row["payload"]) if prior_row else None
    if latest_row and previous_row:
        previous_by_sector = {
            str(item.get("sector")): item
            for item in previous_row["payload"].get("items", [])
        }
        for item in latest_payload.get("items", []):
            sector = str(item.get("sector") or "")
            previous = previous_by_sector.get(sector)
            if not previous or previous.get("state") == item.get("state"):
                continue
            # A switch straight back to the state seen two snapshots ago is
            # threshold flapping, not a fresh intraday event.
            flapping = (
                prior_state_map is not None
                and prior_state_map.get(sector) == str(item.get("state") or "")
            )
            changes.append(({
                "sector": sector,
                "sector_display": sector_alias.display_name(sector),
                "side": item.get("side"),
                "from_state": previous.get("state"),
                "from_label": previous.get("state_label") or "--",
                "to_state": item.get("state"),
                "to_label": item.get("state_label") or "--",
                "today_net_yi": item.get("today_net_yi"),
                "five_day_net_yi": item.get("five_day_net_yi"),
                "pct_chg": item.get("pct_chg"),
                "up_ratio": item.get("up_ratio"),
                "confirmation": "flapping" if flapping else "pending",
                "confirmation_label": "反复" if flapping else "待确认",
            }, _taxonomy_cue_rank(item)))
    # 细分优先：同阵营内子行业事件排在父板块前（事件本身不去重）。
    changes.sort(key=lambda pair: (
        pair[0].get("confirmation") == "flapping",
        _CAMP_RANK.get(pair[0].get("side"), 99),
        pair[1],
        pair[0].get("sector", ""),
    ))
    changes = [change for change, _ in changes]
    changes_total = len(changes)

    chronological = list(reversed(rows))
    real_points: list[dict] = []
    state_maps: list[dict[str, str]] = []
    for row in chronological:
        previous_key = _previous_intraday_bucket_key(row["snapshot_key"], mode, grid)
        comparison_row = rows_by_key.get(previous_key) if previous_key else None
        baseline_zero = previous_key is None
        window_complete = baseline_zero or comparison_row is not None
        summary = _row_summary(row)
        prev_summary = _row_summary(comparison_row) if comparison_row else None
        cues = _row_cues(row, comparison_row, baseline_zero=True) if baseline_zero else (
            _row_cues(row, comparison_row) if comparison_row else {
                "cue_basis": "window",
                "rising": [],
                "falling": [],
                "rising_total": 0,
                "falling_total": 0,
                "state_changes": [],
                "state_changes_total": 0,
            }
        )
        real_points.append({
            "snapshot_at": row["snapshot_key"],
            "planned_at": row["payload"].get("planned_at") or row["snapshot_key"],
            "captured_at": (
                row["payload"].get("captured_at")
                or row["payload"].get("generated_at")
            ),
            "backfilled": bool(row["payload"].get("backfilled")),
            "point_kind": "checkpoint" if mode == _CHECKPOINT_MODE else "legacy_window",
            "trading_minutes": (
                _checkpoint_trading_minutes(row["snapshot_key"])
                if mode == _CHECKPOINT_MODE else _INTRADAY_INTERVAL_MINUTES
            ),
            "compare_from": comparison_row["snapshot_key"] if comparison_row else None,
            "missing": False,
            "gap_kind": None,
            "market_state": summary["market_state"],
            "market_state_label": summary["market_state_label"],
            "leader_camps": list(summary.get("leader_camps") or []),
            "laggard_camps": list(summary.get("laggard_camps") or []),
            "camp_flows": _compact_timeline_camp_flows(
                _attach_window_flows(
                    summary["camp_flows"],
                    prev_summary["camp_flows"] if prev_summary else None,
                    baseline_zero=baseline_zero,
                )
            ),
            "tier_totals": summary.get("tier_totals"),
            "tier_source": summary.get("tier_source"),
            "fallback_tier_totals": summary.get("fallback_tier_totals"),
            "fallback_tier_source": summary.get("fallback_tier_source"),
            "window_complete": window_complete,
            "previous_snapshot_at": (
                comparison_row["snapshot_key"] if comparison_row else None
            ),
            **cues,
            "state_changes": [dict(change) for change in cues["state_changes"]],
        })
        state_maps.append(_sector_state_map(row["payload"]))
    _annotate_change_confirmations(real_points, state_maps)
    points_by_key = {point["snapshot_at"]: point for point in real_points}
    timeline = [
        points_by_key.pop(key, None) or _missing_timeline_point(key, kind, mode)
        for key, kind in _expected_intraday_buckets(trade_date, mode=mode, grid=grid)
    ]
    if points_by_key:
        # Rows outside the expected grid (should not happen) must not vanish.
        timeline = sorted(
            timeline + list(points_by_key.values()),
            key=lambda point: point["snapshot_at"],
        )

    overall_change = None
    if previous_summary and previous_summary["market_state"] != latest_summary["market_state"]:
        overall_change = {
            "from_label": previous_summary["market_state_label"],
            "to_label": latest_summary["market_state_label"],
        }
    latest_camp_flows = _attach_window_flows(
        latest_summary["camp_flows"],
        previous_summary["camp_flows"] if previous_summary else None,
        baseline_zero=(
            latest_row is not None
            and _previous_intraday_bucket_key(latest_row["snapshot_key"], mode, grid) is None
        ),
    )
    # 全板块窗口资金与 latest_camp_flows 同一基线判定（开盘首档=基线为零口径）
    board_window_flows = _build_board_window_flows(
        latest_row, previous_row,
        baseline_zero=(
            latest_row is not None
            and _previous_intraday_bucket_key(latest_row["snapshot_key"], mode, grid) is None
        ),
    )
    missing_count = sum(1 for point in timeline if point.get("gap_kind") == "gap")
    # 时点计数只算固定 checkpoint：竞价快照是独立卡片、有自己的状态展示，
    # 混进分母会在竞价失败时出现「9/10 缺0」这种对不上的账
    expected_point_count = len(
        grid if grid is not None and mode == _CHECKPOINT_MODE
        else _INTRADAY_CHECKPOINT_MINUTES if mode == _CHECKPOINT_MODE
        else _LEGACY_WINDOW_START_MINUTES
    )
    verdict_label, conclusion, _verdict_streak = _build_intraday_verdict(
        latest_summary, real_points, timeline,
    )
    rhythm_summary = _build_intraday_rhythm_summary(timeline)
    market_breadth = _resolve_intraday_market_breadth(latest_row, trade_date)
    fund_shift = None
    try:
        import sector_balance_timeline as sbt

        fund_shift = sbt.get_intraday_fund_shift(trade_date)
    except Exception:
        logger.debug("intraday_state_fund_shift_failed", exc_info=True)
    return {
        "status": "ready" if latest_row else "waiting",
        "status_label": (
            "盘中状态已记录" if is_intraday_display and latest_row
            else "等待首个扫描时点" if is_intraday_display
            else "盘后已冻结" if latest_row
            else "非交易时段"
        ),
        "trade_date": trade_date,
        "current_snapshot": current,
        "snapshot_count": len(rows),
        "recorded_point_count": len(rows),
        "expected_point_count": expected_point_count,
        "missing_count": missing_count,
        "latest_snapshot_at": latest_row["snapshot_key"] if latest_row else None,
        "previous_snapshot_at": previous_row["snapshot_key"] if previous_row else None,
        "market_state": latest_summary["market_state"],
        "market_state_label": verdict_label,
        "market_state_detail": latest_summary["market_state_label"],
        "market_conclusion": conclusion,
        "rhythm_summary": rhythm_summary,
        "camp_flows": latest_camp_flows,
        "board_window_flows": board_window_flows,
        "overall_change": overall_change,
        "changes": changes[:12],
        "changes_total": changes_total,
        "timeline": timeline,
        # 2026-12-11 方案 A：节奏带下线后默认省略 band_timeline（省 ~112KB/分钟）
        **(
            {"band_timeline": _build_band_timeline(timeline, mode, rows_by_key=rows_by_key, grid=grid)}
            if include_band_timeline else {}
        ),
        "timeline_mode": mode,
        "auction_snapshot": auction_snapshot,
        "market_amount": market_amount,
        "market_breadth": market_breadth,
        "fund_shift": fund_shift,
        "source_routing": routing,
        "is_intraday_session": is_intraday_display,
        "refresh_interval_minutes": _INTRADAY_INTERVAL_MINUTES,
        "capture_poll_seconds": _INTRADAY_SCHEDULER_TICK_SECONDS,
    }


def _intraday_capture_due(
    now: datetime | None = None,
    captured: set[str] | None = None,
) -> str | None:
    """Return the fixed checkpoint inside its capture or catch-up window.

    2026-10-13 起按 V2 10 分钟网格采样（23 档/日）；catchup 窗
    _PERSIST_CATCHUP_GRACE_SECONDS=600s 在 10 分钟制下恰为一个档距——
    错过某档最迟 10 分钟内补采，超窗即永久缺档（与旧 30 分钟制一致）。
    """
    now = now or datetime.now().astimezone()
    if now.weekday() >= 5:
        return None
    for checkpoint in _INTRADAY_CHECKPOINT_MINUTES:
        target = now.replace(
            hour=checkpoint // 60,
            minute=checkpoint % 60,
            second=0,
            microsecond=0,
        )
        elapsed = (now - target).total_seconds()
        if 0 <= elapsed <= _PERSIST_CATCHUP_GRACE_SECONDS:
            key = f"{now.date().isoformat()} {checkpoint // 60:02d}:{checkpoint % 60:02d}"
            if captured is None or key not in captured:
                return key
    return None


def _lookup_calendar_trading_day(now: datetime) -> tuple[bool, bool]:
    """查询交易日历判断今日是否交易日，返回 (is_trading, authoritative)。

    2026-12-08 进化审 Wave 1：区分「日历权威结果」与「异常回退工作日」，
    调度循环仅在 authoritative=True 时缓存整日，防法定节假日遇网络抖动锁死全天误跑。
    """
    try:
        import tushare_client as tc

        today_iso = now.date().isoformat()
        return tc.resolve_calendar_trade_date(today_iso) == today_iso.replace("-", ""), True
    except Exception:
        logger.warning("intraday_trading_day_lookup_failed", exc_info=True)
        return now.weekday() < 5, False


def _is_calendar_trading_day(now: datetime) -> bool:
    """Ask the trade calendar whether today is an open session; weekday fallback."""
    return _lookup_calendar_trading_day(now)[0]


_INTRADAY_SCHEDULER_TICK_SECONDS = 5
# 2026-10-22 实测复盘：10:00 档 push2 族断连 8 分钟，60s 退避+~25s 采
# 集耗时 → 每轮 ~85s，7 轮才赶上源恢复，主力撤逃通知延迟 8 分钟（其中
# ~6 分钟在等退避）。降至 25s：失败轮间隔 ~50s，9 分钟补采窗从 ~6 轮
# 提到 ~11 轮，最坏通知延迟减半；代价是源断供期探测频率翻倍（轻量请求）。
_INTRADAY_FAILURE_BACKOFF_SECONDS = 25
_INTRADAY_ALERT_RETRY_INTERVAL_SECONDS = 30
# 淘股吧题材蒸馏节流：题材榜跃升/量比是分钟级信号，10 分钟一轮足够密，
# 也给 openclaw 语义层留足上一轮跑完的时间
_TGB_INTRADAY_SYNC_INTERVAL_SECONDS = 600


async def _retry_intraday_alerts(trade_date: str) -> None:
    """后台补发到期告警；失败只记日志，不占用采集调度时序。"""
    try:
        import intraday_alerts

        await asyncio.to_thread(intraday_alerts.retry_pending, trade_date)
    except Exception:
        logger.warning("intraday_alert_retry_failed", exc_info=True)


def _run_tgb_intraday_sync(trade_date_compact: str) -> None:
    """淘股吧题材蒸馏一轮（抓榜→打分→落库→openclaw语义层；不推飞书，
    数据走 /api/stocks/market/tgb-intraday 供工作台读取）。"""
    try:
        import tgb_intraday_distiller

        tgb_intraday_distiller.sync_intraday(trade_date_compact, push=False)
    except Exception:
        logger.warning("tgb_intraday_sync_failed", exc_info=True)


async def run_intraday_snapshot_scheduler(stop_event: asyncio.Event) -> None:
    """Capture auction and continuous checkpoints without a browser session."""
    captured: set[str] = set()
    attempts: dict[str, int] = {}
    last_failure_at = 0.0
    next_retry_at = 0.0
    last_auction_failure_at = 0.0
    last_alert_retry_at = 0.0
    alert_retry_task: asyncio.Task | None = None
    last_tgb_sync_at = 0.0
    tgb_sync_task: asyncio.Task | None = None
    post_close_audit_date = ""
    last_post_close_attempt_at = 0.0
    holiday_checked_date = ""
    holiday_cached = False
    while not stop_event.is_set():
        try:
            now = datetime.now().astimezone()
            due = _intraday_capture_due(now, captured)
            today_iso = now.date().isoformat()
            if (
                time.monotonic() - last_alert_retry_at
                >= _INTRADAY_ALERT_RETRY_INTERVAL_SECONDS
                and (alert_retry_task is None or alert_retry_task.done())
            ):
                last_alert_retry_at = time.monotonic()
                alert_retry_task = asyncio.create_task(
                    _retry_intraday_alerts(today_iso)
                )
            # 淘股吧题材蒸馏（2026-10-27 接线）：盘中窗口 10 分钟节流，后台
            # 任务跑（openclaw 语义层最慢 240s），模块内 _sync_lock 防重入；
            # 节假日复用日历缓存，非交易日不落库（题材榜是时点数据）
            try:
                import tgb_intraday_distiller
                tgb_in_window = tgb_intraday_distiller.is_intraday_window(now)
            except Exception:
                tgb_in_window = False
            if (
                tgb_in_window
                and time.monotonic() - last_tgb_sync_at
                >= _TGB_INTRADAY_SYNC_INTERVAL_SECONDS
                and (tgb_sync_task is None or tgb_sync_task.done())
            ):
                if holiday_checked_date != today_iso:
                    holiday_cached, authoritative = await asyncio.to_thread(
                        _lookup_calendar_trading_day, now)
                    if authoritative:
                        holiday_checked_date = today_iso
                if holiday_cached:
                    last_tgb_sync_at = time.monotonic()
                    tgb_sync_task = asyncio.create_task(asyncio.to_thread(
                        _run_tgb_intraday_sync, today_iso.replace("-", "")))
            # 盘后单源对账（2026-10-22 接入）：交易日 16:05 后校验 T-1 日
            # ths 曲线 vs tushare moneyflow（条目去重当日一次；失败不阻断主链）
            if (now.weekday() < 5 and now.hour * 60 + now.minute >= 16 * 60 + 5
                    and post_close_audit_date != today_iso
                    and time.monotonic() - last_post_close_attempt_at
                    >= _INTRADAY_FAILURE_BACKOFF_SECONDS):
                last_post_close_attempt_at = time.monotonic()
                try:
                    import intraday_alerts
                    completed = await asyncio.to_thread(
                        intraday_alerts.post_close_tier_audit, today_iso)
                    if completed:
                        # DB 台账负责跨重启去重；进程内日期戳避免每 tick 扫库。
                        post_close_audit_date = today_iso
                except Exception:
                    logger.warning("intraday_alert_hook_failed",
                                   exc_info=True)
            auction_key = f"{today_iso} 09:25:{_AUCTION_SOURCE}"
            auction_due = (
                now.weekday() < 5
                and now.hour * 60 + now.minute >= _AUCTION_CHECKPOINT_MINUTE
                and auction_key not in captured
                and time.monotonic() - last_auction_failure_at >= _INTRADAY_FAILURE_BACKOFF_SECONDS
            )
            if auction_due:
                if holiday_checked_date != today_iso:
                    holiday_cached, authoritative = await asyncio.to_thread(_lookup_calendar_trading_day, now)
                    if authoritative:
                        holiday_checked_date = today_iso
                if holiday_cached:
                    refresh_auction = now.hour * 60 + now.minute <= _AUCTION_CHECKPOINT_MINUTE + 2
                    auction = await asyncio.to_thread(
                        get_thsdk_auction_snapshot, today_iso, refresh_auction,
                    )
                    # partial（部分行业竞价缺口）已照常落库，重试一次仍 partial 即收货：
                    # 名字匹配类缺口是确定性的，全天重试只产生日志噪音
                    attempts[auction_key] = attempts.get(auction_key, 0) + 1
                    if auction.get("status") == "ready" or (
                        auction.get("status") == "partial" and attempts[auction_key] >= 2
                    ):
                        captured.add(auction_key)
                        logger.info(
                            "auction_snapshot_captured status=%s rows=%s coverage=%s",
                            auction.get("status"), auction.get("row_count"), auction.get("coverage"),
                        )
                    else:
                        last_auction_failure_at = time.monotonic()
                        logger.warning(
                            "auction_snapshot_unavailable detail=%s", auction.get("detail"),
                        )
                else:
                    captured.add(auction_key)
            if (
                due
                and due not in captured
                and time.monotonic() >= next_retry_at
            ):
                due_capture_failed = False
                if holiday_checked_date != today_iso:
                    holiday_cached, authoritative = await asyncio.to_thread(_lookup_calendar_trading_day, now)
                    if authoritative:
                        holiday_checked_date = today_iso
                if holiday_cached:
                    snapshot = await asyncio.to_thread(
                        get_eastmoney_sector_fund_snapshot, today_iso, today_iso, True,
                    )
                    attempts[due] = attempts.get(due, 0) + 1
                    # generated_at 守卫：任何早退路径返回的上一时点落库行都不算
                    # 本时点已采，否则会出现「假捕获」并把末班时点永久标缺口
                    generated = str(snapshot.get("generated_at") or "")
                    fresh = bool(generated) and generated[:16].replace("T", " ") >= due
                    attempt_no = attempts[due]
                    tier_missing = _snapshot_tier_missing(snapshot)
                    acceptable = snapshot.get("status") == "ready" or (
                        snapshot.get("status") == "partial" and attempt_no >= 2
                    )
                    # 2026-11-12 拍板：degraded 只是报价降级，完整 THS 曲线仍告警。
                    if snapshot.get("status") == "degraded" and not tier_missing:
                        acceptable = True
                    if fresh and not tier_missing:
                        try:
                            import intraday_alerts
                            await asyncio.to_thread(
                                intraday_alerts.on_tier_healthy, today_iso, due,
                            )
                        except Exception:
                            logger.warning("intraday_alert_hook_failed", exc_info=True)

                    # P0-4 必须在 acceptable 分支外：东财 unavailable 时
                    # acceptable=False，但三族健康矩阵仍需执行。
                    if fresh and snapshot.get("status") == "unavailable" and tier_missing:
                        tencent_health = await asyncio.to_thread(
                            _probe_tencent_family, today_iso, due,
                        )
                        health = _classify_source_family_health(
                            fresh, True, True, not tencent_health["available"],
                        )
                        if health["all_down"]:
                            evidence = {
                                "eastmoney": (
                                    f"status={snapshot.get('status')} "
                                    f"generated_at={generated}"
                                ),
                                "ths": "tier_method/ths四档缺失",
                                "tencent": tencent_health["detail"],
                            }
                            try:
                                import intraday_alerts
                                await asyncio.to_thread(
                                    intraday_alerts.on_source_outage,
                                    today_iso, due, evidence,
                                )
                            except Exception:
                                logger.warning("intraday_alert_hook_failed", exc_info=True)

                    # tier 断供拒收（2026-10-20 14:00 断点复盘；2026-10-22 换源
                    # 后主源=ths 单源，东财已踢出曲线链）：ready 但 ths 采空
                    # → 补采窗内拒收，退避重试（游客会话挂走~9分钟自愈模式）；
                    # 超窗照常收货防尾盘活锁，断线披露交前端
                    within_retry_window = False
                    due_at = None
                    if acceptable and tier_missing:
                        try:
                            due_at = datetime.strptime(due, "%Y-%m-%d %H:%M")
                        except ValueError:
                            due_at = None
                        within_retry_window = due_at is not None and (
                            now.replace(tzinfo=None) - due_at
                        ) <= timedelta(minutes=_INTRADAY_TIER_RETRY_WINDOW_MINUTES)
                        if within_retry_window:
                            acceptable = False
                            logger.warning(
                                "intraday_snapshot_tier_missing bucket=%s attempt=%s "
                                "ths主源采空，补采窗内拒收触发退避重试",
                                due, attempt_no,
                            )
                    elif tier_missing:
                        try:
                            due_at = datetime.strptime(due, "%Y-%m-%d %H:%M")
                        except ValueError:
                            due_at = None
                        within_retry_window = due_at is not None and (
                            now.replace(tzinfo=None) - due_at
                        ) <= timedelta(minutes=_INTRADAY_TIER_RETRY_WINDOW_MINUTES)
                    if fresh and tier_missing and within_retry_window:
                        try:
                            import intraday_alerts
                            await asyncio.to_thread(
                                intraday_alerts.on_tier_missing, today_iso, due,
                            )
                        except Exception:
                            logger.warning("intraday_alert_hook_failed", exc_info=True)
                    if acceptable and fresh:
                        captured.add(due)
                        captured = {key for key in captured if key.startswith(today_iso)}
                        attempts = {k: v for k, v in attempts.items() if k.startswith(today_iso)}
                        logger.info(
                            "intraday_snapshot_captured bucket=%s status=%s coverage=%s attempt=%s",
                            due, snapshot.get("status"), snapshot.get("coverage"), attempt_no,
                        )
                        # 紧急通知（spec P0-1 主力撤逃）：档位落库后检测
                        try:
                            import intraday_alerts
                            await asyncio.to_thread(
                                intraday_alerts.on_tier_captured,
                                today_iso,
                                due.split()[-1],
                            )
                        except Exception:
                            logger.warning("intraday_alert_hook_failed",
                                           exc_info=True)
                        # 资金动能衰减是独立前置层：11:00 的 +20.6 亿不会命中
                        # L1，不能放进 on_tier_captured 的 hit 早退之后。
                        try:
                            import fund_momentum
                            await asyncio.to_thread(
                                fund_momentum.on_tier_captured,
                                today_iso,
                                due.split()[-1],
                            )
                        except Exception:
                            logger.warning("fund_momentum_hook_failed",
                                           exc_info=True)
                    else:
                        last_failure_at = time.monotonic()
                        retry_delay = float(_INTRADAY_FAILURE_BACKOFF_SECONDS)
                        # 2026-12-18 进化审：仅因 tier_missing 拒收且 THS 正在熔断冷却时，
                        # 退避对齐到冷却结束或补采窗末，避免冷却期内每 25s 重拉全套东财板块。
                        if fresh and tier_missing and within_retry_window and due_at is not None and snapshot.get("status") == "ready":
                            try:
                                from ths_session import get_ths_health

                                health = get_ths_health()
                                if health.get("cooldown_active"):
                                    now_after = datetime.now().astimezone().replace(tzinfo=None)
                                    window_left = (
                                        (_INTRADAY_TIER_RETRY_WINDOW_MINUTES * 60)
                                        - (now_after - due_at).total_seconds()
                                    )
                                    retry_delay = max(
                                        retry_delay,
                                        min(float(health.get("cooldown_remaining_seconds") or 0), max(0.0, window_left) + 1.0),
                                    )
                            except Exception:
                                pass
                        next_retry_at = last_failure_at + retry_delay
                        logger.warning(
                            "intraday_snapshot_pending_or_unavailable bucket=%s status=%s fresh=%s detail=%s",
                            due, snapshot.get("status"), fresh, snapshot.get("detail"),
                        )
                        # 2026-12-08 进化审 Wave 1：消灭假健康——主动采集未达标/unavailable 记 failure，绝不记 success 清零连败
                        await asyncio.to_thread(
                            scheduler_health.record_failure,
                            "intraday_snapshot",
                            RuntimeError(
                                f"intraday_snapshot_unavailable bucket={due} status={snapshot.get('status')} "
                                f"fresh={fresh} detail={str(snapshot.get('detail') or '')[:120]}"
                            ),
                        )
                        due_capture_failed = True
                else:
                    captured.add(due)
                if not due_capture_failed:
                    await asyncio.to_thread(scheduler_health.record_success, "intraday_snapshot")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            last_failure_at = time.monotonic()
            next_retry_at = last_failure_at + _INTRADAY_FAILURE_BACKOFF_SECONDS
            logger.exception("intraday_snapshot_capture_failed")
            await asyncio.to_thread(scheduler_health.record_failure, "intraday_snapshot", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=_INTRADAY_SCHEDULER_TICK_SECONDS)
            for bg_task in (alert_retry_task, tgb_sync_task):
                if bg_task is not None and not bg_task.done():
                    bg_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await bg_task
            return
        except asyncio.TimeoutError:
            continue


def build_source_routing(direct_snapshot: dict) -> list[dict]:
    thsdk_installed = importlib.util.find_spec("thsdk") is not None
    thsdk_ready = thsdk_installed
    thsdk_status = "ready" if thsdk_installed else "standby"
    thsdk_label = "问财免登可用" if thsdk_installed else "未安装"
    thsdk_role = "enhancement" if thsdk_installed else "standby"
    thsdk_role_label = "盘中增强源" if thsdk_installed else "备用源"
    if thsdk_installed:
        try:
            # 2026-12-18 拍板：thsdk 2.0.3 拆分为免登问财 HTTP 主轨与鉴权 TCP 板块轨；
            # 仅问财主轨熔断时标记 unavailable，TCP 游客待登录单独提示、不连坐阻断。
            from ths_session import get_ths_health

            ths_health = get_ths_health()
            tcp_unready = bool(
                ths_health.get("tcp_cooldown_active")
                or ths_health.get("tcp_consecutive_failures", 0) > 0
            )
            if ths_health.get("cooldown_active"):
                thsdk_ready = False
                thsdk_status = "unavailable"
                rem = int(ths_health.get("cooldown_remaining_seconds") or 0)
                thsdk_label = f"问财免登熔断冷却中（剩余约{rem}s）"
            elif ths_health.get("consecutive_connect_failures", 0) > 0:
                thsdk_ready = False
                thsdk_status = "unavailable"
                thsdk_label = "问财免登异常待探针复测"
            elif ths_health.get("auth_mode") == "account":
                if ths_health.get("tcp_cooldown_active"):
                    thsdk_label = "问财免登可用（自有账号TCP冷却中）"
                elif tcp_unready:
                    thsdk_label = "问财免登可用（自有账号TCP待复测）"
                else:
                    thsdk_label = "自有账号可用"
            elif tcp_unready:
                thsdk_label = "问财免登可用（板块TCP待登录）"
        except Exception:
            thsdk_ready = False
            thsdk_status = "unavailable"
            thsdk_label = "健康状态读取失败"
    mx_ready = bool(os.getenv("MX_APIKEY", "").strip())
    eastmoney_ready = direct_snapshot.get("status") in ("ready", "partial", "degraded")
    return [
        {
            "key": "eastmoney",
            "name": "东方财富直连",
            "role": "primary_confirmation",
            "role_label": "主确认源",
            "status": direct_snapshot.get("status", "unavailable"),
            "status_label": direct_snapshot.get("status_label", "暂不可用"),
            "active": eastmoney_ready,
            "modules": ["板块当日/5日/10日资金", "板块价格与上涨家数", "CPO/PCB细分"],
        },
        {
            "key": "tushare",
            "name": "Tushare连续序列",
            "role": "primary_history",
            "role_label": "主序列源",
            "status": "ready",
            "status_label": "连续序列正常",
            "active": True,
            "modules": ["7日ETF份额", "个股大单", "历史行情与相对强弱"],
        },
        {
            "key": "thsdk",
            "name": "THSDK盘中增强",
            "role": thsdk_role,
            "role_label": thsdk_role_label,
            "status": thsdk_status,
            "status_label": thsdk_label,
            "active": thsdk_ready,
            "modules": ["竞价异动", "3秒Tick与五档", "个股大单复核", "同花顺板块成分"],
        },
        {
            "key": "mx_data",
            "name": "东方财富妙想",
            "role": "standby",
            "role_label": "解释备用源",
            "status": "ready" if mx_ready else "standby",
            "status_label": "API Key已配置" if mx_ready else "未配置API Key",
            "active": False,
            "modules": ["自然语言查询", "事件解释", "缺失字段人工复核"],
        },
    ]


# ---------------------------------------------------------------------------
# 盘中三池快照服务端自采（2026-09-28 复盘修复）
#
# 背景：market_limit_snapshots 此前纯懒采集——只有前端开页轮询
# limit-pools-bundle 才落档。9/25 服务全天宕机、9/28 无人开页，两日快照
# 零落档，1b 时间机器回放整日缺档。本调度器补服务端兜底：
#   - 盘中时段（与 should_record 同闸：9:15-11:30 / 13:00-15:10）每桶首 tick
#     查档，缺档才采——前端开着页时桶已在库，服务端零额外请求；
#   - 复用 get_market_limit_pool → record_snapshot 既有管线，与前端轮询
#     共享 50s TTL 缓存，不双倍打东财；
#   - 三池逐一采，单池失败不阻断（up 档写入失败时整桶视为未采，下轮重试）。
# ---------------------------------------------------------------------------

_LIMIT_POOL_SELF_CAPTURE_DIRECTIONS = ("up", "down", "broken")
_LIMIT_POOL_SELF_CAPTURE_TICK_SECONDS = 30
_LIMIT_POOL_SELF_CAPTURE_MAX_LAG_SECONDS = 150  # 桶龄>2.5分钟放弃补采（尾桶过期值）


def _limit_pool_self_capture_due(now: datetime, trading_day: bool) -> bool:
    """盘中时段闸门：交易日 + 9:15-11:30 / 13:00-15:10（对齐 should_record）。"""
    if not trading_day:
        return False
    hhmm = now.strftime("%H%M")
    return "0915" <= hhmm <= "1130" or "1300" <= hhmm <= "1510"


def _snapshot_bucket_has_up(trade_date_iso: str, bucket_key: str) -> bool:
    """当前桶是否已有 up 主档（前端在采/已采的判据）。"""
    from contextlib import closing

    from db import get_conn

    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT 1 FROM market_limit_snapshots "
            "WHERE trade_date=? AND bucket_ts=? AND direction='up' LIMIT 1",
            (trade_date_iso, bucket_key),
        ).fetchone()
    return row is not None


def _limit_snapshot_bucket_missing(now: datetime) -> bool:
    """当前 5 分钟桶缺档判定（去 IO 化拆分便于单测）。"""
    import limit_pool_snapshots

    trade_date_iso = now.strftime("%Y-%m-%d")
    bucket_key = limit_pool_snapshots.bucket_of(now)
    return not _snapshot_bucket_has_up(trade_date_iso, bucket_key)


def _fetch_limit_pool_for_self_capture(
    trade_date_iso: str, direction: str, limit: int = 200,
) -> dict:
    """三池拉取薄封装（复用 get_market_limit_pool 管线，单测 mock 点）。"""
    import tushare_client

    return tushare_client.get_market_limit_pool(
        date_iso=trade_date_iso, direction=direction, limit=limit,
    )


def _capture_limit_pool_snapshots_once() -> bool:
    """三池逐一采集一轮；返回当前桶 up 主档是否真实就绪。"""
    import limit_pool_snapshots

    now = datetime.now().astimezone()
    trade_date_iso = now.strftime("%Y-%m-%d")
    succeeded: list[str] = []
    for direction in _LIMIT_POOL_SELF_CAPTURE_DIRECTIONS:
        try:
            _fetch_limit_pool_for_self_capture(trade_date_iso, direction)
            succeeded.append(direction)
        except Exception:
            logger.exception(
                "limit_pool_self_capture_failed direction=%s date=%s",
                direction, trade_date_iso,
            )
    bucket = limit_pool_snapshots.bucket_of(now)
    if succeeded:
        logger.info(
            "limit_pool_self_capture_done date=%s bucket=%s directions=%s",
            trade_date_iso, bucket, ",".join(succeeded),
        )
    try:
        up_ready = _snapshot_bucket_has_up(trade_date_iso, bucket)
    except Exception:
        logger.warning("limit_pool_up_readiness_failed", exc_info=True)
        return False
    if up_ready:
        # 紧急通知（spec P0-2/P0-3）：up 主档落库成功后才检测。
        try:
            import intraday_alerts
            intraday_alerts.on_limit_pool_bucket(trade_date_iso, bucket)
        except Exception:
            logger.warning("intraday_alert_hook_failed", exc_info=True)
        # 接力失败/冲高回落预警（P0-5）：同样只在 up 主档就绪后检测；
        # 独立 try 隔离，预警异常不得阻断采集或资金告警。
        try:
            import reversal_warning
            reversal_warning.on_market_bucket(trade_date_iso, bucket)
        except Exception:
            logger.warning("reversal_warning_hook_failed", exc_info=True)
    return up_ready


async def run_limit_pool_self_capture_scheduler(stop_event: asyncio.Event) -> None:
    """盘中三池快照服务端兜底采集（主循环：每 30s tick 一次）。"""
    from limit_pool_snapshots import BUCKET_MINUTES as bucket_minutes, bucket_of

    holiday_checked_date = ""
    holiday_cached = False
    # 2026-12-08 复盘修复：同一 5 分钟桶内 30s 重试最多计 1 次 record_failure，
    # 防止单桶短暂抖动（<90s，下轮即自愈）触发 3 次假连败轰炸飞书；
    # 真正连续 3 个不同 5 分钟桶（15 分钟）采空仍稳定触发告警。
    failed_recorded_buckets: set[str] = set()
    while not stop_event.is_set():
        try:
            now = datetime.now().astimezone()
            today_iso = now.date().isoformat()
            if holiday_checked_date != today_iso:
                holiday_cached, authoritative = await asyncio.to_thread(_lookup_calendar_trading_day, now)
                if authoritative:
                    holiday_checked_date = today_iso
            if _limit_pool_self_capture_due(now, holiday_cached):
                current_bucket = bucket_of(now)
                bucket_age = (now.minute % bucket_minutes) * 60 + now.second
                missing = await asyncio.to_thread(_limit_snapshot_bucket_missing, now)
                capture_failed = False
                if missing and bucket_age <= _LIMIT_POOL_SELF_CAPTURE_MAX_LAG_SECONDS:
                    up_ready = await asyncio.to_thread(_capture_limit_pool_snapshots_once)
                    if not up_ready:
                        capture_failed = True
                elif not missing:
                    # 前端轮询可能已先落当前桶 up；即使服务端跳过自采，
                    # 也必须给告警 hook 一次检测机会。
                    try:
                        import intraday_alerts

                        await asyncio.to_thread(
                            intraday_alerts.on_limit_pool_bucket,
                            today_iso,
                            current_bucket,
                        )
                    except Exception:
                        logger.warning("intraday_alert_hook_failed", exc_info=True)
                    try:
                        import reversal_warning

                        await asyncio.to_thread(
                            reversal_warning.on_market_bucket,
                            today_iso,
                            current_bucket,
                        )
                    except Exception:
                        logger.warning("reversal_warning_hook_failed", exc_info=True)
                if capture_failed:
                    # 2026-12-08 进化审 Wave 1 + 同桶去重：每个 5 分钟桶仅计 1 次 failure
                    if current_bucket not in failed_recorded_buckets:
                        failed_recorded_buckets.add(current_bucket)
                        failed_recorded_buckets = {
                            b for b in failed_recorded_buckets if b.startswith(today_iso)
                        }
                        await asyncio.to_thread(
                            scheduler_health.record_failure,
                            "limit_pool_self_capture",
                            RuntimeError(f"limit_pool_self_capture_empty bucket={current_bucket}"),
                        )
                else:
                    failed_recorded_buckets.clear()
                    await asyncio.to_thread(
                        scheduler_health.record_success, "limit_pool_self_capture",
                    )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("limit_pool_self_capture_scheduler_failed")
            await asyncio.to_thread(scheduler_health.record_failure, "limit_pool_self_capture", exc)
        try:
            await asyncio.wait_for(
                stop_event.wait(), timeout=_LIMIT_POOL_SELF_CAPTURE_TICK_SECONDS,
            )
            return
        except asyncio.TimeoutError:
            continue


# ---- 节奏带 30 分钟锚（2026-10-14 联审定稿） ----
# 均匀 30 分钟 8 档，均在 V2 密网格上。首带 570→600（开盘 30 分钟含极端段）。
# 分歧记录：claude 提议 9:35/10:30/11:30/14:30 四大段锚（午后并 3 小时），
# pi-advisor 以用户原话「30 分钟大方向变化」为准用均匀 30 分锚。
_BAND_ANCHOR_MINUTES = (600, 630, 660, 690, 810, 840, 870, 900)
_BAND_ANCHOR_TRADING_MINUTES = {600: 30, 630: 60, 660: 90, 690: 120, 810: 150, 840: 180, 870: 210, 900: 240}


def _build_band_timeline(
    timeline: list[dict],
    mode: str,
    rows_by_key: dict[str, dict] | None = None,
    grid: tuple | None = None,
) -> list[dict]:
    """从密网格 timeline 聚合 30 分钟节奏带序列。

    每锚：camp_flows.window_flow_yi=覆盖的密窗口求和；
    state_label/CR3/贡献榜=锚点时刻现值（截面语义）；trading_minutes=锚点累计。
    legacy 模式本来就是 30 分钟窗口，直接返回原 timeline。

    2026-10-15 联审修复（pi-advisor + claude-partner 双确认）：
    ① 开盘锚独立成档——首锚 10:00 会把开盘 30 分钟整段吞进首带，UI 上
    9:30 段不可见；现 grid 首档（V2=9:30 / V1=9:35）单独成锚（开盘首采，
    基线为零口径），其余 30 分钟锯不变，各锚窗口互斥不重叠。
    ② rising/falling 与 window_flow_yi 同口径——原直接取锚点密档的差分
    （= 最后一个 10 分钟子窗口），与整带 30 分钟求和的资金流口径相悖，
    「整带走强、收尾 10 分钟回落」会显示反向信号；现改为锚点 payload 对
    带首锚 payload 做整带差分（_summarize_timeline_point），与 camp 求和
    望远镜求和一致。带首锚行缺失时窗口不完整：不计算差值（window_complete
    =False，cue 置空），与密网格缺口处理同约定。
    """
    if mode != _CHECKPOINT_MODE:
        return timeline

    dense_by_time: dict[str, dict] = {p["snapshot_at"]: p for p in timeline}
    date_prefix = timeline[0]["snapshot_at"][:11] if timeline else ""
    rows_by_key = rows_by_key or {}
    grid = grid or _INTRADAY_CHECKPOINT_MINUTES

    # 锚序列：开盘首档 + 30 分钟锯（去重防御：若未来网格首档与锯重叠）
    anchors = (grid[0], *(m for m in _BAND_ANCHOR_MINUTES if m > grid[0]))

    # 每锚覆盖的密网格分钟：开盘锚只含首档；其余 (prev_anchor, anchor]
    anchor_windows: dict[int, list[int]] = {}
    prev_anchor = anchors[0]
    anchor_windows[anchors[0]] = [anchors[0]]
    for anchor in anchors[1:]:
        anchor_windows[anchor] = [m for m in grid if prev_anchor < m <= anchor]
        prev_anchor = anchor

    def _row_payload(minute: int) -> dict | None:
        row = rows_by_key.get(f"{date_prefix}{minute // 60:02d}:{minute % 60:02d}")
        return row["payload"] if row else None

    band = []
    prev_anchor_key = None
    for index, anchor in enumerate(anchors):
        hhmm = f"{anchor // 60:02d}:{anchor % 60:02d}"
        anchor_key = f"{date_prefix}{hhmm}"
        anchor_point = dense_by_time.get(anchor_key)

        # 聚合 camp window_flow_yi
        camp_sums: dict[str, float] = {}
        for minute in anchor_windows[anchor]:
            key = f"{date_prefix}{minute // 60:02d}:{minute % 60:02d}"
            dp = dense_by_time.get(key)
            if not dp or dp.get("missing"):
                continue
            for cf in dp.get("camp_flows") or []:
                camp = str(cf.get("camp") or "")
                window = cf.get("window_flow_yi")
                if window is not None:
                    camp_sums[camp] = camp_sums.get(camp, 0.0) + float(window)

        missing = not anchor_point or anchor_point.get("missing")
        # 整带差分口径：开盘锚基线为零；其余锚 = 锚点 payload 对带首锚 payload 差分
        if missing:
            cues = {
                "cue_basis": "band_window", "rising": [], "falling": [],
                "rising_total": 0, "falling_total": 0,
                "state_changes": [], "state_changes_total": 0,
            }
            window_complete = False
        elif index == 0:
            cues = _summarize_timeline_point(_row_payload(anchor), None, baseline_zero=True)
            window_complete = True
        else:
            start_payload = _row_payload(anchors[index - 1])
            if start_payload is None:
                cues = {
                    "cue_basis": "band_window", "rising": [], "falling": [],
                    "rising_total": 0, "falling_total": 0,
                    "state_changes": [], "state_changes_total": 0,
                }
                window_complete = False
            else:
                cues = _summarize_timeline_point(_row_payload(anchor), start_payload)
                window_complete = True

        band.append({
            "snapshot_at": anchor_key,
            "planned_at": anchor_key,
            "captured_at": anchor_point.get("captured_at") if anchor_point else None,
            "point_kind": "band_anchor",
            "trading_minutes": (
                _BAND_ANCHOR_TRADING_MINUTES.get(anchor)
                or _checkpoint_trading_minutes(anchor_key)
            ),
            "compare_from": prev_anchor_key,
            "missing": missing,
            "gap_kind": anchor_point.get("gap_kind") if anchor_point else "gap",
            "market_state": anchor_point.get("market_state") if anchor_point else "missing",
            "market_state_label": anchor_point.get("market_state_label") if anchor_point else "未采集",
            "leader_camps": (anchor_point.get("leader_camps") or []) if anchor_point else [],
            "laggard_camps": (anchor_point.get("laggard_camps") or []) if anchor_point else [],
            "camp_flows": (
                [
                    {
                        **{k: v for k, v in cf.items() if k not in ("members", "subgroups")},
                        "window_flow_yi": round(camp_sums.get(str(cf.get("camp") or ""), 0.0), 2),
                    }
                    for cf in (anchor_point.get("camp_flows") or [])
                ]
                if anchor_point else []
            ),
            "tier_totals": anchor_point.get("tier_totals") if anchor_point else None,
            "tier_source": anchor_point.get("tier_source") if anchor_point else None,
            "window_complete": window_complete,
            "previous_snapshot_at": prev_anchor_key,
            "cue_basis": "band_window",
            "rising": cues.get("rising") or [],
            "falling": cues.get("falling") or [],
            "rising_total": cues.get("rising_total") or 0,
            "falling_total": cues.get("falling_total") or 0,
            "state_changes": cues.get("state_changes") or [],
            "state_changes_total": cues.get("state_changes_total") or 0,
        })
        if not missing:
            prev_anchor_key = anchor_key

    return band
