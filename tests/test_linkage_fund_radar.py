# -*- coding: utf-8 -*-
"""联动雷达（盘面×板块×个股资金）的评分、六态瀑布、缺数据与 as_of 口径契约。

冻结版 PRD 2026-11-02：
- 缺数据不放大权重：分项 missing → score=None，总分=Σ有效(分×权)，
  effective_weight=Σ有效权重，confidence=effective_weight。
- 六态判定严格优先级瀑布；条件字段缺失该状态不可命中。
- 单一 as_of：所有切片绑定同一 trade_date，缺的切片置 null 并告警。
- 个股层仅最新交易时段可用，回放/新时段 fail-closed。
"""
import sqlite3
from contextlib import contextmanager
from unittest.mock import patch

import market_pulse
import sector_history
import sector_linkage
import tushare_client as tc

import linkage_fund_radar as lfr
import stock_fund_archive  # noqa: E402


def _snap(trade_date: str, items: list[dict]) -> dict:
    return {
        "trade_date": trade_date,
        "generated_at": f"{trade_date}T15:05:00+08:00",
        "items": items,
        "source_errors": [],
        "coverage_pct": 100.0,
        "stock_level_fallback_ths": {
            "super_large_net_yi": -1.0, "large_net_yi": -2.0,
            "mid_net_yi": 1.0, "small_net_yi": 2.0,
            "captured_at": f"{trade_date}T15:05:00+08:00",
        },
    }


def _item(name: str, **kw) -> dict:
    base = {
        "sector": name, "board_code": "BK0001", "board_kind": "concept",
        "pct_chg": 1.0, "today_net_yi": 1.0, "amount_yi": 100.0,
        "up_ratio": 60.0, "five_day_net_yi": 2.0, "turnover_pct": 2.0,
    }
    base.update(kw)
    return base


@contextmanager
def _ths_db(rows: list[tuple[str, int]]):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE sector_snapshots (trade_date TEXT, sector_name TEXT, limit_ups INTEGER)"
    )
    conn.executemany(
        "INSERT INTO sector_snapshots VALUES (?, ?, ?)", rows
    )
    conn.commit()

    @contextmanager
    def fake_closing():
        yield conn

    with patch.object(lfr, "closing_conn", fake_closing):
        yield conn
    conn.close()


def _autoclear_cache():
    lfr._CACHE.clear()


# ---------------------------------------------------------------------------
# 权重冻结 + 百分位
# ---------------------------------------------------------------------------

def test_sector_weights_frozen_per_prd():
    assert [w for _, w in lfr._SECTOR_WEIGHTS.values()] == [0.25, 0.20, 0.15, 0.15, 0.10, 0.10, 0.05]
    assert [w for _, w in lfr._STOCK_WEIGHTS.values()] == [0.25, 0.20, 0.15, 0.15, 0.15, 0.10]


def test_percentile_average_rank_with_duplicates():
    scores = lfr._percentile_scores({"a": 1.0, "b": 2.0, "c": 2.0, "d": 5.0})
    assert scores["a"] == 0.0
    assert scores["b"] == scores["c"]
    assert abs(scores["b"] - 50.0) < 1e-9
    assert scores["d"] == 100.0
    assert lfr._percentile_scores({"only": 3.0}) == {"only": 50.0}
    assert lfr._percentile_scores({}) == {}


# ---------------------------------------------------------------------------
# 统计板块剔除
# ---------------------------------------------------------------------------

def test_statistical_boards_filtered_with_warning():
    snapshot = _snap("2026-10-30", [
        _item("半导体"), _item("昨日涨停_统计"), _item("大盘成长"),
        _item("基金增仓"), _item("融资融券"),
    ])
    kept, removed = lfr._clean_sectors(snapshot)
    assert [it["sector"] for it in kept] == ["半导体"]
    assert removed == 4


# ---------------------------------------------------------------------------
# 板块六态瀑布（严格优先级）
# ---------------------------------------------------------------------------

def _state_row(**kw):
    net = kw.get("net", 1.0)
    return {
        "net": net,
        "ratio": kw.get("ratio", 0.02),
        "pct": kw.get("pct", 1.0),
        "up_ratio": kw.get("up_ratio", 0.6),
        "streak": kw.get("streak", 3),
        "five_net": kw.get("five_net", 2.0),
        "limit_up": kw.get("limit_up", 1),
        "net_pctile": kw.get("net_pctile", 50.0),
        "pct_pctile": kw.get("pct_pctile", 50.0),
    }


def test_sector_state_priority_ebb_over_others():
    r = _state_row(net=-1.0, up_ratio=0.30, pct=-2.0, pct_pctile=10.0)
    assert lfr._classify_sector_state(**r)[:1] == ("退潮",)


def test_sector_state_crowding_needs_inflow_weakening_and_narrowing():
    # 五日净额高、当日资金转弱 <30% 均值、涨幅收窄 → 拥挤（优先于加速条件之前判? 不，退潮之后）
    r = _state_row(net=0.5, five_net=10.0, pct=0.8)
    assert lfr._classify_sector_state(**r)[0] == "拥挤"
    # 资金未转弱 → 不判拥挤
    r2 = _state_row(net=1.5, five_net=10.0, pct=0.8)
    assert lfr._classify_sector_state(**r2)[0] != "拥挤"


def test_sector_state_divergence_requires_top_inflow_and_stall():
    r = _state_row(net=5.0, net_pctile=85.0, pct=0.1)
    assert lfr._classify_sector_state(**r)[0] == "背离"
    # 净流入不强 → 不判背离
    r2 = _state_row(net=5.0, net_pctile=50.0, pct=0.1)
    assert lfr._classify_sector_state(**r2)[0] != "背离"


def test_sector_state_acceleration_with_and_without_limit_count():
    r = _state_row(ratio=0.07, pct=3.0, limit_up=4)
    state, reason = lfr._classify_sector_state(**r)
    assert state == "加速"
    assert "涨停≥3家确认" in reason
    # 涨停数缺失（None）→ 不可命中加速（2026-11-03 终审止血：ths 日档
    # 停更期间缺确认不许判加速，防六态偏乐观），落瀑布后续 catch-all
    r2 = _state_row(ratio=0.07, pct=3.0, limit_up=None)
    assert lfr._classify_sector_state(**r2) == ("启动", "资金流入，价格确认不足，暂按启动观察")
    # 涨停数存在但 <3 → 不判加速
    r3 = _state_row(ratio=0.07, pct=3.0, limit_up=1)
    assert lfr._classify_sector_state(**r3)[0] != "加速"


def test_sector_state_diffusion_and_launch_and_catch_all():
    r = _state_row(pct=2.0, up_ratio=0.8)
    assert lfr._classify_sector_state(**r)[0] == "扩散"
    r2 = _state_row(streak=1, pct=1.0, up_ratio=0.5)
    assert lfr._classify_sector_state(**r2)[0] == "启动"
    # 资金流入但条件全不满足 → catch-all 启动
    r3 = _state_row(streak=5, pct=0.2, up_ratio=0.5)
    assert lfr._classify_sector_state(**r3)[0] == "启动"
    # 净流出、五日净额不高、涨幅不居末 → 观察净流出但非退潮
    r4 = _state_row(net=-0.1, pct=0.8, up_ratio=0.6, five_net=0.0, pct_pctile=80.0)
    assert lfr._classify_sector_state(**r4)[0] == "观察"


def test_sector_state_missing_fields_cannot_assert():
    # 净流入缺失 → 六态全不可命中 → 观察
    r = _state_row(net=None)
    assert lfr._classify_sector_state(**r)[0] == "观察"
    # 涨幅缺失 → 加速/扩散/启动不可命中，catch-all 兜住（资金在流入）
    r2 = _state_row(pct=None, ratio=0.07)
    assert lfr._classify_sector_state(**r2) == ("启动", "资金流入，价格确认不足，暂按启动观察")


# ---------------------------------------------------------------------------
# 缺数据不摊权重
# ---------------------------------------------------------------------------

def test_missing_subitem_not_reweighted():
    raws = {"net_inflow": 1e8, "inflow_ratio": 0.05, "price_confirm": 2.0,
            "up_ratio": 0.7, "consecutive_days": 3.0, "stock_diffusion": None}
    scores = {"net_inflow": 80.0, "inflow_ratio": 60.0, "price_confirm": 70.0,
              "up_ratio": 90.0, "consecutive_days": 50.0, "stock_diffusion": None}
    total, effective, breakdown = lfr._score_with_breakdown(
        lfr._SECTOR_WEIGHTS, raws, scores, "crowded_penalty", 100.0, 0,
    )
    expected = 80.0 * 0.25 + 60.0 * 0.20 + 70.0 * 0.15 + 90.0 * 0.15 + 50.0 * 0.10 + 100.0 * 0.05
    assert abs(total - round(expected, 1)) < 0.11
    assert effective == 0.90  # 缺失的 0.10 不摊给其余项
    by_key = {b["key"]: b for b in breakdown}
    assert by_key["stock_diffusion"]["status"] == "missing"
    assert by_key["stock_diffusion"]["score"] is None
    assert by_key["net_inflow"]["status"] == "ok"


# ---------------------------------------------------------------------------
# 盘面判词
# ---------------------------------------------------------------------------

def _breadth(up, down, lu, ld):
    return {"up_count": up, "down_count": down, "limit_up_count": lu, "limit_down_count": ld}


def test_market_verdict_ebb():
    state, _, fake = lfr._market_verdict(
        _breadth(800, 4200, 30, 80), 100, -3e10,
        {"sh_index_pct": -1.0, "chinext_pct": -2.0, "star50_pct": -3.0},
        40.0, 1.5e12, "",
    )
    assert state == "退潮" and fake is False


def test_market_verdict_fake_boom():
    # 指数涨 + 主力净流出 + 上涨面收缩 → 虚假繁荣（防守）
    state, summary, fake = lfr._market_verdict(
        _breadth(1500, 3300, 20, 10), 100, -5e9,
        {"sh_index_pct": 0.8, "chinext_pct": 1.0, "star50_pct": 1.2},
        60.0, 1.5e12, "",
    )
    assert state == "防守" and fake is True
    assert "虚假繁荣" in summary


def test_market_verdict_offense_and_defense_and_oscillation():
    state, _, _ = lfr._market_verdict(
        _breadth(3200, 1400, 78, 4), 100, 1.8e10,
        {"sh_index_pct": 0.9, "chinext_pct": 1.6, "star50_pct": 2.1},
        72.0, 1.4e12, "半导体、白酒",
    )
    assert state == "进攻"
    state2, _, _ = lfr._market_verdict(
        _breadth(1800, 2800, 40, 30), 100, -8e9,
        {"sh_index_pct": -0.2, "chinext_pct": -0.1, "star50_pct": 0.0},
        50.0, 1.2e12, "",
    )
    assert state2 == "防守"
    state3, _, _ = lfr._market_verdict(
        _breadth(2400, 2300, 55, 20), 100, 2e9,
        {"sh_index_pct": 0.1, "chinext_pct": 0.0, "star50_pct": 0.1},
        55.0, 1.3e12, "",
    )
    assert state3 == "震荡"


def test_market_verdict_amount_percentile_zero_is_not_missing():
    """量能分位 0 是真实值不是缺失（终审止血 2026-11-03：is None 语义，
    禁 or-链接 falsy-0）；涨停差<10 且分位 0 → 不进囘进攻。"""
    state, _, _ = lfr._market_verdict(
        _breadth(3200, 1400, 50, 45), 100, 1.8e10,
        {"sh_index_pct": 0.9, "chinext_pct": 1.6, "star50_pct": 2.1},
        0.0, 1.4e12, "",
    )
    assert state != "进攻"  # 分位 0% 不满足 >=60，也不得被 or 链顶成 50 再误判
    state2, _, _ = lfr._market_verdict(
        _breadth(3200, 1400, 50, 45), 100, 1.8e10,
        {"sh_index_pct": 0.9, "chinext_pct": 1.6, "star50_pct": 2.1},
        70.0, 1.4e12, "",
    )
    assert state2 == "进攻"  # 同型盘面分位 70 → 进攻（闸门本身未被误伤）


def test_market_verdict_does_not_infer_breadth_when_down_count_missing():
    state, summary, _ = lfr._market_verdict(
        _breadth(1000, None, 20, 10), None, 1e10,
        {"sh_index_pct": 1.0, "chinext_pct": 1.0, "star50_pct": 1.0},
        70.0, 1.5e12, "",
    )
    assert state == "震荡"
    assert "上涨占比" not in summary


# ---------------------------------------------------------------------------
# 最新 ready 档与缺失披露
# ---------------------------------------------------------------------------

def test_latest_ready_trade_date_skips_partial_tail():
    payloads = [
        _snap("2026-10-29", [_item("半导体")]),
        {**_snap("2026-10-30", [_item("半导体")]), "status": "partial"},
        {**_snap("2026-10-31", [_item("半导体")]), "status": "partial"},
    ]
    with patch.object(sector_history, "list_sector_close_snapshots", return_value=payloads):
        assert lfr._latest_ready_trade_date() == "2026-10-29"


def test_market_layer_discloses_missing_index_bars():
    with patch.object(lfr, "_load_index_pcts", return_value=(
        {"sh_index_pct": None, "chinext_pct": None, "star50_pct": None}, False)), \
         patch.object(lfr, "_load_market_main_flow", return_value=None), \
         patch.object(lfr, "_load_zha_ban_count", return_value=None):
        payload, warnings, _ = lfr._market_layer("2026-10-30", None, None)

    assert payload["indices"] == {
        "sh_index_pct": None, "chinext_pct": None, "star50_pct": None,
    }
    assert any(
        w["code"] == "SOURCE_DEGRADED" and "指数日线" in w["message"]
        for w in warnings
    )


def test_zha_ban_count_read_from_verdict_column():
    """炸板数走 market_verdict 落库列（market_pulse._PULSE_FIELDS 不含它，
    get_market_pulse 的行拿不到）——同表直读；无档/老库无表一律 None 披露缺数据。"""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE market_pulse_history (trade_date TEXT, zha_ban_count INTEGER)")
    conn.executemany(
        "INSERT INTO market_pulse_history VALUES (?, ?)",
        [("2026-10-29", 8), ("2026-10-30", 31)],
    )
    conn.commit()

    @contextmanager
    def fake_closing():
        yield conn

    with patch.object(lfr, "closing_conn", fake_closing):
        assert lfr._load_zha_ban_count("2026-10-30") == 31
        assert lfr._load_zha_ban_count("2026-10-25") is None  # 无档
        # 盘面层 wiring：payload 带出炸板数
        with patch.object(lfr, "_load_index_pcts", return_value=(
            {"sh_index_pct": 1.0, "chinext_pct": 1.5, "star50_pct": 2.0}, False)), \
             patch.object(lfr, "_load_market_main_flow", return_value=1e10):
            payload, _, _ = lfr._market_layer("2026-10-30", None, None)
        assert payload["zha_ban_count"] == 31
    conn.close()

    # 老库无该列所在表 → 不炸，缺数据
    bare = sqlite3.connect(":memory:")
    bare.row_factory = sqlite3.Row

    @contextmanager
    def fake_closing_bare():
        yield bare

    with patch.object(lfr, "closing_conn", fake_closing_bare):
        assert lfr._load_zha_ban_count("2026-10-30") is None
    bare.close()


# ---------------------------------------------------------------------------
# 连续流入天数聚合
# ---------------------------------------------------------------------------

def test_inflow_streak_counts_backwards_and_breaks_on_missing():
    payloads = [
        _snap("2026-10-28", [_item("半导体", today_net_yi=1.0), _item("白酒", today_net_yi=-1.0)]),
        _snap("2026-10-29", [_item("半导体", today_net_yi=2.0)]),  # 白酒缺数据 → 断
        _snap("2026-10-30", [_item("半导体", today_net_yi=3.0), _item("白酒", today_net_yi=1.0)]),
    ]
    with patch.object(sector_history, "list_sector_close_snapshots", return_value=payloads):
        streaks = lfr._load_inflow_streaks("2026-10-30")
    assert streaks["半导体"] == 3
    assert streaks["白酒"] == 1  # 10-29 缺该板块，连续性中断


def test_inflow_streak_breaks_when_middle_snapshot_lacks_sector():
    """前日为正、中间缺档、再日为正 ≠ 连续（DS 挑刺 2026-11-02：缺档即断）。"""
    payloads = [
        _snap("2026-10-28", [_item("半导体", today_net_yi=1.0)]),
        _snap("2026-10-29", [_item("白酒", today_net_yi=1.0)]),  # 半导体缺档
        _snap("2026-10-30", [_item("半导体", today_net_yi=1.0)]),
    ]
    with patch.object(sector_history, "list_sector_close_snapshots", return_value=payloads):
        streaks = lfr._load_inflow_streaks("2026-10-30")
    assert streaks["半导体"] == 1  # 不是 2：10-29 缺档已断
    assert streaks["白酒"] == 0    # 10-30 缺档清零


# ---------------------------------------------------------------------------
# ths 涨停数匹配（未命中 None，不硬配）
# ---------------------------------------------------------------------------

def test_ths_archive_head_reads_max_date_and_discloses_staleness():
    """档头=≤数据日的最新 ths 日档日；停更时接口带出 stale_date + 警告
    （终审止血 2026-11-03）。"""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE sector_snapshots (trade_date TEXT, sector_name TEXT, limit_ups INTEGER)"
    )
    conn.executemany(
        "INSERT INTO sector_snapshots VALUES (?, ?, ?)",
        [("2026-10-28", "半导体", 5), ("2026-10-29", "半导体", 6)],
    )
    conn.commit()

    @contextmanager
    def fake_closing():
        yield conn

    with patch.object(lfr, "closing_conn", fake_closing):
        assert lfr._ths_archive_head("2026-11-02") == "2026-10-29"  # 停更披露
        assert lfr._ths_archive_head("2026-10-29") == "2026-10-29"  # 当日新鲜
        assert lfr._ths_archive_head("2026-10-27") is None           # 无更早档
    conn.close()

    # 接线：档头落后数据日 → 字段 + SOURCE_DEGRADED 警告
    _autoclear_cache()
    payloads = [_snap("2026-10-30", [_item("半导体")])]
    patches = _patch_loaders(payloads, [_pulse_row("2026-10-30")])
    patches.append(patch.object(lfr, "_ths_archive_head", return_value="2026-10-29"))
    for p in patches:
        p.start()
    try:
        data = lfr.get_linkage_fund_radar(None)
    finally:
        for p in patches:
            p.stop()
    assert data["ths_limit_archive_date"] == "2026-10-29"
    assert any(
        w["code"] == "SOURCE_DEGRADED" and "ths 行业涨停数档停在 2026-10-29" in w["message"]
        for w in data["risk_warnings"]
    )


def test_ths_limit_up_matching_rules():
    ths = {"半导体": 5, "种植业与林业": 2, "煤炭开采加工": 1}
    board_names = ["半导体", "煤炭开采", "光模块", "白酒"]
    with _ths_db([("2026-10-30", k, v) for k, v in ths.items()]):
        result = lfr.match_ths_limit_ups(board_names, ths)
    assert result["半导体"] == 5        # 精确
    assert result["煤炭开采"] == 1      # 唯一子串
    assert result["光模块"] is None     # miss 白名单，不硬配
    assert result["白酒"] is None


# ---------------------------------------------------------------------------
# 主端点 as_of 口径与降级
# ---------------------------------------------------------------------------

def _patch_loaders(snapshot_payloads, pulse_days, latest="2026-10-30"):
    return [
        patch.object(lfr, "_latest_ready_trade_date", return_value=latest),
        patch.object(sector_history, "list_sector_close_snapshots", return_value=snapshot_payloads),
        patch.object(sector_history, "has_ready_sector_close_snapshot", side_effect=lambda d: any(
            p["trade_date"] == d for p in snapshot_payloads)),
        patch.object(market_pulse, "get_market_pulse", return_value={"days": pulse_days}),
        patch.object(lfr, "_load_index_pcts", return_value=(
            {"sh_index_pct": 1.0, "chinext_pct": 1.5, "star50_pct": 2.0}, False)),
        patch.object(lfr, "_load_market_main_flow", return_value=1.5e10),
        patch.object(lfr, "_load_ths_limit_ups", return_value={}),
        patch.object(lfr, "_ths_archive_head", return_value=None),
        patch.object(lfr, "_load_zha_ban_count", return_value=None),
    ]


def _pulse_row(trade_date, up=3000, down=2000, lu=60, ld=10, amount=15000.0, pctile=70.0):
    return {"trade_date": trade_date, "up": up, "down": down, "flat": 200,
            "limit_up": lu, "limit_down": ld, "amount_yi": amount,
            "amount_percentile": pctile, "zha_ban_count": 12, "highest_board": 5,
            "updated_at": f"{trade_date} 15:10"}


def test_radar_latest_scope_contract():
    _autoclear_cache()
    payloads = [_snap("2026-10-30", [
        _item("半导体", pct_chg=3.4, today_net_yi=42.0, up_ratio=88.0),
        _item("昨日涨停", pct_chg=5.0, today_net_yi=8.0, up_ratio=90.0),
    ])]
    patches = _patch_loaders(payloads, [_pulse_row("2026-10-30")])
    for p in patches:
        p.start()
    try:
        data = lfr.get_linkage_fund_radar(None)
    finally:
        for p in patches:
            p.stop()
    assert data["available"] is True
    assert data["trade_date"] == "2026-10-30"
    assert data["data_scope"] == "close"
    # 铁律：四源时间同日
    st = data["source_time"]
    assert st["sector_fund"].startswith("2026-10-30")
    assert st["board_member"] == "2026-10-30"
    assert st["stock_fund"] == "2026-10-30"
    row = data["sector_layer"][0]
    for key in ("sector_code", "sector_name", "change_pct", "main_net_inflow",
                "inflow_to_turnover", "turnover", "up_ratio", "limit_up_count",
                "consecutive_inflow_days", "total_score", "confidence",
                "sector_state", "score_breakdown"):
        assert key in row, key
    assert row["score_breakdown"][0]["weight"] == 0.25
    # 分项缺失可见：stock_diffusion missing
    assert any(b["status"] == "missing" for b in row["score_breakdown"])
    assert row["confidence"] < 1.0
    assert data["market_layer"]["market_state"] in ("进攻", "震荡", "防守", "退潮")
    assert any(w["code"] == "STAT_BOARDS_FILTERED" for w in data["risk_warnings"])
    # 北向无源 → null 而非编造
    assert data["market_layer"]["north_or_tier_fund"]["kind"] == "tier_fund"


def test_radar_replay_and_missing_day_fail_closed():
    _autoclear_cache()
    payloads = [_snap("2026-10-30", [_item("半导体")])]
    patches = _patch_loaders(payloads, [_pulse_row("2026-10-30")])
    for p in patches:
        p.start()
    try:
        replay = lfr.get_linkage_fund_radar("2026-10-30")
        assert replay["data_scope"] == "replay"
        assert replay["available"] is True
        assert replay["trade_date"] == "2026-10-30"
        missing = lfr.get_linkage_fund_radar("2026-10-25")
        assert missing["available"] is False
        assert any("宁可缺不可造" in w["message"] for w in missing["risk_warnings"])
    finally:
        for p in patches:
            p.stop()


def test_radar_replay_discloses_stock_layer_unavailable():
    _autoclear_cache()
    payloads = [_snap("2026-10-28", [_item("半导体")]), _snap("2026-10-30", [_item("半导体")])]
    patches = _patch_loaders(payloads, [_pulse_row("2026-10-28", amount=12000.0, pctile=40.0)], latest="2026-10-30")
    for p in patches:
        p.start()
    try:
        data = lfr.get_linkage_fund_radar("2026-10-28")
        assert data["available"] is True
        assert any(w["code"] == "SECTOR_OK_STOCK_MISSING" for w in data["risk_warnings"])
    finally:
        for p in patches:
            p.stop()


# ---------------------------------------------------------------------------
# 个股六态
# ---------------------------------------------------------------------------

def test_stock_state_waterfall():
    S = "加速"
    # 退潮：净流出+下跌
    assert lfr._classify_stock_state(-1.0, 0.02, -2.0, 0.8, False, False, S, False)[0] == "退潮"
    # 高位滞涨：涨幅高+资金转弱
    assert lfr._classify_stock_state(-0.5, 0.005, 6.0, 1.0, False, True, S, False)[0] == "高位滞涨"
    # 资金背离：流入占比高但价格滞涨
    assert lfr._classify_stock_state(1.0, 0.06, 0.2, 1.0, False, False, S, True)[0] == "资金背离"
    # 独走：板块弱+个股强
    assert lfr._classify_stock_state(2.0, 0.03, 5.0, 2.0, False, True, "退潮", False)[0] == "独走"
    # 核心共振：板块进攻+资金前20%+占比>8%
    assert lfr._classify_stock_state(3.0, 0.09, 7.0, 2.5, False, True, S, True)[0] == "核心共振"
    # 跟随确认：板块进攻+流入+放量
    assert lfr._classify_stock_state(1.0, 0.03, 3.0, 1.5, False, False, S, False)[0] == "跟随确认"
    # 缺数据不猜值：fund None → 观察
    assert lfr._classify_stock_state(None, None, 3.0, 1.5, False, False, S, None)[0] == "观察"


# ---------------------------------------------------------------------------
# 个股层 fail-closed 与服务路径
# ---------------------------------------------------------------------------

def test_stock_layer_blocked_for_replay_or_newer_session():
    _autoclear_cache()
    payloads = [_snap("2026-10-30", [_item("半导体")])]
    patches = _patch_loaders(payloads, [_pulse_row("2026-10-30")])
    # 2026-11-04：回放/新时段改读逐股资金日档；无档仍 fail-closed（离线：读档 mock 为无档）
    no_archive = patch.object(stock_fund_archive, "get_archived_board_stocks", return_value=None)
    for p in (*patches, no_archive):
        p.start()
    try:
        blocked = lfr.get_linkage_fund_radar_stocks("BK0001", "2026-10-28")
        assert blocked["available"] is False
        assert [w["code"] for w in blocked["risk_warnings"]] == ["SECTOR_OK_STOCK_MISSING"]
        assert any("无逐股资金归档" in w["message"] for w in blocked["risk_warnings"])
    finally:
        for p in (*patches, no_archive):
            p.stop()

    with patch.object(lfr, "_latest_ready_trade_date", return_value="2026-10-30"), \
         patch.object(lfr, "_newer_session_exists", return_value=True), \
         patch.object(stock_fund_archive, "get_archived_board_stocks", return_value=None):
        blocked2 = lfr.get_linkage_fund_radar_stocks("BK0001")
        assert blocked2["available"] is False


def test_stock_layer_serves_latest_session_with_join_and_states():
    _autoclear_cache()
    items = [_item("半导体", board_code="BK0001", pct_chg=3.4, today_net_yi=42.0)]
    payloads = [_snap("2026-10-30", items)]
    drill = {
        "sector": "半导体", "board_code": "BK0001", "found": True,
        "source": "eastmoney", "trade_date": "2026-10-30", "total": 2,
        "fund_available": True, "fund_coverage": 2, "fund_source": "eastmoney",
        "stocks": [
            {"symbol": "600001", "ts_code": "600001.SH", "name": "龙头股", "pct_chg": 10.0,
             "amount_yi": 20.0, "fund_net_yi": 3.0, "turnover_pct": 15.0, "vol_multiple": 2.5},
            {"symbol": "600002", "ts_code": "600002.SH", "name": "跟随股", "pct_chg": 3.0,
             "amount_yi": 10.0, "fund_net_yi": 0.5, "turnover_pct": 5.0, "vol_multiple": 1.3},
            {"symbol": "600003", "ts_code": "600003.SH", "name": "背离股", "pct_chg": -0.2,
             "amount_yi": 8.0, "fund_net_yi": 0.8, "turnover_pct": 4.0, "vol_multiple": 1.1},
            {"symbol": "600004", "ts_code": "600004.SH", "name": "退潮股", "pct_chg": -3.0,
             "amount_yi": 6.0, "fund_net_yi": -1.0, "turnover_pct": 3.0, "vol_multiple": 0.8},
            {"symbol": "600005", "ts_code": "600005.SH", "name": "缺资股", "pct_chg": 1.0,
             "amount_yi": 5.0, "fund_net_yi": None, "turnover_pct": 2.0, "vol_multiple": 1.0},
        ],
    }
    pool = {"stocks": [{"symbol": "600001"}]}
    with patch.object(lfr, "_latest_ready_trade_date", return_value="2026-10-30"), \
         patch.object(lfr, "_newer_session_exists", return_value=False), \
         patch.object(sector_history, "list_sector_close_snapshots", return_value=payloads), \
         patch.object(lfr, "_load_ths_limit_ups", return_value={}), \
         patch.object(lfr, "_load_inflow_streaks", return_value={"半导体": 3}), \
         patch.object(tc, "get_market_limit_pool", return_value=pool), \
         patch.object(sector_linkage, "sector_drilldown_stocks", return_value=drill):
        data = lfr.get_linkage_fund_radar_stocks("BK0001")
    assert data["available"] is True
    assert data["sector"]["sector_name"] == "半导体"
    assert data["sector"]["sector_state"] in ("启动", "扩散", "加速", "背离", "拥挤", "退潮", "观察")
    by_name = {r["name"]: r for r in data["stocks"]}
    assert len(by_name) == 5
    leader = by_name["龙头股"]
    assert leader["is_limit_up"] is True          # 涨停池 join
    assert leader["net_inflow"] == 3e8            # 亿 → 元
    assert leader["fund_rank"] == 1
    assert leader["stock_state"] == "核心共振"    # 板块加速+资金第一+占比 15%
    assert by_name["退潮股"]["stock_state"] == "退潮"
    assert by_name["背离股"]["stock_state"] == "资金背离"
    assert by_name["缺资股"]["score_breakdown"][0]["status"] == "missing"
    # 日内新高无源 → 显式 null
    assert leader["new_high_intraday"] is None
    # STICK 层警告：缺资股 → STOCK_FUND_MISSING
    assert any(w["code"] == "STOCK_FUND_MISSING" for w in data["risk_warnings"])


def test_radar_api_routes_registered():
    from fastapi.routing import APIRoute

    import stocks_api

    paths = {r.path for r in stocks_api.router.routes if isinstance(r, APIRoute)}
    assert any(p.endswith("/market/linkage-fund-radar") for p in paths)
    assert any(p.endswith("/market/linkage-fund-radar/sectors/{board_code}/stocks") for p in paths)
