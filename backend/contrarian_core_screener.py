"""抗跌·逆势核心选股器：大盘防守日逆市上涨板块的逆市涨停核心票。

口径（2026-08-21 上线，大盘判词防守日动作「抗跌·逆势核心」的落地）：
- 范围：当日 radar_signals(signal_type='contrarian_mainline') 板块——大盘防守日里
  自身档≥试错且当日逆市上涨的板块（battle_plan 记账，含 sector_pct 逆市涨幅）；
- 核心：板块成分票 ∩ 当日收盘涨停（逆市封板=最硬核心；炸板未回封不算）；
- 剔 ST/退、科创板、北交所；
- 同票挂多板块去重（保留逆市涨幅最大的板块归属），单板块上限 2 只，全日上限 20；
- 逻辑：企稳/反弹日这些核心弹性最大（8/6 批 34 只胜率 74% 均 +3.5%）、
  大盘续跌则补跌（8/19 批 5 只打平）——大盘方向判段靠人；
  三窗口概念回测 63 只胜率 59% 均 +2.5%（2026-08-06/13/19）。
- 铁律：T+1 一字板开盘=放弃（逆市封板票次日一字常见，基本买不进；
  炸板买得进时恰是走弱时）。
评估：T+1 开盘买入持有 3 日，沪深300 超额口径，由选股跟踪评估机自动结算。
"""
from __future__ import annotations

import json
import logging
from contextlib import closing

import tushare_client as tc
from db import get_conn
from screener_base import (
    compact_to_iso,
    count_picks,
    ensure_screener,
    evaluate_in_progress,
    is_close_limit,
    is_stock_excluded,
    replace_today_picks,
    sentiment_gate_retryable,
)

logger = logging.getLogger(__name__)

SCREENER_NAME = "抗跌·逆势核心"
# 持有期2天：2026-09-06 全部选股器 T+3→T+2（用户拍板：短线时效）；
# 已结算历史按 T+3 口径保留（证据链），不回改。
HOLD_DAYS = 2
TARGET_PCT = 10.0
BENCHMARK = "000300.SH"
MAX_DAILY_PICKS = 20
MAX_PER_BOARD = 2


# ---------------- 纯规则（单测入口） ----------------

def select_contrarian_cores(
    boards: list[dict],
    constituents_by_board: dict[str, list[str]],
    limit_set: set[str],
    max_per_board: int = MAX_PER_BOARD,
    max_picks: int = MAX_DAILY_PICKS,
) -> list[dict]:
    """boards=[{sector, state, sector_pct}]；成分∈constituents_by_board[sector]；
    收盘涨停∈limit_set。同票去重保留逆市涨幅最大的板块，板块按逆市强度排。"""
    ranked_boards = sorted(
        boards, key=lambda b: (-float(b.get("sector_pct") or 0), b["sector"]),
    )
    best_board: dict[str, dict] = {}
    for b in ranked_boards:
        for sym in constituents_by_board.get(b["sector"], []):
            if sym not in limit_set:
                continue
            cur = best_board.get(sym)
            if cur is None:
                best_board[sym] = {**b, "symbol": sym}
    per_board: dict[str, int] = {}
    picked: list[dict] = []
    for sym, info in sorted(
        best_board.items(),
        key=lambda kv: (-float(kv[1].get("sector_pct") or 0), kv[0]),
    ):
        sector = info["sector"]
        if per_board.get(sector, 0) >= max_per_board:
            continue
        per_board[sector] = per_board.get(sector, 0) + 1
        picked.append(info)
        if len(picked) >= max_picks:
            break
    return picked


# ---------------- 扫描 ----------------

def scan_contrarian_cores(td_iso: str) -> dict:
    """防守日逆市板块 × 逆市涨停核心。td_iso=信号日（ISO）。"""
    with closing(get_conn()) as conn:
        rows = conn.execute(
            """SELECT sector, board_code, evidence FROM radar_signals
               WHERE signal_type='contrarian_mainline' AND signal_date=?""",
            (td_iso,),
        ).fetchall()
    boards, constituents_by_board, no_limit_boards = [], {}, []
    import concept_overlay

    td_compact = td_iso.replace("-", "")
    daily = tc.pro.daily(
        trade_date=td_compact, fields="ts_code,close,pre_close",
    )
    closes = {}
    limit_set: set[str] = set()
    for r in daily.itertuples():
        sym = str(r.ts_code).split(".")[0]
        closes[sym] = float(r.close)
        if is_close_limit(sym, float(r.close), float(r.pre_close)):
            limit_set.add(sym)

    stocks = tc._get_stock_list()
    names = {str(s.ts_code).split(".")[0]: (getattr(s, "name", "") or "")
             for s in stocks.itertuples()}

    for row in rows:
        ev = json.loads(row["evidence"] or "{}")
        board = {
            "sector": row["sector"], "board_code": row["board_code"],
            "state": ev.get("decision_state") or "",
            "sector_pct": float(ev.get("sector_pct") or 0),
        }
        try:
            codes = concept_overlay.get_board_constituents(row["board_code"], td_iso)
        except Exception:
            logger.warning("contrarian_constituents_failed board=%s", row["board_code"])
            no_limit_boards.append(row["sector"] + "(成分失败)")
            continue
        if any(c in limit_set for c in codes):
            boards.append(board)
            constituents_by_board[board["sector"]] = codes
        else:
            no_limit_boards.append(row["sector"])

    picked = select_contrarian_cores(boards, constituents_by_board, limit_set)
    results = []
    for p in picked:
        sym = p["symbol"]
        name = names.get(sym, "")
        if is_stock_excluded(sym, name):
            continue
        results.append({
            "code": sym, "name": name, "sector": p["sector"],
            "close": round(closes.get(sym, 0.0), 2),
            "state": p["state"], "sector_pct": p["sector_pct"],
        })
    return {
        "date": td_iso,
        "funnel": {
            "boards": len(rows), "with_limit_boards": len(boards),
            "no_limit_boards": no_limit_boards, "matched": len(results),
        },
        "results": results,
    }


# ---------------- 入库 ----------------

SCREENER_DESC = ("试验池(8/28降级)：大盘防守日逆市上涨板块(自身档≥试错)的逆市涨停核心票；"
                 "情绪门控=出票日涨停≥40家或最高板≥4（概念回测63只胜率59%：8/6批83家"
                 "涨停日34只74%胜均+3.5%，8/19冰点38家批5只打平——冰点日逆市票次日补跌，"
                 "门控拦掉冰点批）；一字开盘弃(买不进)；企稳日弹性最大、续跌则补跌，"
                 "方向判段仍靠人")


def _ensure_screener() -> int:
    return ensure_screener(
        SCREENER_NAME, SCREENER_DESC,
        hold_days=HOLD_DAYS, target_pct=TARGET_PCT, benchmark=BENCHMARK, sort_order=10,
    )


def sync_contrarian_core_today(trade_date_compact: str | None = None) -> dict:
    """主入口：情绪门控 → 扫描防守日逆市核心票入库+前向评估（非防守日/冰点日零出票）。

    2026-08-31 已停用归档（可买口径负期望 34%/-0.16%、回测宣称不可复现、
    姿态双版本污染样本）——本函数保留但尊重归档位，不再自动出票。
    """
    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT id, archived FROM screeners WHERE name=?", (SCREENER_NAME,)
        ).fetchone()
    if row and int(row["archived"] or 0):
        return {
            "date": compact_to_iso(trade_date_compact or tc.resolve_trade_date(None, force=True)),
            "screener_id": int(row["id"]), "added": 0, "total": 0,
            "skipped_reason": "已停用归档（2026-08-31：可买口径负期望，详见选股器描述）",
            "funnel": {}, "new_picks": [],
        }
    td = trade_date_compact or tc.resolve_trade_date(None, force=True)
    td_iso = compact_to_iso(td)

    gate = sentiment_gate_retryable(td_iso)
    if not gate.get("ok"):
        sid = _ensure_screener()
        logger.info("contrarian_core_blocked date=%s gate=%s", td_iso, gate)
        return {
            "date": td_iso, "screener_id": sid, "added": 0, "total": 0,
            "skipped_reason": f"情绪门控拦截：{gate.get('reason')}",
            "funnel": {}, "new_picks": [],
        }

    scan = scan_contrarian_cores(td_iso)
    picks = scan["results"][:MAX_DAILY_PICKS]
    sid = _ensure_screener()

    with closing(get_conn()) as conn:
        replace_today_picks(
            sid, td_iso, picks,
            lambda p: (
                p["code"], p["name"], p["close"], td_iso,
                (f"{p['sector']}·逆市+{p['sector_pct']:.1f}%·"
                 f"{p['state'] or '抗跌'}·逆市封板·一字开盘弃(买不进)"),
                p["sector"], "逆势核心",
            ),
            conn,
        )
        evaluate_in_progress(sid, HOLD_DAYS, td_iso, BENCHMARK, conn, "contrarian_core")
        total = count_picks(sid, conn)

    logger.info(
        "contrarian_core_synced date=%s added=%s total=%s funnel=%s",
        td_iso, len(picks), total, scan["funnel"],
    )
    return {
        "date": td_iso,
        "screener_id": sid,
        "added": len(picks),
        "total": total,
        "funnel": scan["funnel"],
        "new_picks": [
            {"symbol": p["code"], "name": p["name"], "sector": p["sector"],
             "sector_pct": p["sector_pct"], "entry_close": p["close"]}
            for p in picks[:10]
        ],
    }


if __name__ == "__main__":
    import json as _json
    import sys

    date = sys.argv[1] if len(sys.argv) > 1 else None
    result = sync_contrarian_core_today(date)
    print(_json.dumps(result, ensure_ascii=False, indent=2))
