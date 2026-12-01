import sqlite3
import sys
import types
import pytest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import screener_api
import eval_engine


def _tracking_conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE screener_picks (
            id INTEGER PRIMARY KEY,
            screener_id INTEGER NOT NULL,
            entry_trade_date TEXT DEFAULT '',
            day_returns TEXT DEFAULT '',
            day_excess TEXT DEFAULT '',
            settled INTEGER DEFAULT 0,
            evaluated_at TEXT DEFAULT ''
        )"""
    )
    return conn


def test_empty_due_pick_is_retried_but_today_pick_is_not(monkeypatch):
    conn = _tracking_conn()
    conn.executemany(
        """INSERT INTO screener_picks
        (id, screener_id, entry_trade_date, day_returns, day_excess, evaluated_at)
        VALUES (?, 1, ?, '[]', '[]', '2026-07-29')""",
        [(1, "2026-07-28"), (2, "2026-07-29")],
    )
    captured = []
    monkeypatch.setattr(
        screener_api,
        "_compute_pick_updates",
        lambda rows, hold_days, today_iso, bench: captured.extend(row["id"] for row in rows) or [],
    )

    # bench 给出数据截止日 2026-07-29：pick1 章虽已到当天但收益未覆盖（坏章）
    # → 自动治愈重算；pick2 是当日新入选（not_due）→ 不重算。
    screener_api._ensure_in_progress_evaluated(
        conn, 1, 3, "2026-07-29", {"2026-07-29": 3900.5},
    )

    assert captured == [1]


def test_due_unsettled_pick_is_reevaluated_despite_current_stamp(monkeypatch):
    """T+3→T+2 结算窗口缩短自愈（2026-09-06）：章已盖到数据截止日、收益已齐，
    旧口径下未到期照旧跳过；新口径下应结未结必须进 pending 重算，不能被旧章短路。"""
    conn = _tracking_conn()
    conn.execute(
        """INSERT INTO screener_picks
        (id, screener_id, entry_trade_date, day_returns, day_excess, settled, evaluated_at)
        VALUES (1, 1, '2026-07-28', '[1.2, 0.8]', '[0.5, 0.3]', 0, '2026-07-29')"""
    )
    captured = []
    monkeypatch.setattr(
        screener_api,
        "_compute_pick_updates",
        lambda rows, hold_days, today_iso, bench: captured.extend(
            (row["id"], hold_days) for row in rows
        ) or [],
    )

    # T+3：2根K线未到期，章又新鲜 → 跳过（旧口径行为不变）
    screener_api._ensure_in_progress_evaluated(
        conn, 1, 3, "2026-07-29", {"2026-07-29": 3900.5},
    )
    assert captured == []

    # T+2：同样数据应结未结 → 自愈重算
    screener_api._ensure_in_progress_evaluated(
        conn, 1, 2, "2026-07-29", {"2026-07-29": 3900.5},
    )
    assert captured == [(1, 2)]


def test_force_refresh_bypasses_kline_cache(monkeypatch):
    calls = []

    def fake_kline(symbol, days=120, date_iso=None, force_refresh=False):
        calls.append(force_refresh)
        return [
            {"date": "2026-07-28", "close": 10.0},
            {"date": "2026-07-29", "open": 10.2, "close": 10.5},
            {"date": "2026-07-30", "open": 10.6, "close": 10.8},
        ]

    monkeypatch.setattr(screener_api.tc, "get_kline", fake_kline)
    monkeypatch.setattr(eval_engine, "market_trade_dates_after",
                        lambda after, count: [f"2026-07-{day:02d}" for day in range(29, 29 + count)])
    monkeypatch.setattr(eval_engine, "latest_elapsed_trade_date_iso", lambda: "2026-07-30")

    result = screener_api._evaluate_pick(
        "600000", "2026-07-28", 3, force_refresh=True,
    )

    assert calls == [True]
    # baseline = T+1 open = 10.2; T+1 close=10.5 -> +2.94%; T+2 close=10.8 -> +5.88%
    # （T+3=07-31 已到但无bar：None 占位不压缩，len 仍只到已发生且有效的位置）
    day_returns = result[0]
    assert len(day_returns) == 2
    assert round(day_returns[0], 1) == 2.9  # (10.5-10.2)/10.2*100
    assert round(day_returns[1], 1) == 5.9  # (10.8-10.2)/10.2*100


def test_t1_pure_limit_open_marks_unbuyable(monkeypatch):
    """T+1 纯一字（open==high==low）买不进：空收益+settled+unbuyable，不计战绩。"""
    def fake_kline(symbol, days=120, date_iso=None, force_refresh=False):
        return [
            {"date": "2026-07-28", "close": 10.0},
            # T+1 一字涨停：开盘=最高=最低=收盘
            {"date": "2026-07-29", "open": 11.0, "high": 11.0, "low": 11.0, "close": 11.0},
            {"date": "2026-07-30", "open": 11.5, "high": 11.8, "low": 11.2, "close": 11.6},
            {"date": "2026-07-31", "open": 11.6, "high": 12.0, "low": 11.4, "close": 11.9},
        ]

    monkeypatch.setattr(screener_api.tc, "get_kline", fake_kline)
    monkeypatch.setattr(eval_engine, "market_trade_dates_after",
                        lambda after, count: [f"2026-07-{day:02d}" for day in range(29, 29 + count)])
    monkeypatch.setattr(eval_engine, "latest_elapsed_trade_date_iso", lambda: "2026-07-31")
    result = screener_api._evaluate_pick("600000", "2026-07-28", 3)
    day_returns, day_excess, settled, entry_price, unbuyable = (
        result[0], result[4], result[8], result[9], result[10])
    assert unbuyable is True
    assert settled is True
    assert day_returns == [] and day_excess == []
    assert entry_price == 11.0


def _fake_scan_status_env(monkeypatch, latest_trade_date: str):
    """给 get_scan_status 一个内存库 + 假链状态（不碰真实 reviews.db）。"""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE screeners (id INTEGER PRIMARY KEY, name TEXT, archived INTEGER DEFAULT 0)")
    conn.execute(
        "CREATE TABLE screener_picks (id INTEGER PRIMARY KEY, screener_id INTEGER NOT NULL, pick_date TEXT)"
    )
    conn.execute("INSERT INTO screeners (id, name) VALUES (2, '板块·右侧异动')")
    conn.execute("INSERT INTO screeners (id, name) VALUES (22, '埋伏·资金吸筹')")
    conn.execute("INSERT INTO screeners (id, name) VALUES (24, '头牌·无门实验')")
    conn.execute("INSERT INTO screeners (id, name) VALUES (25, '蓄势·地量启动')")
    conn.execute("INSERT INTO screeners (id, name) VALUES (99, '未映射观察器')")
    conn.execute("INSERT INTO screener_picks (screener_id, pick_date) VALUES (2, '2026-08-28')")
    conn.execute("INSERT INTO screener_picks (screener_id, pick_date) VALUES (22, '2026-08-27')")
    conn.execute("INSERT INTO screener_picks (screener_id, pick_date) VALUES (24, '2026-08-27')")
    conn.execute("INSERT INTO screener_picks (screener_id, pick_date) VALUES (25, '2026-08-27')")
    conn.execute("INSERT INTO screener_picks (screener_id, pick_date) VALUES (99, '2026-08-27')")
    conn.commit()

    monkeypatch.setattr(screener_api, "get_conn", lambda: conn)
    monkeypatch.setattr(screener_api, "_latest_trade_date_iso", lambda: latest_trade_date)

    fake_signal = types.ModuleType("signal_screener")
    fake_signal.get_scan_status = lambda: {
        "state": "done",
        "last_runs": {
            "sector": "2026-08-28",
            "fund_accumulation": "2026-08-27",
            "v_rebound": "2026-08-27",
            "oversold_launch": "2026-08-28",
        },
    }
    fake_decision = types.ModuleType("decision_engine")
    fake_decision.get_chain_status = lambda: {
        "state": "done",
        "last_runs": {
            "offense": "2026-08-28",
            "board_strongest_open": "2026-08-28",
        },
    }
    monkeypatch.setitem(sys.modules, "signal_screener", fake_signal)
    monkeypatch.setitem(sys.modules, "decision_engine", fake_decision)
    return conn


def test_scan_status_today_uses_latest_trade_date(monkeypatch):
    """「今日」按交易日口径：周六访问时 today=周五，与 last_runs 同口径。

    此前取自然日，休息日 15 点后前端会把全部选股器误报成「今日尚无批次」。
    """
    conn = _fake_scan_status_env(monkeypatch, "2026-08-28")

    status = screener_api.get_scan_status()

    assert status["today"] == "2026-08-28"
    assert status["screeners"][0]["latest_pick_date"] == "2026-08-28"
    # last_runs 与 today 同为交易日口径，前端 scannedToday 能对上
    assert status["signal_chain"]["last_runs"]["sector"] == status["today"]
    conn.close()


def test_scan_status_today_falls_back_to_calendar_date(monkeypatch):
    """交易日历取不到时退回自然日，不 500。"""
    conn = _fake_scan_status_env(monkeypatch, "")

    status = screener_api.get_scan_status()

    assert status["today"] == datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    conn.close()


_ADD_PICKS_DB = """
CREATE TABLE screeners (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    description TEXT DEFAULT '',
    hold_days INTEGER NOT NULL DEFAULT 5,
    target_pct REAL NOT NULL DEFAULT 5.0,
    benchmark TEXT DEFAULT '000300.SH',
    color TEXT DEFAULT '',
    sort_order INTEGER DEFAULT 0,
    archived INTEGER DEFAULT 0,
    created_at TEXT DEFAULT (datetime('now','localtime')),
    updated_at TEXT DEFAULT (datetime('now','localtime'))
);
CREATE TABLE screener_picks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    screener_id INTEGER NOT NULL,
    pick_date TEXT NOT NULL,
    symbol TEXT NOT NULL,
    name TEXT DEFAULT '',
    entry_close REAL,
    entry_trade_date TEXT DEFAULT '',
    note TEXT DEFAULT '',
    sector TEXT DEFAULT '',
    risk_level TEXT DEFAULT '',
    day_returns TEXT DEFAULT '',
    max_return_pct REAL, end_return_pct REAL, next_day_return_pct REAL,
    day_excess TEXT DEFAULT '',
    max_excess_pct REAL, end_excess_pct REAL, next_day_excess_pct REAL,
    settled INTEGER DEFAULT 0,
    evaluated_at TEXT DEFAULT '',
    created_at TEXT DEFAULT (datetime('now','localtime')),
    updated_at TEXT DEFAULT (datetime('now','localtime')),
    unbuyable INTEGER DEFAULT 0,
    UNIQUE(screener_id, pick_date, symbol)
);
"""


@pytest.mark.external_data
def test_add_picks_fetches_quotes_concurrently_and_inserts_all(tmp_path, monkeypatch):
    """O5：批量录入并发拉行情（4 线程）——全部落库、entry_close 取自行情、重复代码去重。"""
    from schemas import ScreenerPickBatchCreate

    db_path = tmp_path / "addpicks.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(_ADD_PICKS_DB)
    conn.execute("INSERT INTO screeners (id, name, hold_days) VALUES (1, '测试器', 3)")
    conn.commit()
    conn.close()

    holder = {}

    def fake_get_conn():
        c = sqlite3.connect(db_path)
        c.row_factory = sqlite3.Row
        holder["conn"] = c
        return c

    quotes = {
        "600000": {"close": 10.5, "trade_date": "2026-09-01"},
        "000001": {"close": 20.2, "trade_date": "2026-09-01"},
    }
    monkeypatch.setattr(screener_api, "get_conn", fake_get_conn)
    monkeypatch.setattr(screener_api, "_latest_trade_date_iso", lambda: "2026-09-01")
    monkeypatch.setattr(screener_api, "_benchmark_by_date", lambda *a, **k: {})
    monkeypatch.setattr(screener_api, "_ensure_in_progress_evaluated", lambda *a, **k: None)
    monkeypatch.setattr(screener_api, "_annotate_redline", lambda *a, **k: None)
    monkeypatch.setattr(screener_api.tc, "get_stock_name", lambda symbol: f"股{symbol}")
    monkeypatch.setattr(screener_api.tc, "get_quote", lambda symbol, date: quotes[symbol])

    out = screener_api.add_picks(
        1, ScreenerPickBatchCreate(pick_date="2026-09-01", symbols=["600000", "600000", "000001"], note="测试"),
    )

    assert len(out) == 2  # 重复代码去重
    by_symbol = {p["symbol"]: p for p in out}
    assert by_symbol["600000"]["entry_close"] == 10.5
    assert by_symbol["000001"]["entry_close"] == 20.2
    assert by_symbol["600000"]["entry_trade_date"] == "2026-09-01"
    # 真落库（结算冻结教训：端到端验证写库，不信返回值）
    with sqlite3.connect(db_path) as check:
        rows = check.execute(
            "SELECT symbol, entry_close, note FROM screener_picks WHERE screener_id=1"
        ).fetchall()
    assert sorted(r[0] for r in rows) == ["000001", "600000"]
    assert all(r[2] == "测试" for r in rows)
    holder["conn"].close()


@pytest.mark.external_data
@pytest.mark.parametrize("stale", [False, True])
def test_add_picks_quote_failure_keeps_row_with_empty_entry(monkeypatch, tmp_path, stale):
    """单只行情拉失败不拖垮整批：该行照常入库、entry_close 为空待评估补。"""
    from schemas import ScreenerPickBatchCreate

    db_path = tmp_path / "addpicks_fail.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(_ADD_PICKS_DB)
    conn.execute("INSERT INTO screeners (id, name, hold_days) VALUES (1, '测试器', 3)")
    conn.commit()
    conn.close()

    holder = {}

    def fake_get_conn():
        c = sqlite3.connect(db_path)
        c.row_factory = sqlite3.Row
        holder["conn"] = c
        return c

    def flaky_quote(symbol, date):
        if symbol == "000001":
            if stale:
                return {"close": 10.0, "trade_date": "2026-08-31"}
            raise TimeoutError("tushare timeout")
        return {"close": 10.5, "trade_date": "2026-09-01"}

    monkeypatch.setattr(screener_api, "get_conn", fake_get_conn)
    monkeypatch.setattr(screener_api, "_latest_trade_date_iso", lambda: "2026-09-01")
    monkeypatch.setattr(screener_api, "_benchmark_by_date", lambda *a, **k: {})
    monkeypatch.setattr(screener_api, "_ensure_in_progress_evaluated", lambda *a, **k: None)
    monkeypatch.setattr(screener_api, "_annotate_redline", lambda *a, **k: None)
    monkeypatch.setattr(screener_api.tc, "get_stock_name", lambda symbol: f"股{symbol}")
    monkeypatch.setattr(screener_api.tc, "get_quote", flaky_quote)
    monkeypatch.setattr(screener_api.tc, "fetch_stock_daily_backup_bar", lambda *a: None)
    monkeypatch.setattr(
        screener_api.tc, "resolve_trade_date",
        lambda compact, force=False: compact,
    )

    out = screener_api.add_picks(
        1, ScreenerPickBatchCreate(pick_date="2026-09-01", symbols=["600000", "000001"], note=""),
    )

    assert len(out) == 2
    by_symbol = {p["symbol"]: p for p in out}
    assert by_symbol["600000"]["entry_close"] == 10.5
    assert by_symbol["000001"]["entry_close"] is None
    assert by_symbol["000001"]["entry_trade_date"] == ""
    holder["conn"].close()


def test_unevaluable_pick_skips_update_instead_of_wiping(monkeypatch):
    """P2-9（2026-09-18）：行情抓取失败的行不可评估——返回 None 被过滤、
    不产 UPDATE。此前 empty 元组被 refresh_stats 无条件落库，已结算行成批
    清空（settled 归 0、逐日收益置 null 且旧值不保留）。"""
    conn = _tracking_conn()
    conn.execute("ALTER TABLE screener_picks ADD COLUMN symbol TEXT DEFAULT ''")
    conn.execute("ALTER TABLE screener_picks ADD COLUMN pick_date TEXT DEFAULT ''")
    conn.execute("ALTER TABLE screener_picks ADD COLUMN entry_close REAL")
    conn.execute(
        """INSERT INTO screener_picks
        (id, screener_id, symbol, pick_date, entry_trade_date, day_returns, day_excess, settled)
        VALUES (1, 1, '600000', '2026-07-28', '2026-07-28', '[1.2, 0.8]', '[0.5, 0.3]', 1)"""
    )

    def boom(*args, **kwargs):
        raise RuntimeError("tushare 限流闪断")

    monkeypatch.setattr(screener_api.tc, "get_kline", boom)
    rows = conn.execute("SELECT * FROM screener_picks").fetchall()

    updates = screener_api._compute_pick_updates(
        rows, 2, "2026-09-18", {"2026-09-18": 3900.0}, force_refresh=True,
    )
    assert updates == []  # 不可评估=跳过，绝不落空收益
    assert screener_api._evaluate_pick("600000", "2026-07-28", 2, force_refresh=True) is None


def test_group_attribution_excludes_shadow_and_legacy_rows():
    """P2-10（2026-09-18）：归因明细与 _compute_stats/regime_stats 同款分轨——
    影子·/旧规·前缀票结算后不得混进行业/风险分组（分轨家族第五处漏配）。"""
    import sqlite3

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE picks (
            settled INTEGER, note TEXT DEFAULT '', unbuyable INTEGER DEFAULT 0,
            industry TEXT, end_excess_pct REAL, end_return_pct REAL)"""
    )
    conn.executemany(
        "INSERT INTO picks VALUES (?, ?, ?, ?, ?, ?)",
        [
            (1, "", 0, "白酒", 1.5, 2.0),
            (1, "", 0, "白酒", -0.5, 1.0),                      # 主口径第二只（组样本≥2）
            (1, "影子·防守日观察票", 0, "白酒", 9.9, 12.0),  # 影子票：超额再高也不入组
            (1, "旧规·T+3口径", 0, "白酒", -5.0, -4.0),        # 旧规票
            (1, "", 1, "白酒", 8.0, 9.0),                      # 一字未买
            (0, "", 0, "白酒", 1.0, 1.0),                      # 未结算
        ],
    )
    rows = conn.execute("SELECT * FROM picks").fetchall()

    out = screener_api._group_attribution(rows, "industry")

    assert len(out) == 1
    assert out[0]["count"] == 2                 # 只有主口径两只参与
    assert out[0]["win_rate_excess"] == 50.0    # 影子 9.9% 不再把胜率抬成 100


def test_scan_status_marks_zero_pick_completed_screeners_scanned_today(monkeypatch):
    """#24/#25 修复：扫描 key 今日已完成但零出票，不得被前端误报今日缺批次。"""
    conn = _fake_scan_status_env(monkeypatch, "2026-08-28")

    status = screener_api.get_scan_status()
    by_id = {row["id"]: row for row in status["screeners"]}

    assert by_id[24]["scanned_today"] is True
    assert by_id[25]["scanned_today"] is True
    assert by_id[24]["latest_pick_date"] == "2026-08-27"
    assert by_id[25]["latest_pick_date"] == "2026-08-27"
    assert by_id[22]["scanned_today"] is False
    assert by_id[99]["scanned_today"] is False
    conn.close()
