import { NextRequest } from "next/server";

type RouteContext = { params: Promise<{ segments: string[] }> };

const MAX_BODY_BYTES = 13 * 1024 * 1024;
const ERROR_HEADERS = { "Cache-Control": "no-store" };

function reject(detail: string, status: number) {
  return Response.json({ detail }, { status, headers: ERROR_HEADERS });
}

async function readBody(request: NextRequest) {
  const reader = request.body?.getReader();
  if (!reader) return new ArrayBuffer(0);
  const chunks: Uint8Array[] = [];
  let length = 0;
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    length += value.byteLength;
    if (length > MAX_BODY_BYTES) {
      await reader.cancel();
      return null;
    }
    chunks.push(value);
  }
  const result = new Uint8Array(length);
  let offset = 0;
  for (const chunk of chunks) {
    result.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return result.buffer;
}

async function proxy(request: NextRequest, context: RouteContext) {
  const { segments } = await context.params;
  if (segments.some((part) => !/^[A-Za-z0-9_-]+$/.test(part))) {
    return reject("Некорректный путь API.", 400);
  }
  const host = request.headers.get("host");
  if (!host || !/^(?:localhost|127\.0\.0\.1|\[::1\])(?::\d{1,5})?$/i.test(host)) {
    return reject("API рабочей области доступен по локальному адресу.", 403);
  }

  const method = request.method;
  const headers = new Headers();
  const upstreamToken = process.env.AUDITOR_WEB_TOKEN;
  if (upstreamToken) headers.set("Authorization", "Bearer " + upstreamToken);
  const type = request.headers.get("content-type");
  if (type) headers.set("content-type", type);
  const key = request.headers.get("idempotency-key");
  if (key) headers.set("idempotency-key", key);

  let body: ArrayBuffer | undefined;
  if (method === "POST") {
    const origin = request.headers.get("origin");
    // Next.js can rewrite a loopback IP to localhost in nextUrl.
    const workspaceOrigin = `${request.nextUrl.protocol}//${host}`;
    if (request.headers.get("sec-fetch-site") === "cross-site" ||
        (origin && origin !== workspaceOrigin)) {
      return reject("Источник запроса отличается от адреса рабочей области.", 403);
    }
    try {
      const contents = await readBody(request);
      if (!contents) return reject("Файл превышает допустимый размер.", 413);
      body = contents;
    } catch {
      return reject("Не удалось прочитать запрос.", 400);
    }
  }

  const base = process.env.AUDITOR_API_URL ?? "http://127.0.0.1:8000";
  try {
    const url = new URL("/v1/" + segments.join("/") + request.nextUrl.search, base);
    const upstream = await fetch(url, { method, headers, body, cache: "no-store", redirect: "error" });
    const responseHeaders = new Headers(ERROR_HEADERS);
    for (const name of ["content-type", "content-disposition"]) {
      const value = upstream.headers.get(name);
      if (value) responseHeaders.set(name, value);
    }
    return new Response(upstream.body, { status: upstream.status, headers: responseHeaders });
  } catch {
    return reject("Сервис аудита недоступен. Проверьте, запущен ли сервер.", 502);
  }
}

export const GET = proxy;
export const POST = proxy;
