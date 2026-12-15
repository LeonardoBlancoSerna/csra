use windows::{core::*, Win32::UI::Accessibility::*};

pub(crate) fn es_campo_protegido(element: &IUIAutomationElement) -> bool {
    unsafe {
        element
            .CurrentIsPassword()
            .map(|value| value.as_bool())
            .unwrap_or(true)
    }
}

#[allow(non_upper_case_globals)]
pub(crate) fn obtener_estados_elemento(element: &IUIAutomationElement) -> String {
    let mut estados = Vec::new();

    unsafe {
        if let Ok(is_enabled) = element.CurrentIsEnabled() {
            if !is_enabled.as_bool() {
                estados.push("no disponible");
            }
        }

        if let Ok(pattern_obj) = element.GetCurrentPattern(UIA_TogglePatternId) {
            if let Ok(toggle_pattern) = pattern_obj.cast::<IUIAutomationTogglePattern>() {
                if let Ok(state) = toggle_pattern.CurrentToggleState() {
                    match state {
                        ToggleState_On => estados.push("marcado"),
                        ToggleState_Off => estados.push("sin marcar"),
                        ToggleState_Indeterminate => estados.push("casilla parcialmente marcada"),
                        _ => {}
                    }
                }
            }
        }

        if let Ok(pattern_obj) = element.GetCurrentPattern(UIA_SelectionItemPatternId) {
            if let Ok(select_pattern) = pattern_obj.cast::<IUIAutomationSelectionItemPattern>() {
                if let Ok(is_selected) = select_pattern.CurrentIsSelected() {
                    if is_selected.as_bool() {
                        estados.push("seleccionado");
                    }
                }
            }
        }

        if let Ok(pattern_obj) = element.GetCurrentPattern(UIA_ExpandCollapsePatternId) {
            if let Ok(expand_pattern) = pattern_obj.cast::<IUIAutomationExpandCollapsePattern>() {
                if let Ok(state) = expand_pattern.CurrentExpandCollapseState() {
                    match state {
                        ExpandCollapseState_Expanded => estados.push("expandido"),
                        ExpandCollapseState_Collapsed => estados.push("contraído"),
                        _ => {}
                    }
                }
            }
        }
    }

    estados.join(" ")
}

pub(crate) fn extraer_texto_elemento(element: &IUIAutomationElement) -> Option<String> {
    unsafe {
        if let Ok(pattern_obj) = element.GetCurrentPattern(UIA_TextPatternId) {
            if let Ok(text_pattern) = pattern_obj.cast::<IUIAutomationTextPattern>() {
                if let Ok(selection_array) = text_pattern.GetSelection() {
                    if selection_array.Length().unwrap_or(0) > 0 {
                        if let Ok(range) = selection_array.GetElement(0) {
                            if let Ok(texto_sel) = range.GetText(256) {
                                let t = texto_sel.to_string();
                                if !t.is_empty() {
                                    return Some(t);
                                }
                            }
                        }
                    }
                }
                if let Ok(document_range) = text_pattern.DocumentRange() {
                    if let Ok(texto_doc) = document_range.GetText(256) {
                        let t = texto_doc.to_string();
                        if !t.is_empty() {
                            return Some(t);
                        }
                    }
                }
            }
        }

        if let Ok(pattern_obj) = element.GetCurrentPattern(UIA_ValuePatternId) {
            if let Ok(value_pattern) = pattern_obj.cast::<IUIAutomationValuePattern>() {
                if let Ok(val) = value_pattern.CurrentValue() {
                    let t = val.to_string();
                    if !t.is_empty() {
                        return Some(t.chars().take(256).collect());
                    }
                }
            }
        }
    }

    None
}

pub(crate) fn obtener_valor_control_dinamico(
    element: &IUIAutomationElement,
) -> Option<(String, String)> {
    if es_campo_protegido(element) {
        return None;
    }
    let control_type = unsafe { element.CurrentControlType().ok()?.0 };
    let role = match control_type {
        50003 => "combobox",
        50015 => "slider",
        _ => return None,
    };

    let value = unsafe {
        if control_type == 50015 {
            let pattern = match element
                .GetCurrentPattern(UIA_RangeValuePatternId)
                .and_then(|pattern| pattern.cast::<IUIAutomationRangeValuePattern>())
            {
                Ok(pattern) => pattern,
                Err(_) => return None,
            };
            let value = pattern.CurrentValue().ok()?;
            let minimum = pattern.CurrentMinimum().ok()?;
            let maximum = pattern.CurrentMaximum().ok()?;
            let formatted = if value.fract().abs() < 0.0001 {
                format!("{value:.0}")
            } else {
                format!("{value:.2}")
            };
            if maximum > minimum {
                let percentage =
                    ((value - minimum) / (maximum - minimum) * 100.0).clamp(0.0, 100.0);
                format!("{formatted} ({percentage:.0}%)")
            } else {
                formatted
            }
        } else {
            let pattern = match element
                .GetCurrentPattern(UIA_SelectionPatternId)
                .and_then(|pattern| pattern.cast::<IUIAutomationSelectionPattern>())
            {
                Ok(pattern) => pattern,
                Err(_) => return None,
            };
            let selection = pattern.GetCurrentSelection().ok()?;
            let length = selection.Length().ok()?;
            let mut selected_names = Vec::new();
            for index in 0..length.min(16) {
                let selected = match selection.GetElement(index) {
                    Ok(selected) => selected,
                    Err(_) => continue,
                };
                let name = selected.CurrentName().ok()?.to_string();
                if !name.is_empty() {
                    selected_names.push(name.chars().take(256).collect::<String>());
                }
            }
            if selected_names.is_empty() {
                return None;
            }
            selected_names.join(", ")
        }
    };
    Some((value, role.to_string()))
}

pub(crate) fn obtener_tipo_control(element: &IUIAutomationElement) -> &'static str {
    let tipo = unsafe { element.CurrentControlType().ok().map(|value| value.0) };
    let control_type = match tipo {
        Some(50000) => "button",
        Some(50001) => "calendar",
        Some(50002) => "checkbox",
        Some(50003) => "combobox",
        Some(50004) => "edit",
        Some(50005) => "link",
        Some(50006) => "image",
        Some(50007) => "listitem",
        Some(50008) => "list",
        Some(50009) => "menu",
        Some(50010) => "menubar",
        Some(50011) => "menuitem",
        Some(50012) => "progressbar",
        Some(50013) => "radiobutton",
        Some(50015) => "slider",
        Some(50018) => "tab",
        Some(50020) => "text",
        Some(50024) => "treeitem",
        Some(50038) => "separator",
        _ => "element",
    };
    if control_type != "element" {
        return control_type;
    }
    control_type
}

pub(crate) fn describir_elemento(element: &IUIAutomationElement) -> String {
    if es_campo_protegido(element) {
        return "protected field".to_string();
    }

    unsafe {
        let nombre = element
            .CurrentName()
            .map(|value| value.to_string())
            .unwrap_or_default();
        let tipo = element
            .CurrentLocalizedControlType()
            .map(|value| value.to_string())
            .unwrap_or_default();
        let mut partes = Vec::new();
        if !nombre.is_empty() {
            partes.push(nombre.chars().take(256).collect::<String>());
        }
        if !tipo.is_empty() {
            partes.push(tipo.chars().take(128).collect::<String>());
        }
        if partes.is_empty() {
            partes.push("unnamed element".to_string());
        }
        partes.join(", ")
    }
}
