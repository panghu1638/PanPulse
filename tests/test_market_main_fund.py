"""全市场主力资金 7/20/60 日（11-13-market-main-fund-flow）。

全离线：Tushare moneyflow / 交易日历全部 mock；DB 用临时文件。
"""
import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

import db
import market_main_fund as mmf
import screener_base
import signal_screener


def _cal(n: int) -> list[str]:
    """n 个连续交易日（只取工作日，够测试用）。"""
    days = pd.bdate_range("2026-08-03", periods=n)
    return [d.strftime("%Y%m%d") for d in days]


@pytest.fixture()
def temp_db():
    with tempfile.TemporaryDirectory() as tmp:
        path = str(Path(tmp) / "mmf.db")
        with patch.object(db, "DB_PATH", path):
            yield path


def _rows(path, sql, params=()):
    with sqlite3.connect(path) as conn:
        return conn.execute(sql, params).fetchall()


def _flow_frame(n=5500, elg=(10.0, 8.0), lg=(6.0, 7.0), md=(5.0, 5.5), sm=(4.0, 4.5)):
    """每只票各档买/卖额（万元）。默认：特大 +2、大 -1、中 -0.5、小 -0.5 万/只。"""
    return pd.DataFrame({
        "ts_code": [f"{600000 + i}.SH" for i in range(n)],
        "buy_elg_amount": elg[0], "sell_elg_amount": elg[1],
        "buy_lg_amount": lg[0], "sell_lg_amount": lg[1],
        "buy_md_amount": md[0], "sell_md_amount": md[1],
        "buy_sm_amount": sm[0], "sell_sm_amount": sm[1],
    })


def _seed(path, dates, nets=None):
    """直接写 ready 档：主力买 100、卖 100-net，散户镜像，成交额=四档买入合计。"""
    with db.get_conn() as conn:
        mmf.ensure_tables(conn)
        for i, d in enumerate(dates):
            net = nets[i] if nets else 1.0
            conn.execute(
                "INSERT OR REPLACE INTO market_main_fund_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (d, "ready", 5500, 60.0, 60.0 - net, 40.0, 40.0, 50.0, 50.0 + net, 50.0, 50.0, None, "x"),
            )


# ---------------- 归档 ----------------

def test_archive_day_sums_tiers_in_yi(temp_db):
    with patch.object(mmf, "_fetch_moneyflow", return_value=_flow_frame()):
        result = mmf.archive_day("20261112")
    assert result["rows"] == 5500
    row = _rows(temp_db, "SELECT status, rows, elg_buy, elg_sell, lg_buy, lg_sell, md_buy, sm_sell "
                         "FROM market_main_fund_daily WHERE trade_date='20261112'")[0]
    # 5500 只 × 10 万 = 55000 万 = 5.5 亿
    assert row == ("ready", 5500, 5.5, 4.4, 3.3, 3.85, 2.75, 2.475)
    # 幂等：重跑不重复
    with patch.object(mmf, "_fetch_moneyflow", return_value=_flow_frame()):
        mmf.archive_day("20261112")
    assert _rows(temp_db, "SELECT COUNT(*) FROM market_main_fund_daily") == [(1,)]


@pytest.mark.parametrize("frame", [None, _flow_frame(n=4999)])
def test_archive_day_half_published_fails_closed(temp_db, frame):
    with patch.object(mmf, "_fetch_moneyflow", return_value=frame), \
         pytest.raises(screener_base.ScanDataUnavailable):
        mmf.archive_day("20261112")
    row = _rows(temp_db, "SELECT status, elg_buy FROM market_main_fund_daily WHERE trade_date='20261112'")
    assert row == [("failed", None)]   # 不写 0


def test_archive_day_fetch_error_fails_closed(temp_db):
    with patch.object(mmf, "_fetch_moneyflow", side_effect=RuntimeError("boom")), \
         pytest.raises(screener_base.ScanDataUnavailable):
        mmf.archive_day("20261112")
    assert _rows(temp_db, "SELECT status FROM market_main_fund_daily") == [("failed",)]


def test_failed_rearchive_does_not_clobber_ready_day(temp_db):
    with patch.object(mmf, "_fetch_moneyflow", return_value=_flow_frame()):
        mmf.archive_day("20261112")
    with patch.object(mmf, "_fetch_moneyflow", return_value=None), \
         pytest.raises(screener_base.ScanDataUnavailable):
        mmf.archive_day("20261112")
    assert _rows(temp_db, "SELECT status, elg_buy FROM market_main_fund_daily") == [("ready", 5.5)]


def test_sync_tries_today_then_backfills_newest_first_and_raises_today(temp_db):
    cal = _cal(5)
    _seed(temp_db, cal[:2])
    attempted = []

    def fake_archive(td, conn=None):
        attempted.append(td)
        if td == cal[-1]:
            raise screener_base.ScanDataUnavailable("未发布")
        return {"trade_date": td, "rows": 5500}

    with patch.object(mmf, "_trade_days", return_value=cal), \
         patch.object(mmf, "archive_day", side_effect=fake_archive), \
         patch.object(mmf.time, "sleep"), \
         pytest.raises(screener_base.ScanDataUnavailable):
        mmf.sync_main_fund_today(cal[-1])
    assert attempted == [cal[4], cal[3], cal[2]]


def test_registered_in_close_chain_after_fund_accumulation():
    items = signal_screener._get_scan_schedule()
    by_key = {item[0]: item for item in items}
    assert by_key["market_main_fund"][2].__name__ == "sync_main_fund_today"
    assert by_key["market_main_fund"][3] > by_key["fund_accumulation"][3]


# ---------------- 读取 ----------------

def test_build_flow_windows_ratio_and_pctile(temp_db):
    cal = _cal(60)
    nets = [float(i) for i in range(60)]   # 最新日净额最大
    _seed(temp_db, cal, nets)
    with patch.object(mmf, "_trade_days", return_value=cal):
        out = mmf.build_flow(cal[-1])
    assert out["status"] == "ready" and out["stale"] is False
    assert out["trade_date"] == mmf._iso(cal[-1])
    w7 = out["windows"]["7"]
    assert w7["net"] == pytest.approx(sum(nets[-7:]))
    assert w7["buy"] == pytest.approx(7 * 100.0)          # 特大 60 + 大 40
    turnover = 7 * (60 + 40 + 50 + 50)                     # 四档买入合计
    assert w7["ratio_pct"] == pytest.approx(round(100 * sum(nets[-7:]) / turnover, 2))
    assert out["windows"]["60"]["net"] == pytest.approx(sum(nets))
    assert out["pctile_60"] == 100.0
    last = out["days"][-1]
    assert last["main_net"] == 59.0 and last["retail_net"] == -59.0
    assert len(out["days"]) == 60


def test_build_flow_gap_nulls_window_and_never_zero(temp_db):
    cal = _cal(60)
    _seed(temp_db, [d for d in cal if d != cal[-3]])
    with patch.object(mmf, "_trade_days", return_value=cal):
        out = mmf.build_flow(cal[-1])
    assert out["status"] == "partial"
    assert out["windows"]["7"]["net"] is None
    assert out["windows"]["7"]["gaps"] == [mmf._iso(cal[-3])]
    gap_day = next(d for d in out["days"] if d["date"] == mmf._iso(cal[-3]))
    assert gap_day["main_net"] is None


def test_build_flow_stale_when_today_unpublished(temp_db):
    cal = _cal(61)
    _seed(temp_db, cal[:-1])
    with patch.object(mmf, "_trade_days", return_value=cal):
        out = mmf.build_flow(cal[-1])
    assert out["stale"] is True
    assert out["trade_date"] == mmf._iso(cal[-2])
    # 窗口按最新完整日回看，今日未发布不算缺档
    assert out["windows"]["60"]["net"] is not None
    assert out["days"][-1]["date"] == mmf._iso(cal[-2])


def test_build_flow_pctile_needs_min_samples(temp_db):
    cal = _cal(60)
    _seed(temp_db, cal[-10:])
    with patch.object(mmf, "_trade_days", return_value=cal):
        out = mmf.build_flow(cal[-1])
    assert out["windows"]["7"]["net"] is not None
    assert out["windows"]["20"]["net"] is None
    assert out["pctile_60"] is None


def test_build_flow_unavailable_without_archive_and_read_only(temp_db):
    cal = _cal(60)
    with patch.object(mmf, "_trade_days", return_value=cal):
        out = mmf.build_flow(cal[-1])
    assert out["status"] == "unavailable"
    assert _rows(temp_db, "SELECT COUNT(*) FROM market_main_fund_daily") == [(0,)]


def test_net_ratio_by_date_ready_only_iso_keys(temp_db):
    _seed(temp_db, ["20261112", "20261113"], [10.0, -20.0])
    with db.get_conn() as conn:
        conn.execute("UPDATE market_main_fund_daily SET status='failed' WHERE trade_date='20261112'")
        ratios = mmf.net_ratio_by_date(conn)
    assert ratios == {"2026-11-13": -10.0}   # -20 / 成交额 200


def test_net_ratio_by_date_missing_table_is_empty(temp_db):
    with sqlite3.connect(temp_db) as conn:
        assert mmf.net_ratio_by_date(conn) == {}


def test_read_day_ready_only(temp_db):
    _seed(temp_db, ["20261113"], [-20.0])
    day = mmf.read_day("2026-11-13")
    assert day["main_net"] == -20.0 and day["net_ratio_pct"] == -10.0
    with db.get_conn() as conn:
        conn.execute("UPDATE market_main_fund_daily SET status='failed'")
    assert mmf.read_day("2026-11-13") is None
    assert mmf.read_day("2026-11-12") is None


def test_read_day_missing_table_is_none(temp_db):
    assert mmf.read_day("2026-11-13") is None
