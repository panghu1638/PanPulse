"use client";

/** 跟踪席位 chips 条（席位显微镜 R4）：龙虎榜卡顶部速览。
 *
 * 近 5 个采集交易日有动向的席位带数字角标（recent_record_count），点击
 * chip 打开席位显微镜抽屉并直达该席位档案。数据由 HotMoneyPanel 持有
 * （useTrackedSeats），抽屉写入后经 refresh() 让角标即时更新。
 * 零渲染期读钟：窗口口径由后端 recent_days 定义，组件不解析任何日期。 */
import { memo } from "react";
import type { TrackedSeatItem } from "@/types";
import { flow } from "../shared";

function chipTitle(seat: TrackedSeatItem) {
  const parts = [`近5个采集交易日 ${seat.recent_record_count ?? 0} 条动向`];
  if (seat.latest_trade_date) parts.push(`最新上榜 ${seat.latest_trade_date}`);
  if (seat.recent_net_yi != null) parts.push(`近期净额 ${flow(seat.recent_net_yi)}`);
  if (seat.note) parts.push(`备注：${seat.note}`);
  return parts.join(" · ");
}

function TrackedSeatsStrip({
  seats,
  loading,
  error,
  onOpenSeat,
}: {
  seats: TrackedSeatItem[];
  loading: boolean;
  error: string;
  onOpenSeat: (seat: string) => void;
}) {
  return (
    <div className="hot-money-tracked-strip" aria-label="跟踪席位速览">
      <span className="tracked-strip-caption">跟踪席位</span>
      {loading && seats.length === 0 ? (
        <span className="tracked-strip-hint">读取中…</span>
      ) : error && seats.length === 0 ? (
        <span className="tracked-strip-hint is-err" role="alert">{error}</span>
      ) : seats.length === 0 ? (
        <span className="tracked-strip-hint">未跟踪席位：席位显微镜里查席位档案可加入跟踪</span>
      ) : (
        <div className="tracked-strip-chips">
          {seats.map((seat) => (
            <button
              key={seat.name}
              type="button"
              className="tracked-seat-chip"
              onClick={() => onOpenSeat(seat.name)}
              title={chipTitle(seat)}
              aria-label={`查看跟踪席位 ${seat.name} 档案`}
            >
              <span className="tracked-seat-chip-name">{seat.name}</span>
              {(seat.recent_record_count ?? 0) > 0 && (
                <i className="tracked-seat-chip-badge">{seat.recent_record_count}</i>
              )}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

export default memo(TrackedSeatsStrip);
