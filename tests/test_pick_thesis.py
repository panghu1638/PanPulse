# -*- coding: utf-8 -*-
"""入选条件跟踪（块2一期 2026-09-08）：条件取自 note 预注册数字，状态判定纯函数 + refresh 落库。"""
import sqlite3
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import pick_thesis


def _row(note: str, entry: float, dr_json: str):
    return {"note": note, "entry_close": entry, "day_returns": dr_json}


class Eval13Test(unittest.TestCase):
    def test_support_states(self):
        # 2026-10-30 审查 C6：支撑价由调用方传入（frozen_support 快照），
        # 不再从 note 现场解析——note 可改，判决不可改
        ev = pick_thesis._eval_13
        parse = pick_thesis._parse_support
        # 数据不足：还没评估
        self.assertEqual(ev(_row("支撑10.00(收盘破位即弃) x", 10.5, "[]"), [], parse("支撑10.00"))[0], "数据不足")
        # 条件失效：第2天收盘 9.36 < 10.00
        r = ev(_row("支撑10.00 x", 10.4, "[1.0, -10.0]"), [1.0, -10.0], parse("支撑10.00"))
        self.assertEqual(r[0], "条件失效")
        self.assertIn("第2天", r[1])
        # 走弱：支撑守住但最深 -6%
        r = ev(_row("支撑9.00 x", 10.0, "[1.0, -6.0, 2.0]"), [1.0, -6.0, 2.0], parse("支撑9.00"))
        self.assertEqual(r[0], "走弱")
        # 符合预期
        r = ev(_row("支撑9.00 x", 10.0, "[1.0, -2.0, 3.0]"), [1.0, -2.0, 3.0], parse("支撑9.00"))
        self.assertEqual(r[0], "符合预期")
        # 无冻结支撑价（非本器票）→ None；畸形数字按无阈值（不抛异常）
        self.assertIsNone(ev(_row("无锚点", 10.0, "[1.0]"), [1.0], None))
        self.assertIsNone(parse("支撑9.9.9(收盘破位即弃)"))
        self.assertIsNone(parse("无锚点"))


class Eval18Test(unittest.TestCase):
    def test_promotion_proxy_states(self):
        ev = pick_thesis._eval_18
        self.assertEqual(ev({"note": "2板·x"}, [])[0], "数据不足")
        self.assertEqual(ev({"note": "2板·x"}, [6.0])[0], "符合预期")   # 次日大涨≈晋级
        self.assertEqual(ev({"note": "2板·x"}, [-9.0])[0], "条件失效")  # 断板大阴
        self.assertEqual(ev({"note": "2板·x"}, [-4.5])[0], "走弱")     # 晋级失败大跌
        self.assertEqual(ev({"note": "2板·x"}, [1.0])[0], "待验证")    # 横盘


class Eval22Test(unittest.TestCase):
    def test_rewick_and_break_states(self):
        ev = pick_thesis._eval_22
        self.assertEqual(ev({"note": "x"}, [], False)[0], "数据不足")
        self.assertEqual(ev({"note": "x"}, [1.0], True)[0], "符合预期")   # 再入选=资金持续
        self.assertEqual(ev({"note": "x"}, [-6.0], False)[0], "条件失效")
        self.assertEqual(ev({"note": "x"}, [-3.5], False)[0], "走弱")
        self.assertEqual(ev({"note": "x"}, [1.0], False)[0], "待验证")


class RefreshTest(unittest.TestCase):
    def _conn(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute(
            """CREATE TABLE screener_picks (
                id INTEGER PRIMARY KEY, screener_id INTEGER, pick_date TEXT, symbol TEXT,
                note TEXT DEFAULT '', entry_close REAL, day_returns TEXT DEFAULT '',
                settled INTEGER DEFAULT 0, unbuyable INTEGER DEFAULT 0)"""
        )
        return conn

    def test_refresh_upsert_and_map(self):
        conn = self._conn()
        conn.executemany(
            "INSERT INTO screener_picks (screener_id, pick_date, symbol, note, entry_close, day_returns) "
            "VALUES (?,?,?,?,?,?)",
            [
                (13, "2026-09-08", "300001", "支撑10.00(收盘破位即弃) x", 10.5, "[1.0, -2.0]"),
                (13, "2026-09-08", "300002", "支撑9.00 x", 10.0, "[]"),          # 数据不足
                (22, "2026-09-08", "300003", "今日净流入 x", 10.0, "[1.0]"),
                (22, "2026-09-09", "300003", "今日净流入 x", 10.2, "[]"),        # 再入选
            ],
        )
        self.assertEqual(pick_thesis.refresh_thesis_statuses(13, conn), 2)
        self.assertEqual(pick_thesis.refresh_thesis_statuses(22, conn), 2)
        m13 = pick_thesis.get_thesis_map(13, conn)
        self.assertEqual(m13["300001@2026-09-08"]["status"], "符合预期")
        self.assertEqual(m13["300002@2026-09-08"]["status"], "数据不足")
        m22 = pick_thesis.get_thesis_map(22, conn)
        # 300003 在 09-08 之后（09-09）再次入选 → 资金持续
        self.assertEqual(m22["300003@2026-09-08"]["status"], "符合预期")
        # 非 THESIS 器零操作
        self.assertEqual(pick_thesis.refresh_thesis_statuses(2, conn), 0)
        # 幂等：重跑数量不变
        self.assertEqual(pick_thesis.refresh_thesis_statuses(13, conn), 2)


if __name__ == "__main__":
    unittest.main()
