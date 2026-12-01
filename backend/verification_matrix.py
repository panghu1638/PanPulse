"""03 核验矩阵 + 异动发现（2026-11-04，03 证据区重做子任务 4）。

回答「02 让参与的每条方向在四层证据上站不站得住」，矛盾证据前置；另给 02 未覆盖的异动方向。
规则于 2026-11-04 经用户确认预注册，
阈值写死为本模块常量，改动须另立任务。结论是**描述性核验**：不进评分、不入信号账本、不作买点。
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

RULE_VERSION = "2026-11-04"
NOTE = "描述性核验，不构成买点"

# §0 范围：02 作战计划自身档 ≥1（试错/可攻）
SCOPE_STATES = {"mainline": 2, "reflow": 1, "repair": 1}

# §2 板块层
BOARD_PCTILE_SUPPORT = 60
# §3 个股层
STOCK_MIN_FUND_COUNT = 5
STOCK_MIN_LEADERS = 2
STOCK_POS_SUPPORT = 0.50
STOCK_POS_OPPOSE = 0.35
LEADER_VOTES = 2
# §5 异动发现
ANOMALY_PCTILE = 85
ANOMALY_MIN_DAYS = 2
ANOMALY_LIMIT = 8

SUPPORT, NEUTRAL, OPPOSE, MISSING = "support", "neutral", "oppose", "missing"
_VERDICT_RANK = {"反证": 0, "存疑": 1, "成立": 2}

_CN_TZ = ZoneInfo("Asia/Shanghai")
_matrix_result_cache: dict[str, tuple[float, dict]] = {}
_matrix_result_cache_lock = threading.Lock()

# 板块→九类阵营（style_rotation._build_camp_distribution / tushare_client._CORE_INDUSTRY_GROUPS 的 key）
_SAME_NAME_SIDES = {"technology", "finance", "cyclical", "healthcare", "newenergy", "military", "auto"}
_FIXED_DEFENSE_CAMPS = {
    "电力": "electricity",
    "煤炭": "cyclical", "石油": "cyclical", "黄金": "cyclical",
    "银行": "finance", "保险": "finance",
    "消费": "consumption", "白酒": "consumption",
    "红利": None,  # 跨行业，九类无对应
}
_DYNAMIC_DEFENSE_CAMPS = {"消费防守": "consumption"}  # 避险防守/高股息防守 → 无对应


def camp_key_of(item: dict) -> str | None:
    side = str(item.get("side") or "")
    if side in _SAME_NAME_SIDES:
        return side
    if side == "defense":
        if item.get("is_dynamic"):
            return _DYNAMIC_DEFENSE_CAMPS.get(str(item.get("cluster") or ""))
        return _FIXED_DEFENSE_CAMPS.get(str(item.get("sector") or ""))
    return None


def _layer(status: str, basis: str) -> dict:
    return {"status": status, "basis": basis}


def _fmt(value) -> str:
    return "--" if value is None else f"{value:+.1f}" if isinstance(value, float) else str(value)


# ---------------- §1 风格层 ----------------

def judge_style(camp: dict | None) -> dict:
    if not camp:
        return _layer(MISSING, "映射不到九类阵营或阵营分布无数据")
    score, score_3d = camp.get("score"), camp.get("score_3d")
    basis = f"阵营 {camp.get('label') or camp.get('key') or ''} 当日 {_fmt(score)} · 3日均 {_fmt(score_3d)}"
    if score is None or score_3d is None:
        return _layer(NEUTRAL, basis)
    if score > 0 and score_3d > 0:
        return _layer(SUPPORT, basis)
    if score < 0 and score_3d < 0:
        return _layer(OPPOSE, basis)
    return _layer(NEUTRAL, basis)


# ---------------- §2 板块层 ----------------

def judge_board(item: dict | None) -> dict:
    if not item:
        return _layer(MISSING, "雷达快照无此板")
    pctile, today, five = item.get("score_pctile"), item.get("today_net_yi"), item.get("five_day_net_yi")
    basis = f"分位 {_fmt(pctile)} · 当日 {_fmt(today)}亿 · 5日 {_fmt(five)}亿 · {item.get('lifecycle') or '--'}"
    if item.get("lifecycle") == "retreat" or (
        today is not None and five is not None and today < 0 and five < 0
    ):
        return _layer(OPPOSE, basis)
    if (
        pctile is not None and pctile >= BOARD_PCTILE_SUPPORT
        and today is not None and today > 0 and five is not None and five > 0
    ):
        return _layer(SUPPORT, basis)
    return _layer(NEUTRAL, basis)


# ---------------- §3 个股层 ----------------

def judge_stock(archived: dict | None, leaders: dict | None) -> dict:
    if not archived:
        return _layer(MISSING, "该日无逐股资金归档")
    funds = [s.get("fund_net_yi") for s in archived.get("stocks") or [] if s.get("fund_net_yi") is not None]
    source = archived.get("fund_source") or "--"
    if len(funds) < STOCK_MIN_FUND_COUNT:
        return _layer(MISSING, f"有资金数据仅 {len(funds)} 只（<{STOCK_MIN_FUND_COUNT}，fund_source={source}）")
    valid = [row for row in (leaders or {}).get("leaders") or [] if row.get("ret_1d") is not None]
    if len(valid) < STOCK_MIN_LEADERS:
        return _layer(MISSING, f"有效龙头仅 {len(valid)} 只（<{STOCK_MIN_LEADERS}）")
    ratio = sum(1 for f in funds if f > 0) / len(funds)
    beat_hs300 = sum(1 for row in valid if (row.get("excess_hs300_1d") or 0) > 0)
    lag_board = sum(1 for row in valid if row.get("excess_board_1d") is not None and row["excess_board_1d"] < 0)
    basis = (
        f"资金正占比 {ratio * 100:.0f}%（{len(funds)} 只，fund_source={source}）· "
        f"龙头跑赢沪深300 {beat_hs300}/{len(valid)} · 跑输本板 {lag_board}/{len(valid)}"
    )
    if ratio < STOCK_POS_OPPOSE or lag_board >= LEADER_VOTES:
        return _layer(OPPOSE, basis)
    if ratio >= STOCK_POS_SUPPORT and beat_hs300 >= LEADER_VOTES:
        return _layer(SUPPORT, basis)
    return _layer(NEUTRAL, basis)


# ---------------- 数据层 ----------------

def judge_data(dates: dict, trade_date: str) -> dict:
    basis = " · ".join(f"{k} {v or '--'}" for k, v in dates.items())
    if not dates.get("radar") or not dates.get("camp") or not dates.get("workbench"):
        return _layer(MISSING, basis)
    mismatched = [k for k, v in dates.items() if v is not None and v != trade_date]
    if mismatched:
        return _layer(OPPOSE, f"{basis}（不同日：{','.join(mismatched)}）")
    return _layer(SUPPORT, basis)


# ---------------- §4 行结论 ----------------

def verdict(style: str, board: str, stock: str, data: str) -> str:
    if board == OPPOSE:
        return "反证"
    if style != SUPPORT and board != SUPPORT and OPPOSE in (style, board):
        return "反证"
    if board == SUPPORT and style == SUPPORT and data == SUPPORT and stock != OPPOSE:
        return "成立"
    return "存疑"


# ---------------- §5 异动发现 ----------------

def pick_anomalies(items: list[dict], in_scope_codes: set[str], limit: int = ANOMALY_LIMIT) -> list[dict]:
    import linkage_fund_radar

    picked = []
    for item in items:
        code = str(item.get("board_code") or "")
        name = str(item.get("sector") or "")
        if not code or code in in_scope_codes or linkage_fund_radar._is_statistical(name):
            continue
        pctile, today = item.get("score_pctile"), item.get("today_net_yi")
        days, five = item.get("consecutive_days") or 0, item.get("five_day_net_yi")
        if pctile is None or pctile < ANOMALY_PCTILE or today is None or today <= 0:
            continue
        if not (days >= ANOMALY_MIN_DAYS or (five is not None and five > 0)):
            continue
        continuity = f"连续 {days} 日" if days >= ANOMALY_MIN_DAYS else f"5日 {_fmt(five)}亿"
        picked.append({
            "sector": name, "board_code": code, "score_pctile": pctile,
            "today_net_yi": today, "five_day_net_yi": five, "consecutive_days": days,
            "reason": f"分位 {pctile} · 当日 {_fmt(today)}亿 · {continuity}",
        })
    picked.sort(key=lambda row: -row["score_pctile"])
    return picked[:limit]


# ---------------- 编排 ----------------

def _matrix_result_cache_ttl(trade_date: str, now: datetime | None = None) -> float:
    current = now or datetime.now(_CN_TZ)
    if trade_date != current.strftime("%Y-%m-%d"):
        return 6 * 3600
    return 3600 if current.strftime("%H%M") >= "1515" else 120


def build_verification_matrix(date_iso: str | None = None) -> dict:
    with _matrix_result_cache_lock:
        try:
            import tushare_client as tc

            compact_date = tc.resolve_trade_date(date_iso)
            resolved_date = (
                f"{compact_date[:4]}-{compact_date[4:6]}-{compact_date[6:8]}"
                if len(compact_date) == 8
                else None
            )
        except Exception:
            resolved_date = None

        entry = _matrix_result_cache.get(resolved_date) if resolved_date else None
        if entry and time.monotonic() - entry[0] < _matrix_result_cache_ttl(resolved_date):
            return entry[1]

        result = _build_verification_matrix_uncached(date_iso)
        if result.get("available") is True and not any(
            warning.get("code") == "SOURCE_FAILED" for warning in result.get("warnings") or []
        ):
            resolved_date = str(result.get("trade_date") or "")
            if resolved_date:
                ttl = _matrix_result_cache_ttl(resolved_date)
                _matrix_result_cache[resolved_date] = (time.monotonic(), result)
        return result


def _build_verification_matrix_uncached(date_iso: str | None = None) -> dict:
    import decision_engine
    import sector_history
    import sector_radar_scoring
    import stock_fund_archive
    import tushare_client as tc

    warnings: list[dict] = []
    try:
        workbench = decision_engine.get_decision_workbench(date_iso)
    except Exception:
        logger.warning("核验矩阵：判词工作台失败", exc_info=True)
        return {"trade_date": date_iso, "available": False, "rule_version": RULE_VERSION,
                "source_dates": {}, "warnings": [{"code": "SOURCE_FAILED", "message": "判词工作台不可用，无可核验方向"}],
                "rows": [], "anomalies": []}
    trade_date = str(workbench.get("trade_date") or date_iso or "")

    flow = None
    try:
        flow = tc.get_technology_flow_7d(trade_date, include_live_overlay=False)
    except Exception:
        logger.warning("核验矩阵：风格轮动失败", exc_info=True)
        warnings.append({"code": "SOURCE_FAILED", "message": "风格轮动（九类阵营）不可用，风格层缺数据"})

    snapshot = None
    try:
        snapshot = sector_history.get_close_snapshot(trade_date)
    except Exception:
        logger.warning("核验矩阵：雷达收盘档读取失败", exc_info=True)
    if not snapshot and flow:
        snapshot = flow.get("direct_sector_funds")
    if snapshot and snapshot.get("items"):
        snapshot = sector_radar_scoring.attach_score_pctile(snapshot)
    else:
        snapshot = None
        warnings.append({"code": "SOURCE_FAILED", "message": "雷达快照不可用，板块层缺数据"})

    camps = {str(c.get("key")): c for c in ((flow or {}).get("camp_distribution") or {}).get("camps") or []}
    radar_by_code = {str(i.get("board_code")): i for i in (snapshot or {}).get("items") or [] if i.get("board_code")}
    scope = [
        item for item in workbench.get("items") or []
        if item.get("decision_state") in SCOPE_STATES and item.get("board_code")
    ]

    rows = []
    archive_dates: set[str] = set()
    for item in scope:
        code = str(item["board_code"])
        radar_item = radar_by_code.get(code)
        camp_key = camp_key_of(radar_item) if radar_item else None
        archived = leaders = None
        try:
            archived = stock_fund_archive.get_archived_board_stocks(code, trade_date)
            leaders = stock_fund_archive.leader_relative_strength(code, trade_date) if archived else None
        except Exception:
            logger.warning("核验矩阵：逐股档读取失败 board=%s", code, exc_info=True)
        if archived:
            archive_dates.add(str(archived.get("trade_date") or ""))
        dates = {
            "workbench": trade_date,
            "radar": (snapshot or {}).get("trade_date"),
            "camp": (flow or {}).get("trade_date"),
            "stock_archive": archived.get("trade_date") if archived else None,
        }
        layers = {
            "style": judge_style(camps.get(camp_key) if camp_key else None),
            "board": judge_board(radar_item),
            "stock": judge_stock(archived, leaders),
            "data": judge_data(dates, trade_date),
        }
        rows.append({
            "sector": item.get("sector"),
            "board_code": code,
            "decision_state": item.get("decision_state"),
            "decision_label": item.get("decision_label"),
            "exec_tier": SCOPE_STATES[item["decision_state"]],
            "camp_key": camp_key,
            "score_pctile": radar_item.get("score_pctile") if radar_item else None,
            "layers": layers,
            "verdict": verdict(*(layers[k]["status"] for k in ("style", "board", "stock", "data"))),
            "note": NOTE,
        })
    rows.sort(key=lambda r: (
        _VERDICT_RANK[r["verdict"]], -r["exec_tier"],
        -(r["score_pctile"] if r["score_pctile"] is not None else -1),
    ))

    source_dates = {
        "workbench": trade_date,
        "radar": (snapshot or {}).get("trade_date"),
        "camp": (flow or {}).get("trade_date"),
        "stock_archive": next(iter(archive_dates)) if len(archive_dates) == 1 else None,
    }
    mismatched = [k for k, v in source_dates.items() if v and v != trade_date]
    if mismatched:
        warnings.append({
            "code": "DATA_DATE_MISMATCH",
            "message": f"数据源不同日：{', '.join(f'{k}={source_dates[k]}' for k in mismatched)}（交易日 {trade_date}）",
        })

    return {
        "trade_date": trade_date,
        "available": True,
        "rule_version": RULE_VERSION,
        "source_dates": source_dates,
        "warnings": warnings,
        "rows": rows,
        "anomalies": pick_anomalies(
            list(radar_by_code.values()), in_scope_codes={str(i["board_code"]) for i in scope},
        ),
    }
