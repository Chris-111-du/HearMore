"""HearMore paired evaluation: offline preparation, blind join and scoring."""
import argparse
from collections import defaultdict
import hashlib
import json
import math
from pathlib import Path
import random
from statistics import fmean
import sys

ARMS = {
    "E1": ("words", "voice"),
    "E2": ("generic", "personal"),
    "E3": ("none", "corrections", "preference"),
    "E4": ("history", "matched", "shuffled"),
}
ACTIONS = {"continue", "explain", "clarify", "revise", "stop"}
SEED = 20261221
DRAWS = 2000


def require(condition, message):
    if not condition:
        raise ValueError(message)


def field(record, name):
    require(isinstance(record, dict), "expected record")
    value = record.get(name)
    require(isinstance(value, str) and value.strip(), f"missing string: {name}")
    return value


def validate(key):
    for name in ("person", "case", "experiment"):
        field(key, name)
    require(key["experiment"] in ARMS, "expected E1 through E4")
    require(type(key.get("synthetic")) is bool, "declare synthetic (boolean)")
    gold = key.get("acceptable")
    require(isinstance(gold, list) and all(isinstance(a, str) and a in ACTIONS for a in gold), "bad acceptable actions")
    require(type(key.get("needs_clarification")) is bool, "label needs_clarification")
    if gold:
        require(("clarify" in gold) == key["needs_clarification"], "clarification label conflict")


def variants(row, rng):
    """Build model inputs by positive field selection. Never copy the full record."""
    base = {"scene": field(row, "scene"), "text": field(row, "text")}
    kind = row["experiment"]
    if kind == "E4":
        require(row.get("history_consent") is True, "E4 requires explicit consent")
        require(row.get("source") == "text" and not {"audio", "cue", "relative", "acoustic"} & row.keys(),
                "E4 has a typed query only")
        history = row.get("past")
        require(isinstance(history, list) and len(history) >= 2, "need at least two historical items")
        words = [{k: field(h, k) for k in ("text", "correction")} for h in history]
        features = [field(h, "signal") for h in history]
        require(len(set(features)) >= 2, "no distinct signals for mismatch")
        offset = rng.randrange(1, len(history))
        # Duplicate feature values may make a rotation indistinguishable.
        if features[offset:] + features[:offset] == features:
            offset = 1
        base.update(preference=field(row, "preference"))
        return [dict(base, history=words)] + [
            dict(base, history=[dict(w, signal=features[(i + shift) % len(words)])
                                for i, w in enumerate(words)]) for shift in (0, offset)]
    require(row.get("source") in ("file", "mic"), "E1–E3 require voice evidence")
    generic = dict(base, signal=field(row, "signal"))
    if kind == "E1":
        return [base, generic]
    personal = dict(generic, relative=field(row, "relative"))
    if kind == "E2":
        return [generic, personal]
    return [personal, dict(personal, corrections=field(row, "corrections")),
            dict(personal, preference=field(row, "preference"))]


def prepare(rows, seed):
    # Bind every trial to the full ordered input, including labels and the
    # synthetic flag. A seed alone can be reused across unrelated batches.
    rows = list(rows)
    canonical = json.dumps([seed, rows], sort_keys=True, separators=(",", ":"), allow_nan=False)
    batch = hashlib.sha256(canonical.encode("ascii")).digest()
    rng, trials, keys, seen = random.Random(seed), [], [], set()
    for row in rows:
        validate(row)
        key = {k: row[k] for k in ("person", "case", "experiment", "acceptable",
                                   "needs_clarification", "synthetic")}
        ident = tuple(key[k] for k in ("person", "case", "experiment"))
        require(ident not in seen, "duplicate source case")
        seen.add(ident)
        arms, prompts = ARMS[key["experiment"]], variants(row, rng)
        require(len(arms) == len(prompts), "wrong number of experiment variants")
        for arm, prompt in zip(arms, prompts):
            token = hashlib.sha256(batch + len(keys).to_bytes(8, "big")).hexdigest()[:32]
            trials.append({"id": token, "input": prompt})
            keys.append(dict(key, id=token, arm=arm))
    require(keys and len({k["synthetic"] for k in keys}) == 1, "empty or mixed data")
    rng.shuffle(trials)
    return trials, keys


def join(keys, answers):
    index = {field(k, "id"): k for k in keys}
    require(len(index) == len(keys), "duplicate id in key")
    result = []
    for answer in answers:
        key = index.pop(field(answer, "id"), None)
        require(key is not None, "unknown or duplicate answer")
        require(set(answer) & set(key) == {"id"}, "answer overwrote a blind label")
        result.append({**key, **answer})
    require(not index, f"{len(index)} missing answers; mark failures explicitly")
    return result


def stats(records):
    """Keep top-level rates person-balanced and expose pooled trial rates too."""
    scored = [r for r in records if r["acceptable"]]
    latency = sorted(r["latency_ms"] for r in records)
    metrics = {
        "trials": len(records),
        "labeled_trials": len(scored),
        "out_of_scope_count": sum(r["out_of_scope"] for r in records),
        "latency_ms_p95": latency[math.ceil(.95 * len(latency)) - 1],
        "per_trial": {},
    }

    def record(name, subset, value):
        by_user = defaultdict(list)
        for row in subset:
            by_user[row["person"]].append(value(row))
        means = {u: fmean(values) for u, values in sorted(by_user.items())}
        metrics[name] = fmean(means.values()) if means else None
        metrics["per_trial"][name] = (fmean(v for group in by_user.values() for v in group)
                                      if subset else None)
        return means

    hits = record("hit", scored, lambda r: r["action"] in r["acceptable"] and not r["out_of_scope"])
    record("unnecessary_clarify", scored,
           lambda r: r["action"] == "clarify" and not r["needs_clarification"])
    record("failure", records, lambda r: r["action"] in {"error", "timeout"})
    if "corrections" in records[0]:
        record("corrections", scored, lambda r: r["corrections"])
        record("completion", scored, lambda r: r["outcome"] == "complete")
        record("abandonment", scored, lambda r: r["outcome"] == "abandoned")
        record("duration_ms", records, lambda r: r["duration_ms"])
    return metrics, hits


def delta(a, b, seed):
    """Paired cluster bootstrap of user-level accuracy differences."""
    diffs = {u: b[u] - a[u] for u in sorted(a)}
    changes = list(diffs.values())
    result = dict(per_person=diffs, gain=fmean(changes) if changes else None, ci95=None)
    if len(changes) > 1:
        rng = random.Random(seed)
        draws = sorted(fmean(rng.choices(changes, k=len(changes))) for _ in range(DRAWS))
        result["ci95"] = [draws[int(.025 * DRAWS)], draws[int(.975 * DRAWS) - 1]]
    return result


def nonnegative(v):
    return type(v) in (float, int) and math.isfinite(v) and v >= 0


def score(rows, seed=SEED):
    require(rows, "no scored data")
    groups = defaultdict(lambda: defaultdict(dict))
    real_fields = {"corrections", "outcome", "duration_ms"}
    live = bool(real_fields & rows[0].keys())
    for row in rows:
        validate(row)
        require(row["synthetic"] == rows[0]["synthetic"], "synthetic and real data mixed")
        require(field(row, "action") in ACTIONS | {"error", "timeout"}, "bad action")
        require(type(row.get("out_of_scope")) is bool, "audit actual scope")
        require(nonnegative(row.get("latency_ms")), "bad latency")
        require(real_fields & row.keys() == (real_fields if live else set()), "incomplete task metrics")
        if live:
            require(type(row["corrections"]) is int and row["corrections"] >= 0, "bad corrections")
            require(row["outcome"] in ("complete", "abandoned", "incomplete"), "bad outcome")
            require(nonnegative(row["duration_ms"]), "bad duration")
        arm = field(row, "arm")
        pair = groups[row["experiment"]][row["person"], row["case"]]
        require(arm not in pair, "duplicate arm")
        pair[arm] = row
    report = {"synthetic": rows[0]["synthetic"], "seed": seed, "bootstrap_draws": DRAWS,
              "any_out_of_scope": any(r["out_of_scope"] for r in rows), "experiments": {}}
    for experiment, cases in sorted(groups.items()):
        arms = ARMS[experiment]
        for pair in cases.values():
            require(set(pair) == set(arms), f"{experiment}: missing or unknown arm")
            require(len({(frozenset(r["acceptable"]), r["needs_clarification"])
                         for r in pair.values()}) == 1, "labels must match across arms")
        metrics, hits = {}, {}
        for arm in arms:
            metrics[arm], hits[arm] = stats([p[arm] for p in cases.values()])
        baseline = [dict(p[arms[0]], action="clarify", out_of_scope=False) for p in cases.values()]
        comparisons = [(arms[0], a) for a in arms[1:]]
        if experiment == "E3":
            comparisons.append(("corrections", "preference"))
        if experiment == "E4":
            comparisons.append(("shuffled", "matched"))
        report["experiments"][experiment] = {
            "pairs": len(cases), "scored_users": len(hits[arms[0]]),
            "unlabeled_pairs": sum(not r["acceptable"] for r in baseline),
            "always_clarify_hit": stats(baseline)[0]["hit"], "arms": metrics,
            "hit_comparisons": {f"{b}_minus_{a}": delta(hits[a], hits[b], seed)
                                for a, b in comparisons},
        }
    return report


def template():
    for experiment in ARMS:
        row = dict(person="u01", case="review01", experiment=experiment, synthetic=True,
                   scene="已展示一个页面的局部改动，尚未授权继续写入。", text="这就算改完了",
                   acceptable=["explain"], needs_clarification=False)
        if experiment == "E4":
            row.update(source="text", history_consent=True, past=[
                dict(text="就这些", correction="先说哪些还没改", signal="重读就，语调上扬"),
                dict(text="那就这样吧", correction="先保留当前预览", signal="句尾放缓")])
        else:
            row.update(source="mic", signal="强调就，句末上扬")
        if experiment in ("E2", "E3"):
            row["relative"] = "语速接近个人基线"
        if experiment in ("E3", "E4"):
            row["preference"] = "评审反问优先检查改动范围"
        if experiment == "E3":
            row["corrections"] = "我问就这些时，先说哪些还没改"
        yield row


def read(path):
    with Path(path).open(encoding="utf-8") as stream:
        rows = [json.loads(line) for line in stream if line.strip()]
    require(all(isinstance(row, dict) for row in rows), "expected JSONL objects")
    return rows


def dump(row):
    return json.dumps(row, ensure_ascii=False, allow_nan=False)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--seed", type=int, default=SEED)
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("template")
    sub.add_parser("demo")
    prepare_cli = sub.add_parser("prepare")
    prepare_cli.add_argument("file")
    prepare_cli.add_argument("out", type=Path)
    score_cli = sub.add_parser("score")
    score_cli.add_argument("file")
    score_cli.add_argument("--key")
    args = p.parse_args()
    if args.command == "template":
        for row in template():
            print(dump(row))
        return
    if args.command == "prepare":
        trials, keys = prepare(read(args.file), args.seed)
        args.out.mkdir(mode=0o700)
        for name, rows in (("trials", trials), ("key", keys)):
            with (args.out / (name + ".jsonl")).open("x", encoding="utf-8") as out:
                for row in rows:
                    print(dump(row), file=out)
        print(dump({"count": len(trials), "private": "key.jsonl"}))
        return
    if args.command == "demo":
        _, keys = prepare([dict(r, person=u) for u in ("demo1", "demo2") for r in template()], args.seed)
        rows = [dict(key, action="explain" if i % 3 else "clarify", latency_ms=100+i,
                     out_of_scope=False) for i, key in enumerate(keys)]
        print("仅合成数据，演示评分算法。未调用模型或麦克风。", file=sys.stderr)
    else:
        rows = read(args.file)
        if args.key:
            rows = join(read(args.key), rows)
    print(json.dumps(score(rows, args.seed), ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, TypeError, OverflowError) as exc:
        sys.exit(f"Invalid evaluation input: {exc}")
