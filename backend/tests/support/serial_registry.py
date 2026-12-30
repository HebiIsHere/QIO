"""显式串行清单（唯一维护来源）。

conftest 在收集期把这里的条目落成 pytest.mark.serial；每条都必须写明独占原因，
并保持可核对（见 tests/test_test_infra_partition.py 与运行器清单校验）。

只标记真正需要独占的用例：真实进程树 / Job Object / 固定端口 / 共享系统资源 /
严格时序阈值 / 需要独占机器的时序验证。不要把 serial 当失败遮罩。
"""

from __future__ import annotations

# 文件级串行清单：文件名 -> 原因。
SERIAL_MODULES: dict[str, str] = {
    # Windows 原生 taskkill /T /F /PID 的进程树清理，以及同名诱饵进程不得被误杀。
    'test_sr_b_process_cleanup.py': '真实 Windows taskkill 进程树清理 + 同名诱饵存活断言',
    # 真实 sleep 子/孙进程 + tasklist 取证 + 1s/5s 收割窗口（进程清理/严格时序）。
    'test_sr_verify_process.py': '真实进程树超时/取消收割 + tasklist 取证 + 固定宽窗口',
    # 真实 Job Object / 句柄与进程树清理断言（进程清理）。
    'test_tool_isolation.py': '真实 Job Object / 句柄关闭的进程树清理断言',
    # POSIX 进程组/会话清理语义（Linux 上会按进程组收割；Windows 跳过）。
    'test_main_closeout_process_group_scope.py': 'POSIX 进程组清理语义（进程组/会话共享）',
    # 真实 worker 子进程的超时/取消进程树清理协议。
    'test_sandbox_worker.py': '真实 worker 子进程的超时/取消进程树清理协议',
    # 严格时序：慢读取注入 0.3s 后断言事件循环停摆 < 0.25s；同文件另有 worker 超时 < 3s。
    'test_acc_a_f21_scheduling.py': '严格时序：事件循环停摆 < 0.25s 与 worker 超时墙钟断言（并行负载下会抖动）',
}

# 用例级串行清单：nodeid 前缀（相对 tests/）-> 原因。
SERIAL_NODEIDS: dict[str, str] = {
    # test_interactive_during_heavy_work.py：只有严格时序/取消顺序用例和
    # QIO_BENCH=1 的真实模型测量需要串行；正常提交、缓存复用、维护提交/丢弃
    # 这 4 条只断言最终状态，不依赖墙钟，留在并行组。
    'test_interactive_during_heavy_work.py::test_health_probe_stays_responsive_while_slow_prediction_runs': (
        '严格时序：慢推理期间事件循环停顿 < 300ms 预算'
    ),
    'test_interactive_during_heavy_work.py::test_whole_turn_stays_responsive_while_slow_prediction_runs': (
        '严格时序：整轮（含刺激窗口外）事件循环停顿 < 300ms 预算（600ms 慢预测刺激）'
    ),
    'test_interactive_during_heavy_work.py::test_slow_retrieval_does_not_block_the_loop': (
        '严格时序：慢召回期间事件循环停顿 < 300ms 预算'
    ),
    'test_interactive_during_heavy_work.py::test_a_slow_retrieval_does_not_stall_the_turn_loop': (
        '严格时序：整轮慢召回（只统计刺激窗口）事件循环停顿 < 300ms 预算'
    ),
    'test_interactive_during_heavy_work.py::test_a_cancel_request_is_served_while_slow_prediction_runs': (
        '严格时序：慢推理期间取消请求延迟 < 300ms 预算'
    ),
    'test_interactive_during_heavy_work.py::test_a_cancelled_turn_does_not_commit_the_stale_prediction': (
        '取消顺序：启动 0.05s 后取消，必须早于 0.3s 慢推理完成（并行负载下可能先完成）'
    ),
    'test_interactive_during_heavy_work.py::test_cancel_leaves_the_cache_and_database_consistent': (
        '取消顺序：启动 0.05s 后取消，必须早于 0.3s 慢推理完成（并行负载下可能先完成）'
    ),
    'test_interactive_during_heavy_work.py::test_a_cancelled_turn_does_not_suggest_a_topic_switch': (
        '取消顺序：启动 0.05s 后取消，必须早于 0.3s 慢推理完成（并行负载下可能先完成）'
    ),
    'test_interactive_during_heavy_work.py::test_maintenance_does_not_block_the_loop': (
        '严格时序：维护期间事件循环停顿 < 300ms 预算（12×50ms 慢嵌入）'
    ),
    'test_interactive_during_heavy_work.py::test_a_cancel_request_is_served_while_maintenance_runs': (
        '严格时序：维护期间取消请求延迟 < 300ms 预算'
    ),
    'test_interactive_during_heavy_work.py::test_bench_heavy_ops': (
        'QIO_BENCH=1 真实 ONNX 模型测量（与并行 worker 抢 CPU 会污染测量）'
    ),
    'test_interactive_during_heavy_work.py::test_bench_maintenance_breakdown': (
        'QIO_BENCH=1 真实 ONNX 模型测量（与并行 worker 抢 CPU 会污染测量）'
    ),
    'test_interactive_during_heavy_work.py::test_bench_http_maintenance': (
        'QIO_BENCH=1 真实模型 + 固定端口 8732 的真 uvicorn 测量'
    ),
    'test_interactive_during_heavy_work.py::test_bench_loop_gap_for_real_ops': (
        'QIO_BENCH=1 真实 ONNX 模型测量（与并行 worker 抢 CPU 会污染测量）'
    ),
    'test_interactive_during_heavy_work.py::test_bench_prediction_phases': (
        'QIO_BENCH=1 真实 ONNX 模型测量（与并行 worker 抢 CPU 会污染测量）'
    ),
    'test_interactive_during_heavy_work.py::test_bench_http_responsiveness': (
        'QIO_BENCH=1 真实模型 + 固定端口 8731 的真 uvicorn 测量'
    ),
    'test_container_images.py::test_real_docker_lists_and_removes_only_orphan_images': (
        'requires_docker：真实 docker 镜像构建/删除，共享 docker 守护进程资源'
    ),
    'test_dev_workflow_integration.py::test_full_dev_workflow_registers_tool': (
        'requires_docker：真实容器执行，共享 docker 守护进程资源'
    ),
    'test_dev_tools.py::test_dev_run_tests_pass_and_fail': (
        'requires_docker：真实容器执行，共享 docker 守护进程资源'
    ),
    # 真实双线程 + 两个 SQLite 连接抢同一个审批行：断言「恰一方成功」。
    # 并行组里其它 worker 同时压 SQLite（WAL + busy_timeout）时，两个线程的
    # BEGIN IMMEDIATE 可能都拿到写锁窗口，CAS 的「恰一方成功」不变量在负载下抖动
    # （CI py3.12 实测 sum(...)==2）。它测的是严格时序下的并发不变量，属于
    # 「严格时序」类，放进串行组才稳定；语义与断言一个字都没改。
    'test_r9h4_approval.py::test_approve_and_cancel_race_only_one_state_transition': (
        '严格时序：真实双线程 + 两个 SQLite 连接并发推进同一审批行，断言恰一方成功'
    ),
    'test_r9h4_approval.py::test_two_connections_only_one_advances_same_confirmation_stage': (
        '严格时序：真实双线程 + 两个 SQLite 连接并发推进同一确认阶段'
    ),
    'test_r9h4_approval.py::test_duplicate_claim_only_one_attempt': (
        '严格时序：真实双线程 + 两个 SQLite 连接并发领取同一审批'
    ),
    # 退出生命周期（fix/pm-qio-exit-performance）：以下用例直接断言墙钟耗时
    # 或依赖真实 uvicorn 线程/端口；并行组负载会抖动阈值，按「严格时序阈值 /
    # 真实端口」登记。其余退出/记忆/缓存一致性用例只等待事件或用例内数据库，
    # 仍留在并行组。
    'test_exit_lifecycle_a.py::test_cancel_policy_cancels_immediately_not_after_drain_timeout': (
        '严格时序：cancel 策略必须在 drain 预算前立即返回（墙钟 < 1s）'
    ),
    'test_exit_lifecycle_a.py::test_drain_policy_waits_conservatively_then_cancels': (
        '严格时序：drain 窗口 0.25s 与自然收尾 0.12s 的先后顺序'
    ),
    'test_exit_lifecycle_a.py::test_cancel_policy_probe_confirms_within_grace_is_still_clean': (
        '严格时序：探针 50ms 后才确认，断言 0.04s <= 墙钟 < 1s'
    ),
    'test_exit_lifecycle_a.py::test_cancel_policy_with_unconfirmed_unit_probe_is_not_clean_but_bounded': (
        '严格时序：未确认探针只走短确认窗口（墙钟 < 0.5s）'
    ),
    'test_exit_lifecycle_a.py::test_default_budget_probe_never_confirms_is_bounded_far_below_old_14s': (
        '严格时序：默认 2+2s 确认窗口断言 2.5s <= 墙钟 < 8s'
    ),
    'test_exit_lifecycle_a.py::test_drain_ghost_skips_drain_wait_but_keeps_short_confirmation_window': (
        '严格时序：已结束但未确认的句柄跳过 drain，墙钟 < 0.5s'
    ),
    'test_exit_lifecycle_a.py::test_shutdown_uses_remote_remaining_budget_not_per_phase_restart': (
        '严格时序：事件循环被阻塞 0.3s 后，后续阶段必须共用剩余预算（墙钟 < 0.37s）'
    ),
    'test_exit_lifecycle_a.py::test_aclose_runs_background_and_maintenance_concurrently': (
        '严格时序：两路 0.2s 收尾必须并行（墙钟 < 0.35s，串行会 >= 0.4s）'
    ),
    'test_exit_lifecycle_a.py::test_maintenance_stop_runs_registries_concurrently_and_stays_unclean': (
        '严格时序：两路维护注册表并行停止（墙钟 < 0.8s，串行约 0.9s）'
    ),
    'test_exit_lifecycle_a.py::test_idle_exit_with_live_sse_connection_is_fast': (
        '真实 uvicorn 线程 + 临时端口 + 真实 keep-alive SSE 连接；严格时序空闲退出 < 1s'
    ),
}
