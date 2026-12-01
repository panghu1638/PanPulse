"""蓄势·地量启动选股器（#25）：超跌地量横盘后的启动日埋伏（2026-09-23 拍板落地）。

来历：用户框架「涨停前一天选股、第二天看盘买进」。9/22 Phase 0 回测
（logs/pre_limit_phase0_20260922.py，信号窗 7/1-9/18）双裁——
①「T-1 猜次日板」不成立：T 日涨停率仅 3%（基线 1.4%），预注册 10% 线未达，不建打板器；
②同一 T-1 信号「不指望板、赚启动后两天惯性」过审：T+1 开盘买→T+2 收盘超额
（=家族 hold_days=2 口径，零特调）72-73%/+2.8~3.1%；去重（同票一次启动只计一次）
后 n=93 只不同票 73%/+3.06%；去掉涨停命中票仍 72%/+2.62%（族群整体右移非右尾）；
与 #8/#23 出票零重叠（#8 要首板确认、#23 要 40% 深跌，本器 25%+无板=前置层）。

⚠ regime 依赖警示（Phase 0 分月）：7月 n=53 72%/+1.85、8月 n=35 83%/+5.11、
9月仅 5 信号 20%/中位负——反弹月主力，修复市信号稀薄。台账自上线日起攒 OOS
真账，回测票不回填（#15/#17/#23 先例）。

判据（Phase 0 参数原样固化，防调参漂移；全为信号日 T0 收盘后可知）：
- 超跌：近 20 日最高 high → 今收 ≤ -25%；
- 地量横盘：前 5 日均成交额 ≤ 前 20 日均成交额 × 0.65（洗盘洗透的量能证据）；
- 启动日：今日涨幅 ∈ [3%, 7%] 且 收盘位置(收-低)/(高-低) ≥ 0.5 且
  今日额 ≥ 前 5 日均额 × 1.2（温和放量非爆量）且 今日非涨停；
- 主力留守：近 3 日（含当日）主力净额（超大+大单）> 0 的天数 ≥ 2；
- 流通市值 20~150 亿；剔 ST/退/科创/北交；一字开盘弃（评估语义）。

预注册裁决（n≥30 OOS）：胜率 ≥55% 且均超额 ≥+1% → 转正；胜率 <45% 或
均超额 ≤0 → 证伪归档（#21 先例）；灰区攒到 n≥60 复审。分 regime 呈现
（反弹月/修复月分账）：两 regime 符号相反时延长观察到 n≥60 再裁。
出票=观察票非买入指令；不挂情绪门/判词门（Phase 0 口径即全 regime）。
"""
from __future__ import annotations

import logging
from contextlib import closing

import tushare_client as tc
from db import get_conn
from screener_base import (
    ScanDataUnavailable,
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

SCREENER_NAME = "蓄势·地量启动"
# T+1 开盘买入持有 2 日（T+2 收盘卖）——与 Phase 0 口径 a 完全一致
HOLD_DAYS = 2
TARGET_PCT = 10.0
BENCHMARK = "000300.SH"

DROP_WINDOW = 20        # 超跌回看窗（交易日，不含当日）
DROP_PCT = -25.0        # 近 20 日最高 high → 今收 ≤ -25%（Phase 0 三档的中位最优档）
SHRINK_DAYS = 5         # 地量分子窗（前 5 日）
SHRINK_RATIO = 0.65     # 前 5 日均额 ≤ 前 20 日均额 × 0.65
LAUNCH_PCT_MIN = 3.0    # 启动日涨幅下限
LAUNCH_PCT_MAX = 7.0    # 启动日涨幅上限（爆量长阳属追高异动，留给动量器）
LAUNCH_POS_MIN = 0.5    # 收盘位置下限（收在中位上方）
LAUNCH_VOL_X = 1.2      # 启动日额 ≥ 前 5 日均额 × 1.2（温和放量）
FUND_DAYS = 3           # 主力净流入观察窗（含当日）
FUND_MIN_DAYS = 2       # 净流入 > 0 的天数下限
MV_MIN = 200000.0       # 流通市值下限（万元）= 20 亿
MV_MAX = 1500000.0      # 流通市值上限（万元）= 150 亿


# ---------------- 共享单腿判定（2026-09-24 审查 P3-2：判据单源） ----------------
# 此前涨停/涨幅带等判据在 launch_signal 纯函数与扫描主循环各写一遍（0.2 容差
# 双处维护有漂移风险）——提取为共享函数，两路同源调用；主循环保留逐层
# funnel 计数与「先便宜后贵」的性能顺序

def pct_in_launch_band(pct_today: float, limit_today: float) -> bool:
    """启动日涨幅带 [3%, 7%] 且非涨停（0.2 容差，Phase 0 口径）。"""
    if pct_today >= limit_today - 0.2:
        return False
    return LAUNCH_PCT_MIN <= pct_today <= LAUNCH_PCT_MAX


def close_pos_of(close: float, high: float, low: float) -> float:
    """收盘位置 (收-低)/(高-低)；一字/零振幅按 1.0（收在最高=最强收位）。"""
    rng = high - low
    return (close - low) / rng if rng > 0 else 1.0


def shrink_and_launch_ok(a5: float, a20: float, today_amt: float) -> bool:
    """地量横盘（前5日≤前20日×0.65）且温和放量（今日≥前5日×1.2）。"""
    if a20 <= 0:
        return False
    return a5 <= a20 * SHRINK_RATIO and today_amt >= a5 * LAUNCH_VOL_X


# ---------------- 纯规则（单测入口） ----------------

def launch_signal(
    drop_pct: float,
    prev5_avg_amt: float,
    prev20_avg_amt: float,
    today_amt: float,
    pct_today: float,
    limit_today: float,
    close_pos: float,
    fund_pos_days: int,
) -> dict:
    """地量启动日判定（全部 T0 收盘后可知；与 Phase 0 回测逐条同参）。

    close_pos=(收-低)/(高-低)；fund_pos_days=近 3 日主力净额>0 天数。
    """
    if not pct_in_launch_band(pct_today, limit_today):
        return {"ok": False, "reason": f"涨幅{pct_today:+.1f}%不在启动带[{LAUNCH_PCT_MIN},{LAUNCH_PCT_MAX}]（板/区间外）"}
    if close_pos < LAUNCH_POS_MIN:
        return {"ok": False, "reason": f"收盘位置{close_pos:.2f}<{LAUNCH_POS_MIN}（未收在中位上方）"}
    if drop_pct > DROP_PCT:
        return {"ok": False, "reason": f"超跌{drop_pct:.1f}%浅于{DROP_PCT}%（未洗透）"}
    if prev20_avg_amt <= 0 or prev5_avg_amt > prev20_avg_amt * SHRINK_RATIO:
        return {"ok": False, "reason": "前5日未缩至地量（洗盘不充分）"}
    if today_amt < prev5_avg_amt * LAUNCH_VOL_X:
        return {"ok": False, "reason": "启动日未温和放量（<前5日均额×1.2）"}
    if fund_pos_days < FUND_MIN_DAYS:
        return {"ok": False, "reason": f"主力近{FUND_DAYS}日仅{fund_pos_days}日净流入（无留守）"}
    return {"ok": True, "reason": (
        f"超跌{drop_pct:.0f}%·地量{prev5_avg_amt / prev20_avg_amt:.2f}·"
        f"启动+{pct_today:.1f}%·主力{fund_pos_days}/{FUND_DAYS}日")}


# ---------------- 扫描 ----------------

def _day_map(api, d: str, fields: str, label: str) -> dict[str, dict]:
    """按交易日批量拉全市场，返回 {sym: {col: val}}；缺数抛 ScanDataUnavailable 走链重试。"""
    df = api(trade_date=d, fields=fields)
    flds = [f.strip() for f in fields.split(",") if f.strip() != "ts_code"]
    if df is None or not set(flds).issubset(df.columns) or len(df) < 1000:
        raise ScanDataUnavailable(f"{label} {d} 数据缺失（{0 if df is None else len(df)}行）——本轮不落库不记账")
    return {str(rec["ts_code"]).split(".")[0]: {f: rec[f] for f in flds}
            for rec in df.to_dict("records")}


def _main_net(day_map: dict, sym: str) -> float | None:
    r = day_map.get(sym)
    if not r:
        return None
    return ((float(r.get("buy_elg_amount") or 0) - float(r.get("sell_elg_amount") or 0))
            + (float(r.get("buy_lg_amount") or 0) - float(r.get("sell_lg_amount") or 0)))


def scan_oversold_launch(td_iso: str) -> dict:
    """地量启动日扫描。td_iso=信号日（ISO）。判据必要腿缺数据一律抛错重试；真零票正常返回。"""
    td = td_iso.replace("-", "")

    today = tc.pro.daily(
        trade_date=td, fields="ts_code,trade_date,open,high,low,close,pct_chg,amount",
    )
    require_market_frame(
        today, "蓄势启动全市场日线", positive=("close",), nonnegative=("amount",), date=td,
    )
    px_map = {str(rec["ts_code"]).split(".")[0]: rec
              for rec in today.to_dict("records")}

    # 前 20 日历史窗（高地量分母；_recent_trade_dates 含当日，去尾 21→20）
    window = tc._recent_trade_dates(td, DROP_WINDOW + 1)[:-1]
    if len(window) < DROP_WINDOW:
        raise ScanDataUnavailable(
            f"历史交易日窗不足{DROP_WINDOW}根（{td_iso}）——超跌/地量判据缺输入，本轮不落库"
        )
    high_by_day: list[dict[str, float]] = []
    amt_by_day: list[dict[str, float]] = []
    for d in window:
        m = _day_map(tc.pro.daily, d, "ts_code,high,amount", "蓄势启动历史日线")
        high_by_day.append({s: float(v["high"]) for s, v in m.items()})
        amt_by_day.append({s: float(v["amount"]) for s, v in m.items()})

    # 主力净额：近 3 日（含当日）。当日腿缺失=资金判据失真，抛错重试（#22 同款语义）
    fund_days = [td, window[-1], window[-2]]
    fund_maps = [_day_map(tc.pro.moneyflow, d, "ts_code,buy_elg_amount,sell_elg_amount,buy_lg_amount,sell_lg_amount",
                          "蓄势启动资金流") for d in fund_days]
    mv_map = _day_map(tc.pro.daily_basic, td, "ts_code,circ_mv", "蓄势启动市值")

    stocks = tc._get_stock_list()
    names = {str(s.ts_code).split(".")[0]: (getattr(s, "name", "") or "")
             for s in stocks.itertuples()}

    results = []
    funnel = {"mv_band": 0, "launch_band": 0, "dropped": 0, "shrunk": 0, "funded": 0}
    for sym, px in px_map.items():
        name = names.get(sym, "")
        if is_stock_excluded(sym, name):
            continue
        mv = mv_map.get(sym, {}).get("circ_mv")
        if not mv or not (MV_MIN <= float(mv) <= MV_MAX):
            continue
        pct = float(px["pct_chg"])
        hi, lo, close = float(px["high"]), float(px["low"]), float(px["close"])
        amt = float(px["amount"] or 0)
        # P3-2（2026-09-24 审查）：涨停/涨幅带判定改调共享单腿函数——
        # 此前与 launch_signal 各写一遍（0.2 容差双处维护），判据单源化
        if not pct_in_launch_band(pct, limit_pct(sym)):
            continue
        funnel["launch_band"] += 1
        if close_pos_of(close, hi, lo) < LAUNCH_POS_MIN:
            continue
        his = [m.get(sym) for m in high_by_day]
        amts = [m.get(sym) for m in amt_by_day]
        if any(v is None for v in his) or any(v is None for v in amts):
            continue  # 历史窗缺任一日（停牌/数据洞）：超跌与地量口径失真，弃
        drop = (close / max(his) - 1) * 100
        if drop > DROP_PCT:
            continue
        funnel["dropped"] += 1
        a5 = sum(amts[-SHRINK_DAYS:]) / SHRINK_DAYS
        a20 = sum(amts) / DROP_WINDOW
        if not shrink_and_launch_ok(a5, a20, amt):
            continue
        funnel["shrunk"] += 1
        fund_pos = sum(1 for m in fund_maps if (_main_net(m, sym) or 0) > 0)
        if fund_pos < FUND_MIN_DAYS:
            continue
        funnel["funded"] += 1
        results.append({
            "code": sym, "name": name,
            "drop_pct": round(drop, 1),
            "shrink": round(a5 / a20, 2),
            "pct_today": round(pct, 1),
            "amount_yi": round(amt / 1e5, 1),  # 千元 → 亿元
            "fund_pos": fund_pos,
            "circ_mv_yi": round(float(mv) / 10000, 0),
            "close": round(close, 2),
        })

    results.sort(key=lambda r: r["drop_pct"])  # 跌得越深，反弹空间排序越前
    return {"date": td_iso, "funnel": funnel, "results": results}


# ---------------- 入库 ----------------

SCREENER_DESC = ("蓄势·地量启动(#25,9/23拍板Phase0过审落地)：超跌(近20日最高high→今收≤-25%)"
                 "+地量横盘(前5日均额≤前20日×0.65)+启动日(涨3~7%·收位≥0.5·额≥前5日×1.2·非涨停)"
                 "+主力留守(近3日≥2日净流入)+流通20~150亿·剔ST/科创/北交·一字弃。T+1开盘买持有2日"
                 "(家族口径=回测口径a零特调)。Phase0证据(7-9月回测,去重n=93只票)：口径a 73%/+3.06%"
                 "中位+2.39,去涨停票仍72%/+2.62(族群右移非右尾),与#8/#23零重叠(前置层真增量)；"
                 "⚠regime依赖：7月72%/+1.85·8月83%/+5.11·9月仅5信号20%(反弹月主力修复市稀薄)。"
                 "台账自上线日起攒OOS真账回测票不回填。预注册裁决(n≥30)：胜率≥55%且均超额≥+1%=转正；"
                 "<45%或≤0=证伪归档(#21先例)；灰区攒n≥60；分regime呈现两regime符号相反延至n≥60再裁。"
                 "锚样本=新炬605398(9/21地量末端+5.2%→9/22涨停,Phase0族群少数板样本)。出票=观察票"
                 "非买入指令,不挂情绪门/判词门(Phase0口径即全regime)")


def _ensure_screener() -> int:
    return ensure_screener(
        SCREENER_NAME, SCREENER_DESC,
        hold_days=HOLD_DAYS, target_pct=TARGET_PCT,
        benchmark=BENCHMARK, sort_order=15,
    )


def sync_oversold_launch_today(trade_date_compact: str | None = None) -> dict:
    """主入口：地量启动日扫描入库+触发前向评估。"""
    td = trade_date_compact or tc.resolve_trade_date(None, force=True)
    td_iso = compact_to_iso(td)
    # ensure 先于扫描（家族同款 6ef64f1）：scan 抛异常时 desc/参数仍刷新
    sid = _ensure_screener()
    scan = scan_oversold_launch(td_iso)
    picks = scan["results"]

    with closing(get_conn()) as conn:
        replace_today_picks(
            sid, td_iso, picks, lambda p: (
                p["code"], p["name"], p["close"], td_iso,
                (f"超跌{p['drop_pct']:.0f}%·地量{p['shrink']:.2f}·启动+{p['pct_today']:.1f}%·"
                 f"额{p['amount_yi']:.1f}亿·主力{p['fund_pos']}/3日·流通{p['circ_mv_yi']:.0f}亿·"
                 f"蓄势埋伏观察票非买入指令·一字开盘弃"),
                "", "地量启动",
            ),
            conn,
        )
        evaluate_in_progress(sid, HOLD_DAYS, td_iso, BENCHMARK, conn, "oversold_launch")
        total = count_picks(sid, conn)

    logger.info(
        "oversold_launch_synced date=%s added=%s total=%s funnel=%s",
        td_iso, len(picks), total, scan.get("funnel"),
    )
    return {
        "date": td_iso,
        "screener_id": sid,
        "added": len(picks),
        "total": total,
        "funnel": scan.get("funnel"),
        "new_picks": picks[:10],
    }


if __name__ == "__main__":
    import json as _json
    import sys

    date = sys.argv[1] if len(sys.argv) > 1 else None
    result = sync_oversold_launch_today(date)
    print(_json.dumps(result, ensure_ascii=False, indent=2))
