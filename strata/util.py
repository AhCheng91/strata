"""Small helpers shared across Strata."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from typing import Any, Iterable

# Savant's tokenizer averages ~2.6 characters per token on source code and
# diffs. Every size number Strata prints before a request is an estimate made
# with this ratio; the real counts come back in `usage` after the request.
CHARS_PER_TOKEN = 2.6


def est_tokens(text: str) -> int:
    return int(len(text) / CHARS_PER_TOKEN) + 1


def hms(seconds: float) -> str:
    seconds = int(round(seconds))
    if seconds < 60:
        return f"{seconds}s"
    m, s = divmod(seconds, 60)
    if m < 60:
        return f"{m}m{s:02d}s"
    h, m = divmod(m, 60)
    return f"{h}h{m:02d}m"


def sha7(sha: str) -> str:
    return sha[:7]


def run(cmd: list[str] | str, cwd: str | None = None, timeout: int = 600,
        check: bool = True, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    shell = isinstance(cmd, str)
    e = os.environ.copy()
    if env:
        e.update(env)
    p = subprocess.run(cmd, cwd=cwd, shell=shell, capture_output=True, text=True,
                       timeout=timeout, env=e, errors="replace")
    if check and p.returncode != 0:
        raise RuntimeError(
            f"command failed ({p.returncode}): {cmd if isinstance(cmd, str) else ' '.join(cmd)}\n"
            f"stdout: {p.stdout[-3000:]}\nstderr: {p.stderr[-3000:]}")
    return p


def git(repo: str, *args: str, timeout: int = 600, check: bool = True) -> str:
    return run(["git", "-C", repo, *args], timeout=timeout, check=check).stdout


def digest(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def extract_json(text: str) -> dict:
    """Read the first balanced JSON object out of a model reply."""
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n", "", text)
        text = re.sub(r"\n```\s*$", "", text)
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object in reply")
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return json.loads(text[start:i + 1])
    raise ValueError("unbalanced JSON in reply")


def slugify(text: str, limit: int = 60) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return (s[:limit] or "run").strip("-")


@dataclass
class Clock:
    started: float = field(default_factory=time.time)

    def t(self) -> float:
        return time.time() - self.started

    def label(self) -> str:
        return hms(self.t())


def truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    head = limit // 2
    tail = limit - head
    return text[:head] + f"\n... [{len(text) - limit} chars elided] ...\n" + text[-tail:]


def iter_lines(text: str) -> Iterable[tuple[int, str]]:
    for i, line in enumerate(text.splitlines(), start=1):
        yield i, line
