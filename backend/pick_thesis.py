# -*- coding: utf-8 -*-
"""入选条件跟踪（2026-09-08 拍板「选股跟踪升级」块2一期：#13/#18/#22）。

设计原则（对齐仓库预注册文化）：
- 条件在入选时固定：阈值全部取自 pick note 里扫描时写死的数字（支撑价/连板数），
  判定逻辑不读盘后可变参数，杜绝「跌了再改解释」。
- 状态只服务观察：待验证/符合预期/走弱/条件失效/数据不足，不构成买卖指令。
- v1 口径：价格代理 + 连续入选（#22 资金持续）；二期再接逐日资金流（#22 五日
  净额）与涨停池晋级（#18），接口不变。

状态判定（一期）：
- #13 左侧企稳：支撑（note 支撑x.xx）逐日收盘守住=符合预期；任一日收盘跌破
  =条件失效（对应铁律「收盘破支撑弃」）；守住但累计≤-5%=走弱；无评估数据=数据不足。
- #18 连板梯队：T+1 大涨(≥+5%)=符合预期（晋级口径的代理）；累计≤-8%=条件失效
  （断板大阴）；首日≤-4% 或最深累计≤-5%=走弱；其余=待验证。
- #22 主力吸筹：同器后续批次再次入选=符合预期（资金持续的代理）；累计≤-5%
  =条件失效（近破位，对应「5日净额转负即弃」的价格侧）；≤-3%=走弱；其余=待验证。

v2（2026-10-02 全器通用化）：#13/#18 已退役后，专用评估器只剩 #22 在生效——
其余器的「条件状态」标签永不亮，器间可见性断层。新增**价格代理通用评估器**：
全部现役器无条件跟踪；无专用评估器的器走家族统一价格代理口径（破位线-5%
与前端 PICK_BREAK_PCT 同源、走弱-3%、最新累计≥0=符合预期），detail 带
「价格代理·」前缀明示口径；专用评估器（#22 资金持续代理）仍优先。
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from contextlib import closing
from zoneinfo import ZoneInfo

from db import ensure_columns, get_conn

logger = logging.getLogger(__name__)

# 属主按名字解析（2026-09-10 审查：硬编码 id 是孤儿约定，全仓库其余处均按名
# 找器）。双保险：screeners 表按名查（删行重建后 id 变也能追上），查不到回退
# 历史主键 id（id 永不改家族法，改名后由 id 兜底），两条路都断才会漏跟。
THESIS_SCREENER_NAMES = ("企稳·支撑低吸", "接力·连板晋级", "埋伏·资金吸筹")
_THESIS_FALLBACK_IDS = {"企稳·支撑低吸": 13, "接力·连板晋级": 18, "埋伏·资金吸筹": 22}
# 兼容导出（__main__ 巡检用）：名字 → 兜底 id
THESIS_SCREENERS = tuple(_THESIS_FALLBACK_IDS.values())

STATUS_ORDER = ("数据不足", "待验证", "符合预期", "走弱", "条件失效")

_RE_SUPPORT = re.compile(r"支撑([\d.]+)")


def _parse_support(note) -> float | None:
    """从 note 解析支撑价（防注入式改判，2026-10-30 审查 C6）。

    畸形数字（如「支撑9.9.9」）按无阈值处理：此前 float() 直接抛
    ValueError，被整函数 catch-all 吞掉后整器刷新静默中止（return 0，
    全部票状态冻结）。解析防御化 + 行级隔离后，单票坏 note 只跳过该票。"""
    m = _RE_SUPPORT.search(note or "")
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        logger.warning("thesis_support_malformed note=%r", str(note or "")[:80])
        return None


def thesis_screener_ids(conn) -> dict[int, str]:
    """{sid: name}——按名查 screeners 表，查不到的名字回退兜底 id 并告警。"""
    try:
        rows = {str(r["name"]): int(r["id"]) for r in conn.execute("SELECT id, name FROM screeners")}
    except Exception:
        rows = {}
    out: dict[int, str] = {}
    for name, fallback_id in _THESIS_FALLBACK_IDS.items():
        sid = rows.get(name)
        if sid is None:
            logger.warning("thesis_screener_by_name_miss name=%s fallback_id=%s", name, fallback_id)
            sid = fallback_id
        out[sid] = name
    return out


def is_thesis_screener(sid: int, conn) -> bool:
    try:
        return sid in thesis_screener_ids(conn)
    except Exception:
        return sid in _THESIS_FALLBACK_IDS.values()


def _parse_day_returns(row) -> list[float]:
    try:
        values = json.loads(row["day_returns"] or "[]")
        return [float(v) for v in values if v is not None]
    except (TypeError, ValueError):
        return []


def _eval_13(row, dr: list[float], support: float | None) -> tuple[str, str] | None:
    """企稳·支撑低吸：对照「冻结支撑价」逐日收盘判定。

    support 由调用方传入（pick_thesis_status.frozen_support 快照，首评取自
    note 后永不再读——2026-10-30 审查 C6：note 是调用方可改字段，此前每次
    刷新都从 note 重新解析，改个数字就能把已记录的条件失效翻成符合预期）。"""
    if support is None:
        return None
    entry = float(row["entry_close"] or 0)
    if not dr or not entry:
        return "数据不足", f"支撑{support:.2f}·等次日评估"
    worst = min(dr)
    for i, ret in enumerate(dr, start=1):
        close = entry * (1 + ret / 100.0)
        if close < support:
            return "条件失效", f"支撑{support:.2f}·第{i}天收盘{close:.2f}破位"
    if worst <= -5:
        return "走弱", f"支撑{support:.2f}守住·最深累计{worst:+.1f}%"
    return "符合预期", f"支撑{support:.2f}守住·最深累计{worst:+.1f}%"


def _eval_18(row, dr: list[float]) -> tuple[str, str] | None:
    if not dr:
        return "数据不足", "等次日晋级结果"
    first, worst = dr[0], min(dr)
    if worst <= -8:
        return "条件失效", f"最深累计{worst:+.1f}%（断板大阴区）"
    if first >= 5:
        return "符合预期", f"次日+{first:.1f}%（晋级口径代理）"
    if first <= -4 or worst <= -5:
        return "走弱", f"次日{first:+.1f}%·最深{worst:+.1f}%"
    return "待验证", f"次日{first:+.1f}%·横盘观察"


def _eval_22(row, dr: list[float], repicked: bool) -> tuple[str, str] | None:
    if not dr:
        return "数据不足", "埋伏观察·等资金/价格任一变化"
    worst = min(dr)
    if repicked:
        return "符合预期", "后续批次再次入选（资金持续代理）"
    if worst <= -5:
        return "条件失效", f"最深累计{worst:+.1f}%（价格侧近破位，铁律为5日净额转负）"
    if worst <= -3:
        return "走弱", f"最深累计{worst:+.1f}%"
    return "待验证", f"最深累计{worst:+.1f}%·资金未再确认"


def _eval_generic(row, dr: list[float]) -> tuple[str, str] | None:
    """价格代理通用评估器（v2）：无专用评估器的器用它补齐条件状态。

    口径与家族既有闸同源：破位线 -5%（前端 PICK_BREAK_PCT）、走弱 -3%、
    最新累计≥0=符合预期。detail 带「价格代理·」前缀明示它不是该器原生
    判据语义，只是入选后价格侧的统一观察（仅观察非指令）。"""
    del row
    if not dr:
        return "数据不足", "价格代理·等次日行情"
    worst = min(dr)
    latest = dr[-1]
    if worst <= -5:
        return "条件失效", f"价格代理·最深累计{worst:+.1f}%（破位线-5%）"
    if worst <= -3:
        return "走弱", f"价格代理·最深累计{worst:+.1f}%"
    if latest >= 0:
        return "符合预期", f"价格代理·累计{latest:+.1f}%·未触走弱线"
    return "待验证", f"价格代理·累计{latest:+.1f}%·观察"


_EVALUATORS_BY_NAME = {
    "企稳·支撑低吸": _eval_13,
    "接力·连板晋级": _eval_18,
    "埋伏·资金吸筹": _eval_22,
}


def _thesis_for_row(row, dr: list[float], repicked: bool, name: str) -> tuple[str, str] | None:
    if name == "埋伏·资金吸筹":
        return _eval_22(row, dr, repicked)
    evaluator = _EVALUATORS_BY_NAME.get(name)
    if evaluator is not None:
        return evaluator(row, dr)
    return _eval_generic(row, dr)


# 除权基准漂移缓存：{（symbol, pick_date): 是否漂移}
_drift_cache: dict[tuple[str, str], bool] = {}


def _basis_drifted(symbol: str, pick_date_iso: str) -> bool:
    """入选日以来是否发生过除权除息（adj_factor 首尾比）。

    #13 的支撑价写死在 note 里（扫描时 qfq 基准），评估 day_returns 基于最新
    因子 qfq——中间除权后两套基准不一致，重建收盘 vs 支撑的比较会假破位
    （2026-09-10 审查）。仅在判定「条件失效」时核查；查询失败按无漂移处理
    （宁缺勿断，不阻塞状态刷新）。"""
    key = (symbol, pick_date_iso)
    if key in _drift_cache:
        return _drift_cache[key]
    drifted = False
    try:
        import tushare_client as tc

        compact = pick_date_iso.replace("-", "")
        today = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d")
        suffix = "SZ" if symbol.startswith(("0", "3")) else "SH"
        df = tc.pro.adj_factor(
            ts_code=f"{symbol}.{suffix}", start_date=compact, end_date=today,
            fields="trade_date,adj_factor",
        )
        if df is not None and len(df) >= 2:
            ordered = df.sort_values("trade_date")
            first = float(ordered["adj_factor"].iloc[0])
            last = float(ordered["adj_factor"].iloc[-1])
            drifted = first > 0 and abs(last / first - 1) > 1e-3
    except Exception:
        logger.exception("thesis_basis_drift_check_failed symbol=%s pick_date=%s", symbol, pick_date_iso)
    _drift_cache[key] = drifted
    return drifted


def refresh_thesis_statuses(sid: int, conn) -> int:
    """重算某选股器全部未结算票的入选条件状态（upsert 进 pick_thesis_status）。

    v2（2026-10-02）：全部现役器无条件跟踪——专用评估器优先，无则价格代理。
    settled/unbuyable 票不跟踪（已了结）。

    2026-10-30 审查 C6 修复：
    - #13 支撑价改为「首评冻结」：pick_thesis_status.frozen_support 首次评估
      从 note 解析并落快照，此后每次刷新只读快照、不再读 note——note 是
      调用方可改字段，改数字不能翻转已记录判决（杜绝「跌了再改解释」）。
    - 行级异常隔离：单票坏 note/坏数据只跳过该票（try/continue），不再被
      整函数 catch-all 吞掉导致整器刷新静默中止（return 0 全部票冻结）。
    """
    try:
        names = thesis_screener_ids(conn)
        name = names.get(sid) or ""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS pick_thesis_status (
                screener_id INTEGER NOT NULL,
                pick_date   TEXT NOT NULL,
                symbol      TEXT NOT NULL,
                status      TEXT DEFAULT '',
                detail      TEXT DEFAULT '',
                updated_at  TEXT DEFAULT '',
                frozen_support REAL,
                PRIMARY KEY (screener_id, pick_date, symbol)
            )"""
        )
        # 旧库补列（ensure_columns 幂等）
        ensure_columns(conn, "pick_thesis_status", {"frozen_support": "REAL"})
        rows = conn.execute(
            "SELECT screener_id, pick_date, symbol, note, entry_close, day_returns "
            "FROM screener_picks WHERE screener_id=? AND settled=0 AND unbuyable=0",
            (sid,),
        ).fetchall()
        # #22 资金持续代理：同器更晚批次再次入选（按各自入选日比较，非全局截止）
        dates_by_symbol: dict[str, list[str]] = {}
        if name == "埋伏·资金吸筹":
            for r in conn.execute(
                "SELECT symbol, pick_date FROM screener_picks WHERE screener_id=?", (sid,),
            ):
                dates_by_symbol.setdefault(str(r["symbol"]), []).append(str(r["pick_date"]))
        updated = 0
        for row in rows:
            try:  # 行级隔离：单票异常只跳过该票，不中止整器刷新
                sym = str(row["symbol"])
                repicked = any(d > str(row["pick_date"]) for d in dates_by_symbol.get(sym, []))
                frozen_support = None
                if name == "企稳·支撑低吸":
                    prev = conn.execute(
                        """SELECT frozen_support FROM pick_thesis_status
                           WHERE screener_id=? AND pick_date=? AND symbol=?""",
                        (sid, row["pick_date"], row["symbol"]),
                    ).fetchone()
                    if prev is not None and prev["frozen_support"] is not None:
                        frozen_support = float(prev["frozen_support"])
                    else:
                        # 首评快照：此后永不再读 note
                        frozen_support = _parse_support(row["note"])
                    result = (
                        _eval_13(row, _parse_day_returns(row), frozen_support)
                        if frozen_support is not None
                        else None
                    )
                else:
                    result = _thesis_for_row(row, _parse_day_returns(row), repicked, name)
                if not result:
                    continue
                if result[0] == "条件失效" and name == "企稳·支撑低吸":
                    # 除权守卫：note 支撑价（扫描时 qfq）与评估序列（最新 qfq）基准
                    # 漂移时破位判定不可信，降级为数据不足而非误标条件失效
                    if _basis_drifted(sym, str(row["pick_date"])):
                        result = ("数据不足", f"除权基准漂移·支撑价与评估序列不同基准（原判：{result[1]}）")
                status, detail = result
                conn.execute(
                    """INSERT INTO pick_thesis_status(screener_id, pick_date, symbol, status, detail, frozen_support, updated_at)
                       VALUES(?,?,?,?,?,?,datetime('now','localtime'))
                       ON CONFLICT(screener_id, pick_date, symbol) DO UPDATE SET
                         status=excluded.status, detail=excluded.detail,
                         -- 2026-10-30 挑刺：升级前的老状态行 frozen_support 为
                         -- NULL，若冲突分支不回填快照，它会永远走「读 note 重解析」
                         -- 的老路（改 note 即改判）。COALESCE：已有快照保留（首评
                         -- 冻结语义），NULL 才落本次解析值。
                         frozen_support=COALESCE(pick_thesis_status.frozen_support, excluded.frozen_support),
                         updated_at=datetime('now','localtime')""",
                    (sid, row["pick_date"], row["symbol"], status, detail, frozen_support),
                )
                updated += 1
            except Exception:
                logger.exception("thesis_row_failed sid=%s symbol=%s", sid, row["symbol"])
                continue
        conn.commit()
        return updated
    except Exception:
        logger.exception("refresh_thesis_failed sid=%s", sid)
        return 0


def get_thesis_map(sid: int, conn) -> dict[str, dict]:
    """{symbol@date: {status, detail}} 供 picks 接口附带展示。"""
    try:
        return {
            f"{r['symbol']}@{r['pick_date']}": {"status": r["status"], "detail": r["detail"] or ""}
            for r in conn.execute(
                "SELECT symbol, pick_date, status, detail FROM pick_thesis_status WHERE screener_id=?",
                (sid,),
            )
        }
    except Exception:
        return {}


if __name__ == "__main__":
    with closing(get_conn()) as c:
        ids = thesis_screener_ids(c)
        print(f"thesis screeners: {ids}")
        for s in ids:
            print(f"#{s}: refreshed {refresh_thesis_statuses(s, c)}")
