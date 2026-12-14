extern crate windows_core;

mod upsampler;

use once_cell::sync::Lazy;
use pyo3::prelude::*;
use std::collections::HashMap;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Mutex;
use windows::{
    core::*,
    Win32::System::{Com::*, Ole::*},
    Win32::UI::Accessibility::*,
};

// --- REGISTRO GLOBAL DE CALLBACKS ---
static CALLBACK_REGISTRY: Lazy<Mutex<HashMap<usize, PyObject>>> =
    Lazy::new(|| Mutex::new(HashMap::new()));
static ID_COUNTER: AtomicUsize = AtomicUsize::new(1);

struct ComEnHilo<T>(T);

// PyO3 ejecuta allow_threads en el mismo hilo que invoca el método. Este envoltorio
// solo permite soltar el GIL durante llamadas COM; nunca se envía el proxy a otro hilo.
unsafe impl<T> Send for ComEnHilo<T> {}

impl<T> ComEnHilo<T> {
    fn en_hilo(self) -> T {
        self.0
    }
}

// --- UTILIDADES DE UI AUTOMATION ---

pub fn es_campo_protegido(element: &IUIAutomationElement) -> bool {
    unsafe {
        match element.CurrentIsPassword() {
            Ok(is_password) => is_password.as_bool(),
            Err(_) => true,
        }
    }
}

#[allow(non_upper_case_globals)]
pub fn obtener_estados_elemento(element: &IUIAutomationElement) -> String {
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

pub fn extraer_texto_elemento(element: &IUIAutomationElement) -> Option<String> {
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

fn obtener_valor_control_dinamico(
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
            let pattern = element
                .GetCurrentPattern(UIA_RangeValuePatternId)
                .ok()?
                .cast::<IUIAutomationRangeValuePattern>()
                .ok()?;
            let value = pattern.CurrentValue().ok()?;
            let minimum = pattern.CurrentMinimum().ok()?;
            let maximum = pattern.CurrentMaximum().ok()?;
            let formatted = if value.fract().abs() < 0.0001 {
                format!("{value:.0}")
            } else {
                format!("{value:.2}")
            };
            if maximum > minimum {
                let percentage = ((value - minimum) / (maximum - minimum) * 100.0)
                    .clamp(0.0, 100.0);
                format!("{formatted} ({percentage:.0}%)")
            } else {
                formatted
            }
        } else {
            let pattern = element
                .GetCurrentPattern(UIA_SelectionPatternId)
                .ok()?
                .cast::<IUIAutomationSelectionPattern>()
                .ok()?;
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

// --- MANEJADOR DE EVENTOS DE FOCO ---
#[windows::core::implement(IUIAutomationFocusChangedEventHandler)]
struct FocusEventHandler {
    callback_id: usize,
}

impl IUIAutomationFocusChangedEventHandler_Impl for FocusEventHandler {
    #[allow(non_snake_case)]
    fn HandleFocusChangedEvent(&self, sender: Option<&IUIAutomationElement>) -> Result<()> {
        if let Some(element) = sender {
            unsafe {
                let es_protegido = es_campo_protegido(element);

                let texto_anuncio = if es_protegido {
                    // No se consulta ni se anuncia ninguna propiedad textual de un campo protegido.
                    "protected field".to_string()
                } else {
                    let name = element.CurrentName().unwrap_or_default().to_string();
                    let localized_type = element
                        .CurrentLocalizedControlType()
                        .unwrap_or_default()
                        .to_string();
                    let estados = obtener_estados_elemento(element);
                    let mut partes = Vec::new();
                    if !name.is_empty() {
                        partes.push(name.chars().take(256).collect());
                    }
                    if !localized_type.is_empty() {
                        partes.push(localized_type.chars().take(128).collect());
                    }
                    if let Some(texto) = extraer_texto_elemento(element) {
                        partes.push(format!("content: {}", texto));
                    }
                    if let Some((valor, _)) = obtener_valor_control_dinamico(element) {
                        partes.push(format!("value: {}", valor));
                    }
                    if !estados.is_empty() {
                        partes.push(estados);
                    }
                    partes.join(" ")
                };

                let control_type = obtener_tipo_control(element);
                let editable = control_type == "edit";
                Python::with_gil(|py| {
                    let callback = match CALLBACK_REGISTRY.lock() {
                        Ok(map) => map
                            .get(&self.callback_id)
                            .map(|callback| callback.clone_ref(py)),
                        Err(_) => {
                            eprintln!("El registro de callbacks UIA está bloqueado");
                            None
                        }
                    };
                    if let Some(callback) = callback {
                        if let Err(error) = callback
                            .call1(py, (texto_anuncio, es_protegido, control_type, editable))
                        {
                            error.print(py);
                        }
                    }
                });
            }
        }
        Ok(())
    }
}

impl IUIAutomationFocusChangedEventHandler_Impl for FocusEventHandler_Impl {
    fn HandleFocusChangedEvent(&self, sender: Option<&IUIAutomationElement>) -> Result<()> {
        self.this.HandleFocusChangedEvent(sender)
    }
}

// --- ESTRUCTURA PRINCIPAL EXPORTADA A PYTHON ---
#[pyclass(unsendable)]
pub struct CSRACore {
    automation: Option<IUIAutomation>,
    focus_handler: Option<IUIAutomationFocusChangedEventHandler>,
    callback_id: Option<usize>,
    navigation_anchor: Option<IUIAutomationElement>,
    navigation_cursor: Option<IUIAutomationElement>,
    navigation_web_root: Option<IUIAutomationElement>,
    navigation_text_anchor: Option<IUIAutomationElement>,
    navigation_text_cursor: Option<IUIAutomationTextRange>,
    com_initialized: bool,
}

#[pymethods]
impl CSRACore {
    #[new]
    fn new() -> PyResult<Self> {
        unsafe {
            // La instancia vive y se usa en el mismo hilo Python (el worker UIA).
            // RPC_E_CHANGED_MODE indica que el hilo ya tiene otro apartment; en ese caso
            // COM ya pertenece a quien lo inicializó y no debemos desinicializarlo.
            let com_initialized = CoInitializeEx(None, COINIT_MULTITHREADED).is_ok();
            let automation: IUIAutomation =
                match CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER) {
                    Ok(automation) => automation,
                    Err(error) => {
                        if com_initialized {
                            CoUninitialize();
                        }
                        return Err(PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(
                            error.to_string(),
                        ));
                    }
                };
            Ok(CSRACore {
                automation: Some(automation),
                focus_handler: None,
                callback_id: None,
                navigation_anchor: None,
                navigation_cursor: None,
                navigation_web_root: None,
                navigation_text_anchor: None,
                navigation_text_cursor: None,
                com_initialized,
            })
        }
    }

    fn start_focus_listener(&mut self, py: Python<'_>, callback: PyObject) -> PyResult<()> {
        if self.focus_handler.is_some() {
            return Err(PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(
                "Focus listener is already running",
            ));
        }

        let callback_id = ID_COUNTER.fetch_add(1, Ordering::Relaxed);

        CALLBACK_REGISTRY
            .lock()
            .map_err(|_| {
                PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(
                    "El registro de callbacks UIA está bloqueado",
                )
            })?
            .insert(callback_id, callback);

        let handler: IUIAutomationFocusChangedEventHandler =
            FocusEventHandler { callback_id }.into();

        let automation = self.automation.as_ref().ok_or_else(|| {
            PyErr::new::<pyo3::exceptions::PyRuntimeError, _>("UI Automation is not available")
        })?;
        if let Err(error) = registrar_manejador_foco(py, automation, &handler) {
            if let Ok(mut map) = CALLBACK_REGISTRY.lock() {
                map.remove(&callback_id);
            }
            return Err(PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(
                error.to_string(),
            ));
        }
        self.focus_handler = Some(handler);
        self.callback_id = Some(callback_id);
        Ok(())
    }

    fn stop_focus_listener(&mut self, py: Python<'_>) -> PyResult<()> {
        let Some(handler) = self.focus_handler.as_ref() else {
            return Ok(());
        };
        let automation = self.automation.as_ref().ok_or_else(|| {
            PyErr::new::<pyo3::exceptions::PyRuntimeError, _>("UI Automation is not available")
        })?;
        retirar_manejador_foco(py, automation, handler).map_err(|error| {
            PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(error.to_string())
        })?;

        self.focus_handler = None;
        if let Some(callback_id) = self.callback_id.take() {
            if let Ok(mut map) = CALLBACK_REGISTRY.lock() {
                map.remove(&callback_id);
            }
        }
        Ok(())
    }

    fn navigate_parent(&mut self, py: Python<'_>) -> PyResult<Option<String>> {
        self.navegar_arbol(py, DireccionNavegacion::Padre)
    }

    fn navigate_first_child(&mut self, py: Python<'_>) -> PyResult<Option<String>> {
        self.navegar_arbol(py, DireccionNavegacion::PrimerHijo)
    }

    fn navigate_next_sibling(&mut self, py: Python<'_>) -> PyResult<Option<String>> {
        self.navegar_arbol(py, DireccionNavegacion::HermanoSiguiente)
    }

    fn navigate_previous_sibling(&mut self, py: Python<'_>) -> PyResult<Option<String>> {
        self.navegar_arbol(py, DireccionNavegacion::HermanoAnterior)
    }

    fn start_web_mode(&mut self, py: Python<'_>) -> PyResult<Option<String>> {
        let automation = ComEnHilo(
            self.automation
                .as_ref()
                .ok_or_else(|| {
                    PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(
                        "UI Automation is not available",
                    )
                })?
                .clone(),
        );
        let (enfocado, root, descripcion) = py
            .allow_threads(move || unsafe {
                let automation = automation.en_hilo();
                let enfocado = automation
                    .GetFocusedElement()
                    .map_err(|error| error.to_string())?;
                let root = obtener_raiz_web(&automation, &enfocado)?;
                let descripcion = describir_elemento(&enfocado);
                Ok::<_, String>((ComEnHilo(enfocado), ComEnHilo(root), descripcion))
            })
            .map_err(|error| PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(error))?;
        let enfocado = enfocado.en_hilo();
        self.navigation_web_root = Some(root.en_hilo());
        self.navigation_anchor = Some(enfocado.clone());
        self.navigation_cursor = Some(enfocado);
        self.navigation_text_anchor = None;
        self.navigation_text_cursor = None;
        Ok(Some(descripcion))
    }

    fn exit_web_mode(&mut self) {
        self.navigation_anchor = None;
        self.navigation_cursor = None;
        self.navigation_web_root = None;
        self.navigation_text_anchor = None;
        self.navigation_text_cursor = None;
    }

    #[pyo3(signature = (tipo, filtro=None, hacia_atras=false))]
    fn search_in_web_mode(
        &mut self,
        py: Python<'_>,
        tipo: &str,
        filtro: Option<i32>,
        hacia_atras: bool,
    ) -> PyResult<Option<String>> {
        let automation = ComEnHilo(
            self.automation
                .as_ref()
                .ok_or_else(|| {
                    PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(
                        "UI Automation is not available",
                    )
                })?
                .clone(),
        );
        let anchor = self.navigation_anchor.clone().map(ComEnHilo);
        let cursor = self.navigation_cursor.clone().map(ComEnHilo);
        let root = self.navigation_web_root.clone().map(ComEnHilo);
        let text_anchor = self.navigation_text_anchor.clone().map(ComEnHilo);
        let text_cursor = self.navigation_text_cursor.clone().map(ComEnHilo);
        let target = tipo.to_string();
        let (root, resultado, text_cursor) = py
            .allow_threads(move || {
                let automation = automation.en_hilo();
                let walker =
                    unsafe { automation.ControlViewWalker() }.map_err(|error| error.to_string())?;
                navegar_busqueda_web(
                    ComEnHilo(automation),
                    ComEnHilo(walker),
                    anchor,
                    cursor,
                    root,
                    text_anchor,
                    text_cursor,
                    target,
                    filtro,
                    hacia_atras,
                )
            })
            .map_err(|error| PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(error))?;
        self.navigation_web_root = Some(root.en_hilo());
        match text_cursor {
            Some((anchor, cursor)) => {
                self.navigation_text_anchor = Some(anchor.en_hilo());
                self.navigation_text_cursor = Some(cursor.en_hilo());
            }
            None => {
                self.navigation_text_anchor = None;
                self.navigation_text_cursor = None;
            }
        }
        if let Some((anchor, cursor, descripcion)) = resultado {
            self.navigation_anchor = Some(anchor.en_hilo());
            self.navigation_cursor = Some(cursor.en_hilo());
            Ok(Some(descripcion))
        } else {
            Ok(None)
        }
    }

    fn get_focused_progress(&self, py: Python<'_>) -> PyResult<Option<f64>> {
        let automation = ComEnHilo(
            self.automation
                .as_ref()
                .ok_or_else(|| {
                    PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(
                        "UI Automation is not available",
                    )
                })?
                .clone(),
        );
        let resultado = py.allow_threads(move || obtener_progreso(automation));
        resultado.map_err(|error: String| PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(error))
    }

    fn get_focused_control_update(
        &self,
        py: Python<'_>,
    ) -> PyResult<Option<(String, String)>> {
        let automation = ComEnHilo(
            self.automation
                .as_ref()
                .ok_or_else(|| {
                    PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(
                        "UI Automation is not available",
                    )
                })?
                .clone(),
        );
        py.allow_threads(move || unsafe {
            let automation = automation.en_hilo();
            let element = automation
                .GetFocusedElement()
                .map_err(|error| error.to_string())?;
            Ok::<_, String>(obtener_valor_control_dinamico(&element))
        })
        .map_err(|error| PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(error))
    }

    fn get_cursor_type(&self, py: Python<'_>) -> PyResult<String> {
        let automation = ComEnHilo(
            self.automation
                .as_ref()
                .ok_or_else(|| {
                    PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(
                        "UI Automation is not available",
                    )
                })?
                .clone(),
        );
        let cursor = self.navigation_cursor.clone().map(ComEnHilo);
        py.allow_threads(move || unsafe {
            let automation = automation.en_hilo();
            let element = match cursor {
                Some(cursor) => cursor.en_hilo(),
                None => automation
                    .GetFocusedElement()
                    .map_err(|error| error.to_string())?,
            };
            Ok::<_, String>(obtener_tipo_control(&element).to_string())
        })
        .map_err(|error| PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(error))
    }
}

impl CSRACore {
    fn navegar_arbol(
        &mut self,
        py: Python<'_>,
        direccion: DireccionNavegacion,
    ) -> PyResult<Option<String>> {
        let automation = self
            .automation
            .as_ref()
            .ok_or_else(|| {
                PyErr::new::<pyo3::exceptions::PyRuntimeError, _>("UI Automation is not available")
            })?
            .clone();
        let automation = ComEnHilo(automation);
        let ancla = self.navigation_anchor.clone().map(ComEnHilo);
        let cursor = self.navigation_cursor.clone().map(ComEnHilo);
        let relacionado = py
            .allow_threads(move || navegar_elemento(automation, ancla, cursor, direccion))
            .map_err(|error| PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(error))?;
        match relacionado {
            Some((ancla, elemento, descripcion)) => {
                self.navigation_anchor = Some(ancla.en_hilo());
                self.navigation_cursor = Some(elemento.en_hilo());
                Ok(Some(descripcion))
            }
            None => Ok(None),
        }
    }
}

fn retirar_manejador_foco(
    py: Python<'_>,
    automation: &IUIAutomation,
    handler: &IUIAutomationFocusChangedEventHandler,
) -> windows::core::Result<()> {
    let automation = ComEnHilo(automation.clone());
    let handler = ComEnHilo(handler.clone());
    py.allow_threads(move || {
        let automation = automation.en_hilo();
        let handler = handler.en_hilo();
        unsafe { automation.RemoveFocusChangedEventHandler(&handler) }
    })
}

fn registrar_manejador_foco(
    py: Python<'_>,
    automation: &IUIAutomation,
    handler: &IUIAutomationFocusChangedEventHandler,
) -> windows::core::Result<()> {
    let automation = ComEnHilo(automation.clone());
    let handler = ComEnHilo(handler.clone());
    py.allow_threads(move || {
        let automation = automation.en_hilo();
        let handler = handler.en_hilo();
        unsafe { automation.AddFocusChangedEventHandler(None, &handler) }
    })
}

fn navegar_elemento(
    automation: ComEnHilo<IUIAutomation>,
    ancla: Option<ComEnHilo<IUIAutomationElement>>,
    cursor: Option<ComEnHilo<IUIAutomationElement>>,
    direccion: DireccionNavegacion,
) -> std::result::Result<
    Option<(
        ComEnHilo<IUIAutomationElement>,
        ComEnHilo<IUIAutomationElement>,
        String,
    )>,
    String,
> {
    unsafe {
        let automation = automation.en_hilo();
        let enfocado = automation
            .GetFocusedElement()
            .map_err(|error| format!("Could not get focused element: {error}"))?;
        let mismo_ancla = match ancla.as_ref() {
            Some(ancla) => automation
                .CompareElements(&ancla.0, &enfocado)
                .map_err(|error| format!("Could not compare UIA focus: {error}"))?
                .as_bool(),
            None => false,
        };
        let (ancla, base) = if mismo_ancla {
            match (ancla, cursor) {
                (Some(ancla), Some(cursor)) => (ancla.en_hilo(), cursor.en_hilo()),
                (Some(ancla), None) => (ancla.en_hilo(), enfocado.clone()),
                _ => (enfocado.clone(), enfocado.clone()),
            }
        } else {
            (enfocado.clone(), enfocado)
        };
        let walker = automation
            .ControlViewWalker()
            .map_err(|error| format!("Could not get UIA tree: {error}"))?;
        let relacionado = match match direccion {
            DireccionNavegacion::Padre => walker.GetParentElement(&base),
            DireccionNavegacion::PrimerHijo => walker.GetFirstChildElement(&base),
            DireccionNavegacion::HermanoSiguiente => walker.GetNextSiblingElement(&base),
            DireccionNavegacion::HermanoAnterior => walker.GetPreviousSiblingElement(&base),
        } {
            Ok(elemento) => elemento,
            // El binding representa la respuesta UIA nula como error con HRESULT S_OK.
            Err(error) if error.code().is_ok() => return Ok(None),
            Err(error) => return Err(format!("Error navigating UIA tree: {error}")),
        };
        let descripcion = describir_elemento(&relacionado);
        Ok(Some((
            ComEnHilo(ancla),
            ComEnHilo(relacionado),
            descripcion,
        )))
    }
}

impl Drop for CSRACore {
    fn drop(&mut self) {
        let automation = self.automation.take();
        let navigation_anchor = self.navigation_anchor.take();
        let navigation_cursor = self.navigation_cursor.take();
        let navigation_web_root = self.navigation_web_root.take();
        if let Some(handler) = self.focus_handler.take() {
            if let Some(automation) = automation.as_ref() {
                let resultado =
                    Python::with_gil(|py| retirar_manejador_foco(py, automation, &handler));
                if let Err(error) = resultado {
                    eprintln!("Could not remove UIA event when destroying CSRACore: {error}");
                }
            }
            if let Some(callback_id) = self.callback_id.take() {
                if let Ok(mut map) = CALLBACK_REGISTRY.lock() {
                    map.remove(&callback_id);
                }
            }
        }
        drop(navigation_anchor);
        drop(navigation_cursor);
        drop(navigation_web_root);
        drop(automation);
        if self.com_initialized {
            Python::with_gil(|py| py.allow_threads(|| unsafe { CoUninitialize() }));
            self.com_initialized = false;
        }
    }
}

enum DireccionNavegacion {
    Padre,
    PrimerHijo,
    HermanoSiguiente,
    HermanoAnterior,
}

fn obtener_tipo_control(element: &IUIAutomationElement) -> &'static str {
    let tipo = unsafe {
        element
            .CurrentControlType()
            .map(|value| value.0)
            .unwrap_or(0)
    };
    match tipo {
        50000 => "button",
        50002 => "checkbox",
        50003 => "combobox",
        50004 => "edit",
        50005 => "link",
        50006 => "image",
        50007 => "listitem",
        50008 => "list",
        50009 => "menu",
        50010 => "menubar",
        50011 => "menuitem",
        50012 => "progressbar",
        50013 => "radiobutton",
        50015 => "slider",
        50018 => "tab",
        50020 => "text",
        50024 => "treeitem",
        50038 => "separator",
        _ => "element",
    }
}

fn obtener_progreso(
    automation: ComEnHilo<IUIAutomation>,
) -> std::result::Result<Option<f64>, String> {
    unsafe {
        let automation = automation.en_hilo();
        let enfocado = automation
            .GetFocusedElement()
            .map_err(|error| error.to_string())?;
        if enfocado.CurrentControlType().map(|tipo| tipo.0).ok() != Some(50012) {
            return Ok(None);
        }
        let pattern = match enfocado.GetCurrentPattern(UIA_RangeValuePatternId) {
            Ok(pattern) => pattern,
            Err(error) if error.code().is_ok() => return Ok(None),
            Err(error) => return Err(error.to_string()),
        };
        let pattern = pattern
            .cast::<IUIAutomationRangeValuePattern>()
            .map_err(|error| error.to_string())?;
        let minimum = pattern
            .CurrentMinimum()
            .map_err(|error| error.to_string())?;
        let maximum = pattern
            .CurrentMaximum()
            .map_err(|error| error.to_string())?;
        let range = maximum - minimum;
        if range <= 0.0 {
            return Ok(None);
        }
        let value = pattern.CurrentValue().map_err(|error| error.to_string())?;
        Ok(Some(((value - minimum) / range * 100.0).clamp(0.0, 100.0)))
    }
}

fn obtener_raiz_web(
    automation: &IUIAutomation,
    element: &IUIAutomationElement,
) -> std::result::Result<IUIAutomationElement, String> {
    const TIPO_DOCUMENT: i32 = 50030;
    const TIPO_WINDOW: i32 = 50032;
    unsafe {
        let mut actual = element.clone();
        let mut ventana = element.clone();
        let walker = match automation.ControlViewWalker() {
            Ok(walker) => walker,
            Err(error) => return Err(error.to_string()),
        };
        for _ in 0..64 {
            match actual.CurrentControlType().map(|tipo| tipo.0) {
                Ok(TIPO_DOCUMENT) => return Ok(actual),
                Ok(TIPO_WINDOW) => ventana = actual.clone(),
                _ => {}
            }
            match walker.GetParentElement(&actual) {
                Ok(padre) => actual = padre,
                Err(error) if error.code().is_ok() => return Ok(ventana),
                Err(error) => return Err(error.to_string()),
            }
        }
        Ok(ventana)
    }
}

fn esta_dentro_de_raiz(
    automation: &IUIAutomation,
    walker: &IUIAutomationTreeWalker,
    element: &IUIAutomationElement,
    root: &IUIAutomationElement,
) -> std::result::Result<bool, String> {
    unsafe {
        let mut actual = element.clone();
        for _ in 0..64 {
            if automation
                .CompareElements(&actual, root)
                .map_err(|error| error.to_string())?
                .as_bool()
            {
                return Ok(true);
            }
            actual = match walker.GetParentElement(&actual) {
                Ok(parent) => parent,
                Err(error) if error.code().is_ok() => return Ok(false),
                Err(error) => return Err(error.to_string()),
            };
        }
        Ok(false)
    }
}

fn es_elemento_objetivo(element: &IUIAutomationElement, tipo: &str, filtro: Option<i32>) -> bool {
    const TIPO_TEXT: i32 = 50020;
    const TIPO_LIST: i32 = 50008;
    const TIPO_LIST_ITEM: i32 = 50007;
    const UIA_POSITION_IN_SET_PROPERTY_ID: UIA_PROPERTY_ID = UIA_PROPERTY_ID(30152);

    unsafe {
        let control_type = match element.CurrentControlType() {
            Ok(control_type) => control_type.0,
            Err(_) => return false,
        };
        match tipo {
            "heading" => {
                if control_type != TIPO_TEXT {
                    return false;
                }
                let level = element
                    .GetCurrentPropertyValue(UIA_HeadingLevelPropertyId)
                    .ok()
                    .and_then(|value| i32::try_from(&value).ok())
                    .unwrap_or(0);
                level > 0 && filtro.map(|wanted| wanted == level).unwrap_or(true)
            }
            "list" => control_type == TIPO_LIST,
            "listitem" => {
                if control_type != TIPO_LIST_ITEM {
                    return false;
                }
                filtro
                    .map(|wanted| {
                        element
                            .GetCurrentPropertyValue(UIA_POSITION_IN_SET_PROPERTY_ID)
                            .ok()
                            .and_then(|value| i32::try_from(&value).ok())
                            == Some(wanted)
                    })
                    .unwrap_or(true)
            }
            "edit" => control_type == 50004,
            "invalid" => {
                let formulario_invalido = element
                    .GetCurrentPropertyValue(UIA_IsDataValidForFormPropertyId)
                    .ok()
                    .and_then(|value| bool::try_from(&value).ok())
                    == Some(false);
                formulario_invalido || tiene_error_de_anotacion(element)
            }
            "image" => control_type == 50006,
            "link" => control_type == 50005,
            "separator" => control_type == 50038,
            "combobox" => control_type == 50003,
            "paragraph" => {
                if control_type != TIPO_TEXT {
                    return false;
                }
                let level = element
                    .GetCurrentPropertyValue(UIA_HeadingLevelPropertyId)
                    .ok()
                    .and_then(|value| i32::try_from(&value).ok())
                    .unwrap_or(0);
                level <= 0
            }
            _ => false,
        }
    }
}

fn tiene_error_de_anotacion(element: &IUIAutomationElement) -> bool {
    const UIA_ANNOTATION_TYPES_PROPERTY_ID: UIA_PROPERTY_ID = UIA_PROPERTY_ID(30155);

    let Ok(value) = (unsafe { element.GetCurrentPropertyValue(UIA_ANNOTATION_TYPES_PROPERTY_ID) })
    else {
        return false;
    };
    etiqueta_anotacion_error_en_variant(&value).is_some()
}

fn etiqueta_anotacion_error(tipo: i32) -> Option<&'static str> {
    match tipo {
        60001 => Some("spelling error"),
        60002 => Some("grammar error"),
        _ => None,
    }
}

fn buscar_etiqueta_anotacion_error(
    anotaciones: impl IntoIterator<Item = i32>,
) -> Option<&'static str> {
    anotaciones.into_iter().find_map(etiqueta_anotacion_error)
}

fn etiqueta_anotacion_error_en_variant(value: &VARIANT) -> Option<&'static str> {
    const VT_I4: u16 = 3;
    const VT_ARRAY: u16 = 0x2000;
    const LIMITE_ANOTACIONES: i32 = 256;

    let raw = unsafe { &value.as_raw().Anonymous.Anonymous };
    unsafe {
        if raw.vt == VT_I4 {
            return etiqueta_anotacion_error(raw.Anonymous.lVal);
        }
        if raw.vt != (VT_ARRAY | VT_I4) {
            return None;
        }
        let array = raw.Anonymous.parray as *const SAFEARRAY;
        if array.is_null() {
            return None;
        }
        let Ok(lower) = SafeArrayGetLBound(array, 1) else {
            return None;
        };
        let Ok(upper) = SafeArrayGetUBound(array, 1) else {
            return None;
        };
        let Some(length) = upper
            .checked_sub(lower)
            .and_then(|count| count.checked_add(1))
        else {
            return None;
        };
        if length <= 0 || length > LIMITE_ANOTACIONES {
            return None;
        }
        let mut anotaciones = Vec::with_capacity(length as usize);
        for index in lower..=upper {
            let mut annotation = 0i32;
            if SafeArrayGetElement(
                array,
                &index,
                &mut annotation as *mut i32 as *mut std::ffi::c_void,
            )
            .is_err()
            {
                continue;
            }
            anotaciones.push(annotation);
        }
        buscar_etiqueta_anotacion_error(anotaciones)
    }
}

fn obtener_manejador_texto(
    walker: &IUIAutomationTreeWalker,
    enfocado: &IUIAutomationElement,
    raiz: &IUIAutomationElement,
    automation: &IUIAutomation,
) -> std::result::Result<Option<(IUIAutomationElement, IUIAutomationTextPattern)>, String> {
    unsafe {
        let mut actual = enfocado.clone();
        for _ in 0..64 {
            if let Ok(pattern) =
                actual.GetCurrentPatternAs::<IUIAutomationTextPattern>(UIA_TextPatternId)
            {
                return Ok(Some((actual, pattern)));
            }
            if automation
                .CompareElements(&actual, raiz)
                .map_err(|error| error.to_string())?
                .as_bool()
            {
                break;
            }
            actual = match walker.GetParentElement(&actual) {
                Ok(parent) => parent,
                Err(error) if error.code().is_ok() => break,
                Err(error) => return Err(error.to_string()),
            };
        }
        Ok(None)
    }
}

fn texto_rango_protegido(
    walker: &IUIAutomationTreeWalker,
    element: &IUIAutomationElement,
    root: &IUIAutomationElement,
    automation: &IUIAutomation,
) -> std::result::Result<bool, String> {
    unsafe {
        let mut actual = element.clone();
        for _ in 0..64 {
            if es_campo_protegido(&actual) {
                return Ok(true);
            }
            if automation
                .CompareElements(&actual, root)
                .map_err(|error| error.to_string())?
                .as_bool()
            {
                return Ok(false);
            }
            actual = match walker.GetParentElement(&actual) {
                Ok(parent) => parent,
                Err(error) if error.code().is_ok() => return Ok(false),
                Err(error) => return Err(error.to_string()),
            };
        }
        Ok(true)
    }
}

fn siguiente_rango_formato(
    range: &IUIAutomationTextRange,
    hacia_atras: bool,
) -> std::result::Result<Option<IUIAutomationTextRange>, String> {
    unsafe {
        let siguiente = range.Clone().map_err(|error| error.to_string())?;
        let endpoint = if hacia_atras {
            TextPatternRangeEndpoint_End
        } else {
            TextPatternRangeEndpoint_Start
        };
        let limite = if hacia_atras {
            TextPatternRangeEndpoint_Start
        } else {
            TextPatternRangeEndpoint_End
        };
        siguiente
            .MoveEndpointByRange(endpoint, range, limite)
            .map_err(|error| error.to_string())?;
        let movimiento = siguiente
            .Move(TextUnit_Format, if hacia_atras { -1 } else { 1 })
            .map_err(|error| error.to_string())?;
        if movimiento == 0 {
            return Ok(None);
        }
        let progreso = siguiente
            .CompareEndpoints(
                TextPatternRangeEndpoint_Start,
                range,
                TextPatternRangeEndpoint_Start,
            )
            .map_err(|error| error.to_string())?;
        if (hacia_atras && progreso >= 0) || (!hacia_atras && progreso <= 0) {
            return Err("UIA provider did not advance to next format range".to_string());
        }
        Ok(Some(siguiente))
    }
}

fn obtener_rango_inicial(
    pattern: &IUIAutomationTextPattern,
) -> std::result::Result<IUIAutomationTextRange, String> {
    unsafe {
        if let Ok(seleccion) = pattern.GetSelection() {
            if let Ok(longitud) = seleccion.Length() {
                if longitud > 0 {
                    if let Ok(rango) = seleccion.GetElement(0) {
                        return Ok(rango);
                    }
                }
            }
        }
        pattern
            .DocumentRange()
            .map_err(|error| format!("Could not get UIA document range: {error}"))
    }
}

fn buscar_anotacion_en_rango(
    automation: &IUIAutomation,
    walker: &IUIAutomationTreeWalker,
    enfocado: &IUIAutomationElement,
    raiz: &IUIAutomationElement,
    anchor_guardado: Option<&IUIAutomationElement>,
    cursor_guardado: Option<&IUIAutomationTextRange>,
    hacia_atras: bool,
) -> std::result::Result<
    Option<(
        IUIAutomationElement,
        IUIAutomationTextRange,
        IUIAutomationElement,
        String,
    )>,
    String,
> {
    const MAX_RANGOS_TEXTO: usize = 4096;
    unsafe {
        let Some((text_anchor, pattern)) =
            obtener_manejador_texto(walker, enfocado, raiz, automation)?
        else {
            return Ok(None);
        };
        let mismo_documento = match anchor_guardado {
            Some(anchor) => automation
                .CompareElements(anchor, &text_anchor)
                .map_err(|error| error.to_string())?
                .as_bool(),
            None => false,
        };
        let rango = if mismo_documento {
            match cursor_guardado {
                Some(cursor) => cursor.Clone().map_err(|error| error.to_string())?,
                None => obtener_rango_inicial(&pattern)?,
            }
        } else {
            obtener_rango_inicial(&pattern)?
        };
        let document_range = pattern.DocumentRange().map_err(|error| error.to_string())?;
        if !mismo_documento || cursor_guardado.is_none() {
            let source = if hacia_atras {
                TextPatternRangeEndpoint_Start
            } else {
                TextPatternRangeEndpoint_End
            };
            let target = if hacia_atras {
                TextPatternRangeEndpoint_End
            } else {
                TextPatternRangeEndpoint_Start
            };
            rango
                .MoveEndpointByRange(source, &rango, target)
                .map_err(|error| error.to_string())?;
        }

        let mut actual = match siguiente_rango_formato(&rango, hacia_atras)? {
            Some(actual) => actual,
            None => return Ok(None),
        };
        for _ in 0..MAX_RANGOS_TEXTO {
            actual
                .ExpandToEnclosingUnit(TextUnit_Format)
                .map_err(|error| error.to_string())?;
            let dentro_documento = actual
                .CompareEndpoints(
                    TextPatternRangeEndpoint_Start,
                    &document_range,
                    TextPatternRangeEndpoint_Start,
                )
                .map_err(|error| error.to_string())?
                >= 0
                && actual
                    .CompareEndpoints(
                        TextPatternRangeEndpoint_End,
                        &document_range,
                        TextPatternRangeEndpoint_End,
                    )
                    .map_err(|error| error.to_string())?
                    <= 0;
            if !dentro_documento {
                return Ok(None);
            }
            let atributo = actual
                .GetAttributeValue(UIA_AnnotationTypesAttributeId)
                .ok();
            if let Some(tipo_error) = atributo
                .as_ref()
                .and_then(etiqueta_anotacion_error_en_variant)
            {
                let elemento = actual
                    .GetEnclosingElement()
                    .map_err(|error| error.to_string())?;
                if !texto_rango_protegido(walker, &elemento, raiz, automation)? {
                    let texto = actual.GetText(256).unwrap_or_default().to_string();
                    let descripcion = if texto.trim().is_empty() {
                        tipo_error.to_string()
                    } else {
                        format!(
                            "{tipo_error}: {}",
                            texto.chars().take(256).collect::<String>().trim()
                        )
                    };
                    return Ok(Some((text_anchor, actual, elemento, descripcion)));
                }
            }
            actual = match siguiente_rango_formato(&actual, hacia_atras)? {
                Some(siguiente) => siguiente,
                None => return Ok(None),
            };
        }
        Err(format!(
            "La búsqueda de anotaciones excedió {MAX_RANGOS_TEXTO} text ranges"
        ))
    }
}

fn siguiente_en_orden(
    automation: &IUIAutomation,
    walker: &IUIAutomationTreeWalker,
    element: &IUIAutomationElement,
    root: &IUIAutomationElement,
    hacia_atras: bool,
) -> std::result::Result<Option<IUIAutomationElement>, String> {
    unsafe {
        let es_raiz = automation
            .CompareElements(element, root)
            .map_err(|error| error.to_string())?
            .as_bool();
        if es_raiz && hacia_atras {
            return Ok(None);
        }
        if !hacia_atras {
            match walker.GetFirstChildElement(element) {
                Ok(hijo) => return Ok(Some(hijo)),
                Err(error) if error.code().is_ok() => {}
                Err(error) => return Err(error.to_string()),
            }

            let mut actual = element.clone();
            for _ in 0..64 {
                if automation
                    .CompareElements(&actual, root)
                    .map_err(|error| error.to_string())?
                    .as_bool()
                {
                    return Ok(None);
                }
                let padre = match walker.GetParentElement(&actual) {
                    Ok(padre) => padre,
                    Err(error) if error.code().is_ok() => return Ok(None),
                    Err(error) => return Err(error.to_string()),
                };
                match walker.GetNextSiblingElement(&actual) {
                    Ok(hermano) => return Ok(Some(hermano)),
                    Err(error) if error.code().is_ok() => actual = padre,
                    Err(error) => return Err(error.to_string()),
                }
            }
            return Err("La búsqueda de un elemento siguiente superó 64 niveles".to_string());
        }

        match walker.GetPreviousSiblingElement(element) {
            Ok(hermano) => {
                let mut actual = hermano;
                for _ in 0..64 {
                    match walker.GetLastChildElement(&actual) {
                        Ok(hijo) => actual = hijo,
                        Err(error) if error.code().is_ok() => return Ok(Some(actual)),
                        Err(error) => return Err(error.to_string()),
                    }
                }
                return Err("La búsqueda de un elemento anterior superó 64 niveles".to_string());
            }
            Err(error) if error.code().is_ok() => {}
            Err(error) => return Err(error.to_string()),
        }
        match walker.GetParentElement(element) {
            Ok(padre) => Ok(Some(padre)),
            Err(error) if error.code().is_ok() => Ok(None),
            Err(error) => Err(error.to_string()),
        }
    }
}

fn navegar_busqueda_web(
    automation: ComEnHilo<IUIAutomation>,
    walker: ComEnHilo<IUIAutomationTreeWalker>,
    anchor: Option<ComEnHilo<IUIAutomationElement>>,
    cursor: Option<ComEnHilo<IUIAutomationElement>>,
    root: Option<ComEnHilo<IUIAutomationElement>>,
    text_anchor: Option<ComEnHilo<IUIAutomationElement>>,
    text_cursor: Option<ComEnHilo<IUIAutomationTextRange>>,
    tipo: String,
    filtro: Option<i32>,
    hacia_atras: bool,
) -> std::result::Result<
    (
        ComEnHilo<IUIAutomationElement>,
        Option<(
            ComEnHilo<IUIAutomationElement>,
            ComEnHilo<IUIAutomationElement>,
            String,
        )>,
        Option<(
            ComEnHilo<IUIAutomationElement>,
            ComEnHilo<IUIAutomationTextRange>,
        )>,
    ),
    String,
> {
    unsafe {
        let automation = automation.en_hilo();
        let walker = walker.en_hilo();
        let mut root = match root {
            Some(root) => root.en_hilo(),
            None => return Err("El modo web no tiene una raíz UIA".to_string()),
        };
        let enfocado = automation
            .GetFocusedElement()
            .map_err(|error| format!("Could not get focused element: {error}"))?;
        if !esta_dentro_de_raiz(&automation, &walker, &enfocado, &root)? {
            root = obtener_raiz_web(&automation, &enfocado)?;
        }
        if tipo == "invalid" {
            if let Some((text_anchor, text_range, element, descripcion)) =
                buscar_anotacion_en_rango(
                    &automation,
                    &walker,
                    &enfocado,
                    &root,
                    text_anchor.as_ref().map(|anchor| &anchor.0),
                    text_cursor.as_ref().map(|cursor| &cursor.0),
                    hacia_atras,
                )?
            {
                return Ok((
                    ComEnHilo(root),
                    Some((ComEnHilo(enfocado), ComEnHilo(element), descripcion)),
                    Some((ComEnHilo(text_anchor), ComEnHilo(text_range))),
                ));
            }
        }
        let misma_ancla = match anchor.as_ref() {
            Some(anchor) => automation
                .CompareElements(&anchor.0, &enfocado)
                .map_err(|error| format!("Could not compare UIA focus: {error}"))?
                .as_bool(),
            None => false,
        };
        let (anchor, mut actual) = if misma_ancla {
            match (anchor, cursor) {
                (Some(anchor), Some(cursor)) => (anchor.en_hilo(), cursor.en_hilo()),
                (Some(anchor), None) => (anchor.en_hilo(), enfocado),
                _ => (enfocado.clone(), enfocado),
            }
        } else {
            (enfocado.clone(), enfocado)
        };

        let mut visitados: Vec<IUIAutomationElement> = Vec::new();
        for _ in 0..512 {
            actual = match siguiente_en_orden(&automation, &walker, &actual, &root, hacia_atras)? {
                Some(element) => element,
                None => return Ok((ComEnHilo(root), None, None)),
            };
            for previo in &visitados {
                if automation
                    .CompareElements(previo, &actual)
                    .map_err(|error| format!("Could not detect UIA cycle: {error}"))?
                    .as_bool()
                {
                    return Ok((ComEnHilo(root), None, None));
                }
            }
            visitados.push(actual.clone());
            if es_elemento_objetivo(&actual, &tipo, filtro) {
                return Ok((
                    ComEnHilo(root),
                    Some((
                        ComEnHilo(anchor),
                        ComEnHilo(actual.clone()),
                        describir_elemento(&actual),
                    )),
                    None,
                ));
            }
        }
        Err("La búsqueda web alcanzó el límite de 512 elementos".to_string())
    }
}

fn describir_elemento(element: &IUIAutomationElement) -> String {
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

#[cfg(test)]
mod tests {
    use super::{buscar_etiqueta_anotacion_error, etiqueta_anotacion_error};

    #[test]
    fn distinguishes_spelling_and_grammar_uia_annotations() {
        assert_eq!(etiqueta_anotacion_error(60001), Some("spelling error"));
        assert_eq!(etiqueta_anotacion_error(60002), Some("grammar error"));
        assert_eq!(etiqueta_anotacion_error(60003), None);
        assert_eq!(
            buscar_etiqueta_anotacion_error([60003, 60002]),
            Some("grammar error")
        );
        assert_eq!(buscar_etiqueta_anotacion_error([60003, 0]), None);
    }
}

#[pymodule]
fn csra_core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<CSRACore>()?;
    m.add_class::<upsampler::Upsampler>()?;
    Ok(())
}
