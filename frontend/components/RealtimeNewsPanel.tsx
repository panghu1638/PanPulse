"use client";

import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent as ReactKeyboardEvent } from "react";
import { RefreshCw, Search, X } from "lucide-react";
import { getRealtimeNews } from "@/lib/api";
import { buildNewsChapters, newsDigest, OTHER_THEME, rangeLabelOf } from "@/lib/newsChapters";
import NewsTickerView from "@/components/NewsTickerView";
import type { NewsItem, NewsResponse } from "@/types";

/** 快讯视图形态：story=按线索讲故事（复盘），ticker=倒序电报流（盘中扫读） */
type NewsView = "story" | "ticker";

const VIEW_OPTIONS: Array<{ key: NewsView; label: string }> = [
  { key: "story", label: "故事章节" },
  { key: "ticker", label: "电报流" },
];

const SOURCE_COLORS: Record<string, string> = {
  "财联社电报": "#c0392b",
  "金十数据": "#d4a017",
  "华尔街见闻": "#2980b9",
  "格隆汇": "#27ae60",
  "东方财富": "#7d3c98",
};

type NewsRange = "today" | "yesterday" | "3d" | "7d" | "all";

const RANGE_OPTIONS: Array<{ key: NewsRange; label: string }> = [
  { key: "today", label: "今天" },
  { key: "yesterday", label: "昨天" },
  { key: "3d", label: "近3天" },
  { key: "7d", label: "近7天" },
  { key: "all", label: "全部" },
];

function withinRange(pubDate: string, range: NewsRange, now = new Date()): boolean {
  if (range === "all" || !pubDate) return true;
  const day = (offset: number) => {
    const d = new Date(now);
    d.setDate(d.getDate() - offset);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  };
  if (range === "today") return pubDate.slice(0, 10) === day(0);
  if (range === "yesterday") return pubDate.slice(0, 10) === day(1);
  const days = range === "3d" ? 3 : 7;
  return pubDate.slice(0, 10) >= day(days - 1);
}

function timeAgo(pubDate: string, showDate = false): string {
  if (!pubDate) return "";
  // 章节跨天时带日期（08-24 15:30），单日只给 HH:MM 保持克制
  return showDate ? `${pubDate.slice(5, 10)} ${pubDate.slice(11, 16)}` : pubDate.slice(11, 16);
}

/** 分镜场景卡：一条快讯=一格画面，滚动进场时淡入上移 */
function NewsSceneCard({
  item,
  index,
  showDate = false,
  onPickStock,
  onPickSector,
}: {
  item: NewsItem;
  index: number;
  showDate?: boolean;
  onPickStock?: (tsCode: string, name: string) => void;
  onPickSector?: (sector: string, family?: string | null) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const color = SOURCE_COLORS[item.source] || "#666";
  // 合集拆条子项的正文在 provenance（2026-09-18 P2-12：注记不进匹配文本，
  // 展示侧仍可展开看到「选自」出处）
  const displayDetail = item.detail || item.provenance || "";
  const hasDetail = displayDetail.length > 0;
  // 同章前几张错峰入场；封顶 5 张，长章节末尾不用等
  const revealDelay = Math.min(index, 5) * 45;

  return (
    <article
      className={`news-scene ${hasDetail ? "expandable" : ""}`}
      data-reveal
      style={{ transitionDelay: `${revealDelay}ms` }}
      onClick={() => hasDetail && setExpanded((v) => !v)}
    >
      <div className="news-scene-meta">
        <span className="news-dot" style={{ background: color }} />
        <span className="news-source" style={{ color }}>{item.source}</span>
        {(item.corroborating_sources?.length ?? 0) >= 2 && (
          <span
            className="news-corroborate-badge"
            title={`多源印证：${item.corroborating_sources!.join(" / ")}`}
          >
            {item.corroborating_sources!.length}源印证
          </span>
        )}
        <span className="news-time">{timeAgo(item.pub_date, showDate)}</span>
      </div>
      <p className="news-title">{item.title}</p>
      <div className="news-match-tags" aria-label="规则命中">
        <span className="news-category-tag">{item.category}</span>
        {item.matched_entities.map((keyword) => (
          <span
            key={`entity-${keyword}`}
            className={item.matched_signals.includes(keyword) ? "news-overlap-tag" : "news-entity-tag"}
            title={item.matched_signals.includes(keyword) ? "同时命中实体层与信号层" : "实体命中"}
          >
            {keyword}
          </span>
        ))}
        {item.matched_signals.filter((keyword) => !item.matched_entities.includes(keyword)).map((keyword) => (
          <span key={`signal-${keyword}`} className="news-signal-tag">{keyword}</span>
        ))}
      </div>
      {(item.board_hits?.length ?? 0) > 0 && (
        <div className="news-stock-hits" aria-label="东财编辑标注的关联板块">
          {(item.board_hits ?? []).map((hit) => (
            <button
              type="button"
              key={hit.board_code}
              className="news-board-tag"
              onClick={(e) => {
                e.stopPropagation();
                // 复用盘中下钻动线：板块片 → 主页判词工作台选中该板块（概念板按
                // 家族回退）；本组件只挂在主页，同页 state 直达（2026-10-02 阶段 1
                // 去整页刷新），跨页深链形态由 onPickNewsSector 保持
                onPickSector?.(hit.sector, hit.family);
              }}
              title={`${hit.sector}（${hit.board_code}）· 东财编辑标注 · 点击进主线决策`}
            >
              {hit.sector} ↗
            </button>
          ))}
        </div>
      )}
      {(item.stock_hits?.length ?? 0) > 0 && (
        <div className="news-stock-hits" aria-label="文中命中的A股标的">
          {(item.stock_hits ?? []).map((hit) => (
            <button
              type="button"
              key={hit.ts_code}
              className="news-stock-tag"
              onClick={(e) => {
                e.stopPropagation();
                onPickStock?.(hit.ts_code, hit.name);
              }}
              title={`${hit.name}（${hit.ts_code}）· 点击进个股复盘工作区`}
            >
              {hit.name} ↗
            </button>
          ))}
        </div>
      )}
      {hasDetail && expanded && (
        <p className="news-detail">{displayDetail}</p>
      )}
      {item.url && (
        <a
          href={item.url}
          target="_blank"
          rel="noopener noreferrer"
          className="news-link"
          onClick={(e) => e.stopPropagation()}
        >
          原文
        </a>
      )}
    </article>
  );
}

function RealtimeNewsPanelInner({
  onPickStock,
  onPickSector,
}: {
  onPickStock?: (tsCode: string, name: string) => void;
  /** 板块片点击：主页同页直达判词工作台（选中板块并滚到 #decision-workbench） */
  onPickSector?: (sector: string, family?: string | null) => void;
}) {
  const [data, setData] = useState<NewsResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [keyword, setKeyword] = useState("");
  const [range, setRange] = useState<NewsRange>("today");
  const [view, setView] = useState<NewsView>("story");
  const [activeChapterId, setActiveChapterId] = useState<string | null>(null);
  const [progress, setProgress] = useState(0);
  const [expandedChapters, setExpandedChapters] = useState<Record<string, boolean>>({});

  const stageRef = useRef<HTMLDivElement | null>(null);
  const fetchSeqRef = useRef(0);

  const normalizedKeyword = keyword.trim().toLowerCase();
  const filteredItems = useMemo(() => {
    const items = data?.items ?? [];
    // 2026-12-09 L2 进化审 P0-2：服务端已按 range 过滤全池，保留 withinRange 做前端兜底；
    // 移除粗暴 .slice(0, 200) 避免腰斩今天早盘快讯，章节与速览均基于全量 filteredItems 计算
    return items
      .filter((item) => withinRange(item.pub_date, range))
      .filter((item) => !normalizedKeyword || `${item.title} ${item.detail}`.toLowerCase().includes(normalizedKeyword));
  }, [data, normalizedKeyword, range]);

  const chapters = useMemo(() => buildNewsChapters(filteredItems), [filteredItems]);
  const digest = useMemo(() => newsDigest(filteredItems), [filteredItems]);
  const activeChapter = useMemo(
    () => chapters.find((chapter) => chapter.id === activeChapterId) ?? null,
    [chapters, activeChapterId],
  );
  const openingTitle = useMemo(() => rangeLabelOf(filteredItems), [filteredItems]);
  // 开场 chips 直接取章节列表前 6 条非「其他」线索：速览与正文同一口径不分叉
  const openingThemes = useMemo(
    () => chapters.filter((chapter) => chapter.keyword !== OTHER_THEME).slice(0, 6),
    [chapters],
  );

  const fetchNews = useCallback(async (targetRange: NewsRange = range, force = false) => {
    const seq = ++fetchSeqRef.current;
    setLoading(true);
    setError(null);
    try {
      const result = await getRealtimeNews({ range: targetRange, force });
      if (seq === fetchSeqRef.current) {
        setData(result);
      }
    } catch (err) {
      if (seq === fetchSeqRef.current) {
        setError(err instanceof Error ? err.message : "快讯获取失败");
      }
    } finally {
      if (seq === fetchSeqRef.current) {
        setLoading(false);
      }
    }
  }, [range]);

  useEffect(() => {
    fetchNews(range, false);
  }, [fetchNews, range]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      void fetchNews(range, false);
    }, 60_000);
    return () => clearInterval(timer);
  }, [fetchNews, range]);

  // 滚动揭示：场景卡进入视口一次性淡入上移；无 IntersectionObserver 的老设备直接全显（静态分段降级）。
  // 依赖必须带 view：切「电报流」再切回「故事章节」会整体重挂载场景卡（data-reveal
  // 不带 is-revealed），不重跑 observer 新卡永远 opacity:0，要等 60s 轮询换
  // 数据才恢复（2026-09-18 二轮审查实锤）
  useEffect(() => {
    const stage = stageRef.current;
    if (!stage) return;
    if (typeof IntersectionObserver === "undefined") {
      stage.querySelectorAll("[data-reveal]").forEach((el) => el.classList.add("is-revealed"));
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting) {
            entry.target.classList.add("is-revealed");
            observer.unobserve(entry.target);
          }
        }
      },
      { root: stage, rootMargin: "0px 0px -6% 0px" },
    );
    stage.querySelectorAll("[data-reveal]:not(.is-revealed)").forEach((el) => observer.observe(el));
    return () => observer.disconnect();
  }, [chapters, view, expandedChapters]);

  // 滚动进度条 + 当前线索：一个 rAF 节流的滚动处理器双职（进度=故事位置，章节=分镜位置）
  useEffect(() => {
    const stage = stageRef.current;
    if (!stage) return;
    let frame = 0;
    const update = () => {
      frame = 0;
      const scrollable = stage.scrollHeight - stage.clientHeight;
      setProgress(scrollable > 0 ? Math.min(100, (stage.scrollTop / scrollable) * 100) : 0);
      const stageTop = stage.getBoundingClientRect().top;
      let current: string | null = null;
      for (const section of stage.querySelectorAll<HTMLElement>("[data-chapter-section]")) {
        if (section.getBoundingClientRect().top - stageTop <= 180) current = section.dataset.chapterId ?? null;
        else break;
      }
      setActiveChapterId(current);
    };
    const onScroll = () => {
      if (!frame) frame = requestAnimationFrame(update);
    };
    update();
    stage.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      stage.removeEventListener("scroll", onScroll);
      if (frame) cancelAnimationFrame(frame);
    };
  }, [chapters]);

  const scrollToChapter = useCallback((chapterId: string) => {
    const stage = stageRef.current;
    if (!stage) return;
    const target = stage.querySelector<HTMLElement>(`[data-chapter-section="${chapterId}"]`);
    if (!target) return;
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    stage.scrollTo({ top: Math.max(0, target.offsetTop - 10), behavior: reduced ? "auto" : "smooth" });
    setActiveChapterId(chapterId);
  }, []);

  const jumpChapter = useCallback((delta: number) => {
    const index = chapters.findIndex((chapter) => chapter.id === activeChapterId);
    const base = index < 0 ? (delta > 0 ? 0 : 1) : index;
    const next = chapters[Math.min(chapters.length - 1, Math.max(0, base + delta))];
    if (next) scrollToChapter(next.id);
  }, [chapters, activeChapterId, scrollToChapter]);

  // 键盘导航：←→ / PgUp PgDn 翻章，Home/End 首尾；空格与上下键保持原生滚动
  const handleStageKeyDown = useCallback((event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.key === "ArrowRight" || event.key === "PageDown") {
      event.preventDefault();
      jumpChapter(1);
    } else if (event.key === "ArrowLeft" || event.key === "PageUp") {
      event.preventDefault();
      jumpChapter(-1);
    } else if (event.key === "Home") {
      event.preventDefault();
      stageRef.current?.scrollTo({ top: 0 });
      setActiveChapterId(null);
    } else if (event.key === "End") {
      event.preventDefault();
      const last = chapters[chapters.length - 1];
      if (last) scrollToChapter(last.id);
    }
  }, [chapters, jumpChapter, scrollToChapter]);

  // 换日期范围/搜索词=换一个故事，回到开场并重置单章展开状态
  useEffect(() => {
    stageRef.current?.scrollTo({ top: 0 });
    setActiveChapterId(null);
    setExpandedChapters({});
  }, [range, normalizedKeyword]);

  const CHAPTER_ITEM_FOLD = 40;
  const poolTotal = data?.pool_total ?? data?.total ?? 0;

  return (
    <div className="realtime-news-panel">
      <header className="realtime-news-head">
        <div className="realtime-news-title-group">
          <span className="news-badge">快讯</span>
          <div>
            <strong>财经快讯</strong>
            <small>
              符合规则的重点信息 {filteredItems.length} 条
              {poolTotal > filteredItems.length ? ` · 7日池 ${poolTotal} 条` : ""}
              {normalizedKeyword && data ? ` · 搜索过滤` : ""}
              {data ? ` · 更新于 ${data.updated_at.slice(11, 16)}` : ""}
            </small>
          </div>
        </div>
        <div className="realtime-news-actions">
          <div className="news-range-filter news-view-switch" role="tablist" aria-label="快讯视图切换">
            {VIEW_OPTIONS.map((option) => (
              <button
                key={option.key}
                type="button"
                role="tab"
                aria-selected={view === option.key}
                className={view === option.key ? "active" : ""}
                onClick={() => setView(option.key)}
                title={option.key === "story" ? "按关键字线索分章的故事流（复盘梳理）" : "时间倒序高密度电报流，秒级时间+红字重点（盘中扫读）"}
              >
                {option.label}
              </button>
            ))}
          </div>
          <div className="news-range-filter" role="tablist" aria-label="按日期筛选">
            {RANGE_OPTIONS.map((option) => (
              <button
                key={option.key}
                type="button"
                role="tab"
                aria-selected={range === option.key}
                className={range === option.key ? "active" : ""}
                onClick={() => setRange(option.key)}
              >
                {option.label}
              </button>
            ))}
          </div>
          <div className="news-search">
            <Search size={13} aria-hidden="true" />
            <input
              type="text"
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
              placeholder="搜索快讯…"
              aria-label="搜索快讯关键字"
            />
            {keyword && (
              <button
                type="button"
                className="news-search-clear"
                onClick={() => setKeyword("")}
                aria-label="清除搜索关键字"
                title="清除"
              >
                <X size={12} />
              </button>
            )}
          </div>
          <button
            type="button"
            className="btn btn-light"
            onClick={() => void fetchNews(range, true)}
            disabled={loading}
            title="刷新重点快讯"
          >
            <RefreshCw size={14} aria-hidden="true" className={loading ? "is-spinning" : ""} />
            <span>{loading ? "刷新中" : "刷新"}</span>
          </button>
        </div>
      </header>

      {/* 叙事进度条：滚动推进时间轴的位置感（电报流为倒序平铺，不适用） */}
      {view === "story" && (
        <div className="news-progress" aria-hidden="true">
          <div className="news-progress-fill" style={{ width: `${progress}%` }} />
        </div>
      )}

      {error && (
        <div className="news-error">
          <strong>快讯暂不可用</strong>
          <p>{error}</p>
        </div>
      )}

      <div
        className="news-stage"
        ref={stageRef}
        tabIndex={view === "story" ? 0 : undefined}
        role="region"
        aria-label={view === "story"
          ? "财经快讯滚动叙事区，先聚焦再按左右方向键切换线索"
          : "财经快讯电报流，时间倒序最新在顶"}
        onKeyDown={view === "story" ? handleStageKeyDown : undefined}
      >
        {loading && !data && (
          <div className="news-loading">
            <span className="news-spinner" />
            <p>正在获取财经快讯…</p>
          </div>
        )}
        {data && filteredItems.length === 0 && (
          <div className="news-empty">
            {normalizedKeyword
              ? `没有匹配「${keyword.trim()}」的快讯`
              : "当前暂无符合规则的重点快讯"}
          </div>
        )}
        {data && filteredItems.length > 0 && view === "ticker" && (
          <NewsTickerView items={filteredItems} sources={data.sources} onPickStock={onPickStock} onPickSector={onPickSector} />
        )}
        {data && filteredItems.length > 0 && view === "story" && (
          <div className="news-stage-grid">
            {/* 左轨：sticky 分镜导轨（当前线索画面 + 线索导航） */}
            <aside className="news-rail">
              <div className="news-rail-card" key={activeChapter?.id ?? "opening"}>
                {activeChapter ? (
                  <>
                    <p className="news-rail-day">当前线索</p>
                    <p className="news-rail-keyword">{activeChapter.keyword}</p>
                    <div className="news-rail-meta">
                      <span className="news-rail-range">{activeChapter.timeRange}</span>
                    </div>
                    <p className="news-rail-count">{activeChapter.items.length} 条快讯</p>
                  </>
                ) : (
                  <>
                    <p className="news-rail-day">{openingTitle}</p>
                    <p className="news-rail-keyword">序章</p>
                    <div className="news-rail-meta">
                      <span className="news-rail-range">{digest.total} 条待展开</span>
                    </div>
                  </>
                )}
              </div>
              <nav className="news-rail-nav" aria-label="线索导航">
                <p className="news-rail-nav-title">今日线索</p>
                {chapters.map((chapter) => (
                  <button
                    type="button"
                    key={chapter.id}
                    className={chapter.id === activeChapter?.id ? "active" : ""}
                    aria-current={chapter.id === activeChapter?.id || undefined}
                    onClick={() => scrollToChapter(chapter.id)}
                  >
                    <span className="news-rail-dot" aria-hidden="true" />
                    <span className="news-rail-nav-label">{chapter.keyword}</span>
                    <span className="news-rail-nav-count">{chapter.items.length}</span>
                  </button>
                ))}
              </nav>
              <p className="news-rail-hint">
                <kbd className="news-kbd">←</kbd>
                <kbd className="news-kbd">→</kbd>
                切换线索 · 滚动推进故事
              </p>
            </aside>

            {/* 右列：开场分镜 + 按线索分章的场景卡流（线索内时间升序） */}
            <div className="news-flow">
              <section className="news-opening" aria-label="开场速览">
                <p className="news-opening-kicker" data-reveal>财经快讯 · 今日线索</p>
                <h2 className="news-opening-day" data-reveal style={{ transitionDelay: "60ms" }}>
                  {openingTitle}
                </h2>
                <p className="news-opening-sub" data-reveal style={{ transitionDelay: "120ms" }}>
                  符合规则的重点快讯 {digest.total} 条 · {digest.sourceCount} 个信源
                </p>
                {openingThemes.length > 0 && (
                  <div className="news-opening-chips" data-reveal style={{ transitionDelay: "180ms" }}>
                    {openingThemes.map((chapter) => (
                      <button
                        type="button"
                        key={chapter.id}
                        className="news-topic-chip"
                        onClick={() => scrollToChapter(chapter.id)}
                        title={`${chapter.keyword}线 · ${chapter.items.length} 条 · ${chapter.timeRange}`}
                      >
                        {chapter.keyword}<b>×{chapter.items.length}</b>
                      </button>
                    ))}
                  </div>
                )}
                <div className="news-opening-cta" data-reveal style={{ transitionDelay: "240ms" }}>
                  {chapters[0] && (
                    <button type="button" className="btn btn-light" onClick={() => scrollToChapter(chapters[0].id)}>
                      开始阅读 ↓
                    </button>
                  )}
                  {chapters.length > 1 && (
                    <button
                      type="button"
                      className="btn btn-light"
                      onClick={() => scrollToChapter(chapters[chapters.length - 1].id)}
                    >
                      直抵最新 ↓
                    </button>
                  )}
                </div>
              </section>

              {chapters.map((chapter) => {
                const isExpanded = Boolean(expandedChapters[chapter.id]);
                const visibleItems = !isExpanded && chapter.items.length > CHAPTER_ITEM_FOLD
                  ? chapter.items.slice(0, CHAPTER_ITEM_FOLD)
                  : chapter.items;
                const hiddenCount = chapter.items.length - visibleItems.length;
                return (
                  <section className="news-chapter" data-chapter-section={chapter.id} key={chapter.id}>
                    <header className="news-chapter-head">
                      <span className="news-chapter-keyword">{chapter.keyword}</span>
                      <span className="news-chapter-count">{chapter.items.length} 条</span>
                      <span className="news-chapter-range">{chapter.timeRange}</span>
                    </header>
                    {visibleItems.map((item, index) => (
                      <NewsSceneCard
                        key={`${item.source}-${item.timestamp}-${item.title}`}
                        item={item}
                        index={index}
                        showDate={chapter.spanDays}
                        onPickStock={onPickStock}
                        onPickSector={onPickSector}
                      />
                    ))}
                    {hiddenCount > 0 && (
                      <button
                        type="button"
                        className="news-load-more"
                        onClick={() => setExpandedChapters((prev) => ({ ...prev, [chapter.id]: true }))}
                      >
                        展开本线索其余 {hiddenCount} 条
                      </button>
                    )}
                  </section>
                );
              })}
            </div>
          </div>
        )}
      </div>

      {data && data.errors.length > 0 && (
        <footer className="news-source-errors">
          部分源获取失败：{data.errors.join("；")}
        </footer>
      )}
    </div>
  );
}

export default memo(RealtimeNewsPanelInner);
