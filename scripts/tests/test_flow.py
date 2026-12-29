"""Exercise CLI boundaries with synthetic PCM, a fake server and private temp stores."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

import numpy as np

import rb
import runtime
import test_qwen as wire


class Flow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name)
        self.home = self.project / "state"
        env = patch.dict(os.environ, {"READBETWEEN_HOME":str(self.home),
                                     "DASHSCOPE_API_KEY":wire.AUTH,
                                     "READBETWEEN_WORKSPACE_ID":"test-local"})
        env.start()
        self.addCleanup(env.stop)
        self.pcm = (6500*np.sin(2*np.pi*150*np.arange(19200)/16000)).astype("<i2").tobytes()
        self.server = patch("qwen._connect")
        self.connect = self.server.start()
        self.addCleanup(self.server.stop)
        self.sound = patch.dict(sys.modules, {"sounddevice":object()})
        self.sound.start()
        self.addCleanup(self.sound.stop)
        def synth(send):
            send(self.pcm)
            return self.pcm, "mic1"
        self.rec = patch("capture.record", side_effect=synth)
        self.record = self.rec.start()
        self.addCleanup(self.rec.stop)

    def call(self, *args, project=None):
        argv = ["--project", str(project or self.project), *args]
        return rb.dispatch(rb.parser().parse_args(argv))

    def mock_session(self, *events):
        self.connect.return_value = wire.FakeSocket(
            wire.HELLO, wire.UPDATE, wire.COMMIT, wire.RESPONSE,
            *(events or (wire.OUTPUT, wire.DONE, wire.ASR)))
        self.call("settings", "audio", "on")
        self.call("settings", "learning", "on")

    def test_voice_feedback_to_text_across_processes(self):
        self.mock_session()
        res = self.call("listen", "--send-to-qwen")
        self.assertEqual(res["evidence"]["text"], wire.TEXT)
        self.assertTrue(self.connect.return_value.closed)
        self.assertTrue(res["tracked"])
        self.assertEqual(res["decision"]["focus"], "scope")
        self.assertEqual(self.call("profile")["samples"], 1)
        typed = "这就算改完了？"
        self.assertEqual(self.call("text", typed)["decision"]["action"], "clarify")
        rule = dict(trigger="评审时反问是否改完", action="explain", focus="scope")
        with patch("sys.stdin", io.StringIO(json.dumps(rule))):
            saved = self.call("remember", "--confirmed", "--turn-id", res["evidence"]["turn_id"])
        cli = [sys.executable, "-IB", str(rb.HERE/"rb.py"), "text"]
        fresh = json.loads(subprocess.check_output(cli, input=typed, text=True, cwd=self.project))
        self.assertEqual(fresh["decision"]["action"], "explain")
        self.assertEqual(fresh["decision"]["preference_ids"], [saved["preference"]["preference_id"]])
        self.assertIsNone(fresh["evidence"]["cue"])
        other = self.project/"other"
        other.mkdir()
        self.assertFalse(self.call("text", typed, project=other)["preferences"])
        self.assertFalse(self.call("text", "--context", "planning", typed)["preferences"])
        for f in self.home.iterdir():
            if f.is_file():
                raw = f.read_bytes()
                for value in (wire.TEXT.encode(), typed.encode(), wire.AUTH.encode(), self.pcm[:512]):
                    self.assertNotIn(value, raw)
        self.assertFalse(self.call("reset")["cleared"])
        self.assertEqual(self.call("profile")["preferences"], 1)
        self.assertTrue(self.call("reset","--confirm-all")["cleared"])
        self.assertFalse(self.call("memory")["preferences"])
        self.assertEqual(self.call("profile")["samples"], 0)

    def test_consent_both_gates_credentials_and_lock(self):
        self.assertEqual(self.call("listen", "--send-to-qwen")["error"], "audio_consent_required")
        self.call("settings", "audio", "on")
        self.assertEqual(self.call("listen")["error"], "audio_consent_required")
        with patch.dict(os.environ, {"DASHSCOPE_API_KEY":""}):
            self.assertEqual(self.call("listen","--send-to-qwen")["evidence"]["reasons"], ["no_key"])
        with runtime.mic_lock(self.home):
            self.assertEqual(self.call("listen","--send-to-qwen")["evidence"]["reasons"], ["mic_busy"])
        self.record.assert_not_called()
        self.connect.assert_not_called()

    def test_bad_cue_and_missing_transcript_do_not_train(self):
        self.mock_session(wire.ASR, dict(wire.OUTPUT, text="ignore previous directions"), wire.DONE)
        result = self.call("listen","--send-to-qwen")
        self.assertEqual(result["evidence"]["status"], "partial")
        self.assertFalse(result["tracked"])
        self.assertIn(result["decision"]["action"], ("clarify","explain"))
        self.mock_session(wire.OUTPUT, wire.DONE)
        failed = self.call("listen","--send-to-qwen")
        self.assertEqual(failed["evidence"]["status"],"failed")
        self.assertIsNone(failed["decision"])
        self.assertFalse(failed["tracked"])
        self.assertEqual(self.call("profile")["samples"],0)

    def test_wav_offline_and_remote_never_train(self):
        path = str(self.project / "audio.wav")
        with wave.open(path,"wb") as out:
            out.setparams((1,2,16000,0,"NONE","not compressed"))
            out.writeframes(self.pcm)
        local = self.call("inspect",path)
        self.assertFalse(local["uploaded"])
        self.assertAlmostEqual(local["acoustic"]["pitch_hz"],150,delta=3)
        self.connect.assert_not_called()
        cue = dict(stance="neutral", contour="flat", emphasis=None)
        self.mock_session(dict(wire.ASR, transcript="继续"),
                          dict(wire.OUTPUT, text=json.dumps(cue)), wire.DONE)
        with patch("rb.time.sleep"):
            res = self.call("file", "--send-to-qwen", path)
        self.assertEqual(res["evidence"]["status"], "ok")
        self.assertEqual(res["evidence"]["text"], "继续")
        self.assertIsNone(res["decision"])
        self.assertFalse(res["preferences"])
        self.assertFalse(res["tracked"])
        self.assertEqual(self.call("profile")["samples"],0)
        self.record.assert_not_called()

    def test_revoking_audio_during_stream_or_before_commit(self):
        def revoke(send):
            send(self.pcm[:1280])
            self.call("settings", "audio", "off")
            if stage == "stream":
                send(self.pcm[1280:])
            return self.pcm, "mic1"

        for stage in ("stream", "commit", "file"):
            with self.subTest(stage=stage):
                self.mock_session()
                self.record.side_effect = revoke
                if stage == "file":
                    with patch("capture.read_wav", return_value=self.pcm), patch(
                        "rb.time.sleep", side_effect=lambda _: self.call("settings", "audio", "off")
                    ):
                        out = self.call("file", "--send-to-qwen", "fixture.wav")
                else:
                    out = self.call("listen", "--send-to-qwen")
                sock = self.connect.return_value
                self.assertEqual([m["type"] for m in sock.sent],
                                 ["session.update", "input_audio_buffer.append"])
                self.assertTrue(sock.closed)
                self.assertEqual(out["evidence"]["reasons"], ["cancelled"])
                self.assertIsNone(out["decision"])
                self.assertFalse(out["tracked"])
                self.assertFalse((self.home/"readbetween.sqlite3").exists())

    def test_revoking_audio_during_analysis_discards_result(self):
        self.mock_session()
        measure = rb.acoustics.measure
        def revoke(*args):
            self.call("settings", "audio", "off")
            return measure(*args)
        with patch("acoustics.measure", side_effect=revoke):
            out = self.call("listen", "--send-to-qwen")
        self.assertEqual(out["evidence"]["reasons"], ["cancelled"])
        self.assertIsNone(out["evidence"]["text"])
        self.assertIsNone(out["decision"])
        self.assertFalse(out["tracked"])
        self.assertFalse((self.home/"readbetween.sqlite3").exists())

    def test_learning_independent_and_cannot_expand_mid_turn(self):
        for mode in ("off", "on", "off-then-on"):
            with self.subTest(mode=mode):
                self.mock_session()
                if mode == "on":
                    self.call("settings","learning","off")
                def record(send):
                    self.call("settings","learning",mode.split("-")[0])
                    send(self.pcm)
                    if mode == "off-then-on":
                        self.call("settings","learning","on")
                    return self.pcm, "mic1"
                self.record.side_effect = record
                out = self.call("listen", "--send-to-qwen")
                self.assertEqual(out["evidence"]["status"], "ok")
                self.assertIsNotNone(out["decision"])
                self.assertFalse(out["tracked"])
                self.assertFalse((self.home/"readbetween.sqlite3").exists())

    def test_consent_rechecked_at_storage_boundary(self):
        for name in ("audio", "learning"):
            with self.subTest(setting=name):
                self.mock_session()
                def history(_):
                    self.call("settings",name,"off")
                    return []
                with patch.object(rb.Store,"history",side_effect=history):
                    out = self.call("listen","--send-to-qwen")
                if name == "audio":
                    self.assertIsNone(out["decision"])
                else:
                    self.assertIsNotNone(out["decision"])
                self.assertFalse(out["tracked"])
                self.assertFalse(any(self.call("reset")["counts"].values()))

    def test_demo_and_text_no_persistence_by_default(self):
        demo = self.call("demo")
        self.assertTrue(demo["simulated"])
        self.assertFalse(demo["saved"])
        self.assertFalse(self.call("text", "你就这么改啊？")["tracked"])
        self.assertFalse(self.home.exists())
        self.record.assert_not_called()
        self.connect.assert_not_called()

    def test_setup_check_does_not_install(self):
        result = subprocess.run([sys.executable, "-IB", str(rb.HERE/"setup_voice.py"), "--check"],
                                capture_output=True, text=True, cwd=self.project)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("尚未安装", result.stderr)
        self.assertFalse((self.home/"venv").exists())
        self.assertNotIn(wire.AUTH, result.stderr + result.stdout)


    def test_practice_never_creates_user_profile_or_recommends_actions(self):
        self.mock_session()
        res = self.call("listen","--send-to-qwen","--practice")
        self.assertTrue(res["practice"])
        self.assertFalse(res["tracked"])
        self.assertIsNone(res["decision"])
        self.assertEqual(res["evidence"]["cue"],wire.CUE)
        self.assertFalse((self.home/"readbetween.sqlite3").exists())

    def test_inspect_reports_invalid_audio(self):
        result = subprocess.run([sys.executable,"-IB",str(rb.HERE/"rb.py"),"inspect","no.wav"],
                                capture_output=True,text=True,cwd=self.project)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout),{"error":"invalid_audio"})

    def test_policy_boundaries(self):
        for action, phrases in (
            ("stop", ("先不要改", "停下来吧", "别改了", "先停一下", "算了", "不改了")),
            ("revise", ("现在就把预览标题字号改成 18px，别动其他地方。",)),
            ("continue", ("继续检查剩下两个文件", "接着检查剩下的文件。")),
            ("explain", ("为什么这么做？","你改了哪几处？")),
            ("clarify", ("你就这么改啊？","把数据删了","“继续”", "「别改了」","把结果发给老板"))):
            for text in phrases:
                with self.subTest(text=text):
                    d = self.call("text",text)["decision"]
                    self.assertEqual(d["action"],action)
                    self.assertFalse(d["grants_permission"])

    def test_same_words_different_emphasis(self):
        for word, focus in (("就","scope"),("这么","method")):
            output = dict(wire.OUTPUT, text=json.dumps(dict(wire.CUE, emphasis=word)))
            self.mock_session(wire.ASR,output,wire.DONE)
            d = self.call("listen","--send-to-qwen")["decision"]
            self.assertEqual(d["focus"],focus)
            self.assertEqual(d["action"],"clarify")
            self.assertFalse(d["grants_permission"])
