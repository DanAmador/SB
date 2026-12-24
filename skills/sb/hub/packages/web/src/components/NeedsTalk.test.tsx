import { readFileSync } from "node:fs";
import { join } from "node:path";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { addLinks, type TicketRow } from "@sb-hub/contract";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { readLink, setLink } from "@/lib/link.ts";
import { Board } from "./Board.tsx";

/**
 * The hub's own answers, recorded by tests/test_contract_fixtures.py (ticket 247): its state, and the /api/tickets
 * rows where repo/one#8 (H, a Done when in prose) and repo/two#7 (G, a talk ticket with no Done when) carry sbmap's
 * not_ready reasons as the hub judged them, and the rest are ready.
 */
const dir = join(import.meta.dirname, "../../../contract/fixtures");
const ctx = { exists: () => false, real: (p: string) => p, findTicket: () => null, runs: {} };
const real = (name: string): { route: string; body: unknown } => JSON.parse(readFileSync(join(dir, name), "utf8")) as { route: string; body: unknown };
const rows = real("tickets.json").body as TicketRow[];
const state = (): unknown => addLinks("GET /api/state", real("state.json").body, ctx);
const tickets = (keep: readonly TicketRow[]): unknown => addLinks("GET /api/tickets", keep, ctx);
const json = (body: unknown): Response => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });

/** The whole board draws here, which a busy machine stretches past the 1 s and 5 s defaults. */
const WAIT = { timeout: 20_000 };

const notReady = rows.filter((t) => (t.not_ready ?? []).length > 0);
const ready = rows.find((t) => t.title === "B" && (t.not_ready ?? []).length === 0);

beforeEach(() => {
  vi.stubGlobal("matchMedia", (q: string) => ({ matches: false, media: q, addEventListener: () => undefined, removeEventListener: () => undefined }));
  vi.stubGlobal("ResizeObserver", class { observe(): void { /* nothing */ } unobserve(): void { /* nothing */ } disconnect(): void { /* nothing */ } });
});
afterEach(() => {
  cleanup(); // unmounted first: the link change below would redraw a board whose stubs are gone
  setLink({ t: "" }); // the sheet a test opened stays shut for the next
  vi.unstubAllGlobals();
});

async function homePage(keep: readonly TicketRow[]): Promise<void> {
  vi.stubGlobal("fetch", vi.fn((input: string) =>
    Promise.resolve(input.startsWith("/api/state") ? json(state()) : input.startsWith("/api/tickets") ? json(tickets(keep)) : new Response("{}", { status: 404 }))));
  render(<QueryClientProvider client={new QueryClient()}><Board /></QueryClientProvider>);
  await screen.findByTestId("home", undefined, WAIT);
}

/** The section starts shut, as Home's other quiet lists do: its title opens it. */
async function openList(): Promise<HTMLElement> {
  fireEvent.click(await screen.findByRole("heading", { name: "Needs a talk" }, WAIT));
  return screen.getByRole("list", { name: "Tickets that need a talk" });
}

describe("Needs a talk", { timeout: 60_000 }, () => {
  it("the recorded rows hold two not-ready tickets and a ready one", () => {
    expect(notReady.map((t) => t.title).sort()).toEqual(["G", "H"]);
    expect(ready).toBeDefined();
  });

  it("lists the two not-ready tickets, each with its map and every reason, and leaves the ready one out", async () => {
    if (ready === undefined) throw new Error("no ready ticket in the fixture");
    await homePage([...notReady, ready]);
    const list = await openList();
    const lines = within(list).getAllByRole("listitem").filter((li) => li.parentElement === list);
    expect(lines).toHaveLength(2);
    for (const t of notReady) {
      const line = lines.find((li) => within(li).queryByRole("button", { name: t.title }) !== null);
      if (line === undefined) throw new Error(`no row for ${t.title}`);
      expect(within(line).getByText(t.map_title)).toBeInTheDocument();
      const why = within(line).getByRole("list", { name: `Why ${t.title} cannot run alone` });
      expect(within(why).getAllByRole("listitem").map((li) => li.textContent)).toEqual(t.not_ready);
    }
    expect(within(list).queryByRole("button", { name: ready.title })).toBeNull();
  });

  it("tapping a ticket opens its sheet", async () => {
    await homePage(notReady);
    const list = await openList();
    fireEvent.click(within(list).getByRole("button", { name: "H" }));
    expect(readLink(location.search).t).toBe("repo/one#8");
  });

  it("shows nothing at all when every ticket is ready", async () => {
    const fine = rows.map((t) => ({ ...t, not_ready: [] })); // the same rows, each reason settled
    await homePage(fine);
    await waitFor(() => { expect(screen.getByRole("heading", { name: "Tickets that need a decision" })).toBeInTheDocument(); }, WAIT); // the rows have arrived
    expect(screen.queryByText("Needs a talk")).toBeNull();
    expect(screen.queryByRole("list", { name: "Tickets that need a talk" })).toBeNull();
  });
});
