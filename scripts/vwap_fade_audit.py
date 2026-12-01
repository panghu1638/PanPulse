"""分时均价偏离回归·前向验证审计（只读）。

口径：
- 只用研究样本（in_universe=1）且可交易（tradable=1）的影子账本行；
- 前向起点 2026-11-23，之前为设计用样本内，单列不入裁决；
- 主指标 超额 − 往返成本（默认 0.2%，附 0.1/0.3），按交易日聚类 bootstrap，Bonferroni n=4；
- 前向交易日 <20 只报「攒样本中」；
- 附「绝对」行 = 做T真实盈亏（卖臂取反）− 成本，只作对照不入裁决（超额正、绝对负 = 只是少亏）。

用法：backend/.venv/bin/python scripts/vwap_fade_audit.py [--db backend/reviews.db] [--out audit_reports/vwap-fade.md]
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))
import edge_audit  # noqa: E402
import vwap_fade  # noqa: E402

ARM_NAMES = {
    "buy_norm": "低吸·归一(0.5×振幅)",
    "sell_norm": "高抛·归一(0.5×振幅)",
    "buy_fixed3": "低吸·固定3%",
    "sell_fixed3": "高抛·固定3%",
}


def _line(label: str, s: dict) -> str:
    f = edge_audit.fmt
    return (f"| {label} | {s.get('n', 0)} | {s.get('days', 0)} | {f(s.get('mean'))} | "
            f"[{f(s.get('lo'))}, {f(s.get('hi'))}] | {f(s.get('win'), 0, pct=True)} |")


def render(rows: list[dict]) -> str:
    out = ["# 分时均价偏离回归·前向验证审计", "",
           f"前向起点 {vwap_fade.FORWARD_START}；成本 {edge_audit.DEFAULT_COST}%；"
           f"裁决门槛 ≥{vwap_fade.MIN_DAYS} 个前向交易日 + n≥{edge_audit.MIN_N}，Bonferroni n={vwap_fade.N_TESTS}。", ""]
    for cost in edge_audit.COSTS:
        summary = vwap_fade.audit_summary(rows, cost)
        out += [f"## 成本 {cost}%", "",
                "| 臂/分组 | n | 交易日 | 均值%（超额/绝对） | 95%区间 | 胜率 |", "|---|---|---|---|---|---|"]
        for arm, s in summary.items():
            name = ARM_NAMES[arm]
            out.append(_line(f"{name}·样本内", s["in_sample"]))
            out.append(_line(f"{name}·样本内·绝对", s["in_sample_abs"]))
            out.append(_line(f"{name}·前向", s["forward"]))
            out.append(_line(f"{name}·前向·绝对", s["forward_abs"]))
            out.append(_line(f"{name}·前向上涨日", s["up_days"]))
            out.append(_line(f"{name}·前向下跌日", s["down_days"]))
            out.append(f"| **{name} 裁决** | {s['verdict']} | | | | |")
        out.append("")
    return "\n".join(out)


def load(db: str) -> list[dict]:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(
            "SELECT trade_date, arm, excess_pct, ret_pct, base_pct, tradable, in_universe FROM vwap_fade_signals"
        )]
    finally:
        conn.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(ROOT / "backend" / "reviews.db"))
    ap.add_argument("--out")
    args = ap.parse_args()
    text = render(load(args.db))
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
