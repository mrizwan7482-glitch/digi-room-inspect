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

function mapFetchFailure(
  err: unknown,
  timedOut: boolean,
  externalSignal: AbortSignal | null | undefined,
  fallbackStatus: number,
  networkMessage: string,
): ApiError {
  if (timedOut) {
    return new ApiError(0, "REQUEST_TIMEOUT", "Request timed out. Check your connection and try again.");
  }
  if (externalSignal?.aborted || (err instanceof DOMException && err.name === "AbortError")) {
    return new ApiError(0, "REQUEST_ABORTED", "Request was cancelled.");
  }
  return new ApiError(fallbackStatus, "NETWORK_ERROR", networkMessage);
}

function cancelResponseBody(res: Response): void {
  const body = res.body as { cancel?: () => Promise<void> } | null | undefined;
  if (body && typeof body.cancel === "function") {
    void Promise.resolve(body.cancel()).catch(() => {});
  }
}

async function readResponseText(res: Response, signal: AbortSignal): Promise<string> {
  if (signal.aborted) {
    cancelResponseBody(res);
    throw new DOMException("The operation was aborted.", "AbortError");
  }
  const textPromise = res.text();
  // Prevent unhandled rejection if res.text() rejects after abort cancels the stream
  textPromise.catch(() => {});

  let onAbort: (() => void) | undefined;
  try {
    return await Promise.race([
      textPromise,
      new Promise<never>((_resolve, reject) => {
        onAbort = () => {
          cancelResponseBody(res);
          reject(new DOMException("The operation was aborted.", "AbortError"));
        };
        signal.addEventListener("abort", onAbort, { once: true });
      }),
    ]);
  } finally {
    if (onAbort) {
      signal.removeEventListener("abort", onAbort);
    }
  }
}

export async function apiFetch<T>(
  path: string,
  options: ApiFetchOptions = {},
): Promise<T> {
  const { timeoutMs = DEFAULT_API_TIMEOUT_MS, signal: externalSignal, ...init } = options;
  const method = (init.method || "GET").toUpperCase();
  const headers = new Headers(init.headers || {});
  const isMutation = !["GET", "HEAD", "OPTIONS"].includes(method);

  if (isMutation && memoryCsrfToken && !headers.has("X-CSRF-Token")) {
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

  try {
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
      throw mapFetchFailure(
        err,
        timedOut,
        externalSignal,
        0,
        "Unable to reach the server. Check your connection and try again.",
      );
    }

    if (res.status === 204) {
      return undefined as T;
    }

    let text: string;
    try {
      text = await readResponseText(res, controller.signal);
    } catch (err) {
      throw mapFetchFailure(
        err,
        timedOut,
        externalSignal,
        res.status,
        "Connection lost while reading the server response.",
      );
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
  } finally {
    if (timer !== undefined) {
      clearTimeout(timer);
    }
    if (externalSignal) {
      externalSignal.removeEventListener("abort", onExternalAbort);
    }
  }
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
