import { readFileSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import SeatScopeDrawer, {
  SeatScopeWindowNote,
  seatTrackWriteMessage,
} from "@/components/market-heat/seats/SeatScopeDrawer";
import TrackedSeatsStrip from "@/components/market-heat/seats/TrackedSeatsStrip";
import {
  addTrackedSeat,
  getSeatProfile,
  getSeatSearch,
  getStockSeats,
  getTrackedSeats,
  removeTrackedSeat,
} from "@/lib/api";
import { invalidate } from "@/lib/cache";
import type { SeatScopeWindow, TrackedSeatItem } from "@/types";

/* 席位显微镜（10-01-seat-scope）：抽屉闭环、窗口显性标注、403 只读态、
 * chips 角标、合力徽标、零渲染期读钟、api 路径。
 * 项目测试惯例（node 环境无 jsdom）：渲染走 renderToStaticMarkup +
 * props 驱动；交互闭环用源码接线锁；api 走 stubbed fetch。 */

const drawerSource = readFileSync(
  new URL("../components/market-heat/seats/SeatScopeDrawer.tsx", import.meta.url),
  "utf8",
);
const stripSource = readFileSync(
  new URL("../components/market-heat/seats/TrackedSeatsStrip.tsx", import.meta.url),
  "utf8",
);
const hookSource = readFileSync(
  new URL("../components/market-heat/seats/useTrackedSeats.ts", import.meta.url),
  "utf8",
);
const panelSource = readFileSync(
  new URL("../components/market-heat/seats/HotMoneyPanel.tsx", import.meta.url),
  "utf8",
);
const apiSource = readFileSync(
  new URL("../lib/api.ts", import.meta.url),
  "utf8",
);

function windowBlock(overrides: Partial<SeatScopeWindow> = {}): SeatScopeWindow {
  return {
    requested_days: 120,
    available_sessions: 120,
    from_date: "2026-04-01",
    to_date: "2026-10-01",
    capped_by_data: false,
    note: null,
    ...overrides,
  };
}

// ---------------- 窗口显性标注（capped_by_data 不隐瞒） ----------------

describe("席位显微镜 · 窗口显性标注", () => {
  it("库内不足请求窗口：is-capped + note 原文透出", () => {
    const html = renderToStaticMarkup(createElement(SeatScopeWindowNote, {
      window: windowBlock({
        requested_days: 120,
        available_sessions: 6,
        from_date: "2026-09-01",
        to_date: "2026-09-08",
        capped_by_data: true,
        note: "库内仅6个交易日（2026-09-01~2026-09-08），不足请求窗口120交易日",
      }),
    }));
    expect(html).toContain("seat-scope-window is-capped");
    expect(html).toContain("窗口 6/120 交易日 · 09-01~09-08");
    expect(html).toContain("库内仅6个交易日（2026-09-01~2026-09-08），不足请求窗口120交易日");
  });

  it("满窗：不渲染 capped 样式与告警文案", () => {
    const html = renderToStaticMarkup(createElement(SeatScopeWindowNote, {
      window: windowBlock(),
    }));
    expect(html).toContain("窗口 120/120 交易日");
    expect(html).not.toContain("is-capped");
    expect(html).not.toContain("<em");
  });

  it("库内无采集日：显「无采集日」而非伪零", () => {
    const html = renderToStaticMarkup(createElement(SeatScopeWindowNote, {
      window: windowBlock({
        available_sessions: 0,
        from_date: null,
        to_date: null,
        capped_by_data: true,
        note: "库内暂无龙虎榜采集日",
      }),
    }));
    expect(html).toContain("窗口 0/120 交易日 · 无采集日");
    expect(html).toContain("库内暂无龙虎榜采集日");
  });
});

// ---------------- 403 只读态（iPad 场景，/watch 同款语义） ----------------

describe("席位显微镜 · 写闸 403 只读态", () => {
  it("403 → Mac 本机限定 + iPad 只读提示，附后端拒绝原因", () => {
    expect(seatTrackWriteMessage({ status: 403, message: "不允许的本地写入来源" }))
      .toBe("加入/移出跟踪仅限 Mac 本机，iPad 只读浏览（不允许的本地写入来源）");
  });

  it("非 403 错误原样透出；无错误为空串", () => {
    expect(seatTrackWriteMessage({ status: 500, message: "加入跟踪席位失败，请稍后重试" }))
      .toBe("加入跟踪席位失败，请稍后重试");
    expect(seatTrackWriteMessage(null)).toBe("");
  });

  it("抽屉 403 渲染 is-readonly 样式（源码接线锁）", () => {
    expect(drawerSource).toContain('writeError.status === 403 ? "is-readonly" : "is-err"');
    expect(drawerSource).toContain("仅限 Mac 本机，iPad 只读浏览");
  });
});

// ---------------- 跟踪席位 chips ----------------

describe("席位显微镜 · 跟踪席位 chips", () => {
  const seats: TrackedSeatItem[] = [
    { name: "开源证券西安太华路", note: "", added_at: "2026-10-01 09:00:00", recent_record_count: 3, latest_trade_date: "2026-09-30", recent_net_yi: 1.2 },
    { name: "东方财富拉萨团结路第二", note: "", added_at: "2026-10-01 09:01:00", recent_record_count: 0, latest_trade_date: null, recent_net_yi: 0 },
  ];

  function renderStrip(props: Partial<Parameters<typeof TrackedSeatsStrip>[0]> = {}) {
    return renderToStaticMarkup(createElement(TrackedSeatsStrip, {
      seats, loading: false, error: "",
      onOpenSeat: () => undefined,
      ...props,
    }));
  }

  it("近5交易日有动向的席位带数字角标，无动向不带", () => {
    const html = renderStrip();
    expect(html).toContain("开源证券西安太华路");
    expect(html).toContain('<i class="tracked-seat-chip-badge">3</i>');
    expect(html).toContain("东方财富拉萨团结路第二");
    // 0 动向席位只有名字，没有第二个角标
    expect((html.match(/tracked-seat-chip-badge/g) || []).length).toBe(1);
  });

  it("空态显性提示「未跟踪席位」", () => {
    const html = renderStrip({ seats: [] });
    expect(html).toContain("未跟踪席位");
    expect(html).not.toContain("tracked-seat-chip-name");
  });

  it("读取中/失败态（失败带 role=alert）", () => {
    expect(renderStrip({ seats: [], loading: true })).toContain("读取中");
    const failed = renderStrip({ seats: [], loading: false, error: "跟踪席位速览暂时不可用" });
    expect(failed).toContain("跟踪席位速览暂时不可用");
    expect(failed).toContain('role="alert"');
  });
});

// ---------------- 抽屉首帧（静态渲染：占位态无烧钟） ----------------

describe("席位显微镜 · 抽屉首帧", () => {
  it("搜索起步：占位提示 + 窗口档位，不渲染任何候选/档案数据", () => {
    const html = renderToStaticMarkup(createElement(SeatScopeDrawer, {
      focusSeat: null, onClose: () => undefined, onTrackedChange: () => undefined,
    }));
    expect(html).toContain('aria-label="席位显微镜"');
    expect(html).toContain("seat-scope-search-input");
    expect(html).toContain("输入至少2个字符开始模糊匹配");
    expect(html).not.toContain("seat-scope-candidate");
    expect(html).not.toContain("seat-scope-stat");
    for (const preset of ["30日", "60日", "120日", "365日"]) {
      expect(html).toContain(`>${preset}</button>`);
    }
  });

  it("chip 定位起步：直接进档案视图的加载占位", () => {
    const html = renderToStaticMarkup(createElement(SeatScopeDrawer, {
      focusSeat: "开源证券股份有限公司西安太华路证券营业部",
      onClose: () => undefined,
      onTrackedChange: () => undefined,
    }));
    expect(html).toContain("正在读取席位档案…");
    expect(html).not.toContain("seat-scope-search-input");
  });
});

// ---------------- 闭环状态机（源码接线锁：node 环境无 jsdom） ----------------

describe("席位显微镜 · 抽屉闭环接线", () => {
  it("搜索候选点击 → 档案视图；档案动向个股点击 → 个股反查视图", () => {
    expect(drawerSource).toContain("onClick={() => openSeatProfile(candidate.seat)}");
    expect(drawerSource).toContain('setProfileSeat(seat);');
    expect(drawerSource).toContain('setView("profile");');
    expect(drawerSource).toContain("onOpenStock={openStockSeats}");
    expect(drawerSource).toContain('setView("stock");');
    // 返回搜索逐层退出（Esc 同款语义）
    expect(drawerSource).toContain('if (view !== "search") setView("search");');
  });

  it("跟踪按钮状态机：按 profile.tracked 翻转，移除走 tracked_name（归因别名不断环），写后重拉档案 + 通知父级刷新 chips", () => {
    expect(drawerSource).toContain('profile.tracked ? "移出跟踪" : "＋加入跟踪"');
    expect(drawerSource).toContain("if (profile.tracked) {");
    expect(drawerSource).toContain("await removeTrackedSeat(profile.tracked_name || profile.seat);");
    expect(drawerSource).toContain("await addTrackedSeat(profile.seat);");
    expect(drawerSource).toContain("onTrackedChange();");
    expect(drawerSource).toContain("const fresh = await getSeatProfile(profile.seat, days);");
  });

  it("个股反查：跟踪席位高亮 + 同票同日 ≥2 跟踪买方标「合力」徽标（含参与席位）", () => {
    expect(drawerSource).toContain('${activity.tracked ? "is-tracked" : ""}');
    expect(drawerSource).toContain("seat-scope-synergy");
    expect(drawerSource).toContain("合力 · {day.synergy_seats.length}席位");
    expect(drawerSource).toContain("同票同日 ≥2 个跟踪席位净买：${day.synergy_seats.join(\"、\")}");
  });

  it("动向列表：买卖排位（买几/卖几）、T+1 红涨绿跌、待出占位", () => {
    expect(drawerSource).toContain("买${activity.buy_rank}");
    expect(drawerSource).toContain("卖${activity.sell_rank}");
    expect(drawerSource).toContain("T+1 待出");
    expect(drawerSource).toContain('activity.t1_pct != null ? `T+1 ${signed(activity.t1_pct, 1)}` : "T+1 待出"');
    expect(drawerSource).toContain('activity.net_yi > 0 ? "text-up" : activity.net_yi < 0 ? "text-down" : ""');
  });

  it("龙虎榜卡接线：顶部 chips 条 + 席位显微镜入口 + 抽屉写入回调刷新 chips", () => {
    expect(panelSource).toContain("<TrackedSeatsStrip");
    expect(panelSource).toContain("<SeatScopeDrawer");
    expect(panelSource).toContain("席位显微镜");
    expect(panelSource).toContain('onClick={() => openSeatScope(null)}');
    expect(panelSource).toContain("onTrackedChange={trackedSeats.refresh}");
    expect(panelSource).toContain('onOpenSeat={openSeatScope}');
  });
});

// ---------------- 零渲染期读钟（静态预渲染纪律） ----------------

describe("席位显微镜 · 渲染纪律", () => {
  it("抽屉/chips/hook 源码零读钟零读 URL（日期一律来自响应数据）", () => {
    for (const source of [drawerSource, stripSource, hookSource]) {
      expect(source).not.toContain("dayjs");
      expect(source).not.toContain("new Date");
      expect(source).not.toContain("Date.now");
      expect(source).not.toContain("window.location");
    }
  });
});

// ---------------- API 路径、写标记头、403 透传、写后缓存作废 ----------------

describe("席位显微镜 · api 封装", () => {
  afterEach(() => {
    // 模块级共享缓存跨测试残留：写闸/缓存类用例各自从干净缓存起步
    invalidate("");
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  function okFetch(body: unknown, status = 200) {
    return {
      ok: status >= 200 && status < 300,
      status,
      statusText: "",
      json: () => Promise.resolve(body),
    };
  }

  it("五组路径贴后端路由（/api/stocks 前缀，q/days/recent_days 参数）", async () => {
    vi.stubGlobal("window", { setTimeout, clearTimeout });
    const calls: Array<[string, RequestInit | undefined]> = [];
    vi.stubGlobal("fetch", vi.fn((url: string, init?: RequestInit) => {
      calls.push([url, init]);
      return Promise.resolve(okFetch({}));
    }));

    await getSeatSearch("太华路", 120);
    await getSeatProfile("开源证券西安太华路", 60);
    await getStockSeats("600100", 365);
    await getTrackedSeats(5);

    const urls = calls.map(([url]) => url);
    expect(urls).toHaveLength(4);
    expect(urls[0]).toContain("/api/stocks/hot-money/seats?q=%E5%A4%AA%E5%8D%8E%E8%B7%AF&days=120");
    expect(urls[1]).toContain("/api/stocks/hot-money/seats/profile?seat=");
    expect(urls[1]).toContain("&days=60");
    expect(urls[2]).toContain("/api/stocks/hot-money/stocks/600100/seats?days=365");
    expect(urls[3]).toContain("/api/stocks/hot-money/tracked-seats?recent_days=5");
  });

  it("搜索防抖期内同参合并为一次请求；写入后 seat-scope 缓存作废重拉", async () => {
    vi.stubGlobal("window", { setTimeout, clearTimeout });
    const fetchMock = vi.fn((url: string, init?: RequestInit) => {
      if (init?.method === "POST") {
        return Promise.resolve(okFetch({ name: "席位甲", note: "", added_at: "x" }));
      }
      if (url.includes("/tracked-seats?")) return Promise.resolve(okFetch({ seats: [] }));
      if (url.includes("/hot-money/seats?")) {
        return Promise.resolve(okFetch({ q: "太华路", candidates: [], truncated: false }));
      }
      return Promise.resolve(okFetch({ name: "席位甲", note: "", added_at: "x" }));
    });
    vi.stubGlobal("fetch", fetchMock);

    await getSeatSearch("太华路");
    await getSeatSearch("太华路"); // 30s TTL 内命中缓存
    expect(fetchMock).toHaveBeenCalledTimes(1);

    await addTrackedSeat("席位甲"); // 写入作废 seat-scope: 前缀
    expect(fetchMock).toHaveBeenCalledTimes(2);
    const writeInit = fetchMock.mock.calls[1][1] as RequestInit;
    expect(writeInit?.method).toBe("POST");
    expect(new Headers(writeInit?.headers).get("X-Stock-Review-Client")).toBe("decision-workbench");
    expect(writeInit?.body).toBe(JSON.stringify({ name: "席位甲", note: "" }));

    await getSeatSearch("太华路"); // 缓存已作废 → 重新发起
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("移出跟踪走 DELETE + query 传参（席位名含路径分隔字符）", async () => {
    vi.stubGlobal("window", { setTimeout, clearTimeout });
    const fetchMock = vi.fn(() => Promise.resolve(okFetch({ ok: true, name: "席位甲" })));
    vi.stubGlobal("fetch", fetchMock);

    await removeTrackedSeat("席位甲");
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(init?.method).toBe("DELETE");
    expect(url).toContain("/api/stocks/hot-money/tracked-seats?seat=");
    expect(new Headers(init?.headers).get("X-Stock-Review-Client")).toBe("decision-workbench");
  });

  it("写闸 403：后端 detail 透出且错误携带 status（供只读态判定）", async () => {
    vi.stubGlobal("window", { setTimeout, clearTimeout });
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(okFetch({ detail: "远程访问只读" }, 403))));

    const error = await addTrackedSeat("席位甲").catch((writeError: Error & { status?: number }) => writeError);
    expect(error).toBeInstanceOf(Error);
    expect((error as Error & { status?: number }).status).toBe(403);
    expect((error as Error).message).toBe("远程访问只读");
  });

  it("api 源码：写操作统一带本地写标记头；读路径零上游外呼（只打 /api/stocks）", () => {
    expect(apiSource).toContain("...LOCAL_WRITE_HEADERS");
    expect(apiSource).toContain("/api/stocks/hot-money/seats?");
    expect(apiSource).toContain("/api/stocks/hot-money/seats/profile?");
    expect(apiSource).toContain("/api/stocks/hot-money/stocks/");
    expect(apiSource).toContain("/api/stocks/hot-money/tracked-seats");
    expect(apiSource).toContain('invalidate("seat-scope:")');
  });
});
