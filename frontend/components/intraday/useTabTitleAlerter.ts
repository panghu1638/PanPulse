"use client";

// Tab 标题告警联动（2026-09-24 拍板 1a-1）：页面挂后台标签时标题闪烁提醒，
// 回到前台自动恢复原标题。默认温和（仅标题，无声音）；声音三档复用盯单页
// playAlert 的能力边界（iOS 静音键/Safari 挂起 ctx 仍受限——盯单页 9/24 审查
// P2#8 已知残留，不在本任务扩散）。
import { useEffect, useRef } from "react";
import { alertTabTitle, type RhythmAlertEvent } from "./rhythmAlerts";

const BASE_TITLE = "盘中节奏全景";
const BLINK_ON = "[🔴 异动] 盘中节奏";
const BLINK_OFF = "[⚠️  看盘] 盘中节奏";

/**
 * @param events 本轮告警事件（空数组=无事，恢复常规标题）
 * @param enabled 总开关（默认温和开启；页面在前台时不闪烁只更新一次标题）
 */
export function useTabTitleAlerter(events: RhythmAlertEvent[], enabled = true) {
  const timerRef = useRef<number | null>(null);
  const blinkRef = useRef(false);

  useEffect(() => {
    if (!enabled) return;
    const top = events[0] ? alertTabTitle(events[0]) : null;

    const clearBlink = () => {
      if (timerRef.current != null) {
        window.clearInterval(timerRef.current);
        timerRef.current = null;
      }
    };

    if (!top || document.visibilityState === "visible") {
      // 前台或无告警：不闪。前台时把最高优先级事件写成一次静态标题，
      // 无事恢复基础标题——用户切走前能看一眼留下了什么
      clearBlink();
      blinkRef.current = false;
      document.title = top ?? BASE_TITLE;
      return;
    }

    // 挂后台且有告警：标题交替闪烁（1s 节奏），回前台即恢复
    clearBlink();
    document.title = top; // 先落定事件文案，闪烁时在两态间摆动
    timerRef.current = window.setInterval(() => {
      blinkRef.current = !blinkRef.current;
      document.title = blinkRef.current ? BLINK_ON : BLINK_OFF;
    }, 1000);

    return clearBlink;
  }, [events, enabled]);

  // 回前台清理：visibilitychange 停止闪烁（events 未变时主 effect 不会重跑，
  // 标题不会自行恢复）。2026-09-26 审查 P2-2：此前无条件抹回 BASE_TITLE，
  // 前台事件文案的停留窗口被切页往返截断——有告警时保留事件文案静态展示
  // （主 effect 前台分支同款语义），无事才恢复基础标题。订阅随 events 重建
  // 以闭包最新告警；标题复位只发生在卸载，避免轮询周期重建订阅时误清闪烁。
  useEffect(() => {
    const top = events[0] ? alertTabTitle(events[0]) : null;
    const onVisible = () => {
      if (document.visibilityState === "visible") {
        document.title = top ?? BASE_TITLE;
      }
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => document.removeEventListener("visibilitychange", onVisible);
  }, [events]);

  useEffect(() => {
    return () => {
      document.title = BASE_TITLE;
    };
  }, []);
}
