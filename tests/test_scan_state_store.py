# -*- coding: utf-8 -*-
"""F7 调度链状态持久化：save/load/seed 往返 + 内存优先级。"""
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import scan_state_store


def _wire_db(monkeypatch, tmp_path):
    db = tmp_path / "state.db"

    def fake_get_conn():
        conn = sqlite3.connect(db)
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr(scan_state_store, "get_conn", fake_get_conn)


def test_save_load_roundtrip(monkeypatch, tmp_path):
    _wire_db(monkeypatch, tmp_path)
    snapshot = {
        "updated_at": "2026-09-02T21:10:00+08:00", "today": "2026-09-02",
        "state": "done", "probe_date": "2026-09-02", "reason": "ok",
        "last_runs": {"sector": "2026-09-02"},
    }
    scan_state_store.save_chain_state("signal_chain", snapshot)
    loaded = scan_state_store.load_chain_state("signal_chain")
    assert loaded == snapshot


def test_seed_uses_persisted_only_when_memory_empty(monkeypatch, tmp_path):
    _wire_db(monkeypatch, tmp_path)
    scan_state_store.save_chain_state("decision_chain", {
        "updated_at": "2026-09-01T21:00:00+08:00", "today": "2026-09-01",
        "state": "done", "last_runs": {"offense": "2026-09-01"},
    })
    fresh = {"updated_at": "", "today": "", "state": "starting", "last_runs": {}}
    seeded = scan_state_store.seed_chain_state(fresh, "decision_chain")
    assert seeded["state"] == "done"
    assert seeded["last_runs"] == {"offense": "2026-09-01"}

    # 内存一旦有本进程记录，永远以内存为准
    memory = {"updated_at": "2026-09-02T15:30:00+08:00", "state": "before_window",
              "last_runs": {}}
    assert scan_state_store.seed_chain_state(memory, "decision_chain") is not seeded
    assert scan_state_store.seed_chain_state(memory, "decision_chain")["state"] == "before_window"


def test_load_missing_chain_returns_none(monkeypatch, tmp_path):
    _wire_db(monkeypatch, tmp_path)
    assert scan_state_store.load_chain_state("nope") is None


def test_save_failure_is_swallowed(monkeypatch, tmp_path):
    # 持久化失败不能打断调度链：save 只记日志不抛
    def boom():
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(scan_state_store, "get_conn", boom)
    scan_state_store.save_chain_state("signal_chain", {"updated_at": "x"})
