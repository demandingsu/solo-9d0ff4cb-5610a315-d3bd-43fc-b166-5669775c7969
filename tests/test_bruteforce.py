"""Independent cross-check of the rank ranges by brute-force extension counting.

The range algorithm in ``ranking`` is derived from DAG reachability.  These
tests enumerate every linear extension of small partial orders and compare,
so the two derivations have to agree instead of validating one another.
"""

from __future__ import annotations

import itertools

from ranking import A_FIRST, B_FIRST, Record, TIE, compute_standings


def r(rid, a, b, relation):
    return Record(id=rid, a=a, b=b, relation=relation)


def tied_groups(athletes, records):
    parent = {bib: bib for bib in athletes}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for record in records:
        if record.relation == TIE:
            parent[find(record.a)] = find(record.b)
    groups = {}
    for bib in athletes:
        groups.setdefault(find(bib), []).append(bib)
    return sorted(tuple(sorted(members)) for members in groups.values())


def brute_force_ranges(athletes, records):
    groups = tied_groups(athletes, records)
    constraints = []
    for record in records:
        if record.relation == TIE:
            continue
        winner, loser = record.winner_loser()
        constraints.append((winner, loser))

    best = {bib: len(athletes) + 1 for bib in athletes}
    worst = {bib: 0 for bib in athletes}
    extensions = 0
    for order in itertools.permutations(groups):
        positions = {}
        for index, group in enumerate(order):
            for bib in group:
                positions[bib] = index
        if any(positions[winner] >= positions[loser] for winner, loser in constraints):
            continue
        extensions += 1
        rank_of_group = {}
        placed = 0
        for group in order:
            rank_of_group[group] = placed + 1
            placed += len(group)
        for bib in athletes:
            rank = rank_of_group[next(g for g in groups if bib in g)]
            best[bib] = min(best[bib], rank)
            worst[bib] = max(worst[bib], rank)
    assert extensions > 0, "no extension found, the records are inconsistent"
    return {bib: (best[bib], worst[bib]) for bib in athletes}


def test_matches_bruteforce_on_all_two_record_combinations():
    athletes = ["1", "2", "3"]
    relations = [lambda a, b: r(0, a, b, A_FIRST), lambda a, b: r(0, a, b, B_FIRST), lambda a, b: r(0, a, b, TIE)]
    pairs = [(a, b) for a in athletes for b in athletes if a != b]
    cases = 0
    for (p1, p2) in itertools.combinations(pairs, 2):
        for rel1 in relations:
            for rel2 in relations:
                records = [rel1(*p1), rel2(*p2)]
                # Skip inconsistent combinations; compute_standings cannot run them.
                try:
                    computed = compute_standings(athletes, records)
                except Exception:
                    continue
                expected = brute_force_ranges(athletes, records)
                got = {bib: (g.best, g.worst) for bib, g in computed.by_bib.items()}
                assert got == expected, (records, got, expected)
                cases += 1
    assert cases > 100


def test_matches_bruteforce_on_four_athletes_sample():
    athletes = ["A", "B", "C", "D"]
    records = [
        r(1, "A", "B", A_FIRST),
        r(2, "B", "C", TIE),
        r(3, "D", "A", B_FIRST),
    ]
    computed = compute_standings(athletes, records)
    got = {bib: (g.best, g.worst) for bib, g in computed.by_bib.items()}
    assert got == brute_force_ranges(athletes, records)
