export interface Library { name: string; path: string; kind: "project" | "reference" }
export interface CellView { name: string; type: string | null; master: string | null; mtime: string | null; owner: string | null }
export interface LibraryCell { name: string; views: CellView[] }
export interface NoteVersion { revision: number; text: string; author: string | null; role: "human" | "agent" | null; updated_at: string | null }
export interface NoteSummary extends NoteVersion { library: string; cell: string }
export interface CellNote extends NoteSummary { history: NoteVersion[] }
export interface CellRow { cell: LibraryCell; note: NoteSummary | null; modified: number | null; owners: string[] }

const localTime = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "long" });
export function formatTime(value: string | number | null, formatter = localTime): string {
  return value === null ? "Unknown" : formatter.format(new Date(value));
}

function record(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("Invalid library response.");
  return value as Record<string, unknown>;
}
function text(value: unknown): string {
  if (typeof value !== "string") throw new Error("Invalid library text.");
  return value;
}
function nullable(value: unknown): string | null { return value === null ? null : text(value); }
function list(value: unknown): unknown[] {
  if (!Array.isArray(value)) throw new Error("Invalid library list.");
  return value;
}
export function parseLibraries(value: unknown): { source: "demo" | "virtuoso"; libraries: Library[] } {
  const data = record(value);
  if (data.source !== "demo" && data.source !== "virtuoso") throw new Error("Unknown library source.");
  const libraries = list(data.libraries).map((raw): Library => {
    const item = record(raw);
    if (item.kind !== "project" && item.kind !== "reference") throw new Error("Unknown library kind.");
    return { name: text(item.name), path: text(item.path), kind: item.kind };
  });
  return { source: data.source, libraries };
}
export function parseCells(value: unknown): LibraryCell[] {
  return list(record(value).cells).map((raw) => {
    const cell = record(raw);
    return { name: text(cell.name), views: list(cell.views).map((raw): CellView => {
      const view = record(raw);
      const mtime = nullable(view.mtime);
      if (mtime !== null && !Number.isFinite(Date.parse(mtime))) throw new Error("Invalid view modification time.");
      return { name: text(view.name), type: nullable(view.type), master: nullable(view.master), mtime, owner: nullable(view.owner) };
    }) };
  });
}
function version(value: unknown): NoteVersion {
  const note = record(value);
  if (!Number.isSafeInteger(note.revision) || Number(note.revision) < 0) throw new Error("Invalid note revision.");
  if (note.role !== null && note.role !== "agent" && note.role !== "human") throw new Error("Invalid note role.");
  return { revision: Number(note.revision), text: text(note.text), author: nullable(note.author), role: note.role,
    updated_at: nullable(note.updated_at) };
}
export function parseNote(value: unknown): CellNote {
  const note = record(value);
  return { ...version(note), library: text(note.library), cell: text(note.cell), history: list(note.history).map(version) };
}
export function parseNotes(value: unknown): NoteSummary[] {
  return list(record(value).notes).map((raw) => {
    const note = record(raw);
    return { ...version(note), library: text(note.library), cell: text(note.cell) };
  });
}
export function parseNotePage(value: unknown): { notes: NoteSummary[]; nextCursor: string | null } {
  const data = record(value);
  const nextCursor = nullable(data.next_cursor);
  if (nextCursor !== null && !/^[a-f0-9]{64}$/.test(nextCursor)) throw new Error("Invalid note cursor.");
  return { notes: parseNotes(data), nextCursor };
}

export function cellRows(cells: LibraryCell[], notes: NoteSummary[], filter: string, limit = 1000): { rows: CellRow[]; total: number } {
  const byCell = new Map(notes.map((note) => [note.cell, note]));
  const query = filter.trim().toLowerCase();
  const rows = cells.flatMap((cell): CellRow[] => {
    const note = byCell.get(cell.name) ?? null;
    const fields = [cell.name, ...cell.views.map((view) => view.name), note?.text ?? "", note?.author ?? ""];
    if (query && !fields.some((field) => field.toLowerCase().includes(query))) return [];
    const times = cell.views.flatMap((view) => view.mtime === null ? [] : [Date.parse(view.mtime)]);
    return [{ cell, note, modified: times.length ? Math.max(...times) : null,
      owners: [...new Set(cell.views.flatMap((view) => view.owner === null ? [] : [view.owner]))].sort() }];
  });
  rows.sort((a, b) => (b.modified ?? -Infinity) - (a.modified ?? -Infinity) || a.cell.name.localeCompare(b.cell.name));
  return { rows: rows.slice(0, Math.max(0, limit)), total: rows.length };
}
export function emphasized(view: string): boolean { return ["schematic", "symbol", "layout", "maestro"].includes(view); }
export const MAX_NOTE_CHARACTERS = 500;
export function noteLength(text: string): number { return Array.from(text).length; }
export function truncateNote(text: string): string { return Array.from(text).slice(0, MAX_NOTE_CHARACTERS).join(""); }

export function excerpt(text: string, limit = 90): string {
  const line = Array.from(text.replace(/\s+/g, " ").trim());
  return line.length > limit ? line.slice(0, limit).join("") + "…" : line.join("");
}
export function saveError(status: number): string {
  return status === 409 ? "Note conflict: another author saved a newer revision. Your text is kept. Reload the latest note before saving again."
    : "Could not save the note. Your text is kept; try again.";
}
