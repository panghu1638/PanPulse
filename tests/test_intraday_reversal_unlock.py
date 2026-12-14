"""退潮日盘中真反转 5 闸试错解禁测试（2026-12-08 拍板）。

覆盖：
1. 5 闸全通 → unlocked（上限 1/6=16.7%）+ 资金曲线关键拐点标注（穿零/回踩确认/解锁时刻）；
2. 任一闸门未过或数据缺档 → fail-closed 拦死（含 10:15 前早盘脉冲过滤、高炸板埋人拦截）；
3. 动态证伪撤回 + 同日粘性锁定（主力回吐>25% / 炸板≥30% / 上证50破均线翻绿 / 补跌潮 → revoked 且同日不再重开）；
4. 迟滞保持（一旦 5 闸全通，尾盘上证50微幅波动但仍站稳均线且无证伪红线时不抖动）；
5. 服务端买入闸联动（reviews_api POST/PUT）：
   - 退潮日未解禁 400；
   - 5 闸全通后 planned_position ≤ 16.7% 放行且落库 tomorrow_permission='trial'；
   - planned_position > 16.7% 拦 400；
   - revoked 拦 400；
   - 账户风险闸关闭即使 5 闸全通仍拦 400；
   - 备注字段无法解锁。
"""
from __future__ import annotations

import sqlite3
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import db  # noqa: E402
import intraday_reversal_unlock as iru  # noqa: E402
import reviews_api  # noqa: E402
from reviews_api import save_review, update_review  # noqa: E402
from schemas import ReviewCreate, ReviewUpdate  # noqa: E402

_CN_TZ = ZoneInfo("Asia/Shanghai")
DAY = "2026-12-08"


def _at(hhmm: str) -> datetime:
    return datetime.strptime(f"{DAY} {hhmm}", "%Y-%m-%d %H:%M").replace(tzinfo=_CN_TZ)


def _good_indexes(
    *,
    sse_pct=1.08,
    sse_above_avg=True,
    sse50_pct=-0.06,
    sse50_reb=0.64,
    sse50_above_avg=True,
    sse50_new_low=False,
    broad_red=3,
):
    rows = [
        {
            "code": "000016.SH",
            "name": "上证50",
            "pct_chg": sse50_pct,
            "rebound_from_low_pct": sse50_reb,
            "above_avg": sse50_above_avg,
            "recent_new_low_20m": sse50_new_low,
            "drawdown_pct": -0.10,
            "vs_open_pct": 0.05,
        }
    ]
    broad_specs = [
        ("000001.SH", "上证指数"),
        ("399001.SZ", "深证成指"),
        ("399006.SZ", "创业板指"),
    ]
    for i, (code, name) in enumerate(broad_specs):
        is_red = i < broad_red
        if code == "000001.SH":
            pct = sse_pct if is_red else -0.40
            above = sse_above_avg if is_red else False
        else:
            pct = 1.50 if is_red else -0.40
            above = is_red
        rows.append({
            "code": code,
            "name": name,
            "pct_chg": pct,
            "above_avg": above,
            "drawdown_pct": -0.15 if is_red else -0.80,
            "vs_open_pct": 0.80 if is_red else -0.30,
        })
    return rows


def _good_tier_points():
    """复刻 2026-12-08 真实 V 型穿零 + 回踩不破零 + 持续走高曲线。"""
    return [
        {"bucket": "09:40", "super_large": -25.0, "large": -45.0, "mid": 20.0, "small": 50.0},
        {"bucket": "09:50", "super_large": -10.0, "large": -20.0, "mid": 10.0, "small": 20.0},
        {"bucket": "10:00", "super_large": 1.0, "large": -7.0, "mid": 2.0, "small": 4.0},
        {"bucket": "10:10", "super_large": 28.0, "large": 30.0, "mid": -15.0, "small": -43.0},
        {"bucket": "10:20", "super_large": 42.0, "large": 44.0, "mid": -20.0, "small": -66.0},
        {"bucket": "10:30", "super_large": 32.0, "large": 34.0, "mid": -15.0, "small": -51.0},  # 回踩不破零
        {"bucket": "10:40", "super_large": 55.0, "large": 58.0, "mid": -25.0, "small": -88.0},
        {"bucket": "10:50", "super_large": 72.0, "large": 80.0, "mid": -35.0, "small": -117.0},
        {"bucket": "11:00", "super_large": 90.0, "large": 95.0, "mid": -45.0, "small": -140.0},
    ]


def _good_breadth(up=85, broken_rate=16.5, up_30m_ago=62):
    return {"as_of": "11:00", "up": up, "broken": 17, "broken_rate": broken_rate, "up_30m_ago": up_30m_ago}


def _good_sector(strong_count=18, top_net=45.0, avg_up_ratio=78.5):
    return {
        "as_of": "11:00",
        "strong_count": strong_count,
        "top": {"sector": "半导体", "net_yi": top_net, "pct_chg": 2.5, "up_ratio": 82.0},
        "avg_up_ratio_pct": avg_up_ratio,
    }


def _classify(**overrides):
    kwargs = {
        "trade_date": DAY,
        "prev_phase": "retreat",
        "prev_streak": 2,
        "indexes": _good_indexes(),
        "tier_points": _good_tier_points(),
        "breadth": _good_breadth(),
        "sector": _good_sector(),
        "selloff_wave_severe": False,
        "limit_down_count": 5,
        "prior_ledger": None,
        "now": _at("11:00"),
        "cutoff_hhmm": "11:00",
        "is_today_live": True,
    }
    kwargs.update(overrides)
    return iru.classify_intraday_reversal_unlock(**kwargs)


# ---------------- 1. 5 闸全通与拐点识别 ----------------

def test_all_five_gates_pass_unlocks_trial_cap_and_curve_markers():
    res = _classify()
    assert res["stage"] == "unlocked"
    assert res["unlocked"] is True
    assert res["trial_cap_pct"] == iru.TRIAL_CAP_PCT
    assert res["passed_count"] == 5
    assert res["strong_fund_confirmed"] is True
    assert res["curve_markers"]["cross_zero_bucket"] == "10:10"
    assert res["curve_markers"]["pullback_ok_bucket"] == "10:30"
    assert res["curve_markers"]["unlock_bucket"] == "11:00"
    assert res["empirical_note"]["target_days"] == 50
    assert res["empirical_note"]["status"] == "validating"


def test_non_retreat_previous_day_is_not_applicable():
    res = _classify(prev_phase="main_up", prev_streak=0)
    assert res["stage"] == "not_applicable"
    assert res["unlocked"] is False
    assert res["trial_cap_pct"] == 0.0


# ---------------- 2. 任一闸门未过或缺失一律 fail-closed ----------------

def test_blocks_before_1015_even_if_other_gates_pass():
    pts = [
        {"bucket": "09:40", "super_large": 30.0, "large": 35.0, "mid": -15.0, "small": -50.0},
        {"bucket": "09:50", "super_large": 45.0, "large": 50.0, "mid": -20.0, "small": -75.0},
        {"bucket": "10:00", "super_large": 60.0, "large": 65.0, "mid": -30.0, "small": -95.0},
        {"bucket": "10:10", "super_large": 80.0, "large": 85.0, "mid": -40.0, "small": -125.0},
    ]
    res = _classify(tier_points=pts, now=_at("10:10"), cutoff_hhmm="10:10")
    assert res["unlocked"] is False
    assert res["stage"] == "approaching"
    g5 = next(g for g in res["gates"] if g["key"] == "window_stable")
    assert g5["passed"] is False


def test_blocks_when_sse50_not_stabilized_or_missing():
    # 上证50 跌破分时均线 → 拦
    res_below_vwap = _classify(indexes=_good_indexes(sse50_above_avg=False))
    assert res_below_vwap["unlocked"] is False

    # 复刻 2026-05-28 / 2026-11-23：上证指数红盘，但上证50砸盘跌超 -0.35% → 拦死！
    res_weight_dump = _classify(indexes=_good_indexes(sse_pct=0.15, sse50_pct=-0.70, sse50_above_avg=True))
    assert res_weight_dump["unlocked"] is False

    # 上证指数未翻红 → 拦
    res_sse_red_fail = _classify(indexes=_good_indexes(sse_pct=-0.10, sse50_pct=0.05))
    assert res_sse_red_fail["unlocked"] is False

    # 复刻 2026-07-31：上证50 全天窄幅横盘 -0.12%（无深坑反弹仅 +0.12%）且站稳均线 + 上证翻红 → 放行！
    res_flat_steady = _classify(indexes=_good_indexes(sse_pct=0.72, sse50_pct=-0.12, sse50_reb=0.12, sse50_above_avg=True))
    assert res_flat_steady["unlocked"] is True

    # 宽基不足 2/3 → 拦
    res_broad_weak = _classify(indexes=_good_indexes(broad_red=1))
    assert res_broad_weak["unlocked"] is False

    # 缺上证50 → fail-closed
    no_50 = [ix for ix in _good_indexes() if ix["code"] != "000016.SH"]
    res_missing = _classify(indexes=no_50)
    assert res_missing["unlocked"] is False
    assert res_missing["status"] == "degraded"


def test_blocks_on_high_broken_rate_trap_like_20261028():
    """复刻 2026-10-28 反例：主力流入 +229亿但炸板率 48.9% 必须拦死。"""
    res = _classify(breadth=_good_breadth(up=70, broken_rate=48.9))
    assert res["unlocked"] is False
    g3 = next(g for g in res["gates"] if g["key"] == "ecology_clean")
    assert g3["passed"] is False


def test_blocks_when_force_gap_negative_or_giveback_high():
    # 散户比主力更强（剪刀差 ≤ 0）→ 拦死
    retail_dominated = [
        {"bucket": "10:30", "super_large": 30.0, "large": 30.0, "mid": 40.0, "small": 50.0},
        {"bucket": "10:40", "super_large": 45.0, "large": 45.0, "mid": 60.0, "small": 60.0},
        {"bucket": "10:50", "super_large": 60.0, "large": 60.0, "mid": 80.0, "small": 80.0},
        {"bucket": "11:00", "super_large": 70.0, "large": 70.0, "mid": 90.0, "small": 90.0},
    ]
    res = _classify(tier_points=retail_dominated)
    assert res["unlocked"] is False
    g2 = next(g for g in res["gates"] if g["key"] == "tier_curve")
    assert g2["passed"] is False


# ---------------- 3. 证伪撤回 + 同日粘性锁定 + 迟滞保持 ----------------

def test_revocation_triggers_and_stays_sticky_same_day():
    prior_unlocked = {"stage": "unlocked", "first_unlock_at": "11:00"}

    # 午后主力自 200 亿回吐至 140 亿（回吐 30% > 25%）→ 立即证伪撤回
    faded_points = _good_tier_points() + [
        {"bucket": "13:00", "super_large": 100.0, "large": 100.0, "mid": -50.0, "small": -150.0},
        {"bucket": "13:10", "super_large": 70.0, "large": 70.0, "mid": -35.0, "small": -105.0},
    ]
    revoked = _classify(
        tier_points=faded_points,
        prior_ledger=prior_unlocked,
        now=_at("13:10"),
        cutoff_hhmm="13:10",
    )
    assert revoked["stage"] == "revoked"
    assert revoked["unlocked"] is False
    assert revoked["revoked_at"] == "13:10"
    assert "主力回吐" in (revoked["revoke_reason"] or "")

    # 即使 14:00 指标又拉回全绿，同日粘性锁定仍保持 revoked，不反复横跳
    sticky = _classify(
        prior_ledger={
            "stage": "revoked",
            "first_unlock_at": "11:00",
            "revoked_at": "13:10",
            "revoke_reason": "主力回吐 30.0% > 25%",
        },
        now=_at("14:00"),
        cutoff_hhmm="14:00",
    )
    assert sticky["stage"] == "revoked"
    assert sticky["unlocked"] is False


def test_hysteresis_holds_unlocked_on_minor_sse50_tick_above_vwap():
    """复刻 2026-12-08 15:00：上证+1.08% 站稳均线，上证50微跌 -0.06% 但稳站均线上方 → 5/5 解禁且不证伪。"""
    res = _classify(
        indexes=_good_indexes(sse_pct=1.08, sse50_pct=-0.06, sse50_above_avg=True, sse50_reb=0.64),
        prior_ledger={"stage": "unlocked", "first_unlock_at": "10:50"},
        now=_at("15:00"),
        cutoff_hhmm="15:00",
    )
    assert res["stage"] == "unlocked"
    assert res["unlocked"] is True
    assert res["first_unlock_at"] == "10:50"

    # 若上证50 跌破分时均线且跌幅扩大破 -0.35% → 立刻触发证伪撤回
    revoked = _classify(
        indexes=_good_indexes(sse_pct=0.20, sse50_pct=-0.45, sse50_above_avg=False),
        prior_ledger={"stage": "unlocked", "first_unlock_at": "10:50"},
        now=_at("14:00"),
        cutoff_hhmm="14:00",
    )
    assert revoked["stage"] == "revoked"
    assert revoked["unlocked"] is False
    assert "上证50破均线走弱" in (revoked["revoke_reason"] or "")


# ---------------- 4. 服务端买入闸门联动（宪法 §1 铁壁） ----------------

@pytest.fixture()
def isolated_gate_db(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        db_path = str(Path(tmp) / "reviews.db")
        monkeypatch.setattr(db, "DB_PATH", db_path)
        db.init_db()
        monkeypatch.setattr(reviews_api, "get_conn", db.get_conn)
        monkeypatch.setattr(reviews_api, "_resolve_pool_trade_date", lambda d: None)
        # 模拟盘中：市场概览返回昨日退潮禁止开仓，当日情绪日档尚未归档
        monkeypatch.setattr(
            reviews_api,
            "get_market_overview_resilient",
            lambda d: {
                "trade_date": "2026-12-07",
                "tomorrow_plan": {"permission": "forbidden", "label": "禁止新开仓", "max_position_pct": 0},
                "suggested_emotion": "退潮期",
            },
        )
        monkeypatch.setattr(
            reviews_api,
            "_load_cycle_sentiment",
            lambda d: {"trade_date": "2026-12-07", "sentiment": {"pool": 51, "top_streak": 4, "broken_rate": 31.1, "streak_delta": -1}},
        )
        yield db_path


def _unlocked_snapshot():
    return {
        "trade_date": DAY,
        "is_today_live": True,
        "stage": "unlocked",
        "unlocked": True,
        "trial_cap_pct": 16.7,
    }


def _buy_payload(**overrides):
    data = {
        "symbol": "600519.SH",
        "name": "贵州茅台",
        "review_date": DAY,
        "position_status": "watch",
        "next_action": "buy",
        "planned_position": 15.0,
        "stop_price": 1500.0,
    }
    data.update(overrides)
    return ReviewCreate(**data)


def test_server_gate_blocks_retreat_without_unlock_even_with_override_note(isolated_gate_db, monkeypatch):
    monkeypatch.setattr(reviews_api, "_load_intraday_reversal_unlock", lambda d: None)
    with pytest.raises(HTTPException) as exc:
        save_review(
            _buy_payload(discipline_override_reason="我觉得反转了手动放行"),
            version_reason="测试备注不可解锁",
        )
    assert exc.value.status_code == 400


def test_server_gate_allows_trial_cap_when_five_gates_unlocked_and_blocks_over_cap(isolated_gate_db, monkeypatch):
    monkeypatch.setattr(reviews_api, "_load_intraday_reversal_unlock", lambda d: _unlocked_snapshot())

    # 15% <= 16.7% 放行，落库 permission 强制为 trial
    saved = save_review(_buy_payload(planned_position=15.0), version_reason="5闸试错")
    assert saved["tomorrow_permission"] == "trial"

    # PUT 路径同闸：改成 16% 放行、改成 18% 拦 400
    updated = update_review(saved["id"], ReviewUpdate(next_action="buy", planned_position=16.0), version_reason="PUT试错")
    assert updated["tomorrow_permission"] == "trial"
    with pytest.raises(HTTPException) as exc_put_over:
        update_review(saved["id"], ReviewUpdate(next_action="buy", planned_position=18.0), version_reason="PUT超帽")
    assert exc_put_over.value.status_code == 400

    # 20% > 16.7% 仍被服务端仓位帽 400 拦死
    with pytest.raises(HTTPException) as exc_over:
        save_review(_buy_payload(symbol="000001.SZ", planned_position=20.0), version_reason="超帽")
    assert exc_over.value.status_code == 400
    assert "超过服务端限仓" in str(exc_over.value.detail)


def test_server_gate_still_blocks_when_account_risk_gate_closed_or_revoked(isolated_gate_db, monkeypatch):
    # 场景 A：证伪撤回 → 拦 400
    monkeypatch.setattr(
        reviews_api,
        "_load_intraday_reversal_unlock",
        lambda d: {"trade_date": DAY, "is_today_live": True, "stage": "revoked", "unlocked": False, "trial_cap_pct": 0.0},
    )
    with pytest.raises(HTTPException) as exc_rev:
        save_review(_buy_payload(planned_position=10.0), version_reason="证伪拦截")
    assert exc_rev.value.status_code == 400

    # 场景 B：即使 5 闸全通，账户风控闸门关闭（当日亏损超限）照样拦 400
    monkeypatch.setattr(reviews_api, "_load_intraday_reversal_unlock", lambda d: _unlocked_snapshot())
    with sqlite3.connect(isolated_gate_db) as conn:
        conn.execute(
            "UPDATE risk_settings SET account_equity_yuan=100000, daily_pnl_yuan=-3000, daily_loss_limit_pct=2, status_date=? WHERE id=1",
            (DAY,),
        )
        conn.commit()
    with pytest.raises(HTTPException) as exc_acc:
        save_review(_buy_payload(planned_position=10.0), version_reason="账户红线优先")
    assert exc_acc.value.status_code == 400
    assert "账户风险闸门关闭" in str(exc_acc.value.detail)


# ---------------- 5. 三大盘中实时指标单测（昨板溢价 / THS 全市场真实广度与中位数） ----------------

def test_prev_limit_premium_live_and_ths_full_market_breadth(monkeypatch):
    import market_sources as ms
    import opening_signals as osig

    # 1. 昨涨停/昨连板实时溢价计算（复刻腾讯兜底行情）
    prev_pool = {
        "stocks": [
            {"symbol": "600001", "ts_code": "600001.SH", "name": "龙头A", "streak": 3},
            {"symbol": "000002", "ts_code": "000002.SZ", "name": "首板B", "streak": 1},
            {"symbol": "000003", "ts_code": "000003.SZ", "name": "核按钮C", "streak": 2},
        ]
    }
    monkeypatch.setattr(
        osig,
        "_quotes_for",
        lambda syms, secids: {
            "600001": {"f3": 10.0},
            "000002": {"f3": 2.0},
            "000003": {"f3": -6.0},
        },
    )
    prem = osig._build_prev_limit_premium(prev_pool, trade_date_iso=DAY, is_today=True, intraday_started=True)
    assert prem["status"] == "ok"
    assert prem["sampled"] == 3
    assert prem["avg_pct"] == 2.0
    assert prem["median_pct"] == 2.0
    assert prem["red_ratio_pct"] == 66.7
    assert prem["lianban_count"] == 2
    assert prem["lianban_avg_pct"] == 2.0
    assert prem["big_loss_count"] == 1
    assert prem["tone"] == "strong"

    # 2. THS 全市场四档附带真实涨跌家数与涨幅中位数
    monkeypatch.setattr(ms, "_THS_TIER_MIN_ROWS", 3)
    rows = [
        {"股票代码": "600001.SH", "特大单净额[20261208]": "1e8", "dde大单净额[20261208]": "1e8", "中单净额[20261208]": "-1e8", "小单净额[20261208]": "-1e8", "最新涨跌幅": "5.2"},
        {"股票代码": "000001.SZ", "特大单净额[20261208]": "2e8", "dde大单净额[20261208]": "1e8", "中单净额[20261208]": "-1e8", "小单净额[20261208]": "-2e8", "最新涨跌幅": "1.6"},
        {"股票代码": "000002.SZ", "特大单净额[20261208]": "-1e8", "dde大单净额[20261208]": "0", "中单净额[20261208]": "0", "小单净额[20261208]": "1e8", "最新涨跌幅": "-2.0"},
        {"股票代码": "830001.BJ", "特大单净额[20261208]": "1e8", "dde大单净额[20261208]": "1e8", "中单净额[20261208]": "0", "小单净额[20261208]": "0", "最新涨跌幅": "10.0"},  # 北交所剔除
    ]
    summary = ms._summarize_ths_tier_rows(rows, "2026-12-08", "2026-12-08T10:30:00+08:00")
    assert summary is not None
    mb = summary["market_breadth"]
    assert mb["source"] == "ths_full_market"
    assert mb["up_count"] == 2
    assert mb["down_count"] == 1
    assert mb["total_count"] == 3
    assert mb["up_ratio_pct"] == 66.7
    assert mb["median_pct_chg"] == 1.6

