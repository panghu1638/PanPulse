import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { buildFirstDownMap, buildLastBreakMap, buildRecentEntrants, buildSectorLimitDigest, digestBoardOf } from "@/components/intraday/sectorLimitDigestModel";
import type { MarketLimitStock } from "@/types";

function stock(overrides: Partial<MarketLimitStock> & { ts_code: string }): MarketLimitStock {
  return {
    symbol: overrides.ts_code.split(".")[0],
    name: "样本",
    industry: "测试",
    price: 10,
    pct_chg: 9.98,
    amount_yi: 5,
    turnover_pct: 10,
    sealed_amount_yi: 1,
    streak: 1,
    limit_days: 1,
    limit_count: 1,
    first_limit_time: "09:31",
    last_limit_time: "09:31",
    open_count: 0,
    ...overrides,
  } as MarketLimitStock;
}

describe("digest_board 概念线为纲（2026-11-10 子任务 B）", () => {
  it("有 digest_board 时按其分组：跨行业同线票聚一组，组头带池内挂标数", () => {
    const groups = buildSectorLimitDigest(
      [
        stock({ ts_code: "603286.SH", industry: "汽车零部件", digest_board: "机器人", digest_line_count: 5, first_limit_time: "09:30" }),
        stock({ ts_code: "002611.SZ", industry: "通用设备", digest_board: "机器人", digest_line_count: 5, first_limit_time: "09:30" }),
        stock({ ts_code: "600302.SH", industry: "出版", digest_board: "传媒" }),
        stock({ ts_code: "300133.SZ", industry: "影视院线", digest_board: "传媒" }),
      ],
      "up",
    );
    expect(groups.map((g) => [g.board, g.count])).toEqual([["机器人", 2], ["传媒", 2]]);
    expect(groups[0].poolTagCount).toBe(5);
    expect(groups[1].poolTagCount).toBeUndefined();
  });

  it("无 digest_board（旧档）回退现行行业为纲口径", () => {
    const shell = stock({ ts_code: "600605.SH", industry: "一般零售", board_display: "液冷服务器", concept: "液冷服务器" });
    const real = stock({ ts_code: "002041.SZ", industry: "种植业", board_display: "乡村振兴", concept: "乡村振兴" });
    expect(digestBoardOf(shell, "up")).toBe("液冷服务器");
    expect(digestBoardOf(real, "up")).toBe("种植业");
    expect(digestBoardOf(stock({ ts_code: "1.SZ", industry: "汽车零部件", digest_board: "汽车" }), "broken")).toBe("汽车");
  });
});

describe("buildSectorLimitDigest 分组纯逻辑", () => {
  it("三池统一行业口径：board_display（概念富化）不参与涨停分组", () => {
    const groups = buildSectorLimitDigest(
      [
        stock({ ts_code: "000001.SZ", board_display: "算力概念", industry: "食品" }),
        stock({ ts_code: "000002.SZ", board_display: "算力概念", industry: "饮料" }),
        stock({ ts_code: "000003.SZ", industry: "电网设备" }),
      ],
      "up",
    );
    // 概念名不再偷行业身份：三票各归各行业→单家归并「其他」，chip 内联行业名
    expect(groups.map((group) => group.board)).toEqual(["其他"]);
    expect(groups[0].count).toBe(3);
    expect(groups[0].misc).toBe(true);
  });

  it("泛/壳行业票用概念改判板块动态归组，真行业不被概念偷身份", () => {
    const groups = buildSectorLimitDigest(
      [
        // 汇通能源式：一般零售壳 + 概念改判液冷服务器 → 进液冷组
        stock({ ts_code: "600605.SH", industry: "一般零售", board_display: "液冷服务器", concept: "液冷服务器" }),
        stock({ ts_code: "002837.SZ", industry: "专用设备", board_display: "液冷服务器", concept: "液冷服务器" }),
        // 登海种业式：种植业是真行业 → 概念(乡村振兴)不偷身份
        stock({ ts_code: "002041.SZ", industry: "种植业", board_display: "乡村振兴", concept: "乡村振兴" }),
        // 泛行业但概念富化未到（board_display=industry）→ 回退行业名单家
        stock({ ts_code: "600821.SH", industry: "一般零售", board_display: "一般零售" }),
      ],
      "up",
    );
    const byBoard = Object.fromEntries(groups.map((g) => [g.board, g]));
    expect(byBoard["液冷服务器"].count).toBe(2);
    // 登海种业式真行业孤票：不进「乡村振兴」概念组（不存在该组），单家落「其他」
    expect(byBoard["乡村振兴"]).toBeUndefined();
    expect(byBoard["其他"].stocks.map((s) => s.ts_code)).toEqual(["002041.SZ", "600821.SH"]); // 未富化的零售壳同进其他
  });

  it("强线(≥3家)改判票随线入组，弱线(×2)不偷真行业", () => {
    // 8/25 DeepSeek×4 案：石头科技(小家电)/透景生命(医疗器械)被改判且聚集4家
    // → 随北投/大胜达一起进 DeepSeek概念组，chip 内联真行业
    const groups = buildSectorLimitDigest(
      [
        stock({ ts_code: "3001.SZ", industry: "IT服务", board_display: "DeepSeek概念", concept: "DeepSeek概念", concept_count: 4 }),
        stock({ ts_code: "3002.SZ", industry: "包装印刷", board_display: "DeepSeek概念", concept: "DeepSeek概念", concept_count: 4 }),
        stock({ ts_code: "3003.SZ", industry: "小家电", board_display: "DeepSeek概念", concept: "DeepSeek概念", concept_count: 4 }),
        stock({ ts_code: "3004.SZ", industry: "医疗器械", board_display: "DeepSeek概念", concept: "DeepSeek概念", concept_count: 4 }),
        // 登海种业式弱线：×2 改判不偷种植业
        stock({ ts_code: "3005.SZ", industry: "种植业", board_display: "乡村振兴", concept: "乡村振兴", concept_count: 2 }),
      ],
      "up",
    );
    const byBoard = Object.fromEntries(groups.map((g) => [g.board, g]));
    expect(byBoard["DeepSeek概念"].count).toBe(4);
    expect(byBoard["种植业"]).toBeUndefined(); // 弱线不进概念组
    expect(byBoard["其他"].stocks.map((s) => s.ts_code)).toEqual(["3005.SZ"]);
  });

  it("概念组带池内挂标家数（poolTagCount），行业组不带——门槛口径与组员口径分开", () => {
    // 8/25 乡村振兴案：池内5家挂标，只有身份空闲的2只（行业孤票/壳票）随线，
    // 组头 ×2 与门槛「池内≥3家挂标」曾自相矛盾——两个数分开携带悬浮对齐
    const groups = buildSectorLimitDigest(
      [
        stock({ ts_code: "5001.SZ", industry: "农产品加工", board_display: "乡村振兴", concept: "乡村振兴", concept_count: 5 }),
        stock({ ts_code: "5002.SZ", industry: "IT服务", board_display: "乡村振兴", concept: "乡村振兴", concept_count: 5 }),
        stock({ ts_code: "5003.SZ", industry: "甲", first_limit_time: "09:31" }),
        stock({ ts_code: "5004.SZ", industry: "甲", first_limit_time: "09:35" }),
      ],
      "up",
    );
    const byBoard = Object.fromEntries(groups.map((g) => [g.board, g]));
    expect(byBoard["乡村振兴"].poolTagCount).toBe(5);
    expect(byBoard["乡村振兴"].count).toBe(2);
    expect(byBoard["甲"].poolTagCount).toBeUndefined();
  });

  it("同行业聚成组，组内按首封时间升序（涨停顺序），时间缺失去尾、同时间成交额降序", () => {
    const groups = buildSectorLimitDigest(
      [
        stock({ ts_code: "000001.SZ", industry: "A", first_limit_time: "10:05" }),
        stock({ ts_code: "000002.SZ", industry: "A", first_limit_time: "09:30" }),
        stock({ ts_code: "000003.SZ", industry: "A", first_limit_time: null, amount_yi: 99 }),
        stock({ ts_code: "000004.SZ", industry: "A", first_limit_time: "09:30", amount_yi: 8 }),
      ],
      "up",
    );
    expect(groups[0].stocks.map((item) => item.ts_code)).toEqual([
      "000004.SZ",
      "000002.SZ",
      "000001.SZ",
      "000003.SZ",
    ]);
  });

  it("组间家数降序，同家数最早封板在前", () => {
    const groups = buildSectorLimitDigest(
      [
        stock({ ts_code: "000001.SZ", industry: "晚", first_limit_time: "13:00" }),
        stock({ ts_code: "000002.SZ", industry: "晚", first_limit_time: "13:30" }),
        stock({ ts_code: "000003.SZ", industry: "早", first_limit_time: "09:31" }),
        stock({ ts_code: "000004.SZ", industry: "早", first_limit_time: "10:00" }),
      ],
      "up",
    );
    expect(groups.map((group) => group.board)).toEqual(["早", "晚"]);
  });

  it("单家板块归并「其他」置尾，组内仍按首封时间", () => {
    const groups = buildSectorLimitDigest(
      [
        stock({ ts_code: "000001.SZ", industry: "甲", first_limit_time: "11:00" }),
        stock({ ts_code: "000002.SZ", industry: "乙", first_limit_time: "09:35" }),
        stock({ ts_code: "000003.SZ", industry: "双", first_limit_time: "09:40" }),
        stock({ ts_code: "000004.SZ", industry: "双", first_limit_time: "10:20" }),
      ],
      "up",
    );
    expect(groups.map((group) => group.board)).toEqual(["双", "其他"]);
    expect(groups[1].stocks.map((item) => item.industry)).toEqual(["乙", "甲"]);
  });

  it("炸板池组内按最后炸板时间降序（最新在前），快照缺桶回退首封", () => {
    const breakTimes = new Map([
      ["000001.SZ", "10:05"], // 早炸
      ["000002.SZ", "14:20"], // 最新炸
      // 000004 无桶：回退首封 09:50
    ]);
    const groups = buildSectorLimitDigest(
      [
        stock({ ts_code: "000001.SZ", industry: "A", first_limit_time: "09:31" }),
        stock({ ts_code: "000002.SZ", industry: "A", first_limit_time: "09:32" }),
        stock({ ts_code: "000003.SZ", industry: "A", first_limit_time: null, amount_yi: 99 }),
        stock({ ts_code: "000004.SZ", industry: "A", first_limit_time: "09:50" }),
      ],
      "broken",
      breakTimes,
    );
    expect(groups[0].stocks.map((item) => item.ts_code)).toEqual([
      "000002.SZ", // 末炸14:20 最新
      "000001.SZ", // 末炸10:05
      "000004.SZ", // 回退首封09:50
      "000003.SZ", // 全缺垫底
    ]);
    // 组间锚点=组内最晚炸板
    expect(groups[0].anchorTime).toBe("14:20");
  });

  it("跌停池组内按首次跌停时间升序（先跌停=风险源头），无桶数据垫底", () => {
    const downTimes = new Map([
      ["000001.SZ", "09:35"],
      ["000002.SZ", "14:10"],
      // 000004 无桶：垫底落成交额
    ]);
    const groups = buildSectorLimitDigest(
      [
        stock({ ts_code: "000002.SZ", industry: "A", amount_yi: 3 }),
        stock({ ts_code: "000001.SZ", industry: "A", amount_yi: 1 }),
        stock({ ts_code: "000003.SZ", industry: "A", amount_yi: 99 }),
        stock({ ts_code: "000004.SZ", industry: "A", amount_yi: 7 }),
      ],
      "down",
      undefined,
      downTimes,
    );
    expect(groups[0].stocks.map((item) => item.ts_code)).toEqual([
      "000001.SZ", // 09:35 首触
      "000002.SZ", // 14:10
      "000003.SZ", // 无桶垫底（成交额99，垫底段内成交额降序）
      "000004.SZ", // 无桶垫底（成交额7）
    ]);
    expect(groups[0].anchorTime).toBe("09:35");
  });

  it("空池返回空数组", () => {
    expect(buildSectorLimitDigest([], "up")).toEqual([]);
    expect(buildSectorLimitDigest([], "broken")).toEqual([]);
  });
});

describe("buildFirstDownMap 桶快照反推首触跌停", () => {
  it("首次进跌停池的桶即首触；开板再跌停只记首触；首桶种子兜更早", () => {
    const map = buildFirstDownMap({
      buckets: [
        { bucket: "2026-08-24 09:30", new_down_symbols: [] },
        { bucket: "2026-08-24 09:35", new_down_symbols: ["000001.SZ"] },
        { bucket: "2026-08-24 10:00", new_down_symbols: ["000002.SZ"] },
        { bucket: "2026-08-24 13:30", new_down_symbols: ["000001.SZ"] }, // 开板再跌停：不覆盖首触
      ],
      first_down_pool: ["000009.SZ"],
    });
    expect(map.get("000001.SZ")).toBe("09:35");
    expect(map.get("000002.SZ")).toBe("10:00");
    expect(map.get("000009.SZ")).toBe("09:30");
  });

  it("空快照返回空映射（chip 显 -- 排序落成交额）", () => {
    expect(buildFirstDownMap(null).size).toBe(0);
    expect(buildFirstDownMap({ buckets: [] }).size).toBe(0);
  });
});

describe("buildLastBreakMap 桶快照反推末炸", () => {
  it("每桶新进炸板池代码的最后一次事件桶即末炸；首桶种子覆盖开盘前已炸", () => {
    const map = buildLastBreakMap({
      buckets: [
        { bucket: "2026-08-24 09:30", new_broken_symbols: [] },
        { bucket: "2026-08-24 09:35", new_broken_symbols: ["000001.SZ"] },
        { bucket: "2026-08-24 10:00", new_broken_symbols: ["000001.SZ", "000002.SZ"] }, // 000001 回封后再炸
        { bucket: "2026-08-24 11:00", new_broken_symbols: ["000002.SZ"] },
      ],
      first_broken_pool: ["000009.SZ"],
    });
    expect(map.get("000001.SZ")).toBe("10:00"); // 最后一次「封→炸」事件
    expect(map.get("000002.SZ")).toBe("11:00");
    expect(map.get("000009.SZ")).toBe("09:30"); // 首桶种子
  });

  it("空快照返回空映射（组件回退首封显示）", () => {
    expect(buildLastBreakMap(null).size).toBe(0);
    expect(buildLastBreakMap({ buckets: [] }).size).toBe(0);
  });
});

describe("buildRecentEntrants 最新时段新进池标记", () => {
  const pools = {
    up: [
      stock({ ts_code: "000001.SZ", streak: 1 }),
      stock({ ts_code: "000002.SZ", streak: 2 }), // 连板新上榜也要标（与梯队NEW只标首板不同）
    ],
    down: [stock({ ts_code: "000003.SZ" })],
    broken: [stock({ ts_code: "000004.SZ" })],
  };

  it("live=当前池 vs 前一桶基线，不筛 streak", () => {
    const marks = buildRecentEntrants(
      { baseline: { up: ["000009.SZ"], down: [], broken: ["000004.SZ"] } },
      pools,
      "live",
    );
    expect([...marks.up].sort()).toEqual(["000001.SZ", "000002.SZ"]);
    expect([...marks.down]).toEqual(["000003.SZ"]);
    expect([...marks.broken]).toEqual([]); // 基线已在炸板池=非新进
  });

  it("live 无基线返回全空（首桶/盘前）", () => {
    const marks = buildRecentEntrants({ baseline: null }, pools, "live");
    expect(marks.up.size + marks.down.size + marks.broken.size).toBe(0);
  });

  it("archive=最后一桶的 new_* 名单（尾段新进）", () => {
    const marks = buildRecentEntrants(
      {
        buckets: [
          { new_up_symbols: ["000008.SZ"], new_broken_symbols: [], new_down_symbols: [] },
          { new_up_symbols: ["000001.SZ"], new_broken_symbols: ["000004.SZ"], new_down_symbols: ["000003.SZ"] },
        ],
      },
      pools,
      "archive",
    );
    expect([...marks.up]).toEqual(["000001.SZ"]);
    expect([...marks.broken]).toEqual(["000004.SZ"]);
    expect([...marks.down]).toEqual(["000003.SZ"]);
  });
});

// 2026-08-25 板块涨停定格二期修正接线锁（用户质询驱动）：
// ①分组改纯行业口径（概念富化不再偷身份，白银有色/湖南白银→贵金属靠后端覆盖表）
// ②炸板池按最后炸板时间排序（桶快照反推）
describe("sector limit digest wiring", () => {
  const ladder = readFileSync(new URL("../components/intraday/LiveCoreLadder.tsx", import.meta.url), "utf8");
  const page = readFileSync(new URL("../components/IntradayRhythmPage.tsx", import.meta.url), "utf8");
  const digest = readFileSync(new URL("../components/intraday/SectorLimitDigest.tsx", import.meta.url), "utf8");
  const shared = readFileSync(new URL("../components/intraday/sectorLimitDigestModel.ts", import.meta.url), "utf8");

  it("digest renders exactly once page-wide — LiveCoreLadder no longer embeds it", () => {
    // 2026-10-15 用户报同屏两份：bd13e3a 下拉式全览后定格区块直接渲染，
    // LiveCoreLadder 内嵌份（02c1244 时代接线）也同时常驻=重复。天梯区块
    // 回归纯梯队，定格只归定格区块（全页唯一）；池单源化契约不随宿主变化。
    expect(ladder).not.toContain("<SectorLimitDigest");
    expect((page.match(/<SectorLimitDigest\b/g) || []).length).toBe(1);
    expect(page).toContain("upStocks={pools.upStocks}");
    expect(page).toContain("snapshots={pools.snapshots}");
  });

  it("digest sections cover all three pools with direction-specific order notes", () => {
    expect(digest).toContain('id="sector-digest"');
    expect(digest).toContain("涨停池");
    expect(digest).toContain("炸板池");
    expect(digest).toContain("跌停池");
    expect(digest).toContain("组内按首封时间（涨停顺序）");
    expect(digest).toContain("组内按最后炸板时间（最新在前，5分钟桶口径）");
    expect(digest).toContain("组内按首次跌停时间（5分钟桶口径）");
    // 炸板 chip 时间显示末炸前缀、跌停 chip 显示首触前缀，回退如实标注
    expect(digest).toContain("末炸${time}");
    expect(digest).toContain("快照缺桶，末炸按首封兜底");
    expect(digest).toContain("跌停${downTime}");
    expect(digest).toContain("快照断供，首触时间未知");
  });

  it("digest highlights recent entrants like the core ladder badges", () => {
    expect(digest).toContain("buildRecentEntrants");
    expect(digest).toContain("is-recent");
    expect(digest).toContain("sector-recent-tag");
    expect(digest).toContain("新上榜");
    expect(digest).toContain("高亮=最新时段新上榜");
    // 其他组散票的暗线线索走 hover 概念提示（不编概念组防标签噪声）
    expect(digest).toContain("当日概念：${stock.concept}");
  });

  it("concept groups align pool-tag vs member counts; chips inline real industry", () => {
    // 2026-08-25 外部审查案收口：组头悬浮「池内N家挂标·随线M家」两个口径
    // 对齐；chip 名牌与组名不同时内联（其他组散票/强线组真行业），不再只靠悬停
    expect(digest).toContain("池内${group.poolTagCount}家挂此概念标签");
    expect(digest).toContain("随线入组${group.count}家");
    expect(digest).toContain("boardName !== groupBoard");
    expect(digest).toContain("「其他」置尾");
    expect(digest).toContain("概念线为纲");
    expect(shared).toContain("poolTagCount");
  });

  it("名牌/昨核/炸板关联统一读 digestBoardOf（与分组键同口径）", () => {
    expect(digest).toContain("digestBoardOf(st, \"up\") === board");
    expect(digest).toContain("digestBoardOf(st, \"broken\") === group.board");
    expect(digest).toContain("核心概念线：${stock.digest_board}");
    expect(digest).toContain("stock.digest_l2");
  });

  it("backend snapshot view emits down-direction diff for first-touch times", () => {
    const snapshots = readFileSync(new URL("../../backend/limit_pool_snapshots.py", import.meta.url), "utf8");
    expect(snapshots).toContain("new_down_symbols");
    expect(snapshots).toContain("first_down_pool");
  });

  it("page nav links to the digest anchor", () => {
    // 9/3 重构后 digest 常驻 C 位直渲染，不再走页内锚点
    expect(page).toContain("<SectorLimitDigest");
    expect(page).toContain("板块涨停定格");
  });

  it("grouping is pure-industry in shared, with break-map helper", () => {
    expect(shared).toContain("export function buildSectorLimitDigest");
    expect(shared).toContain("export function buildLastBreakMap");
    expect(shared).toContain('miscStocks.push(sorted[0])');
  });

  it("backend normalizes industries to cognitive boards (merge tables + read-path)", () => {
    // 煤炭系/钢铁系归并 + Ⅱ/Ⅲ剥除 + 个股覆盖（白银有色→贵金属）在后端源头
    const backendClient = readFileSync(new URL("../../backend/tushare_client.py", import.meta.url), "utf8");
    expect(backendClient).toContain("def cognitive_industry(");
    expect(backendClient).toContain('"焦炭": "煤炭"');
    expect(backendClient).toContain('"特钢": "钢铁"');
    // 覆盖表 L1 双类型：identity 永久 / theme 自 since 起 20 交易日自动过期
    expect(backendClient).toContain('"industry": "贵金属"');
    expect(backendClient).toContain('"kind": "theme"');
    expect(backendClient).toContain("THEME_OVERRIDE_TTL_TRADING_DAYS = 20");
    // 老存档读取时同款归一：截断名（汽车零部）与Ⅱ后缀在 load_pool 补齐
    const archive = readFileSync(new URL("../../backend/limit_pool_details.py", import.meta.url), "utf8");
    expect(archive).toContain("tc.cognitive_industry(");
  });
});
