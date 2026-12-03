import { expect, it } from "vitest";
import { changeSummary } from "./change-summary";
import type { Change } from "./edit-model";

it.each<[Change, string]>([
  [{ op: "move-instance", instance: "MN1", from_xy: [-4, -1], to_xy: [-1, 1] }, "Move MN1 (-4, -1) → (-1, 1)"],
  [{ op: "set-orientation", instance: "MN1", from_orientation: "R0", to_orientation: "R90" }, "Rotate MN1 R0 → R90"],
  [{ op: "flip-horizontal", instance: "MP1", from_orientation: "R0", to_orientation: "MY" }, "Flip MP1"],
  [{ op: "connect", endpoints: [{ instance: "MN1", terminal: "G" }, { instance: "MP1", terminal: "G" }], net: "VINP" }, "Wire MN1.G – MP1.G (net VINP)"],
  [{ op: "connect", endpoints: [{ instance: "MN1", terminal: "B" }, { instance: "MN1", terminal: "S" }] }, "Wire MN1.B – MN1.S"],
  [{ op: "remove-wire", net: "VINP", points: [[0, 0], [1, 1]] }, "Delete wire VINP"],
  [{ op: "add-instance", name: "I3", library: "examples", cell: "amplifier", xy: [2, 3], parameters: {} }, "Add I3 examples/amplifier/symbol at (2, 3) R0"],
  [{ op: "add-instance", name: "I0", library: "examples", cell: "amplifier", parameters: {}, orientation: "R90" }, "Add I0 examples/amplifier/symbol at (0, 0) R90"],
  [{ op: "remove-instance", name: "MN3" }, "Remove MN3"],
  [{ op: "set-parameters", instance: "MN1", parameters: { w: "1u", l: "60n" } }, "Set MN1 w=1u l=60n"],
  [{ op: "set-parameters", instance: "MN1", parameters: {} }, "Set MN1"],
  [{ op: "disconnect", instance: "MN1", terminal: "B" }, "Disconnect MN1.B"],
  [{ op: "add-pin", name: "OUT", direction: "output", net: "VOUT" }, "Add pin OUT (output, net VOUT)"],
])("formats %j", (change, expected) => {
  expect(changeSummary(change).map((part) => part.text).join("")).toBe(expected);
});

it("marks names, but not verbs, coordinates or parameter values, for monospace", () => {
  expect(changeSummary({ op: "set-parameters", instance: "MN1", parameters: { w: "1u" } }))
    .toEqual([{ text: "Set " }, { text: "MN1", name: true }, { text: " " }, { text: "w", name: true }, { text: "=1u" }]);
});
