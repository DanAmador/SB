/**
 * Home's box for plain words (ticket 336): Send gets a short answer under it from the hub's quick session; Plan this
 * opens a new Code chat in Claude with `/sb` and the words filled in, not sent. The last few questions stay.
 */
import { IconExternalLink, IconSend } from "@tabler/icons-react";
import { useState } from "react";
import type * as React from "react";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/input";
import { projOf } from "@/lib/board.ts";
import { ask, clearAsked, useAsked, useQuickAnswer, type Asked } from "@/lib/hub.ts";
import { Fold } from "./bits.tsx";
import { useBoard } from "./context.tsx";
import { Markdown } from "./Markdown.tsx";

/** The link Claude's desktop app opens as a new Code chat (support.claude.com, "Open Claude Desktop with a link"):
 * `q` fills the composer without sending, `folder` asks the owner to confirm the working directory. */
export function planLink(words: string, folder: string): string {
  return `claude://code/new?q=${encodeURIComponent(`/sb ${words}`)}${folder === "" ? "" : `&folder=${encodeURIComponent(folder)}`}`;
}

export function AskBox(): React.JSX.Element {
  const { scope, tickets, down } = useBoard();
  const asked = useAsked();
  const [words, setWords] = useState("");
  const [picked, setPicked] = useState("");
  const [sending, setSending] = useState(false);
  const [err, setErr] = useState("");
  // each project's checkout, as its tickets name it
  const folders = new Map((tickets ?? []).flatMap((t) => (t.repo ? [[projOf(t.map), t.repo] as const] : [])));
  const project = scope.project || (folders.size === 1 ? ([...folders.keys()][0] ?? "") : folders.has(picked) ? picked : "");
  const text = words.trim();
  const send = async (): Promise<void> => {
    if (text === "" || sending || down) return;
    setSending(true);
    const out = await ask(text, { project, map: scope.map });
    setSending(false);
    setErr(out.ok ? "" : `Not sent: ${out.words}`);
    if (out.ok) setWords("");
  };
  const [newest, ...older] = asked;
  return (
    <section aria-label="Ask sb" data-testid="ask" className="flex flex-col gap-2 rounded-xl border bg-card px-4 py-2.5">
      <form
        className="flex flex-col gap-2 sm:flex-row sm:items-center"
        autoComplete="off"
        onSubmit={(ev) => {
          ev.preventDefault();
          void send();
        }}
      >
        <Input
          className="sm:flex-1"
          aria-label="Ask, or add an idea"
          placeholder="Ask, or add an idea"
          maxLength={2000}
          value={words}
          onChange={(ev) => {
            setWords(ev.currentTarget.value);
          }}
        />
        <div className="flex flex-wrap items-center justify-end gap-2">
          {scope.project === "" && folders.size > 1 && (
            <Select
              className="w-full sm:w-auto sm:max-w-40"
              aria-label="Project"
              value={project}
              onChange={(ev) => {
                setPicked(ev.currentTarget.value);
              }}
            >
              <option value="">Any project</option>
              {[...folders.keys()].sort().map((p) => (
                <option key={p} value={p}>
                  {p}
                </option>
              ))}
            </Select>
          )}
          <Button type="submit" size="sm" disabled={text === "" || sending || down} title="A short answer, here">
            <IconSend aria-hidden />
            Send
          </Button>
          {text === "" ? (
            <Button type="button" size="sm" variant="outline" disabled>
              Plan this
              <IconExternalLink aria-hidden />
            </Button>
          ) : (
            <Button asChild size="sm" variant="outline">
              <a href={planLink(text, folders.get(project) ?? "")} title="Opens a chat in the Claude app with your words in it; you send it there">
                Plan this
                <IconExternalLink aria-hidden />
              </a>
            </Button>
          )}
        </div>
      </form>
      {err !== "" && (
        <p role="alert" className="text-sm text-destructive">
          {err}
        </p>
      )}
      {newest !== undefined && (
        <div className="flex flex-col gap-1 border-t pt-2">
          <div className="flex items-start justify-between gap-2">
            <p className="min-w-0 text-sm font-medium break-words">{newest.words}</p>
            <Button type="button" size="xs" variant="ghost" className="shrink-0 text-muted-foreground" onClick={clearAsked}>
              Clear
            </Button>
          </div>
          <Answer key={newest.id} a={newest} />
          {older.map((a) => (
            <Fold key={a.id} className="border-t py-1" summary={<span className="min-w-0 truncate text-muted-foreground">{a.words}</span>}>
              <Answer a={a} />
            </Fold>
          ))}
        </div>
      )}
    </section>
  );
}

function Answer({ a }: { a: Asked }): React.JSX.Element {
  const q = useQuickAnswer(a.id);
  const d = q.data;
  const open = d?.state === "waiting" || d?.state === "working";
  return (
    <div data-testid="answer" aria-live="polite">
      {d === null ? (
        <p className="text-sm text-muted-foreground">The hub no longer keeps this one.</p>
      ) : d === undefined || open ? (
        <p className="text-sm text-muted-foreground">
          {q.isError ? "The hub is not answering." : d?.state === "waiting" ? "Waiting for the question before it…" : "Thinking… up to 3 minutes."}
        </p>
      ) : (
        <Markdown text={d.answer ?? ""} />
      )}
    </div>
  );
}
