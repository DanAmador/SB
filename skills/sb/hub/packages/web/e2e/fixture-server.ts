/**
 * A small hub for the Playwright test: the routes the board reads, a queue it can write, every answer checked
 * against the contract before it leaves. Run with `node e2e/fixture-server.ts` (Node strips the types).
 */
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import { AnswerBody, DeviceAddBody, DeviceHomeBody, DeviceNameBody, DevicesAnswer, DeviceSwitchBody, PhoneAnswer, QueueAgentHideBody, QueueAgentMaxBody, QueueAgentsBody, QueueItemAgentBody, QueueOptionsBody, Quick, QuickAsked, QuickBody, QueueParallelBody, QueueMapBody, QueueFinishBody, QueueMoveBody, QueueMoveMapBody, QueueSetBody, QueueStopBody, NightFreshBody, NightRenameBody, NightStopBody, NightStartBody, NightsAnswer, NightDetail, HistoryPage, TicketActionBody, RunDetail, RunSeenBody, MapRoute, RunsPage, SendBody, State, Tickets, Trail, ItemFeed, ReviewNowBody, ReviewNowAnswer, addLinks, type FeedEvent, type LinkContext, type Message, type QueueItem, type TicketItem, type TicketRow } from "@sb-hub/contract";

/** Every file the fixtures name exists; the server's own vault lookup is covered by the server's tests. */
const ctx: LinkContext = { exists: () => true, real: (p) => p, findTicket: (map, num) => `/vault/${map}/issues/${String(num)}.md`, runs: {} };

// ---- the real half: one map on a throwaway vault, steered by the real Hub through sbmap ----
const STEER_HUB = new URL("./steer_hub.py", import.meta.url).pathname;
const vault = mkdtempSync(join(tmpdir(), "sb-steer-"));
const steerEnv = { ...process.env, SB_VAULT: vault, SB_HUB_HOME: join(vault, ".hub"), PATH: "/opt/homebrew/bin:/usr/bin:/bin" } // a Python new enough for the typed hub (3.11+) before macOS's 3.9;
const py = (...a: string[]): string => execFileSync("python3", [STEER_HUB, ...a], { env: steerEnv, encoding: "utf8" });
py("setup", vault);
const steerRows = (): unknown[] => (JSON.parse(py("rows")) as Record<string, unknown>[]).map((r) => ({ state: "ready", reason: "ready", queued: false, ...r }));

const PORT = Number(process.env.FIXTURE_PORT ?? "8799");
const now = (): number => Date.now() / 1000;
const localDay = (): string => {
  const d = new Date();
  return `${String(d.getFullYear())}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
};

type Raw<T> = Omit<T, "links">;
const ticket = (num: number, title: string, more: Partial<Raw<TicketRow>> = {}): Raw<TicketRow> => ({
  map: "demo/board", num, title, why: "So the board can be tested.", type: "task", status: "open", priority: null,
  blocked_by: [], blocked_by_open: [], paths: ["src/"], tier: "sonnet", check: "tests", has_done_when: true, done_when: "It shows.",
  question: "", out: "", checks: ["pnpm test"], repo: "/demo", file: `/vault/demo/board/issues/${String(num)}.md`,
  map_title: "The demo board", map_order: 1, claimed_by: null, queued: false, state: "ready", reason: "ready", ...more,
});
const tickets = (): TicketRow[] => Tickets.parse(addLinks("GET /api/tickets", [
  ticket(1, "Draw the header"),
  ticket(2, "Drag a ticket into the queue"),
  ticket(3, "Show the queue in order"),
  ticket(4, "Decide the colour scheme", { state: "waits for you", type: "grilling", question: "Which colours does the board open in?", options: [{ text: "Follow the system", recommended: true }, { text: "Always dark", recommended: false }] }),
  ticket(5, "Run the board against the real hub", { status: "claimed", state: "claimed", reason: "claimed by hub main" }),
  ticket(6, "Fix the sheet's focus", { status: "claimed", state: "claimed", reason: "claimed by hub main" }),
  ticket(8, "Read the accounts' usage", { status: "claimed", state: "claimed", reason: "claimed by hub main" }),
  ticket(1, "Draw the shop window", { map: "other/site", map_title: "The shop site", file: "/vault/other/site/issues/1.md" }),
  ticket(2, "Pick the shop's fonts", { map: "other/site", map_title: "The shop site", state: "waits for you", type: "grilling", file: "/vault/other/site/issues/2.md" }),
  ticket(3, "Write the shop's copy", { map: "other/site", map_title: "The shop site", status: "claimed", state: "claimed", reason: "claimed by hub main", file: "/vault/other/site/issues/3.md" }),
  // a map of five tickets that can run, for the table's batch actions
  ...["A", "B", "C", "D", "E"].map((l, n) => ticket(n + 1, `Batch ${l}`, { map: "demo/batch", map_title: "The batch map", priority: n < 2 ? "A" : null, file: `/vault/demo/batch/issues/${String(n + 1)}.md` })),
  ticket(1, "Sweep the old attic", { map: "other/old", map_title: "The old attic", status: "claimed", state: "claimed", reason: "claimed by hub main", file: "/vault/other/old/issues/1.md" }),
], ctx));

// ---- a map with every shape the Map view draws: a diamond, a chain, a lone ticket, a blocker in another map ----
const mt = (num: number, title: string, after: number[], more: Record<string, unknown> = {}, map = "demo/board"): Record<string, unknown> => ({
  num, title, type: "task", status: "open", state: "ready", why: "So the map can be drawn.", priority: null, tier: "sonnet", place: null, last_run: null,
  blocked_by: after.map((n) => ({ map, num: n, title: `Ticket ${String(n)}`, status: "open" })),
  file: `/vault/${map}/issues/${String(num)}.md`, ...more,
});
// the batch map as a graph: A, B and C in the first row, D after A, E after D
const batchRoute = (): unknown => MapRoute.parse(addLinks("GET /api/map", {
  map: "demo/batch", title: "The batch map", status: "open", words: "Five tickets that can run.", checks: ["pnpm test"], uri: "obsidian://open?path=%2Fvault%2Fdemo%2Fbatch%2Fmap.md",
  tickets: [mt(1, "Batch A", [], {}, "demo/batch"), mt(2, "Batch B", [], {}, "demo/batch"), mt(3, "Batch C", [], {}, "demo/batch"), mt(4, "Batch D", [1], {}, "demo/batch"), mt(5, "Batch E", [4], {}, "demo/batch")],
}, ctx));
const siteRoute = (): unknown => MapRoute.parse(addLinks("GET /api/map", {
  map: "other/site", title: "The shop site", status: "open", words: "A shop.", checks: ["pnpm test"], uri: "obsidian://open?path=%2Fvault%2Fother%2Fsite%2Fmap.md",
  tickets: [
    { ...mt(3, "Write the shop's copy", [], { status: "claimed", state: "claimed", file: "/vault/other/site/issues/3.md" }), blocked_by: [{ map: "demo/board", num: 7, title: "Show who runs what", status: "resolved" }] },
    mt(1, "Draw the shop window", [], { file: "/vault/other/site/issues/1.md" }),
    mt(2, "Pick the shop's fonts", [], { state: "waits for you", type: "grilling", file: "/vault/other/site/issues/2.md" }),
  ],
}, ctx));
const mapRoute = (): unknown => MapRoute.parse(addLinks("GET /api/map", {
  map: "demo/board", title: "The demo board", status: "open", words: "A board for the test.", checks: ["pnpm test"], uri: "obsidian://open?path=%2Fvault%2Fdemo%2Fboard%2Fmap.md",
  tickets: [
    mt(1, "Draw the header", [], { status: "resolved", state: "done" }),
    mt(2, "Drag a ticket into the queue", [1], { status: "claimed", state: "claimed" }),
    mt(3, "Show the queue in order", [1], { place: 1 }),
    mt(4, "Decide the colour scheme", [2, 3], { state: "waits for you", type: "grilling" }),
    mt(5, "Run the board against the real hub", [4], { state: "blocked" }),
    mt(6, "Fix the sheet's focus", []),
    { ...mt(7, "Wait on the shop's fonts", [], { state: "blocked" }), blocked_by: [{ map: "other/site", num: 2, title: "Pick the shop's fonts", status: "open" }] },
    mt(9, "Left out of the first cut", [], { status: "out-of-scope", state: "out of scope" }),
  ],
}, ctx));

// a map with no checks, served by /api/map only: four tickets, the third after the first, the fourth waits for the owner
let bareChecks: string[] = [];
// POST /api/__bare: the bare map's tickets in /api/tickets too, as the hub lists every open ticket; __restore ends it
let bareListed = false;
const bareRows = (): unknown[] => {
  const more = (num: number, title: string, extra: Partial<Raw<TicketRow>> = {}): Raw<TicketRow> =>
    ticket(num, title, { map: "demo/bare", map_title: "The bare map", checks: bareChecks, file: `/vault/demo/bare/issues/${String(num)}.md`, ...extra });
  return bareListed ? [more(1, "Bare one"), more(2, "Bare two"), more(3, "Bare three", { state: "blocked", reason: "after Bare one", blocked_by: [1], blocked_by_open: [1] }), more(4, "Bare four", { state: "waits for you", type: "grilling" })] : [];
};
const bareRoute = (): unknown => {
  const placeOf = (n: number): number | null => {
    const at = queue.items.filter((i) => i.state === "queued").findIndex((i) => i.key === `demo/bare#${String(n)}`);
    return at < 0 ? null : at + 1;
  };
  return MapRoute.parse(addLinks("GET /api/map", {
    map: "demo/bare", title: "The bare map", status: "open", words: "Four tickets and no checks yet.", checks: bareChecks, uri: "obsidian://open?path=%2Fvault%2Fdemo%2Fbare%2Fmap.md",
    tickets: [
      mt(1, "Bare one", [], { place: placeOf(1) }, "demo/bare"), mt(2, "Bare two", [], { place: placeOf(2) }, "demo/bare"),
      mt(3, "Bare three", [1], { state: "blocked", place: placeOf(3) }, "demo/bare"), mt(4, "Bare four", [], { state: "waits for you", type: "grilling" }, "demo/bare"),
    ],
  }, ctx));
};

/** A run of twelve maps in two projects, as a busy day leaves it (flow.spec's map cards): a chain, a fork, two maps that
 * wait for each other, and four no other map holds. Each ticket: its state and what it waits for (a number in its own
 * map, or a whole key). POST /api/__many swaps the run for it; __restore ends it. */
type Many = readonly [QueueItem["state"], readonly (number | string)[]];
const MANY: readonly (readonly [map: string, title: string, tickets: readonly Many[]])[] = [
  ["shop/catalogue", "The catalogue every shop page reads", [["done", []], ["done", [1]], ["done", [1]], ["done", [2, 3]], ["done", [4]]]],
  ["shop/basket", "The basket keeps what you put in it", [["done", ["shop/catalogue#5"]], ["running", [1]], ["queued", [2]], ["queued", [2]], ["queued", [3, 4]]]],
  ["shop/search-page", "Search finds a product by what people call it", [["done", ["shop/catalogue#4"]], ["review", [1]], ["running", [1]], ["queued", [2, 3]]]],
  ["shop/payments", "Pay by card, by bank and on delivery, and say plainly what went wrong when a payment does not go through", [["queued", ["shop/basket#5"]], ["queued", [1]], ["queued", [2, "shop/orders#1"]], ["queued", [3]]]],
  ["shop/orders", "Orders tell where they are", [["queued", ["shop/basket#3"]], ["queued", [1, "shop/payments#2"]], ["queued", [2]]]],
  ["shop/delivery", "Delivery picks a day and keeps it", [["queued", ["shop/orders#3"]], ["queued", [1]], ["queued", [1]]]],
  ["shop/help-desk", "The help desk answers from the order", [["queued", ["shop/orders#3", "shop/search-page#4"]], ["queued", [1]]]],
  ["shop/colour-names", "Colours have one name everywhere", [["done", []], ["failed", [1]]]],
  ["shop/print-labels", "Labels print at the right size", [["done", []], ["done", []], ["done", [1, 2]]]],
  ["stock/counting", "Count the shelves once a week", [["done", []], ["running", [1]], ["queued", [2]], ["queued", [3]]]],
  ["stock/reorder", "Reorder before a shelf is empty", [["queued", ["stock/counting#4", "shop/orders#2"]], ["queued", [1]]]],
  ["stock/old-barcodes", "Read the old barcodes too", [["queued", []], ["queued", []]]],
];
const partOf = (map: string, num: number): string => `${map.slice(map.indexOf("/") + 1).replace(/-/g, " ")}, part ${String(num)}`;
const manyItems = (): Raw<QueueItem>[] => MANY.flatMap(([map, , tickets]) => tickets.map(([state], n) => ({
  ...item(`${map}#${String(n + 1)}`, state), title: partOf(map, n + 1),
  ...(state === "queued" ? {} : { started: start - 3000 + n * 400, run: RUN, log: `${RUN}/m.log` }), ...(state === "done" || state === "failed" ? { ended: start - 2700 + n * 400 } : {}),
})));
const manyRoute = (which: string): unknown => {
  const at = MANY.find(([map]) => map === which);
  if (at === undefined) return null;
  const [map, title, tickets] = at;
  const stateOf = (key: string): string => (queue.items.find((i) => i.key === key)?.state === "done" ? "resolved" : "open");
  return MapRoute.parse(addLinks("GET /api/map", {
    map, title: `Map: ${title}`, status: "open", words: title, checks: ["pnpm test"], uri: "obsidian://open?path=%2Fvault%2Fmap.md",
    tickets: tickets.map(([, after], n) => ({
      ...mt(n + 1, partOf(map, n + 1), [], { status: stateOf(`${map}#${String(n + 1)}`) }, map),
      blocked_by: after.map((a) => (typeof a === "number" ? `${map}#${String(a)}` : a)).map((k) => ({ map: k.slice(0, k.indexOf("#")), num: Number(k.slice(k.indexOf("#") + 1)), title: k, status: stateOf(k) })),
    })),
  }, ctx));
};

/** The id of the live run: every item queued while it is live belongs to it, as the hub's own do; with none live
 * an item belongs to no run and waits for Start. */
let liveId: string | null = "n-live";
/** POST /api/__idle (home.spec): no run live, nothing queued, nothing asks; POST /api/__restore ends it. */
let idle = false;
/** What the owner answered: q1's answer, and the decision tickets ruled on (each then off the open list). */
let answered: { answer: string; at: number } | null = null;
const ruled = new Set<string>();
const item = (key: string, state: QueueItem["state"]): Raw<QueueItem> => ({
  key, kind: "ticket", agent: null, state, note: "", commit: null, tries: 0, started: state === "running" ? now() - 300 : null, ended: null, ...(liveId === null ? {} : { night: liveId }),
});
const RUN = "/vault/runs/2026-11-13-board";
const start = now();
/** Every ticket action the page posted, for the test to read. */
const actions: { action: string; key: string; text: string }[] = [];
const queue = {
  version: 1, seeded: true, paused: false, agent: "main", agents: ["main"], night: "n-live" as string | null,
  runs: { "demo/board": `${RUN}/2026-11-13-board.md` },
  maps: ["demo/board", "other/site"],
  items: [
    {
      ...item("demo/board#5", "running"), runner: "main", model: "opus", started: start - 720, run: RUN, log: `${RUN}/5.log`, tries: 2,
      fails: [{ model: "sonnet", why: "check failed: pnpm test", commit: "0123456789abcdef" }, { model: "sonnet", why: "check failed: pnpm test", commit: "123456789abcdef0" }],
    },
    { ...item("demo/board#8", "running"), runner: "main", started: start - 1500, run: RUN, log: `${RUN}/8.log` },
    { ...item("demo/board#6", "failed"), ended: start - 900, note: "no commit after 85bfcc87b", run: RUN, log: `${RUN}/6.log` },
    {
      ...item("demo/board#7", "done"), title: "Show who runs what", ended: start - 1200, commit: "0123456789abcdef", run: RUN, log: `${RUN}/7.log`,
      checks: [{ cmd: "pnpm test", code: 0, secs: 12, tail: "" }], media: ["board-before.png", "board-after.png"],
    },
    { ...item("other/site#3", "running"), runner: "main", started: start - 240, run: RUN, log: `${RUN}/s3.log` },
    { ...item("other/site#4", "failed"), title: "Check the shop's checkout", ended: start - 800, note: "check failed: pnpm test", run: RUN, log: `${RUN}/s4.log` },
    { ...item("demo/board#3", "queued"), tries: 1, waits: { kind: "files", with: "demo/board#5", text: "shares src/ with demo/board#5, which is running" } },
  ] as Raw<QueueItem>[],
  repos: { "/demo": { at_once: 2, running: 2, side_by_side: 1 } } as Record<string, { at_once: number; running: number; side_by_side: number; auto?: boolean }>,
  // the hub's own code waiting to switch on, or a switch that went back (ticket 135): POST /api/__hub sets them
  hub_update: undefined as { changes: number; waits: string | null; since: number } | undefined,
  hub_pinned: undefined as { sha: string; to: string | null; why: string; at: number } | undefined,
  // a step of the queue loop that keeps failing (ticket 239): POST /api/__hub sets it too
  failing_steps: undefined as Record<string, { error: string; since: number; asked: string | null }> | undefined,
  tick_error: undefined as { error: string; passes: number; since: number } | undefined,
};
let hubTimers: { kind: string; target: string; in: number }[] = [];
const first = JSON.stringify(queue.items);
/**
 * For the bundle test (ticket 118), as the hub writes bundles (ticket 117): batch A, B and C in one worker while the
 * hub judges them (A landed, B back in the queue, C not judged yet), and batch D and E queued as one bundle.
 */
const bundles: Raw<TicketItem>[] = [
  {
    ...item("demo/batch#1", "running"), kind: "ticket", runner: "main", started: start - 1800, run: RUN, log: `${RUN}/b1.log`,
    bundle: {
      name: "batch trio", keys: ["demo/batch#1", "demo/batch#2", "demo/batch#3"], cut: null, total: { run_minutes: 28, tries: 1 },
      done: [
        { key: "demo/batch#1", res: { state: "landed", commit: "0123456789abcdef" } },
        { key: "demo/batch#2", note: "back in the queue as a single run: check failed: pnpm test" },
      ],
    },
  },
  { ...item("demo/batch#4", "queued"), kind: "ticket", bundle: { name: "batch pair", keys: ["demo/batch#4", "demo/batch#5"] } },
];

/**
 * What Home sorts apart (ticket 347): a run whose commit is kept in its worktree and not on main, and a failed one with
 * two tickets stopped behind it, the second through the first. The notes are the hub's own words (hub_supervisor's
 * STUCK_BEHIND; tests/test_hub_queue.py, WholeMapsTest). POST /api/__behind adds them.
 */
const STUCK = "blocked: after Batch A (demo/batch#1, failed): the map is stuck on it";
const behind: Raw<TicketItem>[] = [
  { ...item("demo/board#1", "failed"), kind: "ticket", started: start - 2400, ended: start - 700, note: "check failed: pnpm lint", commit: "89abcdef01234567", tree: "/vault/trees/board-1", run: RUN, log: `${RUN}/1.log` },
  { ...item("demo/batch#1", "failed"), kind: "ticket", started: start - 2000, ended: start - 600, note: "check failed: pnpm test", run: RUN, log: `${RUN}/b1.log` },
  { ...item("demo/batch#2", "skipped"), kind: "ticket", ended: start - 590, note: STUCK },
  { ...item("demo/batch#3", "skipped"), kind: "ticket", ended: start - 590, note: STUCK },
];

/** A ticket whose work landed and whose review found it short, its tries spent (ticket 352): POST /api/__short adds it. */
const shortOne: Raw<TicketItem> = {
  ...item("other/site#1", "failed"), kind: "ticket", started: start - 2400, ended: start - 300, landed_at: start - 900, verdict: "partly", tries: 2, commit: "89abcdef01234567", run: RUN, log: `${RUN}/s1.log`,
  note: "judged partly by the Opus review after its third try: The empty list says so: not met: nothing is drawn when the list is empty",
};

/** One finished run per outcome, as hub_outcomes.stamp names them (ticket 056; tests/test_hub_outcomes.py, ENDS). POST
 * /api/__outcomes puts them in the queue instead of its items. */
const ENDS: readonly [string, string, QueueItem["state"], Partial<Raw<TicketItem>>][] = [
  ["demo/board#1", "Draw the header", "failed", { outcome: "needs_you", note: "needs you: plug in the headset and play level 2" }],
  ["demo/board#2", "Drag a ticket into the queue", "failed", { outcome: "broken_checkout", note: "could not land: the folder has unsaved changes", commit: "89abcdef01234567", tree: "/vault/trees/board-2" }],
  ["demo/board#3", "Sort the list", "failed", { outcome: "partly", note: "judged partly: the empty list draws nothing", commit: "abcdef0123456789", landed_at: start - 900, verdict: "partly" }],
  ["demo/board#5", "Name the worker", "failed", { outcome: "not_met", note: "judged not met: no name is shown", commit: "bcdef01234567890", landed_at: start - 800, verdict: "not met" }],
  ["demo/batch#5", "Batch E", "failed", { outcome: "failed", note: "check failed: pnpm test" }],
  ["demo/board#8", "Keep the scroll position", "failed", { outcome: "no_commit", note: "no commit after 85bfcc87b" }],
  ["demo/batch#1", "Batch A", "failed", { outcome: "timeout", note: "ran past 90 minutes" }],
  ["demo/batch#2", "Batch B", "failed", { outcome: "no_check", note: "the hub could not check it: the editor is closed", commit: "cdef012345678901" }],
  ["demo/batch#3", "Batch C", "failed", { outcome: "interrupted", note: "the hub restarted" }],
  ["demo/batch#4", "Batch D", "skipped", { outcome: "not_run", note: "blocked: after Batch A" }],
  ["demo/board#7", "Show who runs what", "done", { outcome: "done", commit: "0123456789abcdef" }],
  ["other/site#3", "Play the cart sound", "done", { outcome: "unproven", commit: "123456789abcdef0", look: { lines: ["the sound was not played"], note: null } }],
  ["other/site#4", "Check the shop's checkout", "done", { outcome: "already_done", commit: "23456789abcdef01", already: true }],
];
const outcomeItems = (): Raw<TicketItem>[] => ENDS.map(([key, title, state, more], n) => ({ ...item(key, state), kind: "ticket", title, started: start - 2400, ended: start - 100 * (n + 1), run: RUN, log: `${RUN}/o.log`, ...more }));

// ---- runs: a live one (the queue above) and an ended one the owner stopped, with two tickets it never reached ----
interface NightRec { id: string; name: string; started: number; by: string | null; state: "live" | "stopping" | "ended"; ended: number | null; how: "finished" | "stopped" | "stop_time" | null; not_reached: { key: string; title: string }[]; drain: boolean }
const oldItems = (): Raw<QueueItem>[] => [
  { ...item("demo/board#2", "done"), night: "n-old", title: "Drag a ticket into the queue", ended: start - 86400 + 600, started: start - 86400, commit: "abcdef0123456789", run: RUN, log: `${RUN}/o2.log` },
  { ...item("other/old#1", "failed"), night: "n-old", title: "Sweep the old attic", ended: start - 86400 + 900, started: start - 86400 + 100, note: "check failed: pnpm test", run: RUN, log: `${RUN}/o1.log` },
] as Raw<QueueItem>[];
const freshNights = (): NightRec[] => [
  { id: "n-live", name: "Night of 2026-11-14, 22:45", started: start - 3600, by: "s-1", state: "live", ended: null, how: null, not_reached: [], drain: false },
  { id: "n-old", name: "Night of 2026-11-13, 21:30", started: start - 86400 - 600, by: null, state: "ended", ended: start - 86400 + 1200, how: "stopped",
    not_reached: [{ key: "demo/batch#1", title: "Batch A" }, { key: "demo/batch#2", title: "Batch B" }], drain: true },
];
let nights = freshNights();
let oldRun = oldItems();
/** The items each Fresh run left on the run it ended. */
const freshEnded = new Map<string, Raw<QueueItem>[]>();
const nightItems = (id: string): Raw<QueueItem>[] => (id === queue.night ? queue.items.filter((i) => i.night === id) : id === "n-old" ? oldRun : freshEnded.get(id) ?? []);
const nightView = (n: NightRec): Record<string, unknown> => {
  const items = nightItems(n.id);
  const c = (...st: string[]): number => items.filter((i) => st.includes(i.state)).length;
  return { ...n, counts: { items: items.length, queued: c("queued"), running: c("running", "landed", "review", "recheck"), done: c("done"), failed: c("failed"), landed: items.filter((i) => i.state === "failed" && (i.landed_at ?? 0) > 0).length, skipped: c("skipped"), not_reached: n.not_reached.length, unreviewed: 0 } };
};
const liveNight = (): NightRec | undefined => nights.find((n) => n.id === queue.night);
/** Start: opens a run and takes in what waits for it (queueing never opens one). */
const startNight = (): void => {
  if (queue.night !== null) return;
  const id = `n-${String(nights.length + 1)}`;
  liveId = id;
  nights = [{ id, name: "Night of 2026-11-15, 08:00", started: now(), by: null, state: "live", ended: null, how: null, not_reached: [], drain: false }, ...nights];
  queue.night = id;
  queue.paused = false;
  for (const i of queue.items) if (i.state === "queued" && i.night === undefined) i.night = id;
};
/** A job of the live run, between landing and its checks: only the run's graph tests ask for it. (A real close-off job belongs to no run and is left out of the page.) */
const closeOff = {
key: "job:close-off", kind: "job", agent: null, state: "landed", note: "", commit: null, tries: 0, started: start - 700, ended: null, model: null,
project: "/demo", repo: "/demo", prompt: "close the night", hash: "abc", name: "close-off", title: "Close off the night", created: start - 3000, night: "n-live",
} as Raw<QueueItem>;
/** Two maps with landed tickets their runs still hold (ticket 297): only the per-map review test asks for them. */
const held = [
  { ...item("demo/board#2", "landed"), title: "Drag a ticket into the queue", started: start - 900, landed_at: start - 300, run: RUN, log: `${RUN}/2.log`, review_hold: { queued: 1, running: 2 } },
  { ...item("demo/board#6", "landed"), title: "Fix the sheet's focus", started: start - 800, landed_at: start - 200, run: RUN, log: `${RUN}/6.log`, review_hold: { queued: 1, running: 2 } },
  { ...item("other/site#1", "landed"), title: "Draw the shop window", started: start - 700, landed_at: start - 100, run: RUN, log: `${RUN}/s1.log`, review_hold: { counter_until: start + 1200 } },
] as unknown as Raw<QueueItem>[];
/** Two tickets between a worker and done, one in its checks and one in its second pass: only the Running now test asks for them. */
const between = [
  { ...item("other/site#5", "landed"), title: "Stock the shop's shelves", started: start - 600, run: RUN, log: `${RUN}/s5.log` },
  { ...item("demo/board#4", "review"), title: "Second look at the drag", started: start - 500, run: RUN, log: `${RUN}/4.log` },
] as Raw<QueueItem>[];
/** For the live test: the queued ticket starts and a running one ends done; then put it back. */
const advance = (): void => {
  queue.items = queue.items.map((i) => (i.key === "demo/board#3" ? { ...i, state: "running" as const, started: now() } : i.key === "demo/board#5" ? { ...i, state: "done" as const, ended: now(), commit: "0123456789abcdef" } : i));
  queue.version += 1;
};

/** Each account's own limit, set on the page. */
const maxes = new Map<string, number>();
const hiddenOnes = new Set<string>();
const calls = { moveMap: 0, map: 0, parallel: [] as { repo: string; n: number | "auto" }[], agentMax: [] as { name: string; n: number | null }[], agents: [] as string[][], itemAgent: [] as Record<string, unknown>[], options: [] as Record<string, unknown>[] };
/** Every Stop run the page posted. */
const stopCalls: string[] = [];
/** Every Stop the page posted, for the test to read. */
const stops: { key: string; reason: string }[] = [];
/** The queued maps in run order: the ones kept that still have something live, then new ones. */
const syncMaps = (): void => {
  const mapOf = (k: string): string => k.replace(/#\d+$/, "");
  const live = queue.items.filter((i) => i.state === "queued" || i.state === "running").map((i) => mapOf(i.key));
  const kept = (queue.maps).filter((m) => live.includes(m));
  queue.maps = [...kept, ...[...new Set(live)].filter((m) => !kept.includes(m))];
};
const messages: Record<string, Message> = {};
const FEED: FeedEvent[] = [
  { k: "start", model: "claude-opus-5-5" },
  { k: "say", text: "Reading the ticket and the board's tests first." },
  { k: "tool", id: "t1", name: "Bash", arg: "pnpm vitest run src/board.test.ts" },
  { k: "result", id: "t1", ok: false, text: "1 failed: the board draws no row for a cleared job" },
  { k: "say", text: "Fixing the cleared-job row, then running the tests again." },
  { k: "tool", id: "t2", name: "Edit", arg: "/demo/src/board.ts" },
  { k: "result", id: "t2", ok: true, text: "The file /demo/src/board.ts has been updated successfully." },
];
const MORE: FeedEvent[] = [{ k: "tool", id: "t3", name: "Bash", arg: "pnpm vitest run" }];
/** What each worker's log gained from its messages: every reader is shown each once, as a real log reads (2026-11-27:
 * a parallel spec's page polling demo/board#5 took the reply live.spec waits for, when it was handed out only once). */
const replies: Record<string, FeedEvent[]> = {};
/** A feed cursor holds the reads done (each read adds the next of MORE) and the replies seen: reads * READ + seen. */
const READ = 1000;
const seen: string[] = [];

// ---- History: runs the queue and the vault's run folders know of, and the pictures of two of them ----
const run = (key: string, title: string, ago: number, more: Record<string, unknown> = {}): Record<string, unknown> => ({
  key, title, project: key.split("/")[0], map: key.replace(/#\d+$/, ""), outcome: "done", reason: "", account: "main", model: "sonnet",
  started: start - ago - 600, ended: start - ago, commit: "0123456789abcdef", tries: 1, refused: 0, refused_lines: [], pictures: [],
  links: { ticket: `obsidian://open?path=%2Fvault%2F${key.replace(/[#/]/g, "-")}.md`, map: null, board: null, report: `obsidian://open?path=%2Fvault%2Frun-${key.replace(/[#/]/g, "-")}.md`, log: null }, ...more,
});
const PICS = ["board-1440.png", "board-phone.png", "sheet-open.png"];
const runs: Record<string, unknown>[] = [
  run("demo/board#7", "Show who runs what", 1200, { pictures: PICS }),
  run("demo/board#6", "Fix the sheet's focus", 900, { outcome: "failed", reason: "ended without a commit", commit: null, model: "opus", tries: 2 }),
  run("other/site#4", "Pick the shop's fonts", 800, { outcome: "failed", reason: "pnpm test failed", account: "spare", commit: null }),
  run("demo/board#2", "Drag a ticket into the queue", 86400 + 3600, { pictures: ["drag.png"], commit: "abcdef0123456789" }),
  run("demo/board#1", "Draw the header", 86400 * 3, { outcome: "not_run", reason: "someone else had claimed it", commit: null, account: null, model: null }),
  run("demo/board#0", "Wire up the very first sketch", 86400 * 20, { outcome: "unknown", commit: "9999999aaaaaaa", account: null, model: null }),
];
const colours = ["#3b82f6", "#16a34a", "#f59e0b"];
const svg = (name: string): string => {
  const c = colours[Math.max(0, PICS.indexOf(name)) % colours.length] ?? "#3b82f6";
  return `<svg xmlns="http://www.w3.org/2000/svg" width="960" height="600" viewBox="0 0 960 600"><rect width="960" height="600" fill="${c}"/><rect x="60" y="60" width="840" height="80" rx="12" fill="#fff" opacity=".85"/><rect x="60" y="180" width="380" height="360" rx="12" fill="#fff" opacity=".6"/><rect x="480" y="180" width="420" height="160" rx="12" fill="#fff" opacity=".6"/><text x="80" y="115" font-size="40" font-family="sans-serif" fill="#111">${name}</text></svg>`;
};
const detailOf = (key: string): unknown => {
  const r = runs.find((x) => x.key === key);
  if (r === undefined) return undefined;
  return RunDetail.parse({
    run: r,
    checks: r.outcome === "failed" ? [{ cmd: "pnpm test", code: 1, secs: 41.2, tail: "1 failed, 12 passed\nFAIL src/board.test.ts" }] : [{ cmd: "pnpm typecheck", code: 0, secs: 12.4, tail: "" }, { cmd: "pnpm test", code: 0, secs: 31, tail: "13 passed" }],
    report: `# Show who runs what\n\nCommit: 0123456 (branch sb/demo)\n\n## What changed\n- The **Runs** view names the account.\n- A \`pnpm test\` run now covers it.\n\n## Self-checks\n- \`pnpm test\`: exit 0\n`,
    log: "Reading the board.\n→ Read src/Board.tsx\nThe header needs the account name.\n→ Edit src/Header.tsx\nresult: done",
  });
};

function state(): State {
  return State.parse({
    agents: {
      "s-1": { agent: "s-1", title: "Charting the board", project: "/demo", state: "your turn", asked: "chart it", at: now() - 30, map: "demo/board", joined: { night: "n-live", role: "integrator", at: start - 3000 } },
      "s-2": { agent: "s-2", title: "Reading the old notes", project: "/other", state: "your turn", at: now() - 90, joined: { night: "n-live", role: "implementer", at: start - 2000 } },
      // a chat that never joined the run: the board shows nothing of it (ticket 170)
      "s-9": { agent: "s-9", title: "A chat that never joined", project: "/other", state: "working", at: now() - 20 },
      "h-1": { agent: "h-1", name: "scout", title: "Scout the tests", role: "worker", parent: "s-1", project: "/demo", state: "working", note: "reading specs", at: now() - 40 },
      "h-2": { agent: "h-2", name: "notes", title: "Skim the notes", role: "worker", parent: "s-2", project: "/other", state: "working", at: now() - 60 },
      "demo/board#5": { agent: "demo/board#5", role: "worker", parent: "queue", project: "/demo", state: "working", note: "running the tests", at: now() - 20 },
      // the hub reads it as stuck (ticket 195): the same command three times in a row
      "other/site#3": { agent: "other/site#3", role: "worker", parent: "queue", project: "/other", state: "working", note: "writing the copy", at: now() - 15, stuck: { why: "ran the same command 3 times in a row: pnpm build", since: now() - 200 } },
      "demo/board#8": { agent: "demo/board#8", role: "worker", parent: "queue", project: "/demo", state: "working", note: "reading the usage file", at: start - 400 },
    },
    locks: {}, aliases: {}, charge: { "demo/board": "s-1" }, messages, providers: {},
    questions: idle ? {} : { q1: { agent: "s-1", q: "Ship the new board tonight?", options: ["Yes", "Not yet"], default: "Yes", asked: now() - 10, deadline: now() + 600, answer: answered?.answer ?? null, by: answered === null ? null : "web", ...(answered === null ? {} : { answered: answered.at }) } },
    installed: {
      main: { kind: "claude", dir: null, model: null, limited_until: null, usage: { five_hour: 0.42, five_hour_resets: now() + 7200, seven_day: 0.3, seven_day_resets: now() + 3 * 86400, at: now() } },
      spare: { kind: "claude", ...(hiddenOnes.has("spare") ? { hidden: true } : {}), ...(maxes.has("spare") ? { max: maxes.get("spare") } : {}), dir: null, model: null, limited_until: null, usage: { five_hour: 0.9, five_hour_resets: now() + 3600, seven_day: 0.7, seven_day_resets: now() + 2 * 86400, at: now() } },
      // an Antigravity agent: tokens only (sbhub.py _agy_tokens), today's local day
      agy: { kind: "agy", dir: null, model: null, limited_until: null, tokens: { day: localDay(), tokens_in: 1_284_300, tokens_out: 41_200, cache_read: 0, runs: 3, last: { tokens_in: 25157, tokens_out: 20, cache_read: 0 }, at: now() - 300, per_ticket: { avg: 441_800, n: 3 } } },
    },
    seen: [...seen],
    // hub branches whose commits are not on the session branch (hub_git.unlanded_rows): one finished, one still running
    unlanded: idle ? [] : [
      { repo: "/demo", branch: "sb/demo-board-006", tree: null, ticket: "demo/board#6", commits: 2, reason: "failed" },
      { repo: "/demo", branch: "sb/demo-board-005", tree: "/hub/worktrees/demo-board-005", ticket: "demo/board#5", commits: 1, reason: "running" },
    ],
    now: now(),
    // the timers table's pending rows (ticket 137): POST /api/__hub sets them
    timers: hubTimers.map(({ in: wait, ...t }, id) => ({ id: id + 1, repeat: null, status: "pending", ...t, due: now() + wait })),
    queue: (addLinks("GET /api/state", { queue }, ctx) as { queue: unknown }).queue,
  });
}

const send = (res: ServerResponse, status: number, body: unknown): void => {
  res.writeHead(status, { "Content-Type": "application/json" });
  res.end(JSON.stringify(body));
};
async function body(req: IncomingMessage): Promise<unknown> {
  let raw = "";
  for await (const chunk of req) raw += String(chunk);
  return raw ? JSON.parse(raw) : {};
}

// ---- quick questions: the shapes the real hub answered (contract/fixtures, recorded by test_contract_fixtures) ----
const recorded = (name: string): object => (JSON.parse(readFileSync(new URL(`../../contract/fixtures/${name}.json`, import.meta.url), "utf8")) as { body: object }).body;
const asks = new Map<string, { words: string; on: Quick["on"]; reads: number }>();
const quickAsk = (b: ReturnType<typeof QuickBody.parse>): unknown => {
  const id = `q${String(asks.size + 1)}`;
  asks.set(id, { words: b.words, on: b.on ?? {}, reads: 0 });
  return QuickAsked.parse({ ...recorded("quick-ask"), id });
};
/** The first read still works on it, the next has the recorded answer. */
const quickGet = (id: string): unknown => {
  const q = asks.get(id);
  if (q === undefined) return undefined;
  const done = q.reads++ > 0;
  return Quick.parse({ ...recorded("quick"), id, words: q.words, on: q.on, ...(done ? {} : { state: "working", answer: null, ended: null }) });
};

// ---- Sessions: a trail per live agent, newest action last ----
const act = (tool: string, label: string, ago: number, ok: boolean | null = true, sub = false): Record<string, unknown> => ({
  tool, label, start: now() - ago, end: ok === null ? null : now() - ago + 1, ok, sub,
});
const TRAILS: Record<string, Record<string, unknown>[]> = {
  "s-1": [act("prompt", "chart it", 40), act("Read", "docs/plan.md", 30), act("Bash", "git status", 20), act("WebSearch", "lot-map", 10), act("Edit", "src/App.tsx", 4, null)],
  "demo/board#5": [act("Read", "src/Board.tsx", 60), act("Edit", "src/Header.tsx", 45), act("Bash", "pnpm test", 30, false), act("Agent", "check the tests", 20, true, true), act("Bash", "pnpm test", 3, null)],
  "other/site#3": [act("Read", "copy/home.md", 50), act("Write", "copy/shop.md", 20), act("Skill", "wikibrain", 6)],
  "h-1": [act("Read", "src/board.test.ts", 30)],
  "demo/board#8": [act("Read", "usage.json", 500), act("Grep", "usage", 450)],
};

const DEFAULT_PHONE = { url: "http://192.0.2.42:8766/v/test-token-0123456789abcdef012345/", up: true };
let phoneInfo = { ...DEFAULT_PHONE };
// the Devices popup (devices.spec): a device the page adds is looked at for one read, then asks for its sign-in; a check makes it ready
const freshDevices = (): DevicesAnswer => ({ devices: [], here: "MacBook", key: "ssh-ed25519 AAAAfixture", projects: [
  { path: "/code/camino", name: "camino", device: null, why_not: null },
  { path: "/code/game", name: "game", device: null, why_not: "it has submodules, which are not sent to another computer yet" },
] });
let devices = freshDevices();

createServer((req, res) => {
  void (async () => {
    const path = (req.url ?? "").split("?")[0];
    if (req.method === "POST" && path === "/api/quick") {
      // as the hub: only the page's own box, which sends its Origin
      if (req.headers.origin === undefined) send(res, 403, recorded("quick-not-the-page"));
      else send(res, 200, quickAsk(QuickBody.parse(await body(req))));
      return;
    }
    if (req.method === "GET" && path?.startsWith("/api/quick/") === true) {
      const q = quickGet(path.slice("/api/quick/".length));
      if (q === undefined) send(res, 404, recorded("quick-unknown"));
      else send(res, 200, q);
      return;
    }
    if (req.method === "GET" && path === "/api/state") { send(res, 200, state()); return; }
    if (req.method === "GET" && path === "/api/phone") { send(res, 200, PhoneAnswer.parse(phoneInfo)); return; }
    if (path !== undefined && /^\/api\/devices(\/|$)/.test(path)) {
      const what = path.slice("/api/devices/".length);
      if (req.method === "POST") {
        const b = await body(req);
        if (what === "add") {
          const { host } = DeviceAddBody.parse(b);
          if (!host.includes("@")) { send(res, 400, { ok: false, error: "write it as user@name.local: the user is the one you sign in to that device with" }); return; }
          devices.devices.push({ name: host.split("@")[1]?.split(".")[0] ?? host, host, on: true, accounts: [], state: "new", words: "Not looked at yet.", fix: null, where: null, looking: true, at: null, running: 0, claude: null });
        } else if (what === "home") {
          const { repo, name } = DeviceHomeBody.parse(b);
          for (const p of devices.projects) if (p.path === repo) p.device = name;
        } else if (what === "switch") {
          const { name, on } = DeviceSwitchBody.parse(b);
          for (const d of devices.devices) if (d.name === name) d.on = on;
        } else {
          const { name } = DeviceNameBody.parse(b);
          if (what === "remove") {
            devices.devices = devices.devices.filter((d) => d.name !== name);
            for (const p of devices.projects) if (p.device === name) p.device = null;
          } else {
            for (const d of devices.devices) if (d.name === name) Object.assign(d, { looking: true, state: "ready" });
          }
        }
      }
      send(res, 200, DevicesAnswer.parse(devices));
      if (req.method === "GET") {
        for (const d of devices.devices.filter((x) => x.looking)) {
          Object.assign(d, { looking: false, at: now(), claude: "2.1.354" }, d.state === "ready"
            ? { words: "Ready.", fix: null, where: null, accounts: ["main"] }
            : { state: "setup", words: "Claude is signed out there. The desktop app's sign-in is a separate one.", fix: "claude update; claude auth login", where: "there" });
        }
      }
      return;
    }
    if (req.method === "POST" && path === "/api/__phone") {
      const b = PhoneAnswer.parse(await body(req));
      phoneInfo = { ...b };
      send(res, 200, { ok: true });
      return;
    }
    if (req.method === "GET" && path === "/api/trail") {
      const agent = new URL(req.url ?? "", "http://x").searchParams.get("agent") ?? "";
      const actions = TRAILS[agent];
      if (actions === undefined) send(res, 404, { ok: false, error: "no trail for that agent" });
      else send(res, 200, Trail.parse({ agent, ctx: agent === "demo/board#5" ? 72 : null, ended: null, actions }));
      return;
    }
    if (req.method === "GET" && path === "/api/item/feed") {
      // a worker that adds one line per read and answers a message it was handed, as the hub's log reader would show it
      const u = new URL(req.url ?? "", "http://x").searchParams;
      const key = u.get("key") ?? "";
      const of = queue.items.find((i) => i.key === key);
      if (of === undefined) { send(res, 404, { ok: false, error: "no such item" }); return; }
      if (u.has("try")) {
        // one try, as the hub answers it for an item with no stages: only the last one's steps are known; takes no message
        const n = Number(u.get("try"));
        const last = of.state === "failed" && of.tries > 0 ? of.tries : of.tries + 1;
        if (!(n >= 1 && n <= last)) send(res, 404, { ok: false, error: "no such try" });
        else if (n < last) send(res, 200, ItemFeed.parse({ log: null, offset: 0, events: [], live: false, cut: false, note: "not recorded" }));
        else send(res, 200, ItemFeed.parse({ log: "5.log", offset: READ, events: FEED, live: of.state === "running", cut: false }));
        return;
      }
      const after = u.get("log") === "5.log" ? Number(u.get("after") ?? "0") : 0;
      const reads = Math.floor(after / READ);
      const shown = after % READ;
      const events: FeedEvent[] = reads === 0 ? [...FEED] : [];
      const more = reads > 0 ? MORE[reads - 1] : undefined;
      if (more) events.push(more);
      const log = (replies[key] ??= []);
      for (const m of Object.values(messages)) {
        if (m.to !== key || m.delivered !== null) continue;
        m.delivered = now();
        m.how = "PostToolUse";
        log.push({ k: "owner", text: m.text }, { k: "say", text: "Got it: wrapping up after this test run." });
      }
      events.push(...log.slice(shown));
      send(res, 200, ItemFeed.parse({ log: "5.log", offset: (reads + 1) * READ + log.length, events, live: true, cut: false }));
      return;
    }
    if (req.method === "GET" && path === "/api/history") {
      // the items cleared off the list (history.db on the real hub): this hub's queue has none
      const limit = Number(new URL(req.url ?? "", "http://x").searchParams.get("limit") ?? "100");
      send(res, 200, HistoryPage.parse({ items: [], total: 0, offset: 0, limit }));
      return;
    }
    if (req.method === "GET" && path === "/api/runs") {
      const u = new URL(req.url ?? "", "http://x").searchParams;
      const since = Number(u.get("since") ?? "0");
      const list = runs.filter((r) => Number(r.ended) >= since);
      send(res, 200, RunsPage.parse({ runs: list.slice(0, Number(u.get("limit") ?? "100")), total: list.length, offset: 0, limit: Number(u.get("limit") ?? "100") }));
      return;
    }
    if (req.method === "GET" && path === "/api/run") {
      const d = detailOf(new URL(req.url ?? "", "http://x").searchParams.get("key") ?? "");
      if (d === undefined) send(res, 404, { ok: false, error: "no such run" });
      else send(res, 200, d);
      return;
    }
    if (req.method === "GET" && path === "/api/media") {
      res.writeHead(200, { "Content-Type": "image/svg+xml" });
      res.end(svg(new URL(req.url ?? "", "http://x").searchParams.get("name") ?? ""));
      return;
    }
    if (req.method === "GET" && path === "/api/tickets") { send(res, 200, Tickets.parse(addLinks("GET /api/tickets", [...tickets().filter((t) => !ruled.has(`${t.map}#${String(t.num)}`)), ...steerRows(), ...bareRows()], ctx)).map((t) => ({ ...t, queued: queue.items.some((i) => i.key === `${t.map}#${String(t.num)}`) }))); return; }
    if (req.method === "GET" && path === "/api/__vault") { send(res, 200, { vault }); return; }
    if (req.method === "GET" && path === "/api/map") {
      const which = new URL(req.url ?? "", "http://x").searchParams.get("map");
      if (which === "other/site") { send(res, 200, siteRoute()); return; }
      const many = manyRoute(which ?? "");
      if (many !== null) { send(res, 200, many); return; }
      if (which !== "demo/board" && which !== "demo/batch" && which !== "demo/bare") { send(res, 404, { ok: false, error: "no such map" }); return; }
      send(res, 200, which === "demo/bare" ? bareRoute() : which === "demo/batch" ? batchRoute() : mapRoute());
      return;
    }
    if (req.method === "GET" && path === "/api/ticket") {
      const key = new URL(req.url ?? "", "http://x").searchParams.get("key") ?? "";
      { send(res, 200, { key, title: key, file: "/vault/x.md", open: true, comments: [], map_checks: ["pnpm test"], trail: [], uri: "obsidian://open?path=x", map_uri: "obsidian://open?path=m" }); return; }
    }
    if (req.method === "POST" && path === "/api/queue/set") {
      const b = QueueSetBody.parse(await body(req));
      if (b.version !== null && b.version !== queue.version) { send(res, 409, addLinks("POST /api/queue/set", { ok: false, stale: true, queue }, ctx)); return; }
      if (liveNight()?.state === "stopping") { send(res, 400, { ok: false, error: "the run is stopping" }); return; }
      const others = queue.items.filter((i) => i.state !== "queued");
      queue.items = [...others, ...b.keys.map((k) => queue.items.find((i) => i.key === k && i.state === "queued") ?? item(k, "queued"))];
      syncMaps();
      queue.version += 1;
      { send(res, 200, addLinks("POST /api/queue/set", { ok: true, queue }, ctx)); return; }
    }
    if (req.method === "POST" && path === "/api/queue/finish") {
      const b = QueueFinishBody.parse(await body(req));
      const i = queue.items.find((x) => x.key === b.key);
      if (i?.state !== "failed" || !i.commit) { send(res, 400, { ok: false, error: `${b.key} has no failed run to go on from: queue it instead` }); return; }
      const sent = { ...item(b.key, "queued"), commit: i.commit, model: "opus", finish: true, tries: i.tries + 1, note: "sent on with Finish it: one try with what the review found missing" } as Raw<QueueItem>;
      queue.items = [...queue.items.filter((x) => x !== i && x.state !== "queued"), sent, ...queue.items.filter((x) => x.state === "queued")];
      queue.version += 1;
      send(res, 200, { ok: true, key: b.key, on: (i.kind === "ticket" ? i.landed_at ?? 0 : 0) > 0 ? "review" : "work", commits: [i.commit], waits: queue.night === null });
      return;
    }
    if (req.method === "POST" && path === "/api/queue/move") {
      const b = QueueMoveBody.parse(await body(req));
      const queued = queue.items.filter((i) => i.state === "queued");
      const from = queued.findIndex((i) => i.key === b.key);
      const [moved] = queued.splice(from, 1);
      if (moved) queued.splice(b.to, 0, moved);
      queue.items = [...queue.items.filter((i) => i.state !== "queued"), ...queued];
      queue.version += 1;
      { send(res, 200, addLinks("POST /api/queue/set", { ok: true, queue }, ctx)); return; }
    }
    if (req.method === "POST" && path === "/api/queue/move_map") {
      const b = QueueMoveMapBody.parse(await body(req));
      const maps = (queue.maps).filter((m) => m !== b.map);
      maps.splice(b.to, 0, b.map);
      queue.maps = maps;
      calls.moveMap += 1;
      queue.version += 1;
      send(res, 200, addLinks("POST /api/queue/set", { ok: true, queue }, ctx));
      return;
    }
    if (req.method === "POST" && path === "/api/queue/map") {
      const b = QueueMapBody.parse(await body(req));
      if (b.map === "demo/bare") {
        const add = bareChecks.length === 0 ? [] : ["demo/bare#1", "demo/bare#2", "demo/bare#3"].filter((k) => !queue.items.some((i) => i.key === k && i.state === "queued"));
        queue.items = [...queue.items, ...add.map((k) => item(k, "queued"))];
        syncMaps();
        calls.map += 1;
        queue.version += 1;
        send(res, 200, { ...(addLinks("POST /api/queue/set", { ok: true, queue }, ctx) as object), left_out: [{ key: "demo/bare#4", reason: "needs your decision" }] });
        return;
      }
      const add = tickets().filter((t) => t.map === b.map && t.state === "ready").map((t) => `${t.map}#${String(t.num)}`);
      queue.items = [...queue.items, ...add.map((k) => item(k, "queued"))];
      syncMaps();
      calls.map += 1;
      queue.version += 1;
      send(res, 200, { ...(addLinks("POST /api/queue/set", { ok: true, queue }, ctx) as object), left_out: [] });
      return;
    }
    if (req.method === "POST" && path === "/api/queue/parallel") {
      const b = QueueParallelBody.parse(await body(req));
      const r = queue.repos[b.repo];
      if (r !== undefined) {
        if (b.n === "auto") r.auto = true;
        else {
          delete r.auto;
          r.at_once = b.n;
        }
      }
      calls.parallel.push({ repo: b.repo, n: b.n });
      queue.version += 1;
      send(res, 200, addLinks("POST /api/queue/set", { ok: true, queue }, ctx));
      return;
    }
    if (req.method === "POST" && path === "/api/queue/options") {
      const b = QueueOptionsBody.parse(await body(req));
      (queue as Record<string, unknown>).final_review = b.final_review === true;
      calls.options.push({ stop_at: b.stop_at, final_review: b.final_review === true });
      queue.version += 1;
      send(res, 200, addLinks("POST /api/queue/set", { ok: true, queue }, ctx));
      return;
    }
    if (req.method === "POST" && path === "/api/queue/agent_hide") {
      const b = QueueAgentHideBody.parse(await body(req));
      if (b.hidden) hiddenOnes.add(b.name);
      else hiddenOnes.delete(b.name);
      queue.version += 1;
      send(res, 200, addLinks("POST /api/queue/set", { ok: true, queue }, ctx));
      return;
    }
    if (req.method === "POST" && path === "/api/queue/agent_max") {
      const b = QueueAgentMaxBody.parse(await body(req));
      if (b.n === null) maxes.delete(b.name);
      else maxes.set(b.name, b.n);
      calls.agentMax.push({ name: b.name, n: b.n });
      queue.version += 1;
      send(res, 200, addLinks("POST /api/queue/set", { ok: true, queue }, ctx));
      return;
    }
    if (req.method === "POST" && path === "/api/queue/agents") {
      const b = QueueAgentsBody.parse(await body(req));
      queue.agents = b.names;
      queue.agent = b.names[0] ?? "main";
      calls.agents.push(b.names);
      queue.version += 1;
      send(res, 200, addLinks("POST /api/queue/set", { ok: true, queue }, ctx));
      return;
    }
    if (req.method === "POST" && path === "/api/queue/item_agent") {
      const b = QueueItemAgentBody.parse(await body(req));
      const it = queue.items.find((i) => i.key === b.key) as Record<string, unknown> | undefined;
      if (it !== undefined) {
        if (b.name !== undefined) it.agent = b.name;
        if (b.model !== undefined) it.model = b.model;
      }
      calls.itemAgent.push({ ...b });
      queue.version += 1;
      send(res, 200, addLinks("POST /api/queue/set", { ok: true, queue }, ctx));
      return;
    }
    if (req.method === "POST" && path === "/api/queue/stop") {
      const b = QueueStopBody.parse(await body(req));
      const it = queue.items.find((i) => i.key === b.key);
      if (it?.state !== "running") { send(res, 400, { ok: false, error: `not a running item: ${b.key}` }); return; }
      if (b.version !== null && b.version !== queue.version) { send(res, 409, addLinks("POST /api/queue/set", { ok: false, stale: true, queue }, ctx)); return; }
      stops.push({ key: b.key, reason: b.reason });
      // the real hub kills the worker at its next tick; here it stays running, marked, so the panel shows it
      it.stop_asked = { reason: b.reason, at: now() };
      it.note = `stopping, by you: ${b.reason}`;
      queue.version += 1;
      send(res, 200, addLinks("POST /api/queue/set", { ok: true, queue }, ctx));
      return;
    }
    if (req.method === "POST" && path === "/api/__nolive") {
      // the live run ends: its items leave the line and no run is live
      const live = liveNight();
      if (live) { live.state = "ended"; live.how = "finished"; live.ended = now(); }
      queue.items = [];
      queue.night = null;
      liveId = null;
      syncMaps();
      queue.version += 1;
      send(res, 200, { ok: true });
      return;
    }
    if (req.method === "GET" && path === "/api/nights") { send(res, 200, NightsAnswer.parse({ nights: nights.map(nightView) })); return; }
    if (req.method === "GET" && path === "/api/night") {
      const n = nights.find((x) => x.id === new URL(req.url ?? "", "http://x").searchParams.get("id"));
      if (n === undefined) { send(res, 404, { ok: false, error: "no such run" }); return; }
      send(res, 200, NightDetail.parse(addLinks("GET /api/night", { night: { ...nightView(n), items: nightItems(n.id) } }, ctx)));
      return;
    }
    if (req.method === "POST" && path === "/api/night/rename") {
      const n = liveNight();
      const b = NightRenameBody.parse(await body(req));
      if (n === undefined || b.name.trim() === "") { send(res, 400, { ok: false, error: "no night is live" }); return; }
      n.name = b.name.trim();
      send(res, 200, { ok: true, night: nightView(n) });
      return;
    }
    if (req.method === "POST" && path === "/api/night/stop") {
      NightStopBody.parse(await body(req));
      const n = liveNight();
      if (n === undefined) { send(res, 400, { ok: false, error: "no night is live" }); return; }
      stopCalls.push("after");
      // what is queued leaves the line as not reached; what runs keeps running until it is judged
      n.state = "stopping";
      n.not_reached = queue.items.filter((i) => i.state === "queued").map((i) => ({ key: i.key, title: tickets().find((t) => `${t.map}#${String(t.num)}` === i.key)?.title ?? i.key }));
      queue.items = queue.items.filter((i) => i.state !== "queued");
      syncMaps();
      queue.version += 1;
      send(res, 200, { ok: true, night: nightView(n) });
      return;
    }
    if (req.method === "POST" && path === "/api/night/fresh") {
      const b = NightFreshBody.parse(await body(req));
      const old = liveNight();
      if (old?.state !== "live") { send(res, 400, { ok: false, error: "no night is live" }); return; }
      // the finished stay on the old run; what is queued or at work moves to the fresh one
      const done = queue.items.filter((i) => i.night === old.id && ["done", "failed", "skipped"].includes(i.state));
      freshEnded.set(old.id, done);
      Object.assign(old, { state: "ended", ended: now(), how: "fresh" });
      queue.items = queue.items.filter((i) => !done.includes(i));
      queue.night = null;
      startNight();
      const n = liveNight();
      if (n === undefined) { send(res, 400, { ok: false, error: "no night is live" }); return; }
      n.name = b.name ?? old.name;
      const carried = queue.items.filter((i) => i.night === old.id);
      for (const i of carried) i.night = n.id;
      syncMaps();
      queue.version += 1;
      send(res, 200, { ok: true, night: nightView(n), ended: nightView(old), carried: carried.length });
      return;
    }
    if (req.method === "POST" && path === "/api/night/start") {
      NightStartBody.parse(await body(req));
      startNight();
      const n = liveNight();
      if (n === undefined) { send(res, 400, { ok: false, error: "no night is live" }); return; }
      send(res, 200, { ok: true, night: nightView(n) });
      return;
    }
    if (req.method === "GET" && path === "/api/__night-stops") { send(res, 200, stopCalls); return; }
    if (req.method === "GET" && path === "/api/__stops") { send(res, 200, stops); return; }
    if (req.method === "GET" && path === "/api/__calls") { send(res, 200, calls); return; }
    if (req.method === "POST" && path === "/api/__held") { queue.items = [...queue.items.filter((i) => !held.some((b) => b.key === i.key)), ...held.map((i) => ({ ...i }))]; queue.version += 1; send(res, 200, { ok: true }); return; }
    if (req.method === "POST" && path === "/api/review/now") {
      // as the hub: that map's landed tickets move to review (every map's with none given), and its maps answer
      const only = ReviewNowBody.parse(await body(req)).map;
      const started = new Set<string>();
      queue.items = queue.items.map((i) => {
        const map = i.key.replace(/#\d+$/, "");
        if (i.kind !== "ticket" || i.state !== "landed" || (only !== undefined && map !== only)) return i;
        started.add(map);
        const next = { ...i, state: "review" as const };
        delete (next as { review_hold?: unknown }).review_hold;
        return next;
      });
      queue.version += 1;
      send(res, 200, ReviewNowAnswer.parse({ ok: true, started: [...started].sort() }));
      return;
    }
    if (req.method === "POST" && path === "/api/__between") { queue.items = [...queue.items.filter((i) => !between.some((b) => b.key === i.key)), ...between]; queue.version += 1; send(res, 200, { ok: true }); return; }
    if (req.method === "POST" && path === "/api/__hub") {
      const b = (await body(req)) as Pick<typeof queue, "hub_update" | "hub_pinned" | "failing_steps" | "tick_error"> & { timers?: typeof hubTimers };
      hubTimers = b.timers ?? [];
      queue.hub_update = b.hub_update;
      queue.hub_pinned = b.hub_pinned;
      queue.failing_steps = b.failing_steps;
      queue.tick_error = b.tick_error;
      queue.version += 1;
      send(res, 200, { ok: true });
      return;
    }
    if (req.method === "POST" && path === "/api/__bundle") { queue.items = [...queue.items.filter((i) => !bundles.some((b) => b.key === i.key)), ...bundles]; queue.version += 1; send(res, 200, { ok: true }); return; }
    if (req.method === "POST" && path === "/api/__behind") { queue.items = [...queue.items.filter((i) => !behind.some((b) => b.key === i.key)), ...behind]; queue.version += 1; send(res, 200, { ok: true }); return; }
    if (req.method === "POST" && path === "/api/__many") { queue.items = manyItems(); syncMaps(); queue.version += 1; send(res, 200, { ok: true }); return; }
    if (req.method === "POST" && path === "/api/__outcomes") { queue.items = outcomeItems(); queue.version += 1; send(res, 200, { ok: true }); return; }
    if (req.method === "POST" && path === "/api/__short") { queue.items = [...queue.items.filter((i) => i.key !== shortOne.key), shortOne]; queue.version += 1; send(res, 200, { ok: true }); return; }
    if (req.method === "POST" && path === "/api/answer") { answered = { answer: AnswerBody.parse(await body(req)).answer, at: now() }; send(res, 200, { ok: true }); return; }
    if (req.method === "POST" && path === "/api/__job") { queue.items = [...queue.items.filter((i) => i.key !== closeOff.key), closeOff]; queue.version += 1; send(res, 200, { ok: true }); return; }
    if (req.method === "POST" && path === "/api/__advance") { advance(); send(res, 200, { ok: true }); return; }
    if (req.method === "POST" && path === "/api/__idle") {
      idle = true;
      liveId = null;
      nights = nights.map((n) => (n.state === "ended" ? n : { ...n, state: "ended" as const, ended: now(), how: "finished" as const }));
      queue.night = null;
      queue.items = [];
      queue.version += 1;
      send(res, 200, { ok: true });
      return;
    }
    if (req.method === "POST" && path === "/api/__bare") { bareListed = true; send(res, 200, { ok: true }); return; }
    if (req.method === "POST" && path === "/api/__restore") { bareListed = false; idle = false; answered = null; ruled.clear(); phoneInfo = { ...DEFAULT_PHONE }; devices = freshDevices(); stops.length = 0; stopCalls.length = 0; liveId = "n-live"; queue.night = "n-live"; nights = freshNights(); oldRun = oldItems(); queue.items = JSON.parse(first) as Raw<QueueItem>[]; syncMaps(); queue.version += 1; send(res, 200, { ok: true }); return; }
    if (req.method === "GET" && path === "/api/__actions") { send(res, 200, actions); return; }
    if (req.method === "POST" && path?.startsWith("/api/ticket/") === true) {
      const b = TicketActionBody.parse(await body(req));
      if (b.key.startsWith("steer/lab#")) {
        const out = JSON.parse(py("act", path.slice("/api/ticket/".length), b.key, b.text ?? "")) as { ok: boolean };
        send(res, out.ok ? 200 : 400, out);
        return;
      }
      if (b.text === "fail") { send(res, 400, { ok: false, error: "refused for the test" }); return; }
      actions.push({ action: path.slice("/api/ticket/".length), key: b.key, text: b.text ?? "" });
      // as the hub: Comment, Done when or Files on a running ticket is saved and its worker told (ticket 197)
      const act = path.slice("/api/ticket/".length);
      if (act === "rule") ruled.add(b.key);
      if (queue.items.some((i) => i.key === b.key && i.state === "running") && ["comment", "done_when", "paths"].includes(act)) {
        const id = `m${String(Object.keys(messages).length + 1)}`;
        const what = act === "comment" ? "commented on your ticket" : act === "paths" ? "changed your ticket's files" : "changed your ticket's Done when";
        messages[id] = { to: b.key, text: `The owner ${what} (already saved on the ticket; work to it from now on):\n${(b.text ?? "").trim()}`, at: now(), delivered: null, how: null };
        send(res, 200, { ok: true, told: id });
        return;
      }
      if (path.endsWith("/checks") && b.key.startsWith("demo/bare#")) bareChecks = (b.text ?? "").split(";").map((c) => c.trim()).filter((c) => c !== "");
      send(res, 200, { ok: true });
      return;
    }
    if (req.method === "POST" && path === "/api/__reset-seen") {
      seen.length = 0;
      send(res, 200, { ok: true });
      return;
    }
    if (req.method === "POST" && path === "/api/run/seen") {
      seen.push(RunSeenBody.parse(await body(req)).key);
      send(res, 200, { ok: true });
      return;
    }
    if (req.method === "POST" && path === "/api/send") {
      const b = SendBody.parse(await body(req));
      const id = `m${String(Object.keys(messages).length + 1)}`;
      messages[id] = { to: b.to, text: b.text, at: now(), delivered: null, how: null };
      { send(res, 200, { ok: true, id }); return; }
    }
    if (req.method === "POST") { send(res, 200, { ok: true }); return; }
    send(res, 404, { ok: false, error: "not found" });
  })();
}).listen(PORT, "127.0.0.1", () => {
  console.log(`fixture hub on http://127.0.0.1:${String(PORT)}`);
});
