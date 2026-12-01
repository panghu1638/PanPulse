"""联动雷达六态实证审计（只读）：六态对后续板块收益有无区分度。

口径：
- T 日收盘出六态（逐日回放 linkage_fund_radar._sector_rows，与主端点 sector_layer 同源；
  不走 get_linkage_fund_radar 以免盘面层触网拉指数）；
- 入场 = T+1 收盘（库无开盘价，t1_open 的保守替代，用户 2026-11-03 拍板），
  收益 = T+2..T+1+H 板块 pct_chg 复利累计，H ∈ {1, 2}；
- 持有期内任一天缺档 → 弃计不顺延；窗口末尾不足 1+H 天的信号日不计；
- 对照臂 = 同日全部有效板块同口径均值（同一弃计规则）；主指标超额收益（两臂成本
  相同相减抵消，不扣成本），绝对收益扣往返成本（主 0.2%，另给 0.1/0.3 敏感性）；
- 统计复用 scripts/edge_audit.py：按交易日聚类 bootstrap + Bonferroni（检验数 = 状态数 × |H|）。
- 板块指数口径不可直接交易，只衡量区分度，不代表可交易 edge。

用法：backend/.venv/bin/python scripts/six_state_audit.py [--out audit_reports/six-state-audit-2026-11.md]
"""
from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
for _p in (SCRIPTS, ROOT / "backend"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
from edge_audit import BOOT, COSTS, DEFAULT_COST, MIN_N, SEED, fmt, stats, verdict  # noqa: E402

STATES = ("加速", "扩散", "启动", "退潮", "拥挤", "背离", "观察")
HORIZONS = (1, 2)
KNOWN_GAPS = ("2026-10-30", "2026-11-02")


def forward_return(pct_by_day: dict, days: list[str], t_index: int, sector: str, h: int) -> float | None:
    """T=days[t_index] 出信号、T+1 收盘入场，持有 h 天的复利收益（%）；缺档/越界返回 None。"""
    if t_index + 1 + h >= len(days):
        return None
    growth = 1.0
    for k in range(t_index + 2, t_index + 2 + h):
        pct = (pct_by_day.get(days[k]) or {}).get(sector)
        if pct is None:
            return None
        growth *= 1 + float(pct) / 100
    return (growth - 1) * 100


def build_samples(states_by_day: dict, pct_by_day: dict, days: list[str], h: int) -> list[dict]:
    """→ [{day, sector, state, ret, excess}]；excess = ret − 同日有效板块均值。"""
    index = {d: i for i, d in enumerate(days)}
    samples: list[dict] = []
    for day, states in states_by_day.items():
        if day not in index:
            continue
        rets = {s: forward_return(pct_by_day, days, index[day], s, h) for s in states}
        valid = {s: r for s, r in rets.items() if r is not None}
        if not valid:
            continue
        control = sum(valid.values()) / len(valid)
        for sector, ret in valid.items():
            samples.append({"day": day, "sector": sector, "state": states[sector],
                            "ret": ret, "excess": ret - control})
    return samples


def load_history() -> tuple[list[str], dict, dict, int]:
    import linkage_fund_radar as lfr
    import sector_history

    payloads = sector_history.list_sector_close_snapshots()
    days = [p["trade_date"] for p in payloads]
    pct_by_day = {
        p["trade_date"]: {str(it.get("sector") or ""): it.get("pct_chg") for it in p.get("items") or []}
        for p in payloads
    }
    states_by_day = {}
    ths_days = 0
    for p in payloads:
        ths_days += bool(lfr._load_ths_limit_ups(p["trade_date"]))
        rows, _ = lfr._sector_rows(p, p["trade_date"])
        states_by_day[p["trade_date"]] = {r["sector_name"]: r["sector_state"] for r in rows}
    return days, pct_by_day, states_by_day, ths_days


def _row(label: str, st: dict) -> str:
    if "lo" not in st:
        return f"| {label} | {st['n']} | {st.get('days', 0)} | — | — | — | — | 证据不足 | — |"
    return (f"| {label} | {st['n']} | {st['days']} | {fmt(st['mean'])} | [{fmt(st['lo'])}, {fmt(st['hi'])}] | "
            f"[{fmt(st['blo'])}, {fmt(st['bhi'])}] | {fmt(st['win'], pct=True)} | **{verdict(st)}** | "
            f"{verdict(st, 'blo', 'bhi')} |")


HEADER = ("| 状态 | n | 交易日 | 均值% | 95%区间 | Bonf区间 | 胜率 | 结论 | Bonf结论 |",
          "|---|---|---|---|---|---|---|---|---|")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "audit_reports" / "six-state-audit-2026-11.md"))
    args = ap.parse_args()
    days, pct_by_day, states_by_day, ths_days = load_history()
    n_tests = len(STATES) * len(HORIZONS)

    L = ["# 联动雷达六态实证审计（2026-11）", "",
         "> **板块指数口径，不可直接交易**：只衡量六态对后续板块收益的区分度，不代表可交易 edge。",
         "> 入场 = T+1 收盘（库无开盘价，`t1_open` 的保守替代，结论偏保守）。", "",
         f"脚本：`scripts/six_state_audit.py`（只读；按交易日聚类 bootstrap {BOOT} 次，种子 {SEED}）。",
         f"样本：close 快照 {len(days)} 个交易日（{days[0] if days else '—'} → {days[-1] if days else '—'}）；"
         f"判定门槛 n≥{MIN_N}；Bonferroni 检验数 = {len(STATES)} 状态 × {len(HORIZONS)} 持有期 = {n_tests}。",
         f"ths 行业涨停数日档覆盖 {ths_days}/{len(days)} 天（{'、'.join(KNOWN_GAPS)} 为已登记缺口）；"
         "无档日加速态不可命中（止血闸），加速样本因此极少，不能据此评价加速态。",
         "判词沿用 `edge_audit`：「有 edge」= 95% 区间下限 > 0；「该退役」= 上限 < 0（对状态即显著为负，"
         "非退役建议）；其余「证据不足」。只有 Bonf 结论可作多重比较校正后的结论。",
         "收益：T+2..T+1+H 板块 `pct_chg` 复利；持有期内缺档弃计不顺延；对照臂 = 同日全部有效板块均值。", ""]

    for h in HORIZONS:
        samples = build_samples(states_by_day, pct_by_day, days, h)
        by_state = defaultdict(list)
        for s in samples:
            by_state[s["state"]].append(s)
        L += [f"## 持有 {h} 日", "",
              f"有效样本 {len(samples)} 条，信号日 {len({s['day'] for s in samples})} 个。", "",
              "### 超额收益（vs 同日全板块均值，不扣成本）", "", *HEADER]
        for state in STATES:
            pairs = [(s["day"], s["excess"]) for s in by_state[state]]
            L.append(_row(state, stats(pairs, 0.0, n_tests)))
        L += ["", f"### 绝对收益（扣往返成本 {DEFAULT_COST}%）", "", *HEADER]
        for state in STATES:
            pairs = [(s["day"], s["ret"]) for s in by_state[state]]
            L.append(_row(state, stats(pairs, DEFAULT_COST, n_tests)))
        L += ["", "### 成本敏感性（绝对收益 均值% / 结论）", "",
              "| 状态 | n | " + " | ".join(f"成本 {c}%" for c in COSTS) + " |",
              "|---|---|" + "---|" * len(COSTS)]
        for state in STATES:
            pairs = [(s["day"], s["ret"]) for s in by_state[state]]
            cells = [f"{fmt(st.get('mean'))} / {verdict(st)}" for st in (stats(pairs, c, n_tests) for c in COSTS)]
            L.append(f"| {state} | {len(pairs)} | " + " | ".join(cells) + " |")
        L.append("")

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"written {out}")


if __name__ == "__main__":
    main()
