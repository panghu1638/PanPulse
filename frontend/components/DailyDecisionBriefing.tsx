"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { getDecisionWorkbench } from "@/lib/api";
import type { DecisionWorkbenchResponse, MarketOverview, ReviewPoolItem } from "@/types";

// ---- 复盘行动项排序：优先级加权 + 按池序稳定 ----

const ACTION_LABEL: Record<string, string> = {
  buy: "买入", add: "加仓", hold: "持有", reduce: "减仓",
  sell: "清仓", observe: "观察", set_stop: "设置防守价",
};

export function actionPriority(item: ReviewPoolItem): number {
  if (item.auto_stop_triggered) return 0;
  if (item.suggested_action === "sell") return 1;
  if (item.latest_position_status === "holding" && (item.active_stop_price <= 0 || !item.stop_order_confirmed)) return 2;
  if (item.suggested_action === "set_stop") return 3;
  if (item.suggested_action === "reduce") return 4;
  if (item.latest_position_status === "holding") return 5;
  if (item.priority === "focus") return 6;
  return 7;
}

export function sortActionItems(items: ReviewPoolItem[]): ReviewPoolItem[] {
  return [...items].sort((left, right) =>
    actionPriority(left) - actionPriority(right)
    || right.risk_score - left.risk_score
    || left.sort_order - right.sort_order,
  );
}


// ---- 判词分组 ----
// 进攻/防御态集合与排序规则统一在 lib/flowDirection（带单测）

// ---- 心态自检 ----

const CHECKLIST_GROUPS = [
  {
    title: "买入条件 ABC",
    hint: "全勾才进场，否则空仓",
    items: [
      "A · 目标板块涨幅进前3",
      "B · 龙头量比 >= 2",
      "C · 回踩5日线企稳 / 竞价高开 <= 3%",
    ],
  },
  {
    title: "仓位与风险",
    hint: "每条带数字门槛",
    items: [
      "止损位已写好（具体价格）",
      "风险回报比 >= 3:1（止损3% 目标9%）",
      "单只仓位 <= 30%",
      "同板块仓位 <= 50%",
    ],
  },
  {
    title: "执行纪律",
    hint: "机械执行，不判断",
    items: [
      "9:30-9:45 只观察（竞价明确除外）",
      "计划外的票不碰",
      "破防守价无条件走人",
    ],
  },
] as const;

const ALL_CHECK_ITEMS = CHECKLIST_GROUPS.flatMap((g) => g.items);
const CHECKLIST_GROUP_STARTS = CHECKLIST_GROUPS.map((_, gi) =>
  CHECKLIST_GROUPS.slice(0, gi).reduce((sum, group) => sum + group.items.length, 0),
);

// ---- 盘前心态自检：按交易日持久化 ----
// 勾了白勾问题：checks 初值恒全 false（SSR 安全），挂载后按当日 key 从
// localStorage 恢复；切换交易日自动换档，当日无记录 = 重新过一遍

export const MINDSET_CHECKS_STORAGE_PREFIX = "mindset-checks-";

export function mindsetChecksStorageKey(date: string): string {
  return `${MINDSET_CHECKS_STORAGE_PREFIX}${date}`;
}

/** 只接受与清单等长的布尔数组；空值/长度不符/类型不对/JSON 坏了一律回全 false */
export function parseStoredMindsetChecks(raw: string | null): boolean[] {
  const fresh = ALL_CHECK_ITEMS.map(() => false);
  if (!raw) return fresh;
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed) || parsed.length !== fresh.length) return fresh;
    if (!parsed.every((value) => typeof value === "boolean")) return fresh;
    return parsed as boolean[];
  } catch {
    return fresh;
  }
}

// ---- 辅助函数 ----

function actionFor(item: ReviewPoolItem): string {
  return item.auto_action_label || item.suggested_action_label
    || ACTION_LABEL[item.auto_action || item.suggested_action] || "观察";
}



function stopPrice(item: ReviewPoolItem): number {
  return item.auto_stop_price ?? item.active_stop_price ?? 0;
}

// ---- 持仓/候选行 ----
// 简报内嵌候选池=导航条：只留名称+行动色块+点击直达复盘池；防守/1R/上限
// 元数据与下方 ReviewPool 同屏双显，拆掉收窄（段头候选计数保留）

function ActionRow({ item, onPick }: { item: ReviewPoolItem; onPick: (item: ReviewPoolItem) => void }) {
  const action = item.auto_action || item.suggested_action || "observe";
  const needsStop = item.latest_position_status === "holding"
    && (item.active_stop_price <= 0 || !item.stop_order_confirmed);
  return (
    <button type="button" className="briefing-pool-nav-item" onClick={() => onPick(item)} title="点击直达复盘池">
      <span className="briefing-pool-nav-name">
        <b>{item.name || item.symbol}</b>
        <small>{item.symbol}</small>
      </span>
      <strong className={"briefing-token " + action + (needsStop ? " needs-stop" : "")}>
        {needsStop ? "补防守" : actionFor(item)}
      </strong>
    </button>
  );
}

// ---- 主组件 ----
// ---- 开盘场景 ----
// ---- 开盘场景 2.0 ----

function ScenarioGate({ indexRisk, indexKnown, sectorOk, sectorKnown }: {
  indexRisk: boolean;
  indexKnown: boolean;
  sectorOk: boolean;
  sectorKnown: boolean;
}) {
  const anyUnknown = !indexKnown || !sectorKnown;
  const pass = indexRisk && sectorOk;
  return (
    <div className={`playbook-gate ${anyUnknown ? "unknown" : pass ? "pass" : "fail"}`}>
      <span className="playbook-gate-title">
        {anyUnknown ? "闸门数据缺失：按观望处理" : pass ? "闸门通过：规则生效" : "闸门关闭：一律观望"}
      </span>
      <div className="playbook-gate-conditions">
        {/* 数据不可用必须与"真跌破"区分显示：渲染成确定性结论会误导 */}
        <span className={indexKnown ? (indexRisk ? "met" : "unmet") : "unknown"}>
          大盘{!indexKnown ? "5日线状态未知" : indexRisk ? "站上" : "跌破5日线"}
        </span>
        <span className={sectorKnown ? (sectorOk ? "met" : "unmet") : "unknown"}>
          板块{!sectorKnown ? "主线数据未知" : sectorOk ? "" : "未"}进涨幅/资金前5
        </span>
      </div>
      {!pass && <small className="playbook-gate-note">{anyUnknown ? "数据加载失败或未就绪，请勿据此处下结论" : "个股高开再漂亮也不进，等待解锁"}</small>}
    </div>
  );
}

function StockLevels({ items, mode, shared = false }: {
  items: ReviewPoolItem[];
  mode: "ma" | "stop";
  /** 共用行形态：闸门下独立一行（带底色与行名），场景内嵌形态不带 */
  shared?: boolean;
}) {
  const filtered = mode === "stop"
    ? items.filter((item) => stopPrice(item) > 0).slice(0, 4)
    : items.filter((item) => (item.auto_ma10 ?? item.auto_ma20) != null).slice(0, 4);
  if (filtered.length === 0) return null;
  return (
    <div className={"briefing-scenario-levels" + (shared ? " briefing-scenario-levels-shared" : "")}>
      {shared && <small className="briefing-scenario-levels-note">持仓防守价</small>}
      {filtered.map((item) => (
        <small key={item.id}>
          {item.name || item.symbol}
          {mode === "ma" && (item.auto_ma10 ?? item.auto_ma20) != null && ` 回踩${item.auto_ma10 ?? item.auto_ma20}`}
          {mode === "stop" && stopPrice(item) > 0 && ` 防守${stopPrice(item)}`}
        </small>
      ))}
    </div>
  );
}
interface Props {
  market: MarketOverview | null;
  pool: ReviewPoolItem[];
  date: string;
  onPickPool: (item: ReviewPoolItem) => void;
}

export default function DailyDecisionBriefing({ market, pool, date, onPickPool }: Props) {
  const [workbench, setWorkbench] = useState<DecisionWorkbenchResponse | null>(null);
  const [, setLoading] = useState(false);
  const [, setError] = useState("");
  const [checks, setChecks] = useState<boolean[]>(ALL_CHECK_ITEMS.map(() => false));
  const [openingCardOpen, setOpeningCardOpen] = useState(true);

  const loadWorkbench = useCallback(async (requestedDate: string) => {
    setLoading(true);
    setError("");
    try {
      setWorkbench(await getDecisionWorkbench(requestedDate));
    } catch (e) {
      setError((e as Error).message || "板块判词暂不可用");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (date) void loadWorkbench(date);
  }, [date, loadWorkbench]);

  // 盘前心态自检按日持久化：date 变化即从当日 key 恢复（无记录=全 false，
  // 每天重新过一遍）；勾选变更同步写回，state 与 localStorage 保持一致
  useEffect(() => {
    if (!date) return;
    let raw: string | null = null;
    try {
      raw = window.localStorage.getItem(mindsetChecksStorageKey(date));
    } catch {
      raw = null;
    }
    setChecks(parseStoredMindsetChecks(raw));
  }, [date]);

  const toggleCheck = useCallback((index: number, checked: boolean) => {
    setChecks((prev) => {
      const next = prev.map((value, i) => (i === index ? checked : value));
      if (date) {
        try {
          window.localStorage.setItem(mindsetChecksStorageKey(date), JSON.stringify(next));
        } catch {
          // localStorage 不可用（隐私模式/超配额）：降级为本次会话内状态
        }
      }
      return next;
    });
  }, [date]);


  const ordered = sortActionItems(pool);
  const candidateTotal = ordered
    .filter((item) => item.latest_position_status !== "holding" && item.status !== "done").length;
  const holdings = ordered.filter((item) => item.latest_position_status === "holding").slice(0, 5);
  const candidates = ordered
    .filter((item) => item.latest_position_status !== "holding" && item.status !== "done")
    .slice(0, 5);

  // 确认主线=判词引擎家族口径（共振确认：当日+5日+10日资金+价格+广度全确认）。
  // 雷达结构口径的宽桶（回流级也入桶）不再声称"确认"；workbench 不可用时回退后端口径。
  // 5日资金只加共振成员（decision_state=mainline），全成员加总会混入撤退成员的负流入
  const mainlineChips = useMemo(() => {
    const verdictFamilies = new Map<string, { fiveDay: number; members: string[]; pct: number | null }>();
    for (const item of workbench?.items || []) {
      if (item.family_state !== "mainline") continue;
      const family = item.family || item.sector;
      const entry = verdictFamilies.get(family) || { fiveDay: 0, members: [], pct: null };
      if (item.decision_state === "mainline") entry.fiveDay += item.direct_five_day_net_yi ?? 0;
      if (!entry.members.includes(item.sector_display || item.sector)) entry.members.push(item.sector_display || item.sector);
      entry.pct ??= item.current_sector_pct;
      verdictFamilies.set(family, entry);
    }
    if (verdictFamilies.size > 0) {
      return [...verdictFamilies.entries()]
        .sort((a, b) => b[1].fiveDay - a[1].fiveDay)
        .map(([name, info]) => ({
          name,
          five_day_net_yi: info.fiveDay,
          pct_chg: info.pct,
          member_count: info.members.length,
          members: info.members,
        }));
    }
    return market?.confirmed_mainlines || [];
  }, [workbench, market]);

  const allChecked = checks.every(Boolean);

  return (
    <section className="market-band daily-decision" aria-label="决策简报">
      {/* 今日确认主线 —— 判词引擎家族口径：共振确认（当日+5日+10日资金+价格+广度全确认）才算 */}
      {mainlineChips.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 px-4 py-2 bg-amber-50 border border-amber-200 rounded-md">
          <span className="text-xs font-semibold text-amber-800">今日确认主线</span>
          {(workbench?.items || []).length === 0 && (
            <small className="text-amber-600" title="判词工作台拉取失败，退回后端宽口径（回流级也入桶，不再声称确认）">口径已降级</small>
          )}
          {mainlineChips.map((m) => (
            <span
              key={m.name}
              className="inline-flex items-center gap-1 px-2 py-0.5 bg-white rounded border border-amber-200 text-xs text-gray-700"
              title={m.members?.length ? `家族成员：${m.members.join("、")}` : undefined}
            >
              {m.name}
              {(m.member_count || 1) > 1 && <b className="text-[10px] font-semibold text-amber-700">×{m.member_count}板</b>}
              {m.five_day_net_yi != null && (
                <em className={`not-italic font-mono text-[10px] ${m.five_day_net_yi >= 0 ? "text-up" : "text-down"}`}>
                  {m.five_day_net_yi > 0 ? "+" : ""}{m.five_day_net_yi.toFixed(0)}亿
                </em>
              )}
            </span>
          ))}
        </div>
      )}

      {/* 2. 候选池 */}
      <div className="risk-evidence-section-head">
        <div>
          <span className="eyebrow">01</span>
          <h3>候选池</h3>
        </div>
        <b className="text-sm text-gray-600" title={candidateTotal > 5 ? "简报只列前5只，完整队列见下方复盘池" : undefined}>
          {candidateTotal}{candidateTotal > 5 ? "（列前5）" : ""}
        </b>
      </div>
      {candidates.length === 0 ? (
        <p className="briefing-empty">复盘池暂无候选，请手动加入个股</p>
      ) : (
        <nav className="briefing-pool-nav" aria-label="候选池快捷入口">
          {candidates.map((item) => <ActionRow key={item.id} item={item} onPick={onPickPool} />)}
        </nav>
      )}

      {/* 3. 明日开盘应对卡 */}
      <div className="briefing-opening-card">
        <header className="briefing-opening-header" onClick={() => setOpeningCardOpen((v) => !v)}>
          <span className="eyebrow">02</span>
          <h3>明日开盘应对卡</h3>
          <small className="briefing-opening-hint">
            {openingCardOpen ? "点击收起" : "点击展开"}
          </small>
          <button
            type="button"
            className="briefing-opening-toggle"
            aria-label={openingCardOpen ? "收起" : "展开"}
          >
            {openingCardOpen ? "−" : "+"}
          </button>
        </header>
        {openingCardOpen && (
          <div className="briefing-opening-body">
            {/* 总闸门 */}
            <ScenarioGate
              indexRisk={market?.sh_index_risk?.status === "ready" && !market.sh_index_risk.below_ma5}
              indexKnown={market?.sh_index_risk?.status === "ready"}
              sectorOk={(mainlineChips.length > 0)}
              sectorKnown={Boolean(workbench || market)}
            />

            {/* 共用持仓防守价：高开/低开两场景原各渲一份相同内容，去重为闸门下方一行 */}
            <StockLevels items={holdings} mode="stop" shared />

            {/* 开盘四原则 */}
            <div className="briefing-scenario scenario-strong">
              <span className="briefing-scenario-tag">高开</span>
              <div className="briefing-scenario-rule">
                <p className="briefing-scenario-signal">高开看承接：高开高走拿着，高开不冲就走</p>
                <small className="briefing-scenario-avoid">卖飞永赚，格局是亏损之源</small>
              </div>
            </div>

            <div className="briefing-scenario scenario-risk">
              <span className="briefing-scenario-tag">低开</span>
              <div className="briefing-scenario-rule">
                <p className="briefing-scenario-signal">低开看修复：快速补缺口可留，不补就走</p>
                <small className="briefing-scenario-avoid">破防守价无条件离场</small>
              </div>
            </div>

            <div className="briefing-scenario scenario-neutral">
              <span className="briefing-scenario-tag">盘中</span>
              <div className="briefing-scenario-rule">
                <p className="briefing-scenario-signal">双峰破位卖：分时双顶不过前高 → 卖，破早盘低点 → 卖</p>
                <small className="briefing-scenario-avoid">弱则卖，不犹豫，不留念</small>
              </div>
            </div>

            <div className="briefing-scenario scenario-critical">
              <span className="briefing-scenario-tag">铁律</span>
              <div className="briefing-scenario-rule">
                <small>所有价位昨晚写死，盘中只比对不判断</small>
                <small>当日亏损 -1.5% 停手（优先级最高）</small>
              </div>
            </div>
          </div>
        )}
      </div>

      {/* 4. 盘前心态自检 */}
      <div className={"briefing-mindset" + (allChecked ? " passed" : "")}>
        <div className="risk-evidence-section-head">
          <div>
            <span className="eyebrow">03</span>
            <h3>盘前心态自检{allChecked ? " \u2014 已通过" : ""}</h3>
          </div>
        </div>
       <div className="briefing-mindset-checks">
          {CHECKLIST_GROUPS.map((group, gi) => {
            const start = CHECKLIST_GROUP_STARTS[gi];
            return (
                <div key={gi} className="briefing-check-group">
                  <div className="briefing-check-group-head">
                    <b>{group.title}</b>
                    <small>{group.hint}</small>
                  </div>
                  {group.items.map((label, ii) => {
                    const index = start + ii;
                    return (
                      <label key={index} className={"briefing-check" + (checks[index] ? " checked" : "")}>
                        <input
                          type="checkbox"
                          checked={checks[index]}
                          onChange={(e) => toggleCheck(index, e.target.checked)}
                        />
                        <span>{label}</span>
                      </label>
                    );
                  })}
                </div>
              );
            })}
       </div>
      </div>
    </section>
  );
}
