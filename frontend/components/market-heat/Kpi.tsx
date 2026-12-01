"use client";

import { memo } from "react";

function Kpi({ label, value, detail, tone = "neutral", source }: { label: string; value: string; detail: string; tone?: string; source?: string }) {
  return (
    <div className={`market-heat-kpi ${tone}`} title={source}>
      <span>{label}{source && <em>{source}</em>}</span>
      <strong>{value}</strong>
      <small>{detail}</small>
    </div>
  );
}

export default memo(Kpi);
