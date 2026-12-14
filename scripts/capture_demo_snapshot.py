#!/usr/bin/env python3
"""隔离采集前端在线演示模式（GitHub Pages 静态导出）所需的脱敏快照 JSON。

安全边界：
- 强制清空 TUSHARE_TOKEN / AI_API_KEY / FEISHU_WEBHOOK_URL，仅使用免费公开行情源；
- 使用独立临时 SQLite 文件，绝不读取或修改 backend/reviews.db 中的个人数据；
- 写入少量纯教学用途的虚构示例复盘记录与账户风控参数；
- 最终输出到 frontend/public/demo-snapshot.json。
"""
from __future__ import annotations

import json
import os
import secrets
import sys
import tempfile
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = ROOT / "backend"
OUTPUT_PATH = ROOT / "frontend" / "public" / "demo-snapshot.json"

# 1. 强制隔离环境（必须在 import backend 模块前设置）
_tmp_dir = tempfile.TemporaryDirectory(prefix="gpgzt_demo_snapshot_")
_tmp_db = Path(_tmp_dir.name) / "demo_reviews.db"
_ephemeral_secret = secrets.token_urlsafe(24)
os.environ["DB_PATH"] = str(_tmp_db)
os.environ["TUSHARE_TOKEN"] = ""
os.environ["AI_ENABLED"] = "0"
os.environ["AI_API_KEY"] = ""
os.environ["FEISHU_WEBHOOK_URL"] = ""
os.environ["GPGZT_WRITE_SECRET"] = _ephemeral_secret

sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient  # noqa: E402
import main as backend_main  # noqa: E402

WRITE_HEADERS = {
    "X-Stock-Review-Client": "decision-workbench",
    "X-Stock-Review-Proxy-Secret": _ephemeral_secret,
}

DEMO_STOCKS = [
    {"symbol": "300750", "name": "宁德时代", "market": "SZ", "industry": "电池"},
    {"symbol": "600519", "name": "贵州茅台", "market": "SH", "industry": "白酒"},
    {"symbol": "510300", "name": "沪深300ETF", "market": "SH", "industry": "宽基ETF"},
    {"symbol": "000001", "name": "平安银行", "market": "SZ", "industry": "银行"},
]


def _capture_get(client: TestClient, path: str, store_key: str | None = None) -> tuple[str, object]:
    key = store_key or path.split("?", 1)[0]
    try:
        resp = client.get(path)
    except Exception as exc:
        print(f"  [WARN] GET {path} raised {type(exc).__name__}")
        return key, {
            "__demo_error__": "演示快照采集时接口暂不可用，请本地运行后端查看完整数据",
            "status": 503,
            "code": "demo_unavailable",
        }

    if resp.status_code == 200:
        try:
            data = resp.json()
            print(f"  [OK]   GET {path} -> {key}")
            return key, data
        except Exception as exc:
            print(f"  [WARN] GET {path} invalid json: {exc}")
            return key, {"__demo_error__": "接口返回非 JSON 数据", "status": 503, "code": "demo_unavailable"}

    detail = f"HTTP {resp.status_code}"
    code = "demo_unavailable"
    try:
        body = resp.json()
        detail = body.get("detail") or detail
        code = body.get("error") or ("tushare_token_required" if resp.status_code == 503 else code)
    except Exception:
        pass
    print(f"  [FALLBACK {resp.status_code}] GET {path} -> {detail[:60]}")
    return key, {"__demo_error__": detail, "status": resp.status_code, "code": code}


def _assert_ok(resp, label: str) -> None:
    if resp.status_code >= 300:
        raise RuntimeError(f"Seed {label} failed: HTTP {resp.status_code} {resp.text[:200]}")


def _seed_demo_data(client: TestClient, trade_date: str) -> None:
    """在独立临时库中写入纯教学示例数据（不含任何个人隐私）。"""
    # 1. 示例风控配置（整数示范值）
    _assert_ok(
        client.put(
            "/api/reviews/risk-settings",
            headers=WRITE_HEADERS,
            json={
                "account_equity_yuan": 1_000_000,
                "available_cash_yuan": 480_000,
                "daily_pnl_yuan": 8_600,
                "weekly_drawdown_pct": 0.4,
                "daily_loss_limit_pct": 2.0,
                "weekly_drawdown_limit_pct": 5.0,
                "max_portfolio_stop_loss_pct": 2.0,
                "status_date": trade_date,
            },
        ),
        "risk-settings",
    )

    # 2. 示例当日备忘录
    _assert_ok(
        client.put(
            f"/api/reviews/daily-memo/{trade_date}",
            headers=WRITE_HEADERS,
            json={
                "review_date": trade_date,
                "content": (
                    "【演示复盘备忘】\n"
                    "1. 先看大盘涨跌宽度与成交额变化，再决定次日仓位上限。\n"
                    "2. 核心权重与宽基 ETF 沿 20 日均线观察承接，不追高、不逆势硬扛。\n"
                    "3. 本页所有复盘文案与仓位均为公开演示用虚构示例，不构成任何投资建议。"
                ),
            },
        ),
        "daily-memo",
    )

    # 3. 示例复盘池
    priorities = ("holding", "focus", "holding", "normal")
    for idx, stock in enumerate(DEMO_STOCKS):
        _assert_ok(
            client.post(
                "/api/reviews/pool",
                headers=WRITE_HEADERS,
                json={
                    "review_date": trade_date,
                    "symbol": stock["symbol"],
                    "name": stock["name"],
                    "priority": priorities[idx],
                },
            ),
            f"pool:{stock['symbol']}",
        )

    # 4. 示例个股复盘记录（按实时行情收盘价动态锚定示范成本/止损/目标，确保价格逻辑自洽）
    def _latest_close(sym: str, fallback: float) -> float:
        r = client.get(f"/api/stocks/{sym}/quote?date={trade_date}")
        if r.status_code == 200:
            val = (r.json() or {}).get("close")
            if isinstance(val, (int, float)) and val > 0:
                return float(val)
        return fallback

    entry_dt = (datetime.strptime(trade_date, "%Y-%m-%d") - timedelta(days=3)).strftime("%Y-%m-%d")
    catl_close = _latest_close("300750", 260.0)
    etf_close = _latest_close("510300", 4.1)

    demo_reviews = [
        {
            "symbol": "300750",
            "name": "宁德时代",
            "review_date": trade_date,
            "entry_date": entry_dt,
            "position_status": "holding",
            "setup_type": "趋势回踩",
            "confidence": 72,
            "thesis": "【示例复盘】新能源核心权重，关注量能配合与均线支撑；若板块共振延续则持有观察。",
            "counter_evidence": "若跌破短期支撑位且大盘成交额明显萎缩，则逻辑证伪执行纪律减仓。",
            "counter_status": "none",
            "next_action": "hold",
            "logic_status": "valid",
            "holding_cost": round(catl_close * 0.97, 2),
            "current_position": 20.0,
            "position_unit_amount": 100_000,
            "initial_stop_price": round(catl_close * 0.92, 2),
            "stop_price": round(catl_close * 0.94, 2),
            "target_price": round(catl_close * 1.12, 2),
            "max_holding_days": 10,
            "risk_budget_pct": 0.6,
            "strong_index_min": 0.5,
            "neutral_index_range": 0.5,
            "weak_index_max": -0.5,
            "weak_limit_down_min": 10,
            "plan_strong": "若指数放量走强且回踩分时均线承接有力，按原计划继续持有观察。",
            "plan_neutral": "若震荡缩量维持在防守价上方，保持现有仓位不动。",
            "plan_weak": "若跌破防守价且反抽无力，严格执行风控减仓或离场。",
            "sector": "电池",
        },
        {
            "symbol": "600519",
            "name": "贵州茅台",
            "review_date": trade_date,
            "position_status": "watch",
            "setup_type": "权重观察",
            "confidence": 64,
            "thesis": "【示例复盘】消费蓝筹锚定标的，作为大盘风格与机构资金风向标持续跟踪。",
            "counter_evidence": "消费板块整体走弱或权重承压时暂不左侧介入。",
            "counter_status": "none",
            "next_action": "observe",
            "logic_status": "valid",
            "position_unit_amount": 100_000,
            "max_holding_days": 5,
            "risk_budget_pct": 0.5,
            "strong_index_min": 0.5,
            "neutral_index_range": 0.5,
            "weak_index_max": -0.5,
            "weak_limit_down_min": 10,
            "plan_strong": "放量站稳关键均线后再纳入右侧试错清单。",
            "plan_neutral": "继续观察量价与板块情绪配合度。",
            "plan_weak": "空仓观望，等待企稳结构。",
            "sector": "白酒",
        },
        {
            "symbol": "510300",
            "name": "沪深300ETF",
            "review_date": trade_date,
            "entry_date": entry_dt,
            "position_status": "holding",
            "setup_type": "宽基底仓",
            "confidence": 75,
            "thesis": "【示例复盘】宽基指数底仓配置，用于平滑组合波动并作为大盘趋势参照。",
            "counter_evidence": "指数跌破中期趋势线且两市情绪退潮时下调底仓比例。",
            "counter_status": "none",
            "next_action": "hold",
            "logic_status": "valid",
            "holding_cost": round(etf_close * 0.98, 3),
            "current_position": 30.0,
            "position_unit_amount": 100_000,
            "initial_stop_price": round(etf_close * 0.94, 3),
            "stop_price": round(etf_close * 0.96, 3),
            "target_price": round(etf_close * 1.10, 3),
            "max_holding_days": 20,
            "risk_budget_pct": 0.4,
            "strong_index_min": 0.5,
            "neutral_index_range": 0.5,
            "weak_index_max": -0.5,
            "weak_limit_down_min": 10,
            "plan_strong": "顺势持有，不做高频折腾。",
            "plan_neutral": "维持底仓，观察风格切换。",
            "plan_weak": "触及防守位则减仓降波动。",
            "sector": "宽基ETF",
        },
    ]
    for rev in demo_reviews:
        _assert_ok(
            client.post("/api/reviews", headers=WRITE_HEADERS, json=rev),
            f"review:{rev['symbol']}",
        )

    # 5. 示例盘中盯单自选（个股代码）
    for sym in ("300750", "600519", "000001"):
        r = client.post("/api/watchlist", headers=WRITE_HEADERS, json={"code": sym})
        if r.status_code >= 300:
            print(f"  [WARN] watchlist seed {sym}: HTTP {r.status_code} {r.text[:100]}")


def main() -> None:
    print("正在使用隔离临时库与免费公开数据源采集演示快照...")
    routes: dict[str, object] = {}

    with TestClient(backend_main.app, client=("127.0.0.1", 50000)) as client:
        # 先取大盘总览以锁定最新交易日
        k, overview = _capture_get(client, "/api/stocks/market/overview")
        routes[k] = overview
        trade_date = (
            overview.get("trade_date")
            if isinstance(overview, dict) and overview.get("trade_date")
            else datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
        )
        print(f"锁定快照交易日: {trade_date}")

        # 注入脱敏教学示例数据
        _seed_demo_data(client, trade_date)

        # 公共/市场/快讯/选股/盯单端点
        global_endpoints = [
            f"/api/stocks/market/verdict?date={trade_date}",
            f"/api/stocks/market/pulse?date={trade_date}&days=20",
            "/api/stocks/market/index-trends",
            "/api/stocks/market/boards",
            f"/api/stocks/market/limit-pools-bundle?date={trade_date}",
            f"/api/stocks/market/intraday-state?date={trade_date}",
            f"/api/stocks/market/opening-dashboard?date={trade_date}",
            f"/api/stocks/market/opening-signals?date={trade_date}",
            f"/api/stocks/market/gps?date={trade_date}",
            f"/api/stocks/market/skyeye?date={trade_date}",
            f"/api/stocks/market/sector-balance-timeline?date={trade_date}&mode=full",
            f"/api/stocks/market/intraday-reversal-unlock?date={trade_date}",
            f"/api/stocks/market/daily-plan-sync?date={trade_date}",
            f"/api/stocks/market/decision-workbench?date={trade_date}",
            f"/api/stocks/market/decision-history?date={trade_date}&days=40",
            f"/api/stocks/market/verification-matrix?date={trade_date}",
            f"/api/stocks/market/battle-plan?date={trade_date}",
            f"/api/stocks/market/sector-radar?date={trade_date}",
            f"/api/stocks/market/linkage-fund-radar?date={trade_date}",
            "/api/stocks/market/linkage-plan-check",
            f"/api/stocks/market/technology-flow-7d?date={trade_date}",
            f"/api/stocks/market/style-audit?date={trade_date}&window_days=60",
            f"/api/stocks/market/low-position-etfs?date={trade_date}&limit=24",
            f"/api/stocks/market/etf-share-review?date={trade_date}",
            f"/api/stocks/market/main-fund-flow?date={trade_date}",
            f"/api/stocks/market/hot-money?date={trade_date}&lookback=6",
            f"/api/reviews/entry-gate?date={trade_date}",
            f"/api/stocks/market/limit-snapshots?date={trade_date}",
            f"/api/stocks/market/seal-decay?date={trade_date}",
            "/api/health/schedulers",
            "/api/news/realtime",
            "/api/watchlist/snapshot",
            "/api/watchlist/leaders",
            "/api/watchlist/push",
            "/api/watchlist/push/tier-stats",
            "/api/watchlist/verdict-stats",
            "/api/watchlist/position-verdict-stats",
            "/api/watchlist/rules",
            "/api/screeners",
            "/api/screeners/today-overview",
            f"/api/screeners/regime-route?date={trade_date}",
            "/api/screeners/regime-fit",
            "/api/screeners/breadth-switch",
            "/api/screeners/family-exit-discipline",
            "/api/screeners/attribution",
            "/api/screeners/scan-status",
            "/api/screeners/dxc",
            "/api/screeners/court",
            "/api/screeners/court/snapshots",
            "/api/radar/ledger/stats",
            "/api/radar/ledger",
            f"/api/radar/turning-point-pool?date={trade_date}",
            "/api/stocks/shape-hunter/patterns",
            "/api/reviews?limit=500",
            "/api/reviews/risk-settings",
            f"/api/reviews/pool/{trade_date}",
            f"/api/reviews/daily-memo/{trade_date}",
            f"/api/reviews/theme-events/{trade_date}",
        ]

        for ep in global_endpoints:
            key, data = _capture_get(client, ep)
            # 对新闻列表适度截断控制静态快照体积
            if key == "/api/news/realtime" and isinstance(data, dict) and isinstance(data.get("items"), list):
                data["items"] = data["items"][:60]
            routes[key] = data

        # 盘中特别版多空制衡力场（同路径按 mode 区分键）
        delta_key, delta_data = _capture_get(
            client,
            f"/api/stocks/market/sector-balance-timeline?date={trade_date}&mode=intraday_delta",
            store_key="/api/stocks/market/sector-balance-timeline?mode=intraday_delta",
        )
        routes[delta_key] = delta_data

        for stock in DEMO_STOCKS:
            sym = stock["symbol"]
            stock_endpoints = [
                f"/api/stocks/{sym}/quote?date={trade_date}",
                f"/api/stocks/{sym}/kline?days=120&date={trade_date}",
                f"/api/stocks/{sym}/moneyflow?days=20&date={trade_date}",
                f"/api/stocks/{sym}/strength?date={trade_date}",
                f"/api/stocks/{sym}/indicators?days=160&date={trade_date}",
                f"/api/stocks/{sym}/intraday?date={trade_date}",
                f"/api/stocks/{sym}/sector-rank?date={trade_date}",
                f"/api/news/stock/{sym}?days=7&limit=12",
                f"/api/stocks/{sym}/dragon-tiger",
                f"/api/reviews/by/{sym}/{trade_date}",
                f"/api/watchlist/health/{sym}",
            ]
            for ep in stock_endpoints:
                key, data = _capture_get(client, ep)
                routes[key] = data

    # 汇总产出
    now_iso = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
    bundle = {
        "meta": {
            "snapshot_date": trade_date,
            "generated_at": now_iso,
            "disclaimer": "仅用于界面功能预览与研究参考，内含示例复盘数据为脱敏虚构内容，不构成任何投资建议",
            "demo_symbols": [s["symbol"] for s in DEMO_STOCKS],
        },
        "stocks_catalog": DEMO_STOCKS,
        "routes": routes,
    }

    payload_text = json.dumps(bundle, ensure_ascii=False, separators=(",", ":"))
    forbidden_markers = ["/Users/", "C:\\Users\\", _ephemeral_secret]
    current_user = os.getenv("USER", "").strip()
    if len(current_user) >= 4:
        forbidden_markers.append(current_user)
    for marker in forbidden_markers:
        if marker and marker in payload_text:
            raise RuntimeError(f"隐私扫描阻断：快照中检测到敏感片段 {marker!r}")

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(payload_text, encoding="utf-8")
    size_kb = OUTPUT_PATH.stat().st_size / 1024
    print(f"\n演示快照采集完成: {OUTPUT_PATH} ({size_kb:.1f} KB, 共 {len(routes)} 个接口)")
    _tmp_dir.cleanup()


if __name__ == "__main__":
    main()
