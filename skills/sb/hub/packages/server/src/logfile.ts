/**
 * The hub's own log stays small (ticket 253): past `limit` bytes it is written to `<log>.<date>.gz`, emptied in place
 * (launchd keeps its handle open and appends, so the file is never replaced), and only the newest `keep` archives stay.
 */
import { existsSync, readdirSync, readFileSync, statSync, truncateSync, unlinkSync, writeFileSync } from "node:fs";
import { basename, dirname, join } from "node:path";
import { gzipSync } from "node:zlib";

export const LOG_LIMIT = 5 * 1024 * 1024;
export const LOG_KEEP = 3;
export const LOG_EVERY_MS = 10 * 60 * 1000;

/** The local date as YYYY-MM-DD. */
function day(d: Date): string {
  const p = (n: number) => String(n).padStart(2, "0");
  return `${String(d.getFullYear())}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

/** The archive written, or undefined when the log is missing or under the limit. */
export function rotateLog(log: string, o: { limit?: number; keep?: number; now?: Date } = {}): string | undefined {
  const limit = o.limit ?? LOG_LIMIT;
  const keep = o.keep ?? LOG_KEEP;
  if (!existsSync(log) || statSync(log).size <= limit) return undefined;
  const stem = `${log}.${day(o.now ?? new Date())}`;
  let archive = `${stem}.gz`;
  for (let n = 2; existsSync(archive); n++) archive = `${stem}.${String(n)}.gz`;
  writeFileSync(archive, gzipSync(readFileSync(log)), { flag: "wx" });
  truncateSync(log, 0);
  prune(log, keep);
  return archive;
}

/** Removes all but the newest `keep` archives of `log`, newest by the time each was written. */
function prune(log: string, keep: number): void {
  const dir = dirname(log);
  const prefix = `${basename(log)}.`;
  const archives = readdirSync(dir)
    .filter((f) => f.startsWith(prefix) && f.endsWith(".gz"))
    .map((f) => ({ path: join(dir, f), at: statSync(join(dir, f)).mtimeMs }))
    .sort((a, b) => b.at - a.at || b.path.localeCompare(a.path));
  for (const a of archives.slice(keep)) unlinkSync(a.path);
}
