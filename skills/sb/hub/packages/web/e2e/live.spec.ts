import { expect, test } from "@playwright/test";

test("a running ticket's panel shows its worker live, and a steer is sent and shown as read", async ({ page }) => {
  await page.request.post("/api/__restore");
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  await page.goto("/next/?t=demo%2Fboard%235");
  const sheet = page.getByRole("dialog");
  const live = sheet.getByRole("region", { name: "Live" });
  // the worker's last sentence heads it; its sentences, calls and a failed result are in the feed
  await expect(live).toContainText("Now: Fixing the cleared-job row, then running the tests again.");
  const feed = live.getByRole("log", { name: "Live feed" });
  await expect(feed).toContainText("Reading the ticket and the board's tests first.");
  await expect(feed.getByRole("img", { name: "failed" })).toHaveCount(1);
  // a call opens on its result
  await feed.getByText("pnpm vitest run src/board.test.ts").click();
  await expect(feed).toContainText("1 failed: the board draws no row for a cleared job");
  // the log grows: the next read adds the next call, still running
  await expect(feed.getByRole("img", { name: "running" })).toHaveCount(1);
  // one tap sends a steer; the worker reads it at its next step and answers in the feed
  await live.getByRole("button", { name: "Wrap up now" }).click();
  await expect(live.getByRole("list", { name: "Your messages to it" })).toContainText(/read at \d\d:\d\d/);
  await expect(feed).toContainText("Got it: wrapping up after this test run.");
  // a typed message goes too
  await live.getByLabel("Message to the worker").fill("Leave the CSS alone.");
  await live.getByRole("button", { name: "Send" }).click();
  await expect(live.getByLabel("Message to the worker")).toHaveValue("");
  await expect(feed).toContainText("Leave the CSS alone.");
  expect(errors).toEqual([]);
});

test("the Live block shows the worker's session map: open on a wide screen, folded on a phone until tapped", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  await page.goto("/next/?t=demo%2Fboard%235");
  const live = page.getByRole("dialog").getByRole("region", { name: "Live" });
  const map = live.getByTestId("live-map");
  await expect(map).toHaveAttribute("open", "");
  await expect(map.getByRole("img", { name: "What the session is doing, as a map" }).locator("svg")).toBeVisible();
  // the map sits between the Now line and the feed
  const [now, drawn, feed] = await Promise.all([live.getByText("Now:", { exact: true }).boundingBox(), map.boundingBox(), live.getByRole("log", { name: "Live feed" }).boundingBox()]);
  expect(now && drawn && feed && now.y < drawn.y && drawn.y < feed.y).toBe(true);
  await page.setViewportSize({ width: 375, height: 800 });
  await page.reload();
  const folded = page.getByRole("dialog").getByRole("region", { name: "Live" }).getByTestId("live-map");
  await expect(folded).not.toHaveAttribute("open");
  await folded.locator("summary").click();
  await expect(folded.getByRole("img", { name: "What the session is doing, as a map" }).locator("svg")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  expect(await page.getByRole("dialog").evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
  await page.screenshot({ path: test.info().outputPath("live-map-375.png") });
  expect(errors).toEqual([]);
});
