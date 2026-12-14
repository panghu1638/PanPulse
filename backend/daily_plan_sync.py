# -*- coding: utf-8 -*-
"""跨日作战计划唯一真源 & Plan A/B1/B2/C 盘中应对路由引擎（2026-12-14 Shape B 拍板）。

设计边界（单一真源 · fail-closed · 零重算 · 宪法 §1/§2 对齐）：
1. 唯一 Owner：`reviews.db` 的 `daily_battle_plans` 表（不再在 OpenClaw 侧另存双写 `plan.json`）。
   OpenClaw 22:00 / 周日深度复盘产出 `battle_plan.md` + `leader_pool.md` 后，经确定性解析器
   （或结构化 JSON）写入本表；写入时自动合并工作台 `battle_plan` 试错目标方向与
   `#31 贴线·核心低吸`（含 MA5 防守位）/`#19 一进二` 精选。
2. 零盲区对照：盘中一次腾讯批量行情（三族稳源之一）拉齐全部 Plan A 观察股、#31/#19 精选
   与回避清单的实时开盘%/现价%/成交额，彻底消除「竞价未见」。
3. 四态应对路由（shadow 观察轨，永不绕过服务端 400 仓位硬闸）：
   - `plan_c`  系统破闸（判词防守 / 主力 L3-L4 / 炸板率 >35% / 跌停 ≥10 / 核按钮 ≥20%）→ 强制防守收缩
   - `plan_b2` 核心证伪（总龙头或核心前排低开证伪）→ 作废对应分支、降档切新共振
   - `plan_b1` 一致堵死（Plan A 核心多数一字买不到但接力未死）→ 换身位承接 + 工作台试错主线 + #31 守 MA5
   - `plan_a`  按计划执行（核心可交易且环境平稳）
4. 硬回避下发：输出 `avoid_codes`（battle_plan 回避清单 ∪ leader_pool 图形破坏组/转弱低分票），
   供 OpenClaw `snapshot.py` 09:25 `quant_candidates` 与 10:30/14:00 `ridable_by_direction` 硬过滤。
5. 纯只读查询：`build_daily_plan_sync` 默认 `persist_shadow=False`，严禁 GET 请求污染台账。
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

from db import get_conn

logger = logging.getLogger(__name__)
CN_TZ = ZoneInfo("Asia/Shanghai")

_CODE_RE = re.compile(r"(?<!\d)(\d{6})(?!\d)")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MA5_DEFENSE_RE = re.compile(r"MA5(?:\([^)]*\))?防守\s*(\d+(?:\.\d+)?)")

# Plan C 硬防守阈值（与 intraday_verdict / snapshot.py 口径一致）
PLAN_C_BROKEN_RATE = 0.35
PLAN_C_LIMIT_DOWN = 10
PLAN_C_NUKE_RATE_PCT = 20.0

_ENSURED_DBS: set[str] = set()


def _db_identity(conn) -> str:
    try:
        row = conn.execute("PRAGMA database_list").fetchone()
        if row:
            path = str(row[2] or "").strip()
            if path:
                return path
    except Exception:
        pass
    return ""


def ensure_tables(conn=None) -> None:
    """兜底懒建表（按库文件路径去重，避免只读 GET 每次轮询执行 DDL 抢写锁）。"""
    own = conn is None
    c = get_conn() if own else conn
    try:
        ident = _db_identity(c)
        if ident and ident in _ENSURED_DBS:
            return
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS daily_battle_plans (
                plan_date         TEXT PRIMARY KEY,
                target_trade_date TEXT NOT NULL DEFAULT '',
                source_label      TEXT NOT NULL DEFAULT '',
                plan_json         TEXT NOT NULL DEFAULT '{}',
                raw_battle_md     TEXT NOT NULL DEFAULT '',
                updated_at        TEXT NOT NULL DEFAULT (datetime('now','localtime'))
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS daily_plan_route_ledger (
                trade_date        TEXT NOT NULL,
                moment            TEXT NOT NULL,
                plan_date         TEXT NOT NULL DEFAULT '',
                route_code        TEXT NOT NULL,
                one_word_count    INTEGER NOT NULL DEFAULT 0,
                invalidated_count INTEGER NOT NULL DEFAULT 0,
                triggered_count   INTEGER NOT NULL DEFAULT 0,
                avoid_blocked     INTEGER NOT NULL DEFAULT 0,
                snapshot_json     TEXT NOT NULL DEFAULT '{}',
                recorded_at       TEXT NOT NULL DEFAULT (datetime('now','localtime')),
                PRIMARY KEY (trade_date, moment)
            )
            """
        )
        if own:
            c.commit()
        if ident:
            _ENSURED_DBS.add(ident)
    finally:
        if own:
            c.close()


def _now_cn(now: datetime | None = None) -> datetime:
    val = now or datetime.now(CN_TZ)
    return val if val.tzinfo else val.replace(tzinfo=CN_TZ)


def _norm_code(raw: str | None) -> str:
    s = str(raw or "").strip().upper()
    if "." in s:
        s = s.split(".", 1)[0]
    m = _CODE_RE.search(s)
    return m.group(1) if m else ""


def _norm_name(name: str) -> str:
    """统一全角 A/Ａ 与空白，提升中文股名匹配稳定性。"""
    s = str(name or "").strip()
    s = s.replace("Ａ", "A").replace("Ｂ", "B").replace("＊", "*")
    s = re.sub(r"\s+", "", s)
    return s


def _limit_up_threshold(code: str) -> float:
    if code.startswith(("30", "68")):
        return 19.6
    if code.startswith(("8", "4", "92")):
        return 29.4
    return 9.7


def _is_a_share_code(code: str) -> bool:
    return len(code) == 6 and code.isdigit() and code.startswith(("00", "30", "60", "68", "8", "4", "92"))


def _build_name_code_map(conn) -> dict[str, str]:
    """从本地库多张存量表构建「规范化股名 → 6 位代码」映射（零网络依赖）。"""
    mapping: dict[str, str] = {}
    queries = (
        "SELECT name, symbol FROM screener_picks WHERE name != '' AND symbol != '' ORDER BY id DESC LIMIT 4000",
        "SELECT name, code FROM watchlist_stocks WHERE name != '' AND code != ''",
        "SELECT name, ts_code FROM dragon_tiger_stocks WHERE name != '' AND ts_code != '' ORDER BY rowid DESC LIMIT 4000",
        "SELECT name, ts_code FROM radar_signals WHERE instrument_type='stock' AND name != '' AND ts_code != '' ORDER BY rowid DESC LIMIT 4000",
    )
    for sql in queries:
        try:
            for row in conn.execute(sql):
                nm = _norm_name(row[0])
                cd = _norm_code(row[1])
                if nm and cd and nm not in mapping:
                    mapping[nm] = cd
        except Exception:
            continue
    # 补全 market_limit_pool_details（每行一条单股 JSON 字典，或兼容数组包装）
    try:
        rows = conn.execute(
            "SELECT payload FROM market_limit_pool_details ORDER BY trade_date DESC LIMIT 1500"
        ).fetchall()
        for r in rows:
            try:
                parsed_row = json.loads(r[0] or "{}")
            except Exception:
                continue
            if isinstance(parsed_row, dict) and (parsed_row.get("name") or parsed_row.get("stock_name")):
                items = [parsed_row]
            elif isinstance(parsed_row, dict):
                items = parsed_row.get("stocks") or parsed_row.get("items") or []
            elif isinstance(parsed_row, list):
                items = parsed_row
            else:
                items = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                nm = _norm_name(item.get("name") or item.get("stock_name") or "")
                cd = _norm_code(item.get("symbol") or item.get("code") or item.get("ts_code") or "")
                if nm and cd and nm not in mapping:
                    mapping[nm] = cd
    except Exception:
        pass
    return mapping


def _split_cn_stock_tokens(raw_text: str) -> list[tuple[str, str]]:
    """切分「股票A（说明）、股票B/股票C（说明）」→ [(名称, 括号说明), ...]。"""
    # 先保护括号内部不被顿号/斜杠误切
    tokens: list[str] = []
    buf: list[str] = []
    depth = 0
    for ch in raw_text:
        if ch in "（(":
            depth += 1
            buf.append(ch)
        elif ch in "）)":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif depth == 0 and ch in "、,，;；/":
            part = "".join(buf).strip()
            if part:
                tokens.append(part)
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        tokens.append(tail)

    results: list[tuple[str, str]] = []
    for tok in tokens:
        tok = tok.strip().strip("。. ")
        if not tok:
            continue
        m = re.match(r"^([^（(]+?)(?:[（(]([^）)]*)[）)])?$", tok)
        if not m:
            continue
        name_part = m.group(1).strip()
        note_part = (m.group(2) or "").strip()
        # 剔除前缀词（如 "回避清单："、"核心标的："、"图形破坏组："）
        if "：" in name_part:
            name_part = name_part.rsplit("：", 1)[-1].strip()
        if "=" in name_part:
            name_part = name_part.rsplit("=", 1)[-1].strip()
        # 跳过明显非股名长句
        if not name_part or len(name_part) > 12:
            continue
        results.append((name_part, note_part))
    return results


def parse_openclaw_battle_files(
    battle_md: str,
    leader_md: str = "",
    *,
    plan_date: str = "",
    target_trade_date: str = "",
    name_code_map: dict[str, str] | None = None,
) -> dict:
    """确定性解析 OpenClaw 产出的 battle_plan.md + leader_pool.md 为结构化作战计划。

    兼容两套既有模板格式：
    - 周日深度复盘版（编号列表 `1. 西安饮食（000721）｜...`）
    - 工作日晚间复盘版（Markdown 表格 `| 1 | 000721 西安饮食 | ... |`）
    """
    nc_map = dict(name_code_map or {})
    battle_text = str(battle_md or "")
    leader_text = str(leader_md or "")

    # 1. 解析元信息（plan_date / target_trade_date / source_label）
    inferred_plan_date = plan_date
    if not inferred_plan_date:
        m = re.search(r"#\s*作战计划[｜|]\s*(\d{4}-\d{2}-\d{2})", battle_text)
        if m:
            inferred_plan_date = m.group(1)
    inferred_target = target_trade_date
    if not inferred_target:
        m = re.search(r"适用交易日[：:]\s*(?:周[一二三四五六日天]\s*)?(\d{4}-\d{2}-\d{2})", battle_text)
        if m:
            inferred_target = m.group(1)
    source_label = "OpenClaw 晚间复盘"
    m_lbl = re.search(r"#\s*作战计划[｜|][^（(]*[（(]([^）)]+)[）)]", battle_text)
    if m_lbl:
        source_label = m_lbl.group(1).strip()

    # 2. 解析明日三方向 + 风险信号
    directions: list[str] = []
    risk_signals: list[str] = []
    core_names: list[str] = []
    for line in battle_text.splitlines():
        s = line.strip()
        m_dir = re.match(r"^[-·•*]\s*方向[一二三123][：:]\s*(.+)$", s)
        if m_dir:
            directions.append(m_dir.group(1).strip().rstrip("；;。"))
            continue
        m_core = re.match(r"^[-·•*]\s*核心标的[：:]\s*(.+)$", s)
        if m_core:
            for nm, _ in _split_cn_stock_tokens(m_core.group(1)):
                core_names.append(nm)
            continue
        m_risk = re.match(r"^[-·•*]\s*风险信号[：:]\s*(.+)$", s)
        if m_risk:
            risk_signals.append(m_risk.group(1).strip())

    # 3. 先从 leader_pool 表格抓所有「代码 ↔ 名称」及「关键支撑 / 转弱 / 图形破坏 / 回避」
    support_by_name: dict[str, float] = {}
    avoid_map: dict[str, dict] = {}  # key = code or norm_name

    def _register_avoid(name: str, code: str, reason: str, source: str) -> None:
        clean_name = str(name or "").strip()
        if not clean_name:
            return
        resolved = _norm_code(code) or nc_map.get(_norm_name(clean_name), "")
        key = resolved or _norm_name(clean_name)
        if key in avoid_map:
            if reason and reason not in avoid_map[key]["reason"]:
                avoid_map[key]["reason"] = f"{avoid_map[key]['reason']}；{reason}"
            if resolved and not avoid_map[key]["code"]:
                avoid_map[key]["code"] = resolved
            return
        avoid_map[key] = {
            "code": resolved,
            "name": clean_name,
            "reason": reason or "计划回避",
            "source": source,
        }

    # leader_pool 核心表：| 代码 | 名称 | 入选 | 15日涨幅% | 今收涨幅% | 图形判断 | 关键支撑 | 接力结论 |
    for line in leader_text.splitlines():
        s = line.strip()
        if not s.startswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if len(cells) >= 8 and _is_a_share_code(_norm_code(cells[0])):
            cd = _norm_code(cells[0])
            nm = cells[1].strip()
            nc_map.setdefault(_norm_name(nm), cd)
            shape = cells[5]
            sup_m = re.search(r"(\d+(?:\.\d+)?)", cells[6])
            if sup_m:
                support_by_name[_norm_name(nm)] = float(sup_m.group(1))
            verdict_txt = cells[7]
            if any(k in shape or k in verdict_txt for k in ("转弱", "破坏", "回避")):
                _register_avoid(nm, cd, f"趋势池{shape}（{verdict_txt}）", "leader_pool_table")
        elif len(cells) >= 3 and re.fullmatch(r"\d+(?:\.\d+)?", cells[1]):
            # 十维评分汇总表：| 名称 | 总分 | 结论 |（仅结论本身含「回避/破坏」才记，避免同分合并行误伤）
            score = float(cells[1])
            verdict_txt = cells[2]
            if "回避" in verdict_txt or "图形破坏" in verdict_txt:
                for nm, _ in _split_cn_stock_tokens(cells[0]):
                    _register_avoid(nm, "", f"趋势池评分{int(score)}分·{verdict_txt}", "leader_pool_score")

    # leader_pool 图形破坏组独立段落（须以「图形破坏组」起头并带冒号，避免误扫末尾总结句里的重点候选）
    for line in leader_text.splitlines():
        s = line.strip()
        m_broken = re.match(r"^(?:\*\*|[-·•*]\s*)?图形破坏组[^：:]*[：:]\s*\**\s*(.+)$", s)
        if m_broken:
            first_sent = m_broken.group(1).split("。", 1)[0]
            for nm, note in _split_cn_stock_tokens(first_sent):
                _register_avoid(nm, "", f"图形破坏组回避{('·' + note) if note else ''}", "leader_pool_broken")

    # battle_plan 回避清单独立项
    for line in battle_text.splitlines():
        s = line.strip()
        m_av = re.match(r"^(?:[-·•*]\s*)?(?:\*\*)?回避清单[：:]\s*\**\s*(.+)$", s)
        if m_av:
            body = m_av.group(1).split("。", 1)[0]
            for nm, note in _split_cn_stock_tokens(body):
                _register_avoid(nm, "", f"作战计划回避{('·' + note) if note else ''}", "battle_plan_avoid")

    # 4. 解析重点观察清单（Plan A 标的）
    watch_stocks: list[dict] = []
    seen_watch: set[str] = set()
    in_watch_section = False
    for line in battle_text.splitlines():
        s = line.strip()
        if "重点观察清单" in s:
            in_watch_section = True
            continue
        if in_watch_section and (
            s.startswith("**②")
            or s.startswith("②")
            or s.startswith("## ")
            or "接力备选" in s
        ):
            in_watch_section = False
            continue
        if not in_watch_section or not s:
            continue

        # 格式 A：编号行 `1. 西安饮食（000721）｜题材｜5板｜逻辑｜观察理由`
        m_num = re.match(r"^(\d+)[\.、]\s*(.+)$", s)
        if m_num:
            prio = int(m_num.group(1))
            parts = [p.strip() for p in re.split(r"[｜|]", m_num.group(2)) if p.strip()]
            head = parts[0] if parts else ""
            cd = _norm_code(head)
            nm = re.sub(r"[（(]\s*\d{6}\s*[）)]", "", head).strip()
            nm = re.sub(r"\b\d{6}\b", "", nm).strip()
            if not cd:
                cd = nc_map.get(_norm_name(nm), "")
            elif nm:
                nc_map.setdefault(_norm_name(nm), cd)
            theme = parts[1] if len(parts) > 1 else ""
            streak_txt = parts[2] if len(parts) > 2 else ""
            reason = "｜".join(parts[3:]) if len(parts) > 3 else ""
            key = cd or _norm_name(nm)
            if nm and key not in seen_watch:
                seen_watch.add(key)
                watch_stocks.append({
                    "priority": prio,
                    "code": cd,
                    "name": nm,
                    "theme": theme,
                    "prev_streak": streak_txt,
                    "reason": reason,
                    "is_core": prio <= 3 or any(_norm_name(nm) == _norm_name(c) for c in core_names),
                    "support_price": support_by_name.get(_norm_name(nm)),
                })
            continue

        # 格式 B：表格行 `| 1 | 000721 西安饮食 | 题材 | 5板 | 核心逻辑 | 观察理由 |`
        if s.startswith("|"):
            cells = [c.strip() for c in s.strip("|").split("|")]
            if len(cells) >= 6 and cells[0].isdigit():
                prio = int(cells[0])
                cd = _norm_code(cells[1])
                nm = re.sub(r"\b\d{6}\b", "", cells[1]).strip()
                if not cd:
                    cd = nc_map.get(_norm_name(nm), "")
                elif nm:
                    nc_map.setdefault(_norm_name(nm), cd)
                key = cd or _norm_name(nm)
                if nm and key not in seen_watch:
                    seen_watch.add(key)
                    watch_stocks.append({
                        "priority": prio,
                        "code": cd,
                        "name": nm,
                        "theme": cells[2],
                        "prev_streak": cells[3],
                        "reason": f"{cells[4]}｜{cells[5]}".strip("｜"),
                        "is_core": prio <= 3 or any(_norm_name(nm) == _norm_name(c) for c in core_names),
                        "support_price": support_by_name.get(_norm_name(nm)),
                    })

    # 5. 解析触发条件段落（匹配具体个股的高开区间与证伪条件）
    trigger_block_lines: list[str] = []
    in_trigger = False
    for line in battle_text.splitlines():
        s = line.strip()
        if "触发条件" in s and ("③" in s or "**" in s):
            in_trigger = True
            continue
        if in_trigger and (s.startswith("**④") or s.startswith("④") or "风险信号" in s or "回避清单" in s):
            in_trigger = False
            continue
        if in_trigger and s:
            trigger_block_lines.append(s)
    trigger_text = "\n".join(trigger_block_lines)

    for st in watch_stocks:
        nm = st["name"]
        # 在触发文本里找提到该股的句子
        sentences = [seg.strip() for seg in re.split(r"[。；;\n]", trigger_text) if nm in seg or _norm_name(nm) in _norm_name(seg)]
        if sentences:
            st["trigger_text"] = "；".join(sentences[:2])
        else:
            st["trigger_text"] = ""
        # 提取高开下限/上限（如 高开0~3%、高开2%~5%、高开3%以内、高开3%以上）
        st["open_min_pct"] = None
        st["open_max_pct"] = None
        st["reject_open_below_pct"] = 0.0 if ("板" in st.get("prev_streak", "") or "高开" in st["trigger_text"]) else -2.0
        t_txt = st["trigger_text"]
        m_rng = re.search(r"高开\s*(\d+(?:\.\d+)?)%?\s*[~～\-至到]\s*(\d+(?:\.\d+)?)%", t_txt)
        if m_rng:
            st["open_min_pct"] = float(m_rng.group(1))
            st["open_max_pct"] = float(m_rng.group(2))
        else:
            m_in = re.search(r"高开\s*(\d+(?:\.\d+)?)%\s*以内", t_txt)
            if m_in:
                st["open_min_pct"] = 0.0
                st["open_max_pct"] = float(m_in.group(1))
            else:
                m_ge = re.search(r"高开\s*(\d+(?:\.\d+)?)%\s*以上", t_txt)
                if m_ge:
                    st["open_min_pct"] = float(m_ge.group(1))
                    st["open_max_pct"] = 9.0
        # 显式低开翻绿/低开超X%证伪
        if "低开翻绿" in t_txt or "高开" in t_txt:
            st["reject_open_below_pct"] = 0.0
        m_low = re.search(r"低开超?\s*(\d+(?:\.\d+)?)%", t_txt)
        if m_low and "低开翻绿" not in t_txt and "高开" not in t_txt:
            st["reject_open_below_pct"] = -float(m_low.group(1))

    # 排序 avoid_list，把有 6 位代码的排前面
    avoid_list = sorted(avoid_map.values(), key=lambda x: (0 if x["code"] else 1, x["code"], x["name"]))

    return {
        "plan_date": inferred_plan_date,
        "target_trade_date": inferred_target,
        "source_label": source_label,
        "plan_a": {
            "directions": directions,
            "core_names": core_names,
            "stocks": watch_stocks,
            "risk_signals": risk_signals,
        },
        "avoid_list": avoid_list,
    }


def _resolve_effective_plan_trade_date(conn, plan_date: str) -> str:
    """将周日/节假日 plan_date 对齐到不晚于 plan_date 的最近已落库交易日（如周日 12-13 → 周五 12-11）。"""
    for sql in (
        "SELECT MAX(trade_date) FROM market_pulse_history WHERE trade_date <= ?",
        "SELECT MAX(pick_date) FROM screener_picks WHERE pick_date <= ?",
    ):
        try:
            row = conn.execute(sql, (plan_date,)).fetchone()
            if row and row[0]:
                return str(row[0])
        except Exception:
            continue
    return plan_date


def _load_gpgzt_evening_context(conn, plan_date: str, *, prefer_local_http: bool = False) -> dict:
    """合并工作台盘后单源数据：battle_plan 试错方向 + #31 贴线低吸(含MA5) + #19 一进二。

    兼容周日深度复盘（plan_date 为周日时自动解析至最近收盘交易日 <= plan_date）。
    """
    eff_date = _resolve_effective_plan_trade_date(conn, plan_date)
    battle_targets: list[dict] = []
    market_meta: dict = {}
    try:
        bp = None
        if prefer_local_http:
            try:
                import urllib.request

                with urllib.request.urlopen(
                    f"http://127.0.0.1:8000/api/stocks/market/battle-plan?date={eff_date}",
                    timeout=3,
                ) as resp:
                    bp = json.loads(resp.read().decode("utf-8"))
            except Exception:
                bp = None
        if bp is None:
            import battle_plan as bp_mod

            bp = bp_mod.get_battle_plan(eff_date)
        bp_td = str((bp or {}).get("trade_date") or "")
        if isinstance(bp, dict) and bp_td and bp_td <= plan_date:
            eff_date = bp_td
            market_meta = {
                "trade_date": bp_td,
                "posture": bp.get("market", {}).get("posture") or "",
                "posture_class": bp.get("market", {}).get("posture_class") or "",
                "phase_label": bp.get("market", {}).get("phase_label") or "",
                "title": bp.get("market", {}).get("title") or "",
                "regime_phase": bp.get("market", {}).get("regime_phase") or "",
                "mainline_count": int(bp.get("mainline_count") or 0),
            }
            for t in bp.get("targets") or []:
                battle_targets.append({
                    "sector": str(t.get("sector") or ""),
                    "board_code": str(t.get("board_code") or ""),
                    "exec_tier_label": str(t.get("exec_tier_label") or ""),
                    "decision_label": str(t.get("decision_label") or ""),
                    "direct_score": t.get("direct_score"),
                })
    except Exception:
        logger.warning("daily_plan_sync_battle_plan_merge_failed date=%s eff=%s", plan_date, eff_date, exc_info=True)

    # 读取 #31 贴线·核心低吸 与 #19 一进二·换手首板（按 eff_date，兼容周日复盘）
    ma5_picks: list[dict] = []
    relay_picks: list[dict] = []
    try:
        sc_rows = conn.execute(
            "SELECT id, name FROM screeners WHERE name IN ('贴线·核心低吸', '一进二·换手首板')"
        ).fetchall()
        id_by_name = {str(r["name"]): int(r["id"]) for r in sc_rows}
        if "贴线·核心低吸" in id_by_name:
            rows = conn.execute(
                "SELECT symbol, name, sector, entry_close, note, risk_level "
                "FROM screener_picks WHERE screener_id=? AND pick_date=? ORDER BY id ASC",
                (id_by_name["贴线·核心低吸"], eff_date),
            ).fetchall()
            for r in rows:
                note = str(r["note"] or "")
                m_ma5 = _MA5_DEFENSE_RE.search(note)
                ma5_val = float(m_ma5.group(1)) if m_ma5 else None
                ma5_picks.append({
                    "code": _norm_code(r["symbol"]),
                    "name": str(r["name"] or ""),
                    "sector": str(r["sector"] or ""),
                    "entry_close": float(r["entry_close"]) if r["entry_close"] is not None else None,
                    "ma5_defense": ma5_val,
                    "risk_level": str(r["risk_level"] or ""),
                })
        if "一进二·换手首板" in id_by_name:
            rows = conn.execute(
                "SELECT symbol, name, sector, entry_close, note "
                "FROM screener_picks WHERE screener_id=? AND pick_date=? ORDER BY id ASC",
                (id_by_name["一进二·换手首板"], eff_date),
            ).fetchall()
            for r in rows:
                relay_picks.append({
                    "code": _norm_code(r["symbol"]),
                    "name": str(r["name"] or ""),
                    "sector": str(r["sector"] or ""),
                    "entry_close": float(r["entry_close"]) if r["entry_close"] is not None else None,
                    "note": str(r["note"] or "")[:120],
                })
    except Exception:
        logger.warning("daily_plan_sync_screeners_merge_failed date=%s eff=%s", plan_date, eff_date, exc_info=True)

    return {
        "effective_trade_date": eff_date,
        "market_meta": market_meta,
        "battle_targets": battle_targets,
        "screener_ma5_picks": ma5_picks,
        "screener_relay_picks": relay_picks,
    }


def save_daily_plan(
    payload: dict,
    *,
    conn_factory: Callable = get_conn,
    merge_gpgzt: bool = True,
    prefer_local_http: bool = False,
) -> dict:
    """持久化跨日作战计划至唯一真源 `daily_battle_plans`。

    支持两种输入：
    1. 传 `battle_md`（+ 可选 `leader_md`）：服务端确定性解析并补齐代码；
    2. 传结构化 `plan_a` / `avoid_list`：校验并规范化后入库。
    两者均自动合并工作台当晚 `battle-plan` 试错方向与 `#31/#19` 精选。
    """
    if not isinstance(payload, dict):
        raise ValueError("请求体须为 JSON 对象")

    with closing(conn_factory()) as conn:
        ensure_tables(conn)
        nc_map = _build_name_code_map(conn)

        battle_md = str(payload.get("battle_md") or "")
        leader_md = str(payload.get("leader_md") or "")
        explicit_plan_date = str(payload.get("plan_date") or "").strip()
        explicit_target = str(payload.get("target_trade_date") or "").strip()

        if battle_md.strip():
            parsed = parse_openclaw_battle_files(
                battle_md,
                leader_md,
                plan_date=explicit_plan_date,
                target_trade_date=explicit_target,
                name_code_map=nc_map,
            )
            plan_date = explicit_plan_date or parsed["plan_date"]
            target_trade_date = explicit_target or parsed["target_trade_date"]
            source_label = str(payload.get("source_label") or parsed["source_label"] or "OpenClaw 复盘")
            plan_a = payload.get("plan_a") if isinstance(payload.get("plan_a"), dict) else parsed["plan_a"]
            avoid_list = payload.get("avoid_list") if isinstance(payload.get("avoid_list"), list) else parsed["avoid_list"]
        else:
            plan_date = explicit_plan_date
            target_trade_date = explicit_target
            source_label = str(payload.get("source_label") or "结构化作战计划")
            plan_a = payload.get("plan_a") if isinstance(payload.get("plan_a"), dict) else {}
            avoid_list = payload.get("avoid_list") if isinstance(payload.get("avoid_list"), list) else []

        if not _DATE_RE.match(plan_date):
            raise ValueError(f"plan_date 须为 YYYY-MM-DD，收到: {plan_date!r}")
        if target_trade_date and not _DATE_RE.match(target_trade_date):
            raise ValueError(f"target_trade_date 须为 YYYY-MM-DD，收到: {target_trade_date!r}")

        # 归一化股票代码（避免漏码）
        norm_stocks: list[dict] = []
        for idx, st in enumerate(plan_a.get("stocks") or [], start=1):
            if not isinstance(st, dict):
                continue
            nm = str(st.get("name") or "").strip()
            cd = _norm_code(st.get("code")) or nc_map.get(_norm_name(nm), "")
            if not nm and not cd:
                continue
            norm_stocks.append({
                "priority": int(st.get("priority") or idx),
                "code": cd,
                "name": nm or cd,
                "theme": str(st.get("theme") or ""),
                "prev_streak": str(st.get("prev_streak") or ""),
                "reason": str(st.get("reason") or ""),
                "is_core": bool(st.get("is_core", idx <= 3)),
                "support_price": float(st["support_price"]) if st.get("support_price") is not None else None,
                "trigger_text": str(st.get("trigger_text") or ""),
                "open_min_pct": float(st["open_min_pct"]) if st.get("open_min_pct") is not None else None,
                "open_max_pct": float(st["open_max_pct"]) if st.get("open_max_pct") is not None else None,
                "reject_open_below_pct": float(st["reject_open_below_pct"]) if st.get("reject_open_below_pct") is not None else 0.0,
            })

        norm_avoid: list[dict] = []
        seen_avoid: set[str] = set()
        for av in avoid_list:
            if not isinstance(av, dict):
                continue
            nm = str(av.get("name") or "").strip()
            cd = _norm_code(av.get("code")) or nc_map.get(_norm_name(nm), "")
            key = cd or _norm_name(nm)
            if not key or key in seen_avoid:
                continue
            seen_avoid.add(key)
            norm_avoid.append({
                "code": cd,
                "name": nm or cd,
                "reason": str(av.get("reason") or "计划回避"),
                "source": str(av.get("source") or "plan"),
            })

        merged_gpgzt = (
            _load_gpgzt_evening_context(conn, plan_date, prefer_local_http=prefer_local_http)
            if merge_gpgzt
            else {
                "market_meta": {},
                "battle_targets": [],
                "screener_ma5_picks": [],
                "screener_relay_picks": [],
            }
        )

        stored = {
            "plan_date": plan_date,
            "target_trade_date": target_trade_date,
            "source_label": source_label,
            "plan_a": {
                "directions": [str(d) for d in (plan_a.get("directions") or [])],
                "core_names": [str(c) for c in (plan_a.get("core_names") or [])],
                "stocks": norm_stocks,
                "risk_signals": [str(r) for r in (plan_a.get("risk_signals") or [])],
            },
            "avoid_list": norm_avoid,
            "merged_gpgzt": merged_gpgzt,
        }
        now_str = _now_cn().strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            """
            INSERT INTO daily_battle_plans (plan_date, target_trade_date, source_label, plan_json, raw_battle_md, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(plan_date) DO UPDATE SET
                target_trade_date=excluded.target_trade_date,
                source_label=excluded.source_label,
                plan_json=excluded.plan_json,
                raw_battle_md=excluded.raw_battle_md,
                updated_at=excluded.updated_at
            """,
            (
                plan_date,
                target_trade_date,
                source_label,
                json.dumps(stored, ensure_ascii=False),
                battle_md[:24000],
                now_str,
            ),
        )
        conn.commit()

    return {
        "ok": True,
        "plan_date": plan_date,
        "target_trade_date": target_trade_date,
        "source_label": source_label,
        "plan_a_count": len(norm_stocks),
        "plan_a_coded_count": sum(1 for s in norm_stocks if s["code"]),
        "avoid_count": len(norm_avoid),
        "avoid_coded_count": sum(1 for a in norm_avoid if a["code"]),
        "gpgzt_battle_targets": len(merged_gpgzt.get("battle_targets") or []),
        "screener_ma5_count": len(merged_gpgzt.get("screener_ma5_picks") or []),
        "screener_relay_count": len(merged_gpgzt.get("screener_relay_picks") or []),
        "updated_at": now_str,
    }


def _fetch_live_quotes_tencent(codes: list[str]) -> dict[str, dict]:
    """腾讯 qt.gtimg.cn 批量行情（三族稳源之一），返回 code → {price, open, prev_close, pct_chg, open_pct, amount_yi, name}。"""
    clean_codes = sorted({c for c in codes if _is_a_share_code(c)})
    if not clean_codes:
        return {}
    import urllib.request

    def _num(v: str) -> float | None:
        try:
            s = str(v).strip()
            return float(s) if s and s != "-" else None
        except ValueError:
            return None

    out: dict[str, dict] = {}
    for i in range(0, len(clean_codes), 60):
        chunk = clean_codes[i:i + 60]
        secids = ",".join(
            f"bj{c}" if c.startswith(("8", "4", "92")) else (f"sh{c}" if c.startswith("6") else f"sz{c}")
            for c in chunk
        )
        req = urllib.request.Request(
            f"https://qt.gtimg.cn/q={secids}",
            headers={"User-Agent": "Mozilla/5.0"},
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw = resp.read().decode("gbk", errors="replace")
        for line in raw.split(";"):
            line = line.strip()
            if not line or '="' not in line:
                continue
            body = line.split('="', 1)[1].rstrip('"')
            f = body.split("~")
            if len(f) < 38 or not f[2]:
                continue
            code = str(f[2]).strip()
            price = _num(f[3])
            prev_close = _num(f[4])
            open_px = _num(f[5])
            pct_chg = _num(f[32])
            amt_wan = _num(f[37])
            open_pct = (
                round((open_px - prev_close) / prev_close * 100.0, 2)
                if (open_px is not None and prev_close and prev_close > 0)
                else None
            )
            out[code] = {
                "code": code,
                "name": str(f[1] or "").strip(),
                "price": price,
                "prev_close": prev_close,
                "open": open_px,
                "open_pct": open_pct,
                "pct_chg": round(pct_chg, 2) if pct_chg is not None else None,
                "amount_yi": round(amt_wan / 10000.0, 2) if amt_wan is not None else None,
            }
    return out


def _classify_plan_a_stock(stock: dict, quote: dict | None) -> dict:
    """单票机械判态：一字买不到 / 可跟踪承接 / 竞价或盘中证伪 / 待确认 / 行情缺档。"""
    code = stock.get("code") or ""
    if not quote or quote.get("price") is None:
        return {
            **stock,
            "price": None,
            "open_pct": None,
            "now_pct": None,
            "amount_yi": None,
            "state": "quote_missing",
            "state_label": "行情缺档",
            "state_note": "未获取到实时行情（fail-closed）",
        }

    price = quote.get("price")
    open_pct = quote.get("open_pct")
    now_pct = quote.get("pct_chg")
    amount_yi = quote.get("amount_yi")
    lu_thresh = _limit_up_threshold(code)
    reject_below = stock.get("reject_open_below_pct")
    if reject_below is None:
        reject_below = 0.0
    support = stock.get("support_price")
    open_min = stock.get("open_min_pct")
    open_max = stock.get("open_max_pct")

    state = "watching"
    state_label = "观察待确认"
    state_note = ""

    has_explicit_range = open_min is not None and open_max is not None
    if open_pct is not None and open_pct >= lu_thresh and (now_pct is None or now_pct >= lu_thresh):
        state = "one_word_blocked"
        state_label = "一字买不到"
        state_note = f"竞价一字({open_pct:+.2f}%)顶死，按计划不追"
    elif open_pct is not None and open_pct >= lu_thresh and now_pct is not None and now_pct <= 0:
        state = "invalidated"
        state_label = "一字开板转弱"
        state_note = f"一字开板后翻绿({now_pct:+.2f}%)，触发分歧风险"
    elif (
        (open_pct is not None and open_pct < reject_below)
        or (now_pct is not None and now_pct <= -3.0)
        or (support is not None and price is not None and price < support)
    ):
        state = "invalidated"
        state_label = "计划证伪"
        reasons = []
        if open_pct is not None and open_pct < reject_below:
            reasons.append(f"开盘{open_pct:+.2f}%低于红线{reject_below:+.1f}%")
        if now_pct is not None and now_pct <= -3.0:
            reasons.append(f"盘中走弱{now_pct:+.2f}%")
        if support is not None and price is not None and price < support:
            reasons.append(f"跌破支撑{support:.2f}")
        state_note = "；".join(reasons)
    elif open_pct is not None and has_explicit_range and open_min <= open_pct <= open_max and (now_pct is None or now_pct >= 0):
        state = "triggered"
        state_label = "触发可跟"
        state_note = f"开盘{open_pct:+.2f}%命中计划区间[{open_min:g}%~{open_max:g}%]"
    elif now_pct is not None and now_pct >= lu_thresh and (open_pct is None or open_pct < lu_thresh):
        state = "triggered"
        state_label = "换手封板"
        state_note = f"开盘{open_pct:+.2f}%换手上板({now_pct:+.2f}%)" if open_pct is not None else f"盘中封板({now_pct:+.2f}%)"
    elif open_pct is not None and has_explicit_range:
        # 显式高开区间未命中（如高开过高或未达门槛）保留观察，不绕过区间强标触发
        state = "watching"
        state_label = "区间外观察"
        state_note = f"开盘{open_pct:+.2f}%不在计划区间[{open_min:g}%~{open_max:g}%]，观察不追"
    elif open_pct is not None and 0.0 <= open_pct < lu_thresh and (now_pct is None or now_pct > 0):
        state = "triggered"
        state_label = "可跟踪承接"
        state_note = f"开盘{open_pct:+.2f}%未一字，现{now_pct:+.2f}%承接有效" if now_pct is not None else f"开盘{open_pct:+.2f}%未一字"
    else:
        state_note = f"开盘{open_pct:+.2f}%｜现{now_pct:+.2f}%" if (open_pct is not None and now_pct is not None) else ""

    return {
        **stock,
        "price": price,
        "open_pct": open_pct,
        "now_pct": now_pct,
        "amount_yi": amount_yi,
        "state": state,
        "state_label": state_label,
        "state_note": state_note,
    }


def _load_live_env_signals(conn, trade_date: str, plan_date: str) -> dict:
    """只读本地库获取当日盘中环境因子（零外部重算，缺档返回 None）。"""
    env = {
        "posture_class": "",
        "posture": "",
        "broken_rate": None,
        "limit_up": None,
        "limit_down": None,
        "main_net_yi": None,
        "main_tier": None,
        "nuke_rate_pct": None,
        "env_light_red": False,
    }
    try:
        # 仅查 db.py 保证存在的列（posture_class / verdict_title），兼容周日 plan_date（trade_date <= plan_date）
        cols = {c[1] for c in conn.execute("PRAGMA table_info(market_pulse_history)").fetchall()}
        posture_expr = "posture" if "posture" in cols else ("plan_label" if "plan_label" in cols else "''")
        row = conn.execute(
            f"SELECT {posture_expr} AS posture_txt, posture_class FROM market_pulse_history "
            "WHERE trade_date <= ? ORDER BY trade_date DESC LIMIT 1",
            (plan_date,),
        ).fetchone()
        if row:
            env["posture"] = str(row["posture_txt"] or "")
            env["posture_class"] = str(row["posture_class"] or "")
    except Exception:
        pass

    # 最新当日涨停/炸板/跌停桶（列名为 total，兜底解析 symbols 数组长度）
    try:
        def _latest_limit_count(dirc: str) -> int | None:
            r = conn.execute(
                "SELECT total, symbols FROM market_limit_snapshots "
                "WHERE trade_date=? AND direction=? ORDER BY bucket_ts DESC LIMIT 1",
                (trade_date, dirc),
            ).fetchone()
            if not r:
                return None
            if r["total"] is not None:
                return int(r["total"])
            try:
                return len(json.loads(r["symbols"] or "[]"))
            except Exception:
                return None

        up_c = _latest_limit_count("up")
        br_c = _latest_limit_count("broken")
        dn_c = _latest_limit_count("down")
        env["limit_up"] = up_c
        env["limit_down"] = dn_c
        if up_c is not None and br_c is not None and (up_c + br_c) > 0:
            env["broken_rate"] = round(br_c / (up_c + br_c), 3)
    except Exception:
        pass

    # 最新当日累计主力净额（与 intraday_alerts / main_fund_alert 同源：super_large_net_yi + large_net_yi）
    try:
        snap_row = conn.execute(
            "SELECT payload FROM market_sector_snapshots "
            "WHERE trade_date=? AND source='eastmoney_sector_fund_flow' AND snapshot_key NOT LIKE '%09:2%' "
            "ORDER BY snapshot_key DESC LIMIT 1",
            (trade_date,),
        ).fetchone()
        if snap_row and snap_row[0]:
            pl = json.loads(snap_row[0])
            mkt = ((pl.get("stock_level") or {}).get("market") or {})
            sl = mkt.get("super_large_net_yi")
            lg = mkt.get("large_net_yi")
            if sl is not None and lg is not None:
                net_yi = float(sl) + float(lg)
            else:
                net_yi = mkt.get("main_net_yi")
            if net_yi is not None:
                val = float(net_yi)
                env["main_net_yi"] = round(val, 2)
                if val <= -500:
                    env["main_tier"] = "L4"
                elif val <= -300:
                    env["main_tier"] = "L3"
                elif val <= -150:
                    env["main_tier"] = "L2"
                elif val <= -50:
                    env["main_tier"] = "L1"
    except Exception:
        pass

    return env


def classify_plan_route(
    plan_a_stocks: list[dict],
    env: dict,
    *,
    b1_candidates: list[dict],
    battle_targets: list[dict],
    linkage_fulfilled: list[dict],
    ma5_alive: list[dict],
) -> dict:
    """Plan A / B1 / B2 / C 四态确定性路由机（fail-closed，严禁绕过服务端硬闸）。"""
    # 1. Plan C：系统性破闸（最高优先级，只降不升）
    c_triggers: list[str] = []
    if str(env.get("posture_class") or "") == "defend":
        c_triggers.append(f"判词姿态为防守({env.get('posture') or '防守等待'})")
    if env.get("main_tier") in ("L3", "L4"):
        m_net = env.get("main_net_yi")
        net_s = f"({float(m_net):+.0f}亿)" if m_net is not None else ""
        c_triggers.append(f"主力触{env['main_tier']}{net_s}")
    if env.get("broken_rate") is not None and float(env["broken_rate"]) > PLAN_C_BROKEN_RATE:
        c_triggers.append(f"炸板率{float(env['broken_rate']) * 100:.1f}%>{PLAN_C_BROKEN_RATE * 100:.0f}%")
    if env.get("limit_down") is not None and int(env["limit_down"]) >= PLAN_C_LIMIT_DOWN:
        c_triggers.append(f"跌停{int(env['limit_down'])}家≥{PLAN_C_LIMIT_DOWN}")
    if env.get("nuke_rate_pct") is not None and float(env["nuke_rate_pct"]) >= PLAN_C_NUKE_RATE_PCT:
        c_triggers.append(f"昨板核按钮率{float(env['nuke_rate_pct']):.1f}%≥{PLAN_C_NUKE_RATE_PCT:g}%")
    if env.get("env_light_red"):
        c_triggers.append("环境灯红")

    core_stocks = [s for s in plan_a_stocks if s.get("is_core")] or plan_a_stocks[:3]
    valid_stocks = [s for s in plan_a_stocks if s.get("state") != "quote_missing"]
    one_word = [s for s in plan_a_stocks if s.get("state") == "one_word_blocked"]
    invalidated = [s for s in plan_a_stocks if s.get("state") == "invalidated"]
    triggered = [s for s in plan_a_stocks if s.get("state") == "triggered"]

    core_blocked_or_dead = sum(1 for s in core_stocks if s.get("state") in ("one_word_blocked", "invalidated"))
    core_one_word = sum(1 for s in core_stocks if s.get("state") == "one_word_blocked")
    core_invalidated = sum(1 for s in core_stocks if s.get("state") == "invalidated")
    top1_invalidated = bool(plan_a_stocks and plan_a_stocks[0].get("state") == "invalidated")

    b1_names = [s["name"] for s in b1_candidates[:3]]
    target_names = [t["sector"] for t in battle_targets[:3] if t.get("sector")]
    fulfilled_names = [f["sector"] for f in linkage_fulfilled[:3] if f.get("sector")]
    ma5_names = [m["name"] for m in ma5_alive[:3]]

    if c_triggers:
        next_actions = [
            "强制防守收缩：禁新开接力，持仓破防守价/MA5 即减",
            "严格服从 GPGZT 服务端仓位硬闸，等炸板率回落<35%与主力止跌再重判",
        ]
        if target_names:
            next_actions.append(f"仅作轻仓观察方向（不追板）：{'、'.join(target_names)}")
        return {
            "code": "plan_c",
            "label": "Plan C · 破闸防守收缩",
            "summary": f"系统破闸（{' / '.join(c_triggers)}），切换防守收缩",
            "reasons": c_triggers,
            "next_actions": next_actions,
            "plan_c_triggered": True,
            "empirical_note": "shadow 观察轨（未满50交易日不改服务端400硬闸）",
        }

    if not valid_stocks:
        return {
            "code": "quote_degraded",
            "label": "行情缺档 · 保守观察",
            "summary": "计划股实时行情全缺，按 fail-closed 不切新方向",
            "reasons": ["实时行情不可用"],
            "next_actions": ["等待行情恢复后再核对 Plan A 触发条件"],
            "plan_c_triggered": False,
            "empirical_note": "shadow 观察轨（未满50交易日不改服务端400硬闸）",
        }

    # 2. Plan B2：核心证伪（总龙头开盘证伪，或核心半数以上证伪且无一字强顶）
    if top1_invalidated or (core_invalidated >= max(2, (len(core_stocks) + 1) // 2) and core_one_word == 0):
        reasons = [f"核心证伪 {core_invalidated}/{len(core_stocks)}（总龙头证伪={top1_invalidated}）"]
        if invalidated:
            reasons.append("证伪票：" + "、".join(s["name"] for s in invalidated[:4]))
        next_actions = ["立即作废证伪分支、禁接飞刀，仓位降一档"]
        if fulfilled_names or target_names:
            next_actions.append(f"切看工作台实时兑现/试错新方向：{'、'.join(fulfilled_names or target_names)}")
        if ma5_names:
            next_actions.append(f"#31 守住 MA5 低吸备选：{'、'.join(ma5_names)}")
        return {
            "code": "plan_b2",
            "label": "Plan B2 · 核心证伪降档切新",
            "summary": "Plan A 核心证伪，作废原前排并降档切入工作台共振方向",
            "reasons": reasons,
            "next_actions": next_actions,
            "plan_c_triggered": False,
            "empirical_note": "shadow 观察轨（未满50交易日不改服务端400硬闸）",
        }

    # 3. Plan B1：一致堵死（Plan A 核心多数一字买不到或混合堵死/证伪）
    if (
        len(one_word) >= 2
        and (
            (len(core_stocks) > 0 and core_blocked_or_dead >= max(2, (len(core_stocks) + 1) // 2))
            or (len(one_word) / max(len(valid_stocks), 1) >= 0.35)
        )
    ):
        reasons = [
            f"Plan A 一字买不到 {len(one_word)} 只（{'、'.join(s['name'] for s in one_word[:4])}）",
        ]
        if invalidated:
            reasons.append(f"同时证伪 {len(invalidated)} 只（{'、'.join(s['name'] for s in invalidated[:3])}）")
        next_actions = []
        if b1_names:
            next_actions.append(f"出口① 计划内未一字换手前排：{'、'.join(b1_names)}")
        if target_names or fulfilled_names:
            merged_dirs = list(dict.fromkeys(fulfilled_names + target_names))[:4]
            next_actions.append(f"出口② 工作台试错/兑现主线：{'、'.join(merged_dirs)}")
        if ma5_names:
            next_actions.append(f"出口③ #31 守住 MA5 低吸池：{'、'.join(ma5_names)}")
        if not next_actions:
            next_actions.append("计划内无合规换手出口，耐心等 10:30 盘中共振确认")
        return {
            "code": "plan_b1",
            "label": "Plan B1 · 一字堵死换身位",
            "summary": "Plan A 核心一字买不到（主线未死），切换手前排 + 工作台试错主线",
            "reasons": reasons,
            "next_actions": next_actions,
            "plan_c_triggered": False,
            "empirical_note": "shadow 观察轨（未满50交易日不改服务端400硬闸）",
        }

    # 4. Plan A：正常执行
    reasons = [f"Plan A 可跟踪/触发 {len(triggered)} 只，一字 {len(one_word)} 只，证伪 {len(invalidated)} 只"]
    next_actions = [
        f"按 Plan A 执行前排承接：{'、'.join([s['name'] for s in triggered[:3]] or [s['name'] for s in core_stocks[:3]])}",
    ]
    if target_names:
        next_actions.append(f"工作台试错共振参照：{'、'.join(target_names)}")
    return {
        "code": "plan_a",
        "label": "Plan A · 按昨夜计划执行",
        "summary": "Plan A 核心可交易且未触破闸条件，按原触发规则执行",
        "reasons": reasons,
        "next_actions": next_actions,
        "plan_c_triggered": False,
        "empirical_note": "shadow 观察轨（未满50交易日不改服务端400硬闸）",
    }


def _select_active_plan_row(conn, target_trade_date: str):
    """选出适用于 target_trade_date 的有效昨夜作战计划（严禁拿已过期的历史旧计划冒充今日）。"""
    row = conn.execute(
        "SELECT plan_date, target_trade_date, source_label, plan_json, updated_at "
        "FROM daily_battle_plans WHERE target_trade_date=? ORDER BY plan_date DESC LIMIT 1",
        (target_trade_date,),
    ).fetchone()
    if row:
        return row
    # 兜底：仅接受未显式过期（target_trade_date 为空或 >= target_trade_date）且在近 7 天内的计划
    try:
        from datetime import date as _date, timedelta as _td
        min_plan_date = (_date.fromisoformat(target_trade_date) - _td(days=7)).isoformat()
    except ValueError:
        min_plan_date = ""
    row = conn.execute(
        "SELECT plan_date, target_trade_date, source_label, plan_json, updated_at "
        "FROM daily_battle_plans "
        "WHERE plan_date < ? AND plan_date >= ? "
        "AND (target_trade_date = '' OR target_trade_date >= ?) "
        "ORDER BY plan_date DESC LIMIT 1",
        (target_trade_date, min_plan_date, target_trade_date),
    ).fetchone()
    if row:
        return row
    # 盘后刚落盘当日计划（plan_date == target_trade_date）→ 仅用于 awaiting_next_day 展示，不跑盘中路由
    return conn.execute(
        "SELECT plan_date, target_trade_date, source_label, plan_json, updated_at "
        "FROM daily_battle_plans WHERE plan_date = ? LIMIT 1",
        (target_trade_date,),
    ).fetchone()


def build_daily_plan_sync(
    date: str | None = None,
    *,
    moment: str | None = None,
    now: datetime | None = None,
    conn_factory: Callable = get_conn,
    quote_fetcher: Callable[[list[str]], dict[str, dict]] | None = None,
    env_override: dict | None = None,
    linkage_override: list[dict] | None = None,
    persist_shadow: bool = False,
) -> dict:
    """总装「昨夜规划 × 今日实时对照 × Plan A/B1/B2/C 应对状态机」。

    默认 `persist_shadow=False`（纯只读，严禁 GET 污染台账）。
    """
    current = _now_cn(now)
    trade_date = str(date or "").strip() or current.date().isoformat()

    with closing(conn_factory()) as conn:
        ensure_tables(conn)
        row = _select_active_plan_row(conn, trade_date)
        if not row:
            return {
                "status": "no_plan",
                "trade_date": trade_date,
                "plan_date": "",
                "target_trade_date": "",
                "source_label": "",
                "route": {
                    "code": "no_plan",
                    "label": "暂无昨夜规划",
                    "summary": "尚未同步昨夜作战计划（等待 22:00 复盘落库）",
                    "reasons": [],
                    "next_actions": ["可先参考工作台 /market/battle-plan 与联动计划验证条"],
                    "plan_c_triggered": False,
                    "empirical_note": "shadow 观察轨",
                },
                "plan_a": {"directions": [], "stocks": [], "counts": {}, "risk_signals": []},
                "plan_b": {
                    "b1_plan_candidates": [],
                    "gpgzt_battle_targets": [],
                    "linkage_fulfilled": [],
                    "screener_ma5_picks": [],
                    "screener_relay_picks": [],
                },
                "plan_c": {"triggered": False, "triggers": [], "action": ""},
                "avoid_list": [],
                "avoid_codes": [],
                "watch_sync_codes": [],
                "render": {
                    "header_line": "📋 昨夜规划：暂无入库记录",
                    "route_line": "🔀 应对路由：等待 22:00 复盘同步",
                    "plan_a_lines": [],
                    "plan_b_lines": [],
                    "ma5_alert_lines": [],
                    "avoid_line": "",
                    "verdict_addon_lines": [],
                },
            }

        plan_date = str(row["plan_date"] or "")
        target_td = str(row["target_trade_date"] or "")
        source_label = str(row["source_label"] or "")
        updated_at = str(row["updated_at"] or "")
        stored = json.loads(row["plan_json"] or "{}")

        # 严禁自比：当 plan_date >= trade_date（盘后刚生成次日计划），仅回显计划本身不判盘中状态
        awaiting_next_day = bool(plan_date and plan_date >= trade_date)

        plan_a_raw = stored.get("plan_a") or {}
        stocks_raw = plan_a_raw.get("stocks") or []
        avoid_list = stored.get("avoid_list") or []
        merged_gpgzt = stored.get("merged_gpgzt") or {}
        battle_targets = merged_gpgzt.get("battle_targets") or []
        ma5_raw = merged_gpgzt.get("screener_ma5_picks") or []
        relay_raw = merged_gpgzt.get("screener_relay_picks") or []

        # 实时查行情（所有计划股 + #31 + #19 + 回避股 一次批量取全）
        all_codes = sorted({
            c
            for c in (
                [s.get("code") for s in stocks_raw]
                + [m.get("code") for m in ma5_raw]
                + [r.get("code") for r in relay_raw]
                + [a.get("code") for a in avoid_list]
            )
            if c and _is_a_share_code(str(c))
        })

        quotes: dict[str, dict] = {}
        quote_error = ""
        if not awaiting_next_day and all_codes:
            fetcher = quote_fetcher or _fetch_live_quotes_tencent
            try:
                quotes = fetcher(all_codes) or {}
            except Exception as exc:
                quote_error = str(exc)[:120]
                logger.warning("daily_plan_sync_quote_failed date=%s err=%s", trade_date, quote_error)

        # 评估 Plan A 个股
        eval_stocks = [
            _classify_plan_a_stock(s, quotes.get(s.get("code") or ""))
            if not awaiting_next_day
            else {**s, "price": None, "open_pct": None, "now_pct": None, "amount_yi": None, "state": "pre_open", "state_label": "待开盘", "state_note": ""}
            for s in stocks_raw
        ]
        counts = {
            "total": len(eval_stocks),
            "one_word_blocked": sum(1 for s in eval_stocks if s["state"] == "one_word_blocked"),
            "triggered": sum(1 for s in eval_stocks if s["state"] == "triggered"),
            "invalidated": sum(1 for s in eval_stocks if s["state"] == "invalidated"),
            "watching": sum(1 for s in eval_stocks if s["state"] == "watching"),
            "quote_missing": sum(1 for s in eval_stocks if s["state"] == "quote_missing"),
        }

        # 评估 #31 贴线低吸 MA5 防守位
        eval_ma5: list[dict] = []
        for m in ma5_raw:
            q = quotes.get(m.get("code") or "") if not awaiting_next_day else None
            px = q.get("price") if q else None
            ma5_def = m.get("ma5_defense")
            broken = bool(px is not None and ma5_def is not None and px < ma5_def)
            eval_ma5.append({
                **m,
                "price": px,
                "open_pct": q.get("open_pct") if q else None,
                "now_pct": q.get("pct_chg") if q else None,
                "ma5_broken": broken,
                "defense_label": (
                    "待开盘" if awaiting_next_day else
                    "行情缺档" if px is None else
                    f"⚠️破MA5({ma5_def:.2f})" if broken else
                    f"守住MA5({ma5_def:.2f})" if ma5_def is not None else "已跟踪"
                ),
            })

        eval_relay: list[dict] = []
        for r in relay_raw:
            q = quotes.get(r.get("code") or "") if not awaiting_next_day else None
            eval_relay.append({
                **r,
                "price": q.get("price") if q else None,
                "open_pct": q.get("open_pct") if q else None,
                "now_pct": q.get("pct_chg") if q else None,
            })

        # 附带回避清单实时表现（用于可观测复核）
        eval_avoid: list[dict] = []
        for a in avoid_list:
            q = quotes.get(a.get("code") or "") if not awaiting_next_day else None
            eval_avoid.append({
                **a,
                "open_pct": q.get("open_pct") if q else None,
                "now_pct": q.get("pct_chg") if q else None,
            })

        # Plan B1 计划内未一字且未证伪的换手承接票
        avoid_code_set = {a["code"] for a in avoid_list if a.get("code")}
        b1_candidates = [
            s for s in eval_stocks
            if s["state"] in ("triggered", "watching")
            and (not s.get("code") or s["code"] not in avoid_code_set)
        ]
        ma5_alive = [
            m for m in eval_ma5
            if not m.get("ma5_broken") and m.get("price") is not None
            and (not m.get("code") or m["code"] not in avoid_code_set)
        ]

        # 读取工作台 linkage_plan_check 实时兑现板块（纯读本地库缓存快照，零东财阻塞请求；兼容周日 plan_date）
        eff_plan_date = str(merged_gpgzt.get("effective_trade_date") or "") or _resolve_effective_plan_trade_date(conn, plan_date)
        linkage_fulfilled: list[dict] = []
        if linkage_override is not None:
            linkage_fulfilled = list(linkage_override)
        elif not awaiting_next_day:
            try:
                import linkage_fund_radar as lfr
                import linkage_plan_check as lpc

                radar = lfr.get_linkage_fund_radar(eff_plan_date)
                off_rows = [
                    r for r in (radar.get("sector_layer") or [])
                    if r.get("sector_state") in lpc.OFFENSIVE_STATES
                ][:lpc.PLAN_TOP_N]
                snap_r = conn.execute(
                    "SELECT payload FROM market_sector_snapshots "
                    "WHERE trade_date=? AND source='eastmoney_sector_fund_flow' "
                    "ORDER BY snapshot_key DESC LIMIT 1",
                    (trade_date,),
                ).fetchone()
                if off_rows and snap_r and snap_r[0]:
                    pl = json.loads(snap_r[0])
                    live_items = pl.get("items") or []
                    live_map = {
                        str(i.get("sector") or ""): float(i["pct_chg"])
                        for i in live_items
                        if i.get("sector") and i.get("pct_chg") is not None
                    }
                    med = lpc._median(list(live_map.values()))
                    for row_s in off_rows:
                        sec = str(row_s.get("sector_name") or "")
                        lpct = live_map.get(sec)
                        if lpct is not None and lpc._verdict(lpct, med) == "fulfilled":
                            linkage_fulfilled.append({
                                "sector": sec,
                                "plan_state": str(row_s.get("sector_state") or ""),
                                "live_pct": round(lpct, 2),
                                "verdict": "fulfilled",
                            })
            except Exception:
                logger.debug("daily_plan_sync_linkage_failed", exc_info=True)

        # 环境因子 & 四态路由
        live_env = _load_live_env_signals(conn, trade_date, plan_date)
        if env_override:
            live_env.update({k: v for k, v in env_override.items() if v is not None})

        if awaiting_next_day:
            route = {
                "code": "pre_open",
                "label": "盘后待验证 · 等次日竞价",
                "summary": f"已锁定 {plan_date} 盘后计划，待下一交易日开盘验证 Plan A/B/C",
                "reasons": [],
                "next_actions": ["次日 09:25 竞价自动核对 Plan A 触发与证伪"],
                "plan_c_triggered": False,
                "empirical_note": "shadow 观察轨（未满50交易日不改服务端400硬闸）",
            }
        else:
            route = classify_plan_route(
                eval_stocks,
                live_env,
                b1_candidates=b1_candidates,
                battle_targets=battle_targets,
                linkage_fulfilled=linkage_fulfilled,
                ma5_alive=ma5_alive,
            )

        # 推荐一键导入 /watch 盯单代码（Plan A 未证伪未回避 + #31 守住 MA5 前 4 只）
        watch_sync_codes: list[str] = []
        for s in eval_stocks:
            cd = s.get("code") or ""
            if cd and cd not in avoid_code_set and s["state"] != "invalidated" and cd not in watch_sync_codes:
                watch_sync_codes.append(cd)
        for m in (ma5_alive if not awaiting_next_day else eval_ma5)[:4]:
            cd = m.get("code") or ""
            if cd and cd not in avoid_code_set and cd not in watch_sync_codes:
                watch_sync_codes.append(cd)

        # 预渲染定型文本行（OpenClaw 直接消费，零算术、瘦身提示词）
        plan_a_lines: list[str] = []
        for s in eval_stocks:
            op_txt = f"开{s['open_pct']:+.2f}%" if s.get("open_pct") is not None else "开缺档"
            nw_txt = f"现{s['now_pct']:+.2f}%" if s.get("now_pct") is not None else "现缺档"
            plan_a_lines.append(
                f"{s['name']}({s['code'] or '缺码'})｜{op_txt}/{nw_txt}｜{s['state_label']}"
                + (f"（{s['state_note']}）" if s.get("state_note") else "")
            )

        ma5_alert_lines = [
            f"{m['name']}({m['code']})｜现{m['price']:.2f}"
            + (f"({m['now_pct']:+.2f}%)" if m.get("now_pct") is not None else "")
            + f"｜{m['defense_label']}"
            for m in eval_ma5
            if m.get("price") is not None
        ]

        header_line = (
            f"📋 昨夜规划({plan_date}→{target_td or trade_date})："
            f"一字买不到{counts['one_word_blocked']}｜可跟{counts['triggered']}｜证伪{counts['invalidated']}｜观察{counts['watching']}"
        )
        route_line = f"🔀 当前剧本：{route['label']} — {route['summary']}"
        verdict_addon_lines = [
            header_line,
            route_line + (f"｜{route['next_actions'][0]}" if route.get("next_actions") else ""),
        ]
        avoid_names_preview = "、".join(a["name"] for a in avoid_list[:10])
        avoid_line = (
            f"⛔ 硬回避名单({len(avoid_list)}只，已拦截GO/可上车)：{avoid_names_preview}"
            + ("等" if len(avoid_list) > 10 else "")
            if avoid_list
            else ""
        )

        result = {
            "status": "awaiting_next_day" if awaiting_next_day else ("degraded" if quote_error else "ok"),
            "trade_date": trade_date,
            "plan_date": plan_date,
            "target_trade_date": target_td,
            "source_label": source_label,
            "updated_at": updated_at,
            "as_of_hhmm": current.strftime("%H:%M"),
            "quote_error": quote_error or None,
            "env": live_env,
            "route": route,
            "plan_a": {
                "directions": plan_a_raw.get("directions") or [],
                "core_names": plan_a_raw.get("core_names") or [],
                "stocks": eval_stocks,
                "counts": counts,
                "risk_signals": plan_a_raw.get("risk_signals") or [],
            },
            "plan_b": {
                "b1_plan_candidates": b1_candidates,
                "gpgzt_battle_targets": battle_targets,
                "linkage_fulfilled": linkage_fulfilled,
                "screener_ma5_picks": eval_ma5,
                "screener_relay_picks": eval_relay,
            },
            "plan_c": {
                "triggered": bool(route.get("plan_c_triggered")),
                "triggers": route.get("reasons") if route.get("code") == "plan_c" else [],
                "action": "强制防守收缩：禁新开接力，持仓破防守价即减",
            },
            "avoid_list": eval_avoid,
            "avoid_codes": sorted(avoid_code_set),
            "watch_sync_codes": watch_sync_codes,
            "render": {
                "header_line": header_line,
                "route_line": route_line,
                "plan_a_lines": plan_a_lines,
                "plan_b_lines": list(route.get("next_actions") or []),
                "ma5_alert_lines": ma5_alert_lines,
                "avoid_line": avoid_line,
                "verdict_addon_lines": verdict_addon_lines,
            },
        }

        if persist_shadow and moment and not awaiting_next_day:
            try:
                conn.execute(
                    """
                    INSERT INTO daily_plan_route_ledger
                    (trade_date, moment, plan_date, route_code, one_word_count, invalidated_count, triggered_count, avoid_blocked, snapshot_json, recorded_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(trade_date, moment) DO UPDATE SET
                        plan_date=excluded.plan_date,
                        route_code=excluded.route_code,
                        one_word_count=excluded.one_word_count,
                        invalidated_count=excluded.invalidated_count,
                        triggered_count=excluded.triggered_count,
                        snapshot_json=excluded.snapshot_json,
                        recorded_at=excluded.recorded_at
                    """,
                    (
                        trade_date,
                        str(moment),
                        plan_date,
                        str(route.get("code") or ""),
                        counts["one_word_blocked"],
                        counts["invalidated"],
                        counts["triggered"],
                        0,
                        json.dumps({"route": route, "counts": counts, "env": live_env}, ensure_ascii=False),
                        current.strftime("%Y-%m-%d %H:%M:%S"),
                    ),
                )
                conn.commit()
            except Exception:
                logger.warning("daily_plan_route_ledger_write_failed", exc_info=True)

        return result


def get_active_plan_stock_names(trade_date: str | None = None, *, conn_factory: Callable = get_conn) -> dict[str, str]:
    """供下游动态获取「最新昨夜计划股 + #31」的 股名→来源 映射（零网络；不含工作台盘中盯单个股）。"""
    td = str(trade_date or "").strip() or _now_cn().date().isoformat()
    out: dict[str, str] = {}
    try:
        with closing(conn_factory()) as conn:
            ensure_tables(conn)
            row = _select_active_plan_row(conn, td)
            if row:
                stored = json.loads(row["plan_json"] or "{}")
                for s in (stored.get("plan_a") or {}).get("stocks") or []:
                    nm = str(s.get("name") or "").strip()
                    if nm:
                        out.setdefault(nm, f"昨夜PlanA·{s.get('theme') or '核心观察'}")
                for m in (stored.get("merged_gpgzt") or {}).get("screener_ma5_picks") or []:
                    nm = str(m.get("name") or "").strip()
                    if nm:
                        out.setdefault(nm, f"#31贴线·{m.get('sector') or '低吸池'}")
    except Exception:
        logger.debug("get_active_plan_stock_names_failed", exc_info=True)
    return out


def _cli_main() -> int:
    ap = argparse.ArgumentParser(description="GPGZT 跨日作战计划唯一真源同步/查询 CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_sync = sub.add_parser("sync", help="解析 battle_plan.md + leader_pool.md 并落库")
    p_sync.add_argument("--battle-plan", required=True, help="battle_plan.md 路径")
    p_sync.add_argument("--leader-pool", default="", help="leader_pool.md 路径")
    p_sync.add_argument("--plan-date", default="", help="盘后归属日期 YYYY-MM-DD")
    p_sync.add_argument("--target-date", default="", help="适用次日交易日 YYYY-MM-DD")

    p_show = sub.add_parser("show", help="查询当前实时计划对照与 Plan A/B/C 路由")
    p_show.add_argument("--date", default="", help="交易日 YYYY-MM-DD")
    p_show.add_argument("--moment", default="", help="时点标记（0925/0940/1030/1400）")
    p_show.add_argument("--persist-shadow", action="store_true", help="写入 shadow 路由台账")

    args = ap.parse_args()
    if args.cmd == "sync":
        bp_path = Path(args.battle_plan).expanduser()
        if not bp_path.is_file():
            print(json.dumps({"ok": False, "error": f"file not found: {bp_path}"}, ensure_ascii=False))
            return 2
        battle_md = bp_path.read_text(encoding="utf-8")
        leader_md = ""
        if args.leader_pool:
            lp_path = Path(args.leader_pool).expanduser()
            if lp_path.is_file():
                leader_md = lp_path.read_text(encoding="utf-8")
        else:
            sibling = bp_path.parent / "leader_pool.md"
            if sibling.is_file():
                leader_md = sibling.read_text(encoding="utf-8")
        plan_date = args.plan_date
        if not plan_date and _DATE_RE.match(bp_path.parent.name):
            plan_date = bp_path.parent.name
        res = save_daily_plan(
            {
                "plan_date": plan_date,
                "target_trade_date": args.target_date,
                "battle_md": battle_md,
                "leader_md": leader_md,
            },
            prefer_local_http=True,
        )
        print(json.dumps(res, ensure_ascii=False))
        return 0

    if args.cmd == "show":
        res = build_daily_plan_sync(
            date=args.date or None,
            moment=args.moment or None,
            persist_shadow=bool(args.persist_shadow),
        )
        print(json.dumps(res, ensure_ascii=False))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(_cli_main())
