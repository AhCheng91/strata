"""Advance the benchmark by exactly one model round, then exit.

One round can take minutes, which is longer than a single shell call is allowed
to live, so the bench is driven step by step: each call picks up the next
unfinished (case, arm) pair, runs one round, and records it. The conversation
of a half-finished run is rebuilt from its own run.json, so nothing is lost
between calls.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from strata import bench  # noqa: E402
from strata.agent import execute  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", default="cases")
    ap.add_argument("--arms", default="history,rag,tree")
    ap.add_argument("--out", default="bench-out")
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--budget", type=int, default=3_300_000)
    ap.add_argument("--effort", default="high")
    ap.add_argument("--only", default="")
    ap.add_argument("--ignore", default="")
    ap.add_argument("--state", default="")
    a = ap.parse_args()

    cases = {c["id"]: c for c in bench.load_cases(a.cases)}
    arms = a.arms.split(",")
    only = set(a.only.split(",")) if a.only else set(cases)
    ignore = set(a.ignore.split(",")) if a.ignore else set()
    state_path = a.state or os.path.join(a.out, "state.json")
    state = json.load(open(state_path)) if os.path.exists(state_path) else {"items": []}

    def key(cid: str, arm: str) -> tuple[str, str]:
        return (cid, arm)

    items = {(i["case"], i["arm"]): i for i in state["items"]}
    order = []
    for cid in cases:
        if cid not in only or cid in ignore:
            continue
        for arm in arms:
            order.append(key(cid, arm))

    # one step: the first unfinished item that no other worker holds
    for k in order:
        item = items.get(k)
        if item and item.get("done"):
            continue
        lock = os.path.join(a.out, f".lock-{k[0]}-{k[1]}")
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
        except FileExistsError:
            try:
                age = time.time() - os.path.getmtime(lock)
            except OSError:
                age = 0
            if age < 5400:
                continue
            os.unlink(lock)
        cid, arm = k
        case = cases[cid]
        cfg = bench.make_cfg(case, arm, a.out, a.rounds, a.budget, a.effort)
        if not item or not item.get("run_dir"):
            print(f"[{cid} · {arm}] round 1", flush=True)
            result = execute(cfg)
            item = {"case": cid, "arm": arm, "run_dir": result["out_dir"], "rounds": 0,
                    "done": False}
            state["items"] = [i for i in state["items"] if (i["case"], i["arm"]) != k] + [item]
            items[k] = item
        else:
            print(f"[{cid} · {arm}] round {item['rounds'] + 1}", flush=True)
            result = execute(cfg, resume_dir=item["run_dir"], rounds_in_call=1)
        with open(os.path.join(item["run_dir"], "run.json")) as fh:
            rj = json.load(fh)
        item["rounds"] = len(rj["rounds"])
        item["solved"] = rj["solved"]
        item["done"] = bool(rj["solved"] or len(rj["rounds"]) >= a.rounds
                            or rj["rounds"][-1].get("parse_error") and not rj["rounds"][-1].get("diagnosis")
                            or len(rj["rounds"]) >= 1 and not rj["rounds"][-1].get("test"))
        item["row"] = bench.row_from_run(case, arm, item["run_dir"])
        with open(state_path, "w") as fh:
            json.dump(state, fh, indent=1)
        print(f"  -> run {item['run_dir']} solved={item['solved']} done={item['done']}", flush=True)
        try:
            os.unlink(lock)
        except OSError:
            pass
        return 0

    # everything done: write the table
    rows = [i["row"] for i in state["items"] if i.get("row")]
    summary = bench.summarise(rows)
    with open(os.path.join(a.out, "bench.json"), "w") as fh:
        json.dump({"rows": rows, "summary": summary}, fh, indent=1)
    print("all done")
    print(bench.table(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
