import { test, expect } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { resolve } from "node:path";

test.use({ timezoneId: "America/New_York", locale: "en-US" });

test("demo library overview, note authors, history and revision conflicts", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Libraries", exact: true }).click();
  await expect(page.getByText("Demo · synthetic libraries")).toBeVisible();
  await expect(page.locator("#cell-rows tr")).toHaveCount(3);
  await expect(page.locator("#cell-rows tr").first()).toContainText("4:53:21 AM EDT");
  await expect(page.getByText("Reference (PDK / Cadence)", { exact: true })).toBeVisible();
  await expect(page.locator("#reference-libraries")).toBeHidden();
  await page.getByRole("button", { name: "amplifier", exact: true }).click();
  await expect(page.getByRole("complementary", { name: "Cell details" })).toContainText("File owner: demo-owner");
  await expect(page.locator("#cell-detail")).toContainText("4:53:20 AM EDT");
  await expect(page.getByRole("button", { name: "Open schematic", exact: true })).toBeVisible();
  await page.getByLabel("Cell note", { exact: true }).fill("Review bias tomorrow.");
  await page.getByRole("button", { name: "Save note", exact: true }).click();
  await expect(page.getByText("Note saved.", { exact: true })).toBeVisible();
  await expect(page.getByText(/Last note author: .*\(human\)/)).toBeVisible();

  const cli = resolve("../.venv/bin/vwb");
  execFileSync(cli, ["--state-dir", process.env.VWB_E2E_STATE_DIR!, "note", "set", "--library", "examples", "--cell", "amplifier",
    "--message", "Agent checked bias. One follow-up remains.", "--agent", "demo-helper", "--base-revision", "1"]);
  await page.getByLabel("Cell note", { exact: true }).fill("My unsaved follow-up.");
  await page.getByRole("button", { name: "Save note", exact: true }).click();
  await expect(page.getByText(/Note conflict: another author saved/)).toBeVisible();
  await expect(page.getByLabel("Cell note", { exact: true })).toHaveValue("My unsaved follow-up.");
  await page.screenshot({ path: resolve("../.artifacts/library-overview-conflict.png"), fullPage: true });
  page.once("dialog", (dialog) => { void dialog.accept(); });
  await page.getByRole("button", { name: "Reload latest note", exact: true }).click();
  await expect(page.getByLabel("Cell note", { exact: true })).toHaveValue("Agent checked bias. One follow-up remains.");
  await expect(page.getByText("Last note author: demo-helper (agent) · Revision 2")).toBeVisible();
  await page.getByText(/^Revision 1 ·/).click();
  await expect(page.locator("#cell-detail pre")).toHaveText("Review bias tomorrow.");
  await page.screenshot({ path: resolve("../.artifacts/library-overview.png"), fullPage: true });
  await page.getByLabel("Filter cells, views or notes").fill("demo-helper");
  await expect(page.locator("#cell-rows tr")).toHaveCount(1);
  await page.getByLabel("Filter cells, views or notes").fill("absent");
  await expect(page.locator("#cell-rows tr")).toHaveCount(0);
  await page.getByLabel("Filter cells, views or notes").fill("");
  await page.getByRole("button", { name: "controller", exact: true }).click();
  await expect(page.locator("#cell-detail")).toContainText("Type: Unknown · Master: None");
  await expect(page.getByRole("button", { name: "Open schematic", exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "amplifier", exact: true }).click();
  await page.getByRole("button", { name: "Open schematic", exact: true }).click();
  await expect(page.locator("#schematic-workspace")).toBeVisible();
  await expect(page.locator("#library-workspace")).toBeHidden();
  await expect(page.locator("#cell-title")).toHaveText("amplifier");
  await expect(page.locator("#cell-path")).toHaveText("examples / schematic");
});
