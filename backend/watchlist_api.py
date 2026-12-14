# -*- coding: utf-8 -*-
"""盘中自选个股监控接口：清单 / 合并快照 / 增删（写走本地写防护）/ 涨停板块推送
+ 盯单规则 CRUD / 规则落账查询（2026-10-02 规则化 v1）。"""

# PEP 604 注解（X | None）惰性化：线上 venv 3.12 原生支持，系统 python3.9
# 会在定义期求值报 TypeError（2026-10-17 统一根治，3.12 零行为变化）
from __future__ import annotations

import logging
import re
from datetime import datetime

from fastapi import APIRouter, Body, Depends, HTTPException, Query

import pull_trap_verdict
import watch_health
import watch_leaders
import watch_rules
import watchlist_monitor
import watchlist_push
from db import get_conn
from local_security import require_local_write

logger = logging.getLogger(__name__)

router = APIRouter()

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@router.get("")
def get_watchlist():
    """自选清单（代码/名称/行业/加入时间），不含行情。"""
    return {"stocks": watchlist_monitor.list_watchlist()}


@router.get("/snapshot")
def get_snapshot():
    """一票一行的合并快照：行情/盘口/近几日资金流/板块对照/信号，5 秒缓存。"""
    try:
        return watchlist_monitor.get_watchlist_snapshot()
    except Exception:
        logger.exception("获取自选快照失败")
        raise HTTPException(status_code=500, detail="获取自选快照失败，请稍后重试")


@router.get("/push")
def get_push():
    """涨停板块推送：聚集板块内 涨幅>3% 且主力净流入 的未涨停票，60 秒一轮。"""
    try:
        return watchlist_push.get_push_snapshot()
    except Exception:
        logger.exception("获取盘中推送失败")
        raise HTTPException(status_code=500, detail="获取盘中推送失败，请稍后重试")


@router.get("/push/tier-stats")
def get_push_tier_stats():
    """时段档 T+1 动态统计（2026-10-13 联审 A 案）：台账聚合，替代硬编码快照。"""
    try:
        return watchlist_push.tier_stats()
    except Exception:
        logger.exception("获取推票时段档统计失败")
        raise HTTPException(status_code=500, detail="推票时段档统计暂不可用，请稍后重试")


@router.get("/leaders")
def get_leaders():
    """板块龙头区（2026-11-03）：成线板块各一只龙头 + 判词，30s TTL。"""
    try:
        return watch_leaders.get_leaders_snapshot()
    except Exception:
        logger.exception("获取板块龙头失败")
        raise HTTPException(status_code=500, detail="板块龙头暂不可用，请稍后重试")


@router.get("/verdict-stats")
def get_verdict_stats():
    """判词台账战绩：T+1 开盘口径扣往返成本；零已结算时均值/胜率为 null。"""
    try:
        return pull_trap_verdict.verdict_stats(get_conn)
    except Exception:
        logger.exception("获取判词战绩失败")
        raise HTTPException(status_code=500, detail="判词战绩暂不可用，请稍后重试")


@router.get("/position-verdict-stats")
def get_position_verdict_stats():
    """持仓结论战绩（2026-11-11 P3）：减/清组 vs 持有组，T+1 开盘口径扣成本；交易日 <50 只报样本不足。"""
    try:
        import position_verdict

        return position_verdict.conclusion_stats(get_conn)
    except Exception:
        logger.exception("获取持仓结论战绩失败")
        raise HTTPException(status_code=500, detail="持仓结论战绩暂不可用，请稍后重试")


@router.get("/health/{code}")
def get_watch_health(code: str):
    """体检面板（2026-11-10 P1）：五层证据只摆事实，不下结论；逐层独立兜底。"""
    if not re.fullmatch(r"\d{6}", code):
        raise HTTPException(status_code=400, detail="代码须为 6 位数字")
    try:
        return watch_health.build_health(code)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception:
        logger.exception("体检面板构建失败 code=%s", code)
        raise HTTPException(status_code=500, detail="体检面板暂不可用，请稍后重试")


@router.post("", dependencies=[Depends(require_local_write)])
def add_stock(payload: dict = Body(...)):
    """添加自选：只传 6 位代码，名称/行业由东财行情自动解析；重复添加幂等返回。"""
    code = str((payload or {}).get("code") or "")
    try:
        return watchlist_monitor.add_watchlist(code)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception:
        logger.exception("添加自选失败 code=%s", code)
        raise HTTPException(status_code=502, detail="东财行情不可用，请稍后重试")


@router.post("/batch", dependencies=[Depends(require_local_write)])
def add_batch(payload: dict = Body(...)):
    """批量导入自选：codes 数组一次导入，逐个分类回报（新增/已存在/未找到/无效/超上限）。"""
    codes = (payload or {}).get("codes")
    if not isinstance(codes, list) or not codes:
        raise HTTPException(status_code=400, detail="codes 须为非空数组")
    if len(codes) > 200:
        raise HTTPException(status_code=400, detail="单次最多 200 个代码")
    try:
        return watchlist_monitor.add_watchlist_batch([str(code) for code in codes])
    except Exception:
        logger.exception("批量导入自选失败 n=%d", len(codes))
        raise HTTPException(status_code=502, detail="东财行情不可用，请稍后重试")


@router.delete("/{code}", dependencies=[Depends(require_local_write)])
def remove_stock(
    code: str,
    sync_pool: bool = Query(True, description="同步清理当日复盘池未完成观察行"),
    exit_holding: bool = Query(False, description="若个股复盘仍是持仓，同步合规记为已清仓并移出复盘池"),
):
    result = watchlist_monitor.remove_watchlist_with_sync(
        code, sync_pool=sync_pool, exit_holding=exit_holding,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="自选中没有该代码")
    return result


@router.post("/exit-holding/{code}", dependencies=[Depends(require_local_write)])
def exit_holding_stock(code: str, payload: dict | None = Body(default=None)):
    """合规清仓闭环（2026-12-08）：记为 exited（保留历史持仓档案）并同步移出当日复盘池与盘中盯单。"""
    reason = str((payload or {}).get("reason") or "盘中同步清仓")
    try:
        return watchlist_monitor.exit_holding_and_clean_pool(code, reason=reason)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:
        logger.exception("同步清仓移出失败 code=%s", code)
        raise HTTPException(status_code=500, detail="同步清仓移出失败，请稍后重试")


@router.get("/debug/sector-mismatches")
def get_sector_mismatches():
    """板块失配诊断端点（2026-09-17 审查整改）：查看会话内记录的所有失配板块。

    用于发现需要添加到 _SECTOR_BOARD_ALIASES 的新别名。
    """
    try:
        return {
            "mismatches": [
                {
                    "sector": name,
                    "limit_count": info["limit_count"],
                    "first_seen": info["first_seen_iso"],
                    "day": info["day"],
                }
                # list() 快照：与 60s 构建线程的并发写互斥，防遍历中 dict 变尺寸
                for name, info in list(watchlist_push._sector_mismatches.items())
            ],
            "aliases": dict(watchlist_push._SECTOR_BOARD_ALIASES),
        }
    except Exception:
        logger.exception("获取板块失配诊断失败")
        raise HTTPException(status_code=500, detail="获取诊断信息失败")


# ---------------- 盯单规则（2026-10-02 规则化 v1：读任意端，写仅 Mac 本机） ----------------


@router.get("/rules")
def get_rules():
    """全部盯单规则（含 disabled），带今日触发计数（fired/suppressed 分开）。"""
    try:
        today = datetime.now().astimezone().date().isoformat()
        return {"today": today, "rules": watch_rules.list_rules_with_counts(today)}
    except Exception:
        logger.exception("获取盯单规则失败")
        raise HTTPException(status_code=500, detail="获取盯单规则失败，请稍后重试")


@router.post("/rules", dependencies=[Depends(require_local_write)])
def create_rule(payload: dict = Body(...)):
    """新建手工规则：校验失败 400；id=manual:{uuid}（auto:* 留给复盘同步）。"""
    try:
        return watch_rules.create_manual_rule(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:
        logger.exception("新建盯单规则失败")
        raise HTTPException(status_code=500, detail="新建盯单规则失败，请稍后重试")


@router.patch("/rules/{rule_id}", dependencies=[Depends(require_local_write)])
def update_rule(rule_id: str, payload: dict = Body(...)):
    """改手工规则（启停/改参）。复盘同步规则（origin=review_sync）禁手工改：
    由复盘价驱动，改复盘价次日自动生效——手工改会破坏幂等重建的比对基准。"""
    try:
        return watch_rules.patch_manual_rule(rule_id, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except Exception:
        logger.exception("修改盯单规则失败 rule_id=%s", rule_id)
        raise HTTPException(status_code=500, detail="修改盯单规则失败，请稍后重试")


@router.delete("/rules/{rule_id}", dependencies=[Depends(require_local_write)])
def delete_rule(rule_id: str):
    """删手工规则。复盘同步规则禁删（随复盘 exited/删复盘自动撤除）。"""
    try:
        watch_rules.delete_manual_rule(rule_id)
        return {"ok": True, "id": rule_id}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except Exception:
        logger.exception("删除盯单规则失败 rule_id=%s", rule_id)
        raise HTTPException(status_code=500, detail="删除盯单规则失败，请稍后重试")


@router.get("/rule-events")
def get_rule_events(
    date: str | None = Query(None, description="交易日 YYYY-MM-DD，缺省今日"),
    limit: int = Query(200, ge=1, le=500, description="条数上限（cap 500）"),
):
    """当日规则落账（含 suppressed 被冷却吞掉的留痕——噪音量可观测，调阈值有据）。"""
    date_iso = str(date or "") or datetime.now().astimezone().date().isoformat()
    if not _DATE_RE.match(date_iso):
        raise HTTPException(status_code=400, detail="date 须为 YYYY-MM-DD")
    try:
        events = watch_rules.rule_event_rows(date_iso, limit)
        return {"date": date_iso, "count": len(events), "events": events}
    except Exception:
        logger.exception("获取规则落账失败 date=%s", date_iso)
        raise HTTPException(status_code=500, detail="获取规则落账失败，请稍后重试")
