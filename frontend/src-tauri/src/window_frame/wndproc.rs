//! 主窗口 subclass：最小尺寸、DPI、几何/状态变化、尺寸移动与退出清理。
//!
//! 0.3.2 的命中测试由 overlay 子窗负责（见 overlay.rs）；这里**不**在顶层做命中判定，
//! 只保留一个计数 + 限速日志，用于验收证明「顶层 WM_NCHITTEST 在 WebView2 下不被派发」。
//!
//! 安装顺序：必须在 tao 的 subclass 之后安装（后装先调用），未处理的消息一律
//! DefSubclassProc 交回 tao/系统。

use std::sync::atomic::Ordering;
use std::sync::{Arc, Mutex, OnceLock};

use windows_sys::Win32::Foundation::{HWND, LPARAM, LRESULT, POINT, RECT, WPARAM};
use windows_sys::Win32::Graphics::Gdi::{
    GetMonitorInfoW, MonitorFromRect, MonitorFromWindow, HMONITOR, MONITORINFO,
    MONITOR_DEFAULTTONEAREST,
};
use windows_sys::Win32::UI::HiDpi::GetDpiForWindow;
use windows_sys::Win32::UI::Shell::{
    DefSubclassProc, RemoveWindowSubclass, SetWindowSubclass,
};
use windows_sys::Win32::UI::WindowsAndMessaging::{
    GetWindowRect, IsZoomed, SetWindowPos, MINMAXINFO, SWP_NOACTIVATE, SWP_NOOWNERZORDER,
    SWP_NOZORDER, WM_DPICHANGED, WM_ENTERSIZEMOVE, WM_EXITSIZEMOVE, WM_GETMINMAXINFO,
    WM_NCDESTROY, WM_NCHITTEST, WM_SHOWWINDOW, WM_SIZE, WM_WINDOWPOSCHANGED,
};

use super::config::{CONTENT_MIN_CSS_HEIGHT, CONTENT_MIN_CSS_WIDTH, FRAME_PADDING_CSS};
use super::state::{self, RectI, WindowFrameState};

const SUBCLASS_ID: usize = 0x5149_4F46; // "QIOF"

static GLOBAL: OnceLock<Arc<WindowFrameState>> = OnceLock::new();

/// 安装主窗 subclass；返回是否成功（失败只降级：最小尺寸/DPI 联动不可用，不影响启动）。
pub fn install(state: &Arc<WindowFrameState>) -> bool {
    let _ = GLOBAL.set(Arc::clone(state));
    let hwnd = state.hwnd();
    if hwnd == 0 {
        log::warn!("[qio] window-frame wndproc: hwnd 尚未就绪，跳过安装");
        return false;
    }
    let ok = unsafe { SetWindowSubclass(hwnd as HWND, Some(subclass_proc), SUBCLASS_ID, 0) } != 0;
    state.inner.lock().unwrap().subclass_installed = ok;
    if ok {
        log::info!("[qio] window-frame wndproc: SetWindowSubclass 已安装 id=0x{SUBCLASS_ID:X}");
    } else {
        log::warn!(
            "[qio] window-frame wndproc: SetWindowSubclass 失败：{:?}",
            std::io::Error::last_os_error()
        );
    }
    ok
}

unsafe extern "system" fn subclass_proc(
    hwnd: HWND,
    msg: u32,
    wparam: WPARAM,
    lparam: LPARAM,
    _uidsubclass: usize,
    _dwrefdata: usize,
) -> LRESULT {
    if let Some(state) = GLOBAL.get() {
        if let Some(result) = handle(state, hwnd, msg, wparam, lparam) {
            return result;
        }
    }
    DefSubclassProc(hwnd, msg, wparam, lparam)
}

fn handle(
    state: &Arc<WindowFrameState>,
    hwnd: HWND,
    msg: u32,
    wparam: WPARAM,
    lparam: LPARAM,
) -> Option<LRESULT> {
    match msg {
        WM_NCHITTEST => {
            // 只计数 + 限速日志：真实鼠标命中不会走到这里（WebView2 子窗覆盖客户区），
            // 验收时用 winprobe pointinfo 的 SendMessage 才会触发，属预期。
            let count = state.nchittest_count.fetch_add(1, Ordering::Relaxed) + 1;
            let x = (lparam as u32 & 0xFFFF) as i16 as i32;
            let y = ((lparam as u32 >> 16) & 0xFFFF) as i16 as i32;
            state.log_hit_decision(
                "DEFPROC",
                format!(
                    "top-level NCHITTEST count={count} screen=({x},{y}) — 真实输入不会派发到顶层，命中由 overlay 负责"
                ),
            );
            None
        }
        WM_GETMINMAXINFO => {
            apply_min_track_size(state, hwnd, lparam);
            // 由我们完全接管：不交给 tao，避免它用 builder 的逻辑最小尺寸覆盖物理换算结果。
            Some(0)
        }
        WM_WINDOWPOSCHANGED | WM_SIZE => {
            state::queue_refresh(state, "window-pos-or-size");
            super::overlay::request_sync(state);
            /*
             * #15：DPI 变化后 tao 会用系统给的 suggested rect 重摆窗口。这里在它落地之后
             * （WM_SIZE / WM_WINDOWPOSCHANGED）把普通态窗口钳进**目标屏幕**工作区 ——
             * 不在 WM_DPICHANGED 里直接 SetWindowPos，避免和 tao 的建议矩形互相覆盖，
             * 也避免破坏最大化/贴靠（ensure 自己会跳过 zoomed/size-move）。
             */
            if state.pending_work_fit.swap(false, Ordering::SeqCst) {
                clear_dpi_target();
                if ensure_normal_window_in_work_area(state, hwnd, false, "dpi-changed") {
                    log::info!("[qio] window-frame DPI 变化后把窗口钳进目标屏幕工作区");
                }
            }
            None
        }
        WM_DPICHANGED => {
            let new_dpi = (wparam as u32) & 0xFFFF;
            if new_dpi > 0 {
                state.inner.lock().unwrap().dpi = new_dpi;
                log::info!(
                    "[qio] window-frame DPI 变化 dpi={new_dpi} scale={:.2}",
                    new_dpi as f64 / 96.0
                );
            }
            /*
             * 建议矩形属于**目标屏幕**：先把那块屏的工作区记下来，
             * 下一次 WM_GETMINMAXINFO 立刻按新屏幕换算出最小尺寸（消息到达时窗口可能
             * 还在旧屏上，MonitorFromWindow 会给出旧屏，必须用这里的 pending 目标）。
             */
            let suggested = if lparam != 0 {
                RectI::from_win32(unsafe { &*(lparam as *const RECT) })
            } else {
                RectI::default()
            };
            let target_work = if suggested.w > 0 && suggested.h > 0 {
                monitor_work_area_for_rect(suggested)
            } else {
                None
            };
            note_dpi_target(new_dpi, target_work);
            state.pending_work_fit.store(true, Ordering::SeqCst);
            state::queue_refresh(state, "dpi-changed");
            super::overlay::request_sync(state);
            None
        }
        WM_ENTERSIZEMOVE => {
            state.in_size_move.store(true, Ordering::SeqCst);
            super::passthrough::ensure_interactive(state, "enter-size-move");
            None
        }
        WM_EXITSIZEMOVE => {
            state.in_size_move.store(false, Ordering::SeqCst);
            state::queue_refresh(state, "exit-size-move");
            super::overlay::request_sync(state);
            None
        }
        WM_SHOWWINDOW => {
            if wparam == 0 {
                super::passthrough::ensure_interactive(state, "window-hide");
            }
            state::queue_refresh(state, "show-window");
            super::overlay::request_sync(state);
            None
        }
        WM_NCDESTROY => {
            // 退出路径也做过一次；这里幂等兜底（覆盖窗口被系统提前销毁的路径）。
            super::passthrough::stop_poll(state);
            super::overlay::destroy_all();
            unsafe {
                RemoveWindowSubclass(hwnd, Some(subclass_proc), SUBCLASS_ID);
            }
            log::info!("[qio] window-frame wndproc: WM_NCDESTROY，subclass 已卸载");
            None
        }
        _ => None,
    }
}

// ---------------------------------------------------------------------------
// #15 最小尺寸 / 初始摆放：纯计算部分（可在无窗口的 #[cfg(test)] 里覆盖）
// ---------------------------------------------------------------------------

/// 最小可拖动窗口下限（物理 px）：工作区再小也不能把 minTrack 压成 0。
pub const MIN_TRACK_FLOOR_W: i32 = 320;
pub const MIN_TRACK_FLOOR_H: i32 = 240;

/// WM_DPICHANGED 记下的「目标屏幕」：下一次 WM_GETMINMAXINFO 优先用它。
///
/// 消息到达时窗口还在旧屏上，MonitorFromWindow 会给出旧屏的工作区；直接用它会让
/// 最小尺寸按旧屏算。这里保存 (新 DPI, 目标工作区)，直到 tao 把窗口挪过去后清掉。
static PENDING_DPI_TARGET: Mutex<Option<(u32, Option<RectI>)>> = Mutex::new(None);

pub fn note_dpi_target(dpi: u32, work: Option<RectI>) {
    *PENDING_DPI_TARGET.lock().unwrap() = Some((dpi.max(96), work));
}

fn peek_dpi_target() -> Option<(u32, Option<RectI>)> {
    *PENDING_DPI_TARGET.lock().unwrap()
}

fn clear_dpi_target() {
    *PENDING_DPI_TARGET.lock().unwrap() = None;
}

/// 一次换算要用的 (DPI, 工作区)：待处理的目标屏幕优先，其次窗口当前所在屏幕。
pub fn resolve_min_track_inputs(
    window_dpi: u32,
    window_work: Option<RectI>,
    pending: Option<(u32, Option<RectI>)>,
) -> (u32, Option<RectI>) {
    match pending {
        Some((dpi, Some(work))) => (dpi.max(96), Some(work)),
        /* 只有 DPI 没有工作区（MonitorFromRect 失败）：比例用新的，工作区退回当前屏幕 */
        Some((dpi, None)) => (dpi.max(96), window_work),
        None => (window_dpi.max(96), window_work),
    }
}

pub fn dpi_scale(dpi: u32) -> f64 {
    dpi.max(96) as f64 / 96.0
}

/// 最小跟踪尺寸（物理 px）：可见内容 800x600 CSS × dpr + 2×padding（透明窗），
/// 再**限制在当前屏幕工作区内** —— 否则 1366x768@125% 上 820 物理 px 的最小高度
/// 永远放不进 728 的工作区，窗口底部内容被裁掉且无法调整（#15 的根因）。
///
/// * css 模式：padding 恒按 28 CSS 基线计算（即使当前最大化/贴墙 padding 显示为 0），
///   保证还原后的可见内容不小于 800×600；
/// * dwm/native：padding=0，minTrack = 800×600 × dpr；
/// * work = None / 非正尺寸：不设上限（取不到显示器信息时保持旧行为）。
pub fn min_track_size(transparent: bool, dpi: u32, work: Option<RectI>) -> (i32, i32) {
    let scale = dpi_scale(dpi);
    let padding_physical = if transparent {
        FRAME_PADDING_CSS * scale
    } else {
        0.0
    };
    let raw_w = (CONTENT_MIN_CSS_WIDTH * scale + padding_physical * 2.0).round() as i32;
    let raw_h = (CONTENT_MIN_CSS_HEIGHT * scale + padding_physical * 2.0).round() as i32;
    let work = work.filter(|w| w.w > 0 && w.h > 0);
    let Some(work) = work else {
        return (raw_w.max(MIN_TRACK_FLOOR_W), raw_h.max(MIN_TRACK_FLOOR_H));
    };
    let cap_w = work.w.max(1);
    let cap_h = work.h.max(1);
    let floor_w = MIN_TRACK_FLOOR_W.min(cap_w);
    let floor_h = MIN_TRACK_FLOOR_H.min(cap_h);
    (raw_w.min(cap_w).max(floor_w), raw_h.min(cap_h).max(floor_h))
}

/// 把窗口矩形（物理 px）放进工作区，返回 (x, y, w, h)。
///
/// * 尺寸：不小于最小跟踪尺寸，不大于工作区（工作区比最小尺寸还小 → 以工作区为准）；
/// * 位置：center = true 时在工作区内居中（首次显示）；否则保持当前位置，
///   但整窗必须落在工作区内（拔掉副屏后的系统还原、跨屏 DPI 变化都走这条）。
pub fn fit_to_work(
    desired: (i32, i32),
    current: Option<(i32, i32)>,
    work: RectI,
    min: (i32, i32),
    center: bool,
) -> (i32, i32, i32, i32) {
    let (desired_w, desired_h) = desired;
    if work.w <= 0 || work.h <= 0 {
        let (x, y) = current.unwrap_or((0, 0));
        return (x, y, desired_w.max(1), desired_h.max(1));
    }
    let cap_w = work.w.max(1);
    let cap_h = work.h.max(1);
    let min_w = min.0.max(1).min(cap_w);
    let min_h = min.1.max(1).min(cap_h);
    let w = desired_w.max(min_w).min(cap_w);
    let h = desired_h.max(min_h).min(cap_h);
    let (mut x, mut y) = match current {
        Some((cx, cy)) if !center => (cx, cy),
        _ => (work.x + (work.w - w) / 2, work.y + (work.h - h) / 2),
    };
    let max_x = (work.x + work.w - w).max(work.x);
    let max_y = (work.y + work.h - h).max(work.y);
    x = x.clamp(work.x, max_x);
    y = y.clamp(work.y, max_y);
    (x, y, w, h)
}

// ---------------------------------------------------------------------------
// Win32：工作区探测与套用
// ---------------------------------------------------------------------------

fn work_area_of(monitor: HMONITOR) -> Option<RectI> {
    if monitor.is_null() {
        return None;
    }
    unsafe {
        let mut info: MONITORINFO = std::mem::zeroed();
        info.cbSize = std::mem::size_of::<MONITORINFO>() as u32;
        if GetMonitorInfoW(monitor, &mut info) == 0 {
            return None;
        }
        let work = RectI::from_win32(&info.rcWork);
        if work.w > 0 && work.h > 0 {
            Some(work)
        } else {
            None
        }
    }
}

/// 窗口当前所在显示器的工作区（物理 px，不含任务栏）。
pub fn monitor_work_area(hwnd: HWND) -> Option<RectI> {
    if hwnd.is_null() {
        return None;
    }
    unsafe { work_area_of(MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)) }
}

/// 某个屏幕矩形所在显示器的工作区（WM_DPICHANGED 的建议矩形 → 目标屏幕）。
pub fn monitor_work_area_for_rect(rect: RectI) -> Option<RectI> {
    let win = RECT {
        left: rect.x,
        top: rect.y,
        right: rect.x.saturating_add(rect.w),
        bottom: rect.y.saturating_add(rect.h),
    };
    unsafe { work_area_of(MonitorFromRect(&win, MONITOR_DEFAULTTONEAREST)) }
}

pub fn window_rect(hwnd: HWND) -> Option<RectI> {
    if hwnd.is_null() {
        return None;
    }
    let mut rect: RECT = unsafe { std::mem::zeroed() };
    if unsafe { GetWindowRect(hwnd, &mut rect) } == 0 {
        return None;
    }
    let out = RectI::from_win32(&rect);
    if out.w > 0 && out.h > 0 {
        Some(out)
    } else {
        None
    }
}

fn apply_window_rect(hwnd: HWND, rect: (i32, i32, i32, i32)) {
    unsafe {
        SetWindowPos(
            hwnd,
            std::ptr::null_mut(),
            rect.0,
            rect.1,
            rect.2,
            rect.3,
            SWP_NOZORDER | SWP_NOACTIVATE | SWP_NOOWNERZORDER,
        );
    }
}

/// 普通态窗口落进工作区（首次显示 / 托盘还原 / 跨屏 DPI 变化后调用）。
///
/// * 最大化（IsZoomed）与拖动中（WM_ENTERSIZEMOVE）一律不碰：那是系统的语义；
/// * 首次显示 center = true（在工作区居中）；还原/跨屏 center = false（保留用户摆放）；
/// * 返回是否真的移动/缩放过（日志与验收据此判断）。
pub fn ensure_normal_window_in_work_area(
    state: &Arc<WindowFrameState>,
    hwnd: HWND,
    center: bool,
    reason: &'static str,
) -> bool {
    if hwnd.is_null() || state.in_size_move.load(Ordering::SeqCst) {
        return false;
    }
    if unsafe { IsZoomed(hwnd) } != 0 {
        return false;
    }
    let Some(current) = window_rect(hwnd) else {
        return false;
    };
    let Some(work) = monitor_work_area(hwnd) else {
        return false;
    };
    let dpi = unsafe { GetDpiForWindow(hwnd) }.max(96);
    let min = min_track_size(state.cfg.transparent(), dpi, Some(work));
    let fitted = fit_to_work(
        (current.w, current.h),
        Some((current.x, current.y)),
        work,
        min,
        center,
    );
    if fitted == (current.x, current.y, current.w, current.h) {
        return false;
    }
    apply_window_rect(hwnd, fitted);
    log::info!(
        "[qio] window-frame 窗口落进工作区 reason={reason} center={center} dpi={dpi} work={}x{}+{}+{} before={}x{}+{}+{} after={}x{}+{}+{}",
        work.w, work.h, work.x, work.y,
        current.w, current.h, current.x, current.y,
        fitted.2, fitted.3, fitted.0, fitted.1
    );
    true
}

/// WM_GETMINMAXINFO：最小窗口 = 可见内容 800x600 CSS × dpr + 2×padding 物理，
/// 并限制在当前（或 WM_DPICHANGED 指定的目标）显示器工作区内。
fn apply_min_track_size(state: &Arc<WindowFrameState>, hwnd: HWND, lparam: LPARAM) {
    if lparam == 0 {
        return;
    }
    let (dpi, work) = resolve_min_track_inputs(
        unsafe { GetDpiForWindow(hwnd) },
        monitor_work_area(hwnd),
        peek_dpi_target(),
    );
    let (min_w, min_h) = min_track_size(state.cfg.transparent(), dpi, work);
    let info = unsafe { &mut *(lparam as *mut MINMAXINFO) };
    info.ptMinTrackSize = POINT {
        x: min_w.max(1),
        y: min_h.max(1),
    };
    log::debug!(
        "[qio] window-frame WM_GETMINMAXINFO dpi={dpi} scale={:.2} work={:?} minTrack={}x{}",
        dpi_scale(dpi),
        work,
        min_w,
        min_h
    );
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::window_frame::config::FrameMode;

    fn rect(x: i32, y: i32, w: i32, h: i32) -> RectI {
        RectI { x, y, w, h }
    }

    /// 1366x768 @125% 的典型工作区（任务栏 40 物理 px）：#15 的复现场景。
    fn work_1366x768_at_125() -> RectI {
        rect(0, 0, 1366, 728)
    }

    #[test]
    fn min_track_follows_dpi() {
        assert_eq!(min_track_size(true, 96, None), (856, 656));
        assert_eq!(min_track_size(true, 120, None), (1070, 820));
        assert_eq!(min_track_size(true, 192, None), (1712, 1312));
        // native/dwm：没有透明留白，最小值就是可见内容
        assert_eq!(min_track_size(false, 96, None), (800, 600));
        assert_eq!(min_track_size(false, 192, None), (1600, 1200));
    }

    #[test]
    fn min_track_rule_matches_frame_mode() {
        assert!(
            min_track_size(FrameMode::Css != FrameMode::Native, 120, None).0
                > min_track_size(false, 120, None).0
        );
    }

    /// #15 的核心：最小尺寸不允许超过当前屏幕的工作区，否则 1366x768@125% 上
    /// 820 物理 px 的最小高度永远放不进 728 的工作区（窗口被裁掉/无法完整显示）。
    #[test]
    fn min_track_clamps_to_small_work_area() {
        assert_eq!(min_track_size(true, 120, Some(work_1366x768_at_125())), (1070, 728));
        assert_eq!(min_track_size(true, 96, Some(rect(0, 0, 1000, 600))), (856, 600));
        // 工作区比内容还宽但更矮：只压高度
        assert_eq!(min_track_size(true, 96, Some(rect(0, 0, 1920, 500))), (856, 500));
    }

    #[test]
    fn min_track_keeps_usable_floor_when_work_area_is_tiny() {
        // 荒谬的小工作区（远程会话/极小分辨率）也不能把下限压成 0
        assert_eq!(min_track_size(true, 96, Some(rect(0, 0, 280, 180))), (280, 180));
    }

    #[test]
    fn min_track_ignores_invalid_work_area() {
        assert_eq!(min_track_size(true, 120, Some(rect(0, 0, 0, 0))), (1070, 820));
        assert_eq!(min_track_size(true, 120, Some(rect(0, 0, -100, -100))), (1070, 820));
    }

    /// 800x600 CSS 内容 + 28px 四边留白 → 856x656（100%）；1366x768@125% 的工作区
    /// 只能给出 526 CSS 内容高度 —— 这个数字写进 #15 的验收，前端必须在这条高度上可用。
    #[test]
    fn content_height_on_1366x768_at_125_percent() {
        let work = work_1366x768_at_125();
        let (_, min_h) = min_track_size(true, 120, Some(work));
        assert_eq!(min_h, 728);
        let padding = FRAME_PADDING_CSS * 1.25;
        let content_css = (min_h as f64 - padding * 2.0) / 1.25;
        assert!((content_css - 526.4).abs() < 0.5, "content_css={content_css}");
    }

    #[test]
    fn initial_window_centers_when_it_fits() {
        let work = rect(0, 0, 1920, 1040);
        // 1200x800 CSS @100%
        assert_eq!(
            fit_to_work((1200, 800), None, work, (856, 656), true),
            (360, 120, 1200, 800)
        );
        // 带偏移的工作区（副屏）：居中相对工作区，而不是相对虚拟桌面原点
        assert_eq!(
            fit_to_work((1200, 800), None, rect(1920, 0, 1920, 1040), (856, 656), true),
            (2280, 120, 1200, 800)
        );
    }

    #[test]
    fn initial_window_fits_1366x768_at_125_percent() {
        let work = work_1366x768_at_125();
        let (min_w, min_h) = min_track_size(true, 120, Some(work));
        let fitted = fit_to_work((1500, 1000), None, work, (min_w, min_h), true);
        // 整窗落进工作区（宽高都不超过工作区），并居中
        assert_eq!(fitted, (0, 0, 1366, 728));
        assert!(fitted.2 <= work.w && fitted.3 <= work.h);
        // 内容区仍大于 500 CSS px 高：前端顶栏/滚动区在这条高度上可用
        let padding = FRAME_PADDING_CSS * 1.25;
        let content_css = (fitted.3 as f64 - padding * 2.0) / 1.25;
        assert!(content_css > 500.0, "content_css={content_css}");
    }

    #[test]
    fn restore_keeps_position_but_pulls_offscreen_window_back() {
        let work = rect(0, 0, 1920, 1040);
        let min = (856, 656);
        // 已经在工作区内：原样不动（系统还原不该挪用户摆好的窗口）
        assert_eq!(
            fit_to_work((1200, 800), Some((100, 80)), work, min, false),
            (100, 80, 1200, 800)
        );
        // 完全在屏外（拔掉副屏后系统还原）：整块拉回工作区
        assert_eq!(
            fit_to_work((1200, 800), Some((-2000, 5000)), work, min, false),
            (0, 240, 1200, 800)
        );
        // 只压尺寸：比工作区大的旧尺寸会缩到工作区
        assert_eq!(
            fit_to_work((3000, 2000), Some((0, 0)), work, min, false),
            (0, 0, 1920, 1040)
        );
    }

    /// DPI 跨屏：Windows 给的 suggested rect 属于新屏幕，必须按**新屏幕**工作区重新钳制，
    /// 否则 150% 的 2000x1000 会跨出 1600x860 的副屏。
    #[test]
    fn dpi_change_clamps_to_target_screen_work_area() {
        let target_work = rect(1920, 0, 1600, 860);
        let (min_w, min_h) = min_track_size(true, 144, Some(target_work));
        // 144 dpi = 1.5：内容 800x600 CSS → 1200x900，+ 2×42 padding → 1284x984；高度被 860 压住
        assert_eq!((min_w, min_h), (1284, 860));
        let fitted = fit_to_work((2000, 1000), Some((1900, -100)), target_work, (min_w, min_h), false);
        assert_eq!(fitted, (1920, 0, 1600, 860));
    }

    /// WM_DPICHANGED 记下的目标屏幕优先于「当前窗口所在屏幕」：消息到达时窗口可能还在旧屏上。
    #[test]
    fn min_track_prefers_pending_dpi_target() {
        let target = Some((144, Some(rect(1920, 0, 1600, 860))));
        assert_eq!(
            resolve_min_track_inputs(96, Some(rect(0, 0, 1920, 1040)), target),
            (144, Some(rect(1920, 0, 1600, 860)))
        );
        // 没有待处理目标时用窗口当前所在屏幕
        assert_eq!(
            resolve_min_track_inputs(120, Some(rect(0, 0, 1366, 728)), None),
            (120, Some(rect(0, 0, 1366, 728)))
        );
        // 目标只有 DPI、没有工作区（取不到 monitor）：DPR 用新的，工作区退回当前
        assert_eq!(
            resolve_min_track_inputs(96, Some(rect(0, 0, 1920, 1040)), Some((144, None))),
            (144, Some(rect(0, 0, 1920, 1040)))
        );
    }
}