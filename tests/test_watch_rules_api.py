# -*- coding: utf-8 -*-
"""盯单规则 API 测试（2026-10-02 规则化 v1 · 绿阶段）。

仿 test_api_smoke 的 TestClient+临时库范式：db.DB_PATH → tmp、peer 指定回环
（remote_readonly_guard 按 socket 判本机/远程，TestClient 默认 peer 会被当
远程设备整体只读）。规则 CRUD 不触行情源，全程零真实网络请求。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import db
import main
import watch_rules
from fastapi.testclient import TestClient

WRITE_HEADERS = {"X-Stock-Review-Client": "decision-workbench"}
# 2026-10-30 审查 C1：无浏览器头的本机脚本写请求须持代理密钥（conftest 注入 env）
from local_security import PROXY_SECRET_HEADER, _PROXY_SECRET
if _PROXY_SECRET:
    WRITE_HEADERS[PROXY_SECRET_HEADER] = _PROXY_SECRET

# 手工止损线规则（契约 1 五要素齐活的最小载荷）
VALID_PRICE_LINE = {
    "code": "600519",
    "kind": "price_line",
    "name": "破止损1240",
    "severity": "urgent",
    "direction": "down",
    "metric": "price",
    "op": "<=",
    "value": 1240.0,
    "noise_mode": "rearm",
    "cooldown_s": 300,
    "sensitivity": 0.0,
}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """独立临时数据库 + 不触发 lifespan（避免启动后台快照调度器）。"""
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "reviews.db"))
    db.init_db()
    return TestClient(main.app, client=("127.0.0.1", 50000))


@pytest.fixture()
def remote_client(tmp_path, monkeypatch):
    """模拟局域网远程设备（非回环 socket）直连 :8000：整体只读。"""
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "reviews.db"))
    db.init_db()
    return TestClient(main.app, client=("192.168.1.23", 50000))


def _seed_review_sync_rule():
    """直插一条复盘同步规则（绕过 API——它没有创建入口，只由 sync 生成）。"""
    conn = db.get_conn()
    try:
        watch_rules.ensure_tables(conn)
        conn.execute(
            "INSERT INTO watch_rules (id, code, kind, name, severity, direction, "
            "metric, op, value, noise_mode, cooldown_s, sensitivity, enabled, "
            "origin, review_date, created_at, updated_at) VALUES "
            "('auto:stop:600519', '600519', 'price_line', '破止损1240', 'urgent', "
            "'down', 'price', '<=', 1240.0, 'rearm', 300, 0, 1, 'review_sync', "
            "'2026-10-01', '2026-10-02T09:00:00+08:00', '2026-10-02T09:00:00+08:00')"
        )
        conn.commit()
    finally:
        conn.close()


# ---------------- 读路径 ----------------


def test_get_rules_empty(client):
    response = client.get("/api/watchlist/rules")
    assert response.status_code == 200
    body = response.json()
    assert body["rules"] == []
    assert body["today"]


def test_rule_events_query_includes_suppressed(client):
    """落账查询：fired 与 suppressed 都在（被冷却吞掉的边沿留痕，噪音可观测）。"""
    day = "2026-10-02"
    events = [
        {
            "code": "600519", "name": "贵州茅台", "rule_id": "auto:stop:600519",
            "rule_name": "破止损1240", "severity": "urgent", "direction": "down",
            "fired_kind": "first",
            "dedup_key": f"{day}:600519:auto:stop:600519:first:f",
            "ts": "2026-10-02T10:00:00+08:00", "detail": "现价1240",
            "cooldown_state": "fired",
        },
        {
            "code": "600519", "name": "贵州茅台", "rule_id": "auto:stop:600519",
            "rule_name": "破止损1240", "severity": "urgent", "direction": "down",
            "fired_kind": "rearm",
            "dedup_key": f"{day}:600519:auto:stop:600519:r1:s",
            "ts": "2026-10-02T10:05:00+08:00", "detail": "现价1240",
            "cooldown_state": "suppressed",
        },
    ]
    conn = db.get_conn()
    try:
        watch_rules.ensure_tables(conn)
        assert watch_rules.persist_rule_events(conn, events) == 2
        assert watch_rules.persist_rule_events(conn, events) == 0  # 幂等重放零插入
    finally:
        conn.close()

    response = client.get(f"/api/watchlist/rule-events?date={day}")
    assert response.status_code == 200
    body = response.json()
    assert body["date"] == day and body["count"] == 2
    states = {e["cooldown_state"] for e in body["events"]}
    assert states == {"fired", "suppressed"}
    # 新→旧（id 降序）：suppressed 那条后落账，排最前
    assert body["events"][0]["cooldown_state"] == "suppressed"


def test_rule_events_bad_date_rejected(client):
    response = client.get("/api/watchlist/rule-events?date=20261002")
    assert response.status_code == 400


# ---------------- 本地写闸 ----------------


def test_create_rule_without_marker_rejected(client):
    response = client.post("/api/watchlist/rules", json=VALID_PRICE_LINE)
    assert response.status_code == 403
    # 2026-10-30 审查 C1：无浏览器头的写先被代理密钥门禁拦（远程只读文案）
    assert "远程访问只读" in response.json()["detail"]


def test_remote_socket_rule_write_rejected_even_with_marker(remote_client):
    """非回环 socket（iPad/局域网设备）规则写一律只读，伪造标识头也没用。"""
    response = remote_client.post(
        "/api/watchlist/rules", json=VALID_PRICE_LINE, headers=WRITE_HEADERS)
    assert response.status_code == 403
    assert "远程访问只读" in response.json()["detail"]


def test_delete_rule_without_marker_rejected(client):
    response = client.delete("/api/watchlist/rules/manual:whatever")
    assert response.status_code == 403


def test_patch_rule_without_marker_rejected(client):
    """三个写端点（POST/PATCH/DELETE）一个不漏：缺写入标识一律 403。"""
    response = client.patch(
        "/api/watchlist/rules/manual:whatever", json={"enabled": 0})
    assert response.status_code == 403


# ---------------- CRUD 正常路径 ----------------


def test_create_list_patch_delete_roundtrip(client):
    created = client.post(
        "/api/watchlist/rules", json=VALID_PRICE_LINE, headers=WRITE_HEADERS)
    assert created.status_code == 200
    rule = created.json()
    assert rule["id"].startswith("manual:")
    assert rule["origin"] == "manual"
    assert rule["enabled"] == 1
    assert rule["metric"] == "price" and rule["op"] == "<="
    assert rule["value"] == 1240.0

    listed = client.get("/api/watchlist/rules")
    assert listed.status_code == 200
    rules = listed.json()["rules"]
    assert [r["id"] for r in rules] == [rule["id"]]
    assert rules[0]["fired_today"] == 0 and rules[0]["suppressed_today"] == 0

    patched = client.patch(
        f"/api/watchlist/rules/{rule['id']}",
        json={"enabled": 0, "value": 1245.0},
        headers=WRITE_HEADERS,
    )
    assert patched.status_code == 200
    assert patched.json()["enabled"] == 0
    assert patched.json()["value"] == 1245.0
    assert patched.json()["name"] == "破止损1240"  # 未传字段不动

    deleted = client.delete(
        f"/api/watchlist/rules/{rule['id']}", headers=WRITE_HEADERS)
    assert deleted.status_code == 200
    assert client.get("/api/watchlist/rules").json()["rules"] == []

    # 删过的规则再删 → 404
    again = client.delete(
        f"/api/watchlist/rules/{rule['id']}", headers=WRITE_HEADERS)
    assert again.status_code == 404


def test_create_rule_validation_errors(client):
    """契约外取值一律 400 明报（档位/时段/pattern/metric 白名单 + 代码口径）。"""
    cases = [
        {**VALID_PRICE_LINE, "code": "60051"},                    # 非 6 位
        {**VALID_PRICE_LINE, "code": "830799"},                   # 北交所（自选同口径拒绝）
        {**VALID_PRICE_LINE, "severity": "critical"},             # 分级白名单
        {**VALID_PRICE_LINE, "op": ">"},                          # 算子白名单
        {**VALID_PRICE_LINE, "metric": "pe_ratio"},               # 指标白名单
        {**VALID_PRICE_LINE, "regimes": ["牛市"]},                # 档位刻度单源 regime_stats
        {**VALID_PRICE_LINE, "sessions": ["midnight"]},           # 时段白名单
        {k: v for k, v in VALID_PRICE_LINE.items() if k != "value"},  # 价格线缺 value
        {**VALID_PRICE_LINE, "kind": "pattern", "pattern": "ma_golden_cross"},  # 形态白名单
    ]
    for payload in cases:
        response = client.post(
            "/api/watchlist/rules", json=payload, headers=WRITE_HEADERS)
        assert response.status_code == 400, payload
        assert response.json()["detail"]


def test_patch_rule_rejects_immutable_and_unknown_fields(client):
    created = client.post(
        "/api/watchlist/rules", json=VALID_PRICE_LINE, headers=WRITE_HEADERS)
    rule_id = created.json()["id"]
    for payload in ({"code": "000001"}, {"kind": "threshold"}, {"origin": "manual"},
                    {"wat": 1}):
        response = client.patch(
            f"/api/watchlist/rules/{rule_id}", json=payload, headers=WRITE_HEADERS)
        assert response.status_code == 400, payload


def test_patch_rule_not_found(client):
    response = client.patch(
        "/api/watchlist/rules/manual:missing", json={"enabled": 0},
        headers=WRITE_HEADERS)
    assert response.status_code == 404


# ---------------- 复盘同步规则保护 ----------------


def test_review_sync_rule_cannot_be_patched_or_deleted(client):
    """复盘同步规则只随复盘价/复盘状态走：手工改删都会破坏幂等重建基准 → 403。"""
    _seed_review_sync_rule()
    listed = client.get("/api/watchlist/rules")
    assert [r["id"] for r in listed.json()["rules"]] == ["auto:stop:600519"]

    patched = client.patch(
        "/api/watchlist/rules/auto:stop:600519", json={"enabled": 0},
        headers=WRITE_HEADERS)
    assert patched.status_code == 403
    assert "复盘" in patched.json()["detail"]

    deleted = client.delete(
        "/api/watchlist/rules/auto:stop:600519", headers=WRITE_HEADERS)
    assert deleted.status_code == 403
    assert "复盘" in deleted.json()["detail"]

    # 保护之后规则原样未动
    rules = client.get("/api/watchlist/rules").json()["rules"]
    assert rules[0]["enabled"] == 1 and rules[0]["origin"] == "review_sync"
