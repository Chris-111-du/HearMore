"""Simulate completed and incomplete exchanges. No network access."""
import base64
import itertools
import socket
from concurrent.futures import ThreadPoolExecutor
import json
import unittest
from unittest.mock import patch

import qwen

CUE = {"stance": "questioning", "contour": "rise", "emphasis": "就"}
TEXT = "你就这么改啊"
HELLO = {"type": "session.created", "session": {"id": "session1"}}
UPDATE = {"type": "session.updated", "session": {
    "id": "session1", "model": qwen.MODEL, "turn_detection": None,
    "modalities": ["text"], "input_audio_transcription": {"model": "fun-asr"}}}
COMMIT = {"type": "input_audio_buffer.committed", "item_id": "input1"}
ASR = {"type": "conversation.item.input_audio_transcription.completed",
       "item_id": "input1", "transcript": TEXT}
RESPONSE = {"type": "response.created", "response": {"id": "response1"}}
OUTPUT = {"type": "response.text.done", "response_id": "response1",
          "item_id": "output1", "text": json.dumps(CUE)}
DONE = {"type": "response.done", "response": {"id": "response1", "status": "completed"}}
AUTH = "secret_test_token"

class FakeSocket:
    def __init__(self, *events):
        self.events = iter(events)
        self.sent = []
        self.closed = False

    def recv(self, timeout):
        if not 0 < timeout <= 6:
            raise ValueError()
        event = next(self.events, TimeoutError(AUTH))
        if isinstance(event, Exception):
            raise event
        return json.dumps(event) if isinstance(event, dict) else event

    def send(self, data):
        self.sent.append(json.loads(data))

    def close(self):
        self.closed = True


class SessionTests(unittest.TestCase):
    def test_address_headers_frames_once(self):
        ws = FakeSocket(HELLO, UPDATE, COMMIT, ASR, RESPONSE, OUTPUT, DONE)
        audio = b'\x02\x00' * 1200
        with patch("websockets.sync.client.connect", return_value=ws) as connect:
            with qwen.QwenSession("llm-test", AUTH) as session:
                session.send(audio)
                self.assertEqual(session.finish(), {
                    "status": "ok", "text": TEXT, "cue": CUE, "reasons": []})
                with self.assertRaises(qwen.QwenError):
                    session.finish()
                with self.assertRaises(qwen.QwenError):
                    session.send(audio)
        self.assertTrue(ws.closed)
        self.assertEqual(connect.call_count, 1)
        url, = connect.call_args.args
        self.assertEqual(url, "wss://llm-test.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime?model=qwen-audio-3.1-realtime-flash")
        options = connect.call_args.kwargs
        self.assertIsNone(options["proxy"])
        self.assertEqual(options["additional_headers"]["Authorization"], "Bearer " + AUTH)
        self.assertEqual([msg["type"] for msg in ws.sent], [
            "session.update", "input_audio_buffer.append", "input_audio_buffer.append",
            "input_audio_buffer.commit", "response.create"])
        self.assertNotIn(AUTH, str(ws.sent))
        self.assertEqual(ws.sent[0]["session"]["modalities"], ["text"])
        self.assertIsNone(ws.sent[0]["session"]["turn_detection"])
        parts = [base64.b64decode(msg['audio']) for msg in ws.sent[1:3]]
        self.assertEqual(list(map(len,parts)), [1280,1120])
        self.assertEqual(b"".join(parts), audio)

    def test_real_frames_over_in_memory_socketpair(self):
        # No DNS, TCP, TLS, real microphone, key, or remote API.
        from websockets.sync.server import ServerConnection
        from websockets.server import ServerProtocol
        from websockets.sync.client import connect

        local, remote = socket.socketpair()

        def server():
            with ServerConnection(remote, ServerProtocol(), close_timeout=.5) as srv:
                srv.handshake(timeout=2)
                srv.send(json.dumps(HELLO))
                self.assertEqual(json.loads(srv.recv(timeout=2))["type"], "session.update")
                srv.send(json.dumps(UPDATE))
                types = ("input_audio_buffer.append", "input_audio_buffer.commit",
                         "response.create")
                for kind in types:
                    self.assertEqual(json.loads(srv.recv(timeout=2))["type"], kind)
                for event in [COMMIT, RESPONSE, OUTPUT, DONE, ASR]:
                    srv.send(json.dumps(event))

        def fake_connection(*_):
            return connect("ws://localhost/mock", unix=True, sock=local,
                           open_timeout=2, close_timeout=.5, proxy=None)

        with ThreadPoolExecutor(max_workers=1) as executor:
            worker = executor.submit(server)
            with patch('qwen._connect', new=fake_connection):
                with qwen.QwenSession('workspace', AUTH) as session:
                    session.send(bytes(1280))
                    result = session.finish()
            worker.result(timeout=4)
            self.assertEqual(result, dict(status="ok", text=TEXT, cue=CUE, reasons=[]))

    def test_credentials_and_workspace(self):
        for wk, key in [("", AUTH), ("a.evil", AUTH), ("a@foo", AUTH), ("ws", "a\r\nb"),
                        ("危", AUTH), ("a/", AUTH), ("a", ""), ("-a", AUTH), ("a-",AUTH)]:
            with self.assertRaises(qwen.QwenError) as e:
                qwen.QwenSession(wk, key)
            self.assertEqual(e.exception.code, "no_key")
        with patch("websockets.sync.client.connect", side_effect=ValueError(AUTH)) as connect:
            with self.assertRaises(qwen.QwenError) as e:
                with qwen.QwenSession("ok", AUTH):
                    pass
            self.assertNotIn(AUTH, str(e.exception))
            self.assertEqual(connect.call_count, 1)

    def test_constant_server_model_alias(self):
        hello = dict(HELLO,session=dict(HELLO["session"],model="backend-alias"))
        update = dict(UPDATE,session=dict(UPDATE["session"],model="backend-alias"))
        sock = FakeSocket(hello,update)
        with patch("qwen._connect",return_value=sock):
            with qwen.QwenSession("local",AUTH):
                self.assertEqual(len(sock.sent),1)
        self.assertTrue(sock.closed)

    def test_settings_rejected_before_audio(self):
        for patch_fields in ({"id": "stale"}, {"model": "unrelated"}, {"modalities": ["audio"]},
                             {"turn_detection": {"type":"server_vad"}},
                             {"input_audio_transcription": None},
                             {"input_audio_format": "not_pcm"}):
            sock = FakeSocket(HELLO, dict(UPDATE, session={**UPDATE['session'], **patch_fields}))
            with patch("qwen._connect", return_value=sock):
                with self.assertRaises(qwen.QwenError):
                    with qwen.QwenSession("ws", AUTH):
                        self.fail("Invalid settings accepted")
            self.assertEqual(len(sock.sent), 1)
            self.assertTrue(sock.closed)

    def _run(self, *events, audio=b'\x01\x02'):
        socket = FakeSocket(HELLO, UPDATE, *events)
        with patch("qwen._connect", return_value=socket):
            with qwen.QwenSession("workspace1", AUTH) as stream:
                if audio is not None:
                    stream.send(audio)
                result = stream.finish()
        self.assertTrue(socket.closed)
        return result

    def test_all_final_event_orders(self):
        for events in itertools.permutations([COMMIT, ASR, RESPONSE, OUTPUT, DONE]):
            self.assertEqual(self._run(*events), {
                "status": "ok", "text": TEXT, "cue": CUE, "reasons": []})

    def test_unconfirmed_transcript(self):
        for mismatch in [dict(ASR, item_id="output1"), dict(ASR, transcript="  "),
                         dict(ASR, transcript="x" * 2049),
                         dict(ASR, type="conversation.item.input_audio_transcription.failed"),
                         dict(ASR, type="conversation.item.input_audio_transcription.delta")]:
            result = self._run(COMMIT, RESPONSE, mismatch, OUTPUT, DONE)
            self.assertEqual(result["status"], "failed")
            self.assertIsNone(result["cue"])
            self.assertIsNone(result["text"])
        result = self._run(COMMIT, RESPONSE, OUTPUT, DONE)
        self.assertEqual(result["reasons"], ["transcript_missing", "timeout"])

    def test_no_model_text_as_user_text(self):
        for outputs in [[dict(OUTPUT, response_id="unrelated"), DONE], [OUTPUT],
                        [dict(DONE,response={"id":"response1","status":"failed"})],
                        [OUTPUT, ConnectionError(AUTH)],
                        [dict(OUTPUT,type="response.text.delta"),DONE]]:
            result = self._run(COMMIT, ASR, RESPONSE, *outputs)
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["text"], TEXT)
            self.assertIsNone(result["cue"])
            self.assertNotIn(AUTH, str(result))

    def test_duplicates_conflicts_ignored_or_rejected(self):
        same = dict(ASR, event_id="asr")
        self.assertEqual(self._run(COMMIT, same, same, RESPONSE, OUTPUT, DONE)["status"],"ok")
        for e in [dict(COMMIT,item_id="input2"), dict(RESPONSE,response={"id":"resp2"}),
                  dict(ASR,transcript="different"), {"type":"error","message":AUTH},
                  "malformed", [], {"type":"session.updated"}]:
            result = self._run(COMMIT, ASR, RESPONSE, e, OUTPUT, DONE)
            self.assertEqual(result["status"], "failed")
            self.assertNotIn(AUTH, str(result))
        cancelled = dict(DONE,response={"id":"response1","status":"cancelled"})
        self.assertEqual(self._run(COMMIT, ASR, RESPONSE, OUTPUT, cancelled)["reasons"],
                         ["cancelled"])

    def test_cue_allowlist(self):
        for output in [dict(CUE, stance="maybe"), dict(CUE, emphasis="invented"),
                       dict(CUE, action="execute"), dict(CUE, contour=["fall"]), {}]:
            self.assertEqual(self._run(COMMIT, ASR, RESPONSE,
                                       dict(OUTPUT, text=json.dumps(output)), DONE),
                             {"status":"partial","text":TEXT,"cue":None,"reasons":["invalid_cue"]})
        duplicate = '{"stance":"questioning","stance":"unknown","emphasis":null,"contour":"flat"}'
        self.assertEqual(self._run(COMMIT, ASR, RESPONSE, dict(OUTPUT,text=duplicate),
                                   DONE)["status"],"partial")

    def test_reject_bad_or_missing_audio(self):
        self.assertEqual(self._run(audio=None)["reasons"],["no_speech"])
        for audio in [b"", b"x", b"0"*640002]:
            with self.assertRaises(qwen.QwenError):
                self._run(audio=audio)

if __name__ == '__main__':
    unittest.main()
