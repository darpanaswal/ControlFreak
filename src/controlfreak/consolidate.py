"""Stage 5: one call per paper that arranges the open issues for presentation.

Each empirical claim is judged on its own, so the same kind of check comes back once per claim. This call sees every
open issue (not the paper text) and only sorts the issues into groups (suggestions), each with a title and a class
(key, routine, secondary or minor; prompts/5_consolidation.md). It never changes an issue:
the report shows every issue exactly as its judge wrote it (rationale, severity, priority, test), under its group.
Every issue is in exactly one group; any the model leaves out get a group of their own, class `unsorted`.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Tuple

from .common import PROMPTS_DIR, JsonRequest

from .llm_runner import LLMTask
from .schemas import SUGGESTION_CLASSES, consolidate_schema

CONSOLIDATION_FILE = "consolidation.json"


def _system() -> str:
    from .stages import claim_definition, fill  # noqa: PLC0415 - stages imports this module's stage

    return fill((PROMPTS_DIR / "5_consolidation.md").read_text(encoding="utf-8"), claim_definition=claim_definition())


def render_issues(run, issues: List[Dict[str, Any]]) -> str:
    lines = [f"Paper title: {run.paper.title}", "", "## Claims", ""]
    for c in run.claims:
        line = f"- {c['claim_id']} [{c.get('kind', 'empirical')}, {c.get('importance') or 'supporting'}] {c.get('text', '')}"
        roles = c.get("rests_on_roles") or {}
        if c.get("rests_on"):
            line += " Rests on: " + ", ".join(f"{x} ({roles.get(x, 'supporting')})" for x in c["rests_on"])
        lines.append(line)
    lines += ["", f"## Open issues ({len(issues)}); put every id in exactly one suggestion", ""]
    for i in issues:
        lines += [f"### {i['issue_id']}",
                  f"claim: {i['claim_id']} · risk: {i['risk_id']} ({i['risk_name']}) · status: {i['status']} · "
                  f"severity: {i['severity']} · priority: {i['priority']}",
                  f"rationale: {' '.join(str(i['summary']).split())}",
                  f"test: {' '.join(str(i['recommended_test']).split()) or '(none)'}", ""]
    return "\n".join(lines)


def consolidation_task(run, issues: List[Dict[str, Any]]) -> Tuple[LLMTask, str]:
    """The call and its key (consolidation_key)."""
    system, user = _system(), render_issues(run, issues)
    key = consolidation_key(system, user)
    cid = f"{run.paper.paper_id}:consolidate"
    request = JsonRequest(cid, system, user, consolidate_schema([i["issue_id"] for i in issues]), "suggestions")
    return LLMTask(cid, request, run.llm_dir / f"consolidate_{key}"), key


def consolidation_key(system: str, user: str) -> str:
    """Changes when the open issues, the claims or the prompt change, so a stored consolidation is reused only as is."""
    return hashlib.sha1((system + "\n\x00\n" + user).encode()).hexdigest()[:10]


def postprocess_consolidation(run, issues: List[Dict[str, Any]], result: Dict[str, Any], key: str) -> Dict[str, Any]:
    """Keep known ids, each in its first suggestion only; every issue the model left out gets a suggestion of its own
    (class `unsorted`)."""
    known = {i["issue_id"]: i for i in issues}
    seen: set = set()
    groups = []
    for s in result.get("suggestions") or []:
        if not isinstance(s, dict):
            continue
        ids = []
        for x in s.get("issue_ids") if isinstance(s.get("issue_ids"), list) else []:
            x = str(x)
            if x not in known:
                continue
            if x in seen:
                run.warn(f"consolidation put {x} in more than one suggestion; kept the first")
                continue
            seen.add(x)
            ids.append(x)
        if not ids:
            continue
        from .stages import choice  # noqa: PLC0415

        cls = choice(s.get("class"), SUGGESTION_CLASSES, "unsorted", f"group {s.get('title')!r} class", run.warnings)
        groups.append({"title": " ".join(str(s.get("title") or "").split()), "class": cls, "issue_ids": ids,
                       "why": " ".join(str(s.get("why") or "").split())})
    missing = [i for i in issues if i["issue_id"] not in seen]
    if missing:
        run.warn(f"consolidation left out {len(missing)} issue(s); each is listed as its own unsorted suggestion")
    groups += [single(i) for i in missing]
    return {"key": key, "n_issues": len(issues), "suggestions": groups}


def single(issue: Dict[str, Any]) -> Dict[str, Any]:
    """An issue in a group of its own, when the consolidation did not place it."""
    return {"title": f"{issue['risk_name']} ({issue['claim_id']})", "class": "unsorted", "issue_ids": [issue["issue_id"]], "why": ""}


def load_consolidation(run) -> Dict[str, Any]:
    path = run.path(CONSOLIDATION_FILE)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
