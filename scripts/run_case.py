"""Run one mined case through one evidence arm. Used by the bench and by hand."""
import argparse, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from strata import bench

ap = argparse.ArgumentParser()
ap.add_argument("case")
ap.add_argument("arm", nargs="?", default="history")
ap.add_argument("--rounds", type=int, default=2)
ap.add_argument("--budget", type=int, default=3_300_000)
ap.add_argument("--effort", default="high")
ap.add_argument("--out", default="bench-out")
a = ap.parse_args()
case = json.load(open(os.path.join("cases", a.case + ".json")))
row = bench.run_arm(case, a.arm, a.out, max_rounds=a.rounds, budget_tokens=a.budget,
                    reasoning_effort=a.effort)
print(json.dumps(row, indent=1))
