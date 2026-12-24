import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import type { QueueItem, Stage, State } from "@sb-hub/contract";
import { crewOf, keysOfMember, reviewerOf, tookPart, workerOf } from "./crew.ts";
import { docks } from "./dock.ts";
import { readLink } from "./link.ts";

const NOW = 1_800_000_000;
const stage = (state: Stage["state"], ago: number, more: Partial<Stage> = {}): Stage => ({ state, at: NOW - ago, try: 1, model: null, agent: null, note: "", ...more });
const item = (key: string, state: QueueItem["state"], more: Record<string, unknown> = {}): QueueItem =>
  ({ key, kind: "ticket", agent: null, state, note: "", commit: null, tries: 0, started: null, ended: null, ...more }) as unknown as QueueItem;
const state = (installed: Record<string, unknown>): State => ({ now: NOW, installed }) as unknown as State;
const claude = { kind: "claude", dir: null, model: null, limited_until: null };

// tried first on work, which fell short, then running on home
const twice = item("p/a#1", "running", {
  runner: "home", model: "opus", tries: 1, started: NOW - 100,
  stages: [
    stage("running", 5000, { agent: "work", model: "sonnet" }),
    stage("queued", 3000, { try: 2, agent: "work", model: "sonnet", note: "try 1 of 3 failed, try 2 on opus: ran past 90 minutes" }),
    stage("running", 100, { try: 2, agent: "home", model: "opus" }),
  ],
});
const REVIEW = "the review runs on codex (Codex, opus): Claude built the work, Codex reviews it";
const judged = item("p/a#2", "done", {
  runner: "work", model: "sonnet", started: NOW - 9000, ended: NOW - 4000,
  stages: [stage("running", 9000, { agent: "work", model: "sonnet" }), stage("landed", 7000, { agent: "work", model: "sonnet" }), stage("review", 6000, { agent: "work", model: "sonnet", note: REVIEW }), stage("done", 4000, { agent: "work", model: "sonnet" })],
});
const waiting = item("p/a#3", "queued");

describe("crewOf", () => {
  const crew = crewOf(state({ work: claude, home: claude, codex: { ...claude, kind: "codex", limited_until: NOW + 600 }, spare: { ...claude, login: "expired" } }), [twice, judged, waiting]);
  const of = (name: string) => crew.find((m) => m.name === name);

  it("puts a ticket two agents tried in both lists: running for one, worked on for the other", () => {
    expect(of("home")?.now.map((w) => w.key)).toEqual(["p/a#1"]);
    expect(of("home")?.did).toEqual([]);
    expect(of("work")?.now).toEqual([]);
    expect(of("work")?.did.map((w) => [w.key, w.model])).toEqual([["p/a#1", "sonnet"], ["p/a#2", "sonnet"]]);
    expect(of("work")?.did[0]?.end).toContain("90 minutes");
  });
  it("reads who reviewed from the hub's note, apart from who built", () => {
    expect(of("codex")?.reviewed.map((i) => i.key)).toEqual(["p/a#2"]);
    expect(of("codex")?.did).toEqual([]);
    const codex = of("codex");
    expect(codex === undefined ? [] : [...keysOfMember(codex)]).toEqual(["p/a#2"]);
  });
  it("lists the busy first, says why one is away, and keeps the ones with no part apart", () => {
    expect(crew[0]?.name).toBe("home");
    expect(of("codex")?.away).toMatch(/^at its limit until /);
    expect(of("spare")?.away).toBe("signed out");
    expect(crew.filter((m) => !tookPart(m)).map((m) => m.name)).toEqual(["spare"]);
  });
  it("names the newest try's agent for a box, and none for a ticket no worker had", () => {
    expect(workerOf(twice, NOW)).toEqual({ name: "home", model: "opus" });
    expect(workerOf(waiting, NOW)).toBeNull();
  });
  it("counts an agent's tries at one ticket on one row", () => {
    const again = item("p/a#4", "failed", { runner: "work", tries: 2, stages: [stage("running", 900, { agent: "work" }), stage("queued", 600, { try: 2, note: "try 1 of 2 failed, try 2 on opus: check failed" }), stage("running", 500, { try: 2, agent: "work" }), stage("failed", 100, { try: 2 })] });
    expect(crewOf(state({ work: claude }), [again])[0]?.did.map((w) => w.tries)).toEqual([2]);
  });
  it("gives every ticket a worker had to an agent, in a night a real hub recorded", () => {
    const s = JSON.parse(readFileSync(join(import.meta.dirname, "../../../contract/fixtures/night/state.json"), "utf8")) as State;
    const all = crewOf(s, s.queue.items);
    const listed = new Set(all.flatMap((m) => [...m.now, ...m.did].map((w) => w.key)));
    const ran = s.queue.items.filter((i) => i.stages?.some((x) => x.state === "running" && x.agent != null));
    expect(ran.length).toBeGreaterThan(0);
    for (const i of ran) expect(listed).toContain(i.key);
  });
});

describe("reviewerOf", () => {
  it("is the one reviewing now, else the last that did, else none", () => {
    expect(reviewerOf(item("p/a#5", "review", { note: "the review runs on agy (Antigravity, neon): x" }))).toBe("agy");
    expect(reviewerOf(judged)).toBe("codex");
    expect(reviewerOf(item("p/a#6", "review", { note: "the review waits for another program than Claude" }))).toBeNull();
  });
});

describe("where an open ticket shows", () => {
  it("is beside the graph on Flow, and a sheet everywhere else", () => {
    expect(docks(readLink("?view=run&t=p%2Fa%231"))).toBe(true);
    expect(docks(readLink("?view=run&map=p%2Fa&t=p%2Fa%231"))).toBe(true);
    for (const l of ["?view=run&rt=running&t=p%2Fa%231", "?view=home&t=p%2Fa%231", "?view=run&map=p%2Fa&mv=table&t=p%2Fa%231", "?view=run&t=p%3A%2Fdemo"]) expect(docks(readLink(l))).toBe(false);
  });
  it("opens the old sessions link on Running", () => {
    expect(readLink("?view=sessions").rt).toBe("running");
  });
});
