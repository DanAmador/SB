import { spawnSync } from "node:child_process";
import { chmodSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { startPython } from "./python.ts";
import { recordExit, Tail } from "./stops.ts";

const SCRIPTS = new URL("../../../../scripts", import.meta.url).pathname;
const rows = (home: string) => readFileSync(join(home, "stops.jsonl"), "utf8").trim().split("\n").map((l) => JSON.parse(l) as Record<string, unknown>);
const exited = (c: import("node:child_process").ChildProcess) => new Promise<{ code: number | null; signal: string | null }>((r) => c.once("exit", (code, signal) => { r({ code, signal }); }));

/** A core that names its port, writes 50 stderr lines, then is killed with no stop line. */
function fakeCore(home: string, body: string): string {
  const path = join(home, "fake-python");
  writeFileSync(path, `#!/bin/sh\necho "sb hub on http://127.0.0.1:1"\n${body}\n`);
  chmodSync(path, 0o755);
  return path;
}

describe("stops.jsonl", () => {
  it("a core killed with no line is a crash, with the last 40 stderr lines", async () => {
    const home = mkdtempSync(join(tmpdir(), "sb-stops-"));
    const py = await startPython(home, fakeCore(home, 'i=1; while [ $i -le 50 ]; do echo "err $i" >&2; i=$((i+1)); done\nsleep 0.3; kill -9 $$'));
    const e = await exited(py.child);
    await new Promise((r) => setTimeout(r, 100));
    expect(recordExit(home, { pid: py.child.pid, startedAt: py.startedAt, ...e, stderr: py.tail.get() })).toBe(true);
    const [row] = rows(home);
    expect(row?.signal).toBe("SIGKILL");
    expect(row?.stderr).toHaveLength(40);
    expect((row?.stderr as string[])[39]).toBe("err 50");
    expect((row?.stderr as string[])[0]).toBe("err 11");
  });

  it("a core that wrote its reason line first is not recorded as a crash", () => {
    const home = mkdtempSync(join(tmpdir(), "sb-stops-"));
    writeFileSync(join(home, "stops.jsonl"), `${JSON.stringify({ time: Date.now() / 1000, reason: "restart", pid: 42 })}\n`);
    expect(recordExit(home, { pid: 42, startedAt: Date.now() - 5000, code: 1, signal: null, stderr: [] })).toBe(false);
    expect(rows(home)).toHaveLength(1);
    // a line from an earlier core (older than this one's start) does not excuse this exit
    expect(recordExit(home, { pid: 42, startedAt: Date.now() + 60000, code: 1, signal: null, stderr: [] })).toBe(true);
  });

  it("a crash after the core raised the crash question is still recorded", async () => {
    const home = mkdtempSync(join(tmpdir(), "sb-stops-"));
    // the real producer: the Python core's own crash_question writes its row (with its pid) to stops.jsonl
    const script = [
      "import sys, time, json",
      `sys.path.insert(0, ${JSON.stringify(SCRIPTS)})`,
      "import hub_rebuild",
      "from sbhub import Hub",
      `home = ${JSON.stringify(home)}`,
      "now = time.time()",
      "open(home + '/stops.jsonl', 'w').write(''.join(json.dumps({'time': now - 60 * i, 'code': 1, 'signal': None, 'pid': 1, 'stderr': ['e']}) + chr(10) for i in (1, 2, 3)))",
      "assert hub_rebuild.crash_question(Hub(home), home, now)",
    ].join("\n");
    const startedAt = Date.now() - 1000;
    const r = spawnSync("python3", ["-c", script], { encoding: "utf8" });
    expect(r.status, r.stderr).toBe(0);
    const pid = rows(home).find((x) => x.reason === "crash question")?.pid as number;
    expect(typeof pid).toBe("number");
    expect(recordExit(home, { pid, startedAt, code: 1, signal: null, stderr: ["boom"] })).toBe(true);
    expect(rows(home).at(-1)?.stderr).toEqual(["boom"]);
  });

  it("Tail keeps the last lines", () => {
    const t = new Tail(2);
    ["a", "b", "c"].forEach((l) => { t.push(l); });
    expect(t.get()).toEqual(["b", "c"]);
  });
});
