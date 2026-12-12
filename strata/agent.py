"""The agent loop: one enormous read, then patch, run, and read the failure.

Round 1 sends the whole bundle. Every later round appends the real test output
to the same conversation, so the model keeps its first read of the entire
history instead of having it summarised away — the failure mode of every
short-context agent harness.

A run is written to disk after every step and can be resumed with another
round, which keeps each request inside the shell's time budget while the
conversation itself stays whole.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field

from . import prompts
from .grounding import verify
from .ingest import Bundle, RepoHistory, Tree, build_bundle
from .savant import Savant
from .util import Clock, extract_json, hms, slugify


@dataclass
class RunConfig:
    repo: str
    base: str = "HEAD"
    name: str = ""
    task: str = ""
    failure_log: str = ""
    test_patch: str = ""
    test_ids: list[str] = field(default_factory=list)
    budget_tokens: int = 3_300_000
    focus_paths: list[str] = field(default_factory=list)
    max_rounds: int = 2
    reasoning_effort: str = "high"
    out_root: str = "runs"
    mode: str = "history"
    verify: bool = True
    cache: bool = False
    max_tokens: int = 30000
    note: str = ""


def _run_dir(cfg: RunConfig) -> str:
    name = cfg.name or os.path.basename(os.path.abspath(cfg.repo))
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    path = os.path.join(cfg.out_root, f"{stamp}-{slugify(name)}")
    os.makedirs(path, exist_ok=True)
    return path


def _messages_so_far(bundle_text: str, rounds: list[dict]) -> list[dict]:
    msgs = [{"role": "system", "content": prompts.SYSTEM},
            {"role": "user", "content": bundle_text}]
    for r in rounds:
        msgs.append({"role": "assistant", "content": r["raw"]})
        if r.get("test") is not None:
            msgs.append({"role": "user", "content": prompts.repair_text(
                r["round"], (r.get("apply") or {}).get("log", ""),
                (r.get("test") or {}).get("output", ""),
                bool((r.get("test") or {}).get("passed")))})
    return msgs


def execute(cfg: RunConfig, resume_dir: str | None = None, rounds_in_call: int | None = None) -> dict:
    out = resume_dir or _run_dir(cfg)
    clock = Clock()

    if resume_dir:
        with open(os.path.join(out, "run.json")) as fh:
            result = json.load(fh)
        with open(os.path.join(out, "bundle.txt")) as fh:
            bundle_text = fh.read()
        with open(os.path.join(out, "stats.json")) as fh:
            stats = json.load(fh)
        rounds = result["rounds"]
        bundle = None
        hist = RepoHistory(cfg.repo, result["base"])
        print(f"resuming {out}: {len(rounds)} round(s) done", flush=True)
    else:
        hist = RepoHistory(cfg.repo, cfg.base)
        base_sha = hist.head
        tree = Tree(cfg.repo, base_sha)
        bundle: Bundle = build_bundle(
            repo=cfg.repo, base=base_sha, task=cfg.task, failure_log=cfg.failure_log,
            test_patch=cfg.test_patch, name=cfg.name or os.path.basename(os.path.abspath(cfg.repo)),
            budget_tokens=cfg.budget_tokens, focus_paths=cfg.focus_paths,
            history=hist, tree=tree, mode=cfg.mode)
        base_sha_used = base_sha
        stats = bundle.stats()
        stats["mode"] = cfg.mode
        bundle_text = bundle.text
        print(f"bundle: {stats['commits_included']:,}/{stats['commits_total']:,} commits, "
              f"{stats['files']:,} files, ~{stats['est_tokens']:,} tokens, "
              f"{len(bundle_text):,} chars", flush=True)
        with open(os.path.join(out, "bundle.txt"), "w") as fh:
            fh.write(bundle_text)
        with open(os.path.join(out, "task.txt"), "w") as fh:
            fh.write(cfg.task)
        with open(os.path.join(out, "failure.log"), "w") as fh:
            fh.write(cfg.failure_log)
        with open(os.path.join(out, "stats.json"), "w") as fh:
            json.dump(stats, fh, indent=1)
        rounds = []
        result = {
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "repo": os.path.abspath(cfg.repo), "repo_name": stats["name"],
            "base": base_sha_used, "task": cfg.task, "note": cfg.note,
            "config": asdict(cfg), "stats": stats, "usage": {}, "request_log": [],
            "rounds": [], "solved": False, "elapsed_seconds": 0, "out_dir": out,
        }

    base_sha_used = result["base"]
    if cfg.verify and not cfg.test_patch:
        from .util import git, run as _run
        wt = _run(["git", "-C", cfg.repo, "diff", "HEAD"], check=False).stdout
        if wt.strip():
            cfg.test_patch = wt
            print(f"  using the working tree's own changes as the failing-test patch "
                  f"({len(wt.splitlines())} lines)", flush=True)
    savant = Savant(reasoning_effort=cfg.reasoning_effort,
                    cache_dir=os.path.join(out, "cache") if cfg.cache else None)
    msgs = _messages_so_far(bundle_text, rounds)
    started_round = len(rounds) + 1
    cap = rounds_in_call or 10
    sandbox = None
    try:
        if cfg.verify:
            from .sandbox import Sandbox
            sandbox = Sandbox(cfg.repo, base_sha_used, cfg.test_patch, cfg.test_ids)
            if "pre_failure" not in stats:
                pre = sandbox.run_tests()
                stats["pre_failure"] = {"passed": pre["passed"], "summary": pre["summary"],
                                        "output": pre["output"][-20000:]}
                print(f"  broken state: {pre['summary'][:100]}", flush=True)

        for r in range(started_round, min(cfg.max_rounds, started_round + cap - 1) + 1):
            print(f"round {r}: asking Savant (turn {len(msgs[-1]['content']):,} chars)", flush=True)
            reply = savant.chat(msgs, max_tokens=cfg.max_tokens,
                                schema=prompts.diagnosis_schema(), schema_name="strata_diagnosis",
                                session_id=os.path.basename(out))
            raw = reply.content
            diag, parse_err = {}, ""
            try:
                diag = extract_json(raw)
            except Exception as exc:  # noqa: BLE001
                parse_err = str(exc)
            if not diag and reply.finish_reason == "length":
                reply = savant.chat(msgs, max_tokens=cfg.max_tokens * 2,
                                    schema=prompts.diagnosis_schema(),
                                    schema_name="strata_diagnosis",
                                    session_id=os.path.basename(out))
                raw = reply.content
                try:
                    diag = extract_json(raw)
                    parse_err = ""
                except Exception as exc:  # noqa: BLE001
                    parse_err = str(exc)
            ledger = (verify(diag, bundle, hist) if diag else
                      {"claims": [], "checked": 0, "ok": 0, "ratio": 0, "citations_in_bundle": 0})
            record = {
                "round": r, "usage": reply.usage, "seconds": round(reply.seconds, 1),
                "finish_reason": reply.finish_reason, "reasoning_chars": len(reply.reasoning),
                "reasoning_excerpt": reply.reasoning[:4000], "raw": raw,
                "parse_error": parse_err, "diagnosis": diag, "ledger": ledger,
            }
            if sandbox and diag:
                sandbox.reset()
                applied = sandbox.apply_patch(diag.get("patch", ""))
                record["apply"] = applied
                test_result = (sandbox.run_tests() if applied["ok"] else
                               {"passed": False, "summary": "patch did not apply",
                                "output": applied["log"], "exit_code": -1})
                record["test"] = test_result
                record["diff"] = sandbox.diff()
                print(f"  apply: {'clean' if applied['ok'] else 'FAILED'} · "
                      f"tests: {test_result.get('summary','')[:100]}", flush=True)
                if test_result.get("passed"):
                    rounds.append(record)
                    result["solved"] = True
                    break
            rounds.append(record)
            msgs = _messages_so_far(bundle_text, rounds)
            result["rounds"] = rounds
            result["stats"] = stats
            result["usage"] = savant.usage.as_dict()
            result["request_log"] = savant.log
            result["elapsed_seconds"] = round(clock.t(), 1)
            with open(os.path.join(out, "run.json"), "w") as fh:
                json.dump(result, fh, indent=1)
            if not sandbox:
                break
    finally:
        if sandbox is not None:
            sandbox.close()

    result["rounds"] = rounds
    result["stats"] = stats
    result["usage"] = savant.usage.as_dict() if savant.usage.requests else result.get("usage", {})
    result["request_log"] = savant.log or result.get("request_log", [])
    result["elapsed_seconds"] = round(clock.t(), 1)
    if len(rounds) >= cfg.max_rounds:
        result["finished"] = True
    with open(os.path.join(out, "run.json"), "w") as fh:
        json.dump(result, fh, indent=1)
    _print_summary(result, out, clock)
    return result


def _print_summary(result: dict, out: str, clock) -> None:
    rounds = result["rounds"]
    last = rounds[-1] if rounds else {}
    diag = (last.get("diagnosis") or {})
    led = last.get("ledger") or {}
    test = last.get("test") or {}
    usage = result.get("usage") or {}
    rule = "─" * 68
    print("\n" + rule, flush=True)
    if diag.get("summary"):
        rc = (diag.get("root_cause_commits") or [{}])[0]
        tag = rc.get("resolved_tag") or rc.get("commit") or "—"
        print(f"  root cause   {tag}  {rc.get('date','')}  {rc.get('why','')[:90]}", flush=True)
        print(f"  confidence   {float(diag.get('confidence') or 0):.2f}", flush=True)
    files = []
    for m in __import__("re").finditer(r"^diff --git a/.+? b/(.+)$", diag.get("patch") or "", __import__("re").M):
        files.append(m.group(1))
    print(f"  patch        {len(files)} file(s): {', '.join(files)[:90]}", flush=True)
    print(f"  evidence     {led.get('ok', 0)}/{led.get('checked', 0)} claims checked against the bundle",
          flush=True)
    print(f"  tests        {test.get('summary', 'not run')}", flush=True)
    print(f"  tokens       {usage.get('prompt_tokens', 0):,} in / {usage.get('completion_tokens', 0):,} out"
          f" over {usage.get('requests', 0)} request(s)", flush=True)
    print(f"  time         {hms(clock.t())}   solved={result['solved']}", flush=True)
    print(f"  run          {out}", flush=True)
    print(rule, flush=True)
