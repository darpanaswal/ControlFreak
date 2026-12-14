"""Stage 6: merge per-claim judgements and the consolidation into issues, suggestions, gaps and reports."""

from __future__ import annotations

import re
import sys
from collections import Counter
from typing import Any, Dict, List

from .common import utc_now, write_json, write_jsonl

from . import PIPELINE_VERSION, REPORT_SCHEMA_VERSION
from .library import Library
from .consolidate import load_consolidation, single
from .schemas import ACTIONABLE, ASSESSED_KINDS, SUGGESTION_ORDER
from .stages import models_label, recorded_models

SEVERITY_W = {"high": 3, "medium": 2, "low": 1, "none": 0}
IMPORTANCE_ORDER = {"headline": 0, "supporting": 1, "minor": 2}

# Priority: what an open risk on an empirical claim means for the paper. The judge's severity is the threat to the
# empirical claim; it is weighted by how much each generalised claim depends on that claim (its claim role) and by
# that generalised claim's importance. Columns: 0 = central to a headline claim; 1 = central to a supporting claim, or
# supporting to a headline claim; 2 = anything weaker.
PRIORITY = {"high": ("high", "medium", "low"), "medium": ("medium", "low", "low"), "low": ("low", "low", "low"),
            "none": ("none", "none", "none")}
OWN_IMPORTANCE_COLUMN = {"headline": 0, "supporting": 1, "minor": 2}  # for a claim no generalised claim rests on


def weight_column(role: str, importance: str) -> int:
    if role == "central" and importance == "headline":
        return 0
    if (role == "central" and importance == "supporting") or (role == "supporting" and importance == "headline"):
        return 1
    return 2


def priority_of(severity: str, claim: Dict[str, Any], claims: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The highest priority over the generalised claims resting on `claim`, with the generalised claim and claim role it comes from."""
    options = [(weight_column((g.get("rests_on_roles") or {}).get(claim["claim_id"], "supporting"), g.get("importance", "supporting")),
                {"via": g["claim_id"], "role": (g.get("rests_on_roles") or {}).get(claim["claim_id"], "supporting"),
                 "importance": g.get("importance", "supporting")})
               for g in claims if g["kind"] == "generalised" and claim["claim_id"] in (g.get("rests_on") or [])]
    if not options:
        options = [(OWN_IMPORTANCE_COLUMN.get(claim.get("importance", "supporting"), 1),
                    {"via": None, "role": None, "importance": claim.get("importance", "supporting")})]
    column, basis = min(options, key=lambda o: o[0])
    return {"priority": PRIORITY.get(severity, PRIORITY["low"])[column], "priority_basis": basis}
SUGGESTION_HEADINGS = {"key": "Key suggestions", "routine": "Routine checks across the paper",
                       "secondary": "Experiments on secondary results", "minor": "Minor",
                       "unsorted": "Not grouped"}
KIND_LABEL = {"empirical": "Empirical claim", "generalised": "Generalised claim", "theoretical_result": "Theoretical result"}


def collect_issues(run, lib: Library) -> List[Dict[str, Any]]:
    claims = {c["claim_id"]: c for c in run.claims}
    issues = []
    for j in run.judgements:
        claim = claims[j["claim_id"]]
        for a in j["assessments"]:
            if a["status"] not in ACTIONABLE:
                continue
            risk = lib.risks[a["risk_id"]]
            issues.append({
                "issue_id": f"{j['claim_id']}-{a['risk_id']}",
                "claim_id": j["claim_id"],
                "claim_importance": claim.get("importance", "supporting"),
                "risk_id": a["risk_id"],
                "risk_name": risk["name"],
                "status": a["status"],
                "severity": a["severity"],
                **priority_of(a["severity"], claim, run.claims),
                "summary": a["rationale"],
                "evidence_in_paper": a["evidence_in_paper"],
                "finding_ids": a["finding_ids"],
                "sources": sorted({lib.findings[f]["source_id"] for f in a["finding_ids"] if f in lib.findings}),
                "recommended_test": a["recommended_test"],
                "test_basis": a.get("test_basis", []),
                "control_source": a.get("control_source", ""),
                "filled_by_pipeline": a.get("filled_by_pipeline", False),
            })
    issues.sort(key=lambda i: (-SEVERITY_W[i["priority"]], -SEVERITY_W[i["severity"]], IMPORTANCE_ORDER.get(i["claim_importance"], 1),
                               i["claim_id"], i["risk_id"]))
    return issues


def _claim_order(cid: str) -> tuple:
    m = re.match(r"C(\d+)$", cid)
    return (0, int(m.group(1))) if m else (1, cid)


def _suggestion(group: Dict[str, Any], members: List[Dict[str, Any]]) -> Dict[str, Any]:
    """A group of open issues as the report shows it: the consolidation's title and class, the member issues (shown as
    the judge wrote them), and, for ordering only, the highest priority and severity among them."""
    return {
        "title": group.get("title") or f"{members[0]['risk_name']} ({members[0]['claim_id']})",
        "class": group.get("class", "unsorted"),
        "why": group.get("why", ""),
        "issue_ids": [i["issue_id"] for i in members],
        "claim_ids": sorted({i["claim_id"] for i in members}, key=_claim_order),
        "risk_ids": list(dict.fromkeys(i["risk_id"] for i in members)),
        "priority": max((i["priority"] for i in members), key=lambda v: SEVERITY_W[v]),
        "severity": max((i["severity"] for i in members), key=lambda v: SEVERITY_W[v]),
    }


def collect_suggestions(issues: List[Dict[str, Any]], consolidation: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The consolidation's groups of open issues, every issue in exactly one, ordered by class (key, routine,
    secondary, minor), then by the highest priority and severity in the group and the number of claims. Issues are
    not modified; within a group they keep the order of `issues` (priority first)."""
    by_id = {i["issue_id"]: i for i in issues}
    order = {i["issue_id"]: n for n, i in enumerate(issues)}
    placed: set = set()
    out = []
    for group in consolidation.get("suggestions") or []:
        members = sorted((by_id[x] for x in group.get("issue_ids", []) if x in by_id and x not in placed),
                         key=lambda i: order[i["issue_id"]])
        if members:
            placed |= {i["issue_id"] for i in members}
            out.append(_suggestion(group, members))
    out += [_suggestion(single(i), [i]) for i in issues if i["issue_id"] not in placed]
    out.sort(key=lambda t: (SUGGESTION_ORDER.get(t["class"], 9), -SEVERITY_W[t["priority"]], -SEVERITY_W[t["severity"]],
                            -len(t["claim_ids"]), _claim_order(t["claim_ids"][0])))
    for rank, t in enumerate(out, 1):
        t["rank"], t["suggestion_id"] = rank, f"S{rank}"
    return out


def collect_gaps(run, lib: Library) -> List[Dict[str, Any]]:
    """Things the library could not cover, for its maintainers: issues the judge found that fit none of the candidate
    risks, and risks with no finding for a claim's method families (their general controls were used)."""
    gaps = []
    for j in run.judgements:
        for u in j.get("unmapped_issues", []):
            gaps.append({"type": "unmapped_issue", "claim_id": j["claim_id"], "name": u.get("name", ""),
                         "description": u.get("description", ""), "why_not_covered": u.get("why_no_risk_fits", "")})
    for cid, pack in run.packs.items():
        bare = [r["risk_id"] for r in pack["risks"] if not r["findings"]]
        if bare:
            claim = next(c for c in run.claims if c["claim_id"] == cid)
            gaps.append({
                "type": "no_finding_for_method_family",
                "claim_id": cid,
                "name": f"{'/'.join(claim['method_families']) or 'no method family'}: {', '.join(bare)}",
                "description": "No finding in the library for this claim's method families; the risks' general controls were used.",
                "why_not_covered": "Library coverage gap.",
            })
    for j in run.judgements:
        if j.get("judge_error"):
            gaps.append({"type": "not_judged", "claim_id": j["claim_id"], "name": "judge call failed",
                         "description": j["judge_error"], "why_not_covered": "Run the same command again to judge the claim."})
    for c in run.claims:
        if not c.get("quote_found", True):
            gaps.append({"type": "unverified_claim", "claim_id": c["claim_id"], "name": "quote not found",
                         "description": "The extracted quote was not found in the paper text; the claim may be paraphrased or invented.",
                         "why_not_covered": "Needs human review of the claim."})
    for i, g in enumerate(gaps, 1):
        g["gap_id"] = f"G{i}"
        g["paper_id"] = run.paper.paper_id
    return gaps


def verdict_counts(run) -> Dict[str, int]:
    assessed = {c["claim_id"] for c in run.claims if c.get("kind") in ASSESSED_KINDS}
    return dict(Counter(j["claim_verdict"] for j in run.judgements
                        if j["claim_id"] in assessed and "claim_verdict" in j and not j.get("judge_error")))


def build_report_json(run, lib, runner, issues, tests, gaps) -> Dict[str, Any]:
    judgements = {j["claim_id"]: j for j in run.judgements}
    routes = {r["claim_id"]: r for r in run.routes}
    claims_out = []
    for c in run.claims:
        j = judgements[c["claim_id"]]
        status_counts = Counter(a["status"] for a in j["assessments"])
        claims_out.append({
            "claim_id": c["claim_id"],
            "kind": c.get("kind", "empirical"),
            "rests_on": c.get("rests_on") or [],
            "rests_on_roles": c.get("rests_on_roles") or {},
            "claim_text": c["text"],
            "quote": c.get("quote", ""),
            "quote_found": c.get("quote_found"),
            "where_it_appears": c.get("location", ""),
            "claim_types": c.get("claim_types") or [],
            "method_families": c["method_families"],
            "importance": c.get("importance"),
            "evidence_offered": c.get("evidence", []),
            "scope_implied": c.get("scope", ""),
            "diagnosis_status": j.get("claim_verdict"),
            "verdict_rationale": j.get("verdict_rationale", ""),
            "n_candidate_risks": len(routes[c["claim_id"]]["candidates"]),
            "assessment_counts": dict(status_counts),
            "assessments": j["assessments"],
            "judge_error": j.get("judge_error"),
        })
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "mode": "diagnose",
        "target": {
            "title": run.paper.title,
            "paper_id": run.paper.paper_id,
            "source_path": run.paper.source_path,
            "text_chars_used": len(run.paper.text),
            "text_chars_full": run.paper.full_chars,
            **run.paper.metadata,
        },
        "run": {
            "date": utc_now(),
            "pipeline_version": PIPELINE_VERSION,
            "model": models_label(recorded_models(run.out)),
            "models": recorded_models(run.out),
            "library_version": lib.version,
            "library_fingerprint": lib.fingerprint(),
            "output_dir": str(run.out),
            "warnings": run.warnings,
        },
        "summary": {
            "generalised_claims": sum(c.get("kind") == "generalised" for c in run.claims),
            "empirical_claims": sum(c.get("kind") == "empirical" for c in run.claims),
            "theoretical_results": sum(c.get("kind") == "theoretical_result" for c in run.claims),
            "verdicts": verdict_counts(run),
            "not_judged": [j["claim_id"] for j in run.judgements if j.get("judge_error")],
            "issues": len(issues),
            "issues_by_severity": dict(Counter(i["severity"] for i in issues)),
            "issues_by_priority": dict(Counter(i["priority"] for i in issues)),
            "suggestions": len(tests),
            "suggestions_by_class": dict(Counter(t["class"] for t in tests)),
            "gaps": len(gaps),
        },
        "claims": claims_out,
        "issues": issues,
        "suggestions": tests,
        "gaps": gaps,
    }


def _md_escape(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _control_text(text: str, source: str) -> str:
    if source == "general_unadapted":
        return "General controls (not adapted to this paper): " + "; ".join(_md_escape(x) for x in text.split("\n"))
    if source == "general":
        return _md_escape(text) + " (adapted from the risk's general controls)"
    return _md_escape(text) or "-"


def _control_cell(a: Dict[str, Any]) -> str:
    return _control_text(a.get("recommended_test") or "", a.get("control_source", ""))


def _empirical_md(c: Dict[str, Any], lib: Library, prio: Dict[str, str], sugg: Dict[str, str]) -> List[str]:
    lines = [f"- quote ({c['where_it_appears']}): \"{c['quote']}\"" + ("" if c["quote_found"] else " **(quote not found in the paper text)**")]
    if c["kind"] != "empirical":
        return lines + ["- Theoretical result: not assessed for risks."]
    if c.get("judge_error"):
        return lines + [f"- **Not judged**: the judge call failed ({_md_escape(c['judge_error'])}). Run the same command "
                        "again to judge this claim."]
    p = lambda a: prio.get(f"{c['claim_id']}|{a['risk_id']}", a["severity"])  # noqa: E731
    open_ = sorted([a for a in c["assessments"] if a["status"] in ACTIONABLE], key=lambda a: (-SEVERITY_W[p(a)], -SEVERITY_W[a["severity"]]))
    lines.append(f"- Verdict: {c['diagnosis_status']}. {c['verdict_rationale']}")
    if open_:
        lines += ["", "  | Risk | Priority | Threat to this claim | Suggestion | Why | Control to run | References |", "  |---|---|---|---|---|---|---|"]
        for a in open_:
            name = lib.risks[a["risk_id"]]["name"] if a["risk_id"] in lib.risks else a["risk_id"]
            lines.append(f"  | {_md_escape(name)} | {p(a)} | {a['severity']} | {sugg.get(c['claim_id'] + '|' + a['risk_id'], '-')} | "
                         f"{_md_escape(a['rationale'])} | {_control_cell(a)} | "
                         f"{', '.join(a.get('test_basis') or []) or '-'} |")
    return lines


def render_markdown(report: Dict[str, Any], lib: Library) -> str:
    """Same structure as the HTML report: each generalised claim with the empirical claims and theoretical results it
    rests on, then the empirical claims no generalised claim rests on, then the suggestions by class."""
    t, s = report["target"], report["summary"]
    by_id = {c["claim_id"]: c for c in report["claims"]}
    prio = {f"{i['claim_id']}|{i['risk_id']}": i["priority"] for i in report["issues"]}
    issue_by_id = {i["issue_id"]: i for i in report["issues"]}
    sugg = {f"{issue_by_id[x]['claim_id']}|{issue_by_id[x]['risk_id']}": f"{t['suggestion_id']} ({t['class']})"
            for t in report["suggestions"] for x in t["issue_ids"] if x in issue_by_id}
    lines = [
        f"# Falsification report: {t['title']}",
        "",
        f"{s['generalised_claims']} generalised claims, resting on {s['empirical_claims']} empirical claims "
        f"({s['issues']} open risks) and {s['theoretical_results']} theoretical results. "
        f"Risk library v{report['run']['library_version']}; {report['run']['model']}.",
        "",
        "## Generalised claims",
        "",
    ]
    linked = set()
    for c in report["claims"]:
        if c["kind"] != "generalised":
            continue
        lines += [f"### {c['claim_id']} ({c.get('importance') or 'supporting'}): {c['claim_text']}", ""]
        rests = [by_id[r] for r in c["rests_on"] if r in by_id]
        if not rests:
            lines += ["The paper reports no evidence of its own for this claim.", ""]
        for e in rests:
            linked.add(e["claim_id"])
            role = (c.get("rests_on_roles") or {}).get(e["claim_id"], "supporting")
            lines += [f"#### {e['claim_id']} ({KIND_LABEL.get(e['kind'], e['kind']).lower()}, {role} to {c['claim_id']}): {e['claim_text']}", ""]
            lines += _empirical_md(e, lib, prio, sugg) + [""]
    others = [c for c in report["claims"] if c["kind"] != "generalised" and c["claim_id"] not in linked]
    if others:
        lines += ["## Claims no generalised claim rests on", ""]
        for e in others:
            lines += [f"### {e['claim_id']} ({KIND_LABEL.get(e['kind'], e['kind']).lower()}): {e['claim_text']}", ""]
            lines += _empirical_md(e, lib, prio, sugg) + [""]
    lines += ["## Suggestions", ""]
    by_class = {c: [t for t in report["suggestions"] if t["class"] == c] for c in SUGGESTION_ORDER}
    if not report["suggestions"]:
        lines += ["None.", ""]
    for cls, items in by_class.items():
        if not items:
            continue
        lines += [f"### {SUGGESTION_HEADINGS[cls]}", ""]
        for tst in items:
            lines += [f"#### {tst['suggestion_id']}: {tst['title']}", ""]
            if tst.get("why"):
                lines += [f"*{tst['why']}*", ""]
            lines += ["| Claim | Risk | Priority | Threat to the claim | Control to run | References |", "|---|---|---|---|---|---|"]
            for iid in tst["issue_ids"]:
                i = issue_by_id[iid]
                lines.append(f"| {i['claim_id']} | {_md_escape(i['risk_name'])} | {i['priority']} | {i['severity']} | "
                             f"{_control_text(i['recommended_test'], i['control_source'])} | {', '.join(i['test_basis']) or '-'} |")
            lines.append("")
    unmapped = [g for g in report["gaps"] if g["type"] == "unmapped_issue"]
    if unmapped:
        lines += ["## Issues outside the risk library (for its maintainers)", ""]
        lines += [f"- {g['claim_id']}: **{g['name']}**. {g['description']} {g['why_not_covered']}".rstrip() for g in unmapped] + [""]
    if report["run"]["warnings"]:
        lines += ["## Pipeline warnings", ""] + [f"- {w}" for w in report["run"]["warnings"]] + [""]
    cited = sorted({f for i in report["issues"] for f in i["test_basis"]})
    if cited:
        lines += ["## References", ""]
        for fid in cited:
            f = lib.findings[fid]
            src = lib.sources[f["source_id"]]
            lines.append(f"- `{fid}`: {src['title']} ({src.get('venue', '')}, {src['url']}), {f['anchor']}")
    return "\n".join(lines) + "\n"


def render_provenance(run, lib, runner) -> str:
    return "\n".join([
        f"# Provenance: {run.paper.title}",
        "",
        f"- Date: {utc_now()}",
        f"- Command: `{' '.join(sys.argv)}`",
        f"- Pipeline: {PIPELINE_VERSION}",
        f"- LLM: {models_label(recorded_models(run.out))}",
        f"- Risk library: v{lib.version}, fingerprint `{lib.fingerprint()}`",
        f"- Paper text: `{run.paper.source_path}`, {len(run.paper.text)} of {run.paper.full_chars} characters used, sha `{run.paper.text_sha}`",
        f"- LLM requests and responses: `{run.llm_dir}`",
        "- Execution: static diagnosis only; no experiments were run.",
        "",
        "## Warnings",
        "",
        *([f"- {w}" for w in run.warnings] or ["- none"]),
        "",
    ])


def aggregate_run(run, lib: Library, runner, options) -> None:
    issues = collect_issues(run, lib)
    tests = collect_suggestions(issues, run.consolidation or load_consolidation(run))
    gaps = collect_gaps(run, lib)
    report = build_report_json(run, lib, runner, issues, tests, gaps)
    write_jsonl(run.path("issues.jsonl"), issues)
    write_jsonl(run.path("suggestions.jsonl"), tests)
    write_jsonl(run.path("gaps.jsonl"), gaps)
    write_json(run.path("report.json"), report)
    run.path("report.md").write_text(render_markdown(report, lib), encoding="utf-8")
    run.path("provenance_log.md").write_text(render_provenance(run, lib, runner), encoding="utf-8")
    from .render import write_report  # noqa: PLC0415 - render imports stages, which imports this module lazily

    write_report(run.out, lib)
    write_json(run.path("run_summary.json"), {
        "schema_version": REPORT_SCHEMA_VERSION,
        "paper_id": run.paper.paper_id,
        "title": run.paper.title,
        "model": models_label(recorded_models(run.out)),
        "models": recorded_models(run.out),
        "library_fingerprint": lib.fingerprint(),
        "summary": report["summary"],
        "timings_s": run.timings,
        "llm_usage_total": dict(runner.usage),
        "warnings": run.warnings,
        "files": sorted(p.name for p in run.out.iterdir() if p.is_file()),
    })
