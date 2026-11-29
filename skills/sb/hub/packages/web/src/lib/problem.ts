/** What the hub sent that this page does not know (the server's X-Hub-Problem header), shown as a quiet banner. */
import { useSyncExternalStore } from "react";
import { Store } from "./store.ts";

/** The header the server adds to a GET it passed on although the contract refused it. */
export const PROBLEM_HEADER = "X-Hub-Problem";

const byRoute = new Store<Readonly<Record<string, string>>>({});

/** Note what one read said: a header sets that route's problem, none clears it. */
export function noteProblem(route: string, header: string | null): void {
  const now = byRoute.get();
  if ((now[route] ?? null) === header) return;
  const next = { ...now };
  if (header === null || header === "") Reflect.deleteProperty(next, route);
  else next[route] = header;
  byRoute.set(next);
}

/** The banner's words, or null when every read was understood. */
export function problemWords(all: Readonly<Record<string, string>>): string | null {
  const fields = [...new Set(Object.values(all))];
  return fields.length === 0 ? null : `the hub sent something this page does not know: ${fields.join(", ")}`;
}

export function useProblem(): string | null {
  return problemWords(useSyncExternalStore(byRoute.subscribe, byRoute.get, byRoute.get));
}
