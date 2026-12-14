"""Wave 2（2026-12-08 进化审）纪律堤坝铁壁回归测试：
1. 枚举 Literal 约束（堵大小写/任意字符串穿透整条闸链）；
2. DELETE 持仓复盘 409 拦截、PUT 改 holding 为 watch 400、PUT 改历史 holding 400；
3. 连续持仓期间严禁延后 entry_date / 下调 holding_cost；
4. holding + buy 纳入持仓纪律检查、symbol 加后缀不绕过历史基线；
5. 破防守价 / 5% 最大亏损止损服务端硬闸 + 复盘当日 K 线一致性校验；
6. 大盘 trade_date 不一致 fail-closed 400、情绪子闸非 ValueError 写路径转 400；
7. 总仓位敞口计入本次 planned_position；
8. watch_health 补 initial_stop_price 兜底、position_verdict 5% 亏损红线与 posture_class='defend'。
"""
import sqlite3
import tempfile
from pathlib import Path
from unittest import mock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

import db
import position_verdict as pv
import reviews_api
import watch_health as wh
from reviews_api import delete_review, save_review, update_review
from schemas import ReviewCreate, ReviewUpdate


def _market(permission="normal", emotion="混沌期", max_position_pct=40, trade_date="2026-11-05"):
    return {
        "trade_date": trade_date,
        "tomorrow_plan": {"permission": permission, "label": "测试", "max_position_pct": max_position_pct},
        "suggested_emotion": emotion,
    }


def _cycle(trade_date="2026-11-05"):
    return {
        "trade_date": trade_date,
        "sentiment": {"pool": 60, "top_streak": 5, "broken_rate": 20.0, "streak_delta": 0},
    }


def _bars(*pairs):
    return [{"date": d, "close": c} for d, c in pairs]


@pytest.fixture()
def isolated_reviews_db(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        db_path = str(Path(tmp) / "reviews.db")
        monkeypatch.setattr(db, "DB_PATH", db_path)
        db.init_db()
        monkeypatch.setattr(reviews_api, "get_conn", db.get_conn)
        monkeypatch.setattr(reviews_api, "_resolve_pool_trade_date", lambda d: None)
        monkeypatch.setattr(reviews_api, "_load_cycle_sentiment", lambda d: _cycle(d))
        monkeypatch.setattr(reviews_api, "get_market_overview_resilient", lambda d: _market(trade_date=d))
        yield db_path


def _insert_holding(db_path: str, symbol="600519", review_date="2026-11-04",
                    stop=9.5, cost=10.0, entry_date="2026-11-03", max_days=2, pos=20.0):
    with sqlite3.connect(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO reviews (symbol, name, review_date, position_status, next_action,"
            " holding_cost, current_position, stop_price, initial_stop_price, entry_date, max_holding_days)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (symbol, "测试", review_date, "holding", "hold", cost, pos, stop, stop, entry_date, max_days),
        )
        conn.commit()
        return cur.lastrowid


def test_enum_literal_blocks_case_and_garbage_bypass():
    with pytest.raises(ValidationError):
        ReviewCreate(symbol="600519", review_date="2026-11-05", next_action="BUY")
    with pytest.raises(ValidationError):
        ReviewCreate(symbol="600519", review_date="2026-11-05", position_status="HOLDING")
    with pytest.raises(ValidationError):
        ReviewCreate(symbol="600519", review_date="2026-11-05", logic_status="INVALID")
    with pytest.raises(ValidationError):
        ReviewUpdate(next_action="keep")


def test_delete_holding_review_rejected_with_409(isolated_reviews_db):
    rid = _insert_holding(isolated_reviews_db)
    with pytest.raises(HTTPException) as exc_info:
        delete_review(rid)
    assert exc_info.value.status_code == 409
    assert "不可直接删除" in str(exc_info.value.detail)
    with sqlite3.connect(isolated_reviews_db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM reviews WHERE id=?", (rid,)).fetchone()[0] == 1


def test_put_holding_to_watch_and_historical_holding_mutation_blocked(isolated_reviews_db):
    rid1 = _insert_holding(isolated_reviews_db, review_date="2026-11-04")
    _insert_holding(isolated_reviews_db, review_date="2026-11-05")

    with pytest.raises(HTTPException) as exc1:
        update_review(rid1, ReviewUpdate(position_status="watch"), version_reason="洗白")
    assert exc1.value.status_code == 400
    assert "watch" in str(exc1.value.detail)

    with pytest.raises(HTTPException) as exc2:
        update_review(rid1, ReviewUpdate(position_status="exited"), version_reason="改历史")
    assert exc2.value.status_code == 400
    assert "更晚日期" in str(exc2.value.detail)


def test_entry_date_postpone_and_cost_lowering_blocked(isolated_reviews_db):
    _insert_holding(isolated_reviews_db, review_date="2026-11-04", entry_date="2026-11-03", cost=10.0)

    with pytest.raises(HTTPException) as exc1:
        save_review(ReviewCreate(
            symbol="600519", review_date="2026-11-05", position_status="holding", next_action="hold",
            holding_cost=10.0, stop_price=9.5, initial_stop_price=9.5, entry_date="2026-11-05", max_holding_days=2,
        ), version_reason="改晚入场")
    assert exc1.value.status_code == 400
    assert "入场日期" in str(exc1.value.detail)

    with pytest.raises(HTTPException) as exc2:
        save_review(ReviewCreate(
            symbol="600519", review_date="2026-11-05", position_status="holding", next_action="hold",
            holding_cost=9.2, stop_price=9.5, initial_stop_price=9.5, entry_date="2026-11-03", max_holding_days=2,
        ), version_reason="改低成本")
    assert exc2.value.status_code == 400
    assert "成本价" in str(exc2.value.detail)


def test_symbol_suffix_variant_cannot_bypass_holding_baseline(isolated_reviews_db):
    _insert_holding(isolated_reviews_db, symbol="600519", review_date="2026-11-04", stop=9.5)
    with pytest.raises(HTTPException) as exc:
        save_review(ReviewCreate(
            symbol="600519.SH", review_date="2026-11-05", position_status="holding", next_action="hold",
            holding_cost=10.0, stop_price=9.0, initial_stop_price=9.0, entry_date="2026-11-03", max_holding_days=2,
        ), version_reason="加后缀洗白")
    assert exc.value.status_code == 400
    assert "防守价" in str(exc.value.detail)


def test_holding_buy_and_stop_breach_and_five_pct_loss_and_stale_kline_blocked(isolated_reviews_db, monkeypatch):
    # 1) holding + buy 现价低于成本必须按向下补仓拦截
    monkeypatch.setattr(reviews_api, "get_kline", lambda *a, **kw: _bars(("2026-11-05", 9.7)))
    with pytest.raises(HTTPException) as exc_buy:
        save_review(ReviewCreate(
            symbol="600519", review_date="2026-11-05", position_status="holding", next_action="buy",
            planned_position=20, holding_cost=10.0, stop_price=9.5, initial_stop_price=9.5,
            entry_date="2026-11-05", max_holding_days=2,
        ), version_reason="holding+buy")
    assert exc_buy.value.status_code == 400
    assert "补仓" in str(exc_buy.value.detail)

    # 2) 持有第 2 日（即便 max_holding_days=5）收盘破防守价 → 400
    monkeypatch.setattr(reviews_api, "get_kline", lambda *a, **kw: _bars(("2026-11-04", 10.0), ("2026-11-05", 9.5)))
    with pytest.raises(HTTPException) as exc_stop:
        save_review(ReviewCreate(
            symbol="600519", review_date="2026-11-05", position_status="holding", next_action="hold",
            holding_cost=10.0, stop_price=9.6, initial_stop_price=9.6, entry_date="2026-11-04", max_holding_days=5,
        ), version_reason="破防守")
    assert exc_stop.value.status_code == 400
    assert "防守价" in str(exc_stop.value.detail)

    # 3) 亏损达 5% 红线（防守价设在 9.0 未破但亏 5%）→ 400
    monkeypatch.setattr(reviews_api, "get_kline", lambda *a, **kw: _bars(("2026-11-04", 10.0), ("2026-11-05", 9.5)))
    with pytest.raises(HTTPException) as exc_5pct:
        save_review(ReviewCreate(
            symbol="600519", review_date="2026-11-05", position_status="holding", next_action="hold",
            holding_cost=10.0, stop_price=9.0, initial_stop_price=9.0, entry_date="2026-11-04", max_holding_days=5,
        ), version_reason="5%止损")
    assert exc_5pct.value.status_code == 400
    assert "5%" in str(exc_5pct.value.detail)

    # 4) 缺少复盘当日 K 线（仅返回昨日 11-04）→ fail-closed 400
    monkeypatch.setattr(reviews_api, "get_kline", lambda *a, **kw: _bars(("2026-11-04", 10.5)))
    with pytest.raises(HTTPException) as exc_stale:
        save_review(ReviewCreate(
            symbol="600519", review_date="2026-11-05", position_status="holding", next_action="hold",
            holding_cost=10.0, stop_price=9.6, initial_stop_price=9.6, entry_date="2026-11-04", max_holding_days=5,
        ), version_reason="缺当日K线")
    assert exc_stale.value.status_code == 400
    assert "尚未获取到 2026-11-05" in str(exc_stale.value.detail)


def test_projected_total_exposure_and_market_date_mismatch_and_sentiment_error_400(isolated_reviews_db, monkeypatch):
    # 1) 已有持仓 35%（混沌期上限 40%），再买新票 20% → 预计总仓位 55% > 40% → 400
    _insert_holding(isolated_reviews_db, symbol="300750", review_date="2026-11-04", pos=35.0)
    with pytest.raises(HTTPException) as exc_exp:
        save_review(ReviewCreate(
            symbol="600519", review_date="2026-11-05", position_status="watch", next_action="buy",
            planned_position=20,
        ), version_reason="突破总仓位")
    assert exc_exp.value.status_code == 400
    assert "预计总仓位" in str(exc_exp.value.detail)

    # 2) 大盘返回昨日 trade_date=2026-11-04 与复盘日 2026-11-05 不一致 → 400
    monkeypatch.setattr(reviews_api, "get_market_overview_resilient", lambda d: _market(trade_date="2026-11-04"))
    with pytest.raises(HTTPException) as exc_date:
        save_review(ReviewCreate(
            symbol="600519", review_date="2026-11-05", position_status="watch", next_action="buy",
            planned_position=5,
        ), version_reason="借昨日权限")
    assert exc_date.value.status_code == 400
    assert "日期" in str(exc_date.value.detail)

    # 3) _load_cycle_sentiment 抛非 ValueError（如 RuntimeError）在写路径转 HTTP 400 而非 500
    monkeypatch.setattr(reviews_api, "get_market_overview_resilient", lambda d: _market(trade_date=d))
    monkeypatch.setattr(reviews_api, "_load_cycle_sentiment", mock.Mock(side_effect=RuntimeError("db down")))
    with pytest.raises(HTTPException) as exc_err:
        save_review(ReviewCreate(
            symbol="600519", review_date="2026-11-05", position_status="watch", next_action="buy",
            planned_position=5,
        ), version_reason="情绪库异常")
    assert exc_err.value.status_code == 400
    assert "fail-closed" in str(exc_err.value.detail)


def test_watch_health_initial_stop_fallback_and_position_verdict_5pct_and_posture_class(isolated_reviews_db):
    with sqlite3.connect(isolated_reviews_db) as conn:
        conn.execute(
            "INSERT INTO reviews (symbol, name, review_date, position_status, holding_cost,"
            " stop_price, initial_stop_price, entry_date, max_holding_days, logic_status)"
            " VALUES ('600001.SH', '甲', '2026-11-04', 'holding', 10.0, NULL, 9.6, '2026-11-04', 2, 'valid')"
        )
        conn.commit()
    layer = wh._holding_layer("600001", {"price": 9.8}, "2026-11-05", db.get_conn, lambda d, n: ["2026-11-05"])
    assert layer["held"] is True
    assert layer["stop"] == 9.6

    # position_verdict: 5% 亏损红线直接判清仓
    res = pv.compute_conclusion({
        "holding": {"status": "ok", "held": True, "price": 9.5, "cost": 10.0, "stop": 9.0, "logic_status": "valid"},
        "intraday": {"status": "ok", "verdict": {"verdict": "ok"}},
        "flow": {"status": "ok", "days": [{"main_net": 1}, {"main_net": 1}]},
        "sector": {"status": "ok", "excess": 1.0},
        "market": {"status": "ok", "posture_class": "defend", "posture": "新防守文案"},
    })
    assert res["verdict"] == "clear"
    assert "5%" in res["reason"]
    # 结构化 posture_class == "defend" 即便中文文案改名仍判 -1
    assert res["votes"]["market"] == -1
