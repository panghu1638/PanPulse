"""maintenance.run_retention_cleanup 保留期清理逻辑测试（临时库，不碰真实 reviews.db）。"""
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import maintenance  # noqa: E402


def _conn_with_tables(path):
    conn = sqlite3.connect(path)
    conn.execute(
        """CREATE TABLE market_sector_snapshots (
            id INTEGER PRIMARY KEY, trade_date TEXT, snapshot_key TEXT,
            source TEXT, payload TEXT, created_at TEXT)"""
    )
    conn.execute(
        """CREATE TABLE dragon_tiger_records (
            trade_date TEXT, ts_code TEXT, seat TEXT, net_yi REAL)"""
    )
    return conn


def _conn_with_all_trade_tables(path):
    """生产 _KEEP_TRADE_DATES 四表齐建：跑未被 monkeypatch 的真实窗口。"""
    conn = _conn_with_tables(path)
    conn.execute(
        "CREATE TABLE market_limit_snapshots (trade_date TEXT, bucket_ts TEXT, direction TEXT)"
    )
    conn.execute(
        "CREATE TABLE market_limit_pool_details (trade_date TEXT, direction TEXT, ts_code TEXT)"
    )
    conn.execute(
        "CREATE TABLE sector_snapshots (trade_date TEXT, sector_code TEXT, sector_name TEXT)"
    )
    return conn


def test_keep_trade_dates_retains_recent_sessions(tmp_path, monkeypatch):
    db = tmp_path / "m.db"
    conn = _conn_with_tables(db)
    # 4 个交易日、每天 3 个检查点
    for day in ("2026-08-24", "2026-08-25", "2026-08-26", "2026-08-27"):
        for i in range(3):
            conn.execute(
                "INSERT INTO market_sector_snapshots (trade_date, snapshot_key) VALUES (?, ?)",
                (day, f"{day} 10:{i}0:00"),
            )
    conn.commit()
    conn.close()

    monkeypatch.setattr(maintenance, "DB_PATH", str(db))
    monkeypatch.setattr(
        maintenance, "_KEEP_TRADE_DATES",
        [("market_sector_snapshots", "trade_date", 2)],
    )
    monkeypatch.setattr(maintenance, "_KEEP_DAYS", [])
    monkeypatch.setattr(maintenance, "_VACUUM_ROW_THRESHOLD", 10**9)

    removed = maintenance.run_retention_cleanup()

    assert removed == {"market_sector_snapshots": 6}
    conn = sqlite3.connect(db)
    dates = [r[0] for r in conn.execute("SELECT DISTINCT trade_date FROM market_sector_snapshots")]
    conn.close()
    assert dates == ["2026-08-26", "2026-08-27"]


def test_keep_days_cutoff_by_calendar(tmp_path, monkeypatch):
    db = tmp_path / "m.db"
    conn = _conn_with_tables(db)
    conn.executemany(
        "INSERT INTO dragon_tiger_records VALUES (?, '600000', '席位', 1.0)",
        [("2025-01-05",), ("2026-08-26",)],
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(maintenance, "DB_PATH", str(db))
    monkeypatch.setattr(maintenance, "_KEEP_TRADE_DATES", [])
    monkeypatch.setattr(
        maintenance, "_KEEP_DAYS", [("dragon_tiger_records", "trade_date", 365)],
    )
    monkeypatch.setattr(maintenance, "_VACUUM_ROW_THRESHOLD", 10**9)

    removed = maintenance.run_retention_cleanup()

    assert removed == {"dragon_tiger_records": 1}
    conn = sqlite3.connect(db)
    remaining = [r[0] for r in conn.execute("SELECT trade_date FROM dragon_tiger_records")]
    conn.close()
    assert remaining == ["2026-08-26"]


def test_noop_when_within_window(tmp_path, monkeypatch):
    db = tmp_path / "m.db"
    conn = _conn_with_tables(db)
    conn.execute(
        "INSERT INTO market_sector_snapshots (trade_date, snapshot_key) VALUES ('2026-08-27', 'k')"
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(maintenance, "DB_PATH", str(db))
    monkeypatch.setattr(
        maintenance, "_KEEP_TRADE_DATES", [("market_sector_snapshots", "trade_date", 12)],
    )
    monkeypatch.setattr(maintenance, "_KEEP_DAYS", [])

    assert maintenance.run_retention_cleanup() == {}


def test_production_window_keeps_180_days_of_sector_snapshots(tmp_path, monkeypatch):
    """天眼流回放窗（10-01-retention-window）：180 交易日内的旧竞价/盘中板块
    快照必须保留（窗口内最旧一天仍在），超窗的仍被清。用生产窗口常量跑，
    有人把窗口改回去时这里会先红。"""
    db = tmp_path / "m.db"
    conn = _conn_with_all_trade_tables(db)
    # 200 个连续日、每天 1 行竞价明细 + 1 行盘中板块快照；最旧 20 天超窗
    base = date(2026, 1, 5)
    for i in range(200):
        day = (base + timedelta(days=i)).isoformat()
        for source in ("thsdk_auction_wencai", "eastmoney_sector_fund_flow"):
            conn.execute(
                "INSERT INTO market_sector_snapshots (trade_date, snapshot_key, source) "
                "VALUES (?, ?, ?)",
                (day, f"{day} 09:25", source),
            )
    conn.commit()
    conn.close()

    monkeypatch.setattr(maintenance, "DB_PATH", str(db))
    # _KEEP_TRADE_DATES 用生产配置原样参与；只屏蔽自然日清理与 VACUUM
    monkeypatch.setattr(maintenance, "_KEEP_DAYS", [])
    monkeypatch.setattr(maintenance, "_VACUUM_ROW_THRESHOLD", 10**9)

    removed = maintenance.run_retention_cleanup()

    assert removed == {"market_sector_snapshots": 40}  # 20 天 × 2 行
    conn = sqlite3.connect(db)
    kept = [
        r[0] for r in conn.execute(
            "SELECT DISTINCT trade_date FROM market_sector_snapshots ORDER BY trade_date"
        )
    ]
    conn.close()
    assert len(kept) == maintenance.SECTOR_SNAPSHOT_KEEP_TRADE_DATES
    assert kept[0] == (base + timedelta(days=200 - 180)).isoformat()  # 窗口内最旧一天仍在
    assert (base + timedelta(days=200 - 181)).isoformat() not in kept  # 超窗第一天已清


def test_production_window_cleans_limit_snapshots_beyond_60(tmp_path, monkeypatch):
    """三池 5 分钟桶 60 交易日窗（天眼流涨停/炸板/回封事件回放）：超窗仍清，
    防止延长后无限膨胀。"""
    db = tmp_path / "m.db"
    conn = _conn_with_all_trade_tables(db)
    base = date(2026, 6, 1)
    for i in range(70):
        day = (base + timedelta(days=i)).isoformat()
        for direction in ("up", "down", "broken"):
            conn.execute(
                "INSERT INTO market_limit_snapshots VALUES (?, '09:35', ?)",
                (day, direction),
            )
    conn.commit()
    conn.close()

    monkeypatch.setattr(maintenance, "DB_PATH", str(db))
    monkeypatch.setattr(maintenance, "_KEEP_DAYS", [])
    monkeypatch.setattr(maintenance, "_VACUUM_ROW_THRESHOLD", 10**9)

    removed = maintenance.run_retention_cleanup()

    assert removed == {"market_limit_snapshots": 30}  # 10 天 × 3 池
    conn = sqlite3.connect(db)
    kept_dates = [
        r[0] for r in conn.execute(
            "SELECT DISTINCT trade_date FROM market_limit_snapshots ORDER BY trade_date"
        )
    ]
    conn.close()
    assert len(kept_dates) == maintenance.LIMIT_SNAPSHOT_KEEP_TRADE_DATES
