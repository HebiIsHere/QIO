// 统一提问前端视觉验收用的**假后端**（不联网、不调用真实模型）。
// 只回答启动握手与待答问题读取所需的最小形状；其余请求记录后返回空对象。
// 用法：node fake-backend.mjs [port]
import http from "node:http";

const PORT = Number(process.argv[2] || process.env.PORT || 8734);

const PENDING = {
  questionGroupId: "qgrp_verify_1",
  turnId: "turn_verify_1",
  topicId: "topic_verify",
  mode: "normal",
  delivery: "chat",
  boardId: "",
  submissionId: "",
  intro: "为了继续处理这条请求，还需要确认两件事。",
  questions: [
    {
      questionId: "q1",
      kind: "text",
      prompt: "这个项目叫什么名字？",
      placeholder: "例如：QIO 桌面助手",
    },
    {
      questionId: "q2",
      kind: "choice",
      prompt: "希望先按哪种节奏推进？",
      options: [
        { optionId: "o1", label: "先做最小可用版本" },
        { optionId: "o2", label: "先把设计定稿" },
        { optionId: "o3", label: "先补测试与验收" },
      ],
    },
    {
      questionId: "q3",
      kind: "text",
      prompt: "还有什么必须满足的限制？（可留空）",
      placeholder: "例如：只能在本机运行",
    },
  ],
  answers: [],
  state: "waiting",
  continuation: { state: "none", turnId: "", code: "", reason: "" },
  canRetryContinuation: false,
  createdAt: "2026-12-12T06:00:00Z",
  updatedAt: "2026-12-12T06:00:00Z",
  answeredAt: "",
  declinedAt: "",
};

const RUNTIME_STATE = {
  instance_id: "inst_verify",
  revision: 1,
  anchor: null,
  turn_queue: { instance_id: "inst_verify", revision: 1, running: null, queued: [], cancelled: [] },
  approvals: [],
  tasks: [],
  tools: [],
  narratives: [],
  turn_facts: [],
  interrupted_approvals: [],
  interrupted_turns: [],
  orphaned_turns: [],
};

const ROUTES = {
  "/api/health": { ok: true },
  "/api/instance": { instance_id: "inst_verify", pid: process.pid, auth_required: false, version: "0.3.8-verify" },
  "/api/questions/pending": { ok: true, pending: PENDING, retryable: null, revision: 1 },
  "/api/runtime/state": RUNTIME_STATE,
  "/api/approvals/pending": { approvals: [] },
  "/api/approvals/history": { history: [], approvals: [], ok: true },
  "/api/recovery/records": { records: [], total: 0, shown: 0, truncated: false },
  "/api/session/context": {
    topic_id: "topic_verify",
    topic_name: "统一提问视觉验收",
    anchor_fragment: null,
    messages: [],
  },
  "/api/settings/ui": { typewriter_cps: 50, close_behavior: "ask" },
  "/api/security/mode": { mode: "balanced", label: "平衡模式", legacy_value: "default" },
  "/api/onboarding/status": {
    done: true,
    has_credential: true,
    has_name: true,
    wizard_seen: true,
    welcome_version: "0.3.8",
    app_version: "0.3.8",
    show_wizard: false,
    hint_dismissed: true,
  },
  "/api/tasks": { items: [], nextCursor: null, total: 0 },
  "/api/interactive/boards": { boards: [] },
};

const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "*",
  "Access-Control-Allow-Methods": "*",
};

function json(res, body, status = 200) {
  const text = JSON.stringify(body);
  res.writeHead(status, {
    ...CORS,
    "Content-Type": "application/json; charset=utf-8",
    "Content-Length": Buffer.byteLength(text),
  });
  res.end(text);
}

const server = http.createServer((req, res) => {
  const url = new URL(req.url || "/", "http://127.0.0.1");
  const path = url.pathname;
  console.log(req.method + " " + path + (req.method === "OPTIONS" ? " (preflight)" : ""));
  if (req.method === "OPTIONS") {
    res.writeHead(204, CORS);
    res.end();
    return;
  }
  // 提交答案：故意返回逐题校验失败，用于视觉验收「错误按题显示」。
  if (req.method === "POST" && path.endsWith("/answers")) {
    json(
      res,
      {
        detail: {
          error: "answer_invalid",
          message: "有答案没有通过校验，请按题下的提示修改后重新提交。",
          state: "waiting",
          errors: [
            { questionId: "q1", code: "answer_empty", message: "这一题需要填写" },
            { questionId: "q2", code: "answer_option_required", message: "请选择一个选项" },
          ],
        },
      },
      400,
    );
    return;
  }
  if (path === "/api/events") {
    res.writeHead(200, {
      ...CORS,
      "Content-Type": "text/event-stream",
      "Cache-Control": "no-cache",
      Connection: "keep-alive",
    });
    res.write(": connected\n\n");
    const timer = setInterval(() => res.write(": keep-alive\n\n"), 15000);
    req.on("close", () => clearInterval(timer));
    return;
  }
  const body = Object.prototype.hasOwnProperty.call(ROUTES, path) ? ROUTES[path] : {};
  json(res, body);
});

server.listen(PORT, "127.0.0.1", () => {
  console.log("fake backend on http://127.0.0.1:" + PORT);
});
