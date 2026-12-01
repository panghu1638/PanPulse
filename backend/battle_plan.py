"""今日作战单：大盘姿态 × 主线判词 × 游资合力的读取层合成。

设计约束（与判词可证伪体系一致）：
- 大盘判词(market_verdict)与主线决策(decision_engine)各自独立计算、各自入账本，
  本模块只在读取时 join，不回写任何引擎状态——两边的战绩口径保持终身干净。
- 执行档位 = min(板块自身建议档, 大盘姿态档)；被压档的标注盖帽来源。
- 大盘防守日里自身档≥试错且当日逆市上涨的板块标记"逆势抗跌"，
  并记 radar_signals(signal_type='contrarian_mainline') 攒可证伪战绩
  （评估复用 decision_engine 的本地板块涨跌序列，见 evaluate_verdict_signals）。
- 合力票∩主线用与 decision_engine._hot_money_tags 相同的名称包含式匹配。
"""

from __future__ import annotations

import json
import logging
import time
from contextlib import closing
from threading import Lock

logger = logging.getLogger(__name__)

_MIN_SAMPLES_FOR_WINRATE = 20

# 板块判词状态 → 自身建议档：0=观望/回避 1=试错 2=可攻
_TIER_BY_STATE = {
    "mainline": 2,
    "reflow": 1, "repair": 1,
    "absorption": 0, "watch": 0, "distribution": 0, "retreat": 0,
}
_TIER_BY_POSTURE = {"defend": 0, "trial": 1, "attack": 2}
TIER_LABELS = {0: "观望", 1: "试错", 2: "可攻"}

# 同花顺可直接搜索的稳定行业指数。只保留名称口径能一一对应的映射；
# 动态概念及一个东财板块对应多个同花顺指数的情况不做猜测映射。
_THS_SEARCH_CODES = {
    "半导体": "881121",
    "通信": "881129",
    "计算机": "881130",
    "消费电子": "881124",
    "电力": "881145",
    "煤炭": "881105",
    "黄金": "881169",
    "银行": "881155",
    "白酒": "881273",
    "证券": "881157",
    "保险": "881156",
    "多元金融": "881283",
    "钢铁": "881112",
    "有色": "881168",
    "化工": "881109",
    "机械": "881268",
    "化学制药": "881140",
    "中药": "881141",
    "医疗器械": "881144",
    "电池": "881281",
    "光伏": "881279",
    "风电": "881280",
    "航空装备": "884181",
    "军工电子": "881276",
    "乘用车": "884099",
    "汽车零部件": "881126",
    "养殖": "881102",
    "房地产": "881153",
}

_plan_cache: dict[str, tuple[float, dict]] = {}
_plan_cache_lock = Lock()
_PLAN_CACHE_TTL_SECONDS = 120


def _classify_items(workbench_items: list[dict], market_tier: int) -> list[dict]:
    items = []
    for entry in workbench_items:
        state = str(entry.get("decision_state") or "watch")
        haven = bool(entry.get("haven_board"))
        quota_demoted = bool(entry.get("family_quota_demoted"))
        sector_tier = _TIER_BY_STATE.get(state, 0)
        if haven:
            # 避险阵营（黄金/银行/白酒/金价下游饰品等）走强=risk-off 证据，
            # 不是进攻机会：永不给试错/可攻档，单独进「避险观察」区
            sector_tier = 0
        if quota_demoted:
            # 家族名额降级（L2：确认主线每日最多2个家族）：超额家族成员不给进攻档
            sector_tier = min(sector_tier, 0)
        exec_tier = min(sector_tier, market_tier)
        capped = exec_tier < sector_tier or quota_demoted
        pct = entry.get("current_sector_pct")
        contrarian = bool(
            market_tier == 0 and sector_tier >= 1 and pct is not None and pct > 0
            and not haven
        )
        lifecycle = entry.get("lifecycle") or {}
        items.append({
            "sector": str(entry.get("sector") or ""),
            "board_code": str(entry.get("board_code") or ""),
            "board_kind": str(entry.get("board_kind") or ""),
            "is_dynamic": bool(entry.get("is_dynamic")),
            "search_code": _THS_SEARCH_CODES.get(str(entry.get("sector") or "")),
            "decision_state": state,
            "decision_label": str(entry.get("decision_label") or ""),
            "family": str(entry.get("family") or ""),
            "direct_score": entry.get("direct_score"),
            "haven": haven,
            "quota_demoted": quota_demoted,
            "sector_tier": sector_tier,
            "exec_tier": exec_tier,
            "exec_tier_label": TIER_LABELS[exec_tier],
            "capped": capped,
            "cap_note": (
                "家族名额降级 · 当日确认主线满2个，本族降回流观察"
                if quota_demoted else
                f"板块自身{TIER_LABELS[sector_tier]} · 受大盘{'防守' if market_tier == 0 else '试错'}盖帽"
                if capped else None
            ),
            "contrarian": contrarian,
            "sector_pct": pct,
            "lifecycle_label": lifecycle.get("label"),
            "retreat_warning": bool(entry.get("retreat_warning")),
        })
    return items


def _execution_items(items: list[dict]) -> list[dict]:
    """Only fixed boards with a stable board identity are executable."""
    return [
        item for item in items
        if item.get("board_code") and not item.get("is_dynamic")
    ]


def _record_contrarian_signals(trade_date: str, items: list[dict], posture: str) -> int:
    """逆势主线入账本（镜像当前判词：先删当日旧信号再记）。

    2026-08-31 口径修复：此前只 upsert 不删除——盘中作战单按当时判词记了
    "defend"信号，收盘后姿态改判 trial 时旧信号残留（8/20 实录：37 条信号
    evidence=defend 而最终 posture_class=trial，#15 据此出了 19 只票）。
    先删后记让信号始终镜像最新判词；评估由 decision_engine 的本地序列循环完成。
    """
    from db import get_conn as db_get_conn

    contrarians = [item for item in items if item["contrarian"] and item["sector"]]
    # 伞/属性板块不产生逆势主线信号（2026-09-14 拍板第12层：CONTRA 是雷达伞信号
    # 第四写入方，9/9 乡村振兴、9/14 新材料 两度实锤——与 radar_ledger×2、
    # VERDICTFAM 的过滤口径对齐）
    import concept_overlay as _co

    contrarians = [
        item for item in contrarians
        if not _co.is_umbrella_concept(str(item["sector"]))
    ]
    with closing(db_get_conn()) as conn:
        conn.execute(
            "DELETE FROM radar_signals WHERE signal_type='contrarian_mainline' AND signal_date=?",
            (trade_date,),
        )
        recorded = 0
        for item in contrarians:
            key = item["board_code"] or item["sector"]
            conn.execute(
                """INSERT INTO radar_signals
                   (ts_code, signal_type, instrument_type, board_code, name, sector, role,
                    signal_date, stage, evidence, invalidation, snapshot_at, tradable)
                   VALUES (?, 'contrarian_mainline', 'sector', ?, ?, ?, ?, ?, 'contrarian', ?, ?, ?, 0)
                   ON CONFLICT(ts_code, signal_date) DO UPDATE SET
                     signal_type='contrarian_mainline', instrument_type='sector',
                     board_code=excluded.board_code, sector=excluded.sector,
                     stage='contrarian', evidence=excluded.evidence, tradable=0,
                     updated_at=datetime('now','localtime')""",
                (
                    f"CONTRA:{key}", item["board_code"], item["sector"], item["sector"],
                    "逆势主线", trade_date,
                    json.dumps({
                        "decision_state": item["decision_state"],
                        "sector_pct": item["sector_pct"],
                        "market_posture": posture,
                    }, ensure_ascii=False),
                    "大盘转主升相位后按三道门（相位/规模/名额）重判", trade_date,
                ),
            )
            recorded += 1
        conn.commit()
    return recorded


def backfill_contrarian_signals() -> int:
    """用已回填的姿态历史 × 判词历史重建逆势主线信号（幂等）。"""
    from db import get_conn as db_get_conn

    conn = db_get_conn()
    try:
        defend_dates = {
            str(row["trade_date"]) for row in conn.execute(
                "SELECT trade_date FROM market_pulse_history WHERE posture_class='defend'",
            ).fetchall()
        }
        if not defend_dates:
            return 0
        rows = conn.execute(
            """SELECT trade_date, sector, board_code, decision_state, sector_pct
               FROM sector_decision_history
               WHERE decision_state IN ('mainline', 'reflow', 'repair')
                 AND sector_pct > 0""",
        ).fetchall()
    finally:
        conn.close()
    total = 0
    by_date: dict[str, list[dict]] = {}
    for row in rows:
        td = str(row["trade_date"])
        if td not in defend_dates:
            continue
        by_date.setdefault(td, []).append({
            "contrarian": True,
            "sector": str(row["sector"]),
            "board_code": str(row["board_code"] or ""),
            "decision_state": str(row["decision_state"]),
            "sector_pct": row["sector_pct"],
        })
    for td, items in by_date.items():
        total += _record_contrarian_signals(td, items, "defend")
    return total


def get_contrarian_stats() -> dict | None:
    """逆势主线战绩：沪深300超额口径，与判词战绩同一评估管道。"""
    from db import get_conn

    with closing(get_conn()) as conn:
        rows = conn.execute(
            """SELECT next_day_excess_pct FROM radar_signals
               WHERE signal_type='contrarian_mainline' AND next_day_excess_pct IS NOT NULL""",
        ).fetchall()
    values = [float(row["next_day_excess_pct"]) for row in rows]
    if not values:
        return None
    sample = len(values)
    win_rate = (
        round(sum(1 for value in values if value > 0) / sample * 100, 1)
        if sample >= _MIN_SAMPLES_FOR_WINRATE else None
    )
    return {
        "sample_count": sample,
        "avg_t1_excess_pct": round(sum(values) / sample, 2),
        "t1_win_rate_pct": win_rate,
        "note": None if win_rate is not None else f"样本{sample}次，不足{_MIN_SAMPLES_FOR_WINRATE}次不给胜率",
    }


def get_battle_plan(date_iso: str | None = None) -> dict:
    """作战单：能不能打 / 打哪里 / 打什么 / 禁止动作，全部来自既有引擎的交集。"""
    import decision_engine
    import market_verdict
    import tushare_client as tc

    compact = tc.resolve_trade_date(date_iso)
    trade_date = f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"
    with _plan_cache_lock:
        cached = _plan_cache.get(trade_date)
    if cached and time.monotonic() - cached[0] < _PLAN_CACHE_TTL_SECONDS:
        return cached[1]

    verdict = market_verdict.get_market_verdict(date_iso)
    workbench = decision_engine.get_decision_workbench(date_iso)
    market_tier = _TIER_BY_POSTURE.get(str(verdict.get("posture_class")), 0)
    items = _classify_items(workbench.get("items") or [], market_tier)
    execution_items = _execution_items(items)
    if workbench.get("trade_date") == verdict.get("trade_date"):
        try:
            # 写闸（2026-09-18 二轮审查 P1-1）：CONTRA 信号先删后插，与判词
            # 档案同一闸——历史日浏览/盘前预热不得改写已落库的逆势信号账
            if decision_engine.may_write_decision_archive(trade_date):
                _record_contrarian_signals(trade_date, items, str(verdict.get("posture_class")))
        except Exception:
            logger.exception("contrarian_signal_record_failed")

    # 进攻推荐：执行档≥试错，按 档位→强度分 排序，家族去重（同主题=1个仓位
    # 决策，资源周期强日不能黄金/有色/石油占满坑位）；避险票档位已为0天然出局
    seen_families: set[str] = set()
    targets = []
    for item in sorted(
        (item for item in execution_items if item["exec_tier"] >= 1),
        key=lambda item: (-item["exec_tier"], -(item.get("direct_score") or 0)),
    ):
        family = item.get("family") or item["sector"]
        if family in seen_families:
            continue
        seen_families.add(family)
        targets.append(item)
        if len(targets) >= 6:
            break
    # 避险观察：黄金/银行/白酒/金价下游等避险阵营强势票——risk-off 证据，
    # 只观察不进攻（涨得再凶也不给"试错"，那是把避险当机会）。
    # 与 targets 同一套家族去重：饰品已归集资源周期，同族避险只露最强一板
    # （黄金），同族其余成员并入悬浮说明——否则黄金/饰品同框，
    # "同主题家族只推一板"的规矩在这里失守
    seen_haven_families: dict[str, list[str]] = {}
    haven_pool = sorted(
        (item for item in items if item.get("haven") and (item.get("sector_pct") or 0) > 0),
        key=lambda item: (-(item.get("direct_score") or 0), -(item.get("sector_pct") or 0)),
    )
    haven_watch = []
    for item in haven_pool:
        family = item.get("family") or item["sector"]
        if family in seen_haven_families:
            seen_haven_families[family].append(
                f"{item['sector']}+{(item.get('sector_pct') or 0):.1f}%"
            )
            continue
        seen_haven_families[family] = []
        haven_watch.append(item)
        if len(haven_watch) >= 4:
            break
    haven_watch = [
        {
            **item,
            "exec_tier_label": "避险观察",
            "cap_note": (
                "避险阵营走强=risk-off证据，非进攻机会；主线称号永不适用"
                + (
                    f"；同族避险另有：{'、'.join(seen_haven_families[item.get('family') or item['sector']])}"
                    if seen_haven_families.get(item.get("family") or item["sector"])
                    else ""
                )
            ),
        }
        for item in haven_watch
    ]
    contrarian = sorted(
        (item for item in execution_items if item["contrarian"]),
        key=lambda item: -(item["sector_pct"] or 0),
    )[:4]
    capped_count = sum(1 for item in execution_items if item["capped"])

    pick_sources = {item["sector"]: False for item in targets}
    for item in contrarian:
        pick_sources.setdefault(item["sector"], True)
    picks = []
    try:
        import concept_overlay
        import decision_engine
        import hot_money
        from sector_family import family_of

        overview = hot_money.get_hot_money_overview(trade_date)
        if overview.get("trade_date") == trade_date:
            verdict_map = decision_engine.get_family_verdict_map(trade_date)
            family_pcts = {
                family: verdict.get("pct_chg") for family, verdict in verdict_map.items()
            }
            family_members = {
                family: verdict.get("members") or []
                for family, verdict in verdict_map.items()
            }
            sector_families = {
                sector: family_of(sector) for sector in pick_sources
            }
            synergy = overview.get("synergy_stocks") or []
            if family_pcts and synergy:
                concept_overlay.prefetch_concepts(
                    [str(s.get("ts_code") or "").split(".")[0] for s in synergy],
                    trade_date,
                )
            for stock in synergy:
                # 概念叠加：壳行业票（如食品壳跟算力）改挂实际跟随的家族
                family, concept = concept_overlay.effective_family(
                    str(stock.get("ts_code") or "").split(".")[0],
                    str(stock.get("industry") or ""),
                    stock.get("pct_chg"),
                    family_pcts,
                    trade_date,
                    family_members=family_members,
                ) if family_pcts else (family_of(str(stock.get("industry") or "")), None)
                matched = next(
                    (
                        (sector, is_contra) for sector, is_contra in pick_sources.items()
                        if sector_families.get(sector) == family
                    ), None,
                )
                if matched:
                    picks.append({
                        "ts_code": str(stock.get("ts_code") or ""),
                        "stock_name": str(stock.get("stock_name") or ""),
                        "industry": str(stock.get("industry") or ""),
                        "seat_count": int(stock.get("seat_count") or 0),
                        "total_net_yi": stock.get("total_net_yi"),
                        "pct_chg": stock.get("pct_chg"),
                        "sector": matched[0],
                        "contrarian": matched[1],
                        "concept": concept,
                    })
    except Exception:
        logger.exception("battle_plan_hot_money_failed")
    picks.sort(key=lambda item: (-item["seat_count"], -(item["total_net_yi"] or 0)))

    unlocks = verdict.get("unlock_conditions") or []
    result = {
        "trade_date": trade_date,
        "market": {
            "posture": verdict.get("posture"),
            "posture_class": verdict.get("posture_class"),
            "posture_class_label": verdict.get("posture_class_label"),
            "phase_label": verdict.get("phase_label"),
            "title": verdict.get("title"),
            "regime_phase": (verdict.get("regime") or {}).get("phase"),
            "unlock_achieved": sum(1 for cond in unlocks if cond.get("achieved") is True),
            "unlock_total": len(unlocks),
            "pending_note": verdict.get("pending_note"),
            "combined_note": verdict.get("combined_note"),
            "is_preview": bool(verdict.get("is_preview")),
        },
        "market_tier": market_tier,
        "market_tier_label": TIER_LABELS[market_tier],
        "items": items,
        "targets": targets,
        "haven_watch": haven_watch,
        "mainline_count": sum(1 for item in items if item["decision_state"] == "mainline"),
        "contrarian": contrarian,
        "capped_count": capped_count,
        "picks": picks,
        "avoid": verdict.get("avoid"),
        "contrarian_stats": get_contrarian_stats(),
        "note": (
            "执行档位=min(板块自身档, 大盘姿态档)。读取层规则：避险阵营"
            "（黄金/银行/白酒/红利/金价下游）只观察不进攻；确认主线每日至多2个家族，"
            "超额家族降回流观察；同主题家族只推一板。逆势主线单独入账本攒样本。"
        ),
    }
    with _plan_cache_lock:
        _plan_cache[trade_date] = (time.monotonic(), result)
        while len(_plan_cache) > 8:
            _plan_cache.pop(next(iter(_plan_cache)))
    return result
