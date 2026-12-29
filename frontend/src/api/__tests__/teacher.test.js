import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import api from "../axiosClient";
import {
  exportAttendanceCSV,
  exportCombinedReport,
  fetchSubjectStudents,
} from "../teacher";

describe("report exports", () => {
  let config;

  beforeEach(() => {
    vi.spyOn(api, "get").mockImplementation(async (url, reqConfig) => {
      config = { url, params: reqConfig?.params };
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

describe("fetchSubjectStudents", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("requests scoped subject students without query params by default", async () => {
    const getSpy = vi.spyOn(api, "get").mockResolvedValue({ data: [{ student_id: "s1" }] });

    const data = await fetchSubjectStudents("maths");

    expect(data).toEqual([{ student_id: "s1" }]);
    expect(getSpy).toHaveBeenCalledWith(
      "/settings/teachers/subjects/maths/students",
      undefined
    );
  });

  it("omits config when given an empty pagination object", async () => {
    const getSpy = vi.spyOn(api, "get").mockResolvedValue({ data: [] });

    await fetchSubjectStudents("maths", {});

    expect(getSpy).toHaveBeenCalledWith(
      "/settings/teachers/subjects/maths/students",
      undefined
    );
  });

  it("forwards pagination query params when provided", async () => {
    const getSpy = vi.spyOn(api, "get").mockResolvedValue({
      data: { items: [], total: 0, page: 2, page_size: 25 },
    });

    const data = await fetchSubjectStudents("maths", { page: 2, page_size: 25 });

    expect(data).toEqual({ items: [], total: 0, page: 2, page_size: 25 });
    expect(getSpy).toHaveBeenCalledWith(
      "/settings/teachers/subjects/maths/students",
      { params: { page: 2, page_size: 25 } }
    );
  });
});
