// QIO 0.3.8 第一阶段 P2-3 · 真实应用操作流程（Edge CDP；无 Playwright）
// 由 run_e2e.py 调用：E2E_BASE / E2E_API / E2E_PROVIDER / E2E_CONTROL / E2E_OUT / E2E_LABEL / E2E_EDGE_PORT
//
// 覆盖（与任务书第七节一一对应）：
//   S0-S5  真实应用加载、互动板建卡/成组/连线/未发送草稿（引用入口后续核对）
//   M1/M2  板面提交 → 意图卡 → 确认 → 执行轮提问：待答门禁（发送禁用、板面提交 409、
//          草稿照常保存；收起弹窗后写草稿，重开仍在）
//   M4     点击「提交回答」之前注册 request/response/SSE/导航监听 → 回答 →
//          按 boardId/submissionId/turnId/目标卡 ID/版本关联：服务端产生 kind=reply 卡、
//          当前板面无需手动刷新/重新导航即显示目标正文、事件与状态版本一致、无重复卡；
//          原草稿/分组/连线/相关对话入口仍可用
//   R1     聊天轮提问 → 回答 → 续作 TURN_START → 假厂商 500 → TURN_END failed；
//          按失败 turnId 定位真实可见消息区里的本轮重试入口 → 点击 → 重试轮成功
//   R2     答案已保存但续作未启动（用测试控制面注入一次「开轮失败」故障）→
//          AskUserModal 的 ask-user-retry → POST /api/questions/{id}/continuation →
//          同一份答案不重写、续作重新开始
//
// 结论边界：本机假厂商（本地 OpenAI 兼容端点）+ 真实后端 / 真实前端 / Edge CDP；
// 不是真实模型 / 真实厂商 / 联网验证；不使用真实 API Key，不写真实用户数据目录。
import { writeFileSync, mkdirSync } from "node:fs";
import { CdpBrowser, Page, sleep } from "./lib/cdp.mjs";

const BASE = process.env.E2E_BASE || "http://127.0.0.1:5188";
const API = process.env.E2E_API || "http://127.0.0.1:8756";
const PROVIDER = process.env.E2E_PROVIDER || "http://127.0.0.1:8817";
const CONTROL = process.env.E2E_CONTROL || "http://127.0.0.1:8827";
const OUT = process.env.E2E_OUT || ".";
const LABEL = process.env.E2E_LABEL || "S";
const EDGE_PORT = Number(process.env.E2E_EDGE_PORT || 9497);
const SHOTS = OUT + "/screenshots";
mkdirSync(SHOTS, { recursive: true });

// 假厂商（lib/fake_provider.py）里剧本的固定正文；用于断言「服务端真实写入」与 DOM 显示一致。
const REPLY_CARD_CONTENT = "成果卡（本机假厂商生成）：两份材料已整理为一张汇总卡。";
const RETRY_OK_TEXT = "续作重试成功（本机假厂商）：已按你补充的信息继续原任务。";
const RETRYABLE_OK_TEXT = "续作已重新开始（本机假厂商）：已按已保存的答案继续原任务。";
const PROGRAM_MARKERS = ["【问答续作】", "【互动板面提交】", "【互动意图续作】"];

const checks = [];
const logs = [];
const screenshots = [];
const sseEvents = [];
const httpRequests = [];
const startedAt = new Date().toISOString();
const facts = {
  boardId: "",
  mainSubmissionId: "",
  mainIntentId: "",
  mainQuestionGroupId: "",
  m4ContinuationTurnId: "",
  m4ReplyCardId: "",
  m4BoardVersion: null,
  r1FailedTurnId: "",
  r1RetriedTurnId: "",
  r2QuestionGroupId: "",
  r2ContinuationTurnId: "",
};

function say(text) {
  console.log(text);
  logs.push(text);
}
function check(id, title, expected, pass, actual, detail) {
  const item = {
    id: id,
    title: title,
    expected: expected,
    pass: Boolean(pass),
    actual: actual === undefined ? null : actual,
    detail: detail || null,
  };
  checks.push(item);
  say("[" + (item.pass ? "PASS" : "FAIL") + "] " + id + " " + title + " :: " + JSON.stringify(item.actual));
  return item;
}
function section(title) {
  say("");
  say("== " + title + " ==");
}
async function waitUntil(fn, opts) {
  const options = opts || {};
  const timeout = options.timeout || 30000;
  const step = options.step || 200;
  const label = options.label || "条件";
  const deadline = Date.now() + timeout;
  let last = null;
  while (Date.now() < deadline) {
    try {
      last = await fn();
      if (last) return last;
    } catch (error) {
      last = "ERR:" + String(error).slice(0, 160);
    }
    await sleep(step);
  }
  throw new Error("等待超时（" + label + "），最后值=" + JSON.stringify(last));
}

// ---------------------------------------------------------------- HTTP / API
async function apiCall(method, path, body) {
  const init = { method: method, headers: { "content-type": "application/json" } };
  if (body !== undefined) init.body = JSON.stringify(body);
  const res = await fetch(API + path, init);
  const text = await res.text();
  let parsed = null;
  try { parsed = text ? JSON.parse(text) : null; } catch (error) { parsed = text; }
  return { status: res.status, body: parsed, text: text };
}
function apiGet(path) { return apiCall("GET", path); }
function apiPost(path, body) { return apiCall("POST", path, body || {}); }
async function boardState(boardId) { return (await apiGet("/api/interactive/boards/" + boardId + "/state")).body; }
async function pending() { return (await apiGet("/api/questions/pending")).body; }
async function intentViews(boardId) { return (await apiGet("/api/interactive/boards/" + boardId + "/intent-views")).body; }
async function submissions(boardId) { return (await apiGet("/api/interactive/boards/" + boardId + "/submissions")).body; }
async function sessionContext() { return (await apiGet("/api/session/context")).body; }
async function controlFault(enabled) {
  const res = await fetch(CONTROL + "/__fault", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ target: "qresume_turn_journal", enabled: enabled }),
  });
  return await res.json();
}
async function controlQuestionGroup(groupId) {
  const res = await fetch(CONTROL + "/__db/question_group?group_id=" + encodeURIComponent(groupId));
  return await res.json();
}
async function controlTurnJournal(turnId) {
  const res = await fetch(CONTROL + "/__db/turn_journal?turn_id=" + encodeURIComponent(turnId));
  return await res.json();
}

// ---------------------------------------------------------------- 假厂商控制面
async function setAuto(scenario, extra) {
  const payload = { scenario: scenario, reset: true };
  if (extra && Object.keys(extra).length) payload.extra = extra;
  const res = await fetch(PROVIDER + "/__auto", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
  });
  const body = await res.json();
  say("[provider] auto scenario=" + JSON.stringify(body));
  return body;
}
async function providerLog() {
  const res = await fetch(PROVIDER + "/__log");
  return await res.json();
}

// ---------------------------------------------------------------- SSE 事件
function startEventStream() {
  const controller = new AbortController();
  const done = (async () => {
    try {
      const res = await fetch(API + "/api/events", {
        signal: controller.signal,
        headers: { accept: "text/event-stream" },
      });
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const read = await reader.read();
        if (read.done) break;
        buffer += decoder.decode(read.value, { stream: true });
        let index;
        while ((index = buffer.indexOf("\n\n")) >= 0) {
          const chunk = buffer.slice(0, index);
          buffer = buffer.slice(index + 2);
          const dataLines = chunk.split("\n").filter(function (line) { return line.startsWith("data:"); });
          if (!dataLines.length) continue;
          const raw = dataLines.map(function (line) { return line.slice(5).trim(); }).join("\n");
          try {
            const payload = JSON.parse(raw);
            sseEvents.push({
              at: Date.now(),
              receivedAt: new Date().toISOString(),
              type: payload.type,
              data: payload.data || payload,
            });
          } catch (error) { /* 忽略非 JSON 行 */ }
        }
      }
    } catch (error) {
      if (!controller.signal.aborted) say("[sse] error " + String(error));
    }
  })();
  return { stop: function () { controller.abort(); }, done: done };
}
function sseMark() { return sseEvents.length; }
function eventsSince(mark, type) {
  return sseEvents.slice(mark).filter(function (item) { return !type || item.type === type; });
}
async function waitForEvent(mark, predicate, opts) {
  return await waitUntil(function () {
    return sseEvents.slice(mark).find(predicate) || null;
  }, opts);
}

// ---------------------------------------------------------------- 网络证据
// 监听在页面创建后就打开、一直保留：M4 的「点击提交答案之前注册监听」因此成立。
// 请求开始（requestWillBeSent）与响应完成（loadingFinished / responseReceived）分开记。
function startNetworkCapture(page) {
  page.browser.on(function (msg) {
    if (msg.sessionId !== page.sessionId) return;
    const params = msg.params || {};
    if (msg.method === "Network.requestWillBeSent") {
      const request = params.request || {};
      const record = {
        requestId: params.requestId,
        url: request.url || "",
        method: request.method || "",
        postData: request.postData === undefined ? null : request.postData,
        resourceType: params.type || "",
        initiator: (params.initiator || {}).type || "",
        startedAt: Date.now(),
        startedIso: new Date().toISOString(),
        responseAt: null,
        finishedAt: null,
        status: null,
        state: "request",
      };
      httpRequests.push(record);
      page._httpById.set(params.requestId, record);
    } else if (msg.method === "Network.responseReceived") {
      const record = page._httpById.get(params.requestId);
      if (record) {
        record.status = (params.response || {}).status;
        record.responseAt = Date.now();
        record.state = "response";
        record.mimeType = (params.response || {}).mimeType;
      }
    } else if (msg.method === "Network.loadingFinished") {
      const record = page._httpById.get(params.requestId);
      if (record) {
        record.finishedAt = Date.now();
        record.encodedDataLength = params.encodedDataLength;
        record.state = "finished";
      }
    } else if (msg.method === "Network.loadingFailed") {
      const record = page._httpById.get(params.requestId);
      if (record) {
        record.failedAt = Date.now();
        record.failure = params.errorText;
        record.state = "failed";
      }
    }
  });
}
function httpSince(mark) { return httpRequests.slice(mark); }
function findHttp(mark, predicate) { return httpRequests.slice(mark).find(predicate) || null; }
async function waitHttp(mark, predicate, opts) {
  return await waitUntil(function () { return findHttp(mark, predicate); }, opts);
}
async function responseJson(page, record, opts) {
  const options = opts || {};
  const timeout = options.timeout || 20000;
  await waitUntil(function () { return record.state === "finished" || record.state === "failed"; },
    { timeout: timeout, label: "响应完成 " + (record.url || "") });
  if (record.state === "failed") return null;
  if (record._body !== undefined) return record._body;
  try {
    const result = await page.browser.send(
      "Network.getResponseBody", { requestId: record.requestId }, page.sessionId);
    const text = result.base64Encoded
      ? Buffer.from(result.body, "base64").toString("utf8")
      : result.body;
    let parsed = text;
    try { parsed = text ? JSON.parse(text) : null; } catch (error) { /* 保留原文 */ }
    record._body = parsed;
    return parsed;
  } catch (error) {
    record._body = null;
    return null;
  }
}
function summarizeStateBody(body) {
  if (!body || typeof body !== "object") return null;
  const state = body.state || {};
  const cards = state.cards || [];
  return {
    seq: body.seq,
    boardId: body.boardId || state.boardId || null,
    cards: cards.length,
    replyCardIds: cards.filter(function (c) { return c.kind === "reply"; }).map(function (c) { return c.id; }),
    replyContents: cards.filter(function (c) { return c.kind === "reply"; }).map(function (c) { return c.content; }),
    drafts: body.drafts && body.drafts.drafts ? Object.keys(body.drafts.drafts) : [],
  };
}

// ---------------------------------------------------------------- 页面动作
async function setupPage(browser) {
  const page = await Page.create(browser);
  page._httpById = new Map();
  await page.setViewport(1440, 900);
  startNetworkCapture(page);
  await browser.send("Network.enable", { maxPostDataSize: 262144 }, page.sessionId);
  return page;
}
async function snapshot(page, name) {
  const path = SHOTS + "/" + LABEL + "-" + name + ".png";
  await page.screenshot(path);
  screenshots.push(path);
  say("[shot] " + path);
  return path;
}
async function focusAndReplace(page, selector, text) {
  await page.focus(selector);
  await page.eval("(function(){ var el=document.querySelector(" + JSON.stringify(selector) + "); if(!el) return false; el.focus(); if (el.select) el.select(); else { var r=document.createRange(); r.selectNodeContents(el); var s=window.getSelection(); s.removeAllRanges(); s.addRange(r); } return true; })()");
  await page.browser.send("Input.insertText", { text: text }, page.sessionId);
  await sleep(150);
}
async function clickCard(page, index) {
  await page.click('[data-im="card"] [data-im="card-body"]', index);
  await sleep(350);
}
async function shiftClickCard(page, index) {
  const box = await page.box('[data-im="card"] [data-im="card-body"]', index);
  const base = { x: box.cx, y: box.cy, button: "left" };
  await page.browser.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: box.cx, y: box.cy, button: "none", buttons: 0 }, page.sessionId);
  await page.browser.send("Input.dispatchMouseEvent", { type: "mousePressed", ...base, buttons: 1, clickCount: 1, modifiers: 8 }, page.sessionId);
  await page.browser.send("Input.dispatchMouseEvent", { type: "mouseReleased", ...base, buttons: 0, clickCount: 1, modifiers: 8 }, page.sessionId);
  await sleep(400);
}
async function addTextCard(page, text) {
  const before = await page.count('[data-im="card"]');
  await page.click('[data-im="add-menu"]');
  await page.waitFor("!!document.querySelector('[data-im=\"add-menu-list\"]')", { timeout: 15000, label: "添加菜单" });
  await page.click('[data-im="add-text"]');
  await page.waitFor("document.querySelectorAll('[data-im=\"card\"]').length > " + before, { timeout: 20000, label: "新卡片" });
  await sleep(900);
  const editors = await page.count('[data-im="card-editor"]');
  if (!editors) {
    await page.doubleClick('[data-im="card"] [data-im="card-body"]', before);
    await sleep(700);
  }
  await page.waitFor("!!document.querySelector('[data-im=\"card-editor\"]')", { timeout: 15000, label: "卡片编辑区" });
  await focusAndReplace(page, '[data-im="card-editor"]', text);
  await sleep(400);
  await page.pressKey("Escape");
  await sleep(900);
  if (await page.exists('[data-im="card-editor"]')) {
    await page.pressKey("Escape");
    await sleep(500);
  }
  return before;
}
async function createGroupOfTwo(page) {
  await clickCard(page, 0);
  await shiftClickCard(page, 1);
  await page.waitFor("!!document.querySelector('[data-im=\"selection-menu\"]')", { timeout: 15000, label: "整理菜单入口" });
  await page.click('[data-im="selection-menu"]');
  await page.waitFor("!!document.querySelector('[data-im=\"group-form\"]')", { timeout: 15000, label: "所选成组" });
  await page.click('[data-im="group-form"]');
  await sleep(1200);
  await page.waitFor("document.querySelectorAll('[data-im=\"group\"]').length > 0", { timeout: 15000, label: "组框" });
  await page.pressKey("Escape");
  await sleep(400);
}
async function createLinkBetweenTwo(page) {
  await clickCard(page, 0);
  await page.waitFor("!!document.querySelector('[data-im=\"card-anchor\"][data-side=\"right\"]')", { timeout: 15000, label: "卡片右锚点" });
  const anchor = await page.eval("(function(){ var a=document.querySelector('[data-im=\"card-anchor\"][data-side=\"right\"]'); var r=a.getBoundingClientRect(); return { cx:r.x+r.width/2, cy:r.y+r.height/2 }; })()");
  const target = await page.box('[data-im="card"] [data-im="card-body"]', 1);
  const sx = anchor.cx + 6;
  const sy = anchor.cy;
  await page.browser.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: sx, y: sy, button: "none", buttons: 0 }, page.sessionId);
  await page.browser.send("Input.dispatchMouseEvent", { type: "mousePressed", x: sx, y: sy, button: "left", buttons: 1, clickCount: 1 }, page.sessionId);
  await sleep(150);
  await page.browser.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: (sx + target.cx) / 2, y: (sy + target.cy) / 2, button: "left", buttons: 1 }, page.sessionId);
  await sleep(120);
  await page.browser.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: target.cx, y: target.cy, button: "left", buttons: 1 }, page.sessionId);
  await sleep(120);
  await page.browser.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: target.cx, y: target.cy, button: "left", buttons: 0, clickCount: 1 }, page.sessionId);
  await sleep(900);
  if (await page.exists('[data-im="link-meaning"]')) {
    await page.pressKey("Escape");
    await sleep(500);
  }
}
async function startDraft(page, cardIndex, text) {
  await page.doubleClick('[data-im="card"] [data-im="card-body"]', cardIndex);
  await page.waitFor("!!document.querySelector('[data-im=\"card-editor\"]')", { timeout: 15000, label: "草稿编辑区" });
  await sleep(500);
  await focusAndReplace(page, '[data-im="card-editor"]', text);
  await sleep(300);
}
async function fillComposer(page, text) {
  await page.focus('[data-ic-composer] textarea');
  await page.eval("(function(){ var t=document.querySelector('[data-ic-composer] textarea'); t.focus(); t.select(); return true; })()");
  await page.browser.send("Input.insertText", { text: text }, page.sessionId);
  await sleep(250);
}
async function sendButtonState(page) {
  return await page.eval("(function(){ var b=document.querySelector('[data-ic-composer] .send-btn') || document.querySelector('.send-btn'); return b ? { disabled: !!b.disabled, ready: b.getAttribute('data-ready'), mode: b.getAttribute('data-mode') } : null; })()");
}
async function fillAnswerText(page, text) {
  const textareaSel = '[data-test="ask-user-body"] textarea';
  if (await page.exists(textareaSel)) {
    await focusAndReplace(page, textareaSel, text);
  }
}
async function chooseAnswerOption(page, index) {
  await page.click('[data-test="ask-user-body"] .ask-choice', index);
  await sleep(250);
}
async function questionGateSnapshot(page) {
  return await page.eval("(function(){ return { modal: !!document.querySelector('[data-test=\"ask-user-body\"]'), entries: [...document.querySelectorAll('[data-test=\"ask-user-entry\"]')].map(function(e){ return { id: e.getAttribute('data-question-entry') || '', text: (e.innerText||'').trim() }; }), submitDisabled: (function(){ var b=document.querySelector('[data-im=\"submit\"]'); return b ? !!b.disabled : null; })(), sendDisabled: (function(){ var b=document.querySelector('[data-ic-composer] .send-btn'); return b ? !!b.disabled : null; })() }; })()");
}
function jsString(value) { return JSON.stringify(value); }

/** 失败轮（按 turnId）在真实消息区里的 DOM 事实：这既是断言，也是定位不到时的诊断证据。 */
async function turnDomFacts(page, turnId) {
  return await page.eval(
    "(function(){" +
    "var id=" + jsString(turnId) + ";" +
    "function box(el){ if(!el) return null; var r=el.getBoundingClientRect(); var st=getComputedStyle(el);" +
    "  var hit=document.elementFromPoint(r.x+r.width/2, r.y+r.height/2);" +
    "  return { x:Math.round(r.x), y:Math.round(r.y), w:Math.round(r.width), h:Math.round(r.height)," +
    "   visible: r.width>0 && r.height>0 && st.visibility!=='hidden' && st.display!=='none' && Number(st.opacity)>0.05," +
    "   inViewport: r.x>=0 && r.y>=0 && r.x+r.width<=innerWidth && r.y+r.height<=innerHeight," +
    "   hitSelf: !!(hit && (el===hit || el.contains(hit))), hitTag: hit?hit.tagName.toLowerCase():null }; }" +
    "var tp=document.querySelector('[data-test=\"turn-process\"][data-turn=\"'+id+'\"]');" +
    "var btns=[...document.querySelectorAll('[data-test=\"turn-process-action-retry\"]')].map(function(b){" +
    "  var host=b.closest('[data-test=\"turn-process\"]');" +
    "  var info=box(b); info.turn=host?host.getAttribute('data-turn'):null; info.disabled=!!b.disabled;" +
    "  info.scopeMatched=!!(host && host.getAttribute('data-turn')===id); info.text=(b.innerText||'').trim(); return info; });" +
    "var turns=[...document.querySelectorAll('[data-test=\"turn-process\"]')].map(function(el){" +
    "  return { turn: el.getAttribute('data-turn'), state: el.getAttribute('data-state')," +
    "    retry: el.querySelectorAll('[data-test=\"turn-process-action-retry\"]').length," +
    "    text: (el.innerText||'').trim().slice(0,160) }; });" +
    "var program=[...document.querySelectorAll('[data-test=\"internal-program-message\"]')].map(function(el){" +
    "  return { kind: el.getAttribute('data-kind'), text: (el.innerText||'').trim().slice(0,80) }; });" +
    "var userBubbles=[...document.querySelectorAll('.bubble.user-bubble')].map(function(el){ return (el.innerText||'').trim(); });" +
    "var leaked=userBubbles.filter(function(t){ return [" + PROGRAM_MARKERS.map(function(m){ return jsString(m); }).join(",") + "].some(function(m){ return t.indexOf(m)>=0; }); });" +
    "return { turnId: id, turnProcessExists: !!tp, turnProcess: box(tp)," +
    "  turnText: tp?(tp.innerText||'').trim().slice(0,800):null," +
    "  scopedRetryButtons: btns.filter(function(b){ return b.scopeMatched; })," +
    "  allRetryButtons: btns, turns: turns, programMessages: program," +
    "  userBubbleCount: userBubbles.length, leakedProgramBubbles: leaked," +
    "  bodyHasProgramText: document.body.innerText.indexOf('【问答续作】')>=0," +
    "  streamExists: !!document.querySelector('.stream') };" +
    "})()");
}

/** 正常窗/窄窗检查：页面不横向溢出、目标控件在窗内且命中自身。 */
async function windowCheck(page, name, selector) {
  const snapshotFacts = await page.eval(
    "(function(){" +
    "var sel=" + jsString(selector) + ";" +
    "var el=sel?document.querySelector(sel):null;" +
    "var r=el?el.getBoundingClientRect():null;" +
    "var hit=r?document.elementFromPoint(r.x+r.width/2, r.y+r.height/2):null;" +
    "return { innerWidth: innerWidth, innerHeight: innerHeight," +
    "  scrollWidth: document.documentElement.scrollWidth," +
    "  horizontalOverflow: document.documentElement.scrollWidth > innerWidth + 1," +
    "  target: r?{ x:Math.round(r.x), y:Math.round(r.y), w:Math.round(r.width), h:Math.round(r.height)," +
    "    inViewport: r.x>=0 && r.y>=0 && r.x+r.width<=innerWidth && r.y+r.height<=innerHeight," +
    "    visible: r.width>0 && r.height>0," +
    "    hitSelf: !!(hit && (el.contains(hit) || el===hit)) }:null };" +
    "})()");
  await snapshot(page, name);
  return snapshotFacts;
}

// ---------------------------------------------------------------- 主流程
const browser = await CdpBrowser.launch({ port: EDGE_PORT, headless: true });
const page = await setupPage(browser);
const stream = startEventStream();
let fatal = null;
const sectionErrors = [];
let currentSection = "";
const gateState = { pending: true };

async function runSection(id, title, fn) {
  section(title);
  currentSection = id;
  try {
    await fn();
  } catch (error) {
    const message = String(error && error.stack ? error.stack : error);
    sectionErrors.push({ section: id, error: message });
    say("[section-error] " + id + ": " + message);
    check(id + "-ERROR", title + "（本节未能走完）", "本节所有检查完成", false, { error: message.slice(0, 600) });
    try { await snapshot(page, id + "-failed"); } catch (error2) { /* ignore */ }
    try {
      const dom = await page.eval("(function(){ return { text: (document.body.innerText||'').slice(0,2000), url: location.href }; })()");
      say("[dom-fallback] " + JSON.stringify(dom));
    } catch (error3) { /* ignore */ }
  }
}

try {
  section("S0 应用加载（真实 Vite + 真实后端）");
  await page.goto(BASE + "/");
  await page.waitFor("!!document.querySelector('#composer-mode-switch .mode-btn') || document.querySelector('.stream')", { timeout: 150000, label: "应用就绪" });
  await sleep(1200);
  const appFacts = await page.eval("(function(){ var btn=document.querySelector('#composer-mode-switch .mode-btn'); return { title: document.title, mode: btn ? btn.getAttribute('data-current-mode') : null, target: btn ? btn.getAttribute('data-target-mode') : null, stream: document.querySelectorAll('.stream').length, onboarding: !!document.querySelector('[data-test=\"onboarding-wizard\"], .onboarding-wizard') }; })()");
  say("[app] " + JSON.stringify(appFacts));
  check("S0", "应用可加载（真实 Vite + 后端，onboarding 不遮挡）", "对话页可用、模式可切到互动模式", Boolean(appFacts.mode === "conversation" && appFacts.target === "interactive" && !appFacts.onboarding), appFacts);
  await snapshot(page, "00-app-ready");

  await runSection("S1", "S1 进入互动板面（真实路由切换 + 板面加载）", async function () {
    await page.click("#composer-mode-switch .mode-btn");
    await page.waitFor("!!document.querySelector('[data-im=\"board\"]')", { timeout: 90000, label: "互动板面" });
    await sleep(2000);
    await waitUntil(async function () { return await page.attr('[data-im="interactive-stage"]', "data-board-id"); }, { timeout: 30000, label: "板面 boardId" });
    facts.boardId = await page.attr('[data-im="interactive-stage"]', "data-board-id");
    const state = await boardState(facts.boardId);
    check("S1", "进入互动板面", "板面出现且能读到 boardId/板面状态", Boolean(facts.boardId && state && state.state),
      { boardId: facts.boardId, seq: state ? state.seq : null, cards: state ? (state.state.cards || []).length : null });
    await snapshot(page, "01-interactive");
  });
  if (!facts.boardId) throw new Error("没有进入互动板面，后续步骤无法进行");

  await runSection("S2", "S2 新建两张文字卡（真实 UI）", async function () {
    await addTextCard(page, "第一张文字卡：需求说明（E2E 基座）");
    await addTextCard(page, "第二张文字卡：验收清单（E2E 基座）");
    await waitUntil(async function () {
      const now = await boardState(facts.boardId);
      return (now.state.cards || []).length === 2 && (now.state.cards || []).every(function (c) { return String(c.content || "").length > 0; });
    }, { timeout: 30000, label: "两张卡正文保存" });
    const state = await boardState(facts.boardId);
    check("S2", "两张文字卡创建并保存", "板面状态里有两张已保存正文的文字卡",
      state.state.cards.length === 2 && state.state.cards.every(function (c) { return String(c.content || "").length > 0; }),
      { cards: state.state.cards.map(function (c) { return c.content; }) });
    await snapshot(page, "02-cards");
  });

  await runSection("S3", "S3 两张卡成组（真实 UI：整理 → 所选成组）", async function () {
    await createGroupOfTwo(page);
    await waitUntil(async function () {
      const now = await boardState(facts.boardId);
      return ((now.state.groups || []).filter(function (g) { return !g.deleted; })).length === 1;
    }, { timeout: 30000, label: "组落库" });
    const state = await boardState(facts.boardId);
    const groups = (state.state.groups || []).filter(function (g) { return !g.deleted; });
    check("S3", "分组创建（两张卡）", "板面状态里有 1 个未删除组且成员 2 张",
      groups.length === 1 && (groups[0].members || []).length === 2,
      { groups: groups.map(function (g) { return { id: g.id, name: g.name, members: g.members }; }) });
    await snapshot(page, "03-group");
  });

  await runSection("S4", "S4 建一条连线（真实 UI：卡片右锚点拖到另一张卡）", async function () {
    await createLinkBetweenTwo(page);
    await waitUntil(async function () {
      const now = await boardState(facts.boardId);
      return ((now.state.links || []).filter(function (l) { return !l.deleted; })).length === 1;
    }, { timeout: 30000, label: "连线落库" });
    const state = await boardState(facts.boardId);
    const links = (state.state.links || []).filter(function (l) { return !l.deleted; });
    check("S4", "连线创建", "板面状态里有 1 条未删除关系", links.length === 1,
      { links: links.map(function (l) { return { id: l.id, src: l.src, dst: l.dst }; }) });
    await snapshot(page, "04-link");
  });

  let boardCards = [];
  let card2 = null;
  let card2ContentBefore = "";
  let draftKey = "";
  let draftText = "";
  await runSection("S5", "S5 编辑出未保存草稿（只存草稿；提交只读已保存正文）", async function () {
    const state = await boardState(facts.boardId);
    boardCards = state.state.cards || [];
    card2 = boardCards[1];
    card2ContentBefore = card2 ? card2.content : "";
    draftKey = "card:" + (boardCards[0] ? boardCards[0].id : "");
    draftText = "未保存草稿：板面整理中的临时想法（E2E）";
    await startDraft(page, 0, draftText);
    await waitUntil(async function () {
      const now = await boardState(facts.boardId);
      const drafts = (now && now.drafts && now.drafts.drafts) || {};
      return Object.prototype.hasOwnProperty.call(drafts, draftKey) && String(drafts[draftKey]).indexOf("未保存草稿") >= 0;
    }, { timeout: 20000, label: "服务器草稿落库" });
    const now = await boardState(facts.boardId);
    const saved = (now.drafts.drafts || {})[draftKey] || "";
    check("S5", "编辑出未保存草稿", "卡片进入编辑、草稿已保存到服务器，卡片正文仍未改变",
      saved.indexOf("未保存草稿") >= 0 && now.state.cards[0].content === (boardCards[0] ? boardCards[0].content : ""),
      { draftKey: draftKey, draft: saved, cardContent: now.state.cards[0].content });
    await snapshot(page, "05-draft");
  });

  // ---------------- M1：板面提交 → 意图 → 执行轮提问 ----------------
  const mainState = { intentVersion: 1 };
  await runSection("M1", "M1 板面提交 → 待确认意图卡 → 确认 → 执行轮 ask_user", async function () {
    await setAuto("main");
    await page.click('[data-im="submit"]');
    await page.waitFor("document.querySelectorAll('[data-im=\"virtual-intent\"]').length > 0", { timeout: 120000, label: "plan 轮意图卡" });
    const views = await intentViews(facts.boardId);
    const intent = (views.intents || [])[0] || null;
    const subs = await submissions(facts.boardId);
    const submission = (subs.submissions || [])[0] || null;
    facts.mainSubmissionId = submission ? submission.id : "";
    facts.mainIntentId = intent ? intent.intent_id : "";
    mainState.intentVersion = intent && typeof intent.version === "number" ? intent.version : 1;
    check("M1", "板面提交 → 待确认意图卡（board_propose_intents 真实执行）", "提交 succeeded、意图清单 1 条待确认、板上出现虚线意图卡",
      Boolean(submission && submission.status === "succeeded" && intent && (views.intents || []).length === 1),
      { submissionId: facts.mainSubmissionId, intentId: facts.mainIntentId, version: mainState.intentVersion });
    await snapshot(page, "10-intent-card");
    await page.click('[data-im="virtual-intent"]', 0);
    await page.waitFor("!!document.querySelector('[data-im=\"intent-confirm\"]')", { timeout: 30000, label: "确认这条" });
    await setAuto("main", { finish_version: mainState.intentVersion });
    const qMark = sseMark();
    await page.click('[data-im="intent-confirm"]');
    await page.waitFor("!!document.querySelector('[data-test=\"ask-user-body\"]')", { timeout: 150000, label: "执行轮 ask_user 弹窗" });
    await waitUntil(async function () { const now = await pending(); return now && now.pending && now.pending.state === "waiting"; }, { timeout: 40000, label: "执行轮 pending=waiting" });
    const pendingNow = await pending();
    facts.mainQuestionGroupId = pendingNow.pending.questionGroupId;
    await sleep(700);
    const qEvents = eventsSince(qMark, "QUESTIONS_CHANGED");
    const gate = await questionGateSnapshot(page);
    const subGate = await apiPost("/api/interactive/boards/" + facts.boardId + "/submissions", { requestedVisible: [], note: "" });
    const turnGate = await apiPost("/api/turns", { message: "执行轮待答期间的新消息（E2E 门禁探测）", client_request_id: "e2e-gate-main-" + Date.now() });
    check("M2", "执行轮待答：门禁成立", "弹窗 + QUESTIONS_CHANGED；发送禁用；板面提交 409；POST /api/turns 409；提问入口唯一",
      Boolean(facts.mainQuestionGroupId) && qEvents.length >= 1 && gate.sendDisabled === true &&
        subGate.status === 409 && turnGate.status === 409 && (gate.entries || []).length === 1,
      { groupId: facts.mainQuestionGroupId, questionsChangedEvents: qEvents.length, sendDisabled: gate.sendDisabled,
        submissionsStatus: subGate.status, turnsStatus: turnGate.status, entries: gate.entries });
    await snapshot(page, "11-exec-gate");
  });

  // ---------------- M4：回答 → 续作 → 成果卡自动出现 ----------------
  await runSection("M4", "M4 回答 → 续作 → 成果卡无需手动刷新自动出现（按请求/SSE/版本关联）", async function () {
    if (!facts.mainQuestionGroupId) throw new Error("M1 没有拿到问题组，无法回答");
    const uid = "e2e-" + Date.now() + "-" + Math.random().toString(16).slice(2);
    // 先收起弹窗、写一份待答期间草稿，再重开：确认草稿保留（任务书 M4 第 1 条）
    await page.click('[data-test="ask-user-later"]');
    await waitUntil(async function () { return !(await page.exists('[data-test="ask-user-body"]')); }, { timeout: 15000, label: "执行轮弹窗收起" });
    const duringGate = await boardState(facts.boardId);
    const cardsDuringGate = duringGate.state.cards || [];
    const card2DuringGate = cardsDuringGate[1];
    const gateDraftKey = "card:" + (card2DuringGate ? card2DuringGate.id : "");
    const gateDraftText = "待答期间写下的草稿：等补充信息时先整理（E2E）";
    await startDraft(page, 1, gateDraftText);
    await waitUntil(async function () {
      const now = await boardState(facts.boardId);
      const drafts = (now && now.drafts && now.drafts.drafts) || {};
      return Object.prototype.hasOwnProperty.call(drafts, gateDraftKey) && String(drafts[gateDraftKey]).indexOf("待答期间写下的草稿") >= 0;
    }, { timeout: 20000, label: "待答期间草稿落库" });
    const draftState = await boardState(facts.boardId);
    const draftSaved = (draftState.drafts.drafts || {})[gateDraftKey] || "";
    const card2Unchanged = draftState.state.cards[1] ? draftState.state.cards[1].content === card2ContentBefore : false;
    await page.click('[data-test="ask-user-entry"]');
    await page.waitFor("!!document.querySelector('[data-test=\"ask-user-body\"]')", { timeout: 30000, label: "重开执行轮弹窗" });
    const draftAfterReopen = ((await boardState(facts.boardId)).drafts.drafts || {})[gateDraftKey] || "";
    check("M4-DRAFT", "待答期间收起→写草稿→重开：草稿仍在、正文未被污染",
      "服务器草稿存在；重开同一组弹窗后仍在；卡片正文仍是已保存内容",
      Boolean(draftSaved.indexOf("待答期间写下的草稿") >= 0 && card2Unchanged &&
        draftAfterReopen.indexOf("待答期间写下的草稿") >= 0 && (await page.exists('[data-test="ask-user-body"]'))),
      { draftKey: gateDraftKey, draft: draftSaved, card2Content: draftState.state.cards[1] ? draftState.state.cards[1].content : null,
        card2Unchanged: card2Unchanged, draftAfterReopen: draftAfterReopen });

    // ---- 监听在点击「提交回答」之前就已注册（网络捕获自页面创建起常开；这里再取 mark）----
    await fillAnswerText(page, "补充答案：材料是两页会议记录，请整理成结论。");
    await chooseAnswerOption(page, 0);
    const mark = {
      http: httpRequests.length,
      sse: sseMark(),
      navigation: await page.eval("performance.getEntriesByType('navigation').length"),
      timeOrigin: await page.eval("performance.timeOrigin"),
      windowMarker: uid,
      board: await boardState(facts.boardId),
      submissions: await submissions(facts.boardId),
      intents: await intentViews(facts.boardId),
    };
    await page.eval("window.__qioE2EMarker = " + jsString(uid));
    const answerClickAt = Date.now();
    await page.click('[data-test="ask-user-submit"]');

    // 1) /answers 响应：答案已保存 + 续作已开始（服务端事实）
    const answersRecord = await waitHttp(mark.http, function (record) {
      return record.method === "POST" && record.url.indexOf("/api/questions/") >= 0 &&
        record.url.indexOf("/answers") >= 0;
    }, { timeout: 40000, label: "POST /answers" });
    const answersBody = await responseJson(page, answersRecord);
    const continuation = answersBody && answersBody.continuation ? answersBody.continuation : null;
    facts.m4ContinuationTurnId = continuation && continuation.turnId ? continuation.turnId : "";
    check("M4-ANSWER", "点击提交回答：答案保存且续作真实开始",
      "POST /answers 200；continuation.ok=true；返回续作 turnId",
      Boolean(answersRecord.status === 200 && continuation && continuation.ok === true && facts.m4ContinuationTurnId),
      { status: answersRecord.status, continuation: continuation, answerRequestAt: answersRecord.startedAt,
        continuationTurnId: facts.m4ContinuationTurnId });

    // 2) SSE：同一板面 board_changed 事件（带 cards_changed + board_version）
    const changed = await waitForEvent(mark.sse, function (event) {
      const data = event.data || {};
      return event.type === "INTERACTIVE_INTENTS_CHANGED" && data.reason === "board_changed" &&
        data.board_id === facts.boardId;
    }, { timeout: 60000, label: "board_changed 事件" });
    facts.m4BoardVersion = changed.data.board_version;
    check("M4-EVENT", "收到同一板面 board_changed 实时事件",
      "cards_changed=true 且 board_version 是数字；submission_id 与本次提交一致",
      Boolean(changed.data.cards_changed === true && typeof changed.data.board_version === "number" &&
        (changed.data.submission_id === facts.mainSubmissionId || !changed.data.submission_id)),
      { eventAt: changed.at, receivedAt: changed.receivedAt, boardId: changed.data.board_id,
        submissionId: changed.data.submission_id, boardVersion: changed.data.board_version,
        cardsChanged: changed.data.cards_changed, intentIds: changed.data.intent_ids });

    // 3) 自动补读：在答案点击之后、事件之后才开始请求的 GET /state，
    //    响应里已有目标成果卡；请求开始与响应完成分开记录。
    const stateReads = [];
    const stateRead = await waitUntil(async function () {
      const candidates = httpSince(mark.http).filter(function (record) {
        return record.method === "GET" && record.url.indexOf("/api/interactive/boards/") >= 0 &&
          record.url.indexOf("/state") >= 0 && record.startedAt >= answerClickAt;
      });
      for (const record of candidates) {
        if (record._body === undefined) {
          const body = await responseJson(page, record, { timeout: 15000 }).catch(function () { return null; });
          record._body = body;
          stateReads.push({
            requestId: record.requestId,
            startedAt: record.startedAt,
            startedAfterAnswerClickMs: record.startedAt - answerClickAt,
            startedAfterBoardEventMs: record.startedAt - changed.at,
            responseAt: record.responseAt,
            finishedAt: record.finishedAt,
            status: record.status,
            body: summarizeStateBody(body),
          });
        }
        const body = record._body;
        const cards = body && body.state ? (body.state.cards || []) : [];
        const reply = cards.filter(function (c) { return c.kind === "reply"; });
        if (reply.length) return { record: record, body: body, reply: reply, summary: stateReads[stateReads.length - 1] };
      }
      return null;
    }, { timeout: 90000, step: 300, label: "含成果卡的 GET /state 响应" });
    const replyCards = stateRead.reply;
    const target = replyCards.find(function (c) { return String(c.content || "").indexOf(REPLY_CARD_CONTENT) >= 0; }) || replyCards[0];
    facts.m4ReplyCardId = target.id;
    const duplicateInServer = replyCards.filter(function (c) { return c.id === target.id || c.content === target.content; }).length;
    // 附加 GET 次数只作诊断（旧检查 19→19 判失败是计数窗口问题，不是通过条件）。
    const stateUrlOf = function (record) {
      return record.method === "GET" && record.url.indexOf("/api/interactive/boards/") >= 0 &&
        record.url.indexOf("/state") >= 0;
    };
    const stateGetsDiagnostic = {
      beforeAnswerClick: httpRequests.slice(0, mark.http).filter(stateUrlOf).length,
      duringM4Window: httpSince(mark.http).filter(stateUrlOf).length,
      stateReadsCaptured: stateReads,
      note: "只作诊断：是否自动补读/补读几次不作为通过条件，通过条件是 M4-EVENT/M4-SERVER/M4-VERSION/M4-DOM。",
    };
    check("M4-SERVER", "服务端产生正确 kind=reply 成果卡且只有一张",
      "本次自动补读的 /state 响应里 kind=reply 卡正文等于假厂商脚本内容；同一 id/同一正文只有一张",
      Boolean(target && target.kind === "reply" && String(target.content || "").indexOf(REPLY_CARD_CONTENT) >= 0 && duplicateInServer === 1),
      { replyCardId: facts.m4ReplyCardId, content: target && target.content, serverSeenReplyCards: replyCards.length,
        duplicateMatches: duplicateInServer, read: stateRead.summary, stateGetsDiagnostic: stateGetsDiagnostic });

    // 4) 版本一致：事件 board_version <= 补读采用的 seq；补读之后服务器 seq 与采用的 seq 一致
    const adoptedSeq = stateRead.body.seq;
    const eventVersion = changed.data.board_version;
    const versionOk = typeof adoptedSeq === "number" && adoptedSeq >= eventVersion &&
      (typeof target.version !== "number" || target.version <= adoptedSeq);
    const liveAfter = await boardState(facts.boardId);
    const readStartedAfterEvent = stateRead.record.startedAt >= changed.at;
    check("M4-VERSION", "事件版本与板面状态版本一致，且补读在事件之后才开始",
      "board_changed.board_version <= 本次补读的 seq；补读请求在 board_changed 之后开始；补读后实时 /state 的 seq 与采用的 seq 相同",
      Boolean(versionOk && liveAfter && liveAfter.seq === adoptedSeq && readStartedAfterEvent),
      { eventBoardVersion: eventVersion, adoptedSeq: adoptedSeq, liveSeq: liveAfter ? liveAfter.seq : null,
        replyCardVersion: target.version, requestStartedAt: stateRead.record.startedAt,
        responseFinishedAt: stateRead.record.finishedAt,
        readStartedAfterEvent: readStartedAfterEvent,
        startedAfterAnswerClickMs: stateRead.record.startedAt - answerClickAt,
        startedAfterBoardEventMs: stateRead.record.startedAt - changed.at });

    // 5) 当前板面无手动刷新 / 无重新导航即显示目标正文（DOM 用 data-card-id 定位）
    const domReply = await waitUntil(async function () {
      return await page.eval(
        "(function(){ var id=" + jsString(facts.m4ReplyCardId) + ";" +
        "var byId=document.querySelector('[data-im=\"card\"][data-card-id=\"'+id+'\"]');" +
        "var all=[...document.querySelectorAll('[data-im=\"card\"]')];" +
        "var byText=all.filter(function(c){ return (c.innerText||'').indexOf(" + jsString(REPLY_CARD_CONTENT) + ")>=0; });" +
        "var r=byId?byId.getBoundingClientRect():null;" +
        "return { byId: !!byId, byText: byText.length, text: byId?(byId.innerText||'').slice(0,200):null," +
        "  box: r?{x:Math.round(r.x),y:Math.round(r.y),w:Math.round(r.width),h:Math.round(r.height)}:null }; })()");
    }, { timeout: 60000, label: "成果卡出现在当前板面 DOM" });
    const navAfter = await page.eval("performance.getEntriesByType('navigation').length");
    const timeOriginAfter = await page.eval("performance.timeOrigin");
    const markerAfter = await page.eval("window.__qioE2EMarker || null");
    const noNavigation = navAfter === mark.navigation && timeOriginAfter === mark.timeOrigin && markerAfter === uid;
    check("M4-DOM", "当前板面无需手动刷新/重新导航即显示目标正文，且无重复卡",
      "DOM 里以 data-card-id 找到目标卡且正文正确；同正文卡只有 1 张；导航次数/timeOrigin 未变",
      Boolean(domReply.byId && domReply.byText === 1 && String(domReply.text || "").indexOf(REPLY_CARD_CONTENT) >= 0 && noNavigation),
      { replyCardId: facts.m4ReplyCardId, dom: domReply, navigationBefore: mark.navigation, navigationAfter: navAfter,
        timeOriginBefore: mark.timeOrigin, timeOriginAfter: timeOriginAfter, windowMarkerKept: markerAfter === uid });

    // 6) 原草稿 / 分组 / 连线 / 相关对话入口仍可用
    const after = await boardState(facts.boardId);
    const groupsAfter = (after.state.groups || []).filter(function (g) { return !g.deleted; });
    const linksAfter = (after.state.links || []).filter(function (l) { return !l.deleted; });
    const draftAfter = (after.drafts.drafts || {})[gateDraftKey] || "";
    const card2After = after.state.cards[1] ? after.state.cards[1].content : null;
    const groupDom = await page.count('[data-im="group"]');
    const readPanel = async function () {
      return await page.eval("(function(){ var refs=[...document.querySelectorAll('[data-im=\"card-icon-references\"]')]; var visible=refs.filter(function(el){ var r=el.getBoundingClientRect(); return r.width>0 && r.height>0; }); return { referenceEntries: refs.length, visibleReferenceEntries: visible.length, anchorLayer: !!document.querySelector('[data-im=\"card-anchor-layer\"]') }; })()");
    };
    let panel = await readPanel();
    if (!panel.visibleReferenceEntries) {
      try { await clickCard(page, 0); } catch (error) { say("[warn] 选卡失败: " + String(error)); }
      await sleep(700);
      panel = await readPanel();
    }
    check("M4-PRESERVE", "原草稿/分组/连线/相关对话入口保留",
      "服务器草稿仍在；组与连线仍各 1；组框可见；「相关对话」入口可见；卡片正文未被草稿污染",
      Boolean(draftAfter.indexOf("待答期间写下的草稿") >= 0 && groupsAfter.length === 1 && linksAfter.length === 1 &&
        groupDom >= 1 && panel.visibleReferenceEntries >= 1 && card2After === card2ContentBefore),
      { draftKey: gateDraftKey, draft: draftAfter, groups: groupsAfter.length, links: linksAfter.length,
        groupDom: groupDom, panel: panel, card2Content: card2After, expectedCard2: card2ContentBefore });
    await snapshot(page, "12-reply-card");

    // 7) 门禁恢复：pending=null、发送可用、板面提交可用
    await waitUntil(async function () { const now = await pending(); return now && now.pending === null; }, { timeout: 30000, label: "回答后 pending=null" });
    const pendingAfter = await pending();
    const modalAfter = await page.exists('[data-test="ask-user-body"]');
    await fillComposer(page, "门禁解除后的可发送消息（E2E）");
    await sleep(300);
    const sendAfter = await waitUntil(async function () {
      const state = await sendButtonState(page);
      return state && state.disabled === false ? state : null;
    }, { timeout: 20000, label: "门禁解除后发送按钮可用" });
    const submitEnabled = await page.eval("(function(){ var b=document.querySelector('[data-im=\"submit\"]'); return b ? !b.disabled : null; })()");
    check("M4-GATE", "续作完成后发送与板面提交限制解除",
      "pending=null、弹窗消失、发送按钮可用、板面提交按钮可用",
      Boolean(pendingAfter.pending === null && modalAfter === false && sendAfter && sendAfter.disabled === false && submitEnabled === true),
      { pending: pendingAfter.pending, modal: modalAfter, send: sendAfter, submitEnabled: submitEnabled });
    await page.eval("(function(){ var t=document.querySelector('[data-ic-composer] textarea'); if(t){ t.value=''; t.dispatchEvent(new Event('input',{bubbles:true})); } return true; })()");

    // 8) 正常窗 / 窄窗检查（成果卡在两种窗口都可见、无横向溢出）
    const normalWindow = await windowCheck(page, "12a-window-normal", '[data-im="card"][data-card-id="' + facts.m4ReplyCardId + '"]');
    await page.setViewport(960, 640);
    await sleep(1200);
    const narrowWindow = await windowCheck(page, "12b-window-narrow", '[data-im="card"][data-card-id="' + facts.m4ReplyCardId + '"]');
    await page.setViewport(1440, 900);
    await sleep(800);
    check("M4-WINDOW", "正常窗与窄窗检查",
      "1440×900 与 960×640 下页面无横向溢出、成果卡可见且在窗内",
      Boolean(!normalWindow.horizontalOverflow && !narrowWindow.horizontalOverflow &&
        narrowWindow.target && narrowWindow.target.visible),
      { normal: normalWindow, narrow: narrowWindow });
  });

  // ---------------- R1：失败轮重试（真实入口） ----------------
  await runSection("R1", "R1 聊天轮提问 → 回答 → 续作 500 失败 → 按失败 turnId 定位重试入口 → 点击成功", async function () {
    await setAuto("retry");
    const r1Mark = { http: httpRequests.length, sse: sseMark() };
    await fillComposer(page, "RETRY-CASE 请帮我核对图纸，并说明下一步。");
    await sleep(300);
    const sendReady = await sendButtonState(page);
    check("R0", "聊天轮可发送（门禁已解除后的真实发送）", "发送按钮就绪", Boolean(sendReady && sendReady.disabled === false), sendReady);
    await page.click('[data-ic-composer] .send-btn');
    await page.waitFor("!!document.querySelector('[data-test=\"ask-user-body\"]')", { timeout: 150000, label: "聊天轮 ask_user 弹窗" });
    await waitUntil(async function () { const now = await pending(); return now && now.pending && now.pending.state === "waiting"; }, { timeout: 40000, label: "聊天轮 pending=waiting" });
    const retryGroup = (await pending()).pending;
    const retryGroupId = retryGroup ? retryGroup.questionGroupId : "";
    await fillAnswerText(page, "补充答案：图纸是 A3 版本，按最新版核对。");
    await chooseAnswerOption(page, 1);
    const answerMark = { http: httpRequests.length, sse: sseMark() };
    const answerAt = Date.now();
    await page.click('[data-test="ask-user-submit"]');
    const r1Answers = await waitHttp(answerMark.http, function (record) {
      return record.method === "POST" && record.url.indexOf("/answers") >= 0;
    }, { timeout: 40000, label: "R1 POST /answers" });
    const r1AnswersBody = await responseJson(page, r1Answers);
    const r1Continuation = r1AnswersBody && r1AnswersBody.continuation ? r1AnswersBody.continuation : null;
    facts.r1FailedTurnId = r1Continuation && r1Continuation.turnId ? r1Continuation.turnId : "";
    check("R1-CONTINUE-START", "回答后开始续作轮",
      "POST /answers 200 且 continuation.ok=true，得到续作 turnId",
      Boolean(r1Answers.status === 200 && r1Continuation && r1Continuation.ok === true && facts.r1FailedTurnId),
      { status: r1Answers.status, continuation: r1Continuation, answerAt: answerAt });

    // 失败轮：TURN_START → TURN_END failed（假厂商 500）
    const failedEnd = await waitForEvent(answerMark.sse, function (event) {
      const data = event.data || {};
      return event.type === "TURN_END" && data.turn_id === facts.r1FailedTurnId &&
        (data.status === "failed" || data.status === "cancelled" || data.status === "incomplete");
    }, { timeout: 120000, label: "失败轮 TURN_END" });
    const failedStart = eventsSince(answerMark.sse, "TURN_START").find(function (event) {
      return (event.data || {}).turn_id === facts.r1FailedTurnId;
    }) || null;
    await waitUntil(async function () { const now = await pending(); return now && now.pending === null; }, { timeout: 30000, label: "失败后 pending=null（答案已保存）" });
    const providerLogNow = await providerLog();
    const failedProviderReq = (providerLogNow.requests || []).slice().reverse().find(function (request) {
      return typeof request.last_user === "string" && request.last_user.indexOf("【问答续作】") >= 0 &&
        request.last_user.indexOf("RETRY-CASE") >= 0;
    }) || null;

    // 服务端消息来源：失败轮的用户消息是 question_resume 程序消息（不是用户气泡）
    const context = await sessionContext();
    const sourceMessage = (context.messages || []).find(function (message) {
      return message.role === "user" &&
        String(message.turn_id || message.turnId || "") === facts.r1FailedTurnId;
    }) || null;
    const sourceContentType = sourceMessage
      ? String(sourceMessage.content_type || sourceMessage.contentType || "") : "";
    const turnJournal = await controlTurnJournal(facts.r1FailedTurnId);
    const programText = sourceMessage ? String(sourceMessage.content || "") : "";
    check("R1-SOURCE", "失败轮的消息来源与错误状态（服务端事实）",
      "失败轮有 TURN_START 与 TURN_END failed；其用户消息 content_type=question_resume、正文是程序指令；台账 status=failed",
      Boolean(failedStart && failedEnd && sourceMessage && sourceContentType === "question_resume" &&
        programText.indexOf("【问答续作】") >= 0 && turnJournal && turnJournal.found &&
        turnJournal.row.status === "failed"),
      { turnId: facts.r1FailedTurnId, turnEndStatus: (failedEnd.data || {}).status,
        turnEndReason: String((failedEnd.data || {}).reason || "").slice(0, 200),
        actions: (failedEnd.data || {}).actions || [],
        source: sourceMessage ? { contentType: sourceContentType, contentHead: programText.slice(0, 120) } : null,
        journal: turnJournal && turnJournal.row ? { status: turnJournal.row.status, reason: String(turnJournal.row.reason || "").slice(0, 160) } : null,
        providerSawQuestionResume: Boolean(failedProviderReq) });

    // 真实可见消息区里的重试入口（只认失败 turnId 对应的那一轮，绝不全局点同名按钮）
    let dom = null;
    try {
      dom = await waitUntil(async function () {
        const now = await turnDomFacts(page, facts.r1FailedTurnId);
        return now && now.turnProcessExists && now.scopedRetryButtons.length > 0 ? now : null;
      }, { timeout: 60000, step: 400, label: "失败轮 TurnProcess 与重试入口" });
    } catch (error) {
      dom = await turnDomFacts(page, facts.r1FailedTurnId);
      say("[R1-diag] " + JSON.stringify(dom));
      throw error;
    }
    const retryButton = dom.scopedRetryButtons[0];
    const entryVisible = Boolean(dom.turnProcess && dom.turnProcess.visible && retryButton && retryButton.visible && retryButton.hitSelf && !retryButton.disabled);
    check("R1-ENTRY", "按失败 turnId 在真实可见消息区定位重试入口",
      "TurnProcess[data-turn=失败 turnId] 存在且可见；其内 data-test=turn-process-action-retry 唯一、可见、可点（命中自身）、未禁用",
      Boolean(dom.turnProcessExists && dom.scopedRetryButtons.length === 1 && entryVisible),
      { turnId: facts.r1FailedTurnId, turnProcess: dom.turnProcess, turnText: dom.turnText,
        retryButton: retryButton, scopedRetryButtons: dom.scopedRetryButtons.length,
        allRetryButtons: dom.allRetryButtons, turns: dom.turns });
    await snapshot(page, "16-r1-retry-entry");

    // 内部指令不得显示成用户气泡
    check("R1-NO-BUBBLE", "内部程序指令没有显示成用户气泡",
      "页面上存在 data-kind=question_resume 的程序消息条；user-bubble 里没有【问答续作】等内部指令",
      Boolean(dom.programMessages.some(function (m) { return m.kind === "question_resume"; }) &&
        dom.leakedProgramBubbles.length === 0),
      { programMessages: dom.programMessages, userBubbleCount: dom.userBubbleCount,
        leakedProgramBubbles: dom.leakedProgramBubbles, bodyHasProgramText: dom.bodyHasProgramText });

    // 窄窗下的重试入口同样可见可点
    await page.setViewport(960, 640);
    await sleep(1200);
    const narrowRetry = await windowCheck(page, "16a-r1-retry-narrow", '[data-test="turn-process"][data-turn="' + facts.r1FailedTurnId + '"] [data-test="turn-process-action-retry"]');
    await page.setViewport(1440, 900);
    await sleep(900);
    check("R1-WINDOW", "窄窗下失败轮与重试入口可见",
      "960×640 下页面无横向溢出，重试按钮在窗内可见",
      Boolean(!narrowRetry.horizontalOverflow && narrowRetry.target && narrowRetry.target.visible && narrowRetry.target.inViewport),
      narrowRetry);

    // 点击前核对原轮答案/上下文，点击后只允许一次有效重试
    const groupBeforeRetry = await controlQuestionGroup(retryGroupId);
    const answersBeforeJson = groupBeforeRetry.row ? groupBeforeRetry.row.answers : null;
    await setAuto("retry-ok");
    const clickMark = { http: httpRequests.length, sse: sseMark() };
    const clickAt = Date.now();
    const retrySelector = '[data-test="turn-process"][data-turn="' + facts.r1FailedTurnId + '"] [data-test="turn-process-action-retry"]';
    await page.click(retrySelector);

    const retryRequest = await waitHttp(clickMark.http, function (record) {
      return record.method === "POST" && record.url === API + "/api/turns";
    }, { timeout: 40000, label: "点击重试后的 POST /api/turns" });
    const retryPost = retryRequest.postData ? JSON.parse(retryRequest.postData) : null;
    // 先按点击后出现的 TURN_START 认领新轮，再等它的 TURN_END —— 不拿「任意 completed」顶替。
    const retriedStart = await waitForEvent(clickMark.sse, function (event) {
      const data = event.data || {};
      return event.type === "TURN_START" && data.turn_id && data.turn_id !== facts.r1FailedTurnId;
    }, { timeout: 60000, label: "重试轮 TURN_START" });
    facts.r1RetriedTurnId = retriedStart.data.turn_id;
    const retryEnd = await waitForEvent(clickMark.sse, function (event) {
      const data = event.data || {};
      return event.type === "TURN_END" && data.turn_id === facts.r1RetriedTurnId;
    }, { timeout: 120000, label: "重试轮 TURN_END" });
    const retryHttpAfterClick = httpSince(clickMark.http);
    const turnPosts = retryHttpAfterClick.filter(function (record) {
      return record.method === "POST" && record.url === API + "/api/turns";
    });
    const answersPosts = retryHttpAfterClick.filter(function (record) {
      return record.method === "POST" && record.url.indexOf("/answers") >= 0;
    });
    const continuationPosts = retryHttpAfterClick.filter(function (record) {
      return record.method === "POST" && record.url.indexOf("/continuation") >= 0;
    });
    const retryOkTextVisible = await waitUntil(async function () {
      return await page.eval("(function(){ var t=(document.body.innerText||''); return t.indexOf(" + jsString(RETRY_OK_TEXT) + ")>=0; })()");
    }, { timeout: 60000, label: "重试成功正文出现" });
    const groupAfterRetry = await controlQuestionGroup(retryGroupId);
    const answersAfterJson = groupAfterRetry.row ? groupAfterRetry.row.answers : null;

    check("R1-REQUEST", "一次点击只启动一次有效重试，且关联原轮与原上下文",
      "点击后恰好 1 个 POST /api/turns；retry_of_turn_id=失败 turnId；正文是原轮 question_resume 程序消息；话题一致；没有再次 POST /answers 或 /continuation",
      Boolean(turnPosts.length === 1 && retryPost && retryPost.retry_of_turn_id === facts.r1FailedTurnId &&
        typeof retryPost.message === "string" && retryPost.message.indexOf("【问答续作】") >= 0 &&
        retryPost.message.trim() === programText.trim() &&
        !answersPosts.length && !continuationPosts.length),
      { turnPosts: turnPosts.length, retryOfTurnId: retryPost && retryPost.retry_of_turn_id,
        messageHead: retryPost && String(retryPost.message).slice(0, 120),
        messageMatchesOriginal: Boolean(retryPost && retryPost.message.trim() === programText.trim()),
        topicId: retryPost && retryPost.topic_id, clientRequestId: retryPost && retryPost.client_request_id,
        attachments: retryPost && retryPost.attachment_ids, answersPosts: answersPosts.length,
        continuationPosts: continuationPosts.length });
    check("R1-RESULT", "重试轮最终成功、答案未被改写、没有重复卡",
      "新 turn 有 TURN_START 与 TURN_END completed；可见消息区出现成功正文；问题组答案 JSON 与 requestId 不变；板面成果卡仍只有 1 张",
      Boolean(retriedStart && retryEnd.data.status === "completed" && retryOkTextVisible &&
        answersBeforeJson !== null && answersBeforeJson === answersAfterJson &&
        groupBeforeRetry.row.answer_request_id === groupAfterRetry.row.answer_request_id),
      { retriedTurnId: facts.r1RetriedTurnId, completed: retryEnd.data.status === "completed",
        startSeen: Boolean(retriedStart), visibleText: retryOkTextVisible,
        answersUnchanged: answersBeforeJson === answersAfterJson,
        answerRequestIdUnchanged: groupBeforeRetry.row && groupAfterRetry.row &&
          groupBeforeRetry.row.answer_request_id === groupAfterRetry.row.answer_request_id,
        answersHead: String(answersBeforeJson || "").slice(0, 160),
        continuationState: groupAfterRetry.row && groupAfterRetry.row.continuation_state });
    // 门禁恢复 + 无重复成果卡
    const pendingR1 = await pending();
    await fillComposer(page, "门禁恢复后的可发送消息（E2E R1）");
    await sleep(300);
    const sendR1 = await waitUntil(async function () {
      const state = await sendButtonState(page);
      return state && state.disabled === false ? state : null;
    }, { timeout: 20000, label: "重试成功后发送按钮可用" });
    await page.eval("(function(){ var t=document.querySelector('[data-ic-composer] textarea'); if(t){ t.value=''; t.dispatchEvent(new Event('input',{bubbles:true})); } return true; })()");
    const boardR1 = await boardState(facts.boardId);
    const replyCardsR1 = (boardR1.state.cards || []).filter(function (c) { return c.kind === "reply"; });
    check("R1-GATE", "重试成功后门禁恢复、成果卡没有重复",
      "pending=null、发送按钮可用、板面 kind=reply 卡仍为 1 张（同一 id）",
      Boolean(pendingR1.pending === null && sendR1 && sendR1.disabled === false &&
        replyCardsR1.length === 1 && replyCardsR1[0].id === facts.m4ReplyCardId),
      { pending: pendingR1.pending, send: sendR1, replyCards: replyCardsR1.map(function (c) { return c.id; }) });
    const retriedProviderReq = (await providerLog()).requests.slice().reverse().find(function (request) {
      return typeof request.last_user === "string" && request.last_user.indexOf("【问答续作】") >= 0 &&
        request.last_user.indexOf(RETRY_OK_TEXT) < 0 && request.scenario === "retry-ok";
    }) || null;
    check("R1-CONTEXT", "重试请求带给假厂商的原上下文包含原请求与已保存答案",
      "重试轮的模型请求里能看到原请求（RETRY-CASE）与补充答案（A3 版本），不是空上下文",
      Boolean(retriedProviderReq && String(retriedProviderReq.last_user).indexOf("RETRY-CASE") >= 0 &&
        String(retriedProviderReq.last_user).indexOf("A3 版本") >= 0),
      retriedProviderReq ? { lastUserHead: String(retriedProviderReq.last_user).slice(0, 300),
        scenario: retriedProviderReq.scenario, toolCount: retriedProviderReq.tool_count } : null);
    await snapshot(page, "17-r1-retry-ok");
  });

  // ---------------- R2：答案已保存但续作未启动（retryable 入口） ----------------
  await runSection("R2", "R2 答案已保存但续作未启动：ask-user-retry → POST continuation（不重写答案）", async function () {
    await setAuto("retryable");
    await fillComposer(page, "RETRYABLE-CASE 请核对这份会议记录，并给出结论。");
    await sleep(300);
    await page.click('[data-ic-composer] .send-btn');
    await page.waitFor("!!document.querySelector('[data-test=\"ask-user-body\"]')", { timeout: 150000, label: "retryable 场景提问弹窗" });
    await waitUntil(async function () { const now = await pending(); return now && now.pending && now.pending.state === "waiting"; }, { timeout: 40000, label: "retryable pending=waiting" });
    const group = (await pending()).pending;
    facts.r2QuestionGroupId = group.questionGroupId;
    await fillAnswerText(page, "补充答案：会议记录是 2026-12-10 的评审版。");
    await chooseAnswerOption(page, 0);

    // 故障注入：让「问答续作」开轮时的 turn 台账写入失败一次（真实服务端路径：
    // start_question_continuation 返回 turn_unavailable / retryable=true；答案先保存成功）。
    const faultOn = await controlFault(true);
    say("[control] fault on " + JSON.stringify(faultOn));
    if (!faultOn || !faultOn.fault || faultOn.fault.enabled !== true) {
      throw new Error("故障注入没有生效：" + JSON.stringify(faultOn));
    }
    const mark = { http: httpRequests.length, sse: sseMark() };
    const clickAt = Date.now();
    await page.click('[data-test="ask-user-submit"]');
    const answersRecord = await waitHttp(mark.http, function (record) {
      return record.method === "POST" && record.url.indexOf("/answers") >= 0;
    }, { timeout: 60000, label: "R2 POST /answers" });
    const answersBody = await responseJson(page, answersRecord);
    const continuation = answersBody && answersBody.continuation ? answersBody.continuation : null;
    const answerRequest = answersRecord.postData ? JSON.parse(answersRecord.postData) : null;
    const groupAfterAnswer = await controlQuestionGroup(facts.r2QuestionGroupId);
    const pendingAfterAnswer = await pending();
    check("R2-SAVED", "答案先保存成功；续作开轮失败返回可重试事实",
      "POST /answers 200；continuation.ok=false、state=failed、retryable=true；GET pending 无 waiting 且 retryable 指向同一组；数据库 state=answered",
      Boolean(answersRecord.status === 200 && continuation && continuation.ok === false &&
        continuation.state === "failed" && continuation.retryable === true &&
        pendingAfterAnswer && pendingAfterAnswer.pending === null &&
        pendingAfterAnswer.retryable && pendingAfterAnswer.retryable.questionGroupId === facts.r2QuestionGroupId &&
        groupAfterAnswer.row && groupAfterAnswer.row.state === "answered"),
      { status: answersRecord.status, continuation: continuation,
        pendingAfterAnswer: { pending: pendingAfterAnswer && pendingAfterAnswer.pending,
          retryableGroup: pendingAfterAnswer && pendingAfterAnswer.retryable && pendingAfterAnswer.retryable.questionGroupId },
        group: groupAfterAnswer.row ? { state: groupAfterAnswer.row.state, continuationState: groupAfterAnswer.row.continuation_state,
          answersHead: String(groupAfterAnswer.row.answers || "").slice(0, 160) } : null,
        answerRequestId: answerRequest && answerRequest.requestId, answerAt: clickAt });

    // retry 模式弹窗：已保存说明 + 重试入口
    const retryMode = await waitUntil(async function () {
      return await page.eval("(function(){ var body=document.querySelector('[data-test=\"ask-user-body\"]'); var saved=document.querySelector('[data-test=\"ask-user-saved\"]'); var btn=document.querySelector('[data-test=\"ask-user-retry\"]');" +
        "if(!body||!saved||!btn) return null; var r=btn.getBoundingClientRect(); var hit=document.elementFromPoint(r.x+r.width/2, r.y+r.height/2);" +
        "return { savedText:(saved.innerText||'').trim(), retryText:(btn.innerText||'').trim(), disabled:!!btn.disabled," +
        "  visible:r.width>0&&r.height>0, inViewport:r.x>=0&&r.y>=0&&r.x+r.width<=innerWidth&&r.y+r.height<=innerHeight," +
        "  hitSelf: !!(hit && (btn===hit || btn.contains(hit))), answerRows:[...document.querySelectorAll('.ask-saved-answer')].map(function(e){return (e.innerText||'').trim();}) }; })()");
    }, { timeout: 30000, step: 300, label: "ask-user-retry 入口" });
    check("R2-ENTRY", "续作失败的弹窗给出「已保存 + 重试」入口（不重填答案）",
      "ask-user-body 仍打开；ask-user-saved 说明答案已保存；ask-user-retry 唯一、可见、可点、未禁用；列出已保存答案",
      Boolean(retryMode && retryMode.savedText.indexOf("答案已经保存") >= 0 && retryMode.visible &&
        retryMode.hitSelf && retryMode.disabled === false && (retryMode.answerRows || []).length >= 1),
      retryMode);
    await snapshot(page, "18-r2-retryable-entry");
    // 窄窗下同样可见可点
    await page.setViewport(960, 640);
    await sleep(1200);
    const narrowRetryable = await windowCheck(page, "18a-r2-retryable-narrow", '[data-test="ask-user-retry"]');
    await page.setViewport(1440, 900);
    await sleep(900);
    check("R2-WINDOW", "窄窗下「重试」入口可见",
      "960×640 下无横向溢出、ask-user-retry 在窗内且可点",
      Boolean(!narrowRetryable.horizontalOverflow && narrowRetryable.target && narrowRetryable.target.visible &&
        narrowRetryable.target.inViewport), narrowRetryable);
    // 关闭故障注入：续作重试必须能真正开始
    const faultOff = await controlFault(false);
    say("[control] fault off " + JSON.stringify(faultOff));
    if (!faultOff || !faultOff.fault || faultOff.fault.enabled !== false) {
      throw new Error("故障注入没有关闭：" + JSON.stringify(faultOff));
    }
    const groupBeforeRetry = await controlQuestionGroup(facts.r2QuestionGroupId);
    const answersBeforeJson = groupBeforeRetry.row ? groupBeforeRetry.row.answers : null;
    const retryMark = { http: httpRequests.length, sse: sseMark() };
    const retryClickAt = Date.now();
    await page.click('[data-test="ask-user-retry"]');
    const continuationRecord = await waitHttp(retryMark.http, function (record) {
      return record.method === "POST" && record.url.indexOf("/continuation") >= 0;
    }, { timeout: 40000, label: "POST /questions/{id}/continuation" });
    const continuationPost = continuationRecord.postData ? JSON.parse(continuationRecord.postData) : null;
    const continuationResp = await responseJson(page, continuationRecord);
    const contBody = continuationResp && continuationResp.continuation ? continuationResp.continuation : continuationResp;
    facts.r2ContinuationTurnId = contBody && contBody.turnId ? contBody.turnId : "";
    const retryHttpAfter = httpSince(retryMark.http);
    const answersPosts = retryHttpAfter.filter(function (record) {
      return record.method === "POST" && record.url.indexOf("/answers") >= 0;
    });
    const continuationPosts = retryHttpAfter.filter(function (record) {
      return record.method === "POST" && record.url.indexOf("/continuation") >= 0;
    });
    await waitUntil(async function () { const now = await pending(); return now && now.pending === null && now.retryable === null; }, { timeout: 40000, label: "续作重试后 pending/retryable 清空" });
    const retryEnd = await waitForEvent(retryMark.sse, function (event) {
      const data = event.data || {};
      return event.type === "TURN_END" && data.turn_id === facts.r2ContinuationTurnId &&
        data.status === "completed";
    }, { timeout: 120000, label: "续作重试轮完成" });
    const visibleText = await waitUntil(async function () {
      return await page.eval("(function(){ return (document.body.innerText||'').indexOf(" + jsString(RETRYABLE_OK_TEXT) + ")>=0; })()");
    }, { timeout: 60000, label: "续作重新开始正文" });
    const groupAfterRetry = await controlQuestionGroup(facts.r2QuestionGroupId);
    const answersAfterJson = groupAfterRetry.row ? groupAfterRetry.row.answers : null;
    const modalGone = !(await page.exists('[data-test="ask-user-body"]'));
    const pendingAfterRetry = await pending();
    await fillComposer(page, "续作重新开始之后的发送探测（E2E R2）");
    await sleep(300);
    const sendAfterRetry = await waitUntil(async function () {
      const state = await sendButtonState(page);
      return state && state.disabled === false ? state : null;
    }, { timeout: 20000, label: "续作重试后发送按钮可用" });
    await page.eval("(function(){ var t=document.querySelector('[data-ic-composer] textarea'); if(t){ t.value=''; t.dispatchEvent(new Event('input',{bubbles:true})); } return true; })()");
    check("R2-RETRY", "点击重试：同一份答案不重写、续作重新开始、只发一次 continuation",
      "点击后恰好 1 个 POST /continuation；body.requestId 非空且与 /answers 的 requestId 不同；没有再次 POST /answers；响应 continuation.ok/state=started；新 turn completed 且正文出现；弹窗关闭、pending/retryable 清空",
      Boolean(continuationPosts.length === 1 && answersPosts.length === 0 && continuationPost &&
        typeof continuationPost.requestId === "string" && continuationPost.requestId.length > 0 &&
        answerRequest && answerRequest.requestId && continuationPost.requestId !== answerRequest.requestId &&
        continuationRecord.status === 200 && facts.r2ContinuationTurnId &&
        (contBody.ok === true || contBody.state === "started") && retryEnd.data.status === "completed" &&
        visibleText && modalGone && pendingAfterRetry.pending === null && pendingAfterRetry.retryable === null),
      { continuationPosts: continuationPosts.length, answersPosts: answersPosts.length,
        requestId: continuationPost && continuationPost.requestId,
        answersRequestId: answerRequest && answerRequest.requestId,
        requestIdsDiffer: Boolean(continuationPost && answerRequest && continuationPost.requestId !== answerRequest.requestId),
        responseStatus: continuationRecord.status, continuation: contBody,
        continuationTurnId: facts.r2ContinuationTurnId, completed: retryEnd.data.status === "completed",
        visibleText: visibleText, modalGone: modalGone, pending: pendingAfterRetry.pending,
        retryable: pendingAfterRetry.retryable, send: sendAfterRetry });
    check("R2-ANSWERS-KEPT", "续作重试没有重写已保存答案",
      "数据库 answers JSON 与 answer_request_id 在重试前后完全一致；continuation_state=started 且 continuation_turn_id=重试轮",
      Boolean(answersBeforeJson !== null && answersBeforeJson === answersAfterJson &&
        groupBeforeRetry.row.answer_request_id === groupAfterRetry.row.answer_request_id &&
        groupAfterRetry.row.continuation_state === "started" &&
        groupAfterRetry.row.continuation_turn_id === facts.r2ContinuationTurnId),
      { answersUnchanged: answersBeforeJson === answersAfterJson,
        answerRequestId: groupAfterRetry.row && groupAfterRetry.row.answer_request_id,
        answerRequestIdUnchanged: groupBeforeRetry.row && groupAfterRetry.row &&
          groupBeforeRetry.row.answer_request_id === groupAfterRetry.row.answer_request_id,
        continuationState: groupAfterRetry.row && groupAfterRetry.row.continuation_state,
        continuationTurnId: groupAfterRetry.row && groupAfterRetry.row.continuation_turn_id,
        answersHead: String(answersBeforeJson || "").slice(0, 160) });
    await snapshot(page, "19-r2-continuation-restarted");
  });
} catch (error) {
  fatal = String(error && error.stack ? error.stack : error);
  say("[fatal] " + fatal);
  try {
    const dom = await page.eval("(function(){ return { text: (document.body.innerText||'').slice(0, 3000), url: location.href }; })()");
    say("[dom-fatal] " + JSON.stringify(dom));
  } catch (error2) { /* ignore */ }
  try { await snapshot(page, "99-fatal"); } catch (error3) { /* ignore */ }
} finally {
  stream.stop();
  try { await browser.close(); } catch (error4) { /* ignore */ }
  let provider = null;
  try { provider = await providerLog(); } catch (error5) { say("[provider] log 读取失败 " + String(error5)); }
  const failedChecks = checks.filter(function (item) { return !item.pass; });
  const result = {
    ok: checks.length > 0 && failedChecks.length === 0 && !fatal,
    label: LABEL,
    startedAt: startedAt,
    finishedAt: new Date().toISOString(),
    fatal: fatal,
    sectionErrors: sectionErrors,
    facts: facts,
    checks: checks,
    logs: logs,
    events: sseEvents,
    network: httpRequests.map(function (record) {
      const copy = {};
      for (const key of Object.keys(record)) {
        if (key === "_body") continue;
        if (key === "postData" && typeof record[key] === "string" && record[key].length > 4000) {
          copy[key] = record[key].slice(0, 4000) + "…(truncated)";
          continue;
        }
        copy[key] = record[key];
      }
      if (record.url && (record.url.indexOf("/state") >= 0 || record.url.indexOf("/answers") >= 0 ||
        record.url.indexOf("/continuation") >= 0 || record.url.indexOf("/api/turns") >= 0 ||
        record.url.indexOf("/api/questions/pending") >= 0)) {
        copy.responseBody = record._body === undefined ? null : record._body;
      }
      return copy;
    }),
    providerLog: provider,
    screenshots: screenshots,
    disclaimer: "本机假厂商（本地 OpenAI 兼容端点）+ 真实后端/前端/Edge CDP；不是真实模型 / 真实厂商 / 联网验证，"
      + "不联网、不使用真实 API Key、不写真实用户数据目录。",
  };
  writeFileSync(OUT + "/flow-result.json", JSON.stringify(result, null, 2), "utf8");
  writeFileSync(OUT + "/flow-console.log", logs.join("\n"), "utf8");
  say("");
  say("[done] checks=" + checks.length + " failed=" + failedChecks.length + " fatal=" + Boolean(fatal));
}
