# SPDX-License-Identifier: AGPL-3.0-or-later
"""CODEOWNERS: who owns a path.

Each forge has its own rules, so load() is told which one the repository is on:
  GitHub  the first of .github/, the top of the repository and docs/; gitignore-style patterns; the last matching line
          wins, and a matching line without owners means "no owner".
  Gitea   the first of the top, docs/ and .gitea/; regular expressions that must match the whole path; every matching
          line counts, and a line that starts with ! counts for the paths it does not match.
The folder of the other forge is read last, in that forge's own way: a mirror often keeps the file it came with.
A pattern that cannot be a useful expression on Gitea (it starts with *, holds /* or ends in /) is read the GitHub way.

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
GITEA_LOCATIONS = ("CODEOWNERS", "docs/CODEOWNERS", ".gitea/CODEOWNERS", ".github/CODEOWNERS")
MAX_PATTERN = 200  # characters; longer lines are skipped
MAX_PATH = 1024  # characters (detect.PATH_CHARS); a longer path matches nothing
MAX_RULES = 500  # only the last MAX_RULES rules are read: the last match wins
MAX_PARTS = 500  # parts an expression may have once its counted repeats ({3}) are written out
# NFA steps (active states x path characters) one repository's owner lookups may take: 6-9 million steps a second,
# so 5-8 s of CPU (measured 2026-12-08). An ordinary CODEOWNERS costs about 3 steps per rule per path (51 rules x
# 2000 paths: 0.34 million); crafted 200-character patterns cost 160,000 steps per rule per path.
REPO_STEPS = 50_000_000

# NFA node kinds. A node is (kind, arg, next): LIT consumes the character `arg`; SEG consumes one character that is
# not "/"; ANY consumes any character; SET consumes one character that the compiled character class `arg` matches;
# SPLIT is an epsilon move to both `arg` and `next`; END accepts.
LIT, SEG, ANY, SPLIT, END, SET = range(6)
Node = tuple[int, object, int]


class Nfa:
    """A compiled pattern: the nodes, and per node the epsilon closure of where it leads (computed once)."""

    __slots__ = ("nodes", "start", "after")

    def __init__(self, nodes: tuple[Node, ...]):
        self.nodes = nodes
        self.start = _consuming(nodes, _closure(nodes, [len(nodes) - 1]))
        # For a consuming node: the consuming (and END) nodes reachable once it has consumed its character.
        self.after = tuple(_consuming(nodes, _closure(nodes, [n[2]])) if n[0] in (LIT, SEG, ANY, SET) else frozenset()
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
    gitea: bool = False  # Gitea's rules: this line adds its owners to those of the other matching lines
    negative: bool = False  # it counts for the paths it does not match


class Rules(list[Rule]):
    """The rules of one CODEOWNERS file, in its order, and how many of its lines were left out."""

    unread = 0  # rules before the last MAX_RULES
    skipped = 0  # lines with a pattern that is too long, or an expression that is not supported

    def note(self) -> str | None:
        """What was left out, as text for the sync log; None when nothing was."""
        said = [f"only the last {MAX_RULES} rules are read, {self.unread} before them are not"] if self.unread else []
        if self.skipped:
            said.append(f"{self.skipped} lines are skipped (a pattern over {MAX_PATTERN} characters, or an expression "
                        "Commonbook cannot read)")
        return "CODEOWNERS: " + "; ".join(said) if said else None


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
    """The NFA for one gitignore-style pattern. Unlike in gitignore, a last part that is just * after a slash (docs/*)
    matches that one level only, not what is in the folders there: GitHub documents it so."""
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
    one_level = anchored and p.split("/")[-1] == "*"
    nxt = tail_slash if dir_only else 0 if one_level else b.add(SPLIT, tail_slash, 0)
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


class _Expression:
    """Reads one regular expression into an NFA: literals, `.`, character classes, groups, |, *, +, ? and {n,m}.
    Raises ValueError for what an NFA cannot do (look-around, back-references) or would make too big (MAX_PARTS)."""

    _REPEAT = re.compile(r"\{(\d{1,3})(,(\d{1,3})?)?\}")
    _CLASS = re.compile(r"\[\^?\]?(?:[^\]\\]|\\.)*\]")

    def __init__(self, text: str):
        self.text, self.at, self.parts, self.b = text, 0, 0, _Builder()

    def compile(self) -> Nfa:
        tree = self._either()
        if self.at < len(self.text):
            raise ValueError("unbalanced )")
        start = self._emit(tree, 0)
        self.b.add(SPLIT, start, start)  # the start node, as in _compile
        return Nfa(tuple(self.b.nodes))

    def _peek(self) -> str:
        return self.text[self.at:self.at + 1]

    def _either(self) -> tuple:
        """a|b|c, each a sequence of parts."""
        options = [self._sequence()]
        while self._peek() == "|":
            self.at += 1
            options.append(self._sequence())
        return ("either", options)

    def _sequence(self) -> tuple:
        items = []
        while self._peek() not in ("", "|", ")"):
            item = self._one()
            while self._peek() in ("*", "+", "?", "{"):
                item = self._repeat(item)
            items.append(item)
        return ("sequence", items)

    def _repeat(self, item: tuple) -> tuple:
        m = self._REPEAT.match(self.text, self.at)
        if m:
            least = int(m.group(1))
            most = least if m.group(2) is None else None if m.group(3) is None else int(m.group(3))
            self.at = m.end()
        else:
            if self._peek() == "{":
                raise ValueError("a { that is no repeat")
            least, most = {"*": (0, None), "+": (1, None), "?": (0, 1)}[self._peek()]
            self.at += 1
        if self._peek() == "?":  # a lazy repeat matches the same paths
            self.at += 1
        return ("repeat", item, least, most)

    def _one(self) -> tuple:
        ch = self._peek()
        self.at += 1
        if ch == "(":
            if self._peek() == "?":
                if self.text[self.at:self.at + 2] != "?:":
                    raise ValueError("not supported")
                self.at += 2
            tree = self._either()
            if self._peek() != ")":
                raise ValueError("unbalanced (")
            self.at += 1
            return tree
        if ch == "[":
            m = self._CLASS.match(self.text, self.at - 1)
            if not m:
                raise ValueError("unbalanced [")
            self.at = m.end()
            return ("node", SET, re.compile(m.group()))
        if ch == "\\":
            ch = self._peek()
            self.at += 1
            if ch and ch in "dDwWsS":
                return ("node", SET, re.compile("\\" + ch))
            if not ch or ch.isalnum():
                raise ValueError("not supported")
        elif ch in "*+?{^$":
            raise ValueError("not supported")
        elif ch == ".":
            return ("node", ANY, None)
        return ("node", LIT, ch)

    def _emit(self, tree: tuple, nxt: int) -> int:
        """The first node of `tree` followed by node `nxt`."""
        self.parts += 1
        if self.parts > MAX_PARTS:
            raise ValueError("too big")
        kind = tree[0]
        if kind == "node":
            return self.b.add(tree[1], tree[2], nxt)
        if kind == "sequence":
            for item in reversed(tree[1]):
                nxt = self._emit(item, nxt)
            return nxt
        if kind == "either":
            first = self._emit(tree[1][0], nxt)
            for option in tree[1][1:]:
                first = self.b.add(SPLIT, first, self._emit(option, nxt))
            return first
        _, item, least, most = tree
        if most is None:
            loop = self.b.add(SPLIT, nxt, nxt)
            self.b.nodes[loop] = (SPLIT, self._emit(item, loop), nxt)
            nxt = loop
        for _ in range((most or 0) - least):
            nxt = self.b.add(SPLIT, self._emit(item, nxt), nxt)
        for _ in range(least):
            nxt = self._emit(item, nxt)
        return nxt


def _gitea_rule(line: str) -> Rule | None:
    """The rule on one line of Gitea's CODEOWNERS; None for an empty line, a comment, or a pattern without an owner.
    A backslash takes the next character as it is, so \\\\. in the file is the expression \\. (a full stop)."""
    parts = [""]
    chars = iter(line.strip())
    for ch in chars:
        if ch == "\\":
            parts[-1] += next(chars, "")
        elif ch == "#":
            break
        elif ch in " \t":
            parts.append("")
        else:
            parts[-1] += ch
    parts = [p for p in parts if p]
    if len(parts) < 2:
        return None
    if len(parts[0]) > MAX_PATTERN:
        raise ValueError("too long")
    pattern = parts[0].removeprefix("!")
    if pattern.startswith("*") or "/*" in pattern or pattern.endswith("/"):
        nfa = _compile(pattern)
    else:
        nfa = _Expression(pattern.removeprefix("/").removeprefix("^").removesuffix("$")).compile()
    return Rule(parts[0], nfa, tuple(parts[1 : 1 + MAX_OWNERS]), True, parts[0].startswith("!"))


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
            if (kind == LIT and arg == ch) or (kind == SEG and ch != "/") or kind == ANY or (
                    kind == SET and arg.match(ch)):  # type: ignore[attr-defined]  # SET's arg is a compiled class
                step |= after[s]
        if not step:
            return False
        current = step
    return any(nodes[s][0] == END for s in current)


# A GitLab section header, [Name], ^[Name] or [Name][2], with or without owners behind it: not a rule. An expression
# that starts with a character class ([a-z]+/x) goes on after the bracket.
_SECTION = re.compile(r"\s*\^?\[[^\]]+\](\[\d+\])?(\s|$)")


def _github_rule(line: str) -> Rule | None:
    """The rule on one line of GitHub's CODEOWNERS; None for an empty line or a comment."""
    parts = re.split(r"\s#", line, maxsplit=1)[0].split()
    if not parts or parts[0].startswith("#"):
        return None
    if len(parts[0]) > MAX_PATTERN:
        raise ValueError("too long")
    return Rule(parts[0], _compile(parts[0]), tuple(parts[1 : 1 + MAX_OWNERS]))


def parse(text: str, gitea: bool = False) -> Rules:
    """The rules of a CODEOWNERS file, the last MAX_RULES of them, read as GitHub or as Gitea does."""
    rules = Rules()
    read = _gitea_rule if gitea else _github_rule
    for line in reversed(text.splitlines()):  # from the end: compiling stops at the limit, counting goes on
        if _SECTION.match(line):
            continue
        if len(rules) >= MAX_RULES:
            rules.unread += bool(line.strip() and not line.lstrip().startswith("#"))
            continue
        try:
            rule = read(line)
        except (ValueError, re.error):
            rules.skipped += 1
            continue
        if rule is not None:
            rules.append(rule)
    rules.reverse()
    return rules


def read_as_gitea(loc: str, forge: str) -> bool:
    """Whether the file at `loc` is read in Gitea's way. That goes for a symlink there too: Gitea does not follow it and
    reads the path it points to as the text of the file (services/issue/pull.go and modules/git/tree_blob.go, read in
    December 2026). GitHub does not document what it does with one, so elsewhere a symlink is skipped."""
    own_folder = loc.split("/")[0]
    return own_folder == ".gitea" or (forge == "gitea" and own_folder != ".github")


def load(repo_root: Path, forge: str = "github", links: frozenset[str] = frozenset()) -> Rules:
    """`links`: the symlinks of the repository, which a checkout holds as files with the path they point to."""
    for loc in GITEA_LOCATIONS if forge == "gitea" else LOCATIONS:
        gitea = read_as_gitea(loc, forge)
        if loc in links and not gitea:
            continue
        text = read_inside(repo_root, repo_root / loc)
        if text is not None:
            return parse(text, gitea)
    return Rules()


def owners_for(rules: list[Rule], path: str, budget: Budget | None = None) -> list[str] | None:
    """The owners of path ([] when no rule matches, or it names none): on GitHub those of the last rule that matches,
    on Gitea those of every rule that does, the last one first. The path of a folder ends in a slash: /skills/foo/ owns
    skills/foo/, and a rule about files (*.md, skills/*) does not.

    None when the budget is spent, now or by an earlier lookup: the owners are unknown, not "nobody".
    """
    if budget is not None and budget.spent:
        return None
    path = path.lstrip("/")
    found: list[str] = []
    try:
        for r in reversed(rules):
            if matches(r.nfa, path, budget) != r.negative:
                if not r.gitea:  # the last matching line wins
                    return list(r.owners)
                found += [o for o in r.owners if o not in found]
    except BudgetSpent:
        return None
    return found
