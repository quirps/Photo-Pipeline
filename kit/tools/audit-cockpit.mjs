import { createRequire } from "node:module";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const { chromium } = require("C:/Users/Joe/Documents/Playground/MyProfessor/node_modules/playwright-core");

const OUT = join(dirname(fileURLToPath(import.meta.url)), "out");
const BASE = process.argv[2] || "http://127.0.0.1:8787";
const URL = BASE + "/review-cockpit.html";

await mkdir(OUT, { recursive: true });
const browser = await chromium.launch({ channel: "msedge", headless: true });
const report = { base: BASE, checks: [], pages: [] };

function add(name, ok, detail) {
  report.checks.push({ name, ok, detail });
  console.log((ok ? "ok   " : "FAIL ") + name + (detail === undefined ? "" : "  " + JSON.stringify(detail)));
}

async function audit(viewport, name) {
  const ctx = await browser.newContext({ viewport, acceptDownloads: true });
  const page = await ctx.newPage();
  const errors = [];
  const failed = [];
  page.on("console", (message) => { if (message.type() === "error") errors.push(message.text()); });
  page.on("pageerror", (error) => errors.push(String(error)));
  page.on("requestfailed", (request) => failed.push(request.url() + " " + (request.failure()?.errorText || "")));
  await page.goto(URL, { waitUntil: "load", timeout: 30000 });
  await page.waitForSelector("#viewer:not([hidden])", { timeout: 20000 });
  await page.waitForTimeout(900);

  const info = await page.evaluate(() => {
    const vis = (el) => el && el.checkVisibility && el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
    const interactive = [...document.querySelectorAll("button,a[href],input,select,textarea")].filter(vis);
    const small = [];
    const unnamed = [];
    for (const el of interactive) {
      const rect = el.getBoundingClientRect();
      const label = (el.getAttribute("aria-label") || el.innerText || el.value || el.title || "").trim();
      if (!label) unnamed.push(el.tagName.toLowerCase() + (el.id ? "#" + el.id : ""));
      if (rect.height > 0 && rect.height < 32) small.push({ tag: el.tagName.toLowerCase(), h: Math.round(rect.height), label: label.slice(0, 30) });
    }
    const tiny = [];
    for (const el of document.querySelectorAll("p,span,div,a,button,label,strong")) {
      const style = getComputedStyle(el);
      if (!el.childElementCount && vis(el) && style.textTransform !== "uppercase") {
        const size = parseFloat(style.fontSize);
        if (size > 0 && size < 12) tiny.push({ size, text: (el.textContent || "").trim().slice(0, 30) });
      }
    }
    return {
      overflowX: Math.max(0, document.documentElement.scrollWidth - document.documentElement.clientWidth),
      batch: document.getElementById("batch-title").textContent,
      progress: document.getElementById("progress-text").textContent,
      title: document.getElementById("item-title").textContent,
      verdict: document.getElementById("verdict-title").textContent,
      evidenceRows: document.querySelectorAll("#evidence .row").length,
      checkRows: document.querySelectorAll("#checks li").length,
      hashRows: document.querySelectorAll("#integrity .hash-line").length,
      judge: (document.getElementById("judge").innerText || "").slice(0, 140),
      items: document.querySelectorAll("#list .item").length,
      small: small.slice(0, 8),
      smallCount: small.length,
      unnamed,
      tiny: tiny.slice(0, 8),
      tinyCount: tiny.length,
      viewerHeight: Math.round(document.getElementById("viewer").getBoundingClientRect().height)
    };
  });

  await page.screenshot({ path: join(OUT, "cockpit-" + name + ".png"), fullPage: false });
  report.pages.push({ name, errors, failed, info });
  add(name + ": no console errors", errors.length === 0, errors.slice(0, 2));
  add(name + ": no failed requests", failed.length === 0, failed.slice(0, 2));
  add(name + ": no horizontal overflow", info.overflowX <= 1, info.overflowX);
  add(name + ": unnamed controls", info.unnamed.length === 0, info.unnamed.slice(0, 4));
  add(name + ": tap targets under 32", info.smallCount === 0, info.small.slice(0, 4));
  add(name + ": text under 12px", info.tinyCount <= 2, info.tiny.slice(0, 4));
  add(name + ": batch loaded", /10 frames/.test(info.batch), info.batch);
  add(name + ": frames listed", info.items === 10, info.items);
  add(name + ": verdict present", !!info.verdict, info.verdict);
  add(name + ": evidence rows", info.evidenceRows >= 4, info.evidenceRows);
    add(name + ": checks listed", info.checkRows >= 5, info.checkRows);
    add(name + ": hashes listed", info.hashRows >= 2, info.hashRows);
    const judgeReady = await page.locator("#judge-actions").isVisible();
    add(name + ": judge controls available", judgeReady);

  if (name === "desktop") {
    const first = await page.locator("#item-title").innerText();
    await page.keyboard.press("j");
    await page.waitForTimeout(300);
    const second = await page.locator("#item-title").innerText();
    add("keyboard next changes frame", first !== second, { first, second });
    await page.keyboard.press("k");
    await page.waitForTimeout(300);

    await page.locator(".item", { hasText: "IMG_0116" }).click();
    await page.waitForTimeout(600);
    const toleranceTitle = await page.locator("#verdict-title").innerText();
    const toleranceSub = await page.locator("#verdict-sub").innerText();
    add("product tolerance is explained", toleranceTitle === "Product preserved" && /max 1/.test(toleranceSub), { title: toleranceTitle, sub: toleranceSub });

    await page.locator('[data-view="diff"]').click();
    await page.waitForTimeout(200);
    const diffVisible = await page.locator("#single").isVisible();
    add("diff view shows single image", diffVisible);
    await page.locator('[data-view="compare"]').click();

    await page.locator("#blink").click();
    const blinking = await page.locator("#stage").evaluate((el) => el.classList.contains("blink-on"));
    add("blink toggles", blinking);
    await page.locator("#blink").click();

    await page.locator('[data-filter="look"]').click();
    const lookCount = await page.locator("#list .item").count();
    add("look filter shows larger edits", lookCount === 4, lookCount);
    await page.locator('[data-filter="all"]').click();

    await page.locator("#advance").click();
    await page.locator(".decisions [data-decision='approved']").click();
    await page.waitForTimeout(250);
    const stateText = await page.locator("#decision-state").innerText();
    add("approve records a decision", /approved/i.test(stateText), stateText);
    const approvedFilter = await page.locator("#n-approved").innerText();
    add("approved count updates", approvedFilter === "1", approvedFilter);
    await page.locator("#advance").click();

    await page.locator("#approve-all").click();
    const armed = await page.locator("#approve-all").innerText();
    add("bulk approve needs a second click", /Approve 6\?/.test(armed), armed);
    await page.locator("#approve-all").click();
    await page.waitForTimeout(300);
    const afterClean = await page.locator("#progress-text").innerText();
    add("bulk approve leaves flagged frames for review", /7 of 10/.test(afterClean), afterClean);

    await page.locator(".item", { hasText: "IMG_0119" }).click();
    await page.waitForTimeout(300);
    for (let step = 0; step < 3; step++) {
      await page.locator(".decisions [data-decision='approved']").click();
      await page.waitForTimeout(350);
    }
    const done = await page.locator("#progress-text").innerText();
    add("flagged frames can be reviewed to completion", /10 of 10/.test(done), done);

    if (process.env.LIVE_JUDGE === "1") {
      await page.locator("#judge-run").click();
      await page.waitForFunction(() => {
        const text = document.getElementById("judge").innerText || "";
        return !/Sending the original/.test(text) && /(pass|review|fail)/i.test(text);
      }, { timeout: 130000 }).catch(() => null);
      const judged = (await page.locator("#judge").innerText()).replace(/\s+/g, " ").trim();
      add("live second opinion returns", /Stored verdict|pass|review|fail/i.test(judged), judged.slice(0, 100));
    }

    const downloadPromise = page.waitForEvent("download", { timeout: 30000 }).catch(() => null);
    await page.locator("#export").click();
    const download = await downloadPromise;
    if (download) {
      const target = join(OUT, "report-" + download.suggestedFilename());
      await download.saveAs(target);
      add("export downloads a report", true, download.suggestedFilename());
      const saved = JSON.parse(await readFile(target, "utf8"));
      add("export carries checks for every frame", saved.items.every((item) => Array.isArray(item.checks) && item.checks.length >= 5));
      add("export carries hashes for every frame", saved.items.every((item) => item.manifest && item.manifest.hashes && item.manifest.hashes["cleaned.png"]));
      add("export carries a decision for every frame", saved.items.every((item) => item.decision && item.decision.decision));
    } else {
      add("export downloads a report", false, "no download event");
    }
  }

  await ctx.close();
}

try {
  await audit({ width: 1440, height: 900 }, "desktop");
  await audit({ width: 390, height: 844 }, "phone");
  await writeFile(join(OUT, "audit.json"), JSON.stringify(report, null, 2));
  console.log("report", join(OUT, "audit.json"));
} finally {
  await browser.close();
}
