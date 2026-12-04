"""Lineage clustering: name normalisation + union-find over three signals.

Signals — any ONE merges two repos into the same family:

(a) identical normalised stem;
(b) shared default-branch HEAD commit SHA, or identical tree SHA (fetched once
    per repo by ``fetch.enrich``, cached on the repo dict, failures tolerated);
(c) name similarity on the stems — ``difflib.SequenceMatcher`` ratio >= 0.8 on
    the stems, or token-overlap (overlap coefficient = |A∩B| / min(|A|,|B|))
    >= 0.8 on the stems' token sets.

Families are emitted sorted by size (desc), then name.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher

TOKEN_RATIO = 0.8  # overlap-coefficient threshold on stem token sets
NAME_RATIO = 0.8  # difflib SequenceMatcher threshold on stems

_TRAILING_SEP = re.compile(r"[-_.]+$")
_HTML = re.compile(r"\.html$")
_SUFFIX_RULES = (
    # _fixed / -merged / -live / _files / -apk / -web / -app
    re.compile(r"[-_](?:fixed|merged|live|files|apk|web|app)$"),
    # -v1 / -v2 / -vN (a separator is required, so "nova" alone never strips)
    re.compile(r"[-_.]v\d+$"),
    # -2 / -3 / -N — 1-2 digits with a separator (so "nexus-a1000" and
    # year-like tails such as "estate-2026" keep their digits)
    re.compile(r"[-_.]\d{1,2}$"),
    # -deploy / -deploy-<anything>
    re.compile(r"[-_]deploy(?:[-_.].*)?$"),
    # -ai-<uuid-ish id>  (e.g. logocraft-ai-9254d) — the id must contain a
    # digit, so real words like "della-ai-squad" are never eaten
    re.compile(r"[-_]ai[-_](?=[0-9a-z]{4,8}$)(?=[0-9a-z]*[0-9])[0-9a-z]+$"),
    # trailing -<4-6 char alnum id> that contains BOTH a digit and a letter,
    # so real words like "squad" or "buddy" are never eaten
    re.compile(r"[-_](?=[0-9a-z]{4,6}$)(?=[0-9a-z]*[0-9])(?=[0-9a-z]*[a-z])[0-9a-z]+$"),
)
_TOKEN_SPLIT = re.compile(r"[^0-9a-z]+")


def normalise(name: str) -> str:
    """Normalised stem of a repo name: lowercase, trailing separators and
    known suffix tokens stripped, iteratively until stable (capped at 64
    rounds as a safety net; real chains are 1-3 tokens deep)."""
    stem = (name or "").strip().lower()
    for _ in range(64):
        before = stem
        stem = _TRAILING_SEP.sub("", stem)
        stem = _HTML.sub("", stem)
        stem = _TRAILING_SEP.sub("", stem)
        for rule in _SUFFIX_RULES:
            stripped = rule.sub("", stem)
            if stripped != stem:
                stem = _TRAILING_SEP.sub("", stripped)
                break
        if stem == before:
            break
    return stem


def stem_tokens(stem: str) -> frozenset:
    """Token set of a stem, split on any non-alphanumeric run."""
    return frozenset(t for t in _TOKEN_SPLIT.split(stem) if t)


def similarity_signals(stem_a: str, stem_b: str) -> list:
    """Name-similarity signals (c) that fire for a pair of stems."""
    if not stem_a or not stem_b or stem_a == stem_b:
        return []
    signals = []
    ta, tb = stem_tokens(stem_a), stem_tokens(stem_b)
    if ta and tb:
        inter = ta & tb
        if inter and len(inter) / min(len(ta), len(tb)) >= TOKEN_RATIO:
            signals.append(f"token-overlap {len(inter)}/{min(len(ta), len(tb))}")
    ratio = SequenceMatcher(None, stem_a, stem_b).ratio()
    if ratio >= NAME_RATIO:
        signals.append(f"name-ratio {ratio:.2f}")
    return signals


class UnionFind:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, i: int) -> int:
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]  # path halving
            i = self.parent[i]
        return i

    def union(self, i: int, j: int) -> bool:
        ri, rj = self.find(i), self.find(j)
        if ri == rj:
            return False
        self.parent[max(ri, rj)] = min(ri, rj)
        return True


@dataclass
class Family:
    id: str
    members: list = field(default_factory=list)
    merge_signals: list = field(default_factory=list)  # [{pair, signals}]

    @property
    def size(self) -> int:
        return len(self.members)


@dataclass
class ClusterResult:
    families: list = field(default_factory=list)  # multi-member Family objects
    strays: list = field(default_factory=list)  # singleton repo dicts
    stems: dict = field(default_factory=dict)  # repo name -> normalised stem
    repos: list = field(default_factory=list)  # all repo dicts


def _name(repo: dict) -> str:
    return (repo.get("name") or "").lower()


def cluster(repos: list) -> ClusterResult:
    """Cluster repos into lineages via union-find over signals (a), (b), (c)."""
    n = len(repos)
    stems = {repo.get("name", ""): normalise(repo.get("name", "")) for repo in repos}
    uf = UnionFind(n)
    signals: dict = {}  # (min_idx, max_idx) -> [signal strings]

    def record(i: int, j: int, sig: str) -> None:
        signals.setdefault((min(i, j), max(i, j)), []).append(sig)

    # (a) identical normalised stems
    by_stem: dict = {}
    for i, repo in enumerate(repos):
        stem = stems[repo.get("name", "")]
        if stem:
            by_stem.setdefault(stem, []).append(i)
    for idxs in by_stem.values():
        for other in idxs[1:]:
            if uf.union(idxs[0], other):
                record(idxs[0], other, "identical stem")

    # (b) shared tree SHA / HEAD commit SHA on the default branch
    for sha_key, label in (
        ("heirloom_tree_sha", "tree SHA"),
        ("heirloom_head_sha", "HEAD commit SHA"),
    ):
        by_sha: dict = {}
        for i, repo in enumerate(repos):
            sha = repo.get(sha_key)
            if sha:
                by_sha.setdefault(sha, []).append(i)
        for idxs in by_sha.values():
            for other in idxs[1:]:
                if uf.union(idxs[0], other):
                    record(idxs[0], other, f"shared {label}")

    # (c) name similarity between not-yet-merged pairs
    for i in range(n):
        for j in range(i + 1, n):
            if uf.find(i) == uf.find(j):
                continue
            stem_a = stems[repos[i].get("name", "")]
            stem_b = stems[repos[j].get("name", "")]
            for sig in similarity_signals(stem_a, stem_b):
                if uf.union(i, j):
                    record(i, j, sig)

    groups: dict = {}
    for i in range(n):
        groups.setdefault(uf.find(i), []).append(i)

    family_idx_lists, strays = [], []
    for members in groups.values():
        if len(members) > 1:
            family_idx_lists.append(members)
        else:
            strays.append(repos[members[0]])
    family_idx_lists.sort(key=lambda idxs: (-len(idxs), _name(repos[idxs[0]])))

    families = []
    for num, idxs in enumerate(family_idx_lists, start=1):
        fam = Family(id=f"F{num:02d}")
        fam.members = sorted((repos[i] for i in idxs), key=_name)
        idx_set = set(idxs)
        for (i, j), sigs in signals.items():
            if i in idx_set and j in idx_set:
                fam.merge_signals.append(
                    {
                        "pair": [repos[i].get("name"), repos[j].get("name")],
                        "signals": sigs,
                    }
                )
        families.append(fam)
    strays.sort(key=_name)
    return ClusterResult(families=families, strays=strays, stems=stems, repos=repos)
