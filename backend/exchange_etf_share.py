"""沪深交易所官网当日 ETF 份额直连替补源（2026-12-09 实测落地）。

定位（见 docs/data-source-stability-2026-10-19.md #12 补充）：
- Tushare `fund_share` 物理上滞后到 T+1 白天（实测近 20 个交易日均在 T+1 18:15 才补齐），
  而沪深两所官网在 T 日晚间中登清算完成后即可完整查询（2026-12-09 01:14 实测：
  Tushare 20261208 仍 0 行，同刻上交所 941 只 0.44s + 深交所 781 只 0.41s 均已完整公布）。
- 仅作为 Tushare `fund_share` 返回空/半截档时的**当日双所替补源**（历史日仍走 Tushare）。
- 严格 fail-closed：
  1. 上交所 `query.sse.com.cn` 每行必须校验 `STAT_DATE == YYYY-MM-DD`；
  2. 深交所 `www.szse.cn` `CATALOGID=1945` 为最新清算日快照，必须先读 JSON 元数据校验
     `metadata.subname == YYYY-MM-DD`，日期不匹配立刻返回空，绝不拿昨日冒充当日；
  3. 沪深两所必须**同时**就绪（各 ≥ 200 只且合计 ≥ 500 只）才合并输出，任一所未发布整日 fail-closed。
- 零第三方依赖：深交所单日 XLSX（~35KB）使用 Python 标准库 zipfile + xml.etree.ElementTree 解析，
  份额统一换算为「万份」（与 Tushare `fund_share.fd_share` 口径 100% 一致）。
"""
from __future__ import annotations

import io
import json
import logging
import re
import ssl
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

import pandas as pd

logger = logging.getLogger(__name__)

MIN_EXCHANGE_ROWS = 200
MIN_COMBINED_ROWS = 500

_SSE_URL_TMPL = (
    "https://query.sse.com.cn/commonQuery.do"
    "?sqlId=COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L&STAT_DATE={iso_date}"
)
_SZSE_META_URL = (
    "https://www.szse.cn/api/report/ShowReport/data"
    "?SHOWTYPE=JSON&CATALOGID=1945&TABKEY=tab1&PAGENO=1"
)
_SZSE_XLSX_URL = (
    "https://www.szse.cn/api/report/ShowReport"
    "?SHOWTYPE=xlsx&CATALOGID=1945&TABKEY=tab1"
)

_SSE_HEADERS = {
    "Referer": "https://www.sse.com.cn/",
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
}
_SZSE_HEADERS = {
    "Referer": "https://www.szse.cn/",
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
}
_XLSX_NS = {"a": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def _empty_frame() -> pd.DataFrame:
    return pd.DataFrame(columns=["ts_code", "trade_date", "fd_share"])


def _normalize_dates(trade_date: str) -> tuple[str, str] | None:
    digits = re.sub(r"\D", "", str(trade_date or ""))
    if len(digits) != 8:
        return None
    return digits, f"{digits[:4]}-{digits[4:6]}-{digits[6:]}"


def _http_get(url: str, headers: dict[str, str], timeout: float) -> bytes:
    req = urllib.request.Request(url, headers=headers)
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return resp.read()


def _parse_float(value: object) -> float | None:
    if value is None:
        return None
    text = str(value).replace(",", "").strip()
    if not text or text in ("-", "--"):
        return None
    try:
        num = float(text)
    except ValueError:
        return None
    return num if num > 0 else None


def parse_sse_payload(payload: dict, compact_date: str, iso_date: str) -> pd.DataFrame:
    """解析上交所 ETF 规模 JSON，强制核验每行 STAT_DATE == iso_date（TOT_VOL 单位=万份）。"""
    raw_rows = payload.get("result") or []
    if not isinstance(raw_rows, list):
        return _empty_frame()
    records = []
    seen: set[str] = set()
    for row in raw_rows:
        if not isinstance(row, dict):
            continue
        if str(row.get("STAT_DATE") or "").strip() != iso_date:
            continue
        code = str(row.get("SEC_CODE") or "").strip()
        if not re.fullmatch(r"\d{6}", code):
            continue
        fd_share = _parse_float(row.get("TOT_VOL"))
        if fd_share is None:
            continue
        ts_code = f"{code}.SH"
        if ts_code in seen:
            continue
        seen.add(ts_code)
        records.append({
            "ts_code": ts_code,
            "trade_date": compact_date,
            "fd_share": fd_share,
        })
    return pd.DataFrame(records, columns=["ts_code", "trade_date", "fd_share"]) if records else _empty_frame()


def parse_szse_meta_date(payload: object) -> str | None:
    """从深交所 CATALOGID=1945 JSON 元数据提取最新快照日期（metadata.subname）。"""
    if not isinstance(payload, list) or not payload or not isinstance(payload[0], dict):
        return None
    meta = payload[0].get("metadata")
    if not isinstance(meta, dict):
        return None
    subname = str(meta.get("subname") or "").strip()
    m = re.search(r"\d{4}-\d{2}-\d{2}", subname)
    return m.group(0) if m else None


def parse_szse_1945_xlsx(raw_bytes: bytes, compact_date: str) -> pd.DataFrame:
    """用 stdlib 解析深交所 1945 单日 XLSX（当前规模单位=份，÷10000 统一为万份）。"""
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root_s = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root_s.findall("a:si", _XLSX_NS):
                shared.append("".join(t.text or "" for t in si.findall(".//a:t", _XLSX_NS)))
        sheet_name = "xl/worksheets/sheet1.xml"
        if sheet_name not in zf.namelist():
            return _empty_frame()
        sheet = ET.fromstring(zf.read(sheet_name))

    parsed_rows: list[list[str]] = []
    for row in sheet.findall(".//a:sheetData/a:row", _XLSX_NS):
        vals: list[str] = []
        for cell in row.findall("a:c", _XLSX_NS):
            cell_type = cell.attrib.get("t")
            v = cell.find("a:v", _XLSX_NS)
            if v is None:
                is_el = cell.find("a:is", _XLSX_NS)
                vals.append(
                    "".join(x.text or "" for x in is_el.findall(".//a:t", _XLSX_NS))
                    if is_el is not None else ""
                )
            elif cell_type == "s":
                idx = int(v.text or "0")
                vals.append(shared[idx] if 0 <= idx < len(shared) else "")
            else:
                vals.append(v.text or "")
        if vals:
            parsed_rows.append(vals)

    if len(parsed_rows) < 2:
        return _empty_frame()

    header = [str(col).strip() for col in parsed_rows[0]]
    code_idx = next((i for i, h in enumerate(header) if "代码" in h), 0)
    scale_idx = next((i for i, h in enumerate(header) if "规模" in h or "份额" in h), 3)
    # 单位识别：默认「当前规模(份)」÷10000→万份；若表头明确标「万份」则不除
    divisor = 1.0 if (0 <= scale_idx < len(header) and "万" in header[scale_idx]) else 10000.0

    records = []
    seen: set[str] = set()
    for vals in parsed_rows[1:]:
        if max(code_idx, scale_idx) >= len(vals):
            continue
        code = str(vals[code_idx]).strip()
        if not re.fullmatch(r"\d{6}", code):
            continue
        raw_share = _parse_float(vals[scale_idx])
        if raw_share is None:
            continue
        ts_code = f"{code}.SZ"
        if ts_code in seen:
            continue
        seen.add(ts_code)
        records.append({
            "ts_code": ts_code,
            "trade_date": compact_date,
            "fd_share": round(raw_share / divisor, 4),
        })
    return pd.DataFrame(records, columns=["ts_code", "trade_date", "fd_share"]) if records else _empty_frame()


def fetch_sse_etf_shares(trade_date: str, timeout: float = 8.0) -> pd.DataFrame:
    norm = _normalize_dates(trade_date)
    if norm is None:
        return _empty_frame()
    compact_date, iso_date = norm
    try:
        raw = _http_get(_SSE_URL_TMPL.format(iso_date=iso_date), _SSE_HEADERS, timeout)
        payload = json.loads(raw.decode("utf-8", "ignore"))
        return parse_sse_payload(payload, compact_date, iso_date)
    except Exception as exc:
        logger.warning("exchange_etf_share sse_failed date=%s err=%s", compact_date, exc)
        return _empty_frame()


def fetch_szse_etf_shares(trade_date: str, timeout: float = 8.0) -> pd.DataFrame:
    norm = _normalize_dates(trade_date)
    if norm is None:
        return _empty_frame()
    compact_date, iso_date = norm
    try:
        meta_raw = _http_get(_SZSE_META_URL, _SZSE_HEADERS, timeout)
        meta_payload = json.loads(meta_raw.decode("utf-8", "ignore"))
        meta_date = parse_szse_meta_date(meta_payload)
        if meta_date != iso_date:
            logger.info(
                "exchange_etf_share szse_date_mismatch requested=%s actual=%s",
                iso_date,
                meta_date,
            )
            return _empty_frame()
        xlsx_raw = _http_get(_SZSE_XLSX_URL, _SZSE_HEADERS, timeout)
        return parse_szse_1945_xlsx(xlsx_raw, compact_date)
    except Exception as exc:
        logger.warning("exchange_etf_share szse_failed date=%s err=%s", compact_date, exc)
        return _empty_frame()


def fetch_exchange_etf_shares(trade_date: str, timeout: float = 8.0) -> pd.DataFrame:
    """沪深双所官网直连替补：两所必须同时日期匹配且各 ≥ 200 只、合计 ≥ 500 只，否则 fail-closed 返回空。"""
    sse = fetch_sse_etf_shares(trade_date, timeout=timeout)
    if len(sse) < MIN_EXCHANGE_ROWS:
        return _empty_frame()
    szse = fetch_szse_etf_shares(trade_date, timeout=timeout)
    if len(szse) < MIN_EXCHANGE_ROWS:
        return _empty_frame()
    combined = pd.concat([sse, szse], ignore_index=True)
    if len(combined) < MIN_COMBINED_ROWS:
        return _empty_frame()
    logger.info(
        "exchange_etf_share fallback_ready date=%s sse=%d szse=%d total=%d",
        trade_date,
        len(sse),
        len(szse),
        len(combined),
    )
    return combined
