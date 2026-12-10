// The token lives only in this module's memory: reloading the page asks for it again.
import { parseEvents } from "./market.ts";

let token = "";
let onRejected: () => void = () => {};

export function setToken(value: string, rejected: () => void): void {
  token = value;
  onRejected = rejected;
}

async function request(path: string, signal?: AbortSignal): Promise<Response> {
  const response = await fetch(`/api/v1${path}`, {
    headers: { Authorization: `Bearer ${token}` },
    signal,
  });
  if (response.status === 401) onRejected();
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(body?.error?.code ?? `http_${response.status}`);
  }
  return response;
}

export async function get<T>(path: string, signal?: AbortSignal): Promise<T> {
  return (await request(path, signal)).json() as Promise<T>;
}

/** Follows a server-sent stream until aborted, reconnecting after any failure. */
export async function follow(
  path: string,
  signal: AbortSignal,
  onEvent: (event: string, data: unknown) => void,
): Promise<void> {
  while (!signal.aborted) {
    try {
      const reader = (await request(path, signal)).body!.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        const parsed = parseEvents(buffer + decoder.decode(value, { stream: true }));
        buffer = parsed.rest;
        for (const { event, data } of parsed.events) onEvent(event, JSON.parse(data));
      }
    } catch {
      if (signal.aborted) return;
    }
    onEvent("status", { connected: false });
    await new Promise((resolve) => setTimeout(resolve, 3000));
  }
}
