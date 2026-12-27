import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { StatusBadge, fmtPct, readSessionPref, resolvePropertyId, todayIsoDate, writeSessionPref } from "../components/Ui";
import { SupervisorTodayPage } from "../features/inspections/SupervisorPages";
import { ReportsPage } from "../features/reports/ReportsPage";
import { RosterPage } from "../features/roster/RosterPage";

function makeJsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("UI primitives", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
    window.sessionStorage.clear();
  });

  it("renders status badges clearly", () => {
    render(<StatusBadge status="APPROVED" />);
    expect(screen.getByText("CHECK-IN READY")).toBeInTheDocument();
    render(<StatusBadge status="REQUIRES_CORRECTION" />);
    expect(screen.getByText("WITH CORRECTIONS")).toBeInTheDocument();
  });

  it("formats percentages and null denominator as dash", () => {
    expect(fmtPct(null)).toBe("—");
    expect(fmtPct(75)).toBe("75%");
  });

  it("returns today's ISO calendar date deterministically across timezones and invalid inputs", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-27T20:00:00.000Z"));
    expect(todayIsoDate("America/Los_Angeles")).toBe("2026-12-27");
    expect(todayIsoDate("UTC")).toBe("2026-12-27");
    expect(todayIsoDate("Asia/Kolkata")).toBe("2026-12-28");
    expect(todayIsoDate("Pacific/Auckland")).toBe("2026-12-28");
    expect(todayIsoDate("Invalid/Zone")).toMatch(/^\d{4}-\d{2}-\d{2}$/);
    expect(todayIsoDate("")).toMatch(/^\d{4}-\d{2}-\d{2}$/);
    expect(todayIsoDate()).toMatch(/^\d{4}-\d{2}-\d{2}$/);
  });

  it("defers Blob URL revocation after triggering PDF download", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const createObjectURL = vi.fn(() => "blob:daily-pdf-1");
    const revokeObjectURL = vi.fn();
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL, revokeObjectURL }));
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === "/api/v1/properties") {
          return makeJsonResponse({
            items: [{ id: "prop-1", code: "H2A", name: "Home2 Apartments", address: "", timezone: "Asia/Kolkata", local_date: "2026-12-27" }],
          });
        }
        if (url === "/api/v1/properties/prop-1") {
          return makeJsonResponse({
            property: { id: "prop-1", code: "H2A", name: "Home2 Apartments", address: "", timezone: "Asia/Kolkata", local_date: "2026-12-27" },
          });
        }
        if (url === "/api/v1/properties/prop-1/roster") {
          return makeJsonResponse({
            work_date: "2026-12-27",
            totals: { due: 0, inspected: 0, approved: 0, requires_correction: 0, pending: 0, excluded: 0 },
            items: [],
          });
        }
        if (url.startsWith("/api/v1/properties/prop-1/daily-pdf")) {
          return new Response(new Blob(["%PDF-1.4\n"], { type: "application/pdf" }), {
            status: 200,
            headers: {
              "Content-Type": "application/pdf",
              "Content-Disposition": 'attachment; filename="H2A_2026-12-27.pdf"',
            },
          });
        }
        throw new Error(`Unexpected fetch: ${url}`);
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/app/properties/prop-1"]}>
          <Routes>
            <Route path="/app/properties/:propertyId" element={<SupervisorTodayPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const btn = await screen.findByRole("button", { name: /Download PDF/i });
    await waitFor(() => expect(btn).not.toBeDisabled());
    fireEvent.click(btn);

    await waitFor(() => expect(createObjectURL).toHaveBeenCalledTimes(1));
    expect(clickSpy).toHaveBeenCalledTimes(1);
    expect(revokeObjectURL).not.toHaveBeenCalled();

    vi.advanceTimersByTime(60_000);
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:daily-pdf-1");
  });

  it("persists, switches, and restores selected property filters across navigation", async () => {
    const props = [{ id: "prop-1" }, { id: "prop-2" }];
    writeSessionPref("roster_property_id", "prop-2");
    expect(readSessionPref("roster_property_id")).toBe("prop-2");
    expect(resolvePropertyId(props, readSessionPref("roster_property_id"), props[0].id)).toBe("prop-2");
    expect(resolvePropertyId(props, "missing-id", props[0].id)).toBe("prop-1");
    window.sessionStorage.clear();

    const propertyList = [
      { id: "prop-1", code: "H2A", name: "Home2 Apartments", local_date: "2026-12-27" },
      { id: "prop-2", code: "H2R", name: "Home2 Residency", local_date: "2026-12-27" },
    ];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === "/api/v1/properties") return makeJsonResponse({ items: propertyList });
        if (url.includes("/roster")) return makeJsonResponse({ work_date: "2026-12-27", totals: {}, items: [] });
        if (url.includes("/reports")) return makeJsonResponse({ items: [] });
        if (url === "/api/v1/users") return makeJsonResponse({ items: [] });
        throw new Error(`Unexpected fetch: ${url}`);
      }),
    );

    const qc1 = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view1 = render(
      <QueryClientProvider client={qc1}>
        <MemoryRouter initialEntries={["/admin/roster"]}>
          <RosterPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const rosterSelect1 = (await screen.findByLabelText("Property")) as HTMLSelectElement;
    await waitFor(() => expect(rosterSelect1.value).toBe("prop-1"));

    fireEvent.change(rosterSelect1, { target: { value: "prop-2" } });
    expect(rosterSelect1.value).toBe("prop-2");
    view1.unmount();

    // Remounting without query params restores Home2 Residency instead of resetting to Home2 Apartments
    const qc2 = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view2 = render(
      <QueryClientProvider client={qc2}>
        <MemoryRouter initialEntries={["/admin/roster"]}>
          <RosterPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const rosterSelect2 = (await screen.findByLabelText("Property")) as HTMLSelectElement;
    await waitFor(() => expect(rosterSelect2.value).toBe("prop-2"));

    // Switching back restores Home2 Apartments cleanly
    fireEvent.change(rosterSelect2, { target: { value: "prop-1" } });
    view2.unmount();
    const qc3 = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view3 = render(
      <QueryClientProvider client={qc3}>
        <MemoryRouter initialEntries={["/admin/roster"]}>
          <RosterPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const rosterSelect3 = (await screen.findByLabelText("Property")) as HTMLSelectElement;
    await waitFor(() => expect(rosterSelect3.value).toBe("prop-1"));
    view3.unmount();

    // ReportsPage also persists property selection across unmounts
    const qc4 = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const repView1 = render(
      <QueryClientProvider client={qc4}>
        <MemoryRouter initialEntries={["/admin/reports"]}>
          <ReportsPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const repSelect1 = (await screen.findByDisplayValue("Home2 Apartments")) as HTMLSelectElement;
    fireEvent.change(repSelect1, { target: { value: "prop-2" } });
    expect(repSelect1.value).toBe("prop-2");
    repView1.unmount();

    const qc5 = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc5}>
        <MemoryRouter initialEntries={["/admin/reports"]}>
          <ReportsPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const repSelect2 = (await screen.findByDisplayValue("Home2 Residency")) as HTMLSelectElement;
    expect(repSelect2.value).toBe("prop-2");
  });
});
