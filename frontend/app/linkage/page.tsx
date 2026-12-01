import { redirect } from "next/navigation";

/**
 * 联动雷达页已退役（2026-11-03 用户拍板 + 联审裁决拍板3 原方案）：
 * 六态/个股共振/as_of 三件套已收编盘面总览（LinkageDrillPanel，
 * 挂板块主线雷达区）；回放随总览日期选择透传；盘面资金层职能由
 * 总览大盘判词覆盖，独立页不再保留。旧书签重定向到总览锚点。
 */
export const metadata = {
  title: "联动雷达 · 已并入盘面总览",
};

export default function Page() {
  redirect("/#sector-radar-evidence");
}
