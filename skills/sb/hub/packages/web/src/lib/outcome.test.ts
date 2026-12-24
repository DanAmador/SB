/**
 * Ticket 056: each outcome of the contract reads with its own words, leads with its own next step, and only the ones
 * the owner can act on wait for them, grouped by it. Items come from the hub's own outcome rule (hub_outcomes.stamp).
 */
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { Outcome, State, addLinks, type QueueItem } from "@sb-hub/contract";
import { describe, expect, it } from "vitest";
import { plainReason, ticketIndex, waitsFor } from "./board.ts";
import { byOutcome, homeOf } from "./home.ts";
import { OUTCOMES, canQueueAgain, itemStatus } from "./status.ts";

const FIX = join(import.meta.dirname, "../../../contract/fixtures/state.json");
const SCRIPTS = join(import.meta.dirname, "../../../../../scripts");
const file = JSON.parse(readFileSync(FIX, "utf8")) as { route: "GET /api/state"; body: unknown };
const base = State.parse(addLinks(file.route, file.body, { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} }));
const [seed] = base.queue.items;
if (seed === undefined) throw new Error("no item recorded");

/** One finished item per outcome, as the runner leaves it: the hub's rule names each one. */
const ENDS: Readonly<Record<Outcome, Partial<QueueItem>>> = {
  done: { state: "done", commit: "abc1234" },
  unproven: { state: "done", commit: "abc1234", look: { lines: ["the sound was not played"], note: null } },
  already_done: { state: "done", commit: "abc1234", checked: "commit and checks all good; an earlier try's commit carries the trailer" },
  needs_you: { state: "failed", note: "needs you: plug in the headset" },
  partly: { state: "failed", commit: "abc1234", landed_at: 5, verdict: "partly", note: "judged partly: no icon" },
  not_met: { state: "failed", commit: "abc1234", landed_at: 5, verdict: "not met", note: "judged not met: nothing shows" },
  failed: { state: "failed", commit: "abc1234", note: "check failed: python3 x.py" },
  no_commit: { state: "failed", note: "no commit after 1234abc" },
  timeout: { state: "failed", note: "ran past 90 minutes" },
  broken_checkout: { state: "failed", commit: "abc1234", tree: "/tmp/t", note: "could not land: the folder is dirty" },
  no_check: { state: "failed", commit: "abc1234", note: "the hub could not check it: no editor" },
  interrupted: { state: "failed", note: "the hub restarted" },
  not_run: { state: "skipped", note: "no longer wanted" },
};
const code = "import json,sys,hub_outcomes\nitems=json.loads(sys.argv[1])\nfor i in items: hub_outcomes.stamp(i)\nprint(json.dumps(items))";
const made = Object.entries(ENDS).map(([want, more], n) => ({ ...seed, outcome: undefined, look: undefined, checked: null, landed_at: undefined, verdict: undefined, tree: undefined, commit: null, note: "", ...more, key: `r/a#${String(n + 1)}`, kind: "ticket" as const, title: want, ended: base.now - 60 - n }));
const items = JSON.parse(execFileSync("python3", ["-c", code, JSON.stringify(made)], { cwd: SCRIPTS, encoding: "utf8" })) as QueueItem[];
const by = (o: Outcome): QueueItem => {
  const i = items.find((x) => x.title === o);
  if (i === undefined) throw new Error(o);
  return i;
};

describe("each outcome", () => {
  it("is what the hub names it", () => {
    expect(items.map((i) => i.outcome)).toEqual(Outcome.options.map((o) => by(o).outcome));
    for (const o of Outcome.options) expect(by(o).outcome, o).toBe(o);
  });

  it("has its own words and next step, and offers Run again only for a run that left no finished work", () => {
    expect(Outcome.options.map((o) => [o, itemStatus(by(o)).words, itemStatus(by(o)).action, canQueueAgain(by(o))])).toEqual([
      ["done", "done", "none", false],
      ["unproven", "done, not proven", "mark finished", false],
      ["already_done", "already done", "mark finished", false],
      ["needs_you", "needs you", "answer", false],
      ["partly", "landed, partly met", "finish it", false],
      ["not_met", "landed, not met", "finish it", false],
      ["failed", "failed", "finish it", true],
      ["no_commit", "failed, no commit", "queue it", true],
      ["timeout", "failed, out of time", "queue it", true],
      ["broken_checkout", "checkout broken", "land again", false],
      ["no_check", "check could not run", "recheck", false],
      ["interrupted", "interrupted", "queue it", true],
      ["not_run", "not run", "queue it", true],
    ]);
  });

  it("waits for the owner only where they can act, a group per outcome on Home", () => {
    const state: State = { ...base, seen: [], questions: {}, queue: { ...base.queue, items, cleared: [] } };
    const w = waitsFor(state, [], ticketIndex([], state), new Set());
    const waiting = Outcome.options.filter((o) => OUTCOMES[o].waits);
    expect(w.failed.map((i) => i.outcome).sort()).toEqual([...waiting].sort());
    expect(w.count).toBe(waiting.length);
    const h = homeOf(state, w, []);
    // a failed run with its commit still on its branch is under Not landed; the rest are grouped by outcome
    expect(byOutcome(h.fellShort).map((g) => g.title)).toEqual(["Needs you", "Partly met", "Not met", "Failed", "Failed, no commit", "Failed, out of time"]);
    expect(h.notLanded.map((r) => r.run?.item.outcome)).toEqual(["broken_checkout"]);
    expect(h.look).toBe(0);
  });

  it("keeps a check that could not run waiting once the hub has given up rechecking it", () => {
    const gaveUp = { ...by("no_check"), note: "review could not run: no review file; rechecked 6 times, it waits for you: press Recheck to try again" };
    const state: State = { ...base, seen: [], questions: {}, queue: { ...base.queue, items: [gaveUp], cleared: [] } };
    expect(waitsFor(state, [], ticketIndex([], state), new Set()).failed.map((i) => i.outcome)).toEqual(["no_check"]);
    expect(plainReason({ ...gaveUp, landed_at: 5 })).toMatch(/^review could not run/);
  });
});
