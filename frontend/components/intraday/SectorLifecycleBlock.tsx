"use client";

// 板块资金生命周期块（2026-11-22，任务 11-22-sector-fund-lifecycle-alert）：
// D1 发动板块的 D2 延续检验 + 冲高回落四象限诊断。纯展示，数据来自 opening-signals
// 附加块 sector_fund_lifecycle；缺档一律显示「判不了 + 原因」，不默认正常。
import type { SectorFundLifecycle, SectorLifecycleBoard } from "@/types";

const DIAG_CLASS: Record<string, string> = {
  retreat: "is-retreat",
  diverge: "is-diverge",
  rotate: "is-rotate",
  washout: "is-washout",
  unknown: "is-unknown",
};

const fmtPct = (value: number | null | undefined) =>
  value == null ? "--" : `${value >= 0 ? "+" : ""}${value.toFixed(2)}%`;

const fmtYi = (value: number | null | undefined) =>
  value == null ? "--" : `${value >= 0 ? "+" : ""}${value.toFixed(2)}亿`;

function BoardRow({ board }: { board: SectorLifecycleBoard }) {
  const { d2 } = board;
  const diag = board.diagnosis;
  const reason = board.reason || d2.reason;
  return (
    <li className={`oab-lifecycle-row ${diag ? DIAG_CLASS[diag] || "" : ""}`}>
      <span className="oab-lifecycle-board">
        <b>{board.board_name}</b>
        <i>
          D1 涨停 {board.limit_up_count} · {board.d0_tag}
          {board.aliases.length > 0 ? ` · 同 ${board.aliases.join("/")}` : ""}
        </i>
      </span>
      <span>
        龙头 {board.leader.name}
        {board.leader.streak ? ` ${board.leader.streak}板` : ""}
      </span>
      <span>
        {d2.state_label}
        {d2.state !== "unknown" && ` ${fmtPct(d2.cur_pct)}（高 ${fmtPct(d2.high_pct)}）`}
        {d2.bucket ? ` @${d2.bucket}` : ""}
      </span>
      {diag && diag !== "unknown" ? (
        <>
          <span className="oab-lifecycle-diag">{board.diagnosis_label}</span>
          <small>
            龙头 {fmtYi(board.leader_net_yi)} · 跟风 {fmtYi(board.follower_residual_yi)}
            {board.tags.length > 0 ? ` · ${board.tags.join(" · ")}` : ""}
          </small>
          <small className="oab-lifecycle-action">动作：{board.action}</small>
          <small>失效：{board.invalidation}</small>
        </>
      ) : diag === "unknown" || d2.state === "unknown" ? (
        <small>判不了：{reason || "数据缺档"}</small>
      ) : null}
    </li>
  );
}

export default function SectorLifecycleBlock({ data }: { data?: SectorFundLifecycle }) {
  if (!data || data.status !== "ok") {
    return (
      <div className="oab-block oab-lifecycle is-unavailable" aria-label="板块资金生命周期">
        <strong>板块生命周期</strong>
        <small>{data?.reason || data?.gaps?.[0] || "暂未接入"}</small>
      </div>
    );
  }
  const boards = data.boards ?? [];
  return (
    <div className="oab-block oab-lifecycle" aria-label="板块资金生命周期">
      <strong>
        板块生命周期 · D1 {data.d1_date} {data.tier_label}（≥{data.threshold} 家涨停算发动）
        {data.is_today_live ? "" : " · 历史日不诊断"}
      </strong>
      {boards.length === 0 ? (
        <small>D1 无发动板块</small>
      ) : (
        <ul className="oab-lifecycle-list">
          {boards.map((board) => (
            <BoardRow key={board.board_code} board={board} />
          ))}
        </ul>
      )}
      <small className="oab-lifecycle-disclaimer">{data.disclaimer || "观察提醒，不是交易指令"}</small>
    </div>
  );
}
