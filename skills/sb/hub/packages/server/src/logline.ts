/**
 * Every line the server writes to the hub's log (com.sb.hub.log) starts with the local time, HH:MM:SS, and the first
 * line of each day and of each start names the date (ticket 224). The Python hub stamps its own stderr, so what it
 * writes is passed through as it is.
 */
const p2 = (n: number): string => String(n).padStart(2, "0");

export const hms = (d: Date): string => `${p2(d.getHours())}:${p2(d.getMinutes())}:${p2(d.getSeconds())}`;
export const ymd = (d: Date): string => `${String(d.getFullYear())}-${p2(d.getMonth() + 1)}-${p2(d.getDate())}`;

let lastDay = "";

/** `text` with the time before each of its lines, and a date line first when the day is not the last one stamped. */
export function stampLines(text: string, now: Date = new Date()): string {
  const day = ymd(now);
  const t = hms(now);
  const head = day === lastDay ? "" : `${t} --- ${day}\n`;
  lastDay = day;
  return head + text.replace(/\n$/, "").split("\n").map((l) => `${t} ${l}`).join("\n") + "\n";
}

/** Forget the day last named (tests). */
export function resetLogDay(): void {
  lastDay = "";
}

/** console.error and .warn write stamped lines from here on. console.log stays as it is: its two lines (`sb hub on
 * http://...`, the phone address) are what the tests and the Python hub's reader match, once per start. */
export function stampConsole(): void {
  console.error = (...args: unknown[]) => {
    const text = args.map((a) => (typeof a === "string" ? a : JSON.stringify(a))).join(" ");
    process.stderr.write(stampLines(text));
  };
  console.warn = console.error;
}
