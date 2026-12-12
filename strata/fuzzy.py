"""Apply a unified diff that git refused.

Models get hunk line numbers wrong, and occasionally drop a file header. This
applies each hunk by locating its context in the file instead of trusting the
numbers, which turns "patch did not apply" into a fix a human can review.
"""
from __future__ import annotations

import difflib
import os
import re

HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def parse(patch: str) -> list[dict]:
    files: list[dict] = []
    cur: dict | None = None
    lines = patch.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        m = re.match(r"^diff --git a/(.+?) b/(.+)$", line)
        if m:
            cur = {"old": m.group(1), "new": m.group(2), "hunks": []}
            files.append(cur)
            i += 1
            continue
        if line.startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ "):
            old = line[4:].strip()
            new = lines[i + 1][4:].strip()
            old = old[2:] if old.startswith("a/") else old
            new = new[2:] if new.startswith("b/") else new
            if cur is None or cur["hunks"]:
                cur = {"old": old, "new": new, "hunks": []}
                files.append(cur)
            i += 2
            continue
        m = HUNK.match(line)
        if m and cur is not None:
            body = []
            i += 1
            while i < len(lines):
                nxt = lines[i]
                if HUNK.match(nxt) or nxt.startswith("diff --git ") or \
                        (nxt.startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ ")):
                    break
                if nxt.startswith("\\"):
                    i += 1
                    continue
                body.append(nxt)
                i += 1
            cur["hunks"].append({"old_start": int(m.group(1)), "body": body})
            continue
        i += 1
    return files


def _before_after(body: list[str]) -> tuple[list[str], list[str]]:
    before, after = [], []
    for line in body:
        if not line:
            continue
        tag, text = line[0], line[1:]
        if tag == " ":
            before.append(text)
            after.append(text)
        elif tag == "-":
            before.append(text)
        elif tag == "+":
            after.append(text)
    return before, after


def _locate(lines: list[str], before: list[str], hint: int) -> int | None:
    if not before:
        return max(0, min(len(lines), hint))
    n = len(before)
    for start in range(0, max(0, len(lines) - n + 1)):
        if lines[start:start + n] == before:
            return start
    best, best_score = None, 0.0
    first = next((b.strip() for b in before if b.strip()), "")
    candidates = [hint - 1, hint, hint - 2]
    if first:
        candidates += [i for i, ln in enumerate(lines) if ln.strip() == first][:20]
    candidates += list(range(0, max(0, len(lines) - n + 1), max(1, n // 2)))
    for start in candidates:
        if start < 0 or start + n > len(lines):
            continue
        score = difflib.SequenceMatcher(None, lines[start:start + n], before).ratio()
        if score > best_score:
            best, best_score = start, score
    return best if best_score >= 0.62 else None


def apply(patch: str, root: str) -> tuple[bool, str]:
    files = parse(patch)
    if not files:
        return False, "no file sections in patch"
    log = []
    ok_all = True
    for f in files:
        path = os.path.join(root, f["new"] or f["old"])
        try:
            with open(path, encoding="utf-8") as fh:
                lines = fh.read().split("\n")
        except OSError as exc:
            log.append(f"{f['new']}: cannot read ({exc})")
            ok_all = False
            continue
        applied = 0
        for hunk in f["hunks"]:
            before, after = _before_after(hunk["body"])
            start = _locate(lines, before, hunk["old_start"])
            if start is None:
                log.append(f"{f['new']}: hunk at -{hunk['old_start']} not located")
                ok_all = False
                continue
            lines = lines[:start] + after + lines[start + len(before):]
            applied += 1
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines))
        log.append(f"{f['new']}: {applied}/{len(f['hunks'])} hunks applied")
    return ok_all, "; ".join(log)
