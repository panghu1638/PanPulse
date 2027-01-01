"""ETF 份额复盘 P1（11-05-etf-share-review-p1）。

全离线：Tushare fund_share / fund_daily / trade_cal / fund_basic 全部 mock；DB 用临时文件。
"""
import sqlite3
import asyncio
import tempfile
from pathlib import Path
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

import db
import etf_share_review as esr
import screener_base
import signal_screener

CAL = ["20261029", "20261030", "20261102", "20261103", "20261104", "20261105"]


@pytest.fixture()
def temp_db():
    with tempfile.TemporaryDirectory() as tmp:
        path = str(Path(tmp) / "esr.db")
        with patch.object(db, "DB_PATH", path):
            yield path


def _rows(path, sql, params=()):
    with sqlite3.connect(path) as conn:
        return conn.execute(sql, params).fetchall()


def _share_frame(n=600, td="20261105", share=1000.0):
    codes = [f"{510000 + i}.SH" for i in range(n)]
    return pd.DataFrame({"ts_code": codes, "trade_date": td, "fd_share": share})


def _daily_frame(codes, close=2.0, amount=1000.0):
    return pd.DataFrame({"ts_code": codes, "close": close, "amount": amount})


# ---------------- 归档 ----------------

def test_archive_day_writes_rows_and_ready_flag(temp_db):
    share = _share_frame()
    with patch.object(esr, "_fetch_share", return_value=share), \
         patch.object(esr, "_fetch_daily", return_value=_daily_frame(share.ts_code)):
        result = esr.archive_day("20261105")
    assert result["rows"] == 600
    assert _rows(temp_db, "SELECT status, rows FROM etf_share_days WHERE trade_date='20261105'") == [("ready", 600)]
    assert _rows(temp_db, "SELECT COUNT(*) FROM etf_share_daily WHERE trade_date='20261105'") == [(600,)]
    # 幂等：重跑不重复
    with patch.object(esr, "_fetch_share", return_value=share), \
         patch.object(esr, "_fetch_daily", return_value=_daily_frame(share.ts_code)):
        esr.archive_day("20261105")
    assert _rows(temp_db, "SELECT COUNT(*) FROM etf_share_daily") == [(600,)]


@pytest.mark.parametrize("share,daily_ok", [
    ("short", True),      # 半截档：行数 < MIN_DAY_ROWS
    ("raise", True),      # 取数异常
    ("full", False),      # 行情帧空（缺收盘价）
])
def test_archive_day_fail_closed(temp_db, share, daily_ok):
    frame = _share_frame(n=10 if share == "short" else 600)
    share_mock = {"side_effect": RuntimeError("boom")} if share == "raise" else {"return_value": frame}
    daily = _daily_frame(frame.ts_code) if daily_ok else pd.DataFrame(columns=["ts_code", "close", "amount"])
    with patch.object(esr, "_fetch_share", **share_mock), \
         patch.object(esr, "_fetch_daily", return_value=daily), \
         pytest.raises(screener_base.ScanDataUnavailable):
        esr.archive_day("20261105")
    assert _rows(temp_db, "SELECT COUNT(*) FROM etf_share_daily") == [(0,)]
    assert _rows(temp_db, "SELECT status FROM etf_share_days WHERE trade_date='20261105'") == [("failed",)]


def test_sync_archives_today_then_backfills_gaps(temp_db):
    archived = []

    def fake_archive(td, conn=None):
        archived.append(td)
        with db.get_conn() as c:
            esr.ensure_tables(c)
            esr._mark_day(c, td, "ready", 600, None)
        return {"trade_date": td, "rows": 600}

    with patch.object(esr, "_trade_days", return_value=CAL), \
         patch.object(esr, "archive_day", side_effect=fake_archive), \
         patch.object(esr.time, "sleep"):
        result = esr.sync_etf_share_today("20261105")
    assert result["date"] == "2026-11-05"
    assert archived[0] == "20261105"
    assert sorted(archived) == CAL
    assert result["missing"] == 0


def test_sync_raises_when_today_unavailable(temp_db):
    with patch.object(esr, "_trade_days", return_value=CAL), \
         patch.object(esr, "archive_day", side_effect=screener_base.ScanDataUnavailable("x")), \
         pytest.raises(screener_base.ScanDataUnavailable):
        esr.sync_etf_share_today("20261105")


def test_sync_backfills_gaps_even_when_today_unavailable(temp_db):
    """2026-11-10 线上事故：fund_share 晚间/T+1 才发布，当日归档必抛错，
    旧实现直接中断 → 前一交易日缺口永远补不上。当日失败仍须补历史缺口，最后再抛错让链重试。"""
    with db.get_conn() as c:
        esr.ensure_tables(c)
        for td in CAL[:-2]:
            esr._mark_day(c, td, "ready", 600, None)
    attempted = []

    def fake_archive(td, conn=None):
        attempted.append(td)
        if td == "20261105":
            raise screener_base.ScanDataUnavailable("today not published")
        with db.get_conn() as c:
            esr._mark_day(c, td, "ready", 600, None)
        return {"trade_date": td, "rows": 600}

    with patch.object(esr, "_trade_days", return_value=CAL), \
         patch.object(esr, "archive_day", side_effect=fake_archive), \
         patch.object(esr.time, "sleep"), \
         pytest.raises(screener_base.ScanDataUnavailable):
        esr.sync_etf_share_today("20261105")
    assert attempted == ["20261105", "20261104"]   # 当日只试一次，不在补档循环里重试
    assert _rows(temp_db, "SELECT status FROM etf_share_days WHERE trade_date='20261104'") == [("ready",)]


def test_registered_in_close_chain():
    items = signal_screener._get_scan_schedule()
    keys = [item[0] for item in items]
    assert "etf_share_archive" in keys
    etf_item = next(item for item in items if item[0] == "etf_share_archive")
    assert etf_item[2].__name__ == "sync_etf_share_close_chain"


def test_close_chain_uses_only_first_and_23_retry_windows(temp_db):
    calls = []
    attempt_clock = None

    def unavailable_archive(td, conn=None):
        calls.append(td)
        with db.get_conn() as conn:
            esr.ensure_tables(conn)
            conn.execute(
                "INSERT OR REPLACE INTO etf_share_days VALUES (?,?,?,?,?)",
                (td, "failed", 0, "not published", attempt_clock.isoformat(timespec="seconds")),
            )
        raise screener_base.ScanDataUnavailable("not published")

    tz = ZoneInfo("Asia/Shanghai")
    with patch.object(esr, "_trade_days", return_value=["20261105"]), \
         patch.object(esr, "archive_day", side_effect=unavailable_archive), \
         patch.object(esr.time, "sleep"):
        attempt_clock = datetime(2026, 11, 5, 18, 15, tzinfo=tz)
        first = esr.sync_etf_share_close_chain(
            "20261105", datetime(2026, 11, 5, 18, 15, tzinfo=tz),
        )
        attempt_clock = datetime(2026, 11, 5, 22, 55, tzinfo=tz)
        before_retry = esr.sync_etf_share_close_chain(
            "20261105", datetime(2026, 11, 5, 22, 55, tzinfo=tz),
        )
        attempt_clock = datetime(2026, 11, 5, 23, 0, tzinfo=tz)
        retry = esr.sync_etf_share_close_chain(
            "20261105", datetime(2026, 11, 5, 23, 0, tzinfo=tz),
        )
        after_retry = esr.sync_etf_share_close_chain(
            "20261105", datetime(2026, 11, 5, 23, 5, tzinfo=tz),
        )
    assert first["archive_status"] == "deferred"
    assert before_retry["archive_status"] == "deferred"
    assert retry["archive_status"] == "failed"
    assert retry["retry_exhausted"] is True
    assert after_retry["archive_status"] == "failed"
    assert calls == ["20261105", "20261105"]


def test_close_chain_deferred_result_does_not_mark_scan_done(monkeypatch):
    def deferred_sync(_compact):
        return {
            "date": "2026-11-05",
            "archive_status": "deferred",
            "deferred_until": "2026-11-05T23:00:00+08:00",
            "reason": "waiting",
        }

    monkeypatch.setattr(
        signal_screener,
        "_get_scan_schedule",
        lambda: [("etf_share_archive", "ETF份额归档", deferred_sync, 18 * 60 + 15, False)],
    )
    runs = asyncio.run(signal_screener._run_due_scans(
        18 * 60 + 20, "20261105", "2026-11-05", {},
    ))
    assert runs == {}


# ---------------- 日度净变化与剔除 ----------------

def _shares(rows):
    return pd.DataFrame(rows, columns=["trade_date", "ts_code", "fd_share", "close"])


def test_daily_flow_amount_and_units():
    shares = _shares([
        ("20261104", "510300.SH", 4_636_310.0, 4.0),
        ("20261105", "510300.SH", 4_649_180.0, 4.1),
    ])
    flows, excluded, flow_days = esr.compute_daily_flows(shares, CAL[-2:], {"510300.SH": "20120528"})
    row = flows.iloc[0]
    assert flow_days == {"20261105"}
    assert row["flow_share_yi"] == pytest.approx(1.287)       # 万份 → 亿份
    assert row["flow_amt_yi"] == pytest.approx(1.287 * 4.1)   # × 当日收盘
    assert excluded == []


def test_listing_day_excluded():
    shares = _shares([
        ("20261104", "588999.SH", 100_000.0, 1.0),
        ("20261105", "588999.SH", 160_000.0, 1.0),   # 上市首日（list_date=当日）
        ("20261105", "588998.SH", 50_000.0, 1.0),    # 前一日无份额 → 新上市
    ])
    flows, excluded, _ = esr.compute_daily_flows(
        shares, CAL[-2:], {"588999.SH": "20261105", "588998.SH": "20261105"},
    )
    assert flows.empty
    assert {(e["ts_code"], e["rule"]) for e in excluded} == {("588999.SH", "listing"), ("588998.SH", "listing")}


def test_split_excluded_but_real_jump_kept():
    shares = _shares([
        ("20261104", "512000.SH", 100_000.0, 2.0),
        ("20261105", "512000.SH", 200_000.0, 1.01),  # 1 拆 2：同日份额×2、价格÷2 → 折算
        ("20261104", "512001.SH", 100_000.0, 2.0),
        ("20261105", "512001.SH", 200_000.0, 2.02),  # 真实翻倍申购，价格不变 → 保留
    ])
    flows, excluded, _ = esr.compute_daily_flows(
        shares, CAL[-2:], {"512000.SH": "20200101", "512001.SH": "20200101"},
    )
    assert [e["ts_code"] for e in excluded if e["rule"] == "split"] == ["512000.SH"]
    assert flows["ts_code"].tolist() == ["512001.SH"]


def test_lagged_split_excluded_and_limit_move_kept():
    # 2026-12-18 回归：T 日份额先 1 拆 3、T+1 日收盘才除权（复现 588170/588200）→ 仅剔除 T 日，保留 T+1 日真实净申购
    shares = _shares([
        ("20261103", "588170.SH", 675_315.0, 3.706),
        ("20261104", "588170.SH", 2_078_145.0, 3.579),  # T 日份额先变
        ("20261105", "588170.SH", 2_135_145.0, 1.192),  # T+1 日收盘除权
        # 除权日叠加大幅上涨（ratio≈3.09, next_pr≈2.62, 误差≈15%）→ 仍应判为折算
        ("20261103", "588200.SH", 100_000.0, 3.0),
        ("20261104", "588200.SH", 309_000.0, 3.0),
        ("20261105", "588200.SH", 310_000.0, 1.145),
        # 反例：份额真实暴增 +35%，次日科创 ETF 满格跌停 -20%（next_pr=1.25）→ 不得误杀
        ("20261103", "588201.SH", 100_000.0, 2.0),
        ("20261104", "588201.SH", 135_000.0, 2.0),
        ("20261105", "588201.SH", 136_000.0, 1.60),
    ])
    ld = {"588170.SH": "20250401", "588200.SH": "20221001", "588201.SH": "20221001"}
    flows, excluded, _ = esr.compute_daily_flows(shares, CAL[-3:], ld)
    assert {(e["ts_code"], e["trade_date"]) for e in excluded if e["rule"] == "split"} == {
        ("588170.SH", "20261104"),
        ("588200.SH", "20261104"),
    }
    kept = set(zip(flows["ts_code"], flows["trade_date"]))
    assert ("588170.SH", "20261105") in kept
    assert ("588201.SH", "20261104") in kept
    assert ("588201.SH", "20261105") in kept


def test_day_after_gap_has_no_flow_and_window_is_null():
    # 20261103 缺档：20261103 与 20261104 都不是可比日
    shares = _shares([
        (d, "510300.SH", 1000.0 + i, 4.0) for i, d in enumerate(CAL) if d != "20261103"
    ])
    flows, _, flow_days = esr.compute_daily_flows(shares, CAL, {"510300.SH": "20120528"})
    assert "20261103" not in flow_days and "20261104" not in flow_days
    one, gaps1 = esr.window_sum(flows, flow_days, CAL, "20261105", 1)
    assert gaps1 == [] and one["510300.SH"]["flow_share_yi"] == pytest.approx(0.0001)
    five, gaps5 = esr.window_sum(flows, flow_days, CAL, "20261105", 5)
    assert five is None and gaps5 == ["20261103", "20261104"]


# ---------------- 指数映射 ----------------

def test_resolve_index_priority():
    seed = {"510300": ["000300", "沪深300指数", "dict"]}
    names = esr.build_name_index(seed)
    assert esr.resolve_index("510300.SH", "随便", seed, names)[1:] == ("000300", "沪深300指数", "seed")
    # 种子缺失 → benchmark 归一化命中
    got = esr.resolve_index("510999.SH", "沪深300指数收益率*95%+银行活期存款利率(税后)*5%", seed, names)
    assert got[1:] == ("000300", "沪深300指数", "benchmark")
    miss = esr.resolve_index("510998.SH", "某某主题指数收益率", seed, names)
    assert miss[1] is None and miss[3] == "unmapped" and miss[0] == "name:某某主题"


# ---------------- 汇金加仓指数 ----------------

def test_huijin_index_level_fixed_members():
    shares = _shares([
        ("20261104", "510300.SH", 1000.0, 4.0), ("20261104", "510050.SH", 1000.0, 3.0),
        ("20261105", "510300.SH", 1100.0, 4.0), ("20261105", "510050.SH", 1000.0, 3.0),
    ])
    flows, _, flow_days = esr.compute_daily_flows(shares, CAL[-2:], {})
    series = esr.huijin_series(shares, flows, flow_days, CAL[-2:], ["510300.SH", "510050.SH", "159999.SZ"])
    assert series[0]["index_level"] == 100.0
    assert series[1]["index_level"] == pytest.approx(105.0)
    assert series[0]["flow_share_yi"] is None             # 首日无前值
    assert series[1]["flow_share_yi"] == pytest.approx(0.01)


# ---------------- 主题榜与背离 ----------------

def test_theme_board_groups_by_index_and_drops_broad():
    flows = pd.DataFrame([
        ("20261105", "512480.SH", -10.0, -20.0),
        ("20261105", "159995.SZ", -5.0, -9.0),
        ("20261105", "510300.SH", 8.0, 32.0),
    ], columns=["trade_date", "ts_code", "flow_share_yi", "flow_amt_yi"])
    window = esr._window_table(flows)
    meta = {
        "512480.SH": {"name": "半导体ETF国联安", "key": "990001", "index_code": "990001", "index_name": "中华半导体芯片指数", "broad": False},
        "159995.SZ": {"name": "芯片ETF华夏", "key": "990001", "index_code": "990001", "index_name": "中华半导体芯片指数", "broad": False},
        "510300.SH": {"name": "沪深300ETF", "key": "000300", "index_code": "000300", "index_name": "沪深300指数", "broad": True},
    }
    board = esr.theme_board(window, meta, {"512480.SH": 1.0, "159995.SZ": 1.0}, top=10)
    assert board["inflow"] == []
    out = board["outflow"][0]
    assert out["index_code"] == "990001" and out["sector"] == "半导体"
    assert out["flow_amt_yi"] == pytest.approx(-29.0)
    assert [e["ts_code"] for e in out["etfs"]] == ["512480.SH", "159995.SZ"]


def test_divergence_rules_and_threshold():
    items = esr.find_divergences(
        {"半导体": -29.0, "银行": 6.0, "证券": -2.0, "军工": -8.0},
        {"半导体": 1.2, "银行": -0.5, "证券": 2.0, "军工": None},
        threshold=5.0,
    )
    assert [(i["sector"], i["kind"]) for i in items] == [("半导体", "rise_redeem"), ("银行", "fall_subscribe")]


def test_build_review_is_read_only(temp_db):
    """背离与榜单只展示：生成复盘不写任何业务表。"""
    with db.get_conn() as conn:
        esr.ensure_tables(conn)
        for i, td in enumerate(CAL[-2:]):
            esr._mark_day(conn, td, "ready", 2, None)
            conn.executemany(
                "INSERT INTO etf_share_daily VALUES (?,?,?,?,?)",
                # 512480：-10 亿份 × 1.0 元 = -10 亿元，超过背离阈值 5 亿
                [(td, "510300.SH", 1000.0 + i * 100, 4.0, 1.0), (td, "512480.SH", 1_000_000.0 - i * 100_000, 1.0, 1.0)],
            )
    basic = pd.DataFrame([
        ("510300.SH", "沪深300ETF华泰柏瑞", "沪深300指数收益率", "股票型", "20120528"),
        ("512480.SH", "半导体ETF", "中华半导体芯片指数收益率", "股票型", "20190612"),
    ], columns=["ts_code", "name", "benchmark", "fund_type", "list_date"])
    before = {t: _rows(temp_db, f"SELECT COUNT(*) FROM {t}") for t in ("etf_share_daily", "etf_share_days")}
    with patch.object(esr, "_trade_days", return_value=CAL[-2:]), \
         patch.object(esr, "_get_basic", return_value=basic), \
         patch.object(esr, "_sector_pct", return_value={"半导体": 1.5}):
        review = esr.build_review("20261105")
    after = {t: _rows(temp_db, f"SELECT COUNT(*) FROM {t}") for t in before}
    assert before == after
    tables = {r[0] for r in _rows(temp_db, "SELECT name FROM sqlite_master WHERE type='table'")}
    assert tables == {"etf_share_daily", "etf_share_days"}
    assert review["status"] == "ready" and review["trade_date"] == "20261105"
    assert review["huijin"]["series"][-1]["index_level"] == pytest.approx(110.0)
    assert review["divergence"]["items"][0]["sector"] == "半导体"


def test_build_review_falls_back_to_latest_ready_day(temp_db):
    with db.get_conn() as conn:
        esr.ensure_tables(conn)
        for td in CAL[-3:-1]:
            esr._mark_day(conn, td, "ready", 1, None)
            conn.execute("INSERT INTO etf_share_daily VALUES (?,?,?,?,?)", (td, "510300.SH", 1000.0, 4.0, 1.0))
        esr._mark_day(conn, CAL[-1], "failed", 0, "boom")
    basic = pd.DataFrame([("510300.SH", "沪深300ETF", "沪深300指数", "股票型", "20120528")],
                         columns=["ts_code", "name", "benchmark", "fund_type", "list_date"])
    with patch.object(esr, "_trade_days", return_value=CAL[-3:]), \
         patch.object(esr, "_get_basic", return_value=basic), \
         patch.object(esr, "_sector_pct", side_effect=RuntimeError("no stock daily")):
        review = esr.build_review("20261105")
    assert review["status"] == "partial"
    assert review["trade_date"] == "20261104" and review["requested_date"] == "20261105"
    assert "20261105" in review["gaps"]
    assert review["divergence"]["status"] == "unavailable"


def _seed_excluded_db(days, rows_by_day):
    with db.get_conn() as conn:
        esr.ensure_tables(conn)
        for td in days:
            esr._mark_day(conn, td, "ready", 2, None)
            conn.executemany("INSERT INTO etf_share_daily VALUES (?,?,?,?,?)", rows_by_day[td])


def _excluded_basic():
    return pd.DataFrame([
        ("510300.SH", "沪深300ETF", "沪深300指数", "股票型", "20120528"),
        ("588999.SH", "科创新ETF", "科创50指数", "股票型", "20261103"),
        ("588998.SH", "当日新ETF", "科创信息指数", "股票型", "20261105"),
    ], columns=["ts_code", "name", "benchmark", "fund_type", "list_date"])


def test_build_review_excluded_today_zero_but_window_total_disclosed(temp_db):
    """2026-12-10 进化审 P1：excluded 原实现 count 统计整个回填区间的 listing/split 剔除总数，
    items 却只截当日——前端「当日剔除 N 条假跳变」与明细条数口径错配。
    count/today_count 必须与 items 同为当日口径；历史剔除只进区间累计 total_count。"""
    esr._review_cache.clear()
    days = CAL[-4:]   # 20261102 ~ 20261105
    # 588999 于 20261103 上市：当日=上市首日且前一交易日无份额 → 历史日 listing 剔除
    rows_by_day = {
        td: [(td, "510300.SH", 1000.0 + i * 10, 4.0, 1.0)]
        + ([(td, "588999.SH", 500.0 + i, 2.0, 1.0)] if td >= "20261103" else [])
        for i, td in enumerate(days)
    }
    _seed_excluded_db(days, rows_by_day)
    with patch.object(esr, "_trade_days", return_value=days), \
         patch.object(esr, "_get_basic", return_value=_excluded_basic()), \
         patch.object(esr, "_sector_pct", return_value={}):
        review = esr.build_review("20261105")
    esr._review_cache.clear()
    assert review["trade_date"] == "20261105" and review["stale"] is False
    excluded = review["excluded"]
    # 当日（20261105）没有任何剔除：count 与 items 严格一致
    assert excluded["count"] == 0 and excluded["today_count"] == 0 and excluded["items"] == []
    # 区间累计如实披露 20261103 的 listing 剔除，不被当日口径吞掉
    assert excluded["total_count"] == 1


def test_build_review_excluded_today_count_matches_items(temp_db):
    """当日有 listing 剔除时：count = today_count = len(items)，total_count 另计区间累计。"""
    esr._review_cache.clear()
    days = CAL[-4:]
    rows_by_day = {
        td: [(td, "510300.SH", 1000.0 + i * 10, 4.0, 1.0)]
        # 588999：20261103 上市（历史剔除）；588998：20261105 上市（当日成立剔除）
        + ([(td, "588999.SH", 500.0 + i, 2.0, 1.0)] if td >= "20261103" else [])
        + ([(td, "588998.SH", 300.0, 1.5, 1.0)] if td == "20261105" else [])
        for i, td in enumerate(days)
    }
    _seed_excluded_db(days, rows_by_day)
    with patch.object(esr, "_trade_days", return_value=days), \
         patch.object(esr, "_get_basic", return_value=_excluded_basic()), \
         patch.object(esr, "_sector_pct", return_value={}):
        review = esr.build_review("20261105")
    esr._review_cache.clear()
    excluded = review["excluded"]
    assert excluded["today_count"] == excluded["count"] == len(excluded["items"]) == 1
    assert excluded["items"][0]["ts_code"] == "588998.SH"
    assert excluded["items"][0]["trade_date"] == "20261105"
    assert excluded["items"][0]["rule"] == "listing"
    assert excluded["total_count"] == 2   # 20261103 的 588999 + 20261105 的 588998


def test_build_review_cache_hit_skips_table_read(temp_db):
    """2026-11-11：缓存判断原在整表读取 + 净变化计算之后，命中也要读 ~45 万行，
    后端一忙首个超时。命中须只查 ready 小表，不读份额表、不拉交易日历；新增已归档日则失效。"""
    esr._review_cache.clear()
    with db.get_conn() as conn:
        esr.ensure_tables(conn)
        for td in CAL[-3:-1]:
            esr._mark_day(conn, td, "ready", 1, None)
            conn.execute("INSERT INTO etf_share_daily VALUES (?,?,?,?,?)", (td, "510300.SH", 1000.0, 4.0, 1.0))
    basic = pd.DataFrame([("510300.SH", "沪深300ETF", "沪深300指数", "股票型", "20120528")],
                         columns=["ts_code", "name", "benchmark", "fund_type", "list_date"])
    with patch.object(esr, "_trade_days", return_value=CAL[-3:]) as cal, \
         patch.object(esr, "_get_basic", return_value=basic), \
         patch.object(esr, "_sector_pct", return_value={}):
        first = esr.build_review("20261105")
        with patch.object(esr.pd, "read_sql_query", side_effect=AssertionError("cache hit must not read table")):
            assert esr.build_review("20261105") is first
        assert cal.call_count == 1
        with db.get_conn() as conn:   # 跨进程补档（不经 archive_day 清缓存）：ready 集合变了必须失效
            esr._mark_day(conn, CAL[-1], "ready", 1, None)
            conn.execute("INSERT INTO etf_share_daily VALUES (?,?,?,?,?)", (CAL[-1], "510300.SH", 1100.0, 4.0, 1.0))
        third = esr.build_review("20261105")
    assert first["trade_date"] == "20261104"
    assert third["trade_date"] == "20261105"
    esr._review_cache.clear()


def test_build_review_unavailable_without_archive(temp_db):
    with patch.object(esr, "_trade_days", return_value=CAL):
        review = esr.build_review("20261105")
    assert review["status"] == "unavailable"
