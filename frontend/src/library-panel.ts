import { cellRows, emphasized, excerpt, formatTime, MAX_NOTE_CHARACTERS, noteLength, parseCells, parseLibraries, parseNote, parseNotePage, parseNotes, saveError, truncateNote } from "./libraries";
import type { CellNote, Library, LibraryCell, NoteSummary } from "./libraries";

function node<K extends keyof HTMLElementTagNameMap>(tag: K, text = "", className = ""): HTMLElementTagNameMap[K] {
  const element = document.createElement(tag);
  element.textContent = text;
  element.className = className;
  return element;
}
async function get(path: string): Promise<unknown> {
  const response = await fetch(path);
  if (!response.ok) throw new Error(`Library request failed (${response.status}).`);
  return response.json();
}
async function getNote(library: string, cell: string): Promise<CellNote> {
  const raw = await get(`/api/notes/${encodeURIComponent(library)}/${encodeURIComponent(cell)}`);
  if (!raw || typeof raw !== "object" || !("note" in raw)) throw new Error("Invalid note response.");
  return parseNote(raw.note);
}
async function getNotes(library: string): Promise<NoteSummary[]> {
  const notes: NoteSummary[] = [];
  const cursors = new Set<string>();
  let cursor: string | null = null;
  do {
    const query = new URLSearchParams({ library });
    if (cursor !== null) query.set("cursor", cursor);
    const page = parseNotePage(await get(`/api/notes?${query}`));
    notes.push(...page.notes);
    cursor = page.nextCursor;
    if (notes.length > 10000 || (cursor !== null && cursors.has(cursor))) throw new Error("Cell note list exceeds the supported limits.");
    if (cursor !== null) cursors.add(cursor);
  } while (cursor !== null);
  return notes;
}

export class LibraryPanel {
  private loaded = false;
  private source: "demo" | "virtuoso" = "demo";
  private libraries: Library[] = [];
  private cells: LibraryCell[] = [];
  private notes: NoteSummary[] = [];
  private library: Library | null = null;
  private generation = 0;
  private selectionGeneration = 0;
  private selected: string | null = null;
  private noteDirty: () => boolean = () => false;
  private readonly status = document.getElementById("library-status")!;
  private readonly detail = document.getElementById("cell-detail")!;
  private readonly filter = document.getElementById("cell-filter") as HTMLInputElement;

  constructor(private readonly open: (library: string, cell: string, source: "demo" | "virtuoso") => void) {
    this.filter.addEventListener("input", () => this.renderRows());
    document.getElementById("library-retry")!.addEventListener("click", () => {
      this.loaded = false;
      void this.show();
    });
  }

  async show(): Promise<void> {
    if (this.loaded) return;
    this.loaded = true;
    this.status.textContent = "Loading libraries…";
    try {
      const data = parseLibraries(await get("/api/libraries"));
      this.libraries = data.libraries;
      this.source = data.source;
      document.getElementById("library-source")!.textContent = data.source === "demo" ? "Demo · synthetic libraries" : "Virtuoso · OA read only";
      this.renderLibraries();
      const initial = this.libraries.find((library) => library.kind === "project") ?? this.libraries[0];
      if (initial) await this.selectLibrary(initial);
      else this.status.textContent = "No libraries in the live library list.";
    } catch (error) { this.status.textContent = String(error); this.loaded = false; }
  }

  private renderLibraries(): void {
    for (const kind of ["project", "reference"] as const) {
      const container = document.getElementById(`${kind}-libraries`)!;
      const libraries = this.libraries.filter((library) => library.kind === kind);
      container.replaceChildren(...libraries.map((library) => {
        const button = node("button", library.name);
        button.title = library.path;
        button.setAttribute("aria-pressed", String(library.name === this.library?.name));
        button.addEventListener("click", () => { void this.selectLibrary(library); });
        return button;
      }));
      if (!libraries.length) container.append(node("p", "No libraries."));
    }
  }

  private async selectLibrary(library: Library): Promise<void> {
    if (!this.confirmDiscard()) return;
    this.noteDirty = () => false;
    const generation = ++this.generation;
    this.library = library;
    this.cells = [];
    this.notes = [];
    this.selected = null;
    this.filter.value = "";
    this.detail.replaceChildren(node("p", "Select a cell to inspect its views and notes."));
    document.getElementById("library-title")!.textContent = library.name;
    document.getElementById("library-path")!.textContent = library.path;
    this.status.textContent = "Loading cells and notes…";
    this.renderLibraries();
    this.renderRows(false);
    try {
      const [rawCells, notes] = await Promise.all([
        get(`/api/libraries/${encodeURIComponent(library.name)}`),
        getNotes(library.name),
      ]);
      if (generation !== this.generation) return;
      this.cells = parseCells(rawCells);
      this.notes = notes;
      this.renderRows();
    } catch (error) { if (generation === this.generation) this.status.textContent = String(error); }
  }

  private renderRows(updateStatus = true): void {
    const { rows, total } = cellRows(this.cells, this.notes, this.filter.value);
    if (updateStatus) this.status.textContent = `${this.cells.length} cells · ${total} match${total === 1 ? "" : "es"}` + (total > rows.length ? ` · Showing first ${rows.length}; filter to find more.` : "");
    const body = document.getElementById("cell-rows")!;
    body.replaceChildren(...rows.map(({ cell, modified, owners, note }) => {
      const row = node("tr");
      row.setAttribute("aria-selected", String(cell.name === this.selected));
      const name = node("td");
      const button = node("button", cell.name, "cell-select");
      button.addEventListener("click", (event) => { event.stopPropagation(); this.selectCell(cell); });
      name.append(button);
      row.addEventListener("click", () => this.selectCell(cell));
      const views = node("td");
      views.append(...cell.views.map((view) => node("span", view.name, `view-badge${emphasized(view.name) ? " emphasized" : ""}`)));
      row.append(name, views, node("td", formatTime(modified)), node("td", owners.join(", ") || "Unknown"),
        node("td", note ? excerpt(note.text) : "—"), node("td", note?.author ?? "—"));
      return row;
    }));
  }

  private selectCell(cell: LibraryCell): void {
    if (!this.library || this.selected === cell.name || !this.confirmDiscard()) return;
    this.selected = cell.name;
    const selectionGeneration = ++this.selectionGeneration;
    this.renderRows();
    const library = this.library.name;
    const generation = this.generation;
    const note = this.notes.find((note) => note.cell === cell.name);
    let baseRevision = note?.revision ?? 0;
    const editor = node("textarea");
    editor.id = "cell-note-editor";
    // Native maxlength counts UTF-16 code units, not code points.
    editor.maxLength = MAX_NOTE_CHARACTERS * 2;
    editor.rows = 7;
    editor.value = note?.text ?? "";
    let loadedText = editor.value;
    this.noteDirty = () => editor.value !== loadedText;
    const label = node("label", "Cell note");
    label.htmlFor = editor.id;
    const feedback = node("p", "Notes are separate from OA. File owner is not the last editor.");
    feedback.setAttribute("role", "status");
    const save = node("button", "Save note");
    let saving = false;
    const counter = node("p");
    counter.id = "cell-note-count";
    editor.setAttribute("aria-describedby", counter.id);
    const updateCount = (): void => {
      const length = noteLength(editor.value);
      const oversized = length > MAX_NOTE_CHARACTERS;
      counter.textContent = `${length} / ${MAX_NOTE_CHARACTERS} characters` + (oversized ? " · Shorten this existing note before saving." : "");
      counter.className = oversized ? "error" : "";
      save.disabled = editor.disabled || saving || oversized;
    };
    const limitInput = (): void => {
      const limited = truncateNote(editor.value);
      if (limited !== editor.value) editor.value = limited;
      updateCount();
    };
    editor.addEventListener("input", (event) => {
      if (event instanceof InputEvent && event.isComposing) updateCount();
      else limitInput();
    });
    editor.addEventListener("compositionend", limitInput);
    const reload = node("button", "Reload latest note");
    const history = node("div");
    const author = node("p");
    const renderHistory = (current: CellNote | undefined): void => {
      author.textContent = current ? `Last note author: ${current.author ?? "Unknown"} (${current.role ?? "unknown"}) · Revision ${current.revision}` : "No note yet.";
      history.replaceChildren(node("h3", "Note history"));
      for (const version of [...(current?.history ?? [])].reverse()) {
        const entry = node("details");
        entry.append(node("summary", `Revision ${version.revision} · ${version.author ?? "Unknown"} (${version.role ?? "unknown"}) · ${formatTime(version.updated_at)}`), node("pre", version.text));
        history.append(entry);
      }
      if (!current?.history.length) history.append(node("p", "No previous versions."));
    };
    const current = (): boolean => this.generation === generation && this.selectionGeneration === selectionGeneration;
    const loadNote = async (): Promise<void> => {
      const latest = await getNote(library, cell.name);
      if (!current()) return;
      this.notes = [...this.notes.filter((entry) => entry.cell !== cell.name), ...parseNotes({ notes: [latest] })];
      baseRevision = latest.revision;
      editor.value = latest.text;
      loadedText = latest.text;
      renderHistory(latest.revision ? latest : undefined);
      editor.disabled = false;
      updateCount();
      this.renderRows();
    };
    reload.addEventListener("click", async () => {
      if (!confirm("Reload the latest note and replace the text in this editor?")) return;
      reload.disabled = true;
      try {
        await loadNote();
        if (!current()) return;
        feedback.textContent = "Latest note loaded.";
        feedback.className = "";
        this.renderRows();
      } catch (error) { feedback.textContent = String(error); }
      finally { reload.disabled = false; }
    });
    save.addEventListener("click", async () => {
      if (noteLength(editor.value) > MAX_NOTE_CHARACTERS || saving) return;
      saving = true;
      updateCount();
      const message = editor.value;
      try {
        const response = await fetch("/api/notes", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ library, cell: cell.name, text: message, base_revision: baseRevision }) });
        if (!response.ok) throw new Error(saveError(response.status));
        const raw: unknown = await response.json();
        if (!raw || typeof raw !== "object" || !("note" in raw)) throw new Error("Invalid note response.");
        const saved = parseNote(raw.note);
        if (!current()) return;
        baseRevision = saved.revision;
        loadedText = saved.text;
        this.notes = [...this.notes.filter((entry) => entry.cell !== cell.name), ...parseNotes({ notes: [saved] })];
        feedback.textContent = editor.value === message ? "Note saved." : "Note saved. Newer text in the editor is not saved yet.";
        feedback.className = "";
        renderHistory(saved);
        this.renderRows();
      } catch (error) { feedback.textContent = String(error); feedback.className = "error"; }
      finally { saving = false; updateCount(); }
    });
    const controls = node("div", "", "actions");
    controls.append(save, reload);
    this.detail.replaceChildren(node("h2", cell.name), node("h3", "Views"));
    for (const view of cell.views) {
      const section = node("div", "", "view-detail");
      section.append(node("strong", view.name), node("p", `Type: ${view.type ?? "Unknown"} · Master: ${view.master ?? "None"}`),
        node("p", `Modified: ${formatTime(view.mtime)} · File owner: ${view.owner ?? "Unknown"}`));
      this.detail.append(section);
    }
    if (cell.views.some((view) => view.name === "schematic")) {
      const open = node("button", "Open schematic");
      open.addEventListener("click", () => this.open(library, cell.name, this.source));
      this.detail.append(open);
    }
    history.append(node("p", "Loading note history…"));
    this.detail.append(label, editor, counter, author, controls, feedback, history);
    editor.disabled = true;
    save.disabled = true;
    reload.disabled = true;
    void loadNote().catch((error: unknown) => {
      if (current()) feedback.textContent = `Could not load the cell note: ${String(error)}`;
    }).finally(() => { reload.disabled = false; });
  }

  private confirmDiscard(): boolean {
    return !this.noteDirty() || confirm("Discard unsaved changes to this cell note?");
  }
}
