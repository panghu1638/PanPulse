# -*- coding: utf-8 -*-
"""盘中推票：涨停聚集板块内 涨幅>3% 且主力净流入 的未涨停跟风票。

推的是「强板块里的强资金票」：live 涨停池按认知行业聚合，涨停家数≥2 的
行业按家数取前 6 个板块；每板块一条 clist 请求拿成分按涨幅降序前 30
（2026-09-16 实测 fs=b:BKxxxx fid=f3 降序，f62 主力净额/f6 成交额同响应带回，
不需要全成分报价）；过滤后每板块按占盘优先（净额÷流通市值，绝对额次键）
取前 3、总量封顶 20（2026-09-17 拍板改序：原绝对净额排序天然利好大票）。
已涨停/炸板票直接用池成员判定剔除（池名单本来就在手里，零成本）。
信号与手动自选同一套（watchlist_monitor.compute_signals），盘口与近几日
资金流对最终候选逐只补齐（≤20 只，ThreadPool 并发）。

2026-09-16 拍板：板块确认两档——≥2 板无条件成线（强度档），1 板+板块同频
（涨幅≥1% 且主力净流入>0）提前成线（同频档，chips 亮标、排序恒后）；主力
净额>0、/watch 独立区块（不进自选表不占 60 只上限）、炸板票剔除、60 秒一轮；
9:30 开盘即跑（竞价一字板即刻计入聚集，迟确认一分钟都是成本）。

2026-09-17 拍板两件随轮附带（零额外上游请求）：
- env 环境条：live 池聚合的涨停/炸板/最高板/情绪门（池≥40 或高度≥4），
  推送跟风票可信度的市场级滤网——退潮日候选全是坑；
- sectors_gone 板块断线尾标：上轮成线本轮掉出 → 断板/失同频判因保留 30
  分钟（与个股「刚离场」对称：线断了，跟风票逻辑整个失效）。
"""
from __future__ import annotations

import importlib.util
import logging
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timedelta

import emhttp
import push_rank
import watchlist_monitor as wm

logger = logging.getLogger(__name__)

PUSH_SCAN_TTL = 60.0     # 扫描节奏（秒）
SECTOR_MIN_LIMITS = 2    # 涨停家数 ≥2 无条件成板块
RESONANCE_PCT_MIN = 1.0  # 1板+同频：板块涨幅 ≥1%
RESONANCE_FUND_MIN = 0.0 # 1板+同频：板块主力净流入 >0
TOP_SECTORS = 6          # 按涨停家数取前 6 板块（2板档恒排 1板同频档前）
PCT_MIN = 3.0            # 涨幅 > 3%
MAIN_NET_MIN = 0.0       # 主力净额 > 0
AMOUNT_MIN = 2e8         # 成交额 ≥ 2 亿（防小票虚火）
PER_SECTOR_CAP = 3       # 每板块按主力净额前 3
TOTAL_CAP = 20           # 总量封顶
PUSH_START_MINUTE = 9 * 60 + 30   # 9:30 开盘即跑：竞价一字板即刻计入聚集
EARLY_REASON = "早盘 9:30 起跑"
ENRICH_DEADLINE_SECONDS = 8.0      # 候选富化硬上限：超时弃等，缺列降级不挡整表
GATE_POOL_MIN = 40                 # 情绪门（与盘中情绪面板同口径）：涨停池 ≥40
GATE_STREAK_MIN = 4                # 情绪门：或最高板 ≥4

# 认知行业名 → 东财板块名别名：认知改名/概念命名造成，失配即整条涨停线被
# 静默丢弃（9/16 审查实锤）。新失配有哨兵日志，见 _build_push 的 miss 告警。
_SECTOR_BOARD_ALIASES = {
    "化工制品": "化学制品",  # 认知改名（化学制品→化工制品）的逆向映射
    "CPO": "CPO概念",
    # 2026-09-18 二轮复核（东财板块宇宙实时核验）：板块原名是「PCB」(BK0877)
    # 无「PCB概念」，301630 的认知身份此前静默失配；「光模块」(603330) 宇宙
    # 无此名也无近义板（光通信/光模块均不在池），且 8/25 拍板不并通信设备
    # ——维持失配走 miss 哨兵日志，勿为单票硬配错板块
    "PCB概念": "PCB",
    # 2026-09-30 断供兜底期补（用户实报四线失配）：东财正常日直查池名先命中
    # （房地产开发Ⅱ 剥后缀即同名），别名只在东财池失配→同花顺兜底档时生效
    # ——同花顺 881 用缩名/别名。出版同花顺无细分：pct 用文化传媒近似（粗），
    # 成分链走 concept_board_map BK1218 真档（不粗）。
    "房地产开发": "房地产",
    "饮料乳品": "饮料制造",
    "种植业": "种植业与林业",
    "出版": "文化传媒",
    "航运港口": "港口航运",
    "塑料": "塑料制品",
}

# 板块失配监控（2026-09-17 审查整改）：会话级记录首次失配，日志+payload告警
_sector_mismatches: dict[str, dict] = {}  # 认知名 → {"first_seen_iso","limit_count","day"}
_MISMATCH_ALERT_THRESHOLD = 2  # 涨停家数 ≥2 的失配板块才告警（1板可能是个股逻辑）

_push_cache: dict = {"at": 0.0, "payload": None}
_push_lock = threading.Lock()
_build_lock = threading.Lock()  # singleflight：并发扫描只放一个构建者
# 推送票消失尾标：上一轮在榜、本轮不在 → 判因保留30分钟（防跟丢：刚才那票去哪了）
_last_push_rows: dict[str, dict] | None = None  # code → {"name","sector"}；None=首轮无基线
_gone_rows: dict[str, dict] = {}                # code → {"name","sector","reason","at_mono","at_iso"}
_GONE_TTL_SECONDS = 1800.0
# None = 尚无基线（首轮全员不打「新」标，避免开屏满屏新）
_last_push_keys: set[str] | None = None
_last_sector_keys: set[str] | None = None
# 会话日（ISO）：跨日即复位全部在榜基线——昨尾盘在榜不构成今晨
# 「刚离场 / 新上榜」基线（同频档成线时刻、f62 样本同款跨日语义）
_push_session_day: str = ""
# 同频档首确认时刻（板块 → (ISO日, "HH:MM")）：跨日自动作废重记
_resonance_first_seen: dict[str, tuple[str, str]] = {}
# 板块断线尾标（2026-09-17）：上轮成线本轮掉出 → 判因保留 30 分钟，回线即撤。
# 基线存 entries 而非裸 keys：判因要看它此前是几板/是否同频档
_last_sector_entries: dict[str, dict] | None = None  # 板块 → {"limit_count","resonance"}；None=首轮
_sector_gone_rows: dict[str, dict] = {}              # 板块 → {"limit_count","reason","at_mono","at_iso"}
_SECTOR_GONE_TTL_SECONDS = 1800.0
# 个股入榜时刻（2026-09-17 拍板，同日二次拍板改口径）：code → 当日首次入榜
# "HH:MM"。**以当天第一次上榜为准、不回榜重记**——在榜越久没涨停毕业越说明
# 不具备涨停条件，是谨慎信号（早盘首批=第一梯队，长驻未封=滞涨警惕）；
# 涨停毕业离榜再回封也保留首见时刻。跨日复位；重启后首轮从台账水化当日
# 已有首见（2026-09-17 深夜实锤：盘后重建把全员 since 重打为重建时刻），
# 台账缺行才记当下（见 _hydrate_first_seen）
_push_first_seen: dict[str, str] = {}
# 接力判词（2026-09-17 第二批）：昨日涨停行业集合，日缓存一次（失败不锚定，
# 下一轮重试）——今日成线板块多少是昨日就有涨停的（续），判今天是接力日还是切换日
_prev_boards_cache: dict = {"day": "", "prev_date": "", "boards": None}
# 毕业率自审计（2026-09-17 第二批）：离场票首次判因计数（涨停=毕业，其余=普通
# 离场），day-scope sets 防回榜再离场重复计数；会话累计（重启归零，诚实标注）
_exit_stats: dict = {"day": "", "graduated": set(), "exited": set()}

_MEMBER_FIELDS = "f2,f3,f6,f10,f11,f12,f14,f15,f21,f62,f184"


def _resonance_since(sector: str, now: datetime) -> str:
    """同频档成线时刻＝本交易日首次满足同频条件的时刻（会话记忆，重启重记）。"""
    today = now.date().isoformat()
    entry = _resonance_first_seen.get(sector)
    if entry and entry[0] == today:
        return entry[1]
    stamp = now.strftime("%H:%M")
    _resonance_first_seen[sector] = (today, stamp)
    return stamp


def _lookup_board(index: dict, cognitive_name: str) -> dict | None:
    """认知行业名 → 板块索引条目（先原名，再别名表）。"""
    entry = index.get(cognitive_name)
    if entry is not None:
        return entry
    alias = _SECTOR_BOARD_ALIASES.get(cognitive_name)
    return index.get(alias) if alias else None


# 认知行业名（东财系）→ 同花顺行业名：两套行业分类的跨体系异名专用表。
# 与 _SECTOR_BOARD_ALIASES（→东财板块池名）语义分离，勿混用。miss 哨兵
# 日志（ths_industry_miss）积累新案例后在此补录——地面兵装为 2026-10-19
# 断供日实锤首例（同花顺 90 行业无此名，最近义为军工装备）。
_THS_INDUSTRY_ALIASES = {
    "地面兵装": "军工装备",
}


class _ThsIndustryMiss(RuntimeError):
    """认知行业名在同花顺 90 行业里三层匹配后仍未命中（miss 哨兵，不硬配）。"""


def _ths_industry_index() -> dict[str, str]:
    """同花顺 90 行业清单 {行业名: URFI 代码}，进程缓存 8h（周级慢变量）。

    thsdk 未装/游客失效返回 {}（不炸——本层只是第三兜底，失败落线级中断）。"""
    import tushare_client as tc

    cache_key = "ths-industry-index"
    cached = tc._cache_get(cache_key)
    if cached is not None:
        return cached
    if importlib.util.find_spec("thsdk") is None:
        return {}
    from ths_session import ths_query

    data = ths_query("ths_industry")
    if not isinstance(data, list):
        # 2026-12-18 进化审：短负缓存（60s）防东财熔断期缺 BK 板块反复重打 ths_industry
        tc._cache_set(cache_key, {}, ttl=60)
        return {}
    index = {
        str(row.get("名称") or "").strip(): str(row.get("代码") or "").strip()
        for row in data if row.get("代码") and row.get("名称")
    }
    tc._cache_set(cache_key, index, ttl=8 * 3600 if index else 60)
    return index


def _normalize_industry_name(name: str) -> str:
    """剥认知行业分级后缀（Ⅱ/Ⅲ/Ⅰ）与空白——房地产开发Ⅱ → 房地产开发。"""
    out = (name or "").strip()
    for suffix in ("Ⅱ", "Ⅲ", "Ⅰ"):
        while out.endswith(suffix):
            out = out[: -len(suffix)].strip()
    return out


def _match_ths_industry(cognitive_name: str, index: dict[str, str]) -> str:
    """认知行业名 → URFI 代码三层匹配：

    ①精确同名 → ②_SECTOR_BOARD_ALIASES 别名后精确 → ③双向子串模糊
    （剥Ⅱ/Ⅲ后 A⊆B 或 B⊆A，且全库唯一命中才采用）。多命中/零命中抛
    _ThsIndustryMiss——宁缺勿错（硬配错板块比缺数据危害大，PCB 先例）。"""
    if not cognitive_name or not index:
        raise _ThsIndustryMiss(f"空名或空清单: {cognitive_name!r}")
    if cognitive_name in index:
        return index[cognitive_name]

    alias = _THS_INDUSTRY_ALIASES.get(cognitive_name) or _SECTOR_BOARD_ALIASES.get(cognitive_name)
    if alias and alias in index:
        return index[alias]

    target = _normalize_industry_name(cognitive_name)
    if not target:
        raise _ThsIndustryMiss(f"归一后为空: {cognitive_name!r}")
    hits = {
        code for name, code in index.items()
        if _normalize_industry_name(name) == target
    }
    if len(hits) == 1:
        return hits.pop()
    sub_hits = {
        code for name, code in index.items()
        if target in _normalize_industry_name(name) or _normalize_industry_name(name) in target
    }
    if len(sub_hits) == 1:
        return sub_hits.pop()
    raise _ThsIndustryMiss(
        f"三层未命中(精确={cognitive_name in index}, 别名={bool(alias)}, "
        f"子串命中={len(sub_hits)}): {cognitive_name!r}"
    )


def _board_top_gainers_thsdk(sector_name: str) -> list[dict]:
    """第三兜底：同花顺行业成分 + 腾讯行情（对齐 fallback 输出形状）。

    链路：认知行业名 → 三层匹配 URFI 代码 → block_constituents 成分
    （USHA600519 剥前 4 位）→ 腾讯批量行情 f3 降序前 30。f62/f184 腾讯
    无——主力列降级语义与第二兜底一致（前端隐藏主力列）。"""
    index = _ths_industry_index()
    code = _match_ths_industry(sector_name, index)
    from ths_session import ths_query

    data = ths_query("block_constituents", code)
    if not isinstance(data, list) or not data:
        raise RuntimeError(f"THS成分空: {code}")
    codes = [
        str(row.get("代码") or "")[4:10]
        for row in data
        if len(str(row.get("代码") or "")) >= 10
    ][:60]
    if not codes:
        raise RuntimeError(f"THS成分代码空: {code}")
    quotes = wm._batch_quotes_tencent(codes)
    members = [
        {"f12": q["f12"], "f14": q["f14"], "f2": q["f2"], "f3": q["f3"],
         "f6": q["f6"], "f10": q["f10"], "f15": q["f15"], "f21": q["f21"],
         "f62": None, "f184": None, "f11": None,
         "quote_source": "ths_industry+tencent"}
        for q in quotes.values()
    ]
    members.sort(key=lambda m: -(m["f3"] if isinstance(m["f3"], (int, float)) else -99))
    return members[:30]


def _board_top_gainers_fallback(sector_name: str) -> list[dict]:
    """东财成分断供兜底（2026-09-30 第5线）：成分日档 + 腾讯批量行情。

    链路：板块名 → concept_board_map.json（BK）→ board_constituents_archive
    ≤今日最近档（周级慢变量）→ 腾讯批量行情按涨幅排序前 30（对齐东财
    fid=f3 降序语义）。f62/f184 腾讯无——主力净流入筛选降级为按涨幅+量比
    排序，票面 main_net=None 前端不显示主力列。无档/无映射抛异常由调用方
    按线级中断处理（与东财失败同语义）。"""
    import json as _json
    from contextlib import closing

    with closing(wm.get_conn()) as conn:
        # 1) 名字→BK：concept_overlay 文件存档（断供日由 bkzj 兜底维护）；
        #    认知名直查失败走别名表（种植业→种植业与林业同款，2026-09-30）
        import concept_overlay
        board_code = concept_overlay.get_concept_board_code(sector_name, "")
        if not board_code:
            alias = _SECTOR_BOARD_ALIASES.get(sector_name)
            if alias:
                board_code = concept_overlay.get_concept_board_code(alias, "")
        if not board_code:
            # 2026-10-19 第三兜底（用户点菜）：concept_board_map 以概念 BK 为主，
            # 行业名（地面兵装等）天然不在图里 → thsdk 同花顺行业成分兜底。
            # 名字不统一治理：三层匹配（精确→别名→剥Ⅱ/Ⅲ模糊），miss 走哨兵
            # 日志不硬配（与 PCB 案例同纪律）。
            try:
                members = _board_top_gainers_thsdk(sector_name)
                logger.warning("push_members_ths_industry_fallback sector=%s", sector_name)
                return members
            except _ThsIndustryMiss as miss:
                logger.warning("ths_industry_miss sector=%s detail=%s", sector_name, miss)
            except Exception:
                logger.warning("push_members_ths_industry_failed sector=%s", sector_name, exc_info=True)
            raise RuntimeError(f"兜底映射无BK: {sector_name}")
        row = conn.execute(
            "SELECT codes_json FROM board_constituents_archive "
            "WHERE board_code=? ORDER BY trade_date DESC LIMIT 1",
            (board_code,),
        ).fetchone()
    if row is None:
        raise RuntimeError(f"兜底成分无档: {sector_name}({board_code})")
    codes = [c for c in _json.loads(row["codes_json"] or "[]") if len(str(c)) == 6][:60]
    if not codes:
        raise RuntimeError(f"兜底成分空: {sector_name}")
    # 2) 腾讯批量行情（watchlist_monitor 已有，60/批）
    quotes = wm._batch_quotes_tencent(codes)
    members = [
        {"f12": q["f12"], "f14": q["f14"], "f2": q["f2"], "f3": q["f3"],
         "f6": q["f6"], "f10": q["f10"], "f15": q["f15"], "f21": q["f21"],
         "f62": None, "f184": None, "f11": None,
         "quote_source": "ths_archive+tencent"}
        for q in quotes.values()
    ]
    members.sort(key=lambda m: -(m["f3"] if isinstance(m["f3"], (int, float)) else -99))
    return members[:30]


def _is_resonant(entry: dict) -> bool:
    """1板+同频：板块自身同向走强（涨幅≥1% 且主力净流入为正）。

    单板常见个股逻辑（重组/消息），板块同频是「线」的最低旁证——先于第2板
    确认，代价是确认强度弱一档（chips 亮「同频」标，排序恒在 2板档之后）。"""
    pct = entry.get("pct")
    fund = entry.get("fund_yi")
    return (
        pct is not None and pct >= RESONANCE_PCT_MIN
        and fund is not None and fund > RESONANCE_FUND_MIN
    )


def _limit_sectors() -> tuple[dict[str, int], set[str], set[str], dict[str, str], int]:
    """live 涨停池按认知行业聚合 → (行业→涨停家数, 涨停代码集, 炸板代码集,
    行业→第2板首封时刻, 最高连板数)。

    池行的 industry 已是 cognitive_industry 归一名（剥Ⅱ/Ⅲ+归并+覆盖表），
    聚合零额外成本；第2板首封时刻＝强度档的成线时刻（可回溯，精确）；
    最高板随池遍历顺手取 max（env 环境条用，不另拉数据）。"""
    import tushare_client as tc

    counts: Counter[str] = Counter()
    up_codes: set[str] = set()
    first_times: dict[str, list[str]] = {}
    max_streak = 0
    for stock in tc.get_market_limit_pool(direction="up", limit=1000).get("stocks") or []:
        code = str(stock.get("symbol") or "")
        industry = str(stock.get("industry") or "")
        if not code or not industry:
            continue
        counts[industry] += 1
        up_codes.add(code)
        streak = stock.get("streak")
        if isinstance(streak, (int, float)) and streak > max_streak:
            max_streak = int(streak)
        seal_time = stock.get("first_limit_time")
        if seal_time:
            first_times.setdefault(industry, []).append(str(seal_time))
    broken_codes = {
        str(stock.get("symbol") or "")
        for stock in tc.get_market_limit_pool(direction="broken", limit=1000).get("stocks") or []
    }
    second_times = {
        industry: sorted(times)[1]
        for industry, times in first_times.items()
        if len(times) >= 2
    }
    return dict(counts), up_codes, broken_codes, second_times, max_streak


def _board_top_gainers(board_code: str) -> list[dict]:
    """板块成分按涨幅降序前 30：一条请求，f62 主力净额同响应带回。"""
    payload = emhttp.get_json(
        "https://push2delay.eastmoney.com/api/qt/clist/get",
        params={
            "pn": "1", "pz": "30", "po": "1", "np": "1",
            "fltt": "2", "invt": "2", "fid": "f3",
            "fs": f"b:{board_code}", "fields": _MEMBER_FIELDS,
        },
        timeout=10,
        retries=1,
    )
    diff = (payload.get("data") or {}).get("diff")
    if isinstance(diff, list):
        return [row for row in diff if isinstance(row, dict)]
    return []


def _pick_from_members(
    members: list[dict],
    sector: str,
    exclude_codes: set[str],
) -> list[dict]:
    picked: list[dict] = []
    for member in members:
        code = str(member.get("f12") or "")
        name = str(member.get("f14") or "")
        if not code:
            continue
        pct = wm._f(member.get("f3"))
        main_net = wm._f(member.get("f62"))
        amount = wm._f(member.get("f6"))
        # 腾讯兜底档（f62=None，2026-09-30 断供）：主力净流入筛降级为
        # 「涨幅门槛照拦 + 量比>1.2 活跃旁证」，票面标 members_source 供前端
        # 隐藏主力列——东财恢复自动回原口径
        is_fallback_member = member.get("quote_source") == "ths_archive+tencent"
        if pct is None or pct <= PCT_MIN:
            continue
        if not is_fallback_member and (main_net is None or main_net <= MAIN_NET_MIN):
            continue
        if is_fallback_member:
            vr = wm._f(member.get("f10"))
            if vr is None or vr < 1.2:
                continue
        if amount is None or amount < AMOUNT_MIN:
            continue
        if "ST" in name.upper():
            continue
        if code.startswith(wm._BJ_CODE_PREFIXES):  # 北交所：与自选添加同口径（monitor 单源）
            continue
        if code.startswith("688"):  # 科创板：2026-10-20 用户拍板剔出涨停跟风推送（20cm 票性与跟风逻辑不匹配）
            continue
        if code in exclude_codes:  # 已涨停 / 炸板票：池成员判定，零成本
            continue
        picked.append({
            "code": code,
            "name": name,
            "price": wm._f(member.get("f2")),
            "pct_chg": pct,
            "high": wm._f(member.get("f15")),
            "amount": amount,
            "volume_ratio": wm._f(member.get("f10")),
            "speed_5m": wm._f(member.get("f11")),
            "main_net": main_net,
            "main_net_pct": wm._f(member.get("f184")),
            "float_mv": wm._f(member.get("f21")),
            "net_to_float_pct": wm.compute_net_strength(main_net, wm._f(member.get("f21"))),
            "sector": sector,
            "members_source": "ths_archive+tencent" if is_fallback_member else "eastmoney",
        })
    picked.sort(key=lambda row: (
        # 占盘优先（2026-09-17 拍板）：筹码锁定深度定跟风票质地，绝对额天然
        # 利好大票（潍柴2.4亿=占盘0.18% 排不过 均胜0.93亿=0.35%）；占盘缺失
        # （无流通市值）沉底，绝对额作次键
        -(row["net_to_float_pct"] if row["net_to_float_pct"] is not None else float("-inf")),
        -(row["main_net"] or 0.0),
    ))
    return picked


def _enrich_candidate(row: dict, is_trading_day: bool) -> None:
    """补盘口（委比/涨跌停价/均价）与近几日资金流，就地写回；失败静默降级。

    盘口走短超时（4s）：东财抽风时宁缺盘口列，不拖整表（P1 审查整改）。
    迷你柱补今日实时柱（=f62），与自选表 6 柱口径一致（P2 审查整改）。"""
    try:
        book = wm.fetch_order_book(row["code"], timeout=4.0)
    except Exception:
        book = None
    if book:
        price = row.get("price")
        avg_price = book.get("avg_price")
        row.update({
            "inner": book.get("inner"),
            "outer": book.get("outer"),
            "bid_vol": book.get("bid_vol"),
            "ask_vol": book.get("ask_vol"),
            "commit_ratio": wm.compute_commit_ratio(book.get("bid_vol"), book.get("ask_vol")),
            "limit_up": book.get("limit_up"),
            "limit_down": book.get("limit_down"),
            "seal_amount": book.get("seal_amount"),
            "avg_price": avg_price,
            "avg_dev_pct": round((price / avg_price - 1) * 100, 2) if price and avg_price else None,
        })
    try:
        flows = wm.flow_history(row["code"])
        now = datetime.now().astimezone()
        today_iso = now.date().isoformat()
        today_compact = today_iso.replace("-", "")
        completed = [f for f in flows if str(f["date"]).replace("-", "") < today_compact]
        recent = completed[-5:]
        row["flow_days"] = [{"date": f["date"], "main_net": f["main_net"]} for f in recent]
        row["flow_5d_total"] = sum(f["main_net"] for f in recent) if recent else None
        # 今日实时柱：仅交易日追加，与自选表同款（避免非交易日重复昨日柱）
        if is_trading_day and row.get("main_net") is not None:
            row["flow_days"].append({"date": today_iso, "main_net": row["main_net"]})
    except Exception:
        logger.debug("push_flow_failed code=%s", row["code"], exc_info=True)


def _build_push(now: datetime) -> dict:
    global _last_push_keys, _last_sector_keys, _last_push_rows, _gone_rows
    global _push_session_day, _last_sector_entries, _sector_gone_rows, _push_first_seen
    today_iso = now.date().isoformat()
    # 会话跨日复位：昨日 15:00 在榜票不得在今晨 9:30 首轮全数挂「刚离场」
    # （判因还会拿今日开盘价对照昨日涨幅，语义全错）；首轮照旧无基线
    day_rolled = False
    with _push_lock:
        if _push_session_day != today_iso:
            _push_session_day = today_iso
            _last_push_rows = None
            _gone_rows.clear()
            _last_push_keys = None
            _last_sector_keys = None
            _last_sector_entries = None
            _sector_gone_rows.clear()
            _push_first_seen.clear()
            day_rolled = True
    if day_rolled:
        # 重启/跨日首轮：入榜时刻从当日台账水化——盘后重启触发的重建不得把
        # 全体在榜票 since 重打为重建时刻（2026-09-17 23:28 满屏「刚入榜」
        # 实锤）。is_new 基线不水化，重启首轮仍无基线（不打「新」标）
        _hydrate_first_seen(today_iso)
    payload: dict = {
        "today": today_iso,
        "generated_at": now.isoformat(timespec="seconds"),
        "is_trading_day": True,
        "in_session": True,
        "sectors": [],
        "stocks": [],
    }
    minute = now.hour * 60 + now.minute
    if minute < PUSH_START_MINUTE:
        payload["reason"] = EARLY_REASON
        return payload

    try:
        counts, up_codes, broken_codes, second_times, max_streak = _limit_sectors()
    except Exception:
        logger.exception("push_limit_pool_failed")
        payload["reason"] = "涨停池暂不可用"
        return payload
    exclude_codes = up_codes | broken_codes

    # env 环境条（2026-09-17）：池聚合顺手带出，跟风票可信度的市场级滤网。
    # broken_rate_pct 用百分数命名与盘中桶快照的 0~1 小数口径显式区分
    up_total = len(up_codes)
    broken_total = len(broken_codes)
    payload["env"] = {
        "up_total": up_total,
        "broken_total": broken_total,
        "broken_rate_pct": (
            round(broken_total / (up_total + broken_total) * 100, 1)
            if up_total + broken_total > 0 else None
        ),
        "highest_board": max_streak,
        "gate_ok": up_total >= GATE_POOL_MIN or max_streak >= GATE_STREAK_MIN,
    }

    try:
        index = wm.board_index()
    except Exception:
        # 板块索引是本模块的共享宇宙源；它失败时不能继续判断失配/断线/离场，
        # 更不能把异常放大成 /push 500。返回降级 payload，下一轮再重试。
        logger.exception("push_board_index_failed")
        payload["reason"] = "板块索引暂不可用"
        return payload
    # 哨兵：池行业名（含别名）仍失配的板块会被整线跳过——日志可发现，不再无声
    # 2026-09-17 审查整改：记录首次失配（会话级），≥2板的失配进payload告警
    misses = [name for name in counts if _lookup_board(index, name) is None]
    if misses:
        logger.warning(
            "push_sector_index_miss names=%s（整线被跳过，确认后补 _SECTOR_BOARD_ALIASES）",
            sorted(misses),
        )
        # 记录失配：首次见到时记录，跨日重记（判定口径同会话跨日复位）
        global _sector_mismatches
        for name in misses:
            limit_count = counts[name]
            if name not in _sector_mismatches or _sector_mismatches[name].get("day") != today_iso:
                _sector_mismatches[name] = {
                    "first_seen_iso": now.isoformat(timespec="seconds"),
                    "limit_count": limit_count,
                    "day": today_iso,
                }
            else:
                # 同日内更新涨停家数（取最大值，防止盘中回落导致涨停数缩水）
                _sector_mismatches[name]["limit_count"] = max(
                    _sector_mismatches[name]["limit_count"], limit_count
                )
    qualified: list[tuple[str, int, bool]] = []  # (板块名, 涨停家数, 是否同频档)
    for name, count in counts.items():
        entry = _lookup_board(index, name)
        if entry is None:
            continue
        if count >= SECTOR_MIN_LIMITS:
            qualified.append((name, count, False))
        elif count == 1 and _is_resonant(entry):
            qualified.append((name, count, True))
    # 排序：涨停家数降序（2板档恒在前），同家数按板块涨幅降序
    qualified.sort(key=lambda item: (-item[1], -(_lookup_board(index, item[0]) or {}).get("pct", -99.0)))
    # 2026-09-18 二轮 P2-1：上一轮的成线板块只要本轮仍达标，跌出前 6 也
    # 继续跟线（尾部补位，不占前 6 名额）——此前掉出前 6 即判「断板」，整线
    # 票被兜底「离圈」且 exited 当日不可逆地计入毕业率分母，而判因只看上一
    # 轮家数、从不看本轮家数。仍达标=涨停家数 ≥2 或（1 板且同频）。
    with _push_lock:
        prev_line_names = set(_last_sector_entries or {})
    sectors = qualified[:TOP_SECTORS]
    sectors.extend(item for item in qualified[TOP_SECTORS:] if item[0] in prev_line_names)
    # 板块基线对比：is_new（新股）+ 刚断线尾标（与个股 gone 对称），一轮锁内完成
    current_entries = {
        name: {"limit_count": count, "resonance": resonance}
        for name, count, resonance in sectors
    }
    now_mono = time.monotonic()
    with _push_lock:
        prev_entries = _last_sector_entries
        sector_is_new = {
            name: _last_sector_keys is not None and name not in _last_sector_keys
            for name, _count, _resonance in sectors
        }
        _last_sector_entries = current_entries
        for name in current_entries:
            _sector_gone_rows.pop(name, None)  # 回线即撤尾标
        gone_cutoff = now_mono - _SECTOR_GONE_TTL_SECONDS
        _sector_gone_rows = {
            n: e for n, e in _sector_gone_rows.items() if e["at_mono"] > gone_cutoff
        }
        if prev_entries:
            for name, prev in prev_entries.items():
                if name in current_entries:
                    continue
                # 判因看「本轮」家数（2026-09-18 二轮）：家数/同频仍在只是
                # 排名跌出的边缘轮（carry 未覆盖到）不算断线
                cur_count = int(counts.get(name, 0))
                if prev.get("limit_count", 0) >= 2:
                    if cur_count >= 2:
                        continue
                    reason = "断板"
                else:
                    if cur_count >= 1 and _is_resonant(_lookup_board(index, name) or {}):
                        continue
                    reason = "失同频"
                _sector_gone_rows[name] = {
                    **prev, "reason": reason,
                    "at_mono": now_mono, "at_iso": now.isoformat(timespec="seconds"),
                }
    payload["sectors_gone"] = sorted(
        (
            {"name": n, "reason": e["reason"], "limit_count": e.get("limit_count"), "at": e["at_iso"]}
            for n, e in _sector_gone_rows.items()
        ),
        key=lambda item: item["at"], reverse=True,
    )[:6]
    payload["sectors"] = [
        {
            "name": name,
            "limit_count": count,
            "pct": (_lookup_board(index, name) or {}).get("pct"),
            "resonance": resonance,
            # 成线时刻：强度档=第2板首封（精确可回溯）；同频档=首次确认时刻（会话记忆）
            "since": (second_times.get(name) if not resonance else _resonance_since(name, now)),
            "is_new": sector_is_new[name],
        }
        for name, count, resonance in sectors
    ]
    # 预热队列：1板未同频（差一脚）的板块按板块涨幅排前 5——只展示候选，不推送
    warmup = []
    for name, count in counts.items():
        if count != 1:
            continue
        entry = _lookup_board(index, name)
        if entry is None or _is_resonant(entry):
            continue
        warmup.append({"name": name, "pct": entry.get("pct")})
    warmup.sort(key=lambda item: -(item["pct"] if item["pct"] is not None else -99.0))
    payload["warmup"] = warmup[:5]

    candidates: list[dict] = []
    board_flow_map = wm.board_fund_window_map()
    # 2026-09-18 二轮 P2-2：单个板块成分请求失败/空 → 该线票本轮「数据
    # 中断」，不判离圈、不进 exited（此前与掉榜同路径兜底「离圈」，exited
    # 当日不可逆）。只保护上一轮成线的板块；新线本轮无票可失不标记。
    interrupted_sectors: set[str] = set()
    for sector, limit_count, _resonance in sectors:
        entry = _lookup_board(index, sector) or {}
        try:
            members = _board_top_gainers(entry.get("code") or "")
        except Exception:
            # 东财成分挂 → 成分日档+腾讯兜底（2026-09-30）；再挂才按线级中断
            try:
                members = _board_top_gainers_fallback(sector)
                logger.warning("push_members_ths_fallback sector=%s", sector)
            except Exception:
                logger.warning("push_board_members_failed sector=%s", sector, exc_info=True)
                members = []
        if not members:
            if sector in prev_line_names:
                interrupted_sectors.add(sector)
            continue
        sector_pct = entry.get("pct")
        for row in _pick_from_members(members, sector, exclude_codes)[:PER_SECTOR_CAP]:
            row["sector_limit_count"] = limit_count
            row["industry"] = sector          # 前端板块名列读 industry（P0-2：此前恒 "--"）
            row["board_pct"] = sector_pct
            row["excess"] = (
                round(row["pct_chg"] - sector_pct, 2)
                if row["pct_chg"] is not None and sector_pct is not None
                else None
            )
            # 板块资金窗（2026-09-17 第二批）：成线板块大概率是盘中节奏动态成员
            board_flow = board_flow_map.get(sector)
            if board_flow:
                row["board_flow_window_yi"] = board_flow["window_flow_yi"]
            candidates.append(row)
    candidates = candidates[:TOTAL_CAP]
    for row in candidates:
        row.update(wm.record_f62(row["code"], row.get("main_net"), today_iso))

    # 消失尾标：上轮在榜本轮不在的票判因（涨停/炸板直接用池成员判定，
    # 其余拉一次小批量行情分跌回/资金出，兜底「离圈」）
    current_codes = {row["code"] for row in candidates}
    now_hhmm = now.strftime("%H:%M")
    with _push_lock:
        prev_rows = _last_push_rows
        # sector 记 industry（候选行的板块名在 industry 字段，此前记 row.get("sector")
        # 恒空串——板块中断判定与离圈尾标的板块归属都依赖它）
        _last_push_rows = {
            row["code"]: {"name": row["name"], "sector": row.get("industry") or ""}
            for row in candidates
        }
        for code in current_codes:
            _gone_rows.pop(code, None)  # 回榜即撤尾标
        # 入榜时刻：当日首见即记、不回榜重记（2026-09-17 二次拍板）——长驻
        # 在榜未毕业本身就是谨慎信号，洗掉首见时刻会把这条信息抹了
        for code in current_codes:
            _push_first_seen.setdefault(code, now_hhmm)
        gone_cutoff = time.monotonic() - _GONE_TTL_SECONDS
        _gone_rows = {c: e for c, e in _gone_rows.items() if e["at_mono"] > gone_cutoff}
    if prev_rows:
        disappeared = [c for c in prev_rows if c not in current_codes]
        if disappeared:
            try:
                gone_quotes = wm._batch_quotes(disappeared)
            except Exception:
                gone_quotes = {}
            now_mono = time.monotonic()
            for code in disappeared:
                prev = prev_rows[code]
                if prev.get("sector") in interrupted_sectors:
                    # 板块成分数据中断：本轮不判因不计 exited，留待下轮恢复
                    continue
                if code in up_codes:
                    reason = "涨停"
                elif code in broken_codes:
                    reason = "炸板"
                else:
                    quote = gone_quotes.get(code) or {}
                    pct = wm._f(quote.get("f3"))
                    main_net = wm._f(quote.get("f62"))
                    if pct is not None and pct <= PCT_MIN:
                        reason = "跌回"
                    elif main_net is not None and main_net <= MAIN_NET_MIN:
                        reason = "资金出"
                    else:
                        reason = "离圈"
                # 毕业率计数：每票只计首次判因（回榜再离场不重复计），涨停=毕业
                with _push_lock:
                    if _exit_stats["day"] != today_iso:
                        _exit_stats.update({"day": today_iso, "graduated": set(), "exited": set()})
                    if code not in _exit_stats["exited"]:
                        _exit_stats["exited"].add(code)
                        if reason == "涨停":
                            _exit_stats["graduated"].add(code)
                    _gone_rows[code] = {
                        **prev, "reason": reason,
                        "at_mono": now_mono, "at_iso": now.isoformat(timespec="seconds"),
                    }
    with _push_lock:
        payload["gone"] = sorted(
            (
                {"code": c, "name": e["name"], "sector": e["sector"], "reason": e["reason"], "at": e["at_iso"]}
                for c, e in _gone_rows.items()
            ),
            key=lambda item: item["at"], reverse=True,
        )[:8]

    # 接力判词（2026-09-17 第二批）：今日成线 vs 昨日涨停行业——全新起线日里
    # 1板跟风票的质量和接力日完全不同。昨日池拉不到（None）判词缺席不硬编
    prev_pool = _prev_limit_boards(today_iso)
    relay = _relay_verdict(
        {name for name, _count, _resonance in sectors},
        prev_pool[1] if prev_pool else None,
    )
    if relay and prev_pool:
        relay["prev_date"] = prev_pool[0]
    payload["relay"] = relay

    # 仅本轮仍失配的板块告警；历史 first_seen/max 留在诊断字典，不因恢复或移出清除。
    sector_mismatch_alerts = [
        {"sector": name, "limit_count": info["limit_count"], "first_seen": info["first_seen_iso"]}
        for name, info in _sector_mismatches.items()
        if name in misses and info["day"] == today_iso
        and info["limit_count"] >= _MISMATCH_ALERT_THRESHOLD
    ]
    if sector_mismatch_alerts:
        payload["sector_mismatch_alerts"] = sorted(
            sector_mismatch_alerts, key=lambda x: -x["limit_count"]
        )[:5]  # 最多展示5个失配板块，按涨停家数降序

    # 毕业率（会话累计，重启归零——调参证据从今天攒，不回补历史）。
    # 须在 gone 判因计数之后读：本轮毕业的这轮就上屏
    with _push_lock:
        stats = dict(_exit_stats)
    payload["exit_stats"] = (
        {
            "graduated": len(stats["graduated"]),
            "exited": len(stats["exited"]),
            "rate_pct": round(len(stats["graduated"]) / len(stats["exited"]) * 100),
        }
        if stats["day"] == today_iso and stats["exited"] else None
    )

    if candidates:
        # 富化硬上限：超时弃等（未完成的候选缺盘口/资金流列，渲染层本就是 "--"
        # 降级），防东财抽风日冷扫描 >60s 顶破前端超时（P1 审查整改）
        pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="watch-push")
        try:
            futures = [pool.submit(_enrich_candidate, row, payload["is_trading_day"]) for row in candidates]
            wait(futures, timeout=ENRICH_DEADLINE_SECONDS)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
    for row in candidates:
        row["signals"] = wm.compute_signals(row)

    keys = {row["code"] for row in candidates}
    sector_names = {entry["name"] for entry in payload["sectors"]}
    with _push_lock:
        for row in candidates:
            row["is_new"] = _last_push_keys is not None and row["code"] not in _last_push_keys
            # 入榜时刻与「新」标同源同段：gone 段已记好，这里只读上屏
            row["since"] = _push_first_seen.get(row["code"])
            # 时段分层标签（2026-10-09 复盘）：档跟首见时刻走，不随当前轮漂移
            tier = tier_of_first_seen(row["since"])
            row["tier"] = tier
            row["tier_label"] = _TIER_LABELS[tier]
        _last_push_keys = keys
        _last_sector_keys = sector_names

    # 复合排序分终排（2026-10-13 联审四连）：占盘比主键 + 动量（涨速主/委比辅）
    # /在榜时长/板块软门/距涨停空间四因子软加权——纯函数见 push_rank.py，任一
    # 因子缺失一律中性不改主序；入选门槛（PCT_MIN/MAIN_NET_MIN/AMOUNT_MIN）
    # 与 _pick_from_members 的占盘比预序（TOTAL_CAP 前取票）均不动。委比经
    # _enrich_candidate 才有（盘口短超时缺列→中性）；首见时刻=台账 first_seen
    # （重启水化语义不变）；板块在板数用取票时已写入行的 sector_limit_count。
    def _hours_on_list(since: str | None) -> float | None:
        if not since:
            return None
        try:
            began = int(since[:2]) * 60 + int(since[3:5])
            now_minutes = int(now_hhmm[:2]) * 60 + int(now_hhmm[3:5])
            return max(0.0, (now_minutes - began) / 60.0)
        except (ValueError, IndexError):
            return None

    candidates.sort(key=lambda row: -push_rank.compose_push_rank_score(
        net_to_float_pct=row.get("net_to_float_pct"),
        speed_5m=row.get("speed_5m"),
        commit_ratio=row.get("commit_ratio"),
        hours_on_list=_hours_on_list(row.get("since")),
        board_limit_count=row.get("sector_limit_count"),
        pct_chg=row.get("pct_chg"),
        code=row.get("code") or "",
        name=row.get("name") or "",
    ))
    # 拷贝快照而非引用：富化超时弃等后，运行中的 _enrich_candidate 仍在就地
    # 写原 row——payload/缓存若持有同一对象，序列化与后台线程并发写同一 dict
    # 可炸 500（恰在东财抽风日触发，本意是缺列降级不是整接口挂）
    payload["stocks"] = [dict(row) for row in candidates]

    # 当日上榜台账（2026-09-17 拍板「盯明天表现」）：推送是 60s 瞬时态，不落库
    # 次日就没名单了。逐轮 upsert——first_seen 首写不动（与 _push_first_seen 的
    # 当日首次口径互为镜像），last_seen=本轮时刻滚动；台账只在连续竞价窗内写
    # （2026-09-18 P2-6）：盘后/夜间重建不落账，否则 now 会把 last_seen 洗成
    # 重建时刻（9/17 夜 23:28 烙印的根因之一）；失败静默不挡推送
    try:
        if _in_refresh_window(now):
            now_hhmm = now.strftime("%H:%M")
            _ledger_record(today_iso, [
                {
                    "code": row["code"],
                    "name": row.get("name") or "",
                    "sector": row.get("sector") or "",
                    "board_code": (_lookup_board(index, row.get("sector") or "") or {}).get("code") or "",
                    "hhmm": row.get("since") or now_hhmm,
                    "last_hhmm": now_hhmm,
                }
                for row in candidates
            ])
    except Exception:
        logger.warning("push_ledger_record_failed", exc_info=True)
    if not sectors:
        payload["reason"] = "暂无成线板块（≥2板，或 1板+板块同频）"
    elif not candidates:
        payload["reason"] = "板块内暂无 涨幅>3% 且主力净流入 的票"
    return payload


def _relay_verdict(today_lines: set[str], prev_boards: set[str] | None) -> dict | None:
    """接力判词纯函数：今日成线板块 vs 昨日涨停行业集合（全簇基线——昨日成线
    无存档，涨停池是可回溯的事实基线）。阈值与盘中节奏新旧对照条同款：
    ≥60% 接力日 / ≥35% 半切换 / 否则切换·退潮。无基线/今日无线返回 None。"""
    if prev_boards is None or not today_lines:
        return None
    carry = sorted(today_lines & prev_boards)
    fresh = sorted(today_lines - prev_boards)
    rate = round(len(carry) / len(today_lines) * 100)
    verdict = "接力日" if rate >= 60 else "半切换" if rate >= 35 else "切换/退潮"
    return {"carry": carry, "fresh": fresh, "rate": rate, "verdict": verdict}


def _prev_limit_boards(today_iso: str) -> tuple[str, set[str]] | None:
    """昨日涨停行业集合（日缓存一次）：上一开市日池走 stocks_api 的
    live→本地存档回退口径（周一/节假日不吃自然日减一的亏）。失败返回
    None 不锚定——下一轮（60s）重试，判词晚一分钟比错一天好。"""
    with _push_lock:
        if _prev_boards_cache["day"] == today_iso and _prev_boards_cache["boards"] is not None:
            return _prev_boards_cache["prev_date"], set(_prev_boards_cache["boards"])
    try:
        import stocks_api
        import tushare_client as tc

        day_before = (
            datetime.strptime(today_iso, "%Y-%m-%d") - timedelta(days=1)
        ).strftime("%Y-%m-%d")
        compact = tc.resolve_calendar_trade_date(day_before)
        prev_date = f"{compact[:4]}-{compact[4:6]}-{compact[6:]}"
        pool = stocks_api._limit_pool_response(prev_date, "up", 1000)
        boards = {
            str(stock.get("industry") or "")
            for stock in pool.get("stocks") or []
            if stock.get("industry")
        }
    except Exception:
        logger.warning("push_prev_boards_failed", exc_info=True)
        return None
    with _push_lock:
        _prev_boards_cache.update(
            {"day": today_iso, "prev_date": prev_date, "boards": sorted(boards)}
        )
    return prev_date, boards


def line_sector_for(industry: str, today_iso: str) -> dict | None:
    """行业名 → 当前成线板块条目（供自选快照的主线徽标；快照模块懒加载本模块
    调用，勿在其模块顶层 import 本模块——本模块顶层 import 了它，会环）。

    别名一处收口：认知行业名与东财 f100 名可能不同名（化工制品↔化学制品），
    双向对照 _SECTOR_BOARD_ALIASES。推送缓存未就绪/跨日返回 None（一分钟内
    随下一轮推送自愈，徽标不亮不是错）。"""
    with _push_lock:
        cached = _push_cache.get("payload")
    if not cached or cached.get("today") != today_iso:
        return None
    sectors = {s["name"]: s for s in cached.get("sectors") or []}
    name = str(industry or "")
    if name in sectors:
        return sectors[name]
    for cognitive, alias in _SECTOR_BOARD_ALIASES.items():
        if name not in (cognitive, alias):
            continue
        for candidate in (cognitive, alias):
            if candidate in sectors:
                return sectors[candidate]
    return None


def _hydrate_first_seen(today_iso: str) -> None:
    """重启后当日首轮构建：从台账水化入榜时刻（code → first_seen）。

    台账 first_seen 首写不动，是当日首见的权威记录；会话内存只是它的缓存——
    盘后/午间重启触发的重建不得把在榜票的入榜时刻重打为重建时刻。DB 读
    失败/表未建/空表静默降级，setdefault 当下时刻兜底，不挡推送。"""
    from db import get_conn

    try:
        conn = get_conn()
        try:
            rows = conn.execute(
                "SELECT code, first_seen FROM watch_push_ledger "
                "WHERE date = ? AND first_seen != ''",
                (today_iso,),
            ).fetchall()
        finally:
            conn.close()
    except Exception:
        logger.warning("push_first_seen_hydrate_failed", exc_info=True)
        return
    with _push_lock:
        for code, hhmm in rows:
            _push_first_seen.setdefault(code, hhmm)


def _ledger_record(today_iso: str, rows: list[dict]) -> None:
    """当日上榜台账 upsert（reviews.db.watch_push_ledger）：first_seen 首写
    不动、last_seen 单调滚动（MAX 防——水化后的夜间重建拿着白天首见时刻
    回写把 last_seen 洗早）。行内 last_hhmm 缺省回落 hhmm（2026-09-18 P2-6：
    生产调用 first=since 首见时刻、last=本轮时刻分开传，同值写两列会让
    MAX 单调永不起作用——last_seen 全天钉死在首见）。独立函数便于测试隔离
    （_build_push 调用处已 try 包裹）。"""
    from db import get_conn

    conn = get_conn()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS watch_push_ledger (
                date       TEXT NOT NULL,
                code       TEXT NOT NULL,
                name       TEXT DEFAULT '',
                sector     TEXT DEFAULT '',
                board_code TEXT DEFAULT '',
                first_seen TEXT DEFAULT '',
                last_seen  TEXT DEFAULT '',
                PRIMARY KEY (date, code)
            )
            """
        )
        conn.executemany(
            """
            INSERT INTO watch_push_ledger (date, code, name, sector, board_code, first_seen, last_seen)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(date, code) DO UPDATE SET
                name = excluded.name,
                sector = excluded.sector,
                board_code = CASE WHEN excluded.board_code != '' THEN excluded.board_code ELSE watch_push_ledger.board_code END,
                last_seen = MAX(watch_push_ledger.last_seen, excluded.last_seen)
            """,
            [
                (today_iso, r["code"], r["name"], r["sector"], r.get("board_code") or "",
                 r["hhmm"], r.get("last_hhmm") or r["hhmm"])
                for r in rows
            ],
        )
        conn.commit()
    finally:
        conn.close()


def classify_t1(pct_chg: float | None, board_pct: float | None) -> str:
    """T+1 跟随度分档（纯函数，2026-09-17 拍板「盯明天表现」）：
    涨停毕业 / 强跟随(超额>0) / 跟随(同向) / 跑输(逆板块或超额<-2pp) / 大跌(<-3%)。
    板块涨幅缺失时只按个股自身分（涨停/大跌/其余=无对照）。"""
    if pct_chg is None:
        return "无数据"
    if pct_chg >= 9.5:                      # 主板10cm近似档（20cm票 9.5 不足以判涨停——调用方可用盘口精判覆盖）
        return "涨停毕业"
    if pct_chg <= -3:
        return "大跌"
    if board_pct is None:
        return "无对照"
    excess = pct_chg - board_pct
    if board_pct >= 0 and excess >= 0:
        return "强跟随" if excess > 0 else "跟随"
    if board_pct < 0 and pct_chg > board_pct:
        return "抗跌跟随"
    return "跑输"


# 时段分层（口径动态化 2026-10-13 联审 A 案）：档位边界与 tier_of_first_seen
# 纯函数不变；各档历史战绩（次日超额/胜率/当日涨停率/样本与日期范围）
# 不再硬编码——由 GET /api/watchlist/push/tier-stats 从 watch_push_ledger
# 实时聚合（台账 T+1 回填自动积累）。档位仍是观察标签不是闸门；
# 样本満 20 个交易日后可复评档位边界（前端在样本充足时提示）。
_TIER_LABELS = {
    "T1": "≤9:59首批",
    "T2": "10:00-10:29冲高",
    "T3": "10:30后迟滞",
    "T4": "13:00-13:29午后窗",
    "T5": "13:30后尾盘",
}


def tier_of_first_seen(hhmm: str | None) -> str:
    """首见时刻 → 时段档（纯函数）。空/畸形时刻归 T1（首见缺失记当下，
    当下即首轮，语义上就是首批）。"""
    try:
        minute = int(str(hhmm)[:2]) * 60 + int(str(hhmm)[3:5])
    except (ValueError, TypeError, IndexError):
        return "T1"
    if minute < 600:            # ≤ 9:59
        return "T1"
    if minute < 630:            # 10:00-10:29（含 12:30 前的午间行，见上注）
        return "T2"
    if minute < 780:            # 10:30-11:29 及午休段
        return "T3"
    if minute < 810:            # 13:00-13:29
        return "T4"
    return "T5"                 # ≥ 13:30


def tier_stats() -> dict:
    """时段档 T+1 动态统计（GET /api/watchlist/push/tier-stats 数据源）。

    从 watch_push_ledger 聚合：分档用既有纯函数 tier_of_first_seen
    （缺/畸形 first_seen 归 T1 与其口径对齐）。只统计有 ret_next 的行：
    - avg_excess_pp = excess_next 均值（次日超额：个股次日收益−全A同日
      均值，观察层口径非实际操作收益；excess_next 为空的行不进均值）
    - win_rate_pct = ret_next>0 占比，分母=有 ret_next 的行数
    - limit_up_rate_pct = limit_up=1 占比（同分母）
    - n / days / first_date / last_date = 样本数、覆盖交易日数与范围
    未回填行（ret_next IS NULL）按档计 pending，不进任何分母。
    """
    from db import get_conn

    tiers = {
        tier: {"n": 0, "pending": 0, "excess_sum": 0.0, "excess_n": 0,
               "wins": 0, "limit_hits": 0, "dates": set()}
        for tier in ("T1", "T2", "T3", "T4", "T5")
    }
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT date, first_seen, ret_next, excess_next, limit_up FROM watch_push_ledger"
        ).fetchall()
    finally:
        conn.close()
    for row in rows:
        tier = tier_of_first_seen(row["first_seen"] if "first_seen" in row.keys() else None)
        bucket = tiers[tier]
        ret_next = row["ret_next"] if "ret_next" in row.keys() else None
        if ret_next is None:
            bucket["pending"] += 1
            continue
        bucket["n"] += 1
        bucket["wins"] += 1 if ret_next > 0 else 0
        limit_up = row["limit_up"] if "limit_up" in row.keys() else None
        bucket["limit_hits"] += 1 if limit_up else 0
        excess = row["excess_next"] if "excess_next" in row.keys() else None
        if excess is not None:
            bucket["excess_sum"] += float(excess)
            bucket["excess_n"] += 1
        date = str(row["date"] or "")
        if date:
            bucket["dates"].add(date)
    out = {}
    for tier, bucket in tiers.items():
        dates = sorted(bucket["dates"])
        out[tier] = {
            "n": bucket["n"],
            "pending": bucket["pending"],
            "avg_excess_pp": round(bucket["excess_sum"] / bucket["excess_n"], 2)
            if bucket["excess_n"] else None,
            "win_rate_pct": round(bucket["wins"] / bucket["n"] * 100, 1)
            if bucket["n"] else None,
            "limit_up_rate_pct": round(bucket["limit_hits"] / bucket["n"] * 100, 1)
            if bucket["n"] else None,
            "days": len(dates),
            "first_date": dates[0] if dates else None,
            "last_date": dates[-1] if dates else None,
        }
    return {
        "tiers": out,
        "note": "推票集合次日超额（个股次日收益−全A同日均值），非实际操作收益；胜率分母=已回填次日收益的推票数",
    }


def backfill_next_day_returns() -> dict:
    """台账次日表现回填（2026-10-09 拍板「观察层优化」）：

    对 watch_push_ledger 中 ret_next 为空的行，从 stock_daily_archive 取
    当日/次日前复权收盘算次日收益，全A同日均值剥离市场日效应得超额；
    limit_up 用 market_limit_tushare 精确收盘涨停档。缺次日日线的行
    （次日档案尚未入库）留空，下次调度自动补。幂等可重跑。
    """
    from db import get_conn

    conn = get_conn()
    try:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS watch_push_ledger (
                date TEXT NOT NULL, code TEXT NOT NULL,
                name TEXT DEFAULT '', sector TEXT DEFAULT '', board_code TEXT DEFAULT '',
                first_seen TEXT DEFAULT '', last_seen TEXT DEFAULT '',
                PRIMARY KEY (date, code)
            )"""
        )
        conn.execute(
            "ALTER TABLE watch_push_ledger ADD COLUMN limit_up INTEGER"
        )
        conn.execute(
            "ALTER TABLE watch_push_ledger ADD COLUMN ret_next REAL"
        )
        conn.execute(
            "ALTER TABLE watch_push_ledger ADD COLUMN excess_next REAL"
        )
    except Exception:
        pass  # 列已存在（ensure_columns 语义：缺列补，重复 ALTER 吞掉）
    try:
        # 交易日序列：日线档案 distinct 日期（档案即权威，tushare daily 落库后才有）
        dates = [r[0] for r in conn.execute(
            "SELECT DISTINCT trade_date FROM stock_daily_archive ORDER BY trade_date"
        ).fetchall()]
        next_map = {d: dates[i + 1] for i, d in enumerate(dates) if i + 1 < len(dates)}
        pending = conn.execute(
            "SELECT date, code FROM watch_push_ledger WHERE ret_next IS NULL"
        ).fetchall()
        if not pending:
            return {"pending": 0, "filled": 0}

        def _bar(code: str, d8: str):
            return conn.execute(
                "SELECT close, adj_factor FROM stock_daily_archive "
                "WHERE trade_date=? AND ts_code IN (?, ?, ?)",
                (d8, code + ".SZ", code + ".SH", code + ".BJ"),
            ).fetchone()

        # 全A基准缓存（按日）：当日全体票次日收益均值——只对涉及的日期算
        base_cache: dict[str, float] = {}

        def _market_baseline(d8: str) -> float | None:
            if d8 in base_cache:
                return base_cache[d8]
            nd8 = next_map.get(d8)
            if not nd8:
                return None
            rows = conn.execute(
                """SELECT a.close*1.0, a.adj_factor, b.close*1.0, b.adj_factor
                   FROM stock_daily_archive a
                   JOIN stock_daily_archive b
                     ON a.ts_code=b.ts_code AND b.trade_date=?
                   WHERE a.trade_date=? AND a.close>0 AND b.close>0""",
                (nd8, d8),
            ).fetchall()
            if not rows:
                return None
            rets = [
                (r[2] * r[3]) / (r[0] * r[1]) - 1
                for r in rows if r[0] and r[1] and r[2] and r[3]
            ]
            val = sum(rets) / len(rets) * 100 if rets else None
            base_cache[d8] = val
            return val

        limit_cache: dict[str, set[str]] = {}

        def _limit_codes(d8: str) -> set[str]:
            if d8 not in limit_cache:
                rows = conn.execute(
                    "SELECT ts_code FROM market_limit_tushare WHERE trade_date=?",
                    (d8,),
                ).fetchall()
                limit_cache[d8] = {r[0][:6] for r in rows}
            return limit_cache[d8]

        filled = 0
        for row in pending:
            d8 = row["date"].replace("-", "")
            nd8 = next_map.get(d8)
            if not nd8:
                continue  # 次日档未入库（今天推的票），待下次
            bar0 = _bar(row["code"], d8)
            bar1 = _bar(row["code"], nd8)
            if not bar0 or not bar1 or not bar0["close"] or not bar1["close"]:
                continue  # 个票缺档（停牌/新股），留空待补
            ret_next = (bar1["close"] * bar1["adj_factor"]) / (bar0["close"] * bar0["adj_factor"]) - 1
            baseline = _market_baseline(d8)
            excess = (ret_next * 100 - baseline) if baseline is not None else None
            limit_up = 1 if row["code"] in _limit_codes(d8) else 0
            conn.execute(
                "UPDATE watch_push_ledger SET limit_up=?, ret_next=?, excess_next=? "
                "WHERE date=? AND code=?",
                (limit_up, round(ret_next * 100, 4),
                 round(excess, 4) if excess is not None else None,
                 row["date"], row["code"]),
            )
            filled += 1
        conn.commit()
        return {"pending": len(pending), "filled": filled}
    finally:
        conn.close()


def _in_refresh_window(now: datetime) -> bool:
    """连续竞价窗口（9:30-11:30/13:00-15:00）：只有窗口内才允许重扫。

    午休/盘后一律吃缓存定格——午休不空扫（此前 TTL 过期会每 60s 白重建一轮）。"""
    try:
        import market_sources

        return market_sources._is_intraday_window(now)
    except Exception:
        minute = now.hour * 60 + now.minute
        return now.weekday() < 5 and ((570 <= minute <= 690) or (780 <= minute <= 900))


def get_push_snapshot() -> dict:
    now = datetime.now().astimezone()
    today_iso = now.date().isoformat()
    try:
        import market_sources

        is_trading_day = market_sources._is_calendar_trading_day(now)
    except Exception:
        is_trading_day = now.weekday() < 5
    if not is_trading_day:
        return {
            "today": today_iso,
            "generated_at": now.isoformat(timespec="seconds"),
            "is_trading_day": False,
            "in_session": False,
            "sectors": [],
            "stocks": [],
            "reason": "非交易日",
        }
    in_window = _in_refresh_window(now)

    def _cached_or_none() -> dict | None:
        cached = _push_cache["payload"]
        # 跨日不吃隔夜缓存：昨日终态不得在今晨 9:30 前冒充实时推送
        if cached is None or cached.get("today") != today_iso:
            return None
        if time.monotonic() - _push_cache["at"] < PUSH_SCAN_TTL or not in_window:
            if in_window:
                return cached
            # 午休/盘后定格：末次构建发生在窗口内，缓存里 in_session 是 True——
            # 按当下标注为 False（副本返回，不动缓存本体）
            return {**cached, "in_session": False}
        return None

    with _push_lock:
        hit = _cached_or_none()
    if hit is not None:
        return hit
    # singleflight：并发只放一个构建者；「早盘」门禁空载荷不进缓存——
    # 否则 9:29:59 的空载荷会占住 60s TTL，9:30 起跑被拖一条尾延迟
    if not _build_lock.acquire(timeout=15):
        with _push_lock:
            stale = _push_cache["payload"]
        if stale is not None and stale.get("today") == today_iso:
            return stale
        return {
            "today": today_iso,
            "generated_at": now.isoformat(timespec="seconds"),
            "is_trading_day": True,
            "in_session": in_window,
            "sectors": [],
            "stocks": [],
            "reason": "扫描进行中",
        }
    try:
        with _push_lock:
            hit = _cached_or_none()
        if hit is not None:
            return hit
        payload = _build_push(now)
        payload["in_session"] = in_window
        if payload.get("reason") != EARLY_REASON:
            with _push_lock:
                _push_cache["at"] = time.monotonic()
                _push_cache["payload"] = payload
        return payload
    finally:
        _build_lock.release()
