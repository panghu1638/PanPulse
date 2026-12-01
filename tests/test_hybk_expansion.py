"""涨停池 hybk 截断行业名补全（汽车零部→汽车零部件）的纯离线单测。

映射表由 m:90+t:2 全量行业板块生成（2026-08-24，107 条）；本文件不触网，
只锁行为：已知映射、歧义跳过、结构不变量、未知原样兜底。
"""
import re

import pytest

from tushare_client import _HYBK_FULLNAMES, _expand_hybk_name


def test_known_truncations_expand_to_full_board_names():
    # 2026-08-24 实盘涨停池出现过的全部截断名
    assert _expand_hybk_name("汽车零部") == "汽车零部件"
    assert _expand_hybk_name("家电零部") == "家电零部件"
    assert _expand_hybk_name("农产品加") == "农产品加工"
    assert _expand_hybk_name("房地产开") == "房地产开发"
    assert _expand_hybk_name("自动化设") == "自动化设备"


def test_unknown_and_full_names_pass_through_unchanged():
    assert _expand_hybk_name("电池") == "电池"
    assert _expand_hybk_name("化学制药") == "化学制药"
    assert _expand_hybk_name("未来新板") == "未来新板"
    assert _expand_hybk_name("") == ""
    assert _expand_hybk_name(None) == ""


@pytest.mark.parametrize("key,value", sorted(_HYBK_FULLNAMES.items()))
def test_mapping_structure_invariants(key: str, value: str):
    # 键=4字截断名、值=更长全名、映射不退化成自映射、值不带申万层级后缀
    assert len(key) == 4
    assert len(value) > 4
    assert key != value
    assert not re.search(r"[ⅠⅡⅢ]$", value)


def test_ambiguous_prefixes_excluded():
    # 同 4 字前缀指向多个板块（剥Ⅰ/Ⅱ/Ⅲ后基名不唯一）的键不进表，原样返回
    for ambiguous in ("其他化学", "其他专业", "集成电路"):
        assert ambiguous not in _HYBK_FULLNAMES
        assert _expand_hybk_name(ambiguous) == ambiguous
