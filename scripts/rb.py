#!/usr/bin/env python3
"""HearMore • one explicit input, one response. No edits or shell tools."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import acoustics
import capture
from memory import Store, StoreError
from policy import hint
from qwen import QwenSession, QwenError
from runtime import (LocalError, configure, credentials, data_dir, doctor,
                     mic_lock, private_dir, root, settings)

CONTEXT = ("review", "planning", "implementation")
AUDIO_ERRORS = ("no_permission", "no_key", "mic_busy", "no_speech", "cancelled",
                "truncated", "network", "transcript_missing", "invalid_cue", "low_quality",
                "service_error", "timeout", "invalid_audio", "unknown_speaker", "storage_unavailable")


def new_turn():
    return "t_" + secrets.token_hex(12)


def evidence(turn, source, *, status="ok", text=None, cue=None, acoustic=None,
             relative=None, reasons=None):
    return dict(version="0.1", turn_id=turn, source=source, status=status, text=text,
                cue=cue, acoustic=acoustic, relative=relative, reasons=reasons or [])


def failed(turn, source, code, *extra):
    return dict(evidence=evidence(turn, source, status="failed",
                                  reasons=[c if c in AUDIO_ERRORS else "service_error" for c in (code, *extra)]),
                preferences=[], decision=None, tracked=False)


def attach(ev, home, project, context, learn, device=None, *, check=None):
    """No recognition, enrollment or calibration from audio file replays."""
    preferences, notes, tracked = [], [], False
    if ev["source"] == "file" or ev["status"] == "failed":
        return dict(evidence=ev, preferences=[], decision=None, tracked=False, warnings=[])
    if learn or (home / "readbetween.sqlite3").exists():
        try:
            with Store(home, project) as db:
                preferences = db.recall(ev["text"], context)
                if device and ev["status"] == "ok":
                    ev["relative"] = acoustics.relative(ev["acoustic"], db.history(device))
                if learn and ev["status"] == "ok" and (check is None or check()):
                    db.track(ev["turn_id"], context, device, ev["acoustic"] if device else None)
                    tracked = True
        except (StoreError, OSError):
            notes.append("storage_unavailable")
    if check:
        check()
    return dict(evidence=ev, preferences=preferences, decision=hint(ev, preferences),
                tracked=tracked, warnings=notes)


def voice(args, cfg, home, project):
    turn = new_turn()
    source = "mic" if args.command == "listen" else "file"
    if not cfg["audio"] or not args.send_to_qwen:
        return dict(failed(turn, source, "no_permission"), error="audio_consent_required")
    started = time.monotonic()
    device = None
    learn = cfg["learning"]

    def check_consent():
        # A second process can revoke either setting while capture or inference
        # is running. Never enroll an utterance if learning was off at any check.
        nonlocal learn
        try:
            current = settings(home)
        except OSError:
            raise LocalError("storage_unavailable") from None
        if not current["audio"]:
            raise LocalError("cancelled")
        learn = learn and current["learning"]
        return learn

    def stream(client, block, *, pace=False):
        for i in range(0, len(block), capture.PACKET):
            check_consent()
            client.send(block[i:i+capture.PACKET])
            if pace and i+capture.PACKET < len(block):
                time.sleep(.04)

    try:
        ws, key = credentials(cfg)
        import numpy  # noqa: F401
        check_consent()
        if source == "file":
            pcm = capture.read_wav(args.path)
            problems = acoustics.quality(pcm)
            if problems:
                return failed(turn, source, problems[0])
            with QwenSession(ws, key) as client:
                stream(client, pcm, pace=True)
                sent = time.monotonic()
                check_consent()
                result = client.finish()
        else:
            import sounddevice  # noqa: F401
            with mic_lock(home), QwenSession(ws, key) as client:
                check_consent()
                pcm, device = capture.record(lambda block: stream(client, block))
                sent = time.monotonic()
                problems = acoustics.quality(pcm)
                if problems:
                    return failed(turn, source, problems[0])
                check_consent()
                result = client.finish()
        check_consent()
        if result["status"] == "failed":
            return failed(turn, source, *result["reasons"])
        acoustic = acoustics.measure(pcm, result["text"])
        del pcm
        check_consent()
        ev = evidence(turn, source, acoustic=acoustic, **result)
        if source == "mic" and args.practice:
            # Calibration checks never consume or update the user profile.
            out = dict(evidence=ev, preferences=[], decision=None, tracked=False,
                       practice=True, warnings=[])
        else:
            out = attach(ev, home, project, args.context, learn, device, check=check_consent)
        end = time.monotonic()
        out["timing_ms"] = {"total": round(1000*(end-started)),
                            "after_capture": round(1000*(end-sent))}
        return out
    except (QwenError, capture.CaptureError, LocalError) as e:
        return failed(turn, source, e.code)
    except (ImportError, OSError):
        return dict(failed(turn, source, "service_error"), error="check_audio_environment")
    except KeyboardInterrupt:
        return failed(turn, source, "cancelled")


def demo():
    # All cues and measurements below are authored examples. No user state accessed.
    with tempfile.TemporaryDirectory() as name:
        home = Path(name)
        t = new_turn()
        first = evidence(t, "mic", text="你就这么改啊",
                         cue=dict(stance="questioning", contour="rise", emphasis="就"),
                         acoustic=dict(duration_ms=2100, pace_cps=2.86, pitch_hz=162,
                                       energy_dbfs=-24, pause_ratio=.08))
        at_start = attach(first, home, home, "review", True, "example")
        typed = "这就算改完了？"
        before = attach(evidence(new_turn(), "text", text=typed), home, home, "review", False)
        with Store(home, home) as db:
            pref = db.remember(t, "评审时反问是否改完", "explain", "scope",
                               origin="confirmed_correction")
        after = attach(evidence(new_turn(), "text", text=typed), home, home, "review", False)
        return dict(simulated=True, real_audio=False, saved=False,
                    first=at_start, correction="以后我这样反问，先列已改和遗漏项。",
                    confirmed_preference=pref, before=before, after=after)


def unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate field")
    return obj


def dispatch(args):
    cmd = args.command
    if cmd == "demo":
        return demo()
    home = data_dir()
    project = root(args.project)
    cfg = settings(home)
    if cmd == "doctor":
        return doctor(home, cfg)
    if cmd == "settings":
        if args.name:
            if not args.choice:
                raise LocalError("invalid_input")
            cfg = configure(home, **{args.name: args.choice == "on"})
        return {k:cfg[k] for k in ("audio","learning")}
    if cmd in ("listen", "file"):
        return voice(args, cfg, home, project)
    if cmd == "inspect":
        pcm = capture.read_wav(args.path)
        problems = acoustics.quality(pcm)
        return dict(source="wav", uploaded=False, quality=problems,
                    acoustic=acoustics.measure(pcm, "") if not problems else None)
    if cmd == "text":
        data = sys.stdin.read(2049) if args.message is None else args.message
        if len(data) > 2048 or not data.strip():
            raise LocalError("invalid_input")
        return attach(evidence(new_turn(), "text", text=data), home, project,
                      args.context, cfg["learning"], check=lambda: settings(home)["learning"])
    if cmd == "remember" and not cfg["learning"]:
        raise LocalError("learning_disabled")
    with Store(home, project) as db:
        if cmd == "profile":
            return dict(db.profile(), learning=cfg["learning"])
        if cmd == "memory":
            return {"preferences":db.list_preferences()}
        if cmd == "reset":
            counts = db.reset(confirm=args.confirm_all)
            return dict(counts=counts, cleared=args.confirm_all, scope="all_projects",
                        credentials_and_settings_unchanged=True)
        if not args.confirmed:
            raise LocalError("confirmation_required")
        if cmd == "forget":
            return {"deleted":db.forget(args.preference_id)}
        if cmd == "remember":
            data = sys.stdin.read(4097)
            if len(data) > 4096:
                raise LocalError("invalid_input")
            try:
                rule = json.loads(data, object_pairs_hook=unique_fields)
                if not isinstance(rule, dict) or set(rule) != {"trigger","action","focus"}:
                    raise ValueError
                if not all(isinstance(v,str) for v in rule.values()):
                    raise ValueError
            except (ValueError, RecursionError):
                raise LocalError("invalid_input") from None
            if not settings(home)["learning"]:
                raise LocalError("learning_disabled")
            turn = args.turn_id or new_turn()
            if args.new_rule:
                db.track(turn, args.context)
            pref = db.remember(turn, **rule, scope=args.scope,
                               origin="explicit_preference" if args.new_rule else "confirmed_correction")
            return {"saved":True,"preference":pref}
    raise LocalError("invalid_input")


def parser():
    p = argparse.ArgumentParser(description="HearMore • Chinese voice and personal feedback",allow_abbrev=False)
    p.add_argument("--project", type=Path, default=Path.cwd())
    commands = p.add_subparsers(dest="command",required=True)
    def add(name):
        return commands.add_parser(name,allow_abbrev=False)
    for name in ("demo","doctor","profile","memory"):
        add(name)
    for name in ("listen","file","inspect","text","remember","settings","forget","reset"):
        sub = add(name)
        if name in ("listen","file","text","remember"):
            sub.add_argument("--context",choices=CONTEXT,default="review")
        if name in ("listen","file"):
            sub.add_argument("--send-to-qwen",action="store_true")
        if name == "listen":
            sub.add_argument("--practice", action="store_true", help="No tracking or task decision")
        if name in ("inspect","file"):
            sub.add_argument("path")
        if name == "text":
            sub.add_argument("message",nargs="?",help="Prefer UTF-8 standard input")
        if name == "settings":
            sub.add_argument("name",nargs="?",choices=("learning","audio"))
            sub.add_argument("choice",nargs="?",choices=("on","off"))
        if name in ("forget","remember"):
            sub.add_argument("--confirmed",action="store_true")
        if name == "forget":
            sub.add_argument("preference_id")
        if name == "remember":
            group = sub.add_mutually_exclusive_group(required=True)
            group.add_argument("--turn-id")
            group.add_argument("--new-rule",action="store_true")
            sub.add_argument("--scope",choices=("project","personal"),default="project")
        if name == "reset":
            sub.add_argument("--confirm-all",action="store_true")
    return p


def main():
    args = parser().parse_args()
    try:
        home = data_dir() if args.command in ("doctor","listen","file","inspect") else None
        if home is not None and home.exists():
            private_dir(home)
            env = home / "venv"
            py = env / "bin" / "python"
            # A failed installation must not shadow a working interpreter.
            if (py.is_file() and not env.is_symlink() and not (env / ".installing").exists()
                    and Path(sys.prefix).resolve() != env.resolve()):
                if os.environ.get("_RB_REEXEC"):
                    raise LocalError("invalid_environment")
                os.environ["_RB_REEXEC"] = "1"
                os.execv(str(py),[str(py),"-I","-B",str(HERE/"rb.py"),*sys.argv[1:]])
        result = dispatch(args)
        encoded = json.dumps(result,ensure_ascii=False,allow_nan=False,separators=(",",":"))
        print(encoded)
        return int(bool(result.get("error") or result.get("evidence",{}).get("status")=="failed"))
    except (LocalError, StoreError, capture.CaptureError) as exc:
        code = exc.code
    except (PermissionError, OSError):
        code = "storage_unavailable"
    except ImportError:
        code = "dependency_missing"
    except KeyboardInterrupt:
        code = "cancelled"
    except Exception:
        code = "internal_error"
    print(json.dumps({"error":code}))
    return 1


if __name__ == "__main__":
    sys.exit(main())
