/** The page's feedback after a write: shown a few seconds, read out by screen readers. */
import { useSyncExternalStore } from "react";
import type { Outcome } from "./hub.ts";
import { Store } from "./store.ts";

/** A button on a notice, such as Undo. */
export type NoticeAction = Readonly<{ label: string; run: () => void }>;
export type Notice = Readonly<{ id: number; ok: boolean; words: string; action?: NoticeAction }>;

const notices = new Store<readonly Notice[]>([]);
const ids = new Store(1);

export function dismiss(id: number): void {
  notices.set(notices.get().filter((x) => x.id !== id));
}

/** `action` shows on a success only, and keeps the notice up as long as a failure's, to be reached. */
export function say(o: Outcome, action?: NoticeAction): void {
  const n: Notice = { id: ids.get(), ok: o.ok, words: o.ok ? o.words : `Not done: ${o.words}`, ...(o.ok && action !== undefined ? { action } : {}) };
  ids.set(n.id + 1);
  notices.set([...notices.get().slice(-2), n]);
  setTimeout(
    () => {
      dismiss(n.id);
    },
    o.ok && action === undefined ? 4000 : 9000,
  );
}

export function useNotices(): readonly Notice[] {
  return useSyncExternalStore(notices.subscribe, notices.get, notices.get);
}
