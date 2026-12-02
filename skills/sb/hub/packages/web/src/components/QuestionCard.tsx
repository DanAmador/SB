/** A question a session asked, answered with one click before its default applies. */
import { IN_WIDGET, READONLY } from "@/lib/api.ts";
import { IconCheck, IconClock, IconHelpCircle } from "@tabler/icons-react";
import { useEffect, useState } from "react";
import type * as React from "react";
import type { Question } from "@sb-hub/contract";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { agentLabel, agentOf, dur, folder } from "@/lib/board.ts";
import { say } from "@/lib/notice.ts";
import { cn } from "@/lib/utils";
import { ToneIcon } from "./bits.tsx";
import { IconNotebook } from "@tabler/icons-react";
import { useBoard } from "./context.tsx";

/** The clock, once a second: question countdowns move between polls. */
export function useNow(): number {
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    const t = setInterval(() => {
      setNow(Date.now() / 1000);
    }, 1000);
    return () => {
      clearInterval(t);
    };
  }, []);
  return now;
}

/**
 * A box for the owner's own answer, under a question's options: Enter or the button sends what was typed to
 * `onSend`, which answers with whether it went through (a refusal keeps the text). Shared by the question cards and
 * the talk ticket's questions, so there is one way to type an answer.
 */
export function AnswerBox({ label, off, onSend }: { label: string; off: boolean; onSend: (text: string) => Promise<boolean> }): React.JSX.Element {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const send = async (): Promise<void> => {
    const said = text.trim();
    if (said === "" || busy) return;
    setBusy(true);
    const sent = await onSend(said);
    setBusy(false);
    if (sent) setText("");
  };
  return (
    <form
      className="flex gap-1.5"
      onSubmit={(ev) => {
        ev.preventDefault();
        void send();
      }}
    >
      <Input
        aria-label={label}
        value={text}
        maxLength={4000}
        disabled={off || busy}
        placeholder="Or type your own answer"
        className="min-w-0 flex-1"
        onChange={(ev) => {
          setText(ev.currentTarget.value);
        }}
      />
      <Button type="submit" size="xs" variant="outline" disabled={off || busy || text.trim() === ""} className="h-9 shrink-0">
        {busy ? "Sending…" : "Send"}
      </Button>
    </form>
  );
}

/** One button: every question still open gets its default, and the notice says which ones. */
export function TakeDefaults(): React.JSX.Element {
  const { writes, down } = useBoard();
  const [busy, setBusy] = useState(false);
  return (
    <Button
      size="xs"
      variant="outline"
      disabled={down || busy || (READONLY && !IN_WIDGET)}
      onClick={() => {
        setBusy(true);
        void writes.answerDefaults().then((out) => {
          setBusy(false);
          say(out);
        });
      }}
    >
      {busy ? "Answering…" : "Take all the defaults"}
    </Button>
  );
}

export function QuestionCard({ id, q }: { id: string; q: Question }): React.JSX.Element {
  const { state, ix, writes, down } = useBoard();
  const now = useNow();
  const [sending, setSending] = useState<string | null>(null);
  const decided = q.answer !== null;
  const left = q.deadline - now;
  const pending = !decided && left <= 0;
  const asker = agentOf(state, q.agent);
  const ticket = ix.byKey.get(asker?.agent ?? q.agent) ?? ix.byKey.get(q.agent);
  const off = decided || pending || down || sending !== null || (READONLY && !IN_WIDGET);
  const choose = async (o: string): Promise<void> => {
    setSending(o);
    const out = await writes.answer(id, o);
    setSending(null);
    if (!out.ok) say(out);
  };
  const type = async (words: string): Promise<boolean> => {
    const out = await writes.answer(id, words, true);
    if (!out.ok) say(out);
    return out.ok;
  };
  return (
    <article
      aria-label={`Question from ${asker ? agentLabel(asker) : q.agent}`}
      className={cn("flex flex-col gap-2 rounded-lg border bg-card p-3", decided ? "opacity-70" : "border-brand/40 shadow-sm")}
    >
      <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
        <ToneIcon icon={IconHelpCircle} tone="brand" label="question" />
        <span className="truncate font-medium text-foreground">{asker ? agentLabel(asker) : q.agent.slice(0, 6)}</span>
        {asker?.project !== undefined && <span className="truncate">· {folder(asker.project)}</span>}
        {ticket?.links.ticket != null && (
          <a href={ticket.links.ticket} aria-label="Open its ticket in Obsidian" title="Open its ticket in Obsidian" className="-my-1.5 inline-flex size-6 shrink-0 items-center justify-center rounded-md hover:bg-accent hover:text-foreground">
            <IconNotebook className="size-4" aria-hidden />
          </a>
        )}
        <span className="ml-auto flex shrink-0 items-center gap-1">
          {decided ? (
            q.by === "default" ? "default applied" : q.by === "you" ? "you chose" : `chosen by ${q.by ?? ""}`
          ) : pending ? (
            <span className="text-warn">deciding…</span>
          ) : (
            <span className={cn("flex items-center gap-1", left < 60 && "font-medium text-warn")} title="the default applies then">
              <IconClock className="size-3.5" aria-hidden />
              {dur(left)} left
            </span>
          )}
        </span>
      </div>
      <p className="text-sm leading-snug text-pretty">{q.q}</p>
      <div className="flex flex-wrap gap-1.5">
        {q.options.map((o) => {
          const chosen = decided && o === q.answer;
          return (
            <Button
              key={o}
              size="xs"
              variant={chosen ? "secondary" : o === q.default ? "default" : "outline"}
              disabled={off}
              className={cn("h-auto min-h-7 max-w-full shrink py-1 whitespace-normal text-left", chosen && "opacity-100")}
              onClick={() => {
                void choose(o);
              }}
            >
              {chosen && <IconCheck aria-hidden />}
              {sending === o ? "Sending…" : o}
              {o === q.default && <span className="font-normal opacity-70">· default</span>}
            </Button>
          );
        })}
      </div>
      {!decided && <AnswerBox label="Your own answer" off={off} onSend={type} />}
      {decided && q.options.every((o) => o !== q.answer) && <p className="text-sm">You wrote: {q.answer}</p>}
    </article>
  );
}
