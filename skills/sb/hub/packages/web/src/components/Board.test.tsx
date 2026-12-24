import { readFileSync } from "node:fs";
import { join } from "node:path";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { addLinks } from "@sb-hub/contract";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Board } from "./Board.tsx";

/** The state the hub itself wrote in its contract test (packages/contract/fixtures), with the TypeScript server's links added. */
const real = (name: string): unknown => {
  const fx = JSON.parse(readFileSync(join(import.meta.dirname, "../../../contract/fixtures", name), "utf8")) as { route: string; body: unknown };
  return addLinks(fx.route as "GET /api/state", fx.body, { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} });
};
const json = (body: unknown, status = 200): Response => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

beforeEach(() => {
  // jsdom has neither; the board reads the window's width and watches its own size
  vi.stubGlobal("matchMedia", (q: string) => ({ matches: false, media: q, addEventListener: () => undefined, removeEventListener: () => undefined }));
  vi.stubGlobal("ResizeObserver", class { observe(): void { /* nothing to watch */ } unobserve(): void { /* nothing */ } disconnect(): void { /* nothing */ } });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function app(): void {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <Board />
    </QueryClientProvider>,
  );
}

describe("the board's first state read", () => {
  it("fails once, then succeeds: the board shows and the offline line never appears", async () => {
    let states = 0;
    const offline = vi.fn();
    const fetchMock = vi.fn((input: string) => {
      if (input.startsWith("/api/state")) {
        states++;
        return Promise.resolve(states === 1 ? json({ ok: false }, 503) : json(real("state.json")));
      }
      return Promise.resolve(json({ ok: false }, 404));
    });
    vi.stubGlobal("fetch", fetchMock);
    app();
    const watch = new MutationObserver(() => {
      if (screen.queryByText(/The hub is not answering/) !== null) offline();
    });
    watch.observe(document.body, { childList: true, subtree: true, characterData: true });
    await waitFor(() => { expect(screen.queryByTestId("home-list")).not.toBeNull(); }, { timeout: 4000 });
    watch.disconnect();
    // At least the failed read and one more: at load 45 the board's poll had already read a third time (2026-12-07).
    expect(states).toBeGreaterThanOrEqual(2);
    expect(offline).not.toHaveBeenCalled();
    expect(screen.queryByText(/The hub is not answering/)).toBeNull();
  });

  it("after the hub is gone for a while, the board comes back by itself within 10 s", async () => {
    let up = false;
    const fetchMock = vi.fn((input: string) => Promise.resolve(input.startsWith("/api/state") && up ? json(real("state.json")) : json({ ok: false }, 503)));
    vi.stubGlobal("fetch", fetchMock);
    app();
    await screen.findByText(/The hub is not answering/, undefined, { timeout: 4000 });
    up = true;
    await waitFor(() => { expect(screen.queryByTestId("home-list")).not.toBeNull(); }, { timeout: 10000 });
  }, 20000);
});

describe("a hub that is down (ticket 287)", () => {
  it("shows why when the phone page's server says it: its 502 answer's 'hub down: <why>'", async () => {
    // the answer sbhub_lan.py gives when the hub does not answer (tests/test_hub_runner.py HubDownTest)
    const why = "Error [ERR_MODULE_NOT_FOUND]: Cannot find package 'hono' imported from /hub/packages/server/src/app.ts";
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(json({ ok: false, down: true, error: `hub down: ${why}` }, 502))));
    app();
    await screen.findByText(/The hub is not answering/, undefined, { timeout: 4000 });
    expect(await screen.findByText(`Hub down: ${why}`, undefined, { timeout: 4000 })).not.toBeNull();
  });

  it("says nothing more when the answer gives no reason", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(json({ ok: false }, 503))));
    app();
    await screen.findByText(/The hub is not answering/, undefined, { timeout: 4000 });
    expect(screen.queryByText(/Hub down:/)).toBeNull();
  });
});

describe("a field the page does not expect", () => {
  /** The hub's own recorded state with one lock's holder changed to null, as the server passes it on. */
  const odd = (): unknown => {
    const s = real("state.json") as { locks: Record<string, object> };
    return { ...s, locks: { "port:5173": { at: 1794528000, by: null } } };
  };

  it("with the header: the board still draws and a quiet banner names the field", async () => {
    vi.stubGlobal("fetch", vi.fn((input: string) => Promise.resolve(input.startsWith("/api/state")
      ? new Response(JSON.stringify(odd()), { status: 200, headers: { "Content-Type": "application/json", "X-Hub-Problem": "locks.port:5173.by" } })
      : json({ ok: false }, 404))));
    app();
    await waitFor(() => { expect(screen.queryByTestId("home-list")).not.toBeNull(); }, { timeout: 4000 });
    expect(screen.getByText("the hub sent something this page does not know: locks.port:5173.by")).not.toBeNull();
    expect(screen.queryByText(/The hub is not answering/)).toBeNull();
  });

  it("with no header: no banner", async () => {
    vi.stubGlobal("fetch", vi.fn((input: string) => Promise.resolve(input.startsWith("/api/state") ? json(real("state.json")) : json({ ok: false }, 404))));
    app();
    await waitFor(() => { expect(screen.queryByTestId("home-list")).not.toBeNull(); }, { timeout: 4000 });
    expect(screen.queryByText(/this page does not know/)).toBeNull();
  });
});

describe("the age of the ticket list (ticket 356)", () => {
  /** The hub's own recorded state, its `tickets_read` replaced: the page's clock is the state's `now`. */
  const at = (h: number, m: number): number => new Date(2026, 11, 22, h, m).getTime() / 1000;
  const show = async (read: object): Promise<void> => {
    const s = real("state.json") as object;
    vi.stubGlobal("fetch", vi.fn((input: string) => Promise.resolve(input.startsWith("/api/state") ? json({ ...s, now: at(21, 5), tickets_read: read }) : json({ ok: false }, 404))));
    app();
    await waitFor(() => { expect(screen.queryByTestId("home-list")).not.toBeNull(); }, { timeout: 4000 });
  };
  const hm = (sec: number): string => new Date(sec * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

  it("while the reads fail, one line says from when the list is and why", async () => {
    await show({ at: at(20, 50), failing_since: at(20, 51), why: "it took over 60 s" });
    const line = screen.getByTestId("tickets-read");
    expect(line.textContent).toBe(`The ticket list could not be read, trying again. Last read ${hm(at(20, 50))}.` + "The read failed: it took over 60 s");
    expect(line.getAttribute("role")).toBe("alert");
  });

  it("a hub that has read no list yet says that", async () => {
    await show({ at: null, failing_since: at(20, 51), why: "it took over 60 s" });
    expect(screen.getByTestId("tickets-read").textContent).toContain("The ticket list could not be read yet, trying again.");
  });

  it("after a good read the line is gone", async () => {
    await show({ at: at(21, 4), failing_since: null, why: null });
    expect(screen.queryByTestId("tickets-read")).toBeNull();
  });
});

describe("a state that has not changed (ticket 279)", () => {
  it("asks with the last ETag, and on the hub's 304 keeps the board it has", async () => {
    const asked: (string | null)[] = [];
    vi.stubGlobal("fetch", vi.fn((input: string, init?: RequestInit) => {
      if (!input.startsWith("/api/state")) return Promise.resolve(json({ ok: false }, 404));
      const tag = new Headers(init?.headers).get("If-None-Match");
      asked.push(tag);
      // as hub_http.py answers: the state with its tag, then 304 with no body to a request carrying it
      if (tag === '"v1"') return Promise.resolve(new Response(null, { status: 304, headers: { ETag: '"v1"' } }));
      return Promise.resolve(new Response(JSON.stringify(real("state.json")), { headers: { "Content-Type": "application/json", ETag: '"v1"' } }));
    }));
    app();
    await waitFor(() => { expect(screen.queryByTestId("home-list")).not.toBeNull(); }, { timeout: 4000 });
    const shown = screen.getByTestId("home-list").textContent;
    await waitFor(() => { expect(asked.filter((t) => t === '"v1"').length).toBeGreaterThanOrEqual(2); }, { timeout: 8000 });
    expect(asked[0]).toBeNull();
    expect(screen.getByTestId("home-list").textContent).toBe(shown);
    expect(screen.queryByText(/The hub is not answering/)).toBeNull();
  }, 20000);
});
