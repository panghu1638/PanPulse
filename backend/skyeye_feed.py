"""天眼流：全市场异动事件时间线（纯读旁路，零上游采集）。

定位（2026-10 立项，prd 02 天眼流）：把已经逐日入库的盘中数据组装成一条
全市场事件流——竞价抢筹 / 新涨跌停 / 炸板 / 回封 / 板块新起·接力 / 推票新面孔
——可筛选、可回放。全部事件来自本地表 diff/过滤，零新增上游请求；任何源
缺失 → 该 kind 显性标注缺档（coverage.reason），不出伪造事件。

数据流（design.md）与真实结构映射（语义名 → 真实落点，以真实结构为准）：

- 三池 5 分钟桶 ``market_limit_snapshots``（保留窗 60 日，maintenance 常量）
  → limit / broken / reseal 事件：相邻桶以 ts_code 为键 diff。
  - 连板数：design 语义名「lbc」的真实落点 = ``streaks`` JSON
    ``{ts_code: 连板数}``（首板=1，跨日连板在首桶就带前日计数）；
  - 开板数：design 语义名「zbc」在本表无对应列（表只存身份集合/连板数/
    封单流水，开板数只存在于 live 池明细）→ broken 事件不带开板数，
    改带「在板分钟数」（进 up 池到离池的桶时间差）；
  - 封单额/名称：``seals`` JSON ``{ts_code: {n: 名称, a: 封单(亿)}}``；
  - 首桶（真实数据最早桶=09:25，采集窗 09:15 起）在榜的 up 票按 limit 事件
    以首桶时间记（含竞价一字板）；
  - down 池新增 → kind=limit、direction=down（跌停），与涨停共用 kind 按
    direction 区分（design 拍板）；
  - 炸后回封再炸再计一次（与 limit_pool_snapshots.get_snapshot_view 的
    封板节奏 diff 同口径）。

- 竞价全市场明细 ``market_sector_snapshots`` 的
  ``source=thsdk_auction_wencai`` 行（snapshot_key="{date} 09:25"，保留窗
  180 日）→ auction 事件：payload.items =
  ``[{code,name,industry,industry_path,amount_yi,pct_chg}]``。
  过滤口径对齐 market_sources._auction_boards 抢筹榜：高开(pct_chg>0)×竞价额
  降序 top N，ST/北交所不上榜（8/23 拍板「只过滤上榜」）+ 本流自有金额下限
  常量（低于下限的竞价额全是噪声，与封单衰减榜 SEAL_DECAY_PEAK_MIN_YI
  同哲学）。一条聚合事件 + 明细列表（design 拍板）。

- 板块新起/接力：design 语义「相邻检查点对比每板块涨停数」在真实检查点
  payload 里无法直接实现——eastmoney_sector_fund_flow 检查点 items 是
  资金流与涨跌家数（up/down/今日主力净额），没有每板块涨停数。真实结构里
  「每板块涨停数随时间」只能由三池桶推导：up 池逐桶按板块聚合，板块归属用
  当日竞价行 items 的同花顺一级行业（全市场 ~5000 只，180 日窗内可靠）。
  判定语义对齐盘中页「板块涨停定格」digest（SectorLimitDigest：行业为纲、
  ≥3 家为板块效应）+ design 拍板阈值：单桶新增 ≥2 且此前 0 家=「新起」、
  单桶新增 ≥2 且此前已有在板=「接力成立」；相邻 5 分钟桶对比（比 design
  字面的「相邻检查点」更细，事件时间=桶时间），一条板块一事件。

- 推票首见 ``watch_push_ledger``（首见口径的持久事实源，watch-push-session-
  state spec：复用台账不重算 push diff）→ push 事件：列
  date/code/name/sector/board_code/first_seen/last_seen。prd 背景里「含
  T+1 分类」在真实表无对应列（T+1 结算不在台账落库）→ push 事件不带
  T+1 分类。台账永不清理（maintenance：用户不可再生数据）→ push 无
  out_of_retention，只有 missing。

coverage / 降级契约（market-source-degradation spec + degraded parity）：
- per-kind ``{available, buckets, reason, note, source, label}``，reason 取
  ``missing``（该日无档：未采集/非交易日/抓取失败）或 ``out_of_retention``
  （保留窗判断引用 maintenance 常量：表内比该日更新的 distinct 交易日数
  ≥ 保留窗 ⇒ 视为已被滚动清理，不复制数字）；
- 全部 kind 不可用才整体 degraded，且降级 payload 与完整 payload 同构
  （同一构建函数产出，coverage.source / source_note 常量两条路径共享）；
- counts 为当日全 kind 事件数（不受 kinds 过滤影响，供筛选 chips 展示总量）。
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime

from db import get_conn
from maintenance import LIMIT_SNAPSHOT_KEEP_TRADE_DATES, SECTOR_SNAPSHOT_KEEP_TRADE_DATES
from pyutil import to_float

logger = logging.getLogger(__name__)

# ---------------- 阈值与口径常量（集中定义，design.md 契约） ----------------
SKYEYE_KINDS = ("auction", "limit", "broken", "reseal", "sector", "push")
KIND_LABELS = {
    "auction": "竞价抢筹",
    "limit": "新涨跌停",
    "broken": "炸板",
    "reseal": "回封",
    "sector": "板块异动",
    "push": "推票首见",
}
SKYEYE_CACHE_TTL_SECONDS = 30          # 模块级 TTL 缓存（design：30s）
# 竞价抢筹下限（亿）：低于此的竞价额对「抢筹」判别全是噪声；上榜口径
# （高开×竞价额降序、ST/北交所不上榜）与 market_sources._auction_boards 一致
AUCTION_GRAB_MIN_AMOUNT_YI = 0.5
AUCTION_GRAB_TOP_N = 10
# 板块新起/接力阈值：单桶新增涨停家数下限（design 拍板 0→≥2 为新起；
# 盘中页板块定格 digest 的「板块效应」标注线是 ≥3 家，事件线取 2 更敏感）
SECTOR_EMERGE_MIN_NEW = 2
SECTOR_RELAY_MIN_NEW = 2

REASON_MISSING = "missing"
REASON_OUT_OF_RETENTION = "out_of_retention"
REASON_LABELS = {
    REASON_MISSING: "该日无档（未采集/非交易日/抓取失败）",
    REASON_OUT_OF_RETENTION: "超出本地保留窗（滚动清理已蒸发）",
}

# coverage 数据源说明（完整与降级响应同款共享：degraded parity 契约——
# 降级 payload 不得比完整 payload 薄，source/source_note 必须齐备）
_COVERAGE_SOURCE = [
    "market_limit_snapshots(三池5分钟桶)",
    "market_sector_snapshots(thsdk竞价行)",
    "watch_push_ledger(推票台账)",
]
_COVERAGE_SOURCE_NOTE = (
    "事件全部由本地表推导，零上游采集：涨停/炸板/回封=三池桶相邻diff；"
    "竞价=09:25竞价行阈值过滤；板块=涨停家数按桶聚合（行业归属取竞价行）；"
    "推票=台账首见。保留窗引用 maintenance 常量（三池桶60日/竞价行180日）。"
)
_KIND_SOURCES = {
    "limit": "market_limit_snapshots",
    "broken": "market_limit_snapshots",
    "reseal": "market_limit_snapshots",
    "auction": "market_sector_snapshots:thsdk_auction_wencai",
    "sector": "market_limit_snapshots+竞价行行业归属",
    "push": "watch_push_ledger",
}

_feed_cache: dict[str, tuple[float, dict]] = {}
_feed_cache_lock = threading.Lock()


def _limit_unavailable_reason(trade_date: str) -> str:
    """三池桶无档原因（保留窗=LIMIT_SNAPSHOT_KEEP_TRADE_DATES，单一事实源）。"""
    return _unavailable_reason(
        "market_limit_snapshots", "trade_date", trade_date, LIMIT_SNAPSHOT_KEEP_TRADE_DATES,
    )


def _sector_unavailable_reason(trade_date: str) -> str:
    """竞价行无档原因（market_sector_snapshots 按表全源 distinct 交易日算窗，
    与 maintenance 滚动清理的口径一致）。"""
    return _unavailable_reason(
        "market_sector_snapshots", "trade_date", trade_date, SECTOR_SNAPSHOT_KEEP_TRADE_DATES,
    )


# ---------------- 本地表读取（缺表/缺行显性降级，不抛错） ----------------

def _load_limit_buckets(trade_date: str) -> dict[str, dict]:
    """当日三池桶 → ``{bucket_ts: {up:set|None, down:set|None, up_streaks:dict,
    up_seals:dict, down_streaks:dict, down_seals:dict}}``。

    只读 up/down 两方向（broken 池是 up 池离池结果的确认视图，事件以 up 池
    消失为触发键，与 get_snapshot_view 封板节奏 diff 同口径）。方向键用
    None 表示「该桶缺此方向行」、空集表示「有行且为空池」——空池必须照常
    成为下一桶的 diff 基线（get_snapshot_view 同语义），否则跨空池桶的
    离池/回池会整段丢失。up/down 各自独立映射：同桶两方向行的 SQL 返回
    顺序不保证，共用一张 map 会被后到的行覆盖。
    """
    with closing(get_conn()) as conn:
        rows = conn.execute(
            """SELECT bucket_ts, direction, symbols, streaks, seals
               FROM market_limit_snapshots WHERE trade_date = ? ORDER BY bucket_ts""",
            (trade_date,),
        ).fetchall()
    buckets: dict[str, dict] = {}
    for bucket_ts, direction, symbols_json, streaks_json, seals_json in rows:
        entry = buckets.setdefault(
            str(bucket_ts),
            {"up": None, "down": None, "up_streaks": {}, "up_seals": {},
             "down_streaks": {}, "down_seals": {}},
        )
        try:
            symbols = set(json.loads(symbols_json or "[]"))
        except (ValueError, TypeError):
            symbols = set()
        try:
            streaks = {str(k): v for k, v in json.loads(streaks_json or "{}").items() if v}
        except (ValueError, TypeError):
            streaks = {}
        try:
            seals = json.loads(seals_json or "{}")
        except (ValueError, TypeError):
            seals = {}
        if direction == "up":
            entry["up"] = symbols
            entry["up_streaks"] = streaks
            entry["up_seals"] = seals
        elif direction == "down":
            entry["down"] = symbols
            entry["down_streaks"] = streaks
            entry["down_seals"] = seals
    return buckets


def _load_auction_snapshot(trade_date: str) -> dict | None:
    """当日 THSDK 竞价行 payload（无行/读失败返回 None，不触任何外呼）。"""
    import market_sources

    try:
        with closing(get_conn()) as conn:
            row = conn.execute(
                """SELECT payload FROM market_sector_snapshots
                   WHERE trade_date=? AND snapshot_key=? AND source=?""",
                (trade_date, f"{trade_date} 09:25", market_sources._AUCTION_SOURCE),
            ).fetchone()
    except sqlite3.OperationalError:
        return None
    if not row or not row[0]:
        return None
    try:
        payload = json.loads(row[0])
    except (ValueError, TypeError):
        return None
    return payload if isinstance(payload, dict) else None


def load_ths_l1_map(trade_date: str) -> dict[str, str]:
    """{ts_code: 同花顺一级行业}：取 ≤trade_date 最近一档竞价行（定格分组大类用）。

    行业归属是慢变量，当日竞价档缺失时用前一档；只读 SQLite 不外呼，
    无表/无档/坏档返回 {}（调用方回退东财行业，诚实降级）。
    """
    import market_sources

    try:
        with closing(get_conn()) as conn:
            row = conn.execute(
                """SELECT payload FROM market_sector_snapshots
                   WHERE trade_date<=? AND source=? AND snapshot_key=trade_date || ' 09:25'
                   ORDER BY trade_date DESC LIMIT 1""",
                (trade_date, market_sources._AUCTION_SOURCE),
            ).fetchone()
        payload = json.loads(row[0]) if row and row[0] else None
    except (sqlite3.OperationalError, ValueError, TypeError):
        return {}
    return _industry_map(payload if isinstance(payload, dict) else None)


def _load_ledger_rows(trade_date: str) -> list[dict]:
    """当日推票台账行（首见口径权威源；表缺/读失败返回空）。"""
    try:
        with closing(get_conn()) as conn:
            rows = conn.execute(
                """SELECT code, name, sector, board_code, first_seen, last_seen
                   FROM watch_push_ledger
                   WHERE date = ? AND first_seen != '' ORDER BY first_seen, code""",
                (trade_date,),
            ).fetchall()
    except sqlite3.OperationalError:
        return []
    return [dict(row) for row in rows]


def _newer_distinct_dates(table: str, date_col: str, trade_date: str) -> int | None:
    """表内严格晚于 trade_date 的 distinct 交易日数（保留窗判断用；读失败 None）。"""
    try:
        with closing(get_conn()) as conn:
            row = conn.execute(
                f"SELECT COUNT(DISTINCT [{date_col}]) FROM [{table}] WHERE [{date_col}] > ?",
                (trade_date,),
            ).fetchone()
    except sqlite3.OperationalError:
        return None
    return int(row[0]) if row else 0


def _unavailable_reason(table: str, date_col: str, trade_date: str, keep: int) -> str:
    """无档原因：更新的 distinct 交易日 ≥ 保留窗 ⇒ out_of_retention，否则 missing。

    保留窗数字引用 maintenance 常量（单一事实源），此处只做比较不复制数字。
    """
    newer = _newer_distinct_dates(table, date_col, trade_date)
    if newer is not None and newer >= keep:
        return REASON_OUT_OF_RETENTION
    return REASON_MISSING


def _distinct_dates(table: str, date_col: str, where: str = "", args: tuple = ()) -> set[str]:
    try:
        with closing(get_conn()) as conn:
            rows = conn.execute(
                f"SELECT DISTINCT [{date_col}] FROM [{table}]{where}", args,
            ).fetchall()
    except sqlite3.OperationalError:
        return set()
    return {str(row[0]) for row in rows}


# ---------------- 事件装配（各 kind 独立，缺源不影响其他 kind） ----------------

def _hhmm(ts: str) -> str:
    return str(ts)[11:16]


def _bucket_dt(trade_date: str, ts: str) -> datetime | None:
    try:
        return datetime.strptime(f"{trade_date} {_hhmm(ts)}", "%Y-%m-%d %H:%M")
    except ValueError:
        return None


def _event(trade_date: str, time_hhmm: str, kind: str, *, code: str = "", name: str = "",
           direction: str | None = None, sector: str | None = None,
           summary: str = "", detail: dict | None = None) -> dict:
    return {
        "ts": f"{trade_date} {time_hhmm}",
        "time": time_hhmm,
        "kind": kind,
        "kind_label": KIND_LABELS[kind],
        "direction": direction,
        "code": code,
        "name": name,
        "sector": sector,
        "summary": summary,
        "detail": detail or {},
    }


def _board_label(streak) -> str:
    """连板标签：1=首板，≥2=N连板（streaks 口径，首桶含跨日连板计数）。"""
    try:
        streak = int(streak or 1)
    except (TypeError, ValueError):
        streak = 1
    return "首板" if streak <= 1 else f"{streak}连板"


def _industry_map(auction_payload: dict | None) -> dict[str, str]:
    """竞价行 items → {ts_code: 同花顺一级行业}（板块归属与事件 sector 富化共用）。"""
    if not auction_payload:
        return {}
    mapping: dict[str, str] = {}
    for item in auction_payload.get("items") or []:
        if not isinstance(item, dict):
            continue
        code = str(item.get("code") or "")
        if not code:
            continue
        industry = str(item.get("industry") or "").strip()
        if not industry:
            # 与 market_sources._summarize_auction_rows 同规则：路径首段
            industry = str(item.get("industry_path") or "").split("-", 1)[0].strip()
        if industry:
            mapping[code] = industry
    return mapping


def assemble_limit_events(trade_date: str, buckets: dict[str, dict],
                          industry_map: dict[str, str]) -> list[dict]:
    """三池桶相邻 diff → limit（涨停/跌停）/ broken / reseal 事件。

    - 首桶（真实数据最早 09:25）在榜 up 票 = limit 事件（含竞价一字板）；
    - 后续桶：up 池新增 → limit；up 池消失 → broken（再进且此前 broken 过 →
      reseal，回封用时=两事件桶时间差）；down 池新增 → limit direction=down；
    - 炸后回封再离池再计一次 broken（与封板节奏 diff 同口径）。
    """
    events: list[dict] = []
    # code -> {name, seal_yi, entered_dt, broken_dt}，进/离池状态随桶推进
    state: dict[str, dict] = {}

    def seal_meta(seals: dict, code: str) -> tuple[str, float | None]:
        meta = seals.get(code) or {}
        return str((meta or {}).get("n") or ""), to_float((meta or {}).get("a"))

    up_buckets = [ts for ts in sorted(buckets) if buckets[ts]["up"] is not None]
    prev_up: set[str] | None = None
    for ts in up_buckets:
        entry = buckets[ts]
        current = entry["up"] or set()
        hhmm = _hhmm(ts)
        moment = _bucket_dt(trade_date, ts)
        new_up = current if prev_up is None else current - prev_up
        gone_up = set() if prev_up is None else prev_up - current
        for code in sorted(new_up):
            name, seal_yi = seal_meta(entry["up_seals"], code)
            streak = entry["up_streaks"].get(code)
            sector = industry_map.get(code)
            prior = state.get(code)
            if prior and prior.get("broken_dt") is not None:
                # 炸后回封：reseal 事件，回封用时=炸板桶到本桶的时间差
                reseal_minutes = None
                if moment is not None and prior.get("broken_dt") is not None:
                    reseal_minutes = int((moment - prior["broken_dt"]).total_seconds() // 60)
                summary = (
                    f"回封 · {_board_label(streak)}"
                    + (f" · 炸板{reseal_minutes}分钟后回封" if reseal_minutes is not None else "")
                    + (f" · 封单{seal_yi:.2f}亿" if seal_yi is not None else "")
                )
                events.append(_event(
                    trade_date, hhmm, "reseal", code=code, name=name, direction="up",
                    sector=sector, summary=summary,
                    detail={
                        "streak": int(streak) if streak else None,
                        "seal_yi": seal_yi,
                        "reseal_minutes": reseal_minutes,
                        "broken_time": prior.get("broken_time"),
                    },
                ))
            else:
                first_bucket = prev_up is None
                board = _board_label(streak)
                summary = f"{board}"
                if first_bucket:
                    summary += " · 首桶在榜（含竞价一字板）"
                if seal_yi is not None:
                    summary += f" · 封单{seal_yi:.2f}亿"
                if sector:
                    summary += f" · {sector}"
                events.append(_event(
                    trade_date, hhmm, "limit", code=code, name=name, direction="up",
                    sector=sector, summary=summary,
                    detail={
                        "streak": int(streak) if streak else None,
                        "seal_yi": seal_yi,
                        "first_bucket": first_bucket,
                    },
                ))
            state[code] = {
                "name": name or (prior or {}).get("name", ""),
                "seal_yi": seal_yi if seal_yi is not None else (prior or {}).get("seal_yi"),
                "entered_dt": moment,
                "entered_time": hhmm,
                "broken_dt": None,
                "broken_time": None,
            }
        for code in sorted(gone_up):
            prior = state.get(code) or {}
            sealed_minutes = None
            if moment is not None and prior.get("entered_dt") is not None:
                sealed_minutes = int((moment - prior["entered_dt"]).total_seconds() // 60)
            sector = industry_map.get(code)
            name = prior.get("name") or ""
            summary = "炸板"
            if sealed_minutes is not None:
                summary += f" · 在板{sealed_minutes}分钟"
            if sector:
                summary += f" · {sector}"
            events.append(_event(
                trade_date, hhmm, "broken", code=code, name=name, direction="up",
                sector=sector, summary=summary,
                detail={
                    # 开板数（zbc）不在桶表落库（见模块 docstring 映射），以在板时长代替
                    "sealed_minutes": sealed_minutes,
                    "last_seal_yi": prior.get("seal_yi"),
                    "limit_time": prior.get("entered_time"),
                },
            ))
            if code in state:
                state[code]["broken_dt"] = moment
                state[code]["broken_time"] = hhmm
        prev_up = current

    # 跌停方向：down 池相邻 diff（首桶全量为首触跌停）
    down_buckets = [ts for ts in sorted(buckets) if buckets[ts]["down"] is not None]
    prev_down: set[str] | None = None
    for ts in down_buckets:
        entry = buckets[ts]
        current = entry["down"] or set()
        hhmm = _hhmm(ts)
        new_down = current if prev_down is None else current - prev_down
        for code in sorted(new_down):
            name, seal_yi = seal_meta(entry["down_seals"], code)
            streak = entry["down_streaks"].get(code)
            sector = industry_map.get(code)
            label = "跌停" if not streak or int(streak or 1) <= 1 else f"{int(streak)}日跌停"
            summary = label + (f" · {sector}" if sector else "")
            events.append(_event(
                trade_date, hhmm, "limit", code=code, name=name, direction="down",
                sector=sector, summary=summary,
                detail={
                    "streak": int(streak) if streak else None,
                    "seal_yi": seal_yi,
                    "first_bucket": prev_down is None,
                },
            ))
        prev_down = current
    return events


def assemble_auction_event(trade_date: str, auction_payload: dict | None) -> list[dict]:
    """竞价抢筹：09:25 一次的聚合事件（高开×竞价额 top N，ST/北交所不上榜）。"""
    if not auction_payload:
        return []
    items = [i for i in (auction_payload.get("items") or []) if isinstance(i, dict)]
    candidates = []
    for item in items:
        code = str(item.get("code") or "")
        name = str(item.get("name") or "")
        amount_yi = to_float(item.get("amount_yi"))
        pct_chg = to_float(item.get("pct_chg"))
        # 上榜口径对齐 market_sources._auction_boards：缺钱或缺方向不判、
        # 北交所/ST 不上榜（口径纯沪深）；本流再加金额下限
        if not code or amount_yi is None or pct_chg is None:
            continue
        if code.endswith(".BJ") or "ST" in name.upper():
            continue
        if pct_chg <= 0 or amount_yi < AUCTION_GRAB_MIN_AMOUNT_YI:
            continue
        candidates.append({
            "code": code, "name": name,
            "industry": str(item.get("industry") or ""),
            "amount_yi": round(amount_yi, 2),
            "pct_chg": round(pct_chg, 2),
        })
    if not candidates:
        return []
    candidates.sort(key=lambda row: (-row["amount_yi"], row["code"]))
    picked = candidates[:AUCTION_GRAB_TOP_N]
    leader = picked[0]
    total_yi = round(sum(row["amount_yi"] for row in picked), 2)
    summary = (
        f"竞价抢筹Top{len(picked)} · 合计{total_yi:.2f}亿 · "
        f"领投{leader['name']}{leader['amount_yi']:.2f}亿({leader['pct_chg']:+.1f}%)"
    )
    return [_event(
        trade_date, "09:25", "auction", summary=summary,
        detail={
            "items": picked,
            "candidate_count": len(candidates),
            "min_amount_yi": AUCTION_GRAB_MIN_AMOUNT_YI,
            "top_n": AUCTION_GRAB_TOP_N,
        },
    )]


def assemble_sector_events(trade_date: str, buckets: dict[str, dict],
                           industry_map: dict[str, str]) -> list[dict]:
    """板块新起/接力：up 池逐桶按行业聚合，相邻桶对比（见模块 docstring 映射）。

    - 单桶新增 ≥SECTOR_EMERGE_MIN_NEW 且上一桶该板块 0 家 → 新起；
    - 单桶新增 ≥SECTOR_RELAY_MIN_NEW 且上一桶已有在板 → 接力成立；
    - 无行业归属的票不参与（不归入「未知板块」伪造聚集）。
    """
    events: list[dict] = []
    up_buckets = [ts for ts in sorted(buckets) if buckets[ts]["up"] is not None]
    prev_up: set[str] | None = None
    prev_boards: dict[str, int] = {}
    # 跨桶累计（2026-10-13 联审 A 案）：零散分桶的新增跨桶累加，当日累计首次
    # 达到 SECTOR_EMERGE_MIN_NEW 补发一次 emerge——修复皇台酒业 09:30/金种子酒
    # 09:45 分桶各 1 家时白酒（→食品饮料）漏报。new_up=current-prev_up 只计
    # 真正新增；同票炸板回封重复进池按代码去重只记首次新增桶。
    daily_new_by_board: dict[str, dict[str, dict]] = {}  # 板块 -> 代码 -> {time, name}
    boards_evented: set[str] = set()      # 当日已出过同桶口径事件（emerge/relay）
    boards_cumulative_sent: set[str] = set()
    for ts in up_buckets:
        entry = buckets[ts]
        current = entry["up"] or set()
        hhmm = _hhmm(ts)
        new_up = current if prev_up is None else current - prev_up
        new_by_board: dict[str, list[str]] = {}
        current_boards: dict[str, int] = {}
        for code in current:
            board = industry_map.get(code)
            if not board:
                continue
            current_boards[board] = current_boards.get(board, 0) + 1
        for code in new_up:
            board = industry_map.get(code)
            if board:
                new_by_board.setdefault(board, []).append(code)
        for board in sorted(new_by_board):
            new_codes = new_by_board[board]
            if len(new_codes) < SECTOR_EMERGE_MIN_NEW:
                continue
            prev_count = prev_boards.get(board, 0)
            action = "emerge" if prev_count == 0 else "relay"
            if action == "relay" and len(new_codes) < SECTOR_RELAY_MIN_NEW:
                continue
            names = []
            for code in sorted(new_codes):
                meta = (entry["up_seals"].get(code) or {})
                names.append({"code": code, "name": str((meta or {}).get("n") or "")})
            total = current_boards.get(board, 0)
            label = "新起" if action == "emerge" else "接力成立"
            summary = (
                f"{board} {label}：新增{len(new_codes)}家"
                + (f"（存量{prev_count}家后接力，共{total}家）" if action == "relay"
                   else f"（共{total}家）")
            )
            events.append(_event(
                trade_date, hhmm, "sector", sector=board, summary=summary,
                detail={
                    "board": board,
                    "action": action,
                    "prev_count": prev_count,
                    "new_count": len(new_codes),
                    "total_count": total,
                    "new_stocks": names,
                },
            ))
            boards_evented.add(board)
        # 跨桶累计补发：单桶不足阈值且当日未出过同桶事件的板块，累计首次达标
        # 补发一次（每板块每日至多一次）；同桶已发过的不重复
        for board in sorted(new_by_board):
            if board in boards_evented or board in boards_cumulative_sent:
                continue
            accumulated = daily_new_by_board.setdefault(board, {})
            for code in new_by_board[board]:
                if code in accumulated:
                    continue
                meta = (entry["up_seals"].get(code) or {})
                accumulated[code] = {
                    "time": hhmm,
                    "name": str((meta or {}).get("n") or ""),
                }
            if len(accumulated) < SECTOR_EMERGE_MIN_NEW:
                continue
            names = [
                {"code": code, "name": info["name"], "time": info["time"]}
                for code, info in sorted(accumulated.items())
            ]
            roster = "/".join(info["name"] for _, info in sorted(accumulated.items()))
            times = "/".join(info["time"] for _, info in sorted(accumulated.items()))
            summary = (
                f"{board} 新起（跨桶累计）：新增{len(accumulated)}家"
                f"（{roster}，{times}）"
            )
            events.append(_event(
                trade_date, hhmm, "sector", sector=board, summary=summary,
                detail={
                    "board": board,
                    "action": "emerge",
                    "cross_bucket": True,
                    "prev_count": prev_boards.get(board, 0),
                    "new_count": len(accumulated),
                    "total_count": current_boards.get(board, 0),
                    "new_stocks": names,
                },
            ))
            boards_cumulative_sent.add(board)
        prev_up = current
        prev_boards = current_boards
    return events


def assemble_push_events(trade_date: str, ledger_rows: list[dict]) -> list[dict]:
    """推票首见事件（台账 first_seen 为权威口径，不重算 push diff）。"""
    events = []
    for row in ledger_rows:
        hhmm = str(row.get("first_seen") or "")[:5]
        sector = str(row.get("sector") or "")
        summary = f"推票首见 · {sector}" if sector else "推票首见"
        events.append(_event(
            trade_date, hhmm, "push",
            code=str(row.get("code") or ""), name=str(row.get("name") or ""),
            sector=sector or None, summary=summary,
            detail={
                "board_code": str(row.get("board_code") or ""),
                "last_seen": str(row.get("last_seen") or ""),
                # T+1 分类不在台账落库（见模块 docstring 映射），不伪造
            },
        ))
    return events


# ---------------- 主入口（完整/降级同一构建函数，degraded parity） ----------------

def parse_kinds(raw: str | None) -> list[str]:
    """kinds 查询参数解析：空=全部；未知 kind 抛 ValueError（路由转 400）。"""
    if raw is None or not raw.strip():
        return list(SKYEYE_KINDS)
    kinds = []
    for token in raw.split(","):
        token = token.strip().lower()
        if not token:
            continue
        if token not in SKYEYE_KINDS:
            raise ValueError(f"未知事件类型: {token}")
        if token not in kinds:
            kinds.append(token)
    return kinds or list(SKYEYE_KINDS)


def _coverage_entry(kind: str, *, available: bool, buckets: int = 0,
                    reason: str | None = None, note: str | None = None) -> dict:
    return {
        "kind": kind,
        "label": KIND_LABELS[kind],
        "available": available,
        "buckets": buckets,
        "reason": reason,
        "reason_label": REASON_LABELS.get(reason or "") if reason else None,
        "note": note,
        "source": _KIND_SOURCES[kind],
    }


def build_skyeye_feed(date_iso: str | None = None, kinds_raw: str | None = None) -> dict:
    """天眼流主入口：六类事件装配 + 合并时间倒序 + per-kind coverage。

    只读本地表（零上游）；全部 kind 不可用时返回同构的显性 degraded payload。
    kinds_raw 为逗号分隔的事件类型过滤（空=全部），counts 始终是当日全 kind
    事件数（不受过滤影响）。ValueError 仅在 kinds 非法时抛出（路由转 400）。
    """
    kinds = parse_kinds(kinds_raw)
    requested = (date_iso or "").strip() or None
    kinds_key = ",".join(kinds)
    fast_key = f"req:{requested or '-'}|{kinds_key}"
    with _feed_cache_lock:
        fast_cached = _feed_cache.get(fast_key)
    if fast_cached and time.monotonic() - fast_cached[0] < SKYEYE_CACHE_TTL_SECONDS:
        return fast_cached[1]

    dates: set[str] = set()
    dates |= _distinct_dates("market_limit_snapshots", "trade_date")
    dates |= _distinct_dates("market_sector_snapshots", "trade_date")
    dates |= _distinct_dates("watch_push_ledger", "date")
    resolved = requested or datetime.now().date().isoformat()
    if dates:
        older = sorted(d for d in dates if d <= (requested or "9999-12-31"))
        if older:
            resolved = older[-1]

    cache_key = f"{requested or '-'}|{resolved}|{kinds_key}"
    with _feed_cache_lock:
        cached = _feed_cache.get(cache_key)
    if cached and time.monotonic() - cached[0] < SKYEYE_CACHE_TTL_SECONDS:
        return cached[1]

    # ---- 各 kind 独立装配：任一源缺失/读失败只影响自己的 coverage ----
    events_by_kind: dict[str, list[dict]] = {kind: [] for kind in SKYEYE_KINDS}
    coverage: dict[str, dict] = {}

    buckets: dict[str, dict] = {}
    try:
        buckets = _load_limit_buckets(resolved)
    except Exception:
        logger.exception("skyeye_limit_buckets_failed date=%s", resolved)
        buckets = {}
    auction_payload = None
    try:
        auction_payload = _load_auction_snapshot(resolved)
    except Exception:
        logger.exception("skyeye_auction_read_failed date=%s", resolved)
        auction_payload = None
    ledger_rows: list[dict] = []
    try:
        ledger_rows = _load_ledger_rows(resolved)
    except Exception:
        logger.exception("skyeye_ledger_read_failed date=%s", resolved)
        ledger_rows = []

    auction_items = (auction_payload or {}).get("items") or []
    industry_map = _industry_map(auction_payload)
    # 桶数按当日出现过的 distinct bucket_ts 计（limit kind 含 up/down 两方向）
    bucket_count = len(buckets)

    # limit/broken/reseal：同源同档（三池桶），共用同一份无档原因
    limit_reason = None
    if not bucket_count:
        limit_reason = _limit_unavailable_reason(resolved)
    for kind in ("limit", "broken", "reseal"):
        coverage[kind] = _coverage_entry(
            kind, available=bucket_count > 0, buckets=bucket_count,
            reason=None if bucket_count else limit_reason,
        )
    if bucket_count:
        stock_events = assemble_limit_events(resolved, buckets, industry_map)
        for kind in ("limit", "broken", "reseal"):
            events_by_kind[kind] = [e for e in stock_events if e["kind"] == kind]

    # auction：竞价行（180 日窗）
    if auction_items:
        coverage["auction"] = _coverage_entry("auction", available=True, buckets=1)
        events_by_kind["auction"] = assemble_auction_event(resolved, auction_payload)
    else:
        coverage["auction"] = _coverage_entry(
            "auction", available=False, buckets=0,
            reason=_sector_unavailable_reason(resolved),
            note=None if auction_payload is None else "竞价行无有效明细",
        )

    # sector：三池桶 + 竞价行行业归属（双依赖，缺任一显性标注）
    if bucket_count and industry_map:
        coverage["sector"] = _coverage_entry("sector", available=True, buckets=bucket_count)
        events_by_kind["sector"] = assemble_sector_events(resolved, buckets, industry_map)
    elif bucket_count:
        coverage["sector"] = _coverage_entry(
            "sector", available=False, buckets=0, reason=REASON_MISSING,
            note="当日无竞价行，板块归属缺失（涨停家数无法按行业聚合）",
        )
    else:
        coverage["sector"] = _coverage_entry(
            "sector", available=False, buckets=0, reason=limit_reason,
        )

    # push：台账首见（永不清理，无 out_of_retention）
    if ledger_rows:
        coverage["push"] = _coverage_entry("push", available=True, buckets=len(ledger_rows))
        events_by_kind["push"] = assemble_push_events(resolved, ledger_rows)
    else:
        coverage["push"] = _coverage_entry("push", available=False, buckets=0, reason=REASON_MISSING)

    merged = [event for kind in SKYEYE_KINDS for event in events_by_kind[kind]]
    merged.sort(key=lambda e: (e["ts"], e["kind"], e["code"]), reverse=True)
    counts = {kind: len(events_by_kind[kind]) for kind in SKYEYE_KINDS}

    unavailable_reasons = [
        f"{kind}:{entry['reason']}" for kind, entry in coverage.items()
        if not entry["available"] and entry["reason"]
    ]
    all_unavailable = all(not coverage[kind]["available"] for kind in SKYEYE_KINDS)
    degraded = {
        "reason": unavailable_reasons[0] if unavailable_reasons else "no_data",
        "reasons": unavailable_reasons or ["no_data"],
        "note": "全部事件源当日无档（详见 kinds_coverage 各项原因），不伪造事件",
    } if all_unavailable else None

    payload = {
        "date": resolved,
        "requested_date": requested,
        "kinds": kinds,
        "events": [e for e in merged if e["kind"] in kinds],
        "counts": counts,
        "kinds_coverage": {kind: coverage[kind] for kind in SKYEYE_KINDS},
        "coverage": {
            "source": _COVERAGE_SOURCE,
            "source_note": _COVERAGE_SOURCE_NOTE,
            "retention": {
                "limit_snapshots_keep_trade_dates": LIMIT_SNAPSHOT_KEEP_TRADE_DATES,
                "sector_snapshots_keep_trade_dates": SECTOR_SNAPSHOT_KEEP_TRADE_DATES,
            },
        },
        "degraded": degraded,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    now_mono = time.monotonic()
    with _feed_cache_lock:
        _feed_cache[cache_key] = (now_mono, payload)
        _feed_cache[fast_key] = (now_mono, payload)
        while len(_feed_cache) > 64:
            oldest_key = next(iter(_feed_cache))
            _feed_cache.pop(oldest_key, None)
    return payload


def _maybe_trigger_push_evaluation() -> None:
    """推票缓存过期则 fire-and-forget 触发评估（旁路，不阻塞 feed 响应）。

    2026-10-14 盘中急修（用户报：天眼推票首见必须去盯单页刷新才显示）：
    first_seen 由 get_push_snapshot 评估写入，但唯一调用方是 /watch 页；
    盘中页天眼只读台账不触发评估——加这道旁路让盘中页也能驱动首见落账。

    - 缓存新鲜（monotonic-at < PUSH_SCAN_TTL）→ 零开销跳过
    - 缓存过期/空 → daemon Thread fire-and-forget 调 get_push_snapshot
      （非交易时段 get_push_snapshot 内部 not in_window 自兜底吃缓存，
      不会真的重建——线程开销可忽略）
    - import 放函数内避免循环依赖（skyeye_feed 先例）
    """
    try:
        from datetime import datetime as _dt

        import watchlist_push

        # 非交易时段不触发（防 skyeye 测试污染 push 测试的全局缓存）
        if not watchlist_push._in_refresh_window(_dt.now().astimezone()):
            return
        with watchlist_push._push_lock:
            payload = watchlist_push._push_cache.get("payload")
            at = watchlist_push._push_cache.get("at", 0.0)
        stale = payload is None or (time.monotonic() - at) >= watchlist_push.PUSH_SCAN_TTL
        if stale:
            import threading as _th

            _th.Thread(
                target=watchlist_push.get_push_snapshot,
                daemon=True,
                name="skyeye-push-eval",
            ).start()
    except Exception:
        pass  # 旁路失败不影响 feed 正常响应


def get_skyeye_feed(date_iso: str | None = None, kinds_raw: str | None = None) -> dict:
    """TTL 缓存包装（30s，design 拍板；盘中轮询与回放共用同一路径）。"""
    _maybe_trigger_push_evaluation()
    return build_skyeye_feed(date_iso, kinds_raw)
