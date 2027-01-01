# -*- coding: utf-8 -*-
"""盘中自选监控：信号纯函数 + 东财字段映射（2026-09-16 收盘后逐字段探针实测）
+ 盘口/资金流解析 + 快照组装/缓存 + 自选表 CRUD。

字段锁的背景：内外盘/五档/涨跌停价的字段 id 文档混乱（f481/f482 实测无效），
这里用当晚真实响应做夹具，接口悄悄改字段时测试先红。
"""
import sqlite3

import pytest

import pytest
import sys
import threading
import time
from datetime import datetime as real_datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import watchlist_monitor as wm


# 茅台 2026-09-16 收盘后 stock/get 实测响应（五档为收盘残档形态）
ORDER_BOOK_FIXTURE = {
    "f11": 1257.79, "f12": 1, "f13": 1257.8, "f14": 3, "f15": 1257.88, "f16": 6,
    "f17": 1257.99, "f18": 4, "f19": 1258.0, "f20": 17,
    "f31": 1258.23, "f32": 1, "f33": 1258.18, "f34": 1, "f35": 1258.08, "f36": 1,
    "f37": 1258.04, "f38": 4, "f39": 1258.02, "f40": 2,
    "f43": 1258.0, "f47": 26235, "f49": 12117, "f51": 1400.03, "f52": 1145.48,
    "f71": 1260.87, "f161": 14119,
}

FFLOW_KLINES_FIXTURE = [
    "2026-09-14,-104084690.0,-124979.0,104209680.0,-17231232.0,-86853458.0,-4.92,-0.01,4.92,-0.81,-4.10,1277.96,0.22,0.00,0.00",
    "2026-09-15,-62055328.0,-25459.0,62080784.0,-91890944.0,29835616.0,-3.53,-0.00,3.53,-5.23,1.70,1272.75,-0.41,0.00,0.00",
    "2026-09-16,-116319232.0,-188694.0,116507936.0,17404288.0,-133723520.0,-3.52,-0.01,3.52,0.53,-4.04,1258.00,-1.16,0.00,0.00",
]


def _wire_db(monkeypatch, tmp_path):
    db = tmp_path / "watch.db"

    def fake_get_conn():
        conn = sqlite3.connect(db)
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr(wm, "get_conn", fake_get_conn)


def _reset_snapshot_cache():
    wm._snapshot_cache["at"] = 0.0
    wm._snapshot_cache["payload"] = None


class _FakeDateTime(real_datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 9, 16, 14, 30)


# ---------------------------------------------------------------- 字段映射与解析


def test_secid_market_prefix():
    assert wm._secid("600519") == "1.600519"
    assert wm._secid("688981") == "1.688981"
    assert wm._secid("000001") == "0.000001"
    assert wm._secid("300750") == "0.300750"
    assert wm._secid("920001") == "0.920001"   # 北交所新代码段不吃 9→沪 的误判
    assert wm._secid("900901") == "1.900901"   # 沪 B


def test_strip_industry_suffix():
    assert wm.strip_industry_suffix("白酒Ⅱ") == "白酒"
    assert wm.strip_industry_suffix("化学制品Ⅲ") == "化学制品"
    assert wm.strip_industry_suffix("乘用车") == "乘用车"
    assert wm.strip_industry_suffix("") == ""


def test_fetch_order_book_parses_probe_payload(monkeypatch):
    captured = {}

    def fake_first_ok(urls, *, params=None, **kwargs):
        captured["params"] = params
        return {"data": dict(ORDER_BOOK_FIXTURE)}

    monkeypatch.setattr(wm.emhttp, "get_json_first_ok", fake_first_ok)
    book = wm.fetch_order_book("600519")

    # 五档总量：买 17+4+6+3+1=31 手，卖 2+4+1+1+1=9 手（手）
    assert book["bid_vol"] == 31
    assert book["ask_vol"] == 9
    assert wm.compute_commit_ratio(book["bid_vol"], book["ask_vol"]) == 55.0
    # 内外盘实测字段：外盘 f49 / 内盘 f161（相加≈总手 26235 的铁证）
    assert book["outer"] == 12117
    assert book["inner"] == 14119
    assert book["limit_up"] == 1400.03
    assert book["limit_down"] == 1145.48
    assert book["avg_price"] == 1260.87
    # 封单 = 买一价 × 买一量(手) × 100
    assert book["seal_amount"] == 1258.0 * 17 * 100
    # 字段锁：内外盘/五档字段集一旦被改，这里先红
    assert "f161" in captured["params"]["fields"]
    assert "f49" in captured["params"]["fields"]


def test_fetch_order_book_suspended_fields(monkeypatch):
    fixture = {k: "-" for k in ORDER_BOOK_FIXTURE}
    monkeypatch.setattr(
        wm.emhttp, "get_json_first_ok", lambda urls, **kwargs: {"data": fixture}
    )
    book = wm.fetch_order_book("600519")
    assert book["bid_vol"] == 0
    assert book["ask_vol"] == 0
    assert book["limit_up"] is None
    assert book["avg_price"] is None
    assert book["seal_amount"] is None


def test_fetch_flow_rows_parses_klines(monkeypatch):
    monkeypatch.setattr(
        wm.emhttp,
        "get_json",
        lambda url, **kwargs: {"data": {"klines": list(FFLOW_KLINES_FIXTURE)}},
    )
    rows = wm._fetch_flow_rows_eastmoney("600519")
    # 第二列 = 主力净额（元），今日行与实时 f62 同源
    assert rows == [
        {"date": "2026-09-14", "main_net": -104084690.0},
        {"date": "2026-09-15", "main_net": -62055328.0},
        {"date": "2026-09-16", "main_net": -116319232.0},
    ]


def test_fetch_flow_falls_back_to_tushare_when_eastmoney_down(monkeypatch):
    def eastmoney_boom(code):
        raise ConnectionError("push2his 掐连接")

    monkeypatch.setattr(wm, "_fetch_flow_rows_eastmoney", eastmoney_boom)

    import tushare_client as tc

    monkeypatch.setattr(
        tc, "get_moneyflow",
        lambda symbol, days=8, date_iso=None: [
            # 成分口径：大单净 + 特大单净（万元）；net_mf_amount 是全单口径不用
            {"date": "2026-09-15", "buy_lg_amount": 1000.0, "sell_lg_amount": 1500.0,
             "buy_elg_amount": 2000.0, "sell_elg_amount": 3000.0},
            {"date": "2026-09-16", "buy_lg_amount": 500.0, "sell_lg_amount": 400.0,
             "buy_elg_amount": 1000.0, "sell_elg_amount": 2000.0},
        ],
    )
    rows = wm._fetch_flow_rows("600519")
    assert rows == [
        {"date": "2026-09-15", "main_net": (1000 - 1500 + 2000 - 3000) * 1e4},
        {"date": "2026-09-16", "main_net": (500 - 400 + 1000 - 2000) * 1e4},
    ]


def test_fetch_flow_falls_back_on_degraded_single_row(monkeypatch):
    # push2delay 式降级（只有一行）也必须走兜底，不能把单行当历史用
    monkeypatch.setattr(
        wm, "_fetch_flow_rows_eastmoney",
        lambda code: [{"date": "2026-09-16", "main_net": -1.0}],
    )
    monkeypatch.setattr(
        wm, "_fetch_flow_rows_tushare",
        lambda code: [
            {"date": "2026-09-15", "main_net": -6.2e7},
            {"date": "2026-09-16", "main_net": -1.16e8},
        ],
    )
    rows = wm._fetch_flow_rows("600519")
    assert [r["date"] for r in rows] == ["2026-09-15", "2026-09-16"]


def test_flow_history_cache(monkeypatch):
    calls = {"n": 0}

    def fake_fetch(code):
        calls["n"] += 1
        return [
            {"date": "2026-09-14", "main_net": 1.0},
            {"date": "2026-09-15", "main_net": 2.0},
        ]

    monkeypatch.setattr(wm, "_fetch_flow_rows", fake_fetch)
    monkeypatch.setattr(wm, "_flow_cache", {})
    wm.flow_history("600519")
    wm.flow_history("600519")
    assert calls["n"] == 1


def test_flow_history_does_not_cache_degraded_single_row(monkeypatch):
    """push2delay 式降级（只有当日一行）不能进缓存，否则 5 日净流空转 10 分钟。"""
    calls = {"n": 0}

    def degraded_fetch(code):
        calls["n"] += 1
        return [{"date": "2026-09-16", "main_net": -1.0}]

    monkeypatch.setattr(wm, "_fetch_flow_rows", degraded_fetch)
    monkeypatch.setattr(wm, "_flow_cache", {})
    wm.flow_history("600519")
    wm.flow_history("600519")
    assert calls["n"] == 2
    assert wm._flow_cache == {}


def test_batch_quotes_chunk_and_parse(monkeypatch):
    captured = {}

    def fake_first_ok(urls, *, params=None, **kwargs):
        captured["secids"] = params["secids"]
        return {"data": {"diff": [
            {"f12": "600519", "f14": "贵州茅台", "f2": 1258.0, "f3": -1.16, "f11": "-"},
        ]}}

    monkeypatch.setattr(wm.emhttp, "get_json_first_ok", fake_first_ok)
    quotes = wm._batch_quotes(["600519"])
    assert captured["secids"] == "1.600519"
    assert quotes["600519"]["f14"] == "贵州茅台"
    assert wm._f(quotes["600519"]["f11"]) is None


def test_board_pct_map_industry_overwrites_concept(monkeypatch):
    import tushare_client as tc

    boards = {
        "concept": [
            {"name": "白酒", "code": "BK0475", "pct_chg": -5.0, "fund_yi": -3.2},
            {"name": "液冷服务器", "code": "BK1201", "pct_chg": 2.0},
        ],
        "industry": [
            {"name": "白酒", "code": "BK0475", "pct_chg": -4.0, "fund_yi": -2.8},  # 同名：行业口径胜出
            {"name": "电池", "code": "BK1033", "pct_chg": 1.5},
        ],
    }
    monkeypatch.setattr(wm, "_boards_cache", {"at": 0.0, "index": None, "em_down": False})
    monkeypatch.setattr(
        wm, "_bkzj_board_rows",
        lambda kind: (_ for _ in ()).throw(RuntimeError("bkzj 挂（测 push2 兜底）")))
    monkeypatch.setattr(
        tc, "_eastmoney_board_rows", lambda kind, **kw: boards[kind]
    )
    assert wm.board_pct_map() == {"白酒": -4.0, "液冷服务器": 2.0, "电池": 1.5}
    index = wm.board_index()
    assert index["白酒"] == {"code": "BK0475", "pct": -4.0, "fund_yi": -2.8}
    assert index["电池"] == {"code": "BK1033", "pct": 1.5, "fund_yi": None}
    assert index["电池"]["code"] == "BK1033"


def test_board_index_strips_tier_suffix(monkeypatch):
    """板块名单自带Ⅱ/Ⅲ后缀（照明设备Ⅱ/Ⅲ）：不剥则池侧剥后缀的聚合名整线失配
    （9/16 审查实锤：化工制品5板/其他电子4板等9板块16涨停被静默丢弃）。"""
    import tushare_client as tc

    boards = {
        "concept": [
            {"name": "照明设备", "code": "BK-C", "pct_chg": 1.0, "fund_yi": 1.0},
        ],
        "industry": [
            {"name": "照明设备Ⅱ", "code": "BK-I2", "pct_chg": 1.5, "fund_yi": 2.0},
            {"name": "照明设备Ⅲ", "code": "BK-I3", "pct_chg": 9.9, "fund_yi": 9.9},
            {"name": "其他电子Ⅱ", "code": "BK-E2", "pct_chg": 2.2, "fund_yi": 3.0},
        ],
    }
    monkeypatch.setattr(wm, "_boards_cache", {"at": 0.0, "index": None, "em_down": False})
    monkeypatch.setattr(
        wm, "_bkzj_board_rows",
        lambda kind: (_ for _ in ()).throw(RuntimeError("bkzj 挂（测 push2 兜底）")))
    monkeypatch.setattr(tc, "_eastmoney_board_rows", lambda kind, **kw: boards[kind])
    index = wm.board_index()
    # 剥后缀成键；行业池后写覆盖概念池与同池先见（Ⅲ 再覆盖 Ⅱ）
    assert set(index) == {"照明设备", "其他电子"}
    assert index["照明设备"]["pct"] == 9.9
    assert index["其他电子"] == {"code": "BK-E2", "pct": 2.2, "fund_yi": 3.0}


def test_board_index_fetches_with_stable_code_sort(monkeypatch):
    """board_index 必须按板块代码（f12）分页拉取：f3 实时涨跌排名在跨页请求
    间隙重排，边界板块两页皆漏（2026-09-21 实锤：行业池496板块后每轮漏
    1-6个，汽车零部件/半导体/通信设备等被误判失配、整线被跳过）。

    2026-10-08 主源倒置：bkzj 为主源、push2 降兜底——本测试锁的是 push2
    兜底路径的 f12 排序语义，故打桩 bkzj 挂掉。"""
    import tushare_client as tc

    captured: dict[str, object] = {}

    def fake_rows(kind, **kw):
        captured["kw"] = kw
        return [{"name": "半导体", "code": "BK1036", "pct_chg": 1.0}]

    monkeypatch.setattr(wm, "_boards_cache", {"at": 0.0, "index": None, "em_down": False})
    monkeypatch.setattr(
        wm, "_bkzj_board_rows",
        lambda kind: (_ for _ in ()).throw(RuntimeError("bkzj 挂（测 push2 兜底）")))
    monkeypatch.setattr(tc, "_eastmoney_board_rows", fake_rows)
    wm.board_index()
    assert captured["kw"].get("sort_fid") == "f12"


def test_board_rows_sort_fid_reaches_wire(monkeypatch):
    """sort_fid 必须真到线上（fid 参数）：默认 f3 供热门榜，f12 供完备宇宙。"""
    import emhttp
    import tushare_client as tc

    captured: list[dict] = []

    def fake_get_json(url, params=None, **kw):
        captured.append(dict(params or {}))
        return {"data": {"diff": [], "total": 0}}

    monkeypatch.setattr(emhttp, "get_json", fake_get_json)
    tc._eastmoney_board_rows("industry")
    assert captured[0]["fid"] == "f3"
    captured.clear()
    tc._eastmoney_board_rows("industry", sort_fid="f12")
    assert captured[0]["fid"] == "f12"


def test_board_index_retains_last_known_on_partial_fetch(monkeypatch):
    """并集兜底：本轮漏采的板块保留上一轮条目（涨幅/净额沿用旧值），下一轮
    好数据自然覆盖——排序分页漏采/单页失败不再让板块整线蒸发。"""
    import tushare_client as tc

    round1 = {"concept": [], "industry": [
        {"name": "汽车零部件", "code": "BK0481", "pct_chg": 2.0, "fund_yi": 5.0},
        {"name": "半导体", "code": "BK1036", "pct_chg": 3.0, "fund_yi": 4.0},
    ]}
    round2 = {"concept": [], "industry": [
        {"name": "半导体", "code": "BK1036", "pct_chg": 4.5, "fund_yi": 6.0},
    ]}
    boards = round1
    monkeypatch.setattr(wm, "_boards_cache", {"at": 0.0, "index": None, "em_down": False})
    monkeypatch.setattr(
        wm, "_bkzj_board_rows",
        lambda kind: (_ for _ in ()).throw(RuntimeError("bkzj 挂（测 push2 兜底）")))
    monkeypatch.setattr(tc, "_eastmoney_board_rows", lambda kind, **kw: boards[kind])
    index1 = wm.board_index()
    assert set(index1) == {"汽车零部件", "半导体"}

    boards = round2  # 本轮「漏采」了汽车零部件
    # 过期缓存强制重拉：macOS 的 monotonic 从进程启动计（近于 0），
    # at=0.0 在快跑的测试里仍是「新鲜」——改为相对 now 回拨 TTL+1（2026-10-17 审查修复）
    wm._boards_cache["at"] = time.monotonic() - wm.INDUSTRY_MAP_TTL - 1
    index2 = wm.board_index()
    assert index2["汽车零部件"] == {"code": "BK0481", "pct": 2.0, "fund_yi": 5.0}  # 旧条目保留
    assert index2["半导体"] == {"code": "BK1036", "pct": 4.5, "fund_yi": 6.0}      # 新数据覆盖


# ---------------------------------------------------------------- 委比与信号


def test_commit_ratio_edge_cases():
    assert wm.compute_commit_ratio(None, None) is None
    assert wm.compute_commit_ratio(0, 0) is None
    assert wm.compute_commit_ratio(100, 0) == 100.0
    assert wm.compute_commit_ratio(0, 100) == -100.0
    assert wm.compute_commit_ratio(70, 30) == 40.0


def _base_row(**overrides):
    row = {
        "price": 10.0, "high": 10.5, "limit_up": 11.0, "limit_down": 9.0,
        "speed_5m": 0.2, "volume_ratio": 1.0, "commit_ratio": 10.0,
        "excess": 0.5, "flow_5d_total": -1.0, "main_net": -1.0, "seal_amount": None,
    }
    row.update(overrides)
    return row


def test_signals_all_quiet_when_below_thresholds():
    assert wm.compute_signals(_base_row()) == []


def test_signals_seal_up_with_seal_amount():
    signals = wm.compute_signals(_base_row(price=11.0, seal_amount=2.3e8))
    assert signals[0]["key"] == "seal_up"
    assert signals[0]["level"] == "up"
    assert signals[0]["detail"] == "封单2.3亿"


def test_signals_zha_ban_needs_touch_then_fall():
    # 最高触板但现价回落 → 炸板回落（warn），不是封板
    signals = wm.compute_signals(_base_row(price=10.8, high=11.0))
    assert [s["key"] for s in signals] == ["zha_ban"]
    assert signals[0]["level"] == "warn"


def test_signals_limit_down():
    signals = wm.compute_signals(_base_row(price=9.0))
    assert signals[0]["key"] == "seal_down"
    assert signals[0]["level"] == "down"


def test_signals_only_actionable_events_light_up():
    """2026-11-10 用户拍板「信号灯不用太多，要实用」：委比/超额/连日净流入/放量
    不再上行（字段仍在行上，供超额列与体检面板展示）。"""
    signals = wm.compute_signals(_base_row(
        speed_5m=1.2, commit_ratio=-45.0, excess=2.5,
        flow_5d_total=5e7, main_net=1e6, volume_ratio=3.0,
    ))
    assert [s["key"] for s in signals] == ["surge"]
    assert signals[0]["level"] == "up"
    for quiet in (dict(commit_ratio=90.0), dict(commit_ratio=-90.0), dict(excess=5.0),
                  dict(excess=-5.0), dict(flow_5d_total=5e7, main_net=1e6), dict(volume_ratio=4.0)):
        assert wm.compute_signals(_base_row(**quiet)) == []


def test_signals_speed_negative():
    signals = wm.compute_signals(_base_row(speed_5m=-1.5))
    assert signals[0]["key"] == "dive"
    assert signals[0]["level"] == "down"


def test_signal_order_hard_states_first():
    signals = wm.compute_signals(
        _base_row(price=11.0, speed_5m=2.0, volume_ratio=3.0, commit_ratio=50.0, excess=3.0)
    )
    assert [s["key"] for s in signals][:2] == ["seal_up", "surge"]


# ---------------------------------------------------------------- 快照组装与缓存


def test_build_snapshot_assembles_row(monkeypatch, tmp_path):
    _wire_db(monkeypatch, tmp_path)
    monkeypatch.setattr(wm, "datetime", _FakeDateTime)
    _reset_snapshot_cache()
    wm._ensure_table(sqlite3.connect(tmp_path / "watch.db"))

    import market_sources

    monkeypatch.setattr(market_sources, "_is_calendar_trading_day", lambda now: True)
    monkeypatch.setattr(market_sources, "_is_intraday_window", lambda now: True)

    def seed(code, name, industry):
        conn = sqlite3.connect(tmp_path / "watch.db")
        conn.execute(
            "INSERT OR REPLACE INTO watchlist_stocks (code, name, industry, added_at) VALUES (?, ?, ?, ?)",
            (code, name, industry, "2026-09-15T09:00:00"),
        )
        conn.commit()
        conn.close()

    seed("600519", "贵州茅台", "白酒")
    seed("000002", "停牌票", "地产")

    monkeypatch.setattr(wm, "_batch_quotes", lambda codes: {
        "600519": {
            "f2": 1258.0, "f3": -1.16, "f6": 3307926407.0, "f10": 1.13, "f12": "600519",
            "f14": "贵州茅台", "f15": 1274.98, "f21": 1.6e12, "f11": -0.03, "f62": -116319232.0,
            "f100": "白酒Ⅱ", "f184": -3.52,
        },
        "000002": {"f2": "-", "f12": "000002", "f14": "停牌票"},
    })
    monkeypatch.setattr(
        wm, "board_index",
        lambda: {"白酒": {"code": "BK0477", "pct": -5.0, "fund_yi": None}})
    # 板块归属反查打桩：白酒已可对照，反查跳过（免真网络）
    monkeypatch.setattr(wm, "_fill_board_codes", lambda watch: watch)
    # stub 在 emhttp 层：让 _build_snapshot 走真实的盘口解析逻辑
    monkeypatch.setattr(
        wm.emhttp, "get_json_first_ok",
        lambda urls, **kwargs: {"data": dict(ORDER_BOOK_FIXTURE)},
    )
    monkeypatch.setattr(
        wm, "flow_history",
        lambda code: [
            {"date": "2026-09-15", "main_net": -62055328.0},
            {"date": "2026-09-16", "main_net": -116319232.0},
        ],
    )

    payload = wm.get_watchlist_snapshot()

    assert payload["is_trading_day"] is True
    assert payload["in_session"] is True
    rows = {row["code"]: row for row in payload["stocks"]}

    active = rows["600519"]
    assert active["suspended"] is False
    assert active["industry"] == "白酒"          # 白酒Ⅱ → 剥后缀对齐板块名
    assert active["board_pct"] == -5.0
    assert active["excess"] == round(-1.16 - (-5.0), 2)  # 3.84 → 强于板块
    assert active["commit_ratio"] == 55.0
    assert active["main_net_pct"] == -3.52
    # 占盘率：-1.16亿 ÷ 1.6万亿流通盘 = -0.007%（大小票可比口径）
    assert active["net_to_float_pct"] == round(-116319232.0 / 1.6e12 * 100, 3)
    assert active["avg_price"] == 1260.87
    assert active["avg_dev_pct"] == round((1258.0 / 1260.87 - 1) * 100, 2)
    assert active["flow_5d_total"] == -62055328.0  # 今日行不计入 5 日累计
    assert active["flow_days"] == [
        {"date": "2026-09-15", "main_net": -62055328.0},
        {"date": "2026-09-16", "main_net": -116319232.0},  # 交易日追加今日实时柱
    ]
    assert active["signals"] == []                 # 超额 3.84pp 只进超额列，不再亮灯

    suspended = rows["000002"]
    assert suspended["suspended"] is True
    assert suspended["signals"] == []
    assert "price" not in suspended


def test_snapshot_ttl_caches_across_calls(monkeypatch, tmp_path):
    _wire_db(monkeypatch, tmp_path)
    monkeypatch.setattr(wm, "board_pct_map", lambda: {})
    monkeypatch.setattr(wm, "datetime", _FakeDateTime)
    _reset_snapshot_cache()
    calls = {"quotes": 0}

    def counting_quotes(codes):
        calls["quotes"] += 1
        return {}

    monkeypatch.setattr(wm, "_batch_quotes", counting_quotes)
    conn = sqlite3.connect(tmp_path / "watch.db")
    wm._ensure_table(conn)
    conn.execute(
        "INSERT INTO watchlist_stocks (code, name, industry, added_at) VALUES ('600519', '贵州茅台', '白酒', '2026-09-15T09:00:00')"
    )
    conn.commit()
    conn.close()
    wm.get_watchlist_snapshot()
    wm.get_watchlist_snapshot()
    assert calls["quotes"] == 1  # 5 秒 TTL 内多端共享一份
    # 同 test_board_index…：回拨 TTL+1 制造真过期，at=0.0 在 macOS 上仍新鲜
    wm._snapshot_cache["at"] = time.monotonic() - wm.SNAPSHOT_TTL - 1
    wm.get_watchlist_snapshot()
    assert calls["quotes"] == 2


# ---------------------------------------------------------------- 自选表 CRUD


def test_add_remove_roundtrip(monkeypatch, tmp_path):
    _wire_db(monkeypatch, tmp_path)
    _reset_snapshot_cache()
    monkeypatch.setattr(wm, "_batch_quotes", lambda codes: {
        "600519": {"f12": "600519", "f14": "贵州茅台", "f100": "白酒Ⅱ"},
    })

    added = wm.add_watchlist("600519")
    assert added == {"code": "600519", "name": "贵州茅台", "industry": "白酒"}

    # 幂等：重复添加返回已有行，不重复入库
    again = wm.add_watchlist("600519")
    assert again["code"] == "600519"
    assert len(wm.list_watchlist()) == 1

    try:
        wm.add_watchlist("60051")
        raise AssertionError("5 位代码应当被拒绝")
    except ValueError:
        pass

    assert wm.remove_watchlist("600519") is True
    assert wm.remove_watchlist("600519") is False
    assert wm.list_watchlist() == []


def test_record_f62_deltas_need_history_then_track(monkeypatch):
    """分钟级主力增量：首采无差分（诚实 None），攒够 1/5 分钟基线才出数；
    跨日清零重攒。f62 是当日累计值，差分=区间净买。"""
    clock = {"t": 1000.0}
    monkeypatch.setattr(wm, "_sample_now", lambda: clock["t"])
    monkeypatch.setattr(wm, "_f62_samples", {})
    monkeypatch.setattr(wm, "_f62_samples_day", "2026-09-16")

    # 首采：无历史
    assert wm.record_f62("600519", 1.0e8, "2026-09-16") == {}
    # 30 秒后：还不足 1 分钟基线 → 1m/5m 均 None
    clock["t"] += 30
    result = wm.record_f62("600519", 1.1e8, "2026-09-16")
    assert result["main_delta_1m"] is None and result["main_delta_5m"] is None
    # 70 秒后（有 ~70s 前样本）：1m 差分出来，5m 仍不足
    clock["t"] += 40
    result = wm.record_f62("600519", 1.3e8, "2026-09-16")
    assert result["main_delta_1m"] == 0.3e8
    assert result["main_delta_5m"] is None
    # 6 分钟后：5m 差分=对最早基线
    clock["t"] += 300 - 70 + 60  # 到 ~6.5 分钟处，5m 基线落在首采附近
    result = wm.record_f62("600519", 2.0e8, "2026-09-16")
    assert result["main_delta_5m"] is not None
    # 跨日：清零重攒
    result = wm.record_f62("600519", 5.0e8, "2026-09-17")
    assert result == {}


def test_record_seal_tracks_peak_and_day_reset():
    """封单峰值盯防（2026-09-17）：只在封板时采样；峰值≥0.5亿才出字段；
    缩水%=对当日峰值；回封新高归零；跨日清零。"""
    wm._seal_peaks.clear()
    wm._seal_day = ""
    try:
        # 未封板/无封单：不出字段
        assert wm.record_seal("600519", 2e8, False, "2026-09-17") == {}
        assert wm.record_seal("600519", None, True, "2026-09-17") == {}
        # 首采即峰值（≥0.5亿槛）：缩水 0
        assert wm.record_seal("600519", 2e8, True, "2026-09-17") == {
            "seal_peak_yi": 2.0, "seal_shrink_pct": 0.0,
        }
        # 缩水一半：50%
        assert wm.record_seal("600519", 1e8, True, "2026-09-17") == {
            "seal_peak_yi": 2.0, "seal_shrink_pct": 50.0,
        }
        # 回封新高：峰值抬升、缩水归零（强回封不误报）
        assert wm.record_seal("600519", 3e8, True, "2026-09-17") == {
            "seal_peak_yi": 3.0, "seal_shrink_pct": 0.0,
        }
        # 峰值不足槛：不出字段（小封单缩水是噪声）
        assert wm.record_seal("000002", 3e7, True, "2026-09-17") == {}
        # 跨日清零：昨日峰值不作今日基线
        assert wm.record_seal("600519", 2.5e8, True, "2026-09-18") == {
            "seal_peak_yi": 2.5, "seal_shrink_pct": 0.0,
        }
    finally:
        wm._seal_peaks.clear()
        wm._seal_day = ""


def test_add_rejects_bj_exchange_codes(monkeypatch, tmp_path):
    """北交所过滤（2026-09-17 审查整改问题2）：43/83/87/88/920 段添加即拒
    （涨跌停与资金流口径异于沪深，与推送个股聚合同口径）；批量归入无效桶，
    沪深代码不受影响。"""
    _wire_db(monkeypatch, tmp_path)
    _reset_snapshot_cache()
    monkeypatch.setattr(wm, "_batch_quotes", lambda codes: {
        "600519": {"f12": "600519", "f14": "贵州茅台", "f100": "白酒Ⅱ"},
    })

    for bj in ("430047", "830799", "870357", "889999", "920099"):
        try:
            wm.add_watchlist(bj)
            raise AssertionError(f"{bj} 应被北交所闸拒绝")
        except ValueError as exc:
            assert "北交所" in str(exc)

    result = wm.add_watchlist_batch(["430047", "600519", "920099", "abc"])
    assert [row["code"] for row in result["added"]] == ["600519"]
    assert sorted(result["invalid"]) == ["430047", "920099", "abc"]
    assert wm.list_watchlist()[0]["code"] == "600519"


def test_record_seal_track_cap_guard():
    """封单峰值软上限（2026-09-17 审查整改问题3）：满 200 条后新票小封单
    不收录；已达门槛的新票/已收录的旧票不受护栏影响（回封盯防不丢基线）。"""
    wm._seal_peaks.clear()
    wm._seal_day = ""
    try:
        # 预填 200 条已收录的小封单（护栏只看条目数，不看值）；day 同步置今日，
        # 否则首轮调用走跨日 clear 把预填洗掉
        wm._seal_day = "2026-09-17"
        for i in range(200):
            wm._seal_peaks[f"{600000 + i}"] = 1e7
        # 满员后新票小封单（<0.5亿门槛）：不收录不出字段
        assert wm.record_seal("000001", 3e7, True, "2026-09-17") == {}
        assert "000001" not in wm._seal_peaks
        # 满员后新票大封单（≥门槛）：照常收录出字段（软上限，不硬拒强信号）
        assert wm.record_seal("000002", 2e8, True, "2026-09-17") == {
            "seal_peak_yi": 2.0, "seal_shrink_pct": 0.0,
        }
        # 已收录的旧票继续更新：峰值抬升照常
        assert wm.record_seal("600000", 3e8, True, "2026-09-17") == {
            "seal_peak_yi": 3.0, "seal_shrink_pct": 0.0,
        }
    finally:
        wm._seal_peaks.clear()
        wm._seal_day = ""


def test_signals_seal_decay_when_shrink_over_threshold():
    """seal_decay：仍在封板且较峰值缩水≥40% 才响（warn 档），未过档/无字段不响。"""
    sealed = {
        "price": 10.0, "limit_up": 10.0, "seal_amount": 5e7,
        "seal_peak_yi": 2.0, "seal_shrink_pct": 45.0,
    }
    signals = wm.compute_signals(sealed)
    keys = [s["key"] for s in signals]
    assert "seal_up" in keys and "seal_decay" in keys
    decay = next(s for s in signals if s["key"] == "seal_decay")
    assert decay["level"] == "warn" and "45%" in decay["detail"]
    # 缩水未过档：只有封板不报衰减
    mild = wm.compute_signals(dict(sealed, seal_shrink_pct=30.0))
    assert "seal_decay" not in [s["key"] for s in mild]
    # 无 seal 字段（未封板/峰值不足槛）：不报
    assert "seal_decay" not in [
        s["key"] for s in wm.compute_signals({"price": 9.0, "limit_up": 10.0})
    ]


def test_build_snapshot_annotates_mainline(monkeypatch, tmp_path):
    """主线徽标（2026-09-17）：自选行行业=推送引擎当前成线板块时注 mainline；
    行业名取 f100 剥后缀后的基名（白酒Ⅱ→白酒）。"""
    _wire_db(monkeypatch, tmp_path)
    monkeypatch.setattr(wm, "datetime", _FakeDateTime)
    _reset_snapshot_cache()
    wm._seal_peaks.clear()
    wm._seal_day = ""
    wm._ensure_table(sqlite3.connect(tmp_path / "watch.db"))

    import market_sources

    monkeypatch.setattr(market_sources, "_is_calendar_trading_day", lambda now: True)
    monkeypatch.setattr(market_sources, "_is_intraday_window", lambda now: True)
    conn = sqlite3.connect(tmp_path / "watch.db")
    conn.execute(
        "INSERT INTO watchlist_stocks (code, name, industry, added_at) VALUES ('600519', '贵州茅台', '白酒', '2026-09-15T09:00:00')"
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(wm, "_batch_quotes", lambda codes: {
        "600519": {"f2": 1258.0, "f3": -1.16, "f12": "600519",
                   "f14": "贵州茅台", "f100": "白酒Ⅱ"},
    })
    monkeypatch.setattr(wm, "board_pct_map", lambda: {})
    monkeypatch.setattr(
        wm.emhttp, "get_json_first_ok",
        lambda urls, **kwargs: {"data": dict(ORDER_BOOK_FIXTURE)},
    )
    monkeypatch.setattr(wm, "flow_history", lambda code: [])

    import watchlist_push as wp

    wp._push_cache["payload"] = {
        "today": "2026-09-16",
        "sectors": [{"name": "白酒", "limit_count": 2, "resonance": False}],
    }
    try:
        payload = wm.get_watchlist_snapshot()
        assert payload["stocks"][0]["mainline"] == {
            "name": "白酒", "limit_count": 2, "resonance": False,
        }
    finally:
        wp._push_cache["payload"] = None
        wp._push_cache["at"] = 0.0


def test_add_unknown_code_raises_lookup(monkeypatch, tmp_path):
    _wire_db(monkeypatch, tmp_path)
    monkeypatch.setattr(wm, "_batch_quotes", lambda codes: {})
    try:
        wm.add_watchlist("999999")
        raise AssertionError("未知代码应当抛 LookupError")
    except LookupError:
        pass


def test_add_batch_classifies_results(monkeypatch, tmp_path):
    _wire_db(monkeypatch, tmp_path)
    _reset_snapshot_cache()
    monkeypatch.setattr(wm, "_batch_quotes", lambda codes: {
        "600519": {"f12": "600519", "f14": "贵州茅台", "f100": "白酒Ⅱ"},
        "002594": {"f12": "002594", "f14": "比亚迪", "f100": "汽车整车"},
    })
    result = wm.add_watchlist_batch(
        ["600519", "002594", "600519", "12345", "999999", ""]
    )
    # 同码去重只导入一次；12345 无效；999999 无行情落 not_found；空串忽略
    assert [row["code"] for row in result["added"]] == ["600519", "002594"]
    assert result["added"][0]["industry"] == "白酒"
    assert result["duplicated"] == []
    assert result["not_found"] == ["999999"]
    assert result["invalid"] == ["12345"]
    assert result["full"] == []

    # 二次导入同码：幂等落 duplicated，不重复入库
    again = wm.add_watchlist_batch(["600519"])
    assert again["added"] == []
    assert again["duplicated"] == ["600519"]
    assert len(wm.list_watchlist()) == 2


def test_add_batch_respects_cap(monkeypatch, tmp_path):
    _wire_db(monkeypatch, tmp_path)
    _reset_snapshot_cache()
    conn = sqlite3.connect(tmp_path / "watch.db")
    wm._ensure_table(conn)
    for i in range(wm.MAX_WATCH - 1):
        conn.execute(
            "INSERT INTO watchlist_stocks (code, name, industry, added_at) VALUES (?, ?, '', '2026-09-16')",
            (f"00000{i:02d}"[-6:], f"票{i}"),
        )
    conn.commit()
    conn.close()
    monkeypatch.setattr(wm, "_batch_quotes", lambda codes: {
        "600519": {"f12": "600519", "f14": "贵州茅台", "f100": "白酒"},
        "002594": {"f12": "002594", "f14": "比亚迪", "f100": "汽车整车"},
    })
    result = wm.add_watchlist_batch(["600519", "002594"])
    assert [row["code"] for row in result["added"]] == ["600519"]
    assert result["full"] == ["002594"]
    assert len(wm.list_watchlist()) == wm.MAX_WATCH


def test_add_concurrent_respects_cap(monkeypatch, tmp_path):
    """并发双加：读-查上限-写三步必须串行，60 只上限不得被竞态击穿成 61。"""
    _wire_db(monkeypatch, tmp_path)
    _reset_snapshot_cache()
    conn = sqlite3.connect(tmp_path / "watch.db")
    wm._ensure_table(conn)
    for i in range(wm.MAX_WATCH - 1):
        conn.execute(
            "INSERT INTO watchlist_stocks (code, name, industry, added_at) VALUES (?, ?, '', '2026-09-16')",
            (f"{i:06d}", f"票{i}"),
        )
    conn.commit()
    conn.close()

    def slow_quotes(codes):
        time.sleep(0.05)  # 拉宽竞态窗口：无锁时两线程都会在插入前读到 59 行
        return {
            "600519": {"f12": "600519", "f14": "贵州茅台", "f100": "白酒"},
            "002594": {"f12": "002594", "f14": "比亚迪", "f100": "汽车整车"},
        }

    monkeypatch.setattr(wm, "_batch_quotes", slow_quotes)
    errors: list[ValueError] = []

    def worker(code):
        try:
            wm.add_watchlist(code)
        except ValueError as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(code,)) for code in ("600519", "002594")]
    threads[0].start()
    time.sleep(0.01)
    threads[1].start()
    for t in threads:
        t.join()
    assert len(errors) == 1
    assert len(wm.list_watchlist()) == wm.MAX_WATCH


def test_snapshot_singleflight_fallback_without_double_build(monkeypatch):
    """singleflight 等锁超时：返回旧缓存或占位载荷，绝不并发起第二份构建
    （60 只盘口全慢日恰是最不该双倍打东财的时刻）。"""
    wm._snapshot_build_lock.acquire()  # 模拟慢构建者占锁
    try:
        monkeypatch.setattr(wm, "_BUILD_LOCK_TIMEOUT", 0.05)

        def must_not_build():
            raise AssertionError("singleflight 超时不得并发起第二份构建")

        monkeypatch.setattr(wm, "_build_snapshot", must_not_build)

        # 无旧缓存 → 占位载荷（诚实说明，前端按空表处理）
        wm._snapshot_cache.update({"at": 0.0, "payload": None})
        payload = wm.get_watchlist_snapshot()
        assert payload["stocks"] == []
        assert payload["reason"]

        # 跨日旧缓存（昨日终态整页）→ 不得冒充实时（2026-09-17 复审 P2：
        # 竞价预演条 9:15 即消费本快照），走占位而非回吐
        yesterday = (real_datetime.now().date() - timedelta(days=1)).isoformat()
        wm._snapshot_cache.update({
            "at": time.monotonic() - 30.0,
            "payload": {"today": yesterday, "generated_at": "x", "stocks": [{"code": "OLD"}]},
        })
        payload = wm.get_watchlist_snapshot()
        assert payload["stocks"] == []
        assert payload["reason"]

        # 有过期但同日的旧缓存 → 返回旧缓存（好过双构建，stale-while-revalidate）
        wm._snapshot_cache.update({
            "at": time.monotonic() - 30.0,
            "payload": {"today": real_datetime.now().date().isoformat(),
                        "generated_at": "x", "stocks": [{"code": "X"}]},
        })
        payload = wm.get_watchlist_snapshot()
        assert payload["stocks"] == [{"code": "X"}]
    finally:
        wm._snapshot_build_lock.release()


def test_board_fund_window_map_from_summary():
    """板块资金窗纯函数：只收 window_flow_yi 非空成员；显示名优先；空窗不冒充。"""
    summary = {
        "camp_flows": [
            {
                "camp": "emerging",
                "members": [
                    {"sector": "bk_sem", "sector_display": "半导体",
                     "window_flow_yi": 3.2, "flow_yi": 10.5},
                    {"sector": "bk_early", "sector_display": None,
                     "window_flow_yi": None, "flow_yi": 2.0},   # 首检查点前：无窗不收
                ],
            },
            {"camp": "technology", "members": []},
        ],
    }
    assert wm.board_fund_window_map_from_summary(summary) == {
        "半导体": {"window_flow_yi": 3.2, "flow_yi": 10.5},
    }
    assert wm.board_fund_window_map_from_summary({}) == {}


def test_build_snapshot_injects_board_flow_window(monkeypatch, tmp_path):
    """板块资金窗行内注入：行业名命中注入、失配不注入（None 列内不显示）。"""
    _wire_db(monkeypatch, tmp_path)
    monkeypatch.setattr(wm, "datetime", _FakeDateTime)
    monkeypatch.setattr(wm, "_boards_cache", {
        "at": time.monotonic(),
        "index": {
            "白酒": {"code": "BK0475", "pct": -1.0, "fund_yi": None},
            "半导体": {"code": "BK1036", "pct": 1.0, "fund_yi": None},
        },
        "em_down": False,
    })
    _reset_snapshot_cache()
    wm._seal_peaks.clear()
    wm._seal_day = ""
    wm._ensure_table(sqlite3.connect(tmp_path / "watch.db"))

    import market_sources

    monkeypatch.setattr(market_sources, "_is_calendar_trading_day", lambda now: True)
    monkeypatch.setattr(market_sources, "_is_intraday_window", lambda now: True)
    conn = sqlite3.connect(tmp_path / "watch.db")
    conn.executemany(
        "INSERT INTO watchlist_stocks (code, name, industry, added_at) VALUES (?, ?, ?, ?)",
        [("600519", "贵州茅台", "白酒", "x"), ("688981", "中芯国际", "半导体", "x")],
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr(wm, "_batch_quotes", lambda codes: {
        "600519": {"f2": 100.0, "f3": 1.0, "f12": "600519", "f14": "贵州茅台", "f100": "白酒"},
        "688981": {"f2": 50.0, "f3": 2.0, "f12": "688981", "f14": "中芯国际", "f100": "半导体"},
    })
    monkeypatch.setattr(wm, "board_pct_map", lambda: {})
    monkeypatch.setattr(wm, "fetch_order_book", lambda code, timeout=8.0: None)
    monkeypatch.setattr(wm, "flow_history", lambda code: [])
    monkeypatch.setattr(wm, "board_fund_window_map", lambda: {
        "半导体": {"window_flow_yi": -1.5, "flow_yi": 4.0},
    })
    payload = wm.get_watchlist_snapshot()
    rows = {row["code"]: row for row in payload["stocks"]}
    assert rows["688981"]["board_flow_window_yi"] == -1.5   # 命中注入
    assert "board_flow_window_yi" not in rows["600519"]      # 失配不注入

    # 盘口源失败不拖垮快照，但必须在顶层显式说明字段缺口。
    assert payload["source_gaps"] == ["order_book"]

def test_snapshot_source_failure_returns_degraded_reason(monkeypatch, tmp_path):
    """东财行情失败：snapshot 不 500，返回可渲染降级载荷而不是冒充空表。"""
    _wire_db(monkeypatch, tmp_path)
    monkeypatch.setattr(wm, "datetime", _FakeDateTime)
    _reset_snapshot_cache()
    conn = sqlite3.connect(tmp_path / "watch.db")
    wm._ensure_table(conn)
    conn.execute(
        "INSERT INTO watchlist_stocks (code, name, industry, added_at) VALUES ('600519', '贵州茅台', '白酒', '2026-09-15T09:00:00')"
    )
    conn.commit()
    conn.close()

    def boom(codes):
        raise RuntimeError("east money down")

    monkeypatch.setattr(wm, "_batch_quotes", boom)
    payload = wm.get_watchlist_snapshot()
    assert payload["reason"] == "自选快照数据源暂不可用，以下为自选清单"
    assert payload["degraded"] is True
    assert [row["code"] for row in payload["stocks"]] == ["600519"]
    assert payload["stocks"][0]["data_unavailable"] is True


def test_snapshot_source_failure_prefers_same_day_stale_cache(monkeypatch, tmp_path):
    """同日旧快照优于空降级：保留最近成功数据并追加降级说明。"""
    _wire_db(monkeypatch, tmp_path)
    monkeypatch.setattr(wm, "datetime", _FakeDateTime)
    _reset_snapshot_cache()
    today = _FakeDateTime.now().date().isoformat()
    wm._snapshot_cache.update({
        "at": time.monotonic() - 30.0,
        "payload": {"today": today, "generated_at": "old", "stocks": [{"code": "600519"}]},
    })

    conn = sqlite3.connect(tmp_path / "watch.db")
    wm._ensure_table(conn)
    conn.execute(
        "INSERT INTO watchlist_stocks (code, name, industry, added_at) VALUES ('600519', '贵州茅台', '白酒', '2026-09-15T09:00:00')"
    )
    conn.commit()
    conn.close()

    def boom(codes):
        raise RuntimeError("east money down")

    monkeypatch.setattr(wm, "_batch_quotes", boom)
    payload = wm.get_watchlist_snapshot()
    assert payload["reason"] == "自选快照数据源暂不可用，以下为最近成功数据"
    assert payload["stocks"] == [{"code": "600519"}]
    assert payload["degraded"] is True
    assert payload["reason"] == "自选快照数据源暂不可用，以下为最近成功数据"
    # 降级副本不覆盖旧缓存，下一轮继续重试源
    assert wm._snapshot_cache["payload"]["generated_at"] == "old"
def test_batch_quotes_tencent_parses_fields(monkeypatch):
    """2026-09-30 东财 push2 断供：腾讯备源解析为东财同形 dict。

    核心列全覆盖（价/涨跌%/高/额/量比/流通市值/涨跌停价），f62/f184/f100/f11
    东财专有缺省 None——下游按 None 降级不显示，快照不再整页降级。
    """
    raw = (
        'v_sh600519="'
        + "~".join([
            "1", "贵州茅台", "600519", "1263.66", "1235.58", "1239.53", "29309",
            "16385", "12922", "1263.66", "3", "1263.65", "2", "1263.56", "2",
            "1262.47", "3", "1262.14", "1", "1264.05", "1", "1264.20", "12",
            "1264.21", "1", "1264.24", "3", "1264.25", "6", "",
            "20260930140907", "28.08", "2.27", "1268.00", "1236.05",
            "1263.66/29309/3660677482", "29309", "366068", "0.23", "19.40", "",
            "1268.00", "1236.05", "2.59", "15796.78", "15796.78", "6.29",
            "1359.14", "1112.02", "1.31",
        ])
        + '~";'
    )

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return raw.encode("gbk")

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _Resp())
    out = wm._batch_quotes_tencent(["600519"])
    q = out["600519"]
    assert q["f14"] == "贵州茅台"
    assert q["f2"] == 1263.66
    assert q["f3"] == 2.27
    assert q["f15"] == 1268.00
    assert q["f10"] == 1.31                       # 量比（索引49）
    assert q["f21"] == pytest.approx(15796.78 * 1e8)   # 流通市值 亿→元
    assert q["f6"] == pytest.approx(366068 * 1e4)      # 成交额 万→元
    assert q["f47"] == 1359.14                    # 涨停价
    assert q["quote_source"] == "tencent"
    assert q["f62"] is None and q["f100"] is None  # 东财专有缺省


def test_batch_quotes_eastmoney_down_falls_to_tencent(monkeypatch):
    """东财两轮全挂 → 腾讯整批兜底（不再 raise 打掉整页快照）。"""
    calls = {"tx": 0}

    def fake_tx(codes):
        calls["tx"] += 1
        return {c: {"f12": c, "f14": f"股{c}", "f2": 10.0, "f3": 1.0,
                    "f6": 1e6, "f10": None, "f15": 10.5, "f21": None,
                    "f47": None, "f48": None, "f62": None, "f184": None,
                    "f11": None, "f100": None, "quote_source": "tencent"}
                for c in codes}

    monkeypatch.setattr(wm.emhttp, "get_json_first_ok",
                        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("断供")))
    monkeypatch.setattr(wm.emhttp, "PUSH2_HOSTS", ["https://push2.eastmoney.com"])
    monkeypatch.setattr(wm.time, "sleep", lambda s: None)
    monkeypatch.setattr(wm, "_batch_quotes_tencent", fake_tx)
    out = wm._batch_quotes(["600519", "000001"])
    assert calls["tx"] == 1
    assert out["600519"]["quote_source"] == "tencent"
    assert out["000001"]["f2"] == 10.0


# ---------------- 自选↔复盘池镜像同步（2026-10-09 拍板：自选为源，池为当日镜像） ----------------

def _ensure_pool_table(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS review_pool (
        id INTEGER PRIMARY KEY AUTOINCREMENT, review_date TEXT, symbol TEXT,
        name TEXT, priority TEXT DEFAULT 'normal', status TEXT DEFAULT 'pending',
        sort_order INTEGER DEFAULT 0, stop_order_confirmed INTEGER DEFAULT 0,
        created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '',
        UNIQUE(symbol, review_date))""")
    conn.commit()


def _pool_rows(db):
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    rows = [dict(r) for r in conn.execute(
        "SELECT review_date, symbol, name, status, priority FROM review_pool ORDER BY symbol")]
    conn.close()
    return rows


def test_add_watchlist_mirrors_into_review_pool(monkeypatch, tmp_path):
    """加自选 → 当日复盘池出现镜像行（priority=watch，与手工 normal 区分）。"""
    _wire_db(monkeypatch, tmp_path)
    _reset_snapshot_cache()
    conn = sqlite3.connect(tmp_path / "watch.db")
    wm._ensure_table(conn)
    _ensure_pool_table(conn)
    conn.close()
    monkeypatch.setattr(wm, "_batch_quotes", lambda codes: {
        "600519": {"f12": "600519", "f14": "贵州茅台", "f100": "白酒"}})
    monkeypatch.setattr(wm, "_pool_trade_date", lambda: "2026-10-09")
    wm.add_watchlist("600519")
    rows = _pool_rows(tmp_path / "watch.db")
    assert rows == [{"review_date": "2026-10-09", "symbol": "600519",
                     "name": "贵州茅台", "status": "pending", "priority": "watch"}]


def test_add_watchlist_pool_mirror_failure_does_not_block(monkeypatch, tmp_path):
    """池镜像失败（表未建/日历挂）静默降级：自选主流程不受影响。"""
    _wire_db(monkeypatch, tmp_path)
    _reset_snapshot_cache()
    conn = sqlite3.connect(tmp_path / "watch.db")
    wm._ensure_table(conn)
    conn.close()
    monkeypatch.setattr(wm, "_batch_quotes", lambda codes: {
        "600519": {"f12": "600519", "f14": "贵州茅台", "f100": "白酒"}})
    monkeypatch.setattr(wm, "_pool_trade_date",
                        lambda: (_ for _ in ()).throw(RuntimeError("cal down")))
    meta = wm.add_watchlist("600519")     # 不抛
    assert meta["code"] == "600519"
    assert len(wm.list_watchlist()) == 1


def test_add_batch_mirrors_added_only(monkeypatch, tmp_path):
    """批量导入：只有 added 票入池；duplicated/not_found 不产生池行。"""
    _wire_db(monkeypatch, tmp_path)
    _reset_snapshot_cache()
    conn = sqlite3.connect(tmp_path / "watch.db")
    wm._ensure_table(conn)
    _ensure_pool_table(conn)
    conn.close()
    monkeypatch.setattr(wm, "_batch_quotes", lambda codes: {
        "600519": {"f12": "600519", "f14": "贵州茅台", "f100": "白酒"},
        "002594": {"f12": "002594", "f14": "比亚迪", "f100": "汽车整车"}})
    monkeypatch.setattr(wm, "_pool_trade_date", lambda: "2026-10-09")
    wm.add_watchlist_batch(["600519", "999999"])
    rows = _pool_rows(tmp_path / "watch.db")
    assert [r["symbol"] for r in rows] == ["600519"]


def test_remove_watchlist_deletes_pending_pool_mirror_only(monkeypatch, tmp_path):
    """删自选 → 当日池 pending 镜像行删除；已进复盘流程(in_progress)的行保留。"""
    _wire_db(monkeypatch, tmp_path)
    _reset_snapshot_cache()
    conn = sqlite3.connect(tmp_path / "watch.db")
    wm._ensure_table(conn)
    _ensure_pool_table(conn)
    conn.execute("INSERT INTO review_pool (review_date, symbol, name, priority, status) "
                 "VALUES ('2026-10-09','600519','贵州茅台','watch','pending')")
    conn.execute("INSERT INTO review_pool (review_date, symbol, name, priority, status) "
                 "VALUES ('2026-10-09','000001','平安银行','watch','in_progress')")
    conn.execute("INSERT INTO watchlist_stocks (code, name, industry, added_at) "
                 "VALUES ('600519','贵州茅台','白酒','2026-10-09 10:00')")
    conn.execute("INSERT INTO watchlist_stocks (code, name, industry, added_at) "
                 "VALUES ('000001','平安银行','银行','2026-10-09 10:00')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(wm, "_pool_trade_date", lambda: "2026-10-09")

    assert wm.remove_watchlist("600519") is True
    rows = _pool_rows(tmp_path / "watch.db")
    assert [r["symbol"] for r in rows] == ["000001"]   # pending 镜像删，in_progress 留

    assert wm.remove_watchlist("000001") is True       # in_progress 也删自选（主表照删）
    rows = _pool_rows(tmp_path / "watch.db")
    assert [r["symbol"] for r in rows] == ["000001"]   # 池行仍留（人工复盘成果）


def test_pool_mirror_does_not_overwrite_manual_priority(monkeypatch, tmp_path):
    """池里已有该票（手工添加过）→ 镜像 upsert 不覆盖人工 priority/status。"""
    _wire_db(monkeypatch, tmp_path)
    _reset_snapshot_cache()
    conn = sqlite3.connect(tmp_path / "watch.db")
    wm._ensure_table(conn)
    _ensure_pool_table(conn)
    conn.execute("INSERT INTO review_pool (review_date, symbol, name, priority, status) "
                 "VALUES ('2026-10-09','600519','贵州茅台','focus','pending')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(wm, "_batch_quotes", lambda codes: {
        "600519": {"f12": "600519", "f14": "贵州茅台", "f100": "白酒"}})
    monkeypatch.setattr(wm, "_pool_trade_date", lambda: "2026-10-09")
    wm.add_watchlist("600519")
    rows = _pool_rows(tmp_path / "watch.db")
    assert rows[0]["priority"] == "focus"    # 人工 focus 不被 watch 覆盖


# ---------------- 收盘全量同步（2026-10-09 方案A：存量自选每日收盘镜像入池） ----------------

def test_sync_all_to_pool_full_mirror(monkeypatch, tmp_path):
    """收盘全量同步：自选全表 upsert 进当日池（priority=watch，幂等）。"""
    _wire_db(monkeypatch, tmp_path)
    conn = sqlite3.connect(tmp_path / "watch.db")
    wm._ensure_table(conn)
    _ensure_pool_table(conn)
    conn.execute("INSERT INTO watchlist_stocks (code, name, industry, added_at) VALUES ('600519','贵州茅台','白酒','2026-10-09')")
    conn.execute("INSERT INTO watchlist_stocks (code, name, industry, added_at) VALUES ('000001','平安银行','银行','2026-10-09')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(wm, "_pool_trade_date", lambda: "2026-10-09")
    summary = wm.sync_all_to_pool()
    assert summary == {"date": "2026-10-09", "mirrored": 2}
    rows = _pool_rows(tmp_path / "watch.db")
    assert {(r["symbol"], r["priority"], r["status"]) for r in rows} == {
        ("600519", "watch", "pending"), ("000001", "watch", "pending")}

    # 幂等：重跑不重复不报错
    again = wm.sync_all_to_pool()
    assert again["mirrored"] == 2
    assert len(_pool_rows(tmp_path / "watch.db")) == 2


def test_sync_all_to_pool_keeps_manual_rows(monkeypatch, tmp_path):
    """全量同步不覆盖人工行（priority/status 保留），已删自选的旧镜像行不动。"""
    _wire_db(monkeypatch, tmp_path)
    conn = sqlite3.connect(tmp_path / "watch.db")
    wm._ensure_table(conn)
    _ensure_pool_table(conn)
    conn.execute("INSERT INTO watchlist_stocks (code, name, industry, added_at) VALUES ('600519','贵州茅台','白酒','2026-10-09')")
    conn.execute("INSERT INTO review_pool (review_date, symbol, name, priority, status) "
                 "VALUES ('2026-10-09','600519','贵州茅台','focus','in_progress')")   # 人工行
    conn.execute("INSERT INTO review_pool (review_date, symbol, name, priority, status) "
                 "VALUES ('2026-10-08','000002','万科A','watch','pending')")          # 昨日残留（无今日自选）
    conn.commit()
    conn.close()
    monkeypatch.setattr(wm, "_pool_trade_date", lambda: "2026-10-09")
    summary = wm.sync_all_to_pool()
    assert summary["mirrored"] == 1
    conn2 = sqlite3.connect(tmp_path / "watch.db")
    r = conn2.execute("SELECT priority, status FROM review_pool WHERE symbol='600519' AND review_date='2026-10-09'").fetchone()
    old = conn2.execute("SELECT COUNT(*) FROM review_pool WHERE symbol='000002'").fetchone()[0]
    conn2.close()
    assert tuple(r) == ("focus", "in_progress")   # 人工行原样
    assert old == 1                               # 昨日行不动


def test_sync_all_to_pool_empty_or_failure(monkeypatch, tmp_path):
    """自选空表 → mirrored=0；日历失败 → 返回 None（调度层跳过不记账）。"""
    _wire_db(monkeypatch, tmp_path)
    conn = sqlite3.connect(tmp_path / "watch.db")
    wm._ensure_table(conn)
    _ensure_pool_table(conn)
    conn.close()
    monkeypatch.setattr(wm, "_pool_trade_date", lambda: "2026-10-09")
    assert wm.sync_all_to_pool() == {"date": "2026-10-09", "mirrored": 0}

    monkeypatch.setattr(wm, "_pool_trade_date",
                        lambda: (_ for _ in ()).throw(RuntimeError("cal down")))
    assert wm.sync_all_to_pool() is None


# ---------------- 2026-12-15 拍板：盘口原子闸 + 首炸快报/二炸10-20s防抖/封单衰减确认 ----------------


def test_tencent_batch_quote_attaches_atomic_book_and_skips_second_orderbook_fetch(monkeypatch):
    """东财熔断兜底腾讯时，_batch_quotes_tencent 同帧解析五档盘口，_assemble_rows 直接复用，
    零二次调用 _safe_order_book，物理消除价格与五档跨秒撕裂。"""
    raw = (
        'v_sh600641="'
        + "~".join([
            "1", "先导基电", "600641", "33.21", "30.19", "29.77", "900000",
            "450000", "450000",
            "33.21", "211435", "33.20", "1000", "33.19", "500", "33.18", "300", "33.17", "200",
            "0.00", "0", "0.00", "0", "0.00", "0", "0.00", "0", "0.00", "0", "",
            "20261215141200", "3.02", "10.00", "33.21", "29.06",
            "33.21/900000/2834100000", "900000", "283410", "9.6", "40.0", "",
            "33.21", "29.06", "13.7", "309.06", "309.06", "5.0",
            "33.21", "27.17", "1.60",
        ])
        + '~";'
    )

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return raw.encode("gbk")

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _Resp())
    quotes = wm._batch_quotes_tencent(["600641"])
    tx_book = quotes["600641"]["_tx_book"]
    assert tx_book["bid1_price"] == 33.21
    assert tx_book["book_price"] == 33.21
    assert tx_book["ask_vol"] == 0
    assert tx_book["seal_amount"] == pytest.approx(33.21 * 211435 * 100)

    wm.reset_limit_alert_state()
    wm._seal_peaks.clear()
    wm._seal_day = ""
    wm._limit_prices.clear()
    wm._limit_day = ""
    orderbook_calls = {"n": 0}

    def fail_if_called(code):
        orderbook_calls["n"] += 1
        raise AssertionError("已有腾讯同帧盘口，不应二次请求 _safe_order_book")

    monkeypatch.setattr(wm, "_batch_quotes", lambda codes: quotes)
    monkeypatch.setattr(wm, "_safe_order_book", fail_if_called)
    monkeypatch.setattr(wm, "board_index", lambda: {})
    monkeypatch.setattr(wm, "board_fund_window_map", lambda: {})
    monkeypatch.setattr(wm, "flow_history", lambda code: [])
    monkeypatch.setattr(wm, "_line_sector_for", lambda name, today: None)
    monkeypatch.setattr(wm, "minute_flow_for", lambda code, today: {})
    monkeypatch.setattr(wm, "_sample_ths_mainnet_for_alerts", lambda payload, today: None)
    monkeypatch.setattr(wm, "_ths_mainnet_map", lambda today: {})

    payload = {"source_gaps": [], "is_trading_day": True, "in_session": True}
    meta = [{"code": "600641", "name": "先导基电", "industry": "半导体材料", "board_code": "", "added_at": None}]
    _, rows = wm._assemble_rows(meta, payload, "2026-12-15", "20261215", track_limit_alerts=True)
    assert orderbook_calls["n"] == 0
    assert rows[0]["seal_amount"] == pytest.approx(33.21 * 211435 * 100)
    assert any(s["key"] == "seal_up" for s in rows[0]["signals"])


def test_cross_frame_tear_blocks_fake_seal_decay_and_fake_zha_ban(monkeypatch):
    """600641 跨帧撕裂回归锁：
    1) quotes=33.21(封板) 但数秒后盘口已开板(bid1=33.11, ask_vol=500, 买一仅300万)
       → 严禁把普通买一冒充涨停封单误报 seal_decay；
    2) quotes=33.11(闪开) 但数秒后盘口已回封(book_price=33.21, bid1=33.21, ask_vol=0)
       → 不得误报 zha_ban。
    """
    wm.reset_limit_alert_state()
    wm._seal_peaks.clear()
    wm._seal_day = ""
    wm._limit_prices.clear()
    wm._limit_day = ""
    # 预先写入当日峰值 8.72 亿
    wm.record_seal("600641", 8.72e8, True, "2026-12-15")

    monkeypatch.setattr(wm, "board_index", lambda: {})
    monkeypatch.setattr(wm, "board_fund_window_map", lambda: {})
    monkeypatch.setattr(wm, "flow_history", lambda code: [])
    monkeypatch.setattr(wm, "_line_sector_for", lambda name, today: None)
    monkeypatch.setattr(wm, "minute_flow_for", lambda code, today: {})
    monkeypatch.setattr(wm, "_sample_ths_mainnet_for_alerts", lambda payload, today: None)
    monkeypatch.setattr(wm, "_ths_mainnet_map", lambda today: {})
    meta = [{"code": "600641", "name": "先导基电", "industry": "半导体材料", "board_code": "", "added_at": None}]

    # 场景 1：quotes 封板 33.21，但盘口已开板到 33.11
    monkeypatch.setattr(wm, "_batch_quotes", lambda codes: {
        "600641": {"f12": "600641", "f14": "先导基电", "f2": 33.21, "f3": 10.0, "f15": 33.21, "f62": 1e8},
    })
    monkeypatch.setattr(wm, "_safe_order_book", lambda code: {
        "bid_vol": 900.0, "ask_vol": 500.0, "bid1_price": 33.11, "book_price": 33.11,
        "limit_up": 33.21, "limit_down": 27.17, "avg_price": 31.49,
        "seal_amount": 33.11 * 900 * 100,
    })
    _, rows = wm._assemble_rows(
        meta, {"source_gaps": [], "is_trading_day": True, "in_session": True},
        "2026-12-15", "20261215", track_limit_alerts=True,
    )
    assert rows[0]["seal_amount"] is None
    assert "seal_shrink_pct" not in rows[0]
    assert "seal_decay" not in [s["key"] for s in rows[0]["signals"]]

    # 场景 2：quotes 开板 33.11，但盘口已回封 33.21 (ask_vol=0)
    monkeypatch.setattr(wm, "_batch_quotes", lambda codes: {
        "600641": {"f12": "600641", "f14": "先导基电", "f2": 33.11, "f3": 9.67, "f15": 33.21, "f62": 1e8},
    })
    monkeypatch.setattr(wm, "_safe_order_book", lambda code: {
        "bid_vol": 210000.0, "ask_vol": 0.0, "bid1_price": 33.21, "book_price": 33.21,
        "limit_up": 33.21, "limit_down": 27.17, "avg_price": 31.49,
        "seal_amount": 7.0e8,
    })
    _, rows2 = wm._assemble_rows(
        meta, {"source_gaps": [], "is_trading_day": True, "in_session": True},
        "2026-12-15", "20261215", track_limit_alerts=True,
    )
    assert "zha_ban" not in [s["key"] for s in rows2[0]["signals"]]


def test_limit_alert_state_first_break_fast_second_break_needs_10s_confirm():
    """2026-12-15 拍板：同股首炸 0 延迟秒报；回封后二炸 6 秒闪开过滤；二炸持续 ≥10s 才确认；
    二炸单帧急砸 ≥1.5% 或破均价走核按钮快轨直出；封单衰减持续 ≥10s 才确认。"""
    wm.reset_limit_alert_state()
    try:
        # 1) 14:03 首次炸板（broken_episodes == 0）→ 0 延迟立即确认
        st1 = wm.evaluate_limit_alert_state(
            "600641", "2026-12-15",
            is_sealed=False, is_zha_ban=True, price=32.86, limit_up=33.21,
            avg_dev_pct=4.5, seal_shrink_pct=None, now_mono=100.0,
        )
        assert st1["zha_ban_confirmed"] is True
        assert st1["zha_ban_episode"] == 1
        sigs1 = wm.compute_signals({
            "price": 32.86, "high": 33.21, "limit_up": 33.21, **st1,
        })
        zb1 = next(s for s in sigs1 if s["key"] == "zha_ban")
        assert "现价32.86" in zb1["detail"] and "第2次" not in zb1["detail"]

        # 2) 14:04 回封，刚回封封单爬坡单帧缩水 60% → seal_decay 不应单帧秒报
        st_reseal = wm.evaluate_limit_alert_state(
            "600641", "2026-12-15",
            is_sealed=True, is_zha_ban=False, price=33.21, limit_up=33.21,
            avg_dev_pct=5.4, seal_shrink_pct=60.0, now_mono=160.0,
        )
        assert st_reseal["zha_ban_confirmed"] is False
        assert st_reseal["seal_decay_confirmed"] is False

        # 8 秒后封单补回（缩水 18% < 40%）→ 清除 pending，零误报
        st_rebuilt = wm.evaluate_limit_alert_state(
            "600641", "2026-12-15",
            is_sealed=True, is_zha_ban=False, price=33.21, limit_up=33.21,
            avg_dev_pct=5.4, seal_shrink_pct=18.0, now_mono=168.0,
        )
        assert st_rebuilt["seal_decay_confirmed"] is False

        # 3) 14:10:41 二次 6 秒闪炸（33.11 仅距板 -0.3%，均差为正）→ 首帧暂抑
        st_flash = wm.evaluate_limit_alert_state(
            "600641", "2026-12-15",
            is_sealed=False, is_zha_ban=True, price=33.11, limit_up=33.21,
            avg_dev_pct=5.1, seal_shrink_pct=None, now_mono=500.0,
        )
        assert st_flash["zha_ban_confirmed"] is False

        # 6 秒后（t=506）已秒回封 → pending 清除，全程零误报
        st_flash_end = wm.evaluate_limit_alert_state(
            "600641", "2026-12-15",
            is_sealed=True, is_zha_ban=False, price=33.21, limit_up=33.21,
            avg_dev_pct=5.4, seal_shrink_pct=20.0, now_mono=506.0,
        )
        assert st_flash_end["zha_ban_confirmed"] is False

        # 4) 二次持续炸板：t=530 首帧不报，t=538 (8s < 10s) 仍不报，t=541 (11s >= 10s) 正式确认
        assert wm.evaluate_limit_alert_state(
            "600641", "2026-12-15",
            is_sealed=False, is_zha_ban=True, price=33.12, limit_up=33.21,
            avg_dev_pct=5.1, seal_shrink_pct=None, now_mono=530.0,
        )["zha_ban_confirmed"] is False
        assert wm.evaluate_limit_alert_state(
            "600641", "2026-12-15",
            is_sealed=False, is_zha_ban=True, price=33.08, limit_up=33.21,
            avg_dev_pct=5.0, seal_shrink_pct=None, now_mono=538.0,
        )["zha_ban_confirmed"] is False
        st_confirmed = wm.evaluate_limit_alert_state(
            "600641", "2026-12-15",
            is_sealed=False, is_zha_ban=True, price=33.05, limit_up=33.21,
            avg_dev_pct=4.9, seal_shrink_pct=None, now_mono=541.0,
        )
        assert st_confirmed["zha_ban_confirmed"] is True
        assert st_confirmed["zha_ban_episode"] == 2
        sigs2 = wm.compute_signals({
            "price": 33.05, "high": 33.21, "limit_up": 33.21, **st_confirmed,
        })
        zb2 = next(s for s in sigs2 if s["key"] == "zha_ban")
        assert "第2次" in zb2["detail"] and "现价33.05" in zb2["detail"]

        # 5) 回封后三炸直接核按钮砸深 ≥1.5% → 快轨直出不等 10s
        wm.evaluate_limit_alert_state(
            "600641", "2026-12-15",
            is_sealed=True, is_zha_ban=False, price=33.21, limit_up=33.21,
            avg_dev_pct=5.4, seal_shrink_pct=15.0, now_mono=600.0,
        )
        st_nuke = wm.evaluate_limit_alert_state(
            "600641", "2026-12-15",
            is_sealed=False, is_zha_ban=True, price=32.60, limit_up=33.21,
            avg_dev_pct=3.5, seal_shrink_pct=None, now_mono=620.0,
        )
        assert st_nuke["zha_ban_confirmed"] is True
        assert st_nuke["zha_ban_episode"] == 3

        # 6) 封单持续衰减 ≥10s 才确认，detail 带峰值→现值
        wm.evaluate_limit_alert_state(
            "600641", "2026-12-15",
            is_sealed=True, is_zha_ban=False, price=33.21, limit_up=33.21,
            avg_dev_pct=5.4, seal_shrink_pct=63.0, now_mono=700.0,
        )
        st_decay_ok = wm.evaluate_limit_alert_state(
            "600641", "2026-12-15",
            is_sealed=True, is_zha_ban=False, price=33.21, limit_up=33.21,
            avg_dev_pct=5.4, seal_shrink_pct=63.0, now_mono=711.0,
        )
        assert st_decay_ok["seal_decay_confirmed"] is True
        sigs_decay = wm.compute_signals({
            "price": 33.21, "high": 33.21, "limit_up": 33.21,
            "seal_amount": 3.2e8, "seal_peak_yi": 8.72, "seal_shrink_pct": 63.0,
            **st_decay_ok,
        })
        sd = next(s for s in sigs_decay if s["key"] == "seal_decay")
        assert sd["detail"] == "峰值8.7亿→3.2亿(-63%)"

        # 7) 跨日清零：次日再次首炸恢复 0 延迟快报
        st_next_day = wm.evaluate_limit_alert_state(
            "600641", "2026-12-16",
            is_sealed=False, is_zha_ban=True, price=36.40, limit_up=36.53,
            avg_dev_pct=3.0, seal_shrink_pct=None, now_mono=800.0,
        )
        assert st_next_day["zha_ban_confirmed"] is True
        assert st_next_day["zha_ban_episode"] == 1
    finally:
        wm.reset_limit_alert_state()


def test_hydrate_broken_episodes_survives_restart(monkeypatch, tmp_path):
    """盘中重启后从 market_limit_snapshots 水化当日已炸板集，防止二炸被重置成首炸秒报。"""
    _wire_db(monkeypatch, tmp_path)
    wm.reset_limit_alert_state()
    conn = sqlite3.connect(tmp_path / "watch.db")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS market_limit_snapshots "
        "(trade_date TEXT, bucket_ts TEXT, direction TEXT, symbols TEXT)"
    )
    conn.execute(
        "INSERT INTO market_limit_snapshots (trade_date, bucket_ts, direction, symbols) "
        "VALUES ('2026-12-15', '2026-12-15 14:00', 'broken', '[\"600641.SH\"]')"
    )
    conn.commit()
    conn.close()
    try:
        wm.hydrate_broken_episodes("2026-12-15")
        # 重启后 600641 闪炸仅距板 -0.3% → 应识别为二炸进入 10s 确认，不得首帧秒报
        st = wm.evaluate_limit_alert_state(
            "600641", "2026-12-15",
            is_sealed=False, is_zha_ban=True, price=33.11, limit_up=33.21,
            avg_dev_pct=5.1, seal_shrink_pct=None, now_mono=100.0,
        )
        assert st["zha_ban_confirmed"] is False
        # 未曾炸过的票（300570）首炸仍 0 延迟秒报
        st_fresh = wm.evaluate_limit_alert_state(
            "300570", "2026-12-15",
            is_sealed=False, is_zha_ban=True, price=140.0, limit_up=140.5,
            avg_dev_pct=4.0, seal_shrink_pct=None, now_mono=100.0,
        )
        assert st_fresh["zha_ban_confirmed"] is True
        assert st_fresh["zha_ban_episode"] == 1
    finally:
        wm.reset_limit_alert_state()
