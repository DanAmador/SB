/** Why the Python core stopped (ticket 254): $SB_HUB_HOME/stops.jsonl, one JSON object per line. */
import { appendFileSync, readFileSync } from "node:fs";
import { join } from "node:path";

export const STOPS_FILE = "stops.jsonl";
export const TAIL_LINES = 40;
/** The row the core writes when it raised the crash question: it carries the core's pid but is not a stop. */
export const CRASH_QUESTION = "crash question";

/** Keeps the last `max` lines it is given. */
export class Tail {
  private lines: string[] = [];
  private readonly max: number;
  constructor(max = TAIL_LINES) {
    this.max = max;
  }
  push(line: string): void {
    this.lines.push(line);
    if (this.lines.length > this.max) this.lines.shift();
  }
  get(): string[] {
    return [...this.lines];
  }
}

/** True when the core wrote a planned-stop line (its pid) at or after `startedAt` (ms). */
export function plannedStop(home: string, pid: number | undefined, startedAt: number): boolean {
  let text: string;
  try {
    text = readFileSync(join(home, STOPS_FILE), "utf8");
  } catch {
    return false;
  }
  for (const line of text.split("\n")) {
    try {
      const row = JSON.parse(line) as { time?: unknown; reason?: unknown; pid?: unknown };
      if (typeof row.time === "number" && typeof row.reason === "string" && row.reason !== CRASH_QUESTION && row.pid === pid && row.time * 1000 >= startedAt - 1000) return true;
    } catch {
      // not a line of ours
    }
  }
  return false;
}

/**
 * The core ended: with no planned-stop line newer than its start it crashed, and the crash is appended.
 * Returns true when a crash was recorded.
 */
export function recordExit(home: string, o: { pid: number | undefined; startedAt: number; code: number | null; signal: string | null; stderr: string[]; now?: number }): boolean {
  if (plannedStop(home, o.pid, o.startedAt)) return false;
  const row = { time: (o.now ?? Date.now()) / 1000, code: o.code, signal: o.signal, pid: o.pid, stderr: o.stderr.slice(-TAIL_LINES) };
  try {
    appendFileSync(join(home, STOPS_FILE), `${JSON.stringify(row)}\n`);
  } catch {
    return false;
  }
  return true;
}
