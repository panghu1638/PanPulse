# -*- coding: utf-8 -*-
"""盘中全天按分类止盈观察引擎（2026-12-10 立项 · 纯观察提醒与播报层）。

定位与红线（架构宪法第 1/2 节）：
- 纯观察/语音提示信号，**严禁接入任何服务端买入/持仓硬纪律闸链**；
- 全天 09:35–14:45 实时评估，补齐 T0 v3.1 早盘 45 分钟后及「一刀切逼空免卖」的盲区；
- 按 sector_family 主题阵营归入 4 类实战操盘分类（进攻科技 / 内需消费 / 周期制造 / 防御红利），
  针对不同阵营采用差异化止盈判定与极简语音口播；
- 每笔触发按 (trade_date, code, signal_kind) 幂等落入影子台账 intraday_takeprofit_ledger，
  积累 ≥20 个交易日后按收盘回撤与 T+1 开盘口径证伪校准。
"""
from __future__ import annotations

import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta

import sector_family

logger = logging.getLogger(__name__)

# 全局开关：测试环境由根 conftest 默认关闭，生产恒开。
TAKEPROFIT_ENABLED = True

# ---- 预注册观察阈值（2026-12-10 预注册，待影子台账 ≥20 交易日结算证伪）----
BROKEN_RATE_BREAK_PCT = 30.0          # 全市场炸板率 ≥30% 解除逼空护盾
DEV_BREAK_PCT = -1.0                  # 个股跌破分时均价 ≤-1.0% 解除单票护盾
BOARD_PULLBACK_BREAK_PCT = 3.0        # 所属板块峰后回撤 ≥3.0% 且破均价解除单票护盾
ZHA_BAN_DROP_PCT = 3.0                # 炸板后较涨停回撤 ≥3.0%

SPIKE_START_HHMM = "10:15"            # 午盘/盘中孤拉高抛接棒 T0 早盘窗（09:33~10:15）
SPIKE_LOOKBACK_BARS = 4               # 近 1~4 根分钟线见上轨高点后拐头
SPIKE_VOL_MULT = 3.0                  # 脉冲分钟成交额 ≥ 前 10 根均额 3 倍视为爆量滞涨
SPIKE_BOARD_DELTA_PCT = -0.5          # 所属板块近 20m 跳水 ≤-0.5%
SPIKE_BOARD_PULLBACK_PCT = 1.5        # 或所属板块自峰值回撤 ≥1.5%
SPIKE_TURN_RATIO = 0.996              # 较近 4 根高点回落 ≥0.4%

FLOW_PEAK_MIN_YUAN = 50_000_000.0     # 盈利票峰后回吐门槛：峰值 ≥5000 万
FLOW_GIVEBACK_MIN_YUAN = 30_000_000.0 # 绝对回吐 ≥3000 万
FLOW_GIVEBACK_RATIO = 0.15            # 且较峰值回吐 ≥15%
FLOW_20M_OUTFLOW_YUAN = 25_000_000.0  # 或连续两个 10m 窗净流出合计 ≥2500 万
FLOW_HIGH_DROP_PCT = 2.5              # 配合自日内高点回撤 ≥2.5%
FLOW_DEV_MAX_PCT = 0.3                # 或回踩分时均价附近（≤+0.3%）

DEFENSE_BOARD_DELTA_PCT = 0.3         # 防御红利近 20m 逆势拉升 ≥+0.3%
DEFENSE_TECH_PULLBACK_PCT = 2.0       # 科技阵营峰后回撤 ≥2.0%
CONSUMER_BOARD_MIN_PCT = 2.0          # 消费主线偏强门槛
CONSUMER_LAG_EXCESS_PP = -2.0         # 个股明显掉队门槛

SPEED_5M_THRESHOLD = 2.0              # 对齐 watchlist_monitor.SPEED_THRESHOLD

_DEFENSE_RE = re.compile(r"银行|保险|电力|绿电|煤炭|石油|高速|公用事业|红利|铁路|港口|水务")
_OFFENSE_RE = re.compile(r"机器人|半导体|芯片|通信|算力|CPO|AI|光模块|券商|证券|光刻|存储|软件|计算机|消费电子|封装")

_OFFENSE_FAMILIES = frozenset({"半导体电子", "通信算力", "军工航天", "券商"})
_CONSUMER_FAMILIES = frozenset({"消费白酒", "医药医疗", "养殖业", "种植业"})

CATEGORY_LABELS = {
    "offense": "进攻科技",
    "consumer": "内需消费",
    "cyclical": "周期制造",
    "defense": "防御红利",
}


def _f(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def classify_trade_category(industry: str | None) -> tuple[str, str]:
    """单源复用 sector_family，将行业归为 4 大盘中操盘分类。"""
    name = str(industry or "").strip()
    if not name:
        return "cyclical", CATEGORY_LABELS["cyclical"]
    # 纯防御红利优先（如银行/保险/电力/煤炭/石油），防止被新能源电力或金融地产混归
    if _DEFENSE_RE.search(name):
        return "defense", CATEGORY_LABELS["defense"]
    family = sector_family.family_of(name)
    if family in _OFFENSE_FAMILIES or _OFFENSE_RE.search(name):
        return "offense", CATEGORY_LABELS["offense"]
    if family in _CONSUMER_FAMILIES:
        return "consumer", CATEGORY_LABELS["consumer"]
    return "cyclical", CATEGORY_LABELS["cyclical"]


def _is_sealed(row: dict) -> bool:
    price, limit_up = _f(row.get("price")), _f(row.get("limit_up"))
    return bool(price is not None and limit_up is not None and price >= limit_up - 0.005)


def _is_zha_ban(row: dict) -> bool:
    if any(s.get("key") == "zha_ban" for s in row.get("signals") or []):
        return True
    price, high, limit_up = _f(row.get("price")), _f(row.get("high")), _f(row.get("limit_up"))
    return bool(
        price is not None and high is not None and limit_up is not None
        and high >= limit_up - 0.005 and price < limit_up - 0.005
    )


def compute_speed_5m_from_bars(bars: list[dict] | None) -> float | None:
    """东财 f11 缺失时，用 1 分钟分时 bars 兜底计算近 5 分钟涨速（%）。"""
    if not bars or len(bars) < 6:
        return None
    c_now = _f(bars[-1].get("close"))
    c_prev = _f(bars[-6].get("close"))
    if c_now is None or c_prev is None or c_prev <= 0:
        return None
    return round((c_now / c_prev - 1.0) * 100.0, 2)


def evaluate_squeeze_shield(
    row: dict,
    market_ctx: dict | None = None,
    board_info: dict | None = None,
) -> dict:
    """条件破盾判定：识别大盘转折破盾与单票破位破盾，取代一刀切逼空免卖。"""
    mctx = market_ctx or {}
    binfo = board_info or {}

    market_broken = False
    market_broken_reason: str | None = None
    broken_rate = _f(mctx.get("broken_rate_pct"))
    if mctx.get("reversal_revoked"):
        market_broken = True
        market_broken_reason = (
            f"反转证伪·炸板{broken_rate:.0f}%" if broken_rate is not None and broken_rate >= BROKEN_RATE_BREAK_PCT
            else "反转证伪"
        )
    elif broken_rate is not None and broken_rate >= BROKEN_RATE_BREAK_PCT:
        market_broken = True
        market_broken_reason = f"炸板率{broken_rate:.0f}%≥30%"

    reasons: list[str] = []
    if market_broken and market_broken_reason:
        reasons.append(market_broken_reason)

    verdict_kind = str((row.get("verdict") or {}).get("verdict") or "")
    avg_dev = _f(row.get("avg_dev_pct"))
    board_pullback = _f(binfo.get("pullback_pct"))
    if board_pullback is None:
        board_pullback = _f(row.get("board_pullback_pct"))

    if _is_zha_ban(row):
        reasons.append("炸板回落")
    if verdict_kind == "dump":
        reasons.append("疑似出货")
    elif verdict_kind == "trap":
        reasons.append("疑似诱多")
    if avg_dev is not None and avg_dev <= DEV_BREAK_PCT:
        reasons.append(f"破均价{avg_dev:.1f}%")
    if board_pullback is not None and board_pullback >= BOARD_PULLBACK_BREAK_PCT and (avg_dev is not None and avg_dev < 0):
        reasons.append(f"板块回撤{board_pullback:.1f}%")

    return {
        "market_broken": market_broken,
        "market_broken_reason": market_broken_reason,
        "stock_broken": bool(reasons),
        "broken_reason": " · ".join(reasons[:2]) if reasons else None,
    }


def _default_rail_pct(code: str, row: dict) -> float:
    t0_rail = _f((row.get("t0") or {}).get("rail_pct"))
    if t0_rail is not None and t0_rail > 0:
        return t0_rail
    return 2.6 if str(code).startswith(("30", "68")) else 1.5


def _detect_spike_diverge(
    row: dict,
    bars: list[dict] | None,
    board_info: dict | None,
    market_broken: bool,
) -> dict | None:
    """午后/盘中逆板块孤拉高抛（专治趋势中军午后脱离均价脉冲拐头）。"""
    if not bars or len(bars) < 6:
        return None
    last_bar = bars[-1]
    last_t = str(last_bar.get("t") or "")
    if not last_t or last_t < SPIKE_START_HHMM:
        return None
    prev_bar = bars[-2]
    c_now = _f(last_bar.get("close"))
    c_prev = _f(prev_bar.get("close"))
    if c_now is None or c_prev is None:
        return None

    day_high = max((_f(b.get("high")) or _f(b.get("close")) or 0.0) for b in bars)
    if day_high <= 0:
        return None

    rail_pct = _default_rail_pct(str(row.get("code") or ""), row)
    recent = bars[-SPIKE_LOOKBACK_BARS:]
    recent_high = max((_f(b.get("high")) or _f(b.get("close")) or 0.0) for b in recent)
    if recent_high < day_high * 0.998:
        return None

    # 寻找近 1~4 根中触发上轨冲高的脉冲根
    spike_idx: int | None = None
    spike_dev: float | None = None
    for offset in range(len(recent) - 1, -1, -1):
        idx = len(bars) - len(recent) + offset
        b = bars[idx]
        avg = _f(b.get("avg"))
        bc = _f(b.get("close"))
        bh = _f(b.get("high")) or bc
        if avg is None or avg <= 0 or bc is None or bh is None:
            continue
        dev_c = (bc / avg - 1.0) * 100.0
        dev_h = (bh / avg - 1.0) * 100.0
        if max(dev_c, dev_h) >= rail_pct:
            spike_idx = idx
            spike_dev = max(dev_c, dev_h)
            break

    if spike_idx is None or spike_dev is None:
        return None

    # 拐头确认：现价低于前一根收盘，或已较近 4 根高点回落 ≥0.4%
    turned_down = (c_now < c_prev) or (c_now <= recent_high * SPIKE_TURN_RATIO)
    if not turned_down:
        return None

    # 孤拉/背离确认（防卖飞真主升）：板块走弱 / 爆量滞涨 / 大盘破盾 三选一
    binfo = board_info or {}
    b_delta = _f(binfo.get("delta_pct_chg"))
    if b_delta is None:
        b_delta = _f(row.get("board_delta_pct"))
    b_pullback = _f(binfo.get("pullback_pct"))
    if b_pullback is None:
        b_pullback = _f(row.get("board_pullback_pct"))

    reasons: list[str] = []
    if b_delta is not None and b_delta <= SPIKE_BOARD_DELTA_PCT:
        reasons.append(f"板块20m{b_delta:+.1f}%")
    elif b_pullback is not None and b_pullback >= SPIKE_BOARD_PULLBACK_PCT:
        reasons.append(f"板块回撤{b_pullback:.1f}%")

    # 爆量滞涨：脉冲根成交额 ≥ 前 10 根均值成交额 3 倍
    if spike_idx >= 5:
        prior = bars[max(0, spike_idx - 10):spike_idx]
        prior_amts = [_f(b.get("amount")) or 0.0 for b in prior if (_f(b.get("amount")) or 0.0) > 0]
        spike_amt = _f(bars[spike_idx].get("amount")) or 0.0
        if len(prior_amts) >= 5 and spike_amt > 0:
            avg_amt = sum(prior_amts) / len(prior_amts)
            if avg_amt > 0 and spike_amt >= avg_amt * SPIKE_VOL_MULT:
                reasons.append(f"{spike_amt / avg_amt:.1f}倍爆量")

    if market_broken:
        reasons.append("大盘转防守")

    if not reasons:
        return None

    detail = f"均差+{spike_dev:.1f}%拐头 · {' '.join(reasons[:2])}"
    return {
        "key": "tp_spike_diverge",
        "label": "高抛止盈·逆板冲高",
        "level": "down",
        "detail": detail,
        "hhmm": last_t,
    }


def _detect_flow_giveback(
    row: dict,
    flow_samples: list[tuple[float, float]] | None,
) -> dict | None:
    """盈利票峰后主力连撤止盈（补齐 classify_stock_outflow 写死 main_net<0 的死角）。"""
    price, high = _f(row.get("price")), _f(row.get("high"))
    avg_dev = _f(row.get("avg_dev_pct"))
    high_drop_pct = ((high - price) / high * 100.0) if (high and price and high > 0) else 0.0
    price_weak = (high_drop_pct >= FLOW_HIGH_DROP_PCT) or (avg_dev is not None and avg_dev <= FLOW_DEV_MAX_PCT)
    if not price_weak:
        return None

    reason: str | None = None
    if flow_samples and len(flow_samples) >= 3:
        values = [float(v) for _, v in flow_samples]
        peak_val = max(values)
        cur_val = values[-1]
        giveback = peak_val - cur_val
        if peak_val >= FLOW_PEAK_MIN_YUAN and giveback >= FLOW_GIVEBACK_MIN_YUAN:
            ratio = giveback / peak_val
            if ratio >= FLOW_GIVEBACK_RATIO:
                reason = f"主力峰{peak_val / 1e8:+.2f}亿→{cur_val / 1e8:+.2f}亿(撤{giveback / 1e4:.0f}万)"

    if reason is None:
        d10 = _f(row.get("main_delta_10m"))
        d10_prev = _f(row.get("main_delta_10m_prev"))
        main_net = _f(row.get("main_net"))
        if (
            d10 is not None and d10_prev is not None
            and d10 < 0 and d10_prev < 0
            and -(d10 + d10_prev) >= FLOW_20M_OUTFLOW_YUAN
            and main_net is not None and main_net > 0
        ):
            reason = f"20分连撤{-(d10 + d10_prev) / 1e4:.0f}万"

    if reason is None:
        return None

    return {
        "key": "tp_flow_giveback",
        "label": "减仓止盈·主力连撤",
        "level": "down",
        "detail": reason,
    }


def evaluate_takeprofit(
    row: dict,
    bars: list[dict] | None = None,
    flow_samples: list[tuple[float, float]] | None = None,
    board_info: dict | None = None,
    market_ctx: dict | None = None,
) -> dict:
    """纯函数：全天按分类止盈评估（零未来函数、无副作用）。"""
    category, category_label = classify_trade_category(row.get("industry"))
    shield = evaluate_squeeze_shield(row, market_ctx, board_info)
    hhmm = str((bars[-1].get("t") if bars else None) or (row.get("verdict") or {}).get("hhmm") or "")
    price = _f(row.get("price"))

    base = {
        "category": category,
        "category_label": category_label,
        "shield_broken": shield["stock_broken"],
        "broken_reason": shield["broken_reason"],
        "market_broken": shield["market_broken"],
        "market_broken_reason": shield["market_broken_reason"],
        "primary_signal": None,
        "signals": [],
        "hhmm": hhmm,
        "price": price,
    }

    # 封板状态不出止盈卖点（封单衰减另由 seal_decay 通道独立预警）
    if _is_sealed(row):
        return base

    signals: list[dict] = []
    verdict = row.get("verdict") or {}
    verdict_kind = str(verdict.get("verdict") or "")
    votes = verdict.get("votes") or {}
    avg_dev = _f(row.get("avg_dev_pct"))
    limit_up = _f(row.get("limit_up"))
    binfo = board_info or {}
    b_pullback = _f(binfo.get("pullback_pct"))
    if b_pullback is None:
        b_pullback = _f(row.get("board_pullback_pct"))
    b_delta = _f(binfo.get("delta_pct_chg"))
    if b_delta is None:
        b_delta = _f(row.get("board_delta_pct"))

    # 1) 炸板破均先止盈（全分类、无视逼空护盾）
    has_zha_ban_tp = False
    if _is_zha_ban(row):
        drop_from_limit = ((limit_up - price) / limit_up * 100.0) if (limit_up and price and limit_up > 0) else 0.0
        if (
            (avg_dev is not None and avg_dev < 0)
            or verdict_kind == "trap"
            or (drop_from_limit >= ZHA_BAN_DROP_PCT and votes.get("seal") == -1)
        ):
            parts = []
            if avg_dev is not None and avg_dev < 0:
                parts.append(f"均差{avg_dev:.1f}%")
            if b_pullback is not None and b_pullback >= 2.0:
                parts.append(f"板块回撤{b_pullback:.1f}%")
            if verdict_kind == "trap":
                parts.append("诱多确认")
            signals.append({
                "key": "tp_zha_ban",
                "label": "先止盈·炸板破均",
                "level": "down",
                "detail": " · ".join(parts) or "炸板未回封",
            })
            has_zha_ban_tp = True

    # 2) 诱多 / 出货风险先止盈（全分类，未重复出炸板止盈时）
    if not has_zha_ban_tp and verdict_kind in ("trap", "dump"):
        signals.append({
            "key": "tp_verdict_risk",
            "label": "先止盈·疑似出货" if verdict_kind == "dump" else "先止盈·疑似诱多",
            "level": "down",
            "detail": f"均差{avg_dev:+.1f}%" if avg_dev is not None else "盘中判词转空",
        })

    # 3) 进攻弹性类：午后/盘中逆板块孤拉高抛
    if category == "offense":
        spike_sig = _detect_spike_diverge(row, bars, binfo, shield["market_broken"])
        if spike_sig is not None:
            signals.append({
                "key": spike_sig["key"],
                "label": spike_sig["label"],
                "level": spike_sig["level"],
                "detail": spike_sig["detail"],
            })

    # 4) 进攻 / 消费 / 制造：盈利票峰后主力连撤止盈
    if category in ("offense", "consumer", "cyclical"):
        flow_sig = _detect_flow_giveback(row, flow_samples)
        if flow_sig is not None:
            signals.append(flow_sig)

    # 5) 防御红利类：科技大回撤时逆势急拉护盘脉冲（不追/可高抛做T）
    if category == "defense":
        tech_pb = _f((market_ctx or {}).get("tech_pullback_pct")) or 0.0
        pct_chg = _f(row.get("pct_chg"))
        if (
            b_delta is not None and b_delta >= DEFENSE_BOARD_DELTA_PCT
            and ((avg_dev is not None and avg_dev >= 1.0) or (pct_chg is not None and pct_chg >= 1.2))
            and (tech_pb >= DEFENSE_TECH_PULLBACK_PCT or shield["market_broken"])
        ):
            signals.append({
                "key": "tp_defense_pulse",
                "label": "护盘脉冲·不追",
                "level": "warn",
                "detail": f"防御20m{b_delta:+.2f}% · 均差{avg_dev:+.1f}%" if avg_dev is not None else f"防御20m{b_delta:+.2f}%",
            })

    # 6) 内需消费类：主线强但个股明显掉队破均
    if category == "consumer":
        board_pct = _f(row.get("board_pct"))
        excess = _f(row.get("excess"))
        if (
            board_pct is not None and board_pct >= CONSUMER_BOARD_MIN_PCT
            and (b_pullback is None or b_pullback < 2.0)
            and excess is not None and excess <= CONSUMER_LAG_EXCESS_PP
            and avg_dev is not None and avg_dev < 0
        ):
            signals.append({
                "key": "tp_lag_sector",
                "label": "弱于主线·降档",
                "level": "warn",
                "detail": f"跑输板块{excess:.1f}pp · 破均价",
            })

    base["signals"] = signals
    base["primary_signal"] = signals[0]["key"] if signals else None
    return base


# ---------------------------------------------------------------- 影子台账

_LEDGER_SQL = """
CREATE TABLE IF NOT EXISTS intraday_takeprofit_ledger (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_date         TEXT NOT NULL,
    code               TEXT NOT NULL,
    name               TEXT DEFAULT '',
    category           TEXT DEFAULT '',
    signal_kind        TEXT NOT NULL,
    hhmm               TEXT DEFAULT '',
    price              REAL,
    reason             TEXT DEFAULT '',
    board_pullback_pct REAL,
    created_at         TEXT DEFAULT '',
    UNIQUE(trade_date, code, signal_kind)
)
"""


def ensure_table(conn) -> None:
    conn.execute(_LEDGER_SQL)


def record_signals(entries: list[dict], today_iso: str, conn_factory) -> int:
    """按 (trade_date, code, signal_kind) 幂等落库（同票同日同信号只记首条）。"""
    if not entries:
        return 0
    with closing(conn_factory()) as conn:
        ensure_table(conn)
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%S")
        before = conn.total_changes
        conn.executemany(
            "INSERT OR IGNORE INTO intraday_takeprofit_ledger"
            " (trade_date, code, name, category, signal_kind, hhmm, price, reason, board_pullback_pct, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    today_iso,
                    str(e["code"]),
                    e.get("name") or "",
                    e.get("category") or "",
                    str(e["signal_kind"]),
                    e.get("hhmm") or "",
                    e.get("price"),
                    e.get("reason") or "",
                    e.get("board_pullback_pct"),
                    now_iso,
                )
                for e in entries
            ],
        )
        conn.commit()
        return conn.total_changes - before


# ---------------------------------------------------------------- 本地市场上下文

def _load_market_context(today_iso: str, conn_factory) -> tuple[dict, dict[str, dict]]:
    """纯读本地库构造大盘转折状态与全板块回撤/边际索引（零外网请求）。"""
    mctx: dict = {
        "broken_rate_pct": None,
        "reversal_revoked": False,
        "tech_pullback_pct": 0.0,
    }
    board_map: dict[str, dict] = {}

    # 1) 最新炸板率（来自 market_limit_snapshots）
    try:
        with closing(conn_factory()) as conn:
            row = conn.execute(
                "SELECT bucket_ts FROM market_limit_snapshots WHERE trade_date=? ORDER BY bucket_ts DESC LIMIT 1",
                (today_iso,),
            ).fetchone()
            if row:
                bucket = row[0]
                counts = dict(conn.execute(
                    "SELECT direction, total FROM market_limit_snapshots WHERE trade_date=? AND bucket_ts=?",
                    (today_iso, bucket),
                ).fetchall())
                up_n = int(counts.get("up") or 0)
                brk_n = int(counts.get("broken") or 0)
                if up_n + brk_n >= 5:
                    mctx["broken_rate_pct"] = round(brk_n / (up_n + brk_n) * 100.0, 1)
    except Exception:
        logger.debug("takeprofit_limit_rate_failed", exc_info=True)

    # 2) 反转证伪状态（来自 intraday_reversal_unlock，只读本地态）
    try:
        import intraday_reversal_unlock as iru

        unlock = iru.get_intraday_reversal_unlock(today_iso)
        if isinstance(unlock, dict) and unlock.get("stage") == "revoked":
            mctx["reversal_revoked"] = True
    except Exception:
        logger.debug("takeprofit_unlock_state_failed", exc_info=True)

    # 3) 全板块近 20m 边际 + 峰谷回撤（来自 sector_balance_timeline 本地读）
    try:
        import sector_balance_timeline as sbt

        with closing(conn_factory()) as conn:
            delta = sbt.get_intraday_balance_delta(today_iso, conn=conn)
        items = ((delta or {}).get("latest_frame") or {}).get("items") or []
        tech_max_pb = 0.0
        for it in items:
            entry = {
                "board_code": it.get("board_code"),
                "sector": it.get("sector"),
                "window_flow_yi": it.get("delta_net_yi"),
                "delta_pct_chg": it.get("delta_pct_chg"),
                "pullback_pct": it.get("pullback_pct"),
                "peak_pct": it.get("peak_pct"),
                "flow_yi": it.get("today_net_yi"),
            }
            if it.get("board_code"):
                board_map[str(it["board_code"])] = entry
            for k in (it.get("sector"), it.get("sector_display")):
                if k:
                    board_map[str(k)] = entry
            if it.get("side") == "technology" and not it.get("is_dynamic"):
                pb = _f(it.get("pullback_pct"))
                if pb is not None and pb > tech_max_pb:
                    tech_max_pb = pb
        mctx["tech_pullback_pct"] = tech_max_pb
    except Exception:
        logger.debug("takeprofit_balance_delta_failed", exc_info=True)

    return mctx, board_map


def _lookup_board_info(row: dict, board_map: dict[str, dict]) -> dict | None:
    for key in (row.get("board_code"), row.get("industry")):
        if key and str(key) in board_map:
            return board_map[str(key)]
    return None


def ts_seconds_to_hhmm(ts_sec: float, trade_date: str) -> str:
    """将 watchlist_monitor 的交易秒数（09:30=0, 午休折叠 7200=13:00）还原为 HH:MM。"""
    base = datetime.strptime(trade_date, "%Y-%m-%d").replace(hour=9, minute=30, second=0)
    if ts_sec <= 7200.0:
        dt = base + timedelta(seconds=ts_sec)
    else:
        dt = base.replace(hour=13, minute=0) + timedelta(seconds=ts_sec - 7200.0)
    return dt.strftime("%H:%M")


def attach_takeprofit_signals(stocks: list[dict], payload: dict, conn_factory) -> None:
    """自选快照编排：附加分类、破盾态、全天分类止盈观察灯与 speed_5m 兜底。"""
    if not TAKEPROFIT_ENABLED or not payload.get("in_session"):
        return
    today_iso = str(payload.get("today") or "")
    if not today_iso:
        return
    active = [r for r in stocks if not r.get("suspended") and r.get("price") is not None]
    if not active:
        return

    mctx, board_map = _load_market_context(today_iso, conn_factory)

    def _eval_one(row: dict) -> tuple[dict, float | None]:
        code = str(row["code"])
        bars: list[dict] = []
        try:
            import pull_trap_verdict

            bars = pull_trap_verdict.fetch_trends(code)
        except Exception:
            bars = []
        flow_samples: list[tuple[float, float]] = []
        try:
            import watchlist_monitor as wm

            if hasattr(wm, "get_ths_flow_samples"):
                flow_samples = wm.get_ths_flow_samples(code, today_iso)
        except Exception:
            flow_samples = []
        speed_fallback = compute_speed_5m_from_bars(bars) if row.get("speed_5m") is None else None
        binfo = _lookup_board_info(row, board_map)
        res = evaluate_takeprofit(row, bars, flow_samples, binfo, mctx)
        return res, speed_fallback

    with ThreadPoolExecutor(max_workers=6, thread_name_prefix="watch-tp") as pool:
        results = list(pool.map(_eval_one, active))

    entries: list[dict] = []
    market_broken_reason: str | None = None
    for row, (res, speed_fallback) in zip(active, results):
        if res.get("market_broken") and res.get("market_broken_reason"):
            market_broken_reason = res["market_broken_reason"]

        row["trade_category"] = res["category"]
        row["trade_category_label"] = res["category_label"]
        row["take_profit"] = res

        # 若 T0 块存在且单票破盾，写回破盾状态供前端把「逼空免卖」翻转为「护盾已破」
        if res["shield_broken"] and isinstance(row.get("t0"), dict):
            row["t0"]["squeeze_broken"] = True
            row["t0"]["squeeze_broken_reason"] = res["broken_reason"]

        existing_keys = {s.get("key") for s in row.get("signals") or []}
        new_signals = list(row.get("signals") or [])

        # speed_5m 兜底复活 急拉/跳水 信号
        if speed_fallback is not None and row.get("speed_5m") is None:
            row["speed_5m"] = speed_fallback
            if speed_fallback >= SPEED_5M_THRESHOLD and "surge" not in existing_keys:
                new_signals.append({"key": "surge", "label": "急拉", "level": "up", "detail": f"{speed_fallback:+.2f}%"})
                existing_keys.add("surge")
            elif speed_fallback <= -SPEED_5M_THRESHOLD and "dive" not in existing_keys:
                new_signals.append({"key": "dive", "label": "跳水", "level": "down", "detail": f"{speed_fallback:+.2f}%"})
                existing_keys.add("dive")

        binfo = _lookup_board_info(row, board_map) or {}
        for sig in res["signals"]:
            if sig["key"] in existing_keys:
                continue
            new_signals.append(sig)
            existing_keys.add(sig["key"])
            entries.append({
                "code": str(row["code"]),
                "name": row.get("name") or "",
                "category": res["category"],
                "signal_kind": sig["key"],
                "hhmm": res.get("hhmm") or "",
                "price": res.get("price"),
                "reason": sig.get("detail") or sig.get("label") or "",
                "board_pullback_pct": _f(binfo.get("pullback_pct")),
            })
        row["signals"] = new_signals

    if market_broken_reason:
        payload["squeeze_broken_reason"] = market_broken_reason

    if entries:
        try:
            record_signals(entries, today_iso, conn_factory)
        except Exception:
            logger.exception("takeprofit_ledger_failed")
