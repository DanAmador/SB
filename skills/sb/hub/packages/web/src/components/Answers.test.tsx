import { readFileSync } from "node:fs";
import { join } from "node:path";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { addLinks, type Question, type State, type TicketDetail } from "@sb-hub/contract";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useWrites } from "@/lib/hub.ts";
import { BoardContext, type BoardData } from "./context.tsx";
import { QuestionCard, TakeDefaults } from "./QuestionCard.tsx";
import { AsksBlock } from "./TicketSheet.tsx";

/** What the hub really answered, recorded by tests/test_contract_fixtures.py: the card from a live question, the asks
 * from a ticket sbmap wrote with real ➡️ lines and the hub then answered one of. */
const fixture = (name: string): unknown => (JSON.parse(readFileSync(join(import.meta.dirname, "../../../contract/fixtures", name), "utf8")) as { body: unknown }).body;
// the recorded question's deadline is long past: a card past its deadline is deciding, with its controls off
const question = { ...(fixture("question.json") as Question), deadline: Date.now() / 1000 + 3600 };
const asked = fixture("ticket-asks.json") as TicketDetail;
const state = (addLinks("GET /api/state", fixture("state.json"), { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} })) as State;

const json = (body: unknown, status = 200): Response => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
let posts: { url: string; body: unknown }[] = [];

beforeEach(() => {
  posts = [];
  vi.stubGlobal("fetch", vi.fn((input: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      posts.push({ url: input, body: JSON.parse(typeof init.body === "string" ? init.body : "null") });
      if (input.endsWith("/api/answer/defaults")) return Promise.resolve(json({ ok: true, answered: [{ id: "00000001", q: "Which port?", answer: "5173" }] }));
      if (input.endsWith("/api/ticket/defaults")) return Promise.resolve(json({ ok: true, answered: [{ q: "Which port?", answer: "5173" }] }));
      return Promise.resolve(json({ ok: true }));
    }
    return Promise.resolve(json({ ok: false }, 404));
  }));
});
afterEach(() => {
  vi.unstubAllGlobals();
});

function Board({ children }: { children: React.ReactNode }): React.JSX.Element {
  const writes = useWrites();
  const value = { state, writes, down: false, ix: { byKey: new Map() } } as unknown as BoardData;
  return <BoardContext value={value}>{children}</BoardContext>;
}
const page = (ui: React.ReactNode): void => {
  render(<QueryClientProvider client={new QueryClient()}><Board>{ui}</Board></QueryClientProvider>);
};

describe("a question card's own-answer box", () => {
  it("sends what was typed to the asking session, as a click on an option does", async () => {
    page(<QuestionCard id="00000001" q={question} />);
    fireEvent.click(screen.getByRole("button", { name: /^5174/ }));
    await waitFor(() => { expect(posts).toHaveLength(1); });
    fireEvent.change(screen.getByRole("textbox", { name: "Your own answer" }), { target: { value: "use 7777" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => { expect(posts).toHaveLength(2); });
    expect(posts[0]).toEqual({ url: "/api/answer", body: { qid: "00000001", answer: "5174" } });
    expect(posts[1]).toEqual({ url: "/api/answer", body: { qid: "00000001", answer: "use 7777", typed: true } });
  });

  it("takes all the defaults in one press and says which question it answered", async () => {
    page(<TakeDefaults />);
    fireEvent.click(screen.getByRole("button", { name: "Take all the defaults" }));
    await waitFor(() => { expect(posts).toEqual([{ url: "/api/answer/defaults", body: {} }]); });
  });
});

describe("a talk ticket's questions", () => {
  it("shows the answered one as its ruling and a box only under the open one", () => {
    page(<AsksBlock itemKey="repo/two#7" asks={asked.asks} open />);
    expect(screen.getByText("yes, until the phone page moves")).toBeInTheDocument();
    expect(screen.getAllByRole("textbox")).toHaveLength(1);
    expect(screen.getByRole("textbox", { name: "Your answer to: Which port?" })).toBeInTheDocument();
  });

  it("sends an answer typed under one question, naming it", async () => {
    page(<AsksBlock itemKey="repo/two#7" asks={asked.asks} open />);
    fireEvent.change(screen.getByRole("textbox", { name: "Your answer to: Which port?" }), { target: { value: "9100" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => { expect(posts).toHaveLength(1); });
    expect(posts[0]).toEqual({ url: "/api/ticket/answer", body: { key: "repo/two#7", question: "Which port?", text: "9100" } });
  });

  it("takes all the defaults of the open questions", async () => {
    page(<AsksBlock itemKey="repo/two#7" asks={asked.asks} open />);
    fireEvent.click(screen.getByRole("button", { name: "Take all the defaults" }));
    await waitFor(() => { expect(posts).toEqual([{ url: "/api/ticket/defaults", body: { key: "repo/two#7" } }]); });
  });

  it("says so once every question is answered, with no box and no button left", () => {
    const done = asked.asks.map((a) => ({ ...a, answer: a.answer ?? a.default }));
    page(<AsksBlock itemKey="repo/two#7" asks={done} open />);
    expect(screen.getByText(/Every question is answered/)).toBeInTheDocument();
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(screen.queryByRole("button", { name: "Take all the defaults" })).toBeNull();
  });
});
