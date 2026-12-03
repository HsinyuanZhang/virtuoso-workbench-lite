import "./workbench.css";
import { buildScene, collectNets, connectionRoute, countLabel, segmentDistance } from "./logic";
import type { Point, Port, Snapshot, State, Hit, LibrarySymbolPackage } from "./types";
import { palette } from "./palette";
import { parseRequest, parseResponse, sameTarget, setParameters } from "./requests";
import { RequestPanel, requestApi } from "./request-panel";
import { parseFindings, previewChecks } from "./checks";
import type { Finding } from "./checks";
import { flippedOrientation } from "./orientation";
import { applyChanges, rotate90, snap } from "./edit-model";
import type { Change } from "./edit-model";
import { EditSession, protectPendingEdits } from "./edit-session";
import { changeSummary } from "./change-summary";
import { demoPackage, InstancePicker } from "./instance-picker";
import { fetchMissingSymbols } from "./symbol-cache";
import { resolveSymbol, transformSymbolArc, transformSymbolPoint, visibleSymbolPrimitives } from "./symbol-render";
import { LibraryPanel } from "./library-panel";

interface Elements {
  "flip-horizontal": HTMLButtonElement;
  schematic: HTMLCanvasElement;
  "net-search": HTMLInputElement;
  library: HTMLInputElement;
  cell: HTMLInputElement;
  instances: HTMLSelectElement;
  note: HTMLTextAreaElement;
  title: HTMLInputElement;
  simulation: HTMLTextAreaElement;
  acceptance: HTMLTextAreaElement;
  "open-form": HTMLFormElement;
  save: HTMLButtonElement;
  clear: HTMLButtonElement;
  "add-connect": HTMLButtonElement;
  "submit-draft": HTMLButtonElement;
  "open-cell": HTMLButtonElement;
  "open-demo": HTMLButtonElement;
}
function element<K extends keyof Elements>(id: K): Elements[K];
function element(id: string): HTMLElement;
function element(id: string): HTMLElement {
  return document.getElementById(id)!;
}
const editCanvas = element("schematic");
const originalCanvas = document.getElementById("original-schematic") as HTMLCanvasElement;
let canvas = editCanvas;
let context = canvas.getContext("2d")!;
const state: State = {
  snapshot: null,
  scene: null,
  nets: new Map(),
  instance: null,
  net: null,
  endpoints: [],
  view: { x: 0, y: 0, scale: 1 },
  hits: [],
  drag: null,
  request: 0,
};
const colors = { wire: palette.blue, active: palette.white, dim: palette.blue, selected: palette.white, text: palette.white, muted: palette.white };
let draft: Change[] = [];
let original: Snapshot | null = null;
let session: EditSession | null = null;
let history: Change[][] = [];
let future: Change[][] = [];
let tool: "Select" | "Move" | "Wire" | "Place" = "Select";
let moving: string | null = null;
let placement: Extract<Change, { op: "add-instance" }> | null = null;
let cursor: Point = [0, 0];
let selectedWire: number | null = null;
let applyingError = "";
let saving = false;
const requests = new RequestPanel(() => draw(), message);
let snapshotFindings: Finding[] = [];
let findings: Finding[] = [];
let activeFinding: Finding | null = null;
let symbolPackages: LibrarySymbolPackage[] = [];
let lastCheckKey = "";
const preview = previewChecks(async (payload: unknown, signal) => {
  const response = await fetch("/api/check", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload), signal });
  return parseFindings(parseResponse(response.status, await response.json()).checks);
}, (results) => {
  findings = results;
  renderFindings("Snapshot + draft preview");
}, (error) => {
  renderFindings(`Checks unavailable: ${error}`, true);
});
window.addEventListener("pagehide", () => preview.cancel());

function renderFindings(label: string, error = false): void {
  element("checks-status").textContent = `${label}${error ? "" : ` · ${findings.length} finding${findings.length === 1 ? "" : "s"}`}`;
  element("checks-status").classList.toggle("error", error);
  element("check-findings").replaceChildren(...findings.map((finding) => {
    const entry = item("li", ""), button = item("button", `${finding.severity} · ${finding.code}\n${finding.message}`, finding.severity);
    button.type = "button";
    button.setAttribute("aria-pressed", String(activeFinding === finding));
    button.addEventListener("click", () => {
      activeFinding = finding;
      state.net = finding.net ?? null;
      if (finding.instance) state.instance = finding.instance;
      renderInspector();
      renderNets();
      renderTopology();
      renderFindings(draft.length ? "Snapshot + draft preview" : "Current snapshot");
      draw();
    });
    entry.append(button);
    return entry;
  }));
}

function refreshChecks(): void {
  if (!original) return;
  const { source, library, cell, view, revision } = original;
  const payload = { target: { source, library, cell, view }, revision, changes: draft, derived: state.snapshot };
  const key = JSON.stringify(payload);
  if (key === lastCheckKey) return;
  lastCheckKey = key;
  activeFinding = null;
  if (!draft.length) {
    preview.cancel();
    findings = snapshotFindings;
    renderFindings("Current snapshot");
  } else {
    findings = [];
    renderFindings("Checking snapshot + draft…");
    preview.schedule(payload);
  }
  draw();
}

function item<K extends keyof HTMLElementTagNameMap>(tag: K, text: string, className?: string): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

function listButton(name: string, detail: string, active: boolean, click: () => void): HTMLLIElement {
  const entry = item("li", "");
  const button = item("button", "");
  button.type = "button";
  button.setAttribute("aria-pressed", String(active));
  button.append(item("span", name), item("span", detail));
  button.addEventListener("click", click);
  entry.append(button);
  return entry;
}

function message(text: string, error = false): void {
  const status = element("status");
  status.hidden = !text;
  status.textContent = text;
  status.classList.toggle("error", error);
}

async function api<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(path, options);
  return parseResponse(response.status, await response.json()) as T;
}

function fit() {
  if (!state.scene) return;
  const { left, right, top, bottom } = state.scene.area;
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  const scale = Math.max(0.01, Math.min(
    Math.max(1, width - 108) / Math.max(right - left, 0.1),
    Math.max(1, height - 90) / Math.max(top - bottom, 0.1),
  ));
  state.view = { x: width / 2 - (left + right) * scale / 2, y: height / 2 + (top + bottom) * scale / 2, scale };
  draw();
}

function screen([x, y]: Point): Point {
  return [state.view.x + x * state.view.scale, state.view.y - y * state.view.scale];
}

function zoom(multiplier: number, x = canvas.clientWidth / 2, y = canvas.clientHeight / 2) {
  if (!state.scene) return;
  const before = state.view.scale;
  const after = Math.max(0.001, Math.min(100000, before * multiplier));
  state.view = { x: x - (x - state.view.x) * after / before, y: y - (y - state.view.y) * after / before, scale: after };
  draw();
}

function line(path: Point[], color: string, width = 1, dash: number[] = []) {
  context.strokeStyle = color;
  context.lineWidth = width;
  context.setLineDash(dash);
  context.beginPath();
  path.forEach(([x, y], index) => index ? context.lineTo(x, y) : context.moveTo(x, y));
  context.stroke();
  context.setLineDash([]);
}

function circle(x: number, y: number, radius: number, fill: string, stroke: string | null = null) {
  context.beginPath();
  context.arc(x, y, radius, 0, 2 * Math.PI);
  context.fillStyle = fill;
  context.fill();
  if (stroke) {
    context.lineWidth = 1.3;
    context.strokeStyle = stroke;
    context.stroke();
  }
}

function text(textValue: string, x: number, y: number, color: string, align: CanvasTextAlign = "left", pixels = 11, background = false) {
  context.font = `${pixels}px monospace`;
  context.textAlign = align;
  context.textBaseline = "middle";
  if (background) {
    const width = context.measureText(textValue).width;
    const left = align === "center" ? x - width / 2 : align === "right" ? x - width : x;
    context.fillStyle = palette.black;
    context.fillRect(left - 1, y - pixels / 2, width + 2, pixels);
  }
  context.fillStyle = color;
  context.fillText(textValue, x, y);
}

function isEndpoint(port: Port) {
  return state.endpoints.some((end) => end.instance === port.instance && end.name === port.name);
}

function requestChanges() {
  return requests.selected && sameTarget(requests.selected.target, state.snapshot) ? requests.selected.changes : [];
}

function highlightedPort(port: Port): boolean {
  return isEndpoint(port) || (activeFinding?.instance === port.instance && activeFinding.terminal === port.name) || requestChanges().some((change) => change.op === "connect" && change.endpoints.some((end) => end.instance === port.instance && end.terminal === port.name));
}

function drawArtwork() {
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  const ratio = window.devicePixelRatio || 1;
  if (canvas.width !== Math.round(width * ratio) || canvas.height !== Math.round(height * ratio)) {
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
  }
  context.setTransform(ratio, 0, 0, ratio, 0, 0);
  context.clearRect(0, 0, width, height);
  context.fillStyle = palette.white;
  context.globalAlpha = 0.12;
  const step = 19;
  for (let x = (state.view.x % step + step) % step; x < width; x += step) {
    for (let y = (state.view.y % step + step) % step; y < height; y += step) context.fillRect(x, y, 1, 1);
  }
  context.globalAlpha = 1;
  if (!state.scene || !state.snapshot) return;
  state.hits = [];
  const wireHits: Hit[] = [];
  for (const wire of state.snapshot.wires) {
    const path = wire.points.map(screen);
    const highlighted = wire.net === state.net;
    line(path, highlighted ? colors.active : state.net ? colors.dim : colors.wire, highlighted ? 2.4 : 1.45);
    wireHits.push({ kind: "wire", wire, path });
  }
  for (const device of state.scene.devices) {
    const { instance, ports, hitBounds } = device;
    const chosen = state.instance === instance.name || activeFinding?.instance === instance.name || requestChanges().some((change) => (change.op === "set-parameters" || change.op === "flip-horizontal") && change.instance === instance.name);
    const resolved = resolveSymbol(instance, symbolPackages);
    const resolvedSymbol = resolved.symbol;
    if (resolvedSymbol && state.snapshot) {
      const connected = Boolean(state.net && ports.some((port) => port.net === state.net));
      const artwork = chosen || connected ? palette.white : palette.green;
      let hasNameTemplate = false;
      for (const primitive of visibleSymbolPrimitives(resolvedSymbol)) {
        if (primitive.type === "line" || primitive.type === "polygon") {
          const path = primitive.points.map((point) => screen(transformSymbolPoint(point, resolvedSymbol, instance)));
          if (primitive.type === "polygon" && path.length) path.push(path[0]);
          line(path, artwork, 1.4);
        } else if (primitive.type === "arc") {
          const { center, radii, start, sweep } = transformSymbolArc(primitive, resolvedSymbol, instance);
          const [x, y] = screen(center);
          context.strokeStyle = artwork;
          context.lineWidth = 1.4;
          context.beginPath();
          context.ellipse(x, y, radii[0] * state.view.scale, radii[1] * state.view.scale, 0, -start, -(start + sweep), sweep > 0);
          context.stroke();
        } else if (primitive.type === "rect" || primitive.type === "ellipse") {
          const [[left, bottom], [right, top]] = primitive.bbox;
          const corners: Point[] = [[left, bottom], [left, top], [right, bottom], [right, top]];
          const pixels = corners.map((point) => screen(transformSymbolPoint(point, resolvedSymbol, instance)));
          const x0 = Math.min(...pixels.map(([px]) => px));
          const x1 = Math.max(...pixels.map(([px]) => px));
          const y0 = Math.min(...pixels.map(([, py]) => py));
          const y1 = Math.max(...pixels.map(([, py]) => py));
          context.strokeStyle = artwork;
          context.lineWidth = 1.4;
          if (primitive.type === "rect") context.strokeRect(x0, y0, x1 - x0, y1 - y0);
          else {
            context.beginPath();
            context.ellipse((x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2, (y1 - y0) / 2, 0, 0, Math.PI * 2);
            context.stroke();
          }
        } else if (primitive.type === "label") {
          const [lx, ly] = screen(transformSymbolPoint(primitive.xy, resolvedSymbol, instance));
          text(primitive.text, lx, ly, palette.white, "left", 10, true);
        } else if (primitive.type === "instance-name") {
          hasNameTemplate = true;
          const [lx, ly] = screen(transformSymbolPoint(primitive.xy, resolvedSymbol, instance));
          text(instance.name, lx, ly, palette.white, "left", 10, true);
        }
      }
      if (!hasNameTemplate) {
        const [nameX, nameY] = screen(transformSymbolPoint(resolvedSymbol.origin, resolvedSymbol, instance));
        text(instance.name, nameX, nameY, palette.white, "center", 10, true);
      }
      const [left, top] = screen([hitBounds.left, hitBounds.top]);
      const [right, bottom] = screen([hitBounds.right, hitBounds.bottom]);
      state.hits.push({ kind: "device", instance: instance.name, left, right, top, bottom, symbolResolved: true });
      continue;
    }
    const [left, top] = screen([hitBounds.left, hitBounds.top]);
    const [right, bottom] = screen([hitBounds.right, hitBounds.bottom]);
    const connected = Boolean(state.net && ports.some((port) => port.net === state.net));
    context.fillStyle = palette.black;
    context.strokeStyle = chosen || connected ? palette.white : palette.green;
    context.lineWidth = 1.25;
    context.fillRect(left, top, right - left, bottom - top);
    context.strokeRect(left, top, right - left, bottom - top);
    context.font = "11px monospace";
    const displayWidth = context.measureText(instance.name).width + 4;
    if (right - left > displayWidth && bottom - top > 15) {
      text(instance.name, (left + right) / 2, (top + bottom) / 2, colors.text, "center", 11);
    } else {
      text(instance.name, left + 2, top - 9, colors.text, "left", 10, true);
    }
    state.hits.push({ kind: "device", instance: instance.name, left, right, top, bottom, symbolResolved: false });
  }
  const renderedPorts = [];
  for (const device of state.scene.devices) {
    for (const port of device.ports) {
      const [x, y] = screen(port.position);
      const selected = highlightedPort(port);
      const active = Boolean(state.net && state.net === port.net);
      const color = selected || active ? palette.white : palette.red;
      if (port.xy && port.side !== "symbol") line([screen(port.xy), [x, y]], color, 1.15, [2, 2]);
      renderedPorts.push({ port, x, y, color, selected, active, device });
    }
  }
  for (const pin of state.snapshot.pins) {
    if (!pin.xy) continue;
    const [x, y] = screen(pin.xy);
    const color = (state.net && pin.net === state.net) || activeFinding?.pin === pin.name ? palette.white : palette.red;
    context.fillStyle = color;
    context.fillRect(x - 3, y - 3, 6, 6);
    text(pin.name, x + 6, y - 9, palette.white, "left", 11, true);
    if (pin.net) state.hits.push({ kind: "pin", pin, x, y });
  }
  for (const { port, x, y, color, selected, active, device } of renderedPorts) {
    const radius = selected ? 5.5 : 3.4;
    circle(x, y, radius, selected ? color : palette.black, color);
    const current = selected || active || device.instance.name === state.instance;
    if ((current || device.halfHeight * state.view.scale > 12) && (port.side !== "symbol" || port.anchorIndex === 0)) {
      const deltaX = port.side === "left" ? -8 : port.side === "right" ? 8 : port.side === "symbol" ? 8 : 0;
      const deltaY = port.side === "top" ? -9 : port.side === "bottom" ? 9 : 0;
      const align = deltaX < 0 ? "right" : deltaX > 0 ? "left" : "center";
      text(port.name, x + deltaX, y + deltaY, current ? colors.text : colors.muted, align, 10, true);
    }
    state.hits.push({ kind: "terminal", port, x, y });
  }
  if (state.endpoints.length === 2) {
    const [start, end] = state.endpoints.map((port) => screen(port.position));
    const midX = (start[0] + end[0]) / 2;
    line([start, [midX, start[1]], [midX, end[1]], end], colors.selected, 2, [6, 4]);
  }
  state.hits.push(...wireHits);
  for (const point of activeFinding?.points ?? []) {
    const [x, y] = screen(point);
    circle(x, y, 9, palette.black, palette.white);
  }
}

function draw(): void {
  const snapshot = state.snapshot, scene = state.scene;
  const selected = { instance: state.instance, net: state.net, endpoints: state.endpoints, finding: activeFinding };
  try {
    if (snapshot && (moving || placement)) {
      const ghost: Change | null = placement ? { ...placement, xy: cursor } : moving ? {
        op: "move-instance", instance: moving, from_xy: snapshot.instances.find((entry) => entry.name === moving)?.xy ?? cursor, to_xy: cursor,
      } : null;
      if (ghost) { state.snapshot = applyChanges(snapshot, [ghost], symbolPackages); state.scene = buildScene(state.snapshot, symbolPackages); }
    }
    canvas = editCanvas; context = canvas.getContext("2d")!;
    drawArtwork();
    const outlines = element("edit-outlines");
    const changed = new Set(draft.flatMap((change) => "instance" in change ? [change.instance] : change.op === "add-instance" ? [change.name] : []));
    if (moving) changed.add(moving);
    if (placement) changed.add(placement.name);
    outlines.replaceChildren(...state.hits.flatMap((hit) => {
      if (hit.kind !== "device" || !changed.has(hit.instance)) return [];
      const box = item("div", "", "edit-outline");
      Object.assign(box.style, { left: `${hit.left - 4}px`, top: `${hit.top - 4}px`, width: `${hit.right - hit.left + 8}px`, height: `${hit.bottom - hit.top + 8}px` });
      box.dataset.instance = hit.instance;
      return [box];
    }));
    const editHits = state.hits;
    if (original && originalCanvas.clientWidth) {
      canvas = originalCanvas; context = canvas.getContext("2d")!;
      state.snapshot = original; state.scene = buildScene(original, symbolPackages);
      state.instance = null; state.net = null; state.endpoints = []; activeFinding = null;
      drawArtwork();
    }
    state.hits = editHits;
  } finally {
    canvas = editCanvas; context = canvas.getContext("2d")!;
    state.snapshot = snapshot; state.scene = scene;
    state.instance = selected.instance; state.net = selected.net; state.endpoints = selected.endpoints; activeFinding = selected.finding;
  }
}

function commit(changes: Change[], record = true): void {
  if (!original || !session || saving) return;
  if (session.stale || session.conflict) throw new Error("Reload or discard this edit first.");
  applyChanges(original, changes, symbolPackages);
  if (record) { history.push(structuredClone(draft)); future = []; }
  moving = null; placement = null; selectedWire = null;
  session.update(changes);
}

function setTool(value: typeof tool): void {
  moving = null; placement = null; tool = value;
  element("edit-tool").textContent = value;
  for (const id of ["select", "move", "wire"]) element(`tool-${id}`).setAttribute("aria-pressed", String(value.toLowerCase() === id));
  editCanvas.focus(); draw();
}

function rotateSelected(): void {
  if (placement) { placement.orientation = rotate90(placement.orientation ?? "R0"); draw(); return; }
  const selected = state.snapshot?.instances.find((entry) => entry.name === state.instance);
  if (selected) commit([...draft, { op: "set-orientation", instance: selected.name, from_orientation: selected.orientation, to_orientation: rotate90(selected.orientation) }]);
}

function deleteSelected(): void {
  if (selectedWire !== null) {
    const wire = state.snapshot?.wires[selectedWire];
    if (!wire) return;
    const source = original?.wires.find((entry) => JSON.stringify(entry.points) === JSON.stringify(wire.points));
    if (source) commit([...draft, { op: "remove-wire", ...structuredClone(source) }]);
    else {
      const index = draft.map((change, i) => change.op === "connect" && JSON.stringify(change.points) === JSON.stringify(wire.points) ? i : -1).filter((i) => i >= 0).at(-1) ?? -1;
      if (index >= 0) commit(draft.filter((_, i) => i !== index));
    }
  } else if (state.instance) commit([...draft, { op: "remove-instance", name: state.instance }]);
}

function undoEdit(redo = false): void {
  const from = redo ? future : history, to = redo ? history : future;
  const next = from.at(-1);
  if (!next) return;
  const previous = structuredClone(draft);
  commit(next, false); from.pop(); to.push(previous);
  renderDraft();
}

const picker = new InstancePicker(() => symbolPackages, (change, packages) => {
  symbolPackages = packages; placement = change; moving = null; tool = "Place";
  element("edit-tool").textContent = "Place";
  editCanvas.focus(); draw();
});
for (const value of ["Select", "Move", "Wire"] as const) element(`tool-${value.toLowerCase()}`).addEventListener("click", () => setTool(value));
element("tool-rotate").addEventListener("click", () => { try { rotateSelected(); } catch (error) { message(String(error), true); } });
element("tool-delete").addEventListener("click", () => { try { deleteSelected(); } catch (error) { message(String(error), true); } });
element("tool-add").addEventListener("click", () => { if (state.snapshot) void picker.open(state.snapshot); });
element("tool-undo").addEventListener("click", () => undoEdit());
element("tool-redo").addEventListener("click", () => undoEdit(true));
element("tool-reset").addEventListener("click", () => { if (confirm("Reset this cell edit?")) { try { commit([]); } catch (error) { message(String(error), true); } } });
element("edit-reload").addEventListener("click", () => {
  if (!confirm("Reload the saved edit and discard local changes?")) return;
  history = []; future = [];
  void session?.load().catch((error: unknown) => message(String(error), true));
});
element("edit-discard").addEventListener("click", () => {
  if (!confirm("Discard this cell edit?")) return;
  history = []; future = [];
  void session?.discard().catch((error: unknown) => { message(String(error), true); renderDraft(); });
});
for (const pane of ["original", "edit"]) element(`pane-${pane}`).addEventListener("click", () => {
  element("schematic-panes").classList.toggle("show-original", pane === "original");
  element("pane-original").setAttribute("aria-pressed", String(pane === "original"));
  element("pane-edit").setAttribute("aria-pressed", String(pane === "edit"));
  draw();
});
document.querySelector<HTMLElement>(".edit-pane")!.addEventListener("keydown", (event) => {
  if (event.target instanceof HTMLInputElement || event.target instanceof HTMLTextAreaElement || event.target instanceof HTMLSelectElement) return;
  if (event.ctrlKey || event.metaKey || event.altKey || saving || session?.stale || session?.conflict) return;
  const key = event.key.toLowerCase();
  if (!["escape", "m", "r", "w", "i", "u", "delete", "backspace"].includes(key)) return;
  event.preventDefault();
  try {
    if (key === "escape") setTool("Select");
    if (key === "m") setTool("Move");
    if (key === "w") { state.endpoints = []; setTool("Wire"); }
    if (key === "r") rotateSelected();
    if (key === "u") undoEdit(event.shiftKey);
    if (key === "delete" || key === "backspace") deleteSelected();
    if (key === "i" && state.snapshot) void picker.open(state.snapshot);
  } catch (error) { message(String(error), true); }
});

function renderNets() {
  const query = element("net-search").value.trim().toLowerCase();
  const entries = [...state.nets].filter(([name]) => name.toLowerCase().includes(query));
  element("net-list").replaceChildren(...entries.map(([name, net]) => listButton(
    name, String(net.terminals.length + net.pins.length), state.net === name,
    () => selectNet(state.net === name ? null : name),
  )));
  element("net-count").textContent = String(state.nets.size);
}

function renderInspector() {
  if (!state.scene) return;
  const device = state.scene.devices.find((entry) => entry.instance.name === state.instance);
  const terminalList = element("terminal-list");
  element("master").textContent = device ? `${device.instance.library}/${device.instance.master} · ${device.instance.orientation}` : "";
  if (device) {
    const result = resolveSymbol(device.instance, symbolPackages);
    const warnings = result.symbol?.diagnostics.length ? ` · warning: ${result.symbol.diagnostics.join(", ")}` : "";
    element("symbol-status").textContent = `Symbol: ${result.reason}${warnings}`;
  } else element("symbol-status").textContent = "";
  if (device) element("instances").value = device.instance.name;
  const listedPorts = [...new Map((device?.ports ?? []).map((port) => [port.name, port])).values()];
  terminalList.replaceChildren(...listedPorts.map((port) => listButton(
    port.name, port.net ?? "Open", isEndpoint(port), () => chooseTerminal(port),
  )));
  renderParameters();
}

function renderTopology() {
  if (!state.snapshot) return;
  const net = state.nets.get(state.net ?? "");
  const details = element("net-details");
  details.replaceChildren();
  element("topology-overview").textContent = state.net && net
    ? `${state.net} · ${countLabel(net.terminals.length, "instance terminal")} · ${countLabel(net.segments, "wire segment")}`
    : "Select a net to inspect its snapshot membership.";
  if (net) {
    if (net.terminals.length) details.append(item("p", net.terminals.join(" · ")));
    if (net.pins.length) details.append(item("p", `I/O: ${net.pins.join(", ")}`));
  }
}

function renderDraft() {
  if (original) {
    try {
      if (session?.stale) {
        state.snapshot = structuredClone(original);
        for (const change of draft) {
          const selected = "instance" in change ? state.snapshot.instances.find((entry) => entry.name === change.instance) : undefined;
          const adjusted = change.op === "move-instance" && selected?.xy ? { ...change, from_xy: selected.xy } :
            change.op === "set-orientation" && selected ? { ...change, from_orientation: selected.orientation } : change;
          try { state.snapshot = applyChanges(state.snapshot, [adjusted], symbolPackages); } catch { /* Keep the remaining stale proposal visible for review. */ }
        }
      } else state.snapshot = applyChanges(original, draft, symbolPackages);
      applyingError = "";
    }
    catch (error) { applyingError = String(error); state.snapshot = original; }
    state.scene = buildScene(state.snapshot, symbolPackages);
    state.nets = collectNets(state.snapshot);
    state.endpoints = state.endpoints.flatMap((endpoint) => {
      const ports = state.scene?.devices.find((device) => device.instance.name === endpoint.instance)?.ports ?? [];
      const matched = ports.find((port) => port.name === endpoint.name && port.anchorIndex === endpoint.anchorIndex);
      return matched ? [matched] : [];
    });
    renderSymbolSummary(state.snapshot);
    const selected = state.instance;
    element("instances").replaceChildren(...state.snapshot.instances.map((instance) => item("option", instance.name)));
    state.instance = state.snapshot.instances.some((entry) => entry.name === selected) ? selected : null;
    renderNets(); renderTopology();
    renderInspector();
  }
  const blocked = saving || !session || session.stale || session.conflict || Boolean(applyingError);
  element("flip-horizontal").disabled = !state.instance || blocked;
  const endpoints = state.endpoints;
  const endpointNets = endpoints.map((port) => port.net);
  element("wire-status").textContent = endpoints.length === 0 ? "Select two instance terminals to draft a wire."
    : endpoints.length === 1 ? "Select the other endpoint." : "Review this proposed connection.";
  element("endpoints").replaceChildren(...endpoints.map((port, index) => item("li", `${port.instance}.${port.name} · ${endpointNets[index] ?? "Open"}`)));
  const effect = element("wire-effect");
  effect.textContent = "";
  effect.classList.remove("warning");
  if (endpoints.length === 2) {
    const [left, right] = endpointNets;
    if (left && right && left !== right) {
      effect.textContent = `Merges distinct nets ${left} and ${right}. Review both nets before routing.`;
      effect.classList.add("warning");
    } else if (left && left === right) {
      effect.textContent = `Both endpoints already share ${left}.`;
    } else {
      effect.textContent = left || right ? `Attaches the open terminal to ${left || right}.` : "Creates a new net.";
    }
  }
  element("add-connect").disabled = endpoints.length !== 2 || blocked;
  element("save").disabled = !draft.length || blocked;
  element("submit-draft").disabled = !draft.length || blocked;
  element("edit-save-status").textContent = applyingError || session?.status || "Loading edit…";
  element("edit-save-status").classList.toggle("error", Boolean(applyingError || session?.conflict || session?.error));
  element("edit-stale").hidden = !session?.stale;
  element("edit-reload").hidden = !session?.conflict && !session?.error;
  element("edit-discard").hidden = !session?.stale && !session?.conflict && !applyingError;
  for (const id of ["tool-move", "tool-rotate", "tool-wire", "tool-delete", "tool-add", "parameter-apply"])
    (element(id) as HTMLButtonElement).disabled = blocked;
  (element("tool-undo") as HTMLButtonElement).disabled = !history.length || blocked;
  (element("tool-redo") as HTMLButtonElement).disabled = !future.length || blocked;
  for (const field of ["title", "simulation", "acceptance", "note"] as const) element(field).disabled = saving;
  element("clear").disabled = endpoints.length === 0;
  element("draft-changes").replaceChildren(...draft.map((change, index) => {
    const entry = item("li", "");
    entry.append(...changeSummary(change).map((part) => part.name ? item("code", part.text) : document.createTextNode(part.text)));
    const remove = item("button", "Remove");
    remove.type = "button";
    remove.disabled = blocked;
    remove.setAttribute("aria-label", `Remove change ${index + 1}`);
    remove.addEventListener("click", () => {
      commit(draft.filter((_, position) => position !== index));
      if (change.op === "set-parameters" && change.instance === state.instance) renderParameters(true);
      renderDraft();
    });
    entry.append(remove);
    return entry;
  }));
  refreshChecks();
  draw();
}

function renderSymbolSummary(snapshot: Snapshot): void {
  const results = snapshot.instances.map((instance) => resolveSymbol(instance, symbolPackages));
  const fallbackReasons = new Map<string, number>();
  for (const result of results) if (!result.symbol) fallbackReasons.set(result.reason, (fallbackReasons.get(result.reason) ?? 0) + 1);
  const reasonSummary = [...fallbackReasons].map(([reason, count]) => `${reason} ${count}`).join(", ");
  const warnings = results.flatMap((result) => result.symbol?.diagnostics ?? []);
  const warningSummary = warnings.length ? ` · ${warnings.length} symbol warning${warnings.length === 1 ? "" : "s"}` : "";
  element("statistics").textContent = [
    countLabel(snapshot.instances.length, "instance"),
    countLabel(snapshot.pins.length, "I/O pin"),
    countLabel(snapshot.wires.length, "wire segment"),
    `Symbols: ${results.filter((result) => result.symbol).length} resolved · ${results.filter((result) => !result.symbol).length} fallback${reasonSummary ? ` (${reasonSummary})` : ""}${warningSummary}`,
  ].join(" · ");
}

element("flip-horizontal").addEventListener("click", () => {
  if (!state.snapshot || !state.instance || saving) return;
  try {
    const selected = state.snapshot.instances.find((entry) => entry.name === state.instance)!;
    commit([...draft, { op: "flip-horizontal", instance: selected.name, from_orientation: selected.orientation, to_orientation: flippedOrientation(selected.orientation) }]);
  } catch (error) { message(error instanceof Error ? error.message : String(error), true); }
});

function selectNet(name: string | null) {
  state.net = name;
  renderNets();
  renderTopology();
  draw();
}

function chooseTerminal(port: Port) {
  selectedWire = null;
  const endpointIndex = state.endpoints.findIndex((end) => end.instance === port.instance && end.name === port.name);
  if (endpointIndex >= 0 && state.endpoints[endpointIndex].anchorIndex !== port.anchorIndex) {
    state.endpoints = state.endpoints.map((end, index) => index === endpointIndex ? port : end);
  } else if (endpointIndex >= 0) state.endpoints = state.endpoints.filter((_, index) => index !== endpointIndex);
  else if (state.endpoints.length === 2) state.endpoints = [port];
  else state.endpoints.push(port);
  state.instance = port.instance;
  renderInspector();
  renderDraft();
  draw();
  message("");
}

async function loadCachedSymbols(snapshot: Snapshot, request: number, configured: LibrarySymbolPackage[]): Promise<void> {
  const packages = await fetchMissingSymbols(snapshot, configured);
  if (request !== state.request || original !== snapshot || packages === configured) return;
  try {
    const scene = buildScene(snapshot, packages);
    symbolPackages = packages;
    state.scene = scene;
    renderDraft();
    draw();
  } catch { /* Keep the first render if the optional cache response is invalid. */ }
}

async function open(path: string) {
  if (session?.dirty) {
    try { await session.flush(); }
    catch { message("Save or reload the current edit before opening another cell.", true); return; }
  }
  session?.dispose(); session = null;
  const request = ++state.request;
  element("open-cell").disabled = true;
  element("open-demo").disabled = true;
  message("Opening schematic…");
  try {
    const configured = await api<{ packages: LibrarySymbolPackage[] }>("/api/symbols");
    symbolPackages = configured.packages;
    const snapshot = await api<Snapshot & { checks: unknown }>(path);
    if (request !== state.request) return;
    snapshotFindings = parseFindings(snapshot.checks);
    lastCheckKey = "";
    original = snapshot;
    state.snapshot = snapshot;
    state.scene = buildScene(snapshot, symbolPackages);
    state.nets = collectNets(snapshot);
    state.instance = snapshot.instances[0]?.name ?? null;
    state.net = null;
    state.endpoints = [];
    draft = [];
    history = []; future = []; moving = null; placement = null; selectedWire = null; tool = "Select";
    const currentSession = new EditSession(snapshot, () => { if (session !== currentSession) return; draft = currentSession.changes; renderDraft(); });
    session = currentSession;
    try { await session.load(); }
    catch (error) { session.error = String(error); session.conflict = true; message(String(error), true); }
    if (request !== state.request) return;
    const additions = draft.filter((change) => change.op === "add-instance");
    if (snapshot.source === "demo") {
      for (const change of additions) symbolPackages.push(demoPackage(change.library, change.cell));
    } else if (additions.length) {
      try {
        const response = await api<{ packages: LibrarySymbolPackage[] }>("/api/symbols/cache", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ masters: additions.slice(0, 32).map((change) => ({ library: change.library, cell: change.cell, view: change.view ?? "symbol" })) }) });
        if (request !== state.request) return;
        symbolPackages.push(...response.packages);
      } catch { /* The fallback retains the saved proposal if a master is unavailable. */ }
    }
    renderParameters(true);
    for (const field of ["title", "simulation", "acceptance", "note"] as const) element(field).value = "";
    element("net-search").value = "";
    element("cell-title").textContent = snapshot.cell;
    element("cell-path").textContent = `${snapshot.library} / ${snapshot.view}`;
    element("source").replaceChildren(document.createElement("i"), document.createTextNode(
      snapshot.source === "demo" ? "Demo" : "Virtuoso · Read only",
    ));
    renderSymbolSummary(snapshot);
    element("instances").replaceChildren(...(state.snapshot?.instances ?? []).map((instance) => item("option", instance.name)));
    element("instances").disabled = !snapshot.instances.length;
    renderNets();
    renderInspector();
    renderTopology();
    renderDraft();
    fit();
    message("");
    void loadCachedSymbols(snapshot, request, symbolPackages);
  } catch (error) {
    if (request === state.request) message(error instanceof Error ? error.message : String(error), true);
  } finally {
    if (request === state.request) {
      element("open-cell").disabled = false;
      element("open-demo").disabled = false;
    }
  }
}

element("open-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const fields = new FormData(element("open-form"));
  open(`/api/schematic?${new URLSearchParams([...fields].map(([key, value]) => [key, String(value)]))}`);
});
element("open-demo").addEventListener("click", () => open("/api/demo"));
element("net-search").addEventListener("input", renderNets);
element("instances").addEventListener("change", () => {
  selectedWire = null;
  state.instance = element("instances").value;
  renderInspector();
  draw();
});
element("clear").addEventListener("click", () => {
  state.endpoints = [];
  renderInspector();
  renderDraft();
  draw();
});
element("add-connect").addEventListener("click", () => {
  if (state.endpoints.length !== 2 || saving) return;
  try {
    const [left, right] = state.endpoints.map((port) => ({ instance: port.instance, terminal: port.name }));
    commit([...draft, { op: "connect", endpoints: [left, right], points: connectionRoute(state.endpoints) }]);
    state.endpoints = [];
    renderInspector();
    renderDraft();
    draw();
    message("Connection added to the cell edit.");
  } catch (error) { message(error instanceof Error ? error.message : String(error), true); }
});

function parameterRow(name = "", value = ""): void {
  const row = item("div", "", "parameter-row");
  const key = item("input", ""), input = item("input", ""), remove = item("button", "Remove");
  key.setAttribute("aria-label", "Parameter name");
  key.maxLength = 128;
  key.value = name;
  input.setAttribute("aria-label", "Parameter value");
  input.maxLength = 64;
  input.value = value;
  remove.type = "button";
  remove.setAttribute("aria-label", "Remove parameter row");
  remove.addEventListener("click", () => row.remove());
  row.append(key, input, remove);
  element("parameter-rows").append(row);
}

let parameterInstance: string | null | undefined;
function renderParameters(force = false): void {
  if (!force && parameterInstance === state.instance) return;
  parameterInstance = state.instance;
  element("parameter-rows").replaceChildren();
  const change = draft.find((entry) => entry.op === "set-parameters" && entry.instance === state.instance);
  if (change?.op === "set-parameters") Object.entries(change.parameters).forEach(([key, value]) => parameterRow(key, value));
  else parameterRow();
}
element("parameter-row").addEventListener("click", () => parameterRow());
element("parameter-apply").addEventListener("click", () => {
  if (!state.instance || saving) return;
  try {
    const rows = [...element("parameter-rows").querySelectorAll(".parameter-row")].map((row): [string, string] => {
      const inputs = row.querySelectorAll("input");
      return [inputs[0].value, inputs[1].value];
    });
    const parameters = setParameters([], state.instance, rows)[0];
    commit([...draft.filter((change) => change.op !== "set-parameters" || change.instance !== state.instance), parameters]);
    renderParameters(true);
    renderDraft();
    message(`Parameters added for ${state.instance}.`);
  } catch (error) { message(error instanceof Error ? error.message : String(error), true); }
});

async function saveDraft(submit: boolean): Promise<void> {
  if (!original || !session || session.stale || session.conflict || applyingError || saving) return;
  const generation = state.request;
  try {
    if (!element("title").value.trim()) throw new Error("Enter a title of 1–120 characters.");
    saving = true;
    renderDraft();
    await session.flush();
    const { source, library, cell, view } = original;
    const payload = { target: { source, library, cell, view }, revision: session.base, changes: structuredClone(session.changes),
      title: element("title").value, simulation: element("simulation").value, acceptance: element("acceptance").value, note: element("note").value, submit };
    const request = parseRequest((await requestApi("/api/requests", payload)).request);
    if (generation === state.request) {
      for (const field of ["title", "simulation", "acceptance", "note"] as const) element(field).value = "";
      renderParameters(true);
    }
    await requests.select(request.id);
    await requests.refresh();
    message(submit ? "Request submitted. An agent can claim it." : "Draft saved on the server.");
  } catch (error) { message(error instanceof Error ? error.message : String(error), true); }
  finally { saving = false; renderDraft(); }
}
element("save").addEventListener("click", () => { void saveDraft(false); });
element("submit-draft").addEventListener("click", () => { void saveDraft(true); });

function hitTest(x: number, y: number): Hit | undefined {
  let nearest: Hit | undefined;
  let distance = 12;
  for (const hit of state.hits) {
    if (hit.kind !== "terminal" && hit.kind !== "pin") continue;
    const candidate = Math.hypot(x - hit.x, y - hit.y);
    if (candidate < distance) {
      nearest = hit;
      distance = candidate;
    }
  }
  if (nearest) return nearest;
  const contains = (hit: Extract<Hit, { kind: "device" }>) =>
    x >= hit.left && x <= hit.right && y >= hit.top && y <= hit.bottom;
  const fallback = state.hits.find((hit) => hit.kind === "device" && !hit.symbolResolved && contains(hit));
  const wire = state.hits.find((hit) =>
    hit.kind === "wire" && hit.path.some((point, index) => index && segmentDistance(x, y, hit.path[index - 1], point) < 5));
  if (fallback) return fallback;
  if (wire && state.hits.some((hit) => hit.kind === "device" && hit.symbolResolved && contains(hit))) return wire;
  return state.hits.find((hit) => hit.kind === "device" && contains(hit)) ?? wire;
}

canvas.addEventListener("pointerdown", (event) => {
  if (event.button !== 0) return;
  editCanvas.focus();
  state.drag = { x: event.clientX, y: event.clientY, viewX: state.view.x, viewY: state.view.y, moved: false };
  canvas.setPointerCapture(event.pointerId);
});
canvas.addEventListener("pointermove", (event) => {
  const x = event.clientX - canvas.getBoundingClientRect().left;
  const y = event.clientY - canvas.getBoundingClientRect().top;
  cursor = snap([(x - state.view.x) / state.view.scale, (state.view.y - y) / state.view.scale]);
  if (moving || placement) { draw(); return; }
  if (!state.drag) {
    canvas.classList.toggle("port", hitTest(x, y)?.kind === "terminal");
    return;
  }
  const dx = event.clientX - state.drag.x;
  const dy = event.clientY - state.drag.y;
  if (Math.hypot(dx, dy) < 4 && !state.drag.moved) return;
  state.drag.moved = true;
  canvas.classList.add("down");
  state.view.x = state.drag.viewX + dx;
  state.view.y = state.drag.viewY + dy;
  draw();
});
canvas.addEventListener("pointerup", (event) => {
  const drag = state.drag;
  state.drag = null;
  canvas.classList.remove("down");
  if (!drag || drag.moved) return;
  const rect = canvas.getBoundingClientRect();
  const hit = hitTest(event.clientX - rect.left, event.clientY - rect.top);
  cursor = snap([(event.clientX - rect.left - state.view.x) / state.view.scale, (state.view.y - event.clientY + rect.top) / state.view.scale]);
  try {
    if (placement) { commit([...draft, { ...placement, xy: cursor }]); setTool("Select"); return; }
    if (moving) {
      const selected = state.snapshot?.instances.find((entry) => entry.name === moving);
      if (selected?.xy) commit([...draft, { op: "move-instance", instance: moving, from_xy: selected.xy, to_xy: cursor }]);
      setTool("Select"); return;
    }
    if (tool === "Move" && (hit?.kind === "device" || hit?.kind === "terminal")) {
      moving = hit.kind === "device" ? hit.instance : hit.port.instance;
      selectedWire = null;
      state.instance = moving; draw(); return;
    }
  } catch (error) { message(String(error), true); return; }
  if (hit?.kind === "terminal") { chooseTerminal(hit.port); if (tool === "Wire" && state.endpoints.length === 2) element("add-connect").click(); }
  else if (hit?.kind === "pin") selectNet(hit.pin.net);
  else if (hit?.kind === "wire") { selectedWire = state.snapshot?.wires.indexOf(hit.wire) ?? null; state.instance = null; selectNet(hit.wire.net); renderInspector(); }
  else if (hit?.kind === "device") {
    selectedWire = null;
    state.instance = hit.instance;
    renderInspector();
    draw();
  }
});
canvas.addEventListener("lostpointercapture", () => {
  state.drag = null;
  canvas.classList.remove("down");
});
canvas.addEventListener("wheel", (event) => {
  event.preventDefault();
  const rect = canvas.getBoundingClientRect();
  zoom(Math.exp(-Math.max(-180, Math.min(180, event.deltaY)) * 0.002), event.clientX - rect.left, event.clientY - rect.top);
}, { passive: false });
element("fit").addEventListener("click", fit);
element("zoom-in").addEventListener("click", () => zoom(1.25));
element("zoom-out").addEventListener("click", () => zoom(0.8));
new ResizeObserver(() => state.scene ? fit() : draw()).observe(element("canvas-shell"));
new ResizeObserver((entries) => {
  element("original-tools-spacer").style.height = `${entries[0].target.getBoundingClientRect().height}px`;
  draw();
}).observe(document.querySelector(".edit-tools")!);
let originalDrag: { x: number; y: number; viewX: number; viewY: number } | null = null;
originalCanvas.addEventListener("pointerdown", (event) => {
  if (event.button !== 0) return;
  originalDrag = { x: event.clientX, y: event.clientY, viewX: state.view.x, viewY: state.view.y };
  originalCanvas.setPointerCapture(event.pointerId);
});
originalCanvas.addEventListener("pointermove", (event) => {
  if (!originalDrag) return;
  state.view.x = originalDrag.viewX + event.clientX - originalDrag.x;
  state.view.y = originalDrag.viewY + event.clientY - originalDrag.y;
  draw();
});
originalCanvas.addEventListener("pointerup", () => { originalDrag = null; });
originalCanvas.addEventListener("lostpointercapture", () => { originalDrag = null; });
originalCanvas.addEventListener("wheel", (event) => {
  event.preventDefault();
  const rect = originalCanvas.getBoundingClientRect();
  zoom(Math.exp(-Math.max(-180, Math.min(180, event.deltaY)) * 0.002), event.clientX - rect.left, event.clientY - rect.top);
}, { passive: false });
function showView(libraries: boolean): void {
  element("source").hidden = libraries;
  element("library-workspace").hidden = !libraries;
  element("schematic-workspace").hidden = libraries;
  element("show-libraries").setAttribute("aria-pressed", String(libraries));
  element("show-schematic").setAttribute("aria-pressed", String(!libraries));
  if (!libraries) fit();
}
const libraryPanel = new LibraryPanel((library, cell, source) => {
  element("library").value = library;
  element("cell").value = cell;
  showView(false);
  void open(`${source === "demo" ? "/api/demo" : "/api/schematic"}?${new URLSearchParams({ library, cell })}`);
});
element("show-libraries").addEventListener("click", () => { showView(true); void libraryPanel.show(); });
element("show-schematic").addEventListener("click", () => showView(false));
protectPendingEdits(() => session, window, document);
open("/api/demo");
