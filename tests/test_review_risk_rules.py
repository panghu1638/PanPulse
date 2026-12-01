import unittest

from fastapi import HTTPException

from backend.reviews_api import _validate_hard_risk_rules


class ReviewHardRiskRuleTests(unittest.TestCase):
    def test_forged_body_permission_no_longer_trusted(self):
        """护栏补强建议1（2026-11-03）：请求体 tomorrow_permission 已不可信——
        伪造 forbidden 也不再由 _validate_hard_risk_rules 拦（否则双口径），
        权限硬闸整体迁移到 _server_buy_permission（服务端自取，覆盖见
        tests/test_review_server_gates.py）。本用例锁定：body 权限字段对
        硬规则不再起作用，且非法动作依旧被拦。"""
        # body 声称 forbidden：不再由 body 拦（伪造/不传都交服务端闸）
        _validate_hard_risk_rules({"tomorrow_permission": "forbidden", "next_action": "buy"})
        with self.assertRaises(HTTPException):
            _validate_hard_risk_rules({"logic_status": "invalid", "next_action": "hold"})

    def test_invalid_logic_only_allows_reduce_or_sell(self):
        with self.assertRaises(HTTPException):
            _validate_hard_risk_rules({"logic_status": "invalid", "next_action": "hold"})
        _validate_hard_risk_rules({"logic_status": "invalid", "next_action": "sell"})

    def test_holding_without_stop_cannot_be_passively_saved(self):
        with self.assertRaises(HTTPException):
            _validate_hard_risk_rules({"position_status": "holding", "next_action": "observe"})
        _validate_hard_risk_rules({"position_status": "holding", "next_action": "reduce"})


if __name__ == "__main__":
    unittest.main()
