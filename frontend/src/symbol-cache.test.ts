import { afterEach, expect, it, vi } from "vitest";
import snapshotData from "../../src/virtuoso_workbench/demo.json";
import packageData from "../../fixtures/demo-symbols.json";
import { fetchMissingSymbols, missingMasters } from "./symbol-cache";
import { resolveSymbol } from "./symbol-render";
import type { LibrarySymbolPackage, Snapshot } from "./types";

const snapshot = { ...snapshotData, source: "virtuoso" } as unknown as Snapshot;
const symbols = packageData as unknown as LibrarySymbolPackage;
afterEach(() => vi.unstubAllGlobals());

it("deduplicates missing entries, including cells absent from an otherwise bound package", () => {
  const empty = { ...symbols, symbols: [] };
  const masters = missingMasters(snapshot, [empty]);
  expect(masters.filter((master) => master.library === symbols.library.name).map((master) => master.cell).sort()).toEqual(["nmos", "pmos"]);
  expect(missingMasters(snapshot, [symbols]).some((master) => master.cell === "pmos")).toBe(false);
  expect(missingMasters({ ...snapshot, instances: Array.from({ length: 50 }, (_, index) => ({ ...snapshot.instances[0], master: `master${index}` })) }, [])).toHaveLength(32);
});

it("renders newly fetched symbols after a miss, with configured entries taking priority", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => ({ packages: [symbols] }) }));
  const configured = { ...symbols, symbols: symbols.symbols.filter((symbol) => symbol.cell !== "pmos") };
  const instance = snapshot.instances.find((entry) => entry.master === "pmos");
  if (!instance) throw new Error("Missing fixture instance.");
  expect(resolveSymbol(instance, [configured]).reason).toBe("master symbol not packaged");
  const packages = await fetchMissingSymbols(snapshot, [configured]);
  expect(resolveSymbol(instance, packages).reason).toBe("resolved");
  const incomplete = { ...symbols, symbols: symbols.symbols.map((symbol) => ({ ...symbol, complete: false, diagnostics: ["configured incomplete"] })) };
  expect(resolveSymbol(instance, [incomplete, symbols]).reason).toBe("configured incomplete");
});

it("keeps fallback packages for demo, empty, failed, and malformed responses", async () => {
  const fetcher = vi.fn();
  vi.stubGlobal("fetch", fetcher);
  const configured: LibrarySymbolPackage[] = [];
  expect(await fetchMissingSymbols({ ...snapshot, source: "demo" }, configured)).toBe(configured);
  expect(await fetchMissingSymbols({ ...snapshot, instances: [] }, configured)).toBe(configured);
  expect(fetcher).not.toHaveBeenCalled();
  for (const response of [{ ok: false }, { ok: true, json: async () => ({}) }, { ok: true, json: async () => ({ packages: [] }) }]) {
    fetcher.mockResolvedValueOnce(response);
    expect(await fetchMissingSymbols(snapshot, configured)).toBe(configured);
  }
  fetcher.mockRejectedValueOnce(new Error("Bridge unavailable"));
  expect(await fetchMissingSymbols(snapshot, configured)).toBe(configured);
});
