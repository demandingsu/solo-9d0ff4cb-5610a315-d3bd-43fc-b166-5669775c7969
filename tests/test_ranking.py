"""Tests for the partial-order ranking core."""

from __future__ import annotations

import pytest

from ranking import (
    A_FIRST,
    B_FIRST,
    TIE,
    InconsistentRecords,
    Record,
    compute_standings,
    find_conflict,
)


def r(rid, a, b, relation):
    return Record(id=rid, a=a, b=b, relation=relation)


def by_bib(standings):
    return {
        bib: (group.best, group.worst)
        for bib, group in standings.by_bib.items()
    }


def test_no_records_means_everyone_undetermined():
    standings = compute_standings(["1", "2", "3"], [])
    assert by_bib(standings) == {
        "1": (1, 3),
        "2": (1, 3),
        "3": (1, 3),
    }
    assert len(standings.groups) == 3


def test_complete_chain_settles_every_rank():
    standings = compute_standings(
        ["1", "2", "3"],
        [r(1, "1", "2", A_FIRST), r(2, "2", "3", A_FIRST)],
    )
    assert by_bib(standings) == {"1": (1, 1), "2": (2, 2), "3": (3, 3)}


def test_partial_chain_ranges():
    standings = compute_standings(
        ["1", "2", "3", "4"],
        [r(1, "1", "2", A_FIRST), r(2, "3", "4", A_FIRST)],
    )
    assert by_bib(standings) == {
        "1": (1, 3),
        "2": (2, 4),
        "3": (1, 3),
        "4": (2, 4),
    }


def test_tie_shares_rank_and_next_rank_skips():
    standings = compute_standings(
        ["1", "2", "3"],
        [r(1, "1", "2", TIE), r(2, "1", "3", A_FIRST)],
    )
    assert by_bib(standings) == {"1": (1, 1), "2": (1, 1), "3": (3, 3)}
    group = standings.by_bib["1"]
    assert group.members == ("1", "2")


def test_ties_are_transitive():
    standings = compute_standings(
        ["1", "2", "3"],
        [r(1, "1", "2", TIE), r(2, "2", "3", TIE)],
    )
    assert by_bib(standings) == {"1": (1, 1), "2": (1, 1), "3": (1, 1)}


def test_tied_group_rank_skips_by_group_size():
    standings = compute_standings(
        ["1", "2", "3", "4", "5"],
        [
            r(1, "1", "2", TIE),
            r(2, "2", "3", TIE),
            r(3, "4", "5", A_FIRST),
            r(4, "1", "4", A_FIRST),
        ],
    )
    assert by_bib(standings) == {
        "1": (1, 1),
        "2": (1, 1),
        "3": (1, 1),
        "4": (4, 4),
        "5": (5, 5),
    }


def test_tie_inside_chain_is_uncertain():
    # A before B; C and D tied, unknown relative to A/B.
    standings = compute_standings(
        ["A", "B", "C", "D"],
        [r(1, "A", "B", A_FIRST), r(2, "C", "D", TIE)],
    )
    assert by_bib(standings) == {
        "A": (1, 3),
        "B": (2, 4),
        "C": (1, 3),
        "D": (1, 3),
    }


def test_b_first_direction():
    standings = compute_standings(["1", "2"], [r(1, "1", "2", B_FIRST)])
    assert by_bib(standings) == {"1": (2, 2), "2": (1, 1)}


def test_records_may_reference_bibs_outside_roster():
    standings = compute_standings([], [r(1, "1", "2", A_FIRST)])
    assert by_bib(standings) == {"1": (1, 1), "2": (2, 2)}


@pytest.mark.parametrize(
    "new_record, expected_ids",
    [
        (r(9, "1", "2", TIE), [1]),  # direct strict judgment contradicted
        (r(9, "1", "3", TIE), [1, 2]),  # tie would merge a chain
        (r(9, "3", "1", A_FIRST), [1, 2]),  # reverse of transitive order
    ],
)
def test_conflicts_are_detected_with_witness(new_record, expected_ids):
    existing = [r(1, "1", "2", A_FIRST), r(2, "2", "3", A_FIRST)]
    conflict = find_conflict(existing, new_record)
    assert conflict is not None
    assert [step.record.id for step in conflict.steps] == expected_ids


def test_tie_conflict_witness_points_from_earlier_to_later():
    existing = [r(1, "1", "2", A_FIRST), r(2, "2", "3", A_FIRST)]
    conflict = find_conflict(existing, r(9, "1", "3", TIE))
    assert conflict is not None
    assert conflict.start == "1"
    assert conflict.end == "3"
    assert conflict.implied_strict


def test_tie_conflict_through_tie_group():
    existing = [r(1, "1", "2", TIE), r(2, "2", "3", A_FIRST)]
    conflict = find_conflict(existing, r(9, "3", "1", A_FIRST))
    assert conflict is not None
    assert conflict.start == "1"
    assert conflict.end == "3"


def test_conflict_on_already_tied_pair():
    existing = [r(1, "1", "2", TIE)]
    conflict = find_conflict(existing, r(9, "1", "2", A_FIRST))
    assert conflict is not None
    assert conflict.steps[0].is_tie
    assert not conflict.implied_strict


def test_redundant_tie_is_not_conflict():
    existing = [r(1, "1", "2", TIE), r(2, "2", "3", TIE)]
    assert find_conflict(existing, r(9, "1", "3", TIE)) is None


def test_consistent_addition_has_no_conflict():
    existing = [r(1, "1", "2", A_FIRST)]
    assert find_conflict(existing, r(9, "3", "1", A_FIRST)) is None
    assert find_conflict(existing, r(9, "2", "3", A_FIRST)) is None
    assert find_conflict(existing, r(9, "2", "1", B_FIRST)) is None


def test_cyclic_stored_records_raise():
    # Such records cannot be inserted by the app, but be defensive.
    with pytest.raises(InconsistentRecords):
        compute_standings(["1", "2", "3"], [r(1, "1", "2", A_FIRST), r(2, "2", "1", A_FIRST)])


def test_tie_group_with_internal_strict_raises():
    with pytest.raises(InconsistentRecords):
        compute_standings(
            ["1", "2"], [r(1, "1", "2", TIE), r(2, "1", "2", A_FIRST)]
        )


def test_retraction_recomputes():
    records = [r(1, "1", "2", A_FIRST), r(2, "2", "3", A_FIRST)]
    before = compute_standings(["1", "2", "3"], records)
    assert by_bib(before)["3"] == (3, 3)
    after = compute_standings(["1", "2", "3"], [records[0]])
    assert by_bib(after) == {"1": (1, 2), "2": (2, 3), "3": (1, 3)}


def test_mutual_exclusion_range_matches_extension_counting():
    # D is constrained only by B; sanity-check worst rank arithmetic.
    standings = compute_standings(
        ["A", "B", "C", "D"],
        [
            r(1, "A", "B", A_FIRST),
            r(2, "B", "C", A_FIRST),
            r(3, "C", "D", A_FIRST),
        ],
    )
    assert by_bib(standings) == {
        "A": (1, 1),
        "B": (2, 2),
        "C": (3, 3),
        "D": (4, 4),
    }
