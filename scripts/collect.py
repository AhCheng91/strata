"""Collect every finished run under bench-out into rows + a summary table."""
from __future__ import annotations

import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from strata import bench  # noqa: E402

out_root = sys.argv[1] if len(sys.argv) > 1 else "bench-out"
cases = {c["id"]: c for c in bench.load_cases("cases")}
rows = []
for run_json in sorted(glob.glob(os.path.join(out_root, "*", "*", "run.json"))):
    run_dir = os.path.dirname(run_json)
    arm = os.path.basename(os.path.dirname(run_dir))
    data = json.load(open(run_json))
    if not data.get("rounds"):
        continue
    cid = data["config"].get("name") or data.get("repo_name")
    case = cases.get(cid)
    if not case:
        continue
    row = bench.row_from_run(case, arm, run_dir)
    row["case_id"] = cid
    rows.append(row)

# newest run per (case, arm) wins
best = {}
for r in rows:
    key = (r["case"], r["arm"])
    if key not in best or r["out_dir"] > best[key]["out_dir"]:
        best[key] = r
rows = sorted(best.values(), key=lambda r: (r["case"], r["arm"]))
summary = bench.summarise(rows)
print(json.dumps({"rows": rows, "summary": summary, "table": bench.table(summary)}, indent=1))
with open(os.path.join(out_root, "rows.json"), "w") as fh:
    json.dump({"rows": rows, "summary": summary}, fh, indent=1)
