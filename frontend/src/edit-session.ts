import type { Change } from "./edit-model";
import { parseResponse } from "./requests";
import type { Snapshot } from "./types";

interface Edit { base_revision: string; changes: Change[] }
interface Response { edit: Edit | null; revision: number }

export class EditSession {
  changes: Change[] = [];
  revision = 0;
  base: string;
  conflict = false;
  error = "";
  saved = "[]";
  private timer: ReturnType<typeof setTimeout> | undefined;
  private pending: Promise<void> | null = null;
  private disposed = false;
  private readonly path: string;

  constructor(readonly snapshot: Snapshot, private readonly changed: () => void) {
    this.base = snapshot.revision;
    this.path = `/api/edits/${encodeURIComponent(snapshot.library)}/${encodeURIComponent(snapshot.cell)}`;
  }
  get stale(): boolean { return this.base !== this.snapshot.revision; }
  get dirty(): boolean { return JSON.stringify(this.changes) !== this.saved; }
  get busy(): boolean { return this.pending !== null; }
  get status(): string { return this.conflict ? "Edit conflict. Reload before editing." : this.error || (this.busy || this.dirty ? "Saving…" : `Saved rev ${this.revision}`); }

  async load(): Promise<void> {
    const response = await fetch(this.path);
    const value = parseResponse(response.status, await response.json()) as unknown as Response;
    if (this.disposed) return;
    this.changes = value.edit?.changes ?? [];
    this.base = value.edit?.base_revision ?? this.snapshot.revision;
    this.revision = value.revision;
    this.saved = JSON.stringify(this.changes);
    this.conflict = false;
    this.error = "";
    this.changed();
  }
  update(changes: Change[]): void {
    if (this.conflict || this.stale || this.disposed) throw new Error("Reload or discard this edit before changing it.");
    this.changes = changes;
    this.error = "";
    clearTimeout(this.timer);
    this.timer = setTimeout(() => { void this.flush().catch(() => {}); }, 800);
    this.changed();
  }
  async flush(): Promise<void> {
    clearTimeout(this.timer);
    if (this.pending) await this.pending;
    if (this.disposed || !this.dirty) return;
    if (this.conflict || this.stale) throw new Error("Reload or discard this edit before saving.");
    const changes = structuredClone(this.changes), serialized = JSON.stringify(changes);
    this.pending = (async () => {
      try {
        const response = await fetch(this.path + (!changes.length ? `?revision=${this.revision}` : ""), {
          method: changes.length ? "PUT" : "DELETE", keepalive: true, headers: { "Content-Type": "application/json" },
          ...(changes.length ? { body: JSON.stringify({ source: this.snapshot.source, expected_revision: this.revision, base_revision: this.base, view: this.snapshot.view, changes, author: "human" }) } : {}),
        });
        if (response.status === 409) this.conflict = true;
        const value = parseResponse(response.status, await response.json()) as unknown as Response;
        if (!this.disposed) {
          this.revision = value.revision;
          if (JSON.stringify(this.changes) === serialized) {
            this.changes = value.edit?.changes ?? [];
            this.saved = JSON.stringify(this.changes);
          } else this.saved = serialized;
        }
      } catch (error) {
        this.error = error instanceof Error ? error.message : String(error);
        throw error;
      } finally { this.pending = null; if (!this.disposed) this.changed(); }
    })();
    this.changed();
    await this.pending;
    if (this.dirty) await this.flush();
  }
  async discard(): Promise<void> {
    clearTimeout(this.timer);
    if (this.pending) await this.pending.catch(() => {});
    const response = await fetch(`${this.path}?revision=${this.revision}`, { method: "DELETE" });
    if (response.status === 409) this.conflict = true;
    const value = parseResponse(response.status, await response.json()) as unknown as Response;
    this.revision = value.revision; this.changes = []; this.saved = "[]";
    this.base = this.snapshot.revision; this.conflict = false; this.error = "";
    this.changed();
  }
  dispose(): void { this.disposed = true; clearTimeout(this.timer); }
}

export function protectPendingEdits(current: () => EditSession | null, page: EventTarget, visibility: EventTarget & { readonly visibilityState: string }): () => void {
  const flush = () => { void current()?.flush().catch(() => {}); };
  const hidden = () => { if (visibility.visibilityState === "hidden") flush(); };
  const warn = (event: Event) => {
    const session = current();
    if (session?.dirty || session?.busy) {
      event.preventDefault();
      (event as BeforeUnloadEvent).returnValue = "";
    }
  };
  page.addEventListener("pagehide", flush);
  visibility.addEventListener("visibilitychange", hidden);
  page.addEventListener("beforeunload", warn);
  return () => {
    page.removeEventListener("pagehide", flush);
    visibility.removeEventListener("visibilitychange", hidden);
    page.removeEventListener("beforeunload", warn);
  };
}
