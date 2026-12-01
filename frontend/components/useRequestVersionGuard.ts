import { useCallback, useRef } from "react";

export type RequestToken = { key: string; version: number };

export function createRequestVersionTracker() {
  const versions = new Map<string, number>();
  return {
    begin(key: string): RequestToken {
      const version = (versions.get(key) || 0) + 1;
      versions.set(key, version);
      return { key, version };
    },
    isLatest(token: RequestToken | null | undefined) {
      return Boolean(token && (versions.get(token.key) ?? 0) === token.version);
    },
    // 只读快照，不推进版本：保存流用它感知「等待响应期间工作区是否被切走」，
    // 之后任何一次 begin/invalidate 同 key 都会作废旧快照
    current(key: string): RequestToken {
      return { key, version: versions.get(key) ?? 0 };
    },
    invalidate(key: string) {
      versions.set(key, (versions.get(key) || 0) + 1);
    },
  };
}

export function useRequestVersionGuard() {
  const trackerRef = useRef(createRequestVersionTracker());
  const begin = useCallback((key: string) => trackerRef.current.begin(key), []);
  const isLatest = useCallback((token: RequestToken | null | undefined) => trackerRef.current.isLatest(token), []);
  const current = useCallback((key: string) => trackerRef.current.current(key), []);
  const invalidate = useCallback((key: string) => trackerRef.current.invalidate(key), []);
  return { begin, isLatest, current, invalidate };
}
