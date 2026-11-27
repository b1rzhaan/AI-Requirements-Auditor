"use client";

import { useEffect, useState } from "react";
import { apiPath } from "./audit";

export async function api<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(apiPath(path), { cache: "no-store", ...options });
  if (!response.ok) {
    const payload: unknown = await response.json().catch(() => null);
    const detail = payload && typeof payload === "object" && "detail" in payload ? payload.detail : null;
    throw new Error(typeof detail === "string" ? detail : "Запрос не выполнен · HTTP " + response.status);
  }
  return response.json() as Promise<T>;
}

export function send<T>(path: string, body: unknown) {
  return api<T>(path, {
    method: "POST",
    body: JSON.stringify(body),
    headers: { "Content-Type": "application/json" },
  });
}

export function useResource<T>(path: string | null, poll?: (data: T) => boolean) {
  const [count, setCount] = useState(0);
  const [result, setResult] = useState<{ path: string; data?: T; error?: string }>();

  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function load() {
      if (!path) return;
      try {
        const data = await api<T>(path, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setResult({ path, data });
        if (poll?.(data)) timer = setTimeout(load, 1600);
      } catch (error) {
        if (controller.signal.aborted) return;
        setResult((old) => ({ path, data: old?.path === path ? old.data : undefined, error: message(error) }));
      }
    }
    void load();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [path, count, poll]);

  return {
    data: result?.path === path ? result.data : undefined,
    error: result?.path === path ? result.error : undefined,
    refresh: () => setCount((value) => value + 1),
  };
}

export function message(error: unknown) {
  return error instanceof Error ? error.message : "Не удалось выполнить действие.";
}
