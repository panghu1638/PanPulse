"""OpenClaw 盘中轻量只读简报 + opening_signals 降级兜底 + 5 闸 as-of 截断单测（2026-12-08 P1）。"""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import db  # noqa: E402
import intraday_reversal_unlock as iru  # noqa: E402
import openclaw_brief as ob  # noqa: E402
import opening_signals as osig  # noqa: E402

_CN_TZ = ZoneInfo("Asia/Shanghai")


def _at(date_str: str, hhmm: str) -> datetime:
    return datetime.strptime(f"{date_str} {hhmm}", "%Y-%m-%d %H:%M").replace(tzinfo=_CN_TZ)


def test_openclaw_brief_assembles_compact_single_source_payload(tmp_path):
    db_file = tmp_path / "brief.db"
    conn = sqlite3.connect(db_file)
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE market_sector_snapshots ("
        "trade_date TEXT, source TEXT, snapshot_key TEXT, payload TEXT)"
    )
    snap_1130 = json.dumps({
        "trade_date": "2026-12-08",
        "stock_level": {
            "market": {
                "tier_method": "ths_market_v1",
                "market_breadth": {
                    "source": "ths_full_market",
                    "up_count": 4820,
                    "down_count": 620,
                    "flat_count": 90,
                    "total_count": 5530,
                    "up_ratio_pct": 87.2,
                    "median_pct_chg": 1.65,
                    "captured_at": "2026-12-08 11:30",
                },
            }
        },
    })
    snap_1500 = json.dumps({
        "trade_date": "2026-12-08",
        "stock_level": {
            "market": {
                "tier_method": "ths_market_v1",
                "market_breadth": {
                    "source": "ths_full_market",
                    "up_count": 5200,
                    "down_count": 300,
                    "flat_count": 30,
                    "total_count": 5530,
                    "up_ratio_pct": 94.0,
                    "median_pct_chg": 2.40,
                    "captured_at": "2026-12-08 15:00",
                },
            }
        },
    })
    conn.execute(
        "INSERT INTO market_sector_snapshots VALUES ('2026-12-08','eastmoney_sector_fund_flow','2026-12-08 11:30',?)",
        (snap_1130,),
    )
    conn.execute(
        "INSERT INTO market_sector_snapshots VALUES ('2026-12-08','eastmoney_sector_fund_flow','2026-12-08 15:00',?)",
        (snap_1500,),
    )
    conn.commit()
    conn.close()

    def _conn():
        c = sqlite3.connect(db_file)
        c.row_factory = sqlite3.Row
        return c

    fake_trends = {
        "trade_date": "2026-12-08",
        "degraded": False,
        "style_spread": {
            "small_code": "000852.SH",
            "large_code": "000016.SH",
            "small_pct": 3.26,
            "large_pct": -0.06,
            "spread_pct": 3.32,
            "regime": "small_lead",
            "label": "小盘题材占优",
        },
    }
    fake_prem = {
        "status": "ok",
        "source": "live_quotes",
        "prev_count": 51,
        "sampled": 51,
        "avg_pct": 3.51,
        "median_pct": 3.02,
        "red_ratio_pct": 76.5,
        "lianban_count": 10,
        "lianban_avg_pct": 5.21,
        "big_loss_count": 1,
        "tone": "strong",
        "label": "接力吃肉",
    }
    fake_unlock = {
        "status": "ok",
        "in_retreat_context": True,
        "prev_phase": "退潮",
        "stage": "unlocked",
        "stage_label": "五闸全通 · 允许1/6轻仓试错",
        "passed_count": 5,
        "total_gates": 5,
        "unlocked": True,
        "trial_cap_pct": 16.7,
        "first_unlock_at": "10:50",
        "revoked_at": None,
        "revoke_reason": None,
        "headline": "五闸全通 · 解锁 1/6（16.7%）轻仓试错主线核心",
        "empirical_note": {"status": "validating", "sample_days": 20, "target_days": 50},
    }

    with (
        mock.patch.object(ob, "get_conn", side_effect=_conn),
        mock.patch("tushare_client.resolve_calendar_trade_date", return_value="20261208"),
        mock.patch("index_trends.get_index_trends", return_value=fake_trends),
        mock.patch("opening_signals.get_prev_limit_premium_fast", return_value=fake_prem),
        mock.patch(
            "intraday_reversal_unlock.build_intraday_reversal_unlock",
            return_value=fake_unlock,
        ) as mock_unlock,
    ):
        res = ob.build_openclaw_intraday_brief(
            date="2026-12-08",
            cutoff="11:30",
            now=_at("2026-12-08", "12:50"),
        )

    assert res["status"] == "ok"
    assert res["is_trading_day"] is True
    assert res["as_of_hhmm"] == "11:30"
    # cutoff=11:30 严格截断，不读 15:00 未来数据
    assert res["market_breadth"]["up_ratio_pct"] == 87.2
    assert res["market_breadth"]["median_pct_chg"] == 1.65
    assert res["style_spread"]["spread_pct"] == 3.32
    assert res["prev_limit_premium"]["avg_pct"] == 3.51
    assert res["reversal_unlock"]["unlocked"] is True
    assert res["reversal_unlock"]["first_unlock_at"] == "10:50"
    # 只读严禁 persist_ledger=True
    mock_unlock.assert_called_once()
    assert mock_unlock.call_args.kwargs["persist_ledger"] is False
    # 总负载精简 <= 2.5KB
    raw_bytes = len(json.dumps(res, ensure_ascii=False).encode("utf-8"))
    assert raw_bytes <= 2500, f"payload too large: {raw_bytes} bytes"
    assert "📈 风格/广度：" in res["style_breadth_line"]
    assert "中位数 +1.65%" in res["style_breadth_line"]
    assert "剪刀差 +3.32%" in res["style_breadth_line"]
    assert "🔥 昨板溢价：" in res["prev_limit_line"]


def test_openclaw_brief_fail_closed_and_holiday_flag():
    with (
        mock.patch("tushare_client.resolve_calendar_trade_date", return_value="20260930"),
        mock.patch("index_trends.get_index_trends", return_value={"trade_date": "2026-09-30", "style_spread": {"spread_pct": 1.2}}),
        mock.patch("opening_signals.get_prev_limit_premium_fast", return_value={"status": "unavailable", "reason": "pre_open"}),
        mock.patch("intraday_reversal_unlock.build_intraday_reversal_unlock", side_effect=RuntimeError("boom")),
        mock.patch.object(ob, "_load_market_breadth_brief", return_value={"status": "unavailable", "line": "全市场广度缺档"}),
    ):
        res = ob.build_openclaw_intraday_brief(
            date="2026-10-01",
            now=_at("2026-10-01", "09:40"),
        )

    # 国庆节（工作日休市）必须返回 is_trading_day=False
    assert res["is_trading_day"] is False
    # 跨日 style_spread 必须判 unavailable，不能拿 09-30 冒充 10-01
    assert res["style_spread"]["status"] == "unavailable"
    assert res["style_spread"]["reason"] == "trade_date_mismatch"
    assert res["reversal_unlock"]["status"] == "degraded"
    assert res["prev_limit_premium"]["status"] == "unavailable"
    assert "缺档" in res["style_breadth_line"]
    assert "缺档" in res["prev_limit_line"]


def test_reversal_unlock_clamps_post_close_wall_clock_and_sanitizes_future_ledger():
    # 模拟台账中存在 14:10 午后证伪与 18:37 脏首通时刻，验证 cutoff=11:30 不泄漏未来状态
    dirty_ledger = {
        "stage": "revoked",
        "first_unlock_at": "18:37",
        "revoked_at": "14:10",
        "revoke_reason": "午后回吐",
    }
    captured = {}

    def fake_classify(**kwargs):
        captured.update(kwargs)
        return {
            "status": "ok",
            "trade_date": kwargs["trade_date"],
            "is_today_live": kwargs["is_today_live"],
            "as_of_hhmm": kwargs["cutoff_hhmm"],
            "in_retreat_context": True,
            "stage": "unlocked",
            "unlocked": True,
            "metrics": {},
        }

    with (
        mock.patch.object(iru, "_prev_day_phase_from_db", return_value=("退潮", 1)),
        mock.patch.object(iru, "_read_ledger_row", return_value=dirty_ledger),
        mock.patch.object(iru, "_tier_points_from_db", return_value=[{"bucket": "11:30"}]),
        mock.patch("fund_feedback._indexes_for", return_value=[]),
        mock.patch("fund_feedback._limit_snapshot", return_value={}),
        mock.patch.object(iru, "_breadth_for_unlock", return_value=None),
        mock.patch.object(iru, "_limit_down_count_from_snapshot", return_value=None),
        mock.patch.object(iru, "_sector_snapshot_for", return_value=None),
        mock.patch.object(iru, "_full_market_breadth_from_db", return_value=None),
        mock.patch.object(iru, "classify_intraday_reversal_unlock", side_effect=fake_classify),
    ):
        iru.build_intraday_reversal_unlock(
            trade_date="2026-12-08",
            now=_at("2026-12-08", "18:37"),
            cutoff_hhmm="11:30",
            persist_ledger=False,
        )
        assert captured["cutoff_hhmm"] == "11:30"
        assert captured["prior_ledger"]["revoked_at"] == ""
        assert captured["prior_ledger"]["first_unlock_at"] == ""
        assert captured["prior_ledger"]["stage"] == "watching"

        # 无 cutoff 但在 18:37 盘后调用，默认 cutoff 必须夹紧到 15:00
        iru.build_intraday_reversal_unlock(
            trade_date="2026-12-08",
            now=_at("2026-12-08", "18:37"),
            cutoff_hhmm=None,
            persist_ledger=False,
        )
        assert captured["cutoff_hhmm"] == "15:00"


def test_prev_limit_pool_resilient_fallback_to_local_snapshot():
    local_pool = {"stocks": [{"symbol": "000001", "ts_code": "000001.SZ", "streak": 2}]}
    with (
        mock.patch("tushare_client.get_market_limit_pool", side_effect=RuntimeError("tushare_down")),
        mock.patch("limit_pool_snapshots.get_latest_bucket_pool", return_value=local_pool),
    ):
        res = osig._fetch_prev_limit_pool_resilient("2026-12-07")
    assert res == local_pool
