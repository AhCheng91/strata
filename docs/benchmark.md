# Benchmark: four real bugs, three arms, one model

This is the measurement behind the claim in the README. It is deliberately boring and checkable:
same model, same system prompt, same JSON schema, same two-round repair loop — only the evidence
differs.

## How cases are built

`strata mine` walks a repository's history and keeps a commit `C` when:

- its message reads like a fix (`fix`, `bug`, `regression`, `broken`, `wrong`, `crash`, …);
- it changes both source and a test file, and the test diff **adds** a `def test_`;
- at the parent `C^`, with `C`'s test diff applied, the tests **fail**;
- at `C^` with `C`'s source diff applied, the same tests **pass**.

Both checks are executed in a throwaway worktree. A candidate that does not reproduce is dropped, so
every case is a bug that existed, that a maintainer fixed, and whose failing test is real. The model
is never shown `C`'s source diff: it sees the failing test, the failure output, the current tree, and
history up to `C^`.

### Ground truth for the root cause

For each source file in the real fix, `git blame` at `C^` over the exact lines the fix **removed**
gives the commit that last touched them; the commit blamed for most of those lines is recorded as the
introducing change. A mechanical definition, not a judgement:

| case | fix commit | introducing change (git blame at the parent) | gap |
| --- | --- | --- | --- |
| `click-7996a89` | [7996a89](https://github.com/pallets/click/commit/7996a89c5a4ce1c451e2e1c9c5a00eb0c844d4ce) 2026-11-02 | `d946074` Rewrite `_wrap_chunks` in `TextWrapper` to be ANSI-aware (2026-05-12) | 6 months |
| `packaging-491af5d` | [491af5d](https://github.com/pypa/packaging/commit/491af5d517cdf6d72c2cf754f6eafd247ab8f559) 2026-11-11 | `98b4bfb` feat: marker & and &#124; (#1146) (2026-04-05) | 7 months |
| `packaging-4d7875f` | [4d7875f](https://github.com/pypa/packaging/commit/4d7875f85e64aa9d56fe69af5eb017e796659fd1) 2026-11-13 | `31435f4` Rework the parser with context-sensitive tokenisation (2022-12-05) | 3 yr 11 mo |
| `packaging-8efde60` | [8efde60](https://github.com/pypa/packaging/commit/8efde605cc2666f4ab75e028b578b395ba288401) 2026-11-14 | `a3b6a1f` feat: add a new `packaging.dependency_groups` module (2026-03-23) | 8 months |

## Evidence arms

| arm | evidence given to the model | bundle size |
| --- | --- | --- |
| `history` | the entire history with complete diffs, the current tree, the failing test patch, the failure output | 0.67M – 2.29M tokens |
| `tree` | the current tree plus the commit index (subjects only, no diffs) | 0.53M – 0.66M tokens |
| `rag` | ~40k tokens of retrieved code: IDF-weighted lexical retrieval over 60-line windows of the current tree, boosted for files named in the traceback and the test patch | 38k – 86k tokens |

`rag` is a strong retriever on purpose. A straw-man retriever would make the comparison worthless.

## Scoring

- **patch** — the repository's own test file, run in a clean worktree at `C^` with the candidate patch
  applied (offline fuzzy apply as a last resort). Pass or fail. The model may not touch tests.
- **right commit** — whether the model named the commit `git blame` points to, after resolving any
  tag, sha or pull-request number it wrote.
- **and quotes its diff** — whether the quoted evidence actually appears in that commit's diff. This
  is the difference between naming a commit and having read it.

## Results

| arm | patch passes the tests | names the commit that broke it | and quotes that commit's diff | avg prompt tokens |
| --- | --- | --- | --- | --- |
| **history** | **4/4 (100%)** | **3/4** | **2/4** | 2,955,136 |
| tree only | 3/4 (75%) | 2/4 | 0/4 | 796,088 |
| retrieval (~40k tokens) | 3/4 (75%) | 0/4 | 0/4 | 63,193 |

Per case:

| case | history | tree | rag |
| --- | --- | --- | --- |
| `packaging-491af5d` (markers nest) | patch ✓ · commit ✓ · quoted ✓ | patch ✗ · commit ✓ (from the index) | patch ✓ · no commit |
| `packaging-4d7875f` (parser, 2022 cause) | patch ✓ · commit ✓ · quoted ✓ | patch ✓ · commit ✗ | patch ✗ · no commit |
| `click-7996a89` (hyphen wrapping) | patch ✓ · commit ✓ | patch ✓ · commit ✓ | patch ✓ · no commit |
| `packaging-8efde60` (dependency groups) | patch ✓ · commit ✗ (cited #1089, blame says #a3b6a1f) | patch ✓ · commit ✗ | patch ✓ · no commit |

## What the numbers mean

1. **Patching is not the differentiator.** A good retriever fixed three of four bugs. The honest
   reading is that "make the failing test pass" is mostly a local inference problem, and a short
   context plus good retrieval is enough to attempt it.
2. **Attribution is.** Retrieval named the right commit zero times, because the answer is not in the
   code it retrieves: it is a change of meaning made months earlier. The tree-only arm guessed two of
   four from commit subjects, which is a real signal but not an argument — it cannot show the change,
   and it failed the case whose fix had to preserve an earlier decision (`491af5d`).
3. **Provenance needs the diffs.** Only the history arm could quote a line from the introducing
   commit. That is the difference between an answer a reviewer can check and an answer that sounds
   right.
4. **Cost.** 2.96M prompt tokens per bug on average versus 63k for retrieval. During the Savant
   preview this was free; that is the only reason a student budget can run this benchmark at all.

## Honest limits

- Four cases from two mature pure-Python libraries — not a random sample of all bugs. Two of the four
  are in the same file area (`packaging.markers`), which flatters lexical retrieval.
- `pytest` is the harness, so cases are Python only.
- A test file is a coarse judge: a patch can pass it while being wrong elsewhere. The full test file
  is run (not just the new test), which is stricter than most benchmarks of this kind, but still not
  proof of correctness.
- Blame is a heuristic: a bug can have several contributing commits, and blame follows the last
  change to a line, which may be a reformat. Case `8efde60` is exactly that grey zone — the model
  cited the refactor that moved the validation, blame attributed the line to the module's
  introduction, and both are defensible readings of "who introduced this".
- With two repair rounds, one history run in an earlier configuration lost a case to a malformed
  diff; `strata/fuzzy.py` now recovers those, and the numbers above were measured with it in place.

## Reproducing

```bash
python -m strata mine --repo repos/packaging --limit 4 --since 2018-01-01 --out cases
python -m strata bench --cases cases --arms history,rag,tree --out bench-out
```

A full round is 4 cases × 3 arms ≈ 45 minutes of wall clock and about 45M prompt tokens.
