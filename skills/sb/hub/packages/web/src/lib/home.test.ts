/**
 * Home from what the hub really sends: the recorded GET /api/state, /api/nights and /api/history answers, a real run
 * result (run-ticket/done.json, what the runner writes when a ticket ends) and `unlanded` rows from hub_git itself.
 */
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { HistoryPage, NightsAnswer, State, addLinks, type QueueItem } from "@sb-hub/contract";
import { ticketIndex, waitsFor, withCleared } from "./board.ts";
import { homeOf, runSentence } from "./home.ts";

const FIX = join(import.meta.dirname, "../../../contract/fixtures");
const SCRIPTS = join(import.meta.dirname, "../../../../../scripts");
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
    expect(h.needs).toEqual([{ kind: "question", id: "00000001", q: "Which port?", options: ["5173", "5174"], fallback: "5173" }]);
    // the cleared close-off job is housekeeping, the skipped one did not land
    expect(h.landed).toEqual([]);
    expect(h.stuck).toEqual([]);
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
    expect(h.landed.map((i) => i.key)).toEqual(["repo/one#3", "repo/one#2"]);
    expect(h.landed[0]?.media).toEqual(["after.png"]);
    const after = build({ ...done, seen: [`repo/one#3@${String(s.now - 10)}`] });
    expect(after.landed.map((i) => i.key)).toEqual(["repo/one#2"]);
  });

  it("counts the recorded night as the Run head does, and its landed ticket as landed, not as a run that fell short", () => {
    const night = (name: string): unknown => JSON.parse(readFileSync(join(FIX, "night", name), "utf8"));
    const s = State.parse(addLinks("GET /api/state", night("state.json"), ctx));
    const its = NightsAnswer.parse(night("nights.json")).nights;
    const h = homeOf(s, waitsFor(s, [], ticketIndex([], s), new Set()), its);
    expect(h.sentence).toBe(`${its[0]?.name ?? ""} is going: 1 done · 1 landed, need your look.`);
    expect(h.needs.flatMap((n) => (n.kind === "landed" || n.kind === "failed" ? [[n.kind, n.item.key]] : []))).toEqual([["landed", "repo/one#1"]]);
  });

  it("counts finished work stuck on a branch from hub_git's own rows, not what still runs or waits", () => {
    const s = state();
    const scan = [
      { repo: "/fixture/repo", branch: "sb/one-2", tree: null, commits: 2, trailer: null },
      { repo: "/fixture/repo", branch: "sb/one-3", tree: "/t", commits: 1, trailer: null },
      { repo: "/fixture/repo", branch: "sb/old", tree: null, commits: 4, trailer: "repo/old#9" },
    ];
    const rows = unlandedRows(scan, [
      { branch: "sb/one-2", state: "done", key: "repo/one#2" },
      { branch: "sb/one-3", state: "running", key: "repo/one#3" },
    ]);
    const h = build({ ...s, unlanded: rows });
    expect(h.stuck.map((u) => u.branch)).toEqual(["sb/one-2", "sb/old"]);
  });

  it("with no run live and nothing waiting says how the last run ended and is quiet", () => {
    const s = state();
    const idle: State = { ...s, questions: {}, queue: { ...s.queue, night: null, paused: false, items: [] } };
    const h = build(idle);
    const last = nights.find((n) => n.state === "ended");
    expect(h.run).toBe("none");
    expect(h.sentence).toMatch(new RegExp(`^No run is live\\. The last one, ${(last?.name ?? "").replace(/[()]/g, "\\$&")}, ended .+ ago: 1 done\\.$`));
    expect(h.needs).toEqual([]);
    expect(h.quiet).toBe(true);
    // the run records still loading: no claim about the last run
    expect(runSentence(idle, null).sentence).toBe("No run is live.");
  });
});
