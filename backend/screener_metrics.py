"""选股器样本资格单源（2026-10-17 Phase 1-C 联审拍板，brief 移交 Pi 落地）。

背景：同一套「已结算 / 剔一字 / 剔旧规· / 剔影子·」资格过滤曾复制在
五处（_compute_stats / _group_attribution / regime_stats / screener_t1_stats /
compute_regime_labels），2026-09-18 P2-10（commit f00de80）是第五处漏配的
实锤；2026-10-17 复核再实锤 router 完全没有旧规/影子过滤——197 张旧规/
影子·已结算票混进 active 器的路由标签。本模块收敛为**全仓唯一实现**。

本轮只统一「样本资格」；聚合字段、分桶维度、舍入口径（各消费方差异）
原样保留——T+1（证据卡）/ T+2（盘面路由）双口径分裂是**待拍板的设计
不一致**，本轮只在接口/前端显式标注 exit_basis，禁止顺手统一。
"""
from __future__ import annotations

import statistics


def exclusion_reason(row) -> str | None:
    """样本资格排除原因：'legacy'（旧规·）/ 'shadow'（影子·）/ 'unbuyable'
    （一字未买）/ None（在池）。

    兼容 sqlite3.Row 与 dict（两者都有 .keys()）。settled 不在本函数——
    是否要求已结算是消费方的聚合门槛（_compute_stats 曲线含未结算行），
    由 in_scope(require_settled=) 控制。
    """
    keys = row.keys()
    if "note" in keys:
        note = str(row["note"] or "")
        if note.startswith("旧规·"):
            return "legacy"
        if note.startswith("影子·"):
            return "shadow"
    if "unbuyable" in keys and int(row["unbuyable"] or 0):
        return "unbuyable"
    return None


def has_scan_batches_table(conn) -> bool:
    """判断当前 SQLite 库是否包含 scan_batches 批次表（兼容极简内存单测库）。"""
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='scan_batches' LIMIT 1"
    ).fetchone()
    return row is not None


def is_live_sample(row) -> bool:
    """判断样本是否来自真实前向 live 批次（2026-12-08 进化审 Wave 3 单源）：
    仅在行携带 sample_kind 字段时过滤，'live' 放行，'rebuilt'/'none' 剔除。"""
    keys = row.keys()
    if "sample_kind" not in keys:
        return True
    return str(row["sample_kind"] or "") == "live"


def in_scope(row, *, require_settled: bool = True, require_live: bool = False) -> bool:
    """战绩样本资格（全仓唯一实现）：

    settled=1（require_settled=False 时跳过该判）且非一字（unbuyable∈
    {0,None}）且 note 不以「旧规·」「影子·」开头；require_live=True 时
    额外要求 scan_batches.sample_kind='live'。
    """
    if require_settled and "settled" in row.keys() and not int(row["settled"] or 0):
        return False
    if require_live and not is_live_sample(row):
        return False
    return exclusion_reason(row) is None


def aggregate(rows, field: str, group_by: str | None = None) -> dict:
    """按 field 聚合在池样本：{n, win, median, mean}（win 为百分数 0-100）。

    - field 值为 None 的行剔除（与各消费方「缺超额不灌绝对」惯例一致）；
    - group_by 给定时返回 {组值: {n, win, median, mean}}，组值为 None/空串
      的行剔除（与「未知组不统计」惯例一致）；
    - 返回值不舍入——舍入精度属消费方展示口径，由调用方自行 round
      （保持各端点输出逐字节不变）。
    """
    def _stats(values: list[float]) -> dict:
        return {
            "n": len(values),
            "win": sum(1 for v in values if v > 0) / len(values) * 100 if values else None,
            "median": statistics.median(values) if values else None,
            "mean": sum(values) / len(values) if values else None,
        }

    if group_by is None:
        values = [float(r[field]) for r in rows
                  if field in r.keys() and r[field] is not None]
        return _stats(values)
    buckets: dict[str, list[float]] = {}
    for r in rows:
        key = r.get(group_by) if hasattr(r, "get") else (
            r[group_by] if group_by in r.keys() else None)
        if key is None or str(key) == "":
            continue
        if field not in r.keys() or r[field] is None:
            continue
        buckets.setdefault(str(key), []).append(float(r[field]))
    return {k: _stats(v) for k, v in buckets.items()}
