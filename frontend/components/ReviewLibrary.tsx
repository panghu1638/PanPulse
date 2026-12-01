"use client";

import { useEffect, useMemo, useState } from "react";
import dayjs from "dayjs";
import type { Review } from "@/types";

interface Props {
  items: Review[];
  onOpen: (review: Review) => void;
}

const STATUS_LABEL = { watch: "观察", holding: "持仓", exited: "结束" };
const ACTION_LABEL = { observe: "观察", buy: "买入", add: "加仓", hold: "持有", reduce: "减仓", sell: "清仓" };
const EXIT_REASON_LABEL: Record<string, string> = {
  price_stop: "价格止损",
  time_stop: "时间止损",
  logic_invalid: "逻辑失效",
  take_profit: "止盈",
  manual: "主动退出",
};
const TOMORROW_PERMISSION_LABEL: Record<string, string> = {
  forbidden: "明日禁止开仓",
  observe: "明日只观察",
  trial: "明日允许试仓",
  normal: "明日正常试仓",
};

export default function ReviewLibrary({ items, onOpen }: Props) {
  const [view, setView] = useState<"list" | "calendar">("list");
  const [query, setQuery] = useState("");
  const [emotion, setEmotion] = useState("");
  const [setup, setSetup] = useState("");
  const [outcome, setOutcome] = useState("");
  const [fromDate, setFromDate] = useState("");
  const [toDate, setToDate] = useState("");
  const [selected, setSelected] = useState<Review | null>(items[0] || null);
  const [month, setMonth] = useState(dayjs(items[0]?.review_date || undefined).startOf("month"));
  const [selectedDate, setSelectedDate] = useState(items[0]?.review_date || "");

  useEffect(() => {
    if (!selected && items.length > 0) {
      setSelected(items[0]);
      setMonth(dayjs(items[0].review_date).startOf("month"));
      setSelectedDate(items[0].review_date);
    }
  }, [items, selected]);

  const emotions = useMemo(() => [...new Set(items.map((item) => item.emotion_cycle).filter(Boolean))] as string[], [items]);
  const setups = useMemo(() => [...new Set(items.map((item) => item.setup_type).filter(Boolean))] as string[], [items]);
  const filtered = useMemo(() => {
    const keyword = query.trim().toLowerCase();
    return items.filter((item) => {
      const searchText = [
        item.symbol, item.name, item.sector_name, item.tags, item.quick_summary,
        item.thesis, item.execution_plan, item.next_day_plan, item.trigger_condition,
      ].join(" ").toLowerCase();
      if (keyword && !searchText.includes(keyword)) return false;
      if (emotion && item.emotion_cycle !== emotion) return false;
      if (setup && item.setup_type !== setup) return false;
      if (fromDate && item.review_date < fromDate) return false;
      if (toDate && item.review_date > toDate) return false;
      if (outcome === "win" && !(item.result_r != null && item.result_r > 0)) return false;
      if (outcome === "loss" && !(item.result_r != null && item.result_r < 0)) return false;
      if (outcome === "open" && item.result_r != null) return false;
      return true;
    });
  }, [items, query, emotion, setup, outcome, fromDate, toDate]);

  // 筛选/换月后选中项可能已不在视图里：跟随筛选结果重置选中与日历高亮，
  // 否则 DAY RECORDS 面板停留在旧月选中日（常为空）造成"筛选失效"错觉
  useEffect(() => {
    setSelected((current) => {
      const stillVisible = filtered.some((item) => item.id === current?.id);
      if (stillVisible) return current;
      const next = filtered[0] || null;
      if (next) {
        setMonth(dayjs(next.review_date).startOf("month"));
        setSelectedDate(next.review_date);
      }
      return next;
    });
  }, [filtered]);

  const monthPrefix = month.format("YYYY-MM");
  const byDate = useMemo(() => {
    const map = new Map<string, Review[]>();
    filtered
      .filter((item) => item.review_date.startsWith(monthPrefix))
      .forEach((item) => map.set(item.review_date, [...(map.get(item.review_date) || []), item]));
    return map;
  }, [filtered, monthPrefix]);
  const firstWeekday = new Date(month.year(), month.month(), 1).getDay();
  const daysInMonth = month.daysInMonth();
  const calendarCells = Array.from({ length: 42 }, (_, index) => {
    const day = index - firstWeekday + 1;
    return day >= 1 && day <= daysInMonth ? day : null;
  });
  const selectedDateItems = byDate.get(selectedDate) || [];

  const clearFilters = () => {
    setQuery("");
    setEmotion("");
    setSetup("");
    setOutcome("");
    setFromDate("");
    setToDate("");
  };

  return (
    <section className="space-y-4">
      <header className="library-titlebar">
        <div>

          <h2 className="text-xl font-semibold mt-1">复盘库</h2>
        </div>
        <div className="flex items-center gap-3">
          <span
            className="text-sm text-gray-600"
            title={items.length >= 500 ? "接口每次最多返回500条最新记录，更早记录暂不可见" : undefined}
          >
            {filtered.length} / {items.length} 条{items.length >= 500 ? "（已达上限500）" : ""}
          </span>
          <div className="segmented compact" aria-label="复盘库视图">
            <button type="button" className={view === "list" ? "active" : ""} onClick={() => setView("list")}>列表</button>
            <button type="button" className={view === "calendar" ? "active" : ""} onClick={() => setView("calendar")}>日历</button>
          </div>
        </div>
      </header>

      <div className="library-filters">
        <input className="input library-search" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="搜索代码、名称、板块或标签" />
        <select className="input" value={emotion} onChange={(event) => setEmotion(event.target.value)}><option value="">全部情绪</option>{emotions.map((item) => <option key={item}>{item}</option>)}</select>
        <select className="input" value={setup} onChange={(event) => setSetup(event.target.value)}><option value="">全部模式</option>{setups.map((item) => <option key={item}>{item}</option>)}</select>
        <select className="input" value={outcome} onChange={(event) => setOutcome(event.target.value)}><option value="">全部结果</option><option value="win">盈利</option><option value="loss">亏损</option><option value="open">未结束</option></select>
        <input type="date" aria-label="开始日期" className="input" value={fromDate} onChange={(event) => setFromDate(event.target.value)} />
        <input type="date" aria-label="结束日期" className="input" value={toDate} onChange={(event) => setToDate(event.target.value)} />
        <button type="button" className="filter-clear" onClick={clearFilters}>清除</button>
      </div>

      {view === "list" ? (
        <div className="review-library-layout">
          <div className="library-list-panel">
            <div className="library-table-head">
              <span>日期</span><span>股票</span><span>情绪</span><span>板块阶段</span><span>模式</span><span>状态</span><span>执行</span><span>结果</span>
            </div>
            {filtered.length === 0 ? (
              <div className="library-empty">没有符合条件的复盘记录</div>
            ) : filtered.map((item) => {
              const active = selected?.id === item.id;
              return (
                <button type="button" key={item.id || `${item.symbol}-${item.review_date}`} className={`library-table-row ${active ? "active" : ""}`} onClick={() => setSelected(item)}>
                  <span className="font-mono text-xs text-gray-500">{item.review_date}</span>
                  <span className="min-w-0"><b className="block truncate">{item.name || item.symbol}</b><small>{item.symbol}</small></span>
                  <span>{item.emotion_cycle || "--"}</span>
                  <span>{item.sector_stage || "--"}</span>
                  <span>{item.setup_type || "--"}</span>
                  <span>{STATUS_LABEL[item.position_status || "watch"]}</span>
                  <span className="font-mono">{item.execution_score ?? "--"}</span>
                  <strong className={`font-mono ${item.result_r == null ? "" : item.result_r >= 0 ? "text-up" : "text-down"}`}>{item.result_r == null ? "--" : `${item.result_r > 0 ? "+" : ""}${item.result_r.toFixed(2)}R`}</strong>
                </button>
              );
            })}
          </div>
          <ReviewDetail review={selected} onOpen={onOpen} />
        </div>
      ) : (
        <div className="calendar-layout">
          <div className="calendar-panel">
            <div className="calendar-toolbar">
              <button type="button" onClick={() => setMonth(month.subtract(1, "month"))}>上一月</button>
              <strong>{month.format("YYYY年MM月")}</strong>
              <button type="button" onClick={() => setMonth(month.add(1, "month"))}>下一月</button>
            </div>
            <div className="calendar-week"><span>日</span><span>一</span><span>二</span><span>三</span><span>四</span><span>五</span><span>六</span></div>
            <div className="calendar-grid">
              {calendarCells.map((day, index) => {
                if (!day) return <div key={`empty-${index}`} className="calendar-day empty" />;
                const dateKey = `${monthPrefix}-${String(day).padStart(2, "0")}`;
                const records = byDate.get(dateKey) || [];
                const totalR = records.reduce((sum, item) => sum + (item.result_r || 0), 0);
                return (
                  <button type="button" key={dateKey} className={`calendar-day ${records.length ? totalR >= 0 ? "gain" : "loss" : ""} ${selectedDate === dateKey ? "selected" : ""}`} onClick={() => setSelectedDate(dateKey)}>
                    <span>{day}</span>
                    {records.length > 0 && <><b>{records.length}笔</b><strong>{totalR > 0 ? "+" : ""}{totalR.toFixed(2)}R</strong></>}
                  </button>
                );
              })}
            </div>
          </div>
          <div className="calendar-records">
            <div className="panel-header"><div><h3 className="section-title mt-1">{selectedDate || "选择日期"}</h3></div><span className="text-xs text-gray-600">{selectedDateItems.length} 条</span></div>
            {selectedDateItems.length === 0 ? <div className="library-empty">当天没有复盘记录</div> : selectedDateItems.map((item) => (
              <button type="button" key={item.id} className="calendar-record" onClick={() => setSelected(item)}>
                <span><b>{item.name || item.symbol}</b><small>{item.symbol}</small></span>
                <span>{item.setup_type || item.next_action ? ACTION_LABEL[item.next_action || "observe"] || item.next_action || "--" : "--"}</span>
                <strong className={item.result_r != null && item.result_r < 0 ? "text-down" : "text-up"}>{item.result_r == null ? "--" : `${item.result_r > 0 ? "+" : ""}${item.result_r.toFixed(2)}R`}</strong>
              </button>
            ))}
            {selected && <ReviewDetail review={selected} onOpen={onOpen} compact />}
          </div>
        </div>
      )}
    </section>
  );
}

function ReviewDetail({ review, onOpen, compact = false }: { review: Review | null; onOpen: (review: Review) => void; compact?: boolean }) {
  if (!review) return <aside className="library-detail"><div className="library-empty">选择一条记录查看详情</div></aside>;
  return (
    <aside className={`library-detail ${compact ? "compact" : ""}`}>
      <div className="flex items-start justify-between gap-3">
        <div><h3 className="text-lg font-semibold mt-1">{review.name || review.symbol}</h3><p className="text-xs text-gray-600 mt-1">{review.symbol} · {review.review_date}</p></div>
        <strong className={`font-mono text-lg ${review.result_r == null ? "" : review.result_r >= 0 ? "text-up" : "text-down"}`}>{review.result_r == null ? "--" : `${review.result_r > 0 ? "+" : ""}${review.result_r.toFixed(2)}R`}</strong>
      </div>
      <div className="detail-tags">
        {review.emotion_cycle && <span>{review.emotion_cycle}</span>}
        {review.sector_stage && <span>{review.sector_stage}</span>}
        {review.setup_type && <span>{review.setup_type}</span>}
        {review.exit_reason && <span>{EXIT_REASON_LABEL[review.exit_reason] || review.exit_reason}</span>}
        {review.discipline_violations?.trim() && <span className="text-red-700">纪律冲突</span>}
        {review.tomorrow_permission && <span>{TOMORROW_PERMISSION_LABEL[review.tomorrow_permission] || review.tomorrow_permission}</span>}
        <span>{ACTION_LABEL[review.next_action || "observe"] || review.next_action || "--"}</span>
      </div>
      <dl className="detail-grid">
        <div><dt>执行评分</dt><dd>{review.execution_score ?? "--"}</dd></div>
        <div><dt>逻辑状态</dt><dd>{review.logic_status === "invalid" ? "失效" : review.logic_status === "weakened" ? "变弱" : "有效"}</dd></div>
        <div><dt>触发价</dt><dd>{review.trigger_price ?? "--"}</dd></div>
        <div><dt>止损价</dt><dd>{review.stop_price ?? "--"}</dd></div>
        <div><dt>单票仓位</dt><dd>{review.current_position == null ? "--" : `${review.current_position}%`}</dd></div>
        <div><dt>单票满仓</dt><dd>{review.position_unit_amount == null ? "10万" : `${(review.position_unit_amount / 10000).toFixed(0)}万`}</dd></div>
        <div><dt>持有上限</dt><dd>{review.max_holding_days == null ? "--" : `${review.max_holding_days}日`}</dd></div>
        <div><dt>明日新增上限</dt><dd>{review.tomorrow_max_position == null ? "--" : `${review.tomorrow_max_position}%`}</dd></div>
        <div><dt>明日总策略</dt><dd>{review.tomorrow_action || "--"}</dd></div>
      </dl>
      <div className="detail-summary"><span>一句话复盘</span><p>{review.quick_summary || review.thesis || review.reason || "尚未填写"}</p></div>
      {(review.execution_plan || review.next_day_plan) && (
        <div className="detail-summary plan-detail-summary">
          <span>明日预案与当时想法</span>
          <p>{review.execution_plan || review.next_day_plan}</p>
        </div>
      )}
      {review.mistake_tags && <div className="detail-summary"><span>错误标签</span><p>{review.mistake_tags}</p></div>}
      {review.discipline_override_reason && <div className="detail-summary"><span>违反纪律仍执行的理由</span><p>{review.discipline_override_reason}</p></div>}
      {review.tomorrow_plan_reasons && <div className="detail-summary"><span>明日预案依据</span><p>{review.tomorrow_plan_reasons}</p></div>}
      <button type="button" className="btn w-full mt-5" onClick={() => onOpen(review)}>打开完整复盘</button>
    </aside>
  );
}
