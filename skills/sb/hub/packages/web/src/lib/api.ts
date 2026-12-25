/**
 * The typed client: every call names a contract route, sends the body that route takes and parses the answer with
 * the route's own schema, so a field the hub renames fails here, loudly, instead of drawing nothing.
 */
import { noteProblem, PROBLEM_HEADER } from "./problem.ts";
import { ROUTES, addLinks, answerSchema, lenient, type RouteAnswer, type RouteBody, type RouteName } from "@sb-hub/contract";

/** The phone page lives under /v/<token>/ and the API under /v/<token>/api/; at /next/ the API is at /api/. */
const phone = /^\/v\/[^/]+(?=\/)/.exec(typeof location === "undefined" ? "" : location.pathname);
const BASE = phone?.[0] ?? "";

/** True on the LAN phone page (/v/<token>/). */
export const IN_PHONE = phone !== null;
/** True in the in-chat widget, whose host script sets the flag and answers /api/ reads itself (see sbhub_mcp.py). */
export const IN_WIDGET = typeof window !== "undefined" && "__SB_WIDGET__" in window;
/** The phone page and the widget change nothing on the hub; the phone page may restart the hub, the widget may answer a question. */
export const READONLY = IN_PHONE || IN_WIDGET;
const mayPost = (route: string): boolean =>
  !READONLY
  || (IN_PHONE && route === "POST /api/restart")
  || (IN_WIDGET && (route === "POST /api/answer" || route === "POST /api/answer/defaults"));

export class HubError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = "HubError";
  }
}

type GetRoute = Extract<RouteName, `GET ${string}`>;
type PostRoute = Extract<RouteName, `POST ${string}`>;
type JsonGet = { [K in GetRoute]: (typeof ROUTES)[K]["kind"] extends "json" ? K : never }[GetRoute];

const pathOf = (route: RouteName): string => route.slice(route.indexOf(" ") + 1);

/**
 * A hub that is the bare Python one (no TypeScript server in front) answers without `links`. The chat card reads whatever
 * hub the host reaches, so there an answer that fails the contract is read again with every link null, instead of the
 * board saying the hub is not answering. The website and the phone page keep the strict read.
 */
const noLinks = (route: RouteName, body: unknown): unknown => addLinks(route, body, { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} });

export function parse(route: RouteName, status: number, body: unknown): unknown {
  const schema = answerSchema(route, status);
  if (schema === undefined) throw new HubError(`the hub said ${String(status)}`, status);
  // keys the contract does not know are dropped, so a hub a field ahead of the page still draws
  let out = lenient(schema, body);
  if (!out.ok && IN_WIDGET) out = lenient(schema, noLinks(route, body));
  if (!out.ok) throw new HubError(`the hub's answer to ${route} does not match the contract`, status);
  return schema.parse(out.value);
}

async function errorOf(r: Response): Promise<HubError> {
  const body: unknown = await r.json().catch(() => null);
  const said = typeof body === "object" && body !== null && "error" in body && typeof body.error === "string" ? body.error : null;
  return new HubError(said ?? `the hub said ${String(r.status)}`, r.status);
}

/** The last full answer of GET /api/state, kept for the hub's "nothing changed" (304). */
let kept: { tag: string; data: RouteAnswer<"GET /api/state">; problem: string | null; at: number } | null = null;

/** A JSON GET, with its query string; `path` for a route with a name in it (/api/quick/:id). */
export async function get<K extends JsonGet>(route: K, query?: Record<string, string>, path?: string): Promise<RouteAnswer<K>> {
  const qs = query ? `?${new URLSearchParams(query).toString()}` : "";
  const had = route === "GET /api/state" ? kept : null;
  // the browser opens six connections: dozens of maps read at once kept what the owner had just opened waiting 50 s
  const r = await fetch(`${BASE}${path ?? pathOf(route)}${qs}`, { cache: "no-store", ...(route === "GET /api/map" ? { priority: "low" as const } : {}), ...(had ? { headers: { "If-None-Match": had.tag } } : {}) });
  if (r.status === 304 && had) {
    noteProblem(route, had.problem);
    // the hub's clock is not part of the tag: it runs on here, so durations on the page keep counting
    return { ...had.data, now: had.data.now + (Date.now() - had.at) / 1000 } as RouteAnswer<K>;
  }
  if (!r.ok) throw await errorOf(r);
  const body: unknown = await r.json();
  const problem = r.headers.get(PROBLEM_HEADER);
  noteProblem(route, problem);
  const data = read<K>(route, r.status, body, problem);
  const tag = route === "GET /api/state" ? r.headers.get("ETag") : null;
  if (route === "GET /api/state") kept = tag === null ? null : { tag, data: data as RouteAnswer<"GET /api/state">, problem, at: Date.now() };
  return data;
}

function read<K extends JsonGet>(route: K, status: number, body: unknown, problem: string | null): RouteAnswer<K> {
  // the server passed on an answer the contract refuses: draw what the hub sent, and the banner names the field
  if (problem === null) return parse(route, status, body) as RouteAnswer<K>;
  try {
    return parse(route, status, body) as RouteAnswer<K>;
  } catch {
    return body as RouteAnswer<K>;
  }
}

/** What a POST answered: its 200 body, or the other answer the route lists for a status it gives (a stale 409). */
export type PostResult<K extends PostRoute> =
  | { ok: true; data: RouteAnswer<K> }
  | { ok: false; status: number; data: unknown; error: string };

export async function post<K extends PostRoute>(route: K, body: RouteBody<K>, path?: string): Promise<PostResult<K>> {
  if (!mayPost(route)) return { ok: false, status: 403, data: null, error: "this page is read-only" };
  const url = `${BASE}${path ?? pathOf(route)}`;
  const init = { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  const r = await fetch(url, init).catch(() => null);
  if (r === null) return { ok: false, status: 0, data: null, error: "hub not reachable" };
  const raw: unknown = await r.json().catch(() => null);
  if (r.ok) return { ok: true, data: parse(route, r.status, raw) as RouteAnswer<K> };
  const known = answerSchema(route, r.status)?.safeParse(raw);
  const data = known?.success === true ? known.data : raw;
  const said = typeof data === "object" && data !== null && "error" in data && typeof data.error === "string" ? data.error : null;
  return { ok: false, status: r.status, data, error: said ?? `the hub said ${String(r.status)}` };
}

/** A ticket action's path: POST /api/ticket/done and so on. */
export const ticketPath = (action: string): string => `/api/ticket/${action}`;

export const mediaUrl = (key: string, name: string): string =>
  `${BASE}/api/media?key=${encodeURIComponent(key)}&name=${encodeURIComponent(name)}`;
