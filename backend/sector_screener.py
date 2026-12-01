"""板块·右侧异动：涨停骤增 + 板块普涨 + 主力资金确认。

信号条件（55 日回测验证：**T+5** 超额 +2.16%，胜率 67%——回测口径为 T+5，
现统一持有 2 天（T+2 家族口径），口径差异知悉）：
- 板块当日涨停家数 >= 3
- 板块前 5 日日均涨停家数 < 1（骤增，排除持续活跃板块）
- 板块上涨占比 >= 70%（普涨而非个别拉升）
- 主力净流入 > 0（资金确认，2026-09-02 起为硬条件——此前只展示不过滤）

2026-09-02 审查修复：①前5日均的 SQL 把 LIMIT 放在聚合外层失效，实际算的
是全历史日均（已错拦 5 个板块-日，含 9/1 农产品加工）；②主力净流入落地为
硬条件；③sync 加"仅最新交易日"闸——thsdk 快照无日期参数，补历史会把
今天的数据写进历史快照污染 avg5 链。

数据源：thsdk 游客账号（同花顺行业板块实时快照，仅当日有效）。
"""
from __future__ import annotations

import logging
from contextlib import closing
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Any

from db import get_conn
from screener_base import PICK_UPSERT_SQL, count_picks, ensure_screener, evaluate_in_progress
from screener_base import _record_scan_batch
from screener_base import ensure_writable_pick_date
from screener_base import is_screener_retired, record_gate_block
from screener_base import is_stock_excluded as _is_stock_excluded
from screener_base import resolve_pick_entry


def _retired_via_local_conn(sid: int) -> bool:
    """本模块连接口径的归档判定（老 schema/无表容错，测试可替换 get_conn）。"""
    import sqlite3 as _sqlite3

    with closing(get_conn()) as conn:
        try:
            row = conn.execute(
                "SELECT archived FROM screeners WHERE id=?", (sid,)
            ).fetchone()
        except _sqlite3.OperationalError:
            return False
        return bool(row and int(row["archived"] or 0))


def _is_umbrella_sector(name: str) -> bool:
    """伞/属性板块判定的统一入口（含 国企改革/自贸区 子串根，2026-09-03）。"""
    import concept_overlay

    return concept_overlay.is_umbrella_concept(name)
logger = logging.getLogger(__name__)


from screener_base import ScanDataUnavailable  # 2026-09-08 外部审查 F4 归家 screener_base（多器共用），此处保留原名导出

# ---- 选股器元信息 ----
SECTOR_SCREENER_NAME = "板块·右侧异动"
SECTOR_HOLD_DAYS = 2
SECTOR_BENCHMARK = "000300.SH"

# ---- 信号参数（回测验证最优组合）----
MIN_LIMIT_UPS = 3            # 当日涨停 >= 3
MAX_5D_AVG_LIMIT_UPS = 1.0   # 前 5 日日均涨停 < 1（骤增）
MIN_UP_RATIO = 0.70          # 上涨占比 >= 70%


# ---- 快照表 ----
_SNAPSHOT_DDL = """
CREATE TABLE IF NOT EXISTS sector_snapshots (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_date      TEXT NOT NULL,
    sector_code     TEXT NOT NULL,
    sector_name     TEXT NOT NULL,
    limit_ups       INTEGER DEFAULT 0,
    down_limits     INTEGER DEFAULT 0,
    up_count        INTEGER DEFAULT 0,
    down_count      INTEGER DEFAULT 0,
    up_ratio        REAL DEFAULT 0,
    total_amount    REAL DEFAULT 0,
    pct_chg         REAL DEFAULT 0,
    main_net_inflow REAL DEFAULT 0,
    leading_stock   TEXT DEFAULT '',
    UNIQUE(trade_date, sector_code)
)
"""


def _ensure_snapshots_table(conn) -> None:
    conn.execute(_SNAPSHOT_DDL)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_sector_snap "
        "ON sector_snapshots(sector_code, trade_date)"
    )
    conn.commit()


# ---------------- thsdk 数据获取 ----------------

def _fetch_ths_sector_data() -> list[dict[str, Any]]:
    """共享会话池拉取全部行业板块的基础+扩展数据（2026-10-22 接入
    ths_session：原直连模式的游客注册也是限流源头之一）。

    返回 [{sector_code, sector_name, limit_ups, up_count, down_count,
           up_ratio, total_amount, pct_chg, main_net_inflow, leading_stock}, ...]
    """
    from ths_session import ths_query

    industries = ths_query("ths_industry")
    if not isinstance(industries, list):
        raise ScanDataUnavailable("ths_industry failed（共享会话两试全败）")
    if not industries:
        raise ScanDataUnavailable("ths_industry returned empty")

    results: list[dict[str, Any]] = []
    for item in industries:
        code = item.get("\u4ee3\u7801", "")
        name = item.get("\u540d\u79f0", "")
        if not code:
            continue
        basic = _safe_block(code, "\u57fa\u7840\u6570\u636e")
        ext = _safe_block(code, "\u6269\u5c55")
        if not basic:
            continue
        up = int(basic.get("\u4e0a\u6da8\u5bb6\u6570", 0))
        down = int(basic.get("\u4e0b\u8dcc\u5bb6\u6570", 0))
        total = up + down
        results.append({
            "sector_code": code,
            "sector_name": name,
            "limit_ups": int(basic.get("\u6da8\u505c\u5bb6\u6570", 0)),
            "down_limits": int(basic.get("\u8dcc\u505c\u5bb6\u6570", 0)),
            "up_count": up,
            "down_count": down,
            "up_ratio": up / total if total > 0 else 0,
            "total_amount": float(basic.get("\u603b\u91d1\u989d", 0)),
            "leading_stock": str(basic.get("\u9886\u6da8\u80a1", "")),
            "pct_chg": float(ext.get("\u6da8\u5e45", 0)) if ext else 0,
            "main_net_inflow": float(ext.get("\u4e3b\u529b\u51c0\u6d41\u5165", 0)) if ext else 0,
        })
    return results


def _safe_block(code: str, query_key: str) -> dict | None:
    """共享会话安全调用 market_data_block，失败返回 None。"""
    from ths_session import ths_query

    data = ths_query("market_data_block", code, query_key)
    if isinstance(data, list) and data:
        return data[0]
    return None


# ---------------- 快照存储 + 历史查询 ----------------

def _store_snapshots(conn, td_iso: str, sectors: list[dict]) -> int:
    """存储当日全部板块快照（已有则替换）。"""
    conn.execute("DELETE FROM sector_snapshots WHERE trade_date=?", (td_iso,))
    rows = [
        (td_iso, s["sector_code"], s["sector_name"], s["limit_ups"],
         s["down_limits"], s["up_count"], s["down_count"], s["up_ratio"],
         s["total_amount"], s["pct_chg"], s["main_net_inflow"], s["leading_stock"])
        for s in sectors
    ]
    conn.executemany(
        """INSERT INTO sector_snapshots
        (trade_date, sector_code, sector_name, limit_ups, down_limits,
         up_count, down_count, up_ratio, total_amount, pct_chg,
         main_net_inflow, leading_stock)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        rows,
    )
    conn.commit()
    return len(rows)


def _recent_avg_limit_ups(conn, sector_code: str, td_iso: str, days: int = 5) -> float:
    """查询某板块 td_iso 之前 days 个**交易日**的日均涨停家数。

    2026-09-02 修复：原写法把 ORDER BY/LIMIT 放在聚合查询外层——聚合只有
    一行，LIMIT 5 形同虚设，实际算成了**全历史日均**（历史越长越难 <1，
    骤增语义逐渐丢失；8/24-9/1 已错拦 5 个本应触发的板块-日）。改为
    子查询先取最近 days 日再平均。
    """
    row = conn.execute(
        """SELECT AVG(limit_ups) AS avg_lu FROM (
               SELECT limit_ups FROM sector_snapshots
               WHERE sector_code=? AND trade_date < ?
               ORDER BY trade_date DESC LIMIT ?
           )""",
        (sector_code, td_iso, days),
    ).fetchone()
    return float(row["avg_lu"]) if row and row["avg_lu"] is not None else 0.0


# ---------------- 信号评估 ----------------

def evaluate_sector_signal(
    snapshot: dict[str, Any],
    avg_5d_limit_ups: float,
    min_limit_ups: int = MIN_LIMIT_UPS,
    max_5d_avg: float = MAX_5D_AVG_LIMIT_UPS,
    min_up_ratio: float = MIN_UP_RATIO,
) -> tuple[bool, str]:
    """评估单板块是否触发右侧信号，返回 (是否触发, 原因描述)。

    主力净流入三态（2026-09-02 晚修正：>0=确认 / <0=流出拒 / ==0=thsdk
    未提供资金数据旁路——实测 9/1 十八个板块十一个原始值恰为 0，真实市场
    板块净流入恰好为零概率≈0，0 基本等于字段缺失；首版硬条件把缺失当
    未确认，错杀农产品加工/影视院线两个全门通过的板块）。up_count=0 的
    盘前/凌晨快照沿用旁路，不因缺数据拒。
    """
    lu = snapshot["limit_ups"]
    up_ratio = snapshot["up_ratio"]
    inflow = snapshot.get("main_net_inflow", 0)
    partial = snapshot.get("up_count", 0) == 0

    if lu < min_limit_ups:
        return False, f"涨停{lu}<{min_limit_ups}"
    if avg_5d_limit_ups >= max_5d_avg:
        return False, f"前5日均涨停{avg_5d_limit_ups:.1f}>={max_5d_avg}"
    if not partial:
        if up_ratio < min_up_ratio:
            return False, f"上涨比{up_ratio:.0%}<{min_up_ratio:.0%}"
        if inflow < 0:
            return False, f"主力净流出({inflow / 1e8:+.2f}亿)"
    inflow_yi = inflow / 1e8
    # 两位小数：+0.0亿 与「资金数据缺」在 UI 上不可区分（9/2 全线审查 F6）
    inflow_str = "资金数据缺" if inflow == 0 else f"主力{inflow_yi:+.2f}亿"
    ratio_str = "数据不全" if partial else f"上涨比{up_ratio:.0%}"
    return True, f"涨停{lu} 前5日均{avg_5d_limit_ups:.1f} {ratio_str} {inflow_str}"


# ---------------- 扫描主流程 ----------------

def _scan_sector_signals(td_iso: str) -> dict:
    """扫描全部行业板块，存储快照，返回触发信号的板块列表。"""
    sectors = _fetch_ths_sector_data()
    if not sectors:
        raise ScanDataUnavailable("thsdk returned no sector data")

    with closing(get_conn()) as conn:
        _ensure_snapshots_table(conn)
        _store_snapshots(conn, td_iso, sectors)

        triggered: list[dict] = []
        for s in sectors:
            if s["limit_ups"] < MIN_LIMIT_UPS:
                continue  # 快速跳过，减少 DB 查询
            if _is_umbrella_sector(s.get("sector_name") or ""):
                continue  # 伞/属性板块不触发（2026-09-03）：跨行业大杂烩的涨停骤增不是一条线
            avg5 = _recent_avg_limit_ups(conn, s["sector_code"], td_iso)
            fired, reason = evaluate_sector_signal(s, avg5)
            if not fired:
                continue
            s["avg_5d_limit_ups"] = avg5
            s["signal_reason"] = reason
            triggered.append(s)

    # 按涨停数降序
    triggered.sort(key=lambda x: -x["limit_ups"])
    return {
        "triggered": triggered,
        "total_sectors": len(sectors),
        "date": td_iso,
    }


# ---------------- 入库 ----------------



SECTOR_SCREENER_DESC = ("涨停骤增(当日>=3且真前5日均<1)+板块普涨(>=70%)+主力资金三态"
                        "(>0确认/<0流出拒/=0视为thsdk未提供旁路,9/2晚修正:零值=字段缺失非未确认)；"
                        "每触发板块取领涨股1只(剔ST/科创/北交)、无单日上限(信号稀是设计)；"
                        "持2天沪深300超额(2026-09-06起T+3改T+2;注:回测口径为T+5超额+2.16%/胜率67%)；"
                        "thsdk板块快照仅支持当日扫描(9/2修复:前5日均SQL失效算成全历史均,完整口径下错拦8/28-8/31共3板块-日,历史按旧规则样本不回填)。"
                        "样本观察中(9/22审查标注):现行口径n<30(实测12只25%/-2.37,离证伪线远但样本小),"
                        "预注册n≥30分桶裁决——届时胜率<45%或均超额≤0走#21归档先例;在此之前判据不动、"
                        "不调参、不为单段行情加限制；"
                        "防守日分轨(9/27门控审查P1):信号日姿态=defend的票note带「防·」前缀"
                        "(判词链后置标注,幂等)——审查实锤defend日均-6.67 vs trial+0.01"
                        "(9/9-9.31/9/14-14.33),先分轨攒样本,结算照常、统计按前缀分轨,"
                        "n攒够再裁决是否升格影子轨/姿态门")


def _ensure_sector_screener() -> int:
    """get-or-create 板块异动 screener。"""
    return ensure_screener(
        SECTOR_SCREENER_NAME, SECTOR_SCREENER_DESC,
        hold_days=SECTOR_HOLD_DAYS, benchmark=SECTOR_BENCHMARK, sort_order=0,
    )


DEFEND_NOTE_PREFIX = "防·"


def _posture_note_prefix(posture_class: str) -> str:
    """防守日分轨前缀（2026-09-27 门控审查 P1）：defend 日出票不拦，
    note 标「防·」——结算照常、战绩统计按前缀分轨（同影子·/旧规·先例，
    统计不读前缀，分轨标记必须落 note 前缀）。审查依据：#2 defend 日
    日均 -6.67 vs trial +0.01（9/9 -9.31、9/14 -14.33），先攒分轨样本
    再裁决是否升格为影子轨/姿态门。"""
    return DEFEND_NOTE_PREFIX if posture_class == "defend" else ""


def _signal_day_posture(td_iso: str) -> str:
    """信号日姿态（market_pulse_history 落库值）。空=判词未落，
    由调用方决定重试（不糊标注）。"""
    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT posture_class FROM market_pulse_history WHERE trade_date=?",
            (td_iso,),
        ).fetchone()
    return str(row["posture_class"]) if row and row["posture_class"] else ""


def tag_defend_day_picks(trade_date_compact: str | None = None) -> dict:
    """判词链后置标注：#2 信号日姿态=defend 时给当日票补「防·」前缀。

    为什么后置：#2 在信号链 15:50 跑，当日判词姿态常在深夜才落库——
    扫描时打标会拿到空姿态。幂等（已标票不双写，UPDATE 的 NOT LIKE 前缀
    条件），姿态缺档抛 ScanDataUnavailable 走链重试（判词未落不记账）。"""
    from screener_base import ScanDataUnavailable, compact_to_iso
    import tushare_client as tc

    td = trade_date_compact or tc.resolve_trade_date(None, force=True)
    td_iso = compact_to_iso(td)
    sid = _ensure_sector_screener()
    posture = _signal_day_posture(td_iso)
    if not posture:
        raise ScanDataUnavailable(
            f"#2 防守日分轨：{td_iso} 判词姿态未落库，本轮不记账，判词落库后自动重试"
        )
    if _retired_via_local_conn(sid):
        # 归档自守（2026-10-30 审查 C3）：archived=1 的器连标注写也停；
        # 用本模块 get_conn（与写入同库），姿态闸先行保证无库环境早退
        logger.info("sector_defend_tag_skipped_retired date=%s sid=%s", td_iso, sid)
        return {"date": td_iso, "tagged": 0, "skipped_reason": "已停用归档"}
    tagged = 0
    if posture == "defend":
        with closing(get_conn()) as conn:
            cur = conn.execute(
                "UPDATE screener_picks SET note=? || note "
                "WHERE screener_id=? AND pick_date=? "
                "AND note IS NOT NULL AND note NOT LIKE ?",
                (DEFEND_NOTE_PREFIX, sid, td_iso, DEFEND_NOTE_PREFIX + "%"),
            )
            tagged = cur.rowcount
            conn.commit()
    logger.info("sector_defend_tag date=%s posture=%s tagged=%s", td_iso, posture, tagged)
    return {"date": td_iso, "posture": posture, "tagged": tagged}


def _resolve_snapshot_trade_day(now: datetime | None = None) -> str:
    """thsdk 实时快照归属的交易日（compact）。

    交易日收盘后（≥15:00）→ 今日；交易日盘前（<9:15）与节假日/周末 →
    上一交易日（快照定格在上一收盘态）；交易日盘中（9:15~15:00）快照
    未定型，抛 ScanDataUnavailable 拒扫——按昨日扫会把盘中半份数据写进
    历史快照。用交易日历（resolve_calendar_trade_date）判定，与 tushare
    指数发布进度解耦。
    """
    import tushare_client as tc

    if now is None:
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
    minute = now.hour * 60 + now.minute
    today = now.strftime("%Y%m%d")
    latest_open = tc.resolve_calendar_trade_date(None)
    if latest_open == today:
        if 9 * 60 + 15 <= minute < 15 * 60:
            raise ScanDataUnavailable(
                "thsdk 板块快照盘中未定型（9:15-15:00），请在收盘后扫描"
            )
        if minute >= 15 * 60:
            return today
        # 盘前：快照仍是上一交易日收盘态
        return tc.resolve_calendar_trade_date(
            (now - timedelta(days=1)).strftime("%Y%m%d")
        )
    return latest_open


def sync_sector_today(trade_date_compact: str | None = None) -> dict:
    """扫描今日板块异动信号 -> upsert 进专用 screener -> 触发前向评估。"""
    import screener_api
    import tushare_client as tc

    # F5（2026-09-08 外部审查）：快照归属日改用交易日历+时钟判定，不再用
    # tushare 指数发布日（resolve_trade_date）——快照是实时数据：指数晚到时
    # 无日期调用会把今天的快照按昨天扫，显式传今天（错峰链降级先行）又被
    # 「仅最新日」守卫拒掉，两头都错。盘中快照未定型，直接拒绝。
    snapshot_day = _resolve_snapshot_trade_day()
    td = trade_date_compact or snapshot_day
    # thsdk 板块快照是"当前时点"数据（接口无日期参数），只允许扫快照归属日：
    # 补历史日期会把今天的数据写进历史快照，污染 avg5 计算链（2026-09-02 加闸）
    if trade_date_compact and trade_date_compact != snapshot_day:
        raise ScanDataUnavailable(
            f"thsdk 板块快照仅支持快照归属最新交易日（现为 {snapshot_day}），"
            f"不支持补扫 {trade_date_compact}——会污染快照历史",
        )
    td_iso = f"{td[:4]}-{td[4:6]}-{td[6:8]}"

    # ensure 先于扫描（2026-09-02）：desc/参数刷新不能依赖扫描成功——错峰链
    # 未到 15:50 起始时刻不会跑本扫描，代码改了描述要等下一个窗口才落库
    sid = _ensure_sector_screener()
    if is_screener_retired(sid):
        # 归档自守（2026-10-30 审查 C3）：本器写票不走 replace_today_picks，
        # 单点拦截罩不住这里——直写器必须自守，archived=1 不再 DELETE/INSERT
        logger.info("sector_screener_retired date=%s sid=%s", td_iso, sid)
        record_gate_block(sid, td_iso, "已停用归档（直写器自守，2026-10-30 审查C3）")
        # 深审 P1（2026-11-03）：count_picks 需 conn，此前漏传致手动 API
        # POST /scan/sector 在退役分支必定 TypeError 500（C3 以来从未成功过）
        with closing(get_conn()) as conn:
            total = count_picks(sid, conn)
        return {"date": td_iso, "screener_id": sid, "added": 0, "triggered": 0,
                "total": total, "skipped_reason": "已停用归档（archived=1）",
                "funnel": {}, "sample": []}

    scan_result = _scan_sector_signals(td_iso)
    triggered = scan_result["triggered"]

    ensure_writable_pick_date(td_iso)
    with closing(get_conn()) as conn:
        conn.execute(
            "DELETE FROM screener_picks WHERE screener_id=? AND pick_date=?",
            (sid, td_iso),
        )
        inserted = 0
        skipped: list[str] = []
        for s in triggered:
            symbol = s.get("leading_stock", "")
            if not symbol or len(symbol) != 6 or not symbol.isdigit():
                skipped.append(f"{s['sector_name']}领涨股无效({symbol!r})")
                continue
            if _is_stock_excluded(symbol):
                skipped.append(f"{s['sector_name']}领涨股{symbol}被排除")
                continue
            name = tc.get_stock_name(symbol)
            if _is_stock_excluded(symbol, name):
                skipped.append(f"{s['sector_name']}领涨股{symbol}({name})剔ST/科创/北交")
                continue
            # 入场价与信号日对齐（2026-09-09：get_quote 降级窗内被指数发布闸钳到
            # 昨日，5 行混合日期样本）——主源日期不符时备源取当日收盘
            entry_close, entry_trade_date = resolve_pick_entry(symbol, td_iso)
            inflow_yi = s.get("main_net_inflow", 0) / 1e8
            note = (f"{s['sector_name']} {s['signal_reason']} "
                    f"涨幅{s['pct_chg']:+.1f}%")
            conn.execute(
                PICK_UPSERT_SQL,
                (sid, td_iso, symbol, name, entry_close,
                 entry_trade_date, note, s["sector_name"], "sector_momentum"),
            )
            inserted += 1
        # 批次快照（2026-09-10 审查补）：本器写票不走 replace_today_picks，
        # scan_batches 一直缺行——rebuilt 徽章与策略版本留档对 #2 不生效
        _record_scan_batch(sid, td_iso, conn)
        conn.commit()

        evaluate_in_progress(sid, SECTOR_HOLD_DAYS, td_iso, SECTOR_BENCHMARK, conn, "sector_screener")
        total = count_picks(sid, conn)

    # added 口径=实际入库数（2026-09-02 终审：曾报触发板块数，领涨股被剔时
    # 日志 added=1 库里 0 行，误导排查）；触发数走 triggered/funnel
    logger.info("sector_screener_synced date=%s triggered=%s inserted=%s total=%s%s",
                td_iso, len(triggered), inserted, total,
                f" skipped={skipped}" if skipped else "")
    return {
        "date": td_iso,
        "screener_id": sid,
        "added": inserted,
        "triggered": len(triggered),
        "total": total,
        "funnel": {"universe": scan_result["total_sectors"], "qualified": len(triggered)},
        "sample": [
            {"symbol": s.get("leading_stock", ""),
             "name": s["sector_name"],
             "sector": s["sector_name"],
             "note": s.get("signal_reason", "")}
            for s in triggered[:8]
        ],
    }
