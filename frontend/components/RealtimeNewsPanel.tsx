"use client";

import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent as ReactKeyboardEvent } from "react";
import { RefreshCw, Search, SlidersHorizontal, X } from "lucide-react";
import { getRealtimeNews } from "@/lib/api";
import { IS_DEMO_MODE } from "@/lib/demoSnapshot";
import { buildNewsChapters, newsDigest, OTHER_THEME, rangeLabelOf } from "@/lib/newsChapters";
import {
  formatCorroborationBadge,
  formatStockChipMeta,
  isBreakingItem,
  isFlashItem,
  mergeIncrementalNews,
  sourceColorOf,
} from "@/lib/newsTicker";
import NewsTickerView from "@/components/NewsTickerView";
import {
  createSmartAnnouncer,
  DEFAULT_NEWS_ALERT_SETTINGS,
  loadNewsAlertSettings,
  matchNewsWatch,
  saveNewsAlertSettings,
  type NewsAlertSettings,
  type VoiceTriggerLevel,
  type WatchStock,
} from "@/lib/newsWatch";
import type { NewsItem, NewsResponse } from "@/types";

/** 快讯视图形态：story=按线索讲故事（复盘），ticker=倒序电报流（盘中扫读） */
type NewsView = "story" | "ticker";
const VOICE_KEY = "gpgzt.news.watchVoice";
const VIEW_KEY = "gpgzt.news.view";
const EMPTY_WATCH: WatchStock[] = [];
/** 盘中增量游标轮询间隔（15s，仅在「今天」窗且已拿到游标时启用） */
const INCREMENTAL_POLL_MS = 15_000;

const VIEW_OPTIONS: Array<{ key: NewsView; label: string }> = [
  { key: "story", label: "故事章节" },
  { key: "ticker", label: "电报流" },
];

type NewsRange = "today" | "yesterday" | "3d" | "7d" | "all";

const RANGE_OPTIONS: Array<{ key: NewsRange; label: string }> = [
  { key: "today", label: "今天" },
  { key: "yesterday", label: "昨天" },
  { key: "3d", label: "近3天" },
  { key: "7d", label: "近7天" },
  { key: "all", label: "全部" },
];

const TRIGGER_OPTIONS: Array<{ value: VoiceTriggerLevel; label: string }> = [
  { value: "holding_or_flash", label: "持仓/自选 或 红标重要（推荐）" },
  { value: "holding_or_breaking", label: "仅持仓预警 或 特级突发" },
  { value: "watch_only", label: "仅复盘池 / 持仓命中" },
  { value: "all_focus", label: "全部新重点快讯（单轮≤3条）" },
];

const SPEECH_RATES: Array<1 | 1.2 | 1.4> = [1, 1.2, 1.4];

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

/** 分镜场景卡：一条快讯=一格画面，默认态紧凑扫读，点击展开正文与规则命中依据 */
function NewsSceneCard({
  item,
  watchHit,
  index,
  showDate = false,
  referenceDate,
  onPickStock,
  onPickSector,
}: {
  item: NewsItem;
  watchHit?: WatchStock;
  index: number;
  showDate?: boolean;
  referenceDate?: string;
  onPickStock?: (tsCode: string, name: string) => void;
  onPickSector?: (sector: string, family?: string | null) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const color = sourceColorOf(item.source);
  const corr = formatCorroborationBadge(item);
  const breaking = isBreakingItem(item);
  const flash = isFlashItem(item);
  const riskTag = item.risk_tags?.[0];
  // 合集拆条子项的正文在 provenance（2026-09-18 P2-12：注记不进匹配文本，
  // 展示侧仍可展开看到「选自」出处）
  const displayDetail = item.detail || item.provenance || "";
  const hasDetail = displayDetail.length > 0;
  const hasRuleTags = item.matched_entities.length > 0 || item.matched_signals.length > 0;
  const canExpand = hasDetail || hasRuleTags;
  // 同章前几张错峰入场；封顶 5 张，长章节末尾不用等
  const revealDelay = Math.min(index, 5) * 45;

  return (
    <article
      className={`news-scene ${canExpand ? "expandable" : ""} ${watchHit ? "wb-hit" : ""} ${flash ? "is-flash" : ""}`}
      data-reveal
      style={{ transitionDelay: `${revealDelay}ms` }}
      onClick={() => canExpand && setExpanded((v) => !v)}
    >
      <div className="news-scene-meta">
        <span className="news-dot" style={{ background: color }} />
        <span className="news-source" style={{ color }}>{item.source}</span>
        <span className="news-category-pill">{item.category}</span>
        {item.source_tier === "T0" && (
          <span className="news-t0-badge">T0实锤</span>
        )}
        {breaking && (
          <span className="news-breaking-badge">特级突发</span>
        )}
        {riskTag && (
          <span className="news-t0-risk" title={`风险标签：${item.risk_tags!.join(" / ")}`}>
            {riskTag}
          </span>
        )}
        {corr && (
          <span className="news-corroborate-badge" title={corr.title}>
            {corr.label}
          </span>
        )}
        <span className="news-time">{timeAgo(item.pub_date, showDate)}</span>
        <span className="news-scene-meta-right">
          {hasDetail && (
            <span className="news-scene-expand-hint">{expanded ? "收起" : "详情"}</span>
          )}
          {item.url && (
            <a
              href={item.url}
              target="_blank"
              rel="noopener noreferrer"
              className="news-link"
              onClick={(e) => e.stopPropagation()}
            >
              {item.source_tier === "T0" ? "公告 PDF ↗" : "原文 ↗"}
            </a>
          )}
        </span>
      </div>
      <p className={`news-title ${flash ? "is-flash" : ""}`}>{item.title}</p>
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
          {(item.stock_hits ?? []).map((hit) => {
            const meta = formatStockChipMeta(hit, referenceDate);
            const chipTitle = [
              `${hit.name}（${hit.ts_code}）`,
              meta.pctText ? `涨跌 ${meta.pctText}${meta.staleDateLabel ? `（${meta.staleDateLabel}收盘）` : ""}` : "",
              meta.streakLabel ? `身位 ${meta.streakLabel}` : "",
              "点击进个股复盘工作区",
            ].filter(Boolean).join(" · ");
            return (
              <button
                type="button"
                key={hit.ts_code}
                className="news-stock-tag"
                onClick={(e) => {
                  e.stopPropagation();
                  onPickStock?.(hit.ts_code, hit.name);
                }}
                title={chipTitle}
              >
                <span>{hit.name}</span>
                {meta.pctText && (
                  <span className={`news-stock-pct is-${meta.pctTone}`}>{meta.pctText}</span>
                )}
                {meta.streakLabel && (
                  <span className="news-stock-streak">{meta.streakLabel}</span>
                )}
                <span>↗</span>
              </button>
            );
          })}
        </div>
      )}
      {(item.t0_filings?.length ?? 0) > 0 && (
        <div className="news-t0-filings" aria-label="关联巨潮法定公告">
          {item.t0_filings!.map((filing) => (
            <div key={filing.id} className="news-t0-row">
              <span className="news-t0-badge">T0公告实锤</span>
              <span className="news-t0-time">{filing.pub_date ? filing.pub_date.slice(5, 16) : ""}</span>
              {(filing.risk_tags?.length ?? 0) > 0 && (
                <span className="news-t0-risk">{filing.risk_tags![0]}</span>
              )}
              <span className="news-t0-title" title={filing.detail || filing.title}>{filing.title}</span>
              {filing.url && (
                <a
                  href={filing.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="news-t0-link"
                  onClick={(e) => e.stopPropagation()}
                >
                  公告 PDF ↗
                </a>
              )}
            </div>
          ))}
        </div>
      )}
      {expanded && hasDetail && (
        <p className="news-detail">{displayDetail}</p>
      )}
      {expanded && hasRuleTags && (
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
      )}
    </article>
  );
}

function RealtimeNewsPanelInner({
  watchStocks = EMPTY_WATCH,
  onPickStock,
  onPickSector,
}: {
  watchStocks?: WatchStock[];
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
  const [storyNewestFirst, setStoryNewestFirst] = useState(true);
  const [activeChapterId, setActiveChapterId] = useState<string | null>(null);
  const [progress, setProgress] = useState(0);
  const [expandedChapters, setExpandedChapters] = useState<Record<string, boolean>>({});

  const stageRef = useRef<HTMLDivElement | null>(null);
  const fetchSeqRef = useRef(0);
  const latestSeqRef = useRef(0);
  const [watchOnly, setWatchOnly] = useState(false);
  const [voiceSince, setVoiceSince] = useState<number | null>(null);
  const [voiceAvailable, setVoiceAvailable] = useState(false);
  const [alertSettingsOpen, setAlertSettingsOpen] = useState(false);
  const [alertSettings, setAlertSettings] = useState<NewsAlertSettings>(DEFAULT_NEWS_ALERT_SETTINGS);
  const [mutedCount, setMutedCount] = useState(0);
  const [smartAnnouncer] = useState(() => createSmartAnnouncer({ maxPerBatch: 3 }));
  const pendingSpeech = useRef(new Set<SpeechSynthesisUtterance>());

  const watchHits = useMemo(() => {
    const hits = new Map<NewsItem, WatchStock>();
    for (const item of data?.items ?? []) {
      const hit = matchNewsWatch(item, watchStocks);
      if (hit) hits.set(item, hit);
    }
    return hits;
  }, [data, watchStocks]);

  // 严格遵守静态预渲染挂载门：localStorage 与 Web Speech API 仅在 useEffect 读取
  useEffect(() => {
    setAlertSettings(loadNewsAlertSettings());
    try {
      const savedView = localStorage.getItem(VIEW_KEY);
      if (savedView === "ticker" || savedView === "story") {
        setView(savedView);
      }
    } catch { /* 浏览器禁用存储时维持默认视图 */ }
    if (!window.speechSynthesis || !window.SpeechSynthesisUtterance) return;
    setVoiceAvailable(true);
    try {
      if (localStorage.getItem(VOICE_KEY) === "on") setVoiceSince(Date.now());
    } catch { /* 浏览器禁用存储时保持默认关闭 */ }
  }, []);

  const handleSelectView = useCallback((nextView: NewsView) => {
    setView(nextView);
    try {
      localStorage.setItem(VIEW_KEY, nextView);
    } catch { /* 静默降级 */ }
    stageRef.current?.scrollTo({ top: 0 });
  }, []);

  const updateAlertSettings = useCallback((patch: Partial<NewsAlertSettings>) => {
    setAlertSettings((prev) => {
      const next = { ...prev, ...patch };
      saveNewsAlertSettings(next);
      return next;
    });
  }, []);

  function toggleVoice() {
    const enabled = voiceSince === null;
    setVoiceSince(enabled ? Date.now() : null);
    try {
      localStorage.setItem(VOICE_KEY, enabled ? "on" : "off");
    } catch { /* 仍可在本次会话切换 */ }
  }

  function handleDesktopNotifyToggle(checked: boolean) {
    if (checked && typeof window !== "undefined" && "Notification" in window && Notification.permission === "default") {
      void Notification.requestPermission();
    }
    updateAlertSettings({ desktopNotify: checked });
  }

  function testVoiceSample() {
    if (!voiceAvailable) return;
    const utterance = new window.SpeechSynthesisUtterance("财经快讯语音播报测试，当前已启用两小时新颖度静音，持仓预警豁免。");
    utterance.lang = "zh-CN";
    utterance.rate = alertSettings.rate;
    try {
      window.speechSynthesis.cancel();
      window.speechSynthesis.speak(utterance);
    } catch { /* 静默忽略浏览器策略拒绝 */ }
  }

  useEffect(() => {
    if (voiceSince === null) return;
    const pending = pendingSpeech.current;
    return () => {
      if (!pending.size) return;
      pending.clear();
      window.speechSynthesis.cancel();
    };
  }, [voiceSince]);

  useEffect(() => {
    if (!data) return;
    const { announcements, suppressedCount } = smartAnnouncer(
      data.items,
      watchHits,
      voiceSince,
      alertSettings,
    );
    if (suppressedCount > 0) {
      setMutedCount((prev) => prev + suppressedCount);
    }
    if (!announcements.length) return;

    const pending = pendingSpeech.current;
    for (const msg of announcements) {
      if (voiceAvailable && voiceSince !== null) {
        const utterance = new window.SpeechSynthesisUtterance(msg.text);
        utterance.lang = "zh-CN";
        utterance.rate = alertSettings.rate;
        utterance.onend = utterance.onerror = () => { pending.delete(utterance); };
        pending.add(utterance);
        try {
          window.speechSynthesis.speak(utterance);
        } catch {
          pending.delete(utterance);
          setVoiceSince(null);
          setVoiceAvailable(false);
          break;
        }
      }
      if (
        alertSettings.desktopNotify
        && typeof window !== "undefined"
        && "Notification" in window
        && Notification.permission === "granted"
      ) {
        try {
          new Notification(msg.isHolding ? "持仓快讯预警" : "重点财经快讯", {
            body: msg.title,
          });
        } catch { /* 忽略不支持的桌面环境 */ }
      }
    }
  }, [data, watchHits, voiceSince, alertSettings, voiceAvailable, smartAnnouncer]);

  const normalizedKeyword = keyword.trim().toLowerCase();
  const matchingItems = useMemo(() => {
    const items = data?.items ?? [];
    // 2026-12-09 L2 进化审 P0-2：服务端已按 range 过滤全池，保留 withinRange 做前端兜底；
    // 移除粗暴 .slice(0, 200) 避免腰斩今天早盘快讯，章节与速览均基于全量 filteredItems 计算
    return items
      .filter((item) => withinRange(item.pub_date, range))
      .filter((item) => !normalizedKeyword || `${item.title} ${item.detail}`.toLowerCase().includes(normalizedKeyword));
  }, [data, normalizedKeyword, range]);
  const watchItems = useMemo(() => matchingItems.filter((item) => watchHits.has(item)), [matchingItems, watchHits]);
  const filteredItems = watchOnly ? watchItems : matchingItems;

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
        latestSeqRef.current = result.latest_seq ?? 0;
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

  const fetchIncremental = useCallback(async () => {
    if (IS_DEMO_MODE) return;
    const cursor = latestSeqRef.current;
    if (cursor <= 0 || range !== "today") return;
    const reqSeq = fetchSeqRef.current;
    try {
      const delta = await getRealtimeNews({ range: "today", since_seq: cursor });
      if (reqSeq !== fetchSeqRef.current) return;
      if (delta.latest_seq && delta.latest_seq > latestSeqRef.current) {
        latestSeqRef.current = delta.latest_seq;
      }
      setData((prev) => mergeIncrementalNews(prev, delta));
    } catch {
      /* 增量拉取偶发失败静默等待下一轮或 60s 全量校准 */
    }
  }, [range]);

  useEffect(() => {
    latestSeqRef.current = 0;
    fetchNews(range, false);
  }, [fetchNews, range]);

  // 兜底全量校准定时器（60s，对齐非盘中后端缓存；静态演示模式跳过后台轮询）
  useEffect(() => {
    if (IS_DEMO_MODE) return undefined;
    const timer = window.setInterval(() => {
      void fetchNews(range, false);
    }, 60_000);
    return () => clearInterval(timer);
  }, [fetchNews, range]);

  // 2026-12-20 P0：今日视图 15s 增量游标轮询（零闪烁合并新电报、新增印证源与 T0 法定公告）
  useEffect(() => {
    if (IS_DEMO_MODE || range !== "today") return undefined;
    const timer = window.setInterval(() => {
      void fetchIncremental();
    }, INCREMENTAL_POLL_MS);
    return () => clearInterval(timer);
  }, [range, fetchIncremental]);

  // 滚动揭示：视口内及以上的场景卡同步立即显现（杜绝从电报流切回故事章节时首屏卡片淡入卡死），
  // 下方长列表由 IntersectionObserver 一次性揭示；无 Observer 的老设备直接全显。
  useEffect(() => {
    const stage = stageRef.current;
    if (!stage || view !== "story") return;
    const nodes = stage.querySelectorAll<HTMLElement>("[data-reveal]:not(.is-revealed)");
    if (typeof IntersectionObserver === "undefined") {
      nodes.forEach((el) => el.classList.add("is-revealed"));
      return;
    }
    const stageBottom = stage.getBoundingClientRect().bottom;
    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting) {
            entry.target.classList.add("is-revealed");
            observer.unobserve(entry.target);
          }
        }
      },
      { root: stage, rootMargin: "0px 0px 40px 0px" },
    );
    nodes.forEach((el) => {
      if (el.getBoundingClientRect().top <= stageBottom + 40) {
        el.classList.add("is-revealed");
      } else {
        observer.observe(el);
      }
    });
    return () => observer.disconnect();
  }, [chapters, view, expandedChapters, storyNewestFirst]);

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
  }, [chapters, view]);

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
  }, [range, normalizedKeyword, watchOnly]);

  const CHAPTER_ITEM_FOLD = 40;
  const poolTotal = data?.pool_total ?? data?.total ?? 0;
  const referenceDate = data?.updated_at?.slice(0, 10) || "";
  const staleQuoteDate = data?.market_quote_date && referenceDate && data.market_quote_date !== referenceDate
    ? data.market_quote_date.slice(5)
    : null;

  return (
    <div className="realtime-news-panel">
      <header className="realtime-news-head">
        <div className="realtime-news-title-group">
          <span className="news-badge">快讯</span>
          <div>
            <strong>财经快讯</strong>
            <small>
              符合规则的重点信息 {filteredItems.length} 条
              {poolTotal > filteredItems.length ? ` · 历史池 ${poolTotal} 条` : ""}
              {data?.latest_seq ? ` · 游标 #${data.latest_seq}` : ""}
              {staleQuoteDate ? ` · 行情基准 ${staleQuoteDate}收盘` : ""}
              {normalizedKeyword && data ? ` · 搜索过滤` : ""}
              {data ? ` · 更新于 ${data.updated_at.slice(11, 16)}` : ""}
            </small>
          </div>
        </div>
        <div className="realtime-news-actions">
          <div className="wb-options" role="group" aria-label="快讯语音播报">
            {watchStocks.length > 0 && (
              <button type="button" aria-pressed={watchOnly} onClick={() => setWatchOnly(!watchOnly)}>
                仅看池内命中 ({watchItems.length})
              </button>
            )}
            <button
              type="button"
              aria-pressed={voiceSince !== null}
              onClick={toggleVoice}
              disabled={!voiceAvailable}
              title={voiceAvailable ? "按所选级别播报新到快讯（带 2h 新颖度静音，持仓豁免）" : "浏览器不支持语音播报"}
            >
              语音播报 · {voiceSince === null ? "关" : "开"}
            </button>
            <button
              type="button"
              aria-expanded={alertSettingsOpen}
              aria-pressed={alertSettingsOpen}
              onClick={() => setAlertSettingsOpen((v) => !v)}
              title="配置语音触发级别、语速与 2h 新颖度静音"
            >
              <SlidersHorizontal size={12} aria-hidden="true" />
              <span>播报设置</span>
            </button>
          </div>
          <div className="news-range-filter news-view-switch" role="tablist" aria-label="快讯视图切换">
            {VIEW_OPTIONS.map((option) => (
              <button
                key={option.key}
                type="button"
                role="tab"
                aria-selected={view === option.key}
                className={view === option.key ? "active" : ""}
                onClick={() => handleSelectView(option.key)}
                title={option.key === "story" ? "按关键字线索分章的故事流（复盘梳理）" : "时间倒序高密度电报流，秒级时间+原生红标（盘中扫读）"}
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

      {alertSettingsOpen && (
        <div className="news-alert-drawer" role="region" aria-label="盯盘播报防疲劳设置">
          <label className="news-alert-field">
            <span>触发级别</span>
            <select
              value={alertSettings.triggerLevel}
              onChange={(e) => updateAlertSettings({ triggerLevel: e.target.value as VoiceTriggerLevel })}
            >
              {TRIGGER_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>{opt.label}</option>
              ))}
            </select>
          </label>
          <div className="news-alert-field">
            <span>播报语速</span>
            <div className="news-range-filter" role="group" aria-label="播报语速选择">
              {SPEECH_RATES.map((rate) => (
                <button
                  key={rate}
                  type="button"
                  className={alertSettings.rate === rate ? "active" : ""}
                  onClick={() => updateAlertSettings({ rate })}
                >
                  {rate.toFixed(1)}x
                </button>
              ))}
            </div>
          </div>
          <label className="news-alert-check">
            <input
              type="checkbox"
              checked={alertSettings.noveltyMuteHours > 0}
              onChange={(e) => updateAlertSettings({ noveltyMuteHours: e.target.checked ? 2 : 0 })}
            />
            <span>2h 新颖度静音（同主线重复复述不重复播报，持仓预警豁免）</span>
          </label>
          <label className="news-alert-check">
            <input
              type="checkbox"
              checked={alertSettings.desktopNotify}
              onChange={(e) => handleDesktopNotifyToggle(e.target.checked)}
            />
            <span>桌面弹窗提醒</span>
          </label>
          <div className="news-alert-drawer-actions">
            {mutedCount > 0 && <small className="news-alert-muted-note">本次已静音防打扰 {mutedCount} 条</small>}
            <button type="button" className="news-ticker-chip" onClick={testVoiceSample} disabled={!voiceAvailable}>
              试听语音
            </button>
            <button type="button" className="news-ticker-chip" onClick={() => setAlertSettingsOpen(false)}>
              收起
            </button>
          </div>
        </div>
      )}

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
            {watchOnly ? "当前范围内暂无池内命中" : normalizedKeyword
              ? `没有匹配「${keyword.trim()}」的快讯`
              : "当前暂无符合规则的重点快讯"}
          </div>
        )}
        {data && filteredItems.length > 0 && view === "ticker" && (
          <NewsTickerView
            items={filteredItems}
            sources={data.sources}
            referenceDate={referenceDate}
            onPickStock={onPickStock}
            onPickSector={onPickSector}
          />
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
                    <p className="news-rail-keyword">线索总览</p>
                    <div className="news-rail-meta">
                      <span className="news-rail-range">{digest.total} 条 · {chapters.length} 线</span>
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

            {/* 右列：紧凑导读条 + 按线索分章的场景卡流（支持章内最新在前 / 时间正序切换） */}
            <div className="news-flow">
              <section className="news-opening" aria-label="开场速览">
                <div className="news-opening-top">
                  <div className="news-opening-headline">
                    <span className="news-opening-kicker">今日线索</span>
                    <h2 className="news-opening-day">{openingTitle}</h2>
                    <span className="news-opening-sub">
                      {digest.total} 条 · {digest.sourceCount} 源
                    </span>
                  </div>
                  <div className="news-opening-cta">
                    <div className="news-range-filter" role="group" aria-label="章节内排序">
                      <button
                        type="button"
                        className={storyNewestFirst ? "active" : ""}
                        onClick={() => setStoryNewestFirst(true)}
                      >
                        最新在前
                      </button>
                      <button
                        type="button"
                        className={!storyNewestFirst ? "active" : ""}
                        onClick={() => setStoryNewestFirst(false)}
                      >
                        时间正序
                      </button>
                    </div>
                    {chapters.length > 1 && (
                      <button
                        type="button"
                        className="news-ticker-chip"
                        onClick={() => scrollToChapter(chapters[chapters.length - 1].id)}
                      >
                        直抵末章 ↓
                      </button>
                    )}
                  </div>
                </div>
                {openingThemes.length > 0 && (
                  <div className="news-opening-chips">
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
              </section>

              {chapters.map((chapter) => {
                const orderedItems = storyNewestFirst ? [...chapter.items].reverse() : chapter.items;
                const isExpanded = Boolean(expandedChapters[chapter.id]);
                const visibleItems = !isExpanded && orderedItems.length > CHAPTER_ITEM_FOLD
                  ? orderedItems.slice(0, CHAPTER_ITEM_FOLD)
                  : orderedItems;
                const hiddenCount = orderedItems.length - visibleItems.length;
                return (
                  <section className="news-chapter" data-chapter-section={chapter.id} key={chapter.id}>
                    <header className="news-chapter-head">
                      <span className="news-chapter-keyword">{chapter.keyword}</span>
                      <span className="news-chapter-count">{chapter.items.length} 条</span>
                      <span className="news-chapter-range">{chapter.timeRange}</span>
                    </header>
                    {visibleItems.map((item, index) => (
                      <NewsSceneCard
                        key={`${item.id ?? ""}-${item.source}-${item.timestamp}-${item.title}`}
                        item={item}
                        watchHit={watchHits.get(item)}
                        index={index}
                        showDate={chapter.spanDays}
                        referenceDate={referenceDate}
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
