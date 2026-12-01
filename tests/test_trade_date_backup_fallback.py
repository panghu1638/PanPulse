"""resolve_trade_date 的 tushare 全族故障兜底（2026-11-18 事故）。

现场：tushare 所有 api_name 一律 50101（先 Error 1040 Too many connections，
后 dial tcp 10.255.255.2:8806 connection refused），池档案/判词/选股/收盘
快照四条盘后链全部死在 resolve_trade_date 第一步——它只是「今天是哪个已发布
交易日」的定位，不该被单一数据源单点掐死。兜底只做日期定位：东财 push2his
日K → 腾讯 ifzq 日K，不得伪造当日数据。
"""
import sys

import pandas as pd
import pytest

sys.path.insert(0, ".")
sys.path.insert(0, "backend")

import tushare_client as tc  # noqa: E402


def _em_payload(dates: list[str]) -> dict:
    return {"data": {"klines": [f"{d},3500.00,3550.00,3560.00,3480.00,100000" for d in dates]}}


def _tx_payload(dates: list[str]) -> dict:
    return {
        "data": {
            "sh000001": {
                "day": [
                    [d, "3500.00", "3550.00", "3560.00", "3480.00", "100000"] for d in dates
                ]
            }
        }
    }


@pytest.fixture(autouse=True)
def _clear_cache():
    with tc._cache_lock:
        tc._cache.clear()
    yield
    with tc._cache_lock:
        tc._cache.clear()


def _tushare_down(monkeypatch):
    def _raise(**_kwargs):
        raise Exception("查询数据失败，请确认参数！, Error 1040: Too many connections")

    monkeypatch.setattr(tc.pro, "index_daily", _raise)


def test_tushare_error_falls_back_to_eastmoney(monkeypatch):
    _tushare_down(monkeypatch)
    monkeypatch.setattr(
        tc.emhttp, "get_json_first_ok",
        lambda *_a, **_k: _em_payload(["2026-11-16", "2026-11-17", "2026-11-18"]),
    )
    assert tc.resolve_trade_date("2026-11-18", force=True) == "20261118"


def test_empty_tushare_frame_falls_back(monkeypatch):
    monkeypatch.setattr(tc.pro, "index_daily", lambda **_k: pd.DataFrame(columns=["trade_date"]))
    monkeypatch.setattr(
        tc.emhttp, "get_json_first_ok",
        lambda *_a, **_k: _em_payload(["2026-11-17"]),
    )
    assert tc.resolve_trade_date("2026-11-18", force=True) == "20261117"


def test_backup_clips_dates_after_target(monkeypatch):
    """备源序列含目标日之后的 bar（请求历史日）→ 只取 ≤ target 的最大值。"""
    _tushare_down(monkeypatch)
    monkeypatch.setattr(
        tc.emhttp, "get_json_first_ok",
        lambda *_a, **_k: _em_payload(["2026-11-16", "2026-11-17", "2026-11-18"]),
    )
    assert tc.resolve_trade_date("2026-11-17", force=True) == "20261117"


def test_eastmoney_down_falls_back_to_tencent(monkeypatch):
    _tushare_down(monkeypatch)

    def _em_fail(*_a, **_k):
        raise RuntimeError("push2his 全断")

    monkeypatch.setattr(tc.emhttp, "get_json_first_ok", _em_fail)
    monkeypatch.setattr(tc.emhttp, "get_json", lambda *_a, **_k: _tx_payload(["2026-11-18"]))
    assert tc.resolve_trade_date("2026-11-18", force=True) == "20261118"


def test_both_backups_down_keeps_original_error(monkeypatch):
    _tushare_down(monkeypatch)

    def _fail(*_a, **_k):
        raise RuntimeError("down")

    monkeypatch.setattr(tc.emhttp, "get_json_first_ok", _fail)
    monkeypatch.setattr(tc.emhttp, "get_json", _fail)
    with pytest.raises(ValueError):
        tc.resolve_trade_date("2026-11-18", force=True)


def test_tushare_ok_never_touches_backup(monkeypatch):
    monkeypatch.setattr(
        tc.pro, "index_daily",
        lambda **_k: pd.DataFrame({"trade_date": ["20261118"]}),
    )
    monkeypatch.setattr(tc, "resolve_calendar_trade_date", lambda *_a, **_k: "20261118")

    def _boom(*_a, **_k):
        raise AssertionError("tushare 正常时不得打备源")

    monkeypatch.setattr(tc.emhttp, "get_json_first_ok", _boom)
    monkeypatch.setattr(tc.emhttp, "get_json", _boom)
    assert tc.resolve_trade_date("2026-11-18", force=True) == "20261118"
