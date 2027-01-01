"""席位显微镜：dragon_tiger_records 席位级原始明细的自由查询与人工跟踪。

与 hot_money 的关系（10-01-seat-scope 设计约定）：
- 统计口径全部**直接调用** hot_money 既有画像函数——席位名规范化
  （match_seat_config/seat_matches）、窗口载入（_load_window_records）、
  超额战绩（_daily_baseline + _performance）、风格（_style_metrics）、
  行为标签（behavior_label）。本模块不复制第二份口径；对照测试
  （tests/test_seat_scope.py）锁「同席位同窗口两路数字一致」。
- 全部读本地 dragon_tiger_* 表与 tracked_seats，零上游外呼；窗口终点取
  库内最新采集日（dragon_tiger_capture_log），不解析交易日历。
"""
from __future__ import annotations

import logging
from contextlib import closing

from db import get_conn
from maintenance import DRAGON_TIGER_KEEP_DAYS

import hot_money

logger = logging.getLogger("seat_scope")

DEFAULT_WINDOW_DAYS = 120
MAX_WINDOW_DAYS = DRAGON_TIGER_KEEP_DAYS  # 表保留期，随 maintenance 常量走
_MIN_QUERY_CHARS = 2
_SEARCH_RESULT_LIMIT = 20
_PROFILE_ACTIVITY_LIMIT = 30
_TRACKED_SEAT_ACTIVITY_LIMIT = 10
_TRACKED_TIMELINE_LIMIT = 40
_DEFAULT_RECENT_DAYS = 5

_SOURCE = "tushare_top_inst"
_SOURCE_LABEL = "Tushare top_list/top_inst 龙虎榜明细（本地按日落库）"

_NOTES = (
    "席位与游资名称为公开市场常用归因，不代表账户身份得到官方确认。",
    "龙虎榜只覆盖触发披露条件的个股：席位未上榜不等于没有动作。",
    "战绩为超额口径（减当日全部龙虎榜净买样本的平均表现），样本不足时不给胜率。",
)


def _ensure_tables() -> None:
    """tracked_seats 懒建表兜底（正式迁移在 db.init_db）；龙虎榜表归 hot_money。"""
    hot_money._ensure_tables()
    with closing(get_conn()) as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS tracked_seats (
                name     TEXT PRIMARY KEY,
                added_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
                note     TEXT DEFAULT ''
            )"""
        )
        conn.commit()


def _clean_days(days) -> int:
    try:
        value = int(days)
    except (TypeError, ValueError):
        return DEFAULT_WINDOW_DAYS
    return max(1, min(value, MAX_WINDOW_DAYS))


def _latest_capture_date() -> str | None:
    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT MAX(trade_date) AS latest FROM dragon_tiger_capture_log"
        ).fetchone()
    value = row["latest"] if row else None
    return str(value) if value else None


def _window_dates(end_iso: str, sessions: int) -> list[str]:
    """窗口定义与 hot_money._load_window_records 一致：采集账倒序 N 个交易日。"""
    with closing(get_conn()) as conn:
        rows = conn.execute(
            """SELECT trade_date FROM dragon_tiger_capture_log
               WHERE trade_date <= ? ORDER BY trade_date DESC LIMIT ?""",
            (end_iso, sessions),
        ).fetchall()
    return [str(row["trade_date"]) for row in rows]


def _window_block(requested: int, dates_desc: list[str]) -> dict:
    """请求窗口 vs 库内实际可用窗；不足时显性标注，不伪造满窗数据。"""
    ordered = sorted(dates_desc)
    available = len(ordered)
    capped = available < requested
    return {
        "requested_days": requested,
        "available_sessions": available,
        "from_date": ordered[0] if ordered else None,
        "to_date": ordered[-1] if ordered else None,
        "capped_by_data": capped,
        "note": (
            f"库内仅{available}个交易日（{ordered[0]}~{ordered[-1]}），不足请求窗口{requested}交易日"
            if capped and ordered else "库内暂无龙虎榜采集日" if capped else None
        ),
    }


def _tracked_names() -> set[str]:
    _ensure_tables()
    with closing(get_conn()) as conn:
        rows = conn.execute("SELECT name FROM tracked_seats").fetchall()
    return {str(row["name"]) for row in rows}


def _tracked_alias(seat: str, tracked: set[str], config: dict | None) -> str | None:
    """席位是否被跟踪，是则返回名单里的真实串：精确名优先，其次同一归因
    （归因席位=多营业部字符串，如「拉萨」各分支互为别名）。写路径（移除）
    必须用返回的真实串——用档案串会在别名场景 404 断闭环。"""
    if seat in tracked:
        return seat
    if config is None:
        return None
    for name in sorted(tracked):
        if hot_money.seat_matches(config, name):
            return name
    return None


def _is_tracked(seat: str, tracked: set[str], config: dict | None) -> bool:
    return _tracked_alias(seat, tracked, config) is not None


def _config_projection(config: dict | None) -> dict | None:
    if config is None:
        return None
    return {
        "key": config["key"],
        "name": config["name"],
        "tier": config["tier"],
        "confidence": config["confidence"],
        "note": config["note"],
    }


def _like_pattern(q: str) -> str:
    """LIKE 参数化 + 通配符转义：用户输入只做字面包含匹配，不注入不扩权。"""
    escaped = (
        q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    )
    return f"%{escaped}%"


def _direction(net_yi: float) -> str:
    if net_yi > 0:
        return "买入"
    if net_yi < 0:
        return "卖出"
    return "平衡"


def _rank_map(records: list[dict]) -> dict[tuple[str, str, str, str], dict[str, int]]:
    """(日期, 个股, 席位, 榜别) → 当日该股该榜买入/卖出金额排位（买几/卖几）。"""
    groups: dict[tuple[str, str, str], list[dict]] = {}
    for record in records:
        groups.setdefault(
            (record["trade_date"], record["ts_code"], record["period"]), [],
        ).append(record)
    ranks: dict[tuple[str, str, str, str], dict[str, int]] = {}
    for (date, code, period), rows in groups.items():
        buyers = sorted(
            (row for row in rows if (row["buy_yi"] or 0) > 0),
            key=lambda row: row["buy_yi"], reverse=True,
        )
        sellers = sorted(
            (row for row in rows if (row["sell_yi"] or 0) > 0),
            key=lambda row: row["sell_yi"], reverse=True,
        )
        for index, row in enumerate(buyers, start=1):
            ranks.setdefault((date, code, row["seat"], period), {})["buy_rank"] = index
        for index, row in enumerate(sellers, start=1):
            ranks.setdefault((date, code, row["seat"], period), {})["sell_rank"] = index
    return ranks


def _activity_entry(record: dict, rank: dict | None) -> dict:
    net = record["net_yi"] or 0.0
    rank = rank or {}
    return {
        "trade_date": record["trade_date"],
        "ts_code": record["ts_code"],
        "stock_name": record["stock_name"] or record["ts_code"],
        "industry": record["industry"] or "未分类",
        "seat": record["seat"],
        "period": record["period"],
        "direction": _direction(net),
        "behavior": hot_money.behavior_label(net, record.get("pct_chg")),
        "buy_yi": record["buy_yi"] or 0.0,
        "sell_yi": record["sell_yi"] or 0.0,
        "net_yi": net,
        "buy_rank": rank.get("buy_rank"),
        "sell_rank": rank.get("sell_rank"),
        "pct_chg": record.get("pct_chg"),
        "t1_pct": record.get("t1_pct"),
    }


def _sort_activities(records: list[dict]) -> list[dict]:
    return sorted(
        records,
        key=lambda item: (item["trade_date"], abs(item["net_yi"] or 0)),
        reverse=True,
    )


# ---------------- 席位搜索与档案（R1） ----------------

def search_seats(
    q: str, days: int = DEFAULT_WINDOW_DAYS, limit: int = _SEARCH_RESULT_LIMIT,
) -> dict:
    """席位名模糊匹配 → 候选列表（窗口内聚合统计 + 归因装饰 + 跟踪标记）。"""
    query = str(q or "").strip()
    clean_days = _clean_days(days)
    clean_limit = max(1, min(int(limit), 50))
    end_iso = _latest_capture_date()
    dates_desc = _window_dates(end_iso, clean_days) if end_iso else []
    window = _window_block(clean_days, dates_desc)
    if len(query) < _MIN_QUERY_CHARS:
        return {
            "q": query,
            "window": window,
            "candidates": [],
            "truncated": False,
            "source": _SOURCE,
            "source_label": _SOURCE_LABEL,
            "notes": [f"请输入至少{_MIN_QUERY_CHARS}个字符进行席位名模糊匹配。", *_NOTES],
        }

    tracked = _tracked_names()
    rows: list[dict] = []
    if dates_desc:
        placeholders = ",".join("?" for _ in dates_desc)
        with closing(get_conn()) as conn:
            raw_rows = conn.execute(
                f"""SELECT seat, trade_date, stock_name,
                           COUNT(*) AS record_count,
                           SUM(buy_yi) AS buy_yi,
                           SUM(sell_yi) AS sell_yi,
                           SUM(net_yi) AS net_yi
                    FROM dragon_tiger_records
                    WHERE seat LIKE ? ESCAPE '\\' AND trade_date IN ({placeholders})
                    GROUP BY seat, trade_date, stock_name""",
                (_like_pattern(query), *dates_desc),
            ).fetchall()
        grouped: dict[str, dict] = {}
        for row in raw_rows:
            if hot_money.is_st_stock(row["stock_name"]):
                continue
            seat_name = str(row["seat"])
            entry = grouped.setdefault(seat_name, {
                "seat": seat_name,
                "record_count": 0,
                "dates": set(),
                "buy_yi": 0.0,
                "sell_yi": 0.0,
                "net_yi": 0.0,
                "latest_trade_date": "",
            })
            entry["record_count"] += int(row["record_count"] or 0)
            trade_d = str(row["trade_date"])
            entry["dates"].add(trade_d)
            if trade_d > entry["latest_trade_date"]:
                entry["latest_trade_date"] = trade_d
            entry["buy_yi"] += float(row["buy_yi"] or 0.0)
            entry["sell_yi"] += float(row["sell_yi"] or 0.0)
            entry["net_yi"] += float(row["net_yi"] or 0.0)
        rows = [
            {
                "seat": entry["seat"],
                "record_count": entry["record_count"],
                "appearance_days": len(entry["dates"]),
                "total_buy_yi": round(entry["buy_yi"], 2),
                "total_sell_yi": round(entry["sell_yi"], 2),
                "total_net_yi": round(entry["net_yi"], 2),
                "latest_trade_date": entry["latest_trade_date"] or None,
            }
            for entry in sorted(
                grouped.values(),
                key=lambda item: (len(item["dates"]), item["latest_trade_date"]),
                reverse=True,
            )
        ]
    truncated = len(rows) > clean_limit
    candidates = []
    for row in rows[:clean_limit]:
        seat = str(row["seat"])
        config = hot_money.match_seat_config(seat)
        candidates.append({
            "seat": seat,
            "record_count": row["record_count"],
            "appearance_days": row["appearance_days"],
            "total_buy_yi": row["total_buy_yi"] or 0.0,
            "total_sell_yi": row["total_sell_yi"] or 0.0,
            "total_net_yi": row["total_net_yi"] or 0.0,
            "latest_trade_date": row["latest_trade_date"],
            "match": _config_projection(config),
            # 与档案同一跟踪口径（归因别名也算），列表「跟踪中」标记不与档案打架
            "tracked": _is_tracked(seat, tracked, config),
        })
    return {
        "q": query,
        "window": window,
        "candidates": candidates,
        "truncated": truncated,
        "source": _SOURCE,
        "source_label": _SOURCE_LABEL,
        "notes": list(_NOTES),
    }


def get_seat_profile(seat: str, days: int = DEFAULT_WINDOW_DAYS) -> dict:
    """席位档案：窗口统计（hot_money 画像口径）+ 出榜概况 + 近期动向。

    归因席位（命中 HOT_MONEY_SEATS patterns）按归因聚合、陌生席位按精确
    席位名聚合——与 build_seat_profiles 的 profiles / candidate_pool 两路
    完全同一套过滤与统计函数，对照测试锁一致。
    """
    seat = str(seat or "").strip()
    clean_days = _clean_days(days)
    config = hot_money.match_seat_config(seat)
    tracked = _tracked_names()
    tracked_alias = _tracked_alias(seat, tracked, config)

    end_iso = _latest_capture_date()
    records = hot_money._load_window_records(end_iso, clean_days) if end_iso else []
    dates_desc = _window_dates(end_iso, clean_days) if end_iso else []
    window = _window_block(clean_days, dates_desc)

    if config is not None:
        in_scope = [r for r in records if hot_money.seat_matches(config, r["seat"])]
    else:
        in_scope = [r for r in records if r["seat"] == seat]

    # —— 与 build_seat_profiles 同一聚合：当日榜过滤 → follow 累计 → 净买子集 ——
    follow_map: dict[tuple[str, str], float] = {}
    buys: list[dict] = []
    for record in in_scope:
        if record["period"] != "当日榜":
            continue
        net = record["net_yi"] or 0
        key = (record["trade_date"], record["ts_code"])
        follow_map[key] = follow_map.get(key, 0.0) + net
        if net > 0:
            buys.append(record)

    baseline = hot_money._daily_baseline(records)
    ordered_dates = sorted({record["trade_date"] for record in records})
    next_date = {
        value: ordered_dates[index + 1]
        for index, value in enumerate(ordered_dates[:-1])
    }
    profile = {
        **hot_money._performance(buys, baseline),
        **hot_money._style_metrics(buys, follow_map, next_date),
        "window_buy_count": len(buys),
    }

    ranks = _rank_map(records)
    activities = [
        _activity_entry(record, ranks.get(
            (record["trade_date"], record["ts_code"], record["seat"], record["period"]),
        ))
        for record in _sort_activities(in_scope)[:_PROFILE_ACTIVITY_LIMIT]
    ]
    return {
        "seat": seat,
        "match": _config_projection(config),
        "tracked": tracked_alias is not None,
        # 名单里真实被跟踪的串（归因别名场景 ≠ 档案串）：移除走它，避免 404 断闭环
        "tracked_name": tracked_alias,
        "window": window,
        "appearance": {
            "record_count": len(in_scope),
            "appearance_days": len({r["trade_date"] for r in in_scope}),
            "buy_stock_count": len({r["ts_code"] for r in buys}),
            "total_buy_yi": round(sum(r["buy_yi"] or 0 for r in in_scope), 2),
            "total_sell_yi": round(sum(r["sell_yi"] or 0 for r in in_scope), 2),
            "total_net_yi": round(sum(r["net_yi"] or 0 for r in in_scope), 2),
            "latest_trade_date": max(
                (r["trade_date"] for r in in_scope), default=None,
            ),
        },
        "profile": profile,
        "activities": activities,
        "source": _SOURCE,
        "source_label": _SOURCE_LABEL,
        "notes": list(_NOTES),
    }


# ---------------- 个股反查（R2） ----------------

def get_stock_seats(symbol: str, days: int = DEFAULT_WINDOW_DAYS) -> dict:
    """个股席位动向：窗口内每次上榜的席位明细 + 跟踪高亮 + 同票同日合力标注。

    合力口径与 hot_money._synergy_entries 的「当日榜净买」语义一致：同一
    上榜日 ≥2 个被跟踪席位净买入该股 → synergy=true（卖方席位不计数）。
    """
    import tushare_client as tc

    ts_code = tc.to_ts_code(symbol)
    clean_days = _clean_days(days)
    tracked = _tracked_names()

    end_iso = _latest_capture_date()
    dates_desc = _window_dates(end_iso, clean_days) if end_iso else []
    window = _window_block(clean_days, dates_desc)

    records: list[dict] = []
    if dates_desc:
        placeholders = ",".join("?" for _ in dates_desc)
        with closing(get_conn()) as conn:
            records = [
                dict(row) for row in conn.execute(
                    f"""SELECT * FROM dragon_tiger_records
                        WHERE ts_code = ? AND trade_date IN ({placeholders})
                        ORDER BY trade_date DESC""",
                    (ts_code, *dates_desc),
                ).fetchall()
            ]
    if not records:
        with closing(get_conn()) as conn:
            history = conn.execute(
                "SELECT 1 FROM dragon_tiger_records WHERE ts_code = ? LIMIT 1",
                (ts_code,),
            ).fetchone()
        return {
            "symbol": str(symbol),
            "ts_code": ts_code,
            "name": "",
            "available": False,
            "window": window,
            "tracked_seats": sorted(tracked),
            "days": [],
            "summary": {
                "list_day_count": 0,
                "tracked_appearance_count": 0,
                "synergy_day_count": 0,
            },
            "has_history": history is not None,
            "note": (
                "该股在请求窗口外的更早日期有上榜记录，扩大 days 可见" if history
                else "该股在库内无龙虎榜上榜记录"
            ),
            "source": _SOURCE,
            "source_label": _SOURCE_LABEL,
            "notes": list(_NOTES),
        }

    ranks = _rank_map(records)
    by_date: dict[str, list[dict]] = {}
    for record in records:
        by_date.setdefault(record["trade_date"], []).append(record)

    days_payload = []
    tracked_appearances = 0
    synergy_days = 0
    for date_value in sorted(by_date, reverse=True):
        day_records = by_date[date_value]
        tracked_buyers: list[str] = []
        seat_rows = []
        for record in _sort_activities(day_records):
            seat_rows.append({
                **_activity_entry(record, ranks.get(
                    (record["trade_date"], record["ts_code"],
                     record["seat"], record["period"]),
                )),
                "tracked": record["seat"] in tracked,
            })
            if record["seat"] in tracked:
                tracked_appearances += 1
                if (
                    record["period"] == "当日榜"
                    and (record["net_yi"] or 0) > 0
                    and record["seat"] not in tracked_buyers
                ):
                    tracked_buyers.append(record["seat"])
        synergy = len(tracked_buyers) >= 2
        if synergy:
            synergy_days += 1
        t1_pct = next(
            (record.get("t1_pct") for record in day_records
             if record.get("t1_pct") is not None),
            None,
        )
        days_payload.append({
            "trade_date": date_value,
            "reason": " / ".join(sorted({
                str(record.get("reason") or "")
                for record in day_records if record.get("reason")
            })),
            "pct_chg": day_records[0].get("pct_chg"),
            "t1_pct": t1_pct,
            "tracked": any(row["tracked"] for row in seat_rows),
            "synergy": synergy,
            "synergy_seats": tracked_buyers if synergy else [],
            "seats": seat_rows,
        })

    return {
        "symbol": str(symbol),
        "ts_code": ts_code,
        "name": str(records[0].get("stock_name") or ""),
        "available": True,
        "window": window,
        "tracked_seats": sorted(tracked),
        "days": days_payload,
        "summary": {
            "list_day_count": len(days_payload),
            "tracked_appearance_count": tracked_appearances,
            "synergy_day_count": synergy_days,
        },
        "has_history": True,
        "note": None,
        "source": _SOURCE,
        "source_label": _SOURCE_LABEL,
        "notes": list(_NOTES),
    }


# ---------------- 席位跟踪（R3，写走 require_local_write） ----------------

def get_tracked_seats_view(recent_days: int = _DEFAULT_RECENT_DAYS) -> dict:
    """跟踪席位聚合视图：近 N 交易日动向合并时间线（龙虎榜卡顶部速览）。"""
    clean_recent = max(1, min(int(recent_days), 30))
    tracked = _tracked_names()
    seat_rows: dict[str, dict] = {}
    with closing(get_conn()) as conn:
        for row in conn.execute(
            "SELECT name, note, added_at FROM tracked_seats ORDER BY added_at ASC, name ASC",
        ).fetchall():
            seat_rows[str(row["name"])] = {
                "name": str(row["name"]),
                "note": str(row["note"] or ""),
                "added_at": str(row["added_at"] or ""),
            }
    if not seat_rows:
        return {
            "seats": [],
            "recent_days": clean_recent,
            "recent_window": _window_block(clean_recent, []),
            "timeline": [],
            "source": _SOURCE,
            "source_label": _SOURCE_LABEL,
            "notes": ["尚未跟踪任何席位：在席位档案卡点「加入跟踪」即可。", *_NOTES],
        }

    end_iso = _latest_capture_date()
    recent_dates = _window_dates(end_iso, clean_recent) if end_iso else []
    records = (
        hot_money._load_window_records(end_iso, clean_recent) if end_iso else []
    )
    ranks = _rank_map(records)

    def entry_of(record: dict) -> dict:
        return _activity_entry(record, ranks.get(
            (record["trade_date"], record["ts_code"],
             record["seat"], record["period"]),
        ))

    matched = [record for record in records if record["seat"] in seat_rows]
    by_seat: dict[str, list[dict]] = {name: [] for name in seat_rows}
    for record in matched:
        by_seat[record["seat"]].append(record)
    for name, seat in seat_rows.items():
        seat_records = by_seat.get(name) or []
        seat["recent_record_count"] = len(seat_records)
        seat["latest_trade_date"] = max(
            (record["trade_date"] for record in seat_records), default=None,
        )
        seat["recent_net_yi"] = round(
            sum(record["net_yi"] or 0 for record in seat_records), 2,
        )
        seat["activities"] = [
            entry_of(record)
            for record in _sort_activities(seat_records)[:_TRACKED_SEAT_ACTIVITY_LIMIT]
        ]
    timeline = [
        entry_of(record)
        for record in _sort_activities(matched)[:_TRACKED_TIMELINE_LIMIT]
    ]
    return {
        "seats": list(seat_rows.values()),
        "recent_days": clean_recent,
        "recent_window": _window_block(clean_recent, recent_dates),
        "timeline": timeline,
        "source": _SOURCE,
        "source_label": _SOURCE_LABEL,
        "notes": list(_NOTES),
    }


def add_tracked_seat(name: str, note: str = "") -> dict:
    """加入/更新跟踪席位（幂等：重名只更新备注）。"""
    clean = str(name or "").strip()
    if not clean:
        raise ValueError("席位名不能为空")
    if len(clean) > 120:
        raise ValueError("席位名过长（最长120字符）")
    clean_note = str(note or "").strip()[:200]
    _ensure_tables()
    with closing(get_conn()) as conn:
        conn.execute(
            """INSERT INTO tracked_seats (name, note) VALUES (?, ?)
               ON CONFLICT(name) DO UPDATE SET note=excluded.note""",
            (clean, clean_note),
        )
        conn.commit()
        row = conn.execute(
            "SELECT name, note, added_at FROM tracked_seats WHERE name = ?",
            (clean,),
        ).fetchone()
    return {
        "name": str(row["name"]),
        "note": str(row["note"] or ""),
        "added_at": str(row["added_at"] or ""),
    }


def remove_tracked_seat(name: str) -> dict:
    """移出跟踪席位；不存在时抛 LookupError（路由层转 404）。"""
    clean = str(name or "").strip()
    _ensure_tables()
    with closing(get_conn()) as conn:
        cursor = conn.execute(
            "DELETE FROM tracked_seats WHERE name = ?", (clean,),
        )
        removed = cursor.rowcount or 0
        conn.commit()
    if not removed:
        raise LookupError("跟踪名单中没有该席位")
    return {"ok": True, "name": clean}
