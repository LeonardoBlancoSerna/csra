import os
import json
import io
import queue
import subprocess
import threading
import tempfile
import struct
import time
import wave
from abc import ABC, abstractmethod
from typing import List, Dict, Any, Optional
from xml.sax.saxutils import escape
import win32com.client
import winsound
from csra.sounds import default_keyboard_sound_theme, default_sound_theme
from csra.csra_core import Upsampler
from csra.tgspeechbox import TGSpeechBoxEngine
from csra.tgspeechbox.engine import AJUSTES_TGSB_PREDETERMINADOS
from csra.api.v1 import (
    LegacySpeechDriverAdapter,
    SpeechDriverInfo,
    validate_speech_driver,
)
from csra.speech_drivers import SpeechDriverRegistry

CONFIG_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "CSRA")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")


def _create_upsampled_wav(path, processor):
    """Process 16-bit PCM and preserve pitch/duration when upsampling Fs 4x."""
    with wave.open(str(path), "rb") as source:
        return _create_upsampled_wav_from_input(source, processor)


def _create_upsampled_wav_from_input(source, processor, require_mono=False):
    channels = source.getnchannels()
    sample_width = source.getsampwidth()
    sample_rate = source.getframerate()
    params = source.getparams()
    if sample_width != 2:
        raise RuntimeError(
            f"Upsampler requires 16-bit PCM; SAPI produced {sample_width * 8} bits"
        )
    if require_mono and channels != 1:
        raise RuntimeError(
            "Upsampler SAPI 4 requires mono audio; original PCM will be played"
        )
    if sample_rate > 48000:
        raise RuntimeError(
            f"Upsampler does not support input sample rate {sample_rate} Hz"
        )
    pcm = source.readframes(source.getnframes())
    processor.reset()
    processed = processor.process(pcm)
    output = io.BytesIO()
    with wave.open(output, "wb") as dest:
        dest.setparams((channels, sample_width, sample_rate * 4, 0, params.comptype, params.compname))
        dest.writeframes(processed)
    return output.getvalue()


def _create_upsampled_wav_from_bytes(data, processor, require_mono=False):
    with wave.open(io.BytesIO(data), "rb") as source:
        return _create_upsampled_wav_from_input(source, processor, require_mono=require_mono)


def _wav_duration(data):
    with wave.open(io.BytesIO(data), "rb") as wav_file:
        return wav_file.getnframes() / wav_file.getframerate()


def _delete_temp_wav(path):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as error:
        print(f"No se pudo borrar el WAV temporal de reproducciÃ³n: {error}")


def _sapi5_error_message(error: Exception) -> str:
    hresult = getattr(error, "hresult", None)
    if hresult is None and error.args and isinstance(error.args[0], int):
        hresult = error.args[0]
    if hresult is not None and hresult & 0xFFFFFFFF == 0x80040154:
        arquitectura = struct.calcsize("P") * 8
        return (
            f"SAPI 5 is not registered for CSRA's {arquitectura}-bit process. "
            "Install a SAPI 5 voice or component matching this architecture and "
            "a probar. No se puede usar directamente una voz registrada solo para "
            "32 bits desde CSRA de 64 bits."
        )
    return str(error)


class BaseTTS(ABC):
    @abstractmethod
    def speak(self, text: str, interrupt: bool = True):
        pass

    @abstractmethod
    def stop(self):
        pass

    @abstractmethod
    def get_voices(self) -> List[Dict[str, Any]]:
        pass

    @abstractmethod
    def select_voice(self, id_or_index: Any):
        pass

    @abstractmethod
    def set_rate(self, value_pct: int):
        pass

    @abstractmethod
    def set_pitch(self, value_pct: int):
        pass

    @abstractmethod
    def set_volume(self, value_pct: int):
        pass

    @abstractmethod
    def get_parameters(self) -> Dict[str, Any]:
        pass

    @abstractmethod
    def close(self):
        pass


BaseTTS.register(TGSpeechBoxEngine)


class SAPI5Engine(BaseTTS):
    """Motor de sÃ­ntesis mediante SAPI 5 nativo de Windows (64-bit / 32-bit)."""
    def __init__(self):
        try:
            self.voice = win32com.client.Dispatch("SAPI.SpVoice")
        except Exception as error:
            raise RuntimeError(_sapi5_error_message(error)) from error
        self.rate_pct = 50
        self.pitch_pct = 50
        self.volume_pct = 100
        self.voice_index = 0
        self.upsampler_enabled = False
        self._upsampler_queue = queue.Queue(maxsize=32)
        self._upsampler_thread = None
        self._upsampler_lock = threading.Lock()
        self._upsampler_generation = 0
        self._upsampler_closing = False
        self._aplicar_parametros_actuales()

    def _aplicar_parametros_actuales(self):
        try:
            # SAPI 5 Rate va de -10 a 10
            sapi_rate = int(round((self.rate_pct / 100.0) * 20.0 - 10.0))
            self.voice.Rate = max(-10, min(10, sapi_rate))
        except Exception:
            pass

        try:
            self.voice.Volume = max(0, min(100, int(self.volume_pct)))
        except Exception:
            pass

    def speak(self, text: str, interrupt: bool = True):
        if not text:
            return
        if getattr(self, "upsampler_enabled", False):
            self._speak_upsampled(text, interrupt)
            return
        try:
            # Flags: 1 = SPF_ASYNC, 2 = SPF_PURGEBEFORESPEAK, 8 = SPF_IS_XML
            flags = 1
            if interrupt:
                flags |= 2

            # Mapeo de tono para etiquetas XML si se altera del 50%
            sapi_pitch = int(round((self.pitch_pct / 100.0) * 20.0 - 10.0))
            if sapi_pitch != 0:
                flags |= 8
                xml_text = f"<pitch absmiddle='{sapi_pitch}'>{escape(text)}</pitch>"
                self.voice.Speak(xml_text, flags)
            else:
                self.voice.Speak(text, flags)
        except Exception as error:
            # Si falla XML o cualquier bandera, intentar en modo texto plano
            try:
                plain_flags = 1
                if interrupt:
                    plain_flags |= 2
                self.voice.Speak(text, plain_flags)
            except Exception as error_plano:
                message = _sapi5_error_message(error_plano)
                raise RuntimeError(f"Could not play SAPI 5 speech: {message}") from error_plano

    def set_upsampler(self, enabled: bool):
        self.upsampler_enabled = bool(enabled)
        self.stop()

    def _speak_upsampled(self, text: str, interrupt: bool):
        with self._upsampler_lock:
            if self._upsampler_closing:
                return
            if interrupt:
                self._upsampler_generation += 1
                generacion = self._upsampler_generation
                while True:
                    try:
                        self._upsampler_queue.get_nowait()
                    except queue.Empty:
                        break
            else:
                generacion = self._upsampler_generation
            if self._upsampler_thread is None or not self._upsampler_thread.is_alive():
                self._upsampler_thread = threading.Thread(
                    target=self._upsampler_loop,
                    name="CSRA-Upsampler-SAPI5",
                    daemon=True,
                )
                self._upsampler_thread.start()
            parameters = {
                "voice_index": self.voice_index,
                "rate": self.rate_pct,
                "pitch": self.pitch_pct,
                "volume": self.volume_pct,
            }
            comando = (generacion, text, parameters, interrupt)
            try:
                self._upsampler_queue.put_nowait(comando)
            except queue.Full:
                try:
                    self._upsampler_queue.get_nowait()
                except queue.Empty:
                    pass
                try:
                    self._upsampler_queue.put_nowait(comando)
                except queue.Full:
                    print("Could not queue Upsampler speech: queue full")
        if interrupt:
            winsound.PlaySound(None, winsound.SND_PURGE)

    def _upsampler_loop(self):
        pythoncom = None
        com_inicializado = False
        voice = None
        playback_file = None
        playback_end = 0.0
        playback_generation = None
        try:
            import pythoncom

            pythoncom.CoInitialize()
            com_inicializado = True
            voice = win32com.client.Dispatch("SAPI.SpVoice")
            procesador = Upsampler()
            while True:
                comando = self._upsampler_queue.get()
                if comando is None:
                    return
                if comando[0] == "detener":
                    winsound.PlaySound(None, winsound.SND_PURGE)
                    voice.Speak("", 2)
                    if playback_file:
                        _delete_temp_wav(playback_file)
                        playback_file = None
                    continue
                generacion, text, parameters, interrupt = comando
                if self._generation_cancelled(generacion):
                    continue
                if playback_file:
                    if interrupt:
                        winsound.PlaySound(None, winsound.SND_PURGE)
                        _delete_temp_wav(playback_file)
                        playback_file = None
                    else:
                        while time.monotonic() < playback_end:
                            if self._generation_cancelled(playback_generation):
                                winsound.PlaySound(None, winsound.SND_PURGE)
                                _delete_temp_wav(playback_file)
                                playback_file = None
                                break
                            time.sleep(0.05)
                        if self._generation_cancelled(generacion):
                            continue
                        if playback_file:
                            _delete_temp_wav(playback_file)
                            playback_file = None
                try:
                    tokens = voice.GetVoices()
                    indice = parameters["voice_index"]
                    if 0 <= indice < tokens.Count:
                        voice.Voice = tokens.Item(indice)
                    voice.Rate = max(
                        -10, min(10, round(parameters["rate"] / 100 * 20 - 10))
                    )
                    voice.Volume = max(0, min(100, int(parameters["volume"])))
                    wav = self._render_upsampled(
                        voice,
                        text,
                        procesador,
                        parameters["pitch"],
                        generacion,
                    )
                    if not self._generation_cancelled(generacion):
                        with tempfile.NamedTemporaryFile(
                            suffix=".wav", delete=False
                        ) as salida:
                            playback_file = salida.name
                            salida.write(wav)
                        duracion = _wav_duration(wav)
                        winsound.PlaySound(
                            playback_file,
                            winsound.SND_FILENAME | winsound.SND_ASYNC,
                        )
                        playback_end = time.monotonic() + duracion
                        playback_generation = generacion
                        limpieza = threading.Timer(
                            duracion + 2.0,
                            _delete_temp_wav,
                            args=(playback_file,),
                        )
                        limpieza.daemon = True
                        limpieza.start()
                except InterruptedError:
                    continue
                except Exception as error:
                    print(f"No se pudo aplicar Upsampler a SAPI 5: {error}")
                    if not self._generation_cancelled(generacion):
                        flags = 1 | (2 if interrupt else 0)
                        try:
                            voice.Speak(text, flags)
                        except Exception as error_directo:
                            print(f"TambiÃ©n fallÃ³ la voz SAPI 5 sin Upsampler: {error_directo}")
        except Exception as error:
            print(f"No se pudo iniciar el worker Upsampler de SAPI 5: {error}")
        finally:
            if playback_file:
                try:
                    winsound.PlaySound(None, winsound.SND_PURGE)
                except (RuntimeError, OSError) as error:
                    print(f"No se pudo detener la salida Upsampler: {error}")
                _delete_temp_wav(playback_file)
            if com_inicializado and pythoncom:
                voice = None
                try:
                    pythoncom.CoUninitialize()
                except Exception as error:
                    print(f"No se pudo cerrar COM del worker Upsampler: {error}")

    def _generation_cancelled(self, generation):
        with self._upsampler_lock:
            return self._upsampler_closing or generation != self._upsampler_generation

    def _render_upsampled(
        self, voice, texto, procesador, pitch_pct, generacion=None
    ):
        temporal = None
        flujo_original = None
        flujo_archivo = None
        try:
            flujo_original = voice.AudioOutputStream
            flujo_archivo = win32com.client.Dispatch("SAPI.SpFileStream")
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as archivo:
                temporal = archivo.name
            flujo_archivo.Open(temporal, 3, False)
            voice.AudioOutputStream = flujo_archivo
            flags = 2
            tono = int(round((pitch_pct / 100.0) * 20.0 - 10.0))
            if tono:
                texto = f"<pitch absmiddle='{tono}'>{escape(texto)}</pitch>"
                flags |= 8
            voice.Speak(texto, flags | 1)
            while not voice.WaitUntilDone(100):
                if (
                    generacion is not None
                    and self._generation_cancelled(generacion)
                ):
                    voice.Speak("", 2)
                    raise InterruptedError("SÃ­ntesis Upsampler cancelada")
            voice.AudioOutputStream = flujo_original
            flujo_archivo.Close()
            return _create_upsampled_wav(temporal, procesador)
        finally:
            if flujo_original is not None:
                try:
                    voice.AudioOutputStream = flujo_original
                except Exception as error:
                    print(f"No se pudo restaurar la salida de audio SAPI 5: {error}")
            if flujo_archivo is not None:
                try:
                    flujo_archivo.Close()
                except Exception:
                    pass
            if temporal and os.path.exists(temporal):
                try:
                    os.remove(temporal)
                except OSError as error:
                    print(f"No se pudo borrar el WAV temporal de Upsampler: {error}")

    def stop(self):
        with self._upsampler_lock:
            self._upsampler_generation += 1
            while True:
                try:
                    self._upsampler_queue.get_nowait()
                except queue.Empty:
                    break
            if self._upsampler_thread and self._upsampler_thread.is_alive():
                try:
                    self._upsampler_queue.put_nowait(
                        ("detener", self._upsampler_generation)
                    )
                except queue.Full:
                    print("No se pudo encolar la detenciÃ³n de la voz Upsampler")
        try:
            winsound.PlaySound(None, winsound.SND_PURGE)
        except (RuntimeError, OSError) as error:
            print(f"No se pudo detener la reproducciÃ³n Upsampler: {error}")
        try:
            # SFPURGEBEFORESPEAK con cadena vacÃ­a detiene inmediatamente la voz
            self.voice.Speak("", 2)
        except Exception as e:
            print("Error silencing SAPI 5:", e)

    def get_voices(self) -> List[Dict[str, Any]]:
        voces = []
        try:
            tokens = self.voice.GetVoices()
            for i in range(tokens.Count):
                token = tokens.Item(i)
                nombre = token.GetDescription()
                voces.append({
                    "indice": i,
                    "id": token.Id,
                    "nombre": nombre
                })
        except Exception as e:
            print("Error getting SAPI 5 voices:", e)
        return voces

    def select_voice(self, id_or_index: Any):
        try:
            tokens = self.voice.GetVoices()
            if isinstance(id_or_index, int):
                if 0 <= id_or_index < tokens.Count:
                    self.voice.Voice = tokens.Item(id_or_index)
                    self.voice_index = id_or_index
            elif isinstance(id_or_index, str):
                for i in range(tokens.Count):
                    token = tokens.Item(i)
                    if token.Id == id_or_index or token.GetDescription() == id_or_index:
                        self.voice.Voice = token
                        self.voice_index = i
                        break
        except Exception as e:
            print("Error selecting SAPI 5 voice:", e)

    def set_rate(self, value_pct: int):
        self.rate_pct = max(0, min(100, int(value_pct)))
        self._aplicar_parametros_actuales()

    def set_pitch(self, value_pct: int):
        self.pitch_pct = max(0, min(100, int(value_pct)))

    def set_volume(self, value_pct: int):
        self.volume_pct = max(0, min(100, int(value_pct)))
        self._aplicar_parametros_actuales()

    def get_parameters(self) -> Dict[str, Any]:
        return {
            "synthesizer": "sapi5",
            "voice_index": self.voice_index,
            "rate": self.rate_pct,
            "pitch": self.pitch_pct,
            "volume": self.volume_pct
        }

    def close(self):
        with self._upsampler_lock:
            self._upsampler_closing = True
        if self.voice is not None:
            self.stop()
            self.voice = None
        if self._upsampler_thread and self._upsampler_thread.is_alive():
            try:
                self._upsampler_queue.put_nowait(None)
            except queue.Full:
                while True:
                    try:
                        self._upsampler_queue.get_nowait()
                    except queue.Empty:
                        break
                self._upsampler_queue.put_nowait(None)


class SAPI4Engine(BaseTTS):
    """Proxy asÃ­ncrono al worker SAPI 4 ejecutado por Python de 32 bits."""

    def __init__(self):
        self.proc: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()
        self._estado_lock = threading.Lock()
        self._audio_lock = threading.Lock()
        self._comandos = queue.Queue(maxsize=128)
        self._ready_event = threading.Event()
        self._cerrando = False
        self._error = None
        self._error_voces = None
        self.voces_cache: List[Dict[str, Any]] = []
        self._voces_solicitadas = False
        self.voice_index = 1
        self.rate_pct = 50
        self.pitch_pct = 50
        self.volume_pct = 100
        self._min_speed = 70
        self._max_speed = 400
        self._min_pitch = 40
        self._max_pitch = 400
        self.upsampler_enabled = False
        self._audio_generation = 0
        self._audio_path = None
        self._audio_end = 0.0

        self._comandos.put_nowait(({"cmd": "select_voice", "index": self.voice_index}, None))
        self._comandos.put_nowait(({"cmd": "get_params"}, self._recibir_parametros))
        self._hilo = threading.Thread(
            target=self._bucle_puente,
            name="CSRA-SAPI4-proxy",
            daemon=True,
        )
        self._hilo.start()

    @property
    def error(self) -> Optional[str]:
        return self._error

    @property
    def ready(self) -> bool:
        return self._ready_event.is_set() and self._error is None

    @property
    def voice_error(self) -> Optional[str]:
        return self._error_voces

    def _iniciar_puente(self):
        if getattr(sys, "frozen", False):
            worker_path = os.path.join(
                os.path.dirname(sys.executable), "csra", "sapi4_worker.py"
            )
        else:
            worker_path = os.path.join(os.path.dirname(__file__), "sapi4_worker.py")
        interprete = os.environ.get("CSRA_SAPI4_PYTHON")
        cmd = (
            [os.path.expandvars(interprete), worker_path]
            if interprete
            else ["py", "-3.15-32", worker_path]
        )
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                bufsize=1,
            )
            with self._lock:
                if self._cerrando:
                    proc.terminate()
                    proc.wait(timeout=1)
                    proc.stdin.close()
                    proc.stdout.close()
                    return
                else:
                    self.proc = proc
            line = proc.stdout.readline()
            datos = json.loads(line) if line else {}
            if datos.get("status") != "ready":
                raise RuntimeError(f"Error iniciando SAPI 4 worker: {datos.get('message')}")
            if isinstance(datos.get("voices"), list):
                with self._estado_lock:
                    self.voces_cache = datos["voices"]
                    self._voces_solicitadas = True
            self._ready_event.set()
        except Exception as e:
            raise RuntimeError(f"No se pudo iniciar el proxy SAPI 4: {e}") from e

    def _bucle_puente(self):
        proc = None
        try:
            self._iniciar_puente()
            with self._lock:
                proc = self.proc
            while proc and not self._cerrando:
                try:
                    comando, callback = self._comandos.get(timeout=0.1)
                except queue.Empty:
                    if proc.poll() is not None:
                        raise RuntimeError("El worker SAPI 4 terminÃ³ inesperadamente")
                    continue
                if comando is None:
                    break

                proc.stdin.write(json.dumps(comando, ensure_ascii=False) + "\n")
                proc.stdin.flush()
                linea = proc.stdout.readline()
                if not linea:
                    raise RuntimeError("El worker SAPI 4 cerrÃ³ el canal de respuesta")
                respuesta = json.loads(linea)
                if respuesta.get("status") != "ok":
                    print("Error in SAPI 4 proxy:", respuesta.get("message", "invalid response"))
                if respuesta.get("audio_path"):
                    self._reproducir_audio_sapi4(respuesta, comando)
                if callback:
                    callback(respuesta)
        except Exception as error:
            if not self._cerrando:
                self._error = str(error)
                self._ready_event.set()
                print("Error en el proxy SAPI 4:", error)
        finally:
            if proc is None:
                with self._lock:
                    proc = self.proc
            if proc:
                if proc.poll() is None:
                    proc.terminate()
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                for canal in (proc.stdin, proc.stdout):
                    if canal:
                        canal.close()
            with self._lock:
                if self.proc is proc:
                    self.proc = None

    def _cancelar_audio(self):
        with self._audio_lock:
            self._audio_generation += 1
            generacion = self._audio_generation
            ruta = self._audio_path
            self._audio_path = None
            self._audio_end = 0.0
        try:
            winsound.PlaySound(None, winsound.SND_PURGE)
        except (RuntimeError, OSError) as error:
            print("No se pudo detener la reproducciÃ³n SAPI 4:", error)
        if ruta:
            _delete_temp_wav(ruta)
        return generacion

    def _reproducir_audio_sapi4(self, respuesta, comando):
        ruta_captura = respuesta.get("audio_path")
        if not ruta_captura:
            return
        try:
            with open(ruta_captura, "rb") as archivo:
                wav = archivo.read()
        except OSError as error:
            print("No se pudo leer el audio capturado de SAPI 4:", error)
            return
        finally:
            _delete_temp_wav(ruta_captura)

        if self.upsampler_enabled:
            try:
                wav = _create_upsampled_wav_from_bytes(
                    wav, Upsampler(), require_mono=True
                )
            except Exception as error:
                print(
                    "Could not apply Upsampler to SAPI 4 audio; "
                    f"it will be played unprocessed: {error}"
                )

        generacion = respuesta.get(
            "generation", comando.get("generation", self._audio_generation)
        )
        if comando.get("interrupt", True):
            with self._audio_lock:
                if generacion != self._audio_generation:
                    return
        else:
            while True:
                with self._audio_lock:
                    if generacion != self._audio_generation:
                        return
                    espera = self._audio_end - time.monotonic()
                if espera <= 0:
                    break
                time.sleep(min(0.05, espera))

        ruta_reproduccion = None
        try:
            duracion = _wav_duration(wav)
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as salida:
                ruta_reproduccion = salida.name
                salida.write(wav)
            with self._audio_lock:
                if generacion != self._audio_generation:
                    _delete_temp_wav(ruta_reproduccion)
                    return
                ruta_anterior = self._audio_path
                self._audio_path = ruta_reproduccion
                self._audio_end = time.monotonic() + duracion
                winsound.PlaySound(
                    ruta_reproduccion,
                    winsound.SND_FILENAME | winsound.SND_ASYNC,
                )
            if ruta_anterior:
                _delete_temp_wav(ruta_anterior)
            limpieza = threading.Timer(
                duracion + 2.0,
                _delete_temp_wav,
                args=(ruta_reproduccion,),
            )
            limpieza.daemon = True
            limpieza.start()
        except Exception as error:
            if ruta_reproduccion:
                with self._audio_lock:
                    if self._audio_path == ruta_reproduccion:
                        self._audio_path = None
                        self._audio_end = 0.0
                _delete_temp_wav(ruta_reproduccion)
            print(f"No se pudo reproducir el audio SAPI 4: {error}")

    def _encolar_comando(self, cmd_dict: Dict[str, Any], callback=None):
        if self._cerrando:
            return
        if self._error:
            raise RuntimeError(f"SAPI 4 proxy is not available: {self._error}")
        if not self._hilo.is_alive():
            raise RuntimeError("SAPI 4 proxy process is not active")
        try:
            self._comandos.put_nowait((cmd_dict, callback))
        except queue.Full as error:
            raise RuntimeError("SAPI 4 proxy queue is full") from error

    def _recibir_voces(self, respuesta):
        if respuesta.get("status") != "ok":
            self._error_voces = respuesta.get("message", "Could not enumerate SAPI 4 voices")
            return
        voces = [
            {"indice": voz["index"], "id": voz["index"], "nombre": voz["name"]}
            for voz in respuesta.get("voices", [])
        ]
        with self._estado_lock:
            self.voces_cache = voces

    def _recibir_parametros(self, respuesta):
        if respuesta.get("status") != "ok":
            return
        min_speed = respuesta.get("min_speed", 0)
        max_speed = respuesta.get("max_speed", 0)
        min_pitch = respuesta.get("min_pitch", 0)
        max_pitch = respuesta.get("max_pitch", 0)
        with self._estado_lock:
            if max_speed > min_speed:
                self._min_speed = max(50, min_speed)
                self._max_speed = max(self._min_speed + 50, max_speed)
            if max_pitch > min_pitch:
                self._min_pitch = max(30, min_pitch)
                self._max_pitch = max(self._min_pitch + 50, max_pitch)
        self._aplicar_parametros_actuales()

    def _escalar_velocidad(self):
        return int(self._min_speed + (self._max_speed - self._min_speed) * self.rate_pct / 100.0)

    def _escalar_tono(self):
        return int(self._min_pitch + (self._max_pitch - self._min_pitch) * self.pitch_pct / 100.0)

    def _aplicar_parametros_actuales(self):
        self._encolar_comando({"cmd": "set_rate", "value": self._escalar_velocidad()})
        self._encolar_comando({"cmd": "set_pitch", "value": self._escalar_tono()})
        self._encolar_comando({"cmd": "set_volume", "value": self.volume_pct})

    def speak(self, text: str, interrupt: bool = True):
        if not text:
            return
        if interrupt:
            generacion = self._cancelar_audio()
        else:
            with self._audio_lock:
                generacion = self._audio_generation
        self._encolar_comando(
            {
                "cmd": "speak",
                "text": text,
                "interrupt": interrupt,
                "generation": generacion,
            }
        )

    def stop(self):
        self._cancelar_audio()
        self._encolar_comando({"cmd": "stop"})

    def set_upsampler(self, enabled: bool):
        enabled = bool(enabled)
        if enabled != self.upsampler_enabled:
            self._cancelar_audio()
        self.upsampler_enabled = enabled

    def get_voices(self) -> List[Dict[str, Any]]:
        with self._estado_lock:
            voces = list(self.voces_cache)
            if not self._voces_solicitadas:
                self._voces_solicitadas = True
                solicitar = True
            else:
                solicitar = False
        if solicitar:
            self._encolar_comando({"cmd": "list_voices"}, self._recibir_voces)
        return voces

    def select_voice(self, id_or_index: Any):
        idx = int(id_or_index)
        self.voice_index = idx
        self._encolar_comando({"cmd": "select_voice", "index": idx})

    def set_rate(self, value_pct: int):
        self.rate_pct = max(0, min(100, int(value_pct)))
        self._encolar_comando({"cmd": "set_rate", "value": self._escalar_velocidad()})

    def set_pitch(self, value_pct: int):
        self.pitch_pct = max(0, min(100, int(value_pct)))
        self._encolar_comando({"cmd": "set_pitch", "value": self._escalar_tono()})

    def set_volume(self, value_pct: int):
        self.volume_pct = max(0, min(100, int(value_pct)))
        self._encolar_comando({"cmd": "set_volume", "value": self.volume_pct})

    def get_parameters(self) -> Dict[str, Any]:
        return {
            "sintetizador": "sapi4",
            "voice_index": self.voice_index,
            "rate": self.rate_pct,
            "pitch": self.pitch_pct,
            "volumen": self.volume_pct
        }

    def close(self):
        self._cerrando = True
        self._cancelar_audio()
        with self._lock:
            proc = self.proc
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except OSError as error:
                print("No se pudo detener el proceso proxy SAPI 4:", error)


class PublicSpeechDriverEngine(BaseTTS):
    """Adapt a public speech driver to the reader's legacy engine interface."""

    def __init__(self, driver):
        self.speech_driver = validate_speech_driver(driver)
        self._voices = ()

    def speak(self, text: str, interrupt: bool = True):
        self.speech_driver.speak(text, interrupt=interrupt)

    def stop(self):
        self.speech_driver.stop()

    def get_voices(self) -> List[Dict[str, Any]]:
        if "voices.list" not in self.speech_driver.info.capabilities:
            return []
        self._voices = tuple(self.speech_driver.list_voices())
        return [
            {
                **dict(voice.metadata or {}),
                "id": voice.id,
                "indice": voice.id,
                "index": index,
                "name": voice.name,
                "nombre": voice.name,
                "language": voice.language,
                "idioma": voice.language,
            }
            for index, voice in enumerate(self._voices)
        ]

    def select_voice(self, id_or_index: Any):
        if "voices.select" not in self.speech_driver.info.capabilities:
            return
        if isinstance(id_or_index, int) and not isinstance(id_or_index, bool):
            voices = self._voices or tuple(self.speech_driver.list_voices())
            if id_or_index < 0:
                raise ValueError(f"Voice index {id_or_index} is out of range")
            try:
                id_or_index = voices[id_or_index].id
            except IndexError as error:
                raise ValueError(f"Voice index {id_or_index} is out of range") from error
        self.speech_driver.select_voice(str(id_or_index))

    def _set_setting(self, setting_id: str, value: Any):
        if "settings.write" not in self.speech_driver.info.capabilities:
            return
        setting_ids = {setting.id for setting in getattr(self.speech_driver, "setting_info", ())}
        if not setting_ids and "settings.read" in self.speech_driver.info.capabilities:
            setting_ids = set(self.speech_driver.get_settings())
        if setting_id in setting_ids:
            self.speech_driver.set_setting(setting_id, value)

    def set_rate(self, value_pct: int):
        self._set_setting("rate", value_pct)

    def set_pitch(self, value_pct: int):
        self._set_setting("pitch", value_pct)

    def set_volume(self, value_pct: int):
        self._set_setting("volume", value_pct)

    def get_parameters(self) -> Dict[str, Any]:
        if "settings.read" not in self.speech_driver.info.capabilities:
            return {}
        return dict(self.speech_driver.get_settings())

    def set_settings(self, settings: Dict[str, Any]):
        if "settings.write" not in self.speech_driver.info.capabilities:
            return
        setting_ids = {setting.id for setting in getattr(self.speech_driver, "setting_info", ())}
        if not setting_ids and "settings.read" in self.speech_driver.info.capabilities:
            setting_ids = set(self.speech_driver.get_settings())
        for setting_id, value in settings.items():
            if setting_id in setting_ids:
                self.speech_driver.set_setting(setting_id, value)

    def close(self):
        self.speech_driver.close()


class TTSManager:
    """Gestiona el motor activo, configuraciÃ³n y conmutaciÃ³n entre TGSpeechBox, SAPI 5 y SAPI 4."""
    def __init__(self):
        self.tgsb_engine: Optional[TGSpeechBoxEngine] = None
        self.sapi5_engine: Optional[SAPI5Engine] = None
        self.sapi4_engine: Optional[SAPI4Engine] = None
        self.current_synthesizer = "tgspeechbox"
        self.current_engine: Optional[BaseTTS] = None
        self._public_speech_driver_token = None
        self._public_speech_driver = None
        self._engine_lock = threading.RLock()
        self.speech_driver_registry = SpeechDriverRegistry()
        self._external_engines: dict[str, PublicSpeechDriverEngine] = {}
        self._config_needs_save = False
        self.startup_errors = []

        self.config = self.load_config()
        self._initialize_engines()

    @property
    def speech_driver(self):
        """Return the active engine through the versioned public driver API.

        The returned adapter is tied to the current engine instance. Callers
        should request it again after switching synthesizers.
        """
        engine = getattr(self, "current_engine", None)
        if engine is None:
            return None
        public_driver = getattr(engine, "speech_driver", None)
        if public_driver is not None:
            return public_driver
        synthesizer = getattr(self, "current_synthesizer", "unknown")
        token = (synthesizer, id(engine))
        if getattr(self, "_public_speech_driver_token", None) != token:
            names = {
                "tgspeechbox": "TGSpeechBox",
                "sapi5": "SAPI 5",
                "sapi4": "SAPI 4",
            }
            architecture = "x86" if synthesizer == "sapi4" else "native"
            capabilities = set()
            if callable(getattr(engine, "speak", None)):
                capabilities.add("speech.speak")
            if callable(getattr(engine, "stop", None)):
                capabilities.add("speech.stop")
            if callable(getattr(engine, "get_voices", None)):
                capabilities.add("voices.list")
            if callable(getattr(engine, "select_voice", None)):
                capabilities.add("voices.select")
            if callable(getattr(engine, "get_parameters", None)):
                capabilities.add("settings.read")
            if any(
                callable(getattr(engine, method, None))
                for method in ("set_rate", "set_pitch", "set_volume", "set_settings")
            ):
                capabilities.add("settings.write")
            info = SpeechDriverInfo(
                id=f"org.csra.synth.{synthesizer}",
                name=names.get(synthesizer, synthesizer),
                architecture=architecture,
                capabilities=frozenset(capabilities),
            )
            self._public_speech_driver = validate_speech_driver(
                LegacySpeechDriverAdapter(engine, info)
            )
            self._public_speech_driver_token = token
        return self._public_speech_driver

    def load_config(self) -> Dict[str, Any]:
        config_defecto = {
            "config_version": 2,
            "synthesizer": "tgspeechbox",
            "tgspeechbox": {
                "voice_index": "auto",
                "rate": 50,
                "pitch": 50,
                "volume": 100,
                **AJUSTES_TGSB_PREDETERMINADOS,
            },
            "sapi5": {
                "voice_index": 0,
                "rate": 50,
                "pitch": 50,
                "volume": 100
            },
            "sapi4": {
                "voice_index": 1,
                "rate": 50,
                "pitch": 50,
                "volume": 100
            },
            "general": {
                "password_beep_mode": True,
                "privacy_mode": True,
                "navigation_sounds": True,
                "typing_sounds": True,
                "typing_sounds_only_in_edit_fields": True,
                "progress_sounds": True,
                "progress_report": "beep",
                "sound_theme": default_sound_theme(),
                "keyboard_sound_theme": default_keyboard_sound_theme(),
                "list_numbers": False,
                "upsampler_enabled": False,
                "language": "auto",
            },
        }
        if os.path.exists(CONFIG_PATH):
            try:
                with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                    c = json.load(f)
                    if isinstance(c, dict):
                        version = c.get("config_version", 1)
                        if isinstance(version, int) and not isinstance(version, bool) and version < 2:
                            self._config_needs_save = True
                        config_defecto.update({
                            key: value for key, value in c.items()
                            if key not in ("tgspeechbox", "sapi5", "sapi4", "general")
                        })
                        for key in ("tgspeechbox", "sapi5", "sapi4", "general"):
                            if isinstance(c.get(key), dict):
                                config_defecto[key].update(c[key])
                        config_defecto["tgspeechbox"].update(
                            {
                                key: value
                                for key, value in AJUSTES_TGSB_PREDETERMINADOS.items()
                                if key not in config_defecto["tgspeechbox"]
                            }
                        )
                        config_defecto["config_version"] = 2
                        config_defecto["general"].pop("anunciar_caracteres_contrasena", None)
            except Exception as e:
                print("Error cargando configuraciÃ³n de voz:", e)
        return config_defecto

    def save_config(self, *, raise_errors=False):
        temporal = None
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                dir=CONFIG_DIR,
                prefix="config-",
                suffix=".tmp",
                delete=False,
            ) as f:
                temporal = f.name
                json.dump(self.config, f, indent=4, ensure_ascii=False)
            os.replace(temporal, CONFIG_PATH)
        except Exception as e:
            print("Error guardando configuraciÃ³n de voz:", e)
            if temporal and os.path.exists(temporal):
                try:
                    os.remove(temporal)
                except OSError as error:
                    print("Error limpiando el archivo temporal de configuraciÃ³n:", error)
            if raise_errors:
                raise

    def _initialize_engines(self):
        # 1. Intentar iniciar TGSpeechBox (motor predeterminado nativo)
        try:
            self.tgsb_engine = self._ensure_tgsb()
        except Exception as e:
            print("No se pudo iniciar TGSpeechBox:", e)
            self.startup_errors.append(f"Could not start TGSpeechBox: {e}")
            self.tgsb_engine = None

        # 2. Iniciar SAPI 5 como soporte/fallback
        try:
            self.sapi5_engine = MotorVozSAPI5()
            c5 = self.config.get("sapi5", {})
            self.sapi5_engine.select_voice(c5.get("voice_index", 0))
            self.sapi5_engine.set_rate(c5.get("rate", c5.get("velocidad", 50)))
            self.sapi5_engine.set_pitch(c5.get("pitch", c5.get("tono", 50)))
            self.sapi5_engine.set_volume(c5.get("volume", c5.get("volumen", 100)))
            set_upsampler = getattr(
                self.sapi5_engine, "set_upsampler", None
            )
            if set_upsampler:
                set_upsampler(
                    self.config.get("general", {}).get("upsampler_enabled", False)
                )
        except Exception as e:
            print("Error inicializando motor SAPI 5:", e)
            self.startup_errors.append(f"Could not start SAPI 5: {e}")

        synth_deseado = self.config.get(
            "sintetizador", self.config.get("synthesizer", "tgspeechbox")
        )
        if synth_deseado == "tgspeechbox" and self.tgsb_engine:
            self.config["sintetizador"] = "tgspeechbox"
            self.current_engine = self.tgsb_engine
            self.current_synthesizer = "tgspeechbox"
        elif synth_deseado == "sapi4":
            try:
                self.current_engine = self._ensure_sapi4()
                self.current_synthesizer = "sapi4"
            except Exception as error:
                print("Falling back to TGSpeechBox/SAPI 5: could not start SAPI 4 proxy:", error)
                if self.tgsb_engine:
                    self.config["sintetizador"] = "tgspeechbox"
                    self.current_engine = self.tgsb_engine
                    self.current_synthesizer = "tgspeechbox"
                else:
                    self.config["sintetizador"] = "sapi5"
                    self.current_engine = self.sapi5_engine
                    self.current_synthesizer = "sapi5"
        elif synth_deseado == "sapi5" and self.sapi5_engine:
            self.config["sintetizador"] = "sapi5"
            self.current_engine = self.sapi5_engine
            self.current_synthesizer = "sapi5"
        elif synth_deseado not in {"tgspeechbox", "sapi4", "sapi5"}:
            try:
                self.current_engine = self._ensure_external_driver(synth_deseado)
                self.current_synthesizer = synth_deseado
            except Exception as error:
                self.startup_errors.append(
                    f"Could not start speech driver {synth_deseado}: {error}"
                )
                if self.tgsb_engine:
                    self.current_engine = self.tgsb_engine
                    self.current_synthesizer = "tgspeechbox"
                else:
                    self.current_engine = self.sapi5_engine
                    self.current_synthesizer = "sapi5"
        else:
            if self.tgsb_engine:
                self.config["sintetizador"] = "tgspeechbox"
                self.current_engine = self.tgsb_engine
                self.current_synthesizer = "tgspeechbox"
            else:
                self.config["sintetizador"] = "sapi5"
                self.current_engine = self.sapi5_engine
                self.current_synthesizer = "sapi5"
        self.config["synthesizer"] = self.current_synthesizer
        self.config["sintetizador"] = self.current_synthesizer
        if self._config_needs_save:
            self.save_config()
            self._config_needs_save = False

    def _ensure_tgsb(self) -> TGSpeechBoxEngine:
        if getattr(self, "tgsb_engine", None) is None:
            self.tgsb_engine = TGSpeechBoxEngine()
            ctgsb = self.config.get("tgspeechbox", {})
            self.tgsb_engine.select_voice(ctgsb.get("voice_index", "auto"))
            self.tgsb_engine.set_rate(ctgsb.get("rate", ctgsb.get("velocidad", 50)))
            self.tgsb_engine.set_pitch(ctgsb.get("pitch", ctgsb.get("tono", 50)))
            self.tgsb_engine.set_volume(ctgsb.get("volume", ctgsb.get("volumen", 100)))
            self.tgsb_engine.set_settings(ctgsb)
            self.tgsb_engine.set_upsampler(
                self.config.get("general", {}).get("upsampler_enabled", False)
            )
        return self.tgsb_engine

    def _ensure_sapi4(self) -> SAPI4Engine:
        if getattr(self, "sapi4_engine", None) is None:
            self.sapi4_engine = SAPI4Engine()
            c4 = self.config.get("sapi4", {})
            self.sapi4_engine.select_voice(c4.get("voice_index", 1))
            self.sapi4_engine.set_rate(c4.get("rate", c4.get("velocidad", 50)))
            self.sapi4_engine.set_pitch(c4.get("pitch", c4.get("tono", 50)))
            self.sapi4_engine.set_volume(c4.get("volume", c4.get("volumen", 100)))
            self.sapi4_engine.set_upsampler(
                self.config.get("general", {}).get("upsampler_enabled", False)
            )
        return self.sapi4_engine

    def available_speech_drivers(self):
        """Return installed external drivers without importing their code."""
        return self.speech_driver_registry.available()

    def get_speech_driver(self, driver_id: str):
        """Load and return a validated external driver by its manifest ID."""
        return self._ensure_external_driver(driver_id).speech_driver

    def _ensure_external_driver(self, driver_id: str) -> PublicSpeechDriverEngine:
        engine = self._external_engines.get(driver_id)
        if engine is None:
            driver = self.speech_driver_registry.load(driver_id)
            engine = PublicSpeechDriverEngine(driver)
            try:
                settings = self.config.get(driver_id, {})
                if isinstance(settings, dict):
                    engine.set_settings(settings)
                    if "voice_index" in settings:
                        engine.select_voice(settings["voice_index"])
            except Exception:
                self.speech_driver_registry.unload(driver_id)
                raise
            self._external_engines[driver_id] = engine
        return engine

    def switch_synthesizer(self, nombre: str):
        nombre = nombre.lower()
        with self._engine_lock:
            self._stop_all_engines()
            if nombre == "tgspeechbox":
                self.current_engine = self._ensure_tgsb()
                self.current_synthesizer = "tgspeechbox"
            elif nombre == "sapi4":
                self.current_engine = self._ensure_sapi4()
                self.current_synthesizer = "sapi4"
            elif nombre == "sapi5":
                if getattr(self, "sapi5_engine", None) is None:
                    self.sapi5_engine = MotorVozSAPI5()
                self.current_engine = self.sapi5_engine
                self.current_synthesizer = "sapi5"
            elif nombre in {package.info.id for package in self.speech_driver_registry.discover()}:
                self.current_engine = self._ensure_external_driver(nombre)
                self.current_synthesizer = nombre
            else:
                raise LookupError(f"Unknown speech synthesizer {nombre!r}")

            self.config["sintetizador"] = self.current_synthesizer
            self.config["synthesizer"] = self.current_synthesizer
            self.save_config()

    def use_sapi5_on_error(self, error: str):
        """Activa SAPI 5 para esta sesiÃ³n cuando falla el proxy SAPI 4."""
        with self._engine_lock:
            self._stop_all_engines()
            sapi4_engine = getattr(self, "sapi4_engine", None)
            if sapi4_engine:
                sapi4_engine.close()
                self.sapi4_engine = None
            if getattr(self, "sapi5_engine", None) is None:
                self.sapi5_engine = SAPI5Engine()
            self.current_engine = self.sapi5_engine
            self.current_synthesizer = "sapi5"
        print(f"SAPI 5 will be used because SAPI 4 could not be started: {error}")

    def speak(self, text: str, interrupt: bool = True):
        with self._engine_lock:
            if self.current_engine:
                self.current_engine.speak(text, interrupt=interrupt)

    def set_upsampler(self, enabled: bool):
        enabled = bool(enabled)
        self.config.setdefault("general", {})["upsampler_enabled"] = enabled
        tgsb_engine = getattr(self, "tgsb_engine", None)
        if tgsb_engine:
            tgsb_engine.set_upsampler(enabled)
        sapi5_engine = getattr(self, "sapi5_engine", None)
        if sapi5_engine:
            sapi5_engine.set_upsampler(enabled)
        sapi4_engine = getattr(self, "sapi4_engine", None)
        if sapi4_engine:
            sapi4_engine.set_upsampler(enabled)

    def stop(self):
        with self._engine_lock:
            self._stop_all_engines()

    def _stop_all_engines(self):
        stopped = set()
        errors = []
        for engine in (
            getattr(self, "tgsb_engine", None),
            getattr(self, "sapi5_engine", None),
            getattr(self, "sapi4_engine", None),
            getattr(self, "current_engine", None),
            *getattr(self, "_external_engines", {}).values(),
        ):
            if engine is None or id(engine) in stopped:
                continue
            stopped.add(id(engine))
            try:
                engine.stop()
            except Exception as error:
                if getattr(engine, "error", None):
                    print(
                        f"Speech engine {type(engine).__name__} already failed "
                        f"while stopping: {error}"
                    )
                else:
                    errors.append(f"{type(engine).__name__}: {error}")
        if errors:
            raise RuntimeError("Could not stop all speech engines: " + "; ".join(errors))

    def get_voices_for_synthesizer(self, tipo: str) -> List[Dict[str, Any]]:
        tipo = tipo.lower()
        if tipo == "tgspeechbox":
            return self._ensure_tgsb().get_voices()
        if tipo == "sapi4":
            return self._ensure_sapi4().get_voices()
        if tipo not in {"sapi5"}:
            return self._ensure_external_driver(tipo).get_voices()
        if getattr(self, "sapi5_engine", None) is None:
            self.sapi5_engine = SAPI5Engine()
        return self.sapi5_engine.get_voices()

    def apply_settings(
        self, sintetizador: str, voice_index: int, velocidad: int,
        tono: int, volumen: int, tgspeechbox_settings=None,
        driver_settings=None,
    ):
        self.switch_synthesizer(sintetizador)
        if self.current_engine:
            self.current_engine.select_voice(voice_index)
            self.current_engine.set_rate(velocidad)
            self.current_engine.set_pitch(tono)
            self.current_engine.set_volume(volumen)

        self.config["synthesizer"] = self.current_synthesizer
        self.config["sintetizador"] = self.current_synthesizer
        settings = {
            "voice_index": voice_index,
            "velocidad": velocidad,
            "rate": velocidad,
            "tono": tono,
            "pitch": tono,
            "volumen": volumen,
            "volume": volumen,
        }
        if self.current_synthesizer == "tgspeechbox":
            settings = {
                **self.config.get("tgspeechbox", {}),
                **settings,
                **(tgspeechbox_settings or {}),
            }
            self.current_engine.set_settings(settings)
        elif self.current_synthesizer not in {"sapi4", "sapi5"}:
            settings = {
                **self.config.get(self.current_synthesizer, {}),
                **settings,
                **(driver_settings or {}),
            }
            self.current_engine.set_settings(settings)
        self.config[self.current_synthesizer] = settings
        self.save_config()

    def close(self):
        self.close_tgsb()
        self.close_sapi5()
        self.close_sapi4()
        self.speech_driver_registry.close()
        self._external_engines.clear()

    def close_tgsb(self):
        motor = getattr(self, "tgsb_engine", None)
        if motor:
            motor.close()

    def close_sapi5(self):
        motor = getattr(self, "sapi5_engine", None)
        if motor:
            motor.close()

    def close_sapi4(self):
        motor = getattr(self, "sapi4_engine", None)
        if motor:
            motor.close()



# compatibility aliases
MotorVozSAPI5 = SAPI5Engine
MotorVozSAPI4 = SAPI4Engine
AdministradorTTS = TTSManager
