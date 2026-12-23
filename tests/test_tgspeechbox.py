import json
import ctypes
import math
import os
import queue
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "python"))

from csra.tgspeechbox.engine import (
    AJUSTES_TGSB_PREDETERMINADOS,
    FrameEx,
    TGSpeechBoxEngine,
    dividir_texto_tgsb,
    preparar_texto_tgsb,
)


def create_engine_stub():
    engine = object.__new__(TGSpeechBoxEngine)
    engine._cola = queue.Queue(maxsize=32)
    engine._lock = threading.RLock()
    engine._generation = 0
    engine._cerrando = False
    engine._playback_wakeup = threading.Event()
    engine._archivo_reproduccion = None
    engine._fin_reproduccion = 0.0
    engine._hilo_worker = None
    engine._frontend_handle = None
    engine._frontend_dll = None
    engine.sample_rate = 22050
    engine.velocidad_pct = 50
    engine.tono_pct = 50
    engine.volumen_pct = 100
    engine.indice_voz = 0
    engine.upsampler_enabled = False
    engine.ajustes = dict(AJUSTES_TGSB_PREDETERMINADOS)
    engine._dsp_version = 8
    engine._detener_audio = Mock()
    return engine


class TGSpeechBoxEngineTests(unittest.TestCase):
    def test_speak_enqueues_generation_and_synthesis_parameters(self):
        engine = create_engine_stub()
        engine.velocidad_pct = 61
        engine.tono_pct = 42
        engine.volumen_pct = 73

        engine.speak("Hola")

        generation, text, params, interrupt = engine._cola.get_nowait()
        self.assertEqual(generation, 1)
        self.assertEqual(text, "Hola")
        self.assertTrue(interrupt)
        self.assertEqual(
            params,
            {
                "lang": "es",
                "preset": "Robert",
                "rate": 61,
                "pitch": 42,
                "volume": 73,
                "upsampler": False,
                "settings": AJUSTES_TGSB_PREDETERMINADOS,
            },
        )

    def test_worker_passes_matching_parameters_to_pcm_synthesizer(self):
        engine = create_engine_stub()
        engine._generation = 3
        engine._convertir_texto_a_ipa = Mock(return_value=b"ipa")
        engine._sintetizar_pcm = Mock(return_value=b"")
        engine._cola.put_nowait(
            (
                3,
                "Hello",
                {
                    "lang": "en-us",
                    "preset": "Robert",
                    "rate": 67,
                    "pitch": 45,
                    "volume": 82,
                    "upsampler": False,
                    "settings": dict(AJUSTES_TGSB_PREDETERMINADOS),
                },
                True,
            )
        )
        engine._cola.put_nowait(None)

        engine._bucle_worker()

        engine._sintetizar_pcm.assert_called_once_with(
            [(b"ipa", ".", 0)], "en-us", "Robert", 67, 45, 82,
            dict(AJUSTES_TGSB_PREDETERMINADOS),
        )

    def test_close_joins_worker_before_destroying_frontend(self):
        engine = create_engine_stub()
        engine._frontend_handle = 1
        engine._frontend_dll = Mock()
        engine._hilo_worker = threading.Thread(target=engine._bucle_worker)
        engine._hilo_worker.start()

        engine.close()

        self.assertFalse(engine._hilo_worker.is_alive())
        engine._frontend_dll.nvspFrontend_destroy.assert_called_once()
        self.assertIsNone(engine._frontend_handle)

    def test_close_does_not_destroy_frontend_when_worker_is_still_running(self):
        engine = create_engine_stub()
        engine._frontend_handle = 1
        engine._frontend_dll = Mock()
        engine._hilo_worker = Mock()
        engine._hilo_worker.is_alive.return_value = True

        with self.assertRaisesRegex(RuntimeError, "worker did not stop"):
            engine.close()

        engine._hilo_worker.join.assert_called_once_with(timeout=10)
        engine._frontend_dll.nvspFrontend_destroy.assert_not_called()

    def test_tts_manager_applies_saved_rate_pitch_and_volume(self):
        from csra.tts import TTSManager
        from unittest.mock import patch

        manager = object.__new__(TTSManager)
        manager.tgsb_engine = None
        manager.config = {
            "tgspeechbox": {"voice_index": 2, "rate": 63, "pitch": 44, "volume": 78},
            "general": {"upsampler_enabled": True},
        }

        with patch("csra.tts.TGSpeechBoxEngine") as engine_factory:
            manager._ensure_tgsb()

        engine_factory.return_value.select_voice.assert_called_once_with(2)
        engine_factory.return_value.set_rate.assert_called_once_with(63)
        engine_factory.return_value.set_pitch.assert_called_once_with(44)
        engine_factory.return_value.set_volume.assert_called_once_with(78)
        engine_factory.return_value.set_settings.assert_called_once_with(
            manager.config["tgspeechbox"]
        )
        engine_factory.return_value.set_upsampler.assert_called_once_with(True)

    def test_tts_manager_defaults_to_adam(self):
        from csra.tts import TTSManager

        manager = object.__new__(TTSManager)
        manager.tgsb_engine = None
        manager.config = {"tgspeechbox": {}, "general": {}}

        with patch("csra.tts.TGSpeechBoxEngine") as engine_factory:
            manager._ensure_tgsb()

        engine_factory.return_value.select_voice.assert_called_once()
        engine_factory.return_value.set_settings.assert_called_once()

    def test_tgsb_voice_quality_sliders_map_to_native_dsp_values(self):
        engine = create_engine_stub()
        settings = dict(AJUSTES_TGSB_PREDETERMINADOS)
        settings.update({
            "voice_tilt": 100,
            "pitch_sync_f1": 100,
            "speed_quotient": 100,
            "head_size": 0,
            "chorus_depth": 50,
        })

        tone = engine._crear_voicing_tone(settings)

        self.assertEqual(tone.voicedTiltDbPerOct, 24.0)
        self.assertEqual(tone.pitchSyncF1DeltaHz, 60.0)
        self.assertEqual(tone.speedQuotient, 4.0)
        self.assertEqual(tone.f4FreqScale, 1.25)
        self.assertEqual(tone.chorusDepth, 0.5)

    def test_frame_ex_defaults_and_quality_values_follow_native_abi(self):
        engine = create_engine_stub()
        settings = dict(AJUSTES_TGSB_PREDETERMINADOS)
        settings.update({
            "frame_ex_creakiness": 25,
            "frame_ex_sharpness": 75,
        })

        frame_ex = engine._crear_frame_ex(settings)

        self.assertEqual(ctypes.sizeof(FrameEx), 29 * ctypes.sizeof(ctypes.c_double))
        self.assertEqual(frame_ex.creakiness, 0.25)
        self.assertEqual(frame_ex.sharpness, 2.0)
        self.assertTrue(math.isnan(frame_ex.endCf1))

    def test_tgsb_number_reading_options_transform_text(self):
        settings = {
            "year_splitting": True,
            "thousands_separator_comma_to_space": True,
        }

        self.assertEqual(
            preparar_texto_tgsb("En 1999 hubo 1,234,567 casos.", settings),
            "En 19 99 hubo 1 234 567 casos.",
        )

    def test_sapi_settings_do_not_apply_tgspeechbox_controls(self):
        from csra.tts import TTSManager

        manager = object.__new__(TTSManager)
        manager.current_synthesizer = "sapi5"
        manager.current_engine = Mock()
        manager.config = {
            "tgspeechbox": {"voice_index": 1, "voice_tilt": 72},
            "sapi5": {"voice_index": 0, "rate": 50},
        }
        manager.switch_synthesizer = Mock()
        manager.save_config = Mock()

        manager.apply_settings("sapi5", 2, 60, 55, 80, {"voice_tilt": 5})

        manager.current_engine.select_voice.assert_called_once_with(2)
        manager.current_engine.set_rate.assert_called_once_with(60)
        manager.current_engine.set_pitch.assert_called_once_with(55)
        manager.current_engine.set_volume.assert_called_once_with(80)
        manager.current_engine.set_settings.assert_not_called()
        self.assertEqual(manager.config["tgspeechbox"]["voice_tilt"], 72)

    def test_tgsb_settings_are_persisted_and_applied_to_only_tgsb_engine(self):
        from csra.tts import TTSManager

        manager = object.__new__(TTSManager)
        manager.current_synthesizer = "tgspeechbox"
        manager.current_engine = Mock()
        manager.config = {"tgspeechbox": {"voice_index": 1, "voice_tilt": 50}}
        manager.switch_synthesizer = Mock()
        manager.save_config = Mock()
        advanced = {
            "voice_index": 2,
            "rate_boost": True,
            "voice_tilt": 80,
            "stop_closure_mode": "none",
        }

        manager.apply_settings("tgspeechbox", 2, 65, 55, 90, advanced)

        manager.current_engine.set_settings.assert_called_once()
        self.assertEqual(
            manager.config["tgspeechbox"]["voice_tilt"], 80
        )
        self.assertTrue(manager.config["tgspeechbox"]["rate_boost"])
        self.assertEqual(manager.config["tgspeechbox"]["stop_closure_mode"], "none")

    def test_punctuation_pause_modes_split_phrases_and_select_durations(self):
        self.assertEqual(
            dividir_texto_tgsb("Hola, mundo.", "short"),
            [("Hola", ",", 25), ("mundo", ".", 35)],
        )
        self.assertEqual(
            dividir_texto_tgsb("Hola, mundo.", "long"),
            [("Hola", ",", 50), ("mundo", ".", 60)],
        )
        self.assertEqual(
            dividir_texto_tgsb("Hola, mundo.", "off"),
            [("Hola", ",", 0), ("mundo", ".", 0)],
        )

    def test_language_pack_settings_are_written_as_per_user_yaml_overrides(self):
        engine = create_engine_stub()
        engine.override_dir = None
        engine._set_override_directory = Mock()
        with tempfile.TemporaryDirectory() as directory:
            engine.override_dir = directory
            engine.set_settings({
                "legacy_pitch_mode": "legacy",
                "legacy_pitch_inflection_scale": 75,
                "legacy_pitch_inflection_scale_enabled": True,
                "stop_closure_mode": "none",
                "spelling_diphthong_mode": "monophthong",
            })

            with open(
                os.path.join(directory, "packs", "lang", "es-csra.yaml"),
                encoding="utf-8",
            ) as override_file:
                yaml = override_file.read()

        self.assertIn('legacyPitchMode: "legacy"', yaml)
        self.assertIn("legacyPitchInflectionScale: 1.5", yaml)
        self.assertIn('stopClosureMode: "none"', yaml)
        self.assertIn('spellingDiphthongMode: "monophthong"', yaml)

    def test_tgspeechbox_is_selected_by_default_at_startup(self):
        from csra.tts import TTSManager

        manager = object.__new__(TTSManager)
        manager.tgsb_engine = None
        manager.sapi5_engine = None
        manager.sapi4_engine = None
        manager.startup_errors = []
        manager._config_needs_save = False
        manager.config = {
            "synthesizer": "tgspeechbox",
            "tgspeechbox": {"voice_index": 1},
            "sapi5": {},
            "general": {},
        }

        with patch("csra.tts.TGSpeechBoxEngine") as tgsb_factory:
            with patch("csra.tts.MotorVozSAPI5"):
                manager._initialize_engines()

        self.assertEqual(manager.current_synthesizer, "tgspeechbox")
        self.assertIs(manager.current_engine, tgsb_factory.return_value)
        tgsb_factory.return_value.select_voice.assert_called_once()

    def test_legacy_robert_selection_is_preserved(self):
        from csra.tts import TTSManager

        with tempfile.TemporaryDirectory() as directory:
            config_path = os.path.join(directory, "config.json")
            with open(config_path, "w", encoding="utf-8") as config_file:
                json.dump(
                    {"tgspeechbox": {"voice_index": 0}},
                    config_file,
                )
            manager = object.__new__(TTSManager)
            manager._config_needs_save = False
            with patch("csra.tts.CONFIG_PATH", config_path):
                config = manager.load_config()

        self.assertEqual(config["tgspeechbox"]["voice_index"], 0)
        self.assertEqual(config["config_version"], 2)
        self.assertTrue(manager._config_needs_save)

    def test_versioned_explicit_robert_selection_is_preserved(self):
        from csra.tts import TTSManager

        with tempfile.TemporaryDirectory() as directory:
            config_path = os.path.join(directory, "config.json")
            with open(config_path, "w", encoding="utf-8") as config_file:
                json.dump(
                    {
                        "config_version": 2,
                        "tgspeechbox": {"voice_index": 0},
                    },
                    config_file,
                )
            manager = object.__new__(TTSManager)
            manager._config_needs_save = False
            with patch("csra.tts.CONFIG_PATH", config_path):
                config = manager.load_config()

        self.assertEqual(config["tgspeechbox"]["voice_index"], 0)
        self.assertFalse(manager._config_needs_save)

    def test_tts_stop_stops_every_initialized_engine(self):
        from csra.tts import TTSManager

        manager = object.__new__(TTSManager)
        manager._engine_lock = threading.RLock()
        manager.tgsb_engine = Mock()
        manager.sapi5_engine = Mock()
        manager.sapi4_engine = Mock()
        manager.current_engine = manager.tgsb_engine

        manager.stop()

        manager.tgsb_engine.stop.assert_called_once_with()
        manager.sapi5_engine.stop.assert_called_once_with()
        manager.sapi4_engine.stop.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
