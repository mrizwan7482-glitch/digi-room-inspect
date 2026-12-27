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

function cancelUnlockedBody(res: Response): void {
  const body = res.body as { locked?: boolean; cancel?: () => Promise<void> } | null | undefined;
  if (body && !body.locked && typeof body.cancel === "function") {
    void Promise.resolve(body.cancel()).catch(() => {});
  }
}

function parseFilenameHeader(disposition: string | null): string | null {
  if (!disposition) return null;
  const match = /filename="?([^";]+)"?/i.exec(disposition);
  return match ? match[1].trim() : null;
}

async function readStreamChunks(
  body: ReadableStream<Uint8Array>,
  signal: AbortSignal,
): Promise<Uint8Array[]> {
  const reader = body.getReader();
  let aborted = false;
  let onAbort: (() => void) | undefined;

  const abortPromise = new Promise<never>((_resolve, reject) => {
    onAbort = () => {
      aborted = true;
      void reader.cancel(new DOMException("The operation was aborted.", "AbortError")).catch(() => {});
      reject(new DOMException("The operation was aborted.", "AbortError"));
    };
    if (signal.aborted) {
      onAbort();
    } else {
      signal.addEventListener("abort", onAbort, { once: true });
    }
  });
  abortPromise.catch(() => {});

  try {
    const chunks: Uint8Array[] = [];
    while (true) {
      const readPromise = reader.read();
      readPromise.catch(() => {});
      const chunk = await Promise.race([readPromise, abortPromise]);
      if (aborted || signal.aborted) {
        throw new DOMException("The operation was aborted.", "AbortError");
      }
      if (chunk.done) {
        return chunks;
      }
      if (chunk.value) {
        chunks.push(chunk.value);
      }
    }
  } finally {
    if (onAbort) {
      signal.removeEventListener("abort", onAbort);
    }
    try {
      reader.releaseLock();
    } catch {
      // Ignore if stream is already closed or cancelled
    }
  }
}

async function readStreamText(body: ReadableStream<Uint8Array>, signal: AbortSignal): Promise<string> {
  const chunks = await readStreamChunks(body, signal);
  const decoder = new TextDecoder();
  let result = "";
  for (const chunk of chunks) {
    result += decoder.decode(chunk, { stream: true });
  }
  result += decoder.decode();
  return result;
}

async function readResponseBlob(res: Response, signal: AbortSignal): Promise<Blob> {
  if (signal.aborted) {
    cancelUnlockedBody(res);
    throw new DOMException("The operation was aborted.", "AbortError");
  }
  const body = res.body as ReadableStream<Uint8Array> | null | undefined;
  if (body && typeof body.getReader === "function") {
    const chunks = await readStreamChunks(body, signal);
    const parts: BlobPart[] = chunks.map((c) => new Uint8Array(c));
    return new Blob(parts, { type: res.headers.get("content-type") || "application/octet-stream" });
  }
  const blobPromise = res.blob();
  blobPromise.catch(() => {});
  let onAbort: (() => void) | undefined;
  try {
    return await Promise.race([
      blobPromise,
      new Promise<never>((_resolve, reject) => {
        onAbort = () => {
          cancelUnlockedBody(res);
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

async function readResponseText(res: Response, signal: AbortSignal): Promise<string> {
  if (signal.aborted) {
    cancelUnlockedBody(res);
    throw new DOMException("The operation was aborted.", "AbortError");
  }

  const body = res.body as ReadableStream<Uint8Array> | null | undefined;
  if (body && typeof body.getReader === "function" && typeof TextDecoder !== "undefined") {
    return readStreamText(body, signal);
  }

  const textPromise = res.text();
  textPromise.catch(() => {});

  let onAbort: (() => void) | undefined;
  try {
    return await Promise.race([
      textPromise,
      new Promise<never>((_resolve, reject) => {
        onAbort = () => {
          cancelUnlockedBody(res);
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

export async function apiDownload(
  path: string,
  options: ApiFetchOptions = {},
): Promise<{ blob: Blob; filename: string | null }> {
  const { timeoutMs = 60_000, signal: externalSignal, ...init } = options;
  const method = (init.method || "GET").toUpperCase();
  const headers = new Headers(init.headers || {});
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

    if (!res.ok) {
      let text = "";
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

    try {
      const blob = await readResponseBlob(res, controller.signal);
      const filename = parseFilenameHeader(res.headers?.get("content-disposition") ?? null);
      return { blob, filename };
    } catch (err) {
      throw mapFetchFailure(
        err,
        timedOut,
        externalSignal,
        res.status,
        "Connection lost while downloading the file.",
      );
    }
  } finally {
    if (timer !== undefined) {
      clearTimeout(timer);
    }
    if (externalSignal) {
      externalSignal.removeEventListener("abort", onExternalAbort);
    }
  }
}
