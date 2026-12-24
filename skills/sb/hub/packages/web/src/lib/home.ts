/**
 * Home: the first thing the page shows. One sentence on how the run is going (or how the last one ended), the one list
 * of what waits for the owner, and the work that has not landed. Pure: no React, no DOM; it reads
 * only what the page already fetches (state, nights, the cleared history, tickets).
 */
import type { Night, QueueItem, State, TicketRow } from "@sb-hub/contract";
import { ago, EVERYTHING, folder, foldBehind, isScoped, landedShort, mapInScope, plural, queueView, scopeItems, seenKey, tkey, type FailedRow, type Scope, type Waits } from "./board.ts";
import { nightWords } from "./history.ts";
import { liveItems } from "./night.ts";
import { OUTCOMES, statusLine, tallyStatus, workKept } from "./status.ts";

export type Unlanded = NonNullable<State["unlanded"]>[number];

/** One row of the Not landed list: a ticket (or a branch no ticket is known for) whose work sits on a hub branch. */
export interface NotLanded {
  /** The ticket's key, else `repo:branch`. */
  readonly id: string;
  /** What `queue/land` takes (`map#N`); null when no ticket is known for the branch. */
  readonly key: string | null;
  /** The title its queue item carries; null when the queue holds none. */
  readonly title: string | null;
  readonly repo: string;
  /** Empty, with `commits` 0, for a kept run the hub's last scan of its branches does not have yet. */
  readonly branches: readonly string[];
  readonly commits: number;
  /** Why, in the hub's words. */
  readonly reason: string;
  /** False where the hub would refuse: the ticket is still in the queue, or no ticket is known. */
  readonly canLand: boolean;
  /** When its run last moved; 0 when the page knows of none. */
  readonly at: number;
  /** Its failed or stopped run, when Home would list one: the row shows that run, once. */
  readonly run: FailedRow | null;
}

export interface Home {
  /** How the run is going, or how the last one ended, in one sentence. */
  readonly sentence: string;
  /** "live", "paused", "stopping" or "none": the tone of the sentence. */
  readonly run: "live" | "paused" | "stopping" | "none";
  /** The failed runs whose commit is kept and not on main: Run lists them first. */
  readonly unlanded: readonly FailedRow[];
  /** The other failed or stopped runs: they fell short, or someone stopped them. */
  readonly short: readonly FailedRow[];
  readonly questions: Waits["questions"];
  /** Tickets only the owner can decide; one whose run is listed above is not repeated here. */
  readonly decisions: readonly TicketRow[];
  /** In the code: first the ones that need a look, then done runs not yet looked at, close-offs and hub jobs left out. */
  readonly landed: readonly FailedRow[];
  /** How many of `landed` need a look. */
  readonly look: number;
  /** Every run listed, once each: what Mark all seen marks. */
  readonly runs: readonly QueueItem[];
  /** Every ticket whose work sits on a branch and is not being worked on, newest first. */
  readonly notLanded: readonly NotLanded[];
  /** `short` without the runs `notLanded` already shows. */
  readonly fellShort: readonly FailedRow[];
  /** Nothing runs and nothing waits (design tickets aside): Home says so and offers Start a run. */
  readonly quiet: boolean;
}

/** An item still at work: anything not queued and not ended. */
const ENDED: ReadonlySet<string> = new Set(["done", "failed", "skipped"]);
const atWork = (i: QueueItem): boolean => i.state !== "queued" && !ENDED.has(i.state);
/** The hub_git.UNLANDED_REASONS that `queue/land` takes; with any other the ticket is still in the queue. */
const LANDABLE: ReadonlySet<string> = new Set(["failed", "stopped", "done, but not on the session branch", "no queue item"]);
const housekeeping = (i: QueueItem): boolean => i.kind === "job" && (i.close_off === true || i.hub === true);

/** The run's counts, the same line as the Run head. */
const counts = (items: readonly QueueItem[]): string => statusLine(tallyStatus(items)) || "nothing in it yet";

/** The sentence and its tone, from the queue and the run records (null while nights load). */
export function runSentence(state: State, nights: readonly Night[] | null): { sentence: string; run: Home["run"] } {
  const id = state.queue.night;
  const list = nights ?? [];
  if (id === null || (id === undefined && queueView(state).running.length === 0 && queueView(state).next.length === 0)) {
    const last = list.find((n) => n.state === "ended") ?? null;
    // still loading: say only what the state itself says
    if (nights === null) return { sentence: "No run is live.", run: "none" };
    if (last === null) return { sentence: "No run is live, and none has ended yet.", run: "none" };
    return { sentence: `No run is live. The last one, ${last.name}, ended ${ago(state.now, last.ended)}: ${nightWords(last.counts)}.`, run: "none" };
  }
  const items = liveItems(state.queue, state);
  const rec = list.find((n) => n.id === id) ?? null;
  const name = rec?.name ?? "The run";
  if (rec?.state === "stopping") {
    const left = items.filter(atWork).length;
    return { sentence: `${name} is stopping: ${left > 0 ? `${plural(left, "ticket")} still at work` : "nothing still at work"}, nothing new starts.`, run: "stopping" };
  }
  if (state.queue.paused) {
    return { sentence: `${name} is paused, so nothing new starts: ${counts(items)}.`, run: "paused" };
  }
  return { sentence: `${name} is going: ${counts(items)}.`, run: "live" };
}

/** Done runs the owner has not looked at, newest first, once each. */
export function landedOf(state: State, seen: ReadonlySet<string>): QueueItem[] {
  const qv = queueView(state);
  const out: QueueItem[] = [];
  const had = new Set<string>();
  for (const i of [...qv.done, ...qv.doneCleared]) {
    const k = seenKey(i);
    if (seen.has(k) || had.has(k) || housekeeping(i)) continue;
    had.add(k);
    out.push(i);
  }
  return out.sort((x, y) => (y.ended ?? 0) - (x.ended ?? 0));
}

/** A row's ticket as `map#N`: the hub gives a queue item's key, or the branch's `Ticket: map/NNN` line. */
function ticketKey(ticket: string | null): string | null {
  const m = /^(.+)[#/](\d+)$/.exec(ticket ?? "");
  return m ? `${m[1] ?? ""}#${String(Number(m[2]))}` : null;
}

/** When each ticket's run last moved, from every item the page holds. */
function lastMoved(state: State): ReadonlyMap<string, number> {
  const out = new Map<string, number>();
  for (const i of [...state.queue.items, ...(state.queue.cleared ?? [])]) {
    const at = Math.max(i.ended ?? 0, i.started ?? 0, (i.kind === "ticket" ? i.landed_at : 0) ?? 0);
    out.set(i.key, Math.max(at, out.get(i.key) ?? 0));
  }
  return out;
}

/** The Not landed list: the hub's `unlanded` rows, one per ticket, each with its run when `runs` has it. A branch a
 * worker is on now is not listed. `kept` runs the scan lacks are listed too, so none is lost between two scans. */
function notLandedOf(state: State, runs: readonly FailedRow[], kept: readonly FailedRow[], scope: Scope): NotLanded[] {
  const moved = lastMoved(state);
  const runOf = new Map(runs.map((r) => [r.item.key, r]));
  const titles = new Map(state.queue.items.map((i) => [i.key, i.title === "" ? null : (i.title ?? null)]));
  const rows = new Map<string, NotLanded>();
  for (const u of state.unlanded ?? []) {
    if (u.reason === "running") continue;
    const key = ticketKey(u.ticket);
    if (!mapInScope(scope, key?.replace(/#\d+$/, "") ?? "", folder(u.repo))) continue;
    const id = key ?? `${u.repo}:${u.branch}`;
    const had = rows.get(id);
    // of a ticket's branches, the one a queue item speaks for says why
    const reason = had !== undefined && had.reason !== "no queue item" ? had.reason : u.reason;
    rows.set(id, {
      id,
      key,
      title: titles.get(id) ?? null,
      repo: u.repo,
      branches: [...(had?.branches ?? []), u.branch],
      commits: (had?.commits ?? 0) + u.commits,
      reason,
      canLand: key !== null && LANDABLE.has(reason),
      at: moved.get(id) ?? 0,
      run: runOf.get(id) ?? null,
    });
  }
  for (const run of kept) {
    const { item: i } = run;
    if (i.kind !== "ticket" || rows.has(i.key)) continue;
    const reason = i.state === "skipped" ? "stopped" : "failed";
    rows.set(i.key, { id: i.key, key: i.key, title: i.title === "" ? null : (i.title ?? null), repo: i.repo ?? "", branches: [], commits: 0, reason, canLand: true, at: moved.get(i.key) ?? 0, run });
  }
  const num = (r: NotLanded): number => Number(/#(\d+)$/.exec(r.id)?.[1] ?? 0);
  return [...rows.values()].sort((a, b) => b.at - a.at || num(b) - num(a) || a.id.localeCompare(b.id));
}

export interface OutcomeGroup {
  readonly id: string;
  readonly title: string;
  readonly rows: readonly FailedRow[];
}

/** Runs that fell short, a group per outcome in the order OUTCOMES names them; runs without one last, together. */
export function byOutcome(rows: readonly FailedRow[]): OutcomeGroup[] {
  const groups: OutcomeGroup[] = [];
  for (const [code, { words }] of Object.entries(OUTCOMES)) {
    const its = rows.filter((r) => r.item.outcome === code);
    if (its.length > 0) groups.push({ id: `outcome-${code}`, title: words.charAt(0).toUpperCase() + words.slice(1), rows: its });
  }
  const rest = rows.filter((r) => r.item.outcome === undefined);
  if (rest.length > 0) groups.push({ id: "short", title: rest.some((r) => r.item.state === "skipped") ? "Fell short or stopped" : "Fell short", rows: rest });
  return groups;
}

/** Everything Home shows. `w` is what waits (scopeWaits' answer when a project is picked), `scope` that pick. */
export function homeOf(state: State, w: Waits, nights: readonly Night[] | null, scope: Scope = EVERYTHING): Home {
  const { sentence, run } = runSentence(state, nights);
  const rows = foldBehind(w.failed);
  // landed work the review judged partly or not met waits for you by its outcome; without one it sits under Landed
  const look = rows.filter((r) => landedShort(r.item) && r.item.outcome === undefined);
  const failed = rows.filter((r) => !look.includes(r));
  const kept = (r: FailedRow): boolean => workKept(r.item);
  const done = scopeItems(scope, landedOf(state, new Set(state.seen)));
  const listed = new Set(w.failed.map((i) => i.key));
  const short = failed.filter((r) => !kept(r));
  const unlanded = failed.filter(kept);
  const notLanded = notLandedOf(state, failed, unlanded, scope);
  const shown = new Set(notLanded.filter((r) => r.run !== null).map((r) => r.id));
  const anyAtWork = run === "live" || run === "stopping" || queueView(state).running.length > 0;
  return {
    sentence,
    run,
    unlanded,
    short,
    notLanded,
    fellShort: short.filter((r) => !shown.has(r.item.key)),
    questions: w.questions,
    decisions: w.tickets.filter((t) => !listed.has(tkey(t))),
    landed: [...look, ...done.map((item) => ({ item, behind: [] }))],
    look: look.length,
    runs: [...w.failed, ...done],
    // design tickets wait days, not minutes: as in the tab's count, they do not make the page busy. With a project
    // picked the page sees only a part, so it never says that nothing waits at all.
    quiet: !anyAtWork && run !== "paused" && w.count === 0 && notLanded.length === 0 && !isScoped(scope),
  };
}
