import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import type { QueueItem, Stage } from "@sb-hub/contract";
import { problemsOf, type FeedRow } from "./feed.ts";
import { firstOpen, happened, runsOf, waitWords } from "./tries.ts";

/** What the real hub recorded (tests/test_contract_fixtures.py): three tries that failed, then queued again and landed. */
const recorded = (): QueueItem => {
  const raw = JSON.parse(readFileSync(join(import.meta.dirname, "../../../contract/fixtures/state/stages.json"), "utf8")) as { queue: { items: QueueItem[] } };
  const i = raw.queue.items.find((x) => x.stages !== undefined && x.stages.length > 10);
  if (i === undefined) throw new Error("no item with stages recorded");
  return i;
};
const item = (more: Partial<QueueItem>): QueueItem => ({ ...recorded(), stages: undefined, fails: undefined, state: "failed", note: "", tries: 0, started: 100, ended: 400, landed_at: undefined, verdict: undefined, ...more }) as QueueItem;
const stage = (state: Stage["state"], at: number, n: number, note = "", more: Partial<Stage> = {}): Stage => ({ state, at, try: n, model: "sonnet", agent: "main", note, ...more });

describe("what happened to a ticket", () => {
  it("reads the recorded item: its newest run's try, then the three failed ones of the run before", () => {
    const i = recorded();
    const tries = happened(i, null, 1794528100).filter((r) => r.k === "try");
    expect(tries.map((t) => [t.n, t.old, t.failed, t.who.model])).toEqual([[1, false, false, "sonnet"], [3, true, true, "opus"], [2, true, true, "sonnet"], [1, true, true, "sonnet"]]);
    expect(tries.map((t) => t.secs)).toEqual([1, 1, 1, 1]);
    expect(tries[3]?.end).not.toMatch(/try 1 of 3|000000000/);
    expect(tries[3]?.end).not.toBe("");
    expect(runsOf(i.stages ?? []).map((r) => r.length)).toEqual([10, 6]);
  });

  it("counts repeats of one wait on one line, between the tries it stands between", () => {
    const wait = "could not land yet: waits for Unity: a/b#7 is in its Unity stage; it lands when that ends";
    const stages = [
      stage("queued", 100, 1), stage("running", 110, 1), stage("checking", 200, 1), stage("recheck", 210, 1, wait), stage("checking", 230, 1),
      stage("recheck", 240, 1, wait.replace("#7", "#8")), stage("queued", 300, 2, "try 1 of 3 failed, try 2 on opus: ended without a commit"), stage("running", 310, 2, "", { model: "opus", agent: "spare" }),
      stage("failed", 400, 2, "ended without a commit"),
    ];
    const rows = happened(item({ stages, note: "ended without a commit", tries: 2 }), null, 500);
    expect(rows.map((r) => (r.k === "try" ? `try ${String(r.n)} ${String(r.account)} ${String(r.secs)}` : `${r.words} x${String(r.count)} ${String(r.from)}-${String(r.to)}`))).toEqual([
      "try 2 spare 90", "could not land yet: waits for Unity: another ticket is in its Unity stage x2 210-300", "try 1 main 90",
    ]);
    expect(firstOpen(rows)).toBe(rows[0]?.id);
  });

  it("names no wait where there is none", () => {
    for (const note of ["", "frees 3", "try 1 of 3 failed, try 2 on opus: no commit", "judged partly by the Opus review; one more try"]) expect(waitWords({ state: "queued", note })).toBe("");
    expect(waitWords({ state: "running", note: "starting" })).toBe("");
    expect(waitWords({ state: "queued", note: "agy stopped at its usage limit (until 09:20); queued again at the front" })).toBe("agy stopped at its usage limit");
    expect(waitWords({ state: "recheck", note: "review could not run: it ran past 30 minutes; the review runs again at 06:19" })).toBe("review could not run: it ran out of time");
  });

  it("tells an item with no stages from its tries and fails, and one that never started as nothing", () => {
    const fails = [{ model: "sonnet", why: "ended without a commit", commit: null }];
    const rows = happened(item({ state: "running", tries: 1, fails, ended: null }), null, 500);
    expect(rows.map((r) => (r.k === "try" ? [r.n, r.running, r.failed] : []))).toEqual([[2, true, false], [1, false, true]]);
    expect(happened(item({ state: "skipped", started: null, ended: 5 }), null, 500)).toEqual([]);
    expect(happened(null, null, 500)).toEqual([]);
  });
});

describe("only problems", () => {
  it("leaves the failed steps and the last thing the worker said", () => {
    const tool = (name: string, ok: boolean | null): FeedRow => ({ k: "tool", name, arg: "", result: ok === null ? null : { ok, text: "" } });
    const rows: FeedRow[] = [{ k: "say", text: "First." }, tool("Read", true), tool("Bash", false), { k: "say", text: "Last." }, tool("Edit", null), { k: "end", ok: true, text: "done" }];
    expect(problemsOf(rows)).toEqual([rows[2], rows[3]]);
    expect(problemsOf([{ k: "line", text: "a" }, { k: "line", text: "b" }])).toEqual([{ k: "line", text: "b" }]);
  });
});
