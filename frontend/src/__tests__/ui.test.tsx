import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { StatusBadge, fmtPct, fmtTimeOnly, readSessionPref, resolvePropertyId, todayIsoDate, writeSessionPref } from "../components/Ui";
import App from "../App";
import { LoginPage } from "../features/auth/AuthPages";
import { AdminOverview } from "../features/dashboard/AdminOverview";
import { InspectionDetailPage, InspectionVisitPage } from "../features/inspections/InspectionVisitPage";
import { SupervisorTodayPage } from "../features/inspections/SupervisorPages";
import { PropertiesPage } from "../features/properties/PropertiesPage";
import { AuditSettingsPage } from "../features/reports/AuditSettingsPage";
import { ReportsPage } from "../features/reports/ReportsPage";
import { RosterPage } from "../features/roster/RosterPage";
import { AuthProvider } from "../lib/auth";
import * as cameraLib from "../lib/camera";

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

  it("requires main area photos (whether pass or fail) while keeping other failed item photos optional, then scrolls to top with mobile navigation", async () => {
    window.HTMLElement.prototype.scrollIntoView = vi.fn();
    const scrollToSpy = vi.fn();
    window.scrollTo = scrollToSpy;

    const makeInspection = (photos: unknown[], state: "DRAFT" | "SUBMITTED" = "DRAFT") => ({
      inspection: {
        id: "insp-deluxe-1",
        reference: "REF-101",
        parent_id: null,
        roster_id: "roster-1",
        property_id: "prop-1",
        property_code: "H2A",
        property_name: "Home2 Apartments",
        room_number: "101",
        work_date: "2026-12-28",
        state,
        outcome: state === "SUBMITTED" ? "REQUIRES_CORRECTION" : null,
        remarks: null,
        supervisor_name: "Sam",
        started_at: "2026-12-28T10:00:00Z",
        submitted_at: state === "SUBMITTED" ? "2026-12-28T10:10:00Z" : null,
        version: 1,
        room_snapshot: {
          number: "101",
          floor: "1",
          room_type_label: "Deluxe Room",
          room_type_code: "DELUXE",
          features: { bedrooms: 1, bathrooms: 1, living_area: false, kitchen: false, balcony: false },
        },
        checklist_snapshot: {
          template_version: 1,
          photo_policy: {
            min_photos: 2,
            max_photos: 25,
            requirements: [
              { slot: "BEDROOM", label: "Room", accepted_views: ["BEDROOM"] },
              { slot: "BATHROOM", label: "Bathroom", accepted_views: ["BATHROOM"] },
            ],
          },
          items: [
            { item_key: "bed.1.condition", group: "Room", area_index: 1, label: "Bed & furniture clean", optional: false, order: 1 },
            { item_key: "bath.1.condition", group: "Bathroom", area_index: 1, label: "Toilet & shower clean", optional: false, order: 2 },
            { item_key: "towels.linen", group: "Towels & linen", area_index: 1, label: "Towels clean", optional: false, order: 3 },
          ],
        },
        answers: [
          { item_key: "bed.1.condition", result: "PASS", note: null },
          { item_key: "bath.1.condition", result: "FAIL", note: "Broken towel rail" },
          { item_key: "towels.linen", result: "FAIL", note: "Missing hand towel" },
        ],
        photos,
        annotations: [],
        previous_findings: [],
      },
    });

    let currentPhotos: unknown[] = [];
    let currentState: "DRAFT" | "SUBMITTED" = "DRAFT";
    let assignedProperties = [{ id: "prop-1", code: "H2A", name: "Home2 Apartments" }];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === "/api/v1/properties") {
          return makeJsonResponse({ items: assignedProperties });
        }
        if (url === "/api/v1/inspections/insp-deluxe-1") {
          return makeJsonResponse(makeInspection(currentPhotos, currentState));
        }
        if (url === "/api/v1/inspections/insp-deluxe-1/submit") {
          currentState = "SUBMITTED";
          return makeJsonResponse({ id: "insp-deluxe-1", outcome: "REQUIRES_CORRECTION" });
        }
        throw new Error(`Unexpected fetch: ${url}`);
      }),
    );

    const qc1 = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view1 = render(
      <QueryClientProvider client={qc1}>
        <MemoryRouter initialEntries={["/app/inspections/insp-deluxe-1"]}>
          <Routes>
            <Route path="/app/inspections/:inspectionId" element={<InspectionVisitPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const submitBtn = await screen.findByRole("button", { name: /Submit \(With corrections\)/i });
    expect(screen.getByText("Photo required")).toBeInTheDocument();
    expect(screen.getByText("Optional")).toBeInTheDocument();
    expect(screen.getByText("17/150")).toBeInTheDocument();
    expect(screen.getByText("18/150")).toBeInTheDocument();
    expect(screen.getByDisplayValue("Broken towel rail")).toHaveAttribute("maxLength", "150");
    fireEvent.click(submitBtn);

    expect(screen.queryByText("Submit inspection?")).not.toBeInTheDocument();
    expect(screen.getByText(/Please upload the required area photo\(s\) \(2 remaining\) before submitting\./i)).toBeInTheDocument();
    expect(screen.getAllByText("Upload required photo for this area")).toHaveLength(2);
    view1.unmount();

    // Only Room (BEDROOM) uploaded — failed Bathroom main area photo is STILL required
    currentPhotos = [
      {
        id: "photo-bed-1",
        capture_id: "cap-1",
        view_code: "BEDROOM",
        width: 800,
        height: 600,
        state: "READY",
        received_at: "2026-12-28T10:05:00Z",
        url: "/photos/1.jpg",
        thumb_url: "/photos/1_thumb.jpg",
      },
    ];
    const qc2 = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view2 = render(
      <QueryClientProvider client={qc2}>
        <MemoryRouter initialEntries={["/app/inspections/insp-deluxe-1"]}>
          <Routes>
            <Route path="/app/inspections/:inspectionId" element={<InspectionVisitPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const submitBtn2 = await screen.findByRole("button", { name: /Submit \(With corrections\)/i });
    expect(screen.getByRole("button", { name: /Add photo/i })).not.toBeDisabled();
    expect(screen.getByText("✓ 1 photo captured")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /✓ Room/i })).not.toBeDisabled();
    fireEvent.click(submitBtn2);
    expect(screen.queryByText("Submit inspection?")).not.toBeInTheDocument();
    expect(screen.getByText(/Please upload the required area photo\(s\) \(1 remaining\) before submitting\./i)).toBeInTheDocument();
    view2.unmount();

    // Once 2 BEDROOM (max 2 for PASS) and BATHROOM photos are uploaded, Room maxes at 2 and popup opens on submit
    currentPhotos = [
      ...currentPhotos,
      {
        id: "photo-bed-2",
        capture_id: "cap-1b",
        view_code: "BEDROOM",
        width: 800,
        height: 600,
        state: "READY",
        received_at: "2026-12-28T10:05:30Z",
        url: "/photos/1b.jpg",
        thumb_url: "/photos/1b_thumb.jpg",
      },
      {
        id: "photo-bath-1",
        capture_id: "cap-2",
        view_code: "BATHROOM",
        width: 800,
        height: 600,
        state: "READY",
        received_at: "2026-12-28T10:06:00Z",
        url: "/photos/2.jpg",
        thumb_url: "/photos/2_thumb.jpg",
      },
    ];
    const qc3 = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc3}>
        <MemoryRouter initialEntries={["/app/inspections/insp-deluxe-1"]}>
          <Routes>
            <Route path="/app/inspections/:inspectionId" element={<InspectionVisitPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const submitBtn3 = await screen.findByRole("button", { name: /Submit \(With corrections\)/i });
    expect(screen.getByText("Broken towel rail", { selector: "div.small" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Max 2 reached/i })).toBeDisabled();
    expect(screen.getByText("✓ 2/2 photos captured (max)")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /Capture issue photo/i })[0]).not.toBeDisabled();
    expect(screen.getByRole("button", { name: /✓ Room/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: /✓ Bathroom/i })).not.toBeDisabled();
    fireEvent.click(submitBtn3);
    expect(screen.getByText("Submit inspection?")).toBeInTheDocument();

    const confirmBtns = screen.getAllByRole("button", { name: /Submit \(With corrections\)/i });
    fireEvent.click(confirmBtns[confirmBtns.length - 1]);

    expect(await screen.findByText(/Inspection submitted successfully!/i)).toBeInTheDocument();
    expect(scrollToSpy).toHaveBeenCalledWith({ top: 0, behavior: "smooth" });
    expect(screen.queryByRole("link", { name: /← Back/i })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Inspect next room/i })).toHaveAttribute("href", "/app/properties/prop-1");
    expect(screen.queryByRole("link", { name: /Home/i })).not.toBeInTheDocument();

    // When supervisor has multiple assigned properties, Home button is shown too
    assignedProperties = [
      { id: "prop-1", code: "H2A", name: "Home2 Apartments" },
      { id: "prop-2", code: "H2R", name: "Home2 Residency" },
    ];
    const qc4 = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc4}>
        <MemoryRouter initialEntries={["/app/inspections/insp-deluxe-1"]}>
          <Routes>
            <Route path="/app/inspections/:inspectionId" element={<InspectionVisitPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(await screen.findByRole("link", { name: /Home/i })).toHaveAttribute("href", "/app");
  });

  it("filters supervisor rooms and KPIs by datepicker, blocks future dates, and disables action buttons on past dates", async () => {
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
            totals: { due: 1, inspected: 0, approved: 0, requires_correction: 0, pending: 1, excluded: 0 },
            items: [
              {
                id: "r-today-101",
                room_id: "room-101",
                room_number: "101",
                wing: null,
                floor: "1",
                room_type_code: "DELUXE",
                room_type_label: "Deluxe Room",
                status: "PENDING",
                excluded: false,
                exclusion_reason: null,
                access_note: null,
                latest_inspection: null,
                active_draft: null,
                open_issue: null,
              },
            ],
          });
        }
        if (url === "/api/v1/properties/prop-1/roster?date=2026-12-26") {
          return makeJsonResponse({
            work_date: "2026-12-26",
            totals: { due: 2, inspected: 2, approved: 1, requires_correction: 1, pending: 0, excluded: 0 },
            items: [
              {
                id: "r-past-101",
                room_id: "room-101",
                room_number: "101",
                wing: null,
                floor: "1",
                room_type_code: "DELUXE",
                room_type_label: "Deluxe Room",
                status: "APPROVED",
                excluded: false,
                exclusion_reason: null,
                access_note: null,
                latest_inspection: { id: "insp-past-1", outcome: "APPROVED", supervisor_name: "Sam" },
                active_draft: null,
                open_issue: null,
              },
              {
                id: "r-past-102",
                room_id: "room-102",
                room_number: "102",
                wing: null,
                floor: "1",
                room_type_code: "DELUXE",
                room_type_label: "Deluxe Room",
                status: "REQUIRES_CORRECTION",
                excluded: false,
                exclusion_reason: null,
                access_note: null,
                latest_inspection: { id: "insp-past-2", outcome: "REQUIRES_CORRECTION", supervisor_name: "Sam" },
                active_draft: null,
                open_issue: null,
              },
            ],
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

    const dateInput = (await screen.findByLabelText("PDF report date")) as HTMLInputElement;
    expect(dateInput.value).toBe("2026-12-27");
    expect(dateInput.max).toBe("2026-12-27");

    // Today's action buttons are enabled
    fireEvent.click(screen.getByRole("button", { name: /Show all/i }));
    expect(await screen.findByRole("button", { name: "Inspect" })).not.toBeDisabled();
    expect(screen.getByRole("button", { name: "Exclude" })).not.toBeDisabled();
    expect(screen.getByRole("button", { name: "Bulk exclude" })).not.toBeDisabled();

    // Future date is ignored
    fireEvent.change(dateInput, { target: { value: "2026-12-28" } });
    expect(dateInput.value).toBe("2026-12-27");

    // Selecting past date loads that date's KPIs & rooms in read-only mode with disabled action buttons
    fireEvent.change(dateInput, { target: { value: "2026-12-26" } });
    expect(await screen.findByText(/Viewing past date/i)).toBeInTheDocument();
    expect(screen.getByText(/2 of 2 inspected/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Re-check" })).toBeDisabled();
    for (const btn of screen.getAllByRole("button", { name: "Reinspect" })) {
      expect(btn).toBeDisabled();
    }

    // Back to today restores active buttons
    fireEvent.click(screen.getByRole("button", { name: /Back to today/i }));
    expect(await screen.findByText(/0 of 1 inspected/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Inspect" })).not.toBeDisabled();
  });

  it("shows yesterday's open corrections in Fix KPI and filter without rendering a top OPEN CORRECTIONS list", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === "/api/v1/properties") {
          return makeJsonResponse({
            items: [{ id: "prop-1", code: "H2A", name: "Home2 Apartments", address: "", timezone: "Asia/Kolkata", local_date: "2026-12-28" }],
          });
        }
        if (url === "/api/v1/properties/prop-1") {
          return makeJsonResponse({
            property: { id: "prop-1", code: "H2A", name: "Home2 Apartments", address: "", timezone: "Asia/Kolkata", local_date: "2026-12-28" },
          });
        }
        if (url === "/api/v1/properties/prop-1/roster") {
          return makeJsonResponse({
            work_date: "2026-12-28",
            totals: { due: 2, inspected: 0, approved: 0, requires_correction: 0, pending: 2, excluded: 0, open_issues: 1 },
            items: [
              {
                id: "r-101",
                room_id: "room-101",
                room_number: "101",
                wing: null,
                floor: "1",
                room_type_code: "DELUXE",
                room_type_label: "Deluxe Room",
                status: "PENDING",
                excluded: false,
                exclusion_reason: null,
                access_note: null,
                latest_inspection: null,
                active_draft: null,
                open_issue: { id: "issue-1", latest_failed_visit: "insp-yesterday-1" },
              },
              {
                id: "r-102",
                room_id: "room-102",
                room_number: "102",
                wing: null,
                floor: "1",
                room_type_code: "DELUXE",
                room_type_label: "Deluxe Room",
                status: "PENDING",
                excluded: false,
                exclusion_reason: null,
                access_note: null,
                latest_inspection: null,
                active_draft: null,
                open_issue: null,
              },
            ],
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

    const fixLabel = await screen.findByText("Fix");
    expect(fixLabel.parentElement?.querySelector(".kpi-num")?.textContent).toBe("1");
    expect(screen.queryByText(/OPEN CORRECTIONS/i)).not.toBeInTheDocument();

    fireEvent.click(fixLabel);
    expect(await screen.findByText("Open issue")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Reinspect" })).toBeInTheDocument();
    expect(screen.queryByText("102")).not.toBeInTheDocument();
  });

  it("shows only reinspected areas in bottom required area photos during reinspection", async () => {
    window.HTMLElement.prototype.scrollIntoView = vi.fn();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === "/api/v1/inspections/insp-reinspect-1") {
          return makeJsonResponse({
            inspection: {
              id: "insp-reinspect-1",
              reference: "REF-202",
              parent_id: "insp-prev-1",
              roster_id: "roster-2",
              property_id: "prop-1",
              property_code: "H2A",
              property_name: "Home2 Apartments",
              room_number: "202",
              work_date: "2026-12-28",
              state: "DRAFT",
              outcome: null,
              remarks: null,
              supervisor_name: "Sam",
              started_at: "2026-12-28T11:00:00Z",
              submitted_at: null,
              version: 1,
              room_snapshot: {
                number: "202",
                floor: "2",
                room_type_label: "1 BHK Flat",
                room_type_code: "BHK1",
                features: { bedrooms: 1, bathrooms: 1, living_area: true, kitchen: true, balcony: false },
              },
              checklist_snapshot: {
                template_version: 1,
                photo_policy: {
                  min_photos: 4,
                  max_photos: 25,
                  requirements: [
                    { slot: "BEDROOM", label: "Room", accepted_views: ["BEDROOM"] },
                    { slot: "BATHROOM", label: "Bathroom", accepted_views: ["BATHROOM"] },
                    { slot: "LIVING", label: "Common hall", accepted_views: ["LIVING"] },
                    { slot: "KITCHEN", label: "Kitchen", accepted_views: ["KITCHEN"] },
                  ],
                },
                items: [
                  { item_key: "bath.1.condition", group: "Bathroom", area_index: 1, label: "Toilet & shower clean", optional: false, order: 1 },
                ],
              },
              answers: [{ item_key: "bath.1.condition", result: "PASS", note: null }],
              photos: [
                {
                  id: "photo-bath-1",
                  capture_id: "cap-1",
                  view_code: "BATHROOM",
                  width: 800,
                  height: 600,
                  state: "READY",
                  received_at: "2026-12-28T11:02:00Z",
                  url: "/photos/1.jpg",
                  thumb_url: "/photos/1_thumb.jpg",
                },
              ],
              annotations: [],
              previous_findings: [
                { item_key: "bath.1.condition", group: "Bathroom", label: "Toilet & shower clean", note: "Drain blocked" },
              ],
            },
          });
        }
        throw new Error(`Unexpected fetch: ${url}`);
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/app/inspections/insp-reinspect-1"]}>
          <Routes>
            <Route path="/app/inspections/:inspectionId" element={<InspectionVisitPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(await screen.findByText(/Required area photos \(tap to capture\):/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /✓ Bathroom/i })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /[✓○]\s*Room/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Common hall/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Kitchen/i })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Submit \(Check-in ready\)/i }));
    expect(screen.getByText("Submit inspection?")).toBeInTheDocument();
  });

  it("filters daily reports by selected date and clears back to all dates", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === "/api/v1/users") {
          return makeJsonResponse({ items: [] });
        }
        if (url === "/api/v1/properties") {
          return makeJsonResponse({
            items: [{ id: "prop-1", code: "H2A", name: "Home2 Apartments", timezone: "Asia/Kolkata", local_date: "2026-12-28" }],
          });
        }
        if (url === "/api/v1/properties/prop-1/reports") {
          return makeJsonResponse({
            items: [
              {
                id: "rep-28",
                property_name: "Home2 Apartments",
                property_code: "H2A",
                kind: "DAILY",
                work_date: "2026-12-28",
                shift_id: null,
                revision: 1,
                state: "READY",
                filename: "H2A_2026-12-28_daily.pdf",
                byte_count: 1024,
                generated_at: "2026-12-28T10:00:00Z",
                last_error: null,
                deliveries: [],
              },
              {
                id: "rep-27",
                property_name: "Home2 Apartments",
                property_code: "H2A",
                kind: "DAILY",
                work_date: "2026-12-27",
                shift_id: null,
                revision: 1,
                state: "READY",
                filename: "H2A_2026-12-27_daily.pdf",
                byte_count: 1024,
                generated_at: "2026-12-27T10:00:00Z",
                last_error: null,
                deliveries: [],
              },
            ],
          });
        }
        if (url === "/api/v1/properties/prop-1/reports?work_date=2026-12-27") {
          return makeJsonResponse({
            items: [
              {
                id: "rep-27",
                property_name: "Home2 Apartments",
                property_code: "H2A",
                kind: "DAILY",
                work_date: "2026-12-27",
                shift_id: null,
                revision: 1,
                state: "READY",
                filename: "H2A_2026-12-27_daily.pdf",
                byte_count: 1024,
                generated_at: "2026-12-27T10:00:00Z",
                last_error: null,
                deliveries: [],
              },
            ],
          });
        }
        throw new Error(`Unexpected fetch: ${url}`);
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/admin/reports"]}>
          <ReportsPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(await screen.findByText("H2A_2026-12-28_daily.pdf")).toBeInTheDocument();
    expect(screen.getByText("H2A_2026-12-27_daily.pdf")).toBeInTheDocument();

    const filterInput = screen.getByLabelText("Filter reports by date") as HTMLInputElement;
    expect(filterInput.max).toBe("2026-12-28");
    fireEvent.change(filterInput, { target: { value: "2026-12-27" } });

    expect(await screen.findByText("H2A_2026-12-27_daily.pdf")).toBeInTheDocument();
    expect(screen.queryByText("H2A_2026-12-28_daily.pdf")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /All dates/i }));
    expect(await screen.findByText("H2A_2026-12-28_daily.pdf")).toBeInTheDocument();
    expect(screen.getByText("H2A_2026-12-27_daily.pdf")).toBeInTheDocument();
  });

  it("does not save a draft on room open or whitespace-only remarks, and discards draft when cleared", async () => {
    const calls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method || "GET").toUpperCase();
        calls.push(`${method} ${url}`);
        if (url === "/api/v1/properties/prop-1/roster/roster-1/preview") {
          return makeJsonResponse({
            inspection: {
              id: "new",
              reference: "NEW",
              parent_id: null,
              roster_id: "roster-1",
              property_id: "prop-1",
              property_code: "H2A",
              property_name: "Home2 Apartments",
              room_number: "101",
              work_date: "2026-12-28",
              state: "DRAFT",
              outcome: null,
              remarks: null,
              supervisor_name: "Sam",
              started_at: "2026-12-28T10:00:00Z",
              submitted_at: null,
              version: 0,
              room_snapshot: {
                number: "101",
                floor: "1",
                room_type_label: "Deluxe Room",
                room_type_code: "DELUXE",
                features: { bedrooms: 1, bathrooms: 1, living_area: false, kitchen: false, balcony: false },
              },
              checklist_snapshot: {
                template_version: 1,
                photo_policy: {
                  min_photos: 2,
                  max_photos: 25,
                  requirements: [{ slot: "BEDROOM", label: "Room", accepted_views: ["BEDROOM"] }],
                },
                items: [
                  { item_key: "bed.1.condition", group: "Room", area_index: 1, label: "Bed clean", optional: false, order: 1 },
                ],
              },
              answers: [],
              photos: [],
              annotations: [],
              previous_findings: [],
            },
          });
        }
        if (method === "POST" && url === "/api/v1/properties/prop-1/inspections") {
          return makeJsonResponse({ inspection: { id: "draft-created-1", version: 1 } }, 201);
        }
        if (method === "PATCH" && url === "/api/v1/inspections/draft-created-1") {
          return makeJsonResponse({ version: 2, saved_at: "2026-12-28T10:01:00Z" });
        }
        if (method === "POST" && url === "/api/v1/inspections/draft-created-1/discard") {
          return makeJsonResponse({ ok: true, state: "DISCARDED" });
        }
        throw new Error(`Unexpected fetch: ${method} ${url}`);
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/app/properties/prop-1/inspect/roster-1"]}>
          <Routes>
            <Route path="/app/properties/:propertyId/inspect/:rosterId" element={<InspectionVisitPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(await screen.findByText(/Bed clean/i)).toBeInTheDocument();
    expect(calls).toEqual(["GET /api/v1/properties/prop-1/roster/roster-1/preview"]);

    // Typing only spaces in Overall remarks and blurring must NOT create a draft
    const remarksBox = screen.getByLabelText(/Overall remarks/i);
    fireEvent.change(remarksBox, { target: { value: "   " } });
    fireEvent.blur(remarksBox);
    expect(calls).toEqual(["GET /api/v1/properties/prop-1/roster/roster-1/preview"]);
    expect(screen.getByRole("status")).toHaveTextContent("Not yet saved");

    // Clicking Pass creates and saves the draft
    const passBtn = screen.getByRole("button", { name: /✓ Pass/i });
    fireEvent.click(passBtn);
    await waitFor(() => expect(calls).toContain("POST /api/v1/properties/prop-1/inspections"));
    await waitFor(() => expect(calls).toContain("PATCH /api/v1/inspections/draft-created-1"));

    // Unchecking the only answer clears the empty draft automatically
    fireEvent.click(passBtn);
    await waitFor(() => expect(calls).toContain("POST /api/v1/inspections/draft-created-1/discard"));
    expect(await screen.findByText("Not yet saved")).toBeInTheDocument();
  });

  it("closes discard modal and discards reinspection draft cleanly (or surfaces error if discard fails)", async () => {
    window.scrollTo = vi.fn();
    let failDiscardOnce = true;
    const discardCalls: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method || "GET").toUpperCase();
        if (url === "/api/v1/inspections/insp-reinspect-draft") {
          return makeJsonResponse({
            inspection: {
              id: "insp-reinspect-draft",
              reference: "REF-303",
              parent_id: "insp-prev-1",
              roster_id: "roster-3",
              property_id: "prop-1",
              property_code: "H2A",
              property_name: "Home2 Apartments",
              room_number: "303",
              work_date: "2026-12-28",
              state: "DRAFT",
              outcome: null,
              remarks: null,
              supervisor_name: "Sam",
              started_at: "2026-12-28T11:00:00Z",
              submitted_at: null,
              version: 2,
              room_snapshot: {
                number: "303",
                floor: "3",
                room_type_label: "Deluxe Room",
                room_type_code: "DELUXE",
                features: { bedrooms: 1, bathrooms: 1, living_area: false, kitchen: false, balcony: false },
              },
              checklist_snapshot: {
                template_version: 1,
                photo_policy: {
                  min_photos: 1,
                  max_photos: 25,
                  requirements: [{ slot: "BATHROOM", label: "Bathroom", accepted_views: ["BATHROOM"] }],
                },
                items: [
                  { item_key: "bath.1.condition", group: "Bathroom", area_index: 1, label: "Toilet clean", optional: false, order: 1 },
                ],
              },
              answers: [{ item_key: "bath.1.condition", result: "PASS", note: null }],
              photos: [],
              annotations: [],
              previous_findings: [
                { item_key: "bath.1.condition", group: "Bathroom", label: "Toilet clean", note: "Stain" },
              ],
            },
          });
        }
        if (method === "POST" && url === "/api/v1/inspections/insp-reinspect-draft/discard") {
          discardCalls.push(url);
          if (failDiscardOnce) {
            failDiscardOnce = false;
            return makeJsonResponse({ message: "Temporary discard error" }, 500);
          }
          return makeJsonResponse({ ok: true, state: "DISCARDED" });
        }
        throw new Error(`Unexpected fetch: ${method} ${url}`);
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/app/inspections/insp-reinspect-draft"]}>
          <Routes>
            <Route path="/app/inspections/:inspectionId" element={<InspectionVisitPage />} />
            <Route path="/app/properties/:propertyId" element={<div>Property Room List</div>} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    // First attempt returns 500: confirmation modal MUST close and show the error banner
    fireEvent.click(await screen.findByRole("button", { name: "Discard" }));
    expect(screen.getByText("Discard this draft?")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Discard draft" }));
    await waitFor(() => expect(screen.queryByText("Discard this draft?")).not.toBeInTheDocument());
    expect(await screen.findByText("Temporary discard error")).toBeInTheDocument();

    // Retry succeeds and navigates back to property room list
    fireEvent.click(screen.getByRole("button", { name: "Discard" }));
    fireEvent.click(screen.getByRole("button", { name: "Discard draft" }));
    expect(await screen.findByText("Property Room List")).toBeInTheDocument();
    expect(discardCalls).toHaveLength(2);
  });

  it("allows resetting answers on reinspection and toggling password visibility on login page", async () => {
    // 1. Login page password eye toggle
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === "/api/v1/auth/me") {
          return makeJsonResponse({ message: "Unauthenticated" }, 401);
        }
        throw new Error(`Unexpected fetch: ${url}`);
      }),
    );
    const qcAuth = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const loginView = render(
      <QueryClientProvider client={qcAuth}>
        <AuthProvider>
          <MemoryRouter initialEntries={["/login"]}>
            <Routes>
              <Route path="/login" element={<LoginPage />} />
            </Routes>
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    );

    const pwInput = (await screen.findByLabelText("Password")) as HTMLInputElement;
    expect(pwInput.type).toBe("password");
    const toggleBtn = screen.getByRole("button", { name: "Show password" });
    fireEvent.click(toggleBtn);
    expect(pwInput.type).toBe("text");
    expect(screen.getByRole("button", { name: "Hide password" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Hide password" }));
    expect(pwInput.type).toBe("password");
    loginView.unmount();

    // 2. Reinspection page Reset button works and clears answered checks
    const resetRequests: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method || "GET").toUpperCase();
        resetRequests.push(`${method} ${url}`);
        if (url === "/api/v1/inspections/insp-reinspect-reset") {
          return makeJsonResponse({
            inspection: {
              id: "insp-reinspect-reset",
              reference: "REF-404",
              parent_id: "insp-prev-1",
              roster_id: "roster-4",
              property_id: "prop-1",
              property_code: "H2A",
              property_name: "Home2 Apartments",
              room_number: "404",
              work_date: "2026-12-28",
              state: "DRAFT",
              outcome: null,
              remarks: null,
              supervisor_name: "Sam",
              started_at: "2026-12-28T11:00:00Z",
              submitted_at: null,
              version: 2,
              room_snapshot: {
                number: "404",
                floor: "4",
                room_type_label: "Deluxe Room",
                room_type_code: "DELUXE",
                features: { bedrooms: 1, bathrooms: 1, living_area: false, kitchen: false, balcony: false },
              },
              checklist_snapshot: {
                template_version: 1,
                photo_policy: {
                  min_photos: 1,
                  max_photos: 25,
                  requirements: [{ slot: "BATHROOM", label: "Bathroom", accepted_views: ["BATHROOM"] }],
                },
                items: [
                  { item_key: "bath.1.condition", group: "Bathroom", area_index: 1, label: "Toilet clean", optional: false, order: 1 },
                ],
              },
              answers: [{ item_key: "bath.1.condition", result: "PASS", note: null }],
              photos: [],
              annotations: [],
              previous_findings: [
                { item_key: "bath.1.condition", group: "Bathroom", label: "Toilet clean", note: "Drain blocked" },
              ],
            },
          });
        }
        if (method === "POST" && url === "/api/v1/inspections/insp-reinspect-reset/discard") {
          return makeJsonResponse({ ok: true, state: "DISCARDED" });
        }
        throw new Error(`Unexpected fetch: ${method} ${url}`);
      }),
    );

    const qcRe = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qcRe}>
        <MemoryRouter initialEntries={["/app/inspections/insp-reinspect-reset"]}>
          <Routes>
            <Route path="/app/inspections/:inspectionId" element={<InspectionVisitPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const resetBtn = await screen.findByRole("button", { name: "Reset" });
    fireEvent.click(resetBtn);
    expect(screen.getByText("Reset all checks?")).toBeInTheDocument();
    const resetButtons = screen.getAllByRole("button", { name: "Reset" });
    fireEvent.click(resetButtons[resetButtons.length - 1]);
    await waitFor(() => expect(resetRequests).toContain("POST /api/v1/inspections/insp-reinspect-reset/discard"));
    expect(screen.getByText("0/1 checks · 0 photos")).toBeInTheDocument();
  });

  it("formats property daily dispatch time in 12-hour AM/PM format", async () => {
    expect(fmtTimeOnly("00:00")).toBe("12:00 AM");
    expect(fmtTimeOnly("00:05")).toBe("12:05 AM");
    expect(fmtTimeOnly("12:00")).toBe("12:00 PM");
    expect(fmtTimeOnly("15:45")).toBe("03:45 PM");

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === "/api/v1/properties") {
          return makeJsonResponse({
            items: [
              {
                id: "prop-1",
                code: "H2A",
                name: "Home2 Apartments",
                kind: "SERVICED_APARTMENT",
                address: "123 Main St",
                timezone: "Asia/Kolkata",
                send_at_local: "00:05",
                reports_enabled: true,
                active: true,
                version: 1,
                local_date: "2026-12-28",
              },
              {
                id: "prop-2",
                code: "H2H",
                name: "Home2 Suites",
                kind: "HOTEL",
                address: "456 Park Ave",
                timezone: "Asia/Kolkata",
                send_at_local: "14:30",
                reports_enabled: false,
                active: true,
                version: 1,
                local_date: "2026-12-28",
              },
            ],
          });
        }
        if (url === "/api/v1/users") {
          return makeJsonResponse({ items: [] });
        }
        throw new Error(`Unexpected fetch: ${url}`);
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/admin/properties"]}>
          <PropertiesPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(await screen.findByText("12:05 AM")).toBeInTheDocument();
    expect(screen.getByText("02:30 PM")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Add property" }));
    expect(screen.getByText(/Next morning \(Asia\/Kolkata\) · 12:05 AM/)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Daily dispatch time hour"), { target: { value: "2" } });
    fireEvent.change(screen.getByLabelText("Daily dispatch time minute"), { target: { value: "30" } });
    fireEvent.change(screen.getByLabelText("Daily dispatch time AM or PM"), { target: { value: "PM" } });
    expect(screen.getByText(/Next morning \(Asia\/Kolkata\) · 02:30 PM/)).toBeInTheDocument();
  });

  it("filters audit log events by user, date, action, and property", async () => {
    const today = todayIsoDate();
    const [ty, tm, td] = today.split("-").map(Number);
    const todayNoonIso = new Date(ty, tm - 1, td, 12, 0, 0).toISOString();
    const prevDate = new Date(ty, tm - 1, td - 2, 12, 0, 0);
    const prevIso = prevDate.toISOString();
    const prevDateStr = `${prevDate.getFullYear()}-${String(prevDate.getMonth() + 1).padStart(2, "0")}-${String(prevDate.getDate()).padStart(2, "0")}`;

    const allEvents = [
      {
        id: "ev-1",
        actor_label: "Alice Admin",
        property_id: "prop-1",
        action: "report.downloaded",
        entity_kind: "report",
        entity_id: "rep-1",
        details: { filename: "H2A_daily.pdf" },
        occurred_at: todayNoonIso,
      },
      {
        id: "ev-2",
        actor_label: "Sam Supervisor",
        property_id: null,
        action: "auth.login",
        entity_kind: "user",
        entity_id: "u-2",
        details: {},
        occurred_at: prevIso,
      },
      {
        id: "ev-3",
        actor_label: "Bob Admin",
        property_id: "prop-2",
        action: "inspection.submitted",
        entity_kind: "inspection",
        entity_id: "insp-9",
        details: { room_number: "205" },
        occurred_at: todayNoonIso,
      },
    ];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === "/api/v1/properties") {
          return makeJsonResponse({
            items: [
              { id: "prop-1", name: "Home2 Apartments" },
              { id: "prop-2", name: "Home2 Suites" },
            ],
          });
        }
        if (url.startsWith("/api/v1/audit-events")) {
          return makeJsonResponse({ items: allEvents });
        }
        throw new Error(`Unexpected fetch: ${url}`);
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/admin/audit"]}>
          <AuditSettingsPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    // Defaults to Logins tab
    expect(await screen.findByText("Sam Supervisor")).toBeInTheDocument();
    expect(screen.queryByText("Alice Admin")).not.toBeInTheDocument();

    // Filter Logins by date (previous day)
    fireEvent.change(screen.getByLabelText("Filter by date"), { target: { value: prevDateStr } });
    expect(screen.getByText("Sam Supervisor")).toBeInTheDocument();

    // Switch to All activity and clear filters
    fireEvent.click(screen.getByRole("button", { name: "All activity" }));
    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));

    expect(await screen.findByText("Alice Admin")).toBeInTheDocument();
    expect(screen.getByText("Bob Admin")).toBeInTheDocument();

    // Filter by user
    fireEvent.change(screen.getByLabelText("Filter by user"), { target: { value: "alice" } });
    expect(screen.getByText("Alice Admin")).toBeInTheDocument();
    expect(screen.queryByText("Bob Admin")).not.toBeInTheDocument();

    // Clear user, filter by property & action
    fireEvent.change(screen.getByLabelText("Filter by user"), { target: { value: "" } });
    fireEvent.change(screen.getByLabelText("Filter by property"), { target: { value: "prop-2" } });
    fireEvent.change(screen.getByLabelText("Filter by action"), { target: { value: "inspection." } });
    expect(screen.getByText("Bob Admin")).toBeInTheDocument();
    expect(screen.queryByText("Alice Admin")).not.toBeInTheDocument();
  });

  it("asks for confirmation before starting a Re-check on an already Check-in ready room", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === "/api/v1/properties") {
          return makeJsonResponse({
            items: [{ id: "prop-1", code: "H2A", name: "Home2 Apartments", address: "", timezone: "Asia/Kolkata", local_date: "2026-12-28" }],
          });
        }
        if (url === "/api/v1/properties/prop-1") {
          return makeJsonResponse({
            property: { id: "prop-1", code: "H2A", name: "Home2 Apartments", address: "", timezone: "Asia/Kolkata", local_date: "2026-12-28" },
          });
        }
        if (url === "/api/v1/properties/prop-1/roster") {
          return makeJsonResponse({
            work_date: "2026-12-28",
            totals: { due: 1, inspected: 1, approved: 1, requires_correction: 0, pending: 0, excluded: 0 },
            items: [
              {
                id: "r-approved",
                room_id: "rm-1",
                room_number: "101",
                wing: null,
                floor: "1",
                room_type_code: "DELUXE",
                room_type_label: "Deluxe Room",
                status: "APPROVED",
                excluded: false,
                exclusion_reason: null,
                access_note: null,
                latest_inspection: { id: "insp-1", outcome: "APPROVED", supervisor_name: "Sam" },
                active_draft: null,
                open_issue: null,
              },
            ],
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
            <Route path="/app/properties/:propertyId/inspect/:rosterId" element={<div>Inspect Route Reached</div>} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    fireEvent.click(await screen.findByRole("button", { name: /Show all/i }));
    const recheckBtn = await screen.findByRole("button", { name: "Re-check" });
    fireEvent.click(recheckBtn);

    expect(screen.getByText("Re-check Room 101?")).toBeInTheDocument();
    expect(screen.getByText(/already inspected and Check-in ready/i)).toBeInTheDocument();
    expect(screen.queryByText("Inspect Route Reached")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByText("Re-check Room 101?")).not.toBeInTheDocument();
    expect(screen.queryByText("Inspect Route Reached")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Re-check" }));
    fireEvent.click(screen.getByRole("button", { name: "Start re-check" }));
    expect(await screen.findByText("Inspect Route Reached")).toBeInTheDocument();
  });

  it("allows multi-selecting sub-rooms in the individual room Exclude popup", async () => {
    const patchBodies: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method || "GET").toUpperCase();
        if (url === "/api/v1/properties") {
          return makeJsonResponse({
            items: [{ id: "prop-1", code: "H2A", name: "Home2 Apartments", address: "", timezone: "Asia/Kolkata", local_date: "2026-12-28" }],
          });
        }
        if (url === "/api/v1/properties/prop-1") {
          return makeJsonResponse({
            property: { id: "prop-1", code: "H2A", name: "Home2 Apartments", address: "", timezone: "Asia/Kolkata", local_date: "2026-12-28" },
          });
        }
        if (url === "/api/v1/properties/prop-1/roster") {
          return makeJsonResponse({
            work_date: "2026-12-28",
            totals: { due: 1, inspected: 0, approved: 0, requires_correction: 0, pending: 1, excluded: 0 },
            items: [
              {
                id: "r-flat",
                room_id: "rm-flat",
                room_number: "301",
                wing: null,
                floor: "3",
                room_type_code: "3BHK",
                room_type_label: "3BHK Flat",
                status: "PENDING",
                excluded: false,
                exclusion_reason: null,
                access_note: null,
                latest_inspection: null,
                active_draft: null,
                open_issue: null,
                features: { bedrooms: 3, sub_rooms: ["301-A", "301-B", "301-C"] },
              },
            ],
          });
        }
        if (method === "PATCH" && url === "/api/v1/properties/prop-1/roster/r-flat") {
          patchBodies.push(JSON.parse(String(init?.body || "{}")));
          return makeJsonResponse({ ok: true });
        }
        throw new Error(`Unexpected fetch: ${method} ${url}`);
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

    fireEvent.click(await screen.findByRole("button", { name: /Show all/i }));
    fireEvent.click(await screen.findByRole("button", { name: "Exclude" }));

    expect(screen.getByText("Which part to exclude? (0/3 selected)")).toBeInTheDocument();
    expect(screen.getByLabelText("301-A")).not.toBeChecked();
    expect(screen.getByLabelText("301-B")).not.toBeChecked();
    expect(screen.getByLabelText("301-C")).not.toBeChecked();

    fireEvent.click(screen.getByLabelText("301-A"));
    fireEvent.click(screen.getByLabelText("301-C"));
    expect(screen.getByText("Which part to exclude? (2/3 selected)")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Stayover" }));
    fireEvent.click(screen.getByRole("button", { name: "Exclude 2 room(s)" }));

    await waitFor(() => expect(patchBodies).toHaveLength(1));
    expect(patchBodies[0]).toEqual({
      exclude_sub_rooms: ["301-A", "301-C"],
      exclusion_reason: "Stayover",
    });
  });

  it("greets logged-in supervisor by username and admin by name in the top-right header", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === "/api/v1/auth/me") {
          return makeJsonResponse({
            user: {
              id: "sup-1",
              name: "Mohammed Rizwan",
              email: "rizwan",
              role: "SUPERVISOR",
              active: true,
              verified: false,
            },
            csrf_token: "csrf-sup",
          });
        }
        if (url === "/api/v1/properties") {
          return makeJsonResponse({ items: [], open_draft: null });
        }
        throw new Error(`Unexpected fetch: ${url}`);
      }),
    );

    const qcSup = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { unmount } = render(
      <QueryClientProvider client={qcSup}>
        <MemoryRouter initialEntries={["/app"]}>
          <AuthProvider>
            <App />
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await waitFor(() => expect(screen.getByText("rizwan")).toBeInTheDocument());
    expect(screen.getByText((_c, el) => el?.className === "topbar-user-name" && el.textContent === "Hi, rizwan")).toBeInTheDocument();
    unmount();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === "/api/v1/auth/me") {
          return makeJsonResponse({
            user: {
              id: "adm-1",
              name: "Ayesha Admin",
              email: "ayesha@home2.test",
              role: "ADMIN",
              active: true,
              verified: true,
            },
            csrf_token: "csrf-adm",
          });
        }
        if (url === "/api/v1/users" || url === "/api/v1/properties") {
          return makeJsonResponse({ items: [] });
        }
        if (url.startsWith("/api/v1/dashboard")) {
          return makeJsonResponse({
            totals: { due: 0, inspected: 0, approved: 0, requires_correction: 0, pending: 0, excluded: 0, submitted_visits: 0, open_issues: 0, completion_pct: null, approval_rate_pct: null },
            properties: [],
          });
        }
        throw new Error(`Unexpected fetch: ${url}`);
      }),
    );

    const qcAdm = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qcAdm}>
        <MemoryRouter initialEntries={["/admin/users"]}>
          <AuthProvider>
            <App />
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await waitFor(() => expect(screen.getByText("Ayesha Admin")).toBeInTheDocument());
    expect(screen.getByText((_c, el) => el?.className === "topbar-user-name" && el.textContent === "Hi, Ayesha Admin")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Go back" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sign out" }).closest(".topbar-meta")).toBeTruthy();
  });

  it("defaults AdminOverview datepicker to today, omits Local date column, and filters open issues by selected date", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === "/api/v1/dashboard") {
          return makeJsonResponse({
            totals: {
              due: 5,
              inspected: 2,
              approved: 2,
              requires_correction: 0,
              pending: 3,
              excluded: 0,
              submitted_visits: 2,
              open_issues: 0,
              completion_pct: 40,
              approval_rate_pct: 100,
            },
            properties: [
              {
                property_id: "prop-1",
                property_code: "H2A",
                property_name: "Home2 Apartments",
                timezone: "Asia/Kolkata",
                work_date: "2026-12-28",
                due: 5,
                inspected: 2,
                approved: 2,
                requires_correction: 0,
                pending: 3,
                excluded: 0,
                submitted_visits: 2,
                open_issues: 0,
                completion_pct: 40,
                approval_rate_pct: 100,
                last_report_state: null,
                last_email_state: null,
              },
            ],
          });
        }
        if (url === "/api/v1/dashboard?date=2026-12-27") {
          return makeJsonResponse({
            totals: {
              due: 5,
              inspected: 5,
              approved: 4,
              requires_correction: 1,
              pending: 0,
              excluded: 0,
              submitted_visits: 5,
              open_issues: 1,
              completion_pct: 100,
              approval_rate_pct: 80,
            },
            properties: [
              {
                property_id: "prop-1",
                property_code: "H2A",
                property_name: "Home2 Apartments",
                timezone: "Asia/Kolkata",
                work_date: "2026-12-27",
                due: 5,
                inspected: 5,
                approved: 4,
                requires_correction: 1,
                pending: 0,
                excluded: 0,
                submitted_visits: 5,
                open_issues: 1,
                completion_pct: 100,
                approval_rate_pct: 80,
                last_report_state: "READY",
                last_email_state: "ACCEPTED",
              },
            ],
          });
        }
        throw new Error(`Unexpected fetch: ${url}`);
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/admin"]}>
          <AdminOverview />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const dateInput = (await screen.findByLabelText("Work date")) as HTMLInputElement;
    expect(dateInput.value).toBe("2026-12-28");
    expect(dateInput.max).toBe("2026-12-28");
    expect(screen.queryByText("Local date")).not.toBeInTheDocument();
    expect(screen.queryByText("Open issues")).not.toBeInTheDocument();
    expect(screen.queryByText(/Open unresolved issues/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Submitted visits/i)).not.toBeInTheDocument();

    // Future dates are blocked
    fireEvent.change(screen.getByLabelText("Work date"), { target: { value: "2026-12-29" } });
    expect((screen.getByLabelText("Work date") as HTMLInputElement).value).toBe("2026-12-28");

    // Selecting a past date shows that date's open issues and Today reset button
    fireEvent.change(screen.getByLabelText("Work date"), { target: { value: "2026-12-27" } });
    expect(await screen.findByText("ACCEPTED")).toBeInTheDocument();
    expect((screen.getByLabelText("Work date") as HTMLInputElement).value).toBe("2026-12-27");

    fireEvent.click(screen.getByRole("button", { name: "Today" }));
    expect(await screen.findByText("Inspected (40%)")).toBeInTheDocument();
    expect(screen.queryByText("ACCEPTED")).not.toBeInTheDocument();
    expect((screen.getByLabelText("Work date") as HTMLInputElement).value).toBe("2026-12-28");
  });

  it("opens Evidence photos in an in-page lightbox with Previous/Next navigation and shows flat/sub-room numbers", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === "/api/v1/inspections/insp-2bhk") {
          return makeJsonResponse({
            inspection: {
              id: "insp-2bhk",
              reference: "INSP2BHK",
              parent_id: null,
              roster_id: "roster-2bhk",
              property_id: "prop-1",
              property_code: "H2S",
              property_name: "Home2 Suites",
              room_number: "F.102",
              work_date: "2026-12-29",
              state: "SUBMITTED",
              outcome: "APPROVED",
              remarks: null,
              supervisor_name: "Sam",
              started_at: "2026-12-29T00:00:00Z",
              submitted_at: "2026-12-29T01:45:00Z",
              version: 3,
              room_snapshot: {
                number: "F.102",
                floor: "1",
                room_type_label: "2BHK Flat",
                room_type_code: "BHK2_STD",
                features: { bedrooms: 2, bathrooms: 2, living_area: true, kitchen: true, sub_rooms: ["103", "104"] },
              },
              checklist_snapshot: {
                template_version: 1,
                photo_policy: { min_photos: 2, max_photos: 25, requirements: [] },
                items: [
                  { item_key: "bed.1.condition", group: "Room 103", area_index: 1, label: "Room clean", optional: false, order: 1 },
                ],
              },
              answers: [{ item_key: "bed.1.condition", result: "PASS", note: null }],
              photos: [
                {
                  id: "ph-1",
                  capture_id: "c-1",
                  view_code: "BEDROOM",
                  area_label: "Room 103",
                  area_type: "Room",
                  display_label: "F.102 · Room 103",
                  outcome_status: "PASS",
                  defect_note: null,
                  width: 800,
                  height: 600,
                  state: "READY",
                  received_at: "2026-12-29T00:03:00Z",
                  url: "/api/v1/inspections/insp-2bhk/photos/ph-1",
                  thumb_url: "/api/v1/inspections/insp-2bhk/photos/ph-1?size=thumb",
                },
                {
                  id: "ph-2",
                  capture_id: "c-2",
                  view_code: "BATHROOM",
                  area_label: "Bathroom 104",
                  area_type: "Bathroom",
                  display_label: "F.102 · Bathroom 104",
                  outcome_status: "FAIL",
                  defect_note: "Tap leaking",
                  width: 800,
                  height: 600,
                  state: "READY",
                  received_at: "2026-12-29T01:45:00Z",
                  url: "/api/v1/inspections/insp-2bhk/photos/ph-2",
                  thumb_url: "/api/v1/inspections/insp-2bhk/photos/ph-2?size=thumb",
                },
              ],
              annotations: [],
              previous_findings: [],
            },
          });
        }
        throw new Error(`Unexpected fetch: ${url}`);
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { container } = render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/admin/inspections/insp-2bhk"]}>
          <Routes>
            <Route path="/admin/inspections/:inspectionId" element={<InspectionDetailPage adminView />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(await screen.findByText(/Room F\.102 \(Rooms: 103, 104\)/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Back to inspections/i })).toHaveAttribute(
      "href",
      "/admin/roster?property_id=prop-1&date=2026-12-29",
    );
    expect(screen.getByText("F.102 · Room 103")).toBeInTheDocument();
    expect(screen.getByText("F.102 · Bathroom 104")).toBeInTheDocument();
    expect(screen.getByText("Note: Tap leaking")).toBeInTheDocument();
    expect(container.querySelectorAll(".photo-card.photo-pass")).toHaveLength(1);
    expect(container.querySelectorAll(".photo-card.photo-fail")).toHaveLength(1);
    expect(container.querySelectorAll('a[target="_blank"]')).toHaveLength(0);

    fireEvent.click(screen.getByRole("button", { name: "View F.102 · Room 103" }));
    const dialog = await screen.findByRole("dialog", { name: "Evidence photo viewer" });
    expect(dialog).toBeInTheDocument();
    expect(screen.getByText("1 / 2")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Next photo" }));
    expect(screen.getByText("2 / 2")).toBeInTheDocument();
    expect(within(dialog).getByText("Note: Tap leaking")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Previous photo" }));
    expect(screen.getByText("1 / 2")).toBeInTheDocument();
    expect(within(dialog).queryByText("Note: Tap leaking")).not.toBeInTheDocument();

    const stageImg = within(dialog).getByRole("img", { name: "F.102 · Room 103" });
    const stage = stageImg.parentElement!;
    fireEvent.touchStart(stage, { touches: [{ clientX: 260, clientY: 200 }] });
    fireEvent.touchEnd(stage, { changedTouches: [{ clientX: 120, clientY: 205 }] });
    expect(screen.getByText("2 / 2")).toBeInTheDocument();
    expect(within(dialog).getByText("Note: Tap leaking")).toBeInTheDocument();

    fireEvent.touchStart(stage, { touches: [{ clientX: 120, clientY: 200 }] });
    fireEvent.touchEnd(stage, { changedTouches: [{ clientX: 260, clientY: 195 }] });
    expect(screen.getByText("1 / 2")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Close photo viewer" }));
    expect(screen.queryByRole("dialog", { name: "Evidence photo viewer" })).not.toBeInTheDocument();
  });

  it("shows a View inspection button on inspected room cards in supervisor floor list to open read-only inspection details", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === "/api/v1/properties") {
          return makeJsonResponse({
            items: [{ id: "prop-1", code: "H2A", name: "Home2 Apartments", address: "", timezone: "Asia/Kolkata", local_date: "2026-12-29" }],
          });
        }
        if (url === "/api/v1/properties/prop-1") {
          return makeJsonResponse({
            property: { id: "prop-1", code: "H2A", name: "Home2 Apartments", address: "", timezone: "Asia/Kolkata", local_date: "2026-12-29" },
          });
        }
        if (url === "/api/v1/properties/prop-1/roster") {
          return makeJsonResponse({
            work_date: "2026-12-29",
            totals: { due: 2, inspected: 1, pending: 1, approved: 1, requires_correction: 0, excluded: 0 },
            items: [
              {
                id: "roster-101",
                room_id: "room-101",
                room_number: "101",
                wing: null,
                floor: "1",
                room_type_code: "DELUXE",
                room_type_label: "Deluxe Room",
                status: "APPROVED",
                excluded: false,
                exclusion_reason: null,
                access_note: null,
                latest_inspection: { id: "insp-sup-101", outcome: "APPROVED", supervisor_name: "Sam" },
                active_draft: null,
                open_issue: null,
              },
              {
                id: "roster-102",
                room_id: "room-102",
                room_number: "102",
                wing: null,
                floor: "1",
                room_type_code: "DELUXE",
                room_type_label: "Deluxe Room",
                status: "PENDING",
                excluded: false,
                exclusion_reason: null,
                access_note: null,
                latest_inspection: null,
                active_draft: null,
                open_issue: null,
              },
            ],
          });
        }
        if (url === "/api/v1/inspections/insp-sup-101") {
          return makeJsonResponse({
            inspection: {
              id: "insp-sup-101",
              reference: "INSP101",
              parent_id: null,
              roster_id: "roster-101",
              property_id: "prop-1",
              property_code: "H2A",
              property_name: "Home2 Apartments",
              room_number: "101",
              work_date: "2026-12-29",
              state: "SUBMITTED",
              outcome: "APPROVED",
              remarks: "All clean",
              supervisor_name: "Sam",
              started_at: "2026-12-29T05:00:00Z",
              submitted_at: "2026-12-29T05:10:00Z",
              version: 2,
              room_snapshot: { number: "101", floor: "1", room_type_label: "Deluxe Room", room_type_code: "DELUXE", features: {} },
              checklist_snapshot: {
                template_version: 1,
                photo_policy: { min_photos: 2, max_photos: 25, requirements: [] },
                items: [{ item_key: "bed.1.condition", group: "Room", area_index: 1, label: "Bed clean", optional: false, order: 1 }],
              },
              answers: [{ item_key: "bed.1.condition", result: "PASS", note: null }],
              photos: [],
              annotations: [],
              previous_findings: [],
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
            <Route path="/app/inspections/:inspectionId" element={<InspectionVisitPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    fireEvent.click(await screen.findByRole("button", { name: /Floor 1/i }));
    const viewLinks = screen.getAllByRole("link", { name: /View inspection/i });
    expect(viewLinks).toHaveLength(1);
    expect(viewLinks[0]).toHaveAttribute("href", "/app/inspections/insp-sup-101");

    fireEvent.click(viewLinks[0]);
    expect(await screen.findByText(/Submitted record \(read-only\)\. Work date: 29\/12\/2026\./i)).toBeInTheDocument();
    expect(screen.getByText("Bed clean")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Back to rooms/i })).toHaveAttribute("href", "/app/properties/prop-1");
  });

  it("keeps 2BHK multi-photo uploads strictly isolated to Room A vs Room B across uploads and draft resumes", async () => {
    window.localStorage.clear();
    vi.spyOn(cameraLib, "imageFileToJpegBlob").mockResolvedValue({
      blob: new Blob(["jpeg"], { type: "image/jpeg" }),
      width: 800,
      height: 600,
    });

    const checklistItems = [
      { item_key: "bed.1.condition", group: "Room 103", area_index: 1, label: "Room 103 clean", optional: false, order: 1 },
      { item_key: "bed.2.condition", group: "Room 104", area_index: 2, label: "Room 104 clean", optional: false, order: 2 },
      { item_key: "bath.1.condition", group: "Bathroom 103", area_index: 1, label: "Bathroom 103 clean", optional: false, order: 3 },
      { item_key: "bath.2.condition", group: "Bathroom 104", area_index: 2, label: "Bathroom 104 clean", optional: false, order: 4 },
    ];
    const roomSnapshot = {
      number: "F.102",
      floor: "1",
      room_type_label: "2 BHK Flat",
      room_type_code: "BHK2",
      features: { bedrooms: 2, bathrooms: 2, living_area: false, kitchen: false, sub_rooms: ["103", "104"] },
    };
    const photoPolicy = {
      min_photos: 2,
      max_photos: 25,
      requirements: [
        { slot: "BEDROOM", label: "Room", accepted_views: ["BEDROOM"] },
        { slot: "BATHROOM", label: "Bathroom", accepted_views: ["BATHROOM"] },
      ],
    };

    const serverPhotos: Array<Record<string, unknown>> = [];
    const uploadedPayloads: Array<{ view_code: FormDataEntryValue | null; area_label: FormDataEntryValue | null }> = [];
    let draftVersion = 1;
    let draftCreated = false;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method || "GET").toUpperCase();
        if (url === "/api/v1/properties/prop-1/roster/roster-2bhk/preview") {
          return makeJsonResponse({
            inspection: {
              id: "new",
              reference: "NEW",
              parent_id: null,
              roster_id: "roster-2bhk",
              property_id: "prop-1",
              property_code: "H2A",
              property_name: "Home2 Apartments",
              room_number: "F.102",
              work_date: "2026-12-29",
              state: "DRAFT",
              outcome: null,
              remarks: null,
              supervisor_name: "Sam",
              started_at: "2026-12-29T05:00:00Z",
              submitted_at: null,
              version: 0,
              room_snapshot: roomSnapshot,
              checklist_snapshot: { template_version: 1, photo_policy: photoPolicy, items: checklistItems },
              answers: [],
              photos: [],
              annotations: [],
              previous_findings: [],
            },
          });
        }
        if (url === "/api/v1/properties/prop-1/inspections" && method === "POST") {
          draftCreated = true;
          draftVersion = 1;
          return makeJsonResponse({ inspection: { id: "draft-2bhk-1", version: draftVersion } }, 201);
        }
        if (url === "/api/v1/inspections/draft-2bhk-1" && method === "PATCH") {
          draftVersion += 1;
          return makeJsonResponse({ version: draftVersion, saved_at: "2026-12-29T05:01:00Z" });
        }
        if (url === "/api/v1/inspections/draft-2bhk-1/photos" && method === "POST") {
          const fd = init?.body as FormData;
          const viewCode = fd.get("view_code");
          const areaLabel = fd.get("area_label");
          uploadedPayloads.push({ view_code: viewCode, area_label: areaLabel });
          draftVersion += 1;
          const nextNum = serverPhotos.length + 1;
          const photoObj = {
            id: `ph-2bhk-${nextNum}`,
            capture_id: `cap-${nextNum}`,
            view_code: String(viewCode || "OVERVIEW"),
            area_label: areaLabel ? String(areaLabel) : null,
            area_type: String(viewCode) === "BATHROOM" ? "Bathroom" : "Room",
            display_label: `F.102 · ${String(areaLabel || "")}`,
            width: 800,
            height: 600,
            state: "READY",
            received_at: `2026-12-29T05:0${nextNum}:00Z`,
            url: `/photos/${nextNum}.jpg`,
            thumb_url: `/photos/${nextNum}_thumb.jpg`,
          };
          serverPhotos.push(photoObj);
          return makeJsonResponse({ version: draftVersion, photo: photoObj }, 201);
        }
        if (url === "/api/v1/inspections/draft-2bhk-1" && method === "GET") {
          return makeJsonResponse({
            inspection: {
              id: "draft-2bhk-1",
              reference: "DRAFT2B",
              parent_id: null,
              roster_id: "roster-2bhk",
              property_id: "prop-1",
              property_code: "H2A",
              property_name: "Home2 Apartments",
              room_number: "F.102",
              work_date: "2026-12-29",
              state: "DRAFT",
              outcome: null,
              remarks: null,
              supervisor_name: "Sam",
              started_at: "2026-12-29T05:00:00Z",
              submitted_at: null,
              version: draftVersion,
              room_snapshot: roomSnapshot,
              checklist_snapshot: { template_version: 1, photo_policy: photoPolicy, items: checklistItems },
              answers: checklistItems.map((it) => ({ item_key: it.item_key, result: "PASS", note: null })),
              photos: [...serverPhotos],
              annotations: [],
              previous_findings: [],
            },
          });
        }
        throw new Error(`Unexpected fetch: ${method} ${url}`);
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view1 = render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/app/properties/prop-1/inspect/roster-2bhk"]}>
          <Routes>
            <Route path="/app/properties/:propertyId/inspect/:rosterId" element={<InspectionVisitPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await screen.findByText("Room 103 clean");
    // Mark all 4 rooms/bathrooms PASS
    const passButtons = screen.getAllByRole("button", { name: /✓ Pass/i });
    passButtons.forEach((btn) => fireEvent.click(btn));

    const room103Item = document.getElementById("check-item-bed.1.condition")!;
    const room104Item = document.getElementById("check-item-bed.2.condition")!;
    const fileInput = document.querySelector('input[type="file"]') as HTMLInputElement;

    // 1st photo in Room 103
    fireEvent.click(within(room103Item).getByRole("button", { name: /Capture photo/i }));
    const f1 = new File(["img1"], "r103-1.jpg", { type: "image/jpeg" });
    fireEvent.change(fileInput, { target: { files: [f1] } });

    await waitFor(() => expect(within(room103Item).getByText("✓ 1 photo captured")).toBeInTheDocument());
    expect(draftCreated).toBe(true);
    expect(uploadedPayloads[0]).toEqual({ view_code: "BEDROOM", area_label: "Room 103" });
    // Room 104 must remain untouched (0 photos)
    expect(within(room104Item).getByText("Photo required for this area")).toBeInTheDocument();
    expect(within(room104Item).getByRole("button", { name: /Capture photo/i })).not.toBeDisabled();

    // 2nd photo in Room 103 — must stay in Room 103 and NOT spill into Room 104
    fireEvent.click(within(room103Item).getByRole("button", { name: /Add photo/i }));
    const f2 = new File(["img2"], "r103-2.jpg", { type: "image/jpeg" });
    fireEvent.change(fileInput, { target: { files: [f2] } });

    await waitFor(() => expect(within(room103Item).getByText("✓ 2/2 photos captured (max)")).toBeInTheDocument());
    expect(uploadedPayloads[1]).toEqual({ view_code: "BEDROOM", area_label: "Room 103" });
    expect(within(room103Item).getByRole("button", { name: /Max 2 reached/i })).toBeDisabled();
    expect(within(room104Item).getByText("Photo required for this area")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /✓ Room 103/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: /○ Room 104/i })).not.toBeDisabled();

    // Persistence check: itemPhotoMap was migrated to dri:item-photos:draft-2bhk-1 (not stuck in :new)
    expect(window.localStorage.getItem("dri:item-photos:draft-2bhk-1")).toContain("ph-2bhk-1");
    expect(window.localStorage.getItem("dri:item-photos:draft-2bhk-1")).toContain("ph-2bhk-2");
    view1.unmount();

    // Resume draft AFTER clearing localStorage completely (simulates switching device / browser reload)
    window.localStorage.clear();
    const qcResume = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qcResume}>
        <MemoryRouter initialEntries={["/app/inspections/draft-2bhk-1"]}>
          <Routes>
            <Route path="/app/inspections/:inspectionId" element={<InspectionVisitPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const resumed103 = await screen.findByText("Room 103 clean");
    expect(resumed103).toBeInTheDocument();
    const resumedRoom103Item = document.getElementById("check-item-bed.1.condition")!;
    const resumedRoom104Item = document.getElementById("check-item-bed.2.condition")!;

    // Both server photos belong strictly to Room 103 by area_label and show -a/-b in badge; Room 104 must STILL have 0 photos!
    expect(within(resumedRoom103Item).getByText("✓ 2/2 photos captured (max)")).toBeInTheDocument();
    expect(within(resumedRoom104Item).getByText("Photo required for this area")).toBeInTheDocument();
    expect(screen.getByText("F.102 · Room 103-a")).toBeInTheDocument();
    expect(screen.getByText("F.102 · Room 103-b")).toBeInTheDocument();
    expect(document.querySelector(".photo-card-title")).toBeNull();

    // Upload 1st photo to Room 104 — Room 103 remains untouched at 2/2, Room 104 shows 1 photo without suffix
    const resumedFileInput = document.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.click(within(resumedRoom104Item).getByRole("button", { name: /Capture photo/i }));
    const f3 = new File(["img3"], "r104-1.jpg", { type: "image/jpeg" });
    fireEvent.change(resumedFileInput, { target: { files: [f3] } });

    await waitFor(() => expect(within(resumedRoom104Item).getByText("✓ 1 photo captured")).toBeInTheDocument());
    expect(uploadedPayloads[2]).toEqual({ view_code: "BEDROOM", area_label: "Room 104" });
    expect(within(resumedRoom103Item).getByText("✓ 2/2 photos captured (max)")).toBeInTheDocument();
    expect(screen.getByText("F.102 · Room 103-a")).toBeInTheDocument();
    expect(screen.getByText("F.102 · Room 103-b")).toBeInTheDocument();
    expect(screen.getByText("F.102 · Room 104")).toBeInTheDocument();
    window.localStorage.clear();
  });
});
