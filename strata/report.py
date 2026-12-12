"""Turn a saved run into one self-contained HTML report.

The report is the thing a person actually reads, so it shows the numbers that
justify the approach — how much of the history was read, what it cost in
tokens, how long it took — next to the proof: the cited commits, the evidence
ledger, the patch, and the test output that follows from it.
"""
from __future__ import annotations

import html
import json
import os
import re
from datetime import datetime

from .util import hms, sha7

CSS = """
:root{--bg:#0b0e13;--panel:#12161e;--panel2:#171c26;--line:#232a36;--ink:#e6e9ef;
--dim:#8b94a7;--acc:#7ee787;--acc2:#79c0ff;--warn:#ffa657;--bad:#ff7b72;
--mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.62 -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,system-ui,sans-serif}
.wrap{max-width:1060px;margin:0 auto;padding:34px 30px 90px}
header{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.logo{font:700 19px/1 var(--mono);letter-spacing:.2em;color:var(--acc)}
.logo span{color:var(--dim);font-weight:400;letter-spacing:.02em}
h1{font-size:27px;margin:16px 0 6px;font-weight:650;letter-spacing:-.01em}
h2{font-size:13px;text-transform:uppercase;letter-spacing:.16em;color:var(--dim);
margin:46px 0 14px;font-weight:600}
.sub{color:var(--dim);font-size:14.5px;max-width:900px}
.badge{display:inline-block;padding:3px 11px;border-radius:999px;font:600 11.5px/1.7 var(--mono);
border:1px solid var(--line);color:var(--dim);letter-spacing:.04em}
.badge.ok{color:var(--acc);border-color:#2ea04366;background:#2ea04312}
.badge.no{color:var(--bad);border-color:#f8514966;background:#f8514912}
.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(136px,1fr));gap:10px;margin-top:24px}
.metric{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:13px 14px}
.metric .k{font:600 10.5px/1.5 var(--mono);text-transform:uppercase;letter-spacing:.13em;color:var(--dim)}
.metric .v{font:650 21px/1.35 var(--mono);margin-top:7px;letter-spacing:-.02em}
.metric .v small{font-size:12px;color:var(--dim);font-weight:400;letter-spacing:0}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:20px 22px;margin:12px 0}
.card h3{margin:0 0 10px;font-size:15px}
.mono{font-family:var(--mono)}
.dim{color:var(--dim)}
.chain{counter-reset:step;list-style:none;padding:0;margin:6px 0 0}
.chain li{position:relative;padding:0 0 18px 42px;border-left:1px solid var(--line);margin-left:13px}
.chain li:last-child{border-left-color:transparent;padding-bottom:0}
.chain li::before{counter-increment:step;content:counter(step);position:absolute;left:-13px;top:-2px;
width:26px;height:26px;border-radius:50%;background:var(--panel2);border:1px solid var(--line);
font:600 12px/26px var(--mono);text-align:center;color:var(--acc2)}
.chain b{font-weight:640}
.commit{display:grid;grid-template-columns:132px 1fr;gap:16px;padding:14px 0;border-top:1px solid var(--line)}
.commit:first-of-type{border-top:0;padding-top:2px}
.tag{font:600 12.5px/1.8 var(--mono);color:var(--acc2)}
.tag .warn{color:var(--warn)}
.sha{font:11.5px/1.6 var(--mono);color:var(--dim)}
q{color:var(--ink);background:#1b2130;border-left:2px solid var(--acc2);padding:3px 10px;
display:block;margin-top:7px;font-family:var(--mono);font-size:12.5px;white-space:pre-wrap;overflow-x:auto}
pre{background:#0d1117;border:1px solid var(--line);border-radius:10px;padding:14px 16px;
overflow:auto;font:12.5px/1.6 var(--mono);margin:10px 0 0;max-height:560px}
pre .a{color:var(--acc)} pre .d{color:var(--bad)} pre .h{color:var(--acc2)} pre .m{color:var(--warn)}
table{width:100%;border-collapse:collapse;font-size:13.5px}
th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--dim);font:600 10.5px/1.5 var(--mono);text-transform:uppercase;letter-spacing:.11em}
td.y{color:var(--acc)} td.n{color:var(--bad)}
td.nowrap{white-space:nowrap}
.loc td:nth-child(2){white-space:nowrap}
.conf{display:flex;align-items:center;gap:12px;margin-top:14px;max-width:420px}
.conf .track{flex:1;height:6px;border-radius:4px;background:#1d2230;overflow:hidden}
.conf .fill{height:100%;background:linear-gradient(90deg,#1f6feb,#79c0ff)}
details{margin-top:12px}
summary{cursor:pointer;color:var(--acc2);font-size:13px}
footer{margin-top:64px;color:var(--dim);font-size:11.5px;font-family:var(--mono);line-height:2}
.kv{display:grid;grid-template-columns:96px 1fr;gap:7px 14px;font-size:13.5px}
.kv div:nth-child(odd){color:var(--dim);font-family:var(--mono);font-size:11.5px;text-transform:uppercase;
letter-spacing:.08em;padding-top:2px}
.tl{width:100%;height:74px;margin-top:6px}
.legend{display:flex;gap:20px;color:var(--dim);font:11.5px/1.9 var(--mono);margin-top:2px;flex-wrap:wrap}
.note{font-size:13px;color:var(--dim);margin:10px 0 0}
"""


def _e(text) -> str:
    return html.escape(str(text if text is not None else ""))


def _diff_html(patch: str) -> str:
    out = []
    for line in (patch or "").split("\n"):
        cls = ""
        if line.startswith("+++") or line.startswith("---"):
            cls = "h"
        elif line.startswith("+"):
            cls = "a"
        elif line.startswith("-"):
            cls = "d"
        elif line.startswith("@@"):
            cls = "m"
        elif line.startswith("diff --git") or line.startswith("index "):
            cls = "h"
        out.append(f'<span class="{cls}">{_e(line)}</span>' if cls else _e(line))
    return "\n".join(out)


def _timeline(total: int, included: int, roots: list[tuple[int, str]], first_date: str,
              last_date: str) -> str:
    """One tick per commit in the repository; pins where the model placed the cause."""
    if total <= 0:
        return ""
    w, h = 1000, 74
    pad = 6
    span = w - 2 * pad
    step = span / max(1, total - 1)
    start = total - included
    parts = []
    for i in range(total):
        x = pad + i * step
        if i >= start:
            colour, op, y1 = "#2ea043", 0.75, 40
        else:
            colour, op, y1 = "#3a4152", 0.5, 46
        parts.append(f'<line x1="{x:.1f}" y1="{y1}" x2="{x:.1f}" y2="54" stroke="{colour}" '
                     f'stroke-width="{max(1.0, step * 0.7):.2f}" opacity="{op}"/>')
    for idx, label in roots:
        x = pad + max(0, min(total - 1, idx)) * step
        parts.append(f'<line x1="{x:.1f}" y1="20" x2="{x:.1f}" y2="54" stroke="#ffa657" '
                     f'stroke-width="1.4"/>')
        parts.append(f'<circle cx="{x:.1f}" cy="20" r="4.5" fill="#ffa657"/>')
        anchor = "start" if x < w * 0.7 else "end"
        dx = 8 if anchor == "start" else -8
        parts.append(f'<text x="{x + dx:.1f}" y="15" fill="#ffa657" font-size="11" '
                     f'font-family="monospace" text-anchor="{anchor}">{_e(label)}</text>')
    parts.append(f'<text x="{pad}" y="{h}" fill="#8b94a7" font-size="10.5" '
                 f'font-family="monospace">{_e(first_date)}</text>')
    parts.append(f'<text x="{w - pad}" y="{h}" fill="#8b94a7" font-size="10.5" '
                 f'font-family="monospace" text-anchor="end">{_e(last_date)}</text>')
    return (f'<svg class="tl" viewBox="0 0 {w} {h}" preserveAspectRatio="none">'
            + "".join(parts) + "</svg>")


def render_run(run_dir: str) -> str:
    with open(os.path.join(run_dir, "run.json")) as fh:
        run = json.load(fh)
    stats = run["stats"]
    usage = run.get("usage") or {}
    rounds = run["rounds"]
    last = rounds[-1] if rounds else {}
    diag = last.get("diagnosis") or {}
    ledger = last.get("ledger") or {}
    test = last.get("test") or {}
    pre = stats.get("pre_failure") or {}

    total = stats["commits_total"]
    included = stats["commits_included"]
    pct = stats["coverage"] * 100
    solved = run.get("solved")
    first_prompt = (rounds[0].get("usage") or {}).get("prompt_tokens", 0) if rounds else 0

    roots: list[tuple[int, str]] = []
    root_rows = []
    for rc in diag.get("root_cause_commits", [])[:6]:
        tag = rc.get("resolved_tag") or rc.get("commit")
        m = re.search(r"#(\d{1,5})", str(tag))
        label = str(tag)
        if m:
            idx = int(m.group(1)) - 1
            if 0 <= idx < total:
                roots.append((idx, f"{tag} · {rc.get('date','')}"))
        tag_html = _e(tag)
        if rc.get("resolved_tag") and rc.get("resolved_tag") != rc.get("commit"):
            tag_html = (f'<span class="warn">{_e(rc.get("commit"))} → {_e(rc.get("resolved_tag"))}'
                        f'</span>')
        root_rows.append(
            f'<div class="commit"><div><div class="tag">{tag_html}</div>'
            f'<div class="sha">{_e(rc.get("date"))}</div></div>'
            f'<div><div>{_e(rc.get("why"))}</div>'
            f'<q>{_e(rc.get("evidence"))}</q></div></div>')
    if not root_rows:
        root_rows.append('<p class="dim">No root-cause commit was cited.</p>')

    chain = []
    for step in diag.get("mechanism", [])[:10]:
        chain.append(f'<li><b>{_e(step.get("step"))}</b>'
                     f'<div class="dim">{_e(step.get("detail"))}</div></li>')

    loc_rows = "".join(
        f'<tr><td class="mono">{_e(loc.get("file"))}</td><td class="mono">{_e(loc.get("lines"))}</td>'
        f'<td class="dim">{_e(loc.get("why"))}</td></tr>'
        for loc in diag.get("localization", [])[:10]) or \
        '<tr><td colspan="3" class="dim">none</td></tr>'

    ledger_rows = "".join(
        f'<tr><td class="mono">{_e(c["kind"])}</td><td class="mono">{_e(c["subject"])[:150]}</td>'
        f'<td class="{"y" if c["ok"] else "n"}">{"ok" if c["ok"] else "unverified"}</td>'
        f'<td class="dim">{_e(c.get("detail",""))[:110]}</td></tr>'
        for c in ledger.get("claims", [])[:26])

    rounds_html = ""
    if len(rounds) > 1:
        items = "".join(
            f'<tr><td class="mono">{r["round"]}</td>'
            f'<td class="mono">{(r.get("usage") or {}).get("prompt_tokens",0):,}</td>'
            f'<td class="mono">{(r.get("usage") or {}).get("completion_tokens",0):,}</td>'
            f'<td class="mono">{round(r.get("seconds",0))}s</td>'
            f'<td class="mono">{"clean" if (r.get("apply") or {}).get("ok") else "failed"}</td>'
            f'<td class="mono">{"pass" if (r.get("test") or {}).get("passed") else "fail"}</td>'
            f'<td class="dim">{_e(((r.get("test") or {}).get("summary") or "")[:90])}</td></tr>'
            for r in rounds)
        rounds_html = f"""
<h2>Repair loop</h2>
<div class="card"><table><tr><th>round</th><th>prompt</th><th>output</th><th>model time</th>
<th>apply</th><th>tests</th><th>result</th></tr>{items}</table>
<p class="note">Every round is appended to the same conversation. The model keeps its first reading of
the full history and sees the failure it actually caused, instead of a summary of it.</p></div>"""

    conf = float(diag.get("confidence") or 0)
    ts = datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")
    notes = "".join(f"<li>{_e(n)}</li>" for n in stats.get("notes") or []) or \
        "<li>every commit in this repository is present with its complete diff</li>"
    mode = run["config"].get("mode", "history")

    html_doc = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Strata · {_e(stats['name'])} @ {_e(stats['base_short'])}</title>
<style>{CSS}</style></head><body><div class="wrap">
<header><div class="logo">STRATA<span> · git archaeology</span></div>
<span class="badge {'ok' if solved else 'no'}">{'FIXED · tests pass' if solved else 'not solved'}</span>
<span class="badge">{_e(mode)} mode</span>
<span class="badge">subq-savant-1.4</span></header>
<h1>{_e(stats['name'])} <span class="dim mono" style="font-size:17px">@ {_e(stats['base_short'])}</span></h1>
<div class="sub">{_e(run.get('task',''))[:280]}</div>

<div class="metrics">
 <div class="metric"><div class="k">history read</div><div class="v">{included:,}<small> / {total:,}</small></div></div>
 <div class="metric"><div class="k">prompt tokens · one request</div><div class="v">{first_prompt:,}</div></div>
 <div class="metric"><div class="k">tokens · all {usage.get('requests',len(rounds))} requests</div><div class="v">{usage.get('total_tokens',0):,}</div></div>
 <div class="metric"><div class="k">files in context</div><div class="v">{stats['files']:,}<small> · {stats['tree_lines']:,} lines</small></div></div>
 <div class="metric"><div class="k">evidence grounded</div><div class="v">{ledger.get('ok',0)}<small> / {ledger.get('checked',0)}</small></div></div>
 <div class="metric"><div class="k">wall clock</div><div class="v">{hms(run['elapsed_seconds'])}</div></div>
</div>

<h2>The history in one window</h2>
<div class="card">{_timeline(total, included, roots, stats.get('first_commit_date',''), stats.get('last_commit_date',''))}
<div class="legend"><span>{pct:.1f}% of {total:,} commits carry a complete diff</span>
<span>{_e(stats.get('covered_first_date') or '—')} → {_e(stats.get('last_commit_date') or '—')}</span>
<span style="color:var(--warn)">pin = cited root cause</span></div>
<p class="note">Nothing is retrieved, summarised or evicted. What did not fit is reported, not hidden:</p>
<ul class="note" style="margin-top:6px">{notes}</ul></div>

<h2>Diagnosis</h2>
<div class="card"><p style="margin:0;font-size:16.5px;line-height:1.65">{_e(diag.get('summary',''))}</p>
<div class="conf"><span class="dim mono" style="font-size:11px">CONFIDENCE</span>
<div class="track"><div class="fill" style="width:{conf*100:.0f}%"></div></div>
<span class="mono" style="font-size:12px">{conf:.2f}</span></div>
<p class="note">{_e(diag.get('coverage_note',''))}</p></div>

<h2>Root cause in the history</h2>
<div class="card">{''.join(root_rows)}</div>

<h2>How it breaks</h2>
<div class="card"><ol class="chain">{''.join(chain)}</ol></div>

<h2>Where the fix goes</h2>
<div class="card"><table class="loc"><tr><th>file</th><th>lines</th><th>why</th></tr>{loc_rows}</table></div>

<h2>Patch</h2>
<div class="card"><pre>{_diff_html(diag.get('patch',''))}</pre>
<details><summary>regression test the model proposed (not applied to the fix)</summary>
<pre>{_diff_html(diag.get('regression_test',''))}</pre></details></div>

<h2>Verification on the repository's own tests</h2>
<div class="card"><div class="kv">
<div>before</div><div class="mono">{_e((pre.get('summary') or 'not run'))}</div>
<div>apply</div><div class="mono">{_e((last.get('apply') or {}).get('mode','—'))} · {_e(((last.get('apply') or {}).get('log','') or '')[:160])}</div>
<div>after</div><div class="mono {'y' if test.get('passed') else 'n'}">{_e(test.get('summary',''))}</div></div>
<details><summary>failure output at the broken state</summary><pre>{_e((pre.get('output') or '')[-6000:])}</pre></details>
<details><summary>test output after the patch</summary><pre>{_e((test.get('output') or '')[-6000:])}</pre></details></div>
{rounds_html}

<h2>Evidence ledger</h2>
<div class="card"><p class="note" style="margin:0 0 10px">Every claim, checked against the bundle: a cited
commit must exist in this history, a quote must appear verbatim, a line range must exist. Failures stay
visible.</p>
<table><tr><th>kind</th><th>claim</th><th>status</th><th>detail</th></tr>{ledger_rows}</table></div>

<footer>strata · {_e(run['config'].get('reasoning_effort','high'))} reasoning · run
{_e(os.path.basename(run['out_dir']))}<br>
bundle {_e(os.path.join(run['out_dir'],'bundle.txt'))} · generated {_e(ts)}</footer>
</div></body></html>"""
    out = os.path.join(run_dir, "report.html")
    with open(out, "w") as fh:
        fh.write(html_doc)
    return out
