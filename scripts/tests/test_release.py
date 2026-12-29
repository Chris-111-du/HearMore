"""Offline review cases. Selected to reproduce defects, not to estimate accuracy."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import rb
import qwen
import test_qwen as wire

CASES = [
  ("把标题改成蓝色，先别动","stop"),
  ("先停一下，解释一下为什么这样改","stop"),
  ("把标题改成红色，算了，别改了","stop"),
  ("不要再改了","stop"),
  ("先别改我想看一下","stop"),
  ("继续。等等，先暂停。","stop"),
  ("把标题改成 18px 会不会太小","explain"),
  ("把标题改成红色好不好","explain"),
  ("请把两个方案比较一下","explain"),
  ("把刚才改过的文件列出来","explain"),
  ("把上次的修改给我看一下","explain"),
  ("为什么换了颜色","explain"),
  ("你就这么改啊？","clarify"),
  ("我说的「继续」是什么意思","clarify"),
  ("这个先不要动","stop"),
  ("把标题改成红色，先不要执行","stop"),
  ("把标题改成蓝色并发布","clarify"),
  ("把两个文件删了","clarify"),
  ("将标题改为蓝色","revise"),
  ("现在就把预览标题字号改成 18px，别动其他地方。","revise"),
  ("继续检查剩下两个文件","continue"),
  ("继续","continue"),
]


def decide(text, prefs=()):
    return rb.hint(rb.evidence(rb.new_turn(), "text", text=text), prefs)


class ReleaseReview(unittest.TestCase):
    def test_review_feedback(self):
        for phrase, target in CASES:
            with self.subTest(phrase=phrase):
                d = decide(phrase)
                self.assertEqual(d["action"], target)
                self.assertFalse(d["grants_permission"])

    def test_reports_and_alternatives(self):
        for text in ["他说先别动", "如果我说先别动你会怎么办", "要不要先停一下",
                     "这里写着继续", "能不能继续", "不要把标题改成蓝色",
                     "把这个改成蓝色", "把标题改成蓝色还是红色", "修改了几个地方",
                     "把标题改成红色不太好吧", "把页面改成蓝色，如果可以的话"]:
            with self.subTest(text=text):
                self.assertIn(decide(text)["action"], ("explain", "clarify"))

    def test_report_example_uncertainty_and_negation(self):
        for text in ("把项目改成英文我没让你现在动手", "你把侧栏改成红色了",
                     "把价格改成 100 只是个例子", "把标题改成 18px 我不确定",
                     "你刚才把标题改成蓝色了", "把颜色改成橙色的事再考虑一下"):
            with self.subTest(text=text):
                self.assertNotIn(decide(text)["action"], ("revise", "continue"))

    def test_unrelated_preference(self):
        with tempfile.TemporaryDirectory() as folder, rb.Store(Path(folder),Path(folder)) as db:
            t = rb.new_turn()
            db.track(t,"review")
            unrelated = db.remember(t, "结算页核对价格", "explain", "scope")
            text = "这就算改完了？"
            self.assertEqual(db.recall(text,"review"), [])
            self.assertEqual(decide(text,[unrelated])["action"], "clarify")
            self.assertEqual(db.recall("结算页核对价格","review"), [unrelated])

    def test_conflicting_preferences(self):
        def rule(trigger,action,scope="project"):
            return dict(trigger=trigger,preferred_action=action,scope=scope,focus="scope",
                        preference_id="p_test0001")
        q = "这就算改完了？"
        good = rule("评审时反问是否改完","explain")
        self.assertEqual(decide(q,[good])["action"],"explain")
        self.assertEqual(decide(q,[good,rule("反问是否改完","clarify")])["action"],"clarify")
        self.assertEqual(decide(q,[good,rule("反问是否改完","clarify","personal")])["action"],"explain")
        self.assertEqual(decide(q,[rule(q,"revise")])["action"],"clarify")
        self.assertEqual(decide("行吧",[rule("行","explain")])["action"],"clarify")

    def test_replayed_command_has_no_action(self):
        for phrase in ("继续","停下","把标题改成蓝色"):
            ev = rb.evidence(rb.new_turn(),"file",text=phrase)
            self.assertIsNone(rb.hint(ev,[]))

    def test_id_conflict_discards_turn(self):
        conn = wire.FakeSocket(wire.HELLO,wire.UPDATE,wire.COMMIT,wire.RESPONSE,
                               dict(wire.ASR,event_id="same"),
                               dict(wire.ASR,event_id="same",transcript="先别动"),
                               wire.OUTPUT,wire.DONE)
        with patch("qwen._connect",return_value=conn), qwen.QwenSession("local",wire.AUTH) as sess:
            sess.send(bytes(1280))
            out = sess.finish()
        self.assertEqual(out["status"],"failed")
        self.assertIsNone(out["text"])

    def test_no_commit_after_failed_send(self):
        sock = wire.FakeSocket(wire.HELLO,wire.UPDATE)
        with patch("qwen._connect",return_value=sock), qwen.QwenSession("local",wire.AUTH) as sess:
            with patch.object(sock,"send",side_effect=TimeoutError()), self.assertRaises(qwen.QwenError):
                sess.send(bytes(1280))
            with self.assertRaises(qwen.QwenError):
                sess.finish()
        self.assertEqual(len(sock.sent),1)

    def test_demo_ignores_state(self):
        result = subprocess.check_output([sys.executable,"-IB",str(rb.HERE/"rb.py"),"demo"],
                                         env=dict(os.environ,READBETWEEN_HOME="relative"))
        self.assertTrue(json.loads(result)["simulated"])

    def test_incomplete_venv_does_not_take_over(self):
        with tempfile.TemporaryDirectory() as t:
            venv = Path(t)/"venv"
            (venv/"bin").mkdir(parents=True)
            (venv/".installing").touch()
            (venv/"bin"/"python").touch()
            cmd = [sys.executable,"-IB",str(rb.HERE/"rb.py"),"inspect","does-not-exist.wav"]
            result = subprocess.run(cmd, env=dict(os.environ,READBETWEEN_HOME=t),capture_output=True)
            self.assertEqual(json.loads(result.stdout),{"error":"invalid_audio"})
