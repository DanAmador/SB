import { readFileSync } from "node:fs";
import { join } from "node:path";
import { addLinks, MapRoute, NightsAnswer, State, Tickets, type LinkContext, type QueueItem } from "@sb-hub/contract";
import { describe, expect, it } from "vitest";
import { runRows, ticketIndex, waitsCounts, waitsFor } from "./board.ts";
import { nightStatus, nightWords, runWords } from "./history.ts";
import { ranToday, ranTodayWords } from "./map.ts";
import { headLine, liveState, nightBlocks, nightLine } from "./night.ts";
import { ENDED_KINDS, canQueueAgain, itemStatus, pulses, runStatus, statusLine, tallyStatus, workerHealth, type StatusCounts } from "./status.ts";

const bare: LinkContext = { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} };
/** One live run the hub really ran (tests/test_hub_runner.py ReviewTest): A landed but its review said partly, B done. */
const read = (name: string): unknown => JSON.parse(readFileSync(join(import.meta.dirname, "../../../contract/fixtures/night", name), "utf8"));
const state = State.parse(addLinks("GET /api/state", read("state.json"), bare));
const nights = NightsAnswer.parse(read("nights.json")).nights;
const map = MapRoute.parse(addLinks("GET /api/map", read("map.json"), bare));
const tickets = Tickets.parse(addLinks("GET /api/tickets", read("tickets.json"), bare));
const ix = ticketIndex(tickets, state);

const ended = (c: Readonly<Partial<StatusCounts>>): string => statusLine(c, ENDED_KINDS);

describe("one recorded night reads the same on every part of the page", () => {
  it("is the hub's own answer: a live run with a landed ticket whose review said partly", () => {
    const a = state.queue.items.find((i) => i.key === "repo/one#1");
    expect([a?.state, a?.verdict, (a?.landed_at ?? 0) > 0]).toEqual(["failed", "partly", true]);
    expect(nights[0]?.state).toBe("live");
  });

  it("gives the Run head, the night list, History, the map head and Waits the same numbers", () => {
    const want = "1 done · 1 landed, need your look";
    // the Run head and the night list (Run's Maps tab) read the live run's items
    const head = headLine(liveState(state).queue.items);
    const list = nightLine(nightBlocks(liveState(state), ix, undefined, true));
    // History's row and the Run head's 'Last run' read the hub's counts of the run
    const night = nights[0];
    if (night === undefined) throw new Error("no run recorded");
    const history = nightWords(night.counts);
    expect(runWords(night, state)).toBe(history); // the live run's line in History is the Run head's own
    const [first] = state.queue.items;
    if (first === undefined) throw new Error("no item recorded");
    const busy = { ...state, queue: { ...state.queue, items: [...state.queue.items, { ...first, key: "repo/one#9", state: "running" as const }] } };
    expect(runWords(night, busy)).toBe(headLine(busy.queue.items)); // and it names what still runs
    // the map head reads each ticket's last run from /api/map
    const today = ranToday(map.tickets, state.now);
    // Waits reads the queue's ended runs not yet looked at
    const waits = waitsCounts(waitsFor(state, tickets, ix, new Set()));
    expect([head, list, history, today === null ? "" : ranTodayWords(today), ended(waits)]).toEqual([want, want, want, `Ran today: ${want}.`, want]);
    // and the numbers themselves, kind by kind
    const counts = [tallyStatus(state.queue.items), nightStatus(night.counts), today ?? {}, waits];
    for (const k of ENDED_KINDS) expect(new Set(counts.map((c) => (c as Partial<StatusCounts>)[k] ?? 0)).size, k).toBe(1);
  });

  it("never offers to run the landed ticket again; its main button is Finish it", () => {
    const a = state.queue.items.find((i) => i.key === "repo/one#1");
    if (a === undefined) throw new Error("no landed item");
    expect(itemStatus(a)).toEqual({ kind: "landed", words: "landed, needs your look", tone: "warn", action: "finish it" });
    expect(canQueueAgain(a)).toBe(false);
  });
});

const item = (state: QueueItem["state"], more: Partial<QueueItem> = {}): QueueItem =>
  ({ key: "m/a#1", kind: "ticket", agent: null, state, note: "", commit: null, tries: 0, started: 0, ended: 0, links: { ticket: null, map: null, board: null, report: null, log: null }, ...more }) as QueueItem;

describe("the one status function", () => {
  it("names each state once, with its colour and main button", () => {
    const rows = (["done", "queued", "running", "asks", "checking", "landing", "landed", "review", "recheck", "unclean", "handed", "skipped", "failed"] as const).map((s) => {
      const st = itemStatus(item(s));
      return [s, st.words, st.tone, st.action];
    });
    expect(rows).toEqual([
      ["done", "done", "ok", "none"],
      ["queued", "next", "muted", "none"],
      ["running", "running", "brand", "none"],
      ["asks", "waits for your answer", "warn", "none"],
      ["checking", "in checks", "brand", "none"],
      ["landing", "in checks", "brand", "none"],
      ["landed", "in checks", "brand", "none"],
      ["review", "in checks", "brand", "none"],
      ["recheck", "finished, waiting for checks", "warn", "none"],
      ["unclean", "finished, waiting for checks", "warn", "none"],
      ["handed", "finished, waiting for checks", "warn", "none"],
      ["skipped", "stopped", "warn", "queue it"],
      ["failed", "fell short", "bad", "queue it"],
    ]);
    expect(itemStatus(item("failed", { landed_at: 5 })).action).toBe("good enough");
  });

  it("leads with Finish it where there is something to finish, and never on a conflict or a run nobody could judge", () => {
    const act = (more: Partial<QueueItem>): string => itemStatus(item("failed", { tree: "/t", commit: "abc", ...more })).action;
    expect(act({ landed_at: 5, verdict: "partly" })).toBe("finish it");
    expect(act({ landed_at: 5, verdict: "not met" })).toBe("finish it");
    expect(act({ note: "check failed: pnpm test\nIt waits for you after 3 tries, the most it gets. Every try:\ntry 1 (sonnet): could not land: its commits conflict with main" })).toBe("finish it");
    expect(act({ tree: null, note: "check failed: pnpm test" })).toBe("finish it"); // its commit is in the checkout
    expect(act({ note: "could not land: its commits conflict with main in a.ts" })).toBe("land again");
    expect(act({ note: "check failed: x", unreviewed: "no agent" })).toBe("land again");
    expect(act({ commit: null, note: "no commit after abc" })).toBe("queue it");
  });

  it("offers Queue it only for a ticket that never ran or ended without landed work", () => {
    expect([null, item("failed"), item("skipped"), item("failed", { landed_at: 5 }), item("done"), item("running"), item("recheck"), item("queued")].map(canQueueAgain)).toEqual([true, true, true, false, false, false, false, false]);
  });
});

describe("a run as /api/runs tells it", () => {
  it("reads as its queue item does: landed work never as fell short", () => {
    expect([{ outcome: "failed", landed_at: 5 }, { outcome: "failed" }, { outcome: "failed", landed_at: null }, { outcome: "done", landed_at: 5 }, { outcome: "skipped" }, { outcome: "unknown" }].map((r) => runStatus(r as Parameters<typeof runStatus>[0]).kind)).toEqual(["landed", "short", "short", "done", "stopped", "unknown"]);
  });
});

describe("the one worker-health function", () => {
  it("says stuck when the hub read it off the trail, and does not pulse; finished and blocked win", () => {
    const stuck = { why: "the same command failed 4 times", since: 90 };
    expect(workerHealth({ state: "working", at: 100, stuck }, 0, 110)).toBe("stuck");
    expect(pulses("stuck")).toBe(false);
    expect(workerHealth({ state: "done", at: 100, stuck }, 0, 110)).toBe("finished");
    expect(workerHealth({ state: "blocked", at: 100, stuck }, 0, 110)).toBe("blocked");
  });

  it("reads a finished worker as finished, never with the running dot", () => {
    expect(workerHealth({ state: "done", at: 100 }, 0, 110)).toBe("finished");
    expect(pulses(workerHealth({ state: "done", at: 100 }, 0, 110))).toBe(false);
    expect(pulses(workerHealth({ state: "working", at: 100 }, 0, 110))).toBe(true);
    expect([workerHealth({ state: "working", at: 0 }, 0, 400), workerHealth({ state: "needs you", at: 100 }, 0, 110), workerHealth(null, 100, 110)]).toEqual(["silent", "blocked", "running"]);
  });

  it("gives a running item whose worker said done the finished tone on the Run page", () => {
    const s = { ...state, queue: { ...state.queue, items: [item("running", { key: "repo/one#1", started: state.now - 60 })] }, agents: { "repo/one#1": { agent: "repo/one#1", state: "done", at: state.now - 5, role: "worker", parent: "queue" } } } as typeof state;
    expect(runRows(s, ix).map((r) => r.tone)).toEqual(["finished"]);
  });
});
