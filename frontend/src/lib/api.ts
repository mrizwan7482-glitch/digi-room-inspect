export class ApiError extends Error {
  status: number;
  code: string;
  fields: Record<string, string>;

  constructor(status: number, code: string, message: string, fields: Record<string, string> = {}) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.fields = fields;
  }
}

export const DEFAULT_API_TIMEOUT_MS = 30_000;

export interface ApiFetchOptions extends RequestInit {
  timeoutMs?: number;
}

// Held ONLY in memory — never in localStorage or sessionStorage
let memoryCsrfToken: string | null = null;

export function setCsrfToken(token: string | null): void {
  memoryCsrfToken = token;
}

export function getCsrfToken(): string | null {
  return memoryCsrfToken;
}

export async function apiFetch<T>(
  path: string,
  options: ApiFetchOptions = {},
): Promise<T> {
  const { timeoutMs = DEFAULT_API_TIMEOUT_MS, signal: externalSignal, ...init } = options;
  const method = (init.method || "GET").toUpperCase();
  const headers = new Headers(init.headers || {});
  const isMutation = !["GET", "HEAD", "OPTIONS"].includes(method);

  if (isMutation && memoryCsrfToken) {
    headers.set("X-CSRF-Token", memoryCsrfToken);
  }
  if (
    init.body &&
    !(init.body instanceof FormData) &&
    !headers.has("Content-Type")
  ) {
    headers.set("Content-Type", "application/json");
  }

  const normalizedPath = path.startsWith("/") ? path : `/${path}`;
  const controller = new AbortController();
  let timedOut = false;

  const onExternalAbort = () => controller.abort();
  if (externalSignal) {
    if (externalSignal.aborted) {
      controller.abort();
    } else {
      externalSignal.addEventListener("abort", onExternalAbort, { once: true });
    }
  }

  const timer =
    Number.isFinite(timeoutMs) && timeoutMs > 0
      ? setTimeout(() => {
          timedOut = true;
          controller.abort();
        }, timeoutMs)
      : undefined;

  let res: Response;
  try {
    res = await fetch(`/api/v1${normalizedPath}`, {
      ...init,
      method,
      headers,
      credentials: "same-origin",
      signal: controller.signal,
    });
  } catch (err) {
    if (timedOut) {
      throw new ApiError(0, "REQUEST_TIMEOUT", "Request timed out. Check your connection and try again.");
    }
    if (externalSignal?.aborted || (err instanceof DOMException && err.name === "AbortError")) {
      throw new ApiError(0, "REQUEST_ABORTED", "Request was cancelled.");
    }
    throw new ApiError(0, "NETWORK_ERROR", "Unable to reach the server. Check your connection and try again.");
  } finally {
    if (timer !== undefined) {
      clearTimeout(timer);
    }
    if (externalSignal) {
      externalSignal.removeEventListener("abort", onExternalAbort);
    }
  }

  if (res.status === 204) {
    return undefined as T;
  }

  let text: string;
  try {
    text = await res.text();
  } catch {
    throw new ApiError(res.status, "NETWORK_ERROR", "Connection lost while reading the server response.");
  }

  let data: unknown = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = text;
    }
  }

  if (!res.ok) {
    const obj = (typeof data === "object" && data !== null ? data : {}) as {
      code?: string;
      message?: string;
      fields?: Record<string, string>;
    };
    throw new ApiError(
      res.status,
      obj.code || "HTTP_ERROR",
      obj.message || `Request failed (${res.status})`,
      obj.fields || {},
    );
  }

  return data as T;
}

export function apiJson<T>(
  path: string,
  method: "POST" | "PUT" | "PATCH" | "DELETE",
  body?: unknown,
  extraHeaders?: Record<string, string>,
): Promise<T> {
  return apiFetch<T>(path, {
    method,
    body: body !== undefined ? JSON.stringify(body) : undefined,
    headers: extraHeaders,
  });
}
