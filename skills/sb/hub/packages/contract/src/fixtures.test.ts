/**
 * Every answer the Python hub gave in tests/test_contract_fixtures.py parses with its route's schema. A field
 * renamed in sbhub.py shows up in the regenerated fixture as an unknown or missing key and fails here.
 */
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { z } from "zod";
import { ApiError, ROUTES, addLinks, itemLinks, type LinkContext, QueueItem, RepoProvider, State, answerSchema, bodySchema, routeOf, type RouteAnswer, type RouteName } from "./index.ts";

const Fixture = z.strictObject({
  route: z.string().regex(/^(GET|POST) \/api\//),
  status: z.number().int(),
  contentType: z.string(),
  request: z.unknown().optional(),
  body: z.unknown().optional(),
  bytes: z.number().int().optional(),
});
type Fixture = z.infer<typeof Fixture>;

/** A vault with nothing in it: every link is null, which the schemas allow. links.test.ts covers real files. */
const bare = (): LinkContext => ({ exists: () => false, real: (p) => p, findTicket: () => null, runs: {} });

const dir = join(import.meta.dirname, "..", "fixtures");
const fixtures = readdirSync(dir)
  .filter((f) => f.endsWith(".json"))
  .sort()
  .map((f): [string, Fixture] => [f, Fixture.parse(JSON.parse(readFileSync(join(dir, f), "utf8")))]);

function routeFor(fx: Fixture): RouteName | undefined {
  const [method = "", path = ""] = fx.route.split(" ");
  return routeOf(method, path);
}

describe("fixtures written by the hub", () => {
  it("were written (run python3 -m unittest discover tests)", () => {
    expect(fixtures.length).toBeGreaterThan(40);
  });

  it("the state carries a branch per agent", () => {
    const fx = fixtures.find(([name]) => name === "state-branches.json")?.[1];
    const { branches, agents } = State.parse(addLinks("GET /api/state", fx?.body, bare()));
    expect(branches?.["sess-1"]).toEqual({ name: "main", main: true });
    expect(branches?.["repo/one#3"]).toEqual({ name: "sb/one-3", main: false });
    expect(agents["sess-1"]?.joined?.cwd).toBeDefined();
  });

  it.each(fixtures)("%s parses with its route's schema", (_, fx) => {
    const route = routeFor(fx);
    if (route === undefined) {
      // a path the hub does not serve: a JSON 404
      expect(fx.status).toBe(404);
      ApiError.parse(fx.body);
      return;
    }
    const schema = answerSchema(route, fx.status);
    expect(schema, `${fx.route} never answers ${String(fx.status)}`).toBeDefined();
    const kind = ROUTES[route].kind;
    if (kind === "media") {
      schema?.parse(fx.status === 200 || fx.status === 206 ? fx.contentType : "");
    } else {
      expect(fx.contentType).toBe(kind === "text" && fx.status === 200 ? "text/plain; charset=utf-8" : "application/json");
      schema?.parse(addLinks(route, fx.body, bare()));
    }
    const body = bodySchema(route);
    if (body !== undefined) {
      // a body the hub refused with a 400 is one the contract refuses too
      expect(body.safeParse(fx.request).success, "the request body").toBe(fx.status !== 400);
    }
  });

  it("covers every route and the queue's stale answer", () => {
    const seen = new Set(fixtures.map(([, fx]) => `${routeFor(fx) ?? fx.route} ${String(fx.status)}`));
    for (const route of Object.keys(ROUTES) as RouteName[]) {
      expect([...seen].some((k) => k.startsWith(`${route} `)), route).toBe(true);
    }
    expect(seen).toContain("POST /api/queue/set 409");
    expect(seen).toContain("POST /api/lock 409");
    expect(seen).toContain("POST /api/restart 409");
  });

  it("holds the hub's own provider panel to its exact shape", () => {
    const state = State.parse(addLinks("GET /api/state", fixtures.find(([f]) => f === "state.json")?.[1].body, bare()));
    const panels = Object.values(state.providers).flat();
    expect(panels.length).toBeGreaterThan(0);
    for (const p of panels) RepoProvider.parse(p);
  });

  it("takes a queue item carrying what its tries cost, as sbhub's _add_spend writes it", () => {
    const body = structuredClone(fixtures.find(([f]) => f === "state.json")?.[1].body) as { queue: { items: Record<string, unknown>[] } };
    body.queue.items[0] = { ...body.queue.items[0], spend: { run_minutes: 12.5, check_minutes: 3.2, tries: 2, model: "opus",
      account: "personal", tokens_in: 1200, tokens_out: 340, cache_read: 99000, cost_usd: 1.37 } };
    expect(State.safeParse(addLinks("GET /api/state", body, bare())).success).toBe(true);
    body.queue.items[0] = { ...body.queue.items[0], spend: { run_minutes: 1, check_minutes: 0, tries: 1, model: "sonnet", account: null } };
    expect(State.safeParse(addLinks("GET /api/state", body, bare())).success).toBe(true);
  });

  it("takes a bundle queued as one item, and the same item while the hub judges it (ticket 117)", () => {
    // the state answer, with the queue the queue-map answer gave (repo/two's E and F are one bundle)
    const state = structuredClone(fixtures.find(([f]) => f === "state.json")?.[1].body) as Record<string, unknown>;
    const mapped = fixtures.find(([f]) => f === "queue-map.json")?.[1].body as { queue: { items: Record<string, unknown>[] } };
    const queue = structuredClone(mapped.queue);
    const parse = () => State.safeParse(addLinks("GET /api/state", { ...state, queue }, bare()));
    const at = queue.items.findIndex((i) => i.bundle !== undefined);
    expect(queue.items[at]?.bundle).toEqual({ name: "pair", keys: ["repo/two#5", "repo/two#6"] });
    expect(parse().success).toBe(true);
    queue.items[at] = { ...queue.items[at], state: "running",
      bundle: { name: "pair", keys: ["repo/two#5", "repo/two#6"], cut: null, total: { run_minutes: 3, tries: 1 },
        done: [{ key: "repo/two#5", res: { state: "landed", commit: "0".repeat(40) } }] } };
    expect(parse().success).toBe(true);
    queue.items[at] = { ...queue.items[at], bundle: { name: "pair", keys: ["repo/two#5"] } };
    expect(parse().success).toBe(false); // a bundle is two tickets or more
  });

  it("takes a bundle of three queued, running and judged (tests/test_hub_runner.py BundleTest, ticket 118)", () => {
    const read = (name: string) => State.parse(addLinks("GET /api/state", JSON.parse(readFileSync(join(dir, "state", name), "utf8")), bare())).queue.items;
    const keys = ["repo/one#1", "repo/one#2", "repo/one#3"];
    for (const name of ["bundle-queued.json", "bundle-running.json"]) {
      expect(read(name).map((i) => (i.kind === "ticket" ? i.bundle : undefined))).toEqual([{ name: "trio", keys }]);
    }
    const judged = read("bundle-judged.json")[0];
    const done = judged?.kind === "ticket" ? judged.bundle?.done ?? [] : [];
    expect(done.map((d) => d.key)).toEqual(keys);
    expect((done[0]?.res as { state?: string } | undefined)?.state).toBe("landed");
    expect(done.slice(1).map((d) => String(d.note).startsWith("back in the queue"))).toEqual([true, true]);
  });

  it("takes the stages in the hub's own state file, two runs across a restart (tests/test_hub_stages.py, ticket 304)", () => {
    // state.json as the hub saved it (not an /api/state answer): its queue items are what the contract's QueueItem reads
    const body = JSON.parse(readFileSync(join(dir, "state", "stages.json"), "utf8")) as { queue: { items: unknown[] } };
    // the server adds each item's `links` as it serves it (links.ts): added here the same way
    const served = (items: unknown[]) => items.map((i) => ({ ...(i as object), links: itemLinks(i as Parameters<typeof itemLinks>[0], bare()) }));
    const item = z.array(QueueItem).parse(served(body.queue.items)).find((i) => i.key === "repo/one#1");
    const stages = item?.stages ?? [];
    const states = stages.map((s) => s.state);
    const again = states.lastIndexOf("queued");
    expect(states.slice(0, again)).toContain("failed"); // the first run, kept across the restart
    expect(states.slice(again)).toEqual(["queued", "running", "checking", "landing", "landed", "review"]);
    expect(stages.filter((s) => s.state === "running").map((s) => s.try)).toEqual([1, 2, 3, 1]);
    const times = stages.map((s) => s.at);
    expect(times).toEqual([...times].sort((a, b) => a - b));
    const old = structuredClone(body.queue.items) as Record<string, unknown>[];
    for (const i of old) delete i.stages; // an item written before ticket 304 has none
    expect(z.array(QueueItem).safeParse(served(old)).success).toBe(true);
  });

  it("takes a ticket whose landing waits for a clean checkout (tests/test_hub_runner.py UncleanCheckoutTest)", () => {
    const body: unknown = JSON.parse(readFileSync(join(dir, "state", "unclean.json"), "utf8"));
    const item = State.parse(addLinks("GET /api/state", body, bare())).queue.items.find((i) => i.state === "unclean");
    expect(item?.blocking).toEqual(["one/done.txt"]);
  });

  it("takes a landed ticket whose close timed out (tests/test_hub_runner.py SlowCloseTest)", () => {
    const body: unknown = JSON.parse(readFileSync(join(dir, "state", "unclosed.json"), "utf8"));
    const item = State.parse(addLinks("GET /api/state", body, bare())).queue.items.find((i) => i.state === "landed");
    expect(item?.kind === "ticket" ? item.unclosed : undefined).toBe(true);
  });

  it("takes a ticket whose worker asked and waits for the answer (tests/test_hub_runner.py WorkerAsksTest)", () => {
    const body: unknown = JSON.parse(readFileSync(join(dir, "state", "asks.json"), "utf8"));
    const state = State.parse(addLinks("GET /api/state", body, bare()));
    const item = state.queue.items.find((i) => i.state === "asks");
    expect(item?.kind === "ticket" ? item.asks?.answer : undefined).toBeNull();
    const qid = item?.kind === "ticket" ? item.asks?.qid ?? "" : "";
    expect(state.questions[qid]?.agent).toBe(item?.key);
  });

  it("takes a hub mid-landing, holding a repo's Unity lock (tests/test_hub_worktrees.py AfterLandingTest)", () => {
    const body: unknown = JSON.parse(readFileSync(join(dir, "state", "landing.json"), "utf8"));
    const lock = State.parse(addLinks("GET /api/state", body, bare())).locks["unity:game"];
    expect(lock?.by).toBe("sb-hub landing repo/one#1");
    expect(lock?.landing?.key).toBe("repo/one#1");
  });

  it("a failing queue loop's error, passes and start parse (ticket 224)", () => {
    const body: unknown = JSON.parse(readFileSync(join(dir, "state", "tick-error.json"), "utf8"));
    const q = State.parse(addLinks("GET /api/state", body, bare())).queue;
    expect(q.tick_error).toMatchObject({ error: "ValueError: other", passes: 1 });
    expect(typeof q.tick_error?.since).toBe("number");
  });

  it("takes a hub mid-check with no lock, its landing kept in `checking` (tests/test_hub_unity_checks.py)", () => {
    const body: unknown = JSON.parse(readFileSync(join(dir, "state", "checking.json"), "utf8"));
    const state = State.parse(addLinks("GET /api/state", body, bare()));
    expect(state.locks).toEqual({});
    expect(state.queue.checking?.["repo/one#1"]?.key).toBe("repo/one#1");
  });

  it("takes one live run with a landed ticket the review said partly (tests/test_hub_runner.py ReviewTest)", () => {
    const read = (name: string): unknown => JSON.parse(readFileSync(join(dir, "night", name), "utf8"));
    const state = State.parse(addLinks("GET /api/state", read("state.json"), bare()));
    const landed = state.queue.items.find((i) => i.key === "repo/one#1");
    expect([landed?.state, landed?.verdict, (landed?.landed_at ?? 0) > 0]).toEqual(["failed", "partly", true]);
    const nights = answerSchema("GET /api/nights", 200)?.parse(read("nights.json")) as { nights: { counts: { failed: number; landed?: number } }[] };
    expect(nights.nights[0]?.counts).toMatchObject({ failed: 1, landed: 1 });
    expect(answerSchema("GET /api/map", 200)?.safeParse(addLinks("GET /api/map", read("map.json"), bare())).success).toBe(true);
  });
});

describe("the schemas refuse what the hub never sends", () => {
  const state = fixtures.find(([f]) => f === "state.json")?.[1].body as Record<string, unknown>;

  it("a renamed field", () => {
    const { now, ...rest } = state;
    expect(State.safeParse(addLinks("GET /api/state", { ...rest, time: now }, bare())).success).toBe(false);
  });

  it("an unknown route", () => {
    expect(routeOf("GET", "/api/nothing")).toBeUndefined();
    expect(routeOf("POST", "/api/ticket/delete")).toBeUndefined();
    expect(routeOf("GET", "/api/question/ab12?x=1")).toBe("GET /api/question/:id");
  });

  it("types follow the routes", () => {
    const stale: RouteAnswer<"POST /api/queue/set", 409> = { ok: false, stale: true, queue: State.parse(addLinks("GET /api/state", state, bare())).queue };
    expect(stale.stale).toBe(true);
  });
});
