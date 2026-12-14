"""个股复盘增强数据：X_44 主图指标、当日分时、同板块当日排名。

指标计算直接复用 signal_screener.compute_indicator()，保证选股跟踪与
个股复盘看到的是同一份信号（同一算法、同一数据），不二次实现。
分时来自东方财富 trends2 免费接口（仅保留最近约 5 个交易日），
同板块排名来自 Tushare 全市场日线 + 资金流合并。
"""
from __future__ import annotations

import logging
import math
import threading
import time

import numpy as np
import pandas as pd

import tushare_client as tc
from pyutil import to_float

logger = logging.getLogger(__name__)

# 指标预热需要的额外K线根数：phigh 用 120 日高点 + 滚动窗口余量
_WARMUP_BARS = 150
# 倍量阈值：当日量 ≥ 2 × 前5日均量
VOL_MULTIPLE_THRESHOLD = 2.0


def _overheat_threshold_pct(symbol: str) -> float:
    """2026-12-09 实证拍板（掐尖吸收精准波段风控主图-v3 过热轨，全市场 T+5 超额 -0.99%, t=-2.72）：
    按品种涨跌幅分档：北交 22%、双创(30/68) 18%、主板及其他 12%。"""
    code = str(symbol).strip().split(".")[0]
    if code.startswith(("4", "8", "92")):
        return 22.0
    if code.startswith(("30", "68")):
        return 18.0
    return 12.0


def _limit_up_threshold_pct(symbol: str) -> float:
    code = str(symbol).strip().split(".")[0]
    if code.startswith(("4", "8", "92")):
        return 29.85
    if code.startswith(("30", "68")):
        return 19.85
    return 9.85


def _classify_vol_kind(
    vol_multiple: float | None,
    open_p: float | None,
    high_p: float | None,
    low_p: float | None,
    close_p: float | None,
) -> str:
    """区分倍量真阳 vs 放量阴/长上影分歧（吸收倍量柱副图-v2）：
    真阳 = 收盘≥开盘 且 (一字板 或 上影线 ≤ 实体+下影全幅的45%)。"""
    if vol_multiple is None or vol_multiple < VOL_MULTIPLE_THRESHOLD:
        return "normal"
    if open_p is None or high_p is None or low_p is None or close_p is None:
        return "yang_surge"
    span = high_p - low_p
    is_true_yang = close_p >= open_p and (span <= 0 or (high_p - close_p) <= span * 0.45)
    return "yang_surge" if is_true_yang else "diverge_surge"


# ---------------- X_44 主图指标 ----------------

# 2026-09-02 自 signal_screener 迁入（X_44 选股系统移除，本函数为复盘主图唯一定义处；算法逐字未动）
def compute_indicator(df: pd.DataFrame) -> pd.DataFrame:
    """返回附列：X3(趋势线) / buy(X_44) / sell(X_45) / supp(支撑10日低) / pres(短压5日高) / phigh(前高120)。"""
    df = df.sort_values("date").reset_index(drop=True)
    C, O, H, L = (df[c].astype(float) for c in ("close", "open", "high", "low"))
    # X_3 = (MA3+MA7+MA13+MA27)/4，数据不足退回 EMA5
    X3 = (C.rolling(3).mean() + C.rolling(7).mean() + C.rolling(13).mean() + C.rolling(27).mean()) / 4
    X3 = X3.where(C.rolling(27).mean().notna(), C.ewm(span=5, adjust=False).mean())
    X4 = (H + L + 2 * O + 6 * C) / 10
    rC, rH, rL = C.shift(1), H.shift(1), L.shift(1)
    # X_5 弱K / X_6 强K
    x5 = ((C < O)
          | ((C < rH) & (C > O))
          | ((C >= O) & ((H - C) >= (C - O)) & ((C / rC) < 1.02))
          | ((C == O) & ((H - C) >= (C - L)) & ((C / rC) < 1.05))).fillna(False)
    x6 = (((C > O) & ((C / rC) > 0.94))
          | ((C > rL) & (C < O))
          | ((C <= O) & ((C - L) >= (O - C)) & ((C / rC) > 0.98))
          | ((C == O) & ((C - L) >= (H - C)) & ((C / rC) > 0.95))).fillna(False)
    # 10 层级联 ±2% 滞回（防抖，K线质量确认的趋势穿越）
    P = X4.copy()
    for _ in range(10):
        cu = ((P > X3) & (P.shift(1) <= X3.shift(1)) & x5).fillna(False)
        cd = ((X3 > P) & (X3.shift(1) <= P.shift(1)) & x6).fillna(False)
        P = pd.Series(np.where(cu, X3 * 0.98, np.where(cd, X3 * 1.02, P)), index=df.index)
    buy = ((P > X3) & (P.shift(1) <= X3.shift(1))).fillna(False)
    sell = ((X3 > P) & (X3.shift(1) <= P.shift(1))).fillna(False)
    out = df.copy()
    out["X3"] = X3
    out["buy"] = buy
    out["sell"] = sell
    out["supp"] = L.rolling(10).min().shift(1)      # 支撑 = REF(LLV(L,10),1)
    out["pres"] = H.rolling(5).max().shift(1)       # 短压 = REF(HHV(H,5),1)
    out["phigh"] = H.rolling(120).max()             # 前高 = HHV(H,120)
    return out


def get_stock_indicators(symbol: str, days: int = 160, date_iso: str | None = None) -> dict:
    """返回与日K窗口（tail(days)）逐日对齐的波段风控主图指标数组。

    K线内部多取 _WARMUP_BARS 根做预热，保证可见窗口内 phigh/X3 从第一根就有效。
    2026-12-09 进化审升级：
    - 掐尖吸收《精准波段风控主图-v3》过热防追高轨（overheat / dev_pct / is_overheat）；
    - 吸收《倍量柱副图-v2》区分倍量真阳（yang_surge）与放量阴/长上影分歧（diverge_surge）；
    - 修复 vol_ma5==0 时产生 inf 导致 JSON 序列化 500 的隐患（math.isfinite 守卫）。
    """
    symbol = str(symbol).strip()
    overheat_pct = _overheat_threshold_pct(symbol)
    limit_pct = _limit_up_threshold_pct(symbol)
    fetch_days = min(500, days + _WARMUP_BARS)
    records = tc.get_kline(symbol, fetch_days, date_iso)
    if not records:
        return {
            "symbol": symbol,
            "trade_date": "",
            "count": 0,
            "overheat_threshold_pct": overheat_pct,
            "latest_dev_pct": None,
            "latest_is_overheat": False,
            "limit_up_20d": 0,
            "limit_up_60d": 0,
            "items": [],
        }

    df = pd.DataFrame(records)
    out = compute_indicator(df)
    vol = pd.to_numeric(out.get("vol"), errors="coerce")
    vol_ma5 = vol.rolling(5).mean().shift(1)
    out["vol_ma5"] = vol_ma5
    # 防 vol_ma5==0 产生 inf（停牌/零量复牌日 JSON 序列化 500 隐患）
    out["vol_multiple"] = np.where(vol_ma5 > 0, vol / vol_ma5, np.nan)
    close_s = out["close"].astype(float)
    x3_s = out["X3"].astype(float)
    out["overheat"] = np.where(x3_s > 0, x3_s * (1.0 + overheat_pct / 100.0), np.nan)
    out["dev_pct"] = np.where(x3_s > 0, (close_s / x3_s - 1.0) * 100.0, np.nan)
    prev_close_s = close_s.shift(1)
    pct_s = np.where(prev_close_s > 0, (close_s / prev_close_s - 1.0) * 100.0, np.nan)
    is_limit_up_s = pd.Series(pct_s >= limit_pct, index=out.index).fillna(False)
    limit_up_20d = int(is_limit_up_s.tail(20).sum())
    limit_up_60d = int(is_limit_up_s.tail(60).sum())
    out = out.tail(days)

    def _num(value, digits: int = 3) -> float | None:
        try:
            if value is None or pd.isna(value):
                return None
            fval = float(value)
            if not math.isfinite(fval):
                return None
            return round(fval, digits)
        except (TypeError, ValueError):
            return None

    items = []
    for _, row in out.iterrows():
        vm = _num(row.get("vol_multiple"))
        dev = _num(row.get("dev_pct"), 2)
        items.append({
            "date": str(row["date"]),
            "x3": _num(row.get("X3")),
            "overheat": _num(row.get("overheat")),
            "dev_pct": dev,
            "is_overheat": bool(dev is not None and dev > overheat_pct),
            "supp": _num(row.get("supp")),
            "pres": _num(row.get("pres")),
            "phigh": _num(row.get("phigh")),
            "buy": bool(row.get("buy")) if row.get("buy") is not None else False,
            "sell": bool(row.get("sell")) if row.get("sell") is not None else False,
            "vol_ma5": _num(row.get("vol_ma5")),
            "vol_multiple": vm,
            "vol_kind": _classify_vol_kind(
                vm,
                _num(row.get("open")),
                _num(row.get("high")),
                _num(row.get("low")),
                _num(row.get("close")),
            ),
        })
    latest_item = items[-1] if items else None
    return {
        "symbol": symbol,
        "trade_date": latest_item["date"] if latest_item else "",
        "count": len(items),
        "overheat_threshold_pct": overheat_pct,
        "latest_dev_pct": latest_item["dev_pct"] if latest_item else None,
        "latest_is_overheat": bool(latest_item["is_overheat"]) if latest_item else False,
        "limit_up_20d": limit_up_20d,
        "limit_up_60d": limit_up_60d,
        "items": items,
    }


# ---------------- 当日分时（东方财富 trends2 主源 + 腾讯 minute 备源）----------------

_TRENDS_HOSTS = (
    "https://push2his.eastmoney.com",
    "https://push2.eastmoney.com",
    "https://push2delay.eastmoney.com",
)
_TRENDS_CACHE_TTL_SECONDS = 60.0
_trends_cache: dict[str, tuple[float, dict]] = {}
_trends_lock = threading.Lock()
# 2026-09-30 实测：东财 push2 三主机对该进程 TLS 指纹全天掐连；2026-12-14 L2 审查收口：
# 腾讯分时统一走 emhttp.get_tx_minute_json（ifzq → proxy.finance.qq → web.ifzq 多域+WAF熔断），
# 不再在业务模块硬编码单域 web.ifzq。
# tushare stk_mins 历史分时备源缓存：正结果永久（数据不可变），空结果负缓存
# 2 小时——接口限频 1次/小时，重复请求不能反复烧额度
_stk_mins_cache: dict[tuple[str, str], tuple[float | None, list]] = {}
_stk_mins_lock = threading.Lock()
_STK_MINS_NEG_TTL = 2 * 3600.0


def _trends_secid(symbol: str) -> str:
    """东财 secid：沪市（6/5/9 开头）市场为 1，其余（深市/北交所）为 0。"""
    code = str(symbol).strip().split(".")[0]
    market = "1" if code.startswith(("6", "5", "9")) else "0"
    return f"{market}.{code}"


def _fetch_trends(symbol: str) -> dict:
    """拉取最近约 5 个交易日的 1 分钟分时，带短缓存。"""
    key = f"trends:{_trends_secid(symbol)}"
    with _trends_lock:
        cached = _trends_cache.get(key)
        if cached and time.monotonic() - cached[0] < _TRENDS_CACHE_TTL_SECONDS:
            return cached[1]

    import emhttp

    def _has_trends(payload: dict) -> None:
        data = payload.get("data")
        if not (isinstance(data, dict) and data.get("trends")):
            raise ValueError("empty trends")

    payload = emhttp.get_json_first_ok(
        [f"{host}/api/qt/stock/trends2/get" for host in _TRENDS_HOSTS],
        params={
            "secid": _trends_secid(symbol),
            "fields1": "f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13",
            "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
            "iscr": "0",
            "ndays": "5",
        },
        timeout=8,
        validate=_has_trends,
    )
    data = payload.get("data")
    result = {"data": data}
    with _trends_lock:
        _trends_cache[key] = (time.monotonic(), result)
    return result


def _stock_to_tx_symbol(symbol: str) -> str:
    """个股 symbol → 腾讯符号（sh600519 / sz002040）；北交所无腾讯分时。"""
    code = str(symbol).strip().split(".")[0]
    prefix = "sh" if code.startswith(("6", "5", "9")) else "sz"
    return f"{prefix}{code}"


def _parse_tx_minute_rows(rows: list) -> list[dict]:
    """腾讯 minute 行 "HHMM 价格 累计量(手) 累计额(元)" → 前端 minutes 结构。

    2026-11-20 修复：量额是当日累计值（600519 实测 0930=235 手、0931=1346 手 =
    235 + 东财 0931 的 1111 手），旧逻辑当逐分钟再累加，东财断供走本备源时
    分时量柱放大、均价线被早盘权重带偏。现差分还原逐分钟量额；均价线 =
    累计成交额 / 累计成交量（手×100 股），与东财 trends2 的 f58 均价口径一致。
    2026-12-10 修复：腾讯 minute 累计量主板/创业板为「手」、科创板 688 为「股」（688811 实测
    0931 收 15.18、累计 62700 股 / 950129 元；生产库 644/644 行实证），写死 ×100 把股当手使
    科创板均价缩水 100 倍。现先收集全部 09:30~15:00 行，按物理量纲整体判定一次单位
    （minute_archive.tx_vol_is_shares，不按代码前缀硬编码）：「股」口径 vol /100 归一为手、
    cum_shares = 累计量（不再 ×100），avg 与真实价格一致。
    """
    from minute_archive import tx_vol_is_shares  # 延迟导入：模块级引入会拉起 db/config

    ticks: list[tuple[str, float, float, float]] = []
    for line in rows:
        parts = str(line).split()
        if len(parts) < 4:
            continue
        hhmm = f"{int(parts[0]):04d}"
        try:
            price = float(parts[1])
            vol = float(parts[2])
            amount = float(parts[3])
        except ValueError:
            continue
        if not ("09:30" <= f"{hhmm[:2]}:{hhmm[2:]}" <= "15:00"):
            continue
        ticks.append((hhmm, price, vol, amount))
    unit_shares = 1.0 if tx_vol_is_shares((p, v, a) for _, p, v, a in ticks) else 100.0
    minutes: list[dict] = []
    cum_amount = 0.0
    cum_vol = 0.0
    for hhmm, price, vol, amount in ticks:
        # 原始量 × 每单位股数 ÷ 100 = 手（主板原生即手原值不变，科创板原生股 /100 归一）
        minute_vol = max(vol - cum_vol, 0.0) * unit_shares / 100.0
        minute_amount = max(amount - cum_amount, 0.0)
        cum_amount = max(amount, cum_amount)
        cum_vol = max(vol, cum_vol)
        cum_shares = cum_vol * unit_shares
        minutes.append({
            "time": f"{hhmm[:2]}:{hhmm[2:]}",
            "price": price,
            "avg": round(cum_amount / cum_shares, 3) if cum_shares > 0 else price,
            "vol": minute_vol,  # 统一手对齐东财 f56：主板原生即手，科创板原生股 /100（差分后为当分钟量）
            "amount": minute_amount,
        })
    return minutes


def _fetch_tx_minute(symbol: str) -> tuple[str, list, float | None]:
    """腾讯 minute 拉当日分时；返回 (ISO日期, minutes, 昨收)，失败抛异常。

    qt 数组标准位：qt[3]=现价、qt[4]=昨收、qt[5]=今开。
    """
    import emhttp

    tx_symbol = _stock_to_tx_symbol(symbol)
    payload = emhttp.get_tx_minute_json(tx_symbol, timeout=8)
    node = ((payload or {}).get("data") or {}).get(tx_symbol) or {}
    raw = ((node.get("data") or {}).get("data")) or []
    minutes = _parse_tx_minute_rows(raw)
    date_compact = str(((node.get("data") or {}).get("date")) or "")
    if not minutes or len(date_compact) != 8:
        raise ValueError("empty tx minute data")
    qt = ((node.get("qt") or {}).get(tx_symbol)) or []
    try:
        prev_close = float(qt[4]) if len(qt) > 4 and float(qt[4]) > 0 else None
    except (ValueError, TypeError):
        prev_close = None
    return f"{date_compact[:4]}-{date_compact[4:6]}-{date_compact[6:]}", minutes, prev_close


def _parse_stk_mins_df(df) -> list[dict]:
    """tushare stk_mins DataFrame（倒序、含午休零量分钟）→ minutes 结构。

    vol 原生单位是股（实证 600519@09:30: 29,094,956元÷1252.15=23,236=vol 严格
    相等），输出换算成手对齐东财 f56 口径；均价线=累计额÷累计股数自算。
    """
    if df is None or len(df) == 0:
        return []
    rows = sorted(
        ((str(r.trade_time), float(r.close), float(r.vol), float(r.amount))
         for r in df.itertuples(index=False)
         if str(getattr(r, "trade_time", "")).strip()),
        key=lambda x: x[0],
    )
    minutes: list[dict] = []
    cum_amount = 0.0
    cum_shares = 0.0
    for trade_time, price, vol_shares, amount in rows:
        if vol_shares <= 0:
            continue  # 午休/停牌零量分钟
        cum_amount += amount
        cum_shares += vol_shares
        minutes.append({
            "time": trade_time[11:16],
            "price": price,
            "avg": round(cum_amount / cum_shares, 3) if cum_shares > 0 else price,
            "vol": round(vol_shares / 100.0, 2),  # 股 → 手
            "amount": amount,
        })
    return minutes


def _fetch_stk_mins_backup(symbol: str, date_iso: str) -> list[dict]:
    """历史日分时 tushare 备源（东财 5 日窗口外）。空数据返回空列表。

    接口限频 1次/小时：历史日数据不可变，正结果进程内永久缓存；空结果负缓存
    2 小时（当日复盘中重复请求同一天是常态，不能反复烧额度）。
    """
    cache_key = (str(symbol), str(date_iso))
    with _stk_mins_lock:
        cached = _stk_mins_cache.get(cache_key)
        if cached is not None:
            cached_at, cached_minutes = cached
            # 正结果(None 时刻=永久) 或 负缓存未过期
            if cached_at is None or time.monotonic() - cached_at < _STK_MINS_NEG_TTL:
                return cached_minutes
    ts_code = tc.to_ts_code(symbol)
    df = tc.pro.stk_mins(
        ts_code=ts_code,
        start_date=f"{date_iso} 09:00:00",
        end_date=f"{date_iso} 15:30:00",
        freq="1min",
    )
    minutes = _parse_stk_mins_df(df)
    with _stk_mins_lock:
        _stk_mins_cache[cache_key] = (None, minutes) if minutes else (time.monotonic(), [])
    return minutes


def get_stock_intraday(symbol: str, date_iso: str | None = None) -> dict:
    """个股某交易日 1 分钟分时（价格 + 均价 + 分时量）。

    数据源优先级：东财 trends2（约 5 日窗口）→ 东财挂时当日走腾讯 minute →
    历史日（窗口内缺失或东财挂）走 tushare stk_mins 备源。
    """
    symbol = str(symbol).strip()
    trade_date_iso = date_iso or tc._format_date(tc.resolve_trade_date(None))
    result = {
        "symbol": symbol,
        "trade_date": trade_date_iso,
        "available": False,
        "reason": "",
        "prev_close": None,
        "minutes": [],
    }
    try:
        payload = _fetch_trends(symbol)
    except Exception as exc:
        logger.warning("intraday_fetch_failed symbol=%s err=%s", symbol, exc)
        # 东财全挂：当日分时走腾讯备源。腾讯只有当日数据，历史日不冒充。
        try:
            tx_date, tx_minutes, tx_prev_close = _fetch_tx_minute(symbol)
        except Exception as tx_exc:
            logger.warning("intraday_tx_backup_failed symbol=%s err=%s", symbol, tx_exc)
            # 东财+腾讯全挂：历史日再试 tushare stk_mins（有权限实测 241 根真实数据）
            try:
                ts_minutes = _fetch_stk_mins_backup(symbol, trade_date_iso)
            except Exception as ts_exc:
                logger.warning("intraday_stk_mins_backup_failed symbol=%s err=%s", symbol, ts_exc)
                result["reason"] = "分时数据源暂不可用"
                return result
            if ts_minutes:
                result.update({
                    "available": True,
                    "reason": "",
                    "prev_close": None,
                    "minutes": ts_minutes,
                    "backup_source": "tushare_stk_mins",
                })
            else:
                result["reason"] = "该日分时已不可回溯（东财/腾讯源均故障且 tushare 分钟线无该日数据）"
            return result
        if tx_date != trade_date_iso:
            # 腾讯只有当日：请求历史日时不冒充，转 tushare stk_mins 历史备源
            try:
                ts_minutes = _fetch_stk_mins_backup(symbol, trade_date_iso)
            except Exception as ts_exc:
                logger.warning("intraday_stk_mins_backup_failed symbol=%s err=%s", symbol, ts_exc)
                ts_minutes = []
            if ts_minutes:
                result.update({
                    "available": True,
                    "reason": "",
                    "prev_close": None,
                    "minutes": ts_minutes,
                    "backup_source": "tushare_stk_mins",
                })
                return result
            result["reason"] = f"该日分时已不可回溯（东财源故障且腾讯备源仅支持当日，当前可查：{tx_date}）"
            return result
        result.update({
            "available": True,
            "reason": "",
            "prev_close": tx_prev_close,
            "minutes": tx_minutes,
            "backup_source": "tencent",
        })
        return result

    data = payload["data"]
    by_date: dict[str, list[str]] = {}
    for line in data.get("trends") or []:
        parts = str(line).split(",")
        if len(parts) < 8:
            continue
        day = parts[0][:10]
        by_date.setdefault(day, []).append(line)

    if trade_date_iso not in by_date:
        # 窗口外历史日：tushare stk_mins 备源补齐（东财只留约 5 个交易日）
        try:
            ts_minutes = _fetch_stk_mins_backup(symbol, trade_date_iso)
        except Exception as ts_exc:
            logger.warning("intraday_stk_mins_backup_failed symbol=%s err=%s", symbol, ts_exc)
            ts_minutes = []
        if ts_minutes:
            result.update({
                "available": True,
                "reason": "",
                "prev_close": None,
                "minutes": ts_minutes,
                "backup_source": "tushare_stk_mins",
            })
            return result
        result["reason"] = (
            f"该日分时已不可回溯（东财仅保留最近约5个交易日，可查：{'、'.join(sorted(by_date)[-3:])}）"
            if by_date else "该日无分时数据"
        )
        return result

    minutes = []
    for line in by_date[trade_date_iso]:
        parts = line.split(",")
        try:
            minutes.append({
                "time": parts[0][11:16],
                "price": float(parts[2]),
                "avg": float(parts[7]),
                "vol": float(parts[5]),      # 手
                "amount": float(parts[6]),   # 元
            })
        except (ValueError, IndexError):
            continue

    # 东财 trends2 的 preClose 恒为「窗口最新日」的前收——复盘历史日期时直接用
    # 它会把别的日子当昨收（参考线与红绿判定全错）。历史日优先取窗口内前一
    # 交易日的收盘（末分钟价），窗口不含前一日时回退日线 pre_close
    window_days = sorted(by_date)
    prev_close = data.get("preClose")
    if trade_date_iso != window_days[-1]:
        day_idx = window_days.index(trade_date_iso)
        prev_close = None
        if day_idx > 0:
            prev_lines = by_date[window_days[day_idx - 1]]
            try:
                prev_close = float(str(prev_lines[-1]).split(",")[2])
            except (ValueError, IndexError):
                prev_close = None
        if prev_close is None:
            try:
                prev_close = tc.get_quote(symbol, trade_date_iso).get("pre_close")
            except Exception:
                prev_close = None
    result.update({
        "available": True,
        "reason": "",
        "prev_close": float(prev_close) if prev_close else None,
        "minutes": minutes,
    })
    return result


# ---------------- 同板块当日排名 ----------------

_RANK_CACHE_TTL_SECONDS = 600.0
_rank_cache: dict[str, tuple[float, dict]] = {}
_rank_lock = threading.Lock()
_basic_lock = threading.Lock()
_basic_cache: tuple[float, pd.DataFrame] | None = None


def _stock_basic_frame() -> pd.DataFrame:
    """ts_code/name/industry，24 小时缓存。"""
    global _basic_cache
    with _basic_lock:
        if _basic_cache and time.monotonic() - _basic_cache[0] < 86400:
            return _basic_cache[1]
    if tc._should_use_tushare("stock_basic"):
        df = tc.pro.stock_basic(fields="ts_code,name,industry")
    else:
        df = tc._get_stock_list()[["ts_code", "name", "industry"]].copy()
    if df is not None and len(df):
        with _basic_lock:
            _basic_cache = (time.monotonic(), df)
        return df
    with _basic_lock:
        return (_basic_cache or (0, pd.DataFrame(columns=["ts_code", "name", "industry"])))[1]


def get_sector_rank(symbol: str, date_iso: str | None = None) -> dict:
    """同行业当日排名：涨幅 / 成交额 / 主力净额三个维度 + 前五名单。"""
    symbol = str(symbol).strip()
    ts_code = tc.to_ts_code(symbol)
    profile = tc.get_asset_profile(symbol)
    industry = (profile.get("industry") or "").strip()
    cal = tc.resolve_calendar_trade_date(date_iso)
    trade_date_iso = tc._format_date(cal)

    unavailable = lambda reason: {  # noqa: E731 与 strength 面板降级口径一致
        "symbol": symbol, "industry": industry, "trade_date": trade_date_iso,
        "available": False, "reason": reason, "total": 0,
        "pct_rank": None, "amount_rank": None, "mf_rank": None,
        "top": [], "target": None,
    }
    if not industry:
        return unavailable("该标的无行业分类，排名不可用")

    cache_key = f"sector-rank:ALL:{cal}"
    full_frame: pd.DataFrame | None = None
    with _rank_lock:
        cached = _rank_cache.get(cache_key)
        if cached and time.monotonic() - cached[0] < _RANK_CACHE_TTL_SECONDS:
            full_frame = cached[1]
    if full_frame is None:
        try:
            if tc._should_use_tushare("daily"):
                daily = tc.pro.daily(trade_date=cal, fields="ts_code,pct_chg,amount")
            else:
                daily = tc._get_stock_daily_frame(cal)
        except Exception as exc:
            logger.warning("sector_rank_daily_failed cal=%s err=%s", cal, exc)
            return unavailable("行业日线数据暂不可用")
        if daily is None or len(daily) == 0:
            return unavailable("该交易日无行业日线数据")
        basic = _stock_basic_frame()
        full_frame = daily.merge(basic, on="ts_code", how="left")
        try:
            if tc._should_use_tushare("moneyflow"):
                mf = tc.pro.moneyflow(trade_date=cal, fields="ts_code,net_mf_amount")
                if mf is not None and len(mf):
                    full_frame = full_frame.merge(mf, on="ts_code", how="left")
                else:
                    full_frame["net_mf_amount"] = None
            else:
                full_frame["net_mf_amount"] = None
        except Exception:
            full_frame["net_mf_amount"] = None
        with _rank_lock:
            _rank_cache[cache_key] = (time.monotonic(), full_frame)

    # 与概念改判池同一套北交所剔除：北交所个股涨跌/流动性与沪深结构差异大，
    # 混在行业池里会让 rank/total 在两种池下口径不可比
    full_frame = full_frame[~full_frame["ts_code"].str.startswith(("43.", "83.", "87.", "88.", "92."))]
    frame = full_frame[full_frame["industry"].astype(str).str.strip() == industry].copy()

    members = frame[frame["ts_code"] == ts_code]
    if len(members) == 0:
        return unavailable("当日无该个股行情，排名不可用")

    def _f(value) -> float | None:
        return to_float(value)

    row = members.iloc[0]

    # 概念改判：壳行业票（食品壳跟算力）换概念成分池排名——跟真实对手比，
    # 而不是在壳行业里拿虚高名次；概念源不可用时自然回退行业池
    pool_label = industry
    shell_industry = ""
    pool_kind = "industry"
    try:
        import concept_overlay
        import decision_engine

        family_pcts, family_members = decision_engine._family_tables(trade_date_iso)
        if family_pcts:
            _family, concept = concept_overlay.effective_family(
                symbol, industry, _f(row.get("pct_chg")),
                family_pcts, trade_date_iso, family_members=family_members,
            )
            if concept:
                board_code = concept_overlay.get_concept_board_code(concept, trade_date_iso)
                codes = concept_overlay.get_board_constituents(board_code, trade_date_iso) if board_code else []
                if len(codes) >= 8:
                    ts_pool = {
                        f"{c}.SH" if c.startswith(("5", "6", "9")) else f"{c}.SZ"
                        for c in codes if not c.startswith(("4", "8"))
                    }
                    concept_frame = full_frame[full_frame["ts_code"].isin(ts_pool)].copy()
                    if ts_code in set(concept_frame["ts_code"]):
                        frame = concept_frame
                        pool_label = concept
                        shell_industry = industry
                        pool_kind = "concept"
    except Exception:
        logger.exception("sector_rank_concept_pool_failed symbol=%s", symbol)

    row = members.iloc[0] if pool_kind == "industry" else frame[frame["ts_code"] == ts_code].iloc[0]
    by_pct = frame.sort_values("pct_chg", ascending=False, na_position="last").reset_index(drop=True)
    by_amount = frame.sort_values("amount", ascending=False, na_position="last").reset_index(drop=True)
    by_mf = frame.sort_values("net_mf_amount", ascending=False, na_position="last").reset_index(drop=True)
    pct_rank = int(by_pct.index[by_pct["ts_code"] == ts_code][0]) + 1
    amount_rank = int(by_amount.index[by_amount["ts_code"] == ts_code][0]) + 1
    mf_rank = int(by_mf.index[by_mf["ts_code"] == ts_code][0]) + 1

    def _entry(r) -> dict:
        return {
            "symbol": str(r["ts_code"]).split(".")[0],
            "name": str(r.get("name") or ""),
            "pct_chg": _f(r.get("pct_chg")),
            "amount_yi": round(_f(r.get("amount")) / 100000, 2) if _f(r.get("amount")) is not None else None,
            "net_mf_yi": round(_f(r.get("net_mf_amount")) / 10000, 2) if _f(r.get("net_mf_amount")) is not None else None,
        }

    return {
        "symbol": symbol,
        "industry": pool_label,
        "board_display": pool_label,
        "shell_industry": shell_industry,
        "pool_kind": pool_kind,
        "trade_date": trade_date_iso,
        "available": True,
        "reason": "",
        "total": int(len(frame)),
        "pct_rank": pct_rank,
        "amount_rank": amount_rank,
        "mf_rank": mf_rank,
        "top": [_entry(r) for _, r in by_pct.head(5).iterrows()],
        "target": _entry(row),
    }
