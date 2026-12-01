# -*- coding: utf-8 -*-
"""同花顺行业日档独立归档器（2026-11-03 终审拍板：归档与选股器解耦，方向 A）。

背景（联动雷达审查 P1-1）：sector_snapshots（ths 90 行业日档）原由
「板块·右侧异动」选股器（#2）在信号扫描里顺带落库；#2 于 2026-10-30
安全审查 C3 归档退役后，直写自守连坐了日档归档——档位定格 2026-10-29，
联动雷达板块涨停数全缺、watchlist THS 兜底断供。退役的是选股器，
不该连坐数据归档：本模块只做「取数 + 落库」，不读写 screeners /
screener_picks，与 archived 状态彻底无关。

- 取数：复用 sector_screener._fetch_ths_sector_data（ths_session 共享
  会话池，三族兜底纪律在 ths_session 内部；miss 白名单不硬配）；
- 落库：同表同构（sector_snapshots），当日 DELETE+INSERT 幂等重写，
  读方（linkage_fund_radar 涨停数 / watchlist_monitor THS 兜底 /
  _recent_avg_limit_ups 历史链）零改动；
- 归属日：复用 sector_screener 的交易日+时钟判定与盘中未定型拒绝闸
  （thsdk 快照无日期参数，只允许归快照归属的最新交易日，禁补历史——
  补历史会把今天的数据写进历史快照，污染 avg5 计算链）。

调度：signal_screener 错峰链 15:50 槽位由退役选股器的 sync_sector_today
换成本模块 archive_ths_industry_daily（2026-11-03 止血 + 复活双动作）；
sync_sector_today 本体保留（手动 API /scan/sector 仍可用，自守照旧）。
"""
from __future__ import annotations

import logging
from contextlib import closing

from db import get_conn

logger = logging.getLogger("ths_industry_archive")


def archive_ths_industry_daily(trade_date_compact: str | None = None) -> dict:
    """拉取 ths 行业实时快照并归档为当日日档（幂等）。

    与选股器状态无关：screeners 表怎么归档都不影响本归档继续落库。
    返回 {"date": iso, "added": 行数, "total": 行数}（total 与 added 同值，
    兼容错峰链记账日志；不带 screener_id，不会写 scan_gate_blocks）。
    """
    import sector_screener as ss

    snapshot_day = ss._resolve_snapshot_trade_day()
    td = trade_date_compact or snapshot_day
    if trade_date_compact and trade_date_compact != snapshot_day:
        # 与原选股器同闸：thsdk 快照仅支持归属最新交易日，禁补历史
        raise ss.ScanDataUnavailable(
            f"thsdk 行业快照仅支持快照归属最新交易日（现为 {snapshot_day}），"
            f"不支持补档 {trade_date_compact}——会污染快照历史",
        )
    td_iso = f"{td[:4]}-{td[4:6]}-{td[6:8]}"

    sectors = ss._fetch_ths_sector_data()
    if not sectors:
        raise ss.ScanDataUnavailable("thsdk returned no sector data")

    with closing(get_conn()) as conn:
        ss._ensure_snapshots_table(conn)
        stored = ss._store_snapshots(conn, td_iso, sectors)
    logger.info("ths_industry_archived date=%s rows=%s", td_iso, stored)
    return {"date": td_iso, "added": stored, "total": stored}
