"""逐股资金每日归档 + 龙头相对强度（11-04-stock-fund-archive-leader-strength）。

全离线：东财成分/资金、Tushare moneyflow/指数、交易日历闸门全部 mock；DB 用临时文件。
"""
import sqlite3
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import db  # noqa: E402
import emhttp  # noqa: E402
import linkage_fund_radar  # noqa: E402
import market_sources as ms  # noqa: E402
import screener_base  # noqa: E402
import sector_history  # noqa: E402
import sector_linkage  # noqa: E402
import signal_screener  # noqa: E402
import stock_daily_archive  # noqa: E402
import stock_fund_archive as sfa  # noqa: E402
import tushare_client as tc  # noqa: E402

TD = "2026-11-04"
TDC = "20261104"


@pytest.fixture(autouse=True)
def _clean_breaker():
    """东财 clist 熔断与重试轮数是进程级全局：每测清零，且板间节流置 0 不拖慢测试。"""
    ms._clist_cooldown_until = 0.0
    ms._clist_cooldown_streak = 0
    sfa._constituent_retry_rounds.clear()
    with patch.object(sfa, "_BOARD_PAUSE_SECONDS", 0.0):
        yield
    ms._clist_cooldown_until = 0.0
    ms._clist_cooldown_streak = 0
    sfa._constituent_retry_rounds.clear()


@pytest.fixture()
def temp_db():
    with tempfile.TemporaryDirectory() as tmp:
        path = str(Path(tmp) / "sfa.db")
        with patch.object(db, "DB_PATH", path):
            yield path


def _member(symbol, amount_yi, pct=1.0, name=None):
    ts = f"{symbol}.SH" if symbol.startswith("6") else f"{symbol}.SZ"
    return {"symbol": symbol, "ts_code": ts, "name": name or symbol, "pct_chg": pct, "amount_yi": amount_yi}


def _snapshot(*boards):
    return {"trade_date": TD, "status": "ready", "items": [
        {"sector": name, "board_code": code, "board_kind": "industry", "pct_chg": 2.0}
        for code, name in boards
    ]}


def _rows(path, sql, params=()):
    with sqlite3.connect(path) as conn:
        return conn.execute(sql, params).fetchall()


# ---------------- 存储 ----------------

def test_write_read_roundtrip_and_idempotent(temp_db):
    stocks = [dict(_member("600001", 5.0), fund_net_yi=1.2), dict(_member("000002", 3.0), fund_net_yi=-0.4)]
    for _ in range(2):
        sfa.write_board(TD, "BK1", sector="半导体", status="ok", fund_source="eastmoney",
                        constituents_total=2, stocks=stocks, as_of=f"{TD}T17:30:00+08:00")
    got = sfa.get_archived_board_stocks("BK1", TD)
    assert got["found"] is True and got["source"] == "archive"
    assert got["fund_source"] == "eastmoney" and got["fund_coverage"] == 2
    assert {s["symbol"] for s in got["stocks"]} == {"600001", "000002"}
    assert _rows(temp_db, "select count(*) from stock_fund_archive")[0][0] == 2


def test_missing_board_reads_none(temp_db):
    sfa.write_board(TD, "BK1", sector="半导体", status="missing", reason="constituents_unavailable",
                    as_of=f"{TD}T17:30:00+08:00")
    assert sfa.get_archived_board_stocks("BK1", TD) is None
    assert sfa.get_archived_board_stocks("BK9", TD) is None


# ---------------- 归档器 ----------------

def _run(temp_db, *, snapshot, members, fund_maps, moneyflow=None, newer=False):
    def fetch_members(code):
        value = members[code]
        if isinstance(value, Exception):
            raise value
        return value, len(value)

    def fund_map(code):
        value = fund_maps[code]
        if isinstance(value, Exception):
            raise value
        return value

    flow_calls = []

    def flows(td):
        flow_calls.append(td)
        return moneyflow or {}

    with patch.object(linkage_fund_radar, "_newer_session_exists", return_value=newer), \
         patch.object(linkage_fund_radar, "_load_snapshot", return_value=snapshot), \
         patch.object(sfa, "_fetch_board_members", side_effect=fetch_members), \
         patch.object(sector_linkage, "_board_fund_flow_map", side_effect=fund_map), \
         patch.object(tc, "get_moneyflow_by_date", side_effect=flows):
        result = sfa.archive_stock_fund_daily(TDC)
    return result, flow_calls


def test_refuses_when_newer_session_started(temp_db):
    with pytest.raises(screener_base.ScanDataUnavailable):
        _run(temp_db, snapshot=_snapshot(("BK1", "半导体")), members={}, fund_maps={}, newer=True)
    assert sfa.get_archived_board_stocks("BK1", TD) is None


def test_refuses_without_close_snapshot(temp_db):
    with pytest.raises(screener_base.ScanDataUnavailable):
        _run(temp_db, snapshot=None, members={}, fund_maps={})


def test_eastmoney_primary_skips_stat_boards(temp_db):
    snap = _snapshot(("BK1", "半导体"), ("BK2", "基金减仓"))
    result, flow_calls = _run(
        temp_db, snapshot=snap,
        members={"BK1": [_member("600001", 5.0), _member("000002", 3.0)]},
        fund_maps={"BK1": {"600001": 1.5}},
    )
    assert result["added"] == 1 and result["total"] == 1
    got = sfa.get_archived_board_stocks("BK1", TD)
    assert got["fund_source"] == "eastmoney"
    by = {s["symbol"]: s for s in got["stocks"]}
    assert by["600001"]["fund_net_yi"] == 1.5
    assert by["000002"]["fund_net_yi"] is None  # 部分覆盖不混口径
    assert flow_calls == []


def test_whole_board_tushare_fallback(temp_db):
    result, _ = _run(
        temp_db, snapshot=_snapshot(("BK1", "半导体")),
        members={"BK1": [_member("600001", 5.0), _member("000002", 3.0)]},
        fund_maps={"BK1": RuntimeError("eastmoney down")},
        moneyflow={"600001": {"main": 12000.0}, "000002": {"main": -3000.0}},
    )
    assert result["added"] == 1
    got = sfa.get_archived_board_stocks("BK1", TD)
    assert got["fund_source"] == "tushare"
    by = {s["symbol"]: s["fund_net_yi"] for s in got["stocks"]}
    assert by == {"600001": 1.2, "000002": -0.3}  # 万 → 亿


def test_zero_coverage_eastmoney_also_falls_back(temp_db):
    _run(
        temp_db, snapshot=_snapshot(("BK1", "半导体")),
        members={"BK1": [_member("600001", 5.0)]},
        fund_maps={"BK1": {"999999": 1.0}},
        moneyflow={"600001": {"main": 10000.0}},
    )
    assert sfa.get_archived_board_stocks("BK1", TD)["fund_source"] == "tushare"


def test_tushare_not_ready_marks_missing_and_retries(temp_db):
    with pytest.raises(screener_base.ScanDataUnavailable):
        _run(
            temp_db, snapshot=_snapshot(("BK1", "半导体"), ("BK2", "机器人")),
            members={"BK1": [_member("600001", 5.0)], "BK2": [_member("000002", 3.0)]},
            fund_maps={"BK1": RuntimeError("down"), "BK2": {"000002": 0.8}},
            moneyflow={},
        )
    assert sfa.get_archived_board_stocks("BK1", TD) is None
    assert sfa.get_archived_board_stocks("BK2", TD)["fund_source"] == "eastmoney"
    head = _rows(temp_db, "select status, reason from stock_fund_archive_boards where board_code='BK1'")
    assert head == [("missing", "tushare_not_ready")]
    # 重跑补齐（已 ok 板不重抓）
    result, _ = _run(
        temp_db, snapshot=_snapshot(("BK1", "半导体"), ("BK2", "机器人")),
        members={"BK1": [_member("600001", 5.0)], "BK2": RuntimeError("must not refetch ok board")},
        fund_maps={"BK1": RuntimeError("down")},
        moneyflow={"600001": {"main": 10000.0}},
    )
    assert result["added"] == 2
    assert sfa.get_archived_board_stocks("BK1", TD)["fund_source"] == "tushare"


def test_single_board_constituent_failure_does_not_block_and_retries(temp_db):
    """成分请求异常（限流瞬断）不挡其他板落档，但必须下轮重试补齐——
    2026-11 前异常板记 missing 后永不重抓，一次限流即永久缺档。"""
    with pytest.raises(screener_base.ScanDataUnavailable, match="retry needed"):
        _run(
            temp_db, snapshot=_snapshot(("BK1", "半导体"), ("BK2", "机器人")),
            members={"BK1": RuntimeError("timeout"), "BK2": [_member("000002", 3.0)]},
            fund_maps={"BK2": {"000002": 0.8}},
        )
    assert sfa.get_archived_board_stocks("BK2", TD)["fund_source"] == "eastmoney"
    head = _rows(temp_db, "select status, reason from stock_fund_archive_boards where board_code='BK1'")
    assert head == [("missing", "constituents_unavailable")]
    result, _ = _run(
        temp_db, snapshot=_snapshot(("BK1", "半导体"), ("BK2", "机器人")),
        members={"BK1": [_member("600001", 5.0)], "BK2": RuntimeError("must not refetch ok board")},
        fund_maps={"BK1": {"600001": 1.2}},
    )
    assert result["added"] == 2
    assert result["missing"] == []


def test_empty_constituents_is_terminal_not_retried(temp_db):
    """成分请求成功但无成分（板块不服务/已撤）是确定性结果：记 missing 不重试。"""
    result, _ = _run(
        temp_db, snapshot=_snapshot(("BK1", "半导体"), ("BK2", "机器人")),
        members={"BK1": [], "BK2": [_member("000002", 3.0)]},
        fund_maps={"BK2": {"000002": 0.8}},
    )
    assert result["added"] == 1
    assert result["missing"] == [{"board_code": "BK1", "reason": "constituents_unavailable"}]


def test_clist_cooldown_defers_archive_without_requests(temp_db):
    """东财 clist 熔断冷却期内：一个请求都不发，走调度器 deferred_until 契约
    （info 级延后，不抛异常刷 screener_scan_failed 堆栈）。"""
    ms._clist_cooldown_until = ms.time.monotonic() + 120
    ms._clist_cooldown_streak = 1
    result, _ = _run(
        temp_db, snapshot=_snapshot(("BK1", "半导体")),
        members={"BK1": AssertionError("no request during cooldown")},
        fund_maps={},
    )
    assert result["deferred_until"] and result["reason"] == "eastmoney_clist_cooldown"
    assert _rows(temp_db, "select count(*) from stock_fund_archive_boards")[0][0] == 0


def test_constituent_retry_gives_up_after_max_rounds(temp_db):
    """少数板持续异常（不够连续熔断）时重试轮数封顶：到顶返回结果带 missing，
    不再每个调度 tick 重打一整夜。"""
    snap = _snapshot(("BK1", "半导体"), ("BK2", "机器人"))
    members = {"BK1": RuntimeError("timeout"), "BK2": [_member("000002", 3.0)]}
    sfa._constituent_retry_rounds.clear()
    for _ in range(sfa.MAX_CONSTITUENT_RETRY_ROUNDS - 1):
        with pytest.raises(screener_base.ScanDataUnavailable, match="retry needed"):
            _run(temp_db, snapshot=snap, members=members, fund_maps={"BK2": {"000002": 0.8}})
    result, _ = _run(temp_db, snapshot=snap, members=members, fund_maps={"BK2": {"000002": 0.8}})
    assert result["added"] == 1
    assert result["missing"] == [{"board_code": "BK1", "reason": "constituents_unavailable"}]
    sfa._constituent_retry_rounds.clear()


def test_breaker_tripped_mid_run_stops_requests(temp_db):
    """归档进行中被其他链（market_sources）触发熔断：剩余板不再请求，记 source_cooldown。"""
    calls = []

    def fetch(code):
        calls.append(code)
        return [_member("600001", 5.0)], 1

    def fund_map(code):
        ms.clist_trip("other chain")  # 模拟并发链在本板成分请求之后熔断
        return {"600001": 1.0}

    with patch.object(sfa, "_fetch_board_members", side_effect=fetch), \
         patch.object(sector_linkage, "_board_fund_flow_map", side_effect=fund_map), \
         patch.object(linkage_fund_radar, "_newer_session_exists", return_value=False), \
         patch.object(linkage_fund_radar, "_load_snapshot",
                      return_value=_snapshot(("BK1", "甲"), ("BK2", "乙"), ("BK3", "丙"))), \
         pytest.raises(screener_base.ScanDataUnavailable):
        sfa.archive_stock_fund_daily(TDC)
    assert calls == ["BK1"]
    assert _rows(temp_db, "select reason from stock_fund_archive_boards where board_code='BK2'") == [
        ("source_cooldown",)]


def test_consecutive_constituent_failures_trip_shared_breaker(temp_db):
    """连续 5 板成分异常＝源级拒连：触发共享熔断并停手，剩余板不再请求。"""
    calls = []
    boards = [(f"BK{i}", f"板{i}") for i in range(8)]

    def boom(code):
        calls.append(code)
        raise ConnectionError("Remote end closed connection without response")

    with patch.object(sfa, "_fetch_board_members", side_effect=boom), \
         patch.object(linkage_fund_radar, "_newer_session_exists", return_value=False), \
         patch.object(linkage_fund_radar, "_load_snapshot", return_value=_snapshot(*boards)), \
         pytest.raises(screener_base.ScanDataUnavailable):
        sfa.archive_stock_fund_daily(TDC)
    assert len(calls) == sfa.ARCHIVE_TRIP_FAILS
    assert ms.clist_blocked() and ms._clist_cooldown_streak == 1


def test_probe_after_cooldown_trips_on_first_failure(temp_db):
    """冷却刚到期（探测态）：首板失败即再熔断，不连打 5 板。"""
    ms._clist_cooldown_streak = 1
    calls = []

    def boom(code):
        calls.append(code)
        raise ConnectionError("down")

    with patch.object(sfa, "_fetch_board_members", side_effect=boom), \
         patch.object(linkage_fund_radar, "_newer_session_exists", return_value=False), \
         patch.object(linkage_fund_radar, "_load_snapshot",
                      return_value=_snapshot(("BK1", "甲"), ("BK2", "乙"))), \
         pytest.raises(screener_base.ScanDataUnavailable):
        sfa.archive_stock_fund_daily(TDC)
    assert calls == ["BK1"]
    assert ms._clist_cooldown_streak == 2


def test_constituent_success_resets_breaker(temp_db):
    ms._clist_cooldown_streak = 1
    _run(temp_db, snapshot=_snapshot(("BK1", "半导体")),
         members={"BK1": [_member("600001", 5.0)]}, fund_maps={"BK1": {"600001": 1.0}})
    assert ms._clist_cooldown_streak == 0


def test_eastmoney_clist_goes_through_emhttp_direct_hosts():
    """成分请求必须走 emhttp（直连+全 UA）并按 push2delay 优先做多主机回退。"""
    captured = {}

    def fake_first_ok(urls, **kwargs):
        captured["urls"] = urls
        captured.update(kwargs)
        return {"rc": 0, "data": {"total": 0, "diff": []}}

    with patch.object(emhttp, "get_json_first_ok", side_effect=fake_first_ok):
        sfa._eastmoney_clist({"pn": 1, "fs": "b:BK1"})
    assert captured["urls"][0].startswith("https://push2delay.eastmoney.com/")
    assert len(captured["urls"]) >= 2
    assert captured["params"] == {"pn": 1, "fs": "b:BK1"}


def test_board_fund_flow_map_respects_cooldown_and_uses_emhttp():
    """f62 资金榜同属 push2 clist：冷却期不发请求直接抛（调用方转 Tushare），
    常态走 emhttp 多主机直连，成功即复位熔断。"""
    ms._clist_cooldown_until = float("inf")
    with patch.object(emhttp, "get_json_first_ok", side_effect=AssertionError("no request")), \
         pytest.raises(RuntimeError, match="cooldown"):
        sector_linkage._board_fund_flow_map("BK1")

    ms._clist_cooldown_until = 0.0
    ms._clist_cooldown_streak = 1
    captured = {}

    def fake_first_ok(urls, **kwargs):
        captured["urls"] = urls
        captured["params"] = kwargs.get("params")
        return {"rc": 0, "data": {"total": 1, "diff": [{"f12": "600001", "f62": 1.5e8}]}}

    with patch.object(emhttp, "get_json_first_ok", side_effect=fake_first_ok):
        out = sector_linkage._board_fund_flow_map("BK1")
    assert out == {"600001": 1.5}
    assert captured["urls"][0].startswith("https://push2delay.eastmoney.com/")
    assert captured["params"]["fs"] == "b:BK1" and captured["params"]["fid"] == "f62"
    assert ms._clist_cooldown_streak == 0


def test_all_boards_failed_raises(temp_db):
    with pytest.raises(screener_base.ScanDataUnavailable):
        _run(temp_db, snapshot=_snapshot(("BK1", "半导体")),
             members={"BK1": RuntimeError("timeout")}, fund_maps={})


def test_fetch_board_members_sorts_by_amount_and_drops_bj():
    page = {"data": {"total": 3, "diff": [
        {"f12": "600001", "f13": 1, "f14": "甲", "f3": 2.5, "f6": 5e8},
        {"f12": "830001", "f13": 0, "f14": "北", "f3": 9.0, "f6": 9e8},
        {"f12": "000002", "f13": 0, "f14": "乙", "f3": -1.0, "f6": 3e8},
    ]}}
    captured = []

    def fake_get(params):
        captured.append(params)
        return page

    with patch.object(sfa, "_eastmoney_clist", side_effect=fake_get):
        members, total = sfa._fetch_board_members("BK1")
    assert captured[0]["fid"] == "f6"
    assert [m["symbol"] for m in members] == ["600001", "000002"]
    assert members[0]["amount_yi"] == 5.0 and members[0]["ts_code"] == "600001.SH"
    assert total == 3


# ---------------- 调度 ----------------

def test_scheduler_slot_1730():
    schedule = signal_screener._get_scan_schedule()
    by_key = {key: (fn, start) for key, _label, fn, start, _idx in schedule}
    fn, start = by_key["stock_fund_archive"]
    assert fn is sfa.archive_stock_fund_daily
    assert start == 17 * 60 + 30


# ---------------- 回放读档接入个股层 ----------------

def _replay_call(archived, *, latest="2026-11-05"):
    snapshot = {"trade_date": TD, "items": []}
    sector_row = {"sector_code": "BK1", "sector_name": "半导体", "sector_state": "扩散",
                  "total_score": 70.0, "confidence": 0.9}
    with patch.object(linkage_fund_radar, "_latest_ready_trade_date", return_value=latest), \
         patch.object(linkage_fund_radar, "_newer_session_exists", return_value=True), \
         patch.object(linkage_fund_radar, "_load_snapshot", return_value=snapshot), \
         patch.object(linkage_fund_radar, "_sector_rows", return_value=([sector_row], [])), \
         patch.object(sfa, "get_archived_board_stocks", return_value=archived), \
         patch.object(sector_linkage, "sector_drilldown_stocks",
                      side_effect=AssertionError("replay must not hit live drilldown")), \
         patch.object(tc, "get_market_limit_pool", return_value={"stocks": [{"symbol": "600001"}]}) as pool:
        result = linkage_fund_radar.get_linkage_fund_radar_stocks("BK1", TD)
    return result, pool


def test_replay_with_archive_is_available():
    archived = {
        "found": True, "source": "archive", "fund_source": "tushare", "trade_date": TD,
        "as_of": f"{TD}T17:30:00+08:00", "total": 5, "fund_coverage": 5,
        "stocks": [dict(_member(f"60000{i}", 5.0 - i, pct=1.0 + i), fund_net_yi=0.5 - i * 0.1) for i in range(1, 6)],
    }
    result, pool = _replay_call(archived)
    assert result["available"] is True
    assert result["data_scope"] == "replay"
    assert result["source_time"]["stock_fund"] == f"{TD}T17:30:00+08:00"
    assert pool.call_args.kwargs["date_iso"] == TD
    codes = {w["code"] for w in result["risk_warnings"]}
    assert "SOURCE_DEGRADED" in codes  # tushare 口径披露
    assert not any("降级至 archive" in w["message"] for w in result["risk_warnings"])
    assert len(result["stocks"]) == 5


def test_replay_without_archive_stays_missing():
    result, _ = _replay_call(None)
    assert result["available"] is False
    assert [w["code"] for w in result["risk_warnings"]] == ["SECTOR_OK_STOCK_MISSING"]


# ---------------- 龙头相对强度 ----------------

def _seed_leader_data(path):
    stocks = [
        dict(_member("600001", 9.0, pct=4.0), fund_net_yi=1.0),
        dict(_member("600002", 8.0, pct=None), fund_net_yi=None),   # 停牌：弃计不补位
        dict(_member("600003", 7.0, pct=1.0), fund_net_yi=0.2),
        dict(_member("600004", 6.0, pct=9.0), fund_net_yi=0.1),     # 第 4 名不顶上
    ]
    sfa.write_board(TD, "BK1", sector="半导体", status="ok", fund_source="eastmoney",
                    constituents_total=4, stocks=stocks, as_of=f"{TD}T17:30:00+08:00")
    dates = ["20261028", "20261029", "20261030", "20261102", "20261103", "20261104"]
    with sqlite3.connect(path) as conn:
        stock_daily_archive._ensure_table(conn)
        for ts, base, last in (("600001.SH", 10.0, 12.0), ("600003.SH", 20.0, 21.0)):
            for d in dates:
                close = last if d == dates[-1] else base
                conn.execute("insert into stock_daily_archive values (?,?,?,?,?,?)", (d, ts, close, close, close, 1.0))
    return dates


def _close_snaps(pcts_by_date):
    return [{"trade_date": d, "status": "ready", "items": [{"board_code": "BK1", "pct_chg": p}]}
            for d, p in pcts_by_date]


def test_leader_relative_strength(temp_db):
    _seed_leader_data(temp_db)
    snaps = _close_snaps([("2026-10-29", 1.0), ("2026-10-30", 1.0), ("2026-11-02", 1.0),
                          ("2026-11-03", 1.0), ("2026-11-04", 2.0)])
    index_rows = [{"date": "2026-10-28", "close": 100.0}, {"date": "2026-11-03", "close": 100.0},
                  {"date": "2026-11-04", "close": 101.0}]
    with patch.object(sector_history, "list_sector_close_snapshots", return_value=snaps), \
         patch.object(tc, "get_index_daily", return_value=index_rows):
        out = sfa.leader_relative_strength("BK1", TD)
    leaders = {row["symbol"]: row for row in out["leaders"]}
    assert set(leaders) == {"600001", "600003"}
    assert out["leader_count"] == 2 and "600002" in out["note"]
    lead = leaders["600001"]
    assert lead["ret_1d"] == 4.0 and lead["excess_board_1d"] == 2.0 and lead["excess_hs300_1d"] == 3.0
    assert lead["ret_5d"] == pytest.approx(20.0)
    board_5d = (1.01 ** 4 * 1.02 - 1) * 100
    assert lead["excess_board_5d"] == pytest.approx(20.0 - board_5d, abs=1e-3)  # 输出保留 4 位
    assert lead["excess_hs300_5d"] == pytest.approx(19.0)


def test_leader_strength_missing_inputs_are_none_not_neighbor(temp_db):
    _seed_leader_data(temp_db)
    snaps = _close_snaps([("2026-11-03", 1.0), ("2026-11-04", 2.0)])  # 板块 5 日缺档
    index_rows = [{"date": "2026-11-03", "close": 100.0}]                 # 沪深300 缺当日
    with patch.object(sector_history, "list_sector_close_snapshots", return_value=snaps), \
         patch.object(tc, "get_index_daily", return_value=index_rows):
        out = sfa.leader_relative_strength("BK1", TD)
    lead = {row["symbol"]: row for row in out["leaders"]}["600001"]
    assert lead["excess_board_5d"] is None
    assert lead["excess_hs300_1d"] is None and lead["excess_hs300_5d"] is None
    assert lead["excess_board_1d"] == 2.0
