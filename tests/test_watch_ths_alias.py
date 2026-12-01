# -*- coding: utf-8 -*-
"""板块对照 THS 名对照链兜底（2026-10-08 断供期收尾）。

场景：东财 push2 断供期间，盯单行业只能走 tushare stock_basic 补源——
但那是申万式分类（电器仪表/出版业），与板块池（东财口径）和 THS 90
行业池（同花顺口径）都对不上，板块对照列照样失配。

方案：board_pct_map 失配时，行级 industry 走 tushare→THS 对照表再试一
次（对照关系来自两套 110 申万名 × 90 THS 名的精确/唯一包含匹配 + 高
置信度人工核对；拿不准的不进表——失配行照旧显示「无对照」不硬凑）。

对照表只做兜底查询用，不改 DB 存值——东财恢复后 f100 实时值自动接管
为权威口径（_build_snapshot 的 industry 取值链：f100 优先、DB 兜底）。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import watchlist_monitor as wm


def test_lookup_tushare_industry_in_ths_pool_exact():
    """申万名与 THS 池同名（半导体/白酒）→ 直接命中。"""
    pct_map = {"半导体": -2.9, "白酒": 2.8}
    assert wm._lookup_board_pct("半导体", pct_map) == -2.9


def test_lookup_tushare_industry_via_alias_map():
    """申万名≠THS 名 → 对照表转译后再查（种植业→种植业与林业）。"""
    pct_map = {"种植业与林业": 2.4}
    assert wm._lookup_board_pct("种植业", pct_map) == 2.4


def test_lookup_industry_unmatched_returns_none():
    """对照表也没有 → None（行级「无板块对照」，不硬凑）。"""
    assert wm._lookup_board_pct("不存在的行业", {"白酒": 1.0}) is None


def test_lookup_empty_and_none_safe():
    assert wm._lookup_board_pct("", {"白酒": 1.0}) is None
    assert wm._lookup_board_pct(None, {"白酒": 1.0}) is None
