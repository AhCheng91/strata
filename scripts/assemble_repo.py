"""Assemble the public repository from the working tree.

Only what belongs in a repository goes in: code, cases used for the benchmark,
docs, the demo and the report of the hero run. No API keys, no cloned repos.
"""
from __future__ import annotations

import json
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "repo")

MOVE = ["README.md", "LICENSE", "pyproject.toml", ".gitignore", "strata", "scripts", "docs", "cases"]


def main() -> int:
    if os.path.exists(OUT):
        shutil.rmtree(OUT)
    os.makedirs(OUT)
    for name in MOVE:
        src = os.path.join(ROOT, name)
        dst = os.path.join(OUT, name)
        if not os.path.exists(src):
            print("missing", name)
            continue
        if os.path.isdir(src):
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns(
                "__pycache__", "*.pyc", ".venv", "logs", "bench-out"))
        else:
            shutil.copy2(src, dst)
    os.makedirs(os.path.join(OUT, "docs", "img"), exist_ok=True)
    # sanitize case repo paths to a relative convention
    cdir = os.path.join(OUT, "cases")
    for name in os.listdir(cdir):
        if not name.endswith(".json"):
            continue
        path = os.path.join(cdir, name)
        data = json.load(open(path))
        if "repo" in data:
            data["repo"] = "repos/" + os.path.basename(data["repo"].rstrip("/"))
        json.dump(data, open(path, "w"), indent=1)
    print("repo assembled at", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
