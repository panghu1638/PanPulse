"""服务端买入闸（2026-11-03 护栏补强建议1）。

复盘保存（POST 新建 / PUT 修改）在下单动作是买入或加仓时，明日权限、
退潮相位、账户风险闸门全部由服务端自取，不再信任请求体的
tomorrow_permission——前端不传或伪造都拦得住；行情取不到时 fail-closed
一律拦下买入/加仓。非买入动作不触发任何行情调用（保存不变慢）。
"""
import re
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from fastapi import HTTPException

import db
import reviews_api
from reviews_api import save_review, update_review
from schemas import ReviewCreate, ReviewUpdate


def _market(permission="normal", emotion="主升期", max_position_pct=40):
    return {
        "tomorrow_plan": {"permission": permission, "label": "测试", "max_position_pct": max_position_pct},
        "suggested_emotion": emotion,
    }


def _cycle(pool=60, top_streak=5, broken_rate=20.0, streak_delta=0,
           trade_date="2026-11-03", sentiment="unset"):
    """P1-1 情绪周期快照构造器；sentiment=None 表示日档缺失。"""
    return {
        "trade_date": trade_date,
        "sentiment": None if sentiment is None else {
            "pool": pool, "top_streak": top_streak, "broken_rate": broken_rate,
            "streak_delta": streak_delta,
        },
    }


class ServerBuyGateTests(unittest.TestCase):
    """7 种情况：权限禁、伪造权限、放行落库以后端为准、退潮、账户闸门、
    行情不可用、修改已有复盘；外加非买入动作不碰行情。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp.name) / "reviews.db")
        self._db_patch = mock.patch.object(db, "DB_PATH", self.db_path)
        self._db_patch.start()
        db.init_db()
        self._conn_patch = mock.patch.object(
            reviews_api, "get_conn", side_effect=self._new_conn,
        )
        self._conn_patch.start()
        # 交易日闸：非交易日校验放行（本测试不针对日历，patch 成「未知」）
        self._trade_date_patch = mock.patch.object(
            reviews_api, "_resolve_pool_trade_date", return_value=None,
        )
        self._trade_date_patch.start()
        # P1-1：情绪周期闸默认健康快照（既有用例不改断言，只加这层 patch）
        self._cycle_patch = mock.patch.object(
            reviews_api, "_load_cycle_sentiment", return_value=_cycle(),
        )
        self._cycle_patch.start()

    def tearDown(self):
        self._cycle_patch.stop()
        self._trade_date_patch.stop()
        self._conn_patch.stop()
        self._db_patch.stop()
        self._tmp.cleanup()

    def _new_conn(self):
        # db.get_conn 直读模块全局 DB_PATH（setUp 已 patch 到临时库）
        return db.get_conn()

    def _post(self, review: ReviewCreate):
        return save_review(review, version_reason="测试")

    def _buy_review(self, **overrides) -> ReviewCreate:
        payload = {
            "symbol": "600519.SH",
            "name": "贵州茅台",
            "review_date": "2026-11-03",
            "position_status": "watch",
            "next_action": "buy",
        }
        payload.update(overrides)
        return ReviewCreate(**payload)

    # 1. 后端权限 forbidden：body 不带权限也拦（堵「不传就放行」的洞）
    def test_buy_rejected_when_server_permission_forbidden(self):
        with mock.patch.object(
            reviews_api, "get_market_overview_resilient", return_value=_market(permission="forbidden"),
        ):
            with self.assertRaises(HTTPException) as ctx:
                self._post(self._buy_review())
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("权限", str(ctx.exception.detail))

    # 2. 伪造权限：body 声称 normal，后端实测 forbidden → 仍拦，且未落库
    def test_buy_with_forged_permission_still_rejected(self):
        with mock.patch.object(
            reviews_api, "get_market_overview_resilient", return_value=_market(permission="forbidden"),
        ):
            with self.assertRaises(HTTPException) as ctx:
                self._post(self._buy_review(tomorrow_permission="normal"))
        self.assertEqual(ctx.exception.status_code, 400)
        with sqlite3.connect(self.db_path) as conn:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM reviews WHERE symbol='600519.SH'").fetchone()[0], 0,
            )

    # 3. 后端放行：落库的 tomorrow_permission 以后端取的值为准（body 不传）；
    #    P0-1 起买入还须带合规 planned_position（≤服务端限仓）
    def test_buy_allowed_and_permission_persisted_from_server(self):
        with mock.patch.object(
            reviews_api, "get_market_overview_resilient", return_value=_market(permission="trial"),
        ):
            saved = self._post(self._buy_review(planned_position=30))
        self.assertEqual(saved["tomorrow_permission"], "trial")

    # 4. 退潮期禁止开仓：即便权限 normal 也拦（服务端相位口径）
    def test_buy_rejected_in_risk_off_phase(self):
        with mock.patch.object(
            reviews_api, "get_market_overview_resilient",
            return_value=_market(permission="normal", emotion="退潮期"),
        ):
            with self.assertRaises(HTTPException) as ctx:
                self._post(self._buy_review())
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("退潮", str(ctx.exception.detail))

    # 5. 账户风险闸门：总仓位超上限 → 拦买入（此前只在智能复盘侧生效）
    def test_buy_rejected_when_account_gate_closed(self):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT INTO reviews (symbol, name, review_date, position_status,"
                " position_unit_amount, current_position, holding_cost, stop_price)"
                " VALUES ('300750.SZ','宁德','2026-11-02','holding',100000,90,50.0,48.0)",
            )
            conn.commit()
        with mock.patch.object(
            reviews_api, "get_market_overview_resilient",
            return_value=_market(permission="normal", emotion="混沌期"),
        ):
            with self.assertRaises(HTTPException) as ctx:
                self._post(self._buy_review())
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("账户风险闸门", str(ctx.exception.detail))

    # 6. 行情取不到：买入/加仓一律拦下（fail-closed，不放行）
    def test_buy_fail_closed_when_market_unavailable(self):
        with mock.patch.object(
            reviews_api, "get_market_overview_resilient", side_effect=RuntimeError("行情源全挂"),
        ):
            with self.assertRaises(HTTPException) as ctx:
                self._post(self._buy_review())
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("fail-closed", str(ctx.exception.detail))

    # 7. 修改已有复盘：PUT 把动作改成买入 + 伪造权限 → 拦，UPDATE 未执行
    def test_put_change_to_buy_with_forged_permission_rejected(self):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT INTO reviews (symbol, name, review_date, position_status, next_action,"
                " tomorrow_permission) VALUES ('600519.SH','贵州茅台','2026-11-03','watch',"
                "'observe','observe')",
            )
            conn.commit()
        market = mock.patch.object(
            reviews_api, "get_market_overview_resilient", return_value=_market(permission="forbidden"),
        )
        with market:
            with self.assertRaises(HTTPException) as ctx:
                update_review(1, ReviewUpdate(next_action="buy", tomorrow_permission="normal"), version_reason="测试")
        self.assertEqual(ctx.exception.status_code, 400)
        with sqlite3.connect(self.db_path) as conn:
            self.assertEqual(
                conn.execute("SELECT next_action FROM reviews WHERE id=1").fetchone()[0], "observe",
            )

    # 附：非买入动作完全不碰行情（保存不变慢），权限字段按前端原样落库
    def test_non_buy_actions_skip_market_lookup(self):
        exploding = mock.patch.object(
            reviews_api, "get_market_overview_resilient",
            side_effect=AssertionError("非买入动作不应取行情"),
        )
        with exploding as spy:
            saved = self._post(self._buy_review(next_action="sell", tomorrow_permission="observe"))
        self.assertEqual(spy.call_count, 0)
        self.assertEqual(saved["tomorrow_permission"], "observe")


class ServerPositionCapTests(unittest.TestCase):
    """P0-1 服务端仓位上限闸（2026-11-03 全局优化路线图 G6）。

    服务端是仓位上限唯一事实源：cap = min(情绪期上限表, tomorrow_plan.
    max_position_pct)；planned_position 超限/缺失一律 400，绕开前端直接
    PUT 也拦得住。非买入动作不经过本闸。
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp.name) / "reviews.db")
        self._db_patch = mock.patch.object(db, "DB_PATH", self.db_path)
        self._db_patch.start()
        db.init_db()
        self._conn_patch = mock.patch.object(
            reviews_api, "get_conn", side_effect=self._new_conn,
        )
        self._conn_patch.start()
        self._trade_date_patch = mock.patch.object(
            reviews_api, "_resolve_pool_trade_date", return_value=None,
        )
        self._trade_date_patch.start()
        # P1-1：仓位闸用例类同样默认健康快照
        self._cycle_patch = mock.patch.object(
            reviews_api, "_load_cycle_sentiment", return_value=_cycle(),
        )
        self._cycle_patch.start()

    def tearDown(self):
        self._cycle_patch.stop()
        self._trade_date_patch.stop()
        self._conn_patch.stop()
        self._db_patch.stop()
        self._tmp.cleanup()

    def _new_conn(self):
        return db.get_conn()

    def _post(self, review: ReviewCreate):
        return save_review(review, version_reason="测试")

    def _buy_review(self, **overrides) -> ReviewCreate:
        payload = {
            "symbol": "600519.SH",
            "name": "贵州茅台",
            "review_date": "2026-11-03",
            "position_status": "watch",
            "next_action": "buy",
        }
        payload.update(overrides)
        return ReviewCreate(**payload)

    # 1. trial 限仓 40%：planned=100 → 400，且未落库
    def test_buy_rejected_when_planned_position_over_plan_cap(self):
        with mock.patch.object(
            reviews_api, "get_market_overview_resilient", return_value=_market(permission="trial"),
        ):
            with self.assertRaises(HTTPException) as ctx:
                self._post(self._buy_review(planned_position=100))
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("超过服务端限仓", str(ctx.exception.detail))
        with sqlite3.connect(self.db_path) as conn:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM reviews WHERE symbol='600519.SH'").fetchone()[0], 0,
            )

    # 2. cap = min(情绪期上限, 计划限仓)：混沌期(40)×plan(60) → 40 上限
    #    planned=50 拒、planned=40 放行
    def test_buy_cap_uses_min_of_emotion_and_plan(self):
        market = _market(permission="trial", emotion="混沌期", max_position_pct=60)
        with mock.patch.object(reviews_api, "get_market_overview_resilient", return_value=market):
            with self.assertRaises(HTTPException) as ctx:
                self._post(self._buy_review(planned_position=50))
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("超过服务端限仓 40", str(ctx.exception.detail))
        with mock.patch.object(reviews_api, "get_market_overview_resilient", return_value=market):
            saved = self._post(self._buy_review(planned_position=40))
        self.assertEqual(saved["planned_position"], 40)

    # 3. 买入不带 planned_position → 400（与前端 missing_planned_position 同口径）
    def test_buy_rejected_when_planned_position_missing(self):
        with mock.patch.object(
            reviews_api, "get_market_overview_resilient", return_value=_market(permission="trial"),
        ):
            with self.assertRaises(HTTPException) as ctx:
                self._post(self._buy_review())
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("必须确定单票仓位", str(ctx.exception.detail))

    # 4. PUT 把动作改成 buy 且超限 → 400，UPDATE 未执行
    def test_put_change_to_buy_over_cap_rejected(self):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT INTO reviews (symbol, name, review_date, position_status, next_action,"
                " tomorrow_permission) VALUES ('600519.SH','贵州茅台','2026-11-03','watch',"
                "'observe','observe')",
            )
            conn.commit()
        with mock.patch.object(
            reviews_api, "get_market_overview_resilient", return_value=_market(permission="trial"),
        ):
            with self.assertRaises(HTTPException) as ctx:
                update_review(
                    1, ReviewUpdate(next_action="buy", planned_position=100), version_reason="测试",
                )
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("超过服务端限仓", str(ctx.exception.detail))
        with sqlite3.connect(self.db_path) as conn:
            self.assertEqual(
                conn.execute("SELECT next_action FROM reviews WHERE id=1").fetchone()[0], "observe",
            )

    # 5. tomorrow_plan.max_position_pct 缺失/非数 → fail-closed 400
    def test_buy_fail_closed_when_plan_cap_missing(self):
        broken = {
            "tomorrow_plan": {"permission": "trial", "label": "测试"},
            "suggested_emotion": "主升期",
        }
        with mock.patch.object(reviews_api, "get_market_overview_resilient", return_value=broken):
            with self.assertRaises(HTTPException) as ctx:
                self._post(self._buy_review(planned_position=10))
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("限仓未知", str(ctx.exception.detail))


class SentimentEntryGateTests(unittest.TestCase):
    """P1-1（2026-11-03 全局优化路线图）：情绪周期开仓子闸。

    闸链：权限闸 → _server_entry_gates（情绪子闸，只许调低 cap）→
    仓位闸 → 硬规则；非买入动作不经过闸链。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp.name) / "reviews.db")
        self._db_patch = mock.patch.object(db, "DB_PATH", self.db_path)
        self._db_patch.start()
        db.init_db()
        self._conn_patch = mock.patch.object(
            reviews_api, "get_conn", side_effect=self._new_conn,
        )
        self._conn_patch.start()
        self._trade_date_patch = mock.patch.object(
            reviews_api, "_resolve_pool_trade_date", return_value=None,
        )
        self._trade_date_patch.start()
        self._cycle_patch = mock.patch.object(
            reviews_api, "_load_cycle_sentiment", return_value=_cycle(),
        )
        self._cycle_mock = self._cycle_patch.start()

    def tearDown(self):
        self._cycle_patch.stop()
        self._trade_date_patch.stop()
        self._conn_patch.stop()
        self._db_patch.stop()
        self._tmp.cleanup()

    def _new_conn(self):
        return db.get_conn()

    def _post(self, review: ReviewCreate):
        return save_review(review, version_reason="测试")

    def _buy_review(self, **overrides) -> ReviewCreate:
        payload = {
            "symbol": "600519.SH",
            "name": "贵州茅台",
            "review_date": "2026-11-03",
            "position_status": "watch",
            "next_action": "buy",
        }
        payload.update(overrides)
        return ReviewCreate(**payload)

    # 1. 冰点日（pool=15、top=2）：buy → 400，detail 带冰点原因
    def test_ice_point_day_rejects_buy(self):
        self._cycle_mock.return_value = _cycle(pool=15, top_streak=2)
        with mock.patch.object(
            reviews_api, "get_market_overview_resilient", return_value=_market(permission="trial"),
        ):
            with self.assertRaises(HTTPException) as ctx:
                self._post(self._buy_review(planned_position=10))
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("冰点", str(ctx.exception.detail))
        with sqlite3.connect(self.db_path) as conn:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM reviews WHERE symbol='600519.SH'").fetchone()[0], 0,
            )

    # 2. 炸板率 45%（减半）：限仓 40 → 闸后 20；planned 25 拒、20 放
    def test_broken_rate_halves_cap(self):
        self._cycle_mock.return_value = _cycle(broken_rate=45.0)
        market = mock.patch.object(
            reviews_api, "get_market_overview_resilient", return_value=_market(permission="trial"),
        )
        with market:
            with self.assertRaises(HTTPException) as ctx:
                self._post(self._buy_review(planned_position=25))
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("超过服务端限仓 20", str(ctx.exception.detail))
        with market:
            saved = self._post(self._buy_review(planned_position=20))
        self.assertEqual(saved["planned_position"], 20)

    # 3. 情绪日档缺失（快照 sentiment=None）→ 400
    def test_missing_sentiment_snapshot_rejects_buy(self):
        self._cycle_mock.return_value = _cycle(sentiment=None)
        with mock.patch.object(
            reviews_api, "get_market_overview_resilient", return_value=_market(permission="trial"),
        ):
            with self.assertRaises(HTTPException) as ctx:
                self._post(self._buy_review(planned_position=10))
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("日档缺失", str(ctx.exception.detail))

    # 4. PUT 改成 buy 同样过情绪闸（冰点日 → 400，UPDATE 未执行）
    def test_put_change_to_buy_hits_sentiment_gate(self):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT INTO reviews (symbol, name, review_date, position_status, next_action,"
                " tomorrow_permission) VALUES ('600519.SH','贵州茅台','2026-11-03','watch',"
                "'observe','observe')",
            )
            conn.commit()
        self._cycle_mock.return_value = _cycle(pool=12, top_streak=2)
        with mock.patch.object(
            reviews_api, "get_market_overview_resilient", return_value=_market(permission="trial"),
        ):
            with self.assertRaises(HTTPException) as ctx:
                update_review(
                    1, ReviewUpdate(next_action="buy", planned_position=10), version_reason="测试",
                )
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("冰点", str(ctx.exception.detail))
        with sqlite3.connect(self.db_path) as conn:
            self.assertEqual(
                conn.execute("SELECT next_action FROM reviews WHERE id=1").fetchone()[0], "observe",
            )

    # 5. 非买入动作完全不碰情绪快照（保存不变慢）
    def test_non_buy_actions_skip_cycle_lookup(self):
        exploding = mock.patch.object(
            reviews_api, "_load_cycle_sentiment",
            side_effect=AssertionError("非买入动作不应取情绪快照"),
        )
        with exploding as spy:
            self._post(self._buy_review(next_action="sell"))
        self.assertEqual(spy.call_count, 0)

    # 6. entry-gate 只读接口：健康日 cap=base；冰点日 200 + cap=0 + reasons；
    #    P2-3/C2 追加 sentiment 摘要；内部异常 → 200「闸状态不可用」（fail-closed 展示）
    def test_entry_gate_endpoint_structure(self):
        market = mock.patch.object(
            reviews_api, "get_market_overview_resilient", return_value=_market(permission="trial"),
        )
        with market:
            healthy = reviews_api.get_entry_gate(date="2026-11-03")
        self.assertEqual(healthy["permission"], "trial")
        self.assertEqual(healthy["base_cap_pct"], 40)
        self.assertEqual(healthy["cap_pct"], 40)
        self.assertEqual(healthy["reasons"], [])
        self.assertEqual(healthy["sentiment"]["available"], True)
        self.assertEqual(healthy["sentiment"]["factor"], 1.0)
        self.assertEqual(healthy["sentiment"]["pool"], 60)
        self.assertEqual(healthy["sentiment"]["trade_date"], "2026-11-03")

        self._cycle_mock.return_value = _cycle(pool=15, top_streak=2)
        with market:
            frozen = reviews_api.get_entry_gate(date="2026-11-03")
        self.assertEqual(frozen["permission"], "trial")
        self.assertEqual(frozen["cap_pct"], 0.0)
        self.assertTrue(any("冰点" in r for r in frozen["reasons"]))
        self.assertEqual(frozen["sentiment"]["available"], True)
        self.assertEqual(frozen["sentiment"]["factor"], 0.0)

        # 权限层拦截同样返回 200（cap=0 + 拒因）
        with mock.patch.object(
            reviews_api, "get_market_overview_resilient",
            return_value=_market(permission="forbidden"),
        ):
            blocked = reviews_api.get_entry_gate(date="2026-11-03")
        self.assertEqual(blocked["permission"], "blocked")
        self.assertEqual(blocked["cap_pct"], 0.0)
        self.assertTrue(blocked["reasons"])

    # 7. P2-3/C2：情绪快照取数异常 → sentiment.available=False，主链仍 200
    def test_entry_gate_sentiment_unavailable_degrades(self):
        self._cycle_mock.side_effect = RuntimeError("sqlite 炸了")
        with mock.patch.object(
            reviews_api, "get_market_overview_resilient", return_value=_market(permission="trial"),
        ):
            result = reviews_api.get_entry_gate(date="2026-11-03")
        self.assertEqual(result["permission"], "unavailable")
        self.assertEqual(result["cap_pct"], 0.0)
        self.assertIn("闸状态不可用", result["reasons"][0])
        self.assertEqual(result["sentiment"]["available"], False)

    # 7b. DS 挑刺（2026-11-03）：取连失败也必须 200「闸状态不可用」，不得 500
    def test_entry_gate_get_conn_failure_returns_200(self):
        with mock.patch.object(
            reviews_api, "get_conn", side_effect=sqlite3.OperationalError("cannot open db"),
        ):
            result = reviews_api.get_entry_gate(date="2026-11-03")
        self.assertEqual(result["permission"], "unavailable")
        self.assertEqual(result["cap_pct"], 0.0)
        self.assertIn("闸状态不可用", result["reasons"][0])

    # 8. P2-3/C2：快照日档缺失 → sentiment.available=False 但 permission 正常返回
    def test_entry_gate_sentiment_missing_snapshot(self):
        self._cycle_mock.return_value = _cycle(sentiment=None)
        with mock.patch.object(
            reviews_api, "get_market_overview_resilient", return_value=_market(permission="trial"),
        ):
            result = reviews_api.get_entry_gate(date="2026-11-03")
        # 快照缺失 → 情绪子闸 400 → 宽容端点转 200 + 拒因；sentiment 同步降级
        self.assertEqual(result["cap_pct"], 0.0)
        self.assertEqual(result["sentiment"]["available"], False)
        self.assertIn("日档缺失", str(result["sentiment"].get("reason", "")))


def _bars(*pairs):
    """K 线构造器：(date, close) → get_kline 返回形状。"""
    return [{"date": d, "close": c} for d, c in pairs]


class HoldingDisciplineGateTests(unittest.TestCase):
    """宪法第 1 节【待补→已落地】三条持仓纪律的服务端闸（POST/PUT 同链）：

    - 防守价向下放宽：新 stop 低于该票上一条复盘（review_date DESC, id DESC，
      不限同一天）的防守价 → 400；持有上限改大同属放宽 → 400。
    - 时间止损：持有交易日（含买入日，按个股 K 线日计，同前端
      countHoldingTradingDays）≥ max_holding_days 且现价未站上成本（≤ 成本，
      同前端 time_stop_triggered），仍 hold/add → 400。
    - 向下补仓：现价 < 成本仍 add → 400。
    现价/交易日由服务端 get_kline 自取；取数失败/缺档 fail-closed 400；
    discipline_override_reason 永不解锁。

    日期：2026-11-03 周二、11-04 周三、11-05 周四。
    """

    SYMBOL = "600001"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp.name) / "reviews.db")
        self._db_patch = mock.patch.object(db, "DB_PATH", self.db_path)
        self._db_patch.start()
        db.init_db()
        self._conn_patch = mock.patch.object(
            reviews_api, "get_conn", side_effect=self._new_conn,
        )
        self._conn_patch.start()
        self._trade_date_patch = mock.patch.object(
            reviews_api, "_resolve_pool_trade_date", return_value=None,
        )
        self._trade_date_patch.start()
        self._cycle_patch = mock.patch.object(
            reviews_api, "_load_cycle_sentiment", return_value=_cycle(trade_date="2026-11-05"),
        )
        self._cycle_patch.start()
        # add 动作先过买入闸：默认放行（本类只测持仓纪律闸）
        self._market_patch = mock.patch.object(
            reviews_api, "get_market_overview_resilient", return_value=_market(permission="normal"),
        )
        self._market_patch.start()

    def tearDown(self):
        self._market_patch.stop()
        self._cycle_patch.stop()
        self._trade_date_patch.stop()
        self._conn_patch.stop()
        self._db_patch.stop()
        self._tmp.cleanup()

    def _new_conn(self):
        return db.get_conn()

    def _insert(self, review_date, *, position_status="holding", next_action="hold",
                cost=10.0, stop=9.5, entry_date="2026-11-03", max_days=2):
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.execute(
                "INSERT INTO reviews (symbol, name, review_date, position_status, next_action,"
                " holding_cost, stop_price, initial_stop_price, entry_date, max_holding_days)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (self.SYMBOL, "甲", review_date, position_status, next_action,
                 cost, stop, stop, entry_date, max_days),
            )
            conn.commit()
            return cur.lastrowid

    def _row(self, review_id):
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            return dict(conn.execute("SELECT * FROM reviews WHERE id=?", (review_id,)).fetchone())

    def _count(self, review_date):
        with sqlite3.connect(self.db_path) as conn:
            return conn.execute(
                "SELECT COUNT(*) FROM reviews WHERE symbol=? AND review_date=?",
                (self.SYMBOL, review_date),
            ).fetchone()[0]

    def _hold(self, **overrides) -> ReviewCreate:
        payload = {
            "symbol": self.SYMBOL, "name": "甲", "review_date": "2026-11-05",
            "position_status": "holding", "next_action": "hold",
            "holding_cost": 10.0, "stop_price": 9.5, "initial_stop_price": 9.5,
            "entry_date": "2026-11-05", "max_holding_days": 2, "logic_status": "valid",
        }
        payload.update(overrides)
        return ReviewCreate(**payload)

    def _post(self, review: ReviewCreate):
        return save_review(review, version_reason="测试")

    def _kline(self, bars=None, **kwargs):
        if bars is not None:
            kwargs["return_value"] = bars
        return mock.patch.object(reviews_api, "get_kline", **kwargs)

    def _no_kline(self):
        return self._kline(side_effect=AssertionError("不该取 K 线"))

    def assert400(self, ctx, keyword):
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn(keyword, str(ctx.exception.detail))

    # ---------- 1. 防守价向下放宽 ----------

    def test_post_stop_below_previous_day_rejected(self):
        self._insert("2026-11-04", stop=9.5)
        with self._no_kline(), self.assertRaises(HTTPException) as ctx:
            self._post(self._hold(stop_price=9.0, initial_stop_price=9.0))
        self.assert400(ctx, "防守价")
        self.assertEqual(self._count("2026-11-05"), 0)

    def test_post_stop_below_same_day_record_rejected(self):
        # 不限同一天：同日已存 9.5，再 POST 覆盖成 9.0 → 拦，原值不变
        review_id = self._insert("2026-11-05", stop=9.5, entry_date="2026-11-05")
        with self._no_kline(), self.assertRaises(HTTPException) as ctx:
            self._post(self._hold(stop_price=9.0))
        self.assert400(ctx, "防守价")
        self.assertEqual(self._row(review_id)["stop_price"], 9.5)

    def test_stop_compared_with_latest_record_by_date_then_id(self):
        self._insert("2026-11-03", stop=9.0)
        self._insert("2026-11-04", stop=9.6)
        with self._no_kline(), self.assertRaises(HTTPException) as ctx:
            self._post(self._hold(stop_price=9.3))   # 高于 11-03 但低于最新 11-04
        self.assert400(ctx, "防守价")

    def test_stop_override_reason_does_not_unlock(self):
        self._insert("2026-11-04", stop=9.5)
        with self._no_kline(), self.assertRaises(HTTPException) as ctx:
            self._post(self._hold(stop_price=9.0, discipline_override_reason="我确认放宽，特批"))
        self.assert400(ctx, "防守价")

    def test_stop_raised_or_kept_allowed(self):
        self._insert("2026-11-04", stop=9.5, entry_date="2026-11-05")
        with self._no_kline():
            saved = self._post(self._hold(stop_price=9.5))
            self.assertEqual(saved["stop_price"], 9.5)
            saved = self._post(self._hold(stop_price=9.8))
        self.assertEqual(saved["stop_price"], 9.8)

    def test_previous_record_exited_starts_new_trade(self):
        # 上一条已清仓：重新建仓是新交易，防守价不与旧交易比较
        self._insert("2026-11-04", position_status="exited", next_action="sell", stop=9.5)
        with self._no_kline():
            saved = self._post(self._hold(stop_price=9.0, initial_stop_price=9.0))
        self.assertEqual(saved["stop_price"], 9.0)

    def test_same_day_watch_does_not_bypass_previous_holding_stop_or_max_days(self):
        # 2026-11-27 审查 P0-1 回归：昨日持仓 stop=9.5/max_days=2，今日先存 watch 再改回
        # holding 试图放宽止损到 9.0 或延长持有期到 5 天，必须仍被昨日持仓基准拦截
        self._insert("2026-11-04", stop=9.5, max_days=2)
        self._post(ReviewCreate(
            symbol=self.SYMBOL, name="甲", review_date="2026-11-05",
            position_status="watch", next_action="observe",
        ))
        with self._no_kline(), self.assertRaises(HTTPException) as ctx:
            self._post(self._hold(stop_price=9.0, initial_stop_price=9.0))
        self.assert400(ctx, "防守价")
        with self._no_kline(), self.assertRaises(HTTPException) as ctx2:
            self._post(self._hold(stop_price=9.5, max_holding_days=5))
        self.assert400(ctx2, "持有上限")

    def test_stop_below_initial_stop_on_new_holding_rejected(self):
        with self._no_kline(), self.assertRaises(HTTPException) as ctx:
            self._post(self._hold(stop_price=9.2, initial_stop_price=9.5))
        self.assert400(ctx, "初始止损")

    def test_holding_observe_cannot_bypass_time_stop(self):
        # 2026-11-27 审查 P0-2 回归：持仓触发时间止损时传 observe 同样拦截
        bars = _bars(("2026-11-03", 10.1), ("2026-11-04", 9.9), ("2026-11-05", 9.8))
        with self._kline(bars), self.assertRaises(HTTPException) as ctx:
            self._post(self._hold(entry_date="2026-11-03", next_action="observe"))
        self.assert400(ctx, "时间止损")

    def test_weakened_logic_rejects_add(self):
        with self._no_kline(), self.assertRaises(HTTPException) as ctx:
            self._post(self._add(logic_status="weakened"))
        self.assert400(ctx, "逻辑变弱")

    def test_gate_rejection_closes_sqlite_connection(self):
        closed = {"count": 0}
        real_conn = db.get_conn()

        class SpyConn:
            def __getattr__(self, name):
                return getattr(real_conn, name)

            def close(self):
                closed["count"] += 1
                real_conn.close()

        with mock.patch.object(reviews_api, "get_conn", return_value=SpyConn()), \
             mock.patch.object(reviews_api, "get_market_overview_resilient", return_value=_market(permission="forbidden")):
            with self.assertRaises(HTTPException):
                self._post(ReviewCreate(
                    symbol=self.SYMBOL, name="甲", review_date="2026-11-05",
                    position_status="watch", next_action="buy", planned_position=20,
                ))
        self.assertEqual(closed["count"], 1)

    def test_put_stop_lowered_rejected(self):
        review_id = self._insert("2026-11-05", stop=9.5, entry_date="2026-11-05")
        with self._no_kline(), self.assertRaises(HTTPException) as ctx:
            update_review(review_id, ReviewUpdate(stop_price=9.0, discipline_override_reason="特批"),
                          version_reason="测试")
        self.assert400(ctx, "防守价")
        self.assertEqual(self._row(review_id)["stop_price"], 9.5)

    # ---------- 2. 持有上限放宽 ----------

    def test_post_max_holding_days_extended_rejected(self):
        self._insert("2026-11-04", max_days=2)
        with self._no_kline(), self.assertRaises(HTTPException) as ctx:
            self._post(self._hold(max_holding_days=3))
        self.assert400(ctx, "持有上限")
        self.assertEqual(self._count("2026-11-05"), 0)

    def test_put_max_holding_days_extended_rejected(self):
        review_id = self._insert("2026-11-05", max_days=2, entry_date="2026-11-05")
        with self._no_kline(), self.assertRaises(HTTPException) as ctx:
            update_review(review_id, ReviewUpdate(max_holding_days=5), version_reason="测试")
        self.assert400(ctx, "持有上限")
        self.assertEqual(self._row(review_id)["max_holding_days"], 2)

    def test_max_holding_days_shortened_allowed(self):
        self._insert("2026-11-04", max_days=3, entry_date="2026-11-05")
        with self._no_kline():
            saved = self._post(self._hold(max_holding_days=2))
        self.assertEqual(saved["max_holding_days"], 2)

    # ---------- 3. 时间止损 ----------

    def test_post_time_stop_hold_below_cost_rejected(self):
        bars = _bars(("2026-11-02", 10.4), ("2026-11-03", 10.1), ("2026-11-04", 9.9), ("2026-11-05", 9.8))
        with self._kline(bars), self.assertRaises(HTTPException) as ctx:
            self._post(self._hold(entry_date="2026-11-03", discipline_override_reason="再给一天"))
        self.assert400(ctx, "时间止损")
        self.assertEqual(self._count("2026-11-05"), 0)

    def test_time_stop_at_cost_still_rejected(self):
        # 「未站上成本」= 现价 ≤ 成本（与前端 time_stop_triggered 同口径）
        bars = _bars(("2026-11-04", 9.9), ("2026-11-05", 10.0))
        with self._kline(bars), self.assertRaises(HTTPException) as ctx:
            self._post(self._hold(entry_date="2026-11-04"))
        self.assert400(ctx, "时间止损")

    def test_time_stop_above_cost_allowed(self):
        bars = _bars(("2026-11-03", 10.1), ("2026-11-04", 10.2), ("2026-11-05", 10.5))
        with self._kline(bars):
            saved = self._post(self._hold(entry_date="2026-11-03"))
        self.assertEqual(saved["next_action"], "hold")

    def test_time_stop_reduce_or_sell_allowed(self):
        with self._no_kline():
            saved = self._post(self._hold(entry_date="2026-11-03", next_action="reduce"))
        self.assertEqual(saved["next_action"], "reduce")

    def test_time_stop_counts_stock_kline_days_inclusive(self):
        # 11-03/11-04 停牌：持有交易日只按个股 K 线计 = 1（含买入日）< 2 → 放行；
        # 买入日之前的 K 线不计入（收盘 9.8 低于成本 10.0 但高于防守价 9.5 且未达 5% 止损）
        bars = _bars(("2026-11-02", 10.4), ("2026-11-05", 9.8))
        with self._kline(bars):
            saved = self._post(self._hold(entry_date="2026-11-03"))
        self.assertEqual(saved["next_action"], "hold")

    def test_time_stop_skips_fetch_when_weekdays_below_limit(self):
        # 买入当天（1 个工作日 < 上限 2）不可能触发，不取数
        with self._no_kline():
            saved = self._post(self._hold(entry_date="2026-11-05"))
        self.assertEqual(saved["next_action"], "hold")

    def test_time_stop_kline_failure_fail_closed(self):
        with self._kline(side_effect=RuntimeError("行情源挂了")), self.assertRaises(HTTPException) as ctx:
            self._post(self._hold(entry_date="2026-11-03"))
        self.assert400(ctx, "fail-closed")

    def test_time_stop_empty_kline_fail_closed(self):
        with self._kline([]), self.assertRaises(HTTPException) as ctx:
            self._post(self._hold(entry_date="2026-11-03"))
        self.assert400(ctx, "fail-closed")

    def test_hold_without_entry_date_fail_closed(self):
        with self._no_kline(), self.assertRaises(HTTPException) as ctx:
            self._post(self._hold(entry_date=""))
        self.assert400(ctx, "入场日期")

    def test_put_change_to_hold_after_time_stop_rejected(self):
        review_id = self._insert("2026-11-05", next_action="reduce", entry_date="2026-11-03")
        bars = _bars(("2026-11-03", 10.0), ("2026-11-04", 9.9), ("2026-11-05", 9.7))
        with self._kline(bars), self.assertRaises(HTTPException) as ctx:
            update_review(review_id, ReviewUpdate(next_action="hold", discipline_override_reason="特批"),
                          version_reason="测试")
        self.assert400(ctx, "时间止损")
        self.assertEqual(self._row(review_id)["next_action"], "reduce")

    # ---------- 4. 向下补仓 ----------

    def _add(self, **overrides):
        return self._hold(next_action="add", planned_position=30, current_position=10,
                          trigger_price=10.6, trigger_condition="放量站上", **overrides)

    def test_post_add_below_cost_rejected(self):
        with self._kline(_bars(("2026-11-05", 9.6))), self.assertRaises(HTTPException) as ctx:
            self._post(self._add(discipline_override_reason="摊低成本"))
        self.assert400(ctx, "补仓")
        self.assertEqual(self._count("2026-11-05"), 0)

    def test_post_add_above_cost_allowed(self):
        with self._kline(_bars(("2026-11-05", 10.5))):
            saved = self._post(self._add())
        self.assertEqual(saved["next_action"], "add")

    def test_add_kline_failure_fail_closed(self):
        with self._kline(side_effect=RuntimeError("down")), self.assertRaises(HTTPException) as ctx:
            self._post(self._add())
        self.assert400(ctx, "fail-closed")

    def test_add_without_cost_fail_closed(self):
        with self._kline(_bars(("2026-11-05", 10.5))), self.assertRaises(HTTPException) as ctx:
            self._post(self._add(holding_cost=None))
        self.assert400(ctx, "成本")

    def test_put_change_to_add_below_cost_rejected(self):
        review_id = self._insert("2026-11-05", entry_date="2026-11-05")
        with self._kline(_bars(("2026-11-05", 9.6))), self.assertRaises(HTTPException) as ctx:
            update_review(review_id, ReviewUpdate(next_action="add", planned_position=30), version_reason="测试")
        self.assert400(ctx, "补仓")
        self.assertEqual(self._row(review_id)["next_action"], "hold")


class ExposureLimitsParityTests(unittest.TestCase):
    """双表锁死：后端 EXPOSURE_LIMITS 与前端 portfolioRisk.ts 逐键同值。

    服务端是仓位上限唯一事实源（路线图裁决2），前端只是镜像——两表漂移
    即本测试红，防止后人只改一边。
    """

    def test_exposure_limits_match_frontend(self):
        ts_path = ROOT / "frontend" / "lib" / "portfolioRisk.ts"
        source = ts_path.read_text(encoding="utf-8")
        # 提取 EXPOSURE_LIMITS 字面量里的 "键": 数值 对
        block = source.split("EXPOSURE_LIMITS")[1].split("}")[0]
        pairs = re.findall(r'"([^"]+)":\s*(\d+)', block)
        self.assertTrue(pairs, "前端 EXPOSURE_LIMITS 字面量解析失败")
        frontend = {key: int(value) for key, value in pairs}
        backend = reviews_api.EXPOSURE_LIMITS
        self.assertEqual(
            frontend, backend,
            f"前后端情绪仓位表漂移：前端={frontend} 后端={backend}",
        )
        self.assertEqual(reviews_api._DEFAULT_EXPOSURE_LIMIT, frontend.get("混沌期", 40))


if __name__ == "__main__":
    unittest.main()
