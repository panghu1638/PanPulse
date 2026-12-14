"""日特征宽表（2026-09-27 最终方案第 1 步）：每天一行结构化落库全部日级特征。

设计要点：
- 是「规则范式与数据范式的共同基石」：短期作预注册裁决的证据底座（承接档/
  冲高档 n≥30 直接查本表），长期作校准层（阈值数据定）的训练数据；
- 全部维度复用已落库数据（桶快照/资金快照/OHLC/market_pulse_history），
  零新增采集——本模块只是聚合器；
- 写闸：只写已完结交易日（与 may_persist_trade_date 家族纪律一致——本表
  无盘中态，尾盘后由判词链/手动触发回填）；
- next-day 结果列（next_index_pct 等）滞后一日由次日回填时 UPDATE——
  「次日结果回填」本身就是闭环的一部分。

字段与来源：
  trade_date            主键
  open_reception        首桶(9:35)涨停家数（limit_pool_snapshots.open_reception_width）
  intraday_rally_pct    日内上攻=(high-open)/open（沪深300）
  close_width           收盘涨停宽（尾桶 total）
  top_streak            最高板（尾桶 streaks max）
  amount_yi             两市成交额（market_pulse_history.amount_yi）
  vol_ratio             量比=当日量/前5日均量
  promotion_rate        晋级率（market_pulse_history）
  main_net_yi           全市场主力净额（资金快照 items.today_net_yi 合计）
  morning_peak_yi       早盘累计净流入峰值（资金快照前半段累计最大值）
  tail_giveback_pct     尾盘回吐=峰值-收盘（正=跑路形态）
  pre_holiday_day       节前第N日（1=休市前最后交易日；非窗口 NULL）
  next_index_pct        次日沪深300涨跌（滞后回填）
  next_open_reception   次日首桶承接（滞后回填）
  --- 2026-12-10 实证法庭只读 shadow 特征（单源取自 sector_balance_timeline，只攒样本不入闸） ---
  sync_fade_20m_triggered  当日是否出现「20m 全市场同步普吐」（1/0；有效帧不足或收盘帧不可用为 NULL）
  sync_fade_20m_time       首次触发时点（HH:MM）
  sync_fade_20m_fwd_pct    触发时点→15:00 纯行业公共板块均涨跌（describe 性，非可交易收益）
  weight_growth_tear_pct   15:00 纯行业口径 权重均涨 − 成长均涨
"""

from __future__ import annotations

import json
import logging
from contextlib import closing
from datetime import datetime

import tushare_client as tc
import db
from db import get_conn
import sector_balance_timeline

logger = logging.getLogger(__name__)

BENCHMARK = "000300.SH"
# 节前窗口：距下一个休市日的交易日数计入（1=最后交易日，最多看5日）
PRE_HOLIDAY_WINDOW = 5

# 2026-12-10 实证法庭 4 个只读 shadow 列（预注册见 sector_balance_timeline 模块头）
SHADOW_FEATURE_KEYS: tuple[str, ...] = (
    "sync_fade_20m_triggered",
    "sync_fade_20m_time",
    "sync_fade_20m_fwd_pct",
    "weight_growth_tear_pct",
)
_SHADOW_COLUMNS: dict[str, str] = {
    "sync_fade_20m_triggered": "INTEGER",
    "sync_fade_20m_time": "TEXT",
    "sync_fade_20m_fwd_pct": "REAL",
    "weight_growth_tear_pct": "REAL",
}

_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS daily_regime_features (
  trade_date TEXT PRIMARY KEY,
  open_reception INTEGER,
  intraday_rally_pct REAL,
  close_width INTEGER,
  top_streak INTEGER,
  amount_yi REAL,
  vol_ratio REAL,
  promotion_rate REAL,
  main_net_yi REAL,
  morning_peak_yi REAL,
  tail_giveback_pct REAL,
  pre_holiday_day INTEGER,
  next_index_pct REAL,
  next_open_reception INTEGER,
  sync_fade_20m_triggered INTEGER,
  sync_fade_20m_time TEXT,
  sync_fade_20m_fwd_pct REAL,
  weight_growth_tear_pct REAL,
  updated_at TEXT NOT NULL
)
"""


def _ensure_table(conn) -> None:
    conn.execute(_CREATE_SQL)
    # 存量库补列：老表没有 4 个 shadow 列时 ALTER 补齐（新建表已含，ensure_columns 自动跳过）
    db.ensure_columns(conn, "daily_regime_features", _SHADOW_COLUMNS)
    conn.commit()


# ---------------- 纯函数（单测入口） ----------------

def giveback_pct(peak: float | None, close: float | None) -> float | None:
    """尾盘回吐：peak-收盘（正=跑路形态）。9/22 画像 +1037→-408 = 1445 亿。"""
    if peak is None or close is None:
        return None
    return round(peak - close, 1)


def is_giveback_day(peak: float | None, close: float | None,
                    min_peak: float = 300.0, min_giveback: float = 0.6) -> bool:
    """「稳住跑路」判定（预注册候选，宽表先攒样本不拦截）：
    早盘净流入峰值≥min_peak 亿 且 收盘回吐峰值的 min_giveback 以上。"""
    if peak is None or close is None or peak < min_peak:
        return False
    if peak <= 0:
        return False
    return (peak - close) / peak >= min_giveback


def pre_holiday_day(trade_dates: list[str], target: str,
                    is_trading_day_next: bool) -> int | None:
    """节前第 N 日：target 之后连续还有几个交易日就休市。
    trade_dates=升序已知交易日序列（含 target）；is_trading_day_next=
    target 的下一自然日是否交易日（由调用方日历判定）。返回 1=休市前
    最后交易日；非窗口（>PRE_HOLIDAY_WINDOW 或无法判定）返回 None。
    长假判定不依赖年份表：只要 target 后剩余交易日 ≤ 窗口即入档。"""
    if not trade_dates or target not in trade_dates:
        return None
    idx = trade_dates.index(target)
    remaining = len(trade_dates) - 1 - idx  # 序列内 target 之后还有几个交易日
    if remaining == 0:
        # 序列尽头：下一自然日非交易日=第1日（休市前最后交易日）；是交易日=序列未覆盖，无法判定
        return 1 if not is_trading_day_next else None
    return remaining + 1 if remaining + 1 <= PRE_HOLIDAY_WINDOW else None


def pre_holiday_from_calendar(target_compact: str,
                              next_open_dates: list[str]) -> int | None:
    """节前第 N 日（日历口径，2026-10-08 审查 P1-1 修复）。

    next_open_dates = target 之后一段 horizon 内的开市日（compact 升序，
    由 trade_cal 正向查询取得）。首个「超过普通周末的休市」为长假边界：
    相邻开市日自然日差 ≥4（周末=3），或 target→首个开市日差 ≥4（target
    本身就是休市前最后交易日）。target 到边界前的开市日数 H → 第 H+1 日，
    超窗口返回 None；horizon 内无边界（平常周）返回 None。

    此前实现用 resolve_trade_date 探测未来开市日——那是 bar 发布解析器，
    对未来日期恒回不到 probe 本身，导致生产库全量错标为 1（10/8 节后首日
    也被标「长假前第1日」）。判定必须来自交易日历，不是 bar 发布口径。"""
    def _day(c: str) -> datetime:
        return datetime.strptime(c, "%Y%m%d")

    base = _day(target_compact)
    dates = [_day(c) for c in next_open_dates if c > target_compact]
    if not dates:
        return None  # 日历未覆盖/异常：宁可漏标不可错标
    if (dates[0] - base).days >= 4:
        return 1  # target 就是休市前最后交易日
    for idx in range(len(dates) - 1):
        if (dates[idx + 1] - dates[idx]).days >= 4:
            after_target = idx + 1  # 边界前的开市日数
            return after_target + 1 if after_target + 1 <= PRE_HOLIDAY_WINDOW else None
    return None


# ---------------- 采集与聚合 ----------------

def _index_row(td_compact: str) -> dict | None:
    df = tc.pro.index_daily(
        ts_code=BENCHMARK, trade_date=td_compact,
        fields="open,high,close,pct_chg",
    )
    if df is None or df.empty:
        return None
    r = df.iloc[0]
    try:
        return {
            "open": float(r["open"]), "high": float(r["high"]),
            "close": float(r["close"]), "pct": float(r["pct_chg"]),
        }
    except (TypeError, ValueError):
        return None


def build_daily_features(td_iso: str) -> dict:
    """聚合单日全部特征。各源缺失时字段置 None（宽表容忍缺档，不抛错——
    回填历史时部分源（资金快照 9/9 起、桶快照 8/17 起）早于覆盖期是常态）。"""
    from limit_pool_snapshots import open_reception_width

    td_compact = td_iso.replace("-", "")
    with closing(get_conn()) as conn:
        pulse = conn.execute(
            "SELECT amount_yi, promotion_rate FROM market_pulse_history WHERE trade_date=?",
            (td_iso,),
        ).fetchone()
        snap = conn.execute(
            """SELECT total, streaks FROM market_limit_snapshots
               WHERE trade_date=? AND direction='up' ORDER BY bucket_ts DESC LIMIT 1""",
            (td_iso,),
        ).fetchone()
        fund_rows = conn.execute(
            """SELECT snapshot_key, payload FROM market_sector_snapshots
               WHERE trade_date=? AND source='eastmoney_sector_fund_flow'
               ORDER BY snapshot_key""",
            (td_iso,),
        ).fetchall()
        amounts = conn.execute(
            "SELECT trade_date, amount_yi FROM market_pulse_history ORDER BY trade_date",
        ).fetchall()

        # 2026-12-10 实证法庭只读 shadow 特征：单源复用 26 档板块时序，异常容错置 None
        # （宽表容忍缺档不抛错；shadow 列缺失不得拖垮整行日特征落库）。
        try:
            shadow = sector_balance_timeline.compute_daily_balance_shadow_features(conn, td_iso)
        except Exception:
            logger.exception("daily_features_balance_shadow_failed date=%s", td_iso)
            shadow = {}

    open_reception = open_reception_width(td_iso, "up")
    close_width = int(snap["total"]) if snap else None
    top_streak = None
    if snap and snap["streaks"]:
        try:
            top_streak = max((int(v) for v in json.loads(snap["streaks"]).values()), default=None)
        except (ValueError, TypeError):
            top_streak = None

    idx = _index_row(td_compact)
    rally = None
    if idx and idx["open"]:
        rally = round((idx["high"] - idx["open"]) / idx["open"] * 100, 2)

    # 资金轨迹：30 分钟检查点累计口径
    cumulative: list[float] = []
    for row in fund_rows:
        items = json.loads(row["payload"]).get("items") or []
        cumulative.append(sum(float(it.get("today_net_yi") or 0) for it in items))
    main_net = round(cumulative[-1], 1) if cumulative else None
    peak = round(max(cumulative), 1) if cumulative else None
    giveback = giveback_pct(peak, main_net)

    # 量比：当日量 / 前5交易日均量
    amount = float(pulse["amount_yi"]) if pulse and pulse["amount_yi"] else None
    vol_ratio = None
    if amount:
        hist = [float(r["amount_yi"]) for r in amounts
                if r["trade_date"] < td_iso and r["amount_yi"]][-5:]
        if len(hist) == 5:
            vol_ratio = round(amount / (sum(hist) / 5), 3)

    return {
        "trade_date": td_iso,
        "open_reception": open_reception,
        "intraday_rally_pct": rally,
        "close_width": close_width,
        "top_streak": top_streak,
        "amount_yi": amount,
        "vol_ratio": vol_ratio,
        "promotion_rate": float(pulse["promotion_rate"]) if pulse and pulse["promotion_rate"] else None,
        "main_net_yi": main_net,
        "morning_peak_yi": peak,
        "tail_giveback_pct": giveback,
        "pre_holiday_day": None,  # 由 sync 时按日历判定（依赖未来信息，见 sync_daily_features）
        # 当日自身涨跌：本日行写入时 next_* 必为 NULL（次日信息今天不可知），
        # 由下一交易日的 sync 经滞后 UPDATE 回填到前一行（闭环的滞后半步）
        "own_index_pct": idx["pct"] if idx else None,
        "next_index_pct": None,
        "next_open_reception": None,
        **{key: shadow.get(key) for key in SHADOW_FEATURE_KEYS},
    }


def upsert_features(conn, features: dict) -> None:
    # 18 列 + updated_at（含 2026-12-10 的 4 个只读 shadow 列）
    conn.execute(
        """
        INSERT INTO daily_regime_features
          (trade_date, open_reception, intraday_rally_pct, close_width, top_streak,
           amount_yi, vol_ratio, promotion_rate, main_net_yi, morning_peak_yi,
           tail_giveback_pct, pre_holiday_day, next_index_pct, next_open_reception,
           sync_fade_20m_triggered, sync_fade_20m_time, sync_fade_20m_fwd_pct,
           weight_growth_tear_pct,
           updated_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,datetime('now','localtime'))
        ON CONFLICT(trade_date) DO UPDATE SET
          open_reception=excluded.open_reception,
          intraday_rally_pct=excluded.intraday_rally_pct,
          close_width=excluded.close_width, top_streak=excluded.top_streak,
          amount_yi=excluded.amount_yi, vol_ratio=excluded.vol_ratio,
          promotion_rate=excluded.promotion_rate,
          main_net_yi=excluded.main_net_yi,
          morning_peak_yi=excluded.morning_peak_yi,
          tail_giveback_pct=excluded.tail_giveback_pct,
          pre_holiday_day=excluded.pre_holiday_day,
          next_index_pct=COALESCE(daily_regime_features.next_index_pct, excluded.next_index_pct),
          next_open_reception=COALESCE(daily_regime_features.next_open_reception, excluded.next_open_reception),
          sync_fade_20m_triggered=excluded.sync_fade_20m_triggered,
          sync_fade_20m_time=excluded.sync_fade_20m_time,
          sync_fade_20m_fwd_pct=excluded.sync_fade_20m_fwd_pct,
          weight_growth_tear_pct=excluded.weight_growth_tear_pct,
          updated_at=excluded.updated_at
        """,
        tuple(features.get(k) for k in (
            "trade_date", "open_reception", "intraday_rally_pct", "close_width",
            "top_streak", "amount_yi", "vol_ratio", "promotion_rate", "main_net_yi",
            "morning_peak_yi", "tail_giveback_pct", "pre_holiday_day",
            "next_index_pct", "next_open_reception",
            *SHADOW_FEATURE_KEYS,
        )),
    )


def sync_daily_features(trade_date_compact: str | None = None) -> dict:
    """回填/增量主入口：写指定日（缺省=最新已发布交易日）。

    写闸（2026-10-08 审查 P3#1 修复）：显式指定日期=回填路径不走闸；
    缺省（跟判词链的增量路径）过 may_persist_trade_date——本表无盘中态，
    盘中半日特征不得入档（此前仅靠判词链时序隐式兜底，闸是纪律时序是巧合）。

    pre_holiday_day 的日历判定：trade_cal 正向查询 target 后 15 自然日内
    的开市日，找首个长假边界（相邻开市日差 ≥4 自然日）计数（P1-1 修复，
    此前用 resolve_trade_date 探测未来恒失败→全量错标 1）。
    次日结果列由下一交易日的 sync 回填 UPDATE（闭环的滞后半步）。
    """
    explicit = trade_date_compact is not None
    td = trade_date_compact or tc.resolve_trade_date(None, force=True)
    if not explicit and not tc.may_persist_trade_date(td):
        logger.warning("daily_features_persist_gate_denied date=%s", td)
        return {}
    td_iso = f"{td[:4]}-{td[4:6]}-{td[6:]}"
    feats = build_daily_features(td_iso)

    # 节前判定：交易日历正向查询 target 后 15 自然日内的开市日（找长假边界）
    from datetime import timedelta
    base = datetime.strptime(td, "%Y%m%d")
    horizon = (base + timedelta(days=15)).strftime("%Y%m%d")
    next_open_dates: list[str] = []
    try:
        cal = tc.pro.trade_cal(
            exchange="SSE", start_date=(base + timedelta(days=1)).strftime("%Y%m%d"),
            end_date=horizon, is_open="1", fields="cal_date",
        )
        if cal is not None and len(cal) > 0:
            next_open_dates = sorted(str(v) for v in cal["cal_date"].tolist())
    except Exception:
        logger.exception("daily_features_calendar_query_failed date=%s", td_iso)
    feats["pre_holiday_day"] = pre_holiday_from_calendar(td, next_open_dates)

    with closing(get_conn()) as conn:
        _ensure_table(conn)
        upsert_features(conn, feats)
        # 滞后回填：把「本日自身涨跌/承接」写进前一交易日的 next_* 列。
        # 空洞自愈（2026-10-08 审查 P3#2）：此前只补紧邻前一行——前一日
        # bar 延迟未发布时跳过，之后该行永久 NULL（9/30 实证）。改为对本
        # 日之前、next_* 为 NULL 且「紧邻下一交易日=本日」之外的空洞按
        # 各自次日 bar 补扫；当日紧邻行仍走零额外请求的快路径。
        _backfill_next_holes(conn, td_iso, feats)
        conn.commit()
    return feats


def _next_open_reception_of(next_td_compact: str) -> int | None:
    """next_td（compact）的首桶承接宽度——空洞补扫用（调用方已定位次日）。"""
    from limit_pool_snapshots import open_reception_width

    return open_reception_width(_compact_to_iso(next_td_compact), "up")


def _compact_to_iso(c: str) -> str:
    return f"{c[:4]}-{c[4:6]}-{c[6:]}"


def _calendar_next_trade_date(td_compact: str) -> str | None:
    """交易日历口径的下一开市日（用于空洞补扫定位次日）。"""
    from datetime import timedelta

    base = datetime.strptime(td_compact, "%Y%m%d")
    try:
        cal = tc.pro.trade_cal(
            exchange="SSE",
            start_date=(base + timedelta(days=1)).strftime("%Y%m%d"),
            end_date=(base + timedelta(days=20)).strftime("%Y%m%d"),
            is_open="1", fields="cal_date",
        )
        if cal is None or len(cal) == 0:
            return None
        return min(str(v) for v in cal["cal_date"].tolist())
    except Exception:
        logger.exception("daily_features_next_trade_date_failed date=%s", td_compact)
        return None


def _backfill_next_holes(conn, td_iso: str, feats: dict) -> None:
    """next_* 空洞补扫：紧邻前一行走快路径（当日 feats 已在手）；
    更早的 NULL 空洞行按各自次日 bar 补（幂等：NULL 不覆盖已回填值）。"""
    prev = conn.execute(
        """SELECT trade_date FROM daily_regime_features
           WHERE trade_date < ? ORDER BY trade_date DESC LIMIT 1""",
        (td_iso,),
    ).fetchone()
    if prev and feats.get("own_index_pct") is not None:
        conn.execute(
            """UPDATE daily_regime_features
               SET next_index_pct=COALESCE(next_index_pct, ?),
                   next_open_reception=COALESCE(next_open_reception, ?),
                   updated_at=datetime('now','localtime')
               WHERE trade_date=?""",
            (feats["own_index_pct"], feats["open_reception"], prev["trade_date"]),
        )
    # 更早的空洞行（此前单点失败遗留）：逐行取次日 bar 补。次日晚于本次
    # sync 日 = bar 必未发布，跳过留待未来 sync 自愈。
    holes = conn.execute(
        """SELECT trade_date FROM daily_regime_features
           WHERE trade_date < ? AND next_index_pct IS NULL
           ORDER BY trade_date DESC LIMIT 3""",
        (prev["trade_date"] if prev else td_iso,),
    ).fetchall()
    td_compact = td_iso.replace("-", "")
    for hole in holes:
        hole_iso = hole["trade_date"]
        next_td = _calendar_next_trade_date(hole_iso.replace("-", ""))
        if not next_td or next_td > td_compact:
            continue
        try:
            row = _index_row(next_td)
        except Exception:
            logger.exception("daily_features_hole_index_failed date=%s", next_td)
            continue
        if row is None:
            continue
        reception = _next_open_reception_of(next_td)
        conn.execute(
            """UPDATE daily_regime_features
               SET next_index_pct=COALESCE(next_index_pct, ?),
                   next_open_reception=COALESCE(next_open_reception, ?),
                   updated_at=datetime('now','localtime')
               WHERE trade_date=?""",
            (row["pct"], reception, hole_iso),
        )


def backfill_daily_features(max_days: int = 30) -> int:
    """历史回填：桶快照覆盖期（8/17 起）到昨日的每个交易日。幂等可重跑。"""
    import limit_pool_snapshots as lps

    with closing(get_conn()) as conn:
        _ensure_table(conn)
        dates = [r["trade_date"] for r in conn.execute(
            "SELECT DISTINCT trade_date FROM market_limit_snapshots "
            "WHERE direction='up' ORDER BY trade_date DESC LIMIT ?",
            (max_days,),
        )]
    done = 0
    today_iso = datetime.now().strftime("%Y-%m-%d")
    for d in reversed(dates):
        if d >= today_iso:
            continue  # 今日行由收盘后 sync 写，回填跳过
        try:
            sync_daily_features(d.replace("-", ""))
            done += 1
        except Exception:
            logger.exception("daily_features_backfill_failed date=%s", d)
    return done
