/**
 * d3-force 最小子集薄封装（仅导入 forceSimulation / forceX / forceY / forceCollide）：
 * - 确定性 randomSource（无 flaky 抖动）
 * - 切换布局 / 时间帧时原地复用节点坐标做平滑形变（Layout Morphing）
 * - 严格暴露 stop()，切离 Tab 或页面隐藏时立刻停止定时器，避免主页性能回归
 */
import {
  forceCollide,
  forceSimulation,
  forceX,
  forceY,
  type Simulation,
  type SimulationNodeDatum,
} from "d3-force";
import {
  clamp,
  computeLayoutTarget,
  type BalanceBubbleDatum,
  type BalanceLayoutMode,
  type CampClusterSummary,
} from "./balanceModel";

export interface BubbleSimNode extends SimulationNodeDatum {
  sector: string;
  datum: BalanceBubbleDatum;
  x: number;
  y: number;
  vx: number;
  vy: number;
  targetX: number;
  targetY: number;
  collideRadius: number;
}

function createSeededRandom(seed = 20261208): () => number {
  let state = seed >>> 0;
  return () => {
    state = (Math.imul(1664525, state) + 1013904223) >>> 0;
    return state / 4294967296;
  };
}

export class BalanceForceEngine {
  private simulation: Simulation<BubbleSimNode, undefined> | null = null;
  private nodes: BubbleSimNode[] = [];
  private width = 760;
  private height = 460;

  public getNodes(): BubbleSimNode[] {
    return this.nodes;
  }

  public update(params: {
    bubbles: BalanceBubbleDatum[];
    mode: BalanceLayoutMode;
    width: number;
    height: number;
    campClusters?: CampClusterSummary[];
    onTick: (nodes: BubbleSimNode[]) => void;
    /** true=冷启动预跑若干 tick 迅速收敛；false=平滑形变动画 */
    warmup?: boolean;
  }): BubbleSimNode[] {
    const { bubbles, mode, width, height, campClusters, onTick, warmup = false } = params;
    this.width = Math.max(320, width);
    this.height = Math.max(300, height);

    const prevBySector = new Map<string, BubbleSimNode>();
    for (const node of this.nodes) {
      prevBySector.set(node.sector, node);
    }

    const nextNodes: BubbleSimNode[] = bubbles.map((datum, idx) => {
      const target = computeLayoutTarget(
        datum,
        idx,
        bubbles,
        mode,
        this.width,
        this.height,
        campClusters,
      );
      const prev = prevBySector.get(datum.sector);
      const collideRadius = Math.max(datum.radius, datum.ghostRadius ?? datum.radius) + 3;
      return {
        sector: datum.sector,
        datum,
        x: prev ? clamp(prev.x, collideRadius, this.width - collideRadius) : target.x,
        y: prev ? clamp(prev.y, collideRadius + 16, this.height - collideRadius - 12) : target.y,
        vx: prev ? prev.vx * 0.35 : 0,
        vy: prev ? prev.vy * 0.35 : 0,
        targetX: target.x,
        targetY: target.y,
        collideRadius,
      };
    });

    this.nodes = nextNodes;
    this.stop();

    if (nextNodes.length === 0) {
      onTick([]);
      return [];
    }

    const fx = forceX<BubbleSimNode>((d) => d.targetX).strength((d) => {
      const idx = bubbles.indexOf(d.datum);
      return computeLayoutTarget(d.datum, Math.max(0, idx), bubbles, mode, this.width, this.height, campClusters).strengthX;
    });
    const fy = forceY<BubbleSimNode>((d) => d.targetY).strength((d) => {
      const idx = bubbles.indexOf(d.datum);
      return computeLayoutTarget(d.datum, Math.max(0, idx), bubbles, mode, this.width, this.height, campClusters).strengthY;
    });
    const collide = forceCollide<BubbleSimNode>((d) => d.collideRadius).strength(0.88).iterations(2);

    const sim = forceSimulation<BubbleSimNode>(nextNodes)
      .randomSource(createSeededRandom())
      .velocityDecay(0.42)
      .alphaDecay(0.055)
      .alphaMin(0.015)
      .force("x", fx)
      .force("y", fy)
      .force("collide", collide);

    // 边界钳制，防止气泡飞出画布
    const clampBounds = () => {
      const topPad = mode === "pullback" ? 30 : 28;
      const botPad = 24;
      for (const n of nextNodes) {
        const pad = n.collideRadius + 4;
        n.x = clamp(n.x, pad, this.width - pad);
        n.y = clamp(n.y, topPad + n.collideRadius, this.height - botPad - n.collideRadius);
      }
    };

    if (warmup) {
      sim.stop();
      for (let i = 0; i < 48; i += 1) {
        sim.tick();
        clampBounds();
      }
      onTick(nextNodes);
      // 保留小能量做微收尾，让交互切换更顺滑
      sim.alpha(0.22).on("tick", () => {
        clampBounds();
        onTick(nextNodes);
      }).restart();
    } else {
      sim.alpha(0.62).on("tick", () => {
        clampBounds();
        onTick(nextNodes);
      });
    }

    this.simulation = sim;
    return nextNodes;
  }

  public stop(): void {
    if (this.simulation) {
      this.simulation.stop();
      this.simulation.on("tick", null);
      this.simulation = null;
    }
  }
}
