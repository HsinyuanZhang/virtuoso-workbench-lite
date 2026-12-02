import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import { resolve } from "node:path";
import { buildScene } from "../src/logic";
import type { Point, Snapshot } from "../src/types";
import { clearDemoEdit } from "./edit-helpers";

const editPath = "/api/edits/examples/Differential%20pair";
test.beforeEach(async ({ request }) => { await clearDemoEdit(request); });

test("inspector device selection replaces wire selection, and wire selection replaces the device", async ({ page }) => {
  const snapshot = await ready(page), canvas = page.locator("#schematic");
  const selectWire = async () => {
    const wire = snapshot.wires.find((wire) => wire.net === "VDD")!;
    await canvas.click({ position: await pixel(page, snapshot, [(wire.points[0][0] + wire.points[1][0]) / 2, (wire.points[0][1] + wire.points[1][1]) / 2]) });
  };
  await selectWire();
  await page.locator("#instances").selectOption("MN1");
  await page.locator("#tool-delete").click();
  await expect(page.locator("#draft-changes")).toContainText("Remove MN1");
  await expect(page.locator("#draft-changes")).not.toContainText("Delete wire");
  await page.locator("#tool-undo").click();
  await page.locator("#instances").selectOption("MN1");
  await selectWire();
  await page.locator("#tool-delete").click();
  await expect(page.locator("#draft-changes")).toContainText("Delete wire VDD");
  await expect(page.locator("#draft-changes")).not.toContainText("Remove MN1");
});

test("tap-only move and placement use the release location without a pointermove", async ({ page }) => {
  const snapshot = await ready(page), canvas = page.locator("#schematic");
  await canvas.focus(); await page.keyboard.press("m");
  await canvas.click({ position: await pixel(page, snapshot, [-4, -1]) });
  const tap = async (point: Point) => {
    const position = await pixel(page, snapshot, point), box = await canvas.boundingBox();
    if (!box) throw new Error("No canvas");
    const event = { clientX: box.x + position.x, clientY: box.y + position.y, pointerId: 31, button: 0 };
    await canvas.dispatchEvent("pointerdown", event);
    await canvas.dispatchEvent("pointerup", event);
  };
  await tap([-1, 1]);
  await expect(page.locator("#draft-changes")).toContainText("Move MN1 (-4, -1) → (-1, 1)");
  await page.locator("#tool-add").click();
  await expect(page.locator("#picker-view")).toHaveValue("symbol");
  await page.locator("#picker-ok").click();
  await expect(page.locator("#add-instance-dialog")).not.toBeVisible();
  await tap([2, 3]);
  await expect(page.locator("#draft-changes")).toContainText("at (2, 3) R0");
});

async function ready(page: Page): Promise<Snapshot> {
  await page.goto("/");
  await expect(page.locator("#edit-save-status")).toContainText("Saved rev");
  return await (await page.request.get("/api/demo")).json() as Snapshot;
}

async function pixel(page: Page, snapshot: Snapshot, point: Point): Promise<{ x: number; y: number }> {
  const area = buildScene(snapshot, []).area;
  const size = await page.locator("#schematic").evaluate((canvas: HTMLCanvasElement) => ({ width: canvas.clientWidth, height: canvas.clientHeight }));
  const scale = Math.max(0.01, Math.min(Math.max(1, size.width - 108) / Math.max(area.right - area.left, 0.1), Math.max(1, size.height - 90) / Math.max(area.top - area.bottom, 0.1)));
  return { x: size.width / 2 + (point[0] - (area.left + area.right) / 2) * scale, y: size.height / 2 - (point[1] - (area.top + area.bottom) / 2) * scale };
}

test("M moves on grid, R rotates, undo/redo works, and auto-save survives reload and submits the saved edit", async ({ page }) => {
  await page.setViewportSize({ width: 2100, height: 1100 });
  const snapshot = await ready(page), canvas = page.locator("#schematic");
  await expect(page.locator("#original-schematic")).toBeVisible();
  const originalPixels = await page.locator("#original-schematic").evaluate((canvas: HTMLCanvasElement) => canvas.toDataURL());
  await canvas.focus(); await page.keyboard.press("m");
  await canvas.click({ position: await pixel(page, snapshot, [-4, -1]) });
  await canvas.click({ position: await pixel(page, snapshot, [-1.01, 0.99]) });
  await expect(page.locator("#draft-changes")).toContainText("Move MN1 (-4, -1) → (-1, 1)");
  await expect(page.locator("#draft-changes li code").first()).toHaveText("MN1");
  const fonts = await page.locator("#draft-changes li").first().evaluate((entry) => ({ line: getComputedStyle(entry).fontFamily, name: getComputedStyle(entry.querySelector("code")!).fontFamily }));
  expect(fonts.line).not.toBe(fonts.name);
  expect(fonts.name).toContain("Mono");
  await page.keyboard.press("r");
  await expect(page.locator("#master")).toContainText("R90");
  await page.keyboard.press("u");
  await expect(page.locator("#master")).toContainText("R0");
  await page.keyboard.press("Shift+u");
  await expect(page.locator("#master")).toContainText("R90");
  await expect(page.locator("#edit-save-status")).toContainText("Saved rev");
  const saved = await (await page.request.get(editPath)).json() as { edit: { base_revision: string; changes: unknown[] } };
  expect(saved.edit.changes).toHaveLength(2);
  expect(await page.locator("#original-schematic").evaluate((canvas: HTMLCanvasElement) => canvas.toDataURL())).toBe(originalPixels);
  await page.screenshot({ path: resolve("../.artifacts/cell-edit-wide.png"), fullPage: true });
  await page.reload();
  await expect(page.locator("#draft-changes > li")).toHaveCount(2);
  await page.locator("#instances").selectOption("MN1");
  await expect(page.locator("#master")).toContainText("R90");
  await page.getByLabel("Title", { exact: true }).fill("Review saved placement edit");
  const response = page.waitForResponse((response) => response.url().endsWith("/api/requests") && response.request().method() === "POST");
  await page.locator("#submit-draft").click();
  const received = await response;
  expect(received.status()).toBe(201);
  const request = (await received.json() as { request: { base_revision: string; changes: unknown[] } }).request;
  expect(request.changes).toEqual(saved.edit.changes);
  expect(request.base_revision).toBe(saved.edit.base_revision);
});

test("W connects terminals, Delete removes a selected wire or device, and Reset asks for confirmation", async ({ page }) => {
  const snapshot = await ready(page), canvas = page.locator("#schematic"), scene = buildScene(snapshot, []);
  const port = (instance: string, terminal: string) => {
    const pin = scene.devices.find((device) => device.instance.name === instance)?.ports.find((pin) => pin.name === terminal);
    if (!pin) throw new Error("Missing synthetic terminal");
    return pin.position;
  };
  await canvas.focus(); await page.keyboard.press("w");
  await canvas.click({ position: await pixel(page, snapshot, port("MN3", "B")) });
  await canvas.click({ position: await pixel(page, snapshot, port("MN3", "S")) });
  await expect(page.locator("#draft-changes")).toContainText("Wire MN3.B – MN3.S");
  await expect(page.locator("#checks-status")).toContainText("0 findings");
  await page.keyboard.press("Escape");
  const wire = snapshot.wires.find((wire) => wire.net === "VDD");
  if (!wire) throw new Error("Missing synthetic wire");
  const midpoint: Point = [(wire.points[0][0] + wire.points[1][0]) / 2, (wire.points[0][1] + wire.points[1][1]) / 2];
  await canvas.click({ position: await pixel(page, snapshot, midpoint) });
  await page.keyboard.press("Delete");
  await expect(page.locator("#draft-changes")).toContainText("Delete wire VDD");
  await canvas.click({ position: await pixel(page, snapshot, [-4, -1]) });
  await page.keyboard.press("Backspace");
  await expect(page.locator("#draft-changes")).toContainText("Remove MN1");
  await expect(page.locator("#instances option").filter({ hasText: /^MN1$/ })).toHaveCount(0);
  page.once("dialog", (dialog) => dialog.dismiss());
  await page.locator("#tool-reset").click();
  await expect(page.locator("#draft-changes > li")).toHaveCount(3);
  page.once("dialog", (dialog) => dialog.accept());
  await page.locator("#tool-reset").click();
  await expect(page.locator("#draft-changes > li")).toHaveCount(0);
  await expect(page.locator("#instances option").filter({ hasText: /^MN1$/ })).toHaveCount(1);
});

test("Add Instance filters and refreshes inventory, places a rotated symbol and persists in demo mode", async ({ page }) => {
  const snapshot = await ready(page), canvas = page.locator("#schematic");
  let inventoryCalls = 0;
  page.on("request", (request) => { if (request.url().includes("/api/libraries")) inventoryCalls++; });
  await canvas.focus(); await page.keyboard.press("i");
  const dialog = page.getByRole("dialog", { name: "Add Instance", exact: true });
  await expect(dialog).toBeVisible();
  await expect(page.locator("#picker-library option").first()).toHaveAttribute("value", "examples");
  await expect(page.locator("#picker-cell")).toHaveValue("amplifier");
  await expect(page.locator("#picker-view")).toHaveValue("symbol");
  await page.locator("#picker-hide").uncheck();
  await expect(page.locator("#picker-cell option[value=layout_only]")).toBeDisabled();
  await page.locator("#picker-hide").check();
  await page.locator("#picker-cell-filter").fill("amp");
  await page.locator("#picker-view-filter").fill("sym");
  await page.screenshot({ path: resolve("../.artifacts/cell-edit-add-instance.png"), fullPage: true });
  const beforeRefresh = inventoryCalls;
  await page.locator("#picker-refresh").click();
  await expect.poll(() => inventoryCalls).toBeGreaterThan(beforeRefresh);
  await page.locator("#picker-ok").click();
  await expect(dialog).not.toBeVisible();
  await page.keyboard.press("r");
  await canvas.click({ position: await pixel(page, snapshot, [1, 1]) });
  await expect(page.locator("#draft-changes")).toContainText("Add I0 examples/amplifier/symbol at (1, 1) R90");
  await expect(page.locator("#edit-save-status")).toContainText("Saved rev");
  await page.reload();
  await page.locator("#instances").selectOption("I0");
  await expect(page.locator("#master")).toContainText("examples/amplifier · R90");
  await expect(page.locator("#symbol-status")).toContainText("resolved");
  await page.locator("#tool-add").click();
  await expect(page.locator("#picker-name")).toHaveValue("I1");
  await page.keyboard.press("Escape");
  await expect(dialog).not.toBeVisible();
});

test("an edit 409 preserves local changes and Reload fetches the winner", async ({ page }) => {
  await ready(page);
  await page.locator("#instances").selectOption("MN1");
  await page.route("**/api/edits/**", async (route) => {
    if (route.request().method() === "PUT") return route.fulfill({ status: 409, json: { error: "Cell edit changed" } });
    return route.continue();
  });
  await page.locator("#tool-rotate").click();
  await expect(page.locator("#edit-save-status")).toContainText("conflict");
  await expect(page.locator("#draft-changes > li")).toHaveCount(1);
  await expect(page.locator("#submit-draft")).toBeDisabled();
  page.once("dialog", (dialog) => dialog.accept());
  await page.locator("#edit-reload").click();
  await expect(page.locator("#draft-changes > li")).toHaveCount(0);
  await expect(page.locator("#edit-save-status")).toContainText("Saved rev");
});

test("stale-base edits remain visible, cannot submit, and can be discarded", async ({ page }) => {
  const snapshot = await ready(page);
  const current = await (await page.request.get(editPath)).json() as { revision: number };
  const response = await page.request.put(editPath, { headers: { Origin: "http://127.0.0.1:8877" }, data: {
    expected_revision: current.revision, base_revision: snapshot.revision, view: "schematic", author: "synthetic", changes: [{ op: "set-orientation", instance: "MN1", from_orientation: "R0", to_orientation: "R90" }],
  } });
  expect(response.ok()).toBe(true);
  await page.route("**/api/demo", async (route) => {
    const response = await route.fetch(); const changed = await response.json() as Snapshot;
    await route.fulfill({ json: { ...changed, revision: "new-synthetic-revision" } });
  });
  await page.reload();
  await expect(page.locator("#edit-stale")).toBeVisible();
  await expect(page.locator("#draft-changes > li")).toHaveCount(1);
  await page.locator("#instances").selectOption("MN1");
  await expect(page.locator("#master")).toContainText("R90");
  await expect(page.locator("#submit-draft")).toBeDisabled();
  page.once("dialog", (dialog) => dialog.accept());
  await page.locator("#edit-discard").click();
  await expect(page.locator("#edit-stale")).not.toBeVisible();
  await expect(page.locator("#draft-changes > li")).toHaveCount(0);
});

test("narrow screens toggle Original and Edit while sharing pan and zoom", async ({ page }) => {
  await page.setViewportSize({ width: 700, height: 900 });
  await ready(page);
  await expect(page.locator("#schematic")).toBeVisible();
  await expect(page.locator("#original-schematic")).not.toBeVisible();
  await page.locator("#pane-original").click();
  await expect(page.locator("#original-schematic")).toBeVisible();
  await expect(page.locator("#schematic")).not.toBeVisible();
  const original = page.locator("#original-schematic");
  const before = await original.evaluate((canvas: HTMLCanvasElement) => canvas.toDataURL());
  await original.hover(); await page.mouse.wheel(0, -100);
  expect(await original.evaluate((canvas: HTMLCanvasElement) => canvas.toDataURL())).not.toBe(before);
  await page.locator("#pane-edit").click();
  await expect(page.locator("#schematic")).toBeVisible();
  await page.screenshot({ path: resolve("../.artifacts/cell-edit-narrow.png"), fullPage: true });
});
