"use client";

/**
 * 盯单提醒音（WebAudio 合成，无音频资产）：三档——
 * attack 进攻（封板/急拉，双升调）、defense 防守（跳水/炸板/跌停，双降调）、
 * light 轻提示（新推送上榜，单短音）。浏览器要求用户手势后才能出声：
 * 开关打开时先 unlock + 试播一声，AudioContext 全局单例。
 * 2026-12-10 拍板：仅「反转闸门 / 防守闸门」大盘总令级语音走 prominent 强提示音
 * （triangle 三音号角/警示，峰值 0.20 不削波）；个股、板块、前哨事件一律保持原轻正弦波。
 */
let audioCtx: AudioContext | null = null;

/** 强提示音峰值增益：三音首尾不重叠，叠加峰值即 0.20，远低于削波阈（1.0）。 */
const PROMINENT_GAIN = 0.2;

export async function unlockAudio() {
  if (typeof window === "undefined") return;
  if (!audioCtx) {
    const Ctor = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!Ctor) return;
    audioCtx = new Ctor();
  }
  if (audioCtx.state === "suspended") await audioCtx.resume();
}

function tone(freq: number, at: number, duration: number, gain: number, wave: OscillatorType = "sine") {
  if (!audioCtx) return;
  const osc = audioCtx.createOscillator();
  const amp = audioCtx.createGain();
  osc.type = wave;
  osc.frequency.value = freq;
  amp.gain.setValueAtTime(0.0001, at);
  amp.gain.exponentialRampToValueAtTime(gain, at + 0.02);
  amp.gain.exponentialRampToValueAtTime(0.0001, at + duration);
  osc.connect(amp).connect(audioCtx.destination);
  osc.start(at);
  osc.stop(at + duration + 0.02);
}

/** 单参调用（个股/板块/前哨）行为 100% 不变；`{ prominent: true }` 仅由大盘闸门语音链路传入。 */
export function playAlert(
  level: "attack" | "defense" | "light",
  options?: { prominent?: boolean },
) {
  if (!audioCtx || audioCtx.state !== "running") return;
  const t = audioCtx.currentTime;
  if (options?.prominent) {
    // 2026-12-10 拍板：反转/防守闸门专用强提示音（triangle 穿透力高于 sine），个股与板块绝不走此分支
    if (level === "attack") {
      // 反转解锁：三音上行号角 523 → 659 → 1046Hz，总时长 ~0.42s
      tone(523, t, 0.11, PROMINENT_GAIN, "triangle");
      tone(659, t + 0.12, 0.11, PROMINENT_GAIN, "triangle");
      tone(1046, t + 0.24, 0.18, PROMINENT_GAIN, "triangle");
    } else if (level === "defense") {
      // 防守/证伪：三音下行警示 880 → 659 → 440Hz，总时长 ~0.44s
      tone(880, t, 0.1, PROMINENT_GAIN, "triangle");
      tone(659, t + 0.12, 0.1, PROMINENT_GAIN, "triangle");
      tone(440, t + 0.24, 0.2, PROMINENT_GAIN, "triangle");
    } else {
      // 轻档强提示：双轻叮 520Hz
      tone(520, t, 0.1, PROMINENT_GAIN, "triangle");
      tone(520, t + 0.12, 0.1, PROMINENT_GAIN, "triangle");
    }
    return;
  }
  if (level === "attack") {
    tone(660, t, 0.11, 0.055);
    tone(880, t + 0.13, 0.13, 0.055);
  } else if (level === "defense") {
    tone(494, t, 0.11, 0.06);
    tone(330, t + 0.14, 0.16, 0.06);
  } else {
    tone(520, t, 0.08, 0.035);
  }
}
