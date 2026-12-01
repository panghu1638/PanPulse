"""signal_screener 单测：X_44/X_45 指标穿越检测（算法已迁 stock_indicators）+ 错峰调度。

X_44 底部反转选股系统 2026-09-02 移除：bottom 同步类测试随之删除。
"""
import asyncio
import sys
import unittest
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import screener_api  # noqa: E402
import signal_screener  # noqa: E402
from screener_base import ScanDataUnavailable, compact_to_iso  # noqa: E402
from stock_indicators import compute_indicator  # noqa: E402


def _df(closes, opens=None, highs=None, lows=None, start="2026-06-01"):
    n = len(closes)
    opens = opens or closes[:]
    highs = highs or [max(closes[i], opens[i]) + 0.2 for i in range(n)]
    lows = lows or [min(closes[i], opens[i]) - 0.2 for i in range(n)]
    dates = pd.date_range(start, periods=n, freq="B").strftime("%Y-%m-%d")
    return pd.DataFrame({"date": dates, "open": opens, "high": highs, "low": lows, "close": closes})


class ComputeIndicatorTests(unittest.TestCase):
    def test_buy_fires_on_strong_reversal(self):
        # 30 根平盘后连续强势上攻 → X_4 上穿 X_3，应至少触发一次买入
        closes = [10.0] * 30 + [10.6, 11.3, 12.1, 13.0, 14.0]
        opens = [10.0] * 30 + [10.0, 10.6, 11.3, 12.1, 13.0]   # 跳空阳线
        out = compute_indicator(_df(closes, opens))
        self.assertTrue(bool(out["buy"].any()), "强势反转应触发买入信号")
        self.assertGreaterEqual(int(out["buy"].sum()), 1)

    def test_no_buy_in_steady_decline(self):
        # 单调下跌：X_4 始终在 X_3 下方，不应有买入信号
        closes = [14.0 - 0.2 * i for i in range(45)]
        opens = [c + 0.1 for c in closes]                    # 阴线
        out = compute_indicator(_df(closes, opens))
        self.assertEqual(int(out["buy"].sum()), 0, "单调下跌不应触发买入")

    def test_support_resistance_levels(self):
        # 支撑=前10日最低（低点须落在近10日内）、前高=HHV(H,120)（需≥120根）
        closes = [10.0] * 115 + [9.0, 9.6, 10.2, 10.5, 10.5, 10.5, 10.5, 10.5, 10.5, 10.5]
        out = compute_indicator(_df(closes))
        last = out.iloc[-1]
        self.assertLessEqual(last["supp"], 9.0)             # 支撑 ≤ 近10日低点（含9.0那根）
        self.assertGreaterEqual(last["phigh"], 10.5)        # 前高 ≥ 窗口最高

    def test_trend_line_is_ma_blend(self):
        # X_3 应介于近期最高与最低均线之间（混合均线，非单值）
        closes = [10 + i * 0.1 for i in range(40)]
        out = compute_indicator(_df(closes))
        self.assertTrue(out["X3"].notna().iloc[-1])
        # 上升序列中收盘应站上滞后的趋势线
        self.assertGreater(out.iloc[-1]["close"], out.iloc[-1]["X3"])


def test_legacy_signal_scan_route_is_removed():
    paths = {route.path for route in screener_api.router.routes}
    assert "/scan/sync" not in paths



def test_scan_schedule_staggers_by_start_time(monkeypatch):
    """错峰调度：未到起始时刻的扫描跳过；每个新交易日各扫描只跑一次。"""
    calls: list[str] = []
    monkeypatch.setattr(
        signal_screener,
        "_get_scan_schedule",
        lambda: [
            ("bottom", "底部反转", lambda c: calls.append("bottom") or {"date": compact_to_iso(c), "added": 1}, 15 * 60 + 40, False),
            ("trend_confirm", "趋势确立", lambda c: calls.append("trend_confirm") or {"date": compact_to_iso(c), "added": 2}, 16 * 60 + 10, False),
        ],
    )

    # 15:50: 底部反转已到点, 趋势确立还没到起始时刻 -> 只跑底部反转
    last = asyncio.run(
        signal_screener._run_due_scans(15 * 60 + 50, "20260804", "2026-08-04", {})
    )
    assert calls == ["bottom"]
    assert last == {"bottom": "2026-08-04"}

    # 16:30: 趋势确立到点; 底部反转今日已跑过不重复
    calls.clear()
    last = asyncio.run(
        signal_screener._run_due_scans(16 * 60 + 30, "20260804", "2026-08-04", last)
    )
    assert calls == ["trend_confirm"]
    assert last == {"bottom": "2026-08-04", "trend_confirm": "2026-08-04"}

    # 同日再调度: 都不重复
    calls.clear()
    last = asyncio.run(
        signal_screener._run_due_scans(17 * 60, "20260804", "2026-08-04", last)
    )
    assert calls == []


def test_probe_fallback_defers_index_dependent_scans(monkeypatch):
    """降级探针：指数日线未发布时，需指数的扫描挂起不记账，其余照跑。"""
    calls: list[str] = []
    monkeypatch.setattr(
        signal_screener,
        "_get_scan_schedule",
        lambda: [
            ("sector", "板块异动", lambda c: calls.append("sector") or {"date": compact_to_iso(c), "added": 1}, 15 * 60 + 50, False),
            ("trend_confirm", "趋势确立", lambda c: calls.append("trend_confirm") or {"date": compact_to_iso(c), "added": 2}, 17 * 60, True),
        ],
    )

    last = asyncio.run(
        signal_screener._run_due_scans(
            17 * 60 + 10, "20260901", "2026-09-01", {}, probe_fallback=True,
        )
    )
    assert calls == ["sector"]
    assert last == {"sector": "2026-09-01"}

    # 指数发布后（probe_fallback=False）同一轮补跑挂起的扫描
    calls.clear()
    last = asyncio.run(
        signal_screener._run_due_scans(
            17 * 60 + 15, "20260901", "2026-09-01", last,
        )
    )
    assert calls == ["trend_confirm"]
    assert last == {"sector": "2026-09-01", "trend_confirm": "2026-09-01"}


def test_stock_daily_published_probe(monkeypatch):
    """个股日线备用探针：有行=已发布并当日缓存；异常按未发布处理（等同等待）。"""
    import tushare_client as tc

    calls: list[str] = []

    class _FakeDF:
        def __init__(self, n):
            self._n = n

        def __len__(self):
            return self._n

    def fake_daily(**kwargs):
        calls.append(kwargs.get("trade_date"))
        return _FakeDF(3)

    monkeypatch.setattr(tc, "pro", type("P", (), {"daily": staticmethod(fake_daily)})())
    tc._stock_daily_published_cache.clear()

    assert tc.stock_daily_published("20260901") is True
    assert calls == ["20260901"]
    # 发布单调：当日缓存后不再重复全市场拉取
    assert tc.stock_daily_published("20260901") is True
    assert calls == ["20260901"]

    # 空结果=未发布，不缓存（发布后下一轮探针可翻正）
    def empty_daily(**kwargs):
        return _FakeDF(0)

    monkeypatch.setattr(tc, "pro", type("P", (), {"daily": staticmethod(empty_daily)})())
    assert tc.stock_daily_published("20260902") is False

    # 查询异常按未发布处理
    def boom_daily(**kwargs):
        raise RuntimeError("tushare 抖动")

    monkeypatch.setattr(tc, "pro", type("P", (), {"daily": staticmethod(boom_daily)})())
    assert tc.stock_daily_published("20260903") is False


def test_scan_failure_retries_next_tick(monkeypatch):
    """扫描失败不推进 last_runs，下轮重试（晚间发布的数据依赖此机制）。"""
    calls: list[str] = []

    def failing(_compact):
        calls.append("fail")
        raise ScanDataUnavailable("晚间榜数据未发布")

    monkeypatch.setattr(
        signal_screener, "_get_scan_schedule",
        lambda: [("trend_confirm", "趋势确立", failing, 17 * 60 + 30, True)],
    )
    last = asyncio.run(
        signal_screener._run_due_scans(18 * 60, "20260804", "2026-08-04", {})
    )
    assert last == {}
    assert calls == ["fail"]

    # 数据就绪后下轮成功
    def ok(_compact):
        calls.append("ok")
        return {"date": compact_to_iso(_compact), "added": 1}

    monkeypatch.setattr(
        signal_screener, "_get_scan_schedule",
        lambda: [("trend_confirm", "趋势确立", ok, 17 * 60 + 30, True)],
    )
    last = asyncio.run(
        signal_screener._run_due_scans(18 * 60, "20260804", "2026-08-04", last)
    )
    assert last == {"trend_confirm": "2026-08-04"}
    assert calls == ["fail", "ok"]


if __name__ == "__main__":
    unittest.main()
