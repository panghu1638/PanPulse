"""盘中涨跌停池 5 分钟桶快照：落库供全天趋势回放与前端 diff 基线。

设计约束（v2 评审结论）：
- 只在「当日 live 拉取」时记录（历史回看不补造盘中演变）；
- 每行只存身份集合（ts_code 列表）与连板数映射，不存全量行情
  （全量 48 桶 × 3 池 ≈ 14MB/天，身份集合 ≈ 150KB/天）；
- baseline 严格早于当前桶：拉取请求本身会把当前桶写库，
  若允许同桶自比，diff 恒为空。
"""
from __future__ import annotations

import json
import logging
from contextlib import closing
from datetime import datetime
from typing import Any

from db import get_conn

logger = logging.getLogger(__name__)

BUCKET_MINUTES = 5

# 衰减榜峰值门槛：峰值封单低于 0.5 亿的票缩水百分比全是噪声（几百万封单
# 正常波动就有 ±50%），不值得进「准炸板」排行
SEAL_DECAY_PEAK_MIN_YI = 0.5

_DIRECTIONS = ("up", "down", "broken")


def is_complete_bucket(bucket: dict[str, Any] | None) -> bool:
    """三池方向（up / down / broken）均已落库才视为完整桶。

    2026-12-22 线上复盘：三池按 direction 分三次事务写入，新桶开启瞬间若只落了 up，
    读端把缺行 coerce 为 0 会造出「炸板归零/跌停归零」假象并触发假证伪与假解盘。
    """
    return isinstance(bucket, dict) and all(d in bucket for d in _DIRECTIONS)

_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS market_limit_snapshots (
  trade_date TEXT NOT NULL,
  bucket_ts TEXT NOT NULL,
  direction TEXT NOT NULL,
  total INTEGER NOT NULL,
  symbols TEXT NOT NULL,
  streaks TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (trade_date, bucket_ts, direction)
)
"""


_ENSURED_DB_PATHS: set[str] = set()


def _conn_db_key(conn) -> str:
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
        for r in rows:
            if str(r[1]) == "main":
                return str(r[2] or ":memory:")
    except Exception:
        pass
    return ":memory:"


def _ensure_table(conn) -> None:
    db_key = _conn_db_key(conn)
    if db_key != ":memory:" and db_key in _ENSURED_DB_PATHS:
        return
    conn.execute(_CREATE_SQL)
    # 2026-08 起桶快照增存封单流水（seals）：旧库 CREATE IF NOT EXISTS 不会补列
    columns = {row[1] for row in conn.execute("PRAGMA table_info(market_limit_snapshots)")}
    if "seals" not in columns:
        conn.execute("ALTER TABLE market_limit_snapshots ADD COLUMN seals TEXT")
    # 盘中节奏审查 #7（2026-09-08）：桶内已观测封单峰值（seal_peaks）——同桶
    # 分钟级覆盖 seals 会抹掉先采集到的更大封单，衰减榜漏报急撤单
    if "seal_peaks" not in columns:
        conn.execute("ALTER TABLE market_limit_snapshots ADD COLUMN seal_peaks TEXT")
    conn.commit()
    if db_key != ":memory:":
        _ENSURED_DB_PATHS.add(db_key)


def bucket_of(now: datetime | None = None) -> str:
    """当前 5 分钟桶键：YYYY-MM-DD HH:MM（分钟向下取整到 5）。"""
    current = now or datetime.now()
    floored = (current.minute // BUCKET_MINUTES) * BUCKET_MINUTES
    return current.replace(minute=floored, second=0, microsecond=0).strftime("%Y-%m-%d %H:%M")


def should_record(trade_date_compact: str, now: datetime | None = None) -> bool:
    """仅当日 live 池且处于交易时段（9:15–11:30 / 13:00–15:10 两段式）才落快照。

    午休/盘后开页面也会拉池子看数据，但那是上午/全天定格值，落库只会制造
    假桶污染趋势（2026-08-17 午间实测教训）；历史日期不补造盘中演变。
    """
    moment = now or datetime.now()
    if str(trade_date_compact) != moment.strftime("%Y%m%d"):
        return False
    hhmm = moment.strftime("%H%M")
    return "0915" <= hhmm <= "1130" or "1300" <= hhmm <= "1510"


def record_snapshot(trade_date_iso: str, direction: str, stocks: list[dict]) -> str:
    """把当前桶的池身份集合 upsert 落库；同桶重复记录幂等覆盖。"""
    if direction not in _DIRECTIONS:
        return ""
    symbols = [str(row.get("ts_code") or "") for row in stocks if row.get("ts_code")]
    streaks = {str(row.get("ts_code")): int(row.get("streak") or 1) for row in stocks if row.get("ts_code")}
    # 封单流水（开盘啦封单监控对标）：{ts_code: {n: 名称, a: 封单额(亿)}}。
    # 行情池采集时每票已带 sealed_amount_yi，这里只做持久化；缺失的票不进字典
    seals = {
        str(row.get("ts_code")): {"n": str(row.get("name") or ""), "a": float(row["sealed_amount_yi"])}
        for row in stocks
        if row.get("ts_code") and row.get("sealed_amount_yi") is not None
    }
    bucket = bucket_of()
    with closing(get_conn()) as conn:
        _ensure_table(conn)
        # 桶内封单峰值：与已存峰值逐票取 max（同桶覆盖 seals 不丢已观测最大值）
        existing = conn.execute(
            "SELECT seal_peaks FROM market_limit_snapshots "
            "WHERE trade_date=? AND bucket_ts=? AND direction=?",
            (trade_date_iso, bucket, direction),
        ).fetchone()
        peaks = {}
        try:
            peaks = json.loads((existing or [("None")])[0] or "{}") if existing else {}
        except (ValueError, TypeError, IndexError):
            peaks = {}
        for code, meta in seals.items():
            amount = float((meta or {}).get("a") or 0)
            known = peaks.get(code)
            if known is None or amount > float((known or {}).get("a") or 0):
                peaks[code] = meta
        conn.execute(
            """
            INSERT INTO market_limit_snapshots
              (trade_date, bucket_ts, direction, total, symbols, streaks, seals, seal_peaks, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, datetime('now','localtime'))
            ON CONFLICT(trade_date, bucket_ts, direction) DO UPDATE SET
              total=excluded.total, symbols=excluded.symbols,
              streaks=excluded.streaks, seals=excluded.seals,
              seal_peaks=excluded.seal_peaks, updated_at=excluded.updated_at
            """,
            (trade_date_iso, bucket, direction, len(symbols),
             json.dumps(symbols, ensure_ascii=False), json.dumps(streaks),
             json.dumps(seals, ensure_ascii=False),
             json.dumps(peaks, ensure_ascii=False)),
        )
        conn.commit()
    return bucket


def _bucket_rate(broken: int, up: int) -> float | None:
    total = up + broken
    return round(broken / total, 4) if total > 0 else None


def open_reception_width(trade_date_iso: str, direction: str = "up") -> int | None:
    """开盘承接宽度：当日首个有该方向行的桶的 total（9:35 桶≈开盘 5 分钟封板家数）。

    2026-09-27 负反馈日审查发现：弱宽日（40-60）内部战绩剧烈分化，判别变量是
    开盘承接质量而非收盘宽度（9/17 缩圈强承接开盘 19 家 +2.36 vs 9/9 冰点延续
    开盘 8 家 -2.13）。本函数供 #24 无门实验器 note 标注攒样本（统计分轨纪律：
    标注不拦截），n≥30 后再决定是否进正式情绪门（预注册：首桶≥15 且收盘宽≥30
    视为承接放行档）。无快照档返回 None（旧日期/当日未开盘采集），调用方标注
    「承接无档」不参与分桶。
    """
    with closing(get_conn()) as conn:
        _ensure_table(conn)
        row = conn.execute(
            """
            SELECT total FROM market_limit_snapshots
            WHERE trade_date = ? AND direction = ? ORDER BY bucket_ts ASC LIMIT 1
            """,
            (trade_date_iso, direction),
        ).fetchone()
    return int(row[0]) if row else None


def get_snapshot_view(trade_date_iso: str, current_bucket: str | None = None) -> dict[str, Any]:
    """全天桶序列 + diff 基线（严格早于 current_bucket 的最近一桶）。

    current_bucket 缺省视为最新桶：live 场景由调用方传 bucket_of(now)，
    历史回看传 None 时 baseline 取当天最后一桶（与终态池自比，diff 自然为空）。
    """
    with closing(get_conn()) as conn:
        _ensure_table(conn)
        rows = conn.execute(
            """
            SELECT bucket_ts, direction, total, symbols, streaks
            FROM market_limit_snapshots WHERE trade_date = ? ORDER BY bucket_ts
            """,
            (trade_date_iso,),
        ).fetchall()
    if not rows:
        return {
            "trade_date": trade_date_iso, "latest_bucket": None, "buckets": [],
            "baseline": None, "first_up_pool": [], "first_broken_pool": [], "first_down_pool": [],
        }

    buckets: dict[str, dict[str, Any]] = {}
    up_symbols_by_bucket: dict[str, set[str]] = {}
    broken_symbols_by_bucket: dict[str, set[str]] = {}
    down_symbols_by_bucket: dict[str, set[str]] = {}
    baseline_candidates: dict[str, tuple[str, dict]] = {}
    cutoff = current_bucket or "9999-99-99 99:99"
    for bucket_ts, direction, total, symbols_json, streaks_json in rows:
        entry = buckets.setdefault(
            bucket_ts,
            {"up": 0, "down": 0, "broken": 0, "highest_board": None,
             "has_up": False, "has_broken": False},
        )
        if direction in ("up", "down", "broken"):
            entry[direction] = int(total)
        if direction == "up":
            entry["has_up"] = True
            up_symbols_by_bucket[bucket_ts] = set(json.loads(symbols_json or "[]"))
            try:
                streaks = json.loads(streaks_json or "{}")
                boards = [int(v) for v in streaks.values() if v]
                if boards:
                    entry["highest_board"] = max(boards)
            except (ValueError, TypeError):
                pass
        if direction == "broken":
            entry["has_broken"] = True
            broken_symbols_by_bucket[bucket_ts] = set(json.loads(symbols_json or "[]"))
        if direction == "down":
            down_symbols_by_bucket[bucket_ts] = set(json.loads(symbols_json or "[]"))
        if bucket_ts < cutoff:
            current = baseline_candidates.get(direction)
            if current is None or bucket_ts > current[0]:
                baseline_candidates[direction] = (bucket_ts, {
                    "bucket": bucket_ts,
                    "symbols": json.loads(symbols_json or "[]"),
                    "streaks": json.loads(streaks_json or "{}"),
                })

    bucket_list = []
    prev_up_symbols: set[str] | None = None
    prev_broken_symbols: set[str] | None = None
    prev_down_symbols: set[str] | None = None
    # 首桶池身份集：首桶无上一桶可比（new_up/new_broken 为 null），整池作为
    # 当天首波交给前端，个股炸后回封/回封再炸据此识别「再进」。
    # 该方向首行缺失（并行落库竞态）时顺延到首个有行的桶播种
    first_up_pool: list[str] = []
    first_broken_pool: list[str] = []
    first_down_pool: list[str] = []
    up_pool_seeded = broken_pool_seeded = down_pool_seeded = False
    for bucket_ts in sorted(buckets):
        entry = buckets[bucket_ts]
        # 封板节奏：与上一桶 up 池身份集对比——新进=本桶新封板，退出=炸板/回落；
        # 炸板节奏同口径对比 broken 池——新进=本桶新炸（炸后回封再炸再计一次）；
        # 跌停节奏同口径对比 down 池——新进=本桶新触跌停（跌停池定格digest的
        # 首触时间来源：源数据无时间字段，首次进池桶≈首次跌停，5分钟粒度）
        current_up_symbols = up_symbols_by_bucket.get(bucket_ts)
        current_broken_symbols = broken_symbols_by_bucket.get(bucket_ts)
        current_down_symbols = down_symbols_by_bucket.get(bucket_ts)
        if current_up_symbols is None or prev_up_symbols is None:
            new_up = gone_up = None
            new_up_symbols: list[str] = []
        else:
            new_set = current_up_symbols - prev_up_symbols
            new_up = len(new_set)
            gone_up = len(prev_up_symbols - current_up_symbols)
            new_up_symbols = sorted(new_set)
        if current_broken_symbols is None or prev_broken_symbols is None:
            new_broken: int | None = None
            new_broken_symbols: list[str] = []
        else:
            new_broken_set = current_broken_symbols - prev_broken_symbols
            new_broken = len(new_broken_set)
            new_broken_symbols = sorted(new_broken_set)
        if current_down_symbols is None or prev_down_symbols is None:
            new_down: int | None = None
            new_down_symbols: list[str] = []
        else:
            new_down_set = current_down_symbols - prev_down_symbols
            new_down = len(new_down_set)
            new_down_symbols = sorted(new_down_set)
        if not up_pool_seeded and current_up_symbols is not None:
            first_up_pool = sorted(current_up_symbols)
            up_pool_seeded = True
        if not broken_pool_seeded and current_broken_symbols is not None:
            first_broken_pool = sorted(current_broken_symbols)
            broken_pool_seeded = True
        if not down_pool_seeded and current_down_symbols is not None:
            first_down_pool = sorted(current_down_symbols)
            down_pool_seeded = True
        # 空集也是有效状态（早盘炸板池常空）：None 只表示「该桶缺此方向行」，
        # 空池必须照常成为下一桶的 diff 基线，否则首个非空桶的新炸会整段丢失
        if current_up_symbols is not None:
            prev_up_symbols = current_up_symbols
        if current_broken_symbols is not None:
            prev_broken_symbols = current_broken_symbols
        if current_down_symbols is not None:
            prev_down_symbols = current_down_symbols
        # 部分写入守卫：三池并行落库非原子，缺 up 行的桶（涨停行未落/抓取失败）
        # 若照常算炸板率会得到 broken/(0+broken)=100% 假尖峰——置 None 让前端不画；
        # up 行存在但 total=0 且 broken>0 同样不可信（5 分钟内全撤封不可能），一并隐藏。
        # 盘中节奏审查 #6（2026-09-08）：缺 broken 行同样置 None——原默认 0 会把
        # 「炸板数未知」呈现成「没有炸板」，与已采集且为零不可区分
        broken_rate = (
            _bucket_rate(entry["broken"], entry["up"])
            if entry["has_up"] and entry["has_broken"]
            and (entry["up"] > 0 or entry["broken"] == 0)
            else None
        )
        bucket_list.append({
            "bucket": bucket_ts,
            "up": entry["up"],
            "down": entry["down"],
            "broken": entry["broken"],
            "broken_rate": broken_rate,
            "highest_board": entry["highest_board"],
            "new_up": new_up,
            "gone_up": gone_up,
            "new_up_symbols": new_up_symbols,
            "new_broken": new_broken,
            "new_broken_symbols": new_broken_symbols,
            "new_down": new_down,
            "new_down_symbols": new_down_symbols,
        })

    baseline = None
    if baseline_candidates:
        baseline_bucket = max(item[0] for item in baseline_candidates.values())
        merged = {"bucket": baseline_bucket, "up": [], "down": [], "broken": [], "streaks": {}}
        # 各方向保留自己的最新已知桶（桶号可能不齐：三池并行落库非原子、
        # 或某方向抓取失败）。若按最大桶号对齐丢弃较旧方向，会把该方向
        # baseline 抹成空集，下一桶 diff 全量误报「新进」。
        for direction, (_, payload) in baseline_candidates.items():
            merged[direction] = payload["symbols"]
            if direction == "up":
                merged["streaks"].update(payload["streaks"])
        baseline = merged

    return {
        "trade_date": trade_date_iso,
        "latest_bucket": max(buckets),
        "buckets": bucket_list,
        "baseline": baseline,
        "first_up_pool": first_up_pool,
        "first_broken_pool": first_broken_pool,
        "first_down_pool": first_down_pool,
    }


def get_seal_decay_view(trade_date_iso: str, size: int = 10) -> dict:
    """涨停封单衰减榜（开盘啦封单监控对标）：

    仍在涨停池的票按「封单较全天峰值缩水」排行——缩水最大的就是准炸板候选。
    - 峰值取该票当天全部桶的最大封单额及所在桶；最新值取最后一个含封单流水的桶
    - 最新桶不在池 = 已炸板/回落，事件归封板节奏图，不进本榜
    - 峰值 < SEAL_DECAY_PEAK_MIN_YI 不进榜；只报缩水不报回升
    - 中途炸板再回封的票照报：回封封单远弱于早盘峰值本身就是弱回封信号
    - *ST/ST 与 .BJ 不上榜（8/23 拍板：影响查看体验，数据照存只是不显示；
      BJ 当前池里结构性为零，防御性同剔）
    """
    with closing(get_conn()) as conn:
        _ensure_table(conn)
        rows = conn.execute(
            """
            SELECT bucket_ts, seals, seal_peaks, streaks
            FROM market_limit_snapshots
            WHERE trade_date = ? AND direction = 'up' AND seals IS NOT NULL
            ORDER BY bucket_ts
            """,
            (trade_date_iso,),
        ).fetchall()
    if not rows:
        return {
            "trade_date": trade_date_iso,
            "latest_bucket": None,
            "items": [],
            "sealed_count": 0,
            "note": "该日无封单流水记录（封单流水随 5 分钟桶快照落库，旧桶只有名单；交易日开过页面即有）。",
        }

    latest_bucket, latest_seals_json, _latest_peaks_json, latest_streaks_json = rows[-1]
    latest_seals = json.loads(latest_seals_json or "{}")
    try:
        latest_streaks = json.loads(latest_streaks_json or "{}")
    except (ValueError, TypeError):
        latest_streaks = {}

    peaks: dict[str, tuple[float, str]] = {}
    names: dict[str, str] = {}
    # 峰值走 seal_peaks（桶内已观测最大值）：同桶分钟级覆盖 seals 不再丢峰值
    for bucket_ts, _seals_json, peaks_json, _ in rows:
        try:
            seals = json.loads(peaks_json or "{}")
        except (ValueError, TypeError):
            continue
        for code, meta in seals.items():
            try:
                amount = float((meta or {}).get("a") or 0)
            except (TypeError, ValueError):
                continue
            names[code] = str((meta or {}).get("n") or "")
            known = peaks.get(code)
            if known is None or amount > known[0]:
                peaks[code] = (amount, bucket_ts)

    items = []
    for code, (peak_amount, peak_bucket) in peaks.items():
        latest_meta = latest_seals.get(code)
        if latest_meta is None:
            continue
        # 上榜过滤：*ST/ST 与北交所不显示（封单流水照存，sealed_count 不受影响）
        if "ST" in (names.get(code) or str((latest_meta or {}).get("n") or "")).upper() or code.endswith(".BJ"):
            continue
        try:
            latest_amount = float((latest_meta or {}).get("a") or 0)
        except (TypeError, ValueError):
            continue
        # 2026-12-08 Wave A：放开同 5 分钟桶内急撤单（seal_peaks > latest_amount 时 shrink_pct > 0 自然命中）
        if peak_amount < SEAL_DECAY_PEAK_MIN_YI:
            continue
        shrink_pct = (peak_amount - latest_amount) / peak_amount * 100
        if shrink_pct <= 0:
            continue
        items.append({
            "ts_code": code,
            "name": names.get(code) or "",
            "streak": latest_streaks.get(code),
            "peak_yi": round(peak_amount, 2),
            "peak_bucket": peak_bucket[11:16],
            "latest_yi": round(latest_amount, 2),
            "latest_bucket": latest_bucket[11:16],
            "shrink_pct": round(shrink_pct, 1),
        })
    items.sort(key=lambda row: (-row["shrink_pct"], row["ts_code"]))
    return {
        "trade_date": trade_date_iso,
        "latest_bucket": latest_bucket,
        "items": items[:size],
        "sealed_count": len(latest_seals),
        "peak_min_yi": SEAL_DECAY_PEAK_MIN_YI,
    }


def get_latest_bucket_pool(
    trade_date_iso: str,
    direction: str,
    limit: int = 1000,
) -> dict | None:
    """东财熔断且无收盘归档时，从当日已落库的 5 分钟桶末桶构造降级池（消灭 HTTP 500）。"""
    if direction not in _DIRECTIONS:
        return None
    with closing(get_conn()) as conn:
        _ensure_table(conn)
        row = conn.execute(
            """
            SELECT bucket_ts, total, symbols, streaks, seals
            FROM market_limit_snapshots
            WHERE trade_date = ? AND direction = ?
            ORDER BY bucket_ts DESC
            LIMIT 1
            """,
            (trade_date_iso, direction),
        ).fetchone()
    if not row:
        return None
    bucket_ts, total, symbols_json, streaks_json, seals_json = row
    try:
        symbols = json.loads(symbols_json or "[]")
    except (ValueError, TypeError):
        symbols = []
    try:
        streaks = json.loads(streaks_json or "{}")
    except (ValueError, TypeError):
        streaks = {}
    try:
        seals = json.loads(seals_json or "{}")
    except (ValueError, TypeError):
        seals = {}

    stocks: list[dict[str, Any]] = []
    for raw in symbols[:limit]:
        ts_code = str(raw or "").strip()
        if not ts_code:
            continue
        code = ts_code.split(".")[0]
        meta = seals.get(ts_code) if isinstance(seals, dict) else None
        name = str((meta or {}).get("n") or code)
        sealed_yi = None
        if isinstance(meta, dict) and meta.get("a") is not None:
            try:
                sealed_yi = round(float(meta["a"]), 2)
            except (TypeError, ValueError):
                sealed_yi = None
        streak_val = streaks.get(ts_code)
        try:
            streak_int = int(streak_val) if streak_val is not None else 1
        except (TypeError, ValueError):
            streak_int = 1
        stocks.append({
            "ts_code": ts_code,
            "symbol": code,
            "name": name,
            "streak": streak_int,
            "sealed_amount_yi": sealed_yi,
            "industry": "",
            "board_display": "",
            "first_limit_time": "",
        })
    return {
        "trade_date": trade_date_iso,
        "direction": direction,
        "total": int(total or len(stocks)),
        "stocks": stocks,
        "source": "intraday_bucket_fallback",
        "degraded": True,
        "fallback_bucket": str(bucket_ts),
    }
