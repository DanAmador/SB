/**
 * Home (ticket 334): the bare link opens it, old links still open Run, Waits for you and History, and on a phone the
 * sentence and what needs you sit on the first screen. HOME_SHOTS=<folder> saves a picture at 375 and 1440 px.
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
  // what needs you: the open question with its answers, the failed runs each with one button
  const needs = home.getByTestId("home-needs");
  await expect(needs.getByText("Ship the new board tonight?")).toBeVisible();
  await expect(needs.getByRole("button", { name: "Yes" })).toBeVisible();
  await expect(needs.getByRole("button", { name: "Not yet" })).toBeVisible();
  await expect(needs.getByText("Check the shop's checkout")).toBeVisible();
  // what landed: the done run, with its two pictures as thumbnails
  const landed = home.getByTestId("home-landed");
  await expect(landed.getByText("Show who runs what")).toBeVisible();
  await expect(landed.getByRole("link", { name: "Open board-before.png" })).toBeVisible();
  await expect(landed.getByRole("link", { name: "Open board-after.png" })).toBeVisible();
  // finished work stuck on a branch: the failed one counts, the running one does not; the count opens the list
  const stuck = home.getByTestId("home-stuck");
  await expect(stuck).toContainText("1 finished branch not on the session branch");
  await expect(stuck.getByText("sb/demo-board-006")).toBeHidden();
  await stuck.getByText("1 finished branch").click();
  await expect(stuck.getByText("sb/demo-board-006")).toBeVisible();
  if (shots !== "") await page.screenshot({ path: join(shots, "home-1440.png"), fullPage: true });
  // Looks good moves a landed run off Home
  await landed.getByRole("button", { name: "Looks good" }).click();
  await expect(home.getByText("Nothing new has landed.")).toBeVisible();
  expect(errors).toEqual([]);
});

test("old links keep their views: ?view=run, ?rt=maps, ?view=waits, ?view=history; Home's tab goes back", async ({ page }) => {
  await page.goto("/next/?view=run");
  await expect(views(page).getByRole("tab", { name: /^Run/ })).toHaveAttribute("aria-selected", "true");
  await expect(page.getByTestId("run-head")).toBeVisible();
  await page.goto("/next/?rt=maps");
  await expect(views(page).getByRole("tab", { name: /^Run/ })).toHaveAttribute("aria-selected", "true");
  await page.goto("/next/?view=waits");
  await expect(views(page).getByRole("tab", { name: /^Waits for you/ })).toHaveAttribute("aria-selected", "true");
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
  const needs = page.getByTestId("home-needs");
  await expect(needs.getByText("Ship the new board tonight?")).toBeVisible();
  await expect(sentence).toHaveText(/^Night of /);
  const s = await sentence.boundingBox();
  const q = await needs.getByText("Ship the new board tonight?").boundingBox();
  expect(s).not.toBeNull();
  expect(q).not.toBeNull();
  expect((q?.y ?? 9999) + (q?.height ?? 0)).toBeLessThanOrEqual(812);
  expect((s?.y ?? 9999) + (s?.height ?? 0)).toBeLessThanOrEqual(812);
  if (shots !== "") await page.screenshot({ path: join(shots, "home-375.png") });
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
