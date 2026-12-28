import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { StatusBadge, fmtPct, readSessionPref, resolvePropertyId, todayIsoDate, writeSessionPref } from "../components/Ui";
import { InspectionVisitPage } from "../features/inspections/InspectionVisitPage";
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
    fireEvent.click(submitBtn2);
    expect(screen.queryByText("Submit inspection?")).not.toBeInTheDocument();
    expect(screen.getByText(/Please upload the required area photo\(s\) \(1 remaining\) before submitting\./i)).toBeInTheDocument();
    view2.unmount();

    // Once both BEDROOM and BATHROOM photos are uploaded (even unmapped from bottom chips), photo card shows failure note and popup opens
    currentPhotos = [
      ...currentPhotos,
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
    expect(screen.getByRole("button", { name: /Max 1 reached/i })).toBeDisabled();
    expect(screen.getByText("✓ 1/1 photo captured (max)")).toBeInTheDocument();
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
                    { slot: "BATHROOM", label: "Washroom", accepted_views: ["BATHROOM"] },
                  ],
                },
                items: [
                  { item_key: "bed.1.condition", group: "Room", area_index: 1, label: "Bed & furniture clean", optional: false, order: 1 },
                ],
              },
              answers: [{ item_key: "bed.1.condition", result: "PASS", note: null }],
              photos: [
                {
                  id: "photo-bed-1",
                  capture_id: "cap-1",
                  view_code: "BEDROOM",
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
                { item_key: "bed.1.condition", group: "Room", label: "Bed & furniture clean", note: "Stained pillow" },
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
    expect(screen.getByRole("button", { name: /✓ Room/i })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Bathroom/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Washroom/i })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Submit \(Check-in ready\)/i }));
    expect(screen.getByText("Submit inspection?")).toBeInTheDocument();
  });
});
