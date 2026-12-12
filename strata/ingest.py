"""Ingest a repository's entire history, current tree and a failure report into
one prompt that fits Savant's 4M-token window.

Strata never retrieves. It packs, in chronological order, every commit it can
afford: complete diff, message, author, date. Whatever does not fit is
reported as a coverage gap rather than silently dropped, so a reader always
knows exactly how much of the past the model actually saw.
"""
from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, field
from typing import Iterable

from .util import CHARS_PER_TOKEN, est_tokens, git, run, sha7, truncate

BINARY_EXT = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip", ".gz", ".tgz",
    ".whl", ".so", ".dylib", ".dll", ".exe", ".bin", ".woff", ".woff2", ".ttf", ".eot",
    ".mp4", ".mov", ".webm", ".pyc", ".class", ".jar", ".npy", ".npz", ".parquet",
}
SKIP_DIR_PARTS = {".git", "node_modules", "vendored", ".venv", "venv", "__pycache__",
                  ".mypy_cache", ".pytest_cache", "dist", "build", ".tox", ".idea"}
SKIP_FILE_NAMES = {"package-lock.json", "yarn.lock", "poetry.lock", "Pipfile.lock", "uv.lock"}
MAX_FILE_BYTES = 220_000


@dataclass
class Commit:
    id: int
    sha: str
    date: str
    author: str
    subject: str
    body: str
    patch: str | None
    files: list[str] = field(default_factory=list)
    added: int = 0
    removed: int = 0
    is_merge: bool = False

    @property
    def tag(self) -> str:
        return f"#{self.id:04d}"

    def touches(self, paths: Iterable[str]) -> bool:
        plist = [p for p in paths if p]
        return any(any(f == p or f.startswith(p.rstrip("/") + "/") for p in plist) for f in self.files)


def _parse_numstat(patch: str) -> tuple[int, int]:
    added = removed = 0
    for line in patch.splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            removed += 1
    return added, removed


def _parse_files(patch: str) -> list[str]:
    files = []
    for m in re.finditer(r"^diff --git a/(.+?) b/(.+)$", patch, re.M):
        files.append(m.group(2))
    return files


class RepoHistory:
    """All commits of a repository, parsed once, patches kept in memory."""

    def __init__(self, repo: str, rev: str = "HEAD", include_merges: bool = True):
        self.repo = os.path.abspath(repo)
        self.include_merges = include_merges
        self.rev = rev
        self.head = git(self.repo, "rev-parse", rev).strip()
        self.commits: list[Commit] = []
        self._load()
        self._index_by_sha = {c.sha: c for c in self.commits}

    def _load(self) -> None:
        fmt = "%x01%H%x02%ad%x02%an%x02%s%x02%b%x03"
        out = git(self.repo, "log", "--no-merges", "-p", "--date=short",
                  f"--format={fmt}", self.rev, timeout=1800)
        chunks = out.split("\x01")
        parsed: list[Commit] = []
        for ch in chunks:
            if not ch.strip():
                continue
            head, _, patch = ch.partition("\x03")
            parts = head.split("\x02")
            if len(parts) < 5:
                continue
            sha, date, author, subject, body = parts[:5]
            files = _parse_files(patch)
            added, removed = _parse_numstat(patch)
            parsed.append(Commit(0, sha.strip(), date.strip(), author.strip(), subject.strip(),
                                 body.strip(), patch, files, added, removed))
        parsed.reverse()  # chronological, oldest first
        for i, c in enumerate(parsed, start=1):
            c.id = i
        self.commits = parsed

        merges: list[Commit] = []
        mout = git(self.repo, "log", "--merges", "--date=short",
                   "--format=%x01%H%x02%ad%x02%an%x02%s%x02%b%x03", self.rev, timeout=600)
        for ch in mout.split("\x01"):
            if not ch.strip():
                continue
            parts = ch.strip("\x03").split("\x02")
            if len(parts) < 5:
                continue
            sha, date, author, subject, body = parts[:5]
            merges.append(Commit(0, sha.strip(), date.strip(), author.strip(), subject.strip(),
                                 body.strip(), None, [], 0, 0, True))
        if self.include_merges:
            self.merges = merges
        else:
            self.merges = []

    def commit(self, sha: str) -> Commit | None:
        if not sha:
            return None
        for key in (sha, sha.strip("#")):
            if key in self._index_by_sha:
                return self._index_by_sha[key]
        for c in self.commits:
            if c.sha.startswith(sha) or sha.startswith(c.sha[:7]):
                return c
        return None


def _is_text_path(path: str) -> bool:
    low = path.lower()
    if any(part in SKIP_DIR_PARTS for part in low.split("/")[:-1]):
        return False
    if os.path.basename(low) in SKIP_FILE_NAMES:
        return False
    return os.path.splitext(low)[1] not in BINARY_EXT


class Tree:
    """The repository's files at one commit."""

    def __init__(self, repo: str, rev: str, extra_paths: Iterable[str] = ()):
        self.repo = repo
        self.rev = rev
        listing = git(repo, "ls-tree", "-r", "-l", rev)
        self.files: dict[str, str] = {}
        self.skipped: list[tuple[str, str]] = []
        wanted = set(extra_paths)
        for line in listing.splitlines():
            try:
                meta, path = line.split("\t", 1)
                mode, typ, sha, size = meta.split()
            except ValueError:
                continue
            if typ != "blob":
                continue
            if not _is_text_path(path) and path not in wanted:
                self.skipped.append((path, "binary or vendored"))
                continue
            if int(size) > MAX_FILE_BYTES and path not in wanted:
                self.skipped.append((path, f"{int(size) // 1024} KB"))
                continue
            try:
                text = git(repo, "show", f"{rev}:{path}")
            except RuntimeError:
                continue
            if "\x00" in text[:4000]:
                self.skipped.append((path, "binary"))
                continue
            self.files[path] = text

    def __len__(self) -> int:
        return len(self.files)

    def num_lines(self) -> int:
        return sum(t.count("\n") + 1 for t in self.files.values())


def number_lines(text: str) -> str:
    lines = text.split("\n")
    width = len(str(len(lines)))
    return "\n".join(f"{i:>{width}}| {ln}" for i, ln in enumerate(lines, start=1))


@dataclass
class Bundle:
    """Everything Savant sees in one request, plus the numbers to prove it."""

    name: str
    base: str
    task: str
    failure_log: str
    test_patch: str
    tree: Tree
    selected: list[Commit]
    all_commits: list[Commit]
    merges: list[Commit]
    budget_tokens: int
    focus_paths: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    mode: str = "history"
    rag_chunks: list[tuple[str, int, int, str]] = field(default_factory=list)
    text: str = ""

    # -- statistics -------------------------------------------------------
    @property
    def commit_count(self) -> int:
        return len(self.all_commits)

    @property
    def covered(self) -> int:
        return len(self.selected)

    @property
    def coverage(self) -> float:
        return (self.covered / self.commit_count) if self.commit_count else 0.0

    def stats(self) -> dict:
        chars = len(self.text)
        return {
            "name": self.name,
            "base": self.base,
            "base_short": sha7(self.base),
            "commits_total": self.commit_count,
            "commits_included": self.covered,
            "coverage": round(self.coverage, 4),
            "first_commit_date": self.all_commits[0].date if self.all_commits else "",
            "last_commit_date": self.all_commits[-1].date if self.all_commits else "",
            "covered_first_date": self.selected[0].date if self.selected else "",
            "files": len(self.tree),
            "tree_lines": self.tree.num_lines(),
            "chars": chars,
            "est_tokens": est_tokens(self.text),
            "budget_tokens": self.budget_tokens,
            "focus_paths": self.focus_paths,
            "notes": self.notes,
            "test_patch_lines": len(self.test_patch.splitlines()),
            "failure_log_lines": len(self.failure_log.splitlines()),
        }

    # -- rendering --------------------------------------------------------
    def render(self) -> str:
        if self.mode == "tree":
            return self._render_tree_only()
        if self.mode == "rag":
            return self._render_rag()
        return self._render_history()

    def _header(self, out: list[str], how: list[str]) -> None:
        w = out.append
        w("===================== STRATA BUNDLE v1 =====================")
        w(f"REPOSITORY: {self.name}")
        w(f"STATE: working tree at commit {sha7(self.base)} — this is the broken state;")
        w("       the failing tests below were already added to it.")
        if self.all_commits and self.mode == "history":
            w(f"HISTORY SPAN: {self.all_commits[0].date} .. {self.all_commits[-1].date}"
              f" ({self.commit_count} commits; {self.covered} with full patches included)")
        w("")
        w("TASK")
        w(self.task.strip())
        w("")
        w("HOW TO READ THIS BUNDLE")
        for line in how:
            w(line)
        w("")

    def _footer(self, out: list[str]) -> None:
        w = out.append
        w("SECTION 4 — TEST PATCH ALREADY APPLIED (do not modify tests)")
        w(self.test_patch or "(none)")
        w("")
        w("SECTION 5 — FAILURE OUTPUT AT THE BROKEN STATE")
        w(self.failure_log or "(none)")
        w("")
        w("===================== END OF BUNDLE =====================")
        self.text = "\n".join(out)

    def _render_tree_only(self) -> str:
        out: list[str] = []
        w = out.append
        self._header(out, [
            "- Section 1 is a commit index without diffs (metadata only).",
            "- Section 2 is the current source tree, line-numbered as `NNN| text`; cite lines by that number.",
            "- Section 3 is empty: no commit diff is available in this mode.",
        ])
        w("SECTION 1 — COMMIT INDEX (metadata only, no diffs in this mode)")
        for c in self.all_commits:
            w(f"  {c.tag} {c.date} {sha7(c.sha)} {c.subject[:110]}")
        w("")
        w("SECTION 2 — CURRENT TREE AT " + sha7(self.base))
        for path in sorted(self.tree.files):
            body = self.tree.files[path]
            w(f"--- FILE {path} ({body.count(chr(10)) + 1} lines) ---")
            w(number_lines(body))
            w("")
        w("SECTION 3 — HISTORY DIFFS")
        w("(not available in this mode)")
        w("")
        self._footer(out)
        return self.text

    def _render_rag(self) -> str:
        out: list[str] = []
        w = out.append
        self._header(out, [
            "- Section 1 lists the retrieved excerpts only; this bundle is a slice, not the repository.",
            "- Section 2 holds each excerpt with its path and line range, line-numbered as `NNN| text`.",
            "- Anything not shown here was not retrieved and is not in your context.",
        ])
        w(f"SECTION 1 — RETRIEVED EXCERPTS ({len(self.rag_chunks)} chunks from {len(self.tree)} files)")
        for path, a, b, _ in self.rag_chunks:
            w(f"  {path}:{a}-{b}")
        w("")
        w("SECTION 2 — EXCERPTS")
        for path, a, b, body in self.rag_chunks:
            w(f"--- FILE {path} lines {a}-{b} ---")
            lines = body.split("\n")
            width = len(str(b))
            w("\n".join(f"{a + i:>{width}}| {ln}" for i, ln in enumerate(lines)))
            w("")
        self._footer(out)
        return self.text

    def _render_history(self) -> str:
        out: list[str] = []
        w = out.append
        self._header(out, [
            "- Section 1 lists every commit in the repository, oldest first. A commit tagged",
            "  with `+` has its complete diff in Section 2.",
            "- Section 2 holds the commit history chronologically, each commit as",
            "  `=== #ID sha date author ===` followed by message and full unified diff.",
            "- Section 3 is the current source tree at the broken state, line-numbered as",
            "  `NNN| text`; cite lines by that number.",
            "- Section 4 is the test patch already applied, Section 5 the failure output.",
        ])

        w("SECTION 1 — COMMIT INDEX (oldest first; `+` = full patch included)")
        sel_ids = {c.id for c in self.selected}
        for c in self.all_commits:
            mark = "+" if c.id in sel_ids else " "
            w(f"{mark} {c.tag} {c.date} {sha7(c.sha)} {c.subject[:110]}")
        for c in self.merges:
            w(f"  M{sha7(c.sha)} {c.date} {c.subject[:110]}")
        w("")
        if self.notes:
            w("COVERAGE NOTES")
            for n in self.notes:
                w(f"- {n}")
            w("")

        w("SECTION 2 — HISTORY WITH FULL DIFFS (chronological)")
        for c in self.selected:
            w(f"=== {c.tag} {sha7(c.sha)} {c.date} {c.author} ===")
            w(c.subject)
            if c.body:
                w(truncate(c.body, 4000))
            w(c.patch or "(no patch)")
            w("")

        w("SECTION 3 — CURRENT TREE AT {}".format(sha7(self.base)))
        for path in sorted(self.tree.files):
            body = self.tree.files[path]
            w(f"--- FILE {path} ({body.count(chr(10)) + 1} lines) ---")
            w(number_lines(body))
            w("")
        if self.tree.skipped:
            w("FILES NOT INCLUDED AT ALL (binary, vendored or oversized): "
              + ", ".join(p for p, _ in self.tree.skipped[:40]))
            w("")
        self._footer(out)
        return self.text


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", text.lower())]


def select_rag_chunks(tree: Tree, query: str, budget_tokens: int = 45_000,
                      window: int = 60) -> list[tuple[str, int, int, str]]:
    """The retrieval baseline: the best lexical slice of the current tree.

    It is deliberately a good retriever, not a straw man: IDF weighting, sliding
    windows, and a boost for every file named in the traceback and the test
    patch. This is exactly the evidence a short-context coding assistant gets.
    """
    q = _words(query)
    qset = {w for w in q}
    chunks: list[tuple[str, int, int, str, list[str]]] = []
    for path, body in tree.files.items():
        lines = body.split("\n")
        stride = max(10, window // 2)
        for start in range(0, max(1, len(lines)), stride):
            seg = "\n".join(lines[start:start + window])
            if not seg.strip():
                continue
            chunks.append((path, start + 1, start + len(lines[start:start + window]), seg,
                           _words(seg)))
    if not chunks:
        return []
    df: dict[str, int] = {}
    for *_, words in chunks:
        for w in set(words):
            df[w] = df.get(w, 0) + 1
    n = len(chunks)
    hinted = set(re.findall(r"[\w./-]+\.py", query))

    def score(path: str, words: list[str]) -> float:
        tf: dict[str, int] = {}
        for w in words:
            if w in qset:
                tf[w] = tf.get(w, 0) + 1
        s = sum((1 + math.log(1 + c)) * math.log(1 + n / (1 + df.get(w, 0)))
                for w, c in tf.items())
        if any(path.endswith(h.split("/")[-1]) for h in hinted):
            s *= 2.5
        return s

    ranked = sorted(chunks, key=lambda c: score(c[0], c[4]), reverse=True)
    picked: list[tuple[str, int, int, str]] = []
    used = 0
    for path, a, b, seg, _ in ranked:
        if score(path, _words(seg)) <= 0:
            break
        used += len(seg)
        if used > budget_tokens * CHARS_PER_TOKEN:
            break
        picked.append((path, a, b, seg))
    picked.sort(key=lambda c: (c[0], c[1]))
    return picked


def build_bundle(repo: str, base: str, task: str, failure_log: str, test_patch: str,
                 name: str | None = None, budget_tokens: int = 3_300_000,
                 focus_paths: list[str] | None = None,
                 history: RepoHistory | None = None,
                 tree: Tree | None = None,
                 mode: str = "history",
                 rag_budget_tokens: int = 40_000) -> Bundle:
    """Pack the repository into one prompt.

    Order of packing:
      1. the whole tree at `base` (always complete);
      2. complete patches of every commit that touches `focus_paths`, oldest
         first, so the failing module's entire past is present;
      3. then every remaining commit, newest first, until the budget is used.
    """
    focus_paths = focus_paths or []
    hist = history or RepoHistory(repo, base)
    tr = tree or Tree(repo, base)

    if mode in ("tree", "rag"):
        note = ("no commit diffs are available in this mode" if mode == "tree"
                else f"only {rag_budget_tokens:,} tokens of retrieved excerpts are available")
        bundle = Bundle(name=name or os.path.basename(os.path.abspath(repo)), base=base,
                        task=task, failure_log=failure_log, test_patch=test_patch,
                        tree=tr, selected=[], all_commits=hist.commits,
                        merges=hist.merges, budget_tokens=rag_budget_tokens,
                        focus_paths=focus_paths, notes=[note], mode=mode)
        if mode == "rag":
            bundle.rag_chunks = select_rag_chunks(
                tr, query=test_patch + "\n" + failure_log, budget_tokens=rag_budget_tokens)
        bundle.render()
        return bundle

    tree_chars = sum(len(number_lines(t)) + 60 for t in tr.files.values())

    selected: list[Commit] = []
    used = tree_chars + 400_000  # room for index, task, logs, test patch
    notes: list[str] = []

    focus_commits = [c for c in hist.commits if c.touches(focus_paths)] if focus_paths else []
    chosen_ids: set[int] = set()
    for c in focus_commits:
        cost = len(c.patch or "") + 120
        if used + cost > budget_tokens * CHARS_PER_TOKEN:
            notes.append(f"focus-path history truncated: {len(focus_commits) - len(chosen_ids)} "
                         f"earlier commits touching {', '.join(focus_paths[:3])} did not fit")
            break
        used += cost
        selected.append(c)
        chosen_ids.add(c.id)

    for c in reversed(hist.commits):
        if c.id in chosen_ids:
            continue
        cost = len(c.patch or "") + 120
        if used + cost > budget_tokens * CHARS_PER_TOKEN:
            missing = [x for x in hist.commits if x.id not in chosen_ids]
            notes.append(f"budget reached: {len(missing)} commits between "
                         f"{missing[0].date} and {missing[-1].date} have index entries but no diffs")
            break
        used += cost
        selected.append(c)
        chosen_ids.add(c.id)

    selected.sort(key=lambda c: c.date)
    bundle = Bundle(name=name or os.path.basename(os.path.abspath(repo)), base=base,
                    task=task, failure_log=failure_log, test_patch=test_patch,
                    tree=tr, selected=selected, all_commits=hist.commits,
                    merges=hist.merges, budget_tokens=budget_tokens,
                    focus_paths=focus_paths, notes=notes, mode="history")
    bundle.render()
    return bundle
