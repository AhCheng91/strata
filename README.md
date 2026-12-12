# Strata

**Git archaeology with a 4M-token memory.** Strata reads a repository's *entire commit history* —
every diff, every message, every date — together with the current source tree and the output of the
tests that fail right now, in **one SubQ Savant request**. Then it names the commit that broke the
code, explains the causal chain, writes the patch, and proves it by applying the patch and running
the repository's own test suite. If the patch fails, the real failure goes back into the same
conversation and it tries again — no summarising, no eviction, no retrieval.

Built for **The Contextmaxxing Competition** (SubQ Savant); it fits both *Best Coding Application* and
*Best Agent Workflow*.

```
$ strata fix --repo ~/src/packaging --test tests/test_markers.py
bundle: 1,104/1,104 commits · 127 files · 2.9M tokens · 7.5M chars
  broken state: 4 failed, 2420 passed
round 1: asking Savant  →  2,283,536 prompt tokens, 18,988 out, 340s
  apply: FAILED · tests: patch did not apply
round 2: asking Savant  →  2,285,834 prompt tokens, 16,898 out, 241s
  apply: clean · tests: 2424 passed
```

## The demo (104 s)

[`docs/demo.mp4`](docs/demo.mp4) — a real run, recorded on the machine: the index step, the 2.28M-token
request streaming for eight minutes, a first patch that still leaves a test failing, the second round
that makes all 2,424 tests pass, then the report it produces.

[![terminal](docs/img/terminal.png)](docs/demo.mp4)

![report](docs/img/report.png)

---

## The problem this exists for

A failing test tells you *where* the code is wrong. It almost never tells you *why* it is wrong, and
the reason is usually not in the file you are looking at. It is a decision made months earlier:
a default that changed, a return type that stopped being a list, a cache key that gained a field,
a function that was rewritten with a new invariant. The code that trips over the old assumption is
still faithful to the contract it was written against.

Retrieval cannot find that. Embeddings and grep rank by similarity to the *symptom*. The commit that
introduced the bug usually shares no identifiers, no strings, no file, and no vocabulary with the
failure — it is a change of meaning, not of words. So a short-context assistant reads the five files
near the traceback and patches the symptom. Sometimes that even works. When it does not, the same bug
comes back three releases later, because nobody could see the decision it violated.

Strata attacks exactly that gap: it puts the *whole past* of the repository in front of the model in
one request, and then makes the model prove its story with citations that are checked mechanically.

## How Strata uses SubQ Savant

| | |
|---|---|
| Model | `subq-savant-1.4` (4M-token window) |
| Endpoint | `POST https://api.subq.ai/v1/chat/completions` (OpenAI-compatible), streamed |
| Structured output | `response_format: json_schema`, `strict: true` — every answer is a typed object |
| Reasoning | `reasoning_effort: high` (the default), reasoning kept in the record, not thrown away |
| Cache | `prompt_cache_key` = run id, so round 2 of a repair re-reads the same 2.28M-token prefix from cache |
| Scale actually run | 2.28M prompt tokens in a single request, 4.6M tokens across the two rounds of one fix |

The core call is one request that contains:

1. **Section 1 — commit index.** Every commit in the repository, oldest first: id, date, sha, subject.
   Commits whose diff is present are marked `+`.
2. **Section 2 — history with full diffs.** Chronological, complete unified diffs, messages, authors.
3. **Section 3 — current tree.** Every text file at the broken commit, line-numbered so citations map
   onto real lines.
4. **Section 4 — the failing test patch** (already applied; the model is forbidden to touch tests).
5. **Section 5 — the failure output** produced by running them.

The bundle is budgeted, never silently truncated: whatever does not fit is printed as a coverage note
("956 commits between 2014-04-24 and 2019-08-01 have index entries but no diffs"), and every report
shows the exact coverage. On `packaging`, the answer is 1,104 of 1,104 commits — the repository's
entire life, from the first commit on 2014-05-15 to the base commit on 2026-11-11.

## Does the whole history actually buy anything?

We measured it instead of asserting it. Four real bugs, mined from the histories of `packaging` and
`click`, three evidence arms, same model (`subq-savant-1.4`), same system prompt, same JSON schema,
same two-round repair loop. Only the evidence changes:

| arm | patch passes the tests | names the commit that broke it | and quotes that commit's diff | avg prompt tokens |
| --- | --- | --- | --- | --- |
| **history** | **4/4 (100%)** | **3/4** | **2/4** | 2,955,136 |
| tree only | 3/4 (75%) | 2/4 | 0/4 | 796,088 |
| retrieval (~40k tokens) | 3/4 (75%) | 0/4 | 0/4 | 63,193 |

Read honestly:

- **Patching is not where the difference is.** A strong retriever fixes three of the four bugs by
  itself. If all you want is a green test, retrieval is enough, and we would rather report that than
  pretend otherwise.
- **The answer is.** Asked which change introduced the bug, the history arm is right 3/4; retrieval is
  right 0/4 — it has no commits to point at. The tree-only arm guesses 2/4 from commit *subjects* in
  the index, which is a real signal (good commit hygiene helps) but it cannot show the change, and it
  failed the one bug whose fix had to respect the earlier decision.
- **Provenance is only possible with the diffs.** The history arm can quote the exact line the
  introducing commit added (2/4 strictly; the others quote the current file, which proves nothing
  about a commit). No history, no provenance.
- **The cost is real.** 2.96M prompt tokens per bug on average, against 63k for retrieval.

So the honest claim is narrow and, we think, more interesting than "RAG is bad": long context buys the
part of the job nobody else can do — knowing **what you are changing and why it was built that way**,
and being able to show your work.

The case that says it best is the hero run: `packaging` #1510 fails in `Marker.__str__`; the change
that caused it is `#0860` (PR #1146), seven months earlier, which introduced `Marker.__and__`.
Retrieval sees the symptom; only the history shows the decision.

## The benchmark: real bugs, mined from history, graded by the repository

Hand-written benchmarks flatter whoever writes them. Strata's benchmark builds itself out of a
repository's own history:

1. Find a commit `C` that fixes a bug and adds a test for it.
2. The parent `C^` is the broken state. `C`'s test diff is the failing test.
3. Validate: the test **fails at `C^`** and **passes at `C`** with the real fix. If either check
   fails, the case is thrown away.
4. Ground truth for the root cause is `git blame` at `C^` over the exact lines the real fix removed:
   the commit blamed for most of them is the change that introduced the bug.
5. The model never sees `C`'s source diff. It sees the failing test, the failure output, the current
   tree, and the history before `C^`.

Scoring is not a rubric: **the patch either makes the repository's own tests pass or it does not**,
and separately **whether the model named the commit that actually introduced the bug**.

### Evidence arms (same model, same prompt, same repair loop — only the evidence differs)

| arm | what the model is given |
| --- | --- |
| `history` | whole history (all diffs) + tree + failing test + failure output |
| `tree` | current tree only + failing test + failure output (no diffs at all) |
| `rag` | ~40k tokens of the most relevant retrieved code chunks + failing test + failure output |



Full method, per-case numbers, per-case root causes and the honest limits:
[`docs/benchmark.md`](docs/benchmark.md).

## What the answer looks like

Every run produces a self-contained HTML report (`report.html`) and a machine-readable `run.json`.
The report of the hero run is checked in: [`docs/report-hero.html`](docs/report-hero.html). It shows:
the diagnosis, the ranked root-cause commits with quoted evidence, the causal chain, the patch, the
regression test it proposes, the before/after test output, the repair rounds, and an **evidence
ledger** in which every claim is checked against the bundle:

- a cited commit must exist in this history — and if the model writes a PR number instead of a commit
  tag, Strata resolves it by finding the commit whose diff *adds* the quoted line, and says so;
- a quoted line must appear verbatim in the tree or in a bundled diff;
- a cited line range must exist in that file;
- the patch must not touch tests, and must only touch files that exist.

Failures stay in the report. In the hero run, round 1 cited `#1146` (a PR number) — the ledger
reports `#1146 → #0860` and explains why.

## Install and run

Python 3.10+. No third-party dependencies (it talks to the API with `urllib`).

```bash
git clone https://github.com/AhCheng91/strata && cd strata
export SUBQ_API_KEY=...          # https://console.subq.ai

# what would one request contain?
python -m strata index --repo ~/src/packaging --budget 3300000 --out bundle.txt

# read the whole history, diagnose, patch, and verify against the real test suite
python -m strata fix --repo ~/src/packaging --test tests/test_markers.py --rounds 2

# mine real bug cases out of a repository's history
python -m strata mine --repo ~/src/click --limit 4 --since 2023-01-01 --out cases

# run the evidence arms over those cases
python -m strata bench --cases cases --arms history,rag,tree --out bench-out
```

`strata fix` exits non-zero when the tests still fail: it is usable in CI as a check that says
"here is what broke, when, and the patch that fixes it".

## How it is built

```
strata/
  ingest.py     pack history + tree + failure into one budgeted prompt, with coverage accounting
  savant.py     streaming client: retries, usage accounting, prompt cache key, reply cache
  prompts.py    the archaeologist system prompt, the repair prompt, the JSON schema
  grounding.py  check every claim against the bundle; resolve bad tags by their evidence
  sandbox.py    throwaway git worktree: apply patch, run the repository's tests, keep the output
  agent.py      the loop: one enormous read → patch → run → read the failure → again
  bench.py      mine cases from history, run arms, score patch and root-cause accuracy
  report.py     the HTML report (timeline, ledger, patch, verification)
```

Two decisions are worth calling out:

- **The repair loop keeps the whole conversation.** Round 2 re-sends the 2.28M-token bundle plus the
  real failure, served from cache. A short-context harness would have summarised round 1 away — and
  with it the exact history it took the first round to read.
- **Nothing is claimed that is not checked.** The ledger is not decoration: it is what makes a
  4M-token answer auditable by a human in ten seconds.

## Limits

- **Budgets are real.** A monorepo with 30k commits will not fit; Strata keeps the failing module's
  entire history (focus paths), then fills with the newest commits, and prints exactly what it left
  out. It is honest about coverage, not magic.
- **Python/pytest harness** for verification out of the box; the patch/verify step is pluggable but
  other ecosystems are not wired up yet.
- **Patch quality is model quality.** The evidence ledger catches invented commits and lines; it
  cannot catch a wrong theory that happens to compile and pass the failing test. That is why the
  benchmark scores the repository's full test file, not the single new test.
- **History is expensive to read** — 2.28M tokens per round. During the Savant preview that is free;
  at list price it is still the cheapest way to answer a question that otherwise costs an engineer
  half a day.

## Credits

- Model and API: [Subquadratic](https://subq.ai) — SubQ Savant, `subq-savant-1.4`.
- Benchmark repositories: [`pypa/packaging`](https://github.com/pypa/packaging),
  [`pallets/click`](https://github.com/pallets/click) (BSD-3-Clause), used only as test subjects;
  no code is vendored.
- Everything else: MIT, see [LICENSE](LICENSE).
