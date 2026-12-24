import { readFileSync } from "node:fs";
import { join } from "node:path";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { addLinks } from "@sb-hub/contract";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { bundleOf } from "@/lib/bundle.ts";
import { Board } from "./Board.tsx";
import { setLink } from "@/lib/link.ts";

/**
 * The hub's own answers (ticket 118): a bundle of three as tests/test_hub_runner.py BundleTest recorded it queued,
 * running, and judged (one landed, two back in the queue); the ticket list the contract test recorded names the same
 * repo/one tickets A, B and C.
 */
const dir = join(import.meta.dirname, "../../../contract/fixtures");
const ctx = { exists: () => false, real: (p: string) => p, findTicket: () => null, runs: {} };
const state = (name: string): unknown => addLinks("GET /api/state", JSON.parse(readFileSync(join(dir, "state", name), "utf8")), ctx);
const tickets = (): unknown => {
  const fx = JSON.parse(readFileSync(join(dir, "tickets.json"), "utf8")) as { route: string; body: unknown };
  return addLinks(fx.route as "GET /api/tickets", fx.body, ctx);
};
const json = (body: unknown, status = 200): Response => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

beforeEach(() => {
  vi.stubGlobal("matchMedia", (q: string) => ({ matches: false, media: q, addEventListener: () => undefined, removeEventListener: () => undefined }));
  vi.stubGlobal("ResizeObserver", class { observe(): void { /* nothing */ } unobserve(): void { /* nothing */ } disconnect(): void { /* nothing */ } });
});
afterEach(() => {
  vi.unstubAllGlobals();
});

const app = (name: string, rt: "running" | "queue"): void => {
  vi.stubGlobal("fetch", vi.fn((input: string) =>
    Promise.resolve(input.startsWith("/api/state") ? json(state(name)) : input.startsWith("/api/tickets") ? json(tickets()) : json({ ok: false }, 404))));
  // a running bundle shows on Run's Running tab, a queued one on its Queue tab
  setLink({ view: "run", rt });
  render(<QueryClientProvider client={new QueryClient()}><Board /></QueryClientProvider>);
};

/** The bundle rows of Run's Running tab, or of its queue: [title, [ticket title, state][]] each. */
const rows = (section: "Running" | "Queued"): [string, [string, string][]][] => {
  act(() => { setLink({ rt: section === "Running" ? "running" : "queue" }); });
  const box = screen.getByTestId(section === "Running" ? "run-running" : "queue-line");
  return within(box).queryAllByTestId("bundle").map((b) => [
    b.querySelector("summary")?.textContent ?? "",
    within(b).getAllByTestId("bundle-ticket").map((l): [string, string] => [within(l).getAllByRole("button")[0]?.textContent ?? "", l.dataset.state ?? ""]),
  ]);
};

describe("a bundle on the board (ticket 118)", () => {
  it("queued: one row named for the bundle, three ticket lines inside, each waiting", async () => {
    app("bundle-queued.json", "queue");
    await screen.findAllByTestId("bundle");
    expect(screen.getByRole("region", { name: "Queued" }).querySelectorAll(":scope > ol > li").length).toBe(1);
    expect(rows("Queued")).toEqual([["trio · 3 tickets", [["A", "waiting"], ["B", "waiting"], ["C", "waiting"]]]]);
  });

  it("running: one row in Running, its tickets working", async () => {
    app("bundle-running.json", "running");
    await screen.findAllByTestId("bundle");
    expect(rows("Running")).toEqual([["trio · 3 tickets", [["A", "working"], ["B", "working"], ["C", "working"]]]]);
    expect(rows("Queued")).toEqual([]);
  });

  it("judged: the first landed, the two after it back in the queue, and a ticket's title opens its sheet", async () => {
    app("bundle-judged.json", "running");
    const b = (await screen.findAllByTestId("bundle"))[0];
    if (b === undefined) throw new Error("no bundle row");
    expect(rows("Running")).toEqual([["trio · 3 tickets", [["A", "landed"], ["B", "back in queue"], ["C", "back in queue"]]]]);
    // the hub's why on a line that went back is its badge's tooltip
    expect(within(b).getByText("back in queue", { selector: "[title*='worker ended before it']" })).not.toBeNull();
    fireEvent.click(within(b).getByRole("button", { name: "B" }));
    expect(new URLSearchParams(window.location.search).get("t")).toBe("repo/one#2");
  });
});

describe("bundleOf", () => {
  const item = (name: string) => (state(name) as { queue: { items: Parameters<typeof bundleOf>[0][] } }).queue.items[0];
  it("is null for a single item, and reads a dropped ticket from the hub's `gone`", () => {
    const one = item("bundle-queued.json");
    if (one?.kind !== "ticket") throw new Error("not a ticket");
    const single = structuredClone(one);
    delete single.bundle;
    expect(bundleOf(single)).toBeNull();
    const left = { ...one, bundle: { name: "trio", keys: ["repo/one#1", "repo/one#2"], done: [{ key: "repo/one#2", gone: "resolved since it was queued" }] } };
    expect(bundleOf(left)?.tickets.map((t) => t.state)).toEqual(["waiting", "dropped"]);
  });
});
