"""推票选票复合排序分（2026-10-13 联审四连：动量/在榜时长/板块软门/涨停空间）。

定位=候选雷达：只改排序不改入选门槛（PCT_MIN/MAIN_NET_MIN/AMOUNT_MIN 等
门槛一律不动，见 watchlist_push._pick_from_members）。全部软加权不设硬门：
任何因子缺失/未知一律中性（0 贡献或 1.0 系数），不改变既有占盘比主序。

合成式：

    score = (base + MOMENTUM_GAIN_PCT × momentum)
            × tenure_factor × board_quality_factor × space_factor

- base = 占盘比%（净额÷流通市值，既有主键 2026-09-17 拍板）；缺失 → -inf
  沉底（沿用既有口径，绝对额次键在接线层保留）
- momentum = speed 主权重 + 委比辅权重，各自线性归一 [0,1]（负值截 0）；
  缺失计 0 = 中性（对纯占盘比排序零扰动）
- tenure_factor：在榜越久未毕业线性衰减（首见时刻以台账 first_seen 为
  权威，重启水化不改语义）
- board_quality_factor：板块当前总在板数 < BOARD_COUNT_SOFT_FLOOR 时整
  板块乘性降一档——只降权不剔除
- space_factor：距涨停剩余空间越大权重越低（线性）；涨停上限按品种分档
  （688/30 开头 20cm、ST 5cm、其余 10cm——与前端 StockWorkspace 涨停
  判定分档同口径；北交所 30cm 在推票池已被排除，不单设档）

本模块全部纯函数：无 IO、无全局态，供 watchlist_push 接线与单测直用。
"""
from __future__ import annotations

# ---- 常量集中定义（调参只动这里） ----

# ① 动量复合分：涨速为主、委比为辅（联审拍板权重 0.7/0.3）
MOMENTUM_SPEED_WEIGHT = 0.7
MOMENTUM_COMMIT_WEIGHT = 0.3
# 5 分钟涨速归一上限（%）：2% 视为满档——涨停冲刺量级，超过截 1
SPEED_5M_NORM_MAX_PCT = 2.0
# 委比归一上限（%）：±100 为盘口极值，负值截 0
COMMIT_RATIO_NORM_MAX_PCT = 100.0
# 动量分对 base 的最大抬升（百分点）：占盘比典型量级 0~1%，0.2 为软加权
# 刻度——动量只能锦上添花，不能反客为主压过筹码锁定主序
MOMENTUM_GAIN_PCT = 0.2

# ② 在榜时长：每小时线性衰减 10%，最低降到 0.7（长驻在榜未毕业本身是
# 谨慎信号——与 _push_first_seen 注释口径一致）
TENURE_DECAY_PER_HOUR = 0.1
TENURE_FACTOR_FLOOR = 0.7

# ③ 板块质量软门：板块当前总在板数 <3 时整板块乘性降一档（联审拍板值）
BOARD_COUNT_SOFT_FLOOR = 3
BOARD_QUALITY_DOWNWEIGHT = 0.8

# ④ 距涨停空间：每 1% 剩余空间扣 3% 权重，最低 0.7
SPACE_PENALTY_PER_PCT = 0.03
SPACE_FACTOR_FLOOR = 0.7

# 涨停上限分档（%）：20cm 创业/科创、ST 5cm、其余主板 10cm
LIMIT_CAP_WIDE_PCT = 20.0
LIMIT_CAP_DEFAULT_PCT = 10.0
LIMIT_CAP_ST_PCT = 5.0


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


def momentum_score(speed_5m: float | None, commit_ratio: float | None) -> float:
    """动量复合分 ∈ [0,1]：涨速为主 + 委比为辅；任一缺失计 0（中性）。"""
    speed_part = _clamp01((speed_5m or 0.0) / SPEED_5M_NORM_MAX_PCT)
    commit_part = _clamp01((commit_ratio or 0.0) / COMMIT_RATIO_NORM_MAX_PCT)
    return (
        MOMENTUM_SPEED_WEIGHT * speed_part
        + MOMENTUM_COMMIT_WEIGHT * commit_part
    )


def tenure_factor(hours_on_list: float | None) -> float:
    """在榜时长因子：0 小时=1.0，每小时线性衰减，触底 TENURE_FACTOR_FLOOR。

    None/未知（如首见时刻缺失）= 1.0 中性。首见时刻以台账 first_seen 为
    权威（重启水化不改语义），小时数由接线层换算传入。
    """
    if hours_on_list is None or hours_on_list <= 0:
        return 1.0
    return max(TENURE_FACTOR_FLOOR, 1.0 - TENURE_DECAY_PER_HOUR * hours_on_list)


def board_quality_factor(board_limit_count: int | None) -> float:
    """板块质量软门：当前总在板数 < BOARD_COUNT_SOFT_FLOOR 整板块乘性降一档。

    只降权不剔除；None（板块计数未知）= 1.0 中性。
    """
    if board_limit_count is None:
        return 1.0
    return BOARD_QUALITY_DOWNWEIGHT if board_limit_count < BOARD_COUNT_SOFT_FLOOR else 1.0


def limit_cap_pct(code: str, name: str = "") -> float:
    """涨停上限分档：688/30 开头 20cm、ST 5cm、其余 10cm。

    code 兼容带后缀（"688001.SH"）与纯六位（"300750"）两种形态；口径与
    前端 StockWorkspace 涨停判定分档一致（北交所 30cm 推票池已排除不设）。
    """
    digits = str(code or "").split(".")[0]
    if "ST" in str(name or "").upper():
        return LIMIT_CAP_ST_PCT
    if digits.startswith(("688", "689", "30")):
        return LIMIT_CAP_WIDE_PCT
    return LIMIT_CAP_DEFAULT_PCT


def space_factor(pct_chg: float | None, code: str, name: str = "") -> float:
    """距涨停空间因子：越接近上限权重越高（1.0），剩余空间线性降权触底。

    pct 缺失/已到上限 = 1.0 / 不再降权；负剩余（超上限数据脏）按 0 计。
    """
    if pct_chg is None:
        return 1.0
    remaining = max(0.0, limit_cap_pct(code, name) - pct_chg)
    return max(SPACE_FACTOR_FLOOR, 1.0 - SPACE_PENALTY_PER_PCT * remaining)


def compose_push_rank_score(
    *,
    net_to_float_pct: float | None,
    speed_5m: float | None = None,
    commit_ratio: float | None = None,
    hours_on_list: float | None = None,
    board_limit_count: int | None = None,
    pct_chg: float | None = None,
    code: str = "",
    name: str = "",
) -> float:
    """复合排序分：base 占盘比为主键 + 四因子软加权。

    base 缺失 → -inf 沉底（沿用既有占盘比缺失沉端口径）；其余因子缺失
    一律中性，不扰动占盘比主序。
    """
    if net_to_float_pct is None:
        return float("-inf")
    momentum = momentum_score(speed_5m, commit_ratio)
    score = (
        (net_to_float_pct + MOMENTUM_GAIN_PCT * momentum)
        * tenure_factor(hours_on_list)
        * board_quality_factor(board_limit_count)
        * space_factor(pct_chg, code, name)
    )
    return score
