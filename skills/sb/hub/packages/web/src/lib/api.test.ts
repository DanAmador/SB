import { afterEach, describe, expect, it, vi } from "vitest";

async function load(pathname: string, widget = false): Promise<typeof import("./api.ts")> {
  vi.resetModules();
  window.history.replaceState(null, "", pathname);
  if (widget) Object.assign(window, { __SB_WIDGET__: true });
  return import("./api.ts");
}

afterEach(() => {
  Reflect.deleteProperty(window, "__SB_WIDGET__");
  window.history.replaceState(null, "", "/");
  vi.unstubAllGlobals();
});

describe("read-only pages", () => {
  // 30 s, not vitest's 5: the first load() imports api.ts and the contract cold, which the full check's load stretches
  it("the phone page reads under /v/<token>/ and refuses every write except restart", { timeout: 30_000 }, async () => {
    const fetchMock = vi.fn(() => Promise.resolve(new Response('{"ok":true,"items":2,"running":1}', { status: 200 })));
    vi.stubGlobal("fetch", fetchMock);
    const api = await load("/v/abc_DEF-123/");
    expect(api.READONLY).toBe(true);
    expect(api.IN_PHONE).toBe(true);
    expect(api.mediaUrl("m#1", "a.png")).toBe("/v/abc_DEF-123/api/media?key=m%231&name=a.png");
    const out = await api.post("POST /api/answer", { qid: "q", answer: "x" });
    expect(out).toMatchObject({ ok: false, status: 403, error: "this page is read-only" });
    expect(fetchMock).not.toHaveBeenCalled();
    const restarted = await api.post("POST /api/restart", {});
    expect(restarted).toMatchObject({ ok: true, data: { ok: true, items: 2, running: 1 } });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith("/v/abc_DEF-123/api/restart", expect.objectContaining({ method: "POST" }));
  });

  it("the board at /next/ writes", async () => {
    const api = await load("/next/");
    expect(api.READONLY).toBe(false);
    expect(api.mediaUrl("m#1", "a.png")).toBe("/api/media?key=m%231&name=a.png");
  });

  it("the chat widget is read-only except for answering a question", async () => {
    const fetchMock = vi.fn(() => Promise.resolve(new Response('{"ok":true}', { status: 200 })));
    vi.stubGlobal("fetch", fetchMock);
    const api = await load("/", true);
    expect(api.READONLY).toBe(true);
    expect(await api.post("POST /api/queue/pause", { paused: true })).toMatchObject({ ok: false, status: 403 });
    expect(fetchMock).not.toHaveBeenCalled();
    expect((await api.post("POST /api/answer", { qid: "q", answer: "x" })).ok).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
