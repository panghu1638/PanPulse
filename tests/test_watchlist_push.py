# -*- coding: utf-8 -*-
"""盘中推票流水线：板块聚合门槛 / 成分过滤 / 每板块限量 / 新上榜基线 / 节假日与定格。"""
import sqlite3
import sys
import time
from datetime import datetime as real_datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import watchlist_push as wp
import watchlist_monitor as wm


class _FakeDateTime(real_datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 9, 16, 10, 30)


def _reset():
    wp._push_cache["at"] = 0.0
    wp._push_cache["payload"] = None
    wp._last_push_keys = None
    wp._last_sector_keys = None
    wp._resonance_first_seen = {}
    wp._last_push_rows = None
    wp._gone_rows = {}
    wp._push_session_day = ""
    wp._last_sector_entries = None
    wp._sector_gone_rows = {}
    wp._push_first_seen = {}
    wp._prev_boards_cache.update({"day": "", "prev_date": "", "boards": None})
    wp._exit_stats.update({"day": "", "graduated": set(), "exited": set()})
    wp._sector_mismatches.clear()


def _wire(monkeypatch, *, counts, members, index, order_book=None, flows=None,
          second_times=None, up_codes=None, broken_codes=None, max_streak=0):
    monkeypatch.setattr(
        wp, "_limit_sectors",
        lambda: (counts, up_codes or set(), broken_codes or set(), second_times or {}, max_streak),
    )
    # 默认隔离外部 IO（接力昨日池/板块资金窗/上榜台账写库/入榜时刻水化读库）：
    # 具体用例显式覆盖
    monkeypatch.setattr(wp, "_prev_limit_boards", lambda today: None)
    monkeypatch.setattr(wm, "board_fund_window_map", lambda: {})
    monkeypatch.setattr(wp, "_ledger_record", lambda today, rows: None)
    monkeypatch.setattr(wp, "_hydrate_first_seen", lambda today_iso: None)
    monkeypatch.setattr(wp, "_board_top_gainers_fallback", lambda sector: [])
    monkeypatch.setattr(wm, "board_index", lambda: index)
    monkeypatch.setattr(wm, "_batch_quotes", lambda codes: {})
    monkeypatch.setattr(
        wp, "_board_top_gainers", lambda board_code: members.get(board_code, [])
    )
    if order_book is not None:
        monkeypatch.setattr(wm, "fetch_order_book", lambda code, timeout=8.0: order_book)
    else:
        monkeypatch.setattr(
            wm, "fetch_order_book",
            lambda code, timeout=8.0: {"bid_vol": 100, "ask_vol": 0, "outer": 100.0, "inner": 50.0,
                                       "limit_up": 11.0, "limit_down": 9.0, "avg_price": 10.5,
                                       "seal_amount": None},
        )
    monkeypatch.setattr(
        wm, "flow_history",
        lambda code: [
            {"date": "2026-09-15", "main_net": 5e7},
            {"date": "2026-09-14", "main_net": 6e7},
        ],
    )


def _member(code, name, pct, main_net, amount=5e8, float_mv=30e8):
    return {"f12": code, "f14": name, "f2": 10.0, "f3": pct, "f6": amount,
            "f10": 2.5, "f15": 10.8, "f21": float_mv, "f11": 0.2,
            "f62": main_net, "f184": round(main_net / amount * 100, 2)}


def _session_env(monkeypatch):
    import market_sources

    monkeypatch.setattr(market_sources, "_is_calendar_trading_day", lambda now: True)
    monkeypatch.setattr(wp, "datetime", _FakeDateTime)


def test_one_board_resonance_qualifies(monkeypatch):
    _reset()
    counts = {"银行": 2, "白酒": 1, "煤炭": 1, "地产": 1}
    index = {
        "银行": {"code": "BK03", "pct": 0.5, "fund_yi": 2.0},   # 2板无条件成线（涨幅低也入）
        "白酒": {"code": "BK01", "pct": 2.0, "fund_yi": 3.5},   # 1板+同频：涨≥1% 且净流入>0
        "煤炭": {"code": "BK02", "pct": 2.0, "fund_yi": -1.0},  # 1板但板块净流出：不成线
        "地产": {"code": "BK04", "pct": 0.9, "fund_yi": 5.0},   # 1板但板块涨幅<1%：不成线
    }
    _wire(monkeypatch, counts=counts, members={}, index=index,
          second_times={"银行": "09:41"})
    payload = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 30))
    names = [s["name"] for s in payload["sectors"]]
    assert names == ["银行", "白酒"]              # 2板档恒排 1板同频档前
    flags = {s["name"]: s["resonance"] for s in payload["sectors"]}
    assert flags["银行"] is False
    assert flags["白酒"] is True
    # 成线时刻：强度档=第2板首封（回溯精确）；同频档=本会话首次确认时刻
    since = {s["name"]: s["since"] for s in payload["sectors"]}
    assert since["银行"] == "09:41"
    assert since["白酒"] == "10:30"
    # 预热队列：1板未同频的板块按涨幅排前 5（同频档不进、≥2板不进）
    assert [w["name"] for w in payload["warmup"]] == ["煤炭", "地产"]
    # 首轮无基线：板块不打「新」标
    assert all(s["is_new"] is False for s in payload["sectors"])

    # 第二轮新成线一个板块 → 只有它亮「新」；同频档时刻记首次、不随轮次漂移
    counts2 = dict(counts, 白酒=1, 证券=2)
    index2 = dict(index, 证券={"code": "BK05", "pct": 1.5, "fund_yi": 1.0})
    _wire(monkeypatch, counts=counts2, members={}, index=index2,
          second_times={"银行": "09:41", "证券": "10:35"})
    second = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 36))
    new_flags = {s["name"]: s["is_new"] for s in second["sectors"]}
    assert new_flags["证券"] is True
    assert new_flags["银行"] is False
    since2 = {s["name"]: s["since"] for s in second["sectors"]}
    assert since2["白酒"] == "10:30"             # 仍记首次确认时刻


def test_alias_and_stripped_suffix_rescue_dropped_sectors(monkeypatch, caplog):
    """9/16 审查 P0：化工制品5板（认知改名失配）与照明设备2板（板块名带Ⅱ后缀）
    曾被整线静默丢弃——别名表+索引剥后缀后必须双双入榜，剩余失配有哨兵日志。"""
    _reset()
    counts = {"化工制品": 5, "照明设备": 2, "不存在的线": 3}
    index = {
        "化学制品": {"code": "BK01", "pct": 2.0, "fund_yi": 1.0},   # 别名命中
        "照明设备": {"code": "BK02", "pct": 1.5, "fund_yi": 1.0},   # 已是剥后缀键
    }
    _wire(monkeypatch, counts=counts, members={}, index=index,
          second_times={"化工制品": "09:41", "照明设备": "10:02"})
    with caplog.at_level("WARNING", logger="watchlist_push"):
        payload = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 30))
    names = [s["name"] for s in payload["sectors"]]
    assert names == ["化工制品", "照明设备"]       # 5板在前，2板在后
    assert payload["sectors"][0]["since"] == "09:41"
    # 真失配板块有哨兵日志，不再无声
    assert any("不存在的线" in record.message for record in caplog.records)


def test_ths_aliases_rescue_shipping_and_plastics(monkeypatch):
    """同花顺真实行业名可成线，保留认知名；成分缺档不凭空推票。"""
    _reset()
    counts = {"航运港口": 3, "塑料": 2, "光模块": 2}
    index = {
        "港口航运": {"code": "", "pct": 0.8152, "fund_yi": None, "source": "ths_fallback"},
        "塑料制品": {"code": "", "pct": -1.1812, "fund_yi": None, "source": "ths_fallback"},
    }
    _wire(monkeypatch, counts=counts, members={}, index=index)
    payload = wp._build_push(_FakeDateTime(2026, 10, 8, 10, 30))

    assert [(s["name"], s["limit_count"], s["pct"], s["resonance"]) for s in payload["sectors"]] == [
        ("航运港口", 3, 0.8152, False),
        ("塑料", 2, -1.1812, False),
    ]
    assert payload["stocks"] == []
    assert payload["sector_mismatch_alerts"] == [
        {"sector": "光模块", "limit_count": 2, "first_seen": "2026-10-08T10:30:00"}
    ]
    assert set(wp._sector_mismatches) == {"光模块"}


def test_ths_alias_candidates_keep_original_sector_names(monkeypatch):
    """THS 索引无 BK，成分回退仍收到认知原名，以便命中原东财成分档。"""
    _reset()
    index = {
        "港口航运": {"code": "", "pct": 0.8152, "fund_yi": None, "source": "ths_fallback"},
        "塑料制品": {"code": "", "pct": -1.1812, "fund_yi": None, "source": "ths_fallback"},
    }
    _wire(monkeypatch, counts={"航运港口": 3, "塑料": 2}, members={}, index=index)
    primary_calls = []
    fallback_calls = []
    members = {
        "航运港口": _member("600001", "港口候选", 4.0, 0),
        "塑料": _member("600002", "塑料候选", 5.0, 0),
    }

    def fail_primary(board_code):
        primary_calls.append(board_code)
        raise RuntimeError("eastmoney unavailable")

    def fallback(sector):
        fallback_calls.append(sector)
        return [{**members[sector], "f62": None, "f184": None, "quote_source": "ths_archive+tencent"}]

    monkeypatch.setattr(wp, "_board_top_gainers", fail_primary)
    monkeypatch.setattr(wp, "_board_top_gainers_fallback", fallback)
    payload = wp._build_push(_FakeDateTime(2026, 10, 8, 10, 30))

    assert primary_calls == ["", ""]
    assert fallback_calls == ["航运港口", "塑料"]
    assert [(r["code"], r["sector"], r["industry"], r["sector_limit_count"], r["board_pct"])
            for r in payload["stocks"]] == [
        ("600001", "航运港口", "航运港口", 3, 0.8152),
        ("600002", "塑料", "塑料", 2, -1.1812),
    ]
    assert all(r["members_source"] == "ths_archive+tencent" and r["main_net"] is None
               for r in payload["stocks"])
    assert not payload.get("sector_mismatch_alerts")


def test_exact_board_names_precede_ths_aliases(monkeypatch):
    _reset()
    index = {
        "航运港口": {"code": "BK0450", "pct": 2.5, "fund_yi": 1.0},
        "塑料": {"code": "BK0454", "pct": 1.5, "fund_yi": 1.0},
        "港口航运": {"code": "", "pct": 0.8152, "fund_yi": None, "source": "ths_fallback"},
        "塑料制品": {"code": "", "pct": -1.1812, "fund_yi": None, "source": "ths_fallback"},
    }
    members = {
        "BK0450": [_member("600001", "港口候选", 4.0, 8e7)],
        "BK0454": [_member("600002", "塑料候选", 5.0, 6e7)],
    }
    _wire(monkeypatch, counts={"航运港口": 3, "塑料": 2}, members=members, index=index)
    payload = wp._build_push(_FakeDateTime(2026, 10, 8, 10, 30))

    assert [(s["name"], s["pct"]) for s in payload["sectors"]] == [("航运港口", 2.5), ("塑料", 1.5)]
    assert [r["code"] for r in payload["stocks"]] == ["600001", "600002"]
    assert not payload.get("sector_mismatch_alerts")


@pytest.mark.parametrize("recovered", [True, False], ids=["recovered", "absent-from-counts"])
def test_sector_mismatch_alert_lifecycle_preserves_history(monkeypatch, recovered):
    """恢复/移出仅撤当前告警；再失配仍用当日首见/max，跨日只重记当前失配。"""
    _reset()
    _wire(monkeypatch, counts={"航运港口": 3, "光模块": 4, "孤板": 1}, members={}, index={})
    first = wp._build_push(_FakeDateTime(2026, 10, 8, 10, 30))
    assert [a["sector"] for a in first["sector_mismatch_alerts"]] == ["光模块", "航运港口"]
    history = {name: dict(info) for name, info in wp._sector_mismatches.items()}

    # 分别覆盖原名恢复匹配、行业从本轮 counts 消失；真正持续失配仍保留 max 告警。
    counts = {"光模块": 2, "孤板": 1}
    index = {}
    if recovered:
        counts["航运港口"] = 3
        index["航运港口"] = {"code": "BK0450", "pct": 1.0, "fund_yi": 1.0}
    _wire(monkeypatch, counts=counts, members={}, index=index)
    second = wp._build_push(_FakeDateTime(2026, 10, 8, 11, 0))
    assert second["sector_mismatch_alerts"] == [
        {"sector": "光模块", "limit_count": 4, "first_seen": "2026-10-08T10:30:00"}
    ]
    assert wp._sector_mismatches == history

    # 没有本轮行业时不再显示历史告警，诊断字典仍保留全部历史。
    _wire(monkeypatch, counts={}, members={}, index={})
    cleared = wp._build_push(_FakeDateTime(2026, 10, 8, 11, 10))
    assert not cleared.get("sector_mismatch_alerts")
    assert wp._sector_mismatches == history

    # 同日再次失配：当前仍有1板也沿用历史 max 门槛；新增高点可抬高 max。
    _wire(monkeypatch, counts={"航运港口": 1, "光模块": 5}, members={}, index={})
    reappeared = wp._build_push(_FakeDateTime(2026, 10, 8, 13, 0))
    assert reappeared["sector_mismatch_alerts"] == [
        {"sector": "光模块", "limit_count": 5, "first_seen": "2026-10-08T10:30:00"},
        {"sector": "航运港口", "limit_count": 3, "first_seen": "2026-10-08T10:30:00"},
    ]
    history["光模块"]["limit_count"] = 5
    assert wp._sector_mismatches == history

    _wire(monkeypatch, counts={"航运港口": 2}, members={}, index={})
    next_day = wp._build_push(_FakeDateTime(2026, 10, 9, 10, 0))
    assert next_day["sector_mismatch_alerts"] == [
        {"sector": "航运港口", "limit_count": 2, "first_seen": "2026-10-09T10:00:00"}
    ]
    assert wp._sector_mismatches["航运港口"] == {
        "first_seen_iso": "2026-10-09T10:00:00", "limit_count": 2, "day": "2026-10-09",
    }
    assert wp._sector_mismatches["光模块"] == history["光模块"]
    assert wp._sector_mismatches["孤板"] == history["孤板"]


def test_sector_mismatch_alerts_tracking(monkeypatch):
    """9/17 审查整改：失配板块会话级跟踪——≥2板进payload告警、1板只进诊断dict；
    同日 first_seen 不洗+涨停数取max防回落缩水；跨日重记（口径同会话跨日复位）。"""
    _reset()
    counts = {"不存在的线": 3, "孤板": 1, "银行": 2}
    index = {"银行": {"code": "BK03", "pct": 0.5, "fund_yi": 2.0}}
    _wire(monkeypatch, counts=counts, members={}, index=index,
          second_times={"银行": "09:41"})
    payload = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 30))
    # 3板失配上告警；1板失配不够阈值（1板可能是个股逻辑），只在诊断dict里
    assert payload["sector_mismatch_alerts"] == [
        {"sector": "不存在的线", "limit_count": 3, "first_seen": "2026-09-16T10:30:00"}
    ]
    assert wp._sector_mismatches["孤板"]["limit_count"] == 1

    # 同日第二轮：涨停回落到2——max 不缩水；first_seen 不洗
    counts2 = {"不存在的线": 2, "孤板": 1, "银行": 2}
    _wire(monkeypatch, counts=counts2, members={}, index=index,
          second_times={"银行": "09:41"})
    second = wp._build_push(_FakeDateTime(2026, 9, 16, 11, 0))
    assert second["sector_mismatch_alerts"][0]["limit_count"] == 3
    assert second["sector_mismatch_alerts"][0]["first_seen"] == "2026-09-16T10:30:00"

    # 跨日重记：昨日记录不冒充今日（day 翻新、first_seen 换当日首轮时刻）
    third = wp._build_push(_FakeDateTime(2026, 9, 17, 10, 0))
    assert third["sector_mismatch_alerts"] == [
        {"sector": "不存在的线", "limit_count": 2, "first_seen": "2026-09-17T10:00:00"}
    ]
    assert wp._sector_mismatches["不存在的线"]["day"] == "2026-09-17"


def test_gone_rows_classify_reasons(monkeypatch):
    """消失尾标：上轮在榜本轮不在 → 判因保留；回榜即撤。"""
    _reset()
    counts = {"白酒": 3}
    index = {"白酒": {"code": "BK0475", "pct": 1.0}}
    members = {
        "BK0475": [
            _member("600001", "留榜票", 4.0, 8e7),
            _member("600010", "涨停票", 4.0, 8e7),
            _member("600011", "炸板票", 4.0, 8e7),
            _member("600012", "跌回票", 4.0, 8e7),
            _member("600013", "资金出票", 4.0, 8e7),
        ],
    }
    monkeypatch.setattr(wm, "record_f62", lambda code, value, day: {})
    monkeypatch.setattr(wp, "PER_SECTOR_CAP", 5)   # 本用例要让 5 只全部上过榜
    _wire(monkeypatch, counts=counts, members=members, index=index)

    first = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 30))
    assert len(first["stocks"]) == 5

    # 第二轮：板块成员只剩留榜票；涨停/炸板票进池；跌回/资金出用行情判定
    members2 = {"BK0475": [_member("600001", "留榜票", 4.5, 9e7)]}
    _wire(monkeypatch, counts=counts, members=members2, index=index)
    monkeypatch.setattr(
        wp, "_limit_sectors",
        lambda: (counts, {"600010"}, {"600011"}, {}, 0),
    )
    monkeypatch.setattr(wm, "_batch_quotes", lambda codes: {
        "600012": {"f12": "600012", "f3": 2.5, "f62": 5e7},    # 跌回 3% 以下
        "600013": {"f12": "600013", "f3": 4.0, "f62": -5e7},   # 主力转出
    })
    second = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 31))
    gone = {g["code"]: g["reason"] for g in second["gone"]}
    assert gone == {
        "600010": "涨停", "600011": "炸板", "600012": "跌回", "600013": "资金出",
    }
    assert [s["code"] for s in second["stocks"]] == ["600001"]

    # 第三轮：跌回票回榜 → 尾标即撤
    members3 = {"BK0475": [_member("600001", "留榜票", 4.5, 9e7),
                           _member("600012", "回榜票", 4.2, 6e7),
                           _member("600013", "回榜票2", 4.2, 6e7)]}
    _wire(monkeypatch, counts=counts, members=members3, index=index)
    monkeypatch.setattr(
        wp, "_limit_sectors", lambda: (counts, {"600010"}, {"600011"}, {}, 0)
    )
    third = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 32))
    gone_codes = {g["code"] for g in third["gone"]}
    assert "600012" not in gone_codes and "600013" not in gone_codes
    assert gone_codes == {"600010", "600011"}


def test_early_gate_payload_not_cached(monkeypatch):
    """9:29 的「早盘」空载荷不进缓存：否则 9:30 整点后最多再白等一条 60s 尾延迟。"""
    _session_env(monkeypatch)
    _reset()
    _wire(monkeypatch, counts={}, members={}, index={})

    class _PreOpen(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 9, 16, 9, 29)

    monkeypatch.setattr(wp, "datetime", _PreOpen)
    wp.get_push_snapshot()
    wp.get_push_snapshot()
    assert wp._push_cache["payload"] is None


def test_sector_threshold_and_top6(monkeypatch):
    _reset()
    counts = {f"板块{i}": (3 if i < 7 else 1) for i in range(9)}  # 7 个≥2 家 + 2 个 1 家
    index = {name: {"code": f"BK{i:04d}", "pct": 1.0} for i, name in enumerate(counts)}
    _wire(monkeypatch, counts=counts, members={}, index=index)
    payload = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 30))
    names = [s["name"] for s in payload["sectors"]]
    assert len(names) == 6                     # 1 家的进不来，≥2 家取前 6
    assert all(counts[n] == 3 for n in names)
    assert payload["reason"] == "板块内暂无 涨幅>3% 且主力净流入 的票"


def test_member_filters(monkeypatch):
    _reset()
    counts = {"白酒": 2}
    index = {"白酒": {"code": "BK0475", "pct": 1.0}}
    members = {
        "BK0475": [
            _member("600001", "合格票", 4.0, 8e7),                 # 入选
            _member("600002", "涨幅不足", 3.0, 8e7),               # >3 严格，等于 3 剔除
            _member("600003", "净流出", 4.0, -1e7),                # 主力净额 ≤0 剔除
            _member("600004", "缩量票", 4.0, 8e7, amount=1.5e8),  # 成交额 <2 亿剔除
            _member("600005", "ST风险", 4.0, 8e7),                 # ST 剔除
            _member("830006", "北交所", 4.0, 8e7),                 # 8 开头剔除
            _member("688001", "科创板", 4.0, 8e7),                 # 688 开头剔除（2026-10-20 拍板）
            _member("600007", "涨停票", 10.0, 8e7),                # 池内剔除
            _member("600008", "炸板票", 5.0, 8e7),                 # 池内剔除
            _member("600009", "净额零", 4.0, 0),                   # ≤0 剔除
        ],
    }
    _wire(monkeypatch, counts=counts, members=members, index=index)
    monkeypatch.setattr(
        wp, "_limit_sectors",
        lambda: (counts, {"600007"}, {"600008"}, {}, 0),
    )
    payload = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 30))
    codes = [row["code"] for row in payload["stocks"]]
    assert codes == ["600001"]
    row = payload["stocks"][0]
    assert row["industry"] == "白酒"       # 前端板块名列读 industry（P0-2）
    assert row["excess"] == 3.0                 # 4.0 − 板块 1.0
    assert row["sector_limit_count"] == 2
    # 净入强度：占额=净额/成交额，占盘=净额/流通市值（大小票可比）
    assert row["net_to_float_pct"] == round(8e7 / 30e8 * 100, 3)
    assert row["commit_ratio"] == 100.0
    assert row["flow_5d_total"] == 1.1e8
    # 2026-11-10 信号精简：超额/委比/连日净流入只留字段，不再亮灯
    assert row["signals"] == []


def test_per_sector_cap_and_total_cap(monkeypatch):
    counts = {f"板块{i}": 2 for i in range(8)}   # 8 个板块×各 5 只合格票
    index = {name: {"code": f"BK{i:04d}", "pct": 1.0} for i, name in enumerate(counts)}
    members = {
        board["code"]: [
            _member(f"600{i:02d}{j:02d}", f"票{i}-{j}", 4.0 + j, (10 - j) * 1e7)
            for j in range(5)
        ]
        for i, board in enumerate(index.values())
    }
    _wire(monkeypatch, counts=counts, members=members, index=index)
    payload = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 30))
    # 8 板块取前 6，每板块 3 只 → 18 只 < 总量 20
    assert len(payload["stocks"]) == 18
    per_sector = {}
    for row in payload["stocks"]:
        per_sector.setdefault(row["sector"], 0)
        per_sector[row["sector"]] += 1
    assert set(per_sector.values()) == {3}
    # 板块内占盘优先（同流通盘下与净额同序）→ j=0,1,2（净额 10/9/8 千万）
    first_sector = payload["sectors"][0]["name"]
    codes = [r["code"] for r in payload["stocks"] if r["sector"] == first_sector]
    assert codes == [c for c in codes if c.endswith(("00", "01", "02"))]


def test_member_rank_by_net_strength_not_absolute(monkeypatch):
    """线内排序=占盘优先（2026-09-17 拍板改序）：大票绝对净额大但占盘小，
    须让位给筹码锁定更深的小票——原绝对额排序天然利好大票。"""
    _reset()
    counts = {"白酒": 2}
    index = {"白酒": {"code": "BK0475", "pct": 1.0}}
    members = {
        "BK0475": [
            _member("600001", "大票", 4.0, 9e7, float_mv=300e8),   # 占盘0.03%
            _member("600002", "小票", 4.0, 5e7, float_mv=30e8),    # 占盘0.167%
            _member("600003", "中票", 4.0, 6e7, float_mv=60e8),    # 占盘0.10%
        ],
    }
    _wire(monkeypatch, counts=counts, members=members, index=index)
    payload = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 30))
    assert [r["code"] for r in payload["stocks"]] == ["600002", "600003", "600001"]


def test_new_tag_baseline(monkeypatch):
    _reset()
    counts = {"白酒": 2}
    index = {"白酒": {"code": "BK0475", "pct": 1.0}}
    _wire(monkeypatch, counts=counts,
          members={"BK0475": [_member("600001", "老票", 4.0, 8e7)]}, index=index)
    first = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 30))
    assert first["stocks"][0]["is_new"] is False   # 首轮无基线，全员不打新标

    _wire(monkeypatch, counts=counts,
          members={"BK0475": [_member("600001", "老票", 4.0, 8e7),
                              _member("600002", "新票", 4.5, 9e7)]}, index=index)
    second = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 31))
    by_code = {r["code"]: r for r in second["stocks"]}
    assert by_code["600002"]["is_new"] is True
    assert by_code["600001"]["is_new"] is False


def test_early_session_gates_before_930(monkeypatch):
    _reset()
    counts = {"白酒": 2}
    index = {"白酒": {"code": "BK0475", "pct": 1.0}}
    _wire(monkeypatch, counts=counts, members={}, index=index)
    payload = wp._build_push(_FakeDateTime(2026, 9, 16, 9, 29))
    assert payload["reason"] == "早盘 9:30 起跑"
    assert payload["stocks"] == []
    # 9:30 整即开跑：竞价一字板直接计入聚集（不再有 9:35 空等）
    ran = wp._build_push(_FakeDateTime(2026, 9, 16, 9, 30))
    assert ran["reason"] != "早盘 9:30 起跑"


def test_non_trading_day_returns_empty(monkeypatch):
    import market_sources

    monkeypatch.setattr(market_sources, "_is_calendar_trading_day", lambda now: False)
    _reset()
    payload = wp.get_push_snapshot()
    assert payload["is_trading_day"] is False
    assert payload["reason"] == "非交易日"
    assert payload["stocks"] == []


def test_after_close_freezes_cache(monkeypatch):
    _session_env(monkeypatch)
    _reset()
    calls = {"n": 0}

    def fake_build(now):
        calls["n"] += 1
        return {"today": "2026-09-16", "generated_at": "x", "is_trading_day": True,
                "in_session": True, "sectors": [], "stocks": [], "reason": "r"}

    monkeypatch.setattr(wp, "_build_push", fake_build)
    class _Late(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 9, 16, 16, 0)
    # 盘中构建一次，再过期；盘后（16:00）即使缓存过期也定格不重扫。
    # at=0.0 在 macOS（monotonic 从进程起计）上仍新鲜——原光此测试测的是
    # 缓存命中而非盘后定格；回拨 TTL+1 制造真过期（2026-10-17 审查修复）
    wp.get_push_snapshot()
    assert calls["n"] == 1
    wp._push_cache["at"] = time.monotonic() - wp.PUSH_SCAN_TTL - 1
    monkeypatch.setattr(wp, "datetime", _Late)
    frozen = wp.get_push_snapshot()
    assert calls["n"] == 1
    assert frozen["generated_at"] == "x"


def test_session_ttl_caches(monkeypatch):
    _session_env(monkeypatch)
    _reset()
    calls = {"n": 0}

    def fake_build(now):
        calls["n"] += 1
        return {"today": now.date().isoformat(), "generated_at": "y", "is_trading_day": True,
                "in_session": True, "sectors": [], "stocks": []}

    monkeypatch.setattr(wp, "_build_push", fake_build)
    wp.get_push_snapshot()
    wp.get_push_snapshot()
    assert calls["n"] == 1        # 60s TTL 内共享
    # 同上：回拨 TTL+1 制造真过期（macOS monotonic 语义）
    wp._push_cache["at"] = time.monotonic() - wp.PUSH_SCAN_TTL - 1
    wp.get_push_snapshot()
    assert calls["n"] == 2


def test_cross_day_cache_rejected_and_frozen_in_session_false(monkeypatch):
    """跨日不吃隔夜缓存（周一 9:00 不得返回周五终态冒充实时）；同日盘后定格
    副本 in_session=False（末次窗口内构建写死的 True 不得顶着「推送60秒一轮」）。"""
    _session_env(monkeypatch)
    _reset()
    calls = {"n": 0}

    def fake_build(now):
        calls["n"] += 1
        return {"today": now.date().isoformat(), "generated_at": "x", "is_trading_day": True,
                "in_session": True, "sectors": [{"name": "板块"}], "stocks": []}

    monkeypatch.setattr(wp, "_build_push", fake_build)

    class _Fri(real_datetime):
        @classmethod
        def now(cls, tz=None): return cls(2026, 9, 11, 14, 59)

    wp.datetime = _Fri
    friday = wp.get_push_snapshot()          # 周五 14:59 窗口内构建并缓存
    assert friday["today"] == "2026-09-11" and friday["in_session"] is True

    class _FriLate(real_datetime):
        @classmethod
        def now(cls, tz=None): return cls(2026, 9, 11, 16, 0)

    wp.datetime = _FriLate
    frozen = wp.get_push_snapshot()          # 同日盘后：定格但状态按当下标注
    assert frozen["today"] == "2026-09-11"
    assert frozen["in_session"] is False     # 副本改写，缓存本体不动
    assert wp._push_cache["payload"]["in_session"] is True
    assert calls["n"] == 1                   # 定格不重扫

    class _MonPreOpen(real_datetime):
        @classmethod
        def now(cls, tz=None): return cls(2026, 9, 14, 9, 0)

    wp._push_cache["at"] = 0.0               # 模拟过了周末（TTL 早已过期）
    wp.datetime = _MonPreOpen
    monday = wp.get_push_snapshot()
    assert monday["today"] == "2026-09-14"   # 重建为周一载荷，不吃周五终态
    assert monday["in_session"] is False
    assert calls["n"] == 2


def test_cross_day_baselines_reset(monkeypatch):
    """会话跨日复位：昨尾盘在榜票不得在今晨首轮全数挂「刚离场」（判因语义错），
    跨日首轮照旧无基线（全员不打「新」标），次轮起恢复打标。"""
    _reset()
    counts = {"白酒": 2}
    index = {"白酒": {"code": "BK0475", "pct": 1.0}}
    _wire(monkeypatch, counts=counts,
          members={"BK0475": [_member("600001", "昨尾盘票", 4.0, 8e7)]}, index=index)
    monkeypatch.setattr(wm, "record_f62", lambda code, value, day: {})
    first = wp._build_push(_FakeDateTime(2026, 9, 16, 15, 0))
    assert [s["code"] for s in first["stocks"]] == ["600001"]

    # 次日 9:31 首轮：昨票不在榜 → 不得判「刚离场」；今晨新面孔是当日首轮
    # （跨日基线已复位）→ 照旧不打「新」标
    _wire(monkeypatch, counts=counts,
          members={"BK0475": [_member("600002", "今晨票", 4.2, 6e7)]}, index=index)
    second = wp._build_push(_FakeDateTime(2026, 9, 17, 9, 31))
    assert second["gone"] == []
    assert [s["code"] for s in second["stocks"]] == ["600002"]
    assert second["stocks"][0]["is_new"] is False

    # 次轮：新进榜的照常打「新」，老面孔不打
    _wire(monkeypatch, counts=counts,
          members={"BK0475": [_member("600002", "今晨票", 4.2, 6e7),
                              _member("600003", "次轮新票", 4.5, 9e7)]}, index=index)
    third = wp._build_push(_FakeDateTime(2026, 9, 17, 9, 32))
    by_code = {r["code"]: r for r in third["stocks"]}
    assert by_code["600003"]["is_new"] is True
    assert by_code["600002"]["is_new"] is False


def test_payload_rows_are_snapshots_not_live_objects(monkeypatch):
    """富化超时弃等后运行中的线程仍在就地写原 row：payload 必须持有拷贝，
    否则序列化与后台线程并发写同一 dict 可 500（东财抽风日恰是弃等常发日）。"""
    _reset()
    captured: list[dict] = []

    def capture_enrich(row, is_trading_day):
        captured.append(row)

    monkeypatch.setattr(wp, "_enrich_candidate", capture_enrich)
    counts = {"白酒": 2}
    index = {"白酒": {"code": "BK0475", "pct": 1.0}}
    _wire(monkeypatch, counts=counts,
          members={"BK0475": [_member("600001", "票", 4.0, 8e7)]}, index=index)
    monkeypatch.setattr(wm, "record_f62", lambda code, value, day: {})
    payload = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 30))
    assert len(payload["stocks"]) == 1 and len(captured) == 1
    assert payload["stocks"][0] is not captured[0]      # 值相等、对象独立
    assert payload["stocks"][0]["code"] == captured[0]["code"]


def test_env_payload_totals_and_gate(monkeypatch):
    """环境条（2026-09-17）：池聚合顺手带出涨停/炸板/最高板/情绪门；
    broken_rate_pct 显式百分数口径（勿与盘中桶快照 0~1 小数混读）。"""
    _reset()
    counts = {"白酒": 3}
    index = {"白酒": {"code": "BK0475", "pct": 1.0}}
    _wire(monkeypatch, counts=counts, members={}, index=index,
          up_codes={"600001", "600002", "600003"}, broken_codes={"600009"}, max_streak=3)
    payload = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 30))
    assert payload["env"] == {
        "up_total": 3, "broken_total": 1, "broken_rate_pct": 25.0,
        "highest_board": 3, "gate_ok": False,   # 池 3<40 且 高度 3<4：门关
    }
    # 情绪门两路任一满足即开（池≥40 / 高度≥4，与盘中情绪面板同口径）
    _wire(monkeypatch, counts=counts, members={}, index=index,
          up_codes={f"c{i}" for i in range(45)}, max_streak=2)
    second = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 31))
    assert second["env"]["up_total"] == 45 and second["env"]["gate_ok"] is True


def test_sector_gone_tracking(monkeypatch):
    """板块断线尾标（2026-09-17）：上轮成线本轮掉出 → 断板/失同频判因；
    回线即撤；跨日会话复位（昨尾盘掉线不构成今晨断线）。"""
    _reset()
    counts = {"白酒": 2, "证券": 1}
    index = {
        "白酒": {"code": "BK01", "pct": 1.0},
        "证券": {"code": "BK02", "pct": 2.0, "fund_yi": 1.0},   # 同频档成线
    }
    index2 = dict(index, 银行={"code": "BK03", "pct": 1.0})
    _wire(monkeypatch, counts=counts, members={}, index=index)
    first = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 30))
    assert first["sectors_gone"] == []          # 首轮无基线

    # 次轮两线齐掉：白酒（2板档）判「断板」；证券（同频档）判「失同频」
    _wire(monkeypatch, counts={"银行": 2}, members={}, index=index2)
    second = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 31))
    gone = {g["name"]: g["reason"] for g in second["sectors_gone"]}
    assert gone == {"白酒": "断板", "证券": "失同频"}
    prev_counts = {g["name"]: g["limit_count"] for g in second["sectors_gone"]}
    assert prev_counts == {"白酒": 2, "证券": 1}

    # 白酒回线即撤尾标；证券仍掉线，尾标保留
    _wire(monkeypatch, counts={"白酒": 2, "银行": 2}, members={}, index=index2)
    third = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 32))
    gone3 = {g["name"] for g in third["sectors_gone"]}
    assert "白酒" not in gone3 and "证券" in gone3

    # 跨日会话复位：昨日断线不作今晨断线尾标
    _wire(monkeypatch, counts={"银行": 2}, members={}, index=index2)
    fourth = wp._build_push(_FakeDateTime(2026, 9, 17, 9, 31))
    assert fourth["sectors_gone"] == []


def test_line_sector_for_alias_bidirectional():
    """主线徽标注解（2026-09-17）：行业名对照认知改名别名双向命中 + 同日守卫
    （跨日不吃昨账；未成线/缓存未就绪返回 None）。"""
    _reset()
    wp._push_cache["payload"] = {
        "today": "2026-09-16",
        "sectors": [
            {"name": "化工制品", "limit_count": 5, "resonance": False},
            {"name": "白酒", "limit_count": 1, "resonance": True},
        ],
    }
    hit = wp.line_sector_for("化学制品", "2026-09-16")      # f100 名 → 认知名
    assert hit and hit["name"] == "化工制品" and hit["limit_count"] == 5
    assert wp.line_sector_for("化工制品", "2026-09-16")["name"] == "化工制品"
    assert wp.line_sector_for("白酒", "2026-09-16")["resonance"] is True
    assert wp.line_sector_for("煤炭", "2026-09-16") is None       # 未成线
    assert wp.line_sector_for("化工制品", "2026-09-17") is None   # 跨日不吃旧账


def test_candidate_since_first_seen_and_reentry(monkeypatch):
    """入榜时刻（2026-09-17 拍板「加」，同日二次拍板改口径）：**当日首次上榜
    为准、不回榜重记**——长驻在榜未毕业是谨慎信号，回榜重记会把这条信息洗掉；
    跨日复位。"""
    _reset()
    counts = {"白酒": 2}
    index = {"白酒": {"code": "BK0475", "pct": 1.0}}

    _wire(monkeypatch, counts=counts,
          members={"BK0475": [_member("600001", "老票", 4.0, 8e7),
                              _member("600002", "首批票", 4.5, 9e7)]}, index=index)
    first = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 30))
    by = {r["code"]: r["since"] for r in first["stocks"]}
    assert by == {"600001": "10:30", "600002": "10:30"}     # 首轮全员记当轮

    # 次轮 600002 离榜、600003 新进：老票时刻不动，新票记次轮
    _wire(monkeypatch, counts=counts,
          members={"BK0475": [_member("600001", "老票", 4.0, 8e7),
                              _member("600003", "次轮票", 4.2, 7e7)]}, index=index)
    second = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 36))
    by2 = {r["code"]: r["since"] for r in second["stocks"]}
    assert by2["600001"] == "10:30" and by2["600003"] == "10:36"

    # 老票离榜一轮（如涨停毕业）→ 回榜：保留当日首见时刻（二次拍板口径）
    _wire(monkeypatch, counts=counts,
          members={"BK0475": [_member("600003", "次轮票", 4.2, 7e7)]}, index=index)
    wp._build_push(_FakeDateTime(2026, 9, 16, 10, 40))
    _wire(monkeypatch, counts=counts,
          members={"BK0475": [_member("600001", "回榜票", 4.0, 8e7),
                              _member("600003", "次轮票", 4.2, 7e7)]}, index=index)
    fourth = wp._build_push(_FakeDateTime(2026, 9, 16, 11, 2))
    by4 = {r["code"]: r["since"] for r in fourth["stocks"]}
    assert by4["600001"] == "10:30" and by4["600003"] == "10:36"

    # 跨日复位：次日首轮记次日时刻（昨日首见不作今日基线）
    _wire(monkeypatch, counts=counts,
          members={"BK0475": [_member("600003", "次轮票", 4.2, 7e7)]}, index=index)
    fifth = wp._build_push(_FakeDateTime(2026, 9, 17, 9, 31))
    assert fifth["stocks"][0]["since"] == "09:31"


def test_relay_verdict_thresholds():
    """接力判词纯函数：阈值与盘中节奏新旧对照条同款；无基线/今日无线=None。"""
    prev = {"白酒", "证券", "半导体"}
    assert wp._relay_verdict({"白酒", "证券"}, prev) == {
        "carry": ["白酒", "证券"], "fresh": [], "rate": 100, "verdict": "接力日",
    }
    assert wp._relay_verdict({"白酒", "光学光电子"}, prev)["verdict"] == "半切换"   # 50%
    assert wp._relay_verdict({"光学光电子", "军工电子"}, prev)["verdict"] == "切换/退潮"  # 0%
    assert wp._relay_verdict({"白酒"}, None) is None          # 昨日池拉不到不硬编
    assert wp._relay_verdict(set(), prev) is None             # 今日还没成线


def test_relay_payload_uses_prev_pool_and_exit_stats(monkeypatch):
    """接力判词接线（今日成线 vs 昨日涨停行业）+ 毕业率（涨停=毕业，只计首次
    判因；回榜再离场不重复计）。"""
    _reset()
    counts = {"白酒": 2}
    index = {"白酒": {"code": "BK0475", "pct": 1.0}}
    _wire(monkeypatch, counts=counts,
          members={"BK0475": [_member("600001", "留榜票", 4.0, 8e7),
                              _member("600010", "毕业票", 4.0, 8e7)]}, index=index)
    # _wire 默认把昨日池打桩为 None（隔离 IO），本用例显式覆盖须在 _wire 之后
    monkeypatch.setattr(wp, "_prev_limit_boards", lambda today: (
        "2026-09-15", {"白酒", "半导体"},
    ))
    first = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 30))
    assert first["relay"] == {
        "prev_date": "2026-09-15", "carry": ["白酒"], "fresh": [],
        "rate": 100, "verdict": "接力日",
    }
    assert first["exit_stats"] is None                     # 尚无离场

    # 次轮毕业票涨停离场 → 毕业 1/1；接力判词照常
    members2 = {"BK0475": [_member("600001", "留榜票", 4.5, 9e7)]}
    _wire(monkeypatch, counts=counts, members=members2, index=index)
    monkeypatch.setattr(wp, "_limit_sectors",
                        lambda: (counts, {"600010"}, set(), {}, 0))
    second = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 31))
    assert second["exit_stats"] == {"graduated": 1, "exited": 1, "rate_pct": 100}

    # 毕业票回榜再离场：不重复计数（毕业仍 1/1，exited 仍 1）
    _wire(monkeypatch, counts=counts,
          members={"BK0475": [_member("600001", "留榜票", 4.5, 9e7),
                              _member("600010", "回榜票", 4.2, 6e7)]}, index=index)
    wp._build_push(_FakeDateTime(2026, 9, 16, 10, 32))
    _wire(monkeypatch, counts=counts, members=members2, index=index)
    monkeypatch.setattr(wp, "_limit_sectors",
                        lambda: (counts, {"600010"}, set(), {}, 0))
    fourth = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 33))
    assert fourth["exit_stats"] == {"graduated": 1, "exited": 1, "rate_pct": 100}


def test_ledger_record_upserts_first_seen_sticky(monkeypatch, tmp_path):
    """上榜台账：首写 first_seen 不动、last_seen 滚动、board_code 空不覆盖。"""
    import sqlite3

    import db as db_mod

    db_file = tmp_path / "watch-push.db"

    def fake_get_conn():
        conn = sqlite3.connect(db_file)
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr(db_mod, "get_conn", fake_get_conn)

    wp._ledger_record("2026-09-17", [
        {"code": "600001", "name": "票A", "sector": "白酒", "board_code": "BK01", "hhmm": "09:35"},
        {"code": "600002", "name": "票B", "sector": "白酒", "board_code": "", "hhmm": "09:35"},
    ])
    # 次轮：票A 更晚时刻+换名；票B 补板块码
    wp._ledger_record("2026-09-17", [
        {"code": "600001", "name": "票A改", "sector": "白酒", "board_code": "", "hhmm": "14:30"},
        {"code": "600002", "name": "票B", "sector": "白酒", "board_code": "BK02", "hhmm": "14:30"},
    ])
    conn = fake_get_conn()
    rows = {dict(r)["code"]: dict(r) for r in conn.execute(
        "SELECT * FROM watch_push_ledger WHERE date='2026-09-17'"
    ).fetchall()}
    conn.close()
    assert rows["600001"]["first_seen"] == "09:35"      # 首见不洗
    assert rows["600001"]["last_seen"] == "14:30"
    assert rows["600001"]["name"] == "票A改"
    assert rows["600001"]["board_code"] == "BK01"       # 空值不覆盖已有码
    assert rows["600002"]["board_code"] == "BK02"       # 缺码时补


def test_night_rebuild_hydrates_since_from_ledger(monkeypatch, tmp_path):
    """盘后/午间重启触发的重建：入榜时刻从当日台账水化，不得把全员 since
    重打为重建时刻（2026-09-17 23:28 满屏「刚入榜」实锤）；台账缺行的新票
    记当下时刻兜底。"""
    import sqlite3

    import db as db_mod

    real_hydrate = wp._hydrate_first_seen
    db_file = tmp_path / "watch-push-hydrate.db"

    def fake_get_conn():
        conn = sqlite3.connect(db_file)
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr(db_mod, "get_conn", fake_get_conn)

    # 白天两票曾上榜（台账已有当日行）——_reset 清会话态模拟重启
    wp._ledger_record("2026-09-16", [
        {"code": "600001", "name": "白天票", "sector": "白酒", "board_code": "BK0475", "hhmm": "10:30"},
        {"code": "600002", "name": "白天离场票", "sector": "白酒", "board_code": "BK0475", "hhmm": "10:42"},
    ])
    _reset()
    counts = {"白酒": 2}
    index = {"白酒": {"code": "BK0475", "pct": 1.0}}
    _wire(monkeypatch, counts=counts,
          members={"BK0475": [_member("600001", "白天票", 4.0, 8e7),
                              _member("600004", "台账没有的票", 4.4, 6e7)]}, index=index)
    monkeypatch.setattr(wp, "_hydrate_first_seen", real_hydrate)  # 本用例走真水化
    night = wp._build_push(_FakeDateTime(2026, 9, 16, 23, 28))
    by = {r["code"]: r["since"] for r in night["stocks"]}
    assert by["600001"] == "10:30"    # 水化：白天首见不被 23:28 重打
    assert by["600004"] == "23:28"    # 台账缺行：记当下兜底


def test_ledger_last_seen_never_shrinks(monkeypatch, tmp_path):
    """last_seen 单调（MAX）：水化后的夜间重建拿白天首见时刻（早于库内终态）
    回写，不得把 last_seen 洗早。"""
    import sqlite3

    import db as db_mod

    db_file = tmp_path / "watch-push-lastseen.db"

    def fake_get_conn():
        conn = sqlite3.connect(db_file)
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr(db_mod, "get_conn", fake_get_conn)

    row = {"code": "600001", "name": "票A", "sector": "白酒", "board_code": "BK01"}
    wp._ledger_record("2026-09-17", [{**row, "hhmm": "10:30"}])
    wp._ledger_record("2026-09-17", [{**row, "hhmm": "14:55"}])   # 白天末轮
    wp._ledger_record("2026-09-17", [{**row, "hhmm": "10:30"}])   # 夜间重建回写首见
    conn = fake_get_conn()
    r = dict(conn.execute(
        "SELECT * FROM watch_push_ledger WHERE date='2026-09-17' AND code='600001'"
    ).fetchone())
    conn.close()
    assert r["first_seen"] == "10:30"
    assert r["last_seen"] == "14:55"   # 不被更早的回写洗掉


def test_hydrate_failure_falls_back_to_now(monkeypatch):
    """台账读失败（表未建/DB 异常）：静默降级不挡推送，入榜时刻记当下。"""
    import db as db_mod

    def boom():
        raise RuntimeError("db down")

    real_hydrate = wp._hydrate_first_seen
    monkeypatch.setattr(db_mod, "get_conn", boom)
    _reset()
    counts = {"白酒": 2}
    index = {"白酒": {"code": "BK0475", "pct": 1.0}}
    _wire(monkeypatch, counts=counts,
          members={"BK0475": [_member("600001", "票", 4.0, 8e7)]}, index=index)
    monkeypatch.setattr(wp, "_hydrate_first_seen", real_hydrate)
    payload = wp._build_push(_FakeDateTime(2026, 9, 16, 23, 40))
    assert payload["stocks"][0]["since"] == "23:40"


def test_classify_t1_buckets():
    """T+1 跟随度分档：涨停/大跌优先，跟随看同向+超额，缺对照单独档。"""
    assert wp.classify_t1(10.0, 1.0) == "涨停毕业"
    assert wp.classify_t1(3.5, 1.0) == "强跟随"        # 板块涨1% 票3.5%：超额+2.5
    assert wp.classify_t1(1.0, 1.0) == "跟随"           # 同幅
    assert wp.classify_t1(0.5, 1.0) == "跑输"           # 板块涨票掉队
    assert wp.classify_t1(-1.0, -2.5) == "抗跌跟随"     # 板块跌票更抗跌
    assert wp.classify_t1(-3.5, 1.0) == "大跌"
    assert wp.classify_t1(2.0, None) == "无对照"
    assert wp.classify_t1(None, 1.0) == "无数据"


def test_ledger_production_shape_rolls_last_seen(monkeypatch, tmp_path):
    """生产真实调用形态（2026-09-18 P2-6）：每轮 first=since 首见时刻恒定、
    last=本轮时刻分开传——last_seen 必须随轮滚动，不得全天钉死在首见
    （此前同值写两列，MAX 单调永不起作用，T+1 复盘的「尾盘仍在榜」口径全错）。"""
    import sqlite3

    import db as db_mod

    db_file = tmp_path / "watch-push-roll.db"

    def fake_get_conn():
        conn = sqlite3.connect(db_file)
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr(db_mod, "get_conn", fake_get_conn)

    row = {"code": "600001", "name": "票A", "sector": "白酒", "board_code": "BK01"}
    for now_hhmm in ("10:30", "11:10", "13:45", "14:55"):
        wp._ledger_record("2026-09-17", [
            {**row, "hhmm": "10:30", "last_hhmm": now_hhmm},
        ])
    conn = fake_get_conn()
    r = dict(conn.execute(
        "SELECT * FROM watch_push_ledger WHERE date='2026-09-17' AND code='600001'"
    ).fetchone())
    conn.close()
    assert r["first_seen"] == "10:30"   # 首见不动
    assert r["last_seen"] == "14:55"    # 滚动到末轮


def test_ledger_not_written_outside_refresh_window(monkeypatch, tmp_path):
    """盘后/夜间重建不落台账（P2-6）：_build_push 在竞价窗外不写库。"""
    import sqlite3

    import db as db_mod

    db_file = tmp_path / "watch-push-window.db"

    def fake_get_conn():
        conn = sqlite3.connect(db_file)
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr(db_mod, "get_conn", fake_get_conn)

    written = []
    real_record = wp._ledger_record

    def spy_record(today_iso, rows):
        written.append((today_iso, [r["code"] for r in rows]))
        return real_record(today_iso, rows)

    counts = {"白酒": 2}
    index = {"白酒": {"code": "BK0475", "pct": 1.0}}
    _wire(monkeypatch, counts=counts,
          members={"BK0475": [_member("600001", "票A", 4.0, 8e7),
                              _member("600002", "票B", 4.4, 6e7)]}, index=index)
    monkeypatch.setattr(wp, "_ledger_record", spy_record)  # 装在 _wire 之后（它默认盖 no-op）
    night = wp._build_push(_FakeDateTime(2026, 9, 17, 23, 40))
    assert night["stocks"], "夜间重建应有推送行"
    assert written == []               # 竞价窗外不落台账

    day = wp._build_push(_FakeDateTime(2026, 9, 17, 10, 30))
    assert day["stocks"]
    assert written and written[-1][1]                  # 盘中照常落账


def test_dropped_out_of_top6_keeps_line_alive(monkeypatch):
    """2026-09-18 二轮 P2-1：板块家数仍达标、只是涨停家数排名跌出前 6——
    继续尾部跟线，不判「断板」、该线票不假「离圈」不进毕业率分母
    （此前判因只看上一轮家数不看本轮）。"""
    _reset()
    counts1 = {"A": 4, "X": 3, "B": 2}
    index1 = {
        "A": {"code": "BKA", "pct": 2.0, "fund_yi": 1.0},
        "X": {"code": "BKX", "pct": 1.8, "fund_yi": 1.0},
        "B": {"code": "BKB", "pct": 1.5, "fund_yi": 1.0},
    }
    members1 = {"BKX": [_member("600001", "甲股", 5.0, 8e7)]}
    _wire(monkeypatch, counts=counts1, members=members1, index=index1,
          second_times={"A": "09:41", "X": "09:45", "B": "09:50"})
    first = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 30))
    assert any(s["name"] == "X" for s in first["sectors"])
    assert any(row["code"] == "600001" for row in first["stocks"])

    # 第二轮：七个板块达标，X 家数仍 2 但排名跌到第 7（top6 之外）
    counts2 = {"A": 5, "B": 3, "C": 3, "D": 3, "E": 3, "F": 3, "X": 2}
    index2 = dict(index1, **{k: {"code": f"BK{k}", "pct": 1.0, "fund_yi": 1.0} for k in "CDEF"})
    _wire(monkeypatch, counts=counts2, members=members1, index=index2,
          second_times={"A": "09:41", "B": "09:50", "X": "09:45"})
    second = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 36))
    assert "X" in [s["name"] for s in second["sectors"]]                  # 尾部补位跟线
    assert not any(g["name"] == "X" for g in second["sectors_gone"])      # 不判断板
    assert any(row["code"] == "600001" for row in second["stocks"])       # 票不假离圈
    assert "600001" not in wp._exit_stats["exited"]                       # 不进毕业率分母


def test_member_fetch_failure_keeps_line_not_exited(monkeypatch):
    """2026-09-18 二轮 P2-2：板块成分请求失败 → 该线票本轮「数据中断」，
    不判离圈、exited 不可逆计数不被单板块数据抖动污染；恢复后照常回榜。"""
    _reset()
    counts = {"X": 2}
    index = {"X": {"code": "BKX", "pct": 1.8, "fund_yi": 1.0}}
    members1 = {"BKX": [_member("600001", "甲股", 5.0, 8e7)]}
    _wire(monkeypatch, counts=counts, members=members1, index=index,
          second_times={"X": "09:45"})
    first = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 30))
    assert any(row["code"] == "600001" for row in first["stocks"])

    def boom(board_code):
        raise RuntimeError("east money down")

    monkeypatch.setattr(wp, "_board_top_gainers", boom)
    second = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 36))
    assert any(s["name"] == "X" for s in second["sectors"])               # 板块仍成线
    assert not any(g.get("name") == "甲股" for g in second["gone"])       # 不判离圈
    assert "600001" not in wp._exit_stats["exited"]

    _wire(monkeypatch, counts=counts, members=members1, index=index,
          second_times={"X": "09:45"})
    third = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 42))
    assert any(row["code"] == "600001" for row in third["stocks"])        # 恢复回榜


def test_board_index_failure_returns_reason_without_polluting_baseline(monkeypatch):
    """板块索引失败：push 返回降级 payload，不把在榜票误判离场。"""
    _reset()
    _wire(monkeypatch, counts={"X": 2}, members={}, index={"X": {"code": "BKX", "pct": 2.0}})
    first = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 30))
    assert any(s["name"] == "X" for s in first["sectors"])

    def boom():
        raise RuntimeError("board index down")

    monkeypatch.setattr(wm, "board_index", boom)
    degraded = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 36))
    assert degraded["reason"] == "板块索引暂不可用"
    assert degraded["sectors"] == []
    assert degraded["stocks"] == []
    assert not degraded.get("gone")
    assert "600001" not in wp._exit_stats["exited"]


# ---------------- 时段分层标签（2026-10-09 复盘：推送时段×涨停率×次日收益） ----------------

def test_tier_of_first_seen():
    """时段分档纯函数：T1 首批 / T2 冲高陷阱 / T3 迟滞 / T4 午后窗 / T5 尾盘。
    边界：9:59→T1、10:00→T2、10:29→T2、10:30→T3、13:29→T4、13:30→T5；
    12:30 午间软扫描行（9/17 台账实存）落 T3 迟滞段——迟推语义一致，不特判。"""
    assert wp.tier_of_first_seen("09:30") == "T1"
    assert wp.tier_of_first_seen("09:59") == "T1"
    assert wp.tier_of_first_seen("10:00") == "T2"
    assert wp.tier_of_first_seen("10:29") == "T2"
    assert wp.tier_of_first_seen("10:30") == "T3"
    assert wp.tier_of_first_seen("11:29") == "T3"
    assert wp.tier_of_first_seen("12:30") == "T3"
    assert wp.tier_of_first_seen("13:00") == "T4"
    assert wp.tier_of_first_seen("13:29") == "T4"
    assert wp.tier_of_first_seen("13:30") == "T5"
    assert wp.tier_of_first_seen("14:55") == "T5"


def test_push_rows_carry_tier(monkeypatch):
    """推送行带 tier/tier_label：与 since（当日首见）同源——票的时段档跟着
    首见时刻走，不随当前轮时刻漂移。"""
    _reset()
    counts = {"白酒": 2}
    index = {"白酒": {"code": "BK0475", "pct": 1.0}}
    # 首轮 10:05 上榜（T2），次轮 11:00 仍在榜：档位必须保持 T2
    _wire(monkeypatch, counts=counts,
          members={"BK0475": [_member("600001", "陷阱票", 4.0, 8e7)]}, index=index)
    first = wp._build_push(_FakeDateTime(2026, 9, 16, 10, 5))
    assert first["stocks"][0]["tier"] == "T2"
    assert first["stocks"][0]["tier_label"] == "10:00-10:29冲高"
    second = wp._build_push(_FakeDateTime(2026, 9, 16, 11, 0))
    assert second["stocks"][0]["since"] == "10:05"
    assert second["stocks"][0]["tier"] == "T2"     # 档随首见不漂移


def test_backfill_next_day_returns(monkeypatch, tmp_path):
    """台账次日回填：limit_up/ret_next/excess_next 三列，全A基准剥离市场日效应；
    已回填行不重算（次日日线后补时补算）；缺日线的行留空待下轮。"""
    import sqlite3

    import db as db_mod

    db_file = tmp_path / "push-backfill.db"

    def fake_get_conn():
        conn = sqlite3.connect(db_file)
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr(db_mod, "get_conn", fake_get_conn)
    wp._ledger_record("2026-09-17", [
        {"code": "600001", "name": "票A", "sector": "白酒", "board_code": "BK01", "hhmm": "09:40"},
        {"code": "600002", "name": "票B", "sector": "白酒", "board_code": "BK01", "hhmm": "10:10"},
    ])
    wp._ledger_record("2026-09-18", [
        {"code": "600003", "name": "票C", "sector": "电池", "board_code": "BK02", "hhmm": "09:45"},
    ])

    # 打桩日线档案：600001 次日 +5%（涨停基准线 1%），600002 次日 -1%，
    # 600003 次日缺档（待补）
    archive = {
        ("20260917", "600001.SH"): (10.0, 1.0),
        ("20260918", "600001.SH"): (10.5, 1.0),
        ("20260917", "600002.SH"): (20.0, 1.0),
        ("20260918", "600002.SH"): (19.8, 1.0),
    }

    # 预置真实表结构 + 假数据（最接近生产路径）：日线档案 + tushare 涨停档
    conn = fake_get_conn()
    conn.execute("""CREATE TABLE IF NOT EXISTS stock_daily_archive (
        trade_date TEXT, ts_code TEXT, high REAL, low REAL, close REAL, adj_factor REAL)""")
    for (d, c), (close, adj) in archive.items():
        conn.execute("INSERT INTO stock_daily_archive VALUES (?,?,NULL,NULL,?,?)", (d, c, close, adj))
    conn.execute("""CREATE TABLE IF NOT EXISTS market_limit_tushare (
        trade_date TEXT, ts_code TEXT, name TEXT, industry TEXT, close REAL, pct_chg REAL,
        amount_yi REAL, turnover_rate REAL, circ_mv_yi REAL, streak INTEGER DEFAULT 1,
        updated_at TEXT, PRIMARY KEY (trade_date, ts_code))""")
    conn.execute("INSERT INTO market_limit_tushare VALUES ('20260917','600001.SH','票A','白酒',10.0,10.0,5.0,1.0,30.0,1,'x')")
    # 全A基准：两日各 2 只票算均值（17日 close 10/20 → 18日 10.5/19.8 → 均值 (5% + -1%)/2 = 2%）
    conn.commit()
    conn.close()

    summary = wp.backfill_next_day_returns()
    assert summary["filled"] == 2          # 600001/600002 回填，600003 缺次日档
    conn = fake_get_conn()
    rows = {r["code"]: dict(r) for r in conn.execute(
        "SELECT * FROM watch_push_ledger WHERE date='2026-09-17'"
    ).fetchall()}
    conn.close()
    assert rows["600001"]["limit_up"] == 1
    assert abs(rows["600001"]["ret_next"] - 5.0) < 0.01
    assert abs(rows["600001"]["excess_next"] - 3.0) < 0.01    # 5% - 基准2%
    assert rows["600002"]["limit_up"] == 0
    assert abs(rows["600002"]["ret_next"] - (-1.0)) < 0.01
    assert abs(rows["600002"]["excess_next"] - (-3.0)) < 0.01
    # 600003（9/18 推、缺次日档）不动，待下次补
    conn = fake_get_conn()
    row3 = conn.execute(
        "SELECT * FROM watch_push_ledger WHERE date='2026-09-18' AND code='600003'"
    ).fetchone()
    conn.close()
    assert row3["ret_next"] is None


# ---------------- 时段档 T+1 动态统计（2026-10-13 联审 A 案） ----------------

def _tier_ledger_conn(db_path: str):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE watch_push_ledger (
            date TEXT NOT NULL, code TEXT NOT NULL, name TEXT DEFAULT '',
            sector TEXT DEFAULT '', board_code TEXT DEFAULT '',
            first_seen TEXT DEFAULT '', last_seen TEXT DEFAULT '',
            limit_up INTEGER, ret_next REAL, excess_next REAL,
            PRIMARY KEY (date, code))"""
    )
    return conn


def test_tier_stats_aggregates_by_tier_with_pending_and_ranges(monkeypatch, tmp_path):
    """分档归属（含缺 first_seen 归 T1）/均值/胜率/涨停率/pending/日期范围。"""
    import db as db_mod

    db_path = str(tmp_path / "reviews.db")
    seed = _tier_ledger_conn(db_path)
    seed.executemany(
        "INSERT INTO watch_push_ledger (date, code, first_seen, limit_up, ret_next, excess_next) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        [
            # T1：回填一只（正超额+涨停）+ 一只 pending
            ("2026-10-08", "600001", "09:15", 1, 3.0, 1.0),
            ("2026-10-08", "600002", "09:30", None, None, None),
            # T2：跨两日三只回填——胜率/涨停率分母=3；600005 缺 excess 不进均值
            ("2026-10-08", "600003", "10:10", 0, 0.5, 0.5),
            ("2026-10-09", "600004", "10:20", 1, -0.5, -0.5),
            ("2026-10-09", "600005", "10:25", 0, 1.0, None),
            # T5：一只回填负收益
            ("2026-10-09", "600006", "14:00", 0, -1.0, -1.0),
            # 缺 first_seen：归 T1（与 tier_of_first_seen 口径对齐），且 pending
            ("2026-10-09", "600007", "", None, None, None),
        ],
    )
    seed.commit()
    seed.close()

    def fresh():
        c = sqlite3.connect(db_path)
        c.row_factory = sqlite3.Row
        return c

    monkeypatch.setattr(db_mod, "get_conn", fresh)
    out = wp.tier_stats()
    t = out["tiers"]
    # T1：n=1，pending=2（600002 未回填 + 600007 缺时刻归 T1 未回填）
    assert t["T1"]["n"] == 1 and t["T1"]["pending"] == 2
    assert t["T1"]["avg_excess_pp"] == 1.0
    assert t["T1"]["win_rate_pct"] == 100.0
    assert t["T1"]["limit_up_rate_pct"] == 100.0
    assert t["T1"]["days"] == 1 and t["T1"]["first_date"] == "2026-10-08"
    # T2：胜率 2/3、涨停率 1/3、均值 (0.5-0.5)/2=0（缺 excess 行不计均值）
    assert t["T2"]["n"] == 3 and t["T2"]["pending"] == 0
    assert t["T2"]["avg_excess_pp"] == 0.0
    assert t["T2"]["win_rate_pct"] == 66.7
    assert t["T2"]["limit_up_rate_pct"] == 33.3
    assert t["T2"]["days"] == 2 and t["T2"]["last_date"] == "2026-10-09"
    # T5
    assert t["T5"]["n"] == 1 and t["T5"]["win_rate_pct"] == 0.0
    # 空档
    for tier in ("T3", "T4"):
        assert t[tier]["n"] == 0 and t[tier]["avg_excess_pp"] is None
        assert t[tier]["win_rate_pct"] is None
    # 口径说明在场
    assert "非实际操作收益" in out["note"]


def test_tier_stats_empty_ledger_returns_zeroed_tiers(monkeypatch, tmp_path):
    """空台账：五档全零、比率 None、不炸。"""
    import db as db_mod

    db_path = str(tmp_path / "reviews.db")
    seed = _tier_ledger_conn(db_path)
    seed.commit()
    seed.close()

    def fresh():
        c = sqlite3.connect(db_path)
        c.row_factory = sqlite3.Row
        return c

    monkeypatch.setattr(db_mod, "get_conn", fresh)
    out = wp.tier_stats()
    assert set(out["tiers"]) == {"T1", "T2", "T3", "T4", "T5"}
    for tier, stat in out["tiers"].items():
        assert stat["n"] == 0 and stat["pending"] == 0
        assert stat["avg_excess_pp"] is None and stat["win_rate_pct"] is None
        assert stat["days"] == 0 and stat["first_date"] is None


class TestThsIndustryThirdFallback:
    """2026-10-19 第三兜底（用户点菜：哪个用哪个+板块名不统一治理）：
    东财成分挂 → BK 存档+腾讯兜底 → thsdk 同花顺行业成分兜底（三层名字匹配）。

    实锤案例：断供日「地面兵装」在 concept_board_map（概念 BK 为主）无映射
    → 兜底映射无BK 1999 次历史账 → thsdk 专用别名 地面兵装→军工装备(URFI881166)
    → block_constituents 30 成分 + 腾讯行情实测全通。"""

    IDX = {"军工装备": "URFI881166", "汽车零部件": "URFI881045", "房地产开发Ⅰ": "URFI881101"}

    def test_match_exact(self):
        import watchlist_push as wp
        assert wp._match_ths_industry("军工装备", self.IDX) == "URFI881166"

    def test_match_dedicated_alias_ground_force(self):
        """地面兵装（东财认知名）→ 军工装备（同花顺）专用别名——实锤首例。"""
        import watchlist_push as wp
        assert wp._match_ths_industry("地面兵装", self.IDX) == "URFI881166"

    def test_match_suffix_stripped(self):
        """剥Ⅱ/Ⅲ后缀：房地产开发Ⅱ → 归一后唯一命中。"""
        import watchlist_push as wp
        assert wp._match_ths_industry("房地产开发Ⅱ", self.IDX) == "URFI881101"

    def test_match_miss_raises_sentinel_not_hardwire(self):
        """miss 必须抛哨兵异常而非硬配最近义——宁缺勿错（PCB 先例纪律）。"""
        import watchlist_push as wp
        with pytest.raises(wp._ThsIndustryMiss):
            wp._match_ths_industry("量子通讯", self.IDX)

    def test_match_ambiguous_substring_misses(self):
        """子串多命中不算命中（汽车 vs 汽车零部件类歧义宁 miss）。"""
        import watchlist_push as wp
        idx = {"汽车零部件": "A", "汽车服务": "B"}
        with pytest.raises(wp._ThsIndustryMiss):
            wp._match_ths_industry("汽车", idx)

    def test_fallback_routes_to_ths_when_no_bk(self, monkeypatch):
        """BK 映射失败 → 路由 thsdk 层（warning 链可观测），不再直接 raise 无BK。"""
        import watchlist_push as wp

        routed = []

        def fake_ths(sector_name):
            routed.append(sector_name)
            return [{"f12": "600519", "f14": "贵州茅台", "f2": 1500.0, "f3": 1.0}]

        monkeypatch.setattr(wp, "_board_top_gainers_thsdk", fake_ths)
        monkeypatch.setattr(
            "concept_overlay.get_concept_board_code", lambda *a, **k: ""
        )
        import sqlite3 as _sq
        monkeypatch.setattr(wp.wm, "get_conn", lambda: _sq.connect(":memory:"))

        out = wp._board_top_gainers_fallback("地面兵装")
        assert routed == ["地面兵装"]
        assert out[0]["f12"] == "600519"

    def test_fallback_ths_miss_still_raises_for_line_interrupt(self, monkeypatch):
        """thsdk 层也 miss → 维持线级中断语义（数据中断不判离圈的既有契约）。"""
        import watchlist_push as wp
        import sqlite3 as _sq

        def always_miss(sector_name):
            raise wp._ThsIndustryMiss("三层未命中")

        monkeypatch.setattr(wp, "_board_top_gainers_thsdk", always_miss)
        monkeypatch.setattr(
            "concept_overlay.get_concept_board_code", lambda *a, **k: ""
        )
        monkeypatch.setattr(wp.wm, "get_conn", lambda: _sq.connect(":memory:"))

        with pytest.raises(RuntimeError, match="兜底映射无BK"):
            wp._board_top_gainers_fallback("量子通讯")
