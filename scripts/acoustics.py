"""Per-utterance measurements on mono 16 kHz signed little-endian PCM.

These are descriptive features, never emotion labels or action permissions.
NumPy is only needed for audio. No state, voice recordings or identifiers are saved.
"""
from __future__ import annotations

import math
from statistics import median

RATE = 16_000
FRAME = RATE // 50  # 20 ms
MAX_BYTES = 20 * RATE * 2
FLOOR = 10 ** (-56 / 20)
FLATNESS_LIMIT = 0.42


def _samples(pcm):
    if not pcm or len(pcm) % 2 or len(pcm) > MAX_BYTES:
        raise ValueError("invalid_audio")
    import numpy as np
    return np.frombuffer(pcm, dtype="<i2").astype(np.float64) / 32768.0


def _levels(samples):
    """RMS with DC removed, plus a relative speech-energy gate."""
    import numpy as np
    padding = -len(samples) % FRAME
    frames = np.pad(samples, (0, padding)).reshape(-1, FRAME)
    levels = frames.std(axis=1)
    if padding:
        levels[-1] = samples[-(FRAME-padding):].std()
    # Use the upper envelope of a few frames, avoiding a single loud click.
    count = min(4, len(levels))
    peak = float(np.partition(levels, -count)[-count:].mean())
    return levels, levels >= max(FLOOR, peak * 0.06)


def _pitch(samples, active):
    """60 ms autocorrelation windows, 10 ms hop. Normalize over each lag's overlap."""
    import numpy as np
    width = 960
    # Look at short lags too. Otherwise a pure 600 Hz tone has its first
    # eligible peak at TWO periods and is incorrectly reported as 300 Hz.
    lags = np.arange(1, RATE // 50 + 2)
    hz = []
    attempted = 0
    for start in range(0, len(samples) - width + 1, RATE // 100):
        if not active[(start + width // 2) // FRAME]:
            continue
        attempted += 1
        wave = samples[start:start+width]
        wave = wave - wave.mean()
        energy = np.cumsum(wave * wave)
        norm = np.sqrt(energy[-lags-1] * np.maximum(0, energy[-1] - energy[lags-1]))
        corr = np.correlate(wave, wave, "full")[width-1+lags] / np.maximum(norm, 1e-12)
        # Prefer the earliest strong local maximum to avoid octave-down errors.
        peaks = np.flatnonzero((corr[1:-1] >= corr[:-2]) & (corr[1:-1] > corr[2:])) + 1
        if not len(peaks):
            continue
        good = peaks[corr[peaks] >= max(0.55, 0.92 * float(corr[peaks].max()))]
        if not len(good):
            continue
        i = good[0]
        left, center, right = corr[i-1:i+2]
        delta = 0.5 * (left - right) / (left - 2 * center + right)
        f0 = float(RATE / (lags[i] + delta))
        if 49.95 <= f0 <= 550.05:
            hz.append(min(550.0, max(50.0, f0)))
    if len(hz) < max(3, attempted * 0.20):
        return None
    value = median(hz)
    # Large bimodal jumps are often octave errors, especially in brief clips.
    if float(np.percentile(hz, 75) - np.percentile(hz, 25)) > 0.60 * value:
        return None
    return round(value, 2)


def flatness(blocks):
    """Spectral flatness of one or more 20 ms frames, excluding DC."""
    import numpy as np
    power = np.abs(np.fft.rfft(blocks * np.hanning(FRAME), axis=-1)[..., 1:])**2 + 1e-12
    return np.exp(np.mean(np.log(power), axis=-1)) / power.mean(axis=-1)


def quality(pcm: bytes) -> list[str]:
    """Return coarse local flags. Detecting energy is not identifying a speaker."""
    import numpy as np
    try:
        samples = _samples(pcm)
    except ValueError:
        return ["invalid_audio"]
    levels, active = _levels(samples)
    if active.sum() < 3:
        return ["no_speech"]
    clip_fraction = np.count_nonzero(np.abs(samples) >= 0.999) / (active.sum() * FRAME)
    if clip_fraction >= 0.01 or np.median(levels[active]) < 0.003:
        return ["low_quality"]
    # Reject near-white stationary broadband input, without classifying its source.
    if len(samples) >= 3 * FRAME:
        blocks = samples[:len(samples)//FRAME*FRAME].reshape(-1, FRAME)
        blocks = blocks[active[:len(blocks)]]
        if np.median(flatness(blocks)) > FLATNESS_LIMIT:
            return ["low_quality"]
    return []


def measure(pcm: bytes, text: str) -> dict:
    """Measure the entire clip; use only the speech span for pace and pause ratio."""
    import numpy as np
    samples = _samples(pcm)
    result = dict(duration_ms=max(1, round(len(samples) * 1000 / RATE)),
                  pace_cps=None, pitch_hz=None, energy_dbfs=None, pause_ratio=None)
    if quality(pcm):
        return result
    levels, active = _levels(samples)
    # Don't let noisy pre-roll or trailing room noise slow the apparent pace.
    # Trim only the edges, retaining unvoiced consonants inside the utterance.
    blocks = np.pad(samples, (0, -len(samples) % FRAME)).reshape(-1, FRAME)
    voiced = active & (flatness(blocks) <= FLATNESS_LIMIT)
    runs = np.flatnonzero(voiced[:-2] & voiced[1:-1] & voiced[2:])
    if len(runs):
        active[:runs[0]] = False
        active[runs[-1]+3:] = False
    first, last = np.flatnonzero(active)[[0, -1]]
    span = (min((int(last)+1) * FRAME, len(samples)) - int(first)*FRAME) / RATE
    chars = [c for c in text if c.isalnum()]
    han = sum("\u3400" <= c <= "\u4dbf" or "\u4e00" <= c <= "\u9fff" for c in chars)
    if han >= 4 and han / len(chars) >= 0.7 and han / span <= 50:
        result["pace_cps"] = round(han / span, 2)
    result["energy_dbfs"] = round(float(np.median(20 * np.log10(levels[active]))), 2)
    result["pitch_hz"] = _pitch(samples, active)
    if span >= 0.4:
        # Both ends are active, so changes of state always come in pairs.
        boundaries = np.flatnonzero(np.diff(active[first:last+1])).reshape(-1, 2)
        quiet = boundaries[:, 1] - boundaries[:, 0]
        seconds = int(quiet[quiet >= 10].sum()) * FRAME / RATE
        result["pause_ratio"] = round(seconds / span, 4)
    return result


def relative(metrics: dict, history: list[dict]) -> dict | None:
    """Score against earlier valid samples, before appending this observation."""
    rows = history[-60:]
    if len(rows) < 12:
        return None

    def valid(value):
        return type(value) in (int, float) and math.isfinite(value)

    result = {"n": len(rows)}
    for key, out, minimum in (("pace_cps", "pace_z", 0.05),
                              ("pitch_hz", "pitch_z", 0.5),
                              ("energy_dbfs", "energy_z", 0.1),
                              ("pause_ratio", "pause_z", 0.005)):
        result[out] = None
        values = [row[key] for row in rows if valid(row.get(key))]
        if len(values) < 12 or not valid(metrics.get(key)):
            continue
        center = median(values)
        mad = median(abs(x - center) for x in values)
        if mad < minimum:
            continue
        z = (metrics[key] - center) / (1.4826 * mad)
        result[out] = round(min(5.0, max(-5.0, z)), 2)
    return result
