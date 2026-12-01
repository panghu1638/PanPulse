"use client";

/** 模块数据状态徽章（第 1 步三态统一）：实时 / 已冻结·日期 / 数据不全 */
import type { ModuleDataStatus } from "./moduleStatus";

const CHIP_META: Record<ModuleDataStatus, { label: string; cls: string; title: string }> = {
  live: {
    label: "实时",
    cls: "bg-rose-50 text-rose-600 border-rose-200 dark:bg-rose-500/10 dark:text-rose-300 dark:border-rose-500/30",
    title: "数据真属今日且随刷新更新",
  },
  frozen: {
    label: "已冻结",
    cls: "bg-slate-100 text-slate-500 border-slate-200 dark:bg-slate-800 dark:text-slate-400 dark:border-slate-700",
    title: "历史档案或盘前回退档（数据属前一日，不再更新）",
  },
  partial: {
    label: "数据不全",
    cls: "bg-amber-50 text-amber-600 border-amber-200 dark:bg-amber-500/10 dark:text-amber-300 dark:border-amber-500/30",
    title: "数据源失败或残缺——相关判词已暂停，不代表健康/退潮",
  },
};

export default function DataStatusChip({
  status,
  note,
}: {
  status: ModuleDataStatus;
  /** 补充说明（如冻结档的具体日期、失败原因），hover 可见 */
  note?: string;
}) {
  const meta = CHIP_META[status];
  return (
    <span
      title={note ? `${meta.title} · ${note}` : meta.title}
      className={`inline-flex items-center rounded border px-1 py-px text-[10px] leading-none font-medium whitespace-nowrap ${meta.cls}`}
    >
      {meta.label}
      {status === "frozen" && note ? `·${note}` : ""}
    </span>
  );
}
