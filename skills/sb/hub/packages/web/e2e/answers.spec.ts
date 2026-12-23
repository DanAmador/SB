import { readFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test } from "@playwright/test";

/** Every question has a box for the owner's answer, and one button takes all the defaults (ticket 106), at phone width.
 * The talk ticket is the hub's own answer, recorded by tests/test_contract_fixtures.py from a ticket sbmap wrote.
 * SB_SHOTS=<folder> saves a picture of each. */
const SHOTS = process.env.SB_SHOTS;
const asked = (JSON.parse(readFileSync(join(import.meta.dirname, "../../contract/fixtures/ticket-asks.json"), "utf8")) as { body: object }).body;

test.use({ viewport: { width: 375, height: 812 } });

test("a question card has a box for your own answer under its options", async ({ page }) => {
  await page.goto("/next/?view=waits");
  const card = page.getByRole("article", { name: /Question from Charting the board/ });
  await expect(card).toBeVisible();
  const box = card.getByRole("textbox", { name: "Your own answer" });
  await expect(box).toBeVisible();
  await expect(card.getByRole("button", { name: "Send" })).toBeDisabled();
  await box.fill("Yes, but after the Unity pass");
  await expect(card.getByRole("button", { name: "Send" })).toBeEnabled();
  await expect(page.getByRole("button", { name: "Take all the defaults" })).toBeVisible();
  if (SHOTS) await page.getByRole("region", { name: "Questions" }).screenshot({ path: join(SHOTS, "card-box-375.png") });
});

test.describe("answered on Home", () => {
  // the fixture hub is shared with the specs after this one: leave the question open again
  test.beforeEach(async ({ request }) => { await request.post("/api/__restore"); });
  test.afterAll(async ({ request }) => { await request.post("/api/__restore"); });

  test("a question and a decision are answered on Home's list", async ({ page }) => {
    await page.goto("/next/?view=waits");
    const card = page.getByRole("article", { name: /Question from Charting the board/ });
    const sent = page.waitForRequest((r) => r.url().endsWith("/api/answer"));
    await card.getByRole("button", { name: "Yes" }).click();
    expect((await sent).postDataJSON()).toEqual({ qid: "q1", answer: "Yes" });
    await expect(card.getByRole("textbox")).toHaveCount(0);

    // the decisions start folded with their count; opened, a ticket is answered in place and leaves the list
    const decide = page.getByRole("region", { name: "Tickets that need a decision" });
    await expect(decide.getByText("Decide the colour scheme")).toBeHidden();
    await decide.getByRole("heading", { name: "Tickets that need a decision" }).click();
    await decide.getByText("demo", { exact: true }).click();
    await expect(decide.getByText("Which colours does the board open in?")).toBeVisible();
    const ruled = page.waitForRequest("**/api/ticket/rule");
    await decide.getByRole("button", { name: /Follow the system/ }).click();
    expect((await ruled).postDataJSON()).toEqual({ key: "demo/board#4", text: "Follow the system" });
    await expect(decide.getByText("Decide the colour scheme")).toHaveCount(0);
  });
});

test("a talk ticket lists its questions: the answered one shows its ruling, the open one has a box", async ({ page }) => {
  const posts: unknown[] = [];
  await page.route(/\/api\/ticket\?/, (route) => route.fulfill({ json: asked }));
  await page.route("**/api/ticket/answer", async (route) => {
    posts.push(route.request().postDataJSON());
    await route.fulfill({ json: { ok: true, answered: [] } });
  });
  await page.goto("/next/?t=demo%2Fboard%235");
  const block = page.getByRole("dialog").locator("section").filter({ has: page.getByRole("heading", { name: "Questions on this ticket" }) });
  await expect(block).toBeVisible();
  await expect(block.getByText("yes, until the phone page moves")).toBeVisible();
  await expect(block.getByRole("textbox")).toHaveCount(1);
  await expect(block.getByRole("button", { name: "Take all the defaults" })).toBeVisible();
  await block.scrollIntoViewIfNeeded();
  if (SHOTS) await page.screenshot({ path: join(SHOTS, "talk-ticket-375.png") });
  await block.getByRole("textbox", { name: "Your answer to: Which port?" }).fill("9100");
  await block.getByRole("button", { name: "Send" }).click();
  await expect.poll(() => posts).toEqual([{ key: "demo/board#5", question: "Which port?", text: "9100" }]);
});
