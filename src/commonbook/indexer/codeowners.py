# SPDX-License-Identifier: AGPL-3.0-or-later
"""CODEOWNERS: who owns a path.

Follows the GitHub/GitLab/Gitea rules: the file is read from the first of
.github/, the repo root, docs/ or .gitea/; patterns are gitignore-style; the
last matching line wins; a matching line without owners means "no owner".

The file comes from an untrusted repository, so patterns are matched by a small NFA in time linear in
pattern x path length (a backtracking regex for `**a**a**a...` takes minutes), and patterns, paths, rules and
owners are capped. Even linear, 500 rules x 1000 paths x a worst-case pattern adds up, so the matching for one
repository draws on a Budget of NFA steps: once it is spent, owners_for() returns None (owners unknown) instead of
matching on. The file is read through detect.read_inside: never through a symlink.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .detect import MAX_OWNERS, read_inside

LOCATIONS = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS", ".gitea/CODEOWNERS")
MAX_PATTERN = 200  # characters; longer lines are skipped
MAX_PATH = 1024  # characters (detect.PATH_CHARS); a longer path matches nothing
MAX_RULES = 500  # lines after the first MAX_RULES rules are ignored
# NFA steps (active states x path characters) one repository's owner lookups may take: 6-9 million steps a second,
# so 5-8 s of CPU (measured 2026-12-08). An ordinary CODEOWNERS costs about 3 steps per rule per path (51 rules x
# 2000 paths: 0.34 million); crafted 200-character patterns cost 160,000 steps per rule per path.
REPO_STEPS = 50_000_000

# NFA node kinds. A node is (kind, arg, next): LIT consumes the character `arg`; SEG consumes one character that is
# not "/"; ANY consumes any character; SPLIT is an epsilon move to both `arg` and `next`; END accepts.
LIT, SEG, ANY, SPLIT, END = range(5)
Node = tuple[int, object, int]


class Nfa:
    """A compiled pattern: the nodes, and per node the epsilon closure of where it leads (computed once)."""

    __slots__ = ("nodes", "start", "after")

    def __init__(self, nodes: tuple[Node, ...]):
        self.nodes = nodes
        self.start = _consuming(nodes, _closure(nodes, [len(nodes) - 1]))
        # For a consuming node: the consuming (and END) nodes reachable once it has consumed its character.
        self.after = tuple(_consuming(nodes, _closure(nodes, [n[2]])) if n[0] in (LIT, SEG, ANY) else frozenset()
                           for n in nodes)

    def __len__(self) -> int:
        return len(self.nodes)


class Budget:
    """NFA steps left for one repository's owner lookups; matches() raises BudgetSpent when they run out."""

    def __init__(self, steps: int | None = None):
        self.steps = REPO_STEPS if steps is None else steps
        self.left = self.steps
        self.spent = False


class BudgetSpent(Exception):
    """The owner lookups of one repository used up their Budget."""


@dataclass(frozen=True)
class Rule:
    pattern: str
    nfa: Nfa
    owners: tuple[str, ...]


class _Builder:
    """Builds the NFA back to front: every add() returns the index of a node whose continuation is `nxt`."""

    def __init__(self) -> None:
        self.nodes: list[Node] = [(END, None, -1)]

    def add(self, kind: int, arg: object, nxt: int) -> int:
        self.nodes.append((kind, arg, nxt))
        return len(self.nodes) - 1

    def loop(self, kind: int, nxt: int) -> int:
        """(kind)* then nxt: a SPLIT whose one branch consumes and comes back to the SPLIT."""
        split = self.add(SPLIT, -1, nxt)
        body = self.add(kind, None, split)
        self.nodes[split] = (SPLIT, body, nxt)
        return split

    def any_dir(self, nxt: int) -> int:
        """(?:.*/)? then nxt: nothing, or anything that ends in a slash."""
        slash = self.add(LIT, "/", nxt)
        return self.add(SPLIT, self.loop(ANY, slash), nxt)


def _compile(pattern: str) -> Nfa:
    """The NFA for one gitignore-style pattern, same semantics as the regex this file used to build."""
    anchored = pattern.startswith("/") or "/" in pattern.rstrip("/")
    p = pattern.lstrip("/")
    dir_only = p.endswith("/")
    p = re.sub(r"\*{3,}", "**", p.rstrip("/"))  # *** and longer mean the same as **
    tokens: list[str] = []
    i = 0
    while i < len(p):
        if p.startswith("**/", i):
            tokens.append("**/")
            i += 3
        elif p.startswith("/**", i) and i + 3 == len(p):
            tokens += ["/", "**"]
            i += 3
        elif p.startswith("**", i):
            tokens.append("**")
            i += 2
        else:
            tokens.append(p[i])
            i += 1
    b = _Builder()
    # A pattern matches the path itself or anything below it (a directory): tail "/.*" or "(?:/.*)?".
    tail_any = b.loop(ANY, 0)
    tail_slash = b.add(LIT, "/", tail_any)
    nxt = tail_slash if dir_only else b.add(SPLIT, tail_slash, 0)
    for t in reversed(tokens):
        if t == "**/":
            nxt = b.any_dir(nxt)
        elif t == "**":
            nxt = b.loop(ANY, nxt)
        elif t == "*":
            nxt = b.loop(SEG, nxt)
        elif t == "?":
            nxt = b.add(SEG, None, nxt)
        else:
            nxt = b.add(LIT, t, nxt)
    if not anchored:
        nxt = b.any_dir(nxt)
    b.add(SPLIT, nxt, nxt)  # the start node: always the last one, which is where matches() begins
    return Nfa(tuple(b.nodes))


def _closure(nfa: tuple[Node, ...], states: list[int]) -> set[int]:
    seen: set[int] = set()
    stack = list(states)
    while stack:
        s = stack.pop()
        if s in seen:
            continue
        seen.add(s)
        kind, arg, nxt = nfa[s]
        if kind == SPLIT:
            stack += [arg, nxt]  # type: ignore[list-item]  # SPLIT's arg is a node index
    return seen


def _consuming(nfa: tuple[Node, ...], states: set[int]) -> frozenset[int]:
    """The states that matter between characters: those that consume one, and END."""
    return frozenset(s for s in states if nfa[s][0] != SPLIT)


def matches(nfa: Nfa, path: str, budget: Budget | None = None) -> bool:
    """Whether the NFA accepts the whole path. O(len(path) x len(nfa)), no backtracking.

    With a budget, every active state on every character costs one step; BudgetSpent is raised when it runs out.
    """
    if len(path) > MAX_PATH:
        return False
    nodes, after = nfa.nodes, nfa.after
    current = nfa.start
    for ch in path:
        if budget is not None:
            budget.left -= len(current)
            if budget.left < 0:
                budget.spent = True
                raise BudgetSpent(f"owner lookups took more than {budget.steps} NFA steps")
        step: set[int] = set()
        for s in current:
            kind, arg, _ = nodes[s]
            if (kind == LIT and arg == ch) or (kind == SEG and ch != "/") or kind == ANY:
                step |= after[s]
        if not step:
            return False
        current = step
    return any(nodes[s][0] == END for s in current)


def parse(text: str) -> list[Rule]:
    rules = []
    for line in text.splitlines():
        line = line.split(" #", 1)[0].strip()
        if not line or line.startswith("#") or line.startswith("["):  # skip GitLab sections
            continue
        parts = line.split()
        if len(parts[0]) > MAX_PATTERN:
            continue
        rules.append(Rule(parts[0], _compile(parts[0]), tuple(parts[1 : 1 + MAX_OWNERS])))
        if len(rules) >= MAX_RULES:
            break
    return rules


def load(repo_root: Path) -> list[Rule]:
    for loc in LOCATIONS:
        text = read_inside(repo_root, repo_root / loc)
        if text is not None:
            return parse(text)
    return []


def owners_for(rules: list[Rule], path: str, budget: Budget | None = None) -> list[str] | None:
    """The owners of the last rule that matches path ([] when none does, or it names none).

    None when the budget is spent, now or by an earlier lookup: the owners are unknown, not "nobody".
    """
    if budget is not None and budget.spent:
        return None
    path = path.lstrip("/")
    try:
        for r in reversed(rules):  # the last matching line wins
            if matches(r.nfa, path, budget):
                return list(r.owners)
    except BudgetSpent:
        return None
    return []
