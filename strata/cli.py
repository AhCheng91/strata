"""Command line entry point: python -m strata <command>."""
from __future__ import annotations

import argparse
import json
import os
import sys

from . import bench as bench_mod
from .agent import RunConfig, execute
from .ingest import RepoHistory, Tree, build_bundle
from .report import render_run
from .util import hms, run, sha7


def _failure_from_repo(repo: str, test_ids: list[str], pythonpath: str | None = None) -> str:
    env = dict(os.environ)
    env["PYTHONPATH"] = (pythonpath or ("src:." if os.path.isdir(os.path.join(repo, "src")) else ".")) \
        + ((":" + env["PYTHONPATH"]) if env.get("PYTHONPATH") else "")
    env.pop("SUBQ_API_KEY", None)
    import sys as _sys
    p = run([_sys.executable or "python3", "-m", "pytest", "-q", "-p", "no:cacheprovider", *test_ids],
            cwd=repo, check=False, timeout=900, env=env)
    return (p.stdout or "") + ("\n" + p.stderr if p.stderr else "")


def cmd_fix(args: argparse.Namespace) -> int:
    test_patch = ""
    if args.test_patch:
        with open(args.test_patch) as fh:
            test_patch = fh.read()
    if args.failure_log:
        with open(args.failure_log) as fh:
            failure_log = fh.read()
    else:
        print("running the failing tests to capture their output ...")
        failure_log = _failure_from_repo(args.repo, args.test, args.pythonpath)
    task = args.task or (
        f"{' '.join(args.test) or 'The test suite'} fails on this checkout. Find out what broke, "
        f"when, and why, then return the patch that makes it pass without editing the tests.")
    cfg = RunConfig(repo=args.repo, base=args.base, name=args.name or "", task=task,
                    failure_log=failure_log, test_patch=test_patch, test_ids=args.test,
                    budget_tokens=args.budget, focus_paths=args.focus or [],
                    max_rounds=args.rounds, reasoning_effort=args.effort,
                    out_root=args.out, mode=args.mode, verify=not args.no_verify,
                    cache=args.cache, max_tokens=args.max_tokens)
    result = execute(cfg)
    html = render_run(result["out_dir"])
    print(f"report: {html}")
    return 0 if (result["solved"] or not cfg.verify) else 1


def cmd_index(args: argparse.Namespace) -> int:
    hist = RepoHistory(args.repo, args.base)
    tree = Tree(args.repo, hist.head)
    bundle = build_bundle(args.repo, hist.head, "index probe", "", "", budget_tokens=args.budget,
                          history=hist, tree=tree, mode=args.mode)
    stats = bundle.stats()
    print(json.dumps(stats, indent=1))
    if args.out:
        with open(args.out, "w") as fh:
            fh.write(bundle.text)
        import sys as _s
        print(f"wrote {args.out} ({len(bundle.text):,} chars)", file=_s.stderr)
    return 0


def cmd_mine(args: argparse.Namespace) -> int:
    cases = bench_mod.mine(args.repo, name=args.name, limit=args.limit, since=args.since,
                           out_dir=args.out)
    print(f"mined {len(cases)} cases into {args.out}")
    for c in cases:
        print(f"  {c['id']}  {c['fix_date']}  {c['fix_subject'][:80]}")
    return 0


def cmd_bench(args: argparse.Namespace) -> int:
    cases = bench_mod.load_cases(args.cases)
    only = args.only.split(",") if args.only else None
    result = bench_mod.bench(cases, args.arms.split(","), args.out, max_rounds=args.rounds,
                             budget_tokens=args.budget, reasoning_effort=args.effort,
                             cache=args.cache, only=only)
    print("\n" + bench_mod.table(result["summary"]))
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    print(render_run(args.run))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="strata", description="Git archaeology with a 4M-token memory")
    sub = ap.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("fix", help="read the whole history, diagnose, patch and verify")
    f.add_argument("--repo", required=True)
    f.add_argument("--base", default="HEAD")
    f.add_argument("--name", default="")
    f.add_argument("--test", nargs="*", default=[], help="test ids or files that fail")
    f.add_argument("--test-patch", default="", help="patch that adds the failing tests")
    f.add_argument("--failure-log", default="", help="file with the failing output")
    f.add_argument("--task", default="")
    f.add_argument("--focus", nargs="*", default=[], help="paths whose full history must be included")
    f.add_argument("--budget", type=int, default=3_300_000, help="token budget for the bundle")
    f.add_argument("--rounds", type=int, default=2)
    f.add_argument("--effort", default="high", choices=["low", "high", "max"])
    f.add_argument("--mode", default="history", choices=["history", "tree", "rag"])
    f.add_argument("--out", default="runs")
    f.add_argument("--max-tokens", type=int, default=30000)
    f.add_argument("--pythonpath", default=None)
    f.add_argument("--no-verify", action="store_true")
    f.add_argument("--cache", action="store_true")
    f.set_defaults(func=cmd_fix)

    i = sub.add_parser("index", help="show what one bundle would contain")
    i.add_argument("--repo", required=True)
    i.add_argument("--base", default="HEAD")
    i.add_argument("--budget", type=int, default=3_300_000)
    i.add_argument("--mode", default="history", choices=["history", "tree", "rag"])
    i.add_argument("--out", default="")
    i.set_defaults(func=cmd_index)

    m = sub.add_parser("mine", help="mine real bug cases out of a repository's history")
    m.add_argument("--repo", required=True)
    m.add_argument("--name", default=None)
    m.add_argument("--limit", type=int, default=4)
    m.add_argument("--since", default="2017-01-01")
    m.add_argument("--out", default="cases")
    m.set_defaults(func=cmd_mine)

    b = sub.add_parser("bench", help="run cases across evidence arms")
    b.add_argument("--cases", default="cases")
    b.add_argument("--arms", default="history,rag,tree")
    b.add_argument("--out", default="bench-out")
    b.add_argument("--rounds", type=int, default=2)
    b.add_argument("--budget", type=int, default=3_300_000)
    b.add_argument("--effort", default="high")
    b.add_argument("--only", default="")
    b.add_argument("--cache", action="store_true")
    b.set_defaults(func=cmd_bench)

    r = sub.add_parser("report", help="render report.html for a finished run")
    r.add_argument("--run", required=True)
    r.set_defaults(func=cmd_report)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
