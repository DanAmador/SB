import { readFileSync } from "node:fs";
import { join } from "node:path";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { addLinks, type State } from "@sb-hub/contract";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Board } from "./Board.tsx";

const json = (body: unknown, status = 200): Response =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const fixture = (name: string): { route: string; status: number; body: unknown } =>
  JSON.parse(readFileSync(join(import.meta.dirname, "../../../contract/fixtures", name), "utf8")) as {
    route: string;
    status: number;
    body: unknown;
  };

/** Real hub state fixture with optional mutations (running count, landing lock). */
function stateWith(opts: { running?: number; landingLock?: string } = {}): State {
  const fx = fixture("state.json");
  const body = structuredClone(fx.body) as {
    locks: Record<string, { by: string; at: number }>;
    queue: { items: { kind: string; state: string }[] };
  };
  let n = 0;
  for (const i of body.queue.items) {
    if (opts.running !== undefined && n < opts.running) {
      i.state = "running";
      n++;
    }
  }
  if (opts.landingLock !== undefined) {
    body.locks[opts.landingLock] = { by: "integrator", at: 1794528000 };
  }
  return addLinks("GET /api/state", body, { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} }) as State;
}

beforeEach(() => {
  vi.stubGlobal("matchMedia", (q: string) => ({ matches: false, media: q, addEventListener: () => undefined, removeEventListener: () => undefined }));
  vi.stubGlobal("ResizeObserver", class { observe(): void { /* nothing */ } unobserve(): void { /* nothing */ } disconnect(): void { /* nothing */ } });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function renderBoard(): void {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <Board />
    </QueryClientProvider>,
  );
}

describe("the toolbar Restart button", () => {
  it("asks once with the running worker count, shows Restarting… until /api/state answers again, then shows the before/after line", async () => {
    const before = stateWith({ running: 2 });
    const after = stateWith({ running: 2 });
    const restartFx = fixture("restart.json").body as { ok: true; items: number; running: number };
    const posts: { url: string; body: unknown }[] = [];
    let stateCalls = 0;
    let hubDown = false;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: string, init?: RequestInit) => {
        if (init?.method === "POST" && input === "/api/restart") {
          posts.push({ url: input, body: JSON.parse(typeof init.body === "string" ? init.body : "{}") });
          hubDown = true;
          return Promise.resolve(json({ ...restartFx, items: before.queue.items.length, running: 2 }));
        }
        if (input.startsWith("/api/state")) {
          stateCalls++;
          if (hubDown) {
            // Fail once while restarting, then come back up on the next poll.
            hubDown = false;
            return Promise.resolve(json({ ok: false, error: "hub down" }, 503));
          }
          return Promise.resolve(json(stateCalls <= 1 ? before : after));
        }
        return Promise.resolve(json({ ok: false }, 404));
      }),
    );

    renderBoard();
    // The first board render in this file is cold: on a loaded machine it outruns the 1 s default.
    const trigger = await screen.findByRole("button", { name: "Restart" }, { timeout: 5000 });
    fireEvent.click(trigger);

    // Confirm popover asks once with the worker count.
    expect(await screen.findByText("Restart the hub?")).not.toBeNull();
    expect(screen.getByText("2 workers keep running.")).not.toBeNull();

    // Confirming posts to /api/restart and shows Restarting…
    fireEvent.click(screen.getByRole("button", { name: "Restart hub" }));
    expect(await screen.findByRole("button", { name: "Restarting…" })).not.toBeNull();
    expect(posts).toEqual([{ url: "/api/restart", body: {} }]);

    // Once /api/state answers again, shows the one-line before/after summary.
    const n = before.queue.items.length;
    await screen.findByText(
      `Hub restarted: ${String(n)} queue items, 2 running (was ${String(n)} items, 2 running).`,
      undefined,
      { timeout: 5000 },
    );
    expect(await screen.findByRole("button", { name: "Restart" })).not.toBeNull();
  }, 15000);

  it("during a landing lock, says so and lets the owner confirm a second time to force restart", async () => {
    const locked = stateWith({ running: 1, landingLock: "land:repo" });
    const restartFx = fixture("restart.json").body as { ok: true; items: number; running: number };
    const posts: { url: string; body: unknown }[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn((input: string, init?: RequestInit) => {
        if (init?.method === "POST" && input === "/api/restart") {
          posts.push({ url: input, body: JSON.parse(typeof init.body === "string" ? init.body : "{}") });
          return Promise.resolve(json({ ...restartFx, items: locked.queue.items.length, running: 1 }));
        }
        if (input.startsWith("/api/state")) {
          return Promise.resolve(json(locked));
        }
        return Promise.resolve(json({ ok: false }, 404));
      }),
    );

    renderBoard();
    fireEvent.click(await screen.findByRole("button", { name: "Restart" }));

    expect(await screen.findByText("Landing in progress")).not.toBeNull();
    expect(screen.getByText(/land:repo/)).not.toBeNull();

    // Second confirm forces the restart.
    fireEvent.click(screen.getByRole("button", { name: "Restart anyway" }));
    await waitFor(() => {
      expect(posts).toEqual([{ url: "/api/restart", body: { force: true } }]);
    });
  });

  it("handles a 409 landing-in-progress response from the server by offering Wait and Restart anyway", async () => {
    const clean = stateWith({ running: 1 });
    const landing409 = fixture("restart-landing.json").body;
    const posts: { url: string; body: unknown }[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn((input: string, init?: RequestInit) => {
        if (init?.method === "POST" && input === "/api/restart") {
          const body = JSON.parse(typeof init.body === "string" ? init.body : "{}") as { force?: boolean };
          posts.push({ url: input, body });
          if (body.force !== true) {
            return Promise.resolve(json(landing409, 409));
          }
          return Promise.resolve(json({ ok: true, items: clean.queue.items.length, running: 1 }));
        }
        if (input.startsWith("/api/state")) {
          return Promise.resolve(json(clean));
        }
        return Promise.resolve(json({ ok: false }, 404));
      }),
    );

    renderBoard();
    fireEvent.click(await screen.findByRole("button", { name: "Restart" }));
    fireEvent.click(await screen.findByRole("button", { name: "Restart hub" }));

    // Server returned 409 -> popover switches to Landing in progress.
    expect(await screen.findByText("Landing in progress")).not.toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Restart anyway" }));
    await waitFor(() => {
      expect(posts).toEqual([
        { url: "/api/restart", body: {} },
        { url: "/api/restart", body: { force: true } },
      ]);
    });
  });

  it("on the service's hub, says what the restart waits for and reports the restart once a new hub holds the queue", async () => {
    const withHolder = (holder: string, waits: string | null): State => {
      const s = stateWith({ running: 1 });
      return {
        ...s,
        queue_lock: { mine: true, holder },
        queue: { ...s.queue, ...(waits === null ? {} : { hub_update: { changes: 1, waits, since: 1794528000 } }) },
      };
    };
    const safe = fixture("restart-safe.json").body as { ok: true; items: number; running: number; waits: string };
    let restarted = false;
    const posts: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((input: string, init?: RequestInit) => {
        if (init?.method === "POST" && input === "/api/restart") {
          posts.push(JSON.parse(typeof init.body === "string" ? init.body : "{}"));
          return Promise.resolve(json({ ...safe, waits: "the Unity stage of r/m#7" }));
        }
        if (input.startsWith("/api/state")) {
          return Promise.resolve(json(restarted ? withHolder("pid 2", null) : withHolder("pid 1", "the Unity stage of r/m#7")));
        }
        return Promise.resolve(json({ ok: false }, 404));
      }),
    );

    renderBoard();
    fireEvent.click(await screen.findByRole("button", { name: "Restart" }));
    fireEvent.click(await screen.findByRole("button", { name: "Restart hub" }));
    await screen.findByText("Restart asked: the hub restarts once the Unity stage of r/m#7 ends. Workers keep running.");
    expect(posts).toEqual([{}]);

    // The button stays open to a forced restart while it waits, and names the wait.
    fireEvent.click(await screen.findByRole("button", { name: "Restart asked" }));
    expect(await screen.findByText("It waits for the Unity stage of r/m#7 to end, so nothing is cut. Workers keep running.")).not.toBeNull();
    expect(screen.getByRole("button", { name: "Restart now" })).not.toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Close" }));

    restarted = true; // a new hub process holds the queue lock
    const n = stateWith().queue.items.length; // an earlier test's notice may still be up: match this one's numbers
    await screen.findByText(
      `Hub restarted: ${String(n)} queue items, 1 running (was ${String(safe.items)} items, ${String(safe.running)} running).`,
      undefined,
      { timeout: 8000 },
    );
    expect(await screen.findByRole("button", { name: "Restart" })).not.toBeNull();
  }, 20000);
});
