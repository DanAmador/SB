import { join } from "node:path";
import { expect, test } from "@playwright/test";

/** A hub answer with the server's problem header: the board still draws, and a quiet line names the field (ticket 152).
 * SB_SHOTS=<folder> saves a picture at phone and desktop width. */
const SHOTS = process.env.SB_SHOTS;

for (const [name, width, height] of [["375", 375, 812], ["1440", 1440, 900]] as const) {
  test(`the board draws and the banner names the field, at ${name} px`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await page.route(/\/api\/state/, async (route) => {
      const real = await route.fetch();
      await route.fulfill({ response: real, headers: { ...real.headers(), "x-hub-problem": "locks.unity.tree" } });
    });
    await page.goto("/next/?view=run");
    await expect(page.getByText("the hub sent something this page does not know: locks.unity.tree")).toBeVisible();
    await expect(page.getByText(/The hub is not answering/)).toHaveCount(0);
    if (SHOTS) await page.screenshot({ path: join(SHOTS, `banner-${name}.png`) });
  });
}
