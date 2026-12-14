"""竞价否决层：给次日交易建议卡加「淘股吧实证反指规则」的预警注记。

口径来源（2026-09-06 淘股吧年赛头部选手方法论，全部有原文出处）：
- 尾盘分歧转一致 → 次日不走加速就补跌（小七哥/来无影 +287%：「尾盘分歧
  转一致第二天不走加速就补跌，10次有8次」）——盘后从东财池终态可判定：
  当日开板≥1 次（分歧）且最后封板时间 ≥14:00（尾盘回封=转一致）；
- 消息驱动一字潮 ≠ 真承接（小七哥：「被动性高开，被消息面带出来的高开，
  并不是真的强承接的高开」；见山1999：「一字板量宽质弱，参与价值有限」）
  ——某题材当日一字板（首封=09:25）≥5 家且当日快讯正文提及该题材名
  → 次日慎接该题材。
- 家族竞价集体深低开 pass（小七哥：「板块集体低开9个点，10次只有1次能起
  来」）——属次日盘中决策信号，东财池 open_pct 只到当日，**本层不做**，
  留给竞价窗/盘中页后续接线。

定位：不出票、不改权限，只在 tomorrow_plan.veto_notes 上挂预警字符串，
由次日交易建议卡在「判定依据」下方条件渲染（空=不渲染）。表
auction_veto_signals 落库留档，供盘中页/回测后续取用。
"""
from __future__ import annotations

import json
import logging
from contextlib import closing
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from db import get_conn

logger = logging.getLogger(__name__)

LATE_REBOUND_TIME = "14:00"   # 尾盘回封判定线
LATE_REBOUND_MIN_OPENS = 1    # 当日开板≥1次=分歧
YIZI_TIME = "09:25"           # 一字板首封时间（集合竞价封死）
YIZI_WAVE_MIN = 5             # 同题材一字≥5家=一字潮
_NOTE_CAP = 6                 # 上卡条数上限

_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS auction_veto_signals (
  trade_date TEXT PRIMARY KEY,
  notes TEXT NOT NULL,
  payload TEXT NOT NULL,
  updated_at TEXT NOT NULL
)
"""


def late_rebound_stocks(pool: list[dict]) -> list[dict]:
    """尾盘分歧转一致票（纯函数，单测入口）。

    pool=当日 up 池终态 payload 列表：开板≥1（炸过=分歧）且最后封板
    ≥14:00（尾盘回封=转一致），按封板时间降序。
    """
    out = []
    for s in pool or []:
        opens = int(s.get("open_count") or 0)
        last_time = str(s.get("last_limit_time") or "")
        if opens >= LATE_REBOUND_MIN_OPENS and last_time >= LATE_REBOUND_TIME:
            out.append({
                "symbol": str(s.get("symbol") or ""),
                "name": str(s.get("name") or ""),
                "open_count": opens,
                "last_limit_time": last_time,
            })
    return sorted(out, key=lambda x: x["last_limit_time"], reverse=True)


def yizi_wave_families(pool: list[dict], news_text: str) -> list[dict]:
    """消息驱动一字潮题材（纯函数，单测入口）。

    同题材一字板（首封=09:25）≥YIZI_WAVE_MIN 家 → 一字潮；news_text 含
    题材名 → 标 news_driven（被动高开≠承接，慎接；未命中快讯的只提示
    「无消息对照」）。题材口径与 #18 同源（伞/属性概念回退行业）。
    """
    from limit_ladder_screener import _theme_of

    counts: dict[str, int] = {}
    for s in pool or []:
        first_time = str(s.get("first_limit_time") or "")
        if first_time and first_time <= YIZI_TIME:
            theme = _theme_of(s)
            if theme:
                counts[theme] = counts.get(theme, 0) + 1
    out = []
    for theme, n in sorted(counts.items(), key=lambda kv: -kv[1]):
        if n >= YIZI_WAVE_MIN:
            out.append({
                "theme": theme, "yizi_count": n,
                "news_driven": bool(news_text) and theme in news_text,
            })
    return out


def _pool_final(td_iso: str) -> list[dict] | None:
    """当日 up 池终态；缺档不补拉（否决层不制造数据，只读既有存档/接口）。"""
    try:
        from limit_pool_details import load_pool

        return load_pool(td_iso, "up") or []
    except Exception:
        logger.exception("auction_veto_pool_failed date=%s", td_iso)
        return None


def _news_text_for_date(td_iso: str) -> str:
    """指定交易日的一字潮消息对照文本（2026-12-09 L2 进化审 P0-3）。

    窗口：前一自然日 15:00 至 td_iso 15:05（北京时间），覆盖隔夜催化与当日
    早盘/盘中，严禁泄入 td_iso 之后的未来新闻；仅拼标题与板块片名，不拼长正文
    防裸子串把无关题材恒判为 news_driven。
    """
    try:
        import news_api

        tz = ZoneInfo("Asia/Shanghai")
        target_day = datetime.strptime(str(td_iso).strip()[:10], "%Y-%m-%d")
        cutoff_dt = target_day.replace(hour=15, minute=5, second=0, tzinfo=tz)
        start_dt = (target_day - timedelta(days=1)).replace(hour=15, minute=0, second=0, tzinfo=tz)
        cutoff_ms = cutoff_dt.timestamp() * 1000.0
        start_ms = start_dt.timestamp() * 1000.0

        items = news_api.history_snapshot(before_ms=cutoff_ms)
        parts: list[str] = []
        for item in items:
            ts = float(item.get("timestamp") or 0)
            if ts < start_ms or ts >= cutoff_ms:
                continue
            title = str(item.get("title") or "").strip()
            if title:
                parts.append(title)
            for hit in item.get("board_hits") or []:
                sector = str((hit or {}).get("sector") or "").strip()
                if sector:
                    parts.append(sector)
        return " ".join(parts)
    except Exception:
        return ""


def _news_text_today() -> str:
    """兼容旧调用名的薄包装：按北京时间今日查询。"""
    today = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")
    return _news_text_for_date(today)


def _final_state_ready(td_iso: str) -> bool:
    """池终态判定：非当日=历史终态直接算；当日须过 15:05（收盘+池落档）。"""
    today = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")
    if td_iso < today:
        return True
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    return now.hour > 15 or (now.hour == 15 and now.minute >= 5)


def build_veto_notes(td_iso: str) -> dict:
    """编排入口：读池+快讯 → 反指规则 → 落库留档 → {notes, late_rebound, yizi}。

    池缺失/未到终态时间 → notes 为空（建议卡不渲染），不抛异常不阻塞总览。
    """
    empty = {"notes": [], "late_rebound": [], "yizi": []}
    if not _final_state_ready(td_iso):
        return empty
    pool = _pool_final(td_iso)
    if pool is None:
        return empty

    late = late_rebound_stocks(pool)
    yizi = yizi_wave_families(pool, _news_text_for_date(td_iso))

    notes: list[str] = []
    if late:
        names = "、".join(f"{s['name']}({s['last_limit_time']}回封)" for s in late[:4])
        more = f"等{len(late)}只" if len(late) > 4 else ""
        notes.append(
            f"尾盘分歧转一致：{names}{more}——次日不开加速警惕补跌"
            f"（淘股吧实证10次8次）"
        )
    for fam in yizi:
        if fam["news_driven"]:
            notes.append(
                f"「{fam['theme']}」一字潮{fam['yizi_count']}家且当日快讯点名："
                f"消息驱动的被动高开≠承接，次日慎接"
            )
        else:
            notes.append(
                f"「{fam['theme']}」一字潮{fam['yizi_count']}家（快讯无对照）："
                f"量宽质弱，参与价值有限"
            )

    result = {"notes": notes[:_NOTE_CAP], "late_rebound": late, "yizi": yizi}
    try:
        with closing(get_conn()) as conn:
            conn.execute(_CREATE_SQL)
            conn.execute(
                """INSERT INTO auction_veto_signals (trade_date, notes, payload, updated_at)
                   VALUES (?, ?, ?, datetime('now','localtime'))
                   ON CONFLICT(trade_date) DO UPDATE SET
                     notes=excluded.notes, payload=excluded.payload,
                     updated_at=datetime('now','localtime')""",
                (td_iso, json.dumps(result["notes"], ensure_ascii=False),
                 json.dumps({"late_rebound": late, "yizi": yizi}, ensure_ascii=False)),
            )
            conn.commit()
    except Exception:
        logger.exception("auction_veto_persist_failed date=%s", td_iso)
    return result


def load_veto_notes(td_iso: str) -> list[str]:
    """读库版（总览重建/前端回看用）；无档返回空。"""
    try:
        with closing(get_conn()) as conn:
            conn.execute(_CREATE_SQL)
            row = conn.execute(
                "SELECT notes FROM auction_veto_signals WHERE trade_date=?",
                (td_iso,),
            ).fetchone()
        return json.loads(row["notes"]) if row and row["notes"] else []
    except Exception:
        return []


def attach_notes(td_iso: str) -> list[str]:
    """总览接线入口：反指规则注记 + 淘股吧大众持仓拥挤预警（可选）。

    任何环节失败都静默降级为已有注记——否决层不阻塞市场总览构建。
    """
    notes: list[str] = []
    try:
        notes = list(build_veto_notes(td_iso).get("notes") or [])
    except Exception:
        logger.exception("auction_veto_attach_failed date=%s", td_iso)
    try:
        import tgb_client

        crowd = tgb_client.crowding_note(td_iso)
        if crowd:
            notes.append(crowd)
    except Exception:
        pass
    return notes[:_NOTE_CAP]
