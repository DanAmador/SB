/**
 * Open the run (ticket 346): a link with a run and no night shows that run directly (live, ended night or cleared
 * history) instead of the list of nights, says when the run was not found, and leaves failed or stopped runs on Home
 * while still marking done runs seen. OPEN_RUN_SHOTS=<folder> saves screenshots.
 */
import { execFileSync, spawn, type ChildProcess } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { expect, test, type Page } from "@playwright/test";
import { addLinks, routeOf, type LinkContext } from "@sb-hub/contract";

test.describe.configure({ mode: "serial" });

const HERE = new URL(".", import.meta.url).pathname;
const SBHUB = join(HERE, "..", "..", "..", "..", "scripts", "sbhub.py");
const shots = process.env.OPEN_RUN_SHOTS ?? "";

test.beforeEach(async ({ request }) => {
  await request.post("/api/__reset-seen");
  await request.post("/api/__restore");
});

test("Open the run on a landed ticket on Home shows its title and report, survives reload, and marks the done run seen", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(String(e)));

  await page.goto("/next/");
  const landed = page.getByTestId("home-landed");
  await landed.getByRole("heading", { name: "Landed", exact: true }).click();
  await expect(landed.getByText("Show who runs what")).toBeVisible();
  await landed.getByRole("button", { name: "More for Show who runs what" }).click();
  await page.getByRole("menuitem", { name: "Open the run" }).click();

  await expect(page).toHaveURL(/view=history/);
  await expect(page).toHaveURL(/run=demo%2Fboard%237/);
  await expect(page.getByRole("list", { name: "Runs" })).toHaveCount(0);

  const panel = page.getByRole("region", { name: "Run", exact: true });
  await expect(panel.getByRole("heading", { name: "Show who runs what" })).toBeVisible();
  await panel.getByRole("tab", { name: "Report" }).click();
  await expect(panel.getByText("The Runs view names the account.")).toBeVisible();
  if (shots !== "") await page.screenshot({ path: join(shots, "open-run-landed.png"), fullPage: true });

  await page.reload();
  await expect(page.getByRole("region", { name: "Run", exact: true }).getByRole("heading", { name: "Show who runs what" })).toBeVisible();

  // Done runs are still marked seen when opened, so it leaves Home's landed list
  await page.goto("/next/");
  await expect(page.getByTestId("home").getByText("Check the shop's checkout")).toBeVisible();
  await expect(page.getByTestId("home-landed")).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("Open the run on a failed ticket on Home opens the run and keeps the ticket on Home when going back", async ({ page }) => {
  await page.goto("/next/");
  const needs = page.getByTestId("home-list");
  const failedRow = needs.getByRole("listitem").filter({ hasText: "Check the shop's checkout" });
  await expect(failedRow).toBeVisible();
  await failedRow.getByRole("button", { name: "Open the run" }).click();

  await expect(page).toHaveURL(/view=history/);
  await expect(page).toHaveURL(/run=other%2Fsite%234/);
  const panel = page.getByRole("region", { name: "Run", exact: true });
  await expect(panel).toBeVisible();
  await expect(panel.getByText("failed", { exact: true })).toBeVisible();
  if (shots !== "") await page.screenshot({ path: join(shots, "open-run-failed.png"), fullPage: true });

  await page.goBack();
  await expect(page.getByTestId("home-list").getByText("Check the shop's checkout")).toBeVisible();
  await page.reload();
  await expect(page.getByTestId("home-list").getByText("Check the shop's checkout")).toBeVisible();
});

test("?view=history&run=<key> opens a run from an ended night and says not found for an unknown key", async ({ page }) => {
  await page.goto("/next/?view=history&run=demo%2Fboard%232");
  await expect(page.getByRole("list", { name: "Runs" })).toHaveCount(0);
  const panel = page.getByRole("region", { name: "Run", exact: true });
  await expect(panel.getByRole("heading", { name: "Drag a ticket into the queue" })).toBeVisible();

  await page.reload();
  await expect(page.getByRole("region", { name: "Run", exact: true }).getByRole("heading", { name: "Drag a ticket into the queue" })).toBeVisible();

  await page.goto("/next/?view=history&run=demo%2Fboard%23999");
  await expect(page.getByText("Run demo/board#999 was not found.")).toBeVisible();
  await expect(page.getByRole("list", { name: "Runs" })).toHaveCount(0);
  if (shots !== "") await page.screenshot({ path: join(shots, "open-run-not-found.png"), fullPage: true });

  await page.getByRole("button", { name: "All runs" }).click();
  await expect(page.getByRole("list", { name: "Runs" })).toBeVisible();
});

test.describe("against a real hub's history.db", () => {
  const ctx: LinkContext = { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} };
  let home = "";
  let port = 0;
  let hub: ChildProcess | null = null;
  let before: { nights: { id: string; name: string; keys: string[] }[]; cleared: string[] } = { nights: [], cleared: [] };

  test.beforeAll(async () => {
    home = mkdtempSync(join(tmpdir(), "sb-open-run-"));
    const env = { ...process.env, SB_HUB_HOME: home, SB_VAULT: join(home, "Vault"), SB_HUB_QUEUE: "0", SB_HUB_NOTIFY: "0", PATH: `/opt/homebrew/bin:${process.env.PATH ?? ""}` };
    for (const k of ["SB_HUB_PORT", "SB_HUB_AGENT", "SB_HUB_PARENT"]) Reflect.deleteProperty(env, k);
    before = JSON.parse(execFileSync("python3", [join(HERE, "history_hub.py"), "old", home], { env, encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] })) as typeof before;
    port = Number(execFileSync(process.execPath, ["-e", "const s=require('net').createServer().listen(0,'127.0.0.1',()=>{process.stdout.write(String(s.address().port));s.close()})"], { encoding: "utf8" }));
    const proc = spawn("python3", [SBHUB, "serve", "--port", String(port)], { env, stdio: ["ignore", "pipe", "inherit"] });
    hub = proc;
    const first = await new Promise<string>((ok) => { createInterface({ input: proc.stdout }).once("line", ok); });
    expect(first).toBe(`sb hub on http://127.0.0.1:${String(port)}`);
  });

  test.afterAll(async () => {
    const proc = hub;
    if (proc !== null && proc.exitCode === null && proc.signalCode === null) {
      const gone = new Promise<void>((ok) => { proc.once("exit", () => { ok(); }); });
      proc.kill();
      await Promise.race([gone, new Promise<void>((ok) => { setTimeout(ok, 5000); })]);
    }
    if (home !== "") rmSync(home, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
  });

  async function onRealHub(page: Page): Promise<void> {
    await page.route("**/api/**", async (route) => {
      const req = route.request();
      const url = new URL(req.url());
      const r = await fetch(`http://127.0.0.1:${String(port)}${url.pathname}${url.search}`, {
        method: req.method(),
        headers: { "Content-Type": "application/json" },
        ...(req.method() === "POST" ? { body: req.postData() ?? "{}" } : {}),
      });
      const name = routeOf(req.method(), url.pathname);
      const type = r.headers.get("content-type") ?? "";
      if (name === undefined || !type.startsWith("application/json")) {
        await route.fulfill({ status: r.status, contentType: type, body: Buffer.from(await r.arrayBuffer()) });
        return;
      }
      await route.fulfill({ status: r.status, json: addLinks(name, await r.json(), ctx) });
    });
  }

  test("opens an ended night's run and reports not found for an unknown key", async ({ page }) => {
    await onRealHub(page);
    const failedKey = before.nights[0]?.keys[1] ?? "";
    expect(failedKey).not.toBe("");

    await page.goto(`/next/?view=history&run=${encodeURIComponent(failedKey)}`);
    const panel = page.getByRole("region", { name: "Run", exact: true });
    await expect(panel).toBeVisible();
    await expect(panel.getByText("failed", { exact: true })).toBeVisible();
    await expect(page.getByRole("list", { name: "Runs" })).toHaveCount(0);

    // Opening a failed run on the real hub must not mark it seen
    const state = (await (await fetch(`http://127.0.0.1:${String(port)}/api/state`)).json()) as { seen: string[] };
    expect(state.seen).toEqual([]);

    await page.goto("/next/?view=history&run=no%2Fsuch%23999");
    await expect(page.getByText("Run no/such#999 was not found.")).toBeVisible();
    await expect(page.getByRole("list", { name: "Runs" })).toHaveCount(0);
  });
});
