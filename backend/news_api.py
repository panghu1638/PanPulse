"""财经快讯：聚合财联社、金十数据、华尔街见闻的免费 API。

数据源为 NewsNow 开源聚合服务（https://newsnow.busiyi.world），无需 API Key。
带 60 秒服务端缓存，避免频繁请求上游。

上游每个源只返回最新约 30 条快照，命中规则的重点条目会被新快讯
挤出窗口而在刷新后"消失"。因此命中条目会累积进滚动历史池
（按事件键去重、保留 24 小时、落盘 news_history.json），刷新返回
历史池快照，条目在窗口内只增不减。
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import math
import re
import sqlite3
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from bisect import bisect_left, bisect_right
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from datetime import datetime, timezone, timedelta
from pathlib import Path

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

import config
import db
import news_sources
import tushare_client as tc

logger = logging.getLogger(__name__)
router = APIRouter()

_NEWSNOW_ENDPOINT = "https://newsnow.busiyi.world/api/s"
_NEWSNOW_UA = "Mozilla/5.0 (compatible; PanPulse/1.0)"
_BROWSER_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
_EASTMONEY_ENDPOINT = "https://np-listapi.eastmoney.com/comm/web/getFastNewsList"
# NewsNow 上游偶发 4xx/5xx，各源附带官方免费接口作为降级备源
_JIN10_ENDPOINT = "https://flash-api.jin10.com/get_flash_list?channel=-8200&vip=1"
_WALLSTREETCN_ENDPOINT = "https://api-one.wallstcn.com/apiv1/content/lives?channel=global-channel&limit=50"
_CACHE: dict[str, tuple[float, dict]] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_TTL_SECONDS = 60.0
_INTRADAY_CACHE_TTL_SECONDS = 15.0

# 滚动历史池：2026-12-20 Step 1 升级为 SQLite 2 表（news_items + news_stock_links）
# 30 天无损持久化；_HISTORY_PATH 保留作一次性幂等迁移源与旧单测兼容入口。
_DEFAULT_HISTORY_PATH = Path(__file__).with_name("news_history.json")
_HISTORY_PATH = _DEFAULT_HISTORY_PATH
# 上一份完整历史（2026-09-23 P1-H）：每次成功落盘前由主文件滚动生成，
# 主文件截断时 _load_history 从这里恢复
_HISTORY_BACKUP_PATH = Path(__file__).with_name("news_history.json.bak")
_HISTORY_TTL_MS = 7 * 24 * 60 * 60 * 1000.0  # 旧 JSON 池保留 7 天
_DB_RETENTION_MS = 30 * 24 * 60 * 60 * 1000.0  # SQLite 主库保留 30 天（对齐 stock_news/catalyst_review 上限）
_HISTORY_MAX_ITEMS = 5000
_HISTORY_RETURN_LIMIT = 500
_HISTORY_RANGE_RETURN_LIMIT = 1000
# subject: 事件键的同一事件窗口：同主体在此窗口内视为同一事件的连续电报，
# 窗口外是不同事件（新条目顶替旧的），与 _same_ai_event 的 30 分钟窗对齐
_SUBJECT_EVENT_WINDOW_MS = 30 * 60 * 1000.0
_history: dict[str, dict] = {}
_HISTORY_MTIME_NS: int | None = None
_HISTORY_LOCK = threading.Lock()
_INGEST_LOCK = threading.Lock()
_DB_INIT_LOCK = threading.Lock()
_MIGRATED_DB_PATHS: set[str] = set()
_POLL_STATE_LOCK = threading.Lock()
_LAST_POLL_KEYS: dict[str, set[str]] = {}
_POLL_METRICS: dict[str, dict] = {}

_CN_TZ = timezone(timedelta(hours=8))

# 财经快讯源（全部免费，无需 key；2026-12-20 P0 扩容直连多源 + 巨潮 T0 法定公告）
SOURCES = {
    "cls-telegraph": "财联社电报",
    "jin10": "金十数据",
    "wallstreetcn-quick": "华尔街见闻",
    "gelonghui": "格隆汇",
    "eastmoney-724": "东方财富",
    "ths-724": "同花顺7×24",
    "sina-724": "新浪7×24",
    "cninfo-t0": "巨潮公告",
}

DEFAULT_SOURCES = (
    "cls-telegraph",
    "jin10",
    "wallstreetcn-quick",
    "eastmoney-724",
    "ths-724",
    "sina-724",
    "gelonghui",
    "cninfo-t0",
)

# 2026-12-20 P0：官方直连优先映射（原生保留红标/重要级，直连失败自动回退 NewsNow）
_DIRECT_PRIMARY_FETCHERS = {
    "cls-telegraph": news_sources.fetch_cls_direct,
    "jin10": news_sources.fetch_jin10_direct,
    "wallstreetcn-quick": news_sources.fetch_wallstreetcn_direct,
    "gelonghui": news_sources.fetch_gelonghui_direct,
}
_DIRECT_ONLY_FETCHERS = {
    "ths-724": news_sources.fetch_ths_724_direct,
    "sina-724": news_sources.fetch_sina_724_direct,
    "cninfo-t0": news_sources.fetch_cninfo_t0_direct,
}

ENTITY_GROUPS = (
    ("前沿AI", (
        "OpenAI", "ChatGPT", "Sora", "Anthropic", "Claude",
        "Google", "谷歌", "Alphabet", "DeepMind", "Gemini", "TPU", "Waymo", "皮查伊", "Pichai", "Willow",
        "Meta", "Llama",
        "Microsoft", "微软", "Copilot", "xAI", "Grok",
        "DeepSeek", "深度求索", "Mistral", "通义千问", "Qwen", "豆包", "月之暗面", "Kimi",
        "AI Agent", "智能体", "具身智能", "智谱", "GLM", "MiniMax", "阶跃星辰",
    )),
    ("AI算力", (
        "SK海力士", "海力士", "Hynix", "HBM", "HBM3E", "HBM4",
        "NVIDIA", "英伟达", "AMD", "超威半导体", "Broadcom", "博通",
        "TSMC", "台积电", "Samsung Electronics", "三星电子",
        "Micron", "美光", "ASML", "阿斯麦",
        # 设备/EDA/存储/光通信：A股算力与半导体产业链高映射实体
        "英特尔", "Intel", "高通", "Qualcomm", "Arm",
        "应用材料", "Applied Materials", "AMAT",
        "泛林", "Lam Research", "拉姆研究", "科磊", "KLA", "东京电子",
        "新思科技", "Synopsys", "新思", "楷登电子", "Cadence",
        "CPO", "光模块", "液冷", "PCB",
        "存储芯片", "DRAM", "NAND", "SSD", "群联", "铠侠", "闪迪", "西部数据",
        "光刻机", "光刻胶", "国产GPU", "摩尔线程", "沐曦", "寒武纪",
    )),
    ("机器人", (
        # 人形机器人主机厂多在港股/未上市（宇树/智元/Figure），
        # A股公司层永远扫不到，必须手工收录
        "宇树", "宇树科技", "王兴兴", "Unitree", "智元",
        "Figure AI", "优必选", "波士顿动力", "Boston Dynamics", "人形机器人",
    )),
    ("人物公司", (
        "雷军", "雷总", "小米", "SU7", "红米", "澎湃OS", "玄戒",
        "任正非", "华为", "鸿蒙", "麒麟", "昇腾", "问界", "智界", "享界", "尊界",
        "马斯克", "Elon", "Tesla", "特斯拉", "SpaceX", "FSD", "Optimus", "Robotaxi", "cybertruck", "xAI", "Grok",
        "Trump", "川普", "特朗普", "但斌", "东方港湾", "段永平", "大道无形",
        "巴菲特", "Berkshire", "伯克希尔", "Ackman", "Pershing Square", "Burry", "Scion", "大空头",
        "Cathie Wood", "ARK", "ARKK", "木头姐",
    )),
    ("美股巨头", (
        # 七巨头补全（原有微软/Meta/谷歌在前沿AI组）：果链/AI云/流媒体映射
        "苹果", "Apple", "库克", "iPhone", "Vision Pro",
        "亚马逊", "Amazon", "AWS", "贝索斯",
        "Alphabet", "奈飞", "Netflix", "甲骨文", "Oracle", "Palantir",
        "黄仁勋", "扎克伯格",
    )),
    ("中概互联", (
        # 港美股上市的中概公司：A股公司层覆盖不到，美股中概与A股映射双向联动
        "腾讯", "阿里巴巴", "阿里", "京东", "拼多多", "美团", "百度",
        "字节跳动", "抖音", "TikTok",
        "理想汽车", "小鹏", "蔚来",
    )),
    ("医药", (
        # GLP-1/减肥药/创新药：美股大主题+A股创新药映射
        "礼来", "Eli Lilly", "诺和诺德", "Novo Nordisk",
        "司美格鲁肽", "GLP-1", "减肥药", "创新药", "ADC",
    )),
    ("前沿产业", (
        "固态电池", "可控核聚变", "核聚变", "商业航天", "星链", "Starlink",
        "量子计算", "量子科技", "抗量子密码", "低空经济", "eVTOL",
        "脑机接口", "核电", "特高压", "算电协同",
    )),
    ("海外宏观", (
        "美联储", "Fed", "鲍威尔", "Powell", "FOMC", "联邦基金利率", "联邦公开市场委员会",
        "降息", "利率决议", "缩表", "量化紧缩", "QT", "扩表",
        "美国CPI", "CPI数据", "消费者物价指数", "非农就业", "非农数据", "NFP", "失业率",
        "PCE", "核心PCE", "个人消费支出", "美国GDP", "初请失业金", "PMI",
    )),
    ("指数利率汇率", (
        # 全球风险开关：指数/美债/美元/人民币/日元的方向直接驱动 A股开盘与美股
        "纳斯达克", "纳指", "标普", "道琼斯", "道指", "VIX", "恐慌指数",
        "美债收益率", "十年期美债", "美元指数",
        "离岸人民币", "人民币汇率", "恒生指数", "恒生科技", "南向资金",
        "日本央行", "植田", "日元", "日经",
    )),
    ("大宗商品", (
        # 金/油/铜/锂/稀土：通胀通道+A股资源股映射。
        # 不收裸「黄金」——「黄金周」是高频误命中源
        "金价", "COMEX", "原油", "油价", "OPEC", "布伦特",
        "铜价", "碳酸锂", "稀土",
    )),
    ("宏观政策", (
        "央行", "人民银行", "MLF", "LPR", "逆回购", "降准", "SLF", "PSL",
        "制造业PMI", "财新PMI", "官方PMI", "CPI", "PPI", "社融", "M2", "社零", "固定资产投资",
        # 决策机构与政策工具：A股政策市的实体层
        "证监会", "国常会", "政治局会议", "中央经济工作会议",
        "发改委", "财政部", "商务部",
        "汇金", "国家队", "平准基金", "半导体大基金", "大基金三期",
        "十五五", "反内卷", "特别国债", "专项债",
        "收储", "限购", "房贷利率",
    )),
    ("地缘贸易", (
        "关税", "贸易战", "中美贸易", "中东", "以色列", "伊朗", "红海", "胡塞",
        "俄乌", "俄罗斯", "乌克兰",
    )),
)

SIGNAL_KEYWORDS = (
    "降息", "加息", "缩表", "扩表", "暂停", "重启", "利率", "基准利率", "联邦基金利率",
    "CPI", "PCE", "PMI", "GDP", "非农", "失业率", "通胀", "通缩",
    "降准", "MLF", "LPR", "逆回购", "社融", "M2",
    "超预期", "不及预期", "符合预期", "关税", "制裁", "禁令", "出口管制",
    "会谈", "协议", "停火", "升级", "买入", "卖出", "加仓", "减仓", "持仓", "做空",
    "增持", "减持", "清仓", "交付量", "销量", "产能", "财报", "营收", "利润", "订单", "新品", "价格",
    "发布", "推出", "模型", "融资", "估值", "量产", "扩产", "停产", "涨价", "降价",
    "合作", "投资", "算力", "芯片", "HBM", "数据中心", "供应", "采购",
    # 公司类信号词：A股公司层（直接点名上市公司）配套，
    # 否则"XX中标30亿"过得了实体层过不了信号层
    "中标", "签约", "回购", "业绩预增", "预增", "预盈", "预亏", "业绩快报",
    "停牌", "复牌", "定增", "要约收购", "分红", "股权激励", "增持计划",
    "中报", "年报", "季报", "涨停", "跌停", "新高", "新低", "龙虎榜",
    # 方向/动作词：指数、汇率、大宗行情快讯（"纳指收跌""日元升值""OPEC减产"）
    # 只有实体没有动作时仍会被拦，两层 AND 不变
    "上涨", "下跌", "大涨", "大跌", "暴涨", "暴跌", "飙升", "跳水",
    "走强", "走弱", "升值", "贬值", "升破", "跌破", "收涨", "收跌",
    "增产", "减产",
    # 2026-12-09 L2 进化审 P1 精准补缺（高价值事件/供需/政策动作，不收例行公告词）
    "退市", "终止上市", "供不应求", "紧缺", "缺货", "砍单", "加单",
    "增量政策", "稳市", "IPO", "H股", "翻倍", "暴增",
)

FILTER_VERSION = "soft_tag_v6"

# 2026-12-20 拍板（财经快讯 Step 1）：单源风险/澄清词表与正负向催化分类
# t1_plan_engine 与 offense_screener 共同消费此处口径，消除上下游词表漂移。
RISK_CLARIFICATION_RE = re.compile(
    r"(澄清|不从事|未开展|未涉及|不涉及|并未|并非|尚未实现|无相关业务|无对应业务|"
    r"不存在.{0,12}业务|减持|问询|监管函|关注函|警示函|立案|退市|终止上市|"
    r"ST警示|\*ST|风险警示|司法冻结|股份被冻结|轮候冻结|实控人.{0,6}失联|"
    r"实际控制人.{0,6}失联|采取强制措施|留置|终止.{0,8}(?:重大资产)?重组|终止.{0,8}收购|重组失败)"
)
_BUSINESS_DENIAL_RE = re.compile(
    r"(?:不从事|未开展|未涉及|不涉及|无相关业务|无对应业务|不存在.{0,12}业务|"
    r"尚未实现|尚未形成.{0,8}收入|尚未产生.{0,8}收入|尚未取得.{0,10}资质)"
)
_RISK_TAG_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("澄清否认", re.compile(
        r"(?:澄清|不从事|未开展|未涉及|不涉及|无相关业务|无对应业务|不存在.{0,12}业务|"
        r"尚未实现|尚未形成.{0,8}收入|尚未产生.{0,8}收入|尚未取得.{0,10}资质)"
    )),
    ("监管问询", re.compile(r"(?:问询|监管函|关注函|警示函|通报批评|公开谴责)")),
    ("立案处罚", re.compile(r"(?:立案|行政处罚|采取强制措施|留置|实控人.{0,6}失联|实际控制人.{0,6}失联)")),
    ("退市ST", re.compile(r"(?:退市|终止上市|ST警示|\*ST|退市风险警示|其他风险警示)")),
    ("减持冻结", re.compile(r"(?:减持|司法冻结|股份被冻结|轮候冻结|被动减持)")),
    ("重组终止", re.compile(r"(?:终止.{0,8}(?:重大资产)?重组|终止.{0,8}收购|重组失败|撤回.{0,8}(?:重组|上市|发行)申请)")),
    ("业绩下修", re.compile(r"(?:预亏|首亏|下调.{0,8}盈利|下修.{0,8}业绩|业绩变脸|亏损扩大)")),
)
_HARD_RISK_TAGS = frozenset({"监管问询", "立案处罚", "退市ST", "减持冻结", "重组终止", "业绩下修"})
# 否认利空/澄清未受处罚场景（如「澄清不存在被证监会立案调查」）：标 uncertain 供人工核实，不盲判利空也不给正向加分
_NEGATED_BAD_EVENT_RE = re.compile(
    r"(?:不存在|未收到|并未|并非|否认|不涉及|未发生|未受到|无).{0,8}"
    r"(?:被?立案|行政处罚|监管函|关注函|警示函|问询函|问询|失联|留置|强制措施|司法冻结|退市|重大违约|违规)"
)
_NEGATIVE_CUES_RE = re.compile(
    r"(?:跌停|暴跌|大跌|跳水|砍单|停产|制裁|禁令|出口管制|不及预期|业绩下滑|净利润同比下降|亏损)"
)
_POSITIVE_CATALYST_TERMS = (
    "中标", "签约", "签订", "采购订单", "大单", "订单", "加单", "供不应求",
    "紧缺", "缺货", "业绩预增", "预增", "预盈", "扭亏", "翻倍", "暴增",
    "超预期", "回购", "增持计划", "增持", "要约收购", "量产", "扩产",
    "涨价", "新品", "获批", "注册证", "通过验证", "定点", "战略合作",
    "股权激励", "重整申请获法院受理", "重整获受理", "突破",
)
_POSITIVE_CATALYST_RE = re.compile(
    "|".join(re.escape(term) for term in sorted(_POSITIVE_CATALYST_TERMS, key=len, reverse=True))
)
_POSITIVE_CLAUSE_SPLIT_RE = re.compile(r"[，,。；;：:！？!?\n]")
_POSITIVE_QUANT_GUARD_RE = re.compile(r"(?:不超过?|不低于|不少于|不高于|不止|不仅|不但)")
_POSITIVE_NEGATION_CLAUSE_RE = re.compile(
    r"(?:未能|尚未|终止|取消|撤销|放弃|暂不|拟不|没有|并未|并非|不再|否认|未|无|不|非)"
)
_POSITIVE_NEGATION_SUFFIX_RE = re.compile(
    r"(?:被?撤销|被?取消|终止|失效|失败|流产|落空|未果|作废|中止|撤回|告吹|未通过|未获批|未中标|未能)"
)


def _has_unnegated_positive_catalyst(text: str) -> bool:
    for match in _POSITIVE_CATALYST_RE.finditer(text):
        # 向前检查当前子句（最多 16 字，遇标点截断），剔除「不超过/不低于」等数量修饰后再判否定词
        prefix_window = text[max(0, match.start() - 16):match.start()]
        prefix_parts = _POSITIVE_CLAUSE_SPLIT_RE.split(prefix_window)
        clause_prefix = prefix_parts[-1].strip() if prefix_parts else ""
        cleaned_prefix = _POSITIVE_QUANT_GUARD_RE.sub("", clause_prefix)
        if cleaned_prefix and _POSITIVE_NEGATION_CLAUSE_RE.search(cleaned_prefix):
            continue
        # 向后检查当前子句（最多 12 字，遇标点截断），拦截「中标结果被撤销」「回购计划取消」（Codex 盲审 P1）
        suffix_window = text[match.end():match.end() + 12]
        suffix_parts = _POSITIVE_CLAUSE_SPLIT_RE.split(suffix_window)
        clause_suffix = suffix_parts[0].strip() if suffix_parts else ""
        if clause_suffix and _POSITIVE_NEGATION_SUFFIX_RE.search(clause_suffix):
            continue
        return True
    return False


def classify_risk_and_direction(title: str, detail: str = "") -> tuple[list[str], str]:
    """单源风险标签与方向分类（2026-12-20 Step 1 拍板）。

    返回 (risk_tags, direction)，direction ∈ {'positive', 'negative', 'uncertain', 'neutral'}：
    - 业务否认（不从事/未涉及/无相关业务等）一律判 negative，压过正文里的订单/合作等词；
    - 否认利空（如「澄清不存在被立案调查」）保留 risk_tags 供人工核实，direction 标 uncertain；
    - 仅无风险标签且存在未被否定的明确正向催化词时，才判 positive。
    """
    full_text = f"{title or ''} {detail or ''}".strip()
    if not full_text:
        return [], "neutral"

    risk_tags = [tag for tag, pat in _RISK_TAG_PATTERNS if pat.search(full_text)]
    has_business_denial = bool(_BUSINESS_DENIAL_RE.search(full_text))
    hard_tags = [tag for tag in risk_tags if tag in _HARD_RISK_TAGS]

    if has_business_denial:
        return risk_tags, "negative"

    if hard_tags:
        if _NEGATED_BAD_EVENT_RE.search(full_text):
            stripped = _NEGATED_BAD_EVENT_RE.sub(" ", full_text)
            remaining_hard = [
                tag for tag, pat in _RISK_TAG_PATTERNS
                if tag in _HARD_RISK_TAGS and pat.search(stripped)
            ]
            if not remaining_hard:
                return risk_tags, "uncertain"
        return risk_tags, "negative"

    if "澄清否认" in risk_tags:
        return risk_tags, "uncertain"

    has_neg = bool(_NEGATIVE_CUES_RE.search(full_text))
    has_pos = _has_unnegated_positive_catalyst(full_text)
    if has_pos and not has_neg:
        return risk_tags, "positive"
    if has_neg and not has_pos:
        return risk_tags, "negative"
    if has_pos and has_neg:
        return risk_tags, "uncertain"
    return risk_tags, "neutral"


def is_positive_catalyst_item(item: dict) -> bool:
    """进攻选股器正向催化单源判定：必须明确正向且无风险/澄清标签。"""
    if not isinstance(item, dict):
        return False
    title = str(item.get("title") or "")
    detail = str(item.get("detail") or "")
    if item.get("direction") in ("positive", "negative", "uncertain", "neutral") and "risk_tags" in item:
        risk_tags = item.get("risk_tags") or []
        direction = str(item.get("direction") or "neutral")
    else:
        risk_tags, direction = classify_risk_and_direction(title, detail)
    return direction == "positive" and not risk_tags


def is_negative_risk_item(item: dict) -> bool:
    """明确负向事件判定（用于进攻选股器窗口内负向否决：覆盖澄清/立案与制裁/停产/砍单等全量 negative）。"""
    if not isinstance(item, dict):
        return False
    title = str(item.get("title") or "")
    detail = str(item.get("detail") or "")
    if item.get("direction") in ("positive", "negative", "uncertain", "neutral") and "risk_tags" in item:
        direction = str(item.get("direction") or "neutral")
    else:
        _, direction = classify_risk_and_direction(title, detail)
    return direction == "negative"

# 2026-12-09 L2 进化审 P1-5：同义词主名映射（用于出口派生 canonical_entities、故事分章与跨源聚簇）
# 刻意不把「马斯克」归入「特斯拉」（SpaceX / xAI / 政治新闻会误归）。
ENTITY_CANONICAL_MAP: dict[str, str] = {
    # 谷歌系
    "Google": "谷歌", "Alphabet": "谷歌", "DeepMind": "谷歌", "Gemini": "谷歌",
    "TPU": "谷歌", "Waymo": "谷歌", "皮查伊": "谷歌", "Pichai": "谷歌", "Willow": "谷歌",
    # 英伟达/AI 巨头
    "NVIDIA": "英伟达", "黄仁勋": "英伟达",
    "ChatGPT": "OpenAI", "Sora": "OpenAI",
    "Claude": "Anthropic",
    "Microsoft": "微软", "Copilot": "微软",
    "Apple": "苹果", "库克": "苹果", "iPhone": "苹果", "Vision Pro": "苹果",
    "Amazon": "亚马逊", "AWS": "亚马逊", "贝索斯": "亚马逊",
    "Tesla": "特斯拉", "FSD": "特斯拉", "Optimus": "特斯拉", "Robotaxi": "特斯拉", "cybertruck": "特斯拉",
    "Elon": "马斯克",
    "深度求索": "DeepSeek", "Qwen": "通义千问", "月之暗面": "Kimi", "GLM": "智谱",
    # 华为/小米/中概
    "任正非": "华为", "鸿蒙": "华为", "麒麟": "华为", "昇腾": "华为",
    "问界": "华为", "智界": "华为", "享界": "华为", "尊界": "华为",
    "雷军": "小米", "雷总": "小米", "SU7": "小米", "红米": "小米", "澎湃OS": "小米", "玄戒": "小米",
    "阿里巴巴": "阿里", "抖音": "字节跳动", "TikTok": "字节跳动",
    # 算力半导体
    "海力士": "SK海力士", "Hynix": "SK海力士",
    "TSMC": "台积电", "ASML": "阿斯麦", "Micron": "美光", "Broadcom": "博通",
    "超威半导体": "AMD", "Intel": "英特尔", "Qualcomm": "高通",
    "Applied Materials": "应用材料", "AMAT": "应用材料",
    "Lam Research": "泛林", "拉姆研究": "泛林", "KLA": "科磊",
    "Synopsys": "新思科技", "新思": "新思科技", "Cadence": "楷登电子",
    "Samsung Electronics": "三星电子",
    # 机器人/医药/前沿产业
    "宇树科技": "宇树", "王兴兴": "宇树", "Unitree": "宇树",
    "Boston Dynamics": "波士顿动力",
    "Eli Lilly": "礼来", "Novo Nordisk": "诺和诺德",
    "核聚变": "可控核聚变", "Starlink": "星链",
    "抗量子密码": "量子科技", "量子计算": "量子科技",
    # 宏观/指数/大宗
    "纳斯达克": "纳指", "道琼斯": "道指",
    "油价": "原油", "OPEC": "原油", "布伦特": "原油",
    "COMEX": "金价",
    "Fed": "美联储", "鲍威尔": "美联储", "Powell": "美联储",
    "FOMC": "美联储", "联邦基金利率": "美联储", "联邦公开市场委员会": "美联储",
    "人民银行": "央行", "Trump": "特朗普", "川普": "特朗普",
    "Berkshire": "巴菲特", "伯克希尔": "巴菲特",
    "Cathie Wood": "木头姐", "ARK": "木头姐", "ARKK": "木头姐",
}
_ENTITY_CANONICAL_LOWER: dict[str, str] = {
    key.casefold(): value for key, value in ENTITY_CANONICAL_MAP.items()
}


def canonical_entity_of(entity: str) -> str:
    clean = str(entity or "").strip()
    if not clean:
        return ""
    return _ENTITY_CANONICAL_LOWER.get(clean.casefold(), clean)


def canonical_entities_of(entities: list[str] | tuple[str, ...] | None) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for entity in entities or []:
        canon = canonical_entity_of(entity)
        if canon and canon not in seen:
            seen.add(canon)
            result.append(canon)
    return result


# 2026-12-09 L2 进化审 P1-6：单源负向降噪规则 + 边缘央行掩码
_PROMO_PREFIX_RE = re.compile(
    r"^\s*【(?:盘中宝|风口研报[^】]*|财联社早知道|九点特供|狙击龙虎榜|电报解读|机构调研)】"
)
_MINOR_CENTRAL_BANK_RE = re.compile(
    r"(?:墨西哥|巴西|新西兰|土耳其|印度尼西亚|印尼|澳大利亚|澳洲|加拿大|瑞典|挪威|瑞士|"
    r"菲律宾|智利|波兰|捷克|匈牙利|南非|印度|马来西亚|泰国|越南|阿根廷|哥伦比亚|秘鲁|"
    r"埃及|以色列|韩国|新加坡|俄罗斯|冰岛|丹麦|罗马尼亚)央行"
    r"|澳洲联储|澳联储|加央行|瑞央行|纽联储|韩央行"
)


_MINOR_ECONOMY_RE = re.compile(
    r"墨西哥|巴西|新西兰|土耳其|印度尼西亚|印尼|菲律宾|智利|波兰|捷克|匈牙利|"
    r"南非|马来西亚|泰国|越南|阿根廷|哥伦比亚|秘鲁|埃及|冰岛|罗马尼亚"
)
_CORE_MACRO_GUARD_RE = re.compile(
    r"中国|美国|美联储|fed|powell|鲍威尔|美股|a股|日本|日央行|欧洲|欧元区|英国|"
    r"人民币|美元|纳指|纳斯达克|标普|原油|油价|金价|黄金|稀土|关税|中美"
)
_MACRO_WORDS_RE = re.compile(r"央行|利率|通胀|降息|加息|cpi|gdp|pmi")


def _is_noise_news(title: str, detail: str) -> bool:
    """拦截高噪低价值快讯（单源收敛于 match_focus_news 入口）。"""
    raw_title = str(title or "").strip()
    if not raw_title:
        return False
    norm_title = _normalize_text(raw_title)
    # 1. 财联社付费专栏软文
    if _PROMO_PREFIX_RE.match(raw_title):
        return True
    # 2. ETF 溢价例行停牌公告（排除重大资产重组/要约收购）
    if (
        "etf" in norm_title
        and ("停牌" in norm_title or "溢价" in norm_title)
        and "重组" not in norm_title
        and "要约收购" not in norm_title
    ):
        return True
    # 3. 上市公司闲置自有资金委托理财公告
    if (
        "委托理财" in norm_title
        or "投资理财" in norm_title
        or ("闲置" in norm_title and "理财" in norm_title)
    ):
        return True
    # 4. 纯边缘小国宏观/央行口水（不含中美日欧英等核心宏观锚）
    if (
        _MINOR_ECONOMY_RE.search(norm_title)
        and _MACRO_WORDS_RE.search(norm_title)
        and not _CORE_MACRO_GUARD_RE.search(norm_title)
    ):
        return True
    return False


def _mask_minor_central_banks(normalized_text: str) -> str:
    """掩码边缘小国央行，防止裸词「央行」拉入无传导价值的边缘央行口水；
    保留中国央行/人民银行/美联储/日本央行/欧洲央行/英国央行，且不整条丢弃复合新闻。
    """
    return _MINOR_CENTRAL_BANK_RE.sub(" ", normalized_text)

# ---------------- 合集类快讯拆条（每日要闻速递/早报） ----------------
# 金十等源的合集是一条塞十几条子新闻：整条匹配会把第 N 条的公司错配到合集
# 标题上、标的片只取前 4 只、个股反查也只回合集标题。拆条后每条子新闻
# 各自走实体+信号两层过滤，标的片与反查精确到条。
_DIGEST_SPAN_RE = re.compile(r'<span class="section-news">\s*(.*?)\s*</span>', re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_DIGEST_HEADER_RE = re.compile(r"^(.{1,12})：$")
_NUMBERED_LINE_RE = re.compile(r"^\d{1,2}[.、]")


def _looks_like_digest(detail: str) -> bool:
    if _DIGEST_SPAN_RE.search(detail or ""):
        return True
    text = _TAG_RE.sub("\n", detail or "")
    numbered = [ln for ln in text.splitlines() if _NUMBERED_LINE_RE.match(ln.strip())]
    return len(numbered) >= 3


def expand_digest_items(items: list[dict]) -> list[dict]:
    """把合集快讯拆成子条目；非合集原样返回。子条目沿用合集的时间戳与原文链接。"""
    expanded: list[dict] = []
    for item in items:
        title = str(item.get("title") or "")
        detail = str(item.get("detail") or "")
        if not detail or not _looks_like_digest(detail):
            expanded.append(item)
            continue

        parent_note = f"选自「{title}」"
        sub_items: list[tuple[str, str]] = []
        if _DIGEST_SPAN_RE.search(detail):
            category = ""
            for piece in re.split(r"<br\s*/?>", detail):
                cleaned = _TAG_RE.sub("", piece).strip()
                if not cleaned:
                    continue
                header = _DIGEST_HEADER_RE.match(cleaned)
                if header:
                    category = header.group(1)
                    continue
                for sub in _DIGEST_SPAN_RE.findall(piece):
                    text = _NUMBERED_LINE_RE.sub("", _TAG_RE.sub("", sub)).strip()
                    if len(text) >= 8:
                        sub_items.append((category, text))
        else:
            for line in _TAG_RE.sub("\n", detail).splitlines():
                line = line.strip()
                if _NUMBERED_LINE_RE.match(line) and len(line) >= 8:
                    sub_items.append(("", _NUMBERED_LINE_RE.sub("", line).strip()))

        if len(sub_items) < 2:
            expanded.append(item)
            continue
        for category, text in sub_items:
            # 子条目正文必须干净（2026-09-18 P2-12）：「选自「父标题」」注记
            # 进 detail 会随 title+detail 进入两层 AND 匹配/信号层红字判定/
            # 个股反查——父标题的实体词把自身无关键词的子条整体击穿。注记
            # 挪到独立 provenance 字段仅供前端展示，不进任何匹配文本。
            expanded.append({
                **item,
                "title": text,
                "detail": "",
                "provenance": f"{parent_note}{f' · {category}' if category else ''}",
                "digest_parent": title,
            })
    return expanded
AI_EVENT_CATEGORIES = {"前沿AI", "AI算力"}


def _normalize_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value or "").casefold()
    return re.sub(r"\s+", " ", normalized).strip()


def _contains_keyword(normalized_text: str, keyword: str) -> bool:
    normalized_keyword = _normalize_text(keyword)
    if normalized_keyword.isascii():
        return re.search(
            rf"(?<![a-z0-9]){re.escape(normalized_keyword)}(?![a-z0-9])",
            normalized_text,
        ) is not None
    return normalized_keyword in normalized_text


def _matched_keywords(normalized_text: str, keywords: tuple[str, ...]) -> list[str]:
    return [keyword for keyword in keywords if _contains_keyword(normalized_text, keyword)]


def _prefer_specific_keywords(keywords: list[str]) -> list[str]:
    preferred: list[str] = []
    for keyword in keywords:
        normalized_keyword = _normalize_text(keyword)
        normalized_existing = [_normalize_text(existing) for existing in preferred]
        if any(normalized_keyword in existing for existing in normalized_existing):
            continue
        preferred = [
            existing
            for existing in preferred
            if _normalize_text(existing) not in normalized_keyword
        ]
        preferred.append(keyword)
    return preferred


def classify_news_item(
    title: str,
    detail: str = "",
    *,
    pre_stock_hits: list[dict] | None = None,
) -> dict | None:
    """2026-12-20 拍板（财经快讯 Step 1）：软打标分类器。

    - 明确噪声（_is_noise_news）仍在入口拦截并返回 None；
    - 两层 AND 白名单降级为软标签 is_focus（默认盯盘/故事流仍保持高密度），
      不再剥夺未命中信号词的个股公告/澄清/新题材的入库权；
    - 同步产出单源 risk_tags、direction 与 stock_hits。
    """
    if _is_noise_news(title, detail):
        return None
    clean_title = str(title or "").strip()
    clean_detail = _strip_title_echo(str(detail or "").strip())
    full_text = f"{clean_title} {clean_detail}".strip()
    normalized_text = _normalize_text(full_text)
    if not normalized_text:
        return None
    entity_text = _mask_minor_central_banks(normalized_text)

    matched_entities: list[str] = []
    matched_categories: list[str] = []
    # A股公司层优先：公司新闻的归类以公司为准，不被宏观词抢走
    company_hits = find_company_hits(full_text)
    if pre_stock_hits:
        normalized_pre = _normalize_stock_hits_list(pre_stock_hits)
        seen_syms = {_bare_symbol(h.get("ts_code") or "") for h in company_hits}
        for pre in normalized_pre:
            sym = _bare_symbol(pre.get("ts_code") or "")
            if sym and sym not in seen_syms:
                seen_syms.add(sym)
                company_hits.append(pre)
    if company_hits:
        matched_categories.append("A股公司")
        matched_entities.extend(hit["name"] for hit in company_hits if hit.get("name"))
    for category, keywords in ENTITY_GROUPS:
        matches = _matched_keywords(entity_text, keywords)
        if matches:
            matched_categories.append(category)
            matched_entities.extend(matches)

    matched_signals = _matched_keywords(normalized_text, SIGNAL_KEYWORDS)
    dedup_entities = _prefer_specific_keywords(list(dict.fromkeys(matched_entities)))
    dedup_signals = _prefer_specific_keywords(list(dict.fromkeys(matched_signals)))
    is_focus = bool(dedup_entities and dedup_signals)
    risk_tags, direction = classify_risk_and_direction(clean_title, clean_detail)
    return {
        "matched_entities": dedup_entities,
        "matched_signals": dedup_signals,
        "category": matched_categories[0] if matched_categories else "普通快讯",
        "is_focus": is_focus,
        "risk_tags": risk_tags,
        "direction": direction,
        "stock_hits": company_hits,
    }


def match_focus_news(title: str, detail: str) -> dict | None:
    """Return rule evidence only when both entity and signal layers match.

    实体层包含 A股公司层：直接点名上市公司即实体命中（A股工作台里公司新闻
    最可操作）。券商策略观点类若无动作信号词仍会被信号层拦下。
    """
    classified = classify_news_item(title, detail)
    if not classified or not classified["is_focus"]:
        return None
    return {
        "matched_entities": classified["matched_entities"],
        "matched_signals": classified["matched_signals"],
        "category": classified["category"],
    }


def _normalized_title_key(title: str) -> str:
    return re.sub(r"[\W_]+", "", _normalize_text(title))


# ---------------- A股标的命中：快讯→个股复盘工作区的最后一步 ----------------
# 实体层只到「板块/公司关键词」，点不进具体标的。这里用 tushare 全市场名单
# （_get_stock_list，24h 缓存）建 公司名→ts_code 别名词典，标题/正文直接命中
# 公司名的条目携带 stock_hits，前端渲染成可点标的片。词典构建失败（网络/token）
# 时静默降级为无标的片，不影响快讯本身。
_STOCK_ALIAS_MAP: dict[str, str] = {}
_STOCK_ALIAS_RE: re.Pattern[str] | None = None
_STOCK_ALIAS_FAILED_AT = 0.0
_STOCK_ALIAS_RETRY_SECONDS = 600.0
_STOCK_ALIAS_LOCK = threading.Lock()

# 名字本身是高频常用词的 A股公司：出现≠在说这家公司（AI 新闻满篇“机器人”、
# 光伏新闻满篇“太阳能”、宏观新闻“驱动力”、视频模型“数字人”、发证“数字认证”），
# 命中即误标，宁可漏掉也不给误导性标的片（2026-12-09 L2 进化审 P0-4 扩充）
_GENERIC_STOCK_NAMES = {"机器人", "太阳能", "驱动力", "数字人", "数字认证"}


def _build_stock_aliases() -> tuple[dict[str, str], re.Pattern[str] | None]:
    global _STOCK_ALIAS_MAP, _STOCK_ALIAS_RE, _STOCK_ALIAS_FAILED_AT
    with _STOCK_ALIAS_LOCK:
        if _STOCK_ALIAS_RE is not None:
            return _STOCK_ALIAS_MAP, _STOCK_ALIAS_RE
        if time.time() - _STOCK_ALIAS_FAILED_AT < _STOCK_ALIAS_RETRY_SECONDS:
            return {}, None
        try:
            from tushare_client import _get_stock_list

            df = _get_stock_list()
            aliases: dict[str, str] = {}
            for ts_code, name in zip(df["ts_code"], df["name"]):
                clean = str(name).strip()
                # 长度≥3 过滤两字歧名词；同名保留首个（ts_code 唯一，名称冲突罕见）
                if len(clean) < 3 or clean in _GENERIC_STOCK_NAMES or clean in aliases:
                    continue
                aliases[clean] = str(ts_code)
            # 最长优先编译成单遍正则：防止短公司名吞掉长名的子串
            pattern = re.compile("|".join(
                re.escape(name) for name in sorted(aliases, key=len, reverse=True)
            ))
            _STOCK_ALIAS_MAP, _STOCK_ALIAS_RE = aliases, pattern
        except Exception as exc:
            logger.warning("stock_alias_build_failed err=%s", exc)
            _STOCK_ALIAS_FAILED_AT = time.time()
        return _STOCK_ALIAS_MAP, _STOCK_ALIAS_RE


def attach_stock_hits(items: list[dict], limit: int = 4) -> list[dict]:
    """给命中条目标注文中直接出现的 A股公司（stock_hits=[{ts_code,name}]）。

    只做直接命名匹配——新闻里写了哪家公司就标哪家，不猜产业链代理
    （英伟达的新闻不会硬挂中际旭创）。T0 法定公告预填的权威证券代码
    与词典命中合并保留，防止被短简称/冷启动词典覆盖清空。
    """
    for item in items:
        found = find_company_hits(
            f"{item.get('title') or ''} {item.get('detail') or ''}", limit
        )
        existing = _normalize_stock_hits_list(item.get("stock_hits") or [])
        if str(item.get("source_tier") or "T1") == "T0" and existing:
            merged: list[dict] = list(existing)
            seen = {_bare_symbol(h.get("ts_code") or "") for h in merged}
            for h in found:
                sym = _bare_symbol(h.get("ts_code") or "")
                if sym and sym not in seen and len(merged) < limit:
                    seen.add(sym)
                    merged.append(h)
            item["stock_hits"] = merged[:limit]
        elif found:
            item["stock_hits"] = found
        elif existing:
            item["stock_hits"] = existing[:limit]
        else:
            item["stock_hits"] = []
    return items


def find_company_hits(text: str, limit: int = 4) -> list[dict]:
    """标题/正文里直接命名的 A股公司（最长优先词典单遍匹配）。"""
    aliases, pattern = _build_stock_aliases()
    if not aliases or pattern is None:
        return []
    hits: list[dict] = []
    seen: set[str] = set()
    for match in pattern.finditer(text):
        name = match.group(0)
        ts_code = aliases.get(name, "")
        if ts_code and ts_code not in seen:
            seen.add(ts_code)
            hits.append({"ts_code": ts_code, "name": name})
            if len(hits) >= limit:
                break
    return hits


def _event_key(title: str, matched_entities: list[str], matched_signals: list[str]) -> str:
    cleaned = unicodedata.normalize("NFKC", title or "").strip()
    cleaned = re.sub(
        r"^(?:财联社|金十数据|华尔街见闻)?\s*\d{1,2}月\d{1,2}日(?:电|讯)?[，,:：\s]*",
        "",
        cleaned,
    )
    separator = re.search(r"表示|指出|宣布|称[，,:：]|[：:]", cleaned)
    if separator:
        subject = cleaned[:separator.start()].strip(" ，,:：")
        normalized_subject = _normalize_text(subject)
        has_entity = any(_contains_keyword(normalized_subject, entity) for entity in matched_entities)
        has_signal = any(_contains_keyword(normalized_subject, signal) for signal in matched_signals)
        if 2 <= len(subject) <= 24 and has_entity and not has_signal:
            return f"subject:{_normalized_title_key(subject)}"
    return f"title:{_normalized_title_key(cleaned)}"


_TITLE_PREFIX_RE = re.compile(
    r"^(?:(?:财联社|金十数据|华尔街见闻)\s*\d{1,2}月\d{1,2}日(?:电|讯)?[，,:：\s]*"
    r"|\d+天\d+板\s*|\d+连板\s*)"
)


def _strip_title_prefix(title: str) -> str:
    cleaned = unicodedata.normalize("NFKC", title or "").strip()
    while True:
        updated = _TITLE_PREFIX_RE.sub("", cleaned).strip()
        if updated == cleaned:
            break
        cleaned = updated
    return cleaned


def _title_bigrams(title: str) -> set[str]:
    norm = re.sub(r"[\W_]+", "", _normalize_text(_strip_title_prefix(title)))
    if len(norm) < 2:
        return {norm} if norm else set()
    return {norm[idx:idx + 2] for idx in range(len(norm) - 1)}


def _title_bigram_jaccard(title_a: str, title_b: str) -> float:
    grams_a = _title_bigrams(title_a)
    grams_b = _title_bigrams(title_b)
    if not grams_a or not grams_b:
        return 0.0
    inter = len(grams_a & grams_b)
    union = len(grams_a | grams_b)
    return inter / union if union else 0.0


def _same_ai_event(current: dict, previous: dict) -> bool:
    if current.get("category") not in AI_EVENT_CATEGORIES or current.get("category") != previous.get("category"):
        return False
    cur_ents = set(canonical_entities_of(current.get("matched_entities") or []))
    prev_ents = set(canonical_entities_of(previous.get("matched_entities") or []))
    if not cur_ents.intersection(prev_ents):
        return False
    if not set(current.get("matched_signals") or []).intersection(previous.get("matched_signals") or []):
        return False
    current_ts = current.get("timestamp")
    previous_ts = previous.get("timestamp")
    if current_ts and previous_ts and abs(current_ts - previous_ts) > 30 * 60 * 1000:
        return False
    return True


def _is_same_clustered_event(current: dict, previous: dict) -> bool:
    """2026-12-09 L2 进化审 P1-7：跨源/跨轮同一事件聚簇判定。

    硬前提：30 分钟窗口内 + 共享至少一个 canonical 主实体（合集不同子条豁免）。
    满足任一即判为同一事件：
    1) _same_ai_event（canonical 实体 + 信号交集）；
    2) 去前缀标题字符 2-gram Jaccard ≥ 0.42（覆盖改写/加连板前缀的跨源重复）；
    3) 同属 AI 类别且 15 分钟内且标题 2-gram Jaccard ≥ 0.20（覆盖谷歌/MIT 换词电报）。
    """
    # T0 法定公告不与 T1 媒体电报聚簇互吞，确保 T0 证据可独立展示并挂载为 t0_filings
    cur_tier = str(current.get("source_tier") or "T1")
    prev_tier = str(previous.get("source_tier") or "T1")
    if cur_tier != prev_tier:
        return False
    if current.get("digest_parent") and previous.get("digest_parent"):
        if current.get("digest_parent") == previous.get("digest_parent"):
            return _title_bigram_jaccard(str(current.get("title") or ""), str(previous.get("title") or "")) >= 0.65
    cur_ts = float(current.get("timestamp") or 0)
    prev_ts = float(previous.get("timestamp") or 0)
    if cur_ts and prev_ts and abs(cur_ts - prev_ts) > _SUBJECT_EVENT_WINDOW_MS:
        return False
    cur_canon = set(canonical_entities_of(current.get("matched_entities") or []))
    prev_canon = set(canonical_entities_of(previous.get("matched_entities") or []))
    shared_canon = cur_canon.intersection(prev_canon)
    if not shared_canon:
        return False
    if _same_ai_event(current, previous):
        return True
    sim = _title_bigram_jaccard(str(current.get("title") or ""), str(previous.get("title") or ""))
    if sim >= 0.42:
        return True
    # 同聚焦事件（共享 ≥2 个主实体且非泛化大盘综述，如 谷歌+量子科技）
    if len(shared_canon) >= 2 and len(cur_canon) <= 3 and len(prev_canon) <= 3:
        return True
    if (
        current.get("category") in AI_EVENT_CATEGORIES
        and current.get("category") == previous.get("category")
        and (not cur_ts or not prev_ts or abs(cur_ts - prev_ts) <= 15 * 60 * 1000)
        and sim >= 0.15
    ):
        return True
    return False


def _corroborating_sources_of(item: dict) -> list[str]:
    sources: list[str] = []
    for raw in [item.get("source"), *(item.get("corroborating_sources") or [])]:
        clean = str(raw or "").strip()
        if clean and clean not in sources:
            sources.append(clean)
    return sources


def _merge_clustered_evidence(primary: dict, incoming: dict) -> dict:
    """将同事件的新条目证据并入主条目：保留关键标的/板块/实体/信号、原生重要级、序列号与多源首发归因。"""
    merged = dict(primary)
    if not merged.get("detail") and incoming.get("detail"):
        merged["detail"] = incoming["detail"]
    # 原生重要级取簇内最高值
    merged["importance_level"] = max(
        int(merged.get("importance_level") or 0),
        int(incoming.get("importance_level") or 0),
    )
    if str(incoming.get("source_tier") or "T1") == "T0" or str(merged.get("source_tier") or "T1") == "T0":
        merged["source_tier"] = "T0"
    else:
        merged["source_tier"] = "T1"
    # 增量游标取簇内最大入库序列号（确保新增印证源也能通过 since_seq 推送更新）
    p_seq = int(merged.get("seq") or merged.get("id") or 0)
    i_seq = int(incoming.get("seq") or incoming.get("id") or 0)
    if max(p_seq, i_seq) > 0:
        merged["seq"] = max(p_seq, i_seq)
    merged["matched_entities"] = _prefer_specific_keywords(
        list(dict.fromkeys([*(merged.get("matched_entities") or []), *(incoming.get("matched_entities") or [])]))
    )
    merged["matched_signals"] = _prefer_specific_keywords(
        list(dict.fromkeys([*(merged.get("matched_signals") or []), *(incoming.get("matched_signals") or [])]))
    )
    # 合并 stock_hits（按 ts_code 去重，防 stock_news 反查丢命中）
    hits_by_code: dict[str, dict] = {}
    for hit in [*(merged.get("stock_hits") or []), *(incoming.get("stock_hits") or [])]:
        code = str((hit or {}).get("ts_code") or "")
        if code and code not in hits_by_code:
            hits_by_code[code] = hit
    if hits_by_code:
        merged["stock_hits"] = list(hits_by_code.values())
    # 合并 board_hits（按 board_code 去重）
    boards_by_code: dict[str, dict] = {}
    for hit in [*(merged.get("board_hits") or []), *(incoming.get("board_hits") or [])]:
        bcode = str((hit or {}).get("board_code") or "")
        if bcode and bcode not in boards_by_code:
            boards_by_code[bcode] = hit
    if boards_by_code:
        merged["board_hits"] = list(boards_by_code.values())
    # 合并 risk_tags
    risk_tags = list(dict.fromkeys([*(merged.get("risk_tags") or []), *(incoming.get("risk_tags") or [])]))
    if risk_tags:
        merged["risk_tags"] = risk_tags
    # 合并东财 stockList（保留编辑标注板块码）
    stock_list = list(dict.fromkeys([*(merged.get("stockList") or []), *(incoming.get("stockList") or [])]))
    if stock_list:
        merged["stockList"] = stock_list
    sources = list(dict.fromkeys([*_corroborating_sources_of(merged), *_corroborating_sources_of(incoming)]))
    if len(sources) >= 2:
        merged["corroborating_sources"] = sources
    elif sources:
        merged.setdefault("corroborating_sources", sources)

    # 2026-12-20 P1：保留簇内每个成员源的 (source, timestamp, first_seen, seq) 以计算首发源与传播时滞
    def _members_of(entry: dict) -> list[dict]:
        existing_members = entry.get("_cluster_members")
        if isinstance(existing_members, list) and existing_members:
            return list(existing_members)
        src = str(entry.get("source") or "").strip()
        if not src:
            return []
        return [{
            "source": src,
            "timestamp": float(entry.get("timestamp") or 0),
            "first_seen": float(entry.get("first_seen") or entry.get("timestamp") or 0),
            "seq": int(entry.get("seq") or entry.get("id") or 0),
        }]

    members = _members_of(merged) + _members_of(incoming)
    merged["_cluster_members"] = members
    return merged


def _finalize_cluster_attribution(item: dict) -> dict:
    """将 _cluster_members 归约为公开字段 first_mover_source / first_mover_ts / corroboration_lag_sec。"""
    members = item.pop("_cluster_members", None)
    if not isinstance(members, list) or not members:
        src = str(item.get("source") or "").strip()
        if src:
            item.setdefault("first_mover_source", src)
            ts_val = float(item.get("timestamp") or 0)
            if ts_val > 0:
                item.setdefault("first_mover_ts", ts_val)
        return item

    # 按客观发布时间优先、系统发现时间次之、入库序号再次之选出首发源
    def _sort_key(m: dict) -> tuple[float, float, int]:
        ts_v = float(m.get("timestamp") or 0)
        fs_v = float(m.get("first_seen") or 0)
        return (
            ts_v if ts_v > 0 else float("inf"),
            fs_v if fs_v > 0 else float("inf"),
            int(m.get("seq") or 0),
        )

    ordered = sorted(members, key=_sort_key)
    first = ordered[0]
    first_src = str(first.get("source") or item.get("source") or "").strip()
    first_ts = float(first.get("timestamp") or first.get("first_seen") or 0)
    if first_src:
        item["first_mover_source"] = first_src
    if first_ts > 0:
        item["first_mover_ts"] = first_ts
    member_ids = sorted({int(m.get("seq") or 0) for m in ordered if int(m.get("seq") or 0) > 0})
    if len(member_ids) >= 2:
        item["member_ids"] = member_ids

    # 跨源印证时滞：按各独立来源各自最早到达时间计算最大传播跨度（秒）
    per_source_ts: dict[str, float] = {}
    per_source_fs: dict[str, float] = {}
    for m in ordered:
        s = str(m.get("source") or "").strip()
        if not s:
            continue
        ts_v = float(m.get("timestamp") or 0)
        fs_v = float(m.get("first_seen") or ts_v or 0)
        if ts_v > 0 and (s not in per_source_ts or ts_v < per_source_ts[s]):
            per_source_ts[s] = ts_v
        if fs_v > 0 and (s not in per_source_fs or fs_v < per_source_fs[s]):
            per_source_fs[s] = fs_v

    if len(per_source_ts) >= 2:
        spread_ms = max(per_source_ts.values()) - min(per_source_ts.values())
        if spread_ms <= 0 and len(per_source_fs) >= 2:
            fs_spread = max(per_source_fs.values()) - min(per_source_fs.values())
            # 仅在 30 分钟事件窗内的发现时滞才视为传播跨度，排除历史重抓/迁移造成的跨小时伪时滞
            if 0 <= fs_spread <= _SUBJECT_EVENT_WINDOW_MS:
                spread_ms = fs_spread
        if 0 <= spread_ms <= _SUBJECT_EVENT_WINDOW_MS:
            item["corroboration_lag_sec"] = max(0, int(round(spread_ms / 1000.0)))
    elif len(per_source_fs) >= 2:
        fs_spread = max(per_source_fs.values()) - min(per_source_fs.values())
        if 0 <= fs_spread <= _SUBJECT_EVENT_WINDOW_MS:
            item["corroboration_lag_sec"] = max(0, int(round(fs_spread / 1000.0)))
    return item


def _strip_title_echo(detail: str) -> str:
    """剥掉详情开头的【标题】回显段。

    东财 7x24 的 summary 常以【标题】开头，编辑改题重发后（如「安抚」→
    「出手安抚」）回显段与标题字段不再逐字相等，精确前缀剥除会失效——
    这里改成通用规则：开头是【且 60 字内有】，剥掉整段。
    """
    text = str(detail or "").strip()
    if text.startswith("【"):
        end = text.find("】")
        if 0 < end <= 60:
            return text[end + 1:].strip()
    return text


def _detail_head_key(item: dict) -> str:
    """正文主体指纹：剥回显段后取前 60 个规范字符，用于识别改题重发。"""
    head = _strip_title_echo(str(item.get("detail") or ""))[:60]
    return _normalized_title_key(head)


def _same_story(current: dict, previous: dict) -> bool:
    """同源、半小时窗口内、正文主体一致的重复推送（东财改题重发）。

    只看正文不看标题：改题（±几个字）不该让同一条新闻进两次列表。
    正文太短（指纹<12 字符）时误伤风险高，不判重。
    合集拆条子项的正文都是同一条「选自合集」注记，不代表各自故事主体：
    指纹必然相同，走此判重会把同一合集里第二条及以后的命中子新闻误吞
    （two_layer_v4 扩容后单条合集多条命中成为常态）。
    """
    if current.get("digest_parent") or previous.get("digest_parent"):
        return False
    if str(current.get("source") or "") != str(previous.get("source") or ""):
        return False
    current_ts = max(current.get("timestamp") or 0, current.get("first_seen") or 0)
    previous_ts = max(previous.get("timestamp") or 0, previous.get("first_seen") or 0)
    if current_ts and previous_ts and abs(current_ts - previous_ts) > 30 * 60 * 1000:
        return False
    head = _detail_head_key(current)
    if len(head) < 12:
        return False
    return head == _detail_head_key(previous)


def filter_focus_items(items: list[dict]) -> list[dict]:
    """Keep two-layer matches and collapse cross-source duplicates into corroborated events.

    合集先拆条（expand_digest_items）：子新闻各自判实体/信号，命中的进池。
    """
    focused: list[dict] = []
    seen_index: dict[str, int] = {}
    for item in expand_digest_items(sorted(items, key=lambda value: value.get("timestamp", 0), reverse=True)):
        title = str(item.get("title") or "").strip()
        match = match_focus_news(title, str(item.get("detail") or ""))
        title_key = _event_key(title, match["matched_entities"], match["matched_signals"]) if match else ""
        if not match or not title_key:
            continue
        focused_item = {**item, **match}
        if title_key in seen_index:
            idx = seen_index[title_key]
            focused[idx] = _merge_clustered_evidence(focused[idx], focused_item)
            continue
        cluster_idx = next(
            (
                idx
                for idx, previous in enumerate(focused)
                if _is_same_clustered_event(focused_item, previous)
                or _same_story(focused_item, previous)
            ),
            None,
        )
        if cluster_idx is not None:
            focused[cluster_idx] = _merge_clustered_evidence(focused[cluster_idx], focused_item)
            continue
        seen_index[title_key] = len(focused)
        focused.append(focused_item)
    return [_finalize_cluster_attribution(it) for it in focused]


def _history_freshness_ms(item: dict) -> float:
    return max(item.get("timestamp") or 0, item.get("first_seen") or 0)


_HISTORY_LOADED_PATH: Path | None = None


def _load_history() -> None:
    """启动时从磁盘恢复历史池，重启后命中条目不丢失。

    2026-09-23 审查 P1-H：主文件若因崩溃留下截断 JSON（旧版非原子写），
    解析失败时先尝试 .bak 恢复；恢复成功后由下一次 _save_history_locked
    回写主文件。.bak 由保存路径在每次成功落盘前滚动生成。
    2026-10-17 盘中快讯审查：替换 _history 必须持 _HISTORY_LOCK。
    2026-12-09 L2 进化审 P0-3：按路径+mtime_ns 轻量跳过重复读盘，
    磁盘未变且内存非空时零 JSON 解析开销。
    """
    global _history, _HISTORY_MTIME_NS, _HISTORY_LOADED_PATH
    try:
        st = _HISTORY_PATH.stat()
    except FileNotFoundError:
        return
    with _HISTORY_LOCK:
        if (
            _history
            and _HISTORY_LOADED_PATH == _HISTORY_PATH
            and _HISTORY_MTIME_NS == st.st_mtime_ns
        ):
            return
    try:
        payload = json.loads(_HISTORY_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    except Exception as exc:
        logger.warning("news_history_load_failed err=%s", exc)
        try:
            payload = json.loads(_HISTORY_BACKUP_PATH.read_text(encoding="utf-8"))
            logger.warning("news_history_recovered_from_backup")
        except FileNotFoundError:
            return
        except Exception as bak_exc:
            logger.warning("news_history_backup_load_failed err=%s", bak_exc)
            return
    if isinstance(payload, dict):
        restored = {
            str(key): item for key, item in payload.items() if isinstance(item, dict)
        }
        with _HISTORY_LOCK:
            _history = restored
            _HISTORY_LOADED_PATH = _HISTORY_PATH
            _HISTORY_MTIME_NS = st.st_mtime_ns


def _save_history_locked() -> None:
    """原子落盘（调用方须持 _HISTORY_LOCK）。

    2026-09-23 审查 P1-H：旧版 write_text 直接覆盖，写入中途被杀会留下
    截断 JSON，下次启动解析失败即全量历史蒸发。改为：先把当前有效文件
    滚动为 .bak，再写同目录临时文件后 os.replace 原子替换——崩溃窗口内
    最坏丢最后一轮增量，主文件永远完整。
    """
    import os
    import tempfile

    global _HISTORY_MTIME_NS, _HISTORY_LOADED_PATH
    try:
        if _HISTORY_PATH.exists():
            _HISTORY_BACKUP_PATH.write_bytes(_HISTORY_PATH.read_bytes())
        fd, tmp_path = tempfile.mkstemp(
            dir=str(_HISTORY_PATH.parent), prefix=".news_history.", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(_history, handle, ensure_ascii=False)
            os.replace(tmp_path, _HISTORY_PATH)
            try:
                _HISTORY_MTIME_NS = _HISTORY_PATH.stat().st_mtime_ns
                _HISTORY_LOADED_PATH = _HISTORY_PATH
            except OSError:
                pass
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
    except Exception as exc:
        logger.warning("news_history_save_failed err=%s", exc)


def _use_legacy_history_store() -> bool:
    """兼容旧单测：仅当调用方显式重定向 _HISTORY_PATH 或注入 _history 时走内存/JSON 旧通道。"""
    return _HISTORY_PATH != _DEFAULT_HISTORY_PATH or bool(_history)


def _bare_symbol(code: str) -> str:
    clean = str(code or "").strip().upper()
    clean = re.sub(r"^(?:SH|SZ|BJ)", "", clean)
    return clean.split(".")[0]


def _content_hash(title: str, detail: str) -> str:
    payload = f"{_normalize_text(title)}|{_normalize_text(_strip_title_echo(detail))}"
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]


def _db_dedup_key(item: dict) -> str:
    """2026-12-20 拍板：SQLite 精确去重键（严禁用 subject: 作为入库唯一键防有损覆盖）。"""
    source = str(item.get("source") or "").strip()
    title = str(item.get("title") or "").strip()
    digest_parent = str(item.get("digest_parent") or "").strip()
    source_item_id = str(item.get("source_item_id") or "").strip()
    title_key = _normalized_title_key(title)
    pub_day = str(item.get("pub_date") or "")[:10]
    if not pub_day:
        ts = float(item.get("timestamp") or 0)
        pub_day = str(int(ts // 86400000)) if ts > 0 else "0"
    if digest_parent:
        # 携带日期与父源 ID，防止不同日期同名合集的子项碰撞覆盖（Codex 盲审 P2）
        return f"digest:{source}|day:{pub_day}|id:{source_item_id}|{_normalized_title_key(digest_parent)[:24]}|{title_key}"
    if source_item_id:
        return f"src:{source}|id:{source_item_id}"
    return f"src:{source}|day:{pub_day}|title:{title_key}"


def _json_loads_list(raw: str | list | None) -> list:
    if isinstance(raw, list):
        return list(raw)
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except Exception:
        return []


def _normalize_stock_hits_list(raw_hits: list | None) -> list[dict]:
    hits: list[dict] = []
    seen: set[str] = set()
    for entry in raw_hits or []:
        if isinstance(entry, dict):
            ts_code = str(entry.get("ts_code") or entry.get("symbol") or "").strip()
            name = str(entry.get("name") or "").strip()
        else:
            ts_code = str(entry or "").strip()
            name = ""
        sym = _bare_symbol(ts_code)
        if not sym or sym in seen:
            continue
        seen.add(sym)
        hits.append({"ts_code": ts_code or sym, "name": name})
    return hits


def _sync_stock_links_conn(conn: sqlite3.Connection, news_id: int, stock_hits: list[dict]) -> None:
    """与 news_items.stock_hits 保持 1:1 严格同步：先清陈旧映射再写当前集合，防上游改稿残留幽灵关联。"""
    normalized = _normalize_stock_hits_list(stock_hits)
    current_syms = {_bare_symbol(hit.get("ts_code") or "") for hit in normalized}
    current_syms.discard("")
    if not current_syms:
        conn.execute("DELETE FROM news_stock_links WHERE news_id = ?", (news_id,))
        return
    placeholders = ",".join("?" for _ in current_syms)
    conn.execute(
        f"DELETE FROM news_stock_links WHERE news_id = ? AND symbol NOT IN ({placeholders})",
        [news_id, *sorted(current_syms)],
    )
    for hit in normalized:
        sym = _bare_symbol(hit.get("ts_code") or "")
        if not sym:
            continue
        conn.execute(
            """INSERT INTO news_stock_links (symbol, news_id, ts_code, name)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(symbol, news_id) DO UPDATE SET
                 ts_code = CASE WHEN excluded.ts_code != '' THEN excluded.ts_code ELSE news_stock_links.ts_code END,
                 name = CASE WHEN excluded.name != '' THEN excluded.name ELSE news_stock_links.name END""",
            (sym, news_id, str(hit.get("ts_code") or sym), str(hit.get("name") or "")),
        )


def _filter_superseded_revisions_conn(
    conn: sqlite3.Connection,
    items: list[dict],
    upper_ms: float | None = None,
    *,
    inclusive: bool = True,
) -> list[dict]:
    """双时态修订过滤：剔除在可见时间上界内已被同 (source, source_item_id) 新修订版取代的旧版本行。

    合集子项（digest_parent 非空）共享父级 source_item_id，绝不参与互替。
    """
    if not items:
        return items
    sids = sorted({
        str(it.get("source_item_id") or "").strip()
        for it in items
        if it.get("source_item_id") and not it.get("digest_parent")
    })
    if not sids:
        return items
    latest_by_key: dict[tuple[str, str], tuple[float, int]] = {}
    op = "<=" if inclusive else "<"
    for offset in range(0, len(sids), 500):
        chunk = sids[offset:offset + 500]
        placeholders = ",".join("?" for _ in chunk)
        params: list = list(chunk)
        time_clause = ""
        if upper_ms is not None:
            time_clause = (
                f" AND timestamp > 0 AND timestamp {op} ?"
                f" AND (CASE WHEN first_seen > 0 THEN first_seen ELSE timestamp END) {op} ?"
            )
            params.extend([float(upper_ms), float(upper_ms)])
        rows = conn.execute(
            f"""SELECT source, source_item_id, id, first_seen
                FROM news_items
                WHERE digest_parent = '' AND source_item_id IN ({placeholders}){time_clause}""",
            params,
        ).fetchall()
        for row in rows:
            key = (str(row["source"] or ""), str(row["source_item_id"] or ""))
            rank = (float(row["first_seen"] or 0), int(row["id"]))
            if key not in latest_by_key or rank > latest_by_key[key]:
                latest_by_key[key] = rank

    kept: list[dict] = []
    for it in items:
        sid = str(it.get("source_item_id") or "").strip()
        if not sid or it.get("digest_parent"):
            kept.append(it)
            continue
        latest = latest_by_key.get((str(it.get("source") or ""), sid))
        if latest is None or int(it.get("id") or 0) == latest[1]:
            kept.append(it)
    return kept


def _upsert_item_conn(conn: sqlite3.Connection, item: dict, now_ms: float) -> int | None:
    """无损写入 SQLite（2026-12-20 双时态不可变修订设计，解决 Codex 盲审 P1-1/P1-2/P2-2）：

    - 重复轮询（规范标题+正文一致，或同标题且新推正文为空的摘要回显）→ 原地幂等保真，不新建版本；
    - 同 (source, source_item_id) 发生实质改稿（改标题或正文变化，含长中标改为短「公司未中标」/晚间补澄清）
      → 保留旧版本行不可变（历史时点回放零漂移），追加新修订行 `dedup_key|rev:<hash>` 且以本次 `now_ms`
      为 `first_seen`、纯按新文本独立重算 `is_focus`/`risk_tags`/`direction`/`stock_hits`。
    """
    title = str(item.get("title") or "").strip()
    if not title:
        return None
    detail = _strip_title_echo(str(item.get("detail") or "").strip())
    base_dedup_key = _db_dedup_key(item)
    source = str(item.get("source") or "").strip()
    source_item_id = str(item.get("source_item_id") or "").strip()
    url = str(item.get("url") or "").strip()
    pub_date = str(item.get("pub_date") or "").strip()
    ts_ms = float(item.get("timestamp") or 0)
    first_seen = float(item.get("first_seen") or 0) or now_ms
    provenance = str(item.get("provenance") or "").strip()
    digest_parent = str(item.get("digest_parent") or "").strip()
    category = str(item.get("category") or "普通快讯").strip() or "普通快讯"
    is_focus = 1 if item.get("is_focus") else 0
    direction = str(item.get("direction") or "neutral").strip() or "neutral"
    matched_entities = list(item.get("matched_entities") or [])
    matched_signals = list(item.get("matched_signals") or [])
    risk_tags = list(item.get("risk_tags") or [])
    stock_hits = _normalize_stock_hits_list(item.get("stock_hits") or [])
    board_hits = list(item.get("board_hits") or [])
    stock_list = list(dict.fromkeys(str(x) for x in (item.get("stockList") or []) if x))
    corr_sources = _corroborating_sources_of(item)
    filter_ver = str(item.get("filter_version") or FILTER_VERSION)
    importance_level = max(0, int(item.get("importance_level") or 0))
    source_tier = str(item.get("source_tier") or "T1").strip().upper() or "T1"
    if source_tier not in ("T0", "T1"):
        source_tier = "T1"
    content_hash = _content_hash(title, detail)

    # 查找该来源记录的当前最新版本行（非合集且有 source_item_id 按 (source, source_item_id) 找最新；否则按 dedup_key）
    latest_existing = None
    if source_item_id and not digest_parent:
        latest_existing = conn.execute(
            """SELECT id, dedup_key, content_hash, source_item_id, title, detail, url, pub_date,
                      timestamp, first_seen, stock_hits, board_hits, stock_list, corroborating_sources,
                      importance_level, source_tier
               FROM news_items
               WHERE digest_parent = '' AND source = ? AND source_item_id = ?
               ORDER BY first_seen DESC, id DESC LIMIT 1""",
            (source, source_item_id),
        ).fetchone()
    if latest_existing is None:
        latest_existing = conn.execute(
            """SELECT id, dedup_key, content_hash, source_item_id, title, detail, url, pub_date,
                      timestamp, first_seen, stock_hits, board_hits, stock_list, corroborating_sources,
                      importance_level, source_tier
               FROM news_items WHERE dedup_key = ?""",
            (base_dedup_key,),
        ).fetchone()

    dedup_key = base_dedup_key
    if latest_existing is not None:
        old_title = str(latest_existing["title"] or "")
        old_detail = str(latest_existing["detail"] or "")
        same_title = _normalize_text(title) == _normalize_text(old_title)
        same_detail = _normalize_text(detail) == _normalize_text(old_detail)
        # 1) 完全相同复抓，或同标题但新推无正文的低信息量回显：原地仅补齐空元数据，不动正文/标签/first_seen
        if same_title and (same_detail or (not detail and bool(old_detail))):
            news_id = int(latest_existing["id"])
            old_first_seen = float(latest_existing["first_seen"] or 0)
            eff_first_seen = (
                old_first_seen
                if (old_first_seen > 0 and old_first_seen <= first_seen)
                else first_seen
            )
            old_stock_hits = _normalize_stock_hits_list(_json_loads_list(latest_existing["stock_hits"]))
            eff_stock_hits = old_stock_hits or stock_hits
            eff_board_hits = _json_loads_list(latest_existing["board_hits"]) or board_hits
            eff_stock_list = _json_loads_list(latest_existing["stock_list"]) or stock_list
            old_corr = _json_loads_list(latest_existing["corroborating_sources"])
            eff_corr = corr_sources if len(corr_sources) > len(old_corr) else old_corr
            eff_imp = max(int(latest_existing["importance_level"] or 0), importance_level)
            eff_tier = "T0" if (str(latest_existing["source_tier"] or "T1") == "T0" or source_tier == "T0") else "T1"
            conn.execute(
                """UPDATE news_items SET
                       url = CASE WHEN url = '' THEN ? ELSE url END,
                       pub_date = CASE WHEN pub_date = '' THEN ? ELSE pub_date END,
                       first_seen = ?,
                       stock_hits = ?,
                       board_hits = ?,
                       stock_list = ?,
                       corroborating_sources = ?,
                       importance_level = ?,
                       source_tier = ?
                   WHERE id = ?""",
                (
                    url, pub_date, eff_first_seen,
                    json.dumps(eff_stock_hits, ensure_ascii=False),
                    json.dumps(eff_board_hits, ensure_ascii=False),
                    json.dumps(eff_stock_list, ensure_ascii=False),
                    json.dumps(eff_corr, ensure_ascii=False),
                    eff_imp,
                    eff_tier,
                    news_id,
                ),
            )
            if eff_stock_hits:
                _sync_stock_links_conn(conn, news_id, eff_stock_hits)
            return news_id

        # 2) 实质修订（改标题或正文变化，含长中标更正为短「公司未中标」/晚间补写澄清/A→B→C→B 回滚）：
        #    保留旧行不可变，追加新修订行（仅当 latest_existing 已是同内容才复用，历史旧版绝不阻断回滚新行）
        first_seen = max(float(latest_existing["first_seen"] or 0), now_ms)
        dedup_key = f"{base_dedup_key}|rev:{content_hash}"
        if conn.execute("SELECT 1 FROM news_items WHERE dedup_key = ?", (dedup_key,)).fetchone() is not None:
            # A→B→C→B 回滚场景：历史已存在同内容旧版 B，带时间戳/序号生成唯一新修订键使其成为最新版本
            seq = 1
            while True:
                candidate_key = f"{base_dedup_key}|rev:{content_hash}@{int(first_seen)}#{seq}"
                if conn.execute("SELECT 1 FROM news_items WHERE dedup_key = ?", (candidate_key,)).fetchone() is None:
                    dedup_key = candidate_key
                    break
                seq += 1
        if not board_hits:
            board_hits = _json_loads_list(latest_existing["board_hits"])
        if not stock_list:
            stock_list = _json_loads_list(latest_existing["stock_list"])
        if importance_level == 0:
            importance_level = int(latest_existing["importance_level"] or 0)
        if str(latest_existing["source_tier"] or "T1") == "T0":
            source_tier = "T0"

    try:
        cursor = conn.execute(
            """INSERT INTO news_items (
                   dedup_key, source, source_item_id, content_hash,
                   title, detail, url, pub_date, timestamp, first_seen,
                   provenance, digest_parent, category, is_focus, direction,
                   matched_entities, matched_signals, risk_tags,
                   stock_hits, board_hits, stock_list, corroborating_sources, filter_version,
                   importance_level, source_tier
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                dedup_key, source, source_item_id, content_hash,
                title, detail, url, pub_date, ts_ms, first_seen,
                provenance, digest_parent, category, is_focus, direction,
                json.dumps(matched_entities, ensure_ascii=False),
                json.dumps(matched_signals, ensure_ascii=False),
                json.dumps(risk_tags, ensure_ascii=False),
                json.dumps(stock_hits, ensure_ascii=False),
                json.dumps(board_hits, ensure_ascii=False),
                json.dumps(stock_list, ensure_ascii=False),
                json.dumps(corr_sources, ensure_ascii=False),
                filter_ver,
                importance_level,
                source_tier,
            ),
        )
        news_id = int(cursor.lastrowid)
    except sqlite3.IntegrityError:
        # 跨进程极端并发兜底：已有同 dedup_key 行落盘时转为幂等命中，不向前端抛 502
        row = conn.execute("SELECT id FROM news_items WHERE dedup_key = ?", (dedup_key,)).fetchone()
        if row is None:
            raise
        news_id = int(row["id"])
    if stock_hits:
        _sync_stock_links_conn(conn, news_id, stock_hits)
    return news_id


def migrate_legacy_json_to_db(json_path: Path, conn: sqlite3.Connection | None = None) -> int:
    """一次性幂等迁移旧 news_history.json 到 SQLite 2 表（原 JSON 保留作只读备份）。"""
    backup_path = json_path.with_name(f"{json_path.name}.bak")
    payload = None
    try:
        payload = json.loads(json_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return 0
    except Exception as exc:
        logger.warning("news_legacy_migrate_read_failed path=%s err=%s", json_path, exc)
        try:
            payload = json.loads(backup_path.read_text(encoding="utf-8"))
        except Exception:
            return 0
    if not isinstance(payload, dict) or not payload:
        return 0

    own_conn = conn is None
    active_conn = db.get_conn() if own_conn else conn
    migrated = 0
    now_ms = time.time() * 1000.0
    try:
        db.ensure_news_tables(active_conn)
        for legacy_key, raw in payload.items():
            if not isinstance(raw, dict):
                continue
            title = str(raw.get("title") or "").strip()
            if not title:
                continue
            detail = _strip_title_echo(str(raw.get("detail") or "").strip())
            risk_tags, direction = classify_risk_and_direction(title, detail)
            item = dict(raw)
            item["title"] = title
            item["detail"] = detail
            item.setdefault("is_focus", True)
            item.setdefault("category", "普通快讯")
            item["risk_tags"] = raw.get("risk_tags") if "risk_tags" in raw else risk_tags
            item["direction"] = raw.get("direction") if raw.get("direction") in ("positive", "negative", "uncertain", "neutral") else direction
            if not item.get("stock_hits") and _STOCK_ALIAS_RE is not None:
                item["stock_hits"] = find_company_hits(f"{title} {detail}")
            if not item.get("board_hits") and item.get("stockList") and _BOARD_NAME_CACHE:
                from sector_family import family_of

                item["board_hits"] = [
                    {"board_code": code, "sector": _BOARD_NAME_CACHE[code], "family": family_of(_BOARD_NAME_CACHE[code])}
                    for code in _eastmoney_board_codes(item.get("stockList") or [])
                    if code in _BOARD_NAME_CACHE
                ]
            item.setdefault("filter_version", "migrated_from_json")
            # 保留旧 key 中不同来源/不同标题的独立条目；避免旧池同日无 source_item_id 的条目互撞
            if not item.get("source_item_id"):
                item["source_item_id"] = f"legacy:{hashlib.sha1(f'{legacy_key}|{title}'.encode('utf-8')).hexdigest()[:12]}"
            if _upsert_item_conn(active_conn, item, now_ms) is not None:
                migrated += 1
        if own_conn:
            active_conn.commit()
    finally:
        if own_conn:
            active_conn.close()
    logger.info("news_legacy_json_migrated count=%d path=%s", migrated, json_path)
    return migrated


def _ensure_news_db_ready(conn: sqlite3.Connection) -> None:
    """确保 SQLite 快讯 2 表就位；仅在生产主库首次空表时自动迁移 news_history.json。"""
    db.ensure_news_tables(conn)
    db_key = str(getattr(db, "DB_PATH", "") or "")
    if db_key in _MIGRATED_DB_PATHS:
        return
    with _DB_INIT_LOCK:
        if db_key in _MIGRATED_DB_PATHS:
            return
        # 严格测试隔离（.trellis/spec/backend/ci-test-isolation.md）：
        # 仅当连接指向真实配置主库（config.DB_PATH）且表为空时自动迁入 news_history.json，
        # 绝不把宿主机生产 JSON 污染进临时测试库。
        try:
            is_prod_db = (
                bool(db_key)
                and Path(db_key).resolve() == Path(config.DB_PATH).resolve()
            )
        except Exception:
            is_prod_db = False
        if is_prod_db and _DEFAULT_HISTORY_PATH.exists():
            row = conn.execute("SELECT COUNT(*) FROM news_items").fetchone()
            if row and int(row[0]) == 0:
                migrate_legacy_json_to_db(_DEFAULT_HISTORY_PATH, conn)
                conn.commit()
        _MIGRATED_DB_PATHS.add(db_key)


def _row_to_news_item(row: sqlite3.Row) -> dict:
    row_keys = set(row.keys()) if hasattr(row, "keys") else set()
    row_id = int(row["id"])
    imp_level = int(row["importance_level"] or 0) if "importance_level" in row_keys else 0
    src_tier = str(row["source_tier"] or "T1") if "source_tier" in row_keys else "T1"
    item = {
        "id": row_id,
        "seq": row_id,
        "source": str(row["source"] or ""),
        "source_item_id": str(row["source_item_id"] or ""),
        "title": str(row["title"] or ""),
        "detail": _strip_title_echo(str(row["detail"] or "")),
        "url": str(row["url"] or ""),
        "pub_date": str(row["pub_date"] or ""),
        "timestamp": float(row["timestamp"] or 0),
        "first_seen": float(row["first_seen"] or 0),
        "category": str(row["category"] or "普通快讯"),
        "is_focus": bool(row["is_focus"]),
        "direction": str(row["direction"] or "neutral"),
        "importance_level": imp_level,
        "source_tier": src_tier,
        "matched_entities": _json_loads_list(row["matched_entities"]),
        "matched_signals": _json_loads_list(row["matched_signals"]),
        "risk_tags": _json_loads_list(row["risk_tags"]),
        "stock_hits": _json_loads_list(row["stock_hits"]),
        "board_hits": _json_loads_list(row["board_hits"]),
        "stockList": _json_loads_list(row["stock_list"]),
        "filter_version": str(row["filter_version"] or ""),
    }
    provenance = str(row["provenance"] or "")
    if provenance:
        item["provenance"] = provenance
    digest_parent = str(row["digest_parent"] or "")
    if digest_parent:
        item["digest_parent"] = digest_parent
    corr = _json_loads_list(row["corroborating_sources"])
    if corr:
        item["corroborating_sources"] = corr
    # 若板块名缓存已有新解析结果而库中缺板块片，读侧轻量补齐（零网络阻塞）
    if not item["board_hits"] and item["stockList"] and _BOARD_NAME_CACHE:
        from sector_family import family_of

        item["board_hits"] = [
            {"board_code": code, "sector": _BOARD_NAME_CACHE[code], "family": family_of(_BOARD_NAME_CACHE[code])}
            for code in _eastmoney_board_codes(item["stockList"])
            if code in _BOARD_NAME_CACHE
        ]
    return item


def _cluster_display_items(items: list[dict]) -> list[dict]:
    """2026-12-20 拍板：读层无损聚簇（不删改数据库原始来源行，保留各自 first_seen）。

    仅合并：
    1) 30 分钟窗口内去前缀规范标题完全一致的跨源/同源重复；
    2) _is_same_clustered_event（30m + 共享 canonical 实体 + 标题相似度/AI 事件规则）；
    3) _same_story（同源 30m 改题重发正文指纹，合集子项豁免）。
    严禁按 subject: 跨不同公告互相吞并。
    """
    ordered = sorted(items, key=lambda it: float(it.get("timestamp") or 0), reverse=True)
    clustered: list[dict] = []
    title_buckets: dict[str, list[int]] = {}
    for raw in ordered:
        item = dict(raw)
        if not item.get("seq") and item.get("id"):
            item["seq"] = int(item["id"])
        cur_tier = str(item.get("source_tier") or "T1")
        title_norm = _normalized_title_key(_strip_title_prefix(str(item.get("title") or "")))
        cur_ts = float(item.get("timestamp") or 0)
        matched_idx: int | None = None
        if title_norm and title_norm in title_buckets:
            for idx in title_buckets[title_norm]:
                prev = clustered[idx]
                if str(prev.get("source_tier") or "T1") != cur_tier:
                    continue
                prev_ts = float(prev.get("timestamp") or 0)
                if not cur_ts or not prev_ts or abs(cur_ts - prev_ts) <= _SUBJECT_EVENT_WINDOW_MS:
                    matched_idx = idx
                    break
        if matched_idx is None:
            # ordered 按 timestamp 倒序排列，clustered 尾部才是时间最接近 cur_ts 的簇；
            # 逆序扫描遇超出 30m 窗口立刻 break，将 30 天池复杂度从 O(n²) 降为 O(n·k)（Codex 盲审 P2）。
            for idx in range(len(clustered) - 1, -1, -1):
                prev = clustered[idx]
                prev_ts = float(prev.get("timestamp") or 0)
                if cur_ts > 0 and prev_ts > 0 and (prev_ts - cur_ts) > _SUBJECT_EVENT_WINDOW_MS:
                    break
                if _is_same_clustered_event(item, prev) or _same_story(item, prev):
                    matched_idx = idx
                    break
        if matched_idx is not None:
            clustered[matched_idx] = _merge_clustered_evidence(clustered[matched_idx], item)
            continue
        new_idx = len(clustered)
        clustered.append(item)
        if title_norm:
            title_buckets.setdefault(title_norm, []).append(new_idx)
    return [_finalize_cluster_attribution(it) for it in clustered]


def ingest_news_items(raw_items: list[dict], *, now_ms: float | None = None) -> int:
    """2026-12-20 Step 1 入库主链路：拆条 → 噪声黑名单拦截 → 软打标 → 挂载标的/板块 → SQLite 2 表无损写入。"""
    ts_now = float(now_ms) if now_ms is not None else time.time() * 1000.0
    prepared: list[dict] = []
    for item in expand_digest_items(sorted(raw_items, key=lambda v: float(v.get("timestamp") or 0), reverse=True)):
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        detail = _strip_title_echo(str(item.get("detail") or "").strip())
        pre_hits = item.get("stock_hits") if str(item.get("source_tier") or "T1") == "T0" else None
        classified = classify_news_item(title, detail, pre_stock_hits=pre_hits)
        if classified is None:
            continue
        merged = {**item, **classified, "title": title, "detail": detail}
        # 若调用方预填了 stock_hits 而词典未就绪，保留预填结果
        if not merged.get("stock_hits") and item.get("stock_hits"):
            merged["stock_hits"] = _normalize_stock_hits_list(item.get("stock_hits"))
        prepared.append(merged)

    if prepared:
        attach_board_hits(prepared)

    written = 0
    cutoff_ms = ts_now - _DB_RETENTION_MS
    with _INGEST_LOCK:
        with closing(db.get_conn()) as conn:
            _ensure_news_db_ready(conn)
            for entry in prepared:
                if _upsert_item_conn(conn, entry, ts_now) is not None:
                    written += 1
            # 30 天滚动清理（只删超期记录及对应股票索引）
            stale_rows = conn.execute(
                "SELECT id FROM news_items WHERE MAX(timestamp, first_seen) > 0 AND MAX(timestamp, first_seen) < ?",
                (cutoff_ms,),
            ).fetchall()
            if stale_rows:
                stale_ids = [int(r[0]) for r in stale_rows]
                placeholders = ",".join("?" for _ in stale_ids)
                conn.execute(f"DELETE FROM news_stock_links WHERE news_id IN ({placeholders})", stale_ids)
                conn.execute(f"DELETE FROM news_items WHERE id IN ({placeholders})", stale_ids)
            conn.commit()
    return written


def _backfill_board_hits_in_db(newly_resolved: dict[str, str]) -> int:
    """板块名异步解析成功后，回填 SQLite 中已有 stock_list 但缺 board_hits 的记录。"""
    if not newly_resolved or _use_legacy_history_store():
        return 0
    from sector_family import family_of

    updated = 0
    try:
        with closing(db.get_conn()) as conn:
            _ensure_news_db_ready(conn)
            rows = conn.execute(
                "SELECT id, stock_list, board_hits FROM news_items WHERE stock_list != '[]'"
            ).fetchall()
            for row in rows:
                codes = _eastmoney_board_codes(_json_loads_list(row["stock_list"]))
                if not codes or not any(c in newly_resolved for c in codes):
                    continue
                existing_hits = _json_loads_list(row["board_hits"])
                by_code = {
                    str(h.get("board_code") or ""): h
                    for h in existing_hits
                    if isinstance(h, dict) and h.get("board_code")
                }
                changed = False
                for code in codes:
                    name = newly_resolved.get(code) or _BOARD_NAME_CACHE.get(code)
                    if name and code not in by_code:
                        by_code[code] = {
                            "board_code": code,
                            "sector": name,
                            "family": family_of(name),
                        }
                        changed = True
                if changed:
                    ordered_hits = [by_code[c] for c in codes if c in by_code]
                    conn.execute(
                        "UPDATE news_items SET board_hits = ? WHERE id = ?",
                        (json.dumps(ordered_hits, ensure_ascii=False), int(row["id"])),
                    )
                    updated += 1
            if updated:
                conn.commit()
    except Exception as exc:
        logger.warning("board_hits_db_backfill_failed err=%s", exc)
    return updated


def _history_snapshot_with_cursors(
    before_ms: float | None = None,
    *,
    scope: str = "focus",
    clustered: bool | None = None,
) -> tuple[list[dict], int, int]:
    """在同一 SQLite 只读事务中原子获取快讯快照与全局/T0 最大游标，杜绝快照与游标竞态漂移。"""
    use_cluster = (scope == "focus") if clustered is None else bool(clustered)
    if _use_legacy_history_store():
        _load_history()
        with _HISTORY_LOCK:
            items = [copy.deepcopy(item) for item in _history.values()]
        if before_ms is not None:
            upper = float(before_ms)
            items = [
                item for item in items
                if float(item.get("timestamp") or 0) > 0
                and float(item.get("timestamp") or 0) < upper
                and float(item.get("first_seen") or item.get("timestamp") or 0) < upper
            ]
        if scope == "focus":
            items = [item for item in items if item.get("is_focus", True)]
        items = sorted(items, key=lambda item: item.get("timestamp", 0), reverse=True)
        max_seq = max((int(it.get("seq") or it.get("id") or 0) for it in items), default=0)
        return items, max_seq, 0

    clauses: list[str] = []
    params: list = []
    if scope == "focus":
        clauses.append("is_focus = 1")
    if before_ms is not None:
        upper = float(before_ms)
        clauses.append("timestamp > 0 AND timestamp < ?")
        clauses.append("(CASE WHEN first_seen > 0 THEN first_seen ELSE timestamp END) < ?")
        params.extend([upper, upper])
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with closing(db.get_conn()) as conn:
        _ensure_news_db_ready(conn)
        conn.execute("BEGIN DEFERRED")
        try:
            max_row = conn.execute("SELECT COALESCE(MAX(id), 0) FROM news_items").fetchone()
            t0_row = conn.execute(
                "SELECT COALESCE(MAX(id), 0) FROM news_items WHERE source_tier = 'T0'"
            ).fetchone()
            max_seq = int(max_row[0] or 0) if max_row else 0
            max_t0_seq = int(t0_row[0] or 0) if t0_row else 0
            rows = conn.execute(
                f"SELECT * FROM news_items {where_sql} ORDER BY timestamp DESC",
                params,
            ).fetchall()
            items = [_row_to_news_item(row) for row in rows]
            items = _filter_superseded_revisions_conn(
                conn, items, upper_ms=float(before_ms) if before_ms is not None else None, inclusive=False,
            )
        finally:
            if conn.in_transaction:
                conn.rollback()
    if use_cluster:
        items = _cluster_display_items(items)
    return items, max_seq, max_t0_seq


def history_snapshot(
    before_ms: float | None = None,
    *,
    scope: str = "focus",
    clustered: bool | None = None,
) -> list[dict]:
    """Return a read-only news pool snapshot, optionally bounded by known time.

    2026-12-20 Step 1：
    - scope='focus'（默认）：仅返回命中两层 AND 软标签的重点快讯，保持既有消费者口径零回归；
    - scope='all'：返回全部已入库有效快讯（供 T+1 风险扫描、个股反查等高召回消费者）；
    - before_ms 过滤严格前置在读层聚簇之前（同时约束 timestamp < before_ms 且 first_seen < before_ms），
      防止晚到来源污染历史回放时点。
    """
    items, _, _ = _history_snapshot_with_cursors(
        before_ms=before_ms, scope=scope, clustered=clustered,
    )
    return items


def merge_history(focused: list[dict]) -> list[dict]:
    """把本次抓取的命中条目并入滚动历史池，按事件键去重、超期淘汰。

    返回历史池按时间倒序的快照。上游全部失败时仍返回既有历史，
    列表不会因为一次抓取失败而清空。
    """
    now_ms = time.time() * 1000.0
    global _history
    # 标的片入池（2026-09-18 P2-13）：stock_hits 此前只在出口副本上附着，池内
    # 条目从无此字段，/api/news/stock 的 by_code 反查恒空死路。改在入池前
    # 附着——仅当词典已就绪（出口附着会构建它，首个抓取周期后常驻），不在
    # 此处触发网络构建，池内条目 7 天滚动内自愈覆盖。
    if _STOCK_ALIAS_RE is not None:
        focused = attach_stock_hits(list(focused))
    with _HISTORY_LOCK:
        for item in focused:
            key = _event_key(
                str(item.get("title") or ""),
                item.get("matched_entities") or [],
                item.get("matched_signals") or [],
            )
            if not key:
                continue
            existing = _history.get(key)
            if existing is None:
                # 2026-12-09 L2 进化审 P1-7：跨轮跨源聚簇合并，防不同源晚到几分钟绕过单批去重
                cluster_key = next(
                    (
                        ek
                        for ek, ev in _history.items()
                        if _is_same_clustered_event(item, ev)
                        or _same_story(item, ev)
                    ),
                    None,
                )
                if cluster_key is not None:
                    prev_entry = _history[cluster_key]
                    merged_entry = _merge_clustered_evidence(prev_entry, item)
                    merged_entry["first_seen"] = prev_entry.get("first_seen", now_ms)
                    _history[cluster_key] = merged_entry
                else:
                    _history[key] = {**item, "first_seen": now_ms}
            elif str(key).startswith("subject:"):
                # subject: 键只锚主体不锚内容（2026-09-18 P1-3 实锤：全池 374 个
                # subject 键每主体恰 1 条，同主体 7 天内二次发声的新事件被静默
                # 丢弃且留下的是旧闻）。只有 30 分钟窗口内才视为同一事件的连续
                # 电报；窗口外的更新条目顶替旧的——旧闻已被展示过，新事件丢失
                # 才是快讯链路的静默伤害。比较用事件自身时间戳（不是掺了
                # first_seen 的新鲜度），乱序回灌（比在池事件更旧）直接弃。
                existing_event_ts = float(existing.get("timestamp") or 0)
                item_event_ts = float(item.get("timestamp") or 0)
                if item_event_ts and existing_event_ts:
                    if item_event_ts > existing_event_ts + _SUBJECT_EVENT_WINDOW_MS:
                        _history[key] = {**item, "first_seen": now_ms}
                    elif abs(item_event_ts - existing_event_ts) <= _SUBJECT_EVENT_WINDOW_MS:
                        if not existing.get("detail") and item.get("detail"):
                            merged = _merge_clustered_evidence(item, existing)
                            merged["first_seen"] = existing.get("first_seen", now_ms)
                            _history[key] = merged
                        else:
                            merged = _merge_clustered_evidence(existing, item)
                            merged["first_seen"] = existing.get("first_seen", now_ms)
                            _history[key] = merged
                elif not existing.get("detail") and item.get("detail"):
                    merged = _merge_clustered_evidence(item, existing)
                    merged["first_seen"] = existing.get("first_seen", now_ms)
                    _history[key] = merged
            else:
                if not existing.get("detail") and item.get("detail"):
                    merged = _merge_clustered_evidence(item, existing)
                    merged["first_seen"] = existing.get("first_seen", now_ms)
                    _history[key] = merged
                else:
                    merged = _merge_clustered_evidence(existing, item)
                    merged["first_seen"] = existing.get("first_seen", now_ms)
                    _history[key] = merged

        expired = [
            key
            for key, item in _history.items()
            if now_ms - _history_freshness_ms(item) > _HISTORY_TTL_MS
        ]
        for key in expired:
            _history.pop(key, None)

        # 改题重发清理：同源同窗（30 分钟）正文一致的历史条目只留最新的一条
        # （修复前入池的重复对，如「黄仁勋出手安抚…」与「黄仁勋安抚…」）。
        # 合集拆条子项豁免（2026-09-18 P1-2 实锤：生产池 17 个合集同父同分类
        # 最多存活 1 条）：子项正文是同一条「选自」注记，指纹必然相同，参与
        # 归并会把第二条起误吞——_same_story 早有同款豁免，此段漏配。
        seen_stories: dict[str, float] = {}
        duplicate_keys: list[str] = []
        for key, item in sorted(
            _history.items(), key=lambda pair: -_history_freshness_ms(pair[1]),
        ):
            if item.get("digest_parent"):
                continue
            head_key = _detail_head_key(item)
            if len(head_key) < 12:
                continue
            head = f"{item.get('source') or ''}|{head_key}"
            item_ts = _history_freshness_ms(item)
            anchor_ts = seen_stories.get(head)
            if anchor_ts is not None and anchor_ts - item_ts <= 30 * 60 * 1000:
                duplicate_keys.append(key)
                continue
            seen_stories[head] = item_ts
        for key in duplicate_keys:
            _history.pop(key, None)

        if len(_history) > _HISTORY_MAX_ITEMS:
            keep = sorted(
                _history.items(),
                key=lambda pair: _history_freshness_ms(pair[1]),
                reverse=True,
            )[:_HISTORY_MAX_ITEMS]
            _history = dict(keep)

        _save_history_locked()
        # 旧条目的【标题】回显段（精确剥除时代入池的）在出口处洗掉
        return [
            {**item, "detail": _strip_title_echo(str(item.get("detail") or ""))}
            for item in sorted(
                _history.values(), key=lambda item: item.get("timestamp", 0), reverse=True
            )
        ]


def _poll_item_fingerprint(item: dict) -> str:
    """采集连续性检测稳定指纹：优先上游 source_item_id，缺省回退规范标题。"""
    sid = str(item.get("source_item_id") or "").strip()
    if sid:
        return f"id:{sid}"
    return f"t:{_normalized_title_key(str(item.get('title') or ''))}"


def _seed_prev_poll_keys_from_db(source_id: str) -> set[str]:
    if _use_legacy_history_store():
        return set()
    source_name = SOURCES.get(source_id, source_id)
    try:
        with closing(db.get_conn()) as conn:
            _ensure_news_db_ready(conn)
            rows = conn.execute(
                "SELECT source_item_id, title FROM news_items WHERE source = ? ORDER BY timestamp DESC LIMIT 120",
                (source_name,),
            ).fetchall()
        keys: set[str] = set()
        for row in rows:
            sid = str(row["source_item_id"] or "").strip()
            if sid and not sid.startswith("legacy:"):
                keys.add(f"id:{sid}")
            else:
                tkey = _normalized_title_key(str(row["title"] or ""))
                if tkey:
                    keys.add(f"t:{tkey}")
        return keys
    except Exception:
        return set()


def _record_poll_continuity(source_id: str, items: list[dict], latency_ms: float) -> dict:
    """记录单源相邻轮交集与疑似窗口溢出缺口（2026-12-20 Step 1 采集可观测性）。"""
    cur_keys = {_poll_item_fingerprint(it) for it in items if it.get("title")}
    with _POLL_STATE_LOCK:
        prev_keys = _LAST_POLL_KEYS.get(source_id)
        if prev_keys is None:
            prev_keys = _seed_prev_poll_keys_from_db(source_id)
        overlap_count = len(cur_keys & prev_keys) if prev_keys else 0
        new_count = len(cur_keys - prev_keys) if prev_keys else len(cur_keys)
        suspected_gap = bool(prev_keys) and len(items) >= 20 and overlap_count == 0
        if cur_keys:
            _LAST_POLL_KEYS[source_id] = cur_keys
        metric = {
            "source": source_id,
            "fetched_count": len(items),
            "new_count": new_count,
            "overlap_count": overlap_count,
            "suspected_gap": suspected_gap,
            "fetch_latency_ms": round(latency_ms, 1),
            "updated_at": datetime.now(_CN_TZ).strftime("%Y-%m-%d %H:%M:%S"),
        }
        _POLL_METRICS[source_id] = metric
    if suspected_gap:
        logger.warning(
            "news_poll_continuity_gap source=%s fetched=%d new=%d overlap=%d latency_ms=%.1f",
            source_id, len(items), new_count, overlap_count, latency_ms,
        )
    else:
        logger.info(
            "news_poll_continuity source=%s fetched=%d new=%d overlap=%d latency_ms=%.1f",
            source_id, len(items), new_count, overlap_count, latency_ms,
        )
    return metric


def _fetch_newsnow_source(source_id: str) -> list[dict]:
    """从 NewsNow 拉取单个源的快讯，失败自动降级到官方接口。"""
    query = urllib.parse.urlencode({"id": source_id, "latest": "true"})
    last_exc: Exception | None = None
    for attempt in range(2):
        req = urllib.request.Request(
            f"{_NEWSNOW_ENDPOINT}?{query}",
            headers={"Accept": "application/json", "User-Agent": _NEWSNOW_UA},
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=6) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            break
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                time.sleep(0.5)
    else:
        fallback = _OFFICIAL_FALLBACKS.get(source_id)
        if fallback is None:
            raise last_exc
        logger.warning(
            "newsnow_failed source=%s err=%s fallback=official", source_id, last_exc
        )
        return fallback()

    items = []
    for raw in (data.get("items") or []):
        title = str(raw.get("title") or "").strip()
        if not title:
            continue
        extra = raw.get("extra")
        detail = ""
        extra_date = None
        if isinstance(extra, dict):
            detail = str(extra.get("hover") or "").strip()
            extra_date = extra.get("date")
        # 2026-12-09 L2 进化审 P0-1：NewsNow wallstreetcn-quick 把毫秒时间戳放在
        # extra.date 而非 pubDate，兼容两处字段并按量级自动统一为毫秒
        raw_ts = raw.get("pubDate")
        if not (isinstance(raw_ts, (int, float)) and raw_ts > 0):
            raw_ts = extra_date
        ts_ms = 0
        dt_str = ""
        if isinstance(raw_ts, (int, float)) and raw_ts > 0:
            ts_ms = int(raw_ts * 1000) if raw_ts < 1e12 else int(raw_ts)
            dt_str = datetime.fromtimestamp(ts_ms / 1000, _CN_TZ).strftime(
                "%Y-%m-%d %H:%M:%S"
            )
        raw_url = str(raw.get("url") or "")
        raw_id = str(raw.get("id") or raw_url or "").strip()
        items.append({
            "source": SOURCES.get(source_id, source_id),
            "source_item_id": raw_id,
            "title": title,
            "detail": detail,
            "url": raw_url,
            "pub_date": dt_str,
            "timestamp": ts_ms,
            "importance_level": 0,
            "source_tier": "T1",
        })
    # 「请求成功但整批无有效时间戳」是第三种源失败形态（2026-09-18 P2-11）
    if items and all(not item["timestamp"] for item in items):
        fallback = _OFFICIAL_FALLBACKS.get(source_id)
        if fallback is not None:
            logger.warning(
                "newsnow_no_valid_timestamp source=%s fallback=official", source_id
            )
            return fallback()
    # 本批存在有效时间戳时，丢弃个别无时间戳条目，防止 timestamp=0 / pub_date="" 混入今日视图
    return [item for item in items if item["timestamp"] > 0]


def _fetch_source(source_id: str) -> list[dict]:
    """2026-12-20 P0：官方直连优先（恢复原生红标/重要级并消除 NewsNow 单点依赖），失败回退 NewsNow。"""
    direct_fn = _DIRECT_PRIMARY_FETCHERS.get(source_id)
    if direct_fn is not None:
        try:
            direct_items = direct_fn()
            if direct_items:
                return direct_items
        except Exception as exc:
            logger.warning(
                "direct_news_failed source=%s err=%s fallback=newsnow", source_id, exc
            )
    return _fetch_newsnow_source(source_id)


def _fetch_jin10_official() -> list[dict]:
    """金十数据官方快讯接口（免费，降级用）。"""
    req = urllib.request.Request(
        _JIN10_ENDPOINT,
        headers={
            "Accept": "application/json",
            "User-Agent": _BROWSER_UA,
            "x-app-id": "SO1EJGmNgCtmpcPF",
            "x-version": "1.0.0",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=6) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    items = []
    for raw in (data.get("data") or []):
        inner = raw.get("data") or {}
        title = str(inner.get("title") or "").strip()
        content = str(inner.get("content") or "").strip()
        if not title and not content:
            continue
        ts_ms = 0
        dt_str = str(raw.get("time") or "")
        try:
            ts_ms = int(
                datetime.strptime(dt_str, "%Y-%m-%d %H:%M:%S")
                .replace(tzinfo=_CN_TZ)
                .timestamp()
                * 1000
            )
        except ValueError:
            pass
        raw_id = str(raw.get("id") or "").strip()
        items.append({
            "source": SOURCES["jin10"],
            "source_item_id": raw_id,
            "title": title or content,
            "detail": content if title else "",
            "url": f"https://www.jin10.com/flash/{raw_id}",
            "pub_date": dt_str,
            "timestamp": ts_ms,
        })
    return items


def _fetch_wallstreetcn_official() -> list[dict]:
    """华尔街见闻官方快讯接口（免费，降级用）。"""
    req = urllib.request.Request(
        _WALLSTREETCN_ENDPOINT,
        headers={"Accept": "application/json", "User-Agent": _BROWSER_UA},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=6) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    items = []
    for raw in ((data.get("data") or {}).get("items") or []):
        title = str(raw.get("title") or "").strip()
        if not title:
            continue
        ts_s = raw.get("display_time")
        ts_ms = int(ts_s * 1000) if isinstance(ts_s, (int, float)) and ts_s > 0 else 0
        dt_str = (
            datetime.fromtimestamp(ts_s, _CN_TZ).strftime("%Y-%m-%d %H:%M:%S")
            if ts_ms
            else ""
        )
        raw_uri = str(raw.get("uri") or "")
        raw_id = str(raw.get("id") or raw_uri or "").strip()
        items.append({
            "source": SOURCES["wallstreetcn-quick"],
            "source_item_id": raw_id,
            "title": title,
            "detail": str(raw.get("content_text") or "").strip(),
            "url": raw_uri,
            "pub_date": dt_str,
            "timestamp": ts_ms,
        })
    return items


_OFFICIAL_FALLBACKS = {
    "jin10": _fetch_jin10_official,
    "wallstreetcn-quick": _fetch_wallstreetcn_official,
}


def _fetch_eastmoney_724_page(page_size: int = 100, sort_end: str = "") -> tuple[list[dict], str]:
    """拉取东方财富 7x24 单页快讯及翻页游标 sortEnd（2026-12-20 Step 1 扩窗至 100 条并支持缺口补拉）。"""
    query = urllib.parse.urlencode({
        "client": "web", "biz": "web_724", "fastColumn": "102",
        "sortEnd": sort_end, "pageSize": str(page_size), "req_trace": "1",
    })
    req = urllib.request.Request(
        f"{_EASTMONEY_ENDPOINT}?{query}",
        headers={"Accept": "application/json", "User-Agent": _BROWSER_UA},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=6) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    body = data.get("data") or {}
    raw_list = body.get("fastNewsList") or []
    items = []
    for raw in raw_list:
        title = str(raw.get("title") or "").strip()
        if not title:
            continue
        detail = _strip_title_echo(str(raw.get("summary") or "").strip())
        show_time = str(raw.get("showTime") or "")
        ts_ms = 0
        try:
            ts_ms = int(
                datetime.strptime(show_time, "%Y-%m-%d %H:%M:%S")
                .replace(tzinfo=_CN_TZ).timestamp() * 1000
            )
        except ValueError:
            pass
        code = str(raw.get("code") or "").strip()
        title_color = raw.get("titleColor")
        try:
            imp = 1 if int(title_color or 0) != 0 else 0
        except (TypeError, ValueError):
            imp = 0
        items.append({
            "source": SOURCES["eastmoney-724"],
            "source_item_id": code,
            "title": title,
            "detail": detail,
            "url": f"https://finance.eastmoney.com/a/{code}.html" if code else "",
            "pub_date": show_time,
            "timestamp": ts_ms,
            "importance_level": imp,
            "source_tier": "T1",
            "stockList": [str(entry) for entry in (raw.get("stockList") or [])],
        })
    next_sort_end = str(body.get("sortEnd") or "").strip()
    if not next_sort_end and raw_list:
        next_sort_end = str(raw_list[-1].get("sort") or "").strip()
    return items, next_sort_end


def _fetch_eastmoney_724(
    *,
    page_size: int = 100,
    prev_keys: set[str] | None = None,
    max_extra_pages: int = 2,
) -> list[dict]:
    """东方财富 7x24 快讯（免费，无需 key；检测疑似缺口时按 sortEnd 最多向前补拉 2 页）。

    亮点是每条自带编辑标注的关联码（stockList）：
    90.BK*=东财板块（与判词宇宙同编码）、150.*=基金、116.*=港股、0/1.*=个股或ETF。
    板块码覆盖率高（约六成条目），是结构化板块联动的主力；个股码稀少，
    个股命中仍靠 5541 家词典（find_company_hits）——两条链路各用所长。
    """
    collected: list[dict] = []
    seen_fps: set[str] = set()
    sort_end = ""
    used_cursors: set[str] = set()
    for page_idx in range(1 + max(0, int(max_extra_pages))):
        try:
            page_items, next_cursor = _fetch_eastmoney_724_page(page_size=page_size, sort_end=sort_end)
        except Exception as exc:
            if page_idx == 0:
                raise
            # 补拉第 2/3 页失败时保留已成功取得的前序页，不扩大采集缺口（Codex 盲审 P2）
            logger.warning("eastmoney_gap_backfill_failed page=%d err=%s", page_idx + 1, exc)
            break
        page_fps = []
        for it in page_items:
            fp = _poll_item_fingerprint(it)
            page_fps.append(fp)
            if fp not in seen_fps:
                seen_fps.add(fp)
                collected.append(it)
        if not prev_keys:
            break
        # 与上一轮已有交集，说明窗口连续无缺口，立刻停止翻页
        if any(fp in prev_keys for fp in page_fps):
            break
        if len(page_items) < 20 or not next_cursor or next_cursor in used_cursors:
            break
        used_cursors.add(next_cursor)
        sort_end = next_cursor
        logger.info("eastmoney_gap_backfill_page page=%d cursor=%s", page_idx + 2, sort_end)
    return collected


# ---------------- 板块关联码：东财结构化数据 → 判词宇宙板块 ----------------
_BOARD_NAME_CACHE: dict[str, str] = {}
_BOARD_NAME_PENDING: set[str] = set()
_BOARD_NAME_FAILED_AT: dict[str, float] = {}
_BOARD_NAME_RETRY_SECONDS = 300.0
_BOARD_NAME_LOCK = threading.Lock()
_BOARD_NAME_TS = 0.0


def _load_board_names() -> dict[str, str]:
    """板块码→名：热门板块表 + 雷达快照（进程内已有缓存，零额外请求）。"""
    cache: dict[str, str] = {}
    try:
        from tushare_client import _market_boards_raw

        for board in _market_boards_raw():
            code, name = str(board.get("code") or ""), str(board.get("name") or "")
            if code and name:
                cache[code] = name
    except Exception as exc:
        logger.warning("board_name_hot_list_failed err=%s", exc)
    try:
        import tushare_client as tc

        snapshot = tc.market_sources.get_eastmoney_sector_fund_snapshot(
            tc._format_date(tc.resolve_calendar_trade_date(None)),
            tc._format_date(tc.resolve_calendar_trade_date(None)),
        )
        for item in (snapshot or {}).get("items") or []:
            code, name = str(item.get("board_code") or ""), str(item.get("board_name") or "")
            if code and name:
                cache.setdefault(code, name)
    except Exception as exc:
        logger.warning("board_name_radar_failed err=%s", exc)
    return cache


def _board_names() -> dict[str, str]:
    global _BOARD_NAME_CACHE, _BOARD_NAME_TS
    if time.time() - _BOARD_NAME_TS < 3600 and _BOARD_NAME_CACHE:
        return _BOARD_NAME_CACHE
    loaded = _load_board_names()
    if loaded:
        _BOARD_NAME_CACHE = {**loaded, **_BOARD_NAME_CACHE}
        _BOARD_NAME_TS = time.time()
    return _BOARD_NAME_CACHE


def _resolve_board_names_async(codes: list[str]) -> None:
    """未知板块码后台批量查名（ulist.np 一次请求≤50个），不阻塞快讯请求；下一轮生效。

    2026-12-09 L2 进化审 P0-4：无论成功、空名还是熔断异常，finally 必须释放
    _BOARD_NAME_PENDING 并记录冷却时间，防止熔断期异常把板块码永久锁死。
    """
    batch = list(codes[:50])
    if not batch:
        return

    def worker() -> None:
        quotes: dict = {}
        try:
            import concept_overlay

            quotes = concept_overlay.batch_quotes(
                [f"90.{code}" for code in batch],
            ) or {}
        except Exception:
            quotes = {}
        finally:
            now = time.time()
            newly_resolved: dict[str, str] = {}
            with _BOARD_NAME_LOCK:
                for code in batch:
                    name = str((quotes.get(code) or {}).get("name") or "")
                    if name:
                        _BOARD_NAME_CACHE[code] = name
                        _BOARD_NAME_FAILED_AT.pop(code, None)
                        newly_resolved[code] = name
                    else:
                        _BOARD_NAME_FAILED_AT[code] = now
                    _BOARD_NAME_PENDING.discard(code)
            if newly_resolved:
                _backfill_board_hits_in_db(newly_resolved)

    threading.Thread(target=worker, daemon=True).start()


def _eastmoney_board_codes(stock_list: list) -> list[str]:
    codes = [
        str(entry).split(".", 1)[1]
        for entry in stock_list or []
        if str(entry).startswith("90.BK") and "." in str(entry)
    ]
    return list(dict.fromkeys(codes))


def attach_board_hits(items: list[dict]) -> list[dict]:
    """东财条目挂板块片（board_hits=[{board_code, sector, family}]），前端可点进 02 主线决策。

    family 供落地页家族回退：概念板（算力概念等）可能不在判词表格的固定板里，
    带上主题家族才能选中该族在表格里实际展示的代表板。
    """
    from sector_family import family_of

    names = _board_names()
    unknown: list[str] = []
    now = time.time()
    for item in items:
        codes = _eastmoney_board_codes(item.get("stockList") or [])
        hits = []
        for code in codes:
            name = names.get(code) or _BOARD_NAME_CACHE.get(code)
            if name:
                hits.append({
                    "board_code": code,
                    "sector": name,
                    "family": family_of(name),
                })
            else:
                with _BOARD_NAME_LOCK:
                    failed_at = _BOARD_NAME_FAILED_AT.get(code, 0.0)
                    if (
                        code not in _BOARD_NAME_PENDING
                        and now - failed_at >= _BOARD_NAME_RETRY_SECONDS
                    ):
                        _BOARD_NAME_PENDING.add(code)
                        unknown.append(code)
        item["board_hits"] = hits
    _resolve_board_names_async(unknown)
    return items


def attach_canonical_entities(items: list[dict]) -> list[dict]:
    """出口动态派生 canonical_entities（覆盖 7 天存量旧条目，不破坏 matched_entities）。"""
    for item in items:
        item["canonical_entities"] = canonical_entities_of(item.get("matched_entities") or [])
    return items


def _filter_items_by_window(
    items: list[dict],
    *,
    range_key: str | None = None,
    date: str | None = None,
    days: int | None = None,
    now: datetime | None = None,
) -> list[dict]:
    """按北京时间自然日过滤全池快照（2026-12-09 L2 进化审 P0-2）。"""
    ref = now or datetime.now(_CN_TZ)
    if date:
        target = str(date).strip()[:10]
        try:
            end_day = datetime.strptime(target, "%Y-%m-%d").date()
        except ValueError:
            return items
        span = max(1, int(days or 1))
        start_iso = (end_day - timedelta(days=span - 1)).isoformat()
        end_iso = end_day.isoformat()
        return [
            item for item in items
            if start_iso <= str(item.get("pub_date") or "")[:10] <= end_iso
        ]
    if not range_key or range_key == "all":
        return items
    today = ref.date()
    if range_key == "today":
        target_iso = today.isoformat()
        return [item for item in items if str(item.get("pub_date") or "")[:10] == target_iso]
    if range_key == "yesterday":
        target_iso = (today - timedelta(days=1)).isoformat()
        return [item for item in items if str(item.get("pub_date") or "")[:10] == target_iso]
    if range_key == "3d":
        start_iso = (today - timedelta(days=2)).isoformat()
        return [item for item in items if str(item.get("pub_date") or "")[:10] >= start_iso]
    if range_key == "7d":
        start_iso = (today - timedelta(days=6)).isoformat()
        return [item for item in items if str(item.get("pub_date") or "")[:10] >= start_iso]
    return items


def _current_cache_ttl_seconds(now: datetime | None = None) -> float:
    """盘中交易时段 15s 短缓存，其余时段维持 60s 礼貌缓存。"""
    return _INTRADAY_CACHE_TTL_SECONDS if news_sources._is_intraday_window(now) else _CACHE_TTL_SECONDS


def _current_db_max_seq() -> int:
    if _use_legacy_history_store():
        return 0
    try:
        with closing(db.get_conn()) as conn:
            _ensure_news_db_ready(conn)
            row = conn.execute("SELECT COALESCE(MAX(id), 0) FROM news_items").fetchone()
            return int(row[0] or 0) if row else 0
    except Exception:
        return 0


def _current_db_max_t0_seq() -> int:
    if _use_legacy_history_store():
        return 0
    try:
        with closing(db.get_conn()) as conn:
            _ensure_news_db_ready(conn)
            row = conn.execute(
                "SELECT COALESCE(MAX(id), 0) FROM news_items WHERE source_tier = 'T0'"
            ).fetchone()
            return int(row[0] or 0) if row else 0
    except Exception:
        return 0


_T0_ATTACH_WINDOW_MS = 36 * 60 * 60 * 1000.0


def attach_t0_filings(
    items: list[dict],
    *,
    upper_ms: float | None = None,
    max_id: int | None = None,
    max_per_item: int = 2,
) -> list[dict]:
    """2026-12-20 P0：将巨潮 T0 法定公告单次批量挂载到对应个股电报/故事卡片下（零 N+1）。

    若某条卡片匹配到更新的 T0 公告，自动把卡片 seq 抬高至 max(card.seq, filing.id)，
    保证 since_seq 增量游标能实时把新落地的法定公告刷新到已有卡片下。
    """
    if not items or _use_legacy_history_store():
        return items

    symbols: set[str] = set()
    min_ts = float("inf")
    for it in items:
        if str(it.get("source_tier") or "T1") == "T0":
            continue
        for hit in it.get("stock_hits") or []:
            if isinstance(hit, dict):
                sym = _bare_symbol(hit.get("ts_code") or hit.get("symbol") or "")
                if sym:
                    symbols.add(sym)
        ts_val = float(it.get("timestamp") or 0)
        if ts_val > 0 and ts_val < min_ts:
            min_ts = ts_val
    if not symbols:
        return items

    lower_ms = (min_ts - _T0_ATTACH_WINDOW_MS) if min_ts < float("inf") else (time.time() * 1000.0 - 7 * 86400_000.0)
    filings_by_sym: dict[str, list[dict]] = {}
    try:
        with closing(db.get_conn()) as conn:
            _ensure_news_db_ready(conn)
            sym_list = sorted(symbols)
            raw_rows: list[sqlite3.Row] = []
            for offset in range(0, len(sym_list), 400):
                chunk = sym_list[offset:offset + 400]
                placeholders = ",".join("?" for _ in chunk)
                params: list = [*chunk, lower_ms]
                upper_clause = ""
                if upper_ms is not None:
                    upper_clause = (
                        " AND ni.timestamp <= ?"
                        " AND (CASE WHEN ni.first_seen > 0 THEN ni.first_seen ELSE ni.timestamp END) <= ?"
                    )
                    params.extend([float(upper_ms), float(upper_ms)])
                max_id_clause = ""
                if max_id is not None and max_id > 0:
                    max_id_clause = " AND ni.id <= ?"
                    params.append(int(max_id))
                rows = conn.execute(
                    f"""SELECT l.symbol, l.name AS link_name, ni.*
                        FROM news_stock_links l
                        JOIN news_items ni ON ni.id = l.news_id
                        WHERE ni.source_tier = 'T0'
                          AND l.symbol IN ({placeholders})
                          AND ni.timestamp >= ?{upper_clause}{max_id_clause}
                        ORDER BY ni.importance_level DESC, ni.timestamp DESC, ni.id DESC""",
                    params,
                ).fetchall()
                raw_rows.extend(rows)

            parsed_all: list[tuple[str, str, dict]] = []
            unique_items: dict[int, dict] = {}
            for row in raw_rows:
                parsed = _row_to_news_item(row)
                unique_items[int(parsed["id"])] = parsed
                parsed_all.append((str(row["symbol"] or ""), str(row["link_name"] or ""), parsed))

            valid_items = _filter_superseded_revisions_conn(
                conn,
                list(unique_items.values()),
                upper_ms=upper_ms,
                inclusive=True,
            )
            valid_ids = {int(it["id"]) for it in valid_items}
            seen_per_sym: dict[str, set[int]] = {}
            for sym, link_name, parsed in parsed_all:
                fid = int(parsed["id"])
                if fid not in valid_ids:
                    continue
                if fid in seen_per_sym.setdefault(sym, set()):
                    continue
                seen_per_sym[sym].add(fid)
                filings_by_sym.setdefault(sym, []).append({
                    "id": fid,
                    "title": parsed["title"],
                    "detail": parsed["detail"],
                    "url": parsed["url"],
                    "pub_date": parsed["pub_date"],
                    "timestamp": parsed["timestamp"],
                    "symbol": sym,
                    "name": link_name,
                    "importance_level": int(parsed.get("importance_level") or 0),
                    "direction": parsed.get("direction") or "neutral",
                    "risk_tags": list(parsed.get("risk_tags") or []),
                })
    except Exception as exc:
        logger.warning("attach_t0_filings_failed err=%s", exc)
        return items

    for it in items:
        if str(it.get("source_tier") or "T1") == "T0":
            continue
        item_ts = float(it.get("timestamp") or 0)
        matched: list[dict] = []
        seen_fids: set[int] = set()
        for hit in it.get("stock_hits") or []:
            if not isinstance(hit, dict):
                continue
            sym = _bare_symbol(hit.get("ts_code") or hit.get("symbol") or "")
            if not sym:
                continue
            for filing in filings_by_sym.get(sym, ()):
                fid = int(filing["id"])
                if fid in seen_fids:
                    continue
                fts = float(filing.get("timestamp") or 0)
                if item_ts > 0 and fts > 0 and abs(item_ts - fts) > _T0_ATTACH_WINDOW_MS:
                    continue
                seen_fids.add(fid)
                matched.append({
                    "id": fid,
                    "title": filing["title"],
                    "detail": filing["detail"],
                    "url": filing["url"],
                    "pub_date": filing["pub_date"],
                    "symbol": filing["symbol"],
                    "name": filing["name"] or str(hit.get("name") or ""),
                    "importance_level": filing["importance_level"],
                    "direction": filing["direction"],
                    "risk_tags": filing["risk_tags"],
                })
        if matched:
            matched.sort(key=lambda f: (int(f.get("importance_level") or 0), str(f.get("pub_date") or ""), int(f["id"])), reverse=True)
            chosen = matched[:max_per_item]
            it["t0_filings"] = chosen
            max_fid = max(int(f["id"]) for f in chosen)
            cur_seq = int(it.get("seq") or it.get("id") or 0)
            if max_fid > cur_seq:
                it["seq"] = max_fid
    return items


def _get_full_pool_snapshot(
    source_ids: tuple[str, ...] | None = None,
    *,
    force_refresh: bool = False,
    scope: str = "focus",
) -> dict:
    """并发拉取多源直连快讯与巨潮 T0 公告，写入 SQLite 2 表并缓存视图快照（盘中 15s / 非盘中 60s）。"""
    sources = source_ids or DEFAULT_SOURCES
    cache_key = f"{','.join(sources)}|{scope}"
    cache_ttl = _current_cache_ttl_seconds()

    if not force_refresh:
        with _CACHE_LOCK:
            cached = _CACHE.get(cache_key)
        if cached and time.monotonic() - cached[0] < cache_ttl:
            return cached[1]

    all_items: list[dict] = []
    errors: list[str] = []

    def _fetch_eastmoney_entry(_sid: str) -> list[dict]:
        with _POLL_STATE_LOCK:
            prev_keys = _LAST_POLL_KEYS.get("eastmoney-724")
            if prev_keys is None:
                prev_keys = _seed_prev_poll_keys_from_db("eastmoney-724")
                if prev_keys:
                    _LAST_POLL_KEYS["eastmoney-724"] = set(prev_keys)
        return _fetch_eastmoney_724(prev_keys=prev_keys)

    fetchers: dict[str, Callable[[str], list[dict]]] = {
        "cls-telegraph": _fetch_source,
        "jin10": _fetch_source,
        "wallstreetcn-quick": _fetch_source,
        "gelonghui": _fetch_source,
        "eastmoney-724": _fetch_eastmoney_entry,
        "ths-724": lambda _sid: _DIRECT_ONLY_FETCHERS["ths-724"](),
        "sina-724": lambda _sid: _DIRECT_ONLY_FETCHERS["sina-724"](),
        "cninfo-t0": lambda _sid: _DIRECT_ONLY_FETCHERS["cninfo-t0"](),
    }
    valid_sids = [sid for sid in sources if sid in SOURCES and sid in fetchers]
    per_source_fetched: list[tuple[str, list[dict], float]] = []

    def _run_one(sid: str) -> tuple[str, list[dict] | None, float, str | None]:
        if not news_sources.circuit_allow(sid):
            return sid, None, 0.0, None
        t_start = time.monotonic()
        try:
            fetched = fetchers[sid](sid)
            latency_ms = (time.monotonic() - t_start) * 1000.0
            news_sources.circuit_record_ok(sid, latency_ms=latency_ms, count=len(fetched))
            return sid, fetched, latency_ms, None
        except Exception as exc:
            latency_ms = (time.monotonic() - t_start) * 1000.0
            news_sources.circuit_record_fail(sid, f"{type(exc).__name__}: {exc}")
            logger.warning("fetch_news_failed source=%s err=%s", sid, exc)
            return sid, None, latency_ms, f"{SOURCES[sid]}: {type(exc).__name__}"

    if len(valid_sids) <= 1:
        results = [_run_one(sid) for sid in valid_sids]
    else:
        results = []
        with ThreadPoolExecutor(max_workers=min(8, len(valid_sids))) as executor:
            futures = {executor.submit(_run_one, sid): sid for sid in valid_sids}
            for fut in as_completed(futures):
                results.append(fut.result())

    for sid, fetched, latency_ms, err in results:
        if err:
            errors.append(err)
        elif fetched is not None:
            per_source_fetched.append((sid, fetched, latency_ms))
            all_items.extend(fetched)

    if _use_legacy_history_store():
        view_items = merge_history(filter_focus_items(all_items))
        latest_seq = max((int(it.get("seq") or it.get("id") or 0) for it in view_items), default=0)
        latest_t0_seq = 0
    else:
        ingest_news_items(all_items)
        view_items, latest_seq, latest_t0_seq = _history_snapshot_with_cursors(
            scope=scope, clustered=(scope == "focus"),
        )
    # 仅在落盘提交成功后推进连续性基准，防 SQLite 写入失败导致下轮误判交集而永久漏采（Codex 盲审 P2）
    for sid, fetched, latency_ms in per_source_fetched:
        _record_poll_continuity(sid, fetched, latency_ms)
    snapshot = {
        "items": view_items,
        "sources": [SOURCES[s] for s in sources if s in SOURCES],
        "errors": errors,
        "updated_at": datetime.now(_CN_TZ).strftime("%Y-%m-%d %H:%M:%S"),
        "latest_seq": latest_seq,
        "latest_t0_seq": latest_t0_seq,
        "source_health": news_sources.source_health_snapshot(),
    }
    with _CACHE_LOCK:
        _CACHE[cache_key] = (time.monotonic(), snapshot)
    return snapshot


def get_news(
    source_ids: tuple[str, ...] | None = None,
    *,
    range_key: str | None = None,
    date: str | None = None,
    days: int | None = None,
    limit: int | None = None,
    scope: str = "focus",
    force_refresh: bool = False,
    since_seq: int | None = None,
    enrich_quotes: bool = True,
) -> dict:
    """聚合多源直连快讯与 T0 公告，支持 since_seq 增量游标、T0 挂载与个股芯片即时行情/连板富化。"""
    if force_refresh or scope != "focus":
        snapshot = _get_full_pool_snapshot(source_ids, force_refresh=force_refresh, scope=scope)
    else:
        snapshot = _get_full_pool_snapshot(source_ids)
    full_items: list[dict] = snapshot["items"]
    latest_seq = int(snapshot.get("latest_seq") or 0)
    if latest_seq <= 0 and full_items:
        latest_seq = max((int(it.get("seq") or it.get("id") or 0) for it in full_items), default=0)
    poll_interval_sec = _next_poll_interval_seconds()
    is_incremental = since_seq is not None and since_seq > 0

    has_window = bool(date or range_key)
    filtered = _filter_items_by_window(
        full_items, range_key=range_key, date=date, days=days,
    )

    # 增量快路径：库内无任何新行时直接返回空增量包，零重复渲染开销
    if is_incremental and latest_seq <= int(since_seq or 0):
        return {
            "items": [],
            "sources": list(snapshot["sources"]),
            "total": len(full_items),
            "pool_total": len(full_items),
            "range_total": len(filtered),
            "latest_seq": max(latest_seq, int(since_seq or 0)),
            "incremental": True,
            "poll_interval_sec": poll_interval_sec,
            "filter_version": FILTER_VERSION,
            "errors": list(snapshot["errors"]),
            "updated_at": snapshot["updated_at"],
            "source_health": dict(snapshot.get("source_health") or {}),
        }

    cap = limit if limit is not None else (
        _HISTORY_RANGE_RETURN_LIMIT if has_window else _HISTORY_RETURN_LIMIT
    )
    resp_latest_seq = latest_seq
    if is_incremental:
        # 2026-12-20 Codex 盲审 P0 修复：先在全量 filtered 上筛选 seq > cursor，绝不先截断再过滤；
        # 若期间有新 T0 法定公告落库，先为全量 filtered 挂接 T0 以刷新父卡 seq，否则直接按 seq > cursor 窄筛。
        cursor = int(since_seq or 0)
        if "latest_t0_seq" in snapshot:
            latest_t0_seq = int(snapshot.get("latest_t0_seq") or 0)
        else:
            latest_t0_seq = 0 if _use_legacy_history_store() else _current_db_max_t0_seq()
        t0_bound = latest_seq if latest_seq > 0 else None
        if latest_t0_seq > cursor:
            all_candidates = attach_t0_filings(
                attach_stock_hits([dict(item) for item in filtered]),
                max_id=t0_bound,
            )
            delta_all = [
                it for it in all_candidates
                if int(it.get("seq") or it.get("id") or 0) > cursor
            ]
        else:
            raw_delta = [
                dict(item) for item in filtered
                if int(item.get("seq") or item.get("id") or 0) > cursor
            ]
            delta_all = attach_t0_filings(attach_stock_hits(raw_delta), max_id=t0_bound)

        # 若增量条数超 cap，按 seq 升序取最早 cap 条并完整带上边界同 seq 组
        # （同一条 T0 公告挂多张父卡时共享同一 seq，不可在组内腰斩导致下一页 seq > cursor 永久跳过）
        if len(delta_all) > cap:
            delta_all.sort(key=lambda it: int(it.get("seq") or it.get("id") or 0))
            if cap <= 0:
                page_items = []
                resp_latest_seq = cursor
            else:
                cutoff_seq = int(delta_all[cap - 1].get("seq") or delta_all[cap - 1].get("id") or 0)
                page_items = [
                    it for it in delta_all
                    if int(it.get("seq") or it.get("id") or 0) <= cutoff_seq
                ]
                resp_latest_seq = cutoff_seq
                page_items.sort(key=lambda it: float(it.get("timestamp") or 0), reverse=True)
        else:
            page_items = delta_all
            resp_latest_seq = max(latest_seq, cursor)
    else:
        candidates = [dict(item) for item in filtered[:cap]]
        page_items = attach_t0_filings(
            attach_stock_hits(candidates),
            max_id=latest_seq if latest_seq > 0 else None,
        )

    enriched = attach_canonical_entities(attach_board_hits(page_items))
    quote_date = ""
    streak_date = ""
    if enrich_quotes and enriched:
        quote_date, streak_date = news_sources.enrich_stock_hits_market_context(
            enriched, allow_network_quotes=True,
        )
    elif enriched:
        _, streak_date = news_sources.enrich_stock_hits_market_context(
            enriched, allow_network_quotes=False,
        )

    resp = {
        "items": enriched,
        "sources": list(snapshot["sources"]),
        "total": len(full_items),
        "pool_total": len(full_items),
        "range_total": len(filtered),
        "latest_seq": resp_latest_seq,
        "incremental": is_incremental,
        "poll_interval_sec": poll_interval_sec,
        "filter_version": FILTER_VERSION,
        "errors": list(snapshot["errors"]),
        "updated_at": snapshot["updated_at"],
        "source_health": dict(snapshot.get("source_health") or {}),
    }
    if quote_date:
        resp["market_quote_date"] = quote_date
    if streak_date:
        resp["streak_date"] = streak_date
    return resp


def _next_poll_interval_seconds(now: datetime | None = None) -> int:
    """2026-12-20 P0 盘中低时延轮询节律：
    - 工作日盘中交易时段（09:15–11:35 / 12:55–15:05）：20s 一轮（落入 15–30s 区间）；
    - 工作日晚间公告澄清高峰（17:30–21:30）：60s 一轮；
    - 其余工作日活跃时段（08:30–23:30，含午休 11:36–12:54 与盘后过渡）：300s 一轮；
    - 深夜与周末：900s 一轮。
    """
    ref = now or datetime.now(_CN_TZ)
    is_weekday = ref.weekday() < 5
    minutes = ref.hour * 60 + ref.minute
    if is_weekday:
        if (9 * 60 + 15) <= minutes <= (11 * 60 + 35) or (12 * 60 + 55) <= minutes <= (15 * 60 + 5):
            return 20
        if (17 * 60 + 30) <= minutes <= (21 * 60 + 30):
            return 60
        if (8 * 60 + 30) <= minutes <= (23 * 60 + 30):
            return 300
    return 900


async def run_news_poll_scheduler(stop_event: asyncio.Event) -> None:
    """后台快讯轮询（2026-12-20 P0：盘中 20s / 晚间高峰 60s 穿透缓存抓全量直连多源+T0公告入 SQLite）。"""
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=15)
        return
    except asyncio.TimeoutError:
        pass

    while not stop_event.is_set():
        try:
            result = await asyncio.to_thread(get_news, force_refresh=True, enrich_quotes=False)
            try:
                import scheduler_health

                if result.get("errors") and not result.get("items"):
                    scheduler_health.record_failure("news_poll", RuntimeError("; ".join(result["errors"])))
                else:
                    scheduler_health.record_success("news_poll")
            except Exception:
                pass
        except Exception as exc:
            logger.warning("news_poll_scheduler_failed err=%s", exc)
            try:
                import scheduler_health

                scheduler_health.record_failure("news_poll", exc)
            except Exception:
                pass
        interval = _next_poll_interval_seconds()
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
            return
        except asyncio.TimeoutError:
            continue


@router.get("/realtime")
def realtime_news(
    sources: str | None = Query(None, description="逗号分隔的源 ID，默认 7 家直连快讯源+巨潮 T0 公告"),
    range: str | None = Query(None, description="日期窗口：today|yesterday|3d|7d|all"),
    date: str | None = Query(None, description="指定自然日 YYYY-MM-DD（配合 days 可查区间）"),
    days: int | None = Query(None, ge=1, le=30, description="与 date 配合的回看天数，默认 1"),
    limit: int | None = Query(None, ge=1, le=2000, description="返回条数上限（倒序截断）"),
    since_seq: int | None = Query(None, ge=0, description="增量游标：仅返回 seq > since_seq 的新增或印证更新条目"),
    force: bool = Query(False, description="是否穿透服务端短缓存强制刷新"),
):
    try:
        sids = tuple(s.strip() for s in sources.split(",") if s.strip()) if sources else None
        return get_news(
            sids,
            range_key=range,
            date=date,
            days=days,
            limit=limit,
            force_refresh=force,
            since_seq=since_seq,
        )
    except Exception as exc:
        logger.exception("realtime_news_failed")
        return JSONResponse(
            status_code=502,
            content={"error": "news_fetch_failed", "detail": str(exc)},
        )


@router.get("/stock/{symbol}")
def stock_news(
    symbol: str,
    days: int = Query(7, ge=1, le=30, description="回看天数"),
    limit: int = Query(12, ge=1, le=50),
    end_ms: int | None = Query(None, description="截止时间戳(ms)，历史补扫传入信号日终：只统计信号日已知信息"),
    positive_only: bool = False,
):
    """个股近 N 日相关快讯（L3 反查）：2026-12-20 Step 1 走 SQLite 全量库 + news_stock_links 索引。

    命中口径：news_stock_links / stock_hits 含该股票代码、标题/正文含 6 位代码或有效公司名。
    positive_only=True（进攻选股器专用）：仅返回明确正向催化，且窗口内存在明确负向风险/澄清时一律否决为空。
    end_ms（F9，2026-09-08 外部审查）：窗口上界=信号日终、下界=end_ms-N 日，
    缺省为当前时刻——补扫历史信号时不用当前新闻冒充信号日已知信息（同步约束 first_seen <= end_ms）。
    """
    symbol = symbol.strip()
    bare_sym = _bare_symbol(symbol)
    name = ""
    try:
        from tushare_client import get_stock_name

        name = get_stock_name(symbol) or ""
    except Exception:
        pass
    has_explicit_end = isinstance(end_ms, (int, float)) and end_ms > 0
    upper_ms = float(end_ms) if has_explicit_end else time.time() * 1000.0
    threshold_ms = upper_ms - days * 24 * 60 * 60 * 1000.0
    valid_name = bool(name) and len(name) >= 3 and name not in _GENERIC_STOCK_NAMES
    code_re = re.compile(rf"(?<!\d){re.escape(bare_sym)}(?!\d)") if re.fullmatch(r"\d{6}", bare_sym) else None

    if _use_legacy_history_store():
        with _HISTORY_LOCK:
            pool = [dict(item) for item in _history.values()]
        matches = []
        for item in pool:
            ts = float(item.get("timestamp") or 0)
            if ts < threshold_ms or ts > upper_ms:
                continue
            if has_explicit_end and float(item.get("first_seen") or ts) > upper_ms:
                continue
            hits = item.get("stock_hits") or []
            by_code = any(
                _bare_symbol(hit.get("ts_code") if isinstance(hit, dict) else hit) == bare_sym
                for hit in hits
            )
            full_text = f"{item.get('title') or ''} {item.get('detail') or ''}"
            by_name = valid_name and name in full_text
            by_text_code = bool(code_re and code_re.search(full_text))
            if by_code or by_name or by_text_code:
                matches.append(item)
    else:
        by_id: dict[int, dict] = {}
        with closing(db.get_conn()) as conn:
            _ensure_news_db_ready(conn)
            first_seen_clause = (
                " AND (CASE WHEN ni.first_seen > 0 THEN ni.first_seen ELSE ni.timestamp END) <= ?"
                if has_explicit_end else ""
            )
            # 1) 索引直查 news_stock_links（O(log N)）
            params: list = [bare_sym, threshold_ms, upper_ms]
            if has_explicit_end:
                params.append(upper_ms)
            rows = conn.execute(
                f"""SELECT ni.* FROM news_stock_links l
                    JOIN news_items ni ON ni.id = l.news_id
                    WHERE l.symbol = ? AND ni.timestamp BETWEEN ? AND ?{first_seen_clause}
                    ORDER BY ni.timestamp DESC""",
                params,
            ).fetchall()
            for row in rows:
                by_id[int(row["id"])] = _row_to_news_item(row)

            # 2) 公司名 / 6 位代码正文兜底（覆盖词典未就绪或仅写代码的快讯）
            like_clauses: list[str] = []
            like_params: list = [threshold_ms, upper_ms]
            if has_explicit_end:
                like_params.append(upper_ms)
            if valid_name:
                like_clauses.append("(ni.title LIKE ? OR ni.detail LIKE ?)")
                like_params.extend([f"%{name}%", f"%{name}%"])
            if code_re is not None:
                like_clauses.append("(ni.title LIKE ? OR ni.detail LIKE ?)")
                like_params.extend([f"%{bare_sym}%", f"%{bare_sym}%"])
            if like_clauses:
                fb_rows = conn.execute(
                    f"""SELECT ni.* FROM news_items ni
                        WHERE ni.timestamp BETWEEN ? AND ?{first_seen_clause}
                          AND ({' OR '.join(like_clauses)})
                        ORDER BY ni.timestamp DESC""",
                    like_params,
                ).fetchall()
                for row in fb_rows:
                    nid = int(row["id"])
                    if nid in by_id:
                        continue
                    item = _row_to_news_item(row)
                    full_text = f"{item.get('title') or ''} {item.get('detail') or ''}"
                    if (valid_name and name in full_text) or (code_re and code_re.search(full_text)):
                        by_id[nid] = item
            matches = _filter_superseded_revisions_conn(
                conn,
                list(by_id.values()),
                upper_ms=upper_ms if has_explicit_end else None,
                inclusive=True,
            )

    matches.sort(key=lambda item: float(item.get("timestamp") or 0), reverse=True)
    if positive_only is True:
        # 2026-12-20 Step 1 拍板：窗口内存在明确负向风险/澄清时一票否决正向催化加分
        if any(is_negative_risk_item(item) for item in matches):
            matches = []
        else:
            matches = [item for item in matches if is_positive_catalyst_item(item)]

    return {
        "symbol": symbol,
        "name": name,
        "days": days,
        "total": len(matches),
        "items": matches[:limit],
    }
