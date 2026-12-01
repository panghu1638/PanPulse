import type { Metadata } from "next";
import WatchlistMonitorPage from "@/components/watch/WatchlistMonitorPage";

export const metadata: Metadata = {
  title: "盘中盯单 · 复盘工作台",
  description: "盘中盯单：涨停板块推送与自选个股监控，买盘强弱、相对板块、资金净流入、信号灯",
};

export default function Page() {
  return <WatchlistMonitorPage />;
}
