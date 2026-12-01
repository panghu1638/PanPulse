"""淘股吧题材淘金·盘中蒸馏测试（2026-10-26）。

纯函数（打分/共振/窗口/解析）直测；网络层与 openclaw/飞书一律 mock；
落库走 tmp 库（monkeypatch db.DB_PATH），不触生产库。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime

import pytest

import db as db_mod
import tgb_intraday_distiller as distiller


# ---------------------------------------------------------------- 样本工厂

def api_item(name="游戏", sort=1, sort_history=57, ratio=1.05, limit_ups=2,
             up=26, down=5, popular=4702.19, dragon="盛天网络",
             dragon_label="6天3板", rate_label=None, label=None):
    return {
        "materialSeq": 301,
        "materialName": name,
        "label": label,
        "limitUpStocks": limit_ups,
        "downNum": down,
        "upNum": up,
        "sort": sort,
        "sortHistory": sort_history,
        "materialAmountRatio": ratio,
        "hotFlag": "N",
        "rateLabel": rate_label,
        "listMsg": [{
            "msgTime": 1793039401344,
            "materialRate": 2.98,
            "humanDragon": {
                "fullCode": "sz300494", "stockName": dragon, "label": dragon_label,
            } if dragon else None,
            "middleTroops": None,
            "dayDragon": None,
            "popularValue": popular,
        }],
    }


def theme(name="游戏", jump=56, ratio=1.05, limit_ups=2, popular_rank=1,
          dragon_name="盛天网络", dragon_label="6天3板", sort=1, sort_history=57):
    return {
        "material_name": name, "label": "", "sort": sort,
        "sort_history": sort_history, "rank_jump": jump,
        "amount_ratio": ratio, "limit_ups": limit_ups, "up_num": 26, "down_num": 5,
        "popular_value": 4702.19, "popular_rank": popular_rank,
        "dragon_code": "300494", "dragon_name": dragon_name,
        "dragon_label": dragon_label, "middle_troops": None, "day_dragon": None,
        "rate_label": None, "material_rate": 2.98,
    }


# ---------------------------------------------------------------- 纯函数

class TestIsIntradayWindow:
    def test_morning_and_afternoon_windows(self):
        assert distiller.is_intraday_window(datetime(2026, 10, 26, 9, 35))
        assert distiller.is_intraday_window(datetime(2026, 10, 26, 11, 35))
        assert distiller.is_intraday_window(datetime(2026, 10, 26, 13, 0))
        assert distiller.is_intraday_window(datetime(2026, 10, 26, 14, 50))

    def test_out_of_window(self):
        assert not distiller.is_intraday_window(datetime(2026, 10, 26, 9, 34))
        assert not distiller.is_intraday_window(datetime(2026, 10, 26, 11, 36))
        assert not distiller.is_intraday_window(datetime(2026, 10, 26, 12, 0))
        assert not distiller.is_intraday_window(datetime(2026, 10, 26, 14, 51))
        assert not distiller.is_intraday_window(datetime(2026, 10, 26, 15, 30))

    def test_weekend_never(self):
        assert not distiller.is_intraday_window(datetime(2026, 10, 25, 10, 0))


class TestDetectThemeBuyPoints:
    def test_jump_popularity_dragon_signal(self):
        """实测样本：游戏 57→1 跃升56 + 人气第1 + 龙头带高度 = 4 分出信号。"""
        sigs = distiller.detect_theme_buy_points([theme()])
        assert len(sigs) == 1
        s = sigs[0]
        assert s["name"] == "游戏" and s["score"] == 5
        assert not s["strong"]
        assert "跃升56位" in s["reason"] and "人气第1" in s["reason"]
        assert "盛天网络" in s["reason"]

    def test_strong_when_full_house(self):
        sigs = distiller.detect_theme_buy_points(
            [theme(jump=40, ratio=2.1, limit_ups=3, popular_rank=2)])
        assert sigs[0]["score"] == 8 and sigs[0]["strong"]

    def test_low_score_no_signal(self):
        """无跃升无量比的存量题材（jump=0、ratio=1.05、涨停2）只有 2 分，不出。"""
        assert distiller.detect_theme_buy_points(
            [theme(jump=0, sort=1, sort_history=1)]) == []

    def test_no_history_no_jump_points(self):
        """sortHistory=None（新题材）不算跃升分，靠其余项。"""
        s = distiller.detect_theme_buy_points(
            [theme(sort=None, sort_history=None, jump=0, ratio=2.2, limit_ups=3,
                   popular_rank=1, dragon_label="首板")])
        assert len(s) == 1 and s[0]["score"] == 6

    def test_sorted_by_score_desc(self):
        sigs = distiller.detect_theme_buy_points([
            theme(name="弱信号", jump=9, ratio=1.4, popular_rank=None,
                  dragon_label=None),          # 1+1 = 2? 跃升1分+量比1分=2 → 不出
            theme(name="强信号", jump=56, ratio=2.0, limit_ups=3, popular_rank=1),
        ])
        assert [s["name"] for s in sigs] == ["强信号"]

    def test_empty_name_skipped(self):
        assert distiller.detect_theme_buy_points([theme(name="  ")]) == []


class TestMainlineResonance:
    def test_bidirectional_substring_match_and_bonus(self):
        sigs = distiller.detect_theme_buy_points([theme(name="游戏传媒")])
        before = sigs[0]["score"]
        distiller.annotate_mainline_resonance(sigs, ["游戏", "机器人"])
        assert sigs[0]["resonance"] == "游戏"
        assert sigs[0]["score"] == before + 1

    def test_reverse_direction_match(self):
        sigs = [{"kind": "theme_buy", "name": "游戏", "score": 4.0,
                 "strong": False, "reason": "", "resonance": ""}]
        distiller.annotate_mainline_resonance(sigs, ["网络游戏概念"])
        assert sigs[0]["resonance"] == "网络游戏概念"

    def test_no_match_no_bonus(self):
        sigs = distiller.detect_theme_buy_points([theme()])
        before = sigs[0]["score"]
        distiller.annotate_mainline_resonance(sigs, ["煤炭", "保险"])
        assert sigs[0].get("resonance", "") == "" and sigs[0]["score"] == before


class TestOpenclawBinResolve:
    """2026-10-27 P0：launchd 后端 PATH 无 /opt/homebrew/bin，
    which 恒 None → 须绝对路径兜底，否则两层蒸馏整日静默跳过。"""

    def test_which_wins(self, monkeypatch):
        monkeypatch.setattr(distiller.shutil, "which", lambda n: "/x/openclaw")
        assert distiller._resolve_openclaw_bin() == "/x/openclaw"

    def test_fallback_when_which_none(self, monkeypatch):
        monkeypatch.setattr(distiller.shutil, "which", lambda n: None)
        monkeypatch.setattr(distiller.os.path, "exists",
                            lambda p: p == "/opt/homebrew/bin/openclaw")
        assert distiller._resolve_openclaw_bin() == "/opt/homebrew/bin/openclaw"

    def test_none_when_absent(self, monkeypatch):
        monkeypatch.setattr(distiller.shutil, "which", lambda n: None)
        monkeypatch.setattr(distiller.os.path, "exists", lambda p: False)
        assert distiller._resolve_openclaw_bin() is None

    def test_subprocess_env_injects_homebrew(self, monkeypatch):
        """openclaw 启动器 #!/usr/bin/env node：子进程 env 必须带 homebrew
        PATH，否则 launchd 默认 PATH 下 rc=127（11:04 实锤）。"""
        monkeypatch.setattr(distiller.os, "environ",
                            {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"})
        env = distiller._build_openclaw_env()
        assert env["PATH"] == ("/opt/homebrew/bin:/usr/local/bin:"
                               "/usr/bin:/bin:/usr/sbin:/sbin")


class TestOpenclawParsing:
    def test_extract_openclaw_text_payloads_shape(self):
        """实测 2026-10-27 openclaw --json 真实形状：result.payloads[].text。"""
        payload = {"result": {"payloads": [
            {"text": '```json\n{"narratives":{"游戏":"ok"}}\n```', "mediaUrl": None},
        ]}}
        assert distiller.extract_openclaw_text(payload).startswith("```json")

    def test_extract_openclaw_text_gateway_shape(self):
        payload = {"ok": True, "result": {
            "terminalReply": {"disposition": "visible", "text": '```json\n{"narratives":{"游戏":"ok"}}\n```'}}}
        assert distiller.extract_openclaw_text(payload).startswith("```json")

    def test_extract_fallback_paths(self):
        assert distiller.extract_openclaw_text({"terminalReply": {"text": "B"}}) == "B"
        assert distiller.extract_openclaw_text({"result": {"text": "C"}}) == "C"
        assert distiller.extract_openclaw_text({}) == ""

    def test_parse_narrative_fenced(self):
        out = distiller.parse_narrative_json(
            '前置废话\n```json\n{"narratives":{"游戏":"人气第一看承接","煤炭":"回避"}}\n```\n后置')
        assert out == {"游戏": "人气第一看承接", "煤炭": "回避"}

    def test_parse_narrative_bare_json(self):
        assert distiller.parse_narrative_json('{"narratives":{"A":"x"}}') == {"A": "x"}

    def test_parse_narrative_garbage(self):
        assert distiller.parse_narrative_json("我认为游戏不错") == {}
        assert distiller.parse_narrative_json("") == {}
        assert distiller.parse_narrative_json('{"other":1}') == {}
        assert distiller.parse_narrative_json('{"narratives":{"A":""}}') == {}

    def test_build_prompt_contains_signals(self):
        sigs = distiller.detect_theme_buy_points([theme()])
        prompt = distiller.build_distill_prompt(sigs)
        assert "游戏" in prompt and "narratives" in prompt and "80字" in prompt


class TestFetchThemeRanking:
    def test_norm_and_popular_rank(self, monkeypatch):
        class Resp:
            def raise_for_status(self): return None
            def json(self):
                return {"status": True, "dto": {"list": [
                    api_item(name="甲", popular=100.0),
                    api_item(name="乙", popular=999.0, sort_history=None,
                             dragon=None),
                    api_item(name="丙", popular=None),
                ]}}

        monkeypatch.setattr(distiller.requests, "post",
                            lambda *a, **k: Resp())
        themes = distiller.fetch_theme_ranking()
        assert [t["material_name"] for t in themes] == ["甲", "乙", "丙"]
        by = {t["material_name"]: t for t in themes}
        assert by["乙"]["popular_rank"] == 1 and by["甲"]["popular_rank"] == 2
        assert by["丙"]["popular_rank"] is None
        assert by["甲"]["dragon_code"] == "300494"
        assert by["甲"]["rank_jump"] == 56 and by["乙"]["rank_jump"] == 0

    def test_fetch_failure_returns_empty(self, monkeypatch):
        def boom(*a, **k):
            raise RuntimeError("network down")

        monkeypatch.setattr(distiller.requests, "post", boom)
        assert distiller.fetch_theme_ranking() == []

    def test_empty_list_returns_empty(self, monkeypatch):
        class Resp:
            def raise_for_status(self): return None
            def json(self): return {"dto": {"list": []}}

        monkeypatch.setattr(distiller.requests, "post", lambda *a, **k: Resp())
        assert distiller.fetch_theme_ranking() == []


# ---------------------------------------------------------------- 网站内容层

FEED_HTML = """
<div>
  <div class="index-content-lists mContentGio_1" data-topicID="1">
    <div class="listscontent-user"><a href="/blog/1"><span class="left">连板龙头作手</span></a></div>
    <div class="listscontent-tittle"><a href="/a/x">10.26周一复盘｜大业断、冰山倒：机器人只看3板活口</a></div>
    <div class="listscontent-zaiyao"><div class="listscontent-text">摘要文字机器人分歧</div></div>
    <div class="listscontent-data"><span class="left"><span>2757</span>阅读 · </span>
      <span><span>47</span>评论 · </span><span>10-26</span></div>
  </div>
  <div class="index-content-lists mContentGio_1" data-topicID="2">
    <div class="listscontent-user"><a href="/blog/2"><span class="left">老帖作者</span></a></div>
    <div class="listscontent-tittle"><a href="/a/y">股市基础篇</a></div>
    <div class="listscontent-data"><span class="left"><span>9999</span>阅读 · </span>
      <span><span>8</span>评论 · </span><span>04-11</span></div>
  </div>
  <div class="index-content-lists mContentGio_1" data-topicID="3">
    <div class="listscontent-user"><a href="/blog/3"><span class="left">陈仙水</span></a></div>
    <div class="listscontent-tittle"><a href="/a/z">10月27日：襄阳轴承3PK林州重机3</a></div>
    <div class="listscontent-data"><span><span>603</span>阅读 · </span>
      <span><span>8</span>评论 · </span><span>10-26</span></div>
  </div>
</div>
"""


class TestWebLayer:
    def test_parse_m_feed_filters_old_posts(self):
        items = distiller.parse_m_feed(FEED_HTML, keep_mmdd={"10-26", "10-27"})
        # 陈旧常青贴（04-11）被滤掉，仅保留新鲜贴且保序
        assert [i["title"] for i in items] == [
            "10.26周一复盘｜大业断、冰山倒：机器人只看3板活口",
            "10月27日：襄阳轴承3PK林州重机3"]
        first = items[0]
        assert first["author"] == "连板龙头作手"
        assert first["reads"] == "2757" and first["comments"] == "47"
        assert first["date"] == "10-26"
        assert "机器人" in first["summary"]

    def test_parse_m_feed_keep_all_when_no_filter(self):
        items = distiller.parse_m_feed(FEED_HTML)
        assert len(items) == 3

    def test_recent_mmdd_window(self):
        keep = distiller._recent_mmdd(datetime(2026, 10, 27), days=4)
        assert keep == {"10-27", "10-26", "10-25", "10-24"}

    def test_fetch_web_feed_failure_empty(self, monkeypatch):
        def boom(*a, **k):
            raise RuntimeError("down")

        monkeypatch.setattr(distiller.requests, "get", boom)
        assert distiller.fetch_web_feed() == []

    def test_build_web_context_contains_all_layers(self):
        feed = distiller.parse_m_feed(FEED_HTML, keep_mmdd={"10-26"})
        ctx = distiller.build_web_distill_context(
            "2026-10-27", feed,
            [{"name": "大业股份", "buyers": 1530}],
            [{"name": "物理AI", "score": 4.0, "reason": "人气第一"}])
        assert "连板龙头作手" in ctx and "大业断" in ctx
        assert "大业股份 1530人" in ctx
        assert "物理AI" in ctx and "待蒸馏问题" in ctx

    def test_store_web_report_roundtrip(self, tmp_db):
        distiller.store_web_report("2026-10-27", "报告正文", [{"author": "a"}])
        snap = distiller.get_intraday_snapshot()
        assert snap["web_report"] == "报告正文"

    def test_distill_web_layer_full_chain(self, tmp_db, monkeypatch):
        monkeypatch.setattr(distiller, "fetch_web_feed", lambda: [
            {"date": "10-26", "author": "作手", "title": "t", "reads": "1",
             "comments": "2", "summary": "s"}])
        import tgb_client
        monkeypatch.setattr(tgb_client, "fetch_crowd_top5",
                            lambda: [{"name": "大业股份", "buyers": 1530}])
        monkeypatch.setattr(distiller, "distill_web_via_openclaw",
                            lambda td, feed, crowd, sigs: "社区共识：机器人")
        out = distiller.distill_web_layer("2026-10-27", [])
        assert out == "社区共识：机器人"
        assert distiller.get_intraday_snapshot()["web_report"] == "社区共识：机器人"

    def test_distill_web_layer_failure_returns_empty_not_raise(self, tmp_db, monkeypatch):
        def boom(*a, **k):
            raise RuntimeError("feed down")

        monkeypatch.setattr(distiller, "fetch_web_feed", boom)
        assert distiller.distill_web_layer("2026-10-27", []) == ""

    def test_sync_runs_web_layer_after_signals(self, tmp_db, monkeypatch):
        """调度链：distill=True 时网站层随信号一起蒸馏；feed 空则跳过不炸。"""
        monkeypatch.setattr(distiller, "fetch_theme_ranking", lambda: [theme()])
        monkeypatch.setattr(distiller, "_mainline_sectors_today", lambda td: [])
        monkeypatch.setattr(distiller, "distill_via_openclaw", lambda sigs: {})
        calls = {}

        def fake_web(td, sigs):
            calls["td"] = td
            return "web报告"

        monkeypatch.setattr(distiller, "distill_web_layer", fake_web)
        import intraday_alerts
        monkeypatch.setattr(intraday_alerts, "push_feishu", lambda t: True)
        out = distiller.sync_intraday("20261027")
        assert out["signals"] == 1 and calls["td"] == "2026-10-27"


# ---------------------------------------------------------------- 落库与调度链

@pytest.fixture()
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "DB_PATH", str(tmp_path / "reviews.db"))
    yield


class TestStoreAndSync:
    def test_store_signals_idempotent_narrative_kept(self, tmp_db):
        sigs = distiller.detect_theme_buy_points([theme()])
        fresh1 = distiller.store_signals(
            "2026-10-26", "10:00:00", sigs, {"游戏": "LLM蒸馏叙述"})
        assert len(fresh1) == 1
        # 第二轮无 narratives 传入：不覆盖已有叙述，且不再算新信号
        fresh2 = distiller.store_signals("2026-10-26", "10:10:00", sigs, {})
        assert fresh2 == []
        snap = distiller.get_intraday_snapshot()
        assert snap["available"] and snap["signals"][0]["narrative"] == "LLM蒸馏叙述"
        assert snap["captured_at"] == "10:10:00"

    def test_store_themes_snapshot_rounds(self, tmp_db):
        distiller.store_themes("2026-10-26", "10:00:00", [theme()], {"游戏": 4.0})
        distiller.store_themes("2026-10-26", "10:10:00", [theme()], {"游戏": 4.0})
        conn = sqlite3.connect(db_mod.DB_PATH)
        n = conn.execute(
            "SELECT COUNT(*) FROM tgb_intraday_themes WHERE trade_date='2026-10-26'"
        ).fetchone()[0]
        assert n == 2  # 两个 captured_at 快照共存
        conn.close()

    def test_sync_intraday_full_chain(self, tmp_db, monkeypatch):
        calls = {}

        monkeypatch.setattr(distiller, "fetch_theme_ranking", lambda: [
            theme(), theme(name="弱题材", jump=0, sort=2, sort_history=2,
                           popular_rank=6, dragon_label=None)])
        monkeypatch.setattr(distiller, "_mainline_sectors_today",
                            lambda td: ["游戏"])
        monkeypatch.setattr(distiller, "distill_via_openclaw",
                            lambda sigs: calls.setdefault("n", True)
                            and {"游戏": "低吸看分时承接"})
        monkeypatch.setattr(distiller, "distill_web_layer",
                            lambda td, sigs: "")
        pushed_texts = []
        import intraday_alerts
        monkeypatch.setattr(intraday_alerts, "push_feishu",
                            lambda t: pushed_texts.append(t) or True)

        out = distiller.sync_intraday("20261026")
        assert out["themes"] == 2 and out["signals"] == 1
        assert out["fresh"] == 1 and out["pushed"] == 1
        assert any("共振主线:游戏" in t for t in pushed_texts)
        snap = distiller.get_intraday_snapshot()
        sig = snap["signals"][0]
        assert sig["name"] == "游戏" and sig["score"] == 6  # 5 分 + 共振 1
        assert sig["narrative"] == "低吸看分时承接"

        # 第二轮同信号：不重推（fresh=0）
        out2 = distiller.sync_intraday("20261026")
        assert out2["fresh"] == 0 and out2["pushed"] == 0

    def test_sync_intraday_source_failure(self, tmp_db, monkeypatch):
        monkeypatch.setattr(distiller, "fetch_theme_ranking", lambda: [])
        out = distiller.sync_intraday("20261026")
        assert out == {"date": "2026-10-26", "themes": 0, "signals": 0,
                       "fresh": 0}
        assert not distiller.get_intraday_snapshot()["available"]

    def test_sync_distill_failure_does_not_block(self, tmp_db, monkeypatch):
        monkeypatch.setattr(distiller, "fetch_theme_ranking", lambda: [theme()])
        monkeypatch.setattr(distiller, "_mainline_sectors_today", lambda td: [])
        monkeypatch.setattr(distiller, "distill_via_openclaw", lambda sigs: {})
        monkeypatch.setattr(distiller, "distill_web_layer", lambda td, sigs: "")
        import intraday_alerts
        monkeypatch.setattr(intraday_alerts, "push_feishu", lambda t: True)
        out = distiller.sync_intraday("20261026")
        assert out["signals"] == 1 and out["pushed"] == 1
        snap = distiller.get_intraday_snapshot()
        assert snap["signals"][0]["narrative"] == ""

    def test_snapshot_empty_on_clean_db(self, tmp_db):
        snap = distiller.get_intraday_snapshot()
        assert not snap["available"] and snap["signals"] == []
