import type { Metadata } from "next";
import IntradayRhythmPage from "@/components/IntradayRhythmPage";

export const metadata: Metadata = {
  title: "盘中节奏 · 复盘工作台",
  description: "A股盘中固定时点资金节奏",
};

export default function Page() {
  return <IntradayRhythmPage />;
}
