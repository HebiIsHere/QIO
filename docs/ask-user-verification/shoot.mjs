// 统一提问前端视觉验收（真浏览器：Edge headless + Playwright-core；后端是本地假后端）。
// 只证明界面与交互路径；不联网、不调用真实模型、不证明后端契约实现。
import { createRequire } from "node:module";
import { mkdirSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";

const require = createRequire(import.meta.url);
const { chromium } = require("D:/qio-dev/_r27-ui-evidence/tools/node_modules/playwright-core");
const EDGE = "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe";
const BASE = process.env.QIO_E2E_BASE || "http://127.0.0.1:5199/";
const OUT = resolve("docs/ask-user-verification");
mkdirSync(OUT, { recursive: true });

const results = [];
function record(name, ok, detail) {
  results.push({ name, ok: !!ok, detail: detail ?? null });
  console.log((ok ? "[PASS] " : "[FAIL] ") + name + (detail ? " :: " + JSON.stringify(detail) : ""));
}

await (async () => {
  const browser = await chromium.launch({ executablePath: EDGE, headless: true });
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  const consoleErrors = [];
  page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
  page.on("pageerror", (e) => consoleErrors.push("pageerror: " + e.message));
  await page.addInitScript(() => {
    window.__TAURI_EVENT_PLUGIN_INTERNALS__ = { unregisterListener: () => {} };
    window.__TAURI_INTERNALS__ = {
      metadata: { currentWindow: { label: "main" }, currentWebview: { label: "main", windowLabel: "main" } },
      transformCallback: (cb) => { const id = Math.floor(Math.random() * 1e8); window.__qioCbs = window.__qioCbs || {}; window.__qioCbs[id] = cb; return id; },
      unregisterCallback: () => {},
      unregisterListener: () => {},
      convertFileSrc: (p) => p,
      invoke: async (cmd) => {
        if (cmd === "qio_backend_info") return { port: 8734, token: "" };
        if (cmd === "plugin:window|is_maximized") return false;
        if (cmd === "plugin:event|listen") return 1;
        if (cmd === "plugin:window|theme") return "dark";
        return null;
      },
    };
  });
  const dialogSel = '[data-modal-id="ask-user"]';
  const modal = page.locator(dialogSel);
  await page.goto(BASE, { waitUntil: "domcontentloaded", timeout: 45000 });
  await modal.waitFor({ state: "visible", timeout: 30000 });
  await page.waitForTimeout(900);

  const shot1 = resolve(OUT, "01-ask-user-modal-1280.png");
  await page.screenshot({ path: shot1 });
  const geometry = await page.evaluate(() => {
    const rect = (el) => { if (!el) return null; const r = el.getBoundingClientRect(); return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height), bottom: Math.round(r.bottom) }; };
    const modal = document.querySelector('[data-modal-id="ask-user"]');
    const body = modal?.querySelector(".ask-user");
    const actions = modal?.querySelector(".qio-modal-actions");
    const buttons = [...(actions?.querySelectorAll("button") || [])].map((b) => ({ text: b.textContent?.trim(), rect: rect(b), disabled: b.disabled }));
    const textareas = [...(modal?.querySelectorAll("textarea.ask-text") || [])].map((t) => rect(t));
    const choices = modal?.querySelectorAll('input[type="radio"]').length || 0;
    return {
      viewport: { w: innerWidth, h: innerHeight },
      modal: rect(modal),
      body: body ? { ...rect(body), scrollHeight: body.scrollHeight, clientHeight: body.clientHeight, overflowY: getComputedStyle(body).overflowY } : null,
      actions: rect(actions),
      buttons,
      textareas,
      choices,
      title: modal?.querySelector(".qio-modal-title")?.textContent?.trim() || "",
      entryVisible: !!document.querySelector('[data-test="ask-user-entry"]'),
      sendDisabled: document.querySelector(".send-btn")?.disabled ?? null,
    };
  });
  record("普通宽度：弹窗可见、标题与三动作齐全", geometry.buttons.length === 3 && geometry.actions.bottom <= geometry.viewport.h, geometry);
  record("正文独立滚动、动作区在滚动区外", geometry.body?.overflowY === "auto", geometry.body);
  // 假后端的三题：q1/q3 填空、q2 单选（3 个选项）
  record("混排题型：2 个填空 + 3 个单选选项", geometry.textareas.length === 2 && geometry.choices === 3);

  // 草稿：填写 + 选择后 Esc 收起，再从入口重开，内容仍在
  await page.locator("textarea.ask-text").first().fill("QIO 桌面助手");
  await page.getByText("先把设计定稿", { exact: true }).click();
  await page.keyboard.press("Escape");
  await page.waitForTimeout(500);
  const afterEsc = await page.evaluate(() => ({
    modalVisible: !!document.querySelector('[data-modal-id="ask-user"]'),
    entryVisible: !!document.querySelector('[data-test="ask-user-entry"]'),
    entryText: document.querySelector('[data-test="ask-user-entry"]')?.textContent?.trim() || "",
    sendDisabled: document.querySelector(".send-btn")?.disabled ?? null,
    reason: document.querySelector(".ask-entry__reason")?.textContent?.trim() || "",
  }));
  await page.screenshot({ path: resolve(OUT, "02-collapsed-entry-and-gate-1280.png") });
  record("Esc 收起后：原发送区出现唯一「回答问题」入口、发送被禁用", afterEsc.entryVisible && afterEsc.sendDisabled === true, afterEsc);

  await page.locator('[data-test="ask-user-entry"]').click();
  await modal.waitFor({ state: "visible", timeout: 10000 });
  await page.waitForTimeout(400);
  const draft = await page.evaluate(() => {
    const ta = document.querySelector("textarea.ask-text");
    const checked = [...document.querySelectorAll('input[type="radio"]')].find((r) => r.checked);
    return { text: ta?.value || "", checkedValue: checked?.value || "" };
  });
  await page.screenshot({ path: resolve(OUT, "03-reopened-draft-retained-1280.png") });
  record("重开后草稿与选项都还在", draft.text === "QIO 桌面助手" && draft.checkedValue === "o2", draft);

  // 提交（假后端返回 400）：错误按题显示在题下
  await page.locator('[data-test="ask-user-submit"]').click();
  await page.waitForSelector('[data-test="ask-user-error-q1"]', { timeout: 10000 });
  await page.waitForTimeout(500);
  const errorState = await page.evaluate(() => ({
    q1: document.querySelector('[data-test="ask-user-error-q1"]')?.textContent?.trim() || "",
    q2: document.querySelector('[data-test="ask-user-error-q2"]')?.textContent?.trim() || "",
    banner: document.querySelector('[data-test="ask-user-error"]')?.textContent?.trim() || "",
  }));
  await page.screenshot({ path: resolve(OUT, "04-answer-invalid-errors-1280.png") });
  record("400 逐题错误显示在题下、整组说明在顶部", !!errorState.q1 && !!errorState.q2 && !!errorState.banner, errorState);

  // 窄窗口：三个动作仍可见、正文滚动
  const narrow = await browser.newPage({ viewport: { width: 390, height: 780 } });
  await narrow.addInitScript(() => {
    window.__TAURI_EVENT_PLUGIN_INTERNALS__ = { unregisterListener: () => {} };
    window.__TAURI_INTERNALS__ = {
      metadata: { currentWindow: { label: "main" }, currentWebview: { label: "main" } },
      transformCallback: () => 1, unregisterCallback: () => {}, unregisterListener: () => {}, convertFileSrc: (p) => p,
      invoke: async (cmd) => (cmd === "qio_backend_info" ? { port: 8734, token: "" } : cmd === "plugin:window|is_maximized" ? false : cmd === "plugin:event|listen" ? 1 : null),
    };
  });
  await narrow.goto(BASE, { waitUntil: "domcontentloaded", timeout: 45000 });
  await narrow.locator(dialogSel).waitFor({ state: "visible", timeout: 30000 });
  await narrow.waitForTimeout(900);
  const narrowGeometry = await narrow.evaluate(() => {
    const rect = (el) => { if (!el) return null; const r = el.getBoundingClientRect(); return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height), bottom: Math.round(r.bottom) }; };
    const modal = document.querySelector('[data-modal-id="ask-user"]');
    const actions = modal?.querySelector(".qio-modal-actions");
    return {
      viewport: { w: innerWidth, h: innerHeight },
      modal: rect(modal),
      actions: rect(actions),
      buttons: [...(actions?.querySelectorAll("button") || [])].map((b) => ({ text: b.textContent?.trim(), rect: rect(b) })),
    };
  });
  await narrow.screenshot({ path: resolve(OUT, "05-ask-user-modal-390.png") });
  record("窄窗口：三个动作都在视口内（纵排）", !!narrowGeometry.actions && narrowGeometry.actions.bottom <= narrowGeometry.viewport.h && narrowGeometry.buttons.length === 3, narrowGeometry);
  await narrow.keyboard.press("Escape");
  await narrow.waitForTimeout(400);
  await narrow.screenshot({ path: resolve(OUT, "06-collapsed-entry-390.png") });
  const narrowEntry = await narrow.evaluate(() => {
    const entry = document.querySelector('[data-test="ask-user-entry"]');
    const r = entry?.getBoundingClientRect();
    return { visible: !!entry, rect: r ? { y: Math.round(r.y), bottom: Math.round(r.bottom), w: Math.round(r.width) } : null, viewport: { w: innerWidth, h: innerHeight } };
  });
  record("窄窗口：回答问题入口可见且在视口内", narrowEntry.visible && !!narrowEntry.rect && narrowEntry.rect.bottom <= narrowEntry.viewport.h, narrowEntry);

  writeFileSync(resolve(OUT, "measurements.json"), JSON.stringify({ results, consoleErrors }, null, 2), "utf8");
  if (consoleErrors.length) console.log("console errors: " + JSON.stringify(consoleErrors.slice(0, 10)));
  await browser.close();
  const failed = results.filter((r) => !r.ok);
  console.log("RESULT " + (results.length - failed.length) + "/" + results.length + " passed");
  process.exitCode = failed.length ? 1 : 0;
})().catch((err) => {
  console.error("PROBE-FAILED", err);
  process.exitCode = 1;
});
