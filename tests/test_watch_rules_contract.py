# -*- coding: utf-8 -*-
"""自选盯单规则化契约（2026-10-02 中改 v1 · TDD 红阶段）。

锁定 backend/watch_rules.py（未实现，红是预期状态）的契约：
- watch_rules / rule_events 两表结构（每票规则五要素 + 幂等落账去重键）；
- evaluate_watch_rules 电平评估（边界/形态引用/行情档门控/时段门控/指标降级）；
- reduce_rule_fires 边沿+滞回+冷却状态机（first/rearm/repeat、时间基、跨日重置）；
- persist_rule_events 幂等落账；build_rule_section 快照段（空规则零回归 T9）；
- sync_review_rules 复盘止损/触发价 → 次日盯单规则自动同步。

规则 dict 以解析后形态传入（sessions/regimes 为 list 或 None；DB 行的 JSON 列
解析属实现自由度，不入契约）。绿阶段红转绿，不改测试迁就实现。
"""
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

try:
    import watch_rules as wr
except ModuleNotFoundError:
    wr = None

DAY = "2026-10-02"
# 交易日内的相对时刻（epoch 秒，只需间隔语义正确）
EP_1000 = 1_761_000_000
EP_1002 = EP_1000 + 120
EP_1005 = EP_1000 + 300
EP_1020 = EP_1000 + 1200
EP_1129 = EP_1000 + 5340
EP_1301 = EP_1000 + 10860
EP_DAY2 = EP_1000 + 86400


def _require_module():
    assert wr is not None, "backend/watch_rules.py 未实现（契约红阶段预期）"


def _rule(**over):
    rule = {
        "id": "r-pct", "code": "600519", "kind": "threshold", "name": "涨超5%",
        "severity": "important", "direction": "up",
        "metric": "pct_chg", "op": ">=", "value": 5.0,
        "regimes": None, "sessions": None,
        "noise_mode": "first", "cooldown_s": 300, "sensitivity": 0.0,
        "enabled": 1, "origin": "manual", "review_date": None,
    }
    rule.update(over)
    return rule


def _row(**over):
    row = {
        "code": "600519", "name": "贵州茅台", "price": 1258.0, "pct_chg": 6.0,
        "volume_ratio": 2.5, "speed_5m": 0.5, "commit_ratio": 10.0,
        "excess": 1.0, "main_delta_1m": 1e7, "seal_shrink_pct": None,
        "signals": [],
    }
    row.update(over)
    return row


def _ctx(**over):
    ctx = {
        "trade_date": DAY, "is_trading_day": True,
        "session": "morning", "regime": "震荡",
    }
    ctx.update(over)
    return ctx


def _probe(rule, code="600519", value=None, triggered=True):
    return {
        "rule_id": rule["id"], "code": code, "name": "贵州茅台",
        "metric": rule.get("metric"), "value": value, "triggered": triggered,
    }


def _fired(events):
    return [e for e in events if e["cooldown_state"] == "fired"]


def _suppressed(events):
    return [e for e in events if e["cooldown_state"] == "suppressed"]


def _fresh_state(day=DAY):
    return {"day": day, "arms": {}}


def _mem_conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


# ---------------------------------------------------------------- 表结构契约


def test_tables_and_columns():
    _require_module()
    conn = _mem_conn()
    wr.ensure_tables(conn)
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"watch_rules", "rule_events"} <= tables
    rule_cols = {r[1] for r in conn.execute("PRAGMA table_info(watch_rules)")}
    # 每票规则五要素：价格线/阈值(metric+op+value)/灵敏度(sensitivity)/启停(enabled)/类型(kind)
    assert {
        "id", "code", "kind", "severity", "direction", "metric", "op", "value",
        "pattern", "regimes", "sessions", "noise_mode", "cooldown_s",
        "sensitivity", "enabled", "origin", "review_date",
    } <= rule_cols
    event_cols = {r[1] for r in conn.execute("PRAGMA table_info(rule_events)")}
    # 落账六要素：时间/代码/规则/级别/去重键/冷却状态
    assert {
        "trade_date", "ts", "code", "rule_id", "severity", "fired_kind",
        "dedup_key", "cooldown_state",
    } <= event_cols
    # 去重键唯一约束在场（幂等落账的 schema 保障）
    idx_cols = [
        [c[2] for c in conn.execute(f"PRAGMA index_info({r[1]})")]
        for r in conn.execute("PRAGMA index_list(rule_events)")
    ]
    assert ["dedup_key"] in idx_cols


# ---------------------------------------------------------------- T1/T10 电平评估边界


def test_t1_threshold_boundaries():
    _require_module()
    rule = _rule(op=">=", value=5.0)
    probes, _ = wr.evaluate_watch_rules([_row(pct_chg=4.99)], [rule], _ctx())
    # 差一脚不触发，但 probe 仍在（未触发电平也带 value——滞回带要读值，近线区尤甚）
    assert len(probes) == 1 and probes[0]["triggered"] is False and probes[0]["value"] == 4.99
    probes, _ = wr.evaluate_watch_rules([_row(pct_chg=5.0)], [rule], _ctx())
    assert len(probes) == 1 and probes[0]["triggered"] is True, "边界即触发（>=）"

    rule_down = _rule(op="<=", value=-3.0)
    probes, _ = wr.evaluate_watch_rules([_row(pct_chg=-3.0)], [rule_down], _ctx())
    assert probes[0]["triggered"] is True, "边界即触发（<=）"

    # 未触发电平也带 value——滞回带要读值
    probes, skips = wr.evaluate_watch_rules([_row(pct_chg=2.0)], [rule], _ctx())
    assert probes[0]["triggered"] is False and probes[0]["value"] == 2.0


def test_t1_metric_none_is_skip_not_crash():
    _require_module()
    rule = _rule()
    probes, skips = wr.evaluate_watch_rules([_row(pct_chg=None)], [rule], _ctx())
    assert probes == []
    assert skips[0]["reason"] == "metric_missing", "指标缺值留痕，不抛错不误触"


def test_t10_source_degradation_silent():
    _require_module()
    # 腾讯备源缺 f62 → main_delta_1m 为 None：引用该指标的规则静默跳过，不误响
    rule_main = _rule(id="r-flow", metric="main_delta_1m", op=">=", value=5e7)
    probes, skips = wr.evaluate_watch_rules(
        [_row(main_delta_1m=None)], [rule_main], _ctx())
    assert probes == []
    assert skips[0]["reason"] == "metric_missing"


# ---------------------------------------------------------------- T2 形态引用


def test_t2_pattern_reference():
    _require_module()
    rule = _rule(id="r-pat", kind="pattern", pattern="seal_decay",
                 severity="urgent", direction="warn")
    row = _row(signals=[{"key": "seal_decay", "label": "封单衰减",
                         "level": "warn", "detail": "较峰值12亿缩45%"}])
    probes, _ = wr.evaluate_watch_rules([row], [rule], _ctx())
    assert probes and probes[0]["triggered"] is True
    probes, _ = wr.evaluate_watch_rules([_row(signals=[])], [rule], _ctx())
    assert probes and probes[0]["triggered"] is False


def test_t2_pattern_whitelist():
    _require_module()
    bad = _rule(id="r-bad", kind="pattern", pattern="ma_golden_cross")
    probes, skips = wr.evaluate_watch_rules([_row(signals=[])], [bad], _ctx())
    assert probes == []
    assert skips[0]["reason"] == "pattern_unknown", "白名单外的形态 key 拒绝"


@pytest.mark.parametrize("removed", [
    "bid_strong", "ask_heavy", "beat_board", "lag_board", "flow_streak", "volume_surge",
])
def test_t2_removed_signal_keys_leave_pattern_whitelist(removed):
    """2026-11-10 信号精简：已删的灯不能再被规则引用（线上 watch_rules 当日 0 行）。"""
    _require_module()
    assert removed not in wr.PATTERN_KEYS
    assert wr.PATTERN_KEYS == {"seal_up", "zha_ban", "seal_down", "seal_decay", "surge", "dive"}


# ---------------------------------------------------------------- T3 行情档门控


def test_t3_regime_gate():
    _require_module()
    rule = _rule(regimes=["震荡", "普涨"])
    probes, _ = wr.evaluate_watch_rules([_row(pct_chg=6.0)], [rule], _ctx(regime="震荡"))
    assert probes and probes[0]["triggered"] is True

    probes, skips = wr.evaluate_watch_rules([_row(pct_chg=6.0)], [rule], _ctx(regime="大跌"))
    assert probes == [] and skips[0]["reason"] == "regime_mismatch"

    # 缺档：白名单非空 + regime=None → 档位条件子句 inert + 留痕（对齐 spec fail-closed）
    probes, skips = wr.evaluate_watch_rules([_row(pct_chg=6.0)], [rule], _ctx(regime=None))
    assert probes == [] and skips[0]["reason"] == "regime_missing"


def test_t3_no_whitelist_regime_independent():
    _require_module()
    plain = _rule(regimes=None)
    probes, skips = wr.evaluate_watch_rules([_row(pct_chg=6.0)], [plain], _ctx(regime=None))
    assert probes and probes[0]["triggered"] is True and skips == [], \
        "无白名单=档位无关：缺档不受影响（止损线永不被缺档静音）"


# ---------------------------------------------------------------- T4 时段感知


def test_t4_session_of_minute_boundaries():
    _require_module()
    s = wr.session_of_minute
    assert s(5, 554) == "pre_open"
    assert s(5, 555) == "auction" and s(5, 564) == "auction"
    assert s(5, 565) == "transition" and s(5, 569) == "transition"
    assert s(5, 570) == "morning" and s(5, 689) == "morning"
    assert s(5, 690) == "lunch" and s(5, 779) == "lunch"
    assert s(5, 780) == "afternoon" and s(5, 896) == "afternoon"
    assert s(5, 897) == "closing" and s(5, 899) == "closing"
    assert s(5, 900) == "post_close"
    assert s(6, 600) == "closed" and s(0, 600) == "closed", "周末整日 closed"


def test_t4_session_mask_default_continuous():
    _require_module()
    # 缺省（sessions=None）= 连续竞价：集合竞价段不评估
    probes, skips = wr.evaluate_watch_rules([_row(pct_chg=6.0)], [_rule()], _ctx(session="auction"))
    assert probes == [] and skips[0]["reason"] == "session_mask"
    probes, _ = wr.evaluate_watch_rules([_row(pct_chg=6.0)], [_rule()], _ctx(session="morning"))
    assert probes and probes[0]["triggered"] is True


def test_t4_session_mask_explicit():
    _require_module()
    auction_rule = _rule(id="r-auction", sessions=["auction", "closing"])
    probes, _ = wr.evaluate_watch_rules(
        [_row(pct_chg=6.0)], [auction_rule], _ctx(session="auction"))
    assert probes and probes[0]["triggered"] is True
    probes, skips = wr.evaluate_watch_rules(
        [_row(pct_chg=6.0)], [auction_rule], _ctx(session="morning"))
    assert probes == [] and skips[0]["reason"] == "session_mask"


def test_t4_not_trading_day_all_inert():
    _require_module()
    probes, skips = wr.evaluate_watch_rules(
        [_row(pct_chg=6.0)], [_rule()], _ctx(is_trading_day=False))
    assert probes == [] and skips[0]["reason"] == "not_trading_day"


def test_t4_disabled_and_no_row_leave_trace():
    _require_module()
    _, skips = wr.evaluate_watch_rules(
        [_row(pct_chg=6.0)], [_rule(enabled=0)], _ctx())
    assert skips[0]["reason"] == "disabled"
    _, skips = wr.evaluate_watch_rules(
        [_row(code="600519")], [_rule(code="000002")], _ctx())
    assert skips[0]["reason"] == "no_row", "规则票不在快照行（含不在自选）留痕"


# ---------------------------------------------------------------- T5/T6/T8 状态机


def test_t5_first_edge_only():
    _require_module()
    rule = _rule(noise_mode="first")
    rules_by_id = {rule["id"]: rule}
    hit = [_probe(rule, value=6.0, triggered=True)]

    events, state = wr.reduce_rule_fires(hit, rules_by_id, _fresh_state(), EP_1000, DAY)
    assert [e["fired_kind"] for e in _fired(events)] == ["first"]
    assert _suppressed(events) == []

    # 持续电平真 → 不再响、不再记
    events2, _ = wr.reduce_rule_fires(hit, rules_by_id, state, EP_1002, DAY)
    assert events2 == []


def test_t6_rearm_hysteresis_band():
    _require_module()
    rule = _rule(metric="pct_chg", op=">=", value=5.0, sensitivity=0.1,
                 noise_mode="rearm", cooldown_s=300)
    rules_by_id = {rule["id"]: rule}
    hit = [_probe(rule, value=5.2, triggered=True)]
    near = [_probe(rule, value=4.95, triggered=False)]   # 未触发电平但在带内（≥4.9）
    left = [_probe(rule, value=4.8, triggered=False)]    # 出带（<4.9）

    events, state = wr.reduce_rule_fires(hit, rules_by_id, _fresh_state(), EP_1000, DAY)
    assert [e["fired_kind"] for e in _fired(events)] == ["first"], "rearm 模式首沿=first"

    # 带内回落：仍 active，无事件
    events, state = wr.reduce_rule_fires(near, rules_by_id, state, EP_1002, DAY)
    assert events == []

    # 带内抖动（回真但从未出带）：无新沿，不响
    events, state = wr.reduce_rule_fires(hit, rules_by_id, state, EP_1005, DAY)
    assert events == []

    # 出带 → 左侧；再上升沿且过冷却 → rearm 再响
    events, state = wr.reduce_rule_fires(left, rules_by_id, state, EP_1005 + 60, DAY)
    assert events == []
    events, state = wr.reduce_rule_fires(hit, rules_by_id, state, EP_1020, DAY)
    assert [e["fired_kind"] for e in _fired(events)] == ["rearm"]


def test_t6_rearm_cooldown_suppressed_leaves_trace():
    _require_module()
    rule = _rule(noise_mode="rearm", cooldown_s=600)
    rules_by_id = {rule["id"]: rule}
    hit = [_probe(rule, value=6.0, triggered=True)]
    left = [_probe(rule, value=2.0, triggered=False)]

    _, state = wr.reduce_rule_fires(hit, rules_by_id, _fresh_state(), EP_1000, DAY)
    _, state = wr.reduce_rule_fires(left, rules_by_id, state, EP_1002, DAY)
    # 120s 后再上升沿：未过 600s 冷却 → suppressed（落账留痕，不进 feed）
    events, _ = wr.reduce_rule_fires(hit, rules_by_id, state, EP_1000 + 120 + 1, DAY)
    assert _fired(events) == []
    assert [e["fired_kind"] for e in _suppressed(events)] == ["rearm"]
    assert _suppressed(events)[0]["dedup_key"].endswith(":s"), "suppressed 去重键带状态后缀"


def test_t8_lunch_no_refire_time_based():
    _require_module()
    rule = _rule(noise_mode="first")
    rules_by_id = {rule["id"]: rule}
    hit = [_probe(rule, value=6.0, triggered=True)]
    _, state = wr.reduce_rule_fires(hit, rules_by_id, _fresh_state(), EP_1129 - 5340, DAY)
    # 11:29 激活 → 午休轮询停 → 13:01 快照恢复仍 active：不重响（时间基，非轮次基）
    events, _ = wr.reduce_rule_fires(hit, rules_by_id, state, EP_1301, DAY)
    assert _fired(events) == [] and _suppressed(events) == []


def test_t8_repeat_time_base_across_lunch():
    _require_module()
    rule = _rule(noise_mode="repeat", cooldown_s=300)
    rules_by_id = {rule["id"]: rule}
    hit = [_probe(rule, value=6.0, triggered=True)]
    _, state = wr.reduce_rule_fires(hit, rules_by_id, _fresh_state(), EP_1129, DAY)
    # 持续真、间隔 92 分钟 > 冷却 300s → repeat 一响
    events, _ = wr.reduce_rule_fires(hit, rules_by_id, state, EP_1301, DAY)
    assert [e["fired_kind"] for e in _fired(events)] == ["repeat"]


def test_t8_repeat_within_cooldown_suppressed():
    _require_module()
    rule = _rule(noise_mode="repeat", cooldown_s=300)
    rules_by_id = {rule["id"]: rule}
    hit = [_probe(rule, value=6.0, triggered=True)]
    _, state = wr.reduce_rule_fires(hit, rules_by_id, _fresh_state(), EP_1000, DAY)
    events, _ = wr.reduce_rule_fires(hit, rules_by_id, state, EP_1002, DAY)
    assert _fired(events) == [] and len(_suppressed(events)) == 1


def test_t8_cross_day_state_reset():
    _require_module()
    rule = _rule(noise_mode="first")
    rules_by_id = {rule["id"]: rule}
    hit = [_probe(rule, value=6.0, triggered=True)]
    _, state_day1 = wr.reduce_rule_fires(hit, rules_by_id, _fresh_state(), EP_1000, DAY)
    # 次日同一持续电平：state 跨日重置 → 重新算 first（新交易日的首响）
    events, _ = wr.reduce_rule_fires(
        hit, rules_by_id, state_day1, EP_DAY2, "2026-10-03")
    assert [e["fired_kind"] for e in _fired(events)] == ["first"]


def test_build_rule_section_hydrates_daily_first_from_ledger():
    _require_module()
    rule = _rule(noise_mode="first")
    conn = _mem_conn()
    wr.ensure_tables(conn)
    legacy_ts = "2026-10-02T10:00:00+08:00"
    wr.persist_rule_events(conn, [_event(
        fired_kind="rearm", cooldown_state="fired",
        dedup_key=f"{DAY}:600519:r-pct:r1:f", ts=legacy_ts,
    )])

    section, state = wr.build_rule_section(
        [rule], [_row()], _fresh_state(), conn, _ctx())
    arm = state["arms"]["600519:r-pct"]
    expected_epoch = datetime.fromisoformat(legacy_ts).timestamp()

    assert arm["last_fire_epoch"] == expected_epoch
    assert [event["fired_kind"] for event in section["rule_events"]] == ["rearm"]
    assert section["rules_status"] == {
        "enabled": 1, "fired_today": 1, "suppressed_today": 1,
    }


def test_build_rule_section_filters_out_removed_watch_codes_while_preserving_ledger():
    """2026-12-21 进化审 Shape A：已移出自选的票当日历史 rule_events 不得再进快照 feed，同时库表审计记录保留。"""
    _require_module()
    conn = _mem_conn()
    wr.ensure_tables(conn)
    wr.persist_rule_events(conn, [
        _event(code="600519", rule_id="r-pct", dedup_key=f"{DAY}:600519:r-pct:first:f"),
        _event(code="300408", name="三环集团", rule_id="auto:outflow:5m:300408",
               rule_name="5分钟主力急撤", severity="urgent",
               dedup_key=f"{DAY}:300408:auto:outflow:5m:300408:first:f"),
    ])

    section, _ = wr.build_rule_section(
        [_rule(code="600519")], [_row(code="600519", pct_chg=1.0)], _fresh_state(), conn, _ctx(),
    )
    assert [ev["code"] for ev in section["rule_events"]] == ["600519"]
    # 空自选时快照 rule_events 也必须清空（零残留）
    empty_section, _ = wr.build_rule_section([], [], _fresh_state(), conn, _ctx())
    assert empty_section["rule_events"] == []
    # DB 落账保持完整，供 /api/watchlist/rule-events 审计查询
    assert conn.execute("SELECT COUNT(*) FROM rule_events WHERE trade_date=?", (DAY,)).fetchone()[0] == 2


# ---------------------------------------------------------------- 落账幂等


def _event(**over):
    event = {
        "code": "600519", "name": "贵州茅台", "rule_id": "r-pct",
        "rule_name": "涨超5%", "severity": "important", "direction": "up",
        "fired_kind": "first", "dedup_key": f"{DAY}:600519:r-pct:first:f",
        "ts": "2026-10-02T10:00:00+08:00", "detail": "现价6.0%", "cooldown_state": "fired",
    }
    event.update(over)
    return event


def test_persist_rule_events_idempotent():
    _require_module()
    conn = _mem_conn()
    wr.ensure_tables(conn)
    n1 = wr.persist_rule_events(conn, [_event()])
    n2 = wr.persist_rule_events(conn, [_event()])
    assert (n1, n2) == (1, 0), "同去重键重放零插入（INSERT OR IGNORE）"
    count = conn.execute("SELECT COUNT(*) FROM rule_events").fetchone()[0]
    assert count == 1


def test_dedup_key_formulas():
    _require_module()
    base = f"{DAY}:600519:r-pct"
    assert wr.dedup_key_for(DAY, "600519", "r-pct", "first", 0, 0, 300, "fired") == f"{base}:first:f"
    assert wr.dedup_key_for(DAY, "600519", "r-pct", "rearm", 2, 0, 300, "fired") == f"{base}:r2:f"
    assert wr.dedup_key_for(DAY, "600519", "r-pct", "rearm", 2, 0, 300, "suppressed") == f"{base}:r2:s"
    bucket = 1761000000 // 300
    assert wr.dedup_key_for(DAY, "600519", "r-pct", "repeat", 0, 1761000000, 300, "fired") == f"{base}:c{bucket}:f"


# ---------------------------------------------------------------- T9 零回归


def test_t9_empty_rules_zero_regression():
    _require_module()
    import copy

    conn = _mem_conn()
    wr.ensure_tables(conn)
    rows = [_row(pct_chg=6.0)]
    rows_before = copy.deepcopy(rows)

    section, _ = wr.build_rule_section([], rows, _fresh_state(), conn, _ctx())

    assert section["rule_events"] == []
    assert section["rules_status"] == {"enabled": 0, "fired_today": 0, "suppressed_today": 0}
    assert section["session"] == "morning"
    # stocks 行不被触碰：既有信号/富化字段原样（compute_signals 一行不动）
    assert rows == rows_before


# ---------------------------------------------------------------- 复盘同步契约


def _reviews_conn():
    conn = _mem_conn()
    wr.ensure_tables(conn)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL, name TEXT DEFAULT '',
            review_date TEXT NOT NULL,
            trigger_price REAL, stop_price REAL,
            position_status TEXT DEFAULT 'watch',
            UNIQUE(symbol, review_date)
        )
        """
    )
    return conn


def test_sync_creates_rules_from_latest_review():
    _require_module()
    conn = _reviews_conn()
    conn.executemany(
        "INSERT INTO reviews (symbol, name, review_date, trigger_price, stop_price, position_status)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("600519", "贵州茅台", "2026-09-30", 1240.0, 1200.0, "holding"),  # 旧复盘（被最新覆盖）
            ("600519", "贵州茅台", "2026-10-01", 1258.0, 1240.0, "holding"),  # 最新有效复盘
            ("000001", "平安银行", "2026-10-01", None, 10.0, "exited"),       # 已退出：不生成
            ("300750", "宁德时代", "2026-10-01", 250.0, None, "watch"),       # 只有触发价
            ("688981", "中芯国际", "2026-10-01", 60.0, 55.0, "watch"),        # 不在自选：skip 回报
        ],
    )
    conn.commit()
    report = wr.sync_review_rules(DAY, conn, {"600519", "000001", "300750"})

    assert report["created"] == 3, "600519 两条（stop+trigger）+ 300750 一条（trigger）"
    assert report["skipped_not_in_watch"] == ["688981"]

    stop = dict(conn.execute(
        "SELECT * FROM watch_rules WHERE id='auto:stop:600519'").fetchone())
    assert stop["kind"] == "price_line" and stop["metric"] == "price"
    assert stop["op"] == "<=" and stop["value"] == 1240.0
    assert stop["severity"] == "urgent" and stop["direction"] == "down"
    assert stop["noise_mode"] == "first"
    assert stop["origin"] == "review_sync" and stop["review_date"] == "2026-10-01"
    assert stop["enabled"] == 1 and stop["regimes"] is None, "止损线档位无关，永不被缺档静音"

    trigger = dict(conn.execute(
        "SELECT * FROM watch_rules WHERE id='auto:trigger:600519'").fetchone())
    assert trigger["op"] == ">=" and trigger["value"] == 1258.0
    assert trigger["severity"] == "important" and trigger["direction"] == "up"
    assert trigger["noise_mode"] == "first"

    assert conn.execute("SELECT COUNT(*) FROM watch_rules").fetchone()[0] == 3


def test_sync_idempotent_and_follows_review_edits():
    _require_module()
    conn = _reviews_conn()
    conn.execute(
        "INSERT INTO reviews (symbol, name, review_date, trigger_price, stop_price, position_status)"
        " VALUES ('600519', '贵州茅台', '2026-10-01', 1258.0, 1240.0, 'holding')")
    conn.commit()
    wr.sync_review_rules(DAY, conn, {"600519"})

    # 幂等重跑：零新增零变更
    report2 = wr.sync_review_rules(DAY, conn, {"600519"})
    assert (report2["created"], report2["updated"], report2["removed"]) == (0, 0, 0)

    # 复盘改价（同日行更新，最新复盘胜出）→ 次日规则跟价
    conn.execute("UPDATE reviews SET stop_price=1245.0 WHERE symbol='600519'")
    conn.commit()
    report3 = wr.sync_review_rules(DAY, conn, {"600519"})
    assert report3["updated"] == 1
    assert conn.execute(
        "SELECT value FROM watch_rules WHERE id='auto:stop:600519'").fetchone()[0] == 1245.0

    # 票转 exited → 撤自动规则（manual 规则永不被动）
    conn.execute("UPDATE reviews SET position_status='exited' WHERE symbol='600519'")
    conn.commit()
    report4 = wr.sync_review_rules(DAY, conn, {"600519"})
    assert report4["removed"] == 2
    assert conn.execute(
        "SELECT COUNT(*) FROM watch_rules WHERE origin='review_sync'").fetchone()[0] == 0


def test_sync_ignores_today_review():
    _require_module()
    conn = _reviews_conn()
    conn.executemany(
        "INSERT INTO reviews (symbol, name, review_date, trigger_price, stop_price, position_status)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("600519", "贵州茅台", "2026-10-01", 1258.0, 1240.0, "holding"),
            ("600519", "贵州茅台", "2026-10-02", 1300.0, 1280.0, "holding"),  # 当日复盘：不参与
        ],
    )
    conn.commit()
    wr.sync_review_rules(DAY, conn, {"600519"})
    assert conn.execute(
        "SELECT value FROM watch_rules WHERE id='auto:stop:600519'").fetchone()[0] == 1240.0, \
        "latest review_date < 今日 严格小于：当日盘中改复盘次日才生效"


def test_sync_migrates_existing_stop_rearm_to_first():
    _require_module()
    conn = _reviews_conn()
    legacy_spec = wr._auto_spec(
        "auto:stop:600519", "600519", "<=", 1240.0, "urgent", "down",
        "rearm", "2026-10-01", "破止损")
    wr._insert_rule(conn, legacy_spec, "2026-10-01T09:30:00+08:00")
    conn.execute(
        "INSERT INTO reviews (symbol, name, review_date, trigger_price, "
        "stop_price, position_status) VALUES "
        "('600519', '贵州茅台', '2026-10-01', 1258.0, 1240.0, 'holding')"
    )
    conn.commit()

    report = wr.sync_review_rules(DAY, conn, {"600519"})
    mode = conn.execute(
        "SELECT noise_mode FROM watch_rules WHERE id='auto:stop:600519'"
    ).fetchone()[0]
    assert report["updated"] == 1
    assert mode == "first"

    rerun = wr.sync_review_rules(DAY, conn, {"600519"})
    assert rerun["updated"] == 0
