# -*- coding: utf-8 -*-
"""板块涨停定格·分组自适配审查（2026-08-25 用户要求「自适配，不要说一个改一个」）。

背景：定格 digest 按认知行业分组（cognitive_industry），错位靠两张人工表修
（_INDUSTRY_BOARD_MERGES 行业归并 / _STOCK_INDUSTRY_OVERRIDES 个股覆盖）。
此前都是用户在页面上看到别扭报一声才改一只——本脚本把「值得看一眼」的
候选全量扫出来，改完池相关代码或审查新交易日时先跑它，主动判断要不要
落表，不再被动等报告。

六类信号（输出候选+证据，判断仍靠人——营业身份 vs 主题跟风概念数据分不出）：
1. 行业名质量：Ⅱ/Ⅲ 残留、截断名（应全零，非零=cognitive_industry 回归）；
2. 孤票共享精确概念：两只以上「各行业孤票」挂同一非伞概念——白银对那类
   拆散的信号（同线被行业标签切开）；
3. 概念聚集跨行业：某非伞概念在 up 池聚 ≥N 家、散在 ≥2 个行业——行业视图
   刻意不并（概念聚集是板块新进带/梯队行的口径），列出来只为对照，别当缺陷；
4. 孤票的独占概念：孤票挂着池内无人同行的概念（光模块式身份标签）——
   个股覆盖候选，须人工核实是主营身份还是跟风主题。
5. 覆盖体检：覆盖表有效期/孤悬提醒（L2）。
6. 归属守卫：泛属性概念赢了归属、覆盖表生效票被概念簇改判（L3）。

用法：backend/.venv/bin/python backend/audit_digest_grouping.py 2026-08-24 [--ths]
  --ths 追加同花顺概念页对照（basic.10jqka.com.cn/{code}/concept.html 直连
  可用、GBK）：东财 F10 概念漏标是常态（8/25 实锤：汇通能源液冷漏标，
  同花顺有），泛行业票拿同花顺概念当第二信源，防「乱显示概念」。
"""
from __future__ import annotations

import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import concept_overlay  # noqa: E402
import limit_pool_details as lpd  # noqa: E402
import sector_family  # noqa: E402
import tushare_client as tc  # noqa: E402

# 跨行业聚集报出的最低家数（低于它概念聚集基本是巧合）
CONCEPT_CLUSTER_MIN = 3


def ths_concepts(symbol6: str) -> list[str] | None:
    """同花顺 F10 概念页对照。解析复用 concept_overlay._ths_concepts_raw
    （只认概念表格的 gnName 单元格）——本脚本首版宽松正则把页面导航碎片
    （「概念题材/概念对比/概念名称/概念解析」）当概念收进报告，污染自适配
    证据链（2026-08-25 报告 31 行实锤）。失败返回 None 与空区分。"""
    try:
        found = concept_overlay._ths_concepts_raw(symbol6)
    except Exception:
        return None
    time.sleep(0.25)
    return found


def audit_ths_cross(trade_date: str, stocks: list[dict]) -> None:
    """同花顺概念对照：泛/壳行业票逐只比对，防东财 F10 漏标导致乱显示。"""
    print("[同花顺对照] 泛/壳行业票 + 全部孤票逐只比对（东财F10漏标第二信源）:")
    industry_count = Counter(str(s.get("industry") or "") for s in stocks)
    for s in stocks:
        industry = str(s.get("industry") or "")
        if industry_count[industry] >= 2 and industry not in concept_overlay.GENERIC_SHELL_INDUSTRIES:
            continue  # 有真实行业聚集且非泛行业：不怀疑
        sym = str(s.get("symbol") or str(s.get("ts_code") or "").split(".")[0])
        concepts = ths_concepts(sym)
        if concepts is None:
            print(f"  - {s.get('name')}·{industry}（{sym}）: 同花顺拉取失败")
            continue
        print(f"  - {s.get('name')}·{industry}（{sym}）: 同花顺 {', '.join(concepts[:6]) or '无概念'}")




def _concepts_of(symbols: list[str], trade_date: str) -> dict[str, list[str]]:
    """读概念缓存，缺的按需反查（F10 当日一次落盘）。

    历史日期审查时 get_stock_concepts 会保留更新日期的缓存，不覆盖当日概念
    （2026-08-26 实测：跑 8/24 审查把 8/26 的上海洗霸/楚天龙缓存冲成旧日，
    盘中概念簇随之错位）。
    """
    concepts = {s: concept_overlay.peek_stock_concepts(s, trade_date) for s in symbols}
    missing = [s for s, hit in concepts.items() if not hit]
    if missing:
        print(f"[预热] 概念缓存缺 {len(missing)} 只，F10 反查中...")
        for s in missing:
            concepts[s] = concept_overlay.get_stock_concepts(s, trade_date)
    return concepts


def audit_date(trade_date: str, with_ths: bool = False) -> None:
    td_iso = trade_date
    stocks = lpd.load_pool(td_iso, "up") or []
    if not stocks:
        print(f"== {td_iso} 无 up 池存档，跳过 ==")
        return
    print(f"== {td_iso} up池 {len(stocks)} 家 ==")

    # 1. 行业名质量（应全零）：Ⅱ/Ⅲ 或空残留、仍是截断名（= 认知归一回归）。
    #    三池同扫——跌停/炸板池同样上屏走同一认知归一管线（2026-08-25 外部
    #    审查案：只扫 up 漏了炸板池的「综合」）；概念类信号仍只看 up 池
    #    （overlay 富化只跑涨停池）。
    for direction in ("up", "broken", "down"):
        pool = stocks if direction == "up" else (lpd.load_pool(td_iso, direction) or [])
        bad_names = []
        for s in pool:
            name = str(s.get("industry") or "")
            if not name or name.endswith(("Ⅱ", "Ⅲ")) or name in tc._HYBK_FULLNAMES:
                bad_names.append(name or "<空>")
        print(f"[行业名质量] {direction}池 Ⅱ/Ⅲ、空、截断名残留: {bad_names or '无'}")

    industry_count = Counter(str(s.get("industry") or "") for s in stocks)
    singletons = [s for s in stocks if industry_count[str(s.get("industry") or "")] == 1]
    symbols = [str(s.get("symbol") or str(s.get("ts_code") or "").split(".")[0]) for s in stocks]
    concepts = _concepts_of(symbols, td_iso)
    by_symbol = {str(s.get("symbol") or str(s.get("ts_code") or "").split(".")[0]): s for s in stocks}

    def label(stock: dict) -> str:
        sym = str(stock.get("symbol") or str(stock.get("ts_code") or "").split(".")[0])
        return f"{stock.get('name')}·{stock.get('industry')}（{sym}）"

    # 2. 孤票共享精确概念（非伞）
    pair_concepts: dict[str, list[str]] = defaultdict(list)
    for sym, single in ((s, by_symbol[s]) for s in symbols if by_symbol[s] in singletons):
        for concept in concepts.get(sym) or []:
            if concept_overlay.is_umbrella_concept(concept):
                continue
            pair_concepts[concept].append(label(single))
    shared = {c: members for c, members in pair_concepts.items() if len(members) >= 2}
    if shared:
        print("[孤票共享概念] 同一非伞概念下有多只各行业孤票（同线被行业标签切开的信号）:")
        for concept, members in sorted(shared.items(), key=lambda kv: -len(kv[1])):
            print(f"  - {concept}: {' / '.join(members)}")
    else:
        print("[孤票共享概念] 无")

    # 3. 概念聚集跨行业（对照口径，非缺陷）
    cluster: dict[str, list[str]] = defaultdict(list)
    for sym in symbols:
        stock = by_symbol[sym]
        for concept in concepts.get(sym) or []:
            if concept_overlay.is_umbrella_concept(concept):
                continue
            cluster[concept].append(str(stock.get("industry") or ""))
    cross = {
        c: Counter(members)
        for c, members in cluster.items()
        if len(members) >= CONCEPT_CLUSTER_MIN and len(set(members)) >= 2
    }
    if cross:
        print(f"[概念聚集跨行业] ≥{CONCEPT_CLUSTER_MIN}家散在多行业（行业视图刻意不并，概念聚集归板块新进带口径，仅对照）:")
        for concept, counter in sorted(cross.items(), key=lambda kv: -sum(kv[1].values())):
            span = " ".join(f"{ind}×{n}" for ind, n in counter.most_common())
            print(f"  - {concept} {sum(counter.values())}家: {span}")
    else:
        print("[概念聚集跨行业] 无")

    # 4. 孤票独占概念（个股覆盖候选，须核实主营身份）
    all_concepts = Counter(
        concept
        for sym in symbols
        for concept in (concepts.get(sym) or [])
        if not concept_overlay.is_umbrella_concept(concept)
    )
    solo_candidates: list[tuple[str, list[str]]] = []
    for sym in symbols:
        stock = by_symbol[sym]
        if stock not in singletons:
            continue
        solos = [
            concept for concept in (concepts.get(sym) or [])
            if not concept_overlay.is_umbrella_concept(concept) and all_concepts[concept] == 1
        ]
        if solos:
            solo_candidates.append((label(stock), solos))
    if solo_candidates:
        print("[孤票独占概念] 池内无同行的身份标签（个股覆盖候选——核实是主营还是跟风再落表）:")
        for label_text, solos in solo_candidates:
            print(f"  - {label_text}: {','.join(solos[:5])}")
    else:
        print("[孤票独占概念] 无")

    # 5. 覆盖体检（L2，2026-08-25 立项「覆盖表过期清理」）：theme 报剩余有效期
    #    （≤5 交易日提醒续期/升 identity）；「过期候选」= 已过半寿命 且 当日
    #    覆盖行业池内无同行 且 概念聚集在别处（≥2家）——新拍板的票有半寿命
    #    宽限，不被系统立刻质疑；identity 只在孤悬+聚集别处时报「身份或过时」。
    #    移表/续期仍靠人拍板（营业身份 vs 跟风主题数据分不出，上海洗霸判例）。
    health: list[str] = []
    for sym, entry in tc._STOCK_INDUSTRY_OVERRIDES.items():
        if not isinstance(entry, dict):
            continue
        ind = str(entry.get("industry") or "")
        stock = by_symbol.get(sym)
        tags: list[str] = []
        if entry.get("kind") == "theme":
            since = str(entry.get("since") or "")
            elapsed = tc._trading_days_between(since, td_iso) if since else None
            if elapsed is None:
                tags.append("行情型·日历不可用（保守保留）")
            else:
                remaining = tc.THEME_OVERRIDE_TTL_TRADING_DAYS - elapsed
                if remaining <= 0:
                    tags.append(f"行情型·已过期{-remaining}个交易日（live 建档已回落认知行业）")
                elif remaining <= 5:
                    tags.append(f"行情型·剩{remaining}个交易日（续期改 since 或升 identity）")
            if (
                stock
                and elapsed is not None
                and elapsed >= tc.THEME_OVERRIDE_TTL_TRADING_DAYS // 2
                and industry_count.get(ind, 0) <= 1
            ):
                elsewhere = [
                    c for c, n in all_concepts.most_common()
                    if c != ind and n >= 2 and c in (concepts.get(sym) or [])
                ]
                if elsewhere:
                    tags.append(f"过期候选：覆盖行业池内无同行，概念聚集在 {'/'.join(elsewhere[:3])}")
        elif stock and industry_count.get(ind, 0) <= 1:
            elsewhere = [
                c for c, n in all_concepts.most_common()
                if c != ind and n >= 2 and c in (concepts.get(sym) or [])
            ]
            if elsewhere:
                tags.append(f"身份型孤悬：概念聚集在 {'/'.join(elsewhere[:3])} —— 核实身份是否过时")
        if tags and (stock or any(("剩" in t or "过期" in t) for t in tags)):
            health.append(f"{(stock or {}).get('name') or sym}·{ind}（{sym}）：{'；'.join(tags)}")
    print(f"[覆盖体检] {health or '无待办'}")

    # 6. 归属守卫（L3，2026-08-26 立项）：①泛属性概念（专精特新/新材料/高端
    #    装备）赢了归属 = overlay 回归（应恒排除，不得再当交易线）；②覆盖表
    #    生效中的 symbol 被概念簇改判（industry ≠ board_display 且 concept 在）
    #    = 覆盖保护集失效，须复验 overlay 调用链。
    generic_wins = [
        label(s) for s in stocks
        if str(s.get("concept") or "") in concept_overlay.GENERIC_ATTRIBUTE_CONCEPTS
    ]
    protected = tc.active_stock_override_symbols(td_iso)
    override_hijacked = [
        label(s) for s in stocks
        if str(s.get("symbol") or "").split(".")[0] in protected
        and str(s.get("board_display") or "") != str(s.get("industry") or "")
        and s.get("concept")
    ]
    guard_notes: list[str] = []
    if generic_wins:
        guard_notes.append(f"泛属性概念赢得归属：{' / '.join(generic_wins)}")
    if override_hijacked:
        guard_notes.append(f"覆盖被概念簇改判：{' / '.join(override_hijacked)}")
    print(f"[归属守卫] {'；'.join(guard_notes) if guard_notes else '无（泛属性概念未赢归属、覆盖未被概念簇改判）'}")

    # 家族对照（粗粒度提醒，资源周期类天然跨多行业）
    family_boards: dict[str, set[str]] = defaultdict(set)
    for board in industry_count:
        family_boards[sector_family.family_of(board)].add(board)
    multi = {f: boards for f, boards in family_boards.items() if len(boards) >= 3}
    if multi:
        print("[同家族多分组] （家族粒度粗，仅提醒）: " + "；".join(
            f"{fam}:{'/'.join(sorted(boards))}" for fam, boards in multi.items()
        ))
    print()
    if with_ths:
        audit_ths_cross(td_iso, stocks)


def run_and_report(trade_date: str, with_ths: bool = True) -> str | None:
    """跑当日审查并落报告文件 backend/audit_reports/YYYY-MM-DD.md。

    收盘存档调度器自动调用（16:05 存档完成后）；晚间复盘会话读报告判断
    要不要往两张认知表加行——报告只给证据，落表仍靠人判（主营身份 vs
    跟风主题数据分不出）。返回报告路径；当日无存档返回 None。
    """
    import contextlib
    import io

    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        audit_date(trade_date, with_ths=with_ths)
    content = buffer.getvalue()
    if "无 up 池存档" in content:
        return None
    report_dir = ROOT / "audit_reports"
    report_dir.mkdir(exist_ok=True)
    path = report_dir / f"{trade_date}.md"
    header = (
        f"# 板块定格分组自适配审查 {trade_date}\n\n"
        "> 自动生成（收盘存档后）；判断口径见 audit_digest_grouping.py 头注。\n"
        "> 处置三档：落表（覆盖/归并）｜刻意不动（理由）｜观察（次日复验）。\n\n"
    )
    path.write_text(header + content, encoding="utf-8")
    print(f"[报告] {path}")
    return str(path)


if __name__ == "__main__":
    args = sys.argv[1:]
    with_ths = "--ths" in args
    dates = [a for a in args if a != "--ths"]
    for date_arg in dates:
        date_iso = date_arg if "-" in date_arg else f"{date_arg[:4]}-{date_arg[4:6]}-{date_arg[6:]}"
        audit_date(date_iso, with_ths=with_ths)
