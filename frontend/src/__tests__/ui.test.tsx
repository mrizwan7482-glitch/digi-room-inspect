import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { StatusBadge, fmtPct, readSessionPref, resolvePropertyId, todayIsoDate, writeSessionPref } from "../components/Ui";

describe("UI primitives", () => {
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

  it("returns today's ISO calendar date in YYYY-MM-DD format", () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date("2026-12-27T20:00:00.000Z"));
      expect(todayIsoDate("UTC")).toBe("2026-12-27");
      expect(todayIsoDate("Asia/Kolkata")).toBe("2026-12-28");
      expect(todayIsoDate("Invalid/Zone")).toMatch(/^\d{4}-\d{2}-\d{2}$/);
    } finally {
      vi.useRealTimers();
    }
  });

  it("persists and resolves selected property filters cleanly", () => {
    const props = [{ id: "prop-1" }, { id: "prop-2" }];
    writeSessionPref("roster_property_id", "prop-2");
    expect(readSessionPref("roster_property_id")).toBe("prop-2");
    expect(resolvePropertyId(props, readSessionPref("roster_property_id"), props[0].id)).toBe("prop-2");
    expect(resolvePropertyId(props, "missing-id", props[0].id)).toBe("prop-1");

    writeSessionPref("roster_property_id", "");
    expect(readSessionPref("roster_property_id")).toBe("");
    expect(resolvePropertyId(props, readSessionPref("roster_property_id"), props[0].id)).toBe("prop-1");
  });
});
