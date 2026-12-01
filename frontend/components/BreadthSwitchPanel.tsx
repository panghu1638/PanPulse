"use client";

import { useEffect, useState } from "react";
import { ChevronRight } from "lucide-react";
import { getScreenerBreadthSwitch, type BreadthSwitchResponse, type BreadthSwitchState } from "@/lib/api";
import { breadthStatLine, breadthTodayBadge } from "./breadthSwitchModel";

const STATES: BreadthSwitchState[] = ["开", "关", "未知"];

/** 宽度开关·前向验证（2026-11-19）：只标注不拦截；取数失败静默降级，不影响页面其它部分。 */
export default function BreadthSwitchPanel() {
  const [data, setData] = useState<BreadthSwitchResponse | null>(null);
  const [failed, setFailed] = useState(false);
  const [open, setOpen] = useState(false);
  const [detailOpen, setDetailOpen] = useState(false);

  useEffect(() => {
    let alive = true;
    // Promise.resolve().then 包一层：同步抛错/返回非 Promise 也落到 catch
    void Promise.resolve()
      .then(() => getScreenerBreadthSwitch())
      .then((res) => {
        if (!alive) return;
        if (!res || !res.today) throw new Error("empty");
        setData(res);
        setFailed(false);
      })
      .catch(() => {
        if (alive) setFailed(true);
      });
    return () => {
      alive = false;
    };
  }, []);

  const total = data?.total ?? {};
  const forwardStart = data?.params?.forward_start ?? "—";

  return (
    <section className="stk-panel">
      <div className="stk-ov-head">
        <button
          type="button"
          className="stk-day-head"
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
          title="10日均上涨家数占比≥50%=开：按开关分两本账攒前向样本，预注册裁决；只标注不拦截"
        >
          <ChevronRight size={14} className={`stk-day-chevron ${open ? "is-open" : ""}`} aria-hidden="true" />
          <span className="stk-day-head-date"><span>宽度开关 · 前向验证</span></span>
          <span className="stk-day-head-stats">
            {failed ? (
              <span className="stk-cap-meta">暂不可用</span>
            ) : data ? (
              <>
                <span className="stk-regime-badge">{breadthTodayBadge(data.today)}</span>
                <span>{data.date || "—"}</span>
              </>
            ) : (
              <span className="stk-cap-meta">读取中...</span>
            )}
            <span className="stk-cap-meta">只标注不拦截</span>
          </span>
        </button>
      </div>
      {open && data && !failed && (
        <div className="stk-overview">
          <p className="stk-footnote">
            {data.verdict?.text || "—"}。前向期自 {forwardStart} 起计；之前为回测期·样本内，不计裁决。指标=T+2 终局超额，现役器在池样本（剔影子/旧规/一字）。
          </p>
          {STATES.map((s) => (
            <div key={s} className="stk-ov-row">
              <div className="stk-ov-line">
                <span className="stk-tag">{s}</span>
                <span className="stk-cap-meta">前向：{breadthStatLine(total.forward?.[s])}</span>
                <span className="stk-cap-meta">回测：{breadthStatLine(total.backtest?.[s])}</span>
              </div>
            </div>
          ))}
          <button type="button" className="stk-table-link" onClick={() => setDetailOpen((v) => !v)}>
            {detailOpen ? "收起分器明细" : "展开分器明细"}
          </button>
          {detailOpen &&
            data.per_screener.map((row) => (
              <div key={row.screener_id} className="stk-ov-row">
                <div className="stk-ov-line">
                  <span className="stk-table-no">{row.screener_id}</span>
                  {row.name}
                  <span className="stk-cap-meta">前向开：{breadthStatLine(row.forward?.["开"])}</span>
                  <span className="stk-cap-meta">回测开：{breadthStatLine(row.backtest?.["开"])}</span>
                  <span className="stk-cap-meta">回测关：{breadthStatLine(row.backtest?.["关"])}</span>
                </div>
              </div>
            ))}
        </div>
      )}
    </section>
  );
}
