import { test, expect } from "@playwright/test";

const contributors = Array.from({ length: 11 }, (_, i) => ({
  login: "user-" + String(i + 1).padStart(2, "0"),
  merged: 10 - i,
  avatar_url: `https://avatars.githubusercontent.com/u/${i + 1}`,
}));
const updated_at = "2026-01-01T00:00:00Z";

test("mobile refresh, medals, paging and search retain global ranks", async ({
  page,
}) => {
  await page.route("https://avatars.githubusercontent.com/**", (route) =>
    route.request().url().endsWith("/1")
      ? route.fulfill({
          contentType: "image/svg+xml",
          body: '<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"><circle cx="16" cy="16" r="16"/></svg>',
        })
      : route.abort(),
  );
  await page.setViewportSize({ width: 320, height: 700 });
  await page.route("**/api/contributors", (route) =>
    route.fulfill({
      json: { contributors, updated_at, stale: true },
    }),
  );
  await page.goto("/contributors");
  await expect(page.getByText("user-01")).toBeVisible();
  await page.reload();
  await expect(
    page.getByText("Showing the last available rankings."),
  ).toBeVisible();
  const avatar = page.getByRole("link", { name: "user-01" }).locator("img");
  await expect(avatar).toBeVisible();
  await expect
    .poll(() => avatar.evaluate((img: HTMLImageElement) => img.naturalWidth))
    .toBeGreaterThan(0);
  await expect(
    page.getByRole("link", { name: "user-02" }).getByText("U", { exact: true }),
  ).toBeVisible();
  await expect(page.getByText("Last updated")).toBeVisible();
  for (const medal of ["Gold", "Silver", "Bronze"]) {
    await expect(page.getByText(medal, { exact: true })).toBeAttached();
  }
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(320);
  await page.getByRole("button", { name: "Next", exact: true }).click();
  await expect(page.getByText("user-11")).toBeVisible();
  await page.getByRole("searchbox").fill("@USER-04");
  await expect(
    page.getByRole("row", { name: /user-04/ }).getByText("4", { exact: true }),
  ).toBeVisible();
  await page.getByRole("searchbox").fill("missing");
  await expect(page.getByText("No matching contributors")).toBeVisible();
});

test("loading, error and retry with empty results", async ({ page }) => {
  let release: () => void;
  const wait = new Promise<void>((resolve) => {
    release = resolve;
  });
  let requests = 0;
  await page.route("**/api/contributors", async (route) => {
    await wait;
    if (++requests === 1) return route.fulfill({ status: 503, json: {} });
    return route.fulfill({
      json: { contributors: [], updated_at, stale: false },
    });
  });
  await page.goto("/contributors");
  await expect(page.getByText("Loading contributors…")).toBeVisible();
  release!();
  await expect(page.getByText("Could not load contributors.")).toBeVisible();
  await page.getByRole("button", { name: "Retry" }).click();
  await expect(page.getByText("No WOCS contributors yet.")).toBeVisible();
});
