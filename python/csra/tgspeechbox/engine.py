# -*- coding: utf-8 -*-
"""Motor de síntesis por formantes TGSpeechBox integrado para CSRA."""

from __future__ import annotations

import ctypes
import json
import os
import queue
import re
import struct
import sys
import tempfile
import threading
import time
import wave
from typing import Any, Dict, List, Optional
import winsound

from csra.csra_core import Upsampler

speechPlayer_frameParam_t = ctypes.c_double


class Frame(ctypes.Structure):
    _fields_ = [(name, speechPlayer_frameParam_t) for name in [
        "voicePitch", "vibratoPitchOffset", "vibratoSpeed", "voiceTurbulenceAmplitude",
        "glottalOpenQuotient", "voiceAmplitude", "aspirationAmplitude",
        "cf1", "cf2", "cf3", "cf4", "cf5", "cf6", "cfN0", "cfNP",
        "cb1", "cb2", "cb3", "cb4", "cb5", "cb6", "cbN0", "cbNP",
        "caNP", "fricationAmplitude",
        "pf1", "pf2", "pf3", "pf4", "pf5", "pf6",
        "pb1", "pb2", "pb3", "pb4", "pb5", "pb6",
        "pa1", "pa2", "pa3", "pa4", "pa5", "pa6",
        "parallelBypass", "preFormantGain", "outputGain", "endVoicePitch",
    ]]


class VoicingTone(ctypes.Structure):
    _fields_ = [
        ("magic", ctypes.c_uint32), ("structSize", ctypes.c_uint32),
        ("structVersion", ctypes.c_uint32), ("dspVersion", ctypes.c_uint32),
        ("voicingPeakPos", ctypes.c_double), ("voicedPreEmphA", ctypes.c_double),
        ("voicedPreEmphMix", ctypes.c_double), ("highShelfGainDb", ctypes.c_double),
        ("highShelfFcHz", ctypes.c_double), ("highShelfQ", ctypes.c_double),
        ("voicedTiltDbPerOct", ctypes.c_double), ("noiseGlottalModDepth", ctypes.c_double),
        ("pitchSyncF1DeltaHz", ctypes.c_double), ("pitchSyncB1DeltaHz", ctypes.c_double),
        ("speedQuotient", ctypes.c_double), ("aspirationTiltDbPerOct", ctypes.c_double),
        ("cascadeBwScale", ctypes.c_double), ("tremorDepth", ctypes.c_double),
        ("nasalBwScale", ctypes.c_double), ("f4FreqScale", ctypes.c_double),
        ("nasalGainScale", ctypes.c_double), ("chorusDepth", ctypes.c_double),
        ("chorusDetuneHz", ctypes.c_double),
    ]


class FrameEx(ctypes.Structure):
    _fields_ = [(name, ctypes.c_double) for name in (
        "creakiness breathiness jitter shimmer sharpness "
        "endCf1 endCf2 endCf3 endPf1 endPf2 endPf3 "
        "fujisakiEnabled fujisakiReset fujisakiPhraseAmp fujisakiPhraseLen "
        "fujisakiAccentAmp fujisakiAccentDur fujisakiAccentLen "
        "transF1Scale transF2Scale transF3Scale transNasalScale "
        "transAmplitudeMode cf7 cb7 cf8 cb8 transSourceHoldRatio "
        "transVoicingHoldRatio"
    ).split()]


FRAME_CALLBACK_TYPE = ctypes.CFUNCTYPE(
    None, ctypes.c_void_p, ctypes.POINTER(Frame), ctypes.c_double, ctypes.c_double, ctypes.c_int
)

# Ajustes de timbres de voz (presets)
PRESETS_VOZ: Dict[str, Dict[str, float]] = {
    "Robert": {
        "voicePitch_mul": 1.10,
        "endVoicePitch_mul": 1.10,
        "cf1_mul": 1.02,
        "cf2_mul": 1.06,
        "cf3_mul": 1.08,
        "cf4_mul": 1.08,
        "cf5_mul": 1.10,
        "cf6_mul": 1.05,
        "cb1_mul": 0.65,
        "cb2_mul": 0.68,
        "cb3_mul": 0.72,
        "cb4_mul": 0.75,
        "cb5_mul": 0.78,
        "cb6_mul": 0.80,
        "glottalOpenQuotient": 0.30,
        "voiceTurbulenceAmplitude_mul": 0.20,
        "fricationAmplitude_mul": 0.75,
        "parallelBypass_mul": 0.70,
        "pa3_mul": 1.08,
        "pa4_mul": 1.15,
        "pa5_mul": 1.20,
        "pa6_mul": 1.25,
        "pb1_mul": 0.72,
        "pb2_mul": 0.75,
        "pb3_mul": 0.78,
        "pb4_mul": 0.80,
        "pb5_mul": 0.82,
        "pb6_mul": 0.85,
        "pf3_mul": 1.06,
        "pf4_mul": 1.08,
        "pf5_mul": 1.10,
        "pf6_mul": 1.00,
        "vibratoPitchOffset": 0.0,
        "vibratoSpeed": 0.0,
    },
    "Adam": {
        "cb1_mul": 1.3,
        "pa6_mul": 1.3,
        "fricationAmplitude_mul": 0.85,
    },
    "Benjamin": {
        "cf1_mul": 1.01,
        "cf2_mul": 1.02,
        "cf4": 3770.0,
        "cf5": 4100.0,
        "cf6": 5000.0,
        "cfNP_mul": 0.9,
        "cb1_mul": 1.3,
        "fricationAmplitude_mul": 0.7,
        "pa6_mul": 1.3,
    },
    "David": {
        "voicePitch_mul": 0.75,
        "endVoicePitch_mul": 0.75,
        "cf1_mul": 0.90,
        "cf2_mul": 0.93,
        "cf3_mul": 0.95,
    },
    "Caleb": {
        "aspirationAmplitude": 1.0,
        "voiceAmplitude": 0.0,
    },
}

LISTA_VOCES_TGSB = [
    {"id": "es-robert", "lang": "es", "preset": "Robert", "nombre": "Español - Robert (Sintética, estilo Eloquence)"},
    {"id": "es-adam", "lang": "es", "preset": "Adam", "nombre": "Español - Adam (Masculina natural)"},
    {"id": "es-benjamin", "lang": "es", "preset": "Benjamin", "nombre": "Español - Benjamin (Masculina suave)"},
    {"id": "es-david", "lang": "es", "preset": "David", "nombre": "Español - David (Masculina grave)"},
    {"id": "es-caleb", "lang": "es", "preset": "Caleb", "nombre": "Español - Caleb (Susurro)"},
    {"id": "es-mx-robert", "lang": "es-mx", "preset": "Robert", "nombre": "Español (México) - Robert (Sintética)"},
    {"id": "es-mx-adam", "lang": "es-mx", "preset": "Adam", "nombre": "Español (México) - Adam (Masculina)"},
    {"id": "en-us-robert", "lang": "en-us", "preset": "Robert", "nombre": "English (US) - Robert"},
    {"id": "en-us-adam", "lang": "en-us", "preset": "Adam", "nombre": "English (US) - Adam"},
    {"id": "en-us-david", "lang": "en-us", "preset": "David", "nombre": "English (US) - David"},
    {"id": "en-gb-robert", "lang": "en-gb", "preset": "Robert", "nombre": "English (UK) - Robert"},
    {"id": "en-gb-adam", "lang": "en-gb", "preset": "Adam", "nombre": "English (UK) - Adam"},
    {"id": "pt-br-robert", "lang": "pt-br", "preset": "Robert", "nombre": "Português (Brasil) - Robert"},
    {"id": "pt-br-adam", "lang": "pt-br", "preset": "Adam", "nombre": "Português (Brasil) - Adam"},
    {"id": "fr-adam", "lang": "fr", "preset": "Adam", "nombre": "Français - Adam"},
    {"id": "de-adam", "lang": "de", "preset": "Adam", "nombre": "Deutsch - Adam"},
    {"id": "it-adam", "lang": "it", "preset": "Adam", "nombre": "Italiano - Adam"},
]

AJUSTES_TGSB_PREDETERMINADOS = {
    "language": "auto",
    "rate_boost": False,
    "inflection": 50,
    "sample_rate": 22050,
    "pause_mode": "short",
    "year_splitting": False,
    "thousands_separator_comma_to_space": False,
    "voice_tilt": 50,
    "noise_glottal_mod": 0,
    "pitch_sync_f1": 50,
    "pitch_sync_b1": 50,
    "speed_quotient": 50,
    "aspiration_tilt": 50,
    "cascade_bw_scale": 50,
    "voice_tremor": 0,
    "chorus_depth": 0,
    "chorus_detune": 33,
    "head_size": 50,
    "frame_ex_creakiness": 0,
    "frame_ex_breathiness": 0,
    "frame_ex_jitter": 0,
    "frame_ex_shimmer": 0,
    "frame_ex_sharpness": 50,
    "legacy_pitch_mode": None,
    "legacy_pitch_inflection_scale": 29,
    "legacy_pitch_inflection_scale_enabled": False,
    "stop_closure_mode": None,
    "spelling_diphthong_mode": None,
}

IDIOMAS_TGSB = (
    ("auto", "Auto (voice language)"),
    ("en-us", "English (US)"),
    ("en-gb", "English (UK)"),
    ("en-au", "English (Australia)"),
    ("en-ca", "English (Canada)"),
    ("zh", "Chinese"),
    ("pt", "Portuguese"),
    ("hu", "Hungarian"),
    ("fi", "Finnish"),
    ("tr", "Turkish"),
    ("bg", "Bulgarian"),
    ("fr", "French"),
    ("es", "Spanish (Spain)"),
    ("es-mx", "Spanish (Mexico)"),
    ("it", "Italian"),
    ("pt-br", "Brazilian Portuguese"),
    ("ro", "Romanian"),
    ("de", "German"),
    ("nl", "Dutch"),
    ("da", "Danish"),
    ("sv", "Swedish"),
    ("cs", "Czech"),
    ("hr", "Croatian"),
    ("pl", "Polish"),
    ("ru", "Russian"),
    ("sk", "Slovak"),
    ("uk", "Ukrainian"),
)

AJUSTES_TGSB_DESLIZADORES = {
    key: (0, 100) for key in (
        "inflection", "voice_tilt", "noise_glottal_mod", "pitch_sync_f1",
        "pitch_sync_b1", "speed_quotient", "aspiration_tilt",
        "cascade_bw_scale", "voice_tremor", "chorus_depth", "chorus_detune",
        "head_size", "frame_ex_creakiness", "frame_ex_breathiness",
        "frame_ex_jitter", "frame_ex_shimmer", "frame_ex_sharpness",
        "legacy_pitch_inflection_scale",
    )
}


def preparar_texto_tgsb(text: str, settings: Dict[str, Any]) -> str:
    if settings.get("year_splitting"):
        text = re.sub(r"\b(\d{2})(\d{2})\b", r"\1 \2", text)
    if settings.get("thousands_separator_comma_to_space"):
        text = re.sub(r"(?<=\d),(?=\d{3}(?:,|\D|$))", " ", text)
    return text


def dividir_texto_tgsb(text: str, pause_mode: str) -> List[tuple]:
    parts = re.split(r"(?<!\d)([,;:!?]+|\.{1,3})(?!\d)", text)
    segments = []
    for index in range(0, len(parts), 2):
        phrase = parts[index].strip()
        if not phrase:
            continue
        separator = parts[index + 1] if index + 1 < len(parts) else ""
        punctuation = separator[-1:] or "."
        if not separator or pause_mode == "off":
            pause_ms = 0
        elif punctuation == ",":
            pause_ms = 50 if pause_mode == "long" else 25
        else:
            pause_ms = 60 if pause_mode == "long" else 35
        segments.append((phrase, punctuation, pause_ms))
    if not segments and text.strip():
        segments.append((text.strip(), ".", 0))
    return segments


class TGSpeechBoxEngine:
    """Motor de síntesis por formantes TGSpeechBox completamente integrado en CSRA."""

    def __init__(self):
        if getattr(sys, "frozen", False):
            self.base_dir = os.path.join(
                os.path.dirname(sys.executable), "csra", "tgspeechbox"
            )
        else:
            self.base_dir = os.path.abspath(os.path.dirname(__file__))
        arch = "x86" if ctypes.sizeof(ctypes.c_void_p) == 4 else "x64"
        self.dll_dir = os.path.join(self.base_dir, arch)
        self.packs_dir = os.path.join(self.base_dir, "packs")
        self.override_dir = os.path.join(
            os.environ.get("APPDATA", os.path.expanduser("~")),
            "CSRA",
            "tgspeechbox-driver-overrides-v1",
        )
        self.sample_rate = 22050

        self.velocidad_pct = 50
        self.tono_pct = 50
        self.volumen_pct = 100
        self.indice_voz = 1
        self.upsampler_enabled = False
        self.ajustes = dict(AJUSTES_TGSB_PREDETERMINADOS)

        self._cola = queue.Queue(maxsize=32)
        self._lock = threading.RLock()
        self._generation = 0
        self._cerrando = False
        self._playback_wakeup = threading.Event()
        self._archivo_reproduccion: Optional[str] = None
        self._fin_reproduccion = 0.0

        self._espeak = None
        self._speech_player_dll = None
        self._frontend_dll = None
        self._frontend_handle = None
        self._set_override_directory = None

        self._iniciar_componentes()
        self._hilo_worker = threading.Thread(
            target=self._bucle_worker,
            name="CSRA-TGSpeechBox",
            daemon=True,
        )
        self._hilo_worker.start()

    def _iniciar_componentes(self):
        if hasattr(os, "add_dll_directory"):
            try:
                os.add_dll_directory(self.dll_dir)
            except OSError:
                pass

        # 1. Cargar e inicializar eSpeak
        espeak_dll_path = os.path.join(self.dll_dir, "espeak.dll")
        if not os.path.isfile(espeak_dll_path):
            raise FileNotFoundError(f"No se encontró espeak.dll en {espeak_dll_path}")

        os.environ["ESPEAK_DATA_PATH"] = self.base_dir
        self._espeak = ctypes.CDLL(espeak_dll_path)
        self._espeak.espeak_Initialize.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_char_p, ctypes.c_int)
        self._espeak.espeak_Initialize.restype = ctypes.c_int
        rc = self._espeak.espeak_Initialize(2, 0, self.base_dir.encode("utf-8"), 0x8000)
        if rc < 0:
            raise RuntimeError(f"Fallo al inicializar eSpeak con código {rc}")

        self._espeak.espeak_SetVoiceByName.argtypes = (ctypes.c_char_p,)
        self._espeak.espeak_SetVoiceByName.restype = ctypes.c_int

        self._espeak.espeak_TextToPhonemes.argtypes = (ctypes.POINTER(ctypes.c_void_p), ctypes.c_int, ctypes.c_int)
        self._espeak.espeak_TextToPhonemes.restype = ctypes.c_void_p

        # 2. Cargar speechPlayer
        sp_dll_path = os.path.join(self.dll_dir, "speechPlayer.dll")
        self._speech_player_dll = ctypes.CDLL(sp_dll_path)
        self._speech_player_dll.speechPlayer_initialize.argtypes = (ctypes.c_int,)
        self._speech_player_dll.speechPlayer_initialize.restype = ctypes.c_void_p

        self._speech_player_dll.speechPlayer_queueFrame.argtypes = (
            ctypes.c_void_p, ctypes.POINTER(Frame), ctypes.c_uint, ctypes.c_uint, ctypes.c_int, ctypes.c_int
        )
        self._speech_player_dll.speechPlayer_queueFrame.restype = None

        self._queue_frame_ex = getattr(
            self._speech_player_dll, "speechPlayer_queueFrameEx", None
        )
        if self._queue_frame_ex:
            self._queue_frame_ex.argtypes = (
                ctypes.c_void_p, ctypes.POINTER(Frame), ctypes.POINTER(FrameEx),
                ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_int,
                ctypes.c_bool,
            )
            self._queue_frame_ex.restype = None

        self._set_voicing_tone = getattr(
            self._speech_player_dll, "speechPlayer_setVoicingTone", None
        )
        self._dsp_version = 0
        get_dsp_version = getattr(
            self._speech_player_dll, "speechPlayer_getDspVersion", None
        )
        if get_dsp_version:
            get_dsp_version.argtypes = ()
            get_dsp_version.restype = ctypes.c_uint
            self._dsp_version = int(get_dsp_version())
        if self._set_voicing_tone:
            self._set_voicing_tone.argtypes = (
                ctypes.c_void_p, ctypes.POINTER(VoicingTone)
            )
            self._set_voicing_tone.restype = None

        self._set_time_stretch = getattr(
            self._speech_player_dll, "speechPlayer_setTimeStretch", None
        )
        if self._set_time_stretch:
            self._set_time_stretch.argtypes = (ctypes.c_void_p, ctypes.c_double)
            self._set_time_stretch.restype = None

        self._speech_player_dll.speechPlayer_synthesize.argtypes = (
            ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_short)
        )
        self._speech_player_dll.speechPlayer_synthesize.restype = ctypes.c_int

        self._speech_player_dll.speechPlayer_terminate.argtypes = (ctypes.c_void_p,)
        self._speech_player_dll.speechPlayer_terminate.restype = None

        # 3. Cargar nvspFrontend
        fe_dll_path = os.path.join(self.dll_dir, "nvspFrontend.dll")
        self._frontend_dll = ctypes.CDLL(fe_dll_path)
        self._frontend_dll.nvspFrontend_create.argtypes = [ctypes.c_char_p]
        self._frontend_dll.nvspFrontend_create.restype = ctypes.c_void_p

        self._frontend_dll.nvspFrontend_setLanguage.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        self._frontend_dll.nvspFrontend_setLanguage.restype = ctypes.c_int

        self._set_override_directory = getattr(
            self._frontend_dll, "nvspFrontend_setOverrideDirectory", None
        )
        if self._set_override_directory:
            self._set_override_directory.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
            self._set_override_directory.restype = None

        self._frontend_dll.nvspFrontend_queueIPA.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_double, ctypes.c_double, ctypes.c_double,
            ctypes.c_char_p, ctypes.c_int, FRAME_CALLBACK_TYPE, ctypes.c_void_p,
        ]
        self._frontend_dll.nvspFrontend_queueIPA.restype = ctypes.c_int

        self._frontend_dll.nvspFrontend_destroy.argtypes = [ctypes.c_void_p]
        self._frontend_dll.nvspFrontend_destroy.restype = None

        self._frontend_handle = self._frontend_dll.nvspFrontend_create(self.packs_dir.encode("utf-8"))
        if not self._frontend_handle:
            raise RuntimeError("Fallo al inicializar nvspFrontend_create con los packs")
        if self._set_override_directory:
            self._set_override_directory(
                self._frontend_handle, self.override_dir.encode("utf-8")
            )

    def _convertir_texto_a_ipa(
        self, text: str, lang: str,
        settings: Optional[Dict[str, Any]] = None,
    ) -> bytes:
        settings = {**self.ajustes, **(settings or {})}
        text = preparar_texto_tgsb(text, settings)
        self._espeak.espeak_SetVoiceByName(lang.encode("utf-8"))
        text_buffer = ctypes.create_unicode_buffer(text)
        text_ptr = ctypes.c_void_p(ctypes.addressof(text_buffer))

        fragmentos = []
        last_ptr = None
        while text_ptr and text_ptr.value:
            if last_ptr == text_ptr.value:
                break
            last_ptr = text_ptr.value
            phoneme_buffer = self._espeak.espeak_TextToPhonemes(ctypes.byref(text_ptr), 3, 0x02)
            if phoneme_buffer:
                fragmentos.append(ctypes.string_at(phoneme_buffer))
            else:
                break
        return b" ".join(fragmentos)

    def _crear_voicing_tone(self, settings: Dict[str, Any]) -> VoicingTone:
        tone = VoicingTone()
        tone.magic = 0x32544F56
        tone.structSize = ctypes.sizeof(VoicingTone)
        tone.structVersion = 4
        tone.dspVersion = self._dsp_version
        tone.voicingPeakPos = 0.91
        tone.voicedPreEmphA = 0.92
        tone.voicedPreEmphMix = 0.35
        tone.highShelfGainDb = 4.0
        tone.highShelfFcHz = 2000.0
        tone.highShelfQ = 0.7
        tone.voicedTiltDbPerOct = (settings["voice_tilt"] - 50) * 24.0 / 50.0
        tone.noiseGlottalModDepth = settings["noise_glottal_mod"] / 100.0
        tone.pitchSyncF1DeltaHz = (settings["pitch_sync_f1"] - 50) * 1.2
        tone.pitchSyncB1DeltaHz = settings["pitch_sync_b1"] - 50
        quotient = settings["speed_quotient"]
        tone.speedQuotient = (
            0.5 + quotient / 50.0 * 1.5
            if quotient <= 50 else 2.0 + (quotient - 50) / 50.0 * 2.0
        )
        tone.aspirationTiltDbPerOct = (settings["aspiration_tilt"] - 50) * 0.24
        bandwidth = settings["cascade_bw_scale"]
        tone.cascadeBwScale = (
            2.0 - bandwidth / 50.0
            if bandwidth <= 50 else 1.0 - (bandwidth - 50) / 50.0 * 0.7
        )
        tone.tremorDepth = settings["voice_tremor"] / 100.0 * 0.4
        head_size = settings["head_size"]
        tone.f4FreqScale = (
            1.25 - head_size / 50.0 * 0.25
            if head_size <= 50 else 1.0 - (head_size - 50) / 50.0 * 0.15
        )
        tone.nasalBwScale = 1.0
        tone.nasalGainScale = 1.0
        tone.chorusDepth = settings["chorus_depth"] / 100.0
        tone.chorusDetuneHz = 0.5 + settings["chorus_detune"] / 100.0 * 4.5
        return tone

    def _crear_frame_ex(self, settings: Dict[str, Any]) -> FrameEx:
        frame_ex = FrameEx()
        frame_ex.creakiness = settings["frame_ex_creakiness"] / 100.0
        frame_ex.breathiness = settings["frame_ex_breathiness"] / 100.0
        frame_ex.jitter = settings["frame_ex_jitter"] / 100.0
        frame_ex.shimmer = settings["frame_ex_shimmer"] / 100.0
        frame_ex.sharpness = 2.0 ** ((settings["frame_ex_sharpness"] - 50.0) / 25.0)
        for field in ("endCf1", "endCf2", "endCf3", "endPf1", "endPf2", "endPf3"):
            setattr(frame_ex, field, float("nan"))
        frame_ex.cf7 = 6500.0
        frame_ex.cb7 = 720.0
        frame_ex.cf8 = 7500.0
        frame_ex.cb8 = 1250.0
        return frame_ex

    def configure(self, settings: Dict[str, Any]):
        for name, value in settings.items():
            if name in AJUSTES_TGSB_DESLIZADORES:
                minimum, maximum = AJUSTES_TGSB_DESLIZADORES[name]
                self.ajustes[name] = max(minimum, min(maximum, int(value)))
            elif name == "sample_rate" and int(value) in (11025, 16000, 22050, 44100):
                self.ajustes[name] = int(value)
            elif name == "language":
                language = str(value)
                if language not in {code for code, _label in IDIOMAS_TGSB}:
                    raise ValueError(f"Unsupported TGSpeechBox language: {language}")
                self.ajustes[name] = language
            elif name == "pause_mode":
                pause_mode = str(value)
                if pause_mode not in ("off", "short", "long"):
                    raise ValueError(f"Unsupported TGSpeechBox pause mode: {pause_mode}")
                self.ajustes[name] = pause_mode
            elif name in {
                "legacy_pitch_mode", "stop_closure_mode",
                "spelling_diphthong_mode",
            }:
                options = {
                    "legacy_pitch_mode": {
                        "espeak_style", "fujisaki_style", "impulse_style",
                        "klatt_style", "legacy",
                    },
                    "stop_closure_mode": {
                        "always", "after-vowel", "vowel-and-cluster", "none",
                    },
                    "spelling_diphthong_mode": {"none", "monophthong"},
                }[name]
                option = None if value is None else str(value)
                if option is not None and option not in options:
                    raise ValueError(f"Unsupported TGSpeechBox {name}: {option}")
                self.ajustes[name] = option
            elif name in {
                "rate_boost", "year_splitting",
                "thousands_separator_comma_to_space",
                "legacy_pitch_inflection_scale_enabled",
            }:
                self.ajustes[name] = bool(value)

    def _write_language_pack_overrides(self):
        if not self._set_override_directory:
            return

        values = {}
        if self.ajustes["legacy_pitch_mode"] is not None:
            values["legacyPitchMode"] = self.ajustes["legacy_pitch_mode"]
        if self.ajustes["legacy_pitch_inflection_scale_enabled"]:
            values["legacyPitchInflectionScale"] = round(
                self.ajustes["legacy_pitch_inflection_scale"] / 100.0 * 2.0, 3
            )
        if self.ajustes["stop_closure_mode"] is not None:
            values["stopClosureMode"] = self.ajustes["stop_closure_mode"]
        if self.ajustes["spelling_diphthong_mode"] is not None:
            values["spellingDiphthongMode"] = self.ajustes["spelling_diphthong_mode"]

        yaml = "settings:\n"
        yaml += "".join(
            "  {}: {}\n".format(
                key,
                json.dumps(value, ensure_ascii=False)
                if isinstance(value, str)
                else value,
            )
            for key, value in values.items()
        )
        language_dir = os.path.join(self.override_dir, "packs", "lang")
        os.makedirs(language_dir, exist_ok=True)
        for language, _label in IDIOMAS_TGSB:
            if language == "auto":
                continue
            target = os.path.join(language_dir, f"{language}-csra.yaml")
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(
                    "w",
                    encoding="utf-8",
                    newline="\n",
                    dir=language_dir,
                    prefix=".csra-",
                    suffix=".tmp",
                    delete=False,
                ) as output:
                    temporary = output.name
                    output.write(yaml)
                os.replace(temporary, target)
            except OSError:
                if temporary and os.path.exists(temporary):
                    os.remove(temporary)
                raise

    def _sintetizar_pcm(
        self, ipa: Any, lang: str, preset_nombre: str,
        velocidad: int, tono: int, volumen: int,
        settings: Optional[Dict[str, Any]] = None,
    ) -> bytes:
        settings = {**self.ajustes, **(settings or {})}
        segments = ipa if isinstance(ipa, list) else [(ipa, ".", 0)]
        sample_rate = settings["sample_rate"]
        sp_instancia = self._speech_player_dll.speechPlayer_initialize(sample_rate)
        if not sp_instancia:
            return b""

        try:
            if self._set_voicing_tone:
                tone = self._crear_voicing_tone(settings)
                self._set_voicing_tone(sp_instancia, ctypes.byref(tone))
            if self._set_time_stretch:
                self._set_time_stretch(
                    sp_instancia, 2.0 if settings["rate_boost"] else 1.0
                )
            frontend_language = (
                f"{lang}-csra"
                if self._set_override_directory
                else lang
            )
            if not self._frontend_dll.nvspFrontend_setLanguage(
                self._frontend_handle, frontend_language.encode("utf-8")
            ):
                raise RuntimeError(
                    f"TGSpeechBox could not load language pack {frontend_language}"
                )
            preset = PRESETS_VOZ.get(preset_nombre, PRESETS_VOZ["Robert"])

            def al_emitir_frame(userData, ptr_frame, duracionMs, fadeMs, userIndex):
                if ptr_frame:
                    for clave, valor in preset.items():
                        if clave.endswith("_mul"):
                            campo = clave[:-4]
                            if hasattr(ptr_frame.contents, campo):
                                setattr(ptr_frame.contents, campo, getattr(ptr_frame.contents, campo) * valor)
                        elif hasattr(ptr_frame.contents, clave):
                            setattr(ptr_frame.contents, clave, valor)

                    muestras_duracion = int(duracionMs * sample_rate / 1000.0)
                    muestras_fade = int(fadeMs * sample_rate / 1000.0)
                    if self._queue_frame_ex:
                        frame_ex = self._crear_frame_ex(settings)
                        self._queue_frame_ex(
                            sp_instancia, ptr_frame, ctypes.byref(frame_ex),
                            ctypes.sizeof(FrameEx), muestras_duracion,
                            muestras_fade, userIndex, False,
                        )
                    else:
                        self._speech_player_dll.speechPlayer_queueFrame(
                            sp_instancia, ptr_frame, muestras_duracion,
                            muestras_fade, userIndex, 0
                        )

            cb = FRAME_CALLBACK_TYPE(al_emitir_frame)

            # Mapeo de velocidad y tono
            # 50% = factor 1.0; 0% = 0.5x; 100% = 2.5x
            factor_velocidad = 0.5 + (velocidad / 100.0) * 2.0
            # 50% = 110 Hz base; 0% = 65 Hz; 100% = 210 Hz
            tono_base = 65.0 + (tono / 100.0) * 145.0
            inflexion = settings["inflection"] / 100.0

            for phonemes, punctuation, pause_ms in segments:
                self._frontend_dll.nvspFrontend_queueIPA(
                    self._frontend_handle,
                    phonemes,
                    factor_velocidad,
                    tono_base,
                    inflexion,
                    punctuation.encode("ascii", errors="ignore") or b".",
                    0,
                    cb,
                    None,
                )
                if pause_ms:
                    silence = Frame()
                    silence.outputGain = 0.0
                    self._speech_player_dll.speechPlayer_queueFrame(
                        sp_instancia, ctypes.byref(silence),
                        int(pause_ms * sample_rate / 1000.0), 0, -1, False,
                    )

            muestras_totales = bytearray()
            tam_bloque = 2048
            bloque = (ctypes.c_short * tam_bloque)()
            factor_vol = max(0.0, min(1.0, volumen / 100.0))

            while True:
                n = self._speech_player_dll.speechPlayer_synthesize(sp_instancia, tam_bloque, bloque)
                if n <= 0:
                    break
                if factor_vol < 0.99:
                    for i in range(n):
                        bloque[i] = int(bloque[i] * factor_vol)
                muestras_totales.extend(ctypes.string_at(ctypes.byref(bloque), n * 2))

            return bytes(muestras_totales)
        finally:
            self._speech_player_dll.speechPlayer_terminate(sp_instancia)

    def speak(self, text: str, interrupt: bool = True):
        if not text:
            return
        with self._lock:
            if self._cerrando:
                return
            if interrupt:
                self._generation += 1
                while True:
                    try:
                        self._cola.get_nowait()
                    except queue.Empty:
                        break
                self._playback_wakeup.set()
                self._detener_audio()
            generation = self._generation

            voz_info = self._obtener_info_voz_actual()
            params = {
                "lang": (
                    voz_info["lang"]
                    if self.ajustes["language"] == "auto"
                    else self.ajustes["language"]
                ),
                "preset": voz_info["preset"],
                "rate": self.velocidad_pct,
                "pitch": self.tono_pct,
                "volume": self.volumen_pct,
                "upsampler": self.upsampler_enabled,
                "settings": dict(self.ajustes),
            }
            command = (generation, text, params, interrupt)
            try:
                self._cola.put_nowait(command)
            except queue.Full:
                try:
                    self._cola.get_nowait()
                except queue.Empty:
                    pass
                try:
                    self._cola.put_nowait(command)
                except queue.Full:
                    pass

    def _detener_audio(self):
        try:
            winsound.PlaySound(None, winsound.SND_PURGE)
        except (RuntimeError, OSError):
            pass
        if self._archivo_reproduccion:
            self._borrar_archivo(self._archivo_reproduccion)
            self._archivo_reproduccion = None
        self._fin_reproduccion = 0.0

    def _borrar_archivo(self, ruta: str):
        try:
            os.remove(ruta)
        except OSError:
            pass

    def _bucle_worker(self):
        while True:
            try:
                item = self._cola.get()
                if item is None:
                    break
                generation, text, params, interrupt = item

                with self._lock:
                    self._playback_wakeup.clear()
                    if generation != self._generation:
                        continue

                # Generar fonemas IPA y síntesis PCM
                settings = params["settings"]
                segments = []
                prepared_text = preparar_texto_tgsb(text, settings)
                for phrase, punctuation, pause_ms in dividir_texto_tgsb(
                    prepared_text, settings["pause_mode"]
                ):
                    ipa_segment = self._convertir_texto_a_ipa(
                        phrase, params["lang"], settings
                    )
                    if ipa_segment:
                        segments.append((ipa_segment, punctuation, pause_ms))
                if not segments:
                    continue

                with self._lock:
                    if generation != self._generation:
                        continue

                pcm = self._sintetizar_pcm(
                    segments,
                    params["lang"],
                    params["preset"],
                    params["rate"],
                    params["pitch"],
                    params["volume"],
                    settings,
                )
                if not pcm:
                    continue

                with self._lock:
                    if generation != self._generation:
                        continue

                frecuencia = params["settings"]["sample_rate"]
                # Procesar con Upsampler si está habilitado
                if params.get("upsampler"):
                    try:
                        upsampler = Upsampler()
                        pcm = upsampler.process(pcm)
                        frecuencia *= 4
                    except Exception as err:
                        print("Fallo Upsampler en TGSpeechBox:", err)

                # Crear archivo temporal WAV
                with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as temp_wav:
                    ruta_wav = temp_wav.name
                    with wave.open(temp_wav, "wb") as wav_file:
                        wav_file.setnchannels(1)
                        wav_file.setsampwidth(2)
                        wav_file.setframerate(frecuencia)
                        wav_file.writeframes(pcm)

                duracion = len(pcm) / (frecuencia * 2.0)

                with self._lock:
                    if generation != self._generation:
                        self._borrar_archivo(ruta_wav)
                        continue

                    # Si no interrumpe, esperar a que termine la reproducción anterior
                    if not interrupt and self._archivo_reproduccion:
                        espera = max(0.0, self._fin_reproduccion - time.monotonic())
                    else:
                        espera = 0.0

                if espera:
                    self._playback_wakeup.wait(espera)
                    self._playback_wakeup.clear()

                with self._lock:
                    if generation != self._generation:
                        self._borrar_archivo(ruta_wav)
                        continue
                    self._detener_audio()
                    self._archivo_reproduccion = ruta_wav
                    self._fin_reproduccion = time.monotonic() + duracion
                    winsound.PlaySound(ruta_wav, winsound.SND_FILENAME | winsound.SND_ASYNC)

                    # Timer para limpiar archivo tras reproducir
                    limpieza = threading.Timer(
                        duracion + 2.0, self._borrar_archivo, args=(ruta_wav,)
                    )
                    limpieza.daemon = True
                    limpieza.start()

            except Exception as e:
                print("Error en worker de TGSpeechBox:", e)

    def stop(self):
        with self._lock:
            self._generation += 1
            self._playback_wakeup.set()
            while True:
                try:
                    self._cola.get_nowait()
                except queue.Empty:
                    break
            self._detener_audio()

    def _obtener_info_voz_actual(self) -> Dict[str, Any]:
        if 0 <= self.indice_voz < len(LISTA_VOCES_TGSB):
            return LISTA_VOCES_TGSB[self.indice_voz]
        return LISTA_VOCES_TGSB[0]

    def get_voices(self) -> List[Dict[str, Any]]:
        return [
            {
                "indice": idx,
                "id": v["id"],
                "nombre": v["nombre"],
            }
            for idx, v in enumerate(LISTA_VOCES_TGSB)
        ]

    def select_voice(self, id_or_index: Any):
        if isinstance(id_or_index, int):
            if 0 <= id_or_index < len(LISTA_VOCES_TGSB):
                self.indice_voz = id_or_index
        elif isinstance(id_or_index, str):
            for idx, v in enumerate(LISTA_VOCES_TGSB):
                if v["id"] == id_or_index or v["nombre"] == id_or_index:
                    self.indice_voz = idx
                    break

    def set_rate(self, value_pct: int):
        self.velocidad_pct = max(0, min(100, int(value_pct)))

    def set_pitch(self, value_pct: int):
        self.tono_pct = max(0, min(100, int(value_pct)))

    def set_volume(self, value_pct: int):
        self.volumen_pct = max(0, min(100, int(value_pct)))

    def set_upsampler(self, enabled: bool):
        self.upsampler_enabled = bool(enabled)

    def set_settings(self, settings: Dict[str, Any]):
        with self._lock:
            self.configure(settings)
            self._write_language_pack_overrides()

    def get_capabilities(self) -> Dict[str, bool]:
        return {
            "voicing_tone": bool(self._set_voicing_tone),
            "frame_ex": bool(self._queue_frame_ex),
            "rate_boost": bool(self._set_time_stretch),
            "language_pack_settings": bool(self._set_override_directory),
        }

    def get_parameters(self) -> Dict[str, Any]:
        return {
            "synthesizer": "tgspeechbox",
            "voice_index": self.indice_voz,
            "rate": self.velocidad_pct,
            "pitch": self.tono_pct,
            "volume": self.volumen_pct,
            "upsampler_enabled": self.upsampler_enabled,
            **self.ajustes,
        }

    def close(self):
        with self._lock:
            if not self._cerrando:
                self._cerrando = True
                self._generation += 1
                self._playback_wakeup.set()
                while True:
                    try:
                        self._cola.get_nowait()
                    except queue.Empty:
                        break
                self._detener_audio()
                self._cola.put_nowait(None)

            worker = self._hilo_worker

        if worker is threading.current_thread():
            raise RuntimeError("TGSpeechBox cannot be closed from its worker thread")
        worker.join(timeout=10)
        if worker.is_alive():
            raise RuntimeError("TGSpeechBox worker did not stop within 10 seconds")

        if self._frontend_handle and self._frontend_dll:
            self._frontend_dll.nvspFrontend_destroy(self._frontend_handle)
            self._frontend_handle = None

# compatibility aliases
MotorVozTGSpeechBox = TGSpeechBoxEngine
TGSpeechBoxEngine.hablar = TGSpeechBoxEngine.speak
TGSpeechBoxEngine.callar = TGSpeechBoxEngine.stop
TGSpeechBoxEngine.obtener_voces = TGSpeechBoxEngine.get_voices
TGSpeechBoxEngine.seleccionar_voz = TGSpeechBoxEngine.select_voice
TGSpeechBoxEngine.establecer_velocidad = TGSpeechBoxEngine.set_rate
TGSpeechBoxEngine.establecer_tono = TGSpeechBoxEngine.set_pitch
TGSpeechBoxEngine.establecer_volumen = TGSpeechBoxEngine.set_volume
TGSpeechBoxEngine.establecer_upsampler = TGSpeechBoxEngine.set_upsampler
TGSpeechBoxEngine.obtener_parametros = TGSpeechBoxEngine.get_parameters
TGSpeechBoxEngine.cerrar = TGSpeechBoxEngine.close
