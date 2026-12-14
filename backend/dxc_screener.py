"""打新底仓两层清单器：半年底仓池 + 每日便宜度分位（2026-10-24 拍板）。

第一层是底仓池：每年 5 月、9 月首个交易日重筛；半年度内首次成功运行补做。
两次重筛之间只因 ST 或分红缩水剔除。第二层是每日便宜度：PE/PB/股息率只在
自身 10 年历史内求分位，不做截面替代；股息率减中债 10Y 得到绝对利差锚。

入池硬条件沿用现行两清单交集：非ST、上市满1年、沪深主板、市值≥100亿、
PE_TTM>0、股息率≥4%、PE≤上证PE、PB≤上证PB（满足即 broad；≥1000亿为 core）。
另要求近5年连续分红且未缩水；取消行业席位去重，改为单行业最多5只。
有效历史不足5年（约1200交易日）标 insufficient，不进三区。周期行业只看 PB；
非周期取 PE/PB 分位较大值。中债失败允许≤5个交易日缓存，超期利差缺失。
旧的 jianqi/high_div 快照表保留只读，不迁移、不删除。
"""

from __future__ import annotations

import json
import logging
import math
import time
from contextlib import closing
from datetime import date, timedelta
from io import StringIO
from pathlib import Path

import pandas as pd
import requests

import tushare_client as tc
from db import ensure_columns, get_conn

logger = logging.getLogger(__name__)

# ---- 预注册参数（改动须重新拍板） ----
CORE_MIN_MV_YI = 1000.0
BROAD_MIN_MV_YI = 100.0
MIN_LIST_DAYS = 365           # 上市满一年
MIN_DV = 4.0                  # 现行简七股息率硬条件
MIN_HISTORY_ROWS = 1200       # 约5年；不足不参与三区
# 全市场快照逐列非空下限（实测 pb≈99%、pe_ttm≈70%、dv_ttm≈67%）
VALUATION_COVERAGE_FLOORS = {"pb": 0.95, "pe_ttm": 0.5, "dv_ttm": 0.5}
INDUSTRY_MAX_MEMBERS = 5
P_BUY = 20.0
P_RICH = 80.0
S_BUY = 1.0
BOND_FALLBACK_TRADES = 5
BOND_TIMEOUT_SECONDS = 90
BOND_RETRIES = 2              # 每季度窗口共3次请求
BOND_URL = "https://yield.chinabond.com.cn/cbweb-pbc-web/pbc/historyQuery"
BOND_ARCHIVE_PATH = Path(__file__).parent / "research/data/dxc_cheapness/cn10y_daily.csv"

CYCLICAL_INDUSTRIES = frozenset({
    "钢铁", "煤炭开采", "焦炭加工", "普钢", "特种钢", "铜", "铝", "铅锌", "黄金",
    "小金属", "水运", "港口", "石油开采", "石油加工", "化工原料", "化纤", "水泥",
    "玻璃", "工程机械", "汽车整车",
})

VIEW_POOL = "pool"

_CHANGE_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS dxc_changes (
  trade_date TEXT NOT NULL,
  view TEXT NOT NULL,
  symbol TEXT NOT NULL,
  name TEXT NOT NULL DEFAULT '',
  direction TEXT NOT NULL,
  detail TEXT DEFAULT '',
  updated_at TEXT NOT NULL,
  PRIMARY KEY (trade_date, view, symbol, direction)
)
"""

_POOL_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS dxc_pool (
  pool_id TEXT NOT NULL,
  rescreen_date TEXT NOT NULL,
  effective_from TEXT NOT NULL,
  effective_to TEXT,
  symbol TEXT NOT NULL,
  ts_code TEXT NOT NULL,
  name TEXT NOT NULL,
  industry TEXT NOT NULL DEFAULT '',
  tier TEXT NOT NULL,
  market TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'active',
  removed_at TEXT,
  PRIMARY KEY (pool_id, symbol)
)
"""

_METRIC_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS dxc_daily_metrics (
  trade_date TEXT NOT NULL,
  symbol TEXT NOT NULL,
  pe REAL, pb REAL, dv REAL, mv_yi REAL,
  pe_pct REAL, pb_pct REAL, dv_pct REAL,
  spread REAL, cheap_zone TEXT NOT NULL,
  cyclical INTEGER NOT NULL,
  div_warning TEXT,
  div_note TEXT,
  div_streak_5y INTEGER,
  PRIMARY KEY (trade_date, symbol)
)
"""


def _ensure_metric_table(conn) -> None:
    conn.execute(_METRIC_CREATE_SQL)
    ensure_columns(
        conn,
        "dxc_daily_metrics",
        {
            "div_warning": "TEXT",
            "div_note": "TEXT",
            "div_streak_5y": "INTEGER",
        },
    )

_BOND_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS dxc_bond_yield (
  date TEXT NOT NULL PRIMARY KEY,
  y10 REAL NOT NULL
)
"""

_META_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS dxc_pool_meta (
  key TEXT NOT NULL PRIMARY KEY,
  value TEXT NOT NULL
)
"""


# ---------------- 纯函数（单测入口） ----------------

def market_of(symbol: str) -> str | None:
    """底仓池板块归属：沪市主板 / 深市主板；其余（688/300/301/北交等）None。

    用 6 位代码前缀判：600/601/603/605→sh，000/001/002/003→sz。
    """
    if len(symbol) != 6 or not symbol.isdigit():
        return None
    if symbol[:3] in {"600", "601", "603", "605"}:
        return "sh"
    if symbol[:3] in {"000", "001", "002", "003"}:
        return "sz"
    return None


def _finite_or_none(value) -> float | None:
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _metrics_finite(r: dict) -> bool:
    """pe/pb/dv/total_mv 必须是有限数：NaN 是 truthy 且比较恒 False，会穿透全部阈值。"""
    try:
        return all(
            r.get(k) is not None and math.isfinite(float(r[k]))
            for k in ("pe", "pb", "dv", "total_mv")
        )
    except (KeyError, TypeError, ValueError):
        return False


def percentile_rank(history: list[float | None] | pd.Series, current: float | None) -> float | None:
    """当前值在自身历史中的百分位（0~100）；NaN/缺当前值返回 None。"""
    if current is None or not math.isfinite(float(current)):
        return None
    values = pd.Series(history, dtype="float64").dropna()
    values = values[values.map(lambda x: math.isfinite(x))]
    if values.empty:
        return None
    return round(float((values <= float(current)).mean() * 100), 2)


def history_sufficient(history: list[float | None] | pd.Series) -> bool:
    values = pd.Series(history, dtype="float64").dropna()
    return len(values) >= MIN_HISTORY_ROWS


def valuation_percentile(pe_pct: float | None, pb_pct: float | None,
                         cyclical: bool) -> float | None:
    if cyclical:
        return pb_pct
    if pe_pct is None or pb_pct is None:
        return None
    return max(pe_pct, pb_pct)


def cheap_zone(score: float | None, spread: float | None) -> str:
    if score is None:
        return "insufficient"
    if score >= P_RICH or (spread is not None and spread < 0):
        return "rich"
    if score <= P_BUY and (spread is None or spread >= S_BUY):
        return "buy"
    return "hold"


def build_pool(rows: list[dict], list_cutoff: str,
               pe_base: float | None = None, pb_base: float | None = None) -> list[dict]:
    """重筛统一池：合格票全入池，单行业按股息率降序最多5只。"""
    qualified = []
    for r in rows:
        if not pool_eligible_without_dividends(r, list_cutoff):
            continue
        if not valuation_passes(r, pe_base, pb_base):
            continue
        mv_yi = float(r["total_mv"]) / 10000.0
        if int(r.get("div_streak_5y") or 0) < 5:
            continue
        if r.get("div_warning") == "shrinking":
            continue
        if market_of(str(r["symbol"])) is None:
            continue
        qualified.append(r | {"tier": "core" if mv_yi >= CORE_MIN_MV_YI else "broad"})

    by_industry: dict[str, list[dict]] = {}
    for r in qualified:
        by_industry.setdefault(str(r.get("industry") or "其他"), []).append(r)
    out = []
    for industry in sorted(by_industry):
        members = sorted(by_industry[industry], key=lambda r: (-float(r["dv"]), r["symbol"]))
        for rank, r in enumerate(members[:INDUSTRY_MAX_MEMBERS], 1):
            out.append(r | {"industry_rank": rank})
    return out


def rescreen_period(td: date) -> tuple[str, str]:
    """当前池所属的预注册半年度：5/9 月首日起生效。"""
    if td.month >= 9:
        return f"{td.year}-09-01", f"{td.year + 1}-05-01"
    if td.month >= 5:
        return f"{td.year}-05-01", f"{td.year}-09-01"
    return f"{td.year - 1}-09-01", f"{td.year}-05-01"


def hard_exit_reason(name: str, div_warning: str | None) -> str | None:
    if "ST" in str(name).upper() or "退" in str(name):
        return "name_changed_st"
    if div_warning == "shrinking":
        return "dividend_shrinking"
    return None


def pool_eligible_without_dividends(r: dict, list_cutoff: str) -> bool:
    name = str(r.get("name") or "")
    return (
        not ("ST" in name.upper() or "退" in name)
        and str(r.get("list_date") or "") <= list_cutoff
        and _metrics_finite(r)
        and float(r["total_mv"]) >= BROAD_MIN_MV_YI * 10000
        and float(r["pe"]) > 0
        and float(r["dv"]) >= MIN_DV
        and market_of(str(r["symbol"])) is not None
    )


def valuation_passes(r: dict, pe_base: float | None, pb_base: float | None) -> bool:
    """重筛日保留现行指数估值上限；基准缺失时 fail-closed。"""
    if pe_base is None or pb_base is None or not (pe_base > 0 and pb_base > 0):
        return False
    return float(r["pe"]) <= pe_base and float(r["pb"]) <= pb_base


def _quarter_windows(start: str, end: str) -> list[tuple[str, str]]:
    cur = date.fromisoformat(start)
    stop = date.fromisoformat(end)
    windows = []
    # 单日查询直接返回，避免季度窗口循环永远不进入。
    if cur == stop:
        return [(start, end)]
    while cur < stop:
        qmonth = ((cur.month - 1) // 3) * 3 + 1
        qstart = cur.replace(month=qmonth, day=1)
        qend_month = qmonth + 3
        qend_year = qstart.year + (qend_month > 12)
        qend = qstart.replace(year=qend_year, month=(qend_month - 1) % 12 + 1)
        windows.append((qstart.isoformat(), min(qend, stop).isoformat()))
        cur = qend
    return windows


def parse_bond_yield_html(html: str) -> dict[str, float]:
    """解析中债历史页数据表，返回全部国债曲线交易日的 10Y 利率。"""
    for table in pd.read_html(StringIO(html)):
        # P1-5（2026-12-09）：优先接受标准 <thead> 直接生成的中文列名，
        # 再兼容无 <thead> 的首行表头或纯数字列名。
        direct_cols = {str(c).strip() for c in table.columns}
        if {"曲线名称", "日期", "10年"}.issubset(direct_cols):
            table = table.rename(columns=lambda c: str(c).strip())
        elif len(table) > 0:
            header = table.iloc[0]
            explicit_header = (
                str(header.iloc[0]).strip() == "曲线名称"
                and {"日期", "10年"}.issubset({str(v).strip() for v in header.iloc[1:]})
            )
            if explicit_header:
                for candidate in pd.read_html(StringIO(html), header=0):
                    if {"曲线名称", "日期", "10年"}.issubset(
                        {str(c).strip() for c in candidate.columns}
                    ):
                        table = candidate.rename(columns=lambda c: str(c).strip())
                        break
            elif str(table.columns[0]).strip() == "0":
                table = table.iloc[1:]
                table.columns = [
                    "曲线名称", "日期", "3月", "6月", "1年", "3年", "5年", "7年", "10年", "30年"
                ][:len(table.columns)]
            else:
                continue
        else:
            continue
        cols = {str(c).strip() for c in table.columns}
        if not {"曲线名称", "日期", "10年"}.issubset(cols):
            continue
        out: dict[str, float] = {}
        for _, r in table.iterrows():
            if str(r.get("曲线名称") or "").strip() != "中债国债收益率曲线":
                continue
            raw_date, raw_y10 = r.get("日期"), r.get("10年")
            if pd.isna(raw_date) or pd.isna(raw_y10):
                continue
            y10 = float(raw_y10)
            if not 0.0 < y10 < 10.0:
                raise RuntimeError(f"中债10Y数值异常: {y10}")
            out[str(raw_date)] = y10
        if out:
            return out
    raise RuntimeError("中债收益率表格结构不符合预期")


def fetch_bond_yields(start: str, end: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for wstart, wend in _quarter_windows(start, end):
        last_error: Exception | None = None
        for attempt in range(BOND_RETRIES + 1):
            try:
                resp = requests.get(
                    BOND_URL,
                    params={"qxId": "ycqx", "gjqx": "0",
                            "startDate": wstart, "endDate": wend},
                    timeout=BOND_TIMEOUT_SECONDS,
                    headers={"User-Agent": "Mozilla/5.0 GPGZT"},
                )
                resp.raise_for_status()
                out.update(parse_bond_yield_html(resp.text))
                last_error = None
                break
            except Exception as exc:
                last_error = exc
                if attempt < BOND_RETRIES:
                    time.sleep(1.5 * (attempt + 1))
        if last_error is not None:
            logger.warning("dxc_bond_fetch_failed window=%s~%s error=%s", wstart, wend, last_error)
    return out


def store_bond_yields(values: dict[str, float]) -> None:
    with closing(get_conn()) as conn:
        conn.execute(_BOND_CREATE_SQL)
        conn.executemany(
            "INSERT OR REPLACE INTO dxc_bond_yield(date,y10) VALUES (?,?)",
            values.items(),
        )
        conn.commit()


def seed_bond_yields_from_archive(archive_path: str | Path) -> int:
    """冷启动时只读本地中债历史档案；历史阶段不访问 Chinabond。"""
    frame = pd.read_csv(archive_path, dtype={"date": str})
    if not {"date", "y10"}.issubset(frame.columns):
        raise RuntimeError("中债历史档案缺 date/y10 列")
    values = {
        str(r.date): float(r.y10)
        for r in frame.dropna(subset=["date", "y10"]).itertuples(index=False)
        if 0.0 < float(r.y10) < 10.0
    }
    if not values:
        raise RuntimeError("中债历史档案无有效数据")
    latest = max(values)
    # P1-1（DXC 专项审查 2026-10-24）：档案新鲜度必须按运行当日判断，
    # 不能拿档案自身的 latest 当基准——2016 年档案在自己日历里永远是新鲜的。
    runtime_day = date.today().isoformat()
    fresh_dates = set(_recent_trade_dates(runtime_day, BOND_FALLBACK_TRADES))
    if latest not in fresh_dates:
        raise RuntimeError(f"中债历史档案过期: latest={latest}")
    store_bond_yields(values)
    return len(values)


def _bond_fetch_window(td_iso: str) -> tuple[str, str]:
    """计算中债增量抓取窗口：自动回补 45 天内的历史断洞；冷启动/超期拉近 14 天。"""
    td = date.fromisoformat(td_iso)
    with closing(get_conn()) as conn:
        conn.execute(_BOND_CREATE_SQL)
        row = conn.execute(
            "SELECT MAX(date) AS max_date FROM dxc_bond_yield WHERE date<=?",
            (td_iso,),
        ).fetchone()
    max_date_raw = row["max_date"] if row else None
    if not max_date_raw:
        return (td - timedelta(days=14)).isoformat(), td_iso
    max_dt = date.fromisoformat(str(max_date_raw))
    gap_days = (td - max_dt).days
    if gap_days <= 0:
        return td_iso, td_iso
    if gap_days <= 45:
        return (max_dt + timedelta(days=1)).isoformat(), td_iso
    return (td - timedelta(days=14)).isoformat(), td_iso


def ensure_bond_yield(td_iso: str) -> tuple[float | None, str | None, bool]:
    """增量抓当日中债10Y（兼自动补洞）；失败只回看最近5个已缓存交易日，不借更旧锚。

    返回 (y10, date, stale): stale=True 表示锚已过期（不在近5日内）。
    """
    with closing(get_conn()) as conn:
        conn.execute(_BOND_CREATE_SQL)
        cached = conn.execute("SELECT 1 FROM dxc_bond_yield LIMIT 1").fetchone()
    if cached is None and BOND_ARCHIVE_PATH.exists():
        try:
            seed_bond_yields_from_archive(BOND_ARCHIVE_PATH)
        except Exception:
            # P1-5（2026-12-09）：档案过期或异常只记日志，不提前放弃网络抓取。
            logger.warning("dxc_bond_archive_unavailable", exc_info=True)
    try:
        wstart, wend = _bond_fetch_window(td_iso)
        fetched = fetch_bond_yields(wstart, wend)
        if fetched:
            store_bond_yields(fetched)
    except Exception:
        logger.warning("dxc_bond_fetch_failed date=%s", td_iso, exc_info=True)

    with closing(get_conn()) as conn:
        conn.execute(_BOND_CREATE_SQL)
        rows = conn.execute(
            "SELECT date,y10 FROM dxc_bond_yield WHERE date<=? ORDER BY date DESC LIMIT ?",
            (td_iso, BOND_FALLBACK_TRADES),
        ).fetchall()
    if not rows:
        return None, None, True
    try:
        fresh_dates = set(_recent_trade_dates(td_iso, BOND_FALLBACK_TRADES))
    except Exception:
        logger.warning("dxc_trade_cal_unavailable date=%s", td_iso, exc_info=True)
        return None, None, True

    for row in rows:
        if str(row["date"]) in fresh_dates:
            return float(row["y10"]), str(row["date"]), False

    if rows:
        return float(rows[0]["y10"]), str(rows[0]["date"]), True
    return None, None, True


def _recent_trade_dates(td_iso: str, count: int) -> list[str]:
    compact = td_iso.replace("-", "")
    start = (pd.Timestamp(compact) - pd.Timedelta(days=count * 4 + 20)).strftime("%Y%m%d")
    frame = tc.pro.trade_cal(
        exchange="SSE", start_date=start, end_date=compact,
        is_open="1", fields="cal_date",
    )
    if frame is None or not len(frame):
        raise RuntimeError(f"交易日历不可用 window={start}~{compact}")
    values = sorted(str(v) for v in frame["cal_date"].tolist())[-count:]
    return [f"{v[:4]}-{v[4:6]}-{v[6:8]}" for v in values]


# ---------------- 数据获取与同步 ----------------

def fetch_market_rows(td_compact: str) -> tuple[list[dict], float, float]:
    """全市场快照行 + 上证估值基准（保留可空估值字段供池内硬事件与周期股日更）。"""
    from screener_base import ScanDataUnavailable, require_market_frame

    snap = tc.pro.daily_basic(
        trade_date=td_compact,
        fields="ts_code,close,pe_ttm,pb,dv_ttm,total_mv",
    )
    basic = tc.pro.stock_basic(
        exchange="", list_status="L",
        fields="ts_code,symbol,name,list_date,industry",
    )
    require_market_frame(snap, "DXC 全市场快照", positive=("close", "total_mv"))
    require_market_frame(basic, "DXC 股票信息", text=("name", "symbol", "list_date"))

    # P1-1（2026-12-09）：daily_basic 与 stock_basic(L) 对新股/退市股偶有数小时同步差，
    # 改为 98% 匹配覆盖率校验，不再因 1 只无关新股连坐阻塞全天。
    df = snap.merge(basic, on="ts_code", how="inner")
    if len(df) < len(snap) * 0.98:
        raise ScanDataUnavailable(
            f"DXC 股票信息覆盖不足: matched={len(df)}/{len(snap)}"
        )
    unmatched = sorted(set(snap["ts_code"]) - set(basic["ts_code"]))
    if unmatched:
        logger.info(
            "dxc_stock_basic_unmatched date=%s count=%d sample=%s",
            td_compact, len(unmatched), unmatched[:5],
        )

    # 逐列防上游掉数：亏损股无 pe_ttm、不分红无 dv_ttm 是业务空值（实测各约 30%），
    # 不能按四列全齐计——那样正常日也只有约 60%，闸恒关。
    total_rows = len(df)
    short = [
        f"{col}={df[col].notna().sum()}/{total_rows}<{floor:.0%}"
        for col, floor in VALUATION_COVERAGE_FLOORS.items()
        if df[col].notna().sum() < total_rows * floor
    ]
    if short:
        raise ScanDataUnavailable(f"DXC PE/PB/DV 覆盖率不足: {', '.join(short)}")

    # P0-3（2026-12-09）：不再在源头 dropna 丢掉亏损/停息票，否则池内 ST+亏损股
    # 会从硬事件检测和周期股日更中彻底隐身；入池筛选仍由 pool_eligible_without_dividends 把关。
    rows = []
    for _, r in df.iterrows():
        rows.append({
            "ts_code": str(r["ts_code"]),
            "symbol": str(r["symbol"]), "name": str(r["name"]),
            "industry": str(r.get("industry") or ""),
            "list_date": str(r.get("list_date") or ""),
            "pe": _finite_or_none(r.get("pe_ttm")),
            "pb": _finite_or_none(r.get("pb")),
            "dv": _finite_or_none(r.get("dv_ttm")),
            "total_mv": _finite_or_none(r.get("total_mv")),
        })
    return rows, *_index_valuation_base(td_compact)


def _fetch_history(ts_code: str, end_compact: str) -> pd.DataFrame:
    start = (pd.Timestamp(end_compact) - pd.Timedelta(days=3660)).strftime("%Y%m%d")
    frame = tc.pro.daily_basic(
        ts_code=ts_code,
        start_date=start,
        end_date=end_compact,
        fields="ts_code,trade_date,pe_ttm,pb,dv_ttm,total_mv",
    )
    if frame is None or "trade_date" not in frame.columns:
        raise RuntimeError(f"daily_basic 历史不可用: {ts_code}")
    return frame.sort_values("trade_date")


def _index_valuation_base(td_compact: str, lookback_days: int = 14) -> tuple[float, float]:
    """上证 PE_TTM/PB 基准；缺失或异常时抛错，不用空基准放宽入池。"""
    start = (pd.Timestamp(td_compact) - pd.Timedelta(days=lookback_days)).strftime("%Y%m%d")
    idx = tc.pro.index_dailybasic(
        ts_code="000001.SH", start_date=start, end_date=td_compact,
        fields="ts_code,trade_date,pe_ttm,pb",
    )
    if idx is None or not len(idx):
        raise RuntimeError(f"index_dailybasic 无数据 window={start}~{td_compact}")
    row = idx.sort_values("trade_date").iloc[-1]
    pe_base, pb_base = float(row["pe_ttm"]), float(row["pb"])
    if not (pe_base > 0 and pb_base > 0):
        raise RuntimeError(f"上证基准估值异常 pe={row['pe_ttm']} pb={row['pb']}")
    return pe_base, pb_base


def _metric_row(pool_row: dict, current: dict, history: pd.DataFrame,
                bond_y10: float | None) -> dict:
    cyclical = str(pool_row.get("industry") or "") in CYCLICAL_INDUSTRIES

    pe_history = history["pe_ttm"].dropna()
    pb_history = history["pb"].dropna()
    dv_history = history["dv_ttm"].dropna()

    pe_val = _finite_or_none(current.get("pe"))
    pb_val = _finite_or_none(current.get("pb"))
    dv_val = _finite_or_none(current.get("dv"))
    total_mv = _finite_or_none(current.get("total_mv"))

    pe_pct = percentile_rank(pe_history.tolist(), pe_val)
    pb_pct = percentile_rank(pb_history.tolist(), pb_val)
    dv_pct = percentile_rank(dv_history.tolist(), dv_val)

    score = None
    if cyclical:
        # 周期股盈利波动大，只用 PB 分位，不要求 PE/股息率历史齐全。
        if len(pb_history) >= MIN_HISTORY_ROWS:
            score = pb_pct
    else:
        # 非周期股同时比较 PE/PB；任一指标历史不足即不进入三区。
        pe_sufficient = len(pe_history) >= MIN_HISTORY_ROWS
        pb_sufficient = len(pb_history) >= MIN_HISTORY_ROWS
        if pe_sufficient and pb_sufficient:
            score = valuation_percentile(pe_pct, pb_pct, cyclical)

    spread = None if (bond_y10 is None or dv_val is None) else round(dv_val - bond_y10, 4)
    zone = cheap_zone(score, spread)
    return {
        "pe": pe_val, "pb": pb_val,
        "dv": dv_val, "mv_yi": None if total_mv is None else total_mv / 10000.0,
        "pe_pct": pe_pct, "pb_pct": pb_pct, "dv_pct": dv_pct,
        "spread": spread, "cheap_zone": zone, "cyclical": int(cyclical),
        "div_warning": current.get("div_warning"),
        "div_note": current.get("div_note"),
        "div_streak_5y": current.get("div_streak_5y"),
    }


def _first_trade_date_on_or_after(start: date) -> str:
    compact = start.strftime("%Y%m%d")
    frame = tc.pro.trade_cal(exchange="SSE", start_date=compact, end_date=compact, is_open="1")
    if frame is not None and len(frame):
        return start.isoformat()
    after = tc.pro.trade_cal(
        exchange="SSE",
        start_date=compact,
        end_date=(pd.Timestamp(start) + pd.Timedelta(days=30)).strftime("%Y%m%d"),
        is_open="1",
    )
    if after is None or not len(after):
        raise RuntimeError(f"交易日历不可用 window>={compact}")
    first = str(after.sort_values("cal_date").iloc[0]["cal_date"])
    return f"{first[:4]}-{first[4:6]}-{first[6:8]}"


def _current_pool(conn) -> list[dict]:
    conn.execute(_POOL_CREATE_SQL)
    rows = conn.execute(
        """SELECT p.* FROM dxc_pool p
           LEFT JOIN dxc_pool_meta m ON m.key='current_pool_id' AND m.value=p.pool_id
           WHERE m.value IS NOT NULL AND p.status='active'"""
    ).fetchall()
    return [dict(r) for r in rows]


def _pool_period_key(td: date) -> str:
    start, _end = rescreen_period(td)
    return start


def _store_pool(rows: list[dict], td: date, pool_id: str) -> None:
    with closing(get_conn()) as conn:
        conn.execute(_POOL_CREATE_SQL)
        conn.execute(_META_CREATE_SQL)
        conn.executemany(
            """INSERT OR REPLACE INTO dxc_pool
               (pool_id,rescreen_date,effective_from,effective_to,symbol,ts_code,
                name,industry,tier,market,status,removed_at)
               VALUES (?,?,?,NULL,?,?,?,?,?,?,'active',NULL)""",
            [(pool_id, td.isoformat(), td.isoformat(), r["symbol"], r.get("ts_code", ""),
              r["name"], r.get("industry") or "", r["tier"],
              market_of(str(r["symbol"])) or "") for r in rows],
        )
        conn.execute("INSERT OR REPLACE INTO dxc_pool_meta(key,value) VALUES ('current_pool_id',?)", (pool_id,))
        conn.execute("INSERT OR REPLACE INTO dxc_pool_meta(key,value) VALUES ('current_period',?)", (_pool_period_key(td),))
        conn.commit()


def _store_metrics(td_iso: str, metrics: list[tuple]) -> None:
    with closing(get_conn()) as conn:
        _ensure_metric_table(conn)
        conn.execute("DELETE FROM dxc_daily_metrics WHERE trade_date=?", (td_iso,))
        conn.executemany(
            """INSERT OR REPLACE INTO dxc_daily_metrics
               (trade_date,symbol,pe,pb,dv,mv_yi,pe_pct,pb_pct,dv_pct,spread,
                cheap_zone,cyclical,div_warning,div_note,div_streak_5y)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            metrics,
        )
        conn.commit()


def _store_sync_meta(td_iso: str, bond_stale: bool, period_key: str) -> None:
    """持久化最近一次日更的债券新鲜度与真实下次重筛交易日，避免读接口联网。"""
    _, next_cal = rescreen_period(date.fromisoformat(period_key))
    try:
        next_rescreen = _first_trade_date_on_or_after(date.fromisoformat(next_cal))
    except Exception:
        logger.warning("dxc_next_rescreen_trade_cal_failed cal=%s", next_cal, exc_info=True)
        next_rescreen = next_cal
    with closing(get_conn()) as conn:
        conn.execute(_META_CREATE_SQL)
        conn.executemany(
            "INSERT OR REPLACE INTO dxc_pool_meta(key,value) VALUES (?,?)",
            [
                ("latest_metrics_date", td_iso),
                ("latest_bond_stale", "1" if bond_stale else "0"),
                ("latest_next_rescreen", next_rescreen),
            ],
        )
        conn.commit()


def _apply_hard_exits(pool: list[dict], current_rows: list[dict], td_iso: str) -> int:
    by_symbol = {str(r["symbol"]): r for r in current_rows}
    exits = []
    for p in pool:
        current = by_symbol.get(str(p["symbol"]))
        if not current:
            continue
        reason = hard_exit_reason(str(current.get("name") or p["name"]), current.get("div_warning"))
        if reason:
            exits.append((p, reason))
    if not exits:
        return 0
    with closing(get_conn()) as conn:
        conn.execute(_CHANGE_CREATE_SQL)
        for p, reason in exits:
            conn.execute(
                """INSERT OR REPLACE INTO dxc_changes
                   (trade_date,view,symbol,name,direction,detail,updated_at)
                   VALUES (?,?,?,?,?,?,datetime('now','localtime'))""",
                (td_iso, VIEW_POOL, p["symbol"], p["name"], "out", reason),
            )
            conn.execute(
                "UPDATE dxc_pool SET status='removed', removed_at=? WHERE pool_id=? AND symbol=?",
                (td_iso, p["pool_id"], p["symbol"]),
            )
        conn.commit()
    return len(exits)


def sync_dxc(trade_date_compact: str | None = None) -> dict:
    """调度入口：必要重筛池 → 池间硬事件剔除 → 每日便宜度 → 中债增量。"""
    td = trade_date_compact or tc.resolve_trade_date(None, force=True)
    td_iso = f"{td[:4]}-{td[4:6]}-{td[6:8]}"
    td_date = date.fromisoformat(td_iso)
    rows, _pe_base, _pb_base = fetch_market_rows(td)
    cutoff = (pd.Timestamp(td) - pd.Timedelta(days=MIN_LIST_DAYS)).strftime("%Y%m%d")

    with closing(get_conn()) as conn:
        conn.execute(_META_CREATE_SQL)
        period = conn.execute("SELECT value FROM dxc_pool_meta WHERE key='current_period'").fetchone()
        pool = _current_pool(conn)

    period_key = _pool_period_key(td_date)
    rescreened = False
    enriched_by_symbol: dict[str, dict] = {}
    if period is None or str(period["value"]) != period_key or not pool:
        # P2-2（2026-12-09）：重筛拉分红前先过指数估值上限，避免浪费额度并精准化失败率分母。
        candidates = [
            r for r in rows
            if pool_eligible_without_dividends(r, cutoff)
            and valuation_passes(r, _pe_base, _pb_base)
        ]
        candidates, div_failed = _enrich_with_dividends(candidates, today=td_iso)

        # 分红接口空响应也计失败；超过 5% 说明池数据不完整，宁可整轮重试。
        if len(candidates) > 0 and div_failed / len(candidates) > 0.05:
            from screener_base import ScanDataUnavailable
            raise ScanDataUnavailable(
                f"DXC 分红接口失败率过高: {div_failed}/{len(candidates)} > 5%"
            )

        pool_rows = build_pool(candidates, cutoff, _pe_base, _pb_base)

        # 已有池重筛后腰斩通常是上游数据缺口，保留旧池并等待下一轮。
        if pool and len(pool_rows) < len(pool) * 0.5:
            from screener_base import ScanDataUnavailable
            raise ScanDataUnavailable(
                f"DXC 重筛池规模异常缩水: {len(pool_rows)} < {len(pool)} * 50%"
            )

        pool_id = f"{period_key}-{td_iso}"
        _store_pool(pool_rows, td_date, pool_id)
        with closing(get_conn()) as conn2:
            pool = _current_pool(conn2)
        enriched_by_symbol = {str(r["symbol"]): r for r in candidates}
        rescreened = True
        logger.info("dxc_rescreen date=%s candidates=%d div_failed=%d pool=%d",
                    td_iso, len(candidates), div_failed, len(pool_rows))
    else:
        symbols = {str(p["symbol"]) for p in pool}
        current_pool_rows = [r for r in rows if str(r["symbol"]) in symbols]
        current_pool_rows, div_failed = _enrich_with_dividends(current_pool_rows, today=td_iso)
        if div_failed > 0:
            logger.warning(
                "dxc_daily_dividend_enrich_partial_failed date=%s failed=%d/%d",
                td_iso, div_failed, len(current_pool_rows),
            )
        _apply_hard_exits(pool, current_pool_rows, td_iso)
        enriched_by_symbol = {str(r["symbol"]): r for r in current_pool_rows}
        with closing(get_conn()) as conn:
            pool = _current_pool(conn)

    bond_y10, bond_date, bond_stale = ensure_bond_yield(td_iso)
    # P0-2（2026-12-09）：锚超期（>5个交易日）严禁穿透进利差计算，严格退化为 spread=None。
    effective_bond_y10 = None if bond_stale else bond_y10
    metric_rows = []
    histories: dict[str, pd.DataFrame] = {}
    by_symbol = {str(r["symbol"]): r for r in rows}
    by_symbol.update(enriched_by_symbol)
    for p in pool:
        current = by_symbol.get(str(p["symbol"]))
        if not current:
            continue
        try:
            hist = histories.get(str(p["ts_code"]))
            if hist is None:
                hist = _fetch_history(str(p["ts_code"]), td)
                histories[str(p["ts_code"])] = hist
            metric = _metric_row(p, current, hist, effective_bond_y10)
        except Exception:
            logger.warning("dxc_metric_failed symbol=%s", p["symbol"], exc_info=True)
            continue
        metric_rows.append((
            td_iso, p["symbol"], metric["pe"], metric["pb"], metric["dv"],
            metric["mv_yi"], metric["pe_pct"], metric["pb_pct"],
            metric["dv_pct"], metric["spread"], metric["cheap_zone"],
            metric["cyclical"], metric["div_warning"], metric["div_note"],
            metric["div_streak_5y"],
        ))

    # P1-3（2026-12-09）：日更指标覆盖率闸门，防止上游限频把当日快照清空成残表。
    if pool and len(metric_rows) < math.ceil(len(pool) * 0.9):
        from screener_base import ScanDataUnavailable
        raise ScanDataUnavailable(
            f"DXC 每日指标覆盖不足: {len(metric_rows)}/{len(pool)}"
        )

    _store_metrics(td_iso, metric_rows)
    _store_sync_meta(td_iso, bond_stale, period_key)

    result = {"date": td_iso, "total": len(metric_rows), "added": sum(
        1 for r in metric_rows if r[10] == "buy")}
    if rescreened:
        result["rescreened"] = True
    if bond_y10 is not None:
        result["bond_y10"], result["bond_date"], result["bond_stale"] = bond_y10, bond_date, bond_stale
    logger.info("dxc_synced date=%s pool=%d metrics=%d rescreened=%s",
                td_iso, len(pool), len(metric_rows), rescreened)
    return result


def get_dxc_overview(limit_changes: int = 30) -> dict:
    """API 读：当前池 + 最新每日便宜度 + 中债锚与硬事件（纯本地只读不联网）。"""
    with closing(get_conn()) as conn:
        for sql in (_POOL_CREATE_SQL, _BOND_CREATE_SQL, _CHANGE_CREATE_SQL, _META_CREATE_SQL):
            conn.execute(sql)
        _ensure_metric_table(conn)
        latest = conn.execute("SELECT MAX(trade_date) FROM dxc_daily_metrics").fetchone()[0]
        if not latest:
            return {"date": None, "pool": [], "bond_y10": None, "bond_date": None,
                    "bond_stale": True, "next_rescreen": None, "changes": []}
        rows = conn.execute(
            """SELECT p.symbol,p.name,p.industry,p.tier,p.market,m.*
               FROM dxc_pool p
               JOIN dxc_pool_meta meta ON meta.key='current_pool_id' AND meta.value=p.pool_id
               LEFT JOIN dxc_daily_metrics m ON m.trade_date=? AND m.symbol=p.symbol
               WHERE p.status='active'
               ORDER BY CASE m.cheap_zone WHEN 'buy' THEN 1 WHEN 'hold' THEN 2 WHEN 'rich' THEN 3 ELSE 4 END, m.pe_pct, m.pb_pct, p.symbol""",
            (latest,),
        ).fetchall()
        bond = conn.execute(
            "SELECT date,y10 FROM dxc_bond_yield WHERE date<=? ORDER BY date DESC LIMIT 1",
            (latest,),
        ).fetchone()
        changes = [dict(r) for r in conn.execute(
            """SELECT trade_date,view,symbol,name,direction,detail FROM dxc_changes
               WHERE view=? ORDER BY trade_date DESC,symbol LIMIT ?""",
            (VIEW_POOL, limit_changes),
        ).fetchall()]
        meta_rows = conn.execute("SELECT key,value FROM dxc_pool_meta").fetchall()
    meta = {str(r["key"]): str(r["value"]) for r in meta_rows}
    pool = []
    for r in rows:
        d = dict(r)
        d.pop("trade_date", None)
        d["cyclical"] = bool(d.get("cyclical"))
        pool.append(d)

    latest_dt = date.fromisoformat(latest)
    if meta.get("latest_metrics_date") == latest and meta.get("latest_next_rescreen"):
        next_rescreen = meta["latest_next_rescreen"]
    else:
        period_anchor = date.fromisoformat(meta["current_period"]) if meta.get("current_period") else latest_dt
        _, next_rescreen = rescreen_period(period_anchor)

    bond_y10 = float(bond["y10"]) if bond else None
    bond_date = str(bond["date"]) if bond else None
    # P1-2（2026-12-09）：读接口纯本地判定，优先用 sync_dxc 落库的精确交易日结论，
    # 旧库兜底用自然日<=10天近似（覆盖周末+节假日），不再同步打远程 Tushare。
    if bond_date is None:
        bond_stale = True
    elif meta.get("latest_metrics_date") == latest and meta.get("latest_bond_stale") in ("0", "1"):
        bond_stale = meta["latest_bond_stale"] == "1"
    else:
        bond_stale = (latest_dt - date.fromisoformat(bond_date)).days > 10

    return {
        "date": latest, "pool": pool,
        "bond_y10": bond_y10, "bond_date": bond_date, "bond_stale": bond_stale,
        "next_rescreen": next_rescreen, "changes": changes,
    }


# NOTE：直接跑脚本入口在文件末尾（原位置在 _enrich_with_dividends 定义之前，
# 脚本模式下函数未定义被 except 静默吞——分红标注全部丢失，2026-10-17 审查修）


# ---------------- 分红持续性（2026-10-13 联审 B 案） ----------------

_DIVIDEND_CACHE_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS dxc_dividend_cache (
  ts_code TEXT NOT NULL PRIMARY KEY,
  div_rows_json TEXT NOT NULL DEFAULT '[]',
  updated_at TEXT NOT NULL
)
"""

# 特别分红判定阈值（预注册参数）
SPECIAL_DIV_SINGLE_RATIO = 3.0  # 近12个月实付分红超前3完整年均值3倍

# 分红缓存 TTL（2026-10-17 审查修复）：原实现缓存命中永不再拉——分红公告
# （尤其年报季）永不进入三分法判定，shrinking/special/growing 标注逐渐失真。
# 30 天过期：慢变量口径下标注滞后≤30天，日均重拉≈清单规模/30 次 tushare 调用。
DIVIDEND_CACHE_TTL_DAYS = 30


def dividend_persistence(div_rows: list[dict], today: str = "") -> dict:
    """分红持续性三分法（2026-10-14 联审定稿；2026-12-09 P0-1 清洗与完整年加固）。

    输入行字段：end_date(YYYYMMDD), cash_div_tax(每股税前元), ex_date(除权日),
    div_proc(可选，存在时只认 '实施'), stk_div(可选，每股送转股数用于前复权)。
    年度归组按 end_date 前4位（中期+年末已合并，同一 (end_date, ex_date) 去重）。

    **完整年**（2026-12-09 修复中报满90天误杀）：
    - 条件(a)：该财年已含年报分红（end_date=YYYY1231）且年报除权日距今 > 90 天；
    - 条件(b)：或该财年为过去财年（year < today.year）且当前已过次年年报除权季
      （today >= (year+1)-09-01），确保仅发中报、年报真停发的公司会在 9 月重筛被识破，
      同时绝不把当年进行中的中报误判为完整年。

    三态（优先级递减）：
    - div_warning='shrinking'：最新完整年 < 前3完整年均×0.7
    - div_warning='special'：最近12个月按 ex_date 实付合计 > 前3完整年均×3
    - div_note='growing'：最新完整年 > 前3完整年均×2.0

    完整年<2 → 全部返回 None（空白优于误导）。
    """
    NONE_RESULT = {
        "div_streak_5y": None, "div_3y_avg": None,
        "div_warning": None, "div_note": None,
    }
    if not div_rows:
        return dict(NONE_RESULT)

    today_dt = date.fromisoformat(today) if today else date.today()
    complete_cutoff = today_dt - timedelta(days=90)

    # P0-1（2026-12-09）：Tushare dividend 同一笔分红同时返回预案/预披露/股东大会通过/实施
    # 多行（且部分预案也带 ex_date），存在 div_proc 时严格只认「实施」并按 (end_date, ex_date) 去重。
    has_div_proc = any(str(r.get("div_proc") or "").strip() for r in div_rows)
    cleaned: list[dict] = []
    seen_keys: set[tuple[str, str]] = set()
    for row in div_rows:
        if has_div_proc and str(row.get("div_proc") or "").strip() != "实施":
            continue
        end_raw = str(row.get("end_date") or "").strip()
        if not _valid_compact_date(end_raw):
            continue
        ex_raw = str(row.get("ex_date") or "").strip()
        ex_valid = _valid_compact_date(ex_raw)
        if has_div_proc and not ex_valid:
            continue
        amount = _finite_or_none(row.get("cash_div_tax")) or 0.0
        stk_div = _finite_or_none(row.get("stk_div")) or 0.0
        if not (amount > 0 or stk_div > 0):
            continue
        dedup_key = (end_raw, ex_raw if ex_valid else "", round(amount, 6), round(stk_div, 6))
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        cleaned.append({
            "end_date": end_raw,
            "ex_date": ex_raw if ex_valid else "",
            "cash_div_tax": amount,
            "stk_div": max(0.0, stk_div),
        })

    if not cleaned:
        return dict(NONE_RESULT)

    # P2-1（2026-12-09）：按送转股 stk_div 折算到最新股本（前复权每股分红），
    # 防止 10 送 10 拆股让次年每股现金腰斩被误判为 shrinking。
    cleaned.sort(
        key=lambda r: (r["ex_date"] or r["end_date"], r["end_date"]),
        reverse=True,
    )
    cum_factor = 1.0
    adjusted_rows: list[dict] = []
    for item in cleaned:
        if item["stk_div"] > 0:
            cum_factor *= (1.0 + item["stk_div"])
        if item["cash_div_tax"] > 0:
            adjusted_rows.append({
                **item,
                "adj_cash": item["cash_div_tax"] / cum_factor,
            })

    if not adjusted_rows:
        return dict(NONE_RESULT)

    by_year: dict[str, dict] = {}
    for item in adjusted_rows:
        end_raw = item["end_date"]
        year = end_raw[:4]
        entry = by_year.setdefault(
            year, {"amount": 0.0, "last_ex": "", "annual_ex": ""}
        )
        entry["amount"] += item["adj_cash"]
        ex_raw = item["ex_date"]
        if ex_raw:
            if ex_raw > entry["last_ex"]:
                entry["last_ex"] = ex_raw
            if end_raw.endswith("1231") and ex_raw > entry["annual_ex"]:
                entry["annual_ex"] = ex_raw

    all_years = sorted(by_year, reverse=True)

    # 近5年连续性（含未完整年——有实付分红就算）
    streak = 0
    check_year = int(all_years[0])
    for _ in range(5):
        if str(check_year) in by_year:
            streak += 1
            check_year -= 1
        else:
            break

    # 完整年列表：已含年报且除权满90天，或过去财年已过次年 9 月年报除权季
    complete_years = []
    for year in all_years:
        year_int = int(year)
        annual_ex = by_year[year]["annual_ex"]
        last_ex = by_year[year]["last_ex"]
        is_complete = False
        if annual_ex:
            ex_dt = _safe_date(annual_ex, today_dt)
            if ex_dt < complete_cutoff:
                is_complete = True
        elif last_ex and year_int < today_dt.year and today_dt >= date(year_int + 1, 9, 1):
            is_complete = True
        if is_complete:
            complete_years.append(year)

    # 完整年<2 → 不标注
    if len(complete_years) < 2:
        return {"div_streak_5y": streak, "div_3y_avg": None,
                "div_warning": None, "div_note": None}

    latest_year = complete_years[0]
    latest = by_year[latest_year]["amount"]

    # 前3完整年（从 latest_year 往回3个自然年，含0分红年计0）
    prev3_years = []
    for offset in (1, 2, 3):
        y = str(int(latest_year) - offset)
        prev3_years.append(by_year.get(y, {"amount": 0.0})["amount"])
    avg_prev3 = sum(prev3_years) / 3

    # 近3年均值（展示用，按完整年优先，不足时补最新年）
    recent_3 = complete_years[:3] if len(complete_years) >= 3 else all_years[:3]
    div_3y_avg = round(sum(by_year[y]["amount"] for y in recent_3) / len(recent_3), 4) if recent_3 else None

    div_warning = None
    div_note = None

    if avg_prev3 > 0 and latest < avg_prev3 * 0.7:
        div_warning = "shrinking"
    else:
        # 最近12个月按 ex_date 实付合计（使用同一去重+复权后的实施行，与 avg_prev3 同口径）
        twelve_months_ago = today_dt - timedelta(days=365)
        recent_12m = sum(
            item["adj_cash"]
            for item in adjusted_rows
            if item["ex_date"]
            and twelve_months_ago <= _safe_date(item["ex_date"], today_dt) <= today_dt
        )
        if avg_prev3 > 0 and recent_12m > avg_prev3 * SPECIAL_DIV_SINGLE_RATIO:
            div_warning = "special"
        elif avg_prev3 > 0 and latest > avg_prev3 * 2.0:
            div_note = "growing"

    return {
        "div_streak_5y": streak,
        "div_3y_avg": div_3y_avg,
        "div_warning": div_warning,
        "div_note": div_note,
    }


def _safe_date(compact: str, fallback: date) -> date:
    """YYYYMMDD → date；畸形返回远小值使其不进12月窗。"""
    try:
        return date(int(compact[:4]), int(compact[4:6]), int(compact[6:8]))
    except (ValueError, IndexError):
        return date(1990, 1, 1)


def _valid_compact_date(compact: str) -> bool:
    """严格 YYYYMMDD 8位数字且可解析为合法日期（'nan'/'None'/空/短串全 False）。"""
    s = str(compact or "").strip()
    if len(s) != 8 or not s.isdigit():
        return False
    try:
        date(int(s[:4]), int(s[4:6]), int(s[6:8]))
        return True
    except ValueError:
        return False


def _fetch_dividend_history(ts_code: str, force: bool = False) -> tuple[list[dict], bool]:
    """tushare dividend 明细（带缓存表，API 限频防护）。

    返回 (rows, failed): failed=True 表示接口异常或空响应，不应缓存。
    """
    with closing(get_conn()) as conn:
        conn.execute(_DIVIDEND_CACHE_CREATE_SQL)
        if not force:
            row = conn.execute(
                "SELECT div_rows_json FROM dxc_dividend_cache "
                "WHERE ts_code=? AND updated_at >= datetime('now','localtime',?)",
                (ts_code, f"-{DIVIDEND_CACHE_TTL_DAYS} days"),
            ).fetchone()
            if row:
                try:
                    cached_rows = json.loads(row["div_rows_json"] or "[]")
                    # P0-1（2026-12-09）：旧缓存缺少 div_proc 字段，自动失效重拉以自愈。
                    if cached_rows and isinstance(cached_rows, list) and "div_proc" in cached_rows[0]:
                        return cached_rows, False
                except (json.JSONDecodeError, TypeError):
                    pass
    try:
        df = tc.pro.dividend(
            ts_code=ts_code,
            fields="ts_code,end_date,ann_date,div_proc,stk_div,cash_div_tax,ex_date",
        )
        if df is None or len(df) == 0:
            return [], True
        rows = [
            {
                "end_date": str(r.get("end_date") or ""),
                "div_proc": str(r.get("div_proc") or ""),
                "stk_div": _finite_or_none(r.get("stk_div")) or 0.0,
                "cash_div_tax": _finite_or_none(r.get("cash_div_tax")) or 0.0,
                "ex_date": str(r.get("ex_date") or ""),
            }
            for _, r in df.iterrows()
        ]
    except Exception:
        logger.warning("dxc_dividend_fetch_failed code=%s", ts_code, exc_info=True)
        return [], True

    with closing(get_conn()) as conn:
        conn.execute(_DIVIDEND_CACHE_CREATE_SQL)
        conn.execute(
            "INSERT OR REPLACE INTO dxc_dividend_cache (ts_code, div_rows_json, updated_at) VALUES (?, ?, datetime('now','localtime'))",
            (ts_code, json.dumps(rows, ensure_ascii=False)),
        )
        conn.commit()
    return rows, False


def _enrich_with_dividends(rows: list[dict], today: str = "") -> tuple[list[dict], int]:
    """给底仓候选/池内行附加分红持续性字段（就地写回）。

    返回 (rows, failed_count): 失败计数供 sync_dxc 做 5% 完整性校验。
    """
    failed = 0
    for r in rows:
        ts_code = r.get("ts_code") or ""
        if not ts_code:
            continue
        div_rows, fetch_failed = _fetch_dividend_history(ts_code)
        if fetch_failed:
            failed += 1
            continue
        if not div_rows:
            continue
        result = dividend_persistence(div_rows, today=today)
        r["div_streak_5y"] = result["div_streak_5y"]
        r["div_3y_avg"] = result["div_3y_avg"]
        r["div_warning"] = result["div_warning"]
        r["div_note"] = result["div_note"]
    return rows, failed


if __name__ == "__main__":
    print(json.dumps(sync_dxc(), ensure_ascii=False, indent=1))
