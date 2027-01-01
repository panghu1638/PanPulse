export interface Stock {
  ts_code: string;   // "600519.SH"
  symbol: string;    // "600519"
  name: string;      // "贵州茅台"
  area?: string;
  industry?: string;
  asset_type?: "stock" | "etf";
}

export interface Quote {
  symbol: string;
  name: string;
  asset_type: "stock" | "etf";
  trade_date: string;
  open: number | null;
  high: number | null;
  low: number | null;
  close: number | null;
  pre_close: number | null;
  change: number | null;
  pct_chg: number | null;       // 涨跌幅 %
  amount_yuan: number | null;   // 成交额（元）
  vol_lots: number | null;      // 成交量（手）
  turnover_rate: number | null; // 换手率 %
  pe: number | null;
  pb: number | null;
  total_mv: number | null;      // 总市值（万元）
  circ_mv: number | null;       // 流通市值（万元）
}

export interface KlineItem {
  date: string;
  open: number | null;
  close: number | null;
  high: number | null;
  low: number | null;
  vol: number | null;     // 手
  amount: number | null;  // 千元
}

export interface MoneyflowItem {
  date: string;
  net_mf_amount: number | null;     // 净流入额（万元）
  buy_sm_amount?: number | null;
  sell_sm_amount?: number | null;
  buy_md_amount?: number | null;
  sell_md_amount?: number | null;
  buy_lg_amount: number | null;     // 大单买
  sell_lg_amount: number | null;
  buy_elg_amount: number | null;    // 特大单买
  sell_elg_amount: number | null;
}

// ---------------- X_44 主图指标 / 分时 / 板块排名 ----------------

export interface StockIndicatorItem {
  date: string;
  x3: number | null;             // X3 多空趋势线
  overheat?: number | null;      // 过热防追高轨（X3 × (1 + 12%/18%/22%)）
  dev_pct?: number | null;       // 收盘偏离多空线 %
  is_overheat?: boolean;         // 是否处于过热禁追区
  supp: number | null;           // 支撑 = 10日最低
  pres: number | null;           // 短压 = 5日最高
  phigh: number | null;          // 前高 = 120日最高
  buy: boolean;                  // X_44 买入信号（实证无超额，主图默认隐藏）
  sell: boolean;                 // X_45 破位警示（实证 T+5 -0.47%, t=-2.81）
  vol_ma5: number | null;        // 前5日均量（手）
  vol_multiple: number | null;   // 当日量 / 前5日均量（≥2 为倍量）
  vol_kind?: "yang_surge" | "diverge_surge" | "normal"; // 真阳倍量 / 放量阴·长上影分歧 / 常态
}

export interface StockIndicators {
  symbol: string;
  trade_date: string;
  count: number;
  overheat_threshold_pct?: number;
  latest_dev_pct?: number | null;
  latest_is_overheat?: boolean;
  limit_up_20d?: number;
  limit_up_60d?: number;
  items: StockIndicatorItem[];
}

export interface IntradayMinute {
  time: string;
  price: number;
  avg: number;      // 分时均价
  vol: number;      // 手
  amount: number;   // 元
}

export interface StockIntraday {
  symbol: string;
  trade_date: string;
  available: boolean;
  reason: string;
  prev_close: number | null;
  minutes: IntradayMinute[];
}

export interface SectorRankStock {
  symbol: string;
  name: string;
  pct_chg: number | null;
  amount_yi: number | null;
  net_mf_yi: number | null;
}

export interface SectorRankResponse {
  symbol: string;
  industry: string;
  /** 概念修正后的排名池名：壳行业票显示实际跟涨概念（如 莲花控股→算力概念） */
  board_display?: string;
  shell_industry?: string;
  pool_kind?: "industry" | "concept";
  trade_date: string;
  available: boolean;
  reason: string;
  total: number;
  pct_rank: number | null;
  amount_rank: number | null;
  mf_rank: number | null;
  top: SectorRankStock[];
  target: SectorRankStock | null;
}

// ---------------- 个股强度面板 ----------------

export interface StockStrengthStock {
  close: number | null;
  pct_chg_today: number | null;
  pct_chg_3d: number | null;
  pct_chg_5d: number | null;
  pct_chg_7d: number | null;
  amount_yi_today: number | null;
  amount_vs_20d_pct: number | null;
  ma5: number | null;
  ma10: number | null;
  ma20: number | null;
  above_ma5: boolean | null;
  above_ma10: boolean | null;
  above_ma20: boolean | null;
  vs_market_today: number | null;
  vs_market_5d: number | null;
}

export interface StockStrengthMoneyflowDay {
  date: string;
  net_yi: number;
  large_net_yi: number;
}

export type StockStrengthFlowState = "sustained_inflow" | "active_reflow" | "persistent_outflow" | "mixed" | "insufficient";

export interface StockStrengthMoneyflow {
  today_net_yi: number | null;
  net_3d_yi: number | null;
  net_5d_yi: number | null;
  net_7d_yi: number | null;
  inflow_days_3d: number | null;
  inflow_days_5d: number | null;
  inflow_days_7d: number | null;
  large_net_yi_today: number | null;
  large_net_3d_yi: number | null;
  retail_net_yi_today: number | null;
  active_net_yi_today: number | null;
  structure: string | null;
  state: StockStrengthFlowState;
  state_label: string;
  daily: StockStrengthMoneyflowDay[];
}

export interface StockStrengthSector {
  matched: boolean;
  industry: string;
  sector: string;
  board_name: string;
  board_kind?: string | null;
  pct_chg_today: number | null;
  up_ratio: number | null;
  amount_yi: number | null;
  turnover_pct: number | null;
  today_net_yi: number | null;
  five_day_net_yi: number | null;
  ten_day_net_yi: number | null;
  state: string | null;
  state_label: string | null;
  lifecycle: string | null;
  lifecycle_label: string | null;
  score: number | null;
  conclusion: string | null;
  rank_percentile: number | null;
  rank_total: number | null;
  stocks_count: number | null;
  vs_market_today: number | null;
}

export interface StockStrengthRelative {
  stock_vs_sector_today: number | null;
  sector_canonical: string | null;
}

/** 个股×家族联动：所属主题家族的判词引擎口径（计数单位=家族） */
export interface StockStrengthFamily {
  family: string;
  state: string;
  state_label: string;
  direction: "bullish" | "bearish" | string;
  member_count: number;
  members?: string[];
  five_day_net_yi: number | null;
  pct_chg: number | null;
  matched_from?: string;
  /** 概念改判：壳行业家族（如 食品壳→消费白酒），实际跟涨概念家族时保留展示 */
  shell_family?: string;
  diverted?: boolean;
}

/** F10 精确概念清单：壳行业≠交易属性时的实际挂靠线索 */
export interface StockStrengthConcept {
  name: string;
  family: string;
  state?: string | null;
  state_label?: string | null;
}

export interface StockStrengthVerdict {
  headline: string;
  tags: string[];
  risk_tags: string[];
}

export interface StockStrength {
  symbol: string;
  name: string;
  industry: string;
  asset_type: "stock" | "etf";
  trade_date: string;
  as_of_latest: boolean;
  stock: StockStrengthStock;
  moneyflow: StockStrengthMoneyflow;
  sector: StockStrengthSector | null;
  family?: StockStrengthFamily | null;
  concepts?: StockStrengthConcept[];
  relative: StockStrengthRelative;
  verdict: StockStrengthVerdict;
  notes: string[];
}

export interface IndustryMove {
  name: string;
  pct_chg: number;
  amount_yi: number;
  stocks: number;
  /** 雷达主线增强字段（可选，旧接口不返回） */
  five_day_net_yi?: number | null;
  consecutive_days?: number | null;
  up_ratio?: number | null;
  state_label?: string;
}

export interface RadarDigestItem extends IndustryMove {
  sector?: string;
  board_code?: string;
  cluster?: string;
  parent_sector?: string | null;
  today_net_yi?: number | null;
  lifecycle_label?: string;
  decision_label?: string;
  score?: number | null;
  confidence?: SectorConfidence;
  confidence_score?: number | null;
  entry_type?: "new" | "reentry" | "continuing" | "unknown" | null;
  re_entry?: boolean;
  leading_subsector?: string | null;
  leading_subsector_display?: string | null;
  sector_display?: string | null;
  /** 家族口径：N 个同主题板块合并为一行（资金为成员求和，代表板取5日净额最大） */
  member_count?: number;
  members?: string[];
}

export interface MarketRadarDigest {
  schema_version?: number;
  status: "ready" | "partial" | "unavailable";
  status_label?: string;
  trade_date?: string;
  generated_at?: string;
  detail?: string;
  coverage?: number | null;
  confidence?: SectorConfidence;
  confidence_score?: number | null;
  snapshot_age_seconds?: number | null;
  source?: string;
  mainlines: RadarDigestItem[];
  watch: RadarDigestItem[];
  risks: RadarDigestItem[];
}

export interface ConfirmedMainline {
  name: string;
  pct_chg?: number;
  five_day_net_yi?: number | null;
  /** 家族口径：同主题多板块=1条主线，成员板名展开供复盘池按板名匹配 */
  member_count?: number;
  members?: string[];
}

export interface EtfFlow {
  sector: string;
  ts_code: string;
  name: string;
  manager: string;
  net_inflow_yi: number;
  pct_chg: number;
  amount_yi: number;
}

export interface SectorFlowValidation {
  sector: string;
  ts_code: string;
  name: string;
  manager: string;
  sector_etf_count: number;
  etf_net_inflow_yi: number;
  etf_net_inflow_5d_yi: number;
  etf_inflow_days_5d: number;
  etf_outflow_days_5d: number;
  etf_pct_chg: number;
  etf_amount_yi: number;
  flow_trend: "accelerating" | "stable" | "weakening" | "retreating" | "volatile" | "insufficient";
  flow_trend_label: string;
  flow_momentum_yi: number | null;
  sector_pct_chg: number | null;
  sector_5d_pct_chg: number | null;
  all_a_5d_pct_chg: number | null;
  relative_strength_5d: number | null;
  sector_positive_days_5d: number;
  sector_amount_change_pct: number | null;
  sector_up_ratio: number | null;
  sector_stocks: number;
  sector_position_20d: number | null;
  position_label: string;
  history_days: number;
  signal: "sustained_confirmed" | "funds_leading" | "price_leading" | "single_day_pulse" | "funds_weakening" | "funds_retreating" | "overheated" | "insufficient";
  signal_label: string;
  validation_group: "confirmed" | "watch" | "avoid";
  validation_group_label: string;
}

export interface MarketBoard {
  code: string;
  name: string;
  kind: "concept" | "industry";
  pct_chg: number | null;
  amount_yi: number | null;
  fund_yi?: number | null;
  turnover_pct: number | null;
  is_focus: boolean;
  sector_display?: string;
  hot_streak_days?: number | null;
  family_key?: string;
  merged_count?: number;
  data_basis?: "representative_board";
  merged_boards?: Array<{
    code: string;
    name: string;
    kind: "concept" | "industry";
    pct_chg: number | null;
    amount_yi: number | null;
    turnover_pct: number | null;
  }>;
}

export interface MarketBoardStock {
  symbol: string;
  ts_code: string;
  name: string;
  industry: string;
  industry_display?: string;
  price: number | null;
  pct_chg: number | null;
  amount_yi: number | null;
  turnover_pct: number | null;
  today_vol?: number | null;
  vol_multiple?: number | null;
}

export interface MarketBoardListResponse {
  generated_at: string;
  source: string;
  boards: MarketBoard[];
}

export interface MarketBoardStocksResponse {
  board_code: string;
  total: number;
  stocks: MarketBoardStock[];
  source?: string;
  degraded?: boolean;
  detail?: string;
}

export interface MarketLimitStock {
  symbol: string;
  ts_code: string;
  name: string;
  industry: string;
  /** 概念修正后的展示板块：壳行业票显示实际跟涨的概念名（如 莲花控股→算力概念） */
  board_display?: string;
  concept?: string | null;
  shell_industry?: string;
  /** 该概念当日涨停聚集家数（池内口径，tooltip 证据展示） */
  concept_count?: number;
  /** 定格分组键（概念线为纲）：up=概念线名或同花顺一级大类，broken/down=一级大类；旧档缺省 */
  digest_board?: string;
  /** 入线票：该线池内核心概念挂标家数 */
  digest_line_count?: number;
  /** 东财二级行业（定格名牌/悬浮证据） */
  digest_l2?: string;
  /** up 池：该组名的东财资金板块候选（同名→线族成员→一级别名，按优先级） */
  digest_fund_boards?: string[];
  price: number | null;
  pct_chg: number | null;
  amount_yi: number | null;
  turnover_pct: number | null;
  sealed_amount_yi: number | null;
  /** 流通市值（亿）：小盘更易走出连板；封单含金量另看封成比 */
  float_mv_yi?: number | null;
  /** 主力净流入（亿，超大单+大单净额，东财f62）：仅最新交易日池与收盘存档有值，历史留空隐藏 */
  main_net_yi?: number | null;
  streak: number;
  limit_days: number;
  limit_count: number;
  first_limit_time: string | null;
  last_limit_time: string | null;
  open_count: number;
  /** 板形态：一字/T字/秒板/早盘/盘中/尾盘（首封时间+炸次推得） */
  board_type?: string;
  /** 开盘涨幅%（今开vs昨收，仅当日 live 池有；低开拉板=地天板一眼可见） */
  open_pct?: number | null;
}

export interface MarketLimitPoolResponse {
  trade_date: string;
  direction: "up" | "down" | "broken";
  total: number;
  stocks: MarketLimitStock[];
  source: string;
  /** 请求日的上一开市日（后端交易日历口径）；日历查询失败时为空串 */
  prev_trade_date?: string;
}

/** 三池＋桶快照打包（盘中页分钟轮询单请求）：三池与快照共用同一次交易日
 * 解析，9:25 切日不错配；prev_trade_date 竞价窗全程稳定 */
export interface MarketLimitPoolsBundleResponse {
  trade_date: string;
  prev_trade_date: string;
  up: MarketLimitPoolResponse;
  down: MarketLimitPoolResponse;
  broken: MarketLimitPoolResponse;
  snapshots: MarketLimitSnapshotsResponse;
}

/** 盘中5分钟桶快照：单桶聚合（家数/炸板率/最高板） */
export interface MarketLimitSnapshotBucket {
  bucket: string;
  up: number;
  down: number;
  broken: number;
  broken_rate: number | null;
  highest_board: number | null;
  /** 封板节奏：与上一桶 up 池身份集对比的新进/退出数（首桶为 null） */
  new_up?: number | null;
  gone_up?: number | null;
  /** 本桶新进涨停池的代码列表（首桶为空）：供时段板块带聚合 */
  new_up_symbols?: string[];
  /** 炸板节奏：与上一桶 broken 池身份集对比的新进数（首桶/缺行为 null） */
  new_broken?: number | null;
  /** 本桶新进炸板池的代码列表（首桶为空）：供时段板块带聚合 */
  new_broken_symbols?: string[];
  /** 跌停节奏：与上一桶 down 池身份集对比的新进数（首桶/缺行为 null） */
  new_down?: number | null;
  /** 本桶新进跌停池的代码列表（首桶为空）：定格digest跌停首触时间来源 */
  new_down_symbols?: string[];
}

/** 前一桶 diff 基线：身份集合 + 连板数映射 */
export interface MarketLimitSnapshotBaseline {
  bucket: string;
  up: string[];
  down: string[];
  broken: string[];
  streaks: Record<string, number>;
}

export interface MarketLimitSnapshotsResponse {
  trade_date: string;
  latest_bucket: string | null;
  buckets: MarketLimitSnapshotBucket[];
  baseline: MarketLimitSnapshotBaseline | null;
  /** 首桶 up 池身份集（当天首波；用于识别炸后回封的「再进」） */
  first_up_pool?: string[];
  /** 首桶 broken 池身份集（用于识别回封后再炸的「再炸」；早盘常为空） */
  first_broken_pool?: string[];
  /** 首桶 down 池身份集（定格digest跌停首触时间的种子） */
  first_down_pool?: string[];
}

export interface SealDecayResponse {
  trade_date: string;
  latest_bucket: string | null;
  items: SealDecayRow[];
  /** 最新桶仍在池的封单票数（分母口径：榜是池内的缩水排行） */
  sealed_count?: number;
  /** 峰值封单门槛（亿）：低于它的缩水百分比全是噪声 */
  peak_min_yi?: number;
  /** 无封单流水（旧桶/无桶日）时的口径说明 */
  note?: string;
}

export interface SealDecayRow {
  ts_code: string;
  name: string;
  streak?: number | null;
  peak_yi: number;
  peak_bucket: string;
  latest_yi: number;
  latest_bucket: string;
  shrink_pct: number;
}

export interface HotMoneyActivity {
  trade_date: string;
  ts_code: string;
  stock_name: string;
  industry: string;
  /** 概念修正后的展示板块：壳行业票显示实际跟涨的概念名（peek 只读缓存，尽力富化） */
  board_display?: string;
  close: number | null;
  pct_chg: number | null;
  seat: string;
  buy_yi: number;
  sell_yi: number;
  net_yi: number;
  buy_rate: number | null;
  sell_rate: number | null;
  period: "当日榜" | "3日榜";
  reason: string;
  direction: "买入" | "卖出" | "平衡";
  behavior: string;
  limit_streak?: number | null;
  float_ratio_pct?: number | null;
  t1_pct?: number | null;
}

export interface HotMoneySeatStats {
  sample_count: number;
  avg_t1_excess_pct: number | null;
  t1_win_rate_pct: number | null;
  win_rate_note: string | null;
  avg_t3_excess_pct: number | null;
  eligible_follows: number;
  one_day_trip_rate: number | null;
  continuation_rate: number | null;
  style: "one_day_trip" | "lockup" | "mixed" | "unknown";
  style_label: string;
  window_buy_count: number;
}

export interface HotMoneySeat {
  key: string;
  name: string;
  patterns: string[];
  tier: string;
  confidence: "高" | "中" | "低";
  note: string;
  active_days: number;
  today_records: number;
  record_count: number;
  disclosed_net_yi: number;
  today_net_yi: number;
  state: string;
  latest_trade_date: string | null;
  latest_stock: string | null;
  latest_behavior: string | null;
  activities: HotMoneyActivity[];
  stats?: HotMoneySeatStats | null;
}

export interface HotMoneySynergyStock {
  ts_code: string;
  stock_name: string;
  industry: string;
  /** 概念修正后的展示板块：壳行业票显示实际跟涨的概念名 */
  board_display?: string;
  concept?: string | null;
  pct_chg: number | null;
  seat_count: number;
  seat_names: string[];
  total_net_yi: number;
  float_ratio_pct: number | null;
  limit_streak: number | null;
  camp_label: string | null;
  mainline_state: "resonance" | "leader" | "against" | null;
}

export interface HotMoneyWatchItem {
  ts_code: string;
  stock_name: string;
  industry: string;
  /** 概念修正后的展示板块：壳行业票显示实际跟涨的概念名 */
  board_display?: string;
  pct_chg: number | null;
  total_net_yi: number;
  limit_streak: number | null;
  kind: "focus" | "caution" | "avoid";
  reasons: string[];
  lasa_net_yi?: number;
}

export interface HotMoneyUnknownStockSeat {
  seat: string;
  net_yi: number;
  activity_state: "new" | "repeat" | "candidate";
  active_days: number;
  avg_t1_excess_pct: number | null;
  sample_count: number;
}

export interface HotMoneyUnknownStock {
  ts_code: string;
  stock_name: string;
  industry: string;
  /** 概念修正后的展示板块：壳行业票显示实际跟涨的概念名 */
  board_display?: string;
  pct_chg: number | null;
  net_yi: number;
  buy_net_yi: number;
  sell_net_yi: number;
  seat_count: number;
  seats: HotMoneyUnknownStockSeat[];
  direction: "buy" | "sell" | "mixed";
  camp_label: string | null;
  mainline_state: "resonance" | "leader" | "against" | null;
  verdict: "focus" | "observe" | "risk" | "divergence";
  verdict_label: string;
}

export interface HotMoneyCandidateSeat {
  seat: string;
  buy_count: number;
  total_buy_yi: number;
  total_net_yi: number;
  latest_trade_date: string;
  sample_count: number;
  avg_t1_excess_pct: number | null;
  t1_win_rate_pct: number | null;
  win_rate_note: string | null;
  avg_t3_excess_pct: number | null;
  score: number;
}

export interface HotMoneyCaptureStatus {
  state: "ready" | "pending" | "stale" | "error";
  requested_date: string;
  latest_captured_date: string | null;
  last_attempt_at: string | null;
  retry_after_seconds: number | null;
  message: string;
}

export interface HotMoneyOverview {
  trade_date: string;
  lookback: number;
  from_date: string;
  source: string;
  source_label: string;
  capture: HotMoneyCaptureStatus;
  notes: string[];
  today_record_count: number;
  today_net_yi: number;
  active_seat_count: number;
  today_active_seat_count: number;
  seats: HotMoneySeat[];
  synergy_stocks?: HotMoneySynergyStock[];
  tomorrow_watchlist?: HotMoneyWatchItem[];
  watch_stats?: HotMoneyWatchStat[];
  unknown_big_stocks?: HotMoneyUnknownStock[];
  candidate_pool?: HotMoneyCandidateSeat[];
  stats_window_sessions?: number;
  stats_baseline_days?: number;
  mainline?: { available: boolean; leaders: string[]; laggards: string[] };
}

export interface HotMoneyWatchStat {
  kind: "focus" | "caution" | "avoid";
  kind_label: string;
  sample_count: number;
  avg_t1_excess_pct: number | null;
  excess_positive_rate_pct: number | null;
  avg_fade_pct: number | null;
  note: string | null;
}

// ---------------- 席位显微镜（seat-scope，10-01-seat-scope） ----------------

/** 请求窗口 vs 库内实际可用窗：不足时 capped_by_data=true + note 显性标注 */
export interface SeatScopeWindow {
  requested_days: number;
  available_sessions: number;
  from_date: string | null;
  to_date: string | null;
  capped_by_data: boolean;
  note: string | null;
}

/** hot_money 归因配置投影（陌生席位为 null） */
export interface SeatScopeMatch {
  key: string;
  name: string;
  tier: string;
  confidence: "高" | "中" | "低";
  note: string;
}

/** 席位级动向（席位档案/个股反查/跟踪时间线共用；个股反查行另有 tracked） */
export interface SeatScopeActivity {
  trade_date: string;
  ts_code: string;
  stock_name: string;
  industry: string;
  seat: string;
  period: string;
  direction: "买入" | "卖出" | "平衡";
  behavior: string;
  buy_yi: number;
  sell_yi: number;
  net_yi: number;
  buy_rank: number | null;
  sell_rank: number | null;
  pct_chg: number | null;
  t1_pct: number | null;
  tracked?: boolean;
}

export interface SeatSearchCandidate {
  seat: string;
  record_count: number;
  appearance_days: number;
  total_buy_yi: number;
  total_sell_yi: number;
  total_net_yi: number;
  latest_trade_date: string | null;
  match: SeatScopeMatch | null;
  tracked: boolean;
}

export interface SeatSearchResponse {
  q: string;
  window: SeatScopeWindow;
  candidates: SeatSearchCandidate[];
  truncated: boolean;
  source: string;
  source_label: string;
  notes: string[];
}

/** 战绩口径 = hot_money 画像（超额=减当日全部龙虎榜净买样本均值） */
export interface SeatScopeProfileStats {
  sample_count: number;
  avg_t1_excess_pct: number | null;
  t1_win_rate_pct: number | null;
  win_rate_note: string | null;
  avg_t3_excess_pct: number | null;
  eligible_follows: number;
  one_day_trip_rate: number | null;
  continuation_rate: number | null;
  style: "one_day_trip" | "lockup" | "mixed" | "unknown";
  style_label: string;
  window_buy_count: number;
}

export interface SeatProfileResponse {
  seat: string;
  match: SeatScopeMatch | null;
  tracked: boolean;
  /** 名单里真实被跟踪的席位串（归因别名场景与 seat 不同）；移除按它走 */
  tracked_name: string | null;
  window: SeatScopeWindow;
  appearance: {
    record_count: number;
    appearance_days: number;
    buy_stock_count: number;
    total_buy_yi: number;
    total_sell_yi: number;
    total_net_yi: number;
    latest_trade_date: string | null;
  };
  profile: SeatScopeProfileStats;
  activities: SeatScopeActivity[];
  source: string;
  source_label: string;
  notes: string[];
}

export interface StockSeatsDay {
  trade_date: string;
  reason: string;
  pct_chg: number | null;
  t1_pct: number | null;
  tracked: boolean;
  synergy: boolean;
  synergy_seats: string[];
  seats: SeatScopeActivity[];
}

export interface StockSeatsResponse {
  symbol: string;
  ts_code: string;
  name: string;
  available: boolean;
  window: SeatScopeWindow;
  tracked_seats: string[];
  days: StockSeatsDay[];
  summary: {
    list_day_count: number;
    tracked_appearance_count: number;
    synergy_day_count: number;
  };
  has_history: boolean;
  note: string | null;
  source: string;
  source_label: string;
  notes: string[];
}

/** 跟踪席位速览行：seats 为空表时 recent_* / activities 不出现（空态 parity） */
export interface TrackedSeatItem {
  name: string;
  note: string;
  added_at: string;
  recent_record_count?: number;
  latest_trade_date?: string | null;
  recent_net_yi?: number;
  activities?: SeatScopeActivity[];
}

export interface TrackedSeatsView {
  seats: TrackedSeatItem[];
  recent_days: number;
  recent_window: SeatScopeWindow;
  timeline: SeatScopeActivity[];
  source: string;
  source_label: string;
  notes: string[];
}

export interface TrackedSeatWriteResult {
  name: string;
  note: string;
  added_at: string;
}

export interface LowPositionEtfItem {
  ts_code: string;
  name: string;
  sector: string;
  sector_display?: string;
  role: "科技" | "防守" | "其他";
  manager: string;
  close: number;
  today_pct: number;
  three_day_pct: number;
  five_day_pct: number;
  twenty_day_pct: number;
  position_20d: number;
  drawdown_20d: number;
  position_60d: number;
  position_120d: number;
  drawdown_120d: number;
  history_days: number;
  above_ma5: boolean;
  above_ma10: boolean;
  amount_yi: number;
  amount_ratio: number | null;
  flow_5d_yi: number | null;
  flow_3d_yi: number | null;
  flow_sequence_5d: Array<{ trade_date: string; flow_yi: number | null }>;
  positive_days_3: number;
  sector_pct: number | null;
  sector_relative_pct: number | null;
  sector_up_ratio: number | null;
  large_order_net_yi: number | null;
  large_order_net_ratio: number | null;
  stage: "declining" | "stabilizing" | "first_repair" | "repair_confirmed" | "profit_taking";
  stage_label: string;
  queue: "verified" | "confirmed" | "new_trigger" | "waiting" | "failed" | "extended";
  conclusion: string;
  reason: string;
  previous_stage: "declining" | "stabilizing" | "first_repair" | "repair_confirmed" | "profit_taking" | null;
  previous_stage_label: string | null;
  validation_state: "none" | "passed" | "pending" | "failed";
  validation_label: string;
  price_pattern_backtest: {
    sample_count: number;
    next_1d_median_pct: number | null;
    next_3d_median_pct: number | null;
    next_5d_median_pct: number | null;
    win_rate_3d: number | null;
    median_adverse_5d_pct: number | null;
    period_start: string | null;
  };
  live_signal_history?: {
    signal_count: number;
    settled_count: number;
    last_signal_date: string;
    win_rate_pct: number | null;
    median_end_pct: number | null;
    median_end_excess_pct: number | null;
  } | null;
}

export interface LowPositionEtfOverview {
  trade_date: string;
  source: string;
  source_label: string;
  method: string;
  backtest_method: string;
  notes: string[];
  verified_count: number;
  new_trigger_count: number;
  confirmed_count: number;
  pending_count: number;
  failed_count: number;
  declining_count: number;
  items: LowPositionEtfItem[];
}

export interface TechnologyFlowDay {
  trade_date: string;
  flow_yi: number | null;
  valid_etf_count: number;
  sector_pct: number | null;
  all_a_pct: number | null;
  relative_pct: number | null;
  up_ratio: number | null;
  large_order_net_yi: number | null;
  large_order_net_ratio: number | null;
}

export type TechnologyFlowState = "confirmed_inflow" | "inflow_accelerating" | "inflow_weakening" | "bottom_absorption" | "persistent_outflow" | "distribution_risk" | "confirmed_reflow" | "active_retreat" | "passive_absorption" | "profit_taking" | "mixed" | "insufficient";

export interface TechnologyFlowItem {
  sector: string;
  sector_display?: string;
  side: "technology" | "defense";
  cluster: string;
  state: TechnologyFlowState;
  state_label: string;
  conclusion: string;
  net_flow_7d_yi: number | null;
  valid_flow_days: number;
  sector_etf_count: number;
  inflow_days_7d: number;
  outflow_days_7d: number;
  recent_3d_flow_yi: number | null;
  prior_4d_flow_yi: number | null;
  flow_change_yi: number | null;
  sector_return_7d: number | null;
  all_a_return_7d: number | null;
  relative_strength_7d: number | null;
  latest_up_ratio: number | null;
  latest_sector_pct: number | null;
  large_order_net_7d_yi: number | null;
  large_order_inflow_days_7d: number;
  large_order_outflow_days_7d: number;
  latest_large_order_net_yi: number | null;
  latest_large_order_net_ratio: number | null;
  large_order_coverage: number | null;
  days: TechnologyFlowDay[];
}

export interface RotationBasketDay {
  trade_date: string;
  sector_pct: number | null;
  up_ratio: number | null;
  large_order_net_yi: number | null;
  large_order_net_ratio: number | null;
  etf_flow_yi: number | null;
  valid_etf_count: number;
}

export interface RotationBasket {
  side: "technology" | "defense";
  state: TechnologyFlowState;
  state_label: string;
  conclusion: string;
  sector_count: number;
  stock_count: number;
  latest_sector_pct: number | null;
  latest_up_ratio: number | null;
  sector_return_7d: number | null;
  relative_strength_7d: number | null;
  latest_large_order_net_yi: number | null;
  latest_large_order_net_ratio: number | null;
  large_order_net_7d_yi: number | null;
  latest_etf_flow_yi: number | null;
  etf_flow_7d_yi: number | null;
  style_score: number;
  score_confidence: number;
  score_components: StyleScoreComponents;
  lifecycle_state: StyleLifecycleState;
  lifecycle_label: string;
  relative_strength_20d: number | null;
  large_order_coverage: number | null;
  valid_etf_count: number;
  days: RotationBasketDay[];
}

export interface RotationEvidenceGroup {
  key: string;
  label: string;
  side: "technology" | "defense";
  member_sectors: string[];
  state: TechnologyFlowState;
  state_label: string;
  conclusion: string;
  sector_count: number;
  stock_count: number;
  latest_sector_pct: number | null;
  latest_up_ratio: number | null;
  sector_return_7d: number | null;
  relative_strength_7d: number | null;
  latest_large_order_net_yi: number | null;
  latest_large_order_net_ratio: number | null;
  large_order_net_7d_yi: number | null;
  latest_etf_flow_yi: number | null;
  etf_flow_7d_yi: number | null;
  days: RotationBasketDay[];
}

export interface RotationFlowDay {
  trade_date: string;
  technology_pct: number | null;
  defense_pct: number | null;
  defense_advantage_pct: number | null;
  technology_up_ratio: number | null;
  defense_up_ratio: number | null;
  technology_large_order_net_yi: number | null;
  defense_large_order_net_yi: number | null;
  technology_large_order_net_ratio: number | null;
  defense_large_order_net_ratio: number | null;
  technology_etf_flow_yi: number | null;
  defense_etf_flow_yi: number | null;
}

export type StyleLifecycleState = "confirmed_reflow" | "attempted_reflow" | "latent_absorption" | "inflow_weakening" | "distribution_risk" | "active_retreat" | "persistent_outflow" | "mixed";

export interface StyleScoreComponents {
  price: number | null;
  breadth: number | null;
  active_flow: number | null;
  etf_flow: number | null;
  leadership: number | null;
}

export interface StyleScoreSide {
  trade_date: string;
  score: number;
  confidence: number;
  components: StyleScoreComponents;
  lifecycle_state: StyleLifecycleState;
  lifecycle_label: string;
  sector_pct: number | null;
  all_a_pct: number | null;
  up_ratio: number | null;
  large_order_net_yi: number | null;
  large_order_net_ratio: number | null;
  large_order_coverage: number | null;
  etf_flow_yi: number | null;
  valid_etf_count: number;
  expected_etf_count: number;
  leadership_ratio: number | null;
  relative_1d: number | null;
  relative_3d: number | null;
  relative_7d: number | null;
  relative_20d: number | null;
}

export interface StyleScoreDay {
  trade_date: string;
  technology_score: number;
  defense_score: number;
  spread: number;
  confidence: number;
  state: "defense_rotation" | "technology_rotation" | "joint_risk_on" | "joint_risk_off" | "mixed";
  state_label: string;
  risk_appetite?: number | null;
  technology_relative_1d: number | null;
  defense_relative_1d: number | null;
  technology_breadth: number | null;
  defense_breadth: number | null;
  technology_large_order_ratio: number | null;
  defense_large_order_ratio: number | null;
  technology_etf_flow_yi: number | null;
  defense_etf_flow_yi: number | null;
}

/** 风险偏好指数（2026-10-15）：-100~+100 连续读数，不设二元标签；
 *  五档区划仅用于着色与快速扫读，仓位判断仍以数值为准。 */
export interface RiskAppetiteSummary {
  value: number | null;
  zone: "deep_risk_off" | "risk_off" | "neutral" | "risk_on" | "deep_risk_on";
  zone_label: string;
  prev_value: number | null;
  trend: string;
  method: string;
}

export interface StyleRotationEngine {
  version: string;
  history_start: string;
  history_days: number;
  current_state: "defense_rotation" | "technology_rotation" | "joint_risk_on" | "joint_risk_off" | "mixed";
  current_state_label: string;
  previous_state: string | null;
  previous_state_label: string | null;
  state_duration_days: number;
  switch_count: number;
  avg_state_duration_days: number;
  trend_label: string;
  relative_winner: string;
  rotation_strength: number;
  confidence: number;
  risk_appetite: RiskAppetiteSummary;
  conclusion: string;
  confirmation: string;
  invalidation: string;
  technology: StyleScoreSide;
  defense: StyleScoreSide;
  score_days: StyleScoreDay[];
}

export interface StyleAuditEvent {
  date: string;
  side: "technology" | "defense";
  side_label: string;
  duration_days: number;
  excess_3d: number | null;
  excess_5d: number | null;
}

export interface StyleAuditSideSummary {
  label: string;
  events: number;
  hit_3d: number;
  hit_rate_3d: number | null;
  hit_5d: number;
  hit_rate_5d: number | null;
  avg_excess_3d: number | null;
  avg_excess_5d: number | null;
  avg_duration_days: number | null;
}

export interface StyleRotationAudit {
  trade_date: string;
  window_days: number;
  scored_days: number;
  switch_count: number;
  avg_state_duration_days: number;
  method: string;
  note: string;
  sides: { technology: StyleAuditSideSummary; defense: StyleAuditSideSummary };
  events: StyleAuditEvent[];
}

/** 九类互斥行业阵营分布（2026-10-15，承接退役的第三出口）：回答「钱往哪去」。
 *  证据层：不产生接管判词，不替代主线判词。 */
export interface CampDistributionItem {
  key: string;
  label: string;
  score: number;
  score_3d: number | null;
  flow_yi: number | null;
  flow_3d_yi: number | null;
  flow_7d_yi: number | null;
  sector_pct: number | null;
  up_ratio: number | null;
  trend: string;
  trend_label: string;
  stock_count: number;
}

export interface CampDistributionSummary {
  available: boolean;
  camps: CampDistributionItem[];
  dominant_label: string | null;
  method: string;
}

export type DirectSectorFundState = "sustained_inflow" | "active_reflow" | "passive_absorption" | "profit_taking" | "active_retreat" | "persistent_outflow" | "mixed" | "insufficient";

export type SectorCamp = "technology" | "defense" | "finance" | "cyclical" | "healthcare" | "newenergy" | "military" | "auto" | "emerging";
export type SectorLifecycle = "dormant" | "warming" | "launch" | "strengthening" | "divergence" | "retreat";
export type SectorDecisionState = "insufficient" | "risk" | "new_entry" | "mainline" | "watch";
export type SectorConfidence = "high" | "medium" | "low";

/** 四档资金净额（亿）：超大单/大单/中单/小单，主力净 = 超大单 + 大单 */
export interface TierNetFlows {
  super_large_net_yi?: number | null;
  large_net_yi?: number | null;
  mid_net_yi?: number | null;
  small_net_yi?: number | null;
  window_super_large_net_yi?: number | null;
  window_large_net_yi?: number | null;
  window_mid_net_yi?: number | null;
  window_small_net_yi?: number | null;
}

/** 个股级精确口径：按唯一个股并集加总（覆盖率达到门槛才发布数值） */
export interface StockLevelFlows extends TierNetFlows {
  stock_level_flow_yi?: number | null;
  stock_level_super_large_net_yi?: number | null;
  stock_level_large_net_yi?: number | null;
  stock_level_mid_net_yi?: number | null;
  stock_level_small_net_yi?: number | null;
  window_stock_level_flow_yi?: number | null;
  window_stock_level_super_large_net_yi?: number | null;
  window_stock_level_large_net_yi?: number | null;
  window_stock_level_mid_net_yi?: number | null;
  window_stock_level_small_net_yi?: number | null;
  stock_level_unique_stocks?: number | null;
  stock_level_coverage?: number | null;
}

/** 板块内个股主力净额 top 贡献（穿透：钱具体进了哪几只票） */
export interface StockContributor {
  code: string;
  name: string;
  net_yi: number | null;
}

export interface ConcentrationMeta {
  top_contributors?: StockContributor[] | null;
  flow_concentration_cr3?: number | null;
  flow_rate_pct?: number | null;
  constituent_count?: number | null;
}

export interface IntradayCampSubgroupFlow extends TierNetFlows, StockLevelFlows {
  subgroup: string;
  subgroup_label: string;
  flow_yi: number | null;
  window_flow_yi?: number | null;
  reflow_count: number;
  retreat_count: number;
  item_count: number;
}

export interface IntradayCampMemberFlow extends TierNetFlows, ConcentrationMeta {
  member_key: string;
  sector: string;
  sector_display?: string;
  board_code: string;
  board_kind?: "industry" | "theme" | null;
  flow_yi: number | null;
  window_flow_yi?: number | null;
  pct_chg: number | null;
  state: string;
  state_label: string;
  new_in_window?: boolean;
}

export interface IntradayCampFlow extends TierNetFlows, StockLevelFlows {
  camp: SectorCamp;
  camp_label: string;
  flow_yi: number | null;
  window_flow_yi?: number | null;
  reflow_count: number;
  retreat_count: number;
  item_count: number;
  subgroups?: IntradayCampSubgroupFlow[];
  members?: IntradayCampMemberFlow[];
}

export interface IntradayAuctionIndustry {
  industry: string;
  total_amount_yi: number;
  strong_amount_yi: number;
  weak_amount_yi: number;
  balance_yi: number;
  up_count: number;
  down_count: number;
  flat_count: number;
}

export interface IntradayAuctionSnapshot {
  status: "ready" | "partial" | "waiting" | "unavailable";
  status_label: string;
  point_kind: "auction";
  /** 快照归属交易日（YYYY-MM-DD，后端必带）：档案日≠页面日时不冒充今日环境 */
  trade_date?: string;
  planned_at: string;
  captured_at: string | null;
  backfilled?: boolean;
  detail?: string;
  row_count?: number;
  valid_count?: number;
  coverage?: number;
  total_amount_yi?: number;
  strong_amount_yi?: number;
  weak_amount_yi?: number;
  balance_yi?: number;
  up_count?: number;
  down_count?: number;
  flat_count?: number;
  sentiment?: "strong" | "weak" | "balanced";
  sentiment_label?: string;
  industries?: IntradayAuctionIndustry[];
  strong_industries?: IntradayAuctionIndustry[];
  weak_industries?: IntradayAuctionIndustry[];
  /** 竞价异动三榜（抢筹=高开×竞价额 / 高开 / 低开风险），仅 ready/partial 有 */
  boards?: IntradayAuctionBoards;
}

export interface IntradayAuctionBoards {
  grab: IntradayAuctionBoardRow[];
  gap_up: IntradayAuctionBoardRow[];
  gap_down: IntradayAuctionBoardRow[];
}

export interface IntradayAuctionBoardRow {
  code: string;
  name: string;
  industry: string;
  amount_yi: number;
  pct_chg: number;
}

/** 全板块窗口资金单条（2026-12-11 方案 A 配套，P0-2 同族盲区修复）：
 *  camp_flows.members 只含 emerging 动态概念，核心行业板块无窗口差分 → 定格组头
 *  资金窗与三源串联闸静默拦截。单源按最新留档行全板块输出，fail-closed： */
export interface IntradayBoardWindowFlowItem {
  sector: string;
  /** 由后端 sector_alias.decorate_response 按列表撞名规则统一装饰；撞名时=原名 */
  sector_display?: string;
  /** 当日累计主力净额（亿） */
  today_net_yi: number;
  /** 相邻检查点差分（亿）；null=上一档缺失/开盘前无基线/盘中新入选——绝不补零 */
  window_net_yi: number | null;
  state_label?: string | null;
  taxonomy_level?: "parent" | "child" | "standalone" | string | null;
  parent_sector?: string | null;
}

export interface IntradayBoardWindowFlows {
  /** ready=相邻检查点差分就绪；baseline_zero=开盘首档（基线为零，窗口=当日累计）；
   *  gap=上一档留档缺失，不跨缺口差分；waiting=尚无留档行 */
  status: "ready" | "baseline_zero" | "gap" | "waiting";
  /** 差分起点检查点（gap/baseline_zero/waiting 为 null） */
  from: string | null;
  /** 最新检查点（waiting 为 null） */
  to: string | null;
  items: IntradayBoardWindowFlowItem[];
}

export interface DirectSectorFundItem {
  sector: string;
  sector_display?: string;
  side: SectorCamp;
  cluster: string;
  taxonomy_level?: "parent" | "child" | "standalone";
  parent_sector?: string | null;
  structure_state?: "chain_resonance" | "localized_lead" | "divergent" | "mixed";
  structure_label?: string;
  structure_conclusion?: string;
  leading_subsector?: string | null;
  leading_subsector_board_code?: string | null;
  leading_subsector_pct?: number | null;
  strong_subsector_count?: number;
  positive_subsector_count?: number;
  subsector_count?: number;
  subsector_dispersion_pct?: number;
  subsectors?: Array<{
    sector: string;
    board_code: string;
    pct_chg: number | null;
    up_ratio: number | null;
    today_net_yi: number | null;
    score: number;
    state: DirectSectorFundState;
    state_label: string;
  }>;
  board_code: string;
  board_name: string;
  board_kind: "industry" | "theme" | "concept";
  today_net_yi: number | null;
  /** 资金加速度（观察层）：5日净额截面百分位较5个交易日前的变化（pp），≥+20加速/≤-20衰竭 */
  flow_accel_pp?: number | null;
  /** 末日5日净额截面百分位（0~100，加速度的基位） */
  flow_accel_pct?: number | null;
  five_day_net_yi: number | null;
  ten_day_net_yi: number | null;
  pct_chg: number | null;
  amount_yi: number | null;
  turnover_pct: number | null;
  up: number;
  down: number;
  flat: number;
  up_ratio: number | null;
  state: DirectSectorFundState;
  state_label: string;
  conclusion: string;
  is_dynamic: boolean;
  flow_rate_pct: number | null;
  flow_delta_yi: number | null;
  score: number;
  /** 当日截面百分位（截断前原始分项各自排名 × 原权重，0~100；只服务 03 展示，02 仍用 score） */
  score_pctile?: number | null;
  lifecycle: SectorLifecycle;
  lifecycle_label: string;
  is_new_entry: boolean;
  first_seen?: string | null;
  daily_new?: boolean;
  re_entry?: boolean;
  is_reentry?: boolean;
  reentry_confirmed?: boolean;
  entry_type?: "new" | "reentry" | "continuing" | "unknown";
  entry_reference_date?: string | null;
  consecutive_appearances?: number;
  consecutive_days?: number;
  coverage?: number;
  coverage_pct?: number;
  confidence?: SectorConfidence;
  confidence_score?: number;
  eligible_for_spotlight?: boolean;
  decision_state?: SectorDecisionState;
  decision_label?: string;
  decision_tags?: string[];
  spotlight_bucket?: "mainlines" | "new_entries" | "risks" | null;
  dynamic_rank_score?: number | null;
  discovery_coverage?: number | null;
  taxonomy_confidence?: "mapped" | "emerging" | null;
  score_breakdown?: Array<{
    key: string;
    label: string;
    value: number;
    weight: number;
    contribution: number;
  }>;
}

export interface SectorMainlineStats {
  sample_count: number;
  avg_t1_excess_pct: number | null;
  t1_win_rate_pct: number | null;
  avg_t5_excess_pct: number | null;
  note: string | null;
}

export interface SectorRadarCluster {
  side: SectorCamp;
  cluster: string;
  score: number;
  today_net_yi: number;
  raw_today_net_yi?: number;
  normalized_score?: number;
  overlap_discount_ratio?: number;
  overlap_method?: string;
  coverage?: number;
  confidence?: SectorConfidence;
  leaders: string[];
  item_count: number;
  lifecycle: SectorLifecycle;
  lifecycle_label: string;
}

export interface SectorRadarSummary {
  headline: string;
  mainlines: DirectSectorFundItem[];
  new_entries: DirectSectorFundItem[];
  re_entries?: DirectSectorFundItem[];
  entry_events?: DirectSectorFundItem[];
  risks: DirectSectorFundItem[];
  clusters: SectorRadarCluster[];
  fixed_count: number;
  dynamic_count: number;
  bucket_policy?: string;
  overlap_method?: string;
}

export interface SectorFlowAccelerationMeta {
  ready: boolean;
  sessions: number;
  lag: number;
  trade_date: string;
  base_date: string;
}

export interface DirectSectorFundSnapshot {
  schema_version: number;
  status: "ready" | "partial" | "degraded" | "unavailable";
  status_label: string;
  trade_date: string;
  generated_at: string;
  source: string;
  source_label: string;
  method: string;
  detail: string;
  coverage?: number;
  coverage_pct?: number;
  critical_coverage_pct?: number;
  confidence?: SectorConfidence;
  confidence_score?: number;
  snapshot_age?: number | null;
  snapshot_age_seconds?: number | null;
  source_errors?: string[];
  fetch_elapsed_ms?: number;
  entry_lookback_sessions?: number;
  items: DirectSectorFundItem[];
  radar: SectorRadarSummary;
  flow_accel?: SectorFlowAccelerationMeta;
  mainline_stats?: SectorMainlineStats | null;
}

export interface LinkageRiskWarning {
  code: string;
  level: "info" | "warn";
  message: string;
}

export interface LinkageScoreItem {
  key: string;
  label: string;
  weight: number;
  raw: number | null;
  score: number | null;
  status: "ok" | "missing";
}

export interface LinkageTierFund {
  kind: "tier_fund";
  super_large_net_inflow: number | null;
  large_net_inflow: number | null;
  mid_net_inflow: number | null;
  small_net_inflow: number | null;
  source: string;
  as_of: string | null;
}

export interface LinkageMarketLayer {
  turnover_total: number | null;
  amount_percentile: number | null;
  indices: { sh_index_pct: number | null; chinext_pct: number | null; star50_pct: number | null };
  breadth: {
    up_count: number | null;
    down_count: number | null;
    limit_up_count: number | null;
    limit_down_count: number | null;
  };
  flat_count: number | null;
  zha_ban_count: number | null;
  highest_board: number | null;
  main_net_inflow: number | null;
  north_or_tier_fund: LinkageTierFund | null;
  market_state: string;
  fake_boom: boolean;
  summary_text: string;
}

export interface LinkageSectorRow {
  sector_code: string;
  sector_name: string;
  board_kind: string | null;
  change_pct: number | null;
  main_net_inflow: number | null;
  inflow_to_turnover: number | null;
  turnover: number | null;
  up_ratio: number | null;
  limit_up_count: number | null;
  consecutive_inflow_days: number | null;
  five_day_net_inflow: number | null;
  turnover_pct: number | null;
  fund_strength_score: number | null;
  price_confirm_score: number | null;
  total_score: number | null;
  effective_weight: number;
  confidence: number;
  sector_state: string;
  state_reason: string;
  score_breakdown: LinkageScoreItem[];
}

export interface LinkageFundRadarResponse {
  trade_date: string;
  as_of: string | null;
  data_scope: "intraday" | "close" | "replay";
  available: boolean;
  source_time: {
    market: string | null;
    sector_fund: string | null;
    stock_fund: string | null;
    board_member: string | null;
  };
  risk_warnings: LinkageRiskWarning[];
  market_layer: LinkageMarketLayer | null;
  sector_layer: LinkageSectorRow[];
}

export interface LinkageStockRow {
  symbol: string;
  ts_code: string | null;
  name: string | null;
  pct_chg: number | null;
  net_inflow: number | null;
  inflow_to_turnover: number | null;
  amount: number | null;
  turnover_pct: number | null;
  vol_multiple: number | null;
  is_limit_up: boolean | null;
  new_high_intraday: boolean | null;
  fund_rank: number | null;
  total_score: number | null;
  effective_weight: number;
  confidence: number;
  stock_state: string;
  state_reason: string;
  score_breakdown: LinkageScoreItem[];
}

export interface LinkageSectorStocksResponse {
  trade_date: string;
  as_of: string | null;
  data_scope: "intraday" | "close" | "replay";
  available: boolean;
  sector: {
    sector_code: string;
    sector_name: string | null;
    sector_state: string | null;
    total_score: number | null;
    confidence: number | null;
  };
  stocks: LinkageStockRow[];
  risk_warnings: LinkageRiskWarning[];
  source_time: { stock_fund: string | null; board_member: string | null };
  source?: string;
  fund_source?: string;
}

export type LinkagePlanCheckVerdict = "fulfilled" | "weakening" | "pending" | "missing";

export interface LinkagePlanCheckItem {
  sector: string;
  /** 联动雷达盘后六态（进攻态：加速/扩散/启动） */
  plan_state: string;
  state_reason: string;
  plan_score: number | null;
  live_pct: number | null;
  verdict: LinkagePlanCheckVerdict;
}

export interface LinkagePlanCheckSummary {
  total: number;
  fulfilled: number;
  weakening: number;
  pending: number;
  missing: number;
}

export interface LinkagePlanCheckView {
  plan_date: string;
  /** items 为空时的原因（雷达不可用/无进攻态/读取失败），前端直接展示 */
  plan_reason?: string;
  live_at: string;
  /** 实时快照所属交易日（YYYY-MM-DD），live_available=false 时为空 */
  live_trade_date?: string;
  live_available: boolean;
  /** live_available=false 时的降级原因（自比闸/源故障），前端直接展示 */
  live_reason?: string;
  items: LinkagePlanCheckItem[];
  counts: LinkagePlanCheckSummary;
}

export interface SectorDrilldownStock {
  symbol: string;
  ts_code: string;
  name: string;
  pct_chg: number | null;
  amount_yi: number | null;
  fund_net_yi: number | null;
  turnover_pct: number | null;
  vol_multiple: number | null;
}

export interface SectorDrilldownResponse {
  sector: string;
  board_code: string | null;
  found: boolean;
  source?: string;
  trade_date?: string;
  total?: number;
  fund_available?: boolean;
  fund_coverage?: number;
  fund_source?: string;
  stocks: SectorDrilldownStock[];
}

export interface IntradayStateChange {
  sector: string;
  sector_display?: string;
  side: SectorCamp;
  from_state: string;
  from_label: string;
  to_state: string;
  to_label: string;
  today_net_yi: number | null;
  five_day_net_yi: number | null;
  pct_chg: number | null;
  up_ratio: number | null;
  confirmation?: "pending" | "flapping";
  confirmation_label?: string;
}

export interface IntradaySectorCue extends TierNetFlows, ConcentrationMeta {
  sector: string;
  sector_display?: string;
  /** 主题家族：下钻落地时按家族回退到判词宇宙里的代表板 */
  family?: string;
  side: SectorCamp | null;
  state: string;
  state_label: string;
  pct_chg: number | null;
  today_net_yi: number | null;
  window_net_yi?: number | null;
  window_pct_chg?: number | null;
}

export interface IntradayStatePointChange {
  sector: string;
  sector_display?: string;
  side: SectorCamp | null;
  from_state?: string | null;
  from_label: string;
  to_state?: string | null;
  to_label: string;
  confirmation?: "confirmed" | "reverted" | "pending";
  confirmation_label?: string;
}

export interface IntradayStatePoint {
  snapshot_at: string;
  planned_at?: string;
  captured_at?: string | null;
  backfilled?: boolean;
  point_kind?: "checkpoint" | "legacy_window";
  trading_minutes?: number | null;
  compare_from?: string | null;
  missing?: boolean;
  gap_kind?: "gap" | "pending" | null;
  window_complete?: boolean;
  market_state: string;
  market_state_label: string;
  camp_flows: IntradayCampFlow[];
  /** 四档资金全视野累计净额合计（亿）：跨阵营唯一个股全局去重并集；覆盖率不足或旧时点无全局口径时为 null */
  tier_totals?: {
    super_large_net_yi: number | null;
    large_net_yi: number | null;
    mid_net_yi: number | null;
    small_net_yi: number | null;
    main_net_yi?: number | null;
    retail_net_yi?: number | null;
    force_gap_yi?: number | null;
  } | null;
  /** 该点四档数值来源：stock_level_union_v4=主源个股级并集；industry_partition_v1=申万二级行业分区替补（clist 断供时采集并持久化）；null=无值 */
  tier_source?: string | null;
  /** 2026-12-18 独立容灾轨（L1 THS 缺失时填充：L2 东财 bkzj / L3 新浪 MoneyFlow，不混入 tier_totals 与硬闸） */
  fallback_tier_totals?: {
    super_large_net_yi: number | null;
    large_net_yi: number | null;
    mid_net_yi: number | null;
    small_net_yi: number | null;
    main_net_yi?: number | null;
    retail_net_yi?: number | null;
    raw_small_net_yi?: number | null;
    total_net_yi?: number | null;
    force_gap_yi?: number | null;
  } | null;
  fallback_tier_source?: string | null;
  cue_basis?: "window" | "daily" | "auction";
  rising: IntradaySectorCue[];
  falling: IntradaySectorCue[];
  rising_total?: number;
  falling_total?: number;
  state_changes: IntradayStatePointChange[];
  state_changes_total?: number;
  previous_snapshot_at?: string | null;
}

export interface IntradayMarketAmount {
  status: "ready" | "unavailable" | string;
  trade_date: string;
  as_of_minute: string;
  is_full_day: boolean;
  cumulative_yi: number;
  previous_date: string | null;
  previous_minute: string | null;
  previous_yi: number | null;
  change_pct: number | null;
  trend: string | null;
  /** 基准日留档断档（没录到本期口径分钟）——对比停用，不是「积累中」。 */
  previous_incomplete?: boolean;
}

export interface IntradayMarketBreadth {
  source: "ths_full_market" | "pulse_archive" | string;
  up_count: number;
  down_count: number;
  flat_count: number;
  total_count: number;
  up_ratio_pct: number;
  median_pct_chg: number | null;
  captured_at?: string | null;
}

export interface IntradayStateMonitor {
  status: "ready" | "waiting" | "historical_unavailable";
  status_label: string;
  trade_date: string;
  current_snapshot: DirectSectorFundSnapshot;
  snapshot_count: number;
  recorded_point_count?: number;
  expected_point_count?: number;
  missing_count?: number;
  latest_snapshot_at: string | null;
  previous_snapshot_at: string | null;
  market_state: string;
  market_state_label: string;
  market_conclusion: string;
  rhythm_summary?: string;
  camp_flows: IntradayCampFlow[];
  overall_change: { from_label: string; to_label: string } | null;
  changes: IntradayStateChange[];
  changes_total?: number;
  timeline: IntradayStatePoint[];
  /** 节奏带 30 分钟锯序列（2026-10-14 联审定稿）：从密网格 timeline 聚合，
   *  camp_flows.window_flow_yi=覆盖的密窗口求和；CR3/贡献榜=锯点现值。
   *  2026-12-11 方案 A：节奏带已从 /intraday 下线，后端默认省略本字段，
   *  仅 include_band_timeline=true 时附带（留档回退用，页面不再消费） */
  band_timeline?: IntradayStatePoint[];
  /** 全板块窗口资金单源（2026-12-11）：定格组头资金窗与三源串联闸共用的板块级
   *  当日累计 + 相邻检查点差分；status=gap/waiting 时串联闸诚实归因「资金档断档」 */
  board_window_flows?: IntradayBoardWindowFlows | null;
  timeline_mode?: "checkpoints" | "legacy_windows";
  /** 今天是否交易日（交易日历口径，后端判定）：节假日请求今天回退上一日属正常展示 */
  today_is_trading_day?: boolean;
  /** 全市场真实涨跌家数与涨幅中位数（2026-12-08：THS 全市场实时广度优先，降级读日档归档） */
  market_breadth?: IntradayMarketBreadth | null;
  /** 盘中资金动向单源摘要（2026-12-10：5 阵营近 20m 搬家与主力峰后回吐，供顶部微条与语音播报） */
  fund_shift?: IntradayFundShift | null;
  auction_snapshot?: IntradayAuctionSnapshot;
  market_amount?: IntradayMarketAmount | null;
  source_routing: MarketDataSourceRoute[];
  is_intraday_session: boolean;
  refresh_interval_minutes: number;
  capture_poll_seconds?: number;
}

export interface IntradayFundShiftSector {
  sector: string;
  delta_pct_chg: number | null;
  delta_net_yi: number | null;
  pct_chg: number | null;
  pullback_pct: number | null;
  camp?: string;
}

export interface IntradayFundShiftCamp {
  camp: string;
  label: string;
  count: number;
  avg_delta_pct: number | null;
  sum_delta_net_yi: number | null;
  avg_pct_chg: number | null;
  max_pullback_pct: number | null;
  top_inflow_sector: string | null;
  top_outflow_sector: string | null;
}

export interface IntradayFundShift {
  status: "ready" | "unavailable";
  as_of: string | null;
  compare_window_minutes: number;
  regime: "shift_to_defense" | "market_giveback" | "shift_internal_split" | "shift_risk_on" | "balanced";
  priority: "p0" | "p1" | "none";
  headline: string;
  speech: string;
  outflow_top: IntradayFundShiftSector[];
  inflow_top: IntradayFundShiftSector[];
  market_peak_net_yi: number | null;
  market_cur_net_yi: number | null;
  market_giveback_yi: number | null;
  market_giveback_pct: number | null;
  camps: IntradayFundShiftCamp[];
}

export interface SectorLifecycleInfo {
  stage: "brewing" | "mainline" | "divergence" | "retreat";
  label: string;
  mainline_days: number;
  start_date: string | null;
  first_divergence: boolean;
}

export interface DecisionWorkbenchItem {
  sector: string;
  sector_display?: string;
  ts_code: string;
  name: string;
  etf_code?: string;
  etf_name?: string;
  camp: "technology" | "defense" | "other";
  camp_label: string;
  decision_state: string;
  decision_label: string;
  evidence: string;
  board_code: string;
  board_kind?: "industry" | "theme" | "";
  is_dynamic?: boolean;
  data_basis?: "actual_board";
  relative_strength_5d: number | null;
  current_sector_pct: number | null;
  current_breadth: number | null;
  large_order_net_yi: number | null;
  large_order_net_ratio: number | null;
  direct_today_net_yi: number | null;
  direct_five_day_net_yi: number | null;
  /** 后端预计算的 5日净额/当日成交额（%）：方向排序的单一事实源 */
  flow_rate_5d_pct?: number | null;
  direct_ten_day_net_yi?: number | null;
  direct_flow_rate_pct?: number | null;
  direct_state_label?: string;
  direct_score?: number | null;
  recent_etf_flow_yi: number | null;
  etf_flow_window: "3日" | "5日";
  amount_yi: number | null;
  flow_trend_label: string;
  lifecycle: SectorLifecycleInfo | null;
  divergence_check: { quality: "benign" | "malign" | "neutral"; label: string; reasons: string[] } | null;
  retreat_warning: { signal_count: number; reasons: string[] } | null;
  previous_state: string | null;
  previous_label: string | null;
  /** 主题家族（后端判词计数层单位）：计数/验收/信号记账以家族为单位，逐板块判词保留为执行层 */
  family?: string | null;
  family_state?: string | null;
  family_state_label?: string | null;
  family_direction?: string | null;
  family_previous_state?: string | null;
  family_member_count?: number | null;
  /** 家族名额降级：当日确认主线满2个，本族降回流观察 */
  family_quota_demoted?: boolean | null;
  /** 避险阵营票（黄金/银行/白酒/红利/金价下游等）：永不领主线称号 */
  haven_board?: boolean | null;
  intraday_window_net_yi: number | null;
  hot_money_tag?: string | null;
  intraday_alert?: string | null;
  leaders?: Array<{ ts_code: string; symbol: string; name: string; streak: number; pct_chg: number | null; concept?: string | null }>;
  /** 本板 BK 成分内核验过的涨停票（家族池过滤）；接口失败时不写字段，前端回退「家族前排」 */
  board_leaders?: Array<{ ts_code: string; symbol: string; name: string; streak: number; pct_chg: number | null; concept?: string | null }>;
}

export interface DecisionVerdictStat {
  stage: string;
  stage_label: string;
  bucket: string;
  sample_count: number;
  avg_t1_excess_pct: number | null;
  t1_win_rate_pct: number | null;
  win_rate_note: string | null;
  avg_t5_excess_pct: number | null;
}

/** 家族成员板块的逐板验收明细（折叠在家族行下钻里） */
export interface DecisionVerdictAuditMember {
  sector: string;
  board_code?: string;
  state: string;
  state_label: string;
  direction: "bullish" | "bearish";
  previous_pct: number | null;
  today_pct: number | null;
  pct_source?: "history" | "live" | "board_quote";
  hit: boolean | null;
  outcome: "hit" | "miss" | "flat" | "pending";
  today_state: string | null;
  today_state_label: string | null;
}

/** 验收单位=主题家族：N 个同主题板块=1 个仓位决策；代表板（胜方成交额最大）结算输赢 */
export interface DecisionVerdictAuditRow {
  family: string;
  representative: string;
  board_code?: string;
  member_count: number;
  members: DecisionVerdictAuditMember[];
  state: string;
  state_label: string;
  direction: "bullish" | "bearish";
  previous_pct: number | null;
  today_pct: number | null;
  pct_source?: "history" | "live" | "board_quote";
  hit: boolean | null;
  /** hit=命中 miss=落空 flat=±0.5%内记平(不计分母) pending=今日无数据待出 */
  outcome: "hit" | "miss" | "flat" | "pending";
  today_state: string | null;
  today_state_label: string | null;
}

export interface DecisionVerdictDirectionRate {
  scored: number;
  hits: number;
  hit_rate_pct: number | null;
}

/** 按判词状态分列的命中率（对照同方向基准，让哪类判词有含金量由数据持续作证） */
export interface DecisionVerdictStateRate extends DecisionVerdictDirectionRate {
  state: string;
  state_label: string;
  direction: "bullish" | "bearish";
}

// ---------------- 转折窗口首板观察池（10-17-turning-point-pool） ----------------

export interface TurningPointPoolRow {
  ts_code: string;
  name: string;
  industry: string;
  first_limit_time: string | null;
  open_pct: number | null;
  outcome: "pending" | "promoted" | "failed";
  next_streak: number | null;
}

export interface TurningPointHistoryDay {
  trade_date: string;
  turn_type: string;
  turn_type_label: string;
  pool_size: number;
  promoted: number;
  failed: number;
  pending: number;
}

export interface TurningPointPoolResponse {
  trade_date: string;
  rule_version: number;
  is_turning: boolean;
  turn_type: string;
  turn_type_label: string;
  factors: Record<string, unknown>;
  /** collecting=攒样本期（不出统计结论）；statistical=统计期 */
  phase: "collecting" | "statistical";
  turning_day_count: number;
  min_stat_days: number;
  settled_this_call?: number;
  pool_promotion_pct: number | null;
  baseline_promotion_pct: number | null;
  rows: TurningPointPoolRow[];
  history: TurningPointHistoryDay[];
  status?: string;
  reason?: string;
}

// ---------------- 开盘预警带（10-17 下杀蒸馏 #2/#3/#4） ----------------

export interface OpeningLeaderSeat {
  symbol: string;
  ts_code: string;
  name: string;
  yesterday_streak: number;
  open_pct: number | null;
  now_pct: number | null;
  low_open: boolean;
  deep_low_open: boolean;
  intra_weak: boolean;
  quote_missing: boolean;
}

export interface OpeningSelloffHit {
  symbol: string;
  ts_code: string;
  name: string;
  yesterday_streak: number;
  first_limit_down_time: string;
}

export interface ReversalWarningCase {
  trade_date: string;
  prev_limit_up: number;
  next_open_reception: number;
  open_ratio: number;
  next_index_pct: number;
  outcome: string;
}

export interface IndexStructureRow {
  code: string;
  name: string;
  open: number;
  high: number;
  high_time: string;
  last: number;
  drawdown_pct: number | null;
  vs_open_pct: number | null;
  below_open: boolean;
}

export interface ReversalWarning {
  status: string;
  rule_version: number;
  trade_date: string;
  is_today_live: boolean;
  stage: "none" | "watch" | "warn" | "confirm" | "unavailable" | string;
  stage_label: string;
  as_of?: string;
  reason?: string;
  prev_day?: {
    trade_date: string;
    limit_up: number | null;
    up_ratio: number | null;
    close_width: number | null;
    is_strong: boolean;
  };
  open_reception?: {
    first_bucket: string | null;
    count: number | null;
    ratio: number | null;
  };
  index_structure?: IndexStructureRow[];
  limit_ecology?: {
    peak_up: number | null;
    current_up: number | null;
    current_broken: number | null;
    broken_rate: number | null;
    broken_rate_at_high: number | null;
    broken_rate_delta_pp: number | null;
    new_broken_30m: number | null;
  };
  main_net_yi?: number | null;
  reasons?: string[];
  gaps?: string[];
  actions?: string[];
  case_summary?: {
    status: string;
    n: number;
    negative_n: number;
    deep_drop_n: number;
    median_next_index_pct: number | null;
  };
  cases?: ReversalWarningCase[];
}

export interface FundMomentumPoint {
  bucket: string;
  net_yi: number;
}

export interface FundMomentumCase {
  trade_date: string;
  peak_bucket: string;
  trigger_bucket: string;
  peak_yi: number;
  trigger_yi: number;
  close_bucket?: string | null;
  close_yi: number | null;
  outcome: string;
  match_quality?: "same_shape" | "near_shape" | "reference_only" | string;
  match_note?: string | null;
  match_score?: number;
}

export interface FundMomentumWarning {
  status: string;
  rule_version: number;
  trade_date: string;
  is_today_live: boolean;
  as_of?: string;
  stage: "none" | "watch" | "decay" | "outflow" | "unavailable" | string;
  stage_label: string;
  reason?: string;
  peak_net_yi?: number | null;
  peak_bucket?: string | null;
  current_net_yi?: number | null;
  current_bucket?: string | null;
  trigger_bucket?: string | null;
  trigger_yi?: number | null;
  giveback_pct?: number | null;
  consecutive_down?: number | null;
  weak_index_count?: number | null;
  index_structure?: IndexStructureRow[];
  series_tail?: FundMomentumPoint[];
  reasons?: string[];
  gaps?: string[];
  actions?: string[];
  case_summary?: {
    status: string;
    n: number;
    continued_n: number;
    recovered_n: number;
  };
  cases?: FundMomentumCase[];
}

export interface FundFeedbackPoint {
  bucket: string;
  net_yi: number;
}

export interface FundFeedbackBreadth {
  as_of: string;
  up: number;
  broken: number;
  /** 百分比口径（24.1 表示 24.1%），不是 0-1 比率 */
  broken_rate: number;
  up_10m_ago: number | null;
  up_30m_ago: number | null;
  /** 百分比口径（21.1 表示 21.1%） */
  broken_rate_30m_ago: number | null;
  peak_up?: number | null;
  /** 百分比口径（24.1 表示 24.1%） */
  broken_rate_at_peak?: number | null;
}

export interface FundFeedbackSectorRow {
  sector: string;
  net_yi: number | null;
  pct_chg: number | null;
  up_ratio: number | null;
}

export interface FundFeedbackSector {
  as_of: string;
  strong_count: number;
  top: FundFeedbackSectorRow | null;
}

export interface FundFeedbackCase {
  trade_date: string;
  trigger_bucket: string;
  trigger_yi: number;
  peak_bucket?: string | null;
  peak_yi: number | null;
  close_bucket?: string | null;
  close_yi: number | null;
  outcome: string;
  match_quality?: "same_shape" | "near_shape" | "reference_only" | string;
  match_note?: string | null;
  match_score?: number;
}

export interface FundFeedbackWarning {
  status: string;
  rule_version: number;
  trade_date: string;
  is_today_live: boolean;
  as_of?: string;
  stage:
    | "none"
    | "inflow_watch"
    | "inflow_confirm"
    | "overheat"
    | "unavailable"
    | string;
  stage_label: string;
  reason?: string;
  trigger_bucket?: string | null;
  trigger_yi?: number | null;
  current_bucket?: string | null;
  current_net_yi?: number | null;
  rise_steps?: number | null;
  peak_bucket?: string | null;
  peak_net_yi?: number | null;
  giveback_pct?: number | null;
  breadth?: FundFeedbackBreadth | null;
  sector?: FundFeedbackSector | null;
  index_structure?: IndexStructureRow[];
  series_tail?: FundFeedbackPoint[];
  reasons?: string[];
  gaps?: string[];
  actions?: string[];
  case_summary?: {
    status: string;
    n: number;
    continued_n: number;
    fade_n: number;
    range_n: number;
    scope: string;
  };
  cases?: FundFeedbackCase[];
}

export interface IntradayReversalGate {
  key: "sse50_anchor" | "tier_curve" | "ecology_clean" | "sector_resonance" | "window_stable" | string;
  label: string;
  title: string;
  passed: boolean;
  missing?: boolean;
  detail: string;
}

export interface IntradayReversalUnlock {
  status: string;
  rule_version: number;
  trade_date: string;
  is_today_live: boolean;
  as_of?: string;
  as_of_hhmm?: string;
  prev_phase?: string;
  prev_streak?: number;
  in_retreat_context: boolean;
  stage: "not_applicable" | "watching" | "approaching" | "unlocked" | "revoked" | "unavailable";
  stage_label: string;
  unlocked: boolean;
  trial_cap_pct: number;
  strong_fund_confirmed?: boolean;
  passed_count: number;
  total_gates: number;
  headline: string;
  first_unlock_at?: string | null;
  revoked_at?: string | null;
  revoke_reason?: string | null;
  gates: IntradayReversalGate[];
  metrics?: {
    sse50_pct_chg?: number | null;
    sse50_rebound_pct?: number | null;
    sse50_above_avg?: boolean | null;
    broad_red_count?: number;
    broad_total_count?: number;
    main_net_yi?: number | null;
    super_large_net_yi?: number | null;
    large_net_yi?: number | null;
    retail_net_yi?: number | null;
    force_gap_yi?: number | null;
    peak_net_yi?: number | null;
    peak_bucket?: string | null;
    giveback_pct?: number | null;
    rise_steps?: number;
    max_rise_steps?: number;
    broken_rate_pct?: number | null;
    limit_up_count?: number | null;
    limit_down_count?: number | null;
    strong_sector_count?: number | null;
    up_ratio_pct?: number | null;
  };
  curve_markers?: {
    cross_zero_bucket?: string | null;
    pullback_ok_bucket?: string | null;
    unlock_bucket?: string | null;
    revoked_bucket?: string | null;
  };
  empirical_note?: {
    status: string;
    sample_days: number;
    strong_sample_days?: number;
    target_days: number;
    label: string;
  };
}

export interface PrevLimitPremium {
  status: string;
  reason?: string;
  source?: string;
  prev_count?: number;
  sampled?: number;
  avg_pct?: number | null;
  median_pct?: number | null;
  red_ratio_pct?: number | null;
  lianban_count?: number | null;
  lianban_avg_pct?: number | null;
  big_loss_count?: number | null;
  tone?: "strong" | "warm" | "weak" | "cold";
  label?: string;
}

export interface OpeningSignalsResponse {
  trade_date: string;
  rule_version: number;
  is_today_live: boolean;
  leaders: { status: string; reason?: string; seats: OpeningLeaderSeat[] };
  selloff_wave: {
    status: string; reason?: string;
    wave_count: number; wave_lianban: number;
    total_prev_limit_up: number;
    severe: boolean; mild: boolean;
    hits: OpeningSelloffHit[]; time_gate: string;
  };
  strong_trend_open: {
    status: string; reason?: string;
    pool_size?: number; sampled?: number; red_count?: number;
    red_ratio: number | null; attack_env?: boolean; defend_env?: boolean;
  };
  prev_limit_premium?: PrevLimitPremium;
  verdict: "defend" | "attack" | "neutral";
  verdict_label: string;
  reversal_warning?: ReversalWarning;
  fund_momentum?: FundMomentumWarning;
  fund_feedback?: FundFeedbackWarning;
  sector_fund_lifecycle?: SectorFundLifecycle;
  intraday_reversal_unlock?: IntradayReversalUnlock;
  status?: string;
}

/** 板块资金生命周期（D0 潜伏 → D1 发动 → D2 延续检验 + 冲高回落四象限），观察信号。 */
export type SectorLifecycleDiagnosis = "retreat" | "diverge" | "rotate" | "washout" | "unknown";

export interface SectorLifecycleStock {
  symbol: string;
  ts_code: string;
  name: string;
  streak?: number | null;
  first_limit_time?: string | null;
  float_mv_yi?: number | null;
}

export interface SectorLifecycleBoard {
  board_code: string;
  board_name: string;
  aliases: string[];
  limit_up_count: number;
  d0_tag: "有潜伏" | "无潜伏" | "未知";
  leader: SectorLifecycleStock;
  followers: SectorLifecycleStock[];
  d2: {
    state: "unknown" | "pullback" | "continue" | "weak";
    state_label: string;
    high_pct: number | null;
    cur_pct: number | null;
    net_yi: number | null;
    bucket: string | null;
    reason: string;
  };
  diagnosis: SectorLifecycleDiagnosis | null;
  diagnosis_label: string;
  action: string;
  invalidation: string;
  tags: string[];
  leader_net_yi: number | null;
  follower_residual_yi: number | null;
  reason: string;
}

export interface SectorFundLifecycle {
  status: string;
  rule_version: number;
  trade_date: string;
  is_today_live: boolean;
  d1_date?: string | null;
  d0_date?: string | null;
  phase_d1?: string | null;
  tier?: "hot" | "cold" | null;
  tier_label?: string;
  threshold?: number | null;
  as_of_bucket?: string | null;
  boards: SectorLifecycleBoard[];
  gaps?: string[];
  reason?: string;
  disclaimer?: string;
}

export interface DecisionVerdictAudit {
  /** 结算日（今日）与判词日（昨日）都显式给出，非交易日回看时口径不歧义 */
  trade_date?: string | null;
  previous_date: string | null;
  rows: DecisionVerdictAuditRow[];
  hit_count: number;
  total: number;
  hit_rate_pct: number | null;
  bull?: DecisionVerdictDirectionRate;
  bear?: DecisionVerdictDirectionRate;
  by_state?: DecisionVerdictStateRate[];
  neutral_count?: number;
  /** 当日视野基准：今日落库(盘中为实时)板块涨/跌占比，命中率须对照基准 */
  baseline_count?: number;
  baseline_up_pct?: number | null;
  baseline_down_pct?: number | null;
  pending_close: boolean;
}

export interface DecisionWorkbenchResponse {
  trade_date: string;
  previous_trade_date: string | null;
  items: DecisionWorkbenchItem[];
  verdict_stats: DecisionVerdictStat[];
  verdict_audit?: DecisionVerdictAudit | null;
  stats_note: string;
}

export interface SectorBalanceTimelineItem {
  sector: string;
  sector_display?: string;
  board_code: string;
  board_kind: "industry" | "theme" | "concept" | "";
  side: SectorCamp;
  taxonomy_level: string;
  parent_sector: string | null;
  is_dynamic: boolean;
  is_broad_concept: boolean;
  is_overlap_clone?: boolean;
  pct_chg: number | null;
  today_net_yi: number | null;
  flow_rate_pct: number | null;
  amount_yi: number | null;
  up_ratio: number | null;
  peak_pct: number | null;
  peak_time: string | null;
  pullback_pct: number | null;
  peak_net_yi: number | null;
  flow_giveback_yi: number | null;
  /** 盘中特别版边际字段（仅 mode=intraday_delta 的 latest_frame 注入；缺对比数据为 null，绝不抹零） */
  prev_pct_chg?: number | null;
  prev_today_net_yi?: number | null;
  prev_flow_rate_pct?: number | null;
  delta_pct_chg?: number | null;
  delta_net_yi?: number | null;
  delta_flow_rate_pct?: number | null;
}

export interface SectorBalanceFrame {
  time: string;
  missing: boolean;
  future?: boolean;
  quote_degraded?: boolean;
  /** 帧实采时刻：payload.captured_at / generated_at 优先，其次表 created_at；缺档为 null */
  captured_at?: string | null;
  /** 补采标记：只做事后诚实标注，不参与任何归类/放行判断 */
  backfilled?: boolean;
  market_main_net_yi: number | null;
  broken_count: number | null;
  items: SectorBalanceTimelineItem[];
}

export interface SectorBalanceInflection {
  time: string;
  kind: "main_cross_zero" | "tech_peak" | "broken_surge" | string;
  label: string;
  detail: string;
  /** 盘中暂定峰（未收盘，可能被后续帧重绘）；仅 tech_peak 携带 */
  provisional?: boolean;
  /** 来源帧是否补采 */
  backfilled?: boolean;
}

export interface SectorBalanceSummaryItem {
  sector: string;
  sector_display?: string;
  board_code: string;
  board_kind: "industry" | "theme" | "concept" | "";
  side: SectorCamp;
  is_dynamic: boolean;
  is_broad_concept: boolean;
  is_overlap_clone?: boolean;
  peak_pct: number | null;
  peak_time: string | null;
  pullback_pct: number | null;
  peak_net_yi: number | null;
  flow_giveback_yi: number | null;
  close_pct_chg: number | null;
  close_net_yi: number | null;
  close_amount_yi: number | null;
}

export interface SectorBalanceTimelineResponse {
  trade_date: string;
  as_of: string | null;
  status: "ready" | "partial" | "unavailable";
  degraded: boolean;
  available_frames: number;
  elapsed_frames?: number;
  quote_degraded_frames?: number;
  total_frames: number;
  missing_times: string[];
  broad_concept_count: number;
  inflections: SectorBalanceInflection[];
  frames: SectorBalanceFrame[];
  summary: Record<string, SectorBalanceSummaryItem>;
}

/** 20m 全市场同步普吐（实证法庭预注册 H-2026-12-10-a，只读 Shadow 观测，不入任何闸链） */
export interface IntradayBalanceSyncFadeMetric {
  triggered: boolean;
  /** 纯行业公共板块均涨跌边际（%）；未达计算条件诚实 null */
  avg_delta_pct: number | null;
  /** 全市场主力净额边际（亿） */
  delta_market_net_yi: number | null;
  /** 参与均值的公共纯行业板块数（样本数，按交易日聚类计样本时不以此充数） */
  sample_sectors: number | null;
}

/** 权重-成长撕裂度（实证法庭预注册 H-2026-12-10-b，只读 Shadow 观测） */
export interface IntradayBalanceWeightTearMetric {
  weight_avg_pct: number | null;
  weight_net_yi: number | null;
  growth_avg_pct: number | null;
  /** tear = 权重均涨 − 成长均涨（正=权重压盘/成长活跃） */
  tear_pct: number | null;
}

export interface IntradayBalanceShadowMetrics {
  market_sync_fade_20m: IntradayBalanceSyncFadeMetric;
  weight_growth_tear: IntradayBalanceWeightTearMetric;
}

/** 盘中特别版因果事件（只保留主力穿零 / 炸板飙升；tech_peak 盘中重绘率 58.3% 已彻底剔除） */
export interface IntradayBalanceEvent {
  time: string;
  kind: "main_cross_zero" | "broken_surge" | string;
  label: string;
  detail: string;
  backfilled: boolean;
}

/** 盘中特别版轻量载荷（mode=intraday_delta）：最新有效帧 + 近 10/20/30 分钟边际增量，单次 JSON < 60KB */
export interface IntradayBalanceDeltaResponse {
  mode: "intraday_delta";
  trade_date: string;
  as_of: string | null;
  /** 最新帧实采时刻 */
  captured_at: string | null;
  backfilled: boolean;
  status: "ready" | "partial" | "unavailable";
  degraded: boolean;
  available_frames: number;
  elapsed_frames: number;
  quote_degraded_frames: number;
  total_frames: number;
  missing_times: string[];
  broad_concept_count: number;
  /** 对比帧时点；无可对比的有效帧时为 null */
  compare_time: string | null;
  /** 对比窗（按交易槽位精确计 10/20/30 分钟，跨午休不放大） */
  compare_window_minutes: number;
  latest_frame: SectorBalanceFrame | null;
  events: IntradayBalanceEvent[];
  shadow_metrics: IntradayBalanceShadowMetrics;
}

export interface MarketDataSourceRoute {
  key: "eastmoney" | "tushare" | "thsdk" | "mx_data";
  name: string;
  role: "primary_confirmation" | "primary_history" | "enhancement" | "standby";
  role_label: string;
  status: "ready" | "partial" | "unavailable" | "standby";
  status_label: string;
  active: boolean;
  modules: string[];
}

export interface CoreIndustryRotationDay {
  trade_date: string;
  flow_yi: number | null;
  flow_ratio: number | null;
  coverage: number | null;
  amount_yi?: number | null;
  sector_pct: number | null;
  up_ratio: number | null;
}

export interface CoreIndustryDrilldownDay {
  trade_date: string;
  flow_yi: number | null;
  flow_ratio: number | null;
  sector_pct: number | null;
}

export interface CoreIndustryDrilldownRow {
  industry: string;
  stock_count: number;
  days: CoreIndustryDrilldownDay[];
  flow_3d_yi: number | null;
  flow_7d_yi: number | null;
  latest_flow_yi: number | null;
}

export interface CoreIndustryDrilldown {
  industries: CoreIndustryDrilldownRow[];
  rest_count: number;
  rest_flow_3d_yi: number | null;
  rest_flow_7d_yi: number | null;
  /** 折叠行的完整成员（按7日净额排在top之后），展开覆盖全局；旧缓存载荷无此字段 */
  rest_industries?: CoreIndustryDrilldownRow[];
}

export interface CoreIndustryRotationGroup {
  key: "technology" | "finance" | "cyclical" | "consumption" | "healthcare" | "newenergy" | "military" | "auto" | "electricity";
  label: string;
  stock_count: number;
  flow_3d_yi: number | null;
  flow_7d_yi: number | null;
  inflow_days: number;
  outflow_days: number;
  valid_days: number;
  trend: "reflow" | "weakening" | "inflow" | "outflow" | "mixed" | "insufficient";
  trend_label: string;
  days: CoreIndustryRotationDay[];
  rank_today?: number | null;
  rank_3d?: number | null;
  rank_change?: number | null;
  ratio_3d?: number | null;
  drilldown?: CoreIndustryDrilldown;
}

export interface CoreIndustryRotation {
  trade_dates: string[];
  groups: CoreIndustryRotationGroup[];
  method: string;
}

export interface TechnologyFlowOverview {
  trade_date: string;
  range_start: string;
  range_days: number;
  history_start: string;
  history_days: number;
  market_state: "defense_rotation" | "technology_rotation" | "joint_risk_on" | "joint_risk_off" | "mixed";
  market_state_label: string;
  market_conclusion: string;
  rotation_state: "defense_rotation" | "technology_rotation" | "joint_risk_on" | "joint_risk_off" | "mixed";
  rotation_state_label: string;
  rotation_conclusion: string;
  active_count: number;
  weakening_count: number;
  risk_count: number;
  absorption_count: number;
  source: string;
  method: string;
  anomaly_filter: string;
  group_method: string;
  filtered_anomaly_count: number;
  technology_basket: RotationBasket;
  defense_basket: RotationBasket;
  technology_groups: RotationEvidenceGroup[];
  defense_groups: RotationEvidenceGroup[];
  core_industry_rotation: CoreIndustryRotation;
  rotation_days: RotationFlowDay[];
  style_engine: StyleRotationEngine;
  camp_distribution: CampDistributionSummary;
  items: TechnologyFlowItem[];
  defense_items: TechnologyFlowItem[];
  direct_sector_funds: DirectSectorFundSnapshot;
  source_routing: MarketDataSourceRoute[];
}

export interface MarketOverview {
  trade_date: string;
  generated_at?: string;
  is_stale?: boolean;
  up: number;
  flat: number;
  down: number;
  stock_count: number;
  up_ratio: number;
  flat_ratio: number;
  down_ratio: number;
  median_pct_chg: number | null;
  gain_2_count: number;
  loss_2_count: number;
  gain_5_count: number;
  loss_5_count: number;
  breadth_state: "extremely_weak" | "weak" | "mixed" | "positive" | "strong";
  breadth_state_label: string;
  breadth_verdict: string;
  limit_up: number;
  limit_down: number;
  amount_yi: number;
  previous_trade_date: string | null;
  previous_amount_yi: number | null;
  amount_change_yi: number | null;
  amount_change_pct: number | null;
  amount_trend: string;
  amount_percentile: number | null;
  amount_20d_avg_yi: number | null;
  amount_reference_days: number;
  sh_index_risk: {
    status: "ready" | "unavailable";
    trade_date: string;
    close: number | null;
    pct_chg: number | null;
    ma5: number | null;
    ma10: number | null;
    ma20: number | null;
    below_ma5: boolean;
    below_ma10: boolean;
    below_ma20: boolean;
    risk_level: "normal" | "caution" | "risk" | "defense" | "unavailable";
    risk_label: string;
    action: string;
    max_new_position_pct: number | null;
  };
  market_fund_behavior: {
    /** partial=主力源全失败、仅 ETF 份额实时可用（2026-11-04 降级链） */
    status: "ready" | "partial" | "unavailable";
    trade_date: string;
    range_days: number;
    main_net_yi: number | null;
    main_net_ratio: number | null;
    main_5d_yi: number | null;
    main_inflow_days: number;
    main_outflow_days: number;
    super_large_net_yi: number | null;
    large_net_yi: number | null;
    etf_net_yi: number | null;
    etf_5d_yi: number | null;
    etf_inflow_days: number;
    etf_outflow_days: number;
    etf_all_net_yi: number | null;
    etf_all_5d_yi: number | null;
    etf_broad_net_yi: number | null;
    etf_broad_5d_yi: number | null;
    etf_core_broad_net_yi: number | null;
    etf_core_broad_5d_yi: number | null;
    etf_growth_broad_net_yi: number | null;
    etf_growth_broad_5d_yi: number | null;
    /** 核心宽基细分（2026-11-04）：权重=上证50/沪深300/A500/A50…；中小盘=中证500/1000/2000 */
    etf_weight_broad_net_yi?: number | null;
    etf_weight_broad_5d_yi?: number | null;
    etf_midsmall_broad_net_yi?: number | null;
    etf_midsmall_broad_5d_yi?: number | null;
    etf_non_broad_net_yi: number | null;
    etf_non_broad_5d_yi: number | null;
    state: "joint_inflow" | "joint_outflow" | "etf_absorbing" | "main_recovery_etf_outflow" | "mixed" | "unavailable";
    state_label: string;
    state_5d: "joint_inflow" | "joint_outflow" | "etf_absorbing" | "main_recovery_etf_outflow" | "mixed" | "unavailable";
    state_5d_label: string;
    etf_scope_label: string;
    source_main: string;
    source_etf: string;
    /** 降级标记：etf_only=主力缺失仅 ETF 实时；snapshot=实时源全失败回退本地快照 */
    degraded?: boolean;
    degraded_source?: "etf_only" | "snapshot" | null;
    degraded_reason?: string;
    items: Array<{
      trade_date: string;
      main_net_yi: number | null;
      main_net_ratio: number | null;
      super_large_net_yi: number | null;
      large_net_yi: number | null;
      etf_net_yi: number | null;
      etf_all_net_yi: number | null;
      etf_broad_net_yi: number | null;
      etf_core_broad_net_yi: number | null;
      etf_growth_broad_net_yi: number | null;
      etf_weight_broad_net_yi?: number | null;
      etf_midsmall_broad_net_yi?: number | null;
      etf_non_broad_net_yi: number | null;
      sh_pct_chg: number | null;
      sz_pct_chg: number | null;
    }>;
  };
  margin_leverage_risk: {
    status: "ready" | "partial" | "unavailable";
    trade_date: string;
    latest_complete_trade_date: string;
    coverage_label: string;
    missing_exchanges: string[];
    balance_yi: number | null;
    financing_balance_yi: number | null;
    securities_balance_yi: number | null;
    balance_change_yi: number | null;
    financing_balance_change_yi: number | null;
    financing_balance_change_pct: number | null;
    financing_net_buy_yi: number | null;
    range_days: number;
    cumulative_financing_change_yi: number | null;
    cumulative_financing_change_pct: number | null;
    increase_days: number;
    decrease_days: number;
    consecutive_decrease_days: number;
    financing_buy_intensity_pct: number | null;
    intensity_20d_avg_pct: number | null;
    intensity_vs_20d_pct: number | null;
    deleveraging_percentile_20d: number | null;
    index_change_pct: number | null;
    relation: "strengthening" | "weakening" | "leveraging_against_trend" | "deleveraging_on_rebound" | "mixed" | "unavailable";
    relation_label: string;
    risk_level: "normal" | "watch" | "defense" | "unavailable";
    risk_label: string;
    action: string;
    source: string;
    items: Array<{
      trade_date: string;
      financing_balance_yi: number;
      balance_yi: number;
      financing_balance_change_yi: number;
      financing_net_buy_yi: number;
      financing_buy_intensity_pct: number | null;
    }>;
  };
  short_term_relay: {
    status: "ready" | "unavailable";
    trade_date: string;
    state: "strengthening" | "repairing" | "clustered" | "weak" | "retreat" | "unavailable";
    state_label: string;
    highest_board: number | null;
    multi_board_count: number | null;
    promotion_rate: number | null;
    promoted_count: number | null;
    previous_limit_up_count: number | null;
    next_day_premium_pct: number | null;
    premium_sample_count: number;
    /** 昨连板股（lbc≥2）今平均涨幅：高位接力诚意细分（观浪生口径第二数） */
    lianban_premium_pct?: number | null;
    lianban_sample_count?: number;
    ladder: Array<{ board: number; count: number }>;
    promotion_matrix?: Array<{ from_board: number; base_count: number; promoted_count: number; rate: number }>;
    limit_down_state: "extreme_spread" | "spreading" | "unresolved" | "converging" | "converging_negative" | "unavailable";
    limit_down_state_label: string;
    highest_limit_down_streak: number | null;
    multi_limit_down_count: number | null;
    limit_down_continuation_rate: number | null;
    continued_limit_down_count: number | null;
    previous_limit_down_count: number | null;
    current_limit_down_count: number | null;
    limit_down_next_day_feedback_pct: number | null;
    limit_down_sample_count: number;
    limit_down_ladder: Array<{ board: number; count: number }>;
    risk_sectors: Array<{ name: string; count: number }>;
  };
  limit_data_source: string;
  breadth_data_source: string;
  breadth_source_label: string;
  breadth_method: string;
  limit_source_label: string;
  limit_up_history: Array<{ trade_date: string; count: number }>;
  limit_down_history: Array<{ trade_date: string; count: number }>;
  tomorrow_plan: {
    permission: "forbidden" | "observe" | "trial" | "normal";
    label: string;
    primary_action: string;
    max_position_pct: number;
    reasons: string[];
    permission_reasons?: string[];
    veto_notes?: string[];
  };
  market_structure_label: string;
  market_structure_detail: string;
  suggested_emotion: string;
  market_phase_detail: string;
  market_phase_candidate: boolean;
  market_phase_confirmed: boolean;
  market_phase_streak: number;
  market_phase_transition: string;
  volume_environment: string;
  volume_price_state?: VolumePriceState | null;
  operation_score: number;
  score_components: {
    breadth: number;
    distribution: number;
    limit_activity: number;
    relay: number;
    volume: number;
    risk_cap: number;
  };
  score_basis: string;
  score_version: string;
  etf_flows?: EtfFlow[];
  sector_flow_validation: SectorFlowValidation[];
  strong_industries_source?: string;
  strong_industries: IndustryMove[];
  weak_industries: IndustryMove[];
  radar_digest?: MarketRadarDigest | null;
  confirmed_mainlines?: ConfirmedMainline[];
  style_indexes?: StyleIndexComparison[];
  amount_history?: AmountHistoryPoint[];
}

export interface VolumePriceState {
  status: "ok" | "unavailable";
  trade_date: string | null;
  grid: string | null;
  ratio: number | null;
  near_threshold: boolean | null;
  alt_grids: string[];
  history: {
    "5d": VolumePriceStateStat;
    "10d": VolumePriceStateStat;
  } | null;
  verdict_note: string;
}

export interface VolumePriceStateStat {
  samples: number | null;
  excess_pct: number | null;
  t_stat: number | null;
  bonferroni_significant: boolean | null;
}

export interface StyleIndexComparison {
  ts_code: string;
  name: string;
  pct_chg: number;
  pct_chg_5d: number;
  relative_5d: number | null;
  /** MA20 regime（2026-08-29 开盘仪表盘）：历史数据不足时缺省。 */
  close?: number;
  ma20?: number;
  above_ma20?: boolean;
  pct_vs_ma20?: number;
}

export interface AmountHistoryPoint {
  trade_date: string;
  amount_yi: number;
}

/* 指数分时条（03 作战一屏阶段 2）：三指数最近一个交易时段的 1 分钟分时。 */
export type IndexTrendSession = "live" | "closed";

export interface IndexTrendPoint {
  /** 分钟戳 "HH:MM" */
  t: string;
  price: number;
  /** 分时均线（2026-12-08 新增） */
  avg?: number | null;
}

export interface IndexTrend {
  code: string;
  name: string;
  points: IndexTrendPoint[];
  last: number;
  avg?: number | null;
  prev_close: number;
  /** (last/prev_close-1)*100：红涨绿跌着色锚点 */
  pct_chg: number;
  session: IndexTrendSession;
}

export interface IndexStyleSpread {
  small_code: string;
  large_code: string;
  small_pct: number;
  large_pct: number;
  spread_pct: number;
  regime: "small_lead" | "large_lead" | "balanced";
  label: string;
}

export interface IndexTrendsResponse {
  source: string;
  source_note: string;
  /** live=当日线仍在走；closed=最近交易日全天线（终态） */
  session: IndexTrendSession;
  trade_date: string;
  indexes: IndexTrend[];
  /** 大小盘风格剪刀差：中证1000 − 上证50（2026-12-08） */
  style_spread?: IndexStyleSpread | null;
  /** 源失败/跨日失配时非空（degraded parity：与完整负载同构，indexes 空、不补零） */
  degraded: { reason: string; reasons: string[]; note: string; detail?: string } | null;
  generated_at: string;
}

export type NextAction = "observe" | "buy" | "add" | "hold" | "reduce" | "sell";
export type ExitReason = "" | "price_stop" | "time_stop" | "logic_invalid" | "take_profit" | "manual";

export interface DailyMemo {
  id?: number | null;
  review_date: string;
  content: string;
  source_date?: string | null;
  is_carried?: boolean;
  created_at?: string;
  updated_at?: string;
}

export interface ReviewPoolItem {
  id: number;
  review_date: string;
  symbol: string;
  name: string;
  priority: "holding" | "focus" | "normal";
  status: "pending" | "in_progress" | "done";
  sort_order: number;
  risk_score: number;
  logic_status: "valid" | "weakened" | "invalid" | "";
  latest_position_status: "watch" | "holding" | "exited" | "";
  active_stop_price: number;
  /** 持仓行的当日收盘价（后端注入，破位检测兜底，未跑智能复盘也有值） */
  latest_close?: number | null;
  stop_order_confirmed: boolean;
  suggested_action: "sell" | "reduce" | "set_stop" | "hold" | "observe";
  suggested_action_label: string;
  suggested_action_reason: string;
  auto_review_status: "" | "analyzing" | "ready" | "error";
  auto_data_date: string;
  auto_asset_type: "" | "stock" | "etf";
  auto_action: "" | "sell" | "reduce" | "hold" | "observe";
  auto_action_label: string;
  auto_summary: string;
  auto_current_price: number | null;
  auto_stop_price: number | null;
  auto_stop_basis: string;
  auto_stop_triggered: boolean;
  auto_risk_per_share: number | null;
  auto_remaining_risk_yuan: number | null;
  auto_risk_budget_yuan: number | null;
  auto_max_shares: number | null;
  auto_excess_shares: number | null;
  auto_target_1r: number | null;
  auto_target_2r: number | null;
  auto_resistance_price: number | null;
  auto_target_basis: string;
  auto_trailing_plan: string;
  auto_sector: string;
  auto_sector_group: "" | "confirmed" | "watch" | "avoid";
  auto_sector_label: string;
  auto_market_permission: string;
  auto_market_label: string;
  auto_trigger_condition: string;
  auto_execution_plan: string;
  auto_ma10: number | null;
  auto_ma20: number | null;
  auto_atr14: number | null;
  auto_generated_at: string;
  auto_error: string;
}

export interface RiskSettings {
  id: number;
  account_equity_yuan: number;
  available_cash_yuan: number;
  daily_pnl_yuan: number;
  weekly_drawdown_pct: number;
  daily_loss_limit_pct: number;
  weekly_drawdown_limit_pct: number;
  max_portfolio_stop_loss_pct: number;
  status_date: string;
}

export type ThemeSourceLevel = "S" | "A" | "B" | "C";
export type ThemeValidationStatus = "unconfirmed" | "price_confirmed" | "funds_confirmed" | "overheated" | "invalid";

export interface ThemeSectorSuggestion {
  suggestions: string[];
  sectors: string[];
}

export interface ThemeEvent {
  id: number;
  review_date: string;
  title: string;
  content: string;
  source_level: ThemeSourceLevel;
  source_name: string;
  source_url: string;
  sector: string;
  suggested_sectors: string[];
  validation_status: ThemeValidationStatus;
  validation_summary: string;
  risk_status: "normal" | "restricted" | "blocked";
  market_permission: string;
  flow_signal: string;
  flow_signal_label: string;
  sector_pct_chg: number | null;
  sector_5d_pct_chg: number | null;
  sector_up_ratio: number | null;
  sector_amount_change_pct: number | null;
  etf_net_inflow_5d_yi: number | null;
  created_at: string;
  updated_at: string;
}

export interface Review {
  id?: number;
  symbol: string;
  name?: string;
  review_date: string;
  trend_summary?: string;
  reason?: string;
  technical_analysis?: string;
  market_position?: string;
  risks?: string;
  next_day_plan?: string;
  tags?: string;
  position_status?: "watch" | "holding" | "exited";
  setup_type?: string;
  thesis?: string;
  evidence?: string;
  trigger_price?: number | null;
  stop_price?: number | null;
  target_price?: number | null;
  planned_position?: number | null;
  invalidation?: string;
  strong_scenario?: string;
  neutral_scenario?: string;
  weak_scenario?: string;
  confidence?: number | null;
  execution_score?: number | null;
  result_r?: number | null;
  mistake_tags?: string;
  emotion_cycle?: string;
  volume_environment?: string;
  operation_score?: number | null;
  sector_name?: string;
  sector_stage?: string;
  counter_evidence?: string;
  counter_status?: "none" | "watch" | "triggered";
  counter_action?: string;
  strong_index_min?: number | null;
  strong_amount_min?: number | null;
  strong_extra_condition?: string;
  neutral_index_range?: number | null;
  neutral_extra_condition?: string;
  weak_index_max?: number | null;
  weak_limit_down_min?: number | null;
  weak_extra_condition?: string;
  quick_summary?: string;
  next_action?: NextAction;
  trigger_condition?: string;
  execution_plan?: string;
  holding_cost?: number | null;
  current_position?: number | null;
  position_unit_amount?: number | null;
  holding_shares?: number | null;
  entry_date?: string;
  initial_stop_price?: number | null;
  max_holding_days?: number | null;
  risk_budget_pct?: number | null;
  logic_status?: "valid" | "weakened" | "invalid";
  smart_summary?: string;
  smart_risk_score?: number | null;
  exit_date?: string;
  exit_price?: number | null;
  exit_reason?: ExitReason;
  discipline_violations?: string;
  discipline_override_reason?: string;
  tomorrow_permission?: string;
  tomorrow_action?: string;
  tomorrow_max_position?: number | null;
  tomorrow_plan_reasons?: string;
  plan_triggered?: "" | "yes" | "no" | "not_applicable";
  execution_status?: "" | "executed" | "partial" | "missed" | "not_applicable";
  deviation_reason?: string;
  plan_checked_at?: string;
}

export interface ReviewVersion {
  id: number;
  review_id: number;
  symbol: string;
  review_date: string;
  version_no: number;
  reason: string;
  changed_fields: string[];
  snapshot: Review;
  created_at: string;
}


// ---------------- 选股跟踪 ----------------

export interface Screener {
  id: number;
  name: string;
  description: string;
  hold_days: number;        // 入选后观察的交易日数
  target_pct: number;       // 达标阈值%，仅用于"达标率"
  benchmark: string;        // 相对强弱基准指数 ts_code，如 000300.SH
  color: string;
  sort_order: number;
  archived: boolean;
  tier?: string;            // 准入分级（2026-09-16 拍板C）：A现役/B观察/C退役
  tier_label?: string;
  pick_count: number;
  created_at: string;
  updated_at: string;
}

export interface ScreenerPick {
  id: number;
  screener_id: number;
  pick_date: string;
  symbol: string;
  name: string;
  entry_close: number | null;
  entry_trade_date: string;
  note: string;
  sector: string;
  // 策略标签而非风险枚举：各选股器写入自己的标签（缩量企稳/带量企稳/贴支撑/
  // 1板低位/2板低位/板块内最强…，#14 的「过热观察」也是中文）。曾经声明成
  // ""|"eligible"|"overheated"，与现数据永不匹配，映射/导出从未生效过
  risk_level: string;
  // ③ 行情档标注（2026-09-16）：信号日沪深300 四档（大跌/弱势/震荡/普涨）；
  // badge 为批次头展示文案（含该器该档战绩与样本足否明示）。
  // 影子票判定走 note 前缀「影子·」（后端分轨同源），不另设字段
  regime_tag?: string | null;
  regime_badge?: string;
  day_returns: (number | null)[];       // T+1..T+N 逐日累计涨幅%；null=停牌/缺价占位（位置保留）
  max_return_pct: number | null;
  end_return_pct: number | null;
  next_day_return_pct: number | null;
  day_excess: (number | null)[];        // T+1..T+N 逐日超额%；null 同上
  max_excess_pct: number | null;
  end_excess_pct: number | null;
  next_day_excess_pct: number | null;
  settled: boolean;
  // T+1 纯一字（开=高=低 竞价封死买不进）：按「一字开盘弃」铁律作废，
  // 空收益+settled+不计战绩；前端据此显示「一字未买」而非「待次日」
  unbuyable?: boolean;
  // live=实时扫描样本 / rebuilt=补扫·周末重放历史日的重建样本（2026-09-08 块1b）
  sample_kind?: string;
  // 入选条件跟踪（块2，仅 #13/#18/#22）：入选时预注册条件 + 盘后判定状态
  thesis?: { status: string; detail?: string } | null;
  // 证据层（2026-10-02）：同票当日他器命中（器间交互可见）+ 红线旗
  cross_hits?: { screener_id: number; name: string; tier: string; shadow: boolean }[];
  cross_hit_count?: number;
  redline?: boolean;
  available_days: number;
  evaluated_at: string;
  created_at: string;
}

export interface ScreenerDayPoint {
  day: number;              // 1 = 次日(T+1)
  avg_ret: number;          // 当日平均累计涨幅%
  win_rate: number;         // 当日上涨只数占比%
  sample: number;
  median: number;           // 中位数涨幅%
  p25: number;              // 下四分位涨幅%
  p75: number;              // 上四分位涨幅%
}

// ---------------- 盘面路由器（10-17：行情匹配战法产品化） ----------------

export interface RegimeRouteEntry {
  id: number;
  name: string;
  n: number;
  avg_excess: number | null;
}

export interface RegimeRouteResponse {
  status: string;
  reason?: string;
  trade_date?: string;
  posture?: string;
  posture_label?: string;
  phase?: string;
  recommend: RegimeRouteEntry[];
  rest: RegimeRouteEntry[];
  neutral: RegimeRouteEntry[];
  collecting: RegimeRouteEntry[];
  /** 退出口径标注："end"=T+2 终局（与证据卡 "t1" 双口径分裂待拍板，先显式标注） */
  exit_basis?: string;
  rule?: { excess_recommend_min: number; excess_rest_max: number; min_bucket_n: number; mode: string };
}

export interface ScreenerStats {
  screener_id: number;
  name: string;
  hold_days: number;
  target_pct: number;
  benchmark: string;
  benchmark_name: string;
  window: "7" | "30" | "all";
  total_picks: number;
  settled_picks: number;
  legacy_excluded?: number;
  shadow_excluded?: number;          // 「影子·」冻结段样本数，主口径剔除（2026-09-16 拍板A）
  avg_day2_margin?: number | null;   // 第2日边际=终局超额−次日超额（负=T+2吐回，①退出纪律数据面）
  avg_max_drawdown?: number | null;  // 期间平均最大回撤（峰-谷，2026-09-08 块1c）
  by_regime?: { regime: string; n: number; win_rate: number | null; avg_end: number | null }[];
  curve: ScreenerDayPoint[];
  curve_excess: ScreenerDayPoint[];
  avg_max_return: number | null;
  avg_end_return: number | null;
  avg_next_day_return: number | null;
  win_end: number | null;
  win_max: number | null;
  win_next: number | null;
  hit_end: number | null;
  hit_max: number | null;
  hit_next: number | null;
  avg_max_excess: number | null;
  avg_end_excess: number | null;
  avg_next_excess: number | null;
  /** 日均口径（2026-09-27）：先每日均值再对日平均——按票口径会让大票量日
   *  权重数倍于安静日；两口径背离大=均值被个别日主导，解读需谨慎 */
  avg_end_excess_by_day?: number | null;
  days_in_day_avg?: number | null;
  win_end_excess: number | null;
  win_max_excess: number | null;
  win_next_excess: number | null;
  hit_end_excess: number | null;
  hit_max_excess: number | null;
  hit_next_excess: number | null;
  median_end_return: number | null;
  median_end_excess: number | null;
  best_exit_day: number | null;
}

/** 快讯文中直接命名的 A股公司（只做直接命名匹配，不猜产业链代理） */
export interface NewsStockHit {
  ts_code: string;
  name: string;
  /** 2026-12-20 P1：腾讯三族稳源实时涨跌幅（%）与真实行情基准日（非交易日显式披露） */
  pct_chg?: number | null;
  price?: number | null;
  quote_date?: string;
  /** 2026-12-20 P1：本地 market_limit_snapshots 最新尾桶连板身位 */
  limit_streak?: number | null;
  streak_label?: string;
  streak_date?: string;
}

/** 2026-12-20 P0：挂载在个股快讯卡片下的巨潮 T0 法定公告 */
export interface NewsT0Filing {
  id: number;
  title: string;
  detail?: string;
  url: string;
  pub_date: string;
  symbol: string;
  name: string;
  importance_level?: number;
  direction?: string;
  risk_tags?: string[];
}

/** 东财编辑标注的板块关联（BK 码与判词宇宙同源），点击进 02 主线决策 */
export interface NewsBoardHit {
  board_code: string;
  sector: string;
  /** 主题家族：概念板不在判词表格固定板里时按家族回退选代表板 */
  family?: string;
}

export interface NewsItem {
  id?: number;
  /** 2026-12-20 P0：单调递增入库/聚簇刷新序列号（配合 since_seq 增量游标） */
  seq?: number;
  /** 2026-12-20 P0：聚簇内所有原始行 ID（供前端增量合并原地替换旧单源卡） */
  member_ids?: number[];
  source: string;
  title: string;
  detail: string;
  /** 合集拆条子项的「选自「父标题」·分类」注记——仅供展示，不进任何匹配文本 */
  provenance?: string;
  url: string;
  pub_date: string;
  timestamp: number;
  matched_entities: string[];
  /** 2026-12-09 P1-5：同义词归一后的主实体名（后端出口派生，供线索分章合并） */
  canonical_entities?: string[];
  matched_signals: string[];
  category: string;
  /** 2026-12-20 P0：原生重要级（0=普通, 1=编辑红标/重要, 2=特级突发）与信源层级 */
  importance_level?: number;
  source_tier?: "T0" | "T1" | string;
  direction?: string;
  risk_tags?: string[];
  /** 2026-12-09 P1-7：跨源事件聚簇后的全部印证来源（≥2 源时展示多源印证徽章） */
  corroborating_sources?: string[];
  /** 2026-12-20 P1：首发源与跨源传播时滞（秒） */
  first_mover_source?: string;
  first_mover_ts?: number;
  corroboration_lag_sec?: number | null;
  stock_hits?: NewsStockHit[];
  board_hits?: NewsBoardHit[];
  /** 2026-12-20 P0：同个股 ±36h 内挂载的巨潮法定公告（T0 实锤） */
  t0_filings?: NewsT0Filing[];
}

export interface NewsResponse {
  items: NewsItem[];
  sources: string[];
  total: number;
  pool_total?: number;
  range_total?: number;
  latest_seq?: number;
  incremental?: boolean;
  poll_interval_sec?: number;
  market_quote_date?: string;
  streak_date?: string;
  filter_version: string;
  errors: string[];
  updated_at: string;
}

/** 个股近 N 日相关快讯（历史池反查，L3） */
export interface StockNewsResponse {
  symbol: string;
  name: string;
  days: number;
  total: number;
  items: NewsItem[];
}

/** 个股龙虎榜档案：上榜日明细（/api/stocks/{symbol}/dragon-tiger） */
export interface DragonTigerDay {
  trade_date: string;
  name: string;
  close: number | null;
  pct_chg: number | null;
  turnover_rate: number | null;
  amount_yi: number | null;
  l_buy_yi: number | null;
  l_sell_yi: number | null;
  net_amount_yi: number | null;
  net_rate: number | null;
  reason: string;
  t1_pct: number | null;
  t3_pct: number | null;
}

/** 个股龙虎榜档案：参与席位画像（席位归因为公开市场常用口径） */
export interface DragonTigerSeat {
  seat: string;
  appearances: number;
  first_date: string;
  last_date: string;
  total_buy_yi: number;
  total_sell_yi: number;
  total_net_yi: number;
  periods: string[];
  latest_behavior: string | null;
  profile: {
    key: string;
    name: string;
    tier: string;
    confidence: string;
    note: string;
  } | null;
}

export interface StockDragonTiger {
  symbol: string;
  ts_code: string;
  name: string;
  available: boolean;
  summary: {
    list_count: number;
    latest_date: string | null;
    net_total_yi: number;
    avg_t1_pct: number | null;
    t1_sample: number;
  };
  list_days: DragonTigerDay[];
  seats: DragonTigerSeat[];
  notes: string[];
}

// 盘后调度链状态（/api/screeners/scan-status）：为什么今天还没更新
// state: starting(进程刚启动) | before_window(未到盘后窗口) | waiting_bar(等今日行情发布)
//        | probe_fallback(指数晚到，已按个股日线降级先行) | scanning | done
export interface ScreenerChainStatus {
  updated_at: string;
  today: string;
  state: string;
  probe_date: string;
  reason: string;
  last_runs: Record<string, string>;
}

export interface ScreenerScanStatus {
  today: string;
  signal_chain: ScreenerChainStatus;
  decision_chain: ScreenerChainStatus;
  screeners: {
    id: number;
    name: string;
    archived: boolean;
    latest_pick_date: string;
    /** 后端按稳定策略名关联 scan key 后判定：今日已完成扫描（零出票也算完成） */
    scanned_today?: boolean;
  }[];
}

export interface ScreenerAttribution {
  id: number;
  name: string;
  hold_days: number;
  target_pct: number;
  benchmark_name: string;
  tier?: string;            // 准入分级（证据层 2026-10-02 附带）
  total_picks: number;
  settled_picks: number;
  avg_end_excess: number | null;
  win_end_excess: number | null;
  avg_max_excess: number | null;
  win_max_excess: number | null;
  avg_end_return: number | null;
  win_end: number | null;
  hit_end: number | null;
  hit_end_excess: number | null;
}

export interface AttributionGroup {
  key: string;
  count: number;
  avg_end_excess: number | null;
  win_rate_excess: number | null;
  avg_end_return: number | null;
  win_rate: number | null;
}

export interface ScreenerAttributionDetail {
  sector: AttributionGroup[];
  risk: AttributionGroup[];
}

// ---------------- 形态猎人（shape-hunter）：全市场形态实验室 ----------------
// 纯读 stock_daily_archive（205 交易日 × 全市场 high/low/close + adj_factor，
// 无量/无开/无市值）——口径近似边界由目录 description 同源透出，不伪造精度。

/** 形态参数 schema（目录驱动前端数值控件；后端对越界值钳制、非数字 422） */
export interface ShapePatternParamSpec {
  key: string;
  label: string;
  type: "int" | "float";
  default: number;
  min: number;
  max: number;
}

export interface ShapePattern {
  id: string;
  name: string;
  /** 口径与近似边界说明（诚实边界是卖点：无量/无开如何近似、样本语义） */
  description: string;
  params: ShapePatternParamSpec[];
}

/** GET /api/stocks/shape-hunter/patterns */
export interface ShapePatternsCatalog {
  patterns: ShapePattern[];
  t_options: number[];
  t_default: number;
  t_min: number;
  t_max: number;
  min_samples: number;
  source: string;
  source_note: string;
  universe_note: string;
}

export interface ShapeScanStats {
  sample_count: number;
  /** T+N 已满且可评价的样本数（尾部确认日 pending 不进胜率分母） */
  evaluable: number;
  pending: number;
  win_rate_pct: number | null;
  mean_pct: number | null;
  median_pct: number | null;
}

export interface ShapeHistogramBucket {
  label: string;
  count: number;
}

export interface ShapeScanSample {
  code: string;
  /** 日档无股票名称：恒为空串，前端显示占位，不伪造 */
  name: string;
  confirm_date: string;
  confirm_chg_pct: number | null;
  t0_close: number;
  /** 确认日贴近日档尾部时 T+N 未满：null（样本保留，不计分母） */
  ret_tn: number | null;
}

export interface ShapeScanCoverage {
  symbols_total: number;
  symbols_excluded: number;
  symbols_skipped_invalid: number;
  symbols_scanned: number;
  bars_window: number;
  window_start: string;
  sample_count: number;
  min_samples: number;
  source: string;
  source_note: string;
  universe_note: string;
}

export interface ShapeScanDegraded {
  /** archive_empty（日档为空）| insufficient_samples（样本 < min_samples） */
  reason: string;
  reasons: string[];
  sample_count: number;
  min_samples: number;
}

/** GET /api/stocks/shape-hunter/scan（正常与 degraded 字段同构：stats 可能为 null） */
export interface ShapeScanResponse {
  pattern: { id: string; name: string; description: string };
  params: Record<string, number>;
  t: number;
  /** 日档最新交易日（空串 = 日档为空） */
  trade_date: string;
  stats: ShapeScanStats | null;
  histogram: ShapeHistogramBucket[];
  samples: ShapeScanSample[];
  coverage: ShapeScanCoverage;
  compute_ms: number;
  elapsed_ms: number;
  cached: boolean;
  degraded: ShapeScanDegraded | null;
  generated_at: string;
}

// ---------------- 低位修复雷达 · 信号账本 ----------------

export interface RadarSignal {
  id: number;
  ts_code: string;
  signal_type: "etf_repair" | "sector_mainline";
  instrument_type: "etf" | "sector";
  board_code: string;
  name: string;
  sector: string;
  sector_display?: string;
  role: string;
  signal_date: string;
  stage: string;                       // first_repair / repair_confirmed
  score: number | null;
  confidence: number | null;
  coverage: number | null;
  evidence: string[];
  invalidation: string;
  snapshot_at: string;
  trigger_close: number | null;
  sector_relative_pct: number | null;
  flow_3d_yi: number | null;
  large_order_net_yi: number | null;
  sector_up_ratio: number | null;
  day_returns: (number | null)[];
  max_return_pct: number | null;
  end_return_pct: number | null;
  next_day_return_pct: number | null;
  day_excess: (number | null)[];
  max_excess_pct: number | null;
  end_excess_pct: number | null;
  next_day_excess_pct: number | null;
  max_drawdown_pct: number | null;
  price_settled: boolean;
  settled: boolean;
  evaluated_at: string;
  created_at: string;
}

export interface RadarGroupStat {
  key: string;
  label: string;
  total: number;
  settled: number;
  win_end_excess: number | null;
  avg_end_excess: number | null;
}

export interface RadarHorizonMetric {
  day: 1 | 3 | 5;
  sample: number;
  avg_return: number | null;
  avg_excess: number | null;
  win_rate: number | null;
}

export interface RadarLedgerStats {
  window: "7" | "30" | "all";
  total_signals: number;
  price_settled_signals: number;
  settled_signals: number;
  hold_days: number;
  benchmark_name: string;
  curve: ScreenerDayPoint[];
  curve_excess: ScreenerDayPoint[];
  horizon_metrics: RadarHorizonMetric[];
  history_ready: boolean;
  history_message: string;
  avg_max_return: number | null;
  avg_end_return: number | null;
  avg_next_day_return: number | null;
  win_end: number | null;
  win_max: number | null;
  win_next: number | null;
  avg_max_excess: number | null;
  avg_end_excess: number | null;
  avg_next_excess: number | null;
  win_end_excess: number | null;
  win_max_excess: number | null;
  win_next_excess: number | null;
  avg_max_drawdown: number | null;
  worst_max_drawdown: number | null;
  by_camp: RadarGroupStat[];
  by_stage: RadarGroupStat[];
  by_signal_type: RadarGroupStat[];
}

export interface MarketPulseDay {
  trade_date: string;
  up: number;
  flat: number;
  down: number;
  amount_yi: number | null;
  amount_percentile: number | null;
  limit_up: number | null;
  limit_down: number | null;
  highest_board: number | null;
  multi_board_count: number | null;
  previous_limit_up_count: number | null;
  promoted_count: number | null;
  promotion_rate: number | null;
  next_day_premium_pct: number | null;
  premium_sample_count: number;
  lianban_premium_pct?: number | null;
  lianban_sample_count?: number;
  operation_score: number | null;
  phase: string;
  phase_source: "recorded" | "estimated" | "";
  plan_permission: "forbidden" | "observe" | "trial" | "normal" | "";
  plan_label: string;
  plan_max_position_pct: number | null;
  plan_source: "overview" | "backfill" | "";
  data_source: string;
}

export interface DecisionHistoryResponse {
  trade_date: string;
  recorded_dates: string[];
  sectors: Record<string, Array<{ trade_date: string; decision_state: string }>>;
}

export interface MarketPulseResponse {
  trade_date: string;
  requested_days: number;
  days: MarketPulseDay[];
  failed_dates: string[];
  generated_at: string;
}

/** 开盘决策仪表盘（/api/stocks/market/opening-dashboard）：本地库聚合，无网络依赖。 */
export interface OpeningDashboard {
  trade_date: string;
  generated_at?: string;
  sentiment: OpeningSentiment | null;
  rotation: OpeningRotation | null;
  high_risk: OpeningHighRiskStock[];
  reason?: string;
}

export interface OpeningSentiment {
  pool: number;
  top_streak: number;
  lianban: number;
  broken: number | null;
  broken_rate: number | null;
  streak_delta: number | null;
  days: OpeningSentimentDay[];
  source_note: string;
}

export interface OpeningSentimentDay {
  date: string;
  pool: number;
  top_streak: number;
  lianban: number;
  broken: number | null;
  broken_rate: number | null;
}

export interface OpeningRotation {
  dates: string[];
  rows: OpeningRotationRow[];
}

export interface OpeningRotationRow {
  industry: string;
  counts: (number | null)[];
  tag: string;
}

export interface OpeningHighRiskStock {
  ts_code: string;
  name: string;
  industry: string;
  streak: number;
  turnover_rate: number | null;
  circ_mv_yi: number | null;
  open_count: number | null;
  first_limit_time: string | null;
  reasons: string[];
}

/** 市场GPS（/api/stocks/market/gps）：情绪相位罗盘 + 相似日推演（纯读本地表）。 */
export type MarketGpsPhase = "ice" | "repair" | "ferment" | "climax" | "divergence" | "retreat";

export interface MarketGpsPhaseCell {
  date: string;
  phase: MarketGpsPhase | null;
  phase_label: string | null;
  status: "confirmed" | "candidate" | "unknown";
  /** 防抖挂起中的候选相位（status=candidate 时给出，生效口径仍按 phase 执行） */
  candidate?: MarketGpsPhase;
  candidate_label?: string;
  candidate_streak?: number;
}

export interface MarketGpsToday extends MarketGpsPhaseCell {
  debounce_days: number;
  limit_down?: number | null;
  main_net_ratio?: number | null;
}

export interface MarketGpsAnalog {
  date: string;
  rank: number;
  similarity: number;
  distance: number;
  common_dims: number;
  confidence: "confirmed" | "partial";
  phase: MarketGpsPhase | null;
  phase_label: string | null;
  limit_down?: number | null;
  main_net_ratio?: number | null;
  t1_limit_change: number | null;
  t3_limit_change: number | null;
  t1_limit_down?: number | null;
  t1_index_chg: number | null;
  t1_index_missing: boolean;
  verdict: "hit" | "miss" | "neutral" | "pending" | null;
}

export interface MarketGpsVerdictStats {
  hit: number;
  miss: number;
  neutral: number;
  pending: number;
  evaluable: number;
}

export interface MarketGpsCoverageDim {
  key: string;
  label: string;
  source: string;
  query_available: boolean;
  window_coverage_pct: number;
  drop_reason: string | null;
}

export interface MarketGpsCoverage {
  sample_days: number;
  candidates_evaluated?: number;
  dims_used: number;
  dims_total: number;
  dims?: MarketGpsCoverageDim[];
  d_ref?: number | null;
  source: string[];
  source_note?: string;
}

export interface MarketGpsDegraded {
  reason: string;
  reasons?: string[];
  sample_days: number;
  query_dims_available?: number;
  min_sample_days?: number;
  min_query_dims?: number;
}

export interface MarketGpsResponse {
  date: string;
  requested_date: string | null;
  phase_band: MarketGpsPhaseCell[];
  today: MarketGpsToday | null;
  analogs: MarketGpsAnalog[];
  verdict_stats: MarketGpsVerdictStats;
  coverage: MarketGpsCoverage;
  degraded: MarketGpsDegraded | null;
  generated_at: string;
}

/** 天眼流（/api/stocks/market/skyeye）：全市场异动事件时间线。
 *  六类事件全部由本地表 diff/过滤得出（零上游采集），字段以
 *  backend/skyeye_feed.py 实际返回为准；缺档 kind 在 kinds_coverage
 *  显性标注（reason），不伪造事件。 */
export type SkyeyeKind = "auction" | "limit" | "broken" | "reseal" | "sector" | "push";

/** 竞价抢筹聚合事件的明细项（高开×竞价额降序 top N，ST/北交所不上榜）。 */
export interface SkyeyeAuctionItem {
  code: string;
  name: string;
  industry: string;
  amount_yi: number;
  pct_chg: number;
}

/** 板块新起/接力事件的当桶新进票（{name 可能为空串——封单 JSON 缺名称时）。 */
export interface SkyeyeSectorStock {
  code: string;
  name: string;
}

/** 各 kind 共用的可下钻载荷（按 kind 取用，未列出的 kind 字段恒缺省）。 */
export interface SkyeyeEventDetail {
  /* limit / reseal：连板数（首板=1，缺档 null）与封单额（亿） */
  streak?: number | null;
  seal_yi?: number | null;
  /* limit：首桶（09:25）在榜=竞价一字板口径 */
  first_bucket?: boolean;
  /* broken：在板分钟数 / 离池前封单额 / 首次封板时刻 */
  sealed_minutes?: number | null;
  last_seal_yi?: number | null;
  limit_time?: string | null;
  /* reseal：回封用时（分钟）与本轮炸板时刻 */
  reseal_minutes?: number | null;
  broken_time?: string | null;
  /* auction：聚合明细与上榜口径 */
  items?: SkyeyeAuctionItem[];
  candidate_count?: number;
  min_amount_yi?: number;
  top_n?: number;
  /* sector：emerge=新起 / relay=接力成立，及当桶板块计数 */
  board?: string;
  action?: "emerge" | "relay";
  prev_count?: number;
  new_count?: number;
  total_count?: number;
  new_stocks?: SkyeyeSectorStock[];
  /* push：台账板块码与末次在榜（T+1 分类不在台账落库，不伪造） */
  board_code?: string;
  last_seen?: string;
}

export interface SkyeyeEvent {
  /** 完整时刻 "YYYY-MM-DD HH:MM"（排序键，响应已按其倒序） */
  ts: string;
  time: string;
  kind: SkyeyeKind;
  kind_label: string;
  /** 仅 limit 有区分意义：up=涨停 / down=跌停；broken/reseal 恒 up */
  direction: "up" | "down" | null;
  /** 主体代码：limit/broken/reseal/auction 明细为 ts_code；push 为 6 位台账码 */
  code: string;
  name: string;
  sector: string | null;
  summary: string;
  detail: SkyeyeEventDetail;
}

/** per-kind 档案可用性（缺档显性，不渲染空流冒充）。 */
export interface SkyeyeKindCoverage {
  kind: SkyeyeKind;
  label: string;
  available: boolean;
  /** 桶数：limit 族=当日 distinct 桶数；auction=1（09:25 一次）；push=台账行数 */
  buckets: number;
  reason: "missing" | "out_of_retention" | null;
  reason_label: string | null;
  note: string | null;
  source: string;
}

export interface SkyeyeDegraded {
  reason: string;
  reasons: string[];
  note: string;
}

export interface SkyeyeFeedResponse {
  date: string;
  requested_date: string | null;
  /** 请求的 kind 过滤（响应 events 已按其过滤；counts 恒为全 kind 计数） */
  kinds: SkyeyeKind[];
  events: SkyeyeEvent[];
  counts: Record<SkyeyeKind, number>;
  kinds_coverage: Record<SkyeyeKind, SkyeyeKindCoverage>;
  coverage: {
    source: string[];
    source_note: string;
    retention: {
      limit_snapshots_keep_trade_dates: number;
      sector_snapshots_keep_trade_dates: number;
    };
  };
  /** 全 kind 不可用时非空（与完整 payload 同构——degraded parity） */
  degraded: SkyeyeDegraded | null;
  generated_at: string;
}

export interface MarketVerdictUnlockCondition {
  label: string;
  current: string;
  target: string;
  achieved: boolean | null;
}

export interface MarketPostureStat {
  posture_class: "defend" | "trial" | "attack";
  posture_class_label: string;
  sample_count: number;
  avg_next_premium_pct: number | null;
  median_next_premium_pct: number | null;
  avg_next_excess_pct: number | null;
  premium_positive_rate_pct: number | null;
  avg_next_up_ratio_pct: number | null;
  next_eqw_return_pct?: number | null;
  next_eqw_samples?: number;
  next_up_ratio_delta_pct?: number | null;
  eqw_positive_rate_pct?: number | null;
  next_eqw_missing_days?: number;
}

export interface MarketPhaseSequenceItem {
  trade_date: string;
  phase: string;
  phase_label: string;
  posture_class: string;
}

export interface MarketPostureSeparation {
  eqw_coverage_days: number;
  eqw_signal_days: number;
  attack_vs_defend: {
    mean_diff_pct: number | null;
    welch_t: number | null;
    attack_samples: number;
    defend_samples: number;
  };
  trial_vs_defend: {
    mean_diff_pct: number | null;
    welch_t: number | null;
    trial_samples: number;
    defend_samples: number;
  };
}

export interface MarketPhaseTransitionStat {
  phase: string;
  phase_label: string;
  run_count: number;
  avg_days: number;
  next_distribution: Array<{
    phase: string;
    phase_label: string;
    count: number;
    pct: number | null;
  }>;
}

export interface MarketVerdictResponse {
  trade_date: string;
  phase: "ice" | "repair" | "ferment" | "climax" | "divergence" | "retreat";
  phase_label: string;
  candidate: string;
  candidate_label: string;
  streak: number;
  pending_note: string | null;
  posture: string;
  posture_class: "defend" | "trial" | "attack";
  posture_class_label: string;
  effective_permission?: string | null;
  effective_max_position_pct?: number | null;
  permission_reasons?: string[];
  display_title?: string;
  display_action?: string;
  emotion_subtitle?: string;
  permission_gates?: MarketVerdictUnlockCondition[];
  phase_sequence?: MarketPhaseSequenceItem[];
  phase_flips_10d?: number;
  summary: string;
  action: string;
  avoid: string;
  unlock_conditions: MarketVerdictUnlockCondition[];
  title: string;
  scope: string;
  combined_note: string | null;
  up_ratio: number;
  down_ratio: number;
  regime: {
    phase: string;
    detail: string;
    confirmed: boolean;
    streak: number;
    transition: string;
  };
  evidence: {
    up_ratio: number;
    down_ratio: number;
    limit_up: number;
    limit_down: number;
    premium: number | null;
    premium_samples: number;
    promotion_rate: number | null;
    highest_board: number;
    zha_ban_rate: number | null;
    limit_down_feedback: number | null;
    mainline_count: number | null;
    estimated: boolean;
    amount_trend?: string | null;
    amount_percentile?: number | null;
    amount_change_pct?: number | null;
  };
  posture_stats: MarketPostureStat[];
  posture_separation?: MarketPostureSeparation;
  transition_stats: MarketPhaseTransitionStat[];
  stats_note: string;
  is_preview: boolean;
  previous_verdict?: PreviousVerdictReview | null;
  generated_at: string;
}

export interface PreviousVerdictReview {
  trade_date: string;
  phase: string;
  phase_label: string;
  posture_class: "defend" | "trial" | "attack" | "";
  posture_class_label: string;
  verified_premium_pct: number | null;
  verified_samples: number;
}

export interface HoldingSectorAlert {
  symbol: string;
  name?: string;
  sector: string;
  signal_label: string;
  validation_group: "confirmed" | "watch" | "avoid";
  etf_net_inflow_yi: number;
  flow_trend_label: string;
}

export interface MacroEventSummary {
  count: number;
  latest: string[];
  updated_at: string;
}

export interface BattlePlanItem {
  sector: string;
  sector_display?: string;
  board_code: string;
  board_kind: string;
  is_dynamic: boolean;
  search_code: string | null;
  decision_state: string;
  decision_label: string;
  family?: string;
  direct_score?: number | null;
  /** 避险阵营票：走强=risk-off证据，永不给进攻档，单独进避险观察 */
  haven?: boolean;
  /** 家族名额降级：当日确认主线满2个，本族降回流观察 */
  quota_demoted?: boolean;
  sector_tier: number;
  exec_tier: number;
  exec_tier_label: string;
  capped: boolean;
  cap_note: string | null;
  contrarian: boolean;
  sector_pct: number | null;
  lifecycle_label: string | null;
  retreat_warning: boolean;
}

export interface BattlePlanPick {
  ts_code: string;
  stock_name: string;
  industry: string;
  seat_count: number;
  total_net_yi: number | null;
  pct_chg: number | null;
  sector: string;
  sector_display?: string;
  contrarian: boolean;
}

export interface BattlePlanResponse {
  trade_date: string;
  market: {
    posture: string;
    posture_class: "defend" | "trial" | "attack";
    posture_class_label: string;
    phase_label: string;
    title: string;
    regime_phase: string | null;
    unlock_achieved: number;
    unlock_total: number;
    pending_note: string | null;
    combined_note: string | null;
    is_preview: boolean;
  };
  market_tier: number;
  market_tier_label: string;
  items: BattlePlanItem[];
  targets: BattlePlanItem[];
  haven_watch?: BattlePlanItem[];
  mainline_count?: number;
  contrarian: BattlePlanItem[];
  capped_count: number;
  picks: BattlePlanPick[];
  avoid: string;
  contrarian_stats: {
    sample_count: number;
    avg_t1_excess_pct: number | null;
    t1_win_rate_pct: number | null;
    note: string | null;
  } | null;
  note: string;
}

// ---------------- 打新底仓清单（观察清单非指令，不走 T+2 结算） ----------------

export interface DxcRow {
  symbol: string;
  name: string;
  industry: string;
  tier: "core" | "broad";
  market: "sh" | "sz";
  // P1-6（2026-12-09）：后端 _row_out 对非有限数一律吐 None，契约同步为可空，
  // 前端渲染 null 必须显示「—」而不是 0。
  pe: number | null;
  pb: number | null;
  dv: number | null;        // 股息率 TTM %
  mv_yi: number | null;     // 总市值（亿）
  pe_pct: number | null;
  pb_pct: number | null;
  dv_pct: number | null;
  spread: number | null;
  cheap_zone: "buy" | "hold" | "rich" | "insufficient" | null;
  cyclical: boolean;
  // 分红持续性三态（后端 dividend_persistence）：优先级 shrinking > special > growing；
  // 缺档（完整年 < 2）时三者为 null/缺席，角标一律不展示（空白优于误导）。
  div_warning?: string | null;   // "shrinking" | "special"
  div_note?: string | null;      // "growing"
  div_streak_5y?: number | null;
}

export interface DxcChangeItem {
  trade_date: string;
  view: string;      // pool
  symbol: string;
  name: string;
  direction: "in" | "out";
  detail: string;
}

export interface DxcBaseResponse {
  date: string | null;
  pool: DxcRow[];
  bond_y10: number | null;
  bond_date: string | null;
  bond_stale?: boolean;
  next_rescreen: string | null;
  changes: DxcChangeItem[];
}

// ---------------------------------------------------------------- 盘中自选监控
// 后端 watchlist_monitor.py 的快照口径；数值单位保持后端原样（元/手/pp），
// 展示层再格式化。字段含义见后端模块头注释（2026-09-16 逐字段探针实测）。

export interface WatchlistStockMeta {
  code: string;
  name: string;
  industry: string;
  added_at: string;
}

export interface WatchSignal {
  key: string;
  label: string;
  level: "up" | "down" | "warn" | "flat";   // flat=未拉升判词（2026-11-10），灰显
  detail: string;
  source?: "builtin" | "rule";
  severity?: WatchRuleSeverity;
  firedKind?: WatchRuleFiredKind;
}

/** 分时T0信号点（v3.1 实验，2026-12-09）：高抛（sell）/ 回补（cover, kind=cover|deep_cover）
 *  的时间与成交价；profit_pct 仅回补点有（高抛价→回补价的价差%）。 */
export interface WatchT0SignalPoint {
  time: string;
  price: number;
  weak?: boolean;
  kind?: "cover" | "deep_cover";
  profit_pct?: number;
}

/** 分时T0状态（v3.1 实验）：早盘三格局（强/震/弱）+ 高抛轨（rail_pct 相对 VWAP
 *  的轨位%）+ 逼空护筹闸（红盘占比 >62% 时免早卖，squeeze_blocked 期间不出高抛）。 */
export interface WatchT0State {
  version: string;
  /** 后端 t0_v31_engine 实际取值 strong/range/weak（"neutral" 为规格命名，两者都收） */
  regime: "strong" | "neutral" | "range" | "weak";
  regime_label: string;
  rail_pct: number;
  rail_price: number;
  dev_pct: number;
  vwap: number;
  on_rail: boolean;
  squeeze_blocked: boolean;
  /** 2026-12-10 条件破盾：大盘转折/炸板/破均/板块回撤时解除逼空免卖 */
  squeeze_broken?: boolean;
  squeeze_broken_reason?: string | null;
  market_up_ratio_pct?: number | null;
  state: "idle" | "blocked_squeeze" | "sold_wait_cover" | "closed";
  sell?: WatchT0SignalPoint | null;
  cover?: WatchT0SignalPoint | null;
}

export interface WatchTakeProfitState {
  category: "offense" | "consumer" | "cyclical" | "defense";
  category_label: string;
  shield_broken: boolean;
  broken_reason?: string | null;
  market_broken: boolean;
  market_broken_reason?: string | null;
  primary_signal?: string | null;
  signals: WatchSignal[];
  hhmm?: string;
  price?: number | null;
}

/** 全市场广度（随自选快照下发，逼空护筹闸数据源）：旧后端/降级载荷全部可缺省。 */
export interface WatchMarketBreadth {
  source?: string;
  up_count?: number;
  down_count?: number;
  flat_count?: number;
  total_count?: number;
  up_ratio_pct?: number | null;
  median_pct_chg?: number | null;
  captured_at?: string | null;
}

export type WatchRuleSeverity = "info" | "important" | "urgent";
export type WatchRuleDirection = "up" | "down" | "warn";
export type WatchRuleFiredKind = "first" | "rearm" | "repeat";

export interface WatchRuleFiredEvent {
  id: number;
  ts: string;
  code: string;
  name: string;
  rule_id: string;
  rule_name: string;
  severity: WatchRuleSeverity;
  direction: WatchRuleDirection;
  fired_kind: WatchRuleFiredKind;
  detail: string;
}

export type WatchRuleKind = "price_line" | "threshold" | "pattern";
export type WatchRuleMetric =
  | "price" | "pct_chg" | "volume_ratio" | "speed_5m" | "commit_ratio"
  | "excess" | "main_delta_1m" | "main_delta_5m" | "main_net_pct"
  | "seal_shrink_pct";
export type WatchRuleOperator = ">=" | "<=";
export type WatchRuleNoiseMode = "first" | "rearm" | "repeat";

export interface WatchRule {
  id: string;
  code: string;
  kind: WatchRuleKind;
  name: string;
  severity: WatchRuleSeverity;
  direction: WatchRuleDirection;
  metric: WatchRuleMetric | null;
  op: WatchRuleOperator | null;
  value: number | null;
  pattern: string | null;
  regimes: string[] | null;
  sessions: string[] | null;
  noise_mode: WatchRuleNoiseMode;
  cooldown_s: number;
  sensitivity: number;
  enabled: 0 | 1;
  origin: "manual" | "review_sync";
  review_date: string | null;
  created_at: string;
  updated_at: string;
}

export type WatchRuleInput = Omit<WatchRule,
  "id" | "created_at" | "updated_at" | "origin" | "review_date">;
export type WatchRulePatch = Partial<WatchRuleInput>;

export interface WatchRulesStatus {
  enabled: number;
  fired_today: number;
  suppressed_today: number;
}

export interface WatchRow extends Partial<WatchlistStockMeta> {
  code: string;
  name: string;
  suspended: boolean;
  /** 快照构建失败但保留清单/旧档时的降级标记 */
  data_unavailable?: boolean;
  signals: WatchSignal[];
  price?: number | null;
  pct_chg?: number | null;
  high?: number | null;
  amount?: number | null;
  volume_ratio?: number | null;
  speed_5m?: number | null;
  main_net?: number | null;
  main_net_pct?: number | null;
  /** 主力净额来源标注：ths_dde=东财断供时同花顺 DDE 逐股兜底（口径差~5%，悬停披露） */
  main_net_source?: string | null;
  /** 净入强度：main_net_pct=净额÷成交额（净占比%）；net_to_float_pct=净额÷流通市值（占盘%，大小票可比） */
  float_mv?: number | null;
  net_to_float_pct?: number | null;
  board_pct?: number | null;
  excess?: number | null;
  inner?: number | null;
  outer?: number | null;
  bid_vol?: number | null;
  ask_vol?: number | null;
  commit_ratio?: number | null;
  limit_up?: number | null;
  limit_down?: number | null;
  seal_amount?: number | null;
  avg_price?: number | null;
  avg_dev_pct?: number | null;
  /** 分钟级主力增量（东财分钟资金流主源，f62 采样差分兜底）：近1/5/10分净买估算（元），根数不足为 null */
  main_delta_1m?: number | null;
  main_delta_5m?: number | null;
  main_delta_10m?: number | null;
  /** 封单峰值盯防（只在封板时采样，峰值≥0.5亿才入榜）：当日峰值（亿）与最新缩水%；
   * seal_decay 信号（缩水≥40% 琥珀 warn）由后端 compute_signals 出 */
  seal_peak_yi?: number | null;
  seal_shrink_pct?: number | null;
  /** 主线徽标：该票行业=推送引擎当前成线板块（≥2板/同频档），别名由后端收口；
   * 未命中/推送缓存未就绪时缺省（不亮标） */
  mainline?: { name: string; limit_count: number | null; resonance: boolean } | null;
  /** 盘中判词（2026-11-03）：交易时段才有；chip 已在 signals[0]。 */
  verdict?: WatchVerdict | null;
  /** 分时T0状态（v3.1 实验，2026-12-09）：旧后端/非交易时段缺省；t0_sell/t0_cover/
   *  t0_deep_cover 三 chip 同时进 signals，声音与播报走既有信号键通道。 */
  t0?: WatchT0State | null;
  /** 全天按分类止盈与破盾状态（2026-12-10，纯观察提醒与播报层） */
  trade_category?: "offense" | "consumer" | "cyclical" | "defense" | null;
  trade_category_label?: string | null;
  take_profit?: WatchTakeProfitState | null;
  board_pullback_pct?: number | null;
  board_delta_pct?: number | null;
  /** 分钟级主力增量基线采集中：新加自选需攒 5/10 分钟样本才出「5分」增量，
   *  是预热常态而非源故障（2026-12-09），行内显示灰字「采集中」。 */
  flow_warming_up?: boolean;
  /** 板块龙头区行专属元信息（自选行缺省）。 */
  leader?: WatchLeaderMeta | null;
  /** 板块资金窗（2026-09-17 第二批）：盘中节奏最新检查点的相邻窗净额差分（亿，
   * 板块口径）；名字失配/首检查点前缺省（列内不显示） */
  board_flow_window_yi?: number | null;
  flow_days?: Array<{ date: string; main_net: number }> | null;
  flow_5d_total?: number | null;
}

export interface WatchlistSnapshot {
  today: string;
  generated_at: string;
  is_trading_day?: boolean | null;
  in_session?: boolean | null;
  reason?: string;
  degraded?: boolean;
  /** Partial source outages that leave individual columns as `--`. */
  source_gaps?: string[];
  /** 后端 watch_rules 随快照给出的当前时段；旧后端缺省走现状路径。 */
  session?: string;
  /** 今日 fired 规则事件（suppressed 只落账不进 feed），旧后端缺省。 */
  rule_events?: WatchRuleFiredEvent[];
  rules_status?: WatchRulesStatus;
  /** 全市场广度（逼空护筹闸：up_ratio_pct>62 或 median_pct_chg>0.5），旧后端缺省。 */
  market_breadth?: WatchMarketBreadth | null;
  /** 2026-12-10 条件破盾：大盘反转证伪或炸板率≥30% 时解除全局逼空免卖 */
  squeeze_broken_reason?: string | null;
  stocks: WatchRow[];
}

// 涨停板块推送（watchlist_push.py）：成线两档——≥2板无条件，1板+板块同频提前成线
export interface WatchPushSector {
  name: string;
  limit_count: number;
  pct: number | null;
  resonance?: boolean;
  /** 成线时刻：强度档=第2板首封（精确回溯）；同频档=首次确认时刻（会话记忆） */
  since?: string | null;
  is_new?: boolean;
}

/** 预热队列：1板未同频（差一脚）的板块，只展示不推送 */
export interface WatchWarmupSector {
  name: string;
  pct: number | null;
}

export interface WatchPushStock extends WatchRow {
  sector: string;
  sector_limit_count: number;
  is_new?: boolean;
  /** 入榜时刻（HH:MM，2026-09-17 拍板）：当日首次上榜为准、不随离榜回榜
   * 重记——在榜越久未涨停毕业越是谨慎信号；跨日复位、重启重记（会话记忆） */
  since?: string | null;
  /** 时段分层档（2026-10-09 复盘）：档跟首见时刻走。T1首批(≤9:59)唯一有
   * 真实alpha；T2(10:00-10:29)涨停率最高但次日回吐；T3/T5 零涨停零超额；
   * T4(13:00-13:29)午后窗。观察标签非闸门，攒20日样本复评 */
  tier?: "T1" | "T2" | "T3" | "T4" | "T5";
  tier_label?: string;
}

/** 推送票消失尾标：上轮在榜本轮不在，判因保留 30 分钟 */
export interface WatchGoneStock {
  code: string;
  name: string;
  sector: string;
  reason: "涨停" | "炸板" | "跌回" | "资金出" | "离圈";
  at: string;
}

/** 板块断线尾标（2026-09-17）：上轮成线本轮掉出，判因保留 30 分钟，回线即撤 */
export interface WatchGoneSector {
  name: string;
  reason: "断板" | "失同频";
  /** 掉线前的涨停家数（断板判因的依据） */
  limit_count: number | null;
  at: string;
}

/** 环境条（2026-09-17）：live 池聚合随推送轮次刷新，跟风票可信度的市场级滤网 */
export interface WatchPushEnv {
  up_total: number;
  broken_total: number;
  /** 炸板率百分数口径（0~100，勿与盘中桶快照的 0~1 小数混读） */
  broken_rate_pct: number | null;
  highest_board: number;
  /** 情绪门：涨停池≥40 或最高板≥4（与盘中情绪面板同口径） */
  gate_ok: boolean;
}

/** 接力判词（2026-09-17 第二批）：今日成线板块 vs 昨日涨停行业（全簇基线） */
export interface WatchRelay {
  carry: string[];
  fresh: string[];
  rate: number;
  verdict: "接力日" | "半切换" | "切换/退潮";
  prev_date: string;
}

/** 毕业率自审计（会话累计，重启归零）：离场票首次判因计数，涨停=毕业 */
export interface WatchExitStats {
  graduated: number;
  exited: number;
  rate_pct: number;
}

/** 时段档 T+1 统计单档（/api/watchlist/push/tier-stats，watch_push_ledger 聚合动态口径） */
export interface PushTierStat {
  n: number;                    // 已回填次日收益的样本数
  pending: number;              // 未回填行（不计入任何分母）
  avg_excess_pp: number | null; // 次日超额均值（个股次日收益−全A同日均值，非实际操作收益）
  win_rate_pct: number | null;  // ret_next>0 占比（分母=n）
  limit_up_rate_pct: number | null;
  days: number;                 // 覆盖交易日数
  first_date: string | null;
  last_date: string | null;
}

export interface PushTierStatsResponse {
  tiers: Record<string, PushTierStat>;
  note: string;
}

export interface WatchPushResponse {
  today: string;
  generated_at: string;
  is_trading_day?: boolean | null;
  in_session?: boolean | null;
  reason?: string;
  env?: WatchPushEnv | null;
  relay?: WatchRelay | null;
  exit_stats?: WatchExitStats | null;
  sectors: WatchPushSector[];
  warmup?: WatchWarmupSector[];
  gone?: WatchGoneStock[];
  sectors_gone?: WatchGoneSector[];
  sector_mismatch_alerts?: SectorMismatchAlert[];  // 2026-09-17 审查整改
  stocks: WatchPushStock[];
}

export interface SectorMismatchAlert {
  sector: string;          // 认知行业名（失配的）
  limit_count: number;     // 涨停家数
  first_seen: string;      // 首次发现时刻 ISO
}

// ---------------- 盘中判词 / 板块龙头区（2026-11-03） ----------------

export type WatchVerdictKind =
  | "real" | "doubt" | "trap" | "unknown" | "flat"
  // 回落侧（2026-11-11 P2）：疑似出货 / 疑似洗盘 / 回落存疑
  | "dump" | "washout" | "pullback_doubt";

export interface WatchVerdict {
  verdict: WatchVerdictKind;
  votes: Partial<Record<"flow" | "vwap" | "volume" | "sector" | "seal", -1 | 0 | 1 | null>>;
  branch: "normal" | "sealed" | "pullback";
  hhmm: string;
  price: number | null;
}

// ---------------- 体检面板（2026-11-10 P1）：五层证据只摆事实，不下结论 ----------------

export interface WatchHealthMissing {
  status: "missing";
  reason: string;
}

export type WatchHealthLayer<T> = ({ status: "ok" } & T) | WatchHealthMissing;

export type WatchHealthHolding =
  | { held: false }
  | {
      held: true;
      cost: number | null;
      price: number | null;
      pnl_pct: number | null;
      stop: number | null;
      stop_gap_pct: number | null;
      entry_date: string;
      holding_days: number | null;
      max_holding_days: number | null;
      logic_status: string;
    };

export interface WatchHealthFlowDay {
  date: string;
  main_net: number;
  float_pct: number | null;
  live: boolean;
}

export interface WatchHealthSectorDecision {
  sector: string;
  label: string;
  state: string;
  date: string;
  evidence: string;
}

export interface WatchHealthSentiment {
  available: boolean;
  reason?: string;
  trade_date?: string;
  factor?: number;
  factor_reasons?: string[];
}

// 持仓结论（2026-11-11 P3 预注册）：观察信号，不进买卖闸链
export type PositionVerdictKind = "clear" | "reduce" | "hold" | "hold_watch" | "unknown";

export interface PositionConclusion {
  verdict: PositionVerdictKind;
  label: string;
  reason: string;
  votes: Record<"intraday" | "flow" | "sector" | "market", -1 | 0 | null>;
}

export interface PositionVerdictGroup {
  n: number;
  days: number;
  mean_t1_net: number | null;
  mean_t3_net: number | null;
  ci_t1?: [number, number];
  ci_t3?: [number, number];
}

export interface PositionVerdictStats {
  groups: { exit: PositionVerdictGroup; hold: PositionVerdictGroup };
  min_days: number;
  cost_pct: number;
  verdict: "样本不足" | "已达样本门槛";
}

export interface WatchHealth {
  code: string;
  name: string;
  today: string;
  generated_at: string;
  conclusion: PositionConclusion | null;
  holding: WatchHealthLayer<WatchHealthHolding>;
  flow: WatchHealthLayer<{ days: WatchHealthFlowDay[] }>;
  intraday: WatchHealthLayer<{
    verdict: WatchVerdict | null;
    speed_5m: number | null;
    volume_ratio: number | null;
    commit_ratio: number | null;
  }>;
  sector: WatchHealthLayer<{
    board: string;
    board_pct: number | null;
    excess: number | null;
    board_flow_window_yi: number | null;
    decision: WatchHealthSectorDecision | null;
  }>;
  market: WatchHealthLayer<{
    posture: string;
    phase_label: string;
    permission: string;
    sentiment: WatchHealthSentiment;
  }>;
}

export interface WatchLeaderMeta {
  code: string;
  name: string;
  sector: string;
  sector_count: number;
  streak: number;
  first_limit_time: string | null;
  state: "sealed" | "broken";
}

export interface WatchLeadersResponse {
  today: string;
  generated_at: string;
  is_trading_day?: boolean | null;
  in_session?: boolean | null;
  reason?: string;
  source_gaps?: string[];
  sectors: Array<{ name: string; limit_count: number }>;
  stocks: WatchRow[];
}

export interface VerdictStatsBucket {
  label: string;
  n_settled: number;
  n_pending: number;
  n_total: number;
  days: number;
  mean_t1_net: number | null;
  win_rate: number | null;
  mean_obs_close: number | null;
}

export interface VerdictStatsResponse {
  by_verdict: Record<WatchVerdictKind, VerdictStatsBucket>;
  cost_pct: number;
}

/** 03 核验矩阵（2026-11-04 预注册规则，`backend/verification_matrix.py`）：描述性核验，不构成买点 */
export type VerificationLayerStatus = "support" | "neutral" | "oppose" | "missing";
export type VerificationVerdict = "成立" | "存疑" | "反证";

export interface VerificationLayer {
  status: VerificationLayerStatus;
  basis: string;
}

export interface VerificationMatrixRow {
  sector: string;
  board_code: string;
  decision_state: string;
  decision_label: string | null;
  exec_tier: number;
  camp_key: string | null;
  score_pctile: number | null;
  layers: { style: VerificationLayer; board: VerificationLayer; stock: VerificationLayer; data: VerificationLayer };
  verdict: VerificationVerdict;
  note: string;
}

export interface VerificationAnomaly {
  sector: string;
  board_code: string;
  score_pctile: number;
  today_net_yi: number | null;
  five_day_net_yi: number | null;
  consecutive_days: number;
  reason: string;
}

export interface VerificationMatrixResponse {
  trade_date: string;
  available: boolean;
  rule_version: string;
  source_dates: Partial<Record<"workbench" | "radar" | "camp" | "stock_archive", string | null>>;
  warnings: Array<{ code: string; message: string }>;
  rows: VerificationMatrixRow[];
  anomalies: VerificationAnomaly[];
}

// ---- ETF 份额复盘 P1（2026-11-05）：/api/stocks/market/etf-share-review ----
export interface EtfShareThemeEtf {
  ts_code: string;
  name: string;
  flow_share_yi: number;
  flow_amt_yi: number;
}

export interface EtfShareThemeRow {
  index_code: string | null;
  index_name: string | null;
  sector: string | null;
  flow_share_yi: number;
  flow_amt_yi: number;
  total_share_yi: number;
  etfs: EtfShareThemeEtf[];
}

export interface EtfShareThemeBoard {
  inflow: EtfShareThemeRow[];
  outflow: EtfShareThemeRow[];
}

export interface EtfShareHuijinPoint {
  trade_date: string;
  flow_share_yi: number | null;
  flow_amt_yi: number | null;
  index_level: number | null;
}

export interface EtfShareHuijinMember {
  ts_code: string;
  name: string;
  holding_yi_share_2025ar: number;
  total_share_yi: number | null;
  flow_1d_yi: number | null;
  flow_5d_yi: number | null;
}

export interface EtfShareDivergence {
  sector: string;
  kind: "rise_redeem" | "fall_subscribe";
  etf_flow_amt_yi: number;
  sector_pct_chg: number;
  text: string;
}

export interface EtfShareReviewResponse {
  status: "ready" | "partial" | "unavailable";
  trade_date: string | null;
  requested_date?: string;
  stale?: boolean;
  detail?: string;
  gaps?: string[];
  window_gaps?: Record<string, string[]>;
  coverage?: { mapped_amount_pct: number | null; unmapped_count: number };
  huijin?: { as_of: string; note: string; members: EtfShareHuijinMember[]; series: EtfShareHuijinPoint[] };
  themes?: { "1d": EtfShareThemeBoard | null; "5d": EtfShareThemeBoard | null };
  divergence?: { status: "ready" | "unavailable"; threshold_yi: number; items: EtfShareDivergence[] };
  /** count/today_count 与 items 同为当日口径；total_count 为回填区间累计（2026-12-10 进化审 P1） */
  excluded?: { count: number; today_count?: number; total_count?: number; items: Array<{ ts_code: string; trade_date: string; rule: "listing" | "split" }> };
  source?: string;
}

/** 全市场主力资金日档（Tushare moneyflow 全市场加总，亿；主力=特大+大单，散户=中+小单）。缺档日数值全为 null。 */
export interface MainFundFlowDay {
  date: string;
  main_buy: number | null;
  main_sell: number | null;
  main_net: number | null;
  elg_net: number | null;
  lg_net: number | null;
  retail_net: number | null;
  /** 成交额 = 四档买入合计（同源） */
  turnover: number | null;
  net_ratio_pct: number | null;
}

export interface MainFundFlowWindow {
  days: number;
  net: number | null;
  buy: number | null;
  sell: number | null;
  ratio_pct: number | null;
  gaps: string[];
}

export interface MainFundFlowResponse {
  status: "ready" | "partial" | "unavailable";
  trade_date: string | null;
  requested_date?: string;
  stale?: boolean;
  detail?: string;
  gaps?: string[];
  days?: MainFundFlowDay[];
  windows?: Record<"7" | "20" | "60", MainFundFlowWindow>;
  pctile_60?: number | null;
  pctile_samples?: number;
  source?: string;
  unit?: string;
}

/** 跨日作战计划唯一真源实时对照 + Plan A/B1/B2/C 应对路由（2026-12-14 Shape B） */
export interface DailyPlanRoute {
  code: "plan_a" | "plan_b1" | "plan_b2" | "plan_c" | "pre_open" | "no_plan" | "quote_degraded" | string;
  label: string;
  summary: string;
  reasons: string[];
  next_actions: string[];
  plan_c_triggered: boolean;
  empirical_note?: string;
}

export interface DailyPlanStock {
  priority: number;
  code: string;
  name: string;
  theme?: string;
  prev_streak?: string;
  reason?: string;
  is_core?: boolean;
  price: number | null;
  open_pct: number | null;
  now_pct: number | null;
  amount_yi: number | null;
  state: "one_word_blocked" | "triggered" | "invalidated" | "watching" | "quote_missing" | "pre_open" | string;
  state_label: string;
  state_note?: string;
}

export interface DailyPlanMa5Pick {
  code: string;
  name: string;
  sector?: string;
  entry_close?: number | null;
  ma5_defense?: number | null;
  price: number | null;
  open_pct: number | null;
  now_pct: number | null;
  ma5_broken: boolean;
  defense_label: string;
}

export interface DailyPlanAvoidItem {
  code: string;
  name: string;
  reason: string;
  source?: string;
  open_pct: number | null;
  now_pct: number | null;
}

export interface DailyPlanSyncView {
  status: "ok" | "no_plan" | "awaiting_next_day" | "degraded" | string;
  trade_date: string;
  plan_date: string;
  target_trade_date: string;
  source_label: string;
  updated_at?: string;
  as_of_hhmm?: string;
  quote_error?: string | null;
  route: DailyPlanRoute;
  plan_a: {
    directions: string[];
    core_names?: string[];
    stocks: DailyPlanStock[];
    counts: {
      total?: number;
      one_word_blocked?: number;
      triggered?: number;
      invalidated?: number;
      watching?: number;
      quote_missing?: number;
    };
    risk_signals?: string[];
  };
  plan_b: {
    b1_plan_candidates: DailyPlanStock[];
    gpgzt_battle_targets: Array<{
      sector: string;
      board_code?: string;
      exec_tier_label?: string;
      decision_label?: string;
      direct_score?: number | null;
    }>;
    linkage_fulfilled: Array<{
      sector: string;
      plan_state?: string;
      live_pct?: number | null;
      verdict?: string;
    }>;
    screener_ma5_picks: DailyPlanMa5Pick[];
    screener_relay_picks: Array<{
      code: string;
      name: string;
      sector?: string;
      open_pct?: number | null;
      now_pct?: number | null;
    }>;
  };
  plan_c: {
    triggered: boolean;
    triggers: string[];
    action: string;
  };
  avoid_list: DailyPlanAvoidItem[];
  avoid_codes: string[];
  watch_sync_codes: string[];
  render?: {
    header_line?: string;
    route_line?: string;
    plan_a_lines?: string[];
    plan_b_lines?: string[];
    ma5_alert_lines?: string[];
    avoid_line?: string;
    verdict_addon_lines?: string[];
  };
}
