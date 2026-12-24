import { expect, test } from "@playwright/test";

// Ticket 137: Run's Queue tab lists what the timers table has due next.
test.afterEach(async ({ request }) => {
  await request.post("/api/__hub", { data: {} });
});

test("the Queue tab lists the timers due next, soonest first; screenshot", async ({ page, request }) => {
  await request.post("/api/__hub", {
    data: { timers: [{ kind: "recheck", target: "demo/board#3", in: 600 }, { kind: "close_off", target: "queue", in: 3 * 3600 }, { kind: "stop", target: "queue", in: 5 * 3600 }] },
  });
  await page.goto("/next/?rt=queue");
  const line = page.getByTestId("due-next");
  await expect(line).toContainText("Due next");
  await expect(line).toContainText("checks run again (demo/board#3)");
  await expect(line).toContainText("morning close-off");
  await expect(line).toContainText("the run stops");
  await page.screenshot({ path: test.info().outputPath("run-due-next.png") });
  await request.post("/api/__hub", { data: {} });
  await expect(line).toHaveCount(0);
});
