# -*- coding: utf-8 -*-
"""涨跌停池韧性（2026-09-16 盘中监控审查 P1-1/P2-1/P2-2）：

- P1-1：东财抖动 → retries=1 重试；重试后仍失败 → 10 分钟内最近成功结果顶上，
  三池打包链不再一抖就 500；无最近成功则照常抛错走存档兜底链。
- P2-2：历史日空池（tc=0）不缓存——此前被 3600s TTL 钉死，竞价窗拉昨日池
  遇瞬时空返回就是一小时的「昨日涨停池为空」。
- P2-1：clist fs=b: 对风格/策略板块恒拒答(rc=102)——首轮识破后进程级拉黑，
  第二轮起不再请求不刷告警。

所有网络函数均被 monkeypatch 打桩，测试不产生任何真实网络请求。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import market_sources as ms  # noqa: E402
import limit_pool_snapshots  # noqa: E402
import tushare_client as tc  # noqa: E402


def _pool_payload(count: int) -> dict:
    return {"data": {"tc": count, "pool": [{"c": f"60000{i}"} for i in range(count)]}}


def _isolate_pool_caches(monkeypatch):
    monkeypatch.setattr(tc, "_cache", {})
    tc._pool_last_good.clear()


def test_pool_fetch_passes_retries(monkeypatch):
    """P1-1：池抓取必须带 retries=1（东财瞬断重试一次，9/15 尾盘窗 10 次 500 教训）。"""
    captured = {}

    def fake_get_json(url, *, params=None, timeout=12.0, retries=0, **kwargs):
        captured["retries"] = retries
        return _pool_payload(2)

    monkeypatch.setattr(tc.emhttp, "get_json", fake_get_json)
    _isolate_pool_caches(monkeypatch)
    raw = tc._get_eastmoney_limit_pool("20260901", "up")
    assert raw["count"] == 2
    assert captured["retries"] == 1


def test_duplicate_pool_rows_are_normalized(monkeypatch):
    """东财同票重复行不得让昨日池把一只票重复推成多个盟主席位。"""
    raw = {
        "data": {
            "tc": 3,
            "pool": [
                {"c": "600001", "m": 1, "n": "重复甲", "lbc": 5, "amount": 100},
                {"c": "600001", "m": 1, "n": "重复甲", "lbc": 5, "amount": 100},
                {"c": "600002", "m": 1, "n": "乙", "lbc": 4, "amount": 90},
            ],
        }
    }

    def fake_get_json(url, *, params=None, timeout=12.0, retries=0, **kwargs):
        return raw

    monkeypatch.setattr(tc.emhttp, "get_json", fake_get_json)
    monkeypatch.setattr(tc, "resolve_live_trade_date", lambda date_iso=None: "20260901")
    monkeypatch.setattr(tc, "cognitive_industry", lambda symbol, hybk, as_of=None: "测试行业")
    monkeypatch.setattr(limit_pool_snapshots, "should_record", lambda trade_date: False)
    pool = tc.get_market_limit_pool("2026-09-01", "up", limit=1000)

    assert [stock["symbol"] for stock in pool["stocks"]] == ["600001", "600002"]
    assert pool["total"] == 2


def test_historical_empty_pool_not_cached(monkeypatch):
    """P2-2：历史日 tc=0 空池不缓存，每次都真查，交给存档兜底而不是钉死一小时。"""
    calls = {"n": 0}

    def fake_get_json(url, **kwargs):
        calls["n"] += 1
        return _pool_payload(0)

    monkeypatch.setattr(tc.emhttp, "get_json", fake_get_json)
    _isolate_pool_caches(monkeypatch)
    assert tc._get_eastmoney_limit_pool("20260901", "up")["count"] == 0
    assert tc._get_eastmoney_limit_pool("20260901", "up")["count"] == 0
    assert calls["n"] == 2
    # 空池也不进最近成功回退池（回退空数据毫无意义）
    assert not any(
        key.startswith("limit-pool-data:up:20260901") for key in tc._pool_last_good
    )


def test_today_empty_pool_still_cached(monkeypatch):
    """当日空池（盘前 tc=0 正常态）仍走 50s 短 TTL 缓存，不被 P2-2 误伤。"""
    calls = {"n": 0}

    def fake_get_json(url, **kwargs):
        calls["n"] += 1
        return _pool_payload(0)

    monkeypatch.setattr(tc.emhttp, "get_json", fake_get_json)
    _isolate_pool_caches(monkeypatch)
    today = tc.datetime.now(tc._CN_TZ).strftime("%Y%m%d")
    tc._get_eastmoney_limit_pool(today, "up")
    tc._get_eastmoney_limit_pool(today, "up")
    assert calls["n"] == 1  # 当日空池照常缓存


def test_fetch_failure_serves_recent_last_good(monkeypatch):
    """P1-1：重试后仍失败 → 10 分钟内最近成功结果顶上，不抛错不 500。"""
    _isolate_pool_caches(monkeypatch)
    state = {"fail": False}

    def fake_get_json(url, **kwargs):
        if state["fail"]:
            raise ConnectionError("东财抖动")
        return _pool_payload(3)

    monkeypatch.setattr(tc.emhttp, "get_json", fake_get_json)
    first = tc._get_eastmoney_limit_pool("20260916", "up")
    assert first["count"] == 3
    state["fail"] = True
    tc._cache.clear()  # 绕开正常缓存，逼出走 last-good 回退分支
    second = tc._get_eastmoney_limit_pool("20260916", "up")
    assert second["count"] == 3


def test_fetch_failure_without_last_good_raises(monkeypatch):
    """P1-1：无最近成功（首抓即败/超龄）照常抛错，走存档兜底链不冒充数据。"""
    _isolate_pool_caches(monkeypatch)

    def boom(url, **kwargs):
        raise ConnectionError("东财断供")

    monkeypatch.setattr(tc.emhttp, "get_json", boom)
    try:
        tc._get_eastmoney_limit_pool("20260916", "up")
        raise AssertionError("应当抛错走存档兜底链")
    except ConnectionError:
        pass
    # 超龄的最近成功也不顶上：宁缺毋滥
    tc._pool_last_good[f"limit-pool-data:up:20260916"] = (
        tc.time.time() - tc._POOL_LAST_GOOD_MAX_AGE - 1, {"count": 9, "pool": []}
    )
    try:
        tc._get_eastmoney_limit_pool("20260916", "up")
        raise AssertionError("超龄 last-good 不得回退")
    except ConnectionError:
        pass


def test_unservable_board_blacklisted_after_rc102(monkeypatch):
    """P2-1：clist rc=102（不服务该板块）首轮拉黑，第二轮直接跳过不再请求。"""
    ms._unservable_boards.clear()
    requests = {"BK1711": 0, "BK0475": 0}

    def fake_request_json(url, timeout=None):
        if "b:BK1711" in url:
            requests["BK1711"] += 1
            raise ms._EastmoneyResponseError(102, "Eastmoney response error: 102")
        if "b:BK0475" in url:
            requests["BK0475"] += 1
            return {
                "data": {
                    "total": 1,
                    "diff": [{"f12": "600519", "f14": "贵州茅台", "f62": 1.0e8}],
                }
            }
        raise AssertionError(f"意外请求: {url}")

    monkeypatch.setattr(ms, "_request_json", fake_request_json)
    flows1, failed1 = ms._fetch_board_stock_flows(["BK1711", "BK0475"])
    assert set(failed1) == {"BK1711"}
    assert "BK0475" in flows1
    assert "BK1711" in ms._unservable_boards

    flows2, failed2 = ms._fetch_board_stock_flows(["BK1711", "BK0475"])
    assert requests["BK1711"] == 1  # 第二轮直接跳过
    assert requests["BK0475"] == 2
    assert set(failed2) == {"BK1711"}


def test_clist_transient_disconnect_retries_to_success(monkeypatch):
    """clist 同页两次瞬断、第三次成功时，板块不得掉出个股级覆盖。"""
    ms._unservable_boards.clear()
    responses = iter([
        ConnectionError("Remote end closed connection without response"),
        ConnectionError("Remote end closed connection without response"),
        {
            "data": {
                "total": 1,
                "diff": [{"f12": "600519", "f14": "贵州茅台", "f62": 1.0e8}],
            }
        },
    ])
    calls = []

    def flaky(url, timeout=None):
        calls.append(url)
        value = next(responses)
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(ms, "_request_json", flaky)
    flows, failed = ms._fetch_board_stock_flows(["BK0475"])
    assert failed == []
    assert set(flows) == {"BK0475"}
    assert flows["BK0475"]["stocks"][0]["code"] == "600519"
    assert len(calls) == 3
    assert ms._unservable_boards == set()


def test_clist_full_outage_enters_cooldown_and_recovers(monkeypatch):
    """整轮全连接失败＝源级拒连：进冷却期不发请求，覆盖率照记全败；恢复即自愈。"""
    ms._unservable_boards.clear()
    ms._clist_cooldown_until = 0.0
    ms._clist_cooldown_streak = 0
    calls = {"n": 0}

    def down(url, timeout=None):
        calls["n"] += 1
        raise ConnectionError("Remote end closed connection without response")

    monkeypatch.setattr(ms, "_request_json", down)
    codes = [f"BK{i:04d}" for i in range(8)]
    try:
        flows, failed = ms._fetch_board_stock_flows(codes)
        assert flows == {}
        # fetch_one 并发完成顺序不定，只能比集合不比序
        assert sorted(failed) == sorted(codes)
        assert ms._clist_cooldown_until > 0
        assert ms._clist_cooldown_streak == 1

        # 冷却期内：不再发任何请求，仍与恒失败同口径记全败
        flows2, failed2 = ms._fetch_board_stock_flows(codes)
        assert flows2 == {}
        assert sorted(failed2) == sorted(codes)
        assert calls["n"] == 8 * 3  # 只有首轮发出请求（每板 3 次尝试）

        # 到期后恢复：一轮全部成功即清零升级计数
        ms._clist_cooldown_until = 0.0
        monkeypatch.setattr(ms, "_request_json", lambda url, timeout=None: {
            "data": {"total": 1, "diff": [{"f12": "600519", "f14": "贵州茅台", "f62": 1.0e8}]}
        })
        flows3, failed3 = ms._fetch_board_stock_flows(codes)
        assert failed3 == []
        assert set(flows3) == set(codes)
        assert ms._clist_cooldown_streak == 0
        assert ms._clist_cooldown_until == 0.0
    finally:
        # 早失败也不把已武装的冷却泄漏给同进程的后续测试
        ms._clist_cooldown_until = 0.0
        ms._clist_cooldown_streak = 0


def test_clist_cooldown_expiry_probes_with_single_request(monkeypatch):
    """冷却到期后先发一个探测请求：仍拒连则立即加倍冷却，不整轮重打续封；
    探测成功才放行整轮（2026-11-23：到期整轮 66 板×3 次≈200 请求给封禁续期）。"""
    ms._unservable_boards.clear()
    ms._clist_cooldown_until = 0.0
    ms._clist_cooldown_streak = 1  # 已触发过一次、冷却刚到期
    calls = {"n": 0}

    def down(url, timeout=None):
        calls["n"] += 1
        raise ConnectionError("Remote end closed connection without response")

    monkeypatch.setattr(ms, "_request_json", down)
    codes = [f"BK{i:04d}" for i in range(8)]
    try:
        flows, failed = ms._fetch_board_stock_flows(codes)
        assert flows == {}
        assert sorted(failed) == sorted(codes)
        assert calls["n"] == 1  # 只有一个探测请求
        assert ms._clist_cooldown_streak == 2
        assert ms._clist_cooldown_until > 0

        ms._clist_cooldown_until = 0.0
        ok = {"data": {"total": 1, "diff": [{"f12": "600519", "f14": "贵州茅台", "f62": 1.0e8}]}}
        monkeypatch.setattr(ms, "_request_json", lambda url, timeout=None: ok)
        flows2, failed2 = ms._fetch_board_stock_flows(codes)
        assert failed2 == []
        assert set(flows2) == set(codes)
        assert ms._clist_cooldown_streak == 0
    finally:
        ms._clist_cooldown_until = 0.0
        ms._clist_cooldown_streak = 0


def test_clist_probe_empty_reply_does_not_release_full_round(monkeypatch):
    """探测拿到空结果（软封禁）不算恢复：最多换 3 个板探测，都空则再熔断，不整轮放量。"""
    ms._unservable_boards.clear()
    ms._clist_cooldown_until = 0.0
    ms._clist_cooldown_streak = 1
    calls = {"n": 0}

    def empty(url, timeout=None):
        calls["n"] += 1
        return {"data": {"total": 0, "diff": []}}

    monkeypatch.setattr(ms, "_request_json", empty)
    codes = [f"BK{i:04d}" for i in range(8)]
    try:
        flows, failed = ms._fetch_board_stock_flows(codes)
        assert flows == {}
        assert sorted(failed) == sorted(codes)
        assert calls["n"] == ms._CLIST_PROBE_BOARDS
        assert ms._clist_cooldown_streak == 2 and ms.clist_blocked()
    finally:
        ms._clist_cooldown_until = 0.0
        ms._clist_cooldown_streak = 0


def test_clist_breaker_helpers_share_state():
    """成分归档/下钻共用同一熔断：blocked/probing/trip/record_success 读写同一组全局。"""
    ms._clist_cooldown_until = 0.0
    ms._clist_cooldown_streak = 0
    try:
        assert not ms.clist_blocked() and not ms.clist_probing()
        ms.clist_trip("test")
        assert ms.clist_blocked() and ms._clist_cooldown_streak == 1
        ms._clist_cooldown_until = 0.0
        assert not ms.clist_blocked() and ms.clist_probing()
        ms.clist_record_success()
        assert ms._clist_cooldown_streak == 0 and not ms.clist_probing()
    finally:
        ms._clist_cooldown_until = 0.0
        ms._clist_cooldown_streak = 0


def test_transient_error_not_blacklisted(monkeypatch):
    """P2-1 防误伤：普通网络错误（非 102）只按轮失败处理，不进拉黑名单。"""
    ms._unservable_boards.clear()
    calls = {"n": 0}

    def flaky(url, timeout=None):
        calls["n"] += 1
        raise ConnectionError("瞬断")

    monkeypatch.setattr(ms, "_request_json", flaky)
    ms._fetch_board_stock_flows(["BK0475"])
    ms._fetch_board_stock_flows(["BK0475"])
    # 未拉黑：每轮照常尝试；本轮内对瞬断共请求 3 次。
    assert calls["n"] == 6
    assert ms._unservable_boards == set()
