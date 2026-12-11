from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

from ga_eval import dataset as ds
from ga_eval import review

DATA = Path(__file__).resolve().parents[3] / "data"


@pytest.fixture
def data() -> ds.Dataset:
    return ds.load(DATA)


def test_a_batch_holds_only_unreviewed_answerable_cases_of_its_split(data):
    batch = review.draw(data, "test", 40, seed=1)

    assert len(batch) == len({c.id for c in batch}) == 40
    assert all(c.split == "test" and c.evidence and c.id not in data.reviewed for c in batch)


def test_principals_get_seats_in_proportion_to_their_share_of_the_pool(data):
    pool = Counter(c.principal for c in data.cases if c.split == "test" and c.evidence and c.id not in data.reviewed)
    size = 40

    drawn = Counter(c.principal for c in review.draw(data, "test", size, seed=1))

    for principal, n in pool.items():
        assert abs(drawn[principal] - size * n / sum(pool.values())) < 1


def test_the_same_seed_draws_the_same_batch_and_another_seed_a_different_one(data):
    first = [c.id for c in review.draw(data, "test", 40, seed=7)]

    assert first == [c.id for c in review.draw(data, "test", 40, seed=7)]
    assert first != [c.id for c in review.draw(data, "test", 40, seed=8)]


def test_a_batch_larger_than_the_pool_is_refused(data):
    with pytest.raises(ValueError, match="unreviewed answerable dev cases are left"):
        review.draw(data, "dev", 1000, seed=1)


def test_a_fully_reviewed_split_has_nothing_left_to_draw(data):
    reviewed = replace(data, reviewed=frozenset(c.id for c in data.cases))

    with pytest.raises(ValueError, match="only 0"):
        review.draw(reviewed, "test", 1, seed=1)


def test_the_sheet_shows_each_quote_in_its_context_and_the_checks(data):
    batch = review.draw(data, "test", 3, seed=1)

    text = review.sheet(data, batch, "test", 1)

    assert "seed 1" in text and "ADR-0015" in text
    for case in batch:
        assert f"## `{case.id}`" in text
        assert f"**{case.evidence[0].quote.replace(chr(10), ' ')}**" in text
