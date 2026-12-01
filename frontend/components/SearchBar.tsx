"use client";
import { useState } from "react";
import { searchStocks } from "@/lib/api";
import type { Stock } from "@/types";

export default function SearchBar({ onSelect }: { onSelect: (s: Stock) => void }) {
  const [kw, setKw] = useState("");
  const [res, setRes] = useState<Stock[]>([]);
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState("");

  async function onSearch() {
    if (!kw.trim()) return;
    setLoading(true);
    setErr("");
    try {
      const data = await searchStocks(kw.trim());
      setRes(data);
      setOpen(true);
      if (data.length === 0) setErr("没找到匹配的股票");
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="relative w-72 max-w-full">
      <div className="flex gap-2">
        <input
          className="input flex-1"
          value={kw}
          onChange={(e) => {
            setKw(e.target.value);
            setOpen(false);
          }}
          onKeyDown={(e) => e.key === "Enter" && onSearch()}
          placeholder="股票 / ETF 代码或名称"
        />
        <button className="btn btn-light" onClick={onSearch} disabled={loading}>
          {loading ? "..." : "搜索"}
        </button>
      </div>
      {err && <div className="text-xs text-red-500 mt-1">{err}</div>}
      {open && res.length > 0 && (
        <ul className="absolute z-20 mt-1 w-full bg-white text-gray-900 border border-gray-200 rounded shadow-lg max-h-72 overflow-auto">
          {res.map((s) => (
            <li
              key={s.ts_code}
              onClick={() => {
                onSelect(s);
                setOpen(false);
                setKw("");
                setRes([]);
              }}
              className="px-3 py-2 cursor-pointer hover:bg-blue-50 flex items-center gap-2 text-sm"
            >
              <b className="w-16 text-gray-900">{s.symbol}</b>
              <span className="flex-1 min-w-0 truncate text-gray-900">{s.name}</span>
              <span className="max-w-20 truncate text-gray-600 text-xs">
                {s.asset_type === "etf" ? `${s.area || ""} ETF`.trim() : s.industry}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
