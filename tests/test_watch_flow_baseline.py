"""盯单 5/10 分钟主力增量采样基线：交易时钟 + 落盘水化（2026-11-23）。

实况：东财 push2 断连时只剩采样差分兜底，而采样基线是进程内 monotonic 计时——
① 午休 90 分钟让上午样本全部过期，13:00 开盘满屏「主力分钟源判不了」（11-16、11-19）；
② 盘中重启清空内存样本，重启后 5 分钟内全员判不了（11-23 11:11，后端 11:10:15 重启）。
"""
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

import watchlist_monitor as wm  # noqa: E402

CN = wm._CN_TZ
DAY = "2026-11-23"


def at(hh, mm, ss=0):
    return wm._trading_seconds(datetime(2026, 11, 23, hh, mm, ss, tzinfo=CN))


@pytest.fixture
def stores(monkeypatch):
    clock = {"t": 0.0}
    monkeypatch.setattr(wm, "_sample_now", lambda: clock["t"])
    monkeypatch.setattr(wm, "_f62_samples", {})
    monkeypatch.setattr(wm, "_f62_samples_day", DAY)
    monkeypatch.setattr(wm, "_ths_mainnet_samples", {})
    monkeypatch.setattr(wm, "_ths_mainnet_samples_day", DAY)
    monkeypatch.setattr(wm, "_flow_pending", [])
    monkeypatch.setattr(wm, "_flow_last_persisted", {})
    monkeypatch.setattr(wm, "_flow_hydrated_day", "")
    return clock


def test_trading_seconds_collapses_lunch():
    assert at(9, 30) == 0
    assert at(11, 30) == 7200
    assert at(12, 15) == 7200
    assert at(13, 0) == 7200
    assert at(13, 1) == 7260
    assert at(15, 0) == 14400


def test_lunch_break_keeps_morning_baseline(stores):
    for hh, mm, ss, value in ((11, 20, 0, 1.0e8), (11, 25, 0, 1.0e8), (11, 29, 50, 0.9e8)):
        stores["t"] = at(hh, mm, ss)
        wm.record_ths_mainnet("600001", value, DAY)
    stores["t"] = at(13, 4, 50)  # 交易时钟上距 11:29:50 恰 5 分钟
    out = wm.record_ths_mainnet("600001", 0.6e8, DAY)
    assert out["main_delta_5m"] == pytest.approx(-3.0e7)
    assert out["main_delta_10m"] == pytest.approx(-4.0e7)  # 基线 11:25 的 1.0e8


def _tmp_conn_factory(monkeypatch, tmp_path):
    path = tmp_path / "watch.db"

    def fake_get_conn():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr(wm, "get_conn", fake_get_conn)
    return path


def test_restart_rehydrates_baseline_from_db(stores, monkeypatch, tmp_path):
    path = _tmp_conn_factory(monkeypatch, tmp_path)
    stores["t"] = at(10, 50)
    for i in range(37):  # 10:50:00 → 10:56:00，每 10s 一样本
        wm.record_ths_mainnet("600001", 1.0e8 - i * 1.0e6, DAY)
        wm.record_f62("600001", 2.0e8, DAY)
        stores["t"] += 10
    wm.flush_flow_samples()
    rows = sqlite3.connect(path).execute(
        "SELECT family, COUNT(*) FROM watch_flow_samples GROUP BY family ORDER BY family").fetchall()
    # 落盘按 30s 稀疏化：6 分钟 → 13 行/族
    assert rows == [("f62", 13), ("ths", 13)]

    # 模拟重启：内存全清
    monkeypatch.setattr(wm, "_ths_mainnet_samples", {})
    monkeypatch.setattr(wm, "_ths_mainnet_samples_day", "")
    monkeypatch.setattr(wm, "_f62_samples", {})
    monkeypatch.setattr(wm, "_f62_samples_day", "")
    monkeypatch.setattr(wm, "_flow_last_persisted", {})
    stores["t"] = at(10, 56, 30)
    wm.hydrate_flow_samples(DAY)
    out = wm.record_ths_mainnet("600001", 0.5e8, DAY)
    # 基线 = 10:51:30 落盘样本（1.0e8 − 9×1e6）
    assert out["main_delta_5m"] == pytest.approx(0.5e8 - 0.91e8)


def test_hydrate_purges_old_days_and_is_once_per_day(stores, monkeypatch, tmp_path):
    path = _tmp_conn_factory(monkeypatch, tmp_path)
    conn = sqlite3.connect(path)
    wm._ensure_flow_sample_table(conn)
    conn.executemany(
        "INSERT INTO watch_flow_samples VALUES (?,?,?,?,?)",
        [("2026-11-20", "ths", "600001", 100.0, 1.0), (DAY, "ths", "600001", at(10, 0), 5.0)],
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr(wm, "_ths_mainnet_samples_day", "")
    stores["t"] = at(10, 1)
    wm.hydrate_flow_samples(DAY)
    assert wm._ths_mainnet_samples["600001"] == [(at(10, 0), 5.0)]
    left = sqlite3.connect(path).execute("SELECT DISTINCT trade_date FROM watch_flow_samples").fetchall()
    assert left == [(DAY,)]
    # 同日二次水化不重复灌样本
    wm.hydrate_flow_samples(DAY)
    assert len(wm._ths_mainnet_samples["600001"]) == 1


def test_persistence_failures_are_silent(stores, monkeypatch):
    def boom():
        raise sqlite3.OperationalError("locked")

    monkeypatch.setattr(wm, "get_conn", boom)
    wm.record_ths_mainnet("600001", 1.0, DAY)
    wm.flush_flow_samples()  # 不抛
    wm.hydrate_flow_samples(DAY)  # 不抛
