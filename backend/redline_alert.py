"""调控红线预警：票面标注距监管红线（10日100%/30日200%）的距离。

退潮期识别口径：触发 10 天 100% /
30 天 200% 红线 = 监控组合拳风险，看高标必算红线距离——重点监控名单等于
流动性死刑（大资金被限 10 个交易日，超短资金用脚投票）。

口径：
- 10/30 个交易日累计涨幅用 tushare pct_chg 复利合成；pct_chg 基于交易所
  前收盘（除权已修正），跨除权窗口无需再乘 adj_factor；
- 累计涨幅达到红线的 85% 即触警（留缓冲），票面 note 追加「红线10日92%⚠」，
  不足 85% 不打扰；
- annotate_date 给当日全部选股票面补标（幂等：已含「红线」标记的跳过），
  选股器重扫会重建票面，调度器/扫描端点重跑本函数即可补回。
"""
from __future__ import annotations

import logging
from contextlib import closing
from datetime import datetime, timedelta

import tushare_client as tc
from db import get_conn

logger = logging.getLogger(__name__)

# (窗口交易日数, 红线累计涨幅%)，与监管严重异常波动口径对齐
REDLINE_WINDOWS: tuple[tuple[int, float], ...] = ((10, 100.0), (30, 200.0))
ALERT_RATIO = 0.85          # 累计涨幅达红线 85% 即触警
_BADGE_MARK = "红线"        # 幂等标记（note 含此词且带⚠则跳过）

# 30 个交易日 ≈ 45 个自然日，放宽到 170 天容忍长期停牌后的窗口回补
_LOOKBACK_CALENDAR_DAYS = 170


def compound_pct(pcts: list[float]) -> float:
    """逐日 pct_chg（%）复利合成累计涨幅（%）。"""
    acc = 1.0
    for p in pcts:
        acc *= 1 + p / 100.0
    return (acc - 1) * 100.0


def pick_badge(pct10: float | None, pct30: float | None) -> str | None:
    """两窗口取距红线比例更近者生成标注；均不足 85% 返回 None。"""
    best: tuple[float, int, float] | None = None  # (ratio, days, pct)
    for days, line in REDLINE_WINDOWS:
        pct = pct10 if days == 10 else pct30
        if pct is None:
            continue
        ratio = pct / line
        if ratio >= ALERT_RATIO and (best is None or ratio > best[0]):
            best = (ratio, days, pct)
    if best is None:
        return None
    return f"·{_BADGE_MARK}{best[1]}日{round(best[2])}%⚠"


def _window_pcts(ts_code: str, td: str) -> tuple[float | None, float | None]:
    """(10日累计%, 30日累计%)；历史不足该窗口（次新/长期停牌）返回 None。"""
    start = (
        datetime.strptime(td, "%Y%m%d") - timedelta(days=_LOOKBACK_CALENDAR_DAYS)
    ).strftime("%Y%m%d")
    try:
        df = tc.pro.daily(
            ts_code=ts_code, start_date=start, end_date=td,
            fields="trade_date,pct_chg",
        )
    except Exception:
        logger.warning("redline_fetch_failed code=%s", ts_code)
        return None, None
    if df is None or df.empty:
        return None, None
    rows = sorted(zip(df["trade_date"].tolist(), df["pct_chg"].tolist()))
    pcts = [float(v) for _, v in rows]
    pct10 = compound_pct(pcts[-10:]) if len(pcts) >= 10 else None
    pct30 = compound_pct(pcts[-30:]) if len(pcts) >= 30 else None
    return pct10, pct30


def annotate_date(td_iso: str) -> int:
    """给 pick_date=td_iso 且未标注的全部选股票面追加红线标注，返回标注数。"""
    td = td_iso.replace("-", "")
    stocks = tc._get_stock_list()
    ts_by_sym = {str(s.ts_code).split(".")[0]: str(s.ts_code) for s in stocks.itertuples()}
    annotated = 0
    with closing(get_conn()) as conn:
        rows = conn.execute(
            """SELECT id, symbol, note FROM screener_picks
               WHERE pick_date=? AND (
                 note IS NULL OR note NOT LIKE ? OR note NOT LIKE '%⚠%'
               )""",
            (td_iso, f"%{_BADGE_MARK}%"),
        ).fetchall()
        for row in rows:
            code = ts_by_sym.get(row["symbol"])
            if not code:
                continue
            pct10, pct30 = _window_pcts(code, td)
            badge = pick_badge(pct10, pct30)
            if not badge:
                continue
            conn.execute(
                # COALESCE（2026-09-23 审查）：手动录入可显式写入 NULL，SQLite
                # 的 NULL||badge 仍为 NULL——不修则标注永不生效且幂等标记不落
                # 库，该行每轮重扫都重复消耗 tushare 接口
                "UPDATE screener_picks SET note=COALESCE(note,'')||?, "
                "updated_at=datetime('now','localtime') WHERE id=?",
                (badge, row["id"]),
            )
            annotated += 1
        conn.commit()
    if annotated:
        logger.info("redline_annotated date=%s count=%s", td_iso, annotated)
    return annotated
