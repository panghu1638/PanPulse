"""连板溢价日指标测试（10-17 下杀蒸馏 #1 增量）。

口径（观浪生每日复盘栏目）：
- next_day_premium_pct = 昨日涨停股今日平均涨幅（全体口径，已有）
- lianban_premium_pct  = 昨日连板股（lbc≥2）今日平均涨幅（本次新增细分）
两值同负 = 高位接力生态坏死，是最强退潮信号之一。
"""
from __future__ import annotations

import sqlite3

import pytest

import market_pulse
import tushare_client as tc


def _pool_item(code: str, lbc: int = 1) -> dict:
    return {"c": code, "lbc": lbc, "n": f"股票{code}", "hybk": "测试", "amount": 1e8}


@pytest.fixture()
def relay_env(monkeypatch):
    """构造两日涨停池 + 当日全市场涨跌幅帧。"""
    prev_pool = [
        _pool_item("600001", lbc=1),  # 昨首板
        _pool_item("600002", lbc=3),  # 昨3连板
        _pool_item("600003", lbc=2),  # 昨2连板
        _pool_item("600004", lbc=1),  # 昨首板
    ]
    curr_pool = [_pool_item("600002", lbc=4), _pool_item("600005", lbc=1)]
    down_pool: list[dict] = []
    pools = {
        ("20261017", "up"): {"count": len(curr_pool), "pool": curr_pool},
        ("20261016", "up"): {"count": len(prev_pool), "pool": prev_pool},
        ("20261017", "down"): {"count": 0, "pool": down_pool},
        ("20261016", "down"): {"count": 0, "pool": down_pool},
    }
    monkeypatch.setattr(tc, "_get_eastmoney_limit_pool",
                        lambda td, d: pools[(td, d)])
    monkeypatch.setattr(tc, "_cache_get", lambda key: None)
    monkeypatch.setattr(tc, "_cache_set", lambda key, value, ttl=None: None)

    import pandas as pd

    daily = pd.DataFrame({
        "ts_code": [
            "600001.SH", "600002.SH", "600003.SH", "600004.SH",
            "600005.SH", "600006.SH",
        ],
        "pct_chg": [5.0, -2.0, -4.0, 1.0, 9.9, 3.0],
    })
    return {"daily": daily, "prev_pool": prev_pool}


class TestRelayLianbanPremium:
    def test_lianban_subset_mean(self, relay_env):
        relay = tc._get_short_term_relay(
            "20261017", "20261016", relay_env["daily"], limit_down=5,
        )
        # 全体：昨4只今涨幅 5/-2/-4/1 → 均值 0.0
        assert relay["next_day_premium_pct"] == 0.0
        assert relay["premium_sample_count"] == 4
        # 连板细分：昨 lbc≥2 两只（600002=-2, 600003=-4）→ 均值 -3.0
        assert relay["lianban_premium_pct"] == -3.0
        assert relay["lianban_sample_count"] == 2

    def test_no_lianban_yesterday_gives_none(self, monkeypatch):
        import pandas as pd

        prev_pool = [_pool_item("600001", lbc=1)]
        curr_pool = [_pool_item("600001", lbc=2)]
        pools = {
            ("20261017", "up"): {"count": 1, "pool": curr_pool},
            ("20261016", "up"): {"count": 1, "pool": prev_pool},
            ("20261017", "down"): {"count": 0, "pool": []},
            ("20261016", "down"): {"count": 0, "pool": []},
        }
        monkeypatch.setattr(tc, "_get_eastmoney_limit_pool",
                            lambda td, d: pools[(td, d)])
        monkeypatch.setattr(tc, "_cache_get", lambda key: None)
        monkeypatch.setattr(tc, "_cache_set", lambda key, value, ttl=None: None)
        daily = pd.DataFrame({"ts_code": ["600001.SH"], "pct_chg": [10.0]})
        relay = tc._get_short_term_relay("20261017", "20261016", daily, limit_down=0)
        assert relay["lianban_premium_pct"] is None
        assert relay["lianban_sample_count"] == 0
        assert relay["next_day_premium_pct"] == 10.0


class TestPulseMigrationAndPersist:
    def test_legacy_table_gets_lianban_columns(self, monkeypatch, tmp_path):
        """老库迁移：缺列的 market_pulse_history 被 ensure 自动 ALTER 补列。"""
        db_path = tmp_path / "legacy.db"
        conn = sqlite3.connect(db_path)
        conn.execute(
            """CREATE TABLE market_pulse_history (
                trade_date TEXT PRIMARY KEY, up INTEGER, flat INTEGER, down INTEGER,
                amount_yi REAL, amount_percentile REAL, limit_up INTEGER,
                limit_down INTEGER, highest_board INTEGER, multi_board_count INTEGER,
                previous_limit_up_count INTEGER, promoted_count INTEGER,
                promotion_rate REAL, next_day_premium_pct REAL,
                premium_sample_count INTEGER, operation_score INTEGER,
                phase TEXT, phase_source TEXT, plan_permission TEXT, plan_label TEXT,
                plan_max_position_pct INTEGER, plan_source TEXT, data_source TEXT,
                updated_at TEXT
            )"""
        )
        conn.commit()
        conn.close()

        import db as db_mod

        monkeypatch.setattr(db_mod, "DB_PATH", str(db_path))
        monkeypatch.setattr(market_pulse, "db_get_conn",
                            lambda: sqlite3.connect(str(db_path)))
        market_pulse._ensure_storage()
        check = sqlite3.connect(str(db_path))
        cols = {r[1] for r in check.execute("PRAGMA table_info(market_pulse_history)")}
        check.close()
        assert {"lianban_premium_pct", "lianban_sample_count"} <= cols

    def test_upsert_and_read_roundtrip(self, monkeypatch, tmp_path):
        db_path = tmp_path / "fresh.db"
        import db as db_mod

        monkeypatch.setattr(db_mod, "DB_PATH", str(db_path))
        monkeypatch.setattr(market_pulse, "db_get_conn",
                            lambda: sqlite3.connect(str(db_path)))
        row = {
            "trade_date": "2026-10-17", "up": 3000, "flat": 500, "down": 1500,
            "amount_yi": 18000.0, "amount_percentile": 60.0, "limit_up": 69,
            "limit_down": 11, "highest_board": 11, "multi_board_count": 18,
            "previous_limit_up_count": 36, "promoted_count": 6,
            "promotion_rate": 16.7, "next_day_premium_pct": -1.64,
            "premium_sample_count": 36,
            "lianban_premium_pct": -3.21, "lianban_sample_count": 12,
            "operation_score": 45, "phase": "混沌期", "phase_source": "estimated",
            "plan_permission": "observe", "plan_label": "观察",
            "plan_max_position_pct": 30, "plan_source": "backfill",
            "data_source": "test",
        }
        market_pulse._upsert_row(row)
        rows = market_pulse._read_rows(["2026-10-17"])
        assert rows["2026-10-17"]["lianban_premium_pct"] == -3.21
        assert rows["2026-10-17"]["lianban_sample_count"] == 12
        assert rows["2026-10-17"]["next_day_premium_pct"] == -1.64
