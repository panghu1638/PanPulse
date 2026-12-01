# -*- coding: utf-8 -*-
"""2026-10-30 安全审查（GPGZT-run-1，选股跟踪板块）六项确认发现的修复回归。

C1 local_security/remote-write-gate/proxy-loopback-header-bypass（高危）
C2 screener_api lazy-eval GET 远程付费 fan-out
C3 screener_base.replace_today_picks 归档冻结单点拦截（+sector/offense 自守）
C4 screener_base.ensure_screener 删除复活（tombstone）+ delete 卫星表级联
C5 screener_api note 分类标记（旧规·/影子·/红线）写入口校验 + 影子前缀对齐
C6 pick_thesis 支撑价首评冻结快照 + 行级异常隔离

全部离线：DB 走 tmp_path，行情/日历函数打桩，无网络无配额。
"""
import sys
import types
import unittest.mock
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import db
import local_security
import main
import pick_thesis
import screener_api
import screener_base
from fastapi.testclient import TestClient
from local_security import PROXY_SECRET_HEADER

from local_security import LOCAL_WRITE_HEADER, LOCAL_WRITE_VALUE

WRITE_HEADERS = {LOCAL_WRITE_HEADER: LOCAL_WRITE_VALUE}
if local_security._PROXY_SECRET:
    WRITE_HEADERS[PROXY_SECRET_HEADER] = local_security._PROXY_SECRET


def _workbench_headers():
    return dict(WRITE_HEADERS)


@pytest.fixture()
def local_client(tmp_path, monkeypatch):
    """loopback TestClient（本机脚本形状：marker+代理密钥）。"""
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "reviews.db"))
    db.init_db()
    return TestClient(main.app, client=("127.0.0.1", 50000))


@pytest.fixture()
def remote_client(tmp_path, monkeypatch):
    """非回环 TestClient（远程只读设备直连 :8000）。"""
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "reviews.db"))
    db.init_db()
    return TestClient(main.app, client=("192.168.1.23", 50000))


# ---------------- C1：代理密钥门禁（集成层；单元矩阵见 test_remote_readonly） ----------------

def test_c1_loopback_marker_without_secret_rejected(local_client):
    """审计实锤的攻击形状：loopback + 公开 marker、无密钥（代理剥离层失效时的
    兜底）→ 403，不再冒充本机脚本拿写权限。"""
    headers = {LOCAL_WRITE_HEADER: LOCAL_WRITE_VALUE}  # 不带密钥
    r = local_client.post("/api/screeners", json={"name": "c1"}, headers=headers)
    assert r.status_code == 403
    assert "远程访问只读" in r.json()["detail"]


def test_c1_loopback_marker_with_secret_accepted(local_client):
    r = local_client.post("/api/screeners", json={"name": "c1"}, headers=_workbench_headers())
    assert r.status_code == 200
    assert r.json()["name"] == "c1"


def test_c1_local_browser_origin_still_works(local_client):
    """本机浏览器路径不受密钥改造影响。"""
    r = local_client.post(
        "/api/screeners", json={"name": "c1-origin"},
        headers={"Origin": "http://localhost:3000"})
    assert r.status_code == 200


# ---------------- C2：GET 懒评估只对本机工作台触发 ----------------

def _seed_screener(conn, sid=1, name="审计器", hold_days=2):
    conn.execute(
        "INSERT INTO screeners (id, name, hold_days, benchmark, sort_order) "
        "VALUES (?,?,?,?,0)", (sid, name, hold_days, "000300.SH"))
    conn.commit()


def test_c2_remote_get_does_not_lazy_evaluate(remote_client, monkeypatch):
    calls = {"ensure": 0, "bench": 0, "thesis": 0}
    conn = db.get_conn()
    _seed_screener(conn)
    conn.close()
    monkeypatch.setattr(screener_api, "_latest_trade_date_iso", lambda: "2026-10-29")
    monkeypatch.setattr(
        screener_api, "_benchmark_by_date",
        lambda *a, **k: calls.__setitem__("bench", calls["bench"] + 1) or {})
    monkeypatch.setattr(
        screener_api, "_ensure_in_progress_evaluated",
        lambda *a, **k: calls.__setitem__("ensure", calls["ensure"] + 1))
    monkeypatch.setattr(
        pick_thesis, "refresh_thesis_statuses",
        lambda *a, **k: calls.__setitem__("thesis", calls["thesis"] + 1))

    r = remote_client.get("/api/screeners/1/picks")
    assert r.status_code == 200
    assert r.json() == []
    assert calls == {"ensure": 0, "bench": 0, "thesis": 0}

    r = remote_client.get("/api/screeners/1/stats")
    assert r.status_code == 200
    r = remote_client.get("/api/screeners/attribution")
    assert r.status_code == 200
    assert calls == {"ensure": 0, "bench": 0, "thesis": 0}


def test_c2_local_workbench_get_still_lazy_evaluates(local_client, monkeypatch):
    calls = {"ensure": 0}
    conn = db.get_conn()
    _seed_screener(conn)
    conn.close()
    monkeypatch.setattr(screener_api, "_latest_trade_date_iso", lambda: "2026-10-29")
    monkeypatch.setattr(screener_api, "_benchmark_by_date", lambda *a, **k: {})
    monkeypatch.setattr(
        screener_api, "_ensure_in_progress_evaluated",
        lambda *a, **k: calls.__setitem__("ensure", calls["ensure"] + 1))

    r = local_client.get("/api/screeners/1/picks", headers=_workbench_headers())
    assert r.status_code == 200
    assert calls["ensure"] == 1


def test_c2_marker_alone_does_not_lazy_evaluate(local_client, monkeypatch):
    """挑刺修复：公开 marker 单独不放行懒评估（门控自持，不依赖代理剥离层）。"""
    calls = {"ensure": 0}
    conn = db.get_conn()
    _seed_screener(conn)
    conn.close()
    monkeypatch.setattr(screener_api, "_latest_trade_date_iso", lambda: "2026-10-29")
    monkeypatch.setattr(screener_api, "_benchmark_by_date", lambda *a, **k: {})
    monkeypatch.setattr(
        screener_api, "_ensure_in_progress_evaluated",
        lambda *a, **k: calls.__setitem__("ensure", calls["ensure"] + 1))

    r = local_client.get("/api/screeners/1/picks",
                         headers={LOCAL_WRITE_HEADER: LOCAL_WRITE_VALUE})  # 仅 marker
    assert r.status_code == 200
    assert calls["ensure"] == 0
    # marker+密钥（本机脚本真实凭据对）才触发
    r = local_client.get("/api/screeners/1/picks", headers=_workbench_headers())
    assert r.status_code == 200
    assert calls["ensure"] == 1


def test_c2_forged_local_origin_does_not_lazy_evaluate(local_client, monkeypatch):
    """挑刺二轮回归：伪造白名单 Origin 的 GET 不触发懒评估（Origin 可被
    非浏览器客户端伪造且代理原样保留，不能作为本机证明）。"""
    calls = {"ensure": 0}
    conn = db.get_conn()
    _seed_screener(conn)
    conn.close()
    monkeypatch.setattr(screener_api, "_latest_trade_date_iso", lambda: "2026-10-29")
    monkeypatch.setattr(screener_api, "_benchmark_by_date", lambda *a, **k: {})
    monkeypatch.setattr(
        screener_api, "_ensure_in_progress_evaluated",
        lambda *a, **k: calls.__setitem__("ensure", calls["ensure"] + 1))

    r = local_client.get("/api/screeners/1/picks",
                         headers={"Origin": "http://localhost:3000"})
    assert r.status_code == 200
    assert calls["ensure"] == 0
    # marker+伪造 Origin 也不行
    r = local_client.get("/api/screeners/1/picks",
                         headers={"Origin": "http://localhost:3000",
                                  LOCAL_WRITE_HEADER: LOCAL_WRITE_VALUE})
    assert r.status_code == 200
    assert calls["ensure"] == 0


def test_c2_attribution_fanout_gated_per_screener(remote_client, monkeypatch):
    """跨器归因是放大最狠的入口：远程 GET 循环全部器也不得触发评估。"""
    calls = {"ensure": 0}
    conn = db.get_conn()
    _seed_screener(conn, sid=1, name="器一")
    _seed_screener(conn, sid=2, name="器二")
    conn.close()
    monkeypatch.setattr(screener_api, "_latest_trade_date_iso", lambda: "2026-10-29")
    monkeypatch.setattr(screener_api, "_benchmark_by_date", lambda *a, **k: {})
    monkeypatch.setattr(
        screener_api, "_ensure_in_progress_evaluated",
        lambda *a, **k: calls.__setitem__("ensure", calls["ensure"] + 1))

    r = remote_client.get("/api/screeners/attribution")
    assert r.status_code == 200
    assert len(r.json()) == 2
    assert calls["ensure"] == 0


# ---------------- C3：归档冻结单点拦截 ----------------

def _c3_env(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "c3.db"))
    db.init_db()
    monkeypatch.setattr(screener_base.tc, "_is_open_trade_day", lambda d: True)
    monkeypatch.setattr(screener_base, "_pattern_tags_map", lambda picks, td: {})
    conn = db.get_conn()
    conn.execute(
        "INSERT INTO screeners (id, name, hold_days, benchmark, sort_order) "
        "VALUES (5,'归档冻结器',2,'000300.SH',0)")
    conn.commit()
    return conn


def test_c3_replace_today_picks_skips_archived(tmp_path, monkeypatch):
    conn = _c3_env(monkeypatch, tmp_path)
    # 归档 + 已有手工备注（归档器的票面上用户唯一能写的东西）
    conn.execute("UPDATE screeners SET archived=1 WHERE id=5")
    conn.execute(
        "INSERT INTO screener_picks (screener_id, pick_date, symbol, note) "
        "VALUES (5,'2026-10-29','600100','手工备注·不可丢失')")
    conn.commit()

    with unittest.mock.patch(
            "screener_base.record_gate_block", wraps=screener_base.record_gate_block) as spy:
        screener_base.replace_today_picks(
            5, "2026-10-29",
            [{"symbol": "600100", "note": "扫描票"}],
            lambda p: ("600100", "名", 10.0, "2026-10-29", "扫描票"), conn)
        assert spy.call_count == 1  # skip-and-log：留痕一条 gate block，不抛错
    row = conn.execute(
        "SELECT note FROM screener_picks WHERE screener_id=5 AND pick_date='2026-10-29'"
    ).fetchone()
    assert row["note"] == "手工备注·不可丢失"  # DELETE+重插被单点拦截，备注幸存
    conn.close()


def test_c3_sector_defend_tag_skips_archived(tmp_path, monkeypatch):
    """sector 直写器自守：archived=1 连防·标注也不写。"""
    import sector_screener as ss

    conn = _c3_env(monkeypatch, tmp_path)
    conn.execute(
        "INSERT INTO screener_picks (screener_id, pick_date, symbol, note) "
        "VALUES (2,'2026-10-29','600100','待标票')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(ss, "_ensure_sector_screener", lambda: 2)
    monkeypatch.setattr("tushare_client.resolve_trade_date", lambda *a, **k: "20261029")
    monkeypatch.setattr(ss, "_signal_day_posture", lambda td: "defend")
    # screeners.id=2 不存在 → 未归档 → 正常标注
    res = ss.tag_defend_day_picks("20261029")
    assert res["tagged"] == 1

    conn = db.get_conn()
    conn.execute(
        "INSERT OR REPLACE INTO screeners (id, name, archived) VALUES (2,'板块·右侧异动',1)")
    conn.commit()
    conn.close()
    res = ss.tag_defend_day_picks("20261029")
    assert res["tagged"] == 0
    assert "归档" in res["skipped_reason"]


# ---------------- C4：删除墓碑 + 卫星表级联 ----------------

def test_c4_delete_then_resurrection_blocked_and_create_revives(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "c4.db"))
    db.init_db()
    conn = db.get_conn()
    conn.execute(
        "INSERT INTO screeners (id, name, hold_days, benchmark, sort_order) "
        "VALUES (9,'复活测试器',2,'000300.SH',0)")
    conn.execute(
        "INSERT INTO screener_picks (screener_id, pick_date, symbol) "
        "VALUES (9,'2026-10-29','600100')")
    conn.commit()
    conn.close()
    # gate block 用独立连接落库（卫星表存在性由 record_gate_block 自建）
    screener_base.record_gate_block(9, "2026-10-29", "测试留痕")
    conn = db.get_conn()

    client = TestClient(main.app, client=("127.0.0.1", 50000))
    r = client.delete("/api/screeners/9", headers=_workbench_headers())
    assert r.status_code == 200

    # 卫星表死 id 行已级联清理
    assert conn.execute(
        "SELECT COUNT(*) c FROM scan_gate_blocks WHERE screener_id=9").fetchone()["c"] == 0
    # 墓碑在册：夜间链 ensure_screener 拒绝复活
    assert screener_base.screener_tombstoned("复活测试器")
    with pytest.raises(screener_base.ScanDataUnavailable):
        screener_base.ensure_screener(
            "复活测试器", "d", hold_days=2, benchmark="000300.SH", sort_order=0)

    # 显式复活 = 同名 POST 重建（清碑）
    r = client.post("/api/screeners", json={"name": "复活测试器"}, headers=_workbench_headers())
    assert r.status_code == 200
    assert not screener_base.screener_tombstoned("复活测试器")
    sid = screener_base.ensure_screener(
        "复活测试器", "d2", hold_days=2, benchmark="000300.SH", sort_order=0)
    assert sid == r.json()["id"]
    conn.close()


# ---------------- C5：note 分类标记写入口校验 ----------------

def _c5_client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "c5.db"))
    db.init_db()
    conn = db.get_conn()
    conn.execute(
        "INSERT INTO screeners (id, name, hold_days, benchmark, sort_order) "
        "VALUES (1,'普通器',2,'000300.SH',0)")
    # ALWAYS_SHADOW 集合内的 id：手录票应自动补影子前缀（扫描票同轨）
    conn.execute(
        "INSERT INTO screeners (id, name, hold_days, benchmark, sort_order) "
        "VALUES (20,'影子器',2,'000300.SH',0)")
    conn.commit()
    conn.close()
    monkeypatch.setattr(screener_api, "_latest_trade_date_iso", lambda: "2026-10-29")
    monkeypatch.setattr(screener_api, "_benchmark_by_date", lambda *a, **k: {})
    monkeypatch.setattr(screener_api, "_ensure_in_progress_evaluated", lambda *a, **k: None)
    monkeypatch.setattr(screener_api, "_annotate_redline", lambda d: None)
    monkeypatch.setattr(screener_api.tc, "resolve_trade_date", lambda d, **k: str(d))
    monkeypatch.setattr(screener_api.tc, "get_stock_name", lambda s: "测试股")
    monkeypatch.setattr(screener_api, "resolve_pick_entry", lambda s, d: (10.0, d))
    return TestClient(main.app, client=("127.0.0.1", 50000))


def test_c5_forged_prefixes_rejected(tmp_path, monkeypatch):
    client = _c5_client(tmp_path, monkeypatch)
    for bad in ("影子·重要样本", "旧规·旧数据"):
        r = client.post(
            "/api/screeners/1/picks",
            json={"pick_date": "2026-10-29", "symbols": ["600100"], "note": bad},
            headers=_workbench_headers())
        assert r.status_code == 400, bad
        assert "分轨标记" in r.json()["detail"]


def test_c5_redline_keyword_rejected(tmp_path, monkeypatch):
    client = _c5_client(tmp_path, monkeypatch)
    r = client.post(
        "/api/screeners/1/picks",
        json={"pick_date": "2026-10-29", "symbols": ["600100"], "note": "手录票·红线"},
        headers=_workbench_headers())
    assert r.status_code == 400
    assert "红线" in r.json()["detail"]


def test_c5_shadow_parity_on_manual_add(tmp_path, monkeypatch):
    """ALWAYS_SHADOW 器手录票自动补影子前缀（与扫描票同轨，不再混入主样本）。"""
    client = _c5_client(tmp_path, monkeypatch)
    r = client.post(
        "/api/screeners/20/picks",
        json={"pick_date": "2026-10-29", "symbols": ["600100"], "note": "手录·审计"},
        headers=_workbench_headers())
    assert r.status_code == 200
    assert r.json()[0]["note"] == "影子·手录·审计"
    # 普通器不补前缀
    r = client.post(
        "/api/screeners/1/picks",
        json={"pick_date": "2026-10-29", "symbols": ["600100"], "note": "手录·审计"},
        headers=_workbench_headers())
    assert r.status_code == 200
    assert r.json()[0]["note"] == "手录·审计"


def test_c5_upsert_cannot_strip_scanner_prefix(tmp_path, monkeypatch):
    """挑刺四轮回归：POST 重录既有票，非空普通 note 覆盖旧行=剥标记 → 拒；
    空 note 走 CASE 保留旧 note。"""
    client = _c5_client(tmp_path, monkeypatch)
    conn = db.get_conn()
    conn.execute(
        "INSERT INTO screener_picks (screener_id, pick_date, symbol, note) "
        "VALUES (1,'2026-10-28','600300','影子·控制组')")
    conn.commit()
    conn.close()

    # 非空普通 note 覆盖 → 拒
    r = client.post(
        "/api/screeners/1/picks",
        json={"pick_date": "2026-10-28", "symbols": ["600300"], "note": "手录覆盖"},
        headers=_workbench_headers())
    assert r.status_code == 400
    # 空 note → upsert CASE 保留旧行标记
    r = client.post(
        "/api/screeners/1/picks",
        json={"pick_date": "2026-10-28", "symbols": ["600300"], "note": ""},
        headers=_workbench_headers())
    assert r.status_code == 200
    assert r.json()[0]["note"] == "影子·控制组"
    # 同前缀覆盖 → 允许
    r = client.post(
        "/api/screeners/1/picks",
        json={"pick_date": "2026-10-28", "symbols": ["600300"], "note": "影子·控制组·补"},
        headers=_workbench_headers())
    assert r.status_code == 200
    assert r.json()[0]["note"] == "影子·控制组·补"


def test_c5_patch_cannot_strip_scanner_prefix(tmp_path, monkeypatch):
    client = _c5_client(tmp_path, monkeypatch)
    conn = db.get_conn()
    conn.execute(
        "INSERT INTO screener_picks (screener_id, pick_date, symbol, note) "
        "VALUES (1,'2026-10-28','600200','影子·控制组(负)')")
    conn.commit()
    pick_id = int(conn.execute(
        "SELECT id FROM screener_picks WHERE symbol='600200'").fetchone()["id"])
    conn.close()

    # 剥除前缀 → 拒（防剔除样本回灌统计）
    r = client.patch(
        f"/api/screeners/picks/{pick_id}", json={"note": "控制组"},
        headers=_workbench_headers())
    assert r.status_code == 400
    # 保留前缀的编辑 → 允许
    r = client.patch(
        f"/api/screeners/picks/{pick_id}", json={"note": "影子·控制组(负)·备注"},
        headers=_workbench_headers())
    assert r.status_code == 200
    # note=null 显式传参 → 拒（挑刺修复：UPDATE note=NULL 会剥标记绕过 sanitize）
    r = client.patch(
        f"/api/screeners/picks/{pick_id}", json={"note": None},
        headers=_workbench_headers())
    assert r.status_code == 400
    # 换轨（影子·→旧规·）→ 拒（挑刺二轮：同集合不同前缀=改判）
    r = client.patch(
        f"/api/screeners/picks/{pick_id}", json={"note": "旧规·控制组(负)·备注"},
        headers=_workbench_headers())
    assert r.status_code == 400


# ---------------- C6：支撑价首评冻结 + 行级异常隔离 ----------------

def _c6_env(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "c6.db"))
    db.init_db()
    monkeypatch.setattr(pick_thesis, "_basis_drifted", lambda s, d: False)
    conn = db.get_conn()
    conn.execute(
        "INSERT INTO screeners (id, name, hold_days, benchmark, sort_order) "
        "VALUES (13,'企稳·支撑低吸',2,'000300.SH',0)")
    conn.execute(
        "INSERT INTO screener_picks (screener_id, pick_date, symbol, note, entry_close, day_returns) "
        "VALUES (13,'2026-10-20','000999','支撑10.50(收盘破位即弃) 距支撑+5%',11.0,'[-4.6]')")
    conn.commit()
    return conn


def test_c6_threshold_frozen_against_note_edit(tmp_path, monkeypatch):
    """note 里的支撑价改动不再翻转已记录判决（首评快照，杜绝跌了再改解释）。"""
    conn = _c6_env(tmp_path, monkeypatch)

    assert pick_thesis.refresh_thesis_statuses(13, conn) == 1
    first = pick_thesis.get_thesis_map(13, conn)["000999@2026-10-20"]
    assert first["status"] == "条件失效"  # day-1 收盘 10.494 < 10.50

    # 改 note 支撑价（C5 不拦普通文本），判决不得翻转
    conn.execute(
        "UPDATE screener_picks SET note='支撑10.40(收盘破位即弃) 距支撑+5%' "
        "WHERE symbol='000999'")
    conn.commit()
    assert pick_thesis.refresh_thesis_statuses(13, conn) == 1
    again = pick_thesis.get_thesis_map(13, conn)["000999@2026-10-20"]
    assert again["status"] == "条件失效"  # 冻结快照 10.50 仍然生效
    assert "10.50" in again["detail"]

    frozen = conn.execute(
        "SELECT frozen_support FROM pick_thesis_status WHERE symbol='000999'"
    ).fetchone()["frozen_support"]
    assert frozen == pytest.approx(10.50)
    conn.close()


def test_c6_malformed_note_isolated_per_row(tmp_path, monkeypatch):
    """单票坏 note（支撑9.9.9）只跳过该票，不再中止整器刷新。"""
    conn = _c6_env(tmp_path, monkeypatch)
    conn.execute(
        "INSERT INTO screener_picks (screener_id, pick_date, symbol, note, entry_close, day_returns) "
        "VALUES (13,'2026-10-20','000888','支撑9.9.9(坏数据)',11.0,'[-1.0]')")
    conn.commit()

    updated = pick_thesis.refresh_thesis_statuses(13, conn)
    assert updated == 1  # 好票照常结算；坏票跳过不炸整器
    assert pick_thesis.get_thesis_map(13, conn)["000999@2026-10-20"]["status"] == "条件失效"
    conn.close()


def test_c6_legacy_null_snapshot_backfilled_on_conflict(tmp_path, monkeypatch):
    """挑刺修复：升级前的老状态行（frozen_support=NULL）首刷新即落快照，
    之后改 note 不再改判。"""
    conn = _c6_env(tmp_path, monkeypatch)
    # 模拟升级前老行：状态已存在但无快照列值
    conn.execute(
        """CREATE TABLE IF NOT EXISTS pick_thesis_status (
            screener_id INTEGER NOT NULL, pick_date TEXT NOT NULL, symbol TEXT NOT NULL,
            status TEXT DEFAULT '', detail TEXT DEFAULT '', updated_at TEXT DEFAULT '',
            frozen_support REAL, PRIMARY KEY (screener_id, pick_date, symbol))""")
    conn.execute(
        "INSERT INTO pick_thesis_status(screener_id, pick_date, symbol, status) "
        "VALUES (13,'2026-10-20','000999','待验证')")
    conn.commit()

    assert pick_thesis.refresh_thesis_statuses(13, conn) == 1
    frozen = conn.execute(
        "SELECT frozen_support FROM pick_thesis_status WHERE symbol='000999'"
    ).fetchone()["frozen_support"]
    assert frozen == pytest.approx(10.50)  # NULL 快照已回填

    conn.execute(
        "UPDATE screener_picks SET note='支撑10.40(收盘破位即弃)' WHERE symbol='000999'")
    conn.commit()
    pick_thesis.refresh_thesis_statuses(13, conn)
    assert pick_thesis.get_thesis_map(13, conn)["000999@2026-10-20"]["status"] == "条件失效"
    conn.close()


def test_c4_rename_into_tombstoned_name_rejected(tmp_path, monkeypatch):
    """挑刺四轮回归：改名占用墓碑名 → 400（防改名清碑后改走、墓碑丢失复活）。"""
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "c4b.db"))
    db.init_db()
    conn = db.get_conn()
    conn.execute(
        "INSERT INTO screeners (id, name, hold_days, benchmark, sort_order) "
        "VALUES (7,'活器A',2,'000300.SH',0)")
    conn.commit()
    screener_base.write_screener_tombstone("被删器B", conn)
    conn.commit()
    conn.close()

    client = TestClient(main.app, client=("127.0.0.1", 50000))
    r = client.patch("/api/screeners/7", json={"name": "被删器B"},
                     headers=_workbench_headers())
    assert r.status_code == 400
    assert "墓碑" in r.json()["detail"]
    # 墓碑仍在（未被改名清掉）
    assert screener_base.screener_tombstoned("被删器B")


def test_c4_ensure_checks_tombstone_inside_write_transaction(tmp_path, monkeypatch):
    """DS 2026-11-02 挑刺回归：ensure 的墓碑检查必须已在写事务内（BEGIN
    IMMEDIATE 持写锁）。默认隔离级下裸 SELECT 不开事务——若无此锁，并发
    DELETE 可在「查无碑 → INSERT」之间落碑提交，ensure 仍 INSERT 复活。"""
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "c4c.db"))
    db.init_db()
    seen = {}
    real_check = screener_base.screener_tombstoned

    def spy(name, conn=None):
        seen["in_tx_at_check"] = bool(conn.in_transaction) if conn is not None else None
        return real_check(name, conn)

    monkeypatch.setattr(screener_base, "screener_tombstoned", spy)
    sid = screener_base.ensure_screener(
        "事务内查碑器", "d", hold_days=2, benchmark="000300.SH", sort_order=0)
    assert sid >= 1
    assert seen["in_tx_at_check"] is True
    # 器已真实落库
    conn = db.get_conn()
    assert conn.execute(
        "SELECT 1 FROM screeners WHERE name='事务内查碑器'").fetchone() is not None
    conn.close()
