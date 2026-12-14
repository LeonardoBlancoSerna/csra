import hashlib
import os
import queue
import random
import sys
import tempfile
import threading
import unittest
import wave
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "python"))

from csra import Upsampler as UpsamplerRust
from csra.tts import _create_upsampled_wav, _create_upsampled_wav_from_bytes


class UpsamplerRustTests(unittest.TestCase):
    def test_salida_rust_coincide_con_el_vector_dsp_de_referencia(self):
        aleatorio = random.Random(17)
        muestras = [aleatorio.randint(-32768, 32767) for _ in range(512)]
        datos = b"".join(muestra.to_bytes(2, "little", signed=True) for muestra in muestras)
        nativo = UpsamplerRust()

        for nombre, valor in (
            ("strength", 170),
            ("treble", 125),
            ("resonance", 37),
            ("filter_strength", 148),
            ("saturation", 112),
        ):
            nativo.set_param(nombre, valor)

        self.assertEqual(
            hashlib.sha256(nativo.process(datos)).hexdigest(),
            "af28996bb47c8cbfe0d3496c11958e95b4f4a6fd1692da844afbff62feb0cdef",
        )

    def test_set_param_rechaza_nombres_desconocidos(self):
        with self.assertRaises(ValueError):
            UpsamplerRust().set_param("invalido", 100)

    def test_voz_upsampled_se_envia_a_worker_sin_invocar_com_en_el_hilo_llamador(self):
        from unittest.mock import Mock, patch

        from csra.tts import SAPI5Engine

        motor = object.__new__(SAPI5Engine)
        motor._upsampler_closing = False
        motor._upsampler_lock = threading.Lock()
        motor._upsampler_generation = 0
        motor._upsampler_queue = queue.Queue(maxsize=32)
        motor._upsampler_thread = None
        motor.voice_index = 2
        motor.rate_pct = 60
        motor.pitch_pct = 45
        motor.volume_pct = 80
        motor.voice = Mock()

        with patch("csra.tts.threading.Thread") as hilo:
            with patch("csra.tts.winsound.PlaySound"):
                motor._speak_upsampled("texto de prueba", True)

        hilo.return_value.start.assert_called_once_with()
        motor.voice.Speak.assert_not_called()
        comando = motor._upsampler_queue.get_nowait()
        self.assertEqual(comando[1], "texto de prueba")
        self.assertEqual(comando[2]["voice_index"], 2)

    def test_wav_resultante_multiplica_frecuencia_y_conserva_duracion(self):
        with tempfile.TemporaryDirectory() as directorio:
            ruta = Path(directorio) / "entrada.wav"
            with wave.open(str(ruta), "wb") as archivo:
                archivo.setnchannels(1)
                archivo.setsampwidth(2)
                archivo.setframerate(22050)
                archivo.writeframes(b"\0\0" * 64)

            class UpsamplerFalso:
                def reset(self):
                    pass

                def process(self, datos):
                    return b"\0\0" * (len(datos) // 2 * 4)

            resultado = _create_upsampled_wav(ruta, UpsamplerFalso())

        import io

        with wave.open(io.BytesIO(resultado), "rb") as archivo:
            self.assertEqual(archivo.getframerate(), 88200)
            self.assertEqual(archivo.getnframes(), 256)
            self.assertEqual(archivo.getnframes() / archivo.getframerate(), 64 / 22050)

    def test_wav_no_pcm16_se_rechaza_con_error_explicito(self):
        with tempfile.TemporaryDirectory() as directorio:
            ruta = Path(directorio) / "entrada.wav"
            with wave.open(str(ruta), "wb") as archivo:
                archivo.setnchannels(1)
                archivo.setsampwidth(1)
                archivo.setframerate(22050)
                archivo.writeframes(b"\0" * 16)

            with self.assertRaisesRegex(RuntimeError, "requires 16-bit PCM"):
                _create_upsampled_wav(ruta, UpsamplerRust())

    def test_sapi4_capturado_se_procesa_en_memoria_y_exige_mono(self):
        import io

        entrada = io.BytesIO()
        with wave.open(entrada, "wb") as archivo:
            archivo.setnchannels(1)
            archivo.setsampwidth(2)
            archivo.setframerate(22050)
            archivo.writeframes(b"\0\0" * 64)

        resultado = _create_upsampled_wav_from_bytes(
            entrada.getvalue(), UpsamplerRust(), require_mono=True
        )
        with wave.open(io.BytesIO(resultado), "rb") as archivo:
            self.assertEqual(archivo.getnchannels(), 1)
            self.assertEqual(archivo.getframerate(), 88200)
            self.assertEqual(archivo.getnframes(), 256)

        stereo = io.BytesIO()
        with wave.open(stereo, "wb") as archivo:
            archivo.setnchannels(2)
            archivo.setsampwidth(2)
            archivo.setframerate(22050)
            archivo.writeframes(b"\0\0\0\0" * 4)
        with self.assertRaisesRegex(RuntimeError, "requires mono audio"):
            _create_upsampled_wav_from_bytes(
                stereo.getvalue(), UpsamplerRust(), require_mono=True
            )


if __name__ == "__main__":
    unittest.main()

