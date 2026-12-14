"""选股器公共底座。

各 *_screener.py 共享同一套骨架：全市场日线面板拉取、市值/名称映射、
screeners 表 get-or-create、当日 pick 的 DELETE→upsert→(评估)→计数同步尾段。
此前每个文件各抄一份（约 1000 行同构样板，排除口径还有 4 处分叉实现），
统一收敛到这里。单一职责：这里只放与具体选股策略无关的机械部分。
"""
from __future__ import annotations

import logging
import sqlite3
import math
from contextlib import closing
from typing import Callable, Iterable

import pandas as pd

import tushare_client as tc
from db import get_conn

logger = logging.getLogger(__name__)


class ScanDataUnavailable(RuntimeError):
    """目标日数据不完整/缺失，扫描必须终止不记账（链式下轮重试）。

    2026-09-08 外部审查 F4 从 sector_screener 归家至此（多器共用）：
    「数据不可用」必须抛本类走重试，不得正常返回零票——后者会被调度链
    记账为当日已完成，且 replace_today_picks 会把已有当日票替换成空。
    """


# ---------------- 日期与股票口径 ----------------

def compact_to_iso(c: str) -> str:
    return f"{c[:4]}-{c[4:6]}-{c[6:8]}" if c and len(c) >= 8 else c


def is_stock_excluded(symbol: str, name: str = "") -> bool:
    """排除科创板(688/689，含CDR) / 北交所(4xx/8xx/9xx) / ST 与退市整理股。

    选股跟踪统一口径：科创板 20cm 涨跌停与主口径不同、ST/退市带风险，
    两类都不进胜率样本（混入会污染可证伪战绩）。
    此前 4 处实现，sector 版不含「退」字判断，此处统一为最严口径。
    """
    if symbol.startswith(("688", "689")) or (symbol and symbol[0] in "489"):
        return True
    return "ST" in name or "退" in name


# 涨停判定阈值（按涨跌幅限制板别留误差余量；北交所30cm已被排除规则过滤）
LIMIT_20CM = 19.8
LIMIT_10CM = 9.8


def limit_pct(symbol: str) -> float:
    return LIMIT_20CM if symbol.startswith(("30", "68")) else LIMIT_10CM


def is_close_limit(symbol: str, close: float, pre_close: float) -> bool:
    if pre_close <= 0:
        return False
    return (close / pre_close - 1) * 100 >= limit_pct(symbol)


# ---------------- 全市场数据拉取 ----------------

MIN_MARKET_ROWS = 4000


def require_market_frame(
    df: pd.DataFrame, label: str, *, positive: tuple[str, ...] = (),
    nonnegative: tuple[str, ...] = (), text: tuple[str, ...] = (),
    date: str | None = None, expected_codes: Iterable[str] = (),
) -> None:
    """全市场接口最低完整性检查；失败时保留已有批次并重试。"""
    required = {"ts_code", *positive, *nonnegative, *text}
    if date is not None:
        required.add("trade_date")
    if df is None or len(df) < MIN_MARKET_ROWS or not required.issubset(df.columns):
        raise ScanDataUnavailable(f"{label} 数据缺失或不足")
    codes = df["ts_code"].astype(str)
    if not set(expected_codes).issubset(set(codes)):
        raise ScanDataUnavailable(f"{label} 未覆盖扫描日股票")
    if codes.duplicated().any() or not codes.str.fullmatch(r"\d{6}\.(SH|SZ|BJ)").all():
        raise ScanDataUnavailable(f"{label} 股票代码无效或重复")
    if date is not None and not df["trade_date"].astype(str).eq(date).all():
        raise ScanDataUnavailable(f"{label} 日期不匹配：{date}")
    for col in (*positive, *nonnegative):
        values = pd.to_numeric(df[col], errors="coerce")
        if not values.map(math.isfinite).all() or not (values.gt(0) if col in positive else values.ge(0)).all():
            raise ScanDataUnavailable(f"{label} {col} 无效")
    for col in text:
        if df[col].isna().any() or not df[col].astype(str).str.strip().ne("").all():
            raise ScanDataUnavailable(f"{label} {col} 缺失")


def bulk_daily_panel(dates: list[str], *, iso_dates: bool = True, adjust: bool = False) -> pd.DataFrame:
    """按给定交易日逐日拉全市场日线，拼成面板。

    iso_dates=True 时 date 列为 YYYY-MM-DD（signal 系扫描用法），
    False 时保持 tushare 紧凑格式 YYYYMMDD（trend 系用法）。
    adjust=True 时价格列按个股自身最新复权因子归一（前复权口径）——
    除权跳变会让裸价的跨日比率失真（假跌幅越门槛、假破 MA），而评估机
    结算走 qfq，扫描口径必须对齐（2026-09-01 #11/#13 审查修复）。
    """
    frames = []
    for d in dates:
        df = tc.pro.daily(trade_date=d, fields="ts_code,trade_date,open,high,low,close,vol,amount")
        require_market_frame(df, f"日线 {d}", positive=("open", "high", "low", "close"),
                             nonnegative=("vol", "amount"), date=d)
        frames.append(df)
    if not frames:
        raise ScanDataUnavailable("交易日列表为空")
    panel = pd.concat(frames, ignore_index=True)
    if adjust:
        panel = _apply_adj_factor(panel, dates)
    if iso_dates:
        panel["date"] = panel["trade_date"].astype(str).map(compact_to_iso)
    else:
        panel["date"] = panel["trade_date"].astype(str)
    return panel


def _apply_adj_factor(panel: pd.DataFrame, dates: list[str]) -> pd.DataFrame:
    """价格列按个股自身最新因子归一（qfq 口径）：raw × f / f_latest。

    量/额不调整；面板中每根日线必须有有效因子，否则中止扫描等待补齐。
    """
    frames = []
    for d in dates:
        try:
            df = tc.pro.adj_factor(trade_date=d, fields="ts_code,adj_factor")
        except Exception as exc:
            raise ScanDataUnavailable(f"复权因子获取失败：{d}") from exc
        if df is None or df.empty or not {"ts_code", "adj_factor"}.issubset(df.columns):
            raise ScanDataUnavailable(f"复权因子缺失：{d}")
        if df["ts_code"].duplicated().any():
            raise ScanDataUnavailable(f"复权因子重复：{d}")
        frames.append(pd.DataFrame({
            "ts_code": df["ts_code"].astype(str),
            "_d": str(d),
            "adj_factor": pd.to_numeric(df["adj_factor"], errors="coerce"),
        }))
    if not frames:
        raise ScanDataUnavailable("复权因子缺失")
    factors = pd.concat(frames, ignore_index=True).drop_duplicates(["ts_code", "_d"])
    latest = factors.sort_values("_d").groupby("ts_code")["adj_factor"].last()
    merged = panel.assign(_d=panel["trade_date"].astype(str)).merge(
        factors, on=["ts_code", "_d"], how="left",
    )
    if not merged["adj_factor"].map(math.isfinite).all() or not merged["adj_factor"].gt(0).all():
        raise ScanDataUnavailable("复权因子缺失或无效")
    merged["scale"] = merged["adj_factor"] / merged["ts_code"].map(latest)
    if not merged["scale"].map(math.isfinite).all() or not merged["scale"].gt(0).all():
        raise ScanDataUnavailable("复权比例无效")
    for col in ("open", "high", "low", "close"):
        if col in merged.columns:
            merged[col] = merged[col] * merged["scale"]
    return merged.drop(columns=["_d", "adj_factor", "scale"])


def bulk_circ_mv_map(trade_date: str) -> dict[str, float]:
    """流通市值（万元）。"""
    try:
        df = tc.pro.daily_basic(trade_date=trade_date, fields="ts_code,circ_mv")
    except Exception:
        return {}
    if df is None or len(df) == 0:
        return {}
    return {
        str(r.ts_code): float(r.circ_mv)
        for r in df.itertuples()
        if pd.notna(r.circ_mv) and float(r.circ_mv) > 0
    }


def bulk_list_date_map() -> dict[str, str]:
    """{ts_code: list_date YYYYMMDD}。"""
    try:
        df = tc.pro.stock_basic(fields="ts_code,list_date")
    except Exception:
        return {}
    if df is None or len(df) == 0:
        return {}
    return {
        str(r.ts_code): str(r.list_date)
        for r in df.itertuples()
        if len(str(r.list_date)) == 8 and str(r.list_date).isdigit()
    }


def bulk_mv_and_names(td_compact: str, *, expected_codes: Iterable[str] = ()) -> dict:
    """流通市值(亿) + 名称 + 行业（stock_basic 全量 name/industry 100%非空）。"""
    out: dict[str, dict] = {}
    df = tc.pro.daily_basic(trade_date=td_compact, fields="ts_code,circ_mv")
    require_market_frame(df, "流通市值", positive=("circ_mv",), expected_codes=expected_codes)
    if df is not None and not df.empty:
        for r in df.itertuples():
            out[str(r.ts_code)] = {
                "circ_mv": float(r.circ_mv) / 1e4 if r.circ_mv else 0,
                "name": "",
                "industry": "",
            }
    basic = tc._get_stock_list()
    require_market_frame(basic, "股票名称", text=("name",))
    if not set(df["ts_code"]).issubset(set(basic["ts_code"])):
        # 10-21 事故修复：stock_basic 有 24h 进程缓存——清单可能陈旧（新股缺失
        # 或残缺名单被缓存），拿旧缓存重试 146 次无意义。先强刷一次再核对，
        # 仍缺才 fail-closed。
        tc._stock_list = None
        basic = tc._get_stock_list()
        require_market_frame(basic, "股票名称", text=("name",))
        if not set(df["ts_code"]).issubset(set(basic["ts_code"])):
            raise ScanDataUnavailable("市值对应的股票名称缺失")
    if basic is not None and not basic.empty:
        for r in basic.itertuples():
            code = str(r.ts_code)
            if code not in out:
                out[code] = {"circ_mv": 0, "name": "", "industry": ""}
            out[code]["name"] = getattr(r, "name", "") or ""
            out[code]["industry"] = getattr(r, "industry", "") or ""
    return out


# ---------------- 入库 ----------------

def _pattern_tags_map(picks: list[dict], td_iso: str) -> dict[str, list[str]]:
    """量价标签按票批量预计算：必须在第一次 conn 操作之前算完。

    逐票拉 40 日日线是整个出票流程里最慢的一段，压在 DELETE/INSERT 之后就等于
    让写事务（以及 sqlite 写锁）陪着做网络 I/O。这里先算成 dict，写入循环只查表。
    """
    import pattern_exclusion

    tags: dict[str, list[str]] = {}
    for pick in picks:
        symbol = str(pick.get("symbol") or pick.get("code") or "")
        if not symbol or symbol in tags:
            continue
        tags[symbol] = pattern_exclusion.tags_for_pick(symbol, td_iso)
    return tags


def _pattern_pick_params(symbol: str, params: tuple, tags) -> tuple:
    """Post-pick tagging is diagnostic only and never blocks a screener."""
    import pattern_exclusion

    values = list(params)
    if tags and len(values) >= 5:
        values[4] = pattern_exclusion.pattern_note(str(values[4] or ""), tags)
    return tuple(values)

def resolve_pick_entry(symbol: str, td_iso: str) -> tuple[float | None, str]:
    """出票入场价/入场日，必须与信号日 td_iso 对齐：get_quote 主源 + 当日bar备源。

    2026-09-09 实锤：降级窗（个股日线 15:50 已发布、指数 16:03 才发布）内
    #2/#12 的信号按日历/备源判定为今日，而 get_quote 内部 resolve_trade_date
    绑 tushare 指数发布、被钳到昨日 → entry_trade_date 盖成昨日，评估链立即
    把信号当天的涨幅当「T+1」填出（5 行混合日期未来函数样本）。此处主源
    日期不符或无价即改取东财/腾讯当日收盘 bar；备源也没有则留空（评估链
    有按 pick_date 补回基准的路径），绝不写更早的日期。
    """
    import tushare_client as tc

    entry_close = None
    entry_trade_date = ""
    try:
        quote = tc.get_quote(symbol, td_iso)
        entry_close = quote.get("close")
        entry_trade_date = quote.get("trade_date") or ""
    except Exception:
        pass
    if td_iso and (entry_trade_date != td_iso or entry_close is None):
        try:
            bar = tc.fetch_stock_daily_backup_bar(symbol, td_iso.replace("-", ""))
            if bar and bar.get("close"):
                entry_close = float(bar["close"])
                entry_trade_date = str(bar["date"])
        except Exception:
            pass
    if td_iso and entry_trade_date != td_iso:
        # 备源也没有当日 bar：宁可留空（评估链有按 pick_date 补回基准的路径，
        # 次日指数发布后自愈），绝不写更早的日期——那正是 9/9 事故形态
        entry_close, entry_trade_date = None, ""
    return entry_close, entry_trade_date


# 当日 pick 的 upsert。两个历史变体（直接覆盖 vs 空值保旧）在「先 DELETE 当日
# 再 INSERT」的前提下功能等价，这里统一用保守版：新值非空才覆盖，冲突时重置评估。
PICK_UPSERT_SQL = """
INSERT INTO screener_picks (screener_id, pick_date, symbol, name, entry_close, entry_trade_date, note, sector, risk_level)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(screener_id, pick_date, symbol) DO UPDATE SET
  name=CASE WHEN excluded.name != '' THEN excluded.name ELSE screener_picks.name END,
  entry_close=COALESCE(excluded.entry_close, screener_picks.entry_close),
  entry_trade_date=CASE WHEN excluded.entry_trade_date != ''
                        THEN excluded.entry_trade_date ELSE screener_picks.entry_trade_date END,
  note=CASE WHEN excluded.note != '' THEN excluded.note ELSE screener_picks.note END,
  sector=CASE WHEN excluded.sector != '' THEN excluded.sector ELSE screener_picks.sector END,
  risk_level=CASE WHEN excluded.risk_level != '' THEN excluded.risk_level ELSE screener_picks.risk_level END,
  day_returns='', day_excess='', settled=0,
  updated_at=datetime('now','localtime')
"""


# ---------------------------------------------------------------------------
# screener_tombstones：用户删除墓碑（2026-10-30 安全审查 C4 修复）。
# DELETE /api/screeners/{id} 只级联 screeners+screener_picks，而夜间链每个器
# 的 sync 都以 ensure_screener(name) 开头——名字 miss 即无条件 INSERT，删除的
# 器当晚就被复活成「新 id + 空历史」，卫星表死 id 行永不清理。墓碑落名后
# ensure_screener 见碑即拒（ScanDataUnavailable 走链记日志），显式复活 =
# POST /api/screeners 同名重建（API 清碑）。
# ---------------------------------------------------------------------------
TOMBSTONE_SQL = (
    """CREATE TABLE IF NOT EXISTS screener_tombstones (
        name TEXT PRIMARY KEY,
        deleted_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
    )"""
)


def screener_tombstoned(name: str, conn=None) -> bool:
    owned = conn is None
    if owned:
        conn = get_conn()
    try:
        conn.execute(TOMBSTONE_SQL)
        return conn.execute(
            "SELECT 1 FROM screener_tombstones WHERE name=?", (name,)
        ).fetchone() is not None
    except Exception:
        logger.exception("screener_tombstone_check_failed name=%s", name)
        return False
    finally:
        if owned:
            conn.close()


def write_screener_tombstone(name: str, conn) -> None:
    conn.execute(TOMBSTONE_SQL)
    conn.execute(
        "INSERT OR IGNORE INTO screener_tombstones(name) VALUES(?)", (name,)
    )


def clear_screener_tombstone(name: str, conn) -> None:
    """显式复活（POST 同名重建 / PATCH 改名）时清碑——用户意图优先。"""
    conn.execute(TOMBSTONE_SQL)
    conn.execute("DELETE FROM screener_tombstones WHERE name=?", (name,))


def ensure_screener(
    name: str,
    description: str,
    *,
    hold_days: int,
    benchmark: str,
    sort_order: int,
    target_pct: float = 10.0,
) -> int:
    """screeners 表 get-or-create，并刷新描述/参数（描述里的回测结论随代码演进）。"""
    with closing(get_conn()) as conn:
        # 墓碑检查与建/改必须同事务持写锁：默认隔离级下 SELECT 不开事务，
        # 若不加 BEGIN IMMEDIATE，并发 DELETE 可在「查无碑 → INSERT」之间
        # 落碑提交，ensure 仍 INSERT 复活（2026-11-02 DS 挑刺回归）。
        conn.execute("BEGIN IMMEDIATE")
        if screener_tombstoned(name, conn):
            # 用户已 DELETE 的器夜间链不得复活（2026-10-30 审查 C4）；
            # 复活须显式重建（POST /api/screeners 同名清碑）
            raise ScanDataUnavailable(
                f"选股器「{name}」已被用户删除（墓碑在册），夜间链拒绝复活——"
                "如需恢复请显式重建同名选股器"
            )
        row = conn.execute(
            "SELECT id, archived FROM screeners WHERE name=?", (name,)
        ).fetchone()
        if row:
            sid = int(row["id"])
            if int(row["archived"] or 0):
                # 归档守卫（2026-09-10 审查推广，#15 contrarian 先例）：用户在
                # 界面归档的器不被夜间 ensure 复活/改参——描述与参数冻结在
                # 归档时状态，只返回 id 供查询
                return sid
            conn.execute(
                """UPDATE screeners SET description=?, hold_days=?, target_pct=?,
                   benchmark=?, archived=0,
                   updated_at=datetime('now','localtime') WHERE id=?""",
                (description, hold_days, target_pct, benchmark, sid),
            )
        else:
            conn.execute(
                """INSERT INTO screeners (name, description, hold_days, target_pct,
                   benchmark, sort_order) VALUES (?, ?, ?, ?, ?, ?)""",
                (name, description, hold_days, target_pct, benchmark, sort_order),
            )
            sid = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
        conn.commit()
    return sid


def _record_scan_batch(sid: int, td_iso: str, conn) -> None:
    """批次快照（2026-09-08 拍板「选股跟踪升级」块1）：策略版本=扫描时 desc
    全文拷贝（screeners.description 会被后续 ensure 改写，此处留档不可变）；
    sample_kind：写入日早于今天=rebuilt（补扫/周末重放历史日），同日=live——
    重建样本可独立统计，不与实时样本混流。失败只记日志，不阻塞选股。"""
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo as _ZI

    try:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS scan_batches (
                screener_id  INTEGER NOT NULL,
                pick_date   TEXT NOT NULL,
                strategy_desc TEXT DEFAULT '',
                sample_kind TEXT DEFAULT 'live',
                scanned_at  TEXT DEFAULT '',
                PRIMARY KEY (screener_id, pick_date)
            )"""
        )
        desc = conn.execute(
            "SELECT description FROM screeners WHERE id=?", (sid,)
        ).fetchone()
        today = _dt.now(_ZI("Asia/Shanghai")).date().isoformat()
        kind = "rebuilt" if td_iso < today else "live"
        conn.execute(
            """INSERT INTO scan_batches(screener_id, pick_date, strategy_desc, sample_kind, scanned_at)
               VALUES(?,?,?,?,datetime('now','localtime'))
               ON CONFLICT(screener_id, pick_date) DO UPDATE SET
                 strategy_desc=excluded.strategy_desc,
                 sample_kind=excluded.sample_kind,
                 scanned_at=datetime('now','localtime')""",
            (sid, td_iso, (desc["description"] if desc else "") or "", kind),
        )
    except Exception:
        logger.exception("record_scan_batch_failed sid=%s date=%s", sid, td_iso)


def record_gate_block(sid, td_iso: str, reason: str, conn=None) -> None:
    """门拦留痕（2026-09-27 门控审查 P1，9/27 报告建议 4 落地）。

    情绪门/姿态门实拦日零票入库，scan_batches 也无行——拦截只活在调度
    日志里，真冰点日到来后无库内凭据验证门对错。本表就是「门档案」：
    每器每日最多一行（同 scan_batches PK 语义，链式重试不炸行），只记
    器+日+理由。失败只记日志绝不阻塞调度记账（同 _record_scan_batch）。
    retired/skipped 类非门控拦截同样留痕（复盘时区分看 blocked_reason
    前缀：「情绪门控拦截/已停用归档/C级退役」）。
    """
    if not sid or not td_iso or not reason:
        return
    owned = conn is None
    if owned:
        conn = get_conn()
    try:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS scan_gate_blocks (
                screener_id   INTEGER NOT NULL,
                pick_date     TEXT NOT NULL,
                blocked_reason TEXT DEFAULT '',
                blocked_at    TEXT DEFAULT '',
                PRIMARY KEY (screener_id, pick_date)
            )"""
        )
        conn.execute(
            """INSERT INTO scan_gate_blocks(screener_id, pick_date, blocked_reason, blocked_at)
               VALUES(?,?,?,datetime('now','localtime'))
               ON CONFLICT(screener_id, pick_date) DO UPDATE SET
                 blocked_reason=excluded.blocked_reason,
                 blocked_at=excluded.blocked_at""",
            (int(sid), td_iso, str(reason)[:500]),
        )
        if owned:
            conn.commit()
    except Exception:
        logger.exception("record_gate_block_failed sid=%s date=%s", sid, td_iso)
    finally:
        if owned:
            conn.close()


def ensure_writable_pick_date(td_iso: str) -> None:
    """pick_date 落库闸（2026-09-12 周六事故）：入选日必须是交易日历开市日。

    tushare 指数脏行曾把非交易日翻成「最新交易日」，#18/#19 把周五涨停池当
    周六票写库（10 票永不结算僵尸行，评估链每轮为它白拉行情）。手动录入路径
    2026-09-10 已有同向校验（resolve==当日），但自动链在指数未发布的先行窗
    （15:50-16:10）合法写「今天」，故此处口径用交易日历：开市即可写（发布
    早晚由评估链重试承载），非开市日一律抛 ScanDataUnavailable 走链重试，
    日历查询失败同样拒写（fail-safe，宁拦勿脏）。
    """
    compact = str(td_iso or "").replace("-", "")
    if len(compact) != 8 or not compact.isdigit():
        raise ScanDataUnavailable(f"pick_date 非法: {td_iso!r}")
    if not tc._is_open_trade_day(compact):
        raise ScanDataUnavailable(f"{td_iso} 不是交易日历开市日，拒绝写入（周末/节假日假行）")


def replace_today_picks(
    sid: int,
    td_iso: str,
    picks: list[dict],
    to_params: Callable[[dict], tuple],
    conn,
) -> None:
    """当日 pick 重写：先 DELETE 再逐条 upsert，事务由本函数提交。"""
    # 归档冻结单点拦截（2026-10-30 安全审查 C3）：archived=1 的器在唯一写入口
    # 直接跳过。此前冻结靠各器自觉调 is_screener_retired（19 个写票器只有 4 个
    # 调了），其余每轮扫描照常先删后插，归档器的手工备注每晚被销毁。skip 而非
    # 抛错：调度链按返回记账，抛 ScanDataUnavailable 会造成整夜重试；复活=
    # archived=0 语义不变。is_screener_retired 保留给读侧/模块自检用。
    try:
        archived_row = conn.execute(
            "SELECT archived FROM screeners WHERE id=?", (sid,)
        ).fetchone()
    except sqlite3.OperationalError:
        # 旧库/测试自建 schema 可能无 archived 列：无从判定归档即不拦截
        archived_row = None
    if archived_row is not None and int(archived_row["archived"] or 0):
        logger.info("replace_today_picks_skipped_archived sid=%s date=%s", sid, td_iso)
        record_gate_block(sid, td_iso, "已停用归档（写入口单点拦截，2026-10-30 审查C3）", conn)
        conn.commit()
        return
    ensure_writable_pick_date(td_iso)
    tags_by_symbol = _pattern_tags_map(picks, td_iso)
    conn.execute(
        "DELETE FROM screener_picks WHERE screener_id=? AND pick_date=?",
        (sid, td_iso),
    )
    for pick in picks:
        symbol = str(pick.get("symbol") or pick.get("code") or "")
        conn.execute(
            PICK_UPSERT_SQL,
            (sid, td_iso, *_pattern_pick_params(
                symbol,
                _shadow_pick_params(sid, td_iso, to_params(pick)),
                tags_by_symbol.get(symbol),
            )),
        )
    _record_scan_batch(sid, td_iso, conn)
    conn.commit()


def count_picks(sid: int, conn) -> int:
    return conn.execute(
        "SELECT COUNT(*) AS n FROM screener_picks WHERE screener_id=?", (sid,)
    ).fetchone()["n"]


def evaluate_in_progress(sid: int, hold_days: int, td_iso: str, benchmark: str, conn, log_key: str) -> None:
    """入库后立刻触发前向评估（读接口也有惰性评估兜底，失败只记日志）。"""
    import screener_api  # 延迟导入，避免循环引用

    bench = screener_api._benchmark_by_date(benchmark)
    try:
        screener_api._ensure_in_progress_evaluated(conn, sid, hold_days, td_iso, bench)
    except Exception:
        logger.exception("%s_eval_failed sid=%s", log_key, sid)
    # 入选条件跟踪（2026-09-08 块2一期；2026-10-02 v2 全器通用化）：
    # 评估落库后顺手刷新状态——专用评估器优先，无则价格代理，不再限 #13/#18/#22
    try:
        import pick_thesis

        pick_thesis.refresh_thesis_statuses(sid, conn)
    except Exception:
        logger.exception("thesis_refresh_hook_failed sid=%s", sid)


# ---------------- 判词板块票池（#13/#11 共享，2026-09-02 收编自 #13） ----------------

# 判词板块状态 → 票池：主线/回流/修复板块的成分票宇宙。
# 实证（#11 8/12-13 批）：同样形态长在主线里 85%/+5.9%、非主线 20%/-1.3%，
# 板块维度是全家族最强信息源；票池基建一处维护多器复用。
BOARD_UNIVERSE_STATES = ("mainline", "reflow", "repair")


def universe_boards(td_iso: str, states=BOARD_UNIVERSE_STATES) -> list[dict]:
    """当日判词指定状态板块 [{sector, board_code, state}]。

    伞/属性板块不进票池（2026-09-03 全局审查：乡村振兴板块 8/28、9/1 两次以
    回流态放票，立昂技术·IT 被标"乡村振兴"、同洲电子被标"超跌股"——政策伞/
    属性板块不是交易线，其"回流"是跨行业大杂烩的噪声状态）。
    """
    import concept_overlay
    import decision_engine

    workbench = decision_engine.get_decision_workbench(td_iso)
    boards = []
    for item in workbench.get("items") or []:
        state = str(item.get("decision_state") or "")
        sector = str(item.get("sector"))
        if state in states and item.get("board_code") and not concept_overlay.is_umbrella_concept(sector):
            boards.append({
                "sector": sector,
                "board_code": str(item.get("board_code")),
                "state": state,
            })
    return boards


def universe_symbols(boards: list[dict], td_iso: str) -> dict[str, dict]:
    """{symbol: {sector, state}}——同票挂多板时取状态优先级最高（主线>回流>修复）的板。"""
    import concept_overlay

    rank = {"mainline": 0, "reflow": 1, "repair": 2}
    best: dict[str, dict] = {}
    failed: list[str] = []
    for board in boards:
        try:
            codes = concept_overlay.get_board_constituents(board["board_code"], td_iso)
        except Exception:
            logger.exception("constituents_fetch_failed board=%s", board["board_code"])
            failed.append(str(board["board_code"]))
            continue
        for code in codes:
            cur = best.get(code)
            if cur is None or rank[board["state"]] < rank[cur["state"]]:
                best[code] = {"sector": board["sector"], "state": board["state"]}
    if failed:
        # 残缺宇宙出票=静默漏票（2026-09-10 审查）：成分拉取失败按缺数抛错走
        # 链式重试，不再 warning 后拿半份票池记账完成
        raise ScanDataUnavailable(
            f"板块成分拉取失败 {len(failed)} 个（如 {failed[:3]}）——票池残缺，本轮不落库不记账"
        )
    return best


def board_full_members(boards: list[dict], td_iso: str) -> dict[str, dict]:
    """{sector: {members: set[symbol], state, rank}}——每板块完整成分，不跨板去重。

    F3（2026-09-08 外部审查）：universe_symbols 是展示归属语义（同票只留
    最高优先级板），拿它反推板块成分算聚集门控/板内排名会失真——跨板票在
    次优板里蒸发，聚集计数与前 N 名都不再是板块真实口径。指标计算用本表，
    同票跨板只在最终出票层用 dedup_picks_by_board 按板优先级去重。
    """
    import concept_overlay

    rank = {"mainline": 0, "reflow": 1, "repair": 2}
    out: dict[str, dict] = {}
    failed: list[str] = []
    for board in boards:
        try:
            codes = concept_overlay.get_board_constituents(board["board_code"], td_iso)
        except Exception:
            logger.exception("constituents_fetch_failed board=%s", board["board_code"])
            failed.append(str(board["board_code"]))
            continue
        entry = out.setdefault(str(board["sector"]), {
            "members": set(), "state": board["state"],
            "rank": rank.get(board["state"], 9),
        })
        if rank.get(board["state"], 9) < entry["rank"]:
            entry["state"], entry["rank"] = board["state"], rank[board["state"]]
        entry["members"].update(str(code) for code in codes)
    if failed:
        # 同 universe_symbols：残缺成分算聚集门控/板内排名会失真，缺数抛错重试
        raise ScanDataUnavailable(
            f"板块成分拉取失败 {len(failed)} 个（如 {failed[:3]}）——成分残缺，本轮不落库不记账"
        )
    return out


def dedup_picks_by_board(results: list[dict], sector_rank: dict[str, int]) -> list[dict]:
    """同票跨板去重：保留板优先级更高（rank 更小）的条目，其余次序稳定。"""
    best: dict[str, dict] = {}
    order: list[str] = []
    for row in results:
        symbol = str(row.get("code") or row.get("symbol") or "")
        if not symbol:
            continue
        cur = best.get(symbol)
        if cur is None:
            best[symbol] = row
            order.append(symbol)
        elif sector_rank.get(str(row.get("sector")), 9) < sector_rank.get(str(cur.get("sector")), 9):
            best[symbol] = row
    return [best[symbol] for symbol in order]


def require_verdict_date(td_iso: str, verdict: dict) -> None:
    """判词日期守卫（2026-09-10 钳日事故）：market_verdict.get_market_verdict
    内部 resolve_trade_date 非 force，指数备源先行窗内（个股日线已发布、tushare
    指数未发布）会返回上一日的判词——姿态闸拿昨日姿态闸今日票。日期不符即
    数据未就绪，抛错走链式重试，绝不降级出票。"""
    actual = str((verdict or {}).get("trade_date") or "")
    if actual != td_iso:
        raise ScanDataUnavailable(
            f"大盘判词日期不符（期望 {td_iso} 实得 {actual or '空'}）——"
            "判词仍停在上一交易日，本轮不落库不记账，指数发布后自动重试"
        )


# 影子轨票面前缀（2026-09-16 拍板A）：姿态闸冻结段照常出票但标「影子·」，
# 结算照常、主口径统计剔除（note 前缀分轨，同「旧规·」先例——risk_level
# 统计不读，分轨标记必须落 note 前缀）。
SHADOW_PREFIX = "影子·"
# 2026-12-08 进化审 Wave 3：#24（头牌·无门实验）与 #30（弱市·止跌吸筹）纳入强制影子轨单源，
# 堵死无门实验器混入 live 候选池与手工 POST 绕过影子轨
ALWAYS_SHADOW_SCREENER_IDS = {12, 17, 20, 22, 23, 24, 30}
DEFENSIVE_ONLY_SCREENER_IDS = {19}
# 2026-12-08 拍板（宪法 §2.3 显式白名单）：退潮/冻结段仅 #19 一进二·换手首板 与 #27 活口·该弱不弱
# 允许出 live 票，其余选股器在退潮期一律只攒 shadow 证据
RETREAT_LIVE_WHITELIST_IDS = {19, 27}


def _screener_posture(td_iso: str) -> str:
    """精确查询信号日当日市场姿态（2026-12-08 Wave 3：exact=True，绝不借用前日姿态）。"""
    from screener_regime_router import get_pulse_for_date

    try:
        posture, _phase = get_pulse_for_date(td_iso, exact=True)
        return posture
    except Exception:
        return ""


def _is_retreat_day(td_iso: str) -> bool:
    """精确查询信号日是否处于退潮期（仅看当日记录，缺档/异常保守返回 False 由其他闸兜底）。"""
    from screener_regime_router import get_pulse_for_date

    try:
        _posture, phase = get_pulse_for_date(td_iso, exact=True)
        return phase in ("退潮期", "retreat", "退潮")
    except Exception:
        return False


def shadow_note_for_screener(sid: int, td_iso: str, note: str) -> str:
    """Single ownership point for stats-only screener picks.

    - ALWAYS_SHADOW_SCREENER_IDS 永久影子轨；
    - #19 仅在当日确认为 defend 姿态时出 live，非 defend 或当日姿态未落库保守转 shadow；
    - 退潮期除显式白名单 RETREAT_LIVE_WHITELIST_IDS（#19/#27，2026-12-08 拍板）外一律转 shadow。
    """
    shadow = (
        sid in ALWAYS_SHADOW_SCREENER_IDS
        or (sid in DEFENSIVE_ONLY_SCREENER_IDS and _screener_posture(td_iso) != "defend")
        or (sid not in RETREAT_LIVE_WHITELIST_IDS and _is_retreat_day(td_iso))
    )
    if not shadow or note.startswith(SHADOW_PREFIX):
        return note
    return f"{SHADOW_PREFIX}{note}"


def _shadow_pick_params(sid: int, td_iso: str, params: tuple) -> tuple:
    values = list(params)
    if len(values) >= 5:
        values[4] = shadow_note_for_screener(sid, td_iso, str(values[4] or ""))
    return tuple(values)


def is_screener_retired(name_or_id) -> bool:
    """退役守卫（2026-09-16 拍板C）：archived=1 的器链上不再扫描。

    ensure_screener 的归档守卫只防「改参复活」，链上注册仍是主动调用的——
    #15 时代靠注释注册退役，本守卫把「DB 旗标停用」补成机制：复活=archived=0，
    无需改代码。参数为 screeners.id（int）。
    """
    with closing(get_conn()) as conn:
        try:
            row = conn.execute(
                "SELECT archived FROM screeners WHERE id=?", (int(name_or_id),)
            ).fetchone()
        except sqlite3.OperationalError:
            # 旧库/测试自建 schema 无 archived 列：无从判定归档即视为未归档
            return False
    return bool(row and int(row["archived"] or 0))


# ---------------- 情绪周期门控（2026-08-28 全线验收引入） ----------------

# 7~8月43个交易日实证：涨停<40家且无4板高度标杆 = 冰点/退潮（8-19 冰点38家、
# 1→2晋级率仅4%），追涨/接力/低吸类在这类日子全部负期望——直接拦截出票。
GATE_MIN_POOL = 40        # 宽度门：当日涨停家数
GATE_MIN_TOP_STREAK = 4   # 高度门：全市场最高连板数


def sentiment_gate_rule(pool_size: int, top_streak: int, *,
                        min_pool: int = GATE_MIN_POOL,
                        min_top_streak: int = GATE_MIN_TOP_STREAK) -> bool:
    """纯规则：宽度回暖（涨停≥min_pool）或有高度标杆（最高板≥min_top_streak）。"""
    return pool_size >= min_pool or top_streak >= min_top_streak


def sentiment_gate(td_iso: str) -> dict:
    """读当日涨停池终态算情绪门控。缺档自动补拉一次，数据缺失保守拦截。

    返回 {ok, pool_size, top_streak, reason}；#11/#12/#13 共用（#11 于
    2026-09-02 aa180a9 补齐家族统一口径，此前只有反弹阶段门控——历史上
    e82e37f 错标已挂、2026-09-01 核正又称从未挂，两代说法均已过时，以
    本句为准）；#15 已停用归档；
    #18 连板梯队同口径（其池子已在手，直接用 sentiment_gate_rule）。

    2026-09-08 外部审查 F4：数据缺失返回补 "unavailable": True——「缺数」与
    「门控不通过」分轨，前者由 sentiment_gate_retryable 抛错走链式重试，
    不再被记账成当日零票。
    """
    from limit_pool_details import load_pool, sync_archive_day

    try:
        pool = load_pool(td_iso, "up")
        if pool is None:
            sync_archive_day(td_iso.replace("-", ""))
            pool = load_pool(td_iso, "up")
        if pool is None:
            raise ScanDataUnavailable(f"涨停池缺失：{td_iso}")
    except Exception:
        logger.exception("sentiment_gate_pool_failed date=%s", td_iso)
        return {"ok": False, "unavailable": True, "pool_size": None, "top_streak": None,
                "reason": "涨停池数据缺失，保守拦截"}
    pool_size = len(pool)
    top_streak = max((int(s.get("streak") or 1) for s in pool), default=0)
    ok = sentiment_gate_rule(pool_size, top_streak)
    return {
        "ok": ok, "pool_size": pool_size, "top_streak": top_streak,
        "reason": "" if ok else
        f"涨停{pool_size}家<40且最高{top_streak}板<4，冰点/退潮不出票",
    }


def sentiment_gate_retryable(td_iso: str) -> dict:
    """sentiment_gate 的可重试口径：数据缺失抛 ScanDataUnavailable（链式重试），
    门控不通过返回 ok=False 由调用方正常拦截。"""
    gate = sentiment_gate(td_iso)
    if gate.get("unavailable"):
        raise ScanDataUnavailable(f"情绪门控数据缺失（{gate.get('reason')}），本轮不落库不记账")
    return gate
