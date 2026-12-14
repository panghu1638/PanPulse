/**
 * 模块级共享请求缓存：同 key 在 TTL 内直接回放缓存，并发请求合并为一次网络往返。
 *
 * 解决两个实际问题：
 * 1. 复盘页与盘面总览各自 fetch getMarketOverview 等重接口，同一日期重复拉全量；
 * 2. 两视图靠 appView 切换卸载重挂，每次切回盘面总览都整页重拉。
 *
 * 只缓存成功响应；失败不落缓存，下一次调用重新发起。写操作后可用
 * invalidate(prefix) 精确作废（key 前缀匹配，空前缀清空全部）。
 */

type Entry = { ts: number; data: unknown };

const MAX_STORE_ENTRIES = 256;
const store = new Map<string, Entry>();
const inflight = new Map<string, { gen: number; promise: Promise<unknown> }>();
// 2026-12-08 Wave 4：按代际号作废写前在途 GET（防写操作后旧 GET 晚归覆盖新数据）
let generation = 0;

function setEntry(key: string, entry: Entry) {
  if (store.has(key)) store.delete(key);
  store.set(key, entry);
  while (store.size > MAX_STORE_ENTRIES) {
    const oldest = store.keys().next().value;
    if (oldest === undefined) break;
    store.delete(oldest);
  }
}

export async function cached<T>(key: string, ttlMs: number, loader: () => Promise<T>): Promise<T> {
  const hit = store.get(key);
  if (hit && Date.now() - hit.ts < ttlMs) return hit.data as T;
  const pending = inflight.get(key);
  if (pending && pending.gen === generation) return pending.promise as Promise<T>;
  const reqGen = generation;
  const request = loader()
    .then((data) => {
      if (reqGen === generation) {
        setEntry(key, { ts: Date.now(), data });
      }
      return data;
    })
    .finally(() => {
      const cur = inflight.get(key);
      if (cur && cur.promise === request) inflight.delete(key);
    });
  inflight.set(key, { gen: reqGen, promise: request });
  return request;
}

export function invalidate(prefix = "") {
  generation += 1;
  for (const key of [...store.keys()]) {
    if (key.startsWith(prefix)) store.delete(key);
  }
  for (const key of [...inflight.keys()]) {
    if (key.startsWith(prefix)) inflight.delete(key);
  }
}
