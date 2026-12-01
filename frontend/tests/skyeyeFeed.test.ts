import { readFileSync } from "node:fs";
import { createElement } from "react";
import {
  act,
  create,
  type ReactTestInstance,
  type ReactTestRenderer,
} from "react-test-renderer";
import { afterEach, describe, expect, it, vi } from "vitest";
import SkyeyeFeedPanel, {
  SKYEYE_KINDS,
  SKYEYE_KIND_LABELS,
  filterSkyeyeEvents,
  skyeyeCoverageText,
  skyeyeEventSubline,
  skyeyePillClass,
  skyeyePillLabel,
} from "@/components/intraday/SkyeyeFeedPanel";
import { getSkyeyeFeed } from "@/lib/api";
import type { SkyeyeEvent, SkyeyeFeedResponse, SkyeyeKind, SkyeyeKindCoverage } from "@/types";

/* 天眼流（02 天眼流，2026-10-02）：全市场异动事件时间线。渲染走
 * react-test-renderer（面板自取数，mock getSkyeyeFeed + 轮询钩子），
 * pill 必带文字、缺档显性置灰带原因、降级同构不渲染空流冒充、
 * 零渲染期读钟（组件不读时钟，date 由父级挂载后落定）。 */

vi.mock("@/lib/api", () => ({
  getSkyeyeFeed: vi.fn(),
}));
vi.mock("@/components/useIntradayMinutePolling", () => ({
  useIntradayMinutePolling: () => {},
}));

const RETENTION_LABEL = "超出本地保留窗（滚动清理已蒸发）";
const MISSING_LABEL = "该日无档（未采集/非交易日/抓取失败）";

function coverage(kind: SkyeyeKind, overrides: Partial<SkyeyeKindCoverage> = {}): SkyeyeKindCoverage {
  return {
    kind,
    label: SKYEYE_KIND_LABELS[kind],
    available: true,
    buckets: 48,
    reason: null,
    reason_label: null,
    note: null,
    source: "market_limit_snapshots",
    ...overrides,
  };
}

/** 正常日：六类全可用（竞价行 09:25 一次、推票台账 1 行），事件时间倒序 */
const fullResponse: SkyeyeFeedResponse = {
  date: "2026-10-02",
  requested_date: "2026-10-02",
  kinds: [...SKYEYE_KINDS],
  events: [
    {
      ts: "2026-10-02 10:42", time: "10:42", kind: "push", kind_label: "推票首见",
      direction: null, code: "600111", name: "推票甲", sector: "国防军工",
      summary: "推票首见 · 国防军工",
      detail: { board_code: "BK1", last_seen: "2026-10-02 14:50" },
    },
    {
      ts: "2026-10-02 10:35", time: "10:35", kind: "sector", kind_label: "板块异动",
      direction: null, code: "", name: "", sector: "电子",
      summary: "电子 接力成立：新增2家（存量3家后接力，共5家）",
      detail: {
        board: "电子", action: "relay", prev_count: 3, new_count: 2, total_count: 5,
        new_stocks: [{ code: "600104.SH", name: "丁股" }, { code: "600105.SH", name: "戊股" }],
      },
    },
    {
      ts: "2026-10-02 10:30", time: "10:30", kind: "broken", kind_label: "炸板",
      direction: "up", code: "600102.SH", name: "乙股", sector: "通信",
      summary: "炸板 · 在板45分钟 · 通信",
      detail: { sealed_minutes: 45, last_seal_yi: 3.2, limit_time: "09:45" },
    },
    {
      ts: "2026-10-02 10:20", time: "10:20", kind: "reseal", kind_label: "回封",
      direction: "up", code: "600102.SH", name: "乙股", sector: "通信",
      summary: "回封 · 首板 · 炸板10分钟后回封 · 封单1.80亿",
      detail: { streak: 1, seal_yi: 1.8, reseal_minutes: 10, broken_time: "10:10" },
    },
    {
      ts: "2026-10-02 10:05", time: "10:05", kind: "limit", kind_label: "新涨跌停",
      direction: "down", code: "600200.SH", name: "己股", sector: "煤炭开采",
      summary: "跌停 · 煤炭开采",
      detail: { streak: null, seal_yi: 0.8, first_bucket: false },
    },
    {
      ts: "2026-10-02 09:31", time: "09:31", kind: "limit", kind_label: "新涨跌停",
      direction: "up", code: "600100.SH", name: "甲股", sector: "通信",
      summary: "3连板 · 封单2.10亿 · 通信",
      detail: { streak: 3, seal_yi: 2.1, first_bucket: false },
    },
    {
      ts: "2026-10-02 09:25", time: "09:25", kind: "auction", kind_label: "竞价抢筹",
      direction: null, code: "", name: "", sector: null,
      summary: "竞价抢筹Top3 · 合计2.50亿 · 领投抢筹一1.20亿(+5.0%)",
      detail: {
        items: [
          { code: "600101.SH", name: "抢筹一", industry: "通信", amount_yi: 1.2, pct_chg: 5.0 },
          { code: "600107.SH", name: "抢筹二", industry: "医药生物", amount_yi: 0.8, pct_chg: 3.0 },
          { code: "600108.SH", name: "抢筹三", industry: "有色金属", amount_yi: 0.5, pct_chg: 1.0 },
        ],
        candidate_count: 7, min_amount_yi: 0.5, top_n: 10,
      },
    },
  ],
  counts: { auction: 1, limit: 2, broken: 1, reseal: 1, sector: 1, push: 1 },
  kinds_coverage: {
    auction: coverage("auction", { available: true, buckets: 1, source: "market_sector_snapshots:thsdk_auction_wencai" }),
    limit: coverage("limit"),
    broken: coverage("broken"),
    reseal: coverage("reseal"),
    sector: coverage("sector"),
    push: coverage("push", { available: true, buckets: 1, source: "watch_push_ledger" }),
  },
  coverage: {
    source: [
      "market_limit_snapshots(三池5分钟桶)",
      "market_sector_snapshots(thsdk竞价行)",
      "watch_push_ledger(推票台账)",
    ],
    source_note: "事件全部由本地表推导，零上游采集",
    retention: { limit_snapshots_keep_trade_dates: 60, sector_snapshots_keep_trade_dates: 180 },
  },
  degraded: null,
  generated_at: "2026-10-02T15:00:00+08:00",
};

/** 部分缺档日：竞价行超保留窗（无 auction 事件），其余可用——真实回放
 *  180 日外场景（三池桶 60 日窗内）的忠实形态 */
const gapResponse: SkyeyeFeedResponse = {
  ...fullResponse,
  events: fullResponse.events.filter((event) => event.kind !== "auction"),
  counts: { ...fullResponse.counts, auction: 0 },
  kinds_coverage: {
    ...fullResponse.kinds_coverage,
    auction: coverage("auction", {
      available: false, buckets: 0, reason: "out_of_retention", reason_label: RETENTION_LABEL,
      source: "market_sector_snapshots:thsdk_auction_wencai",
    }),
  },
};

/** 整体降级日：全部 kind 不可用——与完整 payload 同构（degraded parity） */
const degradedResponse: SkyeyeFeedResponse = {
  date: "2026-04-10",
  requested_date: "2026-04-10",
  kinds: [...SKYEYE_KINDS],
  events: [],
  counts: { auction: 0, limit: 0, broken: 0, reseal: 0, sector: 0, push: 0 },
  kinds_coverage: {
    auction: coverage("auction", { available: false, reason: "out_of_retention", reason_label: RETENTION_LABEL }),
    limit: coverage("limit", { available: false, reason: "out_of_retention", reason_label: RETENTION_LABEL }),
    broken: coverage("broken", { available: false, reason: "out_of_retention", reason_label: RETENTION_LABEL }),
    reseal: coverage("reseal", { available: false, reason: "out_of_retention", reason_label: RETENTION_LABEL }),
    sector: coverage("sector", {
      available: false, reason: "missing", reason_label: MISSING_LABEL,
      note: "当日无竞价行，板块归属缺失（涨停家数无法按行业聚合）",
    }),
    push: coverage("push", { available: false, reason: "missing", reason_label: MISSING_LABEL }),
  },
  coverage: { ...fullResponse.coverage },
  degraded: {
    reason: "limit:out_of_retention",
    reasons: [
      "limit:out_of_retention", "broken:out_of_retention", "reseal:out_of_retention",
      "auction:out_of_retention", "sector:missing", "push:missing",
    ],
    note: "全部事件源当日无档（详见 kinds_coverage 各项原因），不伪造事件",
  },
  generated_at: "2026-10-02T18:00:00+08:00",
};

/* ---------------- 渲染基建（react-test-renderer，api/轮询已 mock） ---------------- */

let renderer: ReactTestRenderer | null = null;

afterEach(async () => {
  if (renderer) await act(async () => renderer!.unmount());
  renderer = null;
  vi.clearAllMocks();
});

async function mount(response: SkyeyeFeedResponse | Promise<never> | null) {
  const mocked = vi.mocked(getSkyeyeFeed);
  if (response) mocked.mockResolvedValue(response as SkyeyeFeedResponse);
  await act(async () => {
    renderer = create(createElement(SkyeyeFeedPanel, {
      date: "2026-10-02",
      todayIsTradingDay: true,
      onPickStock: () => {},
    }));
  });
  return renderer;
}

function textOf(node: ReactTestInstance | string): string {
  return typeof node === "string" ? node : node.children.map(textOf).join("");
}

function html(): string {
  return renderer ? JSON.stringify(renderer.toJSON()) : "";
}

function rows(): ReactTestInstance[] {
  return renderer!.root.findAll((node) =>
    typeof node.props.className === "string"
    && node.props.className.split(" ").includes("skyeye-row"));
}

function pills(): ReactTestInstance[] {
  return renderer!.root.findAll((node) =>
    node.type === "span"
    && typeof node.props.className === "string"
    && node.props.className.startsWith("skyeye-pill "));
}

function chips(): ReactTestInstance[] {
  return renderer!.root.findAll((node) =>
    node.type === "button"
    && typeof node.props.className === "string"
    && node.props.className.split(" ").includes("skyeye-chip"));
}

function chipByLabel(label: string): ReactTestInstance {
  const found = chips().find((chip) => textOf(chip).startsWith(label));
  if (!found) throw new Error(`chip not found: ${label}`);
  return found;
}

/* ---------------- 正常渲染 ---------------- */

describe("天眼流面板 · 正常渲染", () => {
  it("筛选 chips：全部 + 六类，counts 徽标为当日全 kind 计数", async () => {
    await mount(fullResponse);
    const labels = chips().map(textOf);
    expect(labels[0]).toBe("全部7");
    expect(labels.slice(1)).toEqual([
      "竞价抢筹1", "新涨跌停2", "炸板1", "回封1", "板块异动1", "推票首见1",
    ]);
  });

  it("事件流时间倒序，行含 时刻/pill文字/名称/摘要", async () => {
    await mount(fullResponse);
    expect(rows()).toHaveLength(7);
    const htmlText = html();
    expect(htmlText.indexOf("10:42")).toBeLessThan(htmlText.indexOf("10:35"));
    expect(htmlText.indexOf("10:05")).toBeLessThan(htmlText.indexOf("09:31"));
    expect(htmlText.indexOf("09:31")).toBeLessThan(htmlText.indexOf("09:25"));
    // pill 必带文字（颜色只是辅助编码，不单独承载语义）
    const pillTexts = pills().map(textOf);
    for (const word of ["竞价抢筹", "新涨跌停", "跌停", "炸板", "回封", "板块异动", "推票首见"]) {
      expect(pillTexts).toContain(word);
    }
    expect(htmlText).toContain("3连板 · 封单2.10亿 · 通信");
    expect(htmlText).toContain("炸板 · 在板45分钟 · 通信");
    expect(htmlText).toContain("电子 接力成立：新增2家（存量3家后接力，共5家）");
  });

  it("limit 红涨绿跌按 direction：up=limit-up 类、down=limit-down 类且 pill 文字「跌停」", async () => {
    await mount(fullResponse);
    const byClass = (cls: string) => pills().find((pill) => pill.props.className === cls);
    expect(byClass("skyeye-pill skyeye-pill-limit-up")).toBeTruthy();
    const downPill = byClass("skyeye-pill skyeye-pill-limit-down");
    // 跌停事件文字与方向一致（绿=--down 系，pill 文字锚定语义）
    expect(downPill).toBeTruthy();
    expect(textOf(downPill!)).toBe("跌停");
  });

  it("detail 关键字段融进次要行：竞价明细/首次封板时刻/回封炸板时刻/板块新进名单/台账板块码", async () => {
    await mount(fullResponse);
    const htmlText = html();
    expect(htmlText).toContain("抢筹一 1.20亿+5.0% · 抢筹二 0.80亿+3.0% · 抢筹三 0.50亿+1.0%");
    expect(htmlText).toContain("首次封板 09:45");
    expect(htmlText).toContain("本轮炸板 10:10");
    expect(htmlText).toContain("新进：丁股、戊股");
    expect(htmlText).toContain("板块码 BK1");
  });

  it("kinds_coverage 小字条：可用桶数（桶/行按 kind 口径）显性透出", async () => {
    await mount(fullResponse);
    const htmlText = html();
    expect(htmlText).toContain("新涨跌停 48桶");
    expect(htmlText).toContain("炸板 48桶");
    expect(htmlText).toContain("板块异动 48桶");
    expect(htmlText).toContain("推票首见 1行");
    // auction 单发事件不带桶数（buckets=1 无信息量）
    expect(htmlText).toContain("竞价抢筹 · ");
  });

  it("个股事件行可点（PickableStockName 深链），板块/竞价聚合行不可点", async () => {
    await mount(fullResponse);
    const clickable = rows().filter((row) =>
      row.props.className.split(" ").includes("is-clickable"));
    // push/limit×2/broken/reseal = 5 个个股行；sector/auction 无 code 不可点
    expect(clickable).toHaveLength(5);
    const names = renderer!.root.findAll((node) =>
      node.type === "button"
      && typeof node.props.className === "string"
      && node.props.className.split(" ").includes("skyeye-row-name"));
    expect(names).toHaveLength(5);
    // 深链 title 带六位码（ts_code 600102.SH → 600102；台账码 600111 原样）
    expect(names.map((node) => node.props.title)).toContain("推票甲（600111）· 点击进个股复盘");
    expect(names.map((node) => node.props.title)).toContain("乙股（600102）· 点击进个股复盘");
  });
});

/* ---------------- 类型筛选交互 ---------------- */

describe("天眼流面板 · 类型筛选交互", () => {
  it("点击类型 chip 只留该类事件，点全部恢复；切换即本地过滤零新请求", async () => {
    await mount(fullResponse);
    expect(rows()).toHaveLength(7);

    await act(async () => { chipByLabel("炸板").props.onClick(); });
    expect(rows()).toHaveLength(1);
    expect(textOf(rows()[0])).toContain("乙股");
    expect(textOf(rows()[0])).toContain("在板45分钟");
    expect(chipByLabel("炸板").props["aria-pressed"]).toBe(true);

    await act(async () => { chipByLabel("全部").props.onClick(); });
    expect(rows()).toHaveLength(7);
    expect(chipByLabel("全部").props["aria-pressed"]).toBe(true);
    // 本地过滤：一次数据获取覆盖全部筛选切换
    expect(vi.mocked(getSkyeyeFeed)).toHaveBeenCalledTimes(1);
  });

  it("请求参数：按页面 date 拉取（不读时钟）", async () => {
    await mount(fullResponse);
    expect(vi.mocked(getSkyeyeFeed)).toHaveBeenCalledWith("2026-10-02");
  });
});

/* ---------------- 缺档与降级 ---------------- */

describe("天眼流面板 · 缺档与降级态", () => {
  it("缺档类型 chip 置灰带原因 title，coverage 条显性标注，不渲染空流冒充", async () => {
    await mount(gapResponse);
    const chip = chipByLabel("竞价抢筹");
    expect(chip.props.className.split(" ")).toContain("is-unavailable");
    expect(chip.props.title).toContain(RETENTION_LABEL);
    const htmlText = html();
    expect(htmlText).toContain(`竞价抢筹缺档：${RETENTION_LABEL}`);
    // 缺档不冒充：无 auction 事件行
    expect(htmlText).not.toContain("竞价抢筹Top3");
  });

  it("筛选到缺档类型：显示缺档原因而非空列表", async () => {
    await mount(gapResponse);
    await act(async () => { chipByLabel("竞价抢筹").props.onClick(); });
    const htmlText = html();
    expect(htmlText).toContain(RETENTION_LABEL);
    expect(rows()).toHaveLength(0);
  });

  it("整体降级（degraded parity）：降级原因+各 kind 缺档显性，chips/coverage 同构渲染，无事件行", async () => {
    await mount(degradedResponse);
    const htmlText = html();
    expect(htmlText).toContain("天眼流降级：该日全部事件源无档");
    // reasons 按 kind 翻译成中文标签，不裸吐 "limit:out_of_retention"
    expect(htmlText).toContain("新涨跌停：超出本地保留窗");
    expect(htmlText).toContain("推票首见：该日无档");
    expect(rows()).toHaveLength(0);
    // 同构：chips 与 coverage 照常渲染（counts 全 0 置灰）
    expect(chips()).toHaveLength(7);
    expect(chipByLabel("竞价抢筹").props.className.split(" ")).toContain("is-unavailable");
    expect(htmlText).toContain(`板块异动缺档：${MISSING_LABEL}`);
  });

  it("加载中占位与请求失败提示，不伪造空成功", async () => {
    vi.mocked(getSkyeyeFeed).mockReturnValue(new Promise(() => {}));
    await act(async () => {
      renderer = create(createElement(SkyeyeFeedPanel, { date: "2026-10-02" }));
    });
    expect(html()).toContain("正在读取天眼流");
    expect(rows()).toHaveLength(0);

    vi.mocked(getSkyeyeFeed).mockReset();
    vi.mocked(getSkyeyeFeed).mockRejectedValue(new Error("接口超时"));
    await act(async () => {
      renderer = create(createElement(SkyeyeFeedPanel, { date: "2026-10-02" }));
    });
    expect(html()).toContain("接口超时");
    expect(rows()).toHaveLength(0);
  });

  it("date 为空（挂载未落定）不发请求", async () => {
    vi.mocked(getSkyeyeFeed).mockReturnValue(new Promise(() => {}));
    await act(async () => {
      renderer = create(createElement(SkyeyeFeedPanel, { date: "" }));
    });
    expect(vi.mocked(getSkyeyeFeed)).not.toHaveBeenCalled();
  });
});

/* ---------------- 纯函数口径 ---------------- */

describe("天眼流 · 纯函数口径", () => {
  it("skyeyePillLabel：limit+down 用「跌停」，其余用 kind_label（pill 必带文字）", () => {
    const base = { kind_label: "新涨跌停" } as Pick<SkyeyeEvent, "kind" | "kind_label" | "direction">;
    expect(skyeyePillLabel({ ...base, kind: "limit", direction: "down" })).toBe("跌停");
    expect(skyeyePillLabel({ ...base, kind: "limit", direction: "up" })).toBe("新涨跌停");
    expect(skyeyePillLabel({ kind: "broken", kind_label: "炸板", direction: "up" })).toBe("炸板");
    // kind_label 缺失兜底本地标签
    expect(skyeyePillLabel({ kind: "push", kind_label: "", direction: null })).toBe("推票首见");
  });

  it("skyeyePillClass：六类配色映射 + limit 按方向分裂", () => {
    const of = (kind: SkyeyeKind, direction: "up" | "down" | null) =>
      skyeyePillClass({ kind, direction });
    expect(of("auction", null)).toBe("skyeye-pill skyeye-pill-auction");
    expect(of("limit", "up")).toBe("skyeye-pill skyeye-pill-limit-up");
    expect(of("limit", "down")).toBe("skyeye-pill skyeye-pill-limit-down");
    expect(of("broken", "up")).toBe("skyeye-pill skyeye-pill-broken");
    expect(of("reseal", "up")).toBe("skyeye-pill skyeye-pill-reseal");
    expect(of("sector", null)).toBe("skyeye-pill skyeye-pill-sector");
    expect(of("push", null)).toBe("skyeye-pill skyeye-pill-push");
  });

  it("filterSkyeyeEvents：all=全量保序，kind=精确过滤", () => {
    expect(filterSkyeyeEvents(fullResponse.events, "all")).toHaveLength(7);
    const limits = filterSkyeyeEvents(fullResponse.events, "limit");
    expect(limits.map((event) => event.direction)).toEqual(["down", "up"]);
    expect(filterSkyeyeEvents(fullResponse.events, "push")).toHaveLength(1);
  });

  it("skyeyeCoverageText：可用带桶数（push=行、auction 单发不带数），缺档带原因", () => {
    expect(skyeyeCoverageText(coverage("limit", { available: true, buckets: 48 }))).toBe("新涨跌停 48桶");
    expect(skyeyeCoverageText(coverage("push", { available: true, buckets: 12 }))).toBe("推票首见 12行");
    expect(skyeyeCoverageText(coverage("auction", { available: true, buckets: 1 }))).toBe("竞价抢筹");
    expect(skyeyeCoverageText(coverage("auction", {
      available: false, buckets: 0, reason: "out_of_retention", reason_label: RETENTION_LABEL,
    }))).toBe(`竞价抢筹缺档：${RETENTION_LABEL}`);
  });

  it("skyeyeEventSubline：竞价明细 top4+余量、炸/回封时刻、板块新进、板块码；limit 无次要行", () => {
    const pick = (kind: SkyeyeKind) =>
      fullResponse.events.find((event) => event.kind === kind)!;
    expect(skyeyeEventSubline(pick("auction"))).toBe(
      "抢筹一 1.20亿+5.0% · 抢筹二 0.80亿+3.0% · 抢筹三 0.50亿+1.0%",
    );
    expect(skyeyeEventSubline(pick("broken"))).toBe("首次封板 09:45");
    expect(skyeyeEventSubline(pick("reseal"))).toBe("本轮炸板 10:10");
    expect(skyeyeEventSubline(pick("sector"))).toBe("新进：丁股、戊股");
    expect(skyeyeEventSubline(pick("push"))).toBe("板块码 BK1");
    expect(skyeyeEventSubline(pick("limit"))).toBe("");
    // 竞价明细超 4 只折叠为「另 N 只」
    const fiveItems = {
      ...pick("auction"),
      detail: {
        items: [
          { code: "1", name: "一", industry: "", amount_yi: 1, pct_chg: 1 },
          { code: "2", name: "二", industry: "", amount_yi: 1, pct_chg: 1 },
          { code: "3", name: "三", industry: "", amount_yi: 1, pct_chg: 1 },
          { code: "4", name: "四", industry: "", amount_yi: 1, pct_chg: 1 },
          { code: "5", name: "五", industry: "", amount_yi: 1, pct_chg: 1 },
        ],
      },
    } as SkyeyeEvent;
    expect(skyeyeEventSubline(fiveItems)).toContain("另1只");
  });
});

/* ---------------- 接线与渲染纪律（文件锁） ---------------- */

describe("天眼流 · 接线与渲染纪律", () => {
  const read = (p: string) => readFileSync(new URL(p, import.meta.url), "utf8");
  const panel = read("../components/intraday/SkyeyeFeedPanel.tsx");
  const page = read("../components/IntradayRhythmPage.tsx");
  const pickable = read("../components/market-heat/PickableStockName.tsx");
  const api = read("../lib/api.ts");
  const css = read("../app/globals.css");

  it("零渲染期读钟：组件不读 dayjs/Date，日期一律来自 props/响应", () => {
    expect(panel).not.toContain("dayjs");
    expect(panel).not.toContain("new Date");
  });

  it("个股深链走 PickableStockName：6 位码归一（ts_code 与台账 6 位码同口径）", () => {
    expect(panel).toContain('<PickableStockName name={event.name} tsCode={event.code} onPickStock={onPickStock}');
    // 站内唯一深链口径：split(".")[0] 把 600102.SH → 600102，600111 原样
    expect(pickable).toContain("onPickStock(tsCode.split(\".\")[0], name)");
    // 盘中页沿用既有跨页通道（/?view=today&symbol=，2026-10-02 阶段 1 收口
    // useNavigateToReviewStock 客户端导航，URL 形态不变）
    expect(page).toContain("const onPickReviewStock = useNavigateToReviewStock();");
  });

  it("盘中页全览第 6 区块接线（数字键 6 锚点直滚，跟页面刷新节奏）", () => {
    expect(page).toContain(`id={SECTION_ID_OF.skyeye}`);
    expect(page).toContain("<SkyeyeFeedPanel");
    expect(page).toContain("refreshTick={manualTick}");
    expect(page).toContain("onPickStock={onPickReviewStock}");
  });

  it("API 路径与参数名（后端路由为 kinds，非 types）+ 30s 合并缓存", () => {
    expect(api).toContain("/api/stocks/market/skyeye");
    expect(api).toContain('query.set("kinds"');
    expect(api).toContain("`skyeye:${date || \"latest\"}");
  });

  it("样式：pill 配色类与流容器内滚动（max-height+overflow-y）落地", () => {
    for (const cls of [
      "skyeye-pill-auction", "skyeye-pill-limit-up", "skyeye-pill-limit-down",
      "skyeye-pill-broken", "skyeye-pill-reseal", "skyeye-pill-sector", "skyeye-pill-push",
    ]) {
      expect(css).toContain(cls);
    }
    expect(css).toMatch(/\.skyeye-stream\s*\{[^}]*max-height/);
    expect(css).toMatch(/\.skyeye-stream\s*\{[^}]*overflow-y:\s*auto/);
  });
});
