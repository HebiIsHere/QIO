# Phase 4A1 修复轮独立复核（Agent D）

复核对象：最终生产提交 **T=`0efb1a67f7272aa30b5eea6140c204f139b7fbae`**，父提交 `d49adaef19534e49247862d240143b2145dd48da`。复核方式为只读审查 diff、Lead 串行测试日志、两份探针 raw、R3 S/T 基准 JSON 及 Windows 摘要；D 未执行测试、构建、浏览器或修改文件。**未发现阻断性缺陷；建议接受本轮修复，限制与残余风险如下。** 实际通过数以 Lead 的执行记录为准。

| 项 | 结论与关键证据 |
| --- | --- |
| **R1 终态恢复** | 满足。最终资源池区分真正 scope 更换与连接重置；BoardCanvas 遇 `attachment` 阻塞事件仅阻塞该附件，遇整板/scope 事件完整重置 provider，`subscribeRecovered` 只调用 `clearBlockedAttachment(id)`。D 独立真组件/真 BoardCanvas 最终 **14/14**；B 挂载行为 **12/12**，覆盖 401/403/404/409 审批、显式重试后恢复、再次拒绝再阻塞、合法详情与 Lite 实际解码/绘制。不要求 retry 瞬间自动发网络请求。 |
| **R2 每消费者上限** | 满足。封面、lite 调度器与池实际透传各自 `sizeLimitBytes`；D 最终和 B 日志覆盖真实 24,000,001 字节 Blob 超限拒绝且不保留、实际字节兜底、合法详情租约仍有效、合法详情不被超限封面缓存污染。 |
| **R3 摘要异步** | 满足定向运行与受控性能证据。真实路由 await 专用有界摘要执行器（实际 active=2、准入=8 的设计及 C 门控 runtime 测试），纯文件 `digest_open_file` 在同一句柄读取/hash 并核对前后身份；取消/失败/期间变化保守返回空版本。C runtime **11 passed**、D 后端独立 **12 passed**。S/T 版本匹配的 8 MiB 基准：S 摘要运行在事件循环线程且阻塞，T 摘要全在 `qio-image-digest_*` worker、事件循环命中 0、峰值 active=2；verify-burst 窗口中位 S 4530.27 ms→T 2301.89 ms。**仅证明受控慢摘要 off-loop 与方向性改善，不是算法提速或耐久证明。** |
| **R4 连接重置与终态** | 满足当前会话语义。`resetBackend()` 同步派发 `qio:backend-connection-reset`；空池也发整 scope 事件，旧条目/租约/在途失效，迟到旧字节不写回；真实 401/403 先 reset 后抛原始错误，同 scope 两层仍再次终态阻塞。按 Lead 裁决，**连接重置只清旧资源、保留当前认证域已确认的墓碑，直到显式 retry 或真正 accessScope 更换**；不同附件终态互不干扰。D 独立测试覆盖两个附件真实连续 403、只解除被 retry 的附件。 |
| **R5 实际摘要** | 满足。源引用与历史副本版本均基于当下实际内容 sha256 加当前 identity/size/mtime/key/birth_key；副本不再用登记 sha 冒充实际内容，同长度、恢复 mtime 的同文件篡改必须换 token，verify 对旧 token 返回 `unchanged=false`。不可确认摘要时无版本头、verify 空版本且不声明未变。授权/CORS/401/no-store/nosniff 行为由回归守卫覆盖。 |

## 测试与性能证据

- 最终日志：A 定向 **100/100**；B 修正稿 **12/12**；D 独立两文件 **14/14**（包括此前 R2、详情 409、R4 双附件阻塞失败项转绿）；C 独立 **12 passed**；旧后端回归 **56 passed**；runtime **11 passed, exit 0**。`typecheck-vue-tsc-final.log` 为 0 字节，exit 0 仅按 Lead 执行记录，非该日志自身内容。
- 两份浏览器 raw 各 **25/25 `valid=true`、`errors=[]`、`failedRequests=0`**；所有样本板面无额外写、业务状态与重置一致。独立重算正式中位数（完整内容 GET 数仅计无 verify 的 200，verify 单列）：
  - `probe-upgrade2` B→T：A **8→1**、字节 **19,433,408→2,429,176**、verify 0→0；B **12→8**、返回后额外读 **4→0**、返回 verify **0→4**、字节 **29,059,184→19,375,639**；C 正式原始点 B **`[42,40,41]` 中位 41**→T **`[8,8,8]` 中位 8**，字节中位 **99,301,518→19,375,639**，verify T **`[25,24,24]` 中位 24**。
  - `probe-s-to-t` S→T：A 两侧均 1 次；B 两侧均 8 次、返回额外读 0、返回 verify 4；C 两侧均 8 次，字节 19,375,639，verify S **`[24,24,26]` 中位 24**、T **`[25,24,26]` 中位 25**。
  - 注意新 `upgrade2` 的 C-B 中位为 **41**，新 T C verify 为 **24/25**，不要沿用旧报告“B 中位 40、T verify 24”；这本身不构成退化阻断。
  - D（仅 T）：初始 3 次读/2,810,497 B，全程 verify 4，详情两次打开均原生 1200×6000、额外完整读 0。
- raw 独立核对：B/C/D 样本保存的是窗口汇总，数字由 raw 重新求和得到，**不是逐请求事件重放**；只有 A 的 8 个样本保留 `contentEvents`（upgrade 36 条、S→T 8 条），逐条 kind/method/status/端口/版本头及大小与汇总一致。每个样本底层汇总与窗口和一致，无静默 invalid。多数样本有一次 abort，raw 未保留可逐条归因的 failed 明细，不能宣称零中止。
- **口径必须保留**：两次浏览器探针均共用 T 后端。`upgrade2` 旧侧为旧 dist-B，`s-to-t` 旧侧实际是 dist-S `5ec65db1…`；只能称新前端对旧前端的复用/性能收益，**不能称完整旧/新后端配对对比**。R3 性能对照只指版本匹配的 S/T 基准。真实浏览器探针不覆盖真实 401/403/404/409 重试、scope 失效、篡改等，应由定向测试与桌面 targeted 证据支撑。

## Windows 与范围

- `acceptance-T4/desktop-summary.json`：真实 Tauri Release T，`ok=true`、errors/pageErrors 均空、WebView2 正确；普通图、平移返回、Lite/恢复、详情、删除重复引用、切换重进和 PID 清理均有记录。**但 `ownedTree.error="'Process' object has no attribute 'info'"`，不能宣称完整进程树/内存取证无缺口；JS heap/任务进程 RSS 不是应用独占内存。**
- `targeted-T2/targeted-summary.json`：真实 Tauri、`ok=true`、errors 空、cleanup clean；409 失败卡、首次重试只恢复对应卡、其余仍可重试、Lite 恢复与 relocate 后正常/Lite 可见。摘要没有网络计数或原始请求明细，故只能证明真实桌面 UI 状态，**不能独立证明零隐藏网络读取**；截图未由 D 做像素视觉核验。
- **范围**：T 提交仅改三后端生产文件、六前端生产/接线文件，其余为测试、受控基准/审计脚本与验收方案；未发现版本/依赖/lock/schema/迁移/CI/style 等范围外改动，`git diff --check d49adaef 0efb1a67` 通过。复核时工作树有 Lead 未提交的文档、证据/截图和 fix-round 数据；不属于 T 提交，最终 H 由 Lead 记录，须避免提交本地 `_lead-fix-evidence`、缓存和非必需大产物。

## 限制与仍存问题

1. **R3 基准残余**：S/T 日志各出现 **一条**附件服务“数据库访问出现在第二个线程”警告，日志无堆栈，不能独立证明只发生于测试装置 setup；应记录为需继续消除的残余警告，不能写“零警告”。`peak_rss={}`，无 R3 内存结论。基准脚本的 `release_before_digest=True` 是脚本赋值常量，不作为独立性能证据；性能结论依据线程/峰值/窗口延迟与计数。
2. T 的 32 MiB verify-burst 有 10 个响应带 token 且 `unchanged=true`、2 个空版本且 false；8 MiB T burst 为 12 个全成功。说明有界准入/受控计时会导致部分保守拒绝；实测单次 raw 不保证“恰好 8”的队列上限，严格的 active=2/准入=8/取消槽位恢复依据 C 门控 runtime 测试，不把无门控单样本当作边界证明。
3. 仅短时真实浏览器与基准，非 60 分钟耐久、大并发或真实慢盘压力；非统计显著性结论。无新依赖/迁移不改变网络与存储安全边界，但源/副本摘要每次访问仍做真实读取/hash，是 R3/R5 预期成本而非缺陷。
4. 本轮未运行全量测试或 CI，也未独立复算测试 counts、构建产物哈希、真实模型/多用户/故障注入或安装升级；D 复核的是提交 diff、原始执行证据字段及所审摘要，非重新执行验证。范围外旧 F1–F3 的具体修复风险已由本轮 R1/R2/R3/R5 对应项覆盖并通过上述证据；旧 F4（口径/明细）仍有下列残余：B/C/D raw 非逐请求、abort/failed 明细不足、T4 `ownedTree` 采集缺口、R3 单条警告。
5. **无须在 T 后追加生产修改的阻断项**；建议 Lead 在 H 中保留以上口径、未验证项与残余告警，不以 `valid=true`、单次基准或共用 T 后端探针替代全面后端/耐久/安全证明。
