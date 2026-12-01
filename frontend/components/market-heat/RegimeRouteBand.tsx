"use client";
/**
 * 盘面路由条（10-17：小土堆「行情匹配战法」产品化）。
 *
 * 今日市场姿态 → 各选股器 推荐/歇菜 分组（历史分桶均超额数据驱动，
 * v1 只提示不拦截出票——路由标签验证跑赢后 v2 再做出票闸）。
 */
import { memo, useEffect, useState } from "react";
import { getRegimeRoute } from "@/lib/api";
import type { RegimeRouteResponse } from "@/types";

function RegimeRouteBandInner({ date }: { date?: string }) {
  const [data, setData] = useState<RegimeRouteResponse | null>(null);

  useEffect(() => {
    let alive = true;
    getRegimeRoute(date).then((r) => {
      if (alive) setData(r);
    }).catch(() => {
      if (alive) setData(null);
    });
    return () => {
      alive = false;
    };
  }, [date]);

  if (!data || data.status !== "ok") return null; // 非核心条：失败静默

  return (
    <section className="regime-route-band" aria-label="盘面路由">
      <div className="rrb-head">
        <b>盘面路由</b>
        <span>{data.trade_date?.slice(5)} · {data.posture_label}日 · {data.phase || "相位待定"}</span>
        <small
          className="rrb-basis"
          title="退出口径：T+2 终局超额（与证据卡 T+1 口径双口径分裂待拍板，先显式标注）"
        >
          T+2 终局口径
        </small>
        <small title={`规则：该姿态下历史均超额≥+${data.rule?.excess_recommend_min ?? 0.5}%且样本≥${data.rule?.min_bucket_n ?? 20}=推荐；≤${data.rule?.excess_rest_max ?? -0.5}%=歇菜；v1 只提示不拦截`}>
          行情匹配战法 · {data.rule?.mode || "v1"}
        </small>
      </div>
      <div className="rrb-groups">
        {data.recommend.length > 0 && (
          <div className="rrb-group is-recommend">
            <em>今日适配</em>
            {data.recommend.map((s) => (
              <span key={s.id} title={`该姿态下历史均超额 +${s.avg_excess}%（n=${s.n}）`}>
                {s.name}<i>+{s.avg_excess}%</i>
              </span>
            ))}
          </div>
        )}
        {data.rest.length > 0 && (
          <div className="rrb-group is-rest">
            <em>今日歇菜</em>
            {data.rest.map((s) => (
              <span key={s.id} title={`该姿态下历史均超额 ${s.avg_excess}%（n=${s.n}）`}>
                {s.name}<i>{s.avg_excess}%</i>
              </span>
            ))}
          </div>
        )}
        {data.neutral.length > 0 && (
          <div className="rrb-group is-neutral">
            <em>中性</em>
            {data.neutral.map((s) => (
              <span key={s.id}>{s.name}</span>
            ))}
          </div>
        )}
        {data.collecting.length > 0 && (
          <div className="rrb-group is-collecting">
            <em>攒样本</em>
            {data.collecting.map((s) => (
              <span key={s.id}>{s.name}</span>
            ))}
          </div>
        )}
      </div>
    </section>
  );
}

const RegimeRouteBand = memo(RegimeRouteBandInner);
export default RegimeRouteBand;
