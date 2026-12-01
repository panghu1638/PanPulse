"""Edge 体检（只读）：各选股器 / 雷达信号 live 样本扣成本后期望值。

口径：
- 结论只用 scan_batches.sample_kind='live'；rebuilt / 无批次记录 / 影子票单列对照；
- 样本资格复用 screener_metrics.in_scope（已结算、剔一字、剔旧规·/影子·）；
- 主指标 end_return_pct − 往返成本（默认 0.2%，另给 0.1/0.3 敏感性）；
- 95% 区间 = 按交易日聚类的 bootstrap（同日票同涨同跌，逐笔独立重采样会把区间算窄），
  固定种子可复现；Bonferroni 对照按检验数校正。

用法：backend/.venv/bin/python scripts/edge_audit.py [--db backend/reviews.db] [--out audit_reports/edge-audit-2026-11-data.md]
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
from screener_metrics import exclusion_reason, in_scope  # noqa: E402

# radar_signals 各类型的收益口径（market_verdict / decision_engine 等各自评估）
RADAR_BASIS = {
    "market_posture": "次日强势股溢价（情绪指标，不可交易）",
    "decision_verdict": "板块指数收益（非个股）",
    "contrarian_mainline": "板块指数收益（非个股）",
    "sector_mainline": "板块指数收益（非个股）",
    "etf_repair": "ETF 收益（可交易）",
    "hot_money_watch": "个股收益（可交易）",
}

COSTS = (0.1, 0.2, 0.3)
DEFAULT_COST = 0.2
MIN_N = 50
MIN_DAYS = 20  # 2026-11-27 宪法第 2.4 条补齐：聚类 bootstrap 至少覆盖 20 个交易日才允许下结论
BOOT = 10000
SEED = 20261103


def _clusters(pairs: list[tuple[str, float]], cost: float) -> tuple[np.ndarray, np.ndarray]:
    sums: dict[str, float] = defaultdict(float)
    counts: dict[str, int] = defaultdict(int)
    for day, value in pairs:
        sums[day] += value - cost
        counts[day] += 1
    days = sorted(sums)
    return np.array([sums[d] for d in days]), np.array([counts[d] for d in days], dtype=float)


def ci(sums: np.ndarray, counts: np.ndarray, alpha: float) -> tuple[float, float]:
    rng = np.random.default_rng(SEED)
    idx = rng.integers(0, len(sums), size=(BOOT, len(sums)))
    means = sums[idx].sum(axis=1) / counts[idx].sum(axis=1)
    return float(np.quantile(means, alpha / 2)), float(np.quantile(means, 1 - alpha / 2))


def needed_days(sums: np.ndarray, counts: np.ndarray) -> int | None:
    """区间下/上限越过 0 约需的交易日数（按日均值方差粗估）。"""
    if len(sums) < 2:
        return None
    day_means = sums / counts
    mean, sd = float(sums.sum() / counts.sum()), float(day_means.std(ddof=1))
    if mean == 0 or sd == 0:
        return None
    return int(np.ceil((1.96 * sd / abs(mean)) ** 2))


def stats(pairs: list[tuple[str, float]], cost: float, n_tests: int) -> dict:
    v = np.asarray([p[1] for p in pairs], dtype=float) - cost
    n = len(v)
    out = {"n": n}
    if n < 2:
        return out
    sums, counts = _clusters(pairs, cost)
    out["days"] = len(sums)
    if len(sums) < 2:
        return out
    wins, losses = v[v > 0], v[v <= 0]
    lo, hi = ci(sums, counts, 0.05)
    blo, bhi = ci(sums, counts, 0.05 / n_tests)
    out.update(
        mean=float(v.mean()), median=float(np.median(v)), lo=lo, hi=hi, blo=blo, bhi=bhi,
        win=len(wins) / n * 100,
        avg_win=float(wins.mean()) if len(wins) else None,
        avg_loss=float(losses.mean()) if len(losses) else None,
        needed=needed_days(sums, counts),
    )
    if out["avg_win"] is not None and out["avg_loss"]:
        out["payoff"] = out["avg_win"] / abs(out["avg_loss"])
    return out


def verdict(s: dict, lo: str = "lo", hi: str = "hi") -> str:
    if s["n"] < MIN_N or s.get("days", 0) < MIN_DAYS or lo not in s:
        return "样本不足"
    if s[lo] > 0:
        return "有 edge"
    if s[hi] < 0:
        return "该退役"
    return "证据不足"


def fmt(x, nd=2, pct=False) -> str:
    if x is None:
        return "—"
    return f"{x:+.{nd}f}" if not pct else f"{x:.0f}%"


def load(db: str):
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    posture = {r[0]: r[1] or "" for r in conn.execute(
        "SELECT trade_date, posture_class FROM market_pulse_history")}
    picks = conn.execute(
        """SELECT s.id, s.name, s.archived, s.hold_days, p.pick_date, p.end_return_pct,
                  p.next_day_return_pct, p.end_excess_pct, p.settled, p.unbuyable, p.note,
                  COALESCE(b.sample_kind, 'none') AS kind
           FROM screener_picks p JOIN screeners s ON s.id = p.screener_id
           LEFT JOIN scan_batches b ON b.screener_id = p.screener_id AND b.pick_date = p.pick_date"""
    ).fetchall()
    radar = conn.execute(
        """SELECT signal_type, signal_date, end_return_pct, next_day_return_pct,
                  t1_end_return_pct, t1_next_day_return_pct, COALESCE(tradable, 1) AS tradable, settled
           FROM radar_signals"""
    ).fetchall()
    conn.close()
    return posture, picks, radar


def row_line(label: str, st: dict) -> str:
    if "lo" not in st:
        return f"| {label} | {st['n']} | {st.get('days', 0)} | — | — | — | — | — | — | — | 证据不足 | — |"
    return (
        f"| {label} | {st['n']} | {st['days']} | {fmt(st['mean'])} | [{fmt(st['lo'])}, {fmt(st['hi'])}] | "
        f"[{fmt(st['blo'])}, {fmt(st['bhi'])}] | {fmt(st['win'], pct=True)} | {fmt(st['avg_win'])} | "
        f"{fmt(st['avg_loss'])} | {st.get('payoff', 0):.2f} | **{verdict(st)}** | {verdict(st, 'blo', 'bhi')} |")


HEADER = ("| 选股器 | n | 交易日 | 期望% | 95%区间 | Bonf区间 | 胜率 | 均盈 | 均亏 | 盈亏比 | 结论 | Bonf结论 |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(ROOT / "backend" / "reviews.db"))
    ap.add_argument("--out", default=str(ROOT / "audit_reports" / "edge-audit-2026-11-data.md"))
    args = ap.parse_args()
    posture, picks, radar = load(args.db)

    meta: dict[int, dict] = {}
    excluded = defaultdict(lambda: defaultdict(int))
    live, other = defaultdict(list), defaultdict(lambda: defaultdict(list))
    nextday, excess = defaultdict(list), defaultdict(list)
    by_posture = defaultdict(lambda: defaultdict(list))
    by_month = defaultdict(lambda: defaultdict(list))
    shadow = defaultdict(list)
    for r in picks:
        sid, day = r["id"], r["pick_date"]
        meta[sid] = {"name": r["name"], "archived": r["archived"], "hold": r["hold_days"]}
        if (exclusion_reason(r) == "shadow" and r["settled"] and not r["unbuyable"]
                and r["end_return_pct"] is not None):
            shadow[sid].append((day, r["end_return_pct"]))
        if not in_scope(r):
            excluded[sid]["不在池(未结算/一字/旧规/影子)"] += 1
            continue
        if r["end_return_pct"] is None:
            excluded[sid]["缺收益"] += 1
            continue
        pair = (day, r["end_return_pct"])
        if r["kind"] != "live":
            other[sid][r["kind"]].append(pair)
            continue
        live[sid].append(pair)
        if r["next_day_return_pct"] is not None:
            nextday[sid].append(r["next_day_return_pct"])
        if r["end_excess_pct"] is not None:
            excess[sid].append(r["end_excess_pct"])
        by_posture[sid][posture.get(day) or "未标注"].append(pair)
        by_month[sid][day[:7]].append(pair)

    rad_tradable = defaultdict(list)
    rad_non_tradable = defaultdict(list)
    for r in radar:
        if not r["settled"]:
            continue
        if int(r["tradable"] or 0) == 1:
            if r["t1_end_return_pct"] is not None:
                rad_tradable[r["signal_type"]].append((r["signal_date"], float(r["t1_end_return_pct"])))
        elif r["end_return_pct"] is not None:
            rad_non_tradable[r["signal_type"]].append((r["signal_date"], float(r["end_return_pct"])))

    def _eligible(pairs: list[tuple[str, float]]) -> bool:
        return len(pairs) >= MIN_N and len({d for d, _ in pairs}) >= MIN_DAYS

    n_tests = max(
        1,
        sum(1 for v in live.values() if _eligible(v))
        + sum(1 for v in shadow.values() if _eligible(v))
        + sum(1 for v in rad_tradable.values() if _eligible(v)),
    )
    order = sorted(meta, key=lambda s: -len(live[s]))
    main_stats = {s: stats(live[s], DEFAULT_COST, n_tests) for s in order}

    def name(s):
        m = meta[s]
        return f"#{s} {m['name']}" + ("（已退役）" if m["archived"] else "") + f" · 持有{m['hold']}日"

    L = ["# Edge 体检报告（2026-11）", "",
         f"脚本：`scripts/edge_audit.py`（只读 `mode=ro`，按交易日聚类 bootstrap {BOOT} 次，种子 {SEED}）。",
         f"口径：`in_scope` 资格 · 持有期末收益 `end_return_pct` − 往返成本 {DEFAULT_COST}% · "
         f"判定门槛 n≥{MIN_N} 且 交易日≥{MIN_DAYS} · Bonferroni 校正检验数 = {n_tests}（过门槛的可交易组数）。", "",
         "## 1. live 总表（成本 0.2%）", "", *HEADER]
    for s in order:
        L.append(row_line(name(s), main_stats[s]))

    L += ["", "## 2. 影子票（note 以「影子·」开头：实时前向记录、未进 live 战绩；已结算、剔一字）", "", *HEADER]
    for s in sorted(shadow, key=lambda s: -len(shadow[s])):
        L.append(row_line(name(s), stats(shadow[s], DEFAULT_COST, n_tests)))

    L += ["", "## 3. 成本敏感性（live，期望% / 结论）", "",
          "| 选股器 | n | " + " | ".join(f"成本 {c}%" for c in COSTS) + " |",
          "|---|---|" + "---|" * len(COSTS)]
    for s in order:
        if len(live[s]) < 2:
            continue
        cells = [f"{fmt(st.get('mean'))} / {verdict(st)}"
                 for st in (stats(live[s], c, n_tests) for c in COSTS)]
        L.append(f"| {name(s)} | {len(live[s])} | " + " | ".join(cells) + " |")

    L += ["", "## 4. 辅助指标（live，未扣成本）", "",
          "| 选股器 | 次日收益均值 | 次日胜率 | 期末超额均值(vs 基准) | 下结论约需交易日≈ |", "|---|---|---|---|---|"]
    for s in order:
        if len(live[s]) < 2:
            continue
        nd, ex = np.asarray(nextday[s] or [np.nan]), np.asarray(excess[s] or [np.nan])
        need = main_stats[s].get("needed")
        L.append(f"| {name(s)} | {fmt(float(np.nanmean(nd)))} | {fmt(float(np.mean(nd > 0) * 100), pct=True)} | "
                 f"{fmt(float(np.nanmean(ex)))} | {need if need else '—'} |")

    for title, seg in (("## 5. 按市场姿态分段（live，成本 0.2%，期望% / n / 95%区间；✅❌ 需 n≥20）", by_posture),
                       ("## 6. 按月分段（live，成本 0.2%，期望% / n）", by_month)):
        keys = sorted({k for s in order for k in seg[s]})
        L += ["", title, "", "| 选股器 | " + " | ".join(keys) + " |", "|---|" + "---|" * len(keys)]
        for s in order:
            if len(live[s]) < 2:
                continue
            cells = []
            for k in keys:
                v = seg[s].get(k, [])
                st = stats(v, DEFAULT_COST, n_tests)
                if "lo" not in st:
                    cells.append(f"n={len(v)}")
                    continue
                tag = " ✅" if st["n"] >= 20 and st["lo"] > 0 else " ❌" if st["n"] >= 20 and st["hi"] < 0 else ""
                cells.append(f"{fmt(st['mean'])} / {st['n']}"
                             + (f" / [{fmt(st['lo'])},{fmt(st['hi'])}]{tag}" if seg is by_posture else ""))
            L.append(f"| {name(s)} | " + " | ".join(cells) + " |")

    L += ["", "## 7. 对照：rebuilt / 无批次记录样本与剔除计数", "",
          "| 选股器 | rebuilt n / 期望% | 无批次记录 n / 期望% | 剔除 |", "|---|---|---|---|"]
    for s in order:
        def cell(k):
            v = other[s].get(k, [])
            return f"{len(v)} / {fmt(float(np.mean([p[1] for p in v])) - DEFAULT_COST)}" if v else "0"
        ex = "；".join(f"{k} {n}" for k, n in excluded[s].items()) or "—"
        L.append(f"| {name(s)} | {cell('rebuilt')} | {cell('none')} | {ex} |")

    L += ["", "## 8.1 雷达信号 · 可交易轨（tradable=1，T+1 开盘买入 `t1_end_return_pct` − 成本 0.2%，纳入 Bonferroni 校正）", "",
          "| signal_type | 收益口径 | n | 交易日 | 期望% | 95%区间 | Bonf区间 | 胜率 | 结论 | Bonf结论 |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for t, v in sorted(rad_tradable.items(), key=lambda kv: -len(kv[1])):
        st = stats(v, DEFAULT_COST, n_tests)
        if "lo" not in st:
            L.append(f"| {t} | {RADAR_BASIS.get(t, '未核实')} | {st['n']} | {st.get('days', 0)} | — | — | — | — | 样本不足 | — |")
            continue
        L.append(
            f"| {t} | {RADAR_BASIS.get(t, '未核实')} | {st['n']} | {st['days']} | {fmt(st['mean'])} | "
            f"[{fmt(st['lo'])}, {fmt(st['hi'])}] | [{fmt(st['blo'])}, {fmt(st['bhi'])}] | "
            f"{fmt(st['win'], pct=True)} | **{verdict(st)}** | {verdict(st, 'blo', 'bhi')} |"
        )

    L += ["", "## 8.2 雷达信号 · 非可交易参考轨（tradable=0，板块指数/情绪指标，不扣交易成本，不下交易 edge 结论）", "",
          "| signal_type | 收益口径 | n | 交易日 | 均值% | 95%区间 | 正向占比 | 说明 |",
          "|---|---|---|---|---|---|---|---|"]
    for t, v in sorted(rad_non_tradable.items(), key=lambda kv: -len(kv[1])):
        st = stats(v, 0.0, 1)
        if "lo" not in st:
            continue
        L.append(f"| {t} | {RADAR_BASIS.get(t, '未核实')} | {st['n']} | {st['days']} | {fmt(st['mean'])} | "
                 f"[{fmt(st['lo'])}, {fmt(st['hi'])}] | {fmt(st['win'], pct=True)} | 非可交易口径（仅描述参考） |")

    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"written {args.out}")


if __name__ == "__main__":
    main()
