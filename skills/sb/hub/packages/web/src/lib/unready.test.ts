/** Tickets with no checks and with no Done when, as the real hub sends them (tests/test_contract_fixtures.py records
 * contract/fixtures/unready/ from a throwaway hub). */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { MapRoute, Tickets, addLinks, type RouteName, type State, type TicketRow } from "@sb-hub/contract";
import { mapTake, openState, rowOfMapTicket, ticketIndex, type Live, type TicketIndex } from "./board.ts";
import { countsLine, layoutMap, stateCounts } from "./map.ts";

const recorded = (file: string, route: RouteName): unknown => {
  const { body } = JSON.parse(readFileSync(join(import.meta.dirname, "../../../contract/fixtures/unready", file), "utf8")) as { body: unknown };
  return addLinks(route, body, { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} });
};
const tickets: TicketRow[] = Tickets.parse(recorded("tickets.json", "GET /api/tickets"));
const route = MapRoute.parse(recorded("map.json", "GET /api/map"));
const indexOf = (rows: readonly TicketRow[]): TicketIndex => ticketIndex(rows, { queue: { items: [] } as unknown as State["queue"] });
const ix = indexOf(tickets);
const live: Live = { queued: [], running: new Set() };
const row = (title: string): TicketRow => {
  const t = tickets.find((x) => x.map === "repo/bare" && x.title === title);
  if (t === undefined) throw new Error(`no recorded row ${title}`);
  return t;
};
const mapTicket = (title: string): (typeof route.tickets)[number] => {
  const t = route.tickets.find((x) => x.title === title);
  if (t === undefined) throw new Error(`no recorded ticket ${title}`);
  return t;
};

describe("a ticket with no checks", () => {
  it("shows no checks, not stuck, in the table and on the map", () => {
    expect(row("No checks").checks).toEqual([]);
    expect(openState(row("No checks"), ix, live).state).toBe("no checks");
    expect(rowOfMapTicket(route.map, route.title, false, mapTicket("No checks"), ix, live).state).toBe("no checks");
    expect(layoutMap(route, false, ix.byKey).nodes.find((n) => n.title === "No checks")?.state).toBe("no checks");
  });
});

describe("a ticket with no Done when", () => {
  it("shows no Done when, not stuck, in the table and on the map", () => {
    expect(row("No Done when").state).toBe("not ready");
    expect(openState(row("No Done when"), ix, live).state).toBe("no Done when");
    expect(rowOfMapTicket(route.map, route.title, false, mapTicket("No Done when"), ix, live).state).toBe("no Done when");
    expect(layoutMap(route, false, ix.byKey).nodes.find((n) => n.title === "No Done when")?.state).toBe("no done when");
  });

  it("is counted by name in the map's head", () => {
    expect(countsLine(stateCounts(layoutMap(route, false, ix.byKey).nodes))).toBe("1 without checks · 1 with no Done when");
  });
});

describe("Queue this map", () => {
  it("takes what the hub queued: the ticket with no checks, not the one with no Done when", () => {
    const { request, body } = JSON.parse(readFileSync(join(import.meta.dirname, "../../../contract/fixtures/unready/queue-map.json"), "utf8")) as { request: { map: string }; body: { left_out: { key: string }[] } };
    expect(mapTake(request.map, tickets, ix)).toEqual([`repo/bare#${String(row("No checks").num)}`]);
    expect(body.left_out.map((x) => x.key)).toEqual([`repo/bare#${String(row("No Done when").num)}`]);
  });

  it("takes nothing, so is off, when every ticket would be skipped", () => {
    const only = [row("No Done when")];
    expect(mapTake("repo/bare", only, indexOf(only))).toEqual([]);
  });

  it("takes a ticket behind one it takes, not one behind a ticket it leaves out", () => {
    // the recorded rows, the second one made to wait on the first as the hub words it
    const after = (first: TicketRow): TicketRow => ({ ...row("No checks"), num: 99, state: "blocked", blocked_by_open: [first.num] });
    const good = [row("No checks"), after(row("No checks"))];
    expect(mapTake("repo/bare", good, indexOf(good))).toHaveLength(2);
    const bad = [row("No Done when"), after(row("No Done when"))];
    expect(mapTake("repo/bare", bad, indexOf(bad))).toEqual([]);
  });
});
