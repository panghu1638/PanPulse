"""超跌反转选股：超跌首板 → 弱市抗跌 → 核心池确认。

三层结构（2026-09-02 审查口径修正——原"三层漏斗"表述暗示出票前收窄，实际
第2/3层是出票后的事后分诊标签，对同一笔 T+1买→T+2卖 的交易没有入场指导）：
  Layer 1  超跌首板（唯一出票层）：当日首板涨停 + 前20日跌幅 ≥15%
           （原-25%仅在深回调后有票，突破行情连续0出票；2026-08-20重标定为-15%）
           + 市值 15~1000亿 + 剔 ST/科创/北交 + 单日20只上限（底部反弹幅度优先）
  Layer 2  抗跌分诊（事后标签，满3根K线才判——2026-09-02 修复：原按自然日
           age≥3 触发，周五票周一被单根K线草率判定，秦安股份被误标放弃而
           实际到期+10.8%）：T+1~T+3 最低收盘 ≥ 首板收盘×97%（容错3%）=
           确认·抗跌持有，破位= 放弃·抗跌失败
  Layer 3  核心池分诊（罕见）：抗跌且 3日反弹 ≥15%——妖股级别信号，
           历史 0 触发属正常；战绩统计全量结算、不分诊。

数据源：东财涨停池(push2ex)取首板 + tushare 前复权日线（tc.get_kline，
与评估机同口径；2026-09-02 替换 thsdk 不复权K线——除权跳变会伪造超跌）。
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from datetime import datetime
from zoneinfo import ZoneInfo

from db import get_conn
import emhttp
import tushare_client as tc
from screener_base import (
    ScanDataUnavailable,
    compact_to_iso,
    count_picks,
    ensure_screener,
    evaluate_in_progress,
    is_stock_excluded,
    replace_today_picks,
)

logger = logging.getLogger(__name__)

# ---- 参数 ----
SCREENER_NAME = "点火·超跌首板"
# 前20日跌幅门槛。-25%只在深回调行情有票（8/11-8/19突破行情连续0出票，最深仅-22%），
# 2026-08-20 用 8/4~8/20 窗口回测重标定：-15%共131样本 T+3胜率82% 均+10.2%（-25%为91%/+13.4%但样本枯竭），
# 注意该窗口是V型反弹，数字偏乐观上界。
DECLINE_THRESHOLD = -15.0
LOOKBACK_DAYS = 30            # K线回看天数
RESIST_WINDOW = 3             # 抗跌检查窗口（T+1~T+3）
MIN_BOUNCE_FOR_CORE = 15.0    # 核心池门槛：首板后已反弹 >15%
MAX_CIRC_MV = 1000            # 流通市值上限（亿），排除巨型股
MIN_CIRC_MV = 15              # 流通市值下限（亿），排除微盘妖股
# 持有期2天：2026-09-06 全部选股器 T+3→T+2（用户拍板：短线时效）；
# 已结算历史按 T+3 口径保留（证据链），不回改。
# （8/20 统一3天时的依据：131样本 T+3胜率82%均+10.2%；RESIST_WINDOW 抗跌分诊
# 窗口独立为3天不变）。
HOLD_DAYS = 2
# 达标线 10%（2026-09-02 修正：原 20% 在持3天口径下十只全结算零达标、最好
# 一只 +12.8% 也够不着，恒为0失去信息量；回测均值 +10.2% 还是乐观上界——
# 与持3天的 #11/#13 对齐到 10%）
TARGET_PCT = 10.0
MAX_DAILY_PICKS = 20  # 单日上限：防止漏斗放开后淹掉跟踪列表
BENCHMARK = "000300.SH"


def rank_and_cap_picks(picks: list[dict], cap: int = MAX_DAILY_PICKS) -> list[dict]:
    """按强度排序截断：底部反弹幅度优先，其次量比。"""
    ranked = sorted(
        picks,
        key=lambda p: (p["bounce_from_low"], p["vol_ratio"]),
        reverse=True,
    )
    return ranked[:cap]
THREAD_WORKERS = 5
REQUEST_TIMEOUT = 8

# ---------------- 数据源 ----------------

def _fetch_zt_pool(date_compact: str) -> list[dict]:
    """东财涨停股池（push2ex），返回原始字段列表。"""
    payload = emhttp.get_json(
        "https://push2ex.eastmoney.com/getTopicZTPool",
        params={
            "ut": "7eea3edcaed734bea9cbfc24409ed989",
            "dpt": "wz.ztzt",
            "Pageindex": "0",
            "pagesize": "10000",
            "sort": "fbt:asc",
            "date": date_compact,
        },
        timeout=REQUEST_TIMEOUT,
    )
    return (payload.get("data") or {}).get("pool") or []


def _zt_pool_to_df_rows(pool: list[dict]) -> list[dict]:
    """从涨停池原始数据提取需要的字段。

    东财 push2ex 的 p 字段单位=厘（元×1000，9/7 实锤百合花 p=58040=58.04元），
    除以 1000 转元——与 tushare_client._get_eastmoney_limit_pool 的 price 口径
    一致；漏除时 entry_close 以 1000 倍入库，选股跟踪页「入选 58040」直出的
    就是它（评估机要等 T+1 开盘价回写才自愈）。
    """
    out = []
    for p in pool:
        lb = p.get("lbc", 1) or 1
        out.append({
            "code": str(p.get("c", "")).zfill(6),
            "name": p.get("n", ""),
            "close": (p.get("p") or 0) / 1000,
            "amount": p.get("amount", 0),
            "circ_mv": (p.get("ltsz", 0) or 0) / 1e8,
            "total_mv": (p.get("tshare", 0) or 0) / 1e8,
            "lb_count": lb,
            "industry": p.get("hybk", ""),
            "zttj": p.get("zttj", {}),
            "fbt": p.get("fbt", ""),
            "zbc": p.get("zbc", 0),
        })
    return out


def _to_ts_code(code: str) -> str:
    """6位纯数字 -> tushare 格式 000636.SZ / 600000.SH。"""
    suffix = "SZ" if code.startswith(("0", "3")) else "SH"
    return f"{code}.{suffix}"


def _resolve_trade_date(date_compact: str | None) -> str:
    """获取交易日（compact 格式 YYYYMMDD）。"""
    if date_compact:
        return date_compact
    return tc.resolve_trade_date(None, force=True)


def _today_compact() -> str:
    return datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d")  # 保留：诊断/日志用途

# ---------------- 核心扫描 ----------------

def _compute_metrics(code: str, name: str, end_date_compact: str,
                     zt_close: float, circ_mv: float, industry: str) -> dict | None:
    """拉前复权日线并计算前20日跌幅、反弹幅度、量比等指标。

    2026-09-02 审查修复：①原 thsdk 不复权，除权跳变会伪造"超跌"（10送10
    假跌50%必过门槛）——换 tc.get_kline（qfq，与评估机同口径、带缓存）；
    ②当日无K线（停牌/数据缺）直接返回 None，不拿旧信号凑数；
    ③close 存东财池裸价供展示，指标一律用 qfq 序列计算。
    """
    try:
        bars = tc.get_kline(code, days=LOOKBACK_DAYS, date_iso=compact_to_iso(end_date_compact))
    except Exception:
        # F4（2026-09-08 外部审查）：网络/源异常≠薄数据（停牌短K线走下方
        # len<10 / idx None 正常弃）——打标记由扫描循环汇总抛错走链式重试，
        # 不许静默弃候选后以残缺结果替换当日票
        return {"kline_error": code}
    if len(bars) < 10:
        return None

    target_iso = compact_to_iso(end_date_compact)
    idx = next((i for i, k in enumerate(bars) if k["date"] == target_iso), None)
    if idx is None:
        # 当日K线未发布/停牌（2026-09-23 审查 P1-F）：打标记而非静默 None，
        # 供扫描循环区分「数据未就绪」与「薄数据」，前者整轮拒落库
        return {"no_bar": code}

    close_now = bars[idx]["close"]
    lookback_start = max(0, idx - 20)
    high_20d = max(k["high"] for k in bars[lookback_start:idx + 1])
    low_20d = min(k["low"] for k in bars[lookback_start:idx + 1])
    drop_20d = (close_now / high_20d - 1) * 100
    bounce_from_low = (close_now / low_20d - 1) * 100

    vol_start = max(0, idx - 5)
    avg_vol_5 = sum(k["vol"] for k in bars[vol_start:idx]) / max(1, idx - vol_start)
    vol_ratio = bars[idx]["vol"] / avg_vol_5 if avg_vol_5 > 0 else 0

    return {
        "code": code,
        "name": name,
        "close": round(zt_close, 2) if zt_close else round(close_now, 2),
        "circ_mv": round(circ_mv, 1),
        "industry": industry,
        "high_20d": round(high_20d, 2),
        "low_20d": round(low_20d, 2),
        "drop_20d": round(drop_20d, 1),
        "bounce_from_low": round(bounce_from_low, 1),
        "vol_ratio": round(vol_ratio, 1),
    }


def scan_oversold_rebound(date_compact: str) -> dict:
    """扫描指定日期的超跌首板，返回漏斗结果。

    Layer 1（唯一出票层）: 当日首板 + 前20日跌幅 ≥15%（DECLINE_THRESHOLD）
    + 市值过滤；Layer 2/3 的事后抗跌分诊在 sync_ 的 _review_watchlist 里做。
    """
    pool = _fetch_zt_pool(date_compact)
    rows = _zt_pool_to_df_rows(pool)
    if not rows:
        # 空池=数据缺失而非真零涨停（全市场每日必有涨停；回看窗外的历史日同样
        # 拉不到）——F4 同款分轨：静默零票会把当日清空还记完成（2026-09-10 审查）
        raise ScanDataUnavailable(
            f"东财涨停池为空（{date_compact}）——数据未就绪或超出回看窗，本轮不落库不记账"
        )

    # 用 stock_basic 统一覆盖 name/industry（和趋势确立选股器同口径）
    try:
        import tushare_client as tc
        basic = tc._get_stock_list()
        if basic is not None and not basic.empty:
            name_map = {str(r.ts_code): r for r in basic.itertuples()}
            for r in rows:
                key = _to_ts_code(r["code"])
                info = name_map.get(key)
                if info:
                    r["name"] = getattr(info, "name", "") or r["name"]
                    r["industry"] = getattr(info, "industry", "") or r["industry"]
    except Exception:
        pass


    first_boards = [r for r in rows if r["lb_count"] == 1]
    eligible = [
        r for r in first_boards
        if MIN_CIRC_MV <= r["circ_mv"] <= MAX_CIRC_MV
        and not is_stock_excluded(r["code"], r.get("name") or "")
    ]

    results = []
    metrics_all = []
    silent_drops = 0
    with ThreadPoolExecutor(max_workers=THREAD_WORKERS) as exe:
        futures = {
            exe.submit(_compute_metrics, r["code"], r["name"], date_compact,
                       r["close"], r["circ_mv"], r["industry"]): r
            for r in eligible
        }
        kline_errors: list[str] = []
        for f in as_completed(futures):
            res = f.result()
            if not res:
                silent_drops += 1
                continue
            if res.get("kline_error"):
                kline_errors.append(str(res["kline_error"]))
                continue
            if res.get("no_bar"):
                silent_drops += 1
                continue
            metrics_all.append(res)
            if res["drop_20d"] <= DECLINE_THRESHOLD:
                results.append(res)

    if kline_errors:
        # 有源异常即整轮不落库：部分成功的结果同样会先删后插覆盖当日票
        raise ScanDataUnavailable(
            f"超跌反转K线源异常 {len(kline_errors)}/{len(eligible)} 只"
            f"（如 {kline_errors[0]}），本轮不落库不记账，下轮自动重试"
        )

    if eligible and not metrics_all:
        # P1-F（2026-09-23 全板块审查）：有市值合规候选但全部因「当日K线
        # 未发布/停牌」被弃时，空结果直通 replace_today_picks 会先 DELETE
        # 当日已有票再插 0 条还记账完成。与空池防护（F4）同款分轨：
        # 数据未就绪≠真零出票，本轮拒绝落库，链式下轮重试
        raise ScanDataUnavailable(
            f"候选 {len(eligible)} 只当日K线均未就绪（{date_compact}），"
            "本轮不落库不记账，下轮自动重试"
        )

    results.sort(key=lambda x: x["drop_20d"])
    max_drop = round(min((m["drop_20d"] for m in metrics_all), default=0.0), 1)

    return {
        "date": compact_to_iso(date_compact),
        "funnel": {
            "zt_total": len(rows),
            "first_boards": len(first_boards),
            "mv_eligible": len(eligible),
            "oversold_boards": len(results),
            "max_drop": max_drop,
        },
        "oversold_boards": results,
    }


# ---------------- 抗跌回检 ----------------

def check_resistance(code: str, entry_date_iso: str, entry_close: float) -> dict:
    """检查 entry_date 后 RESIST_WINDOW 根K线的抗跌表现。

    2026-09-02 审查修复（跨周末误判）：按**K线根数**而非自然日判定——原逻辑
    age≥3 自然日就回检，周五票周一被单根K线草率判"放弃"（秦安股份实录：
    误标放弃、实际到期 +10.8%）。不满 RESIST_WINDOW 根K线一律不判。
    基准取**同一条 qfq 序列**里 entry 当日收盘：entry_close 参数是东财池
    裸价，除权后 qfq 全序列重算，跨口径比较会失真。

    resist_pct: T+1~T+max 期间最低收盘相对 entry 收盘的涨跌幅
    bounce_pct: 从 entry 收盘到窗口最后一日收盘的涨幅
    is_resistant: 最低收盘 ≥ entry 收盘×0.97（容错3%）
    is_core: 反弹 > MIN_BOUNCE_FOR_CORE%（3日再涨15%，妖股级罕见）
    """
    try:
        bars = tc.get_kline(code, days=LOOKBACK_DAYS + RESIST_WINDOW + 5)
    except Exception:
        return {}

    after = [k for k in bars if k["date"] > entry_date_iso]
    if len(after) < RESIST_WINDOW:
        return {}  # K线不满3根（跨周末/停牌）：不判定，等下一轮

    base = next((k["close"] for k in bars if k["date"] == entry_date_iso), entry_close)
    if not base or base <= 0:
        return {}

    window = after[:RESIST_WINDOW]
    min_close = min(k["close"] for k in window)
    latest_close = window[-1]["close"]
    resist_pct = (min_close / base - 1) * 100
    bounce_pct = (latest_close / base - 1) * 100

    return {
        "resist_pct": round(resist_pct, 1),
        "bounce_pct": round(bounce_pct, 1),
        "latest_close": round(latest_close, 2),
        "is_resistant": resist_pct >= -3.0,
        "is_core": bounce_pct >= MIN_BOUNCE_FOR_CORE,
    }


def _review_watchlist(conn, today_iso: str) -> list[dict]:
    """回检观察池中 entry_trade_date 距今 >= RESIST_WINDOW 自然日的票，更新 risk_level。

    自然日 age 只是粗筛（省掉必不满根数的年轻票），真正的判定门槛在
    check_resistance 里按 **K线根数** 卡（2026-09-02 修复跨周末误判）。
    """
    rows = conn.execute(
        """SELECT sp.id, sp.symbol, sp.name, sp.entry_close, sp.entry_trade_date,
                  sp.pick_date, sp.note
           FROM screener_picks sp
           JOIN screeners s ON sp.screener_id = s.id
           WHERE s.name = ? AND sp.risk_level = '超跌首板·观察'
           ORDER BY sp.entry_trade_date DESC""",
        (SCREENER_NAME,),
    ).fetchall()

    promoted = []
    for row in rows:
        entry_date = row["entry_trade_date"]
        if not entry_date:
            continue
        try:
            age = (datetime.strptime(today_iso, "%Y-%m-%d") -
                   datetime.strptime(entry_date, "%Y-%m-%d")).days
        except ValueError:
            continue
        if age < RESIST_WINDOW:
            continue

        result = check_resistance(
            row["symbol"], entry_date, row["entry_close"] or 0
        )
        if not result:
            continue

        if result["is_resistant"] and result["is_core"]:
            new_level = "核心池·抗跌确认"
        elif result["is_resistant"]:
            new_level = "确认·抗跌持有"
        else:
            new_level = "放弃·抗跌失败"

        # 回检结论改追加而非覆写（2026-09-10 审查）：原样 SET note=? 会把扫描时
        # 的原始信号证据和评估机追加的「一字未买」标记一并抹掉；幂等：已有
        # 「回检:」前缀的 note 不再重复追加
        note_add = (f"回检: 最低收盘{result['resist_pct']:+.1f}%, "
                    f"反弹{result['bounce_pct']:+.1f}%")
        conn.execute(
            """UPDATE screener_picks SET risk_level=?,
               note=CASE WHEN instr(note,'回检:')>0 THEN note
                         ELSE note||'·'||? END,
               updated_at=datetime('now','localtime') WHERE id=?""",
            (new_level, note_add, row["id"]),
        )
        promoted.append({
            "symbol": row["symbol"], "name": row["name"],
            "risk_level": new_level, **result,
        })

    return promoted


# ---------------- 入库 ----------------

SCREENER_DESC = ("超跌首板(前20日跌≥15%·前复权口径)+市值15~1000亿剔ST/科创/北交+单日20只上限"
                 "(底部反弹幅度优先)；抗跌=出票后事后分诊标签，满3根K线才判：T+1~T+3最低收盘"
                 "≥首板收盘97%=确认持有/破位=放弃，3日反弹≥15%=核心池(妖股级罕见)——对同笔交易"
                 "无入场指导，战绩全量结算不分诊；达标10%(9/2修正，原20%十只零达标失真)；"
                 "持2天T+1开盘买→T+2收盘卖(2026-09-06起T+3改T+2)，沪深300超额；"
                 "环境分桶观察标记(9/27负反馈日审查)：温和环境档(当日涨停宽60-100)5个交易日"
                 "日均超额-3.51为全家族最差格且方向与超跌反弹设计预期相反(弱档反而无出票)，"
                 "判据不动不调参不加门，n≥30后再按环境分桶复核——与#2预注册观察先例同款")


def _ensure_screener() -> int:
    return ensure_screener(
        SCREENER_NAME, SCREENER_DESC,
        hold_days=HOLD_DAYS, target_pct=TARGET_PCT, benchmark=BENCHMARK, sort_order=5,
    )


def sync_oversold_rebound_today(trade_date_compact: str | None = None) -> dict:
    """主入口：扫描今日超跌首板入库 + 回检历史观察池。"""
    td = _resolve_trade_date(trade_date_compact)
    td_iso = compact_to_iso(td)

    # ensure 先于扫描（2026-09-02）：desc/参数刷新不依赖扫描成功——错峰链
    # 未到 16:40 起始时刻不会重跑本扫描，代码改了描述不该等窗口才落库
    sid = _ensure_screener()

    scan = scan_oversold_rebound(td)
    picks = rank_and_cap_picks(scan["oversold_boards"])
    funnel = scan["funnel"]
    reason = ""
    if not picks:
        # 突破行情里首板多贴着20日高（跌幅中位数≈0），0出票是常态，把原因透出到前端
        reason = (f"无超跌首板：{funnel.get('first_boards', 0)}只首板最深深跌"
                  f"{funnel.get('max_drop', 0):.0f}%（门槛{DECLINE_THRESHOLD:.0f}%）")

    with closing(get_conn()) as conn:
        replace_today_picks(
            sid, td_iso, picks,
            lambda p: (
                p["code"], p["name"], p["close"], td_iso,
                (f"前20日跌{p['drop_20d']:.0f}% 底部反弹+{p['bounce_from_low']:.0f}% "
                 f"量比{p['vol_ratio']:.1f}"),
                p["industry"], "超跌首板·观察",
            ),
            conn,
        )

        evaluate_in_progress(sid, HOLD_DAYS, td_iso, BENCHMARK, conn, "oversold_rebound")
        promoted = _review_watchlist(conn, td_iso)
        conn.commit()

        total = count_picks(sid, conn)

    logger.info(
        "oversold_rebound_synced date=%s added=%s promoted=%s total=%s",
        td_iso, len(picks), len(promoted), total,
    )
    return {
        "date": td_iso,
        "screener_id": sid,
        "added": len(picks),
        "promoted": len(promoted),
        "total": total,
        "reason": reason,
        "funnel": scan["funnel"],
        "new_picks": [
            {"symbol": p["code"], "name": p["name"], "sector": p["industry"],
             "entry_close": p["close"], "drop_20d": p["drop_20d"],
             "bounce_from_low": p["bounce_from_low"]}
            for p in picks[:10]
        ],
        "promoted_picks": promoted[:10],
    }


if __name__ == "__main__":
    import sys, json
    date = sys.argv[1] if len(sys.argv) > 1 else None
    result = sync_oversold_rebound_today(date)
    print(json.dumps(result, ensure_ascii=False, indent=2))
