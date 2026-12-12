# 统一提问前端 · 视觉验收（2026-12-12）

## 边界（如实）

- 后端是本地**假后端**（`fake-backend.mjs`）：只提供 `/api/health`、`/api/questions/pending`
  与启动所需的最小空状态；提交答案固定返回 400 逐题错误，用来验证错误展示。
- 浏览器是系统 Edge（headless）+ Playwright-core（仓库既有验证脚本的同一套运行时）。
- 本目录只证明**前端界面与交互路径**；不证明真实模型、真实后端实现或发布构建。

## 复现

```powershell
# 1) 假后端（默认 8734，需与前端 Tauri 桩返回的端口一致）
node docs/ask-user-verification/fake-backend.mjs 8734
# 2) Vite（另一个终端）
cd frontend; npx vite --port 5199 --strictPort --host 127.0.0.1
# 3) 截图与断言（回到仓库根）
node docs/ask-user-verification/shoot.mjs
```

结果：8/8 通过；`measurements.json` 记录每次截图时的几何与结论。
唯一 console error 是脚本故意触发的 400（校验失败场景），不是页面异常。

## 截图

| 文件 | 内容 |
| --- | --- |
| `01-ask-user-modal-1280.png` | 普通宽度（1280×800）：标题居中、混排题型、三动作固定可见 |
| `02-collapsed-entry-and-gate-1280.png` | Esc 收起后：发送禁用 + 输入区唯一「回答问题」入口（带原因） |
| `03-reopened-draft-retained-1280.png` | 从入口重开：草稿与已选项都还在 |
| `04-answer-invalid-errors-1280.png` | 400：整组错误在顶部、逐题错误在题下 |
| `05-ask-user-modal-390.png` | 窄窗口（390×780）：标题单行、三动作纵排且都在视口内 |
| `06-collapsed-entry-390.png` | 窄窗口收起后：入口仍可见可点 |

## 关键几何（measurements.json）

- 1280 宽：面板 560×527，正文滚动区 518×385（`overflow-y:auto`），动作区 420×36 在滚动区外。
- 390 宽：面板 286×631，动作区 168 高（三个 36px 按钮纵排），底边 689 < 视口 780。
