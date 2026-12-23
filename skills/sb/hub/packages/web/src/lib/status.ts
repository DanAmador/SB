/**
 * One place decides how a queue item and a worker read: the words, the colour and the main button. The Run head, the
 * night list, History, the map head, Home and the ticket sheet all draw what these return, so a night's numbers agree
 * on every part of the page and a ticket whose work landed never offers to pay for running it again. Pure: no React.
 */
import type { AgentRow, QueueItem, Run } from "@sb-hub/contract";

/** How a queue item stands, in the order the counts line names them. */
export const STATUS_KINDS = ["done", "landed", "running", "asks", "checking", "waiting", "next", "short", "stopped"] as const;
export type StatusKind = (typeof STATUS_KINDS)[number];

/** The colours the page has: the badge's and the icon's tones. */
export type StatusTone = "ok" | "warn" | "bad" | "brand" | "muted";

/**
 * The one button a status leads with. finish it: one more try from the work that is there, told only what is
 * missing; good enough: close the ticket with the work that landed; land again: its commit waits in its kept worktree and
 * only its landing failed; queue it: run the worker (again); none: nothing to press.
 */
export type MainAction = "finish it" | "good enough" | "land again" | "queue it" | "none";

/** The badge tone that draws each status tone. */
export const BADGE_TONE: Readonly<Record<StatusTone, "ok" | "warn" | "bad" | "brand" | "neutral">> = { ok: "ok", warn: "warn", bad: "bad", brand: "brand", muted: "neutral" };

export interface ItemStatus {
  readonly kind: StatusKind;
  /** One item: 'landed, needs your look'. */
  readonly words: string;
  readonly tone: StatusTone;
  readonly action: MainAction;
}

/** The words for one item. */
export const STATUS_WORDS: Readonly<Record<StatusKind, string>> = {
  done: "done",
  landed: "landed, needs your look",
  running: "running",
  asks: "waits for your answer",
  checking: "in checks",
  waiting: "finished, waiting for checks",
  next: "next",
  short: "fell short",
  stopped: "stopped",
};

/** The words after a count: '2 landed, need your look'. */
const COUNT_WORDS: Readonly<Record<StatusKind, string>> = { ...STATUS_WORDS, landed: "landed, need your look", asks: "waiting for your answer" };

export const STATUS_TONE: Readonly<Record<StatusKind, StatusTone>> = {
  done: "ok",
  landed: "warn",
  running: "brand",
  asks: "warn",
  checking: "brand",
  waiting: "warn",
  next: "muted",
  short: "bad",
  stopped: "warn",
};

/** Its work is in the code: the hub ended it failed because the second pass said partly or not met, not because it broke. */
export const hasLanded = (i: { readonly landed_at?: number | null | undefined }): boolean => (i.landed_at ?? 0) > 0;

/**
 * Which status an item is in, from what the hub sends: its state and whether its work landed. A map's last run
 * ({state, landed_at}) reads the same way.
 */
export function statusKind(i: { readonly state: string; readonly landed_at?: number | null | undefined }): StatusKind {
  switch (i.state) {
    case "done": return "done";
    case "queued": return "next";
    case "running": return "running";
    // its worker asked the owner something and stopped: it goes on once answered
    case "asks": return "asks";
    // its checks run, it is being landed, or it landed and the second pass reads it now or next
    case "checking":
    case "landing":
    case "landed":
    case "review": return "checking";
    // the worker finished: its checks could not run yet, or it waits for a clean checkout or for its chat to land it
    case "recheck":
    case "unclean":
    case "handed": return "waiting";
    case "skipped": return "stopped";
    default: return (i.landed_at ?? 0) > 0 ? "landed" : "short";
  }
}

/** What the status of an item reads: a ticket's or a job's queue item, or a hand-made one in a test. */
export interface StatusOf {
  readonly state: QueueItem["state"];
  readonly kind: QueueItem["kind"];
  readonly commit: string | null;
  readonly landed_at?: number | null | undefined;
  readonly tree?: string | null | undefined;
  readonly verdict?: string | null | undefined;
  readonly unreviewed?: unknown;
  readonly checked?: string | null | undefined;
  readonly note?: string | undefined;
}

/** A failed run whose commit waits in its kept worktree and is not on main: it could not land, or a check broke. */
export const workKept = (i: StatusOf): boolean => i.kind === "ticket" && statusKind(i) === "short" && Boolean(i.tree) && Boolean(i.commit);

/** The hub's words for a landing it settles by itself, or cannot take back (hub_git CONFLICT, MERGE_WAITS, UNDO_FAILED,
 * and hub_run's for a settled conflict): Hub.queue_finish refuses these, so the page does not offer it. */
const NOT_TO_FINISH = ["its commits conflict with", "its conflict with main waits for the merge fixer", "was settled by the merge fixer", "could NOT be backed out"];

/** Finish it applies (Hub.queue_finish): the review judged the landed work partly or not met, or a check failed and the
 * commit is there. The hub looks again when it is pressed, and says why when it cannot. */
export function canFinish(i: StatusOf): boolean {
  if (i.kind !== "ticket" || i.state !== "failed") return false;
  if (hasLanded(i)) return i.verdict === "partly" || i.verdict === "not met";
  const why = (i.note ?? "").split("\nIt waits for you after ")[0] ?? "";
  return Boolean(i.commit) && !i.unreviewed && !i.checked && !why.includes("press Recheck") && !NOT_TO_FINISH.some((w) => why.includes(w));
}

/** An item's words, colour and main button. */
export function itemStatus(i: StatusOf): ItemStatus {
  const kind = statusKind(i);
  const action: MainAction =
    canFinish(i) ? "finish it" : kind === "landed" ? "good enough" : kind === "short" ? (workKept(i) ? "land again" : "queue it") : kind === "stopped" && !hasLanded(i) ? "queue it" : "none";
  return { kind, words: STATUS_WORDS[kind], tone: STATUS_TONE[kind], action };
}

/**
 * Can the owner pay for this ticket to run: it never ran (no item), or its last run ended without work that landed.
 * Live items (queued, running, in checks, waiting) and finished work never can.
 */
export function canQueueAgain(i: { readonly state: string; readonly landed_at?: number | null | undefined } | null | undefined): boolean {
  if (i === null || i === undefined) return true;
  const k = statusKind(i);
  return (k === "short" || k === "stopped") && !hasLanded(i);
}

export type StatusCounts = Record<StatusKind, number>;

export const noCounts = (): StatusCounts => ({ done: 0, landed: 0, running: 0, asks: 0, checking: 0, waiting: 0, next: 0, short: 0, stopped: 0 });

/** How many items are in each status. */
export function tallyStatus(items: readonly { readonly state: string; readonly landed_at?: number | null | undefined }[]): StatusCounts {
  const c = noCounts();
  for (const i of items) c[statusKind(i)] += 1;
  return c;
}

/** '5 done · 1 landed, need your look · 2 running · 1 fell short': the words for the counts, none for a zero. */
export function statusLine(c: Readonly<Partial<StatusCounts>>, only: readonly StatusKind[] = STATUS_KINDS): string {
  return STATUS_KINDS.filter((k) => only.includes(k) && (c[k] ?? 0) > 0).map((k) => `${String(c[k] ?? 0)} ${COUNT_WORDS[k]}`).join(" · ");
}

/** The statuses of a run that ended: what History and the map head count. */
export const ENDED_KINDS: readonly StatusKind[] = ["done", "landed", "short", "stopped"];

/** A run as /api/runs tells it: its outcome and whether its work landed. A vault run nobody judged reads 'unknown'. */
export function runStatus(r: Pick<Run, "outcome" | "landed_at">): { readonly kind: StatusKind | "unknown"; readonly words: string; readonly tone: StatusTone } {
  if (r.outcome === "unknown") return { kind: "unknown", words: "unknown", tone: "muted" };
  const kind = statusKind({ state: r.outcome, landed_at: r.landed_at });
  return { kind, words: STATUS_WORDS[kind], tone: STATUS_TONE[kind] };
}

// ---- a worker's health ----

/** A worker silent this long turns amber. */
export const SILENT = 300;

/** A worker at work, silent for 5 minutes or more, stuck (the hub read it off its trail), blocked on the owner, or finished (its session ended). */
export type WorkerHealth = "running" | "silent" | "stuck" | "blocked" | "finished";

export const HEALTH_WORDS: Readonly<Record<WorkerHealth, string>> = {
  running: "running",
  silent: "no report for 5 minutes or more",
  stuck: "looks stuck",
  blocked: "blocked",
  finished: "finished, its checks run next",
};
export const HEALTH_TONE: Readonly<Record<WorkerHealth, StatusTone>> = { running: "ok", silent: "warn", stuck: "warn", blocked: "bad", finished: "muted" };
/** Only a worker at work pulses: a finished one never shows the running dot. */
export const pulses = (h: WorkerHealth): boolean => h === "running";

/**
 * How a worker is, from its session's last report: `a` is the session (null when it never reported), `since` when its
 * work started. A session that said done is finished, whatever its item says.
 */
export function workerHealth(a: (Pick<AgentRow, "state" | "at"> & Partial<Pick<AgentRow, "stuck">>) | null | undefined, since: number, now: number): WorkerHealth {
  if (a?.state === "done") return "finished";
  if (a?.state === "needs you" || a?.state === "blocked") return "blocked";
  if (a?.stuck != null) return "stuck";
  return now - Math.max(a?.at ?? since, since) >= SILENT ? "silent" : "running";
}
