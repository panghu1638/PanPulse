"""共振·主线进攻选股器：共振确认家族的前排个股，多信号叠加打分。

目标口径（用户定义）：选出的票次日大概率上涨。可证伪设计：
- 必要条件是结构性的，不靠单一指标——
  1. 所属板块的家族判词 = mainline（当日+5日+10日资金+价格+广度全确认）；
  2. 个股是前排：板块涨停龙头（连板）或游资合力票（多席位净买）；
  3. 大盘姿态档 >= 试错（防守/熔断日不出票——追涨类策略在防守日历史胜率差）。
- 加分项：快讯催化（近3日被快讯直接点名）、家族共振5日资金、ETF 同向。
- 打分排序后取前 8 入 screener_picks；次日收益/超额与 T+5 曲线由选股跟踪
  既有评估机自动结算（沪深300超额口径，样本<20次不给胜率结论，同判词纪律）。
"""
from __future__ import annotations

import logging
from contextlib import closing
from typing import Any

from db import get_conn
from screener_base import (
    PICK_UPSERT_SQL,
    ScanDataUnavailable,
    _record_scan_batch,
    ensure_screener,
    ensure_writable_pick_date,
    evaluate_in_progress,
    is_screener_retired,
    is_stock_excluded,
    require_verdict_date,
    resolve_pick_entry,
    sentiment_gate_retryable,
    shadow_note_for_screener,
    SHADOW_PREFIX,
    universe_symbols,
)
from sector_family import family_of
from pyutil import to_float

logger = logging.getLogger(__name__)

OFFENSE_SCREENER_NAME = "共振·主线进攻"
# 持有期2天：2026-09-06 全部选股器 T+3→T+2（用户拍板：短线时效）；
# 已结算历史按 T+3 口径保留（证据链），不回改。
# （8/20 定3天依据：共振前排动能T+1~T+3兑现，持5天等来回吐）。
OFFENSE_HOLD_DAYS = 2
OFFENSE_BENCHMARK = "000300.SH"
OFFENSE_MAX_PICKS = 8
MAX_PICKS_PER_FAMILY = 3  # 单家族最多出 3 只：同族相关性高，占满前排等于押一个方向
OFFENSE_OVERHEAT_NAME = "过热·警示池"
# 正式池连板上限：≥3板进过热观察（2026-08-20 实录：3板5只+4板3只全亏均-15%最差
# -29.9%，2板4/9胜均-1.8%——板高是生死线；8/18防御批2板票全活）。
OFFENSE_MAX_STREAK = 2
# 主线酝酿档（2026-08-29 拍板）：主升期未至、共振确认家族为空时，5日资金持续
# 流入的板块降级出票。修复期天天有主线=没有主线（8/21 收紧）但不给出票口=修复
# 期彻底空窗（8/20 起实录 0 票）。折中：每家族 1 只、全池封顶 3 只、仍只收 1-2 板。
BREWING_MAX_PICKS = 3

# 打分权重（满分约100）：板块共振是地基，前排证据是主体，催化是增量
W_BOARD_MAINLINE = 30      # 所在板自身=共振确认（reflow 成员板打对折）
W_BOARD_REFLOW = 15
W_STREAK = 10              # 每连一板（封顶3板，防高位博傻）
W_SEAT = 4                 # 每个游资席位（封顶5席）
W_HOT_NET = 1              # 游资净买每亿（封顶10）
W_NEWS_CATALYST = 15       # 近3日被快讯直接点名（事件驱动）
W_FAMILY_FLOW = 8          # 家族共振5日资金为正
W_ETF_FLOW = 5             # 板块 ETF 资金同向



def _f(value: Any) -> float:
    return to_float(value, 0.0)


def compose_offense_candidates(
    mainline_items: list[dict],
    leaders_by_sector: dict[str, list[dict]],
    synergy_stocks: list[dict],
    family_verdicts: dict[str, dict],
    news_catalyst_symbols: set[str],
    max_picks: int = OFFENSE_MAX_PICKS,
    effective_families: dict[str, tuple[str, str | None]] | None = None,
    max_streak: int = OFFENSE_MAX_STREAK,
    board_membership: dict[str, str] | None = None,
) -> tuple[list[dict], list[dict]]:
    """纯函数：共振家族成员板 ×（龙头∪游资合力）→ 打分排序取前排。

    返回 (正式池, 过热观察池)：连板 > max_streak（默认2）的候选不进正式池，
    单独进过热观察池（打分同构，供观察档跟踪，不计入正式战绩）。
    分离出来便于单测：所有数据源以参数注入，网络/DB 都不碰。
    同一票同时是龙头又是游资合力时特征合并（连板+席位都计分）。
    effective_families：{symbol: (有效家族, 改判概念名)}，壳行业票（食品壳跟
    算力）按 F10 概念改挂后的家族；缺省时回退行业家族。
    """
    boards = {
        str(item.get("sector")): item
        for item in mainline_items
        if str(item.get("decision_state") or "") not in ("retreat", "distribution")
    }
    features: dict[str, dict] = {}

    def _collect(ts_code: str, name: str, sector: str, *,
                 streak: int = 0, seat_count: int = 0,
                 hot_net_yi: float = 0.0, pct_chg: float | None = None,
                 concept: str | None = None) -> None:
        if sector not in boards:
            return
        symbol = str(ts_code).split(".")[0]
        if not symbol:
            return
        entry = features.setdefault(symbol, {
            "ts_code": ts_code, "symbol": symbol,
            "name": name, "sector": sector,
            "streak": 0, "seat_count": 0, "hot_net_yi": 0.0,
            "pct_chg": pct_chg, "concept": concept,
        })
        # 同票跨来源：特征取并集（连板取最大、席位/净买取最大、名称取非空）
        entry["streak"] = max(entry["streak"], streak)
        entry["seat_count"] = max(entry["seat_count"], seat_count)
        entry["hot_net_yi"] = max(entry["hot_net_yi"], hot_net_yi)
        if not entry["name"] and name:
            entry["name"] = name
        if concept and not entry.get("concept"):
            entry["concept"] = concept

    for sector, leaders in (leaders_by_sector or {}).items():
        for leader in leaders:
            _collect(
                str(leader.get("ts_code") or ""),
                str(leader.get("name") or ""),
                sector,
                streak=int(_f(leader.get("streak"))),
                pct_chg=leader.get("pct_chg"),
                concept=leader.get("concept"),
            )
    for stock in synergy_stocks or []:
        industry = str(stock.get("industry") or "")
        symbol = str(stock.get("ts_code") or "").split(".")[0]
        eff_family, eff_concept = (effective_families or {}).get(
            symbol, (family_of(industry), None),
        )
        # 成分优先（2026-09-02 修正）：板块归属先查真实成分表，查不到才按
        # 家族相等匹配——旧行为「同家族第一个板块」产出过 星网锐捷↔消费白酒、
        # 芒果超媒↔乡村振兴 这类任意归属
        real_board = (board_membership or {}).get(symbol) or ""
        matched_sector = real_board if real_board in boards else next(
            (
                sector for sector in boards
                if str(boards[sector].get("family") or family_of(sector)) == eff_family
            ), "",
        )
        if matched_sector:
            _collect(
                str(stock.get("ts_code") or ""),
                str(stock.get("stock_name") or ""),
                matched_sector,
                # F2（2026-09-08 外部审查）：合力票必须带连板数——不传则默认 0，
                # streak>max_streak 的过热剔除对合力票失效，4 板票能进正式池
                streak=int(_f(stock.get("limit_streak"))),
                seat_count=int(_f(stock.get("seat_count"))),
                hot_net_yi=_f(stock.get("total_net_yi")),
                pct_chg=stock.get("pct_chg"),
                concept=eff_concept,
            )

    # 板块归属对账（2026-09-02）：成分表里查得到的用真实板块；查不到的标
    # 「家族关联」——入选依据是家族级前排（涨停/游资），不是该板块成分，
    # 板块列改显家族名，归因表不再挂任意同家族板块名
    if board_membership:
        for entry in features.values():
            real = board_membership.get(entry["symbol"]) or ""
            if real and real in boards:
                entry["sector"] = real
                entry["family_assoc"] = False
            else:
                entry["family_assoc"] = True
                fam = str(boards.get(entry["sector"], {}).get("family") or "")
                if fam:
                    entry["board_key"] = entry["sector"]
                    entry["sector"] = fam

    candidates: list[dict] = []
    for entry in features.values():
        board = boards[entry.get("board_key") or entry["sector"]]
        family = str(board.get("family") or "")
        family_verdict = family_verdicts.get(family) or {}
        score = W_BOARD_MAINLINE if board.get("decision_state") == "mainline" else W_BOARD_REFLOW
        evidence: list[str] = ["板块共振" if board.get("decision_state") == "mainline" else "板块回流"]
        if entry.get("concept"):
            evidence.append(f"跟涨{entry['concept']}")
        if entry["streak"] >= 2:
            score += min(entry["streak"], 3) * W_STREAK
            evidence.append(f"{entry['streak']}连板")
        if entry["seat_count"] > 0:
            score += min(entry["seat_count"], 5) * W_SEAT + min(entry["hot_net_yi"], 10) * W_HOT_NET
            evidence.append(f"游资{entry['seat_count']}席" + (f"净买{entry['hot_net_yi']:+.1f}亿" if entry["hot_net_yi"] else ""))
        if entry["symbol"] in news_catalyst_symbols:
            score += W_NEWS_CATALYST
            evidence.append("快讯催化")
        if entry.get("family_assoc"):
            evidence.append("家族关联·非板块成分")
        if _f(family_verdict.get("five_day_net_yi")) > 0:
            score += W_FAMILY_FLOW
            evidence.append("家族5日资金")
        if _f(board.get("recent_etf_flow_yi")) > 0:
            score += W_ETF_FLOW
            evidence.append("ETF同向")
        candidates.append({
            **entry,
            "family": family,
            "score": round(score, 1),
            # 「一字开盘弃(买不进)」曾逐票硬写进 note——评估机会按 T+1 实际一字
            # 逐票追加「一字未买(不计战绩)」，同义双写，9/10 审查后只留评估机侧
            "note": (f"{family}·{'·'.join(evidence)}" if family else "·".join(evidence)),
        })

    ranked = sorted(candidates, key=lambda c: -c["score"])
    # F6（2026-09-08 外部审查）：资格排除前置到排名/家族计数/名额截断之前——
    # 原顺序先按名额选满、写库时才跳过排除票，被排除票白占家族与全局名额且
    # 无递补。写库侧 is_stock_excluded 保留为防线。
    ranked = [
        c for c in ranked
        if not is_stock_excluded(str(c.get("symbol") or ""), str(c.get("name") or ""))
    ]
    picked: list[dict] = []
    overheated: list[dict] = []
    per_family: dict[str, int] = {}
    for candidate in ranked:
        if int(candidate.get("streak") or 0) > max_streak:
            if len(overheated) < max_picks:
                overheated.append(candidate)
            continue
        family = candidate["family"]
        if len(picked) >= max_picks or per_family.get(family, 0) >= MAX_PICKS_PER_FAMILY:
            continue
        per_family[family] = per_family.get(family, 0) + 1
        picked.append(candidate)
    return picked, overheated



def _news_catalyst_symbols(
    symbols: list[str], days: int = 3, signal_day_iso: str = "",
) -> set[str]:
    """近 N 日被快讯直接点名的标的（事件驱动催化）。失败时返回空集，不阻塞选股。

    F9（2026-09-08 外部审查）：补扫历史信号时传 signal_day_iso——催化窗口
    截止在信号日终，不用补扫时点的当前新闻冒充信号日已知信息（未来函数）。
    """
    end_ms = None
    if signal_day_iso:
        try:
            from datetime import datetime, timedelta
            from zoneinfo import ZoneInfo

            day_end = datetime.strptime(signal_day_iso, "%Y-%m-%d").replace(
                hour=23, minute=59, second=59, tzinfo=ZoneInfo("Asia/Shanghai"),
            )
            end_ms = int(day_end.timestamp() * 1000)
        except ValueError:
            end_ms = None
    try:
        import news_api

        catalysts: set[str] = set()
        for symbol in symbols:
            try:
                # 2026-12-20 Step 1 拍板：只认明确正向催化，利空/澄清/一般提及一律不加 15 分
                result = news_api.stock_news(
                    symbol, days=days, limit=12, end_ms=end_ms, positive_only=True,
                )
                items = result.get("items") or []
                if result.get("total") and (
                    not items or any(news_api.is_positive_catalyst_item(it) for it in items)
                ):
                    catalysts.add(symbol)
            except Exception:
                continue
        return catalysts
    except Exception:
        return set()


OFFENSE_SCREENER_DESC = (
    "共振确认家族(资金+价格+广度全确认)前排个股：涨停龙头∪游资合力，"
    "快讯催化/家族资金/ETF同向加分；大盘防守日不出票+情绪门控(8/28：涨停<40家"
    "且无4板标杆=冰点/退潮拦截——8/14-8/18退潮批13只8%胜率均-8.6%实录教训)；"
    "≥3连板不入选(过热观察池已归档：8只全亏均-15.7%证伪高位接力)；"
    "T+1一字板开盘=放弃（基本买不进，炸板买得进时恰是走弱时——实录7只："
    "赚的2只全天封死买不进、亏的5只全是炸板接刀）；T+1/T+2超额自动验收(2026-09-06起T+3改T+2)；"
    "与#17板块内最强在主线日高度收敛(9/1交集3只,9/2审查F5)——两器战绩高度相关；"
    "板块归属以真实成分对账(9/2修正:曾按家族相等挂任意同族板块,芒果超媒误标"
    "乡村振兴/星网锐捷误标消费白酒实锤；非成分票标「家族关联·非板块成分」并按"
    "家族归因,改挂证据排除政策伞概念)；"
    "8/28及更早批为情绪门控上线前样本(9/2审查F2已标「旧规·」，不计现行口径战绩)；"
    "高潮档观察标记(9/27门控审查):涨停宽≥100高潮日本器5日均-5.77——情绪门对追涨类"
    "是负判别(越强越差:偏弱+0.89/温和-2.06/高潮-5.77),n=1日不足动门,攒样本中"
)
# 过热观察池 2026-08-28 验收归档：假设已证伪（8票0胜均-15.7%），停写停注册，
# 历史票保留作证据（DB archived=1）。
OFFENSE_OVERHEAT_ARCHIVED = True


def _ensure_offense_screener() -> int:
    return ensure_screener(
        OFFENSE_SCREENER_NAME, OFFENSE_SCREENER_DESC,
        hold_days=OFFENSE_HOLD_DAYS, benchmark=OFFENSE_BENCHMARK, sort_order=7,
    )


_offense_overheat_sid: int | None = None


def select_offense_boards(items: list[dict]) -> tuple[list[dict], bool]:
    """纯函数：选出参战板块。主升期=共振确认家族；否则降主线酝酿档（可测）。

    酝酿档口径：家族非撤退/兑现，板块自身 5 日资金持续流入、非避险阵营
    （避险强势是 risk-off 信号，永不参战）。返回 (板块列表, 是否酝酿档)。
    伞/属性板块不参战（2026-09-03）：判词跟踪着 央企国企改革/乡村振兴 这类
    政策伞板块，其"持续流入"是跨行业大杂烩噪声，参战会把票错挂伞线。
    """
    import concept_overlay

    items = items or []
    items = [
        item for item in items
        if not concept_overlay.is_umbrella_concept(str(item.get("sector") or ""))
    ]
    mainline_items = [
        item for item in items
        if str(item.get("family_state") or "") == "mainline"
    ]
    if mainline_items:
        return mainline_items, False
    brewing = [
        item for item in items
        if str(item.get("family_state") or "") not in ("retreat", "distribution")
        and str(item.get("direct_state") or "") == "sustained_inflow"
        and not item.get("haven_board")
    ]
    return brewing, bool(brewing)


def cap_brewing_picks(picked: list[dict], max_picks: int = BREWING_MAX_PICKS) -> list[dict]:
    """纯函数：酝酿档截断——每家族 1 只、全池 ≤max_picks，note 打标（可测）。

    picked 已按分数降序；前缀「主线酝酿·」让跟踪页一眼区分正式主线批。
    """
    capped: list[dict] = []
    seen_families: set[str] = set()
    for candidate in picked:
        family = str(candidate.get("family") or "")
        if family in seen_families:
            continue
        seen_families.add(family)
        capped.append({
            **candidate,
            "note": f"主线酝酿·{candidate.get('note') or ''}".rstrip("·"),
        })
        if len(capped) >= max_picks:
            break
    return capped


def sync_mainline_offense_today(trade_date_compact: str | None = None) -> dict:
    """共振家族前排扫描 -> 正式池(≤2连板) + 过热观察池(≥3连板) -> 触发前向评估。"""
    import battle_plan
    import decision_engine
    import market_verdict
    import screener_api
    import tushare_client as tc

    td = trade_date_compact or tc.resolve_trade_date(None, force=True)
    td_iso = f"{td[:4]}-{td[4:6]}-{td[6:8]}"

    verdict = market_verdict.get_market_verdict(td_iso)
    # 判词日期守卫（2026-09-10 钳日事故）：get_market_verdict 内部 resolve 非
    # force，备源先行窗内返回上一日判词——昨日姿态闸今日票，日期不符抛错重试
    require_verdict_date(td_iso, verdict)
    posture_class = str(verdict.get("posture_class") or "")
    market_tier = battle_plan._TIER_BY_POSTURE.get(posture_class, 0)
    # 影子轨（2026-09-16 拍板A）：防守日不再直接拦截——继续扫描、票面标「影子·」，
    # 结算照常、主口径统计剔除（note 前缀分轨，同「旧规·」先例）。追涨前排本身
    # 防御段无胜率根基（9/16 审计 #12 退潮段 0%/-12），影子只攒证据不改建议
    shadow = market_tier < 1

    # 情绪门控（8/28 整改）：涨停<40家且无4板标杆=冰点/退潮，追涨前排负期望
    gate = sentiment_gate_retryable(td_iso)
    if not gate.get("ok"):
        sid = _ensure_offense_screener()
        logger.info("offense_screener_blocked date=%s gate=%s", td_iso, gate)
        return {
            "date": td_iso, "screener_id": sid, "added": 0, "total": 0,
            "skipped_reason": f"情绪门控拦截：{gate.get('reason')}",
            "funnel": {"market_tier": market_tier,
                       "pool_size": gate.get("pool_size"),
                       "top_streak": gate.get("top_streak")},
            "sample": [],
        }

    workbench = decision_engine.get_decision_workbench(td_iso)
    mainline_items, brewing_mode = select_offense_boards(workbench.get("items") or [])
    mainline_sectors = [str(item.get("sector")) for item in mainline_items]
    leaders = decision_engine._sector_leaders(td_iso, mainline_sectors) if mainline_sectors else {}
    # 合力腿缺数分轨（2026-09-10 审查）：龙虎榜晚间才发布，判词链提前开跑时
    # 日期不符/当日未捕获曾被静默置空——单腿半份扫描被记账完成，合力票在自动
    # 链里天天空集。改为抛错走链式重试，双腿齐全才出票（链整晚每 5 分钟重试）
    try:
        import hot_money

        overview = hot_money.get_hot_money_overview(td_iso)
    except Exception:
        logger.exception("offense_screener_hot_money_failed date=%s", td_iso)
        raise ScanDataUnavailable(
            f"龙虎榜总览不可用（{td_iso}）——合力腿缺数据，本轮不落库不记账，下轮自动重试"
        )
    if overview.get("trade_date") != td_iso or not overview.get("today_captured"):
        raise ScanDataUnavailable(
            f"龙虎榜当日数据未发布（{td_iso}，overview={overview.get('trade_date')} "
            f"captured={overview.get('today_captured')}）——合力腿缺席=半份扫描，"
            "不记账，发布后自动重试"
        )
    synergy = overview.get("synergy_stocks") or []

    all_symbols = sorted({
        str(leader.get("ts_code") or "").split(".")[0]
        for leaders in leaders.values() for leader in leaders
    } | {
        str(stock.get("ts_code") or "").split(".")[0] for stock in synergy
    })
    catalysts = (
        _news_catalyst_symbols(
            [s for s in all_symbols if s], signal_day_iso=td_iso,
        ) if all_symbols else set()
    )
    family_verdicts = decision_engine.get_family_verdict_map(td_iso)

    # 概念叠加：合力票里壳行业票（食品壳跟算力）改挂实际跟随的家族后才算「前排」
    effective_families: dict[str, tuple[str, str | None]] = {}
    if synergy:
        try:
            import concept_overlay

            family_pcts = {
                family: verdict.get("pct_chg")
                for family, verdict in family_verdicts.items()
            }
            if family_pcts:
                concept_overlay.prefetch_concepts(
                    [str(s.get("ts_code") or "").split(".")[0] for s in synergy],
                    td_iso,
                )
                family_members = {
                    family: verdict.get("members") or []
                    for family, verdict in family_verdicts.items()
                }
                for stock in synergy:
                    symbol = str(stock.get("ts_code") or "").split(".")[0]
                    effective_families[symbol] = concept_overlay.effective_family(
                        symbol, str(stock.get("industry") or ""),
                        stock.get("pct_chg"), family_pcts, td_iso,
                        family_members=family_members,
                    )
        except Exception:
            logger.exception("offense_screener_concept_overlay_failed")

    # 过热池已归档：overheated 弃写（纯函数契约保留返回值，供单测）
    # 成分表（2026-09-02 修正）：板块归属以真实成分对账——成分里查得到的用
    # 真实板块，查不到的标「家族关联」并显示家族名，不再挂同家族任意板块
    board_membership: dict[str, str] = {}
    try:
        board_dicts = [
            {"sector": str(item.get("sector") or ""),
             "board_code": str(item.get("board_code") or ""),
             "state": str(item.get("decision_state") or "reflow")}
            for item in mainline_items
            if str(item.get("decision_state") or "") not in ("retreat", "distribution")
        ]
        if board_dicts:
            board_membership = {
                sym: info["sector"]
                for sym, info in universe_symbols(board_dicts, td_iso).items()
            }
    except Exception:
        logger.exception("offense_board_membership_failed——退化为纯家族匹配")
        board_membership = {}
    picked, overheated = compose_offense_candidates(
        mainline_items, leaders, synergy, family_verdicts, catalysts,
        effective_families=effective_families,
        board_membership=board_membership or None,
    )
    if brewing_mode:
        picked = cap_brewing_picks(picked)

    sid = _ensure_offense_screener()
    if is_screener_retired(sid):
        # 归档自守（2026-10-30 审查 C3）：本器写票不走 replace_today_picks，
        # 直写器必须自守，archived=1 不再 DELETE/INSERT
        from screener_base import record_gate_block

        logger.info("offense_screener_retired date=%s sid=%s", td_iso, sid)
        record_gate_block(sid, td_iso, "已停用归档（直写器自守，2026-10-30 审查C3）")
        return {"date": td_iso, "screener_id": sid, "added": 0, "total": 0,
                "shadow": shadow, "brewing": brewing_mode,
                "skipped_reason": "已停用归档（archived=1）", "funnel": {}, "sample": []}
    added = 0
    with closing(get_conn()) as conn:
        def _write_pool(pool_sid: int, candidates: list[dict], risk: str) -> int:
            ensure_writable_pick_date(td_iso)
            conn.execute(
                "DELETE FROM screener_picks WHERE screener_id=? AND pick_date=?",
                (pool_sid, td_iso),
            )
            n = 0
            for candidate in candidates:
                symbol = candidate["symbol"]
                name = candidate["name"] or tc.get_stock_name(symbol)
                if is_stock_excluded(symbol, name or ""):
                    continue
                # 入场价与信号日对齐（2026-09-09：get_quote 降级窗内被指数发布闸
                # 钳到昨日，5 行混合日期样本）——主源日期不符时备源取当日收盘
                entry_close, entry_trade_date = resolve_pick_entry(
                    candidate["ts_code"] or symbol, td_iso,
                )
                conn.execute(
                    PICK_UPSERT_SQL,
                    (pool_sid, td_iso, symbol, name, entry_close,
                     entry_trade_date,
                     shadow_note_for_screener(
                         12, td_iso,
                         f"{SHADOW_PREFIX}{candidate['note']}" if shadow else candidate["note"],
                     ),
                     candidate["sector"], risk),
                )
                n += 1
            return n

        added = _write_pool(sid, picked, "mainline_offense")
        # 批次快照（2026-09-10 审查补）：本器写票不走 replace_today_picks，
        # scan_batches 一直缺行——rebuilt 徽章与策略版本留档对 #12 不生效
        _record_scan_batch(sid, td_iso, conn)
        conn.commit()

        evaluate_in_progress(
            sid, OFFENSE_HOLD_DAYS, td_iso, OFFENSE_BENCHMARK, conn, "offense_screener",
        )

    logger.info(
        "offense_screener_synced date=%s added=%s brewing=%s shadow=%s overheated_archived=True",
        td_iso, added, brewing_mode, shadow,
    )
    return {
        "date": td_iso,
        "screener_id": sid,
        "added": added,
        "total": added,
        "shadow": shadow,
        "brewing": brewing_mode,
        "overheated_added": 0,
        "overheated_screener_id": None,
        "funnel": {
            "market_tier": market_tier,
            "mainline_boards": len(mainline_sectors),
            "candidates": len(all_symbols),
        },
        "sample": [
            {"symbol": c["symbol"], "name": c["name"], "sector": c["sector"],
             "note": c["note"], "score": c["score"]}
            for c in picked[:8]
        ],
    }
