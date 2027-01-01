"""A5 独立修复回归护栏：ST 龙虎榜过滤、复盘池收盘日对齐与删自选级联清规则、三池完整桶判定。"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import sqlite3
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import db
import hot_money as hm
import limit_pool_snapshots as lps
import tushare_client as tc
import watch_rules as wr
import watchlist_monitor as wm

SH_TZ = ZoneInfo("Asia/Shanghai")


def test_limit_pool_is_complete_bucket():
    assert lps.is_complete_bucket({"up": {}, "down": {}, "broken": {}}) is True
    assert lps.is_complete_bucket({"up": {}, "down": {}}) is False
    assert lps.is_complete_bucket({}) is False
    assert lps.is_complete_bucket(None) is False


def test_hot_money_is_st_stock_and_overview_filtering(monkeypatch, tmp_path):
    for name in ("ST恒信", "*ST赛为", "S*ST华塑", "SST前锋", "＊ＳＴ启环", "XD*ST测试", "DRST测试", "st小写"):
        assert hm.is_st_stock(name) is True, name
    for name in ("浦发银行", "N沈鼓", "C新股", "中钨高新", "", None):
        assert hm.is_st_stock(name) is False, name

    db_path = tmp_path / "lhb_st.db"
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    monkeypatch.setattr(hm, "get_conn", db.get_conn)
    db.init_db()
    hm._ensure_tables()
    hm._overview_cache.clear()

    with db.get_conn() as c:
        c.execute(
            "INSERT INTO dragon_tiger_capture_log (trade_date, record_count, stock_count) VALUES ('2026-12-23', 5, 2)"
        )
        c.executemany(
            """INSERT INTO dragon_tiger_stocks
               (trade_date, ts_code, name, close, pct_chg, amount_yi, net_amount_yi, reason)
               VALUES (?,?,?,?,?,?,?,?)""",
            [
                ("2026-12-23", "600001.SH", "正常科技", 12.0, 10.0, 20.0, 1.5, "日涨幅偏离值达7%"),
                ("2026-12-23", "300044.SZ", "*ST赛为", 4.5, 20.0, 8.0, 0.8, "日涨幅偏离值达7%"),
            ],
        )
        c.executemany(
            """INSERT INTO dragon_tiger_records
               (trade_date, ts_code, stock_name, industry, seat, period, buy_yi, sell_yi, net_yi, reason, pct_chg)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            [
                ("2026-12-23", "600001.SH", "正常科技", "半导体", "开源证券股份有限公司西安太华路证券营业部", "当日榜", 0.6, 0.0, 0.6, "涨幅偏离", 10.0),
                ("2026-12-23", "600001.SH", "正常科技", "半导体", "某陌生大资金营业部", "当日榜", 0.8, 0.0, 0.8, "涨幅偏离", 10.0),
                ("2026-12-23", "300044.SZ", "*ST赛为", "计算机", "开源证券股份有限公司西安太华路证券营业部", "当日榜", 0.9, 0.0, 0.9, "涨幅偏离", 20.0),
                ("2026-12-23", "300044.SZ", "*ST赛为", "计算机", "国泰海通证券股份有限公司北京知春路证券营业部", "当日榜", 0.7, 0.0, 0.7, "涨幅偏离", 20.0),
                ("2026-12-23", "300044.SZ", "*ST赛为", "计算机", "某陌生大资金营业部", "当日榜", 0.9, 0.0, 0.9, "涨幅偏离", 20.0),
            ],
        )
        c.commit()

    monkeypatch.setattr(tc, "resolve_trade_date", lambda _: "20261223")
    monkeypatch.setattr(tc, "_recent_trade_dates", lambda *_: ["20261223"])
    monkeypatch.setattr(hm, "_limit_streaks", lambda *_: {})
    monkeypatch.setattr(hm, "_prefetch_hot_money_concepts", lambda *_: None)
    monkeypatch.setattr(
        hm,
        "_mainline_context",
        lambda *_: {
            "available": False, "leaders": [], "laggards": [],
            "leader_camps": [], "laggard_camps": [],
            "confirmed_camps": [], "confirmed_families": [],
        },
    )

    overview = hm.get_hot_money_overview("2026-12-23", lookback=1)
    assert overview["today_record_count"] == 2
    assert overview["synergy_stocks"] == []
    assert [s["ts_code"] for s in overview["unknown_big_stocks"]] == ["600001.SH"]
    assert all(not hm.is_st_stock(w["stock_name"]) for w in overview["tomorrow_watchlist"])
    taihualu = next(s for s in overview["seats"] if s["key"] == "taihuanlu")
    assert [a["ts_code"] for a in taihualu["activities"]] == ["600001.SH"]
    assert taihualu["today_net_yi"] == 0.6

    # 原始落库与显式单股查询保留真实记录
    detail = hm.get_stock_dragon_tiger("300044")
    assert detail["available"] is True
    assert detail["name"] == "*ST赛为"
    hm._overview_cache.clear()


def test_pool_trade_date_aligns_to_last_close_before_1510(monkeypatch):
    def fake_cal(date_str: str) -> str:
        return {"2026-12-21": "20261221", "2026-12-20": "20261218"}.get(date_str, "20261218")

    monkeypatch.setattr(tc, "resolve_calendar_trade_date", fake_cal)
    # 盘中 10:30 未收盘 → 回落上一收盘交易日 2026-12-18
    assert wm._pool_trade_date(datetime(2026, 12, 21, 10, 30, tzinfo=SH_TZ)) == "2026-12-18"
    # 15:10 收盘定格后 → 当日 2026-12-21
    assert wm._pool_trade_date(datetime(2026, 12, 21, 15, 10, tzinfo=SH_TZ)) == "2026-12-21"


def test_remove_watchlist_cascades_auto_rules_and_keeps_manual_rules(monkeypatch, tmp_path):
    db_path = tmp_path / "watch_clean.db"
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    monkeypatch.setattr(wm, "get_conn", db.get_conn)
    monkeypatch.setattr(wm, "_pool_trade_date", lambda now=None: "2026-12-21")
    db.init_db()

    with db.get_conn() as conn:
        wm._ensure_table(conn)
        wr.ensure_tables(conn)
        conn.execute(
            "INSERT INTO watchlist_stocks (code, name, industry, added_at) VALUES ('300408', '三环集团', '电子', '2026-12-21T09:30:00')"
        )
        conn.executemany(
            """INSERT INTO watch_rules
               (id, code, name, kind, metric, op, value, severity, direction, origin, enabled, created_at, updated_at)
               VALUES (?, '300408', ?, 'threshold', 'main_delta_5m', '<=', -0.1, 'urgent', 'warn', ?, 1, '2026-12-21T09:30:00', '2026-12-21T09:30:00')""",
            [
                ("auto:outflow:5m:300408", "5分钟急撤", "manual"),
                ("sync:300408:stop", "复盘防守", "review_sync"),
                ("manual:300408:custom", "手工自定义", "manual"),
            ],
        )
        conn.commit()

    assert wm.remove_watchlist("300408") is True
    with sqlite3.connect(db_path) as conn:
        left_ids = [r[0] for r in conn.execute("SELECT id FROM watch_rules WHERE code='300408'").fetchall()]
    assert left_ids == ["manual:300408:custom"]
