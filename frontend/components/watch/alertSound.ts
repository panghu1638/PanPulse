"use client";

/**
 * 盯单提醒音（WebAudio 合成，无音频资产）：三档——
 * attack 进攻（封板/急拉，双升调）、defense 防守（跳水/炸板/跌停，双降调）、
 * light 轻提示（新推送上榜，单短音）。浏览器要求用户手势后才能出声：
 * 开关打开时先 unlock + 试播一声，AudioContext 全局单例。
 */
let audioCtx: AudioContext | null = null;

export async function unlockAudio() {
  if (typeof window === "undefined") return;
  if (!audioCtx) {
    const Ctor = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!Ctor) return;
    audioCtx = new Ctor();
  }
  if (audioCtx.state === "suspended") await audioCtx.resume();
}

function tone(freq: number, at: number, duration: number, gain: number) {
  if (!audioCtx) return;
  const osc = audioCtx.createOscillator();
  const amp = audioCtx.createGain();
  osc.type = "sine";
  osc.frequency.value = freq;
  amp.gain.setValueAtTime(0.0001, at);
  amp.gain.exponentialRampToValueAtTime(gain, at + 0.02);
  amp.gain.exponentialRampToValueAtTime(0.0001, at + duration);
  osc.connect(amp).connect(audioCtx.destination);
  osc.start(at);
  osc.stop(at + duration + 0.02);
}

export function playAlert(level: "attack" | "defense" | "light") {
  if (!audioCtx || audioCtx.state !== "running") return;
  const t = audioCtx.currentTime;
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
