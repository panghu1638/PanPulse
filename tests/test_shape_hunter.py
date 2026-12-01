"""形态猎人（shape_hunter）回归：五形态正反例、复权一致性、T+N 分母语义、
分桶边界、缓存命中/失效、降级 parity、API 契约与注入安全、零上游。

全部使用临时 SQLite 与合成日档，零外呼（tushare pro 打桩为爆炸对象）。
"""

# PEP 604 注解惰性化（系统 python3.9 定义期求值兼容，CI 3.12 零影响）2026-10-17
from __future__ import annotations

import random
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import main  # noqa: E402
import shape_hunter  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from shape_hunter import (  # noqa: E402
    PATTERNS,
    PREDICATES,
    _sliding_extreme_index,
    default_params,
    run_scan,
    summarize_returns,
)

ARCHIVE_DDL = """CREATE TABLE IF NOT EXISTS stock_daily_archive (
    trade_date TEXT NOT NULL,
    ts_code    TEXT NOT NULL,
    high REAL, low REAL, close REAL, adj_factor REAL,
    PRIMARY KEY (trade_date, ts_code)
)"""


def _connect(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


@pytest.fixture
def conn_factory(tmp_path, monkeypatch):
    """临时库连接工厂（不建表——纯读模块不得依赖表存在）。"""
    path = str(tmp_path / "shape.db")

    def connect():
        return _connect(path)

    monkeypatch.setattr(shape_hunter, "get_conn", connect)
    shape_hunter._scan_cache.clear()
    return connect


@pytest.fixture
def shape_db(conn_factory):
    with closing(conn_factory()) as conn:
        conn.execute(ARCHIVE_DDL)
        conn.commit()
    return conn_factory


def seq_dates(n: int, start: str = "20270104") -> list[str]:
    day = datetime.strptime(start, "%Y%m%d")
    return [(day + timedelta(days=i)).strftime("%Y%m%d") for i in range(n)]


def insert_symbol(conn, code: str, bars: list[tuple]) -> None:
    """bars: (trade_date, high, low, close, adj_factor)。"""
    conn.executemany(
        "INSERT OR REPLACE INTO stock_daily_archive VALUES (?,?,?,?,?,?)",
        [(d, code, h, l, c, f) for d, h, l, c, f in bars],
    )
    conn.commit()


def flat_bar(d, h, l, c, f=1.0):
    return (d, h, l, c, f)


# ---------------- 目录与注册表 ----------------

def test_catalog_contract():
    catalog = shape_hunter.patterns_catalog()
    assert [p["id"] for p in catalog["patterns"]] == list(PATTERNS)
    assert set(PATTERNS) == set(PREDICATES)
    assert catalog["t_options"] == [1, 3, 5]
    assert catalog["min_samples"] == shape_hunter.MIN_SAMPLES
    for entry in catalog["patterns"]:
        assert entry["name"] and entry["description"]
        # 口径诚实边界必须写进目录（无量/近似），不许只写理想化描述
        assert "近似" in entry["description"] or "无量" in entry["description"]
        for spec in entry["params"]:
            assert set(spec) >= {"key", "label", "type", "default", "min", "max"}
            assert spec["min"] <= spec["default"] <= spec["max"]
            assert spec["type"] in ("int", "float")
    assert default_params("box_breakout")["box_days"] == 20


def test_default_params_unknown_pattern():
    with pytest.raises(shape_hunter.PatternNotFound):
        default_params("no_such_pattern")


# ---------------- 滑窗最值：单调队列 vs 朴素（并列取最左） ----------------

@pytest.mark.parametrize("maximum", [True, False])
@pytest.mark.parametrize("window", [1, 5, 40])
def test_sliding_extreme_matches_naive(maximum, window):
    rng = random.Random(20260921)
    values = [round(rng.uniform(1, 100), 2) for _ in range(300)]
    out = _sliding_extreme_index(values, window, maximum=maximum)
    for i in range(len(values)):
        if i < window - 1:
            assert out[i] is None
            continue
        seg = values[i - window + 1: i + 1]
        best = max(seg) if maximum else min(seg)
        assert out[i] == i - window + 1 + seg.index(best)   # 并列取最左


# ---------------- 五个形态谓词：正反例 ----------------

def build_v_series(recover_closes, plateau_end=129, decline_to=5.0):
    """高位平台 → 下跌腿 → 右坡回升；recover_closes 为谷底后的收盘序列。"""
    highs, lows, closes = [], [], []
    for i in range(plateau_end + 1):
        highs.append(10.0)
        lows.append(9.5)
        closes.append(10.0)
    decline = [round(10.0 - (10.0 - decline_to) * (i + 1) / 16, 2)
               for i in range(16)]
    for c in decline:
        highs.append(c + 0.1)
        lows.append(c - 0.1)
        closes.append(c)
    for c in recover_closes:
        highs.append(c + 0.1)
        lows.append(c - 0.1)
        closes.append(c)
    return highs, lows, closes


def test_v_right_slope_positive_and_first_confirmation():
    h, l, c = build_v_series([5.3, 5.6, 5.9, 6.3, 6.4, 6.5])
    got = PREDICATES["v_right_slope"](h, l, c, default_params("v_right_slope"))
    # 130 平台(0..129) + 16 下跌腿(130..145，谷底 low=4.9)，回升收盘从 146 起；
    # +20% 门=5.88 → 首个越过门的是 5.9(索引 148)，其后 6.3/6.4/6.5 条件仍成立
    # 但非首次 → 只记 148
    assert got == [148]


def test_v_right_slope_negative_variants():
    p = default_params("v_right_slope")
    # 反弹不足 20%
    h, l, c = build_v_series([5.3, 5.6, 5.6, 5.6])
    assert PREDICATES["v_right_slope"](h, l, c, p) == []
    # 深跌不足 40%（只跌到 7.5，谷底 low 7.4 → -26%；反弹 8.9/7.4 已 +20%）
    h, l, c = build_v_series([8.9, 9.0, 9.2], decline_to=7.5)
    assert PREDICATES["v_right_slope"](h, l, c, p) == []
    # 一根大阳直接越前高（V 完成段，右坡半路语义不成立）
    h, l, c = build_v_series([5.2, 10.5])
    assert PREDICATES["v_right_slope"](h, l, c, p) == []


def test_v_right_slope_min_leg_bars_gate():
    # 峰(131)→谷(137) 只有 6 根：默认腿长门 15 拒绝；放宽到 5 后放行
    highs, lows, closes = [], [], []
    for i in range(101):                    # 低位基底
        highs.append(6.1); lows.append(5.9); closes.append(6.0)
    for i in range(31):                     # 拉升到峰 10（仅末端到 10）
        cval = round(6.0 + 4.0 * i / 30, 2)
        highs.append(cval + 0.1 if cval < 9.9 else 10.0)
        lows.append(cval - 0.1); closes.append(cval)
    for i in range(6):                      # 急跌 6 根到 5.0
        cval = round(10.0 - 5.0 * (i + 1) / 6, 2)
        highs.append(cval + 0.1); lows.append(cval - 0.1); closes.append(cval)
    for cval in (5.2, 5.5, 5.9, 6.2):       # 右坡回升
        highs.append(cval + 0.1); lows.append(cval - 0.1); closes.append(cval)
    p = default_params("v_right_slope")
    assert PREDICATES["v_right_slope"](highs, lows, closes, p) == []
    p = dict(p, min_leg_bars=5)
    got = PREDICATES["v_right_slope"](highs, lows, closes, p)
    # 基底 101(0..100) + 拉升 31(101..131，峰 10) + 急跌 6(132..137，谷 low 4.9)
    # + 回升(138..141)；首个 +20% 收盘 5.9 在索引 140
    assert got == [140]


def test_v_right_slope_matches_naive_reference_on_random_walk():
    """双指针滑窗峰谷 vs #23 式朴素切窗逐日评估，随机游走下必须逐日一致。"""

    def naive(highs, lows, closes, p):
        tl, pl, leg = p["trough_lookback"], p["peak_lookback"], p["min_leg_bars"]
        crash_min, reb_min = p["crash_pct"] / 100.0, p["rebound_pct"] / 100.0

        def held(i):
            if i < max(pl, tl - 1) + 1:
                return False
            t0 = i - tl + 1
            seg_lows = lows[t0:i + 1]
            tr = t0 + seg_lows.index(min(seg_lows))
            p0 = i - pl + 1
            seg_highs = highs[p0:tr + 1]
            if not seg_highs:
                return False
            pk = p0 + seg_highs.index(max(seg_highs))
            if tr - pk < leg:
                return False
            if lows[tr] / highs[pk] - 1 > -crash_min:
                return False
            if closes[i] / lows[tr] - 1 < reb_min:
                return False
            return closes[i] < highs[pk]

        out, prev = [], False
        for i in range(len(closes)):
            h = held(i)
            if h and not prev:
                out.append(i)
            prev = h
        return out

    rng = random.Random(20261002)
    for params in (
        default_params("v_right_slope"),
        dict(default_params("v_right_slope"), trough_lookback=15, peak_lookback=60,
             min_leg_bars=5, crash_pct=15.0, rebound_pct=8.0),
    ):
        for trial in range(5):
            closes, price = [], 20.0
            for _ in range(400):
                price = max(1.0, price * (1 + rng.uniform(-0.06, 0.06)))
                closes.append(round(price, 3))
            highs = [round(c * 1.02, 3) for c in closes]
            lows = [round(c * 0.98, 3) for c in closes]
            got = PREDICATES["v_right_slope"](highs, lows, closes, params)
            assert got == naive(highs, lows, closes, params)


def build_box_series(post_bars, box_level=10.0, box_top=10.1, box_bot=9.9):
    """25 根箱体 + 突破日（收盘 10.5）+ 事后走势。post_bars: (high, low, close)。"""
    highs = [box_top] * 25 + [10.6]
    lows = [box_bot] * 25 + [10.2]
    closes = [box_level] * 25 + [10.5]
    for h, l, c in post_bars:
        highs.append(h); lows.append(l); closes.append(c)
    return highs, lows, closes


def test_box_breakout_positive_and_suppression():
    p = default_params("box_breakout")
    # 次日继续收在（更高的）箱顶上方：held 但非首次 → 只记突破首日 25
    h, l, c = build_box_series([(10.95, 10.6, 10.9), (11.1, 10.9, 11.0)])
    assert PREDICATES["box_breakout"](h, l, c, p) == [25]
    # 基线：仅突破日
    h, l, c = build_box_series([])
    assert PREDICATES["box_breakout"](h, l, c, p) == [25]


def test_box_breakout_negative_variants():
    p = default_params("box_breakout")
    # 收盘没破沿
    h, l, c = build_box_series([(10.2, 9.9, 10.05)])
    c[25] = 10.05
    assert PREDICATES["box_breakout"](h, l, c, p) == []
    # 箱体太宽（不是平台）：箱高 (12.5-9.5)/9.5 ≈ 31.6% > 20%
    highs = [12.5 if i % 2 else 10.1 for i in range(25)] + [12.6]
    lows = [9.5 if i % 2 else 9.9 for i in range(25)] + [12.0]
    closes = [10.0] * 25 + [12.55]
    assert PREDICATES["box_breakout"](highs, lows, closes, p) == []


def test_box_pullback_positive_and_negative():
    p = default_params("box_pullback")
    # 突破(25)后第 2 根回踩：low 10.05 触及上沿区、收盘 10.08 守住
    h, l, c = build_box_series([(10.7, 10.5, 10.5), (10.3, 10.05, 10.08)])
    assert PREDICATES["box_pullback"](h, l, c, p) == [27]
    # 收盘跌破上沿 -1% 容差 → 回踩失败
    h, l, c = build_box_series([(10.7, 10.5, 10.5), (10.3, 10.05, 9.8)])
    assert PREDICATES["box_pullback"](h, l, c, p) == []
    # 没回到上沿区（low 10.4 > 10.1×1.01）
    h, l, c = build_box_series([(10.7, 10.5, 10.5), (10.6, 10.4, 10.5)])
    assert PREDICATES["box_pullback"](h, l, c, p) == []


def test_new_high_yang_positive_and_negative():
    p = default_params("new_high_yang")
    base = [round(10.0 + 0.013 * i, 3) for i in range(70)]
    closes = base + [11.55]
    highs = [round(c + 0.05, 3) for c in base] + [11.7]
    lows = [round(c - 0.05, 3) for c in base] + [10.85]
    assert PREDICATES["new_high_yang"](highs, lows, closes, p) == [70]
    # 涨幅不足 5%
    closes2 = list(closes); closes2[70] = 11.2
    assert PREDICATES["new_high_yang"](highs, lows, closes2, p) == []
    # 收盘位过低（大上影，非长阳实体）
    highs3 = list(highs); highs3[70] = 12.0
    assert PREDICATES["new_high_yang"](highs3, lows, closes, p) == []
    # 非新高
    closes4 = list(closes); closes4[70] = 10.5
    assert PREDICATES["new_high_yang"](highs, lows, closes4, p) == []


def test_decline_reversal_yang_positive_and_negative():
    p = default_params("decline_reversal_yang")

    def series(pre, decline, yang, yang_high=None, yang_low=None):
        closes = pre + decline + [yang]
        highs = [round(c + 0.05, 3) for c in closes]
        lows = [round(c - 0.05, 3) for c in closes]
        highs[-1] = round(yang_high if yang_high is not None else yang * 1.005, 3)
        lows[-1] = round(yang_low if yang_low is not None else yang * 0.94, 3)
        return highs, lows, closes

    pre = [10.0, 10.0, 10.0]
    decline = [9.78, 9.56, 9.34, 9.12, 8.90]     # 连续 5 阴，累计 -11%
    # +6.2% 长阳，收盘位 (9.45-8.883)/(9.4975-8.883) ≈ 92%
    h, l, c = series(pre, decline, 9.45)
    assert PREDICATES["decline_reversal_yang"](h, l, c, p) == [8]
    # 阴跌被阳线打断（连阴不足 5 根，尽管累计 -20%）
    h, l, c = series(pre, [9.5, 9.6, 9.0, 8.5, 8.0], 8.6)
    assert PREDICATES["decline_reversal_yang"](h, l, c, p) == []
    # 累计跌幅不足 10%
    h, l, c = series(pre, [9.9, 9.8, 9.7, 9.65, 9.6], 10.1)
    assert PREDICATES["decline_reversal_yang"](h, l, c, p) == []
    # 反抽不足长阳门
    h, l, c = series(pre, decline, 9.05)
    assert PREDICATES["decline_reversal_yang"](h, l, c, p) == []
    # 收盘位过低（大上影，非长阳实体）
    h, l, c = series(pre, decline, 9.45, yang_high=10.5)
    assert PREDICATES["decline_reversal_yang"](h, l, c, p) == []


# ---------------- 统计纯函数 ----------------

def test_summarize_bucket_boundaries_left_open_right_closed():
    out = summarize_returns([-3.0, -1.0, 0.0, 1.0, 3.0, 5.0, 6.0])
    assert [b["count"] for b in out["histogram"]] == [1, 1, 1, 1, 1, 1, 1]
    assert [b["label"] for b in out["histogram"]] == [
        "≤-3%", "-3~-1%", "-1~0%", "0~1%", "1~3%", "3~5%", ">5%"]
    # 胜率口径 v>0：-3/-1/0 非胜，1/3/5/6 胜 → 4/7
    assert out["win_rate_pct"] == 57.1
    assert out["mean_pct"] == 1.57
    assert out["median_pct"] == 1.0
    assert out["evaluable"] == 7


def test_summarize_empty_returns_none_stats():
    out = summarize_returns([])
    assert out["evaluable"] == 0
    assert out["win_rate_pct"] is None and out["mean_pct"] is None
    assert sum(b["count"] for b in out["histogram"]) == 0


# ---------------- 扫描级：合成日档 ----------------

def box_scan_bars(ret_pct: float | None, dates: list[str], cut_tail: int = 0) -> list[tuple]:
    """箱体突破样本票：确认日=索引 25（收盘 10.5 破 10.1 沿）。

    26/27 根上影 high=12 抬高后续箱顶，避免回踩/再突破污染样本；
    ret_pct=None → 尾部截断（确认日贴近序列尾，T+3 pending）。
    """
    target = round(10.5 * (1 + (ret_pct or 0.0) / 100.0), 4)
    rows = []
    for i, d in enumerate(dates):
        if i <= 24:
            rows.append(flat_bar(d, 10.1, 9.9, 10.0))
        elif i == 25:
            rows.append(flat_bar(d, 10.6, 10.2, 10.5))
        elif i == 28:
            rows.append(flat_bar(d, 12.0, 10.3, target))
        else:
            rows.append(flat_bar(d, 12.0, 10.3, 10.5))
    return rows[: len(rows) - cut_tail] if cut_tail else rows


RETS = [-5.0, -2.0, -0.5, 0.0, 0.5, 2.0, 4.0, 6.0] * 3


@pytest.fixture
def populated_db(shape_db):
    dates = seq_dates(30)
    with closing(shape_db()) as conn:
        for k, ret in enumerate(RETS):
            insert_symbol(conn, f"{100000 + k}.SZ", box_scan_bars(ret, dates))
    return shape_db


def test_scan_stats_histogram_and_samples(populated_db):
    payload = run_scan({"pattern": "box_breakout", "t": 3})
    assert payload["degraded"] is None
    assert payload["trade_date"] == "2027-02-02"       # seq_dates(30)[-1]
    assert payload["t"] == 3
    stats = payload["stats"]
    assert stats["sample_count"] == 24
    assert stats["evaluable"] == 24 and stats["pending"] == 0
    assert stats["win_rate_pct"] == 50.0               # 12/24（0.5/2/4/6 ×3）
    assert stats["mean_pct"] == pytest.approx(0.62, abs=0.01)
    assert stats["median_pct"] == pytest.approx(0.25, abs=0.01)
    assert [b["count"] for b in payload["histogram"]] == [3, 3, 6, 3, 3, 3, 3]
    assert sum(b["count"] for b in payload["histogram"]) == 24

    samples = payload["samples"]
    assert len(samples) == 24                            # ≤30 全保留
    assert samples[0]["confirm_date"] == "2027-01-29"    # 索引 25（20270104+25 天）
    assert samples[0]["confirm_chg_pct"] == 5.0
    assert samples[0]["name"] == ""                      # 日档无名称，不伪造
    rets = sorted(s["ret_tn"] for s in samples)
    assert rets == sorted(RETS)
    assert payload["coverage"]["symbols_scanned"] == 24
    assert payload["compute_ms"] >= 0 and payload["elapsed_ms"] >= 0


def test_scan_pending_confirmations_excluded_from_denominator(shape_db):
    """尾部确认日缺 T+N：样本保留 ret=None，但不进胜率分母（eval_engine 语义）。"""
    dates = seq_dates(30)
    with closing(shape_db()) as conn:
        # 截掉 3 根：确认日 25 后只剩 26（不足 T+3）→ pending
        insert_symbol(conn, "100001.SZ", box_scan_bars(None, dates, cut_tail=3))
        insert_symbol(conn, "100002.SZ", box_scan_bars(6.0, dates))
    payload = run_scan({"pattern": "box_breakout", "t": 3})
    assert payload["stats"] is None                     # 样本 2 < 20 → 降级
    assert payload["degraded"]["reason"] == "insufficient_samples"
    assert payload["degraded"]["sample_count"] == 2
    by_code = {s["code"]: s for s in payload["samples"]}
    assert by_code["100001"]["ret_tn"] is None
    assert by_code["100002"]["ret_tn"] == pytest.approx(6.0)
    assert payload["coverage"]["sample_count"] == 2


def test_scan_qfq_split_invariance(shape_db):
    """拆分日（因子 2、价格减半）不得改变形态确认与 T+N 收益（归一化口径）。"""
    dates = seq_dates(30)
    raw = box_scan_bars(6.0, dates)
    split_at = 20
    adjusted = [
        (d, h / 2, l / 2, c / 2, 2.0) if i >= split_at else (d, h, l, c, 1.0)
        for i, (d, h, l, c, _) in enumerate(raw)
    ]
    with closing(shape_db()) as conn:
        insert_symbol(conn, "100001.SZ", raw)
    first = run_scan({"pattern": "box_breakout", "t": 3})
    shape_hunter._scan_cache.clear()                    # 同日期同 key，需清缓存换库数据

    with closing(shape_db()) as conn:
        conn.execute("DELETE FROM stock_daily_archive")
        insert_symbol(conn, "100001.SZ", adjusted)
    second = run_scan({"pattern": "box_breakout", "t": 3})

    assert [s["confirm_date"] for s in second["samples"]] == [
        s["confirm_date"] for s in first["samples"]]
    assert [s["ret_tn"] for s in second["samples"]] == [
        s["ret_tn"] for s in first["samples"]]
    assert [s["confirm_chg_pct"] for s in second["samples"]] == [
        s["confirm_chg_pct"] for s in first["samples"]]
    # 归一基准=窗口末日因子：两库 t0_close 差 2 倍（各自内部一致）
    assert second["samples"][0]["t0_close"] == pytest.approx(
        first["samples"][0]["t0_close"] / 2)


def test_scan_skips_invalid_factor_and_excluded_universe(shape_db):
    dates = seq_dates(30)
    with closing(shape_db()) as conn:
        insert_symbol(conn, "100001.SZ", box_scan_bars(6.0, dates))
        # 科创板：代码前缀排除（日档无名称，ST 不可判——coverage 注明）
        insert_symbol(conn, "688001.SH", box_scan_bars(6.0, dates))
        # 无效因子（0）：跳过计数，不炸整个扫描
        bad = box_scan_bars(6.0, dates)
        bad[10] = (bad[10][0], bad[10][1], bad[10][2], bad[10][3], 0.0)
        insert_symbol(conn, "100003.SZ", bad)
    payload = run_scan({"pattern": "box_breakout", "t": 3})
    cov = payload["coverage"]
    assert cov["symbols_total"] == 3
    assert cov["symbols_excluded"] == 1
    assert cov["symbols_skipped_invalid"] == 1
    assert cov["symbols_scanned"] == 1
    assert [s["code"] for s in payload["samples"]] == ["100001"]


def test_scan_cache_hit_zero_recompute_and_invalidation(populated_db, conn_factory, monkeypatch):
    calls = {"n": 0}
    original = shape_hunter._load_scan_window

    def counting(conn):
        calls["n"] += 1
        return original(conn)

    monkeypatch.setattr(shape_hunter, "_load_scan_window", counting)

    first = run_scan({"pattern": "box_breakout", "t": 3})
    assert first["cached"] is False
    assert first["stats"]["sample_count"] == 24
    second = run_scan({"pattern": "box_breakout", "t": 3})
    assert second["cached"] is True
    assert second["stats"] == first["stats"]
    assert calls["n"] == 1                              # 命中零重算

    # 显式参数（box_days=5）→ 不同 key → 重算；随后越界值钳到 5 → 同 key 命中
    narrowed = run_scan({"pattern": "box_breakout", "t": 3, "box_days": 5})
    assert narrowed["cached"] is False
    assert narrowed["params"]["box_days"] == 5
    assert calls["n"] == 2
    clamped = run_scan({"pattern": "box_breakout", "t": 3, "box_days": -50})
    assert clamped["cached"] is True
    assert clamped["params"]["box_days"] == 5
    assert calls["n"] == 2

    # 不同 t → 不同 key → 重算
    run_scan({"pattern": "box_breakout", "t": 1})
    assert calls["n"] == 3

    # 日档新增交易日 → 最新日变化 → 缓存自然失效
    with closing(conn_factory()) as conn:
        insert_symbol(conn, "100000.SZ", [("20270203", 10.1, 9.9, 10.0, 1.0)])
    fourth = run_scan({"pattern": "box_breakout", "t": 3})
    assert fourth["cached"] is False
    assert fourth["trade_date"] == "2027-02-03"
    assert calls["n"] == 4


def test_degraded_parity_empty_and_missing_table(conn_factory):
    # 表不存在（纯读模块不建表）：archive_empty 降级
    missing = run_scan({"pattern": "box_breakout", "t": 3})
    assert missing["degraded"]["reason"] == "archive_empty"
    assert missing["stats"] is None
    assert missing["histogram"] == [] and missing["samples"] == []

    # 空表：同构降级
    with closing(conn_factory()) as conn:
        conn.execute(ARCHIVE_DDL)
        conn.commit()
    shape_hunter._scan_cache.clear()
    empty = run_scan({"pattern": "box_breakout", "t": 3})
    assert empty["degraded"]["reason"] == "archive_empty"

    # 降级与正常 payload 字段同构（degraded parity spec）
    dates = seq_dates(30)
    with closing(conn_factory()) as conn:
        for k, ret in enumerate(RETS):
            insert_symbol(conn, f"{100000 + k}.SZ", box_scan_bars(ret, dates))
    full = run_scan({"pattern": "box_breakout", "t": 3})
    assert full["degraded"] is None
    assert set(full.keys()) == set(empty.keys())
    assert empty["coverage"]["source"] == full["coverage"]["source"]
    assert empty["coverage"]["source_note"] == full["coverage"]["source_note"]


def test_scan_makes_no_upstream_calls(populated_db, monkeypatch):
    import tushare_client

    class Boom:
        def __getattr__(self, name):
            raise AssertionError(f"形态猎人不得发起上游调用：{name}")

    monkeypatch.setattr(tushare_client, "pro", Boom())
    payload = run_scan({"pattern": "box_breakout", "t": 3})
    assert payload["coverage"]["source"] == "stock_daily_archive"
    shape_hunter.patterns_catalog()                     # 目录同样零外呼


# ---------------- API 契约 ----------------

@pytest.fixture
def client(conn_factory):
    dates = seq_dates(30)
    with closing(conn_factory()) as conn:
        conn.execute(ARCHIVE_DDL)
        conn.commit()
        for k, ret in enumerate(RETS):
            insert_symbol(conn, f"{200000 + k}.SZ", box_scan_bars(ret, dates))
    return TestClient(main.app, client=("127.0.0.1", 50000))


def test_api_patterns_catalog(client):
    resp = client.get("/api/stocks/shape-hunter/patterns")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["patterns"]) == 5
    assert body["t_options"] == [1, 3, 5]


def test_api_scan_happy_path(client):
    resp = client.get("/api/stocks/shape-hunter/scan?pattern=box_breakout&t=3")
    assert resp.status_code == 200
    body = resp.json()
    assert body["stats"]["sample_count"] == 24
    assert body["cached"] is False
    again = client.get("/api/stocks/shape-hunter/scan?pattern=box_breakout&t=3").json()
    assert again["cached"] is True


@pytest.mark.parametrize("query,expected", [
    ("pattern=nope", 404),                                        # 未知形态
    ("pattern=%27%3B%20DROP%20TABLE%20stock_daily_archive%3B--", 404),  # 注入即未知形态
    ("", 422),                                                    # 缺 pattern
    ("pattern=box_breakout&box_days=abc", 422),                   # 非数字
    ("pattern=box_breakout&box_days=12.5", 422),                  # int 参数非整数
    ("pattern=box_breakout&bogus=1", 422),                        # 未知参数
    ("pattern=box_breakout&t=0", 422),                            # t 越界
    ("pattern=box_breakout&t=11", 422),
    ("pattern=box_breakout&t=abc", 422),
    ("pattern=box_breakout&box_days=nan", 422),                   # NaN
    ("pattern=box_breakout&box_days=inf", 422),                   # inf
])
def test_api_scan_validation(client, query, expected):
    resp = client.get(f"/api/stocks/shape-hunter/scan?{query}")
    assert resp.status_code == expected


def test_api_scan_injection_leaves_table_intact(client, conn_factory):
    resp = client.get(
        "/api/stocks/shape-hunter/scan?pattern=x%27%3B%20DROP%20TABLE%20stock_daily_archive%3B--")
    assert resp.status_code == 404
    with closing(conn_factory()) as conn:
        codes = conn.execute(
            "SELECT COUNT(DISTINCT ts_code) FROM stock_daily_archive").fetchone()[0]
    assert codes == 24


def test_api_scan_clamps_out_of_range_params(client):
    resp = client.get("/api/stocks/shape-hunter/scan?pattern=box_breakout&box_days=999&box_range_pct=-5")
    assert resp.status_code == 200
    body = resp.json()
    assert body["params"]["box_days"] == 60          # 钳到 max
    assert body["params"]["box_range_pct"] == 5.0    # 钳到 min
    assert body["coverage"]["bars_window"] == 30


def test_api_scan_degraded_on_empty_database(tmp_path, monkeypatch):
    path = str(tmp_path / "empty_api.db")

    def connect():
        return _connect(path)

    monkeypatch.setattr(shape_hunter, "get_conn", connect)
    shape_hunter._scan_cache.clear()
    client = TestClient(main.app, client=("127.0.0.1", 50000))
    resp = client.get("/api/stocks/shape-hunter/scan?pattern=box_breakout&t=3")
    assert resp.status_code == 200
    body = resp.json()
    assert body["degraded"]["reason"] == "archive_empty"
    assert body["stats"] is None
