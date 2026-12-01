"""盯单 push2 熔断（2026-11-23）：东财断连期间每票每 30s 把 5 个 push2 域轮打一遍、
无熔断，给封禁续期。全域失败即熔断 120s 起、指数退避封顶 600s；冷却到期只放一个
探测请求（只打首域），成功即恢复全量；熔断期直接走腾讯/THS 兜底。"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

import watchlist_monitor as wm  # noqa: E402


@pytest.fixture
def clock(monkeypatch):
    now = {"t": 1000.0}
    monkeypatch.setattr(wm, "_breaker_now", lambda: now["t"])
    wm._push2_reset()
    yield now
    wm._push2_reset()


def _recorder(monkeypatch, fail):
    calls = []

    def fake(urls, **kwargs):
        calls.append(list(urls))
        if fail():
            raise ConnectionError("Remote end closed connection without response")
        return {"data": {"klines": [], "diff": []}}

    monkeypatch.setattr(wm.emhttp, "get_json_first_ok", fake)
    return calls


def test_all_hosts_fail_trips_and_skips_eastmoney(clock, monkeypatch):
    calls = _recorder(monkeypatch, lambda: True)
    monkeypatch.setattr(wm, "_minute_flow_cache", {})
    assert wm.minute_flow_for("600001", "2026-11-24") == {}
    assert len(calls) == 1 and len(calls[0]) == len(wm._ULIST_HOSTS)
    assert wm._push2_state()["blocked_for"] == pytest.approx(120.0)

    # 熔断期：其他票分钟资金、批量报价、盘口都不再打东财，直接走兜底
    monkeypatch.setattr(wm, "_batch_quotes_tencent", lambda codes: {c: {"f12": c} for c in codes})
    monkeypatch.setattr(wm, "_order_book_tencent", lambda code: {"quote_source": "tencent"})
    assert wm.minute_flow_for("600002", "2026-11-24") == {}
    assert wm._batch_quotes(["600001"]) == {"600001": {"f12": "600001"}}
    assert wm.fetch_order_book("600001") == {"quote_source": "tencent"}
    assert len(calls) == 1


def test_probe_sends_single_host_and_success_restores(clock, monkeypatch):
    state = {"fail": True}
    calls = _recorder(monkeypatch, lambda: state["fail"])
    monkeypatch.setattr(wm, "_minute_flow_cache", {})
    wm.minute_flow_for("600001", "2026-11-24")
    clock["t"] += 121
    state["fail"] = False
    monkeypatch.setattr(wm, "_minute_flow_cache", {})
    wm.minute_flow_for("600001", "2026-11-24")
    assert calls[-1] == [f"{wm._ULIST_HOSTS[0]}/api/qt/stock/fflow/kline/get"]  # 探测只打首域
    assert wm._push2_state() == {"blocked_for": 0.0, "streak": 0}
    monkeypatch.setattr(wm, "_minute_flow_cache", {})
    wm.minute_flow_for("600002", "2026-11-24")
    assert len(calls[-1]) == len(wm._ULIST_HOSTS)  # 恢复后全量域链


def test_probe_failure_backs_off_exponentially_with_cap(clock, monkeypatch):
    _recorder(monkeypatch, lambda: True)
    expected = [120.0, 240.0, 480.0, 600.0, 600.0]
    for seconds in expected:
        monkeypatch.setattr(wm, "_minute_flow_cache", {})
        wm.minute_flow_for("600001", "2026-11-24")
        assert wm._push2_state()["blocked_for"] == pytest.approx(seconds)
        clock["t"] += seconds + 1


def test_concurrent_failures_while_blocked_do_not_escalate(clock):
    wm._push2_trip("ulist")
    wm._push2_trip("orderbook")  # 同一波并发失败
    assert wm._push2_state() == {"blocked_for": pytest.approx(120.0), "streak": 1}


def test_only_one_probe_in_flight(clock):
    wm._push2_trip("ulist")
    clock["t"] += 121
    assert wm._push2_gate() == "probe"
    assert wm._push2_gate() == "blocked"  # 探测未回之前其他调用不放行
    wm._push2_success()
    assert wm._push2_gate() == "open"
