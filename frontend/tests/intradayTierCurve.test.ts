/** 全天资金分层曲线·主力视角升级（2026-10-13 联审）＋红买绿卖改版（2026-10-16）：
 * ① 主力合成（超大+大）加粗主序 + 散户镜像（中+小）辅线
 * ② 主力-散户差值带（正负填充区，正值=主力主导）
 * ③ x 轴标签抽稀（只显整半点，V2 25 档防拥挤）
 * ④ V2 25 档点位渲染适配（tooltip/legend 同步） */
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const source = readFileSync(
  new URL("../components/intraday/IntradayTierCurve.tsx", import.meta.url),
  "utf8",
);

describe("tierValue 合成序列", () => {
  it("main_force = 超大+大；retail_force = 中+小；force_gap = main − retail", () => {
    expect(source).toContain('key === "main_force"');
    expect(source).toContain('key === "retail_force"');
    expect(source).toContain('key === "force_gap"');
    expect(source).toContain("sl + lg");
    expect(source).toContain("mid + small");
    expect(source).toContain("mf - rf");
  });

  it("缺一档则合成值为 null（null 传播，不伪造 0）", () => {
    expect(source).toContain("sl == null || lg == null ? null");
    expect(source).toContain("mid == null || small == null ? null");
    expect(source).toContain("mf == null || rf == null ? null");
  });
});

describe("差值带 option 锁", () => {
  it("force_gap 序列在 SERIES 定义中且为虚线[4,4]+区域填充（红/绿 2026-10-16）", () => {
    expect(source).toContain('key: "force_gap"');
    expect(source).toContain('"主力-散户差值"');
    expect(source).toMatch(/force_gap[\s\S]*?\[4, 4\]/);
    // 差值带 tint：正值红、负值绿（原蓝改绿，与主线红买绿卖同语言）
    expect(source).toContain("rgba(216, 74, 74, .12)");
    expect(source).toContain("rgba(22, 140, 124, .12)");
    expect(source).not.toContain("rgba(53, 121, 184, .12)");
  });

  it("零线标记在场（差值带的 0 基准线）", () => {
    expect(source).toMatch(/force_gap[\s\S]*?yAxis: 0/);
  });
});

describe("主力合成加粗 + 散户镜像辅线", () => {
  it("主力宽度 3 居首，散户辅线，四档原始细线", () => {
    expect(source).toContain("isMain ? 3 :");
    expect(source).toContain('key: "retail_force"');
    expect(source).toContain('"散户"');
    expect(source).toContain('"中+小单"');
  });

  it("legend 含主力/散户/差值 + 四档原始", () => {
    expect(source).toContain('"主力"');
    expect(source).toContain('"散户"');
    expect(source).toContain('"主力-散户差值"');
    expect(source).toContain('"超大单"');
    expect(source).toContain('"中单"');
    expect(source).toContain('"小单"');
  });
});

describe("x 轴标签抽稀", () => {
  it("只显整半点标签（X_AXIS_LABELED_TIMES 九个时点），其余空串", () => {
    expect(source).toContain("X_AXIS_LABELED_TIMES");
    for (const t of ["09:30", "10:00", "10:30", "11:30", "13:00", "13:30", "14:30", "15:00"]) {
      expect(source).toContain(`"${t}"`);
    }
    expect(source).toMatch(/X_AXIS_LABELED_TIMES\.has\(value\) \? value : ""/);
  });

  it("interval: 0 全档渲染（不靠 ECharts 自动跳档）", () => {
    expect(source).toContain("interval: 0");
  });
});

describe("V2 25 档渲染适配", () => {
  it("tooltip 含差值序列与四档同时悬停可见", () => {
    expect(source).toContain("seriesName");
    expect(source).toContain("signedYi(v, 1)");
  });

  it("面板标题与脚注更新为「谁在进谁在出」差值口径", () => {
    expect(source).toContain("谁在进、谁在出");
    expect(source).toContain("差值=主力−散户（正值=主力主导）");
  });
});

describe("红买绿卖改版（2026-10-16 用户拍板「资金红买进绿卖出」）", () => {
  it("directionPieces 三段：>0.05亿红、<-0.05亿绿、死区内灰（零轴防频闪）", async () => {
    const mod = await import("@/components/intraday/IntradayTierCurve");
    const pieces = (mod as unknown as { directionPieces: () => Array<{ gt?: number; lt?: number; gte?: number; lte?: number; color: string }> }).directionPieces();
    expect(pieces).toHaveLength(3);
    const up = pieces.find((pc) => pc.gt != null);
    const down = pieces.find((pc) => pc.lt != null && pc.gte == null);
    const dead = pieces.find((pc) => pc.gte != null && pc.lte != null);
    // 与项目 --up/--down 同值
    expect(up).toEqual({ gt: 0.05, color: "#d84a4a" });
    expect(down).toEqual({ lt: -0.05, color: "#168c7c" });
    expect(dead).toEqual({ gte: -0.05, lte: 0.05, color: "#64748b" });
  });

  it("visualMap 只接管主力/散户两线（seriesIndex [0,1]），四档原始曲线保身份色", () => {
    expect(source).toContain("seriesIndex: [0, 1]");
    expect(source).toContain("pieces: directionPieces()");
    // 主线不设固定 lineStyle/itemStyle 色（visualMap 接管），散户虚线[6,3]区隔差值[4,4]
    expect(source).toContain("directionColored ? {} : { color: def.color }");
    expect(source).toContain("[6, 3] as const");
    // 超大/中/小单仍走 def.color 身份色
    expect(source).toContain('{ itemStyle: { color: def.color } }');
  });

  it("同为净流入时的身份双保险：右缘 endLabel + 线宽差（联审：仅宽度不够）", () => {
    expect(source).toContain("endLabel: { show: true, formatter: def.label");
    expect(source).toContain("isMain ? 3 : isRetail ? 1.8");
  });

  it("tooltip 数字红绿+净流入/净流出文字双编码（色盲可及性，联审）", () => {
    expect(source).toContain('v > DEAD_ZONE_YI ? " 净流入"');
    expect(source).toContain('v < -DEAD_ZONE_YI ? " 净流出"');
    expect(source).toContain("UP_HEX : v < -DEAD_ZONE_YI ? DOWN_HEX");
  });

  it("图例主线双 chip 红/绿（颜色=方向），副标题标明红=净流入绿=净流出", () => {
    expect(source).toContain("background: UP_HEX");
    expect(source).toContain("background: DOWN_HEX");
    expect(source).toContain("主线红=净流入、绿=净流出");
  });

  it("主力面积 tint 跟随净额方向（正红/负绿/死区灰），不再固定红", () => {
    expect(source).not.toContain('"rgba(201, 64, 58, .07)"');
    expect(source).toMatch(/main_force[\s\S]*?rgba\(216, 74, 74, \.10\)/);
    expect(source).toMatch(/main_force[\s\S]*?rgba\(22, 140, 124, \.10\)/);
  });
});

describe("双替补链（2026-10-20 拍板：bkzj + thsdk wencai 全市场四档）", () => {
  it("isFallbackTierSource：bkzj/ths 两法皆算替补，主源与空值不算", async () => {
    const mod = await import("@/components/intraday/IntradayTierCurve");
    const fn = (mod as unknown as { isFallbackTierSource: (s: string | null | undefined) => boolean }).isFallbackTierSource;
    expect(fn("industry_partition_v1")).toBe(true);
    expect(fn("ths_market_v1")).toBe(true);
    expect(fn("stock_level_union_v4")).toBe(false);
    expect(fn(null)).toBe(false);
    expect(fn(undefined)).toBe(false);
  });

  it("tooltip 替补标注走 isFallbackTierSource，不再硬编码单一方法名", () => {
    expect(source).toContain("isFallbackTierSource(point.tier_source)");
    expect(source).not.toContain('point.tier_source === "industry_partition_v1")');
  });

  it("脚注双计数（bkzj/ths 分开）且明示当日混口径台阶属口径差", () => {
    expect(source).toContain("fallbackCounts.industry");
    expect(source).toContain("fallbackCounts.ths");
    expect(source).toContain("跨源台阶属口径差非资金异动");
  });
});

describe("反转五闸峰值回撤胶囊（2026-12-16 实盘防 877% 回归）", () => {
  it("有效正峰回撤显示 0–100%，有效正峰翻负显示峰→转负，微峰或 >100% 畸变值隐藏", async () => {
    const mod = await import("@/components/intraday/IntradayTierCurve");
    const fmt = (
      mod as unknown as {
        formatReversalGivebackBadge: (m: {
          giveback_pct?: number | null;
          peak_net_yi?: number | null;
          main_net_yi?: number | null;
        }) => string | null;
      }
    ).formatReversalGivebackBadge;
    expect(fmt({ giveback_pct: 18.4, peak_net_yi: 200, main_net_yi: 163.2 })).toBe("峰值回撤 18.4%");
    expect(fmt({ giveback_pct: null, peak_net_yi: 143.4, main_net_yi: -1002.5 })).toBe("峰+143亿→转负-1003亿");
    expect(fmt({ giveback_pct: null, peak_net_yi: 164.5, main_net_yi: -0.3 })).toBe("峰+165亿→转负-0.3亿");
    // 2026-12-16 实盘：微弱正脉冲 +19.31 → -150.04（即使老缓存带 877.0 也拦截）
    expect(fmt({ giveback_pct: 877.0, peak_net_yi: 19.31, main_net_yi: -150.04 })).toBeNull();
    expect(fmt({ giveback_pct: null, peak_net_yi: 19.31, main_net_yi: -150.04 })).toBeNull();
    expect(fmt({ giveback_pct: null, peak_net_yi: -17.4, main_net_yi: -935.9 })).toBeNull();
  });
});

describe("THS 主源断供显性披露（2026-12-18 进化审）", () => {
  it("读取 source_routing 的 thsdk 健康态与已落库缺档数，渲染断供横幅", () => {
    expect(source).toContain('item.key === "thsdk"');
    expect(source).toContain('thsdkRoute?.status === "unavailable"');
    expect(source).toContain("missingTierRecorded");
    expect(source).toContain("同花顺主源");
    expect(source).toContain('role="status"');
  });

  it("独立容灾轨登记 bkzj/新浪，追加在 SERIES 之后且不跨源连线", async () => {
    const mod = await import("@/components/intraday/IntradayTierCurve");
    const fn = (mod as unknown as { isFallbackTierSource: (s: string | null | undefined) => boolean }).isFallbackTierSource;
    expect(fn("sina_moneyflow_v1")).toBe(true);
    expect(source).toContain("FALLBACK_TRACK_META");
    expect(source).toContain("fallback_tier_totals");
    expect(source).toContain("已自动切入");
    expect(source).toContain("独立虚线不与 THS 连线");
  });
});
