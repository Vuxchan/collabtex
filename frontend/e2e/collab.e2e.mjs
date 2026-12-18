// End-to-end browser test: two users collaborate in real time, compile, and inspect diagnostics.
// Usage: BASE_URL=http://localhost:5173 node e2e/collab.e2e.mjs   (requires the full stack running)
import { createRequire } from "node:module";
const require = createRequire(import.meta.url);
// Resolved from the project or, via NODE_PATH, a global install
const { chromium } = require("playwright");
import assert from "node:assert/strict";
import fs from "node:fs";

const BASE = process.env.BASE_URL ?? "http://localhost:5173";
const OUT = process.env.SCREENSHOT_DIR ?? "e2e-screenshots";
fs.mkdirSync(OUT, { recursive: true });
const uid = Date.now().toString(36);

async function register(page, name, next) {
  await page.goto(`${BASE}/register${next ? `?next=${encodeURIComponent(next)}` : ""}`);
  await page.fill("#name", name);
  await page.fill("#email", `${name.toLowerCase()}-${uid}@example.com`);
  await page.fill("#password", "correct horse battery");
  await page.click("button[type=submit]");
}

// Document text without remote-cursor widgets (caret + name label)
const editorText = (page) => page.evaluate(() => {
  const lines = [...document.querySelectorAll(".cm-content .cm-line")].map((l) => {
    const c = l.cloneNode(true);
    c.querySelectorAll(".cm-ySelectionCaret, .cm-ySelectionInfo, .cm-widgetBuffer").forEach((n) => n.remove());
    return c.textContent.replace(/\u2060/g, "");
  });
  return lines.join("\n");
});

const browser = await chromium.launch();
try {
  const ctxA = await browser.newContext({ viewport: { width: 1500, height: 900 }, deviceScaleFactor: 1 });
  const ctxB = await browser.newContext({ viewport: { width: 1500, height: 900 }, deviceScaleFactor: 1 });
  const a = await ctxA.newPage();
  const b = await ctxB.newPage();
  for (const [p, n] of [[a, "A"], [b, "B"]]) p.on("pageerror", (e) => console.error(`[page ${n}]`, e.message));

  // 1. Alice registers and creates a project from the thesis template
  await register(a, "Alice");
  await a.getByRole("button", { name: "New project" }).click();
  await a.fill("input[placeholder='My paper']", `Thesis ${uid}`);
  await a.getByRole("button", { name: /Thesis \/ Report/ }).click();
  await a.getByRole("button", { name: "Create project" }).click();
  await a.waitForURL(/\/project\//);
  await a.waitForSelector(".cm-content");
  await a.waitForFunction(() => document.querySelector(".cm-content")?.textContent?.includes("documentclass"));
  const projectUrl = a.url();
  console.log("✓ project created", projectUrl);

  // 2. Alice creates an invitation link through the Share dialog
  await a.getByRole("button", { name: "Share" }).click();
  await a.getByRole("button", { name: "Create invitation link" }).click();
  const link = await a.locator("code").filter({ hasText: "/invite/" }).innerText();
  await a.keyboard.press("Escape");
  const invitePath = new URL(link).pathname;
  console.log("✓ invitation link", invitePath);

  // 3. Bob registers through the link and accepts
  await register(b, "Bob", invitePath);
  await b.waitForURL(/\/invite\//);
  await b.getByRole("button", { name: /Accept invitation/ }).click();
  await b.waitForURL(/\/project\//);
  await b.waitForFunction(() => document.querySelector(".cm-content")?.textContent?.includes("documentclass"));
  console.log("✓ Bob joined the project");

  // 4. Both type at the same time
  const typeAt = async (page, lineText, text) => {
    await page.locator(".cm-line", { hasText: lineText }).first().click();
    await page.keyboard.press("End");
    await page.keyboard.type(text, { delay: 15 });
  };
  await Promise.all([
    typeAt(a, "\\maketitle", "\n% Alice was here: concurrent edit one"),
    typeAt(b, "\\tableofcontents", "\n% Bob was here: concurrent edit two"),
  ]);
  for (const [p, n] of [[a, "A"], [b, "B"]]) {
    await p.waitForFunction(() => {
      const t = document.querySelector(".cm-content")?.textContent ?? "";
      return t.includes("Alice was here: concurrent edit one") && t.includes("Bob was here: concurrent edit two");
    }, null, { timeout: 10000 }).catch(async (e) => { console.error(n, await editorText(p)); throw e; });
  }
  assert.equal(await editorText(a), await editorText(b));
  console.log("✓ concurrent edits converged in both browsers");

  // remote cursor of the other user is rendered
  await a.waitForSelector(".cm-ySelectionCaret", { timeout: 5000 });
  // presence avatars show both users
  await a.waitForFunction(() => document.querySelectorAll("[data-testid=presence] span[title]").length >= 2, null, { timeout: 8000 });
  console.log("✓ presence + remote cursors visible");
  await a.waitForSelector("text=All changes saved", { timeout: 8000 });

  // 5. Compile and see the PDF
  await a.click("[data-testid=compile-button]");
  await a.waitForSelector("[data-testid=pdf-container] canvas", { timeout: 120000 });
  await a.waitForSelector("[data-testid=compile-status] >> text=success", { timeout: 120000 });
  await b.waitForSelector("[data-testid=pdf-container] canvas", { timeout: 30000 }); // Bob's preview refreshes too
  await a.waitForTimeout(800);
  await a.screenshot({ path: `${OUT}/01-editor-pdf.png` });
  console.log("✓ compiled; PDF rendered for both users");

  // 6. SyncTeX forward search from cursor
  await a.locator(".cm-line", { hasText: "\\include{chapters/introduction}" }).first().click();
  await a.getByRole("button", { name: "Show in PDF" }).click();
  await a.waitForSelector(".synctex-highlight", { timeout: 10000 });
  console.log("✓ SyncTeX forward search highlighted the PDF");

  // 7. Break the document: diagnostics + previous PDF preserved
  await typeAt(a, "\\maketitle", "\n\\undefinedmacro");
  await a.waitForSelector("text=All changes saved", { timeout: 8000 });
  await a.keyboard.press("Control+Enter");
  await a.waitForSelector("[data-testid=compile-status] >> text=failed", { timeout: 120000 });
  await a.waitForSelector("text=Showing the last successful PDF", { timeout: 10000 });
  assert.ok(await a.locator("[data-testid=pdf-container] canvas").count() > 0, "previous PDF still displayed");
  await a.getByRole("tab", { name: /Logs/ }).click();
  await a.waitForSelector("[data-testid=logs-panel] >> text=Undefined control sequence");
  await a.locator(".cm-lint-marker-error").first().waitFor({ timeout: 5000 });
  await a.screenshot({ path: `${OUT}/02-diagnostics.png` });
  console.log("✓ errors reported, lint markers shown, last good PDF kept");

  // 8. Inline comment with mention -> Bob gets it live
  await a.locator(".cm-line", { hasText: "\\tableofcontents" }).first().click();
  await a.keyboard.press("Control+Shift+M");
  await a.fill("[data-testid=comment-draft]", "@Bob can you check the TOC?");
  await a.getByRole("button", { name: "Comment", exact: true }).click();
  await b.getByRole("tab", { name: /comments/i }).click();
  await b.waitForSelector("text=can you check the TOC?", { timeout: 10000 });
  await a.waitForSelector(".cm-comment-range", { timeout: 5000 });
  console.log("✓ inline comment visible to collaborator");

  // 9. History panel shows versions and diff
  await a.getByRole("tab", { name: /history/i }).click();
  await a.getByPlaceholder(/Label/).fill("e2e checkpoint");
  await a.getByRole("button", { name: "Save version" }).click();
  await a.waitForSelector("text=e2e checkpoint");
  console.log("✓ manual version saved");

  // 10. Dark theme screenshot
  await a.getByRole("button", { name: "Toggle theme" }).click();
  await a.getByRole("tab", { name: "PDF" }).click();
  await a.waitForTimeout(600);
  await a.screenshot({ path: `${OUT}/03-dark.png` });
  console.log("ALL E2E CHECKS PASSED");
} finally {
  await browser.close();
}
