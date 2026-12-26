import { readFileSync } from "node:fs";
import { join } from "node:path";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { addLinks, type LinkContext, type MapRoute, type State } from "@sb-hub/contract";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { readLink, setLink } from "@/lib/link.ts";
import { Board } from "./Board.tsx";

/** What a real hub answered (tests/test_contract_fixtures.py): the night's state and ticket list, and the map route of
 * repo/one with 12.5 minutes on B's note. The links between the maps are added here, in the route's own shape. */
const recorded = (name: string): { body?: unknown } => JSON.parse(readFileSync(join(import.meta.dirname, "../../../contract/fixtures", name), "utf8")) as { body?: unknown };
const bare: LinkContext = { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} };
const json = (body: unknown, status = 200): Response => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const blocker = (map: string, num: number, title: string): MapRoute["tickets"][number]["blocked_by"][number] => ({ map, num, title, status: "open" });
const one = recorded("map.json").body as MapRoute;
const two: MapRoute = { ...(recorded("night/map.json") as unknown as MapRoute), map: "repo/two", title: "Two" };
const retitled = (m: MapRoute, num: number, title: string, blocked_by: MapRoute["tickets"][number]["blocked_by"]): void => {
  const t = m.tickets.find((x) => x.num === num);
  if (t === undefined) throw new Error(`no ticket ${String(num)}`);
  Object.assign(t, { title, blocked_by });
};
retitled(two, 1, "Far blocker", []);
retitled(two, 2, "Far follower", [blocker("repo/one", 2, "B")]);
retitled(one, 2, "B", [blocker("repo/one", 1, "A"), blocker("repo/two", 1, "Far blocker")]);
retitled(one, 3, "C", [blocker("repo/one", 2, "B")]);

/** Seconds from B's last start to its end. */
let span = 0;
beforeEach(() => {
  vi.stubGlobal("matchMedia", (q: string) => ({ matches: false, media: q, addEventListener: () => undefined, removeEventListener: () => undefined }));
  vi.stubGlobal("ResizeObserver", class { observe(): void { /* nothing */ } unobserve(): void { /* nothing */ } disconnect(): void { /* nothing */ } });
  vi.stubGlobal("fetch", vi.fn((input: string) => {
    if (input.startsWith("/api/state")) {
      const s = addLinks("GET /api/state", recorded("night/state.json"), bare) as State;
      const b = s.queue.items.find((i) => i.key === "repo/one#2");
      if (b === undefined) throw new Error("no B recorded");
      b.ended = (b.started ?? 0) + span;
      s.queue.items.push({ ...b, key: "repo/two#2", title: "Far follower" });
      return Promise.resolve(json(s));
    }
    if (input.startsWith("/api/tickets")) return Promise.resolve(json(addLinks("GET /api/tickets", recorded("night/tickets.json"), bare)));
    if (input.startsWith("/api/nights")) return Promise.resolve(json(recorded("night/nights.json")));
    if (input.startsWith("/api/map?")) {
      const map = new URL(input, "http://x").searchParams.get("map");
      const route = map === "repo/one" ? one : map === "repo/two" ? two : null;
      return Promise.resolve(route === null ? json({ ok: false }, 404) : json(addLinks("GET /api/map", route, bare)));
    }
    return Promise.resolve(json({ ok: false, error: "not in this test" }, 404));
  }));
});
afterEach(() => {
  vi.unstubAllGlobals();
  setLink({ t: "" });
});

const open = (seconds: number): void => {
  span = seconds;
  setLink({ t: "repo/one#2" });
  render(<QueryClientProvider client={new QueryClient()}><Board /></QueryClientProvider>);
};
const rows = async (name: string, count: number): Promise<HTMLElement[]> => {
  const list = await within(await screen.findByRole("dialog")).findByRole("region", { name });
  await vi.waitFor(() => { expect(within(list).getAllByRole("button").filter((b) => b.textContent.includes("Far")).length).toBeGreaterThan(0); });
  const all = within(list).getAllByRole("button");
  expect(all).toHaveLength(count);
  return all;
};

describe("a ticket's panel", () => {
  it("lists what it needs and what it unblocks, from two maps, with the minutes and the other map's name", async () => {
    open(3600);
    const [a, far] = await rows("Needs", 2);
    expect(a?.textContent).toContain("A");
    expect(a?.textContent).not.toContain("Two");
    expect(a?.textContent).not.toContain("not in this run");
    expect(far?.textContent).toContain("Far blocker");
    expect(far?.textContent).toContain("Two");
    expect(far?.textContent).toContain("not in this run");
    const [c, follower] = await rows("Unblocks", 2);
    expect(c?.textContent).toContain("C");
    expect(c?.textContent).toContain("not in this run");
    expect(follower?.textContent).toContain("Far follower");
    expect(follower?.textContent).toContain("done");
    expect(follower?.textContent).toContain("Two");
    const work = screen.getByTestId("work-time");
    expect(work.textContent).toContain("13 minof work");
    expect(work.textContent).toContain("1 h from start to finish, so 47 min was checks, review and waiting.");
    if (follower === undefined) throw new Error("no row");
    fireEvent.click(follower);
    expect(readLink(window.location.search).t).toBe("repo/two#2");
  });

  it("leaves the start-to-finish line out when the work is longer than that time", async () => {
    open(60); // a new try reset the start
    await rows("Needs", 2);
    const work = screen.getByTestId("work-time");
    expect(work.textContent).toBe("13 minof work");
  });
});
