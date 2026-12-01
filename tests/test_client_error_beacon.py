"""客户端信标端点加固测试：字段限长、日志注入防护、按 IP 限速（2026-08-28 安全审查修复）。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import main
from fastapi.testclient import TestClient

client = TestClient(main.app, client=("127.0.0.1", 50000))


def setup_function():
    # 限速窗口是模块级状态，逐用例清零避免用例间互相污染
    main._beacon_hits.clear()


def test_beacon_normal_record():
    resp = client.get("/api/client-errors", params={
        "kind": "hydrated", "msg": "React 已接管页面", "href": "http://localhost:3000/",
    })
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}


def test_beacon_rejects_oversized_fields():
    resp = client.get("/api/client-errors", params={"msg": "x" * 2001})
    assert resp.status_code == 422
    resp = client.get("/api/client-errors", params={"kind": "k" * 65})
    assert resp.status_code == 422


def test_beacon_sanitizes_log_injection():
    assert "\n" not in main._sanitize_beacon_field("line1\nline2\rline3")
    assert main._sanitize_beacon_field("a\nb") == "a b"


def test_beacon_rate_limit_per_ip():
    limited = 0
    for _ in range(main._BEACON_RATE_LIMIT + 5):
        resp = client.get("/api/client-errors", params={"msg": "hi"})
        if resp.json().get("reason") == "rate_limited":
            limited += 1
    assert limited == 5
    # 限速响应不写日志且仍返回 200（信标 fetch no-cors 不区分，前端零影响）
    resp = client.get("/api/client-errors", params={"msg": "hi"})
    assert resp.json() == {"ok": False, "reason": "rate_limited"}
