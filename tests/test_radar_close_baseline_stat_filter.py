"""板块雷达收盘比较基准（B1）与动态挑选统计板剔除（B2）回归。

2026-11-04：收盘补采把 15:00 同日档当 previous，边际变化自减为 0、生命周期判不出「启动」；
动态挑选未走统计板口径，基金减仓/外资背景等风格统计板混入明细表。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import linkage_fund_radar  # noqa: E402
import market_sources  # noqa: E402

LEAKED_STAT_BOARDS = (
    "低市净率", "低市盈率", "大盘价值", "大盘成长", "宁组合", "基金减仓", "外资背景", "权重股",
    "连续亏损", "百日新高", "最近多板", "高市盈率", "趋势股", "题材股", "长期破净", "保险新进",
)


def _snapshot(*items):
    return {"items": list(items)}


def _board(code, today_net_yi, score):
    return {"board_code": code, "board_kind": "industry", "sector": code,
            "today_net_yi": today_net_yi, "score": score}


# ---------------- B1 比较基准 ----------------

def test_close_baseline_uses_previous_trading_day_not_same_day_close():
    same_day_close = _snapshot(_board("BK1", 12.0, 82))
    prior_day = _snapshot(_board("BK1", 2.0, 48))
    baseline = market_sources._comparison_baseline_items(
        is_live=False,
        latest_persisted=same_day_close,
        prior_daily_rows=[{"trade_date": "2026-11-03", "payload": prior_day}],
    )
    assert baseline["industry:BK1"]["today_net_yi"] == 2.0
    assert baseline["industry:BK1"]["score"] == 48


def test_close_baseline_without_prior_day_is_empty_not_self():
    same_day_close = _snapshot(_board("BK1", 12.0, 82))
    baseline = market_sources._comparison_baseline_items(
        is_live=False, latest_persisted=same_day_close, prior_daily_rows=[],
    )
    assert baseline == {}


def test_live_baseline_keeps_same_day_previous_bucket():
    same_day_bucket = _snapshot(_board("BK1", 9.0, 70))
    prior_day = _snapshot(_board("BK1", 2.0, 48))
    baseline = market_sources._comparison_baseline_items(
        is_live=True,
        latest_persisted=same_day_bucket,
        prior_daily_rows=[{"trade_date": "2026-11-03", "payload": prior_day}],
    )
    assert baseline["industry:BK1"]["today_net_yi"] == 9.0


def test_close_baseline_restores_launch_and_nonzero_delta():
    item = {
        "board_code": "BK1", "board_kind": "industry", "sector": "BK1",
        "today_net_yi": 12.0, "five_day_net_yi": 30.0, "ten_day_net_yi": 50.0,
        "amount_yi": 120.0, "pct_chg": 3.0, "up_ratio": 78.0, "turnover_pct": 8.0,
        "state": "sustained_inflow", "is_dynamic": True,
    }
    first = market_sources._score_direct_sector_item(item, None)
    assert first["score"] >= 78
    same_day_close = _snapshot({**item, "score": first["score"]})
    prior_day = _snapshot(_board("BK1", 2.0, 48))

    baseline = market_sources._comparison_baseline_items(
        is_live=False,
        latest_persisted=same_day_close,
        prior_daily_rows=[{"trade_date": "2026-11-03", "payload": prior_day}],
    )
    scored = market_sources._score_direct_sector_item(item, baseline.get("industry:BK1"))
    assert scored["flow_delta_yi"] == 10.0
    assert scored["lifecycle"] == "launch"


# ---------------- B2 统计板剔除 ----------------

@pytest.mark.parametrize("name", LEAKED_STAT_BOARDS)
def test_leaked_names_are_statistical(name):
    assert linkage_fund_radar._is_statistical(name)


@pytest.mark.parametrize("name", LEAKED_STAT_BOARDS)
def test_dynamic_discovery_rejects_statistical_boards(name):
    assert market_sources._is_noisy_dynamic_board(name)


@pytest.mark.parametrize("name", ("半导体设备", "CPO", "机器人", "黄金"))
def test_dynamic_discovery_keeps_real_boards(name):
    assert not market_sources._is_noisy_dynamic_board(name)


def test_pick_dynamic_specs_never_yields_statistical_boards():
    def row(code, name, today):
        return {"f12": code, "f14": name, "f62": today * 1e8}

    today_rows = {
        "基金减仓": row("BK9001", "基金减仓", 30.0),
        "外资背景": row("BK9002", "外资背景", 25.0),
        "机器人": row("BK9003", "机器人", 20.0),
        "连续亏损": row("BK9004", "连续亏损", -15.0),
    }
    picked = market_sources._pick_dynamic_board_specs(
        {("f62", "industry"): today_rows}, fixed_codes=set(), fixed_names=set(),
    )
    names = {spec["sector"] for spec, _ in picked}
    assert names == {"机器人"}


def test_fixed_style_proxies_are_kept():
    """红利/消费 是防守阵营固定基准（东财名 红利股/消费风格），只拦动态挑选，不动固定清单。"""
    fixed_names = {name for spec in market_sources._DIRECT_BOARD_SPECS for name in spec["names"]}
    assert {"红利股", "消费风格"} <= fixed_names
