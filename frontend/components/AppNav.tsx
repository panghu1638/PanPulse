"use client";

/**
 * 全局统一导航（2026-09-30 拍板：八大板块一套导航）。
 *
 * 之前四套各写各的：主页 primary-nav 7 项（缺联动图谱）、盘中节奏页浅色
 * 胶囊 6 项（缺打新底仓/联动图谱）、盯单页 3 项、联动图谱页只有返回链接。
 * 此组件是唯一导航定义处——加板块只改 NAV_ITEMS。
 *
 * 两种落位：
 * - 主页五视图（market/today/screener/dxc/news）是**同页 state 切换**，
 *   用 onNavigate 回调渲染 button（复用 changeAppView：同视图点击平滑
 *   回顶部、today 视图带日期刷新语义）；
 * - 独立路由页（/intraday /watch 及主页跳转）渲染 Link，
 *   跳主页带 /?view=xxx 由主页挂载时落地切视图。
 * 两种外观：dark=主页 app-header 深色条；light=盘中页浅色胶囊。
 */
import Link from "next/link";

export type AppNavView = "market" | "intraday" | "watch" | "today" | "screener" | "hotmoney" | "dxc" | "news";

/** 可从主导航切换的主页视图键：onNavigate 只会收到这些键；
 *  hotmoney 仅保留作战单深钻入口，不进主导航 */
export type AppNavMainView = Extract<AppNavView, "market" | "today" | "screener" | "dxc" | "news">;

const NAV_ITEMS: Array<
  | { key: AppNavMainView; label: string; href: string; mainPageView: true }
  | { key: AppNavView; label: string; href: string; mainPageView: false }
> = [
  { key: "market", label: "盘面总览", href: "/", mainPageView: true },
  { key: "intraday", label: "盘中节奏", href: "/intraday", mainPageView: false },
  { key: "watch", label: "盘中盯单", href: "/watch", mainPageView: false },
  { key: "today", label: "个股复盘", href: "/?view=today", mainPageView: true },
  { key: "screener", label: "选股跟踪", href: "/?view=screener", mainPageView: true },
  { key: "dxc", label: "打新底仓", href: "/?view=dxc", mainPageView: true },
  { key: "news", label: "财经快讯", href: "/?view=news", mainPageView: true },
];

function AppNav({
  active,
  onNavigate,
  variant = "dark",
}: {
  active?: AppNavView;
  /** 主页传入：五视图走 button 回调（同视图点击回顶部等语义保留） */
  onNavigate?: (view: AppNavMainView) => void;
  variant?: "dark" | "light";
}) {
  const onMainPage = typeof onNavigate === "function";
  return (
    <nav className={variant === "dark" ? "primary-nav" : "app-nav-light"} aria-label="主导航">
      {NAV_ITEMS.map(({ key, label, href, mainPageView }) => {
        const isActive = active === key;
        // 主页上：五视图用 button（不换页）；独立路由页仍是 Link 跳转
        if (onMainPage && mainPageView) {
          return (
            <button
              key={key}
              type="button"
              className={isActive ? "active" : ""}
              onClick={() => onNavigate(key)}
            >
              {label}
            </button>
          );
        }
        return (
          <Link
            key={key}
            href={href}
            className={variant === "dark" ? `nav-link${isActive ? " active" : ""}` : isActive ? "active" : ""}
            aria-current={isActive ? "page" : undefined}
          >
            {label}
          </Link>
        );
      })}
    </nav>
  );
}

export default AppNav;
