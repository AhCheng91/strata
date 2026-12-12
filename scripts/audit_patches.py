"""Grade every finished run's final patch against the repository's whole test suite.

A patch can satisfy the failing test and still break the library. For each run
this applies the patch to a clean worktree at the broken commit, runs the full
suite, and compares the failure set with the same suite before the patch. The
difference is the number of tests the fix breaks that it was not asked about.
"""
from __future__ import annotations

import glob
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from strata import bench  # noqa: E402
from strata.sandbox import Sandbox  # noqa: E402

FAIL_RE = re.compile(r"^(FAILED|ERROR) (\S+)", re.M)


def failures(output: str) -> set[str]:
    return {m.group(2) for m in FAIL_RE.finditer(output)}


def main() -> int:
    out_root = sys.argv[1] if len(sys.argv) > 1 else "bench-out"
    cases = {c["id"]: c for c in bench.load_cases("cases")}
    results = []
    for run_json in sorted(glob.glob(os.path.join(out_root, "*", "*", "run.json"))):
        run_dir = os.path.dirname(run_json)
        arm = os.path.basename(os.path.dirname(run_dir))
        data = json.load(open(run_json))
        if not data.get("rounds"):
            continue
        cid = data["config"].get("name")
        case = cases.get(cid)
        if not case:
            continue
        patch = ""
        for r in reversed(data["rounds"]):
            patch = ((r.get("diagnosis") or {}).get("patch") or "").strip()
            if (r.get("apply") or {}).get("ok"):
                break
        if not patch:
            continue
        sb = Sandbox(case["repo"], case["base"], case["test_patch"])
        try:
            base_full = sb.run_tests(test_ids=[])
            base_fail = failures(base_full["output"])
            sb.reset()
            applied = sb.apply_patch(patch)
            if not applied["ok"]:
                results.append({"case": cid, "arm": arm, "run": run_dir, "applied": False})
                continue
            after_full = sb.run_tests(test_ids=[])
            after_fail = failures(after_full["output"])
            new = sorted(after_fail - base_fail)
            results.append({
                "case": cid, "arm": arm, "run": run_dir, "applied": True,
                "base_failures": len(base_fail), "after_failures": len(after_fail),
                "new_failures": new[:12], "new_failure_count": len(new),
                "after_summary": after_full["summary"],
            })
            print(f"{cid:22s} {arm:8s} new_failures={len(new):3d} after={after_full['summary'][:60]}")
        finally:
            sb.close()
    with open(os.path.join(out_root, "audit.json"), "w") as fh:
        json.dump(results, fh, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
