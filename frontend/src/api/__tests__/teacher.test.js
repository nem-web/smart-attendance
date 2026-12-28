import { beforeEach, describe, expect, it, vi } from "vitest";
import api from "../axiosClient";
import { exportAttendanceCSV, exportCombinedReport } from "../teacher";

describe("report exports", () => {
  let config;

  beforeEach(() => {
    vi.spyOn(api, "get").mockImplementation(async (url) => {
      config = { url };
      return { data: "file" };
    });
  });

  it.each([
    ["CSV", () => exportAttendanceCSV("subject"), "/api/reports/export/csv"],
    ["PDF", () => exportCombinedReport(), "/api/reports/export/combined-pdf"],
  ])("requests the %s with a single /api", async (_name, run, path) => {
    expect(await run()).toBe("file");
    expect(new URL(api.getUri(config), "http://localhost").pathname).toBe(path);
  });
});
