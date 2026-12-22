import { readFileSync } from "node:fs";
import { join } from "node:path";
import type { QueueItem, State, TicketRow } from "@sb-hub/contract";
import { describe, expect, it } from "vitest";
import { readLink } from "./link.ts";
import { sidebarTree } from "./sidebar.ts";

const NO_LINKS = { ticket: null, map: null, board: null, report: null, log: null };
const ticket = (map: string, num: number, more: Partial<TicketRow> = {}): TicketRow =>
  ({
    map, num, title: `${map} ${String(num)}`, why: "", type: "task", status: "open", priority: null, blocked_by: [], blocked_by_open: [], paths: [], tier: "sonnet",
    check: "tests", has_done_when: true, done_when: "", question: "", out: "", checks: ["true"], repo: "/r", file: "/f.md", map_title: map, map_order: 1, claimed_by: null,
    queued: false, state: "ready", reason: "ready", links: NO_LINKS, ...more,
  });
const item = (key: string, state: QueueItem["state"], more: Partial<QueueItem> = {}): QueueItem =>
  ({ key, kind: "ticket", agent: null, state, note: "", commit: null, tries: 0, started: null, ended: null, links: NO_LINKS, ...more }) as QueueItem;
const state = (items: QueueItem[]): State => ({ queue: { items }, agents: {}, now: 0 }) as unknown as State;

// sb/busy: 2 ready, 1 queued, 1 running; sb/idle: 1 ready; sb/quiet: only a claimed ticket; sb/nocheck: ready-looking but no checks; sb/blocked: only a blocked ticket
// other/old: waits for you; other/live: a queued ticket, nothing ready
const tickets = [
  ticket("sb/busy", 1), ticket("sb/busy", 2), ticket("sb/busy", 3), ticket("sb/busy", 4),
  ticket("sb/idle", 1),
  ticket("sb/quiet", 1, { status: "claimed", state: "claimed", reason: "claimed by hub" }),
  ticket("sb/nocheck", 1, { checks: [], state: "not ready", reason: "no check commands" }),
  ticket("sb/nocheck", 2, { checks: [], state: "not ready", reason: "no check commands" }),
  ticket("sb/blocked", 1, { state: "blocked", reason: "after x" }),
  ticket("other/old", 1, { state: "waits for you", type: "grilling" }),
  ticket("other/live", 1, { state: "blocked", reason: "after x" }),
];
const s = state([item("sb/busy#3", "queued"), item("sb/busy#4", "running"), item("other/live#1", "queued"), item("sb/busy#9", "failed")]);
const none = { project: "", map: "" };

describe("sidebarTree", () => {
  it("counts can run now and queued per map, summing them per project and for Everything", () => {
    const t = sidebarTree(s, tickets, none);
    const sb = t.projects.find((p) => p.project === "sb");
    const busy = sb?.maps.find((m) => m.map === "sb/busy");
    // #3 and #4 are in line, so only #1 and #2 can start
    expect([busy?.canRun, busy?.queued]).toEqual([2, 2]);
    expect([sb?.canRun, sb?.queued]).toEqual([3, 2]);
    expect(t.projects.map((p) => [p.project, p.canRun, p.queued])).toEqual([["other", 0, 1], ["sb", 3, 2]]);
    expect([t.all.canRun, t.all.queued]).toEqual([3, 3]);
  });

  it("shows a green dot where a worker runs, on the map, its project and Everything", () => {
    const t = sidebarTree(s, tickets, none);
    expect(t.all.running).toBe(true);
    expect(t.projects.map((p) => [p.project, p.running])).toEqual([["other", false], ["sb", true]]);
    expect(t.projects[1]?.maps.map((m) => [m.map, m.running])).toEqual([["sb/busy", true], ["sb/idle", false]]);
    expect(sidebarTree(state([]), tickets, none).all.running).toBe(false);
  });

  it("counts a ticket one of the owner's chats works on as running, listing its map", () => {
    const chat = { ...state([]), agents: { c: { agent: "c", ref: "other/live#1", state: "working", at: 0 } }, chat_runs: [{ key: "other/live#1", agent: "c", night: null, started: 0, last: 0 }] } as unknown as State;
    const t = sidebarTree(chat, tickets, none);
    const other = t.projects.find((p) => p.project === "other");
    expect(other?.running).toBe(true);
    expect(other?.maps.map((m) => m.map)).toEqual(["other/live"]);
  });

  it("hides maps without work by default, counts a blocked map in the rest line with its reason, and lists it once opened", () => {
    const closed = sidebarTree(s, tickets, none);
    const sbClosed = closed.projects.find((p) => p.project === "sb");
    expect(sbClosed?.maps.map((m) => m.map)).toEqual(["sb/busy", "sb/idle"]);
    expect(sbClosed?.rest.map((m) => [m.map, m.reason])).toEqual([
      ["sb/blocked", "blocked"],
      ["sb/nocheck", "no checks"],
      ["sb/quiet", "claimed"],
    ]);
    expect(sbClosed?.restLine).toBe("3 more: 1 no checks, 1 claimed, 1 blocked");
    expect(sbClosed?.restOpen).toBe(false);

    const opened = sidebarTree(s, tickets, none, new Set(["sb"]));
    const sbOpen = opened.projects.find((p) => p.project === "sb");
    expect(sbOpen?.restOpen).toBe(true);
    expect(sbOpen?.maps.map((m) => [m.map, m.dimmed, m.reason])).toEqual([
      ["sb/busy", false, ""],
      ["sb/idle", false, ""],
      ["sb/blocked", true, "blocked"],
      ["sb/nocheck", true, "no checks"],
      ["sb/quiet", true, "claimed"],
    ]);
  });

  it("always lists a map with one ready ticket and a picked map, even when rest is closed", () => {
    const picked = { project: "sb", map: "sb/blocked" };
    const t = sidebarTree(s, tickets, picked);
    const sb = t.projects.find((p) => p.project === "sb");
    // sb/idle has 1 ready ticket; sb/blocked is picked
    expect(sb?.maps.map((m) => [m.map, m.dimmed, m.reason])).toEqual([
      ["sb/busy", false, ""],
      ["sb/idle", false, ""],
      ["sb/blocked", false, "blocked"],
    ]);
    expect(sb?.rest.map((m) => m.map)).toEqual(["sb/nocheck", "sb/quiet"]);
    expect(sb?.restLine).toBe("2 more: 1 no checks, 1 claimed");
  });

  it("formats plural wait for you and folds a project with no work maps to its rest line", () => {
    const rows = [
      ...Array.from({ length: 6 }, (_, i) => ticket(`p/w${String(i)}`, 1, { state: "waits for you", type: "grilling" })),
      ticket("p/b1", 1, { state: "blocked", reason: "after x" }),
      ticket("p/b2", 1, { state: "blocked", reason: "after y" }),
    ];
    const t = sidebarTree(state([]), rows, none);
    const p = t.projects.find((x) => x.project === "p");
    expect(p?.maps).toEqual([]);
    expect(p?.restLine).toBe("8 more: 6 wait for you, 2 blocked");
    expect(sidebarTree(state([]), rows, none, new Set(["p"])).projects[0]?.maps).toHaveLength(8);
  });

  it("orders every tier: running, can run, queued, then opened rest", () => {
    const rows = [ticket("z/a-stuck", 1, { state: "waits for you" }), ticket("z/b-queued", 1, { state: "blocked" }), ticket("z/c-can", 1), ticket("z/d-run", 1, { state: "blocked" })];
    const t = sidebarTree(state([item("z/b-queued#1", "queued"), item("z/d-run#1", "running")]), rows, none, new Set(["z"]));
    expect(t.projects[0]?.maps.map((m) => m.map)).toEqual(["z/d-run", "z/c-can", "z/b-queued", "z/a-stuck"]);
  });

  it("reads the recorded contract fixture: a ticket that waits for you folds its map into rest until opened", () => {
    const body = (JSON.parse(readFileSync(join(import.meta.dirname, "../../../contract/fixtures/tickets.json"), "utf8")) as { body: TicketRow[] }).body;
    const waiting = body.filter((r) => r.state === "waits for you");
    expect(waiting.length).toBeGreaterThan(0);
    const filtered = body.filter((r) => r.state !== "ready" || r.map === "repo/one");
    const closed = sidebarTree(state([item("repo/one#2", "running")]), filtered, none);
    expect(closed.projects[0]?.maps.map((m) => [m.map, m.reason])).toEqual([["repo/one", ""]]);
    expect(closed.projects[0]?.restLine).toBe("1 more: 1 waits for you");
    expect(closed.projects[0]?.maps[0]?.running).toBe(true);

    const opened = sidebarTree(state([item("repo/one#2", "running")]), filtered, none, new Set(["repo"]));
    expect(opened.projects[0]?.maps.map((m) => [m.map, m.dimmed, m.reason])).toEqual([
      ["repo/one", false, ""],
      ["repo/two", true, "waits for you"],
    ]);
  });

  it("marks a map whose tickets cannot run only for want of checks", () => {
    const sb = sidebarTree(s, tickets, none, new Set(["sb"])).projects.find((p) => p.project === "sb");
    const flags = Object.fromEntries((sb?.maps ?? []).map((m) => [m.map, m.noChecks]));
    expect(flags).toEqual({ "sb/busy": false, "sb/idle": false, "sb/blocked": false, "sb/nocheck": true, "sb/quiet": false });
  });

  it("counts a queued job in its project, not in a map", () => {
    const job = item("job-1", "queued", { kind: "job", project: "/work/sb" });
    const t = sidebarTree(state([job]), tickets, none);
    expect(t.projects.find((p) => p.project === "sb")?.queued).toBe(1);
    expect(t.all.queued).toBe(1);
  });

  it("leaves out the waiting morning close-off, and shows it while it runs", () => {
    const off = (st: "queued" | "running"): QueueItem => item("job-off", st, { kind: "job", project: "/hub/close-off", close_off: true });
    expect(sidebarTree(state([off("queued")]), tickets, none).projects.find((p) => p.project === "close-off")).toBeUndefined();
    expect(sidebarTree(state([off("running")]), tickets, none).projects.find((p) => p.project === "close-off")?.queued).toBe(1);
  });

  it("ignores legacy act=1 links without breaking readLink", () => {
    expect(readLink("?view=run&act=1").view).toBe("run");
    expect(readLink("?act=1").view).toBe("home");
  });
});
