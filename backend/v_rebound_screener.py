"""右坡·V形确认选股器：深跌后右侧爬坡「首次确认日」出票的观察器。

口径来源（2026-09-10 会话，用户问 301390 经纬股份/华盛昌 002980 性质引出）：
- 两只票同属「高位下杀→超跌→V起」：经纬（阴跌 -40% 后缩量慢推，右坡无涨停）
  与华盛昌（急杀 -47% 后涨停接力 +116%，已越前高）。全市场收紧扫描
  （下杀≥45% & V起≥50% & 站上MA20）命中 118 只，共同画像 = 与大盘
  （7/21-7/24 底）同步见底的前期强势中小盘题材股（77/118 谷底集中 7 月下旬、
  流通市值中位 65 亿、57% 峰前 60 日有 ≥2 根大阳线、PE_ttm 中位 91 倍）；
- 半路发现规则全市场回测（深跌≥40%+反弹≥20%+站上拐头MA20+未越前高，次日
  收盘入场、持有至9/9，不复权）：7/20以来2754只、胜率49%、中位-0.1%。
  明星票（经纬 8/11 确认 +22%/MAE-2.4%、蓝盾光电 8/11 +49%、华盛昌上轮
  3/4 +313%/MAE-3%）与失败 V 同在。该探索与本器规则和T+2口径不同，不能
  证明本器收益或身份层有效；保留注册参数，等待同口径分组及样本外验证。

判据（T日盘后，纯规则见 v_rebound_state；qfq 口径）：
- 深跌：近40根最低 low，距其前120根窗口内最高 high（下跌腿起点必须在谷底
  之前）≤-40%，且下跌腿 ≥15 根；
- V起：收盘较谷底 ≥+20%；确认：站上 MA20 且 MA20 较5根前上翘；半路：收盘
  仍低于前高（已越前高=V完成段，不属本器）；
- 身份层（118 只画像提炼，区别于2754次裸点火）：峰前60根（含峰日）qfq
  涨幅≥9.5% 大阳线 ≥2 根（前期强势股跌自己的涨幅）；流通市值 10~250 亿；
- 出票语义=首次确认日：今日条件成立且昨日不成立（确认后不重复出票；中途
  失守后再次确认=新信号）；
- 宇宙：剔科创板/北交所/ST退（家族口径），面板 ≥145 根，当日有 bar。
门控：保留无情绪门控、无姿态闸的注册设置，其收益效果待验证。
排序：V起幅度降序；不设日出票上限（#22 先例）。板块聚类不设门，写入 note。
数据依赖：stock_daily_archive 日档（每日增量 2 次 API）——挂 signal 错峰链
17:45 档，当日档未发布完整抛错不记账、下轮重试。
评估：T+1 开盘买入持有 2 天（T+2 家族口径），沪深300 超额自动结算。
复核节点：n≥30 时复核原注册阈值（胜率≥50%、均超额≥+1%；<45%为负向警示），
  不自动转正/归档；需计交易成本、同日同板块相关性及样本外结果，不能据此认定买点有效。
"""
from __future__ import annotations

import logging
import math
from collections import Counter
from contextlib import closing

import stock_daily_archive
import tushare_client as tc
from db import get_conn
from screener_base import (
    ScanDataUnavailable,
    bulk_mv_and_names,
    compact_to_iso,
    count_picks,
    ensure_screener,
    evaluate_in_progress,
    is_screener_retired,
    is_stock_excluded,
    replace_today_picks,
)

logger = logging.getLogger(__name__)

SCREENER_NAME = "右坡·V形确认"
HOLD_DAYS = 2  # T+2 家族口径（2026-09-06 ab3e7ad 全家族对齐）
TARGET_PCT = 10.0
BENCHMARK = "000300.SH"
SORT_ORDER = 18

PEAK_LOOKBACK = 120      # 下跌腿起点搜索窗（根）
TROUGH_LOOKBACK = 40     # 谷底搜索窗（根）
MIN_LEG_BARS = 15        # 下跌腿最短历时（根）——当日闪崩+反抽不是 V 的下跌腿
CRASH_MIN = 0.40         # 深跌幅度门（谷底 low / 峰 high - 1 ≤ -40%）
REBOUND_MIN = 0.20       # V起幅度门（收盘 / 谷底 low - 1 ≥ +20%）
MA_SLOPE_BARS = 5        # MA20 上翘对照（较5根前）
YANG_PCT = 9.5           # 大阳线判定（qfq 日涨幅 ≥9.5%，10cm 板涨停误差余量）
MIN_PRIOR_YANG = 2       # 身份门：峰前60根大阳线 ≥2 根
PRIOR_WINDOW = 60        # 身份窗口（峰前根数，含峰日）
MIN_PANEL_BARS = 145     # 面板最短根数（120峰窗+MA20/斜率缓冲+前日复核余量）
MIN_CIRC_MV = 10         # 流通市值下限（亿）——micro 壳票深渊不进样本
MAX_CIRC_MV = 250        # 流通市值上限（亿）——118 只画像仅 8 只 >250 亿


def v_rebound_state(
    highs: list[float], lows: list[float], closes: list[float], i: int,
) -> dict | None:
    """在索引 i 评估 V起确认条件（纯函数，单测入口）。

    highs/lows/closes：qfq 序列（旧→新，调用方保证长度 > i）；i：评估日索引。
    返回指标 dict 或 None（任一判据不过）。日期由调用方用 peak_i/trough_i 映射。
    """
    if i < PEAK_LOOKBACK + 25:  # 120日峰窗 + MA20/斜率缓冲 + 前日复核余量
        return None
    t0 = i - TROUGH_LOOKBACK + 1
    seg_lows = lows[t0 : i + 1]
    trough_i = t0 + seg_lows.index(min(seg_lows))
    p0 = i - PEAK_LOOKBACK + 1
    # 下跌腿起点必须在谷底之前：峰只在 [i-119, trough_i] 内找，
    # 否则右坡自身的高点会被误认成「前高」
    seg_highs = highs[p0 : trough_i + 1]
    peak_i = p0 + seg_highs.index(max(seg_highs))
    if trough_i - peak_i < MIN_LEG_BARS:
        return None
    pk, tr, c = highs[peak_i], lows[trough_i], closes[i]
    if pk <= 0 or tr <= 0 or c <= 0:
        return None
    crash = tr / pk - 1
    if crash > -CRASH_MIN:
        return None
    rec = c / tr - 1
    if rec < REBOUND_MIN:
        return None
    gap = c / pk - 1
    if gap >= 0:
        return None  # 已越前高=V完成段，右坡「半路」语义不再成立
    ma20 = sum(closes[i - 19 : i + 1]) / 20.0
    ma20_prev = sum(closes[i - 19 - MA_SLOPE_BARS : i + 1 - MA_SLOPE_BARS]) / 20.0
    if not (c > ma20 and ma20 > ma20_prev):
        return None
    prior_yang = 0
    for j in range(max(1, peak_i - PRIOR_WINDOW + 1), peak_i + 1):
        pre = closes[j - 1]
        if pre > 0 and closes[j] / pre - 1 >= YANG_PCT / 100.0:
            prior_yang += 1
    if prior_yang < MIN_PRIOR_YANG:
        return None  # 身份门：跌的必须是前期涨过的票
    reb_yang = 0
    for j in range(max(1, trough_i + 1), i + 1):
        pre = closes[j - 1]
        if pre > 0 and closes[j] / pre - 1 >= YANG_PCT / 100.0:
            reb_yang += 1
    return {
        "crash_pct": round(crash * 100),
        "rebound_pct": round(rec * 100),
        "gap_pct": round(gap * 100, 1),
        "leg_bars": trough_i - peak_i,
        "up_bars": i - trough_i,
        "prior_yang": prior_yang,
        "rebound_yang": reb_yang,
        "style": "点火式" if reb_yang >= 2 else "慢推式",
        "peak_i": peak_i,
        "trough_i": trough_i,
    }


def _qfq_series(recs: list[dict]) -> tuple[list[float], list[float], list[float]]:
    """按窗口末日因子归一；缺失/无效因子必须重试，不能降级裸价或静默漏票。"""
    try:
        factors = [float(r["adj_factor"]) for r in recs]
    except (KeyError, TypeError, ValueError) as exc:
        raise ScanDataUnavailable("复权因子缺失，等待日档修复") from exc
    if not factors or any(not math.isfinite(f) or f <= 0 for f in factors):
        raise ScanDataUnavailable("复权因子无效，等待日档修复")
    scale = [f / factors[-1] for f in factors]
    highs = [float(r["high"]) * s for r, s in zip(recs, scale)]
    lows = [float(r["low"]) * s for r, s in zip(recs, scale)]
    closes = [float(r["close"]) * s for r, s in zip(recs, scale)]
    return highs, lows, closes


# ---------------- 扫描 ----------------

def scan_v_rebound(td_compact: str) -> dict:
    """V形右坡确认扫描：日档增量同步 → 整窗面板 → 逐票双索引评估（首次确认）。

    当日全市场日线未发布完整时抛 RuntimeError（错峰链不记账下轮重试；
    手动端点转 500 提示）。
    """
    td_iso = compact_to_iso(td_compact)
    funnel = {"stocks": 0, "shape_ok": 0, "new_fire": 0}
    results: list[dict] = []

    stock_daily_archive.sync_archive_through(td_compact)
    panel = stock_daily_archive.load_panel(stock_daily_archive.KEEP_WINDOW, end_date=td_compact)
    if panel.empty or not panel["trade_date"].eq(td_compact).any():
        raise ScanDataUnavailable(f"目标日日档不可用（{td_compact}），等待重试")

    mv_map = bulk_mv_and_names(td_compact)
    missing_mv = []
    for code in panel.loc[panel["trade_date"].eq(td_compact), "ts_code"]:
        mv = mv_map.get(str(code)) or {}
        name = mv.get("name") or ""
        if is_stock_excluded(str(code).split(".")[0], name):
            continue
        cmv = mv.get("circ_mv")
        if not name.strip() or cmv is None or not math.isfinite(cmv) or cmv <= 0:
            missing_mv.append(str(code))
    if missing_mv:
        raise ScanDataUnavailable(
            f"市值/名称数据不完整（{td_compact} 缺失{len(missing_mv)}只），等待重试")

    for code, grp in panel.groupby("ts_code"):
        recs = grp.sort_values("trade_date").to_dict("records")
        if len(recs) < MIN_PANEL_BARS:
            continue
        if str(recs[-1]["trade_date"]) != str(td_compact):
            continue  # 当日停牌旧信号不记今日票
        sym = str(code).split(".")[0]
        highs, lows, closes = _qfq_series(recs)
        funnel["stocks"] += 1
        state = v_rebound_state(highs, lows, closes, len(closes) - 1)
        if state is None:
            continue
        funnel["shape_ok"] += 1
        prev = v_rebound_state(highs[:-1], lows[:-1], closes[:-1], len(closes) - 2)
        if prev is not None:
            continue  # 昨日已确认：非首次确认日，不重复出票
        funnel["new_fire"] += 1

        mv = mv_map.get(str(code)) or {}
        name = mv.get("name") or ""
        cmv = mv.get("circ_mv") or 0
        if not name or cmv < MIN_CIRC_MV or cmv > MAX_CIRC_MV:
            continue
        if is_stock_excluded(sym, name):
            continue
        dates = [compact_to_iso(str(r["trade_date"])) for r in recs]
        results.append({
            "code": sym, "name": name,
            "sector": mv.get("industry") or "",
            "circ_mv": round(cmv, 1),
            "close": round(closes[-1], 2),
            "crash_pct": state["crash_pct"],
            "rebound_pct": state["rebound_pct"],
            "gap_pct": state["gap_pct"],
            "leg_bars": state["leg_bars"],
            "up_bars": state["up_bars"],
            "prior_yang": state["prior_yang"],
            "rebound_yang": state["rebound_yang"],
            "style": state["style"],
            "peak_date": dates[state["peak_i"]],
            "trough_date": dates[state["trough_i"]],
        })

    ind_count = Counter(r["sector"] for r in results if r["sector"])
    for r in results:
        r["cluster_n"] = ind_count.get(r["sector"], 0)
    results.sort(key=lambda p: (-p["rebound_pct"], -p["crash_pct"]))
    return {"date": td_iso, "funnel": funnel, "results": results}


# ---------------- 入库 ----------------

SCREENER_DESC = (
    "右坡·V形确认（观察器，身份层收益增益尚未验证）：深跌=近40根最低low距其前120根窗内"
    "最高high(下跌腿起点须在谷底之前)≤-40%且腿≥15根；V起=收盘较谷底≥+20%；"
    "确认=站上MA20且MA20较5根前上翘；半路=收盘仍低于前高(已越前高=V完成段不属"
    "本器)；身份层=峰前60根qfq大阳线(≥9.5%)≥2根+流通市值10~250亿；出票=首次确认日"
    "(今日成立昨日不成立,失守后再确认=新信号)；保留无情绪门控无姿态闸设置，效果待验证；"
    "排序V起幅度降序不设上限；板块聚类不设门写note；"
    "stock_daily_archive日档每日增量2次API,挂signal错峰链17:45当日未发布完整抛错重试"
    "；持有2天沪深300超额(T+2家族口径)；价格前复权，行情/因子/市值不完整抛错重试。"
    "原探索回测为不复权、次日收盘入场并持有至9/9，不能证明本器T+2表现。"
    "保留注册参数，n≥30仅进入复核：原胜率50%/均超额+1%及胜率<45%阈值供观察，"
    "不自动转正或归档；需核验交易成本、同日同板块相关性及样本外结果。"
)


def _ensure_screener() -> int:
    return ensure_screener(
        SCREENER_NAME, SCREENER_DESC,
        hold_days=HOLD_DAYS, target_pct=TARGET_PCT, benchmark=BENCHMARK,
        sort_order=SORT_ORDER,
    )


def sync_v_rebound_today(trade_date_compact: str | None = None) -> dict:
    """主入口：日档同步 → V形右坡首次确认扫描入库+前向评估（无门控，见 desc）。"""
    td = trade_date_compact or tc.resolve_trade_date(None, force=True)
    td_iso = compact_to_iso(td)

    # ensure 先于扫描（6ef64f1 家族同款）：scan 抛异常时 desc/参数仍刷新
    sid = _ensure_screener()
    if is_screener_retired(sid):
        # C级退役守卫（2026-11-03 edge 体检拍板）：链上/手动入口都不再扫描，
        # 已有票由 sweep_archived_screener_evals 照常结算。复活=archived=0
        logger.info("v_rebound_retired date=%s sid=%s", td_iso, sid)
        return {"date": td_iso, "screener_id": sid, "added": 0, "total": 0,
                "skipped_reason": "C级退役（2026-11-03 edge 体检拍板），链上停扫；复活=archived=0",
                "funnel": {}, "new_picks": []}
    scan = scan_v_rebound(td)
    picks = scan["results"]

    with closing(get_conn()) as conn:
        replace_today_picks(
            sid, td_iso, picks,
            lambda p: (
                p["code"], p["name"], p["close"], td_iso,
                (f"深跌{p['crash_pct']}%/{p['leg_bars']}日·谷底{p['trough_date']}·"
                 f"V起+{p['rebound_pct']}%/{p['up_bars']}日·距前高{p['gap_pct']}%·"
                 f"峰前大阳{p['prior_yang']}根·右坡{p['style']}"
                 f"({p['rebound_yang']}根)·行业今日{p['cluster_n']}只同火"),
                p["sector"], "V坡确认",
            ),
            conn,
        )
        evaluate_in_progress(sid, HOLD_DAYS, td_iso, BENCHMARK, conn, "v_rebound")
        total = count_picks(sid, conn)

    logger.info("v_rebound_synced date=%s added=%s total=%s funnel=%s",
                td_iso, len(picks), total, scan["funnel"])
    return {
        "date": td_iso, "screener_id": sid, "added": len(picks), "total": total,
        "funnel": scan["funnel"],
        "new_picks": [
            {"symbol": p["code"], "name": p["name"], "sector": p["sector"],
             "entry_close": p["close"], "crash_pct": p["crash_pct"],
             "rebound_pct": p["rebound_pct"], "gap_pct": p["gap_pct"],
             "trough_date": p["trough_date"], "style": p["style"],
             "circ_mv": p.get("circ_mv"), "risk_level": "V坡确认"}
            for p in picks
        ],
    }


if __name__ == "__main__":
    import sys, json as _json

    date = sys.argv[1] if len(sys.argv) > 1 else None
    print(_json.dumps(sync_v_rebound_today(date), ensure_ascii=False, indent=2))
