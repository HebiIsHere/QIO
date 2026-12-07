# -*- coding: utf-8 -*-
"""R29 独立验收：真实审批 → 转场几何采样 + 最终截图（不伪造）。"""
import json
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
SHOTS = ROOT / "docs" / "r29-evidence" / "screenshots"
OUT = ROOT / "docs" / "r29-evidence" / "browser-transition-evidence.json"
BASE = "http://127.0.0.1:5321/"
result = {"steps": [], "errors": []}


def step(name, data):
    result["steps"].append({"step": name, **data})


def main() -> int:
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True,
                                    args=["--enable-unsafe-swiftshader"])
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.on("pageerror", lambda e: result["errors"].append("pageerror:%s" % e))
        page.on("console", lambda m: result["errors"].append("console:%s" % m.text) if m.type == "error" else None)
        page.goto(BASE + "#/interactive", wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(6000)
        page.screenshot(path=str(SHOTS / "r29-03-interactive-entry.png"))
        entry_state = page.evaluate("""() => ({
          cards: [...document.querySelectorAll('[data-im="card"]')].map(e => e.getAttribute('data-card-id')),
          counts: (document.querySelector('[data-im="board-counts"]')||{}).textContent||'',
          emptyHint: document.body.innerText.includes('尚未保存过'),
          approvalEntry: [...document.querySelectorAll('button')].map(b => (b.getAttribute('aria-label')||'') + '|' + (b.textContent||'').trim()).filter(t => t.includes('待审批申请')),
          body: document.body.innerText.slice(0, 400),
        })""")
        step("interactive-entry", entry_state)

        # 打开统一审批（真实申请）
        opened = False
        try:
            btn = page.locator("button[aria-label*='待审批申请']").first
            btn.click(timeout=8000)
            opened = True
        except Exception as exc:
            result["errors"].append("approval-entry-click:%s" % exc)
        page.wait_for_timeout(1200)
        page.screenshot(path=str(SHOTS / "r29-04-interactive-topic-approval.png"))
        modal = page.evaluate("""() => ({
          dialog: document.querySelectorAll('[role="dialog"]').length,
          tests: [...document.querySelectorAll('[data-test^="topic-"]')].map(e => ({t: e.getAttribute('data-test'), text: (e.textContent||'').trim().slice(0,40)})),
          text: (document.querySelector('[role="dialog"]')||document.body).innerText.slice(0, 900),
        })""") if opened else {"dialog": 0}
        step("approval-modal", modal)

        # 安装逐帧采样器（真实 getComputedStyle，不是 class 断言）
        page.evaluate("""() => {
          window.__r29samples = [];
          const t0 = performance.now();
          const pick = (sel) => {
            const el = document.querySelector(sel);
            if (!el) return null;
            const cs = getComputedStyle(el);
            return { transform: cs.transform, opacity: cs.opacity, borderRadius: cs.borderRadius };
          };
          const tick = () => {
            const now = performance.now() - t0;
            window.__r29samples.push({
              t: Math.round(now),
              overlay: !!document.querySelector('[data-im="board-topic-transition"]'),
              stagePhase: (document.querySelector('[data-im="interactive-stage"]')||{getAttribute:()=>null}).getAttribute('data-switch-phase'),
              statusPhase: (document.querySelector('[data-im="board-switch-status"]')||{getAttribute:()=>null}).getAttribute('data-switch-phase'),
              crop: pick('.btt > .btt-board-crop'),
              target: pick('.btt > .btt-target'),
              marker: pick('.btt > .btt-marker'),
              planet: pick('.btt > .btt-planet'),
              statusText: (document.querySelector('[data-im="board-switch-status"]')||{}).innerText || '',
            });
            if (now < 6500) requestAnimationFrame(tick);
          };
          requestAnimationFrame(tick);
        }""")

        # 真实点击「转到并回答」
        approved = False
        try:
            page.locator('[data-test="topic-approve"]').click(timeout=8000)
            approved = True
        except Exception as exc:
            result["errors"].append("approve-click:%s" % exc)
        step("approve-clicked", {"approved": approved})

        # 转场中抓图（时间点来自真实采样）
        for label, wait_ms in (("150ms", 150), ("600ms", 450), ("1200ms", 600),
                                ("1900ms", 700), ("2500ms", 600), ("3200ms", 700)):
            page.wait_for_timeout(wait_ms)
            page.screenshot(path=str(SHOTS / ("r29-05-transition-%s.png" % label)))
        page.wait_for_timeout(3000)
        page.screenshot(path=str(SHOTS / "r29-06-interactive-after-switch.png"))
        samples = page.evaluate("() => window.__r29samples || []")
        after = page.evaluate("""() => ({
          cards: [...document.querySelectorAll('[data-im="card"]')].map(e => e.getAttribute('data-card-id')),
          counts: (document.querySelector('[data-im="board-counts"]')||{}).textContent||'',
          overlayCount: document.querySelectorAll('[data-im="board-topic-transition"]').length,
          topicTitle: (document.querySelector('[data-test="topic-title"]')||{}).textContent||'',
          body: document.body.innerText.slice(0, 600),
        })""")
        step("transition-samples", {"count": len(samples), "samples": samples})
        step("after-switch", after)

        # 重放 / 刷新：不应再次播放动画，也不应把板面退回旧板
        page.reload(wait_until="domcontentloaded")
        page.wait_for_timeout(6000)
        replay = page.evaluate("""() => ({
          overlayCount: document.querySelectorAll('[data-im="board-topic-transition"]').length,
          cards: [...document.querySelectorAll('[data-im="card"]')].map(e => e.getAttribute('data-card-id')),
          counts: (document.querySelector('[data-im="board-counts"]')||{}).textContent||'',
          emptyHint: document.body.innerText.includes('尚未保存过'),
        })""")
        step("reload-replay", replay)
        page.screenshot(path=str(SHOTS / "r29-07-interactive-after-reload.png"))

        # 窄窗
        page.set_viewport_size({"width": 900, "height": 620})
        page.wait_for_timeout(1500)
        page.screenshot(path=str(SHOTS / "r29-08-narrow-900x620.png"))

        # 暗色（真实 localStorage 偏好 + data-theme 落地）
        page.evaluate("() => { localStorage.setItem('qio-theme','dark'); document.documentElement.dataset.theme='dark'; }")
        page.wait_for_timeout(1200)
        theme = page.evaluate("() => ({ theme: document.documentElement.getAttribute('data-theme'), bg: getComputedStyle(document.body).backgroundColor })")
        step("dark-theme", theme)
        page.screenshot(path=str(SHOTS / "r29-09-dark-interactive.png"))
        page.goto(BASE, wait_until="domcontentloaded")
        page.wait_for_timeout(5000)
        page.screenshot(path=str(SHOTS / "r29-10-dark-conversation.png"))
        browser.close()
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"steps": [s["step"] for s in result["steps"]], "errors": result["errors"],
                      "out": str(OUT)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())