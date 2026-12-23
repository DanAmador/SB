/**
 * Home (tickets 334, 347): the bare link opens it, it is the one list of what waits for you, old links still open Run,
 * the list and History, and on a phone the sentence and what needs you sit on the first screen. HOME_SHOTS=<folder> saves a picture at 375 and 1440 px.
 */
import { join } from "node:path";
import { expect, test, type Page } from "@playwright/test";

test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  await request.post("/api/__reset-seen");
  await request.post("/api/__restore");
});

const views = (page: Page) => page.getByRole("tablist", { name: "Views" });
const shots = process.env.HOME_SHOTS ?? "";

test("the bare link opens Home: the run's sentence, what needs you, what landed with its pictures, the stuck count", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  await page.goto("/next/");
  await expect(views(page).getByRole("tab", { name: /^Home/ })).toHaveAttribute("aria-selected", "true");
  await expect(views(page).getByRole("tab").first()).toHaveText(/^Home/);
  const home = page.getByTestId("home");
  await expect(home.getByTestId("home-sentence")).toHaveText(/ is going: .*\d+ running/);
  // what needs you: the open question with its answers, the failed runs
  const needs = home.getByTestId("home-list");
  await expect(needs.getByText("Ship the new board tonight?")).toBeVisible();
  await expect(needs.getByRole("button", { name: "Yes" })).toBeVisible();
  await expect(needs.getByRole("button", { name: "Not yet" })).toBeVisible();
  await expect(needs.getByText("Check the shop's checkout")).toBeVisible();
  // what landed: folded with its count; opened, the done run with its pictures
  const landed = home.getByTestId("home-landed");
  await expect(landed.getByText("Show who runs what")).toBeHidden();
  await landed.getByRole("heading", { name: "Landed", exact: true }).click();
  await expect(landed.getByText("Show who runs what")).toBeVisible();
  await expect(landed.getByRole("link", { name: "Open board-before.png and 1 more" })).toBeVisible();
  // finished work stuck on a branch: the failed one counts, the running one does not; the count opens the list
  const stuck = home.getByTestId("home-stuck");
  await expect(stuck).toContainText("1 finished branch not on the session branch");
  await expect(stuck.getByText("sb/demo-board-006")).toBeHidden();
  await stuck.getByText("1 finished branch").click();
  await expect(stuck.getByText("sb/demo-board-006")).toBeVisible();
  // Looks good moves a landed run off Home
  await landed.getByRole("button", { name: "Looks good" }).click();
  await expect(landed).toHaveCount(0);
  expect(errors).toEqual([]);
});

const pictureSizes = [["home-1440.png", 1440, 900], ["home-375.png", 375, 812]] as const;

test("three tabs; each waiting ticket once; tickets behind a failed one fold under it; one button a row, the rest in its menu", async ({ page, request }) => {
  await request.post("/api/__behind");
  await page.goto("/next/");
  await expect(views(page).getByRole("tab")).toHaveText([/^Home/, /^Run/, /^History/]);
  const home = page.getByTestId("home");
  const list = home.getByTestId("home-list");
  await expect(list.locator("section h2")).toHaveText(["Finished but not landed", "Fell short", "Questions", "Tickets that need a decision", "Landed"]);
  // the count is on Home's tab: four rows and a question, not the two tickets that only wait
  await expect(views(page).getByRole("tab", { name: /^Home/ })).toContainText("5");

  // the folded rows are in the page too, so a title shown twice anywhere on Home fails here
  for (const title of ["Draw the header", "Batch A", "Batch B", "Batch C", "Fix the sheet's focus", "Check the shop's checkout", "Decide the colour scheme", "Pick the shop's fonts", "Show who runs what"]) {
    await expect(home.getByText(title, { exact: true }), title).toHaveCount(1);
  }

  // the kept commit leads with Land again
  await expect(list.getByRole("region", { name: "Finished but not landed" }).getByRole("button", { name: "Land again" })).toHaveCount(1);

  const batch = list.locator("li[data-key='demo/batch#1']");
  await expect(batch.getByText("Batch B")).toBeHidden();
  for (const [name, width, height] of pictureSizes) {
    if (shots === "") break;
    await page.setViewportSize({ width, height });
    await page.screenshot({ path: join(shots, name) });
    if (width === 375) await page.screenshot({ path: join(shots, "home-375-whole.png"), fullPage: true });
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  await batch.getByText("2 tickets wait on it").click();
  await expect(batch.getByText("Batch B")).toBeVisible();
  await expect(batch.getByText("Batch C")).toBeVisible();

  // every run's row, opened or not: one button at most, outside its menu
  await list.getByRole("heading", { name: "Landed", exact: true }).click();
  const rows = await list.locator("li[data-status]").evaluateAll((all) => all.map((li) => ({
    key: li.getAttribute("data-key"),
    buttons: [...li.querySelectorAll("button, [role=button]")].filter((b) => b.closest("li") === li && b.getAttribute("aria-haspopup") !== "menu").length,
  })));
  expect(rows.map((r) => r.key).sort()).toEqual(["demo/batch#1", "demo/batch#2", "demo/batch#3", "demo/board#1", "demo/board#6", "demo/board#7", "other/site#4"]);
  expect(rows.filter((r) => r.buttons > 1)).toEqual([]);

  // the menu holds the rest; Set aside takes the folded tickets along
  await batch.getByRole("button", { name: "More for Batch A" }).click();
  const menu = page.getByRole("menu");
  await expect(menu.getByRole("menuitem")).toHaveText(["Show details", "Open the run", "Set aside", "Report", "Log"]);
  await page.keyboard.press("ArrowDown");
  await expect(menu.getByRole("menuitem", { name: "Open the run" })).toBeFocused();
  if (shots !== "") await page.screenshot({ path: join(shots, "home-menu-1440.png") });
  await menu.getByRole("menuitem", { name: "Set aside" }).click();
  await expect(batch).toHaveCount(0);
  await expect(home.getByText("Batch B")).toHaveCount(0);
  await expect(views(page).getByRole("tab", { name: /^Home/ })).toContainText("4");
});

test("an old link to Waits for you opens Home, scrolled to its list", async ({ page, request }) => {
  await request.post("/api/__behind");
  // a phone's first screen: the list starts under the run's card, so the page has to move to reach it
  await page.setViewportSize({ width: 375, height: 600 });
  await page.goto("/next/?view=waits");
  await expect(views(page).getByRole("tab", { name: /^Home/ })).toHaveAttribute("aria-selected", "true");
  await expect(page.getByTestId("home-list").getByText("Batch A", { exact: true })).toBeVisible();
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(0);
  // its top is on the screen, below the header that stays, not under it
  const top = await page.getByTestId("home-list").evaluate((el) => el.getBoundingClientRect().top);
  const header = await page.locator("header").first().evaluate((el) => el.getBoundingClientRect().bottom);
  expect(top).toBeGreaterThanOrEqual(header - 1);
  expect(top).toBeLessThan(300);
});

test("old links keep their views: ?view=run, ?rt=maps, ?view=waits, ?view=history; Home's tab goes back", async ({ page }) => {
  await page.goto("/next/?view=run");
  await expect(views(page).getByRole("tab", { name: /^Run/ })).toHaveAttribute("aria-selected", "true");
  await expect(page.getByTestId("run-head")).toBeVisible();
  await page.goto("/next/?rt=maps");
  await expect(views(page).getByRole("tab", { name: /^Run/ })).toHaveAttribute("aria-selected", "true");
  await page.goto("/next/?view=waits");
  await expect(views(page).getByRole("tab", { name: /^Home/ })).toHaveAttribute("aria-selected", "true");
  await page.goto("/next/?view=history");
  await expect(views(page).getByRole("tab", { name: /^History/ })).toHaveAttribute("aria-selected", "true");
  await views(page).getByRole("tab", { name: /^Home/ }).click();
  await expect(page).toHaveURL(/\/next\/$/);
  await expect(page.getByTestId("home-sentence")).toBeVisible();
});

test("picking a map on Home opens it in Run", async ({ page }) => {
  await page.goto("/next/");
  await page.keyboard.press("Control+k");
  await page.getByPlaceholder("Type a command").fill("map demo/board");
  await page.getByRole("option", { name: /demo\/board/ }).first().click();
  await expect(views(page).getByRole("tab", { name: /^Run/ })).toHaveAttribute("aria-selected", "true");
  await expect(page).toHaveURL(/view=run/);
});

test("on a phone the sentence and what needs you are on the first screen", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await page.goto("/next/");
  const sentence = page.getByTestId("home-sentence");
  const needs = page.getByTestId("home-list");
  await expect(needs.getByText("Ship the new board tonight?")).toBeVisible();
  await expect(sentence).toHaveText(/^Night of /);
  const s = await sentence.boundingBox();
  const q = await needs.getByText("Ship the new board tonight?").boundingBox();
  expect(s).not.toBeNull();
  expect(q).not.toBeNull();
  expect((q?.y ?? 9999) + (q?.height ?? 0)).toBeLessThanOrEqual(812);
  expect((s?.y ?? 9999) + (s?.height ?? 0)).toBeLessThanOrEqual(812);
});

test("with nothing running and nothing waiting Home says so and offers Start a run", async ({ page, request }) => {
  // stop the live run with nothing at work: the fixture ends it at once
  await page.goto("/next/");
  await request.post("/api/__idle");
  await page.reload();
  await expect(page.getByTestId("home-sentence")).toHaveText(/^No run is live\./);
  await expect(page.getByText("Nothing is running and nothing waits for you.")).toBeVisible();
  await expect(page.getByTestId("home-start")).toBeEnabled();
  if (shots !== "") await page.screenshot({ path: join(shots, "home-quiet-1440.png") });
});
