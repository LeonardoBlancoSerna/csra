use once_cell::sync::Lazy;
use std::{
    collections::HashMap,
    sync::Mutex,
    time::{Duration, Instant},
};
use windows::Win32::{
    Foundation::HWND,
    UI::WindowsAndMessaging::{GetAncestor, GetForegroundWindow, GA_ROOT},
};

const MAX_TRACKED_WINDOWS: usize = 1024;
const JAVA_WINDOW_TTL: Duration = Duration::from_secs(5 * 60);

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(crate) enum Provider {
    JavaAccessBridge,
}

// Provider availability is remembered for routing UIA-only features, but it no
// longer grants exclusive ownership of a whole top-level window. Hybrid apps
// can expose different controls through different accessibility providers.
static JAVA_WINDOWS: Lazy<Mutex<HashMap<isize, Instant>>> =
    Lazy::new(|| Mutex::new(HashMap::new()));

pub(crate) fn normalize_window(hwnd: HWND) -> HWND {
    let hwnd = if hwnd.is_invalid() {
        unsafe { GetForegroundWindow() }
    } else {
        hwnd
    };
    if hwnd.is_invalid() {
        return hwnd;
    }
    let root = unsafe { GetAncestor(hwnd, GA_ROOT) };
    if root.is_invalid() {
        hwnd
    } else {
        root
    }
}

pub(crate) fn claim_java_window(hwnd: HWND) -> bool {
    let hwnd = normalize_window(hwnd).0 as isize;
    if hwnd == 0 {
        return false;
    }
    if let Ok(mut windows) = JAVA_WINDOWS.lock() {
        let now = Instant::now();
        windows.retain(|_, seen| now.duration_since(*seen) < JAVA_WINDOW_TTL);
        if !windows.contains_key(&hwnd) && windows.len() >= MAX_TRACKED_WINDOWS {
            if let Some(oldest) = windows
                .iter()
                .min_by_key(|(_, seen)| *seen)
                .map(|(hwnd, _)| *hwnd)
            {
                windows.remove(&oldest);
            }
        }
        windows.insert(hwnd, now);
        true
    } else {
        false
    }
}

pub(crate) fn release_java_window(hwnd: HWND) {
    let hwnd = normalize_window(hwnd).0 as isize;
    if hwnd != 0 {
        if let Ok(mut windows) = JAVA_WINDOWS.lock() {
            windows.remove(&hwnd);
        }
    }
}

pub(crate) fn current_provider(hwnd: HWND) -> Option<Provider> {
    let hwnd = normalize_window(hwnd).0 as isize;
    if hwnd == 0 {
        return None;
    }
    JAVA_WINDOWS.lock().ok().and_then(|mut windows| {
        let now = Instant::now();
        windows.retain(|_, seen| now.duration_since(*seen) < JAVA_WINDOW_TTL);
        windows.get_mut(&hwnd).map(|seen| {
            *seen = now;
            Provider::JavaAccessBridge
        })
    })
}

pub(crate) fn foreground_is_non_uia() -> bool {
    current_provider(unsafe { GetForegroundWindow() }) == Some(Provider::JavaAccessBridge)
}

pub(crate) fn foreground_is_java_access_bridge() -> bool {
    foreground_is_non_uia()
}
