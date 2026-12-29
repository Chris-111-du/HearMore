"""Explicit, single-turn microphone capture and bounded PCM WAV import.

The audio callback only queues samples. All transport calls run on the caller's
thread. No audio is saved. The caller owns the recording lock and cloud session.
"""
from collections import deque
import hashlib
from pathlib import Path
from queue import Empty, Full, Queue
import struct
import sys
from threading import Event
import time

from acoustics import FLATNESS_LIMIT, flatness

RATE = 16_000
SAMPLES = 320
PACKET = 2 * SAMPLES * 2   # 40 ms
LIMIT = 20 * RATE * 2


class CaptureError(Exception):
    """A stable reason code. Avoid leaking device names and file paths."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def read_wav(path: str) -> bytes:
    """Accept one regular PCM16 mono RIFF/WAVE file, with exact chunk sizes."""
    file = Path(path)
    try:
        if not file.is_file():
            raise CaptureError("invalid_audio")
        with file.open("rb") as stream:
            raw = stream.read(LIMIT + 65536 + 1)
    except (OSError, ValueError):
        raise CaptureError("invalid_audio") from None
    if (len(raw) < 44 or len(raw) > LIMIT + 65536 or raw[:4] != b"RIFF"
            or raw[8:12] != b"WAVE" or struct.unpack_from("<I", raw, 4)[0] != len(raw)-8):
        raise CaptureError("invalid_audio")
    offset, fmt, data = 12, False, None
    while offset < len(raw):
        if offset + 8 > len(raw):
            raise CaptureError("invalid_audio")
        key, size = struct.unpack_from("<4sI", raw, offset)
        offset += 8
        if offset + size + size % 2 > len(raw):
            raise CaptureError("invalid_audio")
        if key == b"fmt ":
            if fmt or size < 16 or struct.unpack_from("<HHIIHH", raw, offset) != (
                    1, 1, RATE, RATE*2, 2, 16):
                raise CaptureError("invalid_audio")
            fmt = True
        if key == b"data":
            if not fmt or data is not None or not 0 < size <= LIMIT or size % 2:
                raise CaptureError("invalid_audio")
            data = raw[offset:offset+size]
        offset += size + size % 2
    if data is None:
        raise CaptureError("invalid_audio")
    return data


def _converter(rate):
    """Map each 20 ms of native int16 to PCM16LE. Carry an FIR tail between blocks."""
    import numpy as np
    if rate == RATE:
        return lambda block: np.frombuffer(block, dtype="=i2").astype("<i2", copy=False)
    # Native 44.1/48 kHz inputs need anti-alias filtering before resampling.
    taps = max(32, 16 * ((rate + RATE - 1) // RATE))
    times = np.arange(SAMPLES) * (rate // 50) / SAMPLES
    indices = times.astype(int)
    cutoff = min(1.0, RATE / rate) * 0.92
    delay = (taps-1)/2
    offsets = np.arange(taps) - delay - (times - indices)[:, None]
    kernel = np.sinc(offsets * cutoff) * np.hanning(taps)
    kernel /= kernel.sum(axis=1, keepdims=True)
    tail = np.zeros(taps-1)

    def convert(block):
        nonlocal tail
        joined = np.concatenate((tail, np.frombuffer(block, dtype="=i2")))
        tail = joined[-(taps-1):].copy()
        windows = np.lib.stride_tricks.sliding_window_view(joined, taps)
        values = np.einsum("ij,ij->i", windows[indices], kernel)
        return np.rint(values).clip(-32768, 32767).astype("<i2")

    return convert


def _native_rate(sd, device, info):
    for rate in dict.fromkeys([RATE, int(round(info["default_samplerate"]))]):
        if not 8000 <= rate <= 192000 or rate % 50:
            continue
        try:
            sd.check_input_settings(device=device, channels=1, dtype="int16", samplerate=rate)
            return rate
        except sd.PortAudioError:
            pass
    raise CaptureError("invalid_audio")


def _listen(source, dropped, convert, send):
    before = deque(maxlen=16)
    started = False
    loud_frames = silence = sent = 0
    data = bytearray()
    began = time.monotonic()
    # Wall time also bounds stalls, independent of the device sample clock.
    for frame_index in range(1000):
        if time.monotonic() - began >= 20:
            raise CaptureError("truncated" if started else "no_speech")
        try:
            raw = source.get(timeout=1.0)
        except Empty:
            raise CaptureError("truncated" if started or dropped.is_set() else "timeout") from None
        if dropped.is_set():
            raise CaptureError("truncated")
        samples = convert(raw)
        # Bare level thresholds allow persistent white noise to open the
        # stream for the entire turn. Preserve pre-roll for unvoiced onsets.
        rms = float(samples.std()) / 32768
        audible = (rms >= (0.003 if started else 0.004)
                   and flatness(samples / 32768.0) <= FLATNESS_LIMIT)
        loud_frames = loud_frames + 1 if audible else 0
        if not started:
            before.append(samples.tobytes())
            if loud_frames < 3:
                if frame_index >= 249:
                    raise CaptureError("no_speech")
                continue
            started = True
            # 250 ms of pre-roll plus the 60 ms onset window.
            data.extend(b"".join(before)[-9920:])
            before.clear()
        else:
            data.extend(samples.tobytes())
            # Ignore a lone 20 ms click in the trailing silence.
            if not audible:
                silence += 1
            elif loud_frames >= 2:
                silence = 0
        while len(data) - sent >= PACKET:
            send(bytes(data[sent:sent+PACKET]))
            sent += PACKET
        if silence >= 45:
            if sent < len(data):
                send(bytes(data[sent:]))
            # The callback can flag lost frames while the final send blocks.
            if dropped.is_set() or time.monotonic() - began >= 20:
                raise CaptureError("truncated")
            return bytes(data)
    # No clear end was heard before the limit. Never authorize from a fragment.
    raise CaptureError("truncated")


def record(send) -> tuple[bytes, str]:
    """Stream one utterance and return (16 kHz PCM, pseudonymous device key)."""
    try:
        import sounddevice as sd
        import numpy  # noqa: F401 — import before opening a microphone
    except (ImportError, OSError):
        raise CaptureError("invalid_audio") from None
    try:
        info = sd.query_devices(kind="input")
        device = info.get("index")
        rate = _native_rate(sd, device, info)
        key_text = f"{info.get('hostapi', '')}/{info['name']}/{rate}"
        key = hashlib.sha256(key_text.encode("utf-8")).hexdigest()[:16]
        convert = _converter(rate)
        source = Queue(maxsize=25)
        dropped = Event()

        def audio_callback(indata, frames, time_info, status):
            if status or frames != rate // 50 or len(indata) != frames * 2:
                dropped.set()
            try:
                source.put_nowait(b"" if dropped.is_set() else bytes(indata))
            except Full:
                dropped.set()

        with sd.RawInputStream(device=device, channels=1, samplerate=rate,
                               blocksize=rate // 50, dtype="int16",
                               callback=audio_callback):
            print("\aHearMore 录音中，请说一句。停顿约一秒结束，Ctrl+C 取消。", file=sys.stderr, flush=True)
            pcm = _listen(source, dropped, convert, send)
            return pcm, key
    except KeyboardInterrupt:
        raise CaptureError("cancelled") from None
    except PermissionError:
        raise CaptureError("no_permission") from None
    except sd.PortAudioError as exc:
        if "unavailable" in str(exc).lower() or "busy" in str(exc).lower():
            raise CaptureError("mic_busy") from None
        raise CaptureError("no_permission") from None
