import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { expect, test } from "@playwright/test";

/** A bundle is one row with its tickets inside (ticket 118), on a phone. SB_SHOTS=<folder> saves a picture of it. */
const SHOTS = process.env.SB_SHOTS;

test.use({ viewport: { width: 390, height: 844 } });
test.beforeEach(async ({ request }) => {
  await request.post("/api/__restore");
  await request.post("/api/__bundle");
});
test.afterEach(async ({ request }) => {
  await request.post("/api/__restore");
});

test("a running bundle is one row; opened, it lists each ticket with its state", async ({ page }) => {
  await page.goto("/next/?rt=running");
  const running = page.getByTestId("run-running");
  const row = running.getByTestId("bundle");
  await expect(row).toHaveCount(1);
  await expect(row.locator("summary")).toHaveText("batch trio · 3 tickets");
  const lines = row.getByTestId("bundle-ticket");
  await expect(lines.first()).toBeHidden(); // folded until opened
  await row.locator("summary").click();
  await expect(lines).toHaveCount(3);
  for (const [n, title, state] of [[0, "Batch A", "landed"], [1, "Batch B", "back in queue"], [2, "Batch C", "working"]] as const) {
    await expect(lines.nth(n)).toContainText(title);
    await expect(lines.nth(n)).toContainText(state);
    await expect(lines.nth(n)).toHaveAttribute("data-state", state);
  }
  // none of the bundle's other tickets is a row of its own
  await expect(running.locator("ul[aria-label='Running now'] > li[data-key^='demo/batch']")).toHaveCount(1);

  // a ticket's title opens its sheet, as any ticket's does
  if (SHOTS) {
    mkdirSync(SHOTS, { recursive: true });
    await row.scrollIntoViewIfNeeded();
    await page.screenshot({ path: join(SHOTS, "bundle-row-390.png") });
  }
  await lines.nth(1).getByRole("button", { name: "Show details" }).click();
  await expect(page).toHaveURL(/t=demo%2Fbatch%232/);

  // the queued one, on the Queue tab
  await page.goto("/next/?rt=queue");
  const queued = page.getByTestId("queue-line");
  const pair = queued.getByTestId("bundle");
  await expect(pair.locator("summary")).toHaveText("batch pair · 2 tickets");
  await pair.locator("summary").click();
  await expect(pair.getByTestId("bundle-ticket")).toHaveText([/Batch D\s*waiting/, /Batch E\s*waiting/]);

  // the Run view's Maps tab draws the same one row
  await page.goto("/next/?rt=maps");
  const block = page.locator("li[data-key='demo/batch#1'][data-mark]");
  await expect(block).toHaveCount(1);
  await expect(page.locator("li[data-mark][data-key^='demo/batch#2'], li[data-mark][data-key^='demo/batch#3']")).toHaveCount(0);
  await block.getByTestId("bundle").locator("summary").click();
  await expect(block.getByTestId("bundle-ticket")).toHaveText([/Batch A\s*landed/, /Batch B\s*back in queue/, /Batch C\s*working/]);
  if (SHOTS) await block.screenshot({ path: join(SHOTS, "bundle-run-view-390.png") });
});
