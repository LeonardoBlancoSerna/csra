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
const PROVIDER_TTL: Duration = Duration::from_secs(5 * 60);
const RELEASE_HANDOFF_TTL: Duration = Duration::from_millis(250);

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(crate) enum Provider {
    Uia,
    Msaa,
    JavaAccessBridge,
}

#[derive(Default)]
struct ProviderRegistry {
    windows: HashMap<isize, (Provider, Instant)>,
    recent_releases: HashMap<isize, (Provider, Instant)>,
}

impl ProviderRegistry {
    fn claim(&mut self, hwnd: isize, provider: Provider, now: Instant) -> Provider {
        self.windows
            .retain(|_, (_, last_seen)| now.duration_since(*last_seen) < PROVIDER_TTL);
        self.recent_releases
            .retain(|_, (_, released_at)| now.duration_since(*released_at) < RELEASE_HANDOFF_TTL);
        if !self.windows.contains_key(&hwnd) && self.windows.len() >= MAX_TRACKED_WINDOWS {
            if let Some(oldest) = self
                .windows
                .iter()
                .min_by_key(|(_, (_, last_seen))| *last_seen)
                .map(|(hwnd, _)| *hwnd)
            {
                self.windows.remove(&oldest);
            }
        }
        self.recent_releases.remove(&hwnd);
        let entry = self.windows.entry(hwnd).or_insert((provider, now));
        entry.1 = now;
        entry.0
    }

    fn claim_java(&mut self, hwnd: isize, now: Instant) {
        self.windows
            .retain(|_, (_, last_seen)| now.duration_since(*last_seen) < PROVIDER_TTL);
        self.recent_releases.remove(&hwnd);
        if !self.windows.contains_key(&hwnd) && self.windows.len() >= MAX_TRACKED_WINDOWS {
            if let Some(oldest) = self
                .windows
                .iter()
                .min_by_key(|(_, (_, last_seen))| *last_seen)
                .map(|(hwnd, _)| *hwnd)
            {
                self.windows.remove(&oldest);
            }
        }
        self.windows.insert(hwnd, (Provider::JavaAccessBridge, now));
    }

    fn current(&mut self, hwnd: isize, now: Instant) -> Option<Provider> {
        self.windows
            .retain(|_, (_, last_seen)| now.duration_since(*last_seen) < PROVIDER_TTL);
        self.windows.get_mut(&hwnd).map(|(provider, last_seen)| {
            *last_seen = now;
            *provider
        })
    }

    fn release(&mut self, hwnd: isize, provider: Provider, now: Instant) {
        if self
            .windows
            .get(&hwnd)
            .map(|(current, _)| *current == provider)
            .unwrap_or(false)
        {
            self.windows.remove(&hwnd);
            if !self.recent_releases.contains_key(&hwnd)
                && self.recent_releases.len() >= MAX_TRACKED_WINDOWS
            {
                if let Some(oldest) = self
                    .recent_releases
                    .iter()
                    .min_by_key(|(_, (_, released_at))| *released_at)
                    .map(|(hwnd, _)| *hwnd)
                {
                    self.recent_releases.remove(&oldest);
                }
            }
            self.recent_releases.insert(hwnd, (provider, now));
        }
        self.recent_releases
            .retain(|_, (_, released_at)| now.duration_since(*released_at) < RELEASE_HANDOFF_TTL);
    }

    fn was_recently_released(&mut self, hwnd: isize, provider: Provider, now: Instant) -> bool {
        self.recent_releases
            .retain(|_, (_, released_at)| now.duration_since(*released_at) < RELEASE_HANDOFF_TTL);
        self.recent_releases
            .get(&hwnd)
            .map(|(released_provider, _)| *released_provider == provider)
            .unwrap_or(false)
    }
}

static PROVIDERS: Lazy<Mutex<ProviderRegistry>> =
    Lazy::new(|| Mutex::new(ProviderRegistry::default()));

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

pub(crate) fn claim_window(hwnd: HWND, provider: Provider) -> bool {
    let hwnd = normalize_window(hwnd).0 as isize;
    if hwnd == 0 {
        return false;
    }
    PROVIDERS
        .lock()
        .map(|mut registry| registry.claim(hwnd, provider, Instant::now()) == provider)
        .unwrap_or(false)
}

pub(crate) fn release_window(hwnd: HWND, provider: Provider) {
    let hwnd = normalize_window(hwnd).0 as isize;
    if hwnd == 0 {
        return;
    }
    if let Ok(mut registry) = PROVIDERS.lock() {
        registry.release(hwnd, provider, Instant::now());
    }
}

pub(crate) fn claim_java_window(hwnd: HWND) -> bool {
    let hwnd = normalize_window(hwnd).0 as isize;
    if hwnd == 0 {
        return false;
    }
    if let Ok(mut registry) = PROVIDERS.lock() {
        registry.claim_java(hwnd, Instant::now());
        true
    } else {
        false
    }
}

pub(crate) fn release_java_window(hwnd: HWND) {
    let hwnd = normalize_window(hwnd).0 as isize;
    if hwnd == 0 {
        return;
    }
    if let Ok(mut registry) = PROVIDERS.lock() {
        if registry
            .windows
            .get(&hwnd)
            .map(|(provider, _)| *provider == Provider::JavaAccessBridge)
            .unwrap_or(false)
        {
            registry.windows.remove(&hwnd);
        }
    }
}

pub(crate) fn was_recently_released(hwnd: HWND, provider: Provider) -> bool {
    let hwnd = normalize_window(hwnd).0 as isize;
    if hwnd == 0 {
        return false;
    }
    PROVIDERS
        .lock()
        .map(|mut registry| registry.was_recently_released(hwnd, provider, Instant::now()))
        .unwrap_or(false)
}

pub(crate) fn current_provider(hwnd: HWND) -> Option<Provider> {
    let hwnd = normalize_window(hwnd).0 as isize;
    if hwnd == 0 {
        return None;
    }
    PROVIDERS
        .lock()
        .ok()
        .and_then(|mut registry| registry.current(hwnd, Instant::now()))
}

pub(crate) fn foreground_is_non_uia() -> bool {
    matches!(
        current_provider(unsafe { GetForegroundWindow() }),
        Some(Provider::Msaa | Provider::JavaAccessBridge)
    )
}

pub(crate) fn foreground_is_java_access_bridge() -> bool {
    current_provider(unsafe { GetForegroundWindow() }) == Some(Provider::JavaAccessBridge)
}

#[cfg(test)]
mod tests {
    use super::{Provider, ProviderRegistry};
    use std::time::{Duration, Instant};

    #[test]
    fn first_provider_claimed_for_a_window_wins() {
        let mut registry = ProviderRegistry::default();
        let now = Instant::now();

        assert_eq!(registry.claim(100, Provider::Uia, now), Provider::Uia);
        assert_eq!(registry.claim(100, Provider::Msaa, now), Provider::Uia);
        assert_eq!(registry.claim(200, Provider::Msaa, now), Provider::Msaa);
        assert_eq!(registry.claim(200, Provider::Uia, now), Provider::Msaa);
    }

    #[test]
    fn expired_window_can_select_a_new_provider() {
        let mut registry = ProviderRegistry::default();
        let now = Instant::now();

        registry.claim(100, Provider::Uia, now);
        assert_eq!(
            registry.claim(100, Provider::Msaa, now + Duration::from_secs(301)),
            Provider::Msaa
        );
    }

    #[test]
    fn released_uia_claim_is_visible_during_provider_handoff() {
        let mut registry = ProviderRegistry::default();
        let now = Instant::now();

        registry.claim(100, Provider::Uia, now);
        registry.release(100, Provider::Uia, now + Duration::from_millis(20));

        assert!(registry.was_recently_released(
            100,
            Provider::Uia,
            now + Duration::from_millis(100)
        ));
        assert!(!registry.was_recently_released(
            100,
            Provider::Uia,
            now + Duration::from_millis(300)
        ));
    }

    #[test]
    fn java_access_bridge_claim_takes_priority_over_other_providers() {
        let mut registry = ProviderRegistry::default();
        let now = Instant::now();

        assert_eq!(registry.claim(100, Provider::Uia, now), Provider::Uia);
        registry.claim_java(100, now + Duration::from_millis(10));

        assert_eq!(
            registry.current(100, now + Duration::from_millis(20)),
            Some(Provider::JavaAccessBridge)
        );
        assert_eq!(
            registry.claim(100, Provider::Msaa, now + Duration::from_millis(30)),
            Provider::JavaAccessBridge
        );
    }
}
