/**
 * What the Run tab and the toolbar's Status let you set: how many tickets each repo runs at once, which accounts are in the run's pool, the
 * account and model of a waiting ticket (one, or every ticked one), and the words for why a ticket waits.
 */
import { IconCheck, IconChecklist, IconChevronDown, IconMinus, IconPlus, IconRobot, IconX } from "@tabler/icons-react";
import { useState, useSyncExternalStore } from "react";
import type * as React from "react";
import type { QueueItem, State } from "@sb-hub/contract";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { say } from "@/lib/notice.ts";
import { hm, itemTitle, mapTitle, plural, poolOf } from "@/lib/board.ts";
import { accountLines, poolWith, repoLines, waitWords, type AccountLine } from "@/lib/night.ts";
import { agyLine, agyPace, count, resetAt } from "@/lib/pace.ts";
import { holdWords, type NightFrame } from "@/lib/nightGraph.ts";
import { Store } from "@/lib/store.ts";
import { cn } from "@/lib/utils";
import { SectionTitle } from "./bits.tsx";
import { AccountList } from "./AccountPicker.tsx";
import { useBoard } from "./context.tsx";

const MODELS = ["haiku", "sonnet", "opus"] as const;

// ---- the ticked waiting rows (the Run tab's own; the table keeps its own ticks) ----

const ticked = new Store<ReadonlySet<string>>(new Set());
const useTicks = (): ReadonlySet<string> => useSyncExternalStore(ticked.subscribe, ticked.get, ticked.get);
const tickRows = (keys: Iterable<string>, on: boolean): void => {
  const next = new Set(ticked.get());
  for (const k of keys) {
    if (on) next.add(k);
    else next.delete(k);
  }
  ticked.set(next);
};
const clearTicks = (): void => {
  ticked.set(new Set());
};

/** The box on a waiting row. */
export function TickBox({ itemKey, title }: { itemKey: string; title: string }): React.JSX.Element {
  const on = useTicks().has(itemKey);
  return (
    <input
      type="checkbox"
      checked={on}
      aria-label={`Pick ${title} for a change of account or model`}
      className="size-4 shrink-0 accent-[var(--brand)]"
      onChange={() => {
        tickRows([itemKey], !on);
      }}
    />
  );
}

// ---- why it waits ----

/** One line of plain words under a waiting row. */
export function WaitReason({ item }: { item: QueueItem }): React.JSX.Element | null {
  const { ix, tickets } = useBoard();
  if (item.waits === undefined) return null;
  const name = (k: string): string => {
    const t = ix.byKey.get(k);
    if (t) return t.title;
    const inMap = tickets?.find((x) => x.map === k);
    return inMap ? mapTitle(inMap) : k;
  };
  return (
    <p data-testid="wait-reason" className="truncate text-xs text-muted-foreground" title={waitWords(item.waits, name)}>
      {waitWords(item.waits, name)}
    </p>
  );
}

// ---- the account and model of a waiting ticket ----

/** Account and model: the menu on one waiting row. */
export function RowMenu({ item, title }: { item: QueueItem; title: string }): React.JSX.Element {
  const { queueWrite, down, busy } = useBoard();
  const [open, setOpen] = useState(false);
  const account = item.agent;
  const model = item.model ?? null;
  const words = `${account ?? "pool"}${model !== null ? ` · ${model}` : ""}`;
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button
          variant="ghost"
          size="xs"
          disabled={down || busy}
          aria-label={`${words}: the account and model for ${title}`}
          className={cn("h-6 max-w-44 gap-1 px-1.5 font-normal", account !== null || model !== null ? "text-brand" : "text-muted-foreground")}
        >
          <IconRobot aria-hidden />
          <span data-testid="row-agent" className="truncate">{words}</span>
          <IconChevronDown className="size-3!" aria-hidden />
        </Button>
      </PopoverTrigger>
      <PopoverContent className="w-[min(18rem,calc(100vw-1rem))] p-1.5">
        <AgentChoice
          account={account}
          model={model}
          onPick={(b) => {
            setOpen(false);
            void queueWrite("POST /api/queue/item_agent", { key: item.key, ...b }, `${title}: ${b.name !== undefined ? (b.name ?? "the run's accounts") : (b.model ?? "its own tier")}.`);
          }}
        />
      </PopoverContent>
    </Popover>
  );
}

interface Pick { name?: string | null; model?: "haiku" | "sonnet" | "opus" | null }

function AgentChoice({ account, model, onPick }: { account: string | null | undefined; model: string | null | undefined; onPick: (b: Pick) => void }): React.JSX.Element {
  return (
    <div className="flex flex-col gap-1">
      <p className="px-2 pt-1 text-xs text-muted-foreground">Account</p>
      <AccountList chosen={account ?? null} onPick={(name) => { onPick({ name }); }} />
      <p className="px-2 pt-1 text-xs text-muted-foreground">Model</p>
      <ul role="listbox" aria-label="Model" className="flex flex-col gap-0.5">
        {([null, ...MODELS] as const).map((m) => (
          <li key={m ?? ""} role="option" aria-selected={(model ?? null) === m}>
            <button type="button" className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm hover:bg-accent focus-visible:bg-accent" onClick={() => { onPick({ model: m }); }}>
              <IconCheck className={cn("size-4 shrink-0", (model ?? null) === m ? "text-brand" : "invisible")} aria-hidden />
              <span className="font-medium">{m ?? "the ticket's own"}</span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** The bar over the ticked waiting rows: one account and model for all of them. */
export function TickBar({ items }: { items: readonly QueueItem[] }): React.JSX.Element | null {
  const { ix, queueWrite, down, busy } = useBoard();
  const keys = useTicks();
  const [open, setOpen] = useState(false);
  const mine = items.filter((i) => i.state === "queued" && keys.has(i.key));
  if (mine.length === 0) return null;
  const set = async (b: Pick): Promise<void> => {
    let done = 0;
    for (const i of mine) {
      const out = await queueWrite("POST /api/queue/item_agent", { key: i.key, ...b }, `${itemTitle(i, ix.byKey.get(i.key))}: done.`);
      if (!out.ok) break;
      done += 1;
    }
    if (done === mine.length) clearTicks();
  };
  return (
    <div role="region" aria-label="Ticked waiting tickets" data-testid="tick-bar" className="sticky bottom-2 z-20 flex flex-wrap items-center gap-1.5 rounded-xl border bg-card p-3 shadow-lg">
      <span className="mr-1 text-sm font-medium tabular-nums">{`${plural(mine.length, "ticket")} ticked`}</span>
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger asChild>
          <Button size="xs" variant="outline" disabled={down || busy}>
            <IconRobot aria-hidden />
            Set account and model
          </Button>
        </PopoverTrigger>
        <PopoverContent className="w-[min(18rem,calc(100vw-1rem))] p-1.5">
          <AgentChoice
            account={undefined}
            model={undefined}
            onPick={(b) => {
              setOpen(false);
              void set(b);
            }}
          />
        </PopoverContent>
      </Popover>
      <Button size="xs" variant="ghost" className="ml-auto" onClick={clearTicks}>
        <IconX aria-hidden />
        Clear
      </Button>
    </div>
  );
}

// ---- how many run at once, and who is in the pool ----

/** How many tickets each repo runs at once, and the final review; the Run tab of the toolbar's Status holds it. */
export function Limits(): React.JSX.Element {
  const { state, queueWrite, down, busy } = useBoard();
  const repos = repoLines(state.queue);
  const can = !down && !busy;
  return (
    <section aria-label="At once" className="flex flex-col gap-2">
      <SectionTitle>At once</SectionTitle>
      {repos.length > 0 && (
        <div className="flex flex-col divide-y rounded-xl border bg-card">
          {repos.map((r) => (
            <div key={r.repo} data-testid="repo-line" data-repo={r.name} className="flex flex-wrap items-center gap-x-2 gap-y-1 px-3 py-2 text-sm">
              <div className="min-w-0 flex-[1_1_14rem]">
                <p className="truncate font-medium">{r.name}</p>
                <p data-testid="repo-words" className="text-xs text-muted-foreground">{r.words}</p>
              </div>
              <div className="ml-auto flex shrink-0 items-center gap-1">
                <Button
                  variant="outline"
                  size="icon-sm"
                  disabled={!can || r.atOnce <= 1}
                  aria-label={`Run one fewer at once in ${r.name}`}
                  onClick={() => {
                    void queueWrite("POST /api/queue/parallel", { repo: r.repo, n: r.atOnce - 1, version: state.queue.version }, `${r.name} runs ${String(r.atOnce - 1)} at once.`);
                  }}
                >
                  <IconMinus aria-hidden />
                </Button>
                <span className="w-5 text-center tabular-nums" aria-hidden>{r.atOnce}</span>
                <Button
                  variant="outline"
                  size="icon-sm"
                  disabled={!can || r.atOnce >= 8}
                  aria-label={`Run one more at once in ${r.name}`}
                  onClick={() => {
                    void queueWrite("POST /api/queue/parallel", { repo: r.repo, n: r.atOnce + 1, version: state.queue.version }, `${r.name} runs ${String(r.atOnce + 1)} at once.`);
                  }}
                >
                  <IconPlus aria-hidden />
                </Button>
              </div>
            </div>
          ))}
        </div>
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

/** Which accounts take work, each with its two usage bars; the Models tab of the toolbar's Status holds it. */
export function Accounts(): React.JSX.Element | null {
  const { state, queueWrite, down, busy } = useBoard();
  const accounts = accountLines(state);
  if (accounts.length === 0) return null;
  const can = !down && !busy;
  const pool = poolOf(state);
  return (
    <section aria-label="Accounts" className="flex flex-col gap-2">
      <SectionTitle>Accounts in the run</SectionTitle>
      <div className="flex flex-col divide-y rounded-xl border bg-card">
        {accounts.map((a) => (
          <AccountRow
            key={a.name}
            a={a}
            entry={state.installed[a.name]}
            kind={state.installed[a.name]?.kind}
            models={state.installed[a.name]?.models}
            now={state.now}
            disabled={!can || (a.inPool && pool.length <= 1)}
            onSwitch={() => {
              const next = poolWith(pool, a.name, !a.inPool);
              if (next !== null) void queueWrite("POST /api/queue/agents", { names: next, version: state.queue.version }, a.inPool ? `${a.name} is out of the run's accounts.` : `${a.name} is in the run's accounts.`);
            }}
          />
        ))}
      </div>
    </section>
  );
}

function Bar({ label, pct, resets, now }: { label: string; pct: number | null; resets: number | null; now: number }): React.JSX.Element {
  return (
    <div className="min-w-0 flex-1 basis-28" data-testid={`bar-${label}`}>
      <div className="flex items-baseline justify-between gap-1 text-xs text-muted-foreground">
        <span>{label}</span>
        <span className="tabular-nums">{pct === null ? "no reading" : `${String(pct)}%${resets !== null ? ` · resets ${resets - now > 86400 ? `${new Date(resets * 1000).toLocaleDateString(undefined, { weekday: "short" })} ` : ""}${hm(resets)}` : ""}`}</span>
      </div>
      <div role="progressbar" aria-label={`${label} use`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct ?? 0} className="mt-1 h-1.5 overflow-hidden rounded-full bg-muted">
        <div className={cn("h-full rounded-full", (pct ?? 0) >= 85 ? "bg-warn" : "bg-brand")} style={{ width: `${String(Math.min(100, pct ?? 0))}%` }} />
      </div>
    </div>
  );
}

type Entry = State["installed"][string];

function AccountRow({ a, entry, kind, models, now, disabled, onSwitch }: { a: AccountLine; entry: Entry | undefined; kind: Entry["kind"] | undefined; models: Entry["models"] | undefined; now: number; disabled: boolean; onSwitch: () => void }): React.JSX.Element {
  const tiers = models ? `${models.haiku ? `Haiku-tier tickets: ${models.haiku}\n` : ""}Sonnet-tier tickets: ${models.sonnet}\nOpus-tier tickets and retries: ${models.opus}` : undefined;
  const agy = kind === "agy" && entry !== undefined ? (agyPace(entry, now) ?? { tokensIn: 0, tokensOut: 0, runs: 0, perTicket: null, at: null, limitedUntil: null }) : null;
  return (
    <div data-testid="account-line" data-account={a.name} className="flex flex-wrap items-center gap-x-3 gap-y-2 px-3 py-2 text-sm">
      <span className="inline-flex min-w-0 flex-[0_0_6rem] flex-col" title={tiers}>
        <span className="inline-flex min-w-0 items-center gap-1 font-medium">
          <IconRobot className="size-4 shrink-0 text-muted-foreground" aria-hidden />
          <span className="truncate">{a.name}</span>
        </span>
        {(kind === "agy" || kind === "codex") && <span className="text-xs text-muted-foreground">{kind === "agy" ? "Antigravity" : "Codex"}</span>}
      </span>
      {agy !== null && agy.limitedUntil !== null ? (
        <div className="min-w-0 flex-[1_1_14rem]" data-testid="agy-limit">
          <div className="flex items-baseline justify-between gap-2 text-xs">
            <span className="font-medium text-warn">Quota limit</span>
            <span data-testid="agy-tokens" className="tabular-nums text-warn">
              {`resets ${resetAt(agy.limitedUntil, now)}`}
              {agy.runs > 0 ? ` · Today ${count(agy.tokensIn + agy.tokensOut)} tokens` : ""}
            </span>
          </div>
          <div role="progressbar" aria-label="Antigravity quota limit" aria-valuemin={0} aria-valuemax={100} aria-valuenow={100} className="mt-1 h-1.5 overflow-hidden rounded-full bg-muted">
            <div className="h-full w-full rounded-full bg-warn" />
          </div>
        </div>
      ) : agy !== null && a.five === null && a.week === null ? (
        <p data-testid="agy-tokens" className="min-w-0 flex-[1_1_14rem] text-xs text-muted-foreground">{agyLine(agy, now)}</p>
      ) : (
        <div className="flex min-w-0 flex-[1_1_14rem] flex-wrap gap-x-4 gap-y-1.5">
          <Bar label="5 hours" pct={a.five} resets={a.fiveResets} now={now} />
          <Bar label="week" pct={a.week} resets={a.weekResets} now={now} />
        </div>
      )}
      <button
        type="button"
        role="switch"
        aria-checked={a.inPool}
        aria-label={`${a.name} takes work in the run`}
        title={a.inPool ? "In the run's accounts" : "Out of the run's accounts"}
        disabled={disabled}
        onClick={onSwitch}
        className={cn("relative ml-auto inline-flex h-5 w-9 shrink-0 items-center rounded-full border transition-colors focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none disabled:opacity-50", a.inPool ? "bg-brand" : "bg-muted")}
      >
        <span className={cn("block size-3.5 rounded-full bg-background shadow transition-transform", a.inPool ? "translate-x-4.5" : "translate-x-0.5")} />
      </button>
    </div>
  );
}

// ---- Review finished now ----

/** The finished tickets no review has taken yet, with a button that starts every map's review at once. */
export function ReviewNow(): React.JSX.Element {
  const { state, tickets, writes, down, busy } = useBoard();
  const [pending, setPending] = useState(false);
  const [said, setSaid] = useState("");
  const waiting = state.queue.items.filter((i) => i.kind === "ticket" && i.state === "landed").length;
  const off = down || busy || pending || waiting === 0;
  // busy is on for the read-only phone page and chat card
  const nameOf = (map: string): string => {
    const t = tickets?.find((x) => x.map === map);
    return t === undefined ? map : mapTitle(t);
  };
  const press = async (): Promise<void> => {
    setPending(true);
    const out = await writes.reviewNow();
    setPending(false);
    say(out);
    setSaid(!out.ok ? "" : out.started.length === 0 ? "No review started: each map with finished tickets already has one running." : `Review started on ${out.started.map(nameOf).join(", ")}.`);
  };
  if (waiting === 0) {
    return (
      <div data-testid="review-now" className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
        <Button variant="outline" size="sm" disabled onClick={() => { void press(); }}>
          <IconChecklist aria-hidden />
          Review finished now
        </Button>
        <span className="text-muted-foreground">No finished ticket waits for a review.</span>
        {said !== "" && <span>{said}</span>}
      </div>
    );
  }
  // tickets wait: a banner at the top of Run, on every tab, with the count large
  return (
    <div data-testid="review-now" className="flex flex-wrap items-center gap-x-4 gap-y-3 rounded-xl border border-brand/40 bg-brand/10 px-4 py-3">
      <span data-testid="review-waiting" className="text-4xl leading-none font-semibold tabular-nums">{waiting}</span>
      <span className="flex min-w-40 flex-1 flex-col text-sm">
        <span className="font-medium">{waiting === 1 ? "finished ticket waits for its review" : "finished tickets wait for their review"}</span>
        <span className="text-muted-foreground">A map's finished tickets are reviewed when its run ends, or sooner: at 4 tickets, or after an hour.</span>
        {said !== "" && <span>{said}</span>}
      </span>
      <Button variant="brand" size="lg" disabled={off} onClick={() => { void press(); }} className="w-full text-base sm:w-auto">
        <IconChecklist aria-hidden />
        {`Review ${String(waiting)} finished now`}
      </Button>
    </div>
  );
}

// ---- Review this map now (ticket 297) ----

/** One map's finished tickets that wait for its review: what holds it, with a button that starts that review alone.
 * Nothing when the map has none. */
export function MapReview({ map }: { map: string }): React.JSX.Element | null {
  const { state, writes, down, busy } = useBoard();
  const [pending, setPending] = useState(false);
  const [said, setSaid] = useState("");
  // one the owner has to accept a changed Done when for is never taken by a review
  const waiting = state.queue.items.filter((i) => i.kind === "ticket" && i.state === "landed" && i.done_when_changed === undefined && i.key.startsWith(`${map}#`));
  if (waiting.length === 0) return null;
  const held = waiting.map(holdWords).find((w) => w !== null);
  const press = async (): Promise<void> => {
    setPending(true);
    const out = await writes.reviewNow(map);
    setPending(false);
    say(out);
    setSaid(!out.ok ? "" : out.started.length === 0 ? "No review started: one already runs for this map, or none can start yet." : "Review started.");
  };
  return (
    <div data-testid="map-review" data-map={map} className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
      <span className="min-w-0 flex-1">
        {`${plural(waiting.length, "finished ticket")} ${waiting.length === 1 ? "waits" : "wait"} for review`}
        {held !== undefined && <span className="text-muted-foreground">{`, held by: ${held}`}</span>}
        {said !== "" && <span className="text-muted-foreground">{`. ${said}`}</span>}
      </span>
      {/* busy is on for the read-only phone page and chat card */}
      <Button variant="outline" size="sm" disabled={down || busy || pending} onClick={() => { void press(); }}>
        <IconChecklist aria-hidden />
        Review this map now
      </Button>
    </div>
  );
}

/** The graph's map frames that have finished tickets waiting: one framed row a map, in its colour. */
export function MapReviews({ frames }: { frames: readonly NightFrame[] }): React.JSX.Element | null {
  const { state } = useBoard();
  const waits = new Set(state.queue.items.filter((i) => i.kind === "ticket" && i.state === "landed" && i.done_when_changed === undefined).map((i) => i.key.replace(/#\d+$/, "")));
  const its = frames.filter((f) => f.map !== "" && !f.hidden && waits.has(f.map));
  if (its.length === 0) return null;
  return (
    <div className="flex flex-col gap-1.5">
      {its.map((f) => (
        <section key={f.id} aria-label={`${f.title} review`} data-testid="map-frame" className="flex flex-col gap-1 rounded-lg border bg-card px-3 py-2" style={{ borderLeftColor: f.hue, borderLeftWidth: 6 }}>
          <h3 className="text-xs font-semibold">{f.title}</h3>
          <MapReview map={f.map} />
        </section>
      ))}
    </div>
  );
}
