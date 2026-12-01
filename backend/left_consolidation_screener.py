"""企稳·支撑低吸选股器：主线/回流/修复板块小票，深跌后3天不新低+横住。

口径（用户定义，2026-08-16 实测校准）：
- 范围：当日判词板块状态 ∈ 共振确认/主动回流/首次修复 的 BK 成分票；
- 小票：总市值 ≤ 150亿（2026-09-02 结算分桶硬化：150~200亿段 18只 39%/-0.86% 负期望，
  市值-战绩单调 ≤40亿100%/40-80亿62%/80-150亿54%）；剔 ST/退、科创板、北交所、上市不足100天次新；
- 左侧基因：近22个交易日（不含最近3天）高点到低点跌 12%~20%（2026-09-02 硬化：
  回调 20~30% 桶 44%/+0.04% 死区 n=32，跌超20%才横住的多是坠落刀；>30% 彩票尾一并放走）；
- 3天不新低：最近3天最低价都 ≥ 之前下跌的锚定支撑，且3天内部低点不再下移（剔阴跌）；
- 横得住：3日总振幅 ∈ [4%, 8%]；
- 铁律：现价距支撑 ∈ [5%, 12%] 弹离带（2026-08-31 扫描硬化，见下）；
  现价距锚定高点 ≤-10%（压力附近不追涨）；
- 量能：3日均量/前5日均量 ∈ [0.6, 2.5]——允许缩量企稳（主线V弹常缩量），
  上限防爆量出货；3日均成交额 ≥1亿（2026-08-31 参数扫描：0.5~1亿桶胜率46%
  /-0.61%、1~2亿桶62%/+2.24%，5000万下限放太松）。
- 振幅下限 4%（2026-08-31 复核：78 票实证振幅<4% 桶平均超额 -0.16% 胜率 3/11——
  横得太死=没人接的死水；4%~8% 桶全部为正；扫描另证 2~3% 桶 17% 剧毒）。
- 距支撑弹离带 [5%, 12%]（2026-08-31 扫描：14~20% 桶 29%/-1.38% 追高毒区、
  8~11% 桶 64%/+2.98% 甜点——贴太近弹不动、离太远追反弹高点，双向卡）。
- 铁律落地到卡片：收盘破锚定支撑即弃（论点失效，2026-08-31 复核 78 票：收盘破位
  口径 -0.02pp 基本中性，留作失效判定而非收益增强）；T+1 低开≤-1% 放弃（复核：
  9 只触发组内平均超额 +0.63%，中性，留作尾部保险）。
- 持有纪律 = 持满 2 天，不做 T+1 早退（2026-09-06 随全家族 T+3→T+2；原 3 天论证
  2026-08-31 全样本证伪「T+1 尾盘不红即走」：45 只 T1 收绿票卖在 T+1 锁定 -1.53%
  超额、持满 3 天仅 -0.42%，深阴≤-3% 组持有 -2.66% 也优于卖 -3.55%——企稳反弹
  需要时间兑现，T+1 收盘几乎没有信息量）。
- 排序（两分，2026-08-31 扫描）：市值≤80亿（≤80亿组 +4.19% vs >80亿组 +0.20%）
  + 带量≥1.05（带量企稳 +2.89% 最佳），两分降序、同分贴支撑优先；
  弹离带已硬化为门槛不再作排序项。单日不卡名单：全量入库攒样本供参数校准
  （2026-08-31 扫描依据 7 日 5051 只解闸候选，logs/left_consolidation_sweep.py）。
- 主选标记（2026-09-02）：两分排序前 10 只 note 标「主选·」（批内前10 78%/+2.38%
  vs 其余 67%/+1.71%）；36只/天没法全买，标记仅为实盘聚焦，不砍样本。
- 判线原则：纪律执行后仍整批亏损 = 伪主线，弃线换线（主线真假靠人判；
  2026-08 样本：消费板块 7 票 0 胜平均 -2.15%，通信 5 票全胜 +8.88%）。
- 情绪门控：涨停<40家且最高板<4 的冰点/退潮日不出票（与 #11/#12/#18 同口径——
  #11 2026-09-02 才补挂(aa180a9)，此前只有反弹阶段门控；低吸类冰点日负期望；
  2026-08 7个出票日恰好全过门，历史战绩无影响）。
评估：T+1 开盘买入持有 2 日（2026-09-06 全家族 T+3→T+2），沪深300 超额口径，由选股跟踪评估机自动结算。
"""
from __future__ import annotations

import logging
from contextlib import closing
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd

import tushare_client as tc
from db import get_conn
from screener_base import (
    ScanDataUnavailable,
    require_market_frame,
    bulk_daily_panel as _base_bulk_daily_panel,
    compact_to_iso,
    count_picks,
    ensure_screener,
    is_screener_retired,
    evaluate_in_progress,
    is_stock_excluded,
    replace_today_picks,
    sentiment_gate_retryable,
    universe_boards as _universe_boards,
    universe_symbols as _universe_symbols,
)

logger = logging.getLogger(__name__)

SCREENER_NAME = "企稳·支撑低吸"
# 持有期2天：2026-09-06 全部选股器 T+3→T+2（用户拍板：短线时效）；
# 已结算历史按 T+3 口径保留（证据链），不回改。
# （8/20 定3天依据：左侧企稳反弹T+1~T+3即见分晓，持5天穿回撤期）。
HOLD_DAYS = 2
TARGET_PCT = 10.0
BENCHMARK = "000300.SH"

LOOKBACK = 30            # 拉取交易日数
ANCHOR_DAYS = 22         # 锚定窗（不含最近3天）
RECENT_DAYS = 3          # 横盘观察天数
MAX_TOTAL_MV = 150.0     # 总市值上限（亿）；2026-09-02 结算分桶硬化：150~200亿段
                         # 39%/-0.86% 负期望(n=18)且市值-战绩单调，200亿尾巴砍掉
MIN_LIST_AGE_DAYS = 100  # 上市天数下限（剔次新）
MIN_DROP_PCT = 12.0      # 锚定窗内高到低最小跌幅 %
MAX_DROP_PCT = 20.0      # 锚定窗内高到低最大跌幅 %；2026-09-02 结算分桶硬化：
                         # 回调20~30%桶 44%/+0.04% 死区(n=32)，浅回调的企稳才可信
MIN_RANGE_PCT = 4.0      # 3日总振幅下限 %（横得太死=死水，2026-08-31 实证）
MAX_RANGE_PCT = 8.0      # 3日总振幅上限 %
MIN_OFF_LOW_PCT = 5.0    # 距支撑弹离带下限 %（贴太近弹不动；08-31 扫描硬化）
MAX_OFF_LOW_PCT = 12.0   # 距支撑弹离带上限 %（14~20%桶29%胜率追高毒区）
MAX_OFF_HIGH_PCT = -10.0  # 现价距锚定高点上限（负值=至少低10%）
VOL_RATIO_LO = 0.6       # 量比下限（<0.6桶17%胜率剧毒，0.6恰好；抬到0.7/0.8反降胜率）
VOL_RATIO_HI = 2.5       # 量比上限（防爆量）
MIN_AMOUNT_YI = 1.0      # 3日均成交额下限（亿）；0.5~1亿桶46%/-0.61% vs 1~2亿62%
# 票池状态=主线/回流/修复（定义收编至 screener_base.BOARD_UNIVERSE_STATES）


# ---------------- 纯规则（单测入口） ----------------

def evaluate_left_consolidation(rows: list[dict]) -> dict | None:
    """输入按日期升序的日线字典列表（high/low/close/vol/amount 必填）。

    满足全部条件返回指标 dict，否则 None。rows 长度须 ≥ ANCHOR_DAYS+RECENT_DAYS。
    """
    if len(rows) < ANCHOR_DAYS + RECENT_DAYS:
        return None
    anchor = rows[-(RECENT_DAYS + ANCHOR_DAYS):-RECENT_DAYS]
    recent = rows[-RECENT_DAYS:]
    anchor_low = min(float(r["low"]) for r in anchor)
    prior_high = max(float(r["high"]) for r in anchor)
    close = float(rows[-1]["close"])
    if prior_high <= 0 or anchor_low <= 0:
        return None

    drop = (prior_high - anchor_low) / prior_high * 100
    if drop < MIN_DROP_PCT:
        return None
    if drop > MAX_DROP_PCT:
        return None  # 深回调毒区（2026-09-02 结算分桶硬化）

    recent_lows = [float(r["low"]) for r in recent]
    if min(recent_lows) < anchor_low:
        return None  # 3日创锚定新低
    if any(float(r["vol"]) <= 0 for r in recent):
        return None  # 停牌
    if recent_lows[-1] < min(recent_lows[:-1]):
        return None  # 3天内部低点仍在下移（阴跌非横盘）

    rng = (max(float(r["high"]) for r in recent) - min(recent_lows)) / close * 100
    if not (MIN_RANGE_PCT <= rng <= MAX_RANGE_PCT):
        return None

    off_high = (close / prior_high - 1) * 100
    if off_high > MAX_OFF_HIGH_PCT:
        return None
    off_low = (close / anchor_low - 1) * 100
    if not (MIN_OFF_LOW_PCT <= off_low <= MAX_OFF_LOW_PCT):
        return None

    v3 = sum(float(r["vol"]) for r in recent) / RECENT_DAYS
    v5 = sum(float(r["vol"]) for r in anchor[-5:]) / 5
    ratio = v3 / v5 if v5 > 0 else 0.0
    if not (VOL_RATIO_LO <= ratio <= VOL_RATIO_HI):
        return None
    amt3 = sum(float(r.get("amount") or 0) for r in recent) / RECENT_DAYS
    if amt3 < MIN_AMOUNT_YI * 1e5:  # amount 单位千元，1亿=1e5千元
        return None

    return {
        "anchor_low": round(anchor_low, 2),
        "prior_high": round(prior_high, 2),
        "drop": round(drop, 1),
        "off_low": round(off_low, 1),
        "off_high": round(off_high, 1),
        "range": round(rng, 1),
        "vol_ratio": round(ratio, 2),
        "amount_yi": round(amt3 / 1e5, 2),
    }


RANK_SMALL_MV = 80.0       # ≤80亿小票弹性（+4.19% vs >80亿+0.20%）
RANK_VOL_WITH = 1.05       # 带量企稳（+2.89% 两类最佳）


def last_bar_is_scan_date(rows: list[dict], td_compact: str) -> bool:
    """最后一根K线必须是扫描日：当日停牌票的最后K线停在更早日期，
    拿旧信号记今日票会失真（当日停牌通常也无 daily_basic 行被市值闸拦下，
    此处是纵深防御——2026-09-01 审查补）。"""
    return bool(rows) and str(rows[-1].get("date")) == str(td_compact)


def _rank_score(p: dict) -> int:
    """2026-08-31 扫描两分：小市值 + 带量，命中越多越优先（弹离带已硬化为门槛）。"""
    score = 0
    if p["total_mv"] <= RANK_SMALL_MV:
        score += 1
    if p["vol_ratio"] >= RANK_VOL_WITH:
        score += 1
    return score


def rank_picks(results: list[dict]) -> list[dict]:
    """按两分降序（同分则贴支撑、带量优先）。单日不卡名单，全量入库攒样本
    供参数校准——20只上限是平台默认容量而非实证筛选，2026-08-31 起废除。"""
    return sorted(
        results,
        key=lambda x: (-_rank_score(x), x["off_low"], -x["vol_ratio"]),
    )


TOP_N_MAIN = 10  # 主选标记数：批内前10 note 标「主选·」（2026-09-02 验证：前10
                 # 78%/+2.38% vs 其余 67%/+1.71%）；不砍样本，仅实盘聚焦


def mark_main_picks(picks: list[dict]) -> list[dict]:
    """两分排序前 TOP_N_MAIN 只打主选标记（原地）。单日 30+ 只没法全买，
    主选给实盘聚焦；全量保留攒样本，与「不卡名单」不冲突。"""
    for i, p in enumerate(picks):
        p["is_main"] = i < TOP_N_MAIN
    return picks


def _risk_of(p: dict) -> str:
    return "带量企稳" if p["vol_ratio"] >= RANK_VOL_WITH else "缩量企稳"


# ---------------- 扫描 ----------------

def scan_left_consolidation(td_compact: str) -> dict:
    """全市场拉 30 日面板，限主线/回流/修复成分小票跑左侧企稳规则。"""
    td_iso = compact_to_iso(td_compact)
    boards = _universe_boards(td_iso)
    universe = _universe_symbols(boards, td_iso)

    cal = tc.pro.trade_cal(exchange="SSE", end_date=td_compact, limit=LOOKBACK * 2)
    cal = cal[cal["is_open"] == 1].sort_values("cal_date", ascending=False)
    dates = sorted(cal[cal["cal_date"] <= td_compact]["cal_date"].head(LOOKBACK).tolist())

    panel = _base_bulk_daily_panel(dates, iso_dates=False, adjust=True)  # 前复权：除权跳变会伪造深跌/弹离带(2026-09-01审查)
    if panel.empty:
        raise ScanDataUnavailable(f"日线面板缺失：{td_compact}")
    panel = panel.sort_values(["ts_code", "date"]).reset_index(drop=True)

    basic = tc.pro.daily_basic(trade_date=td_compact, fields="ts_code,total_mv")
    target_codes = panel.loc[panel["date"].eq(td_compact), "ts_code"]
    require_market_frame(basic, "总市值", positive=("total_mv",), expected_codes=target_codes)
    mv = {str(r.ts_code): float(r.total_mv) / 1e4 for r in basic.itertuples() if r.total_mv}
    stocks = tc._get_stock_list()
    require_market_frame(stocks, "股票基础信息", text=("name", "list_date"), expected_codes=target_codes)
    names, list_dates = {}, {}
    for r in stocks.itertuples():
        names[str(r.ts_code)] = getattr(r, "name", "") or ""
        list_dates[str(r.ts_code)] = str(getattr(r, "list_date", "") or "")
    # F7（2026-09-08 外部审查）：上市时长相对「信号日」而非当前日期——
    # 补扫历史日期时用 now() 会把当时仍属次新的票放进来（4/15 上市票在 7/1
    # 只有 77 天，9/8 补扫 7/1 却按 100+ 天放行）
    signal_day = datetime.strptime(td_compact, "%Y%m%d")
    min_list = (signal_day - timedelta(days=MIN_LIST_AGE_DAYS)).strftime("%Y%m%d")

    funnel = {"boards": len(boards), "universe": len(universe), "in_pool": 0, "matched": 0,
              "stale_last_bar": 0}
    results = []
    for code, grp in panel.groupby("ts_code"):
        symbol = code.split(".")[0]
        info = universe.get(symbol)
        if info is None:
            continue
        if not code.endswith((".SZ", ".SH")) or is_stock_excluded(symbol, names.get(code, "")):
            continue
        name = names.get(code, "")
        total_mv = mv.get(code, 0.0)
        if not total_mv or total_mv > MAX_TOTAL_MV:
            continue
        ld = list_dates.get(code, "")
        if ld and ld.isdigit() and ld > min_list:
            continue
        funnel["in_pool"] += 1
        rows = grp.to_dict("records")
        if not last_bar_is_scan_date(rows, td_compact):
            funnel["stale_last_bar"] += 1
            continue  # 当日停牌：最后K线不是扫描日，旧信号不记今日票
        metrics = evaluate_left_consolidation(rows)
        if metrics is None:
            continue
        funnel["matched"] += 1
        results.append({
            "code": symbol, "name": name, "sector": info["sector"],
            "close": round(float(rows[-1]["close"]), 2),
            "total_mv": round(total_mv, 0),
            **metrics,
        })

    return {"date": td_iso, "funnel": funnel, "results": results}


# ---------------- 入库 ----------------

SCREENER_DESC = ("共振确认/回流/修复板块小票(≤150亿,9/2硬化:150-200亿段39%/-0.86%负期望)"
                 "：深跌12%~20%(9/2硬化:回调>20%桶44%死区)后3天不新低+横住(振幅4%~8%)+"
                 "距支撑弹离带5%~12%+量比0.6~2.5+3日均额≥1亿；两分排序=≤80亿/带量≥1.05"
                 "优先，前10标「主选·」(78% vs 其余67%)；单日不卡名单全量入库；铁律=低开"
                 "≤-1%弃、收盘破支撑弃、持满2天不早退(2026-09-06随T+2同步)；冰点/退潮日不出票；整批亏损=伪主线"
                 "，弃线；价格条件前复权口径(9/1除权跳变修复)；≤9/1历史批181只已标「旧规·」"
                 "(8/28前=8/31整改前参数，8/31-9/1两批63只=9/2硬化前中间代：市值≤200亿/"
                 "回调无上限，9/6补标)")


def _ensure_screener() -> int:
    return ensure_screener(
        SCREENER_NAME, SCREENER_DESC,
        hold_days=HOLD_DAYS, target_pct=TARGET_PCT, benchmark=BENCHMARK, sort_order=8,
    )


def sync_left_consolidation_today(trade_date_compact: str | None = None) -> dict:
    """主入口：情绪门控 → 扫描今日左侧企稳票入库+前向评估（冰点/退潮日零出票）。"""
    # 只信调度链传入的 compact（2026-09-10 钳日事故）：备源先行窗内链已把口径
    # 翻到今日，此处再用 tushare 指数重解析会被钳回昨日——昨日票先删后插重写
    # 一遍还记今日账（9/9 15:52 实锤重写前日批）。显式传参=调用方对日期负责；
    # 无参才保守解析（与 #12/#17 家族约定一致，链侧另有结果日期核对兜底）
    td = trade_date_compact or tc.resolve_trade_date(None, force=True)
    td_iso = compact_to_iso(td)

    sid = _ensure_screener()
    if is_screener_retired(sid):
        # C级退役守卫（2026-09-16 拍板C）：archived=1 后链上/手动入口都不再扫描，
        # 已有票由判词链尾的 sweep_archived_screener_evals 照常结算。复活=拍板后
        # UPDATE screeners SET archived=0 WHERE id=?，无需改代码
        logger.info("left_consolidation_retired date=%s", td_iso)
        return {"date": td_iso, "screener_id": sid, "added": 0, "total": 0,
                "skipped_reason": "C级退役（2026-09-16 准入分级拍板），链上停扫；复活=拍板后 archived=0",
                "funnel": {}, "new_picks": []}

    gate = sentiment_gate_retryable(td_iso)
    if not gate.get("ok"):
        sid = _ensure_screener()
        logger.info("left_consolidation_blocked date=%s gate=%s", td_iso, gate)
        return {
            "date": td_iso, "screener_id": sid, "added": 0, "total": 0,
            "skipped_reason": f"情绪门控拦截：{gate.get('reason')}",
            "funnel": {}, "new_picks": [],
        }

    scan = scan_left_consolidation(td)
    picks = mark_main_picks(rank_picks(scan["results"]))
    sid = _ensure_screener()

    with closing(get_conn()) as conn:
        replace_today_picks(
            sid, td_iso, picks,
            lambda p: (
                p["code"], p["name"], p["close"], td_iso,
                (f"{'主选·' if p.get('is_main') else ''}"
                 f"支撑{p['anchor_low']:.2f}(收盘破位即弃) 低开≤-1%弃 持满2天 "
                 f"距支撑+{p['off_low']:.0f}% "
                 f"距高点{p['off_high']:.0f}% 回调{p['drop']:.0f}% 振幅{p['range']:.0f}% "
                 f"量比{p['vol_ratio']} 市值{p['total_mv']:.0f}亿"),
                p["sector"], _risk_of(p),
            ),
            conn,
        )
        evaluate_in_progress(sid, HOLD_DAYS, td_iso, BENCHMARK, conn, "left_consolidation")
        total = count_picks(sid, conn)

    logger.info(
        "left_consolidation_synced date=%s added=%s total=%s funnel=%s",
        td_iso, len(picks), total, scan["funnel"],
    )
    return {
        "date": td_iso,
        "screener_id": sid,
        "added": len(picks),
        "total": total,
        "funnel": scan["funnel"],
        "new_picks": [
            {"symbol": p["code"], "name": p["name"], "sector": p["sector"],
             "entry_close": p["close"], "anchor_low": p["anchor_low"],
             "off_low": p["off_low"], "off_high": p["off_high"],
             "vol_ratio": p["vol_ratio"], "risk_level": _risk_of(p),
             "is_main": p["is_main"]}
            for p in picks[:15]
        ],
    }


if __name__ == "__main__":
    import json
    import sys
    date = sys.argv[1] if len(sys.argv) > 1 else None
    result = sync_left_consolidation_today(date)
    print(json.dumps(result, ensure_ascii=False, indent=2))
