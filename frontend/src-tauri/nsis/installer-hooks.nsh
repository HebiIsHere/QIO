; QIO 自定义 NSIS 钩子（Tauri v2 bundle.windows.nsis.installerHooks）
;
; ⚠️ 这个文件**必须与构建期的模板补丁一起用**（scripts/build_nsis_with_patch.py）。
; 下面这段是硬门禁：模板卸载段里有一处按**可执行文件名**杀 qio.exe 的检查
; （杀当前用户所有 qio.exe → 壳死 → Job Object 关闭 → 另一份安装的 backend 也死），
; Tauri 的 installerHooks 只能追加宏、不能替换模板里已有的语句，所以补丁必须在
; 「生成 installer.nsi」与「makensis 编译」之间把那一处换成 !insertmacro QIO_CloseMainExeIfOwned，
; 并定义 QIO_OWNERSHIP_PATCHED。
;
; 没打补丁就编译？这里直接 !error 中止 —— 宁可构建失败，也不要出一个"卸载会误杀别人"的安装包。
; 而且这让"补丁到底进没进产物"变成**编译期事实**：构建成功 = 补丁一定生效了。
; （不用事后在产物里找字符串：NSIS 用 LZMA 压整包，字符串搜不到，会得到假阴性。）

!ifndef QIO_OWNERSHIP_PATCHED
  !error "NSIS 模板补丁没打上：installer-hooks.nsh 需要 scripts/build_nsis_with_patch.py 在编译前把模板里按名字杀 qio.exe 的那一处换成所有权守卫。请用该包装脚本构建安装包。"
!endif

; 为什么需要它
; ------------
; Tauri 生成的卸载段只在**用户勾选「删除应用数据」**时才清理 HKCU\Software\qio\QIO
; （生成脚本 Section Uninstall 里的复选框分支）。于是「普通卸载」会留下安装位置记录，
; 而下一次安装的 .onInit 会调用 RestorePreviousInstallLocation 读这个键 ——
; 结果是默认安装目录被指到一个**已经被删掉的路径**。
;
; 安装信息 vs 用户数据（这条边界是这个文件存在的全部理由）
; ------------------------------------------------------
;   * 删：默认值（安装位置，安装器写的）与 "Installer Language"（安装向导语言，模板写的）
;   * 不删：同一个键下的 "DbBaseline"（后端 agent/storage/db_identity.py 写的数据库身份基线，
;     属于**用户状态**，不是安装信息 —— 删了就等于改了产品既有的数据保留策略）
;   * 所以只用 DeleteRegValue + DeleteRegKey /ifempty，**绝不**对整键 DeleteRegKey
;   * 完全不碰数据目录（%APPDATA%\com.qio.app / %LOCALAPPDATA%\com.qio.app）：
;     数据是否保留由模板里那个「删除应用数据」复选框决定，本钩子不参与
;
; 为什么用 POSTUNINSTALL：此时模板已经删掉控制面板登记（UNINSTKEY），
; 我们补上它没管的安装位置记录。SHCTX 与模板一致（currentUser 安装即 HKCU），
; 由 un.onInit 的 SetContext 设好。
;
; 为什么不改整个 NSIS 模板：模板有 900+ 行，是 Tauri 生成的；fork 一份就等于把
; Tauri 的升级全部变成人工合并。钩子是官方支持的扩展点，升级时不会炸。

!macro NSIS_HOOK_POSTUNINSTALL
  ClearErrors
  ; 安装位置（默认值）
  DeleteRegValue SHCTX "Software\qio\QIO" ""
  ; 安装向导语言
  DeleteRegValue SHCTX "Software\qio\QIO" "Installer Language"
  ; 键空了才删：只要 DbBaseline 还在，这两行就是 no-op（用户状态必须留下）
  DeleteRegKey /ifempty SHCTX "Software\qio\QIO"
  DeleteRegKey /ifempty SHCTX "Software\qio"

  ; 安装目录收尾（2026-10-03 实测的卸载残留）
  ; ----------------------------------------
  ; Tauri 的卸载段只删**登记过的文件**（逐个 Delete），最后只做一次非递归的
  ; RMDir "$INSTDIR" —— 只要安装目录里多出任何一个运行期生成的文件，整个目录就删不掉。
  ; 实测：装完用一次依赖型工具后卸载，残留整个 python-runtime（33.9MB）——
  ; venv 与工具用的是安装包自带解释器，stdlib 就在 <安装目录>\python-runtime\Lib 下，
  ; import 时生成的 __pycache__ 就是那个"没登记过的文件"。
  ;
  ; 根治在 backend（tools/tool_envs.py 给 python 子进程钉 PYTHONDONTWRITEBYTECODE=1）；
  ; 这里做兜底：把**属于我们的**资源目录整棵删掉，再重试一次非递归 RMDir。
  ; 只碰本安装目录里的这两处，绝不 RMDir /r "$INSTDIR"（用户可能把 QIO 装在
  ; 别的目录旁边，整棵删会连带删掉不属于我们的东西），也绝不碰数据目录。
  RMDir /r "$INSTDIR\python-runtime"
  ; 外壳异常退出时可能留下的归属记录/诊断文件：不清掉同样会让目录删不掉
  ; 归属记录现在按实例区分（sidecar.lease.<pid>.json，见 ownership.rs）——
  ; 旧版单文件名仍然会写（兼容镜像），两种名字都要清。
  Delete "$INSTDIR\sidecar.lease.json"
  Delete "$INSTDIR\sidecar.lease.json.tmp*"
  Delete "$INSTDIR\sidecar.lease.*.json"
  Delete "$INSTDIR\sidecar.lease.*.json.tmp*"
  Delete "$INSTDIR\qio-startup-error.txt"
  RMDir "$INSTDIR"
!macroend

; ---------------------------------------------------------------------------
; 卸载前：**先确认，再关闭**；取消与关闭失败都停止卸载
;
; 为什么确认必须写在这里（2026-12-04 逐行核对生成模板）
; -------------------------------------------------
; Tauri 生成的 Section Uninstall 顺序是固定的：
;
;     !insertmacro NSIS_HOOK_PREUNINSTALL      ← 本宏（最先执行）
;     !insertmacro QIO_CloseMainExeIfOwned     ← 构建期补丁换进去的所有权守卫
;     ; Delete the app directory …              ← 才开始删文件
;
; 所以守卫里的那个交互确认框**永远排在钩子之后**。以前本宏直接调 --close-installation，
; 静默把目标实例收掉；等守卫执行时，--check-only 已经找不到活着的实例（返回 3），
; 走 skip 分支 —— 真实安装包里用户从来没有被问过一次（已确认的缺陷）。
;
; 修法不是删守卫（它仍是「按名字杀 qio.exe」那条误杀路径的唯一防线，且必须留在模板里），
; 而是把**交互确认前移到任何关闭动作之前**，也就是这里：
;   1. --check-only（只读，一个进程都不碰）：本安装实例的壳在不在？
;   2. 在跑 → 交互卸载先弹 MB_OKCANCEL：「QIO 正在运行，是否关闭并继续卸载？」
;        取消 → Abort（卸载取消，实例继续运行，安装文件全部保留）；
;        确定 → 往下走。静默卸载（/S）与被动模式（/P）没有交互界面，不弹框，直接关。
;   3. --close-installation：按所有权记录（lease + 进程三要素）收，绝不给 taskkill
;      传进程名；同一安装目录的其它实例按 helper 既有规则一并收，别的安装目录一个不碰。
;      退出码非 0（3 = 失败 / 无法确认，error / timeout = 没能执行）→ 显示原因并 Abort，
;      卸载停止、安装文件保留。0 → 继续卸载。
;   4. 没在跑 / 无法确认（check 非 0）→ 不弹框、什么都不做，继续卸载。
;      **绝不**回退成"按可执行文件名杀"：宁可留下删不掉的文件，也不误杀别人的进程。
;
; 与模板守卫的衔接：守卫保留原样，仍然在 PREUNINSTALL 之后执行。正常路径上这里已经把
; 实例收干净，守卫的 --check-only 于是返回 3 → 走它的 skip 分支：不重复弹框、也不
; 重复关闭。只有"确认之后又起了新实例"这种竞态下守卫才会再问一次，语义与这里一致
; （取消 = 停止卸载）。两个宏的取消/失败语义相同，用户不会看到两套说法。
;
; 为什么 close 带 --allow-main-exe：守卫那条路径一直这么调（check 已经用三要素确认过
; 壳的身份，后端记录坏掉不该让卸载卡死）。这里与它保持同一套规则。
; ---------------------------------------------------------------------------

; 文案必须是**编译期字面量**，不能用 $R1/$R2/$R3。
; 那三个寄存器是模板 utils.nsh 的 CheckIfAppIsRunning 宏填的，而那一处调用已经被构建期
; 补丁换成了守卫 —— 卸载器运行时它们是空串，用它们就会弹出一个**没有文字**的确认框
; （2026-12-04 核对 un.onInit 与 utils.nsh 确认：卸载器里没有任何地方初始化它们）。
!define QIO_PREUNINSTALL_PROMPT "QIO 正在运行，是否关闭并继续卸载？$\r$\n$\r$\n确定：关闭本安装目录下的 QIO 实例，然后继续卸载。$\r$\n取消：停止卸载，QIO 继续运行，安装文件全部保留。"
!define QIO_PREUNINSTALL_CLOSE_FAILED "无法关闭 QIO，卸载已停止（安装文件已保留）。$\r$\n请手动退出 QIO 后重新运行卸载程序。$\r$\n$\r$\n诊断："

!macro NSIS_HOOK_PREUNINSTALL
  !define QIO_UID ${__LINE__}
  ; 关掉文件系统重定向，避免 32 位上下文里判定路径出错（与 Tauri 模板同一写法）
  ${DisableX64FSRedirection}
  ClearErrors

  ; 第 1 步：只读判定（--check-only 只报告，绝不动进程）。
  ; #14：nsExec::ExecToStack 只压两项（NSIS 官方文档）：先 Pop 退出状态，再 Pop 输出。
  ; 旧写法多 Pop 一次，把 JSON 输出当退出码跟 "0" 比，永远不相等 —— 不要"修回去"。
  nsExec::ExecToStack '"$INSTDIR\qio-uninstall-helper.exe" --check-only --install-dir "$INSTDIR" --json'
  Pop $9 ; 退出状态（0 = 本安装实例的壳在跑；3 = 无法确认 / 没在跑；error / timeout = 没能执行）
  Pop $8 ; 一行诊断输出（已脱敏，不含密钥）
  DetailPrint "sidecar 归属检查：$8（exit=$9）"
  ; 0 才往下确认/关闭；非 0（没在跑、记录对不上、助手缺失、nsExec 起不来）直接继续卸载。
  ; 0 / 空串是 NSIS 的「不跳」哨兵：这里相等不跳、不相等才跳到宏末尾。
  StrCmp $9 "0" 0 qio_preuninstall_continue_${QIO_UID}

  ; 第 2 步：实例在跑 → 交互卸载**先问用户**。静默卸载（/S）与被动模式（/P）没有任何
  ; 交互界面，不弹框，直接进关闭分支（与模板守卫对 $PassiveMode 的判断一致）。
  IfSilent qio_preuninstall_close_${QIO_UID}
  ${IfThen} $PassiveMode != 1 ${|} MessageBox MB_OKCANCEL "${QIO_PREUNINSTALL_PROMPT}" IDOK qio_preuninstall_close_${QIO_UID} IDCANCEL qio_preuninstall_cancel_${QIO_UID} ${|}

  qio_preuninstall_close_${QIO_UID}:
    ; 第 3 步：按所有权记录关（lease + 进程三要素；同一安装目录的其它实例一并收，
    ; 别的安装目录一个都不碰 —— 那是 helper 自己的规则，这里只限定 --install-dir）。
    nsExec::ExecToStack '"$INSTDIR\qio-uninstall-helper.exe" --close-installation --allow-main-exe --install-dir "$INSTDIR" --timeout-ms 8000 --json'
    Pop $6 ; 退出状态（0 = 本实例的进程已按归属收掉；3 = 失败 / 无法确认；error / timeout = 没能执行）
    Pop $5 ; 一行诊断输出（已脱敏）
    DetailPrint "sidecar 关闭：$5（exit=$6）"
    ; 成功与失败各给一个**显式标签**：写成"相等不跳"会让成功路径落进下一行的失败分支。
    StrCmp $6 "0" qio_preuninstall_continue_${QIO_UID} qio_preuninstall_failed_${QIO_UID}

  qio_preuninstall_failed_${QIO_UID}:
    ; 关不掉 / 没能执行：显示原因并**停止卸载**。此刻一个文件都还没删，
    ; 所以"Abort" = 安装文件原样保留，用户不会拿到半份安装。
    IfSilent qio_preuninstall_silent_${QIO_UID} qio_preuninstall_ui_${QIO_UID}
  qio_preuninstall_silent_${QIO_UID}:
    ; 静默卸载没有窗口：像模板的失败分支那样把可读原因写到控制台
    ; （uninstall.exe /S 的 stdout；AttachConsole 失败就什么也写不了，只能 Abort）。
    System::Call 'kernel32::AttachConsole(i -1)i.r0'
    ${If} $0 != 0
      System::Call 'kernel32::GetStdHandle(i -11)i.r0'
      System::call 'kernel32::SetConsoleTextAttribute(i r0, i 0x0004)'
      FileWrite $0 "${QIO_PREUNINSTALL_CLOSE_FAILED}$5（exit=$6）$\r$\n"
    ${EndIf}
    Abort
  qio_preuninstall_ui_${QIO_UID}:
    ; 交互卸载：把原因摆到用户眼前（$5 是助手的诊断行，已脱敏），再退出。
    ; 这里用裸 Abort（不带 $R1/$R3）：原因已经在上面这个框里说清楚了，
    ; 再让 Abort 弹一个（在卸载器里还是空的）框只会变成第二个莫名其妙的窗口。
    MessageBox MB_OK|MB_ICONSTOP "${QIO_PREUNINSTALL_CLOSE_FAILED}$5（exit=$6）"
    Abort
  qio_preuninstall_cancel_${QIO_UID}:
    ; 用户点了取消：卸载到此为止。实例继续运行，安装文件原样保留。
    Abort
  ; 助手成功（或本安装实例没在跑）：落到这里，卸载段继续删文件。
  qio_preuninstall_continue_${QIO_UID}:
    ; 还原文件系统重定向（开头 Disable 的那一次）：成功与跳过两条路径都会走到这里，
    ; 不能让后面的 Delete / RMDir 在关着重定向的状态下跑。
    ${EnableX64FSRedirection}
  !undef QIO_UID
!macroend
