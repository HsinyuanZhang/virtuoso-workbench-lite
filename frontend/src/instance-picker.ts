import type { Change } from "./edit-model";
import { uniqueInstanceName } from "./edit-model";
import { parseCells, parseLibraries } from "./libraries";
import type { Library, LibraryCell } from "./libraries";
import { parseResponse } from "./requests";
import type { LibrarySymbolPackage, Snapshot } from "./types";

const select = (id: string) => document.getElementById(id) as HTMLSelectElement;
const input = (id: string) => document.getElementById(id) as HTMLInputElement;
const dialog = () => document.getElementById("add-instance-dialog") as HTMLDialogElement;
const error = (text: string) => { document.getElementById("picker-error")!.textContent = text; };

export class InstancePicker {
  private libraries: Library[] | null = null;
  private readonly cells = new Map<string, LibraryCell[]>();
  private snapshot: Snapshot | null = null;
  private generation = 0;
  private busy = false;
  constructor(private readonly packages: () => LibrarySymbolPackage[], private readonly placed: (change: Extract<Change, { op: "add-instance" }>, packages: LibrarySymbolPackage[]) => void) {
    for (const kind of ["library", "cell", "view"] as const) input(`picker-${kind}-filter`).addEventListener("input", () => { this.render(kind); if (kind === "library") void this.loadCells(false); });
    select("picker-library").addEventListener("change", () => { void this.loadCells(false); });
    select("picker-cell").addEventListener("change", () => this.render("view"));
    input("picker-hide").addEventListener("change", () => this.render("cell"));
    document.getElementById("picker-refresh")!.addEventListener("click", () => { void this.load(true); });
    document.getElementById("picker-cancel")!.addEventListener("click", () => dialog().close());
    document.getElementById("picker-ok")!.addEventListener("click", () => { void this.accept(); });
  }
  async open(snapshot: Snapshot): Promise<void> {
    this.snapshot = snapshot;
    for (const kind of ["library", "cell", "view"]) input(`picker-${kind}-filter`).value = "";
    input("picker-name").value = uniqueInstanceName(snapshot);
    dialog().showModal(); error("");
    await this.load(false);
  }
  private async read(path: string): Promise<unknown> {
    const response = await fetch(path);
    return parseResponse(response.status, await response.json());
  }
  private async load(refresh: boolean): Promise<void> {
    try {
      if (refresh) this.cells.clear();
      if (!this.libraries || refresh) this.libraries = parseLibraries(await this.read(`/api/libraries${refresh ? "?refresh=1" : ""}`)).libraries;
      this.render("library");
      await this.loadCells(refresh);
    } catch (failure) { error(String(failure)); }
  }
  private async loadCells(refresh: boolean): Promise<void> {
    const library = select("picker-library").value, generation = ++this.generation;
    select("picker-cell").replaceChildren(); select("picker-view").replaceChildren();
    try {
      if (library && (!this.cells.has(library) || refresh)) {
        const cells = parseCells(await this.read(`/api/libraries/${encodeURIComponent(library)}${refresh ? "?refresh=1" : ""}`));
        this.cells.set(library, cells);
      }
      if (generation === this.generation) this.render("cell");
    } catch (failure) { if (generation === this.generation) error(String(failure)); }
  }
  private render(kind: "library" | "cell" | "view"): void {
    const target = select(`picker-${kind}`), previous = target.value;
    const filter = input(`picker-${kind}-filter`).value.toLowerCase();
    let entries: { name: string; label: string; disabled?: boolean }[];
    const cells = this.cells.get(select("picker-library").value) ?? [];
    if (kind === "library") entries = [...(this.libraries ?? [])].sort((a, b) => Number(a.kind === "reference") - Number(b.kind === "reference") || a.name.localeCompare(b.name)).map((entry) => ({ name: entry.name, label: `${entry.name} · ${entry.kind === "project" ? "Project" : "Reference"}` }));
    else if (kind === "cell") entries = cells.filter((cell) => !input("picker-hide").checked || cell.views.some((view) => view.name === "symbol")).map((cell) => ({ name: cell.name, label: cell.name, disabled: !cell.views.some((view) => view.name === "symbol") }));
    else entries = (cells.find((cell) => cell.name === select("picker-cell").value)?.views ?? []).map((view) => ({ name: view.name, label: view.name, disabled: view.name !== "symbol" }));
    target.replaceChildren(...entries.filter((entry) => entry.name.toLowerCase().includes(filter)).map((entry) => {
      const option = document.createElement("option"); option.value = entry.name; option.textContent = entry.label; option.disabled = entry.disabled ?? false; return option;
    }));
    const preferred = kind === "view" ? "symbol" : previous;
    target.value = [...target.options].some((entry) => entry.value === preferred && !entry.disabled) ? preferred : [...target.options].find((entry) => !entry.disabled)?.value ?? "";
    if (kind === "cell") this.render("view");
  }
  private async accept(): Promise<void> {
    if (!this.snapshot || this.busy) return;
    const library = select("picker-library").value, cell = select("picker-cell").value, view = select("picker-view").value;
    const name = input("picker-name").value;
    if (!library || !cell || view !== "symbol" || !/^[A-Za-z0-9_$.-]{1,128}$/.test(name) || this.snapshot.instances.some((entry) => entry.name === name)) { error("Choose a symbol and a unique valid instance name."); return; }
    this.busy = true;
    try {
      let packages = this.packages();
      if (!packages.some((pkg) => pkg.library.name === library && pkg.symbols.some((symbol) => symbol.cell === cell && symbol.view === view))) {
        if (this.snapshot.source === "demo") {
          packages = [...packages, demoPackage(library, cell)];
        } else {
          const response = await fetch("/api/symbols/cache", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ masters: [{ library, cell, view }] }) });
          const data = parseResponse(response.status, await response.json()) as { packages: LibrarySymbolPackage[] };
          packages = [...packages, ...data.packages];
        }
      }
      if (!dialog().open) return;
      this.placed({ op: "add-instance", name, library, cell, view, parameters: {}, xy: [0, 0], orientation: "R0" }, packages);
      dialog().close();
    } catch (failure) { error(String(failure)); }
    finally { this.busy = false; }
  }
}

export function demoPackage(library: string, cell: string): LibrarySymbolPackage {
  return { schema: "virtuoso-workbench/library-symbols-v1", library: { name: library, identity: `demo:${library}` }, digest: "demo", coordinate_system: { axes: "x-right/y-up", units: "OA user units" },
    symbols: [{ cell, view: "symbol", origin: [0, 0], bbox: [[-1, -1], [1, 1]], complete: true, diagnostics: [],
      primitives: [{ type: "rect", bbox: [[-1, -1], [1, 1]], layer: "device", purpose: "drawing" }],
      terminals: [{ name: "IN", direction: "input", pin_figures: [{ bbox: [[-1, 0], [-1, 0]], anchors: [[-1, 0]] }] },
        { name: "OUT", direction: "output", pin_figures: [{ bbox: [[1, 0], [1, 0]], anchors: [[1, 0]] }] }] }] };
}
