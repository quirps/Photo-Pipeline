import { createRequire } from "node:module";
import { mkdir, writeFile } from "node:fs/promises";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const PLAYWRIGHT_CORE =
  process.env.PLAYWRIGHT_CORE ||
  "C:/Users/Joe/Documents/Playground/MyProfessor/node_modules/playwright-core";
const { chromium } = require(PLAYWRIGHT_CORE);
const CHANNEL = process.env.BROWSER_CHANNEL || "chrome";

const OUT = join(dirname(fileURLToPath(import.meta.url)), "out");
const BASE = process.argv[2] || "http://127.0.0.1:8790";
const INPUT = process.argv[3] || resolve(OUT, "fixtures/in");
const MASKS = process.argv[4] || resolve(OUT, "fixtures/masks");

const report = { base: BASE, checks: [], screenshots: [], consoleErrors: [] };
let failures = 0;

function add(name, ok, detail) {
  report.checks.push({ name, ok: !!ok, detail });
  if (!ok) failures += 1;
  console.log((ok ? "ok   " : "FAIL ") + name + (detail === undefined ? "" : "  " + JSON.stringify(detail)));
}

async function shot(page, name) {
  const path = join(OUT, name);
  await page.screenshot({ path, fullPage: false });
  report.screenshots.push(path);
  console.log("shot " + path);
}

async function inspect(page, label) {
  const data = await page.evaluate(() => {
    const vis = (el) => {
      if (!el || !el.getClientRects().length) return false;
      const style = getComputedStyle(el);
      return style.visibility !== "hidden" && style.display !== "none";
    };
    const interactive = [...document.querySelectorAll("button,a[href],input,select,textarea")].filter(vis);
    const small = [];
    const unnamed = [];
    const tiny = [];
    for (const el of interactive) {
      if (el.closest(".sr-only")) continue;
      const rect = el.getBoundingClientRect();
      const by = (el.getAttribute("aria-labelledby") || "")
        .split(/\s+/)
        .map((id) => (document.getElementById(id) || {}).textContent || "")
        .join(" ");
      const labels = el.labels && el.labels.length ? el.labels[0].innerText : "";
      const label = (
        el.getAttribute("aria-label") ||
        by ||
        labels ||
        el.innerText ||
        el.value ||
        el.title ||
        ""
      ).trim();
      if (!label) unnamed.push(el.tagName.toLowerCase() + (el.id ? "#" + el.id : ""));
      const inlineLink = el.tagName === "A" && getComputedStyle(el).display === "inline";
      const range = el.type === "range" || el.type === "checkbox" || el.type === "radio";
      if (rect.height > 0 && rect.height < 32 && !el.classList.contains("link") && !inlineLink && !range) {
        small.push({ tag: el.tagName.toLowerCase(), h: Math.round(rect.height), label: label.slice(0, 30) });
      }
    }
    for (const el of document.querySelectorAll("p,span,div,a,button,label,strong,dt,dd,li,small,th,td")) {
      if (!vis(el) || el.childElementCount) continue;
      if (el.closest(".sr-only")) continue;
      const size = parseFloat(getComputedStyle(el).fontSize);
      const text = (el.textContent || "").trim();
      if (text && size > 0 && size < 12) tiny.push({ size, text: text.slice(0, 30) });
    }
    return {
      overflowX: Math.max(0, document.documentElement.scrollWidth - document.documentElement.clientWidth),
      unnamed,
      small,
      tiny,
      rows: document.querySelectorAll("#items tr").length,
      status: (document.querySelector("#status") || {}).textContent || "",
      viewerOpen: !!document.querySelector("#viewer[open]"),
    };
  });
  add(`${label}: no horizontal overflow`, data.overflowX <= 1, data.overflowX);
  add(`${label}: interactive elements named`, data.unnamed.length === 0, data.unnamed.slice(0, 6));
  add(`${label}: controls >= 32px`, data.small.length === 0, data.small.slice(0, 6));
  add(`${label}: text >= 12px`, data.tiny.length === 0, data.tiny.slice(0, 6));
  return data;
}

function watchErrors(page) {
  const errors = [];
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  page.on("pageerror", (error) => errors.push(String(error)));
  page.on("requestfailed", (request) => {
    const url = request.url();
    const reason = (request.failure() || {}).errorText || "";
    if (url.includes("/events")) return;
    if (url.endsWith("favicon.ico")) return;
    if (reason.includes("ERR_ABORTED")) return;
    errors.push(`${url} ${reason}`);
  });
  return errors;
}

async function openFirstItem(page) {
  await page.locator("#items tr .file-button").first().click();
  await page.waitForSelector("#viewer[open]", { timeout: 15000 });
  await page.waitForFunction(
    () => {
      const image = document.querySelector("#img-base");
      return image && image.complete && image.naturalWidth > 0;
    },
    { timeout: 20000 }
  );
  await page.waitForTimeout(300);
}

async function main() {
  await mkdir(OUT, { recursive: true });

  let browser;
  try {
    browser = await chromium.launch({ channel: CHANNEL, headless: true });
    console.log("browser " + CHANNEL);
  } catch {
    browser = await chromium.launch({ channel: "msedge", headless: true });
    console.log("browser msedge (" + CHANNEL + " unavailable)");
  }

  // ------------------------------- desktop ------------------------------- //
  const desktop = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 });
  const page = await desktop.newPage();
  const errors = watchErrors(page);
  await page.goto(BASE + "/", { waitUntil: "networkidle", timeout: 30000 });
  await page.waitForSelector("#batch-form");

  await page.fill("#input", INPUT);
  await page.fill("#masks", MASKS);
  await page.click("#start");
  await page.waitForFunction(
    () => {
      const status = document.querySelector("#status");
      return status && /Finished|Failed|Cancelled/.test(status.textContent);
    },
    { timeout: 180000 }
  );
  await page.waitForFunction(() => document.querySelectorAll("#items tr").length >= 4, { timeout: 20000 });
  await page.waitForTimeout(400);

  const desktopBatch = await inspect(page, "desktop batch");
  add("desktop: batch processed 4 items", desktopBatch.rows === 4, desktopBatch.rows);
  add("desktop: problems surfaced", /Needs a look|All clean/.test((await page.locator("#alerts-title").textContent()) || ""), await page.locator("#alerts-title").textContent());
  await shot(page, "ux-desktop-batch.png");

  await openFirstItem(page);
  const lasso = (await page.locator("#m-lasso").textContent()) || "";
  add("desktop: inspector shows a diff lasso score", lasso.trim() !== "-" && lasso.trim() !== "", lasso.trim());
  await shot(page, "ux-desktop-viewer.png");

  const viewerInspect = await inspect(page, "desktop viewer");

  // scrubber: remove brush + apply
  await page.click('[data-tool="remove"]');
  const box = await page.locator("#paint").boundingBox();
  if (box) {
    const startX = box.x + box.width * 0.16;
    const startY = box.y + box.height * 0.16;
    await page.mouse.move(startX, startY);
    await page.mouse.down();
    await page.mouse.move(startX + box.width * 0.1, startY + box.height * 0.02, { steps: 8 });
    await page.mouse.move(startX + box.width * 0.18, startY + box.height * 0.05, { steps: 8 });
    await page.mouse.up();
  }
  await page.waitForTimeout(200);
  const applyEnabled = await page.locator("#apply").isEnabled();
  add("desktop: apply enables after a scrub stroke", applyEnabled, applyEnabled);
  await page.click("#apply");
  await page.waitForFunction(
    () => {
      const status = document.querySelector("#edit-status");
      return status && /Applied|could not|Could not/i.test(status.textContent);
    },
    { timeout: 60000 }
  );
  const editStatus = (await page.locator("#edit-status").textContent()) || "";
  add("desktop: edit applied", /Applied/i.test(editStatus), editStatus);
  add("desktop: undo available after apply", await page.locator("#undo").isEnabled());
  await shot(page, "ux-desktop-edit.png");

  await page.click('[data-view="wipe"]');
  await page.waitForTimeout(200);
  await shot(page, "ux-desktop-wipe.png");
  await page.click('[data-view="outline"]');
  await page.waitForTimeout(200);
  await shot(page, "ux-desktop-outline.png");

  await page.click("#reset");
  await page.waitForFunction(
    () => {
      const status = document.querySelector("#edit-status");
      return status && /Reset|failed/i.test(status.textContent);
    },
    { timeout: 30000 }
  );
  await page.click("#viewer-close");
  await page.waitForTimeout(200);

  // dark mode without reload
  const theme = await page.evaluate(() => document.documentElement.dataset.theme || "auto");
  if (theme !== "dark") {
    await page.click("#theme-toggle");
    const now = await page.evaluate(() => document.documentElement.dataset.theme);
    if (now !== "dark") await page.click("#theme-toggle");
  }
  await page.waitForTimeout(200);
  await inspect(page, "desktop dark");
  await shot(page, "ux-desktop-dark.png");
  // restore
  await page.evaluate(() => {
    localStorage.setItem("bgremover.theme", "auto");
    document.documentElement.dataset.theme = "auto";
  });

  add("desktop: no console or network errors", errors.length === 0, errors.slice(0, 6));
  report.consoleErrors.push(...errors);
  await desktop.close();

  // -------------------------------- mobile ------------------------------- //
  const mobile = await browser.newContext({
    viewport: { width: 390, height: 844 },
    deviceScaleFactor: 2,
    isMobile: true,
    hasTouch: true,
  });
  const mpage = await mobile.newPage();
  const mobileErrors = watchErrors(mpage);
  await mpage.goto(BASE + "/", { waitUntil: "networkidle", timeout: 30000 });
  await mpage.waitForSelector("#recent-list button", { timeout: 20000 });
  await mpage.locator("#recent-list button").first().click();
  await mpage.waitForFunction(() => document.querySelectorAll("#items tr").length >= 1, { timeout: 20000 });
  await mpage.waitForTimeout(300);
  await inspect(mpage, "mobile batch");
  await shot(mpage, "ux-mobile-batch.png");

  await openFirstItem(mpage);
  await inspect(mpage, "mobile viewer");
  await shot(mpage, "ux-mobile-viewer.png");
  await mpage.click("#viewer-close");
  await mpage.waitForTimeout(200);

  add("mobile: no console or network errors", mobileErrors.length === 0, mobileErrors.slice(0, 6));
  report.consoleErrors.push(...mobileErrors);
  await mobile.close();

  await browser.close();
  await writeFile(join(OUT, "ux-audit.json"), JSON.stringify(report, null, 2), "utf8");

  console.log("");
  console.log(failures === 0 ? "UX_AUDIT_OK" : `UX_AUDIT_FAIL ${failures} check(s)`);
  console.log("report " + join(OUT, "ux-audit.json"));
  process.exit(failures === 0 ? 0 : 1);
}

main().catch(async (error) => {
  console.error(error);
  try {
    await writeFile(join(OUT, "ux-audit.json"), JSON.stringify({ ...report, fatal: String(error) }, null, 2), "utf8");
  } catch {
    /* ignore */
  }
  process.exit(2);
});
