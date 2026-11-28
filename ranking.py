"""Partial-order ranking for finish-line judgments.

Judges record pairwise decisions between two bibs:

* ``A_FIRST`` -- bib A crossed the line before bib B
* ``B_FIRST`` -- bib B crossed the line before bib A
* ``TIE``     -- the pair is judged to have crossed together

A tie is a shared finish time, so ties are transitive: tied bibs form groups
that always rank together (competition ranking, 1, 1, 3...).

The judgments form a partial order over those groups.  For every athlete the
possible rank range follows from every total order that extends the partial
order:

* best possible rank  = 1 + athletes that *must* finish before them
* worst possible rank = 1 + athletes that *may* finish before them
  (= total athletes minus themselves and all athletes that must come after)

A rank is settled only when best == worst.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Iterable

TIE = "TIE"
A_FIRST = "A_FIRST"
B_FIRST = "B_FIRST"
RELATIONS = (A_FIRST, TIE, B_FIRST)


class InconsistentRecords(ValueError):
    """Stored judgments contradict each other (should not happen via the app)."""


@dataclass(frozen=True)
class Record:
    id: int
    a: str
    b: str
    relation: str

    def winner_loser(self) -> tuple[str, str] | None:
        if self.relation == A_FIRST:
            return (self.a, self.b)
        if self.relation == B_FIRST:
            return (self.b, self.a)
        return None


@dataclass(frozen=True)
class ConflictStep:
    """One existing judgment traversed in the witness chain."""

    record: Record
    source: str
    target: str
    is_tie: bool


@dataclass(frozen=True)
class Conflict:
    """A rejected judgment plus the existing records that contradict it."""

    new_record: Record
    steps: tuple[ConflictStep, ...]

    @property
    def start(self) -> str:
        return self.steps[0].source if self.steps else self.new_record.a

    @property
    def end(self) -> str:
        return self.steps[-1].target if self.steps else self.new_record.b

    @property
    def implied_strict(self) -> bool:
        return any(not step.is_tie for step in self.steps)


@dataclass(frozen=True)
class RankGroup:
    members: tuple[str, ...]
    best: int
    worst: int

    @property
    def settled(self) -> bool:
        return self.best == self.worst


@dataclass(frozen=True)
class Standings:
    groups: tuple[RankGroup, ...]
    by_bib: dict[str, RankGroup]


class _UnionFind:
    def __init__(self, items: Iterable[str] = ()):
        self.parent: dict[str, str] = {}
        self.size: dict[str, int] = {}
        for item in items:
            self.add(item)

    def add(self, item: str) -> None:
        if item not in self.parent:
            self.parent[item] = item
            self.size[item] = 1

    def find(self, item: str) -> str:
        self.add(item)
        root = item
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[item] != item:
            parent = self.parent[item]
            self.parent[item] = root
            item = parent
        return root

    def union(self, left: str, right: str) -> None:
        left_root, right_root = self.find(left), self.find(right)
        if left_root == right_root:
            return
        if self.size[left_root] < self.size[right_root]:
            left_root, right_root = right_root, left_root
        self.parent[right_root] = left_root
        self.size[left_root] += self.size[right_root]


def _collect_bibs(athletes: Iterable[str], records: Iterable[Record]) -> set[str]:
    bibs = set(athletes)
    for record in records:
        bibs.add(record.a)
        bibs.add(record.b)
    return bibs


def _tie_union(records: Iterable[Record], extra: Iterable[str] = ()) -> _UnionFind:
    uf = _UnionFind(extra)
    for record in records:
        if record.relation == TIE:
            uf.union(record.a, record.b)
    return uf


def _existing_edges(
    records: Iterable[Record],
) -> dict[str, list[tuple[str, Record]]]:
    """Traversable edges for witness search.

    Tie edges are undirected; strict edges only run earlier -> later.
    """
    edges: dict[str, list[tuple[str, Record]]] = {}
    for record in records:
        edges.setdefault(record.a, [])
        edges.setdefault(record.b, [])
        if record.relation == TIE:
            edges[record.a].append((record.b, record))
            edges[record.b].append((record.a, record))
        else:
            winner, loser = record.winner_loser()  # type: ignore[misc]
            edges[winner].append((loser, record))
    return edges


def _find_witness(
    records: Iterable[Record], start: str, goal: str
) -> tuple[ConflictStep, ...] | None:
    """Shortest chain of existing judgments that implies ``start`` <= ``goal``.

    An empty chain (start == goal) is not used by callers.
    """
    edges = _existing_edges(records)
    queue: deque[tuple[str, tuple[ConflictStep, ...]]] = deque([(start, ())])
    visited = {start}
    while queue:
        node, path = queue.popleft()
        for neighbour, record in edges.get(node, ()):
            if neighbour in visited:
                continue
            step = ConflictStep(
                record=record,
                source=node,
                target=neighbour,
                is_tie=record.relation == TIE,
            )
            path_here = path + (step,)
            if neighbour == goal:
                return path_here
            visited.add(neighbour)
            queue.append((neighbour, path_here))
    return None


def find_conflict(records: Iterable[Record], new_record: Record) -> Conflict | None:
    """Return existing judgments that contradict ``new_record``, if any.

    * A strict judgment w > l conflicts when existing records already imply
      l <= w (directly, transitively or through tie groups).
    * A tie conflicts when existing records imply either bib finishes strictly
      before the other.

    Redundant ties (the pair is already tied, possibly transitively) are not
    contradictions and return ``None``.
    """
    records = tuple(records)

    if new_record.relation == TIE:
        uf = _tie_union(records, (new_record.a, new_record.b))
        if uf.find(new_record.a) == uf.find(new_record.b):
            return None
        witness = _find_witness(records, new_record.a, new_record.b)
        if witness is None:
            witness = _find_witness(records, new_record.b, new_record.a)
        if witness is None:
            return None
        return Conflict(new_record=new_record, steps=witness)

    winner, loser = new_record.winner_loser()  # type: ignore[misc]
    witness = _find_witness(records, loser, winner)
    if witness is None:
        return None
    return Conflict(new_record=new_record, steps=witness)


def tie_is_implied(records: Iterable[Record], new_record: Record) -> bool:
    """True if a TIE judgment adds no information because the pair is tied."""
    if new_record.relation != TIE:
        return False
    uf = _tie_union(records, (new_record.a, new_record.b))
    return uf.find(new_record.a) == uf.find(new_record.b)


def _group_graph(
    athletes: Iterable[str], records: Iterable[Record]
) -> tuple[_UnionFind, dict[str, set[str]]]:
    records = tuple(records)
    uf = _tie_union(records, athletes)
    for record in records:
        uf.find(record.a)
        uf.find(record.b)

    adjacency: dict[str, set[str]] = {}
    for bib in _collect_bibs(athletes, records):
        adjacency.setdefault(uf.find(bib), set())
    for record in records:
        if record.relation == TIE:
            continue
        winner, loser = record.winner_loser()  # type: ignore[misc]
        winner_root, loser_root = uf.find(winner), uf.find(loser)
        if winner_root == loser_root:
            raise InconsistentRecords(
                f"判定 #{record.id} 把同一并列组内的选手判出了先后"
            )
        adjacency[winner_root].add(loser_root)

    indegree = {node: 0 for node in adjacency}
    for targets in adjacency.values():
        for target in targets:
            indegree[target] = indegree.get(target, 0) + 1
    ready = [node for node, degree in indegree.items() if degree == 0]
    visited = 0
    while ready:
        node = ready.pop()
        visited += 1
        for target in adjacency[node]:
            indegree[target] -= 1
            if indegree[target] == 0:
                ready.append(target)
    if visited != len(adjacency):
        raise InconsistentRecords("判定记录形成了先后顺序的闭环")

    return uf, adjacency


def _reachable(start: str, adjacency: dict[str, set[str]]) -> set[str]:
    found: set[str] = set()
    queue = deque(adjacency.get(start, ()))
    while queue:
        node = queue.popleft()
        if node in found:
            continue
        found.add(node)
        queue.extend(adjacency.get(node, ()))
    return found


def compute_standings(
    athletes: Iterable[str], records: Iterable[Record]
) -> Standings:
    """Best/worst possible rank for every athlete under competition ranking."""
    athletes = tuple(athletes)
    records = tuple(records)
    uf, adjacency = _group_graph(athletes, records)

    reverse: dict[str, set[str]] = {node: set() for node in adjacency}
    for source, targets in adjacency.items():
        for target in targets:
            reverse[target].add(source)

    members: dict[str, list[str]] = {}
    for bib in _collect_bibs(athletes, records):
        members.setdefault(uf.find(bib), []).append(bib)
    for group_members in members.values():
        group_members.sort()

    sizes = {root: len(group_members) for root, group_members in members.items()}
    total = sum(sizes.values())

    groups: list[RankGroup] = []
    by_bib: dict[str, RankGroup] = {}
    for root, group_members in members.items():
        ancestors = _reachable(root, reverse)
        descendants = _reachable(root, adjacency)
        best = 1 + sum(sizes[ancestor] for ancestor in ancestors)
        worst = 1 + (total - sizes[root] - sum(sizes[d] for d in descendants))
        group = RankGroup(tuple(group_members), best, worst)
        groups.append(group)
        for bib in group_members:
            by_bib[bib] = group

    groups.sort(key=lambda group: (group.best, group.worst, group.members[0]))
    return Standings(groups=tuple(groups), by_bib=by_bib)
