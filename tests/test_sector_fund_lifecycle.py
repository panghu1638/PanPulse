"""板块资金生命周期盘中提醒（任务 11-22-sector-fund-lifecycle-alert）。

全部离线：
DB 用 tmp sqlite，分钟资金/分时/日线全部注入。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import sector_fund_lifecycle as sfl

CN = ZoneInfo("Asia/Shanghai")
D0, D1, D2 = "2026-11-19", "2026-11-20", "2026-11-23"


def lim(symbol, streak=1, first="10:00", boards=("机器人",), name=None, float_mv=50.0):
    suffix = ".SH" if symbol.startswith("6") else ".SZ"
    return {
        "symbol": symbol, "ts_code": symbol + suffix, "name": name or f"票{symbol}",
        "streak": streak, "first_limit_time": first, "float_mv_yi": float_mv,
        "digest_fund_boards": list(boards),
    }


def item(code, name, net=1.0, pct=0.5, amount=100.0, up_ratio=60.0, sector=None):
    return {"board_code": code, "sector": sector or name, "board_name": name,
            "today_net_yi": net, "pct_chg": pct, "amount_yi": amount, "up_ratio": up_ratio}


# ---------------------------------------------------------------- AC1 情绪档 / 门槛 / 龙头 / 别名

class TestLaunch:
    def test_tier_from_phase(self):
        assert sfl.sentiment_tier("ferment") == "hot"
        assert sfl.sentiment_tier("climax") == "hot"
        for phase in ("ice", "repair", "divergence", "retreat"):
            assert sfl.sentiment_tier(phase) == "cold"
        assert sfl.sentiment_tier(None) is None
        assert sfl.sentiment_tier("") is None
        assert sfl.sentiment_tier("bogus") is None

    def test_threshold_boundaries(self):
        items = [item("BK1", "机器人")]
        for n, tier, launched in ((4, "hot", False), (5, "hot", True), (1, "cold", False), (2, "cold", True)):
            rows = [lim(f"60000{i}") for i in range(n)]
            boards = sfl.launched_boards(sfl.map_limit_ups(rows, items), tier)
            assert bool(boards) is launched, (n, tier)

    def test_leader_streak_then_first_time_then_code(self):
        rows = [lim("600003", streak=2, first="09:31"), lim("600002", streak=3, first="10:30"),
                lim("600001", streak=3, first="10:30"), lim("600004", streak=3, first="11:00")]
        assert sfl.pick_leader(rows)["symbol"] == "600001"
        rows2 = [lim("600005", streak=2, first="09:31"), lim("600006", streak=2, first=None)]
        assert sfl.pick_leader(rows2)["symbol"] == "600005"

    def test_alias_boards_merged(self):
        items = [item("BK1", "机器人", amount=300), item("BK2", "人形机器人", amount=100),
                 item("BK3", "光刻胶")]
        rows = [lim("600001", streak=3, boards=("机器人", "人形机器人")),
                lim("600002", boards=("机器人", "人形机器人")),
                lim("600003", boards=("光刻胶",)), lim("600004", boards=("光刻胶",))]
        boards = sfl.launched_boards(sfl.map_limit_ups(rows, items), "cold")
        names = {b["board_name"]: b for b in boards}
        assert set(names) == {"机器人", "光刻胶"}
        assert names["机器人"]["aliases"] == ["人形机器人"]
        assert names["机器人"]["leader"]["symbol"] == "600001"

    def test_unmapped_limit_ups_ignored(self):
        boards = sfl.map_limit_ups([lim("600001", boards=("不存在",))], [item("BK1", "机器人")])
        assert boards == {}


# ---------------------------------------------------------------- AC2 D0 标签

class TestD0Tag:
    def test_three_outcomes(self):
        assert sfl.d0_tag(item("BK1", "x", net=0.8, pct=1.2), 0) == "有潜伏"
        assert sfl.d0_tag(item("BK1", "x", net=0.8, pct=3.5), 0) == "无潜伏"
        assert sfl.d0_tag(item("BK1", "x", net=-0.2, pct=1.0), 0) == "无潜伏"
        assert sfl.d0_tag(item("BK1", "x", net=0.8, pct=1.0), 2) == "无潜伏"
        assert sfl.d0_tag(None, 0) == "未知"
        assert sfl.d0_tag(item("BK1", "x", net=0.8, pct=1.0), None) == "未知"
        assert sfl.d0_tag({"board_code": "BK1", "today_net_yi": None, "pct_chg": 1.0}, 0) == "未知"


# ---------------------------------------------------------------- AC3 D2 状态

def pts(*pairs):
    return [{"bucket": b, "pct_chg": p, "today_net_yi": 1.0} for b, p in pairs]


class TestD2State:
    def test_pullback(self):
        st = sfl.d2_state(pts(("09:40", 1.0), ("10:00", 2.4), ("10:20", 1.2)), now_minute=10 * 60 + 25)
        assert st["state"] == "pullback"
        assert st["high_pct"] == 2.4 and st["cur_pct"] == 1.2

    def test_pullback_boundary(self):
        # 最高 1.0（刚好达标）、当前 0.5（刚好回吐一半）→ 回落；0.51 → 不算回落
        assert sfl.d2_state(pts(("09:40", 1.0), ("09:50", 0.5)), now_minute=600)["state"] == "pullback"
        assert sfl.d2_state(pts(("09:40", 1.0), ("09:50", 0.51)), now_minute=600)["state"] == "weak"
        assert sfl.d2_state(pts(("09:40", 0.99), ("09:50", 0.2)), now_minute=600)["state"] == "weak"

    def test_continue_and_weak(self):
        assert sfl.d2_state(pts(("09:40", 1.5), ("10:00", 1.8)), now_minute=605)["state"] == "continue"
        assert sfl.d2_state(pts(("09:40", -0.5), ("10:00", -1.0)), now_minute=605)["state"] == "weak"

    def test_unknown_on_lag_and_gaps(self):
        assert sfl.d2_state(pts(("10:00", 1.5)), now_minute=10 * 60 + 21)["state"] == "unknown"
        assert sfl.d2_state(pts(("10:00", 1.5)), now_minute=10 * 60 + 20)["state"] == "continue"
        assert sfl.d2_state([], now_minute=600)["state"] == "unknown"
        gap = [{"bucket": "10:00", "pct_chg": None, "today_net_yi": 1.0}]
        assert sfl.d2_state(gap, now_minute=605)["state"] == "unknown"

    def test_unknown_when_open_high_missing(self):
        # 2026-11-23 实况：09:30–10:00 报价全降级，首个有效涨幅点 10:10。开盘冲高没采到，
        # 拿 10:10 当「最高」会把冲高回落误判成低走 → 判不了。
        late = pts(("10:10", -1.79), ("10:40", -3.08), ("11:00", -2.48))
        st = sfl.d2_state(late, now_minute=11 * 60 + 10)
        assert st["state"] == "unknown"
        assert "开盘" in st["reason"]
        assert st["high_pct"] is None
        # 开盘段降级但带空值的点不算覆盖；10:00 有有效点即算覆盖
        holes = [{"bucket": "09:40", "pct_chg": None, "today_net_yi": 1.0}] + late
        assert sfl.d2_state(holes, now_minute=11 * 60 + 10)["state"] == "unknown"
        covered = pts(("10:00", -1.0), ("11:00", -2.48))
        assert sfl.d2_state(covered, now_minute=11 * 60 + 10)["state"] == "weak"


# ---------------------------------------------------------------- AC4 四象限 + 规模门

class TestQuadrant:
    def test_leader_gate_boundary(self):
        # 流通市值 10 亿 → 0.05% = 50 万，绝对门 1000 万生效
        assert sfl.leader_outflow(-9_990_000, 10.0) is False
        assert sfl.leader_outflow(-10_000_000, 10.0) is True
        assert sfl.leader_outflow(5e7, 10.0) is False
        # 流通市值 1000 亿 → 0.05% = 5000 万
        assert sfl.leader_outflow(-4e7, 1000.0) is False
        assert sfl.leader_outflow(-5e7, 1000.0) is True

    def test_follower_residual_boundary(self):
        # 整板 −0.6 亿，龙头 −0.11 亿 → 残差 −0.49（不算）；龙头 −0.1 亿 → −0.5（算）
        assert sfl.follower_outflow(-0.6, -11_000_000) == (-0.49, False)
        assert sfl.follower_outflow(-0.6, -10_000_000) == (-0.5, True)

    @pytest.mark.parametrize("leader_out,follow_out,code", [
        (True, True, "retreat"), (False, True, "diverge"),
        (True, False, "rotate"), (False, False, "washout"),
    ])
    def test_mapping(self, leader_out, follow_out, code):
        assert sfl.quadrant(leader_out, follow_out) == code
        assert sfl.DIAGNOSES[code]["action"]
        assert sfl.DIAGNOSES[code]["invalidation"]

    def test_tags_do_not_change_code(self):
        assert "高潮次日" in sfl.sentiment_tags("hot")
        assert "低情绪·看资金留存" in sfl.sentiment_tags("cold")


# ---------------------------------------------------------------- 编排夹具

@pytest.fixture
def conn_factory(tmp_path):
    db = tmp_path / "t.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE market_sector_snapshots (trade_date TEXT, source TEXT, snapshot_key TEXT, payload TEXT)")
    conn.execute("CREATE TABLE market_limit_pool_details (trade_date TEXT, direction TEXT, ts_code TEXT, payload TEXT, updated_at TEXT)")
    conn.execute("CREATE TABLE market_pulse_history (trade_date TEXT PRIMARY KEY, emotion_phase TEXT)")
    conn.commit()
    conn.close()

    def factory():
        c = sqlite3.connect(db)
        c.row_factory = sqlite3.Row
        return c
    return factory


def put_snapshot(factory, date, hhmm, items, status="ready"):
    c = factory()
    c.execute("INSERT INTO market_sector_snapshots VALUES (?,?,?,?)",
              (date, sfl.SNAPSHOT_SOURCE, f"{date} {hhmm}", json.dumps({"status": status, "items": items})))
    c.commit()
    c.close()


def put_limits(factory, date, rows):
    c = factory()
    c.executemany("INSERT INTO market_limit_pool_details VALUES (?,?,?,?,?)",
                  [(date, "up", r["ts_code"], json.dumps(r, ensure_ascii=False), "") for r in rows])
    c.commit()
    c.close()


def put_phase(factory, date, phase):
    c = factory()
    c.execute("INSERT INTO market_pulse_history VALUES (?,?)", (date, phase))
    c.commit()
    c.close()


def seed(factory, *, phase="retreat", d2_pct=((("09:40", 1.0), ("10:00", 2.4), ("10:20", 1.0))), d2_net=-1.0):
    put_snapshot(factory, D0, "15:00", [item("BK1", "机器人", net=0.8, pct=1.0)])
    put_limits(factory, D0, [lim("000009", boards=("别的板",))])
    put_snapshot(factory, D1, "15:00", [item("BK1", "机器人", net=3.0, pct=4.0)])
    put_limits(factory, D1, [lim("600001", streak=3, first="09:35"), lim("600002", first="10:10"),
                             lim("600003", first="13:00")])
    put_phase(factory, D1, phase)
    for hhmm, pct in d2_pct:
        put_snapshot(factory, D2, hhmm, [item("BK1", "机器人", net=d2_net, pct=pct)])


def flows(mapping):
    def fetch(code):
        value = mapping.get(code)
        if isinstance(value, Exception):
            raise value
        if value is None:
            return []
        return [{"t": "10:20", "main": value}]
    return fetch


NOW = datetime(2026, 11, 23, 10, 25, tzinfo=CN)


class TestBuild:
    def test_full_chain_retreat(self, conn_factory):
        seed(conn_factory)
        payload = sfl.build_sector_fund_lifecycle(
            D2, NOW, conn_factory=conn_factory,
            flow_fetcher=flows({"600001": -3e7, "600002": -1e7, "600003": 2e6}),
        )
        assert payload["status"] == "ok"
        assert payload["d1_date"] == D1 and payload["d0_date"] == D0
        assert payload["tier"] == "cold" and payload["threshold"] == 2
        (board,) = payload["boards"]
        assert board["d0_tag"] == "有潜伏"
        assert board["leader"]["symbol"] == "600001"
        assert board["d2"]["state"] == "pullback"
        # 整板 −1.0 亿 − 龙头 −0.3 亿 = −0.7 亿 → 跟风净流出
        assert board["diagnosis"] == "retreat"
        assert board["follower_residual_yi"] == -0.7
        assert "低情绪·看资金留存" in board["tags"]
        assert payload["as_of_bucket"] == f"{D2} 10:20"

    def test_washout_when_money_stays(self, conn_factory):
        seed(conn_factory, d2_net=0.5)
        payload = sfl.build_sector_fund_lifecycle(
            D2, NOW, conn_factory=conn_factory, flow_fetcher=flows({"600001": 1e7}))
        assert payload["boards"][0]["diagnosis"] == "washout"

    def test_hot_day_needs_five(self, conn_factory):
        seed(conn_factory, phase="climax")
        payload = sfl.build_sector_fund_lifecycle(D2, NOW, conn_factory=conn_factory, flow_fetcher=flows({}))
        assert payload["status"] == "ok"
        assert payload["tier"] == "hot" and payload["boards"] == []

    def _d0_degraded_close(self, factory, fallback):
        """D0 收盘档降级（11-19 实况：东财 13:50 起报价失败）；fallback=(时点, 净额, 涨幅) 或 None。"""
        c = factory()
        c.execute("DELETE FROM market_sector_snapshots WHERE trade_date=?", (D0,))
        c.commit()
        c.close()
        put_snapshot(factory, D0, "15:00",
                     [{"board_code": "BK1", "sector": "机器人", "board_name": "机器人",
                       "today_net_yi": None, "pct_chg": None}], status="degraded")
        if fallback:
            hhmm, net, pct = fallback
            put_snapshot(factory, D0, hhmm, [item("BK1", "机器人", net=net, pct=pct)])

    def test_d0_falls_back_to_last_valid_bucket(self, conn_factory):
        seed(conn_factory)
        self._d0_degraded_close(conn_factory, ("13:40", 0.8, 1.0))
        payload = sfl.build_sector_fund_lifecycle(D2, NOW, conn_factory=conn_factory, flow_fetcher=flows({}))
        assert payload["boards"][0]["d0_tag"] == "有潜伏（截至13:40）"

    def test_d0_morning_only_stays_unknown(self, conn_factory):
        # 午前的点代表不了收盘资金留存 → 仍「未知」
        seed(conn_factory)
        self._d0_degraded_close(conn_factory, ("11:20", 0.8, 1.0))
        payload = sfl.build_sector_fund_lifecycle(D2, NOW, conn_factory=conn_factory, flow_fetcher=flows({}))
        assert payload["boards"][0]["d0_tag"] == "未知"

    # ------------------------------------------------------------ AC5 fail-closed

    def test_missing_phase_unavailable(self, conn_factory):
        seed(conn_factory)
        c = conn_factory()
        c.execute("DELETE FROM market_pulse_history")
        c.commit()
        c.close()
        payload = sfl.build_sector_fund_lifecycle(D2, NOW, conn_factory=conn_factory, flow_fetcher=flows({}))
        assert payload["status"] == "unavailable"
        assert "相位" in payload["reason"]
        assert payload["boards"] == []

    def test_leader_flow_missing_is_unknown(self, conn_factory):
        seed(conn_factory)
        for missing in (None, RuntimeError("boom")):
            payload = sfl.build_sector_fund_lifecycle(
                D2, NOW, conn_factory=conn_factory, flow_fetcher=flows({"600001": missing}))
            board = payload["boards"][0]
            assert board["diagnosis"] == "unknown"
            assert "龙头分钟资金" in board["reason"]

    def test_history_day_never_diagnoses(self, conn_factory):
        seed(conn_factory, d2_pct=(("09:40", 1.0), ("10:00", 2.4), ("15:00", 1.0)))
        later = datetime(2026, 11, 24, 10, 0, tzinfo=CN)
        payload = sfl.build_sector_fund_lifecycle(D2, later, conn_factory=conn_factory,
                                                  flow_fetcher=flows({"600001": -3e7}))
        assert payload["is_today_live"] is False
        assert payload["boards"][0]["d2"]["state"] == "pullback"
        assert payload["boards"][0]["diagnosis"] == "unknown"
        assert sfl.record_events(conn_factory, payload, later, price_fetcher=lambda c: 10.0) == 0

    def test_degraded_null_points_skipped(self, conn_factory):
        # 10:20 降级档该板涨幅/净额为空 → 跳过，用 10:00 的点；10:25 时滞后 25 分钟 → 判不了
        seed(conn_factory, d2_pct=(("09:40", 1.0), ("10:00", 2.4)))
        put_snapshot(conn_factory, D2, "10:20",
                     [{"board_code": "BK1", "board_name": "机器人", "sector": "机器人",
                       "pct_chg": None, "today_net_yi": None}], status="degraded")
        payload = sfl.build_sector_fund_lifecycle(D2, NOW, conn_factory=conn_factory, flow_fetcher=flows({}))
        d2 = payload["boards"][0]["d2"]
        assert d2["bucket"] == "10:00" and d2["state"] == "unknown"
        early = datetime(2026, 11, 23, 10, 15, tzinfo=CN)
        payload = sfl.build_sector_fund_lifecycle(D2, early, conn_factory=conn_factory, flow_fetcher=flows({}))
        assert payload["boards"][0]["d2"]["state"] == "continue"

    def test_missing_tables_unavailable(self, tmp_path):
        def empty():
            c = sqlite3.connect(tmp_path / "empty.db")
            c.row_factory = sqlite3.Row
            return c
        payload = sfl.build_sector_fund_lifecycle(D2, NOW, conn_factory=empty, flow_fetcher=flows({}))
        assert payload["status"] == "unavailable"


# ---------------------------------------------------------------- AC6 台账

def _rows(factory):
    c = factory()
    try:
        return [dict(r) for r in c.execute("SELECT * FROM sector_lifecycle_ledger ORDER BY id")]
    finally:
        c.close()


class TestLedger:
    def _payload(self, factory, now=NOW, **flow):
        flow = flow or {"600001": -3e7}
        return sfl.build_sector_fund_lifecycle(D2, now, conn_factory=factory, flow_fetcher=flows(flow))

    def test_records_once_per_diagnosis(self, conn_factory):
        seed(conn_factory)
        payload = self._payload(conn_factory)
        price = lambda code: 10.0  # noqa: E731
        assert sfl.record_events(conn_factory, payload, NOW, price_fetcher=price) == 3
        assert sfl.record_events(conn_factory, payload, NOW, price_fetcher=price) == 0
        rows = _rows(conn_factory)
        assert {r["role"] for r in rows} == {"leader", "follower"}
        assert {r["diagnosis"] for r in rows} == {"retreat"}

    def test_diagnosis_change_adds_rows(self, conn_factory):
        seed(conn_factory)
        sfl.record_events(conn_factory, self._payload(conn_factory), NOW, price_fetcher=lambda c: 10.0)
        changed = self._payload(conn_factory, **{"600001": 1e7})  # 龙头不再流出 → 分化
        assert changed["boards"][0]["diagnosis"] == "diverge"
        assert sfl.record_events(conn_factory, changed, NOW, price_fetcher=lambda c: 10.0) == 3
        assert {r["diagnosis"] for r in _rows(conn_factory)} == {"retreat", "diverge"}

    def test_unknown_not_recorded(self, conn_factory):
        seed(conn_factory)
        payload = self._payload(conn_factory, **{"600001": None})
        assert sfl.record_events(conn_factory, payload, NOW, price_fetcher=lambda c: 10.0) == 0

    def test_control_arm_at_1450(self, conn_factory):
        seed(conn_factory, d2_pct=(("09:40", 1.2), ("14:40", 1.5), ("14:50", 1.6)))
        at = datetime(2026, 11, 23, 14, 52, tzinfo=CN)
        early = datetime(2026, 11, 23, 14, 45, tzinfo=CN)
        payload = sfl.build_sector_fund_lifecycle(D2, at, conn_factory=conn_factory, flow_fetcher=flows({}))
        assert payload["boards"][0]["d2"]["state"] == "continue"
        assert sfl.record_events(conn_factory, payload, early, price_fetcher=lambda c: 10.0) == 0
        assert sfl.record_events(conn_factory, payload, at, price_fetcher=lambda c: 10.0) == 3
        assert {r["diagnosis"] for r in _rows(conn_factory)} == {"control_continue"}

    def test_settle_t1_open_minus_cost(self, conn_factory):
        seed(conn_factory)
        sfl.record_events(conn_factory, self._payload(conn_factory), NOW, price_fetcher=lambda c: 10.0)
        bars = {
            "600001": [{"date": D2, "open": 10.0, "close": 10.0},
                       {"date": "2026-11-24", "open": 10.0, "close": 10.5}],
            "600002": [{"date": D2, "open": 10.0, "close": 10.0}],  # 停牌/未到 T+1
            "600003": [{"date": D2, "open": 10.0, "close": 10.0},
                       {"date": "2026-11-24", "open": 10.0, "close": 9.8}],
        }
        out = sfl.settle_ledger(conn_factory, lambda code, date: bars[code],
                                trade_dates_after=lambda d, n: ["2026-11-24"],
                                elapsed_through=lambda: "2026-11-24")
        assert out == {"pending": 3, "settled": 2}
        by_code = {r["ts_code"][:6]: r for r in _rows(conn_factory)}
        assert by_code["600001"]["t1_ret_net"] == pytest.approx(4.7)
        assert by_code["600003"]["t1_ret_net"] == pytest.approx(-2.3)
        assert by_code["600002"]["settled"] == 0


# ---------------------------------------------------------------- 调度窗口

def test_watch_window():
    at = lambda h, m: datetime(2026, 11, 23, h, m, tzinfo=CN)  # noqa: E731
    assert not sfl.in_watch_window(at(9, 39))
    assert sfl.in_watch_window(at(9, 40))
    assert sfl.in_watch_window(at(14, 57))
    assert not sfl.in_watch_window(at(14, 58))
