import { expect, test, type Page } from "@playwright/test";

// Run's Flow tab: the graph with one panel beside it, which lists the agents or shows the open ticket.
test.beforeEach(async ({ request }) => {
  await request.post("/api/__restore");
});
const dock = (page: Page) => page.getByTestId("flow-dock");
const box = (page: Page, title: string) => page.getByTestId("night-graph").locator(".react-flow__node-box").filter({ hasText: title });

test("the panel says which agent runs, ran and reviewed what; Highlight lights only its boxes", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  await page.goto("/next/?view=run");
  const now = dock(page).locator("ul[aria-label$=' works on']");
  await expect(now.locator("button[data-key]")).toHaveCount(3);
  const agent = dock(page).getByTestId("crew-agent").filter({ hasText: "Run the board against the real hub" });
  await expect(agent).toHaveCount(1);
  const name = (await agent.getAttribute("data-agent")) ?? "";
  // the box names the same agent
  await expect(box(page, "Run the board against the real hub").getByTestId("live-line")).toContainText(name);
  const light = agent.getByRole("button", { name: /^Highlight/ });
  await light.click();
  await expect(light).toHaveAttribute("aria-pressed", "true");
  await expect(box(page, "Run the board against the real hub").locator("button").first()).not.toHaveClass(/opacity-25/);
  await expect(box(page, "Show the queue in order").locator("button").first()).toHaveClass(/opacity-25/); // no agent has had it yet
  await light.click();
  await expect(box(page, "Show the queue in order").locator("button").first()).not.toHaveClass(/opacity-25/);
  expect(errors).toEqual([]);
});

test("a box opens its ticket beside the graph; another box switches it; the arrows step through what runs; Escape goes back to the agents", async ({ page }) => {
  await page.goto("/next/?view=run");
  await box(page, "Run the board against the real hub").locator("button").first().click();
  const ticket = page.getByTestId("docked-ticket");
  await expect(ticket).toContainText("Run the board against the real hub");
  await expect(page).toHaveURL(/t=demo%2Fboard%235/);
  await expect(dock(page).getByTestId("crew")).toBeHidden();
  // the graph stays usable: it is no modal
  await box(page, "Read the accounts' usage").locator("button").first().click();
  await expect(page).toHaveURL(/t=demo%2Fboard%238/);
  await expect(ticket).toContainText("Read the accounts' usage");
  const seen = new Set<string>();
  for (let n = 0; n < 3; n += 1) {
    const was = page.url();
    await ticket.getByRole("button", { name: "Next running ticket" }).click();
    await expect(page).not.toHaveURL(was);
    seen.add(page.url());
  }
  expect(seen.size).toBe(3);
  await page.keyboard.press("Escape");
  await expect(ticket).toHaveCount(0);
  await expect(dock(page).getByTestId("crew")).toBeVisible();
});

test("on a narrower screen a box opens the sheet, and the agents fold above the graph", async ({ page }) => {
  await page.setViewportSize({ width: 1100, height: 800 });
  await page.goto("/next/?view=run");
  await expect(page.getByTestId("crew-fold")).toBeVisible();
  await expect(dock(page)).toHaveCount(0);
  await box(page, "Run the board against the real hub").locator("button").first().click();
  await expect(page.getByRole("dialog")).toContainText("Run the board against the real hub");
  await expect(page.getByTestId("docked-ticket")).toHaveCount(0);
});

for (const scheme of ["light", "dark"] as const) {
  test(`axe finds no serious or critical issue with the agents and with a ticket beside the graph (${scheme}); screenshots`, async ({ page }) => {
    test.slow();
    const { default: AxeBuilder } = await import("@axe-core/playwright");
    await page.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
    await page.goto("/next/?view=run");
    await expect(dock(page).getByTestId("crew-agent").first()).toBeVisible();
    for (const what of ["agents", "ticket"]) {
      if (what === "ticket") {
        await box(page, "Run the board against the real hub").locator("button").first().click();
        await expect(page.getByTestId("docked-ticket")).toBeVisible();
      }
      await page.waitForTimeout(800);
      await page.screenshot({ path: test.info().outputPath(`flow-${what}-${scheme}.png`) });
      const r = await new AxeBuilder({ page }).analyze();
      const bad = r.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
      expect(bad.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`)).toEqual([]);
    }
  });
}

test("the graph opens by steps: each ticket below what it waits for, its time on its box, arrows clear of the boxes; pointing at one lights its chain", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  await page.goto("/next/?view=run");
  const g = page.getByTestId("night-graph");
  await expect(g.getByTestId("night-step").filter({ hasText: "Step 1" }).first()).toBeAttached();
  await expect(g.locator(".react-flow__node-box")).toHaveCount(7);
  await expect(box(page, "Run the board against the real hub").getByTestId("box-time")).toContainText("since ");
  // every arrow points down: its box sits lower than the one it comes from
  const edges = g.locator(".react-flow__edge");
  await expect(edges.first()).toBeAttached();
  const wrong = await g.evaluate((el) => {
    const top = (id: string): number => el.querySelector(`.react-flow__node[data-id="${id}"]`)?.getBoundingClientRect().top ?? NaN;
    return [...el.querySelectorAll(".react-flow__edge")].map((e) => (e.getAttribute("data-id") ?? "").split(">")).filter(([a = "", b = ""]) => a.split("/")[0] === b.split("/")[0] && !(top(a) < top(b)));
  });
  expect(wrong).toEqual([]);
  await expect(g.locator(".in-chain")).toHaveCount(0);
  const to = ((await edges.first().getAttribute("data-id")) ?? "").split(">")[1] ?? "";
  await g.locator(`.react-flow__node[data-id="${to}"] button`).first().focus();
  await g.locator(`.react-flow__node[data-id="${to}"]`).dispatchEvent("mouseover");
  await expect(g.locator(".in-chain").first()).toBeAttached();
  expect(errors).toEqual([]);
});

test("a browser that kept the old Vertical choice opens by steps; Settings still has the time graph", async ({ page }) => {
  await page.addInitScript(() => { if (sessionStorage.getItem("seen") === null) { sessionStorage.setItem("seen", "1"); localStorage.setItem("sbhub.graphLayout", "vertical"); } });
  await page.goto("/next/?view=run");
  const g = page.getByTestId("night-graph");
  await expect(g.getByTestId("night-step").first()).toBeAttached();
  await page.getByRole("button", { name: /settings/i }).click();
  await page.getByRole("radio", { name: /^Vertical/ }).click();
  await page.keyboard.press("Escape");
  await expect(g.locator(".react-flow__node-now")).toHaveCount(1);
  await expect(g.getByTestId("night-step")).toHaveCount(0);
});
