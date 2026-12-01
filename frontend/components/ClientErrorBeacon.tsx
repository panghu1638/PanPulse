// 客户端错误信标：页面在任何设备上出问题时自动报回后端日志。
// 双层设计：app/layout.tsx 里的内联脚本负责最早期的报错（React 挂载失败也能报），
// 本组件额外上报 "hydrated"（React 成功接管页面）——两者对照能区分
// "代码没执行" 与 "执行了但报错"。
"use client";

import { useEffect } from "react";

export default function ClientErrorBeacon() {
  useEffect(() => {
    if (process.env.NEXT_PUBLIC_DEMO_MODE === "1") return;
    const q = new URLSearchParams({
      kind: "hydrated",
      msg: "React 已接管页面",
      src: "",
      ua: navigator.userAgent.slice(0, 160),
      href: location.href.slice(0, 160),
    });
    void fetch(`/api/client-errors?${q.toString()}`, { mode: "no-cors" }).catch(() => {});
  }, []);
  return null;
}
