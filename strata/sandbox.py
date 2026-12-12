"""Throwaway worktrees where a patch is applied and the real tests are run.

A patch is not a fix until the repository's own tests say so, so every answer
is graded by executing it: reset to the broken state, apply the test patch,
apply the candidate fix, run the failing tests, keep the output either way.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile

from .util import run


class Sandbox:
    def __init__(self, repo: str, base: str, test_patch: str = "",
                 test_ids: list[str] | None = None, pythonpath: str | None = None,
                 timeout: int = 900):
        self.repo = os.path.abspath(repo)
        self.base = base
        self.test_patch = test_patch
        self.test_ids = test_ids or []
        self.timeout = timeout
        self.root = tempfile.mkdtemp(prefix="strata-wt-")
        self.path = os.path.join(self.root, "wt")
        run(["git", "-C", self.repo, "worktree", "add", "--detach", self.path, base], timeout=300)
        if pythonpath is None:
            pythonpath = "src:." if os.path.isdir(os.path.join(self.path, "src")) else "."
        self.pythonpath = pythonpath
        self._apply_tests()

    # -- lifecycle --------------------------------------------------------
    def _apply_tests(self) -> None:
        if not self.test_patch.strip():
            return
        pf = os.path.join(self.root, "tests.patch")
        with open(pf, "w") as fh:
            fh.write(self.test_patch)
        run(f"git apply -p1 --whitespace=nowarn {pf}", cwd=self.path, check=True, timeout=120)

    def reset(self) -> None:
        run(["git", "-C", self.path, "reset", "--hard", "HEAD"], timeout=300)
        run(["git", "-C", self.path, "clean", "-fdq"], timeout=300)
        self._apply_tests()

    def close(self) -> None:
        try:
            run(["git", "-C", self.repo, "worktree", "remove", "--force", self.path],
                check=False, timeout=300)
        finally:
            shutil.rmtree(self.root, ignore_errors=True)

    # -- running ----------------------------------------------------------
    def env(self) -> dict:
        e = dict(os.environ)
        e["PYTHONPATH"] = self.pythonpath + ((":" + e["PYTHONPATH"]) if e.get("PYTHONPATH") else "")
        e["PYTHONDONTWRITEBYTECODE"] = "1"
        e.pop("SUBQ_API_KEY", None)
        return e

    def run_tests(self, test_ids: list[str] | None = None) -> dict:
        ids = test_ids if test_ids is not None else self.test_ids
        py = sys.executable or "python3"
        cmd = [py, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--timeout=300",
               *ids] if ids else [py, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
        p = run(cmd, cwd=self.path, timeout=self.timeout, check=False, env=self.env())
        out = (p.stdout or "") + ("\n" + p.stderr if p.stderr else "")
        # drop the pytest-timeout plugin requirement when it is missing
        if "unrecognized arguments: --timeout" in out:
            cmd = [c for c in cmd if not c.startswith("--timeout")]
            p = run(cmd, cwd=self.path, timeout=self.timeout, check=False, env=self.env())
            out = (p.stdout or "") + ("\n" + p.stderr if p.stderr else "")
        summary = [ln for ln in out.splitlines() if ln.strip()][-1:] or [""]
        return {
            "command": " ".join(cmd),
            "exit_code": p.returncode,
            "passed": p.returncode == 0,
            "summary": summary[0][:300],
            "output": out,
        }

    def apply_patch(self, patch: str) -> dict:
        if not patch.strip():
            return {"ok": False, "log": "empty patch"}
        pf = os.path.join(self.root, "fix.patch")
        with open(pf, "w") as fh:
            fh.write(patch if patch.endswith("\n") else patch + "\n")
        check = run(f"git apply -p1 --check --whitespace=nowarn {pf}", cwd=self.path,
                    check=False, timeout=120)
        if check.returncode != 0:
            three = run(f"git apply -p1 --3way --whitespace=nowarn {pf}", cwd=self.path,
                        check=False, timeout=120)
            if three.returncode == 0:
                return {"ok": True, "mode": "3way", "log": (three.stderr or "applied with 3way")[-1500:]}
            from .fuzzy import apply as fuzzy_apply
            ok, log = fuzzy_apply(patch, self.path)
            if ok:
                return {"ok": True, "mode": "fuzzy", "log": log[:1500]}
            return {
                "ok": False,
                "mode": "none",
                "log": ("--check failed:\n" + (check.stderr or "")[-1200:] + "\n--3way:\n"
                        + (three.stderr or "")[-1200:] + "\nfuzzy:\n" + log[:800]),
            }
        applied = run(f"git apply -p1 --whitespace=nowarn {pf}", cwd=self.path,
                      check=False, timeout=120)
        return {"ok": applied.returncode == 0, "mode": "clean",
                "log": (applied.stderr or "")[-2000:] or "patch applied"}

    def diff(self) -> str:
        return run(["git", "-C", self.path, "diff"], check=False, timeout=120).stdout
