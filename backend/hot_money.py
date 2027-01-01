"""龙虎榜席位核验：按日落库、超额口径战绩、合力票与明日清单。

数据源为 Tushare top_list（股票维度）与 top_inst（席位维度），盘后由调度器
自动采集并增量回填历史；战绩统一使用相对当日全部龙虎榜净买样本的超额收益，
样本量不足时只给明细不给胜率。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import unicodedata
from contextlib import closing
from datetime import datetime
from threading import Lock
from zoneinfo import ZoneInfo

from cache_utils import SingleFlight, post_close_ttl
from db import get_conn
import scheduler_health  # P0-4：调度链健康账本（静默失败可观测）
from pyutil import scheduler_may_run


logger = logging.getLogger("hot_money")

_STATS_WINDOW_SESSIONS = 120
_BACKFILL_TARGET_SESSIONS = 250
_MIN_SAMPLES_FOR_WINRATE = 20
_MIN_SAMPLES_FOR_STYLE = 6
_CANDIDATE_MIN_BUYS = 10
_UNKNOWN_BIG_NET_YI = 0.5
_PUBLIC_CHANNEL_KEYWORDS = ("沪股通", "深股通", "港股通")
_OVERVIEW_CACHE_TTL_SECONDS = 120
_CAPTURE_PENDING_RETRY_SECONDS = 30 * 60
_CAPTURE_ERROR_RETRY_BASE_SECONDS = 5 * 60
_CAPTURE_ERROR_RETRY_MAX_SECONDS = 2 * 60 * 60
_OVERVIEW_CAPTURE_BUDGET = 2

_overview_cache: dict[str, tuple[float, dict]] = {}
_overview_cache_lock = Lock()
_overview_flight = SingleFlight()
_eval_exhausted_dates: set[tuple[str, str, str]] = set()
_eval_exhausted_lock = Lock()


def _invalidate_eval_exhausted(date_iso: str) -> None:
    with _eval_exhausted_lock:
        stale = [key for key in _eval_exhausted_dates if key[1] == date_iso]
        for key in stale:
            _eval_exhausted_dates.discard(key)

# 席位归因均为公开市场常用说法，不代表账户身份得到官方确认。
# tier 语义：一线游资/知名活跃/区域游资=跟踪游资；情绪观察=散户温度计（反指）；
# 反面观察=砸盘/割肉型反指席位（净买即风险信号，触发明日清单回避档，备注写明恶名出处+数据证据）；
# 量化观察/机构·量化观察=通道观察，不参与合力与明日清单的"游资"判断。
# 名单维护原则（2026-08 按近120交易日全量复核）：
# ①空榜/近空榜（章建平6天、呼家楼2天、小鳄鱼8/7后无上榜）移出，回归发现池按战绩自动浮现；
# ②T+1超额三段反复对比（120交易日切3段各40日）：三段全负（国信浙江互联网-1.8%/529样本）
# 或连续两段负且恶化（赵老哥+3.4→-6.8→-3.2、欢乐海岸+0.8→-1.2→-3.6且窗口净卖11.8亿）移出；
# ③席位迁移要跟（方新侠兴业陕西→联储陕西）；新晋热门按上榜天数+净买补充；
# ④反面观察=跟买长期负超额+公开恶名（砸盘/割肉/一日游），收录时备注必须同时给恶名出处与本地数据。
HOT_MONEY_SEATS = (
    {"key": "zuoshou-xinyi", "name": "作手新一", "patterns": ("南京太平南路",),
     "tier": "一线游资", "confidence": "高", "note": "按公开席位归因"},
    {"key": "zhang-mengzhu", "name": "章盟主", "patterns": ("上海长宁区江苏路", "上海江苏路"),
     "tier": "一线游资", "confidence": "高", "note": "按公开席位归因"},
    {"key": "taihuanlu", "name": "太华路", "patterns": ("西安太华路",),
     "tier": "一线游资", "confidence": "高", "note": "开源证券西安太华路，2026年窗口内净买第一的游资席位"},
    {"key": "fang-xinxia", "name": "方新侠", "patterns": ("联储证券股份有限公司陕西分公司", "兴业证券股份有限公司陕西分公司"),
     "tier": "一线游资", "confidence": "高", "note": "席位已由兴业陕西迁至联储陕西，旧席位保留兼容"},
    {"key": "ningbo-sangtianlu", "name": "宁波桑田路", "patterns": ("宁波桑田路",),
     "tier": "一线游资", "confidence": "高", "note": "宁波系代表席位，按营业部名称直取"},
    {"key": "zhichunlu", "name": "知春路", "patterns": ("北京知春路",),
     "tier": "知名活跃", "confidence": "高", "note": "国泰海通北京知春路，机构与游资混用的大通道"},
    {"key": "ge-weidong", "name": "葛卫东关联席位", "patterns": ("国泰海通证券股份有限公司上海分公司",),
     "tier": "知名活跃", "confidence": "中", "note": "营业部公开归因，非账户身份确认"},
    {"key": "hangzhou-shuguanglu", "name": "杭州曙光路", "patterns": ("杭州曙光路",),
     "tier": "知名活跃", "confidence": "高", "note": "平安证券杭州曙光路，杭州系活跃席位"},
    {"key": "ziyang-donglu", "name": "紫阳东路", "patterns": ("武汉紫阳东路",),
     "tier": "知名活跃", "confidence": "高", "note": "按营业部名称直取"},
    {"key": "yangjia", "name": "炒股养家关联席位", "patterns": ("华鑫证券有限责任公司上海宛平南路",),
     "tier": "知名活跃", "confidence": "高", "note": "按公开席位归因"},
    {"key": "chengdu-xi", "name": "成都系观察", "patterns": ("成都北一环路", "成都双庆路", "成都武成大街", "成都蜀金路", "成都交子大道", "成都万象南路", "成都东城根"),
     "tier": "区域游资", "confidence": "中", "note": "多席位合并观察，北一环路为当前主力席位"},
    {"key": "lasa-tuan", "name": "拉萨天团", "patterns": ("拉萨", "山南香曲东路", "昌都两江大道"),
     "tier": "情绪观察", "confidence": "高",
     "note": "东财散户通道群（拉萨/山南/昌都）=情绪温度计，霸榜多为纯散户票，反指参考"},
    # ---- 反面观察：净买即风险信号（砸盘/割肉/长期负超额），触发明日清单回避档 ----
    {"key": "rongchao", "name": "荣超商务中心", "patterns": ("益田路荣超商务中心",),
     "tier": "反面观察", "confidence": "高",
     "note": "散户圈称「A股第一割肉专家」，媒体称「游资少林寺」，超短一日游、一字板高位追顶专业户；近120日跟买T+1超额-1.03%（37样本）"},
    {"key": "chao-xin-yizu", "name": "炒新一族", "patterns": ("华泰证券股份有限公司上海武定路",),
     "tier": "反面观察", "confidence": "中",
     "note": "名号即打法：专炒新股次新高位，散户接力常被收割；近120日跟买超额-1.90%（22样本），持续跑输龙虎榜基线"},
    {"key": "luohu", "name": "罗湖商务中心", "patterns": ("深南东路罗湖商务中心",),
     "tier": "反面观察", "confidence": "中",
     "note": "平安证券老牌深圳超短（2017巅峰年上榜700+次），快进快出；近120日跟买超额-2.32%（27样本），全市场垫底"},
    {"key": "zhongguancun", "name": "中关村大街", "patterns": ("北京中关村大街",),
     "tier": "反面观察", "confidence": "中",
     "note": "宋庄系、竞价抢筹，市场归为一线，但近120日跟买超额-1.33%（72样本）——名气与战绩背离，反着看"},
    {"key": "citic-zhejiang", "name": "中信浙江分公司", "patterns": ("中信证券股份有限公司浙江分公司",),
     "tier": "反面观察", "confidence": "中",
     "note": "淘股吧归呼家楼体系「顶级节奏」，口碑好但近120日跟买超额-1.27%（79样本）——数据口径下是反指"},
    {"key": "guosen-shenzhen-net", "name": "国信深圳互联网", "patterns": ("国信证券股份有限公司深圳互联网分公司",),
     "tier": "反面观察", "confidence": "中",
     "note": "国信浙江互联网的兄弟通道，散户+量化混居；近120日跟买超额-0.65%（195样本）"},
    {"key": "zhao-laoge", "name": "赵老哥", "patterns": ("银河证券股份有限公司绍兴鲁迅中路",),
     "tier": "反面观察", "confidence": "中",
     "note": "大神级名号，但近120日跟买超额-2.23%（17样本）且连续两段恶化，当前周期反指有效；战绩回暖应移回一线"},
    {"key": "wenzhou-help", "name": "温州帮观察", "patterns": ("温州",),
     "tier": "反面观察", "confidence": "低",
     "note": "温州多席位杂串合并，一日游率24%；近120日跟买超额-0.97%（37样本）"},
    {"key": "quant-huaxin", "name": "华鑫量化通道观察", "patterns": ("华鑫证券",),
     "exclude_patterns": ("宛平南路",),
     "tier": "量化观察", "confidence": "中", "note": "华鑫多分支为量化通道常用，观察量化参与度"},
    {"key": "institution-only", "name": "机构专用观察", "patterns": ("机构专用",),
     "tier": "机构/量化观察", "confidence": "高", "note": "机构专用不等于量化席位"},
)

_TRACKED_HOT_TIERS = {"一线游资", "知名活跃", "区域游资"}


def _ensure_tables() -> None:
    with closing(get_conn()) as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS dragon_tiger_records (
                trade_date TEXT NOT NULL,
                ts_code    TEXT NOT NULL,
                stock_name TEXT DEFAULT '',
                industry   TEXT DEFAULT '',
                seat       TEXT NOT NULL,
                period     TEXT NOT NULL,
                buy_yi     REAL DEFAULT 0,
                sell_yi    REAL DEFAULT 0,
                net_yi     REAL DEFAULT 0,
                buy_rate   REAL,
                sell_rate  REAL,
                reason     TEXT DEFAULT '',
                pct_chg    REAL,
                t1_pct     REAL,
                t3_pct     REAL,
                captured_at TEXT DEFAULT (datetime('now','localtime')),
                PRIMARY KEY (trade_date, ts_code, seat, period)
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_dt_records_date ON dragon_tiger_records(trade_date)"
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS dragon_tiger_stocks (
                trade_date TEXT NOT NULL,
                ts_code    TEXT NOT NULL,
                name       TEXT DEFAULT '',
                close      REAL,
                pct_chg    REAL,
                turnover_rate REAL,
                amount_yi  REAL,
                l_buy_yi   REAL,
                l_sell_yi  REAL,
                net_amount_yi REAL,
                net_rate   REAL,
                float_ratio_pct REAL,
                reason     TEXT DEFAULT '',
                captured_at TEXT DEFAULT (datetime('now','localtime')),
                PRIMARY KEY (trade_date, ts_code)
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS dragon_tiger_capture_log (
                trade_date  TEXT PRIMARY KEY,
                record_count INTEGER DEFAULT 0,
                stock_count  INTEGER DEFAULT 0,
                captured_at TEXT DEFAULT (datetime('now','localtime'))
            )"""
        )
        # ts_code 索引：个股龙虎榜档案按股反查（get_stock_dragon_tiger），
        # 无索引时 records 13.9万行全表扫描
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_dt_records_code ON dragon_tiger_records(ts_code)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_dt_stocks_code ON dragon_tiger_stocks(ts_code)"
        )
        conn.execute(
            """CREATE INDEX IF NOT EXISTS idx_dt_records_repair_stock_name
               ON dragon_tiger_records(trade_date, ts_code)
               WHERE stock_name IS NULL
                  OR TRIM(COALESCE(stock_name, '')) = ''
                  OR TRIM(COALESCE(stock_name, '')) = TRIM(COALESCE(ts_code, ''))"""
        )
        # 历史采集曾因股票列表缺新股而把 stock_name 落成代码；仅修复空名/代码名，
        # 不覆盖已正常保存的名称，来源使用同日 top_list 落库的 dragon_tiger_stocks。
        conn.execute(
            """UPDATE dragon_tiger_records
               SET stock_name = (
                   SELECT s.name
                   FROM dragon_tiger_stocks AS s
                   WHERE s.trade_date = dragon_tiger_records.trade_date
                     AND s.ts_code = dragon_tiger_records.ts_code
                     AND TRIM(COALESCE(s.name, '')) != ''
               )
               WHERE (
                   stock_name IS NULL
                   OR TRIM(COALESCE(stock_name, '')) = ''
                   OR TRIM(COALESCE(stock_name, '')) = TRIM(COALESCE(ts_code, ''))
               )
               AND EXISTS (
                   SELECT 1
                   FROM dragon_tiger_stocks AS s
                   WHERE s.trade_date = dragon_tiger_records.trade_date
                     AND s.ts_code = dragon_tiger_records.ts_code
                     AND TRIM(COALESCE(s.name, '')) != ''
               )"""
        )
        conn.commit()


def _iso(compact: str) -> str:
    value = str(compact)
    return f"{value[:4]}-{value[4:6]}-{value[6:8]}" if len(value) == 8 else value


def _safe(value) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result else None  # filter NaN


_STOCK_CODE_PREFIXES = ("60", "68", "00", "30", "20", "90", "92", "43", "83", "87", "88")


def _is_stock_ts_code(code: str) -> bool:
    """龙虎榜源数据混有可转债异动榜（11/12开头），只保留沪深京股票。"""
    return str(code).split(".")[0][:2] in _STOCK_CODE_PREFIXES


def is_st_stock(name: str | None) -> bool:
    """判断个股简称是否为 ST / *ST / SST / S*ST（兼容全角与除权前缀 XD/XR/DR）。"""
    text = unicodedata.normalize("NFKC", str(name or "")).strip().upper()
    if text.startswith(("XD", "XR", "DR")):
        text = text[2:].lstrip()
    return text.startswith(("ST", "*ST", "S*ST", "SST"))


def _is_st_record(
    record: dict, stock_map: dict[tuple[str, str], dict] | None = None,
) -> bool:
    """判断龙虎榜席位记录是否属于 ST 股（同时核验席位行 stock_name 与同日股票表 name）。"""
    if is_st_stock(record.get("stock_name")):
        return True
    if stock_map:
        sm = stock_map.get((str(record.get("trade_date") or ""), str(record.get("ts_code") or "")))
        if sm and is_st_stock(sm.get("name")):
            return True
    return False


def seat_matches(config: dict, seat: str) -> bool:
    if not any(pattern in seat for pattern in config["patterns"]):
        return False
    return not any(pattern in seat for pattern in config.get("exclude_patterns", ()))


def match_seat_config(seat: str) -> dict | None:
    for config in HOT_MONEY_SEATS:
        if seat_matches(config, seat):
            return config
    return None


def _is_discoverable_unknown_seat(seat: str) -> bool:
    return (
        bool(seat)
        and match_seat_config(seat) is None
        and not any(keyword in seat for keyword in _PUBLIC_CHANNEL_KEYWORDS)
    )


def behavior_label(net_yi: float, pct_chg: float | None) -> str:
    if net_yi > 0:
        if pct_chg is not None and pct_chg >= 5:
            return "强势加仓"
        if pct_chg is not None and pct_chg < 0:
            return "分歧承接"
        return "净买入"
    if net_yi < 0:
        if pct_chg is not None and pct_chg >= 5:
            return "高位兑现"
        if pct_chg is not None and pct_chg < 0:
            return "风险撤退"
        return "净卖出"
    return "买卖平衡"


def captured_dates() -> set[str]:
    _ensure_tables()
    with closing(get_conn()) as conn:
        rows = conn.execute("SELECT trade_date FROM dragon_tiger_capture_log").fetchall()
    return {str(row["trade_date"]) for row in rows}


def capture_dragon_tiger_day(trade_date_compact: str) -> dict:
    """Fetch and persist one session's top_list + top_inst rows."""
    import tushare_client as tc

    _ensure_tables()
    date_iso = _iso(trade_date_compact)
    inst = tc.pro.top_inst(trade_date=trade_date_compact)
    stocks = tc.pro.top_list(trade_date=trade_date_compact)
    source_record_count = 0 if inst is None else len(inst)
    source_stock_count = 0 if stocks is None else len(stocks)
    if not source_record_count or not source_stock_count:
        return {
            "trade_date": date_iso,
            "status": "pending",
            "records": source_record_count,
            "stocks": source_stock_count,
        }

    daily = tc._get_stock_daily_frame(trade_date_compact)
    pct_by_code: dict[str, float | None] = {}
    if daily is not None and len(daily):
        pct_by_code = {
            str(row["ts_code"]): _safe(row.get("pct_chg")) for _, row in daily.iterrows()
        }
    stock_list = tc._get_stock_list()
    meta_by_code: dict[str, dict] = {}
    if stock_list is not None and len(stock_list):
        meta_by_code = {
            str(row["ts_code"]): {
                "name": str(row.get("name") or ""),
                "industry": str(row.get("industry") or ""),
            }
            for _, row in stock_list.iterrows()
        }

    grouped: dict[tuple, dict] = {}
    if inst is not None and len(inst):
        for _, row in inst.iterrows():
            code = str(row.get("ts_code") or "")
            seat = str(row.get("exalter") or "")
            if not code or not seat or not _is_stock_ts_code(code):
                continue
            reason = str(row.get("reason") or "")
            period = "3日榜" if "连续" in reason else "当日榜"
            item = grouped.setdefault((code, seat, period), {
                "buy": 0.0, "sell": 0.0, "buy_rate": None, "sell_rate": None, "reasons": set(),
            })
            item["buy"] = max(item["buy"], _safe(row.get("buy")) or 0.0)
            item["sell"] = max(item["sell"], _safe(row.get("sell")) or 0.0)
            for rate_key in ("buy_rate", "sell_rate"):
                rate = _safe(row.get(rate_key))
                if rate is not None:
                    item[rate_key] = max(item[rate_key] or 0.0, rate)
            if reason:
                item["reasons"].add(reason)

    stock_rows: dict[str, dict] = {}
    if stocks is not None and len(stocks):
        for _, row in stocks.iterrows():
            code = str(row.get("ts_code") or "")
            if not code or not _is_stock_ts_code(code):
                continue
            float_value = _safe(row.get("float_values"))
            if float_value is not None and 0 < float_value < 1e7:
                float_value *= 1e4  # 万元口径归一到元
            net_amount = _safe(row.get("net_amount"))
            entry = stock_rows.setdefault(code, {
                "name": str(row.get("name") or ""),
                "close": _safe(row.get("close")),
                "pct_chg": _safe(row.get("pct_change")),
                "turnover_rate": _safe(row.get("turnover_rate")),
                "amount": 0.0, "l_buy": 0.0, "l_sell": 0.0, "net_amount": None,
                "net_rate": None, "float_value": float_value, "reasons": set(),
            })
            entry["amount"] = max(entry["amount"], _safe(row.get("amount")) or 0.0)
            entry["l_buy"] = max(entry["l_buy"], _safe(row.get("l_buy")) or 0.0)
            entry["l_sell"] = max(entry["l_sell"], _safe(row.get("l_sell")) or 0.0)
            if net_amount is not None:
                current = entry["net_amount"]
                entry["net_amount"] = net_amount if current is None else (
                    net_amount if abs(net_amount) > abs(current) else current
                )
            net_rate = _safe(row.get("net_rate"))
            if net_rate is not None:
                entry["net_rate"] = net_rate if entry["net_rate"] is None else max(entry["net_rate"], net_rate)
            reason = str(row.get("reason") or "")
            if reason:
                entry["reasons"].add(reason)

    if not grouped or not stock_rows:
        return {
            "trade_date": date_iso,
            "status": "pending",
            "records": len(grouped),
            "stocks": len(stock_rows),
        }

    with closing(get_conn()) as conn:
        for (code, seat, period), item in grouped.items():
            meta = meta_by_code.get(code, {})
            net_yi = round((item["buy"] - item["sell"]) / 1e8, 2)
            conn.execute(
                """INSERT INTO dragon_tiger_records
                   (trade_date, ts_code, stock_name, industry, seat, period,
                    buy_yi, sell_yi, net_yi, buy_rate, sell_rate, reason, pct_chg)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(trade_date, ts_code, seat, period) DO UPDATE SET
                     stock_name=excluded.stock_name, industry=excluded.industry,
                     buy_yi=excluded.buy_yi, sell_yi=excluded.sell_yi, net_yi=excluded.net_yi,
                     buy_rate=excluded.buy_rate, sell_rate=excluded.sell_rate,
                     reason=excluded.reason, pct_chg=excluded.pct_chg,
                     captured_at=datetime('now','localtime')""",
                (
                    date_iso, code,
                    stock_rows.get(code, {}).get("name") or meta.get("name") or code,
                    meta.get("industry") or "未分类",
                    seat, period,
                    round(item["buy"] / 1e8, 2), round(item["sell"] / 1e8, 2), net_yi,
                    item["buy_rate"], item["sell_rate"],
                    " / ".join(sorted(item["reasons"])), pct_by_code.get(code),
                ),
            )
        for code, entry in stock_rows.items():
            net_amount_yi = (
                round(entry["net_amount"] / 1e8, 2) if entry["net_amount"] is not None else None
            )
            float_ratio = (
                round(entry["net_amount"] / entry["float_value"] * 100, 3)
                if entry["net_amount"] is not None and entry["float_value"]
                else None
            )
            conn.execute(
                """INSERT INTO dragon_tiger_stocks
                   (trade_date, ts_code, name, close, pct_chg, turnover_rate, amount_yi,
                    l_buy_yi, l_sell_yi, net_amount_yi, net_rate, float_ratio_pct, reason)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(trade_date, ts_code) DO UPDATE SET
                     name=excluded.name, close=excluded.close, pct_chg=excluded.pct_chg,
                     turnover_rate=excluded.turnover_rate, amount_yi=excluded.amount_yi,
                     l_buy_yi=excluded.l_buy_yi, l_sell_yi=excluded.l_sell_yi,
                     net_amount_yi=excluded.net_amount_yi, net_rate=excluded.net_rate,
                     float_ratio_pct=excluded.float_ratio_pct, reason=excluded.reason,
                     captured_at=datetime('now','localtime')""",
                (
                    date_iso, code, entry["name"], entry["close"], entry["pct_chg"],
                    entry["turnover_rate"],
                    round(entry["amount"] / 1e8, 2) if entry["amount"] else None,
                    round(entry["l_buy"] / 1e8, 2), round(entry["l_sell"] / 1e8, 2),
                    net_amount_yi, entry["net_rate"], float_ratio,
                    " / ".join(sorted(entry["reasons"])),
                ),
            )
        conn.execute(
            """INSERT INTO dragon_tiger_capture_log (trade_date, record_count, stock_count)
               VALUES (?,?,?)
               ON CONFLICT(trade_date) DO UPDATE SET
                 record_count=excluded.record_count, stock_count=excluded.stock_count,
                 captured_at=datetime('now','localtime')""",
            (date_iso, len(grouped), len(stock_rows)),
        )
        conn.commit()
    _invalidate_eval_exhausted(date_iso)
    _clear_overview_cache(date_iso)
    return {
        "trade_date": date_iso,
        "status": "ready",
        "records": len(grouped),
        "stocks": len(stock_rows),
    }


def _frame_to_bar_map(frame) -> dict[str, dict]:
    if frame is None or not len(frame):
        return {}
    cols = set(frame.columns)
    codes = frame["ts_code"].tolist()
    n = len(codes)
    opens = frame["open"].tolist() if "open" in cols else [None] * n
    pre_closes = frame["pre_close"].tolist() if "pre_close" in cols else [None] * n
    pcts = frame["pct_chg"].tolist() if "pct_chg" in cols else [None] * n
    closes = frame["close"].tolist() if "close" in cols else [None] * n
    highs = frame["high"].tolist() if "high" in cols else [None] * n
    lows = frame["low"].tolist() if "low" in cols else [None] * n
    return {
        str(code): {
            "open": _safe(op),
            "pre_close": _safe(pc),
            "pct_chg": _safe(pct),
            "close": _safe(cl),
            "high": _safe(hi),
            "low": _safe(lo),
        }
        for code, op, pc, pct, cl, hi, lo in zip(
            codes, opens, pre_closes, pcts, closes, highs, lows,
        )
    }


def _db_file_key(conn) -> str:
    """获取当前 SQLite 物理文件路径；内存库返回空串以禁用跨调用穷尽缓存。"""
    try:
        row = conn.execute("PRAGMA database_list").fetchone()
        return str(row[2] or "") if row else ""
    except Exception:
        return ""


def evaluate_pending_returns(max_dates: int = 40) -> int:
    """Fill t1/t3 returns for record dates whose future sessions are published.

    2026-12-22 L2 进化审修复：
    1. 仅查询并更新真正缺值的 ts_code，避免停牌/无日K 历史日反复重写占满写锁；
    2. 未来 3 个交易日全市场日K 齐全却无新值可填的历史日按 (db_path, date_iso, '*') 记穷尽，
       未满 3 日按 (db_path, date_iso, latest_iso) 记账，新交易日发布自动解除。
    """
    import tushare_client as tc

    _ensure_tables()
    latest_compact = tc.resolve_trade_date(None)
    latest_iso = _iso(latest_compact)
    open_dates = [_iso(d) for d in tc._recent_trade_dates(latest_compact, 320)]
    position = {value: index for index, value in enumerate(open_dates)}
    with closing(get_conn()) as conn:
        db_key = _db_file_key(conn)
        pending = [
            str(row["trade_date"]) for row in conn.execute(
                """SELECT DISTINCT trade_date FROM dragon_tiger_records
                   WHERE t1_pct IS NULL OR t3_pct IS NULL
                   ORDER BY trade_date DESC LIMIT ?""",
                (max_dates,),
            ).fetchall()
        ]
    updated = 0
    for date_iso in pending:
        index = position.get(date_iso)
        if index is None or index + 1 >= len(open_dates):
            continue
        if db_key:
            with _eval_exhausted_lock:
                if (
                    (db_key, date_iso, "*") in _eval_exhausted_dates
                    or (db_key, date_iso, latest_iso) in _eval_exhausted_dates
                ):
                    continue
        future = open_dates[index + 1:index + 4]
        frames = [
            _frame_to_bar_map(tc._get_stock_daily_frame(future_iso.replace("-", "")))
            for future_iso in future
        ]
        if not frames or not frames[0]:
            continue
        bar1_map = frames[0]
        day_record_updated = 0
        with closing(get_conn()) as conn:
            rec_missing = {
                str(row["ts_code"]): (bool(row["need_t1"]), bool(row["need_t3"]))
                for row in conn.execute(
                    """SELECT ts_code,
                              MAX(CASE WHEN t1_pct IS NULL THEN 1 ELSE 0 END) AS need_t1,
                              MAX(CASE WHEN t3_pct IS NULL THEN 1 ELSE 0 END) AS need_t3
                       FROM dragon_tiger_records
                       WHERE trade_date=? AND (t1_pct IS NULL OR t3_pct IS NULL)
                       GROUP BY ts_code""",
                    (date_iso,),
                ).fetchall()
            }
            for code, (need_t1, need_t3) in rec_missing.items():
                b1 = bar1_map.get(code)
                t1 = b1.get("pct_chg") if b1 else None
                t3 = None
                if need_t3:
                    compound = 1.0
                    steps = 0
                    for bmap in frames:
                        b = bmap.get(code)
                        pct = b.get("pct_chg") if b else None
                        if pct is None:
                            break
                        compound *= 1 + pct / 100
                        steps += 1
                    t3 = round((compound - 1) * 100, 2) if steps == 3 else None
                if (need_t1 and t1 is not None) or (need_t3 and t3 is not None):
                    conn.execute(
                        """UPDATE dragon_tiger_records
                           SET t1_pct=COALESCE(t1_pct, ?), t3_pct=COALESCE(t3_pct, ?)
                           WHERE trade_date=? AND ts_code=? AND (t1_pct IS NULL OR t3_pct IS NULL)""",
                        (t1, t3, date_iso, code),
                    )
                    day_record_updated += 1
            if day_record_updated:
                conn.commit()
        updated += day_record_updated
        if db_key and rec_missing and day_record_updated == 0:
            full_three_days = len(future) >= 3 and all(len(bmap) >= 4000 for bmap in frames)
            sentinel = "*" if full_three_days else latest_iso
            with _eval_exhausted_lock:
                _eval_exhausted_dates.add((db_key, date_iso, sentinel))
    return updated


_capture_next_attempt: dict[str, float] = {}
_capture_error_counts: dict[str, int] = {}
_capture_last_errors: dict[str, str] = {}
_capture_last_attempt_at: dict[str, str] = {}
_capture_inflight: set[str] = set()
_capture_state_lock = Lock()


def _clear_overview_cache(date_iso: str) -> None:
    with _overview_cache_lock:
        for key in [key for key in _overview_cache if key.startswith(f"{date_iso}:")]:
            _overview_cache.pop(key, None)


def _capture_with_backoff(compact: str, force: bool = False) -> tuple[bool, bool]:
    """Return (captured, attempted); pending data is retried indefinitely."""
    date_iso = _iso(compact)
    now = time.monotonic()
    with _capture_state_lock:
        if date_iso in _capture_inflight:
            return False, False
        if not force and now < _capture_next_attempt.get(date_iso, 0.0):
            return False, False
        _capture_inflight.add(date_iso)
        _capture_last_attempt_at[date_iso] = datetime.now(
            ZoneInfo("Asia/Shanghai"),
        ).isoformat(timespec="seconds")
    try:
        result = capture_dragon_tiger_day(compact)
        captured = result.get("status") == "ready"
        with _capture_state_lock:
            if captured:
                _capture_next_attempt.pop(date_iso, None)
                _capture_error_counts.pop(date_iso, None)
                _capture_last_errors.pop(date_iso, None)
            else:
                _capture_next_attempt[date_iso] = (
                    time.monotonic() + _CAPTURE_PENDING_RETRY_SECONDS
                )
                _capture_error_counts.pop(date_iso, None)
                _capture_last_errors.pop(date_iso, None)
        _clear_overview_cache(date_iso)
        if captured:
            logger.info(
                "dragon_tiger_captured date=%s records=%s stocks=%s",
                date_iso, result["records"], result["stocks"],
            )
        else:
            logger.info(
                "dragon_tiger_pending date=%s records=%s stocks=%s",
                date_iso, result["records"], result["stocks"],
            )
        return captured, True
    except Exception as exc:
        with _capture_state_lock:
            failures = _capture_error_counts.get(date_iso, 0) + 1
            _capture_error_counts[date_iso] = failures
            _capture_last_errors[date_iso] = type(exc).__name__
            delay = min(
                _CAPTURE_ERROR_RETRY_BASE_SECONDS * (2 ** (failures - 1)),
                _CAPTURE_ERROR_RETRY_MAX_SECONDS,
            )
            _capture_next_attempt[date_iso] = time.monotonic() + delay
        _clear_overview_cache(date_iso)
        logger.exception("dragon_tiger_capture_failed date=%s", date_iso)
        return False, True
    finally:
        with _capture_state_lock:
            _capture_inflight.discard(date_iso)


def build_capture_status(trade_date: str, done: set[str] | None = None) -> dict:
    """Describe whether the requested session is complete, pending, stale, or failed."""
    import tushare_client as tc

    captured = captured_dates() if done is None else done
    latest_captured = max(captured) if captured else None
    latest_trade_date = _iso(tc.resolve_trade_date(None))
    with _capture_state_lock:
        last_error = _capture_last_errors.get(trade_date)
        last_attempt_at = _capture_last_attempt_at.get(trade_date)
        next_attempt = _capture_next_attempt.get(trade_date)
    if trade_date in captured:
        state = "ready"
        message = f"{trade_date} 龙虎榜已完整落库"
    elif last_error:
        state = "error"
        message = "本次龙虎榜核验失败，系统将自动重试"
    elif trade_date < latest_trade_date:
        state = "stale"
        message = "该交易日龙虎榜尚未完整落库"
    else:
        state = "pending"
        message = "今日龙虎榜等待完整披露，系统将自动重试"
    retry_after = None
    if state != "ready" and next_attempt is not None:
        retry_after = max(0, int(next_attempt - time.monotonic()))
    return {
        "state": state,
        "requested_date": trade_date,
        "latest_captured_date": latest_captured,
        "last_attempt_at": last_attempt_at,
        "retry_after_seconds": retry_after,
        "message": message,
    }


def backfill_missing_days(batch: int = 12) -> int:
    """Attempt up to `batch` uncaptured recent sessions, newest first."""
    import tushare_client as tc

    latest_compact = tc.resolve_trade_date(None)
    targets = tc._recent_trade_dates(latest_compact, _BACKFILL_TARGET_SESSIONS)
    done = captured_dates()
    filled = 0
    attempted = 0
    for compact in reversed(targets):
        if attempted >= batch:
            break
        if _iso(compact) in done:
            continue
        captured, did_attempt = _capture_with_backoff(compact)
        if did_attempt:
            attempted += 1
        if captured:
            filled += 1
        if did_attempt:
            time.sleep(0.25)
    return filled


def _scheduler_may_run(now: datetime) -> bool:
    return scheduler_may_run(now, 16 * 60)


def _dragon_tiger_eval_watermark() -> tuple[str, int, str]:
    import tushare_client as tc

    # force=True 防止 600s resolve 缓存掩盖盘后刚发布的新交易日日K
    latest_compact = tc.resolve_trade_date(None, force=True) or ""
    done = captured_dates()
    latest_captured = max(done) if done else ""
    return (latest_compact, len(done), latest_captured)


async def run_dragon_tiger_scheduler(stop_event: asyncio.Event) -> None:
    """盘后自动采集当日榜单、增量回填历史并补录 T+1/T+3 收益。"""
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=25)
        return
    except asyncio.TimeoutError:
        pass
    last_eval_watermark: tuple[str, int, str] = ("", -1, "")
    while not stop_event.is_set():
        try:
            now = datetime.now(ZoneInfo("Asia/Shanghai"))
            if _scheduler_may_run(now):
                filled = await asyncio.to_thread(backfill_missing_days, 12)
                watermark = await asyncio.to_thread(_dragon_tiger_eval_watermark)
                if filled or watermark != last_eval_watermark:
                    evaluated = await asyncio.to_thread(evaluate_pending_returns, 40)
                    watch_recorded = await asyncio.to_thread(backfill_watch_signals, 5)
                    watch_evaluated = await asyncio.to_thread(evaluate_watch_signals)
                    if not filled and evaluated == 0 and watch_evaluated == 0:
                        last_eval_watermark = watermark
                    if filled or evaluated or watch_recorded or watch_evaluated:
                        logger.info(
                            "dragon_tiger_scheduler filled=%s evaluated=%s watch_recorded=%s watch_evaluated=%s",
                            filled, evaluated, watch_recorded, watch_evaluated,
                        )
                await asyncio.to_thread(scheduler_health.record_success, "dragon_tiger")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("dragon_tiger_scheduler_failed")
            await asyncio.to_thread(scheduler_health.record_failure, "dragon_tiger", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=300)
        except asyncio.TimeoutError:
            continue


# ---------------- 战绩与画像 ----------------

def _load_window_records(end_iso: str, sessions: int) -> list[dict]:
    _ensure_tables()
    with closing(get_conn()) as conn:
        dates = [
            str(row["trade_date"]) for row in conn.execute(
                """SELECT trade_date FROM dragon_tiger_capture_log
                   WHERE trade_date <= ? ORDER BY trade_date DESC LIMIT ?""",
                (end_iso, sessions),
            ).fetchall()
        ]
        if not dates:
            return []
        placeholders = ",".join("?" for _ in dates)
        rows = conn.execute(
            f"""SELECT * FROM dragon_tiger_records
                WHERE trade_date IN ({placeholders})""",
            dates,
        ).fetchall()
    return [dict(row) for row in rows if not is_st_stock(row["stock_name"])]


def _daily_baseline(records: list[dict]) -> dict[str, float]:
    """每日基准=当日全部龙虎榜净买个股（去重）的平均 T+1 涨幅。"""
    per_date: dict[str, dict[str, float]] = {}
    for record in records:
        if record["period"] != "当日榜" or (record["net_yi"] or 0) <= 0:
            continue
        t1 = record.get("t1_pct")
        if t1 is None:
            continue
        per_date.setdefault(record["trade_date"], {})[record["ts_code"]] = t1
    return {
        date: round(sum(values.values()) / len(values), 3)
        for date, values in per_date.items() if values
    }


def _style_metrics(buys: list[dict], follow_map: dict[tuple[str, str], float], next_date: dict[str, str]) -> dict:
    """一日游/锁仓画像：看买入后下一个已采集交易日同席位对同股的动作。"""
    eligible = trips = continuations = 0
    for buy in buys:
        following = next_date.get(buy["trade_date"])
        if following is None:
            continue
        follow_net = follow_map.get((following, buy["ts_code"]))
        eligible += 1
        if follow_net is None:
            continue
        if follow_net < 0:
            trips += 1
        elif follow_net > 0:
            continuations += 1
    trip_rate = round(trips / eligible * 100, 1) if eligible else None
    continuation_rate = round(continuations / eligible * 100, 1) if eligible else None
    if eligible < _MIN_SAMPLES_FOR_STYLE:
        style, style_label = "unknown", "样本不足"
    elif trips / eligible >= 0.5:
        style, style_label = "one_day_trip", "一日游为主"
    elif continuations / eligible >= 0.4:
        style, style_label = "lockup", "锁仓加仓"
    else:
        style, style_label = "mixed", "混合风格"
    return {
        "eligible_follows": eligible,
        "one_day_trip_rate": trip_rate,
        "continuation_rate": continuation_rate,
        "style": style,
        "style_label": style_label,
    }


def _performance(buys: list[dict], baseline: dict[str, float]) -> dict:
    """超额口径战绩：减去当日全部龙虎榜净买样本的平均 T+1 表现。"""
    t1_excesses = []
    t3_excesses = []
    for buy in buys:
        base = baseline.get(buy["trade_date"])
        if base is None:
            continue
        if buy.get("t1_pct") is not None:
            t1_excesses.append(buy["t1_pct"] - base)
        if buy.get("t3_pct") is not None:
            t3_excesses.append(buy["t3_pct"] - base * 3)
    sample = len(t1_excesses)
    win_rate = (
        round(sum(1 for value in t1_excesses if value > 0) / sample * 100, 1)
        if sample >= _MIN_SAMPLES_FOR_WINRATE else None
    )
    return {
        "sample_count": sample,
        "avg_t1_excess_pct": round(sum(t1_excesses) / sample, 2) if sample else None,
        "t1_win_rate_pct": win_rate,
        "win_rate_note": None if win_rate is not None else (
            f"样本{sample}次，不足{_MIN_SAMPLES_FOR_WINRATE}次不给胜率" if sample else "暂无已评估样本"
        ),
        "avg_t3_excess_pct": (
            round(sum(t3_excesses) / len(t3_excesses), 2) if t3_excesses else None
        ),
    }


def build_seat_profiles(end_iso: str) -> dict:
    """窗口内每个追踪席位的超额战绩与风格画像，附陌生席位候选池。"""
    records = _load_window_records(end_iso, _STATS_WINDOW_SESSIONS)
    baseline = _daily_baseline(records)
    day_buys = [
        record for record in records
        if record["period"] == "当日榜" and (record["net_yi"] or 0) > 0
    ]
    ordered_dates = sorted({record["trade_date"] for record in records})
    next_date = {
        value: ordered_dates[index + 1]
        for index, value in enumerate(ordered_dates[:-1])
    }

    profiles: dict[str, dict] = {}
    config_by_seat_cache: dict[str, dict | None] = {}

    def config_of(seat: str) -> dict | None:
        if seat not in config_by_seat_cache:
            config_by_seat_cache[seat] = match_seat_config(seat)
        return config_by_seat_cache[seat]

    follow_by_config: dict[str, dict[tuple[str, str], float]] = {}
    buys_by_config: dict[str, list[dict]] = {}
    unknown_buys: dict[str, list[dict]] = {}
    unknown_dates: dict[str, set[str]] = {}
    for record in records:
        config = config_of(record["seat"])
        if config is None:
            if record["period"] != "当日榜" or not _is_discoverable_unknown_seat(record["seat"]):
                continue
            unknown_dates.setdefault(record["seat"], set()).add(record["trade_date"])
            if (record["net_yi"] or 0) > 0:
                unknown_buys.setdefault(record["seat"], []).append(record)
            continue
        if record["period"] != "当日榜":
            continue
        net = record["net_yi"] or 0
        follow_by_config.setdefault(config["key"], {})
        key = (record["trade_date"], record["ts_code"])
        follow_by_config[config["key"]][key] = follow_by_config[config["key"]].get(key, 0.0) + net
        if net > 0:
            buys_by_config.setdefault(config["key"], []).append(record)

    for config in HOT_MONEY_SEATS:
        buys = buys_by_config.get(config["key"], [])
        profiles[config["key"]] = {
            **_performance(buys, baseline),
            **_style_metrics(buys, follow_by_config.get(config["key"], {}), next_date),
            "window_buy_count": len(buys),
        }

    candidates = []
    for seat, buys in unknown_buys.items():
        if len(buys) < _CANDIDATE_MIN_BUYS:
            continue
        performance = _performance(buys, baseline)
        if performance["avg_t1_excess_pct"] is None:
            continue
        sample = performance["sample_count"]
        # 小样本降权：excess × n/(n+10)，避免运气席位排前
        score = round(performance["avg_t1_excess_pct"] * sample / (sample + 10), 2)
        candidates.append({
            "seat": seat,
            "buy_count": len(buys),
            "total_buy_yi": round(sum(item["buy_yi"] or 0 for item in buys), 2),
            "total_net_yi": round(sum(item["net_yi"] or 0 for item in buys), 2),
            "latest_trade_date": max(item["trade_date"] for item in buys),
            **performance,
            "score": score,
        })
    candidates.sort(key=lambda item: item["score"], reverse=True)
    return {
        "profiles": profiles,
        "candidate_pool": candidates[:10],
        "unknown_history": {
            seat: {
                "active_days": len(dates),
                "latest_trade_date": max(dates),
            }
            for seat, dates in unknown_dates.items()
        },
        "baseline_days": len(baseline),
        "window_sessions": min(_STATS_WINDOW_SESSIONS, len(ordered_dates)),
    }


# ---------------- 主线联动 ----------------

def _camp_of_industry(industry: str) -> tuple[str | None, str | None]:
    import market_sources as ms

    if not industry:
        return None, None
    for camp, _cluster, keywords in ms._DYNAMIC_BOARD_RULES:
        if any(keyword in industry for keyword in keywords):
            return camp, ms._CAMP_LABELS.get(camp)
    return None, None


_family_tables_cache: tuple[str, tuple[dict, dict]] | None = None


def _cached_family_tables(trade_date_iso: str) -> tuple[dict, dict]:
    """判词家族表单条缓存：席位明细表逐行判营时避免重复读账本。"""
    global _family_tables_cache
    if _family_tables_cache and _family_tables_cache[0] == trade_date_iso:
        return _family_tables_cache[1]
    import decision_engine

    tables = decision_engine._family_tables(trade_date_iso)
    _family_tables_cache = (trade_date_iso, tables)
    return tables


def _camp_of_stock(
    symbol: str,
    industry: str,
    pct_chg,
    trade_date_iso: str,
    concepts_provider=None,
) -> tuple[str | None, str | None, str, str | None]:
    """个股有效阵营 + 展示板块：概念叠加修正壳行业票。

    壳行业票（杭电股份·电气设备壳，实际跟光纤概念）按 F10 精确概念改判后，
    拿改判概念名去过阵营关键词表（光纤概念→科技·算力硬件）——家族→阵营
    有横跨歧义（基建制造含机器人也含水泥），直接用概念名最准。
    concepts_provider 传 peek 只读缓存时为纯展示富化（零延迟、冷缓存回退行业）。
    返回 (camp, camp_label, board_display, concept)。
    """
    camp, camp_label = _camp_of_industry(industry)
    board_display = industry or "未分类"
    concept = None
    if not symbol or not trade_date_iso:
        return camp, camp_label, board_display, concept
    try:
        import concept_overlay

        family_pcts, family_members = _cached_family_tables(trade_date_iso)
        if not family_pcts:
            return camp, camp_label, board_display, concept
        kwargs = {"family_members": family_members}
        if concepts_provider is not None:
            kwargs["concepts_provider"] = concepts_provider
        _family, concept = concept_overlay.effective_family(
            symbol, industry, pct_chg, family_pcts, trade_date_iso, **kwargs,
        )
        if concept:
            board_display = concept
            concept_camp, concept_label = _camp_of_industry(concept)
            if concept_camp:
                camp, camp_label = concept_camp, concept_label
    except Exception:
        logger.exception("hot_money_camp_overlay_failed symbol=%s", symbol)
    return camp, camp_label, board_display, concept


def _prefetch_hot_money_concepts(
    trade_date_iso: str, records: list[dict],
) -> None:
    """清单/合力/陌生席位涉及的个股预热概念缓存（有界、按日缓存）。"""
    try:
        import concept_overlay

        symbols = sorted({
            str(record.get("ts_code") or "").split(".")[0]
            for record in records
            if record.get("period") == "当日榜" and record.get("ts_code")
        })
        if symbols:
            concept_overlay.prefetch_concepts(symbols, trade_date_iso)
    except Exception:
        logger.exception("hot_money_concept_prefetch_failed")


def _mainline_context(trade_date_iso: str) -> dict:
    """取当日（或最近）板块快照的领涨/承压阵营，用于交叉核验。

    confirmed_camps=判词引擎共振确认主线（三道门口径）的阵营并集：
    「主线共振」标签只认这个；快照净额前三阵营降级为 leader。
    当日判词未落库（盘中）时 confirmed_camps 为空——判词没发主线，
    龙虎榜就不可能出现「主线共振」。
    """
    try:
        import market_sources as ms

        rows = ms._read_sector_snapshots(trade_date_iso, limit=1)
        if not rows:
            return {"available": False, "leaders": [], "laggards": [], "leader_camps": [], "laggard_camps": [], "confirmed_camps": [], "confirmed_families": []}
        summary = ms._summarize_snapshot(rows[0]["payload"])
        leader_labels = summary["leader_camps"]
        laggard_labels = summary["laggard_camps"]
        label_to_camp = {label: camp for camp, label in ms._CAMP_ORDER}
        confirmed_camps: list[str] = []
        confirmed_families: list[str] = []
        try:
            import decision_engine

            verdict_map = decision_engine.get_family_verdict_map(trade_date_iso)
            for family, info in verdict_map.items():
                if info.get("state") != "mainline":
                    continue
                confirmed_families.append(str(family))
                for member in info.get("members") or []:
                    member_camp, _label = _camp_of_industry(str(member))
                    if member_camp and member_camp not in confirmed_camps:
                        confirmed_camps.append(member_camp)
        except Exception:
            logger.exception("hot_money_mainline_confirmed_failed")
        return {
            "available": True,
            "leaders": leader_labels,
            "laggards": laggard_labels,
            "leader_camps": [label_to_camp.get(label) for label in leader_labels],
            "laggard_camps": [label_to_camp.get(label) for label in laggard_labels],
            "confirmed_camps": confirmed_camps,
            "confirmed_families": confirmed_families,
        }
    except Exception:
        logger.exception("hot_money_mainline_context_failed")
        return {"available": False, "leaders": [], "laggards": [], "leader_camps": [], "laggard_camps": [], "confirmed_camps": [], "confirmed_families": []}


def _mainline_state(camp: str | None, mainline: dict) -> str | None:
    """主线口径分层标签。

    resonance=与判词共振确认主线同阵营（稀缺可信）；leader=仅命中当日
    快照净额前三阵营（宽口径，只说明资金方向，不构成"主线"）；against=承压阵营。
    """
    if camp and camp in (mainline.get("confirmed_camps") or []):
        return "resonance"
    if camp and camp in (mainline.get("leader_camps") or []):
        return "leader"
    if camp and camp in (mainline.get("laggard_camps") or []):
        return "against"
    return None


# ---------------- 总览 ----------------

def build_unknown_stock_alerts(
    today_records: list[dict],
    unknown_history: dict[str, dict],
    candidates: list[dict],
    mainline: dict,
    camp_resolver=None,
) -> list[dict]:
    """按个股聚合可发现的陌生席位，营业部只作为资金证据。

    camp_resolver 语义同 build_watchlist_core：线上传概念叠加版，
    壳行业票（杭电股份·电气设备壳→光纤概念）能正确命中领涨阵营进「关注」档。
    """
    candidate_by_seat = {item["seat"]: item for item in candidates}
    grouped: dict[str, dict] = {}
    for record in today_records:
        seat = str(record.get("seat") or "")
        if record.get("period") != "当日榜" or not _is_discoverable_unknown_seat(seat):
            continue
        if is_st_stock(record.get("stock_name")):
            continue
        net = float(record.get("net_yi") or 0)
        code = str(record.get("ts_code") or "")
        if not code or net == 0:
            continue
        entry = grouped.setdefault(code, {
            "ts_code": code,
            "stock_name": record.get("stock_name") or code,
            "industry": record.get("industry") or "未分类",
            "pct_chg": record.get("pct_chg"),
            "seats": [],
        })
        history = unknown_history.get(seat, {})
        candidate = candidate_by_seat.get(seat)
        active_days = int(history.get("active_days") or 1)
        entry["seats"].append({
            "seat": seat,
            "net_yi": round(net, 2),
            "activity_state": "candidate" if candidate else "repeat" if active_days > 1 else "new",
            "active_days": active_days,
            "avg_t1_excess_pct": candidate.get("avg_t1_excess_pct") if candidate else None,
            "sample_count": candidate.get("sample_count") if candidate else 0,
        })

    alerts = []
    for entry in grouped.values():
        buy_net = round(sum(max(seat["net_yi"], 0) for seat in entry["seats"]), 2)
        sell_net = round(sum(abs(min(seat["net_yi"], 0)) for seat in entry["seats"]), 2)
        if max(buy_net, sell_net) < _UNKNOWN_BIG_NET_YI:
            continue
        direction = (
            "mixed" if buy_net >= _UNKNOWN_BIG_NET_YI and sell_net >= _UNKNOWN_BIG_NET_YI
            else "buy" if buy_net > sell_net
            else "sell"
        )
        if camp_resolver is not None:
            camp, camp_label, board_display, _concept = camp_resolver(
                entry["ts_code"], entry["industry"], entry.get("pct_chg"),
            )
        else:
            camp, camp_label = _camp_of_industry(entry["industry"])
            board_display = entry["industry"]
        entry["board_display"] = board_display
        mainline_state = _mainline_state(camp, mainline)
        has_history = any(seat["activity_state"] != "new" for seat in entry["seats"])
        if direction == "mixed":
            verdict, verdict_label = "divergence", "分歧"
        elif direction == "sell":
            verdict, verdict_label = "risk", "风险"
        elif mainline_state == "resonance" and has_history:
            verdict, verdict_label = "focus", "关注"
        else:
            verdict, verdict_label = "observe", "观察"
        entry["seats"].sort(key=lambda seat: abs(seat["net_yi"]), reverse=True)
        alerts.append({
            **entry,
            "net_yi": round(buy_net - sell_net, 2),
            "buy_net_yi": buy_net,
            "sell_net_yi": sell_net,
            "seat_count": len(entry["seats"]),
            "direction": direction,
            "camp_label": camp_label,
            "mainline_state": mainline_state,
            "verdict": verdict,
            "verdict_label": verdict_label,
        })
    alerts.sort(key=lambda item: max(item["buy_net_yi"], item["sell_net_yi"]), reverse=True)
    return alerts[:10]


def _limit_streaks(date_iso: str) -> dict[str, int]:
    """连板高度 best-effort：涨停池不可用时返回空。"""
    try:
        import tushare_client as tc

        pool = tc.get_market_limit_pool(date_iso, "up", limit=200)
        return {
            str(stock.get("ts_code")): int(stock.get("streak") or 1)
            for stock in pool.get("stocks", [])
            if stock.get("ts_code")
        }
    except Exception:
        return {}


def _load_lookback(dates_iso: list[str]) -> tuple[list[dict], dict[tuple[str, str], dict]]:
    _ensure_tables()
    if not dates_iso:
        return [], {}
    placeholders = ",".join("?" for _ in dates_iso)
    with closing(get_conn()) as conn:
        record_rows = conn.execute(
            f"SELECT * FROM dragon_tiger_records WHERE trade_date IN ({placeholders})",
            dates_iso,
        ).fetchall()
        stock_rows = conn.execute(
            f"SELECT * FROM dragon_tiger_stocks WHERE trade_date IN ({placeholders})",
            dates_iso,
        ).fetchall()
    stock_map = {
        (str(row["trade_date"]), str(row["ts_code"])): dict(row) for row in stock_rows
    }
    return [dict(row) for row in record_rows], stock_map


def _activity_view(record: dict, stock_map: dict, streaks: dict[str, dict[str, int]]) -> dict:
    net_yi = record["net_yi"] or 0.0
    stock = stock_map.get((record["trade_date"], record["ts_code"]), {})
    streak = streaks.get(record["trade_date"], {}).get(record["ts_code"])
    industry = record["industry"] or "未分类"
    board_display = industry
    try:
        import concept_overlay

        peeked_camp, _peeked_label, board_display, _concept = _camp_of_stock(
            record["ts_code"].split(".")[0], industry, record.get("pct_chg"),
            record["trade_date"],
            concepts_provider=concept_overlay.peek_stock_concepts,
        )
    except Exception:
        pass
    return {
        "trade_date": record["trade_date"],
        "ts_code": record["ts_code"],
        "stock_name": record["stock_name"] or record["ts_code"],
        "industry": industry,
        "board_display": board_display,
        "close": stock.get("close"),
        "pct_chg": record.get("pct_chg"),
        "seat": record["seat"],
        "buy_yi": record["buy_yi"] or 0.0,
        "sell_yi": record["sell_yi"] or 0.0,
        "net_yi": net_yi,
        "buy_rate": record.get("buy_rate"),
        "sell_rate": record.get("sell_rate"),
        "period": record["period"],
        "reason": record.get("reason") or "",
        "direction": "买入" if net_yi > 0 else "卖出" if net_yi < 0 else "平衡",
        "behavior": behavior_label(net_yi, record.get("pct_chg")),
        "limit_streak": streak,
        "float_ratio_pct": stock.get("float_ratio_pct"),
        "t1_pct": record.get("t1_pct"),
    }


def _merge_watch_item(bucket: dict, ts_code: str, base: dict, kind: str, reason: str) -> None:
    kind_rank = {"avoid": 0, "caution": 1, "focus": 2}
    item = bucket.setdefault(ts_code, {**base, "kind": kind, "reasons": []})
    if reason not in item["reasons"]:
        item["reasons"].append(reason)
    if kind_rank[kind] < kind_rank[item["kind"]]:
        item["kind"] = kind


def _synergy_entries(today_records: list[dict]) -> list[dict]:
    """合力票成员：≥2 个追踪游资档席位当日净买同一只票（线上与回放共用）。"""
    cache: dict[str, dict | None] = {}

    def config_of(seat: str) -> dict | None:
        if seat not in cache:
            cache[seat] = match_seat_config(seat)
        return cache[seat]

    synergy_map: dict[str, dict] = {}
    for record in today_records:
        if is_st_stock(record.get("stock_name")):
            continue
        config = config_of(record["seat"])
        if (
            config is None or config["tier"] not in _TRACKED_HOT_TIERS
            or record["period"] != "当日榜" or (record["net_yi"] or 0) <= 0
        ):
            continue
        entry = synergy_map.setdefault(record["ts_code"], {
            "ts_code": record["ts_code"],
            "stock_name": record["stock_name"] or record["ts_code"],
            "industry": record["industry"] or "未分类",
            "pct_chg": record.get("pct_chg"),
            "seat_names": [],
            "seat_keys": set(),
            "total_net_yi": 0.0,
        })
        if config["key"] not in entry["seat_keys"]:
            entry["seat_keys"].add(config["key"])
            entry["seat_names"].append(config["name"])
        entry["total_net_yi"] = round(entry["total_net_yi"] + (record["net_yi"] or 0), 2)
    return [entry for entry in synergy_map.values() if len(entry["seat_keys"]) >= 2]


def build_watchlist_core(
    today_records: list[dict],
    profiles: dict,
    streaks: dict[str, int] | None = None,
    mainline: dict | None = None,
    camp_resolver=None,
) -> list[dict]:
    """明日清单纯函数：成员与档位只依赖当日榜单记录 + 席位风格档案。

    连板高度与阵营注释是文案装饰、不影响档位，回放时可传空；
    线上展示与历史回放必须共用本函数，否则战绩验证的不是线上那份清单。
    camp_resolver(symbol, industry, pct_chg) -> (camp, label, board_display, concept)：
    线上传概念叠加版（壳行业票按实际跟涨概念判营），回放不传=旧行业口径，
    历史清单的语义不随本次升级漂移。
    """
    streaks = streaks or {}
    mainline = mainline or {}
    cache: dict[str, dict | None] = {}

    def config_of(seat: str) -> dict | None:
        if seat not in cache:
            cache[seat] = match_seat_config(seat)
        return cache[seat]

    def resolve_camp(symbol: str, industry: str, pct_chg):
        if camp_resolver is None:
            camp, label = _camp_of_industry(industry)
            return camp, label, industry or "未分类", None
        return camp_resolver(symbol, industry, pct_chg)

    today_records = [r for r in today_records if not is_st_stock(r.get("stock_name"))]
    watch_bucket: dict[str, dict] = {}
    for entry in _synergy_entries(today_records):
        camp, _label, board_display, _concept = resolve_camp(
            entry["ts_code"], entry["industry"], entry.get("pct_chg"),
        )
        note = (
            "，与确认主线同阵营" if camp and camp in (mainline.get("confirmed_camps") or [])
            else "，命中当日领涨阵营" if camp and camp in (mainline.get("leader_camps") or [])
            else "，处于承压阵营，注意方向" if camp and camp in (mainline.get("laggard_camps") or [])
            else ""
        )
        streak = streaks.get(entry["ts_code"])
        streak_note = f"（{streak}板）" if streak else ""
        _merge_watch_item(
            watch_bucket, entry["ts_code"],
            {"ts_code": entry["ts_code"], "stock_name": entry["stock_name"],
             "industry": entry["industry"], "board_display": board_display,
             "pct_chg": entry["pct_chg"],
             "total_net_yi": entry["total_net_yi"], "limit_streak": streak},
            "focus",
            f"{len(entry['seat_keys'])}个追踪席位合力买入{streak_note}{note}",
        )
    for record in today_records:
        if is_st_stock(record.get("stock_name")):
            continue
        config = config_of(record["seat"])
        if config is None or record["period"] != "当日榜":
            continue
        net = record["net_yi"] or 0
        profile = profiles.get(config["key"]) or {}
        base = {
            "ts_code": record["ts_code"], "stock_name": record["stock_name"] or record["ts_code"],
            "industry": record["industry"] or "未分类", "pct_chg": record.get("pct_chg"),
            "total_net_yi": round(net, 2),
            "limit_streak": streaks.get(record["ts_code"]),
        }
        if config["tier"] in _TRACKED_HOT_TIERS and net >= 0.3 and profile.get("style") == "lockup":
            _merge_watch_item(
                watch_bucket, record["ts_code"], base, "focus",
                f"锁仓型席位「{config['name']}」加仓 {net:.2f}亿",
            )
        if config["tier"] in _TRACKED_HOT_TIERS and net >= _UNKNOWN_BIG_NET_YI and profile.get("style") == "one_day_trip":
            _merge_watch_item(
                watch_bucket, record["ts_code"], base, "caution",
                f"一日游风格席位「{config['name']}」大买 {net:.2f}亿，明日冲高谨慎",
            )
    sentiment_net: dict[str, dict] = {}
    for record in today_records:
        if is_st_stock(record.get("stock_name")):
            continue
        config = config_of(record["seat"])
        if config is None or config["tier"] != "情绪观察" or record["period"] != "当日榜":
            continue
        net = record["net_yi"] or 0
        if net <= 0:
            continue
        entry = sentiment_net.setdefault(record["ts_code"], {"net": 0.0, "record": record})
        entry["net"] = round(entry["net"] + net, 2)
    for ts_code, entry in sentiment_net.items():
        if entry["net"] < 0.2:
            continue
        record = entry["record"]
        _merge_watch_item(
            watch_bucket, ts_code,
            {"ts_code": ts_code, "stock_name": record["stock_name"] or ts_code,
             "industry": record["industry"] or "未分类", "pct_chg": record.get("pct_chg"),
             "total_net_yi": entry["net"],
             "limit_streak": streaks.get(ts_code)},
            "avoid",
            f"拉萨系散户席位累计净买 {entry['net']:.2f}亿，情绪票特征，回避追高",
        )
        watch_bucket[ts_code]["lasa_net_yi"] = entry["net"]
    # 反面观察：砸盘/割肉型席位净买≥0.3亿=回避信号（多席合计，点名来源）
    villain_net: dict[str, dict] = {}
    for record in today_records:
        if is_st_stock(record.get("stock_name")):
            continue
        config = config_of(record["seat"])
        if config is None or config["tier"] != "反面观察" or record["period"] != "当日榜":
            continue
        net = record["net_yi"] or 0
        if net <= 0:
            continue
        entry = villain_net.setdefault(record["ts_code"], {"net": 0.0, "names": [], "record": record})
        entry["net"] = round(entry["net"] + net, 2)
        if config["name"] not in entry["names"]:
            entry["names"].append(config["name"])
    for ts_code, entry in villain_net.items():
        if entry["net"] < 0.3:
            continue
        record = entry["record"]
        names = "、".join(entry["names"][:3]) + ("等" if len(entry["names"]) > 3 else "")
        _merge_watch_item(
            watch_bucket, ts_code,
            {"ts_code": ts_code, "stock_name": record["stock_name"] or ts_code,
             "industry": record["industry"] or "未分类", "pct_chg": record.get("pct_chg"),
             "total_net_yi": entry["net"],
             "limit_streak": streaks.get(ts_code)},
            "avoid",
            f"砸盘型席位「{names}」累计净买 {entry['net']:.2f}亿，次日砸盘风险，回避追高",
        )
        watch_bucket[ts_code]["villain_net_yi"] = entry["net"]
    display_rank = {"focus": 0, "caution": 1, "avoid": 2}
    items = sorted(
        watch_bucket.values(),
        key=lambda item: (display_rank[item["kind"]], -abs(item["total_net_yi"] or 0)),
    )
    # 席位风格/情绪票来源的条目统一补展示板块（合力票来源已在上面带过）
    for item in items:
        if "board_display" not in item:
            _camp, _label, item["board_display"], _concept = resolve_camp(
                item["ts_code"], item["industry"], item.get("pct_chg"),
            )
    return items


# ---------------- 明日清单战绩（可证伪） ----------------

def record_watch_signals(trade_date: str, watchlist: list[dict]) -> int:
    """当晚清单入账本（幂等）；stage=focus/caution/avoid，真实代码存 board_code。"""
    recorded = 0
    with closing(get_conn()) as conn:
        for item in watchlist:
            ts_code = str(item.get("ts_code") or "")
            if not ts_code:
                continue
            conn.execute(
                """INSERT INTO radar_signals
                   (ts_code, signal_type, instrument_type, board_code, name, sector, role,
                    signal_date, stage, evidence, invalidation, snapshot_at)
                   VALUES (?, 'hot_money_watch', 'stock', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(ts_code, signal_date) DO UPDATE SET
                     signal_type='hot_money_watch', instrument_type='stock',
                     board_code=excluded.board_code, name=excluded.name,
                     sector=excluded.sector, stage=excluded.stage,
                     evidence=excluded.evidence,
                     updated_at=datetime('now','localtime')
                   WHERE radar_signals.settled=0""",
                (
                    f"HMW:{ts_code}", ts_code,
                    str(item.get("stock_name") or ts_code),
                    str(item.get("industry") or "未分类"), "明日清单",
                    trade_date, str(item.get("kind") or "focus"),
                    json.dumps(item.get("reasons") or [], ensure_ascii=False),
                    "清单为当晚口径，次日按新榜单重估", trade_date,
                ),
            )
            recorded += 1
        conn.commit()
    return recorded


def backfill_watch_signals(max_dates: int | None = None) -> int:
    """按已落库龙虎榜逐日回放清单并补记信号（与线上共用 build_watchlist_core）。"""
    _ensure_tables()
    with closing(get_conn()) as conn:
        dates = [
            str(row["trade_date"]) for row in conn.execute(
                "SELECT DISTINCT trade_date FROM dragon_tiger_records ORDER BY trade_date ASC",
            ).fetchall()
        ]
    if max_dates:
        dates = dates[-max_dates:]
    recorded = 0
    for date_iso in dates:
        with closing(get_conn()) as conn:
            today_records = [
                dict(row) for row in conn.execute(
                    "SELECT * FROM dragon_tiger_records WHERE trade_date=?",
                    (date_iso,),
                ).fetchall()
            ]
        if not today_records:
            continue
        try:
            profiles = build_seat_profiles(date_iso)["profiles"]
        except Exception:
            logger.exception("watch_backfill_profiles_failed date=%s", date_iso)
            continue
        watchlist = build_watchlist_core(today_records, profiles)[:12]
        if watchlist:
            recorded += record_watch_signals(date_iso, watchlist)
    return recorded


def evaluate_watch_signals() -> int:
    """清单信号本地评估：T+1 超额（减当日龙虎榜基线）+ 次日盘中高点收益 + T+1 开盘可交易口径。

    高点收益 max_return_pct − 收盘收益 next_day_return_pct = 冲高回落幅度，
    是 caution 档「明日冲高谨慎」断言的专属验证口径；
    t1_* 三列按 T+1 开盘买入计，一字涨停开盘（open==high==low 达涨停阈值）标 tradable=0 弃计。
    """
    import radar_ledger as rl
    from screener_base import is_close_limit
    import tushare_client as tc

    _ensure_tables()
    with closing(get_conn()) as conn:
        pending = [
            dict(row) for row in conn.execute(
                """SELECT id, board_code, signal_date, settled FROM radar_signals
                   WHERE signal_type='hot_money_watch'
                     AND (settled=0 OR (t1_end_return_pct IS NULL AND COALESCE(tradable, 1)=1))""",
            ).fetchall()
        ]
    if not pending:
        return 0
    latest_compact = tc.resolve_trade_date(None)
    open_dates = [_iso(value) for value in tc._recent_trade_dates(latest_compact, 320)]
    position = {value: index for index, value in enumerate(open_dates)}
    evaluated_at = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()

    baseline_cache: dict[str, float | None] = {}
    frame_cache: dict[str, dict[str, dict]] = {}

    def baseline_of(date_iso: str) -> float | None:
        """当日龙虎榜净买个股的平均次日涨幅，直接取自次日行情帧（不依赖 t1 回填进度）。"""
        if date_iso not in baseline_cache:
            with closing(get_conn()) as conn:
                codes = [
                    str(row["ts_code"]) for row in conn.execute(
                        """SELECT DISTINCT ts_code FROM dragon_tiger_records
                           WHERE trade_date=? AND period='当日榜' AND net_yi > 0""",
                        (date_iso,),
                    ).fetchall()
                ]
            bars = next_frame(date_iso)
            values = [
                bars[code]["pct_chg"] for code in codes
                if code in bars and bars[code]["pct_chg"] is not None
            ]
            baseline_cache[date_iso] = round(sum(values) / len(values), 3) if values else None
        return baseline_cache[date_iso]

    rate_limited = False

    def next_frame(date_iso: str) -> dict[str, dict]:
        nonlocal rate_limited
        if date_iso not in frame_cache:
            index = position.get(date_iso)
            if index is None or index + 1 >= len(open_dates):
                frame_cache[date_iso] = {}
            else:
                next_compact = open_dates[index + 1].replace("-", "")
                try:
                    time.sleep(0.25)  # tushare daily 300次/分钟限流
                    frame = tc._get_stock_daily_frame(next_compact)
                except Exception:
                    # 频率超限或网络异常：本轮到此为止，剩余信号留给下次调度
                    logger.warning("watch_evaluate_frame_failed date=%s，本轮提前收尾", date_iso)
                    rate_limited = True
                    frame = None
                frame_cache[date_iso] = {
                    str(row["ts_code"]): {
                        "open": _safe(row.get("open")),
                        "pre_close": _safe(row.get("pre_close")),
                        "pct_chg": _safe(row.get("pct_chg")),
                        "close": _safe(row.get("close")),
                        "high": _safe(row.get("high")),
                        "low": _safe(row.get("low")),
                    }
                    for _, row in frame.iterrows()
                } if frame is not None and len(frame) else {}
        return frame_cache[date_iso]

    updates = []
    for signal in sorted(pending, key=lambda row: str(row["signal_date"])):
        if rate_limited:
            break
        date_iso = str(signal["signal_date"])
        code = str(signal["board_code"] or "")
        bar = next_frame(date_iso).get(code)
        if not bar or bar["pct_chg"] is None:
            continue
        t1 = round(float(bar["pct_chg"]), 2)
        open_px = bar.get("open")
        close_px = bar.get("close")
        high_px = bar.get("high")
        low_px = bar.get("low")
        pre_px = bar.get("pre_close")
        if pre_px is None and close_px not in (None, 0) and (1 + t1 / 100) != 0:
            pre_px = float(close_px) / (1 + t1 / 100)

        # 已结算行仅回填 t1_*：若当前帧不含 open 列（如旧版缓存/简化单测桩），跳过免死循环
        if int(signal.get("settled") or 0) and (open_px is None or open_px <= 0):
            continue

        high_gain = None
        if pre_px and pre_px > 0 and high_px is not None:
            high_gain = round((float(high_px) - float(pre_px)) / float(pre_px) * 100, 2)

        sym = code.split(".")[0]
        tradable = 1
        t1_open_ret = None
        t1_dd = None
        if open_px and open_px > 0 and close_px is not None:
            if (
                high_px is not None and low_px is not None
                and float(open_px) == float(high_px) == float(low_px)
                and pre_px and pre_px > 0
                and is_close_limit(sym, float(open_px), float(pre_px))
            ):
                # 宪法第 2.2 条：T+1 一字涨停开盘买不到 → 弃计（tradable=0）
                tradable = 0
            else:
                t1_open_ret = round((float(close_px) - float(open_px)) / float(open_px) * 100, 2)
                if low_px is not None:
                    t1_dd = round(min(0.0, (float(low_px) - float(open_px)) / float(open_px) * 100), 2)
                else:
                    t1_dd = min(0.0, t1_open_ret)

        base = baseline_of(date_iso)
        excess = round(t1 - base, 2) if base is not None else None
        updates.append((
            json.dumps([t1], ensure_ascii=False),
            high_gain if high_gain is not None else t1, t1, t1,
            json.dumps([excess] if excess is not None else [], ensure_ascii=False),
            excess, excess, excess,
            None, 1, evaluated_at,
            t1_open_ret, t1_open_ret, t1_dd, tradable, signal["id"],
        ))
    if updates:
        rl._write_signal_updates(updates)
    return len(updates)


def get_watch_stats() -> list[dict]:
    """明日清单三档战绩：focus 断言跑赢、avoid 断言跑输、caution 看冲高回落。"""
    with closing(get_conn()) as conn:
        rows = conn.execute(
            """SELECT stage, next_day_return_pct, next_day_excess_pct, max_return_pct
               FROM radar_signals
               WHERE signal_type='hot_money_watch' AND next_day_return_pct IS NOT NULL""",
        ).fetchall()
    groups: dict[str, dict[str, list[float]]] = {}
    for row in rows:
        entry = groups.setdefault(str(row["stage"] or ""), {"excess": [], "fade": []})
        if row["next_day_excess_pct"] is not None:
            entry["excess"].append(float(row["next_day_excess_pct"]))
        if row["max_return_pct"] is not None and row["next_day_return_pct"] is not None:
            entry["fade"].append(float(row["max_return_pct"]) - float(row["next_day_return_pct"]))
    labels = {"focus": "明日关注", "caution": "冲高谨慎", "avoid": "回避追高"}
    stats = []
    for kind in ("focus", "caution", "avoid"):
        entry = groups.get(kind)
        if not entry or not entry["excess"]:
            continue
        sample = len(entry["excess"])
        positive_rate = (
            round(sum(1 for value in entry["excess"] if value > 0) / sample * 100, 1)
            if sample >= _MIN_SAMPLES_FOR_WINRATE else None
        )
        stats.append({
            "kind": kind,
            "kind_label": labels[kind],
            "sample_count": sample,
            "avg_t1_excess_pct": round(sum(entry["excess"]) / sample, 2),
            "excess_positive_rate_pct": positive_rate,
            "avg_fade_pct": (
                round(sum(entry["fade"]) / len(entry["fade"]), 2) if entry["fade"] else None
            ),
            "note": (
                None if positive_rate is not None
                else f"样本{sample}次，不足{_MIN_SAMPLES_FOR_WINRATE}次不给比率"
            ),
        })
    return stats


def _overview_cache_get(cache_key: str, trade_date: str) -> dict | None:
    with _overview_cache_lock:
        cached = _overview_cache.get(cache_key)
    if not cached:
        return None
    ttl = post_close_ttl(
        trade_date,
        live_ttl=_OVERVIEW_CACHE_TTL_SECONDS,
        archive_ready=bool(cached[1].get("today_captured")),
    )
    if time.monotonic() - cached[0] < ttl:
        return cached[1]
    return None


def get_hot_money_overview(date_iso: str | None = None, lookback: int = 6) -> dict:
    """龙虎榜席位核验总览：席位活动+超额战绩+合力票+明日清单+发现池。"""
    import tushare_client as tc

    trade_date_compact = tc.resolve_trade_date(date_iso)
    trade_date = _iso(trade_date_compact)
    clean_lookback = max(1, min(10, int(lookback)))
    cache_key = f"{trade_date}:{clean_lookback}"
    hit = _overview_cache_get(cache_key, trade_date)
    if hit is not None:
        return hit

    return _overview_flight.do(
        cache_key,
        lambda: _build_hot_money_overview_cached(trade_date_compact, trade_date, clean_lookback, cache_key),
    )


def _build_hot_money_overview_cached(
    trade_date_compact: str, trade_date: str, clean_lookback: int, cache_key: str,
) -> dict:
    import tushare_client as tc

    hit = _overview_cache_get(cache_key, trade_date)
    if hit is not None:
        return hit

    lookback_dates = [_iso(d) for d in tc._recent_trade_dates(trade_date_compact, clean_lookback)]
    done = captured_dates()
    attempted = 0
    for date_value in reversed(lookback_dates):
        if attempted >= _OVERVIEW_CAPTURE_BUDGET:
            break
        if date_value not in done:
            _, did_attempt = _capture_with_backoff(date_value.replace("-", ""))
            attempted += int(did_attempt)

    done = captured_dates()
    capture_status = build_capture_status(trade_date, done)

    records, stock_map = _load_lookback(lookback_dates)
    records = [r for r in records if not _is_st_record(r, stock_map)]
    streaks = {trade_date: _limit_streaks(trade_date)}
    stats = build_seat_profiles(trade_date)
    mainline = _mainline_context(trade_date)
    today_records = [record for record in records if record["trade_date"] == trade_date]
    # 清单/合力/陌生席位涉及的个股预热概念缓存，壳行业票才能按实际概念判营
    _prefetch_hot_money_concepts(trade_date, today_records)

    def camp_resolver(symbol: str, industry: str, pct_chg):
        return _camp_of_stock(symbol, industry, pct_chg, trade_date)

    seats = []
    for config in HOT_MONEY_SEATS:
        matched = [record for record in records if seat_matches(config, record["seat"])]
        matched.sort(key=lambda item: (item["trade_date"], abs(item["net_yi"] or 0)), reverse=True)
        activities = [_activity_view(record, stock_map, streaks) for record in matched[:12]]
        today_matched = [record for record in matched if record["trade_date"] == trade_date]
        disclosed_net = round(sum(record["net_yi"] or 0 for record in matched), 2)
        today_net = round(sum(record["net_yi"] or 0 for record in today_matched), 2)
        if today_matched:
            state = "今日净买" if today_net > 0 else "今日净卖" if today_net < 0 else "今日平衡"
        elif matched:
            state = "近期上榜"
        else:
            state = "近期未上榜"
        latest = matched[0] if matched else None
        seats.append({
            "key": config["key"],
            "name": config["name"],
            "patterns": list(config["patterns"]),
            "tier": config["tier"],
            "confidence": config["confidence"],
            "note": config["note"],
            "active_days": len({record["trade_date"] for record in matched}),
            "today_records": len(today_matched),
            "record_count": len(matched),
            "disclosed_net_yi": disclosed_net,
            "today_net_yi": today_net,
            "state": state,
            "latest_trade_date": latest["trade_date"] if latest else None,
            "latest_stock": (latest["stock_name"] or latest["ts_code"]) if latest else None,
            "latest_behavior": behavior_label(latest["net_yi"] or 0, latest.get("pct_chg")) if latest else None,
            "activities": activities,
            "stats": stats["profiles"].get(config["key"]),
        })

    today_records = [record for record in records if record["trade_date"] == trade_date]

    # 合力票展示：成员来自与清单共用的 _synergy_entries，这里只补装饰字段
    synergy_stocks = []
    for entry in _synergy_entries(today_records):
        stock = stock_map.get((trade_date, entry["ts_code"]), {})
        camp, camp_label, board_display, concept = camp_resolver(
            entry["ts_code"], entry["industry"], entry.get("pct_chg"),
        )
        synergy_stocks.append({
            "ts_code": entry["ts_code"],
            "stock_name": entry["stock_name"],
            "industry": entry["industry"],
            "board_display": board_display,
            "concept": concept,
            "pct_chg": entry["pct_chg"],
            "seat_count": len(entry["seat_keys"]),
            "seat_names": entry["seat_names"],
            "total_net_yi": entry["total_net_yi"],
            "float_ratio_pct": stock.get("float_ratio_pct"),
            "limit_streak": streaks[trade_date].get(entry["ts_code"]),
            "camp_label": camp_label,
            "mainline_state": _mainline_state(camp, mainline),
        })
    synergy_stocks.sort(key=lambda item: (item["seat_count"], item["total_net_yi"]), reverse=True)

    # 明日清单：与历史回放共用同一纯函数，保证战绩验证的就是这份清单
    tomorrow_watchlist = build_watchlist_core(
        today_records, stats["profiles"], streaks[trade_date], mainline,
        camp_resolver=camp_resolver,
    )

    unknown_big_stocks = build_unknown_stock_alerts(
        today_records,
        stats["unknown_history"],
        stats["candidate_pool"],
        mainline,
        camp_resolver=camp_resolver,
    )

    result = {
        "trade_date": trade_date,
        # 当日龙虎榜是否已捕获入库（2026-09-10 审查）：判词链提前开跑时
        # trade_date 虽已翻到今日、当日榜单却未发布——消费方（#12 合力腿）靠
        # 此字段区分「当日无数据」与「当日真无上榜」，缺数抛错而非静默空集
        "today_captured": trade_date in done,
        "lookback": clean_lookback,
        "from_date": lookback_dates[0] if lookback_dates else trade_date,
        "source": "tushare_top_inst",
        "source_label": "Tushare top_list/top_inst 龙虎榜明细（本地按日落库）",
        "capture": capture_status,
        "notes": [
            "已过滤 ST/*ST 股票；席位与游资名称为公开市场常用归因，不代表账户身份得到官方确认。",
            "三日榜金额是榜单披露口径，不能与单日买卖简单相加。",
            "龙虎榜只覆盖触发披露条件的个股：席位未上榜不等于没有动作。",
            f"战绩为超额口径（减当日全部龙虎榜净买样本的平均表现），样本不足{_MIN_SAMPLES_FOR_WINRATE}次不显示胜率。",
        ],
        "today_record_count": len(today_records),
        "today_net_yi": round(sum(record["net_yi"] or 0 for record in today_records), 2),
        "active_seat_count": sum(1 for seat in seats if seat["record_count"]),
        "today_active_seat_count": sum(1 for seat in seats if seat["today_records"]),
        "seats": seats,
        "synergy_stocks": synergy_stocks,
        "tomorrow_watchlist": tomorrow_watchlist[:12],
        "watch_stats": get_watch_stats(),
        "unknown_big_stocks": unknown_big_stocks,
        "candidate_pool": stats["candidate_pool"],
        "stats_window_sessions": stats["window_sessions"],
        "stats_baseline_days": stats["baseline_days"],
        "mainline": {
            "available": mainline["available"],
            "leaders": mainline["leaders"],
            "laggards": mainline["laggards"],
        },
    }
    with _overview_cache_lock:
        _overview_cache[cache_key] = (time.monotonic(), result)
        while len(_overview_cache) > 16:
            _overview_cache.pop(next(iter(_overview_cache)))
    return result


def refresh_hot_money_overview(date_iso: str | None = None, lookback: int = 6) -> dict:
    """Force one immediate capture attempt, then return the normal overview payload."""
    import tushare_client as tc

    trade_date_compact = tc.resolve_trade_date(date_iso)
    _capture_with_backoff(trade_date_compact, force=True)
    return get_hot_money_overview(date_iso, lookback)


# ---------------- 个股档案 ----------------

_STOCK_DRAGON_TIGER_NOTES = (
    "席位与游资名称为公开市场常用归因，不代表账户身份得到官方确认。",
    "龙虎榜只覆盖触发披露条件的个股：席位未上榜不等于没有动作。",
)


def get_stock_dragon_tiger(symbol: str) -> dict:
    """个股龙虎榜档案：近一年上榜日明细 + 参与席位画像（个股复盘工作台用）。

    数据取自每日自动落库的 dragon_tiger_stocks / dragon_tiger_records，
    覆盖窗口即维护保留期（近一年），不做额外截断。
    """
    import tushare_client as tc

    ts_code = tc.to_ts_code(symbol)
    _ensure_tables()
    with closing(get_conn()) as conn:
        day_rows = conn.execute(
            """SELECT trade_date, name, close, pct_chg, turnover_rate, amount_yi,
                      l_buy_yi, l_sell_yi, net_amount_yi, net_rate, reason
               FROM dragon_tiger_stocks
               WHERE ts_code = ? ORDER BY trade_date DESC""",
            (ts_code,),
        ).fetchall()
        seat_rows = conn.execute(
            """SELECT trade_date, seat, period, buy_yi, sell_yi, net_yi,
                      reason, pct_chg, t1_pct, t3_pct
               FROM dragon_tiger_records
               WHERE ts_code = ? ORDER BY trade_date DESC""",
            (ts_code,),
        ).fetchall()

    if not day_rows and not seat_rows:
        return {
            "symbol": symbol,
            "ts_code": ts_code,
            "name": "",
            "available": False,
            "summary": {
                "list_count": 0,
                "latest_date": None,
                "net_total_yi": 0.0,
                "avg_t1_pct": None,
                "t1_sample": 0,
            },
            "list_days": [],
            "seats": [],
            "notes": list(_STOCK_DRAGON_TIGER_NOTES),
        }

    # t1/t3 回填在席位行上，同一(日期,股票)各席位行取值一致，按日取首个非空即可
    t1_by_date: dict[str, float] = {}
    t3_by_date: dict[str, float] = {}
    for row in seat_rows:
        date_value = str(row["trade_date"])
        if date_value not in t1_by_date and row["t1_pct"] is not None:
            t1_by_date[date_value] = row["t1_pct"]
        if date_value not in t3_by_date and row["t3_pct"] is not None:
            t3_by_date[date_value] = row["t3_pct"]

    days = []
    for row in day_rows:
        date_value = str(row["trade_date"])
        days.append({
            "trade_date": date_value,
            "name": str(row["name"] or ""),
            "close": row["close"],
            "pct_chg": row["pct_chg"],
            "turnover_rate": row["turnover_rate"],
            "amount_yi": row["amount_yi"],
            "l_buy_yi": row["l_buy_yi"],
            "l_sell_yi": row["l_sell_yi"],
            "net_amount_yi": row["net_amount_yi"],
            "net_rate": row["net_rate"],
            "reason": str(row["reason"] or ""),
            "t1_pct": t1_by_date.get(date_value),
            "t3_pct": t3_by_date.get(date_value),
        })

    seats: dict[str, dict] = {}
    for row in seat_rows:
        seat = str(row["seat"])
        date_value = str(row["trade_date"])
        entry = seats.setdefault(seat, {
            "seat": seat,
            "appearances": 0,
            "first_date": date_value,
            "last_date": date_value,
            "total_buy_yi": 0.0,
            "total_sell_yi": 0.0,
            "total_net_yi": 0.0,
            "periods": [],
        })
        entry["appearances"] += 1
        entry["first_date"] = min(entry["first_date"], date_value)
        entry["last_date"] = max(entry["last_date"], date_value)
        entry["total_buy_yi"] = round(entry["total_buy_yi"] + (row["buy_yi"] or 0), 2)
        entry["total_sell_yi"] = round(entry["total_sell_yi"] + (row["sell_yi"] or 0), 2)
        entry["total_net_yi"] = round(entry["total_net_yi"] + (row["net_yi"] or 0), 2)
        period = str(row["period"] or "")
        if period and period not in entry["periods"]:
            entry["periods"].append(period)

    # 行为标签基于该席位最近一次上榜日的合计净买（同日当日榜/3日榜两行合并）
    latest_day_net: dict[str, float] = {}
    latest_day_pct: dict[str, float | None] = {}
    for row in seat_rows:
        seat = str(row["seat"])
        if seats[seat]["last_date"] == str(row["trade_date"]):
            latest_day_net[seat] = latest_day_net.get(seat, 0.0) + (row["net_yi"] or 0)
            latest_day_pct[seat] = row["pct_chg"]

    seat_list = []
    for entry in seats.values():
        config = match_seat_config(entry["seat"])
        entry["latest_behavior"] = (
            behavior_label(latest_day_net[entry["seat"]], latest_day_pct.get(entry["seat"]))
            if entry["seat"] in latest_day_net else None
        )
        entry["profile"] = (
            {
                "key": config["key"],
                "name": config["name"],
                "tier": config["tier"],
                "confidence": config["confidence"],
                "note": config["note"],
            }
            if config else None
        )
        seat_list.append(entry)
    seat_list.sort(key=lambda item: (item["appearances"], abs(item["total_net_yi"])), reverse=True)

    t1_values = [day["t1_pct"] for day in days if day["t1_pct"] is not None]
    return {
        "symbol": symbol,
        "ts_code": ts_code,
        "name": str((day_rows[0]["name"] if day_rows else "") or ""),
        "available": bool(days or seat_list),
        "summary": {
            "list_count": len(days),
            "latest_date": days[0]["trade_date"] if days else None,
            "net_total_yi": round(sum(day["net_amount_yi"] or 0 for day in days), 2),
            "avg_t1_pct": round(sum(t1_values) / len(t1_values), 2) if t1_values else None,
            "t1_sample": len(t1_values),
        },
        "list_days": days,
        "seats": seat_list,
        "notes": list(_STOCK_DRAGON_TIGER_NOTES),
    }
