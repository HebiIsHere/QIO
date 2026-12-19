# QIO 0.3.8 Phase 4A1 最终修复轮（R6–R7）说明

日期：2026-12-19（Asia/Shanghai）。分支：`perf/qio-038-phase4a1`。开工远端 HEAD：`7ca389f0506fe84f60d8b94fe630a7404df64c25`。本轮只修复 R6、R7，最终提交 H 见推送后 `git log` 与最终答复。

## 1. 修复范围

| 项 | 根因 | 修复 | 关键文件 |
| --- | --- | --- | --- |
| R6 | 资源池完整读取/verify 未绑定请求创建时的连接代次与访问范围；`resp.text().catch(() => "")` 吞掉取消异常；`beginRequest`/`beginVerification` 在 `scopeReset` 后无条件接受迟到终态，旧 401/403/404/409 会再次 reset、写 blocked、撤销新租约/缓存并广播 | 服务层绑定连接代次/不透明范围、响应及正文读取完成后复核有效性；取消异常向上传播；仅自身触发的有效 401/403 拒绝被池接受为终态，其它迟到错误按失效丢弃；保留正常授权拒绝阻塞与显式重试恢复 | `frontend/src/services/backend.ts`、`frontend/src/services/attachments.ts`、`frontend/src/interactive/render/boardImageResourcePool.ts` |
| R7 | `attachment_content()` 在摘要快照成功后用 `Response(content=versioned_bytes, 200)` 绕过原有 `FileResponse` 的 Range 处理，导致 `bytes=-4` / `bytes=4-` 等局部请求返回 200 | 带 Range 的普通读取在原有来源/授权核对后不捕获完整 bytes 快照（仍异步计算版本头）并交给 `FileResponse` 分段读取；完整读取保留同一内容快照与版本绑定；恢复 `Accept-Ranges`/`Content-Range`/`Content-Length` 等兼容行为 | `backend/src/agent/api/server.py` |

## 2. 复现与定向回归（仅相关测试；全量/CI 0 次）

- R7 红色基线：`test_preview_api.py::test_content_range_suffix_and_open_ended` 在修复前 `assert tail.status_code == 206` 实得 200；新增 `test_phase4a1_final_r7_range.py` 修复前有 6 项失败（完整读取兼容头、Range 206、非图片 Range、局部读取不应捕获完整快照）。修复后该新文件与 `test_preview_api.py` 全部通过。
- R6 红色基线：修复前新增 `phase4a1-fix-r6-late-terminal.test.ts` 的 32 项全部失败（导入/绑定缺失等）；实现后新增回归 32/32 通过。
- 前端定向文件（最终一轮）：`phase4a1-fix-r6-late-terminal.test.ts`、`phase4a1-fix-pool-r1r4.test.ts`、`phase4a1-fix-independent.test.ts`、`phase4a1-fix-r1r2.test.ts`、`phase4a1-fix-independent-style.test.ts`、`attachments.test.ts`、`backendConnection.test.ts`、`backendConnection.verify.test.ts`、`phase4a1-image-resource-pool.test.ts`、`phase4a1-thumbnail-integration.test.ts`、`phase4a1-image-sharing.test.ts`、`phase4a1-image-lifecycle.test.ts` → 12 files / 235 tests passed，exit 0；`vue-tsc --noEmit` exit 0。
- 后端定向文件（最终一轮）：`test_phase4a1_final_r7_range.py`、`test_preview_api.py`、`test_phase4a1_image_content_version.py`、`test_phase4a1_fix_runtime.py`、`test_phase4a1_fix_independent.py`、`test_attachment_upload_cors_preflight.py`、`test_attachment_content_and_background.py`、`test_attachment_source_refs.py`、`test_audit_attachment_content_verify.py` → 108 passed / 0 failed（JUnit tests=108, failures=0, errors=0, skipped=0），exit 0。
- 未修改原测试预期来掩盖回归：原 `test_preview_api.py` 未改动；既有前端 R1×R4 夹具仅在模拟「请求自身触发 401/403」处补上 R6 新绑定元数据（对应真实服务新增字段），未降低原有断言。

## 3. 限制与未做事项

- 未运行全量测试、未触发 CI，未重测性能基准、未做 Windows 打包/实机验收，未启动 Phase 4A2。
- 未修改视觉设计、依赖、迁移、版本号、发布配置；未合并 main、未强推。
- 证据日志保存在本地忽略目录（不提交）：R6 最终前端定向日志、R7 后端 JUnit/日志、类型检查日志。

## 4. 最终单项修复：R7 Range 内容版本一致性（开工 HEAD=`4e6e47903c76765f6b8231daa63b36f6d113ab1e`）

- 只改 `backend/src/agent/api/server.py`：来源/权限/审批核对通过后，带 `Range` 的普通请求直接走 `FileResponse`，跳过完整图片摘要计算与内存快照捕获，不返回 `X-QIO-Content-Version`，包括 `If-Range` 不匹配回退完整 200；框架原有 206/416/多段/If-Range/Accept-Ranges/Content-Range 与安全响应头保持。无 Range 完整图片 GET 仍用现有可信快照；`verify=1` 仍返回 JSON、不受 Range 影响。R6 与前端未改。
- 前端共享原图路径 `fetchAttachmentImageSource` 只发无 Range 的完整 GET 并读取版本头；`fetchAttachmentBytes` 同样不发 Range，因此前端共享路径不依赖 Range 响应版本头。
- 定向回归：`test_phase4a1_final_r7_range.py`（更新 Range 版本头断言并新增源引用/历史副本 × Range 206 / If-Range 回退 200 四种迟变复现），与 `test_preview_api.py` 及既有 Phase 4A1 后端定向文件批次 **114 passed / 0 failed**（JUnit tests=114, failures=0, errors=0, skipped=0）；未跑全量/CI、性能重测、打包、实机或 A2。
