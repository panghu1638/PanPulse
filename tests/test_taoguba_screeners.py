"""淘股吧蒸馏四选股器测试（#26/#27/#28/#29，规则见各自模块 docstring）。"""
from __future__ import annotations

import pytest

import alive_stock_screener as alive
import node_2to3_screener as node
import old_cycle_pullback_screener as old
import turning_first_board_screener as tfb


def stock(symbol="600001", name="甲", streak=1, first="10:45", opens=0,
          turnover=8.0, industry="传媒", seal=5.0, mv=50.0, amount=5.0):
    return {"symbol": symbol, "ts_code": f"{symbol}.SH", "name": name,
            "streak": streak, "first_limit_time": first,
            "open_count": opens, "turnover_pct": turnover,
            "industry": industry, "board_display": industry,
            "sealed_amount_yi": seal, "float_mv_yi": mv, "amount_yi": amount,
            "price": 10.0}


def full_pool(extra: list[dict] | None = None) -> list[dict]:
    """情绪门通过的标准池：45家 + 最高5板。"""
    pool = [stock(f"6009{i:02d}", f"填充{i}", streak=1) for i in range(43)]
    pool.append(stock("600001", "高度", streak=5))
    pool.append(stock("600002", "乙", streak=2))
    return pool + (extra or [])


class TestTurningFirstBoard:
    def test_turning_day_picks_first_boards_only(self):
        pool = [stock("600001", "首板甲", streak=1),
                stock("600002", "二板乙", streak=2),
                stock("600003", "一字弃", streak=1, first="09:20")]
        scan = tfb.scan_turning_first_boards("2026-10-17", pool, True, "ice_warm")
        assert scan["gate"]["ok"] and scan["gate"]["turn_type"] == "ice_warm"
        syms = [p["symbol"] for p in scan["picks"]]
        assert syms == ["600001"]  # 二板不入；一字开盘弃铁律

    def test_non_turning_day_no_picks(self):
        scan = tfb.scan_turning_first_boards("2026-10-17", full_pool(), False, "")
        assert not scan["gate"]["ok"]
        assert "非转折窗口日" in scan["gate"]["reason"]
        assert scan["picks"] == []


class TestNode2to3:
    def test_selects_2board_quality(self):
        pool = full_pool([
            stock("600100", "好二板", streak=2, first="09:40", turnover=10.0, industry="传媒"),
            stock("600101", "差换手", streak=2, turnover=30.0),      # 换手超20%爆量
            stock("600102", "开板多", streak=2, opens=3),             # 开板>2
            stock("600103", "孤板", streak=2, industry="冷门独苗"),   # 题材聚集<2
            stock("300104", "创业弃", streak=2),                      # 30开头弃
        ])
        scan = node.select_2to3_nodes(pool)
        assert scan["gate"]["ok"]
        syms = {p["symbol"] for p in scan["picks"]}
        # 600100 质量达标；600002(full_pool 自带的传媒二板，聚集足)也入选；
        # 600101-104 与 300104 全被质量条件筛掉
        assert syms == {"600100", "600002"}

    def test_2board_needs_cluster(self):
        # 池里 600002(传媒)+600100(传媒)=聚集2家 → 都可选
        pool = full_pool([stock("600100", "同题二板", streak=2, industry="传媒")])
        scan = node.select_2to3_nodes(pool)
        assert {p["symbol"] for p in scan["picks"]} == {"600002", "600100"}

    def test_gate_cold_market(self):
        pool = [stock(f"6009{i:02d}", streak=1) for i in range(30)]  # 30家最高1板
        scan = node.select_2to3_nodes(pool)
        assert not scan["gate"]["ok"]
        assert "冰点/退潮" in scan["gate"]["reason"]

    def test_reject_reasons_breakdown(self):
        """零票时死因分布可辨：无候选 vs 全灭于质量门（2026-10-20 审查拍板）。"""
        pool = full_pool([
            stock("600101", "差换手", streak=2, turnover=30.0),
            stock("600102", "开板多", streak=2, opens=3),
            stock("600103", "孤板", streak=2, industry="冷门独苗"),
            stock("300104", "创业弃", streak=2),
            stock("600105", "一字弃", streak=2, first="09:20"),
        ])
        scan = node.select_2to3_nodes(pool)
        r = scan["reject_reasons"]
        assert r["换手带外[5~20]"] == 1
        assert r["开板>2"] == 1
        assert r["题材聚集<2"] >= 1
        assert r["创业/科创"] == 1
        assert r["一字/无首封"] == 1
        # candidates = 存活 + 全部死因之和（非 2 板不计）
        assert scan["candidates"] == len(scan["picks"]) + sum(r.values())
        # 全灭零出票时 candidates 仍可辨（这正是本统计的使命）
        empty = node.select_2to3_nodes([
            stock(f"6009{i:02d}", streak=1) for i in range(43)]
            + [stock("600001", "高度", streak=5),
               stock("600101", "孤灭", streak=2, industry="独门")])
        assert empty["picks"] == [] and empty["candidates"] == 1


class TestOldCyclePullback:
    def _prev_pool(self):
        return [stock("600001", "前排甲", streak=4, industry="农业"),
                stock("600002", "后排乙", streak=1, industry="传媒")]

    def test_divergence_env_and_pullback_band(self):
        old_sectors = {"农业": "主动撤退"}
        pct = {"600001.SH": -5.0, "600002.SZ": -5.0}
        scan = old.select_old_cycle_pullbacks(self._prev_pool(), old_sectors, pct, -1.64)
        assert scan["gate"]["ok"]
        assert [p["symbol"] for p in scan["picks"]] == ["600001"]  # 只回捞老周期板块票

    def test_pct_map_uses_exchange_qualified_ts_code(self):
        scan = old.select_old_cycle_pullbacks(
            self._prev_pool(), {"农业": "退"}, {"600001.SH": -5.0}, -1.0,
        )
        assert [p["symbol"] for p in scan["picks"]] == ["600001"]

    def test_healthy_premium_no_picks(self):
        scan = old.select_old_cycle_pullbacks(self._prev_pool(), {"农业": "主动撤退"},
                                              {"600001": -5.0}, 1.5)
        assert not scan["gate"]["ok"]
        assert "生态健康" in scan["gate"]["reason"]

    def test_no_old_cycle_no_picks(self):
        scan = old.select_old_cycle_pullbacks(self._prev_pool(), {}, {}, -1.0)
        assert not scan["gate"]["ok"] and "无老周期" in scan["gate"]["reason"]

    def test_limit_down_excluded(self):
        scan = old.select_old_cycle_pullbacks(self._prev_pool(), {"农业": "退"},
                                              {"600001.SH": -9.5}, -1.0)
        assert scan["picks"] == []  # 近跌停=补跌潮恶化不接

    def test_not_falling_excluded(self):
        scan = old.select_old_cycle_pullbacks(self._prev_pool(), {"农业": "退"},
                                              {"600001.SH": 2.0}, -1.0)
        assert scan["picks"] == []  # 今日没回落不是回捞位


class TestAliveStock:
    def test_cold_day_picks_sealed_early(self):
        # 退潮池：30家最高1板（情绪门取反才出票）
        pool = [stock(f"6009{i:02d}", streak=1) for i in range(30)]
        pool += [
            stock("600100", "活口甲", streak=1, first="09:40", opens=0, turnover=8.0, industry="食品"),
            stock("600101", "开过板", first="09:40", opens=1),   # 开板≠封死
            stock("600102", "尾盘偷", first="14:00", opens=0),   # >10:30 非主动
            stock("600103", "爆量", first="09:40", turnover=25.0),  # 换手>15
        ]
        scan = alive.select_alive_stocks(pool)
        assert scan["gate"]["ok"] and "退潮" not in scan["gate"]["reason"]
        assert [p["symbol"] for p in scan["picks"]] == ["600100"]

    def test_normal_day_no_picks(self):
        scan = alive.select_alive_stocks(full_pool())
        assert not scan["gate"]["ok"]
        assert "该弱不弱" in scan["gate"]["reason"] or "不适用" in scan["gate"]["reason"]

    def test_yizi_alive_flagged_but_excluded_from_picks_in_sync(self):
        pool = [stock(f"6009{i:02d}", streak=1) for i in range(30)]
        pool.append(stock("600100", "一字活口", first="09:20", opens=0))
        scan = alive.select_alive_stocks(pool)
        assert scan["picks"][0]["is_yizi"] is True  # 最强形态排最前
