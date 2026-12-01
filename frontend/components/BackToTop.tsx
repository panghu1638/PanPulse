"use client";

import { memo, useEffect, useState } from "react";
import { ArrowUp } from "lucide-react";

/**
 * 滚动超过阈值后出现的「回到顶部」浮动按钮（9/5 拍板）。
 * 不传 containerRef = 整页模式（fixed 右下角，监听 window）；
 * 传 containerRef = 容器模式（absolute 在相对定位父级内，监听该滚动容器）。
 * 未超阈值时不渲染，不占任何空间。
 */
function BackToTopInner({
  containerRef,
  threshold = 400,
}: {
  containerRef?: React.RefObject<HTMLElement | null>;
  threshold?: number;
}) {
  const [show, setShow] = useState(false);

  useEffect(() => {
    // SSR/无 DOM 环境守卫（与 useAnchorNumberKeys 同款先例）：react-test-renderer
    // 等无 window 环境下 useEffect 照常执行，直接触 window 会整树炸
    if (typeof window === "undefined") return;
    const container = containerRef?.current ?? null;
    const target: HTMLElement | Window = container ?? window;
    const onScroll = () => {
      const top = container ? container.scrollTop : window.scrollY;
      setShow(top > threshold);
    };
    target.addEventListener("scroll", onScroll, { passive: true });
    onScroll();
    return () => target.removeEventListener("scroll", onScroll);
  }, [containerRef, threshold]);

  if (!show) return null;

  return (
    <button
      type="button"
      aria-label="回到顶部"
      title="回到顶部"
      className={
        containerRef
          ? "absolute right-3 bottom-3 z-50 flex h-8 w-8 items-center justify-center rounded-full border border-teal-200 bg-white text-teal-700 shadow-md transition-colors hover:border-teal-600 hover:bg-teal-600 hover:text-white"
          : "fixed right-6 bottom-7 z-50 flex h-10 w-10 items-center justify-center rounded-full border border-teal-200 bg-white text-teal-700 shadow-lg transition-colors hover:border-teal-600 hover:bg-teal-600 hover:text-white"
      }
      onClick={() => {
        (containerRef?.current ?? window).scrollTo({ top: 0, behavior: "smooth" });
      }}
    >
      <ArrowUp size={containerRef ? 15 : 18} aria-hidden="true" />
    </button>
  );
}

const BackToTop = memo(BackToTopInner);
export default BackToTop;
