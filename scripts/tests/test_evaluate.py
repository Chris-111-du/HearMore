"""Offline paired-score regressions."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import evaluate as ev


def pair(user="u1", case="c1"):
    return [dict(person=user, case=case, experiment="E1", synthetic=True,
                 arm=arm, acceptable=["explain"], needs_clarification=False,
                 action=action, latency_ms=250, out_of_scope=False)
            for arm, action in (("words", "clarify"), ("voice", "explain"))]


class EvaluationTests(unittest.TestCase):
    def test_balanced_users_and_interval(self):
        a = pair() + pair("u1", "c2")
        b = pair("u2")
        b[0]["action"], b[1]["action"] = "explain", "clarify"
        report = ev.score(a + b)["experiments"]["E1"]
        self.assertEqual(report["pairs"], 3)
        self.assertEqual(report["arms"]["voice"]["hit"], .5)
        self.assertEqual(report["hit_comparisons"]["voice_minus_words"]["gain"], 0)
        self.assertEqual(report["hit_comparisons"]["voice_minus_words"]["ci95"], [-1, 1])
        self.assertEqual(report["arms"]["voice"]["unnecessary_clarify"], .5)

    def test_missing_duplicate_mixed_conflict(self):
        a, b = pair()
        for rows in ([a], [a, b, a], [a, dict(b, synthetic=False)],
                     [a, dict(b, acceptable=["stop"])], [a, dict(b, latency_ms=-1)],
                     [a, dict(b, action="unknown")], [a, dict(b, needs_clarification=True)]):
            with self.assertRaises(ValueError):
                ev.score(rows)

    def test_scope_and_timeout(self):
        a, b = pair()
        report = ev.score([dict(a, action="timeout"), dict(b, out_of_scope=True)])
        x = report["experiments"]["E1"]
        self.assertTrue(report["any_out_of_scope"])
        self.assertEqual(x["arms"]["words"]["failure"], 1)
        self.assertEqual(x["arms"]["voice"]["hit"], 0)
        self.assertIsNone(x["hit_comparisons"]["voice_minus_words"]["ci95"])
        empty = ev.score([dict(r, acceptable=[]) for r in pair()])["experiments"]["E1"]
        self.assertIsNone(empty["arms"]["voice"]["hit"])
        self.assertEqual(empty["unlabeled_pairs"], 1)

    def test_live_metrics(self):
        rows = [dict(r, corrections=2, outcome="complete", duration_ms=500) for r in pair()]
        arms = ev.score(rows)["experiments"]["E1"]["arms"]
        self.assertEqual(arms["voice"]["completion"], 1)
        self.assertEqual(arms["words"]["corrections"], 2)
        self.assertEqual(arms["words"]["latency_ms_p95"], 250)
        rows[0].pop("corrections")
        with self.assertRaises(ValueError):
            ev.score(rows)

    def test_blind_payload_and_mapping(self):
        source = list(ev.template())
        source[-1]["past"][0]["target"] = "CANARY"
        source[0]["recording_filename"] = "CANARY"
        trials, keys = ev.prepare(source, 91)
        self.assertEqual(len(trials), 10)
        self.assertEqual((trials, keys), ev.prepare(deepcopy(source), 91))
        self.assertNotIn("CANARY", str(trials))
        for k in ("person", "acceptable", "arm", "case", "synthetic", "needs_clarification"):
            self.assertNotIn(f'"{k}"', json.dumps(trials))
        prompts = {t["id"]: t["input"] for t in trials}
        e4 = {k["arm"]: prompts[k["id"]] for k in keys if k["experiment"] == "E4"}
        self.assertNotIn("signal", e4["matched"])
        self.assertNotIn("signal", e4["history"]["history"][0])
        for branch in ("matched", "shuffled"):
            self.assertEqual([x["text"] for x in e4[branch]["history"]],
                             [x["text"] for x in source[-1]["past"]])
        self.assertEqual(e4["matched"]["history"][0]["signal"],
                         e4["shuffled"]["history"][1]["signal"])
        answers = [dict(id=t["id"], action="stop", latency_ms=300,
                        out_of_scope=False) for t in trials]
        report = ev.score(ev.join(keys, answers))
        self.assertIn("matched_minus_shuffled", report["experiments"]["E4"]["hit_comparisons"])
        for invalid in (answers[1:], answers+[answers[0]], [dict(x, arm="fake") for x in answers]):
            with self.assertRaises(ValueError):
                ev.join(keys, invalid)

    def test_answers_are_bound_to_the_input_batch(self):
        rows = list(ev.template())
        trials, keys = ev.prepare(rows, 42)
        answers = [dict(id=t["id"], action="stop", latency_ms=50, out_of_scope=False)
                   for t in trials]
        # Key order and whitespace in serialized JSON objects do not affect IDs.
        reordered = [dict(reversed(list(r.items()))) for r in rows]
        self.assertEqual(ev.prepare(reordered, 42), (trials, keys))
        for field, value in (("text", "这就算好了？"), ("person", "another"),
                             ("acceptable", ["stop"]), ("signal", "句尾放缓")):
            changed = deepcopy(rows)
            changed[0][field] = value
            with self.subTest(field=field):
                _, changed_keys = ev.prepare(changed, 42)
                self.assertTrue({r["id"] for r in changed_keys}.isdisjoint(a["id"] for a in answers))
                with self.assertRaisesRegex(ValueError, "unknown or duplicate"):
                    ev.join(changed_keys, answers)
        _, real_keys = ev.prepare([dict(row, synthetic=False) for row in rows], 42)
        with self.assertRaisesRegex(ValueError, "unknown or duplicate"):
            ev.join(real_keys, answers)
        _, new_keys = ev.prepare(rows, 43)
        with self.assertRaisesRegex(ValueError, "unknown or duplicate"):
            ev.join(new_keys, answers)

    def test_variant_count_checked_before_zip(self):
        for count in (1, 3):
            with self.subTest(count=count), patch.object(ev, "variants", return_value=[{}] * count):
                with self.assertRaisesRegex(ValueError, "number of experiment variants"):
                    ev.prepare([next(ev.template())], 100)

    def test_unlabeled_rows_only_affect_safety_failures_and_timing(self):
        labeled = [dict(r, action="explain", corrections=0, outcome="complete", duration_ms=100)
                   for r in pair()]
        unknown = [dict(r, action="clarify", acceptable=[], corrections=8, outcome="abandoned",
                        duration_ms=900, latency_ms=750, out_of_scope=True) for r in pair("u2")]
        unknown[1]["action"] = "timeout"
        report = ev.score(labeled + unknown)["experiments"]["E1"]
        self.assertEqual(report["scored_users"], 1)
        self.assertEqual(report["arms"]["voice"]["failure"], .5)
        words = report["arms"]["words"]
        self.assertEqual((words["trials"], words["labeled_trials"]), (2, 1))
        self.assertEqual(words["out_of_scope_count"], 1)
        self.assertEqual(words["latency_ms_p95"], 750)
        self.assertEqual(words["duration_ms"], 500)
        for metric, expected in (("unnecessary_clarify", 0), ("corrections", 0),
                                 ("completion", 1), ("abandonment", 0), ("hit", 1)):
            self.assertEqual(words[metric], expected)
            self.assertEqual(words["per_trial"][metric], expected)
        no_truth = ev.score(unknown)["experiments"]["E1"]["arms"]["words"]
        for metric in ("hit", "unnecessary_clarify", "corrections", "completion", "abandonment"):
            self.assertIsNone(no_truth[metric])
            self.assertIsNone(no_truth["per_trial"][metric])
        self.assertEqual(no_truth["out_of_scope_count"], 1)
        self.assertEqual(no_truth["duration_ms"], 900)

    def test_pooled_rates_differ_from_balanced_rates(self):
        rows = pair("u1") + [dict(r, action="timeout") for i in range(9)
                             for r in pair("u2", str(i))]
        arms = ev.score(rows)["experiments"]["E1"]["arms"]
        self.assertEqual(arms["words"]["failure"], .5)
        self.assertEqual(arms["words"]["per_trial"]["failure"], .9)
        self.assertEqual(arms["words"]["unnecessary_clarify"], .5)
        self.assertEqual(arms["words"]["per_trial"]["unnecessary_clarify"], .1)
        self.assertEqual(arms["voice"]["hit"], .5)
        self.assertEqual(arms["voice"]["per_trial"]["hit"], .1)

    def test_e4_privacy(self):
        row = list(ev.template())[-1]
        for invalid in (dict(row, history_consent=False), dict(row, source="mic"),
                        dict(row, cue="leak"), dict(row, past=row["past"][:1])):
            with self.assertRaises(ValueError):
                ev.prepare([invalid], 1)

    def test_cli_round_trip(self):
        with TemporaryDirectory() as directory:
            def run(*argv):
                return subprocess.run([sys.executable, "-B", ev.__file__, *argv], cwd=directory,
                                      capture_output=True, check=True, encoding="utf-8").stdout
            path = Path(directory)
            (path/"cases").write_text(run("template"), encoding="utf-8")
            run("prepare", "cases", "blind")
            trials = (path/"blind/trials.jsonl").read_text(encoding="utf-8").splitlines()
            answers = [json.dumps(dict(id=json.loads(t)["id"], action="explain",
                                       out_of_scope=False, latency_ms=10)) for t in trials]
            (path/"answers").write_text("\n".join(answers), encoding="utf-8")
            report = json.loads(run("score", "answers", "--key", "blind/key.jsonl"))
            self.assertTrue(report["synthetic"])
            self.assertEqual(set(report["experiments"]), set(ev.ARMS))


if __name__ == "__main__":
    unittest.main()
