/** A 股盘中会话/时段的纯函数（原 market-heat/shared.ts 下沉）。
 *
 * 盘中页与盘面总览共用同一口径；放 lib/ 层与 discipline/flowDirection 等
 * 纯逻辑同层，避免组件目录间的跨层引用。
 */
import dayjs from "dayjs";

export function isStaleCurrentSessionResponse(
  requestedDate: string,
  responseDate: string,
  now: dayjs.Dayjs,
  todayIsTradingDay?: boolean,
) {
  // 后端回了交易日历判定（today_is_trading_day）就以其为准：工作日型法定
  // 节假日请求今天会正常回退到上一交易日，那是展示而非「数据未就绪」，
  // 只有真交易日回退才提示等待（此前只判周末，节假日会全天误报）
  const isTradingDay = todayIsTradingDay ?? (now.day() > 0 && now.day() < 6);
  return isTradingDay
    && requestedDate === now.format("YYYY-MM-DD")
    && responseDate !== requestedDate;
}

/**
 * 盘中自动轮询的统一窗口：工作日 9:15（集合竞价）—11:30 / 13:00—15:10（收盘快照缓冲）。
 * 盘中页与盘面总览共用同一口径，午休时段双方都不空转。
 */
/**
 * 跨日自动翻页判定（2026-09-17 实报：隔夜标签页整个上午停在昨日终态）：
 * 只有「非显式历史查看」的页面才在交易日刷新窗口内翻回今天——URL 带
 * ?date= 或用户手动选过历史日期属显式意图，不夺页（与复盘工作台带日期
 * 链接的设计对齐：从历史复盘切进盘中就是看历史）。
 */
export function shouldRollToToday(input: {
  date: string;
  today: string;
  inRefreshWindow: boolean;
  explicitHistory: boolean;
}): boolean {
  return (
    !input.explicitHistory
    && input.date !== ""
    && input.date !== input.today
    && input.inRefreshWindow
  );
}

export function isIntradayRefreshWindow(now = dayjs()) {
  const minuteOfDay = now.hour() * 60 + now.minute();
  const weekday = now.day() > 0 && now.day() < 6;
  return weekday
    && ((minuteOfDay >= 9 * 60 + 15 && minuteOfDay <= 11 * 60 + 30)
      || (minuteOfDay >= 13 * 60 && minuteOfDay <= 15 * 60 + 10));
}

/** 竞价预演显示闸（2026-09-23 审查 P2）：节假日/周末请求今天，后端回退到
 * 上一交易日，auction_snapshot 是上一交易日的 ready 档案——时钟只知道
 * 9:15-9:30 不知道交易日历，必须按交易日历+状态归属日收口：
 * - 已知非交易日（todayIsTradingDay===false）恒藏；
 * - intraday-state 属今日才出完整竞价三榜；
 * - 交易日但状态未就绪（回退闸已把 data 置 null）只剩高危名单降级档，仍显示。
 * 注意不能用三池 poolTradeDate 判：盘前 9:15-9:25 live 池本来就是昨日终态
 * （「昨日断板高危」正是拿它推的），按它判会把设计内的盘前窗误杀。 */
export function auctionPreviewVisible(input: {
  todayIsTradingDay: boolean | null;
  /** intraday-state 的 trade_date；null=状态未就绪/加载中 */
  stateTradeDate: string | null;
  /** 页面当前日期 YYYY-MM-DD */
  pageDate: string;
}): boolean {
  if (input.todayIsTradingDay === false) return false;
  if (input.stateTradeDate == null) return input.todayIsTradingDay === true;
  return input.stateTradeDate === input.pageDate;
}

/** 三池直播态判定（2026-09-23 审查 P2 从严）：此前 `!poolTradeDate ||` 把
 * 归属日未知（加载期/异常档）当今天，状态徽标会提前亮「实时」。四条件：
 * 页面是今天 + 池归属日已知且等于今天 + 在统一刷新窗口内。 */
export function poolIsLiveToday(input: {
  date: string;
  today: string;
  poolTradeDate: string;
  inWindow: boolean;
}): boolean {
  return (
    input.date === input.today
    && input.poolTradeDate !== ""
    && input.poolTradeDate === input.today
    && input.inWindow
  );
}

const INTRADAY_WINDOW_ENDS: Record<string, string> = {
  "09:30": "10:00",
  "09:35": "10:00",
  "10:00": "10:30",
  "10:30": "11:00",
  "11:00": "11:30",
  "13:00": "13:30",
  "13:30": "14:00",
  "14:00": "14:30",
  "14:30": "15:00",
};

export function intradayWindowLabel(
  snapshotAt: string,
  mode: "checkpoints" | "legacy_windows" = "legacy_windows",
) {
  const start = snapshotAt.slice(11, 16);
  if (mode === "checkpoints") return start;
  const end = INTRADAY_WINDOW_ENDS[start];
  return end ? `${start}-${end}` : start;
}

const INTRADAY_CHECKPOINT_MINUTES = [575, 600, 630, 660, 690, 810, 840, 870, 900];
const INTRADAY_CATCHUP_MINUTES = 10;

export function intradayCatchupCheckpoint(
  now: dayjs.Dayjs,
  latestSnapshotAt: string | null | undefined,
) {
  const minuteOfDay = now.hour() * 60 + now.minute();
  const today = now.format("YYYY-MM-DD");
  let due: string | null = null;
  for (const start of INTRADAY_CHECKPOINT_MINUTES) {
    if (start > minuteOfDay) break;
    const elapsed = minuteOfDay - start;
    if (elapsed >= 1 && elapsed <= INTRADAY_CATCHUP_MINUTES) {
      due = `${today} ${String(Math.floor(start / 60)).padStart(2, "0")}:${String(start % 60).padStart(2, "0")}`;
    }
  }
  if (!due) return null;
  return latestSnapshotAt?.slice(0, 16) === due ? null : due;
}

/** 核心梯队 5 分钟桶键：YYYY-MM-DD HH:MM（分钟向下取整到 5） */
export function limitBucketKey5m(now: dayjs.Dayjs) {
  const minute = Math.floor(now.minute() / 5) * 5;
  return `${now.format("YYYY-MM-DD HH")}:${String(minute).padStart(2, "0")}`;
}

function bucketMinuteOffset(bucket: string) {
  const parsed = dayjs(bucket);
  if (!parsed.isValid()) return null;
  return parsed.valueOf() / 60000;
}

/** 徽章两桶时效：firstSeen 与 current 相差 ≤5 分钟（即跨两个相邻桶）仍可见 */
export function isBucketWithinRetention(firstSeen: string, currentBucket: string, retentionMinutes = 5) {
  const from = bucketMinuteOffset(firstSeen);
  const to = bucketMinuteOffset(currentBucket);
  if (from == null || to == null) return false;
  return to - from <= retentionMinutes;
}
