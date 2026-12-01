"""免费公开行情数据源适配层（东方财富 / 腾讯财经 / 同花顺游客 SDK）。

当用户未配置 TUSHARE_TOKEN（或 Tushare 临时不可用）时，为搜索、交易日历、
个股/ETF 行情、前复权日K线、指数日线、个股资金流及当日市场总览提供免 Token
公开源实现。仅使用既有直连公开端点，不引入额外付费或第三方爬虫库。
"""
from __future__ import annotations

import copy
import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests

import emhttp

logger = logging.getLogger("free_market_sources")

_CN_TZ = ZoneInfo("Asia/Shanghai")
_EASTMONEY_HOSTS = (
    "https://push2delay.eastmoney.com",
    "https://1.push2.eastmoney.com",
    "https://12.push2.eastmoney.com",
    "https://15.push2.eastmoney.com",
    "https://push2.eastmoney.com",
)
_EASTMONEY_HIS_HOSTS = (
    "https://push2his.eastmoney.com",
    "https://push2delay.eastmoney.com",
)
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Referer": "https://quote.eastmoney.com/",
    "Connection": "close",
}

_SEED_PATH = Path(__file__).resolve().parent / "data" / "etf_index_seed.json"
_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, tuple[float, object]] = {}
_COOLDOWN_LOCK = threading.Lock()
_EM_CLIST_COOLDOWN_UNTIL = 0.0
_EM_HIS_COOLDOWN_UNTIL = 0.0
_TX_KLINE_COOLDOWN_UNTIL = 0.0


def _cache_get(key: str):
    with _CACHE_LOCK:
        entry = _CACHE.get(key)
        if not entry:
            return None
        expires_at, value = entry
        if time.monotonic() > expires_at:
            _CACHE.pop(key, None)
            return None
        if isinstance(value, pd.DataFrame):
            return value.copy()
        return copy.deepcopy(value)


def _cache_set(key: str, value: object, ttl: float) -> None:
    stored = value.copy() if isinstance(value, pd.DataFrame) else copy.deepcopy(value)
    with _CACHE_LOCK:
        _CACHE[key] = (time.monotonic() + ttl, stored)


def _new_session() -> requests.Session:
    session = requests.Session()
    # 国内行情直连，忽略系统代理环境变量，避免本机代理抖动拖死公开源
    session.trust_env = False
    return session


def _get_json(url: str, *, params: dict | None = None, timeout: float = 8.0) -> dict:
    with _new_session() as session:
        resp = session.get(url, params=params, headers=_HEADERS, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
    if not isinstance(payload, dict):
        raise ValueError(f"non-dict payload from {url}")
    return payload


def _get_text(url: str, *, timeout: float = 8.0, encoding: str | None = None) -> str:
    with _new_session() as session:
        resp = session.get(url, headers=_HEADERS, timeout=timeout)
        resp.raise_for_status()
        if encoding:
            resp.encoding = encoding
        return resp.text


def _safe_float(val) -> float | None:
    if val is None:
        return None
    if isinstance(val, str):
        s = val.strip()
        if not s or s in {"-", "--", "None", "nan", "NaN"}:
            return None
        val = s
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if num != num:  # NaN
        return None
    return num


def _to_ts_code(symbol: str) -> str:
    s = str(symbol).strip().upper()
    if "." in s:
        return s
    if s.startswith(("4", "8", "92")):
        return f"{s}.BJ"
    return f"{s}.SH" if s.startswith(("5", "6", "9")) else f"{s}.SZ"


def _to_tx_symbol(symbol: str) -> str:
    s = str(symbol).strip()
    if "." in s:
        code, _, suffix = s.partition(".")
        return f"{suffix.lower()}{code}"
    if s.startswith(("4", "8", "92")):
        return f"bj{s}"
    return f"sh{s}" if s.startswith(("5", "6", "9")) else f"sz{s}"


def _to_em_secid(symbol: str) -> str:
    s = str(symbol).strip()
    if "." in s:
        code, _, suffix = s.partition(".")
        return f"{1 if suffix.upper() == 'SH' else 0}.{code}"
    return f"{1 if s.startswith(('5', '6', '9')) else 0}.{s}"


def _parse_smartbox_hint(raw_text: str) -> list[dict]:
    """解析腾讯 smartbox 返回的 v_hint="..." 候选条目。"""
    match = re.search(r'v_hint="([^"]*)"', raw_text or "")
    if not match or not match.group(1):
        return []
    out: list[dict] = []
    for item in match.group(1).split("^"):
        parts = item.split("~")
        if len(parts) < 5:
            continue
        market, code, name, _pinyin, kind = parts[:5]
        market = market.strip().lower()
        code = code.strip()
        if market not in {"sh", "sz", "bj"} or not code.isdigit():
            continue
        kind_upper = kind.strip().upper()
        if kind_upper not in {"GP-A", "GP-B", "ETF", "LOF"} and "GP-A" not in kind_upper:
            if "ETF" not in kind_upper:
                continue
        is_etf = "ETF" in kind_upper or code.startswith(("51", "56", "58", "159"))
        out.append(
            {
                "ts_code": f"{code}.{market.upper()}",
                "symbol": code,
                "name": name.encode("utf-8").decode("unicode_escape")
                if "\\u" in name
                else name,
                "area": "",
                "industry": "ETF" if is_etf else "",
                "asset_type": "etf" if is_etf else "stock",
            }
        )
    return out


def free_search_stocks(keyword: str, limit: int = 20) -> list[dict]:
    """免 Token 搜索 A 股与场内 ETF（腾讯 smartbox 为主，缓存列表兜底）。"""
    kw = (keyword or "").strip()
    if not kw:
        return []
    cache_key = f"search:{kw}:{limit}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached
    results: list[dict] = []
    try:
        from urllib.parse import quote as urlquote

        text = _get_text(
            f"https://smartbox.gtimg.cn/s3/?v=2&q={urlquote(kw)}&t=all",
            timeout=6.0,
        )
        results = _parse_smartbox_hint(text)[:limit]
    except Exception:
        logger.warning("free_search_smartbox_failed kw=%s", kw, exc_info=True)
    if results:
        _cache_set(cache_key, results, ttl=300.0)
    return results


def _fetch_eastmoney_clist(fs: str, fields: str) -> list[dict]:
    """尝试东财 clist/get 全量分页拉取，主机轮询 failover；全挂时短冷却避免反复阻塞。"""
    global _EM_CLIST_COOLDOWN_UNTIL
    with _COOLDOWN_LOCK:
        if time.monotonic() < _EM_CLIST_COOLDOWN_UNTIL:
            return []
    rows: list[dict] = []
    for host in _EASTMONEY_HOSTS:
        try:
            page = 1
            page_size = 100
            total = 0
            collected: list[dict] = []
            while page <= 100:
                payload = _get_json(
                    f"{host}/api/qt/clist/get",
                    params={
                        "pn": str(page),
                        "pz": str(page_size),
                        "po": "1",
                        "np": "1",
                        "fltt": "2",
                        "invt": "2",
                        "fid": "f12",
                        "fs": fs,
                        "fields": fields,
                    },
                    timeout=5.0,
                )
                data = payload.get("data") or {}
                diff = data.get("diff") or []
                if not diff:
                    break
                collected.extend(diff)
                total = int(data.get("total") or 0)
                if total > 0 and len(collected) >= total:
                    break
                page += 1
            if collected and (total <= 0 or len(collected) >= total):
                rows = collected
                break
        except Exception:
            continue
    if not rows:
        with _COOLDOWN_LOCK:
            _EM_CLIST_COOLDOWN_UNTIL = time.monotonic() + 60.0
    return rows


def _fetch_thsdk_a_share_frame() -> pd.DataFrame | None:
    """使用同花顺游客 SDK 一次性获取全市场 A 股简称、行业、最新价、涨跌幅、成交额。"""
    try:
        import thsdk  # noqa: WPS433 - 可选运行时依赖

        client = thsdk.THS()
        conn = client.connect()
        if not getattr(conn, "success", False):
            return None
        resp = client.wencai_nlp("A股今日涨跌幅，成交额，所属同花顺行业")
        data = getattr(resp, "data", None) or []
        if not data:
            return None
        records = []
        for item in data:
            ts_code = str(item.get("股票代码") or "").strip().upper()
            name = str(item.get("股票简称") or "").strip()
            if not ts_code or "." not in ts_code:
                continue
            sym = ts_code.split(".")[0]
            raw_ind = str(item.get("所属同花顺行业") or "").strip()
            industry = raw_ind.split("-")[1] if raw_ind.count("-") >= 1 else raw_ind
            pct_val = None
            amt_val = None
            close_val = _safe_float(item.get("最新价"))
            for k, v in item.items():
                if str(k).startswith("涨跌幅"):
                    pct_val = _safe_float(v)
                elif str(k).startswith("成交额"):
                    amt_yuan = _safe_float(v)
                    amt_val = (amt_yuan / 1000.0) if amt_yuan is not None else None
            records.append(
                {
                    "ts_code": ts_code,
                    "symbol": sym,
                    "name": name,
                    "area": "",
                    "industry": industry,
                    "list_date": "",
                    "close": close_val,
                    "pct_chg": pct_val,
                    "amount": amt_val,
                }
            )
        return pd.DataFrame(records) if records else None
    except Exception:
        logger.warning("free_thsdk_a_share_failed", exc_info=True)
        return None


def _fetch_sina_a_share_frame() -> pd.DataFrame | None:
    """使用新浪财经公开行情列表分批并发拉取全市场 A 股截面（作为东财/同花顺之后的免费兜底）。"""
    url = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData"
    headers = {
        "User-Agent": _HEADERS["User-Agent"],
        "Referer": "https://finance.sina.com.cn/",
        "Connection": "close",
    }

    def _fetch_page(page: int) -> list[dict]:
        with _new_session() as session:
            resp = session.get(
                url,
                params={
                    "page": page,
                    "num": 100,
                    "sort": "symbol",
                    "asc": 1,
                    "node": "hs_a",
                    "symbol": "",
                    "_s_r_a": "init",
                },
                headers=headers,
                timeout=8.0,
            )
            resp.raise_for_status()
            data = resp.json()
            return data if isinstance(data, list) else []

    try:
        all_items: list[dict] = []
        batch_start = 1
        while batch_start <= 75:
            pages = list(range(batch_start, min(batch_start + 6, 76)))
            with ThreadPoolExecutor(max_workers=len(pages)) as executor:
                results = list(executor.map(_fetch_page, pages))
            got_empty = False
            for items in results:
                if not items:
                    got_empty = True
                    continue
                all_items.extend(items)
                if len(items) < 100:
                    got_empty = True
            if got_empty:
                break
            batch_start += len(pages)
    except Exception:
        logger.warning("free_sina_a_share_failed", exc_info=True)
        return None

    rows = []
    seen: set[str] = set()
    for item in all_items:
        raw_sym = str(item.get("symbol") or "").strip().lower()
        code = str(item.get("code") or "").strip()
        if not code or len(raw_sym) < 3:
            continue
        suffix = raw_sym[:2].upper()
        if suffix not in {"SH", "SZ", "BJ"}:
            suffix = "BJ" if code.startswith(("4", "8", "92")) else ("SH" if code.startswith(("5", "6", "9")) else "SZ")
        ts_code = f"{code}.{suffix}"
        if ts_code in seen:
            continue
        seen.add(ts_code)
        close_v = _safe_float(item.get("trade"))
        pct_v = _safe_float(item.get("changepercent"))
        amt_yuan = _safe_float(item.get("amount"))
        rows.append(
            {
                "ts_code": ts_code,
                "symbol": code,
                "name": str(item.get("name") or "").strip(),
                "area": "",
                "industry": "",
                "list_date": "",
                "close": close_v,
                "pct_chg": pct_v,
                "amount": (amt_yuan / 1000.0) if amt_yuan is not None else 0.0,
            }
        )
    return pd.DataFrame(rows) if len(rows) >= 1000 else None


def free_get_stock_list() -> pd.DataFrame:
    """免 Token 获取全市场 A 股基础列表（含 ts_code/symbol/name/industry）。"""
    cached = _cache_get("stock-list")
    if cached is not None:
        return cached
    diff = _fetch_eastmoney_clist(
        "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048",
        "f12,f13,f14,f100",
    )
    if diff:
        rows = []
        for item in diff:
            code = str(item.get("f12") or "").strip()
            if not code:
                continue
            market = item.get("f13")
            suffix = "BJ" if code.startswith(("4", "8", "92")) else ("SH" if market == 1 else "SZ")
            rows.append(
                {
                    "ts_code": f"{code}.{suffix}",
                    "symbol": code,
                    "name": str(item.get("f14") or "").strip(),
                    "area": "",
                    "industry": str(item.get("f100") or "").strip(),
                    "list_date": "",
                }
            )
        df = pd.DataFrame(rows)
        _cache_set("stock-list", df, ttl=43200.0)
        return df

    th_df = _fetch_thsdk_a_share_frame()
    if th_df is not None and len(th_df):
        df = th_df[["ts_code", "symbol", "name", "area", "industry", "list_date"]].copy()
        _cache_set("stock-list", df, ttl=43200.0)
        return df

    sina_df = _fetch_sina_a_share_frame()
    if sina_df is not None and len(sina_df):
        df = sina_df[["ts_code", "symbol", "name", "area", "industry", "list_date"]].copy()
        _cache_set("stock-list", df, ttl=43200.0)
        return df
    return pd.DataFrame(columns=["ts_code", "symbol", "name", "area", "industry", "list_date"])


def free_get_etf_list() -> pd.DataFrame:
    """免 Token 获取场内 ETF 列表（东财 clist 为主，本地 ETF 种子文件兜底）。"""
    cached = _cache_get("etf-list")
    if cached is not None:
        return cached
    diff = _fetch_eastmoney_clist("b:MK0021,b:MK0022,b:MK0023,b:MK0024", "f12,f13,f14")
    rows = []
    if diff:
        for item in diff:
            code = str(item.get("f12") or "").strip()
            name = str(item.get("f14") or "").strip()
            if not code or "ETF" not in name.upper():
                continue
            suffix = "SH" if item.get("f13") == 1 or code.startswith("5") else "SZ"
            rows.append(
                {
                    "ts_code": f"{code}.{suffix}",
                    "symbol": code,
                    "name": name,
                    "management": "",
                    "fund_type": "股票型",
                    "status": "L",
                    "benchmark": "",
                    "area": "",
                    "industry": "ETF",
                    "asset_type": "etf",
                }
            )
    elif _SEED_PATH.exists():
        try:
            seed = json.loads(_SEED_PATH.read_text(encoding="utf-8"))
            for code, meta in (seed.get("map") or {}).items():
                code_str = str(code).strip()
                if not code_str.isdigit():
                    continue
                suffix = "SH" if code_str.startswith("5") else "SZ"
                idx_name = str(meta[1]) if isinstance(meta, list) and len(meta) > 1 else ""
                rows.append(
                    {
                        "ts_code": f"{code_str}.{suffix}",
                        "symbol": code_str,
                        "name": idx_name or f"ETF {code_str}",
                        "management": "",
                        "fund_type": "股票型",
                        "status": "L",
                        "benchmark": str(meta[0]) if isinstance(meta, list) and meta else "",
                        "area": "",
                        "industry": "ETF",
                        "asset_type": "etf",
                    }
                )
        except Exception:
            logger.warning("free_etf_seed_read_failed", exc_info=True)
    df = pd.DataFrame(
        rows,
        columns=[
            "ts_code", "symbol", "name", "management", "fund_type",
            "status", "benchmark", "area", "industry", "asset_type",
        ],
    )
    if len(df):
        _cache_set("etf-list", df, ttl=43200.0)
    return df


def free_fetch_tx_quote_raw(symbol: str) -> dict | None:
    """读取腾讯 qt.gtimg.cn 单标的全字段即时/收盘快照。"""
    tx_sym = _to_tx_symbol(symbol)
    try:
        text = _get_text(f"https://qt.gtimg.cn/q={tx_sym}", timeout=6.0, encoding="gbk")
    except Exception:
        logger.warning("free_tx_quote_failed symbol=%s", symbol, exc_info=True)
        return None
    if '="' not in text:
        return None
    body = text.split('="', 1)[1].split('"', 1)[0]
    parts = body.split("~")
    if len(parts) < 38 or not parts[1]:
        return None
    raw_ts = str(parts[30] or "")
    trade_date_iso = (
        f"{raw_ts[:4]}-{raw_ts[4:6]}-{raw_ts[6:8]}"
        if len(raw_ts) >= 8 and raw_ts[:8].isdigit()
        else ""
    )
    amount_yuan = None
    if len(parts) > 35 and "/" in parts[35]:
        segs = parts[35].split("/")
        if len(segs) >= 3:
            amount_yuan = _safe_float(segs[2])
    if amount_yuan is None:
        amt_wan = _safe_float(parts[37])
        amount_yuan = amt_wan * 10000.0 if amt_wan is not None else None
    circ_yi = _safe_float(parts[44]) if len(parts) > 44 else None
    total_yi = _safe_float(parts[45]) if len(parts) > 45 else None
    code = str(parts[2] or "").strip()
    is_etf = code.startswith(("51", "56", "58", "159")) or "ETF" in str(parts[1]).upper()
    return {
        "symbol": code or str(symbol).split(".")[0],
        "name": str(parts[1]).strip(),
        "asset_type": "etf" if is_etf else "stock",
        "trade_date": trade_date_iso,
        "open": _safe_float(parts[5]),
        "high": _safe_float(parts[33]),
        "low": _safe_float(parts[34]),
        "close": _safe_float(parts[3]),
        "pre_close": _safe_float(parts[4]),
        "change": _safe_float(parts[31]),
        "pct_chg": _safe_float(parts[32]),
        "amount_yuan": amount_yuan,
        "vol_lots": _safe_float(parts[36] or parts[6]),
        "turnover_rate": None if is_etf else _safe_float(parts[38] if len(parts) > 38 else None),
        "pe": None if is_etf else _safe_float(parts[39] if len(parts) > 39 else None),
        "pb": None if is_etf else _safe_float(parts[46] if len(parts) > 46 else None),
        "total_mv": None if (is_etf or total_yi is None) else round(total_yi * 10000.0, 2),
        "circ_mv": None if (is_etf or circ_yi is None) else round(circ_yi * 10000.0, 2),
    }


def free_get_kline(
    symbol: str,
    days: int = 120,
    end_compact: str | None = None,
    *,
    is_index: bool = False,
) -> list[dict]:
    """免 Token 获取日 K 线（股票/ETF 前复权，指数不复权）。东财 push2his 主，腾讯次。"""
    global _EM_HIS_COOLDOWN_UNTIL, _TX_KLINE_COOLDOWN_UNTIL
    end_iso = (
        f"{end_compact[:4]}-{end_compact[4:6]}-{end_compact[6:8]}"
        if end_compact and len(end_compact) == 8
        else None
    )
    lmt = max(int(days) + 10, 60)
    extra_days = 0
    if end_compact and len(end_compact) == 8:
        try:
            end_dt = datetime.strptime(end_compact, "%Y%m%d").date()
            today_dt = datetime.now(_CN_TZ).date()
            if end_dt < today_dt:
                extra_days = max(0, (today_dt - end_dt).days)
        except ValueError:
            extra_days = 0
    history_lmt = min(1000, max(lmt, 260) + extra_days) if end_compact else lmt
    records: list[dict] = []
    with _COOLDOWN_LOCK:
        em_ready = time.monotonic() >= _EM_HIS_COOLDOWN_UNTIL
    if em_ready:
        try:
            payload = emhttp.get_json_first_ok(
                [f"{host}/api/qt/stock/kline/get" for host in _EASTMONEY_HIS_HOSTS],
                params={
                    "secid": _to_em_secid(symbol),
                    "klt": "101",
                    "fqt": "0" if is_index else "1",
                    "lmt": str(lmt),
                    "end": end_compact or "20500101",
                    "fields1": "f1,f2,f3",
                    "fields2": "f51,f52,f53,f54,f55,f56,f57",
                },
                timeout=5.0,
                retries=0,
                headers={"Connection": "close"},
            )
            for line in ((payload or {}).get("data") or {}).get("klines") or []:
                parts = str(line).split(",")
                if len(parts) < 6:
                    continue
                d = parts[0].strip()
                if end_iso and d > end_iso:
                    continue
                amt_yuan = _safe_float(parts[6]) if len(parts) >= 7 else None
                records.append(
                    {
                        "date": d,
                        "open": _safe_float(parts[1]),
                        "close": _safe_float(parts[2]),
                        "high": _safe_float(parts[3]),
                        "low": _safe_float(parts[4]),
                        "vol": _safe_float(parts[5]),
                        "amount": (amt_yuan / 1000.0) if amt_yuan is not None else None,
                    }
                )
        except Exception as exc:
            with _COOLDOWN_LOCK:
                _EM_HIS_COOLDOWN_UNTIL = time.monotonic() + 60.0
            logger.warning("free_em_kline_failed symbol=%s err=%s", symbol, exc)

    with _COOLDOWN_LOCK:
        tx_ready = time.monotonic() >= _TX_KLINE_COOLDOWN_UNTIL
    if not records and tx_ready:
        tx_sym = _to_tx_symbol(symbol)
        try:
            payload = _get_json(
                "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
                f"?param={tx_sym},day,,,{history_lmt},qfq",
                timeout=8.0,
            )
            node = ((payload.get("data") or {}).get(tx_sym)) or {}
            rows = node.get("day") if is_index else (node.get("qfqday") or node.get("day"))
            for row in rows or []:
                if not isinstance(row, list) or len(row) < 6:
                    continue
                d = str(row[0]).strip()
                if end_iso and d > end_iso:
                    continue
                close_v = _safe_float(row[2])
                vol_v = _safe_float(row[5])
                records.append(
                    {
                        "date": d,
                        "open": _safe_float(row[1]),
                        "close": close_v,
                        "high": _safe_float(row[3]),
                        "low": _safe_float(row[4]),
                        "vol": vol_v,
                        # 腾讯 fqkline 不直接带成交额，按 手*100*收盘价/1000 估算千元量级
                        "amount": round(vol_v * close_v * 0.1, 2)
                        if (vol_v is not None and close_v is not None)
                        else None,
                    }
                )
        except Exception as exc:
            with _COOLDOWN_LOCK:
                _TX_KLINE_COOLDOWN_UNTIL = time.monotonic() + 60.0
            logger.warning("free_tx_kline_failed symbol=%s err=%s", symbol, exc)

    if not records:
        tx_sym = _to_tx_symbol(symbol)
        try:
            with _new_session() as session:
                resp = session.get(
                    "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketData.getKLineData",
                    params={
                        "symbol": tx_sym,
                        "scale": "240",
                        "ma": "no",
                        "datalen": str(history_lmt),
                    },
                    headers={
                        "User-Agent": _HEADERS["User-Agent"],
                        "Referer": "https://finance.sina.com.cn/",
                        "Connection": "close",
                    },
                    timeout=8.0,
                )
                resp.raise_for_status()
                sina_rows = resp.json()
            if isinstance(sina_rows, list):
                for row in sina_rows:
                    if not isinstance(row, dict):
                        continue
                    d = str(row.get("day") or "").strip()
                    if not d or (end_iso and d > end_iso):
                        continue
                    close_v = _safe_float(row.get("close"))
                    vol_shares = _safe_float(row.get("volume"))
                    vol_lots = round(vol_shares / 100.0, 2) if vol_shares is not None else None
                    records.append(
                        {
                            "date": d,
                            "open": _safe_float(row.get("open")),
                            "close": close_v,
                            "high": _safe_float(row.get("high")),
                            "low": _safe_float(row.get("low")),
                            "vol": vol_lots,
                            "amount": round(vol_lots * close_v * 0.1, 2)
                            if (vol_lots is not None and close_v is not None)
                            else None,
                        }
                    )
        except Exception as exc:
            logger.warning("free_sina_kline_failed symbol=%s err=%s", symbol, exc)

    records.sort(key=lambda item: item["date"])
    return records[-days:] if days > 0 else records


def free_get_quote(symbol: str, td_compact: str) -> dict | None:
    """免 Token 获取个股/ETF 单日行情（最新日走腾讯全字段行情，历史日走免费 K 线）。"""
    tx_quote = free_fetch_tx_quote_raw(symbol)
    target_iso = f"{td_compact[:4]}-{td_compact[4:6]}-{td_compact[6:8]}"
    if tx_quote and tx_quote.get("trade_date") == target_iso:
        return tx_quote

    bars = free_get_kline(symbol, days=260, end_compact=td_compact, is_index=False)
    matched = [b for b in bars if b.get("date") == target_iso]
    if not matched:
        return None
    bar = matched[-1]
    idx = bars.index(bar)
    pre_close = bars[idx - 1].get("close") if idx > 0 else None
    close_v = bar.get("close")
    change_v = round(close_v - pre_close, 4) if (close_v is not None and pre_close) else None
    pct_v = (
        round((close_v - pre_close) / pre_close * 100.0, 2)
        if (close_v is not None and pre_close)
        else None
    )
    amt_k = bar.get("amount")
    return {
        "symbol": str(symbol).split(".")[0],
        "name": (tx_quote or {}).get("name") or "",
        "asset_type": (tx_quote or {}).get("asset_type")
        or ("etf" if str(symbol).startswith(("51", "56", "58", "159")) else "stock"),
        "trade_date": target_iso,
        "open": bar.get("open"),
        "high": bar.get("high"),
        "low": bar.get("low"),
        "close": close_v,
        "pre_close": pre_close,
        "change": change_v,
        "pct_chg": pct_v,
        "amount_yuan": (amt_k * 1000.0) if amt_k is not None else None,
        "vol_lots": bar.get("vol"),
        "turnover_rate": None,
        "pe": None,
        "pb": None,
        "total_mv": None,
        "circ_mv": None,
    }


def free_get_trade_dates(target_compact: str, limit: int = 260) -> list[str]:
    """用上证指数免费日 K 线推导 <= target_compact 的开市交易日（YYYYMMDD 升序）。"""
    cache_key = f"trade-dates:{target_compact}:{limit}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached
    bars = free_get_kline("000001.SH", days=limit, end_compact=target_compact, is_index=True)
    dates = [b["date"].replace("-", "") for b in bars if b.get("date")]
    if dates:
        _cache_set(cache_key, dates, ttl=600.0)
    return dates


def free_get_weekday_dates_after(after_compact: str, count: int) -> list[str]:
    """未来排程日期无 Tushare 日历时，按周一至周五推算未来交易日（ISO 升序）。"""
    cur = datetime.strptime(after_compact, "%Y%m%d")
    out: list[str] = []
    while len(out) < count:
        cur += timedelta(days=1)
        if cur.weekday() < 5:
            out.append(cur.strftime("%Y-%m-%d"))
    return out


def free_get_moneyflow(symbol: str, days: int, end_compact: str) -> list[dict] | None:
    """尝试通过东财公开 fflow 接口拉取个股近期资金流（万元）；不可达时返回 None。"""
    end_iso = f"{end_compact[:4]}-{end_compact[4:6]}-{end_compact[6:8]}"
    try:
        payload = emhttp.get_json_first_ok(
            [f"{host}/api/qt/stock/fflow/daykline/get" for host in _EASTMONEY_HIS_HOSTS],
            params={
                "lmt": str(max(days + 5, 30)),
                "klt": "101",
                "secid": _to_em_secid(symbol),
                "fields1": "f1,f2,f3,f7",
                "fields2": "f51,f52,f53,f54,f55,f56,f57",
            },
            timeout=6.0,
            retries=0,
            headers={"Connection": "close"},
        )
        klines = ((payload or {}).get("data") or {}).get("klines") or []
    except Exception:
        return None
    if not klines:
        return None
    records: list[dict] = []
    for raw in klines:
        parts = str(raw).split(",")
        if len(parts) < 6:
            continue
        d = parts[0].strip()
        if d > end_iso:
            continue
        # 东财 fflow 单位为元：f52=主力净流入, f53=小单净流入, f54=中单, f55=大单, f56=超大单
        main_w = (_safe_float(parts[1]) or 0.0) / 10000.0
        sm_w = (_safe_float(parts[2]) or 0.0) / 10000.0
        md_w = (_safe_float(parts[3]) or 0.0) / 10000.0
        lg_w = (_safe_float(parts[4]) or 0.0) / 10000.0
        elg_w = (_safe_float(parts[5]) or 0.0) / 10000.0
        records.append(
            {
                "date": d,
                "net_mf_amount": round(main_w, 2),
                "buy_sm_amount": round(max(sm_w, 0.0), 2),
                "sell_sm_amount": round(max(-sm_w, 0.0), 2),
                "buy_md_amount": round(max(md_w, 0.0), 2),
                "sell_md_amount": round(max(-md_w, 0.0), 2),
                "buy_lg_amount": round(max(lg_w, 0.0), 2),
                "sell_lg_amount": round(max(-lg_w, 0.0), 2),
                "buy_elg_amount": round(max(elg_w, 0.0), 2),
                "sell_elg_amount": round(max(-elg_w, 0.0), 2),
            }
        )
    records.sort(key=lambda item: item["date"])
    return records[-days:] if records else None


def free_get_stock_daily_frame(td_compact: str) -> pd.DataFrame | None:
    """获取最新交易日的全市场 A 股截面（ts_code, trade_date, close, pct_chg, amount[千元]）。

    免费公开接口仅支持最新一个交易日的全市场横向快照；历史日期返回 None。
    """
    latest_dates = free_get_trade_dates(datetime.now(_CN_TZ).strftime("%Y%m%d"), limit=5)
    if not latest_dates or td_compact != latest_dates[-1]:
        return None

    cached = _cache_get(f"daily-frame:{td_compact}")
    if cached is not None:
        return cached

    diff = _fetch_eastmoney_clist(
        "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048",
        "f12,f13,f2,f3,f6",
    )
    if diff:
        rows = []
        for item in diff:
            code = str(item.get("f12") or "").strip()
            close_v = _safe_float(item.get("f2"))
            pct_v = _safe_float(item.get("f3"))
            amt_yuan = _safe_float(item.get("f6"))
            if not code or close_v is None:
                continue
            market = item.get("f13")
            suffix = "BJ" if code.startswith(("4", "8", "92")) else ("SH" if market == 1 else "SZ")
            rows.append(
                {
                    "ts_code": f"{code}.{suffix}",
                    "trade_date": td_compact,
                    "close": close_v,
                    "pct_chg": pct_v,
                    "amount": (amt_yuan / 1000.0) if amt_yuan is not None else 0.0,
                }
            )
        if rows:
            df = pd.DataFrame(rows)
            _cache_set(f"daily-frame:{td_compact}", df, ttl=600.0)
            return df

    th_df = _fetch_thsdk_a_share_frame()
    if th_df is not None and len(th_df):
        df = th_df[["ts_code", "close", "pct_chg", "amount"]].copy()
        df["trade_date"] = td_compact
        df = df[["ts_code", "trade_date", "close", "pct_chg", "amount"]]
        _cache_set(f"daily-frame:{td_compact}", df, ttl=600.0)
        return df

    sina_df = _fetch_sina_a_share_frame()
    if sina_df is not None and len(sina_df):
        df = sina_df[["ts_code", "close", "pct_chg", "amount"]].copy()
        df["trade_date"] = td_compact
        df = df[["ts_code", "trade_date", "close", "pct_chg", "amount"]]
        _cache_set(f"daily-frame:{td_compact}", df, ttl=600.0)
        return df
    return None
