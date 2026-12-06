import { authHeaders, onReadTokenChange } from "../readToken";
import type { ApiErrorPayload } from "./types";

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code: string | null = null,
    readonly payload: unknown = null,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export interface RequestOptions extends Omit<RequestInit, "body"> {
  body?: unknown;
  authenticated?: boolean;
}

interface CachedResponse {
  etag: string;
  payload: unknown;
  /** Zeitpunkt der Ablage (ms) — Grundlage der TTL. */
  storedAt: number;
}

/**
 * ETag-Ablage: bedingtes Pollen ohne Persistenz privater Ledger-Daten.
 *
 * Begrenzt (LRU + TTL): Jeder Filter-/Ortswechsel erzeugt eine eigene URL
 * (`?city=…&fuel=…&liters=…`), und die Ablage wuchs vorher unbegrenzt mit —
 * auf dem NAS ein langsames Leck im Browser-Tab, das am Ende jeden 304 in
 * einen erneuten Voll-Read verwandelt. Höchstens
 * {@link RESPONSE_CACHE_MAX_ENTRIES} Einträge, ältere als
 * {@link RESPONSE_CACHE_TTL_MS} gelten als vergessen (dann 200 statt 304).
 */
export const RESPONSE_CACHE_MAX_ENTRIES = 24;
export const RESPONSE_CACHE_TTL_MS = 10 * 60 * 1000;

const responseCache = new Map<string, CachedResponse>();
onReadTokenChange(() => responseCache.clear());

function cachedResponse(key: string): CachedResponse | undefined {
  const entry = responseCache.get(key);
  if (!entry) return undefined;
  if (Date.now() - entry.storedAt > RESPONSE_CACHE_TTL_MS) {
    responseCache.delete(key);
    return undefined;
  }
  // LRU: ein Treffer rückt den Eintrag ans Ende.
  responseCache.delete(key);
  responseCache.set(key, entry);
  return entry;
}

function storeResponse(key: string, etag: string, payload: unknown): void {
  responseCache.delete(key);
  responseCache.set(key, { etag, payload, storedAt: Date.now() });
  while (responseCache.size > RESPONSE_CACHE_MAX_ENTRIES) {
    const oldest = responseCache.keys().next().value;
    if (oldest === undefined) break;
    responseCache.delete(oldest);
  }
}

/** Für Tests/Diagnose: aktuelle Einträge der ETag-Ablage. */
export function responseCacheSize(): number {
  return responseCache.size;
}

function cacheKey(url: string, headers: Headers): string {
  return `GET ${url} ${headers.get("Authorization") ?? ""} ${headers.get("X-TankApp-UI") ?? ""}`;
}

function parsePayload(raw: string): unknown {
  if (!raw) return null;
  try {
    return JSON.parse(raw) as unknown;
  } catch {
    return raw;
  }
}

export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const url = path.startsWith("/api/") ? path : `/api/v1/${path.replace(/^\//, "")}`;
  const method = (options.method ?? "GET").toUpperCase();
  const headers = new Headers(options.headers);
  if (!headers.has("Accept")) headers.set("Accept", "application/json");
  if (options.body !== undefined) headers.set("Content-Type", "application/json");
  if (!headers.has("X-TankApp-UI")) headers.set("X-TankApp-UI", "nas-v1");
  if (options.authenticated !== false) {
    for (const [key, value] of Object.entries(authHeaders())) headers.set(key, value);
  }

  const key = method === "GET" ? cacheKey(url, headers) : null;
  const cached = key ? cachedResponse(key) : undefined;
  if (cached?.etag && !headers.has("If-None-Match")) {
    headers.set("If-None-Match", cached.etag);
  }

  const { authenticated: _authenticated, body, ...init } = options;
  let response: Response;
  try {
    response = await fetch(url, {
      ...init,
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      cache: options.cache ?? "no-store",
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError("Backend nicht erreichbar", 0);
  }

  if (response.status === 304) {
    if (!cached) {
      throw new ApiError("Die bestätigten Daten sind nicht mehr im Speicher", 304, "cache_miss");
    }
    const etag = response.headers.get("ETag") ?? cached.etag;
    if (key) storeResponse(key, etag, cached.payload);
    return cached.payload as T;
  }

  const raw = await response.text();
  const payload = parsePayload(raw);
  if (!response.ok) {
    const detail = payload && typeof payload === "object"
      ? (payload as ApiErrorPayload).detail ?? (payload as ApiErrorPayload).message
      : null;
    const code = payload && typeof payload === "object"
      ? (payload as ApiErrorPayload).error_code ?? null
      : null;
    throw new ApiError(
      typeof detail === "string" ? detail : `API-Anfrage fehlgeschlagen (${response.status})`,
      response.status,
      code,
      payload,
    );
  }

  if (key) {
    const etag = response.headers.get("ETag");
    if (etag && raw) storeResponse(key, etag, payload);
    else responseCache.delete(key);
  }
  if (!raw) return undefined as T;
  return payload as T;
}

export type QueryParamValue = string | number | boolean | null | undefined;

/**
 * Builds a clean query string that omits empty strings, null, and undefined
 * values so backend routes never receive invalid blank parameters (e.g. `?city=`).
 */
export function buildQuery(params: Record<string, QueryParamValue>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null) continue;
    const text = typeof value === "boolean" ? (value ? "1" : "0") : String(value).trim();
    if (!text) continue;
    search.set(key, text);
  }
  return search.toString();
}

export function withQuery(path: string, params: Record<string, QueryParamValue>): string {
  const query = buildQuery(params);
  return query ? `${path}?${query}` : path;
}

export const api = {
  get: <T>(path: string, signal?: AbortSignal) => request<T>(path, { method: "GET", signal }),
  post: <T>(path: string, body: unknown, signal?: AbortSignal) => request<T>(path, { method: "POST", body, signal }),
  put: <T>(path: string, body: unknown, signal?: AbortSignal) => request<T>(path, { method: "PUT", body, signal }),
  delete: <T>(path: string, signal?: AbortSignal) => request<T>(path, { method: "DELETE", signal }),
};

export { authHeaders, onReadTokenChange };
