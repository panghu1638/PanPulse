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
import json
import logging
import re
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)
router = APIRouter()

_NEWSNOW_ENDPOINT = "https://newsnow.busiyi.world/api/s"
_NEWSNOW_UA = "Mozilla/5.0 (compatible; PanPulse/1.0)"
_BROWSER_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
_EASTMONEY_ENDPOINT = "https://np-listapi.eastmoney.com/comm/web/getFastNewsList"
# NewsNow 上游偶发 4xx/5xx，各源附带官方免费接口作为降级备源
_JIN10_ENDPOINT = "https://flash-api.jin10.com/get_flash_list?channel=-8200&vip=1"
_WALLSTREETCN_ENDPOINT = "https://api-one.wallstcn.com/apiv1/content/lives?channel=global-channel&limit=30"
_CACHE: dict[str, tuple[float, dict]] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_TTL_SECONDS = 60.0

# 滚动历史池：命中规则的重点条目累积于此，避免被上游 30 条窗口挤掉。
# L3 保留 7 天：周末复盘能看周五快讯，个股工作区可反查近7日相关条目
_HISTORY_PATH = Path(__file__).with_name("news_history.json")
# 上一份完整历史（2026-09-23 P1-H）：每次成功落盘前由主文件滚动生成，
# 主文件截断时 _load_history 从这里恢复
_HISTORY_BACKUP_PATH = Path(__file__).with_name("news_history.json.bak")
_HISTORY_TTL_MS = 7 * 24 * 60 * 60 * 1000.0  # 保留 7 天
_HISTORY_MAX_ITEMS = 5000
_HISTORY_RETURN_LIMIT = 500
_HISTORY_RANGE_RETURN_LIMIT = 1000
# subject: 事件键的同一事件窗口：同主体在此窗口内视为同一事件的连续电报，
# 窗口外是不同事件（新条目顶替旧的），与 _same_ai_event 的 30 分钟窗对齐
_SUBJECT_EVENT_WINDOW_MS = 30 * 60 * 1000.0
_history: dict[str, dict] = {}
_HISTORY_MTIME_NS: int | None = None
_HISTORY_LOCK = threading.Lock()

_CN_TZ = timezone(timedelta(hours=8))

# 财经快讯源（全部免费，无需 key）
SOURCES = {
    "cls-telegraph": "财联社电报",
    "jin10": "金十数据",
    "wallstreetcn-quick": "华尔街见闻",
    "gelonghui": "格隆汇",
    "eastmoney-724": "东方财富",
}

DEFAULT_SOURCES = ("cls-telegraph", "jin10", "wallstreetcn-quick", "eastmoney-724")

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

FILTER_VERSION = "two_layer_v5"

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


def match_focus_news(title: str, detail: str) -> dict | None:
    """Return rule evidence only when both entity and signal layers match.

    实体层包含 A股公司层：直接点名上市公司即实体命中（A股工作台里公司新闻
    最可操作）。券商策略观点类若无动作信号词仍会被信号层拦下。
    """
    if _is_noise_news(title, detail):
        return None
    normalized_text = _normalize_text(f"{title} {detail}")
    if not normalized_text:
        return None
    entity_text = _mask_minor_central_banks(normalized_text)

    matched_entities: list[str] = []
    matched_categories: list[str] = []
    # A股公司层优先：公司新闻的归类以公司为准，不被宏观词抢走
    company_hits = find_company_hits(f"{title} {detail}")
    if company_hits:
        matched_categories.append("A股公司")
        matched_entities.extend(hit["name"] for hit in company_hits)
    for category, keywords in ENTITY_GROUPS:
        matches = _matched_keywords(entity_text, keywords)
        if matches:
            matched_categories.append(category)
            matched_entities.extend(matches)

    matched_signals = _matched_keywords(normalized_text, SIGNAL_KEYWORDS)
    if not matched_entities or not matched_signals:
        return None
    return {
        "matched_entities": _prefer_specific_keywords(list(dict.fromkeys(matched_entities))),
        "matched_signals": _prefer_specific_keywords(list(dict.fromkeys(matched_signals))),
        "category": matched_categories[0],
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
    （英伟达的新闻不会硬挂中际旭创）。aliases 词典由调用方注入以便测试。
    """
    for item in items:
        item["stock_hits"] = find_company_hits(
            f"{item.get('title') or ''} {item.get('detail') or ''}", limit
        )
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
    """将同事件的新条目证据并入主条目：保留关键标的/板块/实体/信号与多源印证列表。"""
    merged = dict(primary)
    if not merged.get("detail") and incoming.get("detail"):
        merged["detail"] = incoming["detail"]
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
    # 合并东财 stockList（保留编辑标注板块码）
    stock_list = list(dict.fromkeys([*(merged.get("stockList") or []), *(incoming.get("stockList") or [])]))
    if stock_list:
        merged["stockList"] = stock_list
    sources = list(dict.fromkeys([*_corroborating_sources_of(merged), *_corroborating_sources_of(incoming)]))
    if len(sources) >= 2:
        merged["corroborating_sources"] = sources
    elif sources:
        merged.setdefault("corroborating_sources", sources)
    return merged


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
    return focused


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


def history_snapshot(before_ms: float | None = None) -> list[dict]:
    """Return a read-only focused-news pool copy, optionally bounded by known time."""
    _load_history()
    with _HISTORY_LOCK:
        items = [copy.deepcopy(item) for item in _history.values()]
    if before_ms is None:
        return sorted(items, key=lambda item: item.get("timestamp", 0), reverse=True)
    upper = float(before_ms)
    return sorted(
        (
            item for item in items
            if float(item.get("timestamp") or 0) > 0
            and float(item.get("timestamp") or 0) < upper
            and float(item.get("first_seen") or item.get("timestamp") or 0) < upper
        ),
        key=lambda item: item.get("timestamp", 0),
        reverse=True,
    )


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


_load_history()


def _fetch_source(source_id: str) -> list[dict]:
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
    for raw in (data.get("items") or [])[:30]:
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
        items.append({
            "source": SOURCES.get(source_id, source_id),
            "title": title,
            "detail": detail,
            "url": str(raw.get("url") or ""),
            "pub_date": dt_str,
            "timestamp": ts_ms,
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
    for raw in (data.get("data") or [])[:30]:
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
        items.append({
            "source": SOURCES["jin10"],
            "title": title or content,
            "detail": content if title else "",
            "url": f"https://www.jin10.com/flash/{raw.get('id') or ''}",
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
    for raw in ((data.get("data") or {}).get("items") or [])[:30]:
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
        items.append({
            "source": SOURCES["wallstreetcn-quick"],
            "title": title,
            "detail": str(raw.get("content_text") or "").strip(),
            "url": str(raw.get("uri") or ""),
            "pub_date": dt_str,
            "timestamp": ts_ms,
        })
    return items


_OFFICIAL_FALLBACKS = {
    "jin10": _fetch_jin10_official,
    "wallstreetcn-quick": _fetch_wallstreetcn_official,
}


def _fetch_eastmoney_724() -> list[dict]:
    """东方财富 7x24 快讯（免费，无需 key）。

    亮点是每条自带编辑标注的关联码（stockList）：
    90.BK*=东财板块（与判词宇宙同编码）、150.*=基金、116.*=港股、0/1.*=个股或ETF。
    板块码覆盖率高（约六成条目），是结构化板块联动的主力；个股码稀少，
    个股命中仍靠 5541 家词典（find_company_hits）——两条链路各用所长。
    """
    query = urllib.parse.urlencode({
        "client": "web", "biz": "web_724", "fastColumn": "102",
        "sortEnd": "", "pageSize": "50", "req_trace": "1",
    })
    req = urllib.request.Request(
        f"{_EASTMONEY_ENDPOINT}?{query}",
        headers={"Accept": "application/json", "User-Agent": _BROWSER_UA},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=6) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    items = []
    for raw in ((data.get("data") or {}).get("fastNewsList") or [])[:50]:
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
        code = str(raw.get("code") or "")
        items.append({
            "source": SOURCES["eastmoney-724"],
            "title": title,
            "detail": detail,
            "url": f"https://finance.eastmoney.com/a/{code}.html" if code else "",
            "pub_date": show_time,
            "timestamp": ts_ms,
            "stockList": [str(entry) for entry in (raw.get("stockList") or [])],
        })
    return items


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
            with _BOARD_NAME_LOCK:
                for code in batch:
                    name = str((quotes.get(code) or {}).get("name") or "")
                    if name:
                        _BOARD_NAME_CACHE[code] = name
                        _BOARD_NAME_FAILED_AT.pop(code, None)
                    else:
                        _BOARD_NAME_FAILED_AT[code] = now
                    _BOARD_NAME_PENDING.discard(code)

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


def _get_full_pool_snapshot(source_ids: tuple[str, ...] | None = None) -> dict:
    """拉取多源快讯并并入滚动池，缓存全池快照（60s TTL，不在缓存前截断 500）。"""
    sources = source_ids or DEFAULT_SOURCES
    cache_key = ",".join(sources)

    with _CACHE_LOCK:
        cached = _CACHE.get(cache_key)
    if cached and time.monotonic() - cached[0] < _CACHE_TTL_SECONDS:
        return cached[1]

    all_items: list[dict] = []
    errors: list[str] = []
    fetchers = {
        "cls-telegraph": _fetch_source,
        "jin10": _fetch_source,
        "wallstreetcn-quick": _fetch_source,
        "gelonghui": _fetch_source,
        "eastmoney-724": lambda sid: _fetch_eastmoney_724(),
    }
    for sid in sources:
        if sid not in SOURCES:
            continue
        try:
            all_items.extend(fetchers[sid](sid))
        except Exception as exc:
            logger.warning("fetch_news_failed source=%s err=%s", sid, exc)
            errors.append(f"{SOURCES[sid]}: {type(exc).__name__}")

    focused_items = merge_history(filter_focus_items(all_items))
    snapshot = {
        "items": focused_items,
        "sources": [SOURCES[s] for s in sources if s in SOURCES],
        "errors": errors,
        "updated_at": datetime.now(_CN_TZ).strftime("%Y-%m-%d %H:%M:%S"),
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
) -> dict:
    """聚合多个源的快讯，先按日期/范围过滤全池，再切片返回并附着标的/板块/主名。"""
    snapshot = _get_full_pool_snapshot(source_ids)
    full_items: list[dict] = snapshot["items"]
    has_window = bool(date or range_key)
    filtered = _filter_items_by_window(
        full_items, range_key=range_key, date=date, days=days,
    )
    cap = limit if limit is not None else (
        _HISTORY_RANGE_RETURN_LIMIT if has_window else _HISTORY_RETURN_LIMIT
    )
    page_items = [dict(item) for item in filtered[:cap]]
    enriched = attach_canonical_entities(attach_stock_hits(attach_board_hits(page_items)))
    return {
        "items": enriched,
        "sources": list(snapshot["sources"]),
        "total": len(full_items),
        "pool_total": len(full_items),
        "range_total": len(filtered),
        "filter_version": FILTER_VERSION,
        "errors": list(snapshot["errors"]),
        "updated_at": snapshot["updated_at"],
    }


def _next_poll_interval_seconds(now: datetime | None = None) -> int:
    """交易日活跃时段（周一~五 08:30–23:30）5 分钟一轮，其余/周末 15 分钟一轮。"""
    ref = now or datetime.now(_CN_TZ)
    is_weekday = ref.weekday() < 5
    minutes = ref.hour * 60 + ref.minute
    if is_weekday and (8 * 60 + 30) <= minutes <= (23 * 60 + 30):
        return 300
    return 900


async def run_news_poll_scheduler(stop_event: asyncio.Event) -> None:
    """轻量后台快讯轮询（2026-12-09 L2 进化审 P1-8）：不开页面也能持续累积 7 日池。"""
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=15)
        return
    except asyncio.TimeoutError:
        pass

    while not stop_event.is_set():
        try:
            result = await asyncio.to_thread(get_news)
            try:
                import scheduler_health

                if result.get("errors") and not result.get("items"):
                    scheduler_health.record_fail("news_poll", "; ".join(result["errors"]))
                else:
                    scheduler_health.record_ok("news_poll")
            except Exception:
                pass
        except Exception as exc:
            logger.warning("news_poll_scheduler_failed err=%s", exc)
            try:
                import scheduler_health

                scheduler_health.record_fail("news_poll", exc)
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
    sources: str | None = Query(None, description="逗号分隔的源 ID，默认财联社+金十+华尔街见闻+东方财富"),
    range: str | None = Query(None, description="日期窗口：today|yesterday|3d|7d|all"),
    date: str | None = Query(None, description="指定自然日 YYYY-MM-DD（配合 days 可查区间）"),
    days: int | None = Query(None, ge=1, le=30, description="与 date 配合的回看天数，默认 1"),
    limit: int | None = Query(None, ge=1, le=2000, description="返回条数上限（倒序截断）"),
):
    try:
        sids = tuple(s.strip() for s in sources.split(",") if s.strip()) if sources else None
        return get_news(sids, range_key=range, date=date, days=days, limit=limit)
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
):
    """个股近 N 日相关快讯（L3 反查）：历史池按标的片/公司名双向匹配。

    命中口径：stock_hits 含该 ts_code（词典直接命名）或 标题/正文含公司名。
    历史池保留 7 天，更早的无从查起。
    end_ms（F9，2026-09-08 外部审查）：窗口上界=信号日终、下界=end_ms-N 日，
    缺省为当前时刻——补扫历史信号时不用当前新闻冒充信号日已知信息。
    """
    symbol = symbol.strip()
    name = ""
    try:
        from tushare_client import get_stock_name

        name = get_stock_name(symbol) or ""
    except Exception:
        pass
    # end_ms 直调（非 HTTP）时缺省值是 FastAPI Query 对象而非 None——按无上界处理
    upper_ms = (
        float(end_ms)
        if isinstance(end_ms, (int, float)) and end_ms else time.time() * 1000
    )
    threshold_ms = upper_ms - days * 24 * 60 * 60 * 1000
    with _HISTORY_LOCK:
        pool = [dict(item) for item in _history.values()]
    matches = []
    for item in pool:
        ts = float(item.get("timestamp") or 0)
        if ts < threshold_ms or ts > upper_ms:
            continue
        hits = item.get("stock_hits") or []
        by_code = any(
            str(hit.get("ts_code") or "").split(".")[0] == symbol for hit in hits
        )
        # by_name 与词典构建同防线（2026-09-18 P2-13）：两字短名/通用名词
        # （如「机器人」）出现≠在说这家公司，宁漏勿误导
        by_name = (
            bool(name)
            and len(name) >= 3
            and name not in _GENERIC_STOCK_NAMES
            and name in f"{item.get('title') or ''}{item.get('detail') or ''}"
        )
        if by_code or by_name:
            matches.append(item)
    matches.sort(key=lambda item: item.get("timestamp", 0), reverse=True)
    return {
        "symbol": symbol,
        "name": name,
        "days": days,
        "total": len(matches),
        "items": matches[:limit],
    }
