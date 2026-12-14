"""沪深交易所官网当日 ETF 份额替补源 + 主升期解绑宽基误杀 回归测试（2026-12-09）。"""
import io
import sys
import zipfile
from pathlib import Path
from unittest.mock import patch

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import etf_share_review as esr
import exchange_etf_share as ex
import tushare_client as tc


def _make_xlsx(rows: list[list[str]]) -> bytes:
    """构造标准最小 XLSX（sharedStrings + sheet1），全离线测试深交所 1945 解析器。"""
    strings: list[str] = []
    str_idx: dict[str, int] = {}

    def intern(val: str) -> int:
        if val not in str_idx:
            str_idx[val] = len(strings)
            strings.append(val)
        return str_idx[val]

    row_xml = []
    for r_i, row in enumerate(rows, start=1):
        cells = []
        for c_i, val in enumerate(row):
            col = chr(ord("A") + c_i)
            idx = intern(val)
            cells.append(f'<c r="{col}{r_i}" t="s"><v>{idx}</v></c>')
        row_xml.append(f'<row r="{r_i}">{"".join(cells)}</row>')

    ss_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        + "".join(f"<si><t>{s}</t></si>" for s in strings)
        + "</sst>"
    )
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{''.join(row_xml)}</sheetData></worksheet>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("xl/sharedStrings.xml", ss_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buf.getvalue()


def test_parse_sse_payload_filters_date_and_preserves_wan_unit():
    payload = {
        "result": [
            {"STAT_DATE": "2026-12-08", "SEC_CODE": "510300", "TOT_VOL": "5945358.77"},
            {"STAT_DATE": "2026-12-07", "SEC_CODE": "510050", "TOT_VOL": "2521326.68"},  # 错日必须丢弃
            {"STAT_DATE": "2026-12-08", "SEC_CODE": "510500", "TOT_VOL": "1,457,816.86"},
            {"STAT_DATE": "2026-12-08", "SEC_CODE": "BAD", "TOT_VOL": "100"},
            {"STAT_DATE": "2026-12-08", "SEC_CODE": "510010", "TOT_VOL": "0"},
        ]
    }
    df = ex.parse_sse_payload(payload, "20261208", "2026-12-08")
    assert list(df["ts_code"]) == ["510300.SH", "510500.SH"]
    assert list(df["trade_date"]) == ["20261208", "20261208"]
    assert df.loc[0, "fd_share"] == 5945358.77
    assert df.loc[1, "fd_share"] == 1457816.86


def test_parse_szse_meta_date_and_xlsx_unit_conversion():
    assert ex.parse_szse_meta_date([{"metadata": {"subname": "2026-12-08"}}]) == "2026-12-08"
    assert ex.parse_szse_meta_date([{"metadata": {"subname": ""}}]) is None
    assert ex.parse_szse_meta_date({}) is None

    raw = _make_xlsx([
        ["证券代码", "证券简称", "拟合指数", "当前规模(份)", "基金管理人"],
        ["159915", "创业板ETF易方达", "399006", "59,938,454,936", "易方达"],
        ["159919", "沪深300ETF嘉实", "399300", "21,306,816,676", "嘉实"],
    ])
    df = ex.parse_szse_1945_xlsx(raw, "20261208")
    assert list(df["ts_code"]) == ["159915.SZ", "159919.SZ"]
    assert df.loc[0, "fd_share"] == 5993845.4936
    assert df.loc[1, "fd_share"] == 2130681.6676


def test_fetch_szse_fail_closed_on_stale_subname():
    calls = []

    def fake_get(url, headers, timeout):
        calls.append(url)
        return b'[{"metadata": {"subname": "2026-12-07"}, "data": []}]'

    with patch.object(ex, "_http_get", side_effect=fake_get):
        df = ex.fetch_szse_etf_shares("20261208")
    assert df.empty
    # 日期不匹配时必须立即拦截，不得继续下载 XLSX
    assert len(calls) == 1


def test_fetch_exchange_etf_shares_requires_both_exchanges():
    sse_full = pd.DataFrame([
        {"ts_code": f"{510000 + i}.SH", "trade_date": "20261208", "fd_share": 100.0}
        for i in range(300)
    ])
    szse_full = pd.DataFrame([
        {"ts_code": f"{159000 + i}.SZ", "trade_date": "20261208", "fd_share": 100.0}
        for i in range(250)
    ])
    szse_short = szse_full.head(50)

    with patch.object(ex, "fetch_sse_etf_shares", return_value=sse_full), \
         patch.object(ex, "fetch_szse_etf_shares", return_value=szse_short):
        assert ex.fetch_exchange_etf_shares("20261208").empty

    with patch.object(ex, "fetch_sse_etf_shares", return_value=sse_full), \
         patch.object(ex, "fetch_szse_etf_shares", return_value=szse_full):
        out = ex.fetch_exchange_etf_shares("20261208")
        assert len(out) == 550


def test_fund_share_frame_uses_exchange_fallback_and_short_ttl_on_empty():
    fallback = pd.DataFrame([
        {"ts_code": f"{510000 + i}.SH", "trade_date": "20261208", "fd_share": 100.0}
        for i in range(600)
    ])
    empty = pd.DataFrame(columns=["ts_code", "trade_date", "fd_share"])
    cache_calls = []

    def fake_set(key, val, ttl=None):
        cache_calls.append((key, len(val), ttl))

    with patch.object(tc, "_cache_get", return_value=None), \
         patch.object(tc, "_read_local_fund_share_frame", return_value=None), \
         patch.object(tc, "_cache_set", side_effect=fake_set), \
         patch.object(tc.pro, "fund_share", return_value=empty), \
         patch.object(ex, "fetch_exchange_etf_shares", return_value=fallback):
        res = tc._get_fund_share_frame("20261208")
    assert len(res) == 600
    assert cache_calls[-1][2] is None  # 满额帧走正常长缓存

    cache_calls.clear()
    with patch.object(tc, "_cache_get", return_value=None), \
         patch.object(tc, "_read_local_fund_share_frame", return_value=None), \
         patch.object(tc, "_cache_set", side_effect=fake_set), \
         patch.object(tc.pro, "fund_share", return_value=empty), \
         patch.object(ex, "fetch_exchange_etf_shares", return_value=empty):
        res2 = tc._get_fund_share_frame("20261208")
    assert res2.empty
    assert cache_calls[-1][2] == tc._FUND_SHARE_EMPTY_CACHE_TTL_S  # 空表只短缓存 180s


def test_etf_share_review_fetch_share_uses_exchange_fallback():
    fallback = pd.DataFrame([
        {"ts_code": f"{510000 + i}.SH", "trade_date": "20261208", "fd_share": 100.0}
        for i in range(600)
    ])
    empty = pd.DataFrame(columns=["ts_code", "trade_date", "fd_share"])
    with patch.object(tc.pro, "fund_share", return_value=empty), \
         patch.object(ex, "fetch_exchange_etf_shares", return_value=fallback):
        out = esr._fetch_share("20261208")
    assert len(out) == 600


def test_classify_market_phase_not_blocked_by_missing_or_negative_broad_etf():
    base = {
        "operation_score": 82,
        "limit_up": 100,
        "amount_percentile": 65,
        "sh_index_risk": {"status": "ready", "below_ma20": False},
        "market_fund_behavior": {
            "status": "ready", "main_net_yi": 120.0, "etf_broad_net_yi": None,
        },
        "sector_flow_validation": [
            {"signal": "sustained_confirmed"},
            {"signal": "sustained_confirmed"},
        ],
        "short_term_relay": {"state": "strengthening"},
        "margin_leverage_risk": {"status": "ready", "risk_level": "normal"},
    }
    phase, detail = tc._classify_market_phase(base)
    assert phase == "主升期"
    assert "宽基ETF未回流" not in detail

    # 普涨日宽基逢高赎回为负，也不得误杀主升期
    base["market_fund_behavior"]["etf_broad_net_yi"] = -45.0
    phase2, detail2 = tc._classify_market_phase(base)
    assert phase2 == "主升期"
    assert "宽基ETF未回流" not in detail2

    # 全A主动大单为负依然阻断
    base["market_fund_behavior"]["main_net_yi"] = -80.0
    phase3, detail3 = tc._classify_market_phase(base)
    assert phase3 == "修复期"
    assert "全A主动大单未回流" in detail3
