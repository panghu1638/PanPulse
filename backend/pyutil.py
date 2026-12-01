"""跨模块共享的轻量工具函数（仅依赖标准库，不 import 任何 backend 模块）。

2026-08-28 重复代码审查收敛：此前 9 处 _f/_raw_float 安全浮点转换是
复制粘贴变体，口径已漂移（失败默认 0.0/None 不一、NaN 处理不一）；
5 处 _scheduler_may_run 调度窗口函数同理（仅盘后起始分钟不同）。
统一到本模块后，各处保留同名薄包装，调用点不变。
"""
from __future__ import annotations

from datetime import datetime


def to_float(value, default=None):
    """安全 float：转换失败或 NaN 时返回 default。

    两种既有口径：to_float(v) → None（多数模块）；to_float(v, 0.0) → 0.0
    （offense_screener 打分链）。此前部分变体放行 NaN，统一后 NaN 一律
    视为无效值返回 default——下游全部是行情/资金数值，NaN 从不是合法业务值。
    """
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if result == result else default  # NaN != NaN


def scheduler_may_run(now: datetime, after_close_minute: int) -> bool:
    """盘后调度通用窗口：周末随时可跑；交易日 9:00 前或盘后起始分钟后可跑。

    after_close_minute 是当日允许开始执行的分钟数（如 15*60+15），
    各调度器的错峰间隔只体现在这个参数上。
    """
    if now.weekday() >= 5:
        return True
    minute = now.hour * 60 + now.minute
    return minute < 9 * 60 or minute >= after_close_minute
