"""板块联动·传导榜：领涨板 → 滞后板的历史传导关系（阶段一，2026-09-30）。

口径（测试先行，tests/test_sector_linkage.py 为准）：
- 传导对是**板块级**（不是家族级——光模块→液冷这种信号聚到家族级会被抹掉）；
- 数据源：sector_radar_history.payload 的 items[].pct_chg（只读，不回写快照）；
- 领涨事件：pct_chg >= +1.5%（有力度，过滤噪声微涨）；
- 补涨：滞后板在其后 1~3 个**自身交易日**内出现 pct_chg >= +1.5%；
  不含当日——当日同涨是共振不是传导；
- 样本闸：互相关共同样本 >= 8、领涨事件 n >= 8 才给概率；
- 滞后检出：滞后 1~max_lag 互相关取 |corr| 最大（平局取更小滞后），
  lag0 是共振不进传导对；方向不对称是常态，双向都算、按强度排序；
- 双闸进榜：corr >= 0.5 且 follow_prob >= 0.55（或概率缺失但 corr >= 0.65
  的强关系列为「无概率」条目）。

与现有功能的关系（2026-09-30 查重拍板）：
- laggard_rotation_screener（补涨卡位）管「板块闸通过后选哪只票」（个股层），
  本模块管「板块之间谁传导给谁」（板块层），是其板块闸的上游证据；
- 与 hot_money 的「联动」标签（当日游资合力）口径不同：那是当日截面，
  这是跨日结构，文档互引不混用。

数据事实（2026-09-30 落库核查）：sector_radar_history 自 2026-08-06 起存，
样本 < 60 日时窗口自动收缩为 min(60, 可用样本数)，不前向填充。
"""
from __future__ import annotations

import json
import logging
import math
import time
from contextlib import closing

import tushare_client as tc
from db import get_conn

logger = logging.getLogger("sector_linkage")

# ---------------- 口径常量（单一定义处） ----------------
LEAD_THRESHOLD_PCT = 1.5     # 领涨/补涨事件的涨幅闸
MAX_LAG_DAYS = 3             # 传导滞后上限（交易日）
MIN_OVERLAP_SAMPLES = 8      # 互相关最少共同样本
MIN_LEAD_EVENTS = 8          # 概率展示的最少领涨事件数
MIN_CORR_TO_PAIR = 0.5       # 进榜最低相关
STRONG_CORR_NO_PROB = 0.65   # 概率样本不足时仍可列示的强相关线
MIN_FOLLOW_PROB = 0.55       # 有概率条目的进榜概率线
MIN_LIFT_TO_RANK = 0.10      # 条件概率须高出基准至少 10pp 才算传导增量
MAX_PAIRS_OUT = 8            # 榜单容量
WINDOW_SESSIONS = 60         # 滚动窗口目标（实际取 min(60, 可用样本)）
CACHE_TTL_SECONDS = 30 * 60  # 结果缓存 TTL（按日内容的派生计算，防重复扫全表）

# P0-2（2026-09-30 审查）：相关闸随样本量联动——n=35 时相关系数标准误
# ≈0.17，80 板 O(N²) 候选无校正下 corr>=0.5 会产出大量噪声假阳性。
# 分段：n<40 → 0.6；n>=60 → 0.5；40~59 线性过渡。
CORR_GATE_THIN = 0.6         # 薄样本闸
CORR_GATE_FULL = 0.5         # 样本充足闸（与 MIN_CORR_TO_PAIR 一致）
CORR_GATE_THIN_MAX_N = 40    # 低于此样本按薄样本闸
CORR_GATE_FULL_MIN_N = 60    # 达到此样本按充足闸
# P0-3：corr_shifts 两侧窗口样本闸（近1/3窗口>=15 点 ⇒ 全窗口 >=45）
SHIFTS_MIN_WINDOW = 45

# 先验对跷跷板（2026-10-11，硅谷101 E254「也有产区因它受益」框架启发）：
# 同一冲击有受害方也有受益方，联动不应只有正向传导边。纪律：只在
# style_rotation 科技/防守篮子这对全库先验上验证（不做 1540 对全网反向
# 搜索——薄样本下假阳性翻倍）。承压阈值 -0.5% 按 2026-10-11 真实数据
# 标定（35 日窗口：条件率 85.7% vs 基率 71.9%，-1.0% 阈值区分度归零）。
SEESAW_DROP_THRESHOLD_PCT = -0.5  # 滞后篮子等权日均 <= -0.5% 记承压
SEESAW_MIN_BASKET_MEMBERS = 2     # 篮子在宇宙内至少命中成员数，不足则该向不出


def corr_gate_for_n(n: int) -> float:
    """相关闸随共同样本量联动：薄样本提闸防多重比较假阳性。"""
    if n < CORR_GATE_THIN_MAX_N:
        return CORR_GATE_THIN
    if n >= CORR_GATE_FULL_MIN_N:
        return CORR_GATE_FULL
    span = CORR_GATE_FULL_MIN_N - CORR_GATE_THIN_MAX_N
    frac = (n - CORR_GATE_THIN_MAX_N) / span
    return CORR_GATE_THIN - frac * (CORR_GATE_THIN - CORR_GATE_FULL)


# ---------------- 机制三类标签（外部审查 P2 采纳，2026-09-30） ----------------
# 传导对操作含义不同：产业链类值得跟、风格共振类不该跟（同涨同跌是行情）、
# 其他是待解释结构。规则打标：同链种子 → industry；同家族或同风格篮子 →
# style；否则 other。链种子在前（链内成员往往也同家族，链优先级更高）。

def mechanism_of(leader: str, follower: str) -> dict:
    """传导对机制标签：{type: industry|style|other, chain?, basket?}。"""
    # ① 产业链：同一链种子内（成员直接命中链名单）
    for chain_name, members in _CHAIN_SEEDS.items():
        if leader in members and follower in members:
            return {"type": "industry", "chain": chain_name}
    # ② 风格共振：同主题家族（sector_family 规则）或同风格篮子
    import sector_family
    import style_rotation as _sr

    if sector_family.family_of(leader) == sector_family.family_of(follower):
        return {"type": "style", "family": sector_family.family_of(leader)}
    for basket, names in (
        ("technology", _sr.TECHNOLOGY_FLOW_SECTORS),
        ("defense", _sr.DEFENSE_FLOW_SECTORS),
    ):
        if leader in names and follower in names:
            return {"type": "style", "basket": basket}
    return {"type": "other"}

_statistical_sectors: set[str] | None = None


# ---------------- 纯计算层 ----------------

def _pearson(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 2:
        return 0.0
    mx = sum(xs) / n
    my = sum(ys) / n
    dx = [x - mx for x in xs]
    dy = [y - my for y in ys]
    denom = math.sqrt(sum(v * v for v in dx) * sum(v * v for v in dy))
    if denom <= 1e-12:
        return 0.0
    return sum(a * b for a, b in zip(dx, dy)) / denom


def cross_correlation(
    leader: dict[str, float],
    follower: dict[str, float],
    max_lag: int = MAX_LAG_DAYS,
    min_overlap: int = MIN_OVERLAP_SAMPLES,
) -> tuple[int, float, float] | None:
    """滞后互相关：返回 (best_lag, corr, resonance_corr)，lag>0 表示 follower 滞后 leader。

    共同日按**位置**对齐后做 lag 平移（板块自身交易日历一致时等价于按日对齐，
    且对缺日鲁棒）。lag 只取正方向（follower 滞后）。

    P0-1 修复（2026-09-30 审查）：best_lag 的搜索范围是 1~max_lag——lag0
    共振几乎总是最强相关，从 0 取最优会把「共振+传导并存」的对定在 lag0，
    随后被调用方剔除，真实 T+1 传导被共振掩盖。lag0 仅作为对照值
    （resonance_corr）返回，供展示与共振强度判断，不参与最优滞后竞争。
    """
    common = sorted(set(leader) & set(follower))
    if len(common) < min_overlap or len(common) <= max_lag:
        return None
    xs_all = [leader[d] for d in common]
    ys_all = [follower[d] for d in common]
    resonance = _pearson(xs_all, ys_all)  # lag0 对照（共振强度）
    best_lag, best = 0, -1.0
    for lag in range(1, max_lag + 1):
        xs = xs_all[: len(xs_all) - lag]
        ys = ys_all[lag:]
        if len(xs) < min_overlap:
            continue
        corr = _pearson(xs, ys)
        if corr > best:
            best, best_lag = corr, lag
    if best_lag == 0:  # 1~max_lag 全部样本不足（理论不可达，防御）
        return None
    return best_lag, best, resonance


def leadership_events(
    leader: dict[str, float], threshold: float = LEAD_THRESHOLD_PCT
) -> list[str]:
    """领涨日列表（升序）：pct_chg >= threshold 的日期。"""
    return sorted(d for d, v in leader.items() if v >= threshold)


def followup_rate(
    leader: dict[str, float],
    follower: dict[str, float],
    threshold: float = LEAD_THRESHOLD_PCT,
    window: tuple[int, int] = (1, MAX_LAG_DAYS),
    min_samples: int = MIN_LEAD_EVENTS,
) -> tuple[int, float] | None:
    """补涨概率：P(follower 在 T+1~T+3 出现 >= threshold | leader 当日领涨)。

    follower 的滞后按其**自身交易日序列**计（缺日天然鲁棒，不填充）。
    领涨事件数 < min_samples 返回 None（样本闸，只给关系不给概率）。
    """
    events = leadership_events(leader, threshold)
    if len(events) < min_samples:
        return None
    f_dates = sorted(follower)
    f_pos = {d: i for i, d in enumerate(f_dates)}
    hits = 0
    for ev in events:
        base = f_pos.get(ev)
        if base is None:
            # follower 缺领涨日：从该日之后的第一个自身交易日起算窗口
            after = [d for d in f_dates if d > ev]
            if not after:
                continue
            start_idx = f_pos[after[0]]
        else:
            start_idx = base + 1
        window_dates = set(f_dates[start_idx + window[0] - 1 : start_idx + window[1]])
        if any(follower[d] >= threshold for d in window_dates):
            hits += 1
    return len(events), hits / len(events)


# ---------------- 组装层 ----------------

def baseline_follow_rate(
    follower: dict[str, float],
    threshold: float = LEAD_THRESHOLD_PCT,
    window: tuple[int, int] = (1, MAX_LAG_DAYS),
) -> float:
    """基准概率：任意日起 T+1~T+3 出现 >= threshold 的无条件频率。

    条件概率必须对照基准才有意义（普涨市里任何板块 3 日内出现 +1.5%
    的基率可能高达 60%+，条件概率 0.9 不一定是传导，可能只是行情）。
    """
    dates = sorted(follower)
    lo, hi = window
    total = hits = 0
    for i in range(len(dates) - lo):
        win = dates[i + lo : i + hi + 1]
        if not win:
            continue
        total += 1
        if any(follower[d] >= threshold for d in win):
            hits += 1
    return hits / total if total else 0.0


# ---------------- 先验对跷跷板（观察层，永不进传导榜/信号账本） ----------------

def basket_daily_series(
    series: dict[str, dict[str, float]], members: list[str]
) -> dict[str, float]:
    """篮子等权日均序列：成员按各日实际在场者平均（动态宇宙口径）。"""
    by_day: dict[str, list[float]] = {}
    for name in members:
        for d, v in (series.get(name) or {}).items():
            try:
                by_day.setdefault(d, []).append(float(v))
            except (TypeError, ValueError):
                continue
    return {d: sum(v) / len(v) for d, v in by_day.items() if v}


def seesaw_rate(
    leader: dict[str, float],
    follower: dict[str, float],
    drop_threshold: float = SEESAW_DROP_THRESHOLD_PCT,
    window: tuple[int, int] = (1, MAX_LAG_DAYS),
) -> tuple[int, float]:
    """跷跷板条件率：P(follower 在 T+1~T+3 任一日 <= drop_threshold | leader 领涨)。

    结构与 followup_rate 同构（按 follower 自身交易日序列计窗口、缺日鲁棒），
    方向相反：follower 的「兑现」是承压下行而非补涨。观察层口径：raw
    条件率总是返回（n>=1），薄样本由调用方标注，不在此拦。
    """
    events = leadership_events(leader)
    if not events:
        return 0, 0.0
    f_dates = sorted(follower)
    f_pos = {d: i for i, d in enumerate(f_dates)}
    hits = 0
    for ev in events:
        base = f_pos.get(ev)
        if base is None:
            after = [d for d in f_dates if d > ev]
            if not after:
                continue
            start_idx = f_pos[after[0]]
        else:
            start_idx = base + 1
        window_dates = set(f_dates[start_idx + window[0] - 1 : start_idx + window[1]])
        if any(follower[d] <= drop_threshold for d in window_dates):
            hits += 1
    return len(events), hits / len(events)


def baseline_seesaw_rate(
    follower: dict[str, float],
    drop_threshold: float = SEESAW_DROP_THRESHOLD_PCT,
    window: tuple[int, int] = (1, MAX_LAG_DAYS),
) -> float:
    """跷跷板基准率：任意日起 T+1~T+3 出现 <= drop_threshold 的无条件频率。"""
    dates = sorted(follower)
    lo, hi = window
    total = hits = 0
    for i in range(len(dates) - lo):
        win = dates[i + lo : i + hi + 1]
        if not win:
            continue
        total += 1
        if any(follower[d] <= drop_threshold for d in win):
            hits += 1
    return hits / total if total else 0.0


def build_seesaw_pairs(
    series: dict[str, dict[str, float]],
) -> list[dict]:
    """科技×防守先验对的双向跷跷板观察（纯计算，单测入口）。

    lift 只在领涨事件 n >= MIN_LEAD_EVENTS 时给出（与传导榜概率闸同纪律）；
    薄样本给 raw 条件率 + thin_sample=True，仅列示不产生信号。
    """
    import style_rotation as _sr

    baskets = {
        "technology": (
            "科技篮", [m for m in _sr.TECHNOLOGY_FLOW_SECTORS if m in series]
        ),
        "defense": (
            "防守篮", [m for m in _sr.DEFENSE_FLOW_SECTORS if m in series]
        ),
    }
    available = {
        key: (label, members, basket_daily_series(series, members))
        for key, (label, members) in baskets.items()
        if len(members) >= SEESAW_MIN_BASKET_MEMBERS
    }
    pairs: list[dict] = []
    for lkey, (llabel, lmembers, lseries) in available.items():
        for fkey, (flabel, fmembers, fseries) in available.items():
            if lkey == fkey:
                continue
            n_events, prob = seesaw_rate(lseries, fseries)
            baseline = round(baseline_seesaw_rate(fseries), 3)
            thick = n_events >= MIN_LEAD_EVENTS
            pairs.append(
                {
                    "leader": llabel,
                    "follower": flabel,
                    "leader_members": lmembers,
                    "follower_members": fmembers,
                    "n_lead_events": n_events,
                    "drop_prob": round(prob, 3),
                    "baseline_prob": baseline,
                    "lift": round(prob - baseline, 3) if thick else None,
                    "thin_sample": not thick,
                }
            )
    pairs.sort(key=lambda p: (-(p["lift"] if p["lift"] is not None else -9), p["leader"]))
    return pairs


def seesaw_payload(series: dict[str, dict[str, float]]) -> dict:
    """跷跷板观察区输出（含口径注，纯计算）。"""
    return {
        "pairs": build_seesaw_pairs(series),
        "notes": [
            "先验对=style_rotation 科技/防守风格篮子（等权日均），不做全网反向搜索",
            "承压=滞后篮 T+1~T+3 任一日等权日均 <= -0.5%；扣任意日无条件基率后才是跷跷板增量",
            "观察层：永不进传导统计与信号账本；领涨事件 n<8 为薄样本，只列示不产生信号",
        ],
    }


def _market_median_by_date(series: dict[str, dict[str, float]]) -> dict[str, float]:
    """每日全市场中位涨幅（混杂标注①的普涨基线，纯计算）。"""
    import statistics

    by_day: dict[str, list[float]] = {}
    for s in series.values():
        for d, v in s.items():
            by_day.setdefault(d, []).append(v)
    return {d: statistics.median(v) for d, v in by_day.items() if v}


def _pair_confounds(
    series: dict[str, dict[str, float]],
    leader: str,
    event_dates: list[str],
    market_med: dict[str, float],
    fam_of: dict[str, str],
    threshold: float = LEAD_THRESHOLD_PCT,
) -> dict:
    """传导对混杂标注（E254 归因切割启发，纯计算）。

    lift 扣过基率后仍可能混着两类竞争性解释，逐对列出供人工归因切割：
    - market_med_pct_events：领涨事件日的全市场中位涨幅——中位 >= +0.5%
      说明条件率里有普涨日的贡献；
    - family_co_lead_rate：领涨事件日同家族其他板也 >= 阈值的存在比率——
      接近 1 时是家族共振日在喂样本，不是这一对的独立传导。
    """
    if not event_dates:
        return {
            "market_med_pct_events": None,
            "family_co_lead_rate": None,
            "family": fam_of.get(leader, ""),
        }
    meds = [market_med[d] for d in event_dates if d in market_med]
    family = fam_of.get(leader, "")
    fam_others = [
        n for n in series if n != leader and family and fam_of.get(n) == family
    ]
    co = sum(
        1
        for d in event_dates
        if any(
            (series[n].get(d) is not None and series[n][d] >= threshold)
            for n in fam_others
        )
    )
    return {
        "market_med_pct_events": round(sum(meds) / len(meds), 2) if meds else None,
        "family_co_lead_rate": round(co / len(event_dates), 3),
        "family": family,
    }


def build_conduction_pairs(
    series: dict[str, dict[str, float]],
    threshold: float = LEAD_THRESHOLD_PCT,
    max_lag: int = MAX_LAG_DAYS,
    min_samples: int = MIN_OVERLAP_SAMPLES,
) -> list[dict]:
    """多板块序列 → 传导榜。

    双闸：corr >= corr_gate_for_n(共同样本)（相关闸，薄样本提闸，
    P0-2），且（follow_prob >= MIN_FOLLOW_PROB 或 corr >=
    STRONG_CORR_NO_PROB）。lag0 共振剔除。
    lift 闸：follow_prob - baseline_prob >= MIN_LIFT_TO_RANK（条件概率须
    高于无条件基准才叫传导，普涨市的行情共性不算）。
    排序：lift 降序为主，同分按 follow_prob、corr 降序。
    """
    names = sorted(series)
    candidates: list[dict] = []
    for i, a in enumerate(names):
        for b in names:
            if a == b:
                continue
            cc = cross_correlation(series[a], series[b], max_lag=max_lag, min_overlap=min_samples)
            if cc is None:
                continue
            lag, corr, resonance = cc
            n_overlap = len(set(series[a]) & set(series[b]))
            if lag == 0 or corr < corr_gate_for_n(n_overlap):
                continue
            fu = followup_rate(
                series[a], series[b], threshold=threshold,
                window=(1, max_lag), min_samples=MIN_LEAD_EVENTS,
            )
            if fu:
                n_events, prob = fu
            else:
                n_events = len(leadership_events(series[a], threshold))
                prob = None
            if prob is not None and prob < MIN_FOLLOW_PROB and corr < STRONG_CORR_NO_PROB:
                continue
            baseline = round(
                baseline_follow_rate(
                    series[b], threshold=threshold, window=(1, max_lag)
                ),
                3,
            )
            # lift 闸：条件概率不高于基准的关系是「行情共性」不是传导。
            # 真实冒烟（2026-09-30，35 样本）：8 对里 5 对 lift<=0——普涨市里
            # 条件概率虚高，不扣基准率全是假信号。概率样本不足的强相关条目
            # 保留列示（baseline 仍给，供人工对照），lift 判定只对有概率者生效。
            prob_value = prob if prob is not None else 0.0
            if prob is not None and (prob_value - baseline) < MIN_LIFT_TO_RANK:
                continue
            candidates.append(
                {
                    "leader": a,
                    "follower": b,
                    "best_lag": lag,
                    "corr": round(corr, 3),
                    "n_samples": n_overlap,
                    "n_lead_events": n_events,
                    "follow_prob": None if prob is None else round(prob, 3),
                    "baseline_prob": baseline,
                    "mechanism": mechanism_of(a, b),
                }
            )
    # 排序：lift 降序为主，同分按 follow_prob、corr 降序。无概率观察条目
    # （follow_prob=None）不走 lift 键——旧键在 None 时第一序退化为
    # +baseline（基率序），与观察区「相关」语义错位（2026-10-11 审查 P1）；
    # 观察组内按 corr 降序，corr 平局按共同样本多者优先（估计更可信）。
    def _pair_sort_key(p: dict) -> tuple:
        if p["follow_prob"] is not None:
            return (
                -(p["follow_prob"] - p["baseline_prob"]),
                -p["follow_prob"],
                -p["corr"],
                -(p["n_samples"] or 0),
            )
        return (0.0, 0.0, -p["corr"], -(p["n_samples"] or 0))

    candidates.sort(key=_pair_sort_key)
    ranked = candidates[:MAX_PAIRS_OUT]
    # 混杂标注（E254 归因切割启发）：每个过闸对附竞争性解释——普涨日
    # 贡献与家族共振率。家族归属读取失败降级为仅市场维度，不拦主流程。
    market_med = _market_median_by_date(series)
    fam_of: dict[str, str] = {}
    try:
        import sector_family

        fam_of = {n: sector_family.family_of(n) for n in series}
    except Exception:
        logger.warning("家族归属读取失败，混杂标注降级为仅市场维度", exc_info=True)
    for p in ranked:
        p["_leader_series"] = series[p["leader"]]  # 供 phase 归桶（输出前剥离）
        event_dates = sorted(
            d for d, v in series[p["leader"]].items() if v >= threshold
        )
        p["confounds"] = _pair_confounds(series, p["leader"], event_dates, market_med, fam_of, threshold)
    return ranked


# ---------------- 数据读取与缓存 ----------------

def _statistical_sector_names() -> set[str]:
    """统计/风格类板块名（复用 sector_family 的剔除规则，防伪传导）。"""
    global _statistical_sectors
    if _statistical_sectors is None:
        try:
            import sector_family

            pattern = sector_family._STATISTICAL_SECTOR_PATTERN
            with closing(get_conn()) as conn:
                rows = conn.execute(
                    "SELECT DISTINCT payload FROM sector_radar_history"
                ).fetchall()
            names: set[str] = set()
            for (payload,) in rows:
                try:
                    snap = json.loads(payload)
                except Exception:
                    continue
                for item in snap.get("items") or []:
                    name = str(item.get("sector") or "")
                    if name and pattern.search(name):
                        names.add(name)
            _statistical_sectors = names
        except Exception:
            logger.warning("统计板块名单读取失败，按空集处理", exc_info=True)
            _statistical_sectors = set()
    return _statistical_sectors


def load_sector_pct_series(
    window_sessions: int = WINDOW_SESSIONS,
    min_pct_history: int = 10,
    before_date: str | None = None,
) -> tuple[dict[str, dict[str, float]], list[str]]:
    """从 sector_radar_history 读板块级 pct_chg 序列。

    返回 (series, dates)：series[板块名][日期ISO] = pct_chg。
    - 只取 status='ready' 的快照（partial 覆盖率不足会污染序列）；
    - 剔除统计/风格板块；
    - 板块必须覆盖 >= min_pct_history 个交易日才纳入（防昙花一现的动态板）；
    - 窗口取最近 window_sessions 个**快照齐全**的交易日；before_date 提供
      时直接在 SQL 层取该日之前，避免「最新窗口再截断」造成历史窗口变短。
    """
    with closing(get_conn()) as conn:
        if before_date:
            rows = conn.execute(
                """SELECT trade_date, payload FROM sector_radar_history
                   WHERE snapshot_key='close' AND status='ready' AND trade_date < ?
                   ORDER BY trade_date DESC LIMIT ?""",
                (before_date, window_sessions),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT trade_date, payload FROM sector_radar_history
                   WHERE snapshot_key='close' AND status='ready'
                   ORDER BY trade_date DESC LIMIT ?""",
                (window_sessions,),
            ).fetchall()
    if not rows:
        return {}, []
    dates = sorted(r[0] for r in rows)
    skip = _statistical_sector_names()
    series: dict[str, dict[str, float]] = {}
    for trade_date, payload in rows:
        try:
            snap = json.loads(payload)
        except Exception:
            continue
        for item in snap.get("items") or []:
            name = str(item.get("sector") or "")
            pct = item.get("pct_chg")
            if not name or name in skip or pct is None:
                continue
            try:
                series.setdefault(name, {})[trade_date] = float(pct)
            except (TypeError, ValueError):
                continue
    # 覆盖率闸：动态板/昙花板剔除
    series = {
        name: s for name, s in series.items() if len(s) >= min_pct_history
    }
    return series, dates


def _load_latest_sector_pct(before_date: str | None = None) -> dict[str, float]:
    """读最新 ready close 快照的原始板块涨幅（不做10日覆盖闸）。

    只服务图谱“今日涨幅/扩散度”：动态板可能首日出现，若复用统计序列的
    覆盖率闸会把当日最强家族误滤成无数据；滚动相关仍使用覆盖闸后的序列。
    """
    query = """SELECT payload FROM sector_radar_history
               WHERE snapshot_key='close' AND status='ready'"""
    params: tuple[str, ...] = ()
    if before_date:
        query += " AND trade_date < ?"
        params = (before_date,)
    query += " ORDER BY trade_date DESC LIMIT 1"
    with closing(get_conn()) as conn:
        row = conn.execute(query, params).fetchone()
    if not row:
        return {}
    try:
        snap = json.loads(row[0])
    except (TypeError, ValueError):
        return {}
    skip = _statistical_sector_names()
    today_pct: dict[str, float] = {}
    for item in snap.get("items") or []:
        name = str(item.get("sector") or "")
        pct = item.get("pct_chg")
        if not name or name in skip or pct is None:
            continue
        try:
            today_pct[name] = float(pct)
        except (TypeError, ValueError):
            continue
    return today_pct


_linkage_cache: dict[str, tuple[float, dict]] = {}
_graph_cache: dict[str, tuple[float, dict]] = {}
_fund_flow_cache: dict[str, tuple[float, dict]] = {}
_FUND_FLOW_CACHE_TTL_SECONDS = 5 * 60
_CACHE_KEY = "overview"


def _build_linkage_overview(
    series: dict[str, dict[str, float]],
    dates: list[str],
    fallback_trade_date: str = "",
) -> dict:
    """从已加载序列组装传导榜，供总览入口与图谱复用（传导只算一次）。"""
    pairs = build_conduction_pairs(series)
    return {
        "trade_date": dates[-1] if dates else fallback_trade_date,
        "window_sessions": len(dates),
        "n_sectors": len(series),
        "pairs": pairs,
        "notes": [
            "传导对为板块级（非家族级）；领涨/补涨阈 +1.5%，滞后窗口 1~3 交易日",
            "补涨概率不含领涨当日（当日同涨是共振非传导）；样本闸 n>=8",
            "follow_prob 是条件概率，baseline_prob 是无条件基准——两者差值才是传导增量",
            f"滚动窗口 min(60, 可用样本)={len(dates)} 日（sector_radar_history 自 2026-08-06 起存）",
            "相关≠因果：榜单是历史统计关系，产业链上下游需结合领域知识判断",
        ],
    }


def get_linkage_overview(trade_date: str | None = None) -> dict:
    """传导榜总览（API 入口）：榜 + 元信息（窗口/样本/口径标注）。

    缓存 30 分钟；trade_date 指定历史日时强制重算不走缓存（历史只读不改）。
    """
    now = time.time()
    cached = _linkage_cache.get(_CACHE_KEY)
    if cached and now - cached[0] < CACHE_TTL_SECONDS and trade_date is None:
        return cached[1]
    series, dates = load_sector_pct_series()
    overview = _build_linkage_overview(series, dates, trade_date or "")
    if overview["pairs"]:
        _linkage_cache[_CACHE_KEY] = (now, overview)
    return overview


def persist_cache(trade_date: str, overview: dict) -> bool:
    """结果缓存落库（可重建的派生数据，非源数据）。

    写闸：may_persist_trade_date 仅最新可写交易日放行——缓存表只存当日
    计算结果供审计回溯，历史永不重写。
    """
    if not tc.may_persist_trade_date(trade_date):
        return False
    with closing(get_conn()) as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS sector_linkage_cache (
                trade_date TEXT PRIMARY KEY,
                payload    TEXT NOT NULL,
                updated_at TEXT DEFAULT (datetime('now','localtime'))
            )"""
        )
        conn.execute(
            """INSERT INTO sector_linkage_cache (trade_date, payload, updated_at)
               VALUES (?, ?, datetime('now','localtime'))
               ON CONFLICT(trade_date) DO UPDATE SET
                 payload=excluded.payload,
                 updated_at=datetime('now','localtime')""",
            (trade_date, json.dumps(overview, ensure_ascii=False, separators=(",", ":"))),
        )
        conn.commit()
    return True


def persist_graph_cache(trade_date: str, graph: dict) -> bool:
    """P0-4：图谱层缓存落库（可重建的派生数据，非源数据）。

    写闸与 persist_cache 相同：may_persist_trade_date 仅最新可写交易日
    放行——历史图谱由 as_of 重放按需重建，永不重写。
    """
    if not tc.may_persist_trade_date(trade_date):
        return False
    with closing(get_conn()) as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS sector_linkage_graph_cache (
                trade_date TEXT PRIMARY KEY,
                payload    TEXT NOT NULL,
                updated_at TEXT DEFAULT (datetime('now','localtime'))
            )"""
        )
        conn.execute(
            """INSERT INTO sector_linkage_graph_cache (trade_date, payload, updated_at)
               VALUES (?, ?, datetime('now','localtime'))
               ON CONFLICT(trade_date) DO UPDATE SET
                 payload=excluded.payload,
                 updated_at=datetime('now','localtime')""",
            (trade_date, json.dumps(graph, ensure_ascii=False, separators=(",", ":"))),
        )
        conn.commit()
    return True


# =====================================================================
# 联动图谱层（阶段二/三一并落地，2026-09-30 用户拍板「全做」）
# 三层：①家族相关矩阵+轮动指标 ②产业链传导 ③席位网络
# =====================================================================

# ---------------- ① 家族相关矩阵 ----------------

MATRIX_ELIGIBILITY_NOTE = f"成员板块≥2且覆盖日期≥{MIN_OVERLAP_SAMPLES}"

def family_correlation_matrix(
    series: dict[str, dict[str, float]] | None = None,
    today_pct: dict[str, float] | None = None,
) -> dict:
    """家族级相关矩阵 + 滚动相关变化 + 轮动扩散度。

    - 板块序列先按 sector_family.family_of 聚成家族序列（等权平均），
      再算 60 日(或可用窗口)皮尔逊全矩阵；
    - 滚动变化 = 近 1/3 窗口 vs 更早 2/3 窗口的相关差（齐心/分叉）；
    - 轮动扩散度 = 当日上涨家族占比(%)——扩散中 vs 收敛回主线。
    """
    import sector_family

    if series is None:
        series, _ = load_sector_pct_series()
    if len(series) < 4:
        return {
            "families": [],
            "matrix": [],
            "notes": ["样本不足（<4 板）"],
            "selection": {"total": 0, "selected": 0, "omitted": 0, "eligibility": MATRIX_ELIGIBILITY_NOTE},
        }
    fam_series: dict[str, dict[str, float]] = {}
    family_boards: dict[str, set[str]] = {}
    for name, s in series.items():
        fam = sector_family.family_of(name)
        bucket = fam_series.setdefault(fam, {})
        family_boards.setdefault(fam, set()).add(name)
        for d, v in s.items():
            bucket.setdefault(d, []).append(v)
    fam_avg = {
        fam: {d: sum(vs) / len(vs) for d, vs in bucket.items()}
        for fam, bucket in fam_series.items()
    }
    fams = sorted(
        (
            fam for fam, boards in family_boards.items()
            if len(boards) >= 2 and len(fam_avg[fam]) >= MIN_OVERLAP_SAMPLES
        ),
        key=lambda fam: (-len(family_boards[fam]), -len(fam_avg[fam]), fam),
    )
    dates_all = sorted(set().union(*[set(fam_avg[f]) for f in fams]))
    n = len(fams)
    matrix: list[list[float | None]] = []
    edge_list: list[dict] = []
    for i, a in enumerate(fams):
        row: list[float | None] = []
        for j, b in enumerate(fams):
            common = sorted(set(fam_avg[a]) & set(fam_avg[b]))
            if i == j or len(common) < MIN_OVERLAP_SAMPLES:
                row.append(None if i != j else 1.0)
                continue
            xs = [fam_avg[a][d] for d in common]
            ys = [fam_avg[b][d] for d in common]
            corr = _pearson(xs, ys)
            row.append(round(corr, 3))
            gate = corr_gate_for_n(len(common))
            if i < j and corr >= gate:
                edge_list.append(
                    {
                        "a": a,
                        "b": b,
                        "corr": round(corr, 3),
                        "n_common": len(common),
                        "gate": round(gate, 3),
                    }
                )
        matrix.append(row)
    # 滚动相关变化（近1/3 vs 前2/3，只对样本充足的家族对算）
    # P0-3：全窗口 >= SHIFTS_MIN_WINDOW（45 日）才输出——近1/3窗口<15 点时
    # 皮尔逊噪声量级超过 ±0.10 列示线，输出大半是随机波动
    shifts: list[dict] = []
    if len(dates_all) >= SHIFTS_MIN_WINDOW:
        cut = len(dates_all) * 2 // 3
        for i, a in enumerate(fams):
            for j, b in enumerate(fams):
                if j <= i:
                    continue
                old = _pearson(
                    [fam_avg[a][d] for d in dates_all[:cut] if d in fam_avg[a] and d in fam_avg[b]],
                    [fam_avg[b][d] for d in dates_all[:cut] if d in fam_avg[a] and d in fam_avg[b]],
                )
                new = _pearson(
                    [fam_avg[a][d] for d in dates_all[cut:] if d in fam_avg[a] and d in fam_avg[b]],
                    [fam_avg[b][d] for d in dates_all[cut:] if d in fam_avg[a] and d in fam_avg[b]],
                )
                if old is not None and new is not None and abs(new - old) >= 0.10:
                    shifts.append(
                        {"a": a, "b": b, "delta": round(new - old, 3),
                         "label": "变齐心" if new > old else "分叉"}
                    )
        shifts.sort(key=lambda s: -abs(s["delta"]))
        shifts = shifts[:6]
    # 家族今日涨幅：优先用最新快照原始板块涨幅等权聚合，绕开统计序列
    # 的10日覆盖闸；矩阵/边仍完全基于上面的历史 fam_avg 计算。
    last_day = dates_all[-1] if dates_all else ""
    if today_pct is None:
        fam_today = {f: fam_avg[f].get(last_day) for f in fams}
    else:
        raw_by_family: dict[str, list[float]] = {}
        for name, pct in today_pct.items():
            fam = sector_family.family_of(name)
            if fam in fam_series:
                raw_by_family.setdefault(fam, []).append(pct)
        fam_today = {
            f: sum(raw_by_family[f]) / len(raw_by_family[f])
            if f in raw_by_family else None
            for f in fams
        }
    # 轮动扩散度：上涨(>=0)家族占比
    valid_today = [v for v in fam_today.values() if v is not None]
    diffusion = round(
        sum(1 for v in valid_today if v >= 0) / len(valid_today) * 100, 1
    ) if valid_today else None
    return {
        "trade_date": last_day,
        "window_sessions": len(dates_all),
        "families": [
            {
                "name": f,
                "n_boards": len(family_boards[f]),
                "coverage_days": len(fam_avg[f]),
                "pct_today": None if fam_today[f] is None else round(fam_today[f], 2),
            }
            for f in fams
        ],
        "selection": {
            "total": len(fam_avg),
            "selected": len(fams),
            "omitted": len(fam_avg) - len(fams),
            "eligibility": MATRIX_ELIGIBILITY_NOTE,
        },
        "matrix": matrix,
        "edges": edge_list,
        "corr_shifts": shifts,
        "diffusion_pct": diffusion,
        "notes": [
            "家族级口径（sector_family 规则聚合，等权平均）；节点红涨/绿跌/灰无数据",
            f"家族边=滚动相关>=样本联动闸（当前窗口 {len(dates_all)} 日）；边色与粗细=相关强度",
            (
                "corr_shifts：近1/3窗口 vs 前序窗口的相关变化（>=0.10 才列示）"
                if shifts
                else f"corr_shifts 样本不足：窗口 {len(dates_all)} 日 < {SHIFTS_MIN_WINDOW} 日启用线，暂不输出（薄窗口噪声大）"
            ),
            f"diffusion：当日上涨家族占比 {diffusion}%（高=扩散，低=收敛）",
        ],
    }


# ---------------- ② 产业链（领域知识种子 + 数据验证） ----------------

# 8 条核心链种子（领域知识，边方向=上游→下游；成员名对齐雷达宇宙板块名，
# 2026-09-30 按实库名单核对：光伏链/电网链多数环节不在宇宙，展示链结构并标
# in_universe=false，待快照覆盖后自动点亮）。数据验证：链内相邻板块的
# 滚动涨幅相关 >= 样本联动闸才标 verified，否则标 unverified 仍展示。
_CHAIN_SEEDS: dict[str, list[str]] = {
    "算力链": ["光通信模块", "CPO", "PCB", "液冷服务器"],
    "半导体链": ["半导体材料", "半导体设备", "半导体", "集成电路封测", "存储芯片"],
    "光伏储能链": ["光伏", "电池", "电力"],
    # 2026-10-10 审查对齐：动态宇宙换血后整车板块名为「乘用车」、
    # 工业金属为「有色」（原「汽车」「有色金属」已掉出热度榜窗口）
    "汽车链": ["汽车零部件", "乘用车", "电池"],
    "医药链": ["CRO", "中药", "医疗器械"],
    "军工链": ["航空装备", "航天装备"],
    "资源链": ["煤炭", "石油", "黄金", "钢铁"],
    "黄金链": ["黄金", "黄金概念", "有色"],
}


def industry_chains(series: dict[str, dict[str, float]] | None = None) -> dict:
    """产业链视图：种子链 + 相邻板块对的相关验证 + 当日涨幅状态。"""
    if series is None:
        series, _ = load_sector_pct_series()
    dates_all = sorted(set().union(*[set(s) for s in series.values()])) if series else []
    last_day = dates_all[-1] if dates_all else ""
    import sector_family

    chains: list[dict] = []
    for chain_name, members in _CHAIN_SEEDS.items():
        nodes = []
        for m in members:
            s = series.get(m)
            nodes.append({
                "name": m,
                "in_universe": s is not None,
                "pct_today": None if not s or last_day not in s else round(s[last_day], 2),
                "families": [sector_family.family_of(m)],
            })
        edges = []
        for m1, m2 in zip(members, members[1:]):
            s1, s2 = series.get(m1), series.get(m2)
            verified = False
            corr_val: float | None = None
            if s1 and s2:
                common = sorted(set(s1) & set(s2))
                if len(common) >= MIN_OVERLAP_SAMPLES:
                    corr_val = round(
                        _pearson([s1[d] for d in common], [s2[d] for d in common]), 3
                    )
                    verified = corr_val >= corr_gate_for_n(len(common))
            # 链内也可能有传导关系（阶段一算法直接复用）
            lag_info = None
            if s1 and s2:
                cc = cross_correlation(s1, s2, max_lag=MAX_LAG_DAYS)
                if cc and cc[0] >= 1:
                    lag_info = {"lag": cc[0], "corr": round(cc[1], 3)}
            edges.append({
                "upstream": m1, "downstream": m2,
                "corr": corr_val, "verified": verified, "lead_lag": lag_info,
            })
        hit = sum(1 for nd in nodes if nd["in_universe"])
        chains.append({
            "name": chain_name,
            "nodes": nodes,
            "edges": edges,
            "universe_coverage": f"{hit}/{len(members)}",
        })
    return {
        "trade_date": last_day,
        "chains": chains,
        "notes": [
            "链种子为领域知识；verified=相邻板块滚动相关>=样本联动闸（数据验证）",
            "lead_lag 为阶段一传导算法在链内相邻对的复用结果",
            "in_universe=false 的环节不在雷达宇宙（板块名差异或未覆盖），仅展示链结构",
        ],
    }


# ---------------- ③ 席位网络（龙虎榜双投影） ----------------

_SEAT_NET_DAYS = 10          # 近 N 个龙虎榜交易日
_SEAT_NET_MAX_NODES = 40     # 席位+股票合计节点上限（前端可读性）


def seat_network(
    days: int = _SEAT_NET_DAYS, before_date: str | None = None
) -> dict:
    """席位 × 股票共买网络（近 N 个龙虎榜交易日）。

    - 席位节点：tracked 档（一线游资/知名活跃/区域游资，match_seat_config）
      + 机构通道（沪股通/深股通）——非 tracked 且非通道的散席不进图；
    - 股票节点：与上榜 tracked 席位相关的票，按净买额取前 N；
    - 边：席位-股票当日净买额（亿），跨日累计；
    - 口径提示常驻：龙虎榜为弱快照，仅覆盖触发披露个股。
    """
    import hot_money

    date_where = "WHERE trade_date < ?" if before_date else ""
    date_params = (before_date,) if before_date else ()

    with closing(get_conn()) as conn:
        dates = [
            r[0] for r in conn.execute(
                "SELECT DISTINCT trade_date FROM dragon_tiger_records "
                f"{date_where} ORDER BY trade_date DESC LIMIT ?",
                (*date_params, days),
            )
        ]
        if not dates:
            return {"dates": [], "seats": [], "stocks": [], "links": [], "notes": ["无龙虎榜数据"]}
        placeholders = ",".join("?" * len(dates))
        rows = conn.execute(
            f"""SELECT seat, ts_code, stock_name, industry, SUM(net_yi)
                FROM dragon_tiger_records
                WHERE trade_date IN ({placeholders}) AND period='当日榜'
                GROUP BY seat, ts_code""",
            dates,
        ).fetchall()
    return build_seat_network(rows, days=days, dates=dates)


def build_seat_network(
    rows: list, days: int = _SEAT_NET_DAYS, dates: list[str] | None = None
) -> dict:
    """龙虎榜聚合行 → 席位×股票网络（纯计算，单测入口）。

    id 归一（2026-09-30 空白修复）：tracked 席位用 hot_money config key
    （多营业部合并观察如「拉萨天团」聚合到一个节点），通道/机构席位用
    原始名。links.seat 与节点 id 同源——首版 links 用原始营业部全名而
    节点 name 用短名，前端 id 对不上 + 名字重复，图直接空白。
    """
    import hot_money

    dates = dates or []
    seat_nodes: dict[str, dict] = {}
    stock_nodes: dict[str, dict] = {}
    link_agg: dict[tuple[str, str], float] = {}
    for seat, ts_code, stock_name, industry, net in rows:
        if net is None or net <= 0.05 or hot_money.is_st_stock(stock_name):
            continue  # 只看净买方向，剔除 ST 股
        cfg = hot_money.match_seat_config(seat)
        is_channel = any(k in seat for k in ("沪股通", "深股通", "港股通", "机构专用"))
        if cfg is None and not is_channel:
            continue
        node_id = cfg["key"] if cfg else seat
        seat_nodes.setdefault(node_id, {
            "id": node_id,
            "name": cfg["name"] if cfg else seat,
            "tier": cfg["tier"] if cfg else "机构通道",
            "net_yi": 0.0,
            "profile_seat": seat,
        })
        seat_nodes[node_id]["net_yi"] += net
        stock_nodes.setdefault(ts_code, {
            "ts_code": ts_code,
            "name": stock_name or ts_code, "industry": industry or "", "net_yi": 0.0,
        })
        stock_nodes[ts_code]["net_yi"] += net
        link_agg[(node_id, ts_code)] = link_agg.get((node_id, ts_code), 0.0) + net
    # 上限裁剪：股票按累计净买取前若干，席位全保（tracked 数量有限）
    max_stocks = max(8, _SEAT_NET_MAX_NODES - len(seat_nodes))
    keep_stocks = set(
        sorted(stock_nodes, key=lambda c: -stock_nodes[c]["net_yi"])[:max_stocks]
    )
    links = [
        {"seat": seat, "ts_code": code, "net_yi": round(net, 2)}
        for (seat, code), net in link_agg.items() if code in keep_stocks
    ]
    stocks_out = {
        c: v for c, v in stock_nodes.items() if c in keep_stocks
    }
    # 剔除裁剪后无边相连的席位
    linked_seats = {l["seat"] for l in links}
    seats_out = {s: v for s, v in seat_nodes.items() if s in linked_seats}
    for s in seats_out:
        seats_out[s]["net_yi"] = round(seats_out[s]["net_yi"], 2)
    for c in stocks_out:
        stocks_out[c]["net_yi"] = round(stocks_out[c]["net_yi"], 2)
    return {
        "dates": [dates[-1], dates[0]] if len(dates) > 1 else dates,
        "n_days": days,
        "seats": sorted(seats_out.values(), key=lambda v: -v["net_yi"]),
        "stocks": sorted(stocks_out.values(), key=lambda v: -v["net_yi"]),
        "links": sorted(links, key=lambda l: -l["net_yi"]),
        "notes": [
            f"近 {len(dates)} 个龙虎榜交易日（{dates[-1]}~{dates[0]}）净买方向共现" if dates else "无日期",
            "席位档位复用 hot_money 名单（一线游资/知名活跃/区域游资+机构通道）；多营业部按名单 key 聚合",
            "龙虎榜为弱快照：仅覆盖触发披露条件的个股，非全市场主力口径",
        ],
    }


# ---------------- 情绪 phase 上下文（P1-1：market_pulse_history 激活） ----------------

def _pulse_phase_by_date() -> dict[str, str]:
    """trade_date → phase（market_pulse_history，读失败按空表降级）。"""
    from contextlib import closing as _closing

    try:
        with _closing(get_conn()) as conn:
            rows = conn.execute(
                "SELECT trade_date, phase FROM market_pulse_history WHERE phase != ''"
            ).fetchall()
        return {r[0]: r[1] for r in rows}
    except Exception:
        logger.warning("情绪周期读取失败，phase 上下文降级为 unknown", exc_info=True)
        return {}


def build_phase_context(
    pairs: list[dict],
    window_dates: list[str],
    pulse_by_date: dict[str, str],
) -> dict:
    """传导榜的情绪周期上下文（纯计算，单测入口）。

    - current_phase：窗口最后一日的 phase（无记录为 None）；
    - days_in_window：窗口内各 phase 天数（无记录计 unknown）；
    - pairs_by_phase：过闸对按其领涨事件日的 phase 归桶——一个对的领涨
      事件分散在多个 phase 时计入每个出现过的 phase（重复计数是特性：
      回答「这段情绪里这条传导在不在干活」）。
    """
    days: dict[str, int] = {}
    for d in window_dates:
        ph = pulse_by_date.get(d) or "unknown"
        days[ph] = days.get(ph, 0) + 1
    current = pulse_by_date.get(window_dates[-1]) if window_dates else None
    pairs_by_phase: dict[str, int] = {}
    for p in pairs:
        leader_dates = sorted(
            d for d, v in p.get("_leader_series", {}).items() if v >= LEAD_THRESHOLD_PCT
        ) if p.get("_leader_series") else []
        phases = {pulse_by_date.get(d) or "unknown" for d in leader_dates} or {"unknown"}
        for ph in phases:
            pairs_by_phase[ph] = pairs_by_phase.get(ph, 0) + 1
    return {
        "current_phase": current,
        "days_in_window": days,
        "pairs_by_phase": pairs_by_phase,
    }


# ---------------- T+1 传导候选名单（P1-2：图谱 → 明日作战单） ----------------

def build_t1_watch(pairs: list[dict], today_pct: dict[str, float]) -> list[dict]:
    """今日领涨确立的 leader × 传导榜 → 明日盯板候选（纯计算，单测入口）。

    确立口径与传导对同源：today_pct >= LEAD_THRESHOLD_PCT（+1.5%）。
    无概率条目（follow_prob=None 的强相关观察对）不入名单——作战单只要
    有实证概率的结构。排序按补涨概率降序。
    """
    watch: list[dict] = []
    for p in pairs:
        if p.get("follow_prob") is None:
            continue
        pct = today_pct.get(p["leader"])
        if pct is None or pct < LEAD_THRESHOLD_PCT:
            continue
        watch.append(
            {
                "leader": p["leader"],
                "leader_pct_today": round(pct, 2),
                "follower": p["follower"],
                "lag": p["best_lag"],
                "follow_prob": p["follow_prob"],
                "baseline_prob": p["baseline_prob"],
                "mechanism": p.get("mechanism", {"type": "other"}),
            }
        )
    watch.sort(key=lambda w: -(w["follow_prob"] or 0.0))
    return watch


def build_t1_context(
    pairs: list[dict], today_pct: dict[str, float]
) -> dict:
    """T+1 watch context: explain whether today's leaders crossed the entry gate.

    This is display context only. It never relaxes `build_t1_watch` or its
    statistical gates; its purpose is to make an empty watch auditable.
    """
    verified = [p for p in pairs if p.get("follow_prob") is not None]
    leaders: list[str] = []
    for pair in verified:
        leader = str(pair.get("leader") or "")
        if leader and leader not in leaders:
            leaders.append(leader)

    states = []
    for leader in leaders:
        pct = today_pct.get(leader)
        if pct is None:
            state = "missing"
        elif pct >= LEAD_THRESHOLD_PCT:
            state = "qualified"
        else:
            state = "below_threshold"
        states.append(
            {"name": leader, "pct_today": None if pct is None else round(pct, 2), "state": state}
        )

    if not verified:
        reason = "当前窗口无有概率传导对，T+1 无可入单结构"
    else:
        qualified = [item for item in states if item["state"] == "qualified"]
        if qualified:
            reason = "今日有 {} 个传导榜领涨板确立：{}".format(
                len(qualified),
                "；".join(item["name"] for item in qualified),
            )
        else:
            reason = "今日无传导榜领涨板确立：" + "；".join(
                f"{item['name']} 今日无数据" if item["state"] == "missing"
                else f"{item['name']} {'+' if (item['pct_today'] or 0) >= 0 else ''}{item['pct_today']:.2f}%"
                for item in states
            )
    return {
        "status": "active" if any(item["state"] == "qualified" for item in states) else "empty",
        "reason": reason,
        "leaders": states,
    }


# ---------------- 板块个股下钻（2026-09-30 拍板：点板块→个股列表→个股分析） ----------------

_drilldown_map_cache: dict[str, dict[str, str]] = {}

# 同花顺口径名（图谱/sector_radar 来源）→ 东财存档名 的手工缺口表。
# 只收「确指同一板块」的条目（同 sector_alias 的收录纪律）；带 Ⅱ 的大多
# 可由启发式补，这里只放启发式覆盖不了的（东财名与同花顺名无后缀关系）。
_THS_TO_EM_MANUAL: dict[str, str] = {
    "CPO": "CPO概念",
    "黄金": "贵金属",         # 存档有日档(BK0732,13只:山东黄金/中金黄金等);黄金概念BK0547无档
    "煤炭": "煤炭开采",
    "汽车": "乘用车",
    "有色": "工业金属",       # 同花顺「有色」≈东财「工业金属」(BK1287)，后缀启发式覆盖不了
    "石油": "油气开采Ⅱ",
    "半导体材料": "半导体",   # 东财未拆材料/设备,统称半导体
    "半导体设备": "半导体",
    "光伏": "光伏设备",       # 光伏设备BK1031有日档;光伏概念BK0588无档
}


def lookup_board_code_for_drilldown(sector_name: str) -> str | None:
    """板块名 → 东财 BK 码（下钻用）。三级降级：概念地图 → 存档 JSON → None。

    图谱 payload 只带板块名不带码，这里补映射。东财概念地图走
    concept_overlay 三级降级（push2/bkzj/存档），行业名走本地
    concept_board_map.json 存档（行业名→码是月级慢变量）。
    """
    if not sector_name:
        return None
    # ① 概念地图（含三级降级，当日缓存）
    try:
        import concept_overlay

        trade_date = tc.resolve_calendar_trade_date(None)
        code = concept_overlay.get_concept_board_code(sector_name, trade_date)
        if code:
            return code
    except Exception:
        logger.warning("概念地图查码失败，降级存档", exc_info=True)
    global _drilldown_map_cache
    archive = _drilldown_map_cache.get("archive")
    if archive is None:
        try:
            from pathlib import Path

            archive_path = Path(__file__).resolve().parent / "concept_board_map.json"
            archive = json.loads(archive_path.read_text(encoding="utf-8")).get("map") or {}
        except Exception:
            logger.warning("存档板块地图读取失败", exc_info=True)
            archive = {}
        _drilldown_map_cache["archive"] = archive
    # ③ 同花顺口径名（图谱来源）→ 东财存档名：反向别名表 + 手工缺口表
    #    + 后缀启发式（银行→银行Ⅱ、中药→中药Ⅱ/光伏→光伏设备/概念）
    name = str(sector_name or "").strip()
    if name in archive:
        return archive[name]
    try:
        import sector_alias

        reverse = _drilldown_map_cache.get("reverse_alias")
        if reverse is None:
            reverse = {v: k for k, v in sector_alias._EM_TO_THS_EXACT.items()}
            reverse.update(_THS_TO_EM_MANUAL)
            _drilldown_map_cache["reverse_alias"] = reverse
        em_name = reverse.get(name)
        if em_name and em_name in archive:
            return archive[em_name]
    except Exception:
        logger.warning("反向别名解析失败 sector=%s", sector_name, exc_info=True)
    for candidate in (f"{name}Ⅱ", f"{name}概念", f"{name}设备", f"{name}开采"):
        if candidate in archive:
            return archive[candidate]
    # 双向包含最后兜底：存档键与 name 互含,取最长键匹配（「银行」不命中
    # 「参股银行」）。长度闸 >=2 字防单字乱配；统计板（风格/大小盘类）与
    # 严格超集键（「消费」之于「消费电子」——语义已变,不是同一板块）排除。
    _STATISTICAL_HINT = ("风格", "大盘", "中盘", "小盘", "价值", "成长", "综")
    contains = [
        k for k in archive
        if (name in k or k in name) and len(k) >= 2
        and not any(h in k for h in _STATISTICAL_HINT)
        and not k.endswith("股")
        # name 是 k 的真子串时,只有 k 多出的部分是后缀词（Ⅱ/概念/开采/设备）
        # 才算同一板块——「消费」≠「消费电子」（多出「电子」是新品类）
        and (not (name in k and k != name) or any(k.startswith(name) and k[len(name):] in ("Ⅱ", "概念", "开采", "设备", "概念股") for _ in [0]))
    ]
    if contains:
        return archive[max(contains, key=len)]
    return None


def normalize_drilldown_stocks(raw: list[dict]) -> list[dict]:
    """东财成分行归一：fund_net（元）→ fund_net_yi（亿），字段对齐前端排序。"""
    rows: list[dict] = []
    for r in raw:
        fund_net = r.get("fund_net")
        rows.append(
            {
                "symbol": r.get("symbol") or "",
                "ts_code": r.get("ts_code") or "",
                "name": r.get("name") or "",
                "pct_chg": r.get("pct_chg"),
                "amount_yi": r.get("amount_yi"),
                "fund_net_yi": round(fund_net / 1e8, 2) if fund_net is not None else None,
                "turnover_pct": r.get("turnover_pct"),
                "vol_multiple": r.get("vol_multiple"),
            }
        )
    return rows


def _fill_fund_from_tushare(stocks: list[dict], trade_compact: str) -> bool:
    """东财 f62 断供时用全市场日档补主力净额，保持板块内资金排序可用。"""
    before = sum(1 for stock in stocks if stock.get("fund_net_yi") is not None)
    if not trade_compact or before == len(stocks):
        return False
    try:
        flows = tc.get_moneyflow_by_date(trade_compact)
        for stock in stocks:
            main_wan = flows.get(stock["symbol"], {}).get("main")
            if stock.get("fund_net_yi") is None and main_wan is not None:
                stock["fund_net_yi"] = round(float(main_wan) / 10000, 2)
    except Exception:
        logger.warning("下钻 Tushare 主力净流入兜底失败", exc_info=True)
    after = sum(1 for stock in stocks if stock.get("fund_net_yi") is not None)
    return after > before


def sector_drilldown_stocks(sector_name: str, limit: int = 200) -> dict:
    """板块名 → 个股列表（涨幅/主力净流入等字段全给，排序在前端做）。

    个股源三级降级（东财断供常态下必须有备胎）：
    ①东财板块成分（push2delay，涨跌/量比全字段）；②东财 f62 资金流榜
    （主力净流入直接给，push2delay 另一接口，单独故障时仍有 ①）；
    ③腾讯行情兜底（bkzj 映射查到的成分码批量报价，无主力净流入字段
    时置 None——列表仍在，排序切涨幅）。全断才 found=False。
    """
    code = lookup_board_code_for_drilldown(sector_name)
    if not code:
        return {"sector": sector_name, "board_code": None, "found": False, "stocks": []}
    stocks: list[dict] = []
    source = ""
    total = 0
    fund_source = ""
    trade_compact = ""
    try:
        trade_compact = tc.resolve_calendar_trade_date(None)
        trade_date = tc._format_date(trade_compact)
    except Exception:
        logger.warning("下钻交易日解析失败 sector=%s", sector_name, exc_info=True)
        trade_date = ""
    # ① 东财成分（涨跌+量比，不含 f62）
    try:
        board = tc.get_market_board_stocks(code, limit=limit)
        raw = board.get("stocks") or []
        total = int(board.get("total") or len(raw))
        if raw:
            stocks = normalize_drilldown_stocks(raw)
            source = "eastmoney"
    except Exception:
        logger.warning("下钻东财成分失败 sector=%s", sector_name, exc_info=True)
    # ② f62 主力净流入补挂（东财资金流榜接口，同板块成分全量）
    if stocks:
        try:
            fund_map = _board_fund_flow_map(code)
            for s in stocks:
                if s["fund_net_yi"] is None:
                    s["fund_net_yi"] = fund_map.get(s["symbol"])
        except Exception:
            logger.warning("下钻主力净流入补挂失败 sector=%s", sector_name, exc_info=True)
        # 东财 f62 断供时的第二兜底：Tushare 全市场日档一次取齐，
        # 比逐票 moneyflow 便宜，且能给板块内真实资金排序。
        fund_source = "eastmoney" if any(s.get("fund_net_yi") is not None for s in stocks) else ""
        if _fill_fund_from_tushare(stocks, trade_compact):
            fund_source = f"{fund_source}+tushare" if fund_source else "tushare"
    if stocks:
        fund_coverage = sum(1 for s in stocks if s.get("fund_net_yi") is not None)
        return {
            "sector": sector_name, "board_code": code, "found": True,
            "source": source, "trade_date": trade_date, "total": total,
            "fund_available": fund_coverage > 0,
            "fund_coverage": fund_coverage, "stocks": stocks,
            "fund_source": fund_source,
        }
    # ③ 腾讯兜底
    try:
        stocks = _tencent_board_stocks(sector_name, code, limit)
        if stocks:
            fund_source = "tushare" if _fill_fund_from_tushare(stocks, trade_compact) else ""
            fund_coverage = sum(1 for s in stocks if s.get("fund_net_yi") is not None)
            return {
                "sector": sector_name, "board_code": code, "found": True,
                "source": "tencent", "trade_date": trade_date,
                "total": len(stocks), "fund_available": fund_coverage > 0,
                "fund_coverage": fund_coverage, "stocks": stocks,
                "fund_source": fund_source,
            }
    except Exception:
        logger.warning("下钻腾讯兜底失败 sector=%s", sector_name, exc_info=True)
    return {
        "sector": sector_name, "board_code": code, "found": False,
        "source": "", "trade_date": trade_date, "total": 0,
        "fund_available": False, "fund_coverage": 0, "stocks": [],
        "fund_source": "",
    }


def _board_fund_flow_map(board_code: str) -> dict[str, float | None]:
    """东财 f62 榜 → {symbol: 主力净流入(亿)}（fs=b:{code} 资金流接口）。

    同属 push2 clist，与 market_sources 共用熔断：冷却期直接抛（调用方转 Tushare），
    请求走 emhttp（直连 + 全 UA）多主机回退（2026-11-23 修此前裸 urlopen 绕开熔断）。
    """
    import emhttp
    import market_sources

    if market_sources.clist_blocked():
        raise RuntimeError("eastmoney clist cooldown")
    out: dict[str, float | None] = {}
    total = 0
    for page in range(1, 6):
        payload = emhttp.get_json_first_ok(
            [f"{host}/api/qt/clist/get" for host in (
                "https://push2delay.eastmoney.com", "https://1.push2.eastmoney.com",
            )],
            params={
                "pn": page, "pz": 100, "po": 1, "np": 1, "fltt": 2, "invt": 2,
                "fid": "f62", "fs": f"b:{board_code}", "fields": "f12,f62",
            },
            timeout=6,
        )
        market_sources.clist_record_success()
        data = payload.get("data") or {}
        rows = data.get("diff") or []
        if not rows:
            break
        total = int(data.get("total") or 0)
        for row in rows:
            sym = str(row.get("f12") or "")
            if not sym or sym in out:
                continue
            f62 = row.get("f62")
            out[sym] = round(float(f62) / 1e8, 2) if f62 is not None else None
        if len(out) >= total or len(rows) < 100:
            break
    return out


def _tencent_board_stocks(sector_name: str, board_code: str, limit: int) -> list[dict]:
    """兜底：成分码（存档/概念地图）+ watchlist_monitor 批量行情（东财→腾讯双源）。

    复用 _batch_quotes 的降级链（东财 ulist 挂 → 腾讯 qt.gtimg 整批兜底），
    字段从东财形 dict 里取。主力净流入 f62 东财 ulist 有、腾讯无——
    缺省 None，前端排序自动退化为涨幅序。
    成分三源：get_board_constituents（live→日档）→ 日档全库最近一份
    （该板块任意历史日,断供期成分是月级慢变量可接受）→ 空。
    """
    import concept_overlay
    import watchlist_monitor

    trade_date = tc.resolve_calendar_trade_date(None)
    symbols = concept_overlay.get_board_constituents(board_code, trade_date)
    if not symbols:
        # 日档全库回退：该板块最近一份存档（成分月级慢变量,跨日可接受）
        try:
            with closing(get_conn()) as conn:
                row = conn.execute(
                    "SELECT codes_json FROM board_constituents_archive "
                    "WHERE board_code=? ORDER BY trade_date DESC LIMIT 1",
                    (board_code,),
                ).fetchone()
            if row:
                symbols = json.loads(row[0])
        except Exception:
            logger.warning("成分日档回退读取失败 board=%s", board_code, exc_info=True)
    if not symbols:
        return []
    quotes = watchlist_monitor._batch_quotes(symbols[: max(limit * 2, 40)])
    rows: list[dict] = []
    for sym in symbols:
        q = quotes.get(str(sym).zfill(6))
        if not q:
            continue
        f62 = q.get("f62")
        amount = q.get("f6")
        rows.append({
            "symbol": str(sym).zfill(6),
            "ts_code": tc.to_ts_code(str(sym)),
            "name": str(q.get("f14") or sym),
            "pct_chg": q.get("f3"),
            "amount_yi": round(float(amount) / 1e8, 2) if amount is not None else None,
            "fund_net_yi": round(float(f62) / 1e8, 2) if f62 is not None else None,
            "turnover_pct": None,
            "vol_multiple": q.get("f10"),
        })
        if len(rows) >= limit:
            break
    return rows


# ---------------- ④ 临时题材观察区（2026-10-09 拍板） ----------------

# 题材生命周期 1~2 周，60 日传导统计窗口完全不适配（窗口稀释 + 样本闸
# 拦杀 + 死数据污染）；且雷达宇宙是动态热度榜——题材板爆发当日才进宇宙，
# 退出宇宙本身是退潮的天然信号。观察区只做窗口内展示（累计涨幅/在场
# 天数/今日状态），永不进传导统计、不产生概率信号。
#
# 纪律：正式观察需显式确认，自动候选不直接污染观察区或传导统计；
# since 之前的数据不计入窗口；超过 _THEME_MAX_SESSIONS 个交易日仍不死
# 的题材标 expired（题材观察区不是长期跟踪表）。
_THEME_WATCHES: list[dict] = [
    {
        "name": "厄尔尼诺",
        "trigger": "气候事件驱动，种植业/粮食概念 2026-10-09 集体异动",
        "since": "2026-10-08",
        "proxies": ["种植业", "粮食概念", "乳业", "乡村振兴"],
        # 叙事兑现时点（horizon）：把叙事强度与传导远近分开标——E254 口径
        # 实体传导在 2027 上半年才兑现，当下走的是叙事腿，防把题材当主线。
        "horizon": "实体传导2027H1（E254口径）；当下走叙事腿",
    },
    {
        "name": "红果短剧",
        "trigger": "字节免费短剧App国庆出圈，影视概念/谷子经济 2026-10-09 爆发",
        "since": "2026-10-08",
        "proxies": ["影视概念", "谷子经济"],
    },
]
_THEME_MAX_SESSIONS = 15


def build_theme_watch(
    series: dict[str, dict[str, float]], dates: list[str],
    watches: list[dict] | None = None,
) -> dict:
    """题材观察区（纯计算，单测入口）：窗口内代理板状态总览。

    - 窗口 = since 之后全部快照日；代理板 since 前的数据不计入；
    - in_universe = 最新快照日仍有数据（宇宙是动态热度榜，掉榜≈退潮）；
    - 题材状态：expired（超时限）> active（有代理今日 >= +1.5%）>
      exited（代理全部掉榜）> cooling。
    """
    all_dates = sorted(str(d) for d in dates)
    last_day = all_dates[-1] if all_dates else ""
    themes_out: list[dict] = []
    for spec in watches if watches is not None else _THEME_WATCHES:
        since = str(spec.get("since") or "")
        win_dates = [d for d in all_dates if d > since] if since else all_dates
        if not win_dates:
            # 预期型登记（2026-10-11 拍板「做」）：叙事源（播客/研报/跨市场
            # 事件）可在板块异动**之前**登记——E254 播客 9/29 发布、板块
            # 10/9 才动，十天前瞻窗口原先被「已异动才登记」浪费。窗口未
            # 开始（since >= 最新快照日）不再隐藏条目，以 pending 列示；
            # 窗口为空天然不产生任何统计（雷达宇宙是动态热度榜，题材板
            # 爆发当日才进宇宙，预期型空壳挂着零成本）。
            themes_out.append({
                "name": spec["name"],
                "trigger": str(spec.get("trigger") or ""),
                "since": since,
                "status": "pending",
                "sessions": 0,
                "horizon": str(spec.get("horizon") or ""),
                "proxies": [
                    {
                        "name": str(name), "in_universe": False, "status": "missing",
                        "joined": None, "days_in_window": 0,
                        "cum_pct": None, "pct_today": None,
                    }
                    for name in (spec.get("proxies") or [])
                ],
                "source": str(spec.get("source") or "manual"),
            })
            continue
        proxies: list[dict] = []
        for name in spec.get("proxies") or []:
            s = series.get(name) or {}
            win = {d: v for d, v in s.items() if (not since or d > since)}
            if not win:
                proxies.append({
                    "name": name, "in_universe": False, "status": "missing",
                    "joined": None, "days_in_window": 0,
                    "cum_pct": None, "pct_today": None,
                })
                continue
            in_universe = last_day in s
            proxies.append({
                "name": name,
                "in_universe": in_universe,
                "status": "present" if in_universe else "exited",
                "joined": min(win),
                "days_in_window": sum(1 for d in win_dates if d in s),
                "cum_pct": round(sum(win.values()), 2),
                "pct_today": None if last_day not in s else round(s[last_day], 2),
            })
        ever = [p for p in proxies if p["status"] != "missing"]
        if len(win_dates) >= _THEME_MAX_SESSIONS:
            status = "expired"
        elif any(
            p.get("pct_today") is not None
            and p["pct_today"] >= LEAD_THRESHOLD_PCT
            for p in proxies
        ):
            status = "active"
        elif ever and all(p["status"] == "exited" for p in ever):
            status = "exited"
        else:
            status = "cooling"
        themes_out.append({
            "name": spec["name"],
            "trigger": str(spec.get("trigger") or ""),
            "since": since,
            "status": status,
            "sessions": len(win_dates),
            "horizon": str(spec.get("horizon") or ""),
            "proxies": proxies,
            "source": str(spec.get("source") or "manual"),
        })
    # 状态排序（2026-10-11 审查 P2-2）：登记顺序原样输出会让死题材压住
    # active 新题材。权重与状态语义一致：正在动 > 在场未动 > 前瞻未启动
    # > 代理全掉榜 > 超时；同状态按 sessions 降序（观察轨迹长者先看）。
    _STATUS_WEIGHT = {"active": 0, "cooling": 1, "pending": 2, "exited": 3, "expired": 4}
    themes_out.sort(
        key=lambda t: (
            _STATUS_WEIGHT.get(t["status"], 9), -t["sessions"], t["name"],
        )
    )
    return {
        "trade_date": last_day,
        "themes": themes_out,
        "notes": [
            "题材观察区为短线题材（1~2 周生命周期），永不进 60 日传导统计；正式题材需显式确认",
            "代理板为题材在雷达宇宙内的映射板块；宇宙是动态热度榜，掉榜≈题材退潮",
            "active=有代理板今日 >= +1.5%；expired=观察超 15 个交易日；仅展示不产生信号",
            "pending=预期型登记：叙事源（播客/研报）先行登记、板块异动前窗口为空不产生统计",
            "horizon=叙事兑现时点：叙事强度与传导远近分开标，防把叙事腿当主线",
        ],
    }


def build_theme_candidates(
    series: dict[str, dict[str, float]], dates: list[str],
    watches: list[dict] | None = None,
) -> dict:
    """自动题材候选：只做观察建议，不进入正式观察或传导统计。"""
    import sector_family

    all_dates = sorted(str(value) for value in dates)
    if not all_dates:
        return {"trade_date": "", "candidates": []}
    last_day = all_dates[-1]
    since = all_dates[-2] if len(all_dates) > 1 else "0001-01-01"
    active_specs = watches if watches is not None else _THEME_WATCHES
    watched_proxies = {
        str(name)
        for spec in active_specs
        for name in (spec.get("proxies") or [])
    }
    watched_names = {str(spec.get("name") or "") for spec in active_specs}

    recent: list[dict] = []
    for name, values in series.items():
        if name in watched_proxies or last_day not in values:
            continue
        pct = float(values[last_day])
        sessions = len(values)
        if sessions > 6 or pct < LEAD_THRESHOLD_PCT:
            continue
        recent.append({
            "name": name,
            "pct": pct,
            "sessions": sessions,
            "family": sector_family.family_of(name),
        })

    grouped: dict[str, list[dict]] = {}
    for family in {item["family"] for item in recent}:
        items = [item for item in recent if item["family"] == family]
        if any(item["pct"] >= 3 for item in items):
            grouped[family] = items

    candidates: list[dict] = []
    for family, items in grouped.items():
        items.sort(key=lambda item: (-item["pct"], item["name"]))
        names = [item["name"] for item in items]
        top = items[0]
        candidate_name = f"{family}题材"
        if candidate_name in watched_names:
            continue
        candidates.append({
            "name": candidate_name,
            "trigger": f"{'、'.join(names)} {last_day} 集体异动，最强 {top['name']} +{top['pct']:.2f}%",
            "since": since,
            "proxies": names,
            "top_pct": round(top["pct"], 2),
            "days_in_window": min(item["sessions"] for item in items),
            "status": "candidate",
        })

    candidates.sort(key=lambda item: (-item["top_pct"], item["name"]))
    return {"trade_date": last_day, "candidates": candidates}


def _load_theme_series(
    window_sessions: int = WINDOW_SESSIONS, before_date: str | None = None
) -> tuple[dict[str, dict[str, float]], list[str]]:
    """题材观察区专用读取：不做覆盖率闸。

    load_sector_pct_series 的 min_pct_history>=10 闸会剔除生命周期
    只有几天的题材板（它们恰恰是观察区要看的），这里取全序列；
    统计板块剔除逻辑复用；before_date 供 as_of 回放（只用历史快照）。
    """
    return load_sector_pct_series(
        window_sessions=window_sessions, min_pct_history=1, before_date=before_date
    )


# ---------------- 图谱总入口 ----------------

_graph_cache: dict[str, tuple[float, dict]] = {}


def _truncate_series_asof(
    series: dict[str, dict[str, float]], as_of: str
) -> dict[str, dict[str, float]]:
    """P0-4：把每条板块序列截断到 as_of 之前（不含 as_of 当日），供历史重放。

    重放口径：用 as_of 前的快照重算图谱——不前向填充、不含当日，
    未来数据零泄漏；空序列的板块整个剔除。
    """
    return {
        name: {d: v for d, v in s.items() if d < as_of}
        for name, s in series.items()
        if any(d < as_of for d in s)
    }


def _merged_theme_watches() -> list[dict]:
    """内置手写题材 + 本机确认的自动题材；重名以内置定义优先。"""
    specs = [
        {**spec, "source": str(spec.get("source") or "manual")}
        for spec in _THEME_WATCHES
    ]
    names = {spec["name"] for spec in specs}
    try:
        import theme_watch_registry
        for spec in theme_watch_registry.list_theme_watches():
            if spec.get("name") not in names:
                specs.append(spec)
                names.add(str(spec.get("name")))
    except Exception:
        logger.warning("自动题材登记表读取失败（不影响图谱）", exc_info=True)
    return specs


def _news_theme_candidates(
    series: dict[str, dict[str, float]],
    dates: list[str],
    before_date: str | None,
) -> list[dict]:
    """Append deterministic news candidates; a history failure degrades quietly."""
    if not series or not dates:
        return []
    try:
        import news_api
        import theme_mapping

        cutoff = theme_mapping.as_of_cutoff_ms(before_date) if before_date else None
        events = theme_mapping.build_theme_events(
            news_api.history_snapshot(before_ms=cutoff), as_of=before_date
        )
        return theme_mapping.validate_theme_events(events, series, dates)
    except Exception:
        logger.warning("新闻主题候选读取失败（保留板块候选）", exc_info=True)
        return []


def _drop_retired_specs(
    specs: list[dict], dates: list[str]
) -> tuple[list[dict], list[str]]:
    """到期退役（2026-10-17 拍板）：观察窗口满 _THEME_MAX_SESSIONS 个
    交易日的题材自动退场——不再进观察区、代理板不再挡自动候选
    （二波异动由候选机制天然重新捕捉），历史快照可经图谱缓存回溯。

    窗口口径与 build_theme_watch 一致：全局快照日 > since；since 缺失
    时保守不退役（纯函数层则按全窗口计，此处从严）。纯函数
    build_theme_watch 的 expired 状态保留不动（直接调用者仍可看到），
    退役仅发生在图谱入口层。返回（存活 specs，退役题材名）。
    """
    all_dates = sorted(str(d) for d in dates)
    retired: list[str] = []
    alive: list[dict] = []
    for spec in specs:
        since = str(spec.get("since") or "")
        if not since:
            # since 缺失：窗口口径不明，保守不退役（终审提醒 2026-10-17）
            alive.append(spec)
            continue
        win_dates = [d for d in all_dates if d > since]
        if len(win_dates) >= _THEME_MAX_SESSIONS:
            retired.append(str(spec.get("name") or ""))
        else:
            alive.append(spec)
    return alive, retired


def _build_theme_payload(before_date: str | None = None) -> dict:
    theme_series, theme_dates = _load_theme_series(before_date=before_date)
    specs, retired = _drop_retired_specs(_merged_theme_watches(), theme_dates)
    payload = build_theme_watch(theme_series, theme_dates, specs)
    payload["candidates"] = build_theme_candidates(
        theme_series, theme_dates, specs
    )["candidates"]
    payload["candidates"].extend(
        _news_theme_candidates(theme_series, theme_dates, before_date)
    )
    if retired:
        payload["notes"].append(
            f"到期退役：{'、'.join(retired)} 观察窗口已满 {_THEME_MAX_SESSIONS} 个交易日，自动退场；"
            "二波异动由自动候选重新捕捉，历史可回溯"
        )
    return payload


def get_linkage_graph(
    trade_date: str | None = None, seat_days: int = _SEAT_NET_DAYS
) -> dict:
    """三层图谱总览：matrix（家族相关）+ chains（产业链）+ seats（席位网络）+ conduction（传导榜）。

    trade_date 提供时走 as_of 重放（P0-4）：只用该日之前的快照重算，
    不走缓存、不落库（历史只读）；缺省为当日视图，结果落
    sector_linkage_cache 供审计回溯（写闸 may_persist_trade_date）。
    """
    if trade_date:
        replayed, dates = load_sector_pct_series(before_date=trade_date)
        actual_trade_date = dates[-1] if dates else ""
        overview = _build_linkage_overview(replayed, dates)
        overview["notes"].append(
            f"as_of 重放：数据截至 {actual_trade_date or '无'}，请求截止 {trade_date}（不含当日）"
        )
        return {
            "trade_date": actual_trade_date,
            "as_of_date": trade_date,
            "as_of": True,
            "conduction": overview,
            "matrix": family_correlation_matrix(
                replayed, today_pct=_load_latest_sector_pct(before_date=trade_date)
            ),
            "chains": industry_chains(replayed),
            "seats": seat_network(days=seat_days, before_date=trade_date),
            "seesaw": seesaw_payload(replayed),
            "theme_watch": _build_theme_payload(before_date=trade_date),
        }
    now = time.time()
    cache_key = f"graph:{seat_days}"
    cached = _graph_cache.get(cache_key)
    if cached and now - cached[0] < CACHE_TTL_SECONDS:
        return cached[1]
    series, dates = load_sector_pct_series()
    overview = _build_linkage_overview(series, dates)
    pairs_raw = overview["pairs"]
    overview["phase_context"] = build_phase_context(
        pairs=pairs_raw, window_dates=dates, pulse_by_date=_pulse_phase_by_date()
    )
    # 今日各板涨幅（最后一日）→ T+1 传导候选名单
    last_day = dates[-1] if dates else ""
    today_pct = {
        name: s[last_day] for name, s in series.items() if last_day in s
    }
    t1_watch = build_t1_watch(pairs_raw, today_pct)
    t1_context = build_t1_context(pairs_raw, today_pct)
    # 题材观察区：专用序列（无覆盖率闸，题材板生命周期短）
    theme = _build_theme_payload()
    graph = {
        "trade_date": last_day,
        "conduction": overview,
        "matrix": family_correlation_matrix(
            series, today_pct=_load_latest_sector_pct()
        ),
        "chains": industry_chains(series),
        "seats": seat_network(days=seat_days),
        "seesaw": seesaw_payload(series),
        "t1_watch": t1_watch,
        "t1_context": t1_context,
        "theme_watch": theme,
    }
    # 输出前剥离内部字段（_leader_series 不出 API）
    for p in overview["pairs"]:
        p.pop("_leader_series", None)
    _graph_cache[cache_key] = (now, graph)
    try:
        persist_graph_cache(graph.get("trade_date") or "", graph)
    except Exception:
        logger.warning("图谱缓存落库失败（不影响返回）", exc_info=True)
    return graph


def _lift_of(pair: dict) -> float | None:
    follow_prob = pair.get("follow_prob")
    if follow_prob is None:
        return None
    try:
        return round(float(follow_prob) - float(pair.get("baseline_prob") or 0.0), 3)
    except (TypeError, ValueError):
        return None


def _conduction_sidecar(
    sector_name: str, pairs: list[dict], max_lag: int
) -> list[dict]:
    """Project one top sector's forward conduction candidates without graph edges."""
    candidates = [
        pair for pair in pairs
        if pair.get("leader") == sector_name
        and int(pair.get("best_lag") or 0) <= max_lag
    ]
    candidates.sort(
        key=lambda pair: (
            -( _lift_of(pair) if _lift_of(pair) is not None else -1.0),
            -(float(pair.get("follow_prob") or 0.0)),
            -float(pair.get("corr") or 0.0),
            str(pair.get("follower") or ""),
        )
    )
    return [
        {
            "name": pair.get("follower") or "",
            "lag": int(pair.get("best_lag") or 0),
            "follow_prob": pair.get("follow_prob"),
            "baseline_prob": pair.get("baseline_prob"),
            "lift": _lift_of(pair),
            "corr": pair.get("corr"),
            "n_samples": pair.get("n_samples"),
            "n_lead_events": pair.get("n_lead_events"),
            "mechanism": pair.get("mechanism"),
        }
        for pair in candidates[:3]
    ]


_FUND_FLOW_READY_COVERAGE_PCT = 85.0


def _fund_flow_status(snapshot: dict, items: list[dict], flow_key: str) -> tuple[str, str, float]:
    """Grade the sankey on money-flow coverage only.

    The radar's own status also degrades when board quotes (pct_chg) fail,
    but the sankey edges only consume the f62 main-force amounts.
    """
    if (snapshot.get("status") or "unavailable") == "unavailable" or not items:
        return "unavailable", "资金快照暂不可用", 0.0
    with_flow = sum(1 for item in items if item.get(flow_key) is not None)
    coverage = round(with_flow / len(items) * 100, 1)
    if coverage >= _FUND_FLOW_READY_COVERAGE_PCT:
        return "ready", "资金完整", coverage
    return "partial", f"资金覆盖 {coverage:g}%", coverage


def build_linkage_fund_flow_payload(
    snapshot: dict,
    conduction_pairs: list[dict],
    mode: str = "today",
    top_n: int = 15,
    max_lag: int = MAX_LAG_DAYS,
) -> dict:
    """Build the fund-flow sector/stock sankey payload from one radar snapshot.

    The sankey intentionally contains only same-source money-flow edges. Lift and
    probability have different units, so conduction candidates are returned as a
    sidecar list rather than graph edges.
    """
    clean_mode = "5d" if mode == "5d" else "today"
    clean_top_n = max(1, min(30, int(top_n)))
    clean_max_lag = max(1, min(5, int(max_lag)))
    flow_key = "five_day_net_yi" if clean_mode == "5d" else "today_net_yi"
    items = snapshot.get("items") or []
    candidates = [item for item in items if item.get(flow_key) is not None]
    # Name is the graph-facing identity; board_code is only retained for drilldown.
    candidates.sort(
        key=lambda item: (
            -float(item.get(flow_key) or 0.0),
            str(item.get("sector") or ""),
        )
    )
    top_sectors: list[dict] = []
    nodes: list[dict] = []
    links: list[dict] = []
    seen_sector_ids: set[str] = set()
    stock_node_by_id: dict[str, dict] = {}

    for item in candidates[:clean_top_n]:
        sector_name = str(item.get("sector") or "")
        board_code = str(item.get("board_code") or "")
        sector_id = f"sector:{board_code or sector_name}"
        if not sector_name or sector_id in seen_sector_ids:
            continue
        seen_sector_ids.add(sector_id)
        net_yi = item.get(flow_key)
        top_stocks: list[dict] = []
        for stock in item.get("top_contributors") or []:
            symbol = str(stock.get("code") or "")
            stock_name = str(stock.get("name") or "")
            stock_net = stock.get("net_yi")
            if not symbol or not stock_name or stock_net is None:
                continue
            stock_id = f"stock:{symbol}"
            if stock_id not in stock_node_by_id:
                stock_node_by_id[stock_id] = {
                    "id": stock_id,
                    "name": stock_name,
                    "type": "stock",
                    "net_yi": stock_net,
                    "symbol": symbol,
                    "top": True,
                }
            top_stocks.append({
                "code": symbol,
                "name": stock_name,
                "net_yi": stock_net,
                "top": True,
            })
            links.append({
                "source": sector_id,
                "target": stock_id,
                "value": round(abs(float(stock_net)), 2),
                "type": "sector_to_stock",
                "net_yi": stock_net,
            })
        if top_stocks:
            nodes.append({
                "id": sector_id,
                "name": sector_name,
                "type": "sector",
                "net_yi": net_yi,
                "pct_chg": item.get("pct_chg"),
                "amount_yi": item.get("amount_yi"),
                "board_code": board_code,
                "flow_concentration_cr3": item.get("flow_concentration_cr3"),
            })
        top_sectors.append({
            "name": sector_name,
            "board_code": board_code,
            "net_yi": net_yi,
            "pct_chg": item.get("pct_chg"),
            "flow_concentration_cr3": item.get("flow_concentration_cr3"),
            "top_stocks": top_stocks,
            "conduction_targets": _conduction_sidecar(
                sector_name, conduction_pairs, clean_max_lag
            ),
        })

    nodes.extend(stock_node_by_id.values())
    status, status_label, flow_coverage = _fund_flow_status(snapshot, items, flow_key)
    return {
        "trade_date": snapshot.get("trade_date") or "",
        "mode": clean_mode,
        "top_n": clean_top_n,
        "max_lag": clean_max_lag,
        "status": status,
        "status_label": status_label,
        "flow_coverage_pct": flow_coverage,
        "captured_at": snapshot.get("captured_at") or snapshot.get("generated_at") or "",
        "radar_status_label": snapshot.get("status_label") or "",
        "source": snapshot.get("source") or "",
        "source_label": snapshot.get("source_label") or "",
        "detail": snapshot.get("detail") or "",
        "source_errors": snapshot.get("source_errors") or [],
        "sankey": {"nodes": nodes, "links": links},
        "top_sectors": top_sectors,
        "notes": [
            "桑基边为同源主力净额（亿）；传导概率/lift 异构，只作旁列候选，不混入边宽",
            "top_stocks 来自板块雷达快照的既有 top_contributors，不回源补抓逐票资金流",
            "相关≠因果；传导候选是历史统计提示，不是交易指令",
        ],
    }


def get_linkage_fund_flow(
    date: str | None = None,
    mode: str = "today",
    top_n: int = 15,
    max_lag: int = MAX_LAG_DAYS,
) -> dict:
    """API entry: project the sector radar plus linkage pairs into a sankey view."""
    requested = tc._format_date(tc.resolve_calendar_trade_date(date))
    latest = tc._format_date(tc.resolve_calendar_trade_date(None))
    clean_mode = "5d" if mode == "5d" else "today"
    cache_key = (
        f"fund_flow:{requested}:{clean_mode}:"
        f"{max(1, min(30, int(top_n)))}:{max(1, min(5, int(max_lag)))}"
    )
    now = time.time()
    cached = _fund_flow_cache.get(cache_key)
    if cached and now - cached[0] < _FUND_FLOW_CACHE_TTL_SECONDS:
        return cached[1]

    from market_sources import get_eastmoney_sector_fund_snapshot

    snapshot = get_eastmoney_sector_fund_snapshot(requested, latest)
    graph = get_linkage_graph()
    payload = build_linkage_fund_flow_payload(
        snapshot,
        (graph.get("conduction") or {}).get("pairs") or [],
        mode=clean_mode,
        top_n=top_n,
        max_lag=max_lag,
    )
    _fund_flow_cache[cache_key] = (now, payload)
    return payload
