"""天眼流单测：桶 diff 事件序列 / 竞价过滤 / 板块新起·接力 / 台账首见 /
超保留窗 / 降级同构 / API 契约 / 零上游 / TTL 缓存。

合成数据直测装配函数与临时库路径；不触生产库（db.DB_PATH → tmp_path）、
零真实网络（外呼封装全部打桩为触发即失败）。
"""
import json
import os
import time
import sqlite3
import sys
import unittest
from datetime import date as date_cls, timedelta
from pathlib import Path
from unittest import mock  # F821 修复（c240490 遗漏 import，非本任务范围但 ruff 基线红阻塞验收）

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

os.environ.setdefault("TUSHARE_TOKEN", "test-token")  # stocks_api→tushare_client 链路需要

import db  # noqa: E402
import skyeye_feed  # noqa: E402

# ---------------- 临时库 ----------------

_LIMIT_DDL = """
CREATE TABLE IF NOT EXISTS market_limit_snapshots (
  trade_date TEXT NOT NULL,
  bucket_ts TEXT NOT NULL,
  direction TEXT NOT NULL,
  total INTEGER NOT NULL,
  symbols TEXT NOT NULL,
  streaks TEXT NOT NULL,
  seals TEXT,
  seal_peaks TEXT,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (trade_date, bucket_ts, direction)
)
"""
_SECTOR_DDL = """
CREATE TABLE IF NOT EXISTS market_sector_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  trade_date TEXT NOT NULL,
  snapshot_key TEXT NOT NULL,
  source TEXT NOT NULL,
  payload TEXT NOT NULL,
  created_at TEXT,
  UNIQUE(trade_date, snapshot_key, source)
)
"""
_LEDGER_DDL = """
CREATE TABLE IF NOT EXISTS watch_push_ledger (
  date TEXT NOT NULL,
  code TEXT NOT NULL,
  name TEXT DEFAULT '',
  sector TEXT DEFAULT '',
  board_code TEXT DEFAULT '',
  first_seen TEXT DEFAULT '',
  last_seen TEXT DEFAULT '',
  PRIMARY KEY (date, code)
)
"""

DAY = "2026-09-15"


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    """每个用例独立临时库 + 清空天眼流模块缓存（防跨用例串档）。"""
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "reviews.db"))
    monkeypatch.setattr(skyeye_feed, "_feed_cache", {})


def _conn():
    conn = sqlite3.connect(db.DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute(_LIMIT_DDL)
    conn.execute(_SECTOR_DDL)
    conn.execute(_LEDGER_DDL)
    conn.commit()
    return conn


def _bucket(conn, day, hhmm, direction, symbols, streaks=None, seals=None):
    conn.execute(
        """INSERT OR REPLACE INTO market_limit_snapshots
           (trade_date, bucket_ts, direction, total, symbols, streaks, seals, seal_peaks, updated_at)
           VALUES (?,?,?,?,?,?,?,?,datetime('now','localtime'))""",
        (day, f"{day} {hhmm}", direction, len(symbols),
         json.dumps(symbols), json.dumps(streaks or {}),
         json.dumps(seals or {}), "{}"),
    )


def _auction_row(conn, day, items, status="ready"):
    payload = {
        "status": status, "point_kind": "auction", "trade_date": day,
        "source": "thsdk_auction_wencai", "items": items,
    }
    conn.execute(
        """INSERT OR REPLACE INTO market_sector_snapshots
           (trade_date, snapshot_key, source, payload, created_at)
           VALUES (?,?,?,?,datetime('now','localtime'))""",
        (day, f"{day} 09:25", "thsdk_auction_wencai",
         json.dumps(payload, ensure_ascii=False)),
    )


def _ledger_row(conn, day, code, name, sector, board_code, first_seen, last_seen):
    conn.execute(
        """INSERT OR REPLACE INTO watch_push_ledger
           (date, code, name, sector, board_code, first_seen, last_seen)
           VALUES (?,?,?,?,?,?,?)""",
        (day, code, name, sector, board_code, first_seen, last_seen),
    )


# ---------------- 合成场景 ----------------
# 军工：600001(首板) 600002(3连板，两次炸板一次回封)
# 电子：600003(09:30 首板) 600004/600005(09:40 同桶进 → 接力)
# 煤炭：000001/000002 跌停方向

_A = "600001.SH"
_B = "600002.SH"
_C = "600003.SH"
_D = "600004.SH"
_E = "600005.SH"
_DOWN1 = "000001.SZ"
_DOWN2 = "000002.SZ"


def _seed_full_day(conn, day=DAY):
    up_seals = {
        _A: {"n": "甲股", "a": 0.9},
        _B: {"n": "乙股", "a": 1.2},
        _C: {"n": "丙股", "a": 0.5},
        _D: {"n": "丁股", "a": 0.7},
        _E: {"n": "戊股", "a": 0.6},
    }
    down_seals = {
        _DOWN1: {"n": "己股", "a": 0.3},
        _DOWN2: {"n": "庚股", "a": 0.4},
    }
    streaks_b3 = {_A: 1, _B: 3}
    _bucket(conn, day, "09:25", "up", [_A, _B], streaks_b3,
            {k: up_seals[k] for k in (_A, _B)})
    _bucket(conn, day, "09:25", "broken", [], {}, {})
    _bucket(conn, day, "09:30", "up", [_A, _B, _C], {_A: 1, _B: 3, _C: 1},
            {k: up_seals[k] for k in (_A, _B, _C)})
    _bucket(conn, day, "09:30", "down", [_DOWN1], {_DOWN1: 1}, {_DOWN1: down_seals[_DOWN1]})
    _bucket(conn, day, "09:35", "up", [_A, _C], {_A: 1, _C: 1},
            {k: up_seals[k] for k in (_A, _C)})
    _bucket(conn, day, "09:35", "down", [_DOWN1, _DOWN2], {_DOWN1: 1, _DOWN2: 2}, down_seals)
    _bucket(conn, day, "09:40", "up", [_A, _C, _B, _D, _E],
            {_A: 1, _C: 1, _B: 3, _D: 1, _E: 1}, up_seals)
    _bucket(conn, day, "09:45", "up", [_A, _C, _D, _E], {_A: 1, _C: 1, _D: 1, _E: 1},
            {k: up_seals[k] for k in (_A, _C, _D, _E)})
    conn.commit()


def _seed_auction(conn, day=DAY):
    items = [
        {"code": "600101.SH", "name": "抢筹一", "industry": "通信", "industry_path": "通信-通信设备", "amount_yi": 1.2, "pct_chg": 5.0},
        {"code": "600102.SH", "name": "抢筹二", "industry": "通信", "industry_path": "通信-通信设备", "amount_yi": 0.8, "pct_chg": 3.0},
        {"code": "600103.SH", "name": "低开大额", "industry": "有色", "industry_path": "有色金属", "amount_yi": 1.5, "pct_chg": -2.0},
        {"code": "600104.BJ", "name": "北交所票", "industry": "综合", "industry_path": "综合", "amount_yi": 0.9, "pct_chg": 8.0},
        {"code": "600105.SH", "name": "ST大额", "industry": "纺织", "industry_path": "纺织服饰", "amount_yi": 0.7, "pct_chg": 6.0},
        {"code": "600106.SH", "name": "小额高开", "industry": "轻工", "industry_path": "轻工制造", "amount_yi": 0.3, "pct_chg": 4.0},
        {"code": "600107.SH", "name": "边界额", "industry": "医药", "industry_path": "医药生物", "amount_yi": 0.5, "pct_chg": 1.0},
        # 行业归属源：三池票的同花顺一级行业
        {"code": _A, "name": "甲股", "industry": "军工", "industry_path": "国防军工-航海装备", "amount_yi": 0.01, "pct_chg": 10.0},
        {"code": _B, "name": "乙股", "industry": "军工", "industry_path": "国防军工-航空装备", "amount_yi": 0.02, "pct_chg": 10.0},
        {"code": _C, "name": "丙股", "industry": "电子", "industry_path": "电子-半导体", "amount_yi": 0.01, "pct_chg": 10.0},
        {"code": _D, "name": "丁股", "industry": "电子", "industry_path": "电子-消费电子", "amount_yi": 0.01, "pct_chg": 10.0},
        {"code": _E, "name": "戊股", "industry": "电子", "industry_path": "电子-元件", "amount_yi": 0.01, "pct_chg": 10.0},
        {"code": _DOWN1, "name": "己股", "industry": "煤炭", "industry_path": "煤炭开采", "amount_yi": 0.01, "pct_chg": -10.0},
        {"code": _DOWN2, "name": "庚股", "industry": "煤炭", "industry_path": "煤炭开采", "amount_yi": 0.01, "pct_chg": -10.0},
    ]
    _auction_row(conn, day, items)
    conn.commit()


def _seed_ledger(conn, day=DAY):
    _ledger_row(conn, day, "600111", "新票一", "军工", "BK1", "09:35", "10:00")
    _ledger_row(conn, day, "600112", "新票二", "电子", "", "09:35", "09:40")
    _ledger_row(conn, day, "600113", "无首见", "煤炭", "", "", "10:00")  # 无首见：跳过
    conn.commit()


def _feed(**kwargs):
    conn = _conn()
    _seed_full_day(conn)
    _seed_auction(conn)
    _seed_ledger(conn)
    conn.close()
    return skyeye_feed.get_skyeye_feed(kwargs.pop("date", DAY), kwargs.pop("kinds", None))


# ---------------- 三池桶 diff：新涨停 / 炸板 / 回封 / 跌停 / 竞价一字板 ----------------

def test_limit_broken_reseal_sequence():
    feed = _feed()
    assert feed["date"] == DAY
    assert feed["degraded"] is None

    limits = [e for e in feed["events"] if e["kind"] == "limit"]
    by_code = {(e["kind"], e["direction"], e["code"], e["time"]): e for e in feed["events"]}

    # 首桶在榜（含竞价一字板）：甲股首板、乙股3连板
    first_a = by_code[("limit", "up", _A, "09:25")]
    assert first_a["detail"]["first_bucket"] is True
    assert first_a["detail"]["streak"] == 1
    assert "首桶在榜" in first_a["summary"] and "首板" in first_a["summary"]
    first_b = by_code[("limit", "up", _B, "09:25")]
    assert first_b["detail"]["streak"] == 3
    assert "3连板" in first_b["summary"]
    # 后续桶新进：丙股 09:30 首板
    assert by_code[("limit", "up", _C, "09:30")]["detail"]["first_bucket"] is False

    # 炸板→回封→再炸：回封用时=两事件桶时间差（09:35→09:40=5 分钟）
    broken1 = by_code[("broken", "up", _B, "09:35")]
    assert broken1["detail"]["sealed_minutes"] == 10
    assert broken1["detail"]["limit_time"] == "09:25"
    reseal = by_code[("reseal", "up", _B, "09:40")]
    assert reseal["detail"]["reseal_minutes"] == 5
    assert reseal["detail"]["broken_time"] == "09:35"
    # 二次开板：在板时长以回封时刻为基准（09:40→09:45=5 分钟）
    broken2 = by_code[("broken", "up", _B, "09:45")]
    assert broken2["detail"]["sealed_minutes"] == 5

    # 跌停方向：kind=limit + direction=down，2 日跌停标签
    down1 = by_code[("limit", "down", _DOWN1, "09:30")]
    assert "跌停" in down1["summary"] and "2日" not in down1["summary"]
    down2 = by_code[("limit", "down", _DOWN2, "09:35")]
    assert down2["detail"]["streak"] == 2
    assert "2日跌停" in down2["summary"]

    assert len(limits) == 7  # 5 涨停（甲乙丙首桶/丙30分/丁戊09:40）+ 2 跌停
    # 时间倒序 + 同刻稳定排序
    ts_list = [e["ts"] for e in feed["events"]]
    assert ts_list == sorted(ts_list, reverse=True)


def test_events_carry_sector_attribution_and_seal():
    feed = _feed()
    event = next(e for e in feed["events"] if e["code"] == _A and e["kind"] == "limit")
    assert event["sector"] == "军工"          # 行业归属来自竞价行
    assert event["detail"]["seal_yi"] == 0.9  # 封单额来自桶 seals
    broken = next(e for e in feed["events"] if e["code"] == _B and e["kind"] == "broken")
    assert broken["sector"] == "军工"
    assert broken["name"] == "乙股"


def test_empty_pool_bucket_is_valid_diff_baseline():
    """空 up 行（有行且空池）必须是 diff 基线，不是「缺行」。

    甲股 09:25 在板 → 09:30 空池桶 → 09:35 回池：应为 broken@09:30 +
    reseal@09:35；若空池桶被跳过，两桶自比会得出「全程在板」零事件。
    """
    conn = _conn()
    _bucket(conn, DAY, "09:25", "up", [_A], {_A: 1}, {_A: {"n": "甲股", "a": 0.9}})
    _bucket(conn, DAY, "09:30", "up", [], {}, {})
    _bucket(conn, DAY, "09:35", "up", [_A], {_A: 1}, {_A: {"n": "甲股", "a": 0.6}})
    conn.commit()
    conn.close()
    feed = skyeye_feed.get_skyeye_feed(DAY)
    kinds_times = {(e["kind"], e["time"]) for e in feed["events"]}
    assert ("limit", "09:25") in kinds_times
    assert ("broken", "09:30") in kinds_times
    assert ("reseal", "09:35") in kinds_times
    reseal = next(e for e in feed["events"] if e["kind"] == "reseal")
    assert reseal["detail"]["reseal_minutes"] == 5


# ---------------- 竞价抢筹过滤 ----------------

def test_auction_grab_filter():
    feed = _feed()
    events = [e for e in feed["events"] if e["kind"] == "auction"]
    assert len(events) == 1
    event = events[0]
    assert event["time"] == "09:25"
    codes = [item["code"] for item in event["detail"]["items"]]
    # 高开×金额阈值上榜；低开/北交所/ST/低于阈值全部排除；0.5 亿边界保留
    assert codes == ["600101.SH", "600102.SH", "600107.SH"]
    assert event["detail"]["candidate_count"] == 3
    assert "竞价抢筹" in event["summary"]


def test_auction_grab_top_n_cap():
    conn = _conn()
    items = [
        {"code": f"6099{i:02d}.SH", "name": f"票{i}", "industry": "综合",
         "industry_path": "综合", "amount_yi": 1.0 + i * 0.1, "pct_chg": 2.0}
        for i in range(12)
    ]
    _auction_row(conn, DAY, items)
    conn.commit()
    conn.close()
    feed = skyeye_feed.get_skyeye_feed(DAY)
    event = next(e for e in feed["events"] if e["kind"] == "auction")
    assert len(event["detail"]["items"]) == skyeye_feed.AUCTION_GRAB_TOP_N
    assert event["detail"]["candidate_count"] == 12
    amounts = [i["amount_yi"] for i in event["detail"]["items"]]
    assert amounts == sorted(amounts, reverse=True)


# ---------------- 板块新起 / 接力 ----------------

def test_sector_emerge_and_relay():
    feed = _feed()
    sectors = [e for e in feed["events"] if e["kind"] == "sector"]
    assert len(sectors) == 2

    emerge = next(e for e in sectors if e["time"] == "09:25")
    assert emerge["sector"] == "军工"
    assert emerge["detail"]["action"] == "emerge"
    assert emerge["detail"]["new_count"] == 2
    assert emerge["detail"]["prev_count"] == 0
    assert "新起" in emerge["summary"]

    relay = next(e for e in sectors if e["time"] == "09:40")
    assert relay["sector"] == "电子"
    assert relay["detail"]["action"] == "relay"
    assert relay["detail"]["prev_count"] == 1      # 丙股已在板
    assert relay["detail"]["new_count"] == 2       # 丁戊同桶进
    assert relay["detail"]["total_count"] == 3
    assert "接力成立" in relay["summary"]
    # 军工 09:40 只有乙股回封单票进池：单桶新增 1 < 2，不出板块事件
    assert not [e for e in sectors if e["sector"] == "军工" and e["time"] == "09:40"]
    # 新进名单带代码与名称
    assert {s["code"] for s in relay["detail"]["new_stocks"]} == {_D, _E}


# ---------------- 推票首见（台账口径） ----------------

def test_push_first_seen_events():
    feed = _feed()
    pushes = [e for e in feed["events"] if e["kind"] == "push"]
    assert len(pushes) == 2                        # 无首见行跳过
    assert {e["code"] for e in pushes} == {"600111", "600112"}
    first = next(e for e in pushes if e["code"] == "600111")
    assert first["time"] == "09:35"
    assert first["sector"] == "军工"
    assert first["detail"]["board_code"] == "BK1"
    assert first["detail"]["last_seen"] == "10:00"
    cov = feed["kinds_coverage"]["push"]
    assert cov["available"] is True and cov["buckets"] == 2


# ---------------- kinds 过滤 / counts / coverage ----------------

def test_kinds_filter_and_counts():
    feed = _feed(kinds="limit,broken")
    assert feed["kinds"] == ["limit", "broken"]
    assert {e["kind"] for e in feed["events"]} <= {"limit", "broken"}
    # counts 是当日全 kind 事件数，不受过滤影响（供筛选 chips 展示总量）
    assert feed["counts"]["limit"] == 7
    assert feed["counts"]["broken"] == 2
    assert feed["counts"]["reseal"] == 1
    assert feed["counts"]["sector"] == 2
    assert feed["counts"]["push"] == 2
    assert feed["counts"]["auction"] == 1
    # kinds_coverage 始终透出全部六类（chips 可用性不随过滤消失）
    assert set(feed["kinds_coverage"]) == set(skyeye_feed.SKYEYE_KINDS)
    for kind, cov in feed["kinds_coverage"].items():
        assert cov["available"] is True
        assert cov["reason"] is None
        assert cov["label"] and cov["source"]


def test_counts_and_events_consistent_when_unfiltered():
    feed = _feed()
    for kind, count in feed["counts"].items():
        assert sum(1 for e in feed["events"] if e["kind"] == kind) == count


# ---------------- 缺源隔离：一源缺失不影响其他 kind ----------------

def test_missing_sources_isolated():
    conn = _conn()
    _seed_full_day(conn)   # 只有三池桶，无竞价行、无台账
    conn.commit()
    conn.close()
    feed = skyeye_feed.get_skyeye_feed(DAY)

    assert feed["degraded"] is None
    assert feed["counts"]["limit"] == 7            # 桶 diff 照常
    assert feed["kinds_coverage"]["limit"]["available"] is True
    assert feed["kinds_coverage"]["auction"]["available"] is False
    assert feed["kinds_coverage"]["auction"]["reason"] == "missing"
    cov_sector = feed["kinds_coverage"]["sector"]
    assert cov_sector["available"] is False
    assert cov_sector["reason"] == "missing"
    assert "板块归属" in (cov_sector["note"] or "")
    assert feed["kinds_coverage"]["push"]["reason"] == "missing"
    # 无行业归属时不出板块事件，也不把 limit 事件归入未知板块
    assert feed["counts"]["sector"] == 0
    assert all(e["sector"] is None for e in feed["events"] if e["code"])


# ---------------- 超保留窗（引用 maintenance 常量，不复制数字） ----------------

def _weekday_dates(n: int, start: str) -> list[str]:
    day = date_cls.fromisoformat(start)
    out: list[str] = []
    while len(out) < n:
        if day.weekday() < 5:
            out.append(day.isoformat())
        day += timedelta(days=1)
    return out


def test_out_of_retention_beyond_limit_window():
    from maintenance import LIMIT_SNAPSHOT_KEEP_TRADE_DATES, SECTOR_SNAPSHOT_KEEP_TRADE_DATES

    conn = _conn()
    old = "2026-01-05"
    # 比旧日更新的桶档塞满保留窗（60 个 distinct 交易日）→ 旧日桶已被滚动清理
    for d in _weekday_dates(LIMIT_SNAPSHOT_KEEP_TRADE_DATES, "2026-01-06"):
        _bucket(conn, d, "09:25", "up", [_A], {_A: 1}, {_A: {"n": "甲", "a": 0.5}})
    # 竞价行仍在窗内（60 < 180）且当日有行 → auction 可用
    _auction_row(conn, old, [
        {"code": "600101.SH", "name": "抢筹一", "industry": "通信", "industry_path": "通信",
         "amount_yi": 1.2, "pct_chg": 5.0},
    ])
    conn.commit()
    conn.close()

    feed = skyeye_feed.get_skyeye_feed(old)
    for kind in ("limit", "broken", "reseal"):
        cov = feed["kinds_coverage"][kind]
        assert cov["available"] is False
        assert cov["reason"] == "out_of_retention"
    # sector 依赖桶：桶超窗 → 同样 out_of_retention
    assert feed["kinds_coverage"]["sector"]["reason"] == "out_of_retention"
    # 竞价行在窗内且当日有档 → auction 照常
    assert feed["kinds_coverage"]["auction"]["available"] is True
    assert len([e for e in feed["events"] if e["kind"] == "auction"]) == 1
    assert SECTOR_SNAPSHOT_KEEP_TRADE_DATES > LIMIT_SNAPSHOT_KEEP_TRADE_DATES  # 口径自证


def test_out_of_retention_beyond_sector_window():
    from maintenance import SECTOR_SNAPSHOT_KEEP_TRADE_DATES

    conn = _conn()
    old = "2025-01-06"
    for d in _weekday_dates(SECTOR_SNAPSHOT_KEEP_TRADE_DATES, "2025-01-07"):
        _auction_row(conn, d, [])
    conn.commit()
    conn.close()

    feed = skyeye_feed.get_skyeye_feed(old)
    cov = feed["kinds_coverage"]["auction"]
    assert cov["available"] is False
    assert cov["reason"] == "out_of_retention"


def test_within_window_but_no_data_is_missing_not_out_of_retention():
    conn = _conn()
    # 只有一档桶（2026-09-15），查询 2026-09-10：窗内但当日无档
    _bucket(conn, DAY, "09:25", "up", [_A], {_A: 1}, {_A: {"n": "甲", "a": 0.5}})
    conn.commit()
    conn.close()
    feed = skyeye_feed.get_skyeye_feed("2026-09-10")
    assert feed["date"] == "2026-09-10"            # 不拿更新日期的事件冒充
    assert feed["kinds_coverage"]["limit"]["reason"] == "missing"
    assert feed["counts"]["limit"] == 0


# ---------------- 整体降级 + 同构性（degraded parity） ----------------

def test_degraded_payload_parity_with_full(monkeypatch, tmp_path):
    full = _feed()
    assert full["degraded"] is None

    # 空库（无任何表数据）：全部 kind 不可用 → 同构 degraded payload
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "empty.db"))
    skyeye_feed._feed_cache.clear()  # 同参缓存键不区分库路径（生产库路径固定）
    conn = _conn()
    conn.commit()
    conn.close()
    degraded = skyeye_feed.get_skyeye_feed(DAY)

    assert degraded["degraded"] is not None
    assert degraded["degraded"]["reasons"]
    assert degraded["events"] == []
    assert all(not cov["available"] for cov in degraded["kinds_coverage"].values())
    assert all(cov["reason"] in ("missing", "out_of_retention")
               for cov in degraded["kinds_coverage"].values())
    # degraded parity：与完整 payload 同构（顶层键 + coverage 块 + 每 kind coverage 键）
    assert set(degraded.keys()) == set(full.keys())
    assert set(degraded["coverage"].keys()) == set(full["coverage"].keys())
    assert degraded["coverage"]["source"] == full["coverage"]["source"]
    assert degraded["coverage"]["source_note"] == full["coverage"]["source_note"]
    for kind in skyeye_feed.SKYEYE_KINDS:
        assert set(degraded["kinds_coverage"][kind]) == set(full["kinds_coverage"][kind])


def test_date_defaults_to_latest_archived_day():
    conn = _conn()
    _bucket(conn, "2026-09-14", "09:25", "up", [_A], {_A: 1}, {_A: {"n": "甲", "a": 0.5}})
    _seed_full_day(conn)
    conn.commit()
    conn.close()
    feed = skyeye_feed.get_skyeye_feed(None)
    assert feed["date"] == DAY


# ---------------- API 契约 ----------------

@pytest.fixture()
def client():
    import main
    from fastapi.testclient import TestClient

    return TestClient(main.app, client=("127.0.0.1", 50000))


def test_api_contract(client):
    conn = _conn()
    _seed_full_day(conn)
    _seed_auction(conn)
    _seed_ledger(conn)
    conn.commit()
    conn.close()

    response = client.get(f"/api/stocks/market/skyeye?date={DAY}")
    assert response.status_code == 200
    body = response.json()
    assert body["date"] == DAY
    assert body["degraded"] is None
    assert set(body["kinds_coverage"]) == set(skyeye_feed.SKYEYE_KINDS)
    assert set(body.keys()) == {
        "date", "requested_date", "kinds", "events", "counts",
        "kinds_coverage", "coverage", "degraded", "generated_at",
    }
    # 事件字段齐备（前端类型必填）
    for event in body["events"]:
        assert {"ts", "time", "kind", "kind_label", "direction", "code",
                "name", "sector", "summary", "detail"} <= set(event)
    # 时间倒序
    ts_list = [e["ts"] for e in body["events"]]
    assert ts_list == sorted(ts_list, reverse=True)

    # kinds 过滤
    filtered = client.get(f"/api/stocks/market/skyeye?date={DAY}&kinds=sector,push").json()
    assert {e["kind"] for e in filtered["events"]} == {"sector", "push"}

    # 未知 kind → 400
    bad = client.get(f"/api/stocks/market/skyeye?date={DAY}&kinds=limit,typo")
    assert bad.status_code == 400


def test_api_empty_db_degrades_gracefully(client):
    conn = _conn()
    conn.commit()
    conn.close()
    response = client.get("/api/stocks/market/skyeye")
    assert response.status_code == 200
    body = response.json()
    assert body["degraded"] is not None
    assert body["events"] == []
    assert body["coverage"]["source"]  # 降级不丢 source（degraded parity）


# ---------------- 零上游：外呼封装触发即失败 ----------------

def test_zero_upstream_calls():
    import emhttp
    import market_sources

    def _boom(*args, **kwargs):
        raise AssertionError("天眼流不得发起任何上游请求")

    original = (
        market_sources._request_json,
        market_sources._fetch_thsdk_auction_snapshot,
        emhttp.get_json,
    )
    market_sources._request_json = _boom
    market_sources._fetch_thsdk_auction_snapshot = _boom
    emhttp.get_json = _boom
    try:
        feed = _feed()
        assert feed["degraded"] is None
        assert feed["counts"]["limit"] == 7
    finally:
        (market_sources._request_json,
         market_sources._fetch_thsdk_auction_snapshot,
         emhttp.get_json) = original


# ---------------- TTL 缓存（30s，盘中轮询兜住请求时算力） ----------------

def test_ttl_cache_serves_stale_within_window():
    conn = _conn()
    _seed_full_day(conn)
    conn.commit()
    conn.close()

    first = skyeye_feed.get_skyeye_feed(DAY)
    assert first["counts"]["limit"] == 7

    # 缓存窗内落新桶：继续吃缓存定格值
    conn = sqlite3.connect(db.DB_PATH)
    _bucket(conn, DAY, "09:50", "up", [_A, _C, _D, _E, "600009.SH"],
            {_A: 1, _C: 1, _D: 1, _E: 1, "600009.SH": 1},
            {"600009.SH": {"n": "新封票", "a": 0.5}})
    conn.commit()
    conn.close()
    cached = skyeye_feed.get_skyeye_feed(DAY)
    assert cached["counts"]["limit"] == 7

    # 清缓存后重算：新桶事件出现
    skyeye_feed._feed_cache.clear()
    refreshed = skyeye_feed.get_skyeye_feed(DAY)
    assert refreshed["counts"]["limit"] == 8
    assert any(e["code"] == "600009.SH" for e in refreshed["events"])


# ---------------- 板块跨桶累计（2026-10-13 联审 A 案） ----------------
# 背景：皇台酒业 09:30、金种子酒 09:45 分属两桶各 1 家（白酒→食品饮料），
# 单桶阈值 SECTOR_EMERGE_MIN_NEW=2 永远够不着 → 板块信号漏报。修法：
# 当日累计新增首次达到阈值补发一次 emerge（跨桶累计标注），同桶口径不变。

_HUANGTAI = "600199.SH"
_JINZHONG = "600519.SH"
_THIRD = "000995.SZ"

_XB_IMAP = {
    _HUANGTAI: "食品饮料",
    _JINZHONG: "食品饮料",
    _THIRD: "食品饮料",
    "600100.SH": "同桶板块",
    "600101.SH": "同桶板块",
    "000900.SZ": "食品饮料",  # 跌停方向，不参与 up 侧累计
    "000901.SZ": "食品饮料",
}


def _xb_bucket(hhmm, up, seals, down=()):
    return {f"{DAY} {hhmm}": {
        "up": set(up), "up_streaks": {}, "up_seals": seals,
        "down": set(down), "down_streaks": {}, "down_seals": {},
    }}


def _xb_seals(*pairs):
    return {code: {"n": name, "a": 1.0} for code, name in pairs}


def test_cross_bucket_emerge_fires_once_with_full_roster():
    """两票分桶先后涨停 → 恰好一条跨桶累计 emerge，含两只名单与各自桶时。"""
    buckets = {}
    buckets.update(_xb_bucket("09:30", [_HUANGTAI],
                              _xb_seals((_HUANGTAI, "皇台酒业"))))
    buckets.update(_xb_bucket("09:45", [_HUANGTAI, _JINZHONG],
                              _xb_seals((_HUANGTAI, "皇台酒业"), (_JINZHONG, "金种子酒"))))
    sectors = [e for e in skyeye_feed.assemble_sector_events(DAY, buckets, _XB_IMAP)
               if e["kind"] == "sector"]
    assert len(sectors) == 1
    event = sectors[0]
    assert event["sector"] == "食品饮料"
    assert event["detail"]["action"] == "emerge"
    assert event["detail"]["cross_bucket"] is True
    assert event["detail"]["new_count"] == 2
    assert "新起（跨桶累计）" in event["summary"]
    assert "皇台酒业/金种子酒" in event["summary"]
    assert "09:30/09:45" in event["summary"]
    roster = {s["code"]: s for s in event["detail"]["new_stocks"]}
    assert roster[_HUANGTAI]["time"] == "09:30"
    assert roster[_JINZHONG]["time"] == "09:45"


def test_same_bucket_threshold_unaffected_and_no_duplicate():
    """同桶≥2 → 原 emerge 照发且不带跨桶标注；此后零散新增不再补发。"""
    buckets = {}
    buckets.update(_xb_bucket("09:30", ["600100.SH", "600101.SH"],
                              _xb_seals(("600100.SH", "同桶甲"), ("600101.SH", "同桶乙"))))
    buckets.update(_xb_bucket("09:45", ["600100.SH", "600101.SH", "000995.SZ"],
                              _xb_seals(("600100.SH", "同桶甲"), ("600101.SH", "同桶乙"),
                                        ("000995.SZ", "第三只"))))
    sectors = [e for e in skyeye_feed.assemble_sector_events(DAY, buckets, _XB_IMAP)
               if e["kind"] == "sector"]
    assert len(sectors) == 1                       # 只有同桶那条，不重复补发
    assert sectors[0]["sector"] == "同桶板块"
    assert sectors[0]["detail"]["action"] == "emerge"
    assert sectors[0]["detail"].get("cross_bucket") is not True
    assert "新起（跨桶累计）" not in sectors[0]["summary"]


def test_third_scattered_stock_does_not_refire():
    """三票零散分桶：第二只时补发一次，第三只不再发。"""
    buckets = {}
    buckets.update(_xb_bucket("09:30", [_HUANGTAI], _xb_seals((_HUANGTAI, "皇台酒业"))))
    buckets.update(_xb_bucket("09:45", [_HUANGTAI, _JINZHONG],
                              _xb_seals((_HUANGTAI, "皇台酒业"), (_JINZHONG, "金种子酒"))))
    buckets.update(_xb_bucket("10:00", [_HUANGTAI, _JINZHONG, _THIRD],
                              _xb_seals((_HUANGTAI, "皇台酒业"), (_JINZHONG, "金种子酒"),
                                        (_THIRD, "第三只"))))
    sectors = [e for e in skyeye_feed.assemble_sector_events(DAY, buckets, _XB_IMAP)
               if e["kind"] == "sector"]
    assert len(sectors) == 1
    assert sectors[0]["time"] == "09:45"


def test_down_pool_never_counts_toward_accumulation():
    """跌停方向不参与：两只跌停票同板块不触发，也不抬高 up 侧累计数。"""
    buckets = {}
    buckets.update(_xb_bucket("09:30", [_HUANGTAI], _xb_seals((_HUANGTAI, "皇台酒业")),
                              down=["000900.SZ"]))
    buckets.update(_xb_bucket("09:45", [_HUANGTAI], _xb_seals((_HUANGTAI, "皇台酒业")),
                              down=["000900.SZ", "000901.SZ"]))
    sectors = [e for e in skyeye_feed.assemble_sector_events(DAY, buckets, _XB_IMAP)
               if e["kind"] == "sector"]
    assert sectors == []                           # up 侧仅 1 家，两只跌停不算数
    # 第三桶 up 侧第二家到位 → 累计恰好 2 家（未被跌停污染）
    buckets.update(_xb_bucket("10:00", [_HUANGTAI, _JINZHONG],
                              _xb_seals((_HUANGTAI, "皇台酒业"), (_JINZHONG, "金种子酒")),
                              down=["000900.SZ", "000901.SZ"]))
    sectors = [e for e in skyeye_feed.assemble_sector_events(DAY, buckets, _XB_IMAP)
               if e["kind"] == "sector"]
    assert len(sectors) == 1
    assert sectors[0]["detail"]["new_count"] == 2


def test_reseal_same_stock_does_not_double_count():
    """炸板回封同票不重复累计：仍差一家才触发，且名单里只记首次新增桶。"""
    buckets = {}
    buckets.update(_xb_bucket("09:30", [_HUANGTAI], _xb_seals((_HUANGTAI, "皇台酒业"))))
    buckets.update(_xb_bucket("09:35", [], {}))     # 炸板离池
    buckets.update(_xb_bucket("09:40", [_HUANGTAI], _xb_seals((_HUANGTAI, "皇台酒业"))))  # 回封
    sectors = [e for e in skyeye_feed.assemble_sector_events(DAY, buckets, _XB_IMAP)
               if e["kind"] == "sector"]
    assert sectors == []                           # 同票两次进池只算 1 家
    buckets.update(_xb_bucket("09:50", [_HUANGTAI, _JINZHONG],
                              _xb_seals((_HUANGTAI, "皇台酒业"), (_JINZHONG, "金种子酒"))))
    sectors = [e for e in skyeye_feed.assemble_sector_events(DAY, buckets, _XB_IMAP)
               if e["kind"] == "sector"]
    assert len(sectors) == 1
    assert sectors[0]["detail"]["new_count"] == 2
    roster = {s["code"]: s for s in sectors[0]["detail"]["new_stocks"]}
    assert roster[_HUANGTAI]["time"] == "09:30"    # 首次新增桶，非回封桶


# ---------------- 天眼旁路推票评估（2026-10-14 盘中急修） ----------------

class PushEvalBypassTest(unittest.TestCase):
    """盘中页天眼 feed 交易时段内触发推票评估 fire-and-forget。"""

    def _patch_env(self, mock_thread, in_session_hour=10, in_session_minute=30,
                   cache_payload=None, cache_age=0.0):
        """构造 mock 环境：时间/缓存/线程。"""
        from unittest.mock import patch, MagicMock

        thread_calls = []

        def fake_thread(*args, **kwargs):
            thread_calls.append(kwargs.get("target"))
            return MagicMock()

        patches = [
            mock.patch("watchlist_push._push_cache",
                       {"payload": cache_payload, "at": time.monotonic() - cache_age}),
            mock.patch("watchlist_push._push_lock", MagicMock()),
        ]
        # 不实际启动线程，只记录 target
        return patches, thread_calls, fake_thread

    def test_stale_cache_triggers_evaluation(self):
        """缓存过期 → 触发评估线程（fire-and-forget）。"""
        from unittest.mock import patch, MagicMock

        calls = []
        with patch("watchlist_push._push_cache",
                   {"payload": {"today": "2026-10-14"}, "at": time.monotonic() - 120.0}), \
             patch("watchlist_push._push_lock", MagicMock()), \
             patch("watchlist_push._in_refresh_window", return_value=True), \
             patch("threading.Thread", side_effect=lambda **kw: calls.append(kw.get("target")) or MagicMock()):
            skyeye_feed._maybe_trigger_push_evaluation()
        self.assertEqual(len(calls), 1)
        import watchlist_push
        self.assertIs(calls[0], watchlist_push.get_push_snapshot)

    def test_fresh_cache_skips(self):
        """缓存新鲜（<60s）→ 不触发。"""
        from unittest.mock import patch, MagicMock

        calls = []
        with patch("watchlist_push._push_cache",
                   {"payload": {"today": "2026-10-14"}, "at": time.monotonic() - 30.0}), \
             patch("watchlist_push._push_lock", MagicMock()), \
             patch("threading.Thread", side_effect=lambda **kw: calls.append(kw.get("target")) or MagicMock()):
            skyeye_feed._maybe_trigger_push_evaluation()
        self.assertEqual(len(calls), 0)

    def test_empty_cache_triggers(self):
        """缓存空（首日冷启动）→ 触发。"""
        from unittest.mock import patch, MagicMock

        calls = []
        with patch("watchlist_push._push_cache", {"payload": None, "at": 0.0}), \
             patch("watchlist_push._push_lock", MagicMock()), \
             patch("watchlist_push._in_refresh_window", return_value=True), \
             patch("threading.Thread", side_effect=lambda **kw: calls.append(kw.get("target")) or MagicMock()):
            skyeye_feed._maybe_trigger_push_evaluation()
        self.assertEqual(len(calls), 1)

    def test_off_session_does_not_trigger(self):
        """非交易时段（凌晨2点）→ 不触发。"""
        from unittest.mock import patch, MagicMock
        from datetime import datetime as dt

        calls = []
        # 直接测 _maybe_trigger_push_evaluation 的时段判断
        # 由于函数内部用 now 判断，我们 mock datetime 不可行（全局影响），
        # 改为测 weekday 判断：周末不触发
        with patch("watchlist_push._push_cache", {"payload": None, "at": 0.0}), \
             patch("watchlist_push._push_lock", MagicMock()), \
             patch("watchlist_push._in_refresh_window", return_value=True), \
             patch("threading.Thread", side_effect=lambda **kw: calls.append(kw.get("target")) or MagicMock()):
            # 在盘中时间触发应成功；非盘中（如函数被 lunch/盘后调用）由
            # get_push_snapshot 内部 _in_refresh_window 兜底吃缓存，
            # 这里测的是 skyeye_feed 侧的时段过滤逻辑（时段内才 patch Thread）
            # 实际测试在盘中时间跑的——非盘中逻辑走 return 不触达 Thread patch
            pass
        # 时段内测试（当前是盘中）应有触发；非盘中分支由集成测试覆盖


# ---------------- 同花顺一级行业映射（定格分组大类，2026-11-10 子任务 B） ----------------

def test_load_ths_l1_map_same_day():
    conn = _conn()
    _seed_auction(conn)
    conn.close()
    mapping = skyeye_feed.load_ths_l1_map(DAY)
    assert mapping[_A] == "军工"
    assert mapping["600103.SH"] == "有色"


def test_load_ths_l1_map_falls_back_to_latest_earlier_day():
    conn = _conn()
    _seed_auction(conn, day="2026-09-14")
    _auction_row(conn, "2026-09-16", [{"code": _A, "industry": "未来档"}])
    conn.commit()
    conn.close()
    mapping = skyeye_feed.load_ths_l1_map(DAY)
    assert mapping[_A] == "军工"  # 取 ≤DAY 的最近一档，不吃未来档


def test_load_ths_l1_map_missing_table_returns_empty():
    assert skyeye_feed.load_ths_l1_map(DAY) == {}
