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

test("the bare link opens Home: the run's sentence, what needs you, what landed with its pictures, what has not landed", async ({ page }) => {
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
  // work not landed: the failed branch is listed, the running one is not
  const stuck = home.getByTestId("home-not-landed");
  await expect(stuck.getByText("sb/demo-board-006")).toBeVisible();
  await expect(stuck.locator("li[data-key]")).toHaveCount(1);
  // Looks good moves a landed run off Home
  await landed.getByRole("button", { name: "Looks good" }).click();
  await expect(landed).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("Waits for you is grouped by outcome, each row with its words and next step; the rest do not wait", async ({ page, request }) => {
  await request.post("/api/__outcomes");
  await page.goto("/next/");
  const list = page.getByTestId("home").getByTestId("home-list");
  await expect(list.locator("section h2")).toHaveText(["Not landed", "Needs you", "Partly met", "Not met", "Failed", "Failed, no commit", "Failed, out of time", "Questions", "Tickets that need a decision", "Landed"]);
  const row = (key: string) => list.locator(`li[data-key='${key}']`);
  await expect(row("demo/board#1").getByRole("button", { name: "Answer" })).toBeVisible();
  await expect(row("demo/board#1").getByText("plug in the headset and play level 2").first()).toBeVisible();
  await expect(row("demo/board#8").getByRole("button", { name: "Run again" })).toBeVisible();
  await expect(row("demo/board#3").getByRole("button", { name: "Finish it" })).toBeVisible();
  // a check that could not run, an interrupted run and one never started ask nothing of the owner
  for (const key of ["demo/batch#2", "demo/batch#3", "demo/batch#4"]) await expect(row(key)).toHaveCount(0);
  if (shots !== "") {
    await page.screenshot({ path: join(shots, "waits-1440.png"), fullPage: true });
    await page.setViewportSize({ width: 375, height: 812 });
    await page.screenshot({ path: join(shots, "waits-375.png") });
    await page.setViewportSize({ width: 1440, height: 900 });
  }
  await list.getByRole("heading", { name: "Landed", exact: true }).click();
  await expect(row("other/site#3").getByRole("button", { name: "Mark finished" })).toBeVisible();
  // the Run view keeps every ended run, with its outcome's words and its own next step
  await page.goto("/next/?view=run");
  const ran = (key: string) => page.locator(`li[data-key='${key}']`).first();
  await page.getByRole("tab", { name: /^Maps/ }).click();
  // a project whose maps all finished is folded, and so is each finished map in it
  const night = page.getByRole("region", { name: "The night, map by map" });
  for (const fold of ["demo", "Finished, nothing left to run"]) await night.locator("summary", { hasText: fold }).first().click();
  for (const name of ["The demo board", "The batch map"]) {
    const head = night.getByRole("region", { name, exact: true }).locator("button[aria-expanded]").first();
    if ((await head.getAttribute("aria-expanded")) === "false") await head.click();
  }
  await expect(ran("demo/batch#2").getByRole("button", { name: "Recheck" })).toBeVisible();
  await expect(ran("demo/batch#2").getByText("check could not run")).toBeVisible();
  await expect(ran("demo/batch#3").getByText("interrupted", { exact: true })).toBeVisible();
  await expect(ran("demo/board#1").getByRole("button", { name: "Answer" })).toBeVisible();
  await expect(ran("demo/batch#2").getByRole("button", { name: "Run again" })).toHaveCount(0);
  if (shots !== "") await page.screenshot({ path: join(shots, "run-view-1440.png"), fullPage: true });
});

const pictureSizes = [["home-1440.png", 1440, 900], ["home-375.png", 375, 812]] as const;

test("three tabs; each waiting ticket once; tickets behind a failed one fold under it; one button a row, the rest in its menu", async ({ page, request }) => {
  await request.post("/api/__behind");
  await page.goto("/next/");
  await expect(views(page).getByRole("tab")).toHaveText([/^Home/, /^Run/, /^History/]);
  const home = page.getByTestId("home");
  const list = home.getByTestId("home-list");
  await expect(list.locator("section h2")).toHaveText(["Not landed", "Fell short", "Questions", "Tickets that need a decision", "Landed"]);
  // the count is on Home's tab: four rows and a question, not the two tickets that only wait
  await expect(views(page).getByRole("tab", { name: /^Home/ })).toContainText("5");

  // the folded rows are in the page too, so a title shown twice anywhere on Home fails here
  for (const title of ["Draw the header", "Batch A", "Batch B", "Batch C", "Fix the sheet's focus", "Check the shop's checkout", "Decide the colour scheme", "Pick the shop's fonts", "Show who runs what"]) {
    await expect(home.getByText(title, { exact: true }), title).toHaveCount(1);
  }

  // the kept commit leads with Land
  await expect(list.getByRole("region", { name: "Not landed" }).getByRole("button", { name: "Land", exact: true }).first()).toBeVisible();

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
  // work not landed is listed first, so it is what the first screen holds; the question follows it
  const first = needs.getByTestId("home-not-landed").locator("li[data-key]").first();
  await expect(first).toBeVisible();
  await expect(sentence).toHaveText(/^Night of /);
  const s = await sentence.boundingBox();
  const q = await first.boundingBox();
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

test("a question typed on Home is answered under the box, and the last ones stay after a reload", async ({ page }) => {
  await page.goto("/next/");
  const box = page.getByTestId("ask");
  const input = box.getByRole("textbox", { name: "Ask, or add an idea" });
  await expect(box.getByRole("button", { name: "Send" })).toBeDisabled();
  await input.fill("what landed today?");
  await box.getByRole("button", { name: "Send" }).click();
  await expect(input).toHaveValue("");
  await expect(box.getByText("what landed today?")).toBeVisible();
  // the fixture's answer is the one the real hub recorded, drawn as markdown
  await expect(box.getByTestId("answer")).toHaveText("Two tickets landed today: A and B.");
  await expect(box.getByTestId("answer").locator("strong")).toHaveText(["A", "B"]);
  await input.fill("and what is queued?");
  await input.press("Enter");
  await expect(box.getByText("and what is queued?")).toBeVisible();
  await page.reload();
  await expect(box.getByText("and what is queued?")).toBeVisible();
  await expect(box.getByText("what landed today?")).toBeVisible();
  await box.getByText("what landed today?").click();
  await expect(box.getByTestId("answer")).toHaveCount(2);
  await box.getByRole("button", { name: "Clear" }).click();
  await expect(box.getByTestId("answer")).toHaveCount(0);
});

test("Plan this opens a Claude chat with /sb, the words and the picked project's folder", async ({ page }) => {
  await page.goto("/next/");
  const box = page.getByTestId("ask");
  await expect(box.getByRole("button", { name: "Plan this" })).toBeDisabled();
  await box.getByRole("textbox").fill("a dark mode & a light one");
  const plan = box.getByRole("link", { name: "Plan this" });
  const link = async (): Promise<URL> => new URL((await plan.getAttribute("href")) ?? "");
  expect((await link()).href.startsWith("claude://code/new?")).toBe(true);
  expect((await link()).searchParams.get("q")).toBe("/sb a dark mode & a light one");
  // the fixture's tickets name one checkout, /demo, for each of its projects
  await box.getByRole("combobox", { name: "Project" }).selectOption("demo");
  expect((await link()).searchParams.get("folder")).toBe("/demo");
  await plan.click();
  await expect(box.getByRole("textbox")).toHaveValue("a dark mode & a light one");
});

test("the search menu offers Ask under whatever matches, and alone when nothing does", async ({ page }) => {
  // as on the owner's page (336's review): many real titles match "what landed" loosely, enough to scroll the list
  await page.route("**/api/tickets", async (route) => {
    const res = await route.fetch();
    const rows = (await res.json()) as { num: number; title: string }[];
    const more = Array.from({ length: 18 }, (_, n) => ({ ...rows[0], num: 100 + n, title: "The board shows work that has not landed, with why" }));
    await route.fulfill({ response: res, json: [...rows, ...more] });
  });
  await page.goto("/next/?view=run");
  await expect(page.getByTestId("run-head")).toBeVisible();
  await page.keyboard.press("Control+k");
  const search = page.getByPlaceholder("Type a command");
  const options = page.getByRole("option");
  // the page reads the tickets after it draws; words typed before they arrive leave Ask, the only row then, selected
  await expect(options.filter({ hasText: "has not landed" })).toHaveCount(18);
  await search.fill("what landed");
  const askRow = page.getByRole("option", { name: "Ask: what landed" });
  await expect(options.last()).toHaveText("Ask: what landed");
  await expect(askRow).toBeInViewport({ ratio: 1 });
  // Enter still opens the best match; Up from it wraps to Ask
  await expect(options.first()).toHaveAttribute("aria-selected", "true");
  if (shots !== "") await page.screenshot({ path: join(shots, "search-ask-1440.png") });
  await search.press("ArrowUp");
  await expect(askRow).toHaveAttribute("aria-selected", "true");
  await search.press("Enter");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(views(page).getByRole("tab", { name: /^Home/ })).toHaveAttribute("aria-selected", "true");
  const box = page.getByTestId("ask");
  await expect(box.getByText("what landed", { exact: true })).toBeVisible();
  await expect(box.getByTestId("answer")).toHaveText("Two tickets landed today: A and B.");
  // with no match at all it is the only row, and Enter sends it
  await page.keyboard.press("Control+k");
  await search.fill("zzqx vvkw");
  await expect(options).toHaveText(["Ask: zzqx vvkw"]);
  await search.press("Enter");
  await expect(box.getByText("zzqx vvkw")).toBeVisible();
});

test("on a phone a question and its answer fit on Home", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await page.goto("/next/");
  const box = page.getByTestId("ask");
  await box.getByRole("textbox").fill("what landed today?");
  await box.getByRole("button", { name: "Send" }).click();
  await expect(box.getByTestId("answer")).toContainText("Two tickets landed today");
  await expect(box.getByTestId("answer")).toBeInViewport();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  await box.getByRole("textbox").fill("an idea: dark mode");
  if (shots !== "") await page.screenshot({ path: join(shots, "home-ask-375.png") });
  await page.setViewportSize({ width: 1440, height: 900 });
  if (shots !== "") await page.screenshot({ path: join(shots, "home-ask-1440.png") });
});
