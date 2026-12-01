"""03 核验矩阵 + 异动发现（11-04-verification-matrix-api，预注册规则 2026-11-04）。全离线。"""
import sys
import time
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import db  # noqa: E402
import decision_engine  # noqa: E402
import main  # noqa: E402
import sector_history  # noqa: E402
import stock_fund_archive  # noqa: E402
import tushare_client  # noqa: E402
import verification_matrix as vm  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

TD = "2026-11-04"
S, N, O, M = "support", "neutral", "oppose", "missing"


@pytest.fixture(autouse=True)
def clear_matrix_result_cache():
    vm._matrix_result_cache.clear()


# ---------------- §3 板块→阵营映射 ----------------

@pytest.mark.parametrize("side", ["technology", "finance", "cyclical", "healthcare", "newenergy", "military", "auto"])
def test_same_name_sides(side):
    assert vm.camp_key_of({"sector": "x", "side": side}) == side


@pytest.mark.parametrize("sector,camp", [
    ("电力", "electricity"), ("煤炭", "cyclical"), ("石油", "cyclical"), ("黄金", "cyclical"),
    ("银行", "finance"), ("保险", "finance"), ("消费", "consumption"), ("白酒", "consumption"), ("红利", None),
    ("新加的防守板", None),
])
def test_fixed_defense_boards(sector, camp):
    assert vm.camp_key_of({"sector": sector, "side": "defense", "is_dynamic": False}) == camp


@pytest.mark.parametrize("cluster,camp", [("消费防守", "consumption"), ("避险防守", None), ("高股息防守", None)])
def test_dynamic_defense_by_cluster(cluster, camp):
    assert vm.camp_key_of({"sector": "某动态", "side": "defense", "is_dynamic": True, "cluster": cluster}) == camp


def test_emerging_unmapped():
    assert vm.camp_key_of({"sector": "某新题材", "side": "emerging", "is_dynamic": True}) is None


# ---------------- §1 风格层 ----------------

@pytest.mark.parametrize("camp,expected", [
    ({"score": 10, "score_3d": 5}, S),
    ({"score": -10, "score_3d": -5}, O),
    ({"score": 10, "score_3d": -5}, N),
    ({"score": 0, "score_3d": 5}, N),
    ({"score": 10, "score_3d": None}, N),
    (None, M),
])
def test_judge_style(camp, expected):
    assert vm.judge_style(camp)["status"] == expected


# ---------------- §2 板块层 ----------------

def _radar(**kw):
    base = {"score_pctile": 70, "today_net_yi": 1.0, "five_day_net_yi": 2.0, "lifecycle": "strengthening"}
    base.update(kw)
    return base


@pytest.mark.parametrize("item,expected", [
    (_radar(), S),
    (_radar(score_pctile=60), S),
    (_radar(score_pctile=59), N),
    (_radar(lifecycle="retreat"), O),
    (_radar(today_net_yi=-1.0, five_day_net_yi=-2.0), O),
    (_radar(today_net_yi=-1.0), N),
    (_radar(score_pctile=None), N),
    (None, M),
])
def test_judge_board(item, expected):
    assert vm.judge_board(item)["status"] == expected


# ---------------- §3 个股层 ----------------

def _archived(pos, neg, unknown=0, source="eastmoney"):
    stocks = ([{"fund_net_yi": 1.0}] * pos) + ([{"fund_net_yi": -1.0}] * neg) + ([{"fund_net_yi": None}] * unknown)
    return {"fund_source": source, "stocks": stocks}


def _leaders(*pairs):
    return {"leaders": [{"ret_1d": 1.0, "excess_hs300_1d": h, "excess_board_1d": b} for h, b in pairs]}


@pytest.mark.parametrize("archived,leaders,expected", [
    (_archived(5, 5), _leaders((1, 1), (1, 1)), S),           # 正占比恰 50%
    (_archived(4, 6), _leaders((1, 1), (1, 1)), N),           # 40%：既不支持也不反对
    (_archived(3, 7), _leaders((1, 1), (1, 1)), O),           # 30% < 35%
    (_archived(7, 3), _leaders((1, -1), (1, -1)), O),         # 两只龙头跑输本板
    (_archived(7, 3), _leaders((-1, 1), (1, 1)), N),          # 仅 1 只跑赢沪深300
    (_archived(4, 0, unknown=10), _leaders((1, 1), (1, 1)), M),  # 有资金数据 <5
    (_archived(7, 3), _leaders((1, 1)), M),                   # 有效龙头 <2
    (None, None, M),
])
def test_judge_stock(archived, leaders, expected):
    assert vm.judge_stock(archived, leaders)["status"] == expected


def test_judge_stock_discloses_tushare():
    result = vm.judge_stock(_archived(6, 4, source="tushare"), _leaders((1, 1), (1, 1)))
    assert "tushare" in result["basis"]


def test_judge_stock_missing_reason():
    assert "无逐股" in vm.judge_stock(None, None)["basis"]


# ---------------- 数据层 ----------------

def test_judge_data():
    same = {"workbench": TD, "radar": TD, "camp": TD, "stock_archive": TD}
    assert vm.judge_data(same, TD)["status"] == S
    assert vm.judge_data({**same, "stock_archive": None}, TD)["status"] == S  # 无档不算不一致
    assert vm.judge_data({**same, "camp": "2026-11-03"}, TD)["status"] == O
    assert vm.judge_data({**same, "radar": None}, TD)["status"] == M


# ---------------- §4 行结论 ----------------

@pytest.mark.parametrize("style,board,stock,data,expected", [
    (S, O, S, S, "反证"),          # 板块反对
    (O, N, S, S, "反证"),          # 风格反对 + 板块非支持
    (N, O, S, S, "反证"),
    (S, S, S, S, "成立"),
    (S, S, M, S, "成立"),          # 个股缺数据不阻断成立
    (S, S, N, S, "成立"),
    (S, S, O, S, "存疑"),          # 个股反对阻断成立
    (O, S, S, S, "存疑"),          # 风格反对但板块支持
    (M, S, S, S, "存疑"),          # 关键层缺数据
    (S, M, S, S, "存疑"),
    (S, S, S, O, "存疑"),          # 数据不同日
    (S, S, S, M, "存疑"),
])
def test_verdict(style, board, stock, data, expected):
    assert vm.verdict(style, board, stock, data) == expected


# ---------------- §5 异动发现 ----------------

def _anom(code, pct, today=1.0, days=2, five=None, sector=None):
    return {"board_code": code, "sector": sector or code, "score_pctile": pct, "today_net_yi": today,
            "consecutive_days": days, "five_day_net_yi": five}


def test_pick_anomalies():
    items = [
        _anom("IN", 99),                                  # 在 02 范围内
        _anom("STAT", 98, sector="基金减仓"),              # 统计板
        _anom("A", 85), _anom("B", 84),                   # 边界
        _anom("C", 95, today=-1.0),                       # 当日流出
        _anom("D", 90, days=1, five=1.0),                 # 连续性靠 5 日净额
        _anom("E", 90, days=1, five=-1.0),                # 连续性不满足
        *[_anom(f"X{i}", 86 + i) for i in range(8)],
    ]
    picked = vm.pick_anomalies(items, in_scope_codes={"IN"})
    codes = [p["board_code"] for p in picked]
    assert len(codes) == 8
    assert not {"IN", "STAT", "B", "C", "E"} & set(codes)
    pcts = [p["score_pctile"] for p in picked]
    assert pcts == sorted(pcts, reverse=True)
    assert all(p["reason"] for p in picked)
    assert "D" in [p["board_code"] for p in vm.pick_anomalies(items[:7], in_scope_codes={"IN"})]


# ---------------- 编排 ----------------

def _radar_item(code, sector, side="technology", **kw):
    base = {"board_code": code, "sector": sector, "side": side, "pct_chg": 3.0, "flow_rate_pct": 5.0,
            "up_ratio": 90.0, "today_net_yi": 5.0, "five_day_net_yi": 8.0, "lifecycle": "strengthening",
            "consecutive_days": 3}
    base.update(kw)
    return base


def _setup(monkeypatch, *, camp_date=TD, workbench_error=False, flow_error=False):
    calls = {"workbench": 0, "flow": 0, "snapshot": 0, "archive": 0, "leaders": 0}
    flow_calls = []

    def workbench(date=None):
        calls["workbench"] += 1
        if workbench_error:
            raise RuntimeError("workbench down")
        return {"trade_date": TD, "items": [
            {"sector": "半导体", "board_code": "BK1", "decision_state": "mainline", "decision_label": "共振确认"},
            {"sector": "银行", "board_code": "BK2", "decision_state": "reflow", "decision_label": "主动回流"},
            {"sector": "煤炭", "board_code": "BK3", "decision_state": "retreat", "decision_label": "主动撤退"},
        ]}

    def flow(date=None, *, include_live_overlay=True):
        calls["flow"] += 1
        flow_calls.append((date, include_live_overlay))
        if flow_error:
            raise RuntimeError("flow down")
        return {"trade_date": camp_date, "camp_distribution": {"camps": [
            {"key": "technology", "score": 50, "score_3d": 30},
            {"key": "finance", "score": -20, "score_3d": -10},
        ]}, "direct_sector_funds": {"items": []}}

    snapshot = {"trade_date": TD, "items": [
        _radar_item("BK1", "半导体", pct_chg=6.0, flow_rate_pct=8.0, up_ratio=95.0),  # 截面分位≈67
        _radar_item("BK2", "银行", side="defense", is_dynamic=False, today_net_yi=-2.0, five_day_net_yi=-3.0),
        _radar_item("BK3", "煤炭", side="defense", is_dynamic=False),
        _radar_item("BK9", "CPO", pct_chg=9.0, flow_rate_pct=12.0, up_ratio=99.0),
    ]}
    monkeypatch.setattr(decision_engine, "get_decision_workbench", workbench)
    monkeypatch.setattr(tushare_client, "get_technology_flow_7d", flow)
    monkeypatch.setattr(
        tushare_client,
        "resolve_trade_date",
        lambda date=None, **_: "20261104",
    )
    def close_snapshot(d):
        calls["snapshot"] += 1
        return snapshot if d == TD else None

    def archived_board_stocks(code, d):
        calls["archive"] += 1
        return None

    def leader_strength(code, d):
        calls["leaders"] += 1
        return {"leaders": [], "leader_count": 0, "note": "该日无逐股资金归档"}

    monkeypatch.setattr(sector_history, "get_close_snapshot", close_snapshot)
    monkeypatch.setattr(stock_fund_archive, "get_archived_board_stocks", archived_board_stocks)
    monkeypatch.setattr(stock_fund_archive, "leader_relative_strength", leader_strength)
    return calls, flow_calls


def test_build_matrix_scope_order_and_layers(monkeypatch):
    _setup(monkeypatch)
    out = vm.build_verification_matrix(TD)
    assert out["available"] is True and out["trade_date"] == TD
    assert [r["board_code"] for r in out["rows"]] == ["BK2", "BK1"]  # 反证在前；撤退向不入范围
    bank, semi = out["rows"]
    assert bank["verdict"] == "反证" and bank["camp_key"] == "finance"
    assert semi["verdict"] == "成立" and semi["exec_tier"] == 2
    assert semi["layers"]["stock"]["status"] == M  # 无逐股档仍成立
    assert all(r["note"] == "描述性核验，不构成买点" for r in out["rows"])
    assert out["rule_version"] == "2026-11-04"
    assert [a["board_code"] for a in out["anomalies"]] == ["BK9"]  # BK1 在范围内不重复出现
    assert semi["score_pctile"] >= 60


def test_build_matrix_date_mismatch_warns(monkeypatch):
    _setup(monkeypatch, camp_date="2026-11-03")
    out = vm.build_verification_matrix(TD)
    assert any(w["code"] == "DATA_DATE_MISMATCH" for w in out["warnings"])
    assert all(r["layers"]["data"]["status"] == O for r in out["rows"])
    assert all(r["verdict"] != "成立" for r in out["rows"])


def test_build_matrix_source_failure_degrades(monkeypatch):
    _setup(monkeypatch, flow_error=True)
    out = vm.build_verification_matrix(TD)
    assert out["available"] is True
    assert any(w["code"] == "SOURCE_FAILED" for w in out["warnings"])
    assert all(r["layers"]["style"]["status"] == M for r in out["rows"])


def test_build_matrix_success_cache_reuses_whole_chain(monkeypatch):
    calls, flow_calls = _setup(monkeypatch)
    first = vm.build_verification_matrix(TD)
    second = vm.build_verification_matrix(TD)

    assert second == first
    assert calls == {
        "workbench": 1, "flow": 1, "snapshot": 1,
        "archive": len(first["rows"]), "leaders": 0,
    }
    assert flow_calls == [(TD, False)]


def test_latest_cache_rekeys_after_trade_date_rolls_over(monkeypatch):
    fixed_now = datetime(2026, 11, 4, 9, 30, tzinfo=timezone(timedelta(hours=8)))

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now

    stale = {"trade_date": "2026-11-03", "available": True, "rows": []}
    vm._matrix_result_cache["2026-11-03"] = (time.monotonic(), stale)
    calls, _ = _setup(monkeypatch)
    monkeypatch.setattr(vm, "datetime", FixedDateTime)

    result = vm.build_verification_matrix(None)

    assert result["trade_date"] == TD
    assert result != stale
    assert calls["workbench"] == 1


def test_matrix_result_cache_serializes_concurrent_builds(monkeypatch):
    result = {"trade_date": TD, "available": True, "warnings": [], "rows": []}
    builds = []

    def build_uncached(date_iso=None):
        builds.append(date_iso)
        time.sleep(0.02)
        return result

    monkeypatch.setattr(
        tushare_client,
        "resolve_trade_date",
        lambda date=None, **_: "20261104",
    )
    monkeypatch.setattr(vm, "_build_verification_matrix_uncached", build_uncached)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: vm.build_verification_matrix(TD), range(8)))

    assert results == [result] * 8
    assert builds == [TD]


def test_build_matrix_source_failure_is_not_cached(monkeypatch):
    calls, _ = _setup(monkeypatch, flow_error=True)
    degraded = vm.build_verification_matrix(TD)
    assert any(w["code"] == "SOURCE_FAILED" for w in degraded["warnings"])

    monkeypatch.setattr(tushare_client, "get_technology_flow_7d", lambda date=None,
                        *, include_live_overlay=True: {
                            "trade_date": TD,
                            "camp_distribution": {"camps": []},
                            "direct_sector_funds": {"items": []},
                        })
    repaired = vm.build_verification_matrix(TD)
    assert repaired["available"] is True
    assert "trade_date" in repaired
    assert calls["workbench"] == 2


def test_matrix_result_cache_ttl_is_session_aware():
    cn = timezone(timedelta(hours=8))
    assert vm._matrix_result_cache_ttl("2026-11-04", datetime(2026, 11, 12, 12, 0, tzinfo=cn)) == 6 * 3600
    assert vm._matrix_result_cache_ttl("2026-11-12", datetime(2026, 11, 12, 15, 14, tzinfo=cn)) == 120
    assert vm._matrix_result_cache_ttl("2026-11-12", datetime(2026, 11, 12, 15, 15, tzinfo=cn)) == 3600


def test_style_flow_hot_cache_keeps_overlay_opt_in_and_matrix_opt_out(monkeypatch):
    core = {"trade_date": TD, "camp_distribution": {"camps": []}}
    overlay = Mock(return_value={**core, "direct_sector_funds": {"items": []}})
    monkeypatch.setattr(tushare_client, "resolve_trade_date", lambda date=None, **_: "20261104")
    monkeypatch.setattr(tushare_client, "_cache_get", lambda key: dict(core) if key.endswith("20261104") else None)
    monkeypatch.setattr(tushare_client, "_cache_set", lambda key, value, ttl=None: None)
    monkeypatch.setattr(tushare_client, "_attach_rotation_source_overlay", overlay)

    assert tushare_client.get_technology_flow_7d(TD)["direct_sector_funds"] == {"items": []}
    assert tushare_client.get_technology_flow_7d(TD, include_live_overlay=False) == core
    overlay.assert_called_once()


def test_build_matrix_workbench_failure_unavailable(monkeypatch):
    _setup(monkeypatch, workbench_error=True)
    out = vm.build_verification_matrix(TD)
    assert out["available"] is False and out["rows"] == []


# ---------------- 路由 ----------------

def test_route_registered(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "reviews.db"))
    _setup(monkeypatch)
    db.init_db()
    client = TestClient(main.app, client=("127.0.0.1", 50000))
    resp = client.get("/api/stocks/market/verification-matrix", params={"date": TD})
    assert resp.status_code == 200
    assert resp.json()["rows"][0]["board_code"] == "BK2"
