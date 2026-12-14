"""主题家族：判词计数层的唯一事实源。

独立成模块供 decision_engine（判词/验收/信号）与 tushare_client（雷达摘要/
确认主线）共用，避免两者互相 import。

口径：逐板块判词保留为执行层（成分股/ETF 挂在板上）；计数、验收、信号记账、
主线摘要以家族为单位——同主题多板块是 1 个仓位决策，不是 N 个独立样本。

成员归属当前用关键词种子；待 sector_decision_history 攒满 ≥20 个交易日，
可把 family_of 的实现替换为协同度聚类（同涨同跌+资金同向），调用方接口不变。
"""
from __future__ import annotations

import re

# 统计/风格类板块：非可交易主线（涨跌停统计、市值风格、股池类），剔除出判词宇宙
# （2026-08-21 复查补漏：最近多板/2026一季报扭亏/央视50_曾漏网入库污染 verdict_stats，
#  另核全量 264 板名单补入宁组合/创业成份/股权集中/券商金股/趋势股/高低市净率/
#  价值股/行业龙头等股池统计板）
_STATISTICAL_SECTOR_PATTERN = re.compile(
    r"昨日|连板|多板|历史新高|热股|题材股|趋势股|权重股|行业龙头|AH股|风格|涨停|跌停|"
    r"破净|市净率|低价股|高价股|微盘|大盘|中盘|小盘|次新|ST板|绩优|亏损股|扭亏|"
    r"周期股|红利|价值股|股权集中|券商金股|宁组合|创业成份|央视"
)

# 2026-12-09 L2 进化审单源收敛：宽概念/风格统计/政策伞黑名单（供 decision_engine 与
# sector_balance_timeline 共用，防三视图口径分裂）。仅作用于动态板块，固定 38 板块（含红利/消费）恒放行。
_BROAD_CONCEPT_EXACT = frozenset({
    "回购计划", "央国企改革", "央企国企改革", "国企改革", "专精特新",
    "股东户数减少", "股东户数增加", "反转股", "中字头", "创投", "壳资源",
    "股权转让", "举牌", "送转预期", "高送转", "业绩预增", "预盈预增", "业绩预亏",
    "ST股", "破净股", "破发股", "破增发价股", "微盘股", "百元股", "低价股",
    "高价股", "次新股", "北交所概念", "福建自贸区", "新疆振兴", "西部大开发",
    "粤港澳大湾区", "一带一路", "乡村振兴", "雄安新区", "融资融券", "沪股通",
    "深股通", "MSCI中国", "标准普尔", "富时罗素", "上证50", "上证180", "沪深300",
    "深证100R", "中证500", "中证800", "中证1000", "创业板指", "创业板50", "科创50",
    "机构重仓", "基金重仓", "基金增仓", "基金减仓", "社保重仓", "QFII重仓",
    "保险新进", "外资背景", "国家大基金", "大盘成长", "大盘价值", "高市净率",
    "低市净率", "高市盈率", "低市盈率", "连续亏损", "长期破净", "昨日涨停",
    "昨日连板", "昨日首板", "昨日触板", "东方财富热股", "同花顺热股", "百日新高",
    "近期新高", "行业龙头", "宁组合", "茅指数", "AH股", "权重股", "大盘股",
    "中盘股", "小盘股", "互联网服务",
})

_BROAD_CONCEPT_KEYWORDS: tuple[str, ...] = (
    "回购计划", "国企改革", "专精特新", "股东户数", "反转股", "中字头", "壳资源",
    "股权转让", "送转", "预增", "预亏", "ST股", "破净", "破发", "破增发价",
    "市净率", "市盈率", "连续亏损", "微盘股", "百元股", "低价股", "高价股",
    "次新股", "北交所", "自贸区", "一带一路", "乡村振兴", "粤港澳", "京津冀",
    "长三角", "雄安", "西部大开发", "新疆振兴", "富时罗素", "MSCI", "标准普尔",
    "标普", "融资融券", "沪股通", "深股通", "昨日", "涨停", "跌停", "热股",
    "新高", "重仓", "基金增仓", "基金减仓", "外资背景", "保险新进", "大盘成长",
    "大盘价值", "权重股", "大盘股", "中盘股", "小盘股", "行业龙头", "宁组合",
    "茅指数", "AH股", "上证", "深证", "中证", "创业板", "科创50",
)

_PERIOD_REPORT_RE = re.compile(r"20\d{2}(?:年|中报|季报|年报|Q[1-4]|H[12])")

# 重叠克隆板折叠映射（供 decision_engine 与 sector_balance_timeline 共享）：
# 防止「半导体概念 / 芯片概念 / 半导体」在含概念模式下三倍重复计账。
_OVERLAP_CLONE_ALIASES: dict[str, str] = {
    "汽车整车": "乘用车",
    "商用车": "乘用车",
    "酿酒概念": "白酒",
    "芯片概念": "半导体",
    "国产芯片": "半导体",
    "第三代半导体": "第三代半导体",
    "黄金概念": "黄金",
    "CPO概念": "CPO",
    "PCB概念": "PCB",
    "消费电子概念": "消费电子",
    "锂电池概念": "电池",
    "电池技术": "电池",
    "精准诊断": "体外诊断概念",
    "通信技术": "5G概念",
    "独家药品": "特色药",
    "绿色电力": "电力",
    "调味品概念": "调味发酵品Ⅱ",
}


def is_broad_concept(
    name: str,
    *,
    is_dynamic: bool = True,
    board_kind: str = "",
) -> bool:
    """单一真源宽概念判定：固定跟踪板（含红利/消费）恒放行，动态宽概念/风格统计板一律拦截。"""
    if not is_dynamic:
        return False
    clean = str(name or "").strip()
    if not clean:
        return True
    if clean in _BROAD_CONCEPT_EXACT:
        return True
    if any(kw in clean for kw in _BROAD_CONCEPT_KEYWORDS):
        return True
    if _PERIOD_REPORT_RE.search(clean):
        return True
    return False


def canonical_overlap_key(sector: str) -> str:
    """将别名/「XX概念」克隆板归一到代表板块键，避免同链多壳重复占榜。"""
    clean = str(sector or "").strip().rstrip("ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ")
    mapped = _OVERLAP_CLONE_ALIASES.get(clean, clean)
    return mapped.rstrip("ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ").removesuffix("概念")

# 关键词种子：医药置首（含「药」字板块优先归医疗，避免落进消费）；
# AI/液冷/HBM/铜缆/CPO 同属算力一个仓位决策；未命中板块自成单板家族
_FAMILY_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("医药医疗", re.compile(r"药|医疗|诊断|CRO|疫苗|蛋白|健康|器械|疗法|细胞|病原|防疫|医美|眼科|口腔|血制品|生物制品")),
        # MLCC（2026-09-14 拍板）：被动元件归半导体电子（字面不含电子/元件）
        # 中芯/封装（2026-09-15 拍板）：代工龙头链与封测链，字面不含半导体/芯片
        # 氮化镓/蓝宝石（2026-09-16 拍板）：第三代半导体与LED衬底材料
        # 裸眼3D（2026-09-17 拍板）：显示技术链；用全名不用裸「3D」防误伤 3D打印(机械)
    ("半导体电子", re.compile(r"半导体|芯片|PCB|电子|元件|光刻|存储|面板|OLED|LED|MLCC|中芯|封装|封测|氮化镓|蓝宝石|裸眼3D")),
        # Web3.0/数据要素/虚拟数字人（2026-09-04 拍板）：AI/数据系字面匹配不到
    # 原关键词的三个漏网归通信算力；数字经济/数字货币等宽标签仍不收（字面不用裸「数字」）
    ("通信算力", re.compile(r"通信|5G|6G|IPv6|CPO|光模块|光通信|光纤|铜缆|算力|计算|服务器|数据中心|网络安全|量子|卫星|导航|WiFi|物联网|云计算|大数据|F5G|AI|人工智能|液冷|高带宽|英伟达|Web3\.0|数据要素|虚拟数字人|VPN")),
    # 军工线关键词（2026-09-03 拍板补齐）：军民融合/航母概念/地面兵装Ⅱ 此前
    # 各自成伪家族——字面不含「军工/航空」（军民融合≠军工、航母≠航空、
    # 兵装≠兵器），家族聚合漏掉整条军工线
        # 航海（2026-09-14 拍板，9/10 候选）：航海装备Ⅱ=船舶装备，字面不含船舶
    ("军工航天", re.compile(r"军工|军事|军民|航空|航天|船舶|舰船|航母|国防|兵器|兵装|大飞机|航海")),
    ("汽车", re.compile(r"汽车|乘用车|零部件|压铸|车联网|智能驾驶|自动驾驶|摩托车|客车|重卡")),
    # 饰品/珠宝首饰=金价下游外延（金店库存与金条零售，中国黄金/菜百/老凤祥
    # 跟着金价走），与黄金矿同一条链一个仓位决策（2026-08-22 拍板归集）
        # 橡胶/环氧丙烷/草甘膦/农化制品（2026-09-14 拍板）：化工链归资源周期（与化肥同口径）
    ("资源周期", re.compile(r"煤炭|钢铁|有色|黄金|小金属|稀土|石油|化工|化肥|化纤|铜|铝|锂矿|盐湖|石墨烯|超导|稀缺资源|油气|资源|气体|氦|饰品|珠宝|首饰|贵金属|白银|橡胶|环氧|草甘膦|农化")),
    # 券商独立家族（2026-09-03 拍板，用户实锤）：券商/证券是独立交易线
    # （贝塔属性、跟量能走），不与银行/地产混一个仓位决策——原 金融地产
    # 家族里的「证券」板一并拆出。互联网金融/参股期货归属未拍板保持单板。
    ("券商", re.compile(r"券商|证券")),
    ("金融地产", re.compile(r"银行|保险|信托|多元金融|地产|房地产")),
    # 「电源」（2026-09-03 拍板）：其他电源设备Ⅱ 此前伪家族（电源≠电力
    # 字面不匹配）；规则顺序保护：电源芯片先命中半导体电子
        # 集流体（2026-09-15 拍板）：复合集流体=电池材料，字面不含电池/锂电
    ("新能源电力", re.compile(r"光伏|风电|储能|电池|锂电|充电|电网|智能电网|特高压|氢能|核电|电力|绿电|碳|电源|集流体")),
    ("基建制造", re.compile(r"基建|建筑|建材|水泥|玻璃|机械|工程机械|工业母机|机器人|自动化|专精特新")),
    # 「消费」裸关键词（2026-09-03 拍板）：判词库跟踪的宽基「消费」板（#13
    # 消费票 0/7 的来源板）此前不含任何消费关键词、自成伪家族——家族判词
    # 聚合漏掉它。规则顺序天然保护：消费电子先命中半导体电子、消费建材
    # 先命中基建制造，裸「消费」宽板/新消费/文娱消费/可选消费归本家族。
        # 婴童（2026-09-17 拍板）：母婴零售链，字面不含消费系关键词
    ("消费白酒", re.compile(r"白酒|啤酒|食品|饮料|乳业|预制菜|零售|百货|服装|旅游|酒店|影视|游戏|传媒|宠物|家电|调味|人造肉|消费|婴童")),
    # 养殖业家族（2026-09-04 拍板，用户实锤「猪/鸡是养殖」）：从种植业拆出
    # 养殖线（猪肉概念/鸡肉概念此前伪家族）；猪/鸡/渔/牧/饲料归此
    ("养殖业", re.compile(r"养殖|渔业|牧业|饲料|猪|鸡")),
    # 种植业家族（2026-09-03 拍板；9/04 收编转基因、养殖线拆出后专司种植）：
    # 注意：农用机械先命中基建制造（机械在前）、农化制品/农药兽药属化工链两可
    # 暂不归（农药兽药含「药」先归医药是既有口径）。
    ("种植业", re.compile(r"种植|农业|土地流转|粮食|种业|棉花|林业|糖业|转基因")),
]

# 家族判词=成员加权多数方向：共振/撤退是完整确认（权重2），回流/修复/兑现是单日信号（权重1）
FAMILY_BULLISH_WEIGHT = {"mainline": 2, "reflow": 1, "repair": 1}
FAMILY_BEARISH_WEIGHT = {"retreat": 2, "distribution": 1}
FAMILY_STATE_RANK = {"mainline": 2, "reflow": 1, "repair": 1, "retreat": 2, "distribution": 1}


def is_statistical_sector(sector: str) -> bool:
    return bool(_STATISTICAL_SECTOR_PATTERN.search(str(sector or "")))


def family_of(sector: str) -> str:
    """板块 → 主题家族。未命中关键词的板块自成单板家族（绝不并入"其他"混合判词）。"""
    name = str(sector or "")
    for family, pattern in _FAMILY_RULES:
        if pattern.search(name):
            return family
    return name


def family_verdict(states: list[str]) -> dict | None:
    """家族判词：{direction, state}；无账本状态或平票（分歧）返回 None。"""
    bullish = sum(FAMILY_BULLISH_WEIGHT.get(state, 0) for state in states)
    bearish = sum(FAMILY_BEARISH_WEIGHT.get(state, 0) for state in states)
    if bullish == 0 and bearish == 0:
        return None
    if bullish == bearish:
        return None
    direction = "bullish" if bullish > bearish else "bearish"
    weights = FAMILY_BULLISH_WEIGHT if direction == "bullish" else FAMILY_BEARISH_WEIGHT
    tallies: dict[str, int] = {}
    for state in states:
        if state in weights:
            tallies[state] = tallies.get(state, 0) + weights[state]
    if not tallies:
        return None
    state = max(
        tallies,
        key=lambda name: (tallies[name], FAMILY_STATE_RANK.get(name, 0)),
    )
    return {"direction": direction, "state": state}


def family_side_members(members: list[dict], direction: str) -> list[dict]:
    """家族内属于胜方方向的成员（decision_state 或 state 字段都认）。"""
    table = FAMILY_BULLISH_WEIGHT if direction == "bullish" else FAMILY_BEARISH_WEIGHT
    return [
        member for member in members
        if str(member.get("decision_state") or member.get("state") or "") in table
    ]


def family_representative(members: list[dict], direction: str) -> dict | None:
    """代表板=胜方内成交额最大者（流动性贴着可执行标的，日间稳定）。"""
    side = family_side_members(members, direction)
    if not side:
        return None

    def _value(member: dict, key: str) -> float:
        raw = member.get(key)
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return -1.0
        return value if value == value else -1.0

    return max(side, key=lambda member: (_value(member, "amount_yi"), _value(member, "today_net_yi")))


def sector_matches_industry(sector: str, industry: str) -> bool:
    """个股行业 ↔ 判词板块匹配：按家族相等，不再用子串包含。

    子串匹配会把「消费电子」的利通电子挂到「消费」板块名下（消费 ⊂ 消费电子）；
    家族口径下 消费电子→半导体电子、消费→消费，不同族不匹配。
    """
    if not sector or not industry:
        return False
    return family_of(sector) == family_of(industry)
