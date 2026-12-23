/**
 * Who runs a ticket: the program and the model, in the words the running list, the ticket panel and the run's page all
 * show. Pure: no React.
 */
import type { Installed, Stage, State } from "@sb-hub/contract";

export type ProgramKind = Installed["kind"];

export const PROGRAM_WORDS: Readonly<Record<ProgramKind, string>> = { claude: "Claude Code", codex: "Codex", agy: "Antigravity" };

export interface Who {
  /** Null with no runner yet, or one that is not installed (a removed account, a chat). */
  readonly kind: ProgramKind | null;
  readonly program: string | null;
  readonly model: string | null;
}

/** A queue item, or a run with its account as `runner`. */
export interface WhoOf {
  readonly runner?: string | null | undefined;
  readonly model?: string | null | undefined;
  readonly stages?: readonly Stage[] | undefined;
}

/** The exact model name of the newest try's worker, once the hub records it (ticket 326: `exact` on a stage). */
function exactOf(stages: readonly Stage[] | undefined): string | null {
  const now = stages?.at(-1)?.try;
  const ran = stages?.findLast((s) => s.try === now && s.state === "running" && "exact" in s);
  const exact = (ran as { readonly exact?: unknown } | undefined)?.exact;
  return typeof exact === "string" && exact !== "" ? exact : null;
}

export function who(installed: State["installed"], of: WhoOf): Who {
  const agent = of.runner == null ? undefined : installed[of.runner];
  const tier = of.model ?? null;
  const pinned = tier === "haiku" || tier === "sonnet" || tier === "opus" ? agent?.models?.[tier] : undefined;
  return {
    kind: agent?.kind ?? null,
    program: agent === undefined ? null : PROGRAM_WORDS[agent.kind],
    model: exactOf(of.stages) ?? pinned ?? tier,
  };
}
