import { readFileSync } from "node:fs";
import { join } from "node:path";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { addLinks, type QueueItem, type State } from "@sb-hub/contract";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLink } from "@/lib/link.ts";
import { groupOf } from "@/lib/nightGraphLayers.ts";
import { Board } from "./Board.tsx";

const read = (path: string): unknown => JSON.parse(readFileSync(join(import.meta.dirname, path), "utf8")) as unknown;
const body = (name: string): unknown => (read(`../../../contract/fixtures/${name}`) as { body: unknown }).body;
const queueOf = (): State["queue"] => (body("queue-stop.json") as { queue: State["queue"] }).queue;
/** The item the hub's recorded queue answer has running (repo/one#2). */
const recorded = (): QueueItem => {
  const run = queueOf().items.find((i) => i.state === "running");
  if (run === undefined) throw new Error("queue-stop.json has no running item");
  return run;
};
/** That answer was recorded without a launch; the model a launch writes on an item is taken from a recorded night. */
const launchedModel = (read("../lib/fixtures/night-2026-11-26.json") as { night: { items: { model?: string | null }[] } }).night.items.find((i) => i.model != null)?.model ?? "";

/** The recorded state with the recorded queue answer's queue, its running item changed by `more`. */
const stateWith = (more: Record<string, unknown>): unknown => {
  const state = body("state.json") as State;
  const queue = queueOf();
  const items = queue.items.map((i) => (i.state === "running" ? { ...i, model: launchedModel, ...more } : i));
  return addLinks("GET /api/state", { ...state, queue: { ...queue, items } }, { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} });
};
const json = (b: unknown, status = 200): Response => new Response(JSON.stringify(b), { status, headers: { "Content-Type": "application/json" } });

beforeEach(() => {
  // a wide screen, so the run shows as a graph
  vi.stubGlobal("matchMedia", (q: string) => ({ matches: q.includes("min-width"), media: q, addEventListener: () => undefined, removeEventListener: () => undefined }));
  vi.stubGlobal("ResizeObserver", class { observe(): void { /* nothing */ } unobserve(): void { /* nothing */ } disconnect(): void { /* nothing */ } });
});
afterEach(() => {
  vi.unstubAllGlobals();
});

const WAIT = { timeout: 20_000 };
const app = (more: Record<string, unknown> = {}): string[] => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", vi.fn((input: string) => {
    asked.push(input);
    if (input.startsWith("/api/trail")) return Promise.resolve(json(body("trail.json")));
    return Promise.resolve(input.startsWith("/api/state") ? json(stateWith(more)) : json({ ok: false }, 404));
  }));
  // the run opens on a card per map: the running ticket's box is inside its map
  setLink({ view: "run", rt: "flow", fm: groupOf(recorded()) });
  render(<QueryClientProvider client={new QueryClient()}><Board /></QueryClientProvider>);
  return asked;
};

// the first render pays for the whole page: past the 5 s default on a loaded machine
describe("a run graph box's live line", { timeout: 30_000 }, () => {
  it("shows a running ticket's newest action, its agent, its model and the action's age", async () => {
    const asked = app();
    const line = await screen.findByTestId("live-line", {}, WAIT);
    await waitFor(() => { expect(line.textContent).toContain("Grep: claim"); }, WAIT);
    expect(launchedModel).not.toBe("");
    expect(line.textContent).toContain(`spare · ${launchedModel}`);
    expect(line.textContent).not.toContain("try");
    expect(line.textContent).toContain("54s ago");
    expect(asked).toContain(`/api/trail?agent=${encodeURIComponent(recorded().key)}`);
  });

  it("names the try from the second one on", async () => {
    app({ tries: 1 });
    expect((await screen.findByTestId("live-line", {}, WAIT)).textContent).toContain("try 2");
  });

  it("shows a checking ticket its note, and the queued boxes no live line", async () => {
    app({ state: "checking", note: "pnpm test runs" });
    expect((await screen.findByTestId("live-line", {}, WAIT)).textContent).toBe("pnpm test runs");
    // one line only: the queue's other tickets and jobs wait
    expect(screen.getAllByTestId("live-line")).toHaveLength(1);
    expect(stateWith({})).toMatchObject({ queue: { items: expect.arrayContaining([expect.objectContaining({ state: "queued" })]) as unknown } });
  });
});
