"""信号日行情档 × 选股器档位战绩（读取时现算，2026-09-16 拍板③/B）。

行情档 = 信号日沪深300 涨跌幅四档：大跌≤-1% / 弱势(-1,0] / 震荡(0,+1) / 普涨≥+1%，
与 logs/screener_family_regime_verdict_20260916.py 审计同口径。
战绩 = 现行代样本（settled、剔一字、剔「旧规·」「影子·」前缀）。

设计约束：
- 读取时现算、不落库：战绩随结算每日更新，落快照反而会过时。
- 基准缺失只标「未知」，绝不借邻日价格推档（对齐 screener-scan-integrity spec）。
- n<30 一律明示「样本不足」——标注是信息层，不做拦截（防过拟合红线）。
"""
from __future__ import annotations

import logging
import math
import time
from contextlib import closing

logger = logging.getLogger(__name__)

BENCHMARK = "000300.SH"
BENCH_START = "20260701"

SAMPLE_FLOOR = 30  # 预注册纪律线；低于它只给数字+明示样本不足

_bench_cache: dict[str, float] = {}
_bench_cache_at: float = 0.0
_BENCH_TTL_SECONDS = 3600.0


def regime_of_pct(pct: float | None) -> str | None:
    """纯函数：沪深300 日涨跌幅 → 行情档名（与 9/16 审计脚本同切法）。

    大跌≤-1% / 弱势(-1,0] / 震荡(0,+1) / 普涨≥+1%。None=基准缺失。
    """
    if pct is None or not math.isfinite(pct):
        return None
    if pct <= -1.0:
        return "大跌"
    if pct <= 0.0:
        return "弱势"
    if pct < 1.0:
        return "震荡"
    return "普涨"


def _median(values: list[float]) -> float:
    ys = sorted(values)
    n = len(ys)
    return ys[(n - 1) // 2] if n % 2 else (ys[n // 2 - 1] + ys[n // 2]) / 2


def _load_bench(force: bool = False) -> dict[str, float]:
    """{ISO日期: 沪深300涨跌幅}，TTL 缓存；失败返回旧缓存或空（档位标未知）。

    P1（2026-10-10 审查）：tushare 指数日线常拖到 16-17 点发布，判词链
    15:54 跑 #17 时当日行缺失 → bench_missing fail-closed 拦截，10-08/09
    连续两天漏批（同链判词自身走备源先行证明备源 15:54 已可用）。修法：
    tushare 缺当日行时取 fetch_index_daily_backup_bar 补当日
    pct_chg=close/前收-1（前收从 tushare 序列的最后一根 close 取，需要
    close 字段）；缓存时间戳只在当日行就位时刷新——缺档窗口不锁 TTL，
    下轮调用可重查（链式重试自愈路径）。
    """
    global _bench_cache, _bench_cache_at
    now = time.monotonic()
    if not force and _bench_cache and now - _bench_cache_at < _BENCH_TTL_SECONDS:
        return _bench_cache
    try:
        import tushare_client as tc
        from datetime import datetime as _dt
        from zoneinfo import ZoneInfo as _ZI

        end = _dt.now(_ZI("Asia/Shanghai")).strftime("%Y%m%d")
        df = tc.pro.index_daily(
            ts_code=BENCHMARK, start_date=BENCH_START, end_date=end,
            fields="trade_date,close,pct_chg",
        )
        fresh: dict[str, float] = {}
        last_close: float | None = None
        for r in df.itertuples():
            iso = f"{str(r.trade_date)[:4]}-{str(r.trade_date)[4:6]}-{str(r.trade_date)[6:8]}"
            pct = getattr(r, "pct_chg", None)
            close = getattr(r, "close", None)
            if pct is None or close is None:
                continue
            try:
                fresh[iso] = float(pct)
                last_close = float(close)
            except (TypeError, ValueError):
                continue
        # 当日行缺失（tushare 未发布）→ 备源补一根（复用判词链备源，
        # 东财 push2his/腾讯双源跨厂冗余），pct 用 close/前收推算。
        # 「当日」锚定最新交易日（resolve_trade_date）而非自然日——周末
        # 调用时自然日不是交易日，备源也拿不到 bar，白打一次外部请求。
        try:
            latest_td = tc.resolve_trade_date(None)
        except Exception:
            latest_td = end
        today_iso = f"{latest_td[:4]}-{latest_td[4:6]}-{latest_td[6:8]}"
        if today_iso not in fresh and last_close:
            bar = tc.fetch_index_daily_backup_bar(BENCHMARK, latest_td)
            if bar and bar.get("close"):
                try:
                    fresh[today_iso] = round(
                        (float(bar["close"]) / last_close - 1) * 100, 4
                    )
                except (TypeError, ValueError, ZeroDivisionError):
                    pass
        if fresh:
            _bench_cache = fresh
            # 缓存时间戳的语义是「当日行已就位」：缺当日（备源也没有）时
            # 不刷新，让下一轮调用（链式重试）重新查——否则缺档被 TTL
            # 锁死一小时，重试全吃空缓存
            if today_iso in fresh:
                _bench_cache_at = now
    except Exception:
        logger.exception("regime_bench_load_failed")
    return _bench_cache


def regime_of_date(pick_date_iso: str) -> tuple[str | None, float | None]:
    """(行情档, 基准涨跌幅)。基准缺失=(None, None)，不借邻日。"""
    pct = _load_bench().get(str(pick_date_iso or ""))
    return regime_of_pct(pct), pct


def screener_regime_stats(conn, screener_id: int) -> dict[str, dict]:
    """该器现行代样本按信号日行情档分组：{档: {n, win, avg, med}}（超额终局口径）。

    样本资格单源（2026-10-17 Phase 1-C）：settled+剔旧规/影子/一字收敛到
    screener_metrics.in_scope，SQL 只取数不再携资格条件。
    """
    from screener_metrics import in_scope

    bench = _load_bench()
    rows = conn.execute(
        """SELECT pick_date, end_excess_pct, settled, unbuyable, note
           FROM screener_picks WHERE screener_id=?""",
        (screener_id,),
    ).fetchall()
    buckets: dict[str, list[float]] = {}
    for row in rows:
        if not in_scope(row):
            continue
        value = row["end_excess_pct"]
        if value is None:
            continue
        tag = regime_of_pct(bench.get(str(row["pick_date"])))
        if tag is None:
            continue
        buckets.setdefault(tag, []).append(float(value))
    return {
        tag: {
            "n": len(xs),
            "win": round(sum(1 for x in xs if x > 0) / len(xs) * 100, 0),
            "avg": round(sum(xs) / len(xs), 2),
            "med": round(_median(xs), 2),
        }
        for tag, xs in buckets.items()
    }


def _badge(tag: str, stat: dict | None) -> str:
    stat = stat or {"n": 0}
    n = int(stat.get("n") or 0)
    if n == 0:
        return f"{tag}档·本器此档零样本（勿外推）"
    if n < SAMPLE_FLOOR:
        return f"{tag}档·本器此档 {n} 只胜{stat['win']:.0f}%·样本不足，勿据此弃票"
    return f"{tag}档·本器此档 {n} 只胜{stat['win']:.0f}%·均{stat['avg']:+.2f}%"


def annotate_dates(conn, screener_id: int, dates: list[str]) -> dict[str, dict]:
    """多日期批量标注：一次该器战绩查询 + 逐日档位，供 picks 列表注入。"""
    stats = screener_regime_stats(conn, screener_id)
    out: dict[str, dict] = {}
    for date_iso in {str(d) for d in dates if d}:
        tag, pct = regime_of_date(date_iso)
        if tag is None:
            out[date_iso] = {"regime": None, "bench_pct": None, "n": 0, "win": None,
                             "avg": None, "med": None, "badge": "行情档未知（基准缺失）"}
            continue
        stat = stats.get(tag)
        out[date_iso] = {
            "regime": tag, "bench_pct": pct,
            "n": int((stat or {}).get("n") or 0),
            "win": (stat or {}).get("win"), "avg": (stat or {}).get("avg"),
            "med": (stat or {}).get("med"),
            "badge": _badge(tag, stat),
        }
    return out


def annotate_batch(conn, screener_id: int, pick_date_iso: str) -> dict:
    """单批次标注（annotate_dates 的单日便捷口径）。"""
    return annotate_dates(conn, screener_id, [pick_date_iso]).get(
        str(pick_date_iso),
        {"regime": None, "bench_pct": None, "n": 0, "win": None,
         "avg": None, "med": None, "badge": "行情档未知（基准缺失）"},
    )


def family_exit_discipline(conn) -> dict:
    """① 退出纪律文案：口径=信号T→T+1开盘买入→最早T+2可卖（A股T+1
    制度），T+1收盘仅浮盈观察、不要求买入当日卖出。第2日边际（终局超额
    −首日超额）按器现算：全家普遍为负（9/16 审计横切）——默认最早可卖
    日兑现离场；边际为正且 n 足的器列为可持过最早可卖日的例外。
    """
    rows = conn.execute(
        """SELECT s.id, s.name, s.archived,
                  p.next_day_excess_pct AS nd, p.end_excess_pct AS ed
           FROM screener_picks p JOIN screeners s ON s.id=p.screener_id
           WHERE p.settled=1 AND (p.unbuyable=0 OR p.unbuyable IS NULL)
             AND p.note NOT LIKE '旧规·%' AND p.note NOT LIKE '影子·%'
             AND p.next_day_excess_pct IS NOT NULL AND p.end_excess_pct IS NOT NULL"""
    ).fetchall()
    per: dict[int, dict] = {}
    for row in rows:
        entry = per.setdefault(int(row["id"]), {
            "id": int(row["id"]), "name": str(row["name"]),
            "archived": bool(row["archived"]), "n": 0, "sum": 0.0,
        })
        entry["n"] += 1
        entry["sum"] += float(row["ed"]) - float(row["nd"])
    exceptions = [
        {"id": e["id"], "name": e["name"], "n": e["n"], "day2_margin": round(e["sum"] / e["n"], 2)}
        for e in per.values()
        if not e["archived"] and e["n"] >= 10 and e["sum"] / e["n"] > 0
    ]
    exceptions.sort(key=lambda x: -x["day2_margin"])
    if exceptions:
        ex_text = "；例外可持过最早可卖日：" + "、".join(
            f"{e['name']}({e['day2_margin']:+.2f})" for e in exceptions[:3]
        )
    else:
        ex_text = ""
    return {
        "text": (
            "口径：信号T→T+1开盘买入→最早T+2可卖（A股T+1制度，T+1收盘仅浮盈"
            "观察，不要求买入当日卖出）。默认最早可卖日兑现离场、不恋战——全家"
            "第2日边际普遍为负(2026-09-16审计)" + ex_text
        ),
        "exceptions": exceptions,
        "rule_note": (
            "第2日边际=终局超额−首日(T+1)超额，按现行代结算样本现算；例外门槛 n≥10 且边际>0。"
            "最早可卖日为制度口径，非推荐退出时点、不保证成交"
        ),
    }


if __name__ == "__main__":
    with closing(__import__("db").get_conn()) as c:
        import json as _json

        print(_json.dumps(family_exit_discipline(c), ensure_ascii=False, indent=1))
