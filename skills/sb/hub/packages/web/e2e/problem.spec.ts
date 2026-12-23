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

// Finish it (ticket 352): the review found the landed work short, and one press sends the ticket on
for (const [name, width, height] of [["375", 375, 812], ["1440", 1440, 900]] as const) {
  test(`Finish it queues a ticket the review found short, at ${name} px`, async ({ page }) => {
    await page.request.post("/api/__short");
    try {
      await page.setViewportSize({ width, height });
      await page.goto("/next/");
      await page.getByTestId("home-landed").locator("summary").first().click();
      const row = page.getByTestId("home-list").locator("li[data-key='other/site#1']");
      const finish = row.getByRole("button", { name: "Finish it" });
      await expect(finish).toBeVisible();
      await expect(row.getByRole("button", { name: /Good enough|Run again/ })).toHaveCount(0);
      await row.getByRole("button", { name: /^More for/ }).click();
      const menu = page.getByRole("menu");
      await expect(menu.getByRole("menuitem", { name: "Good enough, close it" })).toBeVisible();
      await expect(menu.getByRole("menuitem", { name: "Run again" })).toBeVisible();
      if (SHOTS) await page.screenshot({ path: join(SHOTS, `finish-home-${name}.png`), animations: "disabled" });
      // the ticket panel leads with it too
      await menu.getByRole("menuitem", { name: "Show details" }).click();
      const panel = page.getByRole("dialog");
      await expect(panel.getByRole("button", { name: "Finish it" })).toBeVisible();
      await panel.getByRole("button", { name: /^More for/ }).click();
      await expect(page.getByRole("menuitem", { name: "Run again" })).toBeVisible();
      if (SHOTS) await page.screenshot({ path: join(SHOTS, `finish-panel-${name}.png`), animations: "disabled" });
      await page.keyboard.press("Escape");
      await panel.getByRole("button", { name: "Finish it" }).click();
      await expect(page.getByText(/^Sent on: one more try, told only what the review found missing/)).toBeVisible();
      const items = ((await (await page.request.get("/api/state")).json()) as { queue: { items: { key: string; state: string; finish?: boolean }[] } }).queue.items;
      expect(items.filter((i) => i.key === "other/site#1")).toMatchObject([{ state: "queued", finish: true }]);
      expect(items.find((i) => i.state === "queued")?.key).toBe("other/site#1"); // first in line
    } finally {
      await page.request.post("/api/__restore");
    }
  });
}
