import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { addLinks, MapRoute, State, Tickets, type QueueItem } from "@sb-hub/contract";
import { EVERYTHING } from "./board.ts";
import { mapCardGraph, nearCards, CARD_H } from "./mapCards.ts";
import { infoOf, type NightInput, type TicketInfo } from "./nightGraph.ts";
import { liveItems } from "./night.ts";

const recorded = (name: string): unknown => (JSON.parse(readFileSync(join(import.meta.dirname, "../../../contract/fixtures", name), "utf8")) as { body: unknown }).body;

/** The answer as the page gets it: the server adds each row's links to what the hub said. */
const served = (route: "GET /api/state" | "GET /api/map" | "GET /api/tickets", name: string): unknown => addLinks(route, recorded(name), { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} });

describe("the cards of the recorded run (contract/fixtures: state.json, map.json, tickets.json)", () => {
  const state = State.parse(served("GET /api/state", "state.json"));
  const map = MapRoute.parse(served("GET /api/map", "map.json"));
  const rows = Tickets.parse(served("GET /api/tickets", "tickets.json"));
  const items = liveItems(state.queue, state);
  const mapOf = (key: string): string => key.replace(/#\d+$/, "");
  const run = (route: MapRoute) => mapCardGraph({ items, maps: state.queue.maps ?? [], info: infoOf([route], rows), scope: EVERYTHING });
  /** Each pair of maps the run's tickets wait across, read from the routes alone. */
  const waits = (route: MapRoute): string[] => {
    const inRun = new Set(items.map((i) => i.key));
    return [...new Set(route.tickets.flatMap((t) => t.blocked_by.filter((b) => b.map !== route.map && inRun.has(`${b.map}#${String(b.num)}`) && inRun.has(`${route.map}#${String(t.num)}`)).map((b) => `${b.map}>${route.map}`)))];
  };

  it("one card per map, its counts equal to the queue's; the jobs have their own", () => {
    const g = run(map);
    const tickets = items.filter((i) => i.kind === "ticket");
    const maps = [...new Set(tickets.map((i) => mapOf(i.key)))].sort();
    expect(maps).toEqual(["repo/one", "repo/two"]);
    expect(g.cards.filter((c) => c.map !== "").map((c) => c.map).sort()).toEqual(maps);
    for (const c of g.cards.filter((o) => o.map !== "")) {
      const its = tickets.filter((i) => mapOf(i.key) === c.map);
      expect([c.total, c.done, c.active]).toEqual([its.length, its.filter((i) => i.state === "done").length, its.filter((i) => i.state === "running").length]);
      expect(c.bars.flat().map((b) => b.key).sort()).toEqual(its.map((i) => i.key).sort());
    }
    expect(g.cards.find((c) => c.map === "repo/one")).toMatchObject({ name: "One", title: map.title });
    expect(g.cards.filter((c) => c.map === "").reduce((n, c) => n + c.total, 0)).toBe(items.length - tickets.length);
  });

  it("an arrow for each pair of maps whose tickets wait for each other, and none where none does", () => {
    expect(waits(map)).toEqual([]);
    expect(run(map).edges).toEqual([]);
    // the recording has no blocker in another map: its own ticket 3 given one, as the hub words it
    const crossed = MapRoute.parse({ ...map, tickets: map.tickets.map((t) => (t.num === 3 ? { ...t, blocked_by: [{ map: "repo/two", num: 5, title: "F", status: "open" }] } : t)) });
    expect(waits(crossed)).toEqual(["repo/two>repo/one"]);
    expect(run(crossed).edges.map((e) => [e.id, e.both, e.holds])).toEqual([["repo/two>repo/one", false, true]]);
  });
});

const item = (key: string, state: QueueItem["state"] = "queued"): QueueItem =>
  ({ key, kind: "ticket", agent: null, state, note: "", commit: null, tries: 0, started: null, ended: null, links: { ticket: null, map: null, board: null, report: null, log: null } });
/** A run told by what each ticket waits for. */
const run = (after: Readonly<Record<string, readonly string[]>>, more: Partial<NightInput> = {}, states: Readonly<Record<string, QueueItem["state"]>> = {}) => {
  const keys = Object.keys(after);
  const tickets = new Map(keys.map((k): [string, TicketInfo] => [k, { title: k, after: after[k] ?? [] }]));
  return mapCardGraph({ items: keys.map((k) => item(k, states[k])), maps: [], info: { tickets, maps: new Map() }, scope: EVERYTHING, ...more });
};

describe("mapCardGraph", () => {
  const both = { "p/a#1": [], "p/b#1": ["p/a#1"], "p/b#2": ["p/a#1"], "p/a#2": ["p/b#1"], "p/c#1": ["p/b#2"], "p/lone-map#1": [], "q/z#1": ["p/c#1"] };

  it("two maps that wait for each other get one arrow with two heads, the way most tickets wait", () => {
    expect(run(both).edges.map((e) => [e.id, e.both, e.across])).toEqual([["p/a>p/b", true, false], ["p/b>p/c", false, false], ["p/c>q/z", false, true]]);
  });

  it("a map with no link stands below the rest, in its own project's frame", () => {
    const g = run(both);
    const lone = g.cards.find((c) => c.id === "p/lone-map");
    const rest = g.cards.filter((c) => c.project === "p" && c.id !== "p/lone-map");
    expect(lone).toMatchObject({ alone: true, name: "Lone map" });
    expect(rest.map((c) => c.alone)).toEqual([false, false, false]);
    for (const c of rest) expect(lone?.y).toBeGreaterThan(c.y + CARD_H);
    expect(g.columns.map((c) => [c.project, c.ids.length])).toEqual([["p", 4], ["q", 1]]);
    expect(g.notes.map((n) => n.id)).toEqual(["apart:p"]);
  });

  it("no two cards overlap, and each arrow ends on its card's top", () => {
    const g = run(both);
    for (const a of g.cards) for (const b of g.cards) if (a !== b) expect(Math.abs(a.x - b.x) >= 240 || Math.abs(a.y - b.y) >= CARD_H).toBe(true);
    for (const e of g.edges.filter((o) => o.points !== null)) expect(e.points?.at(-1)?.y).toBe(g.cards.find((c) => c.id === e.to)?.y);
  });

  it("leaves out an arrow a longer way already says, but never one that closes a loop of maps or has two heads", () => {
    const line = { "p/a#1": [], "p/b#1": ["p/a#1"], "p/c#1": ["p/b#1", "p/a#1"] };
    expect(run(line).edges.map((e) => e.id)).toEqual(["p/a>p/b", "p/b>p/c"]);
    // a waits for c again: the loop's own arrow shows
    expect(run({ ...line, "p/a#2": ["p/c#1"], "p/b#2": ["p/a#1"], "p/c#2": ["p/b#1"] }).edges.map((e) => [e.id, e.both, e.points !== null])).toEqual([["p/a>p/b", false, true], ["p/b>p/c", false, true], ["p/c>p/a", true, false]]);
    expect(run({ "p/a#1": [], "p/b#1": ["p/a#1"], "p/b#2": ["p/a#1"], "p/c#1": ["p/b#1"], "p/c#2": ["p/b#1"], "p/a#2": ["p/c#1"] }).edges.map((e) => [e.id, e.both])).toEqual([["p/a>p/b", false], ["p/b>p/c", false], ["p/c>p/a", false]]);
  });

  it("a card's bars go step by step, left to right as the steps stand, and its counts tell what is done and at work", () => {
    const g = run({ "p/a#1": [], "p/a#2": ["p/a#1"], "p/a#3": ["p/a#1"], "p/a#4": ["p/a#3"] }, {}, { "p/a#1": "done", "p/a#2": "review", "p/a#3": "running" });
    expect(g.cards[0]?.bars.map((s) => s.map((b) => b.key))).toEqual([["p/a#1"], ["p/a#3", "p/a#2"], ["p/a#4"]]);
    expect(g.cards[0]).toMatchObject({ done: 1, active: 2, total: 4 });
  });

  it("an arrow stops holding once what it waits for is done; nothing moves", () => {
    const [a, b] = [run(both), run(both, {}, { "p/b#2": "done" })];
    expect(b.edges.find((e) => e.id === "p/b>p/c")?.holds).toBe(false);
    expect(b.cards.map((c) => [c.id, c.x, c.y])).toEqual(a.cards.map((c) => [c.id, c.x, c.y]));
  });

  it("drops a hidden map with its arrows; its chip stays", () => {
    const g = run(both, { hidden: new Set(["p/b"]) });
    expect(g.cards.map((c) => c.id)).not.toContain("p/b");
    expect(g.edges.map((e) => e.id)).toEqual(["p/c>q/z"]);
    expect(g.frames.find((f) => f.map === "p/b")?.hidden).toBe(true);
  });

  it("nearCards: the pointed-at card and those its own arrows join", () => {
    const { edges } = run(both);
    expect([...(nearCards(edges, "p/c") ?? [])].sort()).toEqual(["p/b", "p/c", "q/z"]);
    expect(nearCards(edges, "p/lone-map")).toBeNull();
  });
});
