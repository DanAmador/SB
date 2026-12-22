import { expect, test } from "@playwright/test";

// Ticket 239: a step of the queue loop that keeps failing shows on the Run tab as one line naming it and its error.
test.afterEach(async ({ request }) => {
  await request.post("/api/__hub", { data: {} });
});

test("the Run tab names a queue step that keeps failing, and the line goes once it runs clean; screenshots", async ({ page, request }) => {
  await request.post("/api/__hub", { data: { failing_steps: { start: { error: "KeyError: 'repo'", since: 1, asked: "q1" } } } });
  await page.goto("/next/?view=run");
  const line = page.getByTestId("hub-update");
  await expect(line).toHaveText("queue step start keeps failing: KeyError: 'repo'. The other steps go on");
  await page.screenshot({ path: test.info().outputPath("failing-step.png") });
  await page.setViewportSize({ width: 375, height: 800 });
  await line.scrollIntoViewIfNeeded();
  await expect(line).toBeInViewport();
  await page.screenshot({ path: test.info().outputPath("failing-step-375.png") });
  await request.post("/api/__hub", { data: {} });
  await expect(line).toHaveCount(0);
});
