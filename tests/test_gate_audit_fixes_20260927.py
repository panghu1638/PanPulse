# -*- coding: utf-8 -*-
"""门控落地三件套测试（2026-09-27 门控有效性审查 P1/P2）：
①门拦留痕 scan_gate_blocks（record_gate_block + 两条链记账点接线）
②#2 板块·右侧异动 defend 日 note 前缀「防·」分轨（判词链后置标注，不拦出票）
③#12 共振·主线进攻 desc 高潮档观察标记
"""
import asyncio
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import screener_base
from screener_base import record_gate_block


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_block_table(conn):
    record_gate_block(99, "1999-01-01", "init", conn)
    conn.execute("DELETE FROM scan_gate_blocks")
    return conn


# ---------- ① 门拦留痕 ----------

def test_record_gate_block_creates_row():
    conn = _ensure_block_table(_conn())
    record_gate_block(22, "2026-09-28", "情绪门控拦截：涨停35家<40且最高3板<4，冰点/退潮不出票", conn)
    rows = conn.execute(
        "SELECT screener_id, pick_date, blocked_reason FROM scan_gate_blocks"
    ).fetchall()
    assert len(rows) == 1
    assert rows[0]["screener_id"] == 22
    assert rows[0]["pick_date"] == "2026-09-28"
    assert "情绪门控拦截" in rows[0]["blocked_reason"]


def test_record_gate_block_idempotent_same_day():
    """同器同日重复拦截只留一行（链式重试不炸行）——同 scan_batches PK 语义。"""
    conn = _ensure_block_table(_conn())
    for _ in range(3):
        record_gate_block(19, "2026-09-28", "情绪门控拦截：x", conn)
    n = conn.execute("SELECT COUNT(*) c FROM scan_gate_blocks").fetchone()["c"]
    assert n == 1


def test_record_gate_block_swallows_db_errors():
    """留痕失败绝不阻塞调度记账（同 _record_scan_batch 容错语义）。"""
    class Boom:
        def execute(self, *a, **k):
            raise sqlite3.OperationalError("boom")

    record_gate_block(1, "2026-09-28", "r", Boom())  # 不抛错即通过


def test_record_gate_block_skips_empty_reason_or_sid():
    conn = _ensure_block_table(_conn())
    record_gate_block(None, "2026-09-28", "r", conn)
    record_gate_block(22, "", "r", conn)
    record_gate_block(22, "2026-09-28", "", conn)  # 空 reason 跳过
    n = conn.execute("SELECT COUNT(*) c FROM scan_gate_blocks").fetchone()["c"]
    assert n == 0


def test_signal_chain_wrapper_records_gate_block(monkeypatch):
    """signal_screener 记账包装：结果带 skipped_reason+screener_id 才写门档案。"""
    import signal_screener

    calls = []
    monkeypatch.setattr(signal_screener, "record_gate_block",
                        lambda sid, td, reason, conn=None: calls.append((sid, td, reason)))

    asyncio.run(signal_screener._record_gate_block_from_result(
        {"date": "2026-09-28", "screener_id": 22, "added": 0,
         "skipped_reason": "情绪门控拦截：x"}, "2026-09-28"))
    assert calls == [(22, "2026-09-28", "情绪门控拦截：x")]

    # 无 skipped_reason 的正常结果不写
    calls.clear()
    asyncio.run(signal_screener._record_gate_block_from_result(
        {"date": "2026-09-28", "screener_id": 22, "added": 5}, "2026-09-28"))
    assert calls == []


def test_decision_chain_wrapper_records_gate_block(monkeypatch):
    """decision_engine 记账包装：同款语义（同步版）。"""
    import decision_engine

    calls = []
    monkeypatch.setattr(decision_engine, "_GATE_BLOCK_RECORDER",
                        lambda sid, td, reason: calls.append((sid, td, reason)))

    decision_engine._record_gate_block_from_result(
        {"date": "2026-09-28", "screener_id": 12, "added": 0,
         "skipped_reason": "情绪门控拦截：y"}, "2026-09-28")
    assert calls == [(12, "2026-09-28", "情绪门控拦截：y")]

    calls.clear()
    decision_engine._record_gate_block_from_result(
        {"date": "2026-09-28", "screener_id": 12, "added": 3}, "2026-09-28")
    assert calls == []


# ---------- ② #2 板块异动 defend 分轨 ----------

def test_posture_note_prefix_pure():
    """defend→「防·」，trial/attack/缺档→空（分轨纪律：只标不拦）。"""
    from sector_screener import _posture_note_prefix

    assert _posture_note_prefix("defend") == "防·"
    assert _posture_note_prefix("") == ""
    assert _posture_note_prefix("trial") == ""
    assert _posture_note_prefix("attack") == ""


def test_tag_defend_day_picks_prefixes_and_is_idempotent(monkeypatch, tmp_path):
    """判词链后置标注：defend 日给 #2 当日票补「防·」前缀，重跑不双写。"""
    import sector_screener as ss
    import db as db_mod

    # 真实临时库（get_conn 指向 tmp 文件，closing 语义与生产一致）
    db_file = tmp_path / "t.db"
    real_get_conn = db_mod.get_conn

    def fake_get_conn():
        conn = sqlite3.connect(db_file)
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr(ss, "get_conn", fake_get_conn)
    conn = fake_get_conn()
    conn.execute("""CREATE TABLE screener_picks (
        id INTEGER PRIMARY KEY, screener_id INTEGER, pick_date TEXT,
        note TEXT DEFAULT '')""")
    conn.executemany(
        "INSERT INTO screener_picks(screener_id, pick_date, note) VALUES (2,'2026-09-28',?)",
        [("房地产 涨停4 涨幅+5.0%",), ("防·已标票",)],
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(ss, "_ensure_sector_screener", lambda: 2)
    monkeypatch.setattr(
        "tushare_client.resolve_trade_date", lambda *a, **k: "20260928")
    monkeypatch.setattr(ss, "_signal_day_posture", lambda td: "defend")

    res = ss.tag_defend_day_picks("20260928")
    assert res["date"] == "2026-09-28" and res["posture"] == "defend"
    assert res["tagged"] == 1  # 「防·已标票」不双写

    conn = fake_get_conn()
    notes = [r["note"] for r in conn.execute(
        "SELECT note FROM screener_picks WHERE screener_id=2 AND pick_date='2026-09-28'")]
    conn.close()
    assert notes[0].startswith("防·") and notes[0].count("防·") == 1
    assert notes[1] == "防·已标票"  # 已标票原样不动

    # 幂等：重跑不再叠加前缀
    ss.tag_defend_day_picks("20260928")
    conn = fake_get_conn()
    notes2 = [r["note"] for r in conn.execute(
        "SELECT note FROM screener_picks WHERE screener_id=2 AND pick_date='2026-09-28'")]
    conn.close()
    assert notes2 == notes


def test_tag_defend_day_skips_when_posture_not_defend(monkeypatch, tmp_path):
    import sector_screener as ss

    db_file = tmp_path / "t2.db"

    def fake_get_conn():
        conn = sqlite3.connect(db_file)
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr(ss, "get_conn", fake_get_conn)
    conn = fake_get_conn()
    conn.execute("""CREATE TABLE screener_picks (
        id INTEGER PRIMARY KEY, screener_id INTEGER, pick_date TEXT,
        note TEXT DEFAULT '')""")
    conn.execute("INSERT INTO screener_picks(screener_id, pick_date, note) VALUES (2,'2026-09-28','x')")
    conn.commit()
    conn.close()

    monkeypatch.setattr(ss, "_ensure_sector_screener", lambda: 2)
    monkeypatch.setattr(
        "tushare_client.resolve_trade_date", lambda *a, **k: "20260928")
    monkeypatch.setattr(ss, "_signal_day_posture", lambda td: "trial")

    res = ss.tag_defend_day_picks("20260928")
    assert res["tagged"] == 0
    conn = fake_get_conn()
    note = conn.execute("SELECT note FROM screener_picks").fetchone()["note"]
    conn.close()
    assert note == "x"


def test_tag_defend_day_raises_when_verdict_missing(monkeypatch):
    import sector_screener as ss

    monkeypatch.setattr(ss, "_ensure_sector_screener", lambda: 2)
    monkeypatch.setattr(
        "tushare_client.resolve_trade_date", lambda *a, **k: "20260928")
    monkeypatch.setattr(ss, "_signal_day_posture", lambda td: "")

    import pytest
    from screener_base import ScanDataUnavailable
    with pytest.raises(ScanDataUnavailable):
        ss.tag_defend_day_picks("20260928")


# ---------- ③ #12 desc 观察标记 ----------

def test_offense_desc_mentions_high_width_watch():
    from offense_screener import OFFENSE_SCREENER_DESC

    assert "高潮档" in OFFENSE_SCREENER_DESC
    assert "-5.77" in OFFENSE_SCREENER_DESC
