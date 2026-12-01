# -*- coding: utf-8 -*-
"""六态实证审计：T+1 收盘入场的前向收益、缺档弃计不顺延、同日对照超额（纯离线，不碰库）。"""
import importlib.util
from pathlib import Path

import pytest


def _load_script():
    path = Path(__file__).resolve().parents[1] / "scripts/six_state_audit.py"
    spec = importlib.util.spec_from_file_location("six_state_audit", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


audit = _load_script()

DAYS = ["d0", "d1", "d2", "d3", "d4"]
PCT = {
    "d0": {"甲": 5.0, "乙": 1.0},
    "d1": {"甲": 9.0, "乙": -3.0},   # T+1 当天：入场日，其涨幅不计入收益
    "d2": {"甲": 2.0, "乙": 1.0},
    "d3": {"甲": -1.0, "乙": 4.0},
    "d4": {"甲": 3.0, "乙": 0.0},
}


def test_forward_return_enters_at_t1_close_and_compounds():
    """AC1：入场=T+1 收盘，收益累计 T+2..T+1+H；T 日/T+1 当日涨幅不计入。"""
    r1 = audit.forward_return(PCT, DAYS, 0, "甲", 1)
    r2 = audit.forward_return(PCT, DAYS, 0, "甲", 2)

    assert r1 == pytest.approx(2.0)
    assert r2 == pytest.approx(((1.02 * 0.99) - 1) * 100)
    # 拿 T 收盘入场会把 T+1 的 9% 算进来——口径必须排除
    assert r1 != pytest.approx(9.0)
    assert r2 != pytest.approx(((1.09 * 1.02) - 1) * 100)


def test_forward_return_out_of_window_is_none():
    assert audit.forward_return(PCT, DAYS, 3, "甲", 1) is None   # 需要 d5
    assert audit.forward_return(PCT, DAYS, 2, "甲", 2) is None   # 需要 d5


def test_missing_bar_in_holding_period_drops_sample_without_rolling_forward():
    """AC2：持有期内任一天缺档 → 弃计，不拿下一天顶包。"""
    pct = {k: dict(v) for k, v in PCT.items()}
    del pct["d2"]["甲"]
    pct["d3"]["乙"] = None

    assert audit.forward_return(pct, DAYS, 0, "甲", 1) is None
    assert audit.forward_return(pct, DAYS, 0, "乙", 2) is None

    samples = audit.build_samples({"d0": {"甲": "加速", "乙": "启动"}}, pct, DAYS, 1)
    assert [s["sector"] for s in samples] == ["乙"]
    assert samples[0]["ret"] == pytest.approx(1.0)


def test_excess_is_state_return_minus_same_day_control_mean():
    """AC3：超额 = 本板收益 − 同日全部有效板块同口径均值（对照臂同一弃计规则）。"""
    samples = audit.build_samples({"d0": {"甲": "加速", "乙": "退潮"}}, PCT, DAYS, 1)
    by = {s["sector"]: s for s in samples}
    control = (2.0 + 1.0) / 2

    assert by["甲"]["day"] == "d0"
    assert by["甲"]["state"] == "加速"
    assert by["甲"]["excess"] == pytest.approx(2.0 - control)
    assert by["乙"]["excess"] == pytest.approx(1.0 - control)
