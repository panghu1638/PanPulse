"""1 分钟线盘后归档（2026-11-20 任务 vwap-fade-forward-validation）。

东财 trends2 只保留约 5 个交易日，分时研究要积累前向样本只能每日落库。
宇宙 = 固定研究样本（md5 取 1/10 全市场，确定性、与行情无关，防挑样）∪ 自选股。

源：东财 trends2（一次拿 5 日窗，可补齐窗内漏归档日）→ 腾讯 minute（仅当日）兜底；
tushare stk_mins 限频 1次/小时不用。bars 行 = [HH:MM, 收, 高, 低, 量(手), 额(元)]，
09:30 集合竞价并入 09:31（与通达信分时一致）。
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import logging
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from db import get_conn

logger = logging.getLogger(__name__)

CN_TZ = ZoneInfo("Asia/Shanghai")
SAMPLE_MOD = 10              # 研究样本 = md5(代码) % 10 == 0（2026-11-20 预注册，改了=新样本）
MIN_LISTED_DAYS = 180        # 上市满 180 自然日（约 120 交易日）
COVERAGE_FLOOR = 0.8         # 最新交易日研究样本覆盖率下限，低于记调度健康失败
WINDOW_DAYS = 5              # 东财 trends2 窗口
FETCH_WORKERS = 3
FETCH_PAUSE = 0.2
BREAKER_STREAK = 30          # 同源连败即本轮熔断
HEALTH_CHAIN = "minute_archive"
START_MINUTE = 17 * 60       # 17:00 后（tushare 日线发布后，账本重放需要）
RETRY_SECONDS = 1200
# 2026-12-10 修复：腾讯 minute 累计量单位因板而异——主板/创业板返回「手」（amount/(vol·price)≈100），
# 科创板 688 返回「股」（≈1.0；生产库 minute_bar_archive 全量扫描 644/644 行实证）。旧逻辑写死
# 「手」使科创板均价缩水 100 倍（vwap_fade_signals dev_pct 假偏离 +104%）。不按代码前缀硬编码
# （防 689 等特殊板再中招），按物理量纲整体判定：中位比率落在 [0.5, 2.0] 即「股」，否则「手」。
SHARES_RATIO_RANGE = (0.5, 2.0)


# ---------------- 研究样本 ----------------

def in_research_sample(code: str) -> bool:
    return int(hashlib.md5(str(code).encode()).hexdigest(), 16) % SAMPLE_MOD == 0


def research_universe(basic_rows, trade_date_iso: str) -> list[str]:
    """stock_basic 行（ts_code/name/list_date）→ 当日研究样本 6 位代码（升序）。"""
    cutoff = (date.fromisoformat(trade_date_iso) - timedelta(days=MIN_LISTED_DAYS)).strftime("%Y%m%d")
    out = []
    for r in basic_rows:
        ts_code, name = str(r.get("ts_code") or ""), str(r.get("name") or "")
        code = ts_code.split(".")[0]
        if not code or ts_code.endswith(".BJ") or "ST" in name.upper() or "退" in name:
            continue
        if str(r.get("list_date") or "99999999") > cutoff:
            continue
        if in_research_sample(code):
            out.append(code)
    return sorted(out)


def load_research_universe(trade_date_iso: str) -> list[str]:
    import tushare_client as tc

    df = tc.pro.stock_basic(exchange="", list_status="L", fields="ts_code,name,list_date")
    return research_universe(df.to_dict("records"), trade_date_iso)


# ---------------- 解析 ----------------

def merge_auction(bars: list[list]) -> list[list]:
    """09:30 竞价行并入 09:31：量额相加、高低取并、价取 09:31。"""
    if len(bars) >= 2 and bars[0][0] == "09:30":
        a, b = bars[0], bars[1]
        hi = max(x for x in (a[2], b[2]) if x is not None) if (a[2] is not None or b[2] is not None) else None
        lo = min(x for x in (a[3], b[3]) if x is not None) if (a[3] is not None or b[3] is not None) else None
        return [[b[0], b[1], hi, lo, a[4] + b[4], a[5] + b[5]]] + bars[2:]
    return bars


def parse_em_trends(lines: list[str]) -> dict[str, list[list]]:
    """东财 trends2 行 "日期 时间,开,收,高,低,量(手),额(元),均价" → {ISO日期: bars}。"""
    days: dict[str, list[list]] = {}
    for line in lines:
        parts = str(line).split(",")
        if len(parts) < 7 or " " not in parts[0]:
            continue
        day, hhmm = parts[0].split(" ")
        try:
            bar = [hhmm, float(parts[2]), float(parts[3]), float(parts[4]),
                   float(parts[5]), float(parts[6])]
        except ValueError:
            continue
        days.setdefault(day, []).append(bar)
    return {d: merge_auction(b) for d, b in days.items()}


def tx_vol_is_shares(samples) -> bool:
    """按物理量纲判定一组 (price, vol, amount) 的量单位：True=股，False=手。

    取全部 price>0 且 vol>0 且 amount>0 行的 ratio = amount / (vol·price) 中位数：股口径 ≈1.0、
    手口径 ≈100。落在 SHARES_RATIO_RANGE 判「股」，否则（含无有效行，如停牌零量）默认「手」。
    samples 可为原始累计行或差分行（分子分母同单位，比率不变）；必须整组判定一次，
    不能逐行判，防 09:30 竞价或异常单行误判。
    """
    ratios = sorted(a / (v * p) for p, v, a in samples if p > 0 and v > 0 and a > 0)
    return bool(ratios) and SHARES_RATIO_RANGE[0] <= statistics.median(ratios) <= SHARES_RATIO_RANGE[1]


def parse_tx_minute(rows: list[str]) -> list[list]:
    """腾讯 minute 行 "HHMM 价 累计量 累计额(元)" → bars（差分还原逐分钟；无高低价）。

    2026-11-20 600519 实测：0930=235 手、0931=1346 手 = 235 + 东财 0931 的 1111 手，
    量额为当日累计值。15:00 之后的盘后行丢弃。
    2026-12-10 修复：累计量主板/创业板为「手」、科创板为「股」（tx_vol_is_shares 全量行
    整体判定一次）；「股」口径差分后 /100 归一，保证入库契约 bar[4] 恒为「手」。
    """
    ticks: list[tuple[str, float, float, float]] = []
    for line in rows:
        parts = str(line).split()
        if len(parts) < 4:
            continue
        hhmm = f"{int(parts[0]):04d}"
        t = f"{hhmm[:2]}:{hhmm[2:]}"
        if not ("09:30" <= t <= "15:00"):
            continue
        try:
            price, cum_v, cum_a = float(parts[1]), float(parts[2]), float(parts[3])
        except ValueError:
            continue
        ticks.append((t, price, cum_v, cum_a))
    unit_shares = 1.0 if tx_vol_is_shares((p, v, a) for _, p, v, a in ticks) else 100.0
    bars: list[list] = []
    prev_v = prev_a = 0.0
    for t, price, cum_v, cum_a in ticks:
        # 原始量 × 每单位股数 ÷ 100 = 手（主板 ×100/100 原值不变，科创板 ×1/100 归一）
        bars.append([t, price, None, None,
                     max(cum_v - prev_v, 0.0) * unit_shares / 100.0, max(cum_a - prev_a, 0.0)])
        prev_v, prev_a = cum_v, cum_a
    return merge_auction(bars)


# ---------------- 取数（可注入） ----------------

def fetch_em(code: str) -> dict[str, list[list]]:
    import stock_indicators

    payload = stock_indicators._fetch_trends(code)
    lines = ((payload or {}).get("data") or {}).get("trends") or []
    out = parse_em_trends(lines)
    if not out:
        raise ValueError("empty em trends")
    return out


def fetch_tx(code: str) -> tuple[str, list[list]]:
    import emhttp
    import stock_indicators

    tx_symbol = stock_indicators._stock_to_tx_symbol(code)
    payload = emhttp.get_tx_minute_json(tx_symbol, timeout=8)
    node = ((payload or {}).get("data") or {}).get(tx_symbol) or {}
    inner = node.get("data") or {}
    compact = str(inner.get("date") or "")
    bars = parse_tx_minute(inner.get("data") or [])
    if not bars or len(compact) != 8:
        raise ValueError("empty tx minute")
    return f"{compact[:4]}-{compact[4:6]}-{compact[6:]}", bars


# ---------------- 存取 ----------------

def store_bars(conn, trade_date: str, code: str, source: str, bars: list[list]) -> None:
    blob = gzip.compress(json.dumps(bars, separators=(",", ":")).encode())
    conn.execute(
        """INSERT OR REPLACE INTO minute_bar_archive
           (trade_date, code, source, bar_count, bars, archived_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (trade_date, code, source, len(bars), blob, datetime.now(CN_TZ).isoformat(timespec="seconds")),
    )


def load_day(conn, trade_date: str) -> dict[str, list[list]]:
    rows = conn.execute(
        "SELECT code, bars FROM minute_bar_archive WHERE trade_date=?", (trade_date,),
    ).fetchall()
    return {r[0]: json.loads(gzip.decompress(r[1])) for r in rows}


def archived_codes(conn, trade_date: str) -> set[str]:
    return {r[0] for r in conn.execute(
        "SELECT code FROM minute_bar_archive WHERE trade_date=?", (trade_date,),
    ).fetchall()}


# ---------------- 归档一轮 ----------------

def archive_round(trade_dates: list[str], universe: list[str], research: set[str], today_iso: str,
                  fetch_em=fetch_em, fetch_tx=fetch_tx) -> dict[str, dict]:
    """对 trade_dates（ISO）补齐 universe 的缺档；返回每日 {archived, research_total, coverage}。"""
    with closing(get_conn()) as conn:
        have = {d: archived_codes(conn, d) for d in trade_dates}
    todo = {c: [d for d in trade_dates if c not in have[d]] for c in universe}
    todo = {c: ds for c, ds in todo.items() if ds}

    # 源级熔断（2026-11-20 首轮上线实测：东财限流 + 腾讯 minute 整域 501，逐票硬打 1000+ 次
    # 只会延长封锁）：同源连败 BREAKER_STREAK 次即本轮停用该源，下一轮（20 分钟后）再探
    streak = {"em": 0, "tx": 0}
    lock = threading.Lock()

    def _call(src: str, fn, code: str):
        with lock:
            if streak[src] >= BREAKER_STREAK:
                raise RuntimeError(f"{src}_breaker_open")
        try:
            out = fn(code)
        except Exception:
            with lock:
                streak[src] += 1
            raise
        with lock:
            streak[src] = 0
        return out

    def one(code: str) -> list[tuple[str, str, list]]:
        need, got = todo[code], []
        try:
            days = _call("em", fetch_em, code)
            got = [(d, "em", days[d]) for d in need if days.get(d)]
        except Exception as exc:
            logger.info("minute_archive_em_failed code=%s err=%s", code, exc)
        if today_iso in need and not any(d == today_iso for d, _, _ in got):
            try:
                day, bars = _call("tx", fetch_tx, code)
                if day == today_iso and bars:
                    got.append((day, "tx", bars))
            except Exception as exc:
                logger.info("minute_archive_tx_failed code=%s err=%s", code, exc)
        if streak["em"] < BREAKER_STREAK or streak["tx"] < BREAKER_STREAK:
            time.sleep(FETCH_PAUSE)
        return [(code, *g) for g in got]

    results: list[tuple[str, str, str, list]] = []
    if todo:
        with ThreadPoolExecutor(FETCH_WORKERS) as pool:
            for got in pool.map(one, list(todo)):
                results.extend(got)
    with closing(get_conn()) as conn:
        for code, day, source, bars in results:
            store_bars(conn, day, code, source, bars)
        conn.commit()
        summary = {}
        for d in trade_dates:
            codes = archived_codes(conn, d)
            hit = len(codes & research)
            summary[d] = {
                "archived": len(codes),
                "research_total": len(research),
                "coverage": hit / len(research) if research else 0.0,
            }
    return summary


def low_coverage(summary: dict[str, dict], trade_date: str) -> bool:
    s = summary.get(trade_date)
    return s is None or s["coverage"] < COVERAGE_FLOOR


# ---------------- 调度 ----------------

def _recent_trade_dates_iso(compact: str, n: int) -> list[str]:
    import tushare_client as tc

    return [f"{d[:4]}-{d[4:6]}-{d[6:]}" for d in tc._recent_trade_dates(compact, n)]


def _target_window_dates(now: datetime) -> list[str]:
    """计算当前时刻应归档的已完成交易日窗口（末项即 latest_iso）。"""
    import tushare_client as tc

    today_iso = now.strftime("%Y-%m-%d")
    latest = tc.resolve_calendar_trade_date(today_iso)
    dates = _recent_trade_dates_iso(latest, WINDOW_DAYS + 1)
    # 交易日 17:00 前（含次日凌晨补跑窗口）：今天未收盘，目标仍是上一收盘日
    if dates and dates[-1] == today_iso and now.hour * 60 + now.minute < START_MINUTE:
        dates = dates[:-1]
    return dates[-WINDOW_DAYS:]


def _already_satisfied(target_iso: str) -> bool:
    """检查库内 target_iso 是否已满足覆盖率下限且影子账本已生成（防重启/跨午夜空跑）。"""
    try:
        research = set(load_research_universe(target_iso))
        if not research:
            return False
        with closing(get_conn()) as conn:
            have = archived_codes(conn, target_iso)
            if len(have & research) / len(research) < COVERAGE_FLOOR:
                return False
            has_ledger = conn.execute(
                "SELECT 1 FROM vwap_fade_signals WHERE trade_date=? LIMIT 1",
                (target_iso,),
            ).fetchone()
            return has_ledger is not None
    except Exception:
        return False


def run_once(now: datetime | None = None) -> dict:
    """一轮：归档近 5 个交易日缺档 → 重放新归档日的影子账本。失败抛异常交调度记健康。"""
    import vwap_fade
    from watchlist_monitor import list_watchlist

    now = now or datetime.now(CN_TZ)
    dates = _target_window_dates(now)
    latest_iso = dates[-1]
    research = load_research_universe(latest_iso)
    watch = [str(w["code"]) for w in list_watchlist()]
    universe = sorted(set(research) | set(watch))
    # 2026-11-27 修复跨午夜兜底旁路：腾讯 minute 在下一交易日开盘前仍返回上一收盘日
    # （latest_iso），传 latest_iso 配合 archive_round 内 day == today_iso 严格相等守卫，
    # 既能在凌晨 00:00~09:00 兜底补齐昨晚东财限流缺口，又不会在新盘开出后错存日期。
    summary = archive_round(
        dates, universe, set(research), latest_iso,
        fetch_em=fetch_em, fetch_tx=fetch_tx,
    )
    ledger = {}
    for d in dates:
        if summary[d]["archived"]:
            try:
                ledger[d] = vwap_fade.rebuild_ledger(d)
            except Exception as exc:  # 当日日线未发布等：该日跳过，下一轮重试
                logger.warning("vwap_fade_ledger_failed date=%s err=%s", d, exc)
                ledger[d] = None
    result = {"summary": summary, "ledger": ledger, "latest": latest_iso}
    if low_coverage(summary, latest_iso):
        raise RuntimeError(f"minute_archive_low_coverage {json.dumps(summary[latest_iso])}")
    if ledger.get(latest_iso) is None:
        raise RuntimeError(f"vwap_fade_ledger_missing date={latest_iso}")
    return result


async def run_minute_archive_scheduler(stop_event: asyncio.Event) -> None:
    """交易日 17:00 后归档 + 重放账本；失败 20 分钟重试；按目标收盘日记账避免跨午夜错记/漏跑。"""
    import scheduler_health
    from pyutil import scheduler_may_run

    last_ok_target: str | None = None
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=60)
        return
    except asyncio.TimeoutError:
        pass
    while not stop_event.is_set():
        now = datetime.now(CN_TZ)
        delay = RETRY_SECONDS
        if scheduler_may_run(now, START_MINUTE):
            try:
                target_dates = await asyncio.to_thread(_target_window_dates, now)
                target_iso = target_dates[-1] if target_dates else ""
                if target_iso and last_ok_target != target_iso:
                    if await asyncio.to_thread(_already_satisfied, target_iso):
                        last_ok_target = target_iso
                        await asyncio.to_thread(scheduler_health.record_success, HEALTH_CHAIN)
                    else:
                        result = await asyncio.wait_for(asyncio.to_thread(run_once, now), timeout=1800)
                        last_ok_target = str(result.get("latest") or target_iso)
                        await asyncio.to_thread(scheduler_health.record_success, HEALTH_CHAIN)
                        logger.info("minute_archive_done %s", json.dumps(result, ensure_ascii=False, default=str))
            except Exception as exc:
                logger.exception("minute_archive_failed")
                await asyncio.to_thread(scheduler_health.record_failure, HEALTH_CHAIN, exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=delay)
        except asyncio.TimeoutError:
            pass
