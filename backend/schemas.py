"""Pydantic 模型，用于请求校验和响应序列化。"""

# PEP 604 注解（X | None）惰性化：线上 venv 3.12 原生支持，系统 python3.9
# 会在定义期求值报 TypeError（2026-10-17 统一根治，3.12 零行为变化）
from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, ConfigDict, Field


# 2026-12-08 进化审 Wave 2：纪律闸核心枚举用 Literal 硬约束，堵住大小写/任意字符串穿透整条服务端闸链
PositionStatus = Literal["watch", "holding", "exited"]
NextAction = Literal["observe", "buy", "add", "hold", "reduce", "sell"]
LogicStatus = Literal["valid", "weakened", "invalid"]


class ReviewBase(BaseModel):
    symbol: str
    name: Optional[str] = ""
    review_date: str                       # "2026-07-10"
    trend_summary: Optional[str] = ""      # 今日走势
    reason: Optional[str] = ""             # 涨跌原因
    technical_analysis: Optional[str] = "" # 技术形态
    market_position: Optional[str] = ""    # 市场地位
    risks: Optional[str] = ""              # 风险点
    next_day_plan: Optional[str] = ""      # 明日观察条件
    tags: Optional[str] = ""               # 标签，逗号分隔
    position_status: Optional[PositionStatus] = "watch"  # watch / holding / exited
    setup_type: Optional[str] = ""
    thesis: Optional[str] = ""
    evidence: Optional[str] = ""             # JSON string or newline-separated evidence
    trigger_price: Optional[float] = None
    stop_price: Optional[float] = None
    target_price: Optional[float] = None
    planned_position: Optional[float] = None  # percent
    invalidation: Optional[str] = ""
    strong_scenario: Optional[str] = ""
    neutral_scenario: Optional[str] = ""
    weak_scenario: Optional[str] = ""
    confidence: Optional[int] = None
    execution_score: Optional[int] = None
    result_r: Optional[float] = None
    mistake_tags: Optional[str] = ""
    emotion_cycle: Optional[str] = ""
    volume_environment: Optional[str] = ""
    operation_score: Optional[int] = None
    sector_name: Optional[str] = ""
    sector_stage: Optional[str] = ""
    counter_evidence: Optional[str] = ""
    counter_status: Optional[str] = "none"
    counter_action: Optional[str] = ""
    strong_index_min: Optional[float] = 0.5
    strong_amount_min: Optional[float] = None
    strong_extra_condition: Optional[str] = ""
    neutral_index_range: Optional[float] = 0.5
    neutral_extra_condition: Optional[str] = ""
    weak_index_max: Optional[float] = -0.5
    weak_limit_down_min: Optional[int] = 10
    weak_extra_condition: Optional[str] = ""
    quick_summary: Optional[str] = ""
    next_action: Optional[NextAction] = "observe"
    trigger_condition: Optional[str] = ""
    execution_plan: Optional[str] = ""
    holding_cost: Optional[float] = None
    current_position: Optional[float] = None
    position_unit_amount: Optional[float] = 100000
    holding_shares: Optional[float] = None
    entry_date: Optional[str] = ""
    initial_stop_price: Optional[float] = None
    max_holding_days: Optional[int] = 2
    risk_budget_pct: Optional[float] = 0.5
    logic_status: Optional[LogicStatus] = "valid"
    smart_summary: Optional[str] = ""
    smart_risk_score: Optional[int] = 0
    exit_date: Optional[str] = ""
    exit_price: Optional[float] = None
    exit_reason: Optional[str] = ""
    discipline_violations: Optional[str] = ""
    discipline_override_reason: Optional[str] = ""
    tomorrow_permission: Optional[str] = ""
    tomorrow_action: Optional[str] = ""
    tomorrow_max_position: Optional[float] = None
    tomorrow_plan_reasons: Optional[str] = ""
    plan_triggered: Optional[Literal["", "yes", "no", "not_applicable"]] = ""
    execution_status: Optional[Literal["", "executed", "partial", "missed", "not_applicable"]] = ""
    deviation_reason: Optional[str] = ""
    plan_checked_at: Optional[str] = ""


class ReviewCreate(ReviewBase):
    pass


class ReviewUpdate(BaseModel):
    name: Optional[str] = None
    trend_summary: Optional[str] = None
    reason: Optional[str] = None
    technical_analysis: Optional[str] = None
    market_position: Optional[str] = None
    risks: Optional[str] = None
    next_day_plan: Optional[str] = None
    tags: Optional[str] = None
    position_status: Optional[PositionStatus] = None
    setup_type: Optional[str] = None
    thesis: Optional[str] = None
    evidence: Optional[str] = None
    trigger_price: Optional[float] = None
    stop_price: Optional[float] = None
    target_price: Optional[float] = None
    planned_position: Optional[float] = None
    invalidation: Optional[str] = None
    strong_scenario: Optional[str] = None
    neutral_scenario: Optional[str] = None
    weak_scenario: Optional[str] = None
    confidence: Optional[int] = None
    execution_score: Optional[int] = None
    result_r: Optional[float] = None
    mistake_tags: Optional[str] = None
    emotion_cycle: Optional[str] = None
    volume_environment: Optional[str] = None
    operation_score: Optional[int] = None
    sector_name: Optional[str] = None
    sector_stage: Optional[str] = None
    counter_evidence: Optional[str] = None
    counter_status: Optional[str] = None
    counter_action: Optional[str] = None
    strong_index_min: Optional[float] = None
    strong_amount_min: Optional[float] = None
    strong_extra_condition: Optional[str] = None
    neutral_index_range: Optional[float] = None
    neutral_extra_condition: Optional[str] = None
    weak_index_max: Optional[float] = None
    weak_limit_down_min: Optional[int] = None
    weak_extra_condition: Optional[str] = None
    quick_summary: Optional[str] = None
    next_action: Optional[NextAction] = None
    trigger_condition: Optional[str] = None
    execution_plan: Optional[str] = None
    holding_cost: Optional[float] = None
    current_position: Optional[float] = None
    position_unit_amount: Optional[float] = None
    holding_shares: Optional[float] = None
    entry_date: Optional[str] = None
    initial_stop_price: Optional[float] = None
    max_holding_days: Optional[int] = None
    risk_budget_pct: Optional[float] = None
    logic_status: Optional[LogicStatus] = None
    smart_summary: Optional[str] = None
    smart_risk_score: Optional[int] = None
    exit_date: Optional[str] = None
    exit_price: Optional[float] = None
    exit_reason: Optional[str] = None
    discipline_violations: Optional[str] = None
    discipline_override_reason: Optional[str] = None
    tomorrow_permission: Optional[str] = None
    tomorrow_action: Optional[str] = None
    tomorrow_max_position: Optional[float] = None
    tomorrow_plan_reasons: Optional[str] = None
    plan_triggered: Optional[Literal["", "yes", "no", "not_applicable"]] = None
    execution_status: Optional[Literal["", "executed", "partial", "missed", "not_applicable"]] = None
    deviation_reason: Optional[str] = None
    plan_checked_at: Optional[str] = None


class ReviewOut(ReviewBase):
    id: int

    model_config = ConfigDict(from_attributes=True)


class ReviewVersionOut(BaseModel):
    id: int
    review_id: int
    symbol: str
    review_date: str
    version_no: int
    reason: str = ""
    changed_fields: list[str] = Field(default_factory=list)
    snapshot: dict = Field(default_factory=dict)
    created_at: str = ""


class PoolItemCreate(BaseModel):
    review_date: str
    symbol: str
    name: Optional[str] = ""
    priority: Literal["holding", "focus", "normal"] = "normal"


class PoolItemUpdate(BaseModel):
    name: Optional[str] = None
    priority: Optional[Literal["holding", "focus", "normal"]] = None
    status: Optional[Literal["pending", "in_progress", "done"]] = None
    sort_order: Optional[int] = None
    stop_order_confirmed: Optional[bool] = None


class PoolItemOut(BaseModel):
    id: int
    review_date: str
    symbol: str
    name: str
    priority: str
    status: str
    sort_order: int
    risk_score: int = 0
    logic_status: str = ""
    latest_position_status: str = ""
    active_stop_price: float = 0
    latest_close: Optional[float] = None
    stop_order_confirmed: bool = False
    suggested_action: str = "observe"
    suggested_action_label: str = "观察"
    suggested_action_reason: str = ""
    auto_review_status: str = ""
    auto_data_date: str = ""
    auto_asset_type: str = ""
    auto_action: str = ""
    auto_action_label: str = ""
    auto_summary: str = ""
    auto_current_price: Optional[float] = None
    auto_stop_price: Optional[float] = None
    auto_stop_basis: str = ""
    auto_stop_triggered: bool = False
    auto_risk_per_share: Optional[float] = None
    auto_remaining_risk_yuan: Optional[float] = None
    auto_risk_budget_yuan: Optional[float] = None
    auto_max_shares: Optional[float] = None
    auto_excess_shares: Optional[float] = None
    auto_target_1r: Optional[float] = None
    auto_target_2r: Optional[float] = None
    auto_resistance_price: Optional[float] = None
    auto_target_basis: str = ""
    auto_trailing_plan: str = ""
    auto_sector: str = ""
    auto_sector_group: str = ""
    auto_sector_label: str = ""
    auto_market_permission: str = ""
    auto_market_label: str = ""
    auto_trigger_condition: str = ""
    auto_execution_plan: str = ""
    auto_ma10: Optional[float] = None
    auto_ma20: Optional[float] = None
    auto_atr14: Optional[float] = None
    auto_generated_at: str = ""
    auto_error: str = ""


class AutoReviewRequest(BaseModel):
    review_date: str
    symbols: list[str] = Field(default_factory=list, max_length=30)


class RiskSettingsBase(BaseModel):
    account_equity_yuan: float = Field(0, ge=0)
    available_cash_yuan: float = Field(0, ge=0)
    daily_pnl_yuan: float = 0
    weekly_drawdown_pct: float = Field(0, ge=0)
    daily_loss_limit_pct: float = Field(2, gt=0, le=20)
    weekly_drawdown_limit_pct: float = Field(5, gt=0, le=50)
    max_portfolio_stop_loss_pct: float = Field(2, gt=0, le=20)
    status_date: str = ""


class RiskSettingsUpdate(RiskSettingsBase):
    pass


class RiskSettingsOut(RiskSettingsBase):
    id: int = 1


class DailyMemoBase(BaseModel):
    review_date: str
    content: str = Field("", max_length=10000)


class DailyMemoCreate(DailyMemoBase):
    pass


class DailyMemoOut(DailyMemoBase):
    id: Optional[int] = None
    source_date: Optional[str] = None
    is_carried: bool = False
    created_at: str = ""
    updated_at: str = ""


ThemeSourceLevel = Literal["S", "A", "B", "C"]


class ThemeSuggestionRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=10000)


class ThemeSuggestionOut(BaseModel):
    suggestions: list[str]
    sectors: list[str]


class ThemeEventCreate(BaseModel):
    review_date: str
    title: str = Field(..., min_length=1, max_length=120)
    content: str = Field("", max_length=10000)
    source_level: ThemeSourceLevel = "B"
    source_name: str = Field("", max_length=80)
    source_url: str = Field("", max_length=1000)
    sector: str = Field("", max_length=40)


class ThemeEventUpdate(BaseModel):
    title: Optional[str] = Field(None, min_length=1, max_length=120)
    content: Optional[str] = Field(None, max_length=10000)
    source_level: Optional[ThemeSourceLevel] = None
    source_name: Optional[str] = Field(None, max_length=80)
    source_url: Optional[str] = Field(None, max_length=1000)
    sector: Optional[str] = Field(None, min_length=1, max_length=40)


class ThemeEventOut(BaseModel):
    id: int
    review_date: str
    title: str
    content: str = ""
    source_level: ThemeSourceLevel
    source_name: str = ""
    source_url: str = ""
    sector: str
    suggested_sectors: list[str] = Field(default_factory=list)
    validation_status: Literal["unconfirmed", "price_confirmed", "funds_confirmed", "overheated", "invalid"]
    validation_summary: str
    risk_status: Literal["normal", "restricted", "blocked"]
    market_permission: str
    flow_signal: str
    flow_signal_label: str
    sector_pct_chg: Optional[float] = None
    sector_5d_pct_chg: Optional[float] = None
    sector_up_ratio: Optional[float] = None
    sector_amount_change_pct: Optional[float] = None
    etf_net_inflow_5d_yi: Optional[float] = None
    created_at: str = ""
    updated_at: str = ""


# ---------------- 选股跟踪 ----------------

class ScreenerCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=40)
    # 2000：自动选股器 desc 数百字（含预注册判据），200 上限会把界面带描述的
    # PATCH 整个拒掉（2026-09-10 审查）
    description: str = Field("", max_length=2000)
    hold_days: int = Field(5, ge=1, le=30)          # 入选后观察的交易日数
    target_pct: float = Field(5.0, ge=0, le=100)    # 达标阈值(%)，仅用于"达标率"，不影响胜率(>0)
    benchmark: str = Field("000300.SH", max_length=20)  # 相对强弱基准指数 ts_code
    color: str = Field("", max_length=20)
    sort_order: int = 0


class ScreenerUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=40)
    description: Optional[str] = Field(None, max_length=2000)
    hold_days: Optional[int] = Field(None, ge=1, le=30)
    target_pct: Optional[float] = Field(None, ge=0, le=100)
    benchmark: Optional[str] = Field(None, max_length=20)
    color: Optional[str] = Field(None, max_length=20)
    sort_order: Optional[int] = None
    archived: Optional[bool] = None


class ScreenerOut(BaseModel):
    id: int
    name: str
    description: str = ""
    hold_days: int = 5
    target_pct: float = 5.0
    benchmark: str = "000300.SH"
    color: str = ""
    sort_order: int = 0
    archived: bool = False
    tier: str = "B"            # 准入分级（2026-09-16 拍板C）：A现役/B观察/C退役
    tier_label: str = "观察"
    pick_count: int = 0
    created_at: str = ""
    updated_at: str = ""

    model_config = ConfigDict(from_attributes=True)


class ScreenerPickBatchCreate(BaseModel):
    pick_date: str                                  # "2026-07-24"，手动录入的入选日
    symbols: list[str] = Field(default_factory=list, max_length=100)
    note: str = Field("", max_length=200)


class ScreenerPickUpdate(BaseModel):
    note: Optional[str] = Field(None, max_length=200)


class ScreenerThesisOut(BaseModel):
    status: str  # 待验证/符合预期/走弱/条件失效/数据不足
    detail: str = ""


class CrossHitOut(BaseModel):
    """同票当日他器命中（证据层，2026-10-02）：器间交互可见性。"""
    screener_id: int
    name: str = ""
    tier: str = "B"
    shadow: bool = False   # 影子票（防守段样本，弱化展示但保留可见）


class StrategyEvidenceOut(BaseModel):
    """器证据卡摘要：准入分级 × T+1 现行代战绩 × 信号档切片（读取时现算）。"""
    strength: str = "weak"          # strong/positive/weak（预注册口径见 screener_intelligence）
    strength_label: str = "弱证据"
    chip: str = ""                  # 人话证据文案（含样本足否明示）
    regime_tag: Optional[str] = None  # 信号日行情档（沪深300四档；None=基准缺失）
    n_regime: int = 0
    win_regime: Optional[float] = None
    med_regime: Optional[float] = None
    n_all: int = 0
    win_all: Optional[float] = None
    med_all: Optional[float] = None


class TodayOverviewStrategyOut(BaseModel):
    screener_id: int
    screener_name: str
    note: str = ""
    risk: str = ""
    thesis: Optional[ScreenerThesisOut] = None
    tier: str = "B"                     # 准入分级（证据层）
    tier_label: str = "观察"
    redline: bool = False               # 该票此器票面含红线标注
    evidence: Optional[StrategyEvidenceOut] = None


class TodayOverviewItemOut(BaseModel):
    symbol: str
    name: str
    sector: str = ""
    latest_cum: Optional[float] = None
    best_sort: int = 0
    strategies: list[TodayOverviewStrategyOut] = Field(default_factory=list)
    evidence_tier: str = "weak"        # strong/positive/weak（红线降层在服务端完成）
    evidence_note: str = ""            # 人话分层说明（最强策略证据 chip）
    redline: bool = False


class TodayOverviewOut(BaseModel):
    date: Optional[str] = None
    count: int = 0
    items: list[TodayOverviewItemOut] = Field(default_factory=list)


class RegimeFitEvidenceOut(BaseModel):
    """器适配榜行的结构化档切片（10-02 契约2 数据源：盘面感知排序用）。"""
    regime_tag: Optional[str] = None
    regime: Optional[dict] = None   # {n, win, med}（screener_intelligence._stats_of 口径）
    all: Optional[dict] = None
    # T+1 口径显式标注（2026-10-17 Phase 1-C）：与盘面路由 "end"=T+2 分裂待拍板
    exit_basis: Optional[str] = None


class RegimeFitItemOut(BaseModel):
    """器适配榜行：今日盘面 × 器证据卡（读取时现算）。"""
    screener_id: int
    name: str = ""
    tier: str = "B"
    tier_label: str = "观察"
    strength: str = "weak"
    strength_label: str = "弱证据"
    chip: str = ""
    sort_order: int = 0
    evidence: Optional[RegimeFitEvidenceOut] = None


class RegimeFitOut(BaseModel):
    date: Optional[str] = None
    regime_tag: Optional[str] = None   # 大跌/弱势/震荡/普涨；None=基准缺失
    bench_pct: Optional[float] = None
    items: list[RegimeFitItemOut] = Field(default_factory=list)
    count: int = 0


class BreadthSwitchTodayOut(BaseModel):
    state: Optional[str] = None        # 开/关；None=未知（缺档不借邻日）
    avg_ratio: Optional[float] = None  # 10日均上涨占比 0-1
    reason: str = ""


class BreadthSwitchScreenerOut(BaseModel):
    screener_id: int
    name: str = ""
    backtest: dict = Field(default_factory=dict)   # {开/关/未知: {n, days, win, avg, med}}
    forward: dict = Field(default_factory=dict)


class BreadthSwitchOut(BaseModel):
    """宽度开关·前向验证（2026-11-19，只标注不拦截，读取时现算）。"""
    date: Optional[str] = None
    today: BreadthSwitchTodayOut = Field(default_factory=BreadthSwitchTodayOut)
    params: dict = Field(default_factory=dict)
    total: dict = Field(default_factory=dict)      # {backtest/forward: {开/关/未知: stat}}
    per_screener: list[BreadthSwitchScreenerOut] = Field(default_factory=list)
    verdict: dict = Field(default_factory=dict)    # {status: collecting/pass/fail, text}




class ScreenerPickOut(BaseModel):
    id: int
    screener_id: int
    pick_date: str
    symbol: str
    name: str = ""
    entry_close: Optional[float] = None
    entry_trade_date: str = ""
    note: str = ""
    sector: str = ""
    risk_level: str = ""
    regime_tag: Optional[str] = None     # 信号日行情档（③ 2026-09-16）：大跌/弱势/震荡/普涨
    regime_badge: str = ""               # 批次头/票面展示文案（含战绩与样本足否明示）
    day_returns: list[Optional[float]] = Field(default_factory=list)  # T+1..T+N 逐日累计涨幅%；null=停牌/缺价占位（10-05）
    max_return_pct: Optional[float] = None
    end_return_pct: Optional[float] = None
    next_day_return_pct: Optional[float] = None
    day_excess: list[Optional[float]] = Field(default_factory=list)   # T+1..T+N 逐日超额%；null 同上
    max_excess_pct: Optional[float] = None
    end_excess_pct: Optional[float] = None
    next_day_excess_pct: Optional[float] = None
    settled: bool = False
    # T+1 纯一字（竞价封死买不进）：作废不计战绩。0181bb5 漏了响应模型字段，
    # FastAPI response_model 把 _pick_out 的 unbuyable 剥掉，前端从未收到
    unbuyable: bool = False
    sample_kind: str = "live"   # live=实时 / rebuilt=补扫重建（块1b；response_model 丢字段同 0181bb5 坑，9/8 二犯已修）
    thesis: Optional[ScreenerThesisOut] = None  # 入选条件跟踪（块2，#13/#18/#22）
    cross_hits: list[CrossHitOut] = Field(default_factory=list)  # 同票当日他器命中（证据层）
    cross_hit_count: int = 0
    redline: bool = False      # 票面 note 含红线标注（调控红线距离风险）
    available_days: int = 0
    evaluated_at: str = ""
    created_at: str = ""

    model_config = ConfigDict(from_attributes=True)


class ScreenerDayPoint(BaseModel):
    day: int                                        # 1=次日(T+1)
    avg_ret: float                                  # 当日平均累计涨幅%
    win_rate: float                                 # 当日上涨只数占比%
    sample: int                                     # 当日有数据的样本数
    median: float = 0.0                             # 中位数涨幅%
    p25: float = 0.0                                # 下四分位涨幅%
    p75: float = 0.0                                # 上四分位涨幅%


class ScreenerRegimeStatOut(BaseModel):
    regime: str   # 进攻/试错/防守/未标注（信号日 market_pulse posture_class）
    n: int
    win_rate: Optional[float] = None
    avg_end: Optional[float] = None


class ScreenerStatsOut(BaseModel):
    screener_id: int
    name: str
    hold_days: int
    target_pct: float
    benchmark: str = "000300.SH"
    benchmark_name: str = "沪深300"
    window: str
    total_picks: int
    settled_picks: int
    legacy_excluded: int = 0  # 「旧规·」旧参数样本数，已从统计剔除（F2 分轨 2026-09-02）
    shadow_excluded: int = 0  # 「影子·」姿态闸冻结段样本数，主口径剔除、分轨可查（2026-09-16 拍板A）
    avg_day2_margin: float | None = None  # 第2日边际=终局超额−次日超额（负=T+2吐回，①退出纪律数据面）
    avg_max_drawdown: float | None = None  # 期间平均最大回撤（相对买入价累计最低，2026-09-08）
    by_regime: list[ScreenerRegimeStatOut] = Field(default_factory=list)  # 环境分组（块3）
    curve: list[ScreenerDayPoint] = Field(default_factory=list)
    curve_excess: list[ScreenerDayPoint] = Field(default_factory=list)
    avg_max_return: Optional[float] = None
    avg_end_return: Optional[float] = None
    avg_next_day_return: Optional[float] = None
    win_end: Optional[float] = None
    win_max: Optional[float] = None
    win_next: Optional[float] = None
    hit_end: Optional[float] = None
    hit_max: Optional[float] = None
    hit_next: Optional[float] = None
    avg_max_excess: Optional[float] = None
    avg_end_excess: Optional[float] = None
    avg_next_excess: Optional[float] = None
    # 日均口径（2026-09-27）：先每日均值再对日平均——按票口径会让大票量日
    # 权重数倍于安静日；与按票口径并排供解读。天数<2 无意义为 None。
    avg_end_excess_by_day: Optional[float] = None
    days_in_day_avg: Optional[int] = None
    win_end_excess: Optional[float] = None
    win_max_excess: Optional[float] = None
    win_next_excess: Optional[float] = None
    hit_end_excess: Optional[float] = None
    hit_max_excess: Optional[float] = None
    hit_next_excess: Optional[float] = None
    median_end_return: Optional[float] = None
    median_end_excess: Optional[float] = None
    best_exit_day: Optional[int] = None


# ---------------- 低位修复雷达 · 信号账本 ----------------

class RadarSignalOut(BaseModel):
    id: int
    ts_code: str
    signal_type: str = "etf_repair"
    instrument_type: str = "etf"
    board_code: str = ""
    name: str = ""
    sector: str = ""
    sector_display: Optional[str] = None
    role: str = ""
    signal_date: str
    stage: str = ""                       # first_repair / repair_confirmed
    score: Optional[float] = None
    confidence: Optional[float] = None
    coverage: Optional[float] = None
    evidence: list[str] = Field(default_factory=list)
    invalidation: str = ""
    snapshot_at: str = ""
    trigger_close: Optional[float] = None
    sector_relative_pct: Optional[float] = None
    flow_3d_yi: Optional[float] = None
    large_order_net_yi: Optional[float] = None
    sector_up_ratio: Optional[float] = None
    day_returns: list[Optional[float]] = Field(default_factory=list)
    max_return_pct: Optional[float] = None
    end_return_pct: Optional[float] = None
    next_day_return_pct: Optional[float] = None
    day_excess: list[Optional[float]] = Field(default_factory=list)
    max_excess_pct: Optional[float] = None
    end_excess_pct: Optional[float] = None
    next_day_excess_pct: Optional[float] = None
    # P0-2（2026-11-03）：T+1 开盘可交易口径双轨列；tradable=0 纯指数/情绪口径不计 edge
    t1_end_return_pct: Optional[float] = None
    t1_next_day_return_pct: Optional[float] = None
    t1_max_drawdown_pct: Optional[float] = None
    tradable: int = 1
    max_drawdown_pct: Optional[float] = None
    price_settled: bool = False
    settled: bool = False
    evaluated_at: str = ""
    created_at: str = ""

    model_config = ConfigDict(from_attributes=True)


class RadarGroupStat(BaseModel):
    key: str
    label: str
    total: int
    settled: int
    win_end_excess: Optional[float] = None
    avg_end_excess: Optional[float] = None
    # P0-2：t1（T+1 开盘可交易）口径分诊字段
    t1_avg_end_return: Optional[float] = None
    t1_win_rate: Optional[float] = None
    tradable_n: int = 0
    edge_verdict: str = ""


class RadarHorizonMetric(BaseModel):
    day: int
    sample: int
    avg_return: Optional[float] = None
    avg_excess: Optional[float] = None
    win_rate: Optional[float] = None


class RadarLedgerStatsOut(BaseModel):
    window: str
    total_signals: int
    price_settled_signals: int
    settled_signals: int
    hold_days: int
    benchmark_name: str = "沪深300"
    curve: list[ScreenerDayPoint] = Field(default_factory=list)
    curve_excess: list[ScreenerDayPoint] = Field(default_factory=list)
    horizon_metrics: list[RadarHorizonMetric] = Field(default_factory=list)
    history_ready: bool = False
    history_message: str = ""
    avg_max_return: Optional[float] = None
    avg_end_return: Optional[float] = None
    avg_next_day_return: Optional[float] = None
    win_end: Optional[float] = None
    win_max: Optional[float] = None
    win_next: Optional[float] = None
    avg_max_excess: Optional[float] = None
    avg_end_excess: Optional[float] = None
    avg_next_excess: Optional[float] = None
    win_end_excess: Optional[float] = None
    win_max_excess: Optional[float] = None
    win_next_excess: Optional[float] = None
    avg_max_drawdown: Optional[float] = None
    worst_max_drawdown: Optional[float] = None
    by_camp: list[RadarGroupStat] = Field(default_factory=list)
    by_stage: list[RadarGroupStat] = Field(default_factory=list)
    by_signal_type: list[RadarGroupStat] = Field(default_factory=list)
