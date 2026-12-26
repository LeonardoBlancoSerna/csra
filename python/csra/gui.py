import os
import zipfile

import wx
import wx.adv
from typing import Optional, Dict, Any, List

from csra.addons import (
    ADDONS_DIR,
    addons_of_type,
    get_addon_documentation,
    inspect_addon_package,
    install_addon,
)
from csra.localization import _, detect_system_language, set_language, available_languages
from csra.java_access_bridge import enable_bridge, is_bridge_enabled
from csra.sounds import (
    get_sound_themes,
    get_keyboard_sound_themes,
    SOUNDS_DIR,
    default_keyboard_sound_theme,
    default_sound_theme,
)
from csra.tgspeechbox.engine import (
    AJUSTES_TGSB_PREDETERMINADOS,
    IDIOMAS_TGSB,
)

def crear_icono_defecto() -> wx.Icon:
    """Crea un icono simple en memoria para la bandeja del sistema."""
    bmp = wx.Bitmap(16, 16)
    dc = wx.MemoryDC(bmp)
    dc.SetBackground(wx.Brush(wx.Colour(0, 120, 215)))  # Azul accesible
    dc.Clear()
    dc.SetTextForeground(wx.Colour(255, 255, 255))
    font = wx.Font(9, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD)
    dc.SetFont(font)
    dc.DrawText("C", 3, 1)
    dc.SelectObject(wx.NullBitmap)
    icon = wx.Icon()
    icon.CopyFromBitmap(bmp)
    return icon

OPCIONES_SINTETIZADOR = [
    ("tgspeechbox", "TGSpeechBox (Sintetizador por formantes integrado)"),
    ("sapi5", "SAPI 5 (Predeterminado de Windows)"),
    ("sapi4", "SAPI 4 (proxy Python de 32 bits)"),
]
INDICE_A_SYNTH = [s[0] for s in OPCIONES_SINTETIZADOR]
SYNTH_A_INDICE = {s[0]: i for i, s in enumerate(OPCIONES_SINTETIZADOR)}

class DialogoConfiguracionCSRA(wx.Dialog):
    """DiÃ¡logo accesible para configurar la sÃ­ntesis de voz y opciones de CSRA."""
    def __init__(self, parent, admin_tts, app_csra=None):
        super().__init__(
            parent,
            title=_("CSRA Settings"),
            size=(560, 700),
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER
        )
        self.admin_tts = admin_tts
        self.app_csra = app_csra
        self.synth_options = list(OPCIONES_SINTETIZADOR)
        if hasattr(self.admin_tts, "available_speech_drivers"):
            try:
                self.synth_options.extend(
                    (info.id, info.name)
                    for info in self.admin_tts.available_speech_drivers()
                )
            except Exception as error:
                print("Could not discover speech drivers:", error)
        self.synth_ids = [item[0] for item in self.synth_options]
        self.synth_indices = {
            synthesizer: index
            for index, synthesizer in enumerate(self.synth_ids)
        }
        self.SetIcon(crear_icono_defecto())

        # Guardar estado inicial para revertir si se cancela
        self.synth_original = getattr(self.admin_tts, "current_synthesizer", getattr(self.admin_tts, "tipo_sintetizador_actual", "tgspeechbox"))
        cfg_original = self.admin_tts.config.get(self.synth_original, {})
        general_original = self.admin_tts.config.get("general", {})
        self.params_originales = {
            "sintetizador": self.synth_original,
            "indice_voz": cfg_original.get(
                "voice_index",
                cfg_original.get(
                    "indice_voz", 1 if self.synth_original != "sapi5" else 0
                ),
            ),
            "velocidad": cfg_original.get("velocidad", 50),
            "tono": cfg_original.get("tono", 50),
            "volumen": cfg_original.get("volumen", 100),
            "upsampler_habilitado": general_original.get(
                "upsampler_habilitado", False
            ),
            "driver_settings": dict(cfg_original)
            if self.synth_original not in {"tgspeechbox", "sapi4", "sapi5"}
            else {},
        }
        if self.synth_original not in {"tgspeechbox", "sapi4", "sapi5"}:
            try:
                self.params_originales["driver_settings"] = dict(
                    self.admin_tts.get_speech_driver(self.synth_original).get_settings()
                )
            except Exception as error:
                print("Could not capture original speech driver settings:", error)

        self.voces_actuales: List[Dict[str, Any]] = []

        self._crear_interfaz()
        self._cargar_valores_actuales()
        self._timer_voces = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self.al_actualizar_voces, self._timer_voces)
        self._timer_voces.Start(300)
        self.Centre()

    def _crear_interfaz(self):
        panel_principal = wx.Panel(self)
        sizer_principal = wx.BoxSizer(wx.VERTICAL)

        self.notebook = wx.Notebook(panel_principal)

        # --- PestaÃ±a 1: Voz ---
        panel_voz = wx.ScrolledWindow(self.notebook, style=wx.VSCROLL)
        panel_voz.SetScrollRate(0, 15)
        sizer_voz = wx.BoxSizer(wx.VERTICAL)
        self.sizer_voz = sizer_voz

        # Selector de sintetizador
        lbl_synth = wx.StaticText(panel_voz, label=_("&Speech synthesizer:"))
        self.combo_synth = wx.Choice(
            panel_voz,
            choices=[
                _("TGSpeechBox (integrated formant synthesizer)"),
                _("SAPI 5 (Windows default)"),
                _("SAPI 4 (32-bit Python proxy)"),
            ] + [name for _identifier, name in self.synth_options[3:]],
        )
        self.combo_synth.Bind(wx.EVT_CHOICE, self.al_cambiar_sintetizador)
        sizer_voz.Add(lbl_synth, 0, wx.ALL, 5)
        sizer_voz.Add(self.combo_synth, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)
        self.lbl_info_synth = wx.StaticText(
            panel_voz,
            label=_("TGSpeechBox es el sintetizador por formantes nativo de CSRA. "
                  "Incluye voces como Robert (estilo Eloquence) y Adam, y funciona "
                  "de forma autÃ³noma sin depender de SAPI.")
        )
        sizer_voz.Add(self.lbl_info_synth, 0, wx.ALL | wx.EXPAND, 5)
        self.lbl_estado_sapi4 = wx.StaticText(panel_voz, label="")
        sizer_voz.Add(self.lbl_estado_sapi4, 0, wx.ALL | wx.EXPAND, 5)

        # Selector de voz
        lbl_voz = wx.StaticText(panel_voz, label=_("&Voice:"))
        self.combo_voz = wx.Choice(panel_voz, choices=[])
        self.combo_voz.Bind(wx.EVT_CHOICE, self.al_cambiar_voz)
        sizer_voz.Add(lbl_voz, 0, wx.ALL, 5)
        sizer_voz.Add(self.combo_voz, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)

        # Velocidad
        lbl_vel = wx.StaticText(panel_voz, label=_("&Rate (%):"))
        self.slider_vel = wx.Slider(panel_voz, value=50, minValue=0, maxValue=100, style=wx.SL_HORIZONTAL | wx.SL_LABELS)
        sizer_voz.Add(lbl_vel, 0, wx.ALL, 5)
        sizer_voz.Add(self.slider_vel, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)

        # Tono
        lbl_tono = wx.StaticText(panel_voz, label=_("&Pitch (%):"))
        self.slider_tono = wx.Slider(panel_voz, value=50, minValue=0, maxValue=100, style=wx.SL_HORIZONTAL | wx.SL_LABELS)
        sizer_voz.Add(lbl_tono, 0, wx.ALL, 5)
        sizer_voz.Add(self.slider_tono, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)

        # Volumen
        lbl_vol = wx.StaticText(panel_voz, label=_("&Volume (%):"))
        self.slider_vol = wx.Slider(panel_voz, value=100, minValue=0, maxValue=100, style=wx.SL_HORIZONTAL | wx.SL_LABELS)
        sizer_voz.Add(lbl_vol, 0, wx.ALL, 5)
        sizer_voz.Add(self.slider_vol, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)

        self.panel_driver_settings = wx.Panel(panel_voz)
        self.driver_setting_sizer = wx.BoxSizer(wx.VERTICAL)
        self.panel_driver_settings.SetSizer(self.driver_setting_sizer)
        self.driver_setting_controls = []
        self.panel_driver_settings.Hide()
        sizer_voz.Add(self.panel_driver_settings, 0, wx.EXPAND | wx.ALL, 5)

        self.chk_upsampler = wx.CheckBox(
            panel_voz,
            label=_("Apply Rust Upsampler processing (SAPI 5 and SAPI 4)"),
        )
        sizer_voz.Add(self.chk_upsampler, 0, wx.ALL, 5)
        self.lbl_upsampler = wx.StaticText(
            panel_voz,
            label=_(
                "Procesa audio PCM de SAPI 5 y SAPI 4 en Rust. La salida SAPI 4 "
                "se captura antes de reproducirse; puede aÃ±adir latencia."
            ),
        )
        self.lbl_upsampler.Wrap(500)
        sizer_voz.Add(self.lbl_upsampler, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)

        # BotÃ³n Probar
        self.btn_probar = wx.Button(panel_voz, label=_("&Test voice"))
        self.btn_probar.Bind(wx.EVT_BUTTON, self.al_probar_voz)
        sizer_voz.Add(self.btn_probar, 0, wx.ALL | wx.ALIGN_LEFT, 5)

        # --- TGSpeechBox-only controls ---
        self.panel_tgsb = wx.Panel(panel_voz)
        sizer_tgsb = wx.BoxSizer(wx.VERTICAL)
        sizer_tgsb.Add(
            wx.StaticText(
                self.panel_tgsb,
                label=_("These controls affect TGSpeechBox only; SAPI settings are unchanged."),
            ),
            0, wx.ALL | wx.EXPAND, 8,
        )
        self.lbl_tgsb_support = wx.StaticText(self.panel_tgsb, label="")
        self.lbl_tgsb_support.Wrap(500)
        sizer_tgsb.Add(self.lbl_tgsb_support, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        self.chk_tgsb_rate_boost = wx.CheckBox(
            self.panel_tgsb, label=_("Enable pitch-preserving 2x rate boost")
        )
        self.chk_tgsb_year_splitting = wx.CheckBox(
            self.panel_tgsb, label=_("Read four-digit years as digit pairs")
        )
        self.chk_tgsb_thousands = wx.CheckBox(
            self.panel_tgsb, label=_("Read comma thousands separators as spaces")
        )
        for control in (
            self.chk_tgsb_rate_boost,
            self.chk_tgsb_year_splitting,
            self.chk_tgsb_thousands,
        ):
            sizer_tgsb.Add(control, 0, wx.ALL, 6)

        sizer_tgsb.Add(
            wx.StaticText(self.panel_tgsb, label=_("Speech language:")),
            0, wx.LEFT | wx.RIGHT | wx.TOP, 6,
        )
        self.combo_tgsb_language = wx.Choice(self.panel_tgsb)
        self.tgsb_languages = IDIOMAS_TGSB
        self.combo_tgsb_language.Set(
            [_(label) for _value, label in self.tgsb_languages]
        )
        sizer_tgsb.Add(self.combo_tgsb_language, 0, wx.EXPAND | wx.ALL, 6)

        sizer_tgsb.Add(
            wx.StaticText(self.panel_tgsb, label=_("Output sample rate:")),
            0, wx.LEFT | wx.RIGHT | wx.TOP, 6,
        )
        self.combo_tgsb_sample_rate = wx.Choice(
            self.panel_tgsb,
            choices=["11025 Hz", "16000 Hz", "22050 Hz", "44100 Hz"],
        )
        self.tgsb_sample_rates = [11025, 16000, 22050, 44100]
        sizer_tgsb.Add(self.combo_tgsb_sample_rate, 0, wx.EXPAND | wx.ALL, 6)

        sizer_tgsb.Add(
            wx.StaticText(self.panel_tgsb, label=_("Punctuation pause mode:")),
            0, wx.LEFT | wx.RIGHT | wx.TOP, 6,
        )
        self.tgsb_pause_modes = (
            ("off", _("Off")),
            ("short", _("Short")),
            ("long", _("Long")),
        )
        self.combo_tgsb_pause_mode = wx.Choice(
            self.panel_tgsb,
            choices=[_(label) for _value, label in self.tgsb_pause_modes],
        )
        sizer_tgsb.Add(self.combo_tgsb_pause_mode, 0, wx.EXPAND | wx.ALL, 6)

        sizer_tgsb.Add(
            wx.StaticText(self.panel_tgsb, label=_("Legacy pitch model:")),
            0, wx.LEFT | wx.RIGHT | wx.TOP, 6,
        )
        self.tgsb_legacy_pitch_modes = (
            (None, _("Use language-pack default")),
            ("espeak_style", _("eSpeak")),
            ("fujisaki_style", _("Fujisaki")),
            ("impulse_style", _("Impulse")),
            ("klatt_style", _("Klatt")),
            ("legacy", _("Classic")),
        )
        self.combo_tgsb_legacy_pitch = wx.Choice(
            self.panel_tgsb,
            choices=[_(label) for _value, label in self.tgsb_legacy_pitch_modes],
        )
        sizer_tgsb.Add(self.combo_tgsb_legacy_pitch, 0, wx.EXPAND | wx.ALL, 6)

        self.chk_tgsb_legacy_inflection = wx.CheckBox(
            self.panel_tgsb, label=_("Override legacy pitch inflection scale")
        )
        sizer_tgsb.Add(self.chk_tgsb_legacy_inflection, 0, wx.ALL, 6)
        sizer_tgsb.Add(
            wx.StaticText(
                self.panel_tgsb, label=_("Legacy pitch inflection scale (0–2)"),
            ),
            0, wx.LEFT | wx.RIGHT | wx.TOP, 6,
        )
        self.slider_tgsb_legacy_inflection = wx.Slider(
            self.panel_tgsb, value=29, minValue=0, maxValue=100,
            style=wx.SL_HORIZONTAL | wx.SL_LABELS,
        )
        self.slider_tgsb_legacy_inflection.Enable(False)
        self.chk_tgsb_legacy_inflection.Bind(
            wx.EVT_CHECKBOX, self._al_cambiar_legacy_inflection
        )
        sizer_tgsb.Add(
            self.slider_tgsb_legacy_inflection,
            0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6,
        )

        sizer_tgsb.Add(
            wx.StaticText(self.panel_tgsb, label=_("Stop-closure mode:")),
            0, wx.LEFT | wx.RIGHT | wx.TOP, 6,
        )
        self.tgsb_stop_closure_modes = (
            (None, _("Use language-pack default")),
            ("always", _("Always")),
            ("after-vowel", _("After vowel")),
            ("vowel-and-cluster", _("Vowel and cluster")),
            ("none", _("None")),
        )
        self.combo_tgsb_stop_closure = wx.Choice(
            self.panel_tgsb,
            choices=[_(label) for _value, label in self.tgsb_stop_closure_modes],
        )
        sizer_tgsb.Add(self.combo_tgsb_stop_closure, 0, wx.EXPAND | wx.ALL, 6)

        sizer_tgsb.Add(
            wx.StaticText(self.panel_tgsb, label=_("Spelling diphthong mode:")),
            0, wx.LEFT | wx.RIGHT | wx.TOP, 6,
        )
        self.tgsb_spelling_modes = (
            (None, _("Use language-pack default")),
            ("none", _("None")),
            ("monophthong", _("Monophthong")),
        )
        self.combo_tgsb_spelling = wx.Choice(
            self.panel_tgsb,
            choices=[_(label) for _value, label in self.tgsb_spelling_modes],
        )
        sizer_tgsb.Add(self.combo_tgsb_spelling, 0, wx.EXPAND | wx.ALL, 6)

        self.tgsb_sliders = {}
        tgsb_slider_labels = (
            ("inflection", _("Pitch inflection")),
            ("voice_tilt", _("Voice tilt / brightness")),
            ("noise_glottal_mod", _("Glottal noise modulation")),
            ("pitch_sync_f1", _("Pitch-synchronized F1")),
            ("pitch_sync_b1", _("Pitch-synchronized B1")),
            ("speed_quotient", _("Speed quotient")),
            ("aspiration_tilt", _("Aspiration tilt")),
            ("cascade_bw_scale", _("Cascade bandwidth")),
            ("voice_tremor", _("Voice tremor")),
            ("chorus_depth", _("Chorus depth")),
            ("chorus_detune", _("Chorus detune")),
            ("head_size", _("Head size")),
            ("frame_ex_creakiness", _("Creakiness")),
            ("frame_ex_breathiness", _("Breathiness")),
            ("frame_ex_jitter", _("Pitch jitter")),
            ("frame_ex_shimmer", _("Amplitude shimmer")),
            ("frame_ex_sharpness", _("Glottal sharpness")),
        )
        for key, label in tgsb_slider_labels:
            sizer_tgsb.Add(
                wx.StaticText(self.panel_tgsb, label=label),
                0, wx.LEFT | wx.RIGHT | wx.TOP, 6,
            )
            slider = wx.Slider(
                self.panel_tgsb,
                value=AJUSTES_TGSB_PREDETERMINADOS[key],
                minValue=0,
                maxValue=100,
                style=wx.SL_HORIZONTAL | wx.SL_LABELS,
            )
            self.tgsb_sliders[key] = slider
            sizer_tgsb.Add(slider, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)
        self.panel_tgsb.SetSizer(sizer_tgsb)
        sizer_voz.Add(self.panel_tgsb, 0, wx.EXPAND | wx.ALL, 5)
        panel_voz.SetSizer(sizer_voz)
        self.notebook.AddPage(panel_voz, _("&Voice"))

        # --- PestaÃ±a 2: Opciones Generales ---
        panel_general = wx.Panel(self.notebook)
        sizer_general = wx.BoxSizer(wx.VERTICAL)

        self.chk_pitido = wx.CheckBox(
            panel_general, label=_("&Beep in protected fields")
        )
        self.chk_privacidad = wx.CheckBox(
            panel_general,
            label=_("&Privacy mode: do not speak when focusing protected fields")
        )
        sizer_general.Add(self.chk_pitido, 0, wx.ALL, 8)
        sizer_general.Add(self.chk_privacidad, 0, wx.ALL, 8)
        lbl_proteccion = wx.StaticText(
            panel_general,
            label=_("Protected field contents are never announced. Without privacy mode, only \"protected field\" is reported.")
        )
        sizer_general.Add(lbl_proteccion, 0, wx.ALL | wx.EXPAND, 8)

        sizer_general.Add(
            wx.StaticLine(panel_general),
            0,
            wx.EXPAND | wx.ALL,
            8,
        )
        sizer_general.Add(
            wx.StaticText(panel_general, label=_("Java Access Bridge setup")),
            0,
            wx.LEFT | wx.RIGHT | wx.TOP,
            8,
        )
        self.lbl_jab_status = wx.StaticText(panel_general, label="")
        self.lbl_jab_status.Wrap(500)
        sizer_general.Add(self.lbl_jab_status, 0, wx.ALL | wx.EXPAND, 8)
        self.btn_enable_jab = wx.Button(
            panel_general,
            label=_("Prepare Java applications for Java Access Bridge"),
        )
        self.btn_enable_jab.Bind(wx.EVT_BUTTON, self.al_habilitar_jab)
        sizer_general.Add(self.btn_enable_jab, 0, wx.ALL, 8)
        self._actualizar_estado_jab()

        lbl_atajos = wx.StaticText(
            panel_general,
            label=_("Main keyboard shortcuts:\n"
                  "â€¢ Caps Lock or Insert: CSRA modifier key\n"
                  "â€¢ CSRA + C: Open the CSRA menu\n"
                  "â€¢ CSRA + Space: Toggle web mode\n"
                  "â€¢ CSRA + R: Start or stop screen review\n"
                  "â€¢ Screen review arrows: Left/right move by screen order; up/down move to parent/child containers\n"
                  "â€¢ Web mode: H/L/I/E/W/G/U/S/C/P and numbers; Shift reverses\n"
                  "â€¢ CSRA + Arrows: Parent, first child, and siblings\n"
                  "â€¢ Control (Ctrl): Silence speech immediately\n"
                  "â€¢ Caps Lock (double tap): Toggle Caps Lock")
        )
        sizer_general.Add(lbl_atajos, 0, wx.ALL | wx.EXPAND, 8)

        panel_general.SetSizer(sizer_general)
        self.notebook.AddPage(panel_general, _("&General"))

        # --- PestaÃ±a 3: Sonidos ---
        panel_sonidos = wx.Panel(self.notebook)
        sizer_sonidos = wx.BoxSizer(wx.VERTICAL)
        self.chk_sonidos_navegacion = wx.CheckBox(
            panel_sonidos, label=_("&Sounds when focusing and navigating elements")
        )
        self.chk_sonidos_escritura = wx.CheckBox(
            panel_sonidos, label=_("Sounds when &typing")
        )
        self.chk_sonidos_solo_edicion = wx.CheckBox(
            panel_sonidos, label=_("Only when typing in edit fields")
        )
        sizer_sonidos.Add(
            wx.StaticText(panel_sonidos, label=_("&Progress bar output:")),
            0,
            wx.LEFT | wx.RIGHT | wx.TOP,
            8,
        )
        self.progress_report_modes = [
            ("off", _("Off")),
            ("beep", _("Beeps")),
            ("speak", _("Speech")),
            ("both", _("Beeps and speech")),
        ]
        self.combo_progress_report = wx.Choice(
            panel_sonidos,
            choices=[label for _, label in self.progress_report_modes],
        )
        for index, (mode_id, _) in enumerate(self.progress_report_modes):
            self.combo_progress_report.SetClientData(index, mode_id)
        sizer_sonidos.Add(self.combo_progress_report, 0, wx.EXPAND | wx.ALL, 8)
        self.chk_numeros_lista = wx.CheckBox(
            panel_sonidos, label=_("Use 1–6 for list items in web mode")
        )
        for control in (
            self.chk_sonidos_navegacion,
            self.chk_sonidos_escritura,
            self.chk_sonidos_solo_edicion,
            self.chk_numeros_lista,
        ):
            sizer_sonidos.Add(control, 0, wx.ALL, 8)

        sizer_sonidos.Add(
            wx.StaticText(panel_sonidos, label=_("&Sound theme:")),
            0,
            wx.LEFT | wx.RIGHT | wx.TOP,
            8,
        )
        self.sound_themes = get_sound_themes()
        self.sound_theme_combo = wx.Choice(
            panel_sonidos,
            choices=[tema.get("name", tema.get("nombre", id_)) for id_, tema in self.sound_themes.items()],
        )
        for indice, identificador in enumerate(self.sound_themes):
            self.sound_theme_combo.SetClientData(indice, identificador)
        sizer_sonidos.Add(
            self.sound_theme_combo, 0, wx.EXPAND | wx.ALL, 8
        )
        sizer_sonidos.Add(
            wx.StaticText(
                panel_sonidos,
                label=_(
                    "CSRA includes the navSounds default theme. Custom navigation themes can be installed from the sounds folder."
                ),
            ),
            0,
            wx.ALL | wx.EXPAND,
            8,
        )
        sizer_sonidos.Add(
            wx.StaticText(panel_sonidos, label=_("&Keyboard sound theme:")),
            0,
            wx.LEFT | wx.RIGHT | wx.TOP,
            8,
        )
        self.keyboard_themes = get_keyboard_sound_themes()
        self.combo_keyboard_theme = wx.Choice(
            panel_sonidos,
            choices=[
                theme.get("name", theme.get("nombre", identifier))
                for identifier, theme in self.keyboard_themes.items()
            ],
        )
        for index, identifier in enumerate(self.keyboard_themes):
            self.combo_keyboard_theme.SetClientData(index, identifier)
        sizer_sonidos.Add(self.combo_keyboard_theme, 0, wx.EXPAND | wx.ALL, 8)
        boton_temas = wx.Button(panel_sonidos, label=_("Open sounds folder"))
        boton_temas.Bind(wx.EVT_BUTTON, self.on_open_sounds_folder)
        sizer_sonidos.Add(boton_temas, 0, wx.ALL, 8)
        boton_actualizar_temas = wx.Button(
            panel_sonidos, label=_("Refresh theme list")
        )
        boton_actualizar_temas.Bind(wx.EVT_BUTTON, self.on_refresh_sound_themes)
        sizer_sonidos.Add(boton_actualizar_temas, 0, wx.ALL, 8)
        panel_sonidos.SetSizer(sizer_sonidos)
        self.notebook.AddPage(panel_sonidos, _("&Sounds"))

        # --- PestaÃ±a 4: Idiomas y complementos de recursos ---
        panel_complementos = wx.Panel(self.notebook)
        sizer_complementos = wx.BoxSizer(wx.VERTICAL)
        sizer_complementos.Add(
            wx.StaticText(panel_complementos, label=_("&Interface language:")),
            0,
            wx.ALL,
            8,
        )
        self.languages = available_languages()
        self.languages = self.languages
        self.language_combo = wx.Choice(
            panel_complementos,
            choices=[language.get("name", language.get("nombre", language.get("locale",""))) for language in self.languages],
        )
        sizer_complementos.Add(self.language_combo, 0, wx.EXPAND | wx.ALL, 8)
        sizer_complementos.Add(
            wx.StaticText(
                panel_complementos,
                label=_(
                    "Gettext catalogs are loaded when CSRA starts; change the language and restart the reader to translate the entire interface."
                ),
            ),
            0,
            wx.ALL | wx.EXPAND,
            8,
        )
        boton_instalar = wx.Button(
            panel_complementos, label=_("&Install .csraplugin add-on")
        )
        boton_instalar.Bind(wx.EVT_BUTTON, self.on_install_addon)
        sizer_complementos.Add(boton_instalar, 0, wx.ALL, 8)
        boton_documentacion = wx.Button(
            panel_complementos, label=_("Read installed add-on documentation")
        )
        boton_documentacion.Bind(wx.EVT_BUTTON, self.on_read_addon_documentation)
        sizer_complementos.Add(boton_documentacion, 0, wx.ALL, 8)
        boton_carpeta_addons = wx.Button(
            panel_complementos, label=_("Open add-ons folder")
        )
        boton_carpeta_addons.Bind(
            wx.EVT_BUTTON, self.on_open_addons_folder
        )
        sizer_complementos.Add(boton_carpeta_addons, 0, wx.ALL, 8)
        sizer_complementos.Add(
            wx.StaticText(
                panel_complementos,
                label=_(
                    "Add-ons support gettext catalogs, WAV themes, and CSRA Script. Format 3 extensions include readable source, declared permissions, and localized HTML documentation."
                ),
            ),
            0,
            wx.ALL | wx.EXPAND,
            8,
        )
        panel_complementos.SetSizer(sizer_complementos)
        self.notebook.AddPage(panel_complementos, _("&Add-ons"))

        sizer_principal.Add(self.notebook, 1, wx.EXPAND | wx.ALL, 8)

        # Botones de Aceptar y Cancelar
        sizer_botones = wx.StdDialogButtonSizer()
        btn_ok = wx.Button(panel_principal, wx.ID_OK, label=_("&OK"))
        btn_cancel = wx.Button(panel_principal, wx.ID_CANCEL, label=_("&Cancel"))
        btn_ok.SetDefault()
        sizer_botones.AddButton(btn_ok)
        sizer_botones.AddButton(btn_cancel)
        sizer_botones.Realize()

        btn_ok.Bind(wx.EVT_BUTTON, self.al_aceptar)
        btn_cancel.Bind(wx.EVT_BUTTON, self.al_cancelar)

        sizer_principal.Add(sizer_botones, 0, wx.ALIGN_RIGHT | wx.ALL, 8)
        panel_principal.SetSizer(sizer_principal)

    def _cargar_valores_actuales(self):
        # Seleccionar sintetizador activo
        synth = getattr(self.admin_tts, "current_synthesizer", getattr(self.admin_tts, "tipo_sintetizador_actual", "tgspeechbox"))
        self.combo_synth.SetSelection(self.synth_indices.get(synth, 0))
        self._actualizar_lista_voces(synth)
        self._actualizar_ajustes_driver(synth)
        self._cargar_ajustes_tgsb()
        self._actualizar_disponibilidad_tgsb(synth)

        # Cargar parÃ¡metros del sintetizador activo
        cfg = self.admin_tts.config.get(synth, {})
        if synth not in {"tgspeechbox", "sapi4", "sapi5"}:
            try:
                driver_values = self.admin_tts.get_speech_driver(synth).get_settings()
                cfg = {**driver_values, **cfg}
            except Exception:
                pass
        self.slider_vel.SetValue(cfg.get("rate", cfg.get("velocidad", 50)))
        self.slider_tono.SetValue(cfg.get("pitch", cfg.get("tono", 50)))
        self.slider_vol.SetValue(cfg.get("volume", cfg.get("volumen", 100)))
        general = self.admin_tts.config.get("general", {})
        self.chk_upsampler.SetValue(
            general.get("upsampler_enabled", general.get("upsampler_habilitado", False))
        )
        self._actualizar_disponibilidad_upsampler(synth)

        # Cargar opciones generales
        cfg_gen = self.admin_tts.config.get("general", {})
        configured_language = cfg_gen.get("language", cfg_gen.get("idioma", "en"))
        language_selection = next(
            (
                indice
                for indice, language in enumerate(self.languages)
                if language["locale"] == configured_language
            ),
            0,
        )
        self.language_combo.SetSelection(language_selection)
        self.chk_sonidos_navegacion.SetValue(
            cfg_gen.get("navigation_sounds", cfg_gen.get("sonidos_navegacion", True))
        )
        self.chk_sonidos_escritura.SetValue(cfg_gen.get("typing_sounds", cfg_gen.get("sonidos_escritura", True)))
        self.chk_sonidos_solo_edicion.SetValue(
            cfg_gen.get("typing_sounds_only_in_edit_fields", cfg_gen.get("sonidos_solo_edicion", True))
        )
        progress_mode = cfg_gen.get("progress_report")
        if progress_mode not in {"off", "beep", "speak", "both"}:
            progress_mode = "beep" if cfg_gen.get("progress_sounds", cfg_gen.get("sonidos_progreso", True)) else "off"
        progress_index = next(
            (i for i, mode in enumerate(getattr(self, "progress_report_modes", [])) if mode[0] == progress_mode),
            1,
        )
        self.combo_progress_report.SetSelection(progress_index)
        self.chk_numeros_lista.SetValue(cfg_gen.get("list_numbers", cfg_gen.get("numeros_lista", False)))
        tema_id = cfg_gen.get("sound_theme", cfg_gen.get("tema_sonido", default_sound_theme()))
        indice_tema = next(
            (
                indice
                for indice, identificador in enumerate(self.sound_themes)
                if identificador == tema_id
            ),
            0,
        )
        self.sound_theme_combo.SetSelection(indice_tema)
        keyboard_theme_id = cfg_gen.get(
            "keyboard_sound_theme", default_keyboard_sound_theme()
        )
        keyboard_theme_index = next(
            (
                index
                for index, identifier in enumerate(self.keyboard_themes)
                if identifier == keyboard_theme_id
            ),
            0,
        )
        self.combo_keyboard_theme.SetSelection(keyboard_theme_index)
        if self.app_csra:
            self.chk_pitido.SetValue(getattr(self.app_csra, "modo_pitido_contrasena", True))
            self.chk_privacidad.SetValue(getattr(self.app_csra, "modo_privacidad", True))
        else:
            self.chk_pitido.SetValue(cfg_gen.get("password_beep_mode", cfg_gen.get("modo_pitido_contrasena", True)))
            self.chk_privacidad.SetValue(cfg_gen.get("privacy_mode", cfg_gen.get("modo_privacidad", True)))

    def _actualizar_lista_voces(self, synth: str):
        try:
            self.voces_actuales = getattr(self.admin_tts, "get_voices_for_synthesizer", getattr(self.admin_tts, "obtener_voces_sintetizador", lambda *a, **k: []))(synth)
        except Exception as e:
            print(f"Error cargando voces para {synth}:", e)
            self.voces_actuales = []

        names = [v.get("nombre", f"Voz {i}") for i, v in enumerate(self.voces_actuales)]
        self.combo_voz.Set(names)

        cfg = self.admin_tts.config.get(synth, {})
        target_idx = cfg.get(
            "voice_index", cfg.get("indice_voz", 0 if synth == "sapi5" else 1)
        )

        # Buscar Ã­ndice en la lista de items
        sel_idx = 0
        for pos, v in enumerate(self.voces_actuales):
            if v.get("indice") == target_idx or v.get("id") == target_idx:
                sel_idx = pos
                break

        if names:
            self.combo_voz.SetSelection(min(sel_idx, len(names) - 1))
        else:
            self.combo_voz.SetSelection(wx.NOT_FOUND)
        if synth == "sapi4":
            self.btn_probar.Enable(bool(names))

    def al_actualizar_voces(self, event):
        if self.combo_synth.GetSelection() != self.synth_indices["sapi4"]:
            return
        motor = getattr(self.admin_tts, "sapi4_engine", getattr(self.admin_tts, "motor_sapi4", None))
        if motor and motor.error:
            self.lbl_estado_sapi4.SetLabel(
                _("Could not start SAPI 4 proxy: {}").format(motor.error)
            )
            return
        if motor and not getattr(motor, "ready", getattr(motor, "listo", False)):
            self.lbl_estado_sapi4.SetLabel(
                _("Starting 32-bit SAPI 4 processâ€¦")
            )
            return
        if motor and getattr(motor, "voice_error", getattr(motor, "error_voces", None)):
            self.lbl_estado_sapi4.SetLabel(
                _("Could not enumerate SAPI 4 voices: {}").format(
                    getattr(motor, "voice_error", getattr(motor, "error_voces", None))
                )
            )
            return
        self.lbl_estado_sapi4.SetLabel(_("Querying SAPI 4 voicesâ€¦"))
        try:
            voces = getattr(self.admin_tts, "get_voices_for_synthesizer", getattr(self.admin_tts, "obtener_voces_sintetizador", lambda *a, **k: []))("sapi4")
        except Exception as error:
            self.lbl_estado_sapi4.SetLabel(
                _("Could not query SAPI 4 voices: {}").format(error)
            )
            return
        if voces:
            self.lbl_estado_sapi4.SetLabel(
                _("{} SAPI 4 voices available.").format(len(voces))
            )
            self.btn_probar.Enable(True)
        identidades = [(voz.get("indice"), voz.get("nombre")) for voz in voces]
        actuales = [(voz.get("indice"), voz.get("nombre")) for voz in self.voces_actuales]
        if identidades != actuales:
            self.voces_actuales = voces
            self.combo_voz.Set([voz.get("nombre", "Voz") for voz in voces])
            indice_config = self.admin_tts.config.get("sapi4", {}).get(
                "voice_index", self.admin_tts.config.get("sapi4", {}).get("indice_voz", 1)
            )
            seleccion = next(
                (pos for pos, voz in enumerate(voces) if voz.get("indice") == indice_config),
                0,
            )
            self.combo_voz.SetSelection(seleccion if voces else wx.NOT_FOUND)

    def al_cambiar_sintetizador(self, event):
        synth = self.synth_ids[self.combo_synth.GetSelection()]
        self._actualizar_disponibilidad_upsampler(synth)
        self._actualizar_disponibilidad_tgsb(synth)
        self._actualizar_lista_voces(synth)
        self._actualizar_ajustes_driver(synth)
        self.btn_probar.Enable(
            bool(self.voces_actuales)
            if synth == "sapi4" or synth not in {"tgspeechbox", "sapi5"}
            else True
        )

        # Actualizar sliders a los valores configurados para ese sintetizador
        cfg = self.admin_tts.config.get(synth, {})
        self.slider_vel.SetValue(cfg.get("rate", cfg.get("velocidad", 50)))
        self.slider_tono.SetValue(cfg.get("pitch", cfg.get("tono", 50)))
        self.slider_vol.SetValue(cfg.get("volume", cfg.get("volumen", 100)))

    def _actualizar_ajustes_driver(self, synthesizer):
        self.driver_setting_sizer.Clear(delete_windows=True)
        self.driver_setting_controls = []
        self.panel_driver_settings.Hide()
        self.sizer_voz.Layout()
        if synthesizer in {"tgspeechbox", "sapi4", "sapi5"}:
            self.slider_vel.Enable(True)
            self.slider_tono.Enable(True)
            self.slider_vol.Enable(True)
            self.lbl_info_synth.SetLabel(
                _("TGSpeechBox is the integrated formant synthesizer.")
                if synthesizer == "tgspeechbox"
                else ""
            )
            return
        self.slider_vel.Enable(False)
        self.slider_tono.Enable(False)
        self.slider_vol.Enable(False)
        try:
            driver = self.admin_tts.get_speech_driver(synthesizer)
            self.lbl_info_synth.SetLabel(driver.info.name)
            values = (
                driver.get_settings()
                if "settings.read" in driver.info.capabilities
                else {}
            )
        except Exception as error:
            self.lbl_info_synth.SetLabel(
                _("Could not load speech driver settings: {}").format(error)
            )
            return
        setting_info = tuple(getattr(driver, "setting_info", ()))
        supported_common = {setting.id for setting in setting_info}
        if not setting_info:
            supported_common = set(values)
        self.slider_vel.Enable("rate" in supported_common)
        self.slider_tono.Enable("pitch" in supported_common)
        self.slider_vol.Enable("volume" in supported_common)
        for setting in setting_info:
            if setting.id in {"rate", "pitch", "volume"} or setting.id not in values:
                continue
            value = values[setting.id]
            label = wx.StaticText(self.panel_driver_settings, label=setting.name)
            self.driver_setting_sizer.Add(label, 0, wx.TOP | wx.LEFT | wx.RIGHT, 4)
            if setting.description:
                label.SetToolTip(setting.description)
            if setting.value_type == "boolean":
                control = wx.CheckBox(self.panel_driver_settings)
                control.SetValue(bool(value))
            elif setting.value_type == "integer":
                minimum = setting.minimum if setting.minimum is not None else -1000000
                maximum = setting.maximum if setting.maximum is not None else 1000000
                control = wx.SpinCtrl(
                    self.panel_driver_settings,
                    min=int(minimum),
                    max=int(maximum),
                    initial=int(value),
                )
            elif setting.value_type == "number":
                minimum = setting.minimum if setting.minimum is not None else -1000000
                maximum = setting.maximum if setting.maximum is not None else 1000000
                control = wx.SpinCtrlDouble(
                    self.panel_driver_settings,
                    min=float(minimum),
                    max=float(maximum),
                    initial=float(value),
                    inc=0.1,
                )
            elif setting.value_type == "choice":
                control = wx.Choice(
                    self.panel_driver_settings,
                    choices=[str(choice) for choice in setting.choices],
                )
                selected = next(
                    (index for index, choice in enumerate(setting.choices) if choice == value),
                    wx.NOT_FOUND,
                )
                control.SetSelection(selected)
            elif setting.value_type == "string":
                control = wx.TextCtrl(self.panel_driver_settings, value=str(value))
            else:
                continue
            self.driver_setting_sizer.Add(
                control, 0, wx.EXPAND | wx.ALL, 4
            )
            self.driver_setting_controls.append((setting, control))
        self.panel_driver_settings.Show(bool(self.driver_setting_controls))
        self.sizer_voz.Layout()

    def _obtener_ajustes_driver(self):
        values = {}
        for setting, control in self.driver_setting_controls:
            if setting.value_type == "boolean":
                value = control.GetValue()
            elif setting.value_type in {"integer", "number"}:
                value = control.GetValue()
            elif setting.value_type == "choice":
                index = control.GetSelection()
                if index == wx.NOT_FOUND:
                    continue
                value = setting.choices[index]
            else:
                value = control.GetValue()
            setting.validate_value(value)
            values[setting.id] = value
        return values

    def _cargar_ajustes_tgsb(self):
        cfg = {
            **AJUSTES_TGSB_PREDETERMINADOS,
            **self.admin_tts.config.get("tgspeechbox", {}),
        }
        self.chk_tgsb_rate_boost.SetValue(bool(cfg["rate_boost"]))
        self.chk_tgsb_year_splitting.SetValue(bool(cfg["year_splitting"]))
        self.chk_tgsb_thousands.SetValue(
            bool(cfg["thousands_separator_comma_to_space"])
        )
        language_index = next(
            (
                index for index, (language, _label) in enumerate(self.tgsb_languages)
                if language == cfg["language"]
            ),
            0,
        )
        self.combo_tgsb_language.SetSelection(language_index)
        sample_rate_index = next(
            (
                index for index, rate in enumerate(self.tgsb_sample_rates)
                if rate == cfg["sample_rate"]
            ),
            2,
        )
        self.combo_tgsb_sample_rate.SetSelection(sample_rate_index)
        pause_mode_index = next(
            (
                index for index, (mode, _label) in enumerate(self.tgsb_pause_modes)
                if mode == cfg["pause_mode"]
            ),
            1,
        )
        self.combo_tgsb_pause_mode.SetSelection(pause_mode_index)
        for key, values, control in (
            ("legacy_pitch_mode", self.tgsb_legacy_pitch_modes, self.combo_tgsb_legacy_pitch),
            ("stop_closure_mode", self.tgsb_stop_closure_modes, self.combo_tgsb_stop_closure),
            ("spelling_diphthong_mode", self.tgsb_spelling_modes, self.combo_tgsb_spelling),
        ):
            selection = next(
                (index for index, (value, _label) in enumerate(values)
                 if value == cfg[key]),
                0,
            )
            control.SetSelection(selection)
        self.chk_tgsb_legacy_inflection.SetValue(
            bool(cfg["legacy_pitch_inflection_scale_enabled"])
        )
        self.slider_tgsb_legacy_inflection.SetValue(
            int(cfg["legacy_pitch_inflection_scale"])
        )
        self._al_cambiar_legacy_inflection(None)
        for key, slider in self.tgsb_sliders.items():
            slider.SetValue(int(cfg.get(key, AJUSTES_TGSB_PREDETERMINADOS[key])))

    def _actualizar_disponibilidad_tgsb(self, sintetizador):
        enabled = sintetizador == "tgspeechbox"
        self.panel_tgsb.Show(enabled)
        self.sizer_voz.Show(self.panel_tgsb, enabled)
        engine = getattr(self.admin_tts, "tgsb_engine", None)
        capabilities = (
            engine.get_capabilities()
            if engine and hasattr(engine, "get_capabilities")
            else {}
        )
        if capabilities:
            if not capabilities.get("rate_boost", False):
                self.chk_tgsb_rate_boost.Disable()
            else:
                self.chk_tgsb_rate_boost.Enable(enabled)
            acoustic_keys = {
                "voice_tilt", "noise_glottal_mod", "pitch_sync_f1",
                "pitch_sync_b1", "speed_quotient", "aspiration_tilt",
                "cascade_bw_scale", "voice_tremor", "chorus_depth",
                "chorus_detune", "head_size",
            }
            frame_ex_keys = {
                "frame_ex_creakiness", "frame_ex_breathiness",
                "frame_ex_jitter", "frame_ex_shimmer", "frame_ex_sharpness",
            }
            for key, slider in self.tgsb_sliders.items():
                supported = (
                    capabilities.get("voicing_tone", False)
                    if key in acoustic_keys
                    else capabilities.get("frame_ex", False)
                    if key in frame_ex_keys
                    else True
                )
                slider.Enable(enabled and supported)
            has_pack_overrides = capabilities.get("language_pack_settings", False)
            for control in (
                self.combo_tgsb_legacy_pitch,
                self.chk_tgsb_legacy_inflection,
                self.combo_tgsb_stop_closure,
                self.combo_tgsb_spelling,
            ):
                control.Enable(enabled and has_pack_overrides)
            self.slider_tgsb_legacy_inflection.Enable(
                enabled and has_pack_overrides
                and self.chk_tgsb_legacy_inflection.GetValue()
            )
        limitations = _(
            "Language-pack settings are written as per-user overrides; bundled TGSpeechBox packs are not modified."
        )
        support_notes = [limitations]
        if capabilities and not capabilities.get("language_pack_settings", False):
            support_notes.append(_(
                "Legacy pitch, stop-closure, and spelling-diphthong controls are disabled because nvspFrontend.dll lacks the optional override API."
            ))
        if capabilities and any(
            not capabilities.get(name, False)
            for name in ("voicing_tone", "frame_ex", "rate_boost")
        ):
            support_notes.append(_(
                "Some voice-quality controls are disabled because speechPlayer.dll lacks their optional APIs."
            ))
        self.lbl_tgsb_support.SetLabel("\n".join(support_notes))
        voice_page = self.panel_tgsb.GetParent()
        voice_page.Layout()
        voice_page.FitInside()

    def _obtener_ajustes_tgsb(self):
        language_index = self.combo_tgsb_language.GetSelection()
        sample_rate_index = self.combo_tgsb_sample_rate.GetSelection()
        pause_mode_index = self.combo_tgsb_pause_mode.GetSelection()
        return {
            "language": (
                self.tgsb_languages[language_index][0]
                if 0 <= language_index < len(self.tgsb_languages)
                else "auto"
            ),
            "sample_rate": (
                self.tgsb_sample_rates[sample_rate_index]
                if 0 <= sample_rate_index < len(self.tgsb_sample_rates)
                else 22050
            ),
            "pause_mode": (
                self.tgsb_pause_modes[pause_mode_index][0]
                if 0 <= pause_mode_index < len(self.tgsb_pause_modes)
                else "short"
            ),
            "legacy_pitch_mode": self._selected_tgsb_option(
                self.combo_tgsb_legacy_pitch, self.tgsb_legacy_pitch_modes
            ),
            "legacy_pitch_inflection_scale": self.slider_tgsb_legacy_inflection.GetValue(),
            "legacy_pitch_inflection_scale_enabled": self.chk_tgsb_legacy_inflection.GetValue(),
            "stop_closure_mode": self._selected_tgsb_option(
                self.combo_tgsb_stop_closure, self.tgsb_stop_closure_modes
            ),
            "spelling_diphthong_mode": self._selected_tgsb_option(
                self.combo_tgsb_spelling, self.tgsb_spelling_modes
            ),
            "rate_boost": self.chk_tgsb_rate_boost.GetValue(),
            "year_splitting": self.chk_tgsb_year_splitting.GetValue(),
            "thousands_separator_comma_to_space": self.chk_tgsb_thousands.GetValue(),
            **{
                key: slider.GetValue()
                for key, slider in self.tgsb_sliders.items()
            },
        }

    def _selected_tgsb_option(self, control, options):
        selection = control.GetSelection()
        return options[selection][0] if 0 <= selection < len(options) else None

    def _al_cambiar_legacy_inflection(self, event):
        engine = getattr(self.admin_tts, "tgsb_engine", None)
        capabilities = (
            engine.get_capabilities()
            if engine and hasattr(engine, "get_capabilities")
            else {}
        )
        self.slider_tgsb_legacy_inflection.Enable(
            self.chk_tgsb_legacy_inflection.GetValue()
            and self.panel_tgsb.IsShown()
            and capabilities.get("language_pack_settings", False)
        )

    def _actualizar_disponibilidad_upsampler(self, sintetizador):
        supported = sintetizador in {"sapi5", "sapi4"}
        self.chk_upsampler.Enable(supported)
        if sintetizador == "sapi4":
            texto = (
                _("SAPI 4 delivers audio to the CSRA process for capture and playback; this may add latency. The effect requires 16-bit mono PCM at 48 kHz or less; other formats play compatible PCM without Upsampler. Non-PCM or WAVEFORMATEXTENSIBLE formats are not supported for capture.")
            )
        elif sintetizador == "sapi5":
            texto = (
                _("Procesa el audio PCM de SAPI 5 en Rust. Si la voz genera un "
                  "formato no compatible, CSRA reproduce el audio original.")
            )
        else:
            texto = _("Upsampler is available only for SAPI synthesizers.")
        self.lbl_upsampler.SetLabel(texto)
        self.lbl_upsampler.Wrap(500)

    def al_cambiar_voz(self, event):
        pass

    def _obtener_ajustes_actuales(self):
        synth = self.synth_ids[self.combo_synth.GetSelection()]
        sel_voz = self.combo_voz.GetSelection()
        indice_voz = 1 if synth in ("tgspeechbox", "sapi4") else 0
        if 0 <= sel_voz < len(self.voces_actuales):
            indice_voz = self.voces_actuales[sel_voz].get("indice", sel_voz)

        velocidad = self.slider_vel.GetValue()
        tono = self.slider_tono.GetValue()
        volumen = self.slider_vol.GetValue()
        return synth, indice_voz, velocidad, tono, volumen

    def al_probar_voz(self, event):
        synth, indice_voz, velocidad, tono, volumen = self._obtener_ajustes_actuales()
        try:
            getattr(self.admin_tts, "set_upsampler", getattr(self.admin_tts, "establecer_upsampler", lambda *a, **k: None))(
                self.chk_upsampler.GetValue()
            )
            getattr(self.admin_tts, "switch_synthesizer", getattr(self.admin_tts, "cambiar_sintetizador", lambda *a, **k: None))(synth)
            if getattr(self.admin_tts, "current_engine", getattr(self.admin_tts, "motor_actual", None)):
                engine = getattr(
                    self.admin_tts, "current_engine",
                    getattr(self.admin_tts, "motor_actual", None),
                )
                engine.select_voice(indice_voz)
                engine.set_rate(velocidad)
                engine.set_pitch(tono)
                engine.set_volume(volumen)
                if synth == "tgspeechbox" and hasattr(engine, "set_settings"):
                    engine.set_settings(self._obtener_ajustes_tgsb())
                elif synth not in {"sapi4", "sapi5"} and hasattr(engine, "set_settings"):
                    engine.set_settings(self._obtener_ajustes_driver())
            self.admin_tts.speak(_("This is a CSRA voice test."), interrupt=True)
        except Exception as e:
            wx.MessageBox(
                _("Error testing voice: {}").format(e),
                _("Voice error"),
                wx.OK | wx.ICON_ERROR,
                self,
            )

    def on_open_sounds_folder(self, event):
        try:
            os.makedirs(SOUNDS_DIR, exist_ok=True)
            os.startfile(SOUNDS_DIR)
        except OSError as error:
            wx.MessageBox(
                _("Could not open sounds folder: {}").format(error),
                _("Sound theme error"),
                wx.OK | wx.ICON_ERROR,
                self,
            )

    def on_open_addons_folder(self, event):
        try:
            os.makedirs(ADDONS_DIR, exist_ok=True)
            os.startfile(ADDONS_DIR)
        except OSError as error:
            wx.MessageBox(
                _("Could not open add-ons folder: {}").format(error),
                _("Add-ons error"),
                wx.OK | wx.ICON_ERROR,
                self,
            )

    def on_read_addon_documentation(self, event):
        extensions = addons_of_type("extension")
        if not extensions:
            wx.MessageBox(
                _("No installed extensions provide HTML documentation."),
                _("Add-on documentation"),
                wx.OK | wx.ICON_INFORMATION,
                self,
            )
            return
        dialogo = wx.SingleChoiceDialog(
            self,
            _("Choose an extension"),
            _("Add-on documentation"),
            [addon["name"] for addon in extensions],
        )
        try:
            if dialogo.ShowModal() != wx.ID_OK:
                return
            addon = extensions[dialogo.GetSelection()]
        finally:
            dialogo.Destroy()
        document = get_addon_documentation(addon, detect_system_language())
        if document is None:
            wx.MessageBox(
                _("This extension has no documentation for your language or English."),
                _("Add-on documentation"),
                wx.OK | wx.ICON_INFORMATION,
                self,
            )
            return
        import wx.html2

        viewer = wx.Dialog(self, title=addon["name"], size=(720, 560))
        webview = wx.html2.WebView.New(viewer)
        document_url = document.resolve().as_uri()

        def restrict_document_navigation(navigation_event):
            target_url = navigation_event.GetURL()
            if target_url != document_url and not target_url.startswith(document_url + "#"):
                navigation_event.Veto()

        webview.Bind(
            wx.html2.EVT_WEBVIEW_NAVIGATING,
            restrict_document_navigation,
        )
        webview.LoadURL(document_url)
        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(webview, 1, wx.EXPAND | wx.ALL, 8)
        viewer.SetSizer(sizer)
        viewer.Centre()
        viewer.ShowModal()
        viewer.Destroy()

    def on_install_addon(self, event):
        dialogo = wx.FileDialog(
            self,
            _("Select a CSRA add-on"),
            wildcard=_("CSRA add-ons (*.csraplugin)|*.csraplugin"),
            style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,
        )
        try:
            if dialogo.ShowModal() != wx.ID_OK:
                return
            package_path = dialogo.GetPath()
            try:
                preview = inspect_addon_package(package_path)
            except (OSError, ValueError, zipfile.BadZipFile) as error:
                wx.MessageBox(
                    _("Could not inspect add-on: {}").format(error),
                    _("Add-ons error"),
                    wx.OK | wx.ICON_ERROR,
                    self,
                )
                return
            permissions = preview.get("permissions", [])
            permission_text = (
                "\n\nDeclared permissions: " + ", ".join(permissions)
                if permissions
                else ""
            )
            confirmacion = wx.MessageBox(
                _(
                    "Install only add-ons from sources you trust. "
                    "CSRA Script can run functions and loops and call reader APIs. "
                    "Declared permissions are checked against the APIs the script uses."
                ) + permission_text + "\n\n" + _("Continue?"),
                _("Install add-on"),
                wx.YES_NO | wx.ICON_WARNING,
                self,
            )
            if confirmacion != wx.YES:
                return
            try:
                addon = install_addon(package_path)
            except (OSError, ValueError, zipfile.BadZipFile) as error:
                wx.MessageBox(
                    _("Could not install add-on: {}").format(error),
                    _("Add-ons error"),
                    wx.OK | wx.ICON_ERROR,
                    self,
                )
                return
        finally:
            dialogo.Destroy()

        self.languages = available_languages()
        self.languages = self.languages
        self.languages = getattr(self, "languages", self.languages)
        self.language_combo.Set([language.get("name", language.get("nombre", language.get("locale",""))) for language in self.languages])
        locale_code = addon.get("locale")
        if locale_code:
            indice = next(
                (
                    indice
                    for indice, language in enumerate(self.languages)
                    if language["locale"] == locale_code
                ),
                wx.NOT_FOUND,
            )
            if indice != wx.NOT_FOUND:
                self.language_combo.SetSelection(indice)
        self.on_refresh_sound_themes(None)
        if addon["type"] == "sound_theme":
            tema_id = f"addon:{addon['id']}"
            indice_tema = next(
                (
                    indice
                    for indice, identificador in enumerate(self.sound_themes)
                    if identificador == tema_id
                ),
                wx.NOT_FOUND,
            )
            if indice_tema != wx.NOT_FOUND:
                self.sound_theme_combo.SetSelection(indice_tema)
        wx.MessageBox(
            _("Add-on installed: {}.").format(addon["name"]),
            _("CSRA Add-ons"),
            wx.OK | wx.ICON_INFORMATION,
            self,
        )
        for announcement in addon.get("install_announcements", []):
            wx.MessageBox(
                announcement,
                _("Message from {}").format(addon["name"]),
                wx.OK | wx.ICON_INFORMATION,
                self,
            )

    def on_refresh_sound_themes(self, event):
        general = self.admin_tts.config.get("general", {})
        tema_actual = general.get("sound_theme", general.get("tema_sonido", default_sound_theme()))
        keyboard_theme_actual = general.get(
            "keyboard_sound_theme", default_keyboard_sound_theme()
        )
        self.sound_themes = get_sound_themes()
        self.sound_theme_combo.Set([tema.get("name", tema.get("nombre", id_)) for id_, tema in self.sound_themes.items()])
        for indice, identificador in enumerate(self.sound_themes):
            self.sound_theme_combo.SetClientData(indice, identificador)
        indice_tema = next(
            (
                indice
                for indice, identificador in enumerate(self.sound_themes)
                if identificador == tema_actual
            ),
            0,
        )
        self.sound_theme_combo.SetSelection(indice_tema)
        self.keyboard_themes = get_keyboard_sound_themes()
        self.combo_keyboard_theme.Set(
            [
                theme.get("name", theme.get("nombre", identifier))
                for identifier, theme in self.keyboard_themes.items()
            ]
        )
        for index, identifier in enumerate(self.keyboard_themes):
            self.combo_keyboard_theme.SetClientData(index, identifier)
        keyboard_index = next(
            (
                index
                for index, identifier in enumerate(self.keyboard_themes)
                if identifier == keyboard_theme_actual
            ),
            0,
        )
        self.combo_keyboard_theme.SetSelection(keyboard_index)

    def _actualizar_estado_jab(self):
        try:
            enabled = is_bridge_enabled()
        except OSError as error:
            self.lbl_jab_status.SetLabel(
                _("Could not read the Java accessibility settings: {}").format(error)
            )
            self.btn_enable_jab.Enable()
            return

        if enabled:
            self.lbl_jab_status.SetLabel(
                _(
                    "Java Access Bridge is enabled in .accessibility.properties. "
                    "CSRA can announce focused Java controls only; screen review "
                    "and object navigation are not supported for Java. "
                    "Restart Java applications for this setting to take effect."
                )
            )
            self.btn_enable_jab.Disable()
        else:
            self.lbl_jab_status.SetLabel(
                _(
                    "The per-user Java Access Bridge setting is not enabled. CSRA can add "
                    "the same properties used by NVDA. The CSRA reader announces focused "
                    "Java controls only; screen review and object navigation are not supported."
                )
            )
            self.btn_enable_jab.Enable()
        self.lbl_jab_status.Wrap(500)
        self.Layout()

    def al_habilitar_jab(self, event):
        confirm = wx.MessageBox(
            _(
                "CSRA will add Java Access Bridge settings to your per-user "
                ".accessibility.properties file and preserve existing entries. "
                "You must restart Java applications for the change to take effect. "
                "CSRA supports focus announcements for Java controls only. Continue?"
            ),
            _("Enable Java Access Bridge"),
            wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION,
            self,
        )
        if confirm != wx.YES:
            return
        try:
            enable_bridge()
        except (OSError, ValueError) as error:
            wx.MessageBox(
                _("Could not update Java accessibility settings: {}").format(error),
                _("Java Access Bridge"),
                wx.OK | wx.ICON_ERROR,
                self,
            )
        self._actualizar_estado_jab()

    def al_aceptar(self, event):
        synth, indice_voz, velocidad, tono, volumen = self._obtener_ajustes_actuales()
        tgspeechbox_settings = None
        if synth == "tgspeechbox":
            tgspeechbox_settings = self._obtener_ajustes_tgsb()
        driver_settings = (
            self._obtener_ajustes_driver()
            if synth not in {"tgspeechbox", "sapi4", "sapi5"}
            else None
        )
        getattr(self.admin_tts, "apply_settings", getattr(self.admin_tts, "aplicar_ajustes", lambda *a, **k: None))(
            synth, indice_voz, velocidad, tono, volumen, tgspeechbox_settings,
            driver_settings,
        )

        # Guardar opciones generales
        modo_pitido = self.chk_pitido.GetValue()
        modo_privacidad = self.chk_privacidad.GetValue()
        seleccion_tema = self.sound_theme_combo.GetSelection()
        tema_sonido = (
            self.sound_theme_combo.GetClientData(seleccion_tema)
            if seleccion_tema != wx.NOT_FOUND
            else default_sound_theme()
        )
        keyboard_selection = self.combo_keyboard_theme.GetSelection()
        keyboard_theme = (
            self.combo_keyboard_theme.GetClientData(keyboard_selection)
            if keyboard_selection != wx.NOT_FOUND
            else default_keyboard_sound_theme()
        )
        progress_selection = self.combo_progress_report.GetSelection()
        progress_report = (
            self.combo_progress_report.GetClientData(progress_selection)
            if progress_selection != wx.NOT_FOUND
            else "beep"
        )
        opciones_sonido = {
            "navigation_sounds": self.chk_sonidos_navegacion.GetValue(),
            "typing_sounds": self.chk_sonidos_escritura.GetValue(),
            "typing_sounds_only_in_edit_fields": self.chk_sonidos_solo_edicion.GetValue(),
            "progress_sounds": progress_report in ("beep", "both"),
            "progress_report": progress_report,
            "list_numbers": self.chk_numeros_lista.GetValue(),
            "sound_theme": tema_sonido or default_sound_theme(),
            "keyboard_sound_theme": keyboard_theme
            or default_keyboard_sound_theme(),
        }
        language_selection = self.language_combo.GetSelection()
        language = (
            self.languages[language_selection]["locale"]
            if 0 <= language_selection < len(self.languages)
            else "es"
        )
        previous_language = self.admin_tts.config.get("general", {}).get(
            "language", self.admin_tts.config.get("general", {}).get("language", "en")
        )
        upsampler_habilitado = self.chk_upsampler.GetValue()
        try:
            set_language(language)
        except (RuntimeError, ValueError) as error:
            wx.MessageBox(
                _("Could not activate selected language: {}").format(error),
                _("Translation error"),
                wx.OK | wx.ICON_ERROR,
                self,
            )
            return
        self.admin_tts.config.setdefault("general", {}).update({
            "password_beep_mode": modo_pitido, "modo_pitido_contrasena": modo_pitido,
            "privacy_mode": modo_privacidad, "modo_privacidad": modo_privacidad,
            "upsampler_enabled": upsampler_habilitado, "upsampler_habilitado": upsampler_habilitado,
            "language": language, "language": language,
            **opciones_sonido,
        })
        getattr(self.admin_tts, "set_upsampler", getattr(self.admin_tts, "establecer_upsampler", lambda *a, **k: None))(upsampler_habilitado)
        getattr(self.admin_tts, "save_config", getattr(self.admin_tts, "guardar_configuracion", lambda: None))()

        if self.app_csra:
            self.app_csra.password_beep_mode = modo_pitido
            self.app_csra.privacy_mode = modo_privacidad
            for key, value in opciones_sonido.items():
                setattr(self.app_csra, key, value)
            # Keep runtime behavior consistent even if config was manually edited.
            if hasattr(self.app_csra, "progress_report"):
                if self.app_csra.progress_report not in {"off", "beep", "speak", "both"}:
                    self.app_csra.progress_report = "beep" if getattr(self.app_csra, "progress_sounds", True) else "off"
                self.app_csra.progress_sounds = self.app_csra.progress_report in ("beep", "both")
            if self.app_csra.sounds:
                self.app_csra.sounds.change_theme(opciones_sonido["sound_theme"])
                self.app_csra.sounds.change_keyboard_theme(
                    opciones_sonido["keyboard_sound_theme"]
                )

        mensaje = _("Settings saved")
        if language != previous_language:
            message = _("Settings saved. Restart CSRA to apply the new language to the entire interface.")
            self.admin_tts.speak(message, interrupt=True)
            self.EndModal(wx.ID_OK)
            return
        self.admin_tts.speak(mensaje, interrupt=True)
        self.EndModal(wx.ID_OK)

    def al_cancelar(self, event):
        # Revertir al estado inicial si se probaron otros valores
        try:
            getattr(self.admin_tts, "switch_synthesizer", getattr(self.admin_tts, "cambiar_sintetizador", lambda *a, **k: None))(self.params_originales["sintetizador"])
            getattr(self.admin_tts, "set_upsampler", getattr(self.admin_tts, "establecer_upsampler", lambda *a, **k: None))(
                self.params_originales["upsampler_habilitado"]
            )
            if getattr(self.admin_tts, "current_engine", getattr(self.admin_tts, "motor_actual", None)):
                getattr(self.admin_tts, "current_engine", getattr(self.admin_tts, "motor_actual", None)).select_voice(self.params_originales["indice_voz"])
                getattr(self.admin_tts, "current_engine", getattr(self.admin_tts, "motor_actual", None)).set_rate(self.params_originales["velocidad"])
                getattr(self.admin_tts, "current_engine", getattr(self.admin_tts, "motor_actual", None)).set_pitch(self.params_originales["tono"])
                getattr(self.admin_tts, "current_engine", getattr(self.admin_tts, "motor_actual", None)).set_volume(self.params_originales["volumen"])
                if self.synth_original not in {"tgspeechbox", "sapi4", "sapi5"}:
                    getattr(self.admin_tts, "current_engine").set_settings(
                        self.params_originales["driver_settings"]
                    )
        except Exception as e:
            print("Error revirtiendo configuraciÃ³n:", e)
        self.EndModal(wx.ID_CANCEL)


def _crear_menu_csra(al_abrir_config, al_salir):
    menu = wx.Menu()
    item_config = menu.Append(wx.ID_ANY, _("&Settings..."))
    menu.AppendSeparator()
    item_salir = menu.Append(wx.ID_EXIT, _("E&xit"))
    menu.Bind(wx.EVT_MENU, lambda evt: al_abrir_config(), item_config)
    menu.Bind(wx.EVT_MENU, lambda evt: al_salir(), item_salir)
    return menu


class CSRATaskBarIcon(wx.adv.TaskBarIcon):
    """System tray icon for CSRA."""

    def __init__(self, al_abrir_config, al_salir):
        super().__init__()
        self.al_abrir_config = al_abrir_config
        self.al_salir = al_salir
        self.SetIcon(crear_icono_defecto(), _("CSRA - Screen Reader"))
        self.Bind(wx.adv.EVT_TASKBAR_LEFT_DCLICK, self.al_doble_clic)

    def CreatePopupMenu(self):
        return _crear_menu_csra(self.al_abrir_config, self.al_salir)

    def al_doble_clic(self, event):
        self.al_abrir_config()


def mostrar_menu_csra(ventana, al_abrir_config, al_salir):
    """Show an accessible, keyboard-navigable action selector."""
    if ventana is None:
        return
    dialogo = wx.SingleChoiceDialog(
        None,
        "Elige una acción con las flechas y pulsa Intro.",
        "Menú de CSRA",
        ["Configuración...", "Salir"],
    )
    dialogo.SetSelection(0)
    try:
        if dialogo.ShowModal() != wx.ID_OK:
            return
        seleccion = dialogo.GetSelection()
    finally:
        dialogo.Destroy()
    if seleccion == 0:
        al_abrir_config()
    elif seleccion == 1:
        al_salir()


_dialogo_activo: Optional[DialogoConfiguracionCSRA] = None

def mostrar_dialogo_configuracion(admin_tts, app_csra=None):
    """Abre el diÃ¡logo de configuraciÃ³n garantizando una Ãºnica instancia visible."""
    global _dialogo_activo
    if _dialogo_activo is not None:
        try:
            _dialogo_activo.Raise()
            _dialogo_activo.SetFocus()
            return
        except Exception:
            _dialogo_activo = None

    dlg = DialogoConfiguracionCSRA(None, admin_tts, app_csra)
    _dialogo_activo = dlg
    try:
        dlg.ShowModal()
    finally:
        dlg._timer_voces.Stop()
        dlg.Destroy()
        _dialogo_activo = None





# compatibility/new API wrappers
def show_csra_menu(window, on_open_settings, on_exit):
    return mostrar_menu_csra(window, on_open_settings, on_exit)

def show_settings_dialog(tts_manager, app=None):
    return mostrar_dialogo_configuracion(tts_manager, app)

# legacy name compatibility for tray/menu callbacks
CSRATaskBarIcon  # keep
