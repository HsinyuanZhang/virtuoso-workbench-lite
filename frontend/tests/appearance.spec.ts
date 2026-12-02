import { test, expect } from "@playwright/test";
import { resolve } from "node:path";
import { clearDemoEdit } from "./edit-helpers";

test.beforeEach(async ({ request }) => { await clearDemoEdit(request); });

test("Cursor chrome stays light and flat while the schematic retains Virtuoso colors", async ({ page }) => {
  await page.goto("/");
  await expect(page.locator("#statistics")).toContainText("instances");
  await expect(page.locator("html")).toHaveCSS("background-color", "rgb(247, 247, 244)");
  await expect(page.locator("body")).toHaveCSS("color", "rgb(38, 37, 30)");
  await expect(page.locator(".right.panel")).toHaveCSS("background-color", "rgb(255, 255, 255)");
  await expect(page.locator("#open-cell")).toHaveCSS("background-color", "rgb(245, 78, 0)");
  await expect(page.locator("#open-cell")).toHaveCSS("color", "rgb(255, 255, 255)");
  await expect(page.locator("#canvas-shell")).toHaveCSS("background-color", "rgb(0, 0, 0)");
  await expect(page.locator("#cell-title")).toHaveCSS("font-weight", "400");
  await expect(page.locator("#cell-title")).toHaveCSS("font-family", /"JetBrains Mono", ui-monospace/);
  await expect(page.locator("#library")).toHaveCSS("border-radius", "10px");
  const colors = await page.locator("#schematic").evaluate((canvas) => {
    if (!(canvas instanceof HTMLCanvasElement)) throw new Error("Missing schematic canvas.");
    const { data } = canvas.getContext("2d")!.getImageData(0, 0, canvas.width, canvas.height);
    const found = new Set<string>();
    for (let i = 0; i < data.length; i += 4) {
      if (data[i + 3] === 255) found.add(`${data[i]},${data[i + 1]},${data[i + 2]}`);
    }
    return [...found];
  });
  for (const color of ["255,0,0", "0,0,255", "0,255,0"]) expect(colors).toContain(color);
  expect(colors).not.toContain("245,78,0");
  await page.screenshot({ path: resolve("../.artifacts/cursor-schematic.png"), fullPage: true });
  await page.getByRole("button", { name: "Libraries", exact: true }).click();
  await expect(page.locator("#cell-rows tr")).toHaveCount(3);
  await page.getByRole("button", { name: "amplifier", exact: true }).click();
  await expect(page.getByLabel("Cell note", { exact: true })).toBeEnabled();
  await expect(page.locator("#show-libraries")).toHaveCSS("background-color", "rgb(245, 78, 0)");
  await expect(page.locator(".view-badge.emphasized").first()).toHaveCSS("border-top-color", "rgb(245, 78, 0)");
  await page.screenshot({ path: resolve("../.artifacts/cursor-libraries.png"), fullPage: true });
  await page.route("**/api/notes", (route) => route.fulfill({ status: 409, json: { error: "Conflict" } }));
  await page.getByLabel("Cell note", { exact: true }).fill("Unsaved review note");
  await page.getByRole("button", { name: "Save note", exact: true }).click();
  const error = page.locator("#cell-detail .error");
  await expect(error).toContainText("Note conflict");
  await expect(error).toHaveCSS("color", "rgb(245, 78, 0)");
  await expect(page.getByLabel("Cell note", { exact: true })).toHaveValue("Unsaved review note");
  expect(await page.locator("body *").evaluateAll((elements) => elements.filter((element) => {
    const style = getComputedStyle(element);
    return style.boxShadow !== "none" || style.fontWeight !== "400";
  }).map((element) => element.tagName))).toEqual([]);
});
