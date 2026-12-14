import { useCallback, useEffect, useState } from "react";

export function navigateToPageAnchor(id: string) {
  if (typeof window === "undefined") return;
  const nextHash = `#${id}`;
  if (window.location.hash !== nextHash) window.history.pushState(null, "", nextHash);
  window.dispatchEvent(new HashChangeEvent("hashchange"));
}

export function useDeferredHashScroll(ready: boolean, supportedIds: readonly string[]) {
  const supportedKey = supportedIds.join("|");
  useEffect(() => {
    if (!ready || typeof window === "undefined") return undefined;
    let cancelled = false;
    let timer = 0;
    const tryScroll = (attempt = 0) => {
      if (cancelled) return;
      const id = decodeURIComponent(window.location.hash.replace(/^#/, ""));
      if (!id || !supportedIds.includes(id)) return;
      const target = document.getElementById(id);
      if (target) {
        window.requestAnimationFrame(() => target.scrollIntoView({ block: "start", behavior: "auto" }));
        // 一次性滚动会落点过早：懒加载区块（表格行/证据面板）在滚动后才
        // 展开变高，把锚点目标往下推出视口。实测三拍校正仍不够——证据链
        // 各面板（龙虎榜/雷达全量证据）要 5~10 秒才陆续展开完，先展开完则
        // 落点正确、后展开完则被推走，同一深链两次结果不同。拉长到六拍
        // 覆盖展开尾巴；用户一旦手动滚动立即停手，不抢方向盘
        let userScrolled = false;
        const stopIfUserScrolls = () => { userScrolled = true; };
        window.addEventListener("wheel", stopIfUserScrolls, { passive: true });
        window.addEventListener("touchmove", stopIfUserScrolls, { passive: true });
        window.addEventListener("keydown", stopIfUserScrolls);
        for (const delay of [400, 1000, 2000, 4000, 7000, 11000]) {
          window.setTimeout(() => {
            if (cancelled || userScrolled) return;
            // 用户已点向别的锚点：让位的校正立即退场，别把页面拽回来
            const current = decodeURIComponent(window.location.hash.replace(/^#/, ""));
            if (current !== id) return;
            document.getElementById(id)?.scrollIntoView({ block: "start", behavior: "auto" });
          }, delay);
        }
        window.setTimeout(() => {
          window.removeEventListener("wheel", stopIfUserScrolls);
          window.removeEventListener("touchmove", stopIfUserScrolls);
          window.removeEventListener("keydown", stopIfUserScrolls);
        }, 11000);
        return;
      }
      // 冷加载时目标区块（判词表格/下钻面板）可能数秒后才渲染进 DOM，
      // 2 秒预算会在它出现前放弃——放宽到 10 秒
      if (attempt < 100) timer = window.setTimeout(() => tryScroll(attempt + 1), 100);
    };
    const onHashChange = () => tryScroll();
    window.addEventListener("hashchange", onHashChange);
    tryScroll();
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
      window.removeEventListener("hashchange", onHashChange);
    };
  }, [ready, supportedKey]); // eslint-disable-line react-hooks/exhaustive-deps
}

export function useNearViewport<T extends Element>(rootMargin = "450px 0px") {
  // 2026-12-09 修复首屏误激活：改用 callback ref 追踪实际挂载节点；
  // 此前首帧 data 为空导致 ref.current === null 时误走 if (!node) setIsNear(true)，
  // 使整个 03 证据区在 0ms 即被强制提前激活（伪懒加载）。
  const [node, setNode] = useState<T | null>(null);
  const [isNear, setIsNear] = useState(false);
  const ref = useCallback((el: T | null) => {
    setNode(el);
  }, []);
  const activate = useCallback(() => setIsNear(true), []);
  useEffect(() => {
    if (isNear) return undefined;
    if (typeof IntersectionObserver === "undefined") {
      setIsNear(true);
      return undefined;
    }
    if (!node) return undefined;
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) {
        setIsNear(true);
        observer.disconnect();
      }
    }, { rootMargin });
    observer.observe(node);
    return () => observer.disconnect();
  }, [isNear, node, rootMargin]);
  return { ref, isNear, activate };
}
