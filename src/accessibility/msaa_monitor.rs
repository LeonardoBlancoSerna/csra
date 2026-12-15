use super::{
    msaa::{read_accessible_details, AccessibleDetails},
    provider::{self, Provider},
};
use once_cell::sync::Lazy;
use pyo3::prelude::*;
use std::{
    collections::HashMap,
    sync::{
        atomic::{AtomicU32, AtomicUsize, Ordering},
        mpsc::{sync_channel, SyncSender},
        Mutex,
    },
    thread::{self, JoinHandle},
    time::Duration,
};
use windows::{
    core::VARIANT,
    Win32::{
        Foundation::{HWND, LPARAM, WPARAM},
        System::{
            Com::{CoInitializeEx, CoUninitialize, COINIT_MULTITHREADED},
            Threading::GetCurrentThreadId,
        },
        UI::{
            Accessibility::{
                AccessibleObjectFromEvent, IAccessible, SetWinEventHook, UnhookWinEvent,
                HWINEVENTHOOK,
            },
            WindowsAndMessaging::{
                DispatchMessageW, GetMessageW, PeekMessageW, PostThreadMessageW, TranslateMessage,
                EVENT_OBJECT_FOCUS, EVENT_OBJECT_SELECTION, EVENT_OBJECT_VALUECHANGE, MSG,
                PM_NOREMOVE, WINEVENT_OUTOFCONTEXT, WM_QUIT,
            },
        },
    },
};

const STARTUP_TIMEOUT: Duration = Duration::from_secs(5);
const FIRST_EVENT_GRACE: Duration = Duration::from_millis(80);

static NEXT_CALLBACK_ID: AtomicUsize = AtomicUsize::new(1);
static CALLBACKS: Lazy<Mutex<HashMap<usize, PyObject>>> = Lazy::new(|| Mutex::new(HashMap::new()));
static HOOK_CALLBACKS: Lazy<Mutex<HashMap<isize, usize>>> =
    Lazy::new(|| Mutex::new(HashMap::new()));

pub(crate) struct MsaaEventMonitor {
    callback_id: usize,
    thread_id: u32,
    thread: Option<JoinHandle<std::result::Result<(), String>>>,
}

impl MsaaEventMonitor {
    pub(crate) fn start(callback: PyObject) -> std::result::Result<Self, String> {
        let callback_id = NEXT_CALLBACK_ID.fetch_add(1, Ordering::Relaxed);
        CALLBACKS
            .lock()
            .map_err(|_| "MSAA callback registry is locked".to_string())?
            .insert(callback_id, callback);

        let (ready_tx, ready_rx) = sync_channel(1);
        let thread_id = std::sync::Arc::new(AtomicU32::new(0));
        let thread_id_for_worker = thread_id.clone();
        let thread = match thread::Builder::new()
            .name("CSRA-MSAA-events".to_string())
            .spawn(move || run_monitor(callback_id, ready_tx, thread_id_for_worker))
        {
            Ok(thread) => thread,
            Err(error) => {
                remove_callback(callback_id);
                return Err(format!("Could not start MSAA event monitor: {error}"));
            }
        };

        match ready_rx.recv_timeout(STARTUP_TIMEOUT) {
            Ok(Ok(thread_id)) => Ok(Self {
                callback_id,
                thread_id,
                thread: Some(thread),
            }),
            Ok(Err(error)) => {
                let _ = thread.join();
                remove_callback(callback_id);
                Err(error)
            }
            Err(error) => {
                let thread_id = thread_id.load(Ordering::Acquire);
                if thread_id != 0 {
                    unsafe {
                        let _ = PostThreadMessageW(thread_id, WM_QUIT, WPARAM(0), LPARAM(0));
                    }
                }
                let _ = thread.join();
                remove_callback(callback_id);
                Err(format!("Timed out starting MSAA event monitor: {error}"))
            }
        }
    }

    pub(crate) fn stop(mut self) -> std::result::Result<(), String> {
        let post_result =
            unsafe { PostThreadMessageW(self.thread_id, WM_QUIT, WPARAM(0), LPARAM(0)) }
                .map_err(|error| format!("Could not stop MSAA event monitor: {error}"));
        let join_result = self.thread.take().map_or_else(
            || Err("MSAA monitor thread was already joined".to_string()),
            |thread| {
                thread
                    .join()
                    .map_err(|_| "MSAA event monitor thread panicked".to_string())
            },
        );
        remove_callback(self.callback_id);
        match (post_result, join_result) {
            (Err(error), _) => Err(error),
            (_, Err(error)) => Err(error),
            (Ok(()), Ok(result)) => result,
        }
    }
}

impl Drop for MsaaEventMonitor {
    fn drop(&mut self) {
        if let Some(thread) = self.thread.take() {
            unsafe {
                let _ = PostThreadMessageW(self.thread_id, WM_QUIT, WPARAM(0), LPARAM(0));
            }
            let _ = thread.join();
            remove_callback(self.callback_id);
        }
    }
}

fn remove_callback(callback_id: usize) {
    Python::with_gil(|_| match CALLBACKS.lock() {
        Ok(mut callbacks) => {
            callbacks.remove(&callback_id);
        }
        Err(_) => eprintln!("Could not remove MSAA callback: callback registry is locked"),
    });
}

fn run_monitor(
    callback_id: usize,
    ready: SyncSender<std::result::Result<u32, String>>,
    thread_id_atomic: std::sync::Arc<AtomicU32>,
) -> std::result::Result<(), String> {
    let com_result = unsafe { CoInitializeEx(None, COINIT_MULTITHREADED) }.ok();
    if let Err(error) = com_result {
        let message = format!("Could not initialize COM for MSAA events: {error}");
        let _ = ready.send(Err(message.clone()));
        return Err(message);
    }

    let result = run_message_loop(callback_id, ready, thread_id_atomic);
    unsafe { CoUninitialize() };
    result
}

fn run_message_loop(
    callback_id: usize,
    ready: SyncSender<std::result::Result<u32, String>>,
    thread_id_atomic: std::sync::Arc<AtomicU32>,
) -> std::result::Result<(), String> {
    let mut message = MSG::default();
    unsafe {
        let _ = PeekMessageW(&mut message, HWND::default(), 0, 0, PM_NOREMOVE);
    }
    let thread_id = unsafe { GetCurrentThreadId() };
    thread_id_atomic.store(thread_id, Ordering::Release);

    let mut hooks = Vec::new();
    for event in [
        EVENT_OBJECT_FOCUS,
        EVENT_OBJECT_VALUECHANGE,
        EVENT_OBJECT_SELECTION,
    ] {
        let hook = unsafe {
            SetWinEventHook(
                event,
                event,
                windows::Win32::Foundation::HMODULE::default(),
                Some(handle_win_event),
                0,
                0,
                WINEVENT_OUTOFCONTEXT,
            )
        };
        if hook.is_invalid() {
            let cleanup = unregister_hooks(&hooks).err();
            let error = match cleanup {
                Some(cleanup) => {
                    format!("Could not register MSAA event hook for event {event}; {cleanup}")
                }
                None => format!("Could not register MSAA event hook for event {event}"),
            };
            let _ = ready.send(Err(error.clone()));
            return Err(error);
        }
        if let Ok(mut callback_map) = HOOK_CALLBACKS.lock() {
            callback_map.insert(hook.0 as isize, callback_id);
        } else {
            let unhooked = unsafe { UnhookWinEvent(hook) }.as_bool();
            let cleanup = unregister_hooks(&hooks).err();
            let mut error = "MSAA event hook registry is locked".to_string();
            if !unhooked {
                error.push_str("; failed to remove partially registered hook");
            }
            if let Some(cleanup) = cleanup {
                error.push_str(&format!("; {cleanup}"));
            }
            let _ = ready.send(Err(error.clone()));
            return Err(error);
        }
        hooks.push(hook);
    }

    if ready.send(Ok(thread_id)).is_err() {
        let cleanup = unregister_hooks(&hooks).err();
        return Err(match cleanup {
            Some(cleanup) => format!("MSAA event monitor startup was cancelled; {cleanup}"),
            None => "MSAA event monitor startup was cancelled".to_string(),
        });
    }

    let loop_result = loop {
        let result = unsafe { GetMessageW(&mut message, HWND::default(), 0, 0) };
        if result.0 == 0 {
            break Ok(());
        }
        if result.0 == -1 {
            break Err("MSAA event message loop failed".to_string());
        }
        unsafe {
            let _ = TranslateMessage(&message);
            DispatchMessageW(&message);
        }
    };

    let cleanup_result = unregister_hooks(&hooks);
    match (loop_result, cleanup_result) {
        (Err(error), Err(cleanup)) => Err(format!("{error}; {cleanup}")),
        (Err(error), _) => Err(error),
        (Ok(()), Err(error)) => Err(error),
        (Ok(()), Ok(())) => Ok(()),
    }
}

fn unregister_hooks(hooks: &[HWINEVENTHOOK]) -> std::result::Result<(), String> {
    let mut errors = Vec::new();
    for hook in hooks {
        match HOOK_CALLBACKS.lock() {
            Ok(mut callback_map) => {
                callback_map.remove(&(hook.0 as isize));
            }
            Err(_) => errors.push("MSAA event hook registry is locked".to_string()),
        }
        if !unsafe { UnhookWinEvent(*hook) }.as_bool() {
            errors.push("Could not remove an MSAA event hook".to_string());
        }
    }
    if errors.is_empty() {
        Ok(())
    } else {
        Err(errors.join("; "))
    }
}

unsafe extern "system" fn handle_win_event(
    hook: HWINEVENTHOOK,
    event: u32,
    hwnd: HWND,
    object_id: i32,
    child_id: i32,
    _event_thread: u32,
    _event_time: u32,
) {
    if hwnd.is_invalid()
        || !matches!(
            event,
            EVENT_OBJECT_FOCUS | EVENT_OBJECT_VALUECHANGE | EVENT_OBJECT_SELECTION
        )
    {
        return;
    }
    let callback_id = match HOOK_CALLBACKS
        .lock()
        .ok()
        .and_then(|callbacks| callbacks.get(&(hook.0 as isize)).copied())
    {
        Some(callback_id) => callback_id,
        None => return,
    };
    if provider::current_provider(hwnd) != Some(Provider::Msaa) {
        thread::sleep(FIRST_EVENT_GRACE);
        if provider::current_provider(hwnd) == Some(Provider::Uia)
            || provider::current_provider(hwnd) == Some(Provider::JavaAccessBridge)
            || provider::was_recently_released(hwnd, Provider::Uia)
        {
            return;
        }
    }
    if !provider::claim_window(hwnd, Provider::Msaa) {
        return;
    }

    let mut accessible: Option<IAccessible> = None;
    let mut child = VARIANT::new();
    if AccessibleObjectFromEvent(
        hwnd,
        object_id as u32,
        child_id as u32,
        &mut accessible,
        &mut child,
    )
    .is_err()
    {
        return;
    }
    let Some(accessible) = accessible else {
        return;
    };
    let Some(details) = read_accessible_details(&accessible, &child) else {
        return;
    };
    if event != EVENT_OBJECT_FOCUS && details.protected {
        return;
    }
    let Some(description) = describe_event(&details, event) else {
        return;
    };
    let role = details.role.unwrap_or("element");
    let editable = matches!(role, "text" | "combobox");

    Python::with_gil(|py| {
        let callback = CALLBACKS.lock().ok().and_then(|callbacks| {
            callbacks
                .get(&callback_id)
                .map(|callback| callback.clone_ref(py))
        });
        if let Some(callback) = callback {
            if let Err(error) = callback.call1(py, (description, details.protected, role, editable))
            {
                error.print(py);
            }
        }
    });
}

fn describe_event(details: &AccessibleDetails, event: u32) -> Option<String> {
    if details.protected {
        return (event == EVENT_OBJECT_FOCUS).then(|| "protected field".to_string());
    }
    let role = details.role.unwrap_or("element");
    if event == EVENT_OBJECT_VALUECHANGE {
        return details
            .value
            .as_ref()
            .map(|value| format!("{role}: {value}"));
    }

    let mut parts = Vec::new();
    if let Some(name) = details.name.as_ref() {
        parts.push(name.clone());
    }
    if let Some(role) = details.role {
        parts.push(role.to_string());
    }
    if let Some(value) = details.value.as_ref() {
        parts.push(format!("value: {value}"));
    }
    if let Some(description) = details.description.as_ref() {
        parts.push(description.clone());
    }
    if let Some(shortcut) = details.shortcut.as_ref() {
        parts.push(format!("shortcut: {shortcut}"));
    }
    (!parts.is_empty()).then(|| parts.join(" "))
}

#[cfg(test)]
mod tests {
    use super::{describe_event, AccessibleDetails, MsaaEventMonitor, Provider};
    use pyo3::{
        prelude::*,
        types::{PyCFunction, PyDict, PyTuple},
    };
    use std::{
        sync::{
            atomic::{AtomicU32, Ordering},
            mpsc, Arc,
        },
        thread::{self, JoinHandle},
        time::Duration,
    };
    use windows::{
        core::w,
        Win32::{
            Foundation::{HINSTANCE, HWND, LPARAM, WPARAM},
            System::Com::{CoInitializeEx, CoUninitialize, COINIT_APARTMENTTHREADED},
            System::Threading::GetCurrentThreadId,
            UI::{
                Accessibility::NotifyWinEvent,
                WindowsAndMessaging::{
                    CreateWindowExW, DestroyWindow, DispatchMessageW, GetMessageW, PeekMessageW,
                    PostThreadMessageW, SetWindowTextW, TranslateMessage, CHILDID_SELF,
                    ES_PASSWORD, EVENT_OBJECT_FOCUS, EVENT_OBJECT_SELECTION,
                    EVENT_OBJECT_VALUECHANGE, HMENU, MSG, OBJID_CLIENT, PM_NOREMOVE,
                    WINDOW_EX_STYLE, WINDOW_STYLE, WM_QUIT, WS_BORDER, WS_CHILD,
                    WS_OVERLAPPEDWINDOW, WS_VISIBLE,
                },
            },
        },
    };

    #[test]
    fn msaa_event_formatting_does_not_expose_protected_values() {
        let details = AccessibleDetails {
            name: Some("Password".to_string()),
            description: None,
            value: None,
            shortcut: None,
            role: Some("text"),
            protected: true,
        };

        assert_eq!(
            describe_event(&details, EVENT_OBJECT_FOCUS).as_deref(),
            Some("protected field")
        );
        assert_eq!(describe_event(&details, EVENT_OBJECT_VALUECHANGE), None);
    }

    #[test]
    fn value_change_events_announce_only_the_current_value_and_role() {
        let details = AccessibleDetails {
            name: Some("Volume".to_string()),
            description: Some("System volume".to_string()),
            value: Some("35".to_string()),
            shortcut: None,
            role: Some("slider"),
            protected: false,
        };

        assert_eq!(
            describe_event(&details, EVENT_OBJECT_VALUECHANGE).as_deref(),
            Some("slider: 35")
        );
    }

    struct MsaaTestWindows {
        parent: HWND,
        button: HWND,
        edit: HWND,
        password: HWND,
        thread_id: u32,
        thread: Option<JoinHandle<()>>,
    }

    impl Drop for MsaaTestWindows {
        fn drop(&mut self) {
            super::provider::release_window(self.parent, Provider::Msaa);
            unsafe {
                let _ = PostThreadMessageW(self.thread_id, WM_QUIT, WPARAM(0), LPARAM(0));
            }
            if let Some(thread) = self.thread.take() {
                if thread.join().is_err() {
                    eprintln!("MSAA test window thread panicked");
                }
            }
        }
    }

    fn create_msaa_test_windows() -> std::result::Result<MsaaTestWindows, String> {
        let (ready_tx, ready_rx) = mpsc::sync_channel(1);
        let thread_id = Arc::new(AtomicU32::new(0));
        let thread_id_for_worker = thread_id.clone();
        let thread = thread::Builder::new()
            .name("CSRA-MSAA-test-window".to_string())
            .spawn(move || {
                let com = unsafe { CoInitializeEx(None, COINIT_APARTMENTTHREADED) }.ok();
                if let Err(error) = com {
                    let _ = ready_tx.send(Err(error.to_string()));
                    return;
                }

                let mut message = MSG::default();
                unsafe {
                    let _ = PeekMessageW(&mut message, HWND::default(), 0, 0, PM_NOREMOVE);
                }
                let current_thread_id = unsafe { GetCurrentThreadId() };
                thread_id_for_worker.store(current_thread_id, Ordering::Release);
                let created = unsafe { create_native_controls() };
                let (parent, button, edit, password) = match created {
                    Ok(controls) => controls,
                    Err(error) => {
                        let _ = ready_tx.send(Err(error.to_string()));
                        unsafe { CoUninitialize() };
                        return;
                    }
                };
                let handles = (
                    parent.0 as isize,
                    button.0 as isize,
                    edit.0 as isize,
                    password.0 as isize,
                    current_thread_id,
                );
                if ready_tx.send(Ok(handles)).is_ok() {
                    loop {
                        let result = unsafe { GetMessageW(&mut message, HWND::default(), 0, 0) };
                        if result.0 <= 0 {
                            break;
                        }
                        unsafe {
                            let _ = TranslateMessage(&message);
                            DispatchMessageW(&message);
                        }
                    }
                }
                unsafe {
                    let _ = DestroyWindow(parent);
                    CoUninitialize();
                }
            })
            .map_err(|error| format!("Could not start MSAA test window: {error}"))?;

        match ready_rx.recv_timeout(Duration::from_secs(5)) {
            Ok(Ok((parent, button, edit, password, thread_id))) => Ok(MsaaTestWindows {
                parent: hwnd_from_raw(parent),
                button: hwnd_from_raw(button),
                edit: hwnd_from_raw(edit),
                password: hwnd_from_raw(password),
                thread_id,
                thread: Some(thread),
            }),
            Ok(Err(error)) => {
                let _ = thread.join();
                Err(format!("Could not create MSAA test controls: {error}"))
            }
            Err(error) => {
                let thread_id = thread_id.load(Ordering::Acquire);
                if thread_id != 0 {
                    unsafe {
                        let _ = PostThreadMessageW(thread_id, WM_QUIT, WPARAM(0), LPARAM(0));
                    }
                }
                let _ = thread.join();
                Err(format!("Timed out creating MSAA test controls: {error}"))
            }
        }
    }

    unsafe fn create_native_controls() -> windows::core::Result<(HWND, HWND, HWND, HWND)> {
        let parent = CreateWindowExW(
            WINDOW_EX_STYLE::default(),
            w!("STATIC"),
            w!("CSRA MSAA integration host"),
            WS_OVERLAPPEDWINDOW,
            0,
            0,
            320,
            200,
            HWND::default(),
            HMENU::default(),
            HINSTANCE::default(),
            None,
        )?;
        let controls = (|| {
            let button = CreateWindowExW(
                WINDOW_EX_STYLE::default(),
                w!("BUTTON"),
                w!("CSRA MSAA fixture button"),
                WS_CHILD | WS_VISIBLE,
                0,
                0,
                120,
                32,
                parent,
                HMENU::default(),
                HINSTANCE::default(),
                None,
            )?;
            let edit = CreateWindowExW(
                WINDOW_EX_STYLE::default(),
                w!("EDIT"),
                w!(""),
                WS_CHILD | WS_VISIBLE | WS_BORDER,
                0,
                40,
                160,
                28,
                parent,
                HMENU::default(),
                HINSTANCE::default(),
                None,
            )?;
            let password = CreateWindowExW(
                WINDOW_EX_STYLE::default(),
                w!("EDIT"),
                w!(""),
                WS_CHILD | WS_VISIBLE | WS_BORDER | WINDOW_STYLE(ES_PASSWORD as u32),
                0,
                80,
                160,
                28,
                parent,
                HMENU::default(),
                HINSTANCE::default(),
                None,
            )?;
            SetWindowTextW(edit, w!("fixture value"))?;
            SetWindowTextW(password, w!("sensitive-fixture-value"))?;
            Ok((parent, button, edit, password))
        })();
        if controls.is_err() {
            let _ = DestroyWindow(parent);
        }
        controls
    }

    fn hwnd_from_raw(raw: isize) -> HWND {
        HWND(raw as *mut std::ffi::c_void)
    }

    fn send_event(hwnd: HWND, event: u32) {
        unsafe {
            NotifyWinEvent(event, hwnd, OBJID_CLIENT.0, CHILDID_SELF as i32);
        }
    }

    fn make_test_callback() -> (PyObject, mpsc::Receiver<(String, bool, String, bool)>) {
        pyo3::prepare_freethreaded_python();
        let (sender, receiver) = mpsc::channel();
        let callback = Python::with_gil(|py| {
            PyCFunction::new_closure_bound(
                py,
                None,
                None,
                move |args: &Bound<'_, PyTuple>,
                      _kwargs: Option<&Bound<'_, PyDict>>|
                      -> PyResult<()> {
                    let event = args.extract::<(String, bool, String, bool)>()?;
                    sender.send(event).map_err(|error| {
                        pyo3::exceptions::PyRuntimeError::new_err(error.to_string())
                    })?;
                    Ok(())
                },
            )
            .map(|callback| callback.into_any().unbind())
        })
        .expect("create Python event callback");
        (callback, receiver)
    }

    fn receive_event(
        receiver: &mpsc::Receiver<(String, bool, String, bool)>,
    ) -> (String, bool, String, bool) {
        receiver
            .recv_timeout(Duration::from_secs(5))
            .expect("MSAA monitor should dispatch the event")
    }

    #[test]
    #[ignore = "requires a Windows desktop capable of creating native controls and WinEvent hooks"]
    fn win_event_monitor_dispatches_native_events_and_unhooks_on_stop() {
        let windows = create_msaa_test_windows().expect("create native MSAA test controls");
        let (callback, receiver) = make_test_callback();
        let monitor = MsaaEventMonitor::start(callback).expect("start MSAA event monitor");

        send_event(windows.button, EVENT_OBJECT_FOCUS);
        let (description, protected, role, editable) = receive_event(&receiver);
        assert!(description.contains("CSRA MSAA fixture button"));
        assert!(!protected);
        assert_eq!(role, "button");
        assert!(!editable);

        send_event(windows.edit, EVENT_OBJECT_VALUECHANGE);
        let (description, protected, role, editable) = receive_event(&receiver);
        assert!(description.contains("fixture value"));
        assert!(!protected);
        assert_eq!(role, "text");
        assert!(editable);

        send_event(windows.button, EVENT_OBJECT_SELECTION);
        let (description, protected, role, _) = receive_event(&receiver);
        assert!(description.contains("CSRA MSAA fixture button"));
        assert!(!protected);
        assert_eq!(role, "button");

        send_event(windows.password, EVENT_OBJECT_FOCUS);
        let (description, protected, _, _) = receive_event(&receiver);
        assert!(protected);
        assert_eq!(description, "protected field");
        assert!(!description.contains("sensitive-fixture-value"));

        send_event(windows.password, EVENT_OBJECT_VALUECHANGE);
        assert!(receiver.recv_timeout(Duration::from_millis(250)).is_err());

        monitor.stop().expect("stop MSAA event monitor");
        send_event(windows.button, EVENT_OBJECT_FOCUS);
        assert!(receiver.recv_timeout(Duration::from_millis(250)).is_err());
    }
}
