"use client";

/**
 * 席位显微镜抽屉（10-01-seat-scope R4）：龙虎榜席位级自由查。
 *
 * 三层视图共居一屉（Drawer 模式参照 SectorDrilldownDrawer：mask + 右侧
 * aside + 焦点圈禁 + Esc 逐层退出）：
 * 1. 搜索：席位名模糊匹配（防抖 300ms）→ 候选列表（归因 tier 标签/跟踪标记）
 * 2. 档案：hot_money 画像口径统计四格 + 窗口显性标注（capped_by_data 不隐瞒）
 *           + 近期动向（T+1 红涨绿跌）+ 加入/移出跟踪（写闸 403 = iPad 只读）
 * 3. 个股反查：该股窗口内每次上榜的席位明细，跟踪席位高亮、同票同日 ≥2
 *           跟踪买方标「合力」徽标
 *
 * 渲染纪律：零读钟零读 URL——所有日期/窗口来自响应数据，抽屉可被静态
 * 预渲染首帧（占位态）而不烧构建时刻。
 */
import { useEffect, useRef, useState } from "react";
import type {
  SeatProfileResponse, SeatScopeActivity, SeatScopeWindow, SeatSearchResponse,
  StockSeatsResponse,
} from "@/types";
import { addTrackedSeat, getSeatProfile, getSeatSearch, getStockSeats, removeTrackedSeat } from "@/lib/api";
import { flow, signed } from "../shared";

type DrawerView = "search" | "profile" | "stock";

const MIN_QUERY_CHARS = 2;
const SEARCH_DEBOUNCE_MS = 300;
/** 窗口档位（交易日）：默认 120=hot_money 画像口径，365=表保留期上限 */
const WINDOW_PRESETS = [30, 60, 120, 365] as const;

export default function SeatScopeDrawer({
  focusSeat,
  onClose,
  onTrackedChange,
}: {
  /** 打开时直接定位的席位名（跟踪 chips 点击传入）；null = 搜索起步 */
  focusSeat: string | null;
  onClose: () => void;
  /** 加入/移出跟踪成功后回调（父级刷新 chips 角标） */
  onTrackedChange: () => void;
}) {
  const [view, setView] = useState<DrawerView>(focusSeat ? "profile" : "search");
  const [days, setDays] = useState<number>(120);
  const [query, setQuery] = useState("");
  const [searchResult, setSearchResult] = useState<SeatSearchResponse | null>(null);
  const [searchLoading, setSearchLoading] = useState(false);
  const [searchError, setSearchError] = useState("");
  const [profileSeat, setProfileSeat] = useState(focusSeat || "");
  const [profile, setProfile] = useState<SeatProfileResponse | null>(null);
  const [profileLoading, setProfileLoading] = useState(Boolean(focusSeat));
  const [profileError, setProfileError] = useState("");
  const [stockCode, setStockCode] = useState("");
  const [stockRequest, setStockRequest] = useState("");
  const [stockSeats, setStockSeats] = useState<StockSeatsResponse | null>(null);
  const [stockLoading, setStockLoading] = useState(false);
  const [stockError, setStockError] = useState("");
  const [writeBusy, setWriteBusy] = useState(false);
  const [writeError, setWriteError] = useState<{ status?: number; message: string } | null>(null);
  const drawerRef = useRef<HTMLElement | null>(null);
  const closeRef = useRef<HTMLButtonElement | null>(null);

  // —— 搜索：防抖 + 竞态守卫（effect 重跑即作废旧请求） ——
  useEffect(() => {
    const text = query.trim();
    if (text.length < MIN_QUERY_CHARS) {
      setSearchResult(null);
      setSearchLoading(false);
      setSearchError("");
      return;
    }
    let alive = true;
    setSearchLoading(true);
    setSearchError("");
    const timer = window.setTimeout(() => {
      getSeatSearch(text, days)
        .then((result) => {
          if (!alive) return;
          setSearchResult(result);
        })
        .catch((error: Error) => {
          if (!alive) return;
          setSearchResult(null);
          setSearchError(error?.message || "席位搜索失败，请稍后重试");
        })
        .finally(() => {
          if (alive) setSearchLoading(false);
        });
    }, SEARCH_DEBOUNCE_MS);
    return () => {
      alive = false;
      window.clearTimeout(timer);
    };
  }, [query, days]);

  // —— 档案：选定席位加载（换窗口重拉） ——
  useEffect(() => {
    if (view !== "profile" || !profileSeat) return;
    let alive = true;
    setProfileLoading(true);
    setProfileError("");
    getSeatProfile(profileSeat, days)
      .then((result) => {
        if (!alive) return;
        setProfile(result);
      })
      .catch((error: Error) => {
        if (!alive) return;
        setProfile(null);
        setProfileError(error?.message || "席位档案获取失败，请稍后重试");
      })
      .finally(() => {
        if (alive) setProfileLoading(false);
      });
    return () => { alive = false; };
  }, [view, profileSeat, days]);

  // —— 个股反查：显式动作触发（提交输入/动向行点入） ——
  useEffect(() => {
    if (view !== "stock" || !stockRequest) return;
    let alive = true;
    setStockLoading(true);
    setStockError("");
    getStockSeats(stockRequest, days)
      .then((result) => {
        if (!alive) return;
        setStockSeats(result);
      })
      .catch((error: Error) => {
        if (!alive) return;
        setStockSeats(null);
        setStockError(error?.message || "个股席位反查失败，请稍后重试");
      })
      .finally(() => {
        if (alive) setStockLoading(false);
      });
    return () => { alive = false; };
  }, [view, stockRequest, days]);

  // —— 焦点圈禁 + Esc 逐层退出（SectorDrilldownDrawer 同款） ——
  useEffect(() => {
    const restoreFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    closeRef.current?.focus();
    const trapDrawerFocus = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        if (view !== "search") setView("search");
        else onClose();
        return;
      }
      if (event.key !== "Tab" || !drawerRef.current) return;
      const focusables = Array.from(
        drawerRef.current.querySelectorAll<HTMLElement>(
          "button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex='-1'])",
        ),
      ).filter((node) => node.offsetParent !== null);
      if (focusables.length === 0) return;
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      const active = document.activeElement;
      if (event.shiftKey && active === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && active === last) {
        event.preventDefault();
        first.focus();
      }
    };
    window.addEventListener("keydown", trapDrawerFocus);
    return () => {
      window.removeEventListener("keydown", trapDrawerFocus);
      restoreFocus?.focus();
    };
  }, [onClose, view]);

  const openSeatProfile = (seat: string) => {
    setProfileSeat(seat);
    setWriteError(null);
    setView("profile");
  };

  const openStockSeats = (code: string) => {
    const clean = code.trim();
    if (!clean) return;
    setStockCode(clean);
    setStockRequest(clean);
    setView("stock");
  };

  const submitStockLookup = () => {
    const clean = stockCode.trim();
    if (!clean) return;
    setStockRequest(clean);
    setView("stock");
  };

  const toggleTracked = async () => {
    if (!profile || writeBusy) return;
    setWriteBusy(true);
    setWriteError(null);
    try {
      if (profile.tracked) {
        // 归因别名场景：档案串可能只是名单里另一个营业部串的别名，
        // 移除必须走名单里的真实串（tracked_name），否则 404 断闭环
        await removeTrackedSeat(profile.tracked_name || profile.seat);
      } else {
        await addTrackedSeat(profile.seat);
      }
      onTrackedChange();
      // 写函数已作废 seat-scope: 缓存，这里重拉拿到 tracked 翻转后的档案
      const fresh = await getSeatProfile(profile.seat, days);
      setProfile(fresh);
    } catch (error) {
      setWriteError({
        status: (error as { status?: number }).status,
        message: (error as Error).message || "写入失败",
      });
    } finally {
      setWriteBusy(false);
    }
  };

  return (
    <div className="drill-mask" onClick={onClose} role="presentation">
      <aside
        ref={drawerRef}
        className="drill-drawer seat-scope-drawer"
        onClick={(event) => event.stopPropagation()}
        role="dialog"
        aria-modal={true}
        aria-label="席位显微镜"
      >
        <div className="drill-head">
          <div className="seat-scope-head-main">
            {view !== "search" && (
              <button type="button" className="drill-back" onClick={() => setView("search")}>
                ← 返回搜索
              </button>
            )}
            <h2>席位显微镜</h2>
            <small>
              {view === "search" ? "席位名模糊匹配 → 候选 → 档案"
                : view === "profile" ? (profile?.match ? `${profile.match.tier} · 归因${profile.match.confidence}` : "席位档案")
                : "个股反查 · 该股每次上榜的席位明细"}
            </small>
          </div>
          <button type="button" ref={closeRef} className="drill-close" onClick={onClose} aria-label="关闭">×</button>
        </div>

        <div className="seat-scope-window-bar">
          <span>统计窗口</span>
          {WINDOW_PRESETS.map((preset) => (
            <button
              key={preset}
              type="button"
              className={days === preset ? "active" : ""}
              onClick={() => setDays(preset)}
            >{preset}日</button>
          ))}
          {(view === "search" || view === "stock") && (
            <form
              className="seat-scope-stock-form"
              onSubmit={(event) => {
                event.preventDefault();
                submitStockLookup();
              }}
            >
              <span>个股反查</span>
              <input
                value={stockCode}
                onChange={(event) => setStockCode(event.target.value)}
                placeholder="6位代码，如 600100"
                aria-label="个股代码反查"
              />
              <button type="submit" disabled={stockLoading || !stockCode.trim()}>查席位</button>
            </form>
          )}
        </div>

        {view === "search" ? (
          <div className="seat-scope-search">
            <input
              className="seat-scope-search-input"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="席位名关键字（至少2字），如「太华路」「拉萨」"
              aria-label="搜索席位名"
              autoFocus
            />
            {searchResult && <SeatScopeWindowNote window={searchResult.window} />}
            {searchError && <div className="seat-scope-error" role="alert">{searchError}</div>}
            {query.trim().length < MIN_QUERY_CHARS ? (
              <div className="seat-scope-empty">
                输入至少{MIN_QUERY_CHARS}个字符开始模糊匹配；归因席位按公开归因聚合，陌生席位按营业部全名精确聚合。
              </div>
            ) : searchLoading ? (
              <div className="seat-scope-empty">搜索中…</div>
            ) : (searchResult?.candidates.length || 0) === 0 ? (
              <div className="seat-scope-empty">窗口内没有匹配的席位（龙虎榜只覆盖触发披露条件的个股）</div>
            ) : (
              <>
                <div className="seat-scope-list">
                  {searchResult!.candidates.map((candidate) => (
                    <button
                      key={candidate.seat}
                      type="button"
                      className="seat-scope-candidate"
                      onClick={() => openSeatProfile(candidate.seat)}
                      title={`查看 ${candidate.seat} 档案`}
                    >
                      <div className="seat-scope-candidate-main">
                        <strong>{candidate.seat}</strong>
                        <small>
                          {candidate.match ? `${candidate.match.tier} · 归因${candidate.match.confidence}` : "陌生席位"}
                          {" · "}窗口内上榜{candidate.appearance_days}日
                          {" · "}净额{flow(candidate.total_net_yi)}
                          {candidate.latest_trade_date ? ` · 最新${candidate.latest_trade_date}` : ""}
                        </small>
                      </div>
                      {candidate.tracked && <em className="seat-scope-tracked-tag">跟踪中</em>}
                    </button>
                  ))}
                </div>
                {searchResult!.truncated && (
                  <div className="seat-scope-truncated">仅显示前 {searchResult!.candidates.length} 条，输入更精确的关键字可缩小范围</div>
                )}
              </>
            )}
            <p className="seat-scope-foot">{searchResult?.source_label || "Tushare top_list/top_inst 龙虎榜明细（本地按日落库）"} · 席位归因为公开市场常用归因，不代表账户身份得到官方确认</p>
          </div>
        ) : view === "profile" ? (
          <div className="seat-scope-profile">
            {profileError && <div className="seat-scope-error" role="alert">{profileError}</div>}
            {profileLoading && !profile ? (
              <div className="seat-scope-empty">正在读取席位档案…</div>
            ) : profile ? (
              <>
                <div className="seat-scope-profile-head">
                  <div className="seat-scope-profile-title">
                    <h3>{profile.match ? profile.match.name : profile.seat}</h3>
                    <small title={profile.seat}>{profile.seat}</small>
                  </div>
                  <button
                    type="button"
                    className={`seat-scope-track-btn ${profile.tracked ? "is-tracked" : ""}`}
                    onClick={() => void toggleTracked()}
                    disabled={writeBusy}
                  >
                    {writeBusy ? "写入中…" : profile.tracked ? "移出跟踪" : "＋加入跟踪"}
                  </button>
                </div>
                {writeError && (
                  <div
                    className={`seat-scope-write-msg ${writeError.status === 403 ? "is-readonly" : "is-err"}`}
                    role="alert"
                  >
                    {seatTrackWriteMessage(writeError)}
                  </div>
                )}
                <SeatScopeWindowNote window={profile.window} />
                <div className="seat-scope-stats">
                  <div className="seat-scope-stat">
                    <span>样本次数</span>
                    <b>{profile.profile.sample_count}次</b>
                    <small>超额=减当日全部龙虎榜净买样本均值</small>
                  </div>
                  <div className="seat-scope-stat">
                    <span>T+1超额均值</span>
                    <b className={pctClass(profile.profile.avg_t1_excess_pct)}>
                      {profile.profile.avg_t1_excess_pct != null ? signed(profile.profile.avg_t1_excess_pct) : "待结算"}
                    </b>
                    <small>
                      {profile.profile.t1_win_rate_pct != null
                        ? `红盘率 ${profile.profile.t1_win_rate_pct.toFixed(0)}%`
                        : profile.profile.win_rate_note || ""}
                    </small>
                  </div>
                  <div className="seat-scope-stat">
                    <span>T+3超额均值</span>
                    <b className={pctClass(profile.profile.avg_t3_excess_pct)}>
                      {profile.profile.avg_t3_excess_pct != null ? signed(profile.profile.avg_t3_excess_pct) : "待结算"}
                    </b>
                    <small>减3倍当日基线</small>
                  </div>
                  <div className="seat-scope-stat">
                    <span>窗口买入次数</span>
                    <b>{profile.profile.window_buy_count}次</b>
                    <small>
                      {profile.profile.style_label}
                      {profile.profile.one_day_trip_rate != null
                        ? ` · 一日游${profile.profile.one_day_trip_rate.toFixed(0)}%`
                        : ""}
                    </small>
                  </div>
                </div>
                <div className="seat-scope-appearance">
                  上榜{profile.appearance.appearance_days}日 · {profile.appearance.record_count}条记录 · 买入股{profile.appearance.buy_stock_count}只 · 合计净额{flow(profile.appearance.total_net_yi)}
                  {profile.appearance.latest_trade_date ? ` · 最新上榜${profile.appearance.latest_trade_date}` : ""}
                </div>
                {profile.activities.length === 0 ? (
                  <div className="seat-scope-empty">窗口内该席位没有上榜记录</div>
                ) : (
                  <div className="seat-scope-activities">
                    <div className="seat-scope-block-caption">近期动向（最新{profile.activities.length}条 · 点个股名反查席位）</div>
                    {profile.activities.map((activity, index) => (
                      <ActivityRow
                        key={`${activity.trade_date}-${activity.ts_code}-${activity.seat}-${activity.period}-${index}`}
                        activity={activity}
                        onOpenStock={openStockSeats}
                      />
                    ))}
                  </div>
                )}
                <p className="seat-scope-foot">{profile.notes.join("；")}</p>
              </>
            ) : (
              <div className="seat-scope-empty">没有可展示的席位档案</div>
            )}
          </div>
        ) : (
          <div className="seat-scope-stock">
            {stockError && <div className="seat-scope-error" role="alert">{stockError}</div>}
            {stockLoading ? (
              <div className="seat-scope-empty">正在反查个股席位…</div>
            ) : stockSeats ? (
              <>
                <div className="seat-scope-profile-head">
                  <div className="seat-scope-profile-title">
                    <h3>{stockSeats.name || stockSeats.ts_code}</h3>
                    <small>
                      {stockSeats.ts_code}
                      {" · "}上榜{stockSeats.summary.list_day_count}日
                      {" · "}跟踪席位出现{stockSeats.summary.tracked_appearance_count}次
                      {" · "}合力日{stockSeats.summary.synergy_day_count}
                    </small>
                  </div>
                </div>
                <SeatScopeWindowNote window={stockSeats.window} />
                {!stockSeats.available ? (
                  <div className="seat-scope-empty">
                    {stockSeats.note || "该股在请求窗口内没有上榜记录"}
                    {stockSeats.has_history && days < 365 ? "（可把窗口切到 365 日再看）" : ""}
                  </div>
                ) : (
                  <div className="seat-scope-stock-days">
                    {stockSeats.days.map((day) => (
                      <div key={day.trade_date} className={`seat-scope-stock-day ${day.tracked ? "has-tracked" : ""}`}>
                        <div className="seat-scope-stock-day-head">
                          <strong>{day.trade_date}</strong>
                          <small title={day.reason}>{day.reason || "龙虎榜"}</small>
                          <span className={pctClass(day.pct_chg)}>
                            {day.pct_chg != null ? `当日${signed(day.pct_chg, 1)}` : "当日—"}
                          </span>
                          <span className={pctClass(day.t1_pct)}>
                            {day.t1_pct != null ? `T+1 ${signed(day.t1_pct, 1)}` : "T+1 待出"}
                          </span>
                          {day.tracked && <em className="seat-scope-tracked-tag">跟踪席位</em>}
                          {day.synergy && (
                            <em className="seat-scope-synergy" title={`同票同日 ≥2 个跟踪席位净买：${day.synergy_seats.join("、")}`}>
                              合力 · {day.synergy_seats.length}席位
                            </em>
                          )}
                        </div>
                        {day.seats.map((row, index) => (
                          <SeatRow
                            key={`${row.trade_date}-${row.ts_code}-${row.seat}-${row.period}-${index}`}
                            activity={row}
                          />
                        ))}
                      </div>
                    ))}
                  </div>
                )}
                <p className="seat-scope-foot">{stockSeats.notes.join("；")}</p>
              </>
            ) : (
              <div className="seat-scope-empty">输入个股代码后点「查席位」查看该股上榜席位明细</div>
            )}
          </div>
        )}
      </aside>
    </div>
  );
}

/** 写闸拒绝文案：403=远程只读（iPad 只读浏览，与 /watch 自选增删同一语义） */
export function seatTrackWriteMessage(error: { status?: number; message: string } | null): string {
  if (!error) return "";
  if (error.status === 403) {
    return `加入/移出跟踪仅限 Mac 本机，iPad 只读浏览（${error.message}）`;
  }
  return error.message;
}

/** 窗口显性标注：库内不足请求窗口时如实展示 capped_by_data + note，不伪造满窗 */
export function SeatScopeWindowNote({ window: win }: { window: SeatScopeWindow }) {
  const range = win.from_date && win.to_date ? `${win.from_date.slice(5)}~${win.to_date.slice(5)}` : "无采集日";
  return (
    <div className={`seat-scope-window ${win.capped_by_data ? "is-capped" : ""}`}>
      <span>窗口 {win.available_sessions}/{win.requested_days} 交易日 · {range}</span>
      {win.capped_by_data && win.note && <em role="note">{win.note}</em>}
    </div>
  );
}

/** 席位档案动向行：个股为主体（点个股名反查该股席位），席位分支名小字 */
function ActivityRow({
  activity,
  onOpenStock,
}: {
  activity: SeatScopeActivity;
  onOpenStock: (code: string) => void;
}) {
  return (
    <div className={`seat-scope-activity ${activity.tracked ? "is-tracked" : ""}`}>
      <div className="seat-scope-activity-main">
        <button
          type="button"
          className="seat-scope-activity-stock"
          onClick={() => onOpenStock(activity.ts_code)}
          title={`反查 ${activity.stock_name} 的上榜席位`}
        >
          {activity.stock_name}
        </button>
        <small>{activity.ts_code} · {activity.industry}</small>
        <small>{activity.trade_date}{activity.period ? ` · ${activity.period}` : ""}{activity.seat ? ` · ${activity.seat}` : ""}</small>
      </div>
      <div className="seat-scope-activity-side">
        <span className={`seat-scope-behavior ${activity.net_yi > 0 ? "buy" : activity.net_yi < 0 ? "sell" : "flat"}`}>
          {activity.behavior}
        </span>
        <small>{rankText(activity)}</small>
        <b className={activity.net_yi > 0 ? "text-up" : activity.net_yi < 0 ? "text-down" : ""}>
          {flow(activity.net_yi)}
        </b>
        <span className={pctClass(activity.t1_pct)}>
          {activity.t1_pct != null ? `T+1 ${signed(activity.t1_pct, 1)}` : "T+1 待出"}
        </span>
      </div>
    </div>
  );
}

/** 个股反查行：席位为主体（跟踪席位高亮），T+1 在上榜日头行统一展示 */
function SeatRow({ activity }: { activity: SeatScopeActivity }) {
  return (
    <div className={`seat-scope-activity is-seat-row ${activity.tracked ? "is-tracked" : ""}`}>
      <div className="seat-scope-activity-main">
        <strong className="seat-scope-activity-seat">
          {activity.tracked ? <em className="seat-scope-tracked-tag">跟踪</em> : null}
          {activity.seat}
        </strong>
        <small>
          {activity.period}
          {activity.direction ? ` · ${activity.direction}` : ""}
          {` · 买${activity.buy_yi.toFixed(2)}亿 / 卖${activity.sell_yi.toFixed(2)}亿`}
        </small>
      </div>
      <div className="seat-scope-activity-side">
        <span className={`seat-scope-behavior ${activity.net_yi > 0 ? "buy" : activity.net_yi < 0 ? "sell" : "flat"}`}>
          {activity.behavior}
        </span>
        <small>{rankText(activity)}</small>
        <b className={activity.net_yi > 0 ? "text-up" : activity.net_yi < 0 ? "text-down" : ""}>
          {flow(activity.net_yi)}
        </b>
      </div>
    </div>
  );
}

function rankText(activity: SeatScopeActivity) {
  const parts: string[] = [];
  if (activity.buy_rank != null) parts.push(`买${activity.buy_rank}`);
  if (activity.sell_rank != null) parts.push(`卖${activity.sell_rank}`);
  return parts.join(" / ") || "无排位";
}

function pctClass(value: number | null | undefined) {
  if (value == null || value === 0) return "";
  return value > 0 ? "text-up" : "text-down";
}
