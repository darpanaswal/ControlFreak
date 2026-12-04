"""JSON schemas for the LLM steps (extract, judge, consolidate).

The schemas enforce structure only (objects, arrays, required fields); choices
from a fixed list are described, not enforced, and checked by the pipeline (see
_enum and judge_schema). and are built from the library vocabulary
so enums always match the taxonomy.
"""

from __future__ import annotations

from typing import Any, Dict, List, Sequence

ASSESSMENT_STATUSES = ["addressed", "partially_addressed", "unaddressed", "not_applicable", "unclear"]
SEVERITIES = ["high", "medium", "low", "none"]
IMPORTANCE = ["headline", "supporting", "minor"]
# How much a generalised claim depends on one item it rests on: its claim role (claim definition, "Rests on").
CLAIM_ROLES = ["central", "supporting", "minor"]
CLAIM_KINDS = ["empirical", "generalised", "theoretical_result"]
# Kinds judged against the risk library. Generalised claims and theoretical results are not judged: the report shows
# each generalised claim with the empirical claims and theoretical results it rests on.
ASSESSED_KINDS = ("empirical",)
VERDICTS = ["supported", "partially_supported", "fragile", "underspecified", "overextended", "not_assessable"]
# Statuses that become issues in issues.jsonl.
ACTIONABLE = ("unaddressed", "partially_addressed", "unclear")


def _str() -> Dict[str, Any]:
    return {"type": "string"}


def _enum(values: Sequence[str]) -> Dict[str, Any]:
    """A choice from a fixed list, stated for the model but not enforced by the schema. With `claude -p --json-schema`
    a value outside an enum makes the CLI reject the whole answer and the model write all of it again, and some
    calls never produce a valid one (2026-11-19: a mistyped finding id, a verdict outside the list). The pipeline
    checks every choice itself (stages.choice), maps an unknown value to a stated default and records it."""
    return {"type": "string", "description": "one of: " + ", ".join(values)}


def _obj(props: Dict[str, Any]) -> Dict[str, Any]:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def claims_schema(claim_types: List[str], method_families: List[str]) -> Dict[str, Any]:
    claim = _obj({
        "claim_id": _str(),
        "kind": _enum(CLAIM_KINDS),
        "rests_on": {"type": "array", "items": _obj({"claim_id": _str(), "role": _enum(CLAIM_ROLES)})},
        "text": _str(),
        "quote": _str(),
        "location": _str(),
        "claim_types": {"type": "array", "items": _enum(claim_types)},
        "method_families": {"type": "array", "items": _enum(method_families)},
        "evidence": {"type": "array", "items": _str()},
        "models": {"type": "array", "items": _str()},
        "importance": _enum(IMPORTANCE),
        "scope": _str(),
    })
    return _obj({"paper_summary": _str(), "claims": {"type": "array", "items": claim}})


def judge_schema(risk_ids: List[str], finding_ids: List[str]) -> Dict[str, Any]:
    """The judge's answer, shaped from what failed with Haiku through `claude -p --json-schema` (2026-11-19, replays
    of one request): the CLI rejects the whole ~8 KB answer for any slip and makes the model write it again, and some
    calls never produce a valid one.
    - `risk_assessments` has one required property per candidate risk, so a valid answer assesses every risk. (A list
      let an answer leave risks out, or be empty.) It is not called `assessments`: the model then often wrapped its
      whole answer in an `assessments` key. It comes first, so the risks are assessed before the verdict.
    - Extra keys under it are allowed (the model sometimes adds a stray `<risk>_placeholder`); the pipeline drops
      anything that is not a candidate risk.
    - `unmapped_issues` is optional (usually empty): the model often left it out after the long risk block."""
    finding_items = _enum(finding_ids) if finding_ids else _str()
    assessment = _obj({
        "status": _enum(ASSESSMENT_STATUSES),
        "severity": _enum(SEVERITIES),
        "rationale": _str(),
        "evidence_in_paper": _str(),
        "finding_ids": {"type": "array", "items": finding_items},
        "recommended_test": _str(),
        "test_basis": {"type": "array", "items": finding_items},
    })
    unmapped = _obj({"name": _str(), "description": _str(), "why_no_risk_fits": _str()})
    risk_assessments = _obj({rid: assessment for rid in risk_ids})
    risk_assessments["additionalProperties"] = True
    schema = _obj({
        "risk_assessments": risk_assessments,
        "unmapped_issues": {"type": "array", "items": unmapped},
        "claim_verdict": _enum(VERDICTS),
        "verdict_rationale": _str(),
    })
    schema["required"] = ["risk_assessments", "claim_verdict", "verdict_rationale"]
    return schema



# Classes of a suggestion (a group of open issues, for presentation only) (prompts/5_consolidation.md), in report order. `unsorted`
# is never asked of the model: the pipeline gives it to issues the consolidation left out, or to every issue if the
# consolidation call failed.
SUGGESTION_CLASSES = ["key", "routine", "secondary", "minor"]
SUGGESTION_ORDER = {c: i for i, c in enumerate(SUGGESTION_CLASSES + ["unsorted"])}


def consolidate_schema(issue_ids: List[str]) -> Dict[str, Any]:
    suggestion = _obj({
        "title": _str(),
        "class": _enum(SUGGESTION_CLASSES),
        "issue_ids": {"type": "array", "items": _enum(issue_ids)},
        "why": _str(),
    })
    return _obj({"suggestions": {"type": "array", "items": suggestion}})
