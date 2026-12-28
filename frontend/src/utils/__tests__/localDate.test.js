import { afterEach, describe, expect, it, vi } from "vitest";
import { toLocalDate } from "../localDate";

describe("toLocalDate", () => {
  afterEach(() => vi.unstubAllEnvs());

  // 20:00 UTC on 4 January is already 01:30 on 5 January in India
  const instant = new Date("2026-01-04T20:00:00Z");

  it("uses the day on the device, not the UTC day", () => {
    vi.stubEnv("TZ", "Asia/Kolkata");
    expect(toLocalDate(instant)).toBe("2026-01-05");
    vi.stubEnv("TZ", "UTC");
    expect(toLocalDate(instant)).toBe("2026-01-04");
  });
});
