import { compose, flipPreview, flippedOrientation, orientations } from "./orientation";
import { draftEndpointNets } from "./requests";
import type { Connect, Flip, Parameters } from "./requests";
import { transformSymbolPoint } from "./symbol-render";
import type { Instance, LibrarySymbolPackage, Point, Snapshot, Terminal } from "./types";

export type Change =
  | (Connect & { points?: Point[] })
  | Parameters | Flip
  | { op: "disconnect"; instance: string; terminal: string }
  | { op: "set-orientation"; instance: string; from_orientation: string; to_orientation: string }
  | { op: "move-instance"; instance: string; from_xy: Point; to_xy: Point }
  | { op: "add-instance"; name: string; library: string; cell: string; view?: string; parameters: Record<string, string>; xy?: Point; orientation?: string }
  | { op: "remove-instance"; name: string }
  | { op: "remove-wire"; net: string; points: Point[] }
  | { op: "add-pin"; name: string; net: string; direction: "input" | "output" | "inputOutput" };

function matrix(orientation: string) {
  if (!Object.hasOwn(orientations, orientation)) throw new Error("Unsupported instance orientation.");
  return orientations[orientation];
}

function samePoint(left: Point, right: Point): boolean { return left.every((value, axis) => Math.abs(value - right[axis]) <= 1e-6); }
function point(value: Point): Point {
  if (value.length !== 2 || !value.every((v) => Number.isFinite(v) && Math.abs(v) <= 1e6)) throw new Error("Invalid coordinates.");
  return value;
}
function route(points: Point[], maximum: number): void {
  if (points.length < 2 || points.length > maximum) throw new Error("Invalid route length.");
  points.forEach(point);
}
function transform(instance: Instance, project: (point: Point) => Point): void {
  const raw = project;
  project = (point) => raw(point).map((value) => Math.round(value * 1e6) / 1e6) as Point;
  if (instance.bbox.length === 2) {
    const [a, b] = instance.bbox;
    const corners = [a, b, [a[0], b[1]] as Point, [b[0], a[1]] as Point].map(project);
    instance.bbox = [[Math.min(...corners.map((p) => p[0])), Math.min(...corners.map((p) => p[1]))],
      [Math.max(...corners.map((p) => p[0])), Math.max(...corners.map((p) => p[1]))]];
  }
  if (instance.xy) instance.xy = project(instance.xy);
  for (const terminal of instance.terminals) {
    if (terminal.xy) terminal.xy = project(terminal.xy);
    if (terminal.source_pin_anchors) terminal.source_pin_anchors = terminal.source_pin_anchors.map(project);
  }
}

export function rotate90(orientation: string): string {
  const result = compose(orientations.R90, matrix(orientation));
  const match = Object.keys(orientations).find((key) => orientations[key].every((row, i) => row.every((v, j) => v === result[i][j])));
  if (!match) throw new Error("Unsupported instance orientation.");
  return match;
}

export function snap(xy: Point, grid = 0.0625): Point {
  point(xy);
  if (!Number.isFinite(grid) || grid <= 0) throw new Error("Grid must be positive and finite.");
  return xy.map((v) => Math.round(v / grid) * grid || 0) as Point;
}

export function uniqueInstanceName(snapshot: Snapshot): string {
  const names = new Set(snapshot.instances.map((instance) => instance.name));
  let suffix = 0;
  while (names.has(`I${suffix}`)) suffix++;
  return `I${suffix}`;
}

export function undo<T>(changes: readonly T[]): T[] { return changes.slice(0, -1); }

export function applyChanges(snapshot: Snapshot, changes: readonly Change[], symbols: readonly LibrarySymbolPackage[]): Snapshot {
  if (changes.length > 200) throw new Error("A request can contain at most 200 changes.");
  let working = structuredClone(snapshot);
  const originals = snapshot.wires.map((original, i) => ({ original, wire: working.wires[i] }));
  const removed = new Set<string>();
  const added = new Set<string>();
  const instance = (name: string): Instance => {
    const selected = working.instances.find((entry) => entry.name === name);
    if (!selected) throw new Error("The instance does not exist at this point in the request.");
    return selected;
  };
  const terminal = (name: string, pin: string): Terminal => {
    const selected = instance(name).terminals.find((entry) => entry.name === pin);
    if (!selected) throw new Error("The terminal does not exist on the instance.");
    return selected;
  };
  for (const change of changes) {
    switch (change.op) {
      case "move-instance": {
        const selected = instance(change.instance), start = point(change.from_xy), end = point(change.to_xy);
        if (!selected.xy || !samePoint(start, selected.xy)) throw new Error("The move must match the current instance position.");
        transform(selected, (p) => [p[0] + end[0] - start[0], p[1] + end[1] - start[1]]);
        break;
      }
      case "set-orientation": {
        const selected = instance(change.instance), old = matrix(change.from_orientation);
        const rotation = compose(matrix(change.to_orientation), [[old[0][0], old[1][0]], [old[0][1], old[1][1]]]);
        if (selected.orientation !== change.from_orientation) throw new Error("The orientation change must match the current orientation.");
        const pivot = selected.xy;
        if (pivot) transform(selected, (p) => [pivot[0] + rotation[0][0] * (p[0] - pivot[0]) + rotation[0][1] * (p[1] - pivot[1]),
          pivot[1] + rotation[1][0] * (p[0] - pivot[0]) + rotation[1][1] * (p[1] - pivot[1])]);
        selected.orientation = change.to_orientation;
        break;
      }
      case "flip-horizontal": {
        const selected = instance(change.instance);
        if (selected.orientation !== change.from_orientation || flippedOrientation(selected.orientation) !== change.to_orientation) throw new Error("The flip does not match the current orientation.");
        if (added.has(selected.name) && selected.xy) {
          const pivot = selected.xy[0];
          transform(selected, (p) => [2 * pivot - p[0], p[1]]);
          selected.orientation = change.to_orientation;
        } else working = flipPreview(working, [change]);
        break;
      }
      case "add-instance": {
        if (working.instances.some((entry) => entry.name === change.name) || removed.has(change.name)) throw new Error("The added instance name already exists.");
        const selected: Instance = { name: change.name, library: change.library, master: change.cell, master_view: change.view ?? "symbol",
          orientation: change.orientation ?? "R0", xy: structuredClone(point(change.xy ?? [0, 0])), bbox: [], terminals: [] };
        matrix(selected.orientation);
        const pkg = symbols.find((entry) => entry.library.name === change.library && entry.symbols.some((symbol) => symbol.cell === change.cell && symbol.view === selected.master_view));
        const symbol = pkg?.symbols.find((entry) => entry.cell === change.cell && entry.view === selected.master_view);
        if (pkg && symbol) {
          selected.library_identity = pkg.library.identity;
          const project = (p: Point) => transformSymbolPoint(p, symbol, selected);
          const [a, b] = symbol.bbox;
          const corners = [a, b, [a[0], b[1]] as Point, [b[0], a[1]] as Point].map(project);
          selected.bbox = [[Math.min(...corners.map((p) => p[0])), Math.min(...corners.map((p) => p[1]))],
            [Math.max(...corners.map((p) => p[0])), Math.max(...corners.map((p) => p[1]))]];
          selected.terminals = symbol.terminals.map((pin) => {
            const anchors = pin.pin_figures.flatMap((figure) => figure.anchors.map(project));
            return { name: pin.name, net: null, xy: anchors[0] ?? null, source_pin_anchors: anchors };
          });
        } else {
          const [x, y] = selected.xy ?? [0, 0];
          selected.bbox = [[x - 0.5, y - 0.5], [x + 0.5, y + 0.5]];
          selected.symbol_metadata_error = "metadata-binding-unavailable";
        }
        working.instances.push(selected);
        added.add(selected.name);
        break;
      }
      case "remove-instance": {
        const selected = instance(change.name);
        selected.terminals.forEach((pin) => { pin.net = null; });
        working.instances = working.instances.filter((entry) => entry !== selected);
        removed.add(change.name);
        break;
      }
      case "remove-wire": {
        route(change.points, 4096);
        const match = originals.find(({ original, wire }) => original.net === change.net && original.points.length === change.points.length && original.points.every((p, i) => samePoint(p, change.points[i])) && working.wires.includes(wire));
        if (!match) throw new Error("The wire figure does not match an existing snapshot wire.");
        working.wires = working.wires.filter((wire) => wire !== match.wire);
        break;
      }
      case "connect": {
        const [left, right] = change.endpoints.map((endpoint) => terminal(endpoint.instance, endpoint.terminal));
        const net = draftEndpointNets(working, [change], change.endpoints)[0];
        if (!net) throw new Error("Unable to assign a net.");
        const affected = new Set([left.net, right.net, change.net].filter((v): v is string => Boolean(v)));
        const members = [...working.instances.flatMap((entry) => entry.terminals), ...working.pins, ...working.wires];
        members.forEach((member) => { if (member.net && affected.has(member.net)) member.net = net; });
        left.net = right.net = net;
        let points = change.points;
        if (!points) {
          if (!left.xy || !right.xy) throw new Error("Wire routing needs terminal coordinates.");
          points = [left.xy, [right.xy[0], left.xy[1]], right.xy];
          if (left.xy[0] === right.xy[0] || left.xy[1] === right.xy[1]) points = [left.xy, right.xy];
        }
        route(points, 16);
        working.wires.push({ net, points: structuredClone(points) });
        break;
      }
      case "disconnect": terminal(change.instance, change.terminal).net = null; break;
      case "set-parameters": instance(change.instance); break;
      case "add-pin":
        if (working.pins.some((pin) => pin.name === change.name)) throw new Error("The added pin name already exists.");
        working.pins.push({ name: change.name, direction: change.direction, net: change.net, xy: null });
        break;
    }
  }
  return working;
}
