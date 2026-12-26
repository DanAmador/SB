import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import type { MapRoute, QueueItem, State } from "@sb-hub/contract";
import { workedMinutes } from "./work.ts";

const read = (name: string): unknown => (JSON.parse(readFileSync(join(import.meta.dirname, "../../../contract/fixtures", name), "utf8")) as { body: unknown }).body;

// what a real hub answered (tests/test_contract_fixtures.py): the rows of repo/one, and the queue item of its ticket 2
const rows = (read("map.json") as MapRoute).tickets;
const noted = rows.find((t) => t.num === 2);
const bare = rows.find((t) => t.num === 3);
const found = (read("state.json") as State).queue.items.find((i) => i.key === "repo/one#2");
if (found?.kind !== "ticket") throw new Error("state.json has no ticket repo/one#2");
type Ticket = Extract<QueueItem, { kind: "ticket" }>;
const queued: Ticket = found;
const NOW = 1_794_528_600;
const spend = { run_minutes: 7, check_minutes: 3, tries: 1, model: "sonnet", account: "main" };
const running: Ticket = { ...queued, state: "running", started: NOW - 600 };

describe("the minutes worked on a queue item", () => {
  it("adds the note's, what is not on the note yet and the try that runs now", () => {
    expect(noted?.run_minutes).toBe(12.5);
    expect(workedMinutes(noted, queued, NOW)).toBe(12.5);
    expect(workedMinutes(noted, { ...queued, spend }, NOW)).toBe(19.5);
    expect(workedMinutes(noted, running, NOW)).toBe(22.5);
    expect(workedMinutes(noted, { ...running, spend }, NOW)).toBe(29.5);
    expect(workedMinutes(bare, { ...running, spend }, NOW)).toBe(17);
    expect(workedMinutes(undefined, running, NOW)).toBe(10);
  });

  it("counts a try while the hub checks and lands it, and none once it is in spend", () => {
    for (const state of ["checking", "landing"] as const) expect(workedMinutes(noted, { ...running, state }, NOW)).toBe(22.5);
    // an ended item keeps its start: its try is in spend, or already on the note
    for (const state of ["done", "failed", "landed", "review", "queued"] as const) expect(workedMinutes(noted, { ...running, state, spend }, NOW)).toBe(19.5);
  });

  it("counts no running try while only the checks run again, on the old start", () => {
    const check = { id: "a1", recheck: true };
    for (const state of ["checking", "landing"] as const) {
      expect(workedMinutes(noted, { ...running, state, check, spend }, NOW)).toBe(19.5); // the try is still in spend
      expect(workedMinutes(noted, { ...running, state, check }, NOW)).toBe(12.5); // the try is on the note
    }
    expect(workedMinutes(noted, { ...running, check }, NOW)).toBe(22.5); // a new worker after that recheck
    expect(workedMinutes(noted, { ...running, state: "checking", check: { id: "a2", recheck: false } }, NOW)).toBe(22.5);
  });

  it("gives null, never 0, when none is known", () => {
    expect(bare?.run_minutes).toBeNull();
    expect(workedMinutes(bare, queued, NOW)).toBeNull();
    expect(workedMinutes(bare, undefined, NOW)).toBeNull();
    expect(workedMinutes(undefined, null, NOW)).toBeNull();
    expect(workedMinutes({}, queued, NOW)).toBeNull(); // an older sbmap leaves the field out
    expect(workedMinutes({ run_minutes: 0 }, { ...running, started: NOW }, NOW)).toBeNull();
    expect(workedMinutes(bare, { ...running, started: NOW + 5 }, NOW)).toBeNull(); // the hub's clock a little ahead
  });
});
