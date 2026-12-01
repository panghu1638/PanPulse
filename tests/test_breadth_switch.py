"""宽度开关标注·前向验证（2026-11-19 任务 breadth-switch-annotation）单测。

纯函数直测 + 临时库行为测试；不触生产库（db.DB_PATH 指向 tmp_path）、不触网络。
"""
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import breadth_switch as bs  # noqa: E402
import db  # noqa: E402
import screener_api  # noqa: E402


def _days(end_iso: str, n: int, step: int = 1) -> list[str]:
    """从 end 往前 n 个日期（降序），步长 step 个日历日。"""
    end = date.fromisoformat(end_iso)
    return [(end - timedelta(days=i * step)).isoformat() for i in range(n)]


def _rows(end_iso: str, ratios: list[float], total: int = 5000, step: int = 1):
    """降序 (trade_date, up, flat, down)；ratios[0] 对应 end 日。"""
    out = []
    for d, r in zip(_days(end_iso, len(ratios), step), ratios):
        up = round(total * r)
        out.append((d, up, 0, total - up))
    return out


# ---------------- 纯函数：switch_of_rows ----------------

class TestSwitchOfRows:
    def test_exactly_threshold_is_on(self):
        res = bs.switch_of_rows(_rows("2026-11-19", [0.5] * 10), "2026-11-19")
        assert res["state"] == "开"
        assert abs(res["avg_ratio"] - 0.5) < 1e-9

    def test_below_threshold_is_off(self):
        res = bs.switch_of_rows(_rows("2026-11-19", [0.499] * 10), "2026-11-19")
        assert res["state"] == "关"

    def test_uses_mean_of_window(self):
        ratios = [0.9] * 5 + [0.1] * 5  # 均值 0.5 → 开
        assert bs.switch_of_rows(_rows("2026-11-19", ratios), "2026-11-19")["state"] == "开"

    def test_only_first_window_rows_used(self):
        """多于 WINDOW 行时只取最近 WINDOW 行，更早的不影响判定。"""
        ratios = [0.6] * 10 + [0.0] * 5
        assert bs.switch_of_rows(_rows("2026-11-19", ratios), "2026-11-19")["state"] == "开"

    def test_signal_day_missing_is_unknown(self):
        """T 当日无档 → 未知，绝不借邻日。"""
        res = bs.switch_of_rows(_rows("2026-11-18", [0.6] * 10), "2026-11-19")
        assert res["state"] is None and res["avg_ratio"] is None
        assert res["reason"]

    def test_short_window_is_unknown(self):
        assert bs.switch_of_rows(_rows("2026-11-19", [0.6] * 9), "2026-11-19")["state"] is None

    def test_incomplete_breadth_row_is_unknown(self):
        rows = _rows("2026-11-19", [0.6] * 10)
        d, up, flat, down = rows[3]
        rows[3] = (d, 1000, 999, 1000)  # 总数 2999 < MIN_TOTAL
        assert bs.switch_of_rows(rows, "2026-11-19")["state"] is None

    def test_span_too_long_is_unknown(self):
        """首尾跨度 > MAX_SPAN_DAYS（疑似中间缺档）→ 未知。"""
        rows = _rows("2026-11-19", [0.6] * 10, step=3)  # 跨度 27 天
        assert bs.switch_of_rows(rows, "2026-11-19")["state"] is None

    def test_span_at_limit_is_ok(self):
        rows = _rows("2026-11-19", [0.6] * 9)
        rows.append(((date(2026, 11, 19) - timedelta(days=bs.MAX_SPAN_DAYS)).isoformat(), 3000, 0, 2000))
        assert bs.switch_of_rows(rows, "2026-11-19")["state"] == "开"

    def test_empty_rows_unknown(self):
        assert bs.switch_of_rows([], "2026-11-19")["state"] is None


# ---------------- 纯函数：verdict ----------------

class TestVerdict:
    def test_collecting_below_min_days(self):
        v = bs.verdict({"n": 200, "days": 29, "win": 60.0, "avg": 1.0, "med": 1.0})
        assert v["status"] == "collecting"
        assert "29/30" in v["text"]

    def test_collecting_when_no_sample(self):
        assert bs.verdict(None)["status"] == "collecting"

    def test_pass(self):
        v = bs.verdict({"n": 300, "days": 30, "win": 50.0, "avg": 0.2, "med": 0.01})
        assert v["status"] == "pass"

    def test_fail_on_median(self):
        v = bs.verdict({"n": 300, "days": 30, "win": 55.0, "avg": 0.5, "med": 0.0})
        assert v["status"] == "fail"

    def test_fail_on_win(self):
        v = bs.verdict({"n": 300, "days": 31, "win": 49.9, "avg": 0.5, "med": 0.3})
        assert v["status"] == "fail"


# ---------------- 临时库 ----------------

def _make_db(tmp_path, monkeypatch, with_pulse: bool = True):
    path = tmp_path / "reviews.db"
    monkeypatch.setattr(db, "DB_PATH", str(path))
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE screeners (
            id INTEGER PRIMARY KEY, name TEXT, sort_order INTEGER DEFAULT 0,
            archived INTEGER DEFAULT 0
        );
        CREATE TABLE screener_picks (
            id INTEGER PRIMARY KEY, screener_id INTEGER, pick_date TEXT,
            symbol TEXT, note TEXT DEFAULT '', end_excess_pct REAL,
            settled INTEGER DEFAULT 0, unbuyable INTEGER DEFAULT 0
        );
        """
    )
    if with_pulse:
        conn.execute(
            """CREATE TABLE market_pulse_history (
                trade_date TEXT PRIMARY KEY, up INTEGER, flat INTEGER, down INTEGER)"""
        )
    conn.commit()
    return conn


def _pulse(conn, end_iso: str, ratios: list[float]):
    conn.executemany(
        "INSERT INTO market_pulse_history (trade_date, up, flat, down) VALUES (?,?,?,?)",
        _rows(end_iso, ratios),
    )
    conn.commit()


def _pick(conn, sid, d, excess, note="", settled=1, unbuyable=0, symbol=None):
    conn.execute(
        """INSERT INTO screener_picks (screener_id, pick_date, symbol, note,
               end_excess_pct, settled, unbuyable) VALUES (?,?,?,?,?,?,?)""",
        (sid, d, symbol or f"{sid}{d}{excess}{note}", note, excess, settled, unbuyable),
    )


class TestSwitchMap:
    def test_map_matches_single_date(self, tmp_path, monkeypatch):
        conn = _make_db(tmp_path, monkeypatch)
        ratios = [0.2, 0.8, 0.7, 0.3, 0.6, 0.55, 0.4, 0.9, 0.1, 0.5, 0.6, 0.7, 0.2, 0.8]
        _pulse(conn, "2026-11-19", ratios)
        smap = bs.switch_map(conn)
        for d in _days("2026-11-19", len(ratios)):
            assert smap.get(d) == bs.switch_of_date(conn, d)["state"]
        # 最早 9 天窗口不足 → 未知
        assert smap[_days("2026-11-19", len(ratios))[-1]] is None

    def test_missing_table_is_unknown(self, tmp_path, monkeypatch):
        conn = _make_db(tmp_path, monkeypatch, with_pulse=False)
        assert bs.switch_of_date(conn, "2026-11-19")["state"] is None
        assert bs.switch_map(conn) == {}


class TestLedger:
    def _setup(self, tmp_path, monkeypatch):
        conn = _make_db(tmp_path, monkeypatch)
        conn.execute("INSERT INTO screeners (id, name) VALUES (19, '一进二')")
        conn.execute("INSERT INTO screeners (id, name) VALUES (24, '无门实验')")
        conn.execute("INSERT INTO screeners (id, name, archived) VALUES (21, '退役器', 1)")
        # 11-10~11-19 窗口：11-19 开（全 0.6），之前的日期窗口不足 → 未知
        _pulse(conn, "2026-11-25", [0.6] * 16)  # 11-10..11-25 连续日历日
        return conn

    def test_scope_and_periods(self, tmp_path, monkeypatch):
        conn = self._setup(tmp_path, monkeypatch)
        on_bt, on_fw = "2026-11-19", "2026-11-20"  # 均为 开（窗口满 10 行）
        _pick(conn, 19, on_bt, 1.0)
        _pick(conn, 19, on_bt, -1.0)
        _pick(conn, 24, on_fw, 2.0)
        _pick(conn, 24, on_fw, 3.0)
        _pick(conn, 19, "2026-11-21", -2.0)
        # 不入账：影子 / 旧规 / 一字 / 未结算 / 超额缺失 / 退役器
        _pick(conn, 19, on_fw, 9.0, note="影子·x")
        _pick(conn, 19, on_fw, 9.0, note="旧规·x")
        _pick(conn, 19, on_fw, 9.0, unbuyable=1)
        _pick(conn, 19, on_fw, 9.0, settled=0)
        _pick(conn, 19, on_fw, None)
        _pick(conn, 21, on_fw, 9.0)
        # 窗口不足 → 未知
        _pick(conn, 19, "2026-11-12", 5.0)
        conn.commit()

        led = bs.ledger(conn)
        bt_on = led["total"]["backtest"]["开"]
        fw_on = led["total"]["forward"]["开"]
        assert bt_on["n"] == 2 and bt_on["days"] == 1
        assert fw_on["n"] == 3 and fw_on["days"] == 2
        assert fw_on["win"] == round(2 / 3 * 100, 1)
        assert fw_on["med"] == 2.0
        assert led["total"]["backtest"]["未知"]["n"] == 1
        ids = {s["screener_id"] for s in led["per_screener"]}
        assert ids == {19, 24}
        s24 = next(s for s in led["per_screener"] if s["screener_id"] == 24)
        assert s24["forward"]["开"]["n"] == 2

    def test_forward_start_boundary(self, tmp_path, monkeypatch):
        conn = self._setup(tmp_path, monkeypatch)
        _pick(conn, 19, bs.FORWARD_START, 1.0)
        conn.commit()
        led = bs.ledger(conn)
        assert led["total"]["forward"]["开"]["n"] == 1
        assert led["total"]["backtest"].get("开", {"n": 0})["n"] == 0


class TestEndpoint:
    def test_endpoint_shape(self, tmp_path, monkeypatch):
        conn = TestLedger()._setup(tmp_path, monkeypatch)
        _pick(conn, 19, "2026-11-20", 1.0)
        conn.commit()
        conn.close()
        out = screener_api.screener_breadth_switch()
        assert out["date"] == "2026-11-20"
        assert out["today"]["state"] == "开"
        assert out["params"]["window"] == bs.WINDOW
        assert out["verdict"]["status"] == "collecting"
        assert out["total"]["forward"]["开"]["n"] == 1

    def test_endpoint_degrades_without_pulse(self, tmp_path, monkeypatch):
        conn = _make_db(tmp_path, monkeypatch, with_pulse=False)
        conn.execute("INSERT INTO screeners (id, name) VALUES (19, '一进二')")
        _pick(conn, 19, "2026-11-20", 1.0)
        conn.commit()
        conn.close()
        out = screener_api.screener_breadth_switch()
        assert out["today"]["state"] is None
        assert out["verdict"]["status"] == "collecting"
