"""趋势确立选股：超跌基因 + 多头排列 + 趋势加速。

从全市场扫描「超跌后趋势确立、即将加速」的票：
  - 前30日距前高跌幅 > 20%（超跌基因，上方有空间）
  - MA5 > MA10 > MA20 多头排列（趋势已确立）
  - 连续5天以上收盘在MA5上方（趋势稳定）
  - 近5日涨幅 > 5%（有加速感）
  - 放量（5日均量 > 20日均量的1.05倍）
  - 底部反弹 15-55%（排除刚启动和已涨疯）
  - 流通市值 15-1000亿

持有期：2026-09-06 起全器 T+3→T+2 结算（用户拍板：短线时效）；下述T+3为8/20定档时的实录依据——2026-08-12~08-18实录129票，T+3胜率55%/均值+0.01%是全程峰值，
T+5起动能回吐（胜率15%）；持8天亏损-4.75%。大盘防守过滤实测为负贡献
（拦掉的8/13批次T+3赚钱、顶部8/17-8/18姿态仍trial拦不住），不启用。

反弹阶段门控（2026-08-28 验收整改，2026-08-31 复核修正）：本器只在反弹
初段有效。窗口 ≤4 个交易日（原 ≤5 放行了 8/14——days_since=5 的边界日
恰是 -7.2%/1胜14负 的坏批次，证据分组本把它算进"走老"，代码却放行；
收回到 ≤4 与实录对齐：8/12-13 批 80 只 71% 胜率均 +2.6% 保留、8/14-18
全拦）。注意：该门控为**单周期拟合**（2026-08 一次上穿的实录），样本外
未验证，降级为观察器——下次 MA20 上穿用实盘验证一个周期，验证不过停用。
未站回（超跌未确认）或站回超4日均零出票。主选轨各 5 只名额、全量入库
分轨攒样本（2026-09-02 对照实验起，旧"单日上限5票"的截断存储废除）。

指数新鲜度（2026-08-31）：_index_regime 校验最后一根 K 线必须是当日，
tushare 指数晚到时用昨日收盘判门等于错日判段——缺失即显式拦截。
战绩口径（2026-09-01 复验对齐，剔一字、库内结算）：8/12-8/13 两日 80 只
57 胜=71%、均超额 +2.6%；8/14-8/18 走老 48 只 7 胜=15%、均超额 **-4.7%**
（旧 desc 的 "-3.4%" 与结算不符——超额口径实为 -4.66%、绝对口径 -6.60%，
均对不上，9/1 修正；更早的 "76%/+3.3%" 同样不符）。

2026-09-02 重构：对照实验版观察器。三点实证动机——①排序键「强趋势加速」
是负信号（全体 44%/-0.95% vs 53%/+0.40%，黄金批内也无区分度），废除；
②黄金批收益高度聚集在主线行业（元器件 20 只 85%/+5.9% vs 汽配 5 只
20%/-1.3%），票池从全市场收缩到判词主线/回流/修复板块；③情绪门控补齐
家族统一口径。设计上不赌重设计是对的：窗口内全量入库按轨标注
（两版共选/原版主选=全市场+旧排序前5 / 新版主选=主线票池+量比序前5 /
新版票池/全市场观察），下个 MA20 上穿窗口结束由「策略分组对比」表按轨
结算裁决。预注册判据防事后合理化：主选轨 ≥8只且胜率≥55%且均超额≥+1%
→ 转正；不足 8 只仅放宽个股条件一次（共两个窗口机会）；任一窗口两轨
合计胜率 <45% → 证伪归档。反弹幅度分桶（黄金批内 40-55% 桶 78%/+2.9%
最优）只登记为假设，不硬化参数——同批内分桶不能自证。

数据源：tushare（和现有选股器统一，批量拉全市场日线，前复权口径）。
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd

import tushare_client as tc
from db import get_conn
from screener_base import (
    ScanDataUnavailable,
    bulk_daily_panel as _base_bulk_daily_panel,
    bulk_mv_and_names,
    compact_to_iso,
    count_picks,
    ensure_screener,
    evaluate_in_progress,
    is_stock_excluded,
    replace_today_picks,
    sentiment_gate_retryable,
    universe_boards,
    universe_symbols,
)

logger = logging.getLogger(__name__)

# ---- 参数 ----
SCREENER_NAME = "趋势·右侧确立"
DROP_FROM_HIGH = -20.0       # 前30日距前高跌幅门槛
MIN_BOUNCE = 15.0            # 底部反弹下限
MAX_BOUNCE = 55.0            # 底部反弹上限
MIN_ABOVE_MA5 = 5            # 连续在MA5上方最少天数
MIN_RET_5D = 5.0             # 近5日涨幅下限
MIN_VOL_RATIO = 1.05         # 放量下限（5日/20日均量）
MIN_CIRC_MV = 15             # 流通市值下限（亿）
MAX_CIRC_MV = 1000           # 流通市值上限（亿）
LOOKBACK = 40                # 拉取交易日数
# 持有期2天：2026-09-06 全部选股器 T+3→T+2（用户拍板：短线时效）；
# 已结算历史按 T+3 口径保留（证据链），不回改。
# （8/20 定3天依据：129票T+3胜率55% vs T+6仅16%，动能T+2~T+3见顶）。
HOLD_DAYS = 2
TARGET_PCT = 10.0
# 反弹初段窗口：上穿后 days_since ∈ [0,4] 共5个交易日（8/31 收回：≤5 会放行
# 8/14 边界坏批次 -7.2%/1胜14负，实录证据把该日归入走老）
REGIME_WINDOW_DAYS = 4
BENCHMARK = "000300.SH"
# 主选轨容量（9/2 对照实验起：不再截断入库，只定义每条主选轨的实盘名额）
MAX_DAILY_PICKS = 5

# ---------------- 反弹阶段门控（纯规则，单测入口） ----------------

def rebound_regime_state(closes: list[float],
                         window: int = REGIME_WINDOW_DAYS) -> dict:
    """沪深300收盘序列（升序，≥21元素）→ 反弹阶段判定。

    规则：当前收盘站上MA20，且距最近一次上穿 ≤window 个交易日。
    未站回=超跌反弹未确认/已走坏；站回超window日=反弹走老——均拦截。
    """
    if len(closes) < 21:
        return {"ok": False, "above": None, "days_since_cross": None,
                "reason": "指数数据不足，保守拦截"}
    ma20 = [sum(closes[i - 19:i + 1]) / 20 for i in range(20, len(closes))]
    last_cross = None
    for idx in range(len(ma20)):
        i = idx + 20
        above = closes[i] > ma20[idx]
        prev_above = closes[i - 1] > ma20[idx - 1] if idx >= 1 else False
        if above and not prev_above:
            last_cross = idx
    last = len(ma20) - 1
    above_now = closes[last + 20] > ma20[last]
    days_since = (last - last_cross) if last_cross is not None else None
    if not above_now:
        return {"ok": False, "above": False, "days_since_cross": days_since,
                "reason": "沪深300在MA20下方：超跌反弹未确认，不出票"}
    if days_since is None or days_since > window:
        return {"ok": False, "above": True, "days_since_cross": days_since,
                "reason": f"站上MA20已{days_since if days_since is not None else '?'}"
                          f"个交易日(>{window})：反弹走老，此器失效"}
    return {"ok": True, "above": True, "days_since_cross": days_since,
            "reason": f"站上MA20第{days_since + 1}个交易日，反弹首周有效"}


def _index_regime(td_compact: str) -> dict:
    """拉沪深300日线算反弹阶段；数据缺失/非当日保守拦截。

    新鲜度校验（2026-08-31）：最后一根 K 线必须是 td_compact 当日——
    tushare 指数晚到时用昨日收盘判 MA20/天数等于错日判段，宁可显式拦截。
    """
    end = datetime.strptime(td_compact, "%Y%m%d")
    start = (end - timedelta(days=200)).strftime("%Y%m%d")
    try:
        df = tc.pro.index_daily(
            ts_code=BENCHMARK, start_date=start, end_date=td_compact,
        )
    except Exception:
        logger.exception("trend_confirm_index_failed date=%s", td_compact)
        return {"ok": False, "unavailable": True, "above": None, "days_since_cross": None,
                "reason": "指数数据缺失，保守拦截"}
    if df is None or df.empty:
        return {"ok": False, "unavailable": True, "above": None, "days_since_cross": None,
                "reason": "指数数据缺失，保守拦截"}
    df = df.sort_values("trade_date")
    last_date = str(df["trade_date"].iloc[-1])
    if last_date != td_compact:
        return {"ok": False, "unavailable": True, "above": None, "days_since_cross": None,
                "reason": f"指数未更新（最后一根={last_date}），保守拦截"}
    closes = df["close"].astype(float).tolist()
    return rebound_regime_state(closes)


def rank_and_cap_picks(picks: list[dict], cap: int = MAX_DAILY_PICKS) -> list[dict]:
    """原版对照臂选法（9/2 起仅用于对照实验标注，不再是本器实盘排序）：
    强趋势加速优先 + MA5 上方天数 + 5 日涨幅。实证（库内全体）：该优先键是
    负信号——强趋势加速标签 44%/-0.95% vs 普通趋势确立 53%/+0.40%，
    黄金批内亦无区分度（65% vs 73%），故新版轨不再使用。"""
    ranked = sorted(
        picks,
        key=lambda p: (
            p["above_ma5"] >= 8 and p["ret_5d"] > 10,
            p["above_ma5"],
            p["ret_5d"],
        ),
        reverse=True,
    )
    return ranked[:cap]


def rank_by_volume(picks: list[dict], cap: int = MAX_DAILY_PICKS) -> list[dict]:
    """新版主选臂选法：量比降序——放量确认是层3条件里唯一没被证伪的信号
    （旧两键排序键均无区分度，2026-09-02 对照实验重构）。"""
    return sorted(picks, key=lambda p: -p["vol_ratio"])[:cap]


def assign_arms(results: list[dict], universe: dict[str, dict]) -> list[dict]:
    """对照实验分轨（2026-09-02 重构核心）：

    原版轨 = 全市场 + 旧排序前5；新版轨 = 主线/回流/修复票池 + 量比序前5。
    同一个 MA20 上穿窗口并排跑两套选法，risk_level 记轨别，窗口结束由
    「策略分组对比」表按轨结算——数据裁决，不赌重设计是对的。
    轨别：两版共选 / 原版主选 / 新版主选 / 新版票池（主线内未入选）/ 全市场观察。
    """
    mainline = [r for r in results if r["code"] in universe]
    old_top = {r["code"] for r in rank_and_cap_picks(results)}
    new_top = {r["code"] for r in rank_by_volume(mainline)}
    for r in results:
        in_old, in_new = r["code"] in old_top, r["code"] in new_top
        if in_old and in_new:
            r["arm"] = "两版共选"
        elif in_old:
            r["arm"] = "原版主选"
        elif in_new:
            r["arm"] = "新版主选"
        else:
            r["arm"] = "新版票池" if r["code"] in universe else "全市场观察"
    return results


# ---------------- 数据拉取 ----------------

def _bulk_daily_panel(td_compact: str) -> pd.DataFrame:
    """拉 td_compact 前 LOOKBACK 个交易日的全市场日线（前复权口径：
    除权跳变会伪造跌幅>20%/假破 MA——2026-09-01 审查，与评估机 qfq 对齐）。"""
    # limit 是自然日数（2026-09-10 审查修正）：LOOKBACK+5=45 个自然日常日只含
    # ~31-33 个交易日，长假后不足 30 → :len(grp)<30 全市场跳过=静默零票清空
    # 当日。兄弟器（#13/#20/#21/#22）全部 LOOKBACK*2，本器对齐
    cal = tc.pro.trade_cal(exchange="SSE", end_date=td_compact, limit=LOOKBACK * 2)
    cal = cal[cal["is_open"] == 1].sort_values("cal_date", ascending=False)
    dates = cal[cal["cal_date"] <= td_compact]["cal_date"].head(LOOKBACK).tolist()
    if len(dates) < LOOKBACK:
        # 交易日历窗口不足（极端长假/日历接口异常）：薄面板会把全市场按
        # 数据不足跳过出零票——缺数≠门控不过，抛错走链式重试不记账
        raise ScanDataUnavailable(
            f"交易日历窗口不足：{td_compact} 前仅 {len(dates)} 个交易日 "
            f"< LOOKBACK={LOOKBACK}，本轮不落库不记账"
        )
    dates.sort()
    panel = _base_bulk_daily_panel(dates, iso_dates=False, adjust=True)
    if panel.empty:
        return panel
    return panel.sort_values(["ts_code", "date"]).reset_index(drop=True)


# ---------------- 扫描 ----------------

def scan_trend_confirm(td_compact: str) -> dict:
    """全市场趋势确立扫描。"""
    panel = _bulk_daily_panel(td_compact)
    if panel.empty:
        raise ScanDataUnavailable(f"日线面板缺失：{td_compact}")
    mv_map = bulk_mv_and_names(td_compact, expected_codes=panel.loc[panel["date"].eq(td_compact), "ts_code"])
    total_stocks = panel["ts_code"].nunique()

    results = []
    excluded_bj = 0
    excluded_star = 0

    for code, grp in panel.groupby("ts_code"):
        if not code.endswith((".SZ", ".SH")):
            excluded_bj += 1
            continue
        # 科创板/北交所在计算前先筛掉（20cm 与主口径不同，不进胜率样本）
        if is_stock_excluded(code[:6]):
            excluded_star += 1
            continue
        grp = grp.sort_values("date").reset_index(drop=True)
        if len(grp) < 30:
            continue
        idx_list = grp.index[grp["date"] == td_compact].tolist()
        if not idx_list:
            continue
        # 不变量（2026-09-24 审查 P2-1 钉死）：面板 dates 末位即 td_compact，
        # grp 按日期升序排完当日 bar 恒在末尾，i == len(grp)-1 恒成立；
        # len(grp)>=30 已保证 i>=29。下方所有切片（i-29:i+1 等）在此前提
        # 下永不越界——勿再按「当日 bar 可能在序列中间」的前提加防御分支
        i = idx_list[0]

        closes = grp["close"].tolist()
        highs = grp["high"].tolist()
        lows = grp["low"].tolist()
        vols = grp["vol"].tolist()
        close = closes[i]

        ma5 = sum(closes[i-4:i+1]) / 5
        ma10 = sum(closes[i-9:i+1]) / 10
        ma20 = sum(closes[i-19:i+1]) / 20

        if not (ma5 > ma10 > ma20 and close > ma5):
            continue
        high_30d = max(highs[i-29:i+1])
        drop_high = (close / high_30d - 1) * 100
        if drop_high > DROP_FROM_HIGH:
            continue
        low_30d = min(lows[i-29:i+1])
        bounce = (close / low_30d - 1) * 100
        if bounce < MIN_BOUNCE or bounce > MAX_BOUNCE:
            continue

        above = 0
        for j in range(i, max(0, i-15), -1):
            # i>=29（上方不变量），j 起点距序列头 ≥25 根，5 日窗永不截断
            m5 = sum(closes[j-4:j+1]) / 5
            if closes[j] > m5:
                above += 1
            else:
                break
        if above < MIN_ABOVE_MA5:
            continue

        ret5 = (close / closes[i-5] - 1) * 100
        if ret5 < MIN_RET_5D:
            continue
        ma5v = sum(vols[i-4:i+1]) / 5
        ma20v = sum(vols[i-19:i+1]) / 20
        vr = ma5v / ma20v if ma20v > 0 else 0
        if vr < MIN_VOL_RATIO:
            continue

        info = mv_map.get(code)
        cmv = info["circ_mv"] if info else 0
        if cmv < MIN_CIRC_MV or cmv > MAX_CIRC_MV:
            continue
        name = info["name"] if info else ""
        industry = info["industry"] if info else ""
        if is_stock_excluded(code[:6], name):
            continue
        ret10 = (close / closes[i-10] - 1) * 100

        results.append({
            "code": code[:6], "name": name, "industry": industry,
            "close": round(close, 2), "circ_mv": round(cmv, 0),
            "drop_high": round(drop_high, 1), "bounce": round(bounce, 1),
            "ret_5d": round(ret5, 1), "ret_10d": round(ret10, 1),
            "above_ma5": above, "vol_ratio": round(vr, 2),
            "ma5": round(ma5, 1), "ma10": round(ma10, 1), "ma20": round(ma20, 1),
        })

    return {
        "date": compact_to_iso(td_compact),
        # total_stocks 仅主口径股票（2026-09-24 审查 P3-3）：与 matched 同源
        # （北交所按后缀剔、科创板按 is_stock_excluded 剔），剔除数分别透出
        "funnel": {"total_stocks": total_stocks - excluded_bj - excluded_star,
                   "excluded_bj": excluded_bj, "excluded_star": excluded_star,
                   "matched": len(results)},
        "results": results,
    }


# ---------------- 入库 ----------------

SCREENER_DESC = ("观察器·对照实验(9/2重构，不进实盘决策)：反弹门控=沪深300站上MA20后"
                 "≤4个交易日+情绪门控(涨停≥40家或最高板≥4)；同一个窗口并排跑两套选法——"
                 "原版轨=全市场+旧排序前5，新版轨=主线/回流/修复板块票池+量比序前5，"
                 "risk_level记轨别(两版共选/原版主选/新版主选/新版票池/全市场观察)，"
                 "全量入库攒样本、窗口结束按轨结算数据裁决；个股条件不变(跌>20%+多头排列+"
                 "MA5上方+放量+反弹15%~55%+市值15~1000亿)；旧排序键「强趋势加速」实证"
                 "负信号已废(44%/-0.95% vs 53%/+0.40%)；预注册判据：窗口结束主选轨≥8只"
                 "且胜率≥55%且均超额≥+1%→转正，不足8只仅放宽个股条件一次，两窗口内任一"
                 "合计胜率<45%→证伪归档；历史批(8/12-21共132只)为旧规则样本已标「旧规·」；"
                 "价格条件前复权口径")


def _ensure_screener() -> int:
    return ensure_screener(
        SCREENER_NAME, SCREENER_DESC,
        hold_days=HOLD_DAYS, target_pct=TARGET_PCT, benchmark=BENCHMARK, sort_order=6,
    )


def sync_trend_confirm_today(trade_date_compact: str | None = None) -> dict:
    """主入口：反弹门控+情绪门控 → 全市场扫描 → 对照分轨全量入库（9/2 重构）。"""
    td = tc.resolve_trade_date(trade_date_compact, force=True) if trade_date_compact else tc.resolve_trade_date(None, force=True)
    td_iso = compact_to_iso(td)

    def _blocked(reason: str, extra: dict | None = None) -> dict:
        sid = _ensure_screener()
        logger.info("trend_confirm_blocked date=%s reason=%s", td_iso, reason)
        return {
            "date": td_iso, "screener_id": sid, "added": 0, "total": 0,
            "skipped_reason": reason,
            "funnel": {}, "new_picks": [], "arm_counts": {},
            **(extra or {}),
        }

    regime = _index_regime(td)
    if not regime.get("ok"):
        if regime.get("unavailable"):
            # F4（2026-09-08 外部审查）：数据缺失≠门控不通过——抛错走链式重试，
            # 正常返回会被记账为当日已完成且当日票被空替换
            raise ScanDataUnavailable(f"趋势确立数据不可用：{regime.get('reason')}")
        return _blocked(regime.get("reason"))

    # 反弹窗口内被闸拦的日子留痕（2026-09-24 审查 P3-1）：上穿日常伴冰点特征
    # （涨停<40 且最高板<4），恰是情绪闸要拦的形态——窗口日被拦会饿死预注册
    # 判据的样本。_blocked 透出 regime 上下文，窗口结束结算时可数「窗口内被
    # 拦天数」评估判据可达性，不再是无痕静默
    window_ctx = {
        "regime_days_since_cross": regime.get("days_since_cross"),
        "regime_reason": regime.get("reason"),
    }

    # 9/2 补齐家族统一情绪门控：防"冰点里的技术性上穿"假窗口（反弹窗内通常不拦）
    gate = sentiment_gate_retryable(td_iso)
    if not gate.get("ok"):
        return _blocked(
            f"情绪门控拦截：{gate.get('reason')}",
            extra={"sentiment_gate": {"pool_size": gate.get("pool_size"),
                                      "top_streak": gate.get("top_streak")},
                   **window_ctx},
        )

    # ensure 在 scan 前：scan 抛异常（如指数日线缺）时 desc 仍刷新（#2 的 6ef64f1 同款，9/2 全线审查补）
    sid = _ensure_screener()
    scan = scan_trend_confirm(td)
    boards = universe_boards(td_iso)
    universe = universe_symbols(boards, td_iso)
    picks = assign_arms(scan["results"], universe)

    arm_counts: dict[str, int] = {}
    for p in picks:
        arm_counts[p["arm"]] = arm_counts.get(p["arm"], 0) + 1

    with closing(get_conn()) as conn:
        replace_today_picks(
            sid, td_iso, picks,
            lambda p: (
                p["code"], p["name"], p["close"], td_iso,
                (f"距前高{p['drop_high']:.0f}% 反弹+{p['bounce']:.0f}% "
                 f"5日{p['ret_5d']:+.0f}% 10日{p['ret_10d']:+.0f}% "
                 f"MA5上方{p['above_ma5']}天 量比{p['vol_ratio']}"),
                p["industry"],
                p["arm"],
            ),
            conn,
        )
        evaluate_in_progress(sid, HOLD_DAYS, td_iso, BENCHMARK, conn, "trend_confirm")
        total = count_picks(sid, conn)

    # 无主线日留痕（2026-09-24 审查 P3-2）：判词无 mainline/reflow/repair 板块
    # 是合法市场状态，但新版主选/新版票池两轨会静默归零——「策略分组对比」
    # 表里这两组消失，与数据缺失不可区分。对照实验视角"当日无票池"本身是
    # 应记录的实验条件
    universe_note = None if universe else (
        "当日判词无主线/回流/修复板块，新版轨票池为空（合法市场状态，非数据缺失）"
        if not boards else
        f"板块 {len(boards)} 个但成分合计为空（疑似成分源异常）"
    )

    logger.info(
        "trend_confirm_synced date=%s added=%s total=%s arms=%s",
        td_iso, len(picks), total, arm_counts,
    )
    _arm_order = {"两版共选": 0, "新版主选": 1, "原版主选": 2}
    showcase = sorted(picks, key=lambda p: (_arm_order.get(p["arm"], 9), -p["vol_ratio"]))[:15]
    return {
        "date": td_iso,
        "screener_id": sid,
        "added": len(picks),
        "total": total,
        "funnel": {**scan["funnel"], "universe": len(universe)},
        "arm_counts": arm_counts,
        "universe_empty_reason": universe_note,
        **window_ctx,
        "new_picks": [
            {"symbol": p["code"], "name": p["name"], "sector": p["industry"],
             "entry_close": p["close"], "drop_high": p["drop_high"],
             "bounce": p["bounce"], "ret_5d": p["ret_5d"], "ret_10d": p["ret_10d"],
             "above_ma5": p["above_ma5"], "vol_ratio": p["vol_ratio"],
             "risk_level": p["arm"]}
            for p in showcase
        ],
    }


if __name__ == "__main__":
    import sys, json
    date = sys.argv[1] if len(sys.argv) > 1 else None
    result = sync_trend_confirm_today(date)
    print(json.dumps(result, ensure_ascii=False, indent=2))
