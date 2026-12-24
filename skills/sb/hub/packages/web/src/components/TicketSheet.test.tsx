import { readFileSync } from "node:fs";
import { join } from "node:path";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { addLinks, type LinkContext, type QueueItem } from "@sb-hub/contract";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLink } from "@/lib/link.ts";
import { Board } from "./Board.tsx";
import { lastItem } from "./TicketSheet.tsx";

const bare: LinkContext = { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} };
/** One live run the hub really ran (tests/test_hub_runner.py ReviewTest): A (repo/one#1) landed, its review said partly. */
const night = (name: string): unknown => JSON.parse(readFileSync(join(import.meta.dirname, "../../../contract/fixtures/night", name), "utf8"));
const json = (body: unknown, status = 200): Response => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

beforeEach(() => {
  vi.stubGlobal("matchMedia", (q: string) => ({ matches: false, media: q, addEventListener: () => undefined, removeEventListener: () => undefined }));
  vi.stubGlobal("ResizeObserver", class { observe(): void { /* nothing */ } unobserve(): void { /* nothing */ } disconnect(): void { /* nothing */ } });
  vi.stubGlobal("fetch", vi.fn((input: string) => {
    if (input.startsWith("/api/state")) return Promise.resolve(json(addLinks("GET /api/state", night("state.json"), bare)));
    if (input.startsWith("/api/tickets")) return Promise.resolve(json(addLinks("GET /api/tickets", night("tickets.json"), bare)));
    if (input.startsWith("/api/nights")) return Promise.resolve(json(night("nights.json")));
    return Promise.resolve(json({ ok: false, error: "not in this test" }, 404));
  }));
});
afterEach(() => {
  vi.unstubAllGlobals();
  setLink({ t: "" });
});

describe("the ticket's last run", () => {
  it("is the cleared one that ended last, whichever way the hub orders them", () => {
    const it_ = (ended: number): QueueItem => ({ key: "a/b#1", ended }) as QueueItem;
    expect(lastItem([], [it_(9), it_(5)], "a/b#1")?.ended).toBe(9);
    expect(lastItem([], [it_(5), it_(9)], "a/b#1")?.ended).toBe(9);
    expect(lastItem([], [], "a/b#1")).toBeNull();
  });
});

describe("a finished worker's dot", () => {
  it("is not the running one", async () => {
    // the hub's recorded state: repo/one#1's session reported done; its item is put at work, as in the minutes between
    const s = (JSON.parse(readFileSync(join(import.meta.dirname, "../../../contract/fixtures/state.json"), "utf8")) as { body: { now: number; agents: Record<string, { state?: string }>; queue: { items: { key: string; state: string; started: number | null }[] } } }).body;
    expect(s.agents["repo/one#1"]?.state).toBe("done");
    const one = s.queue.items[0];
    if (one === undefined) throw new Error("no item recorded");
    s.queue.items = [{ ...one, key: "repo/one#1", state: "running", started: s.now - 60 }];
    vi.stubGlobal("matchMedia", (q: string) => ({ matches: true, media: q, addEventListener: () => undefined, removeEventListener: () => undefined }));
    const was = fetch;
    vi.stubGlobal("fetch", vi.fn((input: string) => (input.startsWith("/api/state") ? Promise.resolve(json(addLinks("GET /api/state", s, bare))) : was(input))));
    render(<QueryClientProvider client={new QueryClient()}><Board /></QueryClientProvider>);
    const dot = await screen.findByTestId("worker-dot");
    expect(dot.dataset.health).toBe("finished");
    expect(dot.className).not.toContain("animate-pulse");
    expect(dot.className).not.toContain("bg-ok");
  });
});

describe("the ticket sheet of a ticket whose work landed", () => {
  it("leads with Finish it, Good enough in its menu, and has no Queue it button", async () => {
    setLink({ t: "repo/one#1" });
    render(<QueryClientProvider client={new QueryClient()}><Board /></QueryClientProvider>);
    const sheet = await screen.findByRole("dialog");
    await within(sheet).findByRole("button", { name: "Finish it" });
    expect(within(sheet).queryByRole("button", { name: "Good enough, close it" })).toBeNull();
    expect(within(sheet).queryByRole("button", { name: "Queue it" })).toBeNull();
    expect(within(sheet).getByTestId("sheet-badge").textContent).toBe("landed, needs your look");
    expect(within(sheet).queryByText(/^Failed/)).toBeNull();
    // the actions say what they set in plain words
    expect(within(sheet).getByRole("button", { name: "Model" })).not.toBeNull();
    expect(within(sheet).getByRole("button", { name: "Checks for the map" })).not.toBeNull();
  });
});

describe("the ticket sheet of a ticket whose sessions were counted", () => {
  it("adds up their tokens and turns and shows the largest context", async () => {
    const s = night("state.json") as { queue: { items: { key: string; sessions?: unknown[] }[]; cleared?: { key: string; sessions?: unknown[] }[] } };
    // the records as hub_usage.session_usage read them from two real logs (a Claude worker, then a Codex one)
    const sessions = [
      { kind: "worker", at: 1, ended: 2, account: "main", model: "claude-opus-5-6", tokens_in: 67263, tokens_out: 264587, cache_read: 10008404, cache_write: 2016315, turns: 89, max_context: 166883, cost_usd: 23.5317 },
      { kind: "worker", at: 3, ended: 4, account: "codex", model: "opus", tokens_in: 149774, tokens_out: 14647, cache_read: 4890426, cache_write: 0 },
    ];
    for (const item of [...s.queue.items, ...(s.queue.cleared ?? [])]) if (item.key === "repo/one#1") item.sessions = sessions;
    const was = fetch;
    vi.stubGlobal("fetch", vi.fn((input: string) => (input.startsWith("/api/state") ? Promise.resolve(json(addLinks("GET /api/state", s, bare))) : was(input))));
    setLink({ t: "repo/one#1" });
    render(<QueryClientProvider client={new QueryClient()}><Board /></QueryClientProvider>);
    const used = await within(await screen.findByRole("dialog")).findByTestId("used");
    expect(used.textContent).toBe("Used 17.4M tokens · 89 turns · largest context 167k · $23.53");
  });
});
