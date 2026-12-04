"""Load, validate and index the risk library (taxonomy.yaml + sources/*.yaml).

The taxonomy is hand-edited. Each risk applies to every method family and is routed by claim type only;
method-specific knowledge lives in the source findings, each of which declares `maps_to: [risk_id, ...]`.
`build_index` checks every link and writes the reverse index (risk -> findings) and a routing table to
index.json.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .common import PipelineError, data_dir, utc_now, write_json



LIBRARY_DIR = data_dir("library")

ANY = "any"
# Retrieval order of findings within a method-family rank: theoretical first, argued last.
EVIDENCE_KINDS = ("theoretical", "mixed", "empirical", "argued")
EVIDENCE_RANK = {kind: rank for rank, kind in enumerate(EVIDENCE_KINDS)}
# Retrieval order by how a finding relates to the claim's method families (Library.family_match).
MATCH_RANK = {"family": 0, "group": 1, "any": 2}
# A claim whose method fits none of the families; it has no group, so it sees only findings for any method.
OTHER = "other"

RISK_FIELDS = (
    "risk_id", "name", "definition", "claim_types", "diagnostic_questions", "applies_when",
    "does_not_apply_when", "recommended_controls",
)
RISK_REQUIRED = RISK_FIELDS
SOURCE_REQUIRED = ("source_id", "title", "authors", "year", "url", "evidence_kind", "summary", "findings")
FINDING_REQUIRED = (
    "finding_id", "method_families", "evidence_kind", "setting", "finding", "implication",
    "maps_to", "control", "applies_when", "anchor",
)
# Fields of a method family in taxonomy.yaml (method_families.<group>.families.<family>).
FAMILY_FIELDS = ("explanation_produced", "checked_by_querying_model", "fit_measured_by", "example_methods")


def _yaml():
    try:
        import yaml  # noqa: PLC0415 - optional dependency, only the risk pipeline needs it
    except ImportError as exc:
        raise PipelineError("the risk pipeline needs PyYAML: pip install pyyaml") from exc
    return yaml


def load_yaml(path: Path) -> Any:
    with path.open(encoding="utf-8") as handle:
        return _yaml().safe_load(handle)


@dataclass
class Library:
    root: Path
    taxonomy: Dict[str, Any]
    risks: Dict[str, Dict[str, Any]]
    sources: Dict[str, Dict[str, Any]]
    findings: Dict[str, Dict[str, Any]]  # finding_id -> finding (with source_id added)
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    # ---------------------------------------------------------------- vocabulary

    @property
    def claim_types(self) -> List[str]:
        return list(self.taxonomy.get("claim_types", {}))

    @property
    def family_groups(self) -> Dict[str, Dict[str, Any]]:
        """The taxonomy's method-family groups (group -> {explanation_produced, families}), without the `any` entry,
        which is the tag for findings that apply whatever the method, and without `other`, a family with no group."""
        return {g: spec for g, spec in (self.taxonomy.get("method_families") or {}).items() if g not in (ANY, OTHER)}

    @property
    def method_families(self) -> List[str]:
        """The method families a claim or finding can name: the leaves of every group, in taxonomy order, then `other`
        when the taxonomy defines it."""
        leaves = [fam for spec in self.family_groups.values() for fam in ((spec or {}).get("families") or {})]
        return leaves + ([OTHER] if OTHER in (self.taxonomy.get("method_families") or {}) else [])

    def family_group(self, family: str) -> Optional[str]:
        return next((g for g, spec in self.family_groups.items() if family in ((spec or {}).get("families") or {})), None)

    @property
    def version(self) -> str:
        return str(self.taxonomy.get("version", "0"))

    def fingerprint(self) -> str:
        """Hash of every library file, recorded in each run for reproducibility."""
        digest = hashlib.sha256()
        for path in sorted([self.root / "taxonomy.yaml", *(self.root / "sources").glob("*.yaml")]):
            digest.update(path.name.encode())
            digest.update(path.read_bytes())
        return digest.hexdigest()[:16]

    # ------------------------------------------------------------------- routing

    def family_match(self, finding: Dict[str, Any], families: Sequence[str]) -> Optional[str]:
        """How a finding relates to a claim's method families: "family" (it was shown for one of them), "group" (for
        another family in the same group), "any" (it applies whatever the method), or None (it does not apply)."""
        fams = set(finding.get("method_families") or [])
        if fams & set(families):
            return "family"
        groups = {self.family_group(f) for f in families} - {None}
        if groups & {self.family_group(f) for f in fams}:
            return "group"
        return "any" if ANY in fams else None

    def findings_for(self, risk_id: str, families: Optional[Sequence[str]] = None) -> List[Dict[str, Any]]:
        """Findings linked to a risk. With a claim's method families: findings for one of those families, then for
        another family in the same group, then for any method; findings for unrelated families are left out. Within
        each rank, by evidence kind (EVIDENCE_KINDS order). Without families: every linked finding, by evidence kind."""
        linked = [f for f in self.findings.values() if risk_id in f.get("maps_to", [])]
        if families is None:
            return sorted(linked, key=lambda f: (EVIDENCE_RANK.get(f.get("evidence_kind"), 9), f["finding_id"]))
        rank = {f["finding_id"]: MATCH_RANK.get(self.family_match(f, families)) for f in linked}
        kept = [f for f in linked if rank[f["finding_id"]] is not None]
        return sorted(kept, key=lambda f: (rank[f["finding_id"]], EVIDENCE_RANK.get(f.get("evidence_kind"), 9), f["finding_id"]))


def risk_matches(risk: Dict[str, Any], claim_types: Sequence[str]) -> Tuple[bool, List[str]]:
    """Routing predicate shared by the router and the index: a risk is a candidate for a claim when it lists
    `any` or one of the claim's types. Returns (match, the claim types it matched on)."""
    risk_types = risk.get("claim_types") or []
    matched = list(claim_types) if ANY in risk_types else [t for t in claim_types if t in risk_types]
    return bool(matched), matched


def load_library(root: Path = LIBRARY_DIR) -> Library:
    taxonomy_path = root / "taxonomy.yaml"
    if not taxonomy_path.exists():
        raise PipelineError(f"no taxonomy at {taxonomy_path}")
    taxonomy = load_yaml(taxonomy_path) or {}
    lib = Library(root=root, taxonomy=taxonomy, risks={}, sources={}, findings={})

    for risk in taxonomy.get("risks") or []:
        rid = risk.get("risk_id")
        if not rid:
            lib.errors.append(f"taxonomy: risk without risk_id: {risk.get('name')!r}")
            continue
        if rid in lib.risks:
            lib.errors.append(f"taxonomy: duplicate risk_id {rid}")
        lib.risks[rid] = risk

    for path in sorted((root / "sources").glob("*.yaml")):
        source = load_yaml(path) or {}
        sid = source.get("source_id")
        if not sid:
            lib.errors.append(f"{path.name}: missing source_id")
            continue
        if sid != path.stem:
            lib.errors.append(f"{path.name}: source_id {sid!r} does not match the file name")
        lib.sources[sid] = source
        for finding in source.get("findings") or []:
            fid = finding.get("finding_id")
            if not fid:
                lib.errors.append(f"{path.name}: finding without finding_id")
                continue
            if fid in lib.findings:
                lib.errors.append(f"{path.name}: duplicate finding_id {fid}")
            lib.findings[fid] = {**finding, "source_id": sid}

    validate(lib)
    return lib


def validate(lib: Library) -> None:
    families = set(lib.method_families) | {ANY}
    types = set(lib.claim_types) | {ANY}
    seen: Dict[str, str] = {}
    for group, spec in lib.family_groups.items():
        if not isinstance(spec, dict) or not spec.get("families"):
            lib.errors.append(f"taxonomy:method_families.{group}: a group needs explanation_produced and families")
            continue
        for fam, fspec in spec["families"].items():
            if fam in seen or fam in (ANY, OTHER):
                lib.errors.append(f"taxonomy:method_families.{group}.{fam}: family name already used ({seen.get(fam, ANY)})")
            seen[fam] = group
            missing = [k for k in FAMILY_FIELDS if not (fspec or {}).get(k)]
            if missing:
                lib.errors.append(f"taxonomy:method_families.{group}.{fam}: missing {', '.join(missing)}")
    for rid, risk in lib.risks.items():
        where = f"taxonomy:{rid}"
        for key in RISK_REQUIRED:
            if key not in risk:
                lib.errors.append(f"{where}: missing field {key}")
        for key in risk:
            if key not in RISK_FIELDS:
                lib.errors.append(f"{where}: unknown field {key} (a risk has {', '.join(RISK_FIELDS)})")
        for ctype in risk.get("claim_types") or []:
            if ctype not in types:
                lib.errors.append(f"{where}: unknown claim_type {ctype!r}")
        if not risk.get("claim_types"):
            lib.errors.append(f"{where}: empty claim_types (use [any])")
        if not risk.get("recommended_controls"):
            lib.errors.append(f"{where}: no recommended_controls (the fallback when no finding applies)")

    for sid, source in lib.sources.items():
        for key in SOURCE_REQUIRED:
            if key not in source:
                lib.errors.append(f"sources/{sid}: missing field {key}")

    for fid, finding in lib.findings.items():
        where = f"sources/{finding['source_id']}:{fid}"
        if not fid.startswith(finding["source_id"] + "."):
            lib.errors.append(f"{where}: finding_id must start with '{finding['source_id']}.'")
        for key in FINDING_REQUIRED:
            if key not in finding:
                lib.errors.append(f"{where}: missing field {key}")
        if finding.get("evidence_kind") not in EVIDENCE_KINDS:
            lib.errors.append(f"{where}: evidence_kind {finding.get('evidence_kind')!r} not in {EVIDENCE_KINDS}")
        for fam in finding.get("method_families") or []:
            if fam not in families:
                lib.errors.append(f"{where}: unknown method_family {fam!r}")
        if not finding.get("maps_to"):
            lib.errors.append(f"{where}: maps_to is empty")
        for rid in finding.get("maps_to") or []:
            if rid not in lib.risks:
                lib.errors.append(f"{where}: maps_to names unknown risk {rid!r}")

    for rid in lib.risks:
        if not lib.findings_for(rid):
            lib.warnings.append(f"taxonomy:{rid}: no source finding supports this risk (seed only)")


def build_index(lib: Library) -> Dict[str, Any]:
    """Reverse index and routing table, consumed by the router and by agents using the skill directly."""
    if lib.errors:
        raise PipelineError("risk library has errors:\n  " + "\n  ".join(lib.errors))
    risks_out: Dict[str, Any] = {}
    for rid, risk in lib.risks.items():
        linked = lib.findings_for(rid)
        risks_out[rid] = {
            "name": risk["name"],
            "claim_types": risk["claim_types"],
            "findings": [f["finding_id"] for f in linked],
            "sources": sorted({f["source_id"] for f in linked}),
        }
    routes = {ctype: [risk["risk_id"] for risk in lib.risks.values() if risk_matches(risk, [ctype])[0]]
              for ctype in lib.claim_types}
    findings_by_family = {
        family: {rid: [f["finding_id"] for f in lib.findings_for(rid, [family])] for rid in lib.risks}
        for family in lib.method_families
    }
    always = [risk["risk_id"] for risk in lib.risks.values() if all(risk_matches(risk, [t])[0] for t in lib.claim_types)]
    return {
        "generated_at": utc_now(),
        "library_version": lib.version,
        "library_fingerprint": lib.fingerprint(),
        "counts": {
            "risks": len(lib.risks),
            "sources": len(lib.sources),
            "findings": len(lib.findings),
        },
        "always_checked": sorted(set(always)),
        "risks": risks_out,
        "findings": {
            fid: {"source_id": f["source_id"], "maps_to": f["maps_to"], "evidence_kind": f["evidence_kind"],
                  "method_families": f["method_families"]}
            for fid, f in sorted(lib.findings.items())
        },
        "routes": routes,
        "findings_by_family": findings_by_family,
        "warnings": lib.warnings,
    }


def write_index(lib: Library, target: Optional[Path] = None) -> Path:
    target = target or lib.root / "index.json"
    write_json(target, build_index(lib))
    return target


def library_summary(lib: Library) -> str:
    index = build_index(lib)
    lines = [f"risk library v{lib.version} ({index['library_fingerprint']}): "
             f"{index['counts']['risks']} risks, "
             f"{index['counts']['sources']} sources, {index['counts']['findings']} findings"]
    unsupported = [w.split(":")[1] for w in lib.warnings if "no source finding" in w]
    if unsupported:
        lines.append(f"seed-only risks (no finding yet): {', '.join(unsupported)}")
    for fam in lib.method_families:
        bare = [rid for rid in lib.risks if not lib.findings_for(rid, [fam])]
        if bare:
            lines.append(f"{fam}: general controls only (no finding) for {', '.join(bare)}")
    return "\n".join(lines)


def dump_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=1)
