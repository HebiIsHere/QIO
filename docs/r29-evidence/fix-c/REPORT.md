# R29 修复轮 C：改绑与移除的真实界面验收（主 Agent，2026-12-07）

隔离数据 `_r29-data`，修复代码后端 8734 + Vite 5199，真实浏览器 Chrome（Playwright）。

## 复现基线

- 改绑：`CardReferencePanel.vue` 的「改绑到其它版本」为 disabled；`interactive_refs.py` 只有详情 / detach。
- 移除：`MessageStream.vue` 的 `@detached="activeCardRef = null"` 丢弃 refId，`session.messages[*].cardRefs` 未更新，标签残留；刷新后服务端已 detached，标签才消失。
- 迟到读取：历史分页旧快照会把已移除 / 已改绑的标签带回。

## 真实操作与结果

造数：给当前话题的「讨论记录」卡造第 2 版真实归档（`arch_r29fix_c1_v2`，正文与第 1 版不同），消息有两条引用。

1. 打开「讨论记录 · 第 1 版」→ 更多 → 改绑到其它版本：列表返回 2 个真实归档（第 2 版可选、第 1 版当前禁用）。
2. 选第 2 版：面板标题立即显示「第 2 版」；消息胶囊立即变为「讨论记录（第2版） · 第 2 版」；无需刷新。
3. 打开另一条「转场三段 · 第 1 版」→ 更多 → 移除：面板关闭，消息胶囊立即消失；另一条引用仍在；无需刷新。
4. 刷新页面：只剩「讨论记录（第2版） · 第 2 版」一条引用，移除结果持久。
5. 服务端回读：`cref_d58177c7eb3f.archive_id=arch_r29fix_c1_v2 / content_version=2 / content=第2版正文`；`cref_0a811aa83727.state=detached`。

浏览器控制台错误：0。

## 截图

- `01-before-rebind.png`：两条第 1 版引用。
- `02-after-rebind.png`：改绑后第 2 版（面板 + 消息胶囊）。
- `03-before-detach.png`：移除前另一条引用。
- `04-after-detach.png`：移除后立即消失（无需刷新）。
- `05-after-reload.png`：刷新后结果持久。

## 定向自动化

- 后端：`test_r29_reference_rebind.py`（10 例）+ 既有引用用例，全部通过；覆盖同板同话题成功、跨板/跨话题/跨卡片/cleaned/已移除拒绝且原引用保留、同消息去重、事务回滚可重试、archives 列表过滤与不泄路径、API 400/404/409。
- 前端：面板 / MessageStream 同步 / 星球筛选 / 引用胶囊等 5 files / 29 tests；追加 MessageStream 相邻回归 5 files / 62 tests；`vue-tsc --noEmit` exit 0。
- 主 Agent 集成后定向：16 files / 162 tests passed（含 acceptance-i2v2 页面回归），`vue-tsc` exit 0，`check_docs` 通过。

## 未验证

- 多客户端并发改绑（现为单连接乐观 UPDATE + 409 reference_conflict）。
- 反馈里 `detail.currentVersion/cardExists` 未合并进改绑回执（面板显示正文/版本/可用性正常）。
