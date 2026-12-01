"use client";

import { useEffect, useState } from "react";
import { IS_DEMO_MODE, loadDemoSnapshot, type DemoSnapshotMeta } from "@/lib/demoSnapshot";

const REPO_URL = "https://github.com/panghu1638/PanPulse";

export default function DemoModeBanner() {
  const [meta, setMeta] = useState<DemoSnapshotMeta | null>(null);

  useEffect(() => {
    if (!IS_DEMO_MODE) return;
    let active = true;
    loadDemoSnapshot()
      .then((bundle) => {
        if (active && bundle.meta) setMeta(bundle.meta);
      })
      .catch(() => {
        /* ignore */
      });
    return () => {
      active = false;
    };
  }, []);

  if (!IS_DEMO_MODE) return null;

  return (
    <div
      role="status"
      className="w-full border-b border-amber-500/30 bg-slate-900/95 px-4 py-2 text-xs text-slate-200 backdrop-blur"
    >
      <div className="mx-auto flex max-w-[1440px] flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="inline-flex items-center rounded-full bg-amber-500/20 px-2 py-0.5 font-medium text-amber-300">
            在线只读演示
          </span>
          <span>
            当前加载的是脱敏静态快照
            {meta?.snapshot_date ? `（截面日期 ${meta.snapshot_date}）` : ""}
            ，仅供界面预览与功能体验，不构成任何投资建议。
          </span>
        </div>
        <div className="flex items-center gap-3">
          <a
            href={REPO_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="font-medium text-sky-400 underline-offset-2 hover:text-sky-300 hover:underline"
          >
            GitHub 源码与本地部署 →
          </a>
        </div>
      </div>
    </div>
  );
}
