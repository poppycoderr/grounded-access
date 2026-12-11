"""Compares two runs of the same cases: `ga-eval compare <before> <after>`.

A report compares strategies inside one run. A change to indexing or ranking has to be judged across two runs instead: the same strategy on
the same cases, before and after. The difference is paired per case, so a hard case counts against both runs alike.
"""

import json
from pathlib import Path

from ga_eval import provenance, stats
from ga_eval.runner import COMPARED_BY_VERSION


class IncomparableRunsError(RuntimeError):
    """The two runs cannot be compared case by case: different datasets or labels, different cases, a different k or metric definition, or a
    run that failed its gates."""


# Fields a run records so that a comparison can check it was measured against the same labels with the same metrics. Runs made before they
# were recorded are compared, and the comparison says which fields were missing instead of assuming their values.
PROVENANCE = ["dataset_digest", "metrics_version"]

LISTED = 10


def load(run_dir: Path) -> tuple[dict, list[dict]]:
    return json.loads((run_dir / "run.json").read_text()), [json.loads(line) for line in (run_dir / "cases.jsonl").read_text().splitlines()]


def compare(
    before_dir: Path,
    after_dir: Path,
    split: str,
    allow_subset: bool = False,
    primary: tuple[str, str] | None = None,
    margin: float | None = None,
    guard: tuple[str, str, float] | None = None,
) -> dict:
    """What may differ between the two runs is what the experiment changes: the index, the chunker, the models, the retrieval plans. What
    must not differ is checked here: dataset and labels, k, metric definition, the set of cases, and that neither run failed its gates."""
    before_run, before = load(before_dir)
    after_run, after = load(after_dir)
    for name, run in (("before", before_run), ("after", after_run)):
        _require_valid(name, run)
    _require_same(before_run, after_run)
    compared = COMPARED_BY_VERSION[before_run.get("metrics_version", "1")]
    strategies = [s for s in before_run["strategies"] if s in after_run["strategies"]]
    # Only cases whose labels were checked in both runs are compared (ADR-0015); a review recorded between the runs does not make them differ.
    unreviewed = {r["case"] for r in [*before, *after] if not r.get("reviewed", True)}
    first_all = _index("before", before, split, strategies, unreviewed)
    second_all = _index("after", after, split, strategies, unreviewed)
    rows = []
    subset: dict[str, dict] = {}
    for strategy in strategies:
        first_cases, second_cases = set(first_all[strategy]), set(second_all[strategy])
        if first_cases != second_cases:
            missing = {"missing_before": sorted(second_cases - first_cases), "missing_after": sorted(first_cases - second_cases)}
            if not allow_subset:
                raise IncomparableRunsError(
                    f"{strategy}: the runs do not cover the same {split} cases ("
                    + "; ".join(f"{side.replace('_', ' from ')}: {_listing(cases)}" for side, cases in missing.items() if cases)
                    + "); pass --allow-subset to compare the shared cases and mark the result as a subset"
                )
            subset[strategy] = missing
        first = {c: r for c, r in first_all[strategy].items() if "recall@10" in r}
        second = {c: r for c, r in second_all[strategy].items() if "recall@10" in r}
        shared = sorted(first.keys() & second.keys())
        for case in shared:
            for metric in compared:
                if metric not in first[case] or metric not in second[case]:
                    raise IncomparableRunsError(f"{strategy} · {case}: {metric} is missing from a run")
        row: dict = {"strategy": strategy, "cases": len(shared)}
        for metric in compared:
            difference = stats.paired([first[c][metric] for c in shared], [second[c][metric] for c in shared])
            row[metric] = {
                "before": sum(first[c][metric] for c in shared) / len(shared) if shared else 0.0,
                "after": sum(second[c][metric] for c in shared) / len(shared) if shared else 0.0,
                "difference": {"mean": difference.mean, "low": difference.low, "high": difference.high},
                "verdict": stats.verdict(difference),
            }
        row["changed_cases"] = sorted(c for c in shared if first[c]["mrr@10"] != second[c]["mrr@10"])
        rows.append(row)
    if not any(row["cases"] for row in rows):
        raise IncomparableRunsError(f"the runs share no answerable {split} cases")
    if (margin is not None or guard) and not primary:
        raise IncomparableRunsError("a margin or a guard needs a declared primary comparison")
    declared = {}
    if primary:
        declared[primary] = ("primary", margin)
    if guard:
        if (guard[0], guard[1]) in declared:
            raise IncomparableRunsError("the guard must be another comparison than the primary one")
        declared[(guard[0], guard[1])] = ("guard", guard[2])
    tests = _tests(before, after, split, rows, compared, unreviewed, declared)
    comparison = {
        "split": split,
        "dataset_version": before_run["dataset_version"],
        "before": _describe(before_dir, before_run),
        "after": _describe(after_dir, after_run),
        "strategies": rows,
        "tests": tests,
    }
    if primary:
        comparison["primary"] = {"strategy": primary[0], "metric": primary[1], "margin": margin}
    if guard:
        comparison["guard"] = {"strategy": guard[0], "metric": guard[1], "margin": guard[2]}
    if subset:
        comparison["subset"] = subset
    if "manifest" in before_run and "manifest" in after_run:
        comparison["differences"] = provenance.differences(before_run["manifest"], after_run["manifest"])
        comparison["latency"] = _latency(before_run, after_run, split, strategies)
    return comparison


def _tests(
    before: list[dict],
    after: list[dict],
    split: str,
    rows: list[dict],
    compared: list[str],
    skipped: set[str],
    declared: dict[tuple[str, str], tuple[str, float | None]],
) -> list[dict]:
    """The verdict of every row and metric (ADR-0016). The comparisons declared before the runs keep their unadjusted 95% interval: the
    primary one is judged against zero, or against its margin when the change claims only to do no harm, and a guard against its margin.
    Every other comparison is exploratory and judged by a p-value Holm-adjusted across all of them."""
    for (strategy, metric), (role, _) in declared.items():
        if not any(row["strategy"] == strategy for row in rows):
            raise IncomparableRunsError(f"the {role} strategy {strategy} is not in both runs")
        if metric not in compared:
            raise IncomparableRunsError(f"the {role} metric {metric} is not one of {', '.join(compared)}")
    first = _index("before", before, split, [row["strategy"] for row in rows], skipped)
    second = _index("after", after, split, [row["strategy"] for row in rows], skipped)
    tests = []
    for row in rows:
        shared = sorted(c for c in first[row["strategy"]].keys() & second[row["strategy"]].keys() if "recall@10" in first[row["strategy"]][c])
        for metric in compared:
            differences = [second[row["strategy"]][c][metric] - first[row["strategy"]][c][metric] for c in shared]
            tests.append({"strategy": row["strategy"], "metric": metric, "mean": row[metric]["difference"]["mean"], "p": stats.p_value(differences)})
    family = [t for t in tests if (t["strategy"], t["metric"]) not in declared]
    for test, adjusted in zip(family, stats.holm([t["p"] for t in family]), strict=True):
        test |= {"role": "exploratory", "p_holm": adjusted, "verdict": stats.adjusted_verdict(test["mean"], adjusted)}
    for test in tests:
        if (test["strategy"], test["metric"]) not in declared:
            continue
        role, margin = declared[(test["strategy"], test["metric"])]
        row = next(r for r in rows if r["strategy"] == test["strategy"])
        difference = row[test["metric"]]
        if margin is None:
            verdict = difference["verdict"]
        else:
            verdict = "non-inferior" if difference["difference"]["low"] > -margin else "non-inferiority not shown"
        test |= {"role": role, "margin": margin, "verdict": verdict}
    return tests


def _latency(before: dict, after: dict, split: str, strategies: list[str]) -> dict:
    """Latency depends on the machine more than on the change, so it is compared only when both runs name the same server CPU."""
    cpus = [run["manifest"]["server"]["host"]["cpu"] for run in (before, after)]
    if cpus[0] != cpus[1]:
        return {"compared": False, "reason": f"the runs were served by different CPUs ({cpus[0]} and {cpus[1]})"}
    rows = {}
    for strategy in strategies:
        timings = [run["summary"].get(split, {}).get(strategy, {}).get("latency_ms") for run in (before, after)]
        if all(timings):
            rows[strategy] = {"before": timings[0], "after": timings[1]}
    return {"compared": True, "cpu": cpus[0], "strategies": rows}


def _require_valid(name: str, run: dict) -> None:
    if run.get("status", "complete") != "complete":
        raise IncomparableRunsError(f"the {name} run is {run.get('status')}: {run.get('invalid_reason') or 'no reason recorded'}")
    if run.get("security_violations"):
        raise IncomparableRunsError(f"the {name} run has {run['security_violations']} security violations; its quality numbers are not comparable")
    if run.get("scope_failures"):
        raise IncomparableRunsError(f"the {name} run has {run['scope_failures']} scope failures; its quality numbers are not comparable")


def _require_same(before: dict, after: dict) -> None:
    if before["dataset_version"] != after["dataset_version"]:
        raise IncomparableRunsError(f"the runs use datasets {before['dataset_version']} and {after['dataset_version']}")
    if before.get("k") != after.get("k"):
        raise IncomparableRunsError(f"the runs use k={before.get('k')} and k={after.get('k')}")
    for field, what in (("dataset_digest", "different labels or corpus files"), ("metrics_version", "different metric definitions")):
        if field in before and field in after and before[field] != after[field]:
            raise IncomparableRunsError(f"the runs were scored against {what} ({field} {before[field]} and {after[field]})")


def _index(name: str, records: list[dict], split: str, strategies: list[str], skipped: set[str]) -> dict[str, dict[str, dict]]:
    """The records of one split by strategy and case. A case recorded twice for the same strategy makes the run ambiguous."""
    indexed: dict[str, dict[str, dict]] = {strategy: {} for strategy in strategies}
    for record in records:
        if record["split"] != split or record["strategy"] not in indexed or record["case"] in skipped:
            continue
        cases = indexed[record["strategy"]]
        if record["case"] in cases:
            raise IncomparableRunsError(f"in the {name} run, {record['case']} appears more than once for {record['strategy']}")
        cases[record["case"]] = record
    return indexed


def _listing(cases: list[str]) -> str:
    return ", ".join(cases[:LISTED]) + (f" and {len(cases) - LISTED} more" if len(cases) > LISTED else "")


def _describe(run_dir: Path, run: dict) -> dict:
    return {
        "directory": run_dir.name,
        "git_sha": run["git_sha"],
        "chunker_versions": run.get("chunker_versions", []),
        "plans": {strategy: sorted(hashes) for strategy, hashes in run.get("plans", {}).items()},
        "cpu": run.get("cpu"),
        "security_violations": run.get("security_violations"),
        "legacy": [field for field in PROVENANCE if field not in run],
        "manifest": "manifest" in run,
    }


def render(comparison: dict) -> str:
    before, after = comparison["before"], comparison["after"]
    lines = [
        f"# `{before['directory']}` → `{after['directory']}` — {comparison['split']} split, dataset {comparison['dataset_version']}",
        "",
        f"Before: commit `{before['git_sha']}`, chunker {', '.join(before['chunker_versions'])}. "
        f"After: commit `{after['git_sha']}`, chunker {', '.join(after['chunker_versions'])}. "
        "Each row is one strategy on the same cases in both runs; the difference is after minus before with an unadjusted 95% interval. "
        + (
            _declared_sentence(comparison)
            if comparison.get("primary")
            else "No primary comparison was declared, so nothing in this table decides a change. "
        )
        + "Every other verdict uses bootstrap p-values Holm-adjusted across all of them (ADR-0016).",
        "",
    ]
    for side in ("before", "after"):
        if comparison[side]["legacy"]:
            lines += [
                f"The {side} run does not record {', '.join(comparison[side]['legacy'])}; it was made before runs recorded them, so equality of "
                "those was not checked.",
                "",
            ]
    unmanifested = [side for side in ("before", "after") if not comparison[side]["manifest"]]
    if unmanifested:
        lines += [
            f"The {' and '.join(unmanifested)} run{'s have' if len(unmanifested) == 2 else ' has'} no manifest, so what differs in the server, the "
            "index and the models is not listed and latency is not compared.",
            "",
        ]
    if comparison.get("subset"):
        listed = "; ".join(
            f"`{strategy}`: missing before {_listing(missing['missing_before']) or 'none'}, "
            f"missing after {_listing(missing['missing_after']) or 'none'}"
            for strategy, missing in comparison["subset"].items()
        )
        lines += [f"**This compares a subset of the cases**, those both runs have. Not a full result. {listed}.", ""]
    lines += [
        "| Strategy | Cases | Recall@10 | ΔRecall@10 | MRR@10 | ΔMRR@10 | Cases whose rank changed |",
        "|---|---|---|---|---|---|---|",
    ]
    verdicts = {(t["strategy"], t["metric"]): t for t in comparison.get("tests", [])}
    for row in comparison["strategies"]:
        recall, mrr = row["recall@10"], row["mrr@10"]
        lines.append(
            f"| `{row['strategy']}` | {row['cases']} | {recall['before']:.3f} → {recall['after']:.3f} | "
            f"{_delta(recall, verdicts.get((row['strategy'], 'recall@10')))} | "
            f"{mrr['before']:.3f} → {mrr['after']:.3f} | {_delta(mrr, verdicts.get((row['strategy'], 'mrr@10')))} | {len(row['changed_cases'])} |"
        )
    if "differences" in comparison:
        lines += ["", "## What differs between the runs", ""]
        lines += [f"- `{d['field']}`: `{d['before']}` → `{d['after']}`" for d in comparison["differences"]] or ["Nothing in the manifests."]
        latency = comparison["latency"]
        lines += ["", "## Latency", ""]
        if not latency["compared"]:
            lines.append(f"Not compared: {latency['reason']}.")
        else:
            lines += [
                f"Request latency seen by the evaluation client, both runs served by `{latency['cpu']}`.",
                "",
                "| Strategy | p50 ms | p95 ms |",
                "|---|---|---|",
            ]
            lines += [
                f"| `{name}` | {t['before']['p50']:.0f} → {t['after']['p50']:.0f} | {t['before']['p95']:.0f} → {t['after']['p95']:.0f} |"
                for name, t in latency["strategies"].items()
            ]
    return "\n".join(lines) + "\n"


def _declared_sentence(comparison: dict) -> str:
    primary = comparison["primary"]
    sentence = f"The primary comparison is `{primary['strategy']}` on {primary['metric']}, declared before the runs; "
    if primary.get("margin") is None:
        sentence += "its verdict is whether that interval excludes zero. "
    else:
        sentence += f"the change claims only to do no harm, so its verdict is whether the interval stays above −{primary['margin']:.2f}. "
    guard = comparison.get("guard")
    if guard:
        sentence += f"The guard `{guard['strategy']}` on {guard['metric']} must stay above −{guard['margin']:.2f}. "
    return sentence


def _delta(metric: dict, test: dict | None) -> str:
    d = metric["difference"]
    if test is None:
        return f"{d['mean']:+.3f} [{d['low']:+.2f}, {d['high']:+.2f}] — {metric['verdict']}"
    label = {"primary": "**primary**: ", "guard": "**guard**: "}.get(test["role"]) or f"p_holm {test['p_holm']:.3f}, "
    return f"{d['mean']:+.3f} [{d['low']:+.2f}, {d['high']:+.2f}] — {label}{test['verdict']}"
