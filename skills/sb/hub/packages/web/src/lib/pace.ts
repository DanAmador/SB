/**
 * Usage pace: what each account has used of its 5-hour window and its week, what its running work still holds,
 * and what is free. Read-only arithmetic over the hub's state; the gates and costs mirror sbhub.py's pacing
 * (GATE_5H, GATE_7D, DEFAULT_COST, _cost), which stays the one place that decides what starts.
 */
import type { Installed, State } from "@sb-hub/contract";
import { hm, poolOf, shownAccounts } from "./board.ts";

/** Nothing starts that would take an account's 5-hour window past this. */
export const GATE_5H = 0.9;
/** Nothing starts on an account whose week is used past this. */
export const GATE_7D = 0.97;
export const WINDOW = 5 * 3600;
export const WEEK_SECONDS = 7 * 86400;
/** A reading older than this is shown as old: the hub no longer trusts it either. */
export const READING_OLD = 1800;
/** A week's rate is not judged before this share of it has passed. */
const WEEK_MIN_GONE = 0.02;
const DEFAULT_COST = { haiku: 0.05, sonnet: 0.15, opus: 0.3 } as const;

export type Tier = keyof typeof DEFAULT_COST;
export const tierOf = (model: string | null | undefined): Tier => {
  const m = model ?? "";
  return m.includes("opus") ? "opus" : m.includes("haiku") || m.includes("hydrogen") ? "haiku" : "sonnet";
};

/** The share of a 5-hour window one ticket of `tier` costs on this account: learned, else the default. */
export function costOf(e: Installed, tier: Tier): number {
  const costs = e.costs ?? {};
  const floor = DEFAULT_COST[tier] / 3;
  const own = costs[tier];
  if (own) return Math.max(floor, own.avg);
  for (const k of ["sonnet", "opus", "haiku"] as const) {
    if (k !== tier && costs[k]) return Math.max(floor, costs[k].avg * (DEFAULT_COST[tier] / DEFAULT_COST[k]));
  }
  return DEFAULT_COST[tier];
}

/** The least a Codex ticket is taken to cost: Codex counts in whole percents, so a small one can read as 0. */
const CODEX_FLOOR = 0.01;

/** The share of a 5-hour window one ticket costs on a Codex account, learned by the hub from its runs (sbhub.py
 * codex_run_cost); null until its first finished ticket. Never a Claude default: the two are not alike. */
export function codexCost(e: Installed): number | null {
  const own = e.costs?.codex;
  return own ? Math.max(CODEX_FLOOR, own.avg) : null;
}

export interface WeekPace {
  used: number;
  resets: number;
  /** The share of the week that has passed. */
  gone: number;
  /** Where use would stand now if the week were spent evenly up to its stop. */
  even: number;
  /** When use reaches the stop at the rate so far; null when the week lasts, or it is too early to tell. */
  stopsAt: number | null;
  /** Already past the stop. */
  stopped: boolean;
}

export interface AccountPace {
  name: string;
  inPool: boolean;
  /** Workers running on it now. */
  running: number;
  /** A Codex account: shown, never paced, so left out of the pool's sums. */
  codex: boolean;
  /** null: no reading to go by (never read, or not a Claude account). */
  five: {
    used: number;
    /** What its running work is still expected to take. */
    held: number;
    /** What is left under the gate after both. */
    free: number;
    /** null: the window it was read in has ended; the next one opens with the next work. */
    resets: number | null;
    /** How many more tickets of each tier fit under the gate; a Codex account's count of its own tickets, null
     * while no cost is learned. */
    fits: Record<Tier, number> | { tickets: number | null };
    /** The reading is too old for the hub to trust. */
    old: boolean;
    at: number;
  } | null;
  week: WeekPace | null;
  /** An Antigravity agent's tokens: agy prints no quota share, so it is shown, never paced. null for others. */
  tokens: AgyPace | null;
}

export interface AgyPace {
  /** Today's totals (0 once a new local day has started with no run yet). */
  tokensIn: number;
  tokensOut: number;
  runs: number;
  /** Tokens (in + out) one finished ticket takes, averaged; null until one finished. */
  perTicket: number | null;
  /** When a worker's use was last added; null when none was. */
  at: number | null;
  /** When a quota stop (429) clears; null when not limited. */
  limitedUntil: number | null;
}

const localDay = (ts: number): string => {
  const d = new Date(ts * 1000);
  return `${String(d.getFullYear())}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
};

/** Reset clock time, prefixed with the short weekday when it falls on another local day than `now`. */
export const resetAt = (ts: number, now: number): string =>
  localDay(ts) === localDay(now) ? hm(ts) : `${new Date(ts * 1000).toLocaleDateString(undefined, { weekday: "short" })} ${hm(ts)}`;

/** A count as people say it: 25k, 1.2M. */
export const count = (n: number): string =>
  n >= 1e6 ? `${(n / 1e6).toFixed(n >= 1e7 ? 0 : 1)}M` : n >= 1e3 ? `${String(Math.round(n / 1e3))}k` : String(n);

/** An agy agent's row in the account list, in place of the two bars it has no reading for. */
export function agyLine(t: AgyPace, now?: number): string {
  const today = t.runs === 0 ? "No run today" : `Today ${count(t.tokensIn + t.tokensOut)} tokens over ${String(t.runs)} run${t.runs === 1 ? "" : "s"}`;
  if (t.limitedUntil !== null) {
    const when = now === undefined ? hm(t.limitedUntil) : resetAt(t.limitedUntil, now);
    return `Quota limit · resets ${when} · ${today}`;
  }
  return `${today} · no quota share, not paced`;
}

/** An agy agent's tokens and quota-limit state for the board (sbhub.py _agy_tokens, limited_until). */
export function agyPace(e: Installed, now: number): AgyPace | null {
  if (e.kind !== "agy") return null;
  const t = e.tokens ?? {};
  const today = t.day === localDay(now);
  return {
    tokensIn: today ? (t.tokens_in ?? 0) : 0,
    tokensOut: today ? (t.tokens_out ?? 0) : 0,
    runs: today ? (t.runs ?? 0) : 0,
    perTicket: t.per_ticket ? t.per_ticket.avg : null,
    at: t.at ?? null,
    limitedUntil: (e.limited_until ?? 0) > now ? (e.limited_until ?? null) : null,
  };
}

export function accountPace(name: string, e: Installed, state: State): AccountPace {
  const now = state.now;
  const mine = state.queue.items.filter((i) => i.state === "running" && i.runner === name);
  const codex = e.kind === "codex";
  const agy = e.kind === "agy";
  const unpaced = codex || agy;
  const base = { name, inPool: poolOf(state).includes(name), running: mine.length, codex, tokens: agyPace(e, now) };
  const u = e.usage; // Claude streams it; Codex is read from session files; agy from `agy usage --json`
  if (!u) return { ...base, five: null, week: null };
  const live = (u.five_hour_resets ?? 0) > now;
  const used = live ? u.five_hour : 0;
  const each = codex ? codexCost(e) : null;
  const held = unpaced ? mine.length * (each ?? 0) : mine.reduce((n, i) => n + costOf(e, tierOf(i.model)), 0);
  const free = Math.max(0, GATE_5H - used - held);
  const fits = unpaced
    ? { tickets: each === null ? null : Math.floor(free / each + 1e-9) }
    : { haiku: Math.floor(free / costOf(e, "haiku") + 1e-9), sonnet: Math.floor(free / costOf(e, "sonnet") + 1e-9), opus: Math.floor(free / costOf(e, "opus") + 1e-9) };
  const five = { used, held, free, resets: live ? u.five_hour_resets : null, fits, old: now - u.at > READING_OLD, at: u.at };
  return { ...base, five, week: weekPace(u.seven_day, u.seven_day_resets, now) };
}

export function weekPace(used: number | null, resets: number | null, now: number): WeekPace | null {
  if (used === null || resets === null || resets <= now) return null;
  const start = resets - WEEK_SECONDS;
  const gone = Math.min(1, Math.max(0, (now - start) / WEEK_SECONDS));
  const stopped = used >= GATE_7D;
  let stopsAt: number | null = null;
  if (!stopped && used > 0 && gone >= WEEK_MIN_GONE) {
    const at = start + (GATE_7D / used) * (now - start);
    if (at < resets) stopsAt = at;
  }
  return { used, resets, gone, even: gone * GATE_7D, stopsAt, stopped };
}

/** The run's accounts that are signed out: they take no work until the owner signs in. */
export const signedOutOf = (state: State): string[] => poolOf(state).filter((n) => state.installed[n]?.login === "expired");

/** The command that signs an account in again (hub_agents.py sign_in_hint), and what to type once it runs. */
export function signIn(e: Installed): { command: string; then: string } {
  if (e.kind === "agy") return { command: "agy", then: "then sign in" };
  if (e.kind === "codex") return { command: `CODEX_HOME=${e.dir ?? "~/.codex"} codex login`, then: "then follow the sign-in page" };
  return { command: `CLAUDE_CONFIG_DIR=${e.dir ?? "~/.claude"} claude`, then: "then type /login" };
}

export type AccountTone = "bad" | "warn" | "run" | "ok" | "off";

/** The one thing to know about an account now, worst first: signed out, broken, at a limit, off, busy or ready. */
export function accountNow(a: AccountPace, e: Installed, now: number): { tone: AccountTone; words: string } {
  if (e.login === "expired") return { tone: "bad", words: e.login_at === undefined ? "Signed out" : `Signed out since ${resetAt(e.login_at, now)}` };
  if (e.no_sandbox != null) return { tone: "bad", words: `Cannot start its sandbox: ${e.no_sandbox}` };
  if ((e.limited_until ?? 0) > now) return { tone: "warn", words: `At its limit until ${resetAt(e.limited_until ?? now, now)}` };
  if (a.week?.stopped === true) return { tone: "warn", words: `Week used up until ${resetAt(a.week.resets, now)}` };
  const runs = a.running > 0 ? `${String(a.running)} running` : "";
  if (!a.inPool) return { tone: runs === "" ? "off" : "run", words: runs === "" ? "Off" : `${runs}, then off` };
  if (runs !== "") return { tone: "run", words: runs };
  if (a.five !== null && !a.five.old && a.five.free < 0.01) return { tone: "warn", words: a.five.resets === null ? "No room now" : `No room until ${resetAt(a.five.resets, now)}` };
  return { tone: "ok", words: "Ready" };
}

export interface PoolPace {
  accounts: AccountPace[];
  /** Items in line, and about what they need of a 5-hour window. */
  queued: number;
  need: number;
  /** Free under the gate, summed over the accounts in use (tonight's, and any running work now) that have a reading. */
  free: number;
  /** How many accounts that sum covers. */
  inUse: number;
  /** What stays free once the whole line has run: the part of these windows nothing will use. */
  unused: number;
  /** The earliest reset among tonight's accounts; null when none is known. */
  resets: number | null;
  /** The highest 5-hour use among tonight's accounts, for the button; null with no reading. */
  top: number | null;
  /** An account of tonight's is at its gate, past its week's stop, or will reach that stop before the week ends. */
  tight: boolean;
}

export function poolPace(state: State): PoolPace {
  const accounts = shownAccounts(state).map(([n, e]) => accountPace(n, e, state));
  // tonight's accounts, and any other one that is running work now (an item pinned to it, or a changed pool)
  const pool = accounts.filter((a) => (a.inPool || a.running > 0) && a.five !== null && !a.codex && a.tokens === null && state.installed[a.name]?.login !== "expired");
  const busiest = [...pool].sort((x, y) => y.running - x.running)[0];
  const first = busiest ? state.installed[busiest.name] : poolOf(state).map((n) => state.installed[n]).find((e) => e !== undefined);
  const line = state.queue.items.filter((i) => i.state === "queued");
  const need = first ? line.reduce((n, i) => n + costOf(first, tierOf(i.model)), 0) : 0;
  const free = pool.reduce((n, a) => n + (a.five?.free ?? 0), 0);
  const resets = pool.map((a) => a.five?.resets ?? null).filter((r): r is number => r !== null);
  return {
    accounts,
    queued: line.length,
    need,
    free,
    inUse: pool.length,
    unused: Math.max(0, free - need),
    resets: resets.length > 0 ? Math.min(...resets) : null,
    top: pool.length > 0 ? Math.max(...pool.map((a) => a.five?.used ?? 0)) : null,
    tight: pool.some((a) => (a.five?.free ?? 1) < 0.05 || a.week?.stopped === true || (a.week?.stopsAt ?? null) !== null),
  };
}
