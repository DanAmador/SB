/**
 * The board's grouping rules, pure: what goes in Questions, which sessions are yours, what is ready, queued,
 * running, done and failed. The views only draw what these return; board.test.ts pins every rule.
 */
import { SILENT, quietRun, statusKind, tallyStatus, workerHealth, type StatusCounts, type WorkerHealth } from "./status.ts";
import { TRIES_MAX, type AgentRow, type Build, type Installed, type Links, type MapTicket, type Message, type Question, type QueueItem, type State, type TicketRow } from "@sb-hub/contract";
import { bundleOf, bundleTitle } from "./bundle.ts";

/** A ticket's estimate when the queue's end is reckoned: 1.5 h. */
export const ESTIMATE = 5400;
/** Done shows what ended in the last 7 days; older items stay in the vault. */
export const WEEK = 7 * 86400;
/** An answered question stays on the board this long, so the click shows its result. */
export const ANSWERED_FOR = 20;

/** A map's title, else its name. */
export const mapTitle = (t: Pick<TicketRow, "map" | "map_title">): string => (t.map_title === "" ? t.map : t.map_title);
export const tkey = (t: Pick<TicketRow, "map" | "num">): string => `${t.map}#${String(t.num)}`;
/** A map's wayfinder project, as the hub names it: the folder prefix, else the name before a dash. */
export function projOf(map: string): string {
  const parts = map.split("/");
  return parts.length > 1 ? (parts[0] ?? "") : (map.split("-")[0] ?? "");
}
/** A path's last folder: the project of a session or a job. */
export const folder = (path: string | undefined): string => (path ?? "").split("/").filter(Boolean).pop() ?? "";
export const firstLine = (text: string | undefined): string =>
  (text ?? "").split("\n").map((l) => l.trim()).find(Boolean) ?? "";
const short = (id: string): string => id.slice(0, 6);
const tnum = (t: string): string => (/^\d+$/.test(t) ? `ticket ${t}` : t);

/** One label for an agent everywhere: its title, else its ticket, else its name, else a short id. */
export function agentLabel(a: AgentRow): string {
  return a.title ?? (a.ticket ? tnum(a.ticket) : undefined) ?? a.name ?? short(a.agent);
}

const RANK: Readonly<Record<string, number>> = { "needs you": 0, blocked: 0, "your turn": 1, working: 2, waiting: 2, idle: 3, done: 4 };
export const rank = (a: AgentRow): number => RANK[a.state ?? ""] ?? 2;
const byRank = (x: AgentRow, y: AgentRow): number => rank(x) - rank(y) || y.at - x.at;

export interface Agents {
  /** Your own sessions, the ones you run by hand: never queue workers, never a session's helpers. */
  readonly sessions: readonly AgentRow[];
  /** The queue's headless workers. */
  readonly workers: readonly AgentRow[];
  /** A session's own helpers, by the session's id. */
  readonly kids: ReadonlyMap<string, readonly AgentRow[]>;
}

export function splitAgents(state: Pick<State, "agents">): Agents {
  const all = Object.entries(state.agents).map(([id, a]) => ({ ...a, agent: a.agent || id }));
  const byId = new Map(all.map((a) => [a.agent, a]));
  const isQueueWorker = (a: AgentRow): boolean => a.role === "worker" && a.parent === "queue";
  const parentOf = (a: AgentRow): string | null => {
    if (a.role !== "worker" || a.parent === undefined) return null;
    const p = byId.get(a.parent);
    return p && p.role !== "worker" ? p.agent : null;
  };
  const kids = new Map<string, AgentRow[]>();
  for (const a of all) {
    const p = parentOf(a);
    if (p !== null) kids.set(p, [...(kids.get(p) ?? []), a].sort(byRank));
  }
  return {
    // only chats that joined the run show (ticket 170): one that never joined is not the board's business
    sessions: all.filter((a) => !isQueueWorker(a) && parentOf(a) === null && a.joined !== undefined).sort(byRank),
    workers: all.filter(isQueueWorker),
    kids,
  };
}

/** Who an id is: aliases resolve to the agent they report as. */
export function agentOf(state: Pick<State, "agents" | "aliases">, id: string): AgentRow | null {
  return state.agents[state.aliases[id] ?? id] ?? null;
}

// ---- the queue ----

export interface QueueView {
  readonly running: readonly QueueItem[];
  /** Queued items in the order they run. */
  readonly next: readonly QueueItem[];
  /** The queued tickets' keys, in order: what /api/queue/set takes. */
  readonly queuedKeys: readonly string[];
  /** Keys queued or running. */
  readonly live: ReadonlySet<string>;
  /** Tickets whose check could not run (exit 75): the commit is kept, the hub runs only the checks again. */
  readonly rechecking: readonly QueueItem[];
  /** Ended in the last week (done) or still on the list (failed, skipped), newest first; then the cleared ones. */
  readonly done: readonly QueueItem[];
  readonly doneCleared: readonly QueueItem[];
  readonly failed: readonly QueueItem[];
  readonly failedCleared: readonly QueueItem[];
}

export function queueView(state: Pick<State, "queue" | "now">): QueueView {
  const items = state.queue.items;
  const cleared = state.queue.cleared ?? [];
  const newest = (x: QueueItem, y: QueueItem): number => (y.ended ?? 0) - (x.ended ?? 0);
  const ended = (list: readonly QueueItem[], states: readonly string[], all: boolean): QueueItem[] =>
    list.filter((i) => states.includes(i.state) && (all || state.now - (i.ended ?? 0) < WEEK)).sort(newest);
  const next = items.filter((i) => i.state === "queued");
  return {
    running: items.filter((i) => i.state === "running"),
    next,
    queuedKeys: next.filter((i) => i.kind === "ticket").map((i) => i.key),
    live: new Set(items.filter((i) => i.state === "queued" || i.state === "running" || i.state === "checking" || i.state === "landing").map((i) => i.key)),
    rechecking: items.filter((i) => i.state === "recheck"),
    done: ended(items, ["done"], false),
    doneCleared: ended(cleared, ["done"], false),
    failed: ended(items, ["failed", "skipped"], true),
    failedCleared: ended(cleared, ["failed", "skipped"], false),
  };
}

/** The accounts the queue runs on tonight. */
export function poolOf(state: Pick<State, "queue">): string[] {
  const q = state.queue;
  return q.agents && q.agents.length > 0 ? [...q.agents] : q.agent !== null ? [q.agent] : [];
}

// ---- tickets ----

// a number is a ticket of the row's map; `<map>#<num>` one of another map; any other text names no ticket
const blockerKeyOf = (t: TicketRow, b: number | string): string | null =>
  typeof b === "number" ? `${t.map}#${String(b)}` : /^[^[\]|#]+#\d+$/.test(b) ? b : null;

const blockersOf = (t: TicketRow): (string | null)[] => t.blocked_by_open.map((b) => blockerKeyOf(t, b));
/** The keys of the open tickets `key` waits on; none when the ticket list does not have it. */
export const openBlockers = (key: string, byKey: ReadonlyMap<string, TicketRow>): string[] => {
  const t = byKey.get(key);
  return t === undefined ? [] : blockersOf(t).filter((b) => b !== null);
};

export interface TicketIndex {
  readonly byKey: ReadonlyMap<string, TicketRow>;
  readonly live: ReadonlySet<string>;
  readonly doneKeys: ReadonlySet<string>;
  /** Live keys in the queue's order: running first, then queued. */
  readonly order: ReadonlyMap<string, number>;
}
export function ticketIndex(tickets: readonly TicketRow[], state: Pick<State, "queue">): TicketIndex {
  const items = state.queue.items;
  return {
    byKey: new Map(tickets.map((t) => [tkey(t), t])),
    live: new Set(items.filter((i) => i.state === "queued" || i.state === "running" || i.state === "checking" || i.state === "landing").map((i) => i.key)),
    doneKeys: new Set(items.filter((i) => i.kind === "ticket" && i.state === "done").map((i) => i.key)),
    order: new Map(
      [...items.filter((i) => i.state === "running"), ...items.filter((i) => i.state === "queued")].map((i, n) => [i.key, n]),
    ),
  };
}

/** Can a ticket be queued: ready, or blocked only by tickets that are queued or can be queued too. */
export function addable(t: TicketRow, ix: TicketIndex, visited?: Set<string>): boolean {
  if (ix.doneKeys.has(tkey(t))) return false;
  const seen = visited ?? new Set([tkey(t)]);
  if (t.state === "ready") return true;
  if (t.state !== "blocked") return false;
  return blockersOf(t).every((k) => {
    if (k === null) return false;
    if (ix.live.has(k)) return true;
    const o = ix.byKey.get(k);
    if (!o || seen.has(k)) return false;
    seen.add(k);
    return addable(o, ix, seen);
  });
}

/** What the hub's `not ready` means for a ticket, by its reason: its own missing Done when, a ticket in front of it
 * that cannot run (stuck), or another reason of its own (sbqueue.classify, not_ready). */
export function notReady(reason: string): "no Done when" | "stuck" | "not ready" {
  if (reason === "no done-when" || reason.startsWith("it has no Done when")) return "no Done when";
  return reason.startsWith("behind ") ? "stuck" : "not ready";
}

/**
 * The tickets 'Queue this map' would take (sbqueue.map_queueable): each open ticket of the map that is not in line or
 * at work and is ready, or waits only on tickets that are in line, at work or taken too. A ticket with no checks is
 * taken; one the hub calls not ready is not, nor one behind a ticket of another map that is not in line.
 */
export function mapTake(map: string, tickets: readonly TicketRow[], ix: TicketIndex): string[] {
  const rows = tickets.filter((t) => t.map === map && !ix.live.has(tkey(t)) && !ix.doneKeys.has(tkey(t)));
  const take = new Set<string>();
  for (let size = -1; size !== take.size;) {
    size = take.size;
    for (const t of rows) {
      const waits = t.state === "blocked" && blockersOf(t).every((k) => k !== null && (ix.live.has(k) || take.has(k)));
      if (t.state === "ready" || waits) take.add(tkey(t));
    }
  }
  return [...take];
}

/** A ticket and the open tickets it waits on that are not queued yet, blockers first. */
export function withBlockers(key: string, ix: TicketIndex, acc?: string[]): string[] {
  const out = acc ?? [];
  if (out.includes(key)) return out;
  const t = ix.byKey.get(key);
  if (t) for (const b of blockersOf(t)) if (b !== null && !ix.live.has(b)) withBlockers(b, ix, out);
  out.push(key);
  return out;
}

/** The titles a ticket still waits on. */
export function blockerTitles(t: TicketRow, ix: TicketIndex): string[] {
  return t.blocked_by_open.map((b) => {
    const k = blockerKeyOf(t, b);
    return (k === null ? undefined : ix.byKey.get(k)?.title) ?? (typeof b === "number" ? `ticket ${String(b)}` : b);
  });
}

/** The Queue's search: words over project, map and title, a project, a map, and which open tickets. */
export interface Find {
  readonly q: string;
  readonly p: string;
  readonly m: string;
  readonly s: Show;
}
export const SHOWS = ["ready", "waits", "later"] as const;
export type Show = (typeof SHOWS)[number];

/** Which list an open ticket is in: can run, needs a decision, not yet; null while it is queued or running. */
export function showOf(t: TicketRow, ix: TicketIndex): Show | null {
  if (ix.live.has(tkey(t))) return null;
  if (t.state === "waits for you") return "waits";
  return addable(t, ix) ? "ready" : "later";
}

/** Open tickets that match every word typed, the chosen project and map, and the chosen list, in map order. */
export function searchTickets(tickets: readonly TicketRow[], ix: TicketIndex, f: Find): TicketRow[] {
  const words = f.q.toLowerCase().split(/\s+/).filter(Boolean);
  return tickets.filter((t) => {
    if (f.p && projOf(t.map) !== f.p) return false;
    if (f.m && t.map !== f.m) return false;
    if (showOf(t, ix) !== f.s) return false;
    const hay = `${projOf(t.map)} ${t.map} ${mapTitle(t)} ${t.title} ${String(t.num)}`.toLowerCase();
    return words.every((w) => hay.includes(w));
  });
}

/** How many open tickets each list holds under the same words, project and map. */
export function showCounts(tickets: readonly TicketRow[], ix: TicketIndex, f: Omit<Find, "s">): Readonly<Record<Show, number>> {
  return { ready: searchTickets(tickets, ix, { ...f, s: "ready" }).length, waits: searchTickets(tickets, ix, { ...f, s: "waits" }).length, later: searchTickets(tickets, ix, { ...f, s: "later" }).length };
}

/** The projects and maps the filters offer: every project with an open ticket; the maps of the chosen one. */
export function filterOptions(tickets: readonly TicketRow[], f: Pick<Find, "p" | "m">): { projects: string[]; maps: [string, string][] } {
  const projects = new Set(tickets.map((t) => projOf(t.map)));
  if (f.p) projects.add(f.p);
  const maps = new Map<string, string>();
  for (const t of tickets) if (!f.p || projOf(t.map) === f.p) maps.set(t.map, mapTitle(t));
  if (f.m && !maps.has(f.m)) maps.set(f.m, f.m);
  return { projects: [...projects].sort(), maps: [...maps].sort((x, y) => x[1].localeCompare(y[1])) };
}

// ---- the ticket table ----

/** The words a row's state shows, in the order the chips and the state sort use. */
export const ROW_STATES = ["can run now", "can run after another", "queued", "running", "needs a decision", "no checks", "no Done when", "not ready", "claimed", "stuck behind another", "done", "out of scope"] as const;
export type RowState = (typeof ROW_STATES)[number];
/** A page of the table holds this many rows; more are paged. */
export const PAGE = 200;

/** One ticket as the table shows it: a map's ticket, finished or not, or an open ticket from any map. */
export interface TableRow {
  readonly key: string;
  readonly map: string;
  readonly mapTitle: string;
  readonly num: number;
  readonly title: string;
  readonly type: string;
  readonly state: RowState;
  /** 1-based place among the queued tickets, or null. */
  readonly place: number | null;
  readonly priority: string | null;
  readonly tier: string;
  readonly links: Links | undefined;
}

/** The queued keys in order and the running ones: what a row's state is read against. */
export interface Live {
  readonly queued: readonly string[];
  readonly running: ReadonlySet<string>;
}
export const liveOf = (state: Pick<State, "queue">): Live => ({
  queued: state.queue.items.filter((i) => i.state === "queued").map((i) => i.key),
  running: new Set(state.queue.items.filter((i) => i.state === "running").map((i) => i.key)),
});

/** The one state an open ticket shows. "Can run" is split: now (nothing it waits on) and after another. */
export function openState(t: TicketRow, ix: TicketIndex, live: Live): { state: RowState; place: number | null } {
  const key = tkey(t);
  if (live.running.has(key)) return { state: "running", place: null };
  const at = live.queued.indexOf(key);
  if (at >= 0) return { state: "queued", place: at + 1 };
  if (ix.doneKeys.has(key)) return { state: "done", place: null };
  if (t.state === "waits for you") return { state: "needs a decision", place: null };
  if (t.status === "claimed" || t.state === "claimed") return { state: "claimed", place: null };
  if (t.state === "not ready") {
    const why = notReady(t.reason);
    return { state: why === "stuck" ? "stuck behind another" : why, place: null };
  }
  if (!addable(t, ix)) return { state: "stuck behind another", place: null };
  if (t.checks.length === 0) return { state: "no checks", place: null };
  return { state: t.state === "ready" ? "can run now" : "can run after another", place: null };
}

export function rowOfTicket(t: TicketRow, ix: TicketIndex, live: Live): TableRow {
  const { state, place } = openState(t, ix, live);
  return { key: tkey(t), map: t.map, mapTitle: mapTitle(t), num: t.num, title: t.title, type: t.type, state, place, priority: t.priority, tier: t.tier, links: t.links };
}

/** A ticket of one map's route: finished and left-out ones from their status, open ones as the board reads them. */
export function rowOfMapTicket(map: string, title: string, hasChecks: boolean, t: MapTicket, ix: TicketIndex, live: Live): TableRow {
  const key = `${map}#${String(t.num)}`;
  const open = ix.byKey.get(key);
  const base = { key, map, mapTitle: title === "" ? map : title, num: t.num, title: t.title, type: t.type, priority: t.priority, tier: t.tier, links: t.links };
  if (t.status === "resolved" || t.state === "done") return { ...base, state: "done", place: null };
  if (t.status === "out-of-scope" || t.state === "out of scope") return { ...base, state: "out of scope", place: null };
  if (open) return { ...rowOfTicket(open, ix, live), links: t.links };
  const state: RowState = t.status === "claimed" ? "claimed" : t.place !== null ? "queued" : t.state === "waits for you" ? "needs a decision" : t.state === "ready" ? (hasChecks ? "can run now" : "no checks") : t.state === "not ready" ? "not ready" : "stuck behind another";
  return { ...base, state, place: t.place };
}

export interface TableFilter {
  readonly q: string;
  readonly state: string;
  readonly type: string;
  readonly priority: string;
}
export type Facet = "state" | "type" | "priority";
/** A priority is a letter; a ticket without one shows as this. */
export const NO_PRIORITY = "none";
const facetOf = (r: TableRow, f: Facet): string => (f === "priority" ? (r.priority ?? NO_PRIORITY) : r[f]);

/** Rows that match every word typed (over map, title and number) and every chosen state, type and priority; `skip` leaves one facet out. */
export function filterRows(rows: readonly TableRow[], f: TableFilter, skip?: Facet): TableRow[] {
  const words = f.q.toLowerCase().split(/\s+/).filter(Boolean);
  return rows.filter((r) => {
    for (const k of ["state", "type", "priority"] as const) if (k !== skip && f[k] !== "" && facetOf(r, k) !== f[k]) return false;
    const hay = `${r.map} ${r.mapTitle} ${r.title} ${String(r.num)}`.toLowerCase();
    return words.every((w) => hay.includes(w));
  });
}

/** How many rows each chip holds: a facet counts under the words and the other two facets, never its own choice. */
export function chipCounts(rows: readonly TableRow[], f: TableFilter): Readonly<Record<Facet, ReadonlyMap<string, number>>> {
  const one = (facet: Facet): Map<string, number> => {
    const m = new Map<string, number>();
    for (const r of filterRows(rows, f, facet)) m.set(facetOf(r, facet), (m.get(facetOf(r, facet)) ?? 0) + 1);
    return m;
  };
  return { state: one("state"), type: one("type"), priority: one("priority") };
}

export const SORTS = ["title", "map", "type", "state", "priority", "tier"] as const;
export type Sort = (typeof SORTS)[number];
/** A sort as the link holds it: a column, "-" before it for descending, "" for the map's own order. */
export function parseSort(v: string): { by: Sort; desc: boolean } | null {
  const desc = v.startsWith("-");
  const by = SORTS.find((s) => s === (desc ? v.slice(1) : v));
  return by === undefined ? null : { by, desc };
}
/** A click on a column: ascending, then descending, then the map's own order. */
export function nextSort(now: string, by: Sort): string {
  const cur = parseSort(now);
  if (cur?.by !== by) return by;
  return cur.desc ? "" : `-${by}`;
}
const sortKey = (r: TableRow, by: Sort): string | number => {
  switch (by) {
    case "title": return r.title.toLowerCase();
    case "map": return r.mapTitle.toLowerCase();
    case "type": return r.type;
    case "state": return ROW_STATES.indexOf(r.state) * 1000 + (r.place ?? 0);
    case "priority": return r.priority === null ? "zzzz" : r.priority.toLowerCase();
    case "tier": return r.tier;
  }
};
/** A sorted copy; a stable sort, so equal rows keep the map's order. */
export function sortRows(rows: readonly TableRow[], sort: string): TableRow[] {
  const s = parseSort(sort);
  if (s === null) return [...rows];
  const sign = s.desc ? -1 : 1;
  return rows
    .map((r, n) => [r, n] as const)
    .sort(([a, i], [b, j]) => {
      const x = sortKey(a, s.by);
      const y = sortKey(b, s.by);
      const c = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y), undefined, { numeric: true });
      return c !== 0 ? c * sign : i - j;
    })
    .map(([r]) => r);
}

/** The rows of one page, and how many pages there are; a page past the end is the last. */
export function pageOf<T>(rows: readonly T[], page: number): { rows: T[]; page: number; pages: number } {
  const pages = Math.max(1, Math.ceil(rows.length / PAGE));
  const at = Math.min(Math.max(1, page), pages);
  return { rows: rows.slice((at - 1) * PAGE, at * PAGE), page: at, pages };
}

// ---- queue items ----

/** A title, never a bare id: the ticket's own, else what the hub stored, else its map and number. */
/** One line per repo whose build is broken: "sk4te: the build is broken in HeldCostsEnergyTests.cs, since <the
 * ticket that broke it>" while a landing that broke it could not be backed out, or "... nothing new starts until it
 * builds again" while it is broken outside any ticket's files and holds its tickets. */
export function brokenBuilds(builds: Readonly<Record<string, Build>> | undefined, title: (key: string) => string): string[] {
  return Object.entries(builds ?? {})
    .filter(([, b]) => b.broken === true || b.held !== undefined)
    .map(([repo, b]) => {
      const named = b.held?.files ?? (b.errors ?? []).map((e) => e.split("(")[0] ?? e);
      const files = [...new Set(named.map((f) => f.split("/").pop() ?? f))];
      const since = b.errors_by ? `, since ${title(b.errors_by)}` : "";
      const held = b.held !== undefined && b.broken !== true ? "; nothing new starts until it builds again" : "";
      return `${repo.split("/").pop() ?? repo}: the build is broken in ${files.length > 0 ? files.join(", ") : "files the hub could not name"}${since}${held}`;
    });
}

/** The Run tab's lines about the hub itself: landed changes waiting to switch on and a switch that failed and left
 * the hub on the previous build (ticket 135), each step of the queue loop that keeps failing (ticket 239), and each
 * repo held because one of its steps keeps failing (ticket 223). Its fields are the contract's Queue.hub_update,
 * Queue.hub_pinned, Queue.failing_steps and Queue.repo_holds, typed here too so the board
 * builds against a contract package linked from an older checkout. */
export interface HubFields {
  hub_update?: { changes: number; waits: string | null; since: number } | undefined;
  hub_pinned?: { sha: string; to: string | null; why: string; at: number } | undefined;
  failing_steps?: Record<string, { error: string; since: number; asked: string | null }> | undefined;
  repo_holds?: Record<string, { step: string; error: string; since: number; key: string | null; asked: string | null }> | undefined;
  tick_error?: { error: string; passes: number; since: number } | undefined;
}

/** The queue loop's failing passes (ticket 224): one line naming since when, how long and the error; null while the
 * last pass was fine. Queue.tick_error in the contract. */
export function tickErrorLine(e: HubFields["tick_error"]): { title: string; detail: string } | null {
  if (e === undefined) return null;
  return {
    title: `queue loop failing since ${hm(e.since)}`,
    detail: `${e.error} (${e.passes === 1 ? "1 pass" : `${String(e.passes)} passes`} in a row). Nothing starts, ends or lands until it is fixed`,
  };
}
export function hubLines(queue: HubFields): { text: string; bad: boolean }[] {
  const out: { text: string; bad: boolean }[] = [];
  const failing = tickErrorLine(queue.tick_error);
  if (failing !== null) out.push({ text: `${failing.title}: ${failing.detail}`, bad: true });
  const u = queue.hub_update;
  if (u !== undefined && u.changes > 0) {
    const n = u.changes === 1 ? "1 change" : `${String(u.changes)} changes`;
    out.push({ text: `hub update waiting: ${n}, ${u.waits === null ? "switches on now" : `switches on when ${u.waits} ends`}`, bad: false });
  }
  if (queue.hub_pinned !== undefined) {
    const { sha, to, why } = queue.hub_pinned;
    const tried = to === null ? "" : ` (${to})`;
    out.push({ text: `hub update did not switch on${tried}: ${why}. The hub runs the previous build ${sha}; the next hub change tries again`, bad: true });
  }
  for (const [step, f] of Object.entries(queue.failing_steps ?? {})) {
    out.push({ text: `queue step ${step} keeps failing: ${f.error}. The other steps go on`, bad: true });
  }
  for (const [repo, h] of Object.entries(queue.repo_holds ?? {})) {
    out.push({ text: `${repo.split("/").pop() ?? repo} is held: the hub could not ${h.step}: ${h.error}. The other repos go on; Retry is on Home`, bad: true });
  }
  return out;
}

export function itemTitle(i: QueueItem, t: TicketRow | null | undefined): string {
  const b = bundleOf(i); // a bundle's row is named for the bundle, not its first ticket (ticket 118)
  if (b !== null) return bundleTitle(b);
  if (t) return t.title;
  if (i.title) return i.title;
  if (i.kind === "job") return i.name || "job";
  const m = /^(.*)#(\d+)$/.exec(i.key);
  return m ? `${m[1] ?? ""} ticket ${m[2] ?? ""}` : i.key;
}
export function itemProject(i: QueueItem, t: TicketRow | null | undefined): string {
  if (i.kind === "job") return folder(i.project) || i.project;
  return projOf(t ? t.map : (i.key.split("#")[0] ?? ""));
}
export const itemMap = (i: QueueItem): string => (i.kind === "job" ? "" : i.key.replace(/#\d+$/, ""));

/** Can a failed ticket be ticked again: its ticket is still open, it is not live, and it is not done since. */
export function canTickAgain(i: QueueItem, ix: TicketIndex): boolean {
  return i.kind === "ticket" && i.state !== "done" && ix.byKey.has(i.key) && !ix.live.has(i.key) && !ix.doneKeys.has(i.key);
}

/** One map's finish: when its last queued ticket should end, and how that was worked out. */
export interface MapEta {
  /** The map's key; "" for jobs. */
  readonly map: string;
  readonly end: number;
  readonly queued: number;
  /** Minutes each of its tickets is reckoned at. */
  readonly minutes: number;
  /** True when the minutes come from tickets of this map that finished; false for the flat 90. */
  readonly measured: boolean;
  readonly atOnce: number;
}

const median = (xs: readonly number[]): number => {
  const s = [...xs].sort((a, b) => a - b);
  const m = s.length >> 1;
  return s.length % 2 === 1 ? (s[m] ?? 0) : ((s[m - 1] ?? 0) + (s[m] ?? 0)) / 2;
};

/**
 * When each map should finish. A queued ticket takes its map's median run_minutes of finished tickets (90 minutes
 * when the map has none). Each repo runs its items at its at-once limit, in queue order; repos run side by side.
 */
export function mapEtas(state: State, ix: TicketIndex | null): MapEta[] {
  const items = state.queue.items;
  const live = items.filter((i) => i.state === "running" || i.state === "queued");
  const out: MapEta[] = [];
  const minutesOf = (map: string): { minutes: number; measured: boolean } => {
    const took = items.filter((i) => (i.state === "done" || i.state === "landed") && itemMapKey(i) === map && i.spend !== undefined && i.spend.run_minutes > 0).map((i) => i.spend?.run_minutes ?? 0);
    return took.length > 0 ? { minutes: median(took), measured: true } : { minutes: ESTIMATE / 60, measured: false };
  };
  const byRepo = new Map<string, QueueItem[]>();
  for (const i of live) {
    const t = ix?.byKey.get(i.key);
    const r = i.repo ?? t?.repo ?? (itemProject(i, t) || i.key);
    byRepo.set(r, [...(byRepo.get(r) ?? []), i]);
  }
  const ends = new Map<string, number>();
  const queuedBy = new Map<string, number>();
  for (const [repo, list] of byRepo) {
    const atOnce = Math.max(1, state.queue.repos?.[repo]?.at_once ?? 1);
    const lanes: number[] = Array.from({ length: atOnce }, () => state.now);
    const take = (): number => lanes.indexOf(Math.min(...lanes));
    const run = list.filter((i) => i.state === "running");
    run.forEach((i) => {
      const secs = minutesOf(itemMapKey(i)).minutes * 60;
      const end = Math.max(state.now, (i.started ?? state.now) + secs);
      lanes[take()] = end;
      ends.set(itemMapKey(i), Math.max(ends.get(itemMapKey(i)) ?? 0, end));
    });
    for (const i of list.filter((x) => x.state === "queued")) {
      const m = itemMapKey(i);
      const l = take();
      const end = (lanes[l] ?? state.now) + minutesOf(m).minutes * 60;
      lanes[l] = end;
      ends.set(m, Math.max(ends.get(m) ?? 0, end));
      queuedBy.set(m, (queuedBy.get(m) ?? 0) + 1);
    }
    for (const i of list) {
      const m = itemMapKey(i);
      if (!out.some((e) => e.map === m)) out.push({ map: m, end: 0, queued: 0, ...minutesOf(m), atOnce });
    }
  }
  return out.map((e) => ({ ...e, end: ends.get(e.map) ?? 0, queued: queuedBy.get(e.map) ?? 0 })).sort((a, b) => a.end - b.end);
}

/** The accounts' worker slots (2 for an account with a learned cost, else 1; never more than its own limit). */
const slotsOf = (state: State): number =>
  poolOf(state)
    .map((n) => state.installed[n])
    .filter((e): e is Installed => e !== undefined && e.login !== "expired")
    .reduce((n, e) => n + Math.min(e.max ?? 2, e.costs && Object.keys(e.costs).length > 0 ? 2 : 1), 0);

/**
 * When the queue should end: the later map's end, but not before the accounts' slots could work through it all. 0, so
 * no time is shown, with nothing queued or once the run is stopping: nothing new starts, and the time would only creep.
 */
export function endsAt(state: State, ix: TicketIndex | null, stopping = false): number {
  const etas = mapEtas(state, ix);
  if (stopping || !etas.some((e) => e.queued > 0)) return 0;
  const end = Math.max(state.now, ...etas.map((e) => e.end));
  const slots = slotsOf(state);
  if (slots === 0) return end;
  const work = etas.reduce((n, e) => n + e.queued * e.minutes * 60, 0);
  return Math.max(end, state.now + work / slots);
}

/** The installed accounts the owner has not hidden. */
export const shownAccounts = (state: Pick<State, "installed">): [string, Installed][] => Object.entries(state.installed).filter(([, e]) => e.hidden !== true);

/** An account's state in words, for the toolbar. */
export function accountState(name: string, e: Installed, state: State): { tone: "out" | "run" | "lim" | "ok"; words: string } {
  if (e.login === "expired") return { tone: "out", words: "signed out" };
  if (state.queue.items.some((i) => i.state === "running" && i.runner === name)) return { tone: "run", words: "running" };
  if ((e.limited_until ?? 0) > state.now) {
    const until = e.limited_until ?? 0;
    const sameDay = new Date(until * 1000).toDateString() === new Date(state.now * 1000).toDateString();
    const when = sameDay ? hm(until) : `${new Date(until * 1000).toLocaleDateString(undefined, { weekday: "short" })} ${hm(until)}`;
    return { tone: "lim", words: `limited until ${when}` };
  }
  return { tone: "ok", words: "signed in" };
}
/** The share of its 5-hour window an account has used, while that window lasts. */
export function usageOf(e: Installed, now: number): { pct: number; resets: number } | null {
  const u = e.usage;
  return u && (u.five_hour_resets ?? 0) > now ? { pct: Math.round(100 * u.five_hour), resets: u.five_hour_resets ?? 0 } : null;
}

// ---- runs ----

/** A worker silent this long turns amber. */
export { SILENT };
/** The `runner` of a running item that is one of the owner's chats working on a ticket, not a queue worker. */
export const CHAT_RUNNER = "chat";
/** The session that works on a running item: a queue worker goes by the item's key, a chat by its own id. */
export const sessionOf = (i: QueueItem): string => (i.runner === CHAT_RUNNER && i.agent !== null ? i.agent : i.key);
/** Who works on an item: its account, else the run's, or "in a chat". */
export const accountOf = (i: QueueItem, queueAgent: string | null | undefined): string => (i.runner === CHAT_RUNNER ? "in a chat" : (i.runner ?? i.agent ?? queueAgent ?? ""));

/** A running row's worker, as the one worker-health function reads it. */
export type RunTone = WorkerHealth;
export interface RunRow {
  readonly item: QueueItem;
  readonly ticket: TicketRow | undefined;
  readonly title: string;
  readonly map: string;
  /** The map's short name: its titles run a sentence long. */
  readonly mapName: string;
  readonly project: string;
  readonly account: string;
  /** Seconds since it started. */
  readonly runFor: number;
  /** Its last action in words, and when it reported it. */
  readonly last: string;
  readonly lastAt: number;
  readonly tone: RunTone;
  /** Why its worker looks stuck (the hub reads it off the worker's trail), or null. */
  readonly stuck: { readonly why: string; readonly since: number } | null;
}

// stuck and silent are both amber: both ask for a look, the longer-running first
const TONE_ORDER: Readonly<Record<RunTone, number>> = { blocked: 0, stuck: 1, silent: 1, running: 2, finished: 3 };

/** One row per worker run: blocked first, then the stuck and the silent ones, then the rest; each by how long it has run. */
export function runRows(state: State, ix: TicketIndex): RunRow[] {
  return state.queue.items
    .filter((i) => i.state === "running")
    .map((i): RunRow => {
      const t = ix.byKey.get(i.key);
      const a = agentOf(state, sessionOf(i));
      const started = i.started ?? state.now;
      const lastAt = Math.max(a?.at ?? started, started);
      const stuck = a?.stuck ?? null;
      const tone = workerHealth(a, started, state.now);
      const map = t?.map ?? itemMap(i);
      return {
        item: i,
        ticket: t,
        title: itemTitle(i, t),
        map,
        mapName: map.split("/").pop() ?? "",
        project: itemProject(i, t),
        account: accountOf(i, state.queue.agent),
        runFor: state.now - started,
        last: (a?.note ?? firstLine(i.note)) || "starting",
        lastAt,
        tone,
        stuck,
      };
    })
    .sort((x, y) => TONE_ORDER[x.tone] - TONE_ORDER[y.tone] || y.runFor - x.runFor);
}

/** The local midnight before an epoch. */
export function dayStart(now: number): number {
  const d = new Date(now * 1000);
  d.setHours(0, 0, 0, 0);
  return d.getTime() / 1000;
}

/** The state with the cleared items GET /api/history gave (none yet: as the hub sent it). */
export const withCleared = (state: State, cleared: readonly QueueItem[] | undefined): State =>
  cleared === undefined ? state : { ...state, queue: { ...state.queue, cleared: [...cleared] } };

/** Runs that ended today, on the list or cleared from it, newest first. */
export function endedToday(state: Pick<State, "queue" | "now">): QueueItem[] {
  const from = dayStart(state.now);
  const seen = new Set<string>();
  return [...state.queue.items, ...(state.queue.cleared ?? [])]
    .filter((i) => (i.state === "done" || i.state === "failed" || i.state === "skipped") && (i.ended ?? 0) >= from)
    .filter((i) => {
      const k = seenKey(i);
      if (seen.has(k)) return false;
      seen.add(k);
      return true;
    })
    .sort((x, y) => (y.ended ?? 0) - (x.ended ?? 0));
}

// ---- waits for you ----

/**
 * A run whose work landed but whose second pass said partly or not met after its last try. The hub keeps it as
 * failed, but nothing broke: its commit is in the code and it waits for the owner's look, not for a fix.
 */
export const landedShort = (i: Pick<QueueItem, "state" | "landed_at">): boolean => statusKind(i) === "landed";

/** One ended run, once: what "Looks good" and "Set aside" remember. */
export const seenKey = (i: Pick<QueueItem, "key" | "ended">): string => `${i.key}@${String(i.ended ?? 0)}`;

export interface Waits {
  /** Open questions first by deadline, then ones answered in the last 20 s. */
  readonly questions: readonly (readonly [string, Question])[];
  /** Failed or skipped runs still on the list, newest first; not those skipped because their ticket closed. */
  readonly failed: readonly QueueItem[];
  /** Runs done in the last week, newest first. */
  readonly done: readonly QueueItem[];
  /** Open tickets in state "waits for you": design work a worker cannot do. */
  readonly tickets: readonly TicketRow[];
  readonly signedOut: readonly string[];
  readonly badWidgets: readonly { project: string; panel: string; label: string; value: string }[];
  /**
   * The Home tab's count, the page's only alarm: open questions, failed runs, accounts signed out and failing
   * widgets. Design tickets are listed but not counted: there are dozens and they wait days, not minutes. A ticket
   * stopped only behind a failed one is part of that one's row, so it is not counted either.
   */
  readonly count: number;
}

/** One failed run, with the tickets stopped only because they wait on it. */
export interface FailedRow {
  readonly item: QueueItem;
  readonly behind: readonly QueueItem[];
}

/** The note hub_supervisor gives a ticket it skips behind a failed one (its STUCK_BEHIND); the group is that one's key. */
const STUCK_BEHIND = /^blocked: after .*\(([^\s(),]+#\d+), [^()]*\): the map is stuck on it$/;

/**
 * The failed runs as rows: a ticket the hub stopped only because it waits on another one here goes under that one,
 * through any chain between them. With the one it waits on not in the list, it keeps a row of its own.
 */
export function foldBehind(failed: readonly QueueItem[]): FailedRow[] {
  const byKey = new Map(failed.map((i) => [i.key, i]));
  const over = (i: QueueItem): QueueItem | undefined => (i.state === "skipped" ? byKey.get(STUCK_BEHIND.exec(firstLine(i.note))?.[1] ?? "") : undefined);
  const behind = new Map<string, QueueItem[]>();
  const rows: QueueItem[] = [];
  for (const i of failed) {
    let root = i;
    const had = new Set([i.key]);
    for (let up = over(root); up !== undefined; up = over(root)) {
      if (had.has(up.key)) { root = i; break; } // a loop has no top: the row stays its own
      had.add(up.key);
      root = up;
    }
    if (root === i) rows.push(i);
    else behind.set(root.key, [...(behind.get(root.key) ?? []), i]);
  }
  return rows.map((item) => ({ item, behind: behind.get(item.key) ?? [] }));
}

const valueOf = (w: object): string => {
  const v = (w as { value?: unknown }).value;
  return typeof v === "string" || typeof v === "number" ? String(v) : "";
};

/** What waits for the owner; Home lists it. Runs already looked at (seen) are left out. */
export function waitsFor(state: State, tickets: readonly TicketRow[] | null, ix: TicketIndex, seen: ReadonlySet<string>): Waits {
  const questions = Object.entries(state.questions)
    .filter(([, q]) => q.answer === null || state.now - (q.answered ?? 0) < ANSWERED_FOR)
    .sort(([, x], [, y]) => Number(x.answer !== null) - Number(y.answer !== null) || x.deadline - y.deadline);
  const qv = queueView(state);
  const fresh = (i: QueueItem): boolean => !seen.has(seenKey(i));
  // A run skipped because its ticket closed asks nothing of the owner: it stays in History, not here.
  const ended = qv.failed.filter((i) => fresh(i) && !(i.state === "skipped" && i.note.startsWith("no longer open")));
  // an outcome that asks nothing stays out; a ticket only waiting behind one that does stays, folded under it
  const waits = new Set(foldBehind(ended).filter((r) => !quietRun(r.item)).flatMap((r) => [r.item, ...r.behind]));
  const failed = ended.filter((i) => waits.has(i));
  const done = qv.done.filter(fresh);
  const waiting = (tickets ?? []).filter((t) => t.state === "waits for you" && !ix.live.has(tkey(t)));
  const badWidgets: Waits["badWidgets"][number][] = [];
  for (const [project, panels] of Object.entries(state.providers)) {
    for (const p of panels) {
      for (const w of p.widgets) {
        if ((w as { level?: unknown }).level === "bad") badWidgets.push({ project, panel: p.title, label: w.label ?? "", value: valueOf(w) });
      }
    }
  }
  const signedOut = shownAccounts(state).filter(([, e]) => e.login === "expired").map(([n]) => n);
  const open = questions.filter(([, q]) => q.answer === null).length;
  return {
    questions,
    failed,
    done,
    tickets: waiting,
    signedOut,
    badWidgets,
    count: open + foldBehind(failed).length + signedOut.length + badWidgets.length,
  };
}

/** The ended runs not looked at yet, counted by the one status function, as every other count of a run is. */
export const waitsCounts = (w: Pick<Waits, "failed" | "done">): StatusCounts => tallyStatus([...w.failed, ...w.done]);

/** Why a run failed or was skipped, in plain words; the raw note stays one click away. */
/** "try 3 of 5" on a ticket queued again or running after a failed try; "" on its first try or once it ended. One the owner sent
 * on (Finish it) is outside that count. */
export function tryOf(i: Pick<QueueItem, "tries" | "state"> & { readonly finish?: boolean | undefined }): string {
  if (i.finish === true) return i.state === "queued" || i.state === "running" ? "one more try" : "";
  return i.tries > 0 && (i.state === "queued" || i.state === "running") ? `try ${String(i.tries + 1)} of ${String(TRIES_MAX)}` : "";
}

const REASON_MAX = 200;

export function plainReason(i: Pick<QueueItem, "note" | "state"> & Partial<Pick<QueueItem, "landed_at" | "verdict">>): string {
  const first = firstLine(i.note);
  if (first.startsWith("UNREVIEWED:")) return "its work landed but its review could not start; Recheck runs it again";
  // landed and failed is not always the review's doing: a ticket that would not close, or a review that never ran
  if (landedShort(i) && (i.verdict === "partly" || i.verdict === "not met" || first.startsWith("judged "))) {
    const unmet = /^judged [^:]+: (.+)$/.exec(first)?.[1];
    const text = `its work landed; the review found it ${i.verdict === "not met" ? "not done" : "partly done"}${unmet ? `: ${unmet}` : ""}`;
    return text.length > REASON_MAX ? `${text.slice(0, REASON_MAX - 1).trimEnd()}…` : text;
  }
  if (!first) return i.state === "skipped" ? "skipped, no reason recorded" : "no reason recorded";
  if (first.startsWith("needs you: ")) return first.slice("needs you: ".length, REASON_MAX);
  if (first.startsWith("no commit after ")) return "ended without a commit";
  const check = /^check failed: (.+)$/.exec(first);
  if (check) {
    const cmd = (check[1] ?? "").trim();
    if (cmd.startsWith("/") || cmd.startsWith("~")) {
      const name = (cmd.split(/\s/)[0] ?? "").split("/").pop()?.replace(/\.[a-z]+$/i, "").replace(/[-_]+/g, " ") ?? cmd;
      return `the ${name} check failed`;
    }
    return `${cmd} failed`;
  }
  const outside = /^commits since the start touch files outside the ticket's paths: (.+)$/.exec(first);
  if (outside) {
    const n = (outside[1] ?? "").split(",").filter((x) => x.trim()).length;
    return n === 1 ? "it changed a file outside its list" : `it changed ${String(n)} files outside its list`;
  }
  const land = /^could not land: .*conflict.* in (\S+)$/.exec(first);
  if (land) return `its commits conflict with the branch in ${(land[1] ?? "").split("/").pop() ?? ""}`;
  const after = /^blocked: after (.+)$/.exec(first);
  if (after) return `waited on “${after[1] ?? ""}”`;
  if (first.startsWith("claimed: ")) return "someone else had claimed it";
  const gone = /^no longer open: (dropped|resolved|closed): (.+)$/.exec(first);
  if (gone) {
    const why = `its ticket was ${gone[1] ?? ""} while it waited: ${gone[2] ?? ""}`;
    return why.length > 140 ? `${why.slice(0, 139)}…` : why;
  }
  if (first.startsWith("no longer open")) return "its ticket was closed after it was queued";
  return first.length > 140 ? `${first.slice(0, 139)}…` : first;
}

// ---- messages ----

/** Messages queued for an id and not delivered yet. */
export function pendingFor(messages: Readonly<Record<string, Message>>, id: string): [string, Message][] {
  return Object.entries(messages).filter(([, m]) => m.to === id && m.delivered === null && m.lost === undefined);
}
/** When a queued message lands, by the receiver's state. */
export function whenDelivered(a: AgentRow | null): string {
  if (!a) return "";
  if (a.state === "working") return "Delivers after its next tool call.";
  if (a.state === "done") return "It has finished; it will not read this.";
  if (rank(a) === 0) return "Delivers once it continues.";
  return "It is idle: delivers when its next turn starts.";
}

// ---- words ----

export function dur(secs: number): string {
  const s = Math.max(0, Math.floor(secs));
  if (s < 60) return `${String(s)}s`;
  if (s < 3600) return `${String(Math.floor(s / 60))}m`;
  if (s < 86400) return `${String(Math.floor(s / 3600))}h`;
  return `${String(Math.floor(s / 86400))}d`;
}
export const ago = (now: number, t: number | null | undefined): string => `${dur(now - (t ?? 0))} ago`;
export const hm = (sec: number): string => new Date(sec * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
/** Time left until an estimated end, in words: "2 h 10 min", "25 min", "under 1 min". */
export function timeLeft(secs: number): string {
  const min = Math.round(secs / 60);
  if (min < 1) return "under 1 min";
  const h = Math.floor(min / 60);
  return [h > 0 ? `${String(h)} h` : "", min % 60 > 0 ? `${String(min % 60)} min` : ""].filter(Boolean).join(" ");
}
export const plural = (n: number, w: string, ws?: string): string => `${String(n)} ${n === 1 ? w : (ws ?? `${w}s`)}`;

/** The next epoch the clock shows HH:MM, or null for anything else. */
export function nextClock(v: string, now: number): number | null {
  if (!/^\d\d:\d\d$/.test(v)) return null;
  const [hh = 0, mm = 0] = v.split(":").map(Number);
  const d = new Date(now * 1000);
  d.setHours(hh, mm, 0, 0);
  if (d.getTime() / 1000 <= now) d.setDate(d.getDate() + 1);
  return d.getTime() / 1000;
}

// ---- the sidebar's scope ----

/** What the sidebar picked: everything (both empty), a project, or one map of it. */
export interface Scope {
  readonly project: string;
  readonly map: string;
}
export const EVERYTHING: Scope = { project: "", map: "" };
export const isScoped = (s: Scope): boolean => s.project !== "" || s.map !== "";

/** Does a map ("" for none, as a job has) fall in the scope. A project-only scope takes a job of that project (by `project`). */
export function mapInScope(s: Scope, map: string, project?: string): boolean {
  if (s.map !== "") return map === s.map;
  if (s.project === "") return true;
  return (map === "" ? (project ?? "") : projOf(map)) === s.project;
}

/** The map a queue item belongs to, "" for a job. */
export const itemMapKey = (i: Pick<QueueItem, "key" | "kind">): string => (i.kind === "job" ? "" : i.key.replace(/#\d+$/, ""));
export const itemInScope = (s: Scope, i: QueueItem): boolean => mapInScope(s, itemMapKey(i), i.kind === "job" ? folder(i.project) : undefined);
export const ticketInScope = (s: Scope, t: Pick<TicketRow, "map">): boolean => mapInScope(s, t.map);
export const scopeItems = (s: Scope, items: readonly QueueItem[]): QueueItem[] => items.filter((i) => itemInScope(s, i));

/** The map or project a question's asker works on: a worker's key names its map, a session its folder. */
function askerScope(state: Pick<State, "agents" | "aliases">, id: string): { map: string; project: string } {
  const a = agentOf(state, id);
  const key = a?.agent ?? id;
  if (/#\d+$/.test(key)) return { map: key.replace(/#\d+$/, ""), project: "" };
  return { map: "", project: folder(a?.project) };
}
const questionInScope = (s: Scope, state: Pick<State, "agents" | "aliases">, q: Question): boolean => {
  if (!isScoped(s)) return true;
  const w = askerScope(state, q.agent);
  return mapInScope(s, w.map, w.project);
};

/** What waits for you, narrowed. Accounts signed out are not about a project, so they show only unscoped. */
export function scopeWaits(w: Waits, s: Scope, state: Pick<State, "agents" | "aliases">): Waits {
  if (!isScoped(s)) return w;
  const questions = w.questions.filter(([, q]) => questionInScope(s, state, q));
  const failed = scopeItems(s, w.failed);
  const done = scopeItems(s, w.done);
  const tickets = w.tickets.filter((t) => ticketInScope(s, t));
  const badWidgets = w.badWidgets.filter((b) => s.map === "" && (s.project === "" || folder(b.project) === s.project));
  const open = questions.filter(([, q]) => q.answer === null).length;
  return { questions, failed, done, tickets, signedOut: [], badWidgets, count: open + foldBehind(failed).length + badWidgets.length };
}
