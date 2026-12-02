import { describe, expect, it } from "vitest";
import { cellRows, emphasized, excerpt, formatTime, MAX_NOTE_CHARACTERS, noteLength, parseCells, parseLibraries, parseNote, parseNotePage, parseNotes, saveError, truncateNote } from "./libraries";
import type { CellNote, LibraryCell } from "./libraries";

const cells: LibraryCell[] = [
  { name: "older", views: [{ name: "schematic", type: "schematic", master: "sch.oa", mtime: "2024-01-01T00:00:00Z", owner: "root" }] },
  { name: "newer", views: [{ name: "maestro", type: null, master: null, mtime: "2025-01-01T00:00:00Z", owner: "root" },
    { name: "veriloga", type: "text", master: "model.va", mtime: null, owner: "worker" }] },
  { name: "empty", views: [] },
];
const note: CellNote = { library: "examples", cell: "older", revision: 2, text: "Check the bias tomorrow.", author: "helper", role: "agent", updated_at: "2025-01-02T00:00:00Z", history: [] };

describe("library metadata", () => {
  it("parses synthetic libraries, nullable view fields and notes", () => {
    expect(parseLibraries({ source: "demo", libraries: [{ name: "examples", path: "/demo/examples", kind: "project" }] }).source).toBe("demo");
    expect(parseCells({ cells })).toEqual(cells);
    const { history, ...summary } = note;
    expect(parseNote(note).history).toEqual(history);
    expect(parseNotes({ notes: [summary] })).toEqual([summary]);
    expect(parseNotes({ notes: [note] })).toEqual([summary]);
    expect(parseNote({ ...note, history: [{ ...note, revision: 1 }] }).history).toHaveLength(1);
    expect(parseCells({ cells: [] })).toEqual([]);
    expect(parseLibraries({ source: "virtuoso", libraries: [] }).libraries).toEqual([]);
  });
  it("parses bounded note pages separately from per-cell history", () => {
    expect(parseNotePage({ notes: [], next_cursor: null })).toEqual({ notes: [], nextCursor: null });
    const page = parseNotePage({ notes: [note], next_cursor: "a".repeat(64) });
    expect(page.nextCursor).toBe("a".repeat(64));
    expect(page.notes[0]).not.toHaveProperty("history");
    expect(() => parseNotePage({ notes: [], next_cursor: "invalid" })).toThrow("cursor");
    expect(() => parseNote({ ...note, history: undefined })).toThrow();
  });
  it.each([{}, null, { source: "bad", libraries: [] }, { source: "demo", libraries: [{}] }])("rejects malformed library responses", (value) => {
    expect(() => parseLibraries(value)).toThrow();
  });
  it("rejects malformed cells and note revisions", () => {
    expect(() => parseCells({ cells: [{ name: "bad", views: [{ ...cells[0].views[0], mtime: "yesterday" }] }] })).toThrow();
    expect(() => parseCells({ cells: [{ name: "bad", views: false }] })).toThrow();
    expect(() => parseNote({ ...note, revision: -1 })).toThrow();
    expect(() => parseNote({ ...note, role: "root" })).toThrow();
  });
});
describe("cell presentation", () => {
  it("counts and truncates note text and excerpts by Unicode code point", () => {
    expect(MAX_NOTE_CHARACTERS).toBe(500);
    expect(noteLength("")).toBe(0);
    expect(truncateNote("")).toBe("");
    for (const text of ["a".repeat(500), "📝".repeat(500), "e\u0301".repeat(250)]) {
      expect(noteLength(text)).toBe(500);
      expect(truncateNote(text)).toBe(text);
      expect(truncateNote(text + "📝")).toBe(text);
    }
    expect(excerpt("📝📝x", 2)).toBe("📝📝…");
  });
  it("formats browser-local times, including missing values and daylight saving", () => {
    const options = { dateStyle: "medium", timeStyle: "long" } as const;
    const value = "2025-10-09T08:53:21Z";
    expect(formatTime(value)).toBe(new Intl.DateTimeFormat(undefined, options).format(new Date(value)));
    const formatter = new Intl.DateTimeFormat("en-US", { ...options, timeZone: "America/New_York" });
    expect(formatTime(value, formatter)).toContain("4:53:21 AM EDT");
    expect(formatTime("2025-01-09T08:53:21Z", formatter)).toContain("3:53:21 AM EST");
    expect(formatTime(Date.parse(value), formatter)).toBe(formatTime(value, formatter));
    expect(formatTime(null)).toBe("Unknown");
    expect(() => formatTime("invalid")).toThrow(RangeError);
  });
  it("sorts by newest view, not note time; separates file owner and note author", () => {
    const result = cellRows(cells, [note], "");
    expect(result.rows.map((row) => row.cell.name)).toEqual(["newer", "older", "empty"]);
    expect(result.rows[0].owners).toEqual(["root", "worker"]);
    expect(result.rows[1].note?.author).toBe("helper");
  });
  it("filters names, views, note text and note author, without mutation", () => {
    for (const filter of ["OLDER", "BIAS", "helper"]) expect(cellRows(cells, [note], filter).rows[0].cell.name).toBe("older");
    expect(cellRows(cells, [], "veriloga").rows[0].cell.name).toBe("newer");
    expect(cellRows(cells, [], "absent")).toEqual({ rows: [], total: 0 });
    expect(cellRows([], [], "")).toEqual({ rows: [], total: 0 });
    expect(cells[0].name).toBe("older");
  });
  it("caps long lists at 1000 and permits filtering beyond the cap", () => {
    const large = Array.from({ length: 3000 }, (_, index) => ({ name: `cell-${index}`, views: [] }));
    expect(cellRows(large, [], "").rows).toHaveLength(1000);
    expect(cellRows(large, [], "").total).toBe(3000);
    expect(cellRows(large, [], "cell-2999").rows).toHaveLength(1);
  });
  it("emphasizes common views and uses short plain-text excerpts", () => {
    for (const view of ["schematic", "symbol", "layout", "maestro"]) expect(emphasized(view)).toBe(true);
    expect(emphasized("veriloga")).toBe(false);
    expect(excerpt(" hello\n world ", 7)).toBe("hello w…");
    expect(excerpt("")).toBe("");
    expect(saveError(409)).toContain("Your text is kept");
    expect(saveError(502)).toContain("Could not save");
  });
});
