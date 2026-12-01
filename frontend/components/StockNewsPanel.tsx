"use client";

import { memo, useEffect, useState } from "react";
import { getStockNews } from "@/lib/api";
import type { NewsItem } from "@/types";

/**
 * 个股近 7 日相关快讯（L3 反查块）：复盘这只票时，它本周上过几次快讯、什么性质。
 * 命中口径 = 标的片直接命名 或 标题/正文含公司名；历史池只保留 7 天。
 */
function StockNewsPanelInner({ symbol, name }: { symbol: string; name: string }) {
  const [items, setItems] = useState<NewsItem[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!symbol) return undefined;
    let alive = true;
    setLoading(true);
    getStockNews(symbol)
      .then((result) => {
        if (!alive) return;
        setItems(result.items || []);
        setTotal(result.total || 0);
      })
      .catch(() => {
        if (alive) {
          setItems([]);
          setTotal(0);
        }
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [symbol]);

  return (
    <section className="tool-panel stock-news-panel">
      <div className="flex flex-wrap items-end justify-between gap-2 mb-2">
        <div>

          <h3 className="section-title mt-1">近7日相关快讯 · {name || symbol}</h3>
        </div>
        <div className="stat-label">
          {loading ? "查询中…" : total > 0 ? `命中 ${total} 条${total > items.length ? `，显示最近 ${items.length} 条` : ""}` : "近7日无直接相关快讯"}
        </div>
      </div>
      {!loading && items.length === 0 && (
        <p className="text-sm text-gray-600">
          该股近 7 日没有被快讯直接点名——没有消息本身也是信息（无事件驱动）。
        </p>
      )}
      {items.length > 0 && (
        <ul className="stock-news-list">
          {items.map((item) => (
            <li key={`${item.source}-${item.timestamp}-${item.title}`}>
              <span className="stock-news-time">{item.pub_date ? item.pub_date.slice(5, 16) : "--"}</span>
              <span className="news-category-tag">{item.category}</span>
              <span className="stock-news-title" title={item.detail || item.title}>{item.title}</span>
              <span className="news-source" style={{ fontSize: 10 }}>{item.source}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export default memo(StockNewsPanelInner);
