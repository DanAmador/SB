import { describe, expect, it } from "vitest";
import type { QueueItem } from "@sb-hub/contract";
import recorded from "../../../contract/fixtures/state.json";
import { EVERYTHING } from "./board.ts";
import { chainOf } from "./layers.ts";
import { NODE_W } from "./map.ts";
import type { NightInput, TicketInfo } from "./nightGraph.ts";
import { LAYER_H, layerGraph, type LayerGraph } from "./nightGraphLayers.ts";

const T = new Date(2026, 10, 14, 21, 0, 0).getTime() / 1000;
const H = 3600;
const item = (key: string, state: QueueItem["state"], more: Record<string, unknown> = {}): QueueItem =>
  ({ key, kind: "ticket", agent: null, state, note: "", commit: null, tries: 0, started: null, ended: null, links: { ticket: null, map: null, board: null, report: null, log: null }, ...more });
const t = (title: string, after: string[] = []): TicketInfo => ({ title, after });
const info: NightInput["info"] = {
  maps: new Map([["alpha/one", "Map: the first"], ["alpha/two", "The second"], ["beta/x", "Elsewhere"]]),
  tickets: new Map([
    ["alpha/one#1", t("First")],
    ["alpha/one#2", t("Second", ["alpha/one#1"])],
    ["alpha/two#1", t("Third", ["alpha/one#2", "alpha/one#1"])],
    ["alpha/two#5", t("Alone")],
    ["beta/x#1", t("Across", ["alpha/one#1"])],
  ]),
};
const items = (): QueueItem[] => [
  item("alpha/two#1", "queued"),
  item("alpha/one#1", "done", { started: T, ended: T + H }),
  item("alpha/one#2", "running", { started: T + H }),
  item("alpha/two#5", "failed", { started: T, ended: T + H / 2 }),
  item("beta/x#1", "queued"),
];
const run = (its = items(), more: Partial<NightInput> = {}) => layerGraph({ items: its, maps: ["alpha/one", "alpha/two", "beta/x"], info, scope: EVERYTHING, now: T + 2 * H, ...more });

describe("layerGraph", () => {
  const g = run();
  const box = (id: string, x = g) => x.boxes.find((b) => b.id === id);

  it("gives each project its steps, and the tickets nothing links a row of their own", () => {
    expect(g.steps.map((s) => [s.id, s.name, `${String(s.done)}/${String(s.total)}`])).toEqual([
      ["alpha:1", "Step 1", "1/1"], ["alpha:2", "Step 2", "0/1"], ["alpha:3", "Step 3", "0/1"], ["alpha:loose", "No links", "0/1"], ["beta:1", "Step 1", "0/1"],
    ]);
    const y = (id: string): number => box(id)?.y ?? 0;
    expect(y("alpha/one#1")).toBeLessThan(y("alpha/one#2"));
    expect(y("alpha/one#2")).toBeLessThan(y("alpha/two#1"));
    expect(y("alpha/two#1")).toBeLessThan(y("alpha/two#5"));
  });

  it("tells the time on every box and step: when it ran, since when it runs, about when it starts", () => {
    expect(box("alpha/one#1")?.time).toBe("21:00–22:00");
    expect(box("alpha/one#2")?.time).toBe("since 22:00 · 1 h");
    expect(box("alpha/two#1")?.time).toMatch(/^≈ \d\d:\d\d$/);
    expect(g.steps.map((s) => s.times.join(" ")).slice(0, 2)).toEqual(["21:00 to 22:00", "22:00 to now"]);
    // over a day apart: the day is named; over six days back, its date
    const far = run([item("alpha/one#1", "done", { started: T - 7 * 24 * H, ended: T - 7 * 24 * H + H }), item("alpha/one#2", "done", { started: T, ended: T + H })]);
    expect(box("alpha/one#1", far)?.time).toBe("7 Nov 21:00–22:00");
    expect(box("alpha/one#2", far)?.time).toBe("Sat 21:00–22:00");
  });

  it("draws only the arrows that say something new, and marks the ones that still hold a ticket back", () => {
    expect(g.edges.map((e) => [e.id, e.holds, e.across])).toEqual([
      ["alpha/one#1>alpha/one#2", false, false], ["alpha/one#2>alpha/two#1", true, false], ["alpha/one#1>beta/x#1", false, true],
    ]);
  });

  it("names a box's map where a project shows more than one", () => {
    expect(box("alpha/one#1")?.mapTitle).toBe("the first");
    expect(box("beta/x#1")?.mapTitle).toBe("");
  });

  it("moves nothing when a ticket starts or ends, or the queue changes order", () => {
    const later = run([...items().map((i) => (i.key === "alpha/one#2" ? { ...i, state: "done" as const, ended: T + 2 * H } : i.key === "alpha/two#1" ? { ...i, state: "running" as const, started: T + 2 * H } : i))].reverse(), { now: T + 3 * H });
    for (const b of g.boxes) expect([b.id, box(b.id, later)?.x, box(b.id, later)?.y]).toEqual([b.id, b.x, b.y]);
  });

  it("narrowed to one map draws only its tickets, a hidden map too, and still counts the whole run's clock", () => {
    const one = layerGraph({ items: items(), maps: ["alpha/one", "alpha/two", "beta/x"], info, scope: EVERYTHING, now: T + 2 * H, only: "alpha/two", hidden: new Set(["alpha/two"]) });
    expect(one.boxes.map((b) => b.id).sort()).toEqual(["alpha/two#1", "alpha/two#5"]);
    expect(one.edges).toEqual([]);
    expect(one.columns.map((c) => c.project)).toEqual(["alpha"]);
    expect(box("alpha/two#1", one)?.time).toBe(box("alpha/two#1")?.time);
    expect(box("alpha/two#1", one)?.mapTitle).toBe("");
  });

  it("drops a hidden map with its arrows; its chip stays", () => {
    const h = run(items(), { hidden: new Set(["alpha/two"]) });
    expect(h.boxes.map((b) => b.map)).not.toContain("alpha/two");
    expect(h.edges.map((e) => e.to)).not.toContain("alpha/two#1");
    expect(h.frames.find((f) => f.map === "alpha/two")?.hidden).toBe(true);
  });
});

/** Every two things that would cover each other: a tag over a box, over another tag, or over the head of an arrow into a box. */
function covered(g: LayerGraph): string[] {
  interface Rect { id: string; x: number; y: number; w: number; h: number }
  const hits = (a: Rect, b: Rect): boolean => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
  const boxes = g.boxes.map((b): Rect => ({ id: b.id, x: b.x, y: b.y, w: NODE_W, h: LAYER_H }));
  const heads = g.edges.flatMap((e): Rect[] => {
    const end = e.points?.at(-1);
    return end === undefined ? [] : [{ id: `head of ${e.id}`, x: end.x - 6, y: end.y - 10, w: 12, h: 10 }];
  });
  return g.tags.flatMap((t, n) => [...boxes, ...heads, ...g.tags.slice(n + 1)].filter((o) => hits(t, o)).map((o) => `${t.id} over ${o.id}`));
}

describe("layerGraph's tags for other maps", () => {
  const links: NightInput["info"] = {
    maps: new Map([["game/level-editor", "Map: the editor"], ["game/physics", "Map: physics"], ["game/release", "Map: the release"], ["game/levels", "Map: levels"]]),
    tickets: new Map([
      ["game/levels#1", t("Read a level", ["game/level-editor#1", "game/physics#1"])],
      ["game/levels#2", t("Draw it", ["game/levels#1"])],
      ["game/levels#3", t("Only here", ["game/levels#1"])],
      ["game/release#1", t("Ship", ["game/levels#2"])],
      ["game/level-editor#1", t("Save a level")],
      ["game/physics#1", t("Fall")],
    ]),
  };
  const its = [...links.tickets.keys()].map((k) => item(k, "queued"));
  const open = (only: string) => layerGraph({ items: its, maps: [...links.maps.keys()], info: links, scope: EVERYTHING, now: T, only });
  const g = open("game/levels");

  it("gives a ticket with blockers in two other maps one tag naming both, and none to a ticket linked only inside its map", () => {
    const [from, ...more] = g.tags.filter((x) => x.ticket === "game/levels#1");
    expect(more).toEqual([]);
    expect(from).toMatchObject({ side: "from", name: "Level editor", more: 1, target: "game/level-editor#1", map: "game/level-editor", project: "game" });
    expect(from?.hover).toBe("Level editor: Save a level\nPhysics: Fall");
    expect(g.tags.filter((x) => x.ticket === "game/levels#3")).toEqual([]);
    expect(g.tags.filter((x) => x.ticket === "game/levels#2")).toMatchObject([{ side: "to", name: "Release", more: 0, target: "game/release#1" }]);
    expect(covered(g)).toEqual([]);
  });

  it("keeps every link of the run, so a path is followed through a map not drawn", () => {
    expect(chainOf(open("game/release").links, "game/release#1")).toContain("game/level-editor#1");
  });

  it("makes room for them, the tickets nothing links inside the map too", () => {
    const e = open("game/physics");
    const [box] = e.boxes;
    expect(e.tags).toMatchObject([{ side: "to", ticket: "game/physics#1", name: "Levels" }]);
    expect(e.steps.map((s) => s.name)).toEqual(["No links here"]);
    expect(e.columns[0]?.h).toBeGreaterThan((box?.y ?? 0) + LAYER_H + 8 + 20);
  });

  it("covers no box, tag or arrow's head with the hub's recorded queue, linked across its maps", () => {
    const real = recorded.body.queue.items as unknown as QueueItem[];
    const tickets = real.filter((i) => i.kind === "ticket").map((i) => i.key).sort();
    const [a = "", b = "", c = "", d = ""] = tickets;
    // the recorded queue's tickets wait for nothing: the links are added here, both ways across its two maps
    const linkedUp: NightInput["info"] = { maps: new Map(), tickets: new Map([[a, t("a")], [b, t("b", [a])], [c, t("c", [a, b])], [d, t("d", [b, c])]]) };
    const maps = [...new Set(tickets.map((k) => k.replace(/#\d+$/, "")))];
    expect(maps).toHaveLength(2);
    for (const only of maps) {
      const r = layerGraph({ items: real, maps, info: linkedUp, scope: EVERYTHING, now: T, only });
      expect(r.tags.length).toBeGreaterThan(0);
      expect(covered(r)).toEqual([]);
    }
  });
});
