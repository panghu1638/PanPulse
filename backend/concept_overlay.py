"""概念板块叠加层：修正「壳行业 ≠ 交易属性」的个股归属。

案例（2026-08-14 莲花控股 600186）：tushare 行业=食品/调味发酵 → 消费白酒家族，
实际跟随东财 BK1134 算力概念（11 日 +54.5%、3 涨停），食品饮料当日 -1.08% 完全
解释不了走势。行业壳会把这类票塞进错误家族的龙头池，污染家族判词证据。

数据源（东财公开接口，免账号，实测可用）：
- F10 核心题材 PageAjax：个股 → 全部板块归属；IS_PRECISE=1 的是精确概念，
  IS_PRECISE=0/None 的是行业壳/地域/风格标签，接口自己把两层分好了。
- ulist.np：批量行情（股票+板块混查），news_api 板块名解析用。

改判规则（保守，普票不受影响）：
只有「行业家族解释不了个股走势」（个股涨幅超出家族当日涨幅 3pp 以上）且
个股挂着当日更强的精确概念家族（概念家族涨幅 > 行业家族涨幅）时，才把
有效家族改判为概念家族；否则维持行业家族。改判后在 leaders/family 块
标注 matched_from=概念名，壳家族不丢弃（前端显示「壳行业」）。
"""

from __future__ import annotations

import gzip
import json
import logging
import re
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sector_family import family_of

logger = logging.getLogger(__name__)
from db import get_conn  # 成分日档存取（F8）

F10_URL = "https://emweb.securities.eastmoney.com/PC_HSF10/CoreConception/PageAjax"
ULIST_URL = "https://push2.eastmoney.com/api/qt/ulist.np/get"
_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

# 个股涨幅须超出行业家族当日涨幅这么多，才认为行业壳解释不了走势（才去查概念）
DIVERGE_MIN_GAP = 3.0
# 行业家族当日无账（东财口径行业常落不进判词宇宙，如「电气设备」）时：
# 行业解释不了走势，但要求个股当日有像样涨幅才按概念改判，普票不受影响
DIVERGE_ABS_MIN_PCT = 5.0
# 真行业同族概念簇的优先级门槛：同族簇 ≥ 全场最强簇的一半才允许优先——
# 千金药业·中药（病原体防治×4 vs 数字经济×7）该抢回医药线，但华映科技
# 那种消费电子×2 弱同族标签不得压过华为×7 强线（8/26 同日实锤）
SAME_FAMILY_MIN_RATIO = 0.5

_CACHE_FILE = Path(__file__).resolve().parent / "concept_cache.json"
_FETCH_TIMEOUT = 6.0
_MAX_CONCEPTS_RETURNED = 9

# 概念名别名：东财 F10 对同一条线会同时给简称与「概念」全称（8/26 同宇新材
# 同时挂 PCB / PCB概念），不归一就会把一条线拆成两个候选簇。
# 2026-11-10 盘中实测再补两对（储能/储能概念、短剧游戏/短剧互动游戏 各拆两组），
# 归向东财板块名（短剧互动游戏=BK1151），get_concept_board_code 直查即中
_CONCEPT_ALIASES = {"PCB": "PCB概念", "储能概念": "储能", "短剧游戏": "短剧互动游戏"}


def canonical_concept(name: str) -> str:
    """概念名归一：别名映射到全称，未命中原样返回。"""
    return _CONCEPT_ALIASES.get(str(name or ""), str(name or ""))


def _alias_concept(name: str) -> str:
    """反向别名（全称→简称）：映射查名未命中时的一次性重试。

    bkzj 兜底源的板块字典用简称「PCB」（2026-09-30 实测），F10 用全称
    「PCB概念」——只影响 get_concept_board_code 的查名路径，不进概念
    侧归一（那边是单向到全称，双向会破坏去重语义）。
    """
    reverse = {v: k for k, v in _CONCEPT_ALIASES.items()}
    return reverse.get(str(name or ""), str(name or ""))


def _canonical_concept_list(names: list[str]) -> list[str]:
    """概念列表归一 + 保序去重（PCB 与 PCB概念同源时只留全称一次）。"""
    seen: set[str] = set()
    result: list[str] = []
    for raw in names:
        name = canonical_concept(raw)
        if name and name not in seen:
            seen.add(name)
            result.append(name)
    return result

_cache_lock = threading.Lock()
_concept_cache: dict[str, dict] = {}  # symbol -> {"date": "YYYY-MM-DD", "concepts": [...]}
_cache_loaded = False


def _ensure_cache_loaded() -> None:
    global _cache_loaded
    if _cache_loaded:
        return
    with _cache_lock:
        if _cache_loaded:
            return
        try:
            raw = json.loads(_CACHE_FILE.read_text("utf-8"))
            if isinstance(raw, dict):
                _concept_cache.update(raw)
        except FileNotFoundError:
            pass
        except Exception:
            logger.exception("概念缓存文件读取失败")
        _cache_loaded = True


def _save_cache() -> None:
    """原子写盘：先写线程唯一的临时文件再 replace。并发写（后台富化线程与
    预热）时直接 write_text 可能把缓存截断成 0 字节（2026-08-25 16:32 实锤，
    当晚概念查询全空），replace 保证读者只见完整旧档或完整新档。
    注意：调用方可能已持 _cache_lock（get_stock_concepts 锁内调用），
    这里不能再拿锁，json.dumps 与旧实现同样容忍并发读。"""
    tmp = _CACHE_FILE.parent / f"{_CACHE_FILE.name}.{threading.get_ident()}.tmp"
    try:
        tmp.write_text(
            json.dumps(_concept_cache, ensure_ascii=False), "utf-8",
        )
        tmp.replace(_CACHE_FILE)
    except Exception:
        logger.exception("概念缓存文件写入失败")
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _f10_market_prefix(symbol: str) -> str:
    """东财 F10 的 code 参数形如 SH600186 / SZ002418 / BJ832566。"""
    code = str(symbol).split(".")[0].zfill(6)
    if code.startswith(("6", "9")):
        return f"SH{code}"
    if code.startswith(("4", "8")):
        return f"BJ{code}"
    return f"SZ{code}"


def _fetch_concepts_raw(symbol: str) -> list[str]:
    """F10 反查：返回精确概念板块名（按 BOARD_RANK 升序）。失败抛异常由调用方降级。

    头保持最简（UA 即可）：实测带 Referer 的完整浏览器头会触发 CDN 返回 gzip。
    """
    query = urllib.parse.urlencode({"code": _f10_market_prefix(symbol)})
    req = urllib.request.Request(
        f"{F10_URL}?{query}",
        headers={"Accept": "application/json", "User-Agent": "Mozilla/5.0"},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=_FETCH_TIMEOUT) as resp:
        raw = resp.read()
    if raw[:2] == b"\x1f\x8b" or (resp.headers.get("Content-Encoding") or "") == "gzip":
        raw = gzip.decompress(raw)
    data = json.loads(raw.decode("utf-8"))
    boards = data.get("ssbk") or []
    raw_names = [
        str(entry.get("BOARD_NAME") or "")
        for entry in boards
        if str(entry.get("IS_PRECISE") or "") == "1"
    ][:_MAX_CONCEPTS_RETURNED]
    return _canonical_concept_list(raw_names)


# A 股主板/创业板/科创板前缀：可转债(11/12)、北交所(43/83/87/92)等非 A 股
# 主体不进 F10 反查（股票接口必然失败，涨停池混入时会拖慢整个预热）
_A_SHARE_PATTERN = re.compile(r"^(?:60|00|30|68)\d{4}$")


def _valid_f10_count(value: object) -> int | None:
    """合法的非负整数 f10_count（排除 bool，Python 中 isinstance(True, int) 为 True）。"""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _needs_f10_refresh(entry: dict | None, trade_date: str) -> bool:
    """缓存是否需要重拉东财 F10（2026-12-10 L2 深度审查拍板）。

    三种需要：①无缓存；②缓存非当日；③老格式条目 `ths=True` 且缺
    `f10_count`——F10/THS 边界不可辨，必须补拉一次把边界写回来。
    无 `ths` 的当日正常条目不受影响（不重复刷新）。
    """
    if not entry:
        return True
    date = str(entry.get("date") or "")
    if date > trade_date:
        return False  # 已有更新日期的缓存：历史审查/回填不得用旧日覆盖
    if date != trade_date:
        return True
    return bool(entry.get("ths")) and "f10_count" not in entry


def get_stock_concepts(symbol: str, trade_date: str) -> list[str]:
    """个股精确概念（当日缓存，文件持久化，重启不重拉）。

    F10 偶发限流/抖动，失败隔 1 秒重试一次；仍失败返回 []（不缓存，下次再试）。
    非 A 股主体（可转债/北交所等）直接返回 []。

    2026-12-10 L2 深度审查拍板：写盘记 `f10_count`（东财 F10 精确概念条数），
    供 `peek_stock_concepts(prefer_f10=True)` 切出纯 F10 边界；历史老格式
    （`ths=True` 且缺 `f10_count`）命中当日时补拉一次 F10 恢复边界，失败则
    保留原缓存原样返回。
    """
    symbol = str(symbol).split(".")[0]
    if not symbol or not _A_SHARE_PATTERN.match(symbol):
        return []
    _ensure_cache_loaded()
    legacy_hit: dict | None = None
    with _cache_lock:
        hit = _concept_cache.get(symbol)
        if hit and hit.get("date") == trade_date:
            if hit.get("ths") and "f10_count" not in hit:
                legacy_hit = hit
            else:
                return _canonical_concept_list(list(hit.get("concepts") or []))
        elif hit and hit.get("date", "") > trade_date:
            # 已有更新日期的缓存：历史审查/回填不得用旧日覆盖当日概念
            return _canonical_concept_list(list(hit.get("concepts") or []))
    concepts: list[str] = []
    for attempt in range(2):
        try:
            concepts = _canonical_concept_list(_fetch_concepts_raw(symbol))
            break
        except Exception:
            if attempt == 0:
                time.sleep(1.0)
    if not concepts:
        logger.warning("F10概念反查失败 symbol=%s", symbol)
        if legacy_hit is not None:
            # 补拉失败：老格式缓存原样保留，不清空、不改写
            return _canonical_concept_list(list(legacy_hit.get("concepts") or []))
        return []
    with _cache_lock:
        _concept_cache[symbol] = {
            "date": trade_date, "concepts": concepts, "f10_count": len(concepts),
        }
        _save_cache()
    return concepts


def peek_stock_concepts(
    symbol: str,
    trade_date: str,
    *,
    allow_stale: bool = False,
    prefer_f10: bool = False,
) -> list[str]:
    """只读缓存的概念查询：未命中/过期返回 []，绝不发起网络请求。

    供 limit-pool 这类高频展示接口做尽力富化——概念缓存由判词引擎的
    工作台计算预热，冷缓存时自然回退行业口径，接口延迟不受影响。

    allow_stale=True：当日未命中时用该票任意日期的缓存（概念成分是慢变量）。
    仅涨停池改判路径开启——2026-11-10 盘中实锤：池内大批票缓存停在前一日，
    只认当日导致整批票不参与聚集计数、直接退回行业。

    prefer_f10=True：缓存带正整数 `f10_count` 时只返回前 `f10_count` 条
    （纯东财 F10 精确概念），切掉同花顺第二信源追加的尾巴——2026-12-10
    L2 深度审查实锤：桂林旅游被 THS 尾巴「影视概念」拖进传媒组。
    `f10_count` 缺失/为 0/非正整数（纯 THS 兜底或老格式）时降级返回全量。
    """
    _ensure_cache_loaded()
    with _cache_lock:
        hit = _concept_cache.get(str(symbol).split(".")[0])
        if hit and (allow_stale or hit.get("date") == trade_date):
            raw_concepts = list(hit.get("concepts") or [])
            f10_count = _valid_f10_count(hit.get("f10_count"))
            if prefer_f10 and f10_count and f10_count > 0:
                return _canonical_concept_list(raw_concepts[:f10_count])
            return _canonical_concept_list(raw_concepts)
    return []


def prefetch_concepts(symbols: list[str], trade_date: str, max_workers: int = 6) -> None:
    """批量预热概念缓存（涨停池/合力票改判前调用），失败静默。"""
    _ensure_cache_loaded()
    with _cache_lock:
        missing = [
            s for s in symbols
            if s and _needs_f10_refresh(_concept_cache.get(s), trade_date)
        ]
    if not missing:
        return
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        list(pool.map(lambda s: get_stock_concepts(s, trade_date), missing))


# 泛属性概念：官方资质/超大类标签（专精特新/新材料/高端装备），涨停聚集再多
# 也说明不了「这条线」——挂标票各有各的故事（8/26 同宇新材被专精特新×2
# 抢走 PCB 身份实锤）。不进归属候选，也计入 UMBRELLA 排除。
GENERIC_ATTRIBUTE_CONCEPTS = frozenset({
    "专精特新", "新材料", "高端装备",
    # 超跌股（2026-09-03 补收）：纯属性板块不是交易线——#13 9/1 批曾以
    # 「超跌股」板块回流态放票，同洲电子被标 sector=超跌股
    "超跌股",
    # 互联网金融（2026-09-04 拍板）：189 只大杂烩（金融IT软件 财富趋势/
    # 顶点软件 + 真券商 中金/方正 + 真银行 建行/中行 混装）——属性板不是
    # 交易线，不归券商也不归金融地产，按超跌股同款处理
    "互联网金融",
    # 2026-09-14 拍板：风格/资格标签三连（破发股、反转股=风格；科创板做市商=业务资格）
    "破发股", "反转股", "科创板做市商",
    # 2026-12-10 L2 深度审查拍板：伪伞补齐——摘帽/板块资格/资本运作属性标签，
    # 涨停聚集再多也说明不了交易线（与 sector_family 宽概念黑名单同源）
    "摘帽", "北交所概念", "中字头股票", "科创次新股", "新股与次新股",
    "股权转让", "股权转让(并购重组)", "并购重组概念", "创投",
})

# 泛概念伞/属性标签：覆盖面极广（国资/地域/指数成分/次新/风格/解禁类），
# 涨停聚集再多也只说明"这类属性的票都在涨"，不构成一条可交易的线——
# 不参与聚集归属。8/20 实锤：央国企改革聚 11 家（京投发展·地产/海南橡胶·
# 种植业/南京商旅·旅游互不相干）错标 5 票；一带一路聚 7 家同样是散属性。
UMBRELLA_CONCEPTS = frozenset({
    "央国企改革", "国企改革", "混改", "中字头",
    "一带一路", "京津冀一体化", "雄安新区", "长三角一体化", "粤港澳大湾区",
    "海南自贸区", "西部大开发", "东北振兴", "黄河流域生态保护",
    "深圳特区", "上海自贸区", "广东自贸区", "粤港自贸", "横琴新区", "成渝特区",
    "海西概念", "新疆振兴", "西藏振兴",
    # 乡村振兴（2026-09-02 补收）：与新疆/西藏/东北振兴同类的政策属性伞，
    # 不是交易线——9/1 以 16 家聚集（8 个行业的沾农票）排概念榜第 3，
    # 把青山纸业·造纸这类 CPO 孤票抢走归"乡村振兴"（用户实锤）。种植业
    # 线由 农业种植 精确概念表达（同日 10 家），伞标签不该抢线。
    "乡村振兴",
    "融资融券", "沪股通", "深股通", "机构重仓", "基金重仓", "社保重仓",
    "QFII重仓", "MSCI中国", "富时罗素", "标普道琼斯A股",
    "沪深300", "中证500", "上证180", "创业板综",
    "次新股", "近端次新股", "注册制次新股", "ST股", "低价股", "微盘股", "破净股",
    "高送转", "预盈预增", "预亏预减", "转债标的", "举牌", "股权激励",
    "昨日涨停", "昨日连板", "昨日触板", "百元股",
}) | GENERIC_ATTRIBUTE_CONCEPTS

# 政策伞子串根（2026-09-03 实锤：信达地产被「央企国企改革」改判——F10 同时存
# 在 央国企改革/央企国企改革 两个变体名，精确表只拦得住其中一个；凡含这些
# 子串的概念一律按伞处理，变体名不再绕过。注意勿加「一体化」——会误伤
# 车路云一体化这类真实交易线）
# 2026-09-14 拍板补根：京津冀/上海自贸 变体绕过实锤（9/8 经京津冀入选两只票）
UMBRELLA_KEYWORD_ROOTS = ("国企改革", "自贸", "京津冀")
# 财报伪伞（2026-12-10 L2 深度审查拍板）：带年份前缀的定期报告/业绩标签
# （「2026中报预增」「2025年报」）是财报属性不是交易线；无年份前缀的
# 「中报预增」「业绩预增」「年报」不误伤（可能是真实交易名）
_REPORT_UMBRELLA_RE = re.compile(r"^\d{4}(?:一季|中报|三季|年报|业绩|Q[1-4]|H[12])")


def is_umbrella_concept(concept: str) -> bool:
    """精确伞表 + 政策伞子串根判伞：归属/改挂/聚集各路径统一走这里。"""
    text = str(concept or "")
    return (
        text in UMBRELLA_CONCEPTS
        or any(root in text for root in UMBRELLA_KEYWORD_ROOTS)
        or bool(_REPORT_UMBRELLA_RE.search(text))
    )


# 泛/壳行业：桶标签说明不了交易身份（一般零售×3 各涨各的不是一条线）。
# 两层用途：①overlay 里这些行业即使池内 ≥2 家也不算「行业就是这条线」，
# 概念聚集可改判（streak≥2 也不拦——壳行业的连板票身份本就不在行业）；
# ②收盘审查的同花顺对照优先怀疑集。与前端 shared.ts GENERIC_SHELL_INDUSTRIES
# 同步维护（2026-08-25 汇通能源液冷错位案建立）。
# 「综合」与「综合行业」两种写法都在表里：东财 hybk 实际落「综合」
# （2026-08-25 炸板池实锤），「综合行业」防御性保留。
GENERIC_SHELL_INDUSTRIES = frozenset({
    "一般零售", "综合行业", "综合", "多元化经营", "多元化", "贸易", "商业百货", "零售",
    "专用设备", "通用设备", "其他电源设备", "其他电子", "塑料", "包装印刷",
    "家电零部件", "IT服务",
})

_THS_CONCEPT_URL = "http://basic.10jqka.com.cn/{code}/concept.html"
_THS_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
}
# 同花顺概念页的导航/按钮噪声
_THS_NOISE = {"常规概念", "缺少概念,我要投诉", "添加概念", "编辑概念", "核心概念", "新兴概念", "其他概念"}
# 已做过同花顺补全的 (symbol, date)，避免分钟级轮询反复打同花顺
_ths_enriched: set[tuple[str, str]] = set()
_enrich_lock = threading.Lock()


# 消费白酒宽家族内的互斥子桶（2026-12-10 L2 深度审查拍板）：家族表只到
# 「消费白酒」一层，旅游/传媒/酒饮/商贸其实是互不相干的线。窄同族判定
# 用于涨停池覆盖路径——「旅游及景区」不得被同家族的「文娱消费」改判。
_CONSUMER_FAMILY_SUBBUCKETS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("食品酒饮", ("白酒", "啤酒", "食品", "饮料", "乳业", "预制菜", "调味", "人造肉", "味蕾")),
    ("旅游酒店", ("旅游", "酒店", "景区", "冰雪")),
    ("传媒文娱", ("影视", "游戏", "传媒", "短剧", "出版", "广告")),
    ("零售商贸", ("零售", "百货", "商贸")),
    ("服装鞋帽", ("服装", "纺织", "鞋帽")),
    ("家电", ("家电",)),
    ("宠物", ("宠物",)),
    ("婴童", ("婴童",)),
)


def _overlay_same_family(industry: str, concept: str) -> bool:
    """涨停池同族校验：先比家族，宽家族「消费白酒」再按互斥子桶收窄。

    sector_family.family_of 把 旅游/传媒/白酒/商贸 全塞进「消费白酒」宽家族，
    涨停池覆盖路径若直接比家族，「旅游及景区×2」会被同家族的宽拼盘概念
    「文娱消费」改判（2026-12-10 实锤）。子桶互斥：各命中不同明确子桶即不同族。
    """
    industry_family = family_of(industry)
    if industry_family != family_of(concept):
        return False
    if industry_family != "消费白酒":
        return True

    def bucket_of(name: str) -> str | None:
        for bucket, keys in _CONSUMER_FAMILY_SUBBUCKETS:
            if any(key in name for key in keys):
                return bucket
        return None

    industry_bucket = bucket_of(industry)
    concept_bucket = bucket_of(concept)
    if industry_bucket and concept_bucket:
        return industry_bucket == concept_bucket
    return True


def _ths_concepts_raw(symbol: str) -> list[str]:
    """同花顺 F10 概念页解析（GBK）。东财 F10 概念漏标是常态（8/25 实锤：
    汇通能源液冷漏标、同花顺有），作第二信源。失败抛异常由调用方降级。

    只认概念表格的 <td class="gnName"> 单元格——页面标题/导航里的碎片
    （「概念题材」等）混进来会聚合出假簇（8/25 首版实锤：垃圾标签聚 32 家
    把整池改判），宁缺毋滥。
    """
    code = str(symbol).split(".")[0]
    req = urllib.request.Request(_THS_CONCEPT_URL.format(code=code), headers=_THS_HEADERS)
    with urllib.request.urlopen(req, timeout=8) as resp:
        raw = resp.read()
    html = raw.decode("gbk", errors="ignore")
    found: list[str] = []
    for name in re.findall(r'class="gnName"[^>]*>\s*([^<]+?)\s*</td>', html):
        name = name.strip()
        if name and name not in found and name not in _THS_NOISE:
            found.append(name)
    return found


def _enrich_concepts_background(symbols: list[str], trade_date: str) -> None:
    """后台补概念：冷缓存 F10 预热 + 同花顺并集合并（当日去重、限速）。

    fire-and-forget：接口返回不受影响，下一分钟轮询自然吃到富化结果
    （盘中轮询已是分钟级）。异常静默——补不上就维持行业口径诚实回退。

    2026-12-10 L2 深度审查拍板（F10/THS 边界隔离）：
    - F10 成功（hit.date==trade_date）：`concepts` = 东财 F10（正整数 f10_count）
      + THS 追加去重，写回 `f10_count` 不变——THS 只补尾巴，不得销毁 F10 边界；
    - F10 失败但有旧日缓存：**严禁丢弃旧日东财概念、严禁把 date 伪改成
      trade_date**——保留旧 date 与旧 `f10_count`，THS 追加去重到尾部并标
      `ths=True`，下次 F10 恢复后自动重拉；
    - 冷缓存且 F10 失败：写 `date=""`、`f10_count=0`、纯 THS 概念（供
      `allow_stale=True` 救壳票，`date=""` 确保 F10 恢复后必补拉）。
    """
    try:
        missing = [
            s for s in symbols
            if s and _needs_f10_refresh(_concept_cache.get(s), trade_date)
        ]
        if missing:
            prefetch_concepts(missing, trade_date)
        with _enrich_lock:
            todo = [
                s for s in symbols
                if (s, trade_date) not in _ths_enriched
            ]
            for s in todo:
                _ths_enriched.add((s, trade_date))
        for symbol in todo:
            try:
                time.sleep(0.25)
                ths = _ths_concepts_raw(symbol)
                if not ths:
                    continue
                with _cache_lock:
                    hit = _concept_cache.get(symbol)
                    if hit:
                        raw = list(hit.get("concepts") or [])
                        known_count = _valid_f10_count(hit.get("f10_count"))
                        entry_date = trade_date if hit.get("date") == trade_date else str(hit.get("date") or "")
                        if known_count is not None:
                            # 明确 F10 前缀边界：只对前 known_count 计 f10_count，绝不把旧 THS 尾巴吞进 F10
                            f10_canon = _canonical_concept_list(raw[:known_count])
                            old_tail = raw[known_count:]
                            merged = _canonical_concept_list(f10_canon + old_tail + ths)
                            new_f10_count: int | None = len(f10_canon)
                        elif hit.get("ths"):
                            # 老格式 ths=True 且缺 f10_count（F10 补拉失败）：边界不可辨，仅追加去重不伪造
                            merged = _canonical_concept_list(raw + ths)
                            new_f10_count = None
                        else:
                            # 无 ths 标记的纯东财旧条目：全量皆为 F10
                            f10_canon = _canonical_concept_list(raw)
                            merged = _canonical_concept_list(f10_canon + ths)
                            new_f10_count = len(f10_canon)
                    else:
                        # 冷缓存且 F10 失败：纯 THS 救壳，date="" 确保 F10 恢复后必补拉
                        merged = _canonical_concept_list(ths)
                        entry_date = ""
                        new_f10_count = 0
                    entry: dict = {"date": entry_date, "concepts": merged, "ths": True}
                    if new_f10_count is not None:
                        entry["f10_count"] = new_f10_count
                    _concept_cache[symbol] = entry
                _save_cache()
            except Exception:
                logger.exception("ths_concept_enrich_failed symbol=%s", symbol)
    except Exception:
        logger.exception("concept_enrich_background_failed")


def overlay_limit_pool_boards(
    pool: dict,
    trade_date: str,
    member_boards: set[str] | None = None,
    protected_symbols: set[str] | None = None,
) -> None:
    """涨停池板块归属：当日同线聚集口径（原位改写 pool.stocks 的展示字段）。

    旧的家族 diff 改判（effective_family）在涨停池水土不服：涨停票普遍 +10%，
    「个股涨幅超出行业家族 3pp」几乎票票触发；而家族表里大量概念各自成
    单板自家族（北交所概念/辅助生殖/央国企改革…），微弱正涨幅即可赢得改判
    （8/20 京投发展被标「北交所概念」、风范股份被标「央国企改革」实锤）。
    涨停池的板块归属应回答「这只板属于今天哪条线」，用池内聚集做证据：
    - 行业当日 ≥2 家涨停 → 行业就是这条线，维持行业（不把 化药×12 拆碎）；
    - 行业孤票 → 在其精确概念中找当日 ≥2 家涨停的概念（同概念涨停聚集），
      择聚集最多者；平票优先判词成员板（member_boards），再按名称升序；
      泛概念伞（UMBRELLA_CONCEPTS）不参与——属性聚集不是交易线；
      真行业（非泛壳）同族概念簇达到全场最强簇一半时优先：千金药业·中药
      被数字经济×7 抢走、万泰生物·医疗器械被 DeepSeek×5 抢走都是跨家族
      宽标签实锤（8/26），病原体防治×4 够强就抢回医药线；华映科技那种
      消费电子×2 弱同族标签不得压过华为×7 强线；
    - 无任何聚集证据 → 维持行业（诚实回退，不用冷概念硬解释）。
    - protected_symbols=个股覆盖表当前生效的 symbol：身份已人工拍板（天洋光
      模块/液冷五票/同宇PCB/上海洗霸固态电池等），概念簇不得再抢走归属——
      8/26 实锤：同宇新材被专精特新×2、上海洗霸被华为概念×4 改判错位。

    只读概念缓存（peek_stock_concepts，判词工作台预热），冷缓存/缺行业
    自然回退行业口径，不发起网络请求。改判写 board_display/concept/
    shell_industry/concept_count（聚集家数，前端 tooltip 用）。
    """
    from collections import Counter

    stocks = pool.get("stocks") or []
    if not stocks:
        return
    members = member_boards or set()
    protected = {str(s).split(".")[0] for s in (protected_symbols or set())}
    industry_count: Counter = Counter()
    concept_count: Counter = Counter()
    concepts_by_symbol: dict[str, list[str]] = {}
    f10_concepts_by_symbol: dict[str, list[str]] = {}
    for stock in stocks:
        industry = str(stock.get("industry") or "")
        stock["board_display"] = industry
        if industry:
            industry_count[industry] += 1
        symbol = str(stock.get("symbol") or "").split(".")[0]
        concepts = peek_stock_concepts(symbol, trade_date, allow_stale=True)
        if concepts:
            concepts_by_symbol[symbol] = concepts
            for concept in set(concepts):
                if not is_umbrella_concept(concept):
                    concept_count[concept] += 1
        # 非壳真行业票只认纯 F10 精确概念候选（切掉 THS 追加的宽标签尾巴）；
        # 壳行业与 F10 为空的票仍从全部 concepts 选，保障汇通能源类壳票兜底
        f10_concepts = (
            peek_stock_concepts(symbol, trade_date, allow_stale=True, prefer_f10=True)
            if industry not in GENERIC_SHELL_INDUSTRIES
            else concepts
        )
        if f10_concepts:
            f10_concepts_by_symbol[symbol] = f10_concepts
    for stock in stocks:
        industry = str(stock.get("industry") or "")
        # 行业 ≥2 家涨停：行业本身就是今日的线，不再拆到概念；
        # 连板票（streak≥2）是线的龙头，身份就是行业——概念改判只服务首板新票。
        # 例外：泛/壳行业（一般零售/专用设备这类桶标签）说明不了身份，×N 家
        # 也各涨各的不算一条线（8/25 汇通能源·一般零售 液冷错位案）——
        # 壳行业票无论连板与否都允许概念聚集改判
        shell_industry = industry in GENERIC_SHELL_INDUSTRIES
        try:
            streak = int(stock.get("streak") or 1)
        except (TypeError, ValueError):
            streak = 1
        covering = False
        if not shell_industry and (industry_count.get(industry, 0) >= 2 or streak >= 2):
            # 概念簇把行业簇完整聚起（聚集数 ≥ 行业家数）时用市场线名
            # （2026-09-03 美诺华实锤：化学制药×2 恰是减肥药×2 同一批票，
            # 「化学制药」是行业分类不是当天的线）；概念簇更弱时维持行业
            # （8/20 化药×12 不拆碎原意不变）。连板票的行业龙头身份不参与。
            if streak >= 2 or industry_count.get(industry, 0) < 2:
                continue
            min_cluster = industry_count.get(industry, 0)
            covering = True
        else:
            min_cluster = 2
        symbol = str(stock.get("symbol") or "").split(".")[0]
        candidates = [
            (concept_count[concept], 1 if concept in members else 0, concept)
            for concept in f10_concepts_by_symbol.get(symbol, concepts_by_symbol.get(symbol, []))
            if concept_count.get(concept, 0) >= min_cluster
        ]
        if not candidates:
            continue
        if symbol in protected:
            continue
        if covering:
            # 覆盖路径只认同族概念（给同一条线起市场名），跨家族宽标签不抢——
            # 9/3 美诺华案第二刀：减肥药×2 覆盖化学制药×2，不得被机器人概念×10
            # （全场最强簇、美诺华 F10 边缘挂着）抢走；无同族覆盖概念则保行业。
            # 宽拼盘概念（DIGEST_BROAD_CONCEPTS，如「文娱消费」）不参与覆盖：
            # 2026-12-10 实锤——旅游及景区×2 被「文娱消费」改判成跨类大杂烩
            candidates = [
                candidate for candidate in candidates
                if candidate[2] not in DIGEST_BROAD_CONCEPTS
                and _overlay_same_family(industry, candidate[2])
            ]
            if not candidates:
                continue
        elif not shell_industry:
            same_family_candidates = [
                candidate for candidate in candidates
                if _overlay_same_family(industry, candidate[2])
            ]
            best_count = max(candidate[0] for candidate in candidates)
            if (
                same_family_candidates
                and max(candidate[0] for candidate in same_family_candidates)
                >= best_count * SAME_FAMILY_MIN_RATIO
            ):
                candidates = same_family_candidates
        cluster, _, concept = min(candidates, key=lambda item: (-item[0], -item[1], item[2]))
        stock["board_display"] = concept
        stock["concept"] = concept
        stock["shell_industry"] = industry
        stock["concept_count"] = cluster

    # 盘中自适配预热（fire-and-forget 后台线程）：泛/壳行业 + 行业孤票里
    # 仍显示行业（无概念证据）的票，补 F10（冷缓存）+ 同花顺（漏标第二信源）。
    # 分钟级轮询下一轮吃到富化结果——错位标签的收敛时延 ≈ 一两分钟，
    # 不再依赖盘后修复（8/25 用户拍板「盘中就要用」）。
    # 另：缓存非当日的票一律补（2026-11-10 实锤：行业≥2 家/已改判的票从不
    # 刷新，只能靠旧缓存兜底，聚集计数长期失真）
    try:
        with _cache_lock:
            stale = {
                symbol for symbol in (
                    str(stock.get("symbol") or "").split(".")[0] for stock in stocks
                )
                if _needs_f10_refresh(_concept_cache.get(symbol), trade_date)
            }
        suspect = [
            str(stock.get("symbol") or "").split(".")[0]
            for stock in stocks
            if (
                (
                    (str(stock.get("industry") or "") in GENERIC_SHELL_INDUSTRIES
                     or industry_count.get(str(stock.get("industry") or ""), 0) == 1)
                    and not stock.get("concept")
                )
                or str(stock.get("symbol") or "").split(".")[0] in stale
            )
            and str(stock.get("symbol") or "").split(".")[0] not in protected
        ]
        suspect = [s for s in dict.fromkeys(suspect) if s]
        if suspect:
            threading.Thread(
                target=_enrich_concepts_background,
                args=(suspect, str(trade_date)),
                daemon=True,
            ).start()
    except Exception:
        logger.exception("concept_enrich_trigger_failed")


# ---------------- 定格分组（概念线为纲，2026-11-10 用户拍板） ----------------
# 只产出 digest_board（+证据字段）供盘中节奏「板块涨停定格」消费，
# board_display/concept 等既有字段不动（选股器/游资/复盘十余处依赖）。

# 上下位概念并成一条线（D3）：映射在别名归一之后执行
LINE_FAMILIES = {
    "机器人": ("机器人概念", "人形机器人", "减速器"),
    "AI应用": ("人工智能", "AI应用", "AIGC概念"),
    # 2026-11-10 用户拍板：传媒题材并一条线（11-10 回放拆成 文娱消费/短剧/
    # 谷子经济/传媒 四组）；线名取同花顺一级「传媒」，未入线的传媒散票同组。
    # 2026-12-10 L2 深度审查拍板：「文娱消费」移出线族——它是横跨旅游/影视/
    # 零售的宽拼盘（桂林旅游被拖进传媒组的根因），改入 DIGEST_BROAD_CONCEPTS
    "传媒": ("影视概念", "短剧互动游戏", "谷子经济", "网络游戏", "手机游戏", "文化传媒概念"),
}
_LINE_OF = {concept: line for line, members in LINE_FAMILIES.items() for concept in members}
# 定格专用宽标签（D11，不进全局伞表）：11-10 模拟中它们排进前 3 把散票聚成假线
DIGEST_BROAD_CONCEPTS = frozenset({"电池技术", "通信技术", "新能源车", "新型工业化",
                                   "新股与次新股",  # 11-04 回放成线：次新属性（全局伞表已收「次新股」）
                                   "文娱消费"})  # 2026-12-10 L2 深度审查拍板：旅游/影视/零售宽拼盘
DIGEST_CORE_TOP_N = 3  # D2：剔伞/宽标签后的前 3 位才算核心概念
STRONG_LINE_MIN = 3    # D5/D10：按核心概念挂标与实际组员都要 ≥3 家才成线
# 一级大类 → 东财资金板块（子任务 C）：只收高置信同指，拿不准不进表——
# 前端取不到板块资金时退回组内涨停票主力净额加总，宁缺不硬翻
DIGEST_FUND_ALIASES = {
    "机械设备": "机械", "有色金属": "有色", "基础化工": "化工", "公用事业": "电力", "石油石化": "石油",
    # 概念线名 → 跟踪板同指（12 日回放组头资金常因此落「组内票」）
    "消费电子概念": "消费电子", "光伏概念": "光伏", "黄金概念": "黄金", "半导体概念": "半导体", "PCB概念": "PCB",
}
# 小线并大类（2026-11-10 用户拍板）：实际组员 <5 且 ≥60% 来自同一一级行业的线
# 解散回各自大类——创新药×4/医药生物×4、味蕾经济/农业种植/食品饮料 这类同大类拆碎
DIGEST_FOLD_MAX_MEMBERS = 5
DIGEST_FOLD_L1_SHARE = 0.6


def digest_fund_boards(board: str) -> list[str]:
    """定格组名 → 东财资金板块候选（同名 → 线族成员 → 一级别名），去重保序。"""
    names = [board, *LINE_FAMILIES.get(board, ()), DIGEST_FUND_ALIASES.get(board, "")]
    return [name for name in dict.fromkeys(names) if name]


def _digest_core_lines(concepts: list[str]) -> list[str]:
    core = [c for c in concepts if not is_umbrella_concept(c) and c not in DIGEST_BROAD_CONCEPTS]
    return list(dict.fromkeys(_LINE_OF.get(c, c) for c in core[:DIGEST_CORE_TOP_N]))


def assign_digest_boards(
    stocks: list[dict],
    trade_date: str,
    direction: str,
    l1_map: dict[str, str],
    protected_symbols: set[str] | None = None,
    *,
    keep_existing: bool = False,
) -> None:
    """定格分组键（原位写 digest_board / digest_l2 / 入线票 digest_line_count）。

    up 池：核心概念（剔伞与宽标签后前 3 位，经线族归并）池内 ≥3 家成线，
    票归挂标最多的线（平票按个股概念位次、名称）；分配后实际组员 <3 的线
    逐条解散重分（防弱线把传媒拆碎）；归不进线的按同花顺一级大类（l1_map，
    缺则东财 industry）。连板票同样入线；protected 票保持覆盖行业、不计数。
    broken/down 池只按一级大类。keep_existing=True（收盘存档）且全池已带
    digest_board 时原样保留——live 池对象被接口缓存原位复用，必须每轮重算。
    """
    from collections import Counter

    if not stocks:
        return
    if keep_existing and all(stock.get("digest_board") for stock in stocks):
        return
    protected = {str(s).split(".")[0] for s in (protected_symbols or set())}

    def l1_of(stock: dict) -> str:
        return l1_map.get(str(stock.get("ts_code") or "")) or str(stock.get("industry") or "")

    core_by_index: dict[int, list[str]] = {}
    for index, stock in enumerate(stocks):
        stock.pop("digest_line_count", None)
        stock.pop("digest_fund_boards", None)
        stock["digest_l2"] = str(stock.get("industry") or "")
        symbol = str(stock.get("symbol") or "").split(".")[0]
        if direction != "up" or symbol in protected:
            continue
        core_by_index[index] = _digest_core_lines(
            peek_stock_concepts(symbol, trade_date, allow_stale=True, prefer_f10=True)
        )

    # 第 3 位跨大类不入线（用户拍板）：线的主体大类=第 1/2 位挂标票最多的一级
    # 行业（无第 1/2 位挂标的线退用全部挂标票——10-30 氢能源×3 全是跨大类
    # 第 3 位）；第 3 位挂标且自身一级≠主体大类 → 不算核心（锦江酒店→AI应用 类）。
    # 豁免（2026-12-10 L2 深度审查拍板）：股票自身一级行业 == 该概念线名时保留——
    # 线名本就是同花顺一级大类（如「传媒」），真本大类票挂第 3 位不得被
    # 异大类临时占多数反杀
    strong_l1: dict[str, Counter] = {}
    any_l1: dict[str, Counter] = {}
    for index, core in core_by_index.items():
        for pos, line in enumerate(core):
            bucket = strong_l1 if pos < 2 else any_l1
            bucket.setdefault(line, Counter())[l1_of(stocks[index])] += 1
    main_l1 = {
        line: min(c.items(), key=lambda kv: (-kv[1], kv[0]))[0]
        for line, c in {**any_l1, **strong_l1}.items()
    }
    line_count: Counter = Counter()
    for index, core in core_by_index.items():
        if len(core) >= 3 and core[2] in main_l1 and l1_of(stocks[index]) != main_l1[core[2]]:
            if l1_of(stocks[index]) != core[2]:
                del core[2]
        line_count.update(core)

    active = {line for line, count in line_count.items() if count >= STRONG_LINE_MIN}
    while True:
        chosen: dict[int, str] = {}
        for index, core in core_by_index.items():
            candidates = [(-line_count[line], pos, line) for pos, line in enumerate(core) if line in active]
            if candidates:
                chosen[index] = min(candidates)[2]
        members = Counter(chosen.values())
        weak = [line for line in active if members[line] < STRONG_LINE_MIN]
        if not weak:
            break
        # 一次只解散最弱的一条：它的票改投后可能把别的弱线补足
        active.discard(min(weak, key=lambda line: (members[line], line_count[line], line)))

    # 小线并大类：组员各回自己的一级大类（不改投别的线）。
    # 同名一级大类线防反客为主（2026-12-10 L2 深度审查拍板）：线名本身是
    # 同花顺一级大类（如「传媒」）且实际组员中本大类占比严格 <50%（异大类
    # 临时占多数反客为主）时，无论人数是否已达 DIGEST_FOLD_MAX_MEMBERS 一律
    # 强制解散——真传媒票回「传媒」组，旅游/商贸票各回各自一级大类
    by_line: dict[str, list[int]] = {}
    for index, line in chosen.items():
        by_line.setdefault(line, []).append(index)
    l1_names = set(l1_map.values())
    for line, indexes in by_line.items():
        if line in l1_names:
            l1_counts = Counter(l1_of(stocks[i]) for i in indexes)
            if l1_counts.get(line, 0) * 2 < len(indexes):
                for index in indexes:
                    del chosen[index]
                continue
        if len(indexes) >= DIGEST_FOLD_MAX_MEMBERS:
            continue
        top, top_n = min(Counter(l1_of(stocks[i]) for i in indexes).items(), key=lambda kv: (-kv[1], kv[0]))
        if top != line and top_n / len(indexes) >= DIGEST_FOLD_L1_SHARE:
            for index in indexes:
                del chosen[index]

    for index, stock in enumerate(stocks):
        symbol = str(stock.get("symbol") or "").split(".")[0]
        if direction == "up" and symbol in protected:
            stock["digest_board"] = str(stock.get("industry") or "")
        elif index in chosen:
            stock["digest_board"] = chosen[index]
            stock["digest_line_count"] = line_count[chosen[index]]
        else:
            stock["digest_board"] = l1_of(stock)
        if direction == "up":
            # 组头资金只在涨停区：候选随组名下发，前端按资金档依序取
            stock["digest_fund_boards"] = digest_fund_boards(stock["digest_board"])


def effective_family(
    symbol: str,
    industry: str,
    stock_pct: float | None,
    family_pcts: dict[str, float | None],
    trade_date: str,
    concepts_provider=None,
    family_members: dict[str, list[str]] | None = None,
) -> tuple[str, str | None]:
    """个股有效家族：{(家族, 改判依据概念名|None)}。

    家族当日涨幅表 family_pcts 来自判词引擎 get_family_verdict_map
    （{family: 代表板 pct_chg}）。盘中判词未落库时表为空 → 维持行业家族。
    family_members 供并列时择据：同一概念家族挂多个概念时，优先引用
    判词引擎实际跟踪的成员板（如 通信算力→算力概念），标注可点可追溯。
    注意：此口径面向普票分歧归因，涨停池展示请用 overlay_limit_pool_boards。
    """
    ind_family = family_of(industry or "")
    try:
        stock_pct = float(stock_pct) if stock_pct is not None else None
    except (TypeError, ValueError):
        stock_pct = None
    if stock_pct is None or not family_pcts:
        return ind_family, None
    ind_pct = family_pcts.get(ind_family)
    try:
        ind_pct = float(ind_pct) if ind_pct is not None else None
    except (TypeError, ValueError):
        ind_pct = None
    if ind_pct is None:
        # 行业家族当日无账（东财口径行业如「电气设备」自成单板、判词不跟踪）：
        # 行业解释不了走势，但普票不动——要求当日 ≥5% 才去查概念
        if stock_pct < DIVERGE_ABS_MIN_PCT:
            return ind_family, None
    elif stock_pct - ind_pct < DIVERGE_MIN_GAP:
        # 行业家族解释得了（或没有当日账），不查概念不改判
        return ind_family, None
    provider = concepts_provider or get_stock_concepts
    try:
        concepts = provider(symbol, trade_date)
    except Exception:
        return ind_family, None
    best: tuple[float, str, str, bool] | None = None  # (家族涨幅, 家族, 概念名, 是否成员板)
    for concept in concepts:
        if is_umbrella_concept(concept):
            # 政策伞/属性标签不作为改挂证据（2026-09-02 #12 实锤：芒果超媒被
            # F10「乡村振兴」改挂进消费白酒家族、误标乡村振兴板块——伞标签抢线，
            # 与涨停池展示层 a537d33 排除同理）
            continue
        family = family_of(concept)
        if family == ind_family:
            continue
        try:
            family_pct = float(family_pcts.get(family))
        except (TypeError, ValueError):
            continue
        if family_pct <= 0 or (ind_pct is not None and family_pct <= ind_pct):
            continue
        is_member = concept in ((family_members or {}).get(family) or [])
        if (
            best is None
            or family_pct > best[0]
            or (family_pct == best[0] and is_member and not best[3])
        ):
            best = (family_pct, family, concept, is_member)
    if best:
        return best[1], best[2]
    return ind_family, None


def batch_quotes(secids: list[str], fields: str = "f2,f3,f12,f14") -> dict[str, dict]:
    """ulist.np 批量行情：{代码: {close, pct_chg, name}}，代码含市场前缀（如 BK1134/600186）。

    供 news_api 板块名解析等免登录场景使用；注意返回的是最新快照，
    历史日期的收盘价仍须走 tushare 日线，不能用这里。
    """
    if not secids:
        return {}
    query = urllib.parse.urlencode({
        "secids": ",".join(secids), "fields": fields, "fltt": 2, "invt": 2,
    })
    req = urllib.request.Request(
        f"{ULIST_URL}?{query}",
        headers={"Accept": "application/json", "User-Agent": _BROWSER_UA},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=_FETCH_TIMEOUT) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    result: dict[str, dict] = {}
    for item in (data.get("data") or {}).get("diff") or []:
        code = str(item.get("f12") or "")
        if not code:
            continue
        result[code] = {
            "name": str(item.get("f14") or ""),
            "close": item.get("f2"),
            "pct_chg": item.get("f3"),
            "open": item.get("f17"),
            "pre_close": item.get("f18"),
        }
    return result


# ---------------- BK 正向：板块名 → 代码 → 成分股 ----------------

_CLIST_URL = "https://push2.eastmoney.com/api/qt/clist/get"
_board_list_cache: tuple[str, dict[str, str]] | None = None      # (date, {板块名: BK代码})
_constituents_cache: dict[str, tuple[str, list[str]]] = {}       # BK代码 -> (date, [6位代码])

# 概念名→BK代码 映射的文件存档（2026-09-30 东财断供事故）：_board_list_cache
# 只在内存，push2 clist 封锁时映射全失——成分日档（board_constituents_archive）
# 有库存却因「查不到 BK 代码」根本走不到。每次成功拉取全量落盘一份，断供日
# 从文件恢复（概念→BK 的对应关系是月级慢变量，隔周快照完全够板块发现用）。
_BOARD_MAP_FILE = Path(__file__).resolve().parent / "concept_board_map.json"


def _load_board_map_file() -> dict[str, str]:
    """读取存档映射；不存在/损坏返回 {}（首次运行或文件被删）。"""
    try:
        raw = json.loads(_BOARD_MAP_FILE.read_text("utf-8"))
        if isinstance(raw, dict):
            # 结构 {"date": "...", "map": {...}}；扁平 dict 兼容直接就是映射
            m = raw.get("map") if "map" in raw and isinstance(raw.get("map"), dict) else raw
            return {str(k): str(v) for k, v in m.items()
                    if str(v).startswith("BK") and str(k)}
    except FileNotFoundError:
        pass
    except Exception:
        logger.warning("概念板块映射存档读取失败", exc_info=True)
    return {}


def _save_board_map_file(names: dict[str, str], trade_date: str) -> None:
    """全量落盘（原子 replace，失败不阻塞主流程）。"""
    tmp = _BOARD_MAP_FILE.parent / f"{_BOARD_MAP_FILE.name}.{threading.get_ident()}.tmp"
    try:
        tmp.write_text(
            json.dumps({"date": trade_date, "map": names}, ensure_ascii=False), "utf-8",
        )
        tmp.replace(_BOARD_MAP_FILE)
    except Exception:
        logger.warning("概念板块映射存档写入失败", exc_info=True)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


# data.eastmoney.com 板块资金流页（HTML，2026-09-30 push2 断供期间实测可用，
# 与 push2 不同主机族）：gn.html 概念页/hy.html 行业页内嵌 663 个
# 「板块名→BK代码」链接对。push2 clist 挂时的映射兜底源。
_BKZJ_CONCEPT_URL = "https://data.eastmoney.com/bkzj/gn.html"
_BKZJ_INDUSTRY_URL = "https://data.eastmoney.com/bkzj/hy.html"
_BKZJ_PAIR_RE = re.compile(r'href="/bkzj/(BK\d{4})\.html"[^>]*>([^<]{2,14})<')


def _fetch_board_map_bkzj() -> dict[str, str]:
    """bkzj HTML 反解 {板块名: BK代码}（概念+行业两页合并）。失败抛异常。

    名字体系与 push2 clist 一致（同一份板块字典），F10 概念名 ~70% 直接
    命中、涨停聚集强线近乎全覆盖（2026-09-30 实测 19/20）。
    """
    import urllib.request

    names: dict[str, str] = {}
    headers = {"User-Agent": _BROWSER_UA, "Referer": "https://data.eastmoney.com/"}
    for url in (_BKZJ_CONCEPT_URL, _BKZJ_INDUSTRY_URL):
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=12) as resp:
            html = resp.read().decode("utf-8", errors="replace")
        for code, name in _BKZJ_PAIR_RE.findall(html):
            if name and name not in names:  # 概念页优先，同名不覆盖
                names[name] = code
    if not names:
        raise RuntimeError(f"bkzj 页面解析为空: {_BKZJ_CONCEPT_URL}")
    return names


def _clist(params: dict) -> dict:
    """clist 拉取：push2 被限流时回退 push2delay（同一 API 形状，行情延迟可忽略）。"""
    import emhttp

    return emhttp.get_json_first_ok(
        ["https://push2.eastmoney.com/api/qt/clist/get",
         "https://push2delay.eastmoney.com/api/qt/clist/get"],
        params=params,
        timeout=_FETCH_TIMEOUT,
    )


def _concept_board_map(trade_date: str) -> dict[str, str]:
    """东财概念板块清单 {板块名: BK代码}，按日内存缓存。

    三级降级（2026-09-30 push2 全客户端封锁事故）：
    ①push2/push2delay clist（主源）；②bkzj HTML 页反解（data.eastmoney.com
    主机族，与 push2 不同源，名字体系一致）；③文件存档（成功日全量落盘，
    概念名→BK 是月级慢变量，隔周快照对板块发现精度无损）。全空才返回 {}。
    """
    global _board_list_cache
    if _board_list_cache and _board_list_cache[0] == trade_date:
        return _board_list_cache[1]
    names: dict[str, str] = {}
    try:
        page = 1
        while page <= 6:  # ~450 个概念板块，500/页两页收口，6 页防御性上限
            data = _clist({
                "pn": page, "pz": 500, "po": 1, "np": 1, "fltt": 2, "invt": 2,
                "fid": "f12", "fs": "m:90 t:3", "fields": "f12,f14",
            })
            payload = data.get("data") or {}
            diff = payload.get("diff") or []
            for item in diff:
                code, name = str(item.get("f12") or ""), str(item.get("f14") or "")
                if code.startswith("BK") and name:
                    names[name] = code
            total = int(payload.get("total") or 0)
            if page * 500 >= total or not diff:
                break
            page += 1
    except Exception:
        logger.exception("概念板块清单拉取失败")
    if names:
        _board_list_cache = (trade_date, names)
        _save_board_map_file(names, trade_date)
        return names
    # 兜底①：bkzj HTML 反解（活着的主机族）
    try:
        names = _fetch_board_map_bkzj()
        logger.warning("push2 概念清单断供，bkzj HTML 兜底映射 %d 条", len(names))
        _board_list_cache = (trade_date, names)
        _save_board_map_file(names, trade_date)
        return names
    except Exception:
        logger.warning("bkzj 兜底映射失败", exc_info=True)
    # 兜底②：文件存档
    archived = _load_board_map_file()
    if archived:
        logger.warning(
            "东财概念清单全源断供，回退文件存档映射（%d 条，快照日见 concept_board_map.json）",
            len(archived),
        )
        _board_list_cache = (trade_date, archived)
        return archived
    return {}


def get_concept_board_code(concept_name: str, trade_date: str) -> str | None:
    """概念板块名 → BK 代码（如 算力概念 → BK1134）。找不到返回 None。

    未命中时做一次反向别名重试（PCB概念→PCB，bkzj 兜底字典用简称）。
    """
    if not concept_name:
        return None
    board_map = _concept_board_map(trade_date)
    code = board_map.get(concept_name)
    if code:
        return code
    return board_map.get(_alias_concept(concept_name))


def get_board_constituents(board_code: str, trade_date: str) -> list[str]:
    """BK 板块成分股（6 位代码）。失败返回 []。

    F8（2026-09-08 外部审查）：本接口的东财上游只有「当前成分」，trade_date
    参数历史上只参与缓存键——历史扫描实际拿到的是补扫时点的成分，非时点
    一致。现在：①当日请求落 board_constituents_archive 日档（从此攒时点
    数据）；②历史日期优先读存档，命中即用时点成分；③无存档的历史请求
    照旧返回当前成分（保持既有补扫能力）但打 warning 标注口径不可比。
    """
    cached = _constituents_cache.get(board_code)
    if cached and cached[0] == trade_date:
        return cached[1]
    latest_open = ""
    try:
        import tushare_client as tc

        latest_open = tc.resolve_calendar_trade_date(None)
    except Exception:
        logger.warning("constituents_calendar_probe_failed board=%s", board_code, exc_info=True)

    def _compact(d: str) -> str:
        return str(d).replace("-", "")

    # 2026-12-09 L2 进化审 P0-2/P1：不论是否当日，只要本地 board_constituents_archive
    # 已有当日存档直接命中（概念成分为日级慢变量），避免盘后重算反复撞东财 push2。
    archived = _load_archived_constituents(board_code, _compact(trade_date))
    if archived is not None:
        _constituents_cache[board_code] = (trade_date, archived)
        return archived

    import emhttp

    codes: list[str] = []
    expected_total = 0
    truncated = False
    try:
        page = 1
        while page <= 6:  # 大板块 ~300 只，100/页三页收口
            data = _clist({
                "pn": page, "pz": 100, "po": 1, "np": 1, "fltt": 2, "invt": 2,
                "fid": "f12", "fs": f"b:{board_code}", "fields": "f12",
            })
            payload = data.get("data") or {}
            diff = payload.get("diff") or []
            codes.extend(str(item.get("f12") or "") for item in diff)
            total = int(payload.get("total") or 0)
            if total > expected_total:
                expected_total = total
            if page * 100 >= total:
                break
            if not diff:
                truncated = True
                break
            page += 1
        codes = [c for c in dict.fromkeys(codes) if len(c) == 6 and c.isdigit()]
    except emhttp.EastmoneyCircuitOpen as exc:
        # 熔断冷却期不再打印全量 Traceback（此前单日刷屏 972 次），直落最近存档兜底
        logger.warning("板块成分东财熔断跳过 board=%s date=%s: %s", board_code, trade_date, exc)
        codes = []
    except Exception:
        logger.exception("板块成分拉取失败 board=%s", board_code)
        codes = []
    if codes:
        _constituents_cache[board_code] = (trade_date, codes)
        # 2026-12-09 盲审 P2-5：避免分页被软限流截断的半截成分写死当日存档
        complete_enough = (not truncated) and (expected_total <= 0 or len(codes) >= min(expected_total, 600) * 0.8)
        if latest_open and _compact(trade_date) == latest_open and complete_enough:
            _archive_constituents(board_code, latest_open, codes)
        elif latest_open and _compact(trade_date) < latest_open:
            logger.warning(
                "constituents_not_point_in_time board=%s date=%s 无历史存档，"
                "返回当前成分（非时点一致，历史样本口径不可比）", board_code, trade_date,
            )
        return codes
    # 2026-09-30 断供兜底：东财空手而归时回退 ≤当日 的最近成分日档。概念成分
    # 是周级慢变量，前几天快照对「数涨停聚集」精度无损；无任何存档才返回空。
    fallback = _load_recent_archived_constituents(board_code, _compact(trade_date))
    if fallback is not None:
        logger.warning(
            "板块成分断供，回退最近存档 board=%s date=%s 存档日=%s",
            board_code, trade_date, fallback[0],
        )
        _constituents_cache[board_code] = (trade_date, fallback[1])
        return fallback[1]
    return []


def _load_recent_archived_constituents(
    board_code: str, trade_date_compact: str,
) -> tuple[str, list[str]] | None:
    """≤trade_date 的最近一份成分日档 (存档日, 成分)；无档返回 None。"""
    from contextlib import closing
    import json as _json

    try:
        with closing(get_conn()) as conn:
            _ensure_constituents_archive(conn)
            row = conn.execute(
                "SELECT trade_date, codes_json FROM board_constituents_archive "
                "WHERE board_code=? AND trade_date<=? ORDER BY trade_date DESC LIMIT 1",
                (board_code, trade_date_compact),
            ).fetchone()
        if row is None:
            return None
        codes = _json.loads(row["codes_json"] or "[]")
        codes = [str(c) for c in codes if len(str(c)) == 6 and str(c).isdigit()]
        return (str(row["trade_date"]), codes) if codes else None
    except Exception:
        logger.warning(
            "constituents_recent_archive_read_failed board=%s date=%s",
            board_code, trade_date_compact, exc_info=True,
        )
        return None


def _ensure_constituents_archive(conn=None) -> None:
    from contextlib import closing

    if conn is not None:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS board_constituents_archive (
                board_code TEXT NOT NULL, trade_date TEXT NOT NULL,
                codes_json TEXT NOT NULL, fetched_at TEXT DEFAULT (datetime('now','localtime')),
                PRIMARY KEY (board_code, trade_date)
            )""",
        )
        conn.commit()
        return

    with closing(get_conn()) as own_conn:
        _ensure_constituents_archive(own_conn)


def _archive_constituents(board_code: str, trade_date: str, codes: list[str]) -> None:
    """当日成分落日档——从落档日起积累时点一致的历史成分（幂等，失败不阻塞）。"""
    from contextlib import closing
    import json as _json

    try:
        with closing(get_conn()) as conn:
            _ensure_constituents_archive(conn)
            conn.execute(
                """INSERT INTO board_constituents_archive (board_code, trade_date, codes_json)
                   VALUES (?, ?, ?)
                   ON CONFLICT(board_code, trade_date) DO NOTHING""",
                (board_code, trade_date, _json.dumps(codes, ensure_ascii=False)),
            )
            conn.commit()
    except Exception:
        logger.warning("constituents_archive_failed board=%s date=%s", board_code, trade_date, exc_info=True)


def _load_archived_constituents(board_code: str, trade_date: str) -> list[str] | None:
    """历史日的存档成分；无存档返回 None（调用方降级当前成分并警告）。"""
    from contextlib import closing
    import json as _json

    try:
        with closing(get_conn()) as conn:
            _ensure_constituents_archive(conn)
            row = conn.execute(
                "SELECT codes_json FROM board_constituents_archive "
                "WHERE board_code=? AND trade_date=?",
                (board_code, trade_date),
            ).fetchone()
        if row is None:
            return None
        codes = _json.loads(row["codes_json"] or "[]")
        return [str(c) for c in codes if len(str(c)) == 6 and str(c).isdigit()] or None
    except Exception:
        logger.warning("constituents_archive_read_failed board=%s date=%s", board_code, trade_date, exc_info=True)
        return None
