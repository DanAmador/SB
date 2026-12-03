import { expect, test } from "@playwright/test";

/** The Usage panel shows an Antigravity agent's tokens: agy prints no quota share, so it is shown, never paced. */
test("the Usage panel shows the agy agent's tokens of today and per ticket", async ({ page }) => {
  await page.goto("/next/");
  await page.getByTestId("status-button").click();
  await expect(page.getByTestId("status")).toBeVisible();
  // the account list shows agy's tokens in place of the 5-hour and week bars it has no reading for
  const row = page.getByTestId("status").locator('[data-account="agy"]');
  await expect(row.getByTestId("agy-tokens")).toBeVisible();
  await expect(row.getByTestId("agy-tokens")).toHaveText(/^Today 1\.3M tokens over 3 runs · no quota share, not paced$/);
  if (process.env.SB_E2E_SHOTS) await page.screenshot({ path: `${process.env.SB_E2E_SHOTS}/accounts-agy.png` });
  const panel = page.getByTestId("usage-fold");
  await panel.locator("summary").click();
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
