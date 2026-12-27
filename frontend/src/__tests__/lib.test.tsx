import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { ApiError, apiDownload, apiFetch, apiJson, getCsrfToken, setCsrfToken } from "../lib/api";
import { AuthProvider, useAuth } from "../lib/auth";
import {
  captureFrameToJpegBlob,
  describeCameraError,
  imageFileToJpegBlob,
  startCamera,
} from "../lib/camera";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("api client", () => {
  beforeEach(() => {
    setCsrfToken(null);
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
    setCsrfToken(null);
  });

  it("sends CSRF token on mutations, preserves caller headers, and handles FormData & 204", async () => {
    setCsrfToken("csrf-secret-123");
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ ok: true }, 200))
      .mockResolvedValueOnce(jsonResponse({ id: "1" }, 200))
      .mockResolvedValueOnce(new Response(null, { status: 204 }))
      .mockResolvedValueOnce(jsonResponse({ ok: true }, 200));
    vi.stubGlobal("fetch", fetchMock);

    await apiFetch("/health/live");
    const [, getInit] = fetchMock.mock.calls[0];
    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/health/live");
    expect((getInit.headers as Headers).has("X-CSRF-Token")).toBe(false);
    expect(getInit.credentials).toBe("same-origin");

    await apiJson("/properties", "POST", { code: "H2" }, { "X-Custom": "yes" });
    const [, postInit] = fetchMock.mock.calls[1];
    expect((postInit.headers as Headers).get("X-CSRF-Token")).toBe("csrf-secret-123");
    expect((postInit.headers as Headers).get("Content-Type")).toBe("application/json");
    expect((postInit.headers as Headers).get("X-Custom")).toBe("yes");

    const fd = new FormData();
    fd.append("file", new Blob(["abc"], { type: "image/jpeg" }), "a.jpg");
    const delRes = await apiFetch("/inspections/1/photos", { method: "DELETE", body: fd });
    const [, delInit] = fetchMock.mock.calls[2];
    expect(delRes).toBeUndefined();
    expect((delInit.headers as Headers).get("X-CSRF-Token")).toBe("csrf-secret-123");
    expect((delInit.headers as Headers).has("Content-Type")).toBe(false);

    // Caller-provided X-CSRF-Token is not overwritten
    await apiJson("/properties", "POST", { code: "H3" }, { "X-CSRF-Token": "caller-csrf" });
    const [, customInit] = fetchMock.mock.calls[3];
    expect((customInit.headers as Headers).get("X-CSRF-Token")).toBe("caller-csrf");
  });

  it("parses FastAPI validation/AppError payloads and non-JSON responses", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        jsonResponse(
          {
            code: "VALIDATION_ERROR",
            message: "Check the highlighted fields and try again.",
            fields: { email: "Invalid email" },
          },
          422,
        ),
      )
      .mockResolvedValueOnce(new Response("<html>502 Bad Gateway</html>", { status: 502 }));
    vi.stubGlobal("fetch", fetchMock);

    await expect(apiJson("/auth/login", "POST", { email: "x", password: "y" })).rejects.toMatchObject({
      name: "ApiError",
      status: 422,
      code: "VALIDATION_ERROR",
      message: "Check the highlighted fields and try again.",
      fields: { email: "Invalid email" },
    });

    await expect(apiFetch("/auth/me")).rejects.toMatchObject({
      status: 502,
      code: "HTTP_ERROR",
      message: "Request failed (502)",
    });
  });

  it("maps network failures and clears timeout without cancelling body on normal stream completion", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValueOnce(new TypeError("Failed to fetch")));
    await expect(apiFetch("/auth/me")).rejects.toMatchObject({
      status: 0,
      code: "NETWORK_ERROR",
    });

    vi.useFakeTimers();
    const clearSpy = vi.spyOn(globalThis, "clearTimeout");
    let streamCancelled = false;
    const okStream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new TextEncoder().encode('{"status":'));
        controller.enqueue(new TextEncoder().encode('"ok"}'));
        controller.close();
      },
      cancel() {
        streamCancelled = true;
      },
    });
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValueOnce(
        new Response(okStream, {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      ),
    );
    const result = await apiFetch<{ status: string }>("/health/live", { timeoutMs: 500 });
    expect(result).toEqual({ status: "ok" });
    expect(clearSpy).toHaveBeenCalled();
    expect(streamCancelled).toBe(false);
  });

  it("times out while waiting for response headers", async () => {
    vi.useFakeTimers();
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(
        (_url: string, init?: RequestInit) =>
          new Promise((_resolve, reject) => {
            init?.signal?.addEventListener("abort", () => {
              reject(new DOMException("The operation was aborted.", "AbortError"));
            });
          }),
      ),
    );

    const pending = apiFetch("/auth/me", { timeoutMs: 250 });
    const expectation = expect(pending).rejects.toMatchObject({
      status: 0,
      code: "REQUEST_TIMEOUT",
    });
    await vi.advanceTimersByTimeAsync(250);
    await expectation;
  });

  it("times out and cancels a real ReadableStream response body", async () => {
    vi.useFakeTimers();
    let streamCancelled = false;
    const stalledStream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new TextEncoder().encode('{"partial":'));
      },
      cancel() {
        streamCancelled = true;
      },
    });
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValueOnce(
        new Response(stalledStream, {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      ),
    );

    const pending = apiFetch("/reports", { timeoutMs: 250 });
    const expectation = expect(pending).rejects.toMatchObject({
      status: 0,
      code: "REQUEST_TIMEOUT",
    });
    await vi.advanceTimersByTimeAsync(250);
    await expectation;
    expect(streamCancelled).toBe(true);
  });

  it("supports external AbortSignal cancellation during fetch and real ReadableStream read", async () => {
    const external = new AbortController();
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(
        (_url: string, init?: RequestInit) =>
          new Promise((_resolve, reject) => {
            init?.signal?.addEventListener("abort", () => {
              reject(new DOMException("The operation was aborted.", "AbortError"));
            });
          }),
      ),
    );

    const pending = apiFetch("/auth/me", { signal: external.signal, timeoutMs: 10_000 });
    external.abort();
    await expect(pending).rejects.toMatchObject({
      status: 0,
      code: "REQUEST_ABORTED",
    });

    const externalBody = new AbortController();
    let streamCancelled = false;
    const stalledBodyStream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new TextEncoder().encode('{"partial":'));
      },
      cancel() {
        streamCancelled = true;
      },
    });
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValueOnce(
        new Response(stalledBodyStream, {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      ),
    );

    const bodyPending = apiFetch("/reports", { signal: externalBody.signal, timeoutMs: 10_000 });
    await Promise.resolve();
    externalBody.abort();
    await expect(bodyPending).rejects.toMatchObject({
      status: 0,
      code: "REQUEST_ABORTED",
    });
    expect(streamCancelled).toBe(true);
  });

  it("downloads PDF blobs with filename and maps HTTP/timeout errors in apiDownload", async () => {
    const pdfStream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new TextEncoder().encode("%PDF-1.4"));
        controller.close();
      },
    });
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValueOnce(
        new Response(pdfStream, {
          status: 200,
          headers: {
            "Content-Type": "application/pdf",
            "Content-Disposition": 'attachment; filename="H2SUITES_2026-12-27_daily.pdf"',
          },
        }),
      ),
    );

    const downloaded = await apiDownload("/properties/p1/daily-pdf?work_date=2026-12-27");
    expect(downloaded.filename).toBe("H2SUITES_2026-12-27_daily.pdf");
    expect(downloaded.blob.type).toBe("application/pdf");

    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValueOnce(
        jsonResponse(
          { code: "DATE_OUT_OF_RANGE", message: "On-demand PDF downloads are available for the last 60 days only." },
          422,
        ),
      ),
    );
    await expect(apiDownload("/properties/p1/daily-pdf?work_date=2026-01-01")).rejects.toMatchObject({
      status: 422,
      code: "DATE_OUT_OF_RANGE",
    });

    vi.useFakeTimers();
    let streamCancelled = false;
    const stalledPdf = new ReadableStream<Uint8Array>({
      start() {},
      cancel() {
        streamCancelled = true;
      },
    });
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValueOnce(
        new Response(stalledPdf, {
          status: 200,
          headers: { "Content-Type": "application/pdf" },
        }),
      ),
    );
    const pending = apiDownload("/properties/p1/daily-pdf", { timeoutMs: 200 });
    const expectation = expect(pending).rejects.toMatchObject({
      status: 0,
      code: "REQUEST_TIMEOUT",
    });
    await vi.advanceTimersByTimeAsync(200);
    await expectation;
    expect(streamCancelled).toBe(true);
  });
});

function AuthProbe() {
  const { user, loading, error, login, logout, refresh } = useAuth();
  return (
    <div>
      <div data-testid="loading">{String(loading)}</div>
      <div data-testid="user">{user ? `${user.email}:${user.role}` : "none"}</div>
      <div data-testid="error">{error || "none"}</div>
      <button type="button" onClick={() => void login("a@b.com", "secret123")}>
        login
      </button>
      <button type="button" onClick={() => void logout().catch(() => {})}>
        logout
      </button>
      <button type="button" onClick={() => void refresh()}>
        refresh
      </button>
    </div>
  );
}

function renderAuthProbe(qc = new QueryClient()) {
  return {
    qc,
    ...render(
      <QueryClientProvider client={qc}>
        <AuthProvider>
          <AuthProbe />
        </AuthProvider>
      </QueryClientProvider>,
    ),
  };
}

describe("AuthProvider", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    setCsrfToken(null);
  });

  it("distinguishes 401 unauthenticated from 403/5xx/network refresh errors", async () => {
    const fetchMock = vi
      .fn()
      // Initial mount: 503 outage -> error shown, NOT treated as clean logged-out
      .mockResolvedValueOnce(jsonResponse({ code: "UNAVAILABLE", message: "Service unavailable" }, 503))
      // Retry refresh: succeeds with user & csrf_token
      .mockResolvedValueOnce(
        jsonResponse({
          user: {
            id: "u1",
            name: "Admin",
            email: "admin@home2.test",
            role: "ADMIN",
            active: true,
            verified: true,
          },
          csrf_token: "tok-1",
        }),
      )
      // 403 response is treated as an error, NOT an unauthenticated session
      .mockResolvedValueOnce(jsonResponse({ code: "FORBIDDEN", message: "Proxy blocked" }, 403))
      // Subsequent transient network error on refresh preserves authenticated user
      .mockRejectedValueOnce(new TypeError("Network down"))
      // Subsequent 401 clears user & CSRF token cleanly
      .mockResolvedValueOnce(jsonResponse({ code: "UNAUTHENTICATED", message: "Expired" }, 401));
    vi.stubGlobal("fetch", fetchMock);

    renderAuthProbe();
    await waitFor(() => expect(screen.getByTestId("loading")).toHaveTextContent("false"));
    expect(screen.getByTestId("user")).toHaveTextContent("none");
    expect(screen.getByTestId("error")).toHaveTextContent("Service unavailable");

    await act(async () => {
      screen.getByText("refresh").click();
    });
    await waitFor(() => expect(screen.getByTestId("user")).toHaveTextContent("admin@home2.test:ADMIN"));
    expect(screen.getByTestId("error")).toHaveTextContent("none");
    expect(getCsrfToken()).toBe("tok-1");

    await act(async () => {
      screen.getByText("refresh").click();
    });
    await waitFor(() => expect(screen.getByTestId("error")).toHaveTextContent("Proxy blocked"));
    expect(screen.getByTestId("user")).toHaveTextContent("admin@home2.test:ADMIN");
    expect(getCsrfToken()).toBe("tok-1");

    await act(async () => {
      screen.getByText("refresh").click();
    });
    await waitFor(() => expect(screen.getByTestId("error")).toHaveTextContent("Unable to reach the server"));
    expect(screen.getByTestId("user")).toHaveTextContent("admin@home2.test:ADMIN");
    expect(getCsrfToken()).toBe("tok-1");

    await act(async () => {
      screen.getByText("refresh").click();
    });
    await waitFor(() => expect(screen.getByTestId("user")).toHaveTextContent("none"));
    expect(screen.getByTestId("error")).toHaveTextContent("none");
    expect(getCsrfToken()).toBeNull();
  });

  it("handles successful login and logout clearing user, CSRF token, and query cache", async () => {
    const qc = new QueryClient();
    qc.setQueryData(["properties"], [{ id: "p1" }]);

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ code: "UNAUTHENTICATED", message: "Sign in" }, 401))
      .mockResolvedValueOnce(
        jsonResponse({
          user: {
            id: "u2",
            name: "Sup",
            email: "sup@home2.test",
            role: "SUPERVISOR",
            active: true,
            verified: true,
          },
          csrf_token: "tok-login",
        }),
      )
      .mockResolvedValueOnce(jsonResponse({ ok: true }));
    vi.stubGlobal("fetch", fetchMock);

    renderAuthProbe(qc);
    await waitFor(() => expect(screen.getByTestId("loading")).toHaveTextContent("false"));

    await act(async () => {
      screen.getByText("login").click();
    });
    await waitFor(() => expect(screen.getByTestId("user")).toHaveTextContent("sup@home2.test:SUPERVISOR"));
    expect(getCsrfToken()).toBe("tok-login");

    qc.setQueryData(["cached-visit"], { id: "v1" });
    await act(async () => {
      screen.getByText("logout").click();
    });
    await waitFor(() => expect(screen.getByTestId("user")).toHaveTextContent("none"));
    expect(getCsrfToken()).toBeNull();
    expect(screen.getByTestId("error")).toHaveTextContent("none");
    expect(qc.getQueryData(["cached-visit"])).toBeUndefined();
    const [, logoutInit] = fetchMock.mock.calls[2];
    expect((logoutInit.headers as Headers).get("X-CSRF-Token")).toBe("tok-login");
  });

  it("clears local auth state when logout returns 401 for an expired backend session", async () => {
    const qc = new QueryClient();
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        jsonResponse({
          user: {
            id: "u4",
            name: "Admin",
            email: "admin@home2.test",
            role: "ADMIN",
            active: true,
            verified: true,
          },
          csrf_token: "tok-expired",
        }),
      )
      .mockResolvedValueOnce(jsonResponse({ code: "UNAUTHENTICATED", message: "Session expired." }, 401));
    vi.stubGlobal("fetch", fetchMock);

    renderAuthProbe(qc);
    await waitFor(() => expect(screen.getByTestId("user")).toHaveTextContent("admin@home2.test:ADMIN"));
    qc.setQueryData(["stale"], { ok: true });

    await act(async () => {
      screen.getByText("logout").click();
    });

    await waitFor(() => expect(screen.getByTestId("user")).toHaveTextContent("none"));
    expect(getCsrfToken()).toBeNull();
    expect(screen.getByTestId("error")).toHaveTextContent("none");
    expect(qc.getQueryData(["stale"])).toBeUndefined();
  });

  it("preserves auth state on logout HTTP/network failure and allows retry in UI", async () => {
    Element.prototype.scrollIntoView = vi.fn();
    const qc = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const logoutResponses: Array<() => Promise<Response>> = [
      () => Promise.resolve(jsonResponse({ code: "INTERNAL_ERROR", message: "Logout error" }, 500)),
      () => Promise.reject(new TypeError("Network error")),
      () => Promise.resolve(jsonResponse({ ok: true })),
    ];
    const fetchMock = vi.fn((url: string) => {
      if (url === "/api/v1/auth/me") {
        return Promise.resolve(
          jsonResponse({
            user: {
              id: "u3",
              name: "Admin User",
              email: "admin@home2.test",
              role: "ADMIN",
              active: true,
              verified: true,
            },
            csrf_token: "tok-active",
          }),
        );
      }
      if (url.startsWith("/api/v1/dashboard")) {
        return Promise.resolve(
          jsonResponse({
            totals: {
              due: 0,
              inspected: 0,
              approved: 0,
              requires_correction: 0,
              pending: 0,
              excluded: 0,
              submitted_visits: 0,
              open_issues: 0,
              completion_pct: null,
              approval_rate_pct: null,
            },
            properties: [],
          }),
        );
      }
      if (url === "/api/v1/auth/logout") {
        const next = logoutResponses.shift();
        if (next) return next();
      }
      return Promise.resolve(jsonResponse({}));
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/admin"]}>
          <AuthProvider>
            <App />
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await waitFor(() => expect(screen.getByRole("button", { name: "Sign out" })).toBeInTheDocument());

    // First attempt: HTTP 500 -> stays logged in, preserves CSRF token, shows error & retry button
    await act(async () => {
      screen.getByRole("button", { name: "Sign out" }).click();
    });
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Sign-out failed: Logout error"));
    expect(getCsrfToken()).toBe("tok-active");
    expect(screen.getByText("Admin User")).toBeInTheDocument();

    // Second attempt via Retry button: network failure -> stays logged in, shows network message
    await act(async () => {
      screen.getByRole("button", { name: "Retry sign out" }).click();
    });
    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent("Unable to reach the server"),
    );
    expect(getCsrfToken()).toBe("tok-active");

    // Third attempt via Retry button: succeeds -> redirects to /login and clears CSRF token
    await act(async () => {
      screen.getByRole("button", { name: "Retry sign out" }).click();
    });
    await waitFor(() => expect(screen.getByRole("heading", { name: "Digi Room Inspect" })).toBeInTheDocument());
    expect(getCsrfToken()).toBeNull();
  });
});

describe("camera utilities", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("validates maxEdge, quality, empty files, and non-image files", async () => {
    const video = { videoWidth: 100, videoHeight: 100 } as HTMLVideoElement;
    await expect(captureFrameToJpegBlob(video, 0, 0.8)).rejects.toThrow(/maxEdge/);
    await expect(captureFrameToJpegBlob(video, 1600, 1.5)).rejects.toThrow(/quality/);
    await expect(captureFrameToJpegBlob({ videoWidth: 0, videoHeight: 0 } as HTMLVideoElement)).rejects.toThrow(
      /not ready/,
    );

    const empty = new File([], "empty.jpg", { type: "image/jpeg" });
    await expect(imageFileToJpegBlob(empty)).rejects.toThrow(/empty/);

    const textFile = new File(["hello"], "note.txt", { type: "text/plain" });
    await expect(imageFileToJpegBlob(textFile)).rejects.toThrow(/Only image files/);
  });

  it("scales image files, revokes object URLs, and resets canvas buffers", async () => {
    const origCreateObjectURL = Object.getOwnPropertyDescriptor(URL, "createObjectURL");
    const origRevokeObjectURL = Object.getOwnPropertyDescriptor(URL, "revokeObjectURL");
    const createSpy = vi.fn().mockReturnValue("blob:mock-url");
    const revokeSpy = vi.fn();
    Object.defineProperty(URL, "createObjectURL", { value: createSpy, configurable: true, writable: true });
    Object.defineProperty(URL, "revokeObjectURL", { value: revokeSpy, configurable: true, writable: true });

    try {
      const drawImage = vi.fn();
      const mockCanvas = {
        width: 0,
        height: 0,
        getContext: () => ({ drawImage }),
        toBlob: (cb: (b: Blob | null) => void) => cb(new Blob(["jpeg-bytes"], { type: "image/jpeg" })),
      };
      const origCreateElement = document.createElement.bind(document);
      vi.spyOn(document, "createElement").mockImplementation((tag: string) => {
        if (tag === "canvas") return mockCanvas as unknown as HTMLCanvasElement;
        return origCreateElement(tag);
      });

      class MockImage {
        naturalWidth = 3200;
        naturalHeight = 1600;
        onload: (() => void) | null = null;
        onerror: (() => void) | null = null;
        set src(_val: string) {
          queueMicrotask(() => this.onload?.());
        }
      }
      vi.stubGlobal("Image", MockImage);

      const file = new File(["raw-img"], "room.jpg", { type: "image/jpeg" });
      const result = await imageFileToJpegBlob(file, 1600, 0.82);

      expect(result.width).toBe(1600);
      expect(result.height).toBe(800);
      expect(result.blob.type).toBe("image/jpeg");
      expect(drawImage).toHaveBeenCalledWith(expect.any(MockImage), 0, 0, 1600, 800);
      expect(createSpy).toHaveBeenCalledWith(file);
      expect(revokeSpy).toHaveBeenCalledWith("blob:mock-url");
      expect(mockCanvas.width).toBe(0);
      expect(mockCanvas.height).toBe(0);
    } finally {
      if (origCreateObjectURL) {
        Object.defineProperty(URL, "createObjectURL", origCreateObjectURL);
      } else {
        delete (URL as unknown as Record<string, unknown>).createObjectURL;
      }
      if (origRevokeObjectURL) {
        Object.defineProperty(URL, "revokeObjectURL", origRevokeObjectURL);
      } else {
        delete (URL as unknown as Record<string, unknown>).revokeObjectURL;
      }
    }
  });

  it("stops tracks cleanly on startCamera failure and describes errors", async () => {
    const trackStop = vi.fn();
    const stream = { getTracks: () => [{ stop: trackStop }] };
    Object.defineProperty(window, "isSecureContext", { value: true, configurable: true });
    Object.defineProperty(navigator, "mediaDevices", {
      value: { getUserMedia: vi.fn().mockResolvedValue(stream) },
      configurable: true,
    });

    const video = {
      muted: false,
      playsInline: false,
      srcObject: null as unknown,
      play: vi.fn().mockRejectedValueOnce(new Error("play blocked")),
    } as unknown as HTMLVideoElement;

    await expect(startCamera(video)).rejects.toThrow("play blocked");
    expect(trackStop).toHaveBeenCalledTimes(1);
    expect(video.srcObject).toBeNull();

    expect(describeCameraError({ name: "NotAllowedError" })).toContain("Camera permission was denied");
    expect(describeCameraError({ name: "NotFoundError" })).toContain("No camera device");
    expect(describeCameraError(new ApiError(500, "X", "boom"))).toBe("boom");
  });
});
