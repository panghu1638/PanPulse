"""转折窗口首板观察池测试（规则 design.md §2 固化；修正案1/2/3 落实验证）。"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

import turning_point_pool as tpp

BACKEND = Path(__file__).resolve().parent.parent / "backend"


def pulse_row(up=3000, flat=500, down=2000, highest=5, limit_up=60, promotion_rate=30.0):
    return {"up": up, "flat": flat, "down": down, "highest_board": highest,
            "limit_up": limit_up, "promotion_rate": promotion_rate}


# ---------------- 规则边界 ----------------

class TestClassifyTurn:
    def _factors_visible(self, factors):
        return factors

    def test_ice_warm_threshold_exact(self):
        # 昨日冰点(0.35 恰好等于阈值=冰点) + 今日回暖(0.50 恰好达标) + 炸板率达标 → 冰转暖
        prev = pulse_row(up=875, flat=500, down=1125)   # 875/2500 = 0.35
        today = pulse_row(up=1250, flat=500, down=750)  # 1250/2500 = 0.50
        is_t, ttype, factors = tpp._classify_turn(today, prev, 0.10)
        assert is_t and ttype == "ice_warm"
        assert factors["broken_gate_passed"] is True

    def test_two_ice(self):
        today = pulse_row(up=800, flat=400, down=1800)   # 0.267 冰点
        prev = pulse_row(up=700, flat=300, down=2000)    # 0.233 冰点
        is_t, ttype, _ = tpp._classify_turn(today, prev, 0.20)
        assert is_t and ttype == "two_ice"

    def test_resonant_up_requires_height_not_falling(self):
        prev = pulse_row(up=1500, flat=500, down=500, highest=6)
        today = pulse_row(up=1700, flat=400, down=400, highest=6)  # 0.68 且高度持平
        is_t, ttype, _ = tpp._classify_turn(today, prev, 0.10)
        assert is_t and ttype == "resonant_up"
        # 高度回落 → 不算共振强阳
        today2 = pulse_row(up=1700, flat=400, down=400, highest=5)
        is_t2, ttype2, _ = tpp._classify_turn(today2, prev, 0.10)
        assert not is_t2 and ttype2 == ""

    def test_resonant_up_ratio_boundary(self):
        prev = pulse_row(up=1500, flat=600, down=400, highest=5)
        today = pulse_row(up=1625, flat=500, down=375)  # 1625/2500 = 0.65 恰好达标
        is_t, ttype, _ = tpp._classify_turn(today, prev, 0.29)
        assert is_t and ttype == "resonant_up"

    def test_broken_rate_gate_blocks(self):
        # 共振强阳成立但炸板率 0.30 恰好不达标（规则是 < 0.30）→ 拦截
        prev = pulse_row(up=1500, flat=500, down=500, highest=5)
        today = pulse_row(up=1700, flat=400, down=400, highest=6)
        is_t, ttype, factors = tpp._classify_turn(today, prev, 0.30)
        assert not is_t
        assert factors["broken_gate_passed"] is False
        assert factors["turn_type_matched"] == "resonant_up"

    def test_missing_prev_breadth_skips(self):
        today = pulse_row()
        prev = {"up": None, "flat": None, "down": None, "highest_board": 5}
        is_t, ttype, factors = tpp._classify_turn(today, prev, 0.1)
        assert not is_t and factors["skip_reason"] == "breadth_missing"

    def test_missing_broken_rate_skips(self):
        prev, today = pulse_row(), pulse_row(up=1700, flat=400, down=400)
        is_t, ttype, factors = tpp._classify_turn(today, prev, None)
        assert not is_t and factors["skip_reason"] == "broken_rate_missing"


# ---------------- 存储 + 结算 + phase ----------------

@pytest.fixture()
def mem_db(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    tpp._ensure_tables(conn)

    class FakeConn:
        """兼容 closing() 与直接 execute 的代理：全部委托内存 sqlite 连接。"""
        def __init__(self, real):
            self._real = real

        def __getattr__(self, name):
            return getattr(self._real, name)

        def __enter__(self):
            return self._real

        def __exit__(self, *args):
            return False

        def close(self):
            pass  # 内存库不真关，供同 fixture 多测试共用

    monkeypatch.setattr(tpp, "get_conn", lambda: FakeConn(conn))
    return conn


class TestPoolAndSettlement:
    def test_turning_day_record_and_pool_fill(self, mem_db, monkeypatch):
        monkeypatch.setattr(
            tpp, "_pulse_rows",
            lambda dates: {
                "2026-10-16": pulse_row(up=875, flat=500, down=1125),
                "2026-10-17": pulse_row(up=1400, flat=400, down=700),
            },
        )
        monkeypatch.setattr(tpp, "_broken_rate", lambda td: 0.12)
        monkeypatch.setattr(
            "tushare_client.get_market_limit_pool",
            lambda date_iso, direction="up", limit=1000: {
                "stocks": [
                    {"ts_code": "000001.SZ", "name": "平安A", "industry": "银行",
                     "streak": 1, "first_limit_time": "09:31", "open_pct": 2.1},
                    {"ts_code": "000002.SZ", "name": "万科A", "industry": "地产",
                     "streak": 3, "first_limit_time": "09:35", "open_pct": 1.0},
                ],
            },
        )
        import tushare_client as tc

        monkeypatch.setattr(
            tc, "_get_recent_trade_dates",
            lambda td, n: ["20261015", "20261016", "20261017"],
        )
        monkeypatch.setattr(tc, "_format_date", lambda td: f"{td[:4]}-{td[4:6]}-{td[6:]}")

        result = tpp.refresh_day("2026-10-17")
        assert result["status"] == "ok"
        assert result["is_turning"] and result["turn_type"] == "ice_warm"
        assert result["pool_size"] == 1  # 只入首板，3板万科不入

        rows = mem_db.execute(
            "SELECT ts_code, outcome FROM turning_point_pool"
        ).fetchall()
        assert len(rows) == 1 and rows[0]["ts_code"] == "000001.SZ"
        assert rows[0]["outcome"] == "pending"

    def test_settlement_promoted_and_failed(self, mem_db, monkeypatch):
        mem_db.execute(
            "INSERT INTO turning_point_days VALUES ('2026-10-16',1,'ice_warm',1,'{}','x')"
        )
        mem_db.execute(
            "INSERT INTO turning_point_pool (trade_date, ts_code, name, industry) VALUES "
            "('2026-10-16','000001.SZ','甲','银行'),('2026-10-16','000002.SZ','乙','地产')"
        )
        mem_db.commit()
        import tushare_client as tc

        monkeypatch.setattr(
            tc, "_get_recent_trade_dates",
            lambda td, n: ["20261016", "20261019", "20261020"],
        )
        monkeypatch.setattr(tc, "_format_date", lambda td: f"{td[:4]}-{td[4:6]}-{td[6:]}")
        monkeypatch.setattr(
            "tushare_client.get_market_limit_pool",
            lambda date_iso, direction="up", limit=1000: {
                "stocks": [{"ts_code": "000001.SZ", "streak": 2}],
            },
        )
        settled = tpp._settle_pending(mem_db)
        assert settled == 2
        outcomes = dict(mem_db.execute(
            "SELECT ts_code, outcome FROM turning_point_pool"
        ).fetchall())
        assert outcomes["000001.SZ"] == "promoted"
        assert outcomes["000002.SZ"] == "failed"  # 次日池非空但不在 → failed

    def test_settlement_empty_next_pool_keeps_pending(self, mem_db, monkeypatch):
        mem_db.execute(
            "INSERT INTO turning_point_pool (trade_date, ts_code) VALUES ('2026-10-16','000001.SZ')"
        )
        mem_db.commit()
        import tushare_client as tc

        monkeypatch.setattr(
            tc, "_get_recent_trade_dates",
            lambda td, n: ["20261016", "20261019", "20261020"],
        )
        monkeypatch.setattr(tc, "_format_date", lambda td: f"{td[:4]}-{td[4:6]}-{td[6:]}")
        monkeypatch.setattr(
            "tushare_client.get_market_limit_pool",
            lambda date_iso, direction="up", limit=1000: {"stocks": []},
        )
        assert tpp._settle_pending(mem_db) == 0
        assert mem_db.execute(
            "SELECT outcome FROM turning_point_pool"
        ).fetchone()[0] == "pending"


class TestPhaseGates:
    """修正案3：攒样本期/统计期两态。"""

    @pytest.fixture(autouse=True)
    def _offline_calendar(self, monkeypatch):
        # get_pool_view 先解析交易日历（Tushare trade_cal），测试只验相位口径，日历按入参直通
        import tushare_client as tc
        monkeypatch.setattr(tc, "resolve_calendar_trade_date", lambda d=None: d.replace("-", ""))

    def test_collecting_phase_hides_pct(self, mem_db, monkeypatch):
        # 19 个转折日（< 20）：collecting，pool_promotion_pct 必须 null
        for i in range(19):
            d = f"2026-09-{i+1:02d}"
            mem_db.execute(
                "INSERT INTO turning_point_days VALUES (?,1,'ice_warm',1,'{}','x')", (d,)
            )
            mem_db.execute(
                "INSERT INTO turning_point_pool (trade_date, ts_code, outcome) VALUES "
                f"('{d}','000001.SZ','promoted'),('{d}','000002.SZ','failed')"
            )
        mem_db.commit()
        monkeypatch.setattr(tpp, "refresh_day", lambda d: {"status": "ok"})
        view = tpp.get_pool_view("2026-09-19")
        assert view["phase"] == "collecting"
        assert view["turning_day_count"] == 19
        assert view["pool_promotion_pct"] is None  # 小样本不出结论
        assert view["baseline_promotion_pct"] is None

    def test_statistical_phase_at_20(self, mem_db, monkeypatch):
        for i in range(20):
            d = f"2026-09-{i+1:02d}"
            mem_db.execute(
                "INSERT INTO turning_point_days VALUES (?,1,'ice_warm',1,'{}','x')", (d,)
            )
            mem_db.execute(
                "INSERT INTO turning_point_pool (trade_date, ts_code, outcome) VALUES "
                f"('{d}','000001.SZ','promoted'),('{d}','000002.SZ','failed')"
            )
        mem_db.commit()
        monkeypatch.setattr(tpp, "refresh_day", lambda d: {"status": "ok"})
        monkeypatch.setattr(tpp, "_settle_pending", lambda conn: 0)
        monkeypatch.setattr(
            tpp, "_pulse_rows",
            lambda dates: {d: pulse_row(promotion_rate=32.0) for d in dates},
        )
        view = tpp.get_pool_view("2026-09-20")
        assert view["phase"] == "statistical"
        assert view["turning_day_count"] == 20
        assert view["pool_promotion_pct"] == 50.0  # 20日全量评估
        assert view["baseline_promotion_pct"] == 32.0

    def test_rule_version_bump_forces_recompute(self, mem_db, monkeypatch):
        mem_db.execute(
            "INSERT INTO turning_point_days VALUES ('2026-10-17',1,'ice_warm',0,'{}','x')"
        )
        mem_db.commit()
        called = []
        monkeypatch.setattr(tpp, "refresh_day", lambda d: called.append(d))
        tpp.get_pool_view.__wrapped__ if hasattr(tpp.get_pool_view, "__wrapped__") else None
        # 直接走视图：旧版本(0) != RULE_VERSION → 触发重判
        import tushare_client as tc

        monkeypatch.setattr(
            tc, "resolve_calendar_trade_date", lambda d=None: "20261017"
        )
        monkeypatch.setattr(tc, "_format_date", lambda td: f"{td[:4]}-{td[4:6]}-{td[6:]}")
        tpp.get_pool_view("2026-10-17")
        assert called == ["2026-10-17"]


class TestFactorsExplainability:
    def test_factors_contain_thresholds(self):
        _, _, factors = tpp._classify_turn(pulse_row(), pulse_row(), 0.1)
        dumped = json.dumps(factors)
        assert "ice_up_ratio_max" in dumped
        assert factors["thresholds"]["broken_rate_max"] == 0.30
        assert factors["thresholds"]["warm_up_ratio_min"] == 0.50
