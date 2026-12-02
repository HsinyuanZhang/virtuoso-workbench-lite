import type { Change } from "./edit-model";

export interface SummaryPart { text: string; name?: boolean }
const text = (text: string): SummaryPart => ({ text });
const name = (text: string): SummaryPart => ({ text, name: true });
const xy = (point: [number, number]) => `(${point.join(", ")})`;

export function changeSummary(change: Change): SummaryPart[] {
  switch (change.op) {
    case "move-instance": return [text("Move "), name(change.instance), text(` ${xy(change.from_xy)} → ${xy(change.to_xy)}`)];
    case "set-orientation": return [text("Rotate "), name(change.instance), text(` ${change.from_orientation} → ${change.to_orientation}`)];
    case "flip-horizontal": return [text("Flip "), name(change.instance)];
    case "connect": return [text("Wire "), name(`${change.endpoints[0].instance}.${change.endpoints[0].terminal}`), text(" – "), name(`${change.endpoints[1].instance}.${change.endpoints[1].terminal}`), ...(change.net ? [text(" (net "), name(change.net), text(")")] : [])];
    case "remove-wire": return [text("Delete wire "), name(change.net)];
    case "add-instance": return [text("Add "), name(change.name), text(" "), name(`${change.library}/${change.cell}/${change.view ?? "symbol"}`), text(` at ${xy(change.xy ?? [0, 0])} ${change.orientation ?? "R0"}`)];
    case "remove-instance": return [text("Remove "), name(change.name)];
    case "set-parameters": return [text("Set "), name(change.instance), ...Object.entries(change.parameters).flatMap(([key, value]) => [text(" "), name(key), text(`=${value}`)])];
    case "disconnect": return [text("Disconnect "), name(`${change.instance}.${change.terminal}`)];
    case "add-pin": return [text("Add pin "), name(change.name), text(` (${change.direction}, net `), name(change.net), text(")")];
  }
}
