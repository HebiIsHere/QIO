# 第三阶段 B 最终测量脚本入口说明

## 本轮正式入口（有效）

- **浏览器性能 / 短时检查**：phase3b_f_lightweight.py
  - --mode formal --scenarios L1,L2,L3 --out <local>：三场景 B/T 的 24 个样本（1预热+3正式/场景/版本），直接调用 phase3b_f_measure.measure_enter_board / measure_drag / measure_view_action、phase3b_f_contract、phase3b_f_core、phase3b_f_runtime、phase3b_f_browser。
  - --mode short-check --duration 180 --out <local>：同一浏览器上下文/页面、500 卡混合板、真实隔离后端的 180 秒短时检查（不是长期耐久）。
  - --mode smoke --scenarios L1：不进入正式统计的短验证。
- **Windows 桌面验收**：phase3b_f_final_desktop.py --self-check --out <local>（不启动，仅哈希/缓存/单实例自检）；正式 --out <local> 执行 W1/W2 真实 Tauri Release + WebView2 + 隔离数据 + 真实后端的单次流程。
- **工具单测**：py -3.12 -m unittest phase3b_f_contract_test phase3b_f_core_test phase3b_f_lightweight_test -v（本轮 33 tests OK，原有 contract/core 28 + 新增短时纯逻辑 5）。纯逻辑在 phase3b_f_lightweight_logic.py（短时 time-window、目标统一选择、时长拆分等）。
- **被测输入**：--dist-b .../build/dist-B（树哈希 cf6109f3…）、--dist-t .../build/T（树哈希 efec55a3…）；两个版本必须各自静态源/端口，不能共用；脚本会记录 servedVersion、servedDist、servedUrl。

## 旧脚本（仅历史复现，不作本轮正式入口）

以下保留用于旧版本/旧报告复现，**其计时、目标选择或端口与本轮不一致，不可作为本轮正式数据**：

- phase3b_f_formal.py（旧自写 measure_action；不调用 R6 phase3b_f_measure，没有分离本轮 boardFirstPaint/Stable 等完整时间线）。
- phase3b_f_alternate.py / phase3b_f_endurance.py（旧入口；旧 60 分钟/耐久路径不在本轮范围。本轮短时须用 phase3b_f_lightweight.py --mode short-check）。
- phase3b_f_closeout_formal.py / phase3b_f_closeout.py（旧 closeout 固定矩阵脚本；旧 closeout_page 的 8734 请求路径与隔离动态端口不兼容，且未走统一 R6 measure，不能作为本轮正式入口）。
- phase3b_f_desktop.py 的 TauriSession 仍被 phase3b_f_final_desktop.py 复用来启动真实 Release/WebView2 和隔离；其旧 main/旧矩阵不属本轮正式验收。

历史详细证据/限制见 docs/performance/phase3b.md、docs/performance/phase3b-closeout.md 与 docs/performance/phase3b-data/closeout/README.md。本轮最终结果见 docs/performance/phase3b-final.md 与 ../final/README.md。
