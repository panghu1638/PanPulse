export type CockpitTabId = "balance" | "ladder" | "gps" | "sandtable";

export interface CockpitTabMeta {
  id: CockpitTabId;
  label: string;
  shortLabel: string;
  anchorId: string;
  description: string;
}

/**
 * 02 一屏终端工作区主画布 Tab 定义（2026-12-09 Wave 2 单源路由表）。
 *
 * 契约：
 * - 所有跨页深链、页内锚点与导航条共享同一映射表，禁止在多处硬编码 hash→tab 规则；
 * - 切 Tab 后保留父级 selectedSector，右侧联动检查器常驻不丢上下文。
 */
export const COCKPIT_TABS: readonly CockpitTabMeta[] = [
  {
    id: "balance",
    label: "多空制衡",
    shortLabel: "多空制衡",
    anchorId: "decision-workbench",
    description: "板块力场、权题跷跷板、价涨钱出(背)与跌中承接(承)",
  },
  {
    id: "ladder",
    label: "梯队图谱",
    shortLabel: "梯队图谱",
    anchorId: "market-leaders",
    description: "板层×首封时间×成交面积图谱 + 板块三池攻防(涨/炸/跌) + 四栏明细",
  },
  {
    id: "gps",
    label: "大盘 GPS",
    shortLabel: "大盘GPS",
    anchorId: "market-gps",
    description: "情绪相位权威罗盘 + 13维历史相似日 Top5 推演",
  },
  {
    id: "sandtable",
    label: "主线沙盘",
    shortLabel: "主线沙盘",
    anchorId: "sector-mainline-radar",
    description: "主题家族生命周期泳道与失效条件",
  },
] as const;

export const COCKPIT_TAB_BY_ANCHOR: Readonly<Record<string, CockpitTabId>> = {
  "decision-workbench": "balance",
  "decision-workbench-content": "balance",
  "decision-sector-detail": "balance",
  "turning-point-pool": "balance",
  "market-leaders": "ladder",
  "market-gps": "gps",
  "sector-mainline-radar": "sandtable",
};

export function resolveCockpitTabFromHash(hashOrId: string | null | undefined): CockpitTabId | null {
  if (!hashOrId) return null;
  const normalized = decodeURIComponent(hashOrId.replace(/^#/, "")).trim();
  return COCKPIT_TAB_BY_ANCHOR[normalized] ?? null;
}

export function nextTabIndexByKey(current: number, key: string, total: number): number | null {
  if (total <= 0) return null;
  if (key === "ArrowRight") return (current + 1) % total;
  if (key === "ArrowLeft") return (current - 1 + total) % total;
  if (key === "Home") return 0;
  if (key === "End") return total - 1;
  return null;
}
