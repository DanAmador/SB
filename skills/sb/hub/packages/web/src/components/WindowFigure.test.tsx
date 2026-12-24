import { readFileSync } from "node:fs";
import { join } from "node:path";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { addLinks, WindowUse } from "@sb-hub/contract";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Board } from "./Board.tsx";

const contract = join(import.meta.dirname, "../../../contract/fixtures");
/** The figures the hub's own code worked out from a night of events (tests/test_hub_window.py records them). */
const figures = WindowUse.parse(JSON.parse(readFileSync(join(contract, "state/windows.json"), "utf8")));
const state = (windows: unknown): unknown => {
  const fx = JSON.parse(readFileSync(join(contract, "state.json"), "utf8")) as { route: string; body: object };
  return addLinks(fx.route as "GET /api/state", { ...fx.body, windows }, { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} });
};
const json = (body: unknown, status = 200): Response => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

beforeEach(() => {
  vi.stubGlobal("matchMedia", (q: string) => ({ matches: false, media: q, addEventListener: () => undefined, removeEventListener: () => undefined }));
  vi.stubGlobal("ResizeObserver", class { observe(): void { /* nothing */ } unobserve(): void { /* nothing */ } disconnect(): void { /* nothing */ } });
});
afterEach(() => {
  vi.unstubAllGlobals();
});

const app = (windows: unknown): void => {
  vi.stubGlobal("fetch", vi.fn((input: string) => Promise.resolve(input.startsWith("/api/state") ? json(state(windows)) : json({ ok: false }, 404))));
  render(<QueryClientProvider client={new QueryClient()}><Board /></QueryClientProvider>);
};

describe("how much of each 5-hour window was used", () => {
  it("shows one number on the top line, and each account's windows behind it", async () => {
    app(figures);
    const share = `${String(Math.round((figures.share ?? 0) * 100))}%`;
    fireEvent.click(await screen.findByRole("button", { name: `5-hour windows: ${share} busy` }));
    for (const a of figures.accounts) {
      const chart = screen.getByRole("list", { name: `Windows of ${a.name}` });
      expect(within(chart).getAllByRole("listitem")).toHaveLength(a.windows.length);
    }
    expect(screen.getByRole("listitem", { name: /a session ran 4.5 of 4.67 h with work queued; 95% of the limit used/ })).not.toBeNull();
  });

  it("shows a dash when nothing was queued", async () => {
    app({ ...figures, share: null });
    expect(await screen.findByRole("button", { name: "5-hour windows: – busy" })).not.toBeNull();
  });
});
