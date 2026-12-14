"""Wave A 盘中节奏后端 P0 止血与载荷瘦身回归测试（2026-12-08）。"""
from __future__ import annotations

import os
import sys
from datetime import datetime
from unittest import mock
from zoneinfo import ZoneInfo

import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import db
import limit_pool_snapshots as lps
import market_sources as ms
import opening_signals as osig
import sector_fund_lifecycle as sfl
import stocks_api
import tushare_client as tc


def test_get_daily_close_map_refetches_when_cached_frame_lacks_close(monkeypatch):
    """共享缓存 stock-daily-frame:{td} 若被缺 close 列的旧帧污染，get_daily_close_map 必须重拉补全，不得 KeyError。"""
    td = "20261207"
    bad_frame = pd.DataFrame({"ts_code": ["000001.SZ"], "trade_date": [td], "pct_chg": [1.5], "amount": [1000.0]})
    good_frame = pd.DataFrame({"ts_code": ["000001.SZ"], "trade_date": [td], "close": [12.34], "pct_chg": [1.5], "amount": [1000.0]})
    tc._cache_set(f"stock-daily-frame:{td}", bad_frame)

    with mock.patch.object(tc.pro, "daily", return_value=good_frame) as daily_mock:
        closes = tc.get_daily_close_map(td)

    assert closes == {"000001.SZ": 12.34}
    assert daily_mock.call_count == 1
    tc._cache.pop(f"stock-daily-frame:{td}", None)


def test_seal_decay_catches_same_bucket_flash_withdrawal(tmp_path, monkeypatch):
    """同 5 分钟桶内峰值 3.0 亿急撤至 0.8 亿时，get_seal_decay_view 不得因 peak_bucket==latest_bucket 漏报。"""
    db_path = tmp_path / "seal.db"
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    monkeypatch.setattr(lps, "get_conn", lambda: db.get_conn())
    lps._ENSURED_DB_PATHS.clear()

    with mock.patch.object(lps, "bucket_of", return_value="2026-12-08 09:35"):
        lps.record_snapshot("2026-12-08", "up", [
            {"ts_code": "000001.SZ", "name": "急撤股", "streak": 2, "sealed_amount_yi": 3.0},
        ])
        lps.record_snapshot("2026-12-08", "up", [
            {"ts_code": "000001.SZ", "name": "急撤股", "streak": 2, "sealed_amount_yi": 0.6},
        ])

    view = lps.get_seal_decay_view("2026-12-08")
    assert len(view["items"]) == 1
    assert view["items"][0]["ts_code"] == "000001.SZ"
    assert view["items"][0]["peak_yi"] == 3.0
    assert view["items"][0]["latest_yi"] == 0.6
    assert view["items"][0]["shrink_pct"] == 80.0


def test_limit_pool_response_falls_back_to_latest_bucket_instead_of_500(tmp_path, monkeypatch):
    """东财熔断且当日无盘后归档时，_limit_pool_response 回退当日 5 分钟桶末桶而非抛错 500。"""
    db_path = tmp_path / "pool_fb.db"
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    monkeypatch.setattr(lps, "get_conn", lambda: db.get_conn())
    lps._ENSURED_DB_PATHS.clear()

    with mock.patch.object(lps, "bucket_of", return_value="2026-12-08 14:55"):
        lps.record_snapshot("2026-12-08", "down", [
            {"ts_code": "000002.SZ", "name": "万科A", "streak": 1, "sealed_amount_yi": 0.5},
        ])

    with mock.patch.object(tc, "get_market_limit_pool", side_effect=RuntimeError("circuit open")), \
         mock.patch.object(stocks_api, "_archived_limit_pool_fallback", return_value=None):
        pool = stocks_api._limit_pool_response("2026-12-08", "down", 1000)

    assert pool["source"] == "intraday_bucket_fallback"
    assert pool["degraded"] is True
    assert pool["total"] == 1
    assert pool["stocks"][0]["ts_code"] == "000002.SZ"


def test_sector_fund_lifecycle_clamps_lunch_and_post_close_minutes(tmp_path, monkeypatch):
    """午休 12:15 与盘后 15:30 均不得把 11:30 / 15:00 正常快照误判为「滞后超 20 分钟」。"""
    db_path = tmp_path / "sfl.db"
    monkeypatch.setattr(db, "DB_PATH", str(db_path))

    # 构造含早盘段与 15:00 终态的完整点集，确认钳位到 15:00 (900分) 正常判强，而不是 15:30 (930分) 判 unknown
    pts = [
        {"bucket": "09:35", "pct_chg": 1.2, "today_net_yi": 4.0},
        {"bucket": "14:40", "pct_chg": 2.0, "today_net_yi": 10.0},
        {"bucket": "15:00", "pct_chg": 2.8, "today_net_yi": 16.0},
    ]
    assert sfl.d2_state(pts, sfl._minutes("15:00"))["state"] == "continue"
    assert sfl.d2_state(pts, sfl._minutes("15:30"))["state"] == "unknown"


def test_compact_timeline_camp_flows_strips_heavy_members_and_subgroups():
    """历史时间轴 camp_flows 剥离未消费的 members/subgroups，保留阵营汇总指标。"""
    raw = [
        {
            "camp": "tech",
            "label": "科技",
            "flow_yi": 120.5,
            "window_flow_yi": 15.2,
            "members": [{"sector": "芯片", "today_net_yi": 50.0}],
            "subgroups": [{"name": "半导体", "flow_yi": 50.0}],
        }
    ]
    compacted = ms._compact_timeline_camp_flows(raw)
    assert len(compacted) == 1
    assert compacted[0]["camp"] == "tech"
    assert compacted[0]["window_flow_yi"] == 15.2
    assert "members" not in compacted[0]
    assert "subgroups" not in compacted[0]


def test_opening_signals_uses_calendar_today_during_0915_to_0924_auction(monkeypatch):
    """09:15-09:24 竞价窗内 resolve_live_trade_date 尚未切日时，仍应切到今日以拉取实时竞价信号。"""
    fake_now = datetime(2026, 12, 8, 9, 20, 0, tzinfo=ZoneInfo("Asia/Shanghai"))

    class _FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fake_now

    tc._cache.pop("opening-signals:20261208", None)
    with mock.patch.object(osig, "datetime", _FakeDatetime), \
         mock.patch.object(tc, "resolve_live_trade_date", return_value="20261207"), \
         mock.patch.object(tc, "resolve_calendar_trade_date", return_value="20261208"), \
         mock.patch.object(tc, "_get_recent_trade_dates", return_value=["20261207", "20261208"]), \
         mock.patch.object(tc, "get_market_limit_pool", return_value={"stocks": []}), \
         mock.patch.object(osig, "_build_strong_trend_open", return_value={"status": "ok", "red_ratio": 0.6}):
        res = osig.get_opening_signals()

    assert res["trade_date"] == "2026-12-08"
    assert res["is_today_live"] is True
    tc._cache.pop("opening-signals:20261208", None)
