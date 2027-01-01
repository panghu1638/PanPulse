# -*- coding: utf-8 -*-
"""盘中自选个股监控：自选表 CRUD + 合并快照（行情/盘口/多日资金流/板块对照/信号）。

一票一行的实盘盯单数据源：
- 核心行情批量一次（ulist，40/块，双主机回退，与涨停池同款防限流分块）；
- 盘口逐股（stock/get：内外盘/五档/涨跌停价/分时均价，ThreadPool 并发 6）；
- 近几日主力净流入（fflow 日K，与实时 f62 同源——今日行盘中即实时值，2026-09-16 实测
  茅台 -116319232 两处分毫不差）；
- 板块对照（f100 行业名剥Ⅱ/Ⅲ 对齐东财板块涨幅：行业池优先、概念池兜底——
  白酒/电池等细分在概念池 → 超额 = 个股涨跌幅 − 板块涨跌幅）。

信号在后端算好（纯函数可单测），前端只渲染。快照整体 5 秒 TTL：Mac+iPad 同时开页
只打一次源，不随前端 10 秒轮询放大请求。

2026-09-17 两件随轮附带（零新增上游请求）：封单峰值盯防（record_seal →
seal_decay 信号：仍在封板但较当日峰值缩水≥40%）；主线徽标（自选行行业 vs
推送引擎当前成线板块，别名对照在 watchlist_push.line_sector_for 一处收口）。

东财字段含义（2026-09-16 收盘后逐字段探针实测，勿凭记忆改）：
  ulist:  f2现价 f3涨跌幅 f6成交额 f10量比 f11五分钟涨跌 f12代码 f14名称 f15最高
          f62主力净额(今,元) f100行业名(带Ⅱ/Ⅲ) f184主力净占比
          （2026-11-08 与分钟线实算对账：f11=5分钟涨跌，f22 不是该口径）
  stock/get: 买一~买五 价f19,f17,f15,f13,f11 量f20,f18,f16,f14,f12（手）
             卖一~卖五 价f39,f37,f35,f33,f31 量f40,f38,f36,f34,f32（手）
             f43现价 f47总手 f49外盘 f161内盘(外盘+内盘≈总手,茅台12117+14119≈26235铁证)
             f51涨停价 f52跌停价 f71分时均价(=成交额/成交量,1260.87实测吻合)
  fflow日K行: 日期,主力,小单,中单,大单,超大单,主力占比,...,收盘,涨跌幅
"""
from __future__ import annotations

import gzip
import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, time as dt_time, timedelta
from zoneinfo import ZoneInfo

import emhttp
from db import ensure_columns, get_conn
import scheduler_health  # P0-4：调度链健康账本（静默失败可观测）

logger = logging.getLogger(__name__)

MAX_WATCH = 60
FLOW_HISTORY_TTL = 600.0    # 多日资金流：历史日盘中不变，今日行由实时 f62 覆盖
INDUSTRY_MAP_TTL = 50.0     # 行业板块涨幅：与 live 池缓存同档
SNAPSHOT_TTL = 9.0          # 合并快照：页面/后台共享，防 10s 轮询×多端击穿
_BUILD_LOCK_TIMEOUT = 10.0  # singleflight 等锁上限：超时回退占位/旧缓存，不双构建

# 信号默认档（2026-09-16 拍板：默认值先上，用着不顺再调）
SPEED_THRESHOLD = 1.0       # 5分钟涨速 ±1% → 急拉/跳水
SEAL_DECAY_THRESHOLD = 40.0    # 封单较当日峰值缩水 ≥40% → 封单衰减预警
SEAL_PEAK_MIN_YI = 0.5         # 峰值 ≥0.5亿 才盯（对齐盘中节奏衰减榜门槛，小封单噪声不入榜）
# 2026-12-15 拍板：首次炸板 0 延迟快报；二炸及以后须持续 ≥10s（10–20s 轮询窗）
# 才出信号（单帧急砸距板 ≥1.5% 或破均价走核按钮快轨直出）；封单衰减同步走 ≥10s 持续确认
ZHA_BAN_REPEAT_CONFIRM_SECONDS = 10.0
ZHA_BAN_FAST_DROP_PCT = 1.5
SEAL_DECAY_CONFIRM_SECONDS = 10.0

_CODE_RE = re.compile(r"^\d{6}$")
# 北交所代码前缀（43/83/87/88/920 段）：30% 涨跌幅与资金流/封单口径异于沪深，
# 推送个股聚合已滤（watchlist_push 上榜过滤同源引用），自选添加同口径拒绝
_BJ_CODE_PREFIXES = ("4", "8", "92")

_snapshot_cache: dict = {"at": 0.0, "payload": None}
_snapshot_lock = threading.Lock()
_snapshot_build_lock = threading.Lock()
# 自选写路径（读-查上限-写三步）串行锁：并发双加不得击穿 60 只上限
_watch_write_lock = threading.Lock()
_flow_cache: dict[str, tuple[float, list[dict]]] = {}
_boards_cache: dict = {"at": 0.0, "index": None}
_caches_lock = threading.Lock()

# 分钟级主力增量：快照轮询顺手采样 f62（当日累计值），差分出近1/近5分钟
# 净买估算——挂单委比可撤单骗人，成交累计的差分骗不了（真买盘确认）。
# 样本随快照节奏（自选~5-15s/推送60s）自然滚动，保留11分钟，跨日清零。
_f62_samples: dict[str, list[tuple[float, float]]] = {}  # code → [(交易时钟秒, f62)]
_f62_samples_day = ""
_ths_mainnet_samples: dict[str, list[tuple[float, float]]] = {}
_ths_mainnet_samples_day = ""
_samples_lock = threading.Lock()
_SAMPLE_WINDOW_SECONDS = 1290.0
_CN_TZ = ZoneInfo("Asia/Shanghai")
# 采样基线落盘（2026-11-23）：东财 push2 断连时 5/10 分钟增量只剩采样差分，
# 内存基线被午休（monotonic 计时让上午样本全过期）与盘中重启清空 → 满屏
# 「主力分钟源判不了」。改为交易时钟计时（午休折叠）+ 每 30s 稀疏落盘、重启水化。
_FLOW_PERSIST_SPACING = 30.0
_FLOW_PENDING_CAP = 5000
_flow_pending: list[tuple[str, str, str, float, float]] = []
_flow_last_persisted: dict[tuple[str, str, str], float] = {}
_flow_hydrated_day = ""


def _trading_seconds(moment: datetime) -> float:
    """距 09:30 的交易秒数，午休 11:30–13:00 折叠（午休内恒为 7200）。"""
    local = moment.astimezone(_CN_TZ)
    secs = local.hour * 3600 + local.minute * 60 + local.second + local.microsecond / 1e6
    morning_open, morning_close, afternoon_open = 9.5 * 3600, 11.5 * 3600, 13 * 3600
    if secs <= morning_close:
        return secs - morning_open
    if secs < afternoon_open:
        return morning_close - morning_open
    return (morning_close - morning_open) + (secs - afternoon_open)


def _sample_now() -> float:
    return _trading_seconds(datetime.now(_CN_TZ))

# 封单峰值盯防（2026-09-17）：只在封板时采样（盘口 bid1 额即封单额），记当日
# 峰值 → 最新值缩水%。炸板回落自然失去封单语境（zha_ban 信号接管），跨日清零
_seal_peaks: dict[str, float] = {}   # code → 当日封单峰值（元）
_seal_day: str = ""
# 内存护栏（2026-09-17 审查整改）：封板票宇宙日频不过百级，软上限只是防频繁
# 加删自选的极端刷法；超限后新票小封单（<门槛）不再收录，已达门槛/已收录的照常
_SEAL_PEAK_TRACK_CAP = 200

# 当日涨跌停价（2026-11-08）：日内不变，盘口单帧失败时沿用，封板/炸板/跌停灯不抖
_limit_prices: dict[str, dict] = {}   # code → {"limit_up": x, "limit_down": y}
_limit_day: str = ""

# 2026-12-15 拍板：分次炸板与封单衰减确认状态机（进程内共享，跨日清零；
# 冷启动时由 hydrate_broken_episodes 从当日 market_limit_snapshots.direction='broken' 水化）
_limit_alert_state: dict[str, dict] = {}
_limit_alert_day: str = ""
_limit_alert_hydrated_day: str = ""


def _limit_alert_now() -> float:
    return time.monotonic()

# 盯单规则层会话内状态（2026-10-02 规则化 v1）：对齐 _seal_peaks 惯例——模块级
# 单例、进程内共享；跨日整体重置由 reduce 的 state.day != trade_date 分支自清。
# 快照构建持 _snapshot_build_lock 串行，无并发写态问题
_rule_state: dict = {"day": "", "arms": {}}


def _record_cumulative_flow(
    code: str, value: float | None, today_iso: str,
    samples: dict[str, list[tuple[float, float]]], current_day: str,
    family: str = "",
) -> tuple[str, dict]:
    """独立累计序列采样并差分；调用方保存各自的 day，禁止跨源混采。"""
    if value is None:
        return current_day, {}
    with _samples_lock:
        if current_day != today_iso:
            samples.clear()
            current_day = today_iso
        samples = samples.setdefault(code, [])
        now_mono = _sample_now()
        if not samples or now_mono - samples[-1][0] >= 5.0:
            samples.append((now_mono, value))
            persist_key = (today_iso, family, code)
            last = _flow_last_persisted.get(persist_key)
            if family and (last is None or now_mono - last >= _FLOW_PERSIST_SPACING):
                _flow_last_persisted[persist_key] = now_mono
                _flow_pending.append((today_iso, family, code, now_mono, float(value)))
                del _flow_pending[:-_FLOW_PENDING_CAP]
        cutoff = now_mono - _SAMPLE_WINDOW_SECONDS
        while samples and samples[0][0] < cutoff:
            samples.pop(0)
        if len(samples) < 2:
            return current_day, {}

        def _value_at(target: float) -> float | None:
            baseline = None
            for ts, v in samples:
                if ts <= target + 15.0:  # ±15s 容差：取目标时刻前最近的样本
                    baseline = v
                else:
                    break
            if baseline is None:
                return None
            return baseline

        def _delta(seconds: float, lag_seconds: float = 0.0) -> float | None:
            current = (
                samples[-1][1]
                if lag_seconds <= 0
                else _value_at(now_mono - lag_seconds)
            )
            baseline = _value_at(now_mono - lag_seconds - seconds)
            if current is None or baseline is None:
                return None
            return round(current - baseline, 2)

        deltas = {
            "main_delta_1m": _delta(60.0),
            "main_delta_5m": _delta(300.0),
            "main_delta_10m": _delta(600.0),
            "main_delta_10m_prev": _delta(600.0, 600.0),
        }
        return current_day, deltas


def record_f62(code: str, value: float | None, today_iso: str) -> dict:
    """记录东财当日累计主力净额样本并差分增量；无值/历史不足返回空 dict。

    历史不足是诚实 None：上线首分钟近1分为--、首5分钟近5分为--，
    攒够基线才出数（宁缺勿猜）。"""
    global _f62_samples_day
    _f62_samples_day, deltas = _record_cumulative_flow(
        code, value, today_iso, _f62_samples, _f62_samples_day, "f62",
    )
    return deltas


def record_ths_mainnet(code: str, value: float | None, today_iso: str) -> dict:
    """记录 THS DDE 当日累计主力净额，独立差分东财失效时的 5/10 分钟窗口。"""
    global _ths_mainnet_samples_day
    _ths_mainnet_samples_day, deltas = _record_cumulative_flow(
        code, value, today_iso, _ths_mainnet_samples,
        _ths_mainnet_samples_day, "ths",
    )
    return deltas


def get_ths_flow_samples(code: str, today_iso: str) -> list[tuple[float, float]]:
    """只读读取某票当日全天 THS 主力净额采样序列（合并库内全天行 + 内存最新采样，升序去重）。

    用于盈利票峰后主力回吐检测与东财 fflow 断供时的同源分钟资金兜底；失败返回内存快照或 []。
    """
    code_s = str(code)
    merged: dict[float, float] = {}
    try:
        with closing(get_conn()) as conn:
            _ensure_flow_sample_table(conn)
            rows = conn.execute(
                "SELECT ts, value FROM watch_flow_samples"
                " WHERE trade_date=? AND family='ths' AND code=? ORDER BY ts",
                (today_iso, code_s),
            ).fetchall()
            for ts_v, val in rows:
                merged[float(ts_v)] = float(val)
    except Exception:
        logger.debug("get_ths_flow_samples_db_failed code=%s", code_s, exc_info=True)
    with _samples_lock:
        if _ths_mainnet_samples_day == today_iso:
            for ts_v, val in _ths_mainnet_samples.get(code_s) or ():
                merged[float(ts_v)] = float(val)
    return sorted(merged.items(), key=lambda item: item[0])


def _ensure_flow_sample_table(conn) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS watch_flow_samples ("
        " trade_date TEXT NOT NULL, family TEXT NOT NULL, code TEXT NOT NULL,"
        " ts REAL NOT NULL, value REAL NOT NULL,"
        " PRIMARY KEY (trade_date, family, code, ts))"
    )


def flush_flow_samples() -> None:
    """待落盘样本批量写库；失败静默丢弃（基线只是兜底，不挡快照/推送）。"""
    with _samples_lock:
        rows = list(_flow_pending)
        _flow_pending.clear()
    if not rows:
        return
    try:
        with closing(get_conn()) as conn:
            _ensure_flow_sample_table(conn)
            conn.executemany(
                "INSERT OR IGNORE INTO watch_flow_samples VALUES (?,?,?,?,?)", rows,
            )
            conn.commit()
    except Exception:
        logger.warning("watch_flow_samples_flush_failed rows=%d", len(rows), exc_info=True)


def hydrate_flow_samples(today_iso: str) -> None:
    """当日首轮快照前从库水化采样基线（重启不丢 5/10 分钟窗），顺手清旧日行。"""
    global _flow_hydrated_day, _f62_samples_day, _ths_mainnet_samples_day
    if _flow_hydrated_day == today_iso:
        return
    since = _sample_now() - _SAMPLE_WINDOW_SECONDS
    try:
        with closing(get_conn()) as conn:
            _ensure_flow_sample_table(conn)
            conn.execute("DELETE FROM watch_flow_samples WHERE trade_date < ?", (today_iso,))
            rows = conn.execute(
                "SELECT family, code, ts, value FROM watch_flow_samples"
                " WHERE trade_date=? AND ts>=? ORDER BY ts",
                (today_iso, since),
            ).fetchall()
            conn.commit()
    except Exception:
        logger.warning("watch_flow_samples_hydrate_failed", exc_info=True)
        return
    with _samples_lock:
        if _f62_samples_day != today_iso:
            _f62_samples.clear()
            _f62_samples_day = today_iso
        if _ths_mainnet_samples_day != today_iso:
            _ths_mainnet_samples.clear()
            _ths_mainnet_samples_day = today_iso
        stores = {"f62": _f62_samples, "ths": _ths_mainnet_samples}
        for family, code, ts, value in rows:
            store = stores.get(str(family))
            if store is None:
                continue
            series = store.setdefault(str(code), [])
            if all(existing_ts != ts for existing_ts, _ in series):
                series.append((float(ts), float(value)))
                series.sort(key=lambda sample: sample[0])
            _flow_last_persisted[(today_iso, str(family), str(code))] = max(
                float(ts), _flow_last_persisted.get((today_iso, str(family), str(code)), float(ts)),
            )
        _flow_hydrated_day = today_iso


# 分钟级主力增量主源（2026-11-11）：东财 1 分钟资金流 fflow/kline klt=1，
# 当日每分钟累计主力净额（f52，与 ulist f62 同源：300189 13:06 行 -41121535
# vs f62 -41121537）。上面 record_f62 采样差分只在盯单页连续轮询时攒基线，
# 开页不满 5 分钟「5分」恒为 --；分钟线开页即有。按交易分钟回溯（午休
# 不计时）。30s TTL 按票缓存（失败也缓存，断供期不每 5s 打满超时）
_MINUTE_FLOW_TTL = 30.0
_MINUTE_FLOW_TIMEOUT = 4.0
_MINUTE_DELTA_BARS = {"main_delta_1m": 1, "main_delta_5m": 5, "main_delta_10m": 10}
_minute_flow_cache: dict[str, tuple[float, str, dict]] = {}
_minute_flow_lock = threading.Lock()


def minute_flow_deltas(lines: list[str], today_iso: str) -> dict:
    """分钟资金流行 → 近1/5/10分主力增量（纯函数）。只认当日行（开盘前接口
    可能仍是昨日分钟线）；脏行跳过；根数不足该窗为 None；无当日行返回 {}。"""
    values: list[float] = []
    for line in lines or []:
        parts = str(line).split(",")
        if len(parts) < 2 or not parts[0].startswith(today_iso):
            continue
        try:
            values.append(float(parts[1]))
        except ValueError:
            continue
    if not values:
        return {}
    return {
        key: round(values[-1] - values[-1 - bars], 2) if len(values) > bars else None
        for key, bars in _MINUTE_DELTA_BARS.items()
    }


def minute_flow_for(code: str, today_iso: str) -> dict:
    """单票分钟级主力增量（东财分钟资金流），失败返回 {} 由采样差分兜底。"""
    now_mono = time.monotonic()
    with _minute_flow_lock:
        cached = _minute_flow_cache.get(code)
        if cached and cached[1] == today_iso and now_mono - cached[0] < _MINUTE_FLOW_TTL:
            return cached[2]
    try:
        # 2026-12-14 L2 审查同族修复：fflow/kline klt=1 传 lmt=0 会触发 100% RemoteDisconnected
        payload = _push2_get(
            "/api/qt/stock/fflow/kline/get", _ULIST_HOSTS, "minute_flow",
            params={
                "secid": _secid(code), "klt": 1, "lmt": 250,
                "fields1": "f1,f2,f3,f7", "fields2": "f51,f52",
            },
            timeout=_MINUTE_FLOW_TIMEOUT,
        )
        deltas = minute_flow_deltas((payload.get("data") or {}).get("klines") or [], today_iso)
    except Exception:
        logger.debug("watchlist_minute_flow_failed code=%s", code, exc_info=True)
        deltas = {}
    with _minute_flow_lock:
        _minute_flow_cache[code] = (now_mono, today_iso, deltas)
    return deltas


def merge_minute_deltas(row: dict, deltas: dict) -> None:
    """分钟线增量覆盖采样差分（有值才覆盖：分钟线缺的窗保留采样值）。"""
    for key, value in deltas.items():
        if value is not None:
            row[key] = value


def merge_fallback_deltas(row: dict, fallback: dict) -> None:
    """THS 只补东财缺失窗；不覆盖已有值，并披露生效来源。"""
    keys = ("main_delta_5m", "main_delta_10m", "main_delta_10m_prev")
    eastmoney_present = any(row.get(key) is not None for key in keys)
    filled = []
    for key in keys:
        value = fallback.get(key)
        if row.get(key) is None and value is not None:
            row[key] = value
            filled.append(key)
    if filled:
        row["main_delta_source"] = (
            "ths_dde_sample" if not eastmoney_present else "mixed"
        )
    elif eastmoney_present:
        row["main_delta_source"] = "eastmoney"


def _outflow_gate_open(payload: dict) -> bool:
    """快照时间显式按上海时区判交易窗；naive 值按市场时间解读。"""
    try:
        snapshot_at = datetime.fromisoformat(str(payload.get("generated_at") or ""))
        if snapshot_at.tzinfo is None:
            snapshot_at = snapshot_at.replace(tzinfo=_CN_TZ)
        snapshot_time = snapshot_at.astimezone(_CN_TZ).time()
    except ValueError:
        snapshot_time = datetime.now(_CN_TZ).time()
    return (
        dt_time(9, 40) <= snapshot_time < dt_time(11, 30)
        or dt_time(13, 0) <= snapshot_time < dt_time(15, 0)
    )


def _sample_ths_mainnet_for_alerts(payload: dict, today_iso: str):
    """交易窗内主动预采 THS，保证东财分钟源后断时已有独立基线。"""
    if not _outflow_gate_open(payload):
        return None
    return _ths_mainnet_map(today_iso)


FLOW_WARMUP_SECONDS = 600.0   # 新加票资金增量 warm-up 窗（2026-12-09）


def _added_seconds_ago(added_at, now: datetime | None = None) -> float | None:
    """added_at（ISO 文本）距今秒数；解析不了/在未来 → None（naive 按上海时间解读）。"""
    try:
        added = datetime.fromisoformat(str(added_at).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if added.tzinfo is None:
        added = added.replace(tzinfo=_CN_TZ)
    current = now or datetime.now(_CN_TZ)
    if current.tzinfo is None:
        current = current.replace(tzinfo=_CN_TZ)
    elapsed = (current - added).total_seconds()
    return elapsed if elapsed >= 0 else None


def classify_stock_outflow(
    row: dict, *, outage: bool = False, gate_open: bool = True,
) -> dict:
    """2026-11-13 拍板：10 分钟确认持续流出，5 分钟只升级急撤；缺源必须显式。"""
    price = row.get("price")
    limit_up = row.get("limit_up")
    sealed = bool(
        row.get("sealed")
        or (price is not None and limit_up is not None and price >= limit_up)
    )
    amount = row.get("amount") or 0.0
    delta_5m = row.get("main_delta_5m")
    delta_10m = row.get("main_delta_10m")
    unknown = bool(
        gate_open
        and outage
        and delta_5m is None
        and delta_10m is None
    )
    if sealed:
        return {
            "outflow_10m_confirmed": 0,
            "outflow_5m_escape": 0,
            "outflow_unknown": int(unknown),
        }

    delta_10m_prev = row.get("main_delta_10m_prev")
    main_net = row.get("main_net")
    main_net_pct = row.get("main_net_pct")
    window_10_passes = bool(
        delta_10m is not None
        and delta_10m <= -20_000_000.0
        and amount > 0.0
        and -delta_10m / amount * 100.0 >= 1.5
        # 2026-12-09：当日主力累计必须为净流出，主力整体流入时的单窗回落不是出货
        and main_net is not None
        and main_net < 0.0
    )
    cumulative_passes = bool(
        main_net is not None
        and main_net_pct is not None
        and main_net <= -300_000_000.0
        and main_net_pct <= -3.0
    )
    confirmed = bool(
        cumulative_passes
        or (
            window_10_passes
            and delta_10m_prev is not None
            and delta_10m_prev < 0.0
        )
    )
    escape = bool(
        main_net is not None
        and main_net < 0.0
        and delta_5m is not None
        and (
            (
                delta_5m <= -10_000_000.0
                and amount > 0.0
                and -delta_5m / amount * 100.0 >= 2.0
            )
            or delta_5m <= -50_000_000.0
        )
    )
    return {
        "outflow_10m_confirmed": int(confirmed),
        "outflow_5m_escape": int(escape),
        "outflow_unknown": int(unknown),
    }


def record_seal(code: str, seal_amount: float | None, sealed: bool, today_iso: str) -> dict:
    """封板时记当日峰值并算最新缩水%；未封板/无封单/峰值不足槛返回空 dict。

    缩水%=（峰值−最新）÷峰值：回封但封单远小于早盘峰值照样显形（弱回封）。
    峰值门槛内才出字段（小封单缩水是噪声）；信号档判定在 compute_signals。"""
    global _seal_day
    if not sealed or seal_amount is None or seal_amount <= 0:
        return {}
    with _samples_lock:
        if _seal_day != today_iso:
            _seal_day = today_iso
            _seal_peaks.clear()
        # 软上限外的新票小封单不收录（护栏）；已收录的继续更新，峰值≥门槛的照收
        if (
            code not in _seal_peaks
            and len(_seal_peaks) >= _SEAL_PEAK_TRACK_CAP
            and seal_amount < SEAL_PEAK_MIN_YI * 1e8
        ):
            return {}
        peak = max(_seal_peaks.get(code, 0.0), seal_amount)
        _seal_peaks[code] = peak
        if peak < SEAL_PEAK_MIN_YI * 1e8:
            return {}
        shrink = (peak - seal_amount) / peak * 100
        return {
            "seal_peak_yi": round(peak / 1e8, 2),
            "seal_shrink_pct": round(shrink, 1),
        }


def record_limits(
    code: str, limit_up: float | None, limit_down: float | None, today_iso: str,
) -> dict:
    """写入本帧非空的涨跌停价，返回当日已知值；跨日清空，从未取到返回空 dict。"""
    global _limit_day
    with _samples_lock:
        if _limit_day != today_iso:
            _limit_day = today_iso
            _limit_prices.clear()
        known = _limit_prices.setdefault(code, {})
        if limit_up is not None:
            known["limit_up"] = limit_up
        if limit_down is not None:
            known["limit_down"] = limit_down
        return dict(known)


def reset_limit_alert_state() -> None:
    """清空分次炸板与封单衰减状态机（供单测隔离使用）。"""
    global _limit_alert_day, _limit_alert_hydrated_day
    with _samples_lock:
        _limit_alert_state.clear()
        _limit_alert_day = ""
        _limit_alert_hydrated_day = ""


def hydrate_broken_episodes(today_iso: str) -> None:
    """冷启动水化当日已炸板集合（2026-12-15 拍板）：盘中重启不把二炸失忆成首炸。"""
    global _limit_alert_day, _limit_alert_hydrated_day
    with _samples_lock:
        if _limit_alert_hydrated_day == today_iso:
            return
    broken_codes: set[str] = set()
    try:
        with closing(get_conn()) as conn:
            rows = conn.execute(
                "SELECT symbols FROM market_limit_snapshots"
                " WHERE trade_date=? AND direction='broken' AND symbols IS NOT NULL",
                (today_iso,),
            ).fetchall()
        for (raw_symbols,) in rows:
            try:
                parsed = json.loads(raw_symbols or "[]")
            except (TypeError, ValueError):
                continue
            if not isinstance(parsed, list):
                continue
            for sym in parsed:
                digits = re.sub(r"\D", "", str(sym or ""))
                if len(digits) >= 6:
                    broken_codes.add(digits[-6:])
    except Exception:
        logger.debug("hydrate_broken_episodes_failed day=%s", today_iso, exc_info=True)
    with _samples_lock:
        if _limit_alert_day != today_iso:
            _limit_alert_day = today_iso
            _limit_alert_state.clear()
        for c in broken_codes:
            st = _limit_alert_state.setdefault(c, {
                "broken_episodes": 0,
                "in_zha_ban": False,
                "zha_ban_pending_since": None,
                "seal_decay_pending_since": None,
            })
            if st["broken_episodes"] < 1:
                st["broken_episodes"] = 1
        _limit_alert_hydrated_day = today_iso


def _is_book_sealed(
    price: float | None, limit_up: float | None, book: dict | None,
) -> bool:
    """盘口同帧真封板机械硬闸（2026-12-15 拍板）：
    除行情现价 >= 涨停价外，盘口自带 bid1_price / ask_vol / book_price 时须同时满足：
    买一价在涨停价、卖五档无委卖、盘口同帧现价亦在涨停价——消灭 quotes 与 orderbook
    跨秒撕裂把普通买一挂单冒充涨停封单误报 seal_decay。"""
    if price is None or limit_up is None or price < limit_up - 1e-4:
        return False
    if not book:
        return True
    bid1 = _f(book.get("bid1_price"))
    if bid1 is not None and bid1 < limit_up - 1e-4:
        return False
    ask_vol = _f(book.get("ask_vol"))
    if ask_vol is not None and ask_vol > 0:
        return False
    book_price = _f(book.get("book_price"))
    if book_price is not None and book_price < limit_up - 1e-4:
        return False
    return True


def _is_book_already_resealed(limit_up: float | None, book: dict | None) -> bool:
    """quotes 拍到开板价但数秒后盘口已真回封（买一=涨停价、卖量=0、盘口现价=涨停价）。"""
    if limit_up is None or not book:
        return False
    bid1 = _f(book.get("bid1_price"))
    ask_vol = _f(book.get("ask_vol"))
    book_price = _f(book.get("book_price"))
    return bool(
        bid1 is not None and bid1 >= limit_up - 1e-4
        and ask_vol is not None and ask_vol == 0
        and book_price is not None and book_price >= limit_up - 1e-4
    )


def evaluate_limit_alert_state(
    code: str,
    today_iso: str,
    *,
    is_sealed: bool,
    is_zha_ban: bool,
    price: float | None,
    limit_up: float | None,
    avg_dev_pct: float | None,
    seal_shrink_pct: float | None,
    now_mono: float | None = None,
) -> dict:
    """推进单票涨停炸板/封单衰减确认状态机（2026-12-15 拍板）：
    - 第 1 次炸板（broken_episodes == 0）：0 延迟立即确认；
    - 第 2 次及以后炸板：须持续 ≥10s（10–20s 轮询窗）仍开板才确认；单帧距板回撤 ≥1.5%
      或直接跌破分时均价（avg_dev_pct < 0）走快轨直出，防核按钮漏报；
    - 封单衰减（seal_shrink_pct >= 40%）：持续 ≥10s 仍缩水才确认，滤掉回封爬坡与瞬时撤挂。
    """
    global _limit_alert_day
    now = _limit_alert_now() if now_mono is None else float(now_mono)
    with _samples_lock:
        if _limit_alert_day != today_iso:
            _limit_alert_day = today_iso
            _limit_alert_state.clear()
        st = _limit_alert_state.setdefault(code, {
            "broken_episodes": 0,
            "in_zha_ban": False,
            "zha_ban_pending_since": None,
            "seal_decay_pending_since": None,
        })

        zha_ban_confirmed = False
        if is_zha_ban:
            if st["in_zha_ban"]:
                st["zha_ban_pending_since"] = None
                zha_ban_confirmed = True
            elif st["broken_episodes"] == 0:
                st["broken_episodes"] = 1
                st["in_zha_ban"] = True
                st["zha_ban_pending_since"] = None
                zha_ban_confirmed = True
            else:
                drop_pct = (
                    (limit_up - price) / limit_up * 100.0
                    if (limit_up is not None and price is not None and limit_up > 0)
                    else 0.0
                )
                fast_track = (
                    drop_pct >= ZHA_BAN_FAST_DROP_PCT
                    or (avg_dev_pct is not None and avg_dev_pct < 0)
                )
                if fast_track:
                    st["broken_episodes"] += 1
                    st["in_zha_ban"] = True
                    st["zha_ban_pending_since"] = None
                    zha_ban_confirmed = True
                elif st["zha_ban_pending_since"] is None:
                    st["zha_ban_pending_since"] = now
                    logger.info(
                        "watch_zha_ban_repeat_pending code=%s next_episode=%d price=%.2f drop_pct=%.2f",
                        code, st["broken_episodes"] + 1, price or 0.0, drop_pct,
                    )
                elif now - st["zha_ban_pending_since"] >= ZHA_BAN_REPEAT_CONFIRM_SECONDS:
                    st["broken_episodes"] += 1
                    st["in_zha_ban"] = True
                    st["zha_ban_pending_since"] = None
                    zha_ban_confirmed = True
        else:
            if st["zha_ban_pending_since"] is not None:
                logger.info(
                    "watch_zha_ban_repeat_filtered code=%s elapsed=%.1fs",
                    code, now - st["zha_ban_pending_since"],
                )
                st["zha_ban_pending_since"] = None
            if is_sealed and st["in_zha_ban"]:
                st["in_zha_ban"] = False

        raw_decay = bool(
            is_sealed
            and seal_shrink_pct is not None
            and seal_shrink_pct >= SEAL_DECAY_THRESHOLD
        )
        seal_decay_confirmed = False
        if raw_decay:
            if st["seal_decay_pending_since"] is None:
                st["seal_decay_pending_since"] = now
                logger.info(
                    "watch_seal_decay_pending code=%s shrink_pct=%.1f",
                    code, seal_shrink_pct,
                )
            elif now - st["seal_decay_pending_since"] >= SEAL_DECAY_CONFIRM_SECONDS:
                seal_decay_confirmed = True
        else:
            if st["seal_decay_pending_since"] is not None:
                logger.info(
                    "watch_seal_decay_filtered code=%s elapsed=%.1fs",
                    code, now - st["seal_decay_pending_since"],
                )
                st["seal_decay_pending_since"] = None

        return {
            "zha_ban_confirmed": zha_ban_confirmed,
            "zha_ban_episode": st["broken_episodes"],
            "seal_decay_confirmed": seal_decay_confirmed,
        }


def _parse_bkzj_rows(payload: dict) -> list[dict]:
    """getbkzj 响应 → 板块行（name 已剥Ⅱ/Ⅲ，pct_chg 浮点%）。

    f3 单位=百分×100（546=5.46%，2026-10-08 盘中蓄电池领涨实测）；缺值/
    非数值行跳过；同基名多层（综合Ⅱ/综合Ⅲ）后见胜出——与 clist 键规则同。"""
    def _key(name: str) -> str:
        return name[:-1] if name.endswith(("Ⅱ", "Ⅲ")) else name

    diff = ((payload or {}).get("data") or {}).get("diff")
    if not isinstance(diff, list):
        return []
    out: dict[str, dict] = {}
    for row in diff:
        name = _key(str(row.get("f14") or ""))
        pct = row.get("f3")
        if not name or not isinstance(pct, (int, float)) or isinstance(pct, bool):
            continue
        out[name] = {"name": name, "code": str(row.get("f12") or ""), "pct_chg": pct / 100.0}
    return list(out.values())


def _bkzj_board_rows(kind: str) -> list[dict]:
    """data.eastmoney getbkzj 板块池（board_index 主源，2026-10-08 升位）。

    东财封锁按子域精确打击（2026-10-08 实测）：push2 家族对 urllib 掐
    TLS，data.eastmoney.com 的 dataapi 活着且 urllib 直接可用。实测各维
    度全面优于 push2 clist：f3/f62 双请求各 ~0.25s（断供期 push2 两 kind
    各 12s 超时）、行业 496 行概念 128 行单页拿全（pageSize=500，无 clist
    f3 排序跨页漂移老坑）、f62 主力净额全覆盖（与 clist 同字段同口径）。

    双请求合并：f3 榜为宇宙（name/pct_chg/code），f62 榜按 f12 补资金
    （元→亿）；f62 榜缺的置 None（宁缺勿猜）；f3 榜外的 f62 行丢弃。
    失败抛异常由调用方降级 push2 → THS。"""
    pool_code = {"concept": "m:90+s:4", "industry": "m:90+t:2", "theme": "m:90+t:3"}[kind]
    common_headers = {"Referer": "https://data.eastmoney.com/bkzj/"}
    f3_payload = emhttp.get_json(
        "https://data.eastmoney.com/dataapi/bkzj/getbkzj",
        params={"key": "f3", "code": pool_code, "pageSize": 500},
        timeout=10,
        headers=common_headers,
    )
    rows = _parse_bkzj_rows(f3_payload)
    if not rows:
        raise RuntimeError(f"getbkzj 空响应: {kind}")
    # f62 榜失败不拖垮主源（涨跌幅可用，资金降级 None）——半数据好过没数据
    try:
        f62_payload = emhttp.get_json(
            "https://data.eastmoney.com/dataapi/bkzj/getbkzj",
            params={"key": "f62", "code": pool_code, "pageSize": 500},
            timeout=10,
            headers=common_headers,
        )
        fund_by_code = {
            str(r.get("f12") or ""): r.get("f62")
            for r in ((f62_payload.get("data") or {}).get("diff") or [])
            if isinstance(r.get("f62"), (int, float))
        }
    except Exception:
        logger.warning("bkzj_f62_down_fund_degraded kind=%s", kind, exc_info=True)
        fund_by_code = {}
    for row in rows:
        fund = fund_by_code.get(row["code"])
        row["fund_yi"] = round(fund / 1e8, 2) if isinstance(fund, (int, float)) else None
    return rows


def board_index() -> dict[str, dict]:
    """板块索引：剥Ⅱ/Ⅲ后的基名 → {"code": BK码, "pct": 涨跌幅, "fund_yi": 主力净额}。

    f100 行业名（白酒Ⅱ → 白酒）大多落在行业板块池，但东财把白酒、电池等
    细分放在概念池——两池同名时行业口径优先（后写覆盖），行业池取不到再落
    概念池。**板块名单本身也带Ⅱ/Ⅲ后缀**（照明设备Ⅱ/其他电子Ⅲ…）：不剥则
    池侧已剥后缀的认知行业名全部失配，整条涨停线被静默丢弃（9/16 审查实锤：
    化工制品5板/其他电子4板等9个板块16个涨停没进推送宇宙）。剥后同基名多
    层级（约39组）按同规则去重：行业池覆盖概念池，同池内取后见。

    2026-09-21 盘中实锤修复（板块失配告警连环误报的根因）：
    ① 拉取改按板块代码（f12）稳定排序——默认 f3 实时涨跌排名在跨页请求
       间隙重排，边界板块两页皆漏（东财行业池扩到496板块5页后每轮漏
       1-6个、逐轮漂移，汽车零部件/半导体/通信设备等整线被误判失配）；
    ② 与上一轮索引并集兜底：本轮仍漏采/单页失败的板块保留旧条目（涨幅/
       净额沿用上轮值，下一轮好数据自然覆盖）。宇宙只增不减直至重启——
       东财日内不改板块名单，盘后改名/删板的旧键也不会再被池引用。
    """
    with _caches_lock:
        cached = _boards_cache["index"]
        if cached is not None and time.monotonic() - _boards_cache["at"] < INDUSTRY_MAP_TTL:
            return cached
    import tushare_client as tc

    def _key(name: str) -> str:
        return name[:-1] if name.endswith(("Ⅱ", "Ⅲ")) else name

    fetched: dict[str, dict] = {}
    em_down = False
    # 主源：data.eastmoney bkzj（2026-10-08 12:53 拍板升位）——push2 家族
    # 断供期它反而是唯一活口且更快（0.25s vs 12s 超时×2），正常期双请求
    # 合并也只 ~0.5s。三池：概念/主题/行业，行业后写同名胜出；主题池
    # （504 板块）载光通信模块/CPO概念/液冷服务器等交易身份对照宇宙
    try:
        for kind in ("concept", "theme", "industry"):
            for board in _bkzj_board_rows(kind):
                fetched[board["name"]] = {
                    "code": board["code"],
                    "pct": float(board["pct_chg"]),
                    "fund_yi": board.get("fund_yi"),  # 板块当日主力净额（亿）
                }
    except Exception:
        em_down = True
        logger.warning("board_index_bkzj_down", exc_info=True)
    if not fetched or em_down:
        # push2 clist 兜底（原主源降位）：bkzj 挂才走。半途挂不放大——
        # 已拉到的留用，与 bkzj 结果并集。bkzj 全挂（fetched 空）时保持
        # 原「行业池后写覆盖概念池」语义；bkzj 半成功时不覆盖主源值
        bkzj_keys = set(fetched)
        try:
            for kind in ("concept", "industry"):
                for board in tc._eastmoney_board_rows(kind, sort_fid="f12"):
                    name = str(board.get("name") or "")
                    pct = board.get("pct_chg")
                    if not name or not isinstance(pct, (int, float)):
                        continue
                    key = _key(name)
                    if key in bkzj_keys:  # bkzj 已有的不覆盖（主源优先）
                        continue
                    fetched[key] = {
                        "code": str(board.get("code") or ""),
                        "pct": float(pct),
                        "fund_yi": board.get("fund_yi"),
                    }
            if fetched and bkzj_keys:
                logger.warning("board_index_push2_fallback rows=%d", len(fetched))
        except Exception:
            logger.warning("board_index_push2_down kind_fetch_failed", exc_info=True)
    if not fetched:
        # 东财断供兜底（2026-09-30 第5线，push 板块索引挂→「板块索引暂不可用」）：
        # sector_snapshots（同花顺 881 行业）三件全——pct_chg + main_net_inflow(元)
        # + limit_ups。code 置空（推送宇宙只需名/pct/fund），fund_yi 元→亿对齐
        # 东财口径；隔档降级（当日档 15:00 后才落）标 source=ths_fallback。
        today_iso = datetime.now().astimezone().date().isoformat()
        try:
            with closing(get_conn()) as conn:
                rows = conn.execute(
                    "SELECT trade_date, sector_name, pct_chg, main_net_inflow "
                    "FROM sector_snapshots WHERE trade_date<=? "
                    "ORDER BY trade_date DESC LIMIT 90",
                    (today_iso,),
                ).fetchall()
            if rows:
                latest_day = rows[0]["trade_date"]
                for r in rows:
                    if r["trade_date"] != latest_day:
                        continue
                    name = _key(str(r["sector_name"] or ""))
                    pct = r["pct_chg"]
                    fund = r["main_net_inflow"]
                    if name and isinstance(pct, (int, float)):
                        fetched[name] = {
                            "code": "",
                            "pct": float(pct),
                            "fund_yi": round(fund / 1e8, 2)
                            if isinstance(fund, (int, float)) else None,
                            "source": "ths_fallback",
                        }
                logger.warning(
                    "board_index_ths_fallback rows=%d day=%s（东财断供降级，"
                    "概念池板块缺失）", len(fetched), latest_day,
                )
        except Exception:
            logger.warning("board_index_ths_fallback_failed", exc_info=True)
    with _caches_lock:
        previous = _boards_cache["index"]
        # 东财正常日不与同花顺隔档混写：全量东财成功时照旧并集；只有本轮
        # fetched 为空(兜底或双空)时沿用旧索引——兜底数据也不覆盖已有东财值
        merged = {**(previous or {}), **fetched} if fetched else (previous or {})
        _boards_cache["at"] = time.monotonic()
        _boards_cache["index"] = merged
        # 板块源断供旗（2026-10-03 复查）：THS 兜底接住也要记——90/881 部分
        # 覆盖对失配行等于缺源；快照层读旗把 board_index 披露进 source_gaps，
        # 行级据此区分「板块缺源」与「无板块对照」。EM 恢复轮次自愈摘除
        _boards_cache["em_down"] = em_down
    return merged


def board_pct_map() -> dict[str, float]:
    """板块名 → 当日涨跌%。东财 clist 断供时回退同花顺行业快照（2026-09-30）。

    断供期间 board_index 首拉即挂会打掉整页盯单快照；sector_snapshots（同花
    顺 881 行业，每天 90 行正常落库）的 pct_chg 按剥后缀基名对齐——覆盖不
    了概念池（CPO/PCB 板块对照缺），行业对照照常。"""
    try:
        return {name: entry["pct"] for name, entry in board_index().items()}
    except Exception:
        logger.warning("board_pct_map_eastmoney_down_ths_fallback", exc_info=True)
    today_iso = datetime.now().astimezone().date().isoformat()
    out: dict[str, float] = {}
    try:
        with closing(get_conn()) as conn:
            # 当日档盘中未落（同花顺快照 15:00 后才写），取 ≤今日最近一份；
            # 板块涨跌是盘中实时量，隔档只做降级对照（比整页挂掉好）
            row = conn.execute(
                "SELECT trade_date, sector_name, pct_chg FROM sector_snapshots "
                "WHERE trade_date<=? ORDER BY trade_date DESC LIMIT 90",
                (today_iso,),
            ).fetchall()
            # 只取最近那个交易日的行（LIMIT 90 可能跨日混合）
            if row:
                latest_day = row[0]["trade_date"]
                for r in row:
                    if r["trade_date"] != latest_day:
                        continue
                    name = str(r["sector_name"] or "")
                    pct = r["pct_chg"]
                    if name and isinstance(pct, (int, float)):
                        out[strip_industry_suffix(name)] = float(pct)
    except Exception:
        logger.warning("board_pct_map_ths_fallback_failed", exc_info=True)
    if not out:
        raise RuntimeError("board_pct_map 两路均失败（东财断供+同花顺无档）")
    return out


def _line_sector_for(industry: str, today_iso: str) -> dict | None:
    """行业名 → 推送引擎当前成线板块（懒加载防环：推送模块顶层 import 本模块）。
    推送模块不可用/无缓存时返回 None，徽标不亮，不挡快照。"""
    try:
        import watchlist_push

        return watchlist_push.line_sector_for(industry, today_iso)
    except Exception:
        logger.debug("watchlist_mainline_lookup_failed industry=%s", industry, exc_info=True)
        return None


# 板块资金窗（2026-09-17 第二批）：盘中节奏最新检查点的动态新方向成员
# window_flow_yi=相邻检查点净额差分（板块口径）。名字空间=盘中节奏的显示名，
# 与 f100 行业名可能失配——失配就不注入（行内降级不显示），不硬凑
_board_flow_cache: dict = {"at": 0.0, "day": "", "map": {}}
_BOARD_FLOW_TTL_SECONDS = 60.0


def board_fund_window_map_from_summary(summary: dict) -> dict[str, dict]:
    """纯函数：盘中节奏 summary（camp_flows）→ {板块名: {window_flow_yi, flow_yi}}。
    只收 window_flow_yi 非空的成员（无窗=首个检查点前，不冒充 0）。"""
    board_map: dict[str, dict] = {}
    for camp in summary.get("camp_flows") or []:
        for member in camp.get("members") or []:
            key = member.get("sector_display") or member.get("sector")
            if not key or member.get("window_flow_yi") is None:
                continue
            board_map[str(key)] = {
                "window_flow_yi": member["window_flow_yi"],
                "flow_yi": member.get("flow_yi"),
            }
    return board_map


def board_fund_window_map() -> dict[str, dict]:
    """最新检查点的板块资金窗（TTL 60s）。

    2026-12-10 L2 进化审修复：原先只读 camp_flows 导致仅覆盖 ~15 个动态概念、38 个固定核心行业
    （半导体材料/半导体设备/通信/白酒/银行/机械设备等）全部失配返回 None。现优先从
    sector_balance_timeline.get_intraday_balance_delta 提取全部 38 固定行业 + 在榜动态板
    （按 board_code 与板块名双键索引，附 delta_pct_chg 与 pullback_pct），无有效帧时回退原 camp_flows。
    """
    now = datetime.now().astimezone()
    today_iso = now.date().isoformat()
    with _caches_lock:
        if (
            _board_flow_cache["day"] == today_iso
            and time.monotonic() - _board_flow_cache["at"] < _BOARD_FLOW_TTL_SECONDS
        ):
            return _board_flow_cache["map"]
    board_map: dict[str, dict] = {}
    try:
        import sector_balance_timeline as sbt

        delta = sbt.get_intraday_balance_delta(today_iso)
        items = ((delta or {}).get("latest_frame") or {}).get("items") or []
        for item in items:
            entry = {
                "window_flow_yi": item.get("delta_net_yi"),
                "flow_yi": item.get("today_net_yi"),
                "delta_pct_chg": item.get("delta_pct_chg"),
                "pullback_pct": item.get("pullback_pct"),
                "peak_pct": item.get("peak_pct"),
                "board_code": item.get("board_code"),
            }
            if entry["window_flow_yi"] is None and entry["pullback_pct"] is None and entry["delta_pct_chg"] is None:
                continue
            for key in (item.get("board_code"), item.get("sector_display"), item.get("sector")):
                if key:
                    board_map[str(key)] = entry
    except Exception:
        logger.debug("watch_board_fund_window_delta_failed", exc_info=True)
    if not board_map:
        try:
            import market_sources as ms

            # window_flow_yi 是相邻检查点差分：必须读最新两行并走
            # _attach_window_flows（只读最新一行的 summary 里 window 恒 None）
            rows = ms._read_sector_snapshots(today_iso, limit=2)
            if rows:
                latest = ms._row_summary(rows[0])
                previous = ms._row_summary(rows[1]) if len(rows) > 1 else None
                board_map = board_fund_window_map_from_summary({
                    "camp_flows": ms._attach_window_flows(
                        latest["camp_flows"],
                        previous["camp_flows"] if previous else None,
                    ),
                })
        except Exception:
            logger.debug("watch_board_fund_window_failed", exc_info=True)
    with _caches_lock:
        _board_flow_cache.update({"at": time.monotonic(), "day": today_iso, "map": board_map})
    return board_map


def _f(value) -> float | None:
    """push2 数值字段：fltt=2 下正常返回数字，停牌/无值返回 '-' 或 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _secid(code: str) -> str:
    # 沪市：60/68 开头与 900 B股；深市与北交所(8/4/92 开头)均为 0 前缀
    market = 1 if code.startswith("6") or code.startswith("90") else 0
    return f"{market}.{code}"


def strip_industry_suffix(name: str) -> str:
    """f100 行业名带 Ⅱ/Ⅲ 后缀（白酒Ⅱ → 白酒），板块名无后缀，剥掉才能对齐。"""
    base = str(name or "").strip()
    if base.endswith(("Ⅱ", "Ⅲ")):
        base = base[:-1]
    return base


# tushare(申万式)行业名 → 同花顺90行业池名（2026-10-08 断供期对照链兜底）。
# 来源：110 申万名 × 90 THS 名精确/唯一包含匹配 + 高置信度人工核对；
# 拿不准的不进表（失配行照旧「无对照」不硬凑）。东财恢复后 f100 实时值
# 接管权威口径，本表只在 board 对照失配时兜底。
_TUSHARE_TO_THS_INDUSTRY: dict[str, str] = {
    "种植业": "种植业与林业",
    "林业": "种植业与林业",
    "软件服务": "软件开发",
    "IT设备": "计算机设备",
    "专用机械": "专用设备",
    "机械基件": "工程机械",
    "化工原料": "化学原料",
    "化纤": "化学纤维",
    "普钢": "钢铁",
    "特种钢": "钢铁",
    "钢加工": "钢铁",
    "焦炭加工": "煤炭开采加工",
    "煤炭开采": "煤炭开采加工",
    "石油开采": "油气开采及服务",
    "石油加工": "石油加工贸易",
    "石油贸易": "贸易",
    "水力发电": "电力",
    "火力发电": "电力",
    "新型电力": "电力",
    "供气供热": "燃气",
    "水务": "环保设备",
    "环境保护": "环境治理",
    "水泥": "建筑材料",
    "玻璃": "建筑材料",
    "其他建材": "建筑材料",
    "矿物制品": "非金属材料",
    "陶瓷": "非金属材料",
    "建筑工程": "建筑装饰",
    "装修装饰": "建筑装饰",
    "房产服务": "房地产",
    "全国地产": "房地产",
    "区域地产": "房地产",
    "园区开发": "房地产",
    "生物制药": "生物制品",
    "中成药": "中药",
    "医疗保健": "医疗器械",
    "影视音像": "影视院线",
    # 出版业→出版：THS 池无出版行并文化传媒；东财 bkzj/clist 池有细分「出版」
    "出版业": "出版",
    "出版": "出版",
    "广告包装": "包装印刷",
    "染料涂料": "化学制品",
    "日用化工": "美容护理",
    "文教休闲": "教育",
    "旅游景点": "旅游及酒店",
    "旅游服务": "旅游及酒店",
    "酒店餐饮": "旅游及酒店",
    "酒店": "旅游及酒店",
    "餐饮": "食品加工制造",
    "公共交通": "公路铁路运输",
    "公路": "公路铁路运输",
    "铁路": "公路铁路运输",
    "路桥": "公路铁路运输",
    "仓储物流": "物流",
    "水运": "港口航运",
    "港口": "港口航运",
    "空运": "机场航运",
    "机场": "机场航运",
    "航空": "机场航运",
    "船舶": "军工装备",
    "运输设备": "轨交设备",
    "摩托车": "汽车整车",
    "汽车配件": "汽车零部件",
    "汽车服务": "汽车服务及其他",
    "电器仪表": "其他电子",   # 华盛昌等检测仪器：THS 90 池无仪器仪表行，就近归其他电子
    "电气设备": "电网设备",
    "元器件": "元件",
    "电器连锁": "零售",
    "百货": "零售",
    "超市连锁": "零售",
    "商贸代理": "零售",
    "批发业": "贸易",
    "商品城": "零售",
    "其他商业": "零售",
    "铜": "工业金属",
    "铝": "工业金属",
    "铅锌": "工业金属",
    "黄金": "贵金属",
    "农药化肥": "农化制品",
    "饲料": "农产品加工",
    "渔业": "养殖业",
    "农业综合": "综合",
    "综合类": "综合",
    "啤酒": "饮料制造",
    "软饮料": "饮料制造",
    "红黄酒": "饮料制造",
    "乳制品": "食品加工制造",
    "食品": "食品加工制造",
    "服饰": "服装家纺",
    "纺织": "纺织制造",
    "纺织机械": "工程机械",
    "化工机械": "专用设备",
    "农用机械": "专用设备",
    "机床制造": "自动化设备",
    "轻工机械": "通用设备",
    "电信运营": "通信服务",
}


# ---------------------------------------------------------------- 板块归属成分反查
# （2026-10-08 收口：名字对照链猜错 3/6 实锤——猜永远猜不准，改用成分验证）


def _fetch_em2016(code: str) -> str:
    """emweb F10 CompanySurvey 的 EM2016：东财自家行业三段式分类。

    emweb.securities.eastmoney.com 不在 push2 封锁集，urllib 直接可用。
    gzip 响应需解压；失败抛异常由调用方降级。"""
    import urllib.request

    market = "SH" if str(code).startswith(("6", "9")) else "SZ"
    url = (
        "https://emweb.securities.eastmoney.com/PC_HSF10/CompanySurvey/PageAjax"
        f"?code={market}{code}"
    )
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0", "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=8) as resp:
        raw = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
    data = json.loads(raw.decode("utf-8"))
    rows = data.get("jbzl") or []
    return str(rows[0].get("EM2016") or "") if rows else ""


def _em2016_candidates(em2016: str) -> list[str]:
    """EM2016 三段式 → 候选板块名（末段最细优先，然后中段、首段）。

    「电子设备-光电子器件-光学元件」→ [光学元件, 光电子器件, 电子设备]
    ——末段常与池内细分名直接同名（光学元件/仪器仪表实测）。"""
    text = str(em2016 or "").strip()
    if not text:
        return []
    parts = [p.strip() for p in text.split("-") if p.strip()]
    return list(reversed(parts))


def _bkzj_pool_codes() -> dict[str, str]:
    """bkzj 行业池 名→BK码（复用 board_index 主源缓存，无则现拉）。"""
    return {name: str(entry.get("code") or "") for name, entry in board_index().items()}


def _bkzj_board_members(bk_code: str) -> set[tuple[str, str]]:
    """bkzj 成分接口：板块 BK 码 → {(股票码, 名称)}（code=b:BKxxxx）。"""
    payload = emhttp.get_json(
        "https://data.eastmoney.com/dataapi/bkzj/getbkzj",
        params={"key": "f3", "code": f"b:{bk_code}", "pageSize": 500},
        timeout=10,
        headers={"Referer": "https://data.eastmoney.com/bkzj/"},
    )
    diff = ((payload or {}).get("data") or {}).get("diff") or []
    return {(str(r.get("f12") or ""), str(r.get("f14") or "")) for r in diff}


def _resolve_board_by_constituents(code: str, candidates: list[str]) -> dict | None:
    """候选板块逐个验成分：票在 → 真实归属 {name, code}。

    候选顺序=粒度从细到粗。候选名不在池（EM2016 分类粒度≠池粒度）时，
    用包含匹配扩展候选（仪器仪表 → 池内 电工仪器仪表/仪器仪表…）；
    同候选多板块命中按池序首个含票者。全不含 → None（宁缺勿猜）。"""
    pool = _bkzj_pool_codes()
    for cand in candidates:
        bks: list[str] = []
        if cand in pool:
            bks.append(cand)
        # 包含扩展：候选是池名的子串（通用设备 ⊃ 专用设备类不含，仪器仪表
        # ⊂ 电工仪器仪表 双向试）
        bks.extend(name for name in pool if name != cand and (cand in name or name in cand))
        for name in bks:
            members = _bkzj_board_members(pool[name])
            if any(m_code == code for m_code, _ in members):
                return {"name": name, "code": pool[name]}
    return None


# 盯单交易身份覆盖（2026-10-08 15:22 用户拍板，对齐推送引擎
# _STOCK_INDUSTRY_OVERRIDES 的 identity 惯例）：code → 板块名。
# 交易身份优先于 EM2016 官方行业——用户认知里华盛昌是 CPO/光模块票
# （实测 ∈ 光通信模块 BK1136, 121 只，与天洋新材同池；不在 CPO概念
# BK1128），对照应挂光通信模块。身份变更改此表即生效（覆盖重写）。
_WATCH_BOARD_OVERRIDES: dict[str, str] = {
    "002980": "光通信模块",   # 华盛昌：官方=电工仪器仪表，交易身份=光模块（CPO 链仪表检测）
}


def _fill_board_codes(watch: list[dict]) -> list[dict]:
    """board_code 空的票：身份覆盖优先 → EM2016 候选 → 成分反查 → 落库。

    身份覆盖票（_WATCH_BOARD_OVERRIDES）：目标板块在池才写（池切换期保留
    旧值）；已对齐的零成本跳过。EM2016 反查路径不变；任何源挂掉保留原值
    不打掉快照。板块归属静态，一次落库终身使用。"""
    missing = [row for row in watch if not str(row.get("board_code") or "").strip()]
    # 覆盖票即使已有 board_code 也要校准（身份变更改表即生效）。stale 判断
    # 需要把表目标名解析成 code（一次池查询，50s TTL 内多票复用），解析后
    # 与行内 board_code 相同则零成本跳过
    override_codes = set(_WATCH_BOARD_OVERRIDES)
    if not missing and not (override_codes & {str(r.get("code")) for r in watch}):
        return watch
    filled = [dict(row) for row in watch]
    pool: dict[str, str] | None = None
    updates: dict[str, tuple[str, str]] = {}  # code → (board_code, industry)

    def _pool_once() -> dict[str, str]:
        nonlocal pool
        if pool is None:
            try:
                pool = _bkzj_pool_codes()
            except Exception:
                logger.debug("board_code_pool_failed", exc_info=True)
                pool = {}
        return pool

    override_pool = _pool_once() if override_codes & {str(r.get("code")) for r in watch} else {}

    for row in filled:
        code = str(row["code"])
        # ① 身份覆盖优先（含已有 board_code 的校准）
        target = _WATCH_BOARD_OVERRIDES.get(code)
        if target:
            bk = override_pool.get(target)
            if not bk:
                continue  # 池失配/池挂：保留原值（覆盖票原本就有 board_code）
            if str(row.get("board_code") or "") == bk:
                row["industry"] = target  # 名字校准（code 已对）
                continue
            row["board_code"] = bk
            row["industry"] = target
            updates[code] = (bk, target)
            continue  # 覆盖票不走官方行业反查
        # ② EM2016 → 成分反查（仅 board_code 空的票）
        if str(row.get("board_code") or "").strip():
            continue
        try:
            em2016 = _fetch_em2016(code)
            resolved = _resolve_board_by_constituents(code, _em2016_candidates(em2016))
        except Exception:
            logger.debug("board_code_resolve_failed code=%s", code, exc_info=True)
            continue
        if resolved:
            row["board_code"] = resolved["code"]
            row["industry"] = resolved["name"]
            updates[code] = (resolved["code"], resolved["name"])
    if updates:
        try:
            conn = get_conn()
            try:
                for code, (bk, industry) in updates.items():
                    conn.execute(
                        "UPDATE watchlist_stocks SET board_code=?, industry=? WHERE code=?",
                        (bk, industry, code),
                    )
                conn.commit()
            finally:
                conn.close()
        except Exception:
            logger.warning("board_code_backfill_db_failed", exc_info=True)
    return filled


def _lookup_board_pct(
    industry: str | None,
    pct_map: dict[str, float],
    board_code: str | None = None,
    board_idx: dict[str, dict] | None = None,
) -> float | None:
    """行业名 → 板块涨跌%：board_code 优先（唯一可信）→ 原名直查 →
    申万名对照转译再查（兜底链）。

    code 对齐是收口通道（2026-10-08）：成分反查落库的 board_code 直查
    board_idx 的同 code 条目——名字体系差异彻底无关。无 code 或 code
    未命中（池切换期）回落名字链。两级名字失配返回 None（行级「无板块
    对照」，诚实降级不硬凑）。"""
    if board_code and board_idx:
        for entry in board_idx.values():
            if str(entry.get("code") or "") == board_code:
                pct = entry.get("pct")
                return float(pct) if isinstance(pct, (int, float)) else None
    name = str(industry or "").strip()
    if not name:
        return None
    if name in pct_map:
        return pct_map[name]
    mapped = _TUSHARE_TO_THS_INDUSTRY.get(name)
    if mapped and mapped in pct_map:
        return pct_map[mapped]
    return None


# ---------------------------------------------------------------- DB CRUD


def _ensure_table(conn) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS watchlist_stocks (
            code     TEXT PRIMARY KEY,
            name     TEXT DEFAULT '',
            industry TEXT DEFAULT '',
            added_at TEXT NOT NULL
        )
        """
    )
    # 板块归属收口（2026-10-08）：成分反查得到的东财板块 code——盘中对照
    # 按 code 直查（唯一可信通道），空=未反查走名字链降级
    ensure_columns(conn, "watchlist_stocks", {"board_code": "TEXT DEFAULT ''"})
    conn.commit()


def list_watchlist() -> list[dict]:
    conn = get_conn()
    _ensure_table(conn)
    try:
        rows = conn.execute(
            "SELECT code, name, industry, board_code, added_at "
            "FROM watchlist_stocks ORDER BY added_at, code"
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


# ---------------- 自选↔复盘池镜像同步（2026-10-09 拍板） ----------------
# 语义：自选为源、复盘池为当日镜像——加自选自动入当天复盘池（priority='watch'
# 标记来源），删自选自动删当日池中该票的 pending 镜像行。已进复盘流程
# （in_progress/completed）的行是人工成果不删；池里手工添加的非镜像行不动。
# 同步失败静默（记日志）——镜像不阻断自选主流程。

_POOL_PRIORITY = "watch"
_POOL_SYNC_START_MINUTE = 15 * 60 + 10   # 15:10 起（收盘定格后）


def _cleanup_auto_watch_rules(conn, code: str) -> None:
    """移出自选时同事务清理该票自动盯单规则（流出规则 + 复盘同步规则），杜绝下轮快照前继续触发。"""
    if not code or not _table_exists(conn, "watch_rules"):
        return
    conn.execute(
        "DELETE FROM watch_rules WHERE code = ? AND (id LIKE 'auto:outflow:%' OR origin = 'review_sync')",
        (code,),
    )


def _pool_trade_date(now: datetime | None = None) -> str:
    """复盘池记账日：最近已收盘交易日（非交易日与交易日 15:10 前均回落上一收盘日）。

    2026-12-21 进化审 Shape A：与个股复盘（按已发布收盘日）同源对齐；交易日 00:00–08:59
    补跑窗与盘中尚未收盘，禁止把未开盘当日提前写入 review_pool。
    """
    import tushare_client as tc

    cn_tz = ZoneInfo("Asia/Shanghai")
    current = now if now is not None else datetime.now(cn_tz)
    current = current.replace(tzinfo=cn_tz) if current.tzinfo is None else current.astimezone(cn_tz)
    today_iso = current.date().isoformat()
    latest_iso = tc._format_date(tc.resolve_calendar_trade_date(today_iso))
    if latest_iso == today_iso and (current.hour * 60 + current.minute) < _POOL_SYNC_START_MINUTE:
        prev_day_iso = (current.date() - timedelta(days=1)).isoformat()
        latest_iso = tc._format_date(tc.resolve_calendar_trade_date(prev_day_iso))
    return latest_iso


def _mirror_to_pool_add(code: str, name: str) -> None:
    """加自选 → 当日池 upsert 镜像行；已有行不覆盖人工 priority/status。"""
    try:
        date = _pool_trade_date()
        conn = get_conn()
        try:
            conn.execute(
                """INSERT INTO review_pool (review_date, symbol, name, priority, status)
                VALUES (?, ?, ?, ?, 'pending')
                ON CONFLICT(review_date, symbol) DO UPDATE SET
                    name=CASE WHEN excluded.name != '' THEN excluded.name ELSE review_pool.name END,
                    updated_at=datetime('now','localtime')""",
                (date, code, name, _POOL_PRIORITY),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        logger.warning("pool_mirror_add_failed code=%s", code, exc_info=True)


def _code_variants(code: str) -> tuple[str, ...]:
    """返回股票代码常见等价写法（6位裸码 + SH/SZ 后缀/前缀），防止盯单与复盘池口径失配漏删。"""
    raw = str(code or "").strip().upper()
    digits = "".join(ch for ch in raw if ch.isdigit())[-6:]
    if len(digits) != 6:
        return (raw,) if raw else ()
    ex = "SH" if digits.startswith(("5", "6", "9")) else "SZ"
    variants = [digits, f"{digits}.{ex}", f"{ex}{digits}", f"{ex.lower()}{digits}", f"{digits}.{ex.lower()}"]
    if raw and raw not in variants:
        variants.append(raw)
    return tuple(dict.fromkeys(variants))


def _table_exists(conn, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
        (table,),
    ).fetchone()
    return row is not None


def _active_holding_rows(conn, code: str) -> list[dict]:
    """查询 reviews 中该票（含等价写法）当前最新状态仍为 holding 的行。"""
    if not _table_exists(conn, "reviews"):
        return []
    variants = _code_variants(code)
    if not variants:
        return []
    placeholders = ",".join("?" for _ in variants)
    rows = conn.execute(
        f"""
        SELECT r.symbol, r.name, r.review_date, r.holding_cost, r.stop_price,
               r.initial_stop_price, r.entry_date, r.sector_name, r.setup_type, r.thesis
        FROM reviews r
        WHERE r.symbol IN ({placeholders})
          AND r.id = (
              SELECT r2.id FROM reviews r2
              WHERE r2.symbol = r.symbol
              ORDER BY r2.review_date DESC, r2.id DESC LIMIT 1
          )
          AND r.position_status = 'holding'
        """,
        variants,
    ).fetchall()
    return [dict(r) for r in rows]


def _mirror_to_pool_remove(code: str, *, include_in_progress: bool = False) -> int:
    """删自选 → 当日池该票镜像行删除。
    默认只删 status='pending'（保留既有单测契约）；include_in_progress=True 时
    连同尚未写完复盘的 in_progress 行一并清理（不误删已完成 done 的当日复盘）。"""
    try:
        date = _pool_trade_date()
        variants = _code_variants(code)
        if not variants:
            return 0
        placeholders = ",".join("?" for _ in variants)
        statuses = "('pending', 'in_progress')" if include_in_progress else "('pending')"
        with closing(get_conn()) as conn:
            if not _table_exists(conn, "review_pool"):
                return 0
            cursor = conn.execute(
                f"DELETE FROM review_pool WHERE review_date>=? AND symbol IN ({placeholders}) AND status IN {statuses}",
                (date, *variants),
            )
            conn.commit()
            return int(cursor.rowcount or 0)
    except Exception:
        logger.warning("pool_mirror_remove_failed code=%s", code, exc_info=True)
        return 0


def exit_holding_and_clean_pool(code: str, reason: str = "盘中盯单同步清仓") -> dict:
    """将当前仍为 holding 的票合规记为 exited（不删历史持仓记录），并同步移出盯单与当日复盘池。"""
    clean_code = "".join(ch for ch in str(code or "").strip() if ch.isdigit())[-6:]
    if not _CODE_RE.match(clean_code):
        raise ValueError("股票代码须为 6 位数字")
    date = _pool_trade_date()
    variants = _code_variants(clean_code)
    placeholders = ",".join("?" for _ in variants)
    exited_count = 0
    removed_pool = 0
    removed_watch = False
    with _watch_write_lock, closing(get_conn()) as conn:
        _ensure_table(conn)
        holdings = _active_holding_rows(conn, clean_code)
        for h in holdings:
            # 2026-12-08：宪法 §1 合规清仓——保留原持仓复盘记录，以当日 exited 行闭环
            target_date = max(date, str(h.get("review_date") or date))
            conn.execute(
                """INSERT INTO reviews (
                    symbol, name, review_date, position_status, next_action,
                    holding_cost, current_position, holding_shares, entry_date,
                    initial_stop_price, stop_price, sector_name, setup_type, thesis,
                    exit_date, exit_reason, updated_at
                ) VALUES (?, ?, ?, 'exited', 'sell', ?, 0, 0, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now','localtime'))
                ON CONFLICT(symbol, review_date) DO UPDATE SET
                    position_status='exited',
                    next_action='sell',
                    current_position=0,
                    holding_shares=0,
                    exit_date=excluded.exit_date,
                    exit_reason=CASE WHEN excluded.exit_reason != '' THEN excluded.exit_reason ELSE reviews.exit_reason END,
                    updated_at=datetime('now','localtime')""",
                (
                    h["symbol"],
                    h.get("name") or "",
                    target_date,
                    h.get("holding_cost"),
                    h.get("entry_date") or "",
                    h.get("initial_stop_price"),
                    h.get("stop_price"),
                    h.get("sector_name") or "",
                    h.get("setup_type") or "",
                    h.get("thesis") or "",
                    date,
                    str(reason or "盘中盯单同步清仓")[:200],
                ),
            )
            exited_count += 1
        if _table_exists(conn, "review_pool"):
            cur_p = conn.execute(
                f"DELETE FROM review_pool WHERE review_date >= ? AND symbol IN ({placeholders})",
                (date, *variants),
            )
            removed_pool = int(cur_p.rowcount or 0)
        cur_w = conn.execute("DELETE FROM watchlist_stocks WHERE code = ?", (clean_code,))
        _cleanup_auto_watch_rules(conn, clean_code)
        removed_watch = bool(cur_w.rowcount and cur_w.rowcount > 0)
        conn.commit()
    with _snapshot_lock:
        _snapshot_cache.update(at=0.0, payload=None)
    return {
        "ok": True,
        "code": clean_code,
        "pool_date": date,
        "exited_holding": exited_count > 0,
        "removed_from_pool": removed_pool,
        "removed_from_watchlist": removed_watch,
    }


def sync_all_to_pool() -> dict | None:
    """收盘全量同步（2026-10-09 方案A）：自选全表 upsert 进当日复盘池。

    覆盖存量自选——逐票镜像钩子只管「加/删动作时刻」，之前已在表里的票
    靠这个每日兜底。幂等可重跑；人工行（focus/holding、in_progress+）不
    被覆盖；日历失败返回 None（调度层跳过当日记账，下一周期重试）。
    """
    try:
        date = _pool_trade_date()
    except Exception:
        logger.warning("pool_full_sync_date_failed", exc_info=True)
        return None
    rows = list_watchlist()
    conn = get_conn()
    try:
        for row in rows:
            conn.execute(
                """INSERT INTO review_pool (review_date, symbol, name, priority, status)
                VALUES (?, ?, ?, ?, 'pending')
                ON CONFLICT(review_date, symbol) DO UPDATE SET
                    name=CASE WHEN excluded.name != '' THEN excluded.name ELSE review_pool.name END,
                    updated_at=datetime('now','localtime')""",
                (date, row["code"], row["name"] or "", _POOL_PRIORITY),
            )
        conn.commit()
    finally:
        conn.close()
    return {"date": date, "mirrored": len(rows)}


def add_watchlist(code: str) -> dict:
    code = str(code or "").strip()
    if not _CODE_RE.match(code):
        raise ValueError("股票代码须为 6 位数字")
    if code.startswith(_BJ_CODE_PREFIXES):
        raise ValueError("暂不支持北交所个股（涨跌停幅度与资金流口径与沪深差异较大）")
    with _watch_write_lock:
        existing = {row["code"]: row for row in list_watchlist()}
        if code in existing:
            return existing[code]
        if len(existing) >= MAX_WATCH:
            raise ValueError(f"自选最多 {MAX_WATCH} 只，先删几只再加")
        quotes = _batch_quotes([code])
        quote = quotes.get(code) or {}
        name = str(quote.get("f14") or "").strip()
        if not name:
            raise LookupError("东财未返回该代码行情，请确认代码是否正确")
        industry = strip_industry_suffix(str(quote.get("f100") or ""))
        conn = get_conn()
        _ensure_table(conn)
        try:
            conn.execute(
                "INSERT OR IGNORE INTO watchlist_stocks (code, name, industry, added_at) VALUES (?, ?, ?, ?)",
                (code, name, industry, datetime.now().astimezone().isoformat(timespec="seconds")),
            )
            conn.commit()
        finally:
            conn.close()
        # 复盘池镜像（2026-10-09）：加自选同步入当日池，失败静默
        _mirror_to_pool_add(code, name)
        # 缓存失效在写锁内（2026-09-17 审查整改）：与提交原子地串行，
        # 杜绝「失效先于提交落盘」的理论窗口
        with _snapshot_lock:
            _snapshot_cache["at"] = 0.0
    return {"code": code, "name": name, "industry": industry}


def add_watchlist_batch(codes: list[str]) -> dict:
    """批量导入：一次 ulist 解析全部新代码（而非逐票请求），逐个分类回报。

    返回 added / duplicated / not_found / invalid / full 五组，前端只拼摘要
    文案。既有码幂等跳过（duplicated），超 MAX_WATCH 的部分明确报 full。
    """
    invalid: list[str] = []
    seen: set[str] = set()
    cleaned: list[str] = []
    for raw in codes:
        code = str(raw or "").strip()
        if not code:
            continue
        if not _CODE_RE.match(code):
            invalid.append(code)
            continue
        if code.startswith(_BJ_CODE_PREFIXES):
            invalid.append(code)   # 北交所：归入无效桶（前端「无效N」摘要回报）
            continue
        if code in seen:
            continue
        seen.add(code)
        cleaned.append(code)

    added: list[dict] = []
    not_found: list[str] = []
    with _watch_write_lock:
        existing = {row["code"]: row for row in list_watchlist()}
        duplicated = [code for code in cleaned if code in existing]
        new_codes = [code for code in cleaned if code not in existing]
        room = max(0, MAX_WATCH - len(existing))
        admitted, full = new_codes[:room], new_codes[room:]

        if admitted:
            quotes = _batch_quotes(admitted)
            added_at = datetime.now().astimezone().isoformat(timespec="seconds")
            conn = get_conn()
            _ensure_table(conn)
            try:
                for code in admitted:
                    quote = quotes.get(code) or {}
                    name = str(quote.get("f14") or "").strip()
                    if not name:
                        not_found.append(code)
                        continue
                    industry = strip_industry_suffix(str(quote.get("f100") or ""))
                    conn.execute(
                        "INSERT OR IGNORE INTO watchlist_stocks (code, name, industry, added_at) VALUES (?, ?, ?, ?)",
                        (code, name, industry, added_at),
                    )
                    added.append({"code": code, "name": name, "industry": industry})
                conn.commit()
            finally:
                conn.close()
        for row in added:
            # 复盘池镜像（2026-10-09）：批量导入同步入当日池，失败静默
            _mirror_to_pool_add(row["code"], row["name"])
        if added:  # 失效在写锁内：与提交原子串行（同 add_watchlist）
            with _snapshot_lock:
                _snapshot_cache["at"] = 0.0
    return {
        "added": added,
        "duplicated": duplicated,
        "not_found": not_found,
        "invalid": invalid,
        "full": full,
    }


def remove_watchlist_with_sync(
    code: str,
    *,
    sync_pool: bool = True,
    exit_holding: bool = False,
) -> dict | None:
    """移出盘中盯单并返回与个股复盘池/持仓的同步结果。"""
    clean_code = str(code or "").strip()
    with _watch_write_lock, closing(get_conn()) as conn:
        _ensure_table(conn)
        cursor = conn.execute("DELETE FROM watchlist_stocks WHERE code = ?", (clean_code,))
        removed = cursor.rowcount > 0
        if removed:
            _cleanup_auto_watch_rules(conn, clean_code)
        conn.commit()
        active_holdings = _active_holding_rows(conn, clean_code) if removed else []
    if not removed:
        return None
    with _snapshot_lock:
        _snapshot_cache.update(at=0.0, payload=None)
    if exit_holding:
        res = exit_holding_and_clean_pool(clean_code)
        res["still_holding_in_reviews"] = False
        return res
    removed_pool = 0
    if sync_pool and not active_holdings:
        removed_pool = _mirror_to_pool_remove(clean_code, include_in_progress=True)
    try:
        pool_date = _pool_trade_date()
    except Exception:
        pool_date = datetime.now().astimezone().date().isoformat()
    return {
        "ok": True,
        "code": clean_code,
        "pool_date": pool_date,
        "removed_from_pool": removed_pool,
        "still_holding_in_reviews": len(active_holdings) > 0,
        "exited_holding": False,
    }


def remove_watchlist(code: str) -> bool:
    clean_code = str(code or "").strip()
    with _watch_write_lock, closing(get_conn()) as conn:
        _ensure_table(conn)
        cursor = conn.execute("DELETE FROM watchlist_stocks WHERE code = ?", (clean_code,))
        removed = cursor.rowcount > 0
        if removed:
            _cleanup_auto_watch_rules(conn, clean_code)
        conn.commit()
    if removed:
        # 复盘池镜像（2026-10-09）：删自选同步删当日池 pending 镜像行
        _mirror_to_pool_remove(clean_code)
        with _snapshot_lock:
            _snapshot_cache.update(at=0.0, payload=None)
    return removed


# ---------------------------------------------------------------- 东财抓取


_ULIST_FIELDS = "f2,f3,f6,f10,f11,f12,f14,f15,f21,f62,f66,f84,f100,f184"


# 东财 ulist 域名链（2026-10-22 复审「主力今/占盘不见了」）：双主域 +
# 1/12/15 编号域（与 market_sources._EASTMONEY_CLIST_HOSTS 同族同协议同字段，
# f62 主力齐全）——单域脉冲封锁换域即活，防部分断供期整批降级腾讯丢主力列
_ULIST_HOSTS = emhttp.PUSH2_HOSTS + (
    "https://1.push2.eastmoney.com",
    "https://12.push2.eastmoney.com",
    "https://15.push2.eastmoney.com",
)


def _quotes_fund_gap(quotes: dict[str, dict], codes: list[str]) -> bool:
    """主力资金缺源判定（纯函数供测试）：任一行行情来自腾讯兜底（quote_source
    =tencent）即整列缺 f62/f184/f11——东财专有字段腾讯串没有（坑#4 契约）。"""
    return any(
        (quotes.get(str(code)) or {}).get("quote_source") == "tencent"
        for code in codes
    )


# ths wencai 逐股主力兜底缓存（2026-10-22「主力今不见了」根治）：60s TTL +
# 按日失效——快照 5s TTL 不得每轮重打游客会话池（50ms 限频+失效重建成本）
_THS_MAINNET_TTL = 60.0
_THS_MAINNET_NEG_TTL = 30.0
_ths_mainnet_cache: dict = {"at": 0.0, "neg_at": 0.0, "day": "", "map": None}
_ths_mainnet_lock = threading.Lock()


def _set_ths_mainnet_negative(today_iso: str) -> None:
    with _ths_mainnet_lock:
        _ths_mainnet_cache.update({"at": 0.0, "day": today_iso, "map": None, "neg_at": time.time()})


def _ths_mainnet_map(today_iso: str) -> dict[str, float] | None:
    """wencai 逐股主力兜底：{6位代码: 主力净额(元)}，fail-closed 返回 None。

    东财 ulist 五域全挂降级腾讯后 f62/f184 缺失（坑#4）——ths wencai 四档
    逐股全天活（分层曲线同源，坑#8），取 超大+大 净额之和（≈东财「主力=
    超大单+大单」定义）。口径 DDE 订单（与东财成交口径差 ~5%，勿拿零和
    校验）；只读当前累计值不标历史时点（红线同 _ths_market_tier_totals）。
    """
    import importlib.util as _ilu

    if _ilu.find_spec("thsdk") is None:
        return None
    now_ts = time.time()
    with _ths_mainnet_lock:
        cached = _ths_mainnet_cache
        if cached["day"] == today_iso:
            if cached["map"] is not None and now_ts - cached["at"] < _THS_MAINNET_TTL:
                return cached["map"]
            if cached["map"] is None and now_ts - float(cached.get("neg_at") or 0.0) < _THS_MAINNET_NEG_TTL:
                return None
    try:
        from ths_session import ths_query
        from market_sources import (
            _THS_TIER_COLUMN_PREFIXES, _THS_TIER_QUERY, _auction_column,
        )

        rows = ths_query("wencai_nlp", _THS_TIER_QUERY)
        if not isinstance(rows, list):
            logger.warning("盯单ths主力兜底：wencai 无有效返回")
            _set_ths_mainnet_negative(today_iso)
            return None
        mapping: dict[str, float] = {}
        for item in rows:
            code = str(item.get("股票代码") or "")
            if not (code.endswith(".SH") or code.endswith(".SZ")):
                continue
            try:
                super_large = float(
                    _auction_column(item, _THS_TIER_COLUMN_PREFIXES["super_large_net_yi"], today_iso)
                )
                large = float(
                    _auction_column(item, _THS_TIER_COLUMN_PREFIXES["large_net_yi"], today_iso)
                )
            except (TypeError, ValueError):
                continue
            mapping[code.split(".")[0]] = super_large + large
        if not mapping:
            logger.warning("盯单ths主力兜底：有效行 0")
            _set_ths_mainnet_negative(today_iso)
            return None
        with _ths_mainnet_lock:
            _ths_mainnet_cache.update({"at": time.time(), "neg_at": 0.0, "day": today_iso, "map": mapping})
        return mapping
    except Exception:
        # 会话竞争/失效靠本层吞并（联审 2026-10-20 口径），不炸快照主链
        logger.warning("watchlist_ths_mainnet_fallback_failed", exc_info=True)
        _set_ths_mainnet_negative(today_iso)
        return None


def _inject_ths_mainnet(row: dict, ths_mainnet: dict[str, float] | None) -> None:
    """ths 主力兜底注入（纯字典操作供测试）：仅当东财 f62 缺失且 ths 有值；
    占额=主力÷成交额、占盘重算；不覆盖东财值；标 main_net_source=ths_dde。"""
    if ths_mainnet is None or row.get("main_net") is not None:
        return
    value = ths_mainnet.get(str(row.get("code")))
    if value is None:
        return
    row["main_net"] = value
    row["main_net_source"] = "ths_dde"
    amount = row.get("amount")
    if amount:
        row["main_net_pct"] = round(value / amount * 100, 2)
    row["net_to_float_pct"] = compute_net_strength(value, row.get("float_mv"))


# 盯单 push2 熔断（2026-11-23）：东财断连期间分钟资金每票每 30s、报价/盘口每轮快照
# 都把整条 push2 域链打一遍且无熔断，给封禁续期（实况每分钟约 60 个失败请求）。
# 全域失败 → 冷却 120s 起、指数退避封顶 600s；冷却期直接走腾讯/THS 兜底；到期只放
# 一个探测请求（只打首域），成功即恢复全量。与 market_sources 的 clist 熔断各自独立。
_PUSH2_COOLDOWN_BASE_SECONDS = 120.0
_PUSH2_COOLDOWN_MAX_SECONDS = 600.0
_push2_breaker = {"until": 0.0, "streak": 0, "probing": False}
_push2_breaker_lock = threading.Lock()


class Push2Blocked(RuntimeError):
    """熔断冷却中：调用方按既有异常路径走兜底。"""


def _breaker_now() -> float:
    return time.monotonic()


def _push2_reset() -> None:
    with _push2_breaker_lock:
        _push2_breaker.update(until=0.0, streak=0, probing=False)


def _push2_state() -> dict:
    with _push2_breaker_lock:
        return {
            "blocked_for": max(0.0, _push2_breaker["until"] - _breaker_now()),
            "streak": _push2_breaker["streak"],
        }


def _push2_gate() -> str:
    """open=全量域链；probe=本次独占探测（只打首域）；blocked=不许打东财。"""
    with _push2_breaker_lock:
        if _breaker_now() < _push2_breaker["until"]:
            return "blocked"
        if _push2_breaker["streak"] == 0:
            return "open"
        if _push2_breaker["probing"]:
            return "blocked"
        _push2_breaker["probing"] = True
        return "probe"


def _push2_trip(reason: str) -> None:
    with _push2_breaker_lock:
        now = _breaker_now()
        if now < _push2_breaker["until"]:
            return  # 同一波并发失败只记一次，不叠加退避
        _push2_breaker["streak"] += 1
        seconds = min(
            _PUSH2_COOLDOWN_BASE_SECONDS * (2 ** (_push2_breaker["streak"] - 1)),
            _PUSH2_COOLDOWN_MAX_SECONDS,
        )
        _push2_breaker["until"] = now + seconds
    logger.warning("盯单 push2 全域失败（%s），熔断 %d 秒后单请求探测", reason, int(seconds))


def _push2_success() -> None:
    with _push2_breaker_lock:
        recovered = _push2_breaker["streak"] > 0
        _push2_breaker.update(until=0.0, streak=0, probing=False)
    if recovered:
        logger.warning("盯单 push2 探测成功，恢复全量域链")


def _push2_get(path: str, hosts, reason: str, **kwargs) -> dict:
    """push2 域链取数的熔断包装：冷却期抛 Push2Blocked，探测只打首域，全域失败即熔断。"""
    gate = _push2_gate()
    if gate == "blocked":
        raise Push2Blocked(f"push2 熔断中（{reason}）")
    use = tuple(hosts)[:1] if gate == "probe" else tuple(hosts)
    try:
        payload = emhttp.get_json_first_ok([f"{host}{path}" for host in use], **kwargs)
    except Exception:
        _push2_trip(reason)
        raise
    finally:
        if gate == "probe":
            with _push2_breaker_lock:
                _push2_breaker["probing"] = False
    _push2_success()
    return payload


def _batch_quotes(codes: list[str]) -> dict[str, dict]:
    """批量行情：东财 ulist 五域链主源 → 腾讯 qt.gtimg 备源（2026-09-30 断供补；
    2026-10-22 域链扩编号域 + 单轮逐域）。

    东财 push2 全客户端封锁期间盯单快照整页降级成「自选清单」——腾讯批量
    行情实测可用且字段覆盖盯单核心列（价/涨跌%/高/额/量比/流通市值/涨跌停价）。
    备源返回东财同形 dict（f2/f3/f6/f10/f12/f14/f15/f21/f47/f48），f62/f184/
    f100/f11 东财专有字段缺省 None：主力净列/行业对照/板块对照降级不显示，
    price/pct/high/amount/volume_ratio 照常盯。quote_source 标注来源。

    域链（2026-10-22）：此前只有 push2/push2delay 双主域双轮重试——单域脉冲
    封锁期（10-22 11:30 实测主域断而 1/12/15.push2 编号域活、f62 齐全）白白
    整批降级腾讯丢主力列。改与 clist 同款五域链单轮逐域（域间即重试），
    全链挂才走腾讯。
    """
    if not codes:
        return {}
    secids = [_secid(code) for code in codes]
    quotes: dict[str, dict] = {}
    for i in range(0, len(secids), 40):
        chunk = secids[i:i + 40]
        try:
            payload = _push2_get(
                "/api/qt/ulist.np/get", _ULIST_HOSTS, "ulist",
                params={"secids": ",".join(chunk), "fields": _ULIST_FIELDS, "fltt": 2, "invt": 2},
                timeout=12,
            )
            diff = (payload.get("data") or {}).get("diff")
            if isinstance(diff, dict):
                diff = [v for v in diff.values() if isinstance(v, dict)]
            for item in diff or []:
                code = str(item.get("f12") or "")
                if code:
                    quotes[code] = item
        except Exception:
            # 东财五域全挂 → 腾讯备源整批兜底（同 chunk 一批拉）；腾讯也挂照旧 raise
            tx = _batch_quotes_tencent(codes[i:i + 40])
            if tx:
                quotes.update(tx)
            else:
                raise
    return quotes


def _tx_secid(code: str) -> str:
    """腾讯行情前缀：6/9 开头 sh，其余 sz（自选池无北交所——add_watchlist 闸）。"""
    c = str(code).zfill(6)
    return f"sh{c}" if c.startswith(("6", "9")) else f"sz{c}"


def _batch_quotes_tencent(codes: list[str]) -> dict[str, dict]:
    """腾讯批量行情 → 东财 ulist 同形 dict。失败抛异常由调用方决定降级。"""
    import urllib.request

    def _num(v: str) -> float | None:
        """腾讯字段全字符串：'-'/''→None，其余转 float（停牌价等脏值吞掉）。"""
        try:
            s = str(v).strip()
            return float(s) if s and s != "-" else None
        except ValueError:
            return None

    out: dict[str, dict] = {}
    for i in range(0, len(codes), 60):  # 腾讯单请求 ~60 只稳
        chunk = codes[i:i + 60]
        url = "https://qt.gtimg.cn/q=" + ",".join(_tx_secid(c) for c in chunk)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("gbk", errors="replace")
        for line in raw.split(";"):
            line = line.strip()
            if not line or '="' not in line:
                continue
            body = line.split('="', 1)[1].rstrip('"')
            f = body.split("~")
            if len(f) < 50 or not f[2]:
                continue
            try:
                out[str(f[2])] = {
                    "f2": _num(f[3]), "f3": _num(f[32]),
                    "f6": (_num(f[37]) * 1e4) if _num(f[37]) is not None else None,
                    "f10": _num(f[49]), "f12": str(f[2]), "f14": str(f[1]),
                    "f15": _num(f[33]),
                    "f21": (_num(f[44]) * 1e8) if _num(f[44]) is not None else None,
                    "f47": _num(f[47]) if len(f) > 47 else None,
                    "f48": _num(f[48]) if len(f) > 48 else None,
                    # 东财专有：主力净/净占比/5分钟速度/行业名——腾讯无，缺省
                    "f62": None, "f184": None, "f11": None, "f100": None,
                    "quote_source": "tencent",
                    # 2026-12-15 拍板：同一次腾讯行情响应已自带完整五档/内外盘/均价/涨跌停，
                    # 直接顺手解析并附着，消除东财熔断期对 qt.gtimg 二次请求与跨秒撕裂
                    "_tx_book": _parse_tencent_book_fields(f),
                }
            except (ValueError, IndexError):
                continue
    if not out:
        raise RuntimeError(f"腾讯批量行情空响应: {len(codes)} 只")
    return out


_ORDER_FIELDS = (
    "f11,f12,f13,f14,f15,f16,f17,f18,f19,f20,"
    "f31,f32,f33,f34,f35,f36,f37,f38,f39,f40,"
    "f43,f47,f49,f51,f52,f71,f161"
)


def _tx_num(v: str) -> float | None:
    """腾讯字段：'-'/''→None，其余转 float。"""
    try:
        s = str(v).strip()
        return float(s) if s and s != "-" else None
    except ValueError:
        return None


def _parse_tencent_book_fields(f: list[str]) -> dict:
    """从 qt.gtimg 已按 '~' 切分的字段数组提取盘口字典（批量行情与单股盘口唯一真源）。"""
    bid_prices = [_tx_num(f[9 + i * 2]) for i in range(5)]
    bid_vols = [_tx_num(f[10 + i * 2]) for i in range(5)]
    ask_vols = [_tx_num(f[20 + i * 2]) for i in range(5)]
    bid_vol = sum(v for v in bid_vols if v)
    ask_vol = sum(v for v in ask_vols if v)
    bid1_price, bid1_vol = bid_prices[0], bid_vols[0]
    seal_amount = bid1_price * bid1_vol * 100 if bid1_price and bid1_vol else None
    # 均价：位 35 现价/总量(手)/总额(元) → 元/股
    avg_price = None
    tick = str(f[35] or "").split("/")
    if len(tick) == 3:
        total_vol, total_amt = _tx_num(tick[1]), _tx_num(tick[2])
        if total_vol and total_amt:
            avg_price = round(total_amt / total_vol / 100, 2)
    return {
        "bid_vol": bid_vol,
        "ask_vol": ask_vol,
        "bid1_price": bid1_price,
        "book_price": _tx_num(f[3]),
        "outer": _tx_num(f[7]),
        "inner": _tx_num(f[8]),
        "limit_up": _tx_num(f[47]),
        "limit_down": _tx_num(f[48]),
        "avg_price": avg_price,
        "seal_amount": seal_amount,
        "quote_source": "tencent",
    }


def _order_book_tencent(code: str, timeout: float = 8.0) -> dict:
    """腾讯单股盘口 → 东财 fetch_order_book 同形 dict（2026-10-08 断供补）。

    qt.gtimg 主行情串自带全量盘口字段，与 _batch_quotes_tencent 同一响应
    （split('~') 0-based 位序以 2026-10-08 10:44 实测响应 python 直读锁定，
    勿凭记忆改；与 _batch_quotes_tencent 共用的量比位 49 一致）：
      6 总量(手) 7 外盘(手) 8 内盘(手) | 9-18 买一~买五 价量成对 | 19-28 卖一~卖五
      （2026-11-11 原始串逐位复核：位 6=位 36 总量，7+8≈6；此前 6/7 错一位）
      35 「现价/总量(手)/总额(元)」→ 均价=总额÷总量÷100
      47 涨停价 48 跌停价 49 量比
    均价口径与东财 f71 同义（成交额÷成交量）。
    """
    import urllib.request

    url = "https://qt.gtimg.cn/q=" + _tx_secid(code)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("gbk", errors="replace")
    body = ""
    for line in raw.split(";"):
        line = line.strip()
        if '="' in line:
            body = line.split('="', 1)[1].rstrip('"')
            break
    f = body.split("~")
    if len(f) < 49 or not f[2]:
        raise RuntimeError(f"腾讯盘口响应残缺: {code}")
    return _parse_tencent_book_fields(f)


def fetch_order_book(code: str, timeout: float = 8.0) -> dict | None:
    """单股盘口：五档总量/委比原料、内外盘、涨跌停价、分时均价、封单。

    timeout 可压：推送候选批量富化传短超时，东财抽风时宁缺盘口列不拖整表。
    东财双主机挂 → 腾讯单股兜底（2026-10-08 断供补：push2 家族对 urllib
    掐连接整晨，腾讯 qt.gtimg 全活且串内自带五档/涨跌停/均价——盘口列
    不再整列缺源）；腾讯也挂照旧 raise，由 source_gaps 披露。"""
    try:
        payload = _push2_get(
            "/api/qt/stock/get", emhttp.PUSH2_HOSTS, "orderbook",
            params={"secid": _secid(code), "fields": _ORDER_FIELDS, "fltt": 2, "invt": 2},
            timeout=timeout,
            headers={"Connection": "close"},
        )
    except Exception:
        logger.debug("watchlist_orderbook_eastmoney_down code=%s", code, exc_info=True)
        return _order_book_tencent(code)
    data = payload.get("data")
    if not isinstance(data, dict):
        return None
    bid_prices = [_f(data.get(f"f{n}")) for n in (19, 17, 15, 13, 11)]
    bid_vols = [_f(data.get(f"f{n}")) for n in (20, 18, 16, 14, 12)]
    ask_prices = [_f(data.get(f"f{n}")) for n in (39, 37, 35, 33, 31)]
    ask_vols = [_f(data.get(f"f{n}")) for n in (40, 38, 36, 34, 32)]
    bid_vol = sum(v for v in bid_vols if v)
    ask_vol = sum(v for v in ask_vols if v)
    bid1_price, bid1_vol = bid_prices[0], bid_vols[0]
    seal_amount = (
        bid1_price * bid1_vol * 100
        if bid1_price and bid1_vol
        else None
    )
    book = {
        "bid_vol": bid_vol,       # 五档委买总量（手）
        "ask_vol": ask_vol,       # 五档委卖总量（手）
        "bid1_price": bid1_price,
        "book_price": _f(data.get("f43")),
        "outer": _f(data.get("f49")),   # 外盘（手）
        "inner": _f(data.get("f161")),  # 内盘（手）
        "limit_up": _f(data.get("f51")),
        "limit_down": _f(data.get("f52")),
        "avg_price": _f(data.get("f71")),
        "seal_amount": seal_amount,     # 买一档挂单额（元），涨停时即封单
    }
    # 五档整体缺失补源（2026-11-11 实测：东财各域 stock/get 五档 f11~f40 全
    # None、内外盘/均价照常——请求「成功」不进腾讯兜底，委比/封单恒空）。
    # 有现价才补（停牌全 '-' 不打腾讯）；补源也挂给 None，不冒充 0 量
    if _f(data.get("f43")) is not None and all(
        v is None for v in bid_prices + bid_vols + ask_prices + ask_vols
    ):
        try:
            tx = _order_book_tencent(code, timeout=timeout)
            book.update({
                "bid_vol": tx.get("bid_vol"),
                "ask_vol": tx.get("ask_vol"),
                "bid1_price": tx.get("bid1_price"),
                "seal_amount": tx.get("seal_amount"),
                "levels_source": "tencent",
            })
        except Exception:
            logger.debug("watchlist_orderbook_levels_tencent_down code=%s", code, exc_info=True)
            book.update({"bid_vol": None, "ask_vol": None, "bid1_price": None, "seal_amount": None})
    return book


def _fetch_flow_rows_eastmoney(code: str) -> list[dict]:
    # 只走 push2his：push2delay 的 fflow 日K实测只回当日一行（历史无效，
    # 2026-09-16 比亚迪实锤）。push2his 对该端点会整段抽风掐连接（curl 同样
    # 空体，非客户端指纹问题），失败由 tushare moneyflow 兜底。
    payload = emhttp.get_json(
        "https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get",
        params={
            "lmt": "12",
            "klt": "101",
            "secid": _secid(code),
            "fields1": "f1,f2,f3,f7",
            "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65",
            "ut": "b2884a393a59ad64002292a3e90d46a5",
            "_": str(int(time.time() * 1000)),
        },
        timeout=8,
        retries=1,
        headers={"Connection": "close"},
    )
    klines = ((payload or {}).get("data") or {}).get("klines") or []
    rows: list[dict] = []
    for raw in klines:
        parts = str(raw).split(",")
        if len(parts) < 2:
            continue
        try:
            rows.append({"date": parts[0], "main_net": float(parts[1])})
        except (TypeError, ValueError):
            continue
    rows.sort(key=lambda item: item["date"])
    return rows


def _fetch_flow_rows_tushare(code: str) -> list[dict]:
    """东财失败时的兜底：tushare moneyflow。

    口径对齐东财主力净额（=超大单+大单净额）：net_mf_amount 是全单口径
    （含中小单，2026-09-16 宁德时代 5 日两源符号翻转实锤），必须用成分字段
    (买大单-卖大单 + 买特大单-卖特大单)×1e4 重算。整段取自同一源，跨日
    口径内部一致；今日盘中行 tushare 未发布不影响——今日实时柱本就由 f62 提供。
    """
    import tushare_client as tc

    records = tc.get_moneyflow(code, days=8)
    rows: list[dict] = []
    for record in records:
        try:
            main_net = (
                (record.get("buy_lg_amount") or 0.0)
                - (record.get("sell_lg_amount") or 0.0)
                + (record.get("buy_elg_amount") or 0.0)
                - (record.get("sell_elg_amount") or 0.0)
            ) * 1e4
        except (TypeError, ValueError):
            continue
        if record.get("date"):
            rows.append({"date": str(record["date"]), "main_net": main_net})
    return rows


def _fetch_flow_rows(code: str) -> list[dict]:
    try:
        rows = _fetch_flow_rows_eastmoney(code)
    except Exception:
        logger.debug("watchlist_flow_eastmoney_failed code=%s", code, exc_info=True)
        rows = []
    if len(rows) >= 2:
        return rows
    try:
        return _fetch_flow_rows_tushare(code)
    except Exception:
        logger.warning("watchlist_flow_tushare_failed code=%s", code, exc_info=True)
        return rows


def flow_history(code: str) -> list[dict]:
    with _caches_lock:
        cached = _flow_cache.get(code)
        if cached and time.monotonic() - cached[0] < FLOW_HISTORY_TTL:
            return cached[1]
    rows = _fetch_flow_rows(code)
    # 少于 2 行视为源异常（正常至少有近几日历史）：不缓存，下轮重试
    if len(rows) >= 2:
        with _caches_lock:
            _flow_cache[code] = (time.monotonic(), rows)
    return rows


def compute_net_strength(main_net: float | None, float_mv: float | None) -> float | None:
    """净流入率（占流通盘%）＝主力净额÷流通市值——大小票唯一可比口径：
    茅台进3亿=占盘0.02%（毛毛雨），50亿小票进3000万=0.6%（坚决进场）。"""
    if main_net is None or not float_mv or float_mv <= 0:
        return None
    return round(main_net / float_mv * 100, 3)


# ---------------------------------------------------------------- 信号（纯函数）


def compute_commit_ratio(bid_vol: float | None, ask_vol: float | None) -> float | None:
    """委比% = (Σ买五档量 − Σ卖五档量) / 总量 × 100。"""
    if not bid_vol and not ask_vol:
        return None
    total = (bid_vol or 0.0) + (ask_vol or 0.0)
    if total <= 0:
        return None
    return round(((bid_vol or 0.0) - (ask_vol or 0.0)) / total * 100, 1)


def compute_signals(row: dict) -> list[dict]:
    """盯单信号：level up=偏多(红) / down=偏空(绿) / warn=中性警报(琥珀)。"""
    signals: list[dict] = []
    price = row.get("price")
    high = row.get("high")
    limit_up = row.get("limit_up")
    limit_down = row.get("limit_down")

    # 硬状态优先：封板 / 炸板回落 / 跌停
    if price is not None and limit_up is not None and price >= limit_up - 1e-4:
        seal = row.get("seal_amount")
        signals.append({
            "key": "seal_up", "label": "封板", "level": "up",
            "detail": f"封单{seal / 1e8:.1f}亿" if seal else "",
        })
    elif (
        high is not None and limit_up is not None and high >= limit_up - 1e-4
        and price is not None and price < limit_up - 1e-4
        and row.get("zha_ban_confirmed", True)
    ):
        drop_pct = (limit_up - price) / limit_up * 100.0 if limit_up > 0 else 0.0
        ep = row.get("zha_ban_episode")
        ep_prefix = f"第{int(ep)}次 · " if isinstance(ep, (int, float)) and int(ep) >= 2 else ""
        signals.append({
            "key": "zha_ban", "label": "炸板回落", "level": "warn",
            "detail": f"{ep_prefix}现价{price:.2f} 距板-{drop_pct:.1f}%",
        })
    if price is not None and limit_down is not None and price <= limit_down + 1e-4:
        signals.append({"key": "seal_down", "label": "跌停", "level": "down", "detail": ""})

    # 封单衰减（2026-09-17 盯防档；2026-12-15 拍板：需连续 ≥10s 确认防回封爬坡/毛刺）：
    # 仍在封板但较当日峰值明显缩水——炸板前兆。
    shrink = row.get("seal_shrink_pct")
    if (
        shrink is not None
        and shrink >= SEAL_DECAY_THRESHOLD
        and row.get("seal_decay_confirmed", True)
    ):
        peak = row.get("seal_peak_yi")
        seal_now = row.get("seal_amount")
        if peak is not None and seal_now is not None and seal_now > 0:
            decay_detail = f"峰值{peak:.1f}亿→{seal_now / 1e8:.1f}亿(-{shrink:.0f}%)"
        elif peak is not None:
            decay_detail = f"较峰值{peak}亿缩{shrink:.0f}%"
        else:
            decay_detail = f"缩{shrink:.0f}%"
        signals.append({
            "key": "seal_decay", "label": "封单衰减", "level": "warn",
            "detail": decay_detail,
        })

    speed = row.get("speed_5m")
    if speed is not None and speed >= SPEED_THRESHOLD:
        signals.append({"key": "surge", "label": "急拉", "level": "up", "detail": f"{speed:+.2f}%"})
    elif speed is not None and speed <= -SPEED_THRESHOLD:
        signals.append({"key": "dive", "label": "跳水", "level": "down", "detail": f"{speed:+.2f}%"})
    # 2026-11-10 用户拍板「信号灯不用太多，要实用」：买盘强/卖压重（委比易被挂单表演）、
    # 强于/弱于板块（与超额列重复）、连日净流入、放量 四类灯删除；字段仍在行上供体检面板展示
    return signals


# ---------------------------------------------------------------- 合并快照


def _attach_rule_section(payload: dict, now: datetime, today_iso: str, codes: list) -> None:
    """盯单规则层编排（2026-10-02 规则化 v1）：复盘同步 → 读规则 → 电平评估 →
    边沿/冷却状态机 → 落账 → 快照 merge 三键（session/rule_events/rules_status）。

    纯增量层（T9 零回归）：规则表空 → rule_events==[] 且 stocks 行一概不触碰，
    既有 compute_signals/信号灯/基线 diff 声音一行不动。规则层任何异常静默降级
    为空段——绝不打掉整页快照（对齐 _line_sector_for 懒加载防环惯例），留
    logger 痕迹。regime 刻度单源 regime_stats（缺档 (None,None) 不借邻日）：
    只在存在带档位白名单的规则时才发起档位查询——默认规则（含复盘同步价格线）
    档位无关，不为它们多打一次 tushare。
    """
    global _rule_state
    try:
        import watch_rules as wr

        session = wr.session_of_minute(now.isoweekday() % 7, now.hour * 60 + now.minute)
        conn = get_conn()
        try:
            try:
                # 复盘 stop/trigger → 次日盯单规则：幂等重建（稳态重跑零写零账）；
                # reviews 表读失败只降级同步，不挡手工规则评估
                wr.sync_review_rules(today_iso, conn, {str(c) for c in codes})
            except Exception:
                logger.debug("watch_rule_sync_failed", exc_info=True)
            wr.sync_outflow_rules(conn, codes)
            rules = [
                r for r in wr.load_rules(conn) if int(r.get("enabled") or 0)
            ]
            regime = None
            if any(r.get("regimes") for r in rules):
                try:
                    import regime_stats

                    regime, _bench_pct = regime_stats.regime_of_date(today_iso)
                except Exception:
                    logger.debug("watch_rule_regime_lookup_failed", exc_info=True)
            ctx = {
                "trade_date": today_iso,
                "is_trading_day": bool(payload.get("is_trading_day")),
                "session": session,
                "regime": regime,
            }
            section, _rule_state = wr.build_rule_section(
                rules, payload.get("stocks") or [], _rule_state, conn, ctx)
            payload["session"] = section["session"]
            payload["rule_events"] = section["rule_events"]
            payload["rules_status"] = section["rules_status"]
        finally:
            conn.close()
    except Exception:
        logger.warning("watch_rule_section_failed", exc_info=True)
        payload.setdefault("session", None)
        payload.setdefault("rule_events", [])
        payload.setdefault(
            "rules_status", {"enabled": 0, "fired_today": 0, "suppressed_today": 0})


def _fill_missing_industries(watch: list[dict]) -> list[dict]:
    """industry 空串补源（2026-10-08 断供后遗症修复）。

    10-02 休市加票恰逢东财断供走腾讯备源：f100 无值入库，industry 存了
    空串——即使板块池活着，空行业名也对不上，行级板块对照整列失配。
    tushare stock_basic（24h 进程缓存）按 symbol 补齐并回写 DB：一次
    补源终身受益（行业是静态属性，日间不变）。stock_basic 挂 → 留空
    照旧，绝不打掉快照（补源是增强不是依赖）。"""
    missing = [row for row in watch if not str(row.get("industry") or "").strip()]
    if not missing:
        return watch
    filled = [dict(row) for row in watch]
    try:
        import tushare_client as tc

        df = tc._get_stock_list()
        by_symbol = {
            str(rec["symbol"]).zfill(6): str(rec.get("industry") or "").strip()
            for rec in df.to_dict("records")
        }
    except Exception:
        logger.debug("watchlist_industry_backfill_failed", exc_info=True)
        return filled
    updates: dict[str, str] = {}
    for row in filled:
        if str(row.get("industry") or "").strip():
            continue
        industry = by_symbol.get(str(row["code"]))
        if industry:
            row["industry"] = industry
            updates[str(row["code"])] = industry
    if updates:
        try:
            conn = get_conn()
            try:
                for code, industry in updates.items():
                    conn.execute(
                        "UPDATE watchlist_stocks SET industry=? WHERE code=?",
                        (industry, code),
                    )
                conn.commit()
            finally:
                conn.close()
        except Exception:
            logger.warning("watchlist_industry_backfill_db_failed", exc_info=True)
    return filled


def _assemble_rows(
    watch: list[dict], payload: dict, today_iso: str, today_compact: str,
    *, track_limit_alerts: bool = False,
) -> tuple[list[str], list[dict]]:
    """代码列表 → 快照行（行情/盘口/资金/板块对照/信号/主线徽标）。

    2026-11-03 自 _build_snapshot 原样抽出，供板块龙头区（watch_leaders）复用；
    source_gaps 等披露照旧写进传入的 payload。"""
    codes = [str(row["code"]) for row in watch]
    quotes = _batch_quotes(codes)
    # 主力资金三段防线（2026-10-22 用户实报「主力今/占盘不见了」根治）：
    # ①东财 ulist 五域链（部分断供换域即活）；②腾讯兜底时 ths wencai
    # 逐股主力兜底注入；③ths 也无才落 fund_flow 缺口披露。交易窗内额外
    # 预采 THS，给个股分钟撤退提醒准备独立族基线。
    ths_mainnet: dict[str, float] | None = _sample_ths_mainnet_for_alerts(
        payload, today_iso,
    )
    if _quotes_fund_gap(quotes, codes):
        ths_mainnet = _ths_mainnet_map(today_iso)
        if ths_mainnet is None:
            payload["source_gaps"].append("fund_flow")
    # 板块双源全挂不得打掉整页快照（2026-10-03 复查）：行情端点活着（quotes
    # 与板块池不同源），板块列降级为缺源提示，缺口走 source_gaps 披露
    board_idx: dict[str, dict] = {}
    try:
        board_idx = board_index()
        pct_map = {name: entry["pct"] for name, entry in board_idx.items()}
    except Exception:
        logger.warning("watchlist_board_map_down", exc_info=True)
        pct_map = {}
        if "board_index" not in payload["source_gaps"]:
            payload["source_gaps"].append("board_index")
    # EM 板块池断供披露（含 THS 兜底部分覆盖态）：与休市无关（9/30 交易日
    # 实锤），交易日同样发生——披露给行级做「板块缺源」三态显示
    with _caches_lock:
        board_em_down = bool(_boards_cache.get("em_down"))
    if board_em_down and "board_index" not in payload["source_gaps"]:
        payload["source_gaps"].append("board_index")
    # 板块资金窗（2026-09-17 第二批）：一次取全表共用，行内按行业名注入
    board_flow_map = board_fund_window_map()

    active = [code for code in codes if _f((quotes.get(code) or {}).get("f2")) is not None]
    books: dict[str, dict | None] = {}
    minute_flows: dict[str, dict] = {}
    if active:
        need_book: list[str] = []
        for code in active:
            tx_book = (quotes.get(code) or {}).get("_tx_book")
            if isinstance(tx_book, dict):
                books[code] = tx_book
            else:
                need_book.append(code)
        with ThreadPoolExecutor(max_workers=6, thread_name_prefix="watch-ob") as pool:
            if need_book:
                for code, book in zip(need_book, pool.map(_safe_order_book, need_book)):
                    books[code] = book
            flows = pool.map(lambda c: minute_flow_for(c, today_iso), active)
            minute_flows = dict(zip(active, flows))
        if any(books.get(code) is None for code in active):
            payload["source_gaps"].append("order_book")

    stocks: list[dict] = []
    outflow_gate_open = _outflow_gate_open(payload)
    for meta in watch:
        code = str(meta["code"])
        quote = quotes.get(code) or {}
        price = _f(quote.get("f2"))
        row: dict = {
            "code": code,
            "name": str(quote.get("f14") or meta.get("name") or ""),
            "industry": meta.get("industry") or "",
            "added_at": meta.get("added_at"),
            "suspended": price is None,
            "signals": [],
        }
        stocks.append(row)
        if price is None:
            continue

        pct_chg = _f(quote.get("f3"))
        book = books.get(code)
        industry_name = strip_industry_suffix(str(quote.get("f100") or "")) or str(meta.get("industry") or "")
        board_pct = _lookup_board_pct(
            industry_name, pct_map,
            board_code=str(meta.get("board_code") or "") or None,
            board_idx=board_idx,
        )
        em_main_net = _f(quote.get("f62"))
        row.update({
            "price": price,
            "pct_chg": pct_chg,
            "high": _f(quote.get("f15")),
            "amount": _f(quote.get("f6")),
            "volume_ratio": _f(quote.get("f10")),
            "speed_5m": _f(quote.get("f11")),
            "main_net": em_main_net,
            "super_large_net": _f(quote.get("f66")),
            "small_net": _f(quote.get("f84")),
            "main_net_pct": _f(quote.get("f184")),
            "float_mv": _f(quote.get("f21")),
            "net_to_float_pct": compute_net_strength(_f(quote.get("f62")), _f(quote.get("f21"))),
            "industry": industry_name,
            "board_pct": board_pct,
            "excess": round(pct_chg - board_pct, 2) if pct_chg is not None and board_pct is not None else None,
        })
        # 东财 f62 缺失 → ths 逐股主力兜底注入（占额/占盘随之回来，口径标注）
        _inject_ths_mainnet(row, ths_mainnet)
        # 板块资金窗与峰谷回撤（2026-12-10 扩展覆盖 38 固定行业 + board_code 优先匹配）
        meta_board_code = str(meta.get("board_code") or "").strip()
        if meta_board_code:
            row["board_code"] = meta_board_code
        board_flow = (
            (board_flow_map.get(meta_board_code) if meta_board_code else None)
            or board_flow_map.get(industry_name)
        )
        if board_flow:
            if board_flow.get("window_flow_yi") is not None:
                row["board_flow_window_yi"] = board_flow["window_flow_yi"]
            if board_flow.get("pullback_pct") is not None:
                row["board_pullback_pct"] = board_flow["pullback_pct"]
            if board_flow.get("delta_pct_chg") is not None:
                row["board_delta_pct"] = board_flow["delta_pct_chg"]
        # 主力增量差分按源独立采样：ths DDE 与东财成交口径有 ~5% 台阶，
        # 禁止跨源混采；THS 只在东财缺窗时补齐，来源随行披露。
        row.update(record_f62(code, em_main_net, today_iso))
        merge_minute_deltas(row, minute_flows.get(code) or {})
        ths_deltas = record_ths_mainnet(
            code, (ths_mainnet or {}).get(code), today_iso,
        )
        merge_fallback_deltas(row, ths_deltas)
        if book:
            avg_price = book.get("avg_price")
            row.update({
                "inner": book.get("inner"),
                "outer": book.get("outer"),
                "bid_vol": book.get("bid_vol"),
                "ask_vol": book.get("ask_vol"),
                "commit_ratio": compute_commit_ratio(book.get("bid_vol"), book.get("ask_vol")),
                "limit_up": book.get("limit_up"),
                "limit_down": book.get("limit_down"),
                "seal_amount": book.get("seal_amount"),
                "avg_price": avg_price,
                "avg_dev_pct": round((price / avg_price - 1) * 100, 2) if avg_price else None,
            })
        row.update(record_limits(code, row.get("limit_up"), row.get("limit_down"), today_iso))
        limit_up = row.get("limit_up")
        high = row.get("high")
        book_sealed = _is_book_sealed(price, limit_up, book)
        # 2026-12-15 拍板：盘口明确未真封死（买一 < 涨停价或仍有卖盘或盘口同帧价 < 涨停价）
        # 时不得把普通买一挂单当作涨停封单送入 record_seal 与封板标签
        if book and limit_up is not None and price >= limit_up - 1e-4 and not book_sealed:
            row["seal_amount"] = None
        if book:
            # 封单峰值盯防：只在真封板时采样（未封板 record_seal 自己返回空）
            row.update(record_seal(code, row.get("seal_amount"), book_sealed, today_iso))
        torn_already_resealed = (
            limit_up is not None and price < limit_up - 1e-4
            and _is_book_already_resealed(limit_up, book)
        )
        if track_limit_alerts:
            raw_zha_ban = bool(
                high is not None and limit_up is not None
                and high >= limit_up - 1e-4 and price < limit_up - 1e-4
                and not torn_already_resealed
            )
            row.update(evaluate_limit_alert_state(
                code,
                today_iso,
                is_sealed=book_sealed,
                is_zha_ban=raw_zha_ban,
                price=price,
                limit_up=limit_up,
                avg_dev_pct=row.get("avg_dev_pct"),
                seal_shrink_pct=row.get("seal_shrink_pct"),
            ))
        elif torn_already_resealed:
            row["zha_ban_confirmed"] = False
        # 资金增量 warm-up（2026-12-09）：新加票距今 <10 分钟且尚无任何分钟增量基线，
        # 这是采样还没攒够的常态而非源故障——标 flow_warming_up，不按 outage 判「判不了」
        no_deltas = row.get("main_delta_5m") is None and row.get("main_delta_10m") is None
        added_secs = _added_seconds_ago(meta.get("added_at"))
        warming = bool(no_deltas and added_secs is not None and added_secs < FLOW_WARMUP_SECONDS)
        if warming:
            row["flow_warming_up"] = True
        row.update(classify_stock_outflow(
            row,
            outage=bool(no_deltas and not warming),
            gate_open=outflow_gate_open,
        ))
        try:
            flows = flow_history(code)
            completed = [f for f in flows if str(f["date"]).replace("-", "") < today_compact]
            recent = completed[-5:]
            row["flow_days"] = [
                {"date": f["date"], "main_net": f["main_net"]} for f in recent
            ]
            # 今日实时柱（=f62 实时值，盘中滚动）：仅交易日追加，避免周末重复昨日柱
            if payload.get("is_trading_day") and row.get("main_net") is not None:
                row["flow_days"].append({"date": today_iso, "main_net": row["main_net"]})
            row["flow_5d_total"] = sum(f["main_net"] for f in recent) if recent else None
        except Exception:
            logger.warning("watchlist_flow_failed code=%s", code, exc_info=True)
        row["signals"] = compute_signals(row)
        # 2026-12-09：分时均价偏离实验灯（vwap_fade.live_signals）不再挂到自选行——
        # 前向验证改为纯台账结算，不再占用快照行位

        # 主线徽标（2026-09-17）：该票行业=推送引擎当前成线板块（≥2板/同频）。
        # 行业名对照（认知改名别名）在推送模块一处收口；缓存未就绪不亮标，
        # 下一轮推送（≤60s）后自愈
        line = _line_sector_for(industry_name, today_iso)
        if line:
            row["mainline"] = {
                "name": line.get("name") or industry_name,
                "limit_count": line.get("limit_count"),
                "resonance": bool(line.get("resonance")),
            }

    return codes, stocks


def _build_snapshot() -> dict:
    now = datetime.now().astimezone()
    today_iso = now.date().isoformat()
    today_compact = today_iso.replace("-", "")
    watch = list_watchlist()
    payload: dict = {
        "today": today_iso,
        "generated_at": now.isoformat(timespec="seconds"),
        "stocks": [],
        "source_gaps": [],
    }
    try:
        import market_sources

        payload["is_trading_day"] = market_sources._is_calendar_trading_day(now)
        payload["in_session"] = market_sources._is_intraday_window(now)
    except Exception:
        logger.exception("watchlist_trading_state_failed")

    if not watch:
        # 空自选也要跑规则层编排：复盘同步的撤规则（票已移出自选/exited）得以及时
        # 生效；无行可评估 → rule_events 自然为空（T9 口径）
        _attach_rule_section(payload, now, today_iso, [])
        return payload

    # industry 空串补源（10-02 断供加票后遗症）：stock_basic 补齐+回写 DB
    watch = _fill_missing_industries(watch)
    # 板块归属成分反查（2026-10-08 收口）：board_code 空的票一次性反查落库，
    # 之后每轮按 code 直查——名字体系差异彻底无关
    watch = _fill_board_codes(watch)
    hydrate_flow_samples(today_iso)
    hydrate_broken_episodes(today_iso)
    codes, stocks = _assemble_rows(
        watch, payload, today_iso, today_compact, track_limit_alerts=True,
    )
    flush_flow_samples()
    payload["stocks"] = stocks
    # 盘中判词（2026-11-03）：真拉/存疑/疑似诱多/判不了 → row.verdict 并入台账；
    # 2026-12-09 起自选页 emit_signal=False 不占 signals 行位（行位让给做T v3.1），
    # 龙头页照旧插 signals[0]。只在交易时段跑，整体异常不拖垮快照
    try:
        import pull_trap_verdict

        pull_trap_verdict.attach_verdicts(stocks, payload, "watch", get_conn, emit_signal=False)
    except Exception:
        logger.exception("watchlist_verdict_failed")
    # 做T v3.1 观察灯（2026-12-09）：纯观察不进纪律闸链；异常不拖垮快照
    try:
        import t0_v31_engine

        t0_v31_engine.attach_t0_signals(stocks, payload, get_conn)
    except Exception:
        logger.exception("watchlist_t0_failed")
    # 全天按分类止盈与条件破盾观察灯（2026-12-10）：纯观察/语音提示，不进纪律硬闸
    try:
        import watch_takeprofit

        watch_takeprofit.attach_takeprofit_signals(stocks, payload, get_conn)
    except Exception:
        logger.exception("watchlist_takeprofit_failed")
    # 持仓结论（2026-11-11 P3）：只动持仓行，判词 chip 折入结论；异常不拖垮快照
    try:
        import position_verdict

        position_verdict.attach_position_verdicts(stocks, payload, get_conn)
    except Exception:
        logger.exception("watchlist_position_verdict_failed")
    # 盯单规则层（2026-10-02）：末尾纯增量编排 + merge 三键；异常静默降级（T9）
    _attach_rule_section(payload, now, today_iso, codes)
    return payload


def _safe_order_book(code: str) -> dict | None:
    try:
        return fetch_order_book(code)
    except Exception:
        logger.warning("watchlist_orderbook_failed code=%s", code, exc_info=True)
        return None


def _placeholder_snapshot(reason: str) -> dict:
    """singleflight 超时且无旧缓存时的占位载荷：诚实说明，不并发起第二份
    构建双打东财（60 只盘口全慢日恰是最不该加压的时刻）。"""
    now = datetime.now().astimezone()
    payload: dict = {
        "today": now.date().isoformat(),
        "generated_at": now.isoformat(timespec="seconds"),
        "stocks": [],
        "reason": reason,
    }
    try:
        import market_sources

        payload["is_trading_day"] = market_sources._is_calendar_trading_day(now)
        payload["in_session"] = market_sources._is_intraday_window(now)
    except Exception:
        logger.exception("watchlist_trading_state_failed")
    return payload


def get_watchlist_snapshot() -> dict:
    today_iso = datetime.now().astimezone().date().isoformat()

    def _fresh_cached() -> dict | None:
        cached = _snapshot_cache["payload"]
        if cached is not None and time.monotonic() - _snapshot_cache["at"] < SNAPSHOT_TTL:
            return cached
        return None

    with _snapshot_lock:
        hit = _fresh_cached()
    if hit is not None:
        return hit
    # singleflight：TTL 过期瞬间多端并发只放一个构建者，后来者等锁后读新缓存
    # （防 Mac+iPad 同时开页双建快照双份打东财）
    if not _snapshot_build_lock.acquire(timeout=_BUILD_LOCK_TIMEOUT):
        with _snapshot_lock:
            stale = _snapshot_cache["payload"]
        # 跨日不吃隔夜缓存（2026-09-17 复审 P2，push:789 同款语义）：昨日整页
        # 不得在今晨冷启动等锁超时时冒充实时——竞价预演条 9:15 即消费本快照
        if stale is not None and stale.get("today") == today_iso:
            return stale
        return _placeholder_snapshot("快照构建中，稍后自动刷新")
    try:
        with _snapshot_lock:
            hit = _fresh_cached()
        if hit is not None:
            return hit
        try:
            payload = _build_snapshot()
        except Exception:
            # 东财抖动不放大成 API 500：同日旧档优先；无旧档时至少返回
            # DB 自选清单与降级原因，前端不得把它渲染成「空表起步」。
            logger.exception("watchlist_snapshot_build_failed")
            with _snapshot_lock:
                stale = _snapshot_cache["payload"]
            if stale is not None and stale.get("today") == today_iso:
                return {
                    **stale,
                    "degraded": True,
                    "reason": "自选快照数据源暂不可用，以下为最近成功数据",
                }
            payload = _placeholder_snapshot("自选快照数据源暂不可用，以下为自选清单")
            payload["degraded"] = True
            try:
                payload["stocks"] = [
                    {
                        **meta,
                        "suspended": False,
                        "signals": [],
                        "data_unavailable": True,
                    }
                    for meta in list_watchlist()
                ]
            except Exception:
                logger.exception("watchlist_degraded_list_failed")
            return payload
        with _snapshot_lock:
            _snapshot_cache["at"] = time.monotonic()
            _snapshot_cache["payload"] = payload
        return payload
    finally:
        _snapshot_build_lock.release()


# ---------------- 收盘自选→复盘池全量同步调度（2026-10-09 方案A） ----------------

_POOL_SYNC_INTERVAL_SECONDS = 300.0      # 空转检查间隔（同存档调度家族）
_pool_sync_last_date = ""


async def run_watchlist_pool_sync_scheduler(stop_event) -> None:
    """每个交易日 15:10 起把自选全表镜像进当日复盘池一次（方案A 兜底）。

    逐票镜像钩子只覆盖「加/删动作时刻」，存量自选靠本调度每日收盘兜底；
    服务白天不在场时晚间重启首轮即补当日。幂等可重跑，人工行不覆盖。
    """
    global _pool_sync_last_date
    import asyncio
    from zoneinfo import ZoneInfo

    _CN_TZ = ZoneInfo("Asia/Shanghai")
    from pyutil import scheduler_may_run

    try:
        await asyncio.wait_for(stop_event.wait(), timeout=55)
        return
    except asyncio.TimeoutError:
        pass
    while not stop_event.is_set():
        try:
            now = datetime.now(_CN_TZ)
            if scheduler_may_run(now, _POOL_SYNC_START_MINUTE):
                date = _pool_trade_date()
                if date and _pool_sync_last_date != date:
                    summary = await asyncio.wait_for(
                        asyncio.to_thread(sync_all_to_pool),
                        timeout=60,
                    )
                    if summary:
                        _pool_sync_last_date = summary["date"]
                        logger.info("watchlist_pool_sync_done %s", summary)
                await asyncio.to_thread(scheduler_health.record_success, "watchlist_pool_sync")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("watchlist_pool_sync_failed")
            await asyncio.to_thread(scheduler_health.record_failure, "watchlist_pool_sync", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=_POOL_SYNC_INTERVAL_SECONDS)
        except asyncio.TimeoutError:
            continue
