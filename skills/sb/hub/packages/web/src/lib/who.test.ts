import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { addLinks, State, type Stage } from "@sb-hub/contract";
import { who } from "./who.ts";

const FIX = join(import.meta.dirname, "../../../contract/fixtures");
/** A recorded state: an exchange's answer (state.json) or the bare body (night/state.json). */
const read = (name: string): State => {
  const file = JSON.parse(readFileSync(join(FIX, name), "utf8")) as { body?: unknown };
  // the server adds each item's links as it serves the state (links.ts): added here the same way
  return State.parse(addLinks("GET /api/state", file.body ?? file, { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} }));
};
const state = read("state.json");
const item = state.queue.items.find((i) => i.kind === "ticket");
if (item === undefined) throw new Error("state.json has no ticket");
const on = (runner: string | null, model: string | null) => who(state.installed, { ...item, runner: runner ?? undefined, model });

describe("who runs a ticket, from the hub's recorded state", () => {
  it("names program and model for a Claude, a Codex and an Antigravity item", () => {
    expect(on("main", "sonnet")).toEqual({ kind: "claude", program: "Claude Code", model: "sonnet" });
    expect(on("codex", "opus")).toEqual({ kind: "codex", program: "Codex", model: "gpt-6.3-astra" });
    expect(on("agy", "sonnet")).toEqual({ kind: "agy", program: "Antigravity", model: "gemini-4-neon-medium" });
  });

  it("names no program with no runner yet", () => {
    expect(who(state.installed, item)).toEqual({ kind: null, program: null, model: null });
    expect(on(null, "opus")).toEqual({ kind: null, program: null, model: "opus" });
  });

  it("keeps the tier for a runner that is not installed any more", () => {
    expect(on("gone", "opus")).toEqual({ kind: null, program: null, model: "opus" });
  });

  it("takes the exact name of this try's worker over the tier, once the hub records it", () => {
    const stage = (s: Stage["state"], n: number, exact?: string): Stage => ({ state: s, at: 1, try: n, note: "", ...(exact === undefined ? {} : { exact }) });
    const of = (stages: Stage[]) => who(state.installed, { runner: "main", model: "opus", stages }).model;
    expect(of([stage("running", 1, "claude-opus-5-6"), stage("review", 1, "claude-fable-5-2")])).toBe("claude-opus-5-6");
    // queued again: the last try's model is not this one's
    expect(of([stage("running", 1, "claude-opus-5-6"), stage("queued", 2)])).toBe("opus");
  });

  it("reads a ticket a real hub ran", () => {
    const night = read("night/state.json");
    const ran = night.queue.items.find((i) => i.key === "repo/one#1");
    if (ran === undefined) throw new Error("the recorded night has no repo/one#1");
    expect(who(night.installed, ran)).toEqual({ kind: "claude", program: "Claude Code", model: "opus" });
  });
});
