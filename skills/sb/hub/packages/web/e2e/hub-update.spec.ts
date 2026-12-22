import { expect, test } from "@playwright/test";

// Ticket 135: the Run tab names a hub update that waits to switch on, and a switch that went back to the previous build.
test.afterEach(async ({ request }) => {
  await request.post("/api/__hub", { data: {} });
});

test("the Run tab says how many hub changes wait and what for, and names a switch that went back; screenshots", async ({ page, request }) => {
  await request.post("/api/__hub", { data: { hub_update: { changes: 2, waits: "the worker on demo/board#5", since: 1 } } });
  await page.goto("/next/?view=run");
  const line = page.getByTestId("hub-update");
  await expect(line).toHaveText("hub update waiting: 2 changes, switches on when the worker on demo/board#5 ends");
  await page.screenshot({ path: test.info().outputPath("hub-update-waiting.png") });
  await request.post("/api/__hub", { data: { hub_pinned: { sha: "1aaa9fb12", to: "a62fb2203", why: "its page did not answer (HTTP 502)", at: 1 } } });
  await expect(line).toHaveText("hub update did not switch on (a62fb2203): its page did not answer (HTTP 502). The hub runs the previous build 1aaa9fb12; the next hub change tries again");
  await page.screenshot({ path: test.info().outputPath("hub-update-went-back.png") });
  await page.setViewportSize({ width: 375, height: 800 });
  await line.scrollIntoViewIfNeeded();
  await expect(line).toBeInViewport();
  await page.screenshot({ path: test.info().outputPath("hub-update-went-back-375.png") });
  await request.post("/api/__hub", { data: {} });
  await expect(line).toHaveCount(0);
});
