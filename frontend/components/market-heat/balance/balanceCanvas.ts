import type { BubbleSimNode } from "./balanceForce";
import {
  DELTA_TRAIL_MIN_PX,
  computeDeltaTrailOrigin,
  type BalanceColorMode,
  type BalanceLayoutMode,
  type CampClusterSummary,
} from "./balanceModel";

export interface RenderBalanceCanvasParams {
  ctx: CanvasRenderingContext2D;
  width: number;
  height: number;
  dpr: number;
  nodes: BubbleSimNode[];
  mode: BalanceLayoutMode;
  colorMode: BalanceColorMode;
  campClusters: CampClusterSummary[];
  selectedSector: string;
  hoveredSector: string;
  hasGroupFilter: boolean;
  /** 盘中特别版（2026-12-10）：隐藏「承」边框/双环/角标（主页默认 false，100% 兼容） */
  hideAbsorbingBadge?: boolean;
  /** 盘中特别版：底图文案改用「盘中暂定 · 收盘前可能重绘」口径 */
  intradayCopy?: boolean;
  /** 盘中特别版：气泡下层绘近 N 分钟位移尾迹（仅 intraday_delta 布局生效） */
  showTrails?: boolean;
  /** 盘中特别版：真实对比窗（分钟），驱动中轴「边际零轴（近Nm）」文案；0=无对比窗；默认 20 */
  compareWindowMinutes?: number;
}

const FONT_SANS = 'Inter, "PingFang SC", "Microsoft YaHei", sans-serif';
const FONT_MONO = '"SF Mono", ui-monospace, SFMono-Regular, Menlo, monospace';

function formatMetricBadge(node: BubbleSimNode, colorMode: BalanceColorMode): string {
  const d = node.datum;
  if (colorMode === "pct_chg") {
    if (!d.hasQuote) return "--";
    return `${d.pctChg >= 0 ? "+" : ""}${d.pctChg.toFixed(1)}%`;
  }
  if (colorMode === "flow_rate_pct") {
    return `${d.flowRatePct >= 0 ? "+" : ""}${d.flowRatePct.toFixed(1)}%`;
  }
  if (!d.hasQuote) return "--";
  return d.pullbackPct > 0 ? `-${d.pullbackPct.toFixed(1)}%` : "0.0%";
}

/** 气泡内副字：盘中特别版优先显近 20 分钟 Δ涨跌（Δ+1.2% / Δ-1.4%），其余沿用填色口径徽标。 */
function formatBubbleSubLabel(node: BubbleSimNode, colorMode: BalanceColorMode, mode: BalanceLayoutMode): string {
  if (mode === "intraday_delta" && node.datum.deltaPctChg != null) {
    const v = node.datum.deltaPctChg;
    if (Math.abs(v) < 0.05) return "Δ 0.0%";
    return `Δ${v > 0 ? "+" : "-"}${Math.abs(v).toFixed(1)}%`;
  }
  return formatMetricBadge(node, colorMode);
}

/**
 * 盘中特别版位移尾迹（绘在气泡下层）：
 * 向量 dx = node.targetX − origin.x（固定物理尺度，见 computeDeltaTrailOrigin），
 * 整体平移到气泡实际渲染位置——碰撞形变不改变尾迹长度与方向；
 * 位移 < DELTA_TRAIL_MIN_PX 不绘（防视觉噪点）；起点被气泡自身覆盖时亦不绘。
 */
function drawDeltaTrails(
  ctx: CanvasRenderingContext2D,
  nodes: BubbleSimNode[],
  width: number,
  height: number,
): void {
  for (const node of nodes) {
    const origin = computeDeltaTrailOrigin(node.datum, width, height);
    if (!origin) {
      node.datum.trailOriginX = null;
      node.datum.trailOriginY = null;
      continue;
    }
    const dx = node.targetX - origin.x;
    node.datum.trailOriginX = node.x - dx;
    node.datum.trailOriginY = node.y;
    if (Math.abs(dx) < DELTA_TRAIL_MIN_PX) continue;
    const dir = dx < 0 ? -1 : 1;
    const d = node.datum;
    const startX = node.x - dx;
    const endX = node.x - dir * (d.radius + 3);
    if ((endX - startX) * dir < 6) continue;
    // 左=急撤压盘（冷青）/ 右=脉冲回流（暖红），半透明不喧宾夺主
    const color = dir < 0 ? "rgba(22, 140, 124, 0.6)" : "rgba(200, 61, 61, 0.6)";
    ctx.save();
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.lineWidth = 1.4;
    ctx.setLineDash([4, 3]);
    ctx.beginPath();
    ctx.moveTo(startX, node.y);
    ctx.lineTo(endX - dir * 5, node.y);
    ctx.stroke();
    ctx.setLineDash([]);
    // 方向小箭头：指向气泡当前位置 = 20 分钟内的净位移方向
    ctx.beginPath();
    ctx.moveTo(endX, node.y);
    ctx.lineTo(endX - dir * 6, node.y - 3.5);
    ctx.lineTo(endX - dir * 6, node.y + 3.5);
    ctx.closePath();
    ctx.fill();
    // 起点空心小圆 = 20 分钟前的历史基准位置
    ctx.beginPath();
    ctx.arc(startX, node.y, 2.4, 0, Math.PI * 2);
    ctx.fillStyle = "#ffffff";
    ctx.fill();
    ctx.stroke();
    ctx.restore();
  }
}

function drawBackdrop(
  ctx: CanvasRenderingContext2D,
  width: number,
  height: number,
  mode: BalanceLayoutMode,
  campClusters: CampClusterSummary[],
  intradayCopy: boolean,
  compareWindowMinutes: number,
): void {
  // 冷灰/白底量化终端底色（拒绝暗黑霓虹）
  ctx.fillStyle = "#fbfcfd";
  ctx.fillRect(0, 0, width, height);

  // 细微辅助网格
  ctx.strokeStyle = "#eef1f4";
  ctx.lineWidth = 1;
  ctx.beginPath();
  for (let x = 80; x < width; x += 80) {
    ctx.moveTo(x, 0);
    ctx.lineTo(x, height);
  }
  for (let y = 76; y < height; y += 76) {
    ctx.moveTo(0, y);
    ctx.lineTo(width, y);
  }
  ctx.stroke();

  if (mode === "tug") {
    // 左侧轻绿/冷青压盘区、右侧轻暖红拉盘区
    ctx.fillStyle = "rgba(22, 140, 124, 0.032)";
    ctx.fillRect(0, 0, width * 0.5, height);
    ctx.fillStyle = "rgba(200, 61, 61, 0.032)";
    ctx.fillRect(width * 0.5, 0, width * 0.5, height);

    // 中央垂直零轴
    ctx.save();
    ctx.strokeStyle = "#94a3b8";
    ctx.lineWidth = 1.25;
    ctx.setLineDash([5, 4]);
    ctx.beginPath();
    ctx.moveTo(width * 0.5, 24);
    ctx.lineTo(width * 0.5, height - 16);
    ctx.stroke();
    ctx.restore();

    // 左右语义角标
    ctx.font = `600 11px ${FONT_SANS}`;
    ctx.fillStyle = "#137363";
    ctx.textAlign = "left";
    ctx.fillText("◀ 压盘 · 净流出 · 价涨钱出兑现", 14, 20);
    ctx.fillStyle = "#a93434";
    ctx.textAlign = "right";
    ctx.fillText("拉盘 · 主动回流 · 进攻主线 ▶", width - 14, 20);
    ctx.fillStyle = "#64748b";
    ctx.textAlign = "center";
    ctx.fillText("多空零轴", width * 0.5, 19);
    return;
  }

  if (mode === "intraday_delta") {
    // 盘中特别版：左冷青=急撤压盘兑现，右暖红=脉冲回流；中轴=近 20 分钟边际零轴（尾迹起点）
    ctx.fillStyle = "rgba(22, 140, 124, 0.032)";
    ctx.fillRect(0, 0, width * 0.5, height);
    ctx.fillStyle = "rgba(200, 61, 61, 0.032)";
    ctx.fillRect(width * 0.5, 0, width * 0.5, height);

    ctx.save();
    ctx.strokeStyle = "#94a3b8";
    ctx.lineWidth = 1.25;
    ctx.setLineDash([5, 4]);
    ctx.beginPath();
    ctx.moveTo(width * 0.5, 24);
    ctx.lineTo(width * 0.5, height - 16);
    ctx.stroke();
    ctx.restore();

    ctx.font = `600 11px ${FONT_SANS}`;
    ctx.fillStyle = "#137363";
    ctx.textAlign = "left";
    ctx.fillText("◀ 压盘 · 急撤兑现", 14, 20);
    ctx.fillStyle = "#a93434";
    ctx.textAlign = "right";
    ctx.fillText("脉冲回流 · 禁盲追 ▶", width - 14, 20);
    ctx.fillStyle = "#64748b";
    ctx.textAlign = "center";
    ctx.fillText(
      compareWindowMinutes > 0 ? `边际零轴（近${compareWindowMinutes}m）` : "边际零轴（无对比窗）",
      width * 0.5,
      19,
    );
    return;
  }

  if (mode === "pullback") {
    const band1 = height * 0.36;
    const band2 = height * 0.67;

    // 底部高回落警示带
    ctx.fillStyle = "rgba(185, 28, 28, 0.055)";
    ctx.fillRect(0, band2, width, height - band2);
    ctx.fillStyle = "rgba(217, 119, 6, 0.03)";
    ctx.fillRect(0, band1, width, band2 - band1);

    ctx.save();
    ctx.strokeStyle = "#d5dae0";
    ctx.setLineDash([4, 4]);
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(0, band1);
    ctx.lineTo(width, band1);
    ctx.moveTo(0, band2);
    ctx.lineTo(width, band2);
    ctx.stroke();
    ctx.restore();

    ctx.font = `600 11px ${FONT_SANS}`;
    ctx.textAlign = "left";
    ctx.fillStyle = "#475569";
    ctx.fillText(
      intradayCopy ? "峰值回落分层（盘中暂定 · 收盘前可能重绘）" : "稳健留存带（回落小 · 资金未吐）",
      12,
      20,
    );
    ctx.fillStyle = "#92400e";
    ctx.fillText("温和分歧带", 12, band1 + 16);
    ctx.fillStyle = "#991b1b";
    ctx.fillText(
      intradayCopy ? "冲高兑现警示带（盘中暂定 · 峰值为截至当前的前缀极值）" : "冲高兑现警示带（峰谷回落 / 主力回吐重灾区）",
      12,
      band2 + 16,
    );
    return;
  }

  if (mode === "camps") {
    for (const c of campClusters) {
      if (c.count === 0) continue;
      ctx.save();
      ctx.strokeStyle = "rgba(148, 163, 184, 0.38)";
      ctx.fillStyle = "rgba(241, 245, 249, 0.45)";
      ctx.lineWidth = 1;
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.arc(c.cx, c.cy, Math.min(width, height) * 0.13, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
      ctx.restore();
    }
    return;
  }

  // siphon: 同心圆轨道
  const cx = width * 0.5;
  const cy = height * 0.5 + 4;
  const maxOrbit = Math.min(width * 0.42, height * 0.42);
  const rings = [
    { r: maxOrbit * 0.42, fill: "rgba(200, 61, 61, 0.04)", stroke: "rgba(200, 61, 61, 0.28)", label: "核心虹吸圈（前40%成交额）" },
    { r: maxOrbit * 0.74, fill: "rgba(49, 95, 134, 0.025)", stroke: "rgba(100, 116, 139, 0.25)", label: "中轨轮动圈" },
    { r: maxOrbit * 1.04, fill: "transparent", stroke: "rgba(148, 163, 184, 0.22)", label: "外轨边缘" },
  ];
  for (let i = rings.length - 1; i >= 0; i -= 1) {
    const ring = rings[i];
    ctx.save();
    ctx.beginPath();
    ctx.ellipse(cx, cy, ring.r * 1.18, ring.r * 0.92, 0, 0, Math.PI * 2);
    if (ring.fill !== "transparent") {
      ctx.fillStyle = ring.fill;
      ctx.fill();
    }
    ctx.strokeStyle = ring.stroke;
    ctx.setLineDash(i === 0 ? [5, 3] : [3, 4]);
    ctx.lineWidth = i === 0 ? 1.4 : 1;
    ctx.stroke();
    ctx.restore();

    ctx.font = `600 10.5px ${FONT_SANS}`;
    ctx.fillStyle = i === 0 ? "#a93434" : "#64748b";
    ctx.textAlign = "center";
    ctx.fillText(ring.label, cx, cy - ring.r * 0.92 + 13);
  }
}

export function renderBalanceCanvas(params: RenderBalanceCanvasParams): void {
  const {
    ctx,
    width,
    height,
    dpr,
    nodes,
    mode,
    colorMode,
    campClusters,
    selectedSector,
    hoveredSector,
    hasGroupFilter,
    hideAbsorbingBadge = false,
    intradayCopy = false,
    showTrails = false,
    compareWindowMinutes = 20,
  } = params;

  ctx.save();
  ctx.scale(dpr, dpr);
  drawBackdrop(ctx, width, height, mode, campClusters, intradayCopy, compareWindowMinutes);
  if (showTrails && mode === "intraday_delta") {
    drawDeltaTrails(ctx, nodes, width, height);
  }

  // 先画未选中气泡，再画高亮/悬浮/选中气泡，避免标签被遮挡
  const sorted = [...nodes].sort((a, b) => {
    const score = (n: BubbleSimNode) =>
      (n.sector === selectedSector ? 4 : 0)
      + (n.sector === hoveredSector ? 3 : 0)
      + (n.datum.matchesGroup ? 1 : 0);
    return score(a) - score(b);
  });

  for (const node of sorted) {
    const d = node.datum;
    const isSelected = node.sector === selectedSector;
    const isHovered = node.sector === hoveredSector;
    // 「承」角标/边框可被盘中特别版隐藏（hideAbsorbingBadge）；主页默认照常渲染
    const showAbsorbing = d.isAbsorbing && !hideAbsorbingBadge;
    const dimmed = (hasGroupFilter && !d.matchesGroup) || (!d.inWorkbench && hasGroupFilter);
    const alpha = isSelected || isHovered ? 1 : dimmed ? 0.24 : d.inWorkbench ? 0.95 : 0.78;

    ctx.save();
    ctx.globalAlpha = alpha;

    // 1. 盘中最高点虚线外环（Peak Ghost Ring：冲高回落直觉，银行红翻绿呈「红环套绿芯」）
    if (d.ghostRadius != null && d.ghostColor) {
      ctx.save();
      ctx.beginPath();
      ctx.arc(node.x, node.y, d.ghostRadius, 0, Math.PI * 2);
      ctx.fillStyle = d.ghostColor === "#c83d3d" ? "rgba(200, 61, 61, 0.08)" : "rgba(180, 83, 9, 0.07)";
      ctx.fill();
      ctx.strokeStyle = d.ghostColor;
      ctx.lineWidth = isSelected || isHovered ? 2 : 1.4;
      ctx.setLineDash([4, 3]);
      ctx.stroke();
      ctx.restore();
    }

    // 2. 实心气泡主体
    ctx.beginPath();
    ctx.arc(node.x, node.y, d.radius, 0, Math.PI * 2);
    ctx.fillStyle = d.fillColor;
    ctx.fill();

    // 3. 边圈纪律语义（继承 QuadrantChart：主线实线粗橙圈 / 避险琥珀虚线圈 / 价涨钱出猩红双环）
    if (isSelected) {
      ctx.lineWidth = 2.8;
      ctx.strokeStyle = "#111827";
      ctx.stroke();
    } else if (d.decisionState === "mainline") {
      ctx.lineWidth = 2.6;
      ctx.strokeStyle = "#c2410c";
      ctx.stroke();
    } else if (d.isHaven) {
      ctx.save();
      ctx.lineWidth = 2;
      ctx.strokeStyle = "#b45309";
      ctx.setLineDash([4, 2.5]);
      ctx.stroke();
      ctx.restore();
    } else if (d.quotaDemoted) {
      ctx.save();
      ctx.lineWidth = 1.6;
      ctx.strokeStyle = "#94a3b8";
      ctx.setLineDash([3, 2.5]);
      ctx.stroke();
      ctx.restore();
    } else if (d.isDivergent) {
      ctx.lineWidth = 2;
      ctx.strokeStyle = "#be123c";
      ctx.stroke();
    } else if (showAbsorbing) {
      ctx.lineWidth = 2;
      ctx.strokeStyle = "#0369a1";
      ctx.stroke();
    } else {
      ctx.lineWidth = isHovered ? 1.8 : 1;
      ctx.strokeStyle = isHovered ? "#334155" : "rgba(15, 23, 42, 0.16)";
      ctx.stroke();
    }

    // 4. 价涨钱出（冲高兑现）猩红双环 + 角标「背」；跌中主动承接（价跌钱进）湛蓝双环 + 角标「承」
    if (d.isDivergent || showAbsorbing) {
      const isDiv = d.isDivergent;
      ctx.save();
      ctx.beginPath();
      ctx.arc(node.x, node.y, d.radius - 2.6, 0, Math.PI * 2);
      ctx.strokeStyle = isDiv ? "rgba(190, 18, 60, 0.72)" : "rgba(3, 105, 161, 0.72)";
      ctx.lineWidth = 1.1;
      ctx.stroke();

      const bx = node.x + d.radius * 0.72;
      const by = node.y - d.radius * 0.72;
      ctx.beginPath();
      ctx.arc(bx, by, 7.5, 0, Math.PI * 2);
      ctx.fillStyle = isDiv ? "#be123c" : "#0369a1";
      ctx.fill();
      ctx.strokeStyle = "#ffffff";
      ctx.lineWidth = 1.2;
      ctx.stroke();
      ctx.font = `700 8.5px ${FONT_SANS}`;
      ctx.fillStyle = "#ffffff";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(isDiv ? "背" : "承", bx, by + 0.5);
      ctx.restore();
    }

    // 5. 气泡内文字（根据半径自适应字号与行数）
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillStyle = d.textColor;

    const maxChars = d.radius >= 38 ? 6 : d.radius >= 28 ? 5 : d.radius >= 21 ? 4 : 3;
    const label = d.sectorDisplay.length > maxChars
      ? `${d.sectorDisplay.slice(0, maxChars - 1)}…`
      : d.sectorDisplay;

    if (d.radius >= 24) {
      const nameSize = d.radius >= 38 ? 12 : 10.5;
      ctx.font = `700 ${nameSize}px ${FONT_SANS}`;
      ctx.fillText(label, node.x, node.y - 6);

      ctx.font = `600 9.5px ${FONT_MONO}`;
      ctx.fillText(formatBubbleSubLabel(node, colorMode, mode), node.x, node.y + 7);
    } else if (d.radius >= 16) {
      ctx.font = `600 9.5px ${FONT_SANS}`;
      ctx.fillText(label, node.x, node.y);
    }

    ctx.restore();
  }

  // 九大阵营星团铭牌绘在气泡之上并附半透明白底胶囊，防止被邻近气泡遮挡
  if (mode === "camps") {
    const ringR = Math.min(width, height) * 0.13;
    ctx.font = `700 10.5px ${FONT_SANS}`;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    for (const c of campClusters) {
      if (c.count === 0) continue;
      const netStr = `${c.netYi >= 0 ? "+" : ""}${c.netYi.toFixed(0)}亿`;
      const text = `${c.title} · ${netStr} (${c.amountSharePct.toFixed(0)}%)`;
      const textW = ctx.measureText(text).width;
      const pillW = textW + 12;
      const pillH = 18;
      const px = Math.min(width - pillW * 0.5 - 6, Math.max(pillW * 0.5 + 6, c.cx));
      const py = Math.max(14, c.cy - ringR - 9);

      ctx.save();
      ctx.fillStyle = "rgba(255, 255, 255, 0.92)";
      ctx.strokeStyle = "rgba(203, 213, 225, 0.95)";
      ctx.lineWidth = 1;
      const rx = px - pillW * 0.5;
      const ry = py - pillH * 0.5;
      const rr = pillH * 0.5;
      ctx.beginPath();
      ctx.moveTo(rx + rr, ry);
      ctx.arcTo(rx + pillW, ry, rx + pillW, ry + pillH, rr);
      ctx.arcTo(rx + pillW, ry + pillH, rx, ry + pillH, rr);
      ctx.arcTo(rx, ry + pillH, rx, ry, rr);
      ctx.arcTo(rx, ry, rx + pillW, ry, rr);
      ctx.closePath();
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = c.accent;
      ctx.fillText(text, px, py + 0.5);
      ctx.restore();
    }
  }

  ctx.restore();
}

export function hitTestBubble(
  nodes: BubbleSimNode[],
  x: number,
  y: number,
): BubbleSimNode | null {
  // 反向遍历保证优先命中上层气泡
  for (let i = nodes.length - 1; i >= 0; i -= 1) {
    const n = nodes[i];
    const dx = x - n.x;
    const dy = y - n.y;
    const hitR = n.datum.radius + 2;
    if (dx * dx + dy * dy <= hitR * hitR) {
      return n;
    }
  }
  return null;
}
