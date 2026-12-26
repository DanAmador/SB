/**
 * The side panel, a shadcn Sheet: a ticket's place in the queue and what its worker left, then the same actions as
 * the old panel. What the vault already shows (comments, handoffs) opens in Obsidian instead of being copied here.
 */
import { IconArrowBackUp, IconChevronDown, IconChevronUp, IconListNumbers, IconMail, IconNotebook, IconPlayerStop } from "@tabler/icons-react";
import { useState } from "react";
import type * as React from "react";
import type { TicketAction, TicketDetail } from "@sb-hub/contract";
import { IN_WIDGET, READONLY } from "@/lib/api.ts";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input, Label, Select, Textarea } from "@/components/ui/input";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import type { QueueItem, TicketRow } from "@sb-hub/contract";
import { addable, agentOf, ago, dur, firstLine, folder, itemProject, itemTitle, liveOf, mapTitle, openState, plainReason, projOf, type RowState, type TicketIndex } from "@/lib/board.ts";
import { BADGE_TONE, canQueueAgain, hasLanded, itemStatus, type StatusTone } from "@/lib/status.ts";
import { useTicketDetail } from "@/lib/hub.ts";
import { useDocked } from "@/lib/dock.ts";
import { setLink, useLink } from "@/lib/link.ts";
import { say } from "@/lib/notice.ts";
import { usedWords } from "@/lib/tries.ts";
import { cn } from "@/lib/utils";
import { who } from "@/lib/who.ts";
import { Checks, Pictures, StateIcon, WhoLabels } from "./bits.tsx";
import { AnswerBox } from "./QuestionCard.tsx";
import { SteerBlock } from "./SteerBlock.tsx";
import { AccountPicker } from "./AccountPicker.tsx";
import { useBoard } from "./context.tsx";
import { WhatHappened } from "./WhatHappened.tsx";
import { TicketLinks } from "./TicketLinks.tsx";
import { FinishActions, GoodEnough, LandAgain, OutcomeStep } from "./EndedRuns.tsx";

/** The ticket's last queue item: on the line, else the cleared one that ended last. Exported for its test. */
export const lastItem = (items: readonly QueueItem[], cleared: readonly QueueItem[] | undefined, key: string): QueueItem | null =>
  items.find((x) => x.key === key) ?? (cleared ?? []).filter((x) => x.key === key).reduce<QueueItem | null>((a, b) => (a === null || (b.ended ?? 0) > (a.ended ?? 0) ? b : a), null);

const ROW_TONE: Readonly<Record<RowState, StatusTone>> = {
  "can run now": "ok",
  "can run after another": "ok",
  queued: "muted",
  running: "brand",
  "needs a decision": "brand",
  "no checks": "warn",
  "no Done when": "warn",
  "not ready": "warn",
  claimed: "muted",
  "stuck behind another": "warn",
  done: "ok",
  "out of scope": "muted",
};

/**
 * The sheet's badge in plain words: how its last run ended (or stands) when it ran, else where the open ticket is.
 * Exported for its test.
 */
export function sheetBadge(t: TicketRow | null, i: QueueItem | null, ix: TicketIndex, live: ReturnType<typeof liveOf>, closed: boolean): { words: string; tone: StatusTone } | null {
  if (i !== null && i.state !== "queued") {
    const st = itemStatus(i);
    // the owner closed it since: nothing left to look at
    if (closed && st.kind === "landed") return { words: "closed, its work landed", tone: "ok" };
    return { words: st.words, tone: st.tone };
  }
  if (t !== null) {
    const state = openState(t, ix, live).state;
    return { words: state, tone: ROW_TONE[state] };
  }
  return closed ? { words: "closed", tone: "muted" } : null;
}

export function DetailSheet(): React.JSX.Element {
  const { t } = useLink();
  // on Run's Flow tab the ticket opens beside the graph instead (FlowDesk)
  const docked = useDocked();
  const open = t !== "" && !docked;
  return (
    <Sheet
      open={open}
      onOpenChange={(o) => {
        if (!o) setLink({ t: "" });
      }}
    >
      <SheetContent aria-describedby={undefined} className="overflow-y-auto">
        {t.startsWith("p:") ? <ProjectPanel path={t.slice(2)} /> : open ? <TicketPanel key={t} itemKey={t} /> : null}
      </SheetContent>
    </Sheet>
  );
}

function ObsidianButton({ href, words, main }: { href: string; words: string; main?: boolean }): React.JSX.Element {
  return (
    <Button asChild size="xs" variant={main === true ? "default" : "outline"}>
      <a href={href} title={`${words} in Obsidian`}>
        <IconNotebook aria-hidden />
        {words}
      </a>
    </Button>
  );
}

function Block({ title, children }: { title: string; children: React.ReactNode }): React.JSX.Element {
  return (
    <section className="flex flex-col gap-1.5">
      <h3 className="text-xs font-medium text-muted-foreground">{title}</h3>
      {children}
    </section>
  );
}

const obsidian = (u: string | undefined): string | null => (u?.startsWith("obsidian://") === true ? u : null);

/** The panel is a digest: title, state, why in one line, checks and pictures, and the actions. Everything longer opens in Obsidian. */
export function TicketPanel({ itemKey }: { itemKey: string }): React.JSX.Element {
  const { state, ix, qv } = useBoard();
  const detail = useTicketDetail(itemKey);
  const t = ix.byKey.get(itemKey) ?? null;
  const i = lastItem(state.queue.items, state.queue.cleared, itemKey);
  const d = detail.data;
  const title = t?.title ?? (i ? itemTitle(i, null) : (d?.title ?? "Ticket"));
  const where = t ? `${projOf(t.map)} · ${mapTitle(t)}` : i ? itemProject(i, null) : "";
  const badge = sheetBadge(t, i, ix, liveOf(state), d?.open === false);
  const st = i ? itemStatus(i) : null;
  const isJob = i?.kind === "job";
  const used = usedWords(i?.sessions);
  let status = "";
  if (i) {
    if (i.state === "running") {
      const step = agentOf(state, i.key)?.note ?? firstLine(i.note);
      status = `Running on ${i.runner ?? i.agent ?? ""} for ${dur(state.now - (i.started ?? state.now))}${step ? `: ${step}` : ""}`;
    } else if (i.state === "queued") {
      const n = qv.queuedKeys.indexOf(i.key) + 1;
      status = `Queued, number ${n > 0 ? String(n) : "–"} in line${i.agent !== null ? `, on ${i.agent}` : ""}`;
    } else {
      const words = itemStatus(i).words;
      status = `${words[0]?.toUpperCase() ?? ""}${words.slice(1)}${i.ended != null ? ` ${ago(state.now, i.ended)}` : ""}${i.commit !== null ? `, commit ${i.commit.slice(0, 9)}` : ""}`;
    }
  }
  const ticketUri = t?.links.ticket ?? i?.links.ticket ?? obsidian(d?.uri);
  const mapUri = t?.links.map ?? i?.links.map ?? obsidian(d?.map_uri);
  const board = i?.links.board ?? t?.links.board ?? null;
  const why = firstLine(t?.why ?? (i?.kind === "job" ? i.prompt : ""));
  const buttons: [string, string | null][] = [["Open in Obsidian", ticketUri], ["Map", mapUri], ["Run board", board], ["Report", i?.links.report ?? null], ["Review", i?.links.review ?? null], ["Log", i?.links.log ?? null]];
  const shown = buttons.filter((x): x is [string, string] => x[1] !== null);
  return (
    <>
      <SheetHeader>
        <SheetTitle>{title}</SheetTitle>
        <SheetDescription className="flex flex-wrap items-center gap-2">
          <span>{where}</span>
          {badge !== null && <Badge tone={BADGE_TONE[badge.tone]} data-testid="sheet-badge">{badge.words}</Badge>}
        </SheetDescription>
        {why && <p className="line-clamp-1 text-sm text-muted-foreground">{why}</p>}
        {shown.length > 0 && (
          <nav aria-label="In Obsidian" className="mt-2 flex flex-wrap gap-1.5">
            {shown.map(([words, href], n) => (
              <ObsidianButton key={words} href={href} words={words} main={n === 0 && words === "Open in Obsidian"} />
            ))}
          </nav>
        )}
      </SheetHeader>
      <div className="flex flex-col gap-5 px-6 py-5">
        <TicketLinks
          itemKey={itemKey}
          itemOf={(key) => lastItem(state.queue.items, state.queue.cleared, key)}
          badgeOf={(key, mt, status) => {
            const closed = (mt?.status ?? status) === "resolved";
            const known = sheetBadge(ix.byKey.get(key) ?? null, lastItem(state.queue.items, state.queue.cleared, key), ix, liveOf(state), closed);
            return known ?? (mt !== undefined ? { words: mt.state, tone: "muted" } : null);
          }}
        />
        {i && (
          <Block title="In the queue">
            <p className="flex flex-wrap gap-1 empty:hidden">
              <WhoLabels who={who(state.installed, i)} />
            </p>
            <p className="text-sm">{status}</p>
            {used !== null && <p className="text-sm text-muted-foreground" data-testid="used">Used {used}</p>}
            {st?.kind === "waiting" && <p className="text-sm text-warn">{firstLine(i.note)}</p>}
            {(st?.kind === "landed" || st?.kind === "short" || st?.kind === "stopped") && <p className={cn("text-sm", st.tone === "bad" ? "text-destructive" : "text-warn")}>{plainReason(i)}</p>}
            <Checks checks={i.checks ?? []} />
            <Pictures item={i} full />
          </Block>
        )}
        {t?.checks.length === 0 && t.state !== "not ready" && <p className="text-sm text-warn">It has no checks: the review of its Done when is its only check.</p>}
        {t?.state === "not ready" && <p className="text-sm text-warn">{`It cannot be queued: ${t.reason}.`}</p>}
        <WhatHappened itemKey={itemKey} item={i} run={null} paths={t?.paths ?? []} />
        <QueueActions itemKey={itemKey} />
        {d !== undefined && d.asks.length > 0 && !isJob && <AsksBlock itemKey={itemKey} asks={d.asks} open={d.open} />}
        {t && !isJob && <SteerBlock t={t} running={i?.state === "running" || i?.state === "review"} />}
        {!isJob && <TicketActions itemKey={itemKey} mapChecks={d?.map_checks ?? null} />}
      </div>
    </>
  );
}

/** A talk ticket's questions: each with its ➡️ default, the owner's ruling or a box for one, and one button for every default. */
export function AsksBlock({ itemKey, asks, open }: { itemKey: string; asks: TicketDetail["asks"]; open: boolean }): React.JSX.Element {
  const { writes, down } = useBoard();
  const still = asks.filter((a) => a.answer === null);
  const off = down || !open || (READONLY && !IN_WIDGET);
  return (
    <Block title="Questions on this ticket">
      <ul className="flex flex-col gap-3">
        {asks.map((a) => (
          <li key={a.q} className="flex flex-col gap-1.5 rounded-lg border bg-card p-3">
            <p className="text-sm leading-snug text-pretty">{a.q}</p>
            <p className="text-xs text-muted-foreground">➡️ default: {a.default}</p>
            {a.answer !== null ? (
              <p className="text-sm">
                <span className="font-medium">R:</span> {a.answer}
              </p>
            ) : (
              <AnswerBox
                label={`Your answer to: ${a.q}`}
                off={off}
                onSend={async (words) => {
                  const out = await writes.ticketAnswer(itemKey, a.q, words);
                  say(out);
                  return out.ok;
                }}
              />
            )}
          </li>
        ))}
      </ul>
      {still.length === 0 ? (
        <p className="text-sm text-ok">Every question is answered. The answers are on the ticket, as R: comments.</p>
      ) : (
        <div>
          <Button
            size="xs"
            variant="outline"
            disabled={off}
            onClick={() => {
              void writes.ticketDefaults(itemKey).then(say);
            }}
          >
            Take all the defaults
          </Button>
        </div>
      )}
    </Block>
  );
}

function QueueActions({ itemKey }: { itemKey: string }): React.JSX.Element | null {
  const { state, ix, qv, enqueue, unqueue, move, down, busy } = useBoard();
  const t = ix.byKey.get(itemKey);
  const i = lastItem(state.queue.items, state.queue.cleared, itemKey);
  const off = down || busy;
  if (i?.state === "running") return <RunningActions itemKey={itemKey} waiting={false} />;
  if (i?.state === "recheck") return <RunningActions itemKey={itemKey} waiting={true} />; // its only way out of the queue
  if (i?.kind === "job" || t === undefined) return null;
  if (i !== null && i.outcome === "no_check" && !qv.live.has(itemKey)) {
    return (
      <Block title="The check could not run">
        <OutcomeStep i={i} action="recheck" />
      </Block>
    );
  }
  // it fell short with work to go on from: closing, landing and starting afresh are in the menu beside it
  if (i !== null && itemStatus(i).action === "finish it" && !qv.live.has(itemKey) && addable(t, ix)) {
    return (
      <Block title={hasLanded(i) ? "Its work landed, but fell short" : "Queue"}>
        <FinishActions i={i} title={t.title} />
      </Block>
    );
  }
  // its work landed: the main button closes it as it is; Queue it would pay for finished work
  if (i !== null && hasLanded(i) && i.state === "failed") {
    return (
      <Block title="Its work landed">
        <div className="flex flex-wrap items-center gap-2">
          <GoodEnough i={i} size="sm" />
        </div>
      </Block>
    );
  }
  const queued = i?.state === "queued";
  const again = i !== null && itemStatus(i).action === "land again"; // its commit waits: landing it costs no worker
  const at = qv.queuedKeys.indexOf(itemKey);
  // Queue it only for a ticket that never ran or ended without landed work: never one in checks or waiting for them
  // a run that asked for the owner is queued from here once they have answered
  if (!queued && (qv.live.has(itemKey) || !addable(t, ix) || !(canQueueAgain(i) || i?.outcome === "needs_you"))) return null;
  return (
    <Block title="Queue">
      <div className="flex flex-wrap items-center gap-2">
        {queued ? (
          <>
            <Button size="sm" variant="outline" disabled={off || at <= 0} onClick={() => void move(itemKey, at - 1)}>
              <IconChevronUp aria-hidden />
              Up
            </Button>
            <Button size="sm" variant="outline" disabled={off || at < 0 || at >= qv.queuedKeys.length - 1} onClick={() => void move(itemKey, at + 1)}>
              <IconChevronDown aria-hidden />
              Down
            </Button>
            <Button size="sm" variant="outline" disabled={off} onClick={() => void unqueue(itemKey)}>
              <IconArrowBackUp aria-hidden />
              Unqueue
            </Button>
            <AccountPicker itemKey={itemKey} chosen={i.agent} title={t.title} />
          </>
        ) : (
          <>
            {again && <LandAgain itemKey={itemKey} size="sm" />}
            <Button size="sm" variant={again ? "outline" : "brand"} disabled={off} onClick={() => void enqueue(itemKey)}>
              <IconListNumbers aria-hidden />
              Queue it
            </Button>
          </>
        )}
      </div>
    </Block>
  );
}

/** The worker's Message and Stop. Stop asks why, confirms, and the hub kills the worker's whole process group within
 * seconds: the ticket ends "stopped by you" with the reason, its work stays where it is, the queue moves on.
 * `waiting`: a ticket waiting to recheck has no worker, so only Stop shows, and it takes the ticket out of the queue. */
function RunningActions({ itemKey, waiting }: { itemKey: string; waiting: boolean }): React.JSX.Element {
  const { state, queueWrite, openMessage, down, busy } = useBoard();
  const asked = state.queue.items.find((x) => x.key === itemKey)?.stop_asked;
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [sure, setSure] = useState(false);
  const [working, setWorking] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const close = (): void => {
    setOpen(false);
    setSure(false);
    setErr(null);
  };
  const stop = async (): Promise<void> => {
    setWorking(true);
    const out = await queueWrite("POST /api/queue/stop", { key: itemKey, reason: reason.trim(), version: state.queue.version }, "Stopping: it ends within seconds and its work stays where it is.");
    setWorking(false);
    setSure(false);
    if (out.ok) {
      setOpen(false);
      setReason("");
    } else setErr(out.words);
  };
  return (
    <Block title={waiting ? "Waiting to land" : "Its worker"}>
      <div className="flex flex-wrap items-center gap-2">
        {!waiting && <Button
          size="sm"
          variant="outline"
          disabled={down}
          onClick={() => {
            openMessage(itemKey);
          }}
        >
          <IconMail aria-hidden />
          Message
        </Button>}
        {asked === undefined && (
          <Button
            size="sm"
            variant={open ? "secondary" : "outline"}
            className={cn(!open && "text-destructive")}
            aria-expanded={open}
            disabled={down}
            onClick={() => {
              if (open) close();
              else setOpen(true);
            }}
          >
            <IconPlayerStop aria-hidden />
            Stop
          </Button>
        )}
      </div>
      {asked !== undefined && (
        <p role="status" className="mt-2 text-sm break-words text-muted-foreground">
          Stopping, by you: {asked.reason}
        </p>
      )}
      {asked === undefined && open && (
        <form
          className="mt-2 flex flex-col gap-2 rounded-lg border bg-card p-3"
          onSubmit={(ev) => {
            ev.preventDefault();
            if (!reason.trim()) {
              setErr("Say why first.");
              return;
            }
            setErr(null);
            setSure(true);
          }}
        >
          <Label>
            Why it stops (it goes on the ticket)
            <Input value={reason} maxLength={300} placeholder="e.g. it edits the wrong checkout" autoFocus onChange={(ev) => { setReason(ev.currentTarget.value); setSure(false); }} />
          </Label>
          {err !== null && (
            <p role="alert" className="text-sm text-destructive">
              {err}
            </p>
          )}
          {sure ? (
            <div role="alert" className="flex flex-col gap-2 rounded-md bg-warn-soft p-2.5 text-sm">
              <span className="break-words">
                {waiting
                  ? <>Take it out of the queue: “{reason.trim()}”? It never lands; its work stays on its branch, and the ticket is released with your reason.</>
                  : <>Stop this worker now: “{reason.trim()}”? Its process ends within seconds; what it changed stays where it is, and the ticket is released with your reason.</>}
              </span>
              <div className="flex gap-2">
                <Button type="button" size="xs" variant="destructive" disabled={working || down || busy} autoFocus onClick={() => void stop()}>
                  {working ? "Stopping…" : "Yes, stop it"}
                </Button>
                <Button type="button" size="xs" variant="ghost" disabled={working} onClick={() => { setSure(false); }}>
                  Cancel
                </Button>
              </div>
            </div>
          ) : (
            <div className="flex gap-2">
              <Button type="submit" size="xs" variant="destructive" disabled={down}>
                Stop…
              </Button>
              <Button type="button" size="xs" variant="ghost" onClick={close}>
                Cancel
              </Button>
            </div>
          )}
        </form>
      )}
    </Block>
  );
}

/** A ticket action: the button that picks it, what the confirmation says, and the yes button. */
const ACTS: Readonly<Record<TicketAction, readonly [string, string, string]>> = {
  comment: ["Comment", "Add this comment", "Yes, add it"],
  answer: ["Answer", "Save this as your answer to the question", "Yes, answer"],
  defaults: ["Take the defaults", "Answer every open question with its default", "Yes, take them"],
  rule: ["Answer", "Save this as your answer", "Yes, answer"],
  done: ["Done", "Mark it done with this line", "Yes, mark it done"],
  drop: ["Drop", "Drop it, out of scope, with this reason", "Yes, drop it"],
  release: ["Release", "Release the claim: it goes back to open", "Yes, release it"],
  tier: ["Model", "Run it on this model", "Yes, set it"],
  recheck: ["Recheck", "Run its checks again now (its commit is kept, the worker does not run again)", "Yes, recheck"],
  checks: ["Checks for the map", "Set the checks of its map (every ticket of the map)", "Yes, set them"],
  done_when: ["Done when", "Replace its Done when", "Yes, replace it"],
  paths: ["Files", "Replace its files", "Yes, replace them"],
  after: ["Comes after", "Replace what it comes after", "Yes, replace it"],
  done_when_accept: ["Accept new Done when", "Keep the Done when as it is now; its checks run again and it lands", "Yes, accept it"],
  done_when_restore: ["Put old Done when back", "Put back the Done when its run was handed; its checks run again and it lands", "Yes, put it back"],
};

/** The actions that send no typed line. */
const NO_TEXT: ReadonlySet<TicketAction> = new Set<TicketAction>(["release", "recheck", "done_when_accept", "done_when_restore"]);

function TicketActions({ itemKey, mapChecks }: { itemKey: string; mapChecks: readonly string[] | null }): React.JSX.Element | null {
  const { ix, writes, down, state } = useBoard();
  const t = ix.byKey.get(itemKey);
  const waitingChecks = state.queue.items.some((x) => x.key === itemKey && x.state === "recheck");
  const queued = state.queue.items.find((x) => x.key === itemKey);
  const changed = queued?.kind === "ticket" ? queued.done_when_changed : undefined;
  const [action, setAction] = useState<TicketAction | null>(null);
  const [text, setText] = useState("");
  const [commit, setCommit] = useState("");
  const [confirm, setConfirm] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const available: TicketAction[] = t ? ["comment", "done", "drop", ...(t.status === "claimed" ? (["release"] as const) : []), ...(waitingChecks && !changed ? (["recheck"] as const) : []), ...(changed ? (["done_when_accept", "done_when_restore"] as const) : []), "tier", "checks"] : ["comment"];
  const pick = (a: TicketAction): void => {
    setAction(a === action ? null : a);
    setConfirm(false);
    setErr(null);
    setCommit("");
    setText(a === "tier" ? (t?.tier ?? "sonnet") : a === "checks" ? (mapChecks ?? []).join("; ") : "");
  };
  // the form closes at once and the page draws the change; a refusal opens it again, with what was typed and why
  const go = async (): Promise<void> => {
    if (action === null) return;
    const a = action;
    const body = NO_TEXT.has(a) ? { key: itemKey } : a === "done" && commit.trim() ? { key: itemKey, text: text.trim(), commit: commit.trim() } : { key: itemKey, text: text.trim() };
    setConfirm(false);
    setAction(null);
    const out = await writes.ticket(a, body, `Done: ${ACTS[a][1].toLowerCase()}.`);
    say(out);
    if (!out.ok) {
      setAction(a);
      setErr(out.words);
    }
  };
  return (
    <Block title="Actions">
      {changed && (
        <div role="alert" className="mb-2 flex flex-col gap-1.5 rounded-md bg-warn-soft p-2.5 text-sm">
          <span className="font-medium">Done when changed: nothing landed. Accept the new list or put the old one back.</span>
          <span className="text-xs text-muted-foreground">Its run was handed</span>
          <pre className="whitespace-pre-wrap break-words font-mono text-xs">{changed.was || "(empty)"}</pre>
          <span className="text-xs text-muted-foreground">The ticket says now</span>
          <pre className="whitespace-pre-wrap break-words font-mono text-xs">{changed.now || "(empty)"}</pre>
        </div>
      )}
      <div className="flex flex-wrap gap-1.5" role="group" aria-label="Ticket actions">
        {available.map((a) => (
          <Button
            key={a}
            size="xs"
            variant={action === a ? "secondary" : "outline"}
            aria-pressed={action === a}
            disabled={down}
            className={cn(a === "drop" && action !== a && "text-destructive")}
            onClick={() => {
              pick(a);
            }}
          >
            {ACTS[a][0]}
          </Button>
        ))}
      </div>
      {action !== null && (
        <form
          className="mt-2 flex flex-col gap-2 rounded-lg border bg-card p-3"
          onSubmit={(ev) => {
            ev.preventDefault();
            if (!NO_TEXT.has(action) && !text.trim()) {
              setErr("Type it first.");
              return;
            }
            setErr(null);
            setConfirm(true);
          }}
        >
          {action === "comment" && (
            <Label>
              Comment, added under the ticket's Comments with today's date
              <Textarea value={text} maxLength={4000} onChange={(ev) => { setText(ev.currentTarget.value); }} />
            </Label>
          )}
          {action === "done" && (
            <>
              <Label>
                What was done, in one line
                <Input value={text} maxLength={300} placeholder="e.g. fixed by hand in the editor" onChange={(ev) => { setText(ev.currentTarget.value); }} />
              </Label>
              <Label>
                Its commit, optional
                <Input value={commit} maxLength={40} onChange={(ev) => { setCommit(ev.currentTarget.value); }} />
              </Label>
            </>
          )}
          {action === "drop" && (
            <Label>
              Why it is out of scope
              <Input value={text} maxLength={300} placeholder="e.g. replaced by another ticket" onChange={(ev) => { setText(ev.currentTarget.value); }} />
            </Label>
          )}
          {action === "release" && <p className="text-sm text-muted-foreground">{t?.reason ?? "claimed"}</p>}
          {action === "tier" && (
            <Label>
              The model it runs on
              <Select value={text} onChange={(ev) => { setText(ev.currentTarget.value); }}>
                <option value="haiku">haiku</option>
                <option value="sonnet">sonnet</option>
                <option value="opus">opus</option>
              </Select>
            </Label>
          )}
          {action === "checks" && (
            <Label>
              Checks of its map, separated by ;
              <Input value={text} maxLength={2000} placeholder="e.g. pnpm typecheck; pnpm test" onChange={(ev) => { setText(ev.currentTarget.value); }} />
            </Label>
          )}
          {err !== null && (
            <p role="alert" className="text-sm text-destructive">
              {err}
            </p>
          )}
          {confirm ? (
            <div role="alert" className="flex flex-col gap-2 rounded-md bg-warn-soft p-2.5 text-sm">
              <span>
                {ACTS[action][1]}
                {text.trim() && !NO_TEXT.has(action) ? `: “${text.trim()}”` : ""}
                {commit.trim() ? `, commit ${commit.trim()}` : ""}?
              </span>
              <div className="flex gap-2">
                <Button type="button" size="xs" variant={action === "drop" ? "destructive" : "default"} disabled={down} autoFocus onClick={() => void go()}>
                  {ACTS[action][2]}
                </Button>
                <Button type="button" size="xs" variant="ghost" onClick={() => { setConfirm(false); }}>
                  Cancel
                </Button>
              </div>
            </div>
          ) : (
            <div>
              <Button type="submit" size="xs" variant={action === "drop" ? "destructive" : "default"} disabled={down}>
                {ACTS[action][0]}…
              </Button>
            </div>
          )}
        </form>
      )}
    </Block>
  );
}

/** A project's repo, Unity and provider widgets, and its sessions. */
function ProjectPanel({ path }: { path: string }): React.JSX.Element {
  const { state, agents } = useBoard();
  const panels = state.providers[path] ?? [];
  const sessions = agents.sessions.filter((a) => a.project === path);
  return (
    <>
      <SheetHeader>
        <SheetTitle>{folder(path) || "No project"}</SheetTitle>
        <SheetDescription className="font-mono text-xs break-all">{path}</SheetDescription>
      </SheetHeader>
      <div className="flex flex-col gap-5 px-6 py-5">
        {panels.length === 0 && <p className="text-sm text-muted-foreground">No repo, Unity or provider widgets for it yet.</p>}
        {panels.map((p) => (
          <Block key={p.title} title={p.title}>
            <ul className="flex flex-col gap-1.5">
              {p.widgets.map((w, n) => {
                const ww = w as { kind?: string; label?: string; value?: unknown; level?: unknown; lines?: unknown };
                if (ww.kind === "log" && Array.isArray(ww.lines)) {
                  return (
                    <li key={n}>
                      <p className="text-xs text-muted-foreground">{ww.label}</p>
                      <pre className="max-h-48 overflow-auto rounded-md bg-muted p-2 font-mono text-[11px] whitespace-pre-wrap">{ww.lines.map(String).join("\n")}</pre>
                    </li>
                  );
                }
                const tone = ww.level === "bad" ? "bg-destructive" : ww.level === "warn" ? "bg-warn" : ww.level === "ok" ? "bg-ok" : "bg-muted-foreground";
                return (
                  <li key={n} className="flex items-center gap-2 text-sm">
                    <span className={cn("size-2 shrink-0 rounded-full", tone)} aria-hidden />
                    <span className="text-muted-foreground">{ww.label}</span>
                    <span className="ml-auto truncate">{typeof ww.value === "string" || typeof ww.value === "number" ? String(ww.value) : ""}</span>
                  </li>
                );
              })}
            </ul>
          </Block>
        ))}
        {sessions.length > 0 && (
          <Block title="Its sessions">
            <ul className="flex flex-col gap-1">
              {sessions.map((a) => (
                <li key={a.agent} className="flex items-center gap-2 text-sm">
                  <StateIcon state={a.state} />
                  {a.title ?? a.name ?? a.agent.slice(0, 6)}
                </li>
              ))}
            </ul>
          </Block>
        )}
      </div>
    </>
  );
}
