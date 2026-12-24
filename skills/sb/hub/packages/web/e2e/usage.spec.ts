import { expect, test } from "@playwright/test";

/** The Models tab shows an Antigravity agent's tokens: agy prints no quota share, so it is shown, never paced. */
test("an account that shows no quota has its tokens of today in place of the bars", async ({ page }) => {
  await page.goto("/next/?view=run");
  await page.getByTestId("status-button").click();
  await expect(page.getByTestId("status")).toBeVisible();
  await page.getByRole("tab", { name: "Models" }).click();
  // the account list shows agy's tokens in place of the 5-hour and week bars it has no reading for
  const row = page.getByTestId("status").locator('[data-account="agy"]');
  await expect(row.getByTestId("agy-tokens")).toBeVisible();
  await expect(row.getByTestId("agy-tokens")).toHaveText(/^Today 1\.3M tokens over 3 runs · no quota share, not paced$/);
  if (process.env.SB_E2E_SHOTS) await page.screenshot({ path: `${process.env.SB_E2E_SHOTS}/accounts-agy.png` });
});

test("shows the agy quota limit and reset time on the account when limited_until is active", async ({ page }) => {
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
  await expect(row.getByTestId("account-now")).toHaveText(/^At its limit until \S+ .+$/);
  await expect(row.getByTestId("agy-tokens")).toHaveText(/^Today 1\.3M tokens over 3 runs/);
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
  await expect(row.getByTestId("agy-tokens")).toHaveText("Today 1.3M tokens over 3 runs");
});

test("a signed-out account says since when and how to sign in, in place of its old usage", async ({ page }) => {
  await page.route("**/api/state", async (route) => {
    const res = await route.fetch();
    const body = (await res.json()) as { now: number; installed: Record<string, Record<string, unknown>> };
    Object.assign(body.installed.main ?? {}, { login: "expired", login_at: body.now - 600, dir: "/home/me/.claude" });
    await route.fulfill({ response: res, json: body });
  });
  await page.goto("/next/?view=run");
  await expect(page.getByTestId("status-button")).toHaveAccessibleName(/main signed out$/);
  await page.getByTestId("status-button").click();
  await page.getByRole("tab", { name: "Models" }).click();
  const row = page.getByTestId("status").locator('[data-account="main"]');
  await expect(row.getByTestId("account-now")).toHaveText(/^Signed out since /);
  await expect(row.getByTestId("sign-in")).toContainText("CLAUDE_CONFIG_DIR=/home/me/.claude claude");
  await expect(row.getByTestId("sign-in")).toContainText("then type /login");
  await expect(row.getByTestId("bar-5 hours")).toHaveCount(0);
  if (process.env.SB_E2E_SHOTS) await page.screenshot({ path: `${process.env.SB_E2E_SHOTS}/models.png` });
  await page.setViewportSize({ width: 375, height: 800 });
  // polled: the graph behind the dialog re-fits a moment after the resize
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  if (process.env.SB_E2E_SHOTS) await page.screenshot({ path: `${process.env.SB_E2E_SHOTS}/models-phone.png` });
});
