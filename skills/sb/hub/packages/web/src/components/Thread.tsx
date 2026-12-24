/**
 * A session's thread: what it said (its last replies, as Markdown) and what you sent it, in order, then the questions
 * it waits on and a box to answer. A message reaches the session through its hooks, at its next step or turn.
 */
import { IconSend } from "@tabler/icons-react";
import { useLayoutEffect, useRef, useState } from "react";
import type * as React from "react";
import type { ThreadEntry } from "@sb-hub/contract";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/input";
import { READONLY } from "@/lib/api.ts";
import { agentOf, whenDelivered } from "@/lib/board.ts";
import { useThread } from "@/lib/hub.ts";
import { say } from "@/lib/notice.ts";
import { clock, type SessionCard } from "@/lib/sessions.ts";
import { cn } from "@/lib/utils";
import { useBoard } from "./context.tsx";
import { Markdown } from "./Markdown.tsx";
import { QuestionCard } from "./QuestionCard.tsx";

function Entry({ e }: { e: ThreadEntry }): React.JSX.Element {
  if (e.kind === "reply") {
    return (
      <li className="flex flex-col gap-0.5">
        <span className="text-xs text-muted-foreground">{clock(e.at)}</span>
        <Markdown text={e.text} />
      </li>
    );
  }
  const [words, tone] = e.delivered !== null ? [`delivered ${clock(e.delivered)}`, "text-ok"] : e.lost !== null ? ["not delivered: it ended first", "text-destructive"] : ["waiting", "text-warn"];
  return (
    <li className="ml-8 flex flex-col gap-0.5 self-end rounded-lg bg-brand/10 px-3 py-2">
      <span className="flex gap-2 text-xs">
        <span className="text-muted-foreground">You, {clock(e.at)}</span>
        <span className={cn("ml-auto", tone)}>{words}</span>
      </span>
      <p className="text-sm break-words whitespace-pre-wrap">{e.text}</p>
    </li>
  );
}

function ReplyBox({ c }: { c: SessionCard }): React.JSX.Element {
  const { state, writes, down } = useBoard();
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const ended = c.agent.state === "done";
  const off = down || sending || ended;
  const send = async (): Promise<void> => {
    if (off || text.trim() === "") return;
    setSending(true);
    const out = await writes.send(c.id, text.trim());
    setSending(false);
    if (out.ok) setText("");
    else say(out);
  };
  return (
    <form
      aria-label="Reply to it"
      className="flex flex-col gap-2"
      onSubmit={(ev) => {
        ev.preventDefault();
        void send();
      }}
    >
      <Textarea
        aria-label="Your reply"
        placeholder="Write to it"
        value={text}
        maxLength={4000}
        disabled={ended}
        onChange={(ev) => {
          setText(ev.target.value);
        }}
        onKeyDown={(ev) => {
          if (ev.key === "Enter" && (ev.metaKey || ev.ctrlKey)) {
            ev.preventDefault();
            void send();
          }
        }}
      />
      <div className="flex items-center gap-2">
        <span className="min-w-0 flex-1 text-xs text-muted-foreground">{whenDelivered(agentOf(state, c.id))}</span>
        <Button type="submit" size="xs" variant="brand" disabled={off || text.trim() === ""}>
          <IconSend aria-hidden />
          {sending ? "Sending…" : "Send"}
        </Button>
      </div>
    </form>
  );
}

export function Thread({ c }: { c: SessionCard }): React.JSX.Element {
  const { state } = useBoard();
  const { data, isPending, isError } = useThread(c.id);
  const entries = data?.entries ?? [];
  const questions = Object.entries(state.questions).filter(([, q]) => q.answer === null && (agentOf(state, q.agent)?.agent ?? q.agent) === c.id);
  const box = useRef<HTMLOListElement>(null);
  const pinned = useRef(true);
  // the list follows the newest line until you scroll up to read
  const last = entries.at(-1);
  const newest = last === undefined ? "" : `${last.id} ${String(last.text.length)}`;
  useLayoutEffect(() => {
    const el = box.current;
    if (el !== null && pinned.current) el.scrollTop = el.scrollHeight;
  }, [newest]);
  return (
    <section aria-label="Thread" className="flex flex-col gap-3">
      {entries.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          {isPending ? "Reading its replies…" : isError ? "The hub did not answer for its replies." : data?.known === true ? "It has said nothing yet." : "No replies to show yet. They come from Claude sessions only."}
        </p>
      ) : (
        <ol
          ref={box}
          role="log"
          aria-label="Replies and your messages"
          tabIndex={0}
          onScroll={(ev) => {
            const el = ev.currentTarget;
            pinned.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
          }}
          className="flex max-h-[50vh] flex-col gap-4 overflow-y-auto rounded-lg border p-3 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
        >
          {entries.map((e) => (
            <Entry key={`${e.kind} ${e.id}`} e={e} />
          ))}
        </ol>
      )}
      {questions.map(([id, q]) => (
        <QuestionCard key={id} id={id} q={q} />
      ))}
      {!READONLY && <ReplyBox c={c} />}
    </section>
  );
}
