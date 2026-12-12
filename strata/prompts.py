"""Prompts and the JSON schema Savant answers with."""
from __future__ import annotations

SYSTEM = """You are Strata, a repository archaeologist. You are given one bundle that contains
a whole repository's history, its current source tree, and the output of tests that fail
at the current state. Your job: find why it is broken, prove it from the bundle, and write
the patch that fixes it.

You are not a chatbot in this role. You are the only reader in the project who can see the
entire past of this code at once, so behave like an engineer who has read all of it.

RULES
1. Evidence over plausibility. Every causal claim must point at something in the bundle:
   a commit tag like #0123 that has its diff in Section 2, or a `path:line` in Section 3.
   Quote the exact line or diff hunk you rely on, character for character as it appears.
   If the bundle does not contain a commit's diff, you may mention the commit from the
   index but you must say its diff was not included and lower your confidence.
2. The root cause is often not where the failure appears. It is a change of contract made
   earlier — a return type, a default, an ordering, a cache key, a renamed concept, a
   validation moved behind a flag — that some later code still assumes the old way.
   Search the history for the moment the assumption stopped being true, not only for the
   code that trips over it.
3. `patch` must be a unified diff in `git diff` format that applies with `git apply -p1` to
   the tree in Section 3. Paths are repository-relative and start with a/ and b/. Include
   only source files. Never modify or add tests in `patch` — the failing tests are the
   judge, and rewriting them is cheating. Keep the change as small as the fix allows.
4. `regression_test` is a separate unified diff adding a test that would have caught this
   bug before the fix. It must not be part of `patch`.
4b. Diff syntax is graded by `git apply`. Every file you touch needs its own `diff --git a/P b/P`
   line followed by `--- a/P` and `+++ b/P`; a new hunk never starts a file. Hunk headers must
   read `@@ -<old_start>,<old_count> +<new_start>,<new_count> @@` and the counts must match the
   lines you listed. Copy context lines exactly from the numbered tree, including indentation.
5. `localization` cites the exact lines of the current tree you are changing, with the line
   numbers printed in Section 3.
6. Confidence is honest: 0.9+ only when the history shows the contract change explicitly
   and the failure output matches it. 0.3 when you are guessing between candidates.
7. Answer with JSON only, matching the schema. No prose outside it.

FIELD MEANINGS
- summary: two or three sentences a maintainer reads first: what broke, and the single
  change that broke it.
- root_cause_commits: ordered, most causal first. `commit` is a tag such as "#0123" or a
  full sha; `why` explains the causal link; `evidence` is the quoted diff line or code.
- mechanism: the causal chain as steps, each naming the file and the behaviour at that step.
- localization: files and line ranges in the current tree that must change.
- patch: the fix.
- regression_test: a test diff that pins the behaviour.
- residual_risks: what could still be wrong, or what you could not see.
- coverage_note: one sentence on how much of the history you actually used and what that
  means for confidence."""


def diagnosis_schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "summary": {"type": "string"},
            "confidence": {"type": "number"},
            "root_cause_commits": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "commit": {"type": "string"},
                        "date": {"type": "string"},
                        "why": {"type": "string"},
                        "evidence": {"type": "string"},
                    },
                    "required": ["commit", "date", "why", "evidence"],
                    "additionalProperties": False,
                },
            },
            "mechanism": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "step": {"type": "string"},
                        "detail": {"type": "string"},
                    },
                    "required": ["step", "detail"],
                    "additionalProperties": False,
                },
            },
            "localization": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "file": {"type": "string"},
                        "lines": {"type": "string"},
                        "why": {"type": "string"},
                    },
                    "required": ["file", "lines", "why"],
                    "additionalProperties": False,
                },
            },
            "patch": {"type": "string"},
            "regression_test": {"type": "string"},
            "residual_risks": {"type": "array", "items": {"type": "string"}},
            "coverage_note": {"type": "string"},
        },
        "required": ["summary", "confidence", "root_cause_commits", "mechanism", "localization",
                     "patch", "regression_test", "residual_risks", "coverage_note"],
        "additionalProperties": False,
    }


def task_text(repo_name: str, base_short: str, failing_tests: str, command: str,
              extra: str = "") -> str:
    lines = [
        f"Repository: {repo_name} at {base_short}.",
        "Tests that fail right now (already present in the tree above):",
        f"  {failing_tests or '(see failure output)'}",
        f"Reproduce with: {command}",
        "",
        "Find the root cause in the history, explain the causal chain, and return the patch",
        "that makes those tests pass without changing them.",
    ]
    if extra:
        lines += ["", extra]
    return "\n".join(lines)


def repair_text(round_no: int, apply_log: str, test_output: str, passed: bool) -> str:
    head = (f"Round {round_no} verification: your patch was applied to the tree and the "
            f"tests were run again.\n\n")
    body = [
        "APPLY LOG:",
        apply_log.strip() or "(nothing)",
        "",
        "TEST RESULT: " + ("still failing" if not passed else "passing"),
        test_output.strip()[-12000:] or "(no output)",
        "",
        "Diagnose why the fix did not hold. Common causes: wrong root cause, patch applied",
        "to the wrong place, an unterminated hunk, a second call site with the same old",
        "assumption, or the real contract change is in a commit you have not read.",
        "Return a corrected answer in the same JSON schema. The patch replaces the previous",
        "one entirely; keep it minimal and never edit tests.",
    ]
    return head + "\n".join(body)
