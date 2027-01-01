# -*- coding: utf-8 -*-
"""2026-12-20 财经快讯 P0 + P1 升级专项回归测试（全离线隔离，零外网调用）。

覆盖：
1. 多源直连解析与原生重要级恢复（CLS A/B/C、Jin10 important、WSCN score、东财 titleColor、THS color、Sina 焦点、GLH level）；
2. 分源独立熔断桶（单源连败 3 次冷却 180s，半开单探针，绝不连坐同族/异源）；
3. 巨潮 T0 法定公告直连解析与 PIT 次日见报时间戳夹紧（announcementTime > now 不破坏 before_ms 与今日窗）；
4. T0 法定公告单次批量挂载到对应个股电报卡片（含 PIT 上界约束、不与 T1 聚簇互吞、新 T0 落地抬高父卡 seq）；
5. 跨源聚簇首发归因与传播时滞（first_mover_source / corroboration_lag_sec）及 before_ms 严格防前视；
6. 盘中 20s 低时延轮询节律与动态 15s 缓存 TTL；
7. since_seq 增量游标（无增量快路径、新增事件、已有事件新增印证源、已有事件新增 T0 公告）；
8. 个股芯片行情（腾讯 qt.gtimg.cn 解析含 quote_date）+ 本地 market_limit_snapshots 连板身位富化。
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import re
import sys
import time
from unittest import mock

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import db
import news_api
import news_sources


@pytest.fixture()
def isolated_upgrade_db(tmp_path, monkeypatch):
    db_file = tmp_path / "news_p0p1_test.db"
    monkeypatch.setattr(db, "DB_PATH", db_file)
    db.init_db()

    monkeypatch.setattr(news_api, "_HISTORY_PATH", news_api._DEFAULT_HISTORY_PATH)
    monkeypatch.setattr(news_api, "_history", {})
    news_api._MIGRATED_DB_PATHS.discard(str(db_file))
    news_api._CACHE.clear()
    news_api._LAST_POLL_KEYS.clear()
    news_api._POLL_METRICS.clear()
    news_sources.reset_source_circuits()
    news_sources._QUOTE_CACHE.clear()
    news_sources._QUOTE_FAILED_AT = 0.0
    news_sources._STREAK_CACHE = (0.0, "", {})

    aliases = {
        "科德教育": "300192.SZ",
        "艾布鲁": "301259.SZ",
        "源杰科技": "688498.SH",
        "国光电器": "002045.SZ",
    }
    alias_re = re.compile("|".join(re.escape(k) for k in sorted(aliases, key=len, reverse=True)))
    monkeypatch.setattr(news_api, "_STOCK_ALIAS_MAP", dict(aliases))
    monkeypatch.setattr(news_api, "_STOCK_ALIAS_RE", alias_re)
    monkeypatch.setattr(news_api, "_STOCK_ALIAS_FAILED_AT", 0.0)
    monkeypatch.setattr(news_api, "_BOARD_NAME_CACHE", {})
    monkeypatch.setattr(news_api, "_BOARD_NAME_TS", time.time())
    monkeypatch.setattr(news_api, "_board_names", lambda: {})
    return db_file


def _ms(dt_str: str) -> float:
    return datetime.strptime(dt_str, "%Y-%m-%d %H:%M:%S").replace(tzinfo=news_api._CN_TZ).timestamp() * 1000.0


def test_direct_fetchers_preserve_native_importance_and_cninfo_pit_clamp():
    """多源直连原生 importance_level 与巨潮次日见报 PIT 时间戳夹紧。"""
    with mock.patch.object(news_sources, "_http_get_json", return_value={
        "data": {
            "roll_data": [
                {"id": 1, "title": "重磅政策出台", "brief": "详情", "level": "A", "ctime": 1797776180},
                {"id": 2, "title": "重要快讯", "brief": "详情", "level": "B", "ctime": 1797776100},
                {"id": 3, "title": "普通电报", "brief": "详情", "level": "C", "ctime": 1797776000},
            ]
        }
    }):
        cls_items = news_sources.fetch_cls_direct()
    assert [it["importance_level"] for it in cls_items] == [2, 1, 0]
    assert all(it["source"] == "财联社电报" and it["source_tier"] == "T1" for it in cls_items)

    with mock.patch.object(news_sources, "_http_get_json", return_value={
        "data": [
            {"id": "j1", "time": "2026-12-20 22:00:00", "important": 1, "data": {"title": "商务部重要会议", "content": ""}},
            {"id": "j2", "time": "2026-12-20 21:59:00", "important": 0, "data": {"title": "", "content": "【普通标题】正文内容"}},
        ]
    }):
        jin_items = news_sources.fetch_jin10_direct()
    assert [it["importance_level"] for it in jin_items] == [1, 0]
    assert jin_items[1]["title"] == "普通标题"

    with mock.patch.object(news_sources, "_http_get_json", return_value={
        "data": {"items": [
            {"id": "w1", "title": "美联储决议", "content_text": "正文", "display_time": 1797776180, "score": 2, "uri": "https://wscn/1"},
            {"id": "w2", "title": "常规新闻", "content_text": "", "display_time": 1797776100, "score": 1, "uri": "https://wscn/2"},
        ]}
    }):
        wscn_items = news_sources.fetch_wallstreetcn_direct()
    assert [it["importance_level"] for it in wscn_items] == [1, 0]

    with mock.patch.object(news_sources, "_http_get_json", return_value={
        "data": {"list": [
            {"id": "t1", "seq": "901", "title": "同花顺红标", "digest": "摘要", "ctime": "1797776180", "color": "2", "url": "https://ths/1"},
            {"id": "t2", "seq": "902", "title": "同花顺普通", "digest": "", "ctime": "1797776100", "color": "1", "url": "https://ths/2"},
        ]}
    }):
        ths_items = news_sources.fetch_ths_724_direct()
    assert [it["importance_level"] for it in ths_items] == [1, 0]
    assert ths_items[0]["source"] == "同花顺7×24"

    with mock.patch.object(news_sources, "_http_get_json", return_value={
        "result": {"data": {"feed": {"list": [
            {"id": 501, "create_time": "2026-12-20 22:10:00", "rich_text": "【焦点新闻】正文", "tag": [{"name": "焦点"}], "top_value": 0, "docurl": "https://sina/1"},
            {"id": 502, "create_time": "2026-12-20 22:09:00", "rich_text": "【普通新闻】正文", "tag": [{"name": "公司"}], "top_value": 0, "docurl": "https://sina/2"},
        ]}}}
    }):
        sina_items = news_sources.fetch_sina_724_direct()
    assert [it["importance_level"] for it in sina_items] == [1, 0]

    with mock.patch.object(news_sources, "_http_get_json", return_value={
        "result": [
            {"id": 701, "title": "格隆汇重要", "content": "", "createTimestamp": 1797776180, "level": 1, "route": "/live/701"},
            {"id": 702, "title": "格隆汇普通", "content": "", "createTimestamp": 1797776100, "level": 0, "route": "/live/702"},
        ]
    }):
        glh_items = news_sources.fetch_gelonghui_direct()
    assert [it["importance_level"] for it in glh_items] == [1, 0]
    assert glh_items[0]["url"] == "https://www.gelonghui.com/live/701"

    # 巨潮次日见报公告（2026-12-21 00:00:00 在 2026-12-20 22:00:00 被抓到）→ 夹紧至 now_ms
    now_ms = _ms("2026-12-20 22:00:00")
    next_day_ms = int(_ms("2026-12-21 00:00:00"))
    with mock.patch.object(news_sources, "_http_post_form_json", return_value={
        "announcements": [
            {
                "secCode": "301259",
                "secName": "艾布鲁",
                "announcementId": "ann-1",
                "announcementTitle": "关于向参股公司发函主张投资回购权利暨风险提示公告",
                "announcementTime": next_day_ms,
                "adjunctUrl": "finalpage/2026-12-21/ann1.pdf",
            },
            {
                "secCode": "300192",
                "secName": "科德教育",
                "announcementId": "ann-2",
                "announcementTitle": "第六届董事会第十二次会议决议公告",
                "announcementTime": int(_ms("2026-12-20 18:00:00")),
                "adjunctUrl": "finalpage/2026-12-20/ann2.pdf",
            },
        ]
    }):
        t0_items = news_sources.fetch_cninfo_t0_direct(now_ms=now_ms)
    assert len(t0_items) == 2
    assert t0_items[0]["source_tier"] == "T0"
    assert t0_items[0]["timestamp"] == int(now_ms)
    assert t0_items[0]["pub_date"] == "2026-12-20 22:00:00"
    assert "次日见报（2026-12-21）" in t0_items[0]["detail"]
    assert t0_items[0]["importance_level"] == 1
    assert t0_items[0]["url"] == "https://static.cninfo.com.cn/finalpage/2026-12-21/ann1.pdf"
    assert t0_items[0]["stock_hits"] == [{"ts_code": "301259.SZ", "name": "艾布鲁"}]
    # 例行董事会决议重要级为 0
    assert t0_items[1]["importance_level"] == 0


def test_source_circuit_breaker_isolates_failures():
    """单源连续失败 3 次触发独立冷却，不连坐其他源，冷却到期放行半开单探针。"""
    news_sources.reset_source_circuits()
    t0 = 1000.0
    assert news_sources.circuit_allow("ths-724", now=t0) is True
    for i in range(3):
        news_sources.circuit_record_fail("ths-724", f"timeout-{i}", now=t0 + i)
    assert news_sources.circuit_allow("ths-724", now=t0 + 10) is False
    # 兄弟源完全不受影响
    assert news_sources.circuit_allow("sina-724", now=t0 + 10) is True
    # 冷却期满放行一次半开探针，第二次并发受阻
    after_cool = t0 + 2 + news_sources._CIRCUIT_COOLDOWN_SECONDS + 1.0
    assert news_sources.circuit_allow("ths-724", now=after_cool) is True
    assert news_sources.circuit_allow("ths-724", now=after_cool + 0.1) is False
    # 探针成功后彻底恢复
    news_sources.circuit_record_ok("ths-724", latency_ms=120.0, count=20)
    assert news_sources.circuit_allow("ths-724", now=after_cool + 1.0) is True


def test_first_mover_lag_t0_attachment_and_since_seq_incremental(isolated_upgrade_db):
    """覆盖首发源与时滞归因、T0 法定公告挂载（不互吞）、以及 since_seq 增量推送全链路。"""
    today_iso = datetime.now(news_api._CN_TZ).date().isoformat()
    t0 = _ms(f"{today_iso} 10:00:00")

    # 1) 金十 10:00:00 首发；财联社 10:08:00 印证（带原生 level=B 重要标）
    news_api.ingest_news_items(
        [
            {
                "source": "金十数据",
                "source_item_id": "j-1",
                "title": "科德教育：已向参股公司发函要求履行1.3亿元回购义务",
                "detail": "",
                "pub_date": f"{today_iso} 10:00:00",
                "timestamp": t0,
                "importance_level": 0,
                "source_tier": "T1",
            }
        ],
        now_ms=t0 + 2_000,
    )

    with mock.patch.object(news_api, "_get_full_pool_snapshot", side_effect=lambda *a, **k: {
        "items": news_api.history_snapshot(scope="focus"),
        "sources": ["金十数据", "财联社电报", "巨潮公告"],
        "errors": [],
        "updated_at": f"{today_iso} 10:00:05",
        "latest_seq": news_api._current_db_max_seq(),
        "source_health": {},
    }):
        full1 = news_api.get_news(range_key="today", enrich_quotes=False)
        assert full1["incremental"] is False
        assert len(full1["items"]) == 1
        seq1 = full1["latest_seq"]
        assert seq1 >= 1
        assert full1["items"][0]["first_mover_source"] == "金十数据"
        assert full1["items"][0].get("t0_filings") is None

        # 无新行时 since_seq=seq1 快路径返回空列表
        empty_inc = news_api.get_news(range_key="today", since_seq=seq1, enrich_quotes=False)
        assert empty_inc["incremental"] is True
        assert empty_inc["items"] == []
        assert empty_inc["latest_seq"] == seq1

        # 2) 8 分钟后财联社带原生红标印证同一事件 → 增量推送完整簇（首发金十 + 480s 时滞 + 重要级升级为 1）
        news_api.ingest_news_items(
            [
                {
                    "source": "财联社电报",
                    "source_item_id": "c-2",
                    "title": "科德教育：已向参股公司发函要求履行1.3亿元回购义务",
                    "detail": "完整正文说明",
                    "pub_date": f"{today_iso} 10:08:00",
                    "timestamp": t0 + 480_000,
                    "importance_level": 1,
                    "source_tier": "T1",
                }
            ],
            now_ms=t0 + 485_000,
        )
        inc2 = news_api.get_news(range_key="today", since_seq=seq1, enrich_quotes=False)
        assert inc2["incremental"] is True
        assert len(inc2["items"]) == 1
        c_item = inc2["items"][0]
        assert c_item["first_mover_source"] == "金十数据"
        assert c_item["corroboration_lag_sec"] == 480
        assert set(c_item["corroborating_sources"]) == {"金十数据", "财联社电报"}
        assert c_item["importance_level"] == 1
        seq2 = inc2["latest_seq"]
        assert seq2 > seq1

        # 3) 随后巨潮 T0 法定公告（例行董事会决议，无信号词 → is_focus=0 不刷主电报流，但必须挂载到科德教育电报卡下并触发增量刷新）
        news_api.ingest_news_items(
            [
                {
                    "source": "巨潮公告",
                    "source_item_id": "cninfo:9901",
                    "title": "[科德教育] 第六届董事会第十二次会议决议公告",
                    "detail": f"法定公告（{today_iso}）· 科德教育(300192)",
                    "url": "https://static.cninfo.com.cn/finalpage/test/9901.pdf",
                    "pub_date": f"{today_iso} 10:12:00",
                    "timestamp": t0 + 720_000,
                    "importance_level": 0,
                    "source_tier": "T0",
                    "stock_hits": [{"ts_code": "300192.SZ", "name": "科德教育"}],
                }
            ],
            now_ms=t0 + 725_000,
        )
        inc3 = news_api.get_news(range_key="today", since_seq=seq2, enrich_quotes=False)
        assert inc3["incremental"] is True
        assert len(inc3["items"]) == 1
        t1_card = inc3["items"][0]
        assert t1_card["source_tier"] == "T1"
        assert len(t1_card.get("t0_filings") or []) == 1
        assert t1_card["t0_filings"][0]["title"] == "[科德教育] 第六届董事会第十二次会议决议公告"
        assert t1_card["t0_filings"][0]["url"].endswith("9901.pdf")
        assert t1_card["seq"] > seq2
        seq3 = inc3["latest_seq"]

        # 4) 重大 T0 法定公告（命中「回购」信号词 → is_focus=1 独立进主电报流，不与 T1 聚簇互吞，同时优先级高于例行公告挂到父卡首位）
        news_api.ingest_news_items(
            [
                {
                    "source": "巨潮公告",
                    "source_item_id": "cninfo:9902",
                    "title": "[科德教育] 关于参股公司回购事项进展暨风险提示公告",
                    "detail": f"法定公告（{today_iso}）· 科德教育(300192)",
                    "url": "https://static.cninfo.com.cn/finalpage/test/9902.pdf",
                    "pub_date": f"{today_iso} 10:14:00",
                    "timestamp": t0 + 840_000,
                    "importance_level": 1,
                    "source_tier": "T0",
                    "stock_hits": [{"ts_code": "300192.SZ", "name": "科德教育"}],
                }
            ],
            now_ms=t0 + 845_000,
        )
        inc4 = news_api.get_news(range_key="today", since_seq=seq3, enrich_quotes=False)
        assert inc4["incremental"] is True
        tiers = {it["source_tier"] for it in inc4["items"]}
        assert tiers == {"T0", "T1"}
        refreshed_t1 = next(it for it in inc4["items"] if it["source_tier"] == "T1")
        assert refreshed_t1["t0_filings"][0]["title"] == "[科德教育] 关于参股公司回购事项进展暨风险提示公告"

    # PIT 严格验证：10:05 历史快照绝不泄漏 10:08 的财联社印证，也绝不挂载 10:12 的巨潮公告
    hist = news_api.history_snapshot(before_ms=t0 + 300_000, scope="focus")
    assert len(hist) == 1
    assert hist[0].get("corroborating_sources") is None or len(hist[0]["corroborating_sources"]) == 1
    news_api.attach_t0_filings(hist, upper_ms=t0 + 300_000)
    assert not hist[0].get("t0_filings")


def test_stock_chip_enrichment_quotes_and_local_streaks(isolated_upgrade_db):
    """个股芯片同时叠加腾讯行情（含 quote_date）与本地 market_limit_snapshots 连板身位。"""
    with closing(db.get_conn()) as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS market_limit_snapshots (
                trade_date TEXT NOT NULL,
                bucket_ts TEXT NOT NULL,
                direction TEXT NOT NULL,
                total INTEGER NOT NULL,
                symbols TEXT NOT NULL,
                streaks TEXT NOT NULL
            )"""
        )
        conn.execute(
            """INSERT INTO market_limit_snapshots (trade_date, bucket_ts, direction, total, symbols, streaks)
               VALUES (?, ?, 'up', 2, '["002045.SZ","300192.SZ"]', '{"002045.SZ": 3, "300192.SZ": 1}')""",
            ("2026-12-18", "2026-12-18 15:10"),
        )
        conn.commit()

    fake_quotes = {
        "002045": {"price": 13.46, "pct_chg": 9.97, "quote_date": "2026-12-18"},
        "300192": {"price": 18.20, "pct_chg": 2.35, "quote_date": "2026-12-18"},
    }
    items = [
        {
            "title": "测试条目",
            "stock_hits": [
                {"ts_code": "002045.SZ", "name": "国光电器"},
                {"ts_code": "300192.SZ", "name": "科德教育"},
            ],
        }
    ]
    with mock.patch.object(news_sources, "_fetch_tencent_chip_quotes", return_value=fake_quotes), \
         mock.patch.dict("os.environ", {"TUSHARE_TOKEN": "real-like-token"}):
        qdate, sdate = news_sources.enrich_stock_hits_market_context(items, allow_network_quotes=True)

    assert qdate == "2026-12-18"
    assert sdate == "2026-12-18"
    h0, h1 = items[0]["stock_hits"]
    assert h0["pct_chg"] == 9.97
    assert h0["quote_date"] == "2026-12-18"
    assert h0["limit_streak"] == 3
    assert h0["streak_label"] == "3连板"
    assert h1["pct_chg"] == 2.35
    assert h1["limit_streak"] == 1
    assert h1["streak_label"] == "首板"


def test_intraday_cache_ttl_and_poll_schedule():
    """盘中交易时段 20s 轮询 + 15s 短缓存，午休/盘后退回 300s/60s 礼貌频率。"""
    mon_am = datetime(2026, 12, 21, 10, 15, tzinfo=news_api._CN_TZ)
    mon_lunch = datetime(2026, 12, 21, 12, 10, tzinfo=news_api._CN_TZ)
    mon_pm = datetime(2026, 12, 21, 14, 45, tzinfo=news_api._CN_TZ)
    mon_eve = datetime(2026, 12, 21, 19, 0, tzinfo=news_api._CN_TZ)
    sun = datetime(2026, 12, 20, 10, 30, tzinfo=news_api._CN_TZ)

    assert news_api._next_poll_interval_seconds(mon_am) == 20
    assert news_api._next_poll_interval_seconds(mon_pm) == 20
    assert news_api._next_poll_interval_seconds(mon_lunch) == 300
    assert news_api._next_poll_interval_seconds(mon_eve) == 60
    assert news_api._next_poll_interval_seconds(sun) == 900

    assert news_api._current_cache_ttl_seconds(mon_am) == 15.0
    assert news_api._current_cache_ttl_seconds(mon_pm) == 15.0
    assert news_api._current_cache_ttl_seconds(mon_lunch) == 60.0
    assert news_api._current_cache_ttl_seconds(sun) == 60.0


def test_since_seq_pagination_never_drops_items_when_pool_exceeds_cap(isolated_upgrade_db):
    """Codex 盲审 P0 回归：全池超 cap 时先过滤 since_seq 再分页，且 latest_seq 仅推进到实际下发最大 seq。"""
    today_iso = datetime.now(news_api._CN_TZ).date().isoformat()
    base_ms = _ms(f"{today_iso} 09:30:00")
    entities = ["美联储", "英伟达", "谷歌", "OpenAI", "微软", "苹果", "亚马逊", "特斯拉"]

    # 先写入 4 条较新时间戳基线条目（id 1..4）
    news_api.ingest_news_items(
        [
            {
                "source": "财联社电报",
                "source_item_id": f"base-{i}",
                "title": f"{entities[i]}发布重大算力扩产订单批次{i}",
                "detail": "",
                "pub_date": f"{today_iso} 10:{10 + i:02d}:00",
                "timestamp": base_ms + (40 + i) * 60_000,
                "source_tier": "T1",
            }
            for i in range(4)
        ],
        now_ms=base_ms + 50 * 60_000,
    )
    cursor0 = news_api._current_db_max_seq()

    # 再晚到入库 4 条早盘补采条目（timestamp 更早、位于 filtered[:2] 之外，但 id 5..8 > cursor0）
    news_api.ingest_news_items(
        [
            {
                "source": "金十数据",
                "source_item_id": f"late-{i}",
                "title": f"{entities[4 + i]}宣布关键芯片合作扩产订单{i}",
                "detail": "",
                "pub_date": f"{today_iso} 09:{31 + i:02d}:00",
                "timestamp": base_ms + (1 + i) * 60_000,
                "source_tier": "T1",
            }
            for i in range(4)
        ],
        now_ms=base_ms + 60 * 60_000,
    )
    final_db_seq = news_api._current_db_max_seq()

    with mock.patch.object(news_api, "_get_full_pool_snapshot", side_effect=lambda *a, **k: {
        "items": news_api.history_snapshot(scope="focus"),
        "sources": ["财联社电报", "金十数据"],
        "errors": [],
        "updated_at": f"{today_iso} 10:30:00",
        "latest_seq": news_api._current_db_max_seq(),
        "latest_t0_seq": news_api._current_db_max_t0_seq(),
        "source_health": {},
    }):
        # limit=2 强制触发增量分页：第一页只能推进到第 2 条增量 seq，第二页补齐剩余 2 条，零遗漏
        p1 = news_api.get_news(range_key="today", since_seq=cursor0, limit=2, enrich_quotes=False)
        assert len(p1["items"]) == 2
        assert p1["latest_seq"] < final_db_seq

        p2 = news_api.get_news(range_key="today", since_seq=p1["latest_seq"], limit=2, enrich_quotes=False)
        assert len(p2["items"]) == 2
        assert p2["latest_seq"] == final_db_seq

        delivered_ids = {it["id"] for it in p1["items"]} | {it["id"] for it in p2["items"]}
        assert len(delivered_ids) == 4
        assert all(i > cursor0 for i in delivered_ids)

        # 第三次查询命中空增量快路径
        p3 = news_api.get_news(range_key="today", since_seq=p2["latest_seq"], limit=2, enrich_quotes=False)
        assert p3["items"] == []
        assert p3["latest_seq"] == final_db_seq


def test_concurrent_ingest_same_batch_is_race_free(isolated_upgrade_db):
    """线上实测回归：后台轮询与前端 force=true 并发写同一批快讯，零 UNIQUE constraint 冲突且幂等不翻倍。"""
    import threading

    today_iso = datetime.now(news_api._CN_TZ).date().isoformat()
    t0 = _ms(f"{today_iso} 10:00:00")
    batch = [
        {
            "source": "财联社电报",
            "source_item_id": f"race-{i}",
            "title": f"英伟达发布新一代算力芯片订单进展{i}",
            "detail": "",
            "pub_date": f"{today_iso} 10:0{i}:00",
            "timestamp": t0 + i * 60_000,
            "importance_level": 1,
            "source_tier": "T1",
        }
        for i in range(6)
    ]
    errors: list[Exception] = []
    barrier = threading.Barrier(4)

    def _worker():
        try:
            barrier.wait(timeout=3)
            news_api.ingest_news_items(batch, now_ms=t0 + 600_000)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_worker) for _ in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=5)

    assert errors == []
    with closing(db.get_conn()) as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM news_items").fetchone()[0]
    assert cnt == 6


def test_snapshot_and_cursor_are_atomic_under_single_read_txn(isolated_upgrade_db):
    """Codex P1-1 回归：快照与 latest_seq / latest_t0_seq 在同一只读事务获取，并发写不会让游标越过快照外新行。"""
    today_iso = datetime.now(news_api._CN_TZ).date().isoformat()
    t0 = _ms(f"{today_iso} 10:00:00")
    news_api.ingest_news_items(
        [
            {
                "source": "财联社电报",
                "source_item_id": "snap-1",
                "title": "英伟达算力芯片首批订单落地",
                "detail": "",
                "pub_date": f"{today_iso} 10:00:00",
                "timestamp": t0,
                "importance_level": 1,
                "source_tier": "T1",
            }
        ],
        now_ms=t0 + 1000,
    )
    orig_row_to_item = news_api._row_to_news_item
    injected = {"done": False}

    def _row_with_concurrent_write(row):
        if not injected["done"]:
            injected["done"] = True
            # 模拟快照读取中途另一请求写入新快讯（id=2）
            news_api.ingest_news_items(
                [
                    {
                        "source": "财联社电报",
                        "source_item_id": "snap-concurrent-2",
                        "title": "华为昇腾服务器新增千亿订单",
                        "detail": "",
                        "pub_date": f"{today_iso} 10:05:00",
                        "timestamp": t0 + 300_000,
                        "importance_level": 1,
                        "source_tier": "T1",
                    }
                ],
                now_ms=t0 + 301_000,
            )
        return orig_row_to_item(row)

    with mock.patch.object(news_api, "_row_to_news_item", side_effect=_row_with_concurrent_write):
        items, max_seq, max_t0_seq = news_api._history_snapshot_with_cursors(scope="focus", clustered=True)

    # 快照只看到第 1 条，且同一只读事务中的 max_seq 也必须锁定在 1，绝不越过并发写入的 id=2
    assert len(items) == 1
    assert max_seq == int(items[0]["id"])
    assert max_t0_seq == 0
    assert news_api._current_db_max_seq() > max_seq


def test_incremental_pagination_keeps_shared_t0_seq_group_intact(isolated_upgrade_db):
    """Codex P1-2 回归：多张父卡因挂载同一条 T0 公告共享相同 seq 时，分页边界完整下发同 seq 组不漏条。"""
    today_iso = datetime.now(news_api._CN_TZ).date().isoformat()
    t0 = _ms(f"{today_iso} 09:40:00")
    # 先入库 3 条不同快讯均关联 300192 科德教育（跨不同实体不聚簇，id=1,2,3），取基线 cursor0=3
    parent_specs = [
        ("英伟达", "科德教育与英伟达签署算力芯片合作订单"),
        ("华为", "科德教育中标华为昇腾数据中心订单"),
        ("特斯拉", "科德教育切入特斯拉人形机器人产线订单"),
    ]
    news_api.ingest_news_items(
        [
            {
                "source": "财联社电报",
                "source_item_id": f"tie-parent-{i}",
                "title": title,
                "detail": f"科德教育(300192)联合{ent}披露新订单",
                "pub_date": f"{today_iso} 09:{40 + i}:00",
                "timestamp": t0 + i * 60_000,
                "importance_level": 1,
                "source_tier": "T1",
            }
            for i, (ent, title) in enumerate(parent_specs)
        ],
        now_ms=t0 + 200_000,
    )
    cursor0 = news_api._current_db_max_seq()

    # 再入库 1 条新 T0 公告关联 300192（id=4），使 3 张父卡全部获得相同的 seq=4
    news_api.ingest_news_items(
        [
            {
                "source": "巨潮公告",
                "source_item_id": "cninfo-tie-1",
                "title": "[科德教育] 关于签署重大算力合同的公告",
                "detail": "科德教育正式公告签署重大算力订单合同",
                "url": "https://static.cninfo.com.cn/finalpage/tie.PDF",
                "pub_date": f"{today_iso} 09:50:00",
                "timestamp": t0 + 600_000,
                "importance_level": 1,
                "source_tier": "T0",
                "stock_hits": [{"ts_code": "300192.SZ", "name": "科德教育"}],
            }
        ],
        now_ms=t0 + 601_000,
    )
    t0_seq = news_api._current_db_max_seq()
    assert t0_seq > cursor0

    news_api._CACHE.clear()
    snap_items, snap_seq, snap_t0 = news_api._history_snapshot_with_cursors(scope="focus", clustered=True)
    with mock.patch.object(news_api, "_get_full_pool_snapshot", return_value={
        "items": snap_items,
        "sources": ["财联社电报", "巨潮公告"],
        "errors": [],
        "updated_at": f"{today_iso} 09:55:00",
        "latest_seq": snap_seq,
        "latest_t0_seq": snap_t0,
        "source_health": {},
    }):
        # limit=2 切入 3 张共享 seq=t0_seq 的父卡组：必须完整带上同 seq 组全部 3 张（绝不腰斩漏下第 3 张）
        page = news_api.get_news(range_key="today", since_seq=cursor0, limit=2, enrich_quotes=False)
    parent_ids = {it["id"] for it in page["items"] if it.get("source_tier") != "T0"}
    assert len(parent_ids) == 3
    assert page["latest_seq"] == t0_seq

    # Round-2 Codex P1 回归：快照形成后再并发写入更新的 T0 公告（id > snap_seq），
    # 沿用旧快照调用 get_news 时 attach_t0_filings 不得跨过 snap_seq 抬高游标越界
    news_api.ingest_news_items(
        [
            {
                "source": "巨潮公告",
                "source_item_id": "cninfo-tie-future-after-snap",
                "title": "[科德教育] 补充进展公告",
                "detail": "科德教育补充重大合同进展",
                "url": "https://static.cninfo.com.cn/finalpage/tie2.PDF",
                "pub_date": f"{today_iso} 09:58:00",
                "timestamp": t0 + 1080_000,
                "importance_level": 1,
                "source_tier": "T0",
                "stock_hits": [{"ts_code": "300192.SZ", "name": "科德教育"}],
            }
        ],
        now_ms=t0 + 1081_000,
    )
    newer_t0_seq = news_api._current_db_max_seq()
    assert newer_t0_seq > snap_seq
    with mock.patch.object(news_api, "_get_full_pool_snapshot", return_value={
        "items": snap_items,
        "sources": ["财联社电报", "巨潮公告"],
        "errors": [],
        "updated_at": f"{today_iso} 09:55:00",
        "latest_seq": snap_seq,
        "latest_t0_seq": snap_t0,
        "source_health": {},
    }):
        bounded_page = news_api.get_news(range_key="today", since_seq=cursor0, limit=2, enrich_quotes=False)
    assert bounded_page["latest_seq"] == snap_seq
    assert all(
        all(int(f["id"]) <= snap_seq for f in (it.get("t0_filings") or []))
        for it in bounded_page["items"]
    )

