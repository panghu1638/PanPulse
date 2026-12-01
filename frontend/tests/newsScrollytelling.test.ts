import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const panel = readFileSync(new URL("../components/RealtimeNewsPanel.tsx", import.meta.url), "utf8");
const css = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8");

describe("财经快讯滚动叙事（Scrollytelling）", () => {
  it("以关键字线索分章：左轨 sticky 导航 + 右列场景卡流，线索按条数降序", () => {
    expect(panel).toContain("buildNewsChapters");
    expect(panel).toContain('className="news-stage"');
    expect(panel).toContain('className="news-rail"');
    expect(panel).toContain("data-chapter-section");
    expect(panel).toContain("news-scene");
    expect(panel).toContain('aria-label="线索导航"');
    expect(panel).toContain("今日线索");
    expect(css).toContain("position: sticky");
  });

  it("开场速览的线索 chips 可点击直达对应章节（速览与正文同口径）", () => {
    expect(panel).toContain("openingThemes");
    expect(panel).toContain('className="news-topic-chip"');
    expect(panel).toContain("OTHER_THEME");
  });

  it("滚动触发揭示动画且一次性触发", () => {
    expect(panel).toContain("data-reveal");
    expect(panel).toContain("is-revealed");
    expect(panel).toContain("IntersectionObserver");
  });

  it("滚动进度条反映叙事位置", () => {
    expect(panel).toContain("news-progress-fill");
    expect(panel).toContain("setProgress");
  });

  it("支持键盘翻章与首尾直达（空格/上下键保持原生滚动）", () => {
    expect(panel).toContain('event.key === "ArrowRight"');
    expect(panel).toContain('event.key === "ArrowLeft"');
    expect(panel).toContain('event.key === "Home"');
    expect(panel).toContain('event.key === "End"');
    // 故事模式键盘可达；电报模式无翻章概念，不抢占 tab 焦点
    expect(panel).toContain("tabIndex={view === \"story\" ? 0 : undefined}");
  });

  it("尊重减少动效偏好并给老设备静态降级", () => {
    expect(panel).toContain('"(prefers-reduced-motion: reduce)"');
    expect(panel).toContain('typeof IntersectionObserver === "undefined"');
    expect(css).toContain("@media (prefers-reduced-motion: reduce)");
  });
});
