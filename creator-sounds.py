"""Generate CSRA's original installation, startup, and shutdown cues.

License: CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/)
Attribution: "CSRA project (Leonardo Blanco Serna)"
"""

from __future__ import annotations

import argparse
from array import array
import math
import random
import sys
import wave
from pathlib import Path

SAMPLE_RATE = 44100
INSTALL_DURATION_SECONDS = 5.8
PAN_END_SECONDS = 2.3
PAN_CENTER_SECONDS = 3.1
OUTPUT_PATH = Path(__file__).resolve().parent / "packaging" / "assets" / "csra-install.wav"
LIFECYCLE_DIR = (
    Path(__file__).resolve().parent / "python" / "csra" / "assets" / "sounds"
)


def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    if edge1 <= edge0:
        return 1.0 if x >= edge1 else 0.0
    t = max(0.0, min(1.0, (x - edge0) / (edge1 - edge0)))
    return t * t * (3.0 - 2.0 * t)


def _render_stereo_from_mono(
    mono: list[float],
    peak_level: float,
    pan_stereo: bool = False,
    pan_end: float = PAN_END_SECONDS,
    pan_center: float = PAN_CENTER_SECONDS,
) -> array:
    stereo: list[tuple[float, float]] = []
    for frame, sample in enumerate(mono):
        time_value = frame / SAMPLE_RATE
        if pan_stereo and time_value < pan_end:
            pan = -0.90 + 1.80 * (time_value / pan_end)
        elif pan_stereo and time_value < pan_center:
            pan = 0.90 * ((pan_center - time_value) / (pan_center - pan_end))
        else:
            pan = 0.0
        stereo.append(
            (
                sample * math.sqrt((1.0 - pan) / 2.0),
                sample * math.sqrt((1.0 + pan) / 2.0),
            )
        )

    peak = max((max(abs(left), abs(right)) for left, right in stereo), default=0.0)
    if peak > 0.0:
        first_active = next(
            (
                index
                for index, (left, right) in enumerate(stereo)
                if max(abs(left), abs(right)) > peak * 1e-4
            ),
            0,
        )
        stereo = stereo[first_active:]

    fade_frames = min(int(0.008 * SAMPLE_RATE), len(stereo))
    for frame in range(fade_frames):
        fade = frame / max(1, fade_frames - 1)
        left, right = stereo[frame]
        stereo[frame] = (left * fade, right * fade)

    peak = max((max(abs(left), abs(right)) for left, right in stereo), default=0.0)
    scale = peak_level / peak if peak else 0.0
    samples = array(
        "h",
        (
            max(-32768, min(32767, round(value * scale * 32767.0)))
            for frame in stereo
            for value in frame
        ),
    )
    if sys.byteorder != "little":
        samples.byteswap()
    return samples


def _create_chime(
    notes: tuple[tuple[float, float, float, float], ...],
    duration: float,
    peak_level: float,
    pan_stereo: bool = False,
) -> array:
    sample_count = int(SAMPLE_RATE * duration)
    mono = []
    for frame in range(sample_count):
        time_value = frame / SAMPLE_RATE
        sample = 0.0
        for frequency, onset, note_duration, amplitude in notes:
            if time_value < onset or time_value >= onset + note_duration:
                continue
            local_time = time_value - onset
            attack_frames = max(1, int(0.018 * SAMPLE_RATE))
            attack = min(1.0, local_time * SAMPLE_RATE / attack_frames)
            attack = attack * attack * (3.0 - 2.0 * attack)
            release_start = max(0.0, note_duration - 0.16)
            release = min(
                1.0,
                (note_duration - local_time) / (note_duration - release_start),
            )
            release = release * release * (3.0 - 2.0 * release)
            phase = 2.0 * math.pi * frequency * local_time
            tone = (
                math.sin(phase)
                + 0.12 * math.sin(2.0 * phase)
                + 0.035 * math.sin(3.0 * phase)
            ) / 1.155
            sample += amplitude * tone * attack * release
        mono.append(sample)

    return _render_stereo_from_mono(mono, peak_level, pan_stereo=pan_stereo)


def create_install_chime() -> array:
    """Create a 5.8s THX-style Deep Note with tuned resolution, extended tail, and fade-out whistle."""
    duration = INSTALL_DURATION_SECONDS
    sample_count = int(SAMPLE_RATE * duration)
    rng = random.Random(1983)

    # Acorde clásico THX de 5 octavas en Re mayor (D1 a F#5)
    target_chord = [
        36.708, 36.708,                           # D1
        73.416, 73.416, 73.416,                   # D2
        110.000, 110.000,                         # A2
        146.832, 146.832, 146.832,                # D3
        220.000, 220.000, 220.000,                # A3
        293.665, 293.665, 293.665, 293.665,       # D4
        440.000, 440.000, 440.000, 440.000,       # A4
        587.330, 587.330, 587.330, 587.330,       # D5
        739.989, 739.989, 739.989, 739.989, 739.989,  # F#5
    ]

    table_size = 4096
    saw_table = [0.0] * table_size
    for i in range(table_size):
        phase = (2.0 * math.pi * i) / table_size
        val = 0.0
        for h in range(1, 15):
            val += ((-1) ** (h + 1)) * math.sin(h * phase) / (h ** 1.08)
        saw_table[i] = val * 0.62

    voices = []
    for target_f in target_chord:
        start_f = rng.uniform(200.0, 400.0)
        wander_freq1 = rng.uniform(0.8, 2.3)
        wander_freq2 = rng.uniform(2.5, 4.9)
        wander_phase1 = rng.uniform(0.0, 2.0 * math.pi)
        wander_phase2 = rng.uniform(0.0, 2.0 * math.pi)
        # Prácticamente afinado exacto al llegar (±0.4 cents) para un acorde limpio
        final_detune_ratio = 2.0 ** (rng.uniform(-0.4, 0.4) / 1200.0)
        glide_offset = rng.uniform(-0.15, 0.20)
        if target_f < 80.0:
            gain = 0.048
        elif target_f < 250.0:
            gain = 0.036
        else:
            gain = 0.032
        voices.append(
            (
                start_f,
                target_f * final_detune_ratio,
                wander_freq1,
                wander_freq2,
                wander_phase1,
                wander_phase2,
                glide_offset,
                gain,
            )
        )

    phases = [rng.uniform(0.0, float(table_size)) for _ in voices]
    whistle_phase = 0.0
    dt = 1.0 / SAMPLE_RATE
    lp_state = 0.0
    mono = [0.0] * sample_count

    for frame in range(sample_count):
        t = frame * dt

        # Clímax hacia 3.1s, sostenido largo hasta 4.2s y caída extendida hasta 5.8s
        amp_env = _smoothstep(0.0, 0.10, t) * (0.45 + 0.55 * _smoothstep(1.2, 3.15, t))
        amp_env *= 1.0 - _smoothstep(4.20, duration, t)

        cutoff_hz = 450.0 + 5800.0 * (_smoothstep(1.1, 3.15, t) ** 1.6)
        rc = 1.0 / (2.0 * math.pi * cutoff_hz)
        alpha = dt / (rc + dt)

        raw_sum = 0.0
        for i, (
            start_f,
            end_f,
            wf1,
            wf2,
            wp1,
            wp2,
            g_off,
            gain,
        ) in enumerate(voices):
            converge = _smoothstep(1.15 + g_off, 3.05 + g_off * 0.5, t)
            log_f = math.log(start_f) + (math.log(end_f) - math.log(start_f)) * converge
            base_f = math.exp(log_f)

            chaos = (1.0 - converge) ** 1.4
            wander = 1.0 + 0.14 * chaos * (
                0.65 * math.sin(2.0 * math.pi * wf1 * t + wp1)
                + 0.35 * math.sin(2.0 * math.pi * wf2 * t + wp2)
            )
            inst_f = base_f * wander

            phases[i] = (phases[i] + inst_f * table_size * dt) % table_size
            idx0 = int(phases[i])
            frac = phases[i] - idx0
            idx1 = (idx0 + 1) & (table_size - 1)
            sample_val = saw_table[idx0] + frac * (saw_table[idx1] - saw_table[idx0])
            raw_sum += sample_val * gain

        lp_state += alpha * (raw_sum - lp_state)
        chord_signal = lp_state * amp_env

        # Silbido fino en Re6 (1174.66 Hz) que emerge justo cuando el acorde baja de volumen
        whistle_signal = 0.0
        if t >= 4.05:
            whistle_env = _smoothstep(4.05, 4.55, t) * (
                1.0 - _smoothstep(4.95, duration, t)
            )
            # Ligero deslizamiento expresivo de 1168 Hz hacia 1174.66 Hz (D6 afinado)
            whistle_freq = 1168.0 + 6.66 * _smoothstep(4.05, 4.75, t)
            whistle_phase += 2.0 * math.pi * whistle_freq * dt
            if whistle_phase > 2.0 * math.pi:
                whistle_phase %= 2.0 * math.pi
            whistle_tone = math.sin(whistle_phase) + 0.06 * math.sin(2.0 * whistle_phase)
            whistle_signal = 0.11 * whistle_env * whistle_tone

        mono[frame] = chord_signal + whistle_signal

    return _render_stereo_from_mono(
        mono,
        peak_level=0.78,
        pan_stereo=True,
        pan_end=PAN_END_SECONDS,
        pan_center=PAN_CENTER_SECONDS,
    )


def create_start_chime() -> array:
    """Create a short ascending C-major welcome cue."""
    notes = (
        (523.251, 0.00, 0.38, 0.22),
        (659.255, 0.17, 0.40, 0.20),
        (783.991, 0.34, 0.58, 0.19),
        (1046.502, 0.51, 0.76, 0.13),
        (523.251, 0.55, 0.64, 0.075),
        (659.255, 0.55, 0.64, 0.07),
    )
    return _create_chime(notes, 1.32, 0.52)


def create_exit_chime() -> array:
    """Create a short descending, gently resolved shutdown cue."""
    notes = (
        (783.991, 0.00, 0.38, 0.18),
        (659.255, 0.19, 0.39, 0.18),
        (523.251, 0.38, 0.48, 0.17),
        (392.000, 0.57, 0.76, 0.16),
        (261.626, 0.72, 0.68, 0.12),
    )
    return _create_chime(notes, 1.42, 0.48)


def write_wav(samples: array, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as output:
        output.setnchannels(2)
        output.setsampwidth(2)
        output.setframerate(SAMPLE_RATE)
        output.writeframes(samples.tobytes())
    return path


def write_install_chime(path: Path = OUTPUT_PATH) -> Path:
    return write_wav(create_install_chime(), path)


def write_lifecycle_chimes(directory: Path = LIFECYCLE_DIR) -> tuple[Path, Path]:
    directory = Path(directory)
    start = write_wav(create_start_chime(), directory / "csra-start.wav")
    exit = write_wav(create_exit_chime(), directory / "csra-exit.wav")
    return start, exit


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=OUTPUT_PATH,
        help="installation WAV destination",
    )
    parser.add_argument(
        "--lifecycle-dir",
        type=Path,
        default=LIFECYCLE_DIR,
        help="directory for startup and shutdown WAV files",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="also generate the CSRA startup and shutdown cues",
    )
    args = parser.parse_args(argv)
    print(f"Generated: {write_install_chime(args.output)}")
    if args.all:
        for path in write_lifecycle_chimes(args.lifecycle_dir):
            print(f"Generated: {path}")


if __name__ == "__main__":
    main()