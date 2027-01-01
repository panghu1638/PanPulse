"""席位显微镜（seat_scope）单测：口径对照、注入安全、合力判定、写闸、空态 parity。

核心验收线：同一席位同窗口，seat_scope 档案数字必须与 hot_money 画像
（build_seat_profiles 的 profiles / candidate_pool 两路）完全一致——
统计口径直接调用 hot_money 既有函数，本测试锁「禁止复制第二份口径」。
全部走临时库 + 打桩，零真实网络。
"""
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

import db as db_module
import hot_money
import maintenance
import seat_scope
from fastapi.testclient import TestClient

import main

BACKEND = Path(__file__).resolve().parents[1] / "backend"

WRITE_HEADERS = {"X-Stock-Review-Client": "decision-workbench"}
# 2026-10-30 审查 C1：无浏览器头的本机脚本写请求须持代理密钥（conftest 注入 env）
from local_security import PROXY_SECRET_HEADER, _PROXY_SECRET
if _PROXY_SECRET:
    WRITE_HEADERS[PROXY_SECRET_HEADER] = _PROXY_SECRET

TAIHUALU = "开源证券股份有限公司西安太华路证券营业部"
LASA = "东方财富证券股份有限公司拉萨团结路第二证券营业部"
LASA_DONGLU = "东方财富证券股份有限公司拉萨东环路第二证券营业部"
HUZHI = "沪股通专用"
JIGOU = "机构专用"
UNKNOWN_SEAT = "测试证券股份有限公司杭州测试路证券营业部"

# 2026-09 第一周的 6 个采集日（周三 09-09 起放假，便于记忆）
DATES = ("2026-09-01", "2026-09-02", "2026-09-03", "2026-09-04", "2026-09-07", "2026-09-08")


@pytest.fixture()
def seat_db(tmp_path, monkeypatch):
    """临时文件库：模块级 get_conn 每次开关连接，文件库才能跨连接共享状态。"""
    db_path = str(tmp_path / "seat_scope.db")
    monkeypatch.setattr(db_module, "DB_PATH", db_path)
    db_module.init_db()
    seat_scope._ensure_tables()  # dragon_tiger_* + tracked_seats 建表落在临时库
    hot_money._overview_cache.clear()
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    yield conn
    conn.close()
    hot_money._overview_cache.clear()


def _capture(conn, trade_date):
    conn.execute(
        """INSERT INTO dragon_tiger_capture_log (trade_date, record_count, stock_count)
           VALUES (?,?,1) ON CONFLICT(trade_date) DO UPDATE SET
             record_count=excluded.record_count, stock_count=excluded.stock_count""",
        (trade_date, 1),
    )


def _record(conn, trade_date, ts_code, seat, buy_yi, sell_yi, t1=None, t3=None,
            period="当日榜", stock_name=None, industry="半导体", pct_chg=5.0):
    conn.execute(
        """INSERT INTO dragon_tiger_records
           (trade_date, ts_code, stock_name, industry, seat, period,
            buy_yi, sell_yi, net_yi, reason, pct_chg, t1_pct, t3_pct)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (trade_date, ts_code, stock_name or ts_code, industry, seat, period,
         buy_yi, sell_yi, round(buy_yi - sell_yi, 2),
         "日涨幅偏离值达7%的证券", pct_chg, t1, t3),
    )


def _seed_profile_scene(conn):
    """对照测试造数：归因席位买/卖/3日榜/缺T+1混合 + 各日基线样本。"""
    for date in DATES:
        _capture(conn, date)
    # 09-01：太华路买 600001；拉萨/沪股通构成当日基线
    _record(conn, "2026-09-01", "600001.SH", TAIHUALU, 1.2, 0.2, t1=3.0, t3=6.0)
    _record(conn, "2026-09-01", "600006.SH", LASA, 0.7, 0.2, t1=1.0)
    _record(conn, "2026-09-01", "600002.SH", HUZHI, 2.2, 0.2, t1=-2.0)
    # 09-02：太华路净卖（不进买入战绩）；其他席位维持当日基线
    _record(conn, "2026-09-02", "600003.SH", TAIHUALU, 0.2, 1.0, t1=1.5)
    _record(conn, "2026-09-02", "600004.SH", "测试席位戊", 0.5, 0.2, t1=2.5)
    # 09-03：太华路买入但 T+1 未回填（只计 T+3）；机构专用维持基线
    _record(conn, "2026-09-03", "600002.SH", TAIHUALU, 0.8, 0.2, t3=4.0)
    _record(conn, "2026-09-03", "600005.SH", JIGOU, 0.6, 0.2, t1=2.0)
    # 09-04：太华路只有 3日榜行（画像口径不纳入当日榜聚合）
    _record(conn, "2026-09-04", "600001.SH", TAIHUALU, 1.1, 0.2, t1=0.5, period="3日榜")
    # 09-07：太华路再买 600001（负超额样本）
    _record(conn, "2026-09-07", "600001.SH", TAIHUALU, 1.4, 0.2, t1=-1.0, t3=-3.0)
    _record(conn, "2026-09-07", "600007.SH", LASA, 0.8, 0.2, t1=0.5)
    # 09-08：太华路无动作（次日承接判定用）
    _record(conn, "2026-09-08", "600008.SH", HUZHI, 1.7, 0.2, t1=4.0)
    # 陌生席位：10 笔净买（够 candidate_pool 门槛）+ 1 笔净卖
    codes = ("610001.SH", "610002.SH", "610003.SH", "610004.SH", "610005.SH")
    for index, date in enumerate(DATES[:5]):
        for code in codes[index % 5:]:
            _record(conn, date, code, UNKNOWN_SEAT, 0.5, 0.1, t1=1.0 + index)
    _record(conn, "2026-09-08", "610009.SH", UNKNOWN_SEAT, 0.1, 0.6, t1=-1.0)
    conn.commit()


# ---------------- 口径对照（验收线） ----------------

def test_config_seat_profile_equals_hot_money_profile(seat_db):
    """归因席位：seat_scope 档案 profile == build_seat_profiles 同席位同窗口数字。"""
    _seed_profile_scene(seat_db)

    hot_profile = hot_money.build_seat_profiles(DATES[-1])["profiles"]["taihuanlu"]
    result = seat_scope.get_seat_profile(TAIHUALU, days=120)

    assert result["profile"] == hot_profile
    # 造数锁语义：净买样本=2（09-01/09-07），09-03 缺 T+1 只进 T+3，卖/3日榜不计入
    assert hot_profile["window_buy_count"] == 3
    assert hot_profile["sample_count"] == 2
    assert hot_profile["t1_win_rate_pct"] is None  # 样本<20 不给胜率
    assert "不足" in hot_profile["win_rate_note"]
    # 档案口径外的话：上榜概况与动向
    assert result["match"]["key"] == "taihuanlu"
    assert result["appearance"]["appearance_days"] == 5  # 09-01..09-07 五个上榜日
    assert result["appearance"]["record_count"] == 5     # 其中 09-04 是 3日榜行
    assert [a["trade_date"] for a in result["activities"]][:2] == ["2026-09-07", "2026-09-04"]


def test_unknown_seat_profile_equals_candidate_pool(seat_db):
    """陌生席位：精确名聚合口径 == build_seat_profiles candidate_pool 同席位数字。"""
    _seed_profile_scene(seat_db)

    candidates = hot_money.build_seat_profiles(DATES[-1])["candidate_pool"]
    entry = next(item for item in candidates if item["seat"] == UNKNOWN_SEAT)
    result = seat_scope.get_seat_profile(UNKNOWN_SEAT, days=120)["profile"]

    assert result["window_buy_count"] == entry["buy_count"]
    for key in (
        "sample_count", "avg_t1_excess_pct", "t1_win_rate_pct", "avg_t3_excess_pct",
    ):
        assert result[key] == entry[key], key


def test_profile_empty_state_keeps_parity_shape(seat_db):
    """库内无采集日/席位无记录：结构字段齐全 + 显性标注，不伪造数字。"""
    result = seat_scope.get_seat_profile("完全不存在的席位", days=120)
    assert result["profile"]["sample_count"] == 0
    assert result["profile"]["avg_t1_excess_pct"] is None
    assert result["appearance"]["record_count"] == 0
    assert result["window"]["available_sessions"] == 0
    assert result["window"]["note"] == "库内暂无龙虎榜采集日"
    assert result["source"] and result["source_label"] and result["notes"]

    _capture(seat_db, "2026-09-08")
    seat_db.commit()
    result = seat_scope.get_seat_profile("完全不存在的席位", days=120)
    assert result["window"]["available_sessions"] == 1
    assert result["window"]["capped_by_data"] is True
    assert "不足请求窗口" in result["window"]["note"]


def test_window_cap_follows_retention_constant():
    """窗口上限引用 maintenance 保留常量，且直接超界调用会被钳制。"""
    assert seat_scope.MAX_WINDOW_DAYS == maintenance.DRAGON_TIGER_KEEP_DAYS == 365
    assert seat_scope._clean_days(9999) == seat_scope.MAX_WINDOW_DAYS
    assert seat_scope._clean_days(30) == 30
    assert seat_scope._clean_days(None) == seat_scope.DEFAULT_WINDOW_DAYS


# ---------------- 席位搜索（R1） ----------------

def test_search_fuzzy_match_with_attribution_and_tracked(seat_db):
    _seed_profile_scene(seat_db)
    seat_scope.add_tracked_seat(TAIHUALU)

    result = seat_scope.search_seats("太华路", days=120)
    assert [c["seat"] for c in result["candidates"]] == [TAIHUALU]
    candidate = result["candidates"][0]
    assert candidate["match"]["key"] == "taihuanlu"
    assert candidate["match"]["tier"] == "一线游资"
    assert candidate["tracked"] is True
    assert candidate["appearance_days"] == 5
    assert candidate["latest_trade_date"] == "2026-09-07"

    # 跟踪名单里的另一字符串只要命中同一归因，档案也标跟踪
    profile = seat_scope.get_seat_profile("开源证券股份有限公司西安太华路证券营业部")
    assert profile["tracked"] is True
    # 公共通道席位照常可查，但无归因
    assert seat_scope.search_seats("沪股通")["candidates"][0]["match"] is None


def test_tracked_alias_keeps_toggle_loop_closed(seat_db):
    """归因别名闭环：跟踪团结路串后打开东环路串档案 → tracked=true 且
    tracked_name 指回名单里的真实串；移除按 tracked_name 走不断环
    （按档案串移除会 404——2026-10-02 审查修复的闭环断点）。"""
    for date in DATES:
        _capture(seat_db, date)
    _record(seat_db, "2026-09-07", "600100.SH", LASA, 1.0, 0.1)
    _record(seat_db, "2026-09-08", "600101.SH", LASA_DONGLU, 0.8, 0.1)
    seat_db.commit()
    seat_scope.add_tracked_seat(LASA)

    alias = seat_scope.get_seat_profile(LASA_DONGLU, days=120)
    assert alias["tracked"] is True
    assert alias["tracked_name"] == LASA  # 名单里的真实串，而非档案串

    with pytest.raises(LookupError):
        seat_scope.remove_tracked_seat(LASA_DONGLU)  # 直接用档案串确实会断

    assert seat_scope.remove_tracked_seat(alias["tracked_name"]) == {"ok": True, "name": LASA}
    after = seat_scope.get_seat_profile(LASA_DONGLU, days=120)
    assert after["tracked"] is False
    assert after["tracked_name"] is None

    # 精确名跟踪时 tracked_name 就是自身；搜索候选的跟踪标记与档案同口径
    seat_scope.add_tracked_seat(LASA_DONGLU)
    exact = seat_scope.get_seat_profile(LASA_DONGLU, days=120)
    assert exact["tracked_name"] == LASA_DONGLU
    tracked_flags = {
        c["seat"]: c["tracked"] for c in seat_scope.search_seats("拉萨", days=120)["candidates"]
    }
    assert tracked_flags[LASA_DONGLU] is True
    seat_scope.remove_tracked_seat(LASA_DONGLU)
    tracked_flags = {
        c["seat"]: c["tracked"] for c in seat_scope.search_seats("拉萨", days=120)["candidates"]
    }
    assert tracked_flags[LASA_DONGLU] is False


def test_search_escapes_like_wildcards(seat_db):
    for date in DATES:
        _capture(seat_db, date)
    _record(seat_db, "2026-09-01", "600001.SH", "测试席位A_1", 1.0, 0.0)
    _record(seat_db, "2026-09-01", "600002.SH", "测试席位A21", 1.0, 0.0)
    seat_db.commit()

    result = seat_scope.search_seats("A_1", days=120)
    assert [c["seat"] for c in result["candidates"]] == ["测试席位A_1"]


def test_search_is_injection_safe(seat_db):
    _seed_profile_scene(seat_db)

    result = seat_scope.search_seats("'; DROP TABLE dragon_tiger_records; --", days=120)
    assert result["candidates"] == []
    # 参数化查询：表还在、数据还在
    count = seat_db.execute("SELECT COUNT(*) FROM dragon_tiger_records").fetchone()[0]
    assert count > 0


def test_search_requires_two_chars(seat_db):
    _seed_profile_scene(seat_db)

    result = seat_scope.search_seats("太", days=120)
    assert result["candidates"] == []
    assert "至少2个字符" in result["notes"][0]


def test_search_truncates_beyond_limit(seat_db):
    for date in DATES:
        _capture(seat_db, date)
    for index in range(21):
        _record(seat_db, "2026-09-08", f"6100{index:02d}.SH", f"批量测试席位{index:02d}号", 1.0, 0.0)
    seat_db.commit()

    result = seat_scope.search_seats("批量测试席位", days=120)
    assert len(result["candidates"]) == seat_scope._SEARCH_RESULT_LIMIT == 20
    assert result["truncated"] is True


# ---------------- 个股反查（R2） ----------------

def _seed_stock_scene(conn, tracked=True):
    for date in DATES:
        _capture(conn, date)
    # 09-07：600100 两个可跟踪买方 + 一个陌生买方 + 一个卖方
    _record(conn, "2026-09-07", "600100.SH", "席位甲", 1.1, 0.1)
    _record(conn, "2026-09-07", "600100.SH", "席位乙", 0.7, 0.1)
    _record(conn, "2026-09-07", "600100.SH", "席位丙", 0.4, 0.0)
    _record(conn, "2026-09-07", "600100.SH", "席位丁", 0.0, 2.0, t1=3.0)
    # 09-08：600101 仅一个跟踪买方，另一跟踪席位是卖方（卖方不算合力）
    _record(conn, "2026-09-08", "600101.SH", "席位甲", 0.9, 0.1, t1=1.0)
    _record(conn, "2026-09-08", "600101.SH", "席位乙", 0.1, 1.0, t1=1.0)
    _record(conn, "2026-09-08", "600101.SH", "席位丙", 0.5, 0.1, t1=1.0)
    conn.commit()
    if tracked:
        seat_scope.add_tracked_seat("席位甲")
        seat_scope.add_tracked_seat("席位乙")


def test_stock_seats_ranks_directions_and_synergy(seat_db):
    _seed_stock_scene(seat_db)

    result = seat_scope.get_stock_seats("600100", days=120)
    assert result["available"] is True
    assert result["ts_code"] == "600100.SH"
    assert result["summary"] == {
        "list_day_count": 1,
        "tracked_appearance_count": 2,
        "synergy_day_count": 1,
    }

    day = result["days"][0]
    assert day["trade_date"] == "2026-09-07"
    assert day["synergy"] is True
    assert day["synergy_seats"] == ["席位甲", "席位乙"]
    seats = {row["seat"]: row for row in day["seats"]}
    assert seats["席位甲"]["buy_rank"] == 1
    assert seats["席位乙"]["buy_rank"] == 2
    assert seats["席位丙"]["buy_rank"] == 3
    assert seats["席位丁"]["buy_rank"] is None
    assert seats["席位丁"]["sell_rank"] == 1
    assert seats["席位丁"]["direction"] == "卖出"
    assert seats["席位丁"]["behavior"] == "高位兑现"  # 净卖 + 当日涨5%
    assert seats["席位甲"]["tracked"] is True
    assert seats["席位丙"]["tracked"] is False


def test_synergy_requires_two_tracked_buyers(seat_db):
    _seed_stock_scene(seat_db)

    result = seat_scope.get_stock_seats("600101", days=120)
    day = result["days"][0]
    # 席位乙当日是卖方：跟踪买方只有席位甲 → 不标合力，但高亮保留
    assert day["synergy"] is False
    assert day["synergy_seats"] == []
    tracked = {row["seat"]: row for row in day["seats"] if row["tracked"]}
    assert set(tracked) == {"席位甲", "席位乙"}
    assert result["summary"]["synergy_day_count"] == 0


def test_stock_seats_empty_and_out_of_window_states(seat_db):
    _seed_stock_scene(seat_db)
    _capture(seat_db, "2026-01-15")
    _record(seat_db, "2026-01-15", "600102.SH", "席位甲", 1.0, 0.0, t1=2.0)
    seat_db.commit()

    never = seat_scope.get_stock_seats("600999", days=120)
    assert never["available"] is False
    assert never["days"] == []
    assert never["summary"]["list_day_count"] == 0
    assert never["has_history"] is False
    assert "无龙虎榜上榜记录" in never["note"]
    assert never["source"] and never["tracked_seats"] == ["席位乙", "席位甲"]  # sorted()

    # 600102 只在窗口外上榜：显性标注而非静默空集
    outside = seat_scope.get_stock_seats("600102", days=5)
    assert outside["available"] is False
    assert outside["has_history"] is True
    assert "窗口外" in outside["note"]


# ---------------- 席位跟踪（R3） ----------------

def test_tracked_seat_crud_idempotent_and_validation(seat_db):
    first = seat_scope.add_tracked_seat("  席位甲  ", "测试备注")
    assert first["name"] == "席位甲"
    assert first["added_at"]
    assert first["note"] == "测试备注"

    # 幂等：重名只更新备注，加入时间保留
    second = seat_scope.add_tracked_seat("席位甲", "改备注")
    assert second["note"] == "改备注"
    assert second["added_at"] == first["added_at"]

    with pytest.raises(ValueError):
        seat_scope.add_tracked_seat("   ")
    with pytest.raises(ValueError):
        seat_scope.add_tracked_seat("x" * 121)

    assert seat_scope.remove_tracked_seat("席位甲") == {"ok": True, "name": "席位甲"}
    with pytest.raises(LookupError):
        seat_scope.remove_tracked_seat("席位甲")


def test_tracked_view_merges_recent_timeline(seat_db):
    for date in DATES:
        _capture(seat_db, date)
    _record(seat_db, "2026-09-07", "600100.SH", "席位甲", 1.1, 0.1, t1=3.0)
    _record(seat_db, "2026-09-01", "600001.SH", "席位甲", 0.8, 0.1)  # 窗口外
    _record(seat_db, "2026-09-03", "600005.SH", "席位乙", 0.6, 0.1)
    seat_db.commit()
    seat_scope.add_tracked_seat("席位甲")
    seat_scope.add_tracked_seat("席位乙")
    seat_scope.add_tracked_seat("席位丙")  # 近期无动向：计 0 不消失

    view = seat_scope.get_tracked_seats_view(recent_days=5)
    assert view["recent_window"]["available_sessions"] == 5
    seats = {seat["name"]: seat for seat in view["seats"]}
    assert seats["席位甲"]["recent_record_count"] == 1
    assert seats["席位甲"]["latest_trade_date"] == "2026-09-07"
    assert seats["席位乙"]["recent_record_count"] == 1
    assert seats["席位丙"]["recent_record_count"] == 0
    assert seats["席位丙"]["latest_trade_date"] is None
    assert [item["trade_date"] for item in view["timeline"]] == ["2026-09-07", "2026-09-03"]
    assert all(item["seat"] in {"席位甲", "席位乙"} for item in view["timeline"])


def test_tracked_view_empty_state(seat_db):
    view = seat_scope.get_tracked_seats_view()
    assert view["seats"] == []
    assert view["timeline"] == []
    assert "尚未跟踪" in view["notes"][0]
    assert view["source"] and view["source_label"]


# ---------------- API 契约 + 写闸 ----------------

@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db_module, "DB_PATH", str(tmp_path / "seat_api.db"))
    db_module.init_db()
    seat_scope._ensure_tables()
    hot_money._overview_cache.clear()
    return TestClient(main.app, client=("127.0.0.1", 50000))


@pytest.fixture()
def remote_client(tmp_path, monkeypatch):
    monkeypatch.setattr(db_module, "DB_PATH", str(tmp_path / "seat_api.db"))
    db_module.init_db()
    seat_scope._ensure_tables()
    hot_money._overview_cache.clear()
    return TestClient(main.app, client=("192.168.1.23", 50000))


def _seed_via_api_db():
    with closing(db_module.get_conn()) as conn:
        for date in DATES:
            _capture(conn, date)
        _record(conn, "2026-09-07", "600100.SH", "席位甲", 1.1, 0.1, t1=3.0)
        conn.commit()


def test_api_search_contract(client):
    _seed_via_api_db()

    missing = client.get("/api/stocks/hot-money/seats")
    assert missing.status_code == 422
    too_far = client.get("/api/stocks/hot-money/seats", params={"q": "席位甲", "days": 400})
    assert too_far.status_code == 422

    ok = client.get("/api/stocks/hot-money/seats", params={"q": "席位甲", "days": 120})
    assert ok.status_code == 200
    body = ok.json()
    assert body["candidates"][0]["seat"] == "席位甲"
    assert body["candidates"][0]["appearance_days"] == 1
    for key in ("window", "source", "source_label", "notes", "truncated"):
        assert key in body


def test_api_profile_and_stock_routes(client):
    _seed_via_api_db()

    no_seat = client.get("/api/stocks/hot-money/seats/profile")
    assert no_seat.status_code == 422

    profile = client.get(
        "/api/stocks/hot-money/seats/profile",
        params={"seat": "席位甲", "days": 120},
    )
    assert profile.status_code == 200
    body = profile.json()
    assert body["seat"] == "席位甲"
    assert body["profile"]["window_buy_count"] == 1
    assert body["profile"]["sample_count"] == 1

    stock = client.get("/api/stocks/hot-money/stocks/600100/seats", params={"days": 120})
    assert stock.status_code == 200
    assert stock.json()["days"][0]["seats"][0]["seat"] == "席位甲"


def test_api_tracked_seats_write_gate(client, remote_client):
    _seed_via_api_db()

    # 无标识头的写请求：与全站自选增删同一拒绝语义
    rejected = client.post("/api/stocks/hot-money/tracked-seats", json={"name": "席位甲"})
    assert rejected.status_code == 403
    # 2026-10-30 审查 C1：无浏览器头的写先被代理密钥门禁拦（远程只读文案）
    assert "远程访问只读" in rejected.json()["detail"]
    rejected_delete = client.delete(
        "/api/stocks/hot-money/tracked-seats", params={"seat": "席位甲"},
    )
    assert rejected_delete.status_code == 403

    # 远程 socket（iPad 只读语义）：带标识头也拒绝
    remote = remote_client.post(
        "/api/stocks/hot-money/tracked-seats",
        json={"name": "席位甲"},
        headers=WRITE_HEADERS,
    )
    assert remote.status_code == 403
    assert "远程访问只读" in remote.json()["detail"]

    # 本机工作台：标识头放行
    added = client.post(
        "/api/stocks/hot-money/tracked-seats",
        json={"name": "席位甲", "note": "通过API加入"},
        headers=WRITE_HEADERS,
    )
    assert added.status_code == 200
    assert added.json()["name"] == "席位甲"

    # GET 永远放行（含远程），且能看到刚加入的席位
    for api_client in (client, remote_client):
        view = api_client.get("/api/stocks/hot-money/tracked-seats")
        assert view.status_code == 200
        assert [seat["name"] for seat in view.json()["seats"]] == ["席位甲"]

    removed = client.delete(
        "/api/stocks/hot-money/tracked-seats", params={"seat": "席位甲"},
        headers=WRITE_HEADERS,
    )
    assert removed.status_code == 200
    assert removed.json() == {"ok": True, "name": "席位甲"}
    missing = client.delete(
        "/api/stocks/hot-money/tracked-seats", params={"seat": "席位甲"},
        headers=WRITE_HEADERS,
    )
    assert missing.status_code == 404


def test_api_tracked_seat_validation(client):
    empty = client.post(
        "/api/stocks/hot-money/tracked-seats", json={"name": "   "},
        headers=WRITE_HEADERS,
    )
    assert empty.status_code == 400


# ---------------- 零外呼 ----------------

def test_read_paths_never_call_upstream(monkeypatch, seat_db):
    import tushare_client as tc

    def _boom(*args, **kwargs):
        raise AssertionError("席位显微镜只读本地 dragon_tiger_*/tracked_seats，不允许外呼")

    monkeypatch.setattr(tc.pro, "top_list", _boom)
    monkeypatch.setattr(tc.pro, "top_inst", _boom)
    monkeypatch.setattr(tc, "resolve_trade_date", _boom)
    monkeypatch.setattr(tc, "_get_stock_daily_frame", _boom)
    monkeypatch.setattr(tc, "_recent_trade_dates", _boom)

    _seed_profile_scene(seat_db)
    seat_scope.add_tracked_seat(TAIHUALU, "零外呼验证")

    assert seat_scope.search_seats("太华路", 120)["candidates"]
    profile = seat_scope.get_seat_profile(TAIHUALU, 120)
    assert profile["profile"]["sample_count"] == 2
    assert seat_scope.get_stock_seats("600001", 120)["available"] is True
    view = seat_scope.get_tracked_seats_view(5)
    assert [seat["name"] for seat in view["seats"]] == [TAIHUALU]


def test_seat_scope_excludes_st_stocks_from_search_profile_and_tracked(seat_db):
    """席位显微镜搜索/档案/跟踪速览剔除 ST 股且与 hot_money 口径一致；个股反查显式查代码仍保留。"""
    _capture(seat_db, "2026-09-07")
    _capture(seat_db, "2026-09-08")
    _record(seat_db, "2026-09-07", "600001.SH", TAIHUALU, 1.2, 0.2, t1=2.0, stock_name="正常科技")
    _record(seat_db, "2026-09-08", "300044.SZ", TAIHUALU, 0.9, 0.1, t1=5.0, stock_name="*ST赛为")
    _record(seat_db, "2026-09-08", "603778.SH", "仅买ST测试营业部", 0.8, 0.0, t1=4.0, stock_name="ST国晟")
    seat_db.commit()
    seat_scope.add_tracked_seat(TAIHUALU)

    # 搜索：剔除 ST 后的上榜日/净额与档案一致，仅买 ST 的席位不再出现
    search = seat_scope.search_seats("太华路", days=120)
    assert len(search["candidates"]) == 1
    cand = search["candidates"][0]
    assert cand["record_count"] == 1
    assert cand["appearance_days"] == 1
    assert cand["latest_trade_date"] == "2026-09-07"
    assert cand["total_net_yi"] == 1.0
    assert seat_scope.search_seats("仅买ST", days=120)["candidates"] == []

    # 档案：动向与概况不含 ST，且 profile 与 hot_money 完全一致
    profile = seat_scope.get_seat_profile(TAIHUALU, days=120)
    hot_profile = hot_money.build_seat_profiles("2026-09-08")["profiles"]["taihuanlu"]
    assert profile["profile"] == hot_profile
    assert [a["ts_code"] for a in profile["activities"]] == ["600001.SH"]
    assert profile["appearance"]["record_count"] == 1
    assert profile["appearance"]["latest_trade_date"] == "2026-09-07"

    # 跟踪速览：角标与时间线不含 ST
    tracked = seat_scope.get_tracked_seats_view(recent_days=5)
    assert tracked["seats"][0]["recent_record_count"] == 1
    assert tracked["seats"][0]["recent_net_yi"] == 1.0
    assert [a["ts_code"] for a in tracked["timeline"]] == ["600001.SH"]

    # 显式输入代码反查该 ST 股：保留真实原始上榜明细
    stock = seat_scope.get_stock_seats("300044", days=120)
    assert stock["available"] is True
    assert stock["name"] == "*ST赛为"
