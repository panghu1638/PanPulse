# -*- coding: utf-8 -*-
"""D层 竞价否决 + 淘股吧采集解析：纯规则/纯解析锁（不碰网络与真实库）。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from auction_veto import late_rebound_stocks, yizi_wave_families
from tgb_client import parse_crowd_html


def _s(sym, name, *, opens=0, first="09:57", last="09:57", theme="题材A"):
    return {"symbol": sym, "name": name, "open_count": opens,
            "first_limit_time": first, "last_limit_time": last,
            "concept": theme, "industry": "行业X"}


class LateReboundTest(unittest.TestCase):
    def test_late_reseal_detected(self):
        """开板≥1（分歧）+ 尾盘≥14:00 回封（转一致）→ 命中。"""
        pool = [_s("600001", "甲", opens=2, first="09:40", last="14:35")]
        out = late_rebound_stocks(pool)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["name"], "甲")

    def test_early_reseal_not_counted(self):
        """上午开板上午回封：分歧转一致发生在盘中，不是尾盘信号。"""
        pool = [_s("600001", "甲", opens=2, first="09:40", last="10:30")]
        self.assertEqual(late_rebound_stocks(pool), [])

    def test_never_opened_not_counted(self):
        """没开过板的硬板（open_count=0）不算分歧。"""
        pool = [_s("600001", "甲", opens=0, first="14:00", last="14:00")]
        self.assertEqual(late_rebound_stocks(pool), [])


class YiziWaveTest(unittest.TestCase):
    def test_yizi_wave_with_news(self):
        """同题材一字≥5家 + 快讯点名 → 一字潮·消息驱动。"""
        pool = [_s(f"600{i:03d}", f"股{i}", first="09:25", theme="地产")
                for i in range(5)]
        out = yizi_wave_families(pool, "政策刺激 地产链大涨 某地产公司公告")
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["theme"], "地产")
        self.assertTrue(out[0]["news_driven"])

    def test_yizi_wave_without_news(self):
        pool = [_s(f"600{i:03d}", f"股{i}", first="09:25", theme="地产")
                for i in range(6)]
        out = yizi_wave_families(pool, "")
        self.assertEqual(len(out), 1)
        self.assertFalse(out[0]["news_driven"])

    def test_below_threshold_not_wave(self):
        pool = [_s(f"600{i:03d}", f"股{i}", first="09:25", theme="地产")
                for i in range(4)]
        self.assertEqual(yizi_wave_families(pool, "地产"), [])

    def test_news_text_for_date_uses_strict_window_and_excludes_detail(self):
        """P0-3：_news_text_for_date 只取 [前日15:00, 当日15:05) 且只拼标题+板块片，不泄未来新闻。"""
        from datetime import datetime
        from unittest import mock
        from zoneinfo import ZoneInfo
        import auction_veto

        tz = ZoneInfo("Asia/Shanghai")
        ts = lambda s: int(datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=tz).timestamp() * 1000)
        snapshot_items = [
            {"title": "隔夜地产利好", "detail": "无关长正文提及半导体", "timestamp": ts("2026-12-08 20:00:00"),
             "board_hits": [{"sector": "房地产开发"}]},
            {"title": "盘前量子催化", "detail": "长正文提及机器人", "timestamp": ts("2026-12-09 08:30:00"),
             "board_hits": []},
            {"title": "次日未来新闻", "detail": "", "timestamp": ts("2026-12-10 09:00:00"), "board_hits": []},
            {"title": "太早历史新闻", "detail": "", "timestamp": ts("2026-12-08 10:00:00"), "board_hits": []},
        ]
        with mock.patch("news_api.history_snapshot", return_value=snapshot_items):
            text = auction_veto._news_text_for_date("2026-12-09")

        self.assertIn("隔夜地产利好", text)
        self.assertIn("房地产开发", text)
        self.assertIn("盘前量子催化", text)
        self.assertNotIn("次日未来新闻", text)
        self.assertNotIn("太早历史新闻", text)
        self.assertNotIn("无关长正文提及半导体", text)


_CROWD_HTML = """
<html><body>
<div id="hotStockModule">
  <div class="hot-shock-list">
    <div class="left shock-list-data">
      <a href="/quotes/sz002354" target="_blank">天娱数科</a>
      <p class="red">8.45/+8.75%</p>
    </div>
    <div class="right">894人买入</div>
  </div>
  <div class="hot-shock-list">
    <div class="left shock-list-data">
      <a href="/quotes/sh600127" target="_blank">金健米业</a>
      <p class="green">12.3/-2.92%</p>
    </div>
    <div class="right">766人买入</div>
  </div>
</div>
</body></html>
"""


class ParseCrowdHtmlTest(unittest.TestCase):
    def test_parses_real_structure(self):
        """2026-09-06 实测页面结构：.hot-shock-list 块 → 名称/涨跌/人数。"""
        out = parse_crowd_html(_CROWD_HTML)
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["symbol"], "002354")
        self.assertEqual(out[0]["name"], "天娱数科")
        self.assertEqual(out[0]["pct_chg"], 8.75)
        self.assertEqual(out[0]["buyers"], 894)
        self.assertEqual(out[1]["symbol"], "600127")
        self.assertEqual(out[1]["pct_chg"], -2.92)

    def test_empty_html_returns_empty(self):
        self.assertEqual(parse_crowd_html("<html></html>"), [])


if __name__ == "__main__":
    unittest.main()
