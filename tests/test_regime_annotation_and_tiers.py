"""行情档标注③ / 准入分级C / 影子轨A / T+1退出纪律① 的单测（2026-09-16 拍板）。

纯函数直测 + 临时库行为测试；不触生产库（db.DB_PATH 指向 tmp_path）。
"""
import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import db  # noqa: E402
import regime_stats  # noqa: E402
import screener_api  # noqa: E402
import screener_tiers  # noqa: E402
from screener_base import SHADOW_PREFIX, is_screener_retired  # noqa: E402


# ---------------- 纯函数：行情档切法 ----------------

class TestRegimeOfPct:
    def test_boundaries_match_audit_cut(self):
        """与 9/16 审计脚本同切法：大跌≤-1 / 弱势(-1,0] / 震荡(0,1) / 普涨≥1。"""
        assert regime_stats.regime_of_pct(-1.0) == "大跌"
        assert regime_stats.regime_of_pct(-3.2) == "大跌"
        assert regime_stats.regime_of_pct(-0.99) == "弱势"
        assert regime_stats.regime_of_pct(0.0) == "弱势"
        assert regime_stats.regime_of_pct(0.01) == "震荡"
        assert regime_stats.regime_of_pct(0.99) == "震荡"
        assert regime_stats.regime_of_pct(1.0) == "普涨"
        assert regime_stats.regime_of_pct(2.5) == "普涨"

    def test_missing_bench_is_none(self):
        """基准缺失=None，绝不借邻日推档。"""
        assert regime_stats.regime_of_pct(None) is None
        assert regime_stats.regime_of_pct(float("nan")) is None


class TestBenchBackupFill:
    """P1（2026-10-10 审查）：_load_bench 缺当日行时须用备源补齐。

    实录（10-08/10-09 连续两天）：判词链 15:54 跑 #17 时 tushare 指数
    未发布（常拖到 16-17 点），_load_bench 只查 pro.index_daily 无备源
    → regime_of_date=(None,None) → dip_gate fail-closed 拦截（bench_missing
    留痕不重试）→ #17 连续漏批。同链判词自身走备源先行（backup_index），
    证明备源当日 bar 在 15:54 已可用。修法：tushare 无当日行时取
    fetch_index_daily_backup_bar 补当日 pct_chg（close/前收-1），且缓存
    时间戳只在拿到当日行时刷新——缺档窗口内不锁死 TTL，下轮调用可重查。
    """

    def _reset(self):
        regime_stats._bench_cache = {}
        regime_stats._bench_cache_at = 0.0

    def test_backup_bar_fills_today_pct(self, monkeypatch):
        """tushare 缺当日 → 备源 (close, 前收) 推 pct_chg 补进 bench。"""
        self._reset()

        class _Row:
            def __init__(self, d, p, c):
                self.trade_date, self.pct_chg, self.close = d, p, c

        class _DF:
            def __init__(self, rows):
                self._rows = rows

            def itertuples(self):
                return iter(self._rows)

        import tushare_client as tc

        yesterday_pct = -1.0864  # 10-08 实况：大跌日
        monkeypatch.setattr(
            tc.pro, "index_daily",
            lambda **kw: _DF([_Row("20261008", yesterday_pct, 4310.2)]),
        )
        monkeypatch.setattr(
            tc, "fetch_index_daily_backup_bar",
            lambda ts_code, date_compact: {"date": "2026-10-09", "open": 4300.1, "close": 4317.25},
        )
        monkeypatch.setattr(tc, "resolve_trade_date", lambda *a, **k: "20261009")
        bench = regime_stats._load_bench()
        assert bench.get("2026-10-08") == yesterday_pct
        # 备源推算：4317.25/4310.2-1 ≈ +0.16%（10-09 实况震荡档）
        assert abs(bench.get("2026-10-09", 0.0) - 0.1633) < 0.01
        tag, pct = regime_stats.regime_of_date("2026-10-09")
        assert tag == "震荡" and pct is not None

    def test_bench_cache_not_stamped_when_today_missing(self, monkeypatch):
        """缺当日且备源也没有 → 不刷新缓存时间戳，下轮调用重查不锁死。"""
        self._reset()

        class _Row:
            def __init__(self, d, p, c):
                self.trade_date, self.pct_chg, self.close = d, p, c

        class _DF:
            def __init__(self, rows):
                self._rows = rows

            def itertuples(self):
                return iter(self._rows)

        import tushare_client as tc

        monkeypatch.setattr(
            tc.pro, "index_daily",
            lambda **kw: _DF([_Row("20261008", -1.0, 4310.2)]),
        )
        monkeypatch.setattr(tc, "fetch_index_daily_backup_bar", lambda *a, **k: None)
        monkeypatch.setattr(tc, "resolve_trade_date", lambda *a, **k: "20261009")
        regime_stats._load_bench()
        assert regime_stats._bench_cache_at == 0.0, "缺当日不得刷新缓存时间戳"

    def test_backup_none_keeps_missing(self, monkeypatch):
        """备源也没有当日 bar → 当日键保持缺失（regime_of_date 仍 None）。"""
        self._reset()

        class _Row:
            def __init__(self, d, p, c):
                self.trade_date, self.pct_chg, self.close = d, p, c

        class _DF:
            def __init__(self, rows):
                self._rows = rows

            def itertuples(self):
                return iter(self._rows)

        import tushare_client as tc

        monkeypatch.setattr(
            tc.pro, "index_daily",
            lambda **kw: _DF([_Row("20261008", -1.0, 4310.2)]),
        )
        monkeypatch.setattr(tc, "fetch_index_daily_backup_bar", lambda *a, **k: None)
        monkeypatch.setattr(tc, "resolve_trade_date", lambda *a, **k: "20261009")
        tag, pct = regime_stats.regime_of_date("2026-10-09")
        assert tag is None and pct is None


# ---------------- 临时库：标注 / 战绩分轨 / 退出纪律 ----------------

def _make_db(tmp_path, monkeypatch):
    path = tmp_path / "reviews.db"
    monkeypatch.setattr(db, "DB_PATH", str(path))
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE screeners (
            id INTEGER PRIMARY KEY, name TEXT, description TEXT DEFAULT '',
            hold_days INTEGER DEFAULT 2, target_pct REAL DEFAULT 10,
            benchmark TEXT DEFAULT '000300.SH', color TEXT DEFAULT '',
            sort_order INTEGER DEFAULT 0, archived INTEGER DEFAULT 0,
            created_at TEXT DEFAULT '', updated_at TEXT DEFAULT ''
        );
        CREATE TABLE screener_picks (
            id INTEGER PRIMARY KEY, screener_id INTEGER, pick_date TEXT,
            symbol TEXT, name TEXT DEFAULT '', entry_close REAL,
            entry_trade_date TEXT DEFAULT '', note TEXT DEFAULT '',
            sector TEXT DEFAULT '', risk_level TEXT DEFAULT '',
            day_returns TEXT DEFAULT '', day_excess TEXT DEFAULT '',
            max_return_pct REAL, end_return_pct REAL, next_day_return_pct REAL,
            max_excess_pct REAL, end_excess_pct REAL, next_day_excess_pct REAL,
            settled INTEGER DEFAULT 0, unbuyable INTEGER DEFAULT 0,
            evaluated_at TEXT DEFAULT '', created_at TEXT DEFAULT ''
        );
        """
    )
    return conn


def _inject_bench(monkeypatch, mapping):
    """绕过 tushare：直接灌基准缓存（含 TTL 时间戳）。"""
    monkeypatch.setattr(regime_stats, "_bench_cache", dict(mapping))
    monkeypatch.setattr(regime_stats, "_bench_cache_at", time.monotonic())


def _pick(sid, date, end_exc, next_exc, note="", settled=1, day_returns="[]"):
    return (sid, date, f"6{sid:05d}", f"票{sid}", None, date, note, "", "",
            day_returns, "[]", None, end_exc, end_exc, end_exc, end_exc, next_exc,
            settled, 0, "", "")


class TestAnnotateDates:
    def test_stats_and_badge_by_regime(self, tmp_path, monkeypatch):
        conn = _make_db(tmp_path, monkeypatch)
        _inject_bench(monkeypatch, {
            "2026-09-14": -0.67,   # 弱势
            "2026-09-15": -0.67,   # 弱势
            "2026-09-16": 0.68,    # 震荡
        })
        rows = [
            _pick(19, "2026-09-14", 2.0, 1.0), _pick(19, "2026-09-14", 4.0, 2.0),
            _pick(19, "2026-09-15", -1.0, 0.5),
            _pick(19, "2026-09-16", 3.0, 1.5),
            # 分轨样本：旧规/影子/一字/未结算 不进战绩
            _pick(19, "2026-09-14", 9.0, 9.0, note="旧规·x"),
            _pick(19, "2026-09-14", 9.0, 9.0, note=f"{SHADOW_PREFIX}defend·x"),
            _pick(19, "2026-09-14", 9.0, 9.0, settled=0),
        ]
        conn.executemany(
            """INSERT INTO screener_picks
               (screener_id, pick_date, symbol, name, entry_close, entry_trade_date,
                note, sector, risk_level, day_returns, day_excess, max_return_pct,
                end_return_pct, next_day_return_pct, max_excess_pct, end_excess_pct,
                next_day_excess_pct, settled, unbuyable, evaluated_at, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            rows,
        )
        stats = regime_stats.screener_regime_stats(conn, 19)
        assert stats["弱势"] == {"n": 3, "win": 67.0, "avg": 1.67, "med": 2.0}
        assert stats["震荡"] == {"n": 1, "win": 100.0, "avg": 3.0, "med": 3.0}
        ann = regime_stats.annotate_dates(conn, 19, ["2026-09-16", "2026-09-14", "2026-09-01"])
        assert ann["2026-09-16"]["regime"] == "震荡"
        assert ann["2026-09-16"]["n"] == 1
        # n<30 必须明示样本不足（防据此弃票）
        assert "样本不足" in ann["2026-09-16"]["badge"]
        assert ann["2026-09-14"]["regime"] == "弱势"
        # 基准缺失：档位未知，不抛错不借邻日
        assert ann["2026-09-01"]["regime"] is None
        assert "未知" in ann["2026-09-01"]["badge"]

    def test_zero_sample_badge(self, tmp_path, monkeypatch):
        conn = _make_db(tmp_path, monkeypatch)
        _inject_bench(monkeypatch, {"2026-09-16": 1.5})  # 普涨
        ann = regime_stats.annotate_dates(conn, 42, ["2026-09-16"])
        assert ann["2026-09-16"]["regime"] == "普涨"
        assert "零样本" in ann["2026-09-16"]["badge"]


class TestFamilyExitDiscipline:
    def test_exceptions_only_for_positive_margin_and_n(self, tmp_path, monkeypatch):
        conn = _make_db(tmp_path, monkeypatch)
        conn.execute("INSERT INTO screeners (id, name) VALUES (17, '头牌·板块最强')")
        conn.execute("INSERT INTO screeners (id, name) VALUES (23, '右坡·V形确认')")
        conn.execute("INSERT INTO screeners (id, name) VALUES (18, '接力·连板晋级')")
        # #17：10 只、边际 +0.5 → 例外
        conn.executemany(
            """INSERT INTO screener_picks (screener_id, pick_date, symbol, settled,
               end_excess_pct, next_day_excess_pct) VALUES (17, '2026-09-02', ?, 1, 1.5, 1.0)""",
            [(f"60{i:04d}",) for i in range(10)],
        )
        # #23：边际为负 → 不进例外
        conn.execute(
            """INSERT INTO screener_picks (screener_id, pick_date, symbol, settled,
               end_excess_pct, next_day_excess_pct) VALUES (23, '2026-09-02', '300001', 1, 0.1, 0.9)""",
        )
        # #18：边际为正但 n=3 <10 → 不给噪声开口子
        conn.executemany(
            """INSERT INTO screener_picks (screener_id, pick_date, symbol, settled,
               end_excess_pct, next_day_excess_pct) VALUES (18, '2026-09-02', ?, 1, 2.0, 1.0)""",
            [(f"00{i:04d}",) for i in range(3)],
        )
        out = regime_stats.family_exit_discipline(conn)
        # 10-05 口径：退出纪律统一「信号T→T+1买入→最早T+2可卖」，不再把 T+1
        # 浮盈写成可兑现收益（买入当日卖出在 A股 T+1 制度下不可行）
        assert out["text"].startswith("口径：信号T→T+1开盘买入→最早T+2可卖")
        assert "最早可卖日兑现离场" in out["text"]
        assert "头牌" in out["text"]
        assert "V形" not in out["text"]
        assert "连板" not in out["text"]
        assert out["exceptions"] == [
            {"id": 17, "name": "头牌·板块最强", "n": 10, "day2_margin": 0.5},
        ]


class TestComputeStatsShadowSplit:
    def test_shadow_excluded_from_primary_stats(self, tmp_path, monkeypatch):
        conn = _make_db(tmp_path, monkeypatch)
        payload = [
            _pick(20, "2026-09-14", 2.0, 1.5, day_returns="[1.0, 2.0]"),          # 正常票（满2根K线可结算）
            _pick(20, "2026-09-15", -1.0, -0.5, note=f"{SHADOW_PREFIX}defend·x"),  # 影子票
            _pick(20, "2026-09-15", 5.0, 2.0, note="旧规·x"),                     # 旧规票
        ]
        conn.executemany(
            """INSERT INTO screener_picks
               (screener_id, pick_date, symbol, name, entry_close, entry_trade_date,
                note, sector, risk_level, day_returns, day_excess, max_return_pct,
                end_return_pct, next_day_return_pct, max_excess_pct, end_excess_pct,
                next_day_excess_pct, settled, unbuyable, evaluated_at, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            payload,
        )
        rows = conn.execute(
            "SELECT * FROM screener_picks WHERE screener_id=20 ORDER BY id").fetchall()
        screener = {"id": 20, "name": "回调·核心低吸", "hold_days": 2,
                    "target_pct": 10.0, "benchmark": "000300.SH"}
        stats = screener_api._compute_stats(screener, rows, "all")
        assert stats["legacy_excluded"] == 1
        assert stats["shadow_excluded"] == 1
        assert stats["total_picks"] == 1
        assert stats["settled_picks"] == 1
        # 第2日边际 = 终局超额−次日超额 = 2.0−1.5 = 0.5（只算正常票）
        assert stats["avg_day2_margin"] == 0.5


class TestComputeStatsDayAvg:
    """日均口径（2026-09-27 负反馈日审查方法论沉淀）：先每日均值再对日平均——
    按票聚合会让大票量日对均值权重数倍于安静日（9/21 出 151 票实证），
    两口径同数据可给反向结论。与按票 avg_end_excess 并排供解读。"""

    def test_day_avg_dampens_big_pick_day(self, tmp_path, monkeypatch):
        conn = _make_db(tmp_path, monkeypatch)
        # 两日样本：安静日 2 票均 +3.0；大票量日 10 票均 -1.0——
        # 按票口径 = (2*3 + 10*(-1))/12 = -0.33（大日主导）；
        # 日均口径 = (3.0 + (-1.0))/2 = +1.0（日等权）——分叉即本指标的存在意义
        payload = (
            [_pick(20, "2026-09-20", 3.0, 1.0, day_returns="[1.0, 3.0]"),
             _pick(20, "2026-09-20", 3.0, 1.0, day_returns="[1.0, 3.0]")]
            + [_pick(20, "2026-09-21", -1.0, -0.5, day_returns="[-1.0, -1.0]")
               for _ in range(10)]
        )
        conn.executemany(
            """INSERT INTO screener_picks
               (screener_id, pick_date, symbol, name, entry_close, entry_trade_date,
                note, sector, risk_level, day_returns, day_excess, max_return_pct,
                end_return_pct, next_day_return_pct, max_excess_pct, end_excess_pct,
                next_day_excess_pct, settled, unbuyable, evaluated_at, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            payload,
        )
        rows = conn.execute(
            "SELECT * FROM screener_picks WHERE screener_id=20 ORDER BY id").fetchall()
        screener = {"id": 20, "name": "回调·核心低吸", "hold_days": 2,
                    "target_pct": 10.0, "benchmark": "000300.SH"}
        stats = screener_api._compute_stats(screener, rows, "all")
        assert stats["avg_end_excess"] == pytest.approx(-0.33, abs=0.01)
        assert stats["avg_end_excess_by_day"] == pytest.approx(1.0, abs=0.01)
        assert stats["days_in_day_avg"] == 2

    def test_day_avg_single_day_returns_none(self, tmp_path, monkeypatch):
        """单日样本无「日间分布」可言，日均口径为 None（防 1 日冒充日均值）。"""
        conn = _make_db(tmp_path, monkeypatch)
        conn.executemany(
            """INSERT INTO screener_picks
               (screener_id, pick_date, symbol, name, entry_close, entry_trade_date,
                note, sector, risk_level, day_returns, day_excess, max_return_pct,
                end_return_pct, next_day_return_pct, max_excess_pct, end_excess_pct,
                next_day_excess_pct, settled, unbuyable, evaluated_at, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            [_pick(20, "2026-09-20", 2.0, 1.0, day_returns="[1.0, 2.0]"),
             _pick(20, "2026-09-20", 1.0, 0.5, day_returns="[0.5, 1.0]")],
        )
        rows = conn.execute(
            "SELECT * FROM screener_picks WHERE screener_id=20 ORDER BY id").fetchall()
        screener = {"id": 20, "name": "回调·核心低吸", "hold_days": 2,
                    "target_pct": 10.0, "benchmark": "000300.SH"}
        stats = screener_api._compute_stats(screener, rows, "all")
        assert stats["avg_end_excess_by_day"] is None
        assert stats["days_in_day_avg"] == 1


# ---------------- 准入分级C ----------------

class TestTiers:
    def test_tier_map(self):
        assert screener_tiers.tier_of(19) == "A"
        assert screener_tiers.tier_of(20) == "A"
        for sid in (2, 8, 11, 12, 17):
            assert screener_tiers.tier_of(sid) == "B"
        for sid in (13, 18, 21, 14, 15, 22, 23):
            assert screener_tiers.tier_of(sid) == "C"

    def test_unknown_defaults_to_b(self):
        assert screener_tiers.tier_of(999) == "B"

    def test_screener_out_injects_tier(self, tmp_path, monkeypatch):
        conn = _make_db(tmp_path, monkeypatch)
        conn.execute("INSERT INTO screeners (id, name) VALUES (19, '一进二·换手首板')")
        conn.execute("INSERT INTO screeners (id, name) VALUES (21, '补涨·卡位轮动')")
        row19 = conn.execute("SELECT * FROM screeners WHERE id=19").fetchone()
        row21 = conn.execute("SELECT * FROM screeners WHERE id=21").fetchone()
        out19 = screener_api._screener_out(conn, row19)
        out21 = screener_api._screener_out(conn, row21)
        assert out19["tier"] == "A" and out19["tier_label"] == "现役"
        assert out21["tier"] == "C" and out21["tier_label"] == "退役"


class TestRetiredGuard:
    def test_is_screener_retired_reads_archived_flag(self, tmp_path, monkeypatch):
        conn = _make_db(tmp_path, monkeypatch)
        conn.execute("INSERT INTO screeners (id, name, archived) VALUES (21, '补涨·卡位轮动', 1)")
        conn.execute("INSERT INTO screeners (id, name, archived) VALUES (19, '一进二·换手首板', 0)")
        conn.commit()
        conn.close()
        assert is_screener_retired(21) is True
        assert is_screener_retired(19) is False

    def test_shadow_prefix_constant(self):
        """分轨标记必须落 note 前缀（risk_level 统计不读——2026-09-02 教训）。"""
        assert SHADOW_PREFIX == "影子·"


class TestTodayOverviewExcludesShadow:
    def test_overview_sql_skips_shadow(self):
        """today_overview 的候选 SQL 剔除影子票（防守段样本不当候选推荐）。"""
        import inspect
        source = inspect.getsource(screener_api.today_overview)
        assert "p.note NOT LIKE '影子·%'" in source
