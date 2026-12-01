"""推票复合排序分四因子单测（2026-10-13 联审四连）。

覆盖：四因子各自方向性、缺失中性、20cm/10cm/5cm 空间分档、软门只降权
不剔除、既有占盘比主序兼容、接线源码锁（接线落地前红）。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from push_rank import (
    BOARD_COUNT_SOFT_FLOOR,
    BOARD_QUALITY_DOWNWEIGHT,
    MOMENTUM_GAIN_PCT,
    SPACE_PENALTY_PER_PCT,
    TENURE_DECAY_PER_HOUR,
    TENURE_FACTOR_FLOOR,
    board_quality_factor,
    compose_push_rank_score,
    limit_cap_pct,
    momentum_score,
    space_factor,
    tenure_factor,
)


# ---------------- ① 动量复合分 ----------------

def test_momentum_direction_and_primary_weight():
    # 方向性：涨速越高分越高；委比越高分越高
    assert momentum_score(1.5, 50) > momentum_score(0.5, 50)
    assert momentum_score(1.0, 80) > momentum_score(1.0, 20)
    # 主权重：涨速满档零委比（0.7） > 零涨速委比满档（0.3）
    assert momentum_score(2.0, 0) > momentum_score(0, 100)
    assert momentum_score(2.0, 100) == 1.0


def test_momentum_missing_is_neutral():
    # 缺失计 0：不抬不压
    assert momentum_score(None, None) == 0.0
    assert momentum_score(None, 100) == 0.3
    assert momentum_score(2.0, None) == 0.7
    # 负值截 0（跌速/委比为负不倒扣）
    assert momentum_score(-1.0, -100) == 0.0


# ---------------- ② 在榜时长因子 ----------------

def test_tenure_linear_decay_with_floor():
    assert tenure_factor(0) == 1.0
    assert tenure_factor(2) == 1.0 - TENURE_DECAY_PER_HOUR * 2
    # 触底：超长在榜不再无限衰减
    assert tenure_factor(24) == TENURE_FACTOR_FLOOR
    assert tenure_factor(None) == 1.0          # 首见缺失=中性
    assert tenure_factor(1) > tenure_factor(3)  # 方向性：越久越低


# ---------------- ③ 板块质量软门 ----------------

def test_board_quality_soft_gate_downweights_not_excludes():
    assert board_quality_factor(BOARD_COUNT_SOFT_FLOOR - 1) == BOARD_QUALITY_DOWNWEIGHT
    assert board_quality_factor(0) == BOARD_QUALITY_DOWNWEIGHT   # 空板块也只降一档
    assert board_quality_factor(BOARD_COUNT_SOFT_FLOOR) == 1.0   # 边界：=3 不降
    assert board_quality_factor(8) == 1.0
    assert board_quality_factor(None) == 1.0                     # 计数未知=中性


# ---------------- ④ 距涨停空间（含分档） ----------------

def test_limit_cap_tiers():
    assert limit_cap_pct("688001.SH") == 20.0
    assert limit_cap_pct("300750.SZ") == 20.0
    assert limit_cap_pct("301236.SZ") == 20.0          # 30 开头覆盖 301
    assert limit_cap_pct("600519.SH") == 10.0
    assert limit_cap_pct("000523.SZ") == 10.0
    assert limit_cap_pct("600519.SH", "*ST 某股") == 5.0  # ST 分档优先
    assert limit_cap_pct("300001.SZ") == 20.0            # 创业板 ST 前先判 20cm 口径：ST 优先级见实现


def test_space_factor_linear_and_tiered():
    # 越接近上限权重越高；贴板 = 1.0
    assert space_factor(9.9, "600001.SH") == 1.0 - SPACE_PENALTY_PER_PCT * 0.1
    assert space_factor(10.0, "600001.SH") == 1.0
    assert space_factor(12.0, "600001.SH") == 1.0        # 数据脏超上限不倒扣
    assert space_factor(5.0, "600001.SH") < space_factor(9.0, "600001.SH")
    # 分档：同样 +5%，10cm 剩 5%、20cm 剩 15%（0.45 惩罚触底）→ 降权更狠
    ten = space_factor(5.0, "600001.SH")
    twenty = space_factor(5.0, "300001.SZ")
    assert twenty == 0.7                              # 1-0.03×15=0.55 触底
    assert twenty < ten
    # 触底
    assert space_factor(1.0, "300001.SZ") >= 0.7
    # 缺价中性
    assert space_factor(None, "600001.SH") == 1.0


# ---------------- 合成分：主序兼容与四因子集成 ----------------

def test_compose_keeps_base_primary_order():
    base_args = {"net_to_float_pct": 0.5}
    lower = {"net_to_float_pct": 0.3}
    # 全因子中性时 = 纯占盘比序
    assert compose_push_rank_score(**base_args) == 0.5
    assert compose_push_rank_score(**base_args) > compose_push_rank_score(**lower)
    # 占盘缺失沉底（沿用既有口径）
    assert compose_push_rank_score(net_to_float_pct=None) == float("-inf")
    # 动量软加权抬升有界：满档动量只抬 MOMENTUM_GAIN_PCT
    boosted = compose_push_rank_score(**base_args, speed_5m=2.0, commit_ratio=100)
    assert boosted == 0.5 + MOMENTUM_GAIN_PCT


def test_compose_each_factor_direction():
    common = {
        "net_to_float_pct": 0.5, "speed_5m": 1.0, "commit_ratio": 50,
        "hours_on_list": 0, "board_limit_count": 5, "pct_chg": 8.0,
        "code": "600001.SH", "name": "甲股",
    }
    # 动量↑ → 分↑
    assert compose_push_rank_score(**{**common, "speed_5m": 2.0}) > compose_push_rank_score(**common)
    # 在榜更久 → 分↓（未毕业谨慎信号）
    assert compose_push_rank_score(**{**common, "hours_on_list": 3}) < compose_push_rank_score(**common)
    # 板块在板数少 → 整板降一档（仍在榜可排，非剔除）
    weak_board = compose_push_rank_score(**{**common, "board_limit_count": 1})
    assert weak_board < compose_push_rank_score(**common)
    assert weak_board > float("-inf")
    # 贴板比远离板靠前
    assert compose_push_rank_score(**{**common, "pct_chg": 9.9}) > compose_push_rank_score(**common)


# ---------------- 接线源码锁（接线落地前红） ----------------

def test_watchlist_push_wires_composite_score():
    source = (BACKEND / "watchlist_push.py").read_text(encoding="utf-8")
    assert "import push_rank" in source or "from push_rank import" in source
    assert "compose_push_rank_score" in source
    # 门槛不动：入选阈值原样在岗
    for gate in ("PCT_MIN", "MAIN_NET_MIN", "AMOUNT_MIN"):
        assert gate in source
