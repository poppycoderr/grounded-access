import json
from pathlib import Path

import pytest

from ga_eval import between


def write_run(directory: Path, dataset: str, ranks: dict[str, float]) -> Path:
    directory.mkdir()
    run = {"dataset_version": dataset, "git_sha": "abc1234", "strategies": ["dense-only"], "chunker_versions": ["markdown/2"], "plans": {}}
    (directory / "run.json").write_text(json.dumps(run))
    records = [
        {"case": case, "strategy": "dense-only", "split": "test", "recall@10": 1.0, "mrr@10": mrr, "ndcg@10": mrr} for case, mrr in ranks.items()
    ] + [{"case": "must-abstain", "strategy": "dense-only", "split": "test"}]
    (directory / "cases.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    return directory


def test_the_difference_is_paired_per_case_and_names_the_cases_that_moved(tmp_path):
    before = write_run(tmp_path / "before", "v4", {"a": 0.5, "b": 1.0, "c": 0.25})
    after = write_run(tmp_path / "after", "v4", {"a": 1.0, "b": 1.0, "c": 0.5})

    row = between.compare(before, after, "test")["strategies"][0]

    assert row["cases"] == 3
    assert row["mrr@10"]["before"] == pytest.approx(0.583, abs=0.001)
    assert row["mrr@10"]["difference"]["mean"] == pytest.approx(0.25)
    assert row["changed_cases"] == ["a", "c"]
    assert row["recall@10"]["verdict"] == "no detectable difference"


def test_runs_on_different_datasets_are_not_compared(tmp_path):
    before = write_run(tmp_path / "before", "v3", {"a": 1.0})
    after = write_run(tmp_path / "after", "v4", {"a": 1.0})

    with pytest.raises(between.IncomparableRunsError, match="v3 and v4"):
        between.compare(before, after, "test")


def test_the_rendered_table_shows_before_after_and_the_interval(tmp_path):
    before = write_run(tmp_path / "before", "v4", {"a": 0.5, "b": 0.5})
    after = write_run(tmp_path / "after", "v4", {"a": 1.0, "b": 1.0})

    rendered = between.render(between.compare(before, after, "test"))

    assert "| `dense-only` | 2 | 1.000 → 1.000 |" in rendered
    assert "0.500 → 1.000 | +0.500 [+0.50, +0.50] — p_holm 0.000, better | 2 |" in rendered
    assert "No primary comparison was declared" in rendered


def test_a_declared_primary_comparison_keeps_its_interval_and_the_rest_is_holm_adjusted(tmp_path):
    before = write_run(tmp_path / "before", "v4", {"a": 0.5, "b": 0.5})
    after = write_run(tmp_path / "after", "v4", {"a": 1.0, "b": 1.0})

    comparison = between.compare(before, after, "test", primary=("dense-only", "mrr@10"))

    roles = {t["metric"]: t["role"] for t in comparison["tests"]}
    assert roles == {"recall@10": "exploratory", "mrr@10": "primary", "ndcg@10": "exploratory"}
    assert "| +0.500 [+0.50, +0.50] — **primary**: better |" in between.render(comparison)


def test_a_primary_comparison_must_name_a_compared_strategy_and_metric(tmp_path):
    before = write_run(tmp_path / "before", "v4", {"a": 0.5})
    after = write_run(tmp_path / "after", "v4", {"a": 1.0})

    with pytest.raises(between.IncomparableRunsError, match="primary strategy"):
        between.compare(before, after, "test", primary=("hybrid-rrf", "mrr@10"))
    with pytest.raises(between.IncomparableRunsError, match="primary metric"):
        between.compare(before, after, "test", primary=("dense-only", "recall@5"))


def test_a_change_that_claims_no_harm_is_judged_against_its_margin(tmp_path):
    before = write_run(tmp_path / "before", "v4", {"a": 1.0, "b": 0.5, "c": 1.0})
    after = write_run(tmp_path / "after", "v4", {"a": 1.0, "b": 0.5, "c": 0.98})

    close = between.compare(before, after, "test", primary=("dense-only", "mrr@10"), margin=0.03)
    strict = between.compare(before, after, "test", primary=("dense-only", "mrr@10"), margin=0.001)

    verdicts = {t["metric"]: t["verdict"] for t in close["tests"] if t["role"] == "primary"}
    assert verdicts == {"mrr@10": "non-inferior"}
    assert [t["verdict"] for t in strict["tests"] if t["role"] == "primary"] == ["non-inferiority not shown"]
    assert "stays above −0.03" in between.render(close)


def test_a_guard_is_declared_apart_from_the_primary_comparison_and_left_out_of_holm(tmp_path):
    before = write_run(tmp_path / "before", "v4", {"a": 0.5, "b": 0.5})
    after = write_run(tmp_path / "after", "v4", {"a": 1.0, "b": 1.0})

    comparison = between.compare(before, after, "test", primary=("dense-only", "mrr@10"), guard=("dense-only", "recall@10", 0.03))

    roles = {t["metric"]: (t["role"], t["verdict"]) for t in comparison["tests"]}
    assert roles["recall@10"] == ("guard", "non-inferior")
    assert roles["mrr@10"] == ("primary", "better")
    assert "p_holm" not in next(t for t in comparison["tests"] if t["role"] == "guard")
    assert "| `dense-only` |" in between.render(comparison) and "**guard**: non-inferior" in between.render(comparison)


def test_a_margin_or_guard_without_a_primary_comparison_is_refused(tmp_path):
    before = write_run(tmp_path / "before", "v4", {"a": 0.5})
    after = write_run(tmp_path / "after", "v4", {"a": 1.0})

    with pytest.raises(between.IncomparableRunsError, match="needs a declared primary"):
        between.compare(before, after, "test", margin=0.03)
    with pytest.raises(between.IncomparableRunsError, match="another comparison"):
        between.compare(before, after, "test", primary=("dense-only", "mrr@10"), guard=("dense-only", "mrr@10", 0.03))
