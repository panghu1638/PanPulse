"""埋伏·资金吸筹选股器：主力大额连续净流入+散户交筹、尚未涨停的埋伏票。

口径来源（2026-09-08 用户两轮拍板定型）：
- 用户点名剑桥科技形态：「就要主力净流入、剑桥那种的」——9/3 +4.58亿→
  9/4 +3.33亿 主力两连进、散户同步交筹（小单 -2.08/-1.57亿）、当日
  +3.5%/+1.1% 未涨停，9/7 涨停 +12 亿加速。本器要在 9/4（涨停前一交易
  日）出票埋伏，9/7 涨停日被「当日涨幅≤7%」正确排除；
- 首版板块通道（判词主线/回流 ∪ 板块资金榜前10）当日即被用户否决：
  板块确认滞后于个股资金（剑桥 9/4 当日判词未认 CPO、板块5日净额未
  转正，两条通道都圈不进剑桥）且漏进「超跌股」属性板与 0.0x 亿边角
  信号；三环集团型温和回流（5日净额 0.95亿、多空拉锯）用户明示不要，
  其 2148 亿流通市值本就被市值上限拦在门外；
- 全家现有判据全在价格/形态维度（#20 回调/#21 补涨），本器是首只资金
  维度选股器——个股复盘面板的主力资金块（stock_strength）口径规则化：
  「主力」=大单+特大单净额（东财/同花顺同口径），散户代理=小单净额。

判据（T日盘后，纯规则见 evaluate_accumulation）：
- 宇宙：全市场资金自证——当日主力净额过绝对门者入围，不问板块
  （资金就是自己的证据；茅台式常年净流入由市值上限+比率+结构三重压制）；
- 绝对强度（市值分层，9/8 用户质询「5000万误杀小票」后数据校准）：
  今日主力净额 ≥2000万（流通市值<200亿）或 ≥5000万（≥200亿），
  且昨日 >0（两连进——单日脉冲多为追高异动不是吸筹）；
- 连续性：近5日主力净额合计>0 且流入天数≥3/5（面板 sustained_inflow 口径）；
- 结构：今日小单净额<0（主力进散户出=吸筹画像核心）；
- 机构级：特大单净额>0 且占主力净额≥50%（滤游资对倒）；
- 强度归一：今日主力净额/成交额≥5%——比率归一兼容大中小市值；
  涨停日封单推高比率的失真被「当日涨幅≤7%」排除（最低涨停幅度10cm，
  ≤7% 即含未涨停）；
- 位置：当日涨幅≤7%、近5日累计涨幅≤20%（埋伏在启动前；已涨20%+的
  流入票是兑现风险，#14「之前好看≠之后好看」教训）；
- 净额带（2026-10-02 震荡档纯度门，因子钻取驱动）：5日净额≥2亿恒拒
  （全局上限，任何档）；震荡档另设下限 5日净额<1亿 拒（档内 [1,2)亿是
  唯一正口袋）；基准缺失不猜档——下限不生效、上限恒生效（不借邻日）；
- 流通市值 30~800 亿；剔 ST/退、科创板、北交所（家族口径）；价格前复权。
门控：情绪门控（涨停≥40家或最高板≥4）+ 大盘姿态≥试错（9/8 用户拍板
双门控——退潮/防守日埋伏票最先被砸）。
排序：今日主力净额 降序（净额比次序）；不设日出票上限（9/8 二次拍板：
全量出票，分层后 9/4 校准日 33 只、9/7 23 只，强信号天然排前）。
数据依赖：Tushare moneyflow 按日批量档（15:30~17:00 发布）——挂
signal_screener 错峰链 17:20 档，未发布时抛错不记账、下轮重试。
评估：T+1 开盘买入持有 2 天（T+2 家族口径），沪深300 超额口径自动结算。
预注册判据（防事后合理化）：n≥30 且胜率≥50% 且均超额≥+1% → 转正；
n≥30 且胜率<45% → 证伪归档；不足 30 只攒样本不结论。
"""
from __future__ import annotations

import logging
from contextlib import closing

import regime_stats
import tushare_client as tc
from db import get_conn
from screener_base import (
    ScanDataUnavailable,
    SHADOW_PREFIX,
    bulk_daily_panel as _base_bulk_daily_panel,
    bulk_mv_and_names,
    compact_to_iso,
    count_picks,
    ensure_screener,
    evaluate_in_progress,
    is_screener_retired,
    is_stock_excluded,
    replace_today_picks,
    require_verdict_date,
    sentiment_gate_retryable,
)

logger = logging.getLogger(__name__)

SCREENER_NAME = "埋伏·资金吸筹"
HOLD_DAYS = 2  # T+2 家族口径（2026-09-06 ab3e7ad 全家族对齐）
TARGET_PCT = 10.0
BENCHMARK = "000300.SH"
LOOKBACK = 12             # 拉取交易日数（6 根收盘够判位置，留停牌缓冲）
MIN_FLOW_ROWS = 4000      # 资金流日档最低完整行数（与 MIN_MARKET_ROWS 同值，口径独立）
FLOW_WINDOW = 5           # 资金连续性窗口（近5日）
TODAY_ABS_FLOOR_SMALL = 2000  # 今日主力净额绝对门·小票档（万元，流通市值<200亿）
TODAY_ABS_FLOOR_LARGE = 5000  # 今日主力净额绝对门·大票档（万元，流通市值≥200亿）
LARGE_CAP_DIVIDER = 200   # 绝对门分层的市值线（亿）——9/8 数据校准：<200亿的
                           # 0.2~0.4亿级净流入多为真吸筹（科远智慧41亿5/5日10.8%/
                           # 科华控股33亿5/5日），≥200亿同量级比率好看但绝对额
                           # 无意义（圆通581亿0.26亿/铁建703亿0.21亿）→分层拦截
MIN_INFLOW_DAYS = 3       # 流入天数下限（≥3/5，面板 sustained_inflow 同口径）
MIN_ELG_SHARE = 0.5       # 特大单占主力净额下限（滤游资对倒）
MIN_TODAY_RATIO = 5.0     # 今日主力净额/成交额下限（%）
MAX_TODAY_PCT = 7.0       # 当日涨幅上限（最低涨停幅度10cm，≤7% 即含未涨停）
MAX_5D_PCT = 20.0         # 近5日累计涨幅上限（埋伏在启动前）
MIN_CIRC_MV = 30          # 流通市值下限（亿）
MAX_CIRC_MV = 800         # 流通市值上限（亿；三环集团 2148 亿型温和回流即被此线拦下）
MAX_NET5_YI = 2.0         # 5日净额全局上限（亿）：≥2亿 恒拒（任何档、基准缺失也拒）。
                           # 证据（2026-10-02 因子钻取，主库只读，note 因子解析 225/225）：
                           # 两 pooled 档一致失效——震荡档 ≥2亿 n=25 胜20.0%/中位-1.24、
                           # 正收益档（弱势+普涨）≥2亿 n=26 胜30.8%/中位-2.01（合计 n=51
                           # 胜率 20~31%、负中位）——大额累计流入在震荡市是已吵起来的票、
                           # 在顺势市是拥挤票，两类都无后续；与位置门（5日涨幅≤20%）
                           # 互补但独立。预注册退出条款见 net5_band_gate docstring。
OSC_MIN_NET5_YI = 1.0     # 震荡档净额下限（亿）：仅 tag=震荡 时 <1亿 拒。证据：震荡档
                           # （n=110，40%/-0.54 到期）内 net5∈[1,2)亿 n=27 胜63.0%/中位
                           # +0.59 是档内唯一正口袋，<1亿 n=58 约38%/-0.6 是失效主体；
                           # 正收益档 <1亿 为正（63-64%/+0.5~1.0）故不加下限。基准缺失
                           # （档位未知）→ 下限不生效（不猜档、不借邻日），上限照常。


def evaluate_accumulation(
    main_nets: list[float],
    sm_today: float,
    elg_today: float,
    amount_today_qian: float,
    amount_5d_qian: float,
    closes: list[float],
    circ_mv: float = 0.0,
) -> dict | None:
    """吸筹埋伏判定（纯函数，单测入口）。

    main_nets：近5日主力净额序列（万元，旧→新）；sm_today/elg_today：今日
    小单/特大单净额（万元）；amount_*：成交额（千元，tushare 日线口径）；
    closes：前复权收盘（升序，≥6 根，末根=今日，调用方保证）；
    circ_mv：流通市值（亿），决定绝对门档位（<200亿→2000万，≥200亿→5000万，
    缺省 0 走小票档——生产路径先过 30~800 亿市值闸不会踩到，缺省仅供单测直调）。
    返回指标 dict 或 None（任一判据不过）。
    """
    if len(main_nets) != FLOW_WINDOW or len(closes) < FLOW_WINDOW + 1:
        return None
    if amount_today_qian <= 0 or amount_5d_qian <= 0:
        return None
    today = main_nets[-1]
    abs_floor = (
        TODAY_ABS_FLOOR_LARGE if circ_mv >= LARGE_CAP_DIVIDER
        else TODAY_ABS_FLOOR_SMALL
    )
    if today < abs_floor:
        return None  # 绝对强度门（市值分层）：钱小到对大票无意义，或小票也不够档
    if main_nets[-2] <= 0:
        return None  # 昨日必须同向：两连进才算吸筹，单日脉冲是异动
    if sm_today >= 0:  # 主力进散户出：小单必须交筹
        return None
    net5 = sum(main_nets)
    inflow = sum(1 for v in main_nets if v > 0)
    if net5 <= 0 or inflow < MIN_INFLOW_DAYS:
        return None
    if elg_today <= 0 or elg_today / today < MIN_ELG_SHARE:
        return None
    ratio_today = 1000.0 * today / amount_today_qian  # 万元/千元 → %
    if ratio_today < MIN_TODAY_RATIO:
        return None
    close, pre = closes[-1], closes[-2]
    if pre <= 0 or close <= 0:
        return None
    pct_today = (close / pre - 1) * 100
    if pct_today > MAX_TODAY_PCT:
        return None
    base5 = closes[-(FLOW_WINDOW + 1)]
    if base5 <= 0:
        return None
    pct_5d = (close / base5 - 1) * 100
    if pct_5d > MAX_5D_PCT:
        return None
    return {
        "today_main_yi": round(today / 10000, 2),
        "net5_yi": round(net5 / 10000, 2),
        "inflow_days": inflow,
        "today_sm_yi": round(sm_today / 10000, 2),
        "elg_share_pct": round(elg_today / today * 100, 0),
        "ratio_today_pct": round(ratio_today, 1),
        "intensity5_pct": round(1000.0 * net5 / amount_5d_qian, 1),
        "pct_today": round(pct_today, 2),
        "pct_5d": round(pct_5d, 1),
        "close": round(close, 2),
    }


def net5_band_gate(net5_yi: float, regime: str | None) -> str | None:
    """净额带门（2026-10-02 震荡档纯度修复）：返回剔除 kind 或 None（放行）。

    - 全局上限：net5_yi ≥ MAX_NET5_YI(2.0) → "net5_cap"（任何档恒拒，与档位无关）；
    - 震荡下限：regime=="震荡" 且 net5_yi < OSC_MIN_NET5_YI(1.0) → "osc_floor"
      （仅震荡档生效；基准缺失 regime=None → 不猜档，下限不生效，不借邻日）。

    证据（2026-10-02 因子钻取，主库只读，note 因子解析 225/225）：震荡档
    （n=110，40%/-0.54 到期）切 5日净额——[1,2)亿 n=27 胜63.0%/中位+0.59 是
    档内唯一正口袋；≥2亿 n=25 胜20.0%/中位-1.24；<1亿 n=58 约38%/中位-0.6 是
    失效主体。正收益档（弱势+普涨，n=115）：≥2亿 n=26 胜30.8%/中位-2.01——
    两档皆失效（全局问题，非盘面问题）；<1亿 63-64%/+0.5~1.0 为正（故正档
    不加下限）。elg/ratio/days/net_today/pct 档内无稳定分离——不动这些旋钮
    （避免无证据调参）。

    预注册退出条款（2026-10-02 写死，触发即执行，勿口头放宽）：
    ① 震荡档入选票（净额带内）n≥30 且（胜率<50% 且 中位<0）→ 回滚震荡下限；
    ② 全局上限移除的票若在后续跟踪中 n≥30 转正（胜率≥50% 且 中位>0）→
      复议上限；
    ③ net_today「震荡档内小净额更优」的反向现象仅记录 notes 不动判据
      （无稳定证据）。
    """
    if net5_yi >= MAX_NET5_YI:
        return "net5_cap"
    if regime == "震荡" and net5_yi < OSC_MIN_NET5_YI:
        return "osc_floor"
    return None


# ---------------- 扫描 ----------------

def scan_fund_accumulation(td_compact: str) -> dict:
    """主力吸筹埋伏扫描：全市场资金自证 × 吸筹结构 × 位置判据。

    当日 moneyflow 批量档未发布时抛 RuntimeError（错峰链不记账下轮重试；
    手动端点转 500 提示），与「门控拦截正常落账」语义区分。
    """
    td_iso = compact_to_iso(td_compact)
    # funnel 新键只增不改（2026-10-02 净额带门）：旧消费者（logger/log 行）向后兼容
    funnel = {"candidates": 0, "matched": 0,
              "net5_cap_removed": 0, "osc_floor_removed": 0}
    removed_cap_net5 = 0.0    # 被移除票净额规模（信息层留痕，PRD R1）
    removed_floor_net5 = 0.0
    results: list[dict] = []

    cal = tc.pro.trade_cal(exchange="SSE", end_date=td_compact, limit=LOOKBACK * 2)
    cal = cal[cal["is_open"] == 1].sort_values("cal_date", ascending=False)
    dates = sorted(cal[cal["cal_date"] <= td_compact]["cal_date"].head(LOOKBACK).tolist())
    if len(dates) < FLOW_WINDOW + 1:
        raise ScanDataUnavailable(f"交易日历不足：{td_compact}")

    flow_dates = dates[-FLOW_WINDOW:]
    flows: list[dict[str, dict]] = []
    for d in flow_dates:
        flows.append(tc.get_moneyflow_by_date(str(d)))
    # 双守卫：档缺失或明显半份（整市场日档 ~5500 行，<MIN_FLOW_ROWS=发布进行
    # 中）都视为未发布——抛错不记账由错峰链重试，拿半份数据记当日账是静默漏票。
    # 阈值与 screener_base.MIN_MARKET_ROWS 同值同义（资金流侧口径独立，数值同步维护）
    # 2026-09-24 审查 P2-4：RuntimeError 统一为 ScanDataUnavailable——与上方
    # 日历不足同款语义（缺数重试），异常类型一致便于监控/测试按类型过滤
    if len(flows[-1]) < MIN_FLOW_ROWS:
        raise ScanDataUnavailable(
            f"当日资金流未发布完整（{td_iso} 仅 {len(flows[-1])} 行），等待发布后重试")

    panel = _base_bulk_daily_panel(dates, iso_dates=False, adjust=True)
    if panel.empty:
        raise ScanDataUnavailable(f"日线面板缺失：{td_compact}")
    panel = panel.sort_values(["ts_code", "date"]).reset_index(drop=True)
    mv_map = bulk_mv_and_names(td_compact, expected_codes=panel.loc[panel["date"].eq(td_compact), "ts_code"])

    by_sym: dict[str, tuple[str, list[dict]]] = {}
    for code, grp in panel.groupby("ts_code"):
        by_sym[str(code).split(".")[0]] = (str(code), grp.to_dict("records"))

    # 信号日档位单源判定（循环外一次，regime_stats 与 #17/证据层同源）：
    # 基准缺失=(None, None) → 净额下限不猜档不生效，全局上限恒生效（不借邻日）
    regime_tag, _bench_pct = regime_stats.regime_of_date(td_iso)

    for sym, today_flow in flows[-1].items():
        if today_flow.get("main", 0.0) < TODAY_ABS_FLOOR_SMALL:
            continue  # 资金自证入围线（小票档为全市场下限，精确分层在 evaluate）
        funnel["candidates"] += 1
        entry = by_sym.get(sym)
        if not entry:
            continue
        ts_code, recs = entry
        if len(recs) < FLOW_WINDOW + 1:
            continue
        if str(recs[-1].get("date")) != str(td_compact):
            continue  # 当日停牌旧信号不记今日票
        # 资金窗与K线窗必须逐日对齐（停牌日缺行=窗口错位，跳过）
        if [str(r["date"]) for r in recs[-FLOW_WINDOW:]] != [str(d) for d in flow_dates]:
            continue
        series = [f.get(sym) for f in flows]
        if any(s is None for s in series):
            continue
        mv = mv_map.get(ts_code) or {}
        name = mv.get("name") or ""
        cmv = mv.get("circ_mv") or 0
        if not name or cmv < MIN_CIRC_MV or cmv > MAX_CIRC_MV:
            continue
        if is_stock_excluded(sym, name):
            continue
        amounts = [float(r["amount"]) for r in recs[-FLOW_WINDOW:]]
        closes = [float(r["close"]) for r in recs]
        metrics = evaluate_accumulation(
            [s["main"] for s in series],
            series[-1]["sm"], series[-1]["elg"],
            amounts[-1], sum(amounts), closes,
            circ_mv=cmv,
        )
        if metrics is None:
            continue
        # 净额带门（2026-10-02 震荡档纯度）：在既有判据之后、排序之前——被拒票
        # 不占排序位；funnel 两计数，信息层 log 保留被移除规模（判据见 net5_band_gate）
        band = net5_band_gate(metrics["net5_yi"], regime_tag)
        if band == "net5_cap":
            funnel["net5_cap_removed"] += 1
            removed_cap_net5 += metrics["net5_yi"]
            continue
        if band == "osc_floor":
            funnel["osc_floor_removed"] += 1
            removed_floor_net5 += metrics["net5_yi"]
            continue
        funnel["matched"] += 1
        results.append({
            "code": sym, "name": name,
            "sector": mv.get("industry") or "",
            **metrics, "circ_mv": round(cmv, 0),
        })

    if funnel["net5_cap_removed"] or funnel["osc_floor_removed"]:
        logger.info(
            "fund_accumulation_net5_band date=%s regime=%s cap_removed=%s(净额合计%.1f亿)"
            " osc_floor_removed=%s(净额合计%.1f亿)",
            td_iso, regime_tag, funnel["net5_cap_removed"], removed_cap_net5,
            funnel["osc_floor_removed"], removed_floor_net5)

    results.sort(key=lambda p: (-p["today_main_yi"], -p["ratio_today_pct"]))
    return {"date": td_iso, "funnel": funnel, "results": results}


# ---------------- 入库 ----------------

SCREENER_DESC = (
    "埋伏·资金吸筹(9/8两轮拍板定型:用户点名「就要主力净流入剑桥那种」——"
    "剑桥9/3-9/4两连进+4.58/3.33亿散户同步交筹,9/4出票即涨停前一日,9/7板+12亿加速;"
    "首版板块通道被否=板块确认滞后个股资金(9/4判词未认CPO圈不进剑桥)且漏0.0x亿边角"
    "信号;三环型温和回流不要,2148亿市值本就被上限拦)：宇宙=全市场资金自证(当日主力"
    "净额过绝对门入围不问板块)；绝对门市值分层(9/8用户质询5000万误杀小票后校准:"
    "<200亿→2000万,≥200亿→5000万)+两连进(昨日>0)+5日净额>0且流入≥3/5+"
    "主力进散户出(小单<0)+特大单占≥50%+净额/成交额≥5%(比率归一)+当日涨幅≤7%"
    "(最低板幅10cm即含未涨停)近5日≤20%+流通市值30~800亿；5日净额带(10/02震荡档"
    "纯度,钻取225票:震荡110票40%失效切[1,2)亿63%/+0.59唯一正口袋,≥2亿两pooled档"
    "20-31%全负=全局问题)：全局上限5日净额≥2亿恒拒,震荡档下限<1亿拒,基准缺失"
    "不猜档→下限不生效/上限恒效,预注册退出条款见net5_band_gate；情绪门控+姿态≥试错"
    "(9/8拍板双门控)；排序今日净额降序,不设日出票上限(9/8二次拍板,分层后9/4校准日"
    "33只9/7 23只,强信号天然排前)；moneyflow批量档15:30-17:00发布故挂signal错峰链"
    "17:20未发布抛错重试"
    "；持有2天沪深300超额(T+2家族口径)；预注册:n≥30胜率≥50%超额+1%转正/<45%证伪"
    "归档；价格前复权"
)


def _ensure_screener() -> int:
    return ensure_screener(
        SCREENER_NAME, SCREENER_DESC,
        hold_days=HOLD_DAYS, target_pct=TARGET_PCT, benchmark=BENCHMARK, sort_order=17,
    )


def sync_fund_accumulation_today(trade_date_compact: str | None = None) -> dict:
    """主入口：情绪门控+姿态闸 → 主力吸筹扫描入库+前向评估。"""
    import battle_plan
    import market_verdict

    td = tc.resolve_trade_date(trade_date_compact, force=True) if trade_date_compact else tc.resolve_trade_date(None, force=True)
    td_iso = compact_to_iso(td)

    def _blocked(reason: str) -> dict:
        sid = _ensure_screener()
        logger.info("fund_accumulation_blocked date=%s reason=%s", td_iso, reason)
        return {"date": td_iso, "screener_id": sid, "added": 0, "total": 0,
                "skipped_reason": reason, "funnel": {}, "new_picks": []}

    # C级退役守卫（2026-11-03 edge 体检拍板）：先于门控，链上/手动入口都不再扫描，
    # 已有票由 sweep_archived_screener_evals 照常结算。复活=archived=0
    if is_screener_retired(_ensure_screener()):
        return _blocked("C级退役（2026-11-03 edge 体检拍板），链上停扫；复活=archived=0")

    gate = sentiment_gate_retryable(td_iso)
    if not gate.get("ok"):
        return _blocked(f"情绪门控拦截：{gate.get('reason')}")
    verdict = market_verdict.get_market_verdict(td_iso)
    # 判词日期守卫（2026-09-16 家族一致性补齐，#12/#20 同款）：备源先行窗内
    # get_market_verdict 返回上一日判词——昨日姿态定今日影子与否会污染分轨
    require_verdict_date(td_iso, verdict)
    posture = str(verdict.get("posture_class") or "")
    tier = battle_plan._TIER_BY_POSTURE.get(posture, 0)
    # 影子轨（2026-09-16 拍板A）：防守日不再直接拦截——继续扫描、票面标「影子·」，
    # 结算照常、主口径统计剔除（note 前缀分轨，同「旧规·」先例）
    shadow = tier < 1

    # ensure 先于扫描（6ef64f1 家族同款）：scan 抛异常时 desc/参数仍刷新
    sid = _ensure_screener()
    scan = scan_fund_accumulation(td)
    picks = scan["results"]

    with closing(get_conn()) as conn:
        replace_today_picks(
            sid, td_iso, picks,
            lambda p: (
                p["code"], p["name"], p["close"], td_iso,
                (f"{SHADOW_PREFIX if shadow else ''}"
                 f"今日净流入{p['today_main_yi']}亿·5日{p['net5_yi']}亿·"
                 f"{p['inflow_days']}/5日·主力进散户出·特大单占{p['elg_share_pct']:.0f}%·"
                 f"净额/成交额{p['ratio_today_pct']}%·当日{p['pct_today']:+.1f}%未涨停·"
                 f"埋伏等启动,5日净额转负即弃"),
                p["sector"], "吸筹埋伏",
            ),
            conn,
        )
        evaluate_in_progress(sid, HOLD_DAYS, td_iso, BENCHMARK, conn, "fund_accumulation")
        total = count_picks(sid, conn)

    logger.info("fund_accumulation_synced date=%s added=%s total=%s shadow=%s funnel=%s",
                td_iso, len(picks), total, shadow, scan["funnel"])
    return {
        "date": td_iso, "screener_id": sid, "added": len(picks), "total": total,
        "shadow": shadow,
        "funnel": scan["funnel"],
        "new_picks": [
            {"symbol": p["code"], "name": p["name"], "sector": p["sector"],
             "entry_close": p["close"], "today_main_yi": p["today_main_yi"],
             "net5_yi": p["net5_yi"], "inflow_days": p["inflow_days"],
             "ratio_today_pct": p["ratio_today_pct"], "pct_today": p["pct_today"],
             "circ_mv": p["circ_mv"], "risk_level": "吸筹埋伏"}
            for p in picks
        ],
    }


if __name__ == "__main__":
    import sys, json as _json
    date = sys.argv[1] if len(sys.argv) > 1 else None
    print(_json.dumps(sync_fund_accumulation_today(date), ensure_ascii=False, indent=2))
