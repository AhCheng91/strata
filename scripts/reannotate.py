"""Re-check the claims of a finished run against its bundle and refresh the report.

Used after the grounding rules change, and to compute root-cause hits without
spending another request.
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from strata.grounding import verify  # noqa: E402
from strata.ingest import RepoHistory, Tree, build_bundle  # noqa: E402
from strata.report import render_run  # noqa: E402

run_dir = sys.argv[1]
case_path = sys.argv[2] if len(sys.argv) > 2 else ""
with open(os.path.join(run_dir, "run.json")) as fh:
    run = json.load(fh)
case = json.load(open(case_path)) if case_path else {}
repo = case.get("repo") or run["repo"]
hist = RepoHistory(repo, run["base"])
tree = Tree(repo, run["base"])
bundle = build_bundle(repo, hist.head, run["task"], case.get("failure_log", ""),
                      case.get("test_patch", ""), budget_tokens=run["config"]["budget_tokens"],
                      history=hist, tree=tree, mode=run["config"].get("mode", "history"))
for r in run["rounds"]:
    if r.get("diagnosis"):
        r["ledger"] = verify(r["diagnosis"], bundle, hist)
with open(os.path.join(run_dir, "run.json"), "w") as fh:
    json.dump(run, fh, indent=1)
print("re-verified", run_dir, [(r["round"], r["ledger"]["ok"], r["ledger"]["checked"])
                               for r in run["rounds"]])
print(render_run(run_dir))
