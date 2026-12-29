"""Signal and microphone tests. All sound is generated; no real input device is touched."""
import contextlib
import io
from queue import Queue
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import wave

import acoustics as ac
import capture

try:
    import numpy as np
except ImportError:
    np = None


def tone(hz=200, ms=1000, amp=5000, rate=16000):
    t = np.arange(ms * rate // 1000) / rate
    samples = np.sin(2 * np.pi * hz * t) * amp
    return np.clip(samples, -32768, 32767).astype("<i2").tobytes()


def wav(raw, channels=1, rate=16000, width=2):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as f:
        f.setparams((channels, width, rate, 0, "NONE", ""))
        f.writeframes(raw)
    return buf.getvalue()


class InputFiles(unittest.TestCase):
    def test_pcm_header_and_size(self):
        data = bytes(3200)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "in.wav"
            path.write_bytes(wav(data))
            self.assertEqual(capture.read_wav(str(path)), data)
            path.write_bytes(wav(bytes(640000)))
            self.assertEqual(len(capture.read_wav(str(path))), 640000)

    def test_bad_headers_and_short_reads(self):
        data = bytes(3200)
        bad = [b"", wav(b""), wav(data, rate=8000), wav(data, channels=2),
               wav(data, width=1), wav(data)[:-1], wav(data)[:-400], wav(bytes(640002)),
               wav(data).replace(b"data", b"xxxx", 1), wav(data).replace(b"WAVE", b"oops", 1)]
        with TemporaryDirectory() as folder:
            path = Path(folder) / "in.wav"
            for i, blob in enumerate(bad):
                path.write_bytes(blob)
                with self.subTest(i=i), self.assertRaisesRegex(capture.CaptureError, "invalid_audio"):
                    capture.read_wav(str(path))


@unittest.skipIf(np is None, "NumPy required for PCM processing")
class Measurements(unittest.TestCase):
    def test_pitch(self):
        for hz in [50, 75, 137, 200, 311, 550]:
            with self.subTest(hz=hz):
                pcm = tone(hz)
                self.assertEqual(ac.quality(pcm), [])
                m = ac.measure(pcm, "你就这么改啊？")
                self.assertAlmostEqual(m["pitch_hz"], hz, delta=.4)
                self.assertEqual(m["duration_ms"], 1000)
                self.assertEqual(m["pace_cps"], 6)
                self.assertAlmostEqual(m["energy_dbfs"], -19.34, delta=.5)

    def test_out_of_band_frequency_is_not_halved(self):
        self.assertIsNone(ac.measure(tone(hz=600), "你就这么改啊")["pitch_hz"])

    def test_invalid_signal_never_sets_pace(self):
        noise = np.random.default_rng(19).normal(0, 900, 16000).astype("<i2").tobytes()
        for pcm in (noise, noise[:1920], tone(amp=60000)):
            self.assertEqual(ac.quality(pcm), ["low_quality"])
            metrics = ac.measure(pcm, "你就这么改啊")
            for field in ("pace_cps", "pitch_hz", "energy_dbfs", "pause_ratio"):
                self.assertIsNone(metrics[field])

    def test_boundaries_and_pauses(self):
        voice = tone(ms=400)
        m = ac.measure(bytes(32000) + voice + bytes(6400) + voice + bytes(6400), "改成蓝色。")
        self.assertEqual(m["pace_cps"], 4)
        self.assertEqual(m["pause_ratio"], 0.2)
        self.assertEqual(m["duration_ms"], 2200)
        self.assertEqual(ac.measure(voice + bytes(5760) + voice, "好")["pause_ratio"], 0)

    def test_no_fictional_rate(self):
        for text in ("好", "嗯", "v0.1 这里", "改 API", "", "12345678"):
            m = ac.measure(tone(ms=120), text)
            self.assertIsNone(m["pace_cps"])
            self.assertIsNone(m["pause_ratio"])

    def test_quality(self):
        for invalid in (b"", bytes(51), bytes(640002)):
            self.assertEqual(ac.quality(invalid), ["invalid_audio"])
        self.assertEqual(ac.quality(bytes(32000)), ["no_speech"])
        self.assertEqual(ac.quality(b"\xff\x7f" * 16000), ["no_speech"])
        self.assertIsNone(ac.measure(bytes(1600), "好")["pitch_hz"])
        self.assertEqual(ac.quality(tone(amp=60000)), ["low_quality"])
        noise = np.random.default_rng(19).normal(0, 900, 16000).astype("<i2")
        self.assertEqual(ac.quality(noise.tobytes()), ["low_quality"])
        self.assertIsNone(ac.measure(noise.tobytes(), "好")["pitch_hz"])

    def test_filtered_rate_conversion(self):
        for rate in (8000, 44100, 48000, 96000):
            with self.subTest(rate=rate):
                convert = capture._converter(rate)
                raw = tone(193, rate=rate)
                n = rate // 50 * 2
                result = b"".join(convert(raw[i:i+n]).tobytes() for i in range(0, len(raw), n))
                self.assertEqual(len(result), 32000)
                self.assertAlmostEqual(ac.measure(result, "嗯")["pitch_hz"], 193, delta=.25)
        convert = capture._converter(48000)
        out = convert(tone(14000, ms=20, rate=48000))
        self.assertLess(out[64:].std(), 25)


class Baseline(unittest.TestCase):
    def test_minimum_and_mad(self):
        rows = [{"pitch_hz": 100+i, "energy_dbfs": -22, "pace_cps": None} for i in range(12)]
        current = {"pitch_hz": 110, "energy_dbfs": -16, "pace_cps": 5}
        self.assertIsNone(ac.relative(current, rows[:-1]))
        m = ac.relative(current, rows)
        self.assertEqual(m["n"], 12)
        self.assertAlmostEqual(m["pitch_z"], 1.01)
        for key in ("energy_z", "pace_z", "pause_z"):
            self.assertIsNone(m[key])
        rows[0]["pitch_hz"] = None
        self.assertIsNone(ac.relative(current, rows)["pitch_z"])

    def test_bound_and_rolling_window(self):
        old = [{"pitch_hz": 300} for _ in range(100)]
        recent = [{"pitch_hz": 100+i, "pace_cps": 2+i/100} for i in range(60)]
        m = ac.relative({"pitch_hz": 500, "pace_cps": .1}, old+recent)
        self.assertEqual(m["n"], 60)
        self.assertEqual(m["pitch_z"], 5)
        self.assertEqual(m["pace_z"], -5)


class Device:
    """A synchronous fake PortAudio interface; one block is queued per get()."""
    class PortAudioError(Exception):
        pass

    def __init__(self, rate, samples, error=False):
        self.rate = rate
        self.samples = samples
        self.offset = 0
        self.error = error
        self.finished = False

    def query_devices(self, **kwargs):
        return dict(index=1, hostapi=0, name="device A", default_samplerate=self.rate)

    def check_input_settings(self, **kwargs):
        if kwargs["samplerate"] != self.rate:
            raise self.PortAudioError("unsupported")

    @contextlib.contextmanager
    def RawInputStream(self, **kwargs):
        self.kw = kwargs
        try:
            yield
        finally:
            self.finished = True

    @contextlib.contextmanager
    def installed(self):
        inner = self

        class Source(Queue):
            def get(self, *args, **kwargs):
                n = inner.kw['blocksize']
                start = inner.offset
                inner.offset += n * 2
                block = inner.samples[start:inner.offset].ljust(n*2, b"\0")
                inner.kw["callback"](block, n, {}, inner.error)
                return super().get(*args, **kwargs)

        with patch.dict(sys.modules, sounddevice=self), patch.object(capture, "Queue", Source):
            with contextlib.redirect_stderr(io.StringIO()):
                yield


@unittest.skipIf(np is None, "NumPy required for the simulated device")
class Capture(unittest.TestCase):
    def test_stream_resume_and_silence_stop(self):
        for rate in [16000, 44100, 48000]:
            dev = Device(rate, bytes(rate) + tone(220, 160, rate=rate))
            packets = []
            with dev.installed():
                pcm, key = capture.record(packets.append)
            self.assertRegex(key, r"^[0-9a-f]{16}$")
            self.assertTrue(dev.finished)
            self.assertEqual(b"".join(packets), pcm)
            self.assertTrue(all(len(p) == 1280 for p in packets[:-1]))
            self.assertLessEqual(len(packets[-1]), 1280)
            # Native-rate FIR filtering can extend the trailing edge by one frame.
            self.assertIn(len(pcm), [32 * (250+160+900+tail) for tail in (0, 20)])
            self.assertAlmostEqual(ac.measure(pcm, "好")["pitch_hz"], 220, delta=.5)

    def test_no_speech_no_upload(self):
        dev = Device(16000, b"")
        with dev.installed(), self.assertRaisesRegex(capture.CaptureError, "no_speech"):
            capture.record(lambda b: self.fail("silence transmitted"))
        self.assertTrue(dev.finished)
        self.assertEqual(dev.offset, 5 * 32000)

    def test_broadband_noise_alone_never_starts_upload(self):
        for rate in (16000, 44100, 48000):
            raw = np.random.default_rng(19).normal(0, 900, rate*5).astype("<i2").tobytes()
            dev = Device(rate, raw)
            with self.subTest(rate=rate), dev.installed(), self.assertRaisesRegex(capture.CaptureError, "no_speech"):
                capture.record(lambda b: self.fail("noise transmitted"))
            self.assertTrue(dev.finished)
            self.assertEqual(dev.offset, rate*10)

    def test_noisy_edges_do_not_define_speech_span(self):
        for rate in (16000, 44100, 48000):
            noise = np.random.default_rng(19).normal(0, 900, rate*10).astype("<i2").tobytes()
            dev = Device(rate, noise[:rate*4] + tone(rate=rate, ms=1500) + noise[rate*4:])
            with self.subTest(rate=rate), dev.installed():
                pcm, _ = capture.record(lambda b: None)
                m = ac.measure(pcm, "你就这么改啊")
                self.assertAlmostEqual(m["pace_cps"], 4, delta=.1)
                self.assertLess(m["duration_ms"], 2800)

    def test_dropout_during_last_send_cannot_commit(self):
        dev = Device(16000, tone(ms=120))
        def send(_):
            if dev.offset == 32 * (120 + 900):
                dev.kw["callback"](bytes(640), 320, {}, True)
        with dev.installed(), self.assertRaisesRegex(capture.CaptureError, "truncated"):
            capture.record(send)
        self.assertTrue(dev.finished)

    def test_overflow_and_max_duration(self):
        for dev in [Device(16000, b"", error=True), Device(16000, tone(ms=20000))]:
            with dev.installed(), self.assertRaisesRegex(capture.CaptureError, "truncated"):
                capture.record(lambda b: None)
            self.assertTrue(dev.finished)

    def test_connection_lost_or_cancelled(self):
        for exception, target in [(KeyboardInterrupt, capture.CaptureError), (RuntimeError, RuntimeError)]:
            def send(data):
                raise exception()
            dev = Device(16000, tone())
            with dev.installed(), self.assertRaises(target):
                capture.record(send)
            self.assertTrue(dev.finished)


if __name__ == "__main__":
    unittest.main()
