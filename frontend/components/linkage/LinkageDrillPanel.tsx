"use client";

/**
 * 联动资金钻探（P2-3 / A 步，2026-11-03 联审拍板3 收编进总览）。
 *
 * 2026-11-03 R2 用户拍板「板块表合并」：联动板块层与雷达板块明细表同源
 * （同一份东财收盘档），两张表并为一张——本模块不再渲染独立板块表，只负责：
 * - useLinkageFundRadar：取联动收盘档，按 sector_code 索引六态行，供雷达明细表
 *   加「六态」列并行内展开个股资金共振（drilldown 端点与个股层 fail-closed 不变）；
 * - LinkageEvidenceBar：as_of 单源披露 + 六态措辞约束 + 风险与失效提示层。
 *
 * 契约（.claude_ruling.md 拍板3 + 补充约束）：
 * - 六态措辞服从审计结论（six-state-audit-2026-11）：退潮=风险提示，
 *   进攻态仅位置描述——由既有 linkageFundRadarModel.sectorStateClass
 *   与文案承载，本模块不新增判断词；
 * - /linkage 页已退役（旧路由重定向回 #sector-radar-evidence）；回放随总览日期透传。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { getLinkageFundRadar, getLinkageFundRadarStocks } from "@/lib/api";
import type {
  LinkageFundRadarResponse,
  LinkageSectorRow,
  LinkageSectorStocksResponse,
} from "@/types";
import LinkageRiskBar from "./LinkageRiskBar";

export interface LinkageDrillViewModel {
  headText: string;
  scopeText: string;
  unavailableText: string;
}

/** 头行/as_of 文案纯函数（vitest 断言三件套之一：as_of 单源披露）。 */
export function buildLinkageDrillViewModel(data: LinkageFundRadarResponse | null): LinkageDrillViewModel {
  if (!data) {
    return { headText: "读取中", scopeText: "", unavailableText: "" };
  }
  const scope = data.data_scope === "replay" ? `回放档 · 数据日 ${data.trade_date}` : `数据日 ${data.trade_date}`;
  // 与数据日同日只露时分（日期已在 scopeText），跨日保留全文以暴露错位
  const asOf = data.as_of && data.as_of.slice(0, 10) === data.trade_date ? data.as_of.slice(11, 16) : data.as_of;
  return {
    headText: asOf ? `as_of ${asOf}` : "as_of 未对齐",
    scopeText: scope,
    unavailableText: data.available ? "" : data.risk_warnings[0]?.message ?? "联动雷达不可用",
  };
}

/** 个股层展示闸：有 stock_fund 档才渲染行内展开；缺档不请求、不造数。 */
export function isLinkageStockDrillAvailable(data: LinkageFundRadarResponse | null): boolean {
  return data?.source_time.stock_fund != null;
}

/** 雷达明细表消费的联动上下文：六态行按板块代码索引 + 个股展开取数。 */
export interface LinkageBoardContext {
  rowsByCode: Record<string, LinkageSectorRow>;
  loadStocks: (boardCode: string) => Promise<LinkageSectorStocksResponse>;
  onOpenStock: (symbol: string, name: string) => void;
}

export function useLinkageFundRadar(date: string, enabled = true) {
  const [data, setData] = useState<LinkageFundRadarResponse | null>(null);
  const [loading, setLoading] = useState(enabled);
  const [error, setError] = useState("");
  const requestedDateRef = useRef<string | null>(null);

  useEffect(() => {
    if (!enabled || !date) {
      setLoading(false);
      return;
    }
    let alive = true;
    setLoading(true);
    setError("");
    getLinkageFundRadar(date)
      .then((res) => {
        if (!alive) return;
        requestedDateRef.current = date;
        setData(res);
      })
      .catch((err) => {
        if (!alive) return;
        setData(null);
        setError((err as Error).message || "联动钻探暂时不可用");
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [date, enabled]);

  // 行内展开个股三层：requestedDate 对齐主请求，个股层闸门 fail-closed 在后端不变
  const loadStocks = useCallback(
    (boardCode: string): Promise<LinkageSectorStocksResponse> =>
      getLinkageFundRadarStocks(boardCode, requestedDateRef.current || undefined),
    [],
  );
  const rowsByCode = useMemo(() => {
    const map: Record<string, LinkageSectorRow> = {};
    for (const row of data?.sector_layer ?? []) {
      if (row.sector_code) map[row.sector_code] = row;
    }
    return map;
  }, [data]);
  return { data, loading, error, loadStocks, rowsByCode };
}

/** 板块雷达区头：as_of 单源披露 + 六态措辞约束 + 风险与失效提示。 */
export default function LinkageEvidenceBar({
  data,
  loading,
  error,
}: {
  data: LinkageFundRadarResponse | null;
  loading: boolean;
  error: string;
}) {
  const vm = buildLinkageDrillViewModel(data);
  const issue = error || vm.unavailableText;
  const stockDrillAvailable = isLinkageStockDrillAvailable(data);
  const warningCount = data?.risk_warnings?.length ?? 0;
  return (
    <div className="linkage-drill-body">
      <p className="linkage-drill-note">
        <strong>板块资金核验（{loading ? "读取中" : `${vm.scopeText || "…"} · ${vm.headText}`}）</strong>
        板块级六态与资金证据可用；{stockDrillAvailable ? "个股共振可按板块展开。" : "本档无逐股资金，个股展开已关闭。"}
        六态为板块位置描述，退潮=显著跑输有审计支撑；进攻态未过校正，不构成买点。
        {issue ? <span className="lfr-missing" role="alert">联动六态不可用：{issue}</span> : null}
      </p>
      <details className="linkage-risk-disclosure">
        <summary>
          <b>{stockDrillAvailable ? "个股层有档" : "个股层缺档"}</b>
          <span>缺失披露 {warningCount} 项 · 四源时间 {data ? 4 - Object.values(data.source_time).filter((value) => value == null).length : 0}/4</span>
        </summary>
        <LinkageRiskBar
          warnings={data?.risk_warnings ?? []}
          sourceTime={data?.source_time ?? { market: null, sector_fund: null, stock_fund: null, board_member: null }}
        />
      </details>
    </div>
  );
}
