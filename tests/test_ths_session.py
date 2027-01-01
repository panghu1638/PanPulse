"""THS 统一适配与双桶熔断会话层测试（2026-12-18 升级适配 thsdk==2.0.3）。

覆盖：
- 免登问财 HTTP（query_wencai_nlp）不调用 auth()，与 TCP 桶严格隔离
- TCP 桶认证复用、失败重建、冷却退避（60→180→300s）与半开单探针恢复
- TCP 桶熔断绝不污染问财主轨健康态与 build_source_routing
- 问财主轨失败/非零 status_code 触发冷却退避与半开恢复
- 5 个历史方法（wencai_nlp / ths_industry / ths_concept / block_constituents / market_data_block）
  返回契约与 URFI→名称解析、缺失字段 fail-closed 映射
- 不调用 auth_qrcode、不在失败/reset 时调用 logout() 删除磁盘 account.session
- AST 机械防回潮锁：除 ths_session.py 外，backend 生产代码禁止 import thsdk 或调用 THS()
"""
import ast
import os
from pathlib import Path
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import ths_session


class _FakeAuthError(Exception):
    pass


class _FakeNotAuthError(Exception):
    pass


def _make_wencai_result(rows, *, status_code="0", status_message="ok"):
    wrapped = None if rows is None else [types.SimpleNamespace(values=r) for r in rows]
    return types.SimpleNamespace(
        status_code=status_code,
        status_message=status_message,
        row_count=len(rows) if rows is not None else 0,
        code_count=len(rows) if rows is not None else 0,
        rows=wrapped,
    )


def _make_fake_thsdk(
    *,
    wencai_outcomes=None,
    auth_outcomes=None,
    industry_items=None,
    concept_items=None,
    constituents_res=None,
    industry_by_code=None,
    index_by_code=None,
):
    """构造 thsdk 2.0.3 假模块并记录调用次数。"""
    calls = {
        "wencai": [],
        "auth": [],
        "logout": 0,
        "auth_qrcode": 0,
        "industry": 0,
        "concept": 0,
        "constituents": [],
        "industry_by_code": [],
        "index_by_code": [],
    }
    w_seq = list(wencai_outcomes) if wencai_outcomes is not None else [_make_wencai_result([])]
    a_seq = list(auth_outcomes) if auth_outcomes is not None else [True]

    mod = types.ModuleType("thsdk")
    mod.AuthenticationError = _FakeAuthError
    mod.NotAuthenticatedError = _FakeNotAuthError

    def _next(seq, idx):
        item = seq[min(idx, len(seq) - 1)]
        if isinstance(item, BaseException):
            raise item
        if callable(item):
            return item()
        return item

    def query_wencai_nlp(query, *, timeout=None):
        idx = len(calls["wencai"])
        calls["wencai"].append((query, timeout))
        return _next(w_seq, idx)

    def auth(username=None, password=None, mac=None):
        idx = len(calls["auth"])
        calls["auth"].append((username, password, mac))
        return _next(a_seq, idx)

    def logout():
        calls["logout"] += 1

    def auth_qrcode(**kwargs):
        calls["auth_qrcode"] += 1
        raise AssertionError("禁止调用 auth_qrcode")

    def industry_block_quotes(offset=0, limit=0, *, timeout=None):
        calls["industry"] += 1
        return industry_items() if callable(industry_items) else industry_items

    def concept_block_quotes(offset=0, limit=0, *, timeout=None):
        calls["concept"] += 1
        return concept_items() if callable(concept_items) else concept_items

    def block_constituents(block, *, start=0, count=100):
        calls["constituents"].append((block, start, count))
        return constituents_res(block) if callable(constituents_res) else constituents_res

    def industry_block_quotes_by_code(securities, *, timeout=None):
        calls["industry_by_code"].append(list(securities))
        return industry_by_code(securities) if callable(industry_by_code) else industry_by_code

    def block_index_quotes_by_code(securities, *, timeout=None):
        calls["index_by_code"].append(list(securities))
        return index_by_code(securities) if callable(index_by_code) else index_by_code

    mod.query_wencai_nlp = query_wencai_nlp
    mod.auth = auth
    mod.logout = logout
    mod.auth_qrcode = auth_qrcode
    mod.industry_block_quotes = industry_block_quotes
    mod.concept_block_quotes = concept_block_quotes
    mod.block_constituents = block_constituents
    mod.industry_block_quotes_by_code = industry_block_quotes_by_code
    mod.block_index_quotes_by_code = block_index_quotes_by_code
    return mod, calls


class ThsSessionTest(unittest.TestCase):
    def setUp(self):
        ths_session.ths_reset()

    def tearDown(self):
        ths_session.ths_reset()

    def test_wencai_uses_public_api_without_auth_and_unwraps_rows(self):
        mod, calls = _make_fake_thsdk(
            wencai_outcomes=[
                _make_wencai_result([{"股票代码": "600519.SH", "a": 1}, None]),
                _make_wencai_result([{"股票代码": "000001.SZ", "a": 2}]),
            ],
            auth_outcomes=[_FakeAuthError("should not be called")],
        )
        with mock.patch.dict("sys.modules", {"thsdk": mod}):
            self.assertEqual(
                ths_session.ths_query("wencai_nlp", "q1"),
                [{"股票代码": "600519.SH", "a": 1}],
            )
            self.assertEqual(
                ths_session.ths_query("wencai_nlp", "q2"),
                [{"股票代码": "000001.SZ", "a": 2}],
            )
        self.assertEqual(len(calls["wencai"]), 2)
        self.assertEqual(calls["wencai"][0][1], ths_session._PUBLIC_QUERY_TIMEOUT_SECONDS)
        self.assertEqual(calls["auth"], [])
        self.assertEqual(calls["auth_qrcode"], 0)
        health = ths_session.get_ths_health()
        self.assertEqual(health["state"], "ready")
        self.assertFalse(health["cooldown_active"])
        self.assertEqual(health["tcp_state"], "idle")

    def test_wencai_retries_once_and_rejects_nonzero_status(self):
        mod, calls = _make_fake_thsdk(
            wencai_outcomes=[
                _make_wencai_result([], status_code="1001", status_message="bad query"),
                _make_wencai_result([{"b": 2}]),
            ]
        )
        with mock.patch.dict("sys.modules", {"thsdk": mod}):
            self.assertEqual(ths_session.ths_query("wencai_nlp", "q"), [{"b": 2}])
        self.assertEqual(len(calls["wencai"]), 2)

    def test_wencai_failure_triggers_cooldown_half_open_and_recovery(self):
        fake_now = [1000.0]
        mod, calls = _make_fake_thsdk(
            wencai_outcomes=[
                RuntimeError("boom1"),
                RuntimeError("boom2"),
                RuntimeError("probe1"),
                RuntimeError("probe2"),
                _make_wencai_result([{"ok": 1}]),
            ]
        )
        with mock.patch.dict("sys.modules", {"thsdk": mod}), mock.patch.object(
            ths_session.time, "monotonic", side_effect=lambda: fake_now[0]
        ):
            # 冷态 2 试全败 → 60s 冷却
            self.assertIsNone(ths_session.ths_query("wencai_nlp", "q"))
            self.assertEqual(len(calls["wencai"]), 2)
            # 冷却期内直接短路
            fake_now[0] += 59.0
            self.assertIsNone(ths_session.ths_query("wencai_nlp", "q"))
            self.assertEqual(len(calls["wencai"]), 2)
            self.assertTrue(ths_session.get_ths_health()["cooldown_active"])
            self.assertEqual(ths_session.get_ths_health()["state"], "unavailable")
            # 60s 到期 → 半开单探针失败 → 180s
            fake_now[0] += 2.0
            self.assertEqual(ths_session.get_ths_health()["state"], "degraded")
            self.assertIsNone(ths_session.ths_query("wencai_nlp", "q"))
            self.assertEqual(len(calls["wencai"]), 3)
            self.assertGreaterEqual(ths_session.get_ths_health()["cooldown_remaining_seconds"], 179)
            # 180s 到期 → 半开单探针再败 → 300s
            fake_now[0] += 181.0
            self.assertIsNone(ths_session.ths_query("wencai_nlp", "q"))
            self.assertEqual(len(calls["wencai"]), 4)
            self.assertGreaterEqual(ths_session.get_ths_health()["cooldown_remaining_seconds"], 299)
            # 300s 到期 → 半开探针成功 → 清零恢复
            fake_now[0] += 301.0
            self.assertEqual(ths_session.ths_query("wencai_nlp", "q"), [{"ok": 1}])
            self.assertEqual(len(calls["wencai"]), 5)
            health = ths_session.get_ths_health()
            self.assertFalse(health["cooldown_active"])
            self.assertEqual(health["consecutive_connect_failures"], 0)
            self.assertEqual(health["state"], "ready")

    def test_tcp_cooldown_does_not_block_public_wencai_or_route_unavailable(self):
        import market_sources

        fake_now = [2000.0]
        mod, calls = _make_fake_thsdk(
            auth_outcomes=[_FakeAuthError("session_rejected")],
            wencai_outcomes=[_make_wencai_result([{"股票代码": "600519.SH"}])],
        )
        with mock.patch.dict("sys.modules", {"thsdk": mod}), mock.patch.dict(
            os.environ, {"THS_USERNAME": "", "THS_PASSWORD": ""}, clear=False
        ), mock.patch.object(
            ths_session.time, "monotonic", side_effect=lambda: fake_now[0]
        ), mock.patch("market_sources.importlib.util.find_spec", return_value=object()):
            # TCP 失败两试 → TCP 桶进入 60s 冷却，不调 logout()
            self.assertIsNone(ths_session.ths_query("ths_industry"))
            self.assertEqual(len(calls["auth"]), 2)
            self.assertIsNone(ths_session.ths_query("ths_concept"))
            self.assertEqual(len(calls["auth"]), 2)
            self.assertEqual(calls["logout"], 0)
            # 免登问财依然正常放行且不触发 auth
            self.assertEqual(
                ths_session.ths_query("wencai_nlp", "q"),
                [{"股票代码": "600519.SH"}],
            )
            self.assertEqual(len(calls["auth"]), 2)
            health = ths_session.get_ths_health()
            self.assertFalse(health["cooldown_active"])
            self.assertEqual(health["state"], "ready")
            self.assertTrue(health["tcp_cooldown_active"])
            self.assertEqual(health["tcp_state"], "unavailable")
            self.assertFalse(health["tcp_authenticated"])

            routing = market_sources.build_source_routing({"status": "ready", "status_label": "正常"})
            thsdk_item = next(item for item in routing if item["key"] == "thsdk")
            self.assertTrue(thsdk_item["active"])
            self.assertEqual(thsdk_item["status"], "ready")
            self.assertEqual(thsdk_item["status_label"], "问财免登可用（板块TCP待登录）")

    def test_tcp_reuses_auth_and_adapts_legacy_block_contracts(self):
        ind_quotes = [types.SimpleNamespace(ths_code="URFI881166", name="军工装备")]
        con_quotes = [types.SimpleNamespace(ths_code="URFI885517", name="人形机器人")]
        const_res = types.SimpleNamespace(
            securities=[
                types.SimpleNamespace(ths_code="USHA600893", full_code="USHA600893", name="航发动力"),
                types.SimpleNamespace(ths_code="", full_code="USZA000768", name="中航西飞"),
            ]
        )
        block_quote = [
            types.SimpleNamespace(
                ths_code="URFI881166",
                name="军工装备",
                advancing_count=42,
                declining_count=18,
                turnover=1.23e10,
                change_percent=2.45,
                main_force_net_inflow=3.4e8,
            )
        ]
        mod, calls = _make_fake_thsdk(
            auth_outcomes=[True],
            industry_items=ind_quotes,
            concept_items=con_quotes,
            constituents_res=const_res,
            industry_by_code=block_quote,
        )
        with mock.patch.dict("sys.modules", {"thsdk": mod}), mock.patch.dict(
            os.environ, {"THS_USERNAME": "u", "THS_PASSWORD": "p", "THS_MAC": "AA-BB"}, clear=False
        ):
            self.assertEqual(
                ths_session.ths_query("ths_industry"),
                [{"代码": "URFI881166", "名称": "军工装备"}],
            )
            self.assertEqual(
                ths_session.ths_query("ths_concept"),
                [{"代码": "URFI885517", "名称": "人形机器人"}],
            )
            # 命中内存名称缓存：URFI881166 → "军工装备"，无需额外 *_by_code 查询
            self.assertEqual(
                ths_session.ths_query("block_constituents", "URFI881166"),
                [
                    {"代码": "USHA600893", "名称": "航发动力"},
                    {"代码": "USZA000768", "名称": "中航西飞"},
                ],
            )
            self.assertEqual(calls["constituents"], [("军工装备", 0, ths_session._BLOCK_CONSTITUENTS_LIMIT)])
            self.assertEqual(calls["industry_by_code"], [])

            # 裸 6 位代码补齐 URFI 前缀，缺失涨跌停/领涨股保守为 0 / ""
            blk = ths_session.ths_query("market_data_block", "881166", "基础数据")
            self.assertEqual(calls["industry_by_code"], [["URFI881166"]])
            self.assertEqual(
                blk,
                [
                    {
                        "代码": "URFI881166",
                        "名称": "军工装备",
                        "上涨家数": 42,
                        "下跌家数": 18,
                        "涨停家数": 0,
                        "跌停家数": 0,
                        "总金额": 1.23e10,
                        "领涨股": "",
                        "涨幅": 2.45,
                        "主力净流入": 3.4e8,
                    }
                ],
            )
            # 4 次 TCP 调用仅认证 1 次，且透传 THS_MAC
            self.assertEqual(calls["auth"], [("u", "p", "AA-BB")])
            self.assertTrue(ths_session.get_ths_health()["connected"])
            self.assertEqual(ths_session.get_ths_health()["auth_mode"], "account")
        # reset 不调 logout()（避免删除 account.session）
        ths_session.ths_reset()
        self.assertEqual(calls["logout"], 0)
        self.assertFalse(ths_session.get_ths_health()["connected"])

    def test_block_constituents_cold_urfi_resolves_name_via_quote(self):
        # 模拟独立子进程（无预热 ths_industry 缓存）：先查按代码报价拿名称，再查成分
        mod, calls = _make_fake_thsdk(
            auth_outcomes=[True],
            industry_by_code=[types.SimpleNamespace(ths_code="URFI881121", name="半导体")],
            constituents_res=types.SimpleNamespace(
                securities=[types.SimpleNamespace(ths_code="USHA688981", full_code="USHA688981", name="中芯国际")]
            ),
        )
        with mock.patch.dict("sys.modules", {"thsdk": mod}):
            rows = ths_session.ths_query("block_constituents", "URFI881121")
        self.assertEqual(rows, [{"代码": "USHA688981", "名称": "中芯国际"}])
        self.assertEqual(calls["industry_by_code"], [["URFI881121"]])
        self.assertEqual(calls["constituents"], [("半导体", 0, ths_session._BLOCK_CONSTITUENTS_LIMIT)])

    def test_tcp_reauth_after_query_exception_and_unsupported_method(self):
        seq = [RuntimeError("connection reset"), [types.SimpleNamespace(ths_code="URFI881101", name="种植业")]]

        def _ind():
            item = seq.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        mod, calls = _make_fake_thsdk(auth_outcomes=[True, True], industry_items=_ind)
        with mock.patch.dict("sys.modules", {"thsdk": mod}):
            self.assertEqual(
                ths_session.ths_query("ths_industry"),
                [{"代码": "URFI881101", "名称": "种植业"}],
            )
            self.assertIsNone(ths_session.ths_query("nonexistent_method", 1))
            self.assertIsNone(ths_session.ths_query("wencai_nlp"))
            self.assertIsNone(ths_session.ths_query("wencai_nlp", "   "))
        self.assertEqual(len(calls["auth"]), 2)
        self.assertEqual(calls["logout"], 0)
        self.assertFalse(ths_session.get_ths_health()["cooldown_active"])

    def test_tcp_query_failed_after_auth_also_trips_tcp_cooldown_only(self):
        # 2026-12-18 实测回归：auth() 成功后两试连续抛 query_failed 也必须触发 TCP 冷却，不连坐问财
        fake_now = [3000.0]

        def _boom():
            raise RuntimeError("query_failed: request could not be completed")

        mod, calls = _make_fake_thsdk(
            auth_outcomes=[True],
            industry_items=_boom,
            wencai_outcomes=[_make_wencai_result([{"ok": 1}])],
        )
        with mock.patch.dict("sys.modules", {"thsdk": mod}), mock.patch.object(
            ths_session.time, "monotonic", side_effect=lambda: fake_now[0]
        ):
            self.assertIsNone(ths_session.ths_query("ths_industry"))
            self.assertEqual(calls["industry"], 2)
            # 冷却期内不再重打 TCP，但问财免登仍可用
            self.assertIsNone(ths_session.ths_query("ths_industry"))
            self.assertEqual(calls["industry"], 2)
            self.assertEqual(ths_session.ths_query("wencai_nlp", "q"), [{"ok": 1}])
            health = ths_session.get_ths_health()
            self.assertTrue(health["tcp_cooldown_active"])
            self.assertFalse(health["cooldown_active"])
            self.assertEqual(health["state"], "ready")

    def test_tcp_empty_args_and_none_return_do_not_consume_half_open_or_reset(self):
        # Pi 盲审回归：空参不触发 auth()；半开期未知板块返回 None 不误清零 tcp_consecutive_failures
        fake_now = [4000.0]
        mod, calls = _make_fake_thsdk(
            auth_outcomes=[_FakeAuthError("rejected"), _FakeAuthError("rejected"), True],
            industry_by_code=[],
            index_by_code=[],
        )
        with mock.patch.dict("sys.modules", {"thsdk": mod}), mock.patch.object(
            ths_session.time, "monotonic", side_effect=lambda: fake_now[0]
        ):
            self.assertIsNone(ths_session.ths_query("market_data_block"))
            self.assertIsNone(ths_session.ths_query("market_data_block", "  "))
            self.assertIsNone(ths_session.ths_query("block_constituents"))
            self.assertEqual(calls["auth"], [])

            self.assertIsNone(ths_session.ths_query("ths_industry"))
            self.assertEqual(ths_session.get_ths_health()["tcp_consecutive_failures"], 1)
            fake_now[0] += 61.0
            # 半开期查未知板块返回 None：不误清零 tcp_consecutive_failures
            self.assertIsNone(ths_session.ths_query("market_data_block", "URFI881999"))
            self.assertEqual(ths_session.get_ths_health()["tcp_consecutive_failures"], 1)

    def test_no_direct_thsdk_import_outside_ths_session_and_no_qrcode(self):
        # 机械防回潮锁：除 ths_session.py 外，backend 生产代码禁止 import thsdk / from thsdk 或调用 THS()
        backend_dir = Path(__file__).resolve().parents[1] / "backend"
        offenders = []
        for py_file in sorted(backend_dir.rglob("*.py")):
            if py_file.name == "ths_session.py" or any(
                part in (".venv", "venv", "__pycache__", "site-packages") for part in py_file.parts
            ):
                continue
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name == "thsdk" or alias.name.startswith("thsdk."):
                            offenders.append(f"{py_file.name}:{node.lineno} import {alias.name}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    if node.module == "thsdk" or node.module.startswith("thsdk."):
                        offenders.append(f"{py_file.name}:{node.lineno} from {node.module} import ...")
                elif isinstance(node, ast.Call):
                    func = node.func
                    if (isinstance(func, ast.Name) and func.id == "THS") or (
                        isinstance(func, ast.Attribute) and func.attr == "THS"
                    ):
                        offenders.append(f"{py_file.name}:{node.lineno} THS()")
        self.assertEqual(offenders, [], f"发现绕过 ths_session 的直连调用: {offenders}")

        # 用户拍板无需扫码登录：ths_session 不得引用或调用 auth_qrcode
        session_tree = ast.parse(
            (backend_dir / "ths_session.py").read_text(encoding="utf-8"),
            filename="ths_session.py",
        )
        qr_hits = [
            node.lineno
            for node in ast.walk(session_tree)
            if (isinstance(node, ast.Attribute) and node.attr == "auth_qrcode")
            or (isinstance(node, ast.Name) and node.id == "auth_qrcode")
        ]
        self.assertEqual(qr_hits, [], f"ths_session.py 不得调用 auth_qrcode: {qr_hits}")

    def test_free_market_sources_uses_ths_session(self):
        import free_market_sources as fms

        sample = [
            {
                "股票代码": "000001.SZ",
                "股票简称": "平安银行",
                "所属同花顺行业": "金融-银行",
                "最新价": 11.25,
                "涨跌幅[20261218]": 1.35,
                "成交额[20261218]": 1_250_000_000.0,
            }
        ]
        with mock.patch.object(ths_session, "ths_query", return_value=sample) as m:
            frame = fms._fetch_thsdk_a_share_frame()
        m.assert_called_once_with("wencai_nlp", "A股今日涨跌幅，成交额，所属同花顺行业")
        self.assertIsNotNone(frame)
        self.assertEqual(len(frame), 1)
        self.assertEqual(frame.iloc[0]["ts_code"], "000001.SZ")
        self.assertEqual(frame.iloc[0]["industry"], "银行")

    def test_watchlist_push_and_monitor_negative_cache(self):
        import tushare_client as tc
        import watchlist_monitor as wm
        import watchlist_push as wp

        with tc._cache_lock:
            tc._cache.pop("ths-industry-index", None)
        with mock.patch.object(ths_session, "ths_query", return_value=None) as m_push, mock.patch(
            "watchlist_push.importlib.util.find_spec", return_value=object()
        ):
            self.assertEqual(wp._ths_industry_index(), {})
            self.assertEqual(wp._ths_industry_index(), {})
            self.assertEqual(m_push.call_count, 1)

        with wm._ths_mainnet_lock:
            wm._ths_mainnet_cache.update({"at": 0.0, "neg_at": 0.0, "day": "", "map": None})
        with mock.patch.object(ths_session, "ths_query", return_value=None) as m_mon, mock.patch(
            "importlib.util.find_spec", return_value=object()
        ):
            self.assertIsNone(wm._ths_mainnet_map("2026-12-18"))
            self.assertIsNone(wm._ths_mainnet_map("2026-12-18"))
            self.assertEqual(m_mon.call_count, 1)

    def test_source_routing_reflects_ths_cooldown_and_premarket_gate(self):
        from datetime import datetime, timezone
        from zoneinfo import ZoneInfo
        import market_sources

        fake_now = [2000.0]
        mod, _ = _make_fake_thsdk(wencai_outcomes=[RuntimeError("wencai timeout")])
        with mock.patch.dict("sys.modules", {"thsdk": mod}), mock.patch.object(
            ths_session.time, "monotonic", side_effect=lambda: fake_now[0]
        ), mock.patch("market_sources.importlib.util.find_spec", return_value=object()):
            ths_session.ths_query("wencai_nlp", "q")
            routing = market_sources.build_source_routing({"status": "ready", "status_label": "正常"})
        thsdk_item = next(item for item in routing if item["key"] == "thsdk")
        self.assertFalse(thsdk_item["active"])
        self.assertEqual(thsdk_item["status"], "unavailable")
        self.assertIn("冷却", thsdk_item["status_label"])

        tz = ZoneInfo("Asia/Shanghai")
        self.assertFalse(market_sources._is_ths_tier_fetch_window("2026-12-18", datetime(2026, 12, 18, 9, 24, tzinfo=tz)))
        self.assertTrue(market_sources._is_ths_tier_fetch_window("2026-12-18", datetime(2026, 12, 18, 9, 30, tzinfo=tz)))
        self.assertTrue(market_sources._is_ths_tier_fetch_window("2026-12-18", datetime(2026, 12, 18, 15, 5, tzinfo=tz)))
        self.assertTrue(market_sources._is_ths_tier_fetch_window("2026-12-17", datetime(2026, 12, 18, 0, 5, tzinfo=tz)))
        self.assertFalse(market_sources._is_ths_tier_fetch_window("2026-12-18", datetime(2026, 12, 18, 1, 24, tzinfo=timezone.utc)))
        self.assertTrue(market_sources._is_ths_tier_fetch_window("2026-12-18", datetime(2026, 12, 18, 1, 30, tzinfo=timezone.utc)))
        # 冷却到期后半开未探针前不伪报 ready
        with mock.patch.object(ths_session.time, "monotonic", return_value=fake_now[0] + 61.0):
            self.assertEqual(ths_session.get_ths_health()["state"], "degraded")


if __name__ == "__main__":
    unittest.main()
