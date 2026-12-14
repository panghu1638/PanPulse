"""弱市·止跌吸筹（影子选股器，任务 11-22-weak-market-accumulation-screener）。

来历：研究任务 11-22-green-board-standout-backtest v4–v7（任务目录 research/report.md）。
- 上证弱势日（距 10 日最高收盘回撤 ≥2% 且收盘 < MA10）里，「止跌转折 + 主力由出转入」的票 3 日拉升 /
  10 日摸 +10% 概率显著高于同形态资金不跟者；主力占流通市值 ≥0.5% 更高（~29% vs ~16%）。
- 但「T+1 开盘买 + −5% 止损 + 两天不涨就走 + 最迟 T+5」机械执行一年每笔均值 −0.6%~−1.4%，加板块条件不扭亏。
定位：**影子**——天天出票、自动结算、主口径统计剔除，不是买入指令；用于前向（样本外）验证与用户自选参考。
规则阈值全部照抄研究 v4/v5/v6，不在本模块调参。行业资金/涨停、大盘处境只展示与记账，不参与筛选。
"""
from __future__ import annotations

import logging
import math
from contextlib import closing
from datetime import datetime
from typing import Callable

import pandas as pd

import tushare_client as tc
from db import get_conn
from screener_base import (
    SHADOW_PREFIX,
    ScanDataUnavailable,
    bulk_mv_and_names,
    compact_to_iso,
    count_picks,
    ensure_screener,
    evaluate_in_progress,
    is_screener_retired,
    is_stock_excluded,
    replace_today_picks,
    require_market_frame,
)

logger = logging.getLogger(__name__)

SCREENER_NAME = "弱市·止跌吸筹"
HOLD_DAYS = 2              # 选股跟踪通用结算（T+2 家族口径）；本器自有指标走 weak_accum_ledger
TARGET_PCT = 10.0
BENCHMARK = "000300.SH"
INDEX_CODE = "000001.SH"
SORT_ORDER = 30

# 研究 v4/v5/v6 预注册阈值（改动须新开研究任务）
WEAK_DD = -0.02
WEAK_LOOKBACK = 10
T_MAX_PCT = 5.0
RUN_MAX = 0.10
MIN_LISTED_DAYS = 120
MIN_FLOW_ROWS = 4000
STRENGTH_STRONG = 0.005
EXIT_STOP = -0.05
EXIT_CHECK_DAY = 2
EXIT_MAX_HOLD = 5
LAUNCH_DAYS, LAUNCH_PCT = 3, 0.07
HIT_DAYS, HIT_PCT = 10, 0.10
COST = 0.003


# ---------------------------------------------------------------- 纯函数


def market_state(index_rows: list[dict], td_iso: str) -> dict | None:
    """上证弱势判定。index_rows=[{date: YYYY-MM-DD, close}] 升序；缺 T 或不足 10 根 → None。"""
    rows = [r for r in index_rows if r.get("close") is not None]
    dates = [str(r["date"]) for r in rows]
    if td_iso not in dates:
        return None
    k = dates.index(td_iso)
    if k + 1 < WEAK_LOOKBACK:
        return None
    closes = [float(r["close"]) for r in rows]

    def _weak_at(i: int) -> tuple[bool, int] | None:
        if i + 1 < WEAK_LOOKBACK:
            return None
        window = closes[i + 1 - WEAK_LOOKBACK:i + 1]
        hi = max(window)
        j = window.index(hi) + i + 1 - WEAK_LOOKBACK
        weak = closes[i] / hi - 1 <= WEAK_DD + 1e-12 and closes[i] < sum(window) / len(window)
        return weak, j

    weak, j = _weak_at(k)
    window = closes[k + 1 - WEAK_LOOKBACK:k + 1]
    weak_days, start = 0, None
    i = k
    while i >= 0:
        res = _weak_at(i)
        if not res or not res[0]:
            break
        weak_days += 1
        start = dates[i]
        i -= 1
    idx_pct = {dates[i]: (closes[i] / closes[i - 1] - 1) * 100 for i in range(max(1, k - 12), k + 1)}
    return {
        "weak": bool(weak), "high_date": dates[j], "dd": closes[k] / max(window) - 1,
        "ma10": sum(window) / len(window), "weak_days": weak_days, "episode_start": start,
        "idx_pct": idx_pct, "close": closes[k], "high_close": closes[j],
    }


def evaluate_stop_turn(*, pcts, idx_pcts, mains, run) -> bool:
    """研究 v4 S 规则：两日跑赢上证、两日复合 ≥0、主力 T−1/T >0 且 T−2 ≤0、T ≤5%、自高点 ≤+10%。"""
    values = [*pcts, *idx_pcts, *mains, run]
    if any(v is None or (isinstance(v, float) and math.isnan(v)) for v in values):
        return False
    p1, p2 = pcts
    i1, i2 = idx_pcts
    m2, m1, m0 = mains
    return bool(
        p1 > i1 and p2 > i2
        and (1 + p1 / 100) * (1 + p2 / 100) - 1 >= 0
        and m1 > 0 and m0 > 0 and m2 <= 0
        and p2 <= T_MAX_PCT and run <= RUN_MAX
    )


def strength(money_wan: float | None, circ_mv_yi: float | None) -> float | None:
    if money_wan is None or not circ_mv_yi:
        return None
    return float(money_wan) / (float(circ_mv_yi) * 1e4)


def tier(value: float | None) -> str:
    return "强" if value is not None and value >= STRENGTH_STRONG - 1e-12 else "常"


def simulate_exit(bars: list[dict], up_limit_t1: float | None) -> dict:
    """bars = T+1..T+5（open/high/low/close）。T+1 开盘买；T+1 不可卖；T+2 起 −5% 止损（跳空按开盘）；
    T+2 收盘 ≤ 买入价即卖；最迟 T+5 收盘。扣 0.3%。"""
    entry = float(bars[0]["open"])
    tradable = int(up_limit_t1 is None or entry < float(up_limit_t1))
    stop_px = entry * (1 + EXIT_STOP)
    for k in range(1, EXIT_MAX_HOLD):
        b = bars[k]
        if b["open"] <= stop_px:
            px, why = float(b["open"]), "stop_gap"
        elif b["low"] <= stop_px:
            px, why = stop_px, "stop"
        elif k == EXIT_CHECK_DAY - 1 and b["close"] <= entry:
            px, why = float(b["close"]), "no_rise_2d"
        elif k == EXIT_MAX_HOLD - 1:
            px, why = float(b["close"]), "max_hold"
        else:
            continue
        return {"tradable": tradable, "entry": entry, "exit_px": px, "exit_reason": why,
                "hold_days": k + 1, "exit_net": px / entry - 1 - COST}
    raise ValueError("bars 不足 T+5")


def launch_hit(bars: list[dict], entry: float) -> dict:
    highs = [float(b["high"]) for b in bars[:HIT_DAYS]]
    max_up = max(highs) / entry - 1
    return {"launch3": int(max(highs[:LAUNCH_DAYS]) / entry - 1 >= LAUNCH_PCT - 1e-12),
            "hit10": int(max_up >= HIT_PCT - 1e-12), "max_up10": max_up}


def industry_context(df: pd.DataFrame) -> dict[str, dict]:
    """行业（Tushare 行业名）当日主力合计与涨停数，剔除自身。df: symbol/industry/main_wan/limit_up。"""
    out: dict[str, dict] = {}
    known = df[df["industry"].fillna("") != ""]
    grp = known.groupby("industry").agg(main=("main_wan", "sum"), lim=("limit_up", "sum"))
    for r in known.itertuples():
        g = grp.loc[r.industry]
        out[str(r.symbol)] = {
            "industry_main_wan": round(float(g["main"] - (r.main_wan or 0.0)), 2),
            "industry_limit_ups": int(g["lim"] - (r.limit_up or 0)),
        }
    return out


# ---------------------------------------------------------------- 扫描


def _trade_dates(td_compact: str, count: int) -> list[str]:
    cal = tc.pro.trade_cal(exchange="SSE", end_date=td_compact, limit=count * 2 + 10)
    cal = cal[cal["is_open"] == 1].sort_values("cal_date")
    return [str(d) for d in cal[cal["cal_date"] <= td_compact]["cal_date"].tolist()][-count:]


def _daily_frame(d: str) -> pd.DataFrame:
    df = tc.pro.daily(trade_date=d, fields="ts_code,trade_date,open,high,low,close,pre_close,pct_chg")
    require_market_frame(df, f"日线 {d}", positive=("open", "high", "low", "close"), date=d)
    return df


def scan_weak_market_accumulation(td_compact: str, picked_in_episode: set[str] | None = None) -> dict:
    td_iso = compact_to_iso(td_compact)
    picked = picked_in_episode or set()
    index_rows = tc.get_index_daily(INDEX_CODE, days=40, date_iso=td_iso)
    state = market_state(index_rows, td_iso)
    if state is None:
        raise ScanDataUnavailable(f"上证日线未就绪：{td_iso}")
    base = {"date": td_iso, "market": {k: state[k] for k in ("weak", "dd", "high_date", "weak_days", "episode_start")}}
    if not state["weak"]:
        return {**base, "results": [], "funnel": {"weak": False}}

    high_compact = state["high_date"].replace("-", "")
    dates = _trade_dates(td_compact, 14)
    if len(dates) < 3 or dates[-1] != td_compact:
        raise ScanDataUnavailable(f"交易日历不足：{td_compact}")
    dates = [d for d in dates if d >= min(high_compact, dates[-3])]
    flows = {d: tc.get_moneyflow_by_date(d) for d in dates[-3:]}
    if len(flows[td_compact]) < MIN_FLOW_ROWS:
        raise ScanDataUnavailable(f"当日资金流未发布完整（{td_iso} 仅 {len(flows[td_compact])} 行）")
    frames = {d: _daily_frame(d).set_index("ts_code") for d in dates}
    today = frames[td_compact]
    mv_map = bulk_mv_and_names(td_compact, expected_codes=today.index)
    listed = tc._get_stock_list().set_index("ts_code")["list_date"].astype(str).to_dict()
    try:
        limits = tc.pro.stk_limit(trade_date=td_compact, fields="ts_code,up_limit").set_index("ts_code")["up_limit"]
    except Exception:
        logger.warning("weak_accum_stk_limit_failed date=%s", td_iso, exc_info=True)
        limits = pd.Series(dtype=float)

    d_m2, d_m1, d_t = dates[-3], dates[-2], dates[-1]
    i1, i2 = state["idx_pct"].get(compact_to_iso(d_m1)), state["idx_pct"].get(td_iso)
    up_ratio = float((today.loc[~today.index.str.endswith(".BJ"), "pct_chg"] > 0).mean())
    t_dt = datetime.strptime(td_compact, "%Y%m%d")
    funnel = {"weak": True, "universe": 0, "matched": 0, "episode_dedup": 0}
    rows = []
    ctx_rows = []
    for ts_code, r in today.iterrows():
        sym = str(ts_code).split(".")[0]
        mv = mv_map.get(str(ts_code)) or {}
        main_t = (flows[d_t].get(sym) or {}).get("main")
        up_l = limits.get(ts_code)
        ctx_rows.append({"symbol": sym, "industry": mv.get("industry") or "", "main_wan": main_t or 0.0,
                         "limit_up": int(up_l is not None and r["close"] >= float(up_l) - 1e-9)})
        name = mv.get("name") or ""
        if not name or is_stock_excluded(sym, name):
            continue
        ld = listed.get(str(ts_code))
        if not ld or (t_dt - datetime.strptime(ld, "%Y%m%d")).days < MIN_LISTED_DAYS:
            continue
        funnel["universe"] += 1
        try:
            p1 = float(frames[d_m1].loc[ts_code, "pct_chg"])
            close_hi = float(frames[high_compact].loc[ts_code, "close"])
        except (KeyError, TypeError, ValueError):
            continue
        p2 = float(r["pct_chg"])
        run = float(r["close"]) / close_hi - 1
        mains = tuple((flows[d].get(sym) or {}).get("main") for d in (d_m2, d_m1, d_t))
        if not evaluate_stop_turn(pcts=(p1, p2), idx_pcts=(i1, i2), mains=mains, run=run):
            continue
        if sym in picked:
            funnel["episode_dedup"] += 1
            continue
        money = float(mains[1]) + float(mains[2])
        st = strength(money, mv.get("circ_mv"))
        funnel["matched"] += 1
        rows.append({
            "code": sym, "ts_code": str(ts_code), "name": name, "close": float(r["close"]),
            "sector": mv.get("industry") or "", "pct_t1": p1, "pct_t": p2, "idx_t1": i1, "idx_t": i2,
            "money_wan": money, "strength": st, "tier": tier(st), "run": run,
            "circ_mv": mv.get("circ_mv"), "mkt_dd": state["dd"], "weak_days": state["weak_days"],
            "mkt_up_ratio": up_ratio,
        })
    ctx = industry_context(pd.DataFrame(ctx_rows)) if ctx_rows else {}
    for p in rows:
        p.update(ctx.get(p["code"], {"industry_main_wan": None, "industry_limit_ups": None}))
    rows.sort(key=lambda p: -(p["strength"] or 0.0))
    return {**base, "results": rows, "funnel": funnel}


# ---------------------------------------------------------------- 台账


LEDGER_DDL = """
CREATE TABLE IF NOT EXISTS weak_accum_ledger (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_date    TEXT NOT NULL,
    ts_code       TEXT NOT NULL,
    name          TEXT DEFAULT '',
    tier          TEXT DEFAULT '',
    strength      REAL,
    mkt_dd        REAL,
    weak_days     INTEGER,
    mkt_up_ratio  REAL,
    status        TEXT DEFAULT 'pending',
    tradable      INTEGER,
    entry         REAL,
    launch3       INTEGER,
    hit10         INTEGER,
    max_up10      REAL,
    exit_net      REAL,
    exit_reason   TEXT,
    hold_days     INTEGER,
    created_at    TEXT,
    settled_at    TEXT,
    UNIQUE(trade_date, ts_code)
)
"""


def record_ledger(conn_factory: Callable, td_iso: str, picks: list[dict]) -> int:
    now = datetime.now().isoformat(timespec="seconds")
    with closing(conn_factory()) as conn:
        conn.execute(LEDGER_DDL)
        before = conn.total_changes
        conn.executemany(
            "INSERT OR IGNORE INTO weak_accum_ledger (trade_date, ts_code, name, tier, strength, mkt_dd,"
            " weak_days, mkt_up_ratio, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            [(td_iso, p["ts_code"], p.get("name", ""), p.get("tier", ""), p.get("strength"), p.get("mkt_dd"),
              p.get("weak_days"), p.get("mkt_up_ratio"), now) for p in picks],
        )
        conn.commit()
        return conn.total_changes - before


def _fetch_open_days(start_compact: str, end_compact: str) -> list[str]:
    """拉取 [start_compact, end_compact] SSE 交易日列表（升序 YYYYMMDD）。"""
    import tushare_client as tc

    cal = tc.pro.trade_cal(exchange="SSE", start_date=start_compact, end_date=end_compact)
    if cal is None or cal.empty:
        return []
    return sorted(str(d) for d in cal[cal["is_open"] == 1]["cal_date"])


def _default_bars_fetcher(
    ts_code: str,
    after_iso: str,
    n: int,
    *,
    open_days_cache: list[str] | None = None,
    today_compact: str | None = None,
) -> tuple[list[dict] | None, str | None]:
    """取信号日后最多 n 个交易日 OHLC + T+1 涨停价；(None, reason)=缺/停牌应作废。"""
    import tushare_client as tc

    start = datetime.strptime(after_iso, "%Y-%m-%d").strftime("%Y%m%d")
    today = today_compact or datetime.now().strftime("%Y%m%d")
    open_days = open_days_cache if open_days_cache is not None else _fetch_open_days(start, today)
    days = [d for d in open_days if d > start][:n]
    if not days:
        return [], None
    df = tc.pro.daily(ts_code=ts_code, start_date=days[0], end_date=days[-1],
                      fields="trade_date,open,high,low,close")
    lim = tc.pro.stk_limit(ts_code=ts_code, start_date=days[0], end_date=days[0], fields="trade_date,up_limit")
    got = {str(r.trade_date): r for r in df.itertuples()} if df is not None else {}
    closed = [d for d in days if d <= today]
    if any(d not in got for d in closed[:-1]):
        return None, "suspended"
    up = float(lim["up_limit"].iloc[0]) if lim is not None and len(lim) else None
    return [{"open": got[d].open, "high": got[d].high, "low": got[d].low, "close": got[d].close,
             "up_limit": up if k == 0 else None} for k, d in enumerate(days) if d in got], None


def settle_ledger(conn_factory: Callable = get_conn, bars_fetcher: Callable = _default_bars_fetcher) -> int:
    """结算未结算行：T+10 走完才结算；缺行情作废；结算后不再改。返回本次结算行数。

    2026-12-08 进化审 Wave 1 修复：彻底拆离「读待结算行→外网取数计算→短事务落库」
    三阶段，绝不持有 SQLite 写锁做同步 Tushare 网络 IO（此前 291 行连查 2.5 分钟
    锁死全库引发 10 次 database is locked）；默认路径仅拉取一次 trade_cal 跨行复用。
    """
    # 1) 只读取出待结算行后立刻关闭连接，释放所有 SQLite 锁
    with closing(conn_factory()) as conn:
        conn.execute(LEDGER_DDL)
        conn.commit()
        rows = [
            (int(r[0]), str(r[1]), str(r[2]))
            for r in conn.execute(
                "SELECT id, trade_date, ts_code FROM weak_accum_ledger WHERE settled_at IS NULL"
            ).fetchall()
        ]
    if not rows:
        return 0

    # 2) 外网取数 + 纯内存计算（期间不持有任何 SQLite 连接或写锁）
    open_days_cache: list[str] | None = None
    today_compact = datetime.now().strftime("%Y%m%d")
    if bars_fetcher is _default_bars_fetcher:
        min_start = min(datetime.strptime(td, "%Y-%m-%d").strftime("%Y%m%d") for _, td, _ in rows)
        try:
            open_days_cache = _fetch_open_days(min_start, today_compact)
        except Exception:
            logger.warning("weak_accum_settle_trade_cal_failed start=%s", min_start, exc_info=True)
            return 0

    now = datetime.now().isoformat(timespec="seconds")
    void_updates: list[tuple] = []
    ok_updates: list[tuple] = []
    for rid, td_iso, ts_code in rows:
        try:
            if bars_fetcher is _default_bars_fetcher:
                bars, reason = _default_bars_fetcher(
                    ts_code, td_iso, HIT_DAYS,
                    open_days_cache=open_days_cache,
                    today_compact=today_compact,
                )
            else:
                bars, reason = bars_fetcher(ts_code, td_iso, HIT_DAYS)
        except Exception:
            logger.warning("weak_accum_settle_fetch_failed %s %s", td_iso, ts_code, exc_info=True)
            continue
        if bars is None:
            void_updates.append((reason or "missing", now, rid))
            continue
        if len(bars) < HIT_DAYS:
            continue
        ex = simulate_exit(bars[:EXIT_MAX_HOLD], bars[0].get("up_limit"))
        lh = launch_hit(bars, ex["entry"])
        ok_updates.append((
            ex["tradable"], ex["entry"], lh["launch3"], lh["hit10"], round(lh["max_up10"], 6),
            round(ex["exit_net"], 6), ex["exit_reason"], ex["hold_days"], now, rid,
        ))

    if not void_updates and not ok_updates:
        return 0

    # 3) 毫秒级短事务一次性批量落库
    with closing(conn_factory()) as conn:
        if void_updates:
            conn.executemany(
                "UPDATE weak_accum_ledger SET status='void', exit_reason=?, settled_at=? "
                "WHERE id=? AND settled_at IS NULL",
                void_updates,
            )
        if ok_updates:
            conn.executemany(
                "UPDATE weak_accum_ledger SET status='ok', tradable=?, entry=?, launch3=?, hit10=?, max_up10=?,"
                " exit_net=?, exit_reason=?, hold_days=?, settled_at=? WHERE id=? AND settled_at IS NULL",
                ok_updates,
            )
        conn.commit()
    return len(void_updates) + len(ok_updates)


# ---------------------------------------------------------------- 入库


SCREENER_DESC = (
    "弱市·止跌吸筹(影子实验器,非买入指令)：研究任务 11-22-green-board-standout-backtest v4-v7 落地。"
    "仅上证弱势日出票(距10日最高收盘回撤≥2%且<MA10)；S止跌转折=T-1/T两日涨跌都跑赢上证、两日复合≥0、"
    "主力(大单+特大单)T-1/T均净流入且T-2≤0(由出转入)、T日≤5%、自本轮高点累计≤+10%；同段弱势同票只出一次；"
    "按主力两日净额/流通市值降序全列,≥0.5%标强。回测(2025-11~2026-11)：强档3日拉升≥7%约29% vs 常档16%,"
    "但T+1开盘买+−5%止损+两天不涨走+最迟T+5机械执行每笔均值−0.6%~−1.4%(亏损),加板块条件不扭亏——"
    "故恒影子,主口径统计剔除；行业资金/涨停、大盘回撤/弱势天数/上涨占比只展示记账。"
    "前向预注册:≥30个弱势信号日复核强vs常launch3差值与卖法每笔均值。"
)


def _ensure_screener() -> int:
    return ensure_screener(SCREENER_NAME, SCREENER_DESC, hold_days=HOLD_DAYS, target_pct=TARGET_PCT,
                           benchmark=BENCHMARK, sort_order=SORT_ORDER)


def _picked_in_episode(sid: int, episode_start: str | None, td_iso: str, conn) -> set[str]:
    if not episode_start:
        return set()
    rows = conn.execute(
        "SELECT DISTINCT symbol FROM screener_picks WHERE screener_id=? AND pick_date>=? AND pick_date<?",
        (sid, episode_start, td_iso),
    ).fetchall()
    return {str(r[0]) for r in rows}


def _note(p: dict) -> str:
    ind_main = p.get("industry_main_wan")
    ind = (f"行业{p['sector'] or '—'}主力{ind_main / 1e4:+.1f}亿/涨停{p.get('industry_limit_ups')}"
           if ind_main is not None else f"行业{p['sector'] or '—'}")
    return (f"{SHADOW_PREFIX}止跌吸筹·{p['tier']}·强度{(p['strength'] or 0) * 100:.2f}%·"
            f"两日{p['pct_t1']:+.1f}/{p['pct_t']:+.1f}% vs 上证{p['idx_t1']:+.1f}/{p['idx_t']:+.1f}%·"
            f"主力两日{p['money_wan'] / 1e4:+.2f}亿·自高点{p['run'] * 100:+.1f}%·{ind}·"
            f"大盘回撤{p['mkt_dd'] * 100:.1f}%弱势第{p['weak_days']}天·上涨占比{p['mkt_up_ratio']:.0%}·实验器非买入指令")


def sync_weak_market_accumulation_today(trade_date_compact: str | None = None) -> dict:
    td = tc.resolve_trade_date(trade_date_compact, force=True) if trade_date_compact \
        else tc.resolve_trade_date(None, force=True)
    td_iso = compact_to_iso(td)
    sid = _ensure_screener()
    if is_screener_retired(sid):
        return {"date": td_iso, "screener_id": sid, "added": 0, "total": 0, "skipped_reason": "已归档"}
    index_rows = tc.get_index_daily(INDEX_CODE, days=40, date_iso=td_iso)
    state = market_state(index_rows, td_iso)
    if state is None:
        raise ScanDataUnavailable(f"上证日线未就绪：{td_iso}")
    with closing(get_conn()) as conn:
        picked = _picked_in_episode(sid, state["episode_start"], td_iso, conn) if state["weak"] else set()
    scan = scan_weak_market_accumulation(td, picked)
    picks = scan["results"]
    with closing(get_conn()) as conn:
        replace_today_picks(
            sid, td_iso, picks,
            lambda p: (p["code"], p["name"], p["close"], td_iso, _note(p), p["sector"], f"止跌吸筹·{p['tier']}"),
            conn,
        )
        evaluate_in_progress(sid, HOLD_DAYS, td_iso, BENCHMARK, conn, "weak_market_accumulation")
        total = count_picks(sid, conn)
    if picks:
        record_ledger(get_conn, td_iso, picks)
    reason = None if state["weak"] else f"非弱势日（回撤{state['dd'] * 100:.1f}%）"
    logger.info("weak_accum_synced date=%s weak=%s added=%s funnel=%s", td_iso, state["weak"], len(picks),
                scan.get("funnel"))
    return {"date": td_iso, "screener_id": sid, "added": len(picks), "total": total,
            "skipped_reason": reason, "market": scan.get("market"), "funnel": scan.get("funnel"),
            "strong": sum(1 for p in picks if p["tier"] == "强")}


if __name__ == "__main__":
    import json as _json
    import sys

    print(_json.dumps(sync_weak_market_accumulation_today(sys.argv[1] if len(sys.argv) > 1 else None),
                      ensure_ascii=False, indent=2, default=str))
