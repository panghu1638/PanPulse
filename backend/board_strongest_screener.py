"""头牌·板块最强选股器：涨停聚集板块内强势股筛选（2026-06-26 教学）。

口径（三步过滤，每板块产出前两只最硬标的）：
- 板块来源：当日涨停聚集 ≥3 家的精确概念线（F10 反查涨停票概念，剔泛概念伞，
  竞价强度#16 同款口径，该器 2026-08-24 已删）——四步逆势法先定方向，本方法在方向内选标的；
- ① 板块内 5 日涨幅前 5（连续性，排除一日游）；
- ② 前 5 中今日红盘（红盘 = 资金在维护）；
- ③ 红盘中成交额最大（资金集中度，不是分散的散户行为）；
- 收跌门已拆（2026-09-30 用户拍板「你就给我拿掉」）：涨日照常出票。依据
  #24 无门实验涨日桶 n=23：均 +1.82% 但中位 -0.45%、普涨日 +3% 分化涨日
  -0.7%——用户知情后选择拿门换出票频率。涨日票 note 打「涨日·红盘X%」
  前缀，台账按前缀分轨统计，涨日账单不与假摔日账单混算；
- 假摔门重画（2026-10-02，#24 四桶证据复盘驱动）：判据从自设三阈值切到
  regime_stats 四档口径（沪深300 信号日涨跌幅，与 regime-fit/证据层同源，
  端点含入：大跌≤-1%、弱势(-1,0]、涨日>0——0.0 归浅跌，非 9/30 版「≥0
  算涨日」）——大跌档解锁出票（note「深跌·」前缀分轨，主口径结算）；
  浅跌档全拦（#17×弱势档 n=40 胜32.5%/中位-1.96 唯一过线切片即失效，
  #24×弱势桶 n=8 0%/-7.73 无可用子信号——旧门放进的正是亏的），零出票
  + dip_shallow 留痕；涨日无门（9/30 拍板不变）；基准缺失 fail-closed
  零出票 + bench_missing 留痕（不借邻日，screener-scan-integrity spec）。
  旧三阈值（-0.9%/25%红盘/40家）降级 note 遥测（旧门判段+涨停家数+昨幅
  照算照写，不拦截，供未来复议）。预注册退出条款见 dip_gate_by_regime
  docstring；#24 深跌桶 n=12 50%/+1.62 未过 n≥30 裁决线，本轮动手依据 =
  #17 自身 n=40 失效切片 + 用户拍板（2026-10-02）；
- 剔 ST/退、科创板、北交所；单板块 2 只（2026-09-01 用户拍板放宽；8/31
  对照实验：第2名47%/-0.52% 对 第1名54%/-0.48% 不加分，放宽后按成交额
  前二出票、note 标"板块内第N名"双轨攒实盘样本对照）、
  线上限 4 条；铁律：一字开盘弃(买不进)、一字不计战绩。
与 #2 板块异动互补：#2 选板块（涨停骤增+普涨），本器选板块内的票。
与 #24 头牌·无门实验的关系（10/02 重画后）：涨日/大跌日两器口径趋同
（#24 无门、#17 解锁大跌档），战绩解读须意识到两器相关性将进一步升高；
浅跌日 #17 全拦而 #24 继续全桶攒样本（桶裁决照常独立进行）；#24 的深跌桶
刻度仍是自家 -0.9% 口径（零改动），与本器 -1% 四档口径判读勿互照。
实战依据：2026-06-26 存储板块验证（三孚股份：5日+40.9% 今日+8.8% 红盘
主力净买 2.61 亿成交最大）。
回测证据（8/06-8/19 五个下跌日 18 只，T+1 开盘口径，不入台账）：假摔反弹日
（8/06、8/11）8 只 6 胜（+0.8%~+12.9%）；其余三日（8/13、8/18、8/19）10 只
仅 1 胜——抗跌博反弹的本性：假摔赚、中继亏，判段靠人。台账自 2026-08-21
空账起步记真账，回溯票不入台账（与 #15 先例一致）。
评估：T+1 开盘买入持有 2 日（T+2 家族口径），沪深300 超额口径，由选股跟踪评估机自动结算。
"""
from __future__ import annotations

import logging
from collections import Counter
from contextlib import closing

import tushare_client as tc
import regime_stats
from db import get_conn
from screener_base import (
    compact_to_iso,
    count_picks,
    ensure_screener,
    evaluate_in_progress,
    is_stock_excluded,
    limit_pct,
    replace_today_picks,
    require_market_frame,
)

logger = logging.getLogger(__name__)

SCREENER_NAME = "头牌·板块最强"
# 持有期2天：2026-09-06 全部选股器 T+3→T+2（用户拍板：短线时效）；
# 已结算历史按 T+3 口径保留（证据链），不回改。
HOLD_DAYS = 2
TARGET_PCT = 10.0
BENCHMARK = "000300.SH"

MAX_BOARDS = 4          # 最强线取前 4 条
BOARD_MIN_LIMITS = 3    # 概念线需当日涨停聚集 ≥3 家（与 #16 锚板块同口径）
TOP_N = 5               # 5 日涨幅前 5
PICKS_PER_BOARD = 2     # 每板块按成交额取前 2（9/1 拍板放宽；8/31 实验第2名不加分，双轨攒样本）
MAX_DAILY_PICKS = 20    # 实际 ≤ 板块数×PICKS_PER_BOARD
CAND_CONCEPT_CAP = 60   # 成员预聚集后参评概念上限（约束成分拉取量）
PCT_WINDOW_DAYS = 5     # 5 日涨幅窗口（含当日）
# 旧假摔门三阈值（2026-08-31 量化判段）：2026-10-02 重画后降级为 note 遥测
# 标注（dip_telemetry_note 照算照写，不参与拦截）。保留原值：#24 头牌·无门
# 实验的四桶刻度（深跌桶 ≤DIP_DEEP_PCT）零改动依赖它——与本器 -1% 四档
# 口径（regime_stats.regime_of_pct）是两套刻度，判读勿互照。
DIP_DEEP_PCT = -0.9     # 旧深跌线=中继（8月实证：-0.98/-1.21/-2.90 全亏，假摔日均≥-0.81%）
DIP_WEAK_BREADTH = 25   # 旧红盘占比%<25=宽度塌（8/13浅跌-0.57%但红盘21%照亏-6.4%）
DIP_POOL_FLOOR = 40     # 旧连跌且涨停<40家=退潮延续（阈值数与情绪门同，刻度不同：本器=自算
                        # tushare 日线涨停数且剔科创北交，情绪门=东财涨停池计数——判读勿互照）


# ---------------- 纯规则（单测入口） ----------------

def dip_gate_by_regime(index_pct: float | None) -> dict:
    """假摔门·四桶对齐版（2026-10-02 重画，#24 四桶证据复盘驱动）。

    判据单源切到 regime_stats 四档（沪深300 信号日涨跌幅，与 regime-fit/
    证据层同切法；端点含入：大跌≤-1%、弱势(-1,0]、涨日>0）：
    - allow_deep    大跌档解锁出票，note「深跌·」前缀分轨（主口径结算）；
    - block_shallow 浅跌档全拦：零出票 + scan_gate_blocks 留痕（kind=dip_shallow）；
    - allow_up      涨日无门（2026-09-30 拆门拍板不变）；
    - fail_closed   基准缺失：零出票 + 留痕（kind=bench_missing），不借邻日
      （screener-scan-integrity spec：绝不拿邻日涨跌幅顶档）。

    证据（2026-10-02 复盘，现行代 9/02~9/28）：#17×弱势档 n=40 胜32.5%/
    中位-1.96——唯一过线切片即失效，旧门放进的正是亏的；#24×弱势桶 n=8
    0%/-7.73——浅跌区间无可用子信号，全拦；#24×大跌桶 n=12 50%/+1.62
    （T+1 66.7%/+0.55）——深跌方向为正，旧门恰好全拦。门的方向反了，本
    重画即纠向。#24 两桶均未过预注册 n≥30 裁决线，动手依据 = #17 自身
    n=40 失效切片 + 用户拍板（2026-10-02）。

    预注册退出条款（2026-10-02 写死，触发即回滚，勿口头放宽）：
    ① 「深跌·」分轨 n≥30 且（胜率<50% 且 中位超额<0）→ 回滚大跌档解锁
      （恢复深跌拦截；浅跌全拦不动）；
    ② #24 弱势桶 n≥30 且（胜率≥50% 且 中位>0）→ 复议浅跌全拦。
    """
    regime = regime_stats.regime_of_pct(index_pct)
    if regime is None:
        return {"state": "fail_closed", "kind": "bench_missing", "ok": False,
                "reason": "bench_missing：沪深300基准缺失，fail-closed零出票不借邻日"
                          "（screener-scan-integrity spec）"}
    if regime == "大跌":
        return {"state": "allow_deep", "kind": "深跌", "ok": True,
                "reason": f"大跌档解锁：沪深300 {index_pct:+.2f}%≤-1%（深跌·分轨）"}
    if regime == "弱势":
        return {"state": "block_shallow", "kind": "dip_shallow", "ok": False,
                "reason": "dip_shallow：浅跌档全拦——沪深300 "
                          f"{index_pct:+.2f}%∈(-1%,0]无可用子信号"
                          "（#17弱势档n=40胜32.5%/中位-1.96；#24弱势桶n=8全亏），零出票"}
    return {"state": "allow_up", "kind": "涨日", "ok": True,
            "reason": f"涨日无门：沪深300 {index_pct:+.2f}%>0（2026-09-30拍板不变）"}


def dip_quality_rule(
    index_pct: float,
    prev_index_pct: float,
    red_pct: float,
    limit_pool: int,
    *,
    deep: float = DIP_DEEP_PCT,
    weak_breadth: float = DIP_WEAK_BREADTH,
    pool_floor: int = DIP_POOL_FLOOR,
) -> dict:
    """旧三阈值判段器（2026-08-31 校准，全部 T0 可算特征）。

    2026-10-02 假摔门重画后不再是 #17 的拦截门——保留两个身份：#24 头牌·
    无门实验四桶标注的输入（零改动依赖）+ 本器 note 遥测分类器
    （dip_telemetry_note 调它产「旧门判段:中继/宽度塌/退潮/假摔」标注）。
    判段语义不变：中继/退潮三条件（其一即拦）：深跌、宽度塌、连跌且涨停池缩。
    8月9个收跌日校验：假摔日(8/6,8/11,8/18,8/25)16只12胜75%均+3.0%；
    拦掉4天(8/3,8/13,8/19,8/24)全亏(-1.3%~-17.9%)——9月切片推翻其拦截
    方向（见 dip_gate_by_regime 证据段），故降级为遥测而非删除。
    """
    if index_pct <= deep:
        return {"ok": False, "kind": "中继",
                "reason": f"深跌{index_pct:+.2f}%≤{deep}%，非假摔零出票"}
    if red_pct < weak_breadth:
        return {"ok": False, "kind": "宽度塌",
                "reason": f"红盘占比{red_pct:.0f}%<{weak_breadth}%，结构性弱市零出票"}
    if prev_index_pct < 0 and limit_pool < pool_floor:
        return {"ok": False, "kind": "退潮",
                "reason": f"连跌且涨停仅{limit_pool}家<{pool_floor}，退潮延续零出票"}
    return {"ok": True, "kind": "假摔",
            "reason": f"浅跌{index_pct:+.2f}%·红盘{red_pct:.0f}%·涨停{limit_pool}家，假摔日出票"}


def dip_telemetry_note(
    index_pct: float,
    prev_index_pct: float | None,
    red_pct: float,
    limit_pool: int,
) -> str:
    """旧三阈值降级遥测（2026-10-02 重画）：只产 note 标注字符串，不拦截。

    红盘宽/连跌/涨停家数照算照写（信息层保留，供未来复议）：涨停家数 +
    旧 dip_quality_rule 判段 kind + 昨日涨跌幅。昨档缺失标「无昨档」——
    连跌只是遥测输入，缺档不抛错不拦截（门的必要输入只剩当日基准）。
    """
    if prev_index_pct is None:
        return f"涨停{limit_pool}家·旧门判段:无昨档"
    dip = dip_quality_rule(index_pct, prev_index_pct, red_pct, limit_pool)
    return f"涨停{limit_pool}家·旧门判段:{dip['kind']}·昨{prev_index_pct:+.2f}%"


def _prev_bench_pct(td_iso: str) -> float | None:
    """前一交易日沪深300涨跌幅（bench 单源遥测输入，2026-10-02 切源）。

    直接读 regime_stats._load_bench 缓存字典取严格早于信号日的最近一日——
    单源保证遥测连跌判读与门判据同一份数据；bench 无昨档返回 None
    （遥测标「无昨档」，不抛错：遥测缺档不是数据完整性事故）。
    """
    bench = regime_stats._load_bench()
    priors = sorted(k for k in bench if str(k) < str(td_iso))
    return float(bench[priors[-1]]) if priors else None


def select_board_strongest(
    boards: list[dict],
    candidates_by_board: dict[str, list[dict]],
    names: dict[str, str],
    top_n: int = TOP_N,
    max_boards: int = MAX_BOARDS,
    picks_per_board: int = PICKS_PER_BOARD,
) -> list[dict]:
    """boards=[{board, limit_count}]；候选=[{symbol, pct5, pct_today, amount}]。
    每板块：5日涨幅前 top_n → 留今日红盘 → 按成交额取前 picks_per_board 只，
    标注 rank（板块内第N名，供第1/第2名实盘对照）。"""
    picked: list[dict] = []
    seen: set[str] = set()  # 同票挂多线只留聚集最强的一条（板块按聚集降序先到先得）
    for b in sorted(boards, key=lambda x: (-int(x.get("limit_count") or 0), x["board"]))[:max_boards]:
        # 方法口径顺序：先按5日涨幅定前 top_n，再在前 top_n 里留红盘（第N+1名不递补）
        ranked = [
            c for c in candidates_by_board.get(b["board"], [])
            if not is_stock_excluded(c["symbol"], names.get(c["symbol"], ""))
            and c.get("pct5") is not None and c.get("amount")
        ]
        top = [
            c for c in sorted(ranked, key=lambda c: (-c["pct5"], c["symbol"]))[:top_n]
            if c["symbol"] not in seen and c.get("pct_today") is not None and c["pct_today"] > 0
        ]
        if not top:
            continue
        wins = sorted(top, key=lambda c: (-c["amount"], c["symbol"]))[:picks_per_board]
        for rank, win in enumerate(wins, 1):
            seen.add(win["symbol"])
            picked.append({
                "symbol": win["symbol"], "board": b["board"],
                "limit_count": b["limit_count"], "rank": rank,
                "pct5": round(win["pct5"], 1),
                "pct_today": round(win["pct_today"], 1),
                "amount": win["amount"],
            })
    return picked[:MAX_DAILY_PICKS]


# ---------------- 扫描 ----------------

def _precluster_concepts(limit_set: set[str], td_iso: str) -> "Counter[str]":
    """涨停票概念预聚集：{概念: 挂票数}。F10 反查（东财 emweb 通道，
    与 push2 clist 不同源），概念缓存兜底——用于断供判别的市场侧证据。"""
    import concept_overlay

    concept_overlay.prefetch_concepts(sorted(limit_set), td_iso)
    member_count: Counter[str] = Counter()
    for sym in limit_set:
        for c in set(concept_overlay.get_stock_concepts(sym, td_iso)):
            if c and not concept_overlay.is_umbrella_concept(c):
                member_count[c] += 1
    return member_count


def _boards_from_constituents(
    member_count: "Counter[str]", limit_set: set[str], td_iso: str,
) -> list[dict]:
    """预聚集 ≥2 家的概念 → 拉 BK 成分算真实聚集 ≥BOARD_MIN_LIMITS。"""
    import concept_overlay

    boards: list[dict] = []
    for concept, cnt in sorted(member_count.items(), key=lambda kv: (-kv[1], kv[0]))[:CAND_CONCEPT_CAP]:
        if cnt < 2:
            continue
        try:
            board_code = concept_overlay.get_concept_board_code(concept, td_iso)
            if not board_code:
                continue
            codes = set(concept_overlay.get_board_constituents(board_code, td_iso))
        except Exception:
            logger.warning("board_strongest_concept_failed concept=%s", concept)
            continue
        cluster = len(codes & limit_set)
        if cluster >= BOARD_MIN_LIMITS:
            boards.append({
                "board": concept, "limit_count": cluster,
                "constituents": sorted(codes),
            })
    return sorted(boards, key=lambda b: (-b["limit_count"], b["board"]))[:MAX_BOARDS]


def _discover_boards(
    limit_set: set[str], names: dict[str, str], td_iso: str,
    *, _max_precluster: int | None = None,
) -> list[dict]:
    """涨停票概念预聚集(≥2家共属) → 拉成分算真实聚集 ≥BOARD_MIN_LIMITS。

    断供判别（2026-09-30 事故，9/23 实锤漏票）：push2 clist 全客户端封锁时
    板块映射/成分静默返回空，本函数会把「市场明明有聚集线」的日子降级成
    零板块——F4 同款纪律：预聚集（F10 通道，独立于 push2）证有 ≥3 家线索
    而板块产出为空 = 数据断供而非真实无线，抛 ScanDataUnavailable 走链式
    重试（不记账、不动当日票）。真实退潮日预聚集本身 ≤2 家，正常返回空。
    _max_precluster 仅供测试注入预聚集强度（生产路径从 F10 实算）。
    """
    from screener_base import ScanDataUnavailable

    member_count = _precluster_concepts(limit_set, td_iso)
    max_precluster = (
        _max_precluster if _max_precluster is not None
        else max(member_count.values(), default=0)
    )
    boards = _boards_from_constituents(member_count, limit_set, td_iso)
    if max_precluster >= BOARD_MIN_LIMITS and not boards:
        raise ScanDataUnavailable(
            f"概念预聚集最强 {max_precluster} 家但板块产出为空（{td_iso}）——"
            "东财 push2 概念映射/成分疑似断供，本轮不落库不记账，下轮自动重试"
        )
    return boards


def compute_pct5(td: str, dates: list[str], universe: set[str]) -> dict[str, float]:
    """窗口涨幅（pct_chg 复利，除权免疫）；窗口内缺任一日数据的票不计。
    #24 头牌·无门实验共用本函数，窗口口径必须单一源。"""
    pct5: dict[str, float] = {}
    if not dates:
        return pct5
    by_day: dict[str, dict[str, float]] = {}
    for d in dates:
        df = tc.pro.daily(trade_date=d, fields="ts_code,pct_chg")
        by_day[d] = {str(r.ts_code).split(".")[0]: float(r.pct_chg)
                     for r in df.itertuples()}
    for sym in universe:
        acc = 1.0
        ok = True
        for d in dates:
            p = by_day[d].get(sym)
            if p is None:
                ok = False
                break
            acc *= 1 + p / 100.0
        if ok:
            pct5[sym] = (acc - 1) * 100.0
    return pct5


def scan_board_strongest(td_iso: str) -> dict:
    """涨停聚集线内三步过滤。td_iso=信号日（ISO）。

    假摔门重画（2026-10-02）：四桶对齐判据（dip_gate_by_regime，指数输入
    单源 regime_stats.regime_of_date）——大跌档解锁出票（note「深跌·」分轨+
    旧三阈值遥测）/ 浅跌全拦零出票（dip_shallow 留痕）/ 涨日无门 /
    基准缺失 fail-closed 零出票（bench_missing 留痕，不借邻日）。旧「指数
    未发布抛错重试」语义随之退役：判词链后置扫描时段基准当日已发布，缺档
    属异常路径，fail-closed 留痕即可。全市场日线完整性闸照旧：缺数抛
    ScanDataUnavailable 走链式重试（不记账、不动当日票）。
    """
    td = td_iso.replace("-", "")

    # 指数输入单源切换（2026-10-02 重画）：删自算 tushare 指数行情拉取
    # （原「判读勿互照」的指数双口径之争随之作废；常量区的勿互照注释说的是
    # 涨停家数刻度，仍然有效），改 regime_stats bench——与 regime-fit/证据层
    # 同源同刻度（四档端点含入）。基准缺失=(None, None)。
    regime, index_pct = regime_stats.regime_of_date(td_iso)
    gate = dip_gate_by_regime(index_pct)

    today = tc.pro.daily(
        trade_date=td, fields="ts_code,trade_date,close,pct_chg,amount",
    )
    # 全市场日线完整性闸（2026-09-10 审查）：半份数据会失真红盘占比→按「宽度
    # 塌」静默零出票记账；与兄弟器同款 require_market_frame，缺数抛错走链式重试
    require_market_frame(
        today, "头牌全市场日线", positive=("close",), nonnegative=("amount",), date=td,
    )
    bars: dict[str, dict] = {}
    limit_set: set[str] = set()
    for r in today.itertuples():
        sym = str(r.ts_code).split(".")[0]
        pct = float(r.pct_chg)
        bars[sym] = {"close": float(r.close), "pct_today": pct,
                     "amount": float(r.amount or 0)}
        if pct >= limit_pct(sym):
            limit_set.add(sym)

    stocks = tc._get_stock_list()
    names = {str(s.ts_code).split(".")[0]: (getattr(s, "name", "") or "")
             for s in stocks.itertuples()}
    limit_set = {s for s in limit_set if not is_stock_excluded(s, names.get(s, ""))}

    total_stocks = sum(1 for b in bars.values() if b.get("pct_today") is not None)
    red_stocks = sum(1 for b in bars.values() if (b.get("pct_today") or 0) > 0)
    red_pct = (red_stocks / total_stocks * 100) if total_stocks else 0.0

    # 四态分发（2026-10-02 重画）。拦在日线完整性闸之后：数据断供日抛错重试，
    # 不记账成门拦（留痕只记真门控决策）。reason 带 kind 前缀（dip_shallow/
    # bench_missing）→ sync 层 skipped_reason → 调度链写 scan_gate_blocks。
    if gate["state"] == "fail_closed":
        logger.info("board_strongest_bench_missing date=%s", td_iso)
        return {"date": td_iso, "gate": None, "regime": None,
                "gate_state": gate["state"], "gate_kind": gate["kind"],
                "results": [], "reason": gate["reason"]}
    if gate["state"] == "block_shallow":
        reason = f"{gate['reason']}·红盘{red_pct:.0f}%·涨停{len(limit_set)}家"
        logger.info("board_strongest_dip_blocked date=%s reason=%s", td_iso, reason)
        return {"date": td_iso, "gate": index_pct, "regime": regime,
                "gate_state": gate["state"], "gate_kind": gate["kind"],
                "results": [], "reason": reason}

    boards = _discover_boards(limit_set, names, td_iso)

    # 5 日涨幅：按交易日批量预取（pct_chg 复利，除权免疫）
    pct5 = compute_pct5(
        td, tc._recent_trade_dates(td, PCT_WINDOW_DAYS),
        {c for b in boards for c in b["constituents"]},
    )

    candidates_by_board = {}
    for b in boards:
        candidates_by_board[b["board"]] = [
            {"symbol": c,
             "pct5": pct5.get(c),
             "pct_today": bars[c]["pct_today"] if c in bars else None,
             "amount": bars[c]["amount"] if c in bars else None}
            for c in b["constituents"] if c in bars
        ]

    picked = select_board_strongest(boards, candidates_by_board, names)
    # 日型前缀（2026-10-02 重画）：大跌档「深跌·」（分轨进主口径结算），
    # 涨日「涨日·」（9/30 拆门拍板口径不变）——台账统计按 note 前缀过滤。
    day_kind = "深跌" if gate["state"] == "allow_deep" else "涨日"
    # 旧三阈值遥测只落深跌日（涨日门语义未变，note 格式有回归锁不追加）；
    # bench 无昨档由遥测自身标「无昨档」，不抛错（遥测缺档≠数据完整性事故）。
    telemetry = (
        dip_telemetry_note(index_pct, _prev_bench_pct(td_iso), red_pct, len(limit_set))
        if gate["state"] == "allow_deep" else None
    )
    results = []
    for p in picked:
        sym = p["symbol"]
        results.append({
            "code": sym, "name": names.get(sym, ""), "board": p["board"],
            "limit_count": p["limit_count"], "rank": p["rank"],
            "pct5": p["pct5"], "pct_today": p["pct_today"],
            "amount_yi": round(p["amount"] / 1e5, 1),  # 千元 → 亿元（1亿=1e5千元）
            "close": round(bars[sym]["close"], 2),
            "day_kind": day_kind, "red_pct": round(red_pct),
            "dip_telemetry": telemetry,
        })
    return {
        "date": td_iso, "gate": index_pct, "regime": regime,
        "gate_state": gate["state"], "dip": telemetry,
        "funnel": {
            "limit_ups": len(limit_set), "boards": [
                {"board": b["board"], "limits": b["limit_count"]} for b in boards
            ],
            "matched": len(results),
        },
        "results": results,
    }


# ---------------- 入库 ----------------

SCREENER_DESC = ("板块最强选股法(6/26)：当日涨停聚集≥3家的概念最强线(前4条)"
                 "里，5日涨幅前5∩今日红盘∩成交额最大的最硬标的（红=资金在维护，"
                 "额最大=资金集中）；收跌门已拆(2026-09-30用户拍板,涨日照常出票,"
                 "#24实验涨日桶n=23均+1.8%中位-0.45%彩票式——note打「涨日·红盘X%」"
                 "前缀分轨,台账按前缀过滤统计)；假摔门重画(10/02,#24四桶证据复盘)："
                 "判据切regime_stats四档(沪深300信号日涨跌幅,与证据层同源)——大跌"
                 "≤-1%解锁出票note「深跌·」前缀分轨进主口径；浅跌(-1,0]全拦零出票"
                 "+dip_shallow留痕(#17弱势档n=40胜32.5%/中位-1.96失效+#24弱势桶"
                 "n=8全亏=无可用子信号)；涨日>0无门；基准缺失fail-closed零出票+"
                 "bench_missing留痕不借邻日；旧三阈值(-0.9%/25%红盘/40家)降级note"
                 "遥测(旧门判段+涨停家数+昨幅照算照写)；预注册退出条款：「深跌·」"
                 "n≥30且胜率<50%且中位<0→回滚大跌档解锁,#24弱势桶n≥30且胜率≥50%"
                 "且中位>0→复议浅跌全拦；每板块取2只(9/1拍板放宽，按额前二、"
                 "note标板块内第N名；8/31实验第2名47%/-0.52%不加分，实盘双轨攒"
                 "样本对照)；一字开盘弃+一字不计战绩；T+1开盘评估持有2天"
                 "(2026-09-06起T+3改T+2)；与#12共振进攻在主线日高度收敛(9/1两器"
                 "交集3只,9/2审查F5)——战绩解读须意识到两器相关性，sync日志按日"
                 "记录overlap12")


def _ensure_screener() -> int:
    return ensure_screener(
        SCREENER_NAME, SCREENER_DESC,
        hold_days=HOLD_DAYS, target_pct=TARGET_PCT, benchmark=BENCHMARK, sort_order=12,
    )


def sync_board_strongest_today(trade_date_compact: str | None = None) -> dict:
    """主入口：扫描板块内最强票入库+触发前向评估（大跌解锁/涨日出票，浅跌与
    基准缺失 fail-closed 零出票并留痕，2026-10-02 假摔门重画）。"""
    td = trade_date_compact or tc.resolve_trade_date(None, force=True)
    td_iso = compact_to_iso(td)
    # ensure 先于扫描（6ef64f1 家族同款）：scan 抛异常时 desc/参数仍刷新
    sid = _ensure_screener()
    scan = scan_board_strongest(td_iso)
    picks = scan["results"][:MAX_DAILY_PICKS]

    with closing(get_conn()) as conn:
        replace_today_picks(
            sid, td_iso, picks,
            lambda p: (
                p["code"], p["name"], p["close"], td_iso,
                # 日型前缀分轨（9/30 拆收跌门 + 10/02 重画）：涨日「涨日·红盘X%」、
                # 大跌档「深跌·红盘X%·涨停N家·旧门判段:…」——台账统计按 note 前缀
                # 过滤，深跌账单与涨日账单分轨；「深跌·」是新前缀体系，不进
                # 「旧规·」「影子·」排除 SQL（主口径结算）。旧三阈值遥测只落深跌日。
                (f"{p['day_kind']}·红盘{p['red_pct']}%"
                 + (f"·{p['dip_telemetry']}" if p.get("dip_telemetry") else "")
                 + f"|{p['board']}·5日+{p['pct5']:.0f}%·"
                   f"今日{p['pct_today']:+.1f}%·额{p['amount_yi']:.1f}亿·"
                   f"板块内第{p['rank']}名·资金集中·一字开盘弃(买不进)"),
                p["board"], "板块内最强",
            ),
            conn,
        )
        evaluate_in_progress(sid, HOLD_DAYS, td_iso, BENCHMARK, conn, "board_strongest")
        total = count_picks(sid, conn)
        # F5 观测：与 #12 共振进攻同日交集（判词链里 #12 先跑，此处能查到当日票）
        overlap12 = 0
        if picks:
            off = conn.execute(
                "SELECT id FROM screeners WHERE name=? AND archived=0",
                ("共振·主线进攻",),
            ).fetchone()
            if off:
                syms = {p["code"] for p in picks}
                overlap12 = sum(
                    1 for r in conn.execute(
                        "SELECT symbol FROM screener_picks WHERE screener_id=? AND pick_date=?",
                        (off["id"], td_iso),
                    ) if r["symbol"] in syms
                )

    logger.info(
        "board_strongest_synced date=%s gate=%s gate_state=%s added=%s total=%s "
        "funnel=%s overlap12=%s",
        td_iso, scan.get("gate"), scan.get("gate_state"), len(picks), total,
        scan.get("funnel"), overlap12,
    )
    result = {
        "date": td_iso,
        "screener_id": sid,
        "gate": scan.get("gate"),
        "regime": scan.get("regime"),
        "gate_state": scan.get("gate_state"),
        "dip": scan.get("dip"),
        "reason": scan.get("reason"),
        "added": len(picks),
        "total": total,
        "funnel": scan.get("funnel"),
        "new_picks": [
            {"symbol": p["code"], "name": p["name"], "board": p["board"],
             "pct5": p["pct5"], "pct_today": p["pct_today"],
             "amount_yi": p["amount_yi"], "entry_close": p["close"]}
            for p in picks[:10]
        ],
    }
    if scan.get("gate_kind"):
        # 门拦留痕（2026-10-02 重画）：浅跌全拦/基准缺失 fail-closed 走
        # skipped_reason → 调度链 _record_gate_block_from_result 写 scan_gate_blocks
        # （kind 在 reason 前缀：dip_shallow/bench_missing，screener_base.record_gate_block）
        result["skipped_reason"] = scan["reason"]
    return result


if __name__ == "__main__":
    import json as _json
    import sys

    date = sys.argv[1] if len(sys.argv) > 1 else None
    result = sync_board_strongest_today(date)
    print(_json.dumps(result, ensure_ascii=False, indent=2))
