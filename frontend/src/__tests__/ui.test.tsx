import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { StatusBadge, fmtPct } from "../components/Ui";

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
});
