"""FastAPI 入口。启动后默认 http://localhost:8000 ，文档 /docs 。"""

# PEP 604 注解（X | None）惰性化：线上 venv 3.12 原生支持，系统 python3.9
# 会在定义期求值报 TypeError（2026-10-17 统一根治，3.12 零行为变化）
from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from fastapi import FastAPI, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

import tushare_client as tc

from db import init_db
from local_security import remote_readonly_guard
from maintenance import run_retention_cleanup
from stocks_api import router as stocks_router
from reviews_api import router as reviews_router
from screener_api import router as screener_router
from screener_regime_router import router as regime_router
from radar_ledger import router as radar_router
from turning_point_pool import router as turning_point_router
from opening_signals import router as opening_signals_router
from etf_share_review import router as etf_share_review_router
from market_main_fund import router as market_main_fund_router
from sector_history import run_close_snapshot_scheduler
from market_sources import run_intraday_snapshot_scheduler, run_limit_pool_self_capture_scheduler
from hot_money import run_dragon_tiger_scheduler
from decision_engine import run_decision_state_scheduler
from market_verdict import run_market_verdict_scheduler
from signal_screener import run_signal_screener_scheduler
from limit_pool_details import run_limit_pool_archive_scheduler
from zt_archive_tushare import run_zt_tushare_scheduler
from watchlist_monitor import run_watchlist_pool_sync_scheduler
from watch_outflow_alert import run_watch_outflow_scheduler
from watch_feishu_alerts import run_watch_feishu_alert_scheduler
from minute_archive import run_minute_archive_scheduler
from smart_money_buy_watch import run_smart_money_buy_watch_scheduler
from sector_fund_lifecycle import run_sector_fund_lifecycle_scheduler
from scheduler_health import router as scheduler_health_router


from ai_briefing import router as ai_briefing_router
from news_api import router as news_router, run_news_poll_scheduler
from watchlist_api import router as watchlist_router

# 后台调度器（选股扫描/快照/龙虎榜等）的应用日志默认不可见，因为 main 没配 logging，
# 只能靠 thsdk/tushare 等第三方库顺带 basicConfig。这里显式配置，让调度器行为可观测。
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    # 保留期清理放在调度器启动前：无并发写入，VACUUM 不会与业务写事务互卡
    try:
        run_retention_cleanup()
    except Exception:
        logging.getLogger(__name__).exception("retention_cleanup_failed")
    stop_event = asyncio.Event()

    async def run_market_heat_warmup(stop: asyncio.Event) -> None:
        """开机预热判词链（2026-08-30 超时整改）。

        冷缓存全链实测 25-95s（tushare 逐日帧 × 网络抖动重试），开机自启后
        用户首开总览页必撞「判词引擎暂不可用」降级——预热把冷算挪进登录后的
        无人窗口。失败只记日志，不影响任何请求路径；判词调度器收盘后才跑，
        早间开盘前的这段空窗由此补上。"""
        await asyncio.sleep(5)
        logger = logging.getLogger(__name__)

        def _warm(tag: str, fn) -> None:
            started = time.monotonic()
            try:
                fn()
                logger.info("warmup_%s_done duration=%.1fs", tag, time.monotonic() - started)
            except Exception:
                logger.exception("warmup_%s_failed", tag)

        await asyncio.to_thread(_warm, "market_overview", lambda: __import__("tushare_client").get_market_overview(None))
        if stop.is_set() or not __import__("tushare_client").has_tushare_token():
            return
        await asyncio.to_thread(_warm, "decision_workbench", lambda: __import__("decision_engine").get_decision_workbench(None))

    background_tasks = [
        asyncio.create_task(run_intraday_snapshot_scheduler(stop_event)),
        asyncio.create_task(run_limit_pool_self_capture_scheduler(stop_event)),
        asyncio.create_task(run_watchlist_pool_sync_scheduler(stop_event)),
        asyncio.create_task(run_watch_outflow_scheduler(stop_event)),
        asyncio.create_task(run_watch_feishu_alert_scheduler(stop_event)),
        asyncio.create_task(run_market_heat_warmup(stop_event)),
        asyncio.create_task(run_sector_fund_lifecycle_scheduler(stop_event)),
        asyncio.create_task(run_news_poll_scheduler(stop_event)),
    ]
    if tc.has_tushare_token():
        background_tasks.extend([
            asyncio.create_task(run_close_snapshot_scheduler(stop_event)),
            asyncio.create_task(run_dragon_tiger_scheduler(stop_event)),
            asyncio.create_task(run_decision_state_scheduler(stop_event)),
            asyncio.create_task(run_market_verdict_scheduler(stop_event)),
            asyncio.create_task(run_signal_screener_scheduler(stop_event)),
            asyncio.create_task(run_limit_pool_archive_scheduler(stop_event)),
            asyncio.create_task(run_zt_tushare_scheduler(stop_event)),
            asyncio.create_task(run_minute_archive_scheduler(stop_event)),
            asyncio.create_task(run_smart_money_buy_watch_scheduler(stop_event)),
        ])
    else:
        logging.getLogger(__name__).info(
            "当前运行于免费公开数据源模式（未配置 TUSHARE_TOKEN），已跳过依赖 Tushare 全市场批量归档的后台调度器"
        )
    try:
        yield
    finally:
        stop_event.set()
        for task in background_tasks:
            task.cancel()
        for task in background_tasks:
            with suppress(asyncio.CancelledError):
                await task


app = FastAPI(title="A股个股复盘 API", version="0.1.0", lifespan=lifespan)


def _git_describe() -> str:
    """运行代码的 git 提交（+脏标记）：部署验证用，取不到退 unknown。"""
    cwd = os.path.dirname(os.path.abspath(__file__))
    try:
        sha = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=3, cwd=cwd,
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain"],
            capture_output=True, text=True, timeout=3, cwd=cwd,
        ).stdout.strip()
        if sha:
            return f"{sha}-dirty" if dirty else sha
    except Exception:
        pass
    return "unknown"


_SERVICE_SHA = _git_describe()
_SERVICE_STARTED_AT = datetime.now().astimezone().isoformat(timespec="seconds")

# 远程访问来源白名单：局域网 IP、Tailscale 分配的 100.64~127.x.x.x 段、
# mDNS 主机名(.local) 与 Tailscale MagicDNS 域名(.ts.net)。
# 工作台无鉴权且只监听内网/虚拟网，CORS 属浏览器表单校验而非安全边界。
CORS_ORIGIN_REGEX = (
    r"^http://("
    r"localhost"
    r"|127\.0\.0\.1"
    r"|(?:192\.168)\.\d{1,3}\.\d{1,3}"
    r"|10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
    r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
    r"|100\.(?:6[4-9]|[7-9]\d|1[0-1]\d|12[0-7])\.\d{1,3}\.\d{1,3}"
    r"|[A-Za-z0-9][A-Za-z0-9-]*"
    r"|[A-Za-z0-9][A-Za-z0-9-]*(?:\.[A-Za-z0-9-]+)*\.(?:local|ts\.net)"
    r")(?::\d+)?$"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000", "http://127.0.0.1:3000",
        "http://localhost:3100", "http://127.0.0.1:3100",
    ],
    allow_origin_regex=CORS_ORIGIN_REGEX,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 远程只读门禁：iPad/局域网设备写入一律 403（详见 local_security 模块注释）
app.middleware("http")(remote_readonly_guard)


@app.exception_handler(tc.TushareTokenRequiredError)
async def tushare_token_required_handler(_request: Request, exc: tc.TushareTokenRequiredError):
    return JSONResponse(
        status_code=503,
        content={"error": "tushare_token_required", "detail": str(exc)},
    )


@app.get("/")
def root():
    return {"status": "ok", "service": "stock-review-api", "docs": "/docs"}


@app.get("/api/health")
def service_health():
    """部署验证端点（2026-10-15 联审：自动 git SHA 优于手动版本号）：
    重启后 curl 一次即知线上跑的是哪个提交/何时起的进程，
    替代「grep 生产 bundle 字符串」式验收。sha 带脏标记（-dirty）说明
    有未提交改动混在运行代码里。"""
    return {
        "status": "ok",
        "service": "stock-review-api",
        "data_mode": "tushare" if tc.has_tushare_token() else "free",
        "sha": _SERVICE_SHA,
        "started_at": _SERVICE_STARTED_AT,
    }


# 客户端错误信标：前端页面把 JS 报错/Promise 拒绝/资源加载失败/挂载状态报回来，
# 写进后端日志（远程设备排障用，见 frontend/app/layout.tsx 的 BEACON_SCRIPT）。
# GET 无鉴权且远程只读门禁放行所有 GET：字段限长 + 压掉换行（防日志注入/洪泛磁盘）
# + 按客户端 IP 简单滑动窗限速（前端自身每页最多 12 条，30 条/分钟只拦异常源）。
beacon_logger = logging.getLogger("client_beacon")

_BEACON_RATE_LIMIT = 30   # 每客户端每分钟最多记录条数
_BEACON_RATE_WINDOW = 60.0
_BEACON_MAX_CLIENTS = 512
_beacon_hits: dict[str, deque[float]] = defaultdict(deque)
_beacon_lock = threading.Lock()


def _sanitize_beacon_field(field: str) -> str:
    # 日志注入防护：换行压成空格，避免用信标消息伪造日志条目
    return " ".join(field.splitlines())


def _beacon_rate_limited(client_ip: str) -> bool:
    now = time.monotonic()
    with _beacon_lock:
        if len(_beacon_hits) > _BEACON_MAX_CLIENTS:
            stale_ips = [
                ip for ip, dq in _beacon_hits.items()
                if not dq or now - dq[-1] > _BEACON_RATE_WINDOW
            ]
            for ip in stale_ips:
                _beacon_hits.pop(ip, None)
        hits = _beacon_hits[client_ip]
        while hits and now - hits[0] > _BEACON_RATE_WINDOW:
            hits.popleft()
        if len(hits) >= _BEACON_RATE_LIMIT:
            return True
        hits.append(now)
        return False


@app.get("/api/client-errors")
def client_error_beacon(
    request: Request,
    kind: str = Query("?", max_length=64),
    msg: str = Query("", max_length=2000),
    src: str = Query("", max_length=300),
    ua: str = Query("", max_length=300),
    href: str = Query("", max_length=500),
):
    client_ip = request.client.host if request.client else "?"
    if _beacon_rate_limited(client_ip):
        return {"ok": False, "reason": "rate_limited"}
    beacon_logger.warning(
        "[客户端信标] kind=%s msg=%s src=%s ua=%s href=%s",
        _sanitize_beacon_field(kind),
        _sanitize_beacon_field(msg),
        _sanitize_beacon_field(src),
        _sanitize_beacon_field(ua),
        _sanitize_beacon_field(href),
    )
    return {"ok": True}


app.include_router(stocks_router, prefix="/api/stocks", tags=["stocks"])
app.include_router(scheduler_health_router, tags=["health"])
app.include_router(reviews_router, prefix="/api/reviews", tags=["reviews"])
app.include_router(screener_router, prefix="/api/screeners", tags=["screeners"])
app.include_router(regime_router, prefix="/api/screeners", tags=["screeners"])
app.include_router(radar_router, prefix="/api/radar", tags=["radar"])
app.include_router(turning_point_router, prefix="/api/radar", tags=["radar"])
app.include_router(opening_signals_router, prefix="/api/stocks", tags=["stocks"])
app.include_router(etf_share_review_router, prefix="/api/stocks", tags=["stocks"])
app.include_router(market_main_fund_router, prefix="/api/stocks", tags=["stocks"])
app.include_router(ai_briefing_router, prefix="/api/ai", tags=["ai"])
app.include_router(news_router, prefix="/api/news", tags=["news"])
app.include_router(watchlist_router, prefix="/api/watchlist", tags=["watchlist"])
