/**
 * What happened to a ticket: its tries and, between them, what its checks and landings waited for, read from the
 * stages the hub keeps on its queue item. Pure: no React.
 */
import type { QueueItem, Run, Stage } from "@sb-hub/contract";
import { firstLine, plainReason } from "./board.ts";
import { itemStatus, runStatus, stateOf, type StatusTone } from "./status.ts";
import type { WhoOf } from "./who.ts";

/** 950, "12k", "3.4M": a token count short enough for a line. */
export function countWords(n: number): string {
  if (n < 1000) return String(n);
  if (n < 999_500) return `${String(Math.round(n / 1000))}k`;
  return `${(n / 1_000_000).toFixed(1)}M`;
}

/** What every session on an item used, in one line: tokens of all four kinds, turns, the largest context any turn
 * held, the cost. A count no session recorded is left out; null when none recorded any. */
export function usedWords(sessions: QueueItem["sessions"]): string | null {
  const all = sessions ?? [];
  type Session = (typeof all)[number];
  const nums = (f: (s: Session) => number | undefined): number[] => all.map(f).filter((n): n is number => n !== undefined);
  const sum = (ns: readonly number[]): number => ns.reduce((a, b) => a + b, 0);
  const tokens = (["tokens_in", "tokens_out", "cache_read", "cache_write"] as const).flatMap((k) => nums((s) => s[k]));
  const turns = nums((s) => s.turns);
  const largest = nums((s) => s.max_context);
  const cost = nums((s) => s.cost_usd);
  const words = [
    tokens.length > 0 ? `${countWords(sum(tokens))} tokens` : null,
    turns.length > 0 ? `${String(sum(turns))} turns` : null,
    largest.length > 0 ? `largest context ${countWords(Math.max(...largest))}` : null,
    cost.length > 0 ? `$${sum(cost).toFixed(2)}` : null,
  ].filter((w) => w !== null);
  return words.length > 0 ? words.join(" · ") : null;
}

export interface TryRow {
  readonly k: "try";
  readonly id: string;
  /** Its number, as GET /api/item/feed's `try` counts them. */
  readonly n: number;
  /** A try of a run before the ticket was queued again: the hub reads steps of the newest run only. */
  readonly old: boolean;
  readonly who: WhoOf;
  readonly account: string | null;
  readonly at: number | null;
  /** How long its worker ran. */
  readonly secs: number | null;
  /** How it ended, in plain words. */
  readonly end: string;
  readonly tone: StatusTone;
  readonly failed: boolean;
  /** Its worker runs now. */
  readonly running: boolean;
  /** What its sessions cost (worker, review, fixers); absent when none recorded a cost. */
  readonly cost?: number;
}
export interface WaitRow {
  readonly k: "wait";
  readonly id: string;
  readonly words: string;
  /** The newest one's whole note. */
  readonly note: string;
  readonly count: number;
  readonly from: number;
  readonly to: number;
}
export type HappenedRow = TryRow | WaitRow;

type Item = Pick<QueueItem, "state" | "kind" | "commit" | "note" | "tries" | "started" | "ended" | "agent"> & Partial<Pick<QueueItem, "runner" | "model" | "stages" | "fails" | "landed_at" | "verdict" | "sessions">>;
type RunOf = Pick<Run, "outcome" | "reason" | "account" | "model" | "started" | "ended" | "tries" | "landed_at">;
interface End { readonly end: string; readonly tone: StatusTone; readonly failed: boolean }

const OVER: ReadonlySet<Stage["state"]> = new Set(["done", "failed", "skipped"]);
/** The stages only a ticket whose worker ran goes through: they stand for a try whose start fell off the hub's list. */
const AFTER_WORK: ReadonlySet<Stage["state"]> = new Set(["checking", "landing", "landed", "review", "recheck"]);
const NEXT_TRY = /^try \d+ of \d+ failed, [^:]*: (.+)$/;
const JUDGED = /^judged (partly|not met) /;
/** Hub.queue_finish's note: the owner's Finish it is a new try, not a wait. */
const SENT_ON = "sent on with Finish it";

/** The stages by run: queued again after it ended, a ticket starts at try 1 again (the hub's _run_stages). */
export function runsOf(stages: readonly Stage[]): Stage[][] {
  const runs: Stage[][] = [];
  stages.forEach((s, k) => {
    const prev = stages[k - 1];
    const again = prev !== undefined && s.try === 1 && (prev.try > 1 || (OVER.has(prev.state) && (s.state === "queued" || s.state === "running")));
    const last = runs.at(-1);
    if (last === undefined || again) runs.push([s]);
    else last.push(s);
  });
  return runs;
}

/** What a waiting stage waited for, or "" when its note names no wait. The same wait reads the same each time: no ticket, clock or age in it. */
export function waitWords(s: Pick<Stage, "state" | "note">): string {
  const note = firstLine(s.note);
  if (s.state !== "recheck" && s.state !== "queued" && s.state !== "unclean") return "";
  if (note === "" || /^frees \d+$/.test(note) || NEXT_TRY.test(note) || JUDGED.test(note) || note.startsWith(SENT_ON)) return "";
  const words = note
    .replace(/;.*$/, "")
    .replace(/sb-hub (?:landing|play) .+ holds the Editor$/, "another ticket holds the Editor")
    .replace(/[^\s/]+\/\S+#\d+/g, "another ticket")
    .replace(/ (?:since|at) \d\d:\d\d\b/g, "")
    .replace(/ran past \d+ minutes/, "ran out of time")
    .replace(/ \((?:\d+ minutes? old|until )[^)]*\)/g, "");
  return words.length > 140 ? `${words.slice(0, 139)}…` : words;
}

const fell = (note: string): End => ({ end: plainReason({ note, state: "failed" }), tone: "bad", failed: true });

/** How a try ended, from the stage that ended it: the next try's queued stage says why, or its own last one. */
function endOf(s: Stage): End {
  const note = firstLine(s.note);
  if (s.state === "done") return { end: "done", tone: "ok", failed: false };
  if (s.state === "skipped") return { end: plainReason({ note, state: "skipped" }), tone: "warn", failed: false };
  const judged = JUDGED.exec(note)?.[1];
  if (judged !== undefined) return { end: plainReason({ note, state: "failed", landed_at: s.at, verdict: judged === "partly" ? "partly" : "not met" }), tone: "warn", failed: true };
  return fell(NEXT_TRY.exec(note)?.[1] ?? note);
}

/** How the item stands now, for its last try. */
function endNow(i: Item): End {
  const st = itemStatus(i);
  if (i.state === "failed") return { end: plainReason(i), tone: st.tone, failed: true };
  if (i.state === "skipped") return { end: plainReason(i), tone: st.tone, failed: false };
  if (i.state === "queued") return { end: waitWords(i) || "queued again", tone: "warn", failed: false };
  return { end: st.words, tone: st.tone, failed: false };
}

type Draft = { -readonly [K in keyof TryRow]: TryRow[K] } & { stages: Stage[] };

function fromStages(i: Item, stages: readonly Stage[], now: number): HappenedRow[] {
  const rows: HappenedRow[] = [];
  const runs = runsOf(stages);
  let at = 0; // the stage's place in the whole list: its end is the next one's start
  runs.forEach((run, r) => {
    const newest = r === runs.length - 1;
    let open: Draft | null = null;
    let gap = new Map<string, { -readonly [K in keyof WaitRow]: WaitRow[K] }>();
    const close = (e: End): void => {
      if (open !== null) Object.assign(open, e);
    };
    for (const s of run) {
      at += 1;
      const to = stages[at]?.at ?? i.ended ?? now;
      if (open !== null && s.try > open.n) {
        close(endOf(s));
        open = null;
      }
      if (open === null && (s.state === "running" || AFTER_WORK.has(s.state))) {
        const started: Draft = {
          k: "try", id: `${String(r)}-${String(s.try)}`, n: s.try, old: !newest, who: {}, account: null, at: s.state === "running" ? s.at : null, secs: null,
          end: "", tone: "muted", failed: false, running: false, stages: [],
        };
        rows.push(started);
        open = started;
        gap = new Map();
      }
      if (open !== null) {
        open.stages.push(s);
        // the integrator's Unity stage counts to the try's time, but the worker is who ran it
        if (s.state === "running") open.secs = (open.secs ?? 0) + Math.max(0, to - s.at);
        if (open.account === null || (s.state === "running" && !s.note.startsWith("in its Unity stage"))) {
          open.account = s.agent ?? null;
          open.who = { runner: s.agent, model: s.model, stages: open.stages };
        }
      }
      const words = waitWords(s);
      if (words !== "") {
        const had = gap.get(words);
        if (had !== undefined) {
          had.count += 1;
          had.to = to;
          had.note = s.note;
        } else {
          const row = { k: "wait" as const, id: `${String(r)}-w${String(at)}`, words, note: s.note, count: 1, from: s.at, to };
          gap.set(words, row);
          rows.push(row);
        }
      }
    }
    const last = run.at(-1);
    if (last === undefined) return;
    if (newest) {
      close(endNow(i));
      if (open !== null) open.running = i.state === "running";
    } else close(OVER.has(last.state) ? endOf(last) : { end: "queued again before it finished", tone: "warn", failed: false });
  });
  return rows;
}

/** An item with no stages (the hub kept none before ticket 304), or a run only its folder tells of: its count of tries, each failed one's reason, and its end. */
function fromCount(i: Item | null, run: RunOf | null): HappenedRow[] {
  const started = i?.started ?? run?.started ?? null;
  const ended = i?.ended ?? run?.ended ?? null;
  let total: number;
  if (i === null) total = run === null || (run.outcome === "not_run" && started === null) ? 0 : Math.max(1, run.tries);
  else if (i.state === "queued" || (i.state === "skipped" && started === null) || (i.state === "failed" && i.tries > 0)) total = i.tries;
  else total = i.tries + 1;
  const rows: HappenedRow[] = [];
  for (let n = 1; n <= total; n++) {
    const base = { k: "try" as const, id: `c-${String(n)}`, n, old: false };
    const fail = i?.fails?.[n - 1];
    if (n < total || i?.state === "queued") {
      rows.push({ ...base, who: { model: fail?.model }, account: null, at: null, secs: null, ...fell(fail?.why ?? ""), running: false });
      continue;
    }
    const account = i === null ? (run?.account ?? null) : (i.runner ?? i.agent);
    const st = run === null ? null : runStatus(run);
    const end: End = i !== null ? endNow(i) : { end: [st?.words, run?.reason].filter(Boolean).join(": "), tone: st?.tone ?? "muted", failed: run !== null && run.outcome !== "unknown" && stateOf(run.outcome) === "failed" };
    rows.push({ ...base, who: { runner: account, model: i?.model ?? run?.model }, account, at: started, secs: started !== null && ended !== null ? Math.max(0, ended - started) : null, ...end, running: i?.state === "running" });
  }
  return rows;
}

/** Each session's cost on the try it ran in: the newest one begun before the session ended. A session ends after its
 * try began and before the next one does; it starts a moment before the stage that says so is kept. */
function addCosts(rows: readonly HappenedRow[], sessions: QueueItem["sessions"]): void {
  const tries = rows.filter((r) => r.k === "try") as (TryRow & { cost?: number; stages?: readonly Stage[] })[];
  for (const s of sessions ?? []) {
    if (s.cost_usd === undefined) continue;
    const of = tries.findLast((r) => {
      const from = r.stages?.[0]?.at ?? r.at;
      return from !== null && from <= s.ended;
    });
    if (of !== undefined) of.cost = (of.cost ?? 0) + s.cost_usd;
  }
}

/** Every try and wait of a ticket's queue item (or of a run no item is left of), newest first. */
export function happened(i: Item | null, run: RunOf | null, now: number): HappenedRow[] {
  const staged = i?.stages === undefined ? [] : fromStages(i, i.stages, now);
  const rows = staged.some((r) => r.k === "try") || i?.state === "queued" ? staged : [...staged, ...fromCount(i, run)];
  addCosts(rows, i?.sessions);
  return rows.reverse();
}

/** The one that starts open: the newest failed try. */
export const firstOpen = (rows: readonly HappenedRow[]): string | null => rows.find((r) => r.k === "try" && r.failed)?.id ?? null;
