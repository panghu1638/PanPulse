"""一次性生成 ETF→跟踪指数映射种子 backend/data/etf_index_seed.json。

2026-11-05 P1 拍板：份额只用 Tushare fund_share，etf_share_monitor 只借「按跟踪指数归并」的
映射成果（深交所拟合指数 / 中证国证字典 / 东财 INDEXCODE / 手工别名）。运行时不依赖外部仓库，
本脚本离线读取其 SQLite，产物入库后由 backend/etf_share_review.py 读取。

用法：
    python scripts/build_etf_index_seed.py "/path/to/etf_share_monitor/data/etf_shares.db"
"""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import date
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "backend" / "data" / "etf_index_seed.json"


def main(db_path: str) -> None:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    rows = conn.execute(
        "SELECT code, index_code, index_name, COALESCE(index_source, 'exchange') "
        "FROM etf_meta WHERE index_code IS NOT NULL AND index_code != '' ORDER BY code"
    ).fetchall()
    mapping = {code: [index_code, index_name or "", source or "exchange"] for code, index_code, index_name, source in rows}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    # 一行一只 ETF，便于 diff 审阅
    lines = [f"  {json.dumps(code)}: {json.dumps(value, ensure_ascii=False)}" for code, value in mapping.items()]
    header = {
        "_source": "yucl80/etf_share_monitor etf_meta（深交所拟合指数/中证国证字典/东财INDEXCODE/手工别名）",
        "_generated": date.today().isoformat(),
    }
    head = ",\n".join(f"{json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}" for k, v in header.items())
    OUT.write_text("{\n" + head + ',\n"map": {\n' + ",\n".join(lines) + "\n}\n}\n", encoding="utf-8")
    json.loads(OUT.read_text(encoding="utf-8"))  # 产物自检
    print(f"wrote {len(mapping)} mappings -> {OUT}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
