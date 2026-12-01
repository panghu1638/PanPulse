"use client";

import { memo } from "react";

/**
 * 可点击个股名（9/6 拍板「不要 ↗ 图标，点击个股名字直达个股复盘」）：
 * 有 onPickStock 时名字本身可点（hover teal 下划线），未传时退化为纯文本
 * （嵌入场景零视觉变化）。StockReviewLink 的图标形态仅选股跟踪「代码↗」保留。
 */
function PickableStockNameInner({
  name,
  tsCode,
  onPickStock,
  className = "",
}: {
  name: string;
  tsCode: string;
  onPickStock?: (symbol: string, name: string) => void;
  className?: string;
}) {
  if (!onPickStock) return <span className={className}>{name}</span>;
  return (
    <button
      type="button"
      className={`pickable-stock-name ${className}`}
      title={`${name}（${tsCode.split(".")[0]}）· 点击进个股复盘`}
      aria-label={`${name}直达个股复盘`}
      onClick={() => onPickStock(tsCode.split(".")[0], name)}
    >
      {name}
    </button>
  );
}

const PickableStockName = memo(PickableStockNameInner);
export default PickableStockName;
