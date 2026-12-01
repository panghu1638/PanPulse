"""逐股资金每日归档 + 龙头相对强度（2026-11-04，03 证据区重做子任务 2）。

归档单元 = 当日雷达 close 快照里的板块（剔统计板）× 其东财成分股：涨跌幅、成交额、
主力净额同表落档，时点一致；回放日个股层与龙头相对强度都从这一份档派生。

口径（用户拍板 Q3）：东财 f62 为主；某板东财资金不可用（异常或对本板零覆盖）时整板改用
Tushare moneyflow（大单+特大单）并标 fund_source='tushare'，同板绝不混口径。

时点闸：东财接口只给最新时段，T 日之后已开新时段即拒绝落档（fail-closed）。
不回补历史：历史成分无时点一致来源，回补 = 未来函数（宪法 §2）。
"""
from __future__ import annotations

import logging
import time
from contextlib import closing
from datetime import datetime

import db
import linkage_fund_radar
import screener_base
import sector_history
import sector_linkage
import stock_daily_archive
import tushare_client as tc

logger = logging.getLogger(__name__)

ARCHIVE_DEADLINE_SECONDS = 240
_PAGE_SIZE = 100
_MAX_PAGES = 5
# 东财 clist 主机（push2 主域掐 urllib TLS，见 emhttp 文档，故 push2delay 优先）
_CLIST_HOSTS = (
    "https://push2delay.eastmoney.com",
    "https://1.push2.eastmoney.com",
)
# 板间节流：此前 70+ 板 20 秒打完，是诱发限流的直接原因
_BOARD_PAUSE_SECONDS = 0.5
# 连续这么多板成分请求异常 → 判源级拒连，触发与 market_sources 共享的 clist 熔断
ARCHIVE_TRIP_FAILS = 5
# 成分异常的重试轮数上限（按交易日、进程内计）：少数板持续异常凑不够连续熔断时，
# 防止错峰链每个 tick（约 1 分钟）重打一整夜；到顶返回结果，缺档如实留在 missing
MAX_CONSTITUENT_RETRY_ROUNDS = 6
_constituent_retry_rounds: dict[str, int] = {}
_CLIST_TIMEOUT_SECONDS = 6
_HS300 = "000300.SH"


# ---------------- 存储 ----------------

def _ensure_tables(conn) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS stock_fund_archive_boards (
            trade_date TEXT NOT NULL,
            board_code TEXT NOT NULL,
            sector TEXT,
            status TEXT NOT NULL,
            reason TEXT,
            fund_source TEXT,
            constituents_total INTEGER,
            fetched_count INTEGER,
            fund_coverage INTEGER,
            as_of TEXT NOT NULL,
            PRIMARY KEY (trade_date, board_code)
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS stock_fund_archive (
            trade_date TEXT NOT NULL,
            board_code TEXT NOT NULL,
            symbol TEXT NOT NULL,
            ts_code TEXT,
            name TEXT,
            pct_chg REAL,
            amount_yi REAL,
            fund_net_yi REAL,
            PRIMARY KEY (trade_date, board_code, symbol)
        )"""
    )


def write_board(
    trade_date: str,
    board_code: str,
    *,
    sector: str,
    status: str,
    as_of: str,
    reason: str | None = None,
    fund_source: str | None = None,
    constituents_total: int | None = None,
    stocks: list[dict] | tuple = (),
) -> None:
    """单板一个事务：删明细 → 写明细 → 覆盖板头（重跑幂等，单板失败不波及他板）。"""
    stocks = list(stocks)
    coverage = sum(1 for s in stocks if s.get("fund_net_yi") is not None)
    with closing(db.get_conn()) as conn:
        _ensure_tables(conn)
        with conn:
            conn.execute(
                "DELETE FROM stock_fund_archive WHERE trade_date=? AND board_code=?",
                (trade_date, board_code),
            )
            conn.executemany(
                """INSERT INTO stock_fund_archive
                   (trade_date, board_code, symbol, ts_code, name, pct_chg, amount_yi, fund_net_yi)
                   VALUES (?,?,?,?,?,?,?,?)""",
                [
                    (trade_date, board_code, s["symbol"], s.get("ts_code"), s.get("name"),
                     s.get("pct_chg"), s.get("amount_yi"), s.get("fund_net_yi"))
                    for s in stocks
                ],
            )
            conn.execute(
                """INSERT OR REPLACE INTO stock_fund_archive_boards
                   (trade_date, board_code, sector, status, reason, fund_source,
                    constituents_total, fetched_count, fund_coverage, as_of)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (trade_date, board_code, sector, status, reason, fund_source,
                 constituents_total, len(stocks), coverage, as_of),
            )


def _ok_boards(trade_date: str) -> set[str]:
    with closing(db.get_conn()) as conn:
        _ensure_tables(conn)
        rows = conn.execute(
            "SELECT board_code FROM stock_fund_archive_boards WHERE trade_date=? AND status='ok'",
            (trade_date,),
        ).fetchall()
    return {str(row[0]) for row in rows}


def get_archived_board_stocks(board_code: str, trade_date: str) -> dict | None:
    """回放读档：板头不存在或非 ok → None（调用方按缺数据处理，绝不邻近日顶包）。"""
    with closing(db.get_conn()) as conn:
        _ensure_tables(conn)
        head = conn.execute(
            """SELECT status, fund_source, constituents_total, fund_coverage, as_of
               FROM stock_fund_archive_boards WHERE trade_date=? AND board_code=?""",
            (trade_date, board_code),
        ).fetchone()
        if head is None or head["status"] != "ok":
            return None
        rows = conn.execute(
            """SELECT symbol, ts_code, name, pct_chg, amount_yi, fund_net_yi
               FROM stock_fund_archive WHERE trade_date=? AND board_code=?
               ORDER BY amount_yi DESC""",
            (trade_date, board_code),
        ).fetchall()
    return {
        "found": True,
        "source": "archive",
        "fund_source": head["fund_source"],
        "trade_date": trade_date,
        "as_of": head["as_of"],
        "total": head["constituents_total"] or len(rows),
        "fund_coverage": head["fund_coverage"] or 0,
        "stocks": [dict(row) for row in rows],
    }


# ---------------- 东财成分（按成交额降序） ----------------

def _eastmoney_clist(params: dict) -> dict:
    """走 emhttp（直连 + 全 UA），push2delay 优先多主机回退。

    2026-11-23：此前裸 urlopen（缩写 UA、继承系统代理、单主机无重试）遇东财限流
    即 RemoteDisconnected，11-13～11-20 每晚 59–72 板缺档。
    """
    import emhttp

    return emhttp.get_json_first_ok(
        [f"{host}/api/qt/clist/get" for host in _CLIST_HOSTS],
        params=params, timeout=_CLIST_TIMEOUT_SECONDS,
    )


def _fetch_board_members(board_code: str) -> tuple[list[dict], int]:
    """成分 + 涨跌幅 + 成交额，fid=f6 成交额降序（≤500 只截断不伤龙头）；剔北交所。

    不复用 tc.get_market_board_stocks：它按涨幅排序截断，大板会把放量下跌的龙头截掉。
    """
    members: list[dict] = []
    seen: set[str] = set()
    total = 0
    for page in range(1, _MAX_PAGES + 1):
        payload = _eastmoney_clist({
            "pn": page, "pz": _PAGE_SIZE, "po": 1, "np": 1, "fltt": 2, "invt": 2,
            "fid": "f6", "fs": f"b:{board_code}", "fields": "f12,f13,f14,f3,f6",
        })
        # rc≠0（如 102 不服务该板块）是确定性拒答：按无成分处理，不进重试
        data = (payload.get("data") or {}) if payload.get("rc") in (0, None) else {}
        rows = data.get("diff") or []
        if not rows:
            break
        total = int(data.get("total") or 0)
        for row in rows:
            symbol = str(row.get("f12") or "")
            if not symbol or symbol in seen:
                continue
            seen.add(symbol)
            market = row.get("f13")
            ts_code = tc._eastmoney_stock_ts_code(symbol, int(market) if market not in (None, "-") else None)
            if ts_code.endswith(".BJ"):
                continue
            amount = tc._safe_float(row.get("f6"))
            members.append({
                "symbol": symbol,
                "ts_code": ts_code,
                "name": str(row.get("f14") or ""),
                "pct_chg": tc._safe_float(row.get("f3")),
                "amount_yi": round(amount / 1e8, 2) if amount is not None else None,
            })
        if len(seen) >= total or len(rows) < _PAGE_SIZE:
            break
    return members, total


# ---------------- 归档器 ----------------

def _now_iso() -> str:
    return datetime.now(tc._CN_TZ).isoformat(timespec="seconds")


def archive_stock_fund_daily(trade_date_compact: str | None = None) -> dict:
    """错峰链 17:30 槽位。未就绪/需补齐抛 ScanDataUnavailable（调度下轮重试，已 ok 板不重抓）。"""
    td_iso = (
        tc._format_date(trade_date_compact) if trade_date_compact
        else linkage_fund_radar._latest_ready_trade_date()
    )
    if not td_iso:
        raise screener_base.ScanDataUnavailable("no ready close snapshot")
    td_compact = td_iso.replace("-", "")
    if linkage_fund_radar._newer_session_exists(td_iso):
        raise screener_base.ScanDataUnavailable(f"newer session started after {td_iso}; eastmoney data is no longer {td_iso}")
    snapshot = linkage_fund_radar._load_snapshot(td_iso)
    if not snapshot:
        raise screener_base.ScanDataUnavailable(f"close snapshot {td_iso} not ready")

    boards: dict[str, str] = {}
    for item in snapshot.get("items") or []:
        code = str(item.get("board_code") or "")
        name = str(item.get("sector") or item.get("board_name") or "")
        if code and name and code not in boards and not linkage_fund_radar._is_statistical(name):
            boards[code] = name

    import market_sources

    done = _ok_boards(td_iso)
    if market_sources.clist_blocked() and any(code not in done for code in boards):
        # 东财 clist 共享熔断冷却中：一个请求都不发（限流期续打只会续封）；走调度器
        # deferred_until 契约（info 级延后、不记账），冷却后下轮再补
        until = datetime.now(tc._CN_TZ).timestamp() + market_sources.clist_cooldown_remaining()
        return {
            "date": td_iso,
            "deferred_until": datetime.fromtimestamp(until, tc._CN_TZ).isoformat(timespec="seconds"),
            "reason": "eastmoney_clist_cooldown",
        }
    deadline = time.monotonic() + ARCHIVE_DEADLINE_SECONDS
    tushare_flows: dict | None = None
    missing: list[dict] = []
    retry_needed = False
    constituent_retry = False
    # 冷却刚到期（探测态）首板失败即再熔断；常态连续 ARCHIVE_TRIP_FAILS 板失败才熔断
    trip_after = 1 if market_sources.clist_probing() else ARCHIVE_TRIP_FAILS
    consecutive_fails = 0
    tripped = False
    requested = False

    for code, name in boards.items():
        if code in done:
            continue
        as_of = _now_iso()
        if not tripped and market_sources.clist_blocked():
            tripped = True  # 本轮自身或并发链（market_sources）已熔断：剩余板不再请求
        if tripped:
            write_board(td_iso, code, sector=name, status="missing", reason="source_cooldown", as_of=as_of)
            missing.append({"board_code": code, "reason": "source_cooldown"})
            constituent_retry = True
            continue
        if time.monotonic() > deadline:
            write_board(td_iso, code, sector=name, status="missing", reason="deadline", as_of=as_of)
            missing.append({"board_code": code, "reason": "deadline"})
            retry_needed = True
            continue
        if requested and _BOARD_PAUSE_SECONDS:
            time.sleep(_BOARD_PAUSE_SECONDS)
        requested = True
        try:
            members, total = _fetch_board_members(code)
        except Exception:
            logger.warning("逐股资金归档：成分失败 board=%s", code, exc_info=True)
            # 请求异常＝限流/瞬断，可恢复：记缺档并要求下轮重试（此前永不重抓）
            write_board(td_iso, code, sector=name, status="missing",
                        reason="constituents_unavailable", as_of=as_of)
            missing.append({"board_code": code, "reason": "constituents_unavailable"})
            constituent_retry = True
            consecutive_fails += 1
            if consecutive_fails >= trip_after:
                market_sources.clist_trip(f"逐股资金归档连续 {consecutive_fails} 板成分失败")
                tripped = True
            continue
        consecutive_fails = 0
        market_sources.clist_record_success()
        trip_after = ARCHIVE_TRIP_FAILS
        if not members:
            write_board(td_iso, code, sector=name, status="missing",
                        reason="constituents_unavailable", as_of=as_of)
            missing.append({"board_code": code, "reason": "constituents_unavailable"})
            continue

        try:
            fund_map = sector_linkage._board_fund_flow_map(code)
        except Exception:
            logger.warning("逐股资金归档：东财 f62 失败 board=%s，整板转 Tushare", code, exc_info=True)
            fund_map = {}
        covered = [m for m in members if fund_map.get(m["symbol"]) is not None]
        if covered:
            fund_source = "eastmoney"
            stocks = [{**m, "fund_net_yi": fund_map.get(m["symbol"])} for m in members]
        else:
            if tushare_flows is None:
                try:
                    tushare_flows = tc.get_moneyflow_by_date(td_compact) or {}
                except Exception:
                    logger.warning("逐股资金归档：Tushare moneyflow 失败 %s", td_compact, exc_info=True)
                    tushare_flows = {}
            if not tushare_flows:
                write_board(td_iso, code, sector=name, status="missing",
                            reason="tushare_not_ready", constituents_total=total, as_of=as_of)
                missing.append({"board_code": code, "reason": "tushare_not_ready"})
                retry_needed = True
                continue
            fund_source = "tushare"
            stocks = []
            for m in members:
                main_wan = (tushare_flows.get(m["symbol"]) or {}).get("main")
                fund = round(float(main_wan) / 10000, 2) if main_wan is not None else None
                stocks.append({**m, "fund_net_yi": fund})
        write_board(td_iso, code, sector=name, status="ok", fund_source=fund_source,
                    constituents_total=total, stocks=stocks, as_of=as_of)

    ok_count = len(_ok_boards(td_iso) & set(boards))
    result = {"date": td_iso, "added": ok_count, "total": len(boards), "missing": missing}
    give_up = False
    if constituent_retry:
        rounds = _constituent_retry_rounds.get(td_iso, 0) + 1
        _constituent_retry_rounds[td_iso] = rounds
        give_up = rounds >= MAX_CONSTITUENT_RETRY_ROUNDS
        if give_up:
            logger.warning("逐股资金归档 %s：成分重试 %d 轮到顶，%d 板缺档留存", td_iso, rounds, len(missing))
    if boards and ok_count == 0 and not give_up:
        raise screener_base.ScanDataUnavailable(f"stock fund archive {td_iso}: all boards failed {missing}")
    if retry_needed or (constituent_retry and not give_up):
        raise screener_base.ScanDataUnavailable(f"stock fund archive {td_iso}: retry needed {missing}")
    return result


# ---------------- 龙头相对强度 ----------------

def _round(value: float | None) -> float | None:
    return round(value, 4) if value is not None else None


def _diff(a: float | None, b: float | None) -> float | None:
    return _round(a - b) if a is not None and b is not None else None


def _adj_closes(ts_codes: list[str], dates: list[str]) -> dict[tuple[str, str], float]:
    if not ts_codes or not dates:
        return {}
    with closing(db.get_conn()) as conn:
        stock_daily_archive._ensure_table(conn)
        rows = conn.execute(
            f"""SELECT trade_date, ts_code, close, adj_factor FROM stock_daily_archive
                WHERE ts_code IN ({','.join('?' * len(ts_codes))})
                  AND trade_date IN ({','.join('?' * len(dates))})""",
            (*ts_codes, *dates),
        ).fetchall()
    return {
        (str(r["trade_date"]), str(r["ts_code"])): float(r["close"]) * float(r["adj_factor"])
        for r in rows
        if r["close"] is not None and r["adj_factor"] is not None
    }


def leader_relative_strength(board_code: str, trade_date: str) -> dict:
    """板内成交额前 3（停牌弃计不补位）当日/5 日收益 vs 板块、vs 沪深300。描述性，不入评分/账本。"""
    out = {"board_code": board_code, "trade_date": trade_date, "leaders": [], "leader_count": 0, "note": ""}
    archived = get_archived_board_stocks(board_code, trade_date)
    if archived is None:
        out["note"] = "该日无逐股资金归档"
        return out
    ranked = [s for s in archived["stocks"] if (s.get("amount_yi") or 0) > 0]
    ranked.sort(key=lambda s: -(s.get("amount_yi") or 0))
    top = ranked[:3]
    dropped = [s["symbol"] for s in top if s.get("pct_chg") is None]
    leaders = [s for s in top if s.get("pct_chg") is not None]

    td_compact = trade_date.replace("-", "")
    calendar = stock_daily_archive.archived_dates()
    idx = calendar.index(td_compact) if td_compact in calendar else None
    base_compact = calendar[idx - 5] if idx is not None and idx >= 5 else None
    prev_compact = calendar[idx - 1] if idx is not None and idx >= 1 else None
    window = calendar[idx - 4: idx + 1] if idx is not None and idx >= 4 else []

    # 板块：1 日=T 日 close 档；5 日=窗口 5 份 close 档复利，缺任一份 → None
    pct_by_date: dict[str, float | None] = {}
    for payload in sector_history.list_sector_close_snapshots(end=trade_date):
        for item in payload.get("items") or []:
            if str(item.get("board_code") or "") == board_code:
                pct_by_date[str(payload.get("trade_date") or "")] = item.get("pct_chg")
    board_1d = pct_by_date.get(trade_date)
    board_5d = None
    window_iso = [tc._format_date(d) for d in window]
    if len(window_iso) == 5 and all(pct_by_date.get(d) is not None for d in window_iso):
        growth = 1.0
        for d in window_iso:
            growth *= 1 + float(pct_by_date[d]) / 100
        board_5d = (growth - 1) * 100

    # 沪深300：精确日期，不回退邻近日
    try:
        index_rows = tc.get_index_daily(_HS300, days=30, date_iso=trade_date) or []
    except Exception:
        logger.warning("龙头相对强度：沪深300 日线失败 %s", trade_date, exc_info=True)
        index_rows = []
    closes = {str(r.get("date")): r.get("close") for r in index_rows if r.get("close") is not None}
    hs_t = closes.get(trade_date)
    hs_prev = closes.get(tc._format_date(prev_compact)) if prev_compact else None
    hs_base = closes.get(tc._format_date(base_compact)) if base_compact else None
    hs_1d = (hs_t / hs_prev - 1) * 100 if hs_t and hs_prev else None
    hs_5d = (hs_t / hs_base - 1) * 100 if hs_t and hs_base else None

    prices = _adj_closes([s["ts_code"] for s in leaders if s.get("ts_code")],
                         [d for d in (td_compact, base_compact) if d])
    for s in leaders:
        ret_1d = float(s["pct_chg"])
        p_t = prices.get((td_compact, s.get("ts_code")))
        p_b = prices.get((base_compact, s.get("ts_code"))) if base_compact else None
        ret_5d = (p_t / p_b - 1) * 100 if p_t and p_b else None
        out["leaders"].append({
            "symbol": s["symbol"],
            "name": s.get("name"),
            "amount_yi": s.get("amount_yi"),
            "ret_1d": _round(ret_1d),
            "ret_5d": _round(ret_5d),
            "excess_board_1d": _diff(ret_1d, board_1d),
            "excess_board_5d": _diff(ret_5d, board_5d),
            "excess_hs300_1d": _diff(ret_1d, hs_1d),
            "excess_hs300_5d": _diff(ret_5d, hs_5d),
        })
    out["leader_count"] = len(out["leaders"])
    notes = []
    if dropped:
        notes.append(f"停牌/无行情弃计不补位：{','.join(dropped)}")
    if board_5d is None:
        notes.append("板块 5 日缺档")
    if hs_1d is None or hs_5d is None:
        notes.append("沪深300 日线缺档")
    out["note"] = "；".join(notes)
    return out
