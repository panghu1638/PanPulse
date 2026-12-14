"use client";
/** 数字键直滚区块导航（2026-10-17 从盘中页抽出共享）。
 *
 * 键位 1..N = 传入锚点 id 序（与页内导航 chips 同序）；输入框聚焦不抢键、
 * 修饰键组合不拦截。落点 scrollIntoView 平滑滚动，区块自带 scroll-margin-top
 * 停在吸顶区之下（各页 CSS 已配）。
 *
 * 2026-12-09 瘦身主包：
 * - 可选 onNavigate 让调用方接管导航——返回 true 表示「我已处理」（如 /intraday
 *   精简模式下深钻区块被条件卸载：先展开再滚），hook 不再走默认 scrollIntoView；
 *   返回 false/undefined/未提供则保持原逻辑（总览页与 /watch 行为不变）；
 * - ids / onNavigate 走 ref：keydown 监听只在挂载时绑定一次，调用方每帧新建
 *   数组或内联回调也不再逐帧 removeEventListener/addEventListener（消除每帧重绑）。
 */
import { useEffect, useRef } from "react";

export function useAnchorNumberKeys(
  ids: readonly string[],
  onNavigate?: (id: string, index: number) => boolean | void,
) {
  const idsRef = useRef(ids);
  const onNavigateRef = useRef(onNavigate);
  useEffect(() => {
    idsRef.current = ids;
    onNavigateRef.current = onNavigate;
  });

  useEffect(() => {
    if (typeof window === "undefined") return; // SSR/无窗测试环境安全退出
    const handler = (e: KeyboardEvent) => {
      const tag = document.activeElement?.tagName.toLowerCase();
      if (tag === "input" || tag === "textarea" || tag === "select") return;
      if (e.altKey || e.ctrlKey || e.metaKey) return;
      const index = Number(e.key);
      const currentIds = idsRef.current;
      if (!Number.isInteger(index) || index < 1 || index > currentIds.length) return;
      const id = currentIds[index - 1];
      // 调用方接管导航（返回 true）：不再走默认 getElementById + scrollIntoView
      if (onNavigateRef.current?.(id, index) === true) return;
      const el = document.getElementById(id);
      if (el) {
        el.scrollIntoView({ behavior: "smooth", block: "start" });
      } else {
        // 锚点位于当前未激活的 Tab 内（如 #market-leaders）：派发 hashchange 自动切 Tab 再滚入视口
        const nextHash = `#${id}`;
        if (window.location.hash !== nextHash) window.history.pushState(null, "", nextHash);
        window.dispatchEvent(new HashChangeEvent("hashchange"));
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, []);
}
