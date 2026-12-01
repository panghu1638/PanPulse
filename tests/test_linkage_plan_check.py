# -*- coding: utf-8 -*-
"""盘中计划验证条：只读联动雷达盘后六态计划，按实时板块快照给出兑现/走弱/等待/缺失。"""
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException

import linkage_plan_check
import stocks_api


def _row(name: str, state: str = "启动", score: float = 50.0) -> dict:
    return {
        "sector_code": f"BK{abs(hash(name)) % 10000:04d}",
        "sector_name": name,
        "sector_state": state,
        "state_reason": f"{state}理由",
        "total_score": score,
    }


def _radar(rows: list[dict] | None = None, available: bool = True, trade_date: str = "2026-10-23") -> dict:
    if rows is None:
        rows = [
            _row("兑现板块", "加速", 90),
            _row("走弱板块", "扩散", 80),
            _row("等待板块", "启动", 70),
            _row("缺实时", "启动", 60),
        ]
    return {
        "trade_date": trade_date,
        "available": available,
        "risk_warnings": [] if available else [{"code": "SOURCE_DEGRADED", "level": "warn", "message": "无任何 ready 收盘快照"}],
        "sector_layer": rows,
    }


def _live_snapshot() -> dict:
    return {
        "generated_at": "2026-10-26T10:15:00+08:00",
        "trade_date": "2026-10-26",  # 晚于计划日 10-23，实时可用（自比闸）
        "items": [
            {"sector": "兑现板块", "pct_chg": 1.5},
            {"sector": "走弱板块", "pct_chg": -0.6},
            {"sector": "等待板块", "pct_chg": 0.2},
            {"sector": "池样本", "pct_chg": 0.3},
        ],
    }


@pytest.fixture(autouse=True)
def _no_quote_fill(monkeypatch):
    """默认关掉榜外补价的真实网络调用，并清空补价缓存。"""
    monkeypatch.setattr(linkage_plan_check.market_sources, "get_board_quote_pcts", lambda codes: {})
    monkeypatch.setattr(linkage_plan_check, "_quote_fill_allowed", lambda live_trade_date, now=None: True)
    linkage_plan_check._QUOTE_CACHE.clear()


def _run(radar: dict, live: dict | None = None, live_date: str = "20261026", **live_kwargs) -> dict:
    snapshot_kwargs = live_kwargs or {"return_value": live if live is not None else _live_snapshot()}
    with (
        patch.object(linkage_plan_check.linkage_fund_radar, "get_linkage_fund_radar", return_value=radar),
        patch.object(linkage_plan_check.tc, "resolve_live_trade_date", return_value=live_date),
        patch.object(linkage_plan_check.market_sources, "get_eastmoney_sector_fund_snapshot", **snapshot_kwargs),
    ):
        return linkage_plan_check.get_linkage_plan_check()


def test_off_list_plan_sectors_are_filled_by_board_code_quotes(monkeypatch):
    """实时池（资金榜子集）里没有的计划板块，按 BK 代码补实时涨幅；中位数仍只用实时池。"""
    calls = []

    def quotes(codes):
        calls.append(list(codes))
        return {"BK0001": 1.5, "BK0002": -0.8}

    monkeypatch.setattr(linkage_plan_check.market_sources, "get_board_quote_pcts", quotes)
    rows = [
        {**_row("兑现板块", "加速", 90), "sector_code": "BK9999"},
        {**_row("榜外强", "扩散", 80), "sector_code": "BK0001"},
        {**_row("榜外弱", "启动", 70), "sector_code": "BK0002"},
        {**_row("榜外无价", "启动", 60), "sector_code": "BK0003"},
        {**_row("无代码", "启动", 50), "sector_code": ""},
    ]
    result = _run(_radar(rows))
    items = {item["sector"]: item for item in result["items"]}

    assert calls == [["BK0001", "BK0002", "BK0003"]]
    assert items["榜外强"]["live_pct"] == 1.5
    assert items["榜外强"]["verdict"] == "fulfilled"  # 1.5 >= 1.0 且 >= 实时池中位数 0.25
    assert items["榜外弱"]["verdict"] == "weakening"
    assert items["榜外无价"]["verdict"] == "missing"
    assert items["无代码"]["verdict"] == "missing"


def test_quote_fill_failure_keeps_missing_and_is_cached(monkeypatch):
    calls = []

    def boom(codes):
        calls.append(codes)
        raise RuntimeError("ulist refused")

    monkeypatch.setattr(linkage_plan_check.market_sources, "get_board_quote_pcts", boom)
    first = _run(_radar())
    second = _run(_radar())

    assert len(calls) == 1  # 失败也进缓存，分钟轮询不重复打限流源
    for result in (first, second):
        items = {item["sector"]: item for item in result["items"]}
        assert items["缺实时"]["verdict"] == "missing"
        assert result["live_available"] is True


def test_quote_fill_skipped_when_live_unavailable(monkeypatch):
    calls = []
    monkeypatch.setattr(linkage_plan_check.market_sources, "get_board_quote_pcts", lambda codes: calls.append(codes) or {})
    _run(_radar(), live_date="20261028", side_effect=RuntimeError("live snapshot unavailable"))

    assert calls == []


@pytest.mark.parametrize(
    ("now", "open_day", "allowed"),
    [
        ("2026-10-26 10:00", True, True),   # 当日盘中
        ("2026-10-26 15:30", True, True),   # 当日收盘后
        ("2026-10-26 09:20", True, False),  # 当日集合竞价前（实时日已是当日也不补）
        ("2026-10-27 08:00", True, True),   # 次日竞价前，报价仍是实时日收盘
        ("2026-10-27 09:20", True, False),  # 次日竞价中，报价已非实时日
        ("2026-10-31 11:00", False, True),  # 周末，报价=实时日收盘
    ],
)
def test_quote_fill_time_gate(monkeypatch, now, open_day, allowed):
    monkeypatch.undo()
    monkeypatch.setattr(linkage_plan_check.tc, "_is_open_trade_day", lambda d: open_day)
    cn_now = datetime.strptime(now, "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo("Asia/Shanghai"))

    assert linkage_plan_check._quote_fill_allowed("2026-10-26", now=cn_now) is allowed


def test_plan_check_classifies_four_verdicts_with_radar_state():
    result = _run(_radar())
    items = {item["sector"]: item for item in result["items"]}

    assert result["plan_date"] == "2026-10-23"
    assert result["plan_reason"] == ""
    assert result["live_at"] == "2026-10-26T10:15:00+08:00"
    assert result["live_trade_date"] == "2026-10-26"
    assert result["live_available"] is True
    assert items["兑现板块"]["verdict"] == "fulfilled"
    assert items["走弱板块"]["verdict"] == "weakening"
    assert items["等待板块"]["verdict"] == "pending"
    assert items["缺实时"]["live_pct"] is None
    assert items["缺实时"]["verdict"] == "missing"
    assert result["counts"] == {"fulfilled": 1, "weakening": 1, "pending": 1, "missing": 1}


def test_plan_takes_top_n_offensive_states_in_radar_order():
    """AC1：只收加速/扩散/启动，沿用雷达总分顺序取前 PLAN_TOP_N。"""
    rows = [
        _row("退潮甲", "退潮", 99),
        _row("拥挤甲", "拥挤", 98),
        _row("背离甲", "背离", 97),
        _row("观察甲", "观察", 96),
    ] + [_row(f"进攻{i:02d}", ("加速", "扩散", "启动")[i % 3], 90 - i) for i in range(12)]
    result = _run(_radar(rows))

    assert linkage_plan_check.PLAN_TOP_N == 10
    assert [item["sector"] for item in result["items"]] == [f"进攻{i:02d}" for i in range(10)]
    assert not {item["plan_state"] for item in result["items"]} & {"退潮", "拥挤", "背离", "观察"}


def test_item_shape_carries_radar_plan_fields_without_role_or_tag():
    """AC4：不再有 role/tag，带 plan_state/state_reason/plan_score。"""
    result = _run(_radar([_row("兑现板块", "加速", 88.5)]))
    item = result["items"][0]

    assert set(item) == {"sector", "plan_state", "state_reason", "plan_score", "live_pct", "verdict"}
    assert item["plan_state"] == "加速"
    assert item["state_reason"] == "加速理由"
    assert item["plan_score"] == 88.5


@pytest.mark.parametrize(
    ("radar", "reason_part"),
    [
        (_radar(available=False), "无任何 ready 收盘快照"),
        (_radar([_row("退潮甲", "退潮"), _row("观察甲", "观察")]), "无进攻态板块"),
    ],
)
def test_unavailable_or_no_offensive_radar_gives_empty_plan_without_old_board(radar, reason_part):
    """AC2：雷达不可用/无进攻态 → 空计划 + 原因，绝不回退旧决策板。"""
    with patch.object(linkage_plan_check, "linkage_radar_board", create=True) as old_board:
        result = _run(radar)

    old_board.get_linkage_radar_board.assert_not_called()
    assert result["items"] == []
    assert reason_part in result["plan_reason"]
    assert result["counts"] == {"fulfilled": 0, "weakening": 0, "pending": 0, "missing": 0}


def test_radar_failure_is_fail_closed_with_reason():
    with (
        patch.object(linkage_plan_check.linkage_fund_radar, "get_linkage_fund_radar", side_effect=RuntimeError("db locked")),
        patch.object(linkage_plan_check.tc, "resolve_live_trade_date", return_value="20261026"),
        patch.object(linkage_plan_check.market_sources, "get_eastmoney_sector_fund_snapshot", return_value=_live_snapshot()),
    ):
        result = linkage_plan_check.get_linkage_plan_check()

    assert result["items"] == []
    assert result["plan_date"] == ""
    assert result["plan_reason"] == "联动雷达读取失败"


def test_fulfilled_requires_absolute_threshold_and_pool_median():
    live = {
        "generated_at": "2026-10-26T10:20:00+08:00",
        "trade_date": "2026-10-26",
        "items": [
            {"sector": "刚过线", "pct_chg": 1.0},
            {"sector": "池内强一", "pct_chg": 1.2},
            {"sector": "池内强二", "pct_chg": 1.3},
        ],
    }
    result = _run(_radar([_row("刚过线")]), live)

    assert result["items"][0]["sector"] == "刚过线"
    assert result["items"][0]["verdict"] == "pending"


def test_same_day_live_is_rejected_as_self_check():
    """终审 P1-1：实时日 ≤ 计划日且无更早 ready 计划可回退 = 拿计划同日数据自比，全部判 missing。"""
    same_day = {
        "generated_at": "2026-10-23T15:00:53+08:00",
        "trade_date": "2026-10-23",  # 与计划日同日
        "items": [
            {"sector": "兑现板块", "pct_chg": 9.9},
            {"sector": "池样本", "pct_chg": 0.5},
        ],
    }
    with patch.object(linkage_plan_check.sector_history, "list_sector_close_snapshots", return_value=[]):
        result = _run(_radar(), same_day, live_date="20261023")

    assert result["live_available"] is False
    assert result["live_at"] == ""
    assert result["live_trade_date"] == ""
    assert "等下一交易日" in result["live_reason"]
    assert all(item["verdict"] == "missing" for item in result["items"])
    assert all(item["live_pct"] is None for item in result["items"])


def test_same_day_live_falls_back_to_previous_ready_plan():
    """收盘后最新计划日 = 实时日时，回退到实时日之前最近一份 ready 计划来验证（不自比）。"""
    same_day = {
        "generated_at": "2026-10-23T15:00:53+08:00",
        "trade_date": "2026-10-23",
        "items": [{"sector": "兑现板块", "pct_chg": 1.5}, {"sector": "池样本", "pct_chg": 0.3}],
    }
    radars = {None: _radar(trade_date="2026-10-23"), "2026-10-22": _radar([_row("兑现板块", "加速", 90)], trade_date="2026-10-22")}
    with (
        patch.object(linkage_plan_check.linkage_fund_radar, "get_linkage_fund_radar", side_effect=lambda d=None: radars[d]) as get_radar,
        patch.object(linkage_plan_check.tc, "resolve_live_trade_date", return_value="20261023"),
        patch.object(linkage_plan_check.market_sources, "get_eastmoney_sector_fund_snapshot", return_value=same_day),
        patch.object(linkage_plan_check.sector_history, "list_sector_close_snapshots", return_value=[
            {"trade_date": "2026-10-21", "status": "ready"},
            {"trade_date": "2026-10-22", "status": "partial"},
            {"trade_date": "2026-10-22", "status": "ready"},
        ]) as list_snapshots,
    ):
        result = linkage_plan_check.get_linkage_plan_check()

    list_snapshots.assert_called_once_with(end="2026-10-22")
    get_radar.assert_called_with("2026-10-22")
    assert result["plan_date"] == "2026-10-22"
    assert result["live_available"] is True
    assert result["live_reason"] == ""
    assert result["live_at"] == "2026-10-23T15:00:53+08:00"
    assert result["items"][0]["verdict"] == "fulfilled"
    assert result["items"][0]["live_pct"] == 1.5


def test_live_loader_uses_today_live_date_not_previous_published_day():
    snapshot = {
        "generated_at": "2026-10-28T10:15:00+08:00",
        "trade_date": "2026-10-28",
        "items": [{"sector": "当日板块", "pct_chg": 1.2}],
    }
    with (
        patch.object(linkage_plan_check.tc, "resolve_live_trade_date", return_value="20261028") as resolve_live,
        patch.object(linkage_plan_check.tc, "resolve_trade_date", return_value="20261027") as resolve_published,
        patch.object(
            linkage_plan_check.market_sources,
            "get_eastmoney_sector_fund_snapshot",
            return_value=snapshot,
        ) as get_snapshot,
    ):
        live, live_at, live_ok, live_trade_date = linkage_plan_check._load_live()

    resolve_live.assert_called_once_with()
    resolve_published.assert_not_called()
    get_snapshot.assert_called_once_with("2026-10-28", "2026-10-28")
    assert live == {"当日板块": 1.2}
    assert live_at == "2026-10-28T10:15:00+08:00"
    assert live_ok is True
    assert live_trade_date == "2026-10-28"


def test_live_source_failure_is_graceful_and_keeps_the_after_close_plan():
    result = _run(_radar(), live_date="20261028", side_effect=RuntimeError("live snapshot unavailable"))

    assert result["live_available"] is False
    assert result["live_at"] == ""
    assert result["live_trade_date"] == ""
    assert result["plan_date"] == "2026-10-23"
    assert {item["sector"] for item in result["items"]} == {"兑现板块", "走弱板块", "等待板块", "缺实时"}
    assert all(item["live_pct"] is None for item in result["items"])
    assert result["counts"] == {"fulfilled": 0, "weakening": 0, "pending": 0, "missing": 4}


def test_live_empty_snapshot_is_graceful_and_keeps_the_after_close_plan():
    empty = {"generated_at": "2026-10-28T10:15:00+08:00", "trade_date": "2026-10-28", "items": []}
    result = _run(_radar(), empty, live_date="20261028")

    assert result["live_available"] is False
    assert result["live_at"] == ""
    assert result["live_reason"] == "实时板块快照不可用（源故障或无数据），仅有盘后计划"
    assert result["plan_date"] == "2026-10-23"
    assert {item["sector"] for item in result["items"]} == {"兑现板块", "走弱板块", "等待板块", "缺实时"}
    assert all(item["live_pct"] is None for item in result["items"])


def test_plan_check_api_delegates_and_converts_failures_to_500(monkeypatch):
    monkeypatch.setattr(
        stocks_api.linkage_plan_check,
        "get_linkage_plan_check",
        lambda: {"plan_date": "2026-10-23", "items": []},
    )

    assert stocks_api.market_linkage_plan_check() == {
        "plan_date": "2026-10-23",
        "items": [],
    }

    def boom():
        raise RuntimeError("board unavailable")

    monkeypatch.setattr(stocks_api.linkage_plan_check, "get_linkage_plan_check", boom)
    with pytest.raises(HTTPException) as exc:
        stocks_api.market_linkage_plan_check()

    assert exc.value.status_code == 500
    assert exc.value.detail


def test_get_board_quote_pcts_parses_f3_and_skips_dash(monkeypatch):
    import market_sources

    monkeypatch.undo()  # 撤掉 autouse 桩，测真实解析
    monkeypatch.setattr(
        market_sources,
        "_fetch_board_quotes",
        lambda codes, deadline=None: {"BK0001": {"f3": 2.31}, "BK0002": {"f3": "-"}, "BK0003": {}},
    )

    assert market_sources.get_board_quote_pcts(["BK0001", "BK0002", "BK0003"]) == {"BK0001": 2.31}
