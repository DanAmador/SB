/**
 * Home from what the hub really sends: the recorded GET /api/state, /api/nights and /api/history answers, a real run
 * result (run-ticket/done.json, what the runner writes when a ticket ends) and `unlanded` rows from hub_git itself.
 */
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { HistoryPage, NightsAnswer, State, addLinks, type QueueItem } from "@sb-hub/contract";
import { foldBehind, ticketIndex, waitsFor, withCleared } from "./board.ts";
import { byOutcome, homeOf, runSentence, type Home } from "./home.ts";

const FIX = join(import.meta.dirname, "../../../contract/fixtures");
const SCRIPTS = join(import.meta.dirname, "../../../../../scripts");
const TESTS = join(import.meta.dirname, "../../../../../../../tests");
const keys = (rows: Home["landed"]): string[] => rows.map((r) => r.item.key);
const ctx = { exists: () => false, real: (p: string) => p, findTicket: () => null, runs: {} };
const raw = (name: string): { route: string; body: unknown } => JSON.parse(readFileSync(join(FIX, name), "utf8")) as { route: string; body: unknown };
const real = (name: string): unknown => {
  const f = raw(name);
  return addLinks(f.route as "GET /api/state", f.body, ctx);
};

const state = (): State => State.parse(real("state.json"));
const nights = NightsAnswer.parse(real("nights.json")).nights;
const cleared = HistoryPage.parse(real("history.json")).items;

function build(s: State): ReturnType<typeof homeOf> {
  const ix = ticketIndex([], s);
  return homeOf(s, waitsFor(s, [], ix, new Set(s.seen)), nights);
}

/** What hub_git.unlanded_rows makes of these branches and items: called, not copied. */
function unlandedRows(scan: object[], items: object[]): State["unlanded"] {
  const code = "import json,sys,hub_git; a=json.loads(sys.argv[1]); print(json.dumps(hub_git.unlanded_rows(a['scan'], a['items'])))";
  return JSON.parse(execFileSync("python3", ["-c", code, JSON.stringify({ scan, items })], { cwd: SCRIPTS, encoding: "utf8" })) as State["unlanded"];
}

describe("Home from the hub's recorded state", () => {
  it("says the live run is paused, lists the open question, and nothing landed or stuck", () => {
    const s = withCleared(state(), cleared);
    const h = build(s);
    const live = nights.find((n) => n.id === s.queue.night);
    expect(live?.name).toBeTruthy();
    expect(h.run).toBe("paused");
    expect(h.sentence).toBe(`${live?.name ?? ""} is paused, so nothing new starts: 6 next.`);
    // the open question needs you; the one answered a while ago does not
    expect(h.questions.filter(([, q]) => q.answer === null).map(([id, q]) => [id, q.q])).toEqual([["00000001", "Which port?"]]);
    expect([...h.unlanded, ...h.short]).toEqual([]);
    // the cleared close-off job is housekeeping, the skipped one did not land
    expect(h.landed).toEqual([]);
    expect(h.notLanded).toEqual([]);
    expect(h.quiet).toBe(false);
  });

  it("lists a ticket that ended done with its pictures, newest first, and drops it once seen", () => {
    const s = state();
    const res = JSON.parse(readFileSync(join(FIX, "run-ticket/done.json"), "utf8")) as { commit: string; media: string[]; state: string };
    expect(res.state).toBe("done");
    // what the hub does when the runner's result comes in: the item ends with the run's commit and pictures
    const end = (key: string, ended: number): QueueItem => {
      const was = s.queue.items.find((i) => i.key === key);
      if (was === undefined) throw new Error(`state.json has no ${key}`);
      return { ...was, state: "done", commit: res.commit, media: res.media, ended };
    };
    const one = end("repo/one#2", s.now - 60);
    const two = end("repo/one#3", s.now - 10);
    const done = { ...s, queue: { ...s.queue, items: [...s.queue.items.filter((i) => i.key !== one.key && i.key !== two.key), one, two] } };
    const h = build(done);
    expect(keys(h.landed)).toEqual(["repo/one#3", "repo/one#2"]);
    expect(h.look).toBe(0);
    expect(h.landed[0]?.item.media).toEqual(["after.png"]);
    const after = build({ ...done, seen: [`repo/one#3@${String(s.now - 10)}`] });
    expect(keys(after.landed)).toEqual(["repo/one#2"]);
  });

  it("counts the recorded night as the Run head does, and its landed ticket as landed, not as a run that fell short", () => {
    const night = (name: string): unknown => JSON.parse(readFileSync(join(FIX, "night", name), "utf8"));
    const s = State.parse(addLinks("GET /api/state", night("state.json"), ctx));
    const its = NightsAnswer.parse(night("nights.json")).nights;
    const h = homeOf(s, waitsFor(s, [], ticketIndex([], s), new Set()), its);
    expect(h.sentence).toBe(`${its[0]?.name ?? ""} is going: 1 done · 1 landed, need your look.`);
    // the review judged it partly met, so it waits under that outcome, not folded under Landed (ticket 056)
    expect(byOutcome(h.fellShort).map((g) => [g.title, keys(g.rows)])).toEqual([["Partly met", ["repo/one#1"]]]);
    expect([h.look, keys(h.landed).includes("repo/one#1")]).toEqual([0, false]);
  });

  it("lists each ticket with work on a branch once, from hub_git's own rows, newest first, not what a worker is on", () => {
    const s = state();
    const scan = [
      { repo: "/fixture/repo", branch: "sb/one-2", tree: null, commits: 2, trailer: null },
      { repo: "/fixture/repo", branch: "sb/one-3", tree: "/t", commits: 1, trailer: null },
      { repo: "/fixture/repo", branch: "sb/old", tree: null, commits: 4, trailer: "repo/old/009" },
      { repo: "/fixture/repo", branch: "sb/old-2", tree: null, commits: 1, trailer: "repo/old/009" },
      { repo: "/fixture/repo", branch: "sb/nobody", tree: null, commits: 1, trailer: null },
      { repo: "/fixture/repo", branch: "sb/one-4", tree: "/t", commits: 1, trailer: null },
    ];
    const rows = unlandedRows(scan, [
      { branch: "sb/one-2", state: "done", key: "repo/one#2" },
      { branch: "sb/one-3", state: "running", key: "repo/one#3" },
      { branch: "sb/one-4", state: "recheck", key: "repo/one#4" },
    ]);
    const h = build({ ...s, unlanded: rows });
    expect(h.notLanded.map((r) => [r.key, r.reason, r.commits, r.canLand])).toEqual([
      // no run of these is known here: the higher number is the newer ticket
      ["repo/old#9", "no queue item", 5, true],
      ["repo/one#4", "waiting", 1, false],
      ["repo/one#2", "done, but not on the session branch", 2, true],
      [null, "no queue item", 1, false],
    ]);
    // a project picked lists its own alone
    const one = homeOf({ ...s, unlanded: rows }, waitsFor(s, [], ticketIndex([], s), new Set()), nights, { project: "other", map: "" });
    expect(one.notLanded).toEqual([]);
  });

  it("puts the ticket whose run moved last first, in the hub's recorded state of a failed and a waiting one", () => {
    const s = State.parse(addLinks("GET /api/state", JSON.parse(readFileSync(join(FIX, "state/unlanded.json"), "utf8")), ctx));
    const h = build(s);
    expect(h.notLanded.map((r) => [r.key, r.reason, r.commits, r.canLand, r.run?.item.key ?? null])).toEqual([
      ["repo/one#2", "waiting", 3, false, null],
      ["repo/one#1", "failed", 3, true, "repo/one#1"],
    ]);
    expect(h.fellShort).toEqual([]);
    expect(h.quiet).toBe(false);
    const later: State = { ...s, queue: { ...s.queue, items: s.queue.items.map((i) => (i.key === "repo/one#1" ? { ...i, ended: (i.ended ?? 0) + 60 } : i)) } };
    expect(build(later).notLanded.map((r) => r.key)).toEqual(["repo/one#1", "repo/one#2"]);
  });

  it("with no run live and nothing waiting says how the last run ended and is quiet", () => {
    const s = state();
    const idle: State = { ...s, questions: {}, queue: { ...s.queue, night: null, paused: false, items: [] } };
    const h = build(idle);
    const last = nights.find((n) => n.state === "ended");
    expect(h.run).toBe("none");
    expect(h.sentence).toMatch(new RegExp(`^No run is live\\. The last one, ${(last?.name ?? "").replace(/[()]/g, "\\$&")}, ended .+ ago: 1 done\\.$`));
    expect(h.runs).toEqual([]);
    expect(h.quiet).toBe(true);
    // with a project picked the page sees only a part of it all, so it never claims that nothing waits
    expect(homeOf(idle, waitsFor(idle, [], ticketIndex([], idle), new Set()), nights, { project: "repo", map: "" }).quiet).toBe(false);
    // the run records still loading: no claim about the last run
    expect(runSentence(idle, null).sentence).toBe("No run is live.");
  });

  it("folds the tickets the hub itself stopped behind a failed one under it, and counts them once", () => {
    // the hub's own words: a queued map whose first ticket fails (tests/test_hub_queue.py, WholeMapsTest)
    const code = [
      "import json, test_hub_queue as q",
      "t = q.WholeMapsTest('setUp'); t.setUp()",
      "t.h.queue_map('r/a', t.v()); t.sup._start(); t.land('r/a#1', 'failed'); t.sup._start()",
      "print(json.dumps(t.h.state()['queue']['items'])); t.doCleanups()",
    ].join("\n");
    const out = execFileSync("python3", ["-c", code], { cwd: TESTS, encoding: "utf8", env: { ...process.env, PATH: `/opt/homebrew/bin:${process.env.PATH ?? ""}` } });
    const items = JSON.parse(out.trim().split("\n").at(-1) ?? "[]") as QueueItem[];
    expect(items.map((i) => [i.key, i.state])).toEqual([["r/a#1", "failed"], ["r/a#2", "skipped"], ["r/a#3", "skipped"]]);
    const s = state();
    const failed: State = { ...s, questions: {}, queue: { ...s.queue, items } };
    const w = waitsFor(failed, [], ticketIndex([], failed), new Set());
    const h = homeOf(failed, w, nights);
    expect(h.short.map((r) => [r.item.key, r.behind.map((b) => b.key).sort()])).toEqual([["r/a#1", ["r/a#2", "r/a#3"]]]);
    expect(w.count).toBe(1);
    expect(h.runs).toHaveLength(3);
    // its commit kept and not on main: finished but not landed, the fold with it
    const kept: State = { ...failed, queue: { ...failed.queue, items: items.map((i) => (i.key === "r/a#1" ? { ...i, commit: "89abcdef01234567", tree: "/t" } : i)) } };
    const k = homeOf(kept, waitsFor(kept, [], ticketIndex([], kept), new Set()), nights);
    expect([keys(k.unlanded), keys(k.short)]).toEqual([["r/a#1"], []]);
    // the failed one looked at and gone: the tickets behind it keep rows of their own
    expect(foldBehind(items.filter((i) => i.key !== "r/a#1")).map((r) => r.item.key)).toEqual(["r/a#2", "r/a#3"]);
  }, 60_000); // it starts a real hub in python: ~3 s alone, past the 5 s default while check.py runs every suite at once
});
