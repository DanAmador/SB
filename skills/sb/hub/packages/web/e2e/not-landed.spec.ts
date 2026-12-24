/**
 * Home's Not landed list (ticket 163) on the state the real hub wrote with one failed and one waiting branch
 * (contract/fixtures/state/unlanded.json, tests/test_hub_land_all.py), and Land answered with the hub's recorded
 * queue/land reply. NOT_LANDED_SHOTS=<folder> saves a picture at 1440 and 375 px.
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { addLinks } from "@sb-hub/contract";
import { expect, test, type Page } from "@playwright/test";

const recorded = (name: string): { body: unknown } => JSON.parse(readFileSync(new URL(`../../contract/fixtures/${name}.json`, import.meta.url), "utf8")) as { body: unknown };
const ctx = { exists: () => false, real: (p: string) => p, findTicket: () => null, runs: {} };
// state_fixture saves the answer itself, not a recorded request
const state = JSON.parse(readFileSync(new URL("../../contract/fixtures/state/unlanded.json", import.meta.url), "utf8")) as unknown;
const shots = process.env.NOT_LANDED_SHOTS ?? "";

/** The page on the recorded state; returns the bodies it posts to queue/land. */
async function open(page: Page): Promise<unknown[]> {
  const posted: unknown[] = [];
  await page.route("**/api/state", (r) => r.fulfill({ json: addLinks("GET /api/state", state, ctx) }));
  await page.route("**/api/tickets", (r) => r.fulfill({ json: [] }));
  await page.route("**/api/queue/land", (r) => {
    posted.push(r.request().postDataJSON());
    return r.fulfill({ json: recorded("queue-land").body });
  });
  await page.goto("/next/");
  return posted;
}

test("Not landed lists the failed and the waiting ticket with their reasons, commits and branches", async ({ page }) => {
  await open(page);
  const list = page.getByTestId("home-not-landed");
  await expect(list.getByRole("heading", { name: "Not landed" })).toBeVisible();
  const rows = list.locator("li[data-key]");
  await expect(rows).toHaveCount(2);
  const failed = list.locator("li[data-key='repo/one#1']");
  // its status line says why, from the hub's outcome
  await expect(failed.locator("[data-outcome='failed']")).toHaveText("failed");
  await expect(failed).toContainText("3 commits on sb/repo-one-001");
  const waiting = list.locator("li[data-key='repo/one#2']");
  await expect(waiting.getByTestId("not-landed-why")).toHaveText("waiting");
  await expect(waiting.getByText("B", { exact: true })).toBeVisible();
  await expect(waiting).toContainText("3 commits on sb/repo-one-002");
  await expect(waiting.getByRole("button", { name: "Land", exact: true })).toBeDisabled();
  // the failed run is listed once, not again under Fell short
  await expect(page.getByTestId("home-list").locator("li[data-key='repo/one#1']")).toHaveCount(1);
  if (shots !== "") {
    for (const [name, width, height] of [["not-landed-1440.png", 1440, 900], ["not-landed-375.png", 375, 812]] as const) {
      await page.setViewportSize({ width, height });
      await list.scrollIntoViewIfNeeded();
      await page.screenshot({ path: join(shots, name) });
    }
  }
});

test("Land on a row calls queue/land for that ticket; Land all calls it with none; the answer is said", async ({ page }) => {
  const posted = await open(page);
  const list = page.getByTestId("home-not-landed");
  await list.locator("li[data-key='repo/one#1']").getByRole("button", { name: "Land", exact: true }).click();
  await expect.poll(() => posted).toEqual([{ keys: ["repo/one#1"] }]);
  await expect(page.getByText(/^Queued to land: .*Left out: repo\/one#3/)).toBeVisible();
  await list.getByRole("button", { name: "Land all" }).click();
  await expect.poll(() => posted).toEqual([{ keys: ["repo/one#1"] }, {}]);
});
