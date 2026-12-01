"""Limit-pool live quote enrichment must be scoped to the live session."""
import sys
import unittest
from datetime import datetime as real_datetime
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import limit_pool_snapshots
import tushare_client as tc


class _FakeDateTime(real_datetime):
    @classmethod
    def now(cls, tz=None):
        return cls.now_value


POOL = {
    "count": 1,
    "pool": [{
        "c": "002041", "n": "登海种业", "hybk": "种植业", "m": 0,
        "p": 10230, "zdp": 10.0, "amount": 340000000.0,
        "fund": 17000000.0, "ltsz": 9000000000.0, "lbc": 1,
        "fbt": "092500", "lbt": "092500", "zbc": 0,
    }],
}


class LimitPoolLiveQuoteGateTests(unittest.TestCase):
    def run_pool(self, *, trade_date, is_open, now=None):
        live_quotes = Mock(return_value={"002041": {"open_pct": 1.2, "main_net_yi": 0.17}})
        _FakeDateTime.now_value = now or real_datetime(2026, 10, 1, 13, 30)
        with (
            patch.object(tc, "datetime", _FakeDateTime),
            patch.object(tc, "resolve_live_trade_date", return_value=trade_date),
            patch.object(tc, "_is_open_trade_day", return_value=is_open),
            patch.object(tc, "_get_eastmoney_limit_pool", return_value=POOL),
            patch.object(tc, "cognitive_industry", side_effect=lambda _symbol, industry, _date: industry),
            patch.object(tc, "_live_quote_map", live_quotes),
            patch.object(limit_pool_snapshots, "should_record", return_value=False),
        ):
            result = tc.get_market_limit_pool("2026-10-01", "up", 20)
        return result, live_quotes

    def test_holiday_fallback_does_not_retry_live_quotes(self):
        result, live_quotes = self.run_pool(trade_date="20260930", is_open=False)
        live_quotes.assert_not_called()
        self.assertNotIn("main_net_yi", result["stocks"][0])

    def test_current_trade_session_still_enriches_live_quotes(self):
        result, live_quotes = self.run_pool(trade_date="20261001", is_open=True)
        live_quotes.assert_called_once()
        self.assertEqual(result["stocks"][0]["main_net_yi"], 0.17)

    def test_after_15_00_suppresses_live_quote_enrichment(self):
        afternoon = real_datetime(2026, 10, 1, 15, 0)
        result, live_quotes = self.run_pool(
            trade_date="20261001", is_open=True, now=afternoon,
        )
        live_quotes.assert_not_called()
        self.assertNotIn("main_net_yi", result["stocks"][0])

    def test_live_pool_cache_ttl_is_intraday_50s_and_post_close_1h(self):
        intraday = real_datetime(2026, 10, 1, 15, 14)
        post_close = real_datetime(2026, 10, 1, 15, 15)
        with patch.object(tc, "datetime", _FakeDateTime):
            _FakeDateTime.now_value = intraday
            self.assertEqual(tc._live_pool_cache_ttl("20261001"), 50.0)
            _FakeDateTime.now_value = post_close
            self.assertEqual(tc._live_pool_cache_ttl("20261001"), 3600.0)
            self.assertEqual(tc._live_pool_cache_ttl("20260930"), float(tc.CACHE_TTL))


if __name__ == "__main__":
    unittest.main()
