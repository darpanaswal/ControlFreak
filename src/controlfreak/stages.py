"""The five pipeline stages, run over one or many papers.

Every stage reads the previous stage's file and writes its own, so a run can be
resumed, inspected or hand-corrected between stages (e.g. a person edits
claims.jsonl before routing). LLM stages send all papers' requests together so
local engines can batch them.
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .common import PROMPTS_DIR, PipelineError, log, read_jsonl, utc_now, write_json, write_jsonl
from .common import JsonRequest

from . import PIPELINE_VERSION
from .library import OTHER, Library, risk_matches
from .llm_runner import REFUSAL, LLMRunner, LLMTask
from .paper import CUT_NOTE, DEFAULT_MAX_CHARS, Paper, load_paper
from .schemas import (ACTIONABLE, ASSESSED_KINDS, ASSESSMENT_STATUSES, CLAIM_KINDS, CLAIM_ROLES, SEVERITIES, VERDICTS,
                      claims_schema, judge_schema)

# Pasted verbatim into the instructions of every LLM stage (prompts/README.md).
CLAIM_DEFINITION = PROMPTS_DIR / "claim_definition.md"
STAGES = ("extract", "route", "retrieve", "judge", "consolidate", "aggregate")
# Every prompt stays below this many tokens: Haiku 5.5 bills prompts above 100k tokens at 5x. Tokens are estimated from
# characters: the paper text with its own characters per token, measured from its extraction call (prompt_stats.json),
# or before that CHARS_PER_TOKEN_FLOOR (the lowest measured: 1.72 for a 41-page paper dense with tables); the rest of
# the prompt (instructions, claim, risks) is English prose, counted at ENGLISH_CHARS_PER_TOKEN.
PROMPT_TOKEN_LIMIT = 95_000
CHARS_PER_TOKEN_FLOOR = 1.7
ENGLISH_CHARS_PER_TOKEN = 3.5


@dataclass
class StageOptions:
    max_chars: int = DEFAULT_MAX_CHARS
    findings_per_risk: int = 5
    from_stage: Optional[str] = None  # recompute this stage and everything after it


@dataclass
class Run:
    """One paper's run directory and in-memory state."""

    target: Path
    out: Path
    paper: Optional[Paper] = None
    claims: List[Dict[str, Any]] = field(default_factory=list)
    routes: List[Dict[str, Any]] = field(default_factory=list)
    packs: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    judgements: List[Dict[str, Any]] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    timings: Dict[str, float] = field(default_factory=dict)
    failed: Optional[str] = None
    chars_per_token: float = CHARS_PER_TOKEN_FLOOR
    consolidation: Dict[str, Any] = field(default_factory=dict)
    incomplete: List[str] = field(default_factory=list)  # claims whose judge call failed (judged again next run)
    # The model's safety filter declined the paper's extraction (`refused`) or some judge calls (`refused_claims`): a
    # final outcome, kept and reported, never asked again with the same model (llm_runner.REFUSAL).
    refused: bool = False
    refused_claims: List[str] = field(default_factory=list)
    judge_system: Optional[str] = None  # the judges' system prompt (instructions + paper), built once per paper

    def path(self, name: str) -> Path:
        return self.out / name

    @property
    def llm_dir(self) -> Path:
        return self.out / "llm"

    def warn(self, message: str) -> None:
        self.warnings.append(message)
        log(f"[{self.out.name if self.paper is None else self.paper.paper_id}] warning: {message}")


def default_out_dir(target: Path) -> Path:
    """<folder>/controlfreak/ for a paper folder, <stem>_controlfreak/ next to a paper file."""
    return target / "controlfreak" if target.is_dir() else target.parent / f"{target.stem}_controlfreak"


def must_redo(stage: str, options: StageOptions) -> bool:
    return options.from_stage is not None and STAGES.index(stage) >= STAGES.index(options.from_stage)


def clear_stage(run: Run, stage: str) -> None:
    """Delete a stage's outputs (and its LLM responses) so it is recomputed."""
    names = {
        "extract": ["claims.jsonl", "prompt_stats.json", EXTRACT_WARNINGS],
        "route": ["routes.jsonl"],
        "retrieve": [],
        "judge": ["judgements.jsonl"],
        "consolidate": ["consolidation.json"],
        "aggregate": [],
    }[stage]
    for name in names:
        run.path(name).unlink(missing_ok=True)
    if stage == "retrieve" and run.path("context").exists():
        for p in run.path("context").glob("*.json"):
            p.unlink()
    if stage in ("extract", "judge", "consolidate") and run.llm_dir.exists():
        patterns = {"extract": ["extract.*"], "judge": ["judge_*"], "consolidate": ["consolidate_*"]}[stage]
        for pattern in patterns:
            for p in run.llm_dir.glob(pattern):
                p.unlink()


# --------------------------------------------------------------------------- which model answered

# <run folder>/models.json: per LLM stage, the provider, model and effort that answered it. Saved answers are reused, so
# without it a rerun with another model would quietly report the old model's answers as the new one's.
MODELS = "models.json"
SAVED_ANSWERS = {"extract": ("claims.jsonl", "llm/extract.response.json"), "judge": ("llm/judge_*.response.json", "judgements.jsonl"),
                 "consolidate": ("llm/consolidate_*.response.json",)}


def recorded_models(out: Path) -> Dict[str, Dict[str, Optional[str]]]:
    """Stage -> {provider, model, effort} for the LLM stages with saved answers in a run folder."""
    models: Dict[str, Dict[str, Optional[str]]] = {}
    if (out / MODELS).exists():
        models = json.loads((out / MODELS).read_text(encoding="utf-8"))
    elif (out / "run_state.json").exists():  # made by version 1.0: one model per run, its effort not recorded
        provider, _, model = str(json.loads((out / "run_state.json").read_text(encoding="utf-8")).get("model") or "").partition(":")
        if model:
            models = {stage: {"provider": provider, "model": model, "effort": None} for stage in SAVED_ANSWERS}
    return {stage: models[stage] for stage, patterns in SAVED_ANSWERS.items()
            if stage in models and any(any(out.glob(p)) for p in patterns)}


def same_model(a: Dict[str, Optional[str]], b: Dict[str, Optional[str]]) -> bool:
    """The same model at the same effort, through any provider (claude-code and api run the same Claude models)."""
    return a["model"] == b["model"] and (None in (a["effort"], b["effort"]) or a["effort"] == b["effort"])


def model_label(spec: Dict[str, Optional[str]]) -> str:
    return f"{spec['provider']}:{spec['model']}" + (f", {spec['effort']} effort" if spec["effort"] else "")


def models_label(models: Dict[str, Dict[str, Optional[str]]]) -> str:
    """One label when a single model answered every stage, else one per stage."""
    labels = {stage: model_label(spec) for stage, spec in models.items()}
    if len(set(labels.values())) <= 1:
        return next(iter(labels.values()), "")
    return "; ".join(f"{stage}: {label}" for stage, label in labels.items())


def check_models(runs: List[Tuple[Path, Path]], runner: LLMRunner, options: StageOptions) -> None:
    """Refuse to continue a folder's finished work with another model, unless --from-stage says from where it answers.
    `runs`: (paper, run folder) pairs. Raises PipelineError before any call or change."""
    if options.from_stage is not None:
        return
    conflicts = []
    for target, out in runs:
        latest = list(recorded_models(out).items())[-1:]
        conflicts += [f"{target}: {out} was made with {model_label(spec)}" for _, spec in latest if not same_model(spec, runner.config.spec)]
    if conflicts:
        raise PipelineError("\n  ".join([f"this run uses {model_label(runner.config.spec)}, but its output folder holds another model's answers:",
                                         *conflicts]) + "\nTo continue that run, pass its --provider, --model and --effort. To diagnose the paper "
                            "with this model too, write to another folder (--out or --out-root). To redo the work with this model, add "
                            "--from-stage extract (or a later stage, to keep the answers before it).")


def claim_stage(run: Run, stage: str, runner: LLMRunner) -> None:
    """Before a stage's calls: record which model answers them. A stage is never answered by two models."""
    models, spec = recorded_models(run.out), runner.config.spec
    old = models.get(stage)
    if old and not same_model(old, spec):
        raise PipelineError(f"its {stage} step was partly answered by {model_label(old)}, not {model_label(spec)}: pass that model "
                            f"to finish it, or --from-stage {stage} to redo it")
    write_json(run.path(MODELS), {**models, stage: spec})


# --------------------------------------------------------------------------- stage 1


def fill(template: str, **values: str) -> str:
    for key, value in values.items():
        template = template.replace("{{" + key + "}}", value)
    return template


def claim_definition() -> str:
    """The one definition of a claim and of atomization. The extractor prompt and the guidelines that
    judges and annotators use to check extractions both include it verbatim, so they cannot drift apart."""
    return CLAIM_DEFINITION.read_text(encoding="utf-8").strip()


def vocabulary_list(mapping: Dict[str, str]) -> str:
    return "\n".join(f"  - `{key}`: {desc}" for key, desc in mapping.items())


FAMILY_FIELD_LABELS = (("checked_by_querying_model", "Checked by querying the model"),
                       ("fit_measured_by", "Fit measured by"), ("example_methods", "Example methods"))


def family_vocabulary(lib: Library) -> str:
    """The method families as the taxonomy states them, grouped, every field verbatim. One text for the extractor and
    for anything that checks its output, so the two see the same definitions."""
    lines = []
    for group, spec in lib.family_groups.items():
        lines.append(f"  {group}: {spec.get('explanation_produced', '')}")
        for fam, fspec in (spec.get("families") or {}).items():
            lines.append(f"    - `{fam}`: {fspec.get('explanation_produced', '')}")
            lines += [f"      {label}: {fspec[key]}" for key, label in FAMILY_FIELD_LABELS if fspec.get(key)]
    other = (lib.taxonomy.get("method_families") or {}).get(OTHER)
    if other:
        lines.append(f"  - `{OTHER}`: {other.get('explanation_produced', '')}")
    return "\n".join(lines)


def fit_paper(paper_text: str, other_chars: int, chars_per_token: float) -> str:
    """The paper text (at `chars_per_token`) cut from its end so that a prompt holding it and `other_chars` characters
    of English stays below PROMPT_TOKEN_LIMIT tokens."""
    room = int((PROMPT_TOKEN_LIMIT - other_chars / ENGLISH_CHARS_PER_TOKEN) * chars_per_token) - len(CUT_NOTE) - 2
    if len(paper_text) <= room + len(CUT_NOTE) + 2:
        return paper_text
    return paper_text[:max(0, room)] + "\n\n" + CUT_NOTE


def extract_task(run: Run, lib: Library, options: StageOptions) -> LLMTask:
    system = system_instructions("extract", lib)
    head =f"Paper title: {run.paper.title}\n\nPaper text:\n<<<\n"
    text = fit_paper(run.paper.text, len(system) + len(head) + 4, CHARS_PER_TOKEN_FLOOR)
    if text != run.paper.text:  # the judges then see the same, shorter text
        run.warn(f"paper text cut to {len(text)} characters to keep prompts below {PROMPT_TOKEN_LIMIT} tokens")
        run.paper.text = text
    user = f"{head}{run.paper.text}\n>>>"
    schema = claims_schema(lib.claim_types, lib.method_families)
    return LLMTask(f"{run.paper.paper_id}:extract", JsonRequest(f"{run.paper.paper_id}:extract", system, user, schema, "claims"), run.llm_dir / "extract")


STAGE_INSTRUCTIONS = {"extract": "1_claim_extraction", "judge": "4_judging", "consolidate": "5_consolidation"}


def system_instructions(stage: str, lib: Optional[Library]) -> str:
    """A stage's system instructions as the model receives them, without the paper (prompts/README.md). The judge's
    system prompt then continues with the paper title and text; the extractor gets those as its user message."""
    if stage == "extract":
        return fill((PROMPTS_DIR / "1_claim_extraction.md").read_text(encoding="utf-8"), claim_definition=claim_definition(),
                    claim_types=vocabulary_list(lib.taxonomy["claim_types"]), method_families=family_vocabulary(lib))
    if stage == "judge":
        return fill((PROMPTS_DIR / "4_judging.md").read_text(encoding="utf-8"), claim_definition=claim_definition())
    if stage == "consolidate":
        from .consolidate import _system  # noqa: PLC0415

        return _system()
    raise PipelineError(f"no LLM stage {stage!r}: one of {', '.join(STAGE_INSTRUCTIONS)}")


def claim_key(claim: Dict[str, Any]) -> str:
    """Fingerprint of the fields routing and judging depend on; changes when a person edits the claim."""
    import hashlib  # noqa: PLC0415

    payload = json.dumps([claim.get("text"), sorted(claim.get("claim_types") or []), sorted(claim.get("method_families") or []),
                          claim.get("kind"), claim.get("rests_on") or []])  # roles only weight priority (aggregate), not judging
    return hashlib.sha1(payload.encode()).hexdigest()[:10]


def judge_key(claim: Dict[str, Any], pack: Dict[str, Any]) -> str:
    """Fingerprint of a judge input: the claim, its candidate risks and retrieved findings."""
    import hashlib  # noqa: PLC0415

    payload = claim_key(claim) + "|" + json.dumps(pack["risks"], sort_keys=True)
    return hashlib.sha1(payload.encode()).hexdigest()[:10]


def _norm(text: str) -> str:
    """Lower-case letters and digits only; NFKC first, so PDF ligatures ("\ufb01rst") read as their letters ("first")."""
    return re.sub(r"[^a-z0-9]+", " ", unicodedata.normalize("NFKC", text).lower()).strip()


def compact_for_quotes(text: str) -> Tuple[str, str]:
    """The paper text as quotes are matched against, normalized with spaces removed: as extracted (for quotes of table
    rows), and without lines that hold only a number (page and line numbers, figure ticks), which PDF extraction
    puts inside sentences."""
    kept = [line for line in text.splitlines() if not re.fullmatch(r"\s*[-+]?\d+([.,]\d+)?\s*", line)]
    return _norm(text).replace(" ", ""), _norm("\n".join(kept)).replace(" ", "")


def quote_in_text(quote: str, compact_text: str, max_pieces: int = 3, max_gap: int = 6000, max_skip: int = 15) -> bool:
    """Whether a quote occurs in the paper text, near-verbatim. Comparison ignores case, whitespace and punctuation
    (robust to PDF de-hyphenation, "probe-\\nbased"). The quote may occur as up to `max_pieces` in-order pieces of
    at least 20 characters, at most `max_gap` characters apart (a sentence split by a page break, a figure or line
    numbers), and up to `max_skip` of its characters, and no more than a tenth of them, may be unmatched in total (a
    word the PDF text dropped, such as math, or a one-word slip in the quote). An invented quote fails: it has no long
    verbatim pieces."""
    q = _norm(quote).replace(" ", "")
    if not q:
        return False
    max_skip = min(max_skip, len(q) // 10)
    if q in compact_text:
        return True

    def longest(i: int, start: int, end: int) -> int:
        lo, hi = 0, len(q) - i
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if compact_text.find(q[i:i + mid], start, end) >= 0:
                lo = mid
            else:
                hi = mid - 1
        return lo

    i, start, end, skipped, pieces = 0, 0, len(compact_text), 0, 0
    while i < len(q):
        n = longest(i, start, end)
        if n < min(20, len(q) - i):
            if skipped < max_skip:  # skip one unmatched character of the quote and try again
                i, skipped = i + 1, skipped + 1
                continue
            return False
        pieces += 1
        if pieces > max_pieces:
            return False
        at = compact_text.find(q[i:i + n], start, end)
        i, start = i + n, at + n
        end = min(len(compact_text), start + max_gap)
    return pieces > 0


def choice(value: Any, allowed: Sequence[str], default: str, what: str, warnings: Optional[List[str]] = None) -> str:
    """A model's choice from a fixed list (the schema describes the list but does not enforce it, see schemas._enum):
    matched ignoring case, spaces and hyphens; anything else becomes `default`, recorded in `warnings`."""
    key = re.sub(r"[\s-]+", "_", str(value or "").strip().lower())
    for option in allowed:
        if key == option.lower():
            return option
    if warnings is not None and value not in (None, ""):
        warnings.append(f"{what}: {value!r} is not one of {', '.join(allowed)}; read as {default!r}")
    return default


def clean_claims(raw_claims: List[Dict[str, Any]], paper_text: str, families: List[str],
                 claim_types: Optional[List[str]] = None, warnings: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """Drop exact repeats, renumber C1..Cn (and the `rests_on`
    the items each claim rests on with them, keeping only generalised claims resting on empirical claims and
    theoretical results), keep only known method families and claim types, check each quote occurs in the paper. The
    model gives each item a generalised claim rests on as {claim_id, role} (its claim role); a cleaned claim has `rests_on` (the ids) and `rests_on_roles` (id -> role). Every choice is
    checked with `choice`; values that are not in their list are recorded in `warnings`."""
    from .schemas import IMPORTANCE  # noqa: PLC0415

    def pick(values: Any, allowed: List[str], what: str) -> List[str]:
        out = []
        for v in values if isinstance(values, list) else [values] if values else []:
            c = choice(v, allowed, "", what, warnings)
            if c and c not in out:
                out.append(c)
        return out

    compact_texts = compact_for_quotes(paper_text)
    claims, seen, new_id = [], set(), {}
    for raw in raw_claims:
        key = _norm(raw.get("text", ""))
        if not key or key in seen:
            continue
        seen.add(key)
        claim = known_fields(raw, CLAIM_FIELDS | {"claim_type"}, f"claim {raw.get('claim_id')}", warnings)
        new_id[str(raw.get("claim_id"))] = claim["claim_id"] = f"C{len(claims) + 1}"
        cid = claim["claim_id"]
        claim["kind"] = choice(claim.get("kind"), CLAIM_KINDS, "empirical", f"{cid} kind", warnings)
        claim["importance"] = choice(claim.get("importance"), IMPORTANCE, "supporting", f"{cid} importance", warnings)
        fams = pick(claim.get("method_families"), families, f"{cid} method family")
        # `other` only when nothing else fits; a claim with no family left gets `other` (if the taxonomy has it).
        claim["method_families"] = [f for f in fams if f != OTHER] or ([OTHER] if OTHER in families else [])
        types = claim.get("claim_types") or ([claim["claim_type"]] if claim.get("claim_type") else [])
        claim.pop("claim_type", None)
        claim["claim_types"] = pick(types, claim_types, f"{cid} claim type") if claim_types is not None else list(dict.fromkeys(types))
        # Guard against invented claims: the quote should occur in the paper.
        claim["quote_found"] = any(quote_in_text(claim.get("quote", ""), t) for t in compact_texts)
        claims.append(claim)
    kinds = {c["claim_id"]: c["kind"] for c in claims}
    for c in claims:
        roles: Dict[str, str] = {}
        for link in (c.get("rests_on") or []) if c["kind"] == "generalised" else []:
            old, role = (link.get("claim_id"), link.get("role")) if isinstance(link, dict) else (link, None)
            x = new_id.get(str(old))
            if x and x != c["claim_id"] and kinds.get(x) in ("empirical", "theoretical_result") and x not in roles:
                roles[x] = (choice(role, CLAIM_ROLES, "supporting", f"{c['claim_id']} claim role", warnings) if role
                            else (c.get("rests_on_roles") or {}).get(str(old), "supporting"))
        c["rests_on"], c["rests_on_roles"] = list(roles), roles
    return claims


def drop_unlinked(claims: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """By the claim definition a generalised claim rests on at least one listed item: one that rests on none is not a
    claim. Returns (kept claims renumbered C1..Cn with what they rest on, dropped claims)."""
    dropped = [c for c in claims if c["kind"] == "generalised" and not c["rests_on"]]
    kept = [c for c in claims if c not in dropped]
    new_id = {}
    for i, c in enumerate(kept, 1):
        new_id[c["claim_id"]] = c["claim_id"] = f"C{i}"
    for c in kept:
        roles = c.get("rests_on_roles") or {}
        c["rests_on"] = [new_id[x] for x in c["rests_on"] if x in new_id]
        c["rests_on_roles"] = {new_id[x]: r for x, r in roles.items() if x in new_id}
    return kept, dropped


# What the checks of the model's extraction flagged (labels outside the taxonomy, quotes not in the paper, dropped
# claims), kept beside claims.jsonl: a later run reuses claims.jsonl without checking the answer again, and its
# run_state.json must still list them (the analysis of the model's mistakes reads them there).
EXTRACT_WARNINGS = "extract_warnings.json"


def restore_extract_warnings(run: Run, task: LLMTask, lib: Library) -> None:
    """Add the warnings of a reused extraction to the run. A run folder from before they were kept gets them by
    checking the model's saved answer again (claims.jsonl is left as it is: it may hold a person's corrections)."""
    path = run.path(EXTRACT_WARNINGS)
    if path.exists():
        run.warnings.extend(json.loads(path.read_text(encoding="utf-8")))
        return
    from .llm_runner import read_response  # noqa: PLC0415
    cached = read_response(task)
    if cached is None or cached[0] is None:
        return
    check = Run(target=run.target, out=run.out, paper=run.paper)
    postprocess_claims(check, cached[0], lib, quiet=True)
    write_json(path, check.warnings)
    run.warnings.extend(check.warnings)


def postprocess_claims(run: Run, result: Dict[str, Any], lib: Library, quiet: bool = False) -> List[Dict[str, Any]]:
    """The model's claims, checked (see clean_claims and drop_unlinked); what the checks flag goes to run.warnings
    (`quiet`: without printing it)."""
    warn = run.warnings.append if quiet else run.warn
    notes: List[str] = []
    claims = clean_claims(result.get("claims") or [], run.paper.text, lib.method_families, lib.claim_types, notes)
    for note in notes:
        warn(note)
    claims, dropped = drop_unlinked(claims)
    for c in dropped:
        warn(f"dropped a generalised claim that rests on no empirical claim or theoretical result: \"{c['text']}\"")
    for claim in claims:
        if not claim["quote_found"]:
            warn(f"{claim['claim_id']}: quote not found verbatim in the paper text; check the claim")
        claim["paper_id"] = run.paper.paper_id
        claim["review"] = {"status": "unreviewed", "by": None}
    if not claims:
        raise PipelineError("claim extraction returned no claims")
    return claims


# --------------------------------------------------------------------------- stage 2


def route_claim(claim: Dict[str, Any], lib: Library) -> Dict[str, Any]:
    """Candidate risks for an empirical claim, in taxonomy order: every risk that lists one of the claim's types.
    Other kinds get none: they are not judged against the library."""
    assessed = claim.get("kind") in ASSESSED_KINDS
    candidates = []
    for risk in lib.risks.values() if assessed else []:
        ok, matched = risk_matches(risk, claim.get("claim_types") or [])
        if ok:
            candidates.append({"risk_id": risk["risk_id"], "matched_types": matched})
    if assessed and not claim.get("claim_types"):
        candidates = []
    return {
        "claim_id": claim["claim_id"],
        "claim_key": claim_key(claim),
        "claim_types": claim.get("claim_types") or [],
        "method_families": claim["method_families"],
        "candidates": candidates,
    }


# --------------------------------------------------------------------------- stage 3


def citation(source: Dict[str, Any]) -> str:
    authors = source.get("authors") or []
    first = authors[0].split()[-1] if authors else "?"
    etal = " et al." if len(authors) > 2 else (f" & {authors[1].split()[-1]}" if len(authors) == 2 else "")
    return f"{first}{etal} {source.get('year', '')}".strip()


def build_pack(route: Dict[str, Any], lib: Library, findings_per_risk: int) -> Dict[str, Any]:
    """The judge's context for one claim: each candidate risk with up to `findings_per_risk` findings for the claim's
    method families (or for any family), and its general controls, which the judge adapts to the paper when no
    finding's control fits."""
    risks = []
    for cand in route["candidates"]:
        risk = lib.risks[cand["risk_id"]]
        findings = []
        for f in lib.findings_for(risk["risk_id"], route["method_families"])[:findings_per_risk]:
            src = lib.sources[f["source_id"]]
            findings.append({
                "finding_id": f["finding_id"],
                "match": lib.family_match(f, route["method_families"]),
                "source": citation(src),
                "evidence_kind": f["evidence_kind"],
                "method_families": f["method_families"],
                "setting": " ".join(str(f["setting"]).split()),
                "finding": " ".join(str(f["finding"]).split()),
                "control": " ".join(str(f.get("control", "")).split()),
                "caveats": [" ".join(str(c).split()) for c in f.get("caveats") or []],
            })
        risks.append({
            "risk_id": risk["risk_id"],
            "name": risk["name"],
            "definition": " ".join(risk["definition"].split()),
            "applies_when": risk["applies_when"],
            "does_not_apply_when": risk["does_not_apply_when"],
            "diagnostic_questions": risk["diagnostic_questions"],
            "general_controls": [" ".join(c.split()) for c in risk["recommended_controls"]],
            "findings": findings,
        })
    pack = {"claim_id": route["claim_id"], "risks": risks}
    pack["approx_tokens"] = len(json.dumps(pack)) // 4
    return pack


MATCH_LABELS = {"family": "same method", "group": "related method", "any": "any method"}


def render_pack(pack: Dict[str, Any]) -> str:
    """Compact text rendering of the context pack for the judge prompt."""
    out = []
    for r in pack["risks"]:
        lines = [f"### risk_id: {r['risk_id']}",
                 f"{r['name']} {r['definition']}",
                 f"- applies when: {r['applies_when']}",
                 f"- does not apply when: {r['does_not_apply_when']}",
                 "- diagnostic questions: " + " | ".join(r["diagnostic_questions"])]
        for f in r["findings"]:
            lines.append(f"- finding {f['finding_id']} ({f['source']}, {f['evidence_kind']}; {', '.join(f['method_families'])}; "
                         f"{MATCH_LABELS.get(f.get('match'), 'same method')}): "
                         f"{f['finding']} Setting: {f['setting']}. Control: {f['control']}"
                         + "".join(f" Caveat: {c}" for c in f["caveats"]))
        if not r["findings"]:
            lines.append("- no finding in the library for this claim's method families")
        lines.append("- general controls: " + " | ".join(r["general_controls"]))
        out.append("\n".join(lines))
    return "\n\n".join(out)


# --------------------------------------------------------------------------- stage 4


CLAIM_VIEW = ("claim_id", "kind", "text", "quote", "location", "claim_types", "method_families", "evidence", "models", "scope")


def _judge_user(claim: Dict[str, Any], pack: Dict[str, Any]) -> str:
    claim_view = {k: claim.get(k) for k in CLAIM_VIEW}
    return (f"## Claim\n{json.dumps(claim_view, ensure_ascii=False, indent=1)}\n\n"
            f"## Candidate risks ({len(pack['risks'])}); assess every one\n\n{render_pack(pack)}")


def judge_system(run: Run) -> str:
    """The judge's system prompt for a paper: the instructions, then the paper. It is the same for every claim of the
    paper, so prompt caching stores it once and the paper's other judge calls read it (the CLI caches the system
    prompt as its own block). The paper text is cut, when it must be, once for the paper: to leave room for the
    longest claim-and-risks message among its claims."""
    if run.judge_system is not None:
        return run.judge_system
    instructions = system_instructions("judge", None)
    head = f"{instructions}\n\n## The paper\n\nPaper title: {run.paper.title}\n\nPaper text:\n<<<\n"
    longest = max((len(_judge_user(c, run.packs[c["claim_id"]])) for c in run.claims
                   if c.get("kind") in ASSESSED_KINDS and c["claim_id"] in run.packs), default=0)
    text = fit_paper(run.paper.text, len(head) + longest + 8, run.chars_per_token)
    if text != run.paper.text:
        run.warn(f"paper text cut to {len(text)} characters for its judges, to stay below {PROMPT_TOKEN_LIMIT} tokens")
    run.judge_system = head + text + "\n>>>\n"
    return run.judge_system


def judge_task(run: Run, claim: Dict[str, Any], pack: Dict[str, Any], lib: Library) -> LLMTask:
    """Judge an empirical claim against its candidate risks. The paper is in the system prompt (see judge_system);
    the user message is the claim and its candidate risks."""
    system = judge_system(run)
    user = _judge_user(claim, pack)
    risk_ids = [r["risk_id"] for r in pack["risks"]]
    finding_ids = sorted({f["finding_id"] for r in pack["risks"] for f in r["findings"]})
    schema = judge_schema(risk_ids, finding_ids)
    cid = f"{run.paper.paper_id}:judge:{claim['claim_id']}"
    return LLMTask(cid, JsonRequest(cid, system, user, schema, "judgement"), run.llm_dir / f"judge_{claim['claim_id']}_{judge_key(claim, pack)}")


def postprocess_judgement(run: Run, claim: Dict[str, Any], pack: Dict[str, Any], result: Dict[str, Any]) -> Dict[str, Any]:
    allowed = {r["risk_id"]: {f["finding_id"] for f in r["findings"]} for r in pack["risks"]}
    general = {r["risk_id"]: r["general_controls"] for r in pack["risks"]}
    in_pack = set().union(*allowed.values()) if allowed else set()
    by_risk: Dict[str, Dict[str, Any]] = {}
    raw = result.get("risk_assessments") or result.get("assessments") or {}
    # The schema keys assessments by risk id; a list (a hand-written or older answer) is read the same way.
    raw = [{**a, "risk_id": rid} if isinstance(a, dict) else {"risk_id": rid, "_not_an_object": True}
           for rid, a in raw.items()] if isinstance(raw, dict) else [a for a in raw if isinstance(a, dict)] if isinstance(raw, list) else []
    cid = claim["claim_id"]
    for a in raw:
        rid = a.get("risk_id")
        if a.get("_not_an_object"):
            if rid in allowed:
                run.warn(f"{cid}: the judge's entry for {rid} is not an assessment; marked unclear")
            continue
        if rid not in allowed:
            run.warn(f"{claim['claim_id']}: judge assessed non-candidate risk {rid!r}; dropped")
            continue
        if rid in by_risk:
            run.warn(f"{claim['claim_id']}: duplicate assessment for {rid}; kept the first")
            continue
        notes: List[str] = []
        a = known_fields(a, ASSESSMENT_FIELDS | {"risk_id"}, f"{cid} {rid}", notes)
        a["status"] = choice(a.get("status"), ASSESSMENT_STATUSES, "unclear", f"{cid} {rid} status", notes)
        a["severity"] = choice(a.get("severity"), SEVERITIES, "low", f"{cid} {rid} severity", notes)
        for note in notes:
            run.warn(note)
        for key in ("rationale", "evidence_in_paper", "recommended_test"):
            a[key] = str(a.get(key) or "")
        ids = lambda v: [str(x) for x in v] if isinstance(v, list) else []  # noqa: E731
        a["finding_ids"] = [f for f in ids(a.get("finding_ids")) if f in allowed[rid]]
        a["test_basis"] = list(dict.fromkeys(f for f in ids(a.get("test_basis")) if f in in_pack))
        if a["status"] in ("addressed", "not_applicable"):
            a["severity"] = "none"
            a["recommended_test"] = ""
        a["recommended_test"] = " ".join(str(a.get("recommended_test") or "").split())
        if not a["recommended_test"]:
            a["test_basis"] = []
        # A test cites the findings whose control it adapts; one that cites none adapts the risk's general controls.
        a["control_source"] = ("finding" if a["test_basis"] else "general") if a["recommended_test"] else ""
        if a["status"] in ACTIONABLE and not a["recommended_test"]:
            # The judge gave no test for an open risk: the risk's general controls as they are, marked as not adapted.
            a["recommended_test"], a["control_source"] = "\n".join(general[rid]), "general_unadapted"
        if a["recommended_test"] and a["severity"] == "none":
            a["severity"] = "low"
        a["filled_by_pipeline"] = False
        by_risk[rid] = a
    missing = [rid for rid in allowed if rid not in by_risk]
    if missing:
        run.warn(f"{claim['claim_id']}: judge skipped {len(missing)} candidate risk(s): {', '.join(missing)}; marked unclear")
    for rid in missing:
        by_risk[rid] = {"risk_id": rid, "status": "unclear", "severity": "low", "rationale": "Not assessed by the judge.",
                        "evidence_in_paper": "", "finding_ids": [], "recommended_test": "\n".join(general[rid]),
                        "test_basis": [], "control_source": "general_unadapted" if general[rid] else "", "filled_by_pipeline": True}
    order = [r["risk_id"] for r in pack["risks"]]
    return {
        "claim_id": claim["claim_id"],
        "judge_key": judge_key(claim, pack),
        "claim_verdict": choice(result.get("claim_verdict"), VERDICTS, "not_assessable", f"{cid} verdict", run.warnings),
        "verdict_rationale": result.get("verdict_rationale", ""),
        "assessments": [by_risk[rid] for rid in order],
        "unmapped_issues": [u for u in result.get("unmapped_issues") or [] if isinstance(u, dict)],
    }


# The fields of a claim and of a risk assessment in the model's answers (the schemas). The CLI lets an answer carry
# other fields (claude_cli.open_schema); they are dropped here and recorded.
CLAIM_FIELDS = set(claims_schema([], [])["properties"]["claims"]["items"]["properties"])
ASSESSMENT_FIELDS = set(judge_schema(["_"], [])["properties"]["risk_assessments"]["properties"]["_"]["properties"])


def known_fields(raw: Dict[str, Any], fields: set, what: str, warnings: Optional[List[str]]) -> Dict[str, Any]:
    extra = [k for k in raw if k not in fields]
    if extra and warnings is not None:
        warnings.append(f"{what}: field(s) {', '.join(map(repr, extra))} are not in the answer format; dropped")
    return {k: v for k, v in raw.items() if k in fields}


def not_judged(claim: Dict[str, Any], error: str) -> Dict[str, Any]:
    """The record for an empirical claim whose judge call failed. It has no judge_key, so the next run judges the
    claim again; until then the report says the claim was not judged (never "no open risks")."""
    return {"claim_id": claim["claim_id"], "judge_key": None, "assessments": [], "unmapped_issues": [],
            "claim_verdict": "not_assessable", "verdict_rationale": "", "judge_error": error}


def guarded(run: "Run", stage: str, fn, *args):
    """Run one paper's step so that an error fails that paper only, never the batch: the reason goes to run.failed
    and an unexpected error's traceback to error.log in the paper's run folder."""
    import traceback  # noqa: PLC0415

    try:
        return fn(*args)
    except PipelineError as exc:
        run.failed = f"{stage}: {exc}"
    except Exception as exc:  # noqa: BLE001
        run.failed = f"{stage}: internal error: {exc!r} (traceback in error.log)"
        try:
            run.out.mkdir(parents=True, exist_ok=True)
            with open(run.path("error.log"), "a", encoding="utf-8") as fh:
                fh.write(f"--- {utc_now()} {stage}\n{traceback.format_exc()}\n")
        except OSError:
            pass
    log(f"{run.target}: {run.failed}")
    return None


def not_assessed(claim: Dict[str, Any], pack: Dict[str, Any]) -> Dict[str, Any]:
    """The record for a generalised claim or a theoretical result: no risks, no LLM call."""
    return {"claim_id": claim["claim_id"], "judge_key": judge_key(claim, pack), "assessments": [], "unmapped_issues": []}


# --------------------------------------------------------------------------- driver


def prepare(target: Path, out: Optional[Path], options: StageOptions) -> Run:
    run = Run(target=target, out=out or default_out_dir(target))
    run.out.mkdir(parents=True, exist_ok=True)
    run.paper = load_paper(target, max_chars=options.max_chars)
    for w in run.paper.warnings:
        run.warn(w)
    if options.from_stage:
        for stage in STAGES[STAGES.index(options.from_stage):]:
            clear_stage(run, stage)
    return run


def route_and_retrieve(run: Run, lib: Library, options: StageOptions) -> bool:
    """Stages 2 and 3 for one paper (deterministic)."""
    t = time.time()
    # Routing is cheap and deterministic, so it always reflects the current claims and taxonomy.
    run.routes = [route_claim(c, lib) for c in run.claims]
    write_jsonl(run.path("routes.jsonl"), run.routes)
    for r in run.routes:
        claim = next(c for c in run.claims if c["claim_id"] == r["claim_id"])
        if claim["kind"] in ASSESSED_KINDS and not r["claim_types"]:
            run.warn(f"{r['claim_id']}: no claim type, so no risk was checked; add claim_types in claims.jsonl")
        unknown = [f for f in r["method_families"] if f not in lib.method_families]
        if claim["kind"] in ASSESSED_KINDS and unknown:  # e.g. claims extracted before the families were renamed
            run.warn(f"{r['claim_id']}: method families {', '.join(unknown)} are not in the taxonomy, so only findings "
                     "for any method were used; re-extract (--from-stage extract) or fix method_families in claims.jsonl")
        elif claim["kind"] in ASSESSED_KINDS and r["method_families"] in ([], [OTHER]):
            run.warn(f"{r['claim_id']}: method fits no family, so only findings for any method were used")
    run.timings["route"] = round(time.time() - t, 3)
    t = time.time()
    (run.out / "context").mkdir(exist_ok=True)
    for route in run.routes:
        pack = build_pack(route, lib, options.findings_per_risk)
        write_json(run.out / "context" / f"{route['claim_id']}.json", pack)
        run.packs[route["claim_id"]] = pack
    run.timings["retrieve"] = round(time.time() - t, 3)
    return True


def run_pipeline(targets: List[Path], lib: Library, runner: LLMRunner, options: StageOptions,
                 out_dirs: Optional[List[Optional[Path]]] = None, stop_after: Optional[str] = None) -> List[Run]:
    """Run all stages over several papers. LLM stages are batched across papers."""
    from .aggregate import aggregate_run  # noqa: PLC0415

    out_dirs = out_dirs or [None] * len(targets)
    check_models([(Path(t), out or default_out_dir(Path(t))) for t, out in zip(targets, out_dirs)], runner, options)
    runs: List[Run] = []
    for target, out in zip(targets, out_dirs):
        run = Run(target=Path(target), out=out or default_out_dir(Path(target)))
        prepared = guarded(run, "paper", prepare, Path(target), out, options)
        runs.append(prepared if prepared is not None else run)
    live = [r for r in runs if r.failed is None]

    # 1. extract
    t0 = time.time()
    tasks = []
    for run in live:
        task = guarded(run, "extract", extract_task, run, lib, options)  # also cuts the paper text to the prompt limit
        if task is None:
            continue
        if run.path("claims.jsonl").exists():
            run.claims = guarded(run, "extract", lambda: list(read_jsonl(run.path("claims.jsonl")))) or []
            guarded(run, "extract", restore_extract_warnings, run, task, lib)
        else:
            guarded(run, "extract", claim_stage, run, "extract", runner)
            tasks.append((run, task))
    tasks = [t for t in tasks if t[0].failed is None]
    results = runner.run([t for _, t in tasks]) if tasks else {}
    for run, task in tasks:
        result, error = results[task.custom_id]
        if result is None and str(error).startswith(REFUSAL):
            run.refused = True
            run.failed = f"extract: {error} (final: not asked again)"
            continue
        if result is None:
            run.failed = f"extract: {error} (the next run calls again)"
            continue
        before = len(run.warnings)
        claims = guarded(run, "extract", postprocess_claims, run, result, lib)
        if claims is None:
            continue
        run.claims = claims
        write_jsonl(run.path("claims.jsonl"), run.claims)
        write_json(run.path(EXTRACT_WARNINGS), run.warnings[before:])
        write_json(run.path("paper_summary.json"), {"paper_summary": result.get("paper_summary", "")})
        usage = runner.task_usage.get(task.custom_id) or {}
        if usage.get("prompt_tokens"):  # the paper text's measured characters per token, for sizing its judge prompts
            other = usage["prompt_chars"] - len(run.paper.text)
            paper_tokens = usage["prompt_tokens"] - other / ENGLISH_CHARS_PER_TOKEN
            if paper_tokens > 0:
                write_json(run.path("prompt_stats.json"), {
                    "paper_chars_per_token": len(run.paper.text) / paper_tokens, "measured_on": "extract",
                    "prompt_tokens": usage["prompt_tokens"], "prompt_chars": usage["prompt_chars"]})
    for run in live:
        stats = run.path("prompt_stats.json")
        if stats.exists():
            run.chars_per_token = max(1.0, json.loads(stats.read_text()).get("paper_chars_per_token", CHARS_PER_TOKEN_FLOOR))
    for run in live:
        run.timings["extract"] = round(time.time() - t0, 2)
    live = [r for r in live if r.failed is None]
    if stop_after == "extract":
        return _finish(runs, lib, runner, options, stop_after)

    # 2. route + 3. retrieve (deterministic)
    for run in live:
        guarded(run, "route", route_and_retrieve, run, lib, options)
    live = [r for r in live if r.failed is None]
    if stop_after in ("route", "retrieve"):
        return _finish(runs, lib, runner, options, stop_after)

    # 4. judge: each empirical claim against its candidate risks. Generalised claims and theoretical results need no call.
    t0 = time.time()
    judged: Dict[int, Dict[str, Dict[str, Any]]] = {id(run): {} for run in live}
    previous = {id(run): {j["claim_id"]: j for j in read_jsonl(run.path("judgements.jsonl"))} for run in live}
    tasks = []
    for run in live:
        for claim in run.claims:
            cid, pack = claim["claim_id"], run.packs[claim["claim_id"]]
            old = previous[id(run)].get(cid)  # reuse a record only if neither the claim nor its candidate risks changed
            if old and old.get("judge_key") == judge_key(claim, pack):
                judged[id(run)][cid] = old
            elif claim["kind"] not in ASSESSED_KINDS:
                judged[id(run)][cid] = not_assessed(claim, pack)
            else:
                task = guarded(run, "judge", judge_task, run, claim, pack, lib)
                if task is None:
                    break
                tasks.append((run, claim, task))
    for run in {id(t[0]): t[0] for t in tasks}.values():
        guarded(run, "judge", claim_stage, run, "judge", runner)
    tasks = [t for t in tasks if t[0].failed is None]
    results = runner.run([t for _, _, t in tasks]) if tasks else {}
    for run, claim, task in tasks:
        result, error = results[task.custom_id]
        record = None
        if result is not None:
            try:
                record = postprocess_judgement(run, claim, run.packs[claim["claim_id"]], result)
            except Exception as exc:  # noqa: BLE001 - one bad answer must not take the paper down
                error = f"internal error reading the answer: {exc!r}"
        if record is None and str(error).startswith(REFUSAL):
            run.warn(f"{claim['claim_id']}: not judged: {error} (final: not asked again)")
            run.refused_claims.append(claim["claim_id"])
            record = {**not_judged(claim, str(error)), "refused": True}
        elif record is None:
            run.warn(f"{claim['claim_id']}: not judged ({error}); the next run judges it again")
            run.incomplete.append(claim["claim_id"])
            record = not_judged(claim, str(error))
        judged[id(run)][claim["claim_id"]] = record
    live = [r for r in live if r.failed is None]
    for run in live:
        run.judgements = [judged[id(run)][c["claim_id"]] for c in run.claims if c["claim_id"] in judged[id(run)]]
        if run.judgements:
            write_jsonl(run.path("judgements.jsonl"), run.judgements)
        run.timings["judge"] = round(time.time() - t0, 2)
    if stop_after == "judge":
        return _finish(runs, lib, runner, options, stop_after)

    # 5. consolidate: one call per paper groups the open issues into suggestions (key, routine, minor).
    from .aggregate import collect_issues  # noqa: PLC0415
    from .consolidate import CONSOLIDATION_FILE, consolidation_task, load_consolidation, postprocess_consolidation, single  # noqa: PLC0415

    t0 = time.time()
    live = [r for r in live if r.failed is None]
    ctasks = []
    for run in live:
        issues = guarded(run, "consolidate", collect_issues, run, lib)
        if issues is None:
            continue
        if not issues:
            run.consolidation = {"key": None, "n_issues": 0, "suggestions": []}
            continue
        task, key = consolidation_task(run, issues)
        old = load_consolidation(run)
        if old.get("key") == key:  # same issues, claims and prompt: reuse
            run.consolidation = old
        else:
            guarded(run, "consolidate", claim_stage, run, "consolidate", runner)
            ctasks.append((run, issues, task, key))
    ctasks = [t for t in ctasks if t[0].failed is None]
    results = runner.run([t for _, _, t, _ in ctasks]) if ctasks else {}
    for run, issues, task, key in ctasks:
        result, error = results[task.custom_id]
        if result is None:  # the report still lists every issue, unsorted; nothing is stored, so the next run retries
            run.warn(f"consolidation failed ({error}); suggestions are not grouped or classed")
            run.consolidation = {"key": "", "n_issues": len(issues), "suggestions": [single(i) for i in issues]}
            continue
        try:
            run.consolidation = postprocess_consolidation(run, issues, result, key)
        except Exception as exc:  # noqa: BLE001
            run.warn(f"consolidation answer unreadable ({exc!r}); suggestions are not grouped or classed")
            run.consolidation = {"key": "", "n_issues": len(issues), "suggestions": [single(i) for i in issues]}
            continue
        write_json(run.path(CONSOLIDATION_FILE), run.consolidation)
    for run in live:
        run.timings["consolidate"] = round(time.time() - t0, 2)
    if stop_after == "consolidate":
        return _finish(runs, lib, runner, options, stop_after)

    # 6. aggregate
    for run in [r for r in live if r.failed is None]:
        t = time.time()
        guarded(run, "aggregate", aggregate_run, run, lib, runner, options)
        run.timings["aggregate"] = round(time.time() - t, 3)
    return _finish(runs, lib, runner, options, None)


def _finish(runs: List[Run], lib: Library, runner: LLMRunner, options: StageOptions, stopped_after: Optional[str]) -> List[Run]:
    for run in runs:
        if run.failed:
            log(f"{run.target}: {'REFUSED' if run.refused else 'FAILED'}: {run.failed}")
        run.out.mkdir(parents=True, exist_ok=True)
        write_json(run.path("run_state.json"), {
            "pipeline_version": PIPELINE_VERSION,
            "updated_at": utc_now(),
            "target": str(run.target),
            "stopped_after": stopped_after,
            "failed": run.failed,
            "not_judged": run.incomplete,
            "refused": run.refused,
            "refused_claims": run.refused_claims,
            "warnings": run.warnings,
            "timings_s": run.timings,
            "model": models_label(recorded_models(run.out)) or runner.config.label,
            "library_version": lib.version,
            "library_fingerprint": lib.fingerprint(),
        })
    return runs
