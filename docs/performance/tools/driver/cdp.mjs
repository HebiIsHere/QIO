/**
 * Minimal CDP client for the QIO canvas harness (Node 24, native WebSocket).
 * No external dependencies.
 */
import { spawn } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

export class CDPConnection {
  constructor(wsUrl) {
    this.wsUrl = wsUrl;
    this.ws = null;
    this.nextId = 1;
    this.pending = new Map();
    this.listeners = new Map();
    this.closed = false;
  }

  async connect(timeoutMs = 15000) {
    const started = Date.now();
    while (true) {
      try {
        this.ws = new WebSocket(this.wsUrl);
        await new Promise((resolve, reject) => {
          const timer = setTimeout(() => reject(new Error("ws open timeout")), Math.max(1000, timeoutMs - (Date.now() - started)));
          this.ws.addEventListener("open", () => {
            clearTimeout(timer);
            resolve();
          }, { once: true });
          this.ws.addEventListener("error", (event) => {
            clearTimeout(timer);
            reject(new Error("ws error: " + (event?.message || "unknown")));
          }, { once: true });
        });
        break;
      } catch (err) {
        if (Date.now() - started > timeoutMs) throw err;
        await delay(200);
      }
    }
    this.ws.addEventListener("message", (event) => this.onMessage(event.data));
    this.ws.addEventListener("close", () => {
      this.closed = true;
      for (const [, item] of this.pending) item.reject(new Error("CDP connection closed"));
      this.pending.clear();
    });
    return this;
  }

  onMessage(raw) {
    const text = typeof raw === "string" ? raw : Buffer.from(raw).toString("utf8");
    let message;
    try {
      message = JSON.parse(text);
    } catch {
      return;
    }
    if (message.id && this.pending.has(message.id)) {
      const item = this.pending.get(message.id);
      this.pending.delete(message.id);
      if (message.error) item.reject(new Error(message.error.message || JSON.stringify(message.error)));
      else item.resolve(message.result);
      return;
    }
    if (message.method) {
      const handlers = this.listeners.get(message.method);
      if (handlers) for (const handler of handlers) handler(message.params);
    }
  }

  send(method, params = {}, timeoutMs = 120000) {
    if (this.closed) return Promise.reject(new Error("CDP connection closed"));
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      const timer = setTimeout(() => {
        if (this.pending.has(id)) {
          this.pending.delete(id);
          reject(new Error("CDP timeout: " + method));
        }
      }, timeoutMs);
      const settle = (fn) => (value) => {
        clearTimeout(timer);
        fn(value);
      };
      this.pending.set(id, { resolve: settle(resolve), reject: settle(reject) });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  on(method, handler) {
    if (!this.listeners.has(method)) this.listeners.set(method, []);
    this.listeners.get(method).push(handler);
    return () => {
      const list = this.listeners.get(method) || [];
      const index = list.indexOf(handler);
      if (index >= 0) list.splice(index, 1);
    };
  }

  close() {
    try {
      this.ws?.close();
    } catch {
      /* ignore */
    }
  }
}

export async function launchEdge({ edgePath, port, profileDir, headless = true, extraArgs = [] }) {
  const args = [
    "--remote-debugging-port=" + port,
    "--user-data-dir=" + profileDir,
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-extensions",
    "--disable-background-networking",
    "--disable-sync",
    "--disable-default-apps",
    "--disable-component-update",
    "--disable-features=Translate,BackForwardCache,AcceptCHFrame,MediaRouter,OptimizationHints,CalculateNativeWinOcclusion",
    "--force-device-scale-factor=1",
    "--window-size=1600,900",
    "--hide-scrollbars",
    "--mute-audio",
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
    "--disable-backgrounding-occluded-windows",
    "--disable-ipc-flooding-protection",
    ...(headless ? ["--headless=new"] : []),
    ...extraArgs,
    "about:blank",
  ];
  const child = spawn(edgePath, args, { stdio: ["ignore", "ignore", "pipe"] });
  let stderr = "";
  child.stderr.on("data", (chunk) => {
    stderr += chunk.toString();
    if (stderr.length > 20000) stderr = stderr.slice(-20000);
  });
  const endpoint = "http://127.0.0.1:" + port + "/json/version";
  const started = Date.now();
  while (true) {
    try {
      const resp = await fetch(endpoint);
      if (resp.ok) {
        const info = await resp.json();
        return { child, info, stderr: () => stderr };
      }
    } catch {
      /* not up yet */
    }
    if (Date.now() - started > 30000) {
      child.kill();
      throw new Error("Edge did not expose CDP in time. stderr=" + stderr.slice(-2000));
    }
    await delay(200);
  }
}

export async function newPageTarget(port, url = "about:blank") {
  const resp = await fetch("http://127.0.0.1:" + port + "/json/new?" + encodeURIComponent(url), { method: "PUT" });
  if (!resp.ok) throw new Error("cannot create page target: " + resp.status);
  return resp.json();
}

export async function closePageTarget(port, targetId) {
  try {
    await fetch("http://127.0.0.1:" + port + "/json/close/" + targetId);
  } catch {
    /* ignore */
  }
}

export function killEdge(child) {
  if (!child) return;
  try {
    child.kill();
  } catch {
    /* ignore */
  }
}
