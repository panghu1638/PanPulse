# -*- coding: utf-8 -*-
"""板块多空制衡力场（Balance Bubbles）后端只读聚合单测（纯离线）。"""
from __future__ import annotations

import json
import sqlite3

import pytest
from fastapi import HTTPException

import sector_balance_timeline as sbt
import stocks_api


def _create_memory_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute(
        """
        CREATE TABLE market_sector_snapshots (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            trade_date    TEXT NOT NULL,
            snapshot_key  TEXT NOT NULL,
            source        TEXT NOT NULL,
            payload       TEXT NOT NULL,
            created_at    TEXT DEFAULT (datetime('now','localtime')),
            UNIQUE(trade_date, snapshot_key, source)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE market_limit_snapshots (
            trade_date TEXT NOT NULL,
            bucket_ts  TEXT NOT NULL,
            direction  TEXT NOT NULL,
            total      INTEGER NOT NULL,
            symbols    TEXT NOT NULL DEFAULT '[]',
            streaks    TEXT NOT NULL DEFAULT '{}',
            updated_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (trade_date, bucket_ts, direction)
        )
        """
    )
    return conn


def _make_payload(
    trade_date: str,
    items: list[dict],
    *,
    super_large_yi: float | None = 10.0,
    large_yi: float | None = 5.0,
    status: str = "ready",
) -> str:
    market = {"tier_method": "ths_market_v1"}
    if super_large_yi is not None and large_yi is not None:
        market["super_large_net_yi"] = super_large_yi
        market["large_net_yi"] = large_yi
    return json.dumps(
        {
            "schema_version": 10,
            "status": status,
            "trade_date": trade_date,
            "stock_level": {"market": market},
            "items": items,
        },
        ensure_ascii=False,
    )


def _insert_slot(
    conn: sqlite3.Connection,
    trade_date: str,
    hhmm: str,
    items: list[dict],
    *,
    super_large_yi: float | None = 10.0,
    large_yi: float | None = 5.0,
    status: str = "ready",
    source: str = sbt.SNAPSHOT_SOURCE,
) -> None:
    conn.execute(
        "INSERT INTO market_sector_snapshots (trade_date, snapshot_key, source, payload) "
        "VALUES (?, ?, ?, ?)",
        (
            trade_date,
            f"{trade_date} {hhmm}",
            source,
            _make_payload(
                trade_date,
                items,
                super_large_yi=super_large_yi,
                large_yi=large_yi,
                status=status,
            ),
        ),
    )


def _insert_broken(conn: sqlite3.Connection, trade_date: str, hhmm: str, total: int) -> None:
    conn.execute(
        "INSERT INTO market_limit_snapshots (trade_date, bucket_ts, direction, total) "
        "VALUES (?, ?, 'broken', ?)",
        (trade_date, f"{trade_date} {hhmm}", total),
    )


def test_full_26_slots_prefix_peaks_pullback_and_inflections():
    conn = _create_memory_db()
    td = "2026-12-08"

    for idx, slot in enumerate(sbt.BALANCE_TIME_SLOTS):
        # 模拟 2026-12-08 节奏：09:40 银行达峰、10:10 主力翻正、13:00 科技见顶、13:30 急撤
        if slot == "09:30":
            bank_pct, bank_net = 0.10, 0.20
            semi_pct, semi_net = -0.10, -2.0
            sl, lg = -10.0, -5.0
        elif slot == "09:40":
            bank_pct, bank_net = 0.93, 2.69
            semi_pct, semi_net = -1.53, -20.78
            sl, lg = -25.0, -46.0
        elif slot == "10:10":
            bank_pct, bank_net = 0.34, -5.02
            semi_pct, semi_net = 2.16, -4.29
            sl, lg = 27.0, 30.0  # 主力穿零翻正
        elif slot == "13:00":
            bank_pct, bank_net = -0.71, -18.42
            semi_pct, semi_net = 5.39, 41.46  # 科技见顶
            sl, lg = 180.0, 232.0
        elif slot == "13:30":
            bank_pct, bank_net = -0.40, -18.92
            semi_pct, semi_net = 3.52, 68.37  # 半小时急撤 -1.87%
            sl, lg = 206.0, 277.0
        elif slot == "15:00":
            bank_pct, bank_net = -0.15, -17.99
            semi_pct, semi_net = 4.79, 101.61
            sl, lg = 285.0, 370.0
        else:
            bank_pct = 0.20 if idx < 5 else -0.50
            bank_net = -2.0 if idx < 5 else -15.0
            semi_pct = 1.0 if idx < 13 else 4.2
            semi_net = 10.0 if idx < 13 else 70.0
            sl, lg = (-5.0, -5.0) if idx < 4 else (100.0, 100.0)

        items = [
            {
                "sector": "银行",
                "board_code": "BK0475",
                "board_kind": "industry",
                "side": "defense",
                "is_dynamic": False,
                "pct_chg": bank_pct,
                "today_net_yi": bank_net,
                "amount_yi": 360.0,
                "up_ratio": 47.6,
            },
            {
                "sector": "半导体",
                "board_code": "BK1036",
                "board_kind": "industry",
                "side": "technology",
                "is_dynamic": False,
                "pct_chg": semi_pct,
                "today_net_yi": semi_net,
                "amount_yi": 2180.0,
                "up_ratio": 95.2,
            },
            {
                "sector": "互联网金融",
                "board_code": "BK0600",
                "board_kind": "theme",
                "side": "finance",
                "is_dynamic": True,
                "pct_chg": 1.55,
                "today_net_yi": -17.06,
                "amount_yi": 983.5,
                "up_ratio": 75.0,
            },
            {
                "sector": "回购计划",
                "board_code": "BK1737",
                "board_kind": "theme",
                "side": "emerging",
                "is_dynamic": True,
                "pct_chg": 3.48,
                "today_net_yi": 153.8,
                "amount_yi": 4699.1,
                "up_ratio": 90.0,
            },
        ]
        _insert_slot(conn, td, slot, items, super_large_yi=sl, large_yi=lg)

    # 模拟 13:00 缺炸板桶，11:30=13 -> 13:10=23
    _insert_broken(conn, td, "09:30", 0)
    _insert_broken(conn, td, "11:30", 13)
    _insert_broken(conn, td, "13:10", 23)
    _insert_broken(conn, td, "15:00", 25)
    conn.commit()

    res = sbt.get_sector_balance_timeline(
        td,
        conn=conn,
        now_shanghai=sbt.datetime(2026, 12, 9, 16, 0, tzinfo=sbt.CN_TZ),
    )
    assert res["trade_date"] == td
    assert res["status"] == "ready"
    assert res["degraded"] is False
    assert res["available_frames"] == 26
    assert res["total_frames"] == 26
    assert res["as_of"] == "15:00"
    assert res["missing_times"] == []
    assert res["broad_concept_count"] == 1

    frame_by_time = {f["time"]: f for f in res["frames"]}
    # 13:00 板块帧存在，broken_count 缺失必须为 None（不得标 missing=True 或前填 13）
    assert frame_by_time["13:00"]["missing"] is False
    assert frame_by_time["13:00"]["broken_count"] is None
    assert frame_by_time["13:10"]["broken_count"] == 23

    # 防前视验证：10:10 时的半导体看不到 13:00 的 +5.39% 峰值
    semi_1010 = next(x for x in frame_by_time["10:10"]["items"] if x["sector"] == "半导体")
    assert semi_1010["peak_pct"] == 2.16
    assert semi_1010["peak_time"] == "10:10"
    assert semi_1010["pullback_pct"] == 0.0

    # 13:30 时的半导体准确看到 13:00 的 +5.39% 峰值并算出 1.87% 回撤
    semi_1330 = next(x for x in frame_by_time["13:30"]["items"] if x["sector"] == "半导体")
    assert semi_1330["peak_pct"] == 5.39
    assert semi_1330["peak_time"] == "13:00"
    assert semi_1330["pullback_pct"] == pytest.approx(1.87, abs=1e-2)

    # 15:00 银行：09:40 达峰 +0.93% / +2.69亿 -> 收盘 -0.15% / -17.99亿
    bank_summary = res["summary"]["银行"]
    assert bank_summary["peak_pct"] == 0.93
    assert bank_summary["peak_time"] == "09:40"
    assert bank_summary["pullback_pct"] == pytest.approx(1.08, abs=1e-2)
    assert bank_summary["peak_net_yi"] == 2.69
    assert bank_summary["flow_giveback_yi"] == pytest.approx(20.68, abs=1e-2)

    # 宽概念标记校验
    assert res["summary"]["回购计划"]["is_broad_concept"] is True
    assert res["summary"]["互联网金融"]["is_broad_concept"] is False
    assert res["summary"]["银行"]["is_broad_concept"] is False

    # 三类拐点自动检出
    kinds_by_time = {(inf["kind"], inf["time"]) for inf in res["inflections"]}
    assert ("main_cross_zero", "10:10") in kinds_by_time
    assert ("tech_peak", "13:00") in kinds_by_time
    assert ("broken_surge", "13:10") in kinds_by_time


def test_same_frame_duplicate_sector_prefers_fixed_industry():
    """实盘 2026-12-08 09:50~10:30 出现固定行业 白酒(BK1277) 与动态概念 白酒(BK0896) 同名冲突。"""
    conn = _create_memory_db()
    td = "2026-12-08"
    _insert_slot(
        conn,
        td,
        "10:10",
        [
            {
                "sector": "白酒",
                "board_code": "BK0896",
                "board_kind": "theme",
                "side": "defense",
                "is_dynamic": True,
                "pct_chg": 0.39,
                "today_net_yi": 2.37,
                "amount_yi": 127.02,
                "up_ratio": 60.0,
            },
            {
                "sector": "白酒",
                "board_code": "BK1277",
                "board_kind": "industry",
                "side": "defense",
                "is_dynamic": False,
                "pct_chg": -2.18,
                "today_net_yi": -2.02,
                "amount_yi": 75.05,
                "up_ratio": 15.0,
            },
        ],
    )
    conn.commit()

    res = sbt.get_sector_balance_timeline(
        td,
        conn=conn,
        now_shanghai=sbt.datetime(2026, 12, 9, 16, 0, tzinfo=sbt.CN_TZ),
    )
    f1010 = next(f for f in res["frames"] if f["time"] == "10:10")
    assert len(f1010["items"]) == 1
    baijiu = f1010["items"][0]
    assert baijiu["board_code"] == "BK1277"
    assert baijiu["is_dynamic"] is False
    assert baijiu["pct_chg"] == -2.18
    assert baijiu["peak_pct"] == -2.18


def test_broad_concept_filter_matrix():
    for broad_name in [
        "回购计划",
        "央国企改革",
        "央企国企改革",
        "专精特新",
        "股东户数减少",
        "股东户数增加",
        "反转股",
        "福建自贸区",
        "2026中报预增",
    ]:
        assert sbt.is_broad_concept(broad_name, is_dynamic=True, board_kind="theme") is True

    # 核心概念与固定板块绝不误杀
    for keep_name, is_dyn in [
        ("互联网金融", True),
        ("商业航天", True),
        ("人形机器人", True),
        ("算力租赁", True),
        ("AI芯片", True),
        ("可控核聚变", True),
        ("银行", False),
        ("半导体", False),
        ("CPO", False),
        ("红利", False),
        ("消费", False),
        ("专精特新", False),  # 固定跟踪池优先级保护
    ]:
        assert sbt.is_broad_concept(keep_name, is_dynamic=is_dyn) is False


def test_missing_slots_fail_closed_and_no_broken_false_surge():
    conn = _create_memory_db()
    td = "2026-12-09"
    # 仅落 09:30 与 10:00 两档；09:40 标记 unavailable；09:50 缺失；10:00 首次出现 broken=22（前无非空值）
    _insert_slot(
        conn,
        td,
        "09:30",
        [
            {
                "sector": "银行",
                "board_code": "BK0475",
                "board_kind": "industry",
                "side": "defense",
                "is_dynamic": False,
                "pct_chg": 0.5,
                "today_net_yi": 1.0,
                "amount_yi": 20.0,
                "up_ratio": 70.0,
            }
        ],
        super_large_yi=None,
        large_yi=None,
    )
    _insert_slot(conn, td, "09:40", [], status="unavailable")
    _insert_slot(
        conn,
        td,
        "10:00",
        [
            {
                "sector": "银行",
                "board_code": "BK0475",
                "board_kind": "industry",
                "side": "defense",
                "is_dynamic": False,
                "pct_chg": -0.2,
                "today_net_yi": -3.0,
                "amount_yi": 60.0,
                "up_ratio": 40.0,
            }
        ],
    )
    _insert_broken(conn, td, "10:00", 22)
    conn.commit()

    res = sbt.get_sector_balance_timeline(
        td,
        conn=conn,
        now_shanghai=sbt.datetime(2026, 12, 9, 16, 0, tzinfo=sbt.CN_TZ),
    )
    assert res["status"] == "partial"
    assert res["degraded"] is True
    assert res["available_frames"] == 2
    assert res["as_of"] == "10:00"
    assert len(res["missing_times"]) == 24

    by_t = {f["time"]: f for f in res["frames"]}
    assert by_t["09:30"]["missing"] is False
    assert by_t["09:30"]["market_main_net_yi"] is None
    assert by_t["09:30"]["broken_count"] is None
    assert by_t["09:40"]["missing"] is True
    assert by_t["09:40"]["items"] == []
    assert by_t["09:50"]["missing"] is True
    assert by_t["10:00"]["missing"] is False
    assert by_t["10:00"]["broken_count"] == 22
    # 首个非空 broken=22 前面全为 None，绝不能当成 0 -> 22 误报炸板飙升
    assert not any(inf["kind"] == "broken_surge" for inf in res["inflections"])


def test_api_route_validation_and_sector_alias_decoration(monkeypatch):
    conn = _create_memory_db()
    td = "2026-12-08"
    _insert_slot(
        conn,
        td,
        "15:00",
        [
            {
                "sector": "乘用车",
                "board_code": "BK1200",
                "board_kind": "industry",
                "side": "auto",
                "is_dynamic": False,
                "pct_chg": 1.57,
                "today_net_yi": -2.39,
                "amount_yi": 38.85,
                "up_ratio": 70.0,
            }
        ],
    )
    conn.commit()

    monkeypatch.setattr(
        sbt,
        "get_sector_balance_timeline",
        lambda d=None: sbt._query_timeline(conn, d),
    )

    payload = stocks_api.market_sector_balance_timeline(date=None)
    assert payload["trade_date"] == td
    f1500 = next(f for f in payload["frames"] if f["time"] == "15:00")
    # sector_alias 将 乘用车 -> 汽车整车
    assert f1500["items"][0]["sector"] == "乘用车"
    assert f1500["items"][0]["sector_display"] == "汽车整车"
    assert payload["summary"]["乘用车"]["sector_display"] == "汽车整车"

    with pytest.raises(HTTPException) as exc_info:
        stocks_api.market_sector_balance_timeline(date="2026/12/08")
    assert exc_info.value.status_code == 400


def test_intraday_future_slots_not_marked_missing():
    """P0-3 回归：盘中 10:30 时，未到时点 10:40~15:00 标 future=True 而非 missing=True。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    conn = _create_memory_db()
    td = "2026-12-09"
    morning_slots = ["09:30", "09:40", "09:50", "10:00", "10:10", "10:20", "10:30"]
    for slot in morning_slots:
        _insert_slot(
            conn,
            td,
            slot,
            [
                {
                    "sector": "银行",
                    "board_code": "BK0475",
                    "board_kind": "industry",
                    "side": "defense",
                    "is_dynamic": False,
                    "pct_chg": 0.4,
                    "today_net_yi": 1.2,
                    "amount_yi": 80.0,
                    "up_ratio": 75.0,
                }
            ],
        )
    conn.commit()

    now_1030 = datetime(2026, 12, 9, 10, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
    res = sbt.get_sector_balance_timeline(td, conn=conn, now_shanghai=now_1030)
    assert res["status"] == "ready"
    assert res["degraded"] is False
    assert res["elapsed_frames"] == 7
    assert res["available_frames"] == 7
    assert res["missing_times"] == []
    by_t = {f["time"]: f for f in res["frames"]}
    assert by_t["10:30"]["future"] is False
    assert by_t["10:30"]["missing"] is False
    assert by_t["10:40"]["future"] is True
    assert by_t["10:40"]["missing"] is False
    assert by_t["15:00"]["future"] is True


def test_quote_degraded_frame_fail_closed_and_overlap_clone_folding():
    """P0-2 & P1-4 回归：pct_chg 缺失>50% 的降级帧标 quote_degraded=True 不污染峰值；重叠克隆板折叠。"""
    conn = _create_memory_db()
    td = "2026-10-12"
    _insert_slot(
        conn,
        td,
        "14:50",
        [
            {
                "sector": "半导体",
                "board_code": "BK1036",
                "board_kind": "industry",
                "side": "technology",
                "is_dynamic": False,
                "pct_chg": 3.5,
                "today_net_yi": 50.0,
                "amount_yi": 1500.0,
                "up_ratio": 90.0,
            },
            {
                "sector": "芯片概念",
                "board_code": "BK0891",
                "board_kind": "theme",
                "side": "technology",
                "is_dynamic": True,
                "pct_chg": 3.8,
                "today_net_yi": 80.0,
                "amount_yi": 2200.0,
                "up_ratio": 88.0,
            },
            {
                "sector": "大盘成长",
                "board_code": "BK9001",
                "board_kind": "theme",
                "side": "emerging",
                "is_dynamic": True,
                "pct_chg": 2.0,
                "today_net_yi": 30.0,
                "amount_yi": 2000.0,
                "up_ratio": 80.0,
            },
        ],
    )
    _insert_slot(
        conn,
        td,
        "15:00",
        [
            {
                "sector": "半导体",
                "board_code": "BK1036",
                "board_kind": "industry",
                "side": "technology",
                "is_dynamic": False,
                "pct_chg": None,
                "today_net_yi": -40.0,
                "amount_yi": None,
                "up_ratio": None,
            }
        ],
        status="degraded",
    )
    conn.commit()

    res = sbt.get_sector_balance_timeline(
        td,
        conn=conn,
        now_shanghai=sbt.datetime(2026, 12, 9, 16, 0, tzinfo=sbt.CN_TZ),
    )
    assert res["status"] == "partial"
    assert res["degraded"] is True
    assert res["quote_degraded_frames"] == 1
    by_t = {f["time"]: f for f in res["frames"]}
    f1450 = {x["sector"]: x for x in by_t["14:50"]["items"]}
    assert f1450["大盘成长"]["is_broad_concept"] is True
    assert f1450["芯片概念"]["is_overlap_clone"] is True
    assert f1450["半导体"]["is_overlap_clone"] is False

    assert by_t["15:00"]["quote_degraded"] is True
    semi_1500 = by_t["15:00"]["items"][0]
    assert semi_1500["pct_chg"] is None
    assert semi_1500["pullback_pct"] is None
    assert semi_1500["peak_pct"] == 3.5  # 未被 None 破坏


def test_decision_engine_single_source_filter_and_phase_gate_fail_closed():
    """P0-1 & P0-4 回归：固定红利放行、动态宽概念拦截、芯片概念折叠进半导体、相位故障锁主线。"""
    import decision_engine as de

    snapshot = {
        "status": "ready",
        "items": [
            {
                "sector": "红利",
                "board_code": "BK0801",
                "board_kind": "theme",
                "is_dynamic": False,
                "pct_chg": 0.99,
                "up_ratio": 70.0,
                "today_net_yi": -16.15,
                "five_day_net_yi": -10.0,
                "state": "distribution",
            },
            {
                "sector": "回购计划",
                "board_code": "BK1737",
                "board_kind": "theme",
                "is_dynamic": True,
                "pct_chg": 3.48,
                "up_ratio": 93.0,
                "today_net_yi": 153.8,
                "five_day_net_yi": 50.0,
                "state": "sustained_inflow",
            },
            {
                "sector": "半导体",
                "board_code": "BK1036",
                "board_kind": "industry",
                "is_dynamic": False,
                "pct_chg": 4.79,
                "up_ratio": 95.0,
                "today_net_yi": 101.6,
                "five_day_net_yi": 200.0,
                "state": "sustained_inflow",
            },
            {
                "sector": "芯片概念",
                "board_code": "BK0891",
                "board_kind": "theme",
                "is_dynamic": True,
                "pct_chg": 4.03,
                "up_ratio": 92.0,
                "today_net_yi": 118.1,
                "five_day_net_yi": 180.0,
                "state": "sustained_inflow",
            },
        ],
    }

    states = de.build_decision_states(
        [],
        {"direct_sector_funds": snapshot, "items": [], "defense_items": []},
        {"items": []},
        None,
        market_phase=None,
        regime_phase=None,
        phase_gate_failed=True,
    )
    names = [s["sector"] for s in states]
    assert "红利" in names
    assert "半导体" in names
    assert "回购计划" not in names
    assert "芯片概念" not in names  # 已折叠至固定板块 半导体

    semi = next(s for s in states if s["sector"] == "半导体")
    # phase_gate_failed=True 严格 fail-closed：不得解锁「共振确认」
    assert semi["decision_state"] != "mainline"


def test_market_board_stocks_degraded_empty_instead_of_500(monkeypatch):
    """P0-1 回归：东财冷却且本地无成分归档时返回结构化降级空态而非 500。"""
    import tushare_client as tc

    def _raise_missing(code: str, limit: int = 12):
        raise RuntimeError(f"板块成分无档: {code}")

    monkeypatch.setattr(tc, "get_market_board_stocks", _raise_missing)
    res = stocks_api.market_board_stocks("BK1737", limit=12)
    assert res["board_code"] == "BK1737"
    assert res["stocks"] == []
    assert res["total"] == 0
    assert res["degraded"] is True



# ---------------- 2026-12-10 盘中特别版 + 实证法庭 Shadow 特征 ----------------

GROWTH_NAMES = [f"成长{i:02d}" for i in range(10)]


def _insert_slot_payload(
    conn: sqlite3.Connection,
    trade_date: str,
    hhmm: str,
    items: list[dict],
    *,
    super_large_yi: float | None = 10.0,
    large_yi: float | None = 5.0,
    status: str = "ready",
    extra: dict | None = None,
    created_at: str | None = None,
) -> None:
    """落一档快照：payload 可附加 captured_at/generated_at/backfilled，表列 created_at 可显式指定。"""
    payload = json.loads(
        _make_payload(trade_date, items, super_large_yi=super_large_yi, large_yi=large_yi, status=status)
    )
    payload.update(extra or {})
    conn.execute(
        "INSERT INTO market_sector_snapshots (trade_date, snapshot_key, source, payload, created_at) "
        "VALUES (?, ?, ?, ?, COALESCE(?, datetime('now','localtime')))",
        (trade_date, f"{trade_date} {hhmm}", sbt.SNAPSHOT_SOURCE, json.dumps(payload, ensure_ascii=False), created_at),
    )


def _growth_items(pct: float, net: float = 1.0) -> list[dict]:
    """10 个固定科技行业板块（纯行业口径），涨幅按序号微扰便于逐板核对 delta。"""
    return [
        {
            "sector": name,
            "board_code": f"BK9{idx:03d}",
            "board_kind": "industry",
            "side": "technology",
            "is_dynamic": False,
            "pct_chg": round(pct + idx * 0.01, 2),
            "today_net_yi": net,
            "amount_yi": 100.0,
            "up_ratio": 60.0,
        }
        for idx, name in enumerate(GROWTH_NAMES)
    ]


def _growth_mean(pct: float) -> float:
    """10 个成长板块等权均涨（与被测聚合同一组浮点输入，规避半分位四舍五入歧义）。"""
    return round(sum(round(pct + idx * 0.01, 2) for idx in range(10)) / 10, 2)


def _bank_item(pct: float, net: float) -> dict:
    return {
        "sector": "银行",
        "board_code": "BK0475",
        "board_kind": "industry",
        "side": "defense",
        "is_dynamic": False,
        "pct_chg": pct,
        "today_net_yi": net,
        "amount_yi": 360.0,
        "up_ratio": 47.6,
    }


def _sync_fade_day(conn: sqlite3.Connection, td: str, *, close_pct: float = -1.0, until: str = "15:00") -> None:
    """全天脚本：09:40 主力穿零翻正、10:00 科技峰→10:10 回撤 0.6%、10:10 炸板飙升、
    10:20 相对 10:00 触发 20m 同步普吐（纯行业均涨跌 -1.1%、全市场主力 -115 亿）。
    until=只落截至该档的快照（盘中场景：未到时点不可能有快照）。"""
    script = {
        "09:30": (0.2, 1.0, -10.0),
        "09:40": (0.5, 1.0, 5.0),
        "09:50": (0.6, 1.0, 10.0),
        "10:00": (0.8, 1.0, 15.0),
        "10:10": (0.2, 1.0, 15.0),
        "10:20": (-0.3, -2.0, -100.0),
    }
    for slot in sbt.BALANCE_TIME_SLOTS:
        if slot > until:
            break
        pct, net, mkt = script.get(slot, (-0.3, -2.0, -100.0))
        if slot == "15:00":
            pct, net = close_pct, -5.0
        _insert_slot(conn, td, slot, _growth_items(pct, net), super_large_yi=mkt - 5.0, large_yi=5.0)
    _insert_broken(conn, td, "09:30", 5)
    _insert_broken(conn, td, "10:10", 18)
    if until == "15:00":
        _insert_broken(conn, td, "15:00", 19)
    conn.commit()


NOW_NEXT_DAY = sbt.datetime(2026, 12, 9, 16, 0, tzinfo=sbt.CN_TZ)
NOW_1020 = sbt.datetime(2026, 12, 4, 10, 20, 30, tzinfo=sbt.CN_TZ)


def test_is_pure_industry_item_single_source_matches_frontend_scope():
    assert sbt.WEIGHT_BENCHMARK_SECTORS == frozenset(
        {"银行", "白酒", "保险", "证券", "电力", "石油", "红利", "煤炭", "消费", "互联网金融"}
    )
    assert sbt.HAVEN_SECTORS == frozenset({"黄金", "银行", "白酒", "红利", "电力", "石油", "煤炭", "保险"})

    base = {"sector": "X", "is_dynamic": False, "board_kind": "industry", "is_broad_concept": False}
    assert sbt.is_pure_industry_item(base) is True
    # 动态板：industry 留、theme/concept 剔
    assert sbt.is_pure_industry_item({**base, "is_dynamic": True, "board_kind": "industry"}) is True
    assert sbt.is_pure_industry_item({**base, "is_dynamic": True, "board_kind": "theme"}) is False
    assert sbt.is_pure_industry_item({**base, "is_dynamic": True, "board_kind": ""}) is False
    # 宽概念 / 重叠克隆板一律剔除（即便 board_kind=industry）
    assert sbt.is_pure_industry_item({**base, "is_broad_concept": True}) is False
    assert sbt.is_pure_industry_item({**base, "is_overlap_clone": True}) is False


def test_frames_keep_captured_at_and_backfilled_with_priority():
    conn = _create_memory_db()
    td = "2026-12-09"
    _insert_slot_payload(
        conn, td, "09:30", _growth_items(0.3), created_at="2026-12-09 09:30:09",
        extra={"captured_at": "2026-12-09T09:30:08+08:00", "backfilled": False},
    )
    _insert_slot_payload(
        conn, td, "09:40", _growth_items(0.4), created_at="2026-12-09 09:40:39",
        extra={"generated_at": "2026-12-09T09:40:39+08:00", "backfilled": True},
    )
    _insert_slot_payload(conn, td, "09:50", _growth_items(0.5), created_at="2026-12-09 09:50:04")
    conn.commit()

    res = sbt.get_sector_balance_timeline(td, conn=conn, now_shanghai=NOW_NEXT_DAY)
    by_t = {f["time"]: f for f in res["frames"]}
    # payload.captured_at 最优先
    assert by_t["09:30"]["captured_at"] == "2026-12-09T09:30:08+08:00"
    assert by_t["09:30"]["backfilled"] is False
    # 其次 payload.generated_at；backfilled 诚实透传
    assert by_t["09:40"]["captured_at"] == "2026-12-09T09:40:39+08:00"
    assert by_t["09:40"]["backfilled"] is True
    # 皆无则回退表 created_at
    assert by_t["09:50"]["captured_at"] == "2026-12-09 09:50:04"
    assert by_t["09:50"]["backfilled"] is False
    # 真缺档帧：captured_at=None / backfilled=False
    assert by_t["10:00"]["missing"] is True
    assert by_t["10:00"]["captured_at"] is None
    assert by_t["10:00"]["backfilled"] is False

    # 全天无档的 unavailable 载荷每帧也带这两个键（前端类型稳定）
    empty = sbt.get_sector_balance_timeline("2026-12-05", conn=conn, now_shanghai=NOW_NEXT_DAY)
    assert empty["status"] == "unavailable"
    assert all("captured_at" in f and "backfilled" in f for f in empty["frames"])


def test_old_schema_without_created_at_column_still_loads_timeline():
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE market_sector_snapshots (trade_date TEXT, snapshot_key TEXT, source TEXT, payload TEXT)"
    )
    conn.execute(
        "CREATE TABLE market_limit_snapshots (trade_date TEXT, bucket_ts TEXT, direction TEXT, "
        "total INTEGER, symbols TEXT, streaks TEXT, updated_at TEXT, PRIMARY KEY (trade_date, bucket_ts, direction))"
    )
    _insert_slot(conn, "2026-12-09", "10:00", _growth_items(0.5), super_large_yi=None, large_yi=None)
    conn.commit()
    res = sbt.get_sector_balance_timeline("2026-12-09", conn=conn, now_shanghai=NOW_NEXT_DAY)
    assert res["available_frames"] == 1
    frame = next(f for f in res["frames"] if f["time"] == "10:00")
    # 旧库无 created_at 兜底列且 payload 无 captured_at：诚实 None，而不是整段误判 unavailable
    assert frame["captured_at"] is None
    assert frame["backfilled"] is False


def test_tech_peak_provisional_intraday_and_final_after_close():
    conn = _create_memory_db()
    td = "2026-12-04"
    _sync_fade_day(conn, td, until="10:20")

    intraday = sbt.get_sector_balance_timeline(td, conn=conn, now_shanghai=NOW_1020)
    assert any(f["future"] for f in intraday["frames"])
    peak_live = next(inf for inf in intraday["inflections"] if inf["kind"] == "tech_peak")
    assert peak_live["time"] == "10:00"
    assert peak_live["provisional"] is True
    assert peak_live["label"] == "科技暂峰"
    assert "盘中暂定峰，收盘前可能重绘" in peak_live["detail"]
    assert peak_live["backfilled"] is False

    closed = sbt.get_sector_balance_timeline(td, conn=conn, now_shanghai=sbt.datetime(2026, 12, 5, 16, 0, tzinfo=sbt.CN_TZ))
    assert not any(f["future"] for f in closed["frames"])
    peak_final = next(inf for inf in closed["inflections"] if inf["kind"] == "tech_peak")
    assert peak_final["provisional"] is False
    assert peak_final["label"] == "科技见顶"
    assert "重绘" not in peak_final["detail"]

    # 所有拐点条目都带来源帧 backfilled 标记
    # 盘中（同一份快照，now=次日收盘后）：10:00 之后仅 10:10/10:20 两帧，回撤 0.6% 仍成立 → 同样检出见顶
    assert {inf["kind"] for inf in closed["inflections"]} == {"main_cross_zero", "tech_peak", "broken_surge"}
    # 所有拐点条目都带来源帧 backfilled 标记
    for inf in closed["inflections"]:
        assert isinstance(inf["backfilled"], bool)


def test_intraday_balance_delta_latest_compare_and_marginal_fields():
    conn = _create_memory_db()
    td = "2026-12-04"
    _sync_fade_day(conn, td, until="10:20")

    res = sbt.get_intraday_balance_delta(td, conn=conn, now_shanghai=NOW_1020)
    assert res["mode"] == "intraday_delta"
    assert res["trade_date"] == td
    assert res["status"] == "ready"
    assert res["degraded"] is False
    # 盘中 10:20：已过 6 档、后 20 档未到
    assert res["elapsed_frames"] == 6
    assert res["available_frames"] == 6
    assert res["quote_degraded_frames"] == 0
    assert res["total_frames"] == 26
    assert res["missing_times"] == []
    assert res["as_of"] == "10:20"
    assert res["compare_time"] == "10:00"
    assert res["compare_window_minutes"] == 20
    assert res["latest_frame"]["time"] == "10:20"
    assert res["latest_frame"]["future"] is False
    assert res["latest_frame"]["quote_degraded"] is False
    assert "frames" not in res and "summary" not in res

    item0 = res["latest_frame"]["items"][0]
    # 10:20 vs 10:00：涨幅 -0.30 - 0.80 = -1.10；主力 -2.0 - 1.0 = -3.00
    assert item0["prev_pct_chg"] == 0.8
    assert item0["prev_today_net_yi"] == 1.0
    assert item0["delta_pct_chg"] == -1.1
    assert item0["delta_net_yi"] == -3.0
    assert item0["delta_flow_rate_pct"] is not None
    assert item0["delta_flow_rate_pct"] == round(-2.0 - 1.0, 2)
    # 保留原有防前视峰值字段（截至 10:20 的前缀峰值 = 10:00 的 0.80）
    assert item0["peak_pct"] == 0.8
    assert item0["peak_time"] == "10:00"
    assert item0["pullback_pct"] == 1.1
    # 顶部 captured_at 诚实透传最新帧（快照由 _insert_slot 写入，表列 created_at 兜底）
    assert res["captured_at"] == res["latest_frame"]["captured_at"]
    assert res["captured_at"] is not None
    assert res["backfilled"] is False


def test_intraday_balance_delta_compare_order_lunch_break_and_no_compare():
    td = "2026-12-04"
    # 槽位序号：09:30=0 … 11:00=9、11:10=10、11:20=11、11:30=12、13:00=13 …
    at_1305 = sbt.datetime(2026, 12, 4, 13, 5, tzinfo=sbt.CN_TZ)

    # 11:10 行情降级、11:30 干净、13:00 干净：[latest-2]=11:10 降级被跳过 → 取 [latest-1]=11:30
    conn = _create_memory_db()
    _insert_slot(conn, td, "11:00", _growth_items(0.3))
    _insert_slot(conn, td, "11:10", [{**_growth_items(0.4)[0], "pct_chg": None}])  # 覆盖率 0% → 降级
    _insert_slot(conn, td, "11:30", _growth_items(0.5))
    _insert_slot(conn, td, "13:00", _growth_items(0.9))
    conn.commit()
    res = sbt.get_intraday_balance_delta(td, conn=conn, now_shanghai=at_1305)
    assert res["compare_time"] == "11:30"
    # 跨午休 11:30→13:00 按交易槽位差精确计 10 分钟（不是 90 分钟）
    assert res["compare_window_minutes"] == 10
    assert res["latest_frame"]["items"][0]["delta_pct_chg"] == 0.4

    # 11:20 干净、13:00 干净：[latest-2]=11:20 → 20 分钟
    conn_b = _create_memory_db()
    _insert_slot(conn_b, td, "11:20", _growth_items(0.3))
    _insert_slot(conn_b, td, "13:00", _growth_items(0.9))
    conn_b.commit()
    res_b = sbt.get_intraday_balance_delta(td, conn=conn_b, now_shanghai=at_1305)
    assert res_b["compare_time"] == "11:20"
    assert res_b["compare_window_minutes"] == 20

    # 仅 11:10 干净：[latest-2]=11:20 缺、[latest-1]=11:30 缺 → 回落 [latest-3]=11:10 → 30 分钟
    conn_c = _create_memory_db()
    _insert_slot(conn_c, td, "11:10", _growth_items(0.3))
    _insert_slot(conn_c, td, "13:00", _growth_items(0.9))
    conn_c.commit()
    res_c = sbt.get_intraday_balance_delta(td, conn=conn_c, now_shanghai=at_1305)
    assert res_c["compare_time"] == "11:10"
    assert res_c["compare_window_minutes"] == 30

    # 仅 14:30 一档：前三个候选槽（14:10/14:20/14:00）全缺 → 无对比帧，边际字段全 None（绝不抹零）
    conn_d = _create_memory_db()
    _insert_slot(conn_d, td, "14:30", _growth_items(0.9))
    conn_d.commit()
    res_d = sbt.get_intraday_balance_delta(
        td, conn=conn_d, now_shanghai=sbt.datetime(2026, 12, 4, 14, 35, tzinfo=sbt.CN_TZ)
    )
    assert res_d["latest_frame"]["time"] == "14:30"
    assert res_d["compare_time"] is None
    assert res_d["compare_window_minutes"] == 0
    flat = res_d["latest_frame"]["items"][0]
    assert flat["prev_pct_chg"] is None
    assert flat["prev_today_net_yi"] is None
    assert flat["prev_flow_rate_pct"] is None
    assert flat["delta_pct_chg"] is None
    assert flat["delta_net_yi"] is None
    assert flat["delta_flow_rate_pct"] is None
    assert res_d["shadow_metrics"]["market_sync_fade_20m"] == {
        "triggered": False, "avg_delta_pct": None, "delta_market_net_yi": None, "sample_sectors": None,
    }

    # 开盘第二档 09:40：[latest-2] 越界跳过 → [latest-1]=09:30 → 10 分钟
    conn_e = _create_memory_db()
    _insert_slot(conn_e, td, "09:30", _growth_items(0.3))
    _insert_slot(conn_e, td, "09:40", _growth_items(0.9))
    conn_e.commit()
    res_e = sbt.get_intraday_balance_delta(
        td, conn=conn_e, now_shanghai=sbt.datetime(2026, 12, 4, 9, 45, tzinfo=sbt.CN_TZ)
    )
    assert res_e["compare_time"] == "09:30"
    assert res_e["compare_window_minutes"] == 10


def test_intraday_balance_delta_degraded_latest_keeps_money_marginal_and_unavailable_shape():
    conn = _create_memory_db()
    td = "2026-12-04"
    _insert_slot(conn, td, "10:00", _growth_items(0.5, net=1.0))
    _insert_slot(
        conn,
        td,
        "10:10",
        # 最新帧行情降级（pct_chg 覆盖率 0%、amount 缺），但 today_net_yi 仍为真实资金流
        [{**_growth_items(0.6, net=3.5)[0], "pct_chg": None, "amount_yi": None}],
        status="degraded",
    )
    conn.commit()
    at_1015 = sbt.datetime(2026, 12, 4, 10, 15, tzinfo=sbt.CN_TZ)
    res = sbt.get_intraday_balance_delta(td, conn=conn, now_shanghai=at_1015)
    # 最新有效帧本身降级：诚实返回 10:10（绝不拿 10:00 伪装最新）
    assert res["status"] == "partial"
    assert res["degraded"] is True
    assert res["quote_degraded_frames"] == 1
    assert res["as_of"] == "10:10"
    assert res["latest_frame"]["time"] == "10:10"
    assert res["latest_frame"]["quote_degraded"] is True
    # 对比帧照常可取（10:00），窗口 10 分钟——不再因最新帧降级而整段放弃边际
    assert res["compare_time"] == "10:00"
    assert res["compare_window_minutes"] == 10
    degraded_item = res["latest_frame"]["items"][0]
    # 涨跌口径 fail-closed：任一方降级 → prev_pct_chg / delta_pct_chg 一律 None（绝不抹零）
    assert degraded_item["pct_chg"] is None
    assert degraded_item["prev_pct_chg"] is None
    assert degraded_item["delta_pct_chg"] is None
    # 资金口径照常差分：today_net_yi 不依赖行情覆盖率
    assert degraded_item["prev_today_net_yi"] == 1.0
    assert degraded_item["delta_net_yi"] == 2.5
    assert degraded_item["prev_flow_rate_pct"] == 1.0
    assert degraded_item["delta_flow_rate_pct"] is None  # 最新帧 amount 缺 → flow_rate 缺 → 不抹零
    # Shadow 观测基于干净帧：最新帧降级 → 全 None / 不触发
    assert res["shadow_metrics"] == {
        "market_sync_fade_20m": {
            "triggered": False, "avg_delta_pct": None, "delta_market_net_yi": None, "sample_sectors": None,
        },
        "weight_growth_tear": {
            "weight_avg_pct": None, "weight_net_yi": None, "growth_avg_pct": None, "tear_pct": None,
        },
    }

    # 最新帧与对比帧都降级：对比帧只要「有快照」即可用（跳过中间缺档的 10:10），资金边际依然差分
    conn_both = _create_memory_db()
    _insert_slot(conn_both, td, "10:00", [{**_growth_items(0.5, net=-2.0)[0], "pct_chg": None}], status="degraded")
    _insert_slot(conn_both, td, "10:20", [{**_growth_items(0.4, net=4.5)[0], "pct_chg": None}], status="degraded")
    conn_both.commit()
    both = sbt.get_intraday_balance_delta(
        td, conn=conn_both, now_shanghai=sbt.datetime(2026, 12, 4, 10, 25, tzinfo=sbt.CN_TZ)
    )
    assert both["latest_frame"]["quote_degraded"] is True
    assert both["compare_time"] == "10:00"
    assert both["compare_window_minutes"] == 20
    both_item = both["latest_frame"]["items"][0]
    assert both_item["delta_pct_chg"] is None
    assert both_item["prev_pct_chg"] is None
    assert both_item["prev_today_net_yi"] == -2.0
    assert both_item["delta_net_yi"] == 6.5
    assert both_item["prev_flow_rate_pct"] == -2.0  # 金额在、涨跌缺：flow_rate 仍由净额/成交额得出
    assert both_item["delta_flow_rate_pct"] == 6.5
    assert both["shadow_metrics"]["market_sync_fade_20m"]["triggered"] is False
    assert both["shadow_metrics"]["weight_growth_tear"]["tear_pct"] is None

    # 对照：最新帧正常时，降级的候选帧不得当对比帧（涨跌与资金都须可信）
    conn_clean = _create_memory_db()
    _insert_slot(conn_clean, td, "10:00", _growth_items(0.5, net=1.0))
    _insert_slot(conn_clean, td, "10:10", [{**_growth_items(0.6, net=9.0)[0], "pct_chg": None}], status="degraded")
    _insert_slot(conn_clean, td, "10:20", _growth_items(0.9, net=5.0))
    conn_clean.commit()
    clean = sbt.get_intraday_balance_delta(
        td, conn=conn_clean, now_shanghai=sbt.datetime(2026, 12, 4, 10, 25, tzinfo=sbt.CN_TZ)
    )
    assert clean["compare_time"] == "10:00"  # 跳过降级的 10:10
    assert clean["compare_window_minutes"] == 20
    clean_item = clean["latest_frame"]["items"][0]
    assert clean_item["delta_pct_chg"] == 0.4
    assert clean_item["delta_net_yi"] == 4.0

    # 全天无有效帧：unavailable 精简形状
    empty = sbt.get_intraday_balance_delta("2026-12-05", conn=conn, now_shanghai=NOW_NEXT_DAY)
    assert empty["status"] == "unavailable"
    assert empty["captured_at"] is None
    assert empty["backfilled"] is False
    assert empty["latest_frame"] is None
    assert empty["compare_time"] is None
    assert empty["compare_window_minutes"] == 0
    assert empty["events"] == []
    assert empty["shadow_metrics"]["market_sync_fade_20m"]["triggered"] is False
    assert set(empty) == {
        "mode", "trade_date", "as_of", "captured_at", "backfilled", "status", "degraded",
        "available_frames", "elapsed_frames", "quote_degraded_frames", "total_frames",
        "missing_times", "broad_concept_count", "compare_time", "compare_window_minutes",
        "latest_frame", "events", "shadow_metrics",
    }


def test_intraday_balance_delta_events_drop_tech_peak_and_shadow_metrics():
    conn = _create_memory_db()
    td = "2026-12-04"
    _sync_fade_day(conn, td, until="10:20")

    res = sbt.get_intraday_balance_delta(td, conn=conn, now_shanghai=NOW_1020)
    # events 只保留主力穿零 / 炸板飙升；盘中重绘率 58.3% 的 tech_peak 彻底剔除
    assert [(e["kind"], e["time"]) for e in res["events"]] == [
        ("main_cross_zero", "09:40"),  # -10 → +5 翻正
        ("broken_surge", "10:10"),  # 5 → 18 家
        ("main_cross_zero", "10:20"),  # +15 → -100 翻负
    ]
    assert all(e["backfilled"] is False for e in res["events"])
    assert all("provisional" not in e for e in res["events"])
    assert "科技暂峰" not in json.dumps(res, ensure_ascii=False)

    sync = res["shadow_metrics"]["market_sync_fade_20m"]
    # 10:20 vs 10:00：纯行业均涨跌 -1.10% ≤ -0.6，全市场主力 -100 - 15 = -115 亿 ≤ -80 → 触发
    assert sync["triggered"] is True
    assert sync["avg_delta_pct"] == -1.1
    assert sync["delta_market_net_yi"] == -115.0
    assert sync["sample_sectors"] == 10

    # 权重-成长撕裂：脚本里没有权重板块 → 权重组为空 → 对应项 None（不拿 0 伪造）
    tear = res["shadow_metrics"]["weight_growth_tear"]
    assert tear["growth_avg_pct"] == _growth_mean(-0.3)
    assert tear["weight_avg_pct"] is None
    assert tear["weight_net_yi"] is None
    assert tear["tear_pct"] is None


def test_intraday_balance_delta_shadow_sync_fade_needs_20m_and_10_sectors():
    td = "2026-12-04"
    none_sync = {"triggered": False, "avg_delta_pct": None, "delta_market_net_yi": None, "sample_sectors": None}

    # 10:00 → 10:10 同步普吐，但对比窗只有 10 分钟：不得按 20m 口径触发
    conn = _create_memory_db()
    _insert_slot(conn, td, "10:00", _growth_items(0.8), super_large_yi=10.0, large_yi=5.0)
    _insert_slot(conn, td, "10:10", _growth_items(-0.5), super_large_yi=-105.0, large_yi=5.0)
    conn.commit()
    res = sbt.get_intraday_balance_delta(
        td, conn=conn, now_shanghai=sbt.datetime(2026, 12, 4, 10, 15, tzinfo=sbt.CN_TZ)
    )
    assert res["compare_window_minutes"] == 10
    assert res["shadow_metrics"]["market_sync_fade_20m"] == none_sync
    # 撕裂度与对比窗无关：最新帧未降级即可算
    assert res["shadow_metrics"]["weight_growth_tear"]["growth_avg_pct"] == _growth_mean(-0.5)

    # 20 分钟窗但公共纯行业板块不足 10 个：同样不触发、样本数诚实 None
    conn_b = _create_memory_db()
    narrow = _growth_items(0.8)[:6]
    _insert_slot(conn_b, td, "10:00", narrow, super_large_yi=10.0, large_yi=5.0)
    _insert_slot(
        conn_b, td, "10:20", [{**it, "pct_chg": -0.5} for it in narrow], super_large_yi=-105.0, large_yi=5.0
    )
    conn_b.commit()
    res_b = sbt.get_intraday_balance_delta(
        td, conn=conn_b, now_shanghai=sbt.datetime(2026, 12, 4, 10, 25, tzinfo=sbt.CN_TZ)
    )
    assert res_b["compare_window_minutes"] == 20
    assert res_b["shadow_metrics"]["market_sync_fade_20m"] == none_sync

    # 20 分钟窗 + 10 个公共板块，但全市场主力边际未达 -80 亿：不触发且如实给出数值
    conn_c = _create_memory_db()
    for slot in ("10:00", "10:10", "10:20"):
        pct = 0.8 if slot != "10:20" else -0.5
        _insert_slot(conn_c, td, slot, _growth_items(pct), super_large_yi=0.0, large_yi=5.0)
    conn_c.commit()
    res_c = sbt.get_intraday_balance_delta(
        td, conn=conn_c, now_shanghai=sbt.datetime(2026, 12, 4, 10, 25, tzinfo=sbt.CN_TZ)
    )
    assert res_c["shadow_metrics"]["market_sync_fade_20m"] == {
        "triggered": False, "avg_delta_pct": -1.3, "delta_market_net_yi": 0.0, "sample_sectors": 10,
    }


def test_intraday_balance_delta_weight_growth_tear_on_latest_frame():
    conn = _create_memory_db()
    td = "2026-12-04"
    items = [
        _bank_item(0.50, -3.0),
        {**_bank_item(0.30, 2.0), "sector": "白酒", "board_code": "BK1277"},
        {**_bank_item(6.00, 9.0), "sector": "黄金"},  # 避险：既不进权重组也不进成长组
        *[{**it, "pct_chg": 1.2} for it in _growth_items(1.2, 4.0)],
        # 宽概念剔除（纯行业口径）
        {**_bank_item(3.00, 50.0), "sector": "回购计划", "is_dynamic": True, "board_kind": "theme"},
    ]
    for slot in ("14:30", "14:40", "14:50"):
        _insert_slot(conn, td, slot, items)
    conn.commit()
    res = sbt.get_intraday_balance_delta(
        td, conn=conn, now_shanghai=sbt.datetime(2026, 12, 4, 14, 55, tzinfo=sbt.CN_TZ)
    )
    tear = res["shadow_metrics"]["weight_growth_tear"]
    assert tear["weight_avg_pct"] == 0.4  # (0.50 + 0.30) / 2
    assert tear["weight_net_yi"] == -1.0  # -3.0 + 2.0
    assert tear["growth_avg_pct"] == 1.2
    assert tear["tear_pct"] == -0.8
    # 三帧同值：20m 窗（14:50 vs 14:30）边际全 0 → 不触发，但数值如实；
    # 样本数=公共纯行业板块 13（银行/白酒/黄金 + 10 成长；宽概念回购计划不计）
    assert res["shadow_metrics"]["market_sync_fade_20m"] == {
        "triggered": False, "avg_delta_pct": 0.0, "delta_market_net_yi": 0.0, "sample_sectors": 13,
    }


def test_intraday_balance_delta_json_under_60kb_with_81_sectors():
    import sector_alias

    conn = _create_memory_db()
    td = "2026-12-04"
    wide = [
        {
            "sector": f"行业{idx:03d}",
            "board_code": f"BK1{idx:03d}",
            "board_kind": "industry",
            "side": "technology",
            "taxonomy_level": "standalone",
            "is_dynamic": False,
            "pct_chg": round((idx % 7) * 0.37 - 1.0, 2),
            "today_net_yi": round((idx % 11) * 3.3 - 15.0, 2),
            "amount_yi": round(50.0 + idx * 9.5, 2),
            "up_ratio": 50.0 + (idx % 30),
        }
        for idx in range(81)
    ]
    for slot in sbt.BALANCE_TIME_SLOTS:
        _insert_slot(conn, td, slot, wide)
    conn.commit()

    res = sbt.get_intraday_balance_delta(td, conn=conn, now_shanghai=NOW_NEXT_DAY)
    assert len(res["latest_frame"]["items"]) == 81
    assert res["compare_time"] == "14:40"
    wire = json.dumps(sector_alias.decorate_response(res), ensure_ascii=False).encode("utf-8")
    assert len(wire) < 60 * 1024
    # 同日全量 26 档载荷作对照：精简载荷必须显著更小
    full = json.dumps(
        sector_alias.decorate_response(
            sbt.get_sector_balance_timeline(td, conn=conn, now_shanghai=NOW_NEXT_DAY)
        ),
        ensure_ascii=False,
    ).encode("utf-8")
    assert len(wire) * 5 < len(full)


def test_compute_daily_balance_shadow_features_trigger_fwd_and_scan_window():
    conn = _create_memory_db()
    td = "2026-11-20"  # 已完结交易日（相对真实时钟恒为历史，不产生 future 帧）
    _sync_fade_day(conn, td, close_pct=-1.0)
    feats = sbt.compute_daily_balance_shadow_features(conn, td)
    # 首次触发 10:20（相对 10:00）；fwd = 收盘 -1.0 − 触发时 -0.3 = -0.70（逐板同偏移，均值一致）
    assert feats["sync_fade_20m_triggered"] == 1
    assert feats["sync_fade_20m_time"] == "10:20"
    assert feats["sync_fade_20m_fwd_pct"] == -0.7
    assert feats["weight_growth_tear_pct"] is None  # 无权重板块 → 成长侧有、权重侧空 → None

    # 触发只认 09:50~14:00：普吐挪到 14:10（相对 14:00）不计触发，全天有效帧 >=10 → 诚实记 0
    conn_b = _create_memory_db()
    for slot in sbt.BALANCE_TIME_SLOTS:
        pct, mkt = (0.5, 30.0) if slot <= "14:00" else (-0.5, -90.0)
        _insert_slot(conn_b, td, slot, _growth_items(pct), super_large_yi=mkt - 5.0, large_yi=5.0)
    conn_b.commit()
    late = sbt.compute_daily_balance_shadow_features(conn_b, td)
    assert late["sync_fade_20m_triggered"] == 0
    assert late["sync_fade_20m_time"] is None
    assert late["sync_fade_20m_fwd_pct"] is None

    # 边界：普吐恰在 14:00（扫描区间最后一档，相对 13:40）→ 计触发
    conn_c = _create_memory_db()
    for slot in sbt.BALANCE_TIME_SLOTS:
        pct, mkt = (0.5, 30.0) if slot <= "13:50" else (-0.5, -90.0)
        _insert_slot(conn_c, td, slot, _growth_items(pct), super_large_yi=mkt - 5.0, large_yi=5.0)
    conn_c.commit()
    edge = sbt.compute_daily_balance_shadow_features(conn_c, td)
    assert edge["sync_fade_20m_triggered"] == 1
    assert edge["sync_fade_20m_time"] == "14:00"
    assert edge["sync_fade_20m_fwd_pct"] == 0.0  # 触发后至收盘横盘：-0.5 − (-0.5)


def test_compute_daily_balance_shadow_features_fail_closed_shapes():
    conn = _create_memory_db()
    td = "2026-11-20"
    full_day = [*_growth_items(0.4), _bank_item(0.9, 1.0)]
    expected_tear = round(0.9 - _growth_mean(0.4), 2)
    all_none = {
        "sync_fade_20m_triggered": None,
        "sync_fade_20m_time": None,
        "sync_fade_20m_fwd_pct": None,
        "weight_growth_tear_pct": None,
    }

    # 1) 有效帧仅 9 档（14:10~15:00）且未触发：sync 三项全 None；15:00 干净则撕裂度仍可算
    for slot in sbt.BALANCE_TIME_SLOTS[17:]:
        _insert_slot(conn, td, slot, full_day)
    conn.commit()
    few = sbt.compute_daily_balance_shadow_features(conn, td)
    assert few == {
        "sync_fade_20m_triggered": None,
        "sync_fade_20m_time": None,
        "sync_fade_20m_fwd_pct": None,
        "weight_growth_tear_pct": expected_tear,
    }

    # 2) 有效帧恰 10 档（14:00~15:00）未触发：记 0
    conn_ok = _create_memory_db()
    for slot in sbt.BALANCE_TIME_SLOTS[16:]:
        _insert_slot(conn_ok, td, slot, full_day)
    conn_ok.commit()
    assert sbt.compute_daily_balance_shadow_features(conn_ok, td)["sync_fade_20m_triggered"] == 0

    # 3) 15:00 收盘帧缺档：四项全 None（不拿半日数据入档）
    conn_miss = _create_memory_db()
    for slot in sbt.BALANCE_TIME_SLOTS[:-1]:
        _insert_slot(conn_miss, td, slot, full_day)
    conn_miss.commit()
    assert sbt.compute_daily_balance_shadow_features(conn_miss, td) == all_none

    # 4) 15:00 行情降级：同样四项全 None
    conn_deg = _create_memory_db()
    for slot in sbt.BALANCE_TIME_SLOTS[:-1]:
        _insert_slot(conn_deg, td, slot, full_day)
    _insert_slot(conn_deg, td, "15:00", [{**full_day[0], "pct_chg": None}], status="degraded")
    conn_deg.commit()
    assert sbt.compute_daily_balance_shadow_features(conn_deg, td) == all_none

    # 5) 当日完全无档
    assert sbt.compute_daily_balance_shadow_features(conn, "2026-11-19") == all_none


def test_api_route_mode_dispatch(monkeypatch):
    calls: list[tuple[tuple, dict]] = []

    def _fake_full(*args, **kwargs):
        calls.append(("full", args, kwargs))
        return {"trade_date": "2026-12-08", "frames": [], "summary": {}}

    def _fake_delta(*args, **kwargs):
        calls.append(("intraday_delta", args, kwargs))
        return {"mode": "intraday_delta", "trade_date": "2026-12-08", "latest_frame": None}

    monkeypatch.setattr(sbt, "get_sector_balance_timeline", _fake_full)
    monkeypatch.setattr(sbt, "get_intraday_balance_delta", _fake_delta)

    # full（缺省）：原版路径原样只传位置参数 date（兼容既有 lambda d=None: 的 monkeypatch）
    assert stocks_api.market_sector_balance_timeline(date="2026-12-08")["trade_date"] == "2026-12-08"
    assert calls[-1] == ("full", ("2026-12-08",), {})
    stocks_api.market_sector_balance_timeline(date="2026-12-08", mode="full")
    assert calls[-1] == ("full", ("2026-12-08",), {})
    # 非字符串 mode（直接调用兼容）回落 full
    stocks_api.market_sector_balance_timeline(date=None, mode=None)
    assert calls[-1] == ("full", (None,), {})

    # intraday_delta：走精简载荷
    delta = stocks_api.market_sector_balance_timeline(date="2026-12-08", mode="intraday_delta")
    assert delta["mode"] == "intraday_delta"
    assert calls[-1] == ("intraday_delta", ("2026-12-08",), {})

    # 非法 mode：400（且不被兜底 except 吞成 500），不触达任何取数函数
    with pytest.raises(HTTPException) as exc_info:
        stocks_api.market_sector_balance_timeline(date="2026-12-08", mode="bogus")
    assert exc_info.value.status_code == 400
    assert len(calls) == 4
