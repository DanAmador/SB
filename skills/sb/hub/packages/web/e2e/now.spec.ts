import { readFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page } from "@playwright/test";

const FIX = join(import.meta.dirname, "../../contract/fixtures");
const recorded = (name: string): unknown => JSON.parse(readFileSync(join(FIX, name), "utf8"));
/** The programs a real hub installed, with the model each runs per size. */
const INSTALLED = (recorded("state.json") as { body: { installed: Record<string, unknown> } }).body.installed;
/** The notes a real hub put on a ticket in its checks and on one in its second pass. */
const STAGES = (recorded("night/state.json") as { queue: { items: { stages?: { state: string; note: string }[] }[] } }).queue.items.flatMap((i) => i.stages ?? []);
const noteOf = (state: string): string => STAGES.find((x) => x.state === state)?.note ?? "";

// a route still fetching when its test ends would fail the next one
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

/** No run is live and the queue holds only a close-off job, as between runs; today has one run done and one short. */
async function between(page: Page): Promise<void> {
  await page.route("**/api/state", async (route) => {
    const res = await route.fetch();
    const s = (await res.json()) as { now: number; queue: { night: string | null; items: Record<string, unknown>[] } };
    // every link of a real item, all null: a job has no ticket, map or report
    const links = Object.fromEntries(Object.keys(s.queue.items[0]?.links ?? {}).map((k) => [k, null]));
    s.queue.night = null;
    s.queue.items = [
      // queued with no run live: it waits for Start
      { ...s.queue.items.find((i) => i.state === "queued"), night: undefined, waits: undefined },
      {
        key: "job:close-off", kind: "job", agent: null, state: "queued", note: "waits until 09:00", commit: null, tries: 0, started: null, ended: null,
        model: "sonnet", project: "/demo", repo: "/demo", prompt: "close the night", hash: "abc", name: "close-off", title: "Close off the night", close_off: true,
        created: s.now - 3000, not_before: s.now + 3600, waits: { kind: "time", with: null, text: "starts at 09:00" }, links,
      },
    ];
    await route.fulfill({ response: res, json: s });
  });
  await page.route("**/api/runs?*", async (route) => {
    const res = await route.fetch({ url: route.request().url().replace(/since=[\d.]+/, "since=0") });
    const page_ = (await res.json()) as { runs: Record<string, unknown>[] };
    const base = page_.runs[0];
    if (base === undefined) throw new Error("the fixture has no run to copy");
    const t = Date.now() / 1000;
    const runs = [
      { ...base, key: "demo/board#7", title: "Show who runs what", outcome: "done", reason: "", started: t - 1200, ended: t - 600 },
      { ...base, key: "other/site#4", title: "Check the shop's checkout", outcome: "failed", reason: "check failed", started: t - 900, ended: t - 300 },
    ];
    await route.fulfill({ response: res, json: { runs, total: 2, offset: 0, limit: 200 } });
  });
}

test("with no run live, the Now panel still shows the queued job and today's runs, and folds away", async ({ page }) => {
  await between(page);
  await page.goto("/next/?view=run");
  await expect(page.getByTestId("run-head")).toContainText("No run is live");
  // the waiting close-off is nearly always there: the run head does not name it
  await expect(page.getByTestId("outside-run")).toHaveCount(0);
  const panel = page.getByRole("complementary", { name: "Now and next" });
  await expect(panel.getByRole("region", { name: "Running" })).toContainText("No worker is running.");
  const queued = panel.getByRole("region", { name: "Queued" });
  // the close-off is one quiet line under the queue, not an item in it
  await expect(queued.getByRole("listitem")).toHaveCount(1);
  await expect(queued.getByRole("listitem").first()).toContainText("waits for Start");
  await expect(queued).not.toContainText("Close off the night");
  await expect(queued.getByTestId("close-off-next")).toHaveText(/^Morning note at /);
  const clock = panel.getByTestId("today-clock");
  await expect(clock.locator("[data-outcome=done]")).toHaveCount(1);
  await expect(clock.locator("[data-outcome=short]")).toHaveCount(1);
  // the two runs overlap, so they sit side by side
  const [a, b] = await Promise.all([clock.locator("[data-outcome=done]").boundingBox(), clock.locator("[data-outcome=short]").boundingBox()]);
  expect(a && b && Math.abs(a.x - b.x) > 10).toBe(true);
  await page.screenshot({ path: test.info().outputPath("now-1440.png") });

  // a block opens its run in History
  await clock.locator("[data-outcome=short]").click();
  await expect(page).toHaveURL(/view=history/);
  await expect(page).toHaveURL(/run=other%2Fsite%234/);

  // folded, it stays folded after a reload, with the count on its button
  await panel.getByRole("button", { name: "Hide Now" }).click();
  await expect(panel.getByRole("region", { name: "Queued" })).toHaveCount(0);
  await page.reload();
  await panel.getByRole("button", { name: "Show Now: 1 queued" }).click();
  await expect(panel.getByRole("region", { name: "Queued" })).toContainText("Morning note at");
});

test("on a phone the Now panel is a fold above the view", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 800 });
  await between(page);
  await page.goto("/next/?view=run");
  await expect(page.getByRole("complementary", { name: "Now and next" })).toHaveCount(0);
  const fold = page.getByTestId("now-panel");
  await expect(fold.locator(":scope > summary")).toContainText("Now1 queued");
  await expect(fold.getByRole("region", { name: "Queued" })).toContainText("Morning note at");
  await fold.locator(":scope > summary").click();
  await expect(fold.getByRole("region", { name: "Queued" })).toBeHidden();
  await page.screenshot({ path: test.info().outputPath("now-375.png"), fullPage: true });
});

/** A worker on Codex and one on Claude, and two tickets in their checks, one of them on Antigravity. */
async function running(page: Page): Promise<void> {
  await page.request.post("/api/__between");
  await page.route("**/api/state", async (route) => {
    const res = await route.fetch();
    const s = (await res.json()) as { installed: Record<string, unknown>; queue: { items: Record<string, unknown>[] } };
    s.installed = { ...s.installed, codex: INSTALLED.codex, agy: INSTALLED.agy };
    const more: Record<string, Record<string, unknown>> = {
      "demo/board#5": { runner: "codex", model: "opus" },
      "demo/board#8": { model: "sonnet" },
      "other/site#3": { model: "sonnet" },
      "other/site#5": { runner: "agy", model: "sonnet", state: "checking", note: noteOf("checking") },
      "demo/board#4": { runner: "main", model: "opus", note: noteOf("review") },
    };
    s.queue.items = s.queue.items.map((i) => ({ ...i, ...more[String(i.key)] }));
    await route.fulfill({ response: res, json: s });
  });
}

for (const width of [1440, 375]) {
  test(`each running row and row in checks says model, program, state and time, at ${String(width)} px`, async ({ page }) => {
    await page.setViewportSize({ width, height: width < 500 ? 800 : 900 });
    await running(page);
    await page.goto("/next/?view=run");
    const list = page.getByRole("list", { name: "Running now" });
    await expect(list.locator(":scope > li")).toHaveCount(5);
    const reads = async (key: string, model: string, program: string, state: string, time: RegExp, doing: string | RegExp): Promise<void> => {
      const row = list.locator(`:scope > li[data-key='${key}']`);
      await expect(row.getByTestId("who-model")).toHaveText(model);
      await expect(row.getByTestId("who-program")).toHaveText(program);
      await expect(row.getByTestId("row-state")).toHaveText(state);
      await expect(row.getByTestId("row-meta")).toHaveText(time);
      await expect(row.getByTestId("row-doing")).toContainText(doing);
    };
    await reads("demo/board#5", "gpt-6.3-astra", "Codex", "running", /^codex · \d+ min · try 3 of 5$/, "running the tests");
    await reads("demo/board#8", "sonnet", "Claude Code", "running", /^main · \d+ min$/, "reading the usage file");
    await reads("other/site#5", "gemini-4-neon-medium", "Antigravity", "in checks", /^agy · \d+ min$/, "its worker ended; its checks run");
    await reads("demo/board#4", "opus", "Claude Code", "in checks", /^main · \d+ min$/, "the review runs on main");
    // Report and Log are in the ticket panel; a worker's row keeps Message
    await expect(list.getByRole("link", { name: /^(Report|Review|Log)$/ })).toHaveCount(0);
    await expect(list.locator(":scope > li[data-key='demo/board#5']").getByRole("button", { name: /^Message the worker on/ })).toBeVisible();
    // no label is cut off
    const cut = await list.locator("[data-testid=who-model], [data-testid=who-program], [data-testid=row-state], [data-testid=row-meta]").evaluateAll((all) => {
      const edge = (e: Element): DOMRect => (e.closest("ul") as Element).getBoundingClientRect();
      return all.filter((e) => e.scrollWidth > e.clientWidth + 1 || e.getBoundingClientRect().right > edge(e).right + 1).map((e) => e.textContent);
    });
    expect(cut).toEqual([]);
    // tall enough that the whole list is on screen, clear of the sticky header
    await page.setViewportSize({ width, height: 1300 });
    await list.screenshot({ path: test.info().outputPath(`running-${String(width)}.png`) });
    await page.request.post("/api/__restore");
  });
}
