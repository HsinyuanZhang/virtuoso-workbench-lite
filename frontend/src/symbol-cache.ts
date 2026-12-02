import type { LibrarySymbolPackage, Snapshot } from "./types";

export interface SymbolMaster { library: string; cell: string; view: string }

export function missingMasters(snapshot: Snapshot, packages: LibrarySymbolPackage[]): SymbolMaster[] {
  const masters: SymbolMaster[] = [];
  for (const instance of snapshot.instances) {
    if (instance.symbol_metadata_error || !instance.library_identity || instance.master_view !== "symbol") continue;
    const present = packages.some((entry) => entry.library.name === instance.library && entry.library.identity === instance.library_identity &&
      entry.symbols.some((symbol) => symbol.cell === instance.master && symbol.view === instance.master_view));
    const master = { library: instance.library, cell: instance.master, view: instance.master_view };
    if (!present && !masters.some((entry) => entry.library === master.library && entry.cell === master.cell && entry.view === master.view)) masters.push(master);
    if (masters.length === 32) break;
  }
  return masters;
}

export async function fetchMissingSymbols(snapshot: Snapshot, packages: LibrarySymbolPackage[]): Promise<LibrarySymbolPackage[]> {
  if (snapshot.source !== "virtuoso") return packages;
  const masters = missingMasters(snapshot, packages);
  if (!masters.length) return packages;
  try {
    const response = await fetch("/api/symbols/cache", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ masters }),
    });
    if (!response.ok) return packages;
    const data = await response.json() as { packages: LibrarySymbolPackage[] };
    return data.packages.length ? [...packages, ...data.packages] : packages;
  } catch { return packages; }
}
