"""THS 共享会话池测试（2026-10-22 L3）。

覆盖：复用（单次注册多次查询）/ 失效自愈重建 / 两试全败 fail-closed /
非 list 返回按 None 降级语义。
"""
import sys
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import ths_session


def _fake_ths(connect_results, query_results):
    """构造 THS 假类：connect/query 按序列返回结果。"""
    instances = []

    class FakeResp:
        def __init__(self, success, data, error=""):
            self.success = success
            self.data = data
            self.error = error

    class FakeTHS:
        def __init__(self):
            self.n = len(instances)
            instances.append(self)
            self.connected = False
            self.disconnected = False

        def connect(self, max_retries=1):
            ok = connect_results[min(self.n, len(connect_results) - 1)]
            self.connected = bool(ok)
            return FakeResp(ok, None, "" if ok else "连接失败")

        def wencai_nlp(self, query):
            if not self.connected:
                raise RuntimeError("未连接")
            item = query_results[min(self.n, len(query_results) - 1)]
            return FakeResp(item[0], item[1], item[2])

        def disconnect(self):
            self.disconnected = True

    return FakeTHS, instances


class ThsSessionTest(unittest.TestCase):
    def setUp(self):
        ths_session.ths_reset()

    def tearDown(self):
        ths_session.ths_reset()

    def _patch(self, connect_results, query_results):
        cls, instances = _fake_ths(connect_results, query_results)
        mod = mock.MagicMock(THS=cls)
        return mock.patch.dict("sys.modules", {"thsdk": mod}), instances

    def test_reuse_single_connection(self):
        # 两次查询只注册 1 次连接（复用），不 disconnect
        patcher, instances = self._patch([True], [(True, [{"a": 1}], "")])
        with patcher:
            self.assertEqual(ths_session.ths_query("wencai_nlp", "q1"), [{"a": 1}])
            self.assertEqual(ths_session.ths_query("wencai_nlp", "q2"), [{"a": 1}])
        self.assertEqual(len(instances), 1)
        self.assertFalse(instances[0].disconnected)

    def test_rebuild_on_query_failure(self):
        # 首会话查询失败 → 销毁重建 → 新会话成功
        patcher, instances = self._patch(
            [True, True], [(False, None, "会话失效"), (True, [{"b": 2}], "")])
        with patcher:
            self.assertEqual(ths_session.ths_query("wencai_nlp", "q"), [{"b": 2}])
        self.assertEqual(len(instances), 2)
        self.assertTrue(instances[0].disconnected)

    def test_both_attempts_failed_returns_none(self):
        # 两试全败 → None（fail-closed），会话清空待下轮重建
        patcher, instances = self._patch(
            [False, False], [(False, None, "限流")])
        with patcher:
            self.assertIsNone(ths_session.ths_query("wencai_nlp", "q"))
        self.assertEqual(len(instances), 2)
        self.assertIsNone(ths_session._client)

    def test_connect_success_then_query_fail_then_rebuild(self):
        # 连接成功但查询抛异常（服务端踢会话）→ 重建后成功
        cls_calls = []

        class FlakyTHS:
            def __init__(self):
                cls_calls.append(self)
                self.connected = False
                self.disconnected = False

            def connect(self, max_retries=1):
                self.connected = True
                return mock.MagicMock(success=True)

            def wencai_nlp(self, query):
                if len(cls_calls) == 1:
                    raise RuntimeError("connection reset")
                return mock.MagicMock(success=True, data=[{"c": 3}])

            def disconnect(self):
                self.disconnected = True

        mod = mock.MagicMock(THS=FlakyTHS)
        with mock.patch.dict("sys.modules", {"thsdk": mod}):
            self.assertEqual(ths_session.ths_query("wencai_nlp", "q"), [{"c": 3}])
        self.assertEqual(len(cls_calls), 2)
        self.assertTrue(cls_calls[0].disconnected)
        self.assertFalse(cls_calls[1].disconnected)


if __name__ == "__main__":
    unittest.main()
