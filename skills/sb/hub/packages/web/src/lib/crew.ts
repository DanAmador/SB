/**
 * Who is on the run: each agent (an account of a program), what it works on now, what it worked on in this run and
 * what it reviewed. Read from the tries of each queue item, so a ticket two agents tried is in both lists. Pure: no React.
 */
import type { QueueItem, State } from "@sb-hub/contract";
import { CHAT_RUNNER, hm } from "./board.ts";
import type { StatusTone } from "./status.ts";
import { happened, type TryRow } from "./tries.ts";
import { PROGRAM_WORDS, type ProgramKind } from "./who.ts";

/** One ticket an agent worked on: its newest try there. */
export interface Work {
  readonly key: string;
  readonly item: QueueItem;
  readonly model: string | null;
  /** When that try started; null when the hub kept no time. */
  readonly at: number | null;
  readonly secs: number | null;
  /** How that try ended, in plain words. */
  readonly end: string;
  readonly tone: StatusTone;
  /** How many tries this agent had at it. */
  readonly tries: number;
}
export interface Member {
  readonly name: string;
  readonly kind: ProgramKind | null;
  readonly program: string;
  /** Why it takes no work now, or null. */
  readonly away: string | null;
  readonly now: readonly Work[];
  /** Tickets it worked on in this run that it no longer runs, newest first. */
  readonly did: readonly Work[];
  readonly reviewing: readonly QueueItem[];
  readonly reviewed: readonly QueueItem[];
}

/** The hub names a review's agent only in the stage's note: "the review runs on personal (Claude, opus): ...". */
const REVIEWER = /^the (?:Opus )?review runs on ([^\s:;,(]+)/;

/** The agent whose review judged an item last, or judges it now; null before any review named one. */
export function reviewerOf(i: QueueItem): string | null {
  const now = i.state === "review" ? REVIEWER.exec(i.note)?.[1] : undefined;
  if (now !== undefined) return now;
  for (const s of (i.stages ?? []).toReversed()) {
    const by = s.state === "review" ? REVIEWER.exec(s.note)?.[1] : undefined;
    if (by !== undefined) return by;
  }
  return null;
}

/** Whose work a box shows: the agent of the newest try and the model it ran, or null before a worker started. */
export function workerOf(i: QueueItem, now: number): { readonly name: string; readonly model: string | null } | null {
  if (i.runner === CHAT_RUNNER) return { name: CHAT_RUNNER, model: i.model ?? null };
  const t = triesOf(i, now)[0];
  return t?.account == null ? null : { name: t.account, model: t.who.model ?? null };
}

const triesOf = (i: QueueItem, now: number): TryRow[] => happened(i, null, now).filter((r): r is TryRow => r.k === "try");
const label = (name: string): string => (name === CHAT_RUNNER ? "Your chats" : name);
export const agentLabel = label;

function awayWords(state: Pick<State, "installed" | "now">, name: string): string | null {
  const e = state.installed[name];
  if (e === undefined) return null;
  if (e.login === "expired") return "signed out";
  const until = e.limited_until ?? 0;
  return until > state.now ? `at its limit until ${hm(until)}` : null;
}

/** Every agent with a part in `items`, the busy first, then the installed ones with none. */
export function crewOf(state: Pick<State, "installed" | "now">, items: readonly QueueItem[]): Member[] {
  interface Draft { now: Work[]; did: Work[]; reviewing: QueueItem[]; reviewed: QueueItem[] }
  const by = new Map<string, Draft>(Object.keys(state.installed).map((n) => [n, { now: [], did: [], reviewing: [], reviewed: [] }]));
  const of = (name: string): Draft => {
    const had = by.get(name);
    if (had !== undefined) return had;
    const d: Draft = { now: [], did: [], reviewing: [], reviewed: [] };
    by.set(name, d);
    return d;
  };
  for (const i of items) {
    const seen = new Map<string, Work>();
    // newest first: the first try of an agent is the one its row tells
    for (const t of triesOf(i, state.now)) {
      const name = i.runner === CHAT_RUNNER ? CHAT_RUNNER : t.account;
      if (name === null) continue;
      const had = seen.get(name);
      if (had !== undefined) {
        seen.set(name, { ...had, tries: had.tries + 1 });
        continue;
      }
      seen.set(name, { key: i.key, item: i, model: t.who.model ?? null, at: t.at, secs: t.secs, end: t.end, tone: t.tone, tries: 1 });
    }
    const running = i.state === "running" ? (i.runner ?? i.agent) : null;
    for (const [name, w] of seen) of(name)[name === running || (name === CHAT_RUNNER && running !== null) ? "now" : "did"].push(w);
    const judge = reviewerOf(i);
    if (judge !== null) of(judge)[i.state === "review" ? "reviewing" : "reviewed"].push(i);
  }
  const newest = (a: Work, b: Work): number => (b.at ?? 0) - (a.at ?? 0);
  const members = [...by].map(([name, d]): Member => {
    const kind = state.installed[name]?.kind ?? null;
    return { name, kind, program: kind === null ? "" : PROGRAM_WORDS[kind], away: awayWords(state, name), now: d.now.toSorted(newest), did: d.did.toSorted(newest), reviewing: d.reviewing, reviewed: d.reviewed };
  });
  const busy = (m: Member): number => m.now.length + m.reviewing.length;
  return members.toSorted((a, b) => busy(b) - busy(a) || b.did.length - a.did.length || a.name.localeCompare(b.name));
}

/** Has it had any part in the run. */
export const tookPart = (m: Member): boolean => m.now.length + m.did.length + m.reviewing.length + m.reviewed.length > 0;

/** The keys of every ticket an agent worked on or reviewed: what its button lights in the graph. */
export const keysOfMember = (m: Member): ReadonlySet<string> =>
  new Set([...m.now, ...m.did].map((w) => w.key).concat([...m.reviewing, ...m.reviewed].map((i) => i.key)));
