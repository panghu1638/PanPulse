/** 复盘预案文本（execution_plan）与表单字段的双向解析。
 *
 * 格式：`当前想法：…\n高开怎么办：…` 每段以「标签：」起头，正文可多行。
 * 无标签的自由文本（旧记录 next_day_plan 兜底、或用户手写）归入 0 号字段。
 */

const THOUGHT_LABEL = "当前想法";
const SCENE_LABELS = ["高开怎么办", "低开怎么办", "平开怎么办", "大盘走弱 / 科技股跌", "放弃条件"];
const ALL_LABELS = [THOUGHT_LABEL, ...SCENE_LABELS];

export { THOUGHT_LABEL, SCENE_LABELS, ALL_LABELS };

export function parsePlan(raw: string): Record<number, string> {
  const result: Record<number, string> = {};
  const lines = (raw || "").split("\n");
  let currentIdx = -1;
  let buffer: string[] = [];

  // buffer 是唯一累积源，result 只在段切换/收尾时写入——否则自由文本先写
  // result 再被空 buffer 的 flush 覆盖（旧版 bug：无标签内容载入即清空）
  const flush = () => {
    if (currentIdx < 0) return;
    const merged = [result[currentIdx], buffer.join("\n")].filter(Boolean).join("\n").trim();
    if (merged) result[currentIdx] = merged;
    else if (!(currentIdx in result)) result[currentIdx] = "";
    buffer = [];
  };

  for (const line of lines) {
    const match = ALL_LABELS.findIndex(label => line.startsWith(label + "：") || line.startsWith(label + ":"));
    if (match >= 0) {
      flush();
      currentIdx = match;
      buffer = [line.slice(ALL_LABELS[match].length + 1)];
    } else {
      // 无标签自由文本归入 0 号字段（与「当前想法」同字段：重复出现时合并不覆盖）
      if (currentIdx < 0) currentIdx = 0;
      buffer.push(line);
    }
  }
  flush();
  return result;
}

export function serializePlan(fields: Record<number, string>): string {
  return ALL_LABELS
    .map((label, idx) => ({ label, value: (fields[idx] || "").trim() }))
    .filter((entry) => entry.value)
    .map((entry) => `${entry.label}：${entry.value}`)
    .join("\n");
}
