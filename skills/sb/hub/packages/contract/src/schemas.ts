/**
 * The shapes the Python hub (skills/sb/scripts/sbhub.py) answers with and accepts. Objects the hub builds
 * itself are strict: a field renamed in sbhub.py is an unknown key here, and the fixture test fails.
 * Only what a project's own provider script returns stays open (`ProviderPanel`).
 */
import { z } from "zod";
import { Links } from "./links.ts";

/** Epoch seconds, as Python's time.time() gives them. */
export const Seconds = z.number();
/** A progress count: a number from a hook or the page, the text as typed from `sbhub.py report --done N`. */
export const Count = z.union([z.number(), z.string()]);

// ---- agents, locks, questions, messages ----

/**
 * What an agent row says. A queue worker's row ends as "done" when its queue item ends (done, failed or skipped), at
 * the item's end time. "silent since HH:MM" is not stored: the page derives it from `at` for a worker with no queue item.
 */
export const AgentState = z.enum(["idle", "working", "waiting", "your turn", "needs you", "blocked", "done"]);
export type AgentState = z.infer<typeof AgentState>;

/** A chat joins the live run (ticket 170) as one of these. */
export const JoinRole = z.enum(["integrator", "implementer"]);
/** `cwd`: the folder the chat said it works in when it joined (ticket 217); its branch is read from there. */
export const Joined = z.strictObject({ night: z.string(), role: JoinRole, at: Seconds, cwd: z.string().optional() });

export const AgentRow = z.strictObject({
  agent: z.string(),
  name: z.string().optional(),
  title: z.string().optional(),
  asked: z.string().optional(),
  project: z.string().optional(),
  role: z.string().optional(),
  parent: z.string().optional(),
  ticket: z.string().optional(),
  /** The open ticket ("<map>#<num>") its `ticket` names, when the hub could match it: the run counts and draws it. */
  ref: z.string().optional(),
  /** The map ("<project>/<map>") the session is in charge of, or the map of a queue worker's ticket. */
  map: z.string().optional(),
  /** A queue worker's row: the id of the live session in charge of its map, when there is one. */
  in_charge: z.string().optional(),
  /** A queue worker's row: why it looks stuck and since when (the same command 3 times in a row, 3 failed tool calls
   * in a row, no file changed for 15 minutes, context past 70%), else null (ticket 195). */
  stuck: z.strictObject({ why: z.string(), since: Seconds }).nullable().optional(),
  /** A queue worker whose turn ended while its process lives (ticket 252): since when it waits on a background job,
   * and the pid of that process; the row leaves once the item stops running or that process ends. */
  bg_since: Seconds.optional(),
  bg_pid: z.number().int().optional(),
  state: AgentState.optional(),
  note: z.string().optional(),
  done: Count.optional(),
  total: Count.optional(),
  at: Seconds,
  since: Seconds.optional(),
  spawns: z.array(z.string()).optional(),
  /** The Claude session id a hub worker first reported from; a helper under the same name has another. */
  session: z.string().optional(),
  /** A chat that joined the live run (ticket 170), and as what: only joined chats show on the board. */
  joined: Joined.optional(),
});
export type AgentRow = z.infer<typeof AgentRow>;

/** The hub's own landing that holds a repo's Unity lock (sbhub TicketRun._land): a restarted hub undoes it. */
export const Landing = z.strictObject({
  key: z.string(),
  repo: z.string(),
  before: z.string(),
  sha: z.string(),
  /** null for a Unity pass (sbhub _pass): it plays the checkout as it stands, with no worktree. */
  tree: z.string().nullable(),
  branch: z.string(),
  /** A Unity pass: nothing to merge, only the integrator's play. */
  only: z.boolean().optional(),
  /** A Unity pass of an item landed and compiled but never played: the claim from its landing that still holds. */
  unplayed_before: z.string().optional(),
  /** The back-out's retry after a git lock (hub_supervisor): the landing's own commits it reverts and puts back. */
  own: z.array(z.string()).optional(),
});
export const Lock =z.strictObject({ by: z.string(), at: Seconds, landing: Landing.optional() });
export type Lock = z.infer<typeof Lock>;

export const Question = z.strictObject({
  agent: z.string(),
  q: z.string(),
  options: z.array(z.string()).min(2).max(4),
  default: z.string(),
  asked: Seconds,
  deadline: Seconds,
  answer: z.string().nullable(),
  /** "you", "default" (its deadline passed), or who answered. */
  by: z.string().nullable(),
  answered: Seconds.optional(),
});
export type Question = z.infer<typeof Question>;

/** A quick question from the page's box (ticket 335): waiting behind another quick one, working, or ended with its
 * markdown `answer` (answered, out_of_time after three minutes, stopped by a hub restart, failed). */
export const QUICK_STATES = ["waiting", "working", "answered", "out_of_time", "stopped", "failed"] as const;
export const QuickState = z.enum(QUICK_STATES);
/** What was on screen when it was asked: a project, a map ("<project>/<map>") or a ticket. */
export const QuickOn = z.strictObject({ project: z.string().nullable().optional(), map: z.string().nullable().optional(), ticket: z.string().nullable().optional() });
export const Quick = z.strictObject({
  ok: z.literal(true),
  id: z.string(),
  state: QuickState,
  words: z.string(),
  on: QuickOn,
  /** Markdown, once it ended; null while it waits or works. */
  answer: z.string().nullable(),
  /** The account that answered: the one with the most 5-hour room when it started. */
  account: z.string().nullable(),
  asked: Seconds,
  ended: Seconds.nullable(),
});
export type Quick = z.infer<typeof Quick>;

export const Message = z.strictObject({
  to: z.string(),
  text: z.string(),
  at: Seconds,
  delivered: Seconds.nullable(),
  /** The hook event that delivered it. */
  how: z.string().nullable(),
  /** Set when its session ended before the message was delivered. */
  lost: Seconds.optional(),
});
export type Message = z.infer<typeof Message>;

// ---- installed agents ----

export const UsageReading = z.strictObject({
  five_hour: z.number(),
  five_hour_resets: z.number().nullable(),
  seven_day: z.number().nullable(),
  seven_day_resets: z.number().nullable(),
});
export const Usage = UsageReading.extend({ at: Seconds });
export type Usage = z.infer<typeof Usage>;

const AgyRun = z.strictObject({ tokens_in: z.number().int(), tokens_out: z.number().int(), cache_read: z.number().int() });
/** What an Antigravity agent's workers used (sbhub.py agy_usage): agy prints tokens only, no quota share or reset. */
export const AgyTokens = AgyRun.partial().extend({
  /** The local day the totals are for: a new day starts them at 0. */
  day: z.string().optional(),
  runs: z.number().int().optional(),
  last: AgyRun.optional(),
  at: Seconds.optional(),
  /** Tokens (in + out) one finished ticket took, averaged. */
  per_ticket: z.strictObject({ avg: z.number(), n: z.number().int() }).optional(),
});
export type AgyTokens = z.infer<typeof AgyTokens>;

export const Installed = z.strictObject({
  kind: z.enum(["claude", "agy", "codex"]),
  /** A Codex agent's `codex exec` sandbox: workspace-write (default), read-only, danger-full-access or bypass. */
  sandbox: z.string().optional(),
  dir: z.string().nullable(),
  model: z.string().nullable(),
  /** The model this agent runs for each tier a ticket asks for (Antigravity: Hydrogen, Neon, Opus; Codex: GPT). */
  models: z.strictObject({ haiku: z.string().optional(), sonnet: z.string(), opus: z.string() }).optional(),
  limited_until: Seconds.nullable(),
  /** The most workers at once on it, set by the owner; absent: the hub's own limit (hub_usage.MAX_PER_AGENT). */
  max: z.number().int().min(1).max(8).optional(),
  /** The owner hid it: in no pool, on no list of accounts; its entry stays so old runs can name it. */
  hidden: z.boolean().optional(),
  usage: Usage.optional(),
  /** An Antigravity agent's token totals (no window to pace by: shown, not paced). */
  tokens: AgyTokens.optional(),
  costs: z.record(z.string(), z.strictObject({ avg: z.number(), n: z.number().int() })).optional(),
  pending: z.strictObject({ tier: z.string(), u0: UsageReading }).optional(),
  probed: Seconds.optional(),
  login: z.literal("expired").nullable().optional(),
  /** When the hub found it signed out; gone once it is signed in. */
  login_at: Seconds.optional(),
  /** A Codex account signed out: its auth.json's mtime then; a change means `codex login` ran. */
  login_seen: Seconds.nullable().optional(),
  /** A Codex account whose sandbox does not start (`codex sandbox -- true`): why; null once it does. */
  no_sandbox: z.string().nullable().optional(),
  /** When the hub last tried that sandbox. */
  sandbox_tried: Seconds.optional(),
});
export type Installed = z.infer<typeof Installed>;

// ---- the queue ----

/**
 * landed: its commit and checks passed and its work landed, but it is not judged yet: it holds no files and no place
 * among the tickets running at once, and the ticket stays open. review: its map's one Opus second pass is judging it
 * against its Done when (a queue saved by an older hub may hold items here with no pass running: they are judged).
 * unclean: its checks passed but its work could not land because the checkout holds unsaved changes to its files
 * (`blocking`): it waits on its branch and lands once they are saved or cleared, rebased when the checkout moved.
 * handed: its checks passed and it waits, rebased on its branch, for the joined chat it was handed to (`handed.to`),
 * which reviews it and lands it or sends it back (ticket 172).
 * checking: its worker ended and the hub runs its checks; landing: they passed and its work goes into the checkout
 * (or its layer) now. Both are saved before they start, so a restarted hub goes on from them and never runs the
 * worker again (ticket 141).
 * asks: its worker asked the owner (sb_ask) and ended its turn; it holds no worker slot and waits, with no time limit,
 * for the answer, which queues it again to resume the same session in the same worktree (ticket 134).
 */
export const ItemState = z.enum(["queued", "running", "asks", "checking", "landing", "landed", "review", "recheck", "unclean", "handed", "done", "failed", "skipped"]);
export type ItemState = z.infer<typeof ItemState>;

/** The Opus second pass's judgement of a ticket against its Done when: only finished resolves it. */
export const Verdict = z.enum(["finished", "partly", "not met"]);
export type Verdict = z.infer<typeof Verdict>;

/** The try a review that was not finished asks for: the judged try's commit, verdict and findings. The second try
 * goes first in the queue; the third and last goes after everything else queued, told the tickets around it. */
export const Redo = z.strictObject({
  /** null: the judged try made no commit (its report said no change was needed). */
  commit: z.string().nullable(),
  /** The reviews that sent the ticket back so far; absent: 1 (its second try is next), 2: its third and last. */
  n: z.number().int().optional(),
  /** With `n` 2: the commit of every try so far, oldest first, each once. */
  commits: z.array(z.string()).optional(),
  verdict: z.enum(["partly", "not met"]),
  /** The review's not-met lines (all its lines when none says not met), each starting "- ". */
  findings: z.array(z.string()),
  /** That review's file, kept as <num>-review-<n>.md. */
  review: z.string().nullable(),
  /** The first try's base commit. */
  base: z.string().nullable(),
  /** The review wrote `Needs: unity-pass`: the integrator plays it on main (a Unity pass), no worker runs. */
  unity_pass: z.boolean().optional(),
  /** The owner's Finish it asked for this try (ticket 352): one, told only what is missing. */
  finish: z.boolean().optional(),
});
export type Redo = z.infer<typeof Redo>;

/** One failed try of a ticket (sbhub `again`): the model it ran on, the first line of why it failed, the commit the
 * hub judged (null: none). */
export const Fail = z.strictObject({
  model: z.string(),
  why: z.string(),
  commit: z.string().nullable(),
  /** A failed Unity stage (hub_unity.unity_failed): the ticket's next stage runs on the retry model. */
  unity: z.literal(true).optional(),
});
export type Fail = z.infer<typeof Fail>;
/** The most tries a ticket gets (sbhub.py TRIES_MAX): the page says "try 3 of 5". */
export const TRIES_MAX = 5;

export const CheckRun = z.strictObject({
  cmd: z.string(),
  /** null when it timed out. */
  code: z.number().int().nullable(),
  secs: z.number(),
  tail: z.string(),
  /** It exited 0 but its last line, kept here, says NOT JUDGED: neither a pass nor a failure of the code. */
  not_judged: z.string().optional(),
  /** It did not run, and why: a compile of a commit already compiled clean (ticket 256). */
  skipped: z.string().optional(),
});
export type CheckRun = z.infer<typeof CheckRun>;

/** What a queued item waits for. `with` names the ticket (files, after) or map (after) it waits on. `hub`: one of its
 * repo's steps keeps failing in the hub, so the repo is held (Queue.repo_holds, ticket 223). */
export const Waits = z.strictObject({
  kind: z.enum(["files", "limit", "after", "account", "paused", "time", "build", "start", "unity", "hub"]),
  with: z.string().nullable(),
  text: z.string(),
});
export type Waits = z.infer<typeof Waits>;

/** The stored copy of a ticket's Done when (ticket 268). */
export const DoneWhenLock = z.strictObject({ hash: z.string(), text: z.string() });
export type DoneWhenLock = z.infer<typeof DoneWhenLock>;
/** A run's Done when that changed: the list its run was handed, the one on the ticket when compared, and when. */
export const DoneWhenChange = z.strictObject({ was: z.string(), now: z.string(), at: Seconds });
export type DoneWhenChange = z.infer<typeof DoneWhenChange>;

/** One stage an item went through (hub_state.note_stage, ticket 304): appended each time its state changes, and when a
 * new try runs. `at` is the hub's clock; `try` counts from 1 (a queued or running item is on `tries` + 1, any other
 * state keeps the try before it); `agent` is the account it ran on (its runner, else its pinned agent); `note` is the
 * item's note at that moment. */
export const Stage = z.strictObject({
  state: ItemState,
  at: Seconds,
  try: z.number().int(),
  model: z.string().nullable().optional(),
  agent: z.string().nullable().optional(),
  note: z.string(),
  /** The log file name this try wrote (basename only); set on a running stage once its worker starts. */
  log: z.string().optional(),
  /** The byte offset in `log` where this try's output starts. */
  log_from: z.number().int().nonnegative().optional(),
});
export type Stage = z.infer<typeof Stage>;

/** What one session on an item used (hub_usage.session_usage, ticket 276): a worker's try, a review, an integrator or
 * a fixer. A count its program's log does not give is absent, never zero. `shared` is how many tickets the session was
 * split between (a bundle, a map's review). */
const sessionUse = z.strictObject({
  kind: z.enum(["worker", "review", "integrator", "fixer"]),
  at: Seconds,
  ended: Seconds,
  account: z.string().nullable(),
  log_from: z.number().int().optional(),
  model: z.string(),
  tokens_in: z.number().int().optional(),
  tokens_out: z.number().int().optional(),
  cache_read: z.number().int().optional(),
  cache_write: z.number().int().optional(),
  turns: z.number().int().optional(),
  max_context: z.number().int().optional(),
  cost_usd: z.number().optional(),
  shared: z.number().int().optional(),
  /** Seconds and input tokens from the session's start to its first file edit; both absent when it edited nothing. */
  first_edit_secs: z.number().optional(),
  first_edit_tokens: z.number().int().optional(),
});
export type SessionUse = z.infer<typeof sessionUse>;
// named, so the route table writes the name, not the whole shape, into its declaration (TS7056)
export const SessionUse: z.ZodType<SessionUse> = sessionUse;

/** How a finished run ended (ticket 056), set by the hub from the verdict and the worker's typed result; the list and
 * what each means is hub_outcomes.py's. `state` stays what the queue works by. */
export const Outcome = z.enum([
  "done", "unproven", "already_done", "needs_you", "partly", "not_met", "failed", "no_commit", "timeout",
  "broken_checkout", "no_check", "interrupted", "not_run",
]);
export type Outcome = z.infer<typeof Outcome>;

const itemFields = {
  /** Only on a finished item (state done, failed or skipped); absent on one written before ticket 056. */
  outcome: Outcome.optional(),
  /** The commit that counts is an earlier try's (its outcome is then already_done). */
  already: z.boolean().optional(),
  key: z.string(),
  agent: z.string().nullable(),
  state: ItemState,
  note: z.string(),
  commit: z.string().nullable(),
  tries: z.number().int(),
  started: Seconds.nullable(),
  ended: Seconds.nullable(),
  title: z.string().optional(),
  /** Every stage it went through, oldest first, at most 80 (the oldest dropped); kept across hub restarts and when the
   * owner queues it again. Absent on an item written before ticket 304. */
  stages: z.array(Stage).optional(),
  /** The id of the night it belongs to; absent while it waits for Start, and from the hub's own jobs. */
  night: z.string().optional(),
  repo: z.string().optional(),
  runner: z.string().optional(),
  run: z.string().optional(),
  log: z.string().optional(),
  log_start: z.number().int().optional(),
  pid: z.number().int().nullable().optional(),
  /** The process's start time as `ps -o lstart` prints it. */
  pid_start: z.string().nullable().optional(),
  base_sha: z.string().nullable().optional(),
  first_base: z.string().nullable().optional(),
  result: z.string().optional(),
  retry: z.string().optional(),
  /** Every failed try so far, oldest first: it is queued again from its kept work up to five tries (sbhub
   * TRIES_MAX), and goes to Waits for you with these after the last. `tries` is their count. */
  fails: z.array(Fail).optional(),
  /** Null when the hub queued it again with nothing to go on with (sbhub writes the key either way). */
  resume: z.strictObject({ agent: z.string(), log: z.string(), why: z.string() }).nullish(),
  stops: z.number().int().optional(),
  digested: z.boolean().optional(),
  /** recheck: how many times its checks (or its review) ran again, and when they next do (null: waiting for the
   * Recheck button). rechecks is null once a review starts afresh. */
  rechecks: z.number().int().nullable().optional(),
  /** Written by hubs before ticket 137 only: the recheck time is a row of the timers table now. */
  recheck_at: Seconds.nullable().optional(),
  /** Set when its recheck timer fired (an event the inbox applied); the supervisor's next tick runs the checks and clears it. */
  recheck_due: z.boolean().nullable().optional(),
  /** Set when its review timer fired; the review step clears it. */
  review_due: z.boolean().nullable().optional(),
  /** unclean: the checkout's files with unsaved changes that its work waits for. */
  blocking: z.array(z.string()).optional(),
  /** recheck: the repo whose build is broken outside its files; it lands once that builds again (no try spent). */
  held: z.string().nullable().optional(),
  /** recheck: the repo whose Unity does not answer; it lands once Unity answers again (no try spent, ticket 189). */
  unity_down: z.string().optional(),
  /** How many of its own Unity stages in a row left Unity not answering; at UNITY_HANGS_MAX it fails for the owner. */
  unity_hangs: z.number().int().optional(),
  /** job: the repo whose broken build this fix run mends (templates/fix-build.md). */
  fix_build: z.string().optional(),
  /** When it last landed (checks passed): the review timer counts from it, across hub restarts. */
  landed_at: Seconds.optional(),
  media: z.array(z.string()).optional(),
  checks: z.array(CheckRun).optional(),
  /** The second pass's verdict once it gave one (null while none). */
  verdict: Verdict.nullable().optional(),
  /** Set when it landed but its review could not start: why. The commit stays; Recheck runs the review again. */
  unreviewed: z.string().nullable().optional(),
  /** Set on a landed item that was judged but whose ticket's close timed out every time: no second review runs, and
   * it ends once the ticket is closed. */
  unclosed: z.boolean().optional(),
  /** Its review file, <run>/<num>-review.md, once the review started. */
  review: z.string().nullable().optional(),
  /** The one more try its first review asked for (partly or not met): set once, there is no other. Dropped when
   * the owner queues it again. */
  redo: Redo.optional(),
  /** Done, landed and waiting for the owner's look: the review's item lines it could not play (In Play lines with
   * the Unity lock busy, or an owner-only look), and the night's checklist note it was added to (null: none). */
  look: z.strictObject({ lines: z.array(z.string()), note: z.string().nullable() }).optional(),
  /** The hub's own check that passed, kept while the review runs (or waits to run again); null after. */
  checked: z.string().nullable().optional(),
  /** Set each time the hub looks for work, on a queued item only. */
  waits: Waits.optional(),
  /** The owner's Stop, with the reason and when: set while its worker is being ended, kept on the item it ended
   * (skipped, "stopped by you"). Dropped when the owner queues it again. */
  stop_asked: z.strictObject({ reason: z.string(), at: Seconds, wrap_up: z.union([Seconds, z.literal(false)]).optional() }).optional(),
  /** Why it started off its pinned account (that account was at a limit, signed out or gone). */
  fell: z.string().optional(),
  /** How many actions the worker's hook refused so far, and the last few; absent until the first refusal. */
  refused: z.number().int().optional(),
  refused_lines: z.array(z.string()).optional(),
  /** What its tries cost so far (sbhub `_add_spend`); written onto the ticket's note when the item ends. */
  spend: z.strictObject({
    run_minutes: z.number(),
    check_minutes: z.number(),
    tries: z.number().int(),
    model: z.string(),
    account: z.string().nullable(),
    tokens_in: z.number().optional(),
    tokens_out: z.number().optional(),
    cache_read: z.number().optional(),
    cost_usd: z.number().optional(),
  }).optional(),
  /** Every session that ran on it, oldest first; kept through later tries and into history.db. */
  sessions: z.array(SessionUse).optional(),
  /** obsidian:// links to its notes, added by the TypeScript server (links.ts). */
  links: Links,
};

/** What a landed ticket's review waits for (ticket 297): its map's tickets the run has yet to end, counted by what
 * they are at; or its map's review already running; or, until `counter_until`, room on another program (ticket 290).
 * On a map set `gate=feature` (ticket 375) `feature` names the feature it is reviewed with, and the counts are that
 * feature's tickets alone. */
export const ReviewHold = z.strictObject({
  feature: z.string().optional(),
  queued: z.number().int().optional(),
  running: z.number().int().optional(),
  checking: z.number().int().optional(),
  recheck: z.number().int().optional(),
  asks: z.number().int().optional(),
  handed: z.number().int().optional(),
  reviewing: z.boolean().optional(),
  counter_until: Seconds.optional(),
});
export type ReviewHold = z.infer<typeof ReviewHold>;

export const TicketItem = z.strictObject({
  ...itemFields,
  kind: z.literal("ticket"),
  map: z.string().optional(),
  /** Kept when it starts, so History draws it as it ran: its map's title and what it comes after (map#num). */
  map_title: z.string().optional(),
  after: z.array(z.string()).optional(),
  model: z.string().nullable().optional(),
  /** The ticket's own worktree and branch when its repo runs tickets side by side (`git config sb.parallel`). */
  tree: z.string().nullable().optional(),
  branch: z.string().nullable().optional(),
  /** Its paths while it runs in a worktree: another ticket whose paths meet these waits. */
  paths: z.array(z.string()).nullable().optional(),
  /** The stack layer (git branch) it is built on and lands on (ticket 194); null for a ticket of the checkout. */
  layer: z.string().nullable().optional(),
  /** Its last Claude try's session id and the config dir it ran under: a stop, a restart or the review's one more
   * try resumes it (`claude --resume`); dropped when that resume fails or the try ran on agy. */
  session: z.string().optional(),
  session_dir: z.string().optional(),
  /** While it is in its Unity stage (landed, the Unity lock held, an integrator compiling and playing it on the main
   * folder): the landing's commits, the lock, the integrator's pid, log and report folder. Its fields are the
   * hub's own bookkeeping and may grow, so they are not listed. */
  integrate: z.record(z.string(), z.unknown()).optional(),
  /** The keys of its wave (ticket 275), in order: the queued tickets of one map linked by blocked-by land together. */
  wave: z.array(z.string()).optional(),
  /** Its checks passed in a wave and it waits, not landed, for the wave's last ticket. */
  wave_held: z.boolean().optional(),
  /** Its own review found its work clean, so the ticket after it in the wave may start; null until that review. */
  wave_clean: z.boolean().nullable().optional(),
  /** The review's look lines for it, kept until the wave lands and it resolves. */
  wave_look: z.record(z.string(), z.unknown()).nullable().optional(),
  /** The worktree of the wave's ticket before it, which its own worktree is cut from. */
  wave_after: z.string().optional(),
  /** Queued for a Unity pass: its work is already in the main folder, so no worker runs; the integrator plays it. */
  integrate_only: z.boolean().optional(),
  /** Queued only to land its finished branch (ticket 345): no worker runs for it, and one repo's land one after the
   * other, lowest first. Gone once it landed or is queued for a worker again. */
  land_n: z.number().int().positive().optional(),
  /** The owner sent it on with Finish it (ticket 352): one try from the work that is there, then it waits again. */
  finish: z.boolean().optional(),
  /** The accounts its next tries never run on: each ended a try with no commit and its work left unsaved
   * (ticket 270). With none other in the pool, it waits for one. */
  not_on: z.array(z.string()).optional(),
  /** Set when its work landed and compiled but no integrator played its In Play lines (Codex, or an integrator that
   * could not start or ended with no verdict): why. It waits, queued with integrate_only, for an integrator. */
  unplayed: z.string().optional(),
  /** Its Unity stage's after-landing checks passed: the commit they compiled and when. Kept apart from `played`. */
  compiled: z.strictObject({ sha: z.string(), at: Seconds }).nullable().optional(),
  /** Its integrator played it and said it works: the commit it played, when, who and the report. Null or absent:
   * nothing was played, whatever compiled. */
  played: z
    .strictObject({ sha: z.string(), at: Seconds, by: z.string(), report: z.string().nullable() })
    .nullable()
    .optional(),
  /** Its worker's open question (ticket 134): the question card's id and words, the session and worktree that asked,
   * when, and the owner's answer once given (null before); dropped once the resumed run starts. */
  asks: z.strictObject({
    qid: z.string(),
    q: z.string(),
    session: z.string().nullable(),
    session_dir: z.string().nullable(),
    tree: z.string().nullable(),
    at: Seconds,
    answer: z.string().nullable(),
  }).optional(),
  /** The chat that queued it: its finished work goes to that chat while it is joined to the run (ticket 172). */
  by: z.string().optional(),
  /** Its last check (ticket 141): the id its check's writes carry, when it began, the state it came from, whether
   * the worker ran past its limit or only the checks run again, and the commit once it began landing. */
  check: z
    .strictObject({
      id: z.string(),
      at: Seconds.optional(),
      from: z.string().nullable().optional(),
      over: z.boolean().optional(),
      recheck: z.boolean().optional(),
      sha: z.string().optional(),
    })
    .optional(),
  /** Its Opus review's process while it is in review (ticket 141): a restarted hub adopts it by pid and start time. */
  review_run: z
    .strictObject({
      pid: z.number().int().nullable(),
      pid_start: z.string().nullable(),
      agent: z.string().nullable(),
      log: z.string().nullable(),
      start: z.number(),
      limit: z.number(),
      fit: z.string().nullable(),
      at: Seconds,
      /** Its throwaway worktree and the repo it was cut from: removed once the adopted review ends. */
      tree: z.string().nullable().optional(),
      repo: z.string().nullable().optional(),
      /** The ticket's own key when it is judged alone on a map set `gate=feature` (ticket 375). */
      unit: z.string().optional(),
    })
    .optional(),
  /** While `handed`: the chat it waits for, and since when. */
  handed: z.strictObject({ to: z.string(), at: Seconds }).optional(),
  /** The chats it was handed to that let it lie (Hub.orphans took it back): it never goes back to one of them. */
  orphaned_from: z.array(z.string()).optional(),
  /** The Done when its run was handed (ticket 268): the hash and text of the ticket's `## Done when` when it first
   * started, kept across its tries and hub restarts, and moved only by the owner's own edit from the panel. */
  done_when_lock: DoneWhenLock.optional(),
  /** Outcome "Done when changed" (ticket 268): the ticket's Done when was not the stored copy when it came to land (or
   * to its review). Nothing landed: it waits as recheck with no due time (or landed, unreviewed) for the owner to
   * accept the new list or put the old one back (POST /api/ticket/done_when_accept or done_when_restore). */
  done_when_changed: DoneWhenChange.optional(),
  /** On a `landed` ticket: why its review has not started; absent when nothing holds it. */
  review_hold: ReviewHold.optional(),
  /** That chat asked to land it or send it back; the hub does it at its next tick. */
  integrate_ask: z.strictObject({ action: z.enum(["land", "back"]), by: z.string(), note: z.string(), at: Seconds }).optional(),
  /** While a joined chat builds it itself (`runner` "chat", `agent` that chat, ticket 173): the account choice it had
   * before, given back when it leaves the chat. */
  agent_was: z.string().nullable().optional(),
  /** Back in the queue after the chat that took it left: its worktree holds the chat's work, and a worker goes on there. */
  from_chat: z.boolean().optional(),
  /** A bundle (ticket 117): 2 to 4 tickets of one map that one worker builds in order, one commit each, queued as this
   * one item keyed by its first ticket; `keys` are its tickets in bundle order. Once its worker ended the hub judges
   * them one by one and saves each outcome in `done` (with `cut`, why the worker ended before its work did, and
   * `total`, the run's whole spend), so a restart goes on from there; then each ticket becomes an item of its own. */
  bundle: z.strictObject({
    name: z.string(),
    keys: z.array(z.string()).min(2),
    done: z.array(z.record(z.string(), z.unknown())).optional(),
    cut: z.string().nullable().optional(),
    total: z.record(z.string(), z.unknown()).optional(),
    /** The worker session, waiting to be split between its tickets. */
    session: SessionUse.optional(),
    /** What the hub judged before the integrator ran (per ticket), and the commit each ticket made. */
    pre_done: z.record(z.string(), z.record(z.string(), z.unknown())).optional(),
    commits: z.record(z.string(), z.unknown()).optional(),
  }).optional(),
  /** The bundle it ran in, or went back to the queue from: it runs alone from then on. */
  from_bundle: z.string().optional(),
  /** The chat said it is built; the hub runs its checks at its next tick. */
  done_ask: z.strictObject({ by: z.string(), note: z.string(), at: Seconds }).optional(),
  /** Its checks failed after the chat said it was built: why, and since when. It stays the chat's to fix. */
  chat_back: z.string().optional(),
  chat_back_at: Seconds.optional(),
});
export type TicketItem = z.infer<typeof TicketItem>;

export const JobItem = z.strictObject({
  ...itemFields,
  kind: z.literal("job"),
  model: z.string().nullable(),
  project: z.string(),
  repo: z.string(),
  prompt: z.string(),
  hash: z.string(),
  name: z.string(),
  title: z.string(),
  created: Seconds,
  /** Held until then (a job queued with `at`). */
  not_before: Seconds.optional(),
  close_off: z.literal(true).optional(),
  /** One of the hub's own jobs (a final review, a build fix): it runs outside any run. */
  hub: z.literal(true).optional(),
});
export type JobItem = z.infer<typeof JobItem>;

export const QueueItem = z.discriminatedUnion("kind", [TicketItem, JobItem]);
export type QueueItem = z.infer<typeof QueueItem>;

/** One repo with something queued or running. */
export const RepoLoad = z.strictObject({
  /** `git config sb.parallel`, 1 to 8; with `auto`, how many its tickets' files let run at once now. */
  at_once: z.number().int(),
  /** `sb.parallel` is "auto": the repo sets no number, so files, ticket order and the accounts' room decide. */
  auto: z.boolean().optional(),
  running: z.number().int(),
  /** The most of its queued tickets that could run side by side given their files. */
  side_by_side: z.number().int(),
});
export type RepoLoad = z.infer<typeof RepoLoad>;

/** A repo's build as its after-landing checks last saw it: `green`, the newest commit whose checks passed; `errors`,
 * the last compile errors seen (by the landing of `errors_by`, at `errors_at`); `broken` while the checkout keeps a
 * landing that does not compile and could not be backed out; `held` while it does not build for a reason outside
 * any ticket's files. */
export const Build = z.strictObject({
  green: z.string().optional(),
  /** The newest clean compiles in the Editor, by commit: the hub does not compile such a commit again (ticket 256). */
  compiled: z.array(z.strictObject({ sha: z.string(), by: z.string(), at: Seconds })).optional(),
  errors: z.array(z.string()).optional(),
  errors_by: z.string().nullable().optional(),
  errors_at: Seconds.optional(),
  broken: z.boolean().optional(),
  /** While the build is broken outside any ticket's files: the check that failed, whether it runs after landing, the
   * files it names, and the commit and time it last ran on. Its repo starts nothing new until it passes. */
  held: z
    .strictObject({ cmd: z.string(), after: z.boolean(), files: z.array(z.string()), head: z.string(), at: Seconds })
    .optional(),
  /** The one fix run of this break: its job's key (null when it could not be queued), whether it ended, and the id of
   * the question put to the owner when it could not mend it. */
  fix: z.strictObject({ key: z.string().nullable(), ended: z.boolean(), asked: z.string().optional() }).optional(),
});
export type Build = z.infer<typeof Build>;

export const Queue = z.strictObject({
  version: z.number().int(),
  seeded: z.boolean(),
  paused: z.boolean(),
  /** Why the hub paused the queue by itself ("paused: three tickets in a row failed with …"); absent otherwise. */
  note: z.string().nullable().optional(),
  agent: z.string().nullable(),
  items: z.array(QueueItem),
  /** The queued maps in run order: in a repo the hub starts tickets only from the first one with work or something
   * to start. A ticket queued alone is a map of one. Absent from a queue saved before maps. */
  maps: z.array(z.string()).optional(),
  agents: z.array(z.string()).optional(),
  stop_at: Seconds.nullable().optional(),
  final_review: z.boolean().optional(),
  /** Repo -> its percent of the building time, as saved. A repo it does not name takes its part of the rest; absent:
   * the defaults, the game 50 and every other repo an equal part (sbqueue `shares_of`, ticket 377). */
  shares: z.record(z.string(), z.number().int().min(0).max(100)).optional(),
  /** The id of the night that is live or stopping, null when none is. */
  night: z.string().nullable().optional(),
  /** Finished items taken off the list that history.db has not taken yet (a write to it failed and waits to be tried
   * again). Never in GET /api/state: GET /api/history serves the cleared items (ticket 243). */
  cleared: z.array(QueueItem).optional(),
  /** Map -> tonight's run board. */
  runs: z.record(z.string(), z.string()).optional(),
  /** Repo -> the night's first base, for the final review. */
  bases: z.record(z.string(), z.strictObject({ sha: z.string().nullable(), project: z.string().nullable() })).optional(),
  /** Written by hubs before ticket 137 only: the day's close-off is a row of the timers table now. */
  close_off_day: z.string().optional(),
  /** The day (YYYY-MM-DD) whose close-off timer fired: the next tick queues the close-off job and clears it. */
  close_off_due: z.string().nullable().optional(),
  /** The stop time, once its timer fired: the queue starts nothing until it is empty, then this is cleared. */
  stop_due: Seconds.nullable().optional(),
  /** Set while the queue has started and ended nothing for an hour with work queued (sbhub `_stall`): since when
   * nothing moved, when it was noticed, the item that holds it and why, and the question asked of the owner. */
  stall: z
    .strictObject({
      since: Seconds,
      at: Seconds,
      key: z.string().nullable(),
      text: z.string().nullable(),
      queued: z.number().int(),
      asked: z.string().nullable().optional(),
      paused: z.boolean().optional(),
    })
    .optional(),
  /** Repo -> its load, for each repo with anything queued or running. */
  repos: z.record(z.string(), RepoLoad).optional(),
  /** Repo -> what the hub knows of its build from the after-landing checks. */
  builds: z.record(z.string(), Build).optional(),
  /** Queue key -> the landing whose after-landing checks run now (sbhub TicketRun.checking, ticket 185): with only
   * `unity:` lines it holds no lock, so a restarted hub backs it out from here. */
  checking: z.record(z.string(), Landing).optional(),
  /** Repo -> since when its Unity Editor does not answer editor_status, when it was last asked and why it failed
   * (ticket 189): nothing lands and no integrator starts there until it answers. */
  unity_down: z.record(z.string(), z.strictObject({ since: Seconds, at: Seconds, why: z.string() })).optional(),
  /** Landed hub changes waiting to switch on in one restart (ticket 135): how many, what they wait for (null: it
   * switches on now) and since when. */
  hub_update: z.strictObject({ changes: z.number().int(), waits: z.string().nullable(), since: Seconds }).optional(),
  /** A switch whose check failed put the hub back on the previous build `sha` (ticket 135): the new build `to`,
   * why it failed and when. */
  hub_pinned: z.strictObject({ sha: z.string(), to: z.string().nullable(), why: z.string(), at: Seconds }).optional(),
  /** Step of the queue loop -> its error, while it has failed the same way three passes in a row (sbhub
   * `_step_stuck`, ticket 239): the other steps go on; since when, and the id of the one question put to the owner
   * (null when the hub restarted onto newer code instead). Gone once the step runs clean. */
  failing_steps: z
    .record(z.string(), z.strictObject({ error: z.string(), since: Seconds, asked: z.string().nullable() }))
    .optional(),
  /** Repo -> its hold, while one of its steps (start, finish, check, recheck, land, review) has failed the same way
   * three passes in a row (sbhub `_hold_repo`, ticket 223): nothing new starts in it, the other repos go on. `key`:
   * the item it failed on last; `asked`: the owner's question, whose Retry lifts it (a hub restart does too). */
  repo_holds: z
    .record(
      z.string(),
      z.strictObject({
        step: z.string(),
        error: z.string(),
        since: Seconds,
        key: z.string().nullable(),
        asked: z.string().nullable(),
      }),
    )
    .optional(),
  /** Set while the queue loop's passes end in an error (sbhub `Supervisor.tick_error`, ticket 224): the error, how many
   * passes in a row ended in it, and since when. Gone once a pass ends well. */
  tick_error: z.strictObject({ error: z.string(), passes: z.number().int(), since: Seconds }).optional(),
  /** Queue key -> a landing whose undo failed (sbhub hold_undo, ticket 192): its map and the tickets whose paths touch
   * its files wait for the owner, who is asked once (`asked`: the question's id); the repo's other maps go on. */
  undo_failed: z
    .record(
      z.string(),
      z.strictObject({
        repo: z.string(),
        map: z.string(),
        files: z.array(z.string()),
        before: z.string(),
        sha: z.string(),
        own: z.array(z.string()),
        err: z.string(),
        at: Seconds,
        asked: z.string().nullable(),
      }),
    )
    .optional(),
});
export type Queue = z.infer<typeof Queue>;

// ---- nights: one sb tonight ----

export const NightState = z.enum(["live", "stopping", "ended"]);
export type NightState = z.infer<typeof NightState>;
/** finished: its last item was judged; stopped: you stopped it after what ran; stop_time: the queue's stop time passed;
 * fresh: you started a fresh run, which took over what it had not finished. */
export const NightHow = z.enum(["finished", "stopped", "stop_time", "fresh"]);
export type NightHow = z.infer<typeof NightHow>;

export const NightCounts = z.strictObject({
  items: z.number().int(),
  queued: z.number().int(),
  /** At work or not judged yet (running, landed, review, recheck, unclean). */
  running: z.number().int(),
  done: z.number().int(),
  failed: z.number().int(),
  /** Of the failed, those whose work landed (the second pass said partly or not met). Absent from an older hub. */
  landed: z.number().int().optional(),
  skipped: z.number().int(),
  not_reached: z.number().int(),
  /** Landed (its commit is in the code) but its review could not start: counted apart so a night cannot end quietly. */
  unreviewed: z.number().int(),
});

export const Night = z.strictObject({
  id: z.string(),
  name: z.string(),
  started: Seconds,
  /** The session that started it; null when none said. */
  by: z.string().nullable(),
  state: NightState,
  ended: Seconds.nullable(),
  how: NightHow.nullable(),
  /** What a stop left out of the line: open tickets (and jobs) that never started. */
  not_reached: z.array(z.strictObject({ key: z.string(), title: z.string() })),
  /** True: it ends by itself once its work is judged (sb tonight). False: it stays open until it is stopped. */
  drain: z.boolean(),
  /** Kept when it ended, so History draws it as it was: its maps in the queue's order and each repo's limits. */
  maps: z.array(z.string()).optional(),
  repos: z.record(z.string(), RepoLoad).optional(),
  counts: NightCounts,
});
export type Night = z.infer<typeof Night>;

export const NightsAnswer = z.strictObject({ nights: z.array(Night) });
export const NightDetail = z.strictObject({ night: Night.extend({ items: z.array(QueueItem) }) });
/** One ticket in the night summary; a field it does not have is left out. */
export const NightSummaryTicket = z.strictObject({
  key: z.string(),
  title: z.string().optional(),
  map: z.string(),
  /** The item's state, or "not reached". */
  state: z.string(),
  /** The note's first line. */
  note: z.string().optional(),
  commit: z.string().optional(),
  checks: z.array(z.strictObject({ command: z.string(), result: z.enum(["pass", "fail"]) })).optional(),
  look: z.strictObject({ lines: z.array(z.string()), note: z.string().nullable() }).optional(),
  run: z.string().optional(),
  report: z.string().optional(),
});
/** An account's use (0 to 1) and reset times as local "YYYY-MM-DD HH:MM". */
export const NightSummaryAccount = z.strictObject({
  name: z.string(),
  five_hour: z.number().optional(),
  five_hour_resets: z.string().optional(),
  seven_day: z.number().optional(),
  seven_day_resets: z.string().optional(),
  read: z.string().optional(),
  login: z.literal("expired").optional(),
  limited_until: z.string().optional(),
});
/** GET /api/night-summary: what the morning job reads of one night, in a few thousand tokens. */
export const NightSummary = z.strictObject({
  night: z.strictObject({ id: z.string(), name: z.string(), state: NightState, how: NightHow.optional(), started: z.string(), ended: z.string().optional() }).nullable(),
  tickets: z.array(NightSummaryTicket),
  /** The tickets with nothing to tell but their state: map, then state, then ticket numbers. */
  rest: z.record(z.string(), z.record(z.string(), z.array(z.number().int()))),
  accounts: z.array(NightSummaryAccount),
  /** Other nights that ended in the last day. */
  other_nights: z.array(z.string()),
});
export const NightAnswer = z.strictObject({ ok: z.literal(true), night: Night });
export const NightStartBody = z.strictObject({ name: z.string().nullable().optional(), by: z.string().nullable().optional(), drain: z.boolean().optional() });
export const NightRenameBody = z.strictObject({ name: z.string() });
export const NightStopBody = z.strictObject({ mode: z.literal("after") });
/** Fresh run: the live run ends now and a new one takes over what it has not finished; no name keeps the old one. */
export const NightFreshBody = z.strictObject({ name: z.string().nullable().optional(), by: z.string().nullable().optional() });
/** The new run, the one that ended, and how many items moved over. */
export const NightFreshAnswer = z.strictObject({ ok: z.literal(true), night: Night, ended: Night, carried: z.number().int() });

/** A chat joins the live run (ticket 170): only joined chats show on the board, and the hub keeps only their hooks. */
export const RunJoinBody = z.strictObject({ agent: z.string(), role: JoinRole, cwd: z.string().optional() });
export const RunJoinAnswer = z.strictObject({ ok: z.literal(true), agent: z.string(), joined: Joined });
export const RunLeaveBody = z.strictObject({ agent: z.string() });
export const RunIntegrateBody = z.strictObject({ agent: z.string(), key: z.string(), action: z.enum(["land", "back"]), note: z.string().optional() });
/** A joined chat takes a queued ticket to build itself (ticket 173): its worktree, branch, base commit and brief. */
export const RunTakeBody = z.strictObject({ agent: z.string(), key: z.string() });
export const RunTakeAnswer = z.strictObject({ ok: z.literal(true), key: z.string(), tree: z.string(), branch: z.string(), base: z.string(), brief: z.string() });
/** The chat says the ticket it took is built: the hub runs its checks and hands it on. */
export const RunDoneBody = z.strictObject({ agent: z.string(), key: z.string(), note: z.string().optional() });

// ---- providers: the hub's own panel is strict, a project's script may add anything ----

export const Level = z.enum(["ok", "warn", "bad"]);
export type Level = z.infer<typeof Level>;

export const StatusWidget = z.strictObject({ kind: z.literal("status"), label: z.string(), value: z.string(), level: Level });
export const LogWidget = z.strictObject({ kind: z.literal("log"), label: z.string(), lines: z.array(z.string()) });

/** The panel sbhub.py's generic_provider builds for every project with an agent. */
export const RepoProvider = z.strictObject({
  title: z.literal("Repo and maps"),
  icon: z.literal("git"),
  widgets: z.array(z.discriminatedUnion("kind", [StatusWidget, LogWidget])),
});

/** Any panel: one from a project's .sb/providers script, or the hub's own. */
export const ProviderPanel = z.looseObject({
  title: z.string(),
  icon: z.string().optional(),
  widgets: z.array(z.looseObject({ kind: z.string().optional(), label: z.string().optional() })),
});
export type ProviderPanel = z.infer<typeof ProviderPanel>;

// ---- GET answers ----

/** One action in a session's trail: a tool call, a subagent's run, a prompt or the end of a turn. */
export const TrailAction = z.strictObject({
  tool: z.string(),
  label: z.string(),
  start: Seconds,
  /** null while it runs. */
  end: Seconds.nullable(),
  /** null while it runs; false when the tool failed. */
  ok: z.boolean().nullable(),
  /** A subagent's run rather than a tool call. */
  sub: z.boolean(),
});
export type TrailAction = z.infer<typeof TrailAction>;

/** The last 40 actions of one agent, oldest first. Served by GET /api/trail, never part of /api/state. */
export const Trail = z.strictObject({
  agent: z.string(),
  /** Context used, in percent, when a report said so. */
  ctx: z.number().nullable(),
  /** When the agent ended; its trail goes ten minutes later. */
  ended: Seconds.nullable(),
  actions: z.array(TrailAction).max(40),
});
export type Trail = z.infer<typeof Trail>;

/** How a run ended; unknown for a run in the vault the queue never judged. */
export const RunOutcome = z.enum([...Outcome.options, "unknown"]);
export type RunOutcome = z.infer<typeof RunOutcome>;

/** One run of one ticket, from the queue's items and the vault's run folders. */
export const Run = z.strictObject({
  /** `<map>#<number>`, as a queue item's key. */
  key: z.string(),
  title: z.string(),
  project: z.string(),
  map: z.string(),
  outcome: RunOutcome,
  /** Why it did not finish, in plain words; empty for a run that is done. */
  reason: z.string(),
  account: z.string().nullable(),
  model: z.string().nullable(),
  started: Seconds.nullable(),
  ended: Seconds.nullable(),
  /** When its work landed: a failed run with one needs the owner's look, nothing broke. */
  landed_at: Seconds.nullable().optional(),
  commit: z.string().nullable(),
  tries: z.number().int(),
  /** How many actions the worker's hook refused, and the last few ("refused: Bash: ..."). */
  refused: z.number().int(),
  refused_lines: z.array(z.string()),
  /** File names in its <number>-media folder, served by api/media?key=&name=. */
  pictures: z.array(z.string()),
  links: Links,
});
export type Run = z.infer<typeof Run>;

/** One page of runs, newest first; `total` counts every run in the time range asked for. */
export const RunsPage = z.strictObject({ runs: z.array(Run), total: z.number().int(), offset: z.number().int(), limit: z.number().int() });
export type RunsPage = z.infer<typeof RunsPage>;

/** GET /api/history: one page of the finished items cleared off the queue's list (no run's), newest first. The hub
 * keeps them in history.db, out of its state file and out of GET /api/state (ticket 243). */
export const HistoryPage = z.strictObject({ items: z.array(QueueItem), total: z.number().int(), offset: z.number().int(), limit: z.number().int() });
export type HistoryPage = z.infer<typeof HistoryPage>;

/** What the run viewer shows: the run, its checks, its report and the end of its log (null where it has none). */
export const RunDetail = z.strictObject({ run: Run, checks: z.array(CheckRun), report: z.string().nullable(), log: z.string().nullable() });
export type RunDetail = z.infer<typeof RunDetail>;

/** One stretch of work a chat (not a queue worker) did on a ticket: from its first report on it to its last. */
export const ChatRun = z.strictObject({
  key: z.string(),
  agent: z.string(),
  /** The run that was live when it started; null when none was. */
  night: z.string().nullable().optional(),
  started: Seconds,
  last: Seconds,
  /** The ticket left the open list while the chat worked on it: resolved. */
  closed: z.boolean().optional(),
});
export type ChatRun = z.infer<typeof ChatRun>;

/** One row of the timers table (ticket 137): what the scheduler turns into an event when `due` comes. */
export const TimerRow = z.strictObject({
  id: z.number().int(),
  /** How many times the row was set: each set is its own event, even for the same time. */
  gen: z.number().int().optional(),
  kind: z.enum(["recheck", "review", "close_off", "stop"]),
  target: z.string(),
  due: Seconds,
  repeat: z.number().nullable(),
  status: z.enum(["pending", "done"]),
});
export type TimerRow = z.infer<typeof TimerRow>;

/** Where an agent's work goes (ticket 217): its folder's HEAD, a branch or "detached at <commit>" (a review's
 * worktree). `main`: that folder is the repo's main folder, not a worktree of its own. */
export const Branch = z.strictObject({ name: z.string(), main: z.boolean() });
export type Branch = z.infer<typeof Branch>;

/** One account's 5-hour window (ticket 205, hub_window.py): `used` is the highest share of the limit sampled in it,
 * `busy_h` the hours a session of the account ran, `queued_h` the hours work was queued or running. */
export const UsageWindow = z.strictObject({ end: Seconds, used: z.number(), busy_h: z.number(), queued_h: z.number(), current: z.boolean() });
export type UsageWindow = z.infer<typeof UsageWindow>;
/** The current window and the last 14 of each account; `share` is busy over queued hours across all of them, null
 * when nothing was queued. */
export const WindowUse = z.strictObject({
  share: z.number().nullable(),
  busy_h: z.number(),
  queued_h: z.number(),
  accounts: z.array(z.strictObject({ name: z.string(), windows: z.array(UsageWindow) })),
});
export type WindowUse = z.infer<typeof WindowUse>;

/** What the sweep of resolved tickets' work folders could not remove in one repo (ticket 282): `count` folders of
 * `bytes` on disk, and each thing kept with why; a `tree` of null is a branch whose folder is gone. */
export const KeptFolders = z.strictObject({
  count: z.number().int(),
  bytes: z.number().int(),
  items: z.array(z.strictObject({ key: z.string(), branch: z.string(), tree: z.string().nullable(), reason: z.string(), bytes: z.number().int() })),
});
export type KeptFolders = z.infer<typeof KeptFolders>;

export const State = z.strictObject({
  /** A queue item's key or a joined chat's id -> the branch its agent works in; only live ones, and none for a folder
   * that is gone. */
  branches: z.record(z.string(), Branch).optional(),
  /** The timers waiting, soonest first: the Run tab lists what is due next. */
  timers: z.array(TimerRow).optional(),
  agents: z.record(z.string(), AgentRow),
  /** The chats' stretches of work of the last 7 days, oldest first; absent until a chat has reported a matched ticket. */
  chat_runs: z.array(ChatRun).optional(),
  locks: z.record(z.string(), Lock),
  questions: z.record(z.string(), Question),
  /** Session id -> the agent id it reports as. */
  aliases: z.record(z.string(), z.string()),
  /** Map -> the live session in charge of it. Absent from a state saved before this. */
  charge: z.record(z.string(), z.string()).optional(),
  messages: z.record(z.string(), Message),
  queue: Queue,
  installed: z.record(z.string(), Installed),
  /** Ended runs the owner has opened, as `<key>@<ended>`, oldest first. */
  seen: z.array(z.string()),
  now: Seconds,
  /** Project path -> its panels. */
  providers: z.record(z.string(), z.array(ProviderPanel)),
  /** Every branch the hub made whose commits are not on its repo's session branch, with why (sbhub `unlanded`). */
  unlanded: z
    .array(
      z.strictObject({
        repo: z.string(),
        branch: z.string(),
        tree: z.string().nullable(),
        ticket: z.string().nullable(),
        commits: z.number().int(),
        reason: z.string(),
      }),
    )
    .optional(),
  /** Repo path -> the folders and branches of its resolved tickets that are still there; absent when none is. */
  kept_folders: z.record(z.string(), KeptFolders).optional(),
  /** Who holds ~/.sb-hub/queue.lock: `mine` is false on a hub that serves read-only beside another that runs the queue. */
  queue_lock: z.strictObject({ mine: z.boolean(), holder: z.string() }).optional(),
  /** How much of each 5-hour window was used; absent until a usage sample is on the hub's record. */
  windows: WindowUse.optional(),
  /** When the hub last put its usage samples on the record: in state.json only, not in the answer. */
  usage_sampled: Seconds.optional(),
  /** The open tickets' last good read (`at`; null: none since the hub started) and, while reads fail, since when and why the newest did. */
  tickets_read: z.strictObject({ at: Seconds.nullable(), failing_since: Seconds.nullable(), why: z.string().nullable() }).optional(),
});
export type State = z.infer<typeof State>;

export const TicketState = z.enum(["ready", "blocked", "claimed", "waits for you", "not ready"]);
export type TicketState = z.infer<typeof TicketState>;

/** One open ticket: sbmap's `tickets --json` row plus the hub's state, reason and queued. */
export const TicketRow = z.strictObject({
  map: z.string(),
  num: z.number().int(),
  title: z.string(),
  why: z.string(),
  type: z.string(),
  status: z.enum(["open", "claimed"]),
  priority: z.string().nullable(),
  blocked_by: z.array(z.union([z.number().int(), z.string()])),
  blocked_by_open: z.array(z.union([z.number().int(), z.string()])),
  paths: z.array(z.string()),
  /** The functions and classes it changes (`sbmap new --names`), [] when it names none; optional while an older
   * sbmap runs. */
  names: z.array(z.string()).optional(),
  tier: z.string(),
  /** Its stack layer (a git branch of its map's `stack`) and that stack, bottom to top (ticket 194); optional while
   * an older hub runs. */
  layer: z.string().nullable().optional(),
  stack: z.array(z.string()).optional(),
  /** On a map set `gate=feature` (ticket 375): it is reviewed with its feature, or alone when it says `gate=ticket`
   * itself. Absent on every other map. */
  gate: z.enum(["feature", "ticket"]).optional(),
  /** Its Unity turn makes a full build of the project, so it may take 90 minutes, not 40 (`unity=build`). */
  unity: z.enum(["build"]).optional(),
  /** On the fix ticket a feature's review left (ticket 376): the tickets that review is finished with. Absent on every
   * other ticket. */
  fixes: z.array(z.number().int()).optional(),
  map_paused: z.literal(true).optional(),
  /** Who can tell it is done: "tests" (a worker's checks) or "owner" (a ticket the owner checks; never run). */
  check: z.enum(["tests", "owner"]),
  has_done_when: z.boolean(),
  done_when: z.string(),
  question: z.string(),
  /** A decision ticket's `## Options`, the ➡️ one recommended; optional while an older hub runs. */
  options: z.array(z.strictObject({ text: z.string(), recommended: z.boolean() })).optional(),
  /** The owner's answer to a decision ticket (sbmap rule); null until they answer. */
  ruling: z.string().nullable().optional(),
  /** What was ruled on it: its `## Not decided` entries with their `R:` lines, then its `R:` comments, oldest first;
   * they go in the worker's brief. Optional while an older sbmap runs. */
  rulings: z.array(z.string()).optional(),
  /** Why it cannot run alone tonight, one plain reason each; [] when ready. sbmap's not_ready (ticket 245) as the
   * hub judges it (ticket 246): only the light reasons for a ticket filed before the rules, or the not-ready ticket in
   * front of it. A ticket new to the queue with reasons is not queued. Optional while an older sbmap runs. */
  not_ready: z.array(z.string()).optional(),
  /** The day it was filed (YYYY-MM-DD), null when its file has none. The queue holds a ticket filed on or before
   * sbqueue.READY_SINCE only to the light ready rules (ticket 246). Optional while an older sbmap runs. */
  created: z.string().nullable().optional(),
  out: z.string(),
  checks: z.array(z.string()),
  /** Where its checks came from: its own, its map's, the repo's .sb/checks, or "" when it has none. */
  checks_from: z.enum(["ticket", "map", "repo", ""]).optional(),
  /** The Contract of each resolved ticket this one is blocked by (direct blockers), with its title; they go in the
   * worker's brief (ticket 272). Optional while an older sbmap runs. */
  contracts: z.array(z.object({ title: z.string(), text: z.string() })).optional(),
  after: z.array(z.object({ title: z.string(), text: z.string() })).optional(),
  /** The map's digest.md (cut at 40 lines) and its path: the briefs carry the first (ticket 288). */
  digest: z.string().optional(),
  digest_path: z.string().optional(),
  repo: z.string(),
  file: z.string(),
  map_title: z.string(),
  map_order: z.number().int(),
  claimed_by: z.string().nullable(),
  /** The account its front matter pins it to; null when none. */
  agent: z.string().nullable().optional(),
  /** The bundle (2 to 4 tickets one worker runs together) this ticket is in and its 1-based place; null when none. */
  bundle: z.string().nullable().optional(),
  position: z.number().int().nullable().optional(),
  queued: z.boolean(),
  state: TicketState,
  reason: z.string(),
  /** obsidian:// links to its notes, added by the TypeScript server (links.ts). */
  links: Links,
});
export type TicketRow = z.infer<typeof TicketRow>;
export const Tickets = z.array(TicketRow);

/** A ticket another ticket comes after: in this map or another; `num` is null when it names a whole map. */
export const Blocker = z.strictObject({
  map: z.string(),
  num: z.number().int().nullable(),
  title: z.string(),
  /** The ticket's or map's status; "missing" when the reference points nowhere. */
  status: z.string(),
});

/** One ticket of GET /api/map: open, claimed, resolved or out of scope. */
export const MapTicket = z.strictObject({
  num: z.number().int(),
  title: z.string(),
  type: z.string(),
  status: z.enum(["open", "claimed", "resolved", "out-of-scope"]),
  /** The hub's state word as /api/tickets gives it, plus "done" and "out of scope". */
  state: z.union([TicketState, z.enum(["done", "out of scope"])]),
  why: z.string(),
  priority: z.string().nullable(),
  tier: z.string(),
  /** The minutes worked on it that are on its note (`sbmap spend`); null when the note has none. Absent from an
   * older sbmap. What is not on the note yet is added by the page (lib/work.ts). */
  run_minutes: z.number().nullable().optional(),
  /** The bundle (2 to 4 tickets one worker runs together) this ticket is in and its 1-based place; null when none. */
  bundle: z.string().nullable().optional(),
  position: z.number().int().nullable().optional(),
  /** 1-based place among the queued tickets, or null when it is not queued. */
  place: z.number().int().nullable(),
  /** The outcome of its last queue run, or null when it never ran. */
  last_run: z.strictObject({
    state: z.string(),
    note: z.string(),
    ended: Seconds.nullable(),
    /** When its work landed; a failed run with it landed and waits for the owner's look. Absent from an older hub. */
    landed_at: Seconds.nullable().optional(),
  }).nullable(),
  blocked_by: z.array(Blocker),
  file: z.string(),
  links: Links,
});
export type MapTicket = z.infer<typeof MapTicket>;

/** GET /api/map?map=: a map's bearings and every ticket of it, in map order. */
export const MapRoute = z.strictObject({
  map: z.string(),
  title: z.string(),
  status: z.string(),
  /** The first sentence of the map's plain words. */
  words: z.string(),
  /** The map's own checks. */
  checks: z.array(z.string()),
  /** The repo's .sb/checks: what a ticket runs when neither it nor its map has checks. Optional while an older sbmap runs. */
  repo_checks: z.array(z.string()).optional(),
  uri: z.string(),
  tickets: z.array(MapTicket),
});
export type MapRoute = z.infer<typeof MapRoute>;

/** One node of GET /api/route: an open ticket the goal needs (the goal too), or a reference that names nothing
 * (`num` null, `map` "", `key` "missing:<ref>"). */
export const RouteNode = z.strictObject({
  /** `<map>#<num>`: how `blocked_by` and `edges` name it. */
  key: z.string(),
  map: z.string(),
  num: z.number().int().nullable(),
  title: z.string(),
  /** sbmap's word: the ticket's claim or what it waits for; "missing" for a reference that names nothing. */
  status: z.enum(["open", "claimed", "waits for the owner", "missing"]),
  blocked_by: z.array(z.string()),
  /** The hub's state word, reason and `queued` as /api/tickets gives them; state and reason null for no open ticket. */
  state: TicketState.nullable(),
  reason: z.string().nullable(),
  queued: z.boolean(),
  /** The state of its queue item ("running", "landed", ...); null when the queue has none. */
  item: ItemState.nullable(),
});
export type RouteNode = z.infer<typeof RouteNode>;

/** GET /api/route?key=<map>#<num>: every open ticket a goal ticket still needs, across maps (`sbmap route --json`). */
export const GoalRoute = z.strictObject({
  goal: z.string(),
  /** Blockers first: a node waits only on nodes of earlier waves (a loop aside). */
  waves: z.array(z.array(RouteNode)),
  edges: z.array(z.strictObject({ from: z.string(), to: z.string() })),
  /** How many resolved or out-of-scope blockers are left out. */
  cleared: z.number().int(),
  /** How many tickets POST /api/queue/route would add now. */
  would_add: z.number().int(),
});
export type GoalRoute = z.infer<typeof GoalRoute>;

export const TrailFile = z.strictObject({
  name: z.string(),
  path: z.string(),
  at: Seconds,
  first: z.string(),
  uri: z.string(),
});

/** GET /api/ticket?key=: what the side panel shows beyond the row. */
export const TicketDetail = z.strictObject({
  key: z.string(),
  title: z.string(),
  file: z.string(),
  open: z.boolean(),
  comments: z.array(z.string()),
  /** A talk ticket's questions (its `## Question` list, each with a ➡️ default) and the owner's ruling on each, null while open. */
  asks: z.array(z.strictObject({ q: z.string(), default: z.string(), answer: z.string().nullable() })),
  map_checks: z.array(z.string()),
  trail: z.array(TrailFile),
  uri: z.string(),
  map_uri: z.string(),
});
export type TicketDetail = z.infer<typeof TicketDetail>;

/** A worker's report or log: plain text. */
export const ItemText = z.string();

/** One event of a worker's live feed, read from its log (sbruns.feed_events). */
export const FeedEvent = z.discriminatedUnion("k", [
  /** A sentence the worker wrote. */
  z.strictObject({ k: z.literal("say"), text: z.string() }),
  /** A tool call; its result follows with the same id. */
  z.strictObject({ k: z.literal("tool"), id: z.string(), name: z.string(), arg: z.string() }),
  z.strictObject({ k: z.literal("result"), id: z.string(), ok: z.boolean(), text: z.string() }),
  /** A message from the owner a hook handed it. */
  z.strictObject({ k: z.literal("owner"), text: z.string() }),
  z.strictObject({ k: z.literal("start"), model: z.string() }),
  z.strictObject({ k: z.literal("end"), ok: z.boolean(), text: z.string() }),
  /** A line that is not Claude's stream-json: Codex, agy or stderr. */
  z.strictObject({ k: z.literal("line"), text: z.string() }),
]);
export type FeedEvent = z.infer<typeof FeedEvent>;

/** What a queue item's log gained since `after`. Served by GET /api/item/feed?key=&after=&log=&try=. */
export const ItemFeed = z.strictObject({
  /** The log's file name; null while it has none. A new name (its integrate, a new try) starts the feed afresh. */
  log: z.string().nullable(),
  /** Pass it back as `after`, with `log`, to get only what comes next. */
  offset: z.number().int().nonnegative(),
  events: z.array(FeedEvent),
  /** A worker runs on it now. */
  live: z.boolean(),
  /** The read opened on the log's end: earlier lines were left out. */
  cut: z.boolean(),
  /** Plain-words note when a requested try has no recorded log start (e.g. "not recorded"). */
  note: z.string().optional(),
});
export type ItemFeed = z.infer<typeof ItemFeed>;

export const MEDIA_TYPES = ["image/png", "image/jpeg", "image/gif", "image/webp", "video/mp4", "video/webm"] as const;
export const MediaType = z.enum(MEDIA_TYPES);

// ---- POST bodies ----

export const ReportBody = z.strictObject({
  agent: z.string(),
  /** The reporting Claude session's id, sent by the hook for a hub worker. */
  session: z.string().optional(),
  alias: z.string().optional(),
  spawn: z.string().optional(),
  name: z.string().optional(),
  title: z.string().optional(),
  asked: z.string().optional(),
  project: z.string().optional(),
  role: z.string().optional(),
  parent: z.string().optional(),
  ticket: z.string().optional(),
  /** The map ("<project>/<map>") this session is in charge of. */
  map: z.string().optional(),
  /** "gone" removes the agent. */
  state: z.string().optional(),
  note: z.string().optional(),
  done: Count.optional(),
  total: Count.optional(),
  /** One hook event for the trail (GET /api/trail). */
  trail: z
    .strictObject({
      kind: z.enum(["pre", "post", "fail", "substart", "substop", "prompt", "stop", "refused"]),
      tool: z.string(),
      label: z.string(),
    })
    .optional(),
  /** Context used, in percent. */
  ctx: z.number().optional(),
});
export const LockBody = z.strictObject({ key: z.string(), by: z.string() });
export const AskBody = z.strictObject({
  agent: z.string(),
  q: z.string().min(1),
  options: z.array(z.string().min(1)).min(2).max(4),
  default: z.string(),
  /** Seconds before the default applies. */
  wait: z.number().nonnegative(),
});
/** `typed`: the answer is the owner's own words, not one of the options. */
export const AnswerBody = z.strictObject({ qid: z.string(), answer: z.string(), by: z.string().optional(), typed: z.boolean().optional() });
/** Take all the defaults on the question cards still open. */
export const AnswerDefaultsBody = z.strictObject({ by: z.string().optional() });
/** POST /api/quick: the words typed in the page's box (sent with the page's own Origin), and what is on screen. */
export const QuickBody = z.strictObject({ words: z.string().trim().min(1).max(2000), on: QuickOn.optional() });
export const SendBody = z.strictObject({ to: z.string().min(1), text: z.string().min(1).max(4000) });
export const UnsendBody = z.strictObject({ id: z.string() });
export const TakeBody = z.strictObject({ agent: z.string(), how: z.string().nullable().optional() });
/** `agent`: the session adding the tickets; it is put in charge of their maps unless another live session is. */
export const QueueSetBody = z.strictObject({ keys: z.array(z.string()), version: z.number().int().nullable(),
  agent: z.string().optional(),
  /** Pins the tickets this adds to this installed account (over their front matter's agent); `agent` is the session. */
  account: z.string().optional(),
});
export const QueueMoveBody = z.strictObject({ key: z.string(), to: z.number().int(), version: z.number().int().nullable() });
/** Queue every open ticket of a map that can run, in order, at the map's place (last when it is new). */
export const QueueMapBody = z.strictObject({ map: z.string().min(1), version: z.number().int().nullable(), agent: z.string().optional() });
/** Move a queued map to place `to` among the queued maps. */
export const QueueMoveMapBody = z.strictObject({ map: z.string().min(1), to: z.number().int(), version: z.number().int().nullable() });
export const QueuePauseBody = z.strictObject({ paused: z.boolean() });
export const QueueParallelBody = z.strictObject({
  repo: z.string(),
  n: z.union([z.number().int().min(1).max(8), z.literal("auto")]),
  version: z.number().int().nullable(),
});
/** The most workers at once on one account; null goes back to the hub's own limit. */
/** POST /api/queue/shares: the whole set, 100 at most in all; {} goes back to the defaults. */
export const QueueSharesBody = z.strictObject({ shares: z.record(z.string(), z.number().int().min(0).max(100)), version: z.number().int().nullable() });
export const QueueAgentMaxBody = z.strictObject({ name: z.string(), n: z.number().int().min(1).max(8).nullable(), version: z.number().int().nullable() });
export const QueueAgentHideBody = z.strictObject({ name: z.string(), hidden: z.boolean(), version: z.number().int().nullable() });
export const QueueAgentBody = z.strictObject({ name: z.string() });
export const QueueAgentsBody = z.strictObject({ names: z.array(z.string()).min(1), version: z.number().int().nullable() });
export const QueueOptionsBody = z.strictObject({
  stop_at: Seconds.nullable().optional(),
  final_review: z.boolean().optional(),
  version: z.number().int().nullable(),
});
export const QueueJobBody = z.strictObject({
  /** A wayfinder project folder, or an absolute path to a git checkout. */
  project: z.string(),
  prompt: z.string().min(1),
  agent: z.string().nullable().optional(),
  model: z.string().nullable().optional(),
  name: z.string().nullable().optional(),
  /** "HH:MM", local: held until the clock next shows it. */
  at: z.string().nullable().optional(),
});
export const QueueRemoveJobBody = z.strictObject({ key: z.string(), version: z.number().int().nullable() });
/** The owner's Stop on a running item: its worker's whole process group is killed within seconds and the item ends
 * skipped, "stopped by you" with the reason; its work stays where it is. */
export const QueueStopBody = z.strictObject({ key: z.string(), reason: z.string().trim().min(1), version: z.number().int().nullable() });
/** `name`: the account (null: the pool); `model`: haiku, sonnet or opus (null: the ticket's own tier). Left out stays as it is. */
export const QueueItemAgentBody = z.strictObject({ key: z.string(), name: z.string().nullable().optional(), model: z.enum(["haiku", "sonnet", "opus"]).nullable().optional() });
/** `<run key>@<ended>`: one ended run, once. */
export const RunSeenBody = z.strictObject({ key: z.string().min(1) });
export const AgentsDismissBody = z.strictObject({ agent: z.string() });
/** One agent's model for one tier; null follows the newest again. */
export const AgentsModelBody = z.strictObject({ name: z.string(), tier: z.enum(["haiku", "sonnet", "opus"]), model: z.string().min(1).nullable() });
export const EmptyBody = z.strictObject({});
export const RestartBody = z.strictObject({ force: z.boolean().optional() });
/** done_when_accept and done_when_restore: the owner's ruling on a ticket whose Done when changed during its run (ticket
 * 268): keep the changed list, or put back the one its run was handed; either way its checks run again and it lands. */
export const TICKET_ACTIONS = ["done", "drop", "release", "comment", "rule", "answer", "defaults", "tier", "checks", "recheck", "done_when", "paths", "after", "done_when_accept", "done_when_restore"] as const;
export const TicketAction = z.enum(TICKET_ACTIONS);
export type TicketAction = z.infer<typeof TicketAction>;
export const TicketActionBody = z.strictObject({
  key: z.string(),
  /** The typed line: needed by every action but release, recheck, done_when_accept and done_when_restore; for rule the owner's answer (an option's text, their words, or both). For done_when the new Done when text; for paths one file per
   * line (empty clears them); for after the ticket numbers of its map, separated by commas (empty clears them). */
  text: z.string().optional(),
  /** done only: the commit to stamp on the ticket. */
  commit: z.string().optional(),
  /** answer only: the talk-ticket question `text` answers, as the ticket's `asks` list it. */
  question: z.string().optional(),
});

// ---- POST answers ----

export const Ok = z.strictObject({ ok: z.literal(true) });
/** POST /api/ticket/:action: ok; `told` only for Comment, Done when or Files on a ticket whose worker runs: the id of
 * the message that tells the worker, or null when the worker had not joined the hub yet (the edit is saved anyway). */
export const TicketActionOut = z.strictObject({ ok: z.literal(true), told: z.string().nullable().optional(), answered: z.array(z.strictObject({ q: z.string(), answer: z.string() })).optional() });
/** POST /api/answer/defaults: the cards it answered with their default. */
export const AnswerDefaultsOut = z.strictObject({ ok: z.literal(true), answered: z.array(z.strictObject({ id: z.string(), q: z.string(), answer: z.string() })) });
/** Every 400, 403, 404 and 500 with a body. */
export const ApiError = z.strictObject({ ok: z.literal(false), error: z.string() });
export type ApiError = z.infer<typeof ApiError>;

/** `ref`: sent when the report named a ticket and the hub had read the tickets; null when it matched none. */
export const ReportAnswer = z.strictObject({ ok: z.literal(true), needs_you: z.boolean(), agent: z.string(), ref: z.string().nullable().optional() });
export const LockHeld = z.strictObject({ ok: z.literal(false), held_by: z.string() });
export const IdAnswer = z.strictObject({ ok: z.literal(true), id: z.string() });
/** POST /api/quick: its id, working at once, or waiting behind the quick question that runs. */
export const QuickAsked = z.strictObject({ ok: z.literal(true), id: z.string(), state: z.enum(["waiting", "working"]) });
export const TakeAnswer = z.strictObject({ ok: z.literal(true), messages: z.array(z.string()) });
export const QueueAnswer = z.strictObject({ ok: z.literal(true), queue: Queue });
/** 409: the version sent is not the queue's; nothing changed, here is the queue as it is. */
export const QueueStale = z.strictObject({ ok: z.literal(false), stale: z.literal(true), queue: Queue });
export type QueueStale = z.infer<typeof QueueStale>;
export const QueueJobAnswer = QueueAnswer.extend({ key: z.string() });
/** A Unity pass for failed tickets whose work is in the checkout (sbhub queue integrate). */
export const QueueIntegrateBody = z.strictObject({ keys: z.array(z.string()).min(1) });
export const QueueIntegrateAnswer = z.strictObject({ ok: z.literal(true), queued: z.array(z.string()) });
/** `sbhub queue land` (ticket 345): land finished work still on its hub branch, no worker run again. `keys`: these
 * tickets; absent: every open ticket whose branch holds work that is not landed. */
export const QueueLandBody = z.strictObject({ keys: z.array(z.string()).min(1).optional() });
export const QueueLandAnswer = z.strictObject({
  ok: z.literal(true),
  /** In landing order: the branch that lands, and the ticket's older branches, which are kept as they are. */
  queued: z.array(z.strictObject({ key: z.string(), branch: z.string(), others: z.array(z.string()) })),
  /** `key`: the ticket, or the branch when no ticket is known for it. */
  left_out: z.array(z.strictObject({ key: z.string(), reason: z.string() })),
});
/** Finish it (ticket 352; `sbhub queue finish`): one failed ticket goes on from the work that is there, one try. */
export const QueueFinishBody = z.strictObject({ key: z.string() });
export const QueueFinishAnswer = z.strictObject({
  ok: z.literal(true),
  key: z.string(),
  /** What the worker is told: what its last review found missing, or the check that failed. */
  on: z.enum(["review", "work"]),
  /** Its tries' commits the worker builds on, oldest first. */
  commits: z.array(z.string()),
  /** No run is live: it starts with the next one. */
  waits: z.boolean(),
});
/** Each ticket of the map left out, with why: it needs the owner, has no done-when or checks, is claimed, or waits
 * on a map that is not queued. */
export const QueueMapAnswer = QueueAnswer.extend({
  left_out: z.array(z.strictObject({ key: z.string(), reason: z.string() })),
});
/** POST /api/queue/set: the queue, and each ticket new to it that was not queued because it is not ready (its
 * reasons as `<first reason>; N more`, ticket 246); absent when none was left out. */
export const QueueSetAnswer = QueueAnswer.extend({
  left_out: z.array(z.strictObject({ key: z.string(), reason: z.string() })).optional(),
});
/** `sbhub queue add`: tickets queued beside what is queued; no version, the inbox applies writes one at a time. */
export const QueueAddBody = z.strictObject({
  keys: z.array(z.string()).min(1),
  agent: z.string().nullable().optional(),
  account: z.string().nullable().optional(),
});
/** `added`: the keys this queued that were not queued before; `left_out` as for queue/set. */
export const QueueAddAnswer = QueueSetAnswer.extend({ added: z.array(z.string()) });
/** `sbhub queue add <map> +<NNN>`: a goal ticket queued with every open ticket it still needs; no version. */
export const QueueRouteBody = z.strictObject({
  key: z.string().min(1),
  agent: z.string().nullable().optional(),
  account: z.string().nullable().optional(),
});
/** `waves`: the route's open tickets, blockers first; `queued`: those the queue holds; `added`: those this queued. */
export const QueueRouteAnswer = QueueMapAnswer.extend({
  goal: z.string(),
  waves: z.array(z.array(z.string())),
  queued: z.array(z.string()),
  added: z.array(z.string()),
});
/** `sbhub queue rm` (ticket 136): take out items in any state but running, checking or landing (queued, asks,
 * recheck, failed, landed, review, unclean, handed, skipped); a busy one refuses the whole ask with a 400. A key in a
 * bundle takes the whole bundle out. A done item is kept, a key not queued is absent. */
export const QueueRemoveBody = z.strictObject({ keys: z.array(z.string()).min(1) });
export const QueueRemoveAnswer = QueueAnswer.extend({
  removed: z.array(z.string()),
  /** Each removed key and the state its item was in. */
  was: z.record(z.string(), ItemState),
  kept: z.array(z.strictObject({ key: z.string(), reason: z.string() })),
  absent: z.array(z.string()),
  /** Tickets whose claim the hub held, open again. */
  reopened: z.array(z.string()),
});

/** One row of the hub's event inbox (ticket 136): a write the page, the CLI or a chat asked for, applied one at a
 * time by one loop. `code` and `answer` are the status and body the write's own route answers with, once it ended. */
export const EventStatus = z.enum(["pending", "running", "done", "failed"]);
export const EventRow = z.strictObject({
  id: z.number().int(),
  source: z.string(),
  source_id: z.string().nullable(),
  /** The route after /api/ the write stands for: "queue/remove", "ticket/recheck", ... */
  kind: z.string(),
  payload: z.record(z.string(), z.unknown()),
  status: EventStatus,
  code: z.number().int().nullable(),
  answer: z.record(z.string(), z.unknown()).nullable(),
  tries: z.number().int(),
  created: z.number(),
  started: z.number().nullable(),
  ended: z.number().nullable(),
});
export type EventRow = z.infer<typeof EventRow>;
const EVENT_KINDS: readonly string[] = [
  "timer/fire", "queue/set", "queue/add", "queue/route", "queue/remove", "queue/move", "queue/map", "queue/move_map", "queue/pause", "queue/parallel", "queue/shares",
  "queue/agent", "queue/agents", "queue/agent_max", "queue/agent_hide", "queue/options", "queue/job", "queue/integrate", "queue/land", "queue/finish", "queue/remove_job", "queue/stop",
  "queue/item_agent", "night/start", "night/stop", "night/rename", "night/fresh", "run/integrate", "run/take", "run/done",
  ...TicketAction.options.map((a) => `ticket/${a}`),
];
/** The writes that go through the inbox: hub_state.py's EVENT_KINDS. */
export const EventKind = z.string().refine((k) => EVENT_KINDS.includes(k), { message: "unknown event kind" });
/** POST /api/events: add a row; `source_id` makes a retry find the row it added; `wait` (at most 10 s) answers once
 * the row ended or the time is up, with the row as it is. */
export const EventBody = z.strictObject({
  kind: EventKind,
  payload: z.record(z.string(), z.unknown()).optional(),
  source: z.string().optional(),
  source_id: z.string().nullable().optional(),
  wait: z.number().min(0).optional(),
});
export const EventAnswer = z.strictObject({ ok: z.literal(true), event: EventRow });
export const ClearQuietAnswer = z.strictObject({ ok: z.literal(true), cleared: z.number().int() });
/** POST /api/review/now: `map` starts that map's review alone; none starts every map's. */
export const ReviewNowBody = z.strictObject({ map: z.string().min(1).optional() });
/** POST /api/review/now: the maps whose review it started (none while each already runs one). */
export const ReviewNowAnswer = z.strictObject({ ok: z.literal(true), started: z.array(z.string()) });
const SizeModel = z.strictObject({ model: z.string(), picked: z.boolean() });
/** GET /api/agents/models: per account, the model it runs for each size (`picked`: the owner's saved pick; else the
 * newest) and the names it may be set to, best first. `offered` is empty when the list could not be read; `why` says so. */
export const AgentsModelsAnswer = z.strictObject({
  ok: z.literal(true),
  accounts: z.record(
    z.string(),
    z.strictObject({
      kind: z.enum(["claude", "agy", "codex"]),
      offered: z.array(z.string()),
      why: z.string().nullable(),
      sizes: z.strictObject({ haiku: SizeModel, sonnet: SizeModel, opus: SizeModel }),
    }),
  ),
});
export type AgentsModelsAnswer = z.infer<typeof AgentsModelsAnswer>;
export const ScanAnswer = z.strictObject({ ok: z.literal(true), installed: z.record(z.string(), Installed) });
/** `waits` is there when the restart went to the hub's own safe restart (a queue runs, no force): what it waits for
 * now, or null when it builds the page and restarts now. Without it the hub ends at once. */
export const RestartAnswer = z.strictObject({
  ok: z.literal(true),
  items: z.number().int(),
  running: z.number().int(),
  waits: z.string().nullable().optional(),
});
export const RestartLanding = z.strictObject({ ok: z.literal(false), error: z.string(), landings: z.array(z.string()) });

/** GET /api/phone: the phone link (`sbhub_lan.py url`) and whether the phone server answers. */
export const PhoneAnswer = z.strictObject({
  url: z.string().min(1),
  up: z.boolean(),
});
export type PhoneAnswer = z.infer<typeof PhoneAnswer>;

/**
 * One other computer the hub can run tickets on. state: ready; setup (it needs `fix`); off (it does not answer);
 * resting (its last run failed there); new (not looked at yet). where: the device `fix` is run on (there, here), or
 * `key` when it needs this computer's SSH key.
 */
export const Device = z.strictObject({
  name: z.string(),
  host: z.string(),
  /** The owner's switch. Off: nothing new starts there, and its projects run here meanwhile. */
  on: z.boolean(),
  accounts: z.array(z.string()),
  /** What the last look found; `off`: it did not answer. */
  state: z.enum(["ready", "setup", "off", "resting", "new"]),
  words: z.string(),
  fix: z.string().nullable(),
  where: z.enum(["there", "here", "key"]).nullable(),
  /** A look at it is under way: the answer after it says more. */
  looking: z.boolean(),
  at: Seconds.nullable(),
  running: z.number().int(),
  claude: z.string().nullable(),
});
export type Device = z.infer<typeof Device>;
/** A project, the device its tickets run on (null: this computer), and why it cannot leave this one. */
export const DeviceProject = z.strictObject({ path: z.string(), name: z.string(), device: z.string().nullable(), why_not: z.string().nullable() });
export type DeviceProject = z.infer<typeof DeviceProject>;
/** GET /api/devices, and every POST under it. here: this computer's name; key: its public SSH key. */
export const DevicesAnswer = z.strictObject({
  devices: z.array(Device),
  projects: z.array(DeviceProject),
  here: z.string(),
  key: z.string().nullable(),
});
export type DevicesAnswer = z.infer<typeof DevicesAnswer>;
export const DeviceAddBody = z.strictObject({ host: z.string() });
export const DeviceNameBody = z.strictObject({ name: z.string() });
export const DeviceSwitchBody = z.strictObject({ name: z.string(), on: z.boolean() });
export const DeviceHomeBody = z.strictObject({ repo: z.string(), name: z.string().nullable() });
