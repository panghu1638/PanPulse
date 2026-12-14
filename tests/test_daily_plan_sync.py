# -*- coding: utf-8 -*-
"""跨日作战计划唯一真源 & Plan A/B1/B2/C 状态机回放单测（2026-12-14 Shape B）。

覆盖正负向外部行为契约（Zee 原理 5）：
1. 2026-12-14 09:25 真实盘面回放：
   - 解析真实 battle_plan.md + leader_pool.md，10 只计划股全部补齐 6 位代码（含无括号代码的国光电器 002045）；
   - 正向：0 只「竞价未见」，准确判出 4 只一字买不到 + 2 只证伪（冰山冷热/东信和平）+ 4 只可跟承接，自动激活 `plan_b1`（一字堵死换身位 + 工作台试错方向 电力/汽车零部件）；
   - 负向：`avoid_codes` 必须包含 `002642`（荣联科技·转弱边缘）与 `301252`（同星科技·图形破坏组）等硬回避标的。
2. 2026-12-14 10:30 炸板率 36.5% > 35% 或判词防守 → 强制切 `plan_c`（防守收缩）。
3. 核心总龙头开盘证伪 → 强制切 `plan_b2`（核心证伪降档切新）。
4. 盘后自比闸：plan_date >= trade_date 返回 `awaiting_next_day` / `pre_open`，严禁拿昨日收盘自比。
5. 只读纯净：`build_daily_plan_sync(persist_shadow=False)` 严禁写 `daily_plan_route_ledger`；显式 `persist_shadow=True` 才幂等写台账。
6. `#31 贴线·核心低吸` MA5 防守价破位自动告警。
"""
from __future__ import annotations

import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import daily_plan_sync as dps

_CN_TZ = ZoneInfo("Asia/Shanghai")

SAMPLE_BATTLE_MD_1213 = """# 作战计划｜2026-12-11（周日深度复盘版·含周末增量）
生成：2026-12-13 22:00 ｜ 适用交易日：周一 2026-12-14

## 模块一④ 明日三方向、三核心标的、三风险信号
- 方向一：大消费前排晋级战
- 方向二：华为昇腾/DeepSeek低位卡位
- 方向三：AI端侧与机器人低位潜伏
- 核心标的：西安饮食（总龙头6板）、冰山冷热（弱转强三板）、浙大网新（DeepSeek+昇腾）。
- 风险信号：①西安饮食一字开板巨量分歧；②华为链反抽一日游；③炸板率回升破30%。

## 模块十二、次日交易计划（周一 2026-12-14）

**①重点观察清单（优先级排序）：**
1. 西安饮食（000721）｜扩内需+餐饮｜5板｜总龙头6板一致性考验
2. 浙大网新（600797）｜DeepSeek+华为昇腾｜2板｜新方向卡位龙
3. 冰山冷热（000530）｜无人零售｜2板｜三席位合力弱转强
4. 峨眉山Ａ（000888）｜旅游文旅｜3板｜中军缩量一致
5. 华新精科（603370）｜机器人电机｜3板｜具身智能催化
6. 东信和平（002017）｜通信卡位龙｜3板｜独立逻辑
7. 九安医疗（002432）｜医疗器械｜首板｜大资金秒板
8. 国光电器｜小米AI眼镜Pro端侧卡位｜首板｜尾盘板
9. 杭钢股份（600126）｜DeepSeek+浙江国资｜首板｜热榜第十
10. 电科网安（002268）｜量子网安｜8连阳未涨停｜回踩22.5承接

**②接力备选分类：**
- 首板：九安医疗

**③触发条件：**
- 竞价：西安饮食高开0~3%且竞价成交过亿＝分歧可控可试错；一字顶死不追；低开翻绿＝消费退潮警报。浙大网新高开3%以内放量承接＝可试错。冰山冷热高开2%~5%放量弱转强确认。峨眉山Ａ/东信和平高开3%以上封单过亿＝晋级预期。

**④风险信号与回避清单：**
- 回避清单：拓维信息、东方海洋、慧博云通、盛合晶微、常山北明（图形破坏，反抽不接力）、会稽山（断板转弱）、四川长虹。
"""

SAMPLE_LEADER_MD_1213 = """# 龙头趋势池｜2026-12-11（周日深度复盘版）

| 代码 | 名称 | 入选 | 15日涨幅% | 今收涨幅% | 图形判断 | 关键支撑（推断） | 接力结论 |
|---|---|---|---|---|---|---|---|
| 000721 | 西安饮食 | A | 73.4 | +9.99 | 缩量一字主升 | 8.3 | 重点接力 |
| 002268 | 电科网安 | A | 108.7 | +5.04 | 8连阳主升 | 22.5 | 观察 |
| 002642 | 荣联科技 | A | 95.9 | +1.5 | 高位整理转弱 | 13.5 | 观察（转弱边缘） |

**图形破坏组（回避，不列入梯队）：** 常山北明（放量124亿破位）、慧博云通（-13.26%巨阴破位）、东方海洋（跌停）、盛合晶微、同星科技、格尔软件。周末昇腾利好不接力。

| 名称 | 总分 | 结论 |
|---|---|---|
| 西安饮食 | 88 | 重点接力 |
| 宁波东力/荣联科技 | 58 | 观察（荣联转弱边缘） |
| 同星科技/证通电子 | 52 | 回避 |

**接力结论汇总：** 重点接力＝西安饮食（分歧买点）；重点候选＝长虹美菱、东信和平、电科网安、北特科技；回避＝图形破坏组（常山北明、慧博云通、东方海洋、盛合晶微）。
"""


def _make_test_db(tmp_path: Path):
    db_file = tmp_path / "plan_sync.db"

    def _conn():
        c = sqlite3.connect(db_file)
        c.row_factory = sqlite3.Row
        return c

    with _conn() as conn:
        dps.ensure_tables(conn)
        conn.execute("CREATE TABLE screeners (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute(
            "CREATE TABLE screener_picks ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, screener_id INTEGER, pick_date TEXT, "
            "symbol TEXT, name TEXT, sector TEXT, entry_close REAL, note TEXT, risk_level TEXT)"
        )
        conn.execute("CREATE TABLE watchlist_stocks (code TEXT PRIMARY KEY, name TEXT, industry TEXT, added_at TEXT)")
        conn.execute("CREATE TABLE market_pulse_history (trade_date TEXT PRIMARY KEY, posture TEXT, posture_class TEXT)")
        conn.execute("CREATE TABLE market_limit_snapshots (trade_date TEXT, direction TEXT, bucket_ts TEXT, total INTEGER, symbols TEXT)")
        conn.execute("CREATE TABLE market_sector_snapshots (trade_date TEXT, source TEXT, snapshot_key TEXT, payload TEXT)")

        conn.execute("INSERT INTO screeners VALUES (31, '贴线·核心低吸'), (19, '一进二·换手首板')")
        conn.execute(
            "INSERT INTO screener_picks (screener_id, pick_date, symbol, name, sector, entry_close, note, risk_level) VALUES "
            "(31, '2026-12-11', '300251', '光线传媒', 'DeepSeek概念', 11.38, 'MA5(前复权)防守10.86(距+4.8%)·主力+0.99亿', '贴线低吸'),"
            "(31, '2026-12-11', '000070', '特发信息', '物联网', 12.63, 'MA5(前复权)防守12.10(距+4.3%)·主力+1.13亿', '贴线低吸'),"
            "(31, '2026-12-11', '300133', '华策影视', 'DeepSeek概念', 7.84, 'MA5(前复权)防守7.69(距+2.0%)·主力+0.35亿', '贴线低吸'),"
            "(19, '2026-12-11', '601086', '国芳集团', 'IP经济', 11.35, '首10:36/末13:44/开1次', '换手首板'),"
            "(19, '2026-12-11', '002045', '国光电器', '消费电子', 9.55, '尾盘板', ''),"
            "(19, '2026-12-11', '301252', '同星科技', '通用设备', 50.06, '样本', ''),"
            "(19, '2026-12-11', '000158', '常山北明', '华为概念', 22.0, '样本', '')"
        )
        conn.execute(
            "INSERT INTO watchlist_stocks VALUES ('601398', '工商银行', '银行', '2026-12-09')"
        )
        conn.execute(
            "INSERT INTO market_pulse_history VALUES ('2026-12-11', '前排试错', 'trial')"
        )
        conn.commit()
    return _conn


def _replay_quotes_1214_0925(_codes: list[str]) -> dict[str, dict]:
    """2026-12-14 09:25 真实开盘价与 09:40 实盘快照回放。"""
    return {
        "000721": {"code": "000721", "name": "西安饮食", "price": 10.05, "open": 10.05, "prev_close": 9.14, "open_pct": 9.96, "pct_chg": 9.96, "amount_yi": 1.54},
        "600797": {"code": "600797", "name": "浙大网新", "price": 8.94, "open": 8.94, "prev_close": 8.13, "open_pct": 9.96, "pct_chg": 9.96, "amount_yi": 1.27},
        "000530": {"code": "000530", "name": "冰山冷热", "price": 12.76, "open": 12.81, "prev_close": 12.89, "open_pct": -0.62, "pct_chg": -1.01, "amount_yi": 8.2},
        "000888": {"code": "000888", "name": "峨眉山Ａ", "price": 15.10, "open": 14.78, "prev_close": 14.42, "open_pct": 2.50, "pct_chg": 4.72, "amount_yi": 5.3},
        "603370": {"code": "603370", "name": "华新精科", "price": 33.25, "open": 32.47, "prev_close": 30.23, "open_pct": 7.41, "pct_chg": 9.99, "amount_yi": 1.42},
        "002017": {"code": "002017", "name": "东信和平", "price": 16.53, "open": 17.07, "prev_close": 17.38, "open_pct": -1.78, "pct_chg": -4.89, "amount_yi": 4.1},
        "002432": {"code": "002432", "name": "九安医疗", "price": 60.51, "open": 60.51, "prev_close": 55.01, "open_pct": 10.00, "pct_chg": 10.00, "amount_yi": 1.92},
        "002045": {"code": "002045", "name": "国光电器", "price": 9.87, "open": 9.87, "prev_close": 9.55, "open_pct": 3.35, "pct_chg": 3.35, "amount_yi": 2.1},
        "600126": {"code": "600126", "name": "杭钢股份", "price": 6.51, "open": 6.51, "prev_close": 5.92, "open_pct": 9.97, "pct_chg": 9.97, "amount_yi": 1.49},
        "002268": {"code": "002268", "name": "电科网安", "price": 25.27, "open": 24.96, "prev_close": 24.58, "open_pct": 1.55, "pct_chg": 2.81, "amount_yi": 6.5},
        # #31 贴线低吸：光线传媒守住 MA5(10.86)，特发信息跌破 MA5(12.10) 测试告警
        "300251": {"code": "300251", "name": "光线传媒", "price": 11.15, "open": 11.30, "prev_close": 11.38, "open_pct": -0.70, "pct_chg": -2.02, "amount_yi": 3.2},
        "000070": {"code": "000070", "name": "特发信息", "price": 11.98, "open": 12.58, "prev_close": 12.63, "open_pct": -0.40, "pct_chg": -5.15, "amount_yi": 2.1},
        "300133": {"code": "300133", "name": "华策影视", "price": 7.80, "open": 7.95, "prev_close": 7.84, "open_pct": 1.40, "pct_chg": -0.51, "amount_yi": 1.8},
        "002642": {"code": "002642", "name": "荣联科技", "price": 12.90, "open": 15.10, "prev_close": 14.22, "open_pct": 6.19, "pct_chg": -9.28, "amount_yi": 26.6},
        "301252": {"code": "301252", "name": "同星科技", "price": 51.50, "open": 57.20, "prev_close": 50.06, "open_pct": 14.27, "pct_chg": 2.88, "amount_yi": 6.3},
    }


def test_replay_2026_12_14_0925_positive_and_negative(tmp_path):
    conn_factory = _make_test_db(tmp_path)
    fake_bp = {
        "trade_date": "2026-12-11",
        "market": {"posture": "前排试错", "posture_class": "trial", "phase_label": "修复", "title": "接力抱团 · 只做核心"},
        "mainline_count": 0,
        "targets": [
            {"sector": "电力", "board_code": "BK0428", "exec_tier_label": "试错", "decision_label": "主动回流", "direct_score": 68.0},
            {"sector": "汽车零部件", "board_code": "BK0481", "exec_tier_label": "试错", "decision_label": "轮动强势", "direct_score": 62.0},
        ],
    }

    with mock.patch("battle_plan.get_battle_plan", return_value=fake_bp):
        saved = dps.save_daily_plan(
            {
                "plan_date": "2026-12-11",
                "target_trade_date": "2026-12-14",
                "battle_md": SAMPLE_BATTLE_MD_1213,
                "leader_md": SAMPLE_LEADER_MD_1213,
            },
            conn_factory=conn_factory,
        )

    assert saved["ok"] is True
    assert saved["plan_a_count"] == 10
    # 含无括号代码的国光电器(002045)必须自动补齐 10/10 编码
    assert saved["plan_a_coded_count"] == 10
    assert saved["gpgzt_battle_targets"] == 2
    assert saved["screener_ma5_count"] == 3

    res = dps.build_daily_plan_sync(
        date="2026-12-14",
        moment="0925",
        now=datetime(2026, 12, 14, 9, 26, tzinfo=_CN_TZ),
        conn_factory=conn_factory,
        quote_fetcher=_replay_quotes_1214_0925,
        env_override={"posture_class": "trial", "broken_rate": 0.13, "limit_down": 2, "main_net_yi": 133.0, "main_tier": None},
        linkage_override=[{"sector": "电力", "plan_state": "扩散", "live_pct": 2.15, "verdict": "fulfilled"}],
        persist_shadow=False,
    )

    # 正向验收：0 只行情缺档（「竞价未见」清零）
    assert res["status"] == "ok"
    assert res["plan_a"]["counts"]["quote_missing"] == 0
    assert res["plan_a"]["counts"]["one_word_blocked"] == 4
    assert res["plan_a"]["counts"]["invalidated"] == 2
    assert res["plan_a"]["counts"]["triggered"] == 3
    assert res["plan_a"]["counts"]["watching"] == 1

    by_name = {s["name"]: s for s in res["plan_a"]["stocks"]}
    assert by_name["西安饮食"]["state"] == "one_word_blocked"
    assert by_name["浙大网新"]["state"] == "one_word_blocked"
    assert by_name["冰山冷热"]["state"] == "invalidated"
    assert by_name["东信和平"]["state"] == "invalidated"
    # 峨眉山Ａ预设「高开3%以上」，09:25 开+2.50%未达门槛且未封板→区间外观察(watching)，但保留在 Plan B1 候选与同步盯单
    assert by_name["峨眉山Ａ"]["state"] == "watching"
    assert by_name["国光电器"]["code"] == "002045"

    # 自动激活 Plan B1（一字堵死换身位 + 工作台试错方向 电力/汽车零部件）
    assert res["route"]["code"] == "plan_b1"
    actions_joined = " ".join(res["route"]["next_actions"])
    assert "峨眉山Ａ" in actions_joined
    assert "电力" in actions_joined
    assert "汽车零部件" in actions_joined

    # 负向硬拦截验收：荣联科技(002642) 与 同星科技(301252) 必须在硬回避黑名单中
    assert "002642" in res["avoid_codes"]
    assert "301252" in res["avoid_codes"]
    assert "000158" in res["avoid_codes"]
    # 严防回归：重点候选（电科网安/东信和平/北特科技）与同分合并行（宁波东力）绝不能误入回避黑名单
    assert "002268" not in res["avoid_codes"]
    assert "002017" not in res["avoid_codes"]
    assert "603009" not in res["avoid_codes"]
    assert "002164" not in res["avoid_codes"]
    # 且不进入一键同步盯单名单
    assert "002642" not in res["watch_sync_codes"]
    assert "301252" not in res["watch_sync_codes"]
    assert "000530" not in res["watch_sync_codes"]  # 冰山冷热已证伪不进推荐同步
    assert "000888" in res["watch_sync_codes"]
    assert "002268" in res["watch_sync_codes"]

    # #31 MA5 防守监测：特发信息(11.98 < 12.10) 破 MA5，光线传媒(11.15 >= 10.86) 守住 MA5
    ma5_map = {m["code"]: m for m in res["plan_b"]["screener_ma5_picks"]}
    assert ma5_map["000070"]["ma5_broken"] is True
    assert ma5_map["300251"]["ma5_broken"] is False

    # 纯只读契约：persist_shadow=False 时台账表必须为 0 行
    with conn_factory() as conn:
        assert conn.execute("SELECT COUNT(*) FROM daily_plan_route_ledger").fetchone()[0] == 0


def test_plan_c_triggers_on_broken_rate_or_defend_posture(tmp_path):
    conn_factory = _make_test_db(tmp_path)
    with mock.patch("battle_plan.get_battle_plan", return_value={}):
        dps.save_daily_plan(
            {"plan_date": "2026-12-11", "target_trade_date": "2026-12-14", "battle_md": SAMPLE_BATTLE_MD_1213, "leader_md": SAMPLE_LEADER_MD_1213},
            conn_factory=conn_factory,
        )

    # 模拟今天 10:30 炸板率 36.5% > 35%
    res = dps.build_daily_plan_sync(
        date="2026-12-14",
        moment="1030",
        conn_factory=conn_factory,
        quote_fetcher=_replay_quotes_1214_0925,
        env_override={"posture_class": "trial", "broken_rate": 0.365, "limit_down": 3, "main_net_yi": 144.2, "main_tier": None},
        linkage_override=[],
        persist_shadow=True,
    )
    assert res["route"]["code"] == "plan_c"
    assert res["plan_c"]["triggered"] is True
    assert any("炸板率" in r for r in res["route"]["reasons"])

    # persist_shadow=True 时应写入 1 行 shadow 台账
    with conn_factory() as conn:
        row = conn.execute("SELECT route_code, one_word_count FROM daily_plan_route_ledger WHERE trade_date='2026-12-14' AND moment='1030'").fetchone()
        assert row is not None
        assert row["route_code"] == "plan_c"
        assert row["one_word_count"] == 4


def test_plan_b2_triggers_when_top_leader_invalidated_and_no_self_compare(tmp_path):
    conn_factory = _make_test_db(tmp_path)
    with mock.patch("battle_plan.get_battle_plan", return_value={}):
        dps.save_daily_plan(
            {"plan_date": "2026-12-11", "target_trade_date": "2026-12-14", "battle_md": SAMPLE_BATTLE_MD_1213},
            conn_factory=conn_factory,
        )

    # 1. 同日盘后不自比
    same_day = dps.build_daily_plan_sync(
        date="2026-12-11",
        conn_factory=conn_factory,
        quote_fetcher=lambda _: (_ for _ in ()).throw(AssertionError("should not fetch live quotes on same day")),
    )
    assert same_day["status"] == "awaiting_next_day"
    assert same_day["route"]["code"] == "pre_open"

    # 2. 次日总龙头西安饮食低开翻绿证伪 → 强制切 Plan B2
    q_dead = dict(_replay_quotes_1214_0925([]))
    q_dead["000721"] = {"code": "000721", "name": "西安饮食", "price": 8.95, "open": 9.00, "prev_close": 9.14, "open_pct": -1.53, "pct_chg": -2.08, "amount_yi": 6.1}
    res_b2 = dps.build_daily_plan_sync(
        date="2026-12-14",
        conn_factory=conn_factory,
        quote_fetcher=lambda _: q_dead,
        env_override={"posture_class": "trial", "broken_rate": 0.15, "limit_down": 1},
        linkage_override=[{"sector": "电力", "plan_state": "扩散", "live_pct": 2.4, "verdict": "fulfilled"}],
    )
    assert res_b2["route"]["code"] == "plan_b2"
    assert "电力" in " ".join(res_b2["route"]["next_actions"])


def test_active_plan_stock_names_excludes_watchlist_and_keeps_plan_and_ma5(tmp_path):
    conn_factory = _make_test_db(tmp_path)
    with mock.patch("battle_plan.get_battle_plan", return_value={}):
        dps.save_daily_plan(
            {"plan_date": "2026-12-11", "target_trade_date": "2026-12-14", "battle_md": SAMPLE_BATTLE_MD_1213},
            conn_factory=conn_factory,
        )
    names = dps.get_active_plan_stock_names("2026-12-14", conn_factory=conn_factory)
    assert "工商银行" not in names  # 工作台盘中盯单(watchlist_stocks)不暴露给 OpenClaw
    assert "西安饮食" in names
    assert "光线传媒" in names


def test_live_env_reads_limit_totals_and_super_plus_large_net(tmp_path):
    conn_factory = _make_test_db(tmp_path)
    with conn_factory() as conn:
        conn.execute(
            "INSERT INTO market_limit_snapshots VALUES "
            "('2026-12-14', 'up', '2026-12-14 11:30', 48, '[]'),"
            "('2026-12-14', 'broken', '2026-12-14 11:30', 30, '[]'),"
            "('2026-12-14', 'down', '2026-12-14 11:30', 4, '[]')"
        )
        conn.execute(
            "INSERT INTO market_sector_snapshots VALUES "
            "('2026-12-14', 'eastmoney_sector_fund_flow', '2026-12-14 11:30', ?)",
            ('{"stock_level":{"market":{"super_large_net_yi":73.04,"large_net_yi":49.69}}}',),
        )
        conn.commit()
        env = dps._load_live_env_signals(conn, "2026-12-14", "2026-12-11")
    assert env["limit_up"] == 48
    assert env["limit_down"] == 4
    assert env["broken_rate"] == round(30 / 78, 3)
    assert env["main_net_yi"] == 122.73
    assert env["main_tier"] is None


def test_sunday_plan_date_merges_friday_context_and_db_without_posture_col_triggers_plan_c(tmp_path):
    """回归 Pi P1-1 & P1-2：db.py 真实表结构无 posture 列且周日 plan_date 须对齐周五收盘档。"""
    db_file = tmp_path / "sunday.db"

    def _conn():
        c = sqlite3.connect(db_file)
        c.row_factory = sqlite3.Row
        return c

    with _conn() as conn:
        dps.ensure_tables(conn)
        conn.execute("CREATE TABLE screeners (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute(
            "CREATE TABLE screener_picks ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, screener_id INTEGER, pick_date TEXT, "
            "symbol TEXT, name TEXT, sector TEXT, entry_close REAL, note TEXT, risk_level TEXT)"
        )
        conn.execute("CREATE TABLE watchlist_stocks (code TEXT PRIMARY KEY, name TEXT, industry TEXT, added_at TEXT)")
        # 严格还原 db.py 建表列（无 posture 列，只有 posture_class / plan_label）
        conn.execute("CREATE TABLE market_pulse_history (trade_date TEXT PRIMARY KEY, plan_label TEXT, posture_class TEXT)")
        conn.execute("INSERT INTO screeners VALUES (31, '贴线·核心低吸')")
        conn.execute(
            "INSERT INTO screener_picks (screener_id, pick_date, symbol, name, sector, entry_close, note, risk_level) "
            "VALUES (31, '2026-12-11', '300251', '光线传媒', 'DeepSeek概念', 11.38, 'MA5(前复权)防守10.86', '贴线低吸')"
        )
        conn.execute("INSERT INTO market_pulse_history VALUES ('2026-12-11', '禁止新开仓', 'defend')")
        conn.commit()

    fake_bp = {
        "trade_date": "2026-12-11",
        "market": {"posture": "防守等待", "posture_class": "defend"},
        "mainline_count": 0,
        "targets": [{"sector": "电力", "board_code": "BK0428", "exec_tier_label": "试错", "decision_label": "主动回流", "direct_score": 70.0}],
    }
    with mock.patch("battle_plan.get_battle_plan", return_value=fake_bp):
        saved = dps.save_daily_plan(
            {"plan_date": "2026-12-13", "target_trade_date": "2026-12-14", "battle_md": SAMPLE_BATTLE_MD_1213},
            conn_factory=_conn,
        )
    # 周日 plan_date=12-13 必须成功合并周五 12-11 的 battle_targets 与 #31 贴线
    assert saved["gpgzt_battle_targets"] == 1
    assert saved["screener_ma5_count"] == 1

    # 无 env_override：必须从无 posture 列的 market_pulse_history 读出 defend 并切 Plan C
    res = dps.build_daily_plan_sync(
        date="2026-12-14",
        conn_factory=_conn,
        quote_fetcher=_replay_quotes_1214_0925,
        linkage_override=[],
    )
    assert res["env"]["posture_class"] == "defend"
    assert res["route"]["code"] == "plan_c"


def test_expired_plan_fail_closed_and_explicit_open_range_not_bypassed(tmp_path):
    """回归 Pi P2-5/P2-6/P2-7：过期计划 fail-closed、显式高开区间不被绕过、None 字段不抛 TypeError。"""
    conn_factory = _make_test_db(tmp_path)
    with mock.patch("battle_plan.get_battle_plan", return_value={}):
        dps.save_daily_plan(
            {"plan_date": "2026-12-11", "target_trade_date": "2026-12-14", "battle_md": SAMPLE_BATTLE_MD_1213},
            conn_factory=conn_factory,
        )

    # 1. 已过目标日（12-16 查 12-14 计划）必须 fail-closed 返回 no_plan
    expired = dps.build_daily_plan_sync(date="2026-12-16", conn_factory=conn_factory, quote_fetcher=lambda _: {})
    assert expired["status"] == "no_plan"
    assert expired["avoid_codes"] == []

    # 2. 显式高开区间（浙大网新高开 3% 以内）开 +7.5% 不得误标 triggered；None pct/main_net 不崩溃
    q_edge = dict(_replay_quotes_1214_0925([]))
    q_edge["600797"] = {"code": "600797", "name": "浙大网新", "price": 8.74, "open": 8.74, "prev_close": 8.13, "open_pct": 7.50, "pct_chg": 7.50, "amount_yi": 2.0}
    q_edge["300251"] = {"code": "300251", "name": "光线传媒", "price": 11.15, "open": 11.15, "prev_close": 11.38, "open_pct": -2.02, "pct_chg": None, "amount_yi": 1.0}
    res = dps.build_daily_plan_sync(
        date="2026-12-14",
        conn_factory=conn_factory,
        quote_fetcher=lambda _: q_edge,
        env_override={"posture_class": "trial", "main_tier": "L3", "main_net_yi": None},
        linkage_override=[],
    )
    by_name = {s["name"]: s for s in res["plan_a"]["stocks"]}
    assert by_name["浙大网新"]["state"] == "watching"
    assert by_name["浙大网新"]["state_label"] == "区间外观察"
    assert res["route"]["code"] == "plan_c"
    assert any("主力触L3" in r for r in res["route"]["reasons"])
