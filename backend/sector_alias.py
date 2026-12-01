"""东方财富板块名 → 同花顺口径显示名。

数据层（快照、差分、历史比对）始终存东财原名——资金数据来自东财，
板块代码是东财的，换名会破坏跨时点匹配。本模块只在展示层调用：
API 序列化时附带 sector_display，前端与推送优先用它。

映射来源：同花顺行业140个 + 概念361个（q.10jqka.com.cn/thshy、/gn）
与东财行业/概念列表逐一比对后的高置信度人工表；对不上的细分行业
（东财拆得比同花顺细，如 数字芯片设计）保留东财原名。
"""
from __future__ import annotations

import re

# 高置信度人工映射：东财名 → 同花顺名。
# 只收两家确实指同一板块的条目；拿不准的不进表（保留原名好过硬翻）。
_EM_TO_THS_EXACT: dict[str, str] = {
    # ---- 东财带Ⅱ级后缀的行业 → 同花顺同名行业 ----
    "银行Ⅱ": "银行",
    "白酒Ⅱ": "白酒",
    "证券Ⅱ": "证券",
    "保险Ⅱ": "保险",
    "中药Ⅱ": "中药",
    "军工电子Ⅱ": "军工电子",
    "油气开采Ⅱ": "油气开采及服务",
    "调味发酵品Ⅱ": "调味发酵品",
    "航海装备Ⅱ": "航海装备",
    "航空装备Ⅱ": "军工装备",
    "能源金属Ⅱ": "能源金属",
    # ---- 行业叫法差异 ----
    "煤炭开采": "煤炭开采加工",
    "普钢": "钢铁",
    "乘用车": "汽车整车",
    "炼化及贸易": "石油加工贸易",
    "通信终端及配件": "通信设备",
    "通信线缆及配套": "通信设备",
    "通信网络设备及器件": "通信设备",
    "电信运营商": "通信服务",
    "通信应用增值服务": "通信服务",
    # ---- 概念叫法差异（同花顺口径） ----
    "CPO概念": "共封装光学(CPO)",
    "央国企改革": "央企国企改革",
    "红利股": "高股息精选",
    "PCB": "PCB概念",
    "液冷概念": "液冷服务器",
    "液冷": "液冷服务器",
    "东数西算": "东数西算(算力)",
    "毫米波": "毫米波雷达",
    "毫米波概念": "毫米波雷达",
    "机器人概念": "机器人概念",
    "存储芯片": "存储芯片",
    "IPv6": "IPv6",
    "MLOps概念": "AI智能体",
}

# 兜底规则前先剥掉的多余后缀（Ⅱ级残留、概念冗词），剥完再查一次表。
_STRIP_SUFFIXES = ("概念", "板块", "股")
_ROMAN_SUFFIX = re.compile(r"[ⅠⅡⅢ]+$")


def display_name(em_name: str | None) -> str:
    """返回同花顺口径显示名；无映射时原样返回东财名。"""
    name = str(em_name or "").strip()
    if not name:
        return name
    if name in _EM_TO_THS_EXACT:
        return _EM_TO_THS_EXACT[name]
    stripped = _ROMAN_SUFFIX.sub("", name)
    if stripped != name and stripped in _EM_TO_THS_EXACT:
        return _EM_TO_THS_EXACT[stripped]
    if name.endswith(_STRIP_SUFFIXES):
        base = name[: -len(next(s for s in _STRIP_SUFFIXES if name.endswith(s)))]
        if base and base in _EM_TO_THS_EXACT:
            return _EM_TO_THS_EXACT[base]
    return name


def display_names(names: list[str]) -> dict[str, str]:
    """批量返回显示名。同一列表内映射是多对一的（如三个通信细分都→通信设备），
    别名后显示名撞车、或与其他原名相撞的条目保留原名，保证列表内名字唯一。"""
    originals = {str(name or "").strip() for name in names if str(name or "").strip()}
    mapped = {name: display_name(name) for name in originals}
    counts: dict[str, int] = {}
    for shown in mapped.values():
        counts[shown] = counts.get(shown, 0) + 1
    result: dict[str, str] = {}
    for name, shown in mapped.items():
        collides = counts.get(shown, 0) > 1 or (shown != name and shown in originals)
        result[name] = name if collides else shown
    return result


def decorate_response(payload):
    """递归给响应里所有带 sector 字段的 dict 补 sector_display（同列表内撞名保留原名）。

    在 API 返回前调用；dict 逐层新建，不污染模块内部缓存。数据层字段一律不动。
    """
    if isinstance(payload, list):
        items = [decorate_response(item) for item in payload]
        sectors = [
            item.get("sector")
            for item in items
            if isinstance(item, dict) and isinstance(item.get("sector"), str) and item.get("sector")
        ]
        if sectors:
            name_map = display_names(sectors)
            for item in items:
                if not (isinstance(item, dict) and isinstance(item.get("sector"), str)):
                    continue
                if "sector_display" not in item:
                    sector = item["sector"]
                    item["sector_display"] = name_map.get(sector) or sector
        return items
    if isinstance(payload, dict):
        return {key: decorate_response(value) for key, value in payload.items()}
    return payload
