"use client";

import type { MarketRadarDigest, RadarDigestItem } from "@/types";
import { buildRadarDigestGroups, radarDigestEvidence } from "./radarDigestModel";

type RadarDigestStripProps = {
  digest?: MarketRadarDigest | null;
  fallbackMainlines?: RadarDigestItem[];
  fallbackRisks?: RadarDigestItem[];
};

import { flow, signed } from "@/lib/format";

function ageLabel(seconds: number | null | undefined) {
  if (seconds == null || !Number.isFinite(seconds)) return "时间未知";
  if (seconds < 60) return "刚刚更新";
  return `${Math.floor(seconds / 60)}分钟前`;
}

function fallbackDigest(mainlines: RadarDigestItem[], risks: RadarDigestItem[]): MarketRadarDigest {
  return {
    status: "partial",
    status_label: "兼容摘要，质量待确认",
    mainlines,
    watch: [],
    risks,
  };
}

function DigestRow({ item }: { item: RadarDigestItem }) {
  const label = item.decision_label || item.lifecycle_label || item.state_label || "观察";
  return (
    <article className="radar-digest-row">
      <div className="radar-digest-name">
        <strong>
          {item.sector_display || item.name}
          {item.score != null && item.score > 0 ? (
            <i
              className="radar-digest-score"
              title={`雷达结构分 ${Math.round(item.score)}/100（资金/价格/广度/生命周期加权，与作战条同源；分组以判词引擎为准）`}
            >
              {Math.round(item.score)}
            </i>
          ) : null}
          {(item.member_count || 1) > 1 && (
            <small className="radar-digest-members" title={item.members?.length ? `家族成员：${item.members.join("、")}` : undefined}>
              ×{item.member_count}板
            </small>
          )}
        </strong>
        <small>{label}{item.leading_subsector ? ` · 领涨 ${item.leading_subsector_display || item.leading_subsector}` : ""}</small>
      </div>
      <strong className={item.pct_chg >= 0 ? "text-up" : "text-down"}>{signed(item.pct_chg)}</strong>
      <div className="radar-digest-flow">
        <span>主动 {flow(item.today_net_yi)}</span>
        <small>5日 {flow(item.five_day_net_yi)}</small>
      </div>
      <small className="radar-digest-evidence">{radarDigestEvidence(item)}</small>
    </article>
  );
}

export default function RadarDigestStrip({ digest, fallbackMainlines = [], fallbackRisks = [] }: RadarDigestStripProps) {
  const resolved = digest || fallbackDigest(fallbackMainlines, fallbackRisks);
  const groups = buildRadarDigestGroups(resolved, 3);
  const quality = resolved.status === "ready"
    ? `${resolved.status_label || "雷达正常"} · ${resolved.coverage == null ? "覆盖率未知" : `覆盖 ${resolved.coverage.toFixed(0)}%`} · ${ageLabel(resolved.snapshot_age_seconds)}`
    : `${resolved.status_label || "雷达数据不完整"} · 不作为确认主线`;
  return (
    <section className={`radar-digest-strip ${resolved.status}`} aria-label="主线雷达摘要">
      <div className="radar-digest-head">
        <div>

          <strong>主线摘要</strong>
        </div>
        <small>{quality}</small>
      </div>
      <div className="radar-digest-groups">
        {groups.map((group) => (
          <section key={group.key} className={`radar-digest-group ${group.key}`}>
            <div className="radar-digest-group-head"><span>{group.title}</span><b>{group.items.length}</b></div>
            {group.items.length ? group.items.map((item) => <DigestRow key={item.board_code || item.name} item={item} />) : <p>{group.empty}</p>}
          </section>
        ))}
      </div>
    </section>
  );
}
