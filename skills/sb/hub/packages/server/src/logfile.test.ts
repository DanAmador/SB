import { appendFileSync, closeSync, existsSync, mkdtempSync, openSync, readdirSync, readFileSync, statSync, utimesSync, writeFileSync, writeSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { gunzipSync } from "node:zlib";
import { describe, expect, it } from "vitest";
import { rotateLog } from "./logfile.ts";

const LOG = "com.sb.hub.log";
const archives = (dir: string) => readdirSync(dir).filter((f) => f.endsWith(".gz")).sort();

describe("rotateLog", () => {
  it("leaves a log under the limit alone", () => {
    const dir = mkdtempSync(join(tmpdir(), "sb-log-"));
    writeFileSync(join(dir, LOG), "small\n");
    expect(rotateLog(join(dir, LOG), { limit: 100 })).toBeUndefined();
    expect(archives(dir)).toEqual([]);
    expect(rotateLog(join(dir, "missing.log"), { limit: 1 })).toBeUndefined();
  });

  it("turns a log past the limit into one .gz and an empty log, still the same file", () => {
    const dir = mkdtempSync(join(tmpdir(), "sb-log-"));
    const log = join(dir, LOG);
    const text = "unknown key: GET /api/tickets *.agent\n".repeat(50);
    writeFileSync(log, text);
    const inode = statSync(log).ino;
    // launchd's handle: opened for appending before the rotation, written to after it
    const fd = openSync(log, "a");
    const archive = rotateLog(log, { limit: 100, now: new Date(2026, 11, 5, 4, 0) });
    expect(archive).toBe(join(dir, `${LOG}.2026-12-05.gz`));
    expect(archives(dir)).toEqual([`${LOG}.2026-12-05.gz`]);
    expect(gunzipSync(readFileSync(join(dir, `${LOG}.2026-12-05.gz`))).toString("utf8")).toBe(text);
    expect(statSync(log).size).toBe(0);
    expect(statSync(log).ino).toBe(inode);
    writeSync(fd, "after\n");
    closeSync(fd);
    expect(readFileSync(log, "utf8")).toBe("after\n");
  });

  it("keeps the newest 3 archives: a fourth removes the oldest", () => {
    const dir = mkdtempSync(join(tmpdir(), "sb-log-"));
    const log = join(dir, LOG);
    const days = [1, 2, 3, 4];
    for (const d of days) {
      appendFileSync(log, "x".repeat(200));
      const archive = rotateLog(log, { limit: 100, now: new Date(2026, 11, d) });
      // each archive written later than the one before, as a day apart would be
      if (archive !== undefined) utimesSync(archive, d * 86_400, d * 86_400);
    }
    expect(archives(dir)).toEqual([`${LOG}.2026-12-02.gz`, `${LOG}.2026-12-03.gz`, `${LOG}.2026-12-04.gz`]);
    expect(existsSync(join(dir, `${LOG}.2026-12-01.gz`))).toBe(false);
  });

  it("never overwrites an archive from the same day", () => {
    const dir = mkdtempSync(join(tmpdir(), "sb-log-"));
    const log = join(dir, LOG);
    const now = new Date(2026, 11, 5);
    writeFileSync(log, "first".repeat(50));
    rotateLog(log, { limit: 100, now });
    writeFileSync(log, "second".repeat(50));
    expect(rotateLog(log, { limit: 100, now })).toBe(join(dir, `${LOG}.2026-12-05.2.gz`));
    expect(gunzipSync(readFileSync(join(dir, `${LOG}.2026-12-05.gz`))).toString("utf8")).toBe("first".repeat(50));
  });
});
