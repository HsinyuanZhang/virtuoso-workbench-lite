import { test, expect } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { resolve } from "node:path";
import { clearDemoEdit } from "./edit-helpers";

test.beforeEach(async ({ request }) => { await clearDemoEdit(request); });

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
  const noteList = await (await page.request.get("/api/notes?library=examples")).json() as { notes: unknown[] };
  expect(noteList.notes[0]).not.toHaveProperty("history");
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

test("note summaries follow pages, and a history error does not hide cells", async ({ page }) => {
  const cursor = "a".repeat(64);
  const requests: string[] = [];
  await page.route("**/api/notes?*", async (route) => {
    const url = new URL(route.request().url());
    requests.push(url.search);
    const second = url.searchParams.has("cursor");
    await route.fulfill({ json: { notes: [{ library: "examples", cell: second ? "controller" : "amplifier",
      revision: 1, text: second ? "Second page note" : "First page note", author: "worker", role: "agent", updated_at: null }],
    next_cursor: second ? null : cursor } });
  });
  await page.route("**/api/notes/examples/controller", (route) => route.fulfill({ status: 503, json: { error: "Unavailable" } }));
  await page.goto("/");
  await page.getByRole("button", { name: "Libraries", exact: true }).click();
  await expect(page.locator("#cell-rows tr")).toHaveCount(3);
  expect(requests).toHaveLength(2);
  expect(requests[1]).toContain(`cursor=${cursor}`);
  await page.getByLabel("Filter cells, views or notes").fill("Second page");
  await expect(page.locator("#cell-rows tr")).toHaveCount(1);
  await page.getByRole("button", { name: "controller", exact: true }).click();
  await expect(page.getByText(/Could not load the cell note/)).toBeVisible();
  await expect(page.locator("#cell-rows tr")).toHaveCount(1);
  await expect(page.getByRole("button", { name: "Save note", exact: true })).toBeDisabled();
});

test("selected rows keep edits and changing rows requires consent only for dirty notes", async ({ page }) => {
  const dialogs: string[] = [];
  let discard = false;
  page.on("dialog", async (dialog) => {
    dialogs.push(dialog.message());
    if (discard) await dialog.accept();
    else await dialog.dismiss();
  });
  await page.goto("/");
  await page.getByRole("button", { name: "Libraries", exact: true }).click();
  const controller = page.getByRole("button", { name: "controller", exact: true });
  const amplifier = page.getByRole("button", { name: "amplifier", exact: true });
  const editor = page.getByLabel("Cell note", { exact: true });
  await controller.click();
  await editor.fill("Unsaved follow-up.");
  await controller.click();
  await expect(editor).toHaveValue("Unsaved follow-up.");
  await page.locator("#cell-rows tr[aria-selected=true] td").nth(1).click();
  await expect(editor).toHaveValue("Unsaved follow-up.");
  expect(dialogs).toHaveLength(0);
  await amplifier.click();
  await expect(page.locator("#cell-detail h2")).toHaveText("controller");
  await expect(editor).toHaveValue("Unsaved follow-up.");
  expect(dialogs).toEqual(["Discard unsaved changes to this cell note?"]);
  discard = true;
  await amplifier.click();
  await expect(page.locator("#cell-detail h2")).toHaveText("amplifier");
  await expect(editor).toBeEnabled();
  expect(dialogs).toHaveLength(2);
  await controller.click();
  await editor.fill("Saved follow-up.");
  await page.getByRole("button", { name: "Save note", exact: true }).click();
  await expect(page.getByText("Note saved.", { exact: true })).toBeVisible();
  await amplifier.click();
  await expect(editor).toBeEnabled();
  expect(dialogs).toHaveLength(2);
  await controller.click();
  await expect(editor).toHaveValue("Saved follow-up.");
  await editor.fill("Temporary edit");
  await editor.fill("Saved follow-up.");
  await amplifier.click();
  await expect(page.locator("#cell-detail h2")).toHaveText("amplifier");
  expect(dialogs).toHaveLength(2);
});

test("cell notes keep oversized edits intact and block Save above 500 code points", async ({ page }) => {
  const legacy = { library: "examples", cell: "amplifier", revision: 1, text: "📝".repeat(650) + "TAIL",
    author: "helper", role: "agent", updated_at: null, history: [] };
  await page.route("**/api/notes/examples/amplifier", (route) => route.fulfill({ json: { note: legacy } }));
  await page.goto("/");
  await page.getByRole("button", { name: "Libraries", exact: true }).click();
  await page.getByRole("button", { name: "amplifier", exact: true }).click();
  const editor = page.getByLabel("Cell note", { exact: true });
  const save = page.getByRole("button", { name: "Save note", exact: true });
  await expect(editor).toHaveValue(legacy.text);
  await expect(page.locator("#cell-note-count")).toContainText("654 / 500 characters");
  await expect(editor).not.toHaveAttribute("maxlength", /.+/);
  await expect(save).toBeDisabled();
  await editor.press("ControlOrMeta+End");
  await editor.press("Backspace");
  await expect(editor).toHaveValue(legacy.text.slice(0, -1));
  await expect(page.locator("#cell-note-count")).toContainText("653 / 500 characters");
  await expect(page.locator("#cell-note-count")).toHaveCSS("color", "rgb(245, 78, 0)");
  await expect(save).toBeDisabled();
  await page.screenshot({ path: resolve("../.artifacts/note-limit-preserved.png"), fullPage: true });
  for (const text of ["a".repeat(501), "📝".repeat(501), "e\u0301".repeat(251)]) {
    await editor.fill(text);
    await expect(editor).toHaveValue(text);
    await expect(page.locator("#cell-note-count")).toContainText(`${Array.from(text).length} / 500 characters`);
    await expect(save).toBeDisabled();
  }
  let savedText = "";
  await page.route("**/api/notes", async (route) => {
    const payload = route.request().postDataJSON() as { text: string };
    savedText = payload.text;
    await route.fulfill({ json: { note: { ...legacy, text: savedText, revision: 2 } } });
  });
  await editor.fill("📝".repeat(500));
  await save.click();
  await expect(page.getByText("Note saved.", { exact: true })).toBeVisible();
  expect(Array.from(savedText)).toHaveLength(500);
  await editor.fill("");
  await expect(page.locator("#cell-note-count")).toHaveText("0 / 500 characters");
  await expect(save).toBeEnabled();
});
