import { describe, expect, it, vi } from "vitest";
import parity from "../../fixtures/cell-edit-parity.json";
import packageData from "../../fixtures/demo-symbols.json";
import { applyChanges, rotate90, snap, undo, uniqueInstanceName } from "./edit-model";
import type { Change } from "./edit-model";
import { orientations, flippedOrientation } from "./orientation";
import { parseFindings, previewChecks } from "./checks";
import { resolveSymbol } from "./symbol-render";
import type { LibrarySymbolPackage, Point, Snapshot } from "./types";

const snapshot = parity.snapshot as unknown as Snapshot;
const symbols = packageData as unknown as LibrarySymbolPackage;
const add = (name = "I1"): Change => ({ op: "add-instance", name, library: symbols.library.name, cell: symbols.symbols[0].cell, parameters: {}, xy: [10, 20], orientation: "R90" });
const run = (changes: Change[]) => applyChanges(snapshot, changes, [symbols]);

it("matches shared Python positions, orientations, boxes and anchors without moving wires", () => {
  const before = structuredClone(snapshot), changes = parity.changes as Change[];
  const result = run(changes);
  expect(result.instances.map(({ name, xy, orientation, bbox, terminals }) => ({ name, xy, orientation, bbox, terminals }))).toEqual(parity.expected);
  expect(result.wires).toEqual(snapshot.wires);
  expect(snapshot).toEqual(before);
  expect(changes).toEqual(parity.changes);
});

it("flips a new instance about xy even when its symbol has an asymmetric bbox", () => {
  const pkg = structuredClone(symbols);
  pkg.library.name = "synthetic";
  pkg.symbols[0].cell = "device";
  pkg.symbols[0].bbox = [[0, -1], [4, 2]];
  for (const packages of [[], [pkg]]) {
    const result = applyChanges(snapshot, parity.added_changes as Change[], packages).instances.at(-1)!;
    expect({ xy: result.xy, orientation: result.orientation }).toEqual(parity.added_expected);
  }
});

it("returns an independent snapshot for empty edits and undo does not mutate the list", () => {
  const result = run([]);
  expect(result).toEqual(snapshot);
  result.instances[0].terminals[0].net = "OTHER";
  expect(snapshot.instances[0].terminals[0].net).toBe("N");
  expect(undo([])).toEqual([]);
  const changes = parity.changes as Change[];
  expect(undo(changes)).toEqual(changes.slice(0, -1));
  expect(changes).toEqual(parity.changes);
});

describe("orientation composition", () => {
  for (const start of Object.keys(orientations)) {
    for (const end of Object.keys(orientations)) {
      it(`${start} to ${end} transforms all anchors around xy`, () => {
        const origin: Point = [1, 2];
        const project = (orientation: string): Point => [origin[0] + orientations[orientation][0][0] * 2 + orientations[orientation][0][1] * 3,
          origin[1] + orientations[orientation][1][0] * 2 + orientations[orientation][1][1] * 3];
        const input = structuredClone(snapshot);
        input.instances[0].orientation = start;
        input.instances[0].terminals[0].xy = project(start);
        input.instances[0].terminals[0].source_pin_anchors = [project(start)];
        const result = applyChanges(input, [{ op: "set-orientation", instance: "I0", from_orientation: start, to_orientation: end }], []);
        expect(result.instances[0].xy).toEqual(origin);
        expect(result.instances[0].terminals[0].xy).toEqual(project(end));
        expect(result.instances[0].terminals[0].source_pin_anchors).toEqual([project(end)]);
      });
    }
  }
  it("cycles counterclockwise through mirrored and unmirrored orientations", () => {
    for (const cycle of [["R0", "R90", "R180", "R270"], ["MY", "MYR90", "MX", "MXR90"]]) {
      cycle.forEach((value, i) => expect(rotate90(value)).toBe(cycle[(i + 1) % 4]));
    }
    expect(() => rotate90("constructor")).toThrow();
  });
});

it("creates transformed symbol boxes and every pin anchor, and resolves with the existing renderer", () => {
  for (const orientation of Object.keys(orientations)) {
    const change = add();
    if (change.op !== "add-instance") throw new Error("Expected addition");
    change.orientation = orientation;
    const instance = run([change]).instances[1];
    expect(instance.terminals.length).toBeGreaterThan(0);
    expect(resolveSymbol(instance, [symbols]).reason).toBe("resolved");
    expect(instance.bbox).toHaveLength(2);
  }
  const instance = applyChanges(snapshot, [add()], []).instances[1];
  expect(instance.terminals).toEqual([]);
  expect(instance.bbox).toEqual([[9.5, 19.5], [10.5, 20.5]]);
  expect(instance.symbol_metadata_error).toBeTruthy();
  expect(resolveSymbol(instance, []).symbol).toBeNull();
});

it("connects added instances, merges global net members and supports explicit or Manhattan routes", () => {
  const added = run([add()]).instances[1];
  const pin = added.terminals.find((terminal) => terminal.xy);
  if (!pin?.xy) throw new Error("Expected synthetic symbol pin");
  const connect: Change = { op: "connect", endpoints: [{ instance: "I0", terminal: "A" }, { instance: "I1", terminal: pin.name }] };
  const input = structuredClone(snapshot);
  input.pins.push({ name: "P", net: "OTHER", xy: null, direction: "input" });
  const result = applyChanges(input, [add(), { ...connect, net: "OTHER" }], [symbols]);
  expect(result.instances.flatMap((instance) => instance.terminals).filter((terminal) => terminal.net).map((terminal) => terminal.net)).toEqual(["OTHER", "OTHER"]);
  expect(result.wires.map((wire) => wire.net)).toEqual(["OTHER", "OTHER"]);
  expect(result.pins[0].net).toBe("OTHER");
  expect(result.wires[1].points).toEqual([[2, 2], [pin.xy[0], 2], pin.xy]);
  const explicit = run([add(), { ...connect, points: [[1, 1], [2, 1], [2, 3]] }]);
  expect(explicit.wires[1].points).toEqual([[1, 1], [2, 1], [2, 3]]);
  expect(run([{ op: "disconnect", instance: "I0", terminal: "A" }]).instances[0].terminals[0].net).toBeNull();
  expect(run([{ op: "set-parameters", instance: "I0", parameters: { w: "2u" } }])).toEqual(snapshot);
});

it("generates unused net names and instance names", () => {
  const input = run([add()]);
  const pin = input.instances[1].terminals[0];
  input.instances[0].terminals[0].net = null;
  input.wires[0].net = "vwb_net_1";
  const result = applyChanges(input, [{ op: "connect", endpoints: [{ instance: "I0", terminal: "A" }, { instance: "I1", terminal: pin.name }] }], []);
  expect(result.wires[1].net).toBe("vwb_net_2");
  expect(uniqueInstanceName(input)).toBe("I2");
  expect(uniqueInstanceName({ ...snapshot, instances: [] })).toBe("I0");
});

it("removes just one exact snapshot wire, including after a merge", () => {
  const input = structuredClone(snapshot);
  input.wires.push(structuredClone(input.wires[0]));
  const remove: Change = { op: "remove-wire", ...input.wires[0] };
  expect(applyChanges(input, [remove], []).wires).toHaveLength(1);
  expect(applyChanges(input, [remove, remove], []).wires).toEqual([]);
  expect(() => applyChanges(input, [remove, remove, remove], [])).toThrow();
  expect(() => run([{ ...remove, net: "absent" }])).toThrow();
  expect(() => run([{ ...remove, points: [[2, 2], [8, 3]] }])).toThrow();
  const result = run([add(), { op: "connect", endpoints: [{ instance: "I0", terminal: "A" }, { instance: "I1", terminal: symbols.symbols[0].terminals[0].name }], net: "JOINED" }, remove]);
  expect(result.wires).toHaveLength(1);
  expect(result.wires[0].net).toBe("JOINED");
});

it("rejects stale or removed targets and invalid coordinates and routes", () => {
  expect(run([{ op: "remove-instance", name: "I0" }]).instances).toEqual([]);
  const stale: Change[] = [{ op: "move-instance", instance: "I0", from_xy: [0, 0], to_xy: [1, 1] },
    { op: "set-orientation", instance: "I0", from_orientation: "MY", to_orientation: "R90" },
    { op: "flip-horizontal", instance: "I0", from_orientation: "R0", to_orientation: "R90" }];
  stale.forEach((change) => expect(() => run([change])).toThrow());
  for (const change of [add("I0"), { op: "disconnect", instance: "I0", terminal: "A" } as Change]) {
    expect(() => run([{ op: "remove-instance", name: "I0" }, change])).toThrow();
  }
  for (const value of [NaN, Infinity, 1000001, -1000001]) {
    expect(() => run([{ op: "move-instance", instance: "I0", from_xy: [1, 2], to_xy: [value, 0] }])).toThrow();
  }
  expect(() => run(Array.from({ length: 201 }, () => ({ op: "set-parameters", instance: "I0", parameters: {} })))).toThrow();
  expect(() => run([{ op: "remove-wire", net: "N", points: [] }])).toThrow();
  expect(flippedOrientation("R90")).toBe("MXR90");
});

it("snaps with the default or explicit grid and rejects invalid grids", () => {
  expect(snap([0.1, -0.1])).toEqual([0.125, -0.125]);
  expect(snap([1.2, 2.8], 0.5)).toEqual([1, 3]);
  expect(snap([0, 0])).toEqual([0, 0]);
  for (const grid of [0, -1, NaN, Infinity]) expect(() => snap([0, 0], grid)).toThrow();
});

it("handles unknown geometry, default placement, pins, and straight routes", () => {
  const unknown = structuredClone(snapshot);
  unknown.instances[0].xy = null;
  unknown.instances[0].bbox = [];
  unknown.instances[0].terminals[0].xy = null;
  const rotated = applyChanges(unknown, [{ op: "set-orientation", instance: "I0", from_orientation: "R0", to_orientation: "MY" }], []);
  expect(rotated.instances[0].xy).toBeNull();
  expect(rotated.instances[0].orientation).toBe("MY");
  const defaultAdd: Change = { op: "add-instance", name: "I1", library: "absent", cell: "device", parameters: {} };
  expect(run([defaultAdd]).instances[1].xy).toEqual([0, 0]);
  const pin: Change = { op: "add-pin", name: "OUT", direction: "output", net: "N" };
  expect(run([pin]).pins[0].xy).toBeNull();
  expect(() => run([pin, pin])).toThrow();
  const input = structuredClone(snapshot);
  input.instances.push({ ...structuredClone(input.instances[0]), name: "I1" });
  input.instances[1].terminals[0].xy = [8, 2];
  const connect: Change = { op: "connect", endpoints: [{ instance: "I0", terminal: "A" }, { instance: "I1", terminal: "A" }] };
  expect(applyChanges(input, [connect], []).wires[1].points).toEqual([[2, 2], [8, 2]]);
  expect(() => applyChanges(input, [{ ...connect, points: [[0, 0]] }], [])).toThrow();
  expect(() => applyChanges(input, [{ ...connect, points: Array.from({ length: 17 }, (): Point => [0, 0]) }], [])).toThrow();
  expect(() => applyChanges(unknown, [connect], [])).toThrow();
});

it("can pass the derived snapshot through the existing checks scheduler", async () => {
  vi.useFakeTimers();
  try {
    const derived = run(parity.changes as Change[]);
    const load = vi.fn((payload: Snapshot) => {
      expect(payload).toEqual(derived);
      return Promise.resolve(parseFindings([{ code: "wire-end", severity: "warning", message: "Synthetic detached wire", points: payload.wires[0].points }]));
    });
    const receive = vi.fn(), failed = vi.fn();
    const checks = previewChecks(load, receive, failed);
    checks.schedule(derived);
    await vi.runAllTimersAsync();
    expect(receive).toHaveBeenCalledOnce();
    expect(failed).not.toHaveBeenCalled();
    checks.cancel();
  } finally { vi.useRealTimers(); }
});
