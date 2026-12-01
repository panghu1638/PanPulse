/**
 * 全站共享的写剪贴板兜底（iPad 局域网 http 非安全上下文无 clipboard API，
 * 见 spec static-prerender-deploy「剪贴板：非安全上下文兜底」）。
 *
 * clipboard API 失败（未授权/非安全上下文）时降级隐藏 textarea + execCommand；
 * 成败由调用方提示。此前 ScreenerTracker.copyText 与 WatchStockRow.copyCode
 * 各写一份，形态猎人加入前收敛到共享实现（代码复用守则：三处即抽）。
 */
export async function copyText(value: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(value);
    return true;
  } catch {
    const ta = document.createElement("textarea");
    ta.value = value;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand("copy");
    ta.remove();
    return ok;
  }
}
