"""Check what the model claimed against what the bundle actually contains.

This is the part that keeps a long-context answer honest: a fluent summary is
worth nothing if it cites a commit that is not in the history or quotes a line
that is not in the tree. Every claim is checked and the report shows the
ledger, pass and fail, next to the answer.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .ingest import Bundle, RepoHistory
from .util import norm_ws, sha7


@dataclass
class Claim:
    kind: str
    subject: str
    ok: bool
    detail: str = ""

    def as_dict(self) -> dict:
        return {"kind": self.kind, "subject": self.subject, "ok": self.ok, "detail": self.detail}


def _quote_found(quote: str, haystack_raw: str, haystack_bundle: str) -> bool:
    q = norm_ws(quote)
    if len(q) < 12:
        return False
    candidates = [q]
    # tolerate the line-number gutter and diff +/- markers in the quote
    stripped = re.sub(r"^\d+\|\s?", "", q)
    stripped = re.sub(r"^[+-]\s?", "", stripped)
    candidates.append(stripped)
    for cand in candidates:
        if len(cand) < 12:
            continue
        if cand in norm_ws(haystack_raw) or cand in norm_ws(haystack_bundle):
            return True
        # long quotes: try their first 160 characters
        head = cand[:160]
        if head in norm_ws(haystack_raw) or head in norm_ws(haystack_bundle):
            return True
    return False


def _resolve_by_evidence(quote: str, bundle: Bundle):
    """Find the commit that *added* the quoted line; earliest if several."""
    q = norm_ws(re.sub(r"^[+-]\s?", "", norm_ws(quote)))
    if len(q) < 12:
        return None
    cands = [x for x in bundle.selected if quote and _quote_found(quote, x.patch or "", x.patch or "")]
    if not cands:
        return None
    adds = []
    for c in cands:
        for line in (c.patch or "").splitlines():
            if line.startswith("+") and not line.startswith("+++"):
                if q in norm_ws(line[1:]) or norm_ws(line[1:])[:120] in q:
                    adds.append(c)
                    break
    if adds:
        return adds[0]
    return cands[0]


def resolve_citation(rc: dict, bundle: Bundle, history: RepoHistory):
    """Turn whatever the model wrote into a commit in this history, honestly.

    Models cite the wrong identifier surprisingly often — a PR number instead of
    a sha, an off-by-one index, a tag from a neighbouring commit — while the
    substance (date, quoted line) is right. Each rule below is reported with the
    rule that matched, so a reader can see how much was the model and how much
    was the resolver.
    """
    ident = str(rc.get("commit") or "").strip()
    date = str(rc.get("date") or "").strip()
    numeric = re.search(r"#?(\d{1,5})", ident)
    if ident:
        c = history.commit(ident.lstrip("#"))
        if c is not None:
            return c, "sha", ""
    if numeric:
        n = int(numeric.group(1))
        for c in history.commits:
            if c.id == n:
                return c, "tag", ""
        pr = [c for c in history.commits if f"(#{n})" in (c.subject or "")]
        if len(pr) == 1:
            return pr[0], "pr", f"#{n} is a pull request; it merged as {pr[0].tag}"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        same = [c for c in bundle.selected if c.date == date]
        if len(same) == 1:
            return same[0], "date", f"cited id {ident or '(none)'} is not in this history; the cited date matches {same[0].tag}"
    best = _resolve_by_evidence(str(rc.get("evidence") or ""), bundle)
    if best is not None:
        return best, "evidence", f"cited id {ident or '(none)'} is not in this history; its quoted evidence was added by {best.tag}"
    return None, "none", ""


def verify(diag: dict, bundle: Bundle, history: RepoHistory) -> dict:
    claims: list[Claim] = []
    raw_tree = "\n".join(bundle.tree.files.values())
    patches = "\n".join((c.patch or "") for c in bundle.selected)
    raw_all = raw_tree + "\n" + patches

    for rc in diag.get("root_cause_commits", [])[:8]:
        ident = (rc.get("commit") or "").strip()
        c, rule, note = resolve_citation(rc, bundle, history)
        if c is None:
            claims.append(Claim("commit", ident or "(empty)", False,
                                "no such commit, and nothing else in the citation resolves to one"))
        else:
            included = any(x.id == c.id for x in bundle.selected)
            ev = str(rc.get("evidence") or "")
            rc["proven"] = bool(ev) and _quote_found(ev, c.patch or "", c.patch or "")
            rc["resolved_tag"] = c.tag
            rc["resolved_sha"] = c.sha
            rc["resolution"] = rule
            label = f"{c.tag} {sha7(c.sha)} {c.date}"
            if rule != "sha" and rule != "tag":
                label = f"{ident or '(none)'} → {label}"
            claims.append(Claim("commit", label, True,
                                note or ("diff in bundle" if included
                                         else "listed in index, diff not included")))
        ev = rc.get("evidence") or ""
        if ev:
            ok = _quote_found(ev, raw_all, bundle.text)
            claims.append(Claim("evidence", str(rc.get("commit", "")) + ": " + ev[:80], ok,
                                "" if ok else "quote not found verbatim"))

    for loc in diag.get("localization", [])[:12]:
        path = (loc.get("file") or "").strip()
        body = bundle.tree.files.get(path)
        if body is None:
            claims.append(Claim("location", path or "(empty)", False, "file not in tree at base"))
            continue
        n = body.count("\n") + 1
        nums = [int(x) for x in re.findall(r"\d+", loc.get("lines") or "")]
        if nums and max(nums) > n + 2:
            claims.append(Claim("location", f"{path}:{loc.get('lines')}", False,
                                f"file has {n} lines"))
        else:
            claims.append(Claim("location", f"{path}:{loc.get('lines')}", True, f"{n} lines in file"))

    patch = diag.get("patch") or ""
    files = re.findall(r"^diff --git a/(.+?) b/(.+)$", patch, re.M)
    if not patch.strip():
        claims.append(Claim("patch", "(empty)", False, "model returned no patch"))
    else:
        claims.append(Claim("patch", f"{len(files)} file(s)", True,
                            ", ".join(b for _, b in files)))
        for _, b in files:
            if b not in bundle.tree.files:
                claims.append(Claim("patch-file", b, False, "creates or patches a file outside the tree"))
            if re.search(r"(^|/)tests?/", b) or b.startswith("test_"):
                claims.append(Claim("patch-file", b, False, "patch touches a test file"))

    ok = sum(1 for c in claims if c.ok)
    return {
        "claims": [c.as_dict() for c in claims],
        "checked": len(claims),
        "ok": ok,
        "ratio": round(ok / len(claims), 3) if claims else 0.0,
        "citations_in_bundle": sum(1 for c in claims if c.ok and c.kind == "commit"),
    }
