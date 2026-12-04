"""HTML views of finished runs.

- report:    the end-user report (claims, their open issues, recommended checks),
             written as report.html by the aggregate stage.
- library:   a browsable page of the risk library itself (risks with their
             findings, papers with their findings), for sharing with readers.

The report reads only the files in a run directory, so it can be rebuilt without the
paper text or an LLM.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from .common import PipelineError, read_jsonl

from .library import Library
from .stages import citation

TEMPLATES = Path(__file__).resolve().parent / "templates"


def run_payload(run_dir: Path) -> Dict[str, Any]:
    """Everything both views need from one run directory."""
    run_dir = Path(run_dir)
    report_path = run_dir / "report.json"
    if not report_path.exists():
        raise PipelineError(f"{run_dir}: no report.json (run the aggregate stage first)")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    target, run = report["target"], report["run"]
    summary_path = run_dir / "paper_summary.json"
    packs = {}
    for path in sorted((run_dir / "context").glob("C*.json")):
        pack = json.loads(path.read_text(encoding="utf-8"))
        packs[pack["claim_id"]] = {"approx_tokens": pack.get("approx_tokens", 0),
                                   "risks": [{"risk_id": r["risk_id"], "finding_ids": [f["finding_id"] for f in r["findings"]],
                                              "general_controls": not r["findings"]}
                                             for r in pack["risks"]]}
    return {
        "paper_id": target["paper_id"],
        "title": target["title"],
        "venue": target.get("venue") or "",
        "year": target.get("year"),
        "authors": target.get("authors") or [],
        "url": (target.get("urls") or {}).get("landing", ""),
        "classification": target.get("classification") or {},
        "text_chars_used": target.get("text_chars_used", 0),
        "text_chars_full": target.get("text_chars_full", 0),
        "summary": json.loads(summary_path.read_text(encoding="utf-8")).get("paper_summary", "") if summary_path.exists() else "",
        "date": run.get("date", ""),
        "model": run.get("model", ""),
        "library_version": run.get("library_version", ""),
        "library_fingerprint": run.get("library_fingerprint", ""),
        "warnings": run.get("warnings", []),
        "claims": list(read_jsonl(run_dir / "claims.jsonl")),
        "routes": list(read_jsonl(run_dir / "routes.jsonl")),
        "packs": packs,
        "judgements": list(read_jsonl(run_dir / "judgements.jsonl")),
        "issues": list(read_jsonl(run_dir / "issues.jsonl")),
        "suggestions": _suggestions(run_dir),
        "gaps": list(read_jsonl(run_dir / "gaps.jsonl")),
    }


def _suggestions(run_dir: Path) -> List[Dict[str, Any]]:
    """suggestions.jsonl; for a run made before the consolidation stage, its merged tests as unsorted suggestions."""
    if (run_dir / "suggestions.jsonl").exists():
        return list(read_jsonl(run_dir / "suggestions.jsonl"))
    old = list(read_jsonl(run_dir / "recommended_tests.jsonl")) if (run_dir / "recommended_tests.jsonl").exists() else []
    return [{"suggestion_id": f"S{n}", "class": "unsorted", "title": "", "why": "", "issue_ids": t["issue_ids"],
             "claim_ids": t["claim_ids"], "risk_ids": t["risk_ids"], "priority": t.get("priority", t["severity"]),
             "severity": t["severity"]} for n, t in enumerate(old, 1)]


def _citations(lib: Library) -> Dict[str, str]:
    """Author-year citation per source, with a/b/c suffixes where two sources would read the same."""
    cites = {sid: citation(src) for sid, src in lib.sources.items()}
    groups: Dict[str, List[str]] = {}
    for sid in sorted(cites):
        groups.setdefault(cites[sid], []).append(sid)
    for cite, sids in groups.items():
        if len(sids) > 1:
            for i, sid in enumerate(sorted(sids, key=lambda s: (lib.sources[s]["title"], s))):
                cites[sid] = cite + "abcdefghijklmnopqrstuvwxyz"[i]
    return cites


def _finding_entry(lib: Library, fid: str, cites: Dict[str, str]) -> Dict[str, Any]:
    f = lib.findings[fid]
    src = lib.sources[f["source_id"]]
    return {"source_id": f["source_id"], "cite": cites[f["source_id"]], "title": src["title"], "url": src.get("url", ""),
            "venue": src.get("venue", ""), "evidence_kind": f["evidence_kind"], "method_families": f["method_families"],
            "setting": " ".join(str(f["setting"]).split()), "finding": " ".join(str(f["finding"]).split()),
            "control": " ".join(str(f.get("control") or "").split()), "anchor": f.get("anchor", ""), "maps_to": f["maps_to"]}


def _render(template: str, payload: Dict[str, Any], standalone: bool = True) -> str:
    """Fill a template. standalone=True wraps it as a complete HTML document (for files on disk);
    False returns the bare page for hosts that add their own document skeleton."""
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    page = (TEMPLATES / template).read_text(encoding="utf-8").replace("__DATA__", data)
    head, _, body = page.partition("<!--BODY-->")
    if not standalone:
        return head + body
    return ('<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n' + head
            + "\n</head>\n<body>\n" + body + "\n</body>\n</html>\n")


def render_report(papers: List[Dict[str, Any]], lib: Library, standalone: bool = True) -> str:
    """End-user report: only what a reader of the paper needs."""
    risk_ids = {a["risk_id"] for p in papers for j in p["judgements"] for a in j["assessments"]}
    risk_ids |= {r for p in papers for t in p["suggestions"] for r in t["risk_ids"]}
    finding_ids = {f for p in papers for j in p["judgements"] for a in j["assessments"]
                   for f in a["finding_ids"] + a.get("test_basis", []) if f in lib.findings}
    slim = [{**{k: p[k] for k in ("paper_id", "title", "venue", "year", "authors", "url", "date", "library_version",
                                   "claims", "judgements", "suggestions")},
             "unmapped": [g for g in p["gaps"] if g["type"] == "unmapped_issue"],
             "priority": {f"{i['claim_id']}|{i['risk_id']}": i.get("priority", i["severity"]) for i in p["issues"]},
             "suggestion_of": {x.replace("-", "|", 1): t["suggestion_id"] for t in p["suggestions"] for x in t["issue_ids"]}}
            for p in papers]
    payload = {
        "papers": slim,
        "risks": {rid: {"name": lib.risks[rid]["name"], "definition": " ".join(lib.risks[rid]["definition"].split())}
                  for rid in sorted(risk_ids) if rid in lib.risks},
        "findings": {fid: _finding_entry(lib, fid, _citations(lib)) for fid in sorted(finding_ids)},
    }
    return _render("report.html", payload, standalone)


def family_map(lib: Library) -> Dict[str, Dict[str, Any]]:
    """The method families flattened for the pages: family -> its taxonomy fields plus the group it belongs to."""
    return {fam: {"group": group, **fspec}
            for group, spec in lib.family_groups.items() for fam, fspec in (spec.get("families") or {}).items()}


def write_report(run_dir: Path, lib: Library) -> Path:
    target = Path(run_dir) / "report.html"
    target.write_text(render_report([run_payload(run_dir)], lib), encoding="utf-8")
    return target


def _flat(value: Any) -> Any:
    if isinstance(value, str):
        return " ".join(value.split())
    if isinstance(value, list):
        return [_flat(v) for v in value]
    if isinstance(value, dict):
        return {k: _flat(v) for k, v in value.items()}
    return value


FIRST_SOURCE = "dead_salmons_2026"  # listed first on the library page: the framework the risks are organised by
RISK_FIELDS = ("name", "definition", "claim_types", "diagnostic_questions", "applies_when", "does_not_apply_when",
               "recommended_controls")
FINDING_FIELDS = ("finding_id", "method_families", "evidence_kind", "setting", "finding", "implication", "maps_to",
                  "control", "applies_when", "does_not_apply_when", "caveats", "anchor")


def render_library(lib: Library, standalone: bool = True) -> str:
    """The whole library as one page: every risk with its findings, and every paper with its findings."""
    cites = _citations(lib)
    live = lib.findings
    order = {rid: i for i, rid in enumerate(lib.risks)}
    sources = []
    for sid in sorted(lib.sources, key=lambda sid: (sid != FIRST_SOURCE, sid)):
        src = lib.sources[sid]
        findings = [_flat({k: f.get(k) for k in FINDING_FIELDS}) for f in src.get("findings") or [] if f["finding_id"] in live]
        sources.append({"source_id": sid, "cite": cites[sid], "title": src["title"], "authors": src.get("authors") or [],
                        "venue": str(src.get("venue") or ""), "year": src.get("year"), "url": src.get("url", ""),
                        "evidence_kind": src.get("evidence_kind", ""), "summary": _flat(src.get("summary", "")),
                        "findings": findings})
    payload = {
        "version": lib.version,
        "updated": str(lib.taxonomy.get("last_updated", "")),
        "method_families": family_map(lib),
        "claim_types": lib.taxonomy.get("claim_types", {}),
        "risks": {rid: {**_flat({k: r.get(k) for k in RISK_FIELDS}),
                        "findings": sorted((fid for fid, f in live.items() if rid in f["maps_to"]),
                                           key=lambda fid: (fid.split(".")[0] != FIRST_SOURCE, fid))}
                  for rid, r in sorted(lib.risks.items(), key=lambda kv: order[kv[0]])},
        "sources": sources,
    }
    return _render("library.html", payload, standalone)

