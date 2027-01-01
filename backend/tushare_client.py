"""Tushare 数据层：搜索、当日行情、K线、资金流。带内存缓存，避免重复消耗积分。"""
# PEP 604 注解（float | None）惰性化：线上 venv 3.12 原生支持，但系统
# python3.9 跑测试会在函数定义时求值报 TypeError（2026-10-17 修，78 处注解
# 一行根治，3.12 零行为变化）
from __future__ import annotations

import bisect
import logging
import os
import threading
import time
import math
import json
import sqlite3

import db
from db import get_conn as db_get_conn
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import pandas as pd
import tushare as ts

from cache_utils import SingleFlight, post_close_ttl
import emhttp
import free_market_sources
import style_rotation
from style_rotation import (
    DEFENSE_FLOW_SECTORS as _DEFENSE_FLOW_SECTORS,
    TECHNOLOGY_FLOW_SECTORS as _TECHNOLOGY_FLOW_SECTORS,
    _STYLE_SCORE_WEIGHTS,
    _compound_return,
)

_ROTATION_FLOW_SECTORS = _TECHNOLOGY_FLOW_SECTORS + _DEFENSE_FLOW_SECTORS

from config import TUSHARE_TOKEN, CACHE_TTL, DB_PATH
import market_sources

TUSHARE_TOKEN_GUIDE = (
    "未检测到 TUSHARE_TOKEN：免费公开接口暂不支持该高级/历史数据，"
    "请自行注册 Tushare（按需充值积分）后填入 backend/.env 的 TUSHARE_TOKEN"
)


class TushareTokenRequiredError(RuntimeError):
    """未配置 TUSHARE_TOKEN 且免费公开源无法覆盖该数据时抛出。"""


def has_tushare_token() -> bool:
    """检查当前是否已配置非空 TUSHARE_TOKEN（支持运行期环境变量覆写）。"""
    env_tok = os.getenv("TUSHARE_TOKEN")
    if env_tok is not None:
        return bool(env_tok.strip())
    return bool((TUSHARE_TOKEN or "").strip())


def _current_tushare_token() -> str:
    env_tok = os.getenv("TUSHARE_TOKEN")
    if env_tok is not None:
        return env_tok.strip()
    return (TUSHARE_TOKEN or "").strip()


class _LazyProClient:
    """延迟初始化的 Tushare Pro 代理：无 Token 时不阻塞导入与免费接口运行，
    同时兼容测试对 tc.pro.<api> 的 patch.object / monkeypatch。"""

    def __init__(self) -> None:
        self._client = None
        self._client_token: str | None = None
        self._init_lock = threading.Lock()

    def _get_client(self):
        token = _current_tushare_token()
        if not token:
            raise TushareTokenRequiredError(TUSHARE_TOKEN_GUIDE)
        with self._init_lock:
            if self._client is None or self._client_token != token:
                ts.set_token(token)
                self._client = ts.pro_api(token)
                self._client_token = token
            return self._client

    def _call(self, api_name: str, *args, **kwargs):
        return getattr(self._get_client(), api_name)(*args, **kwargs)

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        return lambda *args, **kwargs: self._call(name, *args, **kwargs)


for _api_name in (
    "adj_factor", "daily", "daily_basic", "dividend", "fund_basic",
    "fund_daily", "fund_share", "index_daily", "index_dailybasic",
    "index_weight", "margin", "moneyflow", "stk_limit", "stk_mins",
    "stock_basic", "top_inst", "top_list", "trade_cal",
):
    def _make_method(method_name: str):
        def _method(self, *args, **kwargs):
            return self._call(method_name, *args, **kwargs)
        _method.__name__ = method_name
        return _method

    setattr(_LazyProClient, _api_name, _make_method(_api_name))


pro = _LazyProClient()


def _should_use_tushare(method_name: str | None = None) -> bool:
    """有 Token 时走 Tushare；无 Token 时仅当测试显式 mock 了 pro.<method> 才走。"""
    if has_tushare_token():
        return True
    if not isinstance(pro, _LazyProClient):
        return True
    if method_name and method_name in pro.__dict__:
        return True
    return False


def _call_pro_bar(**kwargs):
    token = _current_tushare_token()
    if not token:
        raise TushareTokenRequiredError(TUSHARE_TOKEN_GUIDE)
    pro._get_client()
    return ts.pro_bar(**kwargs)


logger = logging.getLogger(__name__)

_CN_TZ = ZoneInfo("Asia/Shanghai")

# ---------------- 缓存 ----------------
_cache: dict = {}
_cache_lock = threading.Lock()
_tech_flow_flight = SingleFlight()
_CACHE_MAX_ITEMS = 4096
_market_snapshot_path = Path(__file__).with_name("market_overview_cache.json")


def _unavailable_sh_index_risk(trade_date: str = "") -> dict:
    return {
        "status": "unavailable",
        "trade_date": trade_date,
        "close": None,
        "pct_chg": None,
        "ma5": None,
        "ma10": None,
        "ma20": None,
        "below_ma5": False,
        "below_ma10": False,
        "below_ma20": False,
        "risk_level": "unavailable",
        "risk_label": "指数日线暂不可用",
        "action": "不依据缺失数据调整仓位",
        "max_new_position_pct": None,
    }


def _unavailable_market_fund_behavior(trade_date: str = "") -> dict:
    return {
        "status": "unavailable",
        "trade_date": trade_date,
        "range_days": 0,
        "main_net_yi": None,
        "main_net_ratio": None,
        "main_5d_yi": None,
        "main_inflow_days": 0,
        "main_outflow_days": 0,
        "super_large_net_yi": None,
        "large_net_yi": None,
        "etf_net_yi": None,
        "etf_5d_yi": None,
        "etf_inflow_days": 0,
        "etf_outflow_days": 0,
        "etf_all_net_yi": None,
        "etf_all_5d_yi": None,
        "etf_broad_net_yi": None,
        "etf_broad_5d_yi": None,
        "etf_core_broad_net_yi": None,
        "etf_core_broad_5d_yi": None,
        "etf_growth_broad_net_yi": None,
        "etf_growth_broad_5d_yi": None,
        "etf_weight_broad_net_yi": None,
        "etf_weight_broad_5d_yi": None,
        "etf_midsmall_broad_net_yi": None,
        "etf_midsmall_broad_5d_yi": None,
        "etf_non_broad_net_yi": None,
        "etf_non_broad_5d_yi": None,
        "state": "unavailable",
        "state_label": "资金行为暂不可用",
        "state_5d": "unavailable",
        "state_5d_label": "近5日资金行为暂不可用",
        "etf_scope_label": "宽基ETF",
        "source_main": "eastmoney_all_a_market_flow",
        "source_etf": "tushare_equity_etf_share",
        "items": [],
    }


def _unavailable_margin_leverage_risk(trade_date: str = "") -> dict:
    return {
        "status": "unavailable",
        "trade_date": trade_date,
        "latest_complete_trade_date": "",
        "coverage_label": "数据暂不可用",
        "missing_exchanges": [],
        "balance_yi": None,
        "financing_balance_yi": None,
        "securities_balance_yi": None,
        "balance_change_yi": None,
        "financing_balance_change_yi": None,
        "financing_balance_change_pct": None,
        "financing_net_buy_yi": None,
        "range_days": 0,
        "cumulative_financing_change_yi": None,
        "cumulative_financing_change_pct": None,
        "increase_days": 0,
        "decrease_days": 0,
        "consecutive_decrease_days": 0,
        "financing_buy_intensity_pct": None,
        "intensity_20d_avg_pct": None,
        "intensity_vs_20d_pct": None,
        "deleveraging_percentile_20d": None,
        "index_change_pct": None,
        "relation": "unavailable",
        "relation_label": "暂不判定",
        "risk_level": "unavailable",
        "risk_label": "杠杆资金暂不可用",
        "action": "不依据缺失数据调整仓位",
        "source": "tushare_margin_sse",
        "items": [],
    }


def _unavailable_short_term_relay(trade_date: str = "") -> dict:
    return {
        "status": "unavailable",
        "trade_date": trade_date,
        "state": "unavailable",
        "state_label": "数据暂不可用",
        "highest_board": None,
        "multi_board_count": None,
        "promotion_rate": None,
        "promoted_count": None,
        "previous_limit_up_count": None,
        "next_day_premium_pct": None,
        "premium_sample_count": 0,
        "lianban_premium_pct": None,
        "lianban_sample_count": 0,
        "ladder": [],
        "promotion_matrix": [],
        "limit_down_state": "unavailable",
        "limit_down_state_label": "数据暂不可用",
        "highest_limit_down_streak": None,
        "multi_limit_down_count": None,
        "limit_down_continuation_rate": None,
        "continued_limit_down_count": None,
        "previous_limit_down_count": None,
        "current_limit_down_count": None,
        "limit_down_next_day_feedback_pct": None,
        "limit_down_sample_count": 0,
        "limit_down_ladder": [],
        "risk_sectors": [],
    }


def _cache_get(key):
    with _cache_lock:
        v = _cache.get(key)
    if not v:
        return None
    stamp, val, ttl = v
    if time.time() - stamp < ttl:
        return val
    return None


def _cache_set(key, val, ttl: float | None = None):
    now = time.time()
    with _cache_lock:
        _cache[key] = (now, val, float(ttl) if ttl else float(CACHE_TTL))
        if len(_cache) <= _CACHE_MAX_ITEMS:
            return
        # 先清理已过期条目，仍超上限时按最旧写入淘汰。
        expired = [
            cache_key for cache_key, (stamp, _, entry_ttl) in _cache.items()
            if now - stamp >= entry_ttl
        ]
        for cache_key in expired:
            _cache.pop(cache_key, None)
        overflow = len(_cache) - _CACHE_MAX_ITEMS
        if overflow > 0:
            oldest = sorted(_cache, key=lambda cache_key: _cache[cache_key][0])
            for cache_key in oldest[:overflow]:
                _cache.pop(cache_key, None)


def _save_market_snapshot(result: dict):
    try:
        temp_path = _market_snapshot_path.with_suffix(".tmp")
        temp_path.write_text(
            json.dumps(result, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        temp_path.replace(_market_snapshot_path)
    except Exception as e:
        logger.warning("市场概览本地快照写入失败: %s", e)


def _load_market_snapshot(date_iso: str | None = None):
    try:
        result = json.loads(_market_snapshot_path.read_text(encoding="utf-8"))
        if not isinstance(result, dict) or not result.get("trade_date"):
            return None
        # 快照日必须与请求日同日（2026-09-12 周六事故）：原来只拦「快照比请求日
        # 新」，旧快照冒充新日不拦——判词链曾用 9/11 快照算出 9/12（非交易日）
        # 的假判词 65 行。旧快照降级=用昨日数据记今日账，宁可拒降级走重试。
        if date_iso and str(result["trade_date"]) != date_iso:
            return None
        legacy_activity = {"放量": "高", "平量": "正常", "缩量": "低"}
        if result.get("volume_environment") in legacy_activity:
            result["volume_environment"] = legacy_activity[result["volume_environment"]]
        result.setdefault("amount_percentile", None)
        result.setdefault("amount_20d_avg_yi", None)
        result.setdefault("amount_reference_days", 0)
        result.setdefault(
            "generated_at",
            datetime.fromtimestamp(_market_snapshot_path.stat().st_mtime)
            .astimezone()
            .isoformat(timespec="seconds"),
        )
        result.setdefault("limit_data_source", "cached")
        result.setdefault("limit_down_history", [
            {"trade_date": result["trade_date"], "count": int(result.get("limit_down") or 0)}
        ])
        result.setdefault("limit_up_history", [
            {"trade_date": result["trade_date"], "count": int(result.get("limit_up") or 0)}
        ])
        result.setdefault(
            "sh_index_risk",
            _unavailable_sh_index_risk(str(result.get("trade_date") or "")),
        )
        result.setdefault(
            "market_fund_behavior",
            _unavailable_market_fund_behavior(str(result.get("trade_date") or "")),
        )
        market_fund = result.get("market_fund_behavior")
        if isinstance(market_fund, dict):
            market_fund.setdefault("etf_core_broad_net_yi", None)
            market_fund.setdefault("etf_core_broad_5d_yi", None)
            market_fund.setdefault("etf_growth_broad_net_yi", None)
            market_fund.setdefault("etf_growth_broad_5d_yi", None)
            for bucket in ("weight", "midsmall"):
                market_fund.setdefault(f"etf_{bucket}_broad_net_yi", None)
                market_fund.setdefault(f"etf_{bucket}_broad_5d_yi", None)
        result.pop("sh_main_flow", None)
        result.setdefault(
            "margin_leverage_risk",
            _unavailable_margin_leverage_risk(str(result.get("trade_date") or "")),
        )
        result.setdefault(
            "short_term_relay",
            _unavailable_short_term_relay(str(result.get("trade_date") or "")),
        )
        breadth_metrics = _build_market_breadth_metrics(
            int(result.get("up") or 0),
            int(result.get("flat") or 0),
            int(result.get("down") or 0),
        )
        for field in (
            "median_pct_chg",
            "gain_2_count",
            "loss_2_count",
            "gain_5_count",
            "loss_5_count",
        ):
            if field in result:
                breadth_metrics[field] = result[field]
        breadth_metrics.update(_classify_market_breadth(
            breadth_metrics["up_ratio"],
            breadth_metrics["down_ratio"],
            breadth_metrics["median_pct_chg"],
        ))
        result.update(breadth_metrics)
        result.setdefault("breadth_data_source", "tushare_daily")
        result.setdefault("breadth_source_label", "Tushare 全市场日线")
        result.setdefault(
            "breadth_method",
            "按全部有效日线收盘涨跌幅统计，上涨>0、平盘=0、下跌<0",
        )
        result["limit_source_label"] = (
            "东方财富涨停池"
            if result.get("limit_data_source") == "eastmoney_pool"
            else "行情估算涨跌停"
        )
        relay = result.get("short_term_relay") or {}
        operation_score, score_components = _calculate_operation_score(
            up=int(result.get("up") or 0),
            flat=int(result.get("flat") or 0),
            down=int(result.get("down") or 0),
            limit_up=int(result.get("limit_up") or 0),
            median_pct_chg=result.get("median_pct_chg"),
            gain_2_count=int(result.get("gain_2_count") or 0),
            loss_2_count=int(result.get("loss_2_count") or 0),
            previous_limit_up_count=relay.get("previous_limit_up_count"),
            promotion_rate=relay.get("promotion_rate"),
            next_day_premium_pct=relay.get("next_day_premium_pct"),
            amount_percentile=result.get("amount_percentile"),
        )
        result["operation_score"] = operation_score
        result["score_components"] = score_components
        result["score_basis"] = "全市场宽度40%+涨跌分布25%+涨停活跃15%+接力反馈15%+量能5%（普跌硬封顶）"
        result["score_version"] = "breadth_v2"
        result.setdefault("market_structure_label", "")
        result.setdefault("market_structure_detail", "")
        result.setdefault("sector_flow_validation", [])
        result.pop("broken_limit", None)
        result.pop("broken_rate", None)
        legacy_signals = {
            "confirmed": ("sustained_confirmed", "持续共振"),
            "existing_liquidity": ("single_day_pulse", "单日脉冲"),
            "unconfirmed_dip_buying": ("funds_leading", "资金先行"),
            "continuous_dip_buying": ("funds_leading", "资金先行"),
            "insufficient": ("insufficient", "数据不足"),
        }
        for item in result["sector_flow_validation"]:
            if not isinstance(item, dict):
                continue
            item.setdefault("etf_net_inflow_5d_yi", item.get("etf_net_inflow_yi", 0))
            item.setdefault("etf_inflow_days_5d", 1 if item.get("etf_net_inflow_yi", 0) > 0 else 0)
            item.setdefault("etf_outflow_days_5d", 1 if item.get("etf_net_inflow_yi", 0) < 0 else 0)
            item.setdefault("sector_5d_pct_chg", item.get("sector_pct_chg"))
            item.setdefault("sector_positive_days_5d", 1 if (item.get("sector_pct_chg") or 0) > 0 else 0)
            item.setdefault("history_days", 1)
            if item.get("signal") in legacy_signals:
                item["signal"], item["signal_label"] = legacy_signals[item["signal"]]
            item.setdefault("sector_etf_count", 1)
            item.setdefault("flow_trend", "insufficient")
            item.setdefault("flow_trend_label", "数据不足")
            item.setdefault("flow_momentum_yi", None)
            item.setdefault("all_a_5d_pct_chg", None)
            item.setdefault("relative_strength_5d", None)
            item.setdefault("sector_position_20d", None)
            item.setdefault("position_label", "数据不足")
            group = (
                "confirmed" if item.get("signal") == "sustained_confirmed"
                else "avoid" if item.get("signal") in ("funds_retreating", "overheated")
                else "watch"
            )
            item.setdefault("validation_group", group)
            item.setdefault("validation_group_label", {
                "confirmed": "确认榜", "watch": "观察榜", "avoid": "回避榜",
            }[group])
        phase_state = _resolve_market_phase_state(result, persist=False)
        result["suggested_emotion"] = phase_state["phase"]
        result["market_phase_detail"] = phase_state["detail"]
        result["market_phase_candidate"] = phase_state["candidate"]
        result["market_phase_confirmed"] = phase_state["confirmed"]
        result["market_phase_streak"] = phase_state["candidate_streak"]
        result["market_phase_transition"] = phase_state["transition"]
        result["tomorrow_plan"] = _build_tomorrow_plan(result)
        return {**result, "is_stale": True}
    except Exception:
        return None


def _safe_float(v):
    try:
        if v is None or v == "":
            return None
        f = float(v)
        return None if math.isnan(f) else f
    except Exception:
        return None


def _classify_market_breadth(
    up_ratio: float,
    down_ratio: float,
    median_pct_chg: float | None,
) -> dict:
    median = _safe_float(median_pct_chg)
    if down_ratio >= 80 or up_ratio <= 15 or (median is not None and median <= -3):
        return {
            "breadth_state": "extremely_weak",
            "breadth_state_label": "极弱",
            "breadth_verdict": "全市场亏钱效应极强",
        }
    if down_ratio >= 65 or up_ratio <= 30 or (median is not None and median <= -1.5):
        return {
            "breadth_state": "weak",
            "breadth_state_label": "偏弱",
            "breadth_verdict": "全市场亏钱效应占优",
        }
    if up_ratio >= 70 and (median is None or median >= 1):
        return {
            "breadth_state": "strong",
            "breadth_state_label": "强",
            "breadth_verdict": "全市场赚钱效应强",
        }
    if up_ratio >= 55 and down_ratio <= 40 and (median is None or median > 0):
        return {
            "breadth_state": "positive",
            "breadth_state_label": "偏强",
            "breadth_verdict": "全市场赚钱效应占优",
        }
    return {
        "breadth_state": "mixed",
        "breadth_state_label": "分化",
        "breadth_verdict": "全市场涨跌分化",
    }


def _build_market_breadth_metrics(
    up: int,
    flat: int,
    down: int,
    pct_values=None,
) -> dict:
    total = max(int(up) + int(flat) + int(down), 1)
    median_pct_chg = None
    gain_2_count = 0
    loss_2_count = 0
    gain_5_count = 0
    loss_5_count = 0
    if pct_values is not None:
        series = pd.to_numeric(pd.Series(pct_values), errors="coerce").dropna()
        if len(series):
            median_pct_chg = round(float(series.median()), 2)
            gain_2_count = int((series >= 2).sum())
            loss_2_count = int((series <= -2).sum())
            gain_5_count = int((series >= 5).sum())
            loss_5_count = int((series <= -5).sum())

    up_ratio = round(int(up) / total * 100, 1)
    flat_ratio = round(int(flat) / total * 100, 1)
    down_ratio = round(int(down) / total * 100, 1)
    return {
        "stock_count": total,
        "up_ratio": up_ratio,
        "flat_ratio": flat_ratio,
        "down_ratio": down_ratio,
        "median_pct_chg": median_pct_chg,
        "gain_2_count": gain_2_count,
        "loss_2_count": loss_2_count,
        "gain_5_count": gain_5_count,
        "loss_5_count": loss_5_count,
        **_classify_market_breadth(up_ratio, down_ratio, median_pct_chg),
    }


def _calculate_operation_score(
    *,
    up: int,
    flat: int,
    down: int,
    limit_up: int,
    median_pct_chg: float | None,
    gain_2_count: int,
    loss_2_count: int,
    previous_limit_up_count: int | None,
    promotion_rate: float | None,
    next_day_premium_pct: float | None,
    amount_percentile: float | None,
) -> tuple[int, dict]:
    total = max(int(up) + int(flat) + int(down), 1)
    up_ratio = int(up) / total
    down_ratio = int(down) / total
    breadth_score = up_ratio * 40

    median = _safe_float(median_pct_chg)
    if median is None:
        median_score = up_ratio * 15
    else:
        median_score = max(0.0, min((median + 3) / 6, 1.0)) * 15
    distribution_total = max(int(gain_2_count) + int(loss_2_count), 1)
    if int(gain_2_count) + int(loss_2_count) == 0:
        distribution_balance = up_ratio
    else:
        distribution_balance = int(gain_2_count) / distribution_total
    distribution_score = median_score + distribution_balance * 10

    limit_activity_score = min(max(int(limit_up), 0) / 100, 1.0) * 8
    previous_limit_up = _safe_float(previous_limit_up_count)
    if previous_limit_up is not None and previous_limit_up > 0:
        limit_retention = min(max(int(limit_up) / previous_limit_up, 0.0), 1.5) / 1.5
    else:
        limit_retention = 0.5
    limit_score = limit_activity_score + limit_retention * 7

    promotion = _safe_float(promotion_rate)
    promotion_score = min(max((promotion or 0) / 50, 0.0), 1.0) * 10
    premium = _safe_float(next_day_premium_pct)
    premium_score = 2.5 if premium is None else max(0.0, min((premium + 3) / 6, 1.0)) * 5
    relay_score = promotion_score + premium_score

    percentile = _safe_float(amount_percentile)
    volume_score = 2.5 if percentile is None else max(0.0, min(percentile / 100, 1.0)) * 5
    raw_score = breadth_score + distribution_score + limit_score + relay_score + volume_score
    risk_cap = 100
    if down_ratio >= 0.9:
        risk_cap = 12
    elif down_ratio >= 0.8:
        risk_cap = 20
    elif down_ratio >= 0.7:
        risk_cap = 32
    if median is not None and median <= -3:
        risk_cap = min(risk_cap, 20)
    score = min(round(raw_score), risk_cap)
    return score, {
        "breadth": round(breadth_score, 1),
        "distribution": round(distribution_score, 1),
        "limit_activity": round(limit_score, 1),
        "relay": round(relay_score, 1),
        "volume": round(volume_score, 1),
        "risk_cap": risk_cap,
    }


def _get_shanghai_index_risk(trade_date: str) -> dict:
    """Use the SSE Composite close versus MA5/10/20 as a mechanical risk gate."""
    key = f"sh-index-risk:{trade_date}"
    cached = _cache_get(key)
    if cached is not None:
        return cached

    start_date = (
        datetime.strptime(trade_date, "%Y%m%d") - timedelta(days=70)
    ).strftime("%Y%m%d")
    daily = None
    if _should_use_tushare("index_daily"):
        try:
            daily = pro.index_daily(
                ts_code="000001.SH",
                start_date=start_date,
                end_date=trade_date,
                fields="ts_code,trade_date,close,pct_chg",
            )
        except TushareTokenRequiredError:
            daily = None
    if daily is None or len(daily) < 20:
        bars = free_market_sources.free_get_kline(
            "000001.SH", days=45, end_compact=trade_date, is_index=True,
        )
        if bars:
            rows = []
            for idx, bar in enumerate(bars):
                c = bar.get("close")
                prev_c = bars[idx - 1].get("close") if idx > 0 else None
                pct = ((c - prev_c) / prev_c * 100.0) if (c is not None and prev_c) else 0.0
                rows.append({
                    "ts_code": "000001.SH",
                    "trade_date": str(bar["date"]).replace("-", ""),
                    "close": c,
                    "pct_chg": pct,
                })
            daily = pd.DataFrame(rows)
    if daily is None or len(daily) < 20:
        raise ValueError("上证指数日线样本不足")

    daily = daily.copy()
    daily["close"] = pd.to_numeric(daily["close"], errors="coerce")
    daily = daily.dropna(subset=["close"]).sort_values("trade_date")
    if len(daily) < 20:
        raise ValueError("上证指数有效日线样本不足")

    latest = daily.iloc[-1]
    close = float(latest["close"])
    averages = {
        period: round(float(daily["close"].tail(period).mean()), 2)
        for period in (5, 10, 20)
    }
    below = {period: close < averages[period] for period in averages}

    if below[20]:
        risk_level = "defense"
        risk_label = "跌破20日线"
        action = "禁止新开仓，只减不加；已有仓位严格执行止损"
        max_new_position_pct = 0
    elif below[10]:
        risk_level = "risk"
        risk_label = "跌破10日线"
        action = "停止加仓，只允许单票10%以内试错"
        max_new_position_pct = 10
    elif below[5]:
        risk_level = "caution"
        risk_label = "跌破5日线"
        action = "不追涨，新开仓上限减半"
        max_new_position_pct = 20
    else:
        risk_level = "normal"
        risk_label = "站上5/10/20日线"
        action = "指数不额外限仓，仍服从市场温度"
        max_new_position_pct = None

    result = {
        "status": "ready",
        "trade_date": _format_date(latest["trade_date"]),
        "close": round(close, 2),
        "pct_chg": round(float(latest.get("pct_chg") or 0), 2),
        "ma5": averages[5],
        "ma10": averages[10],
        "ma20": averages[20],
        "below_ma5": below[5],
        "below_ma10": below[10],
        "below_ma20": below[20],
        "risk_level": risk_level,
        "risk_label": risk_label,
        "action": action,
        "max_new_position_pct": max_new_position_pct,
    }
    _cache_set(key, result)
    return result


# 大小盘风格对比：当日涨跌 + 5日相对上证强弱，识别二八切换。
# 2026-08-29 开盘仪表盘升级：上证自己露脸打头 + 每格 MA20 regime
# （点位/距MA20%/上下方）——#11 趋势确认的 MA20 门同源同口径。
_STYLE_INDEXES = (
    ("000300.SH", "沪深300"),
    ("000905.SH", "中证500"),
    ("000852.SH", "中证1000"),
    ("399006.SZ", "创业板指"),
    ("000688.SH", "科创50"),
)

# MA20 需 20 根收盘 + 当日涨跌基准前一日，多取几根冗余
_STYLE_INDEX_LOOKBACK_DAYS = 26


def _get_style_index_comparison(trade_date: str) -> list[dict]:
    """指数环境行：当日涨跌、5日相对上证超额、点位与 MA20 regime。

    单只指数失败只丢弃该指数，不影响整行返回。
    """
    key = f"style-index-comparison:{trade_date}"
    cached = _cache_get(key)
    if cached is not None:
        return cached

    def _index_stats(
        ts_code: str,
    ) -> tuple[float | None, float | None, dict]:
        records = get_index_daily(
            ts_code, days=_STYLE_INDEX_LOOKBACK_DAYS, date_iso=trade_date,
        )
        closes = [r["close"] for r in records if r.get("close") is not None]
        if len(closes) < 6:
            return None, None, {}
        pct_today = (closes[-1] / closes[-2] - 1) * 100 if closes[-2] else None
        pct_5d = (closes[-1] / closes[-6] - 1) * 100 if closes[-6] else None
        regime: dict = {}
        if len(closes) >= 21:
            ma20 = sum(closes[-20:]) / 20.0
            regime = {
                "close": round(closes[-1], 2),
                "ma20": round(ma20, 2),
                "above_ma20": closes[-1] > ma20,
                "pct_vs_ma20": round((closes[-1] / ma20 - 1) * 100, 2),
            }
        return pct_today, pct_5d, regime

    sh_today, sh_5d, _ = _index_stats("000001.SH")
    items: list[dict] = []
    universe = (("000001.SH", "上证指数"),) + _STYLE_INDEXES
    for ts_code, name in universe:
        try:
            pct_today, pct_5d, regime = _index_stats(ts_code)
        except Exception as exc:
            logger.warning("风格指数数据源降级(%s): %s", ts_code, exc)
            continue
        if pct_today is None or pct_5d is None:
            continue
        relative_5d = (
            None if ts_code == "000001.SH"
            else round(pct_5d - sh_5d, 2) if sh_5d is not None
            else None
        )
        items.append({
            "ts_code": ts_code,
            "name": name,
            "pct_chg": round(pct_today, 2),
            "pct_chg_5d": round(pct_5d, 2),
            "relative_5d": relative_5d,
            **regime,
        })
    _cache_set(key, items)
    return items


def _build_margin_leverage_risk(
    margin: pd.DataFrame,
    trade_date: str,
    amount_by_date: dict[str, float],
    index_pct_by_date: dict[str, float],
    index_risk: dict,
) -> dict:
    """Build a leverage-risk gate from a consistent SSE-only time series."""
    required_exchanges = {"SSE"}
    numeric_columns = ["rzye", "rzmre", "rzche", "rqye", "rzrqye"]
    if margin is None or len(margin) == 0:
        raise ValueError("融资融券汇总为空")

    frame = margin.copy()
    frame["trade_date"] = frame["trade_date"].astype(str)
    frame["exchange_id"] = frame["exchange_id"].astype(str)
    frame = frame[
        frame["exchange_id"].isin(required_exchanges)
        & (frame["trade_date"] <= trade_date)
    ].copy()
    if len(frame) == 0:
        raise ValueError("沪市融资融券汇总为空")
    for column in numeric_columns:
        frame[column] = pd.to_numeric(frame[column], errors="coerce").fillna(0)

    summaries = []
    for row_date, group in frame.groupby("trade_date"):
        exchanges = set(group["exchange_id"].tolist())
        financing_balance_yi = float(group["rzye"].sum()) / 100000000.0
        securities_balance_yi = float(group["rqye"].sum()) / 100000000.0
        balance_yi = float(group["rzrqye"].sum()) / 100000000.0
        financing_buy_yi = float(group["rzmre"].sum()) / 100000000.0
        financing_net_buy_yi = float(
            (group["rzmre"] - group["rzche"]).sum()
        ) / 100000000.0
        amount_yi = _safe_float(amount_by_date.get(str(row_date)))
        intensity = (
            financing_buy_yi / amount_yi * 100
            if amount_yi is not None and amount_yi > 0 else None
        )
        summaries.append({
            "trade_date": str(row_date),
            "exchanges": exchanges,
            "complete": required_exchanges.issubset(exchanges),
            "financing_balance_yi": financing_balance_yi,
            "securities_balance_yi": securities_balance_yi,
            "balance_yi": balance_yi,
            "financing_buy_yi": financing_buy_yi,
            "financing_net_buy_yi": financing_net_buy_yi,
            "financing_buy_intensity_pct": intensity,
        })
    summaries.sort(key=lambda item: item["trade_date"])

    complete_summaries = [item for item in summaries if item["complete"]]
    if len(complete_summaries) == 0:
        raise ValueError("沪市融资融券汇总为空")

    for index, item in enumerate(complete_summaries):
        previous = complete_summaries[index - 1] if index > 0 else None
        item["financing_balance_change_yi"] = (
            item["financing_balance_yi"] - previous["financing_balance_yi"]
            if previous else None
        )
        item["balance_change_yi"] = (
            item["balance_yi"] - previous["balance_yi"]
            if previous else None
        )

    latest_complete = next(
        (item for item in reversed(complete_summaries) if item["trade_date"] <= trade_date),
        None,
    )
    if latest_complete is None:
        raise ValueError("目标交易日前融资融券汇总尚未更新")
    target = latest_complete

    changes = [
        item for item in complete_summaries
        if item["trade_date"] <= (latest_complete or {}).get("trade_date", "")
        and item.get("financing_balance_change_yi") is not None
    ]
    history = changes[-5:]
    cumulative_change_yi = (
        sum(float(item["financing_balance_change_yi"]) for item in history)
        if history else None
    )
    start_balance_yi = (
        latest_complete["financing_balance_yi"] - cumulative_change_yi
        if latest_complete is not None and cumulative_change_yi is not None else None
    )
    cumulative_change_pct = (
        cumulative_change_yi / start_balance_yi * 100
        if start_balance_yi is not None and start_balance_yi > 0 else None
    )
    increase_days = sum(
        float(item["financing_balance_change_yi"]) > 0 for item in history
    )
    decrease_days = sum(
        float(item["financing_balance_change_yi"]) < 0 for item in history
    )
    consecutive_decrease_days = 0
    for item in reversed(changes):
        if float(item["financing_balance_change_yi"]) >= 0:
            break
        consecutive_decrease_days += 1

    intensity_samples = [
        float(item["financing_buy_intensity_pct"])
        for item in complete_summaries[-20:]
        if item.get("financing_buy_intensity_pct") is not None
    ]
    intensity_20d_avg_pct = (
        sum(intensity_samples) / len(intensity_samples)
        if intensity_samples else None
    )
    current_intensity = target.get("financing_buy_intensity_pct")
    intensity_vs_20d_pct = (
        (float(current_intensity) / intensity_20d_avg_pct - 1) * 100
        if current_intensity is not None
        and intensity_20d_avg_pct is not None
        and intensity_20d_avg_pct > 0 else None
    )

    index_values = [
        _safe_float(index_pct_by_date.get(item["trade_date"])) for item in history
    ]
    index_values = [value for value in index_values if value is not None]
    index_change_pct = (
        (math.prod(1 + value / 100.0 for value in index_values) - 1) * 100
        if index_values else None
    )

    current_change = target.get("financing_balance_change_yi")
    balance_change = target.get("balance_change_yi")

    current_change_pct = None
    if current_change is not None:
        previous_financing = target["financing_balance_yi"] - float(current_change)
        if previous_financing > 0:
            current_change_pct = float(current_change) / previous_financing * 100

    stress_samples = [
        abs(min(float(item["financing_balance_change_yi"]), 0))
        for item in changes[-20:]
    ]
    deleveraging_percentile = None
    if current_change is not None and current_change < 0 and stress_samples:
        current_stress = abs(float(current_change))
        deleveraging_percentile = (
            sum(value <= current_stress for value in stress_samples)
            / len(stress_samples) * 100
        )

    relation, relation_label = "mixed", "方向反复"
    if cumulative_change_yi is not None and index_change_pct is not None:
        if cumulative_change_yi > 0 and index_change_pct > 0:
            relation, relation_label = "strengthening", "共振走强"
        elif cumulative_change_yi < 0 and index_change_pct < 0:
            relation, relation_label = "weakening", "共振走弱"
        elif cumulative_change_yi > 0 and index_change_pct <= 0:
            relation, relation_label = "leveraging_against_trend", "逆势加杠杆"
        elif cumulative_change_yi < 0 and index_change_pct >= 0:
            relation, relation_label = "deleveraging_on_rebound", "反弹去杠杆"

    status = "ready"
    if len(history) < 3:
        risk_level = "unavailable"
        risk_label = "历史样本不足"
        action = "不依据不足样本调整仓位"
    else:
        previous_negative = [
            abs(float(item["financing_balance_change_yi"]))
            for item in history[:-1]
            if float(item["financing_balance_change_yi"]) < 0
        ]
        accelerating = bool(
            current_change is not None and current_change < 0 and previous_negative
            and abs(float(current_change)) > sum(previous_negative) / len(previous_negative) * 1.2
        )
        index_level = index_risk.get("risk_level")
        if (
            (index_level == "defense" and (
                consecutive_decrease_days >= 3
                or (cumulative_change_pct is not None and cumulative_change_pct <= -0.8)
            ))
            or (cumulative_change_pct is not None and cumulative_change_pct <= -1.5)
        ):
            risk_level = "defense"
            risk_label = "加速去杠杆" if accelerating else "持续去杠杆"
            action = "禁止依据反弹开仓，已有仓位只减不加"
        elif (
            consecutive_decrease_days >= 3
            or (cumulative_change_pct is not None and cumulative_change_pct <= -0.4)
            or (decrease_days >= 4 and (cumulative_change_yi or 0) < 0)
        ):
            risk_level = "watch"
            risk_label = "杠杆资金警戒"
            action = "降低新增仓位，等待融资与指数同步止跌"
        else:
            risk_level = "normal"
            risk_label = (
                "杠杆资金回升" if (cumulative_change_yi or 0) > 0
                else "杠杆资金平稳"
            )
            action = "不额外放宽或收紧仓位，仍服从市场温度"

    coverage_label = f"沪市口径 · 最新截至 {_format_date(latest_complete['trade_date'])}"
    missing_exchanges = []
    items = [{
        "trade_date": _format_date(item["trade_date"]),
        "financing_balance_yi": round(float(item["financing_balance_yi"]), 2),
        "balance_yi": round(float(item["balance_yi"]), 2),
        "financing_balance_change_yi": round(
            float(item["financing_balance_change_yi"]), 2
        ),
        "financing_net_buy_yi": round(float(item["financing_net_buy_yi"]), 2),
        "financing_buy_intensity_pct": (
            round(float(item["financing_buy_intensity_pct"]), 2)
            if item.get("financing_buy_intensity_pct") is not None else None
        ),
    } for item in history]

    return {
        "status": status,
        "trade_date": _format_date(trade_date),
        "latest_complete_trade_date": (
            _format_date(latest_complete["trade_date"]) if latest_complete else ""
        ),
        "coverage_label": coverage_label,
        "missing_exchanges": missing_exchanges,
        "balance_yi": round(float(target["balance_yi"]), 2),
        "financing_balance_yi": round(float(target["financing_balance_yi"]), 2),
        "securities_balance_yi": round(float(target["securities_balance_yi"]), 2),
        "balance_change_yi": round(float(balance_change), 2) if balance_change is not None else None,
        "financing_balance_change_yi": (
            round(float(current_change), 2) if current_change is not None else None
        ),
        "financing_balance_change_pct": (
            round(current_change_pct, 2) if current_change_pct is not None else None
        ),
        "financing_net_buy_yi": round(float(target["financing_net_buy_yi"]), 2),
        "range_days": len(history),
        "cumulative_financing_change_yi": (
            round(cumulative_change_yi, 2) if cumulative_change_yi is not None else None
        ),
        "cumulative_financing_change_pct": (
            round(cumulative_change_pct, 2) if cumulative_change_pct is not None else None
        ),
        "increase_days": increase_days,
        "decrease_days": decrease_days,
        "consecutive_decrease_days": consecutive_decrease_days,
        "financing_buy_intensity_pct": (
            round(float(current_intensity), 2) if current_intensity is not None else None
        ),
        "intensity_20d_avg_pct": (
            round(intensity_20d_avg_pct, 2) if intensity_20d_avg_pct is not None else None
        ),
        "intensity_vs_20d_pct": (
            round(intensity_vs_20d_pct, 1) if intensity_vs_20d_pct is not None else None
        ),
        "deleveraging_percentile_20d": (
            round(deleveraging_percentile, 1) if deleveraging_percentile is not None else None
        ),
        "index_change_pct": (
            round(index_change_pct, 2) if index_change_pct is not None else None
        ),
        "relation": relation,
        "relation_label": relation_label,
        "risk_level": risk_level,
        "risk_label": risk_label,
        "action": action,
        "source": "tushare_margin_sse",
        "items": items,
    }


def _get_margin_leverage_risk(
    trade_date: str,
    amount_by_date: dict[str, float],
    index_risk: dict,
) -> dict:
    key = f"margin-leverage-risk:{trade_date}"
    cached = _cache_get(key)
    if cached is not None and cached.get("status") != "unavailable":
        return cached

    start_date = (
        datetime.strptime(trade_date, "%Y%m%d") - timedelta(days=70)
    ).strftime("%Y%m%d")
    margin = pro.margin(
        start_date=start_date,
        end_date=trade_date,
        fields="trade_date,exchange_id,rzye,rzmre,rzche,rqye,rzrqye",
    )
    index_daily = pro.index_daily(
        ts_code="000001.SH",
        start_date=start_date,
        end_date=trade_date,
        fields="trade_date,pct_chg",
    )
    index_pct_by_date = {}
    if index_daily is not None:
        index_pct_by_date = {
            str(row["trade_date"]): float(row["pct_chg"] or 0)
            for _, row in index_daily.iterrows()
        }
    result = _build_margin_leverage_risk(
        margin, trade_date, amount_by_date, index_pct_by_date, index_risk,
    )
    _cache_set(key, result)
    return result


def _live_pool_cache_ttl(trade_date: str, now: datetime | None = None) -> float:
    """当日 live 池按交易时段分流：盘中 50 秒，15:15 后收盘定格 1 小时。

    历史日期池子不变，保持默认 1 小时缓存。50<60：两次轮询之间缓存必过期，
    不存在「轮询命中旧缓存白查一遍」的空转。
    """
    current = now or datetime.now(_CN_TZ)
    if trade_date != current.strftime("%Y%m%d"):
        return float(CACHE_TTL)
    return 3600.0 if current.strftime("%H%M") >= "1515" else 50.0


# 池抓取最近一次成功结果（进程级，按缓存键）：东财抖动时短窗回退，
# 三池打包链不再一抖就 500 整屏白（2026-09-16 盘中监控审查 P1-1）
_pool_last_good: dict[str, tuple[float, dict]] = {}
_POOL_LAST_GOOD_MAX_AGE = 600.0  # 10 分钟：再旧宁可走存档兜底/报错，不冒充实时


def _get_eastmoney_limit_pool(trade_date: str, direction: str) -> dict:
    """Return the actual daily limit / broken-limit pool and count from Eastmoney.

    2026-09-16 审查整改：retries=1 抗瞬断；历史日空池（tc=0）不缓存——此前被
    3600s TTL 钉死，竞价窗拉昨日池遇瞬时空返回就是一小时的「昨日涨停池为空」
    （P2-2）；抓取重试后仍失败时，10 分钟内的最近成功结果先顶上（P1-1）。
    """
    endpoint = (
        "getTopicDTPool" if direction == "down"
        else "getTopicZBPool" if direction == "broken"
        else "getTopicZTPool"
    )
    sort = "fund:asc" if direction == "down" else "fbt:asc"
    key = f"limit-pool-data:{direction}:{trade_date}"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    try:
        payload = emhttp.get_json(
            f"https://push2ex.eastmoney.com/{endpoint}",
            params={
                "ut": "7eea3edcaed734bea9cbfc24409ed989",
                "dpt": "wz.ztzt",
                "Pageindex": 0,
                "pagesize": 1000,
                "sort": sort,
                "date": trade_date,
            },
            timeout=12,
            retries=1,
        )
    except Exception:
        last = _pool_last_good.get(key)
        if last is not None and time.time() - last[0] <= _POOL_LAST_GOOD_MAX_AGE:
            logger.warning("涨跌停池抓取失败回退最近成功结果(%s %s)", direction, trade_date, exc_info=True)
            return last[1]
        raise
    data = payload.get("data")
    if not isinstance(data, dict) or data.get("tc") is None:
        raise ValueError("真实涨跌停池暂不可用")
    result = {
        "count": int(data["tc"]),
        "pool": data.get("pool") if isinstance(data.get("pool"), list) else [],
    }
    # 空池只有当日才缓存（50s 短 TTL，盘前 tc=0 属正常态）；历史日空池
    # 多为超出回看窗口/瞬时空返回，交给存档兜底而不是钉死一小时
    if result["count"] > 0 or trade_date == datetime.now(_CN_TZ).strftime("%Y%m%d"):
        _cache_set(key, result, ttl=_live_pool_cache_ttl(trade_date))
    if result["count"] > 0:
        _pool_last_good[key] = (time.time(), result)
    return result


def _get_eastmoney_limit_count(trade_date: str, direction: str) -> int:
    return int(_get_eastmoney_limit_pool(trade_date, direction)["count"])


def _overview_may_persist(td_compact: str) -> bool:
    """概览档案写闸：仅最新可写交易日才允许落库（2026-09-18 P1-1）。

    历史日概览重算（decision 夜间补链 / 前端历史浏览）曾借道快照/脉搏/
    判词/相位四条写漏斗把 48 个历史日档案洗成东财空池口径错值。日历解析
    失败时宁可不放行（漏写一档下轮自愈，历史重写的危害单向大于漏写）。
    """
    try:
        return td_compact == resolve_live_trade_date()
    except Exception:
        logger.warning("overview_persist_gate_calendar_failed", exc_info=True)
        return False


def may_persist_trade_date(date: str) -> bool:
    """全局写闸（2026-09-18 二轮审查）：date 接受 compact 或 ISO，仅最新
    可写交易日放行、日历失败不放行。

    首轮 P1-1 只盖了快照/脉搏/相位/判词四条漏斗；判词档案与账本、
    battle_plan CONTRA、脉搏缺失日回填、代表 ETF 粘性映射、雷达账本补记
    这些同类派生写入曾全部漏网（9/17 判词 67 行被 9/18 09:26 开机预热
    整批重写、周日浏览重写 9/2-9/3 档案均为生产实锤）。派生写入口径
    统一：浏览/GET 永不写历史，显式修复路径（backfill）不走此闸。
    """
    return _overview_may_persist(str(date or "").replace("-", ""))


def _archived_limit_up_count(trade_date: str) -> int | None:
    """涨停数日档真值（market_limit_tushare 按日行数）。东财池只回看约 20 个
    自然日，更早的历史日 tc=0 不可信，日档是唯一在库真值；表无该日记录返回
    None（表示「无档案」而非「当日零涨停」，调用方继续走行情估算）。"""
    try:
        conn = db_get_conn()
        row = conn.execute(
            "SELECT COUNT(*) FROM market_limit_tushare WHERE trade_date=?", (trade_date,)
        ).fetchone()
        conn.close()
        if row and int(row[0]) > 0:
            return int(row[0])
    except Exception:
        logger.warning("涨停日档读取失败(%s)", trade_date, exc_info=True)
    return None


def _resolve_limit_counts(td: str, daily) -> tuple[int, int, str]:
    """涨跌停计数选源：东财池 → 历史空池守卫 → 日档 → 行情估算。

    东财池对超回看窗（约 20 个自然日）的历史日返回 tc=0 且不抛错
    （2026-09-18 P1-1 实锤：48 个历史日涨停数被洗成 0，连环错算
    operation_score/四档闸并覆盖档案）。涨跌停同时为零只有当日（盘前
    正常态）才可信，历史日视为该源对此日不可用：优先 market_limit_
    tushare 日档真值（仅涨停侧有日档），跌停侧与无档案日走行情估算。
    """
    estimated_limit_up, estimated_limit_down = _estimated_limit_counts(daily)
    try:
        limit_up = _get_eastmoney_limit_count(td, "up")
        limit_down = _get_eastmoney_limit_count(td, "down")
        if limit_up == 0 and limit_down == 0 and td != resolve_live_trade_date():
            raise ValueError("东财池历史日空返回（超出回看窗）")
        return limit_up, limit_down, "eastmoney_pool"
    except Exception as e:
        logger.warning("涨跌停池数据源降级为行情估算: %s", e)
        archived_up = _archived_limit_up_count(td)
        if archived_up is not None:
            return archived_up, estimated_limit_down, "tushare_archive"
        return estimated_limit_up, estimated_limit_down, "board_estimate"


def _format_limit_pool_time(value) -> str | None:
    if value in (None, "", 0):
        return None
    digits = str(int(value)).zfill(6)
    return f"{digits[:2]}:{digits[2:4]}"


def _board_type(first_limit_time: str | None, open_count: int) -> str:
    """涨停板形态：按首封时间与炸板次数分六类（短线口径）。

    一字=9:25 集合竞价封死未开板；T字=竞价封死后炸开回封；秒板=9:31 前；
    早盘=10:00 前；尾盘=14:30 后（偷袭板，次日溢价普遍最弱）。
    """
    if not first_limit_time:
        # 东财漏给首封时间(fbt)时形态无从判断：标「未知」而不是臆断「盘中」——
        # 「盘中」隐含 10:00-14:30 之间封板的时间断言，一字板缺失 fbt 时尤其误导
        return "未知"
    if first_limit_time <= "09:25":
        return "T字" if open_count > 0 else "一字"
    if first_limit_time <= "09:31":
        return "秒板"
    if first_limit_time <= "10:00":
        return "早盘"
    if first_limit_time >= "14:30":
        return "尾盘"
    return "盘中"


def _fetch_tx_live_quotes(stocks: list[dict]) -> dict[str, dict[str, float | None]]:
    """腾讯 qt.gtimg.cn 批量行情兜底（东财 push2 熔断/断连时保住涨跌停池 open_pct）。

    腾讯字段：f[2]=代码 f[4]=昨收 f[5]=今开（无主力 f62，main_net_yi 置 None 符合既有契约）。
    """
    import urllib.request

    symbols: list[tuple[str, str]] = []
    seen: set[str] = set()
    for s in stocks:
        sym = str(s.get("symbol") or "").strip()
        ts = str(s.get("ts_code") or "").upper()
        if not sym or sym in seen:
            continue
        seen.add(sym)
        if ts.endswith(".SH"):
            prefix = "sh"
        elif ts.endswith(".BJ"):
            prefix = "bj"
        elif ts.endswith(".SZ"):
            prefix = "sz"
        else:
            prefix = "sh" if sym.startswith(("6", "9")) else "sz"
        symbols.append((f"{prefix}{sym}", sym))
    if not symbols:
        return {}

    result: dict[str, dict[str, float | None]] = {}
    for i in range(0, len(symbols), 60):
        chunk = symbols[i:i + 60]
        query = ",".join(tx_code for tx_code, _ in chunk)
        req = urllib.request.Request(
            f"https://qt.gtimg.cn/q={query}",
            headers={"User-Agent": "Mozilla/5.0"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("gbk", errors="replace")
        for line in raw.split(";"):
            line = line.strip()
            if not line or '="' not in line:
                continue
            body = line.split('="', 1)[1].rstrip('"')
            parts = body.split("~")
            if len(parts) < 6 or not parts[2]:
                continue
            code = str(parts[2]).strip()
            pre_close = _safe_float(parts[4])
            open_price = _safe_float(parts[5])
            result[code] = {
                "open_pct": (
                    round((open_price / pre_close - 1) * 100, 2)
                    if open_price and pre_close and open_price > 0 and pre_close > 0
                    else None
                ),
                "main_net_yi": None,
            }
    return result


def _live_quote_map(trade_date: str, direction: str, stocks: list[dict]) -> dict[str, dict[str, float | None]]:
    """最新交易日涨跌停池个股的批量快照：开盘涨幅（今开 vs 昨收，仅涨停池用）+ 主力净流入额（f62，元）。

    固定 4 分钟 TTL，与池数据 1 分钟轮询解耦：主力净额/open% 是富化字段允许
    滞后，批量行情请求频率不随池轮询放大（涨停潮日 up 池可达千票=25 个分块
    请求，跟着 1 分钟轮询跑会打爆 push2）；key 必须分方向——
    up/broken/down 三池各自成批，共用 key 会让后查的方向命中先查方向的缓存而查不到自己。
    ulist 只反映「最近一个交易时段」的定格值，故仅对最新交易日的池子富化——
    盘中=当日实时，周末/节假日=上一交易日终态（口径一致，历史旧日不富化）。
    """
    key = f"limit-pool-live-quotes:{trade_date}:{direction}"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    # 东财 push2 对完整浏览器UA+Accept的请求特征会直接掐连接（2026-08-17 实测），
    # 与 _get_eastmoney_limit_pool 同款短 UA 直连稳定可用，不复用 concept_overlay.batch_quotes
    secids = [
        f"{0 if str(s.get('ts_code') or '').endswith(('.SZ', '.BJ')) else 1}.{s['symbol']}"
        for s in stocks
        if s.get("symbol") and s.get("ts_code")
    ]

    def _fetch_chunk(chunk: list[str]) -> list[dict]:
        # 双主机回退语义见 backend/http.py（push2 TLS 指纹被掐是常态路径）
        payload = emhttp.get_json_first_ok(
            [f"{host}/api/qt/ulist.np/get" for host in emhttp.PUSH2_HOSTS],
            params={"secids": ",".join(chunk), "fields": "f12,f17,f18,f62", "fltt": 2, "invt": 2},
            timeout=12,
        )
        data = payload.get("data")
        diff = data.get("diff") if isinstance(data, dict) else None
        # 接口对单字段集偶发返回 dict 结构，兼容 list/dict 两种 diff
        if isinstance(diff, dict):
            return [v for v in diff.values() if isinstance(v, dict)]
        return diff if isinstance(diff, list) else []

    quotes: dict[str, dict] = {}
    em_failed_exc: Exception | None = None
    for i in range(0, len(secids), 40):
        chunk = secids[i:i + 40]
        for attempt in range(2):
            try:
                for item in _fetch_chunk(chunk):
                    code = str(item.get("f12") or "")
                    if code:
                        quotes[code] = item
                break
            except emhttp.EastmoneyCircuitOpen as exc:
                # 2026-12-09 L2 进化审 P0-2：push2 已熔断时立刻短路，不再 sleep(1) 重试与刷屏
                em_failed_exc = exc
                break
            except Exception as exc:
                if attempt == 1:
                    em_failed_exc = exc
                    break
                time.sleep(1)
        if em_failed_exc is not None:
            break

    result: dict[str, dict[str, float | None]] = {}
    if (em_failed_exc is not None or not quotes) and secids:
        # 东财熔断/全挂/软限流返回空 diff → 腾讯 qt.gtimg.cn 兜底保住 open_pct（符合三族稳定源铁律）
        reason_text = str(em_failed_exc)[:120] if em_failed_exc is not None else "empty_eastmoney_diff"
        try:
            result = _fetch_tx_live_quotes(stocks)
            if result:
                logger.warning(
                    "limit_pool_live_quotes_tx_fallback date=%s direction=%s count=%d reason=%s",
                    trade_date,
                    direction,
                    len(result),
                    reason_text,
                )
        except Exception as tx_exc:
            logger.warning(
                "limit_pool_live_quotes_all_failed date=%s direction=%s em=%s tx=%s",
                trade_date,
                direction,
                reason_text[:100],
                str(tx_exc)[:100],
            )
            return {}
        if not result:
            logger.warning(
                "limit_pool_live_quotes_degraded date=%s direction=%s reason=%s",
                trade_date,
                direction,
                reason_text,
            )
            return {}
    else:
        for code, quote in quotes.items():
            open_price = _safe_float(quote.get("f17"))
            pre_close = _safe_float(quote.get("f18"))
            main_net = _safe_float(quote.get("f62"))
            result[code] = {
                "open_pct": (
                    round((open_price / pre_close - 1) * 100, 2)
                    if open_price and pre_close
                    else None
                ),
                "main_net_yi": round(main_net / 1e8, 2) if main_net is not None else None,
            }
    # 富化字段专用 4 分钟 TTL（不随池 1 分钟轮询放大批量行情请求频率）
    _cache_set(key, result, ttl=240.0 if trade_date == datetime.now(_CN_TZ).strftime("%Y%m%d") else float(CACHE_TTL))
    return result


# 东财涨停池 hybk 行业名统一截断到 4 字（汽车零部件→「汽车零部」），
# 直接上屏像坏数据。映射表 2026-08-24 由 m:90+t:2 行业板块全集生成：
# 取超 4 字板块名的前 4 字为键、剥 Ⅰ/Ⅱ/Ⅲ 后基名唯一才收录
# （「其他化学」→制品/原料/纤维三义、「集成电路」→制造/封测二义，跳过）；
# Ⅱ 系截断（航空装备Ⅱ→「航空装备」）基名=截断名，无操作保持清爽。
# 板块表扩容后未覆盖的新名走原样兜底，不阻塞。
_HYBK_FULLNAMES: dict[str, str] = {
    "个护小家": "个护小家电",
    "互联网电": "互联网电商",
    "人力资源": "人力资源服务",
    "光伏加工": "光伏加工设备",
    "光伏电池": "光伏电池组件",
    "光学光电": "光学光电子",
    "其他专用": "其他专用设备",
    "其他农产": "其他农产品加工",
    "其他医疗": "其他医疗服务",
    "其他塑料": "其他塑料制品",
    "其他家居": "其他家居用品",
    "其他小金": "其他小金属",
    "其他数字": "其他数字媒体",
    "其他橡胶": "其他橡胶制品",
    "其他汽车": "其他汽车零部件",
    "其他生物": "其他生物制品",
    "其他电源": "其他电源设备",
    "其他种植": "其他种植业",
    "其他能源": "其他能源发电",
    "其他自动": "其他自动化设备",
    "其他计算": "其他计算机设备",
    "其他运输": "其他运输设备",
    "其他通信": "其他通信设备",
    "其他通用": "其他通用设备",
    "其他金属": "其他金属新材料",
    "其他黑色": "其他黑色家电",
    "农产品加": "农产品加工",
    "制冷空调": "制冷空调设备",
    "化妆品制": "化妆品制造及其他",
    "医疗研发": "医疗研发外包",
    "半导体材": "半导体材料",
    "半导体设": "半导体设备",
    "印制电路": "印制电路板",
    "印刷包装": "印刷包装机械",
    "原材料供": "原材料供应链服务",
    "厨房小家": "厨房小家电",
    "品牌化妆": "品牌化妆品",
    "品牌消费": "品牌消费电子",
    "商业物业": "商业物业经营",
    "商用载客": "商用载客车",
    "商用载货": "商用载货车",
    "国有大型": "国有大型银行",
    "垂直应用": "垂直应用软件",
    "基建市政": "基建市政工程",
    "多业态零": "多业态零售",
    "家电零部": "家电零部件",
    "工程咨询": "工程咨询服务",
    "底盘与发": "底盘与发动机系统",
    "影视动漫": "影视动漫制作",
    "房产租赁": "房产租赁经纪",
    "房地产开": "房地产开发",
    "房地产服": "房地产服务",
    "房地产综": "房地产综合服务",
    "摩托车及": "摩托车及其他",
    "教育运营": "教育运营及其他",
    "数字芯片": "数字芯片设计",
    "旅游及景": "旅游及景区",
    "模拟芯片": "模拟芯片设计",
    "横向通用": "横向通用软件",
    "水务及水": "水务及水治理",
    "汽车电子": "汽车电子电气系统",
    "汽车经销": "汽车经销商",
    "汽车综合": "汽车综合服务",
    "汽车零部": "汽车零部件",
    "油品石化": "油品石化贸易",
    "油气及炼": "油气及炼化工程",
    "清洁小家": "清洁小家电",
    "炼化及贸": "炼化及贸易",
    "电信运营": "电信运营商",
    "电动乘用": "电动乘用车",
    "电子化学": "电子化学品",
    "电工仪器": "电工仪器仪表",
    "电池化学": "电池化学品",
    "电网自动": "电网自动化设备",
    "电能综合": "电能综合服务",
    "磷肥及磷": "磷肥及磷化工",
    "端到端供": "端到端供应链服务",
    "纺织化学": "纺织化学制品",
    "纺织服装": "纺织服装设备",
    "纺织鞋类": "纺织鞋类制造",
    "线缆部件": "线缆部件及其他",
    "综合乘用": "综合乘用车",
    "综合环境": "综合环境治理",
    "综合电力": "综合电力设备商",
    "股份制银": "股份制银行",
    "胶黏剂及": "胶黏剂及胶带",
    "能源及重": "能源及重型设备",
    "自动化设": "自动化设备",
    "蓄电池及": "蓄电池及其他电池",
    "计算机设": "计算机设备",
    "调味发酵": "调味发酵品",
    "车身附件": "车身附件及饰件",
    "输变电设": "输变电设备",
    "通信工程": "通信工程及服务",
    "通信应用": "通信应用增值服务",
    "通信线缆": "通信线缆及配套",
    "通信终端": "通信终端及配件",
    "通信网络": "通信网络设备及器件",
    "金属新材": "金属新材料",
    "金融信息": "金融信息服务",
    "锂电专用": "锂电专用设备",
    "非运动服": "非运动服装",
    "非金属材": "非金属材料",
    "鞋帽及其": "鞋帽及其他",
    "预加工食": "预加工食品",
    "风电零部": "风电零部件",
    "食品及饲": "食品及饲料添加剂",
}


def _expand_hybk_name(raw: str) -> str:
    """涨停池 hybk 行业名补全：4 字截断名映射回板块全名，未知原样返回。"""
    name = str(raw or "").strip()
    return _HYBK_FULLNAMES.get(name, name)


# 涨停池行业认知归一（2026-08-25 用户质询「美锦能源不是煤炭吗」建立）：
# 东财 hybk 细分行业 → 用户认知板块。三类问题一并治：
# ①同主题拆散：焦炭Ⅱ/煤炭开采 各成孤组（美锦能源 vs 上海能源），按口语
#   颗粒度归并——煤炭系、钢铁系；医药系（中药/化药/生物制品）、农业系
#   （种植业/养殖）、电子系不并：用户认细分行业（登海要种植业不要大农业），
#   那些是不同交易线；
# ②申万层级后缀Ⅱ/Ⅲ 剥掉（「中药Ⅱ」上屏像坏数据）；
# ③个股级覆盖修跨类错位票（白银有色·白银冶炼被归工业金属→贵金属）。
# 归并只在池数据展示层生效，判词家族/决策引擎走各自数据路径不受影响。
_INDUSTRY_BOARD_MERGES = {
    "煤炭开采": "煤炭",
    "焦炭": "煤炭",
    "普钢": "钢铁",
    "特钢": "钢铁",
    "冶钢原料": "钢铁",
    # 装饰黄金是贵金属下游：饰品行业全是黄金珠宝票（深中华A 挂黄金概念，
    # BK0734 十八只黄金珠宝票实锤），并入贵金属组（8/25 用户拍板）
    "饰品": "贵金属",
    # 命名消歧（8/25 用户质询「化学制品/化学制药 重复?」）：化学原料/化学制品
    # 与医药线「化学制药」一字之差连排易看混；改名「化工」前缀消歧。
    # 刻意不合并成「化工」：制药是医药线，化工×4 大组会埋掉细分故事
    "化学制品": "化工制品",
    "化学原料": "化工原料",
}

# 行情型覆盖的寿命：自 since 起 N 个交易日后自动过期回落认知行业。
# 取 20≈一个月：够一条行情线走完发酵-退潮，又不至于表越长烂越久。
THEME_OVERRIDE_TTL_TRADING_DAYS = 20

# 个股行业覆盖，两类（2026-08-25 L1 立项「覆盖表过期清理」）：
# identity=真实业务归属（白银冶炼/光模块胶/液冷温控），永久生效；
# theme=行情型——市场阶段性按新概念算（跨界投资/跟随票），自 since 起
# THEME_OVERRIDE_TTL_TRADING_DAYS 个交易日后自动过期回落，到期前收盘审查的
# 「覆盖体检」信号提醒续期（改 since）或升 identity。归类从保守：拿不准的
# 一律 theme——theme 错了会被过期机制+审查信号抓回来，identity 错了没人救。
_STOCK_INDUSTRY_OVERRIDES = {
    "601212": {"industry": "贵金属", "kind": "identity"},  # 白银有色：白银冶炼，被东财归工业金属
    # 天洋新材：主业胶膜（东财行业=塑料太泛），光模块胶是其真实交易身份
    # （8/25 用户拍板「属于光模块」）；光模块不是行业是概念，主流光模块票
    # 在东财挂通信设备——本表只改这一只的展示归属，不并通信设备
    "603330": {"industry": "光模块", "kind": "identity"},
    # 液冷服务器线（8/25 用户拍板汇通能源+同花顺概念页对照补全）：东财行业
    # 把一条液冷线打散在五个泛行业里，且东财 F10 概念漏标（汇通能源只标
    # 半导体/租售同权，同花顺标液冷服务器）——身份以同花顺概念+当日聚集为准
    "002837": {"industry": "液冷服务器", "kind": "identity"},  # 英维克：数据中心温控/液冷龙头（专用设备太泛）
    "603912": {"industry": "液冷服务器", "kind": "identity"},  # 佳力图：机房精密温控
    "002418": {"industry": "液冷服务器", "kind": "identity"},  # 康盛股份：制冷配件+液冷板（主业即制冷）
    "600605": {"industry": "液冷服务器", "kind": "theme", "since": "2026-08-25"},  # 汇通能源：商铺租赁壳+液冷跟随票
    "003018": {"industry": "液冷服务器", "kind": "theme", "since": "2026-08-25"},  # 金富科技：瓶盖主业+液冷快接头
    # 同宇新材：电子级树脂/CCL 上游材料，东财行业=电子化学品太泛，市场身份=
    # PCB概念（8/26 用户拍板「同宇新材是PCB概念」，当日被专精特新×2抢归属）
    "301630": {"industry": "PCB概念", "kind": "identity"},
    # 上海洗霸：水处理主业之外已投固态电池材料（科源固能 1 亿元产业化项目）与
    # 数据中心空液冷系统，8/24、8/26 涨停均为固态电池行情（财联社/东财Choice
    # 实锤），用户质询「是不是钠离子/锂电池/固态电池这些」→ 以固态电池为身份线
    "603200": {"industry": "固态电池", "kind": "identity"},
    # 金字火腿：主业火腿肉制品，但参股中晟微电子9.09%（800G/1.6T光模块电芯片
    # TIA/Driver，CPO光互联）+投银盾云算力，市场按CPO概念定价（财联社CPO专题
    # 常客）；东财F10全是食品标签、同花顺标CPO/AIDC——8/25 用户拍板「不是食品了」
    "002515": {"industry": "CPO", "kind": "theme", "since": "2026-08-25"},
    # 青山纸业：纸业主业壳，市场按 CPO 跟随定价（同金字火腿先例）；9/1 涨停
    # 被"乡村振兴"政策伞以 16 家聚集抢走归属（用户实锤「明明是CPO」）——
    # 2026-09-02 拍板身份 CPO（theme：跟随票 20 交易日过期回落）
    "600103": {"industry": "CPO", "kind": "theme", "since": "2026-09-02"},
    # 星网锐捷：主业即数据中心交换机/锐捷网络母体（CPO 交换机是真业务），
    # 通信设备行业标签太泛不表身份——identity 永续（同英维克先例）
    "002396": {"industry": "CPO", "kind": "identity"},
}

_trade_days_cache: list[str] | None = None
_trade_days_lock = threading.Lock()


def _ensure_trade_days() -> list[str] | None:
    """交易日历（SSE）缓存：过去60天~未来400天的开市日，ISO 升序。
    进程内只拉一次；失败返回 None——调用方按「无法判过期=保守保留」处理。"""
    global _trade_days_cache
    if _trade_days_cache is not None:
        return _trade_days_cache
    with _trade_days_lock:
        if _trade_days_cache is not None:
            return _trade_days_cache
        try:
            if _should_use_tushare("trade_cal"):
                cal = pro.trade_cal(
                    exchange="SSE",
                    start_date=(datetime.now() - timedelta(days=60)).strftime("%Y%m%d"),
                    end_date=(datetime.now() + timedelta(days=400)).strftime("%Y%m%d"),
                )
                days = []
                for _, row in cal.iterrows():
                    if int(row["is_open"]) == 1:
                        d = str(row["cal_date"])
                        days.append(f"{d[:4]}-{d[4:6]}-{d[6:]}")
                _trade_days_cache = sorted(days)
            else:
                today_compact = datetime.now(_CN_TZ).strftime("%Y%m%d")
                past = [
                    _format_date(d)
                    for d in free_market_sources.free_get_trade_dates(today_compact, limit=60)
                ]
                future = free_market_sources.free_get_weekday_dates_after(today_compact, 280)
                _trade_days_cache = sorted(set(past + future))
        except Exception:
            logger.exception("交易日历拉取失败，行情型覆盖暂不判过期（保守保留）")
            return None
    return _trade_days_cache


def _iso_date_str(value) -> str:
    """日期串归一：8 位紧凑(20260901) → ISO(2026-09-01)，其余原样返回。

    2026-09-02 实锤 P1：get_market_limit_pool 传给 cognitive_industry 的
    as_of 是紧凑格式，与覆盖表 since 的 ISO 做字典序比较时紧凑串永远排在
    所有 ISO 之后 → elapsed 巨大 → theme 类覆盖全部被误判过期（金字火腿
    /汇通能源/青山纸业的池内身份从未生效过）。归一在比较源头做，一处修
    全链路（cognitive_industry / active_stock_override_symbols 共用）。
    """
    s = str(value)
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return s


def _trading_days_between(start_iso: str, end_iso: str) -> int | None:
    """start（不含）到 end（含）之间隔了几个交易日。start>=end 返回 0；
    日历不可用返回 None（调用方保守处理）。入参接受 ISO 或 8 位紧凑。"""
    start_iso, end_iso = _iso_date_str(start_iso), _iso_date_str(end_iso)
    if start_iso >= end_iso:
        return 0
    days = _ensure_trade_days()
    if days is None:
        return None
    return bisect.bisect_right(days, end_iso) - bisect.bisect_right(days, start_iso)


def active_stock_override_symbols(as_of: str | None = None) -> set[str]:
    """当前生效的个股覆盖 symbol 集合（theme 过期排除），供涨停池富化保护。

    与 cognitive_industry 同一过期口径：identity 永续，theme 自 since 起
    N 个交易日后不再保护（回落行业后自然允许概念富化）。
    """
    symbols: set[str] = set()
    for sym, entry in _STOCK_INDUSTRY_OVERRIDES.items():
        if not isinstance(entry, dict):
            continue
        if entry.get("kind") == "theme":
            since = str(entry.get("since") or "")
            if since and as_of:
                elapsed = _trading_days_between(since, str(as_of))
                if elapsed is not None and elapsed >= THEME_OVERRIDE_TTL_TRADING_DAYS:
                    continue
        symbols.add(str(sym))
    return symbols


def cognitive_industry(symbol: str, hybk: str, as_of: str | None = None) -> str:
    """池数据行业认知名：截断名展开 → 剥Ⅱ/Ⅲ → 行业归并 → 个股覆盖（最高优先）。

    as_of=「截至哪天」：live 建档传当日（东财 hybk 现拉，过期即回落认知行业）、
    存档读取传存档日期（历史口径不回写——8/25 的金字火腿永远按当日的 CPO 读）。
    行情型（theme）覆盖自 since 起 20 个交易日自动过期；as_of 缺失或日历不可用
    时保守保留（宁过期慢，不错杀）。"""
    base = _expand_hybk_name(str(hybk or ""))
    if base.endswith(("Ⅱ", "Ⅲ")):
        base = base[:-1]
    base = _INDUSTRY_BOARD_MERGES.get(base, base)
    entry = _STOCK_INDUSTRY_OVERRIDES.get(str(symbol).split(".")[0])
    if not isinstance(entry, dict):
        return base
    if entry.get("kind") == "theme":
        since = str(entry.get("since") or "")
        if since and as_of:
            elapsed = _trading_days_between(since, str(as_of))
            if elapsed is not None and elapsed >= THEME_OVERRIDE_TTL_TRADING_DAYS:
                return base  # 行情型已过期：回落认知行业
    return str(entry.get("industry") or base)


def _should_enrich_live_limit_pool(
    requested_date_iso: str | None,
    trade_date: str,
    now: datetime | None = None,
) -> bool:
    """Only the current auction-ready trade session may supplement live quotes."""
    current = now or datetime.now(_CN_TZ)
    today = current.strftime("%Y%m%d")
    requested = _iso_to_tushare(requested_date_iso) if requested_date_iso else today
    return (
        requested == today
        and trade_date == today
        and current.strftime("%H%M") >= "0925"
        and current.strftime("%H%M") < "1500"
        and _is_open_trade_day(today)
    )


def get_market_limit_pool(
    date_iso: str | None = None,
    direction: str = "up",
    limit: int = 200,
) -> dict:
    """Return a normalized real limit-up or limit-down stock pool."""
    clean_direction = str(direction or "up").lower().strip()
    if clean_direction not in {"up", "down", "broken"}:
        raise ValueError("涨跌停方向无效")
    trade_date = resolve_live_trade_date(date_iso)
    raw = _get_eastmoney_limit_pool(trade_date, clean_direction)
    def streak_of(row: dict) -> int:
        value = row.get("lbc") if clean_direction == "up" else row.get("days")
        try:
            return max(1, int(value or 1))
        except (TypeError, ValueError):
            return 1

    rows = sorted(
        raw["pool"],
        key=lambda item: (-streak_of(item), -float(item.get("amount") or 0)),
    )
    all_stocks = []
    seen_pool_symbols = set()
    for row in rows:
        symbol = str(row.get("c") or "")
        if not symbol or symbol in seen_pool_symbols:
            continue
        seen_pool_symbols.add(symbol)
        market = int(row.get("m")) if row.get("m") is not None else None
        amount = _safe_float(row.get("amount"))
        sealed_amount = _safe_float(row.get("fund"))
        float_mv = _safe_float(row.get("ltsz"))
        price = _safe_float(row.get("p"))
        streak = streak_of(row)
        stats = row.get("zttj") if isinstance(row.get("zttj"), dict) else {}
        all_stocks.append({
            "symbol": symbol,
            "ts_code": _eastmoney_stock_ts_code(symbol, market),
            "name": str(row.get("n") or ""),
            "industry": cognitive_industry(symbol, str(row.get("hybk") or ""), trade_date),
            "price": round(price / 1000, 2) if price is not None else None,
            "pct_chg": _safe_float(row.get("zdp")),
            "amount_yi": round(amount / 1e8, 2) if amount is not None else None,
            "turnover_pct": _safe_float(row.get("hs")),
            "sealed_amount_yi": round(sealed_amount / 1e8, 2) if sealed_amount is not None else None,
            "float_mv_yi": round(float_mv / 1e8, 2) if float_mv is not None else None,
            "streak": streak,
            "limit_days": int(stats.get("days") or streak),
            "limit_count": int(stats.get("ct") or streak),
            "first_limit_time": _format_limit_pool_time(row.get("fbt")),
            "last_limit_time": _format_limit_pool_time(row.get("lbt")),
            "open_count": int(row.get("zbc") or row.get("oc") or 0),
            "board_type": _board_type(
                _format_limit_pool_time(row.get("fbt")),
                int(row.get("zbc") or row.get("oc") or 0),
            ),
        })
    # 盘中5分钟桶快照：只在当日 live 拉取时落库，失败不阻断行情返回
    try:
        import limit_pool_snapshots

        if limit_pool_snapshots.should_record(trade_date):
            limit_pool_snapshots.record_snapshot(
                _format_date(trade_date), clean_direction, all_stocks,
            )
    except Exception:
        logger.exception("limit_pool_snapshot_record_failed direction=%s date=%s", clean_direction, trade_date)
    # 最新交易日 live 池补批量快照；历史旧日 ulist 只反映最近时段、回填会
    # 错配，留空由前端隐藏。周末取上一交易日=终态定格，口径一致。
    # 主力净流入三池都补（炸板问「谁在卖」、跌停问「主力逃没逃」比连板问
    # 「谁在锁仓」更有决策价值）；开盘涨幅只对涨停池有意义（首封板形态信号），
    # broken/down 不补。闸门此前只开 up 是从开%时代继承的副作用（8/23 修正）
    if clean_direction in ("up", "broken", "down") and _should_enrich_live_limit_pool(date_iso, trade_date):
        try:
            quote_map = _live_quote_map(trade_date, clean_direction, all_stocks)
            for stock in all_stocks:
                snapshot = quote_map.get(stock["symbol"]) or {}
                if clean_direction == "up":
                    stock["open_pct"] = snapshot.get("open_pct")
                stock["main_net_yi"] = snapshot.get("main_net_yi")
        except Exception:
            logger.exception("limit_pool_live_quotes_failed date=%s direction=%s", trade_date, clean_direction)
    stocks = all_stocks[:limit]
    return {
        "trade_date": _format_date(trade_date),
        "direction": clean_direction,
        "total": len(all_stocks),
        "stocks": stocks,
        "source": "eastmoney_limit_pool",
    }


def _recent_trade_dates(trade_date: str, lookback: int) -> list[str]:
    if _should_use_tushare("trade_cal"):
        try:
            start_date = (
                datetime.strptime(trade_date, "%Y%m%d") - timedelta(days=max(20, lookback * 4))
            ).strftime("%Y%m%d")
            calendar = pro.trade_cal(
                exchange="SSE",
                start_date=start_date,
                end_date=trade_date,
                is_open="1",
                fields="cal_date",
            )
            values = sorted(str(value) for value in calendar["cal_date"].tolist()) if calendar is not None else []
            return [value for value in values if value <= trade_date][-lookback:]
        except TushareTokenRequiredError:
            pass
    dates = free_market_sources.free_get_trade_dates(trade_date, limit=max(lookback + 10, 60))
    return [d for d in dates if d <= trade_date][-lookback:]


def _get_fund_code_history(
    ts_code: str,
    start_date: str,
    end_date: str,
) -> pd.DataFrame:
    key = f"fund-code-history:{ts_code}:{start_date}:{end_date}"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    frame = pro.fund_daily(
        ts_code=ts_code,
        start_date=start_date,
        end_date=end_date,
        fields="ts_code,trade_date,open,high,low,close,pct_chg,amount",
    )
    if frame is None:
        frame = pd.DataFrame(columns=[
            "ts_code", "trade_date", "open", "high", "low", "close",
            "pct_chg", "amount",
        ])
    _cache_set(key, frame)
    return frame


def _compound_pct(values: list[float]) -> float:
    if not values:
        return 0.0
    return (math.prod(1 + float(value) / 100.0 for value in values) - 1) * 100


def _repair_price_metrics(frame: pd.DataFrame) -> dict | None:
    if frame is None or len(frame) < 60:
        return None
    ordered = frame.sort_values("trade_date").copy()
    for column in ("open", "high", "low", "close", "pct_chg", "amount"):
        ordered[column] = pd.to_numeric(ordered[column], errors="coerce")
    ordered.dropna(subset=["close", "pct_chg"], inplace=True)
    if len(ordered) < 60:
        return None
    closes = ordered["close"].astype(float).tolist()
    pct_values = ordered["pct_chg"].astype(float).tolist()
    latest = ordered.iloc[-1]

    def position(window: int) -> float:
        values = closes[-window:]
        low_value = min(values)
        high_value = max(values)
        return (
            (values[-1] - low_value) / (high_value - low_value) * 100
            if high_value > low_value else 50.0
        )

    window_120 = closes[-120:]
    window_20 = closes[-20:]
    high_120 = max(window_120)
    previous_amounts = ordered["amount"].dropna().astype(float).tolist()[-6:-1]
    previous_amount_avg = (
        sum(previous_amounts) / len(previous_amounts) if previous_amounts else 0
    )
    latest_amount = _safe_float(latest.get("amount")) or 0.0
    ma5 = sum(closes[-5:]) / 5
    ma10 = sum(closes[-10:]) / 10
    return {
        "history_days": len(ordered),
        "close": float(closes[-1]),
        "low": _safe_float(latest.get("low")) or float(closes[-1]),
        "today_pct": float(pct_values[-1]),
        "three_day_pct": _compound_pct(pct_values[-3:]),
        "five_day_pct": _compound_pct(pct_values[-5:]),
        "twenty_day_pct": _compound_pct(pct_values[-20:]),
        "position_60d": position(60),
        "position_120d": position(120),
        "position_20d": position(20),
        "drawdown_20d": (closes[-1] / max(window_20) - 1) * 100,
        "drawdown_120d": (closes[-1] / high_120 - 1) * 100,
        "ma5": ma5,
        "ma10": ma10,
        "above_ma5": closes[-1] >= ma5,
        "above_ma10": closes[-1] >= ma10,
        "positive_days_3": sum(value > 0 for value in pct_values[-3:]),
        "amount_yi": latest_amount / 100000.0,
        "amount_ratio": (
            latest_amount / previous_amount_avg if previous_amount_avg > 0 else None
        ),
    }


def _repair_price_backtest(frame: pd.DataFrame) -> dict:
    """Price/volume-only analogue; kept separate from the live full confirmation signal."""
    unavailable = {
        "sample_count": 0,
        "next_1d_median_pct": None,
        "next_3d_median_pct": None,
        "next_5d_median_pct": None,
        "win_rate_3d": None,
        "median_adverse_5d_pct": None,
        "period_start": None,
    }
    if frame is None or len(frame) < 130:
        return unavailable
    ordered = frame.sort_values("trade_date").copy()
    for column in ("low", "close", "pct_chg", "amount"):
        ordered[column] = pd.to_numeric(ordered[column], errors="coerce")
    ordered.dropna(subset=["low", "close", "pct_chg", "amount"], inplace=True)
    if len(ordered) < 130:
        return unavailable

    closes = ordered["close"].astype(float).tolist()
    lows = ordered["low"].astype(float).tolist()
    pcts = ordered["pct_chg"].astype(float).tolist()
    amounts = ordered["amount"].astype(float).tolist()
    next_1d = []
    next_3d = []
    next_5d = []
    adverse_5d = []
    last_signal_index = -10
    for index in range(119, len(closes) - 5):
        window_120 = closes[index - 119:index + 1]
        low_value = min(window_120)
        high_value = max(window_120)
        position_120 = (
            (closes[index] - low_value) / (high_value - low_value) * 100
            if high_value > low_value else 50.0
        )
        drawdown_120 = (closes[index] / high_value - 1) * 100
        amount_average = sum(amounts[index - 5:index]) / 5
        amount_ratio = amounts[index] / amount_average if amount_average > 0 else 0
        five_day_pct = _compound_pct(pcts[index - 4:index + 1])
        ma5 = sum(closes[index - 4:index + 1]) / 5
        if not (
            (position_120 <= 55 or drawdown_120 <= -10)
            and 0.8 <= pcts[index] < 6
            and five_day_pct < 10
            and closes[index] >= ma5
            and amount_ratio >= 0.85
            and index - last_signal_index >= 5
        ):
            continue
        base = closes[index]
        next_1d.append((closes[index + 1] / base - 1) * 100)
        next_3d.append((closes[index + 3] / base - 1) * 100)
        next_5d.append((closes[index + 5] / base - 1) * 100)
        adverse_5d.append((min(lows[index + 1:index + 6]) / base - 1) * 100)
        last_signal_index = index

    if not next_3d:
        return unavailable
    return {
        "sample_count": len(next_3d),
        "next_1d_median_pct": round(float(pd.Series(next_1d).median()), 2),
        "next_3d_median_pct": round(float(pd.Series(next_3d).median()), 2),
        "next_5d_median_pct": round(float(pd.Series(next_5d).median()), 2),
        "win_rate_3d": round(sum(value > 0 for value in next_3d) / len(next_3d) * 100, 1),
        "median_adverse_5d_pct": round(float(pd.Series(adverse_5d).median()), 2),
        "period_start": _format_date(str(ordered.iloc[0]["trade_date"])),
    }


def _classify_low_position_etf(
    metrics: dict,
    flow_3d_yi: float | None,
    sector_relative_pct: float | None,
    sector_up_ratio: float | None,
    large_order_net_yi: float | None,
) -> tuple[str, str, str]:
    today_pct = float(metrics["today_pct"])
    three_day_pct = float(metrics["three_day_pct"])
    five_day_pct = float(metrics["five_day_pct"])
    positive_days = int(metrics["positive_days_3"])
    above_ma5 = bool(metrics["above_ma5"])
    above_ma10 = bool(metrics["above_ma10"])
    breadth = sector_up_ratio if sector_up_ratio is not None else 0.0
    relative = sector_relative_pct if sector_relative_pct is not None else 0.0
    flow_supported = flow_3d_yi is not None and flow_3d_yi > 0
    active_supported = large_order_net_yi is not None and large_order_net_yi > 0

    if today_pct >= 6 or five_day_pct >= 10:
        if (flow_3d_yi is not None and flow_3d_yi < 0) or (
            large_order_net_yi is not None and large_order_net_yi < 0
        ):
            return "profit_taking", "冲高兑现", "短线涨幅已经扩张，但主动资金出现背离，不追一致。"
        return "profit_taking", "反弹扩张", "修复已进入加速段，等待首次分歧后的承接。"
    if (
        above_ma5 and above_ma10
        and three_day_pct > 0 and positive_days >= 2
        and relative > 0 and breadth >= 50
        and flow_supported and active_supported
    ):
        return "repair_confirmed", "修复确认", "价格、相对强弱、板块广度、大单与ETF份额连续共振。"
    if (
        today_pct >= 0.8 and above_ma5
        and relative > 0 and breadth >= 45
        and (flow_supported or active_supported)
    ):
        return "first_repair", "首次修复", "价格先转强并得到部分资金确认，下一交易日必须验证承接。"
    if (
        today_pct >= 0 or three_day_pct >= 0 or above_ma5
    ) and (flow_supported or active_supported or relative >= 0):
        return "stabilizing", "止跌试探", "下跌速度开始收敛，但资金与板块扩散尚未形成完整共振。"
    return "declining", "下跌中继", "价格仍弱于均线，板块广度或主动资金没有止跌确认。"


def _ensure_etf_representative_storage() -> None:
    conn = db_get_conn()
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS etf_representatives (
            sector     TEXT PRIMARY KEY,
            ts_code    TEXT NOT NULL,
            updated_at TEXT DEFAULT (datetime('now','localtime'))
        )
        """
    )
    conn.commit()
    conn.close()


def _load_etf_representatives() -> dict[str, str]:
    try:
        _ensure_etf_representative_storage()
        conn = db_get_conn()
        rows = conn.execute("SELECT sector, ts_code FROM etf_representatives").fetchall()
        conn.close()
        return {str(sector): str(ts_code) for sector, ts_code in rows}
    except Exception:
        return {}


def _save_etf_representatives(mapping: dict[str, str]) -> None:
    try:
        _ensure_etf_representative_storage()
        conn = db_get_conn()
        conn.executemany(
            """
            INSERT INTO etf_representatives (sector, ts_code, updated_at)
            VALUES (?, ?, datetime('now','localtime'))
            ON CONFLICT(sector) DO UPDATE SET
                ts_code=excluded.ts_code, updated_at=excluded.updated_at
            """,
            list(mapping.items()),
        )
        conn.commit()
        conn.close()
    except Exception as e:
        logger.warning("代表ETF选择持久化失败: %s", e)


def _select_sticky_representatives(latest: pd.DataFrame, trade_date: str = "") -> pd.DataFrame:
    """代表ETF带粘性：沿用既有代表，仅当新榜首成交额显著超出时才切换。

    避免同方向多只ETF成交额轮流第一导致代表漂移，进而让昨日信号复核
    与雷达账本落在不同产品上。粘性映射只随最新交易日更新（2026-09-18
    二轮审查）：历史日浏览重算的代表曾静默改写映射、把历史日信号补记
    进雷达账本。
    """
    top_by_sector = latest.drop_duplicates("sector", keep="first")
    amount_by_code = dict(zip(
        latest["ts_code"].astype(str), latest["amount"].astype(float),
    ))
    stored = _load_etf_representatives()
    chosen: dict[str, str] = {}
    for _, row in top_by_sector.iterrows():
        sector = str(row["sector"])
        top_code = str(row["ts_code"])
        stored_code = stored.get(sector)
        if (
            stored_code and stored_code != top_code
            and stored_code in amount_by_code
            and float(row["amount"]) <= amount_by_code[stored_code] * 1.5
        ):
            chosen[sector] = stored_code
        else:
            chosen[sector] = top_code
    if may_persist_trade_date(trade_date):
        _save_etf_representatives(chosen)
    chosen_codes = set(chosen.values())
    return latest[latest["ts_code"].astype(str).isin(chosen_codes)].copy()


def get_low_position_etfs(
    date_iso: str | None = None,
    limit: int = 24,
) -> dict:
    """Track low-position ETF repair from first trigger through next-day validation."""
    trade_date = resolve_trade_date(date_iso)
    clean_limit = max(10, min(40, int(limit)))
    key = f"low-position-etfs-v4:{trade_date}:{clean_limit}"
    cached = _cache_get(key)
    if cached is not None:
        return cached

    basic = _get_etf_list().copy()
    basic["sector"] = basic["name"].astype(str).map(_etf_sector)
    basic = basic[basic["sector"].notna()].copy()
    if basic.empty:
        raise ValueError("没有可用的行业主题ETF")

    latest_daily = _get_fund_daily_frame(trade_date)
    if latest_daily is None or len(latest_daily) == 0:
        raise ValueError("ETF最新行情暂不可用")
    latest = latest_daily[["ts_code", "amount"]].merge(
        basic[["ts_code", "name", "management", "sector"]],
        on="ts_code",
        how="inner",
    )
    latest["amount"] = pd.to_numeric(latest["amount"], errors="coerce").fillna(0)
    latest = latest[latest["amount"] >= 50000].sort_values("amount", ascending=False)
    representatives = _select_sticky_representatives(latest, trade_date)
    if representatives.empty:
        raise ValueError("没有满足流动性要求的行业主题ETF")

    history_start = "20200101"
    representative_codes = representatives["ts_code"].astype(str).tolist()
    with ThreadPoolExecutor(max_workers=min(6, len(representative_codes))) as executor:
        histories = list(executor.map(
            lambda code: _get_fund_code_history(code, history_start, trade_date),
            representative_codes,
        ))
    history_by_code = dict(zip(representative_codes, histories))

    trade_dates = _recent_trade_dates(trade_date, 7)
    if len(trade_dates) < 7:
        raise ValueError("交易日序列不足，无法验证ETF修复")
    flow_dates = trade_dates[-6:]
    flow_by_code_date: dict[tuple[str, str], float | None] = {}
    shares = {date: _get_fund_share_frame(date) for date in flow_dates}
    for previous_date, current_date in zip(flow_dates, flow_dates[1:]):
        previous_share = shares.get(previous_date)
        current_share = shares.get(current_date)
        current_daily = _get_fund_daily_frame(current_date)
        if any(frame is None or len(frame) == 0 for frame in (previous_share, current_share, current_daily)):
            continue
        merged = (
            current_share[["ts_code", "fd_share"]]
            .rename(columns={"fd_share": "current_share"})
            .merge(
                previous_share[["ts_code", "fd_share"]].rename(columns={"fd_share": "previous_share"}),
                on="ts_code",
            )
            .merge(current_daily[["ts_code", "close", "amount"]], on="ts_code")
        )
        merged = merged[
            merged["ts_code"].astype(str).isin(set(representative_codes))
        ].copy()
        for column in ("current_share", "previous_share", "close", "amount"):
            merged[column] = pd.to_numeric(merged[column], errors="coerce")
        merged["share_ratio"] = merged["current_share"] / merged["previous_share"]
        merged["flow_yi"] = (
            (merged["current_share"] - merged["previous_share"])
            * merged["close"] / 10000.0
        )
        merged["amount_yi"] = merged["amount"] / 100000.0
        merged["flow_anomaly"] = (
            (merged["previous_share"] <= 0)
            | (merged["share_ratio"] < 0.5)
            | (merged["share_ratio"] > 2.0)
            | (merged["flow_yi"].abs() > (merged["amount_yi"] * 8).clip(lower=50))
        )
        for _, row in merged.iterrows():
            code = str(row["ts_code"])
            flow_by_code_date[(code, current_date)] = (
                None if bool(row["flow_anomaly"]) or pd.isna(row["flow_yi"])
                else round(float(row["flow_yi"]), 2)
            )

    stock_dates = trade_dates[-3:]
    stocks = _get_stock_list()[["ts_code", "industry"]].copy()
    sectors = tuple(representatives["sector"].astype(str).unique())
    sector_codes = _sector_group_codes(stocks, sectors, trade_date)
    sector_market_by_date = {}
    active_flow_by_date = {}
    all_a_by_date = {}
    for previous_date, current_date in zip(stock_dates, stock_dates[1:]):
        previous_stock = _get_stock_daily_frame(previous_date)
        current_stock = _get_stock_daily_frame(current_date)
        direct_stats = _build_rotation_market_stats(current_stock, sector_codes)
        sector_market_by_date[current_date] = direct_stats
        active_flow_by_date[current_date] = _build_rotation_active_flow_stats(
            _get_stock_moneyflow_frame(current_date), current_stock, sector_codes
        )
        all_a_by_date[current_date] = _build_sector_market_stats(
            current_stock, previous_stock, stocks
        ).get("__all_a__", {})

    metadata = representatives.set_index("ts_code")
    rows = []
    current_date = trade_dates[-1]
    previous_date = trade_dates[-2]
    flow_value_dates = flow_dates[1:]
    for code in representative_codes:
        if code not in metadata.index:
            continue
        history = history_by_code.get(code)
        metrics = _repair_price_metrics(history)
        if metrics is None:
            continue
        if metrics["position_120d"] > 55 and metrics["drawdown_120d"] > -10:
            continue

        meta = metadata.loc[code]
        sector = str(meta.get("sector") or "")
        sector_stats = sector_market_by_date.get(current_date, {}).get(sector, {})
        active_stats = active_flow_by_date.get(current_date, {}).get(sector, {})
        all_a_pct = all_a_by_date.get(current_date, {}).get("sector_pct_chg")
        sector_pct = sector_stats.get("sector_pct_chg")
        sector_relative = (
            round(float(sector_pct) - float(all_a_pct), 2)
            if sector_pct is not None and all_a_pct is not None else None
        )
        sector_up_ratio = sector_stats.get("sector_up_ratio")
        large_order_net = active_stats.get("large_order_net_yi")
        large_order_ratio = active_stats.get("large_order_net_ratio")
        flow_sequence = [
            {
                "trade_date": _format_date(date),
                "flow_yi": flow_by_code_date.get((code, date)),
            }
            for date in flow_value_dates
        ]
        flow_values = [item["flow_yi"] for item in flow_sequence]
        recent_flow_values = flow_values[-3:]
        flow_3d = (
            round(sum(float(value) for value in recent_flow_values), 2)
            if all(value is not None for value in recent_flow_values) else None
        )
        valid_flow_values = [float(value) for value in flow_values if value is not None]
        flow_5d = round(sum(valid_flow_values), 2) if valid_flow_values else None
        stage, conclusion, reason = _classify_low_position_etf(
            metrics,
            flow_3d,
            sector_relative,
            sector_up_ratio,
            large_order_net,
        )
        backtest = _repair_price_backtest(history)

        previous_metrics = _repair_price_metrics(
            history[history["trade_date"].astype(str) < trade_date]
        )
        previous_stage = None
        previous_label = None
        validation_state = "none"
        validation_label = "无待验证信号"
        if previous_metrics is not None:
            previous_sector_stats = sector_market_by_date.get(previous_date, {}).get(sector, {})
            previous_active = active_flow_by_date.get(previous_date, {}).get(sector, {})
            previous_all_a = all_a_by_date.get(previous_date, {}).get("sector_pct_chg")
            previous_sector_pct = previous_sector_stats.get("sector_pct_chg")
            previous_relative = (
                round(float(previous_sector_pct) - float(previous_all_a), 2)
                if previous_sector_pct is not None and previous_all_a is not None else None
            )
            previous_flow_values = flow_values[-4:-1]
            previous_flow_3d = (
                round(sum(float(value) for value in previous_flow_values), 2)
                if len(previous_flow_values) == 3
                and all(value is not None for value in previous_flow_values) else None
            )
            previous_stage, previous_label, _ = _classify_low_position_etf(
                previous_metrics,
                previous_flow_3d,
                previous_relative,
                previous_sector_stats.get("sector_up_ratio"),
                previous_active.get("large_order_net_yi"),
            )
            if previous_stage in ("first_repair", "repair_confirmed"):
                held_trigger_low = metrics["low"] >= previous_metrics["low"] * 0.995
                if (
                    held_trigger_low
                    and stage not in ("declining", "profit_taking")
                    and (metrics["today_pct"] >= 0 or (sector_relative or 0) >= 0)
                ):
                    validation_state = "passed"
                    validation_label = "承接通过"
                elif metrics["low"] < previous_metrics["low"] * 0.99 or stage == "declining":
                    validation_state = "failed"
                    validation_label = "验证失败"
                else:
                    validation_state = "pending"
                    validation_label = "继续验证"

        if validation_state == "failed":
            queue = "failed"
            conclusion = "验证失败"
            reason = "昨日修复信号未守住触发结构，先移出进攻观察。"
        elif validation_state == "passed":
            queue = "verified"
            conclusion = "承接通过"
            reason = "昨日修复信号守住触发结构，且今日相对强弱没有转弱。"
        elif stage == "repair_confirmed":
            queue = "confirmed"
        elif stage == "first_repair":
            queue = "new_trigger"
        elif stage == "profit_taking":
            queue = "extended"
        else:
            queue = "waiting"

        # TODO(契约值待统一, 2026-10-15 联审): role 的 "防守" 是前后端比较用的
        # API 契约值（decision_engine._resolve_camp 与前端 shared.ts 同串比较），
        # 展示层已改「价值侧」；待盘中阵营词汇专项统一时一并改为 "价值侧" 并同步两处比较。
        role = (
            "科技" if sector in _TECHNOLOGY_FLOW_SECTORS
            else "防守" if sector in _DEFENSE_FLOW_SECTORS
            else "其他"
        )
        rows.append({
            "ts_code": code,
            "name": str(meta.get("name") or ""),
            "sector": sector,
            "role": role,
            "manager": _short_manager(str(meta.get("management") or "")),
            "close": round(metrics["close"], 3),
            "today_pct": round(metrics["today_pct"], 2),
            "three_day_pct": round(metrics["three_day_pct"], 2),
            "five_day_pct": round(metrics["five_day_pct"], 2),
            "twenty_day_pct": round(metrics["twenty_day_pct"], 2),
            "position_20d": round(metrics["position_20d"], 1),
            "drawdown_20d": round(metrics["drawdown_20d"], 2),
            "position_60d": round(metrics["position_60d"], 1),
            "position_120d": round(metrics["position_120d"], 1),
            "drawdown_120d": round(metrics["drawdown_120d"], 2),
            "history_days": int(metrics["history_days"]),
            "above_ma5": bool(metrics["above_ma5"]),
            "above_ma10": bool(metrics["above_ma10"]),
            "amount_yi": round(metrics["amount_yi"], 2),
            "amount_ratio": (
                round(metrics["amount_ratio"], 2)
                if metrics["amount_ratio"] is not None else None
            ),
            "flow_5d_yi": flow_5d,
            "flow_3d_yi": flow_3d,
            "flow_sequence_5d": flow_sequence,
            "positive_days_3": int(metrics["positive_days_3"]),
            "sector_pct": sector_pct,
            "sector_relative_pct": sector_relative,
            "sector_up_ratio": sector_up_ratio,
            "large_order_net_yi": large_order_net,
            "large_order_net_ratio": large_order_ratio,
            "stage": stage,
            "stage_label": {
                "declining": "下跌中继",
                "stabilizing": "止跌试探",
                "first_repair": "首次修复",
                "repair_confirmed": "修复确认",
                "profit_taking": "冲高兑现",
            }[stage],
            "queue": queue,
            "conclusion": conclusion,
            "reason": reason,
            "previous_stage": previous_stage,
            "previous_stage_label": previous_label,
            "validation_state": validation_state,
            "validation_label": validation_label,
            "price_pattern_backtest": backtest,
        })

    queue_rank = {
        "verified": 0,
        "confirmed": 1,
        "new_trigger": 2,
        "waiting": 3,
        "failed": 4,
        "extended": 5,
    }
    rows.sort(key=lambda item: (
        queue_rank.get(item["queue"], 9),
        -(item["sector_relative_pct"] or -99),
        -(item["flow_3d_yi"] or 0),
        -item["amount_yi"],
    ))
    selected = rows[:clean_limit]
    try:
        import radar_ledger
        live_stats = radar_ledger.sector_live_stats()
    except Exception as e:
        logger.warning("雷达账本战绩读取失败: %s", e)
        live_stats = {}
    for item in selected:
        item["live_signal_history"] = live_stats.get(item["sector"])
    result = {
        "trade_date": _format_date(trade_date),
        "source": "tushare_fund_daily_share_stock_daily_and_moneyflow",
        "source_label": "Tushare ETF行情、份额、板块广度与大单主动净额",
        "method": "固定流动性代表ETF；使用60/120日位置、均线结构、近3日份额序列、全A相对强弱、板块上涨家数和大单主动净额判定，并复核昨日触发信号",
        "backtest_method": "2020年至今同ETF低位首阳、站上MA5且量能不低于近5日均值的价格结构样本；不包含历史ETF份额、板块广度和大单条件，不参与当前信号判定",
        "notes": [
            "低位只提供赔率，不提供买点。",
            "首次修复必须在下一交易日复核触发结构，不能直接判定反转。",
            "代表ETF带粘性：沿用既有代表，新榜首成交额超出50%才切换，避免验证对象漂移。",
            "未取得完整份额序列时，不把ETF资金作为确认依据。",
            "新触发信号自动写入雷达账本并每日自动评估，不再依赖手动刷新。",
        ],
        "verified_count": sum(item["queue"] == "verified" for item in selected),
        "new_trigger_count": sum(item["queue"] == "new_trigger" for item in selected),
        "confirmed_count": sum(item["queue"] == "confirmed" for item in selected),
        "pending_count": sum(item["validation_state"] == "pending" for item in selected),
        "failed_count": sum(item["queue"] == "failed" for item in selected),
        "declining_count": sum(item["stage"] == "declining" for item in selected),
        "items": selected,
    }
    try:
        import radar_ledger
        # 全局写闸（2026-09-18 二轮审查）：历史日浏览不得把旧信号补记进
        # 雷达账本——signal_date=历史日 的直插曾无任何日期闸
        if may_persist_trade_date(result["trade_date"]):
            radar_ledger.record_fresh_signals(selected, result["trade_date"])
            radar_ledger.schedule_daily_evaluation_refresh()
    except Exception as e:
        logger.warning("低位修复雷达信号自动落账失败: %s", e)
    _cache_set(key, result)
    return result


_BOARD_FOCUS_KEYWORDS = (
    "PCB", "CPO", "光伏", "煤炭", "半导体", "芯片", "光通信", "铜缆",
    "液冷", "存储", "机器人", "稀土", "锂电", "消费电子",
)

_BOARD_NOISE_KEYWORDS = (
    "基金重仓", "科技风格", "百元股", "大盘成长", "机构重仓", "沪股通", "深股通",
    "融资融券", "中字头",
)


def _market_board_display_key(name: str) -> str:
    return str(name or "").strip().rstrip("ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ")


def _market_board_names_related(child_key: str, parent_key: str) -> bool:
    if len(parent_key) < 2 or child_key == parent_key:
        return False
    if child_key.endswith(parent_key):
        return True
    return len(parent_key) >= 3 and child_key.startswith(parent_key)


def _market_board_family_key(name: str, display_keys: set[str]) -> str:
    display_key = _market_board_display_key(name)
    if any(_market_board_names_related(key, display_key) for key in display_keys):
        return display_key
    parent_keys = [
        key for key in display_keys
        if _market_board_names_related(display_key, key)
    ]
    if parent_keys:
        return max(parent_keys, key=len)
    return display_key


def _market_board_strength_key(item: dict) -> tuple[float, float]:
    return (
        float(item.get("pct_chg") or -999),
        float(item.get("amount_yi") or -999),
    )


def _market_board_merge_payload(item: dict) -> dict:
    return {
        "code": item.get("code"),
        "name": item.get("name"),
        "kind": item.get("kind"),
        "pct_chg": item.get("pct_chg"),
        "amount_yi": item.get("amount_yi"),
        "turnover_pct": item.get("turnover_pct"),
    }


def _eastmoney_board_rows(kind: str, sort_fid: str = "f3") -> list[dict]:
    """Fetch Eastmoney concept/industry boards across all pages.

    sort_fid 是分页排序字段：默认 f3（涨幅降序，热门榜消费方依赖该顺序）；
    要完备宇宙的消费方（盯单 board_index）必须传 f12（板块代码，日内稳定）——
    f3 随行情实时重排，跨页请求间隙排名换位会让边界板块两页都漏采，
    2026-09-21 实锤：行业池扩到496板块5页后每轮漏1-6个且逐轮漂移。

    主机轮询（2026-10-08 断供补）：原硬编码 push2delay 单主机，东财对
    urllib 的掐连接按主机独立发生（10-08 整晨 push2delay 挂、push2 时通）——
    每页失败换下一主机重试，全部主机挂才认断供（上层 THS 兜底接管）。
    """
    market_type = 3 if kind == "concept" else 2
    hosts = emhttp.PUSH2_HOSTS
    boards = []
    for page in range(1, 8):
        payload = None
        last_error: Exception | None = None
        for host in hosts:
            try:
                payload = emhttp.get_json(
                    f"{host}/api/qt/clist/get",
                    params={
                        "pn": page,
                        "pz": 100,
                        "po": 1,
                        "np": 1,
                        "ut": "7eea3edcaed734bea9cbfc24409ed989",
                        "fltt": 2,
                        "invt": 2,
                        "fid": sort_fid,
                        "fs": f"m:90+t:{market_type}",
                        "fields": "f12,f14,f2,f3,f4,f5,f6,f7,f8,f62,f100",
                    },
                    timeout=12,
                )
                break
            except Exception as exc:  # noqa: BLE001 - 换主机重试
                last_error = exc
        if payload is None:
            raise last_error or RuntimeError(f"clist 全主机断供: {kind} page={page}")
        data = payload.get("data")
        rows = data.get("diff") if isinstance(data, dict) else None
        if not isinstance(rows, list) or not rows:
            break
        for row in rows:
            code = str(row.get("f12") or "")
            name = str(row.get("f14") or "")
            if not code or not name:
                continue
            amount = _safe_float(row.get("f6"))
            fund = _safe_float(row.get("f62"))
            boards.append({
                "code": code,
                "name": name,
                "kind": kind,
                "pct_chg": _safe_float(row.get("f3")),
                "amount_yi": round(amount / 1e8, 2) if amount is not None else None,
                "fund_yi": round(fund / 1e8, 2) if fund is not None else None,
                "turnover_pct": _safe_float(row.get("f8")),
                "is_focus": any(keyword.upper() in name.upper() for keyword in _BOARD_FOCUS_KEYWORDS),
            })
        total = int(data.get("total") or len(boards))
        if page * 100 >= total:
            break
    return boards


def _open_db_conn():
    """统一打开 SQLite 连接并确保真实 sqlite3.Connection 退出即 close，同时兼容测试的 contextmanager mock。"""
    import sqlite3
    from contextlib import closing, contextmanager

    @contextmanager
    def _cm():
        obj = db_get_conn()
        if isinstance(obj, sqlite3.Connection):
            with closing(obj) as conn:
                yield conn
        else:
            with obj as conn:
                yield conn

    return _cm()


def _market_boards_from_radar_archive() -> dict:
    """Read the latest ready sector-radar close payload as a board-list fallback.

    Eastmoney's live board list is a name/code universe plus quotes; when it is
    disconnected, the radar close archive still has the decision-relevant board
    code/name/kind, pct, amount and fund fields.  This is intentionally an
    explicit degraded source rather than an API 500.
    """
    with _open_db_conn() as conn:
        rows = conn.execute(
            "SELECT trade_date, payload FROM sector_radar_history "
            "WHERE snapshot_key='close' AND status='ready' "
            "ORDER BY trade_date DESC, captured_at DESC, id DESC LIMIT 12"
        ).fetchall()
    for row in rows:
        try:
            payload = json.loads(str(row["payload"] or "{}"))
            items = payload.get("items") or []
        except (TypeError, ValueError):
            continue
        boards = []
        for item in items:
            code = str(item.get("board_code") or "").upper().strip()
            name = str(item.get("board_name") or item.get("sector") or "").strip()
            if not code.startswith("BK") or not name:
                continue
            boards.append({
                "code": code,
                "name": name,
                "kind": str(item.get("board_kind") or "industry"),
                "pct_chg": _safe_float(item.get("pct_chg")),
                "amount_yi": _safe_float(item.get("amount_yi")),
                "fund_yi": _safe_float(item.get("today_net_yi")),
                "turnover_pct": _safe_float(item.get("turnover_pct")),
                "is_focus": any(
                    keyword.upper() in name.upper()
                    for keyword in _BOARD_FOCUS_KEYWORDS
                ),
                "data_basis": "sector_radar_history",
            })
        if boards:
            return {"trade_date": str(row["trade_date"] or ""), "boards": boards}
    return {"trade_date": "", "boards": []}


_MARKET_BOARDS_CACHE_KEY = "eastmoney-market-boards-v2"
_MARKET_BOARDS_FALLBACK_TTL_S = 300.0


def get_market_boards() -> dict:
    """Return hot detailed boards plus guaranteed high-interest themes.

    原始板块列表走缓存；连续在榜天数（雷达收盘快照比对）与同花顺口径显示名
    随日期变化，每次现算合并，不写入缓存。东财名单断供时回落最近 ready 雷达
    收盘档，保留 code 供成分股下钻，并显式标出降级源与档案日；降级结果按
    300s 短缓存复用，避免断供期每次刷新重扫 66 天快照与刷屏日志。
    """
    import sector_alias

    source = "eastmoney_board_snapshot"
    source_trade_date: str | None = None
    streaks: dict[str, int] | None = None
    cached_boards = _cache_get(_MARKET_BOARDS_CACHE_KEY)
    if isinstance(cached_boards, dict) and cached_boards.get("__fallback__"):
        raw = list(cached_boards.get("raw") or [])
        source = str(cached_boards.get("source") or "sector_radar_history_fallback")
        source_trade_date = cached_boards.get("source_trade_date")
        streaks = dict(cached_boards.get("streaks") or {})
    else:
        try:
            raw = _market_boards_raw()
        except Exception:
            logger.warning("market_boards_eastmoney_down_radar_fallback", exc_info=True)
            raw = []
        if not raw:
            archive = _market_boards_from_radar_archive()
            raw = [
                {"data_basis": "sector_radar_history", **board}
                for board in archive["boards"]
            ]
            source = "sector_radar_history_fallback"
            source_trade_date = archive["trade_date"] or None
            if raw:
                streaks = _board_hot_streaks()
                _cache_set(
                    _MARKET_BOARDS_CACHE_KEY,
                    {
                        "__fallback__": True,
                        "raw": raw,
                        "source": source,
                        "source_trade_date": source_trade_date,
                        "streaks": streaks,
                    },
                    ttl=_MARKET_BOARDS_FALLBACK_TTL_S,
                )
    if not raw:
        raise RuntimeError("细分板块源均不可用")

    if streaks is None:
        streaks = _board_hot_streaks()
    name_map = sector_alias.display_names([str(board.get("name") or "") for board in raw])
    boards = []
    for board in raw:
        name = str(board.get("name") or "")
        boards.append({
            **board,
            "sector_display": name_map.get(name) or name,
            "hot_streak_days": streaks.get(name),
        })
    return {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "source": source,
        "source_trade_date": source_trade_date,
        "boards": boards,
    }


def _board_hot_streaks(top_n: int = 20) -> dict[str, int]:
    """雷达收盘快照跨日比对：连续位居板块涨幅榜前N的天数（截至最近一份快照）。"""
    try:
        import sector_history

        snaps = sector_history.list_sector_close_snapshots()
    except Exception:
        return {}
    streaks: dict[str, int] = {}
    for snap in reversed(snaps):
        items = snap.get("items") or []
        ranked = sorted(
            (item for item in items if item.get("pct_chg") is not None),
            key=lambda item: float(item["pct_chg"]),
            reverse=True,
        )[:top_n]
        names = {
            str(item.get("board_name") or item.get("sector") or "").strip()
            for item in ranked
        }
        names.discard("")
        if not names:
            continue
        if not streaks:
            streaks = {name: 1 for name in names}
            continue
        for name in list(streaks):
            if name not in names:
                del streaks[name]
            else:
                streaks[name] += 1
    return streaks


def _market_boards_raw() -> list[dict]:
    key = _MARKET_BOARDS_CACHE_KEY
    cached = _cache_get(key)
    if isinstance(cached, list):
        return cached
    with ThreadPoolExecutor(max_workers=2) as executor:
        concept_future = executor.submit(_eastmoney_board_rows, "concept")
        industry_future = executor.submit(_eastmoney_board_rows, "industry")
        all_boards = [*concept_future.result(), *industry_future.result()]

    all_boards = [
        item for item in all_boards
        if not any(keyword in str(item.get("name") or "") for keyword in _BOARD_NOISE_KEYWORDS)
    ]

    all_boards.sort(key=_market_board_strength_key, reverse=True)
    display_keys = {_market_board_display_key(str(item.get("name") or "")) for item in all_boards}
    candidates_by_code = {
        item["code"]: item
        for item in [*all_boards[:60], *(row for row in all_boards if row["is_focus"])]
    }
    groups: dict[str, list[dict]] = {}
    for item in candidates_by_code.values():
        name = str(item.get("name") or "").strip()
        family_key = _market_board_family_key(name, display_keys)
        groups.setdefault(family_key, []).append(item)

    selected = []
    for family_key, members in groups.items():
        members.sort(key=_market_board_strength_key, reverse=True)
        representative = {**members[0]}
        merged_boards = [_market_board_merge_payload(item) for item in members[1:]]
        representative["family_key"] = family_key
        representative["merged_count"] = len(merged_boards)
        representative["merged_boards"] = merged_boards
        representative["data_basis"] = "representative_board"
        selected.append(representative)
    selected.sort(key=_market_board_strength_key, reverse=True)
    _cache_set(key, selected)
    return selected


def _eastmoney_stock_ts_code(symbol: str, market: int | None) -> str:
    if symbol.startswith(("4", "8", "92")):
        return f"{symbol}.BJ"
    return f"{symbol}.SH" if market == 1 or symbol.startswith(("5", "6", "9")) else f"{symbol}.SZ"


def get_daily_pct_map(td: str) -> dict[str, float]:
    """一个交易日的全市场涨跌幅映射（ts_code → pct_chg），供个股验收批量取价。

    复用 market overview 的日线帧缓存；未命中时单独拉一次日线并自缓存。
    """
    frame = _cache_get(f"stock-daily-frame:{td}")
    if frame is None:
        if _should_use_tushare("daily"):
            frame = pro.daily(trade_date=td, fields="ts_code,trade_date,close,pct_chg,amount")
        else:
            frame = free_market_sources.free_get_stock_daily_frame(td)
        if frame is None or len(frame) == 0:
            return {}
        _cache_set(f"stock-daily-frame:{td}", frame)
    valid = frame.dropna(subset=["pct_chg"])
    return dict(zip(valid["ts_code"].astype(str), valid["pct_chg"].astype(float)))


def get_daily_close_map(td: str) -> dict[str, float]:
    """一个交易日的全市场收盘价映射（ts_code → close），供复盘池持仓破位检测批量取价。

    与 get_daily_pct_map 共用同一份日线帧缓存。
    """
    frame = _cache_get(f"stock-daily-frame:{td}")
    if frame is None or "close" not in getattr(frame, "columns", ()):
        if _should_use_tushare("daily"):
            frame = pro.daily(trade_date=td, fields="ts_code,trade_date,close,pct_chg,amount")
        else:
            frame = free_market_sources.free_get_stock_daily_frame(td)
        if frame is None or len(frame) == 0:
            return {}
        _cache_set(f"stock-daily-frame:{td}", frame)
    valid = frame.dropna(subset=["close"])
    return dict(zip(valid["ts_code"].astype(str), valid["close"].astype(float)))


# 北交所个股常挂在沪深行业/概念板块名下（如 920181 赛英电子），涨跌幅与流动性
# 结构和沪深差异大，板块决策视图的成分榜单不展示，与个股级资金聚合口径一致。
_BEIJING_EXCHANGE_CODE_PREFIXES = ("43", "83", "87", "88", "92")


def _is_beijing_exchange_code(code: str) -> bool:
    return str(code).startswith(_BEIJING_EXCHANGE_CODE_PREFIXES)


def _market_board_stocks_from_archive(board_code: str, limit: int) -> dict:
    """Build a degraded board-stock list from archived constituents + Tencent quotes."""
    today_compact = datetime.now(_CN_TZ).strftime("%Y%m%d")
    with _open_db_conn() as conn:
        row = conn.execute(
            "SELECT trade_date, codes_json FROM board_constituents_archive "
            "WHERE board_code=? AND trade_date<=? "
            "ORDER BY trade_date DESC LIMIT 1",
            (board_code, today_compact),
        ).fetchone()
    if row is None:
        raise RuntimeError(f"板块成分无档: {board_code}")
    codes = [
        str(code) for code in json.loads(str(row["codes_json"] or "[]"))
        if len(str(code)) == 6 and str(code).isdigit()
        and not _is_beijing_exchange_code(str(code))
    ]
    if not codes:
        raise RuntimeError(f"板块成分空档: {board_code}")

    import watchlist_monitor

    quotes = watchlist_monitor._batch_quotes_tencent(
        codes[:max(limit * 4, 60)]
    )
    ranked = sorted(
        (quote for quote in quotes.values() if isinstance(quote.get("f3"), (int, float))),
        key=lambda quote: -float(quote["f3"]),
    )
    stocks = []
    for quote in ranked[:limit]:
        symbol = str(quote.get("f12") or "")
        amount = _safe_float(quote.get("f6"))
        stocks.append({
            "symbol": symbol,
            "ts_code": _eastmoney_stock_ts_code(symbol, None),
            "name": str(quote.get("f14") or symbol),
            "industry": "",
            "price": _safe_float(quote.get("f2")),
            "pct_chg": _safe_float(quote.get("f3")),
            "amount_yi": round(amount / 1e8, 2) if amount is not None else None,
            "turnover_pct": None,
            "vol_multiple": _safe_float(quote.get("f10")),
        })
    return {
        "board_code": board_code,
        "total": len(codes),
        "source": "constituents_archive+tencent",
        "source_trade_date": str(row["trade_date"] or ""),
        "stocks": stocks,
    }


def get_market_board_stocks(board_code: str, limit: int = 12) -> dict:
    """Return leading stocks for one Eastmoney detailed board, with vol multiple.

    量比口径：当日总量（东财实时 f5，手）÷ 前5个交易日均量（Tushare 日线 vol）。
    与个股复盘 K 线的倍量柱同口径，≥2 视为倍量。
    """
    import sector_alias

    clean_code = str(board_code or "").upper().strip()
    if not clean_code.startswith("BK"):
        raise ValueError("板块代码无效")
    key = f"eastmoney-board-stocks-v2:{clean_code}:{limit}"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    page_size = 100 if limit > 25 else max(20, min(100, limit * 4))
    rows: list[dict] = []
    seen = set()
    total = 0
    try:
        import market_sources

        if market_sources.clist_blocked():
            # 东财 clist 共享熔断冷却中：不发请求续封，直接走归档兜底（2026-11-23）
            raise RuntimeError("eastmoney clist cooldown")
        for page in range(1, 6):
            query = urlencode({
                "pn": page,
                "pz": page_size,
                "po": 1,
                "np": 1,
                "ut": "7eea3edcaed734bea9cbfc24409ed989",
                "fltt": 2,
                "invt": 2,
                "fid": "f3",
                "fs": f"b:{clean_code}",
                "fields": "f12,f14,f2,f3,f4,f5,f6,f7,f8,f10,f13,f100",
            })
            query = query.replace(f"fs=b%3A{clean_code}", f"fs=b:{clean_code}")
            request = Request(
                f"https://push2delay.eastmoney.com/api/qt/clist/get?{query}",
                headers={
                    "User-Agent": "Mozilla/5.0",
                    "Referer": "https://quote.eastmoney.com/",
                },
            )
            with urlopen(request, timeout=12) as response:
                payload = json.load(response)
            data = payload.get("data") if isinstance(payload, dict) else None
            page_rows = data.get("diff") if isinstance(data, dict) else None
            if not isinstance(page_rows, list) or not page_rows:
                break
            total = int(data.get("total") or 0) if isinstance(data, dict) else 0
            for row in page_rows:
                symbol = str(row.get("f12") or "")
                if symbol and symbol not in seen:
                    seen.add(symbol)
                    rows.append(row)
            if len(rows) >= limit or len(rows) >= total or len(page_rows) < page_size:
                break
    except Exception:
        logger.warning("market_board_stocks_eastmoney_down_archive_fallback board=%s", clean_code, exc_info=True)
        fallback = _market_board_stocks_from_archive(clean_code, limit)
        _cache_set(key, fallback, ttl=300)
        return fallback
    if not rows:
        fallback = _market_board_stocks_from_archive(clean_code, limit)
        _cache_set(key, fallback, ttl=300)
        return fallback
    stocks = []
    for row in rows:
        symbol = str(row.get("f12") or "")
        if not symbol or _is_beijing_exchange_code(symbol):
            continue
        if len(stocks) >= limit:
            break
        amount = _safe_float(row.get("f6"))
        market = int(row.get("f13")) if row.get("f13") is not None else None
        stocks.append({
            "symbol": symbol,
            "ts_code": _eastmoney_stock_ts_code(symbol, market),
            "name": str(row.get("f14") or ""),
            "industry": str(row.get("f100") or ""),
            "price": _safe_float(row.get("f2")),
            "pct_chg": _safe_float(row.get("f3")),
            "amount_yi": round(amount / 1e8, 2) if amount is not None else None,
            "turnover_pct": _safe_float(row.get("f8")),
            "today_vol": _safe_float(row.get("f5")),
        })
    stocks = _attach_vol_multiple(stocks)
    industry_map = sector_alias.display_names([stock["industry"] for stock in stocks])
    for stock in stocks:
        stock["industry_display"] = industry_map.get(stock["industry"]) or stock["industry"]
    result = {
        "board_code": clean_code,
        "total": total or len(stocks),
        "source": "eastmoney_board_snapshot",
        "stocks": stocks,
    }
    _cache_set(key, result)
    return result


def _attach_vol_multiple(stocks: list[dict]) -> list[dict]:
    """给成分股附量比（当日量/前5日均量）；历史帧缺数时留空。"""
    if not stocks:
        return stocks
    try:
        trade_date = resolve_trade_date(None)
        recent = _get_recent_trade_dates(trade_date, 9)
        frames = [
            (date, _get_stock_daily_frame(date))
            for date in recent[:-1]
        ]
        history = [frame for _, frame in frames if frame is not None and len(frame) > 0][-5:]
        if not history:
            return stocks
        codes = [stock["ts_code"] for stock in stocks]
        vol_frames = []
        for frame in history:
            if "vol" not in frame.columns:
                continue
            vol = frame[frame["ts_code"].isin(codes)][["ts_code", "vol"]].copy()
            vol["vol"] = pd.to_numeric(vol["vol"], errors="coerce")
            vol_frames.append(vol.set_index("ts_code")["vol"])
        if not vol_frames:
            return stocks
        combined = pd.concat(vol_frames, axis=1)
        ma5 = combined.mean(axis=1)
        for stock in stocks:
            base = float(ma5.get(stock["ts_code"]) or 0)
            today = stock.get("today_vol")
            if base > 0 and today is not None and today > 0:
                stock["vol_multiple"] = round(float(today) / base, 2)
            else:
                stock["vol_multiple"] = None
    except Exception:
        for stock in stocks:
            stock.setdefault("vol_multiple", None)
    return stocks


def _classify_short_term_relay(
    *, highest_board: int, multi_board_count: int, promotion_rate: float,
    next_day_premium_pct: float | None, limit_down: int,
) -> tuple[str, str]:
    if limit_down > 40 or (next_day_premium_pct is not None and next_day_premium_pct < -2):
        return "retreat", "接力退潮"
    if highest_board >= 4 and (promotion_rate < 15 or multi_board_count < 5):
        return "clustered", "局部抱团"
    if (
        promotion_rate >= 20 and (next_day_premium_pct or 0) > 0
        and multi_board_count >= 5 and limit_down <= 20
    ):
        return "strengthening", "接力增强"
    if promotion_rate >= 12 and (next_day_premium_pct or 0) >= 0 and limit_down <= 30:
        return "repairing", "修复观察"
    return "weak", "接力偏弱"


# 跌停池样本不足时，比率类信号（续板率/次日反馈）极易被 1 只票放大成"极端"，
# 只有绝对数量 current_count > 50 才是真正的全面扩散。
_MIN_LIMIT_DOWN_SAMPLE = 5


def _classify_limit_down_transmission(
    *, highest_streak: int, multi_count: int, continuation_rate: float | None,
    next_day_feedback_pct: float | None, current_count: int, previous_count: int,
    continuation_sample: int = 0, feedback_sample: int = 0,
) -> tuple[str, str]:
    if (continuation_sample or 0) < _MIN_LIMIT_DOWN_SAMPLE:
        continuation_rate = None
    if (feedback_sample or 0) < _MIN_LIMIT_DOWN_SAMPLE:
        next_day_feedback_pct = None
    if (
        current_count > 50
        or (continuation_rate is not None and continuation_rate >= 50)
        or (next_day_feedback_pct is not None and next_day_feedback_pct <= -5)
    ):
        return "extreme_spread", "极端扩散"
    if (
        current_count < previous_count
        and (continuation_rate or 0) < 20
        and (next_day_feedback_pct or 0) > 0
        and multi_count <= 3
    ):
        return "converging", "风险收敛"
    if (
        current_count < previous_count
        and current_count <= previous_count * 0.5
        and (continuation_rate or 0) < 20
        and (next_day_feedback_pct is not None and next_day_feedback_pct <= -2)
    ):
        # 数量已腰斩但昨日跌停股仍在下跌：这是「跌停效应延续」，不是「扩散」。
        # 用独立状态表达，避免与 KPI 卡的数量口径说反。
        return "converging_negative", "数量收敛·反馈未修复"
    if (
        highest_streak >= 3 or multi_count >= 10
        or (continuation_rate is not None and continuation_rate >= 30)
        or (next_day_feedback_pct is not None and next_day_feedback_pct <= -2)
    ):
        return "spreading", "持续扩散"
    return "unresolved", "风险未退"


def _calculate_promotion_rate(promoted_count: int, previous_limit_up_count: int) -> float:
    if previous_limit_up_count <= 0:
        raise ValueError("昨日涨停池为空，无法计算晋级率")
    return round(promoted_count / previous_limit_up_count * 100, 1)


def _get_short_term_relay(
    trade_date: str, previous_trade_date: str, daily: pd.DataFrame, limit_down: int,
) -> dict:
    key = f"short-term-relay:{trade_date}:{previous_trade_date}"
    cached = _cache_get(key)
    if cached is not None:
        return cached

    current_pool = _get_eastmoney_limit_pool(trade_date, "up")["pool"]
    previous_pool = _get_eastmoney_limit_pool(previous_trade_date, "up")["pool"]
    current_down_pool = _get_eastmoney_limit_pool(trade_date, "down")["pool"]
    previous_down_pool = _get_eastmoney_limit_pool(previous_trade_date, "down")["pool"]
    current_codes = {str(item.get("c") or "").zfill(6) for item in current_pool}
    previous_codes = {str(item.get("c") or "").zfill(6) for item in previous_pool}
    current_codes.discard("000000")
    previous_codes.discard("000000")
    if not previous_codes:
        raise ValueError("昨日涨停池为空，无法计算接力状态")

    promoted_count = len(current_codes & previous_codes)
    promotion_rate = _calculate_promotion_rate(promoted_count, len(previous_codes))
    board_counts = {}
    for item in current_pool:
        board = max(1, int(item.get("lbc") or 1))
        board_counts[board] = board_counts.get(board, 0) + 1
    highest_board = max(board_counts, default=0)
    multi_board_count = sum(count for board, count in board_counts.items() if board >= 2)

    previous_board_codes: dict[int, set[str]] = {}
    for item in previous_pool:
        code = str(item.get("c") or "").zfill(6)
        if code == "000000":
            continue
        board = max(1, int(item.get("lbc") or 1))
        previous_board_codes.setdefault(board, set()).add(code)
    promotion_matrix = []
    for board in sorted(previous_board_codes):
        base_codes = previous_board_codes[board]
        matrix_promoted = len(base_codes & current_codes)
        promotion_matrix.append({
            "from_board": board,
            "base_count": len(base_codes),
            "promoted_count": matrix_promoted,
            "rate": round(matrix_promoted / len(base_codes) * 100, 1),
        })

    daily_rates = daily[["ts_code", "pct_chg"]].copy()
    daily_rates["symbol"] = daily_rates["ts_code"].astype(str).str[:6]
    daily_rates["pct_chg"] = pd.to_numeric(daily_rates["pct_chg"], errors="coerce")
    premium_frame = daily_rates[
        daily_rates["symbol"].isin(previous_codes) & daily_rates["pct_chg"].notna()
    ]
    premium_sample_count = int(len(premium_frame))
    next_day_premium_pct = (
        round(float(premium_frame["pct_chg"].mean()), 2)
        if premium_sample_count else None
    )
    # 连板股溢价细分（观浪生每日口径第二数：昨连板股今平均涨幅）——
    # 昨日一字/连板筹码的接力诚意；全体溢价转负=打板冰点，连板细分
    # 转负=高位接力生态坏死，两者同跌是最强退潮信号
    prev_lianban_codes = {
        code for board, codes in previous_board_codes.items() if board >= 2
        for code in codes
    }
    lianban_frame = daily_rates[
        daily_rates["symbol"].isin(prev_lianban_codes) & daily_rates["pct_chg"].notna()
    ]
    lianban_sample_count = int(len(lianban_frame))
    lianban_premium_pct = (
        round(float(lianban_frame["pct_chg"].mean()), 2)
        if lianban_sample_count else None
    )
    state, state_label = _classify_short_term_relay(
        highest_board=highest_board,
        multi_board_count=multi_board_count,
        promotion_rate=promotion_rate,
        next_day_premium_pct=next_day_premium_pct,
        limit_down=limit_down,
    )

    current_down_codes = {
        str(item.get("c") or "").zfill(6) for item in current_down_pool
    }
    previous_down_codes = {
        str(item.get("c") or "").zfill(6) for item in previous_down_pool
    }
    current_down_codes.discard("000000")
    previous_down_codes.discard("000000")
    continued_limit_down_count = len(current_down_codes & previous_down_codes)
    limit_down_continuation_rate = (
        round(continued_limit_down_count / len(previous_down_codes) * 100, 1)
        if previous_down_codes else None
    )
    limit_down_counts = {}
    risk_sector_counts = {}
    for item in current_down_pool:
        streak = max(1, int(item.get("days") or 1))
        limit_down_counts[streak] = limit_down_counts.get(streak, 0) + 1
        sector = str(item.get("hybk") or "未分类").strip() or "未分类"
        risk_sector_counts[sector] = risk_sector_counts.get(sector, 0) + 1
    highest_limit_down_streak = max(limit_down_counts, default=0)
    multi_limit_down_count = sum(
        count for streak, count in limit_down_counts.items() if streak >= 2
    )
    down_feedback_frame = daily_rates[
        daily_rates["symbol"].isin(previous_down_codes)
        & daily_rates["pct_chg"].notna()
    ]
    limit_down_sample_count = int(len(down_feedback_frame))
    limit_down_next_day_feedback_pct = (
        round(float(down_feedback_frame["pct_chg"].mean()), 2)
        if limit_down_sample_count else None
    )
    if previous_down_codes:
        limit_down_state, limit_down_state_label = _classify_limit_down_transmission(
            highest_streak=highest_limit_down_streak,
            multi_count=multi_limit_down_count,
            continuation_rate=limit_down_continuation_rate,
            next_day_feedback_pct=limit_down_next_day_feedback_pct,
            current_count=len(current_down_codes),
            previous_count=len(previous_down_codes),
            continuation_sample=len(previous_down_codes),
            feedback_sample=limit_down_sample_count,
        )
    else:
        limit_down_state, limit_down_state_label = "unavailable", "数据暂不可用"
    result = {
        "status": "ready",
        "trade_date": _format_date(trade_date),
        "state": state,
        "state_label": state_label,
        "highest_board": highest_board,
        "multi_board_count": multi_board_count,
        "promotion_rate": promotion_rate,
        "promoted_count": promoted_count,
        "previous_limit_up_count": len(previous_codes),
        "next_day_premium_pct": next_day_premium_pct,
        "premium_sample_count": premium_sample_count,
        "lianban_premium_pct": lianban_premium_pct,
        "lianban_sample_count": lianban_sample_count,
        "ladder": [
            {"board": board, "count": board_counts[board]}
            for board in sorted(board_counts)
        ],
        "promotion_matrix": promotion_matrix,
        "limit_down_state": limit_down_state,
        "limit_down_state_label": limit_down_state_label,
        "highest_limit_down_streak": highest_limit_down_streak,
        "multi_limit_down_count": multi_limit_down_count,
        "limit_down_continuation_rate": limit_down_continuation_rate,
        "continued_limit_down_count": continued_limit_down_count,
        "previous_limit_down_count": len(previous_down_codes),
        "current_limit_down_count": len(current_down_codes),
        "limit_down_next_day_feedback_pct": limit_down_next_day_feedback_pct,
        "limit_down_sample_count": limit_down_sample_count,
        "limit_down_ladder": [
            {"board": streak, "count": limit_down_counts[streak]}
            for streak in sorted(limit_down_counts)
        ],
        "risk_sectors": [
            {"name": sector, "count": count}
            for sector, count in sorted(
                risk_sector_counts.items(), key=lambda item: (-item[1], item[0])
            )[:5]
        ],
    }
    _cache_set(key, result)
    return result


def _estimated_limit_counts(daily: pd.DataFrame) -> tuple[int, int]:
    """Board-aware fallback when the real limit pool cannot be fetched."""
    codes = daily["ts_code"].astype(str)
    thresholds = pd.Series(9.5, index=daily.index)
    thresholds.loc[codes.str.match(r"^(300|301).+\.SZ$")] = 19.5
    thresholds.loc[codes.str.match(r"^(688|689).+\.SH$")] = 19.5
    thresholds.loc[codes.str.endswith(".BJ")] = 29.5
    pct = daily["pct_chg"].fillna(0).abs()
    signed = daily["pct_chg"].fillna(0)
    return int(((signed > 0) & (pct >= thresholds)).sum()), int(
        ((signed < 0) & (pct >= thresholds)).sum()
    )


_INDEX_RISK_REASON_SPEC = {
    "defense": ("跌破20日线", "MA20", "ma20", "指数风控执行防守"),
    "risk": ("跌破10日线", "MA10", "ma10", "指数风控停止加仓"),
    "caution": ("跌破5日线", "MA5", "ma5", "新开仓上限减半"),
}


def _index_risk_reason(level: str, index_risk: dict) -> str | None:
    """指数风控依据文案：权限被指数档下调时，必须给出可核对的点位。"""
    spec = _INDEX_RISK_REASON_SPEC.get(str(level or ""))
    if spec is None:
        return None
    label, ma_name, ma_key, action = spec
    close = _safe_float(index_risk.get("close"))
    ma = _safe_float(index_risk.get(ma_key))
    if close is not None and ma is not None:
        return f"上证{close:.2f}{label}（{ma_name} {ma:.2f}），{action}"
    return f"上证指数{label}，{action}"


def _build_tomorrow_plan(market: dict) -> dict:
    limit_down = int(market.get("limit_down") or 0)
    operation_score = int(market.get("operation_score") or 0)
    up = int(market.get("up") or 0)
    down = int(market.get("down") or 0)
    amount_percentile = market.get("amount_percentile")
    history = market.get("limit_down_history") or []
    previous_limit_down = history[-2]["count"] if len(history) >= 2 else None
    if "sector_flow_validation" in market:
        confirmed_funds = sum(
            1 for item in (market.get("sector_flow_validation") or [])
            if item.get("signal") in ("confirmed", "sustained_confirmed")
        )
    else:
        confirmed_funds = sum(
            1 for item in (market.get("etf_flows") or [])
            if float(item.get("net_inflow_yi") or 0) > 0
            and float(item.get("pct_chg") or 0) > 0
        )

    flat = int(market.get("flat") or 0)
    reasons = []
    breadth = f"上涨{up}家、下跌{down}家"
    if flat:
        breadth += f"、平盘{flat}家"
    reasons.append(breadth)
    leverage = market.get("margin_leverage_risk") or {}
    leverage_change = leverage.get("cumulative_financing_change_yi")
    if leverage.get("status") == "ready" and leverage_change is not None:
        leverage_direction = "增加" if float(leverage_change) > 0 else "减少"
        leverage_risk = str(leverage.get("risk_label") or "").strip()
        leverage_risk_note = (
            f"（{leverage_risk}）"
            if leverage_risk and leverage.get("risk_level") in ("watch", "defense")
            else ""
        )
        reasons.append(
            f"沪市融资余额近{int(leverage.get('range_days') or 0)}日"
            f"{leverage_direction}{abs(float(leverage_change)):.0f}亿，"
            f"{leverage.get('relation_label') or '方向待确认'}"
            f"{leverage_risk_note}"
        )
    elif leverage.get("status") == "partial":
        reasons.append(
            f"两融数据{leverage.get('coverage_label') or '仅部分市场'}更新，暂不形成风控结论"
        )
    market_fund = market.get("market_fund_behavior") or {}
    main_5d = market_fund.get("main_5d_yi")
    etf_5d = market_fund.get("etf_5d_yi")
    if market_fund.get("status") == "ready" and main_5d is not None:
        flow_direction = "净流入" if float(main_5d) > 0 else "净流出"
        etf_direction = (
            f"，宽基ETF同期净流入{abs(float(etf_5d)):.0f}亿"
            if etf_5d is not None and float(etf_5d) > 0
            else f"，宽基ETF同期净流出{abs(float(etf_5d)):.0f}亿"
            if etf_5d is not None and float(etf_5d) < 0
            else ""
        )
        reasons.append(
            f"全A主动大单近{int(market_fund.get('range_days') or 0)}日"
            f"{flow_direction}{abs(float(main_5d)):.0f}亿{etf_direction}，"
            f"{market_fund.get('state_5d_label') or '方向待确认'}"
        )
    structure_label = market.get("market_structure_label")
    if structure_label:
        structure_detail = str(market.get("market_structure_detail") or "").strip()
        reasons.append(
            f"结构判断：{structure_label}"
            + (f"——{structure_detail}" if structure_detail else "")
        )
    if amount_percentile is not None:
        reasons.append(f"成交额位于近20日{float(amount_percentile):.0f}%分位")
    if "sector_flow_validation" in market:
        reasons.append(
            f"板块资金持续性榜中{confirmed_funds}个得到5日资金与价格确认"
            if confirmed_funds
            else "板块资金持续性榜暂无同时满足5日资金与价格确认的方向"
        )
    else:
        reasons.append(
            f"ETF池中{confirmed_funds}个得到5日资金与价格确认"
            if confirmed_funds
            else "ETF近5日资金尚未得到价格与量能确认"
        )
    sh_index_risk = market.get("sh_index_risk") or {}
    limit_up = int(market.get("limit_up") or 0)
    confirmed_mainlines = market.get("confirmed_mainlines") or []
    confirmed_count = len(confirmed_mainlines)
    permission_reasons: list[str] = []
    close = _safe_float(sh_index_risk.get("close"))
    ma20 = _safe_float(sh_index_risk.get("ma20"))
    if close is not None and ma20 is not None:
        relation = "收在MA20上方" if close >= ma20 else "收在MA20下方"
        permission_reasons.append(f"上证{close:.2f} {relation}（MA20 {ma20:.2f}）")
    else:
        permission_reasons.append("上证MA20风险口径暂不完整")
    permission_reasons.append(f"板块确认 {confirmed_count} 个")
    if limit_down > 40 or operation_score < 42:
        permission = "forbidden"
        label = "禁止新开仓"
        primary_action = "只减不加"
        max_position_pct = 0
    elif limit_down > 20:
        permission = "observe"
        label = "只观察"
        primary_action = "等待风险进一步收敛"
        max_position_pct = 0
    elif limit_down > 10:
        permission = "trial"
        label = "允许小仓试错"
        primary_action = "只做资金与价格同步的强势标的"
        max_position_pct = 10
    elif operation_score >= 58 and previous_limit_down is not None and previous_limit_down <= 10 and confirmed_funds:
        permission = "normal"
        label = "允许正常试仓"
        primary_action = "按计划分批建仓"
        max_position_pct = 40
    elif operation_score >= 58:
        permission = "trial"
        label = "允许确认后试仓"
        primary_action = "等待板块与资金共同确认"
        max_position_pct = 20
    else:
        permission = "observe"
        label = "只观察"
        primary_action = "评分不足，不提前抢修复"
        max_position_pct = 0

    # 板块确认解锁：全局仅"观察"但存在资金确认的主线时，允许在确认方向内小仓试错。
    # 不退让硬风控（score<42 / 跌停>40 已置 forbidden，此处不抬）；
    # 只抬"评分边缘但主线资金/广度确认"这一档——结构市下 PCB/半导体这类
    # 连涨主线不该被全局 0 仓一刀切。
    if permission == "observe" and confirmed_mainlines and limit_down <= 20:
        mainline_names = "/".join(
            str(m.get("name") or "") for m in confirmed_mainlines[:4]
        )
        permission = "trial"
        label = "只做确认主线试错"
        primary_action = "只做资金与广度确认的主线方向，每票上限10%"
        max_position_pct = max(max_position_pct, 10)
        if mainline_names:
            mainline_reason = (
                f"板块主线确认：{mainline_names} 获5日资金与板块内广度确认，"
                f"允许在确认方向内小仓试错"
            )
            # 放到底部确认理由之前：前端封顶6条，解封依据必须留在可见区
            reasons.insert(-1, mainline_reason)

    index_level = sh_index_risk.get("risk_level")
    index_override_reason = None
    if index_level == "defense":
        phase = str(market.get("suggested_emotion") or "")
        # defense 分支下 suggested_emotion 不可能是主升期——_classify_market_phase
        # 把 below_ma20 写进 blockers 就直接判修复期；高热日（分数≥75、涨停≥60）
        # 只要指数在 MA20 下方一样落修复期，所以这里只认修复期。
        defense_unlocked = (
            phase == "修复期"
            and limit_up >= 70
            and limit_down <= 10
            and confirmed_count >= 1
        )
        if defense_unlocked:
            permission = "trial"
            label = "只做确认主线试错"
            primary_action = "指数防守未解除，仅主线确认后小仓试错"
            max_position_pct = 10
            index_override_reason = (
                "指数防守阶梯解锁：相位、涨停广度、跌停收敛与板块确认同时达标，"
                "只放行10%以内确认主线试错"
            )
        else:
            permission = "forbidden"
            label = "禁止新开仓"
            primary_action = "只减不加，严格执行止损"
            max_position_pct = 0
            index_override_reason = _index_risk_reason(index_level, sh_index_risk)
            permission_reasons.append(
                "指数防守阶梯未解锁：需趋势相位修复期、涨停≥70、跌停≤10、板块确认≥1"
            )
        # 分开追加：后面 if index_override_reason 那段会按整串去重，拼成一条
        # 会让同一条防守理由在 permission_reasons 里出现两次。
        permission_reasons.append(index_override_reason)
        permission_reasons.append(
            f"涨停{limit_up}家 · 跌停{limit_down}家 · 相位{phase or '未知'}"
        )
    elif index_level == "risk" and permission in ("normal", "trial"):
        permission = "trial"
        label = "只允许小仓试错"
        primary_action = "停止加仓，只做10%以内试错"
        max_position_pct = min(max_position_pct, 10)
        index_override_reason = _index_risk_reason(index_level, sh_index_risk)
    elif index_level == "caution" and permission == "normal":
        permission = "trial"
        label = "新仓减半"
        primary_action = "不追涨，等待重新站上5日线"
        max_position_pct = min(max_position_pct, 20)
        index_override_reason = _index_risk_reason(index_level, sh_index_risk)
    if index_override_reason:
        # 指数风控是权限下调的直接依据，必须排在可见区（前端封顶6条）
        reasons.insert(1, index_override_reason)
        if index_override_reason not in permission_reasons:
            permission_reasons.append(index_override_reason)

    leverage_level = leverage.get("risk_level")
    if leverage_level == "defense":
        permission = "forbidden"
        label = "禁止新开仓"
        primary_action = "只减不加，等待指数与融资余额同步止跌"
        max_position_pct = 0
        permission_reasons.append(
            f"融资杠杆{leverage.get('risk_label') or '防守'}，杠杆防线全禁"
        )
    elif leverage_level == "watch" and permission == "normal":
        permission = "trial"
        label = "新仓减半"
        primary_action = "降低新增仓位，等待杠杆资金止跌"
        max_position_pct = min(max_position_pct, 20)

    return {
        "permission": permission,
        "label": label,
        "primary_action": primary_action,
        "max_position_pct": max_position_pct,
        "reasons": reasons,
        "permission_reasons": permission_reasons,
    }


# ---------------- 工具 ----------------
def to_ts_code(symbol: str) -> str:
    """600519 -> 600519.SH；已带后缀的直接返回。"""
    s = str(symbol).strip().upper()
    if "." in s:
        return s
    if s.startswith(("60", "68", "90", "11", "13")):
        return s + ".SH"
    if s.startswith(("00", "30", "20", "12", "15", "16")):
        return s + ".SZ"
    if s.startswith(("8", "4", "9")):
        return s + ".BJ"
    return s + ".SH"


def _iso_to_tushare(d: str) -> str:
    return d.replace("-", "") if d else ""


def _format_date(td) -> str:
    td = str(td)
    return f"{td[:4]}-{td[4:6]}-{td[6:8]}"


def resolve_calendar_trade_date(date_iso: str | None = None) -> str:
    """Return the latest open trading day without requiring published daily bars."""
    target = _iso_to_tushare(date_iso) if date_iso else datetime.now(_CN_TZ).strftime("%Y%m%d")
    key = f"calendar-trade-date:{target}"
    cached = _cache_get(key)
    if cached:
        return cached
    if _should_use_tushare("trade_cal"):
        try:
            start = (datetime.strptime(target, "%Y%m%d") - timedelta(days=20)).strftime("%Y%m%d")
            calendar = pro.trade_cal(
                exchange="SSE", start_date=start, end_date=target, is_open="1", fields="cal_date"
            )
            if calendar is None or len(calendar) == 0:
                raise ValueError(f"{date_iso or target} 前没有可用交易日")
            actual = max(str(value) for value in calendar["cal_date"].tolist())
            _cache_set(key, actual)
            return actual
        except TushareTokenRequiredError:
            pass
    dates = free_market_sources.free_get_trade_dates(target, limit=30)
    if not dates:
        raise ValueError(f"{date_iso or target} 前没有可用交易日")
    actual = dates[-1]
    _cache_set(key, actual, ttl=_TRADE_DATE_CACHE_TTL)
    return actual


def next_trade_dates(after_date: str, count: int) -> list[str]:
    """after_date（ISO 或 YYYYMMDD）之后 count 个 SSE 开市日（ISO 升序）。

    供 T+N 前向评估按市场交易日定位窗口（10-05 口径）：日历含未来已
    排程交易日，成熟度由调用方按「已发生的最新交易日」另行截断；窗口
    放大到 count*2+20 自然日覆盖长假。失败抛异常——上层
    （eval_engine.market_trade_dates_after）捕获后返回 [] 走保守不可评估。
    """
    after_comp = _iso_to_tushare(after_date)
    if not after_comp or count <= 0:
        return []
    end_date = (
        datetime.strptime(after_comp, "%Y%m%d") + timedelta(days=max(count * 2 + 20, 30))
    ).strftime("%Y%m%d")
    key = f"next-trade-dates:{after_comp}:{count}"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    if _should_use_tushare("trade_cal"):
        try:
            calendar = pro.trade_cal(
                exchange="SSE", start_date=after_comp, end_date=end_date,
                is_open="1", fields="cal_date",
            )
            if calendar is None or len(calendar) == 0:
                raise ValueError(f"{after_date} 之后没有可用交易日")
            values = sorted(str(value) for value in calendar["cal_date"].tolist())
            out = [
                _format_date(value) for value in values if value > after_comp
            ][:count]
            _cache_set(key, out)
            return out
        except TushareTokenRequiredError:
            pass
    today_compact = datetime.now(_CN_TZ).strftime("%Y%m%d")
    past = [
        _format_date(d)
        for d in free_market_sources.free_get_trade_dates(today_compact, limit=180)
        if d > after_comp
    ]
    out = past[:count]
    if len(out) < count:
        anchor = out[-1].replace("-", "") if out else after_comp
        out.extend(free_market_sources.free_get_weekday_dates_after(anchor, count - len(out)))
    _cache_set(key, out, ttl=_TRADE_DATE_CACHE_TTL)
    return out


_TRADE_DATE_CACHE_TTL = 600  # 短TTL：让新发布的收盘数据10分钟内可见
_BACKUP_SERIES_TTL = 300     # 备源日K序列缓存：tushare 故障期各链每轮都会问


def _published_dates_from_backup(target: str) -> list[str]:
    """备源已发布交易日（compact 升序，均 ≤ target）：东财 push2his 主、腾讯 ifzq 次。

    2026-11-18 tushare 全族故障（先 1040 Too many connections，后
    ``dial tcp 10.255.255.2:8806: connection refused``，所有 api_name 一律
    50101）时，resolve_trade_date 原先直接把异常抛出去，盘后六条链（池档案/
    判词/选股/收盘快照/龙虎榜/判词回填）全部死在第一步，而这一步只是「今天是
    哪个已发布交易日」的定位。备源收盘即有当日 bar（实盘实测 15:0x 起可读），
    且不会吐非交易日脏行（09-12 事故口径），因此只用于日期定位，不替代
    tushare 的行情数据面。两源皆失败返回 []，由调用方按原异常处理。
    """
    key = f"backup-published-dates:{target}"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    raw: list[str] = []
    try:
        payload = emhttp.get_json_first_ok(
            [
                f"{host}/api/qt/stock/kline/get"
                for host in ("https://push2his.eastmoney.com", "https://push2delay.eastmoney.com")
            ],
            params={
                "secid": _index_to_secid("000001.SH"), "klt": "101", "fqt": "0",
                "lmt": "20", "end": "20500101",
                "fields1": "f1,f2,f3", "fields2": "f51,f52,f53",
            },
            timeout=8, retries=1, headers={"Connection": "close"},
        )
        for line in ((payload or {}).get("data") or {}).get("klines") or []:
            parts = str(line).split(",")
            if parts and len(parts[0]) == 10:
                raw.append(parts[0].replace("-", ""))
    except Exception:
        logger.warning("trade_date_backup_em_failed target=%s", target, exc_info=True)
    if not raw:
        try:
            symbol = _index_to_tx_symbol("000001.SH")
            payload = emhttp.get_json(
                "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
                f"?param={symbol},day,,,20,qfq",
                timeout=8,
            )
            node = (payload.get("data") or {}).get(symbol) or {}
            for row in node.get("qfqday") or node.get("day") or []:
                value = str(row[0]) if row else ""
                if len(value) == 10:
                    raw.append(value.replace("-", ""))
        except Exception:
            logger.warning("trade_date_backup_tx_failed target=%s", target, exc_info=True)
    dates = sorted({value for value in raw if value.isdigit() and value <= target})
    _cache_set(key, dates, ttl=_BACKUP_SERIES_TTL)
    return dates


def resolve_trade_date(date_iso: str | None = None, force: bool = False) -> str:
    """Return the latest trading day with published bars on or before the date.

    单次 ``index_daily`` 区间查询即可拿到近20个自然日内所有已发布交易日，
    取最大值即为最近已发布行情的交易日，避免逐日探测造成的多达20次网络调用。

    2026-09-12 实锤：tushare 指数日线在非交易日（周六）16:05-17:12+ 持续吐出
    ``20260912`` 脏行，本函数无条件信 ``max(trade_date)`` 把「最新交易日」翻成
    非交易日，整条盘后链用周五数据记了周六的账（判词/池档案/出票）。此处用
    交易日历交叉校验：actual 超过「≤target 的最新开市日」必是脏行，丢弃取次大。
    日历查询失败时跳过校验（保持旧行为）——日历故障不应把正常发布日一并误杀。
    """
    target = _iso_to_tushare(date_iso) if date_iso else datetime.now(_CN_TZ).strftime("%Y%m%d")
    key = f"trade-date:{target}"
    if not force:
        cached = _cache_get(key)
        if cached:
            return cached
    start = (datetime.strptime(target, "%Y%m%d") - timedelta(days=20)).strftime("%Y%m%d")
    published = None
    if _should_use_tushare("index_daily"):
        try:
            published = pro.index_daily(
                ts_code="000001.SH", start_date=start, end_date=target, fields="trade_date"
            )
        except Exception:
            logger.warning(
                "resolve_trade_date_tushare_failed target=%s fallback=backup_index",
                target, exc_info=True,
            )
            published = None
    if published is None or len(published) == 0:
        # tushare 全族不可用或未配置 token 时的免费公开兜底：只定位日期
        backup_dates = _published_dates_from_backup(target)
        if not backup_dates:
            backup_dates = free_market_sources.free_get_trade_dates(target, limit=30)
        if backup_dates:
            _cache_set(key, backup_dates[-1], ttl=_TRADE_DATE_CACHE_TTL)
            return backup_dates[-1]
        raise ValueError(f"{date_iso or target} 前没有已发布的行情数据")
    dates = sorted(str(value) for value in published["trade_date"].tolist())
    actual = dates[-1]
    try:
        calendar_latest = resolve_calendar_trade_date(date_iso)
    except Exception:
        logger.warning("trade_cal_probe_failed target=%s，跳过交易日校验（信指数口径）", target)
        calendar_latest = None
    if calendar_latest is not None and actual > calendar_latest:
        clipped = [d for d in dates if d <= calendar_latest]
        dropped = sorted(set(dates) - set(clipped))
        logger.warning(
            "index_daily_dirty_rows_dropped target=%s dirty=%s calendar_latest=%s",
            target, dropped, calendar_latest,
        )
        actual = clipped[-1] if clipped else calendar_latest
    _cache_set(key, actual, ttl=_TRADE_DATE_CACHE_TTL)
    return actual


_open_day_cache: dict[str, bool] = {}


def _is_open_trade_day(compact: str) -> bool:
    """compact 是否为交易日（按日缓存，供当日直通判断）。"""
    if compact in _open_day_cache:
        return _open_day_cache[compact]
    try:
        ok = _recent_trade_dates(compact, 1)[-1:] == [compact]
    except Exception:
        logger.exception("交易日历查询失败，按非交易日处理: %s", compact)
        ok = False
    _open_day_cache[compact] = ok
    return ok


def resolve_live_trade_date(
    date_iso: str | None = None,
    force: bool = False,
    now: datetime | None = None,
) -> str:
    """交易时段当日直通版交易日解析。

    tushare 日线收盘后才发布，resolve_trade_date 在盘中会把"今天"退回上一
    已发布交易日，导致东财 live 涨跌停池与 5 分钟桶快照整个交易日失效
    （2026-08-17 周一午间实测：date=2026-08-17 被解析回 08-14）。
    规则：请求日=今天 且 今天是交易日 且 已过集合竞价(09:25) → 直接返回今天，
    否则回落到 resolve_trade_date。
    """
    now = now or datetime.now(_CN_TZ)
    today = now.strftime("%Y%m%d")
    requested = _iso_to_tushare(date_iso) if date_iso else today
    if requested == today and now.strftime("%H%M") >= "0925" and _is_open_trade_day(today):
        return today
    return resolve_trade_date(requested, force=force)


def awaiting_today_bar(now: datetime, compact: str) -> bool:
    """交易日收盘后、当日日线尚未发布时返回 True（compact 停在上一交易日）。

    盘后选股调度用它避免把昨天当最新日重放一遍：tushare 日线通常
    15:45-16:30 才发布，期间 resolve_trade_date 仍返回上一交易日。
    盘前（<15:00）、周末、节假日（今天非交易日）的旧日补跑合法，不拦；
    交易日历查询失败时同样不拦（宁可白跑一遍，不堵合法补跑）。
    """
    today = now.strftime("%Y%m%d")
    if now.weekday() >= 5 or now.hour < 15 or compact >= today:
        return False
    return _is_open_trade_day(today)


_stock_daily_published_cache: dict[str, bool] = {}


def stock_daily_published(compact: str) -> bool:
    """个股日线当日是否已发布——指数日线晚到时的备用新鲜度探针。

    2026-09-01 实测：个股 daily 收盘后约 15:35 可查，指数 index_daily
    可拖到晚间（当日 17 时仍停在前一日）。选股器主数据是个股日线，指数
    只供基准超额（评估章按 data_through 自愈），新鲜度探针可在指数
    滞后时降级到本口径。发布单调：当日一旦查到即缓存，避免每轮调度
    重试都全市场拉一遍；查询失败按未发布处理（等同原等待行为）。
    """
    if not compact or len(compact) != 8 or not compact.isdigit():
        return False
    if _stock_daily_published_cache.get(compact):
        return True
    try:
        df = pro.daily(trade_date=compact, fields="ts_code")
    except Exception:
        logger.exception("stock_daily_probe_failed date=%s", compact)
        return False
    ok = df is not None and len(df) > 0
    if ok:
        _stock_daily_published_cache[compact] = True
    return ok


# ---------------- 股票列表 / 搜索 ----------------
_stock_list = None
_stock_list_ts = 0
_etf_list = None
_etf_list_ts = 0


def _get_stock_list() -> pd.DataFrame:
    global _stock_list, _stock_list_ts
    if _stock_list is not None and time.time() - _stock_list_ts < 86400:
        return _stock_list
    df = None
    if _should_use_tushare("stock_basic"):
        try:
            df = pro.stock_basic(
                # list_date 必须请求（2026-09-10）：12ab400 给 #13 加的
                # require_market_frame(text=("name","list_date")) 守卫要求该列——fields
                # 不带则守卫恒挂，#13 全天扫描必失败；其余调用方不读该列，无影响
                exchange="", list_status="L",
                fields="ts_code,symbol,name,area,industry,list_date",
            )
        except TushareTokenRequiredError:
            df = None
    if df is None or len(df) == 0:
        df = free_market_sources.free_get_stock_list()
    if df is not None and len(df) > 0:
        _stock_list = df
        _stock_list_ts = time.time()
    return df if df is not None else pd.DataFrame(
        columns=["ts_code", "symbol", "name", "area", "industry", "list_date"]
    )


def _get_etf_list() -> pd.DataFrame:
    global _etf_list, _etf_list_ts
    if _etf_list is not None and time.time() - _etf_list_ts < 86400:
        return _etf_list
    df = None
    if _should_use_tushare("fund_basic"):
        try:
            df = pro.fund_basic(
                market="E", status="L",
                fields="ts_code,name,management,fund_type,status,benchmark",
            )
        except TushareTokenRequiredError:
            df = None
    if df is None or len(df) == 0:
        df = free_market_sources.free_get_etf_list()
        if df is not None and len(df) > 0:
            _etf_list = df
            _etf_list_ts = time.time()
        return df if df is not None else pd.DataFrame(
            columns=["ts_code", "symbol", "name", "management", "fund_type", "status", "benchmark", "area", "industry", "asset_type"]
        )
    df = df[df["name"].astype(str).str.contains("ETF", case=False, na=False)].copy()
    df["symbol"] = df["ts_code"].astype(str).str.split(".").str[0]
    df["area"] = df["management"].fillna("").astype(str).map(_short_manager)
    df["industry"] = "ETF"
    df["asset_type"] = "etf"
    if len(df) > 0:
        _etf_list = df
        _etf_list_ts = time.time()
    return df


def get_stock_name(symbol: str) -> str:
    try:
        if _should_use_tushare("stock_basic"):
            df = _get_stock_list()
            row = df[df["symbol"].astype(str) == str(symbol)]
            if len(row):
                return str(row.iloc[0]["name"])
            funds = _get_etf_list()
            row = funds[funds["symbol"].astype(str) == str(symbol)]
            if len(row):
                return str(row.iloc[0]["name"])
        else:
            q = free_market_sources.free_fetch_tx_quote_raw(symbol)
            if q and q.get("name"):
                return str(q["name"])
            df = _get_stock_list()
            row = df[df["symbol"].astype(str) == str(symbol)]
            if len(row):
                return str(row.iloc[0]["name"])
    except Exception:
        pass
    return ""


def get_asset_profile(symbol: str) -> dict:
    ts_code = to_ts_code(symbol)
    funds = _get_etf_list()
    fund_row = funds[funds["ts_code"].astype(str) == ts_code]
    if len(fund_row):
        row = fund_row.iloc[0]
        name = _s(row.get("name"))
        return {
            "symbol": str(symbol),
            "ts_code": ts_code,
            "name": name,
            "asset_type": "etf",
            "industry": "ETF",
            "sector": _etf_sector(name) or "",
        }

    stocks = _get_stock_list()
    stock_row = stocks[stocks["ts_code"].astype(str) == ts_code]
    if not len(stock_row):
        return {
            "symbol": str(symbol), "ts_code": ts_code, "name": "",
            "asset_type": "stock", "industry": "", "sector": "",
        }
    row = stock_row.iloc[0]
    industry = _s(row.get("industry"))
    sector = ""
    for candidate, _ in _ETF_SECTOR_KEYWORDS:
        aliases = (candidate, *_SECTOR_INDUSTRY_ALIASES.get(candidate, ()))
        if any(alias == industry or alias in industry for alias in aliases):
            sector = candidate
            break
    return {
        "symbol": str(symbol),
        "ts_code": ts_code,
        "name": _s(row.get("name")),
        "asset_type": "stock",
        "industry": industry,
        "sector": sector,
    }


def _is_etf(ts_code: str) -> bool:
    funds = _get_etf_list()
    return bool((funds["ts_code"].astype(str) == ts_code).any())


def _s(v) -> str:
    """把可能是 numpy 标量 / NaN 的值转成干净的 Python 字符串。"""
    if v is None:
        return ""
    try:
        if isinstance(v, float) and math.isnan(v):
            return ""
    except Exception:
        pass
    return str(v)


def search_stocks(keyword: str, limit: int = 20):
    if not _should_use_tushare("stock_basic"):
        free_hits = free_market_sources.free_search_stocks(keyword, limit=limit)
        if free_hits:
            return free_hits
    stocks = _get_stock_list().copy()
    stocks["asset_type"] = "stock"
    funds = _get_etf_list()[
        ["ts_code", "symbol", "name", "area", "industry", "asset_type"]
    ].copy()
    df = pd.concat([stocks, funds], ignore_index=True, sort=False)
    kw = keyword.strip()
    mask = (
        df["symbol"].astype(str).str.contains(kw, case=False, na=False, regex=False)
        | df["name"].astype(str).str.contains(kw, case=False, na=False, regex=False)
        | df["ts_code"].astype(str).str.contains(kw, case=False, na=False, regex=False)
    )
    res = df[mask].copy()
    res["_rank"] = 2
    res.loc[res["name"].astype(str).str.startswith(kw, na=False), "_rank"] = 1
    res.loc[
        (res["symbol"].astype(str) == kw)
        | (res["ts_code"].astype(str).str.upper() == kw.upper()),
        "_rank",
    ] = 0
    res = res.sort_values(["_rank", "asset_type", "symbol"]).head(limit)
    # 显式构造原生类型 dict，避免 numpy 标量导致 JSON 序列化失败
    out = []
    for _, r in res.iterrows():
        out.append(
            {
                "ts_code": _s(r.get("ts_code")),
                "symbol": _s(r.get("symbol")),
                "name": _s(r.get("name")),
                "area": _s(r.get("area")),
                "industry": _s(r.get("industry")),
                "asset_type": _s(r.get("asset_type")) or "stock",
            }
        )
    return out


# ---------------- 当日行情 ----------------
def get_quote(symbol: str, date_iso: str):
    ts_code = to_ts_code(symbol)
    td = resolve_trade_date(date_iso)
    key = f"quote:{ts_code}:{td}"
    cached = _cache_get(key)
    if cached is not None:
        return cached

    if not _should_use_tushare("daily") and not _should_use_tushare("fund_daily"):
        free_q = free_market_sources.free_get_quote(ts_code, td)
        if free_q is not None and free_q.get("trade_date") == _format_date(td):
            if not free_q.get("name"):
                free_q["name"] = get_stock_name(symbol)
            _cache_set(key, free_q)
            return free_q
        raise TushareTokenRequiredError(TUSHARE_TOKEN_GUIDE)

    is_etf = _is_etf(ts_code)
    daily = (
        pro.fund_daily(ts_code=ts_code, trade_date=td)
        if is_etf else pro.daily(ts_code=ts_code, trade_date=td)
    )
    basic = None if is_etf else pro.daily_basic(
        ts_code=ts_code, trade_date=td,
        fields="ts_code,trade_date,turnover_rate,pe,pb,total_mv,circ_mv",
    )

    result = {
        "symbol": str(symbol),
        "name": get_stock_name(symbol),
        "asset_type": "etf" if is_etf else "stock",
        "trade_date": _format_date(td),
        "open": None, "high": None, "low": None, "close": None,
        "pre_close": None, "change": None, "pct_chg": None,
        "amount_yuan": None, "vol_lots": None,
        "turnover_rate": None, "pe": None, "pb": None,
        "total_mv": None, "circ_mv": None,
    }

    if daily is not None and len(daily):
        r = daily.iloc[0]
        result.update(
            {
                "open": _safe_float(r.get("open")),
                "high": _safe_float(r.get("high")),
                "low": _safe_float(r.get("low")),
                "close": _safe_float(r.get("close")),
                "pre_close": _safe_float(r.get("pre_close")),
                "change": _safe_float(r.get("change")),
                "pct_chg": _safe_float(r.get("pct_chg")),
                "amount_yuan": (_safe_float(r.get("amount")) or 0) * 1000.0,  # 千元 -> 元
                "vol_lots": _safe_float(r.get("vol")),                       # 手
            }
        )

    if basic is not None and len(basic):
        r = basic.iloc[0]
        result.update(
            {
                "turnover_rate": _safe_float(r.get("turnover_rate")),
                "pe": _safe_float(r.get("pe")),
                "pb": _safe_float(r.get("pb")),
                "total_mv": _safe_float(r.get("total_mv")),   # 万元
                "circ_mv": _safe_float(r.get("circ_mv")),     # 万元
            }
        )

    _cache_set(key, result)
    return result


# ---------------- K线 ----------------
def get_kline(
    symbol: str,
    days: int = 120,
    date_iso: str | None = None,
    force_refresh: bool = False,
):
    ts_code = to_ts_code(symbol)
    end = resolve_trade_date(date_iso)
    key = f"kline:{ts_code}:{end}:{days}"
    cached = None if force_refresh else _cache_get(key)
    if cached is not None:
        return cached
    start = (
        datetime.strptime(end, "%Y%m%d") - timedelta(days=int(days * 1.8))
    ).strftime("%Y%m%d")

    records: list[dict] = []
    if _should_use_tushare("fund_daily") or _should_use_tushare("daily"):
        try:
            if _is_etf(ts_code):
                df = pro.fund_daily(
                    ts_code=ts_code, start_date=start, end_date=end,
                    fields="ts_code,trade_date,open,high,low,close,vol,amount",
                )
            else:
                df = _call_pro_bar(
                    ts_code=ts_code, adj="qfq", start_date=start, end_date=end, freq="D",
                )
            if df is not None and len(df) > 0:
                df = df.sort_values("trade_date").tail(days)
                for _, r in df.iterrows():
                    records.append(
                        {
                            "date": _format_date(r["trade_date"]),
                            "open": _safe_float(r.get("open")),
                            "close": _safe_float(r.get("close")),
                            "high": _safe_float(r.get("high")),
                            "low": _safe_float(r.get("low")),
                            "vol": _safe_float(r.get("vol")),       # 手
                            "amount": _safe_float(r.get("amount")), # 千元
                        }
                    )
        except TushareTokenRequiredError:
            records = []
    if not records:
        records = free_market_sources.free_get_kline(
            ts_code, days=days, end_compact=end, is_index=False,
        )
    if not records:
        return []
    latest_date = records[-1]["date"] if records else ""
    expected_date = _format_date(end)
    now = datetime.now(_CN_TZ)
    intraday_live = (end == now.strftime("%Y%m%d") and now.strftime("%H%M") < "1515")
    _cache_set(key, records, ttl=60 if (latest_date < expected_date or intraday_live) else None)
    return records


# ---------------- 指数日线（基准/超额收益） ----------------

def get_index_daily(
    ts_code: str,
    days: int = 120,
    date_iso: str | None = None,
    force_refresh: bool = False,
):
    """指数日线收盘（不复权），用于选股跟踪的相对强弱基准。

    ts_code 直接用带后缀的代码，例如 '000300.SH'(沪深300)、'000001.SH'(上证)、
    '000905.SH'(中证500)、'399006.SZ'(创业板指)。指数代码不能用 to_ts_code 推断交易所。

    tushare index_daily 未发布当日时（常拖到 16-17 点，判词链曾全家白等约
    一小时），若请求目标含今日且已收盘，用备源补「当日一根」bar（2026-09-08
    拍板）：备源只补当日、绝不回填历史；tushare 发布后判词链核对收盘口径。
    """
    if "." not in str(ts_code):
        ts_code = to_ts_code(str(ts_code))
    end = resolve_trade_date(date_iso)
    key = f"index-daily:{ts_code}:{end}:{days}"
    cached = None if force_refresh else _cache_get(key)
    if cached is not None:
        return cached
    start = (
        datetime.strptime(end, "%Y%m%d") - timedelta(days=int(days * 1.8))
    ).strftime("%Y%m%d")
    df = None
    if _should_use_tushare("index_daily"):
        try:
            df = pro.index_daily(
                ts_code=ts_code, start_date=start, end_date=end,
                fields="ts_code,trade_date,open,close",
            )
        except TushareTokenRequiredError:
            df = None
    if df is None or len(df) == 0:
        if not _should_use_tushare("index_daily"):
            free_bars = free_market_sources.free_get_kline(
                ts_code, days=days, end_compact=end, is_index=True,
            )
            records = [
                {"date": b["date"], "open": b.get("open"), "close": b.get("close")}
                for b in free_bars
            ]
            if records:
                now = datetime.now(_CN_TZ)
                intraday_live = (end == now.strftime("%Y%m%d") and now.strftime("%H%M") < "1515")
                _cache_set(key, records, ttl=60 if intraday_live else None)
            return records
        return []
    df = df.sort_values("trade_date").tail(days)
    records = [
        {"date": _format_date(row["trade_date"]), "open": _safe_float(row.get("open")), "close": _safe_float(row.get("close"))}
        for _, row in df.iterrows()
    ]
    latest_date = records[-1]["date"] if records else ""
    expected_date = _format_date(end)
    now = datetime.now(_CN_TZ)
    today_compact = now.strftime("%Y%m%d")
    requested_target = _iso_to_tushare(date_iso) if date_iso else today_compact
    appended_backup = False
    if requested_target >= today_compact and _may_append_backup_today_bar(now, end):
        backup_bar = fetch_index_daily_backup_bar(ts_code, today_compact)
        if backup_bar is not None and backup_bar.get("close") is not None:
            records = [*records, backup_bar]
            appended_backup = True
            logger.info(
                "index_daily_backup_appended code=%s bar_date=%s close=%s (tushare 最新 %s)",
                ts_code, backup_bar["date"], backup_bar["close"], latest_date or "无",
            )
    _cache_set(
        key, records,
        ttl=60 if (latest_date < expected_date or appended_backup) else None,
    )
    return records


# ---------------- 指数日线备源（2026-09-08 拍板：东财 push2his 主 / 腾讯次） ----------------
# tushare index_daily 收盘后常拖到 16-17 点才发布，2026-09-08 还实测到部分序列
# 闪断（16:03 只回 9/1-9/3、缺 9/4 与 9/7，16:06 复测才完整）。备源收盘即定格，
# 且当日东财/腾讯/新浪三家收盘价逐位一致。备源只补「当日」一根 bar，绝不回填
# 历史；tushare 发布后由判词链核对收盘口径（decision_engine._verify_backup_index_once）。

_INDEX_BACKUP_BAR_CACHE: dict[tuple[str, str], dict] = {}  # (ts_code, compact) -> bar，当日bar发布单调


def _index_to_secid(ts_code: str) -> str:
    """指数 ts_code → 东财 secid（沪市前缀 1.、深市前缀 0.）。"""
    code, _, suffix = str(ts_code).partition(".")
    return f"1.{code}" if str(suffix).upper() == "SH" else f"0.{code}"


def _index_to_tx_symbol(ts_code: str) -> str:
    """指数 ts_code → 腾讯 ifzq 符号（sh000300 / sz399006）。"""
    code, _, suffix = str(ts_code).partition(".")
    return ("sh" if str(suffix).upper() == "SH" else "sz") + code


def fetch_index_daily_backup_bar(ts_code: str, date_compact: str) -> dict | None:
    """指数指定日 bar 备源：东财 push2his 主源、腾讯 ifzq 次源（跨厂冗余）。

    返回 {date, open, close}（ISO 日期）；两个源都没有该日返回 None。收盘后
    当日 bar 即终值，正结果按 (ts_code, 日期) 进程内缓存、当日不会变值。
    """
    cache_key = (ts_code, date_compact)
    cached = _INDEX_BACKUP_BAR_CACHE.get(cache_key)
    if cached is not None:
        return cached
    want_iso = _format_date(date_compact)
    bar = None
    try:
        # 东财日K端点对 urllib TLS 会间歇掐连，走 emhttp 双主机(push2his/push2delay)+重试
        payload = emhttp.get_json_first_ok(
            [
                f"{host}/api/qt/stock/kline/get"
                for host in ("https://push2his.eastmoney.com", "https://push2delay.eastmoney.com")
            ],
            params={
                "secid": _index_to_secid(ts_code), "klt": "101", "fqt": "0",
                "lmt": "3", "end": "20500101",
                "fields1": "f1,f2,f3", "fields2": "f51,f52,f53,f54,f55",
            },
            timeout=10, retries=1, headers={"Connection": "close"},
        )
        for line in ((payload or {}).get("data") or {}).get("klines") or []:
            parts = str(line).split(",")
            if len(parts) >= 3 and parts[0] == want_iso:
                bar = {
                    "date": want_iso,
                    "open": _safe_float(parts[1]),
                    "close": _safe_float(parts[2]),
                }
                break
    except Exception:
        logger.warning("index_backup_em_failed code=%s date=%s", ts_code, date_compact, exc_info=True)
    if bar is None:
        try:
            payload = emhttp.get_json(
                "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
                f"?param={_index_to_tx_symbol(ts_code)},day,,,3,qfq",
                timeout=10,
            )
            node = (payload.get("data") or {}).get(_index_to_tx_symbol(ts_code)) or {}
            for row in (node.get("qfqday") or node.get("day") or [])[-3:]:
                if str(row[0]) == want_iso and len(row) >= 3:
                    bar = {
                        "date": want_iso,
                        "open": _safe_float(row[1]),
                        "close": _safe_float(row[2]),
                    }
                    break
        except Exception:
            logger.warning("index_backup_tx_failed code=%s date=%s", ts_code, date_compact, exc_info=True)
    if bar is not None:
        _INDEX_BACKUP_BAR_CACHE[cache_key] = bar
    return bar


def _may_append_backup_today_bar(now: datetime, end_compact: str) -> bool:
    """收盘后（≥15 点）、当日为交易日、tushare 指数口径仍停在今日之前 → 可补当日bar。

    时间窗与 awaiting_today_bar 同款（判词链备源先行的数据面配套，2026-09-08）。
    """
    today = now.strftime("%Y%m%d")
    if end_compact >= today or now.weekday() >= 5 or now.hour < 15:
        return False
    return _is_open_trade_day(today)


def index_close_published(ts_code: str, date_compact: str) -> float | None:
    """tushare 指数某日收盘是否已发布（判词备源核对用），未发布/查询失败返回 None。"""
    try:
        df = pro.index_daily(
            ts_code=ts_code, start_date=date_compact, end_date=date_compact, fields="close",
        )
    except Exception:
        logger.warning("index_close_probe_failed code=%s date=%s", ts_code, date_compact, exc_info=True)
        return None
    if df is None or len(df) == 0:
        return None
    return _safe_float(df.iloc[0]["close"])


# 个股当日收盘 bar 备源（2026-09-09 混合日期事故：降级窗内 get_quote 被指数
# 发布闸钳到昨日，#2/#12 的 9/9 批 entry_trade_date 盖成 9/8，「T+1」=信号当天
# 涨幅。出票入场价需要与指数发布解耦的当日收盘源，构型平移指数备源）。
_STOCK_BACKUP_BAR_CACHE: dict[tuple[str, str], dict] = {}  # (symbol, compact) -> bar


def _stock_to_em_secid(symbol: str) -> str:
    """个股 symbol/ts_code → 东财 secid（沪 1.、深 0.；北交票不进选股器宇宙）。"""
    code, _, suffix = to_ts_code(symbol).partition(".")
    return f"1.{code}" if str(suffix).upper() == "SH" else f"0.{code}"


def _stock_to_tx_symbol(symbol: str) -> str:
    """个股 symbol/ts_code → 腾讯 ifzq 符号（sh600792 / sz002040）。"""
    code, _, suffix = to_ts_code(symbol).partition(".")
    return ("sh" if str(suffix).upper() == "SH" else "sz") + code


def fetch_stock_daily_backup_bar(symbol: str, date_compact: str) -> dict | None:
    """个股指定日收盘 bar 备源：东财 push2his 主源、腾讯 ifzq 次源（跨厂冗余）。

    返回 {date, open, close}（ISO 日期）；两个源都没有该日返回 None。收盘后
    当日 bar 即终值，正结果按 (symbol, 日期) 进程内缓存、当日不会变值。
    """
    cache_key = (str(symbol), date_compact)
    cached = _STOCK_BACKUP_BAR_CACHE.get(cache_key)
    if cached is not None:
        return cached
    want_iso = _format_date(date_compact)
    bar = None
    try:
        payload = emhttp.get_json_first_ok(
            [
                f"{host}/api/qt/stock/kline/get"
                for host in ("https://push2his.eastmoney.com", "https://push2delay.eastmoney.com")
            ],
            params={
                "secid": _stock_to_em_secid(symbol), "klt": "101", "fqt": "0",
                "lmt": "3", "end": "20500101",
                "fields1": "f1,f2,f3", "fields2": "f51,f52,f53,f54,f55",
            },
            timeout=10, retries=1, headers={"Connection": "close"},
        )
        for line in ((payload or {}).get("data") or {}).get("klines") or []:
            parts = str(line).split(",")
            if len(parts) >= 3 and parts[0] == want_iso:
                bar = {
                    "date": want_iso,
                    "open": _safe_float(parts[1]),
                    "close": _safe_float(parts[2]),
                }
                break
    except Exception:
        logger.warning("stock_backup_em_failed symbol=%s date=%s", symbol, date_compact, exc_info=True)
    if bar is None:
        try:
            payload = emhttp.get_json(
                "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
                f"?param={_stock_to_tx_symbol(symbol)},day,,,3,qfq",
                timeout=10,
            )
            node = (payload.get("data") or {}).get(_stock_to_tx_symbol(symbol)) or {}
            for row in (node.get("qfqday") or node.get("day") or [])[-3:]:
                if str(row[0]) == want_iso and len(row) >= 3:
                    bar = {
                        "date": want_iso,
                        "open": _safe_float(row[1]),
                        "close": _safe_float(row[2]),
                    }
                    break
        except Exception:
            logger.warning("stock_backup_tx_failed symbol=%s date=%s", symbol, date_compact, exc_info=True)
    if bar is not None:
        _STOCK_BACKUP_BAR_CACHE[cache_key] = bar
    return bar


# ---------------- 资金流 ----------------
def get_moneyflow(symbol: str, days: int = 20, date_iso: str | None = None):
    ts_code = to_ts_code(symbol)
    if _is_etf(ts_code):
        return []
    end = resolve_trade_date(date_iso)
    key = f"moneyflow:{ts_code}:{end}:{days}"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    start = (
        datetime.strptime(end, "%Y%m%d") - timedelta(days=int(days * 1.8))
    ).strftime("%Y%m%d")

    if not _should_use_tushare("moneyflow"):
        free_records = free_market_sources.free_get_moneyflow(ts_code, days, end)
        if free_records:
            _cache_set(key, free_records)
            return free_records
        raise TushareTokenRequiredError(
            "免费资金流接口暂不可用（可能因限频或网络波动）；"
            "如需稳定历史资金流，请自行注册 Tushare（按需充值积分）后填入 backend/.env 的 TUSHARE_TOKEN"
        )

    df = pro.moneyflow(ts_code=ts_code, start_date=start, end_date=end)
    if df is None or len(df) == 0:
        return []
    df = df.sort_values("trade_date").tail(days)

    records = []
    for _, r in df.iterrows():
        records.append(
            {
                "date": _format_date(r["trade_date"]),
                "net_mf_amount": _safe_float(r.get("net_mf_amount")),  # 万元
                "buy_sm_amount": _safe_float(r.get("buy_sm_amount")),
                "sell_sm_amount": _safe_float(r.get("sell_sm_amount")),
                "buy_md_amount": _safe_float(r.get("buy_md_amount")),
                "sell_md_amount": _safe_float(r.get("sell_md_amount")),
                "buy_lg_amount": _safe_float(r.get("buy_lg_amount")),  # 万元
                "sell_lg_amount": _safe_float(r.get("sell_lg_amount")),
                "buy_elg_amount": _safe_float(r.get("buy_elg_amount")),  # 特大单买
                "sell_elg_amount": _safe_float(r.get("sell_elg_amount")),
            }
        )
    _cache_set(key, records)
    return records


def get_moneyflow_by_date(trade_date: str) -> dict[str, dict]:
    """整市场按日资金流 → {symbol: {main, elg, sm}}（单位万元，6位代码键）。

    批量通道（2026-09-08 #22 主力吸筹引入）：pro.moneyflow(trade_date=...)
    单次返回全市场 ~5500 行，扫描侧 5 日窗 5 次调用收口——逐票 get_moneyflow
    对宇宙级扫描是 N 次调用，走不通。口径与 stock_strength._large_net 同源：
    主力净额 = 大单 + 特大单；散户代理 = 小单；主动净额(net_mf_amount) 是
    另一维度（封单是被动买入，涨停日常与主力净额反向），不混入。
    当日未发布/接口空 → {}（调用方按数据不足拦截，不猜零）。
    """
    key = f"moneyflow_date:{trade_date}"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    if not _should_use_tushare("moneyflow"):
        return {}
    df = pro.moneyflow(trade_date=trade_date)
    out: dict[str, dict] = {}
    if df is not None and len(df):
        for r in df.itertuples():
            ts_code = str(getattr(r, "ts_code", "") or "")
            sym = ts_code.split(".")[0]
            if len(sym) != 6 or not sym.isdigit():
                continue
            lg = (_safe_float(getattr(r, "buy_lg_amount", None)) or 0) - (
                _safe_float(getattr(r, "sell_lg_amount", None)) or 0
            )
            elg = (_safe_float(getattr(r, "buy_elg_amount", None)) or 0) - (
                _safe_float(getattr(r, "sell_elg_amount", None)) or 0
            )
            sm = (_safe_float(getattr(r, "buy_sm_amount", None)) or 0) - (
                _safe_float(getattr(r, "sell_sm_amount", None)) or 0
            )
            out[sym] = {"main": lg + elg, "elg": elg, "sm": sm}
    # 当日档 15:30~17:00 逐批发布，未发完时是半份数据且可变——短 TTL 让
    # 重试方（#22 错峰链）240 秒内拿到补全版；历史日不可变走默认长 TTL。
    ttl = 240.0 if trade_date == datetime.now(_CN_TZ).strftime("%Y%m%d") else float(CACHE_TTL)
    _cache_set(key, out, ttl=ttl)
    return out


_ETF_SECTOR_KEYWORDS = (
    ("半导体", ("半导体", "芯片")),
    ("通信", ("通信设备", "5G通信", "国证通信", "通信服务", "卫星通信", "科技传媒通信")),
    ("机器人", ("机器人", "工业母机")),
    ("人工智能", ("人工智能", "AI算力", "算力")),
    ("计算机", ("计算机", "软件")),
    ("消费电子", ("消费电子",)),
    ("证券", ("证券公司", "券商")),
    ("银行", ("银行",)),
    ("保险", ("保险",)),
    ("红利", ("红利", "高股息", "股息", "低波")),
    ("军工", ("军工", "国防", "航空航天")),
    ("光伏", ("光伏",)),
    ("锂电池", ("锂电", "电池主题", "电池产业")),
    ("新能源汽车", ("新能源汽车", "新能源车", "智能汽车")),
    ("风电", ("风电",)),
    ("储能", ("储能",)),
    ("电力", ("电力", "公用事业")),
    ("煤炭", ("煤炭",)),
    ("石油", ("石油", "油气")),
    ("有色金属", ("有色金属", "有色")),
    ("黄金", ("黄金",)),
    ("稀土", ("稀土",)),
    ("钢铁", ("钢铁",)),
    ("化工", ("化工", "化学制品")),
    ("农业", ("农业", "粮食")),
    ("养殖", ("养殖", "畜牧")),
    ("白酒", ("白酒", "中证酒", "酒ETF")),
    ("食品饮料", ("食品饮料", "食品")),
    ("家电", ("家电",)),
    ("创新药", ("创新药",)),
    ("医疗", ("医疗", "医药卫生")),
    ("医药", ("医药", "生物科技")),
    ("游戏", ("游戏", "动漫")),
    ("传媒", ("传媒",)),
    ("旅游", ("旅游",)),
    ("房地产", ("房地产", "地产")),
    ("建材", ("建筑材料", "建材")),
    ("交通运输", ("交通运输", "物流", "航空运输")),
    ("环保", ("环保", "环境治理")),
    ("消费", ("消费主题", "主要消费", "可选消费", "消费ETF", "消费50", "消费龙头")),
)

_ETF_EXCLUDED_KEYWORDS = (
    "港股", "恒生", "香港", "中概", "纳斯达克", "标普", "日经", "德国", "法国",
    "东南亚", "沙特", "印度", "美国", "海外", "全球", "沪深港", "沪港深", "非银行",
    "QDII", "中韩", "韩交所",
)

_SECTOR_INDUSTRY_ALIASES = {
    "通信": ("通信设备", "电信运营"),
    "机器人": ("专用机械", "机床制造", "工程机械", "机械基件"),
    "人工智能": ("软件服务", "IT设备", "互联网"),
    "计算机": ("软件服务", "IT设备"),
    "消费电子": ("元器件", "IT设备"),
    "白酒": ("白酒",),
    "军工": ("航空", "船舶", "运输设备"),
    "光伏": ("电气设备",),
    "锂电池": ("电气设备", "小金属"),
    "新能源汽车": ("汽车整车", "汽车配件", "电气设备"),
    "风电": ("电气设备",),
    "储能": ("电气设备",),
    "电力": ("火力发电", "水力发电", "新型电力", "供气供热"),
    "煤炭": ("煤炭开采", "焦炭加工"),
    "石油": ("石油开采", "石油加工", "石油贸易"),
    "黄金": ("黄金", "贵金属"),
    "银行": ("银行",),
    "有色金属": ("小金属", "铅锌", "铜", "铝"),
    "稀土": ("小金属",),
    "钢铁": ("普钢", "特种钢", "钢加工"),
    "化工": ("化工原料", "日用化工", "农药化肥", "染料涂料", "化纤"),
    "农业": ("农业综合", "种植业", "林业", "农用机械"),
    "养殖": ("饲料", "渔业"),
    "食品饮料": ("食品", "软饮料", "乳制品", "啤酒", "红黄酒"),
    "家电": ("家用电器",),
    "创新药": ("化学制药", "生物制药", "中成药"),
    "医疗": ("医疗保健", "医药商业"),
    "医药": ("化学制药", "生物制药", "中成药", "医疗保健", "医药商业"),
    "游戏": ("互联网",),
    "传媒": ("影视音像", "出版业", "广告包装"),
    "旅游": ("旅游景点", "旅游服务", "酒店餐饮"),
    "房地产": ("全国地产", "区域地产", "房产服务", "园区开发"),
    "建材": ("其他建材", "水泥", "玻璃", "陶瓷", "装修装饰"),
    "交通运输": ("仓储物流", "公共交通", "公路", "机场", "空运", "港口", "水运", "铁路", "路桥"),
    "环保": ("环境保护", "水务"),
    "消费": ("百货", "超市连锁", "其他商业", "食品", "家用电器", "服饰", "家居用品"),
}

_THEME_TEXT_KEYWORDS = {
    "半导体": ("半导体", "芯片", "存储", "晶圆", "封测", "光刻", "先进制程"),
    "通信": ("通信", "5g", "6g", "cpo", "光模块", "光通信", "卫星互联网", "射频"),
    "机器人": ("机器人", "人形机器人", "减速器", "丝杠", "工业母机"),
    "人工智能": ("人工智能", "ai", "大模型", "算力", "数据中心", "服务器"),
    "计算机": ("计算机", "软件", "信创", "操作系统", "数据库", "网络安全"),
    "消费电子": ("消费电子", "苹果产业链", "手机", "可穿戴", "智能终端"),
    "证券": ("证券", "券商", "资本市场改革"),
    "银行": ("银行", "存款利率", "净息差"),
    "保险": ("保险", "保费", "寿险"),
    "军工": ("军工", "国防", "航空航天", "商业航天", "无人机"),
    "光伏": ("光伏", "硅料", "硅片", "逆变器", "组件"),
    "锂电池": ("锂电", "电池", "固态电池", "电解液", "正极", "负极"),
    "新能源汽车": ("新能源汽车", "新能源车", "智能驾驶", "自动驾驶", "汽车零部件"),
    "风电": ("风电", "风机", "海上风电"),
    "储能": ("储能", "电网侧储能"),
    "电力": ("电力", "电网", "电改", "火电", "水电", "核电"),
    "煤炭": ("煤炭", "焦煤", "动力煤"),
    "石油": ("石油", "油气", "原油"),
    "有色金属": ("有色", "铜", "铝", "锌", "钴", "镍"),
    "黄金": ("黄金", "金价", "贵金属"),
    "稀土": ("稀土", "永磁"),
    "钢铁": ("钢铁", "粗钢", "特钢"),
    "化工": ("化工", "化学制品", "化纤", "农药", "化肥"),
    "农业": ("农业", "粮食", "种业", "农机"),
    "养殖": ("养殖", "猪价", "生猪", "鸡苗"),
    "白酒": ("白酒", "酒企"),
    "食品饮料": ("食品饮料", "食品", "饮料", "乳业"),
    "家电": ("家电", "家用电器"),
    "创新药": ("创新药", "新药", "临床试验", "license-out"),
    "医疗": ("医疗", "医疗器械", "医疗服务"),
    "医药": ("医药", "制药", "生物医药", "医保"),
    "游戏": ("游戏", "版号", "电竞"),
    "传媒": ("传媒", "影视", "广告", "短剧"),
    "旅游": ("旅游", "酒店", "景区", "免税"),
    "房地产": ("房地产", "地产", "商品房", "房贷"),
    "建材": ("建材", "水泥", "玻璃", "装修"),
    "交通运输": ("交通运输", "物流", "航空", "航运", "港口", "快递"),
    "环保": ("环保", "环境治理", "污水", "固废"),
    "消费": ("消费", "零售", "以旧换新", "国补"),
}


def list_theme_sectors() -> list[str]:
    return [sector for sector, _ in _ETF_SECTOR_KEYWORDS]


def suggest_theme_sectors(text: str, limit: int = 3) -> list[str]:
    """Suggest canonical sectors from pasted event text; the user remains the final editor."""
    normalized = (text or "").strip().lower()
    if not normalized:
        return []
    scores = []
    for sector in list_theme_sectors():
        terms = {sector, *_THEME_TEXT_KEYWORDS.get(sector, ())}
        for mapped_sector, keywords in _ETF_SECTOR_KEYWORDS:
            if mapped_sector == sector:
                terms.update(keywords)
                break
        matched = [term for term in terms if str(term).lower() in normalized]
        if matched:
            score = sum(max(1, len(str(term))) for term in matched)
            scores.append((score, max(len(str(term)) for term in matched), sector))
    scores.sort(key=lambda item: (-item[0], -item[1], item[2]))
    return [sector for _, _, sector in scores[:max(1, limit)]]


def _etf_sector(name: str) -> str | None:
    if any(keyword in name for keyword in _ETF_EXCLUDED_KEYWORDS):
        return None
    for sector, keywords in _ETF_SECTOR_KEYWORDS:
        if any(keyword in name for keyword in keywords):
            return sector
    return None


def _short_manager(name: str) -> str:
    for suffix in ("基金管理股份有限公司", "基金管理有限公司", "基金有限公司"):
        if name.endswith(suffix):
            return name[:-len(suffix)]
    return name


def _matching_industries(sector: str, available_industries: set[str]) -> tuple[str, ...]:
    aliases = (sector, *_SECTOR_INDUSTRY_ALIASES.get(sector, ()))
    return tuple(
        industry for industry in available_industries
        if any(alias == industry or alias in industry for alias in aliases)
    )


def _build_sector_market_stats(
    current_daily: pd.DataFrame,
    previous_daily: pd.DataFrame,
    stocks: pd.DataFrame,
) -> dict[str, dict]:
    stock_industries = stocks[["ts_code", "industry"]].copy()
    current = current_daily[["ts_code", "pct_chg", "amount"]].merge(
        stock_industries, on="ts_code", how="left"
    )
    previous = previous_daily[["ts_code", "pct_chg", "amount"]].merge(
        stock_industries, on="ts_code", how="left"
    )
    for frame in (current, previous):
        frame["pct_chg"] = pd.to_numeric(frame["pct_chg"], errors="coerce")
        frame["amount"] = pd.to_numeric(frame["amount"], errors="coerce").fillna(0)
        frame.dropna(subset=["industry"], inplace=True)
        frame.drop(frame[frame["industry"] == ""].index, inplace=True)

    available_industries = set(current["industry"].astype(str).unique())
    all_pct = pd.to_numeric(current_daily["pct_chg"], errors="coerce").dropna()
    previous_all_amount = float(pd.to_numeric(
        previous_daily["amount"], errors="coerce"
    ).fillna(0).sum())
    current_all_amount = float(pd.to_numeric(
        current_daily["amount"], errors="coerce"
    ).fillna(0).sum())
    stats = {
        "__all_a__": {
            "sector_pct_chg": round(float(all_pct.mean()), 2) if len(all_pct) else None,
            "sector_amount_change_pct": (
                round((current_all_amount / previous_all_amount - 1) * 100, 1)
                if previous_all_amount > 0 else None
            ),
            "sector_up_ratio": round(float((all_pct > 0).mean()) * 100, 1) if len(all_pct) else None,
            "sector_stocks": int(len(all_pct)),
            "matched_industries": [],
        }
    }
    for sector, _ in _ETF_SECTOR_KEYWORDS:
        industries = _matching_industries(sector, available_industries)
        if not industries:
            continue
        current_sector = current[current["industry"].isin(industries)]
        previous_sector = previous[previous["industry"].isin(industries)]
        valid_pct = current_sector["pct_chg"].dropna()
        previous_amount = float(previous_sector["amount"].sum())
        if current_sector.empty or valid_pct.empty:
            continue
        current_amount = float(current_sector["amount"].sum())
        stats[sector] = {
            "sector_pct_chg": round(float(valid_pct.mean()), 2),
            "sector_amount_change_pct": (
                round((current_amount / previous_amount - 1) * 100, 1)
                if previous_amount > 0 else None
            ),
            "sector_up_ratio": round(float((valid_pct > 0).mean()) * 100, 1),
            "sector_stocks": int(len(valid_pct)),
            "matched_industries": list(industries),
        }
    return stats


_FUND_SHARE_EMPTY_CACHE_TTL_S = 180.0
_FUND_SHARE_MIN_ROWS = 500


def _read_local_fund_share_frame(trade_date: str) -> pd.DataFrame | None:
    """2026-12-09 L2 进化审 P1-1：优先读取本地 SQLite 已归档(ready)的 etf_share_daily，
    打通 etf_share_review 与 tushare_client 双轨存储，消除历史日重复并发打 Tushare/交易所。"""
    try:
        from contextlib import closing
        with closing(db_get_conn()) as conn:
            status_row = conn.execute(
                "SELECT status FROM etf_share_days WHERE trade_date=?",
                (trade_date,),
            ).fetchone()
            if not status_row or str(status_row[0]) != "ready":
                return None
            rows = conn.execute(
                "SELECT ts_code, trade_date, fd_share FROM etf_share_daily WHERE trade_date=?",
                (trade_date,),
            ).fetchall()
        if len(rows) < _FUND_SHARE_MIN_ROWS:
            return None
        return pd.DataFrame(
            [(str(r[0]), str(r[1]), float(r[2])) for r in rows],
            columns=["ts_code", "trade_date", "fd_share"],
        )
    except Exception:
        return None


def _get_fund_share_frame(trade_date: str) -> pd.DataFrame:
    key = f"fund-share-frame:{trade_date}"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    local_frame = _read_local_fund_share_frame(trade_date)
    if local_frame is not None:
        _cache_set(key, local_frame)
        return local_frame
    frame = pro.fund_share(
        trade_date=trade_date,
        fields="ts_code,trade_date,fd_share",
    )
    if frame is None or len(frame) < _FUND_SHARE_MIN_ROWS:
        # 2026-12-09：Tushare fund_share 物理上滞后到 T+1 白天；当日缺档/半截档时自动回退
        # 沪深两所官网双所直连替补（日期强校验+双所齐备才放行，fail-closed）
        try:
            import exchange_etf_share
            ex_frame = exchange_etf_share.fetch_exchange_etf_shares(trade_date)
            if ex_frame is not None and len(ex_frame) >= _FUND_SHARE_MIN_ROWS:
                frame = ex_frame
        except Exception as exc:
            logger.warning("fund_share exchange fallback failed date=%s err=%s", trade_date, exc)
    if frame is None:
        frame = pd.DataFrame(columns=["ts_code", "trade_date", "fd_share"])
    # 空表/半截档只短缓存 180s，避免清算前锁死全晚导致发布后仍显示缺档
    if len(frame) < _FUND_SHARE_MIN_ROWS:
        _cache_set(key, frame, ttl=_FUND_SHARE_EMPTY_CACHE_TTL_S)
    else:
        _cache_set(key, frame)
    return frame


def _get_stock_daily_frame(trade_date: str) -> pd.DataFrame:
    key = f"stock-daily-frame-v3:{trade_date}"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    frame = None
    if _should_use_tushare("daily"):
        try:
            frame = pro.daily(
                trade_date=trade_date,
                fields="ts_code,trade_date,open,pre_close,pct_chg,amount,close,high,low,vol",
            )
        except TushareTokenRequiredError:
            frame = None
    if frame is None or len(frame) == 0:
        free_df = free_market_sources.free_get_stock_daily_frame(trade_date)
        if free_df is not None and len(free_df):
            for col in ("open", "pre_close", "high", "low", "vol"):
                if col not in free_df.columns:
                    free_df[col] = None
            frame = free_df
    if frame is None:
        frame = pd.DataFrame(
            columns=["ts_code", "trade_date", "open", "pre_close", "pct_chg", "amount", "close", "high", "low", "vol"]
        )
    if len(frame):
        _cache_set(key, frame)
    return frame


def _get_fund_daily_frame(trade_date: str) -> pd.DataFrame:
    key = f"fund-daily-frame:{trade_date}"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    frame = pro.fund_daily(
        trade_date=trade_date,
        fields="ts_code,trade_date,close,pct_chg,amount",
    )
    if frame is None:
        frame = pd.DataFrame(
            columns=["ts_code", "trade_date", "close", "pct_chg", "amount"]
        )
    _cache_set(key, frame)
    return frame


def _get_stock_moneyflow_frame(trade_date: str) -> pd.DataFrame:
    key = f"stock-moneyflow-frame:{trade_date}"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    frame = pro.moneyflow(
        trade_date=trade_date,
        fields=(
            "ts_code,trade_date,buy_lg_amount,sell_lg_amount,"
            "buy_elg_amount,sell_elg_amount"
        ),
    )
    if frame is None:
        frame = pd.DataFrame(columns=[
            "ts_code", "trade_date", "buy_lg_amount", "sell_lg_amount",
            "buy_elg_amount", "sell_elg_amount",
        ])
    _cache_set(key, frame)
    return frame



# 第三方向=进攻性资金出口。保险与银行同属避险阵营（02 区 L3 避险名单），
# 已移入防守篮子，不再作为"大金融分流"的进攻出口（2026-08-22 口径对齐）
# 第三套口径（_THIRD_FLOW_GROUPS 六阵营）已随第三出口退役（2026-10-15）：
# 确认条件实践中从未触发、groups 前端不渲染；资金去向改由九类互斥行业
# 阵营分布（style_rotation._build_camp_distribution）回答，全站只剩一套阵营口径。

_DEFENSE_FLOW_GROUPS = {
    "电力": "资源防守",
    "煤炭": "资源防守",
    "石油": "资源防守",
    "黄金": "资源防守",
    "银行": "高股息",
    "红利": "高股息",
    "消费": "消费防守",
    "白酒": "消费防守",
}

_TECHNOLOGY_EVIDENCE_GROUPS = (
    ("semiconductor", "半导体产业链", ("半导体",)),
    ("computing", "算力硬件", ("通信",)),
    ("ai_application", "AI应用", ("人工智能", "计算机")),
    ("smart_manufacturing", "智能制造", ("机器人",)),
    ("electronic_terminal", "电子终端", ("消费电子",)),
)

_DEFENSE_EVIDENCE_GROUPS = (
    ("resource", "资源防守", ("电力", "煤炭", "石油", "黄金")),
    ("dividend", "高股息", ("银行", "保险", "红利")),
    ("consumer", "消费防守", ("消费", "白酒")),
)

# Mutually exclusive industry buckets for the seven-day market rotation view.
# These use Tushare's single stock industry field; style baskets such as
# "defense" remain separate overlays and are never added to these totals.
_CORE_INDUSTRY_GROUPS = (
    ("technology", "科技", (
        "半导体", "元器件", "IT设备", "软件服务", "互联网", "通信设备", "电信运营",
        "专用机械", "机床制造", "机械基件", "电器仪表",
    )),
    ("finance", "金融", ("银行", "证券", "保险", "多元金融")),
    ("cyclical", "周期资源", (
        "煤炭开采", "焦炭加工", "石油开采", "石油加工", "石油贸易", "黄金",
        "小金属", "铅锌", "铜", "铝", "普钢", "特种钢", "钢加工", "化工原料",
        "化工机械", "化纤", "日用化工", "农药化肥", "染料涂料", "塑料", "橡胶",
        "矿物制品", "其他建材", "水泥", "玻璃", "陶瓷", "装修装饰",
    )),
    ("consumption", "消费", (
        "白酒", "啤酒", "红黄酒", "软饮料", "乳制品", "食品", "家用电器",
        "家居用品", "百货", "超市连锁", "其他商业", "商品城", "商贸代理", "批发业",
        "农业综合", "农用机械", "种植业", "林业", "渔业", "饲料", "服饰", "纺织",
        "旅游景点", "旅游服务", "酒店餐饮", "文教休闲", "影视音像", "广告包装", "出版业",
    )),
    ("healthcare", "医药", ("化学制药", "生物制药", "中成药", "医疗保健", "医药商业")),
    ("newenergy", "新能源", ("电气设备",)),
    ("military", "军工", ("航空", "船舶", "运输设备")),
    ("auto", "汽车", ("汽车整车", "汽车配件", "汽车服务", "摩托车")),
    ("electricity", "电力", ("火力发电", "水力发电", "新型电力")),
)


def _core_industry_group_codes(stocks: pd.DataFrame) -> dict[str, set[str]]:
    stock_industries = stocks[["ts_code", "industry"]].copy()
    stock_industries["industry"] = stock_industries["industry"].fillna("").astype(str)
    result: dict[str, set[str]] = {}
    assigned: set[str] = set()
    for key, _, industries in _CORE_INDUSTRY_GROUPS:
        codes = set(stock_industries.loc[
            stock_industries["industry"].isin(industries), "ts_code"
        ].astype(str))
        result[f"__core_{key}__"] = codes - assigned
        assigned.update(codes)
    # 兜底行：未入九类的行业（环保/建筑工程/工程机械/供气供热等 23 个行业约
    # 600+ 只）此前静默丢失——防守类公用行业走强在热力上完全不可见
    all_codes = set(stock_industries["ts_code"].astype(str))
    result["__core_other__"] = all_codes - assigned
    return result


def _core_industry_drilldown_codes(
    stocks: pd.DataFrame,
    core_industry_codes: dict[str, set[str]],
) -> tuple[dict[str, set[str]], list[dict[str, str]]]:
    """九类组内细分行业 → 股票代码，供热力下钻；键用 __ind_ 前缀防与行业名相撞。"""
    owner_by_code: dict[str, str] = {}
    for group_key, codes in core_industry_codes.items():
        for code in codes:
            owner_by_code[code] = group_key
    stock_industries = stocks[["ts_code", "industry"]].copy()
    stock_industries["industry"] = stock_industries["industry"].fillna("").astype(str)
    codes_by_industry: dict[str, set[str]] = {}
    for row in stock_industries.itertuples(index=False):
        industry = str(row.industry).strip()
        if not industry:
            continue
        code = str(row.ts_code)
        if code not in owner_by_code:
            continue
        codes_by_industry.setdefault(industry, set()).add(code)
    result: dict[str, set[str]] = {}
    meta: list[dict[str, str]] = []
    for industry in sorted(codes_by_industry):
        key = f"__ind_{len(result)}__"
        result[key] = codes_by_industry[industry]
        owner = owner_by_code[next(iter(codes_by_industry[industry]))]
        meta.append({"key": key, "industry": industry, "owner": owner})
    return result, meta


def _build_core_industry_rotation(
    active_dates: list[str],
    sector_stats_by_date: dict[str, dict],
    active_flow_by_date: dict[str, dict],
    group_codes: dict[str, set[str]],
    drilldown_meta: list[dict[str, str]] | None = None,
) -> dict:
    def complete_sum(values: list[float | None]) -> float | None:
        if not values or any(value is None for value in values):
            return None
        return round(sum(float(value) for value in values), 2)

    def drilldown_rows(core_key: str) -> dict:
        """组内细分行业逐日证据；按7日大单净额取前8，其余整行随包返回。

        排序键用7日与区块「九类七日交叉验证」主张对齐——今日单日口径会把
        七日强线（黄金/半导体式）整条折叠进汇总行；其余行业不再只给合计，
        rest_industries 携带完整行，前端「其余N个行业」可展开覆盖全局。
        """
        if not drilldown_meta:
            return {"industries": [], "rest_count": 0, "rest_industries": []}
        rows = []
        for meta in drilldown_meta:
            if meta.get("owner") != core_key:
                continue
            ind_key = meta["key"]
            days = []
            for date in active_dates:
                market = sector_stats_by_date.get(date, {}).get(ind_key) or {}
                active = active_flow_by_date.get(date, {}).get(ind_key) or {}
                days.append({
                    "trade_date": _format_date(date),
                    "flow_yi": active.get("large_order_net_yi"),
                    "flow_ratio": active.get("large_order_net_ratio"),
                    "sector_pct": market.get("sector_pct_chg"),
                })
            flows = [day["flow_yi"] for day in days]
            latest_market = sector_stats_by_date.get(active_dates[-1], {}).get(ind_key) or {}
            rows.append({
                "industry": meta["industry"],
                "stock_count": int(latest_market.get("sector_stocks") or len(group_codes.get(ind_key, set()))),
                "days": days,
                "flow_3d_yi": complete_sum(flows[-3:]),
                "flow_7d_yi": complete_sum(flows),
                "latest_flow_yi": days[-1]["flow_yi"] if days else None,
            })
        rows.sort(key=lambda row: (row["flow_7d_yi"] is None, -(row["flow_7d_yi"] or 0)))
        top = rows[:8]
        rest = rows[8:]
        rest_flow_3d = complete_sum([row["flow_3d_yi"] for row in rest])
        rest_flow_7d = complete_sum([row["flow_7d_yi"] for row in rest])
        return {
            "industries": top,
            "rest_count": len(rest),
            "rest_flow_3d_yi": rest_flow_3d,
            "rest_flow_7d_yi": rest_flow_7d,
            "rest_industries": rest,
        }

    groups = []
    # 其他（未分类）兜底行排在九类之后：环保/建筑/工程机械等此前静默丢失
    for key, label, _ in (*_CORE_INDUSTRY_GROUPS, ("other", "其他（未分类）", ())):
        group_key = f"__core_{key}__"
        days = []
        for date in active_dates:
            market = sector_stats_by_date.get(date, {}).get(group_key) or {}
            active = active_flow_by_date.get(date, {}).get(group_key) or {}
            days.append({
                "trade_date": _format_date(date),
                "flow_yi": active.get("large_order_net_yi"),
                "flow_ratio": active.get("large_order_net_ratio"),
                "coverage": active.get("large_order_coverage"),
                "amount_yi": active.get("covered_amount_yi"),
                "sector_pct": market.get("sector_pct_chg"),
                "up_ratio": market.get("sector_up_ratio"),
            })
        flows = [day["flow_yi"] for day in days]
        flow_7d = complete_sum(flows)
        flow_3d = complete_sum(flows[-3:])
        prior_4d = complete_sum(flows[:4])
        if flow_3d is not None and prior_4d is not None:
            if flow_3d > 0 >= prior_4d:
                trend = "reflow"
                trend_label = "近3日回流"
            elif flow_3d < 0 <= prior_4d:
                trend = "weakening"
                trend_label = "近3日转弱"
            elif flow_3d > 0 and prior_4d > 0:
                trend = "inflow"
                trend_label = "持续流入"
            elif flow_3d < 0 and prior_4d < 0:
                trend = "outflow"
                trend_label = "持续流出"
            else:
                trend = "mixed"
                trend_label = "方向反复"
        else:
            trend = "insufficient"
            trend_label = "数据不足"
        valid_flows = [float(value) for value in flows if value is not None]
        latest_market = sector_stats_by_date.get(active_dates[-1], {}).get(group_key) or {}
        groups.append({
            "key": key,
            "label": label,
            "stock_count": int(latest_market.get("sector_stocks") or len(group_codes.get(group_key, set()))),
            "flow_3d_yi": flow_3d,
            "flow_7d_yi": flow_7d,
            "inflow_days": sum(value > 0 for value in valid_flows),
            "outflow_days": sum(value < 0 for value in valid_flows),
            "valid_days": len(valid_flows),
            "trend": trend,
            "trend_label": trend_label,
            "days": days,
            "drilldown": drilldown_rows(group_key),
        })

    # 排名口径：大单净额占成交比例（跨体量可比），绝对净额只展示不参与排名。
    def ratio_today(group: dict) -> float:
        return group["days"][-1]["flow_ratio"] if group["days"] else None

    def ratio_3d(group: dict) -> float | None:
        days = group["days"][-3:]
        flow = complete_sum([day["flow_yi"] for day in days])
        amount = complete_sum([day["amount_yi"] for day in days])
        if flow is None or amount is None or amount <= 0:
            return None
        return round(flow / amount * 100, 2)

    def assign_rank(field: str, metric) -> None:
        ranked = sorted(
            range(len(groups)),
            key=lambda idx: (
                metric(groups[idx]) is None,
                -(metric(groups[idx]) or 0),
            ),
        )
        for position, idx in enumerate(ranked):
            groups[idx][field] = position + 1 if metric(groups[idx]) is not None else None

    assign_rank("rank_today", ratio_today)
    assign_rank("rank_3d", ratio_3d)
    for group in groups:
        group["ratio_3d"] = ratio_3d(group)
        # 正数 = 今日排名比3日站位靠前（跃升）；负数 = 退步
        if group["rank_today"] is not None and group["rank_3d"] is not None:
            group["rank_change"] = group["rank_3d"] - group["rank_today"]
        else:
            group["rank_change"] = None

    return {
        "trade_dates": [_format_date(date) for date in active_dates],
        "groups": groups,
        "method": "按Tushare股票唯一行业归属聚合大单主动净额；九类互斥，防守风格不参与行业合计；排名按大单净额占成交比例",
    }


def _get_recent_trade_dates(trade_date: str, count: int) -> list[str]:
    if _should_use_tushare("trade_cal"):
        try:
            start_date = (
                datetime.strptime(trade_date, "%Y%m%d") - timedelta(days=max(30, count * 3))
            ).strftime("%Y%m%d")
            calendar = pro.trade_cal(
                exchange="SSE",
                start_date=start_date,
                end_date=trade_date,
                is_open="1",
                fields="cal_date",
            )
            if calendar is None or len(calendar) == 0:
                return []
            dates = sorted(str(value) for value in calendar["cal_date"].tolist())
            return dates[-count:]
        except TushareTokenRequiredError:
            pass
    dates = free_market_sources.free_get_trade_dates(trade_date, limit=max(count + 10, 60))
    return [d for d in dates if d <= trade_date][-count:]


def _get_dividend_index_codes(trade_date: str) -> set[str]:
    """Latest published CSI Dividend constituents on or before the trade date."""
    if not _should_use_tushare("index_weight"):
        return set()
    key = f"dividend-index-codes:{trade_date}"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    start_date = (
        datetime.strptime(trade_date, "%Y%m%d") - timedelta(days=550)
    ).strftime("%Y%m%d")
    weights = pro.index_weight(
        index_code="000922.CSI",
        start_date=start_date,
        end_date=trade_date,
    )
    if weights is None or len(weights) == 0:
        codes: set[str] = set()
    else:
        latest = str(weights["trade_date"].astype(str).max())
        codes = set(weights.loc[
            weights["trade_date"].astype(str) == latest, "con_code"
        ].astype(str))
    _cache_set(key, codes)
    return codes


def _get_valid_sector_etf_flows(
    trade_dates: list[str],
    sectors: tuple[str, ...],
) -> tuple[pd.DataFrame, dict[str, int], int]:
    """Return sector ETF share flows with split and turnover anomalies removed."""
    columns = ["sector", "flow_date", "etf_net_inflow_yi", "valid_etf_count"]
    if len(trade_dates) < 2:
        return pd.DataFrame(columns=columns), {}, 0

    basic = _get_etf_list()
    if basic is None or len(basic) == 0:
        return pd.DataFrame(columns=columns), {}, 0
    eligible = basic[["ts_code", "name"]].copy()
    eligible["sector"] = eligible["name"].astype(str).map(_etf_sector)
    eligible = eligible[eligible["sector"].isin(sectors)].copy()
    if eligible.empty:
        return pd.DataFrame(columns=columns), {}, 0

    eligible_codes = set(eligible["ts_code"].astype(str))
    sector_by_code = eligible.set_index("ts_code")["sector"].to_dict()
    sector_etf_counts = {
        str(sector): int(count)
        for sector, count in eligible.groupby("sector")["ts_code"].nunique().items()
    }
    # 同上：份额/基金日线帧并发预取，配对循环只做本地聚合（2026-08-30 超时整改）
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=8) as share_pool:
        shares = dict(zip(
            trade_dates, share_pool.map(_get_fund_share_frame, trade_dates),
        ))
    with ThreadPoolExecutor(max_workers=8) as daily_pool:
        fund_daily_by_date = dict(zip(
            trade_dates[1:], daily_pool.map(_get_fund_daily_frame, trade_dates[1:]),
        ))
    valid_frames = []
    anomaly_count = 0
    for previous_date, current_date in zip(trade_dates, trade_dates[1:]):
        previous_share = shares.get(previous_date)
        current_share = shares.get(current_date)
        current_daily = fund_daily_by_date.get(current_date)
        if any(
            frame is None or len(frame) == 0
            for frame in (previous_share, current_share, current_daily)
        ):
            continue
        merged = (
            current_share[["ts_code", "fd_share"]]
            .rename(columns={"fd_share": "current_share"})
            .merge(
                previous_share[["ts_code", "fd_share"]].rename(
                    columns={"fd_share": "previous_share"}
                ),
                on="ts_code",
            )
            .merge(
                current_daily[["ts_code", "close", "amount"]],
                on="ts_code",
            )
        )
        merged = merged[
            merged["ts_code"].astype(str).isin(eligible_codes)
        ].copy()
        if merged.empty:
            continue
        for column in ("current_share", "previous_share", "close", "amount"):
            merged[column] = pd.to_numeric(merged[column], errors="coerce")
        merged["share_ratio"] = merged["current_share"] / merged["previous_share"]
        merged["etf_net_inflow_yi"] = (
            (merged["current_share"] - merged["previous_share"])
            * merged["close"] / 10000.0
        )
        merged["amount_yi"] = merged["amount"].fillna(0) / 100000.0
        merged["flow_anomaly"] = (
            merged["previous_share"].isna()
            | merged["current_share"].isna()
            | merged["close"].isna()
            | (merged["previous_share"] <= 0)
            | (merged["share_ratio"] < 0.5)
            | (merged["share_ratio"] > 2.0)
            | (
                merged["etf_net_inflow_yi"].abs()
                > (merged["amount_yi"] * 8).clip(lower=50)
            )
        )
        anomaly_count += int(merged["flow_anomaly"].sum())
        valid = merged.loc[~merged["flow_anomaly"]].copy()
        if valid.empty:
            continue
        valid["sector"] = valid["ts_code"].astype(str).map(sector_by_code)
        valid["flow_date"] = current_date
        valid_frames.append(valid[[
            "sector", "flow_date", "ts_code", "etf_net_inflow_yi",
        ]])

    if not valid_frames:
        return pd.DataFrame(columns=columns), sector_etf_counts, anomaly_count
    history = pd.concat(valid_frames, ignore_index=True)
    daily = (
        history.groupby(["sector", "flow_date"], as_index=False)
        .agg(
            etf_net_inflow_yi=("etf_net_inflow_yi", "sum"),
            valid_etf_count=("ts_code", "nunique"),
        )
    )
    return daily, sector_etf_counts, anomaly_count


def _sector_group_codes(
    stocks: pd.DataFrame,
    sectors: tuple[str, ...],
    trade_date: str,
) -> dict[str, set[str]]:
    stock_industries = stocks[["ts_code", "industry"]].copy()
    stock_industries["industry"] = stock_industries["industry"].fillna("").astype(str)
    available = set(stock_industries.loc[
        stock_industries["industry"] != "", "industry"
    ].unique())
    codes: dict[str, set[str]] = {}
    for sector in sectors:
        if sector == "红利":
            codes[sector] = _get_dividend_index_codes(trade_date)
            continue
        industries = _matching_industries(sector, available)
        codes[sector] = set(stock_industries.loc[
            stock_industries["industry"].isin(industries), "ts_code"
        ].astype(str))
    return codes


def _rotation_group_codes(
    stocks: pd.DataFrame,
    trade_date: str,
) -> dict[str, set[str]]:
    codes = _sector_group_codes(stocks, _ROTATION_FLOW_SECTORS, trade_date)
    codes["__technology__"] = set().union(*(
        codes[sector] for sector in _TECHNOLOGY_FLOW_SECTORS
    ))
    codes["__defense__"] = set().union(*(
        codes[sector] for sector in _DEFENSE_FLOW_SECTORS
    ))
    for side, groups in (
        ("technology", _TECHNOLOGY_EVIDENCE_GROUPS),
        ("defense", _DEFENSE_EVIDENCE_GROUPS),
    ):
        for key, _, sectors in groups:
            codes[f"__{side}_{key}__"] = set().union(*(
                codes[sector] for sector in sectors
            ))
    return codes


def _rotation_group_market_stats(
    daily_stats: dict[str, dict],
    group: str,
) -> dict | None:
    """Return the deduplicated stock union, never an overlapping child average."""
    group_stats = daily_stats.get(group)
    if group_stats is None:
        return None
    return {
        "sector_pct_chg": group_stats.get("sector_pct_chg"),
        "sector_up_ratio": group_stats.get("sector_up_ratio"),
        "sector_stocks": group_stats.get("sector_stocks", 0),
    }


def _build_rotation_market_stats(
    daily: pd.DataFrame,
    group_codes: dict[str, set[str]],
) -> dict[str, dict]:
    if daily is None or len(daily) == 0:
        return {}
    frame = daily[["ts_code", "pct_chg", "amount"]].copy()
    frame["ts_code"] = frame["ts_code"].astype(str)
    frame["pct_chg"] = pd.to_numeric(frame["pct_chg"], errors="coerce")
    frame["amount"] = pd.to_numeric(frame["amount"], errors="coerce").fillna(0)
    result = {}
    for group, codes in group_codes.items():
        selected = frame[frame["ts_code"].isin(codes)]
        valid_pct = selected["pct_chg"].dropna()
        if valid_pct.empty:
            continue
        result[group] = {
            "sector_pct_chg": round(float(valid_pct.mean()), 2),
            "sector_up_ratio": round(float((valid_pct > 0).mean()) * 100, 1),
            "sector_stocks": int(len(valid_pct)),
            "sector_amount_yi": round(float(selected["amount"].sum()) / 100000.0, 2),
        }
    return result


def _build_rotation_active_flow_stats(
    moneyflow: pd.DataFrame,
    daily: pd.DataFrame,
    group_codes: dict[str, set[str]],
) -> dict[str, dict]:
    if moneyflow is None or len(moneyflow) == 0 or daily is None or len(daily) == 0:
        return {}
    columns = (
        "buy_lg_amount", "sell_lg_amount",
        "buy_elg_amount", "sell_elg_amount",
    )
    flow = moneyflow[["ts_code", *columns]].copy()
    flow["ts_code"] = flow["ts_code"].astype(str)
    flow["has_moneyflow"] = True
    for column in columns:
        flow[column] = pd.to_numeric(flow[column], errors="coerce").fillna(0)
    flow["large_order_net_yi"] = (
        flow["buy_lg_amount"] + flow["buy_elg_amount"]
        - flow["sell_lg_amount"] - flow["sell_elg_amount"]
    ) / 10000.0

    market = daily[["ts_code", "amount"]].copy()
    market["ts_code"] = market["ts_code"].astype(str)
    market["amount"] = pd.to_numeric(market["amount"], errors="coerce").fillna(0)
    merged = market.merge(
        flow[["ts_code", "large_order_net_yi", "has_moneyflow"]],
        on="ts_code",
        how="left",
    )
    merged["has_moneyflow"] = merged["has_moneyflow"].fillna(False).astype(bool)

    result = {}
    for group, codes in group_codes.items():
        selected = merged[merged["ts_code"].isin(codes)]
        if selected.empty:
            continue
        covered = selected[selected["has_moneyflow"]].copy()
        amount_yi = float(covered["amount"].sum()) / 100000.0 if not covered.empty else 0.0
        net_yi = (
            float(covered["large_order_net_yi"].sum())
            if not covered.empty else None
        )
        result[group] = {
            "large_order_net_yi": round(net_yi, 2) if net_yi is not None else None,
            "large_order_net_ratio": (
                round(net_yi / amount_yi * 100, 2)
                if net_yi is not None and amount_yi > 0 else None
            ),
            "large_order_coverage": round(
                float(selected["has_moneyflow"].mean()) * 100, 1
            ),
            "covered_amount_yi": round(amount_yi, 2),
        }
    return result




def _classify_sector_rotation_flow(
    side: str,
    flow_values: list[float | None],
    large_order_values: list[float | None],
    sector_returns: list[float | None],
    sector_return_7d: float | None,
    relative_strength_7d: float | None,
    latest_up_ratio: float | None,
) -> tuple[str, str, str]:
    if (
        len(sector_returns) != 7
        or any(value is None for value in sector_returns)
        or sector_return_7d is None
        or relative_strength_7d is None
        or latest_up_ratio is None
    ):
        return "insufficient", "数据不足", "7个交易日数据不完整，暂不判断。"

    flows = [float(value) for value in flow_values if value is not None]
    large_orders = [float(value) for value in large_order_values if value is not None]
    net_flow = sum(flows) if flows else None
    recent_flow = (
        sum(float(value) for value in flow_values[-3:] if value is not None)
        if all(value is not None for value in flow_values[-3:]) else None
    )
    prior_flow = (
        sum(float(value) for value in flow_values[:4] if value is not None)
        if all(value is not None for value in flow_values[:4]) else None
    )
    latest_return = float(sector_returns[-1])
    latest_large = large_order_values[-1] if large_order_values else None
    latest_etf = flow_values[-1] if flow_values else None
    recent_return = _compound_return(sector_returns[-3:]) or 0.0
    price_confirmed = (
        sector_return_7d > 0
        and relative_strength_7d > 0
        and latest_up_ratio >= 50
    )

    if latest_return < 0 and latest_up_ratio < 40:
        if latest_large is not None and latest_large < 0:
            return "active_retreat", "主动撤退", "价格、广度与大单主动净额同向转弱，反弹先按兑现看。"
        if latest_large is not None and latest_large > 0:
            return "passive_absorption", "被动承接", "板块下跌且广度弱，大单净买只能视为被动承接，不能当成回流。"
    if latest_return > 0 and latest_up_ratio >= 55:
        if latest_large is not None and latest_large > 0:
            label = "防守回流" if side == "defense" else "主动回流"
            return "confirmed_reflow", label, "价格、上涨家数与大单主动净额同步转强，回流得到确认。"
        if latest_large is not None and latest_large < 0:
            return "profit_taking", "冲高兑现", "板块上涨但大单主动净额流出，强势中有兑现，不追一致。"

    if (
        net_flow is not None
        and net_flow < 0
        and recent_flow is not None
        and recent_flow < 0
        and sector_return_7d < 0
        and relative_strength_7d < 0
    ):
        return "persistent_outflow", "持续撤退", "资金、价格和相对强度同向走弱，继续等。"
    if (
        net_flow is not None and recent_flow is not None
        and sector_return_7d > 0 and net_flow < 0 and recent_flow < 0
    ):
        return "distribution_risk", "价强资退", "价格仍强但ETF份额资金流出，警惕派发。"
    if (
        net_flow is not None and net_flow > 0
        and recent_flow is not None and prior_flow is not None
        and (
            recent_flow < 0
            or recent_flow / 3 < prior_flow / 4 - max(0.5, abs(prior_flow / 4) * 0.3)
        )
    ):
        return "inflow_weakening", "流入衰减", "7日仍净流入，但近3日日均明显弱于前4日，防守观察。"
    if (
        (net_flow is None or net_flow <= 0 or sector_return_7d <= 0)
        and recent_flow is not None and recent_flow > 0
        and recent_return > 0
        and latest_up_ratio >= 45
    ):
        return "bottom_absorption", "底部承接", "近3日资金转正并有价格承接，仍按修复看，等待强度确认。"
    if (
        recent_flow is not None and prior_flow is not None
        and recent_flow / 3 > 0
        and recent_flow / 3 > prior_flow / 4 + max(0.5, abs(prior_flow / 4) * 0.3)
        and recent_return > 0
        and latest_up_ratio >= 50
    ):
        return "inflow_accelerating", "流入加速", "资金正在提速，价格尚未完全确认，先观察承接。"
    if (
        net_flow is not None and net_flow > 0
        and sum(value > 0 for value in flows) >= 5
        and recent_flow is not None and recent_flow >= 0 and price_confirmed
    ):
        return "confirmed_inflow", "持续流入", "资金、价格、相对强度和广度共振，主线确认。"
    if latest_etf is not None and latest_etf > 0 and latest_return < 0:
        return "passive_absorption", "被动承接", "ETF份额增加但价格未确认，只算被动承接。"
    if latest_large is not None and latest_large > 0 and latest_return <= 0:
        return "passive_absorption", "被动承接", "大单净买未带动价格转强，只算被动承接。"
    if large_orders and sum(large_orders) < 0 and sector_return_7d > 0:
        return "profit_taking", "冲高兑现", "7日价格仍强但大单主动净额为负，注意兑现压力。"
    return "mixed", "方向反复", "资金与价格未形成连续共振，继续等。"




# 第三出口两段汇总（直连快照版 + 历史版）已随第三出口退役（2026-10-15）：
# 确认条件（score≥25+3日连续+主动资金/价格/覆盖四重门槛）实践中从未触发，
# groups 前端不渲染；资金去向改由九类阵营分布回答，见 style_rotation。


def _attach_rotation_source_overlay(result: dict, trade_date: str) -> dict:
    """Add current-session confirmation sources without freezing them in the 1h core cache."""
    try:
        latest_trade_date = resolve_trade_date(None)
        direct_snapshot = market_sources.get_eastmoney_sector_fund_snapshot(
            _format_date(trade_date),
            _format_date(latest_trade_date),
        )
    except Exception as exc:
        direct_snapshot = {
            "status": "unavailable",
            "status_label": "直连资金暂不可用",
            "trade_date": _format_date(trade_date),
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "source": "eastmoney_sector_fund_flow",
            "source_label": "东方财富板块主力资金",
            "method": "当日/5日/10日主力净额 + 板块涨跌 + 上涨家数",
            "detail": str(exc),
            "items": [],
        }
    # 第三出口分流的状态改写已随第三出口退役（2026-10-15）：风格状态只由
    # 科技/价值侧引擎 + 滞后产生；资金去向看九类阵营分布（camp_distribution）。
    return {
        **result,
        "direct_sector_funds": direct_snapshot,
        "source_routing": market_sources.build_source_routing(direct_snapshot),
    }


def get_technology_flow_7d(
    date_iso: str | None = None,
    *,
    include_live_overlay: bool = True,
) -> dict:
    """Technology versus defense style rotation engine with seven-day evidence."""
    trade_date = resolve_trade_date(date_iso)
    key = f"technology-defense-flow-v7:{trade_date}"
    cached = _cache_get(key)
    if cached is None:
        cached = _tech_flow_flight.do(key, lambda: _compute_technology_flow_7d_core(trade_date, key))
    if include_live_overlay:
        return _attach_rotation_source_overlay(cached, trade_date)
    return cached


def _compute_technology_flow_7d_core(trade_date: str, key: str) -> dict:
    cached = _cache_get(key)
    if cached is not None:
        return cached

    trade_dates = _get_recent_trade_dates(trade_date, 21)
    if len(trade_dates) < 8:
        raise ValueError("缺少连续8个交易日，无法计算7日资金序列")

    stocks = _get_stock_list()[["ts_code", "industry"]].copy()
    group_codes = _rotation_group_codes(stocks, trade_date)
    core_industry_codes = _core_industry_group_codes(stocks)
    group_codes.update(core_industry_codes)
    # 九类热力下钻：组内细分行业也进同一套聚合（__ind_ 前缀键，不影响既有消费方）
    drilldown_codes, drilldown_meta = _core_industry_drilldown_codes(stocks, core_industry_codes)
    all_group_codes = {**group_codes, **drilldown_codes}
    # 21 个交易日日线帧逐日串行=7日引擎冷缓存最大耗时项（实测 ~46s，判词
    # workbench 的 rotation 腿）：并发拉取。帧缓存自带锁、tushare 只读接口
    # 线程安全，最坏重复拉取无正确性风险（2026-08-30 超时整改）
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=8) as frame_pool:
        stock_daily_by_date = dict(zip(
            trade_dates, frame_pool.map(_get_stock_daily_frame, trade_dates),
        ))
    sector_stats_by_date = {}
    for previous_date, current_date in zip(trade_dates, trade_dates[1:]):
        previous_frame = stock_daily_by_date[previous_date]
        current_frame = stock_daily_by_date[current_date]
        if len(previous_frame) == 0 or len(current_frame) == 0:
            continue
        sector_stats = _build_sector_market_stats(
            current_frame, previous_frame, stocks
        )
        sector_stats.update(_build_rotation_market_stats(current_frame, all_group_codes))
        sector_stats_by_date[current_date] = sector_stats

    history_dates = trade_dates[1:]
    active_dates = history_dates[-7:]
    with ThreadPoolExecutor(max_workers=8) as flow_pool:
        moneyflow_frames = dict(zip(
            history_dates, flow_pool.map(_get_stock_moneyflow_frame, history_dates),
        ))
    active_flow_by_date = {
        date: _build_rotation_active_flow_stats(
            moneyflow_frames[date], stock_daily_by_date[date], all_group_codes
        )
        for date in history_dates
    }
    core_industry_rotation = _build_core_industry_rotation(
        active_dates,
        sector_stats_by_date,
        active_flow_by_date,
        all_group_codes,
        drilldown_meta,
    )
    sector_daily, sector_etf_counts, anomaly_count = _get_valid_sector_etf_flows(
        trade_dates, _ROTATION_FLOW_SECTORS
    )
    flow_lookup = {
        (str(row["sector"]), str(row["flow_date"])): {
            "flow": round(float(row["etf_net_inflow_yi"]), 2),
            "valid_etf_count": int(row["valid_etf_count"]),
        }
        for _, row in sector_daily.iterrows()
    }
    all_a_returns = [
        (
            sector_stats_by_date.get(date, {})
            .get("__all_a__", {})
            .get("sector_pct_chg")
        )
        for date in active_dates
    ]
    all_a_return_7d = _compound_return(all_a_returns)

    def build_item(sector: str, side: str) -> dict:
        flow_values = [
            flow_lookup.get((sector, date), {}).get("flow")
            for date in active_dates
        ]
        large_order_stats = [
            active_flow_by_date.get(date, {}).get(sector)
            for date in active_dates
        ]
        large_order_values = [
            stats.get("large_order_net_yi") if stats else None
            for stats in large_order_stats
        ]
        sector_stats = [
            sector_stats_by_date.get(date, {}).get(sector)
            for date in active_dates
        ]
        sector_returns = [
            item.get("sector_pct_chg") if item else None
            for item in sector_stats
        ]
        sector_return_7d = _compound_return(sector_returns)
        relative_strength_7d = (
            round(sector_return_7d - all_a_return_7d, 2)
            if sector_return_7d is not None and all_a_return_7d is not None
            else None
        )
        valid_flows = [float(value) for value in flow_values if value is not None]
        recent_values = flow_values[-3:]
        prior_values = flow_values[:4]
        recent_3d_flow = (
            round(sum(float(value) for value in recent_values if value is not None), 2)
            if all(value is not None for value in recent_values) else None
        )
        prior_4d_flow = (
            round(sum(float(value) for value in prior_values if value is not None), 2)
            if all(value is not None for value in prior_values) else None
        )
        flow_change = (
            round(recent_3d_flow / 3 - prior_4d_flow / 4, 2)
            if recent_3d_flow is not None and prior_4d_flow is not None
            else None
        )
        latest_stats = sector_stats[-1] if sector_stats else None
        latest_up_ratio = latest_stats.get("sector_up_ratio") if latest_stats else None
        state, state_label, conclusion = _classify_sector_rotation_flow(
            side,
            flow_values,
            large_order_values,
            sector_returns,
            sector_return_7d,
            relative_strength_7d,
            latest_up_ratio,
        )
        days = []
        for index, date in enumerate(active_dates):
            day_stats = sector_stats[index]
            sector_pct = day_stats.get("sector_pct_chg") if day_stats else None
            all_a_pct = all_a_returns[index]
            days.append({
                "trade_date": _format_date(date),
                "flow_yi": flow_values[index],
                "valid_etf_count": flow_lookup.get((sector, date), {}).get(
                    "valid_etf_count", 0
                ),
                "sector_pct": sector_pct,
                "all_a_pct": all_a_pct,
                "relative_pct": (
                    round(float(sector_pct) - float(all_a_pct), 2)
                    if sector_pct is not None and all_a_pct is not None else None
                ),
                "up_ratio": day_stats.get("sector_up_ratio") if day_stats else None,
                "large_order_net_yi": (
                    large_order_stats[index].get("large_order_net_yi")
                    if large_order_stats[index] else None
                ),
                "large_order_net_ratio": (
                    large_order_stats[index].get("large_order_net_ratio")
                    if large_order_stats[index] else None
                ),
            })

        valid_large_orders = [
            float(value) for value in large_order_values if value is not None
        ]
        latest_large_stats = large_order_stats[-1] if large_order_stats else None
        return {
            "sector": sector,
            "side": side,
            "cluster": (
                _DEFENSE_FLOW_GROUPS.get(sector, "防守")
                if side == "defense" else "科技进攻"
            ),
            "state": state,
            "state_label": state_label,
            "conclusion": conclusion,
            "net_flow_7d_yi": round(sum(valid_flows), 2) if valid_flows else None,
            "valid_flow_days": len(valid_flows),
            "sector_etf_count": sector_etf_counts.get(sector, 0),
            "inflow_days_7d": sum(value > 0 for value in valid_flows),
            "outflow_days_7d": sum(value < 0 for value in valid_flows),
            "recent_3d_flow_yi": recent_3d_flow,
            "prior_4d_flow_yi": prior_4d_flow,
            "flow_change_yi": flow_change,
            "sector_return_7d": sector_return_7d,
            "all_a_return_7d": all_a_return_7d,
            "relative_strength_7d": relative_strength_7d,
            "latest_up_ratio": latest_up_ratio,
            "latest_sector_pct": (
                latest_stats.get("sector_pct_chg") if latest_stats else None
            ),
            "large_order_net_7d_yi": (
                round(sum(valid_large_orders), 2) if valid_large_orders else None
            ),
            "large_order_inflow_days_7d": sum(
                value > 0 for value in valid_large_orders
            ),
            "large_order_outflow_days_7d": sum(
                value < 0 for value in valid_large_orders
            ),
            "latest_large_order_net_yi": (
                latest_large_stats.get("large_order_net_yi")
                if latest_large_stats else None
            ),
            "latest_large_order_net_ratio": (
                latest_large_stats.get("large_order_net_ratio")
                if latest_large_stats else None
            ),
            "large_order_coverage": (
                latest_large_stats.get("large_order_coverage")
                if latest_large_stats else None
            ),
            "days": days,
        }

    technology_items = [
        build_item(sector, "technology") for sector in _TECHNOLOGY_FLOW_SECTORS
    ]
    defense_items = [
        build_item(sector, "defense") for sector in _DEFENSE_FLOW_SECTORS
    ]

    def build_basket(side: str, sectors: tuple[str, ...], group: str) -> dict:
        market_stats = []
        for date in active_dates:
            daily_stats = sector_stats_by_date.get(date, {})
            market_stats.append(
                _rotation_group_market_stats(daily_stats, group)
            )
        returns = [
            stats.get("sector_pct_chg") if stats else None for stats in market_stats
        ]
        large_stats = [
            active_flow_by_date.get(date, {}).get(group) for date in active_dates
        ]
        large_values = [
            stats.get("large_order_net_yi") if stats else None
            for stats in large_stats
        ]
        etf_values = []
        etf_counts = []
        for date in active_dates:
            daily_values = [
                flow_lookup.get((sector, date), {}).get("flow") for sector in sectors
            ]
            valid_values = [
                float(value) for value in daily_values if value is not None
            ]
            etf_values.append(round(sum(valid_values), 2) if valid_values else None)
            etf_counts.append(sum(
                flow_lookup.get((sector, date), {}).get("valid_etf_count", 0)
                for sector in sectors
            ))

        return_7d = _compound_return(returns)
        relative_7d = (
            round(return_7d - all_a_return_7d, 2)
            if return_7d is not None and all_a_return_7d is not None else None
        )
        latest_market = market_stats[-1] if market_stats else None
        latest_large = large_stats[-1] if large_stats else None
        valid_large = [float(value) for value in large_values if value is not None]
        valid_etf = [float(value) for value in etf_values if value is not None]
        state, state_label, conclusion = _classify_sector_rotation_flow(
            side,
            etf_values,
            large_values,
            returns,
            return_7d,
            relative_7d,
            latest_market.get("sector_up_ratio") if latest_market else None,
        )
        days = []
        for index, date in enumerate(active_dates):
            market = market_stats[index]
            active = large_stats[index]
            days.append({
                "trade_date": _format_date(date),
                "sector_pct": market.get("sector_pct_chg") if market else None,
                "up_ratio": market.get("sector_up_ratio") if market else None,
                "large_order_net_yi": (
                    active.get("large_order_net_yi") if active else None
                ),
                "large_order_net_ratio": (
                    active.get("large_order_net_ratio") if active else None
                ),
                "etf_flow_yi": etf_values[index],
                "valid_etf_count": etf_counts[index],
            })
        return {
            "side": side,
            "state": state,
            "state_label": state_label,
            "conclusion": conclusion,
            "sector_count": len(sectors),
            "stock_count": latest_market.get("sector_stocks", 0) if latest_market else 0,
            "latest_sector_pct": (
                latest_market.get("sector_pct_chg") if latest_market else None
            ),
            "latest_up_ratio": (
                latest_market.get("sector_up_ratio") if latest_market else None
            ),
            "sector_return_7d": return_7d,
            "relative_strength_7d": relative_7d,
            "latest_large_order_net_yi": (
                latest_large.get("large_order_net_yi") if latest_large else None
            ),
            "latest_large_order_net_ratio": (
                latest_large.get("large_order_net_ratio") if latest_large else None
            ),
            "large_order_net_7d_yi": (
                round(sum(valid_large), 2) if valid_large else None
            ),
            "latest_etf_flow_yi": etf_values[-1] if etf_values else None,
            "etf_flow_7d_yi": round(sum(valid_etf), 2) if valid_etf else None,
            "days": days,
        }

    technology_basket = build_basket(
        "technology", _TECHNOLOGY_FLOW_SECTORS, "__technology__"
    )
    defense_basket = build_basket(
        "defense", _DEFENSE_FLOW_SECTORS, "__defense__"
    )

    def build_evidence_groups(side: str, specs: tuple) -> list[dict]:
        groups = []
        for key, label, sectors in specs:
            basket = build_basket(
                side, sectors, f"__{side}_{key}__"
            )
            groups.append({
                **basket,
                "key": key,
                "label": label,
                "member_sectors": list(sectors),
            })
        return groups

    technology_groups = build_evidence_groups(
        "technology", _TECHNOLOGY_EVIDENCE_GROUPS
    )
    defense_groups = build_evidence_groups(
        "defense", _DEFENSE_EVIDENCE_GROUPS
    )

    # 旧版（V1）两篮子当日分类与结论文案已删（2026-10-15）：紧随其后
    # 即被 style_engine（v2.1）整体覆写，属死计算；风格状态/判词以引擎为准。

    style_engine = style_rotation._build_style_rotation_engine(
        history_dates,
        sector_stats_by_date,
        active_flow_by_date,
        flow_lookup,
        sector_etf_counts,
    )
    camp_distribution = style_rotation._build_camp_distribution(core_industry_rotation)
    rotation_state = style_engine["current_state"]
    rotation_state_label = style_engine["current_state_label"]
    rotation_conclusion = style_engine["conclusion"]
    for basket, side in (
        (technology_basket, "technology"),
        (defense_basket, "defense"),
    ):
        side_score = style_engine[side]
        basket.update({
            "style_score": side_score["score"],
            "score_confidence": side_score["confidence"],
            "score_components": side_score["components"],
            "lifecycle_state": side_score["lifecycle_state"],
            "lifecycle_label": side_score["lifecycle_label"],
            "relative_strength_20d": side_score["relative_20d"],
            "large_order_coverage": side_score["large_order_coverage"],
            "valid_etf_count": side_score["valid_etf_count"],
        })

    rotation_days = []
    for index, date in enumerate(active_dates):
        tech_day = technology_basket["days"][index]
        defense_day = defense_basket["days"][index]
        tech_pct = tech_day["sector_pct"]
        defense_pct = defense_day["sector_pct"]
        rotation_days.append({
            "trade_date": _format_date(date),
            "technology_pct": tech_pct,
            "defense_pct": defense_pct,
            "defense_advantage_pct": (
                round(float(defense_pct) - float(tech_pct), 2)
                if defense_pct is not None and tech_pct is not None else None
            ),
            "technology_up_ratio": tech_day["up_ratio"],
            "defense_up_ratio": defense_day["up_ratio"],
            "technology_large_order_net_yi": tech_day["large_order_net_yi"],
            "defense_large_order_net_yi": defense_day["large_order_net_yi"],
            "technology_large_order_net_ratio": tech_day["large_order_net_ratio"],
            "defense_large_order_net_ratio": defense_day["large_order_net_ratio"],
            "technology_etf_flow_yi": tech_day["etf_flow_yi"],
            "defense_etf_flow_yi": defense_day["etf_flow_yi"],
        })

    active_count = sum(
        item["state"] in ("confirmed_inflow", "inflow_accelerating", "confirmed_reflow")
        for item in technology_items
    )
    risk_count = sum(
        item["state"] in ("persistent_outflow", "distribution_risk", "active_retreat", "profit_taking")
        for item in technology_items
    )
    weakening_count = sum(
        item["state"] == "inflow_weakening" for item in technology_items
    )
    absorption_count = sum(
        item["state"] in ("bottom_absorption", "passive_absorption")
        for item in technology_items
    )

    result = {
        "trade_date": _format_date(active_dates[-1]),
        "range_start": _format_date(active_dates[0]),
        "range_days": len(active_dates),
        "history_start": style_engine["history_start"],
        "history_days": style_engine["history_days"],
        "market_state": rotation_state,
        "market_state_label": rotation_state_label,
        "market_conclusion": rotation_conclusion,
        "rotation_state": rotation_state,
        "rotation_state_label": rotation_state_label,
        "rotation_conclusion": rotation_conclusion,
        "active_count": active_count,
        "weakening_count": weakening_count,
        "risk_count": risk_count,
        "absorption_count": absorption_count,
        "source": "tushare_stock_daily_moneyflow_and_equity_etf_share",
        "method": "V3综合评分：大单主动资金率35%、价格与相对全A 30%、上涨广度25%、核心方向持续性10%；ETF份额不进评分只作验证列（大单按股票去重并受覆盖率约束）",
        "anomaly_filter": "份额比低于0.5或高于2.0，或单日估算资金超过max(50亿, 8倍成交额)时剔除该ETF当日记录",
        "group_method": "方向组的价格、广度与大单按成分股并集去重重算；ETF在唯一归类后汇总；六/八方向保留原始口径",
        "filtered_anomaly_count": anomaly_count,
        "technology_basket": technology_basket,
        "defense_basket": defense_basket,
        "technology_groups": technology_groups,
        "defense_groups": defense_groups,
        "core_industry_rotation": core_industry_rotation,
        "rotation_days": rotation_days,
        "style_engine": style_engine,
        "camp_distribution": camp_distribution,
        "items": technology_items,
        "defense_items": defense_items,
    }
    _cache_set(key, result, ttl=post_close_ttl(trade_date, live_ttl=float(CACHE_TTL)))
    return result


def get_style_rotation_audit(date_iso: str | None = None, window_days: int = 60) -> dict:
    """风格引擎历史验收：对每个"接管确认"日，统计其后3/5日科技-防守篮子相对表现。

    口径说明：评分与状态用与实盘同一引擎；ETF份额完整度按0计（ETF不参与评分权重，
    仅影响可信度的数据源质量分，对状态判定影响有限）。首次计算需回看窗口逐日行情
    与大单资金，结果按交易日缓存。
    """
    trade_date = resolve_trade_date(date_iso)
    key = f"style-audit-v1:{trade_date}:{window_days}"
    cached = _cache_get(key)
    if cached is not None:
        return cached

    buffer_days = 6
    trade_dates = _get_recent_trade_dates(trade_date, window_days + buffer_days)
    if len(trade_dates) < 16:
        raise ValueError("可回溯交易日不足，无法做风格引擎验收")

    stocks = _get_stock_list()[["ts_code", "industry"]].copy()
    group_codes = _rotation_group_codes(stocks, trade_date)
    # 21 个交易日日线帧逐日串行=7日引擎冷缓存最大耗时项（实测 ~46s，判词
    # workbench 的 rotation 腿）：并发拉取。帧缓存自带锁、tushare 只读接口
    # 线程安全，最坏重复拉取无正确性风险（2026-08-30 超时整改）
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=8) as frame_pool:
        stock_daily_by_date = dict(zip(
            trade_dates, frame_pool.map(_get_stock_daily_frame, trade_dates),
        ))
    sector_stats_by_date = {}
    for previous_date, current_date in zip(trade_dates, trade_dates[1:]):
        previous_frame = stock_daily_by_date[previous_date]
        current_frame = stock_daily_by_date[current_date]
        if len(previous_frame) == 0 or len(current_frame) == 0:
            continue
        stats = _build_sector_market_stats(current_frame, previous_frame, stocks)
        stats.update(_build_rotation_market_stats(current_frame, group_codes))
        sector_stats_by_date[current_date] = stats
    history_dates = trade_dates[1:]
    active_flow_by_date = {
        date: _build_rotation_active_flow_stats(
            _get_stock_moneyflow_frame(date), stock_daily_by_date[date], group_codes
        )
        for date in history_dates
    }
    engine = style_rotation._build_style_rotation_engine(
        history_dates, sector_stats_by_date, active_flow_by_date, {}, {},
    )
    score_days = engine["score_days"]

    def basket_pct_by(sectors: tuple[str, ...]) -> dict[str, float | None]:
        result: dict[str, float | None] = {}
        for date in history_dates:
            stats = sector_stats_by_date.get(date, {})
            result[date] = style_rotation._mean_available([
                (stats.get(sector) or {}).get("sector_pct_chg") for sector in sectors
            ])
        return result

    tech_pct = basket_pct_by(_TECHNOLOGY_FLOW_SECTORS)
    defense_pct = basket_pct_by(_DEFENSE_FLOW_SECTORS)

    def forward_excess(confirm_index: int, horizon: int) -> float | None:
        """确认日之后 horizon 日：科技篮子累计收益 - 防守篮子累计收益（百分点）。"""
        # 下标上界：history_dates[confirm_index + horizon] 合法需 ≤ N-1，
        # 即 confirm_index + horizon >= N 时窗口不足返回 None
        if confirm_index + horizon >= len(history_dates):
            return None
        tech_growth = 1.0
        defense_growth = 1.0
        for step in range(1, horizon + 1):
            date = history_dates[confirm_index + step]
            tech_value = tech_pct.get(date)
            defense_value = defense_pct.get(date)
            if tech_value is None or defense_value is None:
                return None
            tech_growth *= 1 + float(tech_value) / 100.0
            defense_growth *= 1 + float(defense_value) / 100.0
        return round((tech_growth - defense_growth) * 100.0, 2)

    # 同一方向状态连续第2个交易日 = "接管确认"事件日
    directional_states = {"technology_rotation", "defense_rotation"}
    events: list[dict] = []
    run_state = None
    run_start = 0
    runs: list[tuple[str, int, int]] = []
    for index, day in enumerate(score_days):
        state = day["state"]
        if run_state is not None and state != run_state:
            runs.append((run_state, run_start, index - 1))
            run_start = index
        run_state = state
    if run_state is not None:
        runs.append((run_state, run_start, len(score_days) - 1))
    for state, start, end in runs:
        if state not in directional_states:
            continue
        confirm_index = start + 1
        if confirm_index > end:
            continue
        events.append({
            "date": score_days[confirm_index]["trade_date"],
            "side": state.replace("_rotation", "") if state.endswith("_rotation") else state,
            "side_label": "科技接管" if state == "technology_rotation" else "价值侧接管",
            "duration_days": end - start + 1,
            "excess_3d": forward_excess(confirm_index, 3),
            "excess_5d": forward_excess(confirm_index, 5),
        })

    def side_summary(side: str) -> dict:
        rows = [event for event in events if event["side"] == side]
        sampled3 = [event for event in rows if event["excess_3d"] is not None]
        sampled5 = [event for event in rows if event["excess_5d"] is not None]
        want_positive = side == "technology"
        hits3 = sum(
            (event["excess_3d"] > 0) == want_positive
            for event in sampled3
        )
        hits5 = sum(
            (event["excess_5d"] > 0) == want_positive
            for event in sampled5
        )
        return {
            "label": "科技接管" if side == "technology" else "价值侧接管",
            "events": len(rows),
            "hit_3d": hits3,
            "hit_rate_3d": round(hits3 / len(sampled3) * 100, 1) if sampled3 else None,
            "hit_5d": hits5,
            "hit_rate_5d": round(hits5 / len(sampled5) * 100, 1) if sampled5 else None,
            "avg_excess_3d": round(
                sum(event["excess_3d"] for event in sampled3) / len(sampled3), 2
            ) if sampled3 else None,
            "avg_excess_5d": round(
                sum(event["excess_5d"] for event in sampled5) / len(sampled5), 2
            ) if sampled5 else None,
            "avg_duration_days": round(
                sum(event["duration_days"] for event in rows) / len(rows), 1
            ) if rows else None,
        }

    result = {
        "trade_date": trade_date,
        "window_days": window_days,
        "scored_days": len(score_days),
        "switch_count": engine["switch_count"],
        "avg_state_duration_days": engine["avg_state_duration_days"],
        "method": "接管确认=方向状态连续第2个交易日；超额=确认日之后N日科技篮子累计收益-防守篮子累计收益（成员板块等权、简单复利，百分点）",
        "note": "评分与状态判定与实盘引擎同源；ETF份额完整度未计入（ETF不参与评分权重）。样本为回看窗口内全部确认事件。",
        "sides": {
            "technology": side_summary("technology"),
            "defense": side_summary("defense"),
        },
        "events": list(reversed(events))[:20],
    }
    _cache_set(key, result)
    return result


def _classify_market_fund_state(
    main_net_yi: float | None,
    etf_net_yi: float | None,
) -> tuple[str, str]:
    if main_net_yi is None or etf_net_yi is None:
        return "unavailable", "资金行为暂不可用"
    if main_net_yi > 0 and etf_net_yi > 0:
        return "joint_inflow", "大单与宽基ETF共同回流"
    if main_net_yi < 0 and etf_net_yi < 0:
        return "joint_outflow", "大单与宽基ETF共同撤退"
    if main_net_yi < 0 < etf_net_yi:
        return "etf_absorbing", "大单流出 · 宽基ETF部分承接"
    if main_net_yi > 0 > etf_net_yi:
        return "main_recovery_etf_outflow", "大单回流 · 宽基ETF撤退"
    return "mixed", "资金方向反复"


_CORE_BROAD_ETF_KEYWORDS = (
    "沪深300", "中证500", "中证1000", "中证2000", "中证A500", "A500",
    "上证50", "上证180", "上证380", "上证综指", "上证综合",
    "深证50", "深证100", "深证成指", "中小100",
    "中证800", "中证100", "中证A50", "国证1000", "国证2000",
    "北证50", "MSCI中国A", "MSCI A股", "富时中国A50",
)

_TECH_BROAD_ETF_KEYWORDS = (
    "科创50", "科创板50", "科创板100", "科创板综合", "科创综指",
    "科创创业50", "创业板50", "创业板指数", "创业板ETF",
)

_BROAD_ETF_KEYWORDS = (
    *_CORE_BROAD_ETF_KEYWORDS,
    *_TECH_BROAD_ETF_KEYWORDS,
)


def _is_broad_market_etf(name: str, benchmark: str = "") -> bool:
    text = f"{name or ''} {benchmark or ''}".upper()
    return any(keyword.upper() in text for keyword in _BROAD_ETF_KEYWORDS)


def _classify_broad_etf_bucket(name: str, benchmark: str = "") -> str:
    text = f"{name or ''} {benchmark or ''}".upper()
    if any(keyword.upper() in text for keyword in _TECH_BROAD_ETF_KEYWORDS):
        return "growth"
    if any(keyword.upper() in text for keyword in _CORE_BROAD_ETF_KEYWORDS):
        return "core"
    return "other"


# 核心宽基再按市值风格细分（2026-11-04 ETF 分层）：只用于展示「谁在承接」，
# core 口径不变（市场结构判词与主升期阻断仍读 core/broad）。
# 中证1000 含子串「中证100」，中小盘必须先判；中证800/国证1000 等跨风格指数归 other。
_MIDSMALL_BROAD_ETF_KEYWORDS = ("中证500", "中证1000", "中证2000", "国证2000")
_WEIGHT_BROAD_ETF_KEYWORDS = (
    "上证50", "沪深300", "A500", "中证A50", "富时中国A50",
    "上证180", "深证100", "中证100", "MSCI中国A", "MSCI A股",
)


def _classify_core_broad_size(name: str, benchmark: str = "") -> str:
    text = f"{name or ''} {benchmark or ''}".upper()
    if any(keyword.upper() in text for keyword in _MIDSMALL_BROAD_ETF_KEYWORDS):
        return "midsmall"
    if any(keyword.upper() in text for keyword in _WEIGHT_BROAD_ETF_KEYWORDS):
        return "weight"
    return "other"


def _build_market_structure_hint(market: dict) -> tuple[str, str]:
    market_fund = market.get("market_fund_behavior") or {}
    sh_index = market.get("sh_index_risk") or {}
    sector_items = [item for item in (market.get("sector_flow_validation") or []) if isinstance(item, dict)]
    if market_fund.get("status") != "ready":
        return "结构待确认", "资金口径暂不完整，先按防守看待"

    main_net = _safe_float(market_fund.get("main_net_yi"))
    broad_net = _safe_float(market_fund.get("etf_broad_net_yi"))
    core_net = _safe_float(market_fund.get("etf_core_broad_net_yi"))
    growth_net = _safe_float(market_fund.get("etf_growth_broad_net_yi"))
    non_broad_net = _safe_float(market_fund.get("etf_non_broad_net_yi"))

    tech_keywords = (
        "半导体", "芯片", "元器件", "通信", "光通信", "CPO",
        "计算机", "软件", "人工智能", "电子", "消费电子", "存储", "机器人",
    )
    tech_hits = []
    for item in sector_items:
        sector_name = str(item.get("sector") or "")
        if not any(keyword in sector_name for keyword in tech_keywords):
            continue
        sector_pct = _safe_float(item.get("sector_pct_chg")) or 0
        sector_up_ratio = _safe_float(item.get("sector_up_ratio")) or 0
        signal = str(item.get("signal") or "")
        trend = str(item.get("flow_trend") or "")
        if (
            (signal in ("funds_leading", "sustained_confirmed") or trend in ("accelerating", "stable"))
            and sector_pct > 0
            and sector_up_ratio >= 55
        ):
            tech_hits.append(sector_name)

    structure_label = "结构待确认"
    structure_detail = "当前右侧结构还不够清晰，先按防守看待"

    if main_net is not None and broad_net is not None and main_net > 0 and broad_net > 0:
        if growth_net is not None and growth_net > 0:
            if tech_hits:
                structure_label = "科技右侧修复"
                structure_detail = (
                    f"{'、'.join(tech_hits[:3])}等科技链先行，科创/创业宽基回流，"
                    "更像右侧修复而不是单纯抄底"
                )
            else:
                structure_label = "成长右侧修复"
                structure_detail = "科创/创业宽基回流，成长风格先于主指修复"
        elif core_net is not None and core_net > 0:
            structure_label = "宽基托底修复"
            structure_detail = "核心宽基回流明显，但成长主线仍需进一步确认"
        else:
            structure_label = "资金修复"
            structure_detail = "主动资金与宽基同步回流，但主线结构还不够集中"
    elif main_net is not None and main_net > 0 and broad_net is not None and broad_net <= 0:
        structure_label = "主线修复"
        structure_detail = "主动资金先回流，宽基承接还没有跟上"
    elif broad_net is not None and broad_net > 0:
        structure_label = "宽基托底"
        structure_detail = "宽基ETF先托底，市场还在等待主线确认"
    elif non_broad_net is not None and non_broad_net > 0:
        structure_label = "题材试修复"
        structure_detail = "行业/题材资金先动，但大盘和宽基仍需确认"

    if sh_index.get("status") == "ready" and sh_index.get("below_ma20"):
        structure_detail += "；上证仍在20日线下，整体仍按修复段看"
    return structure_label, structure_detail


def _classify_market_phase(market: dict) -> tuple[str, str]:
    """Use breadth as heat, but require trend and capital confirmation for a markup phase."""
    score = int(market.get("operation_score") or 0)
    limit_up = int(market.get("limit_up") or 0)
    if score < 42:
        return "退潮期", f"情绪热度{score}，赚钱效应与接力强度不足。"
    if score < 58:
        return "混沌期", f"情绪热度{score}，多空仍未形成稳定方向。"
    if score < 75 or limit_up < 60:
        return "修复期", f"情绪热度{score}，按修复阶段观察，尚未达到主升候选门槛。"

    blockers = []
    amount_percentile = _safe_float(market.get("amount_percentile"))
    if amount_percentile is None:
        blockers.append("量能分位缺失")
    elif amount_percentile < 50:
        blockers.append("成交额未达到近20日中位")

    index_risk = market.get("sh_index_risk") or {}
    if index_risk.get("status") != "ready":
        blockers.append("指数趋势未确认")
    elif index_risk.get("below_ma20"):
        blockers.append("上证仍在20日线下")

    market_fund = market.get("market_fund_behavior") or {}
    if market_fund.get("status") != "ready":
        blockers.append("主动资金未确认")
    else:
        if (_safe_float(market_fund.get("main_net_yi")) or 0) <= 0:
            blockers.append("全A主动大单未回流")
        # 2026-12-09 实证拍板：A股宽基ETF份额物理上属中登夜间/T+1清算且呈逆势申赎特征
        # （本地267日实证：普涨日均值-17.7亿、仅45%为正；叠加收盘当日缺档把主升期锁死328天），
        # 移出主升期确认阻断链，宽基份额统一交由 03 折叠区「ETF份额复盘」作中周期托底参考。

    confirmed_funds = sum(
        1 for item in (market.get("sector_flow_validation") or [])
        if item.get("signal") in ("confirmed", "sustained_confirmed")
    )
    if confirmed_funds < 2:
        blockers.append("持续性板块确认不足2个")

    relay = market.get("short_term_relay") or {}
    if relay.get("state") != "strengthening":
        blockers.append("短线接力未确认增强")

    leverage = market.get("margin_leverage_risk") or {}
    if leverage.get("status") != "ready":
        blockers.append("杠杆资金未确认")
    elif leverage.get("risk_level") in ("risk", "defense"):
        blockers.append("杠杆资金仍处防守")

    if blockers:
        return "修复期", f"情绪热度{score}，但主升未确认：{'、'.join(blockers)}。"
    return "主升期", f"情绪热度{score}，指数、量能、主动资金、板块持续性与接力共同确认。"



def _read_previous_market_phase(trade_date: str) -> dict | None:
    try:
        conn = db_get_conn()
        row = conn.execute(
            """
            SELECT trade_date, phase, candidate, candidate_streak, heat_score, detail
            FROM market_phase_history
            WHERE trade_date < ?
            ORDER BY trade_date DESC
            LIMIT 1
            """,
            (trade_date,),
        ).fetchone()
        conn.close()
        if row is None:
            return None
        return {
            "trade_date": row[0],
            "phase": row[1],
            "candidate": bool(row[2]),
            "candidate_streak": int(row[3] or 0),
            "heat_score": int(row[4] or 0),
            "detail": str(row[5] or ""),
        }
    except Exception:
        return None


def _save_market_phase_state(trade_date: str, state: dict) -> None:
    try:
        # 仅最新可写交易日才写相位档案（2026-09-18 P1-1）：历史日重算曾把
        # 8 个历史交易日的相位档覆盖成东财空池口径错值
        if not _overview_may_persist(_iso_to_tushare(trade_date)):
            return
        conn = db_get_conn()
        conn.execute(
            """
            INSERT INTO market_phase_history
                (trade_date, phase, candidate, candidate_streak, heat_score, detail, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, datetime('now','localtime'))
            ON CONFLICT(trade_date) DO UPDATE SET
                phase=excluded.phase,
                candidate=excluded.candidate,
                candidate_streak=excluded.candidate_streak,
                heat_score=excluded.heat_score,
                detail=excluded.detail,
                updated_at=excluded.updated_at
            """,
            (
                trade_date,
                state["phase"],
                int(state["candidate"]),
                state["candidate_streak"],
                state["heat_score"],
                state["detail"],
            ),
        )
        conn.commit()
        conn.close()
    except Exception:
        # A phase label must still be available when local persistence fails.
        pass


def _advance_market_phase(market: dict, previous: dict | None = None) -> dict:
    """Advance the regime only after a second consecutive qualified session."""
    candidate_phase, candidate_detail = _classify_market_phase(market)
    candidate = candidate_phase == "主升期"
    previous_trade_date = str(market.get("previous_trade_date") or "")
    is_consecutive = bool(
        previous
        and previous.get("trade_date") == previous_trade_date
        and previous.get("candidate")
    )
    candidate_streak = int(previous.get("candidate_streak") or 0) + 1 if candidate and is_consecutive else int(candidate)

    if candidate and candidate_streak < 2:
        phase = "修复期"
        detail = f"{candidate_detail} 主升候选第{candidate_streak}日，需下一交易日继续确认。"
    elif candidate:
        phase = "主升期"
        detail = f"{candidate_detail} 已连续{candidate_streak}个交易日确认。"
    else:
        phase = candidate_phase
        candidate_streak = 0
        detail = candidate_detail
        if previous and previous.get("phase") == "主升期" and phase != "主升期":
            detail = f"主升确认失效，降为{phase}。{detail}"

    previous_phase = str(previous.get("phase") or "") if previous else ""
    transition = (
        f"{previous_phase} → {phase}" if previous_phase and previous_phase != phase
        else "阶段延续" if previous_phase == phase
        else "首次记录"
    )
    return {
        "phase": phase,
        "detail": detail,
        "candidate": candidate,
        "confirmed": phase == "主升期",
        "candidate_streak": candidate_streak,
        "previous_phase": previous_phase,
        "transition": transition,
        "heat_score": int(market.get("operation_score") or 0),
    }


def _resolve_market_phase_state(market: dict, persist: bool = True) -> dict:
    trade_date = str(market.get("trade_date") or "")
    previous = _read_previous_market_phase(trade_date) if trade_date else None
    state = _advance_market_phase(market, previous)
    if persist and trade_date:
        _save_market_phase_state(trade_date, state)
    return state



def _get_eastmoney_all_a_flow_history(trade_date: str, days: int) -> list[dict]:
    payload = emhttp.get_json_first_ok(
        [
            "https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get",
            "https://push2delay.eastmoney.com/api/qt/stock/fflow/daykline/get",
        ],
        params={
            "lmt": "0",
            "klt": "101",
            "secid": "1.000001",
            "secid2": "0.399001",
            "fields1": "f1,f2,f3,f7",
            "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65",
            "ut": "b2884a393a59ad64002292a3e90d46a5",
            "_": str(int(time.time() * 1000)),
        },
        timeout=15,
        retries=1,
        headers={"Connection": "close"},
    )
    klines = ((payload or {}).get("data") or {}).get("klines") or []
    rows = []
    for raw in klines:
        parts = str(raw).split(",")
        if len(parts) < 15:
            continue
        row_date = parts[0].replace("-", "")
        if row_date > trade_date:
            continue
        try:
            rows.append({
                "trade_date": row_date,
                "main_net_yi": float(parts[1]) / 100000000.0,
                "large_net_yi": float(parts[4]) / 100000000.0,
                "super_large_net_yi": float(parts[5]) / 100000000.0,
                "main_net_ratio": float(parts[6]),
                "sh_close": float(parts[11]),
                "sh_pct_chg": float(parts[12]),
                "sz_close": float(parts[13]),
                "sz_pct_chg": float(parts[14]),
            })
        except (TypeError, ValueError):
            continue
    rows.sort(key=lambda item: item["trade_date"])
    if not rows:
        # 上游该端点现仅返回当日一行（2026-09-08 实测，任意 lmt 均如此），早于
        # 当日的日期会过滤成空：视为该源对本文不可用，抛错让调用方走 tushare
        # 兜底——此前此函数因 emhttp retries bug 恒抛 TypeError 从未真正跑过，
        # 修复通电后空列表会静默跳过 except 兜底直达「暂不可用」降级，防回归。
        raise ValueError(f"eastmoney fflow daykline 无 {trade_date} 及更早数据")
    return rows[-days:]


def _get_equity_etf_flow_history(trade_dates: list[str]) -> dict[str, dict[str, float]]:
    if len(trade_dates) < 2:
        return {}
    basic = _get_etf_list()
    if basic is None or len(basic) == 0:
        return {}
    equity = basic[basic["fund_type"].astype(str) == "股票型"][
        ["ts_code", "name", "benchmark"]
    ]
    if equity.empty:
        return {}

    shares = {date: _get_fund_share_frame(date) for date in trade_dates}
    flows = {}
    for previous_date, current_date in zip(trade_dates, trade_dates[1:]):
        previous_share = shares[previous_date]
        current_share = shares[current_date]
        fund_daily = _get_fund_daily_frame(current_date)
        if any(len(frame) == 0 for frame in (previous_share, current_share, fund_daily)):
            continue
        merged = (
            current_share[["ts_code", "fd_share"]]
            .rename(columns={"fd_share": "current_share"})
            .merge(
                previous_share[["ts_code", "fd_share"]].rename(
                    columns={"fd_share": "previous_share"}
                ),
                on="ts_code",
            )
            .merge(fund_daily[["ts_code", "close"]], on="ts_code")
            .merge(equity, on="ts_code")
        )
        if merged.empty:
            continue
        for column in ("current_share", "previous_share", "close"):
            merged[column] = pd.to_numeric(merged[column], errors="coerce").fillna(0)
        merged["flow_yi"] = (
            (merged["current_share"] - merged["previous_share"])
            * merged["close"] / 10000.0
        )
        merged["is_broad"] = merged.apply(
            lambda row: _is_broad_market_etf(
                str(row.get("name") or ""), str(row.get("benchmark") or "")
            ),
            axis=1,
        )
        merged["broad_bucket"] = merged.apply(
            lambda row: _classify_broad_etf_bucket(
                str(row.get("name") or ""), str(row.get("benchmark") or "")
            ),
            axis=1,
        )
        merged["core_size"] = merged.apply(
            lambda row: _classify_core_broad_size(
                str(row.get("name") or ""), str(row.get("benchmark") or "")
            ),
            axis=1,
        )
        all_flow = float(merged["flow_yi"].sum())
        broad_flow = float(merged.loc[merged["is_broad"], "flow_yi"].sum())
        is_core = merged["is_broad"] & (merged["broad_bucket"] == "core")
        core_broad_flow = float(merged.loc[is_core, "flow_yi"].sum())
        weight_broad_flow = float(
            merged.loc[is_core & (merged["core_size"] == "weight"), "flow_yi"].sum()
        )
        midsmall_broad_flow = float(
            merged.loc[is_core & (merged["core_size"] == "midsmall"), "flow_yi"].sum()
        )
        growth_broad_flow = float(
            merged.loc[merged["is_broad"] & (merged["broad_bucket"] == "growth"), "flow_yi"].sum()
        )
        flows[current_date] = {
            "all": round(all_flow, 2),
            "broad": round(broad_flow, 2),
            "core_broad": round(core_broad_flow, 2),
            "weight_broad": round(weight_broad_flow, 2),
            "midsmall_broad": round(midsmall_broad_flow, 2),
            "growth_broad": round(growth_broad_flow, 2),
            "non_broad": round(all_flow - broad_flow, 2),
        }
    return flows


def _get_tushare_all_a_flow_history(trade_date: str, days: int) -> list[dict]:
    """东方财富端点不可用时，用 Tushare moneyflow 按日聚合全A主力净额。"""
    open_dates = _recent_trade_dates(trade_date, days)
    if not open_dates:
        raise ValueError("无可用交易日历")

    rows: list[dict] = []
    for date in open_dates:
        df = pro.moneyflow(
            trade_date=date,
            fields=(
                "ts_code,trade_date,buy_lg_amount,sell_lg_amount,"
                "buy_elg_amount,sell_elg_amount"
            ),
        )
        if df is None or df.empty:
            continue
        for col in (
            "buy_lg_amount", "sell_lg_amount",
            "buy_elg_amount", "sell_elg_amount",
        ):
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)
        super_large_net = (df["buy_elg_amount"] - df["sell_elg_amount"]).sum()
        large_net = (df["buy_lg_amount"] - df["sell_lg_amount"]).sum()
        main_net = super_large_net + large_net
        rows.append({
            "trade_date": date,
            "main_net_yi": float(main_net) / 1e4,
            "large_net_yi": float(large_net) / 1e4,
            "super_large_net_yi": float(super_large_net) / 1e4,
            "main_net_ratio": 0.0,
            "sh_close": 0.0,
            "sh_pct_chg": 0.0,
            "sz_close": 0.0,
            "sz_pct_chg": 0.0,
        })

    if rows:
        start = rows[0]["trade_date"]
        idx = pro.index_daily(
            ts_code="000001.SH",
            start_date=start,
            end_date=trade_date,
            fields="trade_date,close,pct_chg",
        )
        sz_idx = pro.index_daily(
            ts_code="399001.SZ",
            start_date=start,
            end_date=trade_date,
            fields="trade_date,close,pct_chg",
        )
        sh_map = {} if idx is None else {
            str(r["trade_date"]): (float(r["close"]), float(r["pct_chg"]))
            for _, r in idx.iterrows()
        }
        sz_map = {} if sz_idx is None else {
            str(r["trade_date"]): (float(r["close"]), float(r["pct_chg"]))
            for _, r in sz_idx.iterrows()
        }
        for row in rows:
            sh = sh_map.get(row["trade_date"])
            sz = sz_map.get(row["trade_date"])
            if sh:
                row["sh_close"], row["sh_pct_chg"] = sh
            if sz:
                row["sz_close"], row["sz_pct_chg"] = sz

    return rows[-days:] if rows else []


# 资金行为降级链（2026-11-04）：东财 → Tushare moneyflow（失败重试一次，扛启动并发限流）
# → 主力缺失时 ETF 份额仍独立实时算（来源是 Tushare fund_share，与东财无关）
# → 两者皆空才回退同日快照。降级结果一律标 degraded 并短缓存，下次请求即重试实时源。
_TUSHARE_FLOW_RETRY_DELAY_S = 2.0
_DEGRADED_FUND_CACHE_TTL_S = 60.0
_MAIN_FLOW_SOURCE_LABELS = {
    "eastmoney": "eastmoney_all_a_market_flow",
    "tushare_moneyflow": "tushare_moneyflow",
}


def _fetch_all_a_main_flow_rows(trade_date: str, days: int) -> tuple[list[dict] | None, str | None]:
    rows: list[dict] | None = None
    source: str | None = None
    try:
        rows = _get_eastmoney_all_a_flow_history(trade_date, days)
        source = "eastmoney"
    except Exception as e:
        logger.info("全A主力净额东财源不可用，转 Tushare: %s", e)
    if rows and len(rows) >= days:
        return rows, source
    if not _should_use_tushare("moneyflow"):
        return (rows, source) if rows else (None, None)
    for attempt in range(2):
        try:
            tushare_rows = _get_tushare_all_a_flow_history(trade_date, days)
        except Exception as e:
            logger.warning("全A主力净额 Tushare 备源失败（第%d次）: %s", attempt + 1, e)
            if attempt == 0:
                time.sleep(_TUSHARE_FLOW_RETRY_DELAY_S)
            continue
        if tushare_rows and len(tushare_rows) >= len(rows or []):
            rows, source = tushare_rows, "tushare_moneyflow"
        break
    return (rows, source) if rows else (None, None)


def _get_market_fund_behavior(trade_date: str, days: int = 5) -> dict:
    key = f"market-fund-behavior:{trade_date}:{days}"
    cached = _cache_get(key)
    if cached is not None:
        return cached

    main_rows, main_source = _fetch_all_a_main_flow_rows(trade_date, days)
    if main_rows:
        history_start = (
            datetime.strptime(main_rows[0]["trade_date"], "%Y%m%d") - timedelta(days=10)
        ).strftime("%Y%m%d")
        calendar = pro.trade_cal(
            exchange="SSE",
            start_date=history_start,
            end_date=main_rows[-1]["trade_date"],
            is_open="1",
            fields="cal_date",
        )
        open_dates = sorted(str(value) for value in calendar["cal_date"].tolist())
        first_index = open_dates.index(main_rows[0]["trade_date"])
        etf_dates = open_dates[max(0, first_index - 1):]
    else:
        etf_dates = _recent_trade_dates(trade_date, days + 1)
    etf_flow_by_date = _get_equity_etf_flow_history(etf_dates)

    if not main_rows and not etf_flow_by_date:
        snapshot = _load_market_snapshot(_format_date(trade_date))
        cached_behavior = snapshot.get("market_fund_behavior") if isinstance(snapshot, dict) else None
        if isinstance(cached_behavior, dict) and cached_behavior.get("status") in ("ready", "partial"):
            degraded = {
                **cached_behavior,
                "degraded": True,
                "degraded_source": "snapshot",
                "degraded_reason": (
                    "主力资金与ETF份额实时源均失败，回退本地快照"
                    f"（生成于 {snapshot.get('generated_at') or '未知'}）"
                ),
            }
            logger.warning("市场资金行为实时源全部失败，回退快照 trade_date=%s", trade_date)
            _cache_set(key, degraded, ttl=_DEGRADED_FUND_CACHE_TTL_S)
            return degraded
        raise ValueError("全A主力净额与ETF份额实时源均不可用")

    def _r2(value):
        return round(float(value), 2) if value is not None else None

    items = []
    for row in main_rows or [{"trade_date": date} for date in etf_dates[1:]]:
        etf_flow = etf_flow_by_date.get(row["trade_date"])
        etf_broad = etf_flow.get("broad") if etf_flow is not None else None
        etf_core_broad = etf_flow.get("core_broad") if etf_flow is not None else None
        etf_growth_broad = etf_flow.get("growth_broad") if etf_flow is not None else None
        etf_weight_broad = etf_flow.get("weight_broad") if etf_flow is not None else None
        etf_midsmall_broad = etf_flow.get("midsmall_broad") if etf_flow is not None else None
        etf_all = etf_flow.get("all") if etf_flow is not None else None
        etf_non_broad = etf_flow.get("non_broad") if etf_flow is not None else None
        items.append({
            "trade_date": _format_date(row["trade_date"]),
            "main_net_yi": _r2(row.get("main_net_yi")),
            "main_net_ratio": _r2(row.get("main_net_ratio")),
            "super_large_net_yi": _r2(row.get("super_large_net_yi")),
            "large_net_yi": _r2(row.get("large_net_yi")),
            "etf_net_yi": round(float(etf_broad), 2) if etf_broad is not None else None,
            "etf_broad_net_yi": round(float(etf_broad), 2) if etf_broad is not None else None,
            "etf_core_broad_net_yi": (
                round(float(etf_core_broad), 2) if etf_core_broad is not None else None
            ),
            "etf_growth_broad_net_yi": (
                round(float(etf_growth_broad), 2) if etf_growth_broad is not None else None
            ),
            "etf_weight_broad_net_yi": (
                round(float(etf_weight_broad), 2) if etf_weight_broad is not None else None
            ),
            "etf_midsmall_broad_net_yi": (
                round(float(etf_midsmall_broad), 2) if etf_midsmall_broad is not None else None
            ),
            "etf_all_net_yi": round(float(etf_all), 2) if etf_all is not None else None,
            "etf_non_broad_net_yi": (
                round(float(etf_non_broad), 2) if etf_non_broad is not None else None
            ),
            "sh_pct_chg": _r2(row.get("sh_pct_chg")),
            "sz_pct_chg": _r2(row.get("sz_pct_chg")),
        })

    latest = items[-1]
    main_values = [float(item["main_net_yi"]) for item in items if item["main_net_yi"] is not None]
    etf_values = [
        float(item["etf_net_yi"])
        for item in items if item["etf_net_yi"] is not None
    ]
    etf_all_values = [
        float(item["etf_all_net_yi"])
        for item in items if item["etf_all_net_yi"] is not None
    ]
    etf_core_broad_values = [
        float(item["etf_core_broad_net_yi"])
        for item in items if item["etf_core_broad_net_yi"] is not None
    ]
    etf_growth_broad_values = [
        float(item["etf_growth_broad_net_yi"])
        for item in items if item["etf_growth_broad_net_yi"] is not None
    ]
    etf_weight_broad_values = [
        float(item["etf_weight_broad_net_yi"])
        for item in items if item["etf_weight_broad_net_yi"] is not None
    ]
    etf_midsmall_broad_values = [
        float(item["etf_midsmall_broad_net_yi"])
        for item in items if item["etf_midsmall_broad_net_yi"] is not None
    ]
    etf_non_broad_values = [
        float(item["etf_non_broad_net_yi"])
        for item in items if item["etf_non_broad_net_yi"] is not None
    ]
    state, state_label = _classify_market_fund_state(
        latest["main_net_yi"], latest["etf_net_yi"]
    )
    main_5d_yi = round(sum(main_values), 2) if main_values else None
    etf_5d_yi = round(sum(etf_values), 2) if etf_values else None
    state_5d, state_5d_label = _classify_market_fund_state(main_5d_yi, etf_5d_yi)
    result = {
        "status": "ready" if main_rows else "partial",
        "trade_date": latest["trade_date"],
        "range_days": len(items),
        "main_net_yi": latest["main_net_yi"],
        "main_net_ratio": latest["main_net_ratio"],
        "main_5d_yi": main_5d_yi,
        "main_inflow_days": sum(value > 0 for value in main_values),
        "main_outflow_days": sum(value < 0 for value in main_values),
        "super_large_net_yi": latest["super_large_net_yi"],
        "large_net_yi": latest["large_net_yi"],
        "etf_net_yi": latest["etf_net_yi"],
        "etf_5d_yi": etf_5d_yi,
        "etf_inflow_days": sum(value > 0 for value in etf_values),
        "etf_outflow_days": sum(value < 0 for value in etf_values),
        "etf_all_net_yi": latest["etf_all_net_yi"],
        "etf_all_5d_yi": round(sum(etf_all_values), 2) if etf_all_values else None,
        "etf_broad_net_yi": latest["etf_broad_net_yi"],
        "etf_broad_5d_yi": etf_5d_yi,
        "etf_core_broad_net_yi": latest["etf_core_broad_net_yi"],
        "etf_core_broad_5d_yi": (
            round(sum(etf_core_broad_values), 2) if etf_core_broad_values else None
        ),
        "etf_growth_broad_net_yi": latest["etf_growth_broad_net_yi"],
        "etf_growth_broad_5d_yi": (
            round(sum(etf_growth_broad_values), 2) if etf_growth_broad_values else None
        ),
        "etf_weight_broad_net_yi": latest["etf_weight_broad_net_yi"],
        "etf_weight_broad_5d_yi": (
            round(sum(etf_weight_broad_values), 2) if etf_weight_broad_values else None
        ),
        "etf_midsmall_broad_net_yi": latest["etf_midsmall_broad_net_yi"],
        "etf_midsmall_broad_5d_yi": (
            round(sum(etf_midsmall_broad_values), 2) if etf_midsmall_broad_values else None
        ),
        "etf_non_broad_net_yi": latest["etf_non_broad_net_yi"],
        "etf_non_broad_5d_yi": (
            round(sum(etf_non_broad_values), 2) if etf_non_broad_values else None
        ),
        "state": state,
        "state_label": state_label,
        "state_5d": state_5d,
        "state_5d_label": state_5d_label,
        "etf_scope_label": "宽基ETF",
        "source_main": _MAIN_FLOW_SOURCE_LABELS.get(main_source or "", "unavailable"),
        "source_etf": "tushare_equity_etf_share",
        "degraded": not main_rows,
        "degraded_source": None if main_rows else "etf_only",
        "degraded_reason": "" if main_rows else "全A主力净额东财/Tushare均失败，仅ETF份额实时可用",
        "items": items,
    }
    if main_rows:
        _cache_set(key, result)
    else:
        logger.warning("市场资金行为主力源全部失败，仅出ETF份额 trade_date=%s", trade_date)
        _cache_set(key, result, ttl=_DEGRADED_FUND_CACHE_TTL_S)
    return result


def _classify_flow_trend(values: list[float]) -> tuple[str, str, float | None]:
    if len(values) < 5:
        return "insufficient", "数据不足", None
    previous_average = sum(values[:3]) / 3
    recent_average = sum(values[-2:]) / 2
    momentum = round(recent_average - previous_average, 2)
    total = sum(values)
    outflow_days = sum(value < 0 for value in values)
    if total < 0 and outflow_days >= 3:
        return "retreating", "持续撤退", momentum
    if recent_average > 0 and (
        previous_average <= 0 or recent_average >= previous_average * 1.2
    ):
        return "accelerating", "正在加速", momentum
    if previous_average > 0 and recent_average >= previous_average * 0.6:
        return "stable", "保持稳定", momentum
    if total > 0 and recent_average < max(previous_average * 0.6, 0):
        return "weakening", "明显衰减", momentum
    return "volatile", "方向反复", momentum


def _sector_position_20d(sector_history: list[dict]) -> tuple[float | None, str]:
    if len(sector_history) < 10:
        return None, "数据不足"
    level = 100.0
    levels = [level]
    for item in sector_history:
        value = item.get("sector_pct_chg")
        if value is None:
            continue
        level *= 1 + float(value) / 100.0
        levels.append(level)
    if len(levels) < 11:
        return None, "数据不足"
    low, high = min(levels), max(levels)
    position = 50.0 if high <= low else (levels[-1] - low) / (high - low) * 100
    position = round(max(0.0, min(100.0, position)), 1)
    if position >= 85:
        label = "高位"
    elif position <= 20:
        label = "低位"
    else:
        label = "中位"
    return position, label


def _classify_sector_flow(
    history_complete: bool,
    today_flow: float,
    five_day_flow: float,
    inflow_days: int,
    outflow_days: int,
    sector_five_day_pct: float | None,
    relative_strength_5d: float | None,
    sector_position_20d: float | None,
    flow_trend: str,
    latest_stats: dict | None,
) -> str:
    if not history_complete or not latest_stats or sector_five_day_pct is None:
        return "insufficient"
    price_confirmed = (
        sector_five_day_pct > 0
        and float(latest_stats["sector_pct_chg"]) > 0
        and latest_stats["sector_amount_change_pct"] is not None
        and float(latest_stats["sector_amount_change_pct"]) > 0
        and float(latest_stats["sector_up_ratio"]) >= 50
        and relative_strength_5d is not None
        and relative_strength_5d > 0
    )
    overheated = (
        sector_position_20d is not None
        and sector_position_20d >= 85
        and sector_five_day_pct >= 8
    )
    if overheated:
        return "overheated"
    if five_day_flow < 0 and outflow_days >= 3 and relative_strength_5d is not None and relative_strength_5d < 0:
        return "funds_retreating"
    if five_day_flow > 0 and inflow_days >= 3:
        if price_confirmed and flow_trend != "weakening":
            return "sustained_confirmed"
        return "funds_weakening" if flow_trend == "weakening" else "funds_leading"
    if price_confirmed:
        return "price_leading"
    if today_flow > 0:
        return "single_day_pulse"
    if today_flow < 0 and (five_day_flow < 0 or outflow_days >= 3):
        return "funds_retreating"
    return "insufficient"


def _get_sector_flow_validation(
    trade_dates: list[str],
    sector_stats_by_date: dict[str, dict[str, dict]],
    limit: int = 40,
):
    """Aggregate sector ETF subscriptions, then cross-check price, breadth and position."""
    if len(trade_dates) < 2:
        return []
    basic = _get_etf_list()
    if basic is None or len(basic) == 0:
        return []

    shares = {date: _get_fund_share_frame(date) for date in trade_dates}
    flow_frames = []
    for previous_date, current_date in zip(trade_dates, trade_dates[1:]):
        previous_share = shares[previous_date]
        current_share = shares[current_date]
        fund_daily = _get_fund_daily_frame(current_date)
        if any(len(frame) == 0 for frame in (previous_share, current_share, fund_daily)):
            continue
        merged = (
            current_share[["ts_code", "fd_share"]]
            .rename(columns={"fd_share": "current_share"})
            .merge(
                previous_share[["ts_code", "fd_share"]].rename(
                    columns={"fd_share": "previous_share"}
                ),
                on="ts_code",
            )
            .merge(
                fund_daily[["ts_code", "close", "pct_chg", "amount"]],
                on="ts_code",
            )
        )
        merged["flow_date"] = current_date
        merged["etf_net_inflow_yi"] = (
            (merged["current_share"] - merged["previous_share"])
            * merged["close"] / 10000.0
        )
        flow_frames.append(merged)
    if not flow_frames:
        return []

    history = pd.concat(flow_frames, ignore_index=True).merge(
        basic[["ts_code", "name", "management"]], on="ts_code"
    )
    history["sector"] = history["name"].astype(str).map(_etf_sector)
    history = history[history["sector"].notna()].copy()
    if history.empty:
        return []
    history["etf_net_inflow_yi"] = pd.to_numeric(
        history["etf_net_inflow_yi"], errors="coerce"
    ).fillna(0)
    history["amount"] = pd.to_numeric(history["amount"], errors="coerce").fillna(0)

    latest_date = trade_dates[-1]
    latest_etf = history[history["flow_date"] == latest_date][[
        "ts_code", "sector", "etf_net_inflow_yi", "pct_chg", "amount",
    ]]
    etf_aggregates = (
        history.groupby(["ts_code", "sector"], as_index=False)
        .agg(
            etf_net_inflow_5d_yi=("etf_net_inflow_yi", "sum"),
            etf_history_days=("flow_date", "count"),
        )
        .merge(latest_etf, on=["ts_code", "sector"])
        .merge(basic[["ts_code", "name", "management"]], on="ts_code")
    )
    representatives = (
        etf_aggregates.sort_values(
            ["sector", "etf_net_inflow_5d_yi", "etf_net_inflow_yi", "amount"],
            ascending=[True, False, False, False],
        )
        .drop_duplicates(subset=["sector"], keep="first")
        .set_index("sector")
    )

    sector_daily = (
        history.groupby(["sector", "flow_date"], as_index=False)
        .agg(
            etf_net_inflow_yi=("etf_net_inflow_yi", "sum"),
            etf_amount=("amount", "sum"),
        )
    )
    sector_daily["is_inflow"] = (sector_daily["etf_net_inflow_yi"] > 0).astype(int)
    sector_daily["is_outflow"] = (sector_daily["etf_net_inflow_yi"] < 0).astype(int)
    sector_aggregates = (
        sector_daily.groupby("sector", as_index=False)
        .agg(
            etf_net_inflow_5d_yi=("etf_net_inflow_yi", "sum"),
            etf_inflow_days_5d=("is_inflow", "sum"),
            etf_outflow_days_5d=("is_outflow", "sum"),
            etf_history_days=("flow_date", "count"),
        )
        .merge(
            sector_daily[sector_daily["flow_date"] == latest_date][[
                "sector", "etf_net_inflow_yi", "etf_amount",
            ]],
            on="sector",
        )
        .merge(
            history.groupby("sector", as_index=False).agg(
                sector_etf_count=("ts_code", "nunique")
            ),
            on="sector",
        )
    )

    signal_rank = {
        "sustained_confirmed": 0,
        "funds_leading": 1,
        "price_leading": 2,
        "single_day_pulse": 3,
        "funds_weakening": 4,
        "funds_retreating": 5,
        "overheated": 6,
        "insufficient": 7,
    }
    signal_labels = {
        "sustained_confirmed": "持续共振",
        "funds_leading": "资金先行",
        "price_leading": "价格先行",
        "single_day_pulse": "单日脉冲",
        "funds_weakening": "资金衰减",
        "funds_retreating": "资金撤退",
        "overheated": "高位过热",
        "insufficient": "数据不足",
    }
    active_dates = trade_dates[1:]
    all_a_history = [
        sector_stats_by_date.get(date, {}).get("__all_a__")
        for date in active_dates
    ]
    all_a_history = [item for item in all_a_history if item and item.get("sector_pct_chg") is not None]
    all_a_five_day_pct = None
    if len(all_a_history) == len(active_dates):
        compounded = 1.0
        for item in all_a_history:
            compounded *= 1 + float(item["sector_pct_chg"]) / 100.0
        all_a_five_day_pct = round((compounded - 1) * 100, 2)

    daily_flow_lookup = {
        (str(row["sector"]), str(row["flow_date"])): float(row["etf_net_inflow_yi"])
        for _, row in sector_daily.iterrows()
    }
    all_sector_dates = sorted(sector_stats_by_date)
    rows = []
    for _, row in sector_aggregates.iterrows():
        sector = str(row["sector"])
        sector_history = [
            sector_stats_by_date.get(date, {}).get(sector)
            for date in active_dates
        ]
        sector_history = [item for item in sector_history if item]
        sector_five_day_pct = None
        if sector_history:
            compounded = 1.0
            for item in sector_history:
                compounded *= 1 + float(item["sector_pct_chg"]) / 100.0
            sector_five_day_pct = round((compounded - 1) * 100, 2)
        relative_strength_5d = (
            round(sector_five_day_pct - all_a_five_day_pct, 2)
            if sector_five_day_pct is not None and all_a_five_day_pct is not None
            else None
        )
        position_history = [
            sector_stats_by_date.get(date, {}).get(sector)
            for date in all_sector_dates
        ]
        position_history = [item for item in position_history if item]
        sector_position_20d, position_label = _sector_position_20d(position_history)
        flow_values = [
            daily_flow_lookup[(sector, date)]
            for date in active_dates
            if (sector, date) in daily_flow_lookup
        ]
        flow_trend, flow_trend_label, flow_momentum = _classify_flow_trend(flow_values)
        latest_stats = sector_stats_by_date.get(latest_date, {}).get(sector)
        history_days = min(int(row["etf_history_days"]), len(sector_history))
        signal = _classify_sector_flow(
            history_days >= 5,
            float(row["etf_net_inflow_yi"]),
            float(row["etf_net_inflow_5d_yi"]),
            int(row["etf_inflow_days_5d"]),
            int(row["etf_outflow_days_5d"]),
            sector_five_day_pct,
            relative_strength_5d,
            sector_position_20d,
            flow_trend,
            latest_stats,
        )
        if signal == "sustained_confirmed":
            validation_group = "confirmed"
        elif signal in ("funds_retreating", "overheated") or (
            signal == "funds_weakening"
            and (relative_strength_5d is None or relative_strength_5d <= 0)
        ):
            validation_group = "avoid"
        else:
            validation_group = "watch"
        representative = representatives.loc[sector]
        rows.append({
            "sector": sector,
            "ts_code": str(representative["ts_code"]),
            "name": str(representative["name"]),
            "manager": _short_manager(str(representative["management"])),
            "sector_etf_count": int(row["sector_etf_count"]),
            "etf_net_inflow_yi": round(float(row["etf_net_inflow_yi"]), 2),
            "etf_net_inflow_5d_yi": round(float(row["etf_net_inflow_5d_yi"]), 2),
            "etf_inflow_days_5d": int(row["etf_inflow_days_5d"]),
            "etf_outflow_days_5d": int(row["etf_outflow_days_5d"]),
            "etf_pct_chg": round(float(representative["pct_chg"]), 2),
            "etf_amount_yi": round(float(row["etf_amount"]) / 100000.0, 2),
            "flow_trend": flow_trend,
            "flow_trend_label": flow_trend_label,
            "flow_momentum_yi": flow_momentum,
            "sector_pct_chg": latest_stats["sector_pct_chg"] if latest_stats else None,
            "sector_5d_pct_chg": sector_five_day_pct,
            "all_a_5d_pct_chg": all_a_five_day_pct,
            "relative_strength_5d": relative_strength_5d,
            "sector_positive_days_5d": sum(
                1 for item in sector_history if float(item["sector_pct_chg"]) > 0
            ),
            "sector_amount_change_pct": latest_stats["sector_amount_change_pct"] if latest_stats else None,
            "sector_up_ratio": latest_stats["sector_up_ratio"] if latest_stats else None,
            "sector_stocks": latest_stats["sector_stocks"] if latest_stats else 0,
            "sector_position_20d": sector_position_20d,
            "position_label": position_label,
            "history_days": history_days,
            "signal": signal,
            "signal_label": signal_labels[signal],
            "validation_group": validation_group,
            "validation_group_label": {
                "confirmed": "确认榜",
                "watch": "观察榜",
                "avoid": "回避榜",
            }[validation_group],
        })

    group_rank = {"confirmed": 0, "watch": 1, "avoid": 2}
    rows.sort(key=lambda item: (
        group_rank[item["validation_group"]],
        signal_rank[item["signal"]],
        -float(item["etf_net_inflow_5d_yi"]),
        -float(item["etf_net_inflow_yi"]),
    ))
    return rows[:limit]


def _load_radar_snapshot(trade_date: str) -> tuple[dict | None, str]:
    try:
        snapshots = market_sources._read_sector_snapshots(trade_date)
    except Exception:
        snapshots = []
    best = None
    for snap in snapshots:
        payload = snap.get("payload") or {}
        if payload.get("status") == "ready" and payload.get("schema_version") == market_sources._SNAPSHOT_SCHEMA_VERSION:
            best = payload
            break
    if not best:
        # 第二参传最新交易日（对齐 stocks_api sector-radar 的用法）：此前的
        # 同参调用 (td, td) 使 market_sources 的「东财只回最新快照」守卫恒过，
        # 历史日无存档时会实时抓今日资金并盖上历史日戳冒充（2026-09-18
        # 二轮审查）；传真实 latest 后守卫按设计拦截，历史日返回 unavailable
        snapshot = market_sources.get_eastmoney_sector_fund_snapshot(
            trade_date, resolve_live_trade_date(),
        )
        best = snapshot if snapshot.get("status") in ("ready", "partial") else None
    if not best:
        return None, "unavailable"
    radar = best.get("radar") or {}
    return best, "radar" if radar.get("mainlines") else "items"


def _radar_digest_item(item: dict) -> dict:
    import sector_alias

    pct = _safe_float(item.get("pct_chg"))
    amount = _safe_float(item.get("amount_yi"))
    stocks = item.get("stocks")
    if stocks is None:
        stocks = sum(int(item.get(key) or 0) for key in ("up", "down", "flat"))
    return {
        "name": str(item.get("sector") or item.get("name") or ""),
        "sector": str(item.get("sector") or item.get("name") or ""),
        "board_code": str(item.get("board_code") or ""),
        "cluster": str(item.get("cluster") or ""),
        "parent_sector": item.get("parent_sector"),
        "pct_chg": round(pct, 2) if pct is not None else 0.0,
        "amount_yi": round(amount, 2) if amount is not None else 0.0,
        "stocks": int(stocks or 0),
        "today_net_yi": _safe_float(item.get("today_net_yi")),
        "five_day_net_yi": _safe_float(item.get("five_day_net_yi")),
        "up_ratio": _safe_float(item.get("up_ratio")),
        "state_label": str(item.get("state_label") or ""),
        "lifecycle_label": str(item.get("lifecycle_label") or ""),
        "decision_label": str(item.get("decision_label") or ""),
        "score": _safe_float(item.get("score")),
        "confidence": item.get("confidence"),
        "confidence_score": _safe_float(item.get("confidence_score")),
        "entry_type": item.get("entry_type"),
        "re_entry": bool(item.get("re_entry") or item.get("is_reentry")),
        "leading_subsector": item.get("leading_subsector"),
        "leading_subsector_display": sector_alias.display_name(item.get("leading_subsector")),
    }


def _take_radar_digest_items(items: list[dict], limit: int, assigned: set[str] | None = None) -> list[dict]:
    result: list[dict] = []
    seen: set[str] = set()
    cluster_count: dict[str, int] = {}
    for raw in items:
        item = _radar_digest_item(raw)
        key = item["board_code"] or item["name"]
        if not key or key in seen or (assigned is not None and key in assigned):
            continue
        cluster = item["cluster"]
        if cluster and cluster_count.get(cluster, 0) >= 2:
            continue
        seen.add(key)
        if assigned is not None:
            assigned.add(key)
        if cluster:
            cluster_count[cluster] = cluster_count.get(cluster, 0) + 1
        result.append(item)
        if len(result) >= limit:
            break
    return result


def _family_digest_items(items: list[dict]) -> list[dict]:
    """雷达摘要行按主题家族聚合：同主题多板块合并为一行家族条目。

    与判词计数层同一口径（sector_family.family_of）：家族名=条目名，代表板取
    5日主力净额最大者（沿用主线的资金排序键），当日/5日资金为成员求和，
    领涨子板块=当日涨幅最高成员。单板家族原样保留（附 member_count=1）。
    """
    from sector_family import family_of, is_statistical_sector

    groups: dict[str, list[dict]] = {}
    order: list[str] = []
    for item in items:
        key = str(item.get("sector") or item.get("name") or "")
        if not key or is_statistical_sector(key):
            # 统计/风格板（昨日连板、周期股等）不是可交易主线，不进摘要
            continue
        family = family_of(key)
        if family not in groups:
            groups[family] = []
            order.append(family)
        groups[family].append(item)

    def _flow(item: dict, field: str) -> float:
        value = _safe_float(item.get(field))
        return value if value is not None else 0.0

    result: list[dict] = []
    for family in order:
        members = groups[family]
        names = [
            str(member.get("sector") or member.get("name") or "")
            for member in members
        ]
        if len(members) == 1:
            result.append({**members[0], "member_count": 1, "members": names})
            continue
        representative = max(members, key=lambda member: _flow(member, "five_day_net_yi"))
        leading = max(members, key=lambda member: _flow(member, "pct_chg"))
        result.append({
            **representative,
            "name": family,
            "sector": family,
            "sector_display": family,
            "pct_chg": representative.get("pct_chg"),
            "today_net_yi": round(sum(_flow(member, "today_net_yi") for member in members), 2),
            "five_day_net_yi": round(sum(_flow(member, "five_day_net_yi") for member in members), 2),
            "leading_subsector": str(leading.get("sector") or leading.get("name") or ""),
            "leading_subsector_display": str(leading.get("sector_display") or leading.get("sector") or leading.get("name") or ""),
            "member_count": len(members),
            "members": names,
        })
    return result


def _build_radar_digest(snapshot: dict | None, source: str, limit: int = 10) -> dict:
    if not snapshot:
        return {
            "status": "unavailable",
            "status_label": "板块雷达未就绪",
            "source": source,
            "mainlines": [],
            "watch": [],
            "risks": [],
        }
    items_map = {
        str(it.get("sector") or ""): it
        for it in (snapshot.get("items") or []) if isinstance(it, dict)
    }
    radar = snapshot.get("radar") or {}
    mainlines = radar.get("mainlines") or []
    if not mainlines:
        candidates = [
            it for it in items_map.values()
            if _safe_float(it.get("five_day_net_yi"))
            and _safe_float(it.get("five_day_net_yi")) > 0
            and _safe_float(it.get("pct_chg"))
            and _safe_float(it.get("pct_chg")) > 0
            and (it.get("up_ratio") or 0) >= 60
        ]
        candidates.sort(key=lambda it: float(_safe_float(it.get("five_day_net_yi")) or 0), reverse=True)
        mainlines = [{**it, "state_label": "资金三确认"} for it in candidates[:6]]

    def with_base(entries: list[dict]) -> list[dict]:
        return [
            {**entry, **items_map.get(str(entry.get("sector") or ""), {})}
            for entry in entries
        ]

    # 家族聚合放在逐板条目构建之后：先按原口径去重/限数，再合并同主题成员，
    # 否则 limit(10) 会被同主题成员占满，家族视野反而变窄
    assigned: set[str] = set()
    risk_items = _family_digest_items(_take_radar_digest_items(with_base(radar.get("risks") or []), limit, assigned))
    mainline_items = _family_digest_items(_take_radar_digest_items(with_base(mainlines), limit, assigned))
    watch_items = _family_digest_items(_take_radar_digest_items(with_base((radar.get("new_entries") or []) + (radar.get("re_entries") or [])), limit, assigned))

    # 家族跨组去重：同一主题家族只出现在一个组。逐板 assigned 拦不住
    # "族内 A 板在主线桶、B 板在新启动桶"——各自聚合同名家族后两组重复。
    # 优先级：确认主线 > 风险 > 回流观察（头条先占位，族内分歧看 02 明细）
    seen_families: set[str] = set()
    for group in (mainline_items, risk_items, watch_items):
        kept: list[dict] = []
        for item in group:
            family = str(item.get("name") or "")
            if family:
                if family in seen_families:
                    continue
                seen_families.add(family)
            kept.append(item)
        group[:] = kept

    return {
        "schema_version": snapshot.get("schema_version"),
        "status": snapshot.get("status") if source == "radar" else "partial",
        "status_label": snapshot.get("status_label") if source == "radar" else "主线分类待确认",
        "trade_date": snapshot.get("trade_date"),
        "generated_at": snapshot.get("generated_at"),
        "detail": snapshot.get("detail") or "",
        "coverage": snapshot.get("coverage"),
        "confidence": snapshot.get("confidence"),
        "confidence_score": snapshot.get("confidence_score"),
        "snapshot_age_seconds": market_sources._snapshot_age_seconds(snapshot),
        "source": source,
        "mainlines": mainline_items,
        "watch": watch_items,
        "risks": risk_items,
    }


def _radar_mainline_industries(
    trade_date: str,
    *,
    include_digest: bool = False,
) -> tuple[list[dict], list[dict], str] | tuple[list[dict], list[dict], str, dict]:
    """Return legacy rows and the canonical digest from one radar snapshot."""
    snapshot, source = _load_radar_snapshot(trade_date)
    digest = _build_radar_digest(snapshot, source)
    strong = digest["mainlines"]
    weak = digest["risks"]
    if include_digest:
        return strong, weak, source, digest
    return strong, weak, source

def get_market_overview(date_iso: str | None = None):
    """Market breadth, turnover and industry performance for one trading day."""
    td = resolve_trade_date(date_iso)
    key = f"market-overview:{td}"
    cached = _cache_get(key)
    if cached is not None:
        return cached

    breadth_source = "tushare_daily"
    breadth_label = "Tushare 全市场日线"
    if _should_use_tushare("daily"):
        daily = pro.daily(
            trade_date=td,
            fields="ts_code,trade_date,close,pct_chg,amount",
        )
    else:
        daily = free_market_sources.free_get_stock_daily_frame(td)
        if daily is not None and len(daily):
            breadth_source = "free_market_snapshot"
            breadth_label = "公开行情全市场快照"
        else:
            raise TushareTokenRequiredError(TUSHARE_TOKEN_GUIDE)
    if daily is None or len(daily) == 0:
        raise ValueError(f"{_format_date(td)} 没有市场行情")
    _cache_set(f"stock-daily-frame:{td}", daily)

    pct = daily["pct_chg"].fillna(0)
    amount = daily["amount"].fillna(0)
    breadth = {
        "up": int((pct > 0).sum()),
        "flat": int((pct == 0).sum()),
        "down": int((pct < 0).sum()),
        "amount_yi": round(float(amount.sum()) / 100000.0, 2),  # 千元 -> 亿元
    }
    breadth.update(_build_market_breadth_metrics(
        breadth["up"], breadth["flat"], breadth["down"], pct,
    ))
    breadth["limit_up"], breadth["limit_down"], limit_data_source = _resolve_limit_counts(td, daily)

    previous_td = None
    previous_trade_date = None
    previous_amount_yi = None
    amount_change_yi = None
    amount_change_pct = None
    amount_trend = "暂无"
    previous_daily = None
    try:
        previous_target = (
            datetime.strptime(td, "%Y%m%d") - timedelta(days=1)
        ).strftime("%Y-%m-%d")
        previous_td = resolve_trade_date(previous_target)
        previous_daily = pro.daily(
            trade_date=previous_td,
            # 2026-12-08 Wave A：必须含 close 列，避免投毒共享缓存 stock-daily-frame:{td} 导致强趋红开/持仓破位崩溃
            fields="ts_code,trade_date,close,pct_chg,amount",
        )
        if previous_daily is not None and len(previous_daily):
            _cache_set(f"stock-daily-frame:{previous_td}", previous_daily)
            previous_trade_date = _format_date(previous_td)
            previous_amount_yi = round(
                float(previous_daily["amount"].fillna(0).sum()) / 100000.0, 2
            )
            amount_change_yi = round(breadth["amount_yi"] - previous_amount_yi, 2)
            if previous_amount_yi > 0:
                amount_change_pct = round(amount_change_yi / previous_amount_yi * 100, 1)
                amount_trend = (
                    "平量" if abs(amount_change_pct) < 1
                    else "增量" if amount_change_pct > 0
                    else "缩量"
                )
    except Exception as e:
        # Keep the market overview usable if the previous session cannot be fetched.
        logger.warning("上一交易日行情数据源降级: %s", e)

    amount_percentile = None
    amount_20d_avg_yi = None
    amount_reference_days = 0
    reference_dates = []
    amount_by_date = {td: breadth["amount_yi"]}
    if previous_td and previous_amount_yi is not None:
        amount_by_date[previous_td] = previous_amount_yi
    try:
        if _should_use_tushare("trade_cal"):
            history_start = (
                datetime.strptime(td, "%Y%m%d") - timedelta(days=50)
            ).strftime("%Y%m%d")
            calendar = pro.trade_cal(
                exchange="SSE",
                start_date=history_start,
                end_date=td,
                is_open="1",
                fields="cal_date",
            )
            trade_dates = sorted(str(value) for value in calendar["cal_date"].tolist())
        else:
            trade_dates = _get_recent_trade_dates(td, 21)
        reference_dates = [date for date in trade_dates if date < td][-20:]
        reference_amounts = []

        def _reference_amount(reference_date: str) -> float | None:
            total_yi = amount_by_date.get(reference_date) or _cache_get(
                f"market-amount:{reference_date}"
            )
            if total_yi is not None:
                return float(total_yi)
            try:
                reference_daily = _get_stock_daily_frame(reference_date)
                if reference_daily is not None and len(reference_daily):
                    total_yi = round(
                        float(reference_daily["amount"].fillna(0).sum()) / 100000.0,
                        2,
                    )
                    _cache_set(f"market-amount:{reference_date}", total_yi)
                    return float(total_yi)
            except Exception as e:
                logger.warning("历史成交额数据源降级(%s): %s", reference_date, e)
            return None

        # 冷构建时逐日串行拉约20次日线，改为小并发并行，避免15:30后首刷过慢。
        missing_dates = [
            reference_date
            for reference_date in reference_dates
            if amount_by_date.get(reference_date) is None
            and _cache_get(f"market-amount:{reference_date}") is None
        ]
        if missing_dates:
            with ThreadPoolExecutor(max_workers=min(6, len(missing_dates))) as executor:
                fetched = dict(zip(
                    missing_dates,
                    executor.map(_reference_amount, missing_dates),
                ))
            for reference_date, total_yi in fetched.items():
                if total_yi is not None and total_yi > 0:
                    amount_by_date[reference_date] = total_yi
        for reference_date in reference_dates:
            total_yi = _reference_amount(reference_date)
            if total_yi is not None and total_yi > 0:
                reference_amounts.append(total_yi)

        amount_reference_days = len(reference_amounts)
        if amount_reference_days >= 10:
            amount_20d_avg_yi = round(sum(reference_amounts) / amount_reference_days, 2)
            amount_percentile = round(
                sum(value <= breadth["amount_yi"] for value in reference_amounts)
                / amount_reference_days * 100,
                1,
            )
    except Exception as e:
        # Volume activity is supplemental; day-over-day data remains available.
        logger.warning("量能分位数据源降级: %s", e)

    if amount_percentile is None:
        volume_environment = "数据不足"
    elif amount_percentile >= 70:
        volume_environment = "高"
    elif amount_percentile <= 30:
        volume_environment = "低"
    else:
        volume_environment = "正常"

    limit_up_history = []
    limit_down_history = []
    limit_history_dates = [*reference_dates[-4:], td]
    # 东财涨跌停池逐日逐方向串行抓取，改为小并发并行（当日计数直接复用）。
    history_fetch_dates = [d for d in limit_history_dates if d != td]

    def _limit_count(direction: str, history_date: str) -> int | None:
        try:
            return int(_get_eastmoney_limit_count(history_date, direction))
        except Exception as e:
            logger.warning("涨跌停历史并行抓取降级(%s %s): %s", history_date, direction, e)
            return None

    if history_fetch_dates:
        with ThreadPoolExecutor(max_workers=min(6, len(history_fetch_dates) * 2)) as executor:
            up_counts = dict(zip(
                history_fetch_dates,
                executor.map(lambda d: _limit_count("up", d), history_fetch_dates),
            ))
            down_counts = dict(zip(
                history_fetch_dates,
                executor.map(lambda d: _limit_count("down", d), history_fetch_dates),
            ))
    else:
        up_counts, down_counts = {}, {}
    for history_date in limit_history_dates:
        try:
            if history_date == td:
                count = int(breadth["limit_up"])
            elif up_counts.get(history_date) is not None:
                count = up_counts[history_date]
            else:
                count = _get_eastmoney_limit_count(history_date, "up")
            limit_up_history.append({
                "trade_date": _format_date(history_date),
                "count": int(count),
            })
        except Exception as e:
            logger.warning("涨停历史数据源降级(%s): %s", history_date, e)
        try:
            if history_date == td:
                count = int(breadth["limit_down"])
            elif down_counts.get(history_date) is not None:
                count = down_counts[history_date]
            else:
                count = _get_eastmoney_limit_count(history_date, "down")
            limit_down_history.append({
                "trade_date": _format_date(history_date),
                "count": int(count),
            })
        except Exception as e:
            logger.warning("跌停历史数据源降级(%s): %s", history_date, e)
            continue
    if not limit_down_history:
        limit_down_history = [{
            "trade_date": _format_date(td),
            "count": int(breadth["limit_down"]),
        }]
    if not limit_up_history:
        limit_up_history = [{
            "trade_date": _format_date(td),
            "count": int(breadth["limit_up"]),
        }]

    try:
        sh_index_risk = _get_shanghai_index_risk(td)
    except Exception as e:
        logger.warning("上证指数风险数据源降级: %s", e)
        sh_index_risk = _unavailable_sh_index_risk(_format_date(td))
    try:
        market_fund_behavior = _get_market_fund_behavior(td, days=5)
    except Exception as e:
        logger.warning("市场资金行为数据源降级: %s", e)
        market_fund_behavior = _unavailable_market_fund_behavior(_format_date(td))
    try:
        margin_leverage_risk = _get_margin_leverage_risk(
            td, amount_by_date, sh_index_risk,
        )
    except Exception as e:
        logger.warning("杠杆资金数据源降级: %s", e)
        margin_leverage_risk = _unavailable_margin_leverage_risk(_format_date(td))
    if previous_td:
        try:
            short_term_relay = _get_short_term_relay(
                td, previous_td, daily, int(breadth["limit_down"]),
            )
        except Exception as e:
            logger.warning("短线接力数据源降级: %s", e)
            short_term_relay = _unavailable_short_term_relay(_format_date(td))
    else:
        short_term_relay = _unavailable_short_term_relay(_format_date(td))

    operation_score, score_components = _calculate_operation_score(
        up=breadth["up"],
        flat=breadth["flat"],
        down=breadth["down"],
        limit_up=breadth["limit_up"],
        median_pct_chg=breadth["median_pct_chg"],
        gain_2_count=breadth["gain_2_count"],
        loss_2_count=breadth["loss_2_count"],
        previous_limit_up_count=short_term_relay.get("previous_limit_up_count"),
        promotion_rate=short_term_relay.get("promotion_rate"),
        next_day_premium_pct=short_term_relay.get("next_day_premium_pct"),
        amount_percentile=amount_percentile,
    )
    score_basis = "全市场宽度40%+涨跌分布25%+涨停活跃15%+接力反馈15%+量能5%（普跌硬封顶）"

    stocks = _get_stock_list()[["ts_code", "industry"]].copy()

    sector_flow_validation = []
    sector_trade_dates = [*reference_dates, td]
    if len(sector_trade_dates) < 2 and previous_td:
        sector_trade_dates = [previous_td, td]
    if len(sector_trade_dates) >= 2:
        try:
            stock_daily_by_date = {
                date: _get_stock_daily_frame(date)
                for date in sector_trade_dates
            }
            sector_stats_by_date = {}
            for previous_date, current_date in zip(
                sector_trade_dates, sector_trade_dates[1:]
            ):
                previous_frame = stock_daily_by_date[previous_date]
                current_frame = stock_daily_by_date[current_date]
                if len(previous_frame) == 0 or len(current_frame) == 0:
                    continue
                sector_stats_by_date[current_date] = _build_sector_market_stats(
                    current_frame, previous_frame, stocks
                )
            flow_trade_dates = sector_trade_dates[-6:]
            sector_flow_validation = _get_sector_flow_validation(
                flow_trade_dates, sector_stats_by_date
            )
        except Exception as e:
            # Delayed fund data or permissions must not break the market overview.
            logger.warning("板块资金验证数据源降级: %s", e)

    etf_flows = [
        {
            "sector": item["sector"],
            "ts_code": item["ts_code"],
            "name": item["name"],
            "manager": item["manager"],
            "net_inflow_yi": item["etf_net_inflow_yi"],
            "pct_chg": item["etf_pct_chg"],
            "amount_yi": item["etf_amount_yi"],
        }
        for item in sector_flow_validation
    ]
    market_structure_label, market_structure_detail = _build_market_structure_hint(
        {
            "sh_index_risk": sh_index_risk,
            "market_fund_behavior": market_fund_behavior,
            "sector_flow_validation": sector_flow_validation,
        }
    )

    radar_strong, radar_weak, radar_source, radar_digest = _radar_mainline_industries(_format_date(td), include_digest=True)

    try:
        style_indexes = _get_style_index_comparison(td)
    except Exception as e:
        logger.warning("风格对比数据源降级: %s", e)
        style_indexes = []
    amount_history = [
        {"trade_date": _format_date(history_day), "amount_yi": value}
        for history_day, value in sorted(amount_by_date.items())
    ]

    result = {
        "trade_date": _format_date(td),
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "is_stale": False,
        **breadth,
        "previous_trade_date": previous_trade_date,
        "previous_amount_yi": previous_amount_yi,
        "amount_change_yi": amount_change_yi,
        "amount_change_pct": amount_change_pct,
        "amount_trend": amount_trend,
        "amount_percentile": amount_percentile,
        "amount_20d_avg_yi": amount_20d_avg_yi,
        "amount_reference_days": amount_reference_days,
        "sh_index_risk": sh_index_risk,
        "market_fund_behavior": market_fund_behavior,
        "market_structure_label": market_structure_label,
        "market_structure_detail": market_structure_detail,
        "margin_leverage_risk": margin_leverage_risk,
        "short_term_relay": short_term_relay,
        "etf_flows": etf_flows,
        "sector_flow_validation": sector_flow_validation,
        "limit_data_source": limit_data_source,
        "breadth_data_source": breadth_source,
        "breadth_source_label": breadth_label,
        "breadth_method": "按全部有效日线收盘涨跌幅统计，上涨>0、平盘=0、下跌<0",
        "limit_source_label": "东方财富涨停池" if limit_data_source == "eastmoney_pool" else "行情估算涨跌停",
        "limit_up_history": limit_up_history,
        "limit_down_history": limit_down_history,
        "volume_environment": volume_environment,
        "operation_score": operation_score,
        "score_components": score_components,
        "score_basis": score_basis,
        "score_version": "breadth_v2",
        "strong_industries_source": radar_source,
        "strong_industries": radar_strong,
        "weak_industries": radar_weak,
        "style_indexes": style_indexes,
        "amount_history": amount_history,
        "radar_digest": radar_digest,
        "confirmed_mainlines": [
            {
                "name": s["name"],
                "pct_chg": s.get("pct_chg"),
                "five_day_net_yi": s.get("five_day_net_yi"),
                "member_count": s.get("member_count") or 1,
                "members": s.get("members") or [],
            }
            for s in radar_strong
        ],
    }
    phase_state = _resolve_market_phase_state(result)
    result["suggested_emotion"] = phase_state["phase"]
    result["market_phase_detail"] = phase_state["detail"]
    result["market_phase_candidate"] = phase_state["candidate"]
    result["market_phase_confirmed"] = phase_state["confirmed"]
    result["market_phase_streak"] = phase_state["candidate_streak"]
    result["market_phase_transition"] = phase_state["transition"]
    result = _align_overview_with_verdicts(_format_date(td), result)
    result["tomorrow_plan"] = _build_tomorrow_plan(result)
    try:
        import market_vp_state

        # overview 根节点没有 sh_pct_chg（那是 market_fund_behavior 内部字段），
        # 上证涨跌幅只在 sh_index_risk.pct_chg；原写法取到 None → 线上恒 unavailable
        result["volume_price_state"] = market_vp_state.compute_vp_state(
            _format_date(td),
            result.get("amount_yi"),
            (result.get("sh_index_risk") or {}).get("pct_chg"),
        )
    except Exception:
        logger.warning("volume_price_state_attach_failed", exc_info=True)
        result["volume_price_state"] = {"status": "unavailable"}
    # 竞价否决层（2026-09-06 淘股吧实证反指规则）：尾盘分歧回封/消息驱动一字潮
    # /大众持仓拥挤——挂 veto_notes，建议卡条件渲染，空=不显示
    try:
        import auction_veto

        veto_notes = auction_veto.attach_notes(_format_date(td))
        if veto_notes:
            result["tomorrow_plan"]["veto_notes"] = veto_notes
    except Exception:
        logger.warning("auction_veto_attach_failed", exc_info=True)
    _cache_set(key, result)
    # 仅最新可写交易日才落档案（2026-09-18 P1-1）：历史日概览仅供前端查看与
    # 补链读取，落库会覆盖当日已存的真实档案——decision 夜间补链曾借道此处
    # 把 48 个历史日的涨停数/评分/四档闸洗成东财空池口径错值，且
    # market_overview_cache.json 被历史日顶掉后实时降级兜底（同日校验）失效
    if _overview_may_persist(td):
        _save_market_snapshot(result)
        try:
            import market_pulse
            market_pulse.upsert_from_overview(result)
        except Exception as e:
            logger.warning("市场脉搏历史落库失败: %s", e)
    return result


def _align_overview_with_verdicts(trade_date_iso: str, result: dict) -> dict:
    """确认主线对齐判词引擎家族口径：只有共振确认的家族才是确认主线。

    雷达摘要的 mainline 桶是结构宽口径（单日转强/回流级也入桶），单独拿来
    声称"确认"会把不确定性当确定。此处用 decision_engine 落库的家族判词重排：
    共振家族留在确认主线（confirmed_mainlines 亦重建）；未确认的按判词分流——
    回流/修复/吸收降「回流观察」，撤退/兑现降「兑现·撤退」（与作战条
    buildCanonicalRadarGroups 组别同口径，撤退票不再混进观察组）。
    盘中当日未落库时判词映射为空，保持雷达口径（状态条已标"主线分类待确认"）。
    """
    try:
        import decision_engine as de

        verdict_map = de.get_family_verdict_map(trade_date_iso)
    except Exception:
        logger.warning("判词家族口径不可用，确认主线保持雷达结构口径", exc_info=True)
        return result
    if not verdict_map:
        return result
    confirmed = [
        {
            "name": family,
            "pct_chg": info.get("pct_chg"),
            "five_day_net_yi": info.get("five_day_net_yi"),
            "member_count": info.get("member_count", 1),
            "members": info.get("members") or [],
        }
        for family, info in verdict_map.items()
        if info.get("state") == "mainline"
    ]
    confirmed.sort(key=lambda m: m.get("five_day_net_yi") or 0, reverse=True)
    result["confirmed_mainlines"] = confirmed
    digest = result.get("radar_digest")
    if isinstance(digest, dict):
        mainlines = digest.get("mainlines") or []
        watch = digest.get("watch") or []
        risks = digest.get("risks") or []
        kept, demoted_watch, demoted_risks = [], [], []
        for item in mainlines:
            family = str(item.get("name") or "")
            verdict = verdict_map.get(family)
            state = verdict.get("state") if verdict else None
            # decision_label 优先于 state_label 渲染，必须一并覆盖，
            # 否则降级条目仍顶着雷达的"主线确认"字样
            label = verdict.get("state_label") if verdict else "未获判词确认"
            if state == "mainline":
                kept.append(item)
            elif state in ("retreat", "distribution"):
                demoted_risks.append({
                    **item,
                    "decision_label": label,
                    "state_label": label,
                })
            else:
                demoted_watch.append({
                    **item,
                    "decision_label": label,
                    "state_label": label,
                })
        digest["mainlines"] = kept
        digest["watch"] = demoted_watch + watch
        digest["risks"] = demoted_risks + risks
    for field in ("strong_industries", "weak_industries"):
        rows = result.get(field) or []
        if not rows:
            continue
        aligned_rows = []
        for row in rows:
            verdict = verdict_map.get(str(row.get("name") or ""))
            if verdict and verdict.get("state") == "mainline":
                aligned_rows.append(row)
                continue
            label = (verdict.get("state_label") if verdict else None) or "未获判词确认"
            # 浅拷贝避免把判词状态写回雷达缓存/历史快照对象。
            aligned_rows.append({
                **row,
                "decision_label": label,
                "state_label": label,
            })
        result[field] = aligned_rows
    if not confirmed:
        strong_rows = result.get("strong_industries") or []
        stale = [row for row in strong_rows if row.get("decision_label") == "主线确认"]
        if stale:
            logger.warning(
                "强弱行业残留主线确认标签已归一 date=%s count=%d",
                trade_date_iso,
                len(stale),
            )
            for row in stale:
                row["decision_label"] = "未获判词确认"
                row["state_label"] = "未获判词确认"
    return result


def get_market_overview_resilient(date_iso: str | None = None):
    try:
        return get_market_overview(date_iso)
    except Exception as e:
        snapshot = _load_market_snapshot(date_iso)
        if snapshot is not None:
            logger.warning("市场概览实时数据源降级，回退到本地快照: %s", e)
            return snapshot
        logger.exception("市场概览实时数据源失败且无本地快照可回退")
        raise


# 拆分后保持旧访问路径（tests/backtests 直接引用这些内部名）
_build_style_rotation_engine = style_rotation._build_style_rotation_engine
_classify_style_scores = style_rotation._classify_style_scores
_style_state_plan = style_rotation._style_state_plan
_clamp_rotation_score = style_rotation._clamp_rotation_score
_side_lifecycle = style_rotation._side_lifecycle
_window_compound = style_rotation._window_compound
_percentile_component = style_rotation._percentile_component
_normalized_component = style_rotation._normalized_component
_mean_available = style_rotation._mean_available
