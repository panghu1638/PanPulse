# -*- coding: utf-8 -*-
"""2026-12-20 财经快讯 Step 1 升级全场景验收测试。

覆盖：
1. 两层 AND 白名单转软标签 is_focus（噪声仍拦，无通用信号词的澄清/个股公告入 SQLite）；
2. SQLite 双表（news_items + news_stock_links）精确去重与无损留存（同公司 10m 内先签合同后立案不互吞）；
3. 读层跨源聚簇（4 源保留 4 行原始证据，focus 视图聚簇为 1 条带 4 源印证）与严格 before_ms 防未来函数；
4. T+1 晚间风险扫描脱离 Top12 截断、覆盖标题+正文+代码、区分 negative 与 uncertain；
5. offense_screener 仅明确正向催化加分（澄清/立案/中性公告/否定正向词/同窗负向否决均 0 分）；
6. board_hits 入库持久化 + 异步解析成功后自动回填 SQLite；
7. 高峰 60s 轮询节律 + 东财 sortEnd 缺口补拉 + 连续性缺口检测；
8. 旧 news_history.json（含 .bak 兜底）一次性幂等迁移。
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import re
import sys
import threading
import time
from unittest import mock

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import db
import news_api
import offense_screener


@pytest.fixture()
def isolated_news_db(tmp_path, monkeypatch):
    """隔离临时 SQLite 库与模块内存态，严格不触碰宿主机 reviews.db / news_history.json。"""
    db_file = tmp_path / "news_step1_test.db"
    monkeypatch.setattr(db, "DB_PATH", db_file)
    db.init_db()

    monkeypatch.setattr(news_api, "_HISTORY_PATH", news_api._DEFAULT_HISTORY_PATH)
    monkeypatch.setattr(news_api, "_history", {})
    news_api._MIGRATED_DB_PATHS.discard(str(db_file))
    news_api._CACHE.clear()
    news_api._LAST_POLL_KEYS.clear()
    news_api._POLL_METRICS.clear()

    aliases = {
        "华新精科": "603370.SH",
        "源杰科技": "688498.SH",
        "天顺风能": "002531.SZ",
        "宁德时代": "300750.SZ",
        "广宇集团": "002133.SZ",
    }
    alias_re = re.compile("|".join(re.escape(k) for k in sorted(aliases, key=len, reverse=True)))
    monkeypatch.setattr(news_api, "_STOCK_ALIAS_MAP", dict(aliases))
    monkeypatch.setattr(news_api, "_STOCK_ALIAS_RE", alias_re)
    monkeypatch.setattr(news_api, "_STOCK_ALIAS_FAILED_AT", 0.0)
    monkeypatch.setattr(news_api, "_BOARD_NAME_CACHE", {"BK0428": "电力"})
    monkeypatch.setattr(news_api, "_BOARD_NAME_TS", time.time())
    monkeypatch.setattr(news_api, "_BOARD_NAME_PENDING", set())
    monkeypatch.setattr(news_api, "_BOARD_NAME_FAILED_AT", {})

    def _fake_stock_name(sym: str) -> str:
        bare = news_api._bare_symbol(sym)
        for name, code in aliases.items():
            if news_api._bare_symbol(code) == bare:
                return name
        return ""

    monkeypatch.setattr(news_api.tc, "get_stock_name", _fake_stock_name)
    return db_file


def _ms(dt_str: str) -> float:
    return datetime.strptime(dt_str, "%Y-%m-%d %H:%M:%S").replace(tzinfo=news_api._CN_TZ).timestamp() * 1000.0


def test_clarification_without_signal_or_detail_is_ingested_and_queryable(isolated_news_db):
    """用例 1：无额外正文、无通用信号词的重大澄清入 SQLite，个股可查、风险可识别，不污染默认 focus。"""
    ts = time.time() * 1000.0
    written = news_api.ingest_news_items(
        [
            {
                "source": "财联社电报",
                "source_item_id": "cls-1001",
                "title": "华新精科：不从事机器人本体及其核心零部件制造业务",
                "detail": "",
                "pub_date": "2026-12-20 19:30:00",
                "timestamp": ts,
            },
            # 明确噪声仍应被入口黑名单拦截
            {
                "source": "财联社电报",
                "source_item_id": "cls-noise",
                "title": "【盘中宝】华新精科产业链深度解析",
                "detail": "",
                "pub_date": "2026-12-20 19:31:00",
                "timestamp": ts + 1000,
            },
        ],
        now_ms=ts + 2000,
    )
    assert written == 1

    # 默认 focus 视图保持克制，不包含未过信号层的条目
    focus_items = news_api.history_snapshot(scope="focus")
    assert focus_items == []

    # 全量视图与个股反查均能 100% 召回
    all_items = news_api.history_snapshot(scope="all")
    assert len(all_items) == 1
    assert all_items[0]["is_focus"] is False
    assert all_items[0]["direction"] == "negative"
    assert "澄清否认" in all_items[0]["risk_tags"]

    stock_res = news_api.stock_news("603370", days=7, limit=12)
    assert stock_res["total"] == 1
    assert stock_res["items"][0]["title"].startswith("华新精科：不从事")

    # 进攻选股器正向催化视图必须为 0
    pos_res = news_api.stock_news("603370", days=7, limit=12, positive_only=True)
    assert pos_res["total"] == 0


def test_same_company_positive_and_negative_within_10m_both_preserved_and_veto_offense(isolated_news_db):
    """用例 4 & 6：同公司 10 分钟内先签合同、后披露立案——两条原文均保留，且进攻选股器被立案否决为 0 分。"""
    t0 = time.time() * 1000.0 - 30 * 60 * 1000.0
    news_api.ingest_news_items(
        [
            # 华新精科：先签大单、10 分钟后被立案（均无损入库，不发生 subject: 覆盖）
            {
                "source": "东方财富",
                "title": "华新精科：签订5亿元重大采购合同",
                "detail": "合同金额占去年营收40%",
                "pub_date": "2026-12-20 19:00:00",
                "timestamp": t0,
            },
            {
                "source": "东方财富",
                "title": "华新精科：因涉嫌信披违法收到证监会立案告知书",
                "detail": "公司实控人配合调查",
                "pub_date": "2026-12-20 19:10:00",
                "timestamp": t0 + 10 * 60 * 1000,
            },
            # 源杰科技：纯粹明确正向催化
            {
                "source": "东方财富",
                "title": "源杰科技：收到A客户约17.8亿元大功率激光器芯片采购订单",
                "detail": "",
                "pub_date": "2026-12-20 19:05:00",
                "timestamp": t0 + 5 * 60 * 1000,
            },
            # 天顺风能：无信号词但明确正向签约合同
            {
                "source": "财联社电报",
                "title": "天顺风能：子公司签订约8.7亿美元船舶建造合同",
                "detail": "",
                "pub_date": "2026-12-20 19:06:00",
                "timestamp": t0 + 6 * 60 * 1000,
            },
            # 宁德时代：中性股东大会通知 + 否定正向词（终止签订）
            {
                "source": "东方财富",
                "title": "宁德时代：召开2026年第一次临时股东大会通知",
                "detail": "",
                "pub_date": "2026-12-20 19:07:00",
                "timestamp": t0 + 7 * 60 * 1000,
            },
            {
                "source": "东方财富",
                "title": "宁德时代：终止签订某海外合作协议",
                "detail": "",
                "pub_date": "2026-12-20 19:08:00",
                "timestamp": t0 + 8 * 60 * 1000,
            },
        ],
        now_ms=t0 + 20 * 60 * 1000,
    )

    # 华新精科两条原始证据全部保留
    hx_all = news_api.stock_news("603370", days=7, limit=12)
    assert hx_all["total"] == 2
    assert any("采购合同" in it["title"] for it in hx_all["items"])
    assert any("立案告知书" in it["title"] for it in hx_all["items"])

    # 宁德时代普通反查可查到 2 条
    nd_all = news_api.stock_news("300750", days=7, limit=12)
    assert nd_all["total"] == 2

    # 进攻选股器催化判定：仅源杰科技、天顺风能入选；华新精科（被立案否决）与宁德时代（中性/终止）一律不加分
    catalysts = offense_screener._news_catalyst_symbols(
        ["603370.SH", "688498.SH", "002531.SZ", "300750.SH"], days=3,
    )
    assert catalysts == {"688498.SH", "002531.SZ"}


def test_four_sources_corroboration_and_strict_before_ms_anti_lookahead(isolated_news_db):
    """用例 5 & 9：4 源原始行无损落库、focus 聚簇带 4 源印证；晚到消息绝不泄漏到历史时点。"""
    t0 = _ms("2026-12-20 10:00:00")
    t_cutoff = _ms("2026-12-20 10:05:00")
    t_late = _ms("2026-12-20 11:00:00")

    # 前 3 源在 cutoff 之前发现
    news_api.ingest_news_items(
        [
            {"source": "财联社电报", "source_item_id": "c1", "title": "谷歌与MIT达成量子计算部署协议",
             "detail": "", "pub_date": "2026-12-20 10:00:00", "timestamp": t0},
            {"source": "东方财富", "source_item_id": "e1", "title": "谷歌与MIT达成量子计算部署协议",
             "detail": "完整正文详情", "pub_date": "2026-12-20 10:01:00", "timestamp": t0 + 60_000},
            {"source": "金十数据", "source_item_id": "j1", "title": "谷歌与MIT达成量子计算部署协议",
             "detail": "", "pub_date": "2026-12-20 10:02:00", "timestamp": t0 + 120_000},
        ],
        now_ms=t0 + 180_000,
    )
    # 第 4 源虽然 pub_date=10:01（在 cutoff 前），但直到 11:00（cutoff 后）才被抓取发现
    news_api.ingest_news_items(
        [
            {"source": "华尔街见闻", "source_item_id": "w1", "title": "谷歌与MIT达成量子计算部署协议",
             "detail": "", "pub_date": "2026-12-20 10:01:30", "timestamp": t0 + 90_000},
        ],
        now_ms=t_late,
    )

    # 底层 SQLite 完整保存 4 条原始记录
    with closing(db.get_conn()) as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM news_items").fetchone()[0]
    assert cnt == 4

    # 当前视角 focus 聚簇为 1 条，4 源印证齐全
    latest = news_api.history_snapshot(scope="focus")
    assert len(latest) == 1
    assert set(latest[0]["corroborating_sources"]) == {"财联社电报", "东方财富", "金十数据", "华尔街见闻"}
    assert latest[0]["detail"] == "完整正文详情"

    # 历史时点回放（before_ms=10:05）：第 4 源因 first_seen=11:00 > 10:05 绝不能泄漏进去
    historical = news_api.history_snapshot(before_ms=t_cutoff, scope="focus")
    assert len(historical) == 1
    assert "华尔街见闻" not in (historical[0].get("corroborating_sources") or [])
    assert set(historical[0]["corroborating_sources"]) == {"财联社电报", "东方财富", "金十数据"}


def test_board_hits_persisted_on_ingest_and_backfilled_after_async_resolve(isolated_news_db):
    """用例 7：板块片入库即落盘，未知板块码异步解析成功后自动回填 SQLite。"""
    t0 = time.time() * 1000.0
    # 首次抓取时 BK0428 已在缓存，BK9888 首次解析失败
    with mock.patch("concept_overlay.batch_quotes", side_effect=RuntimeError("circuit_open")):
        threads: list[threading.Thread] = []
        orig_thread = news_api.threading.Thread

        def _cap(*args, **kwargs):
            th = orig_thread(*args, **kwargs)
            threads.append(th)
            return th

        with mock.patch.object(news_api.threading, "Thread", side_effect=_cap):
            news_api.ingest_news_items(
                [{
                    "source": "东方财富",
                    "source_item_id": "em-bk-1",
                    "title": "英伟达发布新一代算力芯片订单大增",
                    "detail": "",
                    "pub_date": "2026-12-20 14:00:00",
                    "timestamp": t0,
                    "stockList": ["90.BK0428", "90.BK9888"],
                }],
                now_ms=t0,
            )
        for th in threads:
            th.join(timeout=2)

    snap1 = news_api.history_snapshot(scope="focus")
    assert [h["board_code"] for h in snap1[0]["board_hits"]] == ["BK0428"]

    # 冷却过期后，模拟 BK9888 异步解析成功 → 自动回填 SQLite
    news_api._BOARD_NAME_FAILED_AT.clear()
    with mock.patch("concept_overlay.batch_quotes", return_value={"BK9888": {"name": "量子科技"}}):
        threads2: list[threading.Thread] = []
        orig_thread = news_api.threading.Thread

        def _cap2(*args, **kwargs):
            th = orig_thread(*args, **kwargs)
            threads2.append(th)
            return th

        with mock.patch.object(news_api.threading, "Thread", side_effect=_cap2):
            news_api._resolve_board_names_async(["BK9888"])
        for th in threads2:
            th.join(timeout=2)

    # 即使清空内存缓存，直接查 SQLite 的 board_hits 列也已持久化回填
    news_api._BOARD_NAME_CACHE.clear()
    with closing(db.get_conn()) as conn:
        raw_bh = conn.execute("SELECT board_hits FROM news_items WHERE source_item_id='em-bk-1'").fetchone()[0]
    parsed_bh = json.loads(raw_bh)
    assert [h["board_code"] for h in parsed_bh] == ["BK0428", "BK9888"]
    assert parsed_bh[1]["sector"] == "量子科技"


def test_peak_polling_interval_eastmoney_gap_backfill_and_continuity_metrics(isolated_news_db):
    """用例 8：盘中 20s / 晚间高峰 60s 轮询、模拟单源连推 80 条自动翻页补拉、无交集检测 suspected_gap。"""
    # 2026-12-21 为周一
    assert news_api._next_poll_interval_seconds(datetime(2026, 12, 21, 9, 25, tzinfo=news_api._CN_TZ)) == 20
    assert news_api._next_poll_interval_seconds(datetime(2026, 12, 21, 14, 0, tzinfo=news_api._CN_TZ)) == 20
    assert news_api._next_poll_interval_seconds(datetime(2026, 12, 21, 12, 0, tzinfo=news_api._CN_TZ)) == 300  # 午休
    assert news_api._next_poll_interval_seconds(datetime(2026, 12, 21, 19, 30, tzinfo=news_api._CN_TZ)) == 60
    assert news_api._next_poll_interval_seconds(datetime(2026, 12, 21, 2, 0, tzinfo=news_api._CN_TZ)) == 900
    assert news_api._next_poll_interval_seconds(datetime(2026, 12, 20, 19, 30, tzinfo=news_api._CN_TZ)) == 900  # 周日

    # 模拟上轮末尾锚点 id=old-anchor，本轮连推 80 条新快讯（每页 50 条）
    page1 = [
        {"source": "东方财富", "source_item_id": f"new-{i}", "title": f"新快讯{i}", "detail": "", "timestamp": 2000 - i}
        for i in range(50)
    ]
    page2 = [
        {"source": "东方财富", "source_item_id": f"new-{50 + i}", "title": f"新快讯{50 + i}", "detail": "", "timestamp": 1950 - i}
        for i in range(30)
    ] + [
        {"source": "东方财富", "source_item_id": "old-anchor", "title": "旧锚点", "detail": "", "timestamp": 1900}
    ]

    calls = []

    def _fake_page(page_size: int = 100, sort_end: str = ""):
        calls.append(sort_end)
        if sort_end == "":
            return page1, "cursor-p2"
        return page2, "cursor-p3"

    with mock.patch.object(news_api, "_fetch_eastmoney_724_page", side_effect=_fake_page):
        fetched = news_api._fetch_eastmoney_724(prev_keys={"id:old-anchor"}, max_extra_pages=2)
    assert calls == ["", "cursor-p2"]
    assert len(fetched) == 81  # 80 新条 + 1 旧锚点，全部补齐无遗漏

    # 连续性检测：先种入 prev_keys，再喂入满窗无交集批次 → 标记 suspected_gap=True
    m1 = news_api._record_poll_continuity("cls-telegraph", [{"source_item_id": "a1", "title": "旧条"}], 12.0)
    assert m1["suspected_gap"] is False
    gap_batch = [{"source_item_id": f"g-{i}", "title": f"突发{i}"} for i in range(25)]
    m2 = news_api._record_poll_continuity("cls-telegraph", gap_batch, 18.5)
    assert m2["suspected_gap"] is True
    assert m2["overlap_count"] == 0
    assert m2["new_count"] == 25


def test_legacy_json_migration_is_idempotent_and_recovers_from_backup(isolated_news_db, tmp_path):
    """用例 10：旧 news_history.json（含主文件截断自动回退 .bak）幂等迁移进 SQLite 双表。"""
    t0 = time.time() * 1000.0
    legacy_payload = {
        "title:k1": {
            "source": "东方财富",
            "title": "源杰科技：收到重大芯片采购订单",
            "detail": "",
            "url": "https://example.com/1",
            "pub_date": "2026-12-20 10:00:00",
            "timestamp": t0,
            "first_seen": t0,
            "category": "A股公司",
            "matched_entities": ["源杰科技"],
            "matched_signals": ["订单", "芯片"],
            "stock_hits": [{"ts_code": "688498.SH", "name": "源杰科技"}],
            "stockList": ["90.BK0428"],
        },
        "subject:hxjk": {
            "source": "财联社电报",
            "title": "华新精科：不从事机器人核心零部件制造业务",
            "detail": "发布说明",
            "url": "https://example.com/2",
            "pub_date": "2026-12-20 11:00:00",
            "timestamp": t0 + 3600_000,
            "first_seen": t0 + 3600_000,
            "category": "A股公司",
            "matched_entities": ["华新精科"],
            "matched_signals": ["发布"],
            "stock_hits": [{"ts_code": "603370.SH", "name": "华新精科"}],
        },
    }
    json_path = tmp_path / "legacy_news.json"
    bak_path = tmp_path / "legacy_news.json.bak"
    good_raw = json.dumps(legacy_payload, ensure_ascii=False)
    bak_path.write_text(good_raw, encoding="utf-8")
    # 故意写截断主文件，验证回退 .bak
    json_path.write_text(good_raw[: len(good_raw) // 2], encoding="utf-8")

    count1 = news_api.migrate_legacy_json_to_db(json_path)
    count2 = news_api.migrate_legacy_json_to_db(json_path)
    assert count1 == 2
    assert count2 == 2  # upsert 幂等不翻倍

    with closing(db.get_conn()) as conn:
        total_rows = conn.execute("SELECT COUNT(*) FROM news_items").fetchone()[0]
        total_links = conn.execute("SELECT COUNT(*) FROM news_stock_links").fetchone()[0]
    assert total_rows == 2
    assert total_links == 2

    # 迁移后默认 focus 视图完整保留，风险/方向字段与板块片均自动补齐
    focus = news_api.history_snapshot(scope="focus")
    assert len(focus) == 2
    by_title = {it["title"]: it for it in focus}
    assert by_title["源杰科技：收到重大芯片采购订单"]["direction"] == "positive"
    assert by_title["源杰科技：收到重大芯片采购订单"]["board_hits"][0]["board_code"] == "BK0428"
    assert by_title["华新精科：不从事机器人核心零部件制造业务"]["direction"] == "negative"
    assert "澄清否认" in by_title["华新精科：不从事机器人核心零部件制造业务"]["risk_tags"]


def test_codex_blind_review_p1_p2_regressions(isolated_news_db):
    """Codex 异构盲审 2 P1 + 5 P2 专项回归护栏。"""
    t_morning = _ms("2026-12-20 10:00:00")
    t_midday = _ms("2026-12-20 12:00:00")
    t_evening = _ms("2026-12-20 19:00:00")

    # P1-1 & R2-P1-2：双时态不可变修订 —— 晚间补写澄清追加新版本行，
    # 午间历史回放仍完整保留早间原文（不丢失历史、也不泄漏晚间澄清），晚间最新视图则只呈现最新澄清版
    news_api.ingest_news_items(
        [{
            "source": "东方财富",
            "source_item_id": "em-revise-1",
            "title": "华新精科发布业务进展公告",
            "detail": "",
            "pub_date": "2026-12-20 10:00:00",
            "timestamp": t_morning,
        }],
        now_ms=t_morning,
    )
    news_api.ingest_news_items(
        [{
            "source": "东方财富",
            "source_item_id": "em-revise-1",
            "title": "华新精科发布业务进展公告",
            "detail": "公司补充澄清目前不从事机器人核心零部件制造业务",
            "pub_date": "2026-12-20 10:00:00",
            "timestamp": t_morning,
        }],
        now_ms=t_evening,
    )
    midday_snap = news_api.history_snapshot(before_ms=t_midday, scope="all")
    midday_revs = [it for it in midday_snap if it.get("source_item_id") == "em-revise-1"]
    assert len(midday_revs) == 1
    assert midday_revs[0]["detail"] == ""  # 午间回放看到的是早间原文，零未来澄清泄漏
    assert midday_revs[0]["risk_tags"] == []

    # P1-2：同标题复抓返回空正文（低信息摘要回显）→ 保留晚间澄清正文及 negative 方向，不新建矛盾行
    news_api.ingest_news_items(
        [{
            "source": "东方财富",
            "source_item_id": "em-revise-1",
            "title": "华新精科发布业务进展公告",
            "detail": "",
            "pub_date": "2026-12-20 10:00:00",
            "timestamp": t_morning,
        }],
        now_ms=t_evening + 60_000,
    )
    latest_all = news_api.history_snapshot(scope="all")
    rev_items = [it for it in latest_all if it.get("source_item_id") == "em-revise-1"]
    assert len(rev_items) == 1
    rev = rev_items[0]
    assert "不从事机器人" in rev["detail"]
    assert rev["direction"] == "negative"
    assert "澄清否认" in rev["risk_tags"]
    assert news_api.is_positive_catalyst_item(rev) is False

    # R2-P1-1：长篇中标公告被短正文更正为「公司未中标」→ 短更正版取代长旧稿，不加选股分，历史时点仍可回放原版
    t_bid = time.time() * 1000.0 - 120_000
    news_api.ingest_news_items(
        [{
            "source": "东方财富",
            "source_item_id": "em-bid-retract",
            "title": "天顺风能发布重大项目中标公告",
            "detail": "公司中标重大风电项目金额约20亿元，占去年营收50%，预计对未来业绩产生积极影响并带动订单增长。",
            "pub_date": "2026-12-20 20:00:00",
            "timestamp": t_bid,
        }],
        now_ms=t_bid,
    )
    news_api.ingest_news_items(
        [{
            "source": "东方财富",
            "source_item_id": "em-bid-retract",
            "title": "天顺风能更正说明",
            "detail": "公司未中标",
            "pub_date": "2026-12-20 20:00:00",
            "timestamp": t_bid,
        }],
        now_ms=t_bid + 30_000,
    )
    bid_latest = [it for it in news_api.history_snapshot(scope="all") if it.get("source_item_id") == "em-bid-retract"]
    assert len(bid_latest) == 1
    assert bid_latest[0]["detail"] == "公司未中标"
    assert offense_screener._news_catalyst_symbols(["002531.SZ"], days=3) == set()
    # 历史时点在更正前仍可准确回放原中标版
    bid_before = [it for it in news_api.history_snapshot(before_ms=t_bid + 10_000, scope="focus") if it.get("source_item_id") == "em-bid-retract"]
    assert len(bid_before) == 1 and "20亿元" in bid_before[0]["detail"]

    # R2-P2-2：曾命中重点的新闻改稿后不再满足两层条件（无信号词）→ 最新 focus 视图自动退场，不永久滞留
    news_api.ingest_news_items(
        [{
            "source": "东方财富",
            "source_item_id": "em-bid-retract",
            "title": "天顺风能更正说明",
            "detail": "原稿有误现予以撤回",
            "pub_date": "2026-12-20 20:00:00",
            "timestamp": t_bid,
        }],
        now_ms=t_bid + 60_000,
    )
    focus_now = news_api.history_snapshot(scope="focus")
    assert not any(it.get("source_item_id") == "em-bid-retract" for it in focus_now)

    # P2-1：上游更正同 ID 关联公司（宁德时代 → 源杰科技）后，最新视图旧股票不再命中
    t_fix = time.time() * 1000.0 - 60_000
    news_api.ingest_news_items(
        [{
            "source": "东方财富",
            "source_item_id": "em-correct-stock",
            "title": "宁德时代：收到10亿元芯片采购订单",
            "detail": "",
            "pub_date": "2026-12-20 20:00:00",
            "timestamp": t_fix,
        }],
        now_ms=t_fix,
    )
    news_api.ingest_news_items(
        [{
            "source": "东方财富",
            "source_item_id": "em-correct-stock",
            "title": "源杰科技：收到10亿元芯片采购订单",
            "detail": "",
            "pub_date": "2026-12-20 20:00:00",
            "timestamp": t_fix,
        }],
        now_ms=t_fix + 5000,
    )
    assert news_api.stock_news("300750", days=7, limit=12)["total"] == 0
    assert news_api.stock_news("688498", days=7, limit=12)["total"] == 1

    # R2-P1-4：无 risk_tags 但明确 negative（遭制裁/全面停产）同样在窗口内否决正向催化加分
    news_api.ingest_news_items(
        [{
            "source": "财联社电报",
            "source_item_id": "cls-sanction",
            "title": "源杰科技遭制裁并宣布全面停产",
            "detail": "",
            "pub_date": "2026-12-20 20:05:00",
            "timestamp": t_fix + 10_000,
        }],
        now_ms=t_fix + 10_000,
    )
    assert news_api.stock_news("688498", days=7, limit=12, positive_only=True)["total"] == 0

    # R2-P2-1：跨日同名合集子项去重键带日期与父 ID，互不覆盖
    d1_key = news_api._db_dedup_key({
        "source": "金十数据", "source_item_id": "d1", "digest_parent": "每日要闻速递",
        "title": "央行开展逆回购操作", "pub_date": "2026-12-19 09:00:00", "timestamp": t_morning - 86400_000,
    })
    d2_key = news_api._db_dedup_key({
        "source": "金十数据", "source_item_id": "d2", "digest_parent": "每日要闻速递",
        "title": "央行开展逆回购操作", "pub_date": "2026-12-20 09:00:00", "timestamp": t_morning,
    })
    assert d1_key != d2_key

    # R2-P2-3：SQLite 入库失败时不得提前推进 _LAST_POLL_KEYS 连续性基准
    news_api._LAST_POLL_KEYS.clear()
    news_api._CACHE.clear()
    with mock.patch.object(news_api, "_fetch_source", return_value=[{"source": "财联社电报", "source_item_id": "uncommitted-1", "title": "测试", "detail": "", "timestamp": t_fix}]), \
         mock.patch.object(news_api, "ingest_news_items", side_effect=RuntimeError("db locked")):
        with pytest.raises(RuntimeError):
            news_api._get_full_pool_snapshot(("cls-telegraph",), force_refresh=True)
    assert "cls-telegraph" not in news_api._LAST_POLL_KEYS

    # P2-3：东财补拉第 2 页异常时保留已成功取得的第 1 页
    p1 = [
        {"source": "东方财富", "source_item_id": f"p1-{i}", "title": f"首屏快讯{i}", "detail": "", "timestamp": 1000 - i}
        for i in range(25)
    ]

    def _flaky_page(page_size: int = 100, sort_end: str = ""):
        if sort_end == "":
            return p1, "cursor-2"
        raise TimeoutError("page 2 timeout")

    with mock.patch.object(news_api, "_fetch_eastmoney_724_page", side_effect=_flaky_page):
        res = news_api._fetch_eastmoney_724(prev_keys={"id:older-anchor"}, max_extra_pages=2)
    assert len(res) == 25

    # P2-4 & R2-P1-3：子句前后缀否定识别（含「中标结果被撤销」「回购计划取消」）
    assert news_api.classify_risk_and_direction("源杰科技：目前未获得任何订单")[1] != "positive"
    assert news_api.classify_risk_and_direction("源杰科技：尚未收到客户采购订单")[1] != "positive"
    assert news_api.classify_risk_and_direction("源杰科技：公司中标结果被撤销")[1] != "positive"
    assert news_api.classify_risk_and_direction("源杰科技：公司回购计划取消")[1] != "positive"
    assert news_api.classify_risk_and_direction("源杰科技：拟使用不超过5亿元自有资金回购股份")[1] == "positive"

    # R3-P1-1：A→B→C→B 修订回滚必须追加新最新行（最新为恢复后的 B 而非停留在 C）
    t_rev = _ms("2026-12-20 19:00:00")
    for step_idx, detail_txt in enumerate(["初稿A", "风险澄清B：不从事相关业务", "过渡更正C：常规公告", "风险澄清B：不从事相关业务"]):
        news_api.ingest_news_items(
            [{
                "source": "东方财富",
                "source_item_id": "em-revert-chain",
                "title": "广宇集团事项说明",
                "detail": detail_txt,
                "pub_date": "2026-12-20 19:00:00",
                "timestamp": t_rev,
            }],
            now_ms=t_rev + step_idx * 60_000,
        )
    rev_chain = [it for it in news_api.history_snapshot(scope="all") if it.get("source_item_id") == "em-revert-chain"]
    assert len(rev_chain) == 1
    assert "风险澄清B" in rev_chain[0]["detail"]
    assert rev_chain[0]["direction"] == "negative"

    # R3-P2：未来 timestamp 修订版不得把当前可见旧版从 before_ms 快照中顶掉
    t_future_pub = _ms("2026-12-20 21:00:00")
    t_past_cut = _ms("2026-12-20 20:30:00")
    news_api.ingest_news_items(
        [{
            "source": "东方财富",
            "source_item_id": "em-future-ts",
            "title": "宁德时代原版公告",
            "detail": "内容1",
            "pub_date": "2026-12-20 20:00:00",
            "timestamp": _ms("2026-12-20 20:00:00"),
        }],
        now_ms=_ms("2026-12-20 20:00:00"),
    )
    news_api.ingest_news_items(
        [{
            "source": "东方财富",
            "source_item_id": "em-future-ts",
            "title": "宁德时代未来时间修订",
            "detail": "内容2",
            "pub_date": "2026-12-20 21:00:00",
            "timestamp": t_future_pub,
        }],
        now_ms=_ms("2026-12-20 20:10:00"),
    )
    past_items = [it for it in news_api.history_snapshot(before_ms=t_past_cut, scope="all") if it.get("source_item_id") == "em-future-ts"]
    assert len(past_items) == 1
    assert past_items[0]["title"] == "宁德时代原版公告"


