import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { parse } from "./api.ts";
import { State, addLinks, type AgentRow, type Question, type QueueItem, type TicketRow } from "@sb-hub/contract";
import {
  SILENT,
  brokenBuilds,
  hubLines,
  tickErrorLine,
  WEEK,
  addable,
  blockerTitles,
  canTickAgain,
  dayStart,
  endedToday,
  endsAt,
  mapEtas,
  timeLeft,
  queueView,
  scopeItems,
  scopeWaits,
  ticketInScope,
  runRows,
  filterOptions,
  plainReason,
  tryOf,
  searchTickets,
  seenKey,
  showCounts,
  tkey,
  type Find,
  splitAgents,
  ticketIndex,
  waitsFor,
  withBlockers,
} from "./board.ts";
import { readLink, writeLink } from "./link.ts";

const NOW = 1_800_000_000;
const NO_LINKS = { ticket: null, map: null, board: null, report: null, log: null };

const agent = (id: string, more: Partial<AgentRow> = {}): AgentRow => ({ agent: id, at: NOW - 10, state: "working", joined: { night: "n1", role: "integrator" as const, at: NOW - 60 }, ...more });
const question = (more: Partial<Question> = {}): Question => ({
  agent: "s1",
  q: "Which?",
  options: ["A", "B"],
  default: "A",
  asked: NOW - 60,
  deadline: NOW + 60,
  answer: null,
  by: null,
  ...more,
});
const item = (key: string, state: QueueItem["state"], more: Partial<QueueItem> = {}): QueueItem =>
  ({ key, kind: "ticket", agent: null, state, note: "", commit: null, tries: 0, started: null, ended: null, links: NO_LINKS, ...more }) as QueueItem;
const ticket = (map: string, num: number, more: Partial<TicketRow> = {}): TicketRow => ({
  map,
  num,
  title: `${map} ${String(num)}`,
  why: "",
  type: "task",
  status: "open",
  priority: null,
  blocked_by: [],
  blocked_by_open: [],
  paths: [],
  tier: "sonnet",
  check: "tests",
  has_done_when: true,
  done_when: "",
  question: "",
  out: "",
  checks: ["true"],
  repo: "/r",
  file: "/f.md",
  map_title: map.toUpperCase(),
  map_order: 1,
  claimed_by: null,
  queued: false,
  state: "ready",
  reason: "ready",
  links: NO_LINKS,
  ...more,
});

function state(more: Partial<State> = {}, queue: Partial<State["queue"]> = {}): State {
  // the board's input is always a State the contract accepts
  return State.parse({
    agents: {},
    locks: {},
    questions: {},
    aliases: {},
    messages: {},
    installed: {},
    seen: [],
    now: NOW,
    providers: {},
    ...more,
    queue: { version: 1, seeded: true, paused: false, agent: null, items: [], ...queue },
  });
}

describe("your sessions", () => {
  it("are apart from queue workers, with each session's helpers under it", () => {
    const s = state({
      agents: {
        s1: agent("s1", { role: "orchestrator", state: "your turn" }),
        s2: agent("s2", { state: "needs you", at: NOW - 100 }),
        q1: agent("q1", { role: "worker", parent: "queue" }),
        h1: agent("h1", { role: "worker", parent: "s1" }),
        lost: agent("lost", { role: "worker", parent: "gone" }),
      },
    });
    const a = splitAgents(s);
    expect(a.sessions.map((x) => x.agent)).toEqual(["s2", "s1", "lost"]);
    expect(a.workers.map((x) => x.agent)).toEqual(["q1"]);
    expect(a.kids.get("s1")?.map((x) => x.agent)).toEqual(["h1"]);
  });

  it("leave out a chat that never joined the run", () => {
    const s = state({ agents: { s1: agent("s1"), stranger: agent("stranger", { joined: undefined }) } });
    expect(splitAgents(s).sessions.map((x) => x.agent)).toEqual(["s1"]);
  });
});

describe("waits for you", () => {
  const tickets = [ticket("sb/one", 1), ticket("sb/one", 4, { state: "waits for you", type: "grilling" }), ticket("sb/one", 5, { state: "waits for you" })];
  const s = state(
    {
      agents: { s1: agent("s1", { state: "blocked" }), s2: agent("s2", { state: "idle" }) },
      questions: {
        late: question({ deadline: NOW + 300 }),
        soon: question({ deadline: NOW + 30 }),
        fresh: question({ answer: "A", by: "you", answered: NOW - 5 }),
        old: question({ answer: "B", by: "default", answered: NOW - 60 }),
      },
      installed: { main: { kind: "claude", dir: null, model: null, limited_until: null, login: "expired" } },
      providers: { "/r": [{ title: "Tests", widgets: [{ kind: "status", label: "unit", value: "3 failed", level: "bad" }] }] },
    },
    {
      items: [
        item("sb/one#1", "failed", { ended: NOW - 50, note: "checks failed" }),
        item("sb/one#2", "done", { ended: NOW - 40 }),
        item("sb/one#3", "done", { ended: NOW - 30 }),
        item("sb/one#5", "queued"),
      ],
    },
  );
  const ix = ticketIndex(tickets, s);

  it("orders questions by deadline and keeps a fresh answer 20 s; failed, done and design tickets follow", () => {
    const w = waitsFor(s, tickets, ix, new Set());
    expect(w.questions.map(([id]) => id)).toEqual(["soon", "late", "fresh"]);
    expect(w.failed.map((i) => i.key)).toEqual(["sb/one#1"]);
    expect(w.done.map((i) => i.key)).toEqual(["sb/one#3", "sb/one#2"]);
    // a queued design ticket is not waiting on you
    expect(w.tickets.map((t) => t.num)).toEqual([4]);
    expect(w.signedOut).toEqual(["main"]);
    expect(w.badWidgets).toEqual([{ project: "/r", panel: "Tests", label: "unit", value: "3 failed" }]);
  });

  it("counts open questions, runs to assess and trouble; not answered questions, not design tickets, not your sessions", () => {
    expect(waitsFor(s, tickets, ix, new Set()).count).toBe(2 + 1 + 1 + 1);
  });

  it("caps a long landed reason", () => {
    const long = `judged partly by the review: ${"x".repeat(1200)}`;
    expect(plainReason({ note: long, state: "failed", landed_at: 1, verdict: "partly" }).length).toBeLessThanOrEqual(200);
  });

  it("lists a ticket the review judged short twice; its one more try, still queued, is not waiting on you", () => {
    const redo = { commit: "a".repeat(40), verdict: "not met" as const, findings: ["- It works.: not met"], review: "/r/1-review-1.md", base: null };
    const short = item("sb/one#6", "failed", { ended: NOW - 10, verdict: "not met", commit: "b".repeat(40), redo, note: "judged not met by the Opus review after its second try" });
    const again = item("sb/one#7", "queued", { verdict: "partly", redo: { ...redo, verdict: "partly" } });
    const s2 = { ...s, queue: { ...s.queue, items: [...s.queue.items, short, again] } };
    const w = waitsFor(s2, tickets, ticketIndex(tickets, s2), new Set());
    expect(w.failed.map((i) => i.key)).toEqual(["sb/one#6", "sb/one#1"]);
    expect(w.count).toBe(waitsFor(s, tickets, ix, new Set()).count + 1);
  });

  it("leaves out a run skipped because its ticket closed: it asks nothing of you", () => {
    const gone = item("sb/one#9", "skipped", { ended: NOW - 5, note: "no longer open: dropped: merged into 12" });
    const s2 = { ...s, queue: { ...s.queue, items: [...s.queue.items, gone] } };
    const w = waitsFor(s2, tickets, ticketIndex(tickets, s2), new Set());
    expect(w.failed.map((i) => i.key)).not.toContain("sb/one#9");
    expect(w.count).toBe(waitsFor(s, tickets, ix, new Set()).count);
  });

  it("drops a run once it is looked at, and only that run", () => {
    const done = s.queue.items[1];
    if (!done) throw new Error("fixture");
    const w = waitsFor(s, tickets, ix, new Set([seenKey(done)]));
    expect(w.done.map((i) => i.key)).toEqual(["sb/one#3"]);
    // the same ticket ending again is a new run to look at
    expect(seenKey({ key: "sb/one#2", ended: NOW })).not.toBe(seenKey(done));
  });

  it("the count is the unseen total: marking every run seen leaves questions, accounts and widgets", () => {
    const all = new Set(s.queue.items.map(seenKey));
    const w = waitsFor(s, tickets, ix, all);
    expect(w.failed).toEqual([]);
    expect(w.done).toEqual([]);
    expect(w.count).toBe(2 + 1 + 1);
  });
});

describe("runs", () => {
  const s = state(
    {
      agents: {
        "m/a#1": agent("m/a#1", { role: "worker", parent: "queue", note: "running the tests", at: NOW - 20 }),
        "m/a#2": agent("m/a#2", { role: "worker", parent: "queue", note: "reading", at: NOW - SILENT - 1 }),
        "m/a#3": agent("m/a#3", { role: "worker", parent: "queue", state: "blocked", note: "needs the editor", at: NOW - 5 }),
        mine: agent("mine", { title: "My chat" }),
      },
    },
    {
      agent: "pool",
      items: [
        item("m/a#1", "running", { started: NOW - 600, runner: "work" }),
        item("m/a#2", "running", { started: NOW - 900 }),
        item("m/a#3", "running", { started: NOW - 60 }),
        item("m/a#4", "running", { started: NOW - 30 }),
        item("m/a#5", "queued"),
        item("m/a#6", "done", { started: NOW - 4000, ended: NOW - 10 }),
      ],
      cleared: [item("m/a#7", "failed", { ended: NOW - 20 }), item("m/a#8", "done", { ended: dayStart(NOW) - 60 })],
    },
  );
  const rows = runRows(s, ticketIndex([ticket("m/a", 1, { title: "Ship it", map_title: "Map A" })], s));

  it("are one row per running worker, never a chat session: blocked first, then silent, then longest running", () => {
    expect(rows.map((r) => r.item.key)).toEqual(["m/a#3", "m/a#2", "m/a#1", "m/a#4"]);
    expect(rows.map((r) => r.tone)).toEqual(["blocked", "silent", "running", "running"]);
  });

  it("flag a worker the hub reads as stuck, with its reason, beside the silent ones", () => {
    const why = { why: "3 failed tool calls in a row", since: NOW - 120 };
    const stuck = { ...s, agents: { ...s.agents, "m/a#4": agent("m/a#4", { role: "worker", parent: "queue", note: "Bash", at: NOW - 5, stuck: why }) } };
    const out = runRows(stuck, ticketIndex([], stuck));
    expect(out.map((r) => [r.item.key, r.tone])).toEqual([["m/a#3", "blocked"], ["m/a#2", "silent"], ["m/a#4", "stuck"], ["m/a#1", "running"]]);
    expect(out.find((r) => r.item.key === "m/a#4")?.stuck).toEqual(why);
    expect(rows.every((r) => r.stuck === null)).toBe(true);
  });

  it("carry the title, map, account, minutes and the last action with its time", () => {
    const one = rows.find((r) => r.item.key === "m/a#1");
    expect(one).toMatchObject({ title: "Ship it", mapName: "a", project: "m", account: "work", runFor: 600, last: "running the tests", lastAt: NOW - 20 });
    // no report yet: the pool's account, and its start as its last word
    expect(rows.find((r) => r.item.key === "m/a#4")).toMatchObject({ account: "pool", last: "starting", lastAt: NOW - 30, tone: "running" });
  });

  it("fold today's ended runs, cleared ones too, newest first, nothing from yesterday", () => {
    const d = dayStart(NOW) + 3600;
    const t = state(
      { now: d },
      {
        items: [item("x#1", "done", { ended: d - 10 }), item("x#2", "running")],
        cleared: [item("x#3", "failed", { ended: d - 20 }), item("x#4", "done", { ended: d - 7200 }), item("x#1", "done", { ended: d - 10 })],
      },
    );
    expect(endedToday(t).map((i) => i.key)).toEqual(["x#1", "x#3"]);
  });
});

describe("failure reasons", () => {
  it("are said in plain words", () => {
    const r = (note: string, st: QueueItem["state"] = "failed"): string => plainReason({ note, state: st });
    expect(r("no commit after b4fe872cf")).toBe("ended without a commit");
    expect(plainReason({ note: "judged partly by the Opus review after its second try: In Play, holding does nothing: not met.", state: "failed", landed_at: 1, verdict: "partly" })).toBe(
      "its work landed; the review found it partly done: In Play, holding does nothing: not met.",
    );
    expect(r("check failed: /Users/x/.sb-hub/checks/sk4te-compile.py\nUnity Editor not reachable")).toBe("the sk4te compile check failed");
    expect(r("check failed: pnpm typecheck\nsrc/a.ts(1,1): error")).toBe("pnpm typecheck failed");
    expect(r("commits since the start touch files outside the ticket's paths: a.ts, b.ts")).toBe("it changed 2 files outside its list");
    expect(r("could not land: its commits conflict with 85bfcc87b on the checkout's branch in skills/sb/scripts/sbhub_service.sh\nIts work stays")).toBe(
      "its commits conflict with the branch in sbhub_service.sh",
    );
    expect(r("blocked: after The new board", "skipped")).toBe("waited on “The new board”");
    expect(r("no longer open: dropped: out of scope, merged into 1242", "skipped")).toBe("its ticket was dropped while it waited: out of scope, merged into 1242");
    expect(r("no longer open: resolved or out of scope since it was queued", "skipped")).toBe("its ticket was closed after it was queued");
    expect(r("", "failed")).toBe("no reason recorded");
  });
});

describe("the queue", () => {
  const s = state(
    {},
    {
      items: [
        item("m#1", "running", { started: NOW - 100 }),
        item("m#2", "queued"),
        item("job-1", "queued", { kind: "job", model: null, project: "p", repo: "/r", prompt: "x", hash: "h", name: "j", title: "j", created: NOW }),
        item("m#3", "queued"),
        item("m#4", "done", { ended: NOW - 10 }),
        item("m#5", "done", { ended: NOW - WEEK - 1 }),
        item("m#6", "failed", { ended: NOW - WEEK - 1 }),
        item("m#7", "skipped", { ended: NOW - 5 }),
      ],
      cleared: [item("m#8", "done", { ended: NOW - 50 }), item("m#9", "failed", { ended: NOW - 50 })],
    },
  );
  const qv = queueView(s);

  it("splits running from what is next, in order, with the queued tickets' keys for queue/set", () => {
    expect(qv.running.map((i) => i.key)).toEqual(["m#1"]);
    expect(qv.next.map((i) => i.key)).toEqual(["m#2", "job-1", "m#3"]);
    expect(qv.queuedKeys).toEqual(["m#2", "m#3"]);
    expect([...qv.live].sort()).toEqual(["job-1", "m#1", "m#2", "m#3"]);
  });

  it("keeps Done to the last 7 days and every failure, newest first, and the cleared ones apart", () => {
    expect(qv.done.map((i) => i.key)).toEqual(["m#4"]);
    expect(qv.failed.map((i) => i.key)).toEqual(["m#7", "m#6"]);
    expect(qv.doneCleared.map((i) => i.key)).toEqual(["m#8"]);
    expect(qv.failedCleared.map((i) => i.key)).toEqual(["m#9"]);
  });

  it("reckons an end after now, and 0 with nothing queued", () => {
    expect(endsAt(s, null)).toBeGreaterThan(NOW);
    expect(endsAt(state(), null)).toBe(0);
  });

  it("shows no end once the run is stopping: the same state that had one", () => {
    expect(endsAt(s, null, true)).toBe(0);
  });
});

describe("endsAt: from how long each map's tickets took", () => {
  const done = (key: string, minutes: number): QueueItem =>
    item(key, "done", { spend: { run_minutes: minutes, check_minutes: 0, tries: 1, model: "sonnet", account: null } });
  const st = (items: QueueItem[], repos: Record<string, number> = {}, agents: string[] = []): State =>
    ({
      now: NOW,
      queue: { version: 1, items, maps: [], paused: false, agent: agents[0] ?? null, agents, stop_at: null, repos: Object.fromEntries(Object.entries(repos).map(([r, n]) => [r, { at_once: n, running: 0, side_by_side: n }])) },
      installed: Object.fromEntries(agents.map((a) => [a, { login: "ok" }])),
    }) as unknown as State;
  const q = (key: string, repo: string): QueueItem => item(key, "queued", { repo });

  it("gives a map whose finished tickets took 30 and 50 minutes 40 minutes per queued ticket", () => {
    const s = st([done("a/m#1", 30), done("a/m#2", 50), q("a/m#3", "/a"), q("a/m#4", "/a")]);
    const [e] = mapEtas(s, null);
    expect(e?.minutes).toBe(40);
    expect(e?.measured).toBe(true);
    expect(endsAt(s, null)).toBe(NOW + 2 * 40 * 60);
  });

  it("uses 90 minutes for a map with no finished ticket", () => {
    const s = st([q("a/m#3", "/a")]);
    expect(mapEtas(s, null)[0]).toMatchObject({ minutes: 90, measured: false });
    expect(endsAt(s, null)).toBe(NOW + 90 * 60);
  });

  it("runs two repos side by side: the end is the later repo's, not the sum", () => {
    const s = st([q("a/m#1", "/a"), q("a/m#2", "/a"), q("b/m#1", "/b")], {}, ["x", "y"]);
    expect(endsAt(s, null)).toBe(NOW + 2 * 90 * 60);
  });

  it("runs a repo's tickets at its at-once limit", () => {
    const s = st([q("a/m#1", "/a"), q("a/m#2", "/a")], { "/a": 2 });
    expect(endsAt(s, null)).toBe(NOW + 90 * 60);
  });

  it("is capped by the accounts' slots", () => {
    const s = st([q("a/m#1", "/a"), q("a/m#2", "/a"), q("a/m#3", "/a"), q("a/m#4", "/a")], { "/a": 4 }, ["x"]);
    expect(endsAt(s, null)).toBe(NOW + 4 * 90 * 60);
  });

  it("ignores a stop_at saved before", () => {
    const s = st([q("a/m#1", "/a")]);
    s.queue.stop_at = NOW + 60;
    expect(endsAt(s, null)).toBe(NOW + 90 * 60);
  });

  it("reads the hub's real queue and state (contract fixture): after now, before 1.5 h a queued ticket", () => {
    const file = JSON.parse(readFileSync(join(import.meta.dirname, "../../../contract/fixtures/state.json"), "utf8")) as { body: unknown };
    const real = State.parse(addLinks("GET /api/state", file.body, { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} }));
    const queued = real.queue.items.filter((i) => i.state === "queued").length;
    expect(queued).toBeGreaterThan(0);
    const end = endsAt(real, null);
    expect(end).toBeGreaterThan(real.now);
    expect(end).toBeLessThan(real.now + 5400 * queued);
  });
});

describe("open tickets", () => {
  const tickets = [
    ticket("sb/one", 1),
    ticket("sb/one", 2, { state: "blocked", blocked_by_open: [1] }),
    ticket("sb/one", 3, { state: "blocked", blocked_by_open: [9] }),
    ticket("sb/one", 4, { state: "waits for you", type: "grilling" }),
    ticket("sb/one", 5),
    ticket("sk4te/two", 1, { title: "Ropes you reel" }),
    ticket("sk4te/two", 2, { state: "claimed", reason: "claimed by someone" }),
    ticket("sb/one", 6),
  ];
  const s = state({}, { items: [item("sb/one#6", "queued"), item("sb/one#5", "running")] });
  const ix = ticketIndex(tickets, s);

  it("can be queued when ready, or blocked only by tickets that can be queued", () => {
    const [, two, three] = tickets;
    if (!two || !three) throw new Error("fixture");
    expect(addable(two, ix)).toBe(true);
    expect(addable(three, ix)).toBe(false);
    expect(withBlockers("sb/one#2", ix)).toEqual(["sb/one#1", "sb/one#2"]);
  });

  it("reads a blocker of another map by its key", () => {
    const seven = ticket("sb/one", 7, { state: "blocked", blocked_by_open: ["sk4te/two#1"] });
    const at = ticketIndex([...tickets, seven], s);
    expect(blockerTitles(seven, at)).toEqual(["Ropes you reel"]);
    expect(withBlockers("sb/one#7", at)).toEqual(["sk4te/two#1", "sb/one#7"]);
  });

  const find = (more: Partial<Find>): Find => ({ q: "", p: "", m: "", s: "ready", ...more });

  it("fall in three lists: can run, needs a decision, not yet; queued and running ones in none", () => {
    expect(searchTickets(tickets, ix, find({})).map(tkey)).toEqual(["sb/one#1", "sb/one#2", "sk4te/two#1"]);
    expect(searchTickets(tickets, ix, find({ s: "waits" })).map(tkey)).toEqual(["sb/one#4"]);
    expect(searchTickets(tickets, ix, find({ s: "later" })).map(tkey)).toEqual(["sb/one#3", "sk4te/two#2"]);
    expect(showCounts(tickets, ix, find({}))).toEqual({ ready: 3, waits: 1, later: 2 });
  });

  it("are found by every word over project, map and title, and by the project and map chosen", () => {
    expect(searchTickets(tickets, ix, find({ q: "ROPES" })).map((t) => t.title)).toEqual(["Ropes you reel"]);
    expect(searchTickets(tickets, ix, find({ q: "sb 2" })).map(tkey)).toEqual(["sb/one#2"]);
    expect(searchTickets(tickets, ix, find({ p: "sk4te" })).map(tkey)).toEqual(["sk4te/two#1"]);
    expect(searchTickets(tickets, ix, find({ m: "sb/one", s: "later" })).map(tkey)).toEqual(["sb/one#3"]);
    expect(filterOptions(tickets, { p: "sb", m: "" })).toEqual({ projects: ["sb", "sk4te"], maps: [["sb/one", "SB/ONE"]] });
  });

  it("tick again only for a failed ticket that is still open and not live", () => {
    expect(canTickAgain(item("sb/one#1", "failed"), ix)).toBe(true);
    expect(canTickAgain(item("sb/one#6", "failed"), ix)).toBe(false);
    expect(canTickAgain(item("gone#1", "failed"), ix)).toBe(false);
  });
});

describe("the page link", () => {
  it("keeps the view, the search and the open ticket, and leaves the defaults out", () => {
    const link = readLink("?view=queue&q=rope&project=sb&map=sb%2Fone&s=later&t=sb%2Fone%231");
    expect(link).toEqual({ view: "run", rt: "queue", q: "rope", project: "sb", map: "sb/one", s: "later", t: "sb/one#1", run: "", night: "", fm: "", pic: "", range: "", out: "", pics: "", acct: "", model: "", sess: "", mv: "", ms: "", ts: "", tt: "", tp: "", sort: "", page: "" });
    expect(readLink(writeLink(link))).toEqual(link);
    const table = readLink("?map=sb%2Fone&mv=table&ts=queued&tt=task&tp=A&sort=-title&page=2");
    expect(table).toMatchObject({ mv: "table", ts: "queued", tt: "task", tp: "A", sort: "-title", page: "2" });
    expect(readLink(writeLink(table))).toEqual(table);
    expect(readLink("?mv=other").mv).toBe("");
    expect(readLink("").view).toBe("home");
    // a link with no view that names something only Run shows still opens Run, as before Home (ticket 334)
    expect(readLink("?rt=maps").view).toBe("run");
    expect(readLink("?view=sessions").view).toBe("run");
    expect(readLink("?project=sb").view).toBe("run");
    expect(readLink("?t=sb%2Fone%231").view).toBe("home");
    const home = { ...readLink(""), project: "sb" };
    expect(readLink(writeLink(home)).view).toBe("home");
    expect(readLink("?view=runs").view).toBe("run");
    // the old Waits for you tab is Home's list now, a picked project included
    expect(readLink("?view=waits").view).toBe("home");
    expect(readLink("?view=waits&project=sb")).toMatchObject({ view: "home", project: "sb" });
    expect(writeLink(readLink("?view=bogus"))).toBe("");
  });
});

describe("the sidebar's scope", () => {
  const tickets = [ticket("sb/one", 1), ticket("sb/two", 1), ticket("sk4te/main", 1)];
  const s = state(
    {
      agents: { "sb/one#9": agent("sb/one#9", { role: "worker", parent: "queue" }), s1: agent("s1", { project: "/work/sk4te" }) },
      questions: { a: question({ agent: "sb/one#9" }), b: question({ agent: "s1" }) },
    },
    {
      items: [
        item("sb/one#9", "running", { started: NOW - 60 }),
        item("sk4te/main#2", "running", { started: NOW - 60 }),
        item("sb/two#3", "failed", { ended: NOW - 10 }),
        item("sb/one#4", "done", { ended: NOW - 20 }),
        item("job-1", "queued", { kind: "job", project: "/work/sk4te", model: null, repo: "/work/sk4te", prompt: "p", hash: "h", name: "n", title: "t", created: NOW }),
      ],
    },
  );
  const ix = ticketIndex(tickets, s);
  const waits = waitsFor(s, tickets, ix, new Set());

  it("keeps what belongs to a project or one map, and everything when nothing is picked", () => {
    const keys = (scope: { project: string; map: string }): string[] => scopeItems(scope, s.queue.items).map((i) => i.key);
    expect(keys({ project: "", map: "" })).toHaveLength(5);
    expect(keys({ project: "sb", map: "" })).toEqual(["sb/one#9", "sb/two#3", "sb/one#4"]);
    expect(keys({ project: "sb", map: "sb/two" })).toEqual(["sb/two#3"]);
    // a job has a project but no map
    expect(keys({ project: "sk4te", map: "" })).toEqual(["sk4te/main#2", "job-1"]);
    expect(keys({ project: "sk4te", map: "sk4te/main" })).toEqual(["sk4te/main#2"]);
    expect(tickets.filter((t) => ticketInScope({ project: "sb", map: "" }, t))).toHaveLength(2);
  });

  it("narrows Waits for you, its count too; signed-out accounts show only unscoped", () => {
    expect(waits.count).toBe(3);
    const sb = scopeWaits(waits, { project: "sb", map: "" }, s);
    expect(sb.questions.map(([id]) => id)).toEqual(["a"]);
    expect(sb.failed.map((i) => i.key)).toEqual(["sb/two#3"]);
    expect(sb.done.map((i) => i.key)).toEqual(["sb/one#4"]);
    expect(sb.count).toBe(2);
    const one = scopeWaits(waits, { project: "sb", map: "sb/one" }, s);
    expect(one.count).toBe(1);
    expect(scopeWaits(waits, { project: "sk4te", map: "" }, s).questions.map(([id]) => id)).toEqual(["b"]);
  });
});

describe("tryOf", () => {
  it("names a later try of a queued or running ticket, never a first try or an ended one", () => {
    expect(tryOf({ tries: 2, state: "queued" })).toBe("try 3 of 5");
    expect(tryOf({ tries: 4, state: "running" })).toBe("try 5 of 5");
    expect(tryOf({ tries: 0, state: "running" })).toBe("");
    expect(tryOf({ tries: 5, state: "failed" })).toBe("");
  });
});

describe("a hub a field ahead of the page", () => {
  it("still draws the board: a key the contract does not know is dropped, a missing one still fails", () => {
    const file = JSON.parse(readFileSync(join(import.meta.dirname, "../../../contract/fixtures/state.json"), "utf8")) as { body: { queue: object } & Record<string, unknown> };
    // the fixture is the Python hub's answer; the server adds each item's links before the page sees it
    const linked = addLinks("GET /api/state", file.body, { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} }) as { queue: object };
    const ahead: Record<string, unknown> = { ...linked, queue: { ...linked.queue, mystery: 1 } };
    const s = parse("GET /api/state", 200, ahead) as State;
    expect(s.queue).not.toHaveProperty("mystery");
    expect(splitAgents(s).sessions).toBeDefined();
    expect(() => parse("GET /api/state", 200, { ...ahead, now: undefined })).toThrow(/does not match the contract/);
  });
});

describe("hubLines", () => {
  it("says how many hub changes wait and what they wait for", () => {
    expect(hubLines({ hub_update: { changes: 2, waits: "the worker on sb-workflow/engine#140", since: 1 } })).toEqual([
      { text: "hub update waiting: 2 changes, switches on when the worker on sb-workflow/engine#140 ends", bad: false },
    ]);
    expect(hubLines({ hub_update: { changes: 1, waits: null, since: 1 } })[0]?.text).toBe("hub update waiting: 1 change, switches on now");
  });
  it("names a switch that went back to the previous build", () => {
    const [l] = hubLines({ hub_pinned: { sha: "abc123456", to: "def456789", why: "its page did not answer (HTTP 502)", at: 1 } });
    expect(l).toEqual({ text: "hub update did not switch on (def456789): its page did not answer (HTTP 502). The hub runs the previous build abc123456; the next hub change tries again", bad: true });
  });
  it("names the failing queue loop with its start, count and error, and says nothing when it is fine (ticket 224)", () => {
    const since = new Date(2026, 11, 2, 0, 12).getTime() / 1000;
    const tick_error = { error: "KeyError: 'x'", passes: 5755, since };
    const lines = hubLines({ tick_error });
    expect(lines).toHaveLength(1);
    expect(lines[0]?.bad).toBe(true);
    expect(lines[0]?.text).toMatch(/^queue loop failing since .*12.*: KeyError: 'x' \(5755 passes in a row\)/);
    expect(hubLines({})).toEqual([]);
    expect(tickErrorLine(undefined)).toBeNull();
  });

  it("names each queue step that keeps failing, with its error", () => {
    const failing_steps = { start: { error: "KeyError: 'repo'", since: 1, asked: "q1" } };
    expect(hubLines({ failing_steps })).toEqual([{ text: "queue step start keeps failing: KeyError: 'repo'. The other steps go on", bad: true }]);
  });
  it("names each held repo, the step that keeps failing and where Retry is", () => {
    const repo_holds = { "/r/sk4te": { step: "start", error: "KeyError: 'tickets'", since: 1, key: "sk4te/m#4", asked: "q2" } };
    expect(hubLines({ repo_holds })).toEqual([{ text: "sk4te is held: the hub could not start: KeyError: 'tickets'. The other repos go on; Retry is on Home", bad: true }]);
  });
  it("says nothing when no hub change waits", () => {
    expect(hubLines({})).toEqual([]);
  });
});

describe("brokenBuilds", () => {
  const title = (k: string) => (k === "sk4te/party-playtest#1223" ? "A held lash drains energy" : k);
  it("names the broken files and the ticket that broke them, for a repo whose build is broken", () => {
    const builds = {
      "/Users/x/sk4te": { broken: true, errors_by: "sk4te/party-playtest#1223", errors: ["Assets/Tests/PlayMode/HeldCostsEnergyTests.cs(49,92): error CS0117: 'Lash' does not contain a definition for 'HitHeldSeconds'"] },
      "/Users/x/web": { green: "abc", errors: ["src/a.ts(1,1): error TS1"] },
    };
    expect(brokenBuilds(builds, title)).toEqual(["sk4te: the build is broken in HeldCostsEnergyTests.cs, since A held lash drains energy"]);
  });
  it("says nothing new starts while a build broken outside any ticket holds its repo", () => {
    const builds = { "/Users/x/sk4te": { errors_by: "sk4te/party-playtest#1178", held: { cmd: "python3 .sb/checks-compile.py", after: true, files: ["Assets/Tests/EditMode/FitMemoryTests.cs"], head: "abc", at: 1 } } };
    expect(brokenBuilds(builds, title)).toEqual(["sk4te: the build is broken in FitMemoryTests.cs, since sk4te/party-playtest#1178; nothing new starts until it builds again"]);
  });
  it("says nothing when no build is broken", () => {
    expect(brokenBuilds(undefined, title)).toEqual([]);
    expect(brokenBuilds({ "/r": { green: "abc" } }, title)).toEqual([]);
  });
});

describe("timeLeft", () => {
  it("says hours and minutes, and drops a part that is zero", () => {
    expect([0, 29, 60, 25 * 60, 3599, 7200, 7800, 90000].map(timeLeft)).toEqual(["under 1 min", "under 1 min", "1 min", "25 min", "1 h", "2 h", "2 h 10 min", "25 h"]);
  });
});
