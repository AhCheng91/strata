"""Mine real bugs out of a repository's own history, then grade Strata on them.

The benchmark is not written by hand. For a commit C that fixes a bug and adds
a test for it, the parent C^ is the broken state and C's test diff is the
failing test. If the test fails at C^ and passes at C, the case is real: the
bug existed, a maintainer fixed it, and nothing about the answer leaks into
the prompt except the test that describes the symptom.

That gives an honest scoreboard for the one claim that matters here — does
reading the whole history beat reading a retrieved slice of the current code?
Same model, same schema, same repair loop; only the evidence changes.
"""
from __future__ import annotations

import json
import os
import re
import time

from .agent import RunConfig, execute
from .sandbox import Sandbox
from .util import git, run, sha7, slugify

FIX_RE = re.compile(r"\b(fix|fixed|fixes|bug|regression|broken|wrong|incorrect|crash|oops|"
                    r"should not|no longer|instead of)\b", re.I)
TEST_ADD_RE = re.compile(r"^\+\s*(async\s+)?def test_", re.M)
DOC_EXT = {".rst", ".md", ".txt", ".toml", ".cfg", ".ini", ".yml", ".yaml", ".json",
           ".png", ".svg", ".jpg", ".lock"}


def _is_test(path: str) -> bool:
    p = "/" + path.lower()
    return "/tests/" in p or "/test/" in p or os.path.basename(p).startswith("test_") \
        or os.path.basename(p).endswith("_test.py")


def _is_doc(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in DOC_EXT or path.startswith(("docs/", "doc/"))


def commits(repo: str, since: str = "2017-01-01") -> list[dict]:
    out = git(repo, "log", "--no-merges", f"--since={since}", "--date=short",
              "--format=%H%x02%ad%x02%s")
    items = []
    for line in out.splitlines():
        parts = line.split("\x02")
        if len(parts) >= 3:
            items.append({"sha": parts[0], "date": parts[1], "subject": parts[2]})
    return items


def mine(repo: str, name: str | None = None, limit: int = 5, since: str = "2017-01-01",
         out_dir: str = "cases", max_test_files: int = 3, max_src_files: int = 8,
         verbose: bool = True) -> list[dict]:
    repo = os.path.abspath(repo)
    name = name or os.path.basename(repo)
    os.makedirs(out_dir, exist_ok=True)
    cases: list[dict] = []

    for c in commits(repo, since):
        if len(cases) >= limit:
            break
        if not FIX_RE.search(c["subject"]):
            continue
        changed = [f for f in git(repo, "show", "--name-only", "--format=", c["sha"]).splitlines() if f]
        test_files = [f for f in changed if _is_test(f)]
        src_files = [f for f in changed if not _is_test(f) and not _is_doc(f)]
        if not test_files or not src_files:
            continue
        if len(test_files) > max_test_files or len(src_files) > max_src_files:
            continue
        try:
            base = git(repo, "rev-parse", f"{c['sha']}^").strip()
            test_patch = git(repo, "diff", base, c["sha"], "--", *test_files)
            fix_patch = git(repo, "diff", base, c["sha"], "--", *src_files)
        except RuntimeError:
            continue
        if not TEST_ADD_RE.search(test_patch):
            continue

        if verbose:
            print(f"  check {sha7(c['sha'])} {c['date']} {c['subject'][:70]}")
        sandbox = None
        try:
            sandbox = Sandbox(repo, base, test_patch, test_files)
            before = sandbox.run_tests()
            if before["passed"]:
                if verbose:
                    print("    · tests pass at parent, not a bug")
                continue
            applied = sandbox.apply_patch(fix_patch)
            if not applied["ok"]:
                if verbose:
                    print("    · the real fix does not apply cleanly, skipping")
                continue
            after = sandbox.run_tests()
            if not after["passed"]:
                if verbose:
                    print("    · the real fix does not make those tests pass, skipping")
                continue
            case = {
                "id": f"{slugify(name)}-{sha7(c['sha'])}",
                "repo": repo,
                "repo_name": name,
                "fix_commit": c["sha"],
                "fix_date": c["date"],
                "fix_subject": c["subject"],
                "base": base,
                "base_short": sha7(base),
                "test_files": test_files,
                "src_files": src_files,
                "test_patch": test_patch,
                "fix_patch": fix_patch,
                "failure_log": before["output"][-20000:],
                "mined_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "honesty": "fix_patch is held back from the model and is used only for scoring",
            }
            path = os.path.join(out_dir, f"{case['id']}.json")
            with open(path, "w") as fh:
                json.dump(case, fh, indent=1)
            cases.append(case)
            if verbose:
                print(f"    ✓ case {case['id']}: {before['summary'][:80]}")
        except Exception as exc:  # noqa: BLE001
            if verbose:
                print(f"    · error: {exc}")
        finally:
            if sandbox is not None:
                sandbox.close()
    return cases


def load_cases(path_or_dir: str) -> list[dict]:
    if os.path.isdir(path_or_dir):
        out = []
        for name in sorted(os.listdir(path_or_dir)):
            if name.endswith(".json"):
                with open(os.path.join(path_or_dir, name)) as fh:
                    out.append(json.load(fh))
        return out
    with open(path_or_dir) as fh:
        data = json.load(fh)
    return data if isinstance(data, list) else [data]


def _task_for(case: dict) -> str:
    tests = " ".join(case["test_files"])
    return (f"`{tests}` fails on this checkout. The failing tests were added by the "
            f"repository's own bug report and must not be edited. Find out what broke, when, "
            f"and why, then return the patch that makes them pass.")


def make_cfg(case: dict, arm: str, out_root: str, max_rounds: int = 2,
             budget_tokens: int = 3_300_000, reasoning_effort: str = "high",
             cache: bool = False) -> RunConfig:
    return RunConfig(
        repo=case["repo"], base=case["base"], name=case["id"],
        task=_task_for(case), failure_log=case["failure_log"], test_patch=case["test_patch"],
        test_ids=case["test_files"], budget_tokens=budget_tokens,
        focus_paths=[os.path.dirname(f) + "/" for f in case["src_files"][:3]],
        max_rounds=max_rounds, reasoning_effort=reasoning_effort,
        out_root=os.path.join(out_root, arm), mode=arm if arm in ("tree", "rag") else "history",
        verify=True, cache=cache, note=case.get("fix_subject", ""))


def row_from_run(case: dict, arm: str, run_dir: str) -> dict:
    with open(os.path.join(run_dir, "run.json")) as fh:
        result = json.load(fh)
    last = result["rounds"][-1] if result["rounds"] else {}
    diag = last.get("diagnosis") or {}
    patch_files = []
    for m in re.finditer(r"^diff --git a/.+? b/(.+)$", diag.get("patch") or "", re.M):
        patch_files.append(m.group(1))
    truth = set(case.get("src_files") or [])
    overlap = len(set(patch_files) & truth) / len(truth) if truth else 0.0
    root = (case.get("root_commit") or "")[:7]
    cited = []
    for rc in diag.get("root_cause_commits", []):
        for key in ("resolved_sha", "commit"):
            v = str(rc.get(key) or "").strip().lstrip("#")
            if v:
                cited.append(v)
    rc_hit = bool(root) and any(c[:7] == root for c in cited if len(c) >= 7)
    rc_proven = bool(root) and any(
        str(rc.get("resolved_sha") or "")[:7] == root and rc.get("proven")
        for rc in diag.get("root_cause_commits", []))
    return {
        "case": case["id"], "arm": arm, "solved": result["solved"],
        "rounds": len(result["rounds"]),
        "prompt_tokens": (result.get("usage") or {}).get("prompt_tokens", 0),
        "completion_tokens": (result.get("usage") or {}).get("completion_tokens", 0),
        "total_tokens": (result.get("usage") or {}).get("total_tokens", 0),
        "seconds": result["elapsed_seconds"],
        "ledger_ratio": (last.get("ledger") or {}).get("ratio", 0),
        "file_overlap": round(overlap, 2), "patch_files": patch_files,
        "rc_hit": rc_hit, "rc_proven": rc_proven, "root_commit": root,
        "root_date": case.get("root_date", ""),
        "truth_files": sorted(truth), "out_dir": run_dir,
        "confidence": diag.get("confidence"),
        "summary": (diag.get("summary") or "")[:600],
        "test_summary": (last.get("test") or {}).get("summary", ""),
        "commits_included": result["stats"]["commits_included"],
        "commits_total": result["stats"]["commits_total"],
        "coverage": result["stats"]["coverage"],
        "est_tokens": result["stats"]["est_tokens"],
        "finished": result.get("finished", result["solved"]),
    }


def run_arm(case: dict, arm: str, out_root: str, max_rounds: int = 2,
            budget_tokens: int = 3_300_000, verify: bool = True,
            reasoning_effort: str = "high", cache: bool = False) -> dict:
    """Run one case end to end in a single process (small arms only)."""
    cfg = make_cfg(case, arm, out_root, max_rounds, budget_tokens, reasoning_effort, cache)
    result = execute(cfg)
    while not result["solved"] and len(result["rounds"]) < max_rounds:
        result = execute(cfg, resume_dir=result["out_dir"], rounds_in_call=1)
    return row_from_run(case, arm, result["out_dir"])


def bench(cases: list[dict], arms: list[str], out_root: str, max_rounds: int = 2,
          budget_tokens: int = 3_300_000, reasoning_effort: str = "high",
          cache: bool = False, only: list[str] | None = None) -> dict:
    rows = []
    for case in cases:
        if only and case["id"] not in only:
            continue
        for arm in arms:
            print(f"\n== {case['id']} · {arm} ==")
            try:
                rows.append(run_arm(case, arm, out_root, max_rounds=max_rounds,
                                    budget_tokens=budget_tokens,
                                    reasoning_effort=reasoning_effort, cache=cache))
            except Exception as exc:  # noqa: BLE001
                print(f"  !! {exc}")
                rows.append({"case": case["id"], "arm": arm, "solved": False, "error": str(exc)})
            with open(os.path.join(out_root, "bench.json"), "w") as fh:
                json.dump(rows, fh, indent=1)
    summary = summarise(rows)
    with open(os.path.join(out_root, "bench.json"), "w") as fh:
        json.dump({"rows": rows, "summary": summary}, fh, indent=1)
    return {"rows": rows, "summary": summary}


def summarise(rows: list[dict]) -> dict:
    by_arm: dict[str, dict] = {}
    for r in rows:
        a = by_arm.setdefault(r["arm"], {"cases": 0, "solved": 0, "tokens": 0, "seconds": 0,
                                        "overlap": 0.0, "ledger": 0.0, "rc_hit": 0,
                                        "rc_proven": 0})
        a["cases"] += 1
        a["solved"] += 1 if r.get("solved") else 0
        a["tokens"] += r.get("prompt_tokens") or 0
        a["seconds"] += r.get("seconds") or 0
        a["overlap"] += r.get("file_overlap") or 0
        a["ledger"] += r.get("ledger_ratio") or 0
        a["rc_hit"] += 1 if r.get("rc_hit") else 0
        a["rc_proven"] += 1 if r.get("rc_proven") else 0
    for a in by_arm.values():
        n = max(1, a["cases"])
        a["rate"] = round(a["solved"] / n, 3)
        a["overlap"] = round(a["overlap"] / n, 2)
        a["ledger"] = round(a["ledger"] / n, 2)
    return by_arm


def table(summary: dict) -> str:
    lines = ["| arm | patch passes the tests | right commit | and quotes its diff | "
             "avg prompt tokens |",
             "| --- | --- | --- | --- | --- |"]
    for arm, a in summary.items():
        lines.append(f"| {arm} | {a['solved']}/{a['cases']} ({a['rate']:.0%}) | "
                     f"{a['rc_hit']}/{a['cases']} | {a['rc_proven']}/{a['cases']} | "
                     f"{a['tokens'] // max(1, a['cases']):,} |")
    return "\n".join(lines)
