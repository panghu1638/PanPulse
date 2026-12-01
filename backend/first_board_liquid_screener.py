"""一进二·换手首板选股器：充分换手的盘中首板（与 #18 冷门臂双流派对照）。

口径来源（2026-09-06 淘股吧年赛头部选手方法论）：
- 小七哥/来无影(+287%)：「充分换手的板安全，秒板/一字回封/加速途中随时反杀」
  「一进二的还稍微稳一点，或者等筹码结构有充分换手的，上板才安全」——
  换手充分的涨停=筹码在当日充分交换，次日抛压结构健康；
- 对照设计：#18 连板梯队的首板臂选「冷门启动」（首封≤10:30 早盘板 /
  市值≤80亿 / 换手≤15%），本器反向选「充分换手」（首封>10:30 盘中板 /
  换手 5%~15% 中枢），同一情绪门控、同一评估口径，同批入库双臂对照——
  冷门启动 vs 充分换手谁优，数据裁决（#11 aa180a9 对照实验同款设计，
  不赌哪套对）。首封下限 2026-09-08 从 10:00 抬到 10:30：原下限与 #18 的
  ≤10:30 存在 (10:00,10:30] 重叠带（换手 5~15% 票两臂同选，9/4 统一股份
  1 例），双臂互斥对照才干净——10:30 整点归 #18，10:30 之后归本臂。

规则（纯规则见 select_liquid_first_boards，单测入口）：
- 情绪门控与 #18 同口径共享：涨停≥40家 或 最高板≥4；
- 候选只做首板（streak=1）且：首封时间 >10:30（盘中充分换手非秒板/早盘板，
  一字自然排除）；开板 ≤2 次（多次炸板=分歧）；换手率 5%~15%
  （下限保证筹码确实换过手，上限防爆量出货——与 #18 冷门臂的 ≤15%
  上限一致，差异在下限与封板时点）；同题材聚集 ≥2 家（孤板一日游）；
- 剔 ST/退、科创板、北交所；创业板 20cm 整板不选（与 #18 同口径，
  保两臂可比）；一字开盘弃铁律同家族。
评估：T+1 开盘买入，次日收盘卖出（T+1 口径，2026-10-24 拍板）；一字开盘=void
不计战绩（平台级口径）。
预注册判据：双臂各自 n≥30 后对比胜率/超额——本臂胜率≥冷门臂且绝对
超额≥+1% 才考虑转正，否则保留观察或合并回 #18。
"""
from __future__ import annotations

import logging
from contextlib import closing

import tushare_client as tc
from db import get_conn
from limit_ladder_screener import _cluster_counts, _theme_of
from limit_pool_details import load_pool, sync_archive_day
from screener_base import (
    ScanDataUnavailable,
    GATE_MIN_POOL,
    GATE_MIN_TOP_STREAK,
    compact_to_iso,
    count_picks,
    ensure_screener,
    evaluate_in_progress,
    is_stock_excluded,
    replace_today_picks,
    sentiment_gate_rule,
)

logger = logging.getLogger(__name__)

SCREENER_NAME = "一进二·换手首板"
HOLD_DAYS = 1  # 2026-10-24 拍板：T+1 收盘卖出，历史由回填脚本重算终局字段。
TARGET_PCT = 10.0
BENCHMARK = "000300.SH"
MAX_DAILY_PICKS = 8
MIN_FIRST_TIME = "10:30"   # 首封晚于10:30=盘中充分换手；2026-09-08 从 10:00 抬到
                           # 10:30 切净与 #18 冷门臂 ≤10:30 的重叠带，保双臂互斥
MAX_OPEN_COUNT = 2         # 开板≤2次（多次炸板=分歧）
TURNOVER_LO = 5.0          # 换手下限：筹码确实换过手
TURNOVER_HI = 15.0         # 换手上限：防爆量出货（与#18冷门臂上限一致）
MIN_THEME_CLUSTER = 2      # 同题材聚集≥2家


def select_liquid_first_boards(pool: list[dict],
                               max_picks: int = MAX_DAILY_PICKS) -> dict:
    """pool=当日 up 池 payload 列表。返回 {gate, picks}（纯函数，单测入口）。

    gate 与 #18 同口径（sentiment_gate_rule）；picks=充分换手首板对照臂。
    """
    if not pool:
        return {"gate": {"pool_size": 0, "top_streak": 0, "ok": False,
                         "reason": "涨停池为空"},
                "picks": []}
    top_streak = max(int(s.get("streak") or 1) for s in pool)
    pool_size = len(pool)
    gate_ok = sentiment_gate_rule(pool_size, top_streak,
                                  min_pool=GATE_MIN_POOL,
                                  min_top_streak=GATE_MIN_TOP_STREAK)
    gate = {"pool_size": pool_size, "top_streak": top_streak, "ok": gate_ok,
            "reason": "" if gate_ok else
            f"冰点/退潮：涨停{pool_size}<40家且最高{top_streak}板<4，不出票"}

    clusters = _cluster_counts(pool)
    picks = []
    if gate_ok:
        for s in pool:
            symbol = str(s.get("symbol") or "")
            name = str(s.get("name") or "")
            if is_stock_excluded(symbol, name):
                continue
            if symbol.startswith("30"):  # 创业板20cm整板不选（与#18同口径保两臂可比）
                continue
            if int(s.get("streak") or 1) != 1:
                continue
            first_time = str(s.get("first_limit_time") or "")
            if not first_time or first_time <= MIN_FIRST_TIME:
                continue  # ≤10:30 早盘板=未充分换手，属#18冷门臂领地（含一字/秒板）
            opens = int(s.get("open_count") or 0)
            turnover = float(s.get("turnover_pct") or 0)
            if opens > MAX_OPEN_COUNT:
                continue
            if not (TURNOVER_LO <= turnover <= TURNOVER_HI):
                continue
            theme = _theme_of(s)
            cluster = clusters.get(theme, 0)
            if cluster < MIN_THEME_CLUSTER:
                continue
            float_mv = float(s.get("float_mv_yi") or 0)
            seal_ratio = (float(s.get("sealed_amount_yi") or 0) / float_mv
                          if float_mv else 0)
            picks.append({
                "symbol": symbol, "name": name, "theme": theme,
                "cluster": cluster, "turnover": round(turnover, 1),
                "open_count": opens, "first_time": first_time,
                "float_mv": round(float_mv, 1), "seal_ratio": round(seal_ratio, 3),
                "amount_yi": round(float(s.get("amount_yi") or 0), 1),
                "price": s.get("price"),
            })
        picks.sort(key=lambda p: (-p["cluster"], -p["seal_ratio"]))
        picks = picks[:max_picks]
    return {"gate": gate, "picks": picks}


# ---------------- 扫描 + 入库 ----------------

def _load_up_pool(td_iso: str) -> list[dict]:
    pool = load_pool(td_iso, "up")
    if pool is not None:
        return pool
    logger.info("first_board_liquid_archive_missing date=%s，补拉东财池", td_iso)
    sync_archive_day(td_iso.replace("-", ""))
    pool = load_pool(td_iso, "up")
    if pool is None:
        raise ScanDataUnavailable(f"涨停池缺失：{td_iso}")
    return pool


def scan_first_board_liquid(td_iso: str) -> dict:
    """读当日涨停池终态，跑充分换手首板对照臂。"""
    return select_liquid_first_boards(_load_up_pool(td_iso))


def _prev_amount_map(prev_iso: str) -> dict[str, float]:
    """昨日全市场成交额（元）映射：10-17 量能倍数标注用（空空龙国庆标准
    1.5~3倍=健康区间：<1.5 存量对倒，>3 爆量分歧次日承接难）。"""
    try:
        frame = tc._cache_get(f"stock-daily-frame:{prev_iso.replace('-', '')}")
        if frame is None:
            frame = tc.pro.daily(
                trade_date=prev_iso.replace("-", ""),
                fields="ts_code,trade_date,close,pct_chg,amount",
            )
            if frame is None or len(frame) == 0:
                return {}
            tc._cache_set(f"stock-daily-frame:{prev_iso.replace('-', '')}", frame)
        out = {}
        for row in frame.itertuples(index=False):
            out[str(row.ts_code)] = float(row.amount) * 1000.0  # 千元→元
        return out
    except Exception:
        logger.warning("量能倍数昨日成交额获取失败", exc_info=True)
        return {}


SCREENER_DESC = (
    "首板充分换手·对照观察臂(9/6淘股吧小七哥实证:'充分换手的板安全,秒板/一字回封"
    "/加速途中随时反杀')：首板+首封>10:30(盘中充分换手;9/8从10:00抬界,切净与#18"
    "≤10:30的重叠带保双臂互斥)+开板≤2+换手5%~15%"
    "(下限保证换过手,上限防爆量)+同题材聚集≥2家；与#18首板冷门臂(首封≤10:30/"
    "市值≤80亿/换手≤15%)双流派对照,同批入库数据裁决谁优(#11对照实验同款设计,"
    "不赌哪套对)；剔创业板20cm保两臂可比；一字开盘弃不计战绩；情绪门控与#18"
    "同口径(涨停≥40家或最高板≥4)；次日收盘卖出沪深300超额(T+1口径,2026-10-24)；预注册:双臂各n≥30后对比,"
    "本臂胜率≥冷门臂且绝对超额≥+1%才考虑转正"
)


def _ensure_screener() -> int:
    return ensure_screener(
        SCREENER_NAME, SCREENER_DESC,
        hold_days=HOLD_DAYS, target_pct=TARGET_PCT, benchmark=BENCHMARK, sort_order=16,
    )


def sync_first_board_liquid_today(trade_date_compact: str | None = None) -> dict:
    """主入口：涨停池终态 → 充分换手首板对照臂入库 + 前向评估。"""
    td = trade_date_compact or tc.resolve_trade_date(None, force=True)
    td_iso = compact_to_iso(td)
    # ensure 先于扫描（6ef64f1 家族同款）：scan 抛异常时 desc/参数仍刷新
    sid = _ensure_screener()
    scan = scan_first_board_liquid(td_iso)
    picks = scan["picks"]
    # 10-17 增强标注：量能倍数=今日成交/昨日成交（空空龙国庆标准 1.5~3倍健康）
    dates = tc._get_recent_trade_dates(td, 2)
    prev_amounts = (_prev_amount_map(compact_to_iso(dates[0]))
                    if len(dates) >= 2 else {})

    def _amount_note(p: dict) -> str:
        ts = (f"{p['symbol']}.SH" if p["symbol"].startswith("6")
              else f"{p['symbol']}.SZ")
        prev = prev_amounts.get(ts)
        today = float(p.get("amount_yi") or 0) * 1e8
        if not prev or not today:
            return "量倍--"
        ratio = today / prev
        tag = "量倍健康" if 1.5 <= ratio <= 3 else ("量倍低" if ratio < 1.5 else "量倍爆")
        return f"量倍{ratio:.1f}({tag[2:]})"

    with closing(get_conn()) as conn:
        replace_today_picks(
            sid, td_iso, picks,
            lambda p: (
                p["symbol"], p["name"], p["price"], td_iso,
                (f"{p['theme']}聚集{p['cluster']}家·{p['first_time']}封·"
                 f"换手{p['turnover']}%·开板{p['open_count']}次·"
                 f"{_amount_note(p)}·市值{p['float_mv']}亿·一字开盘弃"),
                p["theme"], "换手首板·对照臂",
            ),
            conn,
        )
        evaluate_in_progress(sid, HOLD_DAYS, td_iso, BENCHMARK, conn, "first_board_liquid")
        total = count_picks(sid, conn)

    logger.info("first_board_liquid_synced date=%s gate=%s added=%s total=%s",
                td_iso, scan["gate"], len(picks), total)
    return {
        "date": td_iso, "screener_id": sid, "gate": scan["gate"],
        "added": len(picks), "total": total,
        "new_picks": [
            {"symbol": p["symbol"], "name": p["name"], "streak": 1,
             "theme": p["theme"], "cluster": p["cluster"],
             "turnover": p["turnover"], "float_mv": p["float_mv"],
             "entry_close": p["price"]}
            for p in picks
        ],
    }


if __name__ == "__main__":
    import sys, json as _json
    date = sys.argv[1] if len(sys.argv) > 1 else None
    print(_json.dumps(sync_first_board_liquid_today(date), ensure_ascii=False, indent=2))
