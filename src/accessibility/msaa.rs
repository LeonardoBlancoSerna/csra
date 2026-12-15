use windows::{
    core::VARIANT,
    Win32::UI::{
        Accessibility::{
            IAccessible, ROLE_SYSTEM_APPLICATION, ROLE_SYSTEM_BUTTONDROPDOWN,
            ROLE_SYSTEM_BUTTONDROPDOWNGRID, ROLE_SYSTEM_BUTTONMENU, ROLE_SYSTEM_CELL,
            ROLE_SYSTEM_CHECKBUTTON, ROLE_SYSTEM_CLIENT, ROLE_SYSTEM_CLOCK,
            ROLE_SYSTEM_COLUMNHEADER, ROLE_SYSTEM_COMBOBOX, ROLE_SYSTEM_DIAL, ROLE_SYSTEM_DIALOG,
            ROLE_SYSTEM_DOCUMENT, ROLE_SYSTEM_DROPLIST, ROLE_SYSTEM_GRAPHIC, ROLE_SYSTEM_GROUPING,
            ROLE_SYSTEM_HOTKEYFIELD, ROLE_SYSTEM_IPADDRESS, ROLE_SYSTEM_LINK, ROLE_SYSTEM_LIST,
            ROLE_SYSTEM_LISTITEM, ROLE_SYSTEM_MENUBAR, ROLE_SYSTEM_MENUITEM, ROLE_SYSTEM_MENUPOPUP,
            ROLE_SYSTEM_OUTLINE, ROLE_SYSTEM_OUTLINEITEM, ROLE_SYSTEM_PAGETAB,
            ROLE_SYSTEM_PAGETABLIST, ROLE_SYSTEM_PANE, ROLE_SYSTEM_PROGRESSBAR,
            ROLE_SYSTEM_PROPERTYPAGE, ROLE_SYSTEM_PUSHBUTTON, ROLE_SYSTEM_RADIOBUTTON,
            ROLE_SYSTEM_ROW, ROLE_SYSTEM_ROWHEADER, ROLE_SYSTEM_SCROLLBAR, ROLE_SYSTEM_SEPARATOR,
            ROLE_SYSTEM_SLIDER, ROLE_SYSTEM_SPINBUTTON, ROLE_SYSTEM_SPLITBUTTON,
            ROLE_SYSTEM_STATICTEXT, ROLE_SYSTEM_STATUSBAR, ROLE_SYSTEM_TABLE, ROLE_SYSTEM_TEXT,
            ROLE_SYSTEM_TITLEBAR, ROLE_SYSTEM_TOOLBAR, ROLE_SYSTEM_TOOLTIP, ROLE_SYSTEM_WINDOW,
        },
        WindowsAndMessaging::STATE_SYSTEM_PROTECTED,
    },
};

const VT_I4: u16 = 3;
const MAX_PROPERTY_LENGTH: usize = 256;

pub(crate) struct AccessibleDetails {
    pub(crate) name: Option<String>,
    pub(crate) description: Option<String>,
    pub(crate) value: Option<String>,
    pub(crate) shortcut: Option<String>,
    pub(crate) role: Option<&'static str>,
    pub(crate) protected: bool,
}

pub(crate) unsafe fn read_accessible_details(
    accessible: &IAccessible,
    child: &VARIANT,
) -> Option<AccessibleDetails> {
    let msaa_state = accessible
        .get_accState(child)
        .ok()
        .and_then(|value| variant_i32(&value));
    let protected = msaa_state
        .map(|state| (state as u32) & STATE_SYSTEM_PROTECTED != 0)
        .unwrap_or(false);
    let role = accessible
        .get_accRole(child)
        .ok()
        .and_then(|value| variant_i32(&value))
        .and_then(|role| u32::try_from(role).ok())
        .and_then(role_label);
    let name = bstr_property(accessible.get_accName(child).ok());
    let description = bstr_property(accessible.get_accDescription(child).ok());
    let value = if protected || msaa_state.is_none() {
        None
    } else {
        bstr_property(accessible.get_accValue(child).ok())
    };
    let shortcut = bstr_property(accessible.get_accKeyboardShortcut(child).ok());

    details_if_present(AccessibleDetails {
        name,
        description,
        value,
        shortcut,
        role,
        protected,
    })
}

unsafe fn variant_i32(value: &VARIANT) -> Option<i32> {
    let raw = &value.as_raw().Anonymous.Anonymous;
    (raw.vt == VT_I4).then_some(raw.Anonymous.lVal)
}

fn bstr_property(value: Option<windows::core::BSTR>) -> Option<String> {
    value
        .map(|value| value.to_string())
        .filter(|value| !value.is_empty())
        .map(|value| value.chars().take(MAX_PROPERTY_LENGTH).collect())
}

fn details_if_present(details: AccessibleDetails) -> Option<AccessibleDetails> {
    (details.protected
        || details.name.is_some()
        || details.description.is_some()
        || details.value.is_some()
        || details.shortcut.is_some()
        || details.role.is_some())
    .then_some(details)
}

fn role_label(role: u32) -> Option<&'static str> {
    match role {
        ROLE_SYSTEM_TITLEBAR => Some("title bar"),
        ROLE_SYSTEM_SCROLLBAR => Some("scroll bar"),
        ROLE_SYSTEM_MENUBAR => Some("menu bar"),
        ROLE_SYSTEM_MENUPOPUP => Some("menu"),
        ROLE_SYSTEM_MENUITEM => Some("menu item"),
        ROLE_SYSTEM_TOOLTIP => Some("tool tip"),
        ROLE_SYSTEM_APPLICATION => Some("application"),
        ROLE_SYSTEM_WINDOW => Some("window"),
        ROLE_SYSTEM_CLIENT => Some("client area"),
        ROLE_SYSTEM_DOCUMENT => Some("document"),
        ROLE_SYSTEM_PANE => Some("pane"),
        ROLE_SYSTEM_DIALOG => Some("dialog"),
        ROLE_SYSTEM_GROUPING => Some("group"),
        ROLE_SYSTEM_SEPARATOR => Some("separator"),
        ROLE_SYSTEM_TOOLBAR => Some("toolbar"),
        ROLE_SYSTEM_STATUSBAR => Some("status bar"),
        ROLE_SYSTEM_TABLE => Some("table"),
        ROLE_SYSTEM_COLUMNHEADER | ROLE_SYSTEM_ROWHEADER => Some("table header"),
        ROLE_SYSTEM_ROW => Some("row"),
        ROLE_SYSTEM_CELL => Some("cell"),
        ROLE_SYSTEM_LINK => Some("link"),
        ROLE_SYSTEM_LIST => Some("list"),
        ROLE_SYSTEM_LISTITEM => Some("list item"),
        ROLE_SYSTEM_OUTLINE => Some("outline"),
        ROLE_SYSTEM_OUTLINEITEM => Some("outline item"),
        ROLE_SYSTEM_PAGETAB => Some("tab"),
        ROLE_SYSTEM_PAGETABLIST => Some("tab list"),
        ROLE_SYSTEM_GRAPHIC => Some("image"),
        ROLE_SYSTEM_STATICTEXT | ROLE_SYSTEM_TEXT => Some("text"),
        ROLE_SYSTEM_PUSHBUTTON => Some("button"),
        ROLE_SYSTEM_CHECKBUTTON => Some("checkbox"),
        ROLE_SYSTEM_RADIOBUTTON => Some("radio button"),
        ROLE_SYSTEM_COMBOBOX | ROLE_SYSTEM_DROPLIST => Some("combobox"),
        ROLE_SYSTEM_PROGRESSBAR => Some("progress bar"),
        ROLE_SYSTEM_SLIDER => Some("slider"),
        ROLE_SYSTEM_SPINBUTTON => Some("spin button"),
        ROLE_SYSTEM_SPLITBUTTON => Some("split button"),
        ROLE_SYSTEM_BUTTONDROPDOWN => Some("drop-down button"),
        ROLE_SYSTEM_BUTTONMENU => Some("menu button"),
        ROLE_SYSTEM_BUTTONDROPDOWNGRID => Some("drop-down grid button"),
        ROLE_SYSTEM_PROPERTYPAGE => Some("property page"),
        ROLE_SYSTEM_DIAL => Some("dial"),
        ROLE_SYSTEM_HOTKEYFIELD => Some("hotkey field"),
        ROLE_SYSTEM_CLOCK => Some("clock"),
        ROLE_SYSTEM_IPADDRESS => Some("IP address"),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::role_label;
    use windows::Win32::UI::Accessibility::{
        ROLE_SYSTEM_COMBOBOX, ROLE_SYSTEM_PUSHBUTTON, ROLE_SYSTEM_SLIDER,
    };

    #[test]
    fn maps_common_msaa_roles() {
        assert_eq!(role_label(ROLE_SYSTEM_PUSHBUTTON), Some("button"));
        assert_eq!(role_label(ROLE_SYSTEM_COMBOBOX), Some("combobox"));
        assert_eq!(role_label(ROLE_SYSTEM_SLIDER), Some("slider"));
        assert_eq!(role_label(999), None);
    }
}
