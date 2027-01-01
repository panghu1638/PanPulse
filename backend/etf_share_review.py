"""ETF 份额复盘 P1（2026-11-05）：按跟踪指数归并的 T+1 份额申赎 + 国家队宽基 + 主题申赎榜。

口径（2026-11-05 P1 拍板）：
- 单一源 Tushare fund_share（万份）+ fund_daily.close。实测与沪深交易所官方份额 1693/1693 一致；
  不引入 etf_share_monitor 爬虫（深市导出 65535 行截断、沪市日频稀疏）。
- 一日一档 fail-closed：取数异常/半截档/缺收盘价 → 不落份额行、只记 failed，绝不写 0。
- 日度净变化只在「当日与前一交易日都已归档」时成立；跨缺档不拼接，窗口内有缺档 → 窗口值为 null。
- 剔除假跳变：上市首日（含前一日无份额）与份额折算（份额比 ≈ 价格反比）。
- 只展示：不写任何业务表、不进闸链、不进信号账本（P3 实证前）。
"""
from __future__ import annotations

import json
import logging
import re
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
from fastapi import APIRouter, Query

from cache_utils import SingleFlight
import db
import screener_base
import tushare_client as tc

logger = logging.getLogger(__name__)
router = APIRouter()

BACKFILL_START = "20251103"
MIN_DAY_ROWS = 500              # 全市场约 1800 只，低于此视为半截档
SPLIT_SHARE_JUMP = 0.25         # 单日份额变化率超过 25% 才考虑折算（2026-12-18：原 0.30 会漏 1.28x 折算）
SPLIT_PRICE_JUMP = 0.25         # 价格反比偏离 > 25%（落在 ±20% 涨跌停外，排除正常行情下的真实大额申赎）
SPLIT_PRICE_TOL = 0.20          # 2026-12-18：允许除权日 ±15% 波动与当日申赎叠加（原 0.05 会漏 588200 等）
DIVERGENCE_AMT_YI = 5.0         # 2026-11-05 P1 初值：板块 ETF 当日净申赎金额阈值（亿元）
WINDOWS = (1, 5, 20, 60, 120)
TOP_N = 10
REQUEST_INTERVAL = 0.35
SYNC_DEADLINE_SECONDS = 500     # 调度链单套超时 600s，留余量
RETRY_AT_HOUR = 23
SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")

_DATA_DIR = Path(__file__).resolve().parent / "data"
_basic_cache: tuple[float, pd.DataFrame] | None = None
_trade_days_cache: dict[tuple[str, str], tuple[float, list[str]]] = {}
_review_cache: dict[tuple, dict] = {}
_review_flight = SingleFlight()
_TRADE_DAYS_CACHE_TTL_S = 6 * 3600


# ---------------- 存储 ----------------

def ensure_tables(conn) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS etf_share_daily (
            trade_date TEXT NOT NULL,
            ts_code TEXT NOT NULL,
            fd_share REAL NOT NULL,
            close REAL,
            amount REAL,
            PRIMARY KEY (trade_date, ts_code)
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS etf_share_days (
            trade_date TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            rows INTEGER,
            reason TEXT,
            as_of TEXT NOT NULL
        )"""
    )


def _mark_day(conn, trade_date: str, status: str, rows: int, reason: str | None) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO etf_share_days VALUES (?,?,?,?,?)",
        (
            trade_date, status, rows, reason,
            datetime.now(SHANGHAI_TZ).isoformat(timespec="seconds"),
        ),
    )


def _fetch_share(trade_date: str) -> pd.DataFrame:
    frame = tc.pro.fund_share(trade_date=trade_date, fields="ts_code,trade_date,fd_share")
    if frame is not None and len(frame) >= MIN_DAY_ROWS:
        return frame
    # 2026-12-09：Tushare fund_share 晚至 T+1 白天同步；当日未就绪时自动回退沪深两所官网直连
    # （日期强校验 + 沪深双所齐备才放行，任一所当日未发布仍 fail-closed）
    try:
        import exchange_etf_share
        fallback = exchange_etf_share.fetch_exchange_etf_shares(trade_date)
        if fallback is not None and len(fallback) >= MIN_DAY_ROWS:
            return fallback
    except Exception as exc:
        logger.warning("etf_share_review exchange fallback failed date=%s err=%s", trade_date, exc)
    return frame


def _fetch_daily(trade_date: str) -> pd.DataFrame:
    return tc.pro.fund_daily(trade_date=trade_date, fields="ts_code,close,amount")


def _trade_days(start: str, end: str) -> list[str]:
    # 2026-12-09 L2 进化审 P1-1：交易日历是静/慢变量，加 6h 进程内缓存避免每次冷查重打 Tushare
    key = (str(start), str(end))
    hit = _trade_days_cache.get(key)
    if hit and (time.monotonic() - hit[0]) < _TRADE_DAYS_CACHE_TTL_S:
        return list(hit[1])
    cal = tc.pro.trade_cal(exchange="SSE", start_date=start, end_date=end, is_open="1", fields="cal_date")
    days = sorted(str(v) for v in cal["cal_date"].tolist()) if cal is not None else []
    if days:
        _trade_days_cache[key] = (time.monotonic(), days)
    return days


def archive_day(trade_date: str, conn=None) -> dict:
    """落一日全市场 ETF 份额；任何缺陷都只记 failed 并抛 ScanDataUnavailable。"""
    try:
        share = _fetch_share(trade_date)
        daily = _fetch_daily(trade_date)
        if share is None or len(share) < MIN_DAY_ROWS:
            raise ValueError(f"fund_share 行数不足 {0 if share is None else len(share)}")
        if daily is None or len(daily) == 0:
            raise ValueError("fund_daily 为空")
        merged = share[["ts_code", "fd_share"]].merge(
            daily[["ts_code", "close", "amount"]], on="ts_code", how="left",
        )
        merged["fd_share"] = pd.to_numeric(merged["fd_share"], errors="coerce")
        merged = merged.dropna(subset=["fd_share"])
    except Exception as exc:
        with closing(db.get_conn()) as c, c:
            ensure_tables(c)
            _mark_day(c, trade_date, "failed", 0, str(exc)[:200])
        raise screener_base.ScanDataUnavailable(f"ETF 份额 {trade_date} 未就绪：{exc}") from exc

    rows = [
        (trade_date, str(r.ts_code), float(r.fd_share),
         None if pd.isna(r.close) else float(r.close), None if pd.isna(r.amount) else float(r.amount))
        for r in merged.itertuples(index=False)
    ]
    with closing(db.get_conn()) as c, c:   # 同一事务：份额行与 ready 标记一起提交
        ensure_tables(c)
        c.execute("DELETE FROM etf_share_daily WHERE trade_date=?", (trade_date,))
        c.executemany("INSERT INTO etf_share_daily VALUES (?,?,?,?,?)", rows)
        _mark_day(c, trade_date, "ready", len(rows), None)
    _review_cache.clear()
    return {"trade_date": trade_date, "rows": len(rows)}


def _ready_days(conn) -> set[str]:
    ensure_tables(conn)
    return {r[0] for r in conn.execute("SELECT trade_date FROM etf_share_days WHERE status='ready'")}


def sync_etf_share_today(compact: str) -> dict:
    """收盘调度链入口：先试当日档，再在时限内补历史缺口；当日未就绪时补档照跑，最后再抛错让链下轮重试。
    （fund_share 晚间/T+1 发布，当日常未就绪；2026-11-10 曾因当日抛错中断补档，前一日缺口永远补不上。）"""
    start = time.monotonic()
    calendar = _trade_days(BACKFILL_START, compact)
    with closing(db.get_conn()) as c:
        ready = _ready_days(c)
    added = 0
    today_error: screener_base.ScanDataUnavailable | None = None
    if compact not in ready:
        try:
            archive_day(compact)
            ready.add(compact)
            added += 1
        except screener_base.ScanDataUnavailable as exc:
            today_error = exc
    for td in reversed([d for d in calendar if d not in ready and d != compact]):
        if time.monotonic() - start > SYNC_DEADLINE_SECONDS:
            break
        try:
            time.sleep(REQUEST_INTERVAL)
            archive_day(td)
            ready.add(td)
            added += 1
        except Exception:
            logger.warning("etf_share_backfill_failed date=%s", td, exc_info=True)
    if today_error is not None:
        raise today_error
    if added > 0 and compact in ready:
        # 2026-12-22 L2 进化审：归档落库清缓存后立即在调度线程静默预热，
        # 避免 23:00 归档完用户打开证据区撞冷缓存超时。
        try:
            build_review(compact)
        except Exception:
            logger.warning("etf_share_review_warmup_failed date=%s", compact, exc_info=True)
    missing = sum(1 for d in calendar if d not in ready)
    return {
        "date": f"{compact[:4]}-{compact[4:6]}-{compact[6:]}",
        "added": added, "total": len(ready), "missing": missing,
    }


def _retry_cutoff(compact: str) -> datetime:
    return datetime(
        int(compact[:4]), int(compact[4:6]), int(compact[6:]),
        RETRY_AT_HOUR, 0, 0, tzinfo=SHANGHAI_TZ,
    )


def _last_failed_at(compact: str) -> datetime | None:
    with closing(db.get_conn()) as conn:
        ensure_tables(conn)
        row = conn.execute(
            "SELECT status, as_of FROM etf_share_days WHERE trade_date=?",
            (compact,),
        ).fetchone()
    if not row or row[0] != "failed":
        return None
    try:
        failed_at = datetime.fromisoformat(str(row[1]))
    except ValueError:
        return None
    if failed_at.tzinfo is None:
        failed_at = failed_at.replace(tzinfo=datetime.now().astimezone().tzinfo)
    return failed_at.astimezone(SHANGHAI_TZ)


def sync_etf_share_close_chain(compact: str, now: datetime | None = None) -> dict:
    """18:15 首拉，23:00 兜底一次；两次未发布则等下一交易日 backfill。"""
    current = (now or datetime.now(SHANGHAI_TZ)).astimezone(SHANGHAI_TZ)
    date_iso = f"{compact[:4]}-{compact[4:6]}-{compact[6:]}"
    cutoff = _retry_cutoff(compact)
    failed_at = _last_failed_at(compact)
    if failed_at is not None and failed_at >= cutoff:
        return {
            "date": date_iso, "archive_status": "failed", "retry_exhausted": True,
            "reason": "ETF份额 18:15/23:00 两次拉取均未发布，等待下一交易日补档",
        }
    if failed_at is not None and current < cutoff:
        return {
            "date": date_iso, "archive_status": "deferred",
            "deferred_until": cutoff.isoformat(),
            "reason": "ETF份额当日首拉未发布，等待23:00兜底",
        }
    try:
        return sync_etf_share_today(compact)
    except Exception as exc:
        if current < cutoff:
            return {
                "date": date_iso, "archive_status": "deferred",
                "deferred_until": cutoff.isoformat(),
                "reason": f"ETF份额首拉未发布：{exc}",
            }
        logger.warning("etf_share_retry_exhausted date=%s err=%s", compact, exc)
        return {
            "date": date_iso, "archive_status": "failed", "retry_exhausted": True,
            "reason": f"ETF份额 18:15/23:00 两次拉取均未发布：{exc}",
        }


# ---------------- 计算（纯函数） ----------------

def compute_daily_flows(
    shares: pd.DataFrame, calendar: list[str], list_dates: dict[str, str],
) -> tuple[pd.DataFrame, list[dict], set[str]]:
    """shares: trade_date, ts_code, fd_share(万份), close。返回 (flows, excluded, flow_days)。"""
    ready = set(shares["trade_date"].unique())
    prev_of = {cur: prev for prev, cur in zip(calendar, calendar[1:]) if prev in ready and cur in ready}
    next_of = {prev: cur for prev, cur in zip(calendar, calendar[1:]) if prev in ready and cur in ready}
    flow_days = set(prev_of)
    columns = ["trade_date", "ts_code", "flow_share_yi", "flow_amt_yi"]
    if not flow_days:
        return pd.DataFrame(columns=columns), [], flow_days
    cur = shares[shares["trade_date"].isin(flow_days)][["trade_date", "ts_code", "fd_share", "close"]].copy()
    cur["prev_date"] = cur["trade_date"].map(prev_of)
    cur["next_date"] = cur["trade_date"].map(next_of)
    before = shares[["trade_date", "ts_code", "fd_share", "close"]].rename(
        columns={"trade_date": "prev_date", "fd_share": "prev_share", "close": "prev_close"},
    )
    after = shares[["trade_date", "ts_code", "close"]].rename(
        columns={"trade_date": "next_date", "close": "next_close"},
    )
    m = cur.merge(before, on=["prev_date", "ts_code"], how="left").merge(
        after, on=["next_date", "ts_code"], how="left",
    )
    for col in ("fd_share", "close", "prev_share", "prev_close", "next_close"):
        m[col] = pd.to_numeric(m[col], errors="coerce")
    listed = m["ts_code"].map(list_dates)
    is_listing = m["prev_share"].isna() | (listed.notna() & (m["trade_date"] <= listed))
    ratio = m["fd_share"] / m["prev_share"].where(m["prev_share"] > 0)
    # 2026-12-18：交易所/Tushare 份额折算常见「T 日份额先变更、T+1 日收盘才除权」（实测 2026 年 70 起错位 1 日，
    # 仅 6 起同日除权）；且除权日叠加涨跌停波动与当日申赎时 (price_ratio / ratio - 1) 可达 15%。
    # 同日与次日均要求价格反比越过 ±25%（排除 ±20% 涨跌停内的真实暴买/暴卖）再比对与份额比的匹配度。
    same_pr = m["prev_close"] / m["close"].where((m["close"] > 0) & (m["prev_close"] > 0))
    next_pr = m["close"] / m["next_close"].where((m["next_close"] > 0) & (m["close"] > 0))
    def _matches_split(pr: pd.Series) -> pd.Series:
        return ((pr - 1).abs() > SPLIT_PRICE_JUMP) & ((pr / ratio - 1).abs() < SPLIT_PRICE_TOL)
    is_split = (
        ~is_listing & ((ratio - 1).abs() > SPLIT_SHARE_JUMP)
        & (_matches_split(same_pr) | _matches_split(next_pr))
    )
    excluded = [
        {"ts_code": r.ts_code, "trade_date": r.trade_date, "rule": rule}
        for mask, rule in ((is_listing, "listing"), (is_split, "split"))
        for r in m[mask].itertuples(index=False)
    ]
    kept = m[~is_listing & ~is_split].copy()
    kept["flow_share_yi"] = (kept["fd_share"] - kept["prev_share"]) / 1e4
    kept["flow_amt_yi"] = kept["flow_share_yi"] * kept["close"]
    return kept[columns].reset_index(drop=True), excluded, flow_days


def _window_table(flows: pd.DataFrame) -> dict[str, dict]:
    if flows.empty:
        return {}
    grouped = flows.groupby("ts_code")[["flow_share_yi", "flow_amt_yi"]].sum(min_count=1)
    return {
        code: {"flow_share_yi": float(r.flow_share_yi),
               "flow_amt_yi": None if pd.isna(r.flow_amt_yi) else float(r.flow_amt_yi)}
        for code, r in grouped.iterrows()
    }


def window_sum(
    flows: pd.DataFrame, flow_days: set[str], calendar: list[str], end: str, n: int,
) -> tuple[dict[str, dict] | None, list[str]]:
    days = [d for d in calendar if d <= end][-n:]
    gaps = [d for d in days if d not in flow_days]
    if gaps or len(days) < n:
        return None, gaps
    return _window_table(flows[flows["trade_date"].isin(days)]), []


_NAME_NOISE = re.compile(r"[\s（）()]|收益率|价格|人民币|指数")


def _norm_index_name(text: str) -> str:
    first = re.split(r"[*×+]", str(text or ""))[0]
    return _NAME_NOISE.sub("", first)


def build_name_index(seed: dict[str, list]) -> dict[str, tuple[str, str]]:
    names: dict[str, tuple[str, str]] = {}
    for index_code, index_name, _src in seed.values():
        names.setdefault(_norm_index_name(index_name), (index_code, index_name))
    return names


def resolve_index(ts_code: str, benchmark: str, seed: dict, names: dict) -> tuple[str, str | None, str | None, str]:
    """返回 (分组键, index_code, index_name, map_source)；优先级 seed > benchmark > unmapped。"""
    hit = seed.get(ts_code[:6])
    if hit:
        return hit[0], hit[0], hit[1], "seed"
    norm = _norm_index_name(benchmark)
    if norm in names:
        code, name = names[norm]
        return code, code, name, "benchmark"
    return f"name:{norm}", None, norm or None, "unmapped"


def huijin_series(
    shares: pd.DataFrame, flows: pd.DataFrame, flow_days: set[str], calendar: list[str], pool: list[str],
) -> list[dict]:
    """名单合计每日份额变化 + 加仓指数（区间首个已归档日 = 100，成分固定为首日在册者）。"""
    pool_shares = shares[shares["ts_code"].isin(pool)]
    by_day = {d: g.set_index("ts_code")["fd_share"] for d, g in pool_shares.groupby("trade_date")}
    pool_flows = flows[flows["ts_code"].isin(pool)].groupby("trade_date")[["flow_share_yi", "flow_amt_yi"]].sum()
    base_day = next((d for d in calendar if d in by_day), None)
    members = list(by_day[base_day].index) if base_day else []
    base_total = float(by_day[base_day].sum()) if base_day else 0.0
    series = []
    for d in calendar:
        level = None
        day = by_day.get(d)
        if day is not None and base_total > 0 and all(m in day.index for m in members):
            level = round(100.0 * float(day[members].sum()) / base_total, 4)
        flow = pool_flows.loc[d] if d in flow_days and d in pool_flows.index else None
        series.append({
            "trade_date": d,
            "flow_share_yi": None if flow is None else round(float(flow.flow_share_yi), 4),
            "flow_amt_yi": None if flow is None else round(float(flow.flow_amt_yi), 4),
            "index_level": level,
        })
    return series


def _sector_of(index_name: str | None, etf_names: list[str]) -> str | None:
    if index_name:
        sector = tc._etf_sector(index_name)
        if sector:
            return sector
    return tc._etf_sector(etf_names[0]) if etf_names else None


def theme_board(window: dict[str, dict], meta: dict[str, dict], totals: dict[str, float], top: int = TOP_N) -> dict:
    groups: dict[str, dict] = {}
    for code, flow in window.items():
        info = meta.get(code)
        if not info or info["broad"]:
            continue
        g = groups.setdefault(info["key"], {
            "index_code": info["index_code"], "index_name": info["index_name"],
            "flow_share_yi": 0.0, "flow_amt_yi": 0.0, "total_share_yi": 0.0, "etfs": [],
        })
        amt = flow["flow_amt_yi"] or 0.0
        g["flow_share_yi"] += flow["flow_share_yi"]
        g["flow_amt_yi"] += amt
        g["total_share_yi"] += totals.get(code, 0.0)
        g["etfs"].append({"ts_code": code, "name": info["name"],
                          "flow_share_yi": round(flow["flow_share_yi"], 4), "flow_amt_yi": round(amt, 4)})
    rows = []
    for g in groups.values():
        g["etfs"].sort(key=lambda e: e["flow_amt_yi"])
        g["sector"] = _sector_of(g["index_name"], [e["name"] for e in g["etfs"]])
        for k in ("flow_share_yi", "flow_amt_yi", "total_share_yi"):
            g[k] = round(g[k], 4)
        rows.append(g)
    inflow = sorted((r for r in rows if r["flow_amt_yi"] > 0), key=lambda r: -r["flow_amt_yi"])[:top]
    for r in inflow:
        r["etfs"].reverse()
    outflow = sorted((r for r in rows if r["flow_amt_yi"] < 0), key=lambda r: r["flow_amt_yi"])[:top]
    sector_flows: dict[str, float] = {}
    for r in rows:
        if r["sector"]:
            sector_flows[r["sector"]] = sector_flows.get(r["sector"], 0.0) + r["flow_amt_yi"]
    return {"inflow": inflow, "outflow": outflow, "sector_flows": sector_flows}


def find_divergences(
    sector_flows: dict[str, float], sector_pct: dict[str, float | None], threshold: float = DIVERGENCE_AMT_YI,
) -> list[dict]:
    items = []
    for sector, amt in sector_flows.items():
        pct = sector_pct.get(sector)
        if pct is None:
            continue
        if amt <= -threshold and pct > 0:
            kind, text = "rise_redeem", f"{sector}板块涨{pct:+.2f}%，对应ETF净赎回{amt:.1f}亿"
        elif amt >= threshold and pct < 0:
            kind, text = "fall_subscribe", f"{sector}板块跌{pct:+.2f}%，对应ETF净申购+{amt:.1f}亿"
        else:
            continue
        items.append({"sector": sector, "kind": kind, "etf_flow_amt_yi": round(amt, 2),
                      "sector_pct_chg": pct, "text": text})
    return sorted(items, key=lambda i: -abs(i["etf_flow_amt_yi"]))


# ---------------- 组装 ----------------

def _load_json(name: str) -> dict:
    return json.loads((_DATA_DIR / name).read_text(encoding="utf-8"))


def _get_basic() -> pd.DataFrame:
    global _basic_cache
    if _basic_cache and time.time() - _basic_cache[0] < 86400:
        return _basic_cache[1]
    frame = tc.pro.fund_basic(market="E", fields="ts_code,name,benchmark,fund_type,list_date")
    _basic_cache = (time.time(), frame)
    return frame


def _sector_pct(trade_date: str, prev_date: str) -> dict[str, float | None]:
    stats = tc._build_sector_market_stats(
        tc._get_stock_daily_frame(trade_date), tc._get_stock_daily_frame(prev_date), tc._get_stock_list(),
    )
    return {k: v.get("sector_pct_chg") for k, v in stats.items() if not k.startswith("__")}


def _to_ts(code: str) -> str:
    return f"{code}.SH" if code.startswith("5") else f"{code}.SZ"


def build_review(requested: str) -> dict:
    with closing(db.get_conn()) as c:
        ready = _ready_days(c)
    # 缓存判断前置（2026-11-11）：结果只取决于 requested 与其前的已归档日集合；
    # 同进程重归档由 archive_day 清缓存，跨进程补档会改变集合 → 自然失效。
    cache_key = (requested, tuple(sorted(d for d in ready if d <= requested)))
    if cache_key in _review_cache:
        return _review_cache[cache_key]
    # 2026-12-22 L2 进化审：SingleFlight 合并并发冷算，防止连续刷新叠加多线程扫全表
    return _review_flight.do(
        cache_key,
        lambda: _build_review_uncached(requested, cache_key, ready),
    )


def _build_review_uncached(requested: str, cache_key: tuple, ready: set[str]) -> dict:
    if cache_key in _review_cache:
        return _review_cache[cache_key]
    with closing(db.get_conn()) as c:
        # 2026-12-09 L2 进化审 P1-1：明确加 BACKFILL_START 下界走主键范围扫描
        frame = pd.read_sql_query(
            "SELECT trade_date, ts_code, fd_share, close, amount FROM etf_share_daily "
            "WHERE trade_date >= ? AND trade_date <= ?",
            c, params=(BACKFILL_START, requested),
        )
    calendar = _trade_days(BACKFILL_START, requested)
    base = {"requested_date": requested, "gaps": [d for d in calendar[1:] if d not in ready]}
    if frame.empty:
        return {**base, "status": "unavailable", "trade_date": None,
                "detail": "ETF 份额档为空，等待收盘调度回填"}

    basic = _get_basic()
    basic = basic[basic["name"].astype(str).str.contains("ETF", case=False, na=False)]
    list_dates = {
        code: str(listed) for code, listed in zip(basic["ts_code"], basic["list_date"])
        if re.fullmatch(r"\d{8}", str(listed))   # 缺失 list_date 不得被当成上市首日
    }
    frame = frame[frame["ts_code"].isin(set(basic["ts_code"]))]
    flows, excluded, flow_days = compute_daily_flows(frame, calendar, list_dates)
    end = max((d for d in flow_days), default=None)
    if end is None:
        return {**base, "status": "unavailable", "trade_date": None, "detail": "可比交易日不足两日"}

    seed = _load_json("etf_index_seed.json")["map"]
    names = build_name_index(seed)
    equity = basic[basic["fund_type"].astype(str) == "股票型"]
    end_frame = frame[frame["trade_date"] == end].set_index("ts_code")
    meta, mapped_amt, total_amt, unmapped = {}, 0.0, 0.0, 0
    for r in equity.itertuples(index=False):
        key, index_code, index_name, source = resolve_index(r.ts_code, r.benchmark, seed, names)
        meta[r.ts_code] = {"name": r.name, "key": key, "index_code": index_code, "index_name": index_name,
                           "broad": tc._is_broad_market_etf(str(r.name), str(r.benchmark or "")),
                           "map_source": source}
        if r.ts_code in end_frame.index:
            amount = end_frame.at[r.ts_code, "amount"]
            amount = 0.0 if pd.isna(amount) else float(amount)
            total_amt += amount
            if source == "unmapped":
                unmapped += 1
            else:
                mapped_amt += amount
    totals = (end_frame["fd_share"] / 1e4).to_dict()

    themes, window_gaps = {}, {}
    for n in WINDOWS:
        table, gaps = window_sum(flows, flow_days, calendar, end, n)
        if gaps:
            window_gaps[str(n)] = gaps
        if n in (1, 5):
            board = theme_board(table, meta, totals) if table is not None else None
            themes[f"{n}d"] = board and {"inflow": board["inflow"], "outflow": board["outflow"]}
            if n == 1:
                sector_flows = board["sector_flows"] if board else {}

    huijin = _load_json("huijin_etf_2025ar.json")
    pool = [_to_ts(i["code"]) for i in huijin["items"]]
    one_day, _ = window_sum(flows, flow_days, calendar, end, 1)
    five_day, _ = window_sum(flows, flow_days, calendar, end, 5)
    members = [{
        "ts_code": ts, "name": item["name"], "holding_yi_share_2025ar": item["holding_yi_share"],
        "total_share_yi": round(totals.get(ts, 0.0), 4) if ts in totals else None,
        "flow_1d_yi": (one_day or {}).get(ts, {}).get("flow_share_yi"),
        "flow_5d_yi": (five_day or {}).get(ts, {}).get("flow_share_yi"),
    } for ts, item in zip(pool, huijin["items"])]

    prev = calendar[calendar.index(end) - 1]
    try:
        divergence = {"status": "ready", "threshold_yi": DIVERGENCE_AMT_YI,
                      "items": find_divergences(sector_flows, _sector_pct(end, prev))}
    except Exception as exc:
        logger.warning("etf_share_divergence_unavailable date=%s err=%s", end, exc)
        divergence = {"status": "unavailable", "threshold_yi": DIVERGENCE_AMT_YI, "items": []}

    window_days = calendar[-max(WINDOWS):]
    stale = end != requested
    # 2026-12-10 进化审 P1：excluded 口径对齐——原 count 统计的是整个回填区间的 listing/split
    # 剔除总数，items 却只截当日（≤50），前端「剔除 N 条假跳变」里的 N 与明细条数对不上。
    # 改为 count/today_count 与 items 同为当日口径，区间累计另以 total_count 披露。
    today_excluded = [e for e in excluded if e["trade_date"] == end]
    result = {
        **base,
        "status": "partial" if stale or any(d in base["gaps"] for d in window_days) else "ready",
        "trade_date": end,
        "stale": stale,
        "window_gaps": window_gaps,
        "coverage": {
            "mapped_amount_pct": round(100.0 * mapped_amt / total_amt, 1) if total_amt > 0 else None,
            "unmapped_count": unmapped,
        },
        "huijin": {
            "as_of": huijin["as_of"], "note": huijin["_note"], "members": members,
            "series": huijin_series(frame, flows, flow_days, calendar, pool),
        },
        "themes": themes,
        "divergence": divergence,
        "excluded": {
            "count": len(today_excluded),
            "today_count": len(today_excluded),
            "total_count": len(excluded),
            "items": today_excluded[:50],
        },
        "source": "tushare_fund_share",
    }
    _review_cache[cache_key] = result
    return result


@router.get("/market/etf-share-review")
def etf_share_review_endpoint(
    date: str = Query(None, description="YYYY-MM-DD，默认最近交易日"),
):
    try:
        requested = date.replace("-", "") if date else tc.resolve_trade_date(None)
        return build_review(requested)
    except Exception:
        logger.exception("ETF 份额复盘读取失败")
        return {"status": "unavailable", "trade_date": None, "detail": "ETF 份额复盘暂不可用"}
