import sys
from pathlib import Path
import sqlite3

import pandas as pd
import pytest


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import hot_money
import tushare_client


@pytest.fixture(autouse=True)
def reset_capture_runtime_state():
    hot_money._capture_next_attempt.clear()
    hot_money._capture_error_counts.clear()
    hot_money._capture_last_errors.clear()
    hot_money._capture_last_attempt_at.clear()
    hot_money._capture_inflight.clear()
    yield
    hot_money._capture_next_attempt.clear()
    hot_money._capture_error_counts.clear()
    hot_money._capture_last_errors.clear()
    hot_money._capture_last_attempt_at.clear()
    hot_money._capture_inflight.clear()


def test_pending_capture_keeps_retrying_after_three_empty_results(monkeypatch):
    results = [
        {"status": "pending", "records": 0, "stocks": 0},
        {"status": "pending", "records": 0, "stocks": 0},
        {"status": "pending", "records": 0, "stocks": 0},
        {"status": "ready", "records": 8, "stocks": 2},
    ]
    calls = []
    clock = [1000.0]

    def fake_capture(compact):
        calls.append(compact)
        return results[len(calls) - 1]

    monkeypatch.setattr(hot_money, "capture_dragon_tiger_day", fake_capture)
    monkeypatch.setattr(hot_money.time, "monotonic", lambda: clock[0])

    outcomes = []
    for _ in range(4):
        outcomes.append(hot_money._capture_with_backoff("20260729"))
        clock[0] += hot_money._CAPTURE_PENDING_RETRY_SECONDS + 1

    assert calls == ["20260729"] * 4
    assert outcomes == [(False, True), (False, True), (False, True), (True, True)]


def test_force_refresh_bypasses_pending_retry_window(monkeypatch):
    results = [
        {"status": "pending", "records": 0, "stocks": 0},
        {"status": "ready", "records": 8, "stocks": 2},
    ]
    calls = []
    monkeypatch.setattr(hot_money.time, "monotonic", lambda: 1000.0)
    monkeypatch.setattr(
        hot_money,
        "capture_dragon_tiger_day",
        lambda compact: calls.append(compact) or results[len(calls) - 1],
    )

    assert hot_money._capture_with_backoff("20260729") == (False, True)
    assert hot_money._capture_with_backoff("20260729") == (False, False)
    assert hot_money._capture_with_backoff("20260729", force=True) == (True, True)
    assert calls == ["20260729", "20260729"]


def test_capture_errors_use_increasing_backoff_without_permanent_stop(monkeypatch):
    clock = [1000.0]
    calls = []

    def fail_capture(compact):
        calls.append(compact)
        raise TimeoutError("temporary source timeout")

    monkeypatch.setattr(hot_money.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(hot_money, "capture_dragon_tiger_day", fail_capture)

    expected_delays = [300, 600, 1200, 2400]
    for expected_delay in expected_delays:
        assert hot_money._capture_with_backoff("20260729") == (False, True)
        assert hot_money._capture_next_attempt["2026-07-29"] == clock[0] + expected_delay
        clock[0] += expected_delay + 1

    assert calls == ["20260729"] * 4


@pytest.mark.parametrize(
    ("inst_rows", "stock_rows"),
    [
        ([{"ts_code": "600000.SH", "exalter": "测试席位"}], []),
        ([], [{"ts_code": "600000.SH", "name": "测试股"}]),
    ],
)
def test_partial_source_result_is_pending_and_never_persisted(
    monkeypatch, inst_rows, stock_rows,
):
    monkeypatch.setattr(hot_money, "_ensure_tables", lambda: None)
    monkeypatch.setattr(
        tushare_client.pro, "top_inst", lambda **kwargs: pd.DataFrame(inst_rows),
    )
    monkeypatch.setattr(
        tushare_client.pro, "top_list", lambda **kwargs: pd.DataFrame(stock_rows),
    )
    monkeypatch.setattr(
        tushare_client, "_get_stock_daily_frame",
        lambda *_: pytest.fail("partial capture must stop before enrichment"),
    )
    monkeypatch.setattr(
        hot_money, "get_conn", lambda: pytest.fail("partial capture must not write the database"),
    )

    result = hot_money.capture_dragon_tiger_day("20260729")

    assert result == {
        "trade_date": "2026-07-29",
        "status": "pending",
        "records": len(inst_rows),
        "stocks": len(stock_rows),
    }


def test_backfill_budget_limits_actual_capture_requests(monkeypatch):
    monkeypatch.setattr(hot_money, "captured_dates", lambda: set())
    monkeypatch.setattr(
        tushare_client, "resolve_trade_date", lambda _: "20260729",
    )
    monkeypatch.setattr(
        tushare_client, "_recent_trade_dates",
        lambda *_: ["20260723", "20260724", "20260725", "20260728", "20260729"],
    )
    calls = []
    monkeypatch.setattr(
        hot_money,
        "_capture_with_backoff",
        lambda compact: calls.append(compact) or (False, True),
    )
    monkeypatch.setattr(hot_money.time, "sleep", lambda *_: None)

    assert hot_money.backfill_missing_days(batch=2) == 0
    assert calls == ["20260729", "20260728"]


def test_capture_status_distinguishes_pending_stale_and_error(monkeypatch):
    monkeypatch.setattr(
        tushare_client, "resolve_trade_date", lambda _: "20260729",
    )
    done = {"2026-07-28"}

    pending = hot_money.build_capture_status("2026-07-29", done)
    stale = hot_money.build_capture_status("2026-07-27", done)
    hot_money._capture_last_errors["2026-07-29"] = "TimeoutError"
    failed = hot_money.build_capture_status("2026-07-29", done)

    assert pending["state"] == "pending"
    assert pending["latest_captured_date"] == "2026-07-28"
    assert stale["state"] == "stale"
    assert failed["state"] == "error"


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("600000.SH", True),
        ("000001.SZ", True),
        ("300750.SZ", True),
        ("920001.BJ", True),
        ("118065.SH", False),   # 沪市可转债
        ("123128.SZ", False),   # 深市可转债
        ("510300.SH", False),   # ETF
        ("159915.SZ", False),   # ETF
    ],
)
def test_is_stock_ts_code_filters_bonds_and_funds(code, expected):
    assert hot_money._is_stock_ts_code(code) is expected


class _FakeConn:
    def __init__(self):
        self.executes = []

    def execute(self, sql, params=()):
        self.executes.append((sql, params))

    def commit(self):
        pass

    def close(self):
        pass


def test_capture_persists_stocks_only_and_skips_convertible_bonds(monkeypatch):
    inst_rows = [
        {"ts_code": "600000.SH", "exalter": "测试席位甲", "buy": 1.2e8, "sell": 0.4e8, "reason": "日振幅达15%"},
        {"ts_code": "123128.SZ", "exalter": "测试席位乙", "buy": 9e8, "sell": 1e8, "reason": "换手率达30%"},
    ]
    stock_rows = [
        {"ts_code": "600000.SH", "name": "测试股", "close": 10.0, "pct_change": 5.0, "amount": 8e8},
        {"ts_code": "118065.SH", "name": "测试转债", "close": 120.0, "pct_change": 30.0, "amount": 5e8},
    ]
    conn = _FakeConn()
    monkeypatch.setattr(hot_money, "_ensure_tables", lambda: None)
    monkeypatch.setattr(hot_money, "get_conn", lambda: conn)
    monkeypatch.setattr(
        tushare_client.pro, "top_inst", lambda **kwargs: pd.DataFrame(inst_rows),
    )
    monkeypatch.setattr(
        tushare_client.pro, "top_list", lambda **kwargs: pd.DataFrame(stock_rows),
    )
    monkeypatch.setattr(tushare_client, "_get_stock_daily_frame", lambda *_: None)
    monkeypatch.setattr(
        tushare_client,
        "_get_stock_list",
        lambda *_, **__: pd.DataFrame(
            [{"ts_code": "600000.SH", "name": "股票列表名", "industry": "银行"}]
        ),
    )

    result = hot_money.capture_dragon_tiger_day("20260819")

    assert result == {"trade_date": "2026-08-19", "status": "ready", "records": 1, "stocks": 1}
    record_inserts = [params for sql, params in conn.executes if "INTO dragon_tiger_records" in sql]
    stock_inserts = [params for sql, params in conn.executes if "INTO dragon_tiger_stocks" in sql]
    assert [params[1] for params in record_inserts] == ["600000.SH"]
    assert [params[1] for params in stock_inserts] == ["600000.SH"]
    assert record_inserts[0][2] == "测试股"


def test_ensure_tables_repairs_missing_stock_names_without_overwriting_names(monkeypatch, tmp_path):
    db_path = tmp_path / "hot-money-repair.sqlite3"

    def connect():
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr(hot_money, "get_conn", connect)
    hot_money._ensure_tables()
    conn = connect()
    conn.executemany(
        """INSERT INTO dragon_tiger_records
           (trade_date, ts_code, stock_name, industry, seat, period)
           VALUES (?, ?, ?, ?, ?, ?)""",
        [
            ("2026-10-10", "001246.SZ", "", "未分类", "空名席位", "当日榜"),
            ("2026-10-10", "301716.SZ", "301716.SZ", "未分类", "代码席位", "当日榜"),
            ("2026-10-10", "600000.SH", "浦发银行", "银行", "正名席位", "当日榜"),
        ],
    )
    conn.execute(
        """INSERT INTO dragon_tiger_stocks
           (trade_date, ts_code, name) VALUES (?, ?, ?)""",
        ("2026-10-10", "001246.SZ", "力勤资源"),
    )
    conn.execute(
        """INSERT INTO dragon_tiger_stocks
           (trade_date, ts_code, name) VALUES (?, ?, ?)""",
        ("2026-10-10", "301716.SZ", "鸿富诚"),
    )
    conn.commit()
    hot_money._ensure_tables()

    names = {
        row["ts_code"]: row["stock_name"]
        for row in conn.execute(
            "SELECT ts_code, stock_name FROM dragon_tiger_records ORDER BY ts_code"
        )
    }
    assert names == {
        "001246.SZ": "力勤资源",
        "301716.SZ": "鸿富诚",
        "600000.SH": "浦发银行",
    }
    conn.close()


@pytest.mark.parametrize(
    ("seat", "expected_key"),
    [
        ("开源证券股份有限公司西安太华路证券营业部", "taihuanlu"),
        ("国泰海通证券股份有限公司北京知春路证券营业部", "zhichunlu"),
        ("联储证券股份有限公司陕西分公司", "fang-xinxia"),
        ("兴业证券股份有限公司陕西分公司", "fang-xinxia"),
        ("国泰海通证券股份有限公司成都北一环路证券营业部", "chengdu-xi"),
        ("东方财富证券股份有限公司山南香曲东路证券营业部", "lasa-tuan"),
        ("东方财富证券股份有限公司昌都两江大道证券营业部", "lasa-tuan"),
        # 2026-08 复核移出名单：空榜（章建平/呼家楼/小鳄鱼）、负超额（温州帮移入反面观察）、
        # T+1三段反复对比差生（国信浙江互联网/赵老哥移入反面观察/欢乐海岸）
        # 注：炒新一族、温州帮、赵老哥已转入反面观察档位（见下方反面用例）
        ("华泰证券股份有限公司上海武定路证券营业部", "chao-xin-yizu"),
        ("财通证券股份有限公司杭州上塘路证券营业部", None),
        ("华泰证券股份有限公司北京呼家楼证券营业部", None),
        ("财信证券股份有限公司温州车站大道证券营业部", "wenzhou-help"),
        ("东方证券股份有限公司上海浦东新区源深路证券营业部", None),
        ("国信证券股份有限公司浙江互联网分公司", None),
        ("中国银河证券股份有限公司绍兴鲁迅中路证券营业部", "zhao-laoge"),
        ("中信证券股份有限公司深圳滨海大道证券营业部", None),
        # 反面观察档位：砸盘/割肉型反指席位（净买即风险信号）
        ("华泰证券股份有限公司深圳益田路荣超商务中心证券营业部", "rongchao"),
        ("平安证券股份有限公司深圳深南东路罗湖商务中心证券营业部", "luohu"),
        ("中国银河证券股份有限公司北京中关村大街证券营业部", "zhongguancun"),
        ("中信证券股份有限公司浙江分公司", "citic-zhejiang"),
        ("国信证券股份有限公司深圳互联网分公司", "guosen-shenzhen-net"),
    ],
)
def test_seat_roster_matches_current_seats(seat, expected_key):
    config = hot_money.match_seat_config(seat)
    assert (config["key"] if config else None) == expected_key


def test_watchlist_flags_villain_seat_net_buy_as_avoid():
    """反面观察席位净买≥0.3亿 → avoid 档；不足门槛不触发。"""
    def record(seat, code, net_yi):
        return {
            "trade_date": "2026-08-20", "ts_code": code,
            "stock_name": code, "industry": "半导体", "seat": seat,
            "period": "当日榜", "net_yi": net_yi, "pct_chg": 5.0,
        }

    today_records = [
        record("华泰证券股份有限公司深圳益田路荣超商务中心证券营业部", "600001.SH", 0.45),
        record("华泰证券股份有限公司深圳益田路荣超商务中心证券营业部", "600002.SH", 0.15),
    ]
    watchlist = hot_money.build_watchlist_core(today_records, profiles={})

    by_code = {item["ts_code"]: item for item in watchlist}
    assert by_code["600001.SH"]["kind"] == "avoid"
    assert by_code["600001.SH"]["villain_net_yi"] == 0.45
    assert any("砸盘型席位" in reason and "荣超商务中心" in reason
               for reason in by_code["600001.SH"]["reasons"])
    assert "600002.SH" not in by_code  # 0.15亿不足0.3亿门槛


def test_unknown_stock_alerts_group_by_stock_and_exclude_public_channels(monkeypatch):
    monkeypatch.setattr(
        hot_money,
        "_camp_of_industry",
        lambda industry: ("technology", "科技") if industry == "半导体" else (None, None),
    )

    def record(code, name, seat, net_yi, industry="半导体"):
        return {
            "trade_date": "2026-07-30",
            "ts_code": code,
            "stock_name": name,
            "industry": industry,
            "seat": seat,
            "period": "当日榜",
            "net_yi": net_yi,
            "pct_chg": 4.2,
        }

    alerts = hot_money.build_unknown_stock_alerts(
        [
            record("001001.SZ", "测试科技", "测试席位甲", 0.35),
            record("001001.SZ", "测试科技", "测试席位乙", 0.25),
            record("001001.SZ", "测试科技", "沪股通专用", 5.0),
            record("001001.SZ", "测试科技", "机构专用", 4.0),
            record("001002.SZ", "测试分歧", "测试席位丙", 0.7, "其他"),
            record("001002.SZ", "测试分歧", "测试席位丁", -0.6, "其他"),
        ],
        unknown_history={
            "测试席位甲": {"active_days": 3},
            "测试席位乙": {"active_days": 1},
            "测试席位丙": {"active_days": 1},
            "测试席位丁": {"active_days": 1},
        },
        candidates=[{
            "seat": "测试席位甲",
            "avg_t1_excess_pct": 1.8,
            "sample_count": 22,
        }],
        mainline={
            "available": True,
            "leader_camps": ["technology"],
            "confirmed_camps": ["technology"],
            "laggard_camps": [],
        },
    )

    assert [item["ts_code"] for item in alerts] == ["001002.SZ", "001001.SZ"]
    technology = alerts[1]
    assert technology["buy_net_yi"] == 0.6
    assert technology["sell_net_yi"] == 0
    assert technology["net_yi"] == 0.6
    assert technology["seat_count"] == 2
    # resonance 要求命中判词共振确认阵营（confirmed_camps），仅 leader_camps 是 leader
    assert technology["mainline_state"] == "resonance"
    assert technology["verdict"] == "focus"
    assert technology["verdict_label"] == "关注"
    assert [seat["activity_state"] for seat in technology["seats"]] == ["candidate", "new"]
    assert all("沪股通" not in seat["seat"] for seat in technology["seats"])

    divergence = alerts[0]
    assert divergence["buy_net_yi"] == 0.7
    assert divergence["sell_net_yi"] == 0.6
    assert divergence["direction"] == "mixed"
    assert divergence["verdict"] == "divergence"


def test_mainline_state_splits_confirmed_and_leader(monkeypatch):
    """仅命中当日快照净额前三阵营时是 leader（宽口径），不算 resonance。"""
    monkeypatch.setattr(
        hot_money,
        "_camp_of_industry",
        lambda industry: ("technology", "科技") if industry == "半导体" else (None, None),
    )

    def record(code, name, seat, net_yi, industry="半导体"):
        return {
            "trade_date": "2026-07-30",
            "ts_code": code,
            "stock_name": name,
            "industry": industry,
            "seat": seat,
            "period": "当日榜",
            "net_yi": net_yi,
            "pct_chg": 4.2,
        }

    alerts = hot_money.build_unknown_stock_alerts(
        [record("001001.SZ", "测试科技", "测试席位甲", 0.5)],
        unknown_history={"测试席位甲": {"active_days": 3}},
        candidates=[],
        mainline={
            "available": True,
            "leader_camps": ["technology"],
            "confirmed_camps": [],
            "laggard_camps": [],
        },
    )

    assert len(alerts) == 1
    assert alerts[0]["mainline_state"] == "leader"
    assert alerts[0]["verdict"] == "observe"
