import { readFileSync } from "node:fs";
import { join } from "node:path";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { addLinks } from "@sb-hub/contract";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLink } from "@/lib/link.ts";
import { Board } from "./Board.tsx";

/** What the real hub answered with a chat joined in the main folder and a ticket built in a worktree. `loose`: that
 * chat in charge of no map, so it is listed with the chats. */
const state = (loose = false): unknown => {
  const fx = JSON.parse(readFileSync(join(import.meta.dirname, "../../../contract/fixtures/state-branches.json"), "utf8")) as { route: string; body: { charge?: Record<string, string>; agents: Record<string, { map?: string }> } };
  if (loose) {
    delete fx.body.charge;
    delete fx.body.agents["sess-1"]?.map;
  }
  return addLinks(fx.route as "GET /api/state", fx.body, { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} });
};
const json = (body: unknown, status = 200): Response => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

beforeEach(() => {
  vi.stubGlobal("matchMedia", (q: string) => ({ matches: false, media: q, addEventListener: () => undefined, removeEventListener: () => undefined }));
  vi.stubGlobal("ResizeObserver", class { observe(): void { /* nothing */ } unobserve(): void { /* nothing */ } disconnect(): void { /* nothing */ } });
});
afterEach(() => {
  vi.unstubAllGlobals();
});

const must = (el: HTMLElement | null | undefined): HTMLElement => {
  if (!el) throw new Error("not on the page");
  return el;
};
const app = (view: "run" | "history", loose = false): void => {
  vi.stubGlobal("fetch", vi.fn((input: string) => Promise.resolve(input.startsWith("/api/state") ? json(state(loose)) : json({ ok: false }, 404))));
  setLink({ view, rt: "maps" });
  render(<QueryClientProvider client={new QueryClient()}><Board /></QueryClientProvider>);
};
/** The branch line of an element: its words and whether the Tabler git-branch icon leads it. */
const branchIn = (el: HTMLElement): { words: string; icon: boolean } => {
  const tag = within(el).getByTestId("branch");
  return { words: tag.textContent, icon: tag.querySelector("svg.tabler-icon-git-branch") !== null };
};

describe("the branch each agent works in", () => {
  it("stands on the run row, with the git-branch icon", async () => {
    app("run");
    const [block] = await screen.findAllByTestId("map-block");
    const row = must(block).querySelector<HTMLElement>('li[data-key="repo/one#3"]');
    expect(branchIn(must(row))).toEqual({ words: "Branch: sb/one-3", icon: true });
  });

  it("stands on the Now card, with the git-branch icon", async () => {
    app("history");
    const list = await screen.findByRole("list", { name: "Running now" });
    const card = list.querySelector<HTMLElement>('li[data-key="repo/one#3"]');
    expect(branchIn(must(card))).toEqual({ words: "Branch: sb/one-3", icon: true });
  });

  it("names the main folder for a joined chat that works there", async () => {
    app("history", true);
    const chats = await screen.findByTestId("other-chats");
    expect(branchIn(chats)).toEqual({ words: "Branch: main folder · main", icon: true });
  });
});
