"""个股强度面板：板块强弱 + 主力资金 + 近3/5/7日 + 相对强弱。

为「个股复盘」工作区提供一只股票的强度档案。纯读取层，复用 tushare_client /
market_sources 已带缓存的数据源，不落库、不写文件。所有子块独立降级——任何一源
失败只置空对应块并写入 notes，不影响其余展示。
"""
from __future__ import annotations

import logging
import re
import unicodedata
from typing import Any

import pandas as pd

import tushare_client as tc
from pyutil import to_float

logger = logging.getLogger(__name__)

# 东财板块名常带罗马数字后缀（如「银行Ⅱ」「白酒Ⅱ」），匹配前剥离。
_ROMAN_SUFFIX = re.compile(r"[ⅡⅢⅣⅤⅠIIIIIIVV]+$")
_INDEX_BENCHMARK = "000001.SH"  # 上证综指，作为「大盘」相对强弱基准


# ----------------- 小工具 -----------------

def _clean_name(name: Any) -> str:
    """规范化板块/行业名：NFKC + 去空白 + 剥罗马后缀 + 转大写，用于跨表模糊匹配。"""
    value = unicodedata.normalize("NFKC", str(name or "")).strip()
    value = re.sub(r"\s+", "", value)
    value = _ROMAN_SUFFIX.sub("", value)
    return value.upper()


def _percentile(values: list[float], value: float | None) -> float | None:
    """value 在 values 中的百分位（0-100）；样本不足返回 None。"""
    if value is None or len(values) <= 1:
        return None
    lower = sum(1 for v in values if v < value)
    equal = sum(1 for v in values if v == value)
    index = lower + max(equal - 1, 0) / 2
    return round(index / (len(values) - 1) * 100, 1)


def _f(value: Any) -> float | None:
    """安全的 float 转换，None/NaN → None。"""
    return to_float(value)


def _period_return(closes: list[float], n: int) -> float | None:
    """最近 n 个交易日的简单区间收益率%（close vs n 日前）。"""
    if len(closes) < n + 1:
        return None
    base = closes[-1 - n]
    if not base:
        return None
    return round((closes[-1] - base) / base * 100, 2)


def _mean(values: list[float | None]) -> float | None:
    real = [v for v in values if v is not None]
    if not real:
        return None
    return round(sum(real) / len(real), 4)


# ----------------- 个股价格块 -----------------

def _stock_block(kline: list[dict], index_closes: list[float]) -> dict:
    """从日K算价格/均线/量能 + 相对大盘。kline 元素含 date/open/close/high/low/vol/amount(千元)。"""
    closes = [_f(k.get("close")) for k in kline]
    closes = [c for c in closes if c is not None]
    amounts = [_f(k.get("amount")) for k in kline]  # 千元
    block: dict[str, Any] = {
        "close": closes[-1] if closes else None,
        "pct_chg_today": None, "pct_chg_3d": None, "pct_chg_5d": None, "pct_chg_7d": None,
        "amount_yi_today": None, "amount_vs_20d_pct": None,
        "ma5": None, "ma10": None, "ma20": None,
        "above_ma5": None, "above_ma10": None, "above_ma20": None,
        "vs_market_today": None, "vs_market_5d": None,
    }
    if len(closes) < 2:
        return block
    last = closes[-1]
    block["pct_chg_today"] = round((last - closes[-2]) / closes[-2] * 100, 2) if closes[-2] else None
    block["pct_chg_3d"] = _period_return(closes, 3)
    block["pct_chg_5d"] = _period_return(closes, 5)
    block["pct_chg_7d"] = _period_return(closes, 7)

    ma5 = _mean(closes[-5:])
    ma10 = _mean(closes[-10:])
    ma20 = _mean(closes[-20:])
    block.update({
        "ma5": ma5, "ma10": ma10, "ma20": ma20,
        "above_ma5": (last >= ma5) if ma5 is not None else None,
        "above_ma10": (last >= ma10) if ma10 is not None else None,
        "above_ma20": (last >= ma20) if ma20 is not None else None,
    })

    today_amount = amounts[-1] if amounts else None
    if today_amount is not None:
        block["amount_yi_today"] = round(today_amount / 1e5, 2)  # 千元 → 亿
        window = [a for a in amounts[-21:-1] if a is not None]  # 前20日（不含今天）
        if window and sum(window) > 0:
            avg20 = sum(window) / len(window)
            block["amount_vs_20d_pct"] = round((today_amount / avg20 - 1) * 100, 1)

    # 相对大盘（上证综指）
    idx_today = _period_return(index_closes, 1) if len(index_closes) >= 2 else None
    idx_5d = _period_return(index_closes, 5)
    if block["pct_chg_today"] is not None and idx_today is not None:
        block["vs_market_today"] = round(block["pct_chg_today"] - idx_today, 2)
    if block["pct_chg_5d"] is not None and idx_5d is not None:
        block["vs_market_5d"] = round(block["pct_chg_5d"] - idx_5d, 2)
    return block


# ----------------- 主力资金块 -----------------

def _large_net(record: dict) -> float:
    """主力净额 = 大单 + 特大单 净额（万元）。与同花顺/东方财富“主力净流入”同口径。"""
    return (
        (_f(record.get("buy_lg_amount")) or 0) - (_f(record.get("sell_lg_amount")) or 0)
        + (_f(record.get("buy_elg_amount")) or 0) - (_f(record.get("sell_elg_amount")) or 0)
    )


def _elg_net(record: dict) -> float:
    """特大单净额（万元），用于刻画主力内部结构（特大单占比）。"""
    return (_f(record.get("buy_elg_amount")) or 0) - (_f(record.get("sell_elg_amount")) or 0)


def _retail_net(record: dict) -> float:
    """小单净额（万元），作为散户代理。"""
    return (_f(record.get("buy_sm_amount")) or 0) - (_f(record.get("sell_sm_amount")) or 0)


_MONEYFLOW_STATE_LABEL = {
    "sustained_inflow": "持续流入",
    "active_reflow": "近期回流",
    "persistent_outflow": "持续流出",
    "mixed": "多空分歧",
    "insufficient": "数据不足",
}


def _moneyflow_block(records: list[dict], asset_type: str) -> dict:
    empty: dict[str, Any] = {
        "today_net_yi": None, "net_3d_yi": None, "net_5d_yi": None, "net_7d_yi": None,
        "inflow_days_3d": None, "inflow_days_5d": None, "inflow_days_7d": None,
        "large_net_yi_today": None, "large_net_3d_yi": None, "retail_net_yi_today": None,
        "active_net_yi_today": None,
        "structure": None, "state": "insufficient", "state_label": _MONEYFLOW_STATE_LABEL["insufficient"],
        "daily": [],
    }
    if asset_type == "etf" or not records:
        if asset_type == "etf":
            empty["state_label"] = "ETF 无逐单资金流"
        return empty

    # 主力净额序列（大单 + 特大单），万元，旧→新。注意：Tushare 的 net_mf_amount 是
    # “主动性净额”（主动买-主动卖），属另一维度，方向与“主力”常相反，不能当作主力净流入。
    main_nets = [_large_net(r) for r in records]
    today = main_nets[-1]

    def sum_yi(window: list[float]) -> float:
        return round(sum(window) / 10000, 2)

    def inflow_days(window: list[float]) -> int:
        return sum(1 for v in window if v > 0)

    net3, net5, net7 = sum_yi(main_nets[-3:]), sum_yi(main_nets[-5:]), sum_yi(main_nets[-7:])
    elg_today = _elg_net(records[-1])        # 特大单今日（主力内部结构）
    elg3 = sum(_elg_net(r) for r in records[-3:])
    retail_today = _retail_net(records[-1])  # 小单今日（散户代理）
    active_today = _f(records[-1].get("net_mf_amount")) or 0  # 主动性净额今日（辅助）

    if net5 > 0 and inflow_days(main_nets[-5:]) >= 3:
        state = "sustained_inflow"
    elif net5 < 0 and inflow_days(main_nets[-5:]) <= 1:
        state = "persistent_outflow"
    elif today > 0:
        state = "active_reflow"
    else:
        state = "mixed"

    if today > 0 and retail_today < 0:
        structure = "主力进散户出"
    elif today < 0 and retail_today > 0:
        structure = "主力出散户进"
    elif today > 0 and retail_today >= 0:
        structure = "主力散户共进"
    elif today < 0 and retail_today <= 0:
        structure = "主力散户共出"
    else:
        structure = "多空均衡"

    daily = [
        {
            "date": r.get("date", ""),
            "net_yi": round(_large_net(r) / 10000, 2),       # 主力（大单+特大单）
            "large_net_yi": round(_elg_net(r) / 10000, 2),   # 特大单（主力内部结构）
        }
        for r in records[-7:]
    ]

    return {
        "today_net_yi": round(today / 10000, 2),
        "net_3d_yi": net3, "net_5d_yi": net5, "net_7d_yi": net7,
        "inflow_days_3d": inflow_days(main_nets[-3:]),
        "inflow_days_5d": inflow_days(main_nets[-5:]),
        "inflow_days_7d": inflow_days(main_nets[-7:]),
        "large_net_yi_today": round(elg_today / 10000, 2),
        "large_net_3d_yi": round(elg3 / 10000, 2),
        "retail_net_yi_today": round(retail_today / 10000, 2),
        "active_net_yi_today": round(active_today / 10000, 2),
        "structure": structure,
        "state": state,
        "state_label": _MONEYFLOW_STATE_LABEL[state],
        "daily": daily,
    }


# ----------------- 板块块 -----------------

def _match_sector_item(industry: str, sector: str, items: list[dict]) -> dict | None:
    """把个股行业/规范板块匹配到东财快照里的一个 DirectSectorFundItem。

    两套规范表不一致（锂电池 vs 电池），故采用打分：规范板块互含 > 行业等于板块名 >
    行业互含 > 规范板块互含板块名。阈值 ≥3 才命中，避免误配。
    """
    ind = _clean_name(industry)
    sec = _clean_name(sector)
    best_item, best_score = None, 0
    for item in items:
        it_sec = _clean_name(item.get("sector"))
        it_board = _clean_name(item.get("board_name"))
        score = 0
        if sec and it_sec and (sec == it_sec or sec in it_sec or it_sec in sec):
            score = 5
        elif ind and it_board and ind == it_board:
            score = 4
        elif ind and it_board and (ind in it_board or it_board in ind):
            score = 3
        elif sec and it_board and (sec in it_board or it_board in sec):
            score = 2
        if score > best_score:
            best_item, best_score = item, score
    return best_item if best_score >= 3 else None


def _industry_price_stats(trade_date_yyyymmdd: str, industry: str) -> dict | None:
    """用全市场日线按 Tushare 原始行业聚合，算目标行业的今日涨跌幅/上涨家数比/全市场分位。

    任意历史日期可用（Tushare 日线，已缓存）。返回 None 表示无法计算（如行业为空或数据缺失）。
    """
    if not industry:
        return None
    try:
        frame = tc._get_stock_daily_frame(trade_date_yyyymmdd)
        stocks = tc._get_stock_list()
        if frame is None or frame.empty or stocks is None or stocks.empty:
            return None
        merged = frame[["ts_code", "pct_chg"]].merge(
            stocks[["ts_code", "industry"]], on="ts_code", how="left"
        )
        merged["pct_chg"] = pd.to_numeric(merged["pct_chg"], errors="coerce")
        merged = merged.dropna(subset=["pct_chg", "industry"])
        merged = merged[merged["industry"].astype(str).str.strip() != ""]
        if merged.empty:
            return None
        grouped = merged.groupby("industry")["pct_chg"]
        ind_mean = grouped.mean()
        ind_up_ratio = grouped.apply(lambda s: float((s > 0).mean()) * 100)
        target = industry
        if target not in ind_mean.index:
            # 模糊：目标行业名互含
            matches = [name for name in ind_mean.index if target in str(name) or str(name) in target]
            if not matches:
                return None
            target = matches[0]
        pct = round(float(ind_mean.loc[target]), 2)
        up = round(float(ind_up_ratio.loc[target]), 1)
        count = int(grouped.size().loc[target])
        all_mean = round(float(merged["pct_chg"].mean()), 2)
        percentile = _percentile(ind_mean.tolist(), pct)
        return {
            "pct_chg_today": pct,
            "up_ratio": up,
            "stocks_count": count,
            "all_a_mean_pct": all_mean,
            "rank_percentile": percentile,
            "rank_total": int(ind_mean.shape[0]),
        }
    except Exception:
        logger.exception("行业价格统计失败 trade_date=%s industry=%s", trade_date_yyyymmdd, industry)
        return None


def _sector_block(
    profile: dict,
    requested_cal: str,
    latest_cal: str,
    index_pct_today: float | None,
    intraday_gap: bool = False,
) -> tuple[dict | None, list[str]]:
    """板块块：行业价格统计（任意日期）+ 东财快照富信息（仅最新日）。返回 (block, notes)。"""
    industry = profile.get("industry") or ""
    sector_canonical = profile.get("sector") or ""
    notes: list[str] = []
    price_stats = _industry_price_stats(requested_cal, industry)

    rich: dict | None = None
    if requested_cal == latest_cal:
        try:
            snapshot = tc.market_sources.get_eastmoney_sector_fund_snapshot(
                tc._format_date(requested_cal),
                tc._format_date(latest_cal),
            )
            items = snapshot.get("items") or [] if snapshot else []
            matched = _match_sector_item(industry, sector_canonical, items)
            if matched:
                rich = matched
            elif items:
                notes.append("所属行业未在主线雷达覆盖的板块中，仅展示行业价格强度。")
        except Exception:
            logger.exception("板块资金快照失败")
            notes.append("板块资金明细暂不可用，仅展示行业价格强度。")
    else:
        if intraday_gap:
            notes.append("盘中实时板块资金是今日口径，与该最新档案日不匹配；收盘后重新打开即自动补齐。")
        else:
            notes.append("板块资金明细（净额/生命周期）仅最新交易日可用，历史日期仅展示行业价格强度。")

    if not price_stats and not rich:
        return None, notes

    block: dict[str, Any] = {
        "matched": rich is not None,
        "industry": industry,
        "sector": (rich or {}).get("sector") or sector_canonical or industry,
        "board_name": (rich or {}).get("board_name") or industry,
        "board_kind": (rich or {}).get("board_kind"),
        "pct_chg_today": None, "up_ratio": None, "amount_yi": None, "turnover_pct": None,
        "today_net_yi": None, "five_day_net_yi": None, "ten_day_net_yi": None,
        "state": None, "state_label": None, "lifecycle": None, "lifecycle_label": None,
        "score": None, "conclusion": None,
        "rank_percentile": None, "rank_total": None, "stocks_count": None,
        "vs_market_today": None,
    }

    if price_stats:
        block.update({
            "pct_chg_today": price_stats["pct_chg_today"],
            "up_ratio": price_stats["up_ratio"],
            "stocks_count": price_stats["stocks_count"],
            "rank_percentile": price_stats["rank_percentile"],
            "rank_total": price_stats["rank_total"],
        })
        if index_pct_today is not None and price_stats["pct_chg_today"] is not None:
            block["vs_market_today"] = round(price_stats["pct_chg_today"] - index_pct_today, 2)

    if rich:
        block.update({
            "board_kind": rich.get("board_kind"),
            "amount_yi": _f(rich.get("amount_yi")),
            "turnover_pct": _f(rich.get("turnover_pct")),
            "today_net_yi": _f(rich.get("today_net_yi")),
            "five_day_net_yi": _f(rich.get("five_day_net_yi")),
            "ten_day_net_yi": _f(rich.get("ten_day_net_yi")),
            "state": rich.get("state"),
            "state_label": rich.get("state_label"),
            "lifecycle": rich.get("lifecycle"),
            "lifecycle_label": rich.get("lifecycle_label"),
            "score": _f(rich.get("score")),
            "conclusion": rich.get("conclusion"),
        })
        # 东财的 pct_chg/up_ratio 更即时（盘中），优先覆盖
        em_pct = _f(rich.get("pct_chg"))
        em_up = _f(rich.get("up_ratio"))
        if em_pct is not None:
            block["pct_chg_today"] = em_pct
            if index_pct_today is not None:
                block["vs_market_today"] = round(em_pct - index_pct_today, 2)
        if em_up is not None:
            block["up_ratio"] = em_up

    return block, notes


# ----------------- 相对强弱 + 综合判词 -----------------

def _relative_block(
    stock: dict, sector: dict | None, sector_canonical: str,
) -> dict:
    rel: dict[str, Any] = {
        "stock_vs_sector_today": None,
        "sector_canonical": sector_canonical or None,
    }
    stock_today = stock.get("pct_chg_today")
    if sector and stock_today is not None and sector.get("pct_chg_today") is not None:
        rel["stock_vs_sector_today"] = round(stock_today - sector["pct_chg_today"], 2)
    return rel


def _verdict(stock: dict, mf: dict, sector: dict | None) -> dict:
    tags: list[str] = []
    risks: list[str] = []

    # 板块
    if sector:
        sp = sector.get("pct_chg_today")
        up = sector.get("up_ratio")
        lc = sector.get("lifecycle")
        st = sector.get("state") or ""
        if sp is not None and up is not None and sp >= 1.5 and up >= 55:
            tags.append("板块强势")
        elif sp is not None and sp <= -1.5:
            risks.append("板块走弱")
        if lc in ("retreat", "divergence"):
            risks.append(f"板块{sector.get('lifecycle_label') or '退潮'}")
        if sector.get("matched") and any(k in st for k in ("outflow", "retreat", "distribution")):
            risks.append("板块资金撤退")
        rp = sector.get("rank_percentile")
        if rp is not None and rp >= 80:
            tags.append("板块涨幅居前")

    # 主力资金
    if mf.get("state") != "insufficient":
        t = mf.get("today_net_yi")
        n3 = mf.get("net_3d_yi")
        i5 = mf.get("inflow_days_5d")
        if t is not None:
            (tags if t > 0 else risks).append("主力今日净流" + ("入" if t > 0 else "出"))
        if n3 is not None:
            (tags if n3 > 0 else risks).append("主力3日净流" + ("入" if n3 > 0 else "出"))
        if i5 is not None and i5 >= 4:
            tags.append("主力持续流入")
        struct = mf.get("structure")
        if struct == "主力进散户出":
            tags.append("主力吸筹")
        elif struct == "主力出散户进":
            risks.append("主力出货散户接盘")

    # 量能 + 均线
    amt = stock.get("amount_vs_20d_pct")
    if amt is not None:
        if amt >= 30:
            tags.append("放量")
        elif amt <= -30:
            risks.append("缩量")
    if stock.get("above_ma20"):
        tags.append("站上MA20")
    else:
        risks.append("跌破MA20")
    if stock.get("above_ma10"):
        tags.append("站上MA10")
    vm5 = stock.get("vs_market_5d")
    if vm5 is not None:
        if vm5 > 0:
            tags.append("5日跑赢大盘")
        elif vm5 < -3:
            risks.append("5日弱于大盘")

    headline_parts = tags[:2] + ([f"⚠ {risks[0]}"] if risks else [])
    headline = " · ".join(headline_parts) if headline_parts else "数据不足，仅供参考"
    return {"headline": headline, "tags": tags, "risk_tags": risks}


# ----------------- 主入口 -----------------

def get_stock_strength(symbol: str, date_iso: str | None = None) -> dict:
    """组装个股强度档案。任一数据源失败只降级对应块，整体始终返回。"""
    symbol = str(symbol).strip()
    requested_cal = tc.resolve_calendar_trade_date(date_iso)  # YYYYMMDD
    latest_cal = tc.resolve_calendar_trade_date(None)
    # 「是否最新档案」按已发布日线口径：盘中最新已发布=上一交易日，它就是能拿到的
    # 最新档案（此前按日历口径判会把盘中整段误标成"历史复盘"）。
    # 板块资金明细的可用性仍按日历口径（EM 快照只服务最新会话，口径不能错配）
    try:
        published_latest_cal = tc.resolve_trade_date(None)
    except Exception:
        published_latest_cal = latest_cal
    as_of_latest = requested_cal == published_latest_cal
    intraday_gap = requested_cal != latest_cal and as_of_latest
    trade_date_iso = tc._format_date(requested_cal)
    notes: list[str] = []

    profile = tc.get_asset_profile(symbol)
    asset_type = profile.get("asset_type") or "stock"

    kline: list[dict] = []
    moneyflow_records: list[dict] = []
    index_closes: list[float] = []
    try:
        kline = tc.get_kline(symbol, 60, trade_date_iso)
    except Exception:
        logger.exception("强度面板取K线失败 %s", symbol)
        notes.append("日K数据暂不可用。")
    try:
        moneyflow_records = tc.get_moneyflow(symbol, 20, trade_date_iso)
    except Exception:
        logger.exception("强度面板取资金流失败 %s", symbol)
    try:
        idx = tc.get_index_daily(_INDEX_BENCHMARK, 30, trade_date_iso)
        index_closes = [c for c in (_f(d.get("close")) for d in idx) if c is not None]
    except Exception:
        logger.exception("强度面板取大盘指数失败")

    index_pct_today = _period_return(index_closes, 1) if len(index_closes) >= 2 else None

    stock = _stock_block(kline, index_closes)
    mf = _moneyflow_block(moneyflow_records, asset_type)
    sector, sector_notes = _sector_block(profile, requested_cal, latest_cal, index_pct_today, intraday_gap=intraday_gap)
    notes.extend(sector_notes)
    relative = _relative_block(stock, sector, profile.get("sector") or "")
    verdict = _verdict(stock, mf, sector)
    family = _family_block(
        sector, profile, trade_date_iso,
        stock_pct=stock.get("pct_chg_today"),
    )
    concepts = (
        _concept_block(symbol, trade_date_iso) if asset_type == "stock" else []
    )

    return {
        "symbol": symbol,
        "name": profile.get("name") or "",
        "industry": profile.get("industry") or "",
        "asset_type": asset_type,
        "trade_date": trade_date_iso,
        "as_of_latest": as_of_latest,
        "stock": stock,
        "moneyflow": mf,
        "sector": sector,
        "family": family,
        "concepts": concepts,
        "relative": relative,
        "verdict": verdict,
        "notes": notes,
    }


def _family_block(
    sector: dict | None, profile: dict, trade_date_iso: str,
    stock_pct: float | None = None,
) -> dict | None:
    """个股×家族联动：所属主题家族的判词引擎口径（state/成员数/共振资金）。

    个股只属于一个板块，但仓位决策的计数单位是家族——个股强而家族撤退时，
    这一行把「逆家族走强」的事实摆出来。行业壳解释不了走势时按 F10 精确概念
    改挂实际跟随的家族（壳行业保留在 shell_family，前端标注）。
    判词未落库（盘中）或板块对不上家族规则时返回 None，前端隐藏该行不硬凑。
    """
    try:
        import concept_overlay
        import decision_engine

        verdict_map = decision_engine.get_family_verdict_map(trade_date_iso)
        if not verdict_map:
            return None
        industry = str(profile.get("industry") or "")
        from sector_family import family_of as _family_of_industry

        family, concept = concept_overlay.effective_family(
            str(profile.get("symbol") or ""), industry, stock_pct,
            {f: v.get("pct_chg") for f, v in verdict_map.items()},
            trade_date_iso,
            family_members={
                f: v.get("members") or [] for f, v in verdict_map.items()
            },
        )
        if concept:
            hit = verdict_map.get(family)
            if hit:
                return {
                    "family": family, **hit,
                    "matched_from": f"概念:{concept}",
                    "shell_family": _family_of_industry(industry),
                    "diverted": True,
                }
        candidates = [
            str((sector or {}).get("board_name") or ""),
            str(profile.get("sector") or ""),
            industry,
        ]
        for candidate in candidates:
            if not candidate:
                continue
            family = decision_engine._family_of(candidate)
            hit = verdict_map.get(family)
            if hit:
                return {"family": family, **hit, "matched_from": candidate}
        return None
    except Exception:
        logger.exception("强度面板取家族判词失败")
        return None


def _concept_block(symbol: str, trade_date_iso: str) -> list[dict]:
    """F10 精确概念清单（带家族判词状态），强度面板「概念板块」行数据。"""
    try:
        import concept_overlay
        import decision_engine
        from sector_family import family_of

        concepts = concept_overlay.get_stock_concepts(symbol, trade_date_iso)
        verdict_map = decision_engine.get_family_verdict_map(trade_date_iso)
        block = []
        for name in concepts[:6]:
            family = family_of(name)
            verdict = verdict_map.get(family) or {}
            block.append({
                "name": name,
                "family": family,
                "state": verdict.get("state"),
                "state_label": verdict.get("state_label"),
            })
        return block
    except Exception:
        logger.exception("强度面板取概念清单失败 symbol=%s", symbol)
        return []
