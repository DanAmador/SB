/**
 * The Models tab of the toolbar's Status. One card per account: whether it is signed in, what it has used, how much more
 * fits, the most workers it may run and whether it takes work. Then how many tickets each project runs at once.
 */
import { IconCopy, IconEyeOff, IconLock, IconRobot } from "@tabler/icons-react";
import type * as React from "react";
import type { Installed } from "@sb-hub/contract";
import { Button } from "@/components/ui/button";
import { hm, poolOf } from "@/lib/board.ts";
import { poolWith, repoLines } from "@/lib/night.ts";
import { say } from "@/lib/notice.ts";
import { accountNow, agyLine, GATE_5H, GATE_7D, poolPace, resetAt, signIn, type AccountPace, type AccountTone, type PoolPace } from "@/lib/pace.ts";
import { cn } from "@/lib/utils";
import { SectionTitle } from "./bits.tsx";
import { useBoard } from "./context.tsx";

const NUMBERS = [1, 2, 3, 4, 5, 6, 7, 8] as const;
/** What the hub runs at once on an account with no limit of its own (hub_usage.MAX_PER_AGENT). */
const OWN_MAX = 4;
const pct = (x: number): string => `${String(Math.round(100 * x))}%`;

export function Models(): React.JSX.Element {
  const { state, writes, queueWrite, down, busy } = useBoard();
  const pace = poolPace(state);
  const hidden = Object.entries(state.installed).filter(([, e]) => e.hidden === true).map(([n]) => n);
  return (
    <>
      <section aria-label="Accounts" data-testid="usage" className="flex flex-col gap-2">
        <SectionTitle
          aside={
            <Button variant="ghost" size="xs" disabled={down || busy} onClick={() => { void writes.scan().then(say); }}>
              Look for new accounts
            </Button>
          }
        >
          Accounts
        </SectionTitle>
        <p className="text-xs text-muted-foreground">{poolWords(pace)}</p>
        {pace.accounts.length === 0 ? (
          <p className="text-sm text-muted-foreground">No accounts found yet.</p>
        ) : (
          <ul className="flex flex-col divide-y rounded-xl border bg-card">
            {pace.accounts.map((a) => {
              const e = state.installed[a.name];
              return e === undefined ? null : <Account key={a.name} a={a} e={e} />;
            })}
          </ul>
        )}
        {hidden.length > 0 && (
          <p data-testid="hidden-accounts" className="flex flex-wrap items-center gap-x-1 text-xs text-muted-foreground">
            Hidden:
            {hidden.map((n) => (
              <span key={n} className="inline-flex items-center gap-1">
                {n}
                <Button variant="ghost" size="xs" disabled={down || busy} aria-label={`Show ${n} again`} onClick={() => { void queueWrite("POST /api/queue/agent_hide", { name: n, hidden: false, version: state.queue.version }, `${n} is on the list again.`); }}>
                  Show
                </Button>
              </span>
            ))}
          </p>
        )}
        <p className="text-xs text-muted-foreground">
          The hub starts nothing that would pass {pct(GATE_5H)} of five hours or {pct(GATE_7D)} of the week, the red lines.
        </p>
      </section>
      <AtOnce />
    </>
  );
}

/** One line for the run's accounts together: what the line needs against what is free. */
function poolWords(p: PoolPace): string {
  if (p.top === null) return "No usage reading for the accounts in use yet.";
  const until = `${p.inUse > 1 ? ` across ${String(p.inUse)} accounts` : ""}${p.resets !== null ? ` until ${hm(p.resets)}` : ""}`;
  if (p.queued === 0) return `Nothing in line. ${pct(p.free)} of five hours is free${until}.`;
  const line = `${String(p.queued)} in line need about ${pct(p.need)} of five hours`;
  if (p.need > p.free) return `${line}, more than the ${pct(p.free)} free: the rest waits for the reset${p.resets !== null ? ` at ${hm(p.resets)}` : ""}.`;
  return `${line}; ${pct(p.free)} is free${until}. About ${pct(p.unused)} will go unused.`;
}

// ---- one account ----

const TONES: Record<AccountTone, string> = { bad: "text-destructive", warn: "text-warn", run: "text-brand", ok: "text-muted-foreground", off: "text-muted-foreground" };
const KINDS: Record<Installed["kind"], string | null> = { claude: null, agy: "Antigravity", codex: "Codex" };

function Account({ a, e }: { a: AccountPace; e: Installed }): React.JSX.Element {
  const { state, queueWrite, down, busy } = useBoard();
  const can = !down && !busy;
  const pool = poolOf(state);
  const now = accountNow(a, e, state.now);
  const m = e.models;
  const tiers = m ? `${m.haiku ? `Haiku-tier tickets: ${m.haiku}\n` : ""}Sonnet-tier tickets: ${m.sonnet}\nOpus-tier tickets and retries: ${m.opus}` : undefined;
  const flip = (): void => {
    const next = poolWith(pool, a.name, !a.inPool);
    if (next !== null) void queueWrite("POST /api/queue/agents", { names: next, version: state.queue.version }, a.inPool ? `${a.name} is out of the run's accounts.` : `${a.name} is in the run's accounts.`);
  };
  return (
    <li data-testid="account-line" data-account={a.name} className="flex flex-col gap-2 px-3 py-2.5 text-sm">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
        <span className="inline-flex min-w-0 items-center gap-1.5" title={tiers}>
          {now.tone === "bad" ? <IconLock className="size-4 shrink-0 text-destructive" aria-hidden /> : <IconRobot className="size-4 shrink-0 text-muted-foreground" aria-hidden />}
          <span className="truncate font-medium">{a.name}</span>
          {KINDS[e.kind] !== null && <span className="text-xs text-muted-foreground">{KINDS[e.kind]}</span>}
        </span>
        <span data-testid="account-now" className={cn("text-xs", TONES[now.tone], now.tone !== "ok" && now.tone !== "off" && "font-medium")}>{now.words}</span>
        <span className="ml-auto flex shrink-0 items-center gap-2">
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={`Hide ${a.name}`}
            title="Hide this account: the hub stops using it. Its folder stays."
            disabled={!can || a.running > 0 || (a.inPool && pool.length <= 1)}
            onClick={() => { void queueWrite("POST /api/queue/agent_hide", { name: a.name, hidden: true, version: state.queue.version }, `${a.name} is hidden; Show brings it back.`); }}
          >
            <IconEyeOff aria-hidden />
          </Button>
          <Pick
            label={`The most agents at once on ${a.name}`}
            value={e.max ?? null}
            auto={`Auto, up to ${String(OWN_MAX)}`}
            disabled={!can}
            onPick={(n) => { void queueWrite("POST /api/queue/agent_max", { name: a.name, n, version: state.queue.version }, n === null ? `${a.name} is back on automatic.` : `${a.name} runs up to ${String(n)} at once.`); }}
          />
          <button
            type="button"
            role="switch"
            aria-checked={a.inPool}
            aria-label={`${a.name} takes work in the run`}
            title={a.inPool ? "In the run's accounts" : "Out of the run's accounts"}
            disabled={!can || (a.inPool && pool.length <= 1)}
            onClick={flip}
            className={cn("relative inline-flex h-5 w-9 shrink-0 items-center rounded-full border transition-colors focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none disabled:opacity-50", a.inPool ? "bg-brand" : "bg-muted")}
          >
            <span className={cn("block size-3.5 rounded-full bg-background shadow transition-transform", a.inPool ? "translate-x-4.5" : "translate-x-0.5")} />
          </button>
        </span>
      </div>
      {e.login === "expired" ? <SignIn e={e} /> : <Use a={a} now={state.now} />}
    </li>
  );
}

/** How to sign in again: a signed-out account's old usage says nothing, so this stands in its place. */
function SignIn({ e }: { e: Installed }): React.JSX.Element {
  const { command, then } = signIn(e);
  return (
    <div data-testid="sign-in" className="flex flex-col gap-1 text-xs text-muted-foreground">
      <div className="flex items-center gap-1 rounded-md bg-muted py-1 pr-1 pl-2">
        <code className="min-w-0 flex-1 break-all text-foreground">{command}</code>
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label="Copy the sign-in command"
          title="Copy"
          onClick={() => {
            void navigator.clipboard.writeText(command).then(() => { say({ ok: true, words: "Copied." }); }, () => { say({ ok: false, words: "Could not copy: select the command instead." }); });
          }}
        >
          <IconCopy aria-hidden />
        </Button>
      </div>
      <p>Run this in a terminal, {then}. It takes no work until then.</p>
    </div>
  );
}

function fitsWords(fits: NonNullable<AccountPace["five"]>["fits"]): string {
  if ("tickets" in fits) {
    if (fits.tickets === null) return "No ticket estimate yet.";
    return fits.tickets === 0 ? "No room for another ticket before the reset." : `Room for about ${String(fits.tickets)} more tickets.`;
  }
  return fits.sonnet === 0
    ? "No room for another ticket before the reset."
    : `Room for about ${String(fits.sonnet)} more Sonnet tickets${fits.opus > 0 ? ` or ${String(fits.opus)} Opus` : ""}.`;
}

/** The two windows, then one line: how much more fits, or what is wrong with the reading. */
function Use({ a, now }: { a: AccountPace; now: number }): React.JSX.Element {
  const { five: f, week: w, tokens: t } = a;
  const early = w !== null && (w.stopped || w.stopsAt !== null);
  return (
    <>
      {(f !== null || t === null) && (
        <div className="flex flex-wrap gap-x-4 gap-y-1.5">
          <Bar
            label="5 hours"
            words={f === null ? "no reading" : `${pct(f.used)}${f.held >= 0.005 ? ` + ${pct(f.held)} held` : ""}${f.resets !== null ? ` · resets ${resetAt(f.resets, now)}` : ""}`}
            title={f === null ? undefined : `${pct(f.used)} used, ${pct(f.held)} held by running work, ${pct(f.free)} free`}
            used={f?.used ?? null}
            held={f?.held ?? 0}
            gate={GATE_5H}
            warn={(f?.used ?? 0) >= 0.85}
          />
          <Bar
            label="week"
            words={w === null ? "no reading" : `${pct(w.used)} · resets ${resetAt(w.resets, now)}`}
            title={w === null ? undefined : `${pct(w.used)} used with ${pct(w.gone)} of the week gone`}
            used={w?.used ?? null}
            held={0}
            gate={GATE_7D}
            warn={early || (w?.used ?? 0) >= 0.85}
          />
        </div>
      )}
      <div className="flex flex-col gap-0.5 text-xs text-muted-foreground">
        {t !== null ? (
          <p data-testid="agy-tokens">{agyLine({ ...t, limitedUntil: null }).replace(f !== null ? " · no quota share, not paced" : "", "")}</p>
        ) : (
          f !== null && w?.stopped !== true && <p>{fitsWords(f.fits)}</p>
        )}
        {f?.old === true && <p className="text-warn">Last read {hm(f.at)}: too old to go by, so only one agent starts here until a new reading.</p>}
        {w !== null && !w.stopped && w.stopsAt !== null && <p className="text-warn">At this rate the week runs out {resetAt(w.stopsAt, now)}, before it resets.</p>}
      </div>
    </>
  );
}

/** One window: used, then held by running work, with a red line at the hub's stop. */
function Bar({ label, words, title, used, held, gate, warn }: { label: string; words: string; title: string | undefined; used: number | null; held: number; gate: number; warn: boolean }): React.JSX.Element {
  const at = (x: number): string => `${String(Math.min(100, Math.max(0, 100 * x)))}%`;
  return (
    <div className="min-w-0 flex-1 basis-52" data-testid={`bar-${label}`} title={title}>
      <div className="flex items-baseline justify-between gap-1 text-xs text-muted-foreground">
        <span>{label}</span>
        <span className="tabular-nums">{words}</span>
      </div>
      <div role="progressbar" aria-label={`${label} use`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(100 * (used ?? 0))} className="relative mt-1 flex h-1.5 overflow-hidden rounded-full bg-muted">
        <div className={cn("h-full", warn ? "bg-warn" : "bg-brand")} style={{ width: at(used ?? 0) }} />
        <div className="h-full bg-brand/40" style={{ width: at(held) }} />
        {used !== null && <div className="absolute inset-y-0 w-px bg-destructive" style={{ left: at(gate) }} aria-hidden />}
      </div>
    </div>
  );
}

// ---- how many run at once ----

/** Each project's limit: automatic (what files, ticket order and the accounts let run), or a number of yours. */
function AtOnce(): React.JSX.Element {
  const { state, ix, queueWrite, down, busy } = useBoard();
  const repos = repoLines(state.queue, (i) => i.repo ?? ix.byKey.get(i.key)?.repo);
  const can = !down && !busy;
  return (
    <section aria-label="At once" className="flex flex-col gap-2">
      <SectionTitle>Agents at once</SectionTitle>
      <p className="text-xs text-muted-foreground">Automatic starts every ticket that blocks no other, as far as the accounts above have room.</p>
      {repos.length > 0 && (
        <ul className="flex flex-col divide-y rounded-xl border bg-card">
          {repos.map((r) => (
            <li key={r.repo} data-testid="repo-line" data-repo={r.name} className="flex items-center gap-3 px-3 py-2 text-sm">
              <div className="min-w-0 flex-1">
                <p className="truncate font-medium">{r.name}</p>
                <p data-testid="repo-words" className="text-xs text-muted-foreground">{r.words}</p>
              </div>
              <Pick
                label={`Agents at once in ${r.name}`}
                value={r.limit}
                auto="Automatic"
                disabled={!can}
                onPick={(n) => { void queueWrite("POST /api/queue/parallel", { repo: r.repo, n: n ?? "auto", version: state.queue.version }, n === null ? `${r.name} runs as many as it can.` : `${r.name} runs up to ${String(n)} at once.`); }}
              />
            </li>
          ))}
        </ul>
      )}
      <label className="flex items-center gap-2 px-1 text-sm">
        <input
          type="checkbox"
          className="size-4 accent-[var(--brand)]"
          checked={state.queue.final_review === true}
          disabled={!can}
          onChange={(ev) => {
            const on = ev.currentTarget.checked;
            void queueWrite(
              "POST /api/queue/options",
              { stop_at: state.queue.stop_at ?? null, final_review: on, version: state.queue.version },
              on ? "A final review follows the last ticket." : "No final review.",
            );
          }}
        />
        Final review after the last ticket
      </label>
    </section>
  );
}

/** Automatic (null), or a number from 1 to 8. */
function Pick({ label, value, auto, disabled, onPick }: { label: string; value: number | null; auto: string; disabled: boolean; onPick: (n: number | null) => void }): React.JSX.Element {
  return (
    <select
      aria-label={label}
      title={label}
      value={value ?? ""}
      disabled={disabled}
      onChange={(ev) => { onPick(ev.currentTarget.value === "" ? null : Number(ev.currentTarget.value)); }}
      className="h-8 shrink-0 rounded-md border bg-background px-2 text-xs disabled:opacity-50"
    >
      <option value="">{auto}</option>
      {NUMBERS.map((n) => <option key={n} value={n}>{`Up to ${String(n)}`}</option>)}
    </select>
  );
}
