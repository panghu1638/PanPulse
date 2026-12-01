"use client";
/** 数字键直滚区块导航（2026-10-17 从盘中页抽出共享）。
 *
 * 键位 1..N = 传入锚点 id 序（与页内导航 chips 同序）；输入框聚焦不抢键、
 * 修饰键组合不拦截。落点 scrollIntoView 平滑滚动，区块自带 scroll-margin-top
 * 停在吸顶区之下（各页 CSS 已配）。
 */
import { useEffect } from "react";

export function useAnchorNumberKeys(ids: readonly string[]) {
  useEffect(() => {
    if (typeof window === "undefined") return; // SSR/无窗测试环境安全退出
    const handler = (e: KeyboardEvent) => {
      const tag = document.activeElement?.tagName.toLowerCase();
      if (tag === "input" || tag === "textarea" || tag === "select") return;
      if (e.altKey || e.ctrlKey || e.metaKey) return;
      const index = Number(e.key);
      if (!Number.isInteger(index) || index < 1 || index > ids.length) return;
      const el = document.getElementById(ids[index - 1]);
      if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [ids]);
}
