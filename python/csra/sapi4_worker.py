import ctypes
import json
import os
import sys
import struct
import tempfile
import threading
import wave
from ctypes import POINTER, Structure, c_int, c_ulong, c_ulonglong, c_void_p
from ctypes.wintypes import BOOL, DWORD, FILETIME, WORD

# SAPI 4 callbacks arrive from engine threads; MTA avoids
# depending on an STA message loop blocked during synthesis.
sys.coinit_flags = 0

import comtypes
from comtypes import COMError, COMObject, COMMETHOD, GUID, HRESULT, IUnknown
from comtypes import CoUninitialize
import comtypes.client


CLSID_TTS_ENUMERATOR = GUID("{D67C0280-C743-11CD-80E5-00AA003E4B50}")
IID_TTS_ENUMERATOR = GUID("{6B837B20-4A47-101B-931A-00AA0047BA4F}")
IID_TTS_CENTRAL = GUID("{28016060-4A47-101B-931A-00AA0047BA4F}")
IID_AUDIO = GUID("{F546B340-C743-11CD-80E5-00AA003E4B50}")
IID_AUDIO_DEST = GUID("{2EC34DA0-C743-11CD-80E5-00AA003E4B50}")
IID_AUDIO_DEST_NOTIFY = GUID("{ACB08C00-C743-11CD-80E5-00AA003E4B50}")
IID_BUFFER_NOTIFY = GUID("{E4963D40-C743-11CD-80E5-00AA003E4B50}")
IID_ATTRIBUTES = GUID("{1287A280-4A47-101B-931A-00AA0047BA4F}")
TTSDATAFLAG_TAGGED = 1
MAX_AUDIO_BYTES = 64 * 1024 * 1024
SAPI4_NEED_WAVE_FORMAT = -2147220734
SAPI4_NOT_ENOUGH_DATA = -2147220991
SAPI4_WAVE_FORMAT_NOT_SUPPORTED = -2147220990


class SDATA(Structure):
    _fields_ = [("pData", c_void_p), ("dwSize", DWORD)]


class LANGUAGEW(Structure):
    _fields_ = [("LanguageID", WORD), ("Dialect", ctypes.c_wchar * 64)]


class TTSMODEINFOW(Structure):
    _fields_ = [
        ("Engine", GUID),
        ("MfgName", ctypes.c_wchar * 262),
        ("ProductName", ctypes.c_wchar * 262),
        ("ModeID", GUID),
        ("ModeName", ctypes.c_wchar * 262),
        ("Language", LANGUAGEW),
        ("Speaker", ctypes.c_wchar * 262),
        ("Style", ctypes.c_wchar * 262),
        ("Gender", WORD),
        ("Age", WORD),
        ("Features", DWORD),
        ("Interfaces", DWORD),
        ("EngineFeatures", DWORD),
    ]


class ITTSCentralW(IUnknown):
    _iid_ = IID_TTS_CENTRAL


class ITTSEnumerator(IUnknown):
    _iid_ = IID_TTS_ENUMERATOR


ITTSEnumerator._methods_ = [
    COMMETHOD(
        [],
        HRESULT,
        "Next",
        (["in"], c_ulong, "count"),
        (["out"], POINTER(TTSMODEINFOW), "mode"),
        (["out"], POINTER(c_ulong), "fetched"),
    ),
    COMMETHOD([], HRESULT, "Skip", (["in"], c_ulong, "count")),
    COMMETHOD([], HRESULT, "Reset"),
    COMMETHOD(
        [],
        HRESULT,
        "Clone",
        (["out"], POINTER(POINTER(ITTSEnumerator)), "enumerator"),
    ),
    COMMETHOD(
        [],
        HRESULT,
        "Select",
        (["in"], GUID, "mode"),
        (["out"], POINTER(POINTER(ITTSCentralW)), "central"),
        (["in"], c_void_p, "audio"),
    ),
]


ITTSCentralW._methods_ = [
    COMMETHOD([], HRESULT, "Inject", (["in"], ctypes.c_wchar_p, "text")),
    COMMETHOD([], HRESULT, "ModeGet", (["out"], POINTER(TTSMODEINFOW), "mode")),
    COMMETHOD(
        [],
        HRESULT,
        "Phoneme",
        (["in"], c_int, "charset"),
        (["in"], DWORD, "flags"),
        (["in"], SDATA, "input"),
        (["out"], POINTER(SDATA), "output"),
    ),
    COMMETHOD([], HRESULT, "PosnGet", (["out"], POINTER(c_ulonglong), "position")),
    COMMETHOD(
        [],
        HRESULT,
        "TextData",
        (["in"], c_int, "charset"),
        (["in"], DWORD, "flags"),
        (["in"], SDATA, "text"),
        (["in"], c_void_p, "notify"),
        (["in"], GUID, "notify_iid"),
    ),
    COMMETHOD(
        [],
        HRESULT,
        "ToFileTime",
        (["in"], POINTER(c_ulonglong), "position"),
        (["out"], POINTER(FILETIME), "filetime"),
    ),
    COMMETHOD([], HRESULT, "AudioPause"),
    COMMETHOD([], HRESULT, "AudioResume"),
    COMMETHOD([], HRESULT, "AudioReset"),
    COMMETHOD(
        [],
        HRESULT,
        "Register",
        (["in"], c_void_p, "notify"),
        (["in"], GUID, "notify_iid"),
        (["out"], POINTER(DWORD), "key"),
    ),
    COMMETHOD([], HRESULT, "UnRegister", (["in"], DWORD, "key")),
]


class ITTSAttributesW(IUnknown):
    _iid_ = IID_ATTRIBUTES


ITTSAttributesW._methods_ = [
    COMMETHOD([], HRESULT, "PitchGet", (["out"], POINTER(WORD), "value")),
    COMMETHOD([], HRESULT, "PitchSet", (["in"], WORD, "value")),
    COMMETHOD([], HRESULT, "RealTimeGet", (["out"], POINTER(DWORD), "value")),
    COMMETHOD([], HRESULT, "RealTimeSet", (["in"], DWORD, "value")),
    COMMETHOD([], HRESULT, "SpeedGet", (["out"], POINTER(DWORD), "value")),
    COMMETHOD([], HRESULT, "SpeedSet", (["in"], DWORD, "value")),
    COMMETHOD([], HRESULT, "VolumeGet", (["out"], POINTER(DWORD), "value")),
    COMMETHOD([], HRESULT, "VolumeSet", (["in"], DWORD, "value")),
]


class IAudio(IUnknown):
    _iid_ = IID_AUDIO


IAudio._methods_ = [
    COMMETHOD([], HRESULT, "Flush"),
    COMMETHOD([], HRESULT, "LevelGet", (["out"], POINTER(DWORD), "level")),
    COMMETHOD([], HRESULT, "LevelSet", (["in"], DWORD, "level")),
    COMMETHOD(
        [],
        HRESULT,
        "PassNotify",
        (["in"], c_void_p, "notify"),
        (["in"], GUID, "notify_iid"),
    ),
    COMMETHOD([], HRESULT, "PosnGet", (["out"], POINTER(c_ulonglong), "position")),
    COMMETHOD([], HRESULT, "Claim"),
    COMMETHOD([], HRESULT, "UnClaim"),
    COMMETHOD([], HRESULT, "Start"),
    COMMETHOD([], HRESULT, "Stop"),
    COMMETHOD([], HRESULT, "TotalGet", (["out"], POINTER(c_ulonglong), "total")),
    COMMETHOD(
        [],
        HRESULT,
        "ToFileTime",
        (["in"], POINTER(c_ulonglong), "position"),
        (["out"], POINTER(FILETIME), "filetime"),
    ),
    COMMETHOD([], HRESULT, "WaveFormatGet", (["out"], POINTER(SDATA), "format")),
    COMMETHOD([], HRESULT, "WaveFormatSet", (["in"], SDATA, "format")),
]


class IAudioDest(IUnknown):
    _iid_ = IID_AUDIO_DEST


IAudioDest._methods_ = [
    COMMETHOD(
        [],
        HRESULT,
        "FreeSpace",
        (["out"], POINTER(DWORD), "bytes_available"),
        (["out"], POINTER(BOOL), "end_of_file"),
    ),
    COMMETHOD(
        [],
        HRESULT,
        "DataSet",
        (["in"], c_void_p, "data"),
        (["in"], DWORD, "size"),
    ),
    COMMETHOD([], HRESULT, "BookMark", (["in"], DWORD, "mark")),
]


class ITTSBufNotifySink(IUnknown):
    _iid_ = IID_BUFFER_NOTIFY


ITTSBufNotifySink._methods_ = [
    COMMETHOD(
        [],
        HRESULT,
        "TextDataDone",
        (["in"], c_ulonglong, "utterance"),
        (["in"], DWORD, "flags"),
    ),
    COMMETHOD([], HRESULT, "TextDataStarted", (["in"], c_ulonglong, "utterance")),
    COMMETHOD(
        [],
        HRESULT,
        "BookMark",
        (["in"], c_ulonglong, "utterance"),
        (["in"], DWORD, "mark"),
    ),
    COMMETHOD(
        [],
        HRESULT,
        "WordPosition",
        (["in"], c_ulonglong, "utterance"),
        (["in"], DWORD, "position"),
    ),
]


class SAPI4Audio(COMObject):
    _com_interfaces_ = [IAudio, IAudioDest]

    def __init__(self):
        self._lock = threading.Lock()
        self._format = None
        self._data = bytearray()

    def clear(self):
        with self._lock:
            self._data.clear()

    def captured_audio(self):
        with self._lock:
            if self._format is None:
                raise RuntimeError("SAPI 4 engine did not set the audio format")
            if not self._data:
                raise RuntimeError("SAPI 4 engine did not provide audio data")
            return self._format, bytes(self._data)

    def IAudio_Flush(self):
        self.clear()

    def IAudio_LevelGet(self):
        return 0xFFFFFFFF

    def IAudio_LevelSet(self, level):
        return None

    def IAudio_PassNotify(self, notify, notify_iid):
        if notify and notify_iid != IID_AUDIO_DEST_NOTIFY:
            raise COMError(
                -2147220711,
                "Invalid SAPI 4 notification interface",
                (None, None, None, 0, None),
            )
        return None

    def IAudio_PosnGet(self):
        with self._lock:
            return len(self._data)

    def IAudio_Claim(self):
        return None

    def IAudio_UnClaim(self):
        return None

    def IAudio_Start(self):
        return None

    def IAudio_Stop(self):
        return None

    def IAudio_TotalGet(self):
        with self._lock:
            return len(self._data)

    def IAudio_ToFileTime(self, position):
        return FILETIME(0, 0)

    def IAudio_WaveFormatGet(self):
        with self._lock:
            audio_format = self._format
        if audio_format is None:
            raise COMError(
                SAPI4_NEED_WAVE_FORMAT,
                "Audio format not established yet",
                (None, None, None, 0, None),
            )
        ole32 = ctypes.windll.ole32
        ole32.CoTaskMemAlloc.argtypes = [ctypes.c_size_t]
        ole32.CoTaskMemAlloc.restype = c_void_p
        allocation = ole32.CoTaskMemAlloc(len(audio_format))
        if not allocation:
            raise MemoryError("Could not allocate memory for SAPI 4 format")
        ctypes.memmove(allocation, audio_format, len(audio_format))
        return SDATA(allocation, len(audio_format))

    def IAudio_WaveFormatSet(self, format_data):
        if not format_data.pData or format_data.dwSize < 18:
            raise COMError(
                -2147024809,
                "Incomplete WAVEFORMATEX format",
                (None, None, None, 0, None),
            )
        audio_format = ctypes.string_at(format_data.pData, 18)
        format_tag, channels, sample_rate, average_bytes, block_align, bits = struct.unpack_from(
            "<HHIIHH", audio_format
        )
        if (
            format_tag != 1
            or channels not in (1, 2)
            or bits not in (8, 16, 24, 32)
            or sample_rate <= 0
            or block_align != channels * bits // 8
            or average_bytes != sample_rate * block_align
        ):
            raise COMError(
                SAPI4_WAVE_FORMAT_NOT_SUPPORTED,
                "CSRA only supports mono/stereo integer PCM (8, 16, 24, or 32-bit) in SAPI 4",
                (None, None, None, 0, None),
            )
        with self._lock:
            if self._format is not None and self._format != audio_format:
                raise COMError(
                    -2147220707,
                    "The engine tried to change format during a SAPI 4 utterance",
                    (None, None, None, 0, None),
                )
            self._format = audio_format
        return None

    def IAudioDest_FreeSpace(self):
        with self._lock:
            free = max(0, MAX_AUDIO_BYTES - len(self._data))
        return free, 0

    def IAudioDest_DataSet(self, data, size):
        size = int(size)
        if size < 0 or (size and not data):
            raise COMError(
                -2147024809,
                "Invalid SAPI 4 audio block",
                (None, None, None, 0, None),
            )
        with self._lock:
            if size > MAX_AUDIO_BYTES - len(self._data):
                raise COMError(
                    SAPI4_NOT_ENOUGH_DATA,
                    "SAPI 4 utterance exceeds audio capture limit",
                    (None, None, None, 0, None),
                )
            if size:
                self._data.extend(ctypes.string_at(data, size))
        return None

    def IAudioDest_BookMark(self, mark):
        return None


class BufferNotifySink(COMObject):
    _com_interfaces_ = [ITTSBufNotifySink]

    def __init__(self):
        self.done = threading.Event()

    def reset(self):
        self.done.clear()

    def ITTSBufNotifySink_TextDataDone(self, utterance, flags):
        self.done.set()
        return None

    def ITTSBufNotifySink_TextDataStarted(self, utterance):
        return None

    def ITTSBufNotifySink_BookMark(self, utterance, mark):
        return None

    def ITTSBufNotifySink_WordPosition(self, utterance, position):
        return None


def _read_modes(enumerator):
    enumerator.Reset()
    modes = []
    while True:
        mode, fetched = enumerator.Next(1)
        if not fetched:
            break
        modes.append(mode)
    return modes


def _mode_to_voice(mode, index):
    mode_name = mode.ModeName.strip()
    speaker = mode.Speaker.strip()
    product = mode.ProductName.strip()
    display = f"{mode_name} ({speaker}) - {product}".strip()
    return {
        "index": index,
        "name": display,
        "mode": mode_name,
        "speaker": speaker,
        "mode_id": str(mode.ModeID),
    }


class SAPI4Engine:
    def __init__(self):
        self.enumerator = comtypes.CoCreateInstance(
            CLSID_TTS_ENUMERATOR, interface=ITTSEnumerator
        )
        self.modes = _read_modes(self.enumerator)
        if not self.modes:
            raise RuntimeError("No SAPI 4 voice engines available")
        self.central = None
        self.attributes = None
        self.audio = None
        self.notify = None
        self.voice_index = None
        self.rate_limits = (0, 0)
        self.pitch_limits = (0, 0)
        self.select_voice(1)

    def _limits(self, getter_name, setter_name, minimum, maximum):
        original = None
        setter = None
        try:
            getter = getattr(self.attributes, getter_name)
            setter = getattr(self.attributes, setter_name)
            original = getter()
            setter(minimum)
            low = getter()
            setter(maximum)
            high = getter()
            if high > low:
                return low, high
        except (COMError, AttributeError, OSError):
            return 0, 0
        finally:
            if original is not None and setter is not None:
                try:
                    setter(original)
                except COMError:
                    pass
        return 0, 0

    def _read_limits(self):
        self.rate_limits = self._limits(
            "SpeedGet", "SpeedSet", 0, 0xFFFFFFFF
        )
        self.pitch_limits = self._limits(
            "PitchGet", "PitchSet", 0, 0xFFFF
        )

    def select_voice(self, index):
        index = int(index)
        if not 1 <= index <= len(self.modes):
            raise ValueError(f"SAPI 4 voice index out of range: {index}")
        self.reset()
        self.attributes = None
        self.central = None
        self.audio = SAPI4Audio()
        self.notify = BufferNotifySink()
        mode = self.modes[index - 1]
        audio_unknown = self.audio.QueryInterface(IUnknown)
        self.central = self.enumerator.Select(
            mode.ModeID, ctypes.cast(audio_unknown, c_void_p)
        )
        self.attributes = self.central.QueryInterface(ITTSAttributesW)
        self.voice_index = index
        self._read_limits()

    def reset(self):
        if self.central is not None:
            try:
                self.central.AudioReset()
            except COMError:
                pass
        if self.audio is not None:
            self.audio.clear()

    def speak(self, text, interrupt=True):
        text = str(text)
        if not text:
            return None
        if interrupt:
            self.reset()
        if self.audio is None or self.central is None:
            raise RuntimeError("No SAPI 4 voice selected")

        self.audio.clear()
        self.notify.reset()
        tagged_text = text.replace("\\", "\\\\") + "\\PAU=1\\"
        text_buffer = ctypes.create_unicode_buffer(tagged_text)
        data = SDATA(
            ctypes.cast(text_buffer, c_void_p),
            ctypes.sizeof(text_buffer),
        )
        notify = ctypes.cast(
            self.notify.QueryInterface(ITTSBufNotifySink), c_void_p
        )
        self.central.TextData(
            0,
            TTSDATAFLAG_TAGGED,
            data,
            notify,
            IID_BUFFER_NOTIFY,
        )
        if not self.notify.done.wait(120):
            self.reset()
            raise TimeoutError("SAPI 4 did not finish synthesis within 120 seconds")

        audio_format, pcm = self.audio.captured_audio()
        _, channels, sample_rate, _, _, bits = struct.unpack_from(
            "<HHIIHH", audio_format
        )
        if len(pcm) % (channels * bits // 8):
            raise RuntimeError("PCM block received from SAPI 4 is incomplete")
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as output:
            wav_path = output.name
        try:
            with wave.open(wav_path, "wb") as wav:
                wav.setnchannels(channels)
                wav.setsampwidth(bits // 8)
                wav.setframerate(sample_rate)
                wav.writeframes(pcm)
        except Exception:
            try:
                os.remove(wav_path)
            except OSError:
                pass
            raise
        return wav_path

    def set_rate(self, value):
        if self.attributes is None:
            raise RuntimeError("No SAPI 4 voice selected")
        low, high = self.rate_limits
        value = int(value)
        self.attributes.SpeedSet(max(low, min(high, value)) if high > low else value)

    def set_pitch(self, value):
        if self.attributes is None:
            raise RuntimeError("No SAPI 4 voice selected")
        low, high = self.pitch_limits
        value = int(value)
        self.attributes.PitchSet(max(low, min(high, value)) if high > low else value)

    def set_volume(self, percent):
        if self.attributes is None:
            raise RuntimeError("No SAPI 4 voice selected")
        value = max(0, min(100, int(percent))) * 65535 // 100
        self.attributes.VolumeSet(value | (value << 16))

    def get_params(self):
        return {
            "current_mode": self.voice_index,
            "min_speed": self.rate_limits[0],
            "max_speed": self.rate_limits[1],
            "min_pitch": self.pitch_limits[0],
            "max_pitch": self.pitch_limits[1],
        }

    def close(self):
        self.reset()
        self.attributes = None
        self.central = None
        self.notify = None
        self.audio = None
        self.enumerator = None


def main():
    engine = None
    try:
        typelib_path = os.path.join(
            os.environ.get("WINDIR", r"C:\Windows"), "Speech", "Xvoice.dll"
        )
        comtypes.client.GetModule(typelib_path)
        engine = SAPI4Engine()
        voices = [
            _mode_to_voice(mode, index)
            for index, mode in enumerate(engine.modes, start=1)
        ]
    except Exception as error:
        print(json.dumps({"status": "error", "message": str(error)}), flush=True)
        try:
            if engine is not None:
                engine.close()
        finally:
            CoUninitialize()
        return

    print(json.dumps({"status": "ready", "voices": voices}), flush=True)
    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            request = {}
            try:
                request = json.loads(line)
                command = request.get("cmd")
                if command == "list_voices":
                    result = {"status": "ok", "voices": voices}
                elif command == "speak":
                    wav_path = engine.speak(
                        request.get("text", ""),
                        request.get("interrupt", True),
                    )
                    result = {"status": "ok"}
                    if wav_path:
                        result["audio_path"] = wav_path
                elif command == "stop":
                    engine.reset()
                    result = {"status": "ok"}
                elif command == "select_voice":
                    engine.select_voice(request.get("index", 1))
                    result = {"status": "ok"}
                elif command == "set_rate":
                    engine.set_rate(request.get("value", 180))
                    result = {"status": "ok"}
                elif command == "set_pitch":
                    engine.set_pitch(request.get("value", 100))
                    result = {"status": "ok"}
                elif command == "set_volume":
                    engine.set_volume(request.get("value", 100))
                    result = {"status": "ok"}
                elif command == "get_params":
                    result = {"status": "ok", **engine.get_params()}
                elif command == "exit":
                    break
                else:
                    raise ValueError(f"Unknown SAPI 4 command: {command}")
                if "generation" in request:
                    result["generation"] = request["generation"]
                print(json.dumps(result), flush=True)
            except Exception as error:
                response = {"status": "error", "message": str(error)}
                if "generation" in request:
                    response["generation"] = request["generation"]
                print(json.dumps(response), flush=True)
    finally:
        try:
            if engine is not None:
                engine.close()
        finally:
            CoUninitialize()


if __name__ == "__main__":
    main()
