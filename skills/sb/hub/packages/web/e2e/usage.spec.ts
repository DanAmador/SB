import { expect, test } from "@playwright/test";

/** The Usage panel shows an Antigravity agent's tokens: agy prints no quota share, so it is shown, never paced. */
test("the Usage panel shows the agy agent's tokens of today and per ticket", async ({ page }) => {
  await page.goto("/next/?view=run");
  await page.getByTestId("status-button").click();
  await expect(page.getByTestId("status")).toBeVisible();
  await page.getByRole("tab", { name: "Models" }).click();
  // the account list shows agy's tokens in place of the 5-hour and week bars it has no reading for
  const row = page.getByTestId("status").locator('[data-account="agy"]');
  await expect(row.getByTestId("agy-tokens")).toBeVisible();
  await expect(row.getByTestId("agy-tokens")).toHaveText(/^Today 1\.3M tokens over 3 runs · no quota share, not paced$/);
  if (process.env.SB_E2E_SHOTS) await page.screenshot({ path: `${process.env.SB_E2E_SHOTS}/accounts-agy.png` });
  const panel = page.getByTestId("usage");
  await expect(panel.getByText("Today: 1.3M tokens")).toBeVisible();
  await expect(panel.getByText(/over 3 runs \(1\.3M in, 41k out\)/)).toBeVisible();
  await expect(panel.getByText(/About 442k tokens a ticket\./)).toBeVisible();
  await expect(panel.getByText(/Antigravity shows no quota share, so it is not paced/)).toBeVisible();
  const shots = process.env.SB_E2E_SHOTS;
  if (shots) {
    await panel.getByText("Today: 1.3M tokens").scrollIntoViewIfNeeded();
    await page.screenshot({ path: `${shots}/usage-panel-agy.png` });
  }
});

test("shows the agy quota limit and reset time in the account row and Usage panel when limited_until is active", async ({ page }) => {
  await page.route("**/api/state", async (route) => {
    const res = await route.fetch();
    const body = (await res.json()) as { now: number; installed: Record<string, Record<string, unknown>> };
    if (body.installed.agy) {
      body.installed.agy.limited_until = body.now + 2 * 86400;
    }
    await route.fulfill({ response: res, json: body });
  });
  await page.goto("/next/?view=run");
  await page.getByTestId("status-button").click();
  await expect(page.getByTestId("status")).toBeVisible();
  await page.getByRole("tab", { name: "Models" }).click();
  const row = page.getByTestId("status").locator('[data-account="agy"]');
  await expect(row.getByTestId("agy-limit")).toBeVisible();
  await expect(row.getByText("Quota limit")).toBeVisible();
  await expect(row.getByTestId("agy-tokens")).toHaveText(/^resets .+ · Today 1\.3M tokens$/);
  await expect(row.getByRole("progressbar", { name: "Antigravity quota limit" })).toHaveAttribute("aria-valuenow", "100");
  const panel = page.getByTestId("usage");
  await expect(panel.getByTestId("agy-usage-limit")).toHaveText(/^At its quota limit: nothing starts here until .+\.$/);
});

test("shows agy's 5-hour and weekly quota bars when agy usage readings are present", async ({ page }) => {
  await page.route("**/api/state", async (route) => {
    const res = await route.fetch();
    const body = (await res.json()) as { now: number; installed: Record<string, Record<string, unknown>> };
    if (body.installed.agy) {
      body.installed.agy.limited_until = null;
      body.installed.agy.usage = {
        five_hour: 0.08,
        five_hour_resets: body.now + 5400,
        seven_day: 0.03,
        seven_day_resets: body.now + 6 * 86400,
        at: body.now - 10,
      };
    }
    await route.fulfill({ response: res, json: body });
  });
  await page.goto("/next/?view=run");
  await page.getByTestId("status-button").click();
  await expect(page.getByTestId("status")).toBeVisible();
  await page.getByRole("tab", { name: "Models" }).click();
  const row = page.getByTestId("status").locator('[data-account="agy"]');
  await expect(row.getByTestId("bar-5 hours")).toContainText("8%");
  await expect(row.getByTestId("bar-week")).toContainText("3%");
  const panel = page.getByTestId("usage");
  await expect(panel.getByText("8% used")).toBeVisible();
  await expect(panel.getByText("Today: 1.3M tokens")).toBeVisible();
});
