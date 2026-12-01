"""头牌·无门实验选股器（#24）：#17 三步选法的无门实验分支（2026-09-21 拍板 B）。

来历：#17 的三层门（收跌门+假摔门+漏斗）是 2026-08-31 用 8 月 n=9 天校准的手工
缝补，门窄→样本攒不动→n≥30 复核永远到不了。7-9 月拆门复测（logs/deep_day_
test_20260921.py）方向支持门控（深跌 78 票 -1.93%/45% vs 浅跌 +0.54%/49%），
但复合效应从未整体验证。本器拆掉收跌门与假摔门，同一套三步选法天天出票、
T+2 正常结算，按「日子类型」分桶攒样本——门不拦出票，只做标注。

四桶（互斥完备，桶判定输入与 #17 假摔门同源）：
- 无门·涨        沪深300 当日 ≥ 0
- 无门·深跌      沪深300 当日 ≤ -0.9%
- 无门·浅跌假摔  -0.9%<当日<0 且 dip_quality_rule 放行（#17 现行开门区）
- 无门·浅跌拦区  -0.9%<当日<0 且 dip_quality_rule 拦截（宽度塌/退潮）
桶标签落每张票的 note 前缀（统计分轨纪律：标注必须落 note 前缀，统计不读
risk_level），note 同时带红盘占比/涨停家数特征值供组内再分析。

预注册判据（四桶分头攒样本，T+2 口径，n≥30 分桶裁决，按 note 前缀过滤）：
- 开门（该桶未来给 #17 放行）：胜率 ≥50% 且均超额 ≥ +0.5%
- 维持拦截：胜率 <45% 或均超额 ≤ 0
- 灰区：继续攒到 n≥60 复审
裁决出口：按桶给 #17 重画门（独立任务届时拍板）。本器永不因战绩归档——
它是战绩采集器，四桶全裁决完才考虑退役。

选法完全复用 #17（涨停聚集≥3 概念线前4条 → 线内5日涨幅前5 → 今日红盘 →
成交额前2/板块；剔ST/科创/北交、一字开盘弃注记），不挂情绪门（实验器，
同 #8/#23 族），出票=观察票非买入指令。与 #2/#12 等真器的相关性解读须意识到
本器在涨日桶内与动量器天然重叠——桶级裁决只回答「#17 的门该开多大」。

2026-09-30 变更：#17 已拆收跌门（用户拍板，涨日照常出票、note「涨日·红盘X%」
前缀分轨）。本器不退役——四桶裁决照常独立攒样本：①涨日桶与 #17 涨日票从此
高度重叠（相关性进一步升高），解读须合并视角；②深跌/浅跌拦区桶仍只有本器
在攒（#17 假摔门照拦），它们回答「深跌门/假摔门该不该重画」；③浅跌假摔桶
= #17 开门区同票双记，是两器口径一致性的对照锚。
"""
from __future__ import annotations

import logging
from contextlib import closing
from datetime import datetime, timedelta

import tushare_client as tc
from db import get_conn
from board_strongest_screener import (
    BENCHMARK,
    DIP_DEEP_PCT,
    MAX_DAILY_PICKS,
    PCT_WINDOW_DAYS,
    _discover_boards,
    compute_pct5,
    dip_quality_rule,
    select_board_strongest,
)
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

SCREENER_NAME = "头牌·无门实验"
# 与 #17 同口径 T+2（T+1 开盘买入持有 2 日，沪深300 超额，一字开盘弃不计战绩）
HOLD_DAYS = 2
TARGET_PCT = 10.0

BUCKET_UP = "无门·涨"
BUCKET_DEEP = "无门·深跌"
BUCKET_SHALLOW_OK = "无门·浅跌假摔"
BUCKET_SHALLOW_BLOCKED = "无门·浅跌拦区"


# ---------------- 纯规则（单测入口） ----------------

def classify_day_bucket(
    index_pct: float,
    prev_index_pct: float,
    red_pct: float,
    limit_pool: int,
) -> dict:
    """四桶互斥完备判定。桶只标注不拦截——无门实验器唯一的门是数据完整性。"""
    if index_pct >= 0:
        return {"bucket": BUCKET_UP, "kind": "涨",
                "reason": f"沪深300 {index_pct:+.2f}% 收涨（#17 收跌门拦区）"}
    if index_pct <= DIP_DEEP_PCT:
        return {"bucket": BUCKET_DEEP, "kind": "深跌",
                "reason": f"沪深300 {index_pct:+.2f}%≤{DIP_DEEP_PCT}%（#17 假摔门拦区）"}
    dip = dip_quality_rule(index_pct, prev_index_pct, red_pct, limit_pool)
    bucket = BUCKET_SHALLOW_OK if dip.get("ok") else BUCKET_SHALLOW_BLOCKED
    return {"bucket": bucket, "kind": dip.get("kind"), "dip": dip,
            "reason": dip.get("reason")}


def build_open_note(
    bucket: str, red_pct: float, limit_pool: int, board: str,
    pct5: float, pct_today: float, amount_yi: float, rank: int,
    open_reception: int | None = None,
    intraday_rally_pct: float | None = None,
) -> str:
    """桶标签必须在最前（统计按前缀过滤）；特征值随后供组内再分析。

    open_reception（2026-09-27 负反馈日审查）：开盘承接宽度=首桶（9:35）封板
    家数，None=无快照档（标注「承接无档」不参与承接分桶）。落特征段尾——弱宽
    日战绩分化的判别变量（9/17 开盘19家+2.36 vs 9/9 开盘8家-2.13），攒样本
    预注册：首桶≥15 且收盘宽≥30=承接放行档，n≥30 再议进正式门。
    intraday_rally_pct（2026-09-27 缩量冲高回落验证）：日内上攻幅度=(high-open)/
    open。亏损日共同体征=冲高<0.3%（上攻意愿缺失：9/7-9/9 与 9/23-9/24），与
    赚钱的真冲高回落日（≥0.5%）分界——预注册：冲高<0.3% 档 n≥30 后再议
    第四维门。老档缺 open/high 标「冲高无档」。
    """
    reception = (
        f"承接{open_reception}家" if open_reception is not None else "承接无档"
    )
    rally = (
        f"冲高{intraday_rally_pct:+.1f}%" if intraday_rally_pct is not None else "冲高无档"
    )
    return (
        f"{bucket}|红盘{red_pct:.0f}%·涨停{limit_pool}家|{board}·5日+{pct5:.0f}%·"
        f"今日{pct_today:+.1f}%·额{amount_yi:.1f}亿·板块内第{rank}名·{reception}·{rally}·"
        f"无门实验票非买入指令·一字开盘弃(买不进)"
    )


# ---------------- 扫描 ----------------

def scan_board_strongest_open(td_iso: str) -> dict:
    """无门扫描：桶标注 + #17 三步选法，任何交易日都出票。td_iso=信号日（ISO）。

    指数日线未发布时抛 ScanDataUnavailable 而非返回空结果（与 #17 F4 同款理由）：
    正常空返回会被调度链记账为当日已完成，且 replace_today_picks 无条件先删后插。
    真实零出票（无概念聚集线）仍正常返回空 results。
    """
    td = td_iso.replace("-", "")

    # 指数 OHLC 一起拉：除当日涨跌外取日内上攻幅度（9/27 缩量冲高回落验证：
    # 亏损三连 9/7-9/9 与 9/23-9/24 的共同体征=日内冲高<0.3%（上攻意愿缺失），
    # 与赚钱的真冲高回落日（9/4/9/17 冲高≥0.5%+承接≥15）分界清晰——标注攒样本）
    idx = tc.pro.index_daily(
        ts_code=BENCHMARK, trade_date=td, fields="open,high,pct_chg",
    )
    if idx is None or idx.empty:
        raise ScanDataUnavailable(
            f"指数日线未发布（{BENCHMARK} {td_iso}），桶标注缺当日涨跌——"
            "本轮不落库不记账，下轮自动重试"
        )
    index_pct = float(idx["pct_chg"].iloc[0])
    try:
        _o = float(idx["open"].iloc[0]); _h = float(idx["high"].iloc[0])
        intraday_rally_pct = round((_h - _o) / _o * 100, 2) if _o else None
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        intraday_rally_pct = None  # 老档缺 open/high 列：标注「冲高无档」不参与分桶

    today = tc.pro.daily(
        trade_date=td, fields="ts_code,trade_date,close,pct_chg,amount",
    )
    require_market_frame(
        today, "头牌无门全市场日线", positive=("close",), nonnegative=("amount",), date=td,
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
    # 昨日指数：浅跌桶判定（dip_quality_rule 连跌条件）的必要输入——取不到时
    # 抛错重试，缺省 0.0 会让退潮条件静默失效，等价于桶标注失真（#17 同款语义）
    try:
        start = (datetime.strptime(td, "%Y%m%d") - timedelta(days=10)).strftime("%Y%m%d")
        hist = tc.pro.index_daily(ts_code=BENCHMARK, start_date=start, end_date=td)
    except Exception:
        logger.exception("board_strongest_open_prev_index_failed date=%s", td_iso)
        raise ScanDataUnavailable(
            f"沪深300历史指数拉取失败（{td_iso}）——连跌特征缺昨值，本轮不落库不记账"
        )
    if hist is None or len(hist) < 2:
        raise ScanDataUnavailable(
            f"沪深300历史指数不足2根（{td_iso}）——连跌特征缺昨值，本轮不落库不记账"
        )
    hist = hist.sort_values("trade_date")
    prev_index_pct = float(hist["pct_chg"].iloc[-2])

    day = classify_day_bucket(index_pct, prev_index_pct, red_pct, len(limit_set))

    # 开盘承接宽度（2026-09-27 审查）：桶快照首桶 up 计数。取不到不抛错——
    # 承接是增益标注非数据完整性门（快照自 8/17 起才落库，更早日期无档是
    # 已知常态；当日扫描时快照由页面轮询落库，盘后扫描通常已有）
    try:
        import limit_pool_snapshots
        reception = limit_pool_snapshots.open_reception_width(td_iso, "up")
    except Exception:
        logger.exception("board_strongest_open_reception_failed date=%s", td_iso)
        reception = None

    boards = _discover_boards(limit_set, names, td_iso)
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
    results = []
    for p in picked:
        sym = p["symbol"]
        amount_yi = round(p["amount"] / 1e5, 1)  # 千元 → 亿元（1亿=1e5千元）
        results.append({
            "code": sym, "name": names.get(sym, ""), "board": p["board"],
            "limit_count": p["limit_count"], "rank": p["rank"],
            "pct5": p["pct5"], "pct_today": p["pct_today"],
            "amount_yi": amount_yi, "close": round(bars[sym]["close"], 2),
            "note": build_open_note(
                day["bucket"], red_pct, len(limit_set), p["board"],
                p["pct5"], p["pct_today"], amount_yi, p["rank"],
                open_reception=reception,
                intraday_rally_pct=intraday_rally_pct,
            ),
        })
    return {
        "date": td_iso, "gate": index_pct, "bucket": day["bucket"],
        "bucket_detail": day,
        "red_pct": round(red_pct, 1), "limit_pool": len(limit_set),
        "funnel": {
            "limit_ups": len(limit_set), "boards": [
                {"board": b["board"], "limits": b["limit_count"]} for b in boards
            ],
            "matched": len(results),
        },
        "results": results,
    }


# ---------------- 入库 ----------------

SCREENER_DESC = ("#17头牌三步选法的无门实验分支(9/21拍板B)：拆收跌门+假摔门天天出票，"
                 "桶标注攒样本给#17重画门。四桶(互斥完备)=涨(300≥0)/深跌(≤-0.9%)/"
                 "浅跌假摔(-0.9~0且假摔门放行)/浅跌拦区(浅跌但宽度塌·退潮)；桶标签落"
                 "note前缀+红盘占比·涨停家数特征值。选法同#17(涨停聚集≥3概念线前4条→"
                 "线内5日涨幅前5∩今日红盘∩成交额前2)。预注册判据：四桶分头T+2口径"
                 "n≥30裁决——胜率≥50%且均超额≥+0.5%=开门(给#17放行该桶)；胜率<45%"
                 "或均超额≤0=维持拦截；灰区攒到n≥60复审。本器=战绩采集器非买入指令，"
                 "永不因战绩归档，四桶全裁决完才考虑退役；涨日桶与#12等动量器天然重叠"
                 "属设计内(桶级裁决只回答#17的门该开多大)。7-9月拆门复测先验=深跌"
                 "78票-1.93%/45%·浅跌+0.54%/49%(logs/deep_day_test_20260921.py)。"
                 "承接标注(9/27负反馈日审查)：note特征段带开盘承接宽(首桶9:35封板家数,"
                 "快照8/17前无档标承接无档)——弱宽日分化判别变量(9/17开盘19家日均+2.36"
                 "vs 9/9开盘8家-2.13)；预注册承接档=首桶≥15且收盘宽≥30,n≥30再议进"
                 "正式情绪门(标注不拦截,统计分轨纪律)。")


def _ensure_screener() -> int:
    return ensure_screener(
        SCREENER_NAME, SCREENER_DESC,
        hold_days=HOLD_DAYS, target_pct=TARGET_PCT,
        benchmark=BENCHMARK, sort_order=14,
    )


def sync_board_strongest_open_today(trade_date_compact: str | None = None) -> dict:
    """主入口：无门扫描入库+触发前向评估（涨日/深跌日照常出票，桶标注进 note）。"""
    td = trade_date_compact or tc.resolve_trade_date(None, force=True)
    td_iso = compact_to_iso(td)
    # ensure 先于扫描（家族同款 6ef64f1）：scan 抛异常时 desc/参数仍刷新
    sid = _ensure_screener()
    scan = scan_board_strongest_open(td_iso)
    picks = scan["results"][:MAX_DAILY_PICKS]

    with closing(get_conn()) as conn:
        replace_today_picks(
            sid, td_iso, picks, lambda p: (
                p["code"], p["name"], p["close"], td_iso, p["note"],
                p["board"], "无门实验",
            ),
            conn,
        )
        evaluate_in_progress(sid, HOLD_DAYS, td_iso, BENCHMARK, conn, "board_strongest_open")
        total = count_picks(sid, conn)

    logger.info(
        "board_strongest_open_synced date=%s gate=%s bucket=%s added=%s total=%s funnel=%s",
        td_iso, scan.get("gate"), scan.get("bucket"), len(picks), total, scan.get("funnel"),
    )
    return {
        "date": td_iso,
        "screener_id": sid,
        "gate": scan.get("gate"),
        "bucket": scan.get("bucket"),
        "bucket_detail": scan.get("bucket_detail"),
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


if __name__ == "__main__":
    import json as _json
    import sys

    date = sys.argv[1] if len(sys.argv) > 1 else None
    result = sync_board_strongest_open_today(date)
    print(_json.dumps(result, ensure_ascii=False, indent=2))
