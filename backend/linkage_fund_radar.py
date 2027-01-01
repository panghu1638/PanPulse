"""联动雷达 · 盘面资金 × 板块资金 × 个股资金 三层联动聚合（冻结版 PRD 2026-11-02）。

只读既有资产，不新接外部源：
- 板块层：sector_radar_history ready close 快照（64 板：涨幅/主力净流入/成交额/
  上涨家数/换手/五日净额）+ ths sector_snapshots 日档补板块涨停数（名字匹配，
  未命中披露缺数据，不硬配）。
- 盘面层：market_pulse_history（涨跌家数/成交额/涨停跌停/炸板）+ 指数日线
  （tushare 主源+备源补当日）+ 全A主力净额三级链（_get_market_fund_behavior）。
  分层资金用同快照 stock_level_fallback_ths 四档（北向无源，披露缺数据）。
- 个股层：复用 sector_linkage.sector_drilldown_stocks 三级链（东财成分 f62 →
  tushare moneyflow → 腾讯兜底）+ 涨停池 join，仅最新交易日可用（回放档
  fail-closed，历史逐股资金无归档，宁可缺不可造——数据红线 7）。

铁律落地：
- 单一 as_of：所有切片只绑定同一 trade_date；T 日缺的切片置 null 并发
  risk_warning，绝不拿邻近日期顶包。
- 缺数据不放大权重：分项缺失 → status="missing"、score=None；总分=Σ(有效分项
  得分×权重)，另输出 effective_weight（有效权重上限）与 confidence（=上限，
  <1 即可信度降级）。禁止把缺失权重摊给其余项。
- 六态判定严格优先级瀑布（先异常态后进攻态）；条件字段缺失时该状态不可命中
  （不猜值），落到瀑布末尾 catch-all（资金流入→启动 / 其余→观察）。
- data_scope：close（默认，最新 ready close）/ replay（date 参数，当日无
  ready 快照即 available=false）。intraday 仅为契约枚举预留，MVP 不启用。

接口（挂在既有 /api/stocks/market 路由器下，保留中间件与错误链）：
- GET /api/stocks/market/linkage-fund-radar?date=
- GET /api/stocks/market/linkage-fund-radar/sectors/{board_code}/stocks?date=

金额单位：元（前端自行格式化亿/万亿）；比率一律小数（up_ratio 0.88 = 88%）。
"""

from __future__ import annotations

import logging
import re
import threading
import time

from cache_utils import SingleFlight, post_close_ttl
import sector_family
import tushare_client as tc
from db import get_conn

logger = logging.getLogger(__name__)

# PRD 冻结黑名单的增量关键词（sector_family._STATISTICAL_SECTOR_PATTERN 已覆盖
# 大盘/权重/涨停/热股等；此处只补 PRD 新增词，勿动 sector_family——其消费方
# decision_engine/linkage_radar_board 依赖现口径）。
_EXTRA_STATISTICAL_PATTERN = re.compile(
    r"增仓|重仓|市盈率|高股息|人气|百元|茅指数|MSCI|标普|富时|融资融券|沪股通|"
    r"深股通|AB股|注册制|高送转|分红|指数|"
    # 2026-11-04：东财风格/持仓统计板漏网补齐（雷达动态挑选同口径复用）
    r"基金减仓|外资背景|连续亏损|百日新高|保险新进"
)

_INDEX_CODES = {
    "sh_index_pct": "000001.SH",
    "chinext_pct": "399006.SZ",
    "star50_pct": "000688.SH",
}

# 板块联动分权重（PRD 冻结）
_SECTOR_WEIGHTS = {
    "net_inflow": ("主力净流入强度", 0.25),
    "inflow_ratio": ("净流入÷成交额", 0.20),
    "price_confirm": ("价格确认", 0.15),
    "up_ratio": ("上涨家数占比", 0.15),
    "consecutive_days": ("连续流入天数", 0.10),
    "stock_diffusion": ("个股扩散度", 0.10),
    "crowded_penalty": ("拥挤/退潮惩罚", 0.05),
}
# 个股联动分权重（PRD 冻结）
_STOCK_WEIGHTS = {
    "net_inflow": ("主力净流入", 0.25),
    "inflow_ratio": ("净流入÷成交额", 0.20),
    "price_confirm": ("涨幅确认", 0.15),
    "volume_health": ("量比/换手健康度", 0.15),
    "sector_linkage": ("所属板块联动分", 0.15),
    "limit_lead": ("板块领涨/涨停", 0.10),
}

# 拥挤/退潮惩罚分：正常 100 / 拥挤 40 / 退潮 0
_PENALTY_SCORE = {"拥挤": 40.0, "退潮": 0.0}

_STREAK_LOOKBACK = 15  # 连续流入天数最多回看的 close 快照数

_CACHE: dict[str, tuple[float, dict]] = {}
_CACHE_LOCK = threading.Lock()
_RADAR_FLIGHT = SingleFlight()
_CACHE_TTL_SECONDS = 180.0


def invalidate_cache(trade_date: str | None = None) -> None:
    """清理联动雷达缓存：新收盘档落库后即时失效，防止长缓存锁旧档。"""
    with _CACHE_LOCK:
        if trade_date is None:
            _CACHE.clear()
        else:
            _CACHE.pop(f"radar:{trade_date}", None)
            _CACHE.pop("radar:latest", None)

_THS_NAME_STRIP = re.compile(r"[ⅠⅡⅢⅣ]|（[^）]*）|\(\d*%\)")


def _is_statistical(name: str) -> bool:
    return sector_family.is_statistical_sector(name) or bool(
        _EXTRA_STATISTICAL_PATTERN.search(str(name or ""))
    )


def _yi_to_yuan(value) -> float | None:
    return round(float(value) * 1e8) if value is not None else None


def _percentile_scores(values: dict[str, float]) -> dict[str, float]:
    """横截面百分位（平均名次法：(lower + (equal-1)/2) / (n-1) × 100）。"""
    if not values:
        return {}
    keys = sorted(values)
    n = len(keys)
    if n == 1:
        return {keys[0]: 50.0}
    ordered = sorted((values[k], k) for k in keys)
    scores: dict[str, float] = {}
    i = 0
    while i < n:
        j = i
        while j + 1 < n and ordered[j + 1][0] == ordered[i][0]:
            j += 1
        equal = j - i + 1
        lower = i
        avg_rank = (lower + (equal - 1) / 2) / (n - 1) * 100.0
        for idx in range(i, j + 1):
            scores[ordered[idx][1]] = avg_rank
        i = j + 1
    return scores


def _latest_ready_trade_date() -> str:
    """最新 ready close 快照日（无则空串）；partial 尾档不顶包（宁可缺不可造）。

    persist_sector_close_snapshot 允许 status=partial 落库（盘中补采/降级日），
    直接取尾部会把降级档当最新 ready close 服务——逆序找第一份非 partial 档。
    """
    import sector_history

    with_sup = getattr(sector_history, "list_sector_close_snapshots", None)
    if with_sup is None:
        return ""
    for payload in reversed(with_sup()):
        if str(payload.get("status") or "") == "partial":
            continue
        return str(payload.get("trade_date") or "")
    return ""


def _load_snapshot(trade_date: str) -> dict | None:
    """精确取 T 日 ready close 快照；没有就 None（绝不邻近日顶包）。"""
    import sector_history

    for payload in sector_history.list_sector_close_snapshots(end=trade_date):
        if payload.get("trade_date") == trade_date:
            return payload
    return None


def _load_inflow_streaks(trade_date: str) -> dict[str, int]:
    """连续主力净流入天数：从 T 往前逐份 close 快照数 today_net_yi>0 连续天数。

    中途快照缺该板块或净额为 None 即断（缺数据不猜值）。
    """
    import sector_history

    payloads = [
        p for p in sector_history.list_sector_close_snapshots(end=trade_date)
        if p.get("trade_date") <= trade_date
    ][-_STREAK_LOOKBACK:]
    # 按时间正序逐日累计：净流入 +1 / 净流出或缺数据清零，
    # 走到最新日留下的值即「截至 T 的连续净流入天数」。
    # 中间快照缺该板块同属缺数据：一并清零（前正→缺档→再正 ≠ 连续）。
    streaks: dict[str, int] = {}
    for payload in payloads:
        items = payload.get("items") or []
        day_net = {
            str(it.get("sector") or ""): it.get("today_net_yi")
            for it in items
        }
        for name in streaks:
            if name not in day_net:
                streaks[name] = 0
        for name, net in day_net.items():
            if net is not None and float(net) > 0:
                streaks[name] = streaks.get(name, 0) + 1
            else:
                streaks[name] = 0
    return streaks


def _load_ths_limit_ups(trade_date: str) -> dict[str, int | None]:
    """ths 90 行业日档 → {EM 板块名: 涨停数}。名字匹配：剥后缀精确 → 双向唯一子串。

    未命中一律 None（缺数据），不硬配——miss 白名单铁律。
    """
    rows: list[dict] = []
    try:
        with closing_conn() as conn:
            rows = conn.execute(
                "SELECT sector_name, limit_ups FROM sector_snapshots WHERE trade_date=?",
                (trade_date,),
            ).fetchall()
    except Exception:
        logger.warning("联动雷达读 ths 行业日档失败 date=%s", trade_date, exc_info=True)
        return {}
    ths_map: dict[str, int] = {}
    for row in rows:
        try:
            ths_map[str(row["sector_name"] or "")] = int(row["limit_ups"] or 0)
        except (TypeError, ValueError, KeyError, IndexError):
            continue
    return ths_map


def _ths_archive_head(trade_date: str) -> str | None:
    """ths 行业日档（sector_snapshots）≤ trade_date 的最新档日。

    2026-11-03 终审止血：档头落后于数据日（归档断供/停更）时披露
    stale_date，供接口消费方判断「涨停数列为什么全缺」；无档/读失败
    一律 None（缺数据不猜值）。
    """
    try:
        with closing_conn() as conn:
            row = conn.execute(
                "SELECT MAX(trade_date) AS head FROM sector_snapshots WHERE trade_date<=?",
                (trade_date,),
            ).fetchone()
    except Exception:
        logger.warning("联动雷达读 ths 日档档头失败 date=%s", trade_date, exc_info=True)
        return None
    if row is None or row["head"] is None:
        return None
    return str(row["head"])


def _load_zha_ban_count(trade_date: str) -> int | None:
    """炸板数：market_verdict 链直写 market_pulse_history.zha_ban_count 列
    （market_pulse._read_rows 的 _PULSE_FIELDS 不含该列，get_market_pulse
    的行拿不到——同表直读，取不到/取失败一律 None 披露缺数据）。"""
    try:
        with closing_conn() as conn:
            row = conn.execute(
                "SELECT zha_ban_count FROM market_pulse_history WHERE trade_date=?",
                (trade_date,),
            ).fetchone()
    except Exception:
        logger.warning("联动雷达读炸板数失败 date=%s", trade_date, exc_info=True)
        return None
    if row is None or row["zha_ban_count"] is None:
        return None
    try:
        return int(row["zha_ban_count"])
    except (TypeError, ValueError):
        return None


def closing_conn():
    from contextlib import closing

    return closing(get_conn())


def match_ths_limit_ups(board_names: list[str], ths_map: dict[str, int]) -> dict[str, int | None]:
    """EM 板块名 → ths 行业涨停数（剥后缀精确 → 双向唯一子串；未命中 None）。"""
    if not ths_map:
        return {name: None for name in board_names}
    stripped_ths: dict[str, str] = {
        _THS_NAME_STRIP.sub("", k) or k: k for k in ths_map
    }
    result: dict[str, int | None] = {}
    for name in board_names:
        bare = _THS_NAME_STRIP.sub("", str(name or "")) or str(name)
        hit = ths_map.get(bare) if bare in ths_map else None
        if hit is None and bare in stripped_ths:
            hit = ths_map[stripped_ths[bare]]
        if hit is None:
            subs = [orig for s, orig in stripped_ths.items() if s and (s in bare or bare in s)]
            if len(subs) == 1:
                hit = ths_map[subs[0]]
        result[name] = hit
    return result


def _load_index_pcts(trade_date: str) -> tuple[dict[str, float | None], bool]:
    """指数当日涨跌幅（%）；当日 bar 缺失即缺数据。返回 ({key: pct}, degraded)。"""
    out: dict[str, float | None] = {}
    degraded = False
    for key, ts_code in _INDEX_CODES.items():
        try:
            records = tc.get_index_daily(ts_code, days=10, date_iso=trade_date)
            closes = {r["date"]: float(r["close"]) for r in records or [] if r.get("close")}
            if trade_date not in closes:
                out[key] = None
                continue
            dates = sorted(d for d in closes if d <= trade_date)
            idx = dates.index(trade_date)
            if idx == 0:
                out[key] = None
                continue
            prev = closes[dates[idx - 1]]
            out[key] = round((closes[trade_date] / prev - 1) * 100, 2)
        except Exception:
            logger.warning("联动雷达指数日线失败 %s %s", ts_code, trade_date, exc_info=True)
            out[key] = None
            degraded = True
    return out, degraded


def _load_market_main_flow(trade_date: str) -> float | None:
    """全A主力净流入（元），只取 trade_date 精确匹配行（三级链内部自带兜底）。"""
    try:
        behavior = tc._get_market_fund_behavior(trade_date.replace("-", ""), days=5)
    except Exception:
        logger.warning("联动雷达全A主力净额失败 date=%s", trade_date, exc_info=True)
        return None
    for item in behavior.get("items") or []:
        if item.get("trade_date") == trade_date and item.get("main_net_yi") is not None:
            return _yi_to_yuan(item["main_net_yi"])
    return None


def _market_layer(
    trade_date: str,
    snapshot: dict | None,
    pulse_row: dict | None,
) -> tuple[dict, list[dict], dict[str, str]]:
    """盘面资金层。返回 (payload, risk_warnings, source_time)。"""
    warnings: list[dict] = []
    source_time = {"market": None, "sector_fund": None}
    main_net_yi = None
    indices: dict[str, float | None] = {}
    north_or_tier = None

    indices, idx_degraded = _load_index_pcts(trade_date)
    missing_idx = [key for key, value in indices.items() if value is None]
    if idx_degraded:
        warnings.append({
            "code": "SOURCE_DEGRADED", "level": "warn",
            "message": "指数日线部分降级至备源（tushare 主源缺当日 bar）",
        })
    elif missing_idx:
        # 当日 bar 缺失（非备源降级路径）同样必须披露，不许静默 null
        warnings.append({
            "code": "SOURCE_DEGRADED", "level": "warn",
            "message": f"指数日线当日 bar 缺失：{'、'.join(missing_idx)}（涨跌幅置缺数据）",
        })
    main_net = _load_market_main_flow(trade_date)
    if main_net is None:
        warnings.append({
            "code": "STOCK_FUND_MISSING", "level": "warn",
            "message": "大盘主力净流入缺失（全A大单三级链当日无档）",
        })
    if snapshot:
        ths_tier = snapshot.get("stock_level_fallback_ths") or {}
        if ths_tier.get("super_large_net_yi") is not None:
            north_or_tier = {
                "kind": "tier_fund",
                "super_large_net_inflow": _yi_to_yuan(ths_tier.get("super_large_net_yi")),
                "large_net_inflow": _yi_to_yuan(ths_tier.get("large_net_yi")),
                "mid_net_inflow": _yi_to_yuan(ths_tier.get("mid_net_yi")),
                "small_net_inflow": _yi_to_yuan(ths_tier.get("small_net_yi")),
                "source": "ths_wencai",
                "as_of": ths_tier.get("captured_at"),
            }
        else:
            warnings.append({
                "code": "STOCK_FUND_MISSING", "level": "warn",
                "message": "北向资金无数据源，分层资金当日档缺失",
            })
        source_time["sector_fund"] = snapshot.get("generated_at")
    else:
        north_or_tier = None

    breadth = {
        "up_count": pulse_row.get("up") if pulse_row else None,
        "down_count": pulse_row.get("down") if pulse_row else None,
        "limit_up_count": pulse_row.get("limit_up") if pulse_row else None,
        "limit_down_count": pulse_row.get("limit_down") if pulse_row else None,
    }
    flat_count = pulse_row.get("flat") if pulse_row else None
    turnover_total = _yi_to_yuan(pulse_row.get("amount_yi")) if pulse_row else None
    if pulse_row:
        source_time["market"] = pulse_row.get("updated_at") or trade_date
    else:
        warnings.append({
            "code": "SECTOR_PCT_MISSING", "level": "warn",
            "message": "盘面广度缺失（market_pulse 无当日档：涨跌家数/涨停跌停/成交额）",
        })
    amount_percentile = pulse_row.get("amount_percentile") if pulse_row else None
    zha_ban_count = _load_zha_ban_count(trade_date)
    highest_board = pulse_row.get("highest_board") if pulse_row else None

    state, summary, fake_boom = _market_verdict(
        breadth, flat_count, main_net, indices, amount_percentile,
        turnover_total, _sector_headline(snapshot),
    )

    payload = {
        "turnover_total": turnover_total,
        "amount_percentile": amount_percentile,
        "indices": indices,
        "breadth": breadth,
        "flat_count": flat_count,
        "zha_ban_count": zha_ban_count,
        "highest_board": highest_board,
        "main_net_inflow": main_net,
        "north_or_tier_fund": north_or_tier,
        "market_state": state,
        "fake_boom": fake_boom,
        "summary_text": summary,
    }
    return payload, warnings, source_time


def _sector_headline(snapshot: dict | None) -> str:
    """判词用吸金板块提示：取当日净流入前二板块名。"""
    if not snapshot:
        return ""
    items = [
        it for it in (snapshot.get("items") or [])
        if it.get("today_net_yi") is not None and not _is_statistical(str(it.get("sector") or ""))
    ]
    items.sort(key=lambda it: -float(it["today_net_yi"]))
    names = [str(it.get("sector") or "") for it in items[:2] if float(it["today_net_yi"]) > 0]
    return "、".join(names)


def _market_verdict(
    breadth: dict,
    flat_count,
    main_net: float | None,
    indices: dict[str, float | None],
    amount_percentile,
    turnover_total,
    hot_sectors: str,
) -> tuple[str, str, bool]:
    """盘面状态：进攻/震荡/防守/退潮 + 虚假繁荣点破。严格优先级：虚假繁荣→退潮→进攻→防守→震荡。"""
    up = breadth.get("up_count")
    down = breadth.get("down_count")
    limit_up = breadth.get("limit_up_count")
    limit_down = breadth.get("limit_down_count")
    # 涨跌家数任一缺失即不推断占比（缺数据不猜值，不许拿 0 拼假分母）
    breadth_ratio = (
        up / (up + down)
        if (up is not None and down is not None and (up + down) > 0)
        else None
    )
    limit_diff = (
        limit_up - limit_down
        if limit_up is not None and limit_down is not None
        else None
    )
    idx_vals = [v for v in indices.values() if v is not None]
    idx_avg = sum(idx_vals) / len(idx_vals) if idx_vals else None

    amount_txt = ""
    if turnover_total:
        wan_yi = turnover_total / 1e12
        amount_txt = f"两市成交{wan_yi:.2f}万亿"
        if amount_percentile is not None:
            amount_txt += f"（分位{amount_percentile:.0f}%）"
        amount_txt += "，"

    fund_txt = "主力净流入数据缺失"
    if main_net is not None:
        yi = main_net / 1e8
        fund_txt = f"主力净{'流入' if main_net >= 0 else '流出'}{abs(yi):.0f}亿"

    breadth_txt = ""
    if breadth_ratio is not None:
        breadth_txt = f"上涨占比{breadth_ratio * 100:.0f}%，"
    limit_txt = ""
    if limit_diff is not None:
        limit_txt = f"涨停{limit_up}家/跌停{limit_down}家，"
    hot_txt = f"{hot_sectors}同步吸金，" if hot_sectors else ""

    fake_boom = bool(
        idx_avg is not None and idx_avg > 0.3
        and main_net is not None and main_net < 0
        and ((breadth_ratio is not None and breadth_ratio < 0.5) or (limit_diff is not None and limit_diff < 10))
    )
    if fake_boom:
        return (
            "防守",
            f"{amount_txt}{fund_txt}，{breadth_txt}指数反弹但资金离场、上涨面收缩，"
            "盘面偏虚假繁荣（权重撑盘）。",
            True,
        )
    if (
        main_net is not None and main_net < 0
        and breadth_ratio is not None and breadth_ratio < 0.45
        and (limit_diff is not None and limit_diff <= 0)
    ):
        return (
            "退潮",
            f"{amount_txt}{fund_txt}，{breadth_txt}{limit_txt}赚钱效应收缩，盘面退潮。",
            False,
        )
    if (
        main_net is not None and main_net > 0
        and breadth_ratio is not None and breadth_ratio >= 0.55
        and (
            limit_diff is None or limit_diff >= 10
            or (50.0 if amount_percentile is None else amount_percentile) >= 60
        )
    ):
        return (
            "进攻",
            f"{amount_txt}{fund_txt}，{hot_txt}{breadth_txt}盘面偏进攻。",
            False,
        )
    if main_net is not None and main_net < 0:
        return (
            "防守",
            f"{amount_txt}{fund_txt}，{breadth_txt}{limit_txt}盘面偏防守。",
            False,
        )
    return (
        "震荡",
        f"{amount_txt}{fund_txt}，{breadth_txt}{limit_txt}盘面震荡，方向待确认。",
        False,
    )


def _clean_sectors(snapshot: dict) -> tuple[list[dict], int]:
    """统计/风格板块剔除（sector_family 口径 + PRD 增量正则），返回 (保留items, 剔除数)。"""
    kept: list[dict] = []
    removed = 0
    for it in snapshot.get("items") or []:
        name = str(it.get("sector") or "")
        if not name:
            continue
        if _is_statistical(name):
            removed += 1
            continue
        kept.append(it)
    kept.sort(key=lambda it: str(it.get("sector") or ""))
    return kept, removed


def _score_with_breakdown(
    weights: dict[str, tuple[str, float]],
    raws: dict[str, float | None],
    scores: dict[str, float | None],
    penalty_key: str | None,
    penalty_score: float | None,
    penalty_raw: int | None,
) -> tuple[float, float, list[dict]]:
    """统一分项输出：缺失 → status=missing、score=None；总分=Σ有效(分×权)；
    effective_weight=Σ有效权重（不摊给缺失项）。"""
    breakdown: list[dict] = []
    total = 0.0
    effective = 0.0
    for key, (label, weight) in weights.items():
        if key == penalty_key:
            raw, score, status = penalty_raw, penalty_score, "ok"
        else:
            raw = raws.get(key)
            score = scores.get(key)
            status = "ok" if score is not None else "missing"
        if status == "ok" and score is not None:
            total += float(score) * weight
            effective += weight
        breakdown.append({
            "key": key, "label": label, "weight": weight,
            "raw": raw, "score": score, "status": status,
        })
    return round(total, 1), round(effective, 2), breakdown


def _classify_sector_state(
    net: float | None,
    ratio: float | None,
    pct: float | None,
    up_ratio: float | None,
    streak: int | None,
    five_net: float | None,
    limit_up: int | None,
    net_pctile: float | None,
    pct_pctile: float | None,
) -> tuple[str, str]:
    """板块六态瀑布（优先级从高到低）：退潮>拥挤>背离>加速>扩散>启动>catch-all。

    条件字段缺失 → 该状态不可命中（不猜值），落入 catch-all。
    加速须涨停数 >=3 家确认；涨停数缺失（None）不可命中加速
    （2026-11-03 终审止血：ths 日档停更期间缺确认一律不许判加速，
    防六态系统性偏乐观），落瀑布后续状态。
    """
    if net is not None and net < 0:
        breadth_hit = up_ratio is not None and up_ratio < 0.35
        weak_price = pct_pctile is not None and pct_pctile <= 30
        if breadth_hit or weak_price:
            why = "上涨占比<35%" if breadth_hit else "涨幅居末30%"
            return "退潮", f"主力净流出且{why}"
    if (
        five_net is not None and five_net > 0 and net is not None
        and net < 0.3 * (five_net / 5.0)
        and pct is not None and pct < 1.5
    ):
        return "拥挤", "五日净额高位但当日资金转弱、涨幅收窄"
    if (
        net is not None and net > 0
        and net_pctile is not None and net_pctile >= 70
        and pct is not None and pct < 0.3
    ):
        return "背离", "净流入居前但价格滞涨"
    if (
        ratio is not None and ratio > 0.06 and pct is not None and pct > 2.5
        and limit_up is not None and limit_up >= 3
    ):
        return "加速", "净流入占比>6%且涨幅>2.5%（涨停≥3家确认）"
    if (
        net is not None and net > 0
        and pct is not None and pct > 1.2
        and up_ratio is not None and up_ratio > 0.70
    ):
        return "扩散", "资金流入且板块内多股同步上涨"
    if (
        net is not None and net > 0 and streak == 1
        and pct is not None and 0.5 <= pct <= 2.0
    ):
        return "启动", "资金首日转正、价格刚开始走强"
    if net is not None and net > 0:
        return "启动", "资金流入，价格确认不足，暂按启动观察"
    return "观察", "资金与价格信号不满足六态判定（含缺数据项）"


def _sector_rows(
    snapshot: dict,
    trade_date: str,
) -> tuple[list[dict], list[dict]]:
    """板块资金层行构建 + 评分 + 六态。返回 (rows, global_warnings)。"""
    kept, removed = _clean_sectors(snapshot)
    warnings: list[dict] = []
    if removed:
        warnings.append({
            "code": "STAT_BOARDS_FILTERED", "level": "info",
            "message": f"已剔除统计/风格板块 {removed} 个（昨日涨停、连板、风格池等）",
        })
    if not kept:
        return [], warnings

    streaks = _load_inflow_streaks(trade_date)
    ths_limit_map = _load_ths_limit_ups(trade_date)
    limit_by_name = match_ths_limit_ups([str(it.get("sector") or "") for it in kept], ths_limit_map)

    net_raw: dict[str, float] = {}
    ratio_raw: dict[str, float] = {}
    pct_raw: dict[str, float] = {}
    up_raw: dict[str, float] = {}
    for it in kept:
        name = str(it.get("sector") or "")
        if it.get("today_net_yi") is not None:
            net_raw[name] = float(it["today_net_yi"])
        if it.get("amount_yi") not in (None, 0) and it.get("today_net_yi") is not None:
            ratio_raw[name] = float(it["today_net_yi"]) / float(it["amount_yi"])
        if it.get("pct_chg") is not None:
            pct_raw[name] = float(it["pct_chg"])
        if it.get("up_ratio") is not None:
            up_raw[name] = float(it["up_ratio"]) / 100.0
    net_scores = _percentile_scores(net_raw)
    ratio_scores = _percentile_scores(ratio_raw)
    pct_scores = _percentile_scores(pct_raw)
    up_scores = _percentile_scores(up_raw)
    streak_scores = _percentile_scores(
        {k: v for k, v in streaks.items() if k in net_raw}
    )

    rows: list[dict] = []
    for it in kept:
        name = str(it.get("sector") or "")
        net = net_raw.get(name)
        ratio = ratio_raw.get(name)
        pct = pct_raw.get(name)
        up_ratio = up_raw.get(name)
        streak = streaks.get(name)
        five_net = float(it["five_day_net_yi"]) if it.get("five_day_net_yi") is not None else None
        limit_up = limit_by_name.get(name)
        raws = {
            "net_inflow": _yi_to_yuan(net),
            "inflow_ratio": round(ratio, 4) if ratio is not None else None,
            "price_confirm": pct,
            "up_ratio": round(up_ratio, 4) if up_ratio is not None else None,
            "consecutive_days": float(streak) if streak is not None else None,
            "stock_diffusion": None,  # MVP：逐股资金无全板归档，显式缺数据
        }
        scores = {
            "net_inflow": net_scores.get(name),
            "inflow_ratio": ratio_scores.get(name),
            "price_confirm": pct_scores.get(name),
            "up_ratio": up_scores.get(name),
            "consecutive_days": streak_scores.get(name),
            "stock_diffusion": None,
        }
        # 先判状态（惩罚分依赖状态），再评分
        state, reason = _classify_sector_state(
            net, ratio, pct, up_ratio, streak, five_net, limit_up,
            net_scores.get(name), pct_scores.get(name),
        )
        penalty_score = _PENALTY_SCORE.get(state, 100.0)
        penalty_raw = 0 if state not in _PENALTY_SCORE else (
            1 if state == "拥挤" else 2
        )
        total, effective, breakdown = _score_with_breakdown(
            _SECTOR_WEIGHTS, raws, scores, "crowded_penalty",
            penalty_score, penalty_raw,
        )
        if pct is None:
            warnings.append({
                "code": "SECTOR_PCT_MISSING", "level": "warn",
                "message": f"板块涨幅缺失：{name}",
            })
        rows.append({
            "sector_code": it.get("board_code") or "",
            "sector_name": name,
            "board_kind": it.get("board_kind"),
            "change_pct": pct,
            "main_net_inflow": raws["net_inflow"],
            "inflow_to_turnover": raws["inflow_ratio"],
            "turnover": _yi_to_yuan(it.get("amount_yi")),
            "up_ratio": raws["up_ratio"],
            "limit_up_count": limit_up,
            "consecutive_inflow_days": streak,
            "five_day_net_inflow": _yi_to_yuan(five_net),
            "turnover_pct": it.get("turnover_pct"),
            "fund_strength_score": scores.get("net_inflow"),
            "price_confirm_score": scores.get("price_confirm"),
            "total_score": total,
            "effective_weight": effective,
            "confidence": effective,
            "sector_state": state,
            "state_reason": reason,
            "score_breakdown": breakdown,
        })
    rows.sort(key=lambda r: (-r["total_score"], r["sector_name"]))
    return rows, warnings


def _cache_get_radar(cache_key: str, date_iso: str | None) -> dict | None:
    with _CACHE_LOCK:
        cached = _CACHE.get(cache_key)
    if not cached:
        return None
    ts, payload = cached
    cached_td = str(payload.get("trade_date") or "")
    # latest 键需核验最新 ready 收盘日未推进，避免 15:00 新收盘档落库后仍返回昨日缓存
    if not date_iso:
        latest = _latest_ready_trade_date()
        if latest and cached_td != latest:
            return None
    ttl = post_close_ttl(
        cached_td,
        live_ttl=_CACHE_TTL_SECONDS,
        archive_ready=bool(payload.get("available")),
    )
    if time.time() - ts < ttl:
        return payload
    return None


def get_linkage_fund_radar(date_iso: str | None = None) -> dict:
    """联动雷达主端点：盘面层 + 板块层 + 风险层，单 as_of 口径。"""
    cache_key = f"radar:{date_iso or 'latest'}"
    hit = _cache_get_radar(cache_key, date_iso)
    if hit is not None:
        return hit

    return _RADAR_FLIGHT.do(cache_key, lambda: _build_linkage_fund_radar_cached(cache_key, date_iso))


def _build_linkage_fund_radar_cached(cache_key: str, date_iso: str | None) -> dict:
    hit = _cache_get_radar(cache_key, date_iso)
    if hit is not None:
        return hit
    now = time.time()

    warnings: list[dict] = []
    latest = _latest_ready_trade_date()
    replay = bool(date_iso)
    trade_date = date_iso if date_iso else latest
    data_scope = "replay" if replay else "close"

    base = {
        "trade_date": trade_date,
        "as_of": None,
        "data_scope": data_scope,
        "available": False,
        "source_time": {
            "market": None, "sector_fund": None,
            "stock_fund": None, "board_member": None,
        },
        "risk_warnings": [],
        "market_layer": None,
        "sector_layer": [],
        "ths_limit_archive_date": None,
    }
    if not trade_date:
        base["risk_warnings"].append({
            "code": "SOURCE_DEGRADED", "level": "warn",
            "message": "无任何 ready 收盘快照，联动雷达暂不可用",
        })
        return base
    if replay and not _snapshot_ready(trade_date):
        base["risk_warnings"].append({
            "code": "SOURCE_DEGRADED", "level": "warn",
            "message": f"回放档 {trade_date} 无 ready 收盘快照，宁可缺不可造",
        })
        return base

    snapshot = _load_snapshot(trade_date)
    pulse = _load_pulse_row(trade_date)
    market_layer, market_warnings, source_time = _market_layer(trade_date, snapshot, pulse)
    warnings.extend(market_warnings)
    sector_rows, sector_warnings = _sector_rows(snapshot, trade_date) if snapshot else ([], [])
    warnings.extend(sector_warnings)
    # ths 日档档头披露（终审止血 2026-11-03）：涨停数源断供/停更时把 stale_date
    # 明明白白带出去，消费方不该只看到一堆 null 猜原因。
    ths_archive_date = _ths_archive_head(trade_date)
    if snapshot and ths_archive_date and ths_archive_date != trade_date:
        warnings.append({
            "code": "SOURCE_DEGRADED", "level": "warn",
            "message": f"ths 行业涨停数档停在 {ths_archive_date}（当日无档，"
                       "板块涨停数列缺数据，不猜值）",
        })
    if not snapshot:
        warnings.append({
            "code": "SOURCE_DEGRADED", "level": "warn",
            "message": "板块资金层缺失（无当日 ready 快照）",
        })
    if snapshot and snapshot.get("source_errors"):
        warnings.append({
            "code": "SOURCE_DEGRADED", "level": "warn",
            "message": f"快照采集存在降级：{'; '.join(map(str, snapshot.get('source_errors') or []))}",
        })
    if snapshot and snapshot.get("coverage_pct") is not None and float(snapshot["coverage_pct"]) < 85:
        warnings.append({
            "code": "SOURCE_DEGRADED", "level": "warn",
            "message": f"板块快照覆盖率 {snapshot.get('coverage_pct'):.0f}%（<85% 资金完整性门槛）",
        })
    # 个股层提示：主端点不展开个股，回放档不可展开
    if replay:
        warnings.append({
            "code": "SECTOR_OK_STOCK_MISSING", "level": "warn",
            "message": "回放档无逐股资金归档，个股层不可展开（仅最新交易日可用）",
        })
    elif latest and latest != trade_date:
        warnings.append({
            "code": "DATA_TIME_MISMATCH", "level": "warn",
            "message": f"最新快照日 {latest} 与数据日 {trade_date} 不一致，已按 {trade_date} 收盘口径展示",
        })

    base.update({
        "available": True,
        "as_of": (snapshot or {}).get("generated_at") or (pulse or {}).get("updated_at") or trade_date,
        "source_time": {
            "market": source_time.get("market"),
            "sector_fund": source_time.get("sector_fund"),
            "stock_fund": None if replay else latest,
            "board_member": trade_date,
        },
        "risk_warnings": warnings,
        "market_layer": market_layer,
        "sector_layer": sector_rows,
        "ths_limit_archive_date": ths_archive_date,
    })
    with _CACHE_LOCK:
        _CACHE[cache_key] = (now, base)
    return base


def _snapshot_ready(trade_date: str) -> bool:
    import sector_history

    return bool(sector_history.has_ready_sector_close_snapshot(trade_date))


def _load_pulse_row(trade_date: str) -> dict | None:
    import market_pulse

    try:
        data = market_pulse.get_market_pulse(date_iso=trade_date, days=5)
    except Exception:
        logger.warning("联动雷达读市场脉搏失败 date=%s", trade_date, exc_info=True)
        return None
    for row in data.get("days") or []:
        if str(row.get("trade_date") or "") == trade_date:
            return dict(row)
    return None


# ---------------------------------------------------------------------------
# 个股资金层（点板块展开）
# ---------------------------------------------------------------------------

def _classify_stock_state(
    fund: float | None,
    ratio: float | None,
    pct: float | None,
    vol_multiple: float | None,
    is_limit_up: bool | None,
    pct_rank_top: bool | None,
    sector_state: str,
    fund_rank_top: bool | None,
) -> tuple[str, str]:
    """个股六态瀑布（优先级从高到低）：退潮>高位滞涨>资金背离>独走>核心共振>跟随确认>观察。

    条件字段缺失 → 该状态不可命中（不猜值）。
    """
    if fund is not None and fund < 0 and pct is not None and pct < 0:
        return "退潮", "主力净流出且股价下跌"
    if pct is not None and pct >= 5 and (
        (fund is not None and fund < 0) or (ratio is not None and ratio < 0.01)
    ):
        return "高位滞涨", "涨幅高但资金转弱/占比极低"
    if (
        fund is not None and fund > 0
        and ratio is not None and ratio > 0.05
        and pct is not None and pct < 0.5
    ):
        return "资金背离", "主力流入占比高但价格滞涨"
    offensive = sector_state in ("启动", "扩散", "加速")
    defensive = sector_state in ("退潮", "背离", "拥挤", "观察")
    if defensive and fund is not None and fund > 0 and (
        (pct is not None and pct > 4) or is_limit_up
    ):
        return "独走", "板块走弱但个股独立走强"
    if (
        offensive and fund_rank_top is not None and fund_rank_top
        and ratio is not None and ratio > 0.08
    ):
        return "核心共振", "板块进攻且个股资金居前、占比>8%"
    if offensive and fund is not None and fund > 0 and (
        vol_multiple is not None and vol_multiple > 1.2
    ):
        return "跟随确认", "板块进攻且个股放量跟随"
    return "观察", "个股信号不满足六态判定（含缺数据项）"


def _newer_session_exists(snapshot_date: str) -> bool:
    """快照日之后是否存在已开始的交易时段（今天若是交易日也算已开始）。

    个股层放行闸门：快照日之后开了新时段，drilldown 实时链给的就是新时段数据，
    与快照口径错位，必须 fail-closed。日历不可用按 True 处理（不服务）。
    """
    from datetime import datetime as _dt

    snap_c = str(snapshot_date or "").replace("-", "")
    if not snap_c:
        return True
    today_c = _dt.now(tc._CN_TZ).strftime("%Y%m%d")
    try:
        cal = tc.pro.trade_cal(
            exchange="SSE", start_date=snap_c, end_date=today_c,
            is_open="1", fields="cal_date",
        )
        open_days = sorted(str(v) for v in cal["cal_date"].tolist())
    except Exception:
        logger.warning("个股层交易日历查询失败 snap=%s", snapshot_date, exc_info=True)
        return True
    return any(d > snap_c for d in open_days)


def get_linkage_fund_radar_stocks(board_code: str, date_iso: str | None = None) -> dict:
    """个股资金层：最新交易日走实时三级降级链；回放/已开新时段读逐股资金日档（2026-11-04），
    无档 fail-closed（SECTOR_OK_STOCK_MISSING），绝不邻近日顶包。"""
    import sector_linkage
    import stock_fund_archive

    latest = _latest_ready_trade_date()
    trade_date = date_iso or latest
    base = {
        "trade_date": trade_date,
        "as_of": None,
        "data_scope": "replay" if date_iso and date_iso != latest else "close",
        "available": False,
        "sector": {"sector_code": board_code, "sector_name": None,
                   "sector_state": None, "total_score": None, "confidence": None},
        "stocks": [],
        "risk_warnings": [],
        "source_time": {"stock_fund": None, "board_member": None},
    }
    archived = None
    if not latest or trade_date != latest or _newer_session_exists(latest):
        archived = (
            stock_fund_archive.get_archived_board_stocks(board_code, trade_date) if trade_date else None
        )
        if archived is None:
            base["risk_warnings"].append({
                "code": "SECTOR_OK_STOCK_MISSING", "level": "warn",
                "message": "该日无逐股资金归档（日档自 2026-11-04 上线起积累，不造数）",
            })
            return base

    # 找板块行（走同一条评分管线，保证与板块层的名称/状态/得分完全一致）
    snapshot = _load_snapshot(trade_date)
    sector_row = None
    for row in _sector_rows(snapshot, trade_date)[0] if snapshot else []:
        if str(row.get("sector_code") or "") == str(board_code):
            sector_row = row
            break
    if sector_row is None:
        base["risk_warnings"].append({
            "code": "SOURCE_DEGRADED", "level": "warn",
            "message": f"快照中无板块 {board_code}",
        })
        return base
    sector_name = str(sector_row.get("sector_name") or "")
    sector_state = str(sector_row.get("sector_state") or "")
    sector_score = sector_row.get("total_score")

    drill = archived or sector_linkage.sector_drilldown_stocks(sector_name, limit=200)
    if not drill.get("found"):
        base["risk_warnings"].append({
            "code": "SECTOR_OK_STOCK_MISSING", "level": "warn",
            "message": f"板块 {sector_name} 成分股全源失败",
        })
        return base
    raw_stocks = drill.get("stocks") or []
    if len(raw_stocks) < 5:
        base["risk_warnings"].append({
            "code": "INSUFFICIENT_SAMPLE", "level": "warn",
            "message": f"板块 {sector_name} 有效成分股 {len(raw_stocks)} 只（<5），评分可信度下调",
        })
    if drill.get("source") and drill.get("source") not in ("eastmoney", "archive"):
        base["risk_warnings"].append({
            "code": "SOURCE_DEGRADED", "level": "warn",
            "message": f"成分股降级至 {drill.get('source')}",
        })
    if archived is not None and archived.get("fund_source") == "tushare":
        base["risk_warnings"].append({
            "code": "SOURCE_DEGRADED", "level": "warn",
            "message": "个股资金为 Tushare 口径（大单+特大单，东财不可用整板兜底），与板块层东财口径不同",
        })
    fund_missing = sum(1 for s in raw_stocks if s.get("fund_net_yi") is None)
    if fund_missing:
        base["risk_warnings"].append({
            "code": "STOCK_FUND_MISSING", "level": "warn",
            "message": f"{fund_missing} 只成分股主力净流入缺失（fund_source={drill.get('fund_source') or '无'}）",
        })
    if drill.get("fund_coverage", 0) * 2 < len(raw_stocks):
        base["risk_warnings"].append({
            "code": "SECTOR_OK_STOCK_MISSING", "level": "warn",
            "message": "板块资金完整但个股资金覆盖率<50%",
        })

    # 涨停池 join + 板块内横截面
    limit_symbols: set[str] = set()
    try:
        pool = tc.get_market_limit_pool(date_iso=trade_date, direction="up", limit=400)
        for row in pool.get("stocks") or []:
            if row.get("symbol"):
                limit_symbols.add(str(row["symbol"]))
    except Exception:
        logger.warning("联动雷达涨停池 join 失败 date=%s", trade_date, exc_info=True)
        base["risk_warnings"].append({
            "code": "SOURCE_DEGRADED", "level": "warn",
            "message": "涨停池不可用，是否涨停列缺失",
        })

    funds = {s["symbol"]: float(s["fund_net_yi"]) for s in raw_stocks if s.get("fund_net_yi") is not None and s.get("symbol")}
    pcts = {s["symbol"]: float(s["pct_chg"]) for s in raw_stocks if s.get("pct_chg") is not None and s.get("symbol")}
    ratios = {
        s["symbol"]: float(s["fund_net_yi"]) / float(s["amount_yi"])
        for s in raw_stocks
        if s.get("fund_net_yi") is not None and s.get("amount_yi") not in (None, 0) and s.get("symbol")
    }
    fund_scores = _percentile_scores(funds)
    pct_scores = _percentile_scores(pcts)
    ratio_scores = _percentile_scores(ratios)
    fund_rank_sorted = sorted(funds, key=lambda k: -funds[k])
    fund_rank_top_set = set(fund_rank_sorted[: max(1, len(fund_rank_sorted) // 5)])  # 前 20%
    pct_sorted = sorted(pcts, key=lambda k: -pcts[k])
    pct_top_set = set(pct_sorted[: max(1, len(pct_sorted) // 10)])  # 前 10% 领涨

    stocks_out: list[dict] = []
    for s in raw_stocks:
        symbol = str(s.get("symbol") or "")
        fund = funds.get(symbol)
        ratio = ratios.get(symbol)
        pct = pcts.get(symbol)
        vol = s.get("vol_multiple")
        is_limit = symbol in limit_symbols if limit_symbols else None
        turnover = s.get("turnover_pct")
        raws = {
            "net_inflow": _yi_to_yuan(fund),
            "inflow_ratio": round(ratio, 4) if ratio is not None else None,
            "price_confirm": pct,
            "volume_health": round(min(float(vol), 3.0) / 3.0, 4) if vol is not None else None,
            "sector_linkage": float(sector_score) if sector_score is not None else None,
            "limit_lead": None,
        }
        limit_score = None
        if is_limit:
            limit_score = 100.0
        elif symbol in pct_top_set:
            limit_score = 85.0
        elif symbol in pct_scores:
            limit_score = round(pct_scores[symbol] * 0.70, 1)
        scores = {
            "net_inflow": fund_scores.get(symbol),
            "inflow_ratio": ratio_scores.get(symbol),
            "price_confirm": pct_scores.get(symbol),
            "volume_health": raws["volume_health"] * 100 if raws["volume_health"] is not None else None,
            "sector_linkage": raws["sector_linkage"],
            "limit_lead": limit_score,
        }
        raws["limit_lead"] = 1 if is_limit else (0 if is_limit is False else None)
        state, reason = _classify_stock_state(
            fund, ratio, pct, float(vol) if vol is not None else None,
            is_limit, symbol in pct_top_set if pct_sorted else None,
            sector_state, symbol in fund_rank_top_set if fund_rank_sorted else None,
        )
        total, effective, breakdown = _score_with_breakdown(
            _STOCK_WEIGHTS, raws, scores, None, None, None,
        )
        stocks_out.append({
            "symbol": symbol,
            "ts_code": s.get("ts_code"),
            "name": s.get("name"),
            "pct_chg": pct,
            "net_inflow": raws["net_inflow"],
            "inflow_to_turnover": raws["inflow_ratio"],
            "amount": _yi_to_yuan(s.get("amount_yi")),
            "turnover_pct": turnover,
            "vol_multiple": vol,
            "is_limit_up": is_limit,
            "new_high_intraday": None,  # 无日内高低价源，显式缺数据
            "fund_rank": fund_rank_sorted.index(symbol) + 1 if symbol in fund_rank_sorted else None,
            "total_score": total,
            "effective_weight": effective,
            "confidence": effective,
            "stock_state": state,
            "state_reason": reason,
            "score_breakdown": breakdown,
        })
    stocks_out.sort(key=lambda r: (-(r["total_score"] or 0), r["name"] or ""))
    base.update({
        "available": True,
        "as_of": trade_date,
        "sector": {
            "sector_code": board_code,
            "sector_name": sector_name,
            "sector_state": sector_state,
            "total_score": sector_score,
            "confidence": sector_row.get("confidence"),
        },
        "stocks": stocks_out,
        "source": drill.get("source"),
        "fund_source": drill.get("fund_source"),
        "source_time": {
            "stock_fund": archived["as_of"] if archived else trade_date,
            "board_member": trade_date,
        },
    })
    return base
