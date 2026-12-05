import { afterEach, expect, it, vi } from "vitest";
import { EditSession, protectPendingEdits } from "./edit-session";
import data from "../../fixtures/cell-edit-parity.json";
import type { Snapshot } from "./types";
import type { Change } from "./edit-model";

const snapshot = data.snapshot as unknown as Snapshot;
const change = data.changes[0] as Change;
const reply = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status });
const beforeUnloadEvent = () => {
  const event = new Event("beforeunload", { cancelable: true });
  Object.defineProperty(event, "returnValue", { value: undefined, writable: true, configurable: true });
  return event as BeforeUnloadEvent;
};
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

it.each(["pagehide", "visibilitychange"])("flushes queued changes with keepalive on %s and warns until saved", async (trigger) => {
  const fetcher = vi.fn().mockResolvedValue(reply({ edit: { base_revision: snapshot.revision, changes: [change] }, revision: 1 }));
  vi.stubGlobal("fetch", fetcher);
  const session = new EditSession(snapshot, vi.fn());
  const page = new EventTarget(), visibility = Object.assign(new EventTarget(), { visibilityState: "hidden" });
  const cleanup = protectPendingEdits(() => session, page, visibility);
  session.update([change]);
  const before = beforeUnloadEvent();
  page.dispatchEvent(before);
  expect(before.defaultPrevented).toBe(true);
  expect(before.returnValue).toBe("");
  (trigger === "pagehide" ? page : visibility).dispatchEvent(new Event(trigger));
  expect(fetcher).toHaveBeenCalledWith(expect.any(String), expect.objectContaining({ method: "PUT", keepalive: true }));
  await session.flush();
  const after = beforeUnloadEvent();
  page.dispatchEvent(after);
  expect(after.defaultPrevented).toBe(false);
  cleanup(); session.dispose();
});

it("loads, debounces and saves with the current revision, then deletes an empty edit", async () => {
  vi.useFakeTimers();
  const fetcher = vi.fn().mockResolvedValueOnce(reply({ edit: null, revision: 0 }))
    .mockResolvedValueOnce(reply({ edit: { base_revision: snapshot.revision, changes: [change] }, revision: 1 }))
    .mockResolvedValueOnce(reply({ edit: null, revision: 2 }));
  vi.stubGlobal("fetch", fetcher);
  const session = new EditSession(snapshot, vi.fn());
  await session.load();
  expect(session.status).toBe("Saved rev 0");
  session.update([change]);
  expect(session.status).toBe("Saving…");
  await vi.advanceTimersByTimeAsync(799);
  expect(fetcher).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(1);
  expect(JSON.parse(fetcher.mock.calls[1][1].body as string)).toMatchObject({ expected_revision: 0, base_revision: snapshot.revision, changes: [change] });
  expect(session.status).toBe("Saved rev 1");
  session.update([]);
  await session.flush();
  expect(fetcher.mock.calls[2][1].method).toBe("DELETE");
  expect(session.revision).toBe(2);
  session.dispose();
});

it("keeps changes on a 409, blocks writes, and can reload", async () => {
  const fetcher = vi.fn().mockResolvedValueOnce(reply({ edit: null, revision: 0 }))
    .mockResolvedValueOnce(reply({ error: "Cell edit changed" }, 409))
    .mockResolvedValueOnce(reply({ edit: { base_revision: snapshot.revision, changes: [change] }, revision: 3 }));
  vi.stubGlobal("fetch", fetcher);
  const session = new EditSession(snapshot, vi.fn());
  await session.load(); session.update([change]);
  await expect(session.flush()).rejects.toThrow("Conflict:");
  expect(session.changes).toEqual([change]);
  expect(session.conflict).toBe(true);
  expect(() => session.update([])).toThrow();
  await session.load();
  expect(session.conflict).toBe(false);
  expect(session.revision).toBe(3);
  session.dispose();
});

it("retains a stale-base edit until it is explicitly discarded", async () => {
  const fetcher = vi.fn().mockResolvedValueOnce(reply({ edit: { base_revision: "old", changes: [change] }, revision: 8 }))
    .mockResolvedValueOnce(reply({ edit: null, revision: 9 }));
  vi.stubGlobal("fetch", fetcher);
  const session = new EditSession(snapshot, vi.fn());
  await session.load();
  expect(session.stale).toBe(true);
  expect(session.changes).toEqual([change]);
  expect(() => session.update([])).toThrow();
  await session.discard();
  expect(session.stale).toBe(false);
  expect(session.changes).toEqual([]);
  session.dispose();
});

it("serializes saves when an edit changes during an in-flight write", async () => {
  let resolveSave: (response: Response) => void = () => { throw new Error("No pending save"); };
  const fetcher = vi.fn().mockResolvedValueOnce(reply({ edit: null, revision: 0 }))
    .mockImplementationOnce(() => new Promise<Response>((resolve) => { resolveSave = resolve; }))
    .mockResolvedValueOnce(reply({ edit: null, revision: 2 }));
  vi.stubGlobal("fetch", fetcher);
  const session = new EditSession(snapshot, vi.fn());
  await session.load(); session.update([change]);
  const saving = session.flush();
  session.update([]);
  resolveSave(reply({ edit: { base_revision: snapshot.revision, changes: [change] }, revision: 1 }));
  await saving;
  expect(fetcher.mock.calls[2][0]).toContain("revision=1");
  expect(session.status).toBe("Saved rev 2");
  session.dispose();
});

it("reports network errors without losing the proposal", async () => {
  vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("Offline")));
  const session = new EditSession(snapshot, vi.fn());
  session.update([change]);
  await expect(session.flush()).rejects.toThrow("Offline");
  expect(session.status).toBe("Offline");
  expect(session.changes).toEqual([change]);
  session.dispose();
});
