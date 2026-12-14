"""盘面路由器测试（10-17：行情匹配战法 + 三器淘汰裁决）。"""
from __future__ import annotations

import sqlite3

import pytest

import screener_regime_router as rrr


@pytest.fixture()
def mem_db(monkeypatch, tmp_path):
    db_path = tmp_path / "route.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row  # 对齐生产契约（db.get_conn 恒为 Row）
    conn.execute("""CREATE TABLE screeners (id INTEGER PRIMARY KEY, name TEXT,
        description TEXT DEFAULT '', hold_days INTEGER DEFAULT 2,
        target_pct REAL DEFAULT 10, benchmark TEXT DEFAULT '', color TEXT DEFAULT '',
        sort_order INTEGER DEFAULT 0, archived INTEGER DEFAULT 0,
        created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '')""")
    conn.execute("""CREATE TABLE screener_picks (id INTEGER PRIMARY KEY AUTOINCREMENT,
        screener_id INTEGER, pick_date TEXT, symbol TEXT, name TEXT DEFAULT '',
        entry_close REAL, entry_trade_date TEXT, note TEXT DEFAULT '',
        sector TEXT DEFAULT '', risk_level TEXT DEFAULT '',
        day_returns TEXT, max_return_pct REAL, end_return_pct REAL,
        next_day_return_pct REAL, day_excess TEXT, max_excess_pct REAL,
        end_excess_pct REAL, next_day_excess_pct REAL, settled INTEGER DEFAULT 0,
        evaluated_at TEXT, created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '',
        unbuyable INTEGER DEFAULT 0)""")
    conn.execute("""CREATE TABLE market_pulse_history (trade_date TEXT PRIMARY KEY,
        posture_class TEXT DEFAULT '', phase TEXT DEFAULT '')""")
    conn.commit()

    class FakeConn:
        def __init__(self, real):
            self._real = real

        def __getattr__(self, name):
            return getattr(self._real, name)

        def __enter__(self):
            return self._real

        def __exit__(self, *a):
            return False

        def close(self):
            pass

    monkeypatch.setattr(rrr, "get_conn", lambda: FakeConn(conn))
    # 姿态档案：构造 10 个 trial 日 + 10 个 defend 日（满足交易日数门槛 MIN_BUCKET_DAYS=10）
    trial_days = [f"2026-10-{d:02d}" for d in range(1, 11)]
    defend_days = [f"2026-10-{d:02d}" for d in range(11, 21)]
    for d in trial_days:
        conn.execute("INSERT INTO market_pulse_history VALUES (?, 'trial', '混沌期')", (d,))
    for d in defend_days:
        conn.execute("INSERT INTO market_pulse_history VALUES (?, 'defend', '混沌期')", (d,))
    # #1 强攻器：trial 10日25票均超额 +0.8%（推荐档）；defend 10日22票 -1.0%（歇菜档）
    for i in range(25):
        conn.execute("INSERT INTO screener_picks (screener_id,pick_date,settled,unbuyable,end_excess_pct) VALUES (1,?,1,0,0.8)", (trial_days[i % 10],))
    for i in range(22):
        conn.execute("INSERT INTO screener_picks (screener_id,pick_date,settled,unbuyable,end_excess_pct) VALUES (1,?,1,0,-1.0)", (defend_days[i % 10],))
    # #2 攒样本器：trial 仅 5 票
    for i in range(5):
        conn.execute("INSERT INTO screener_picks (screener_id,pick_date,settled,unbuyable,end_excess_pct) VALUES (2,?,1,0,3.0)", (trial_days[i % 5],))
    # #3 归档器：不该出现在路由
    conn.execute("INSERT INTO screener_picks (screener_id,pick_date,settled,unbuyable,end_excess_pct) VALUES (3,'2026-10-10',1,0,9.9)")
    conn.execute("INSERT INTO screeners (id,name,archived) VALUES (1,'强攻器',0),(2,'小样器',0),(3,'归档器',1)")
    # #4 今日(defend)零样本器
    conn.execute("INSERT INTO screeners (id,name,archived) VALUES (4,'新器',0)")
    conn.commit()
    return conn


class TestRegimeLabels:
    def test_label_boundaries(self, mem_db):
        labels = rrr.compute_regime_labels()
        s1 = labels[1]["buckets"]
        assert s1["trial"]["label"] == "recommend"   # +0.8 ≥ +0.5 且 n=25≥20 且 days=10≥10
        assert s1["defend"]["label"] == "rest"       # -1.0 ≤ -0.5 且 n=22≥20 且 days=10≥10
        assert labels[2]["buckets"]["trial"]["label"] == "collecting"  # n=5<20
        assert 3 not in labels  # 归档器不进路由

    def test_today_route_defend(self, mem_db):
        route = rrr.get_today_route("2026-10-20")
        assert route["posture"] == "defend" and route["posture_label"] == "防守"
        assert [x["name"] for x in route["rest"]] == ["强攻器"]
        assert {x["name"] for x in route["collecting"]} == {"小样器", "新器"}  # defend 零样本也归攒样本

    def test_today_route_trial(self, mem_db):
        route = rrr.get_today_route("2026-10-10")
        assert [x["name"] for x in route["recommend"]] == ["强攻器"]
        assert route["rule"]["mode"] == "v1-提示不拦截"
