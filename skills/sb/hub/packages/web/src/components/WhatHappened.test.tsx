import { readFileSync } from "node:fs";
import { join } from "node:path";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { addLinks, type LinkContext, type SessionUse } from "@sb-hub/contract";
import { afterEach, describe, expect, it, vi } from "vitest";
import { setLink } from "@/lib/link.ts";
import { Board } from "./Board.tsx";

const bare: LinkContext = { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} };
const json = (body: unknown, status = 200): Response => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

interface Recorded { queue: { items: { key: string; stages?: { state: string; at: number }[]; sessions?: SessionUse[] }[] } }

afterEach(() => {
  vi.unstubAllGlobals();
  setLink({ t: "" });
});

describe("the tries list on a ticket's panel", () => {
  it("says on each try's line what it cost, and nothing where no cost was recorded", async () => {
    // the hub's recorded state (tests/test_hub_stages.py): repo/one#1 had three tries, was queued again and had one
    // more. Its fake sessions print no cost, so sessions that did are put inside those tries' recorded stages.
    const fixture = (name: string): Recorded => JSON.parse(readFileSync(join(import.meta.dirname, "../../../contract/fixtures", name), "utf8")) as Recorded;
    const state = fixture("night/state.json"); // a whole state, for the page to stand on
    const item = fixture("state/stages.json").queue.items.find((i) => i.key === "repo/one#1");
    if (item?.stages === undefined) throw new Error("no staged item recorded");
    const starts = item.stages.filter((s) => s.state === "running").map((s) => s.at);
    expect(starts).toHaveLength(4);
    const session = (tryNo: number, kind: SessionUse["kind"], cost?: number): SessionUse => {
      const at = starts[tryNo] ?? 0;
      return { kind, at, ended: at + 0.5, account: "main", model: "opus", ...(cost === undefined ? {} : { cost_usd: cost }) };
    };
    state.queue.items = [item];
    item.sessions = [session(0, "worker", 1.25), session(1, "worker"), session(2, "worker", 0.4), session(3, "worker", 2), session(3, "review", 0.31)];
    vi.stubGlobal("matchMedia", (q: string) => ({ matches: false, media: q, addEventListener: () => undefined, removeEventListener: () => undefined }));
    vi.stubGlobal("ResizeObserver", class { observe(): void { /* nothing */ } unobserve(): void { /* nothing */ } disconnect(): void { /* nothing */ } });
    vi.stubGlobal("fetch", vi.fn((input: string) => Promise.resolve(input.startsWith("/api/state") ? json(addLinks("GET /api/state", state, bare)) : json({ ok: false, error: "not in this test" }, 404))));
    setLink({ t: "repo/one#1" });
    render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><Board /></QueryClientProvider>);
    const sheet = await screen.findByRole("dialog");
    const tries = await within(sheet).findAllByTestId("try");
    const costs = tries.map((t) => /\$\d+\.\d\d/.exec(within(t).getByTestId("try-meta").textContent)?.[0] ?? null);
    expect(costs).toEqual(["$2.31", "$0.40", null, "$1.25"]); // newest first
  });
});
