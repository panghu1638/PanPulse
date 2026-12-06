"""市场GPS单测：相似日最近邻 / 排除窗 / 置信档 / 降级 / API 契约。

合成数据直测纯函数与临时库路径；不触生产库（db.DB_PATH → tmp_path）、
不产生任何真实网络请求（index_daily 打桩）。
"""

# PEP 604 注解惰性化（系统 python3.9 定义期求值兼容，CI 3.12 零影响）2026-10-17
from __future__ import annotations

import math
import os
import sqlite3
import sys
from datetime import date as date_cls, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

os.environ.setdefault("TUSHARE_TOKEN", "test-token")  # stocks_api→tushare_client 链路需要

import db  # noqa: E402
import market_gps  # noqa: E402
import market_main_fund  # noqa: E402

# ---------------- 合成数据 ----------------
# 13 维基形（贴近真实量级）+ 每维不同相位的正弦扰动，保证窗内每维有方差。
# 节前窗口（pre_holiday_day）与真实数据一致：多数日 NULL，全缺走显性降维。

_DIM_BASE = {
    "limit_up": 50.0, "limit_down": 10.0, "zha_ban_rate": 25.0,
    "highest_board": 5.0, "multi_board_count": 12.0, "promotion_rate": 30.0,
    "up_ratio": 55.0, "amount_percentile": 50.0, "open_reception": 20.0,
    "intraday_rally_pct": 0.8, "tail_giveback_pct": 200.0, "main_net_ratio": -1.0,
}
_DIM_AMP = {
    "limit_up": 15.0, "limit_down": 5.0, "zha_ban_rate": 8.0,
    "highest_board": 1.5, "multi_board_count": 4.0, "promotion_rate": 10.0,
    "up_ratio": 12.0, "amount_percentile": 20.0, "open_reception": 6.0,
    "intraday_rally_pct": 0.5, "tail_giveback_pct": 80.0, "main_net_ratio": 2.0,
}
_PULSE_DIMS = ("limit_up", "limit_down", "zha_ban_rate", "highest_board",
               "multi_board_count", "promotion_rate", "up_ratio", "amount_percentile")
_REGIME_DIMS = ("open_reception", "intraday_rally_pct", "tail_giveback_pct",
                "pre_holiday_day")
# 主力净占比（2026-11-13 换源）：取自 Tushare 档 market_main_fund_daily，不再读 regime.main_net_yi
_FUND_DIMS = ("main_net_ratio",)
_NON_PULSE_DIMS = _REGIME_DIMS + _FUND_DIMS


def _weekday_dates(n: int, start: str = "2026-01-05") -> list[str]:
    day = date_cls.fromisoformat(start)
    out: list[str] = []
    while len(out) < n:
        if day.weekday() < 5:
            out.append(day.isoformat())
        day += timedelta(days=1)
    return out


def _wobble(i: int, k: int, scale: float) -> float:
    """混合频率扰动：单一频率在 80 日窗内会有 ~2π/ω 的近似复现期（相邻日
    自相似假阳性），双频乘积破坏周期性。"""
    return (
        math.sin(0.5 * i + 1.3 * k) * math.cos(0.23 * i + 0.7 * k) * scale
    )


def _raw_row(source_i: int, scale: float = 1.0, nulls: frozenset = frozenset()) -> dict:
    """合成一个交易日的合并原始行（pulse 列 + regime 列）。
    scale=0 基形、1 原形、负值反向形；nulls 指定置 None 的维度。"""
    row: dict = {}
    for k, key in enumerate(_DIM_BASE):
        row[key] = None if key in nulls else round(
            _DIM_BASE[key] + _DIM_AMP[key] * _wobble(source_i, k, scale), 2
        )
    row["pre_holiday_day"] = None  # 与真实数据一致：非节前窗口恒 NULL
    # 涨跌比由 up/flat/down 家数派生（assembled 的 up_ratio 口径）
    total = 5000
    up = round(total / 100 * (row["up_ratio"] if row["up_ratio"] is not None else 55.0))
    flat = 500
    row["up"], row["flat"], row["down"] = up, flat, total - up - flat
    return row


def synth_features(dates: list[str], plan: dict | None = None) -> dict[str, dict]:
    """按 plan={index: (source_i, scale, nulls)} 装配特征矩阵；缺省 (i, 1.0, ())。"""
    merged: dict[str, dict] = {}
    for i, d in enumerate(dates):
        source_i, scale, nulls = plan.get(i, (i, 1.0, frozenset()))
        merged[d] = _raw_row(source_i, scale, frozenset(nulls))
    return market_gps.assemble_day_features(merged, merged, merged)


# ---------------- 临时库 ----------------

_PULSE_DDL = """
CREATE TABLE market_pulse_history (
  trade_date TEXT PRIMARY KEY,
  up INTEGER NOT NULL DEFAULT 0,
  flat INTEGER NOT NULL DEFAULT 0,
  down INTEGER NOT NULL DEFAULT 0,
  amount_yi REAL,
  amount_percentile REAL,
  limit_up INTEGER,
  limit_down INTEGER,
  highest_board INTEGER,
  multi_board_count INTEGER,
  previous_limit_up_count INTEGER,
  promoted_count INTEGER,
  promotion_rate REAL,
  next_day_premium_pct REAL,
  premium_sample_count INTEGER NOT NULL DEFAULT 0,
  operation_score INTEGER,
  phase TEXT DEFAULT '',
  zha_ban_count INTEGER,
  zha_ban_rate REAL,
  emotion_phase TEXT DEFAULT '',
  emotion_phase_label TEXT DEFAULT '',
  emotion_candidate TEXT DEFAULT '',
  emotion_streak INTEGER DEFAULT 0,
  updated_at TEXT DEFAULT (datetime('now','localtime'))
)
"""
_REGIME_DDL = """
CREATE TABLE daily_regime_features (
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
  updated_at TEXT NOT NULL
)
"""
_SIGNAL_DDL = """
CREATE TABLE radar_signals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts_code TEXT NOT NULL,
  signal_type TEXT DEFAULT '',
  signal_date TEXT NOT NULL,
  stage TEXT DEFAULT '',
  next_day_return_pct REAL,
  settled INTEGER DEFAULT 0,
  UNIQUE(ts_code, signal_date)
)
"""


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    """每个用例独立临时库 + 清空 GPS 模块缓存（防跨用例串档）。"""
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "reviews.db"))
    monkeypatch.setattr(market_gps, "_gps_cache", {})


def _make_db():
    conn = sqlite3.connect(db.DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute(_PULSE_DDL)
    conn.execute(_REGIME_DDL)
    conn.execute(_SIGNAL_DDL)
    market_main_fund.ensure_tables(conn)
    conn.commit()
    return conn


def _opt_int(value):
    return None if value is None else int(value)


def _insert_day(conn, d: str, row: dict, phase="", label="", candidate="", streak=0):
    conn.execute(
        """INSERT INTO market_pulse_history
           (trade_date, up, flat, down, amount_percentile, limit_up, limit_down,
            highest_board, multi_board_count, promotion_rate, zha_ban_rate,
            emotion_phase, emotion_phase_label, emotion_candidate, emotion_streak)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (d, row["up"], row["flat"], row["down"], row["amount_percentile"],
         _opt_int(row["limit_up"]), _opt_int(row["limit_down"]),
         _opt_int(row["highest_board"]), _opt_int(row["multi_board_count"]),
         row["promotion_rate"], row["zha_ban_rate"],
         phase, label, candidate, streak),
    )
    conn.execute(
        """INSERT INTO daily_regime_features
           (trade_date, open_reception, intraday_rally_pct, tail_giveback_pct,
            pre_holiday_day, updated_at)
           VALUES (?,?,?,?,?,datetime('now','localtime'))""",
        (d, _opt_int(row["open_reception"]),
         row["intraday_rally_pct"], row["tail_giveback_pct"],
         row["pre_holiday_day"]),
    )
    _insert_fund(conn, d, row["main_net_ratio"])


def _insert_fund(conn, d: str, ratio):
    """Tushare 档一行：四档买入各 50（成交额 200），主力卖出 100-2r → 净占比恰为 r%。缺档不写行。"""
    if ratio is None:
        return
    conn.execute(
        "INSERT INTO market_main_fund_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (d.replace("-", ""), "ready", 5500, 50.0, 50.0 - 2 * ratio, 50.0, 50.0,
         50.0, 50.0, 50.0, 50.0, None, "x"),
    )


def _seed_db(days: int, plan: dict | None = None, phases: dict | None = None):
    """灌合成库：days 个交易日全量特征；phases={index: (phase,label,candidate,streak)}。"""
    conn = _make_db()
    dates = _weekday_dates(days)
    for i, d in enumerate(dates):
        source_i, scale, nulls = (plan or {}).get(i, (i, 1.0, frozenset()))
        row = _raw_row(source_i, scale, frozenset(nulls))
        phase, label, candidate, streak = (phases or {}).get(i, ("", "", "", 0))
        _insert_day(conn, d, row, phase, label, candidate, streak)
    conn.commit()
    conn.close()
    return dates


# ---------------- 纯函数：最近邻正确性 ----------------

class TestFindAnalogs:
    def test_nearest_neighbor_hits_shape_twin(self):
        """3 个形状不同的历史日：近形孪生 A / 基形 B / 反向极端 C，Top1 必须命中 A。"""
        dates = _weekday_dates(80)
        query_i = 70
        plan = {
            30: (query_i, 0.98, frozenset()),   # A：查询日近形（微扰）
            40: (query_i, 0.0, frozenset()),    # B：基形（中距）
            50: (query_i, -2.5, frozenset()),   # C：反向极端（远）
        }
        features = synth_features(dates, plan)
        result = market_gps.find_analogs(features, dates, dates[query_i])

        assert result["analogs"], "全维度可用时必须出结果"
        assert result["analogs"][0]["date"] == dates[30]
        assert result["analogs"][0]["rank"] == 1
        sims = [a["similarity"] for a in result["analogs"]]
        assert sims == sorted(sims, reverse=True), "相似度随名次单调不增"
        # 节前窗口全缺 → 该维剔除，查询日可用 12/13 维，共同维度充足 → confirmed
        assert result["query_dims"] == 12
        assert all(a["confidence"] == "confirmed" for a in result["analogs"])
        assert all(a["common_dims"] == 12 for a in result["analogs"])

    def test_excludes_query_day_and_two_neighbors_each_side(self):
        """查询日 ±2 交易日内的完全同形日（距离≈0）绝不进结果，远位孪生正常命中。"""
        dates = _weekday_dates(80)
        query_i = 40
        plan = {
            38: (query_i, 1.0, frozenset()),
            39: (query_i, 1.0, frozenset()),
            41: (query_i, 1.0, frozenset()),
            42: (query_i, 1.0, frozenset()),
            50: (query_i, 1.0, frozenset()),   # 查询日之后远位孪生：未来数据，必须排除
            10: (query_i, 1.0, frozenset()),
        }
        features = synth_features(dates, plan)
        excluded = {dates[j] for j in (38, 39, 40, 41, 42, 50)}
        result = market_gps.find_analogs(features, dates, dates[query_i])

        assert result["analogs"][0]["date"] == dates[10]
        assert not excluded & {a["date"] for a in result["analogs"]}

    def test_candidates_strictly_earlier_than_query(self):
        """决策工具语义（2026-10-02 前端阶段补丁）：候选严格早于查询日。

        查询日当天与其后所有日期（含完美孪生）一律不参与比较——回看历史
        日时泄入未来数据会伪造「事后诸葛亮」推演。±2 邻近日排除保留。
        """
        dates = _weekday_dates(80)
        query_i = 40
        plan = {
            41: (query_i, 1.0, frozenset()),   # 后邻日：邻近日+未来双排除
            60: (query_i, 1.0, frozenset()),   # 查询日之后远位完美孪生：必须排除
            79: (query_i, 1.0, frozenset()),   # 库内最新档=查询日之后：必须排除
            10: (query_i, 1.0, frozenset()),   # 查询日之前远位完美孪生：正常命中
        }
        features = synth_features(dates, plan)
        result = market_gps.find_analogs(features, dates, dates[query_i])

        assert result["analogs"][0]["date"] == dates[10]
        assert all(a["date"] < dates[query_i] for a in result["analogs"]), \
            "相似日候选必须严格早于查询日"
        # 候选窗 = dates[:idx-2]：查询日前的 40 天里去掉紧邻 2 日 = 38 个评估对象
        assert result["candidates_evaluated"] == 38

    def test_missing_dims_downgrade_confidence(self):
        """查询日缺 5 个 regime 维 → 共同维度 8 → 全部降为 partial（6-9 档）。"""
        dates = _weekday_dates(80)
        query_i = 40
        regime_nulls = frozenset(_NON_PULSE_DIMS)
        plan = {query_i: (query_i, 1.0, regime_nulls)}
        features = synth_features(dates, plan)
        result = market_gps.find_analogs(features, dates, dates[query_i])

        assert result["query_dims"] == 8
        assert result["analogs"]
        assert all(a["confidence"] == "partial" for a in result["analogs"])
        assert all(a["common_dims"] == 8 for a in result["analogs"])

    def test_low_common_dims_candidate_not_ranked(self):
        """候选日只有 5 维可用（<6）→ 距离再近也不出结果（fail-closed）。"""
        dates = _weekday_dates(80)
        query_i = 40
        # 置空 7 维：保留 涨停数/涨跌比(派生)/成交额分位/尾盘回吐/主力净额 共 5 维
        nulls = frozenset({
            "limit_down", "zha_ban_rate", "highest_board", "multi_board_count",
            "promotion_rate", "open_reception", "intraday_rally_pct",
        })
        plan = {20: (query_i, 1.0, nulls)}
        features = synth_features(dates, plan)
        present = [k for k in market_gps.DIM_KEYS if features[dates[20]][k] is not None]
        assert len(present) == 5, f"前置校验：候选日应只剩 5 维，实际 {present}"

        result = market_gps.find_analogs(features, dates, dates[query_i])
        assert dates[20] not in {a["date"] for a in result["analogs"]}


# ---------------- 纯函数：查询日落位 / 验收语义 ----------------

def test_resolve_query_date_falls_back_to_latest_archive():
    dates = ["2026-01-05", "2026-01-06", "2026-01-07"]
    assert market_gps._resolve_query_date(dates, None) == "2026-01-07"
    assert market_gps._resolve_query_date(dates, "2026-01-10") == "2026-01-07"
    assert market_gps._resolve_query_date(dates, "2025-12-31") is None


def test_next_index_pct_missing_semantics():
    """上证 T+1 涨跌幅缺档语义：序列尽头 / 日期不在序列 → (None, True)，不补零。"""
    bars = [{"date": "2026-01-05", "close": 3000.0},
            {"date": "2026-01-06", "close": 3030.0}]
    assert market_gps._next_index_pct(bars, "2026-01-05") == (1.0, False)
    assert market_gps._next_index_pct(bars, "2026-01-06") == (None, True)   # 序列尽头
    assert market_gps._next_index_pct(bars, "2026-01-07") == (None, True)   # 不在序列


def test_posture_verdict_outcome_semantics():
    """符号验收语义：方向（防守=规避亏钱/进攻=验证赚钱）+ ±0.5 中性带 + 待出。"""
    def signal(stage, premium, settled=1):
        return {"stage": stage, "settled": settled, "next_day_return_pct": premium}

    assert market_gps.posture_verdict_outcome(None) is None
    assert market_gps.posture_verdict_outcome({"stage": "", "settled": 1, "next_day_return_pct": 1.0}) is None
    assert market_gps.posture_verdict_outcome(signal("attack", 1.2)) == "hit"
    assert market_gps.posture_verdict_outcome(signal("trial", 0.6)) == "hit"
    assert market_gps.posture_verdict_outcome(signal("attack", -1.0)) == "miss"
    assert market_gps.posture_verdict_outcome(signal("defend", -1.0)) == "hit"
    assert market_gps.posture_verdict_outcome(signal("defend", 0.8)) == "miss"
    assert market_gps.posture_verdict_outcome(signal("attack", 0.3)) == "neutral"
    assert market_gps.posture_verdict_outcome(signal("attack", None)) == "pending"
    assert market_gps.posture_verdict_outcome(signal("attack", 1.2, settled=0)) == "pending"


# ---------------- 模块入口：降级口径 ----------------

def test_insufficient_samples_degrades(tmp_path):
    """可用样本日 <60：HTTP 语义 200 + 显性 degraded，不出推演结论。"""
    _seed_db(30)
    result = market_gps.get_market_gps(None)

    assert result["degraded"]["reason"] == "insufficient_samples"
    assert result["degraded"]["sample_days"] == 29
    assert result["analogs"] == []
    assert result["verdict_stats"]["evaluable"] == 0
    # 降级态 coverage 仍带数据源（前端类型 source 必填，降级渲染不崩）
    assert result["coverage"]["source"] == [
        "market_pulse_history", "daily_regime_features", "market_main_fund_daily", "index_daily"]
    # 相位带不受推演降级影响（罗盘与推演独立可用）
    assert len(result["phase_band"]) == 12


def test_query_coverage_low_degrades(tmp_path):
    """样本充足但查询日本身可用维度 <6：degraded=query_coverage_low，不伪造推演。"""
    query_i = 70
    regime_and_pulse_nulls = frozenset(
        set(_NON_PULSE_DIMS) | {"limit_down", "zha_ban_rate", "highest_board",
                             "multi_board_count", "promotion_rate", "amount_percentile"}
    )  # 查询日只剩 涨停数/涨跌比 等 4 维
    dates = _seed_db(80, plan={query_i: (query_i, 1.0, regime_and_pulse_nulls)})
    result = market_gps.get_market_gps(dates[query_i])

    assert result["degraded"]["reason"] == "query_coverage_low"
    assert result["degraded"]["query_dims_available"] < market_gps.PARTIAL_DIMS
    assert result["analogs"] == []


def test_standardization_window_excludes_future(tmp_path):
    """标准化窗口前视偏差（2026-10-08 审查 P2-6 修复锁）：回看历史日时，
    z-score 的 mean/std 只取查询日之前——查询日之后的极端值不得改变
    早期查询的相似度排序。"""
    query_i = 40
    # 查询日之后埋一组 50 倍振幅的极端日：若全窗标准化，limit_up 的 std
    # 被极端日放大 → 早期候选的 z 差被压缩，Top1 命中漂移
    dates = _weekday_dates(84)
    plan = {
        10: (query_i, 0.99, frozenset()),   # 查询日近形孪生（应恒为 Top1）
        41: (query_i, 1.0, frozenset()),
    }
    for j in range(60, 84):
        plan[j] = (query_i, 60.0, frozenset())  # 查询日之后的极端未来
    features = market_gps.assemble_day_features(
        *_load_seed_features(dates, plan))
    stats = market_gps.standardize_window(
        features, dates[:dates.index(dates[query_i])])
    result = market_gps.find_analogs(features, dates, dates[query_i], stats)
    assert result["analogs"][0]["date"] == dates[10], "极端未来日不得改变回看排序"


def _load_seed_features(dates, plan):
    """合成 features 装配辅助：返回 (pulse_rows, regime_rows, fund_rows)。"""
    pulse_rows: dict[str, dict] = {}
    regime_rows: dict[str, dict] = {}
    fund_rows: dict[str, dict] = {}
    for i, d in enumerate(dates):
        source_i, scale, nulls = (plan or {}).get(i, (i, 1.0, frozenset()))
        row = _raw_row(source_i, scale, frozenset(nulls))
        pulse_rows[d] = row
        regime_rows[d] = {k: row.get(k) for k in _REGIME_DIMS}
        fund_rows[d] = {k: row.get(k) for k in _FUND_DIMS}
    return pulse_rows, regime_rows, fund_rows


def test_intraday_partial_degrades(tmp_path, monkeypatch):
    """盘中半日特征（2026-10-08 审查 P3#4 修复锁）：查询日=今天且未过
    15:05 → degraded=intraday_partial，不出相似日结论。时间判定走纯函数
    （is_intraday_partial）独立锁定，主入口用正午桩覆盖全时段可测。"""
    from datetime import datetime as _dt
    # 纯函数锁定：四场景
    noon = _dt(2026, 10, 8, 12, 0)
    after_close = _dt(2026, 10, 8, 15, 6)
    assert market_gps.is_intraday_partial("2026-10-08", None, noon) is True
    assert market_gps.is_intraday_partial("2026-10-08", "2026-10-08", noon) is True
    assert market_gps.is_intraday_partial("2026-10-08", None, after_close) is False
    assert market_gps.is_intraday_partial("2026-09-30", None, noon) is False  # 历史日
    assert market_gps.is_intraday_partial("2026-10-08", "2026-09-30", noon) is False  # 显式历史

    # 主入口：桩正午时间，库内最新行=今天 → degraded 含 intraday_partial
    real_now = market_gps.datetime
    _seed_db(80)
    today = _dt.now().strftime("%Y-%m-%d")
    conn = sqlite3.connect(db.DB_PATH)
    row = _raw_row(99)
    conn.execute(
        """INSERT INTO market_pulse_history
           (trade_date, up, flat, down, amount_percentile, limit_up, limit_down,
            highest_board, multi_board_count, promotion_rate, zha_ban_rate)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (today, row["up"], row["flat"], row["down"], row["amount_percentile"],
         int(row["limit_up"]), int(row["limit_down"]), int(row["highest_board"]),
         int(row["multi_board_count"]), row["promotion_rate"], row["zha_ban_rate"]),
    )
    conn.execute(
        """INSERT INTO daily_regime_features
           (trade_date, open_reception, intraday_rally_pct, tail_giveback_pct,
            pre_holiday_day, updated_at)
           VALUES (?,?,?,?,?,datetime('now','localtime'))""",
        (today, int(row["open_reception"]), row["intraday_rally_pct"],
         row["tail_giveback_pct"], None),
    )
    _insert_fund(conn, today, row["main_net_ratio"])
    conn.commit()
    conn.close()

    class _NoonDatetime(real_now):
        @classmethod
        def now(cls, tz=None):
            base = real_now.now(tz)
            return base.replace(hour=12, minute=0, second=0, microsecond=0)

    monkeypatch.setattr(market_gps, "datetime", _NoonDatetime)
    market_gps._gps_cache.clear()
    result = market_gps.get_market_gps(None)
    assert result["degraded"] is not None
    assert "intraday_partial" in result["degraded"]["reasons"]
    assert result["analogs"] == []


def test_tolerates_missing_tables_and_columns(monkeypatch):
    """老库形态：无判词扩展列 / 无宽表 / 无信号表 → 相位 unknown + 维度显性降，不炸。"""
    # 打桩指数日线：本用例走非降级路径，不打桩会真实触网（tushare_client
    # get_index_daily 缓存未命中即 HTTP）。空序列=显性缺失，顺带锁住
    # 「指数富化缺档 → t1_index_missing=True，不补零」的老库语义。
    monkeypatch.setattr(market_gps, "_index_daily_series", lambda q: [])
    conn = sqlite3.connect(db.DB_PATH)
    conn.execute(
        """CREATE TABLE market_pulse_history (
             trade_date TEXT PRIMARY KEY,
             up INTEGER NOT NULL DEFAULT 0,
             flat INTEGER NOT NULL DEFAULT 0,
             down INTEGER NOT NULL DEFAULT 0,
             amount_percentile REAL,
             limit_up INTEGER, limit_down INTEGER,
             highest_board INTEGER, multi_board_count INTEGER,
             promotion_rate REAL
           )"""
    )
    conn.commit()
    dates = _weekday_dates(70)
    for i, d in enumerate(dates):
        row = _raw_row(i)
        conn.execute(
            """INSERT INTO market_pulse_history
               (trade_date, up, flat, down, amount_percentile, limit_up,
                limit_down, highest_board, multi_board_count, promotion_rate)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (d, row["up"], row["flat"], row["down"], row["amount_percentile"],
             int(row["limit_up"]), int(row["limit_down"]), int(row["highest_board"]),
             int(row["multi_board_count"]), row["promotion_rate"]),
        )
    conn.commit()
    conn.close()

    result = market_gps.get_market_gps(None)

    assert result["degraded"] is None
    assert result["analogs"], "7 维可用（≥6）仍应出 partial 结果"
    assert all(a["confidence"] == "partial" for a in result["analogs"])
    assert all(a["t1_index_chg"] is None and a["t1_index_missing"]
               for a in result["analogs"])
    assert all(cell["status"] == "unknown" and cell["phase"] is None
               for cell in result["phase_band"])
    dropped = {d["key"]: d["drop_reason"] for d in result["coverage"]["dims"]}
    assert dropped["zha_ban_rate"] == "no_data"
    assert dropped["open_reception"] == "no_data"


# ---------------- API 契约 ----------------

@pytest.fixture()
def client():
    import main
    from fastapi.testclient import TestClient

    return TestClient(main.app, client=("127.0.0.1", 50000))


def _fake_index_bars(dates: list[str]) -> list[dict]:
    return [{"date": d, "open": 3000.0, "close": 3000.0 + i * 3.0}
            for i, d in enumerate(dates)]


def test_api_contract_full_payload(client, monkeypatch):
    query_i = 78  # 历史日回看：库内还有 5 天更晚数据（必须被排除，防未来泄入）
    dates = _seed_db(
        84,
        plan={
            8: (query_i, 1.0, frozenset()),                 # 查询日前孪生：合法第 1 名
            9: (query_i, 1.0, frozenset({"limit_up"})),     # 孪生 T+1 日涨停缺档 → t1 显性 null
            83: (query_i, 1.0, frozenset()),                # 查询日后孪生：未来数据，必须排除
        },
        phases={
            query_i: ("repair", "修复", "ferment", 1),   # 今日：防抖挂起 → candidate
            query_i - 1: ("repair", "修复", "", 0),      # 昨日：confirmed
            query_i - 2: ("", "", "", 0),                # 判词缺档日：unknown
            query_i - 3: ("retreat", "退潮", "", 0),
            query_i - 4: ("ice", "冰点", "", 0),
            query_i - 5: ("divergence", "分歧", "", 0),
            query_i - 6: ("ferment", "发酵", "climax", 1),
        },
    )
    conn = sqlite3.connect(db.DB_PATH)
    for i, d in enumerate(dates):
        conn.execute(
            """INSERT INTO radar_signals
               (ts_code, signal_type, signal_date, stage, next_day_return_pct, settled)
               VALUES ('MKTPOSTURE:DAY', 'market_posture', ?, ?, ?, 1)""",
            (d, "defend" if i % 3 == 0 else "attack", 2.0 if i % 2 == 0 else -1.2),
        )
    conn.commit()
    conn.close()
    monkeypatch.setattr(market_gps, "_index_daily_series",
                        lambda q: _fake_index_bars(dates))

    response = client.get(f"/api/stocks/market/gps?date={dates[query_i]}")

    assert response.status_code == 200
    body = response.json()
    assert body["date"] == dates[query_i]
    assert body["degraded"] is None

    # 相位带：12 格、带文字标签、末格=今日（窗口以查询日收口，不带出未来格子）
    band = body["phase_band"]
    assert len(band) == 12
    assert all(cell["phase_label"] for cell in band if cell["status"] != "unknown")
    assert band[-1]["date"] == dates[query_i]
    assert all(cell["date"] <= dates[query_i] for cell in band)
    assert {c["status"] for c in band} >= {"confirmed", "candidate", "unknown"}
    today = body["today"]
    assert today["phase"] == "repair" and today["phase_label"] == "修复"
    assert today["status"] == "candidate"
    assert today["candidate"] == "ferment"
    assert today["debounce_days"] == 2

    # 相似日：Top5、字段齐、相似度有序；全部严格早于查询日（未来孪生 dates[83] 排除）
    analogs = body["analogs"]
    assert 1 <= len(analogs) <= 5
    assert analogs[0]["date"] == dates[8]
    assert analogs[0]["similarity"] >= analogs[-1]["similarity"]
    assert all(a["date"] < dates[query_i] for a in analogs)
    assert dates[83] not in {a["date"] for a in analogs}
    for entry in analogs:
        assert set(entry) >= {
            "date", "rank", "similarity", "confidence", "phase", "phase_label",
            "limit_down", "main_net_ratio", "t1_limit_change", "t3_limit_change",
            "t1_limit_down", "t1_index_chg", "t1_index_missing", "verdict", "common_dims",
        }
        assert entry["confidence"] in ("confirmed", "partial")
        assert entry["verdict"] in ("hit", "miss", "neutral", "pending", None)
    assert "limit_down" in today and "main_net_ratio" in today
    # 孪生 T+1 涨停数缺档（dates[9].limit_up=None）→ 显性 null，不补零；
    # T+3（dates[11] 有档）与上证 T+1（指数序列覆盖）正常富化
    assert analogs[0]["t1_limit_change"] is None
    assert analogs[0]["t3_limit_change"] is not None
    assert all(a["t1_index_chg"] is not None and not a["t1_index_missing"]
               for a in analogs)

    # 判词验收聚合：8 日 attack + premium 2.0（> +0.5 中性带）→ hit
    assert analogs[0]["verdict"] == "hit"
    stats = body["verdict_stats"]
    assert stats["evaluable"] == stats["hit"] + stats["miss"]
    assert stats["pending"] == 0

    # coverage：样本数（严格早于查询日的可用日）/ 维度明细 / 数据源
    coverage = body["coverage"]
    assert coverage["sample_days"] == 78
    assert coverage["dims_total"] == 13
    assert coverage["dims_used"] == 12          # 节前窗口全缺 → 剔除
    assert len(coverage["dims"]) == 13
    by_key = {d["key"]: d for d in coverage["dims"]}
    assert by_key["pre_holiday_day"]["drop_reason"] == "no_data"
    assert by_key["limit_up"]["query_available"] is True
    assert by_key["limit_up"]["drop_reason"] is None
    # 主力维（2026-11-13 换源）：Tushare 净占比，数据源披露为 market_main_fund_daily
    assert by_key["main_net_ratio"]["source"] == "market_main_fund_daily"
    assert by_key["main_net_ratio"]["query_available"] is True
    assert by_key["main_net_ratio"]["drop_reason"] is None
    assert set(coverage["source"]) == {
        "market_pulse_history", "daily_regime_features", "market_main_fund_daily", "index_daily"}


def test_api_empty_db_degrades_gracefully(client):
    """空库：HTTP 200 + 显性 no_data 降级，绝不返回伪造的空成功推演。"""
    db.init_db()  # 建齐真实表结构（无判词扩展列、无数据行）
    response = client.get("/api/stocks/market/gps")

    assert response.status_code == 200
    body = response.json()
    assert body["degraded"]["reason"] == "no_data"
    assert body["analogs"] == []
    assert body["phase_band"] == []
    assert body["coverage"]["sample_days"] == 0
    assert body["coverage"]["source"] == [
        "market_pulse_history", "daily_regime_features", "market_main_fund_daily", "index_daily"]


def test_main_net_dim_reads_tushare_ratio_not_regime_sum():
    """主力维只认 Tushare 净占比：regime.main_net_yi（重叠板块求和）不再进特征；缺档 None 不补零。"""
    pulse = {"2026-11-12": _raw_row(1), "2026-11-13": _raw_row(2)}
    regime = {d: {"main_net_yi": -1771.6} for d in pulse}
    fund = {"2026-11-13": {"main_net_ratio": -3.58}}
    feats = market_gps.assemble_day_features(pulse, regime, fund)
    assert feats["2026-11-13"]["main_net_ratio"] == -3.58
    assert feats["2026-11-12"]["main_net_ratio"] is None
    assert all("main_net_yi" not in f for f in feats.values())


def test_load_fund_rows_from_archive():
    conn = _make_db()
    _insert_fund(conn, "2026-11-13", -3.5)
    conn.execute(
        "INSERT INTO market_main_fund_daily (trade_date, status, rows, as_of) VALUES ('20261112','failed',0,'x')")
    conn.commit()
    rows = market_gps._load_fund_rows(conn)
    conn.close()
    assert rows == {"2026-11-13": {"main_net_ratio": -3.5}}


def test_forward_limit_down_missing_returns_none():
    """T+1 跌停家数：正常返回整数，缺档或序列末日返回 None（绝不补零）。"""
    dates = ["2026-12-01", "2026-12-02", "2026-12-03"]
    feats = {
        "2026-12-01": {"limit_down": 16.0},
        "2026-12-02": {"limit_down": None},
        "2026-12-03": {"limit_down": 57.0},
    }
    assert market_gps._forward_limit_down(feats, dates, "2026-12-01", 1) is None
    assert market_gps._forward_limit_down(feats, dates, "2026-12-02", 1) == 57
    assert market_gps._forward_limit_down(feats, dates, "2026-12-03", 1) is None
