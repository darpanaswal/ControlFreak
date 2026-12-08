"""Offline tests for ControlFreak (no network, no model calls).

Run: python3 -m unittest discover -s tests
"""

import contextlib
import io
import json
import re
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from controlfreak.common import PipelineError, read_jsonl, validate, write_jsonl  # noqa: E402
from controlfreak.library import build_index, load_library, risk_matches  # noqa: E402
from controlfreak.llm_runner import LLMRunner, RunnerConfig  # noqa: E402
from controlfreak.paper import check_paper, fit_budget, load_paper  # noqa: E402
from controlfreak.stages import StageOptions, extract_task, run_pipeline  # noqa: E402

LIB = load_library()

PAPER = """Probing Truth in a Small Model
Abstract
We show that a linear probe on layer 6 of TinyLM decodes statement truth with 94% accuracy.
1 Introduction
Our main finding is that TinyLM linearly represents truth in its middle layers.
We also find that ablating the truth direction flips the model's answers on true/false questions.
2 Results
Table 2 reports probe accuracy per layer; layer 6 is best.
Proposition 1: if truth is linearly separable at a layer, a linear probe recovers it.
"""+ ("Experimental details. We train each probe with logistic regression on 4,000 statements and evaluate on 1,000 held-out statements. " * 45) + """
References
[1] A. Author. Some paper. 2020.
A
Appendix A: Random baseline
A probe on a randomly initialized TinyLM reaches 61% accuracy.
"""


class FakeRunner(LLMRunner):
    """Answers extract, judge and consolidate requests deterministically, with a few deliberate mistakes."""

    def __init__(self):
        super().__init__(RunnerConfig(provider="api", model="fake-model", save_requests=True))
        self.calls, self.users, self.systems, self.consolidate_users = [], {}, {}, []

    def run(self, tasks):
        out = {}
        for task in tasks:
            self.calls.append(task.custom_id)
            self.users[task.custom_id] = task.request.user
            self.systems[task.custom_id] = task.request.system
            if task.custom_id.endswith(":extract"):
                result = {
                    "paper_summary": "A probing study.",
                    "claims": [
                        {"claim_id": "X", "kind": "empirical", "rests_on": [], "text": "TinyLM linearly represents truth at layer 6.",
                         "quote": "TinyLM linearly represents truth in its middle layers", "location": "Sec. 1",
                         "claim_types": ["exist", "label"], "method_families": ["probing"],
                         "evidence": ["Table 2"], "models": ["TinyLM"], "importance": "headline", "scope": "TinyLM"},
                        {"claim_id": "Z", "kind": "theoretical_result", "rests_on": [{"claim_id": "X", "role": "central"}], "text": "A linear probe recovers linearly separable truth.",
                         "quote": "if truth is linearly separable at a layer, a linear probe recovers it", "location": "Sec. 2",
                         "claim_types": ["general"], "method_families": ["probing"],
                         "evidence": ["proof of Proposition 1"], "models": [], "importance": "supporting", "scope": "any model"},
                        {"claim_id": "Y", "kind": "generalised", "rests_on": [{"claim_id": "X", "role": "central"}, {"claim_id": "Z", "role": "minor"}], "text": "TinyLM uses the truth direction to answer.",
                         "quote": "a sentence that is not in the paper at all", "location": "Sec. 1",
                         "claim_types": ["cause"], "method_families": ["probing", "circuits"],
                         "evidence": ["ablation"], "models": ["TinyLM"], "importance": "supporting", "scope": "TinyLM"},
                    ],
                }
            elif task.custom_id.endswith(":consolidate"):
                ids = re.findall(r"^### (\S+)$", task.request.user, re.M)  # the issue ids, as the prompt lists them
                self.consolidate_users.append(task.request.user)
                result = {"suggestions": [  # the first issue merged; the same id again (dropped); the rest left out
                    {"title": "Random-weight baseline everywhere", "class": "key", "issue_ids": ids[:1], "why": "w"},
                    {"title": "Again", "class": "minor", "issue_ids": ids[:1], "why": ""},
                ]}
            else:
                by_risk = task.request.schema["properties"]["risk_assessments"]["properties"]
                risk_ids = list(by_risk)
                pack_finding = re.search(r"- finding (\S+) \(", task.request.user).group(1)  # as the prompt lists it
                assessments = {  # keyed by risk id, as the schema requires; the last open risk without a test on purpose
                    rid: {"status": "unaddressed" if i in (0, len(risk_ids) - 1) else "not_applicable",
                          "severity": "high" if i == 0 else "low" if i == len(risk_ids) - 1 else "none", "rationale": "r",
                          "evidence_in_paper": "none found", "finding_ids": ["bogus.F1"],
                          "recommended_test": "run a random-weight baseline" if i == 0 else "",
                          "test_basis": [pack_finding, "bogus.F1"]}
                    for i, rid in enumerate(risk_ids)
                }
                result = {"risk_assessments": assessments,
                          "unmapped_issues": [{"name": "Unmapped thing", "description": "d", "why_no_risk_fits": "w"}],
                          "claim_verdict": "fragile", "verdict_rationale": "v"}
            errors = validate(result, task.request.schema) if not task.custom_id.endswith(":judge:never") else []
            assert not [e for e in errors if "finding_ids" not in e and "test_basis" not in e], errors
            out[task.custom_id] = (result, None)
        return out


def make_paper(root: Path) -> Path:
    folder = root / "paper1"
    folder.mkdir()
    (folder / "paper.txt").write_text(PAPER, encoding="utf-8")
    (folder / "metadata.json").write_text(json.dumps({"paper_id": "p1", "title": "Probing Truth in a Small Model"}))
    return folder


class LibraryTests(unittest.TestCase):
    def test_library_is_valid_and_indexed(self):
        self.assertEqual(LIB.errors, [])
        index = build_index(LIB)
        self.assertGreater(index["counts"]["findings"], 20)
        for fid, f in index["findings"].items():
            for rid in f["maps_to"]:
                self.assertIn(fid, index["risks"][rid]["findings"])
        for risk in LIB.risks.values():  # risks carry no kind, status or method scope any more
            self.assertFalse({"kind", "status", "method_families", "root_causes"} & set(risk), risk["risk_id"])
            self.assertTrue(risk["recommended_controls"], risk["risk_id"])

    def test_routing_by_claim_types(self):
        # Checked against whatever the library contains, not against particular risk ids.
        for r in LIB.risks.values():
            types = LIB.claim_types if "any" in r["claim_types"] else r["claim_types"]
            ok, matched = risk_matches(r, [types[0], "__other__"])
            self.assertTrue(ok, r["risk_id"])
            self.assertEqual(matched, [types[0]] if "any" not in r["claim_types"] else [types[0], "__other__"])
            other = next((t for t in LIB.claim_types if t not in r["claim_types"]), None)
            if other and "any" not in r["claim_types"]:
                self.assertFalse(risk_matches(r, [other])[0], r["risk_id"])
            self.assertFalse(risk_matches(r, [])[0])

    def test_findings_for_a_claims_families_by_evidence_kind(self):
        from controlfreak.library import EVIDENCE_RANK  # noqa: PLC0415

        self.assertEqual(list(EVIDENCE_RANK), ["theoretical", "mixed", "empirical", "argued"])
        for rid in LIB.risks:
            for fam in LIB.method_families:
                got = LIB.findings_for(rid, [fam])
                for f in got:  # only findings for the claim's family, its group, or any family
                    self.assertIsNotNone(LIB.family_match(f, [fam]), (rid, fam, f["finding_id"]))
                ranks = [(0 if fam in f["method_families"] else 1 if LIB.family_match(f, [fam]) == "group" else 2,
                          EVIDENCE_RANK[f["evidence_kind"]]) for f in got]
                self.assertEqual(ranks, sorted(ranks), (rid, fam))

    def test_general_controls_only_without_findings(self):
        from controlfreak.stages import build_pack, render_pack  # noqa: PLC0415

        rid = next(r for r in LIB.risks if LIB.findings_for(r, ["probing"]))
        route = {"claim_id": "C1", "method_families": ["probing"], "candidates": [{"risk_id": rid}]}
        pack = build_pack(route, LIB, 5)
        self.assertTrue(pack["risks"][0]["findings"])
        self.assertLessEqual(len(pack["risks"][0]["findings"]), 5)
        self.assertTrue(pack["risks"][0]["general_controls"])
        self.assertIn("general controls:", render_pack(pack))  # the judge always sees them
        bare_rid, fam = next((r, f) for f in LIB.method_families for r in LIB.risks if not LIB.findings_for(r, [f]))
        pack = build_pack({"claim_id": "C1", "method_families": [fam], "candidates": [{"risk_id": bare_rid}]}, LIB, 5)
        self.assertEqual(pack["risks"][0]["findings"], [])
        self.assertEqual(pack["risks"][0]["general_controls"], [" ".join(c.split()) for c in LIB.risks[bare_rid]["recommended_controls"]])
        self.assertIn("general controls:", render_pack(pack))


class MethodFamilyTests(unittest.TestCase):
    def test_families_are_the_leaves_of_the_groups(self):
        from controlfreak.stages import family_vocabulary  # noqa: PLC0415

        fams = LIB.method_families
        self.assertNotIn("any", fams)
        self.assertEqual(fams[-1], "other")  # a family with no group, offered last
        self.assertIsNone(LIB.family_group("other"))
        self.assertEqual(len(fams), len(set(fams)))
        self.assertFalse(set(fams) & set(LIB.family_groups))  # groups are not families
        self.assertEqual(LIB.family_group("probing"), "readouts")
        text = family_vocabulary(LIB)
        for fam in fams:  # every family reaches the extractor with its fields
            self.assertIn(f"`{fam}`", text)
        self.assertIn("Example methods:", text)
        self.assertNotIn("`any`", text)
        self.assertIn("`other`", text)

    def test_findings_rank_same_family_then_same_group_then_any(self):
        from controlfreak.library import MATCH_RANK  # noqa: PLC0415

        self.assertEqual(LIB.family_group("circuits"), LIB.family_group("causal_abstraction"))
        for rid in LIB.risks:
            for fam in LIB.method_families:
                got = LIB.findings_for(rid, [fam])
                matches = [LIB.family_match(f, [fam]) for f in got]
                self.assertNotIn(None, matches, (rid, fam))  # unrelated families are left out
                self.assertEqual([MATCH_RANK[m] for m in matches], sorted(MATCH_RANK[m] for m in matches), (rid, fam))
                if fam == "other":
                    self.assertEqual(set(matches) - {"any"}, set(), rid)
        # a circuits claim now sees causal_abstraction findings, marked as a related method
        got = [f for r in LIB.risks for f in LIB.findings_for(r, ["circuits"]) if "causal_abstraction" in f["method_families"]]
        self.assertTrue(got)
        self.assertTrue(all(LIB.family_match(f, ["circuits"]) in ("family", "group") for f in got))

    def test_claim_without_a_known_family_sees_only_any_findings(self):
        from controlfreak.stages import build_pack, clean_claims  # noqa: PLC0415

        claims = clean_claims([{"claim_id": "X", "text": "t", "quote": "", "method_families": ["mechanistic_circuits"]}],
                              "paper", LIB.method_families)
        self.assertEqual(claims[0]["method_families"], ["other"])  # old or unknown names are dropped; other is the fallback
        claims = clean_claims([{"claim_id": "X", "text": "t", "quote": "", "method_families": ["probing", "other"]}],
                              "paper", LIB.method_families)
        self.assertEqual(claims[0]["method_families"], ["probing"])  # other never sits next to a family that fits
        pack = build_pack({"claim_id": "C1", "method_families": ["other"], "candidates": [{"risk_id": r} for r in LIB.risks]}, LIB, 5)
        for r in pack["risks"]:
            self.assertTrue(all("any" in f["method_families"] for f in r["findings"]), r["risk_id"])

    def test_malformed_family_group_is_an_error(self):
        from controlfreak.library import validate  # noqa: PLC0415
        import copy  # noqa: PLC0415

        lib = copy.deepcopy(LIB)
        lib.errors = []
        lib.taxonomy["method_families"]["readouts"]["families"]["probing"].pop("fit_measured_by")
        lib.taxonomy["method_families"]["broken"] = {"explanation_produced": "x"}
        validate(lib)
        self.assertTrue(any("readouts.probing: missing fit_measured_by" in e for e in lib.errors), lib.errors)
        self.assertTrue(any("method_families.broken" in e for e in lib.errors), lib.errors)


class SuggestionTests(unittest.TestCase):
    def test_groups_leave_issues_alone_and_sort_by_class(self):
        import copy  # noqa: PLC0415
        from controlfreak.aggregate import collect_suggestions  # noqa: PLC0415

        def issue(cid, rid, sev, prio):
            return {"issue_id": f"{cid}-{rid}", "claim_id": cid, "risk_id": rid, "risk_name": rid, "severity": sev,
                    "priority": prio, "recommended_test": f"test {cid} {rid}", "test_basis": [], "finding_ids": [],
                    "control_source": "general"}

        issues = [issue("C4", "artifact", "high", "high"), issue("C10", "chance", "high", "medium"),
                  issue("C2", "chance", "medium", "low"), issue("C3", "scope", "low", "low")]
        before = copy.deepcopy(issues)
        groups = [{"title": "Seeds", "class": "routine", "issue_ids": ["C2-chance", "C10-chance"], "why": ""},
                  {"title": "Wording", "class": "secondary", "issue_ids": ["C3-scope"], "why": ""}]
        out = collect_suggestions(issues, {"suggestions": groups})
        self.assertEqual(issues, before)  # nothing about an issue changes
        self.assertEqual([t["class"] for t in out], ["routine", "secondary", "unsorted"])  # C4 was left out
        self.assertEqual(out[0]["issue_ids"], ["C10-chance", "C2-chance"])  # members in priority order
        self.assertEqual((out[0]["priority"], out[0]["claim_ids"]), ("medium", ["C2", "C10"]))
        self.assertEqual(out[2]["issue_ids"], ["C4-artifact"])


class ClaimCleaningTests(unittest.TestCase):
    def test_generalised_claim_without_links_is_dropped(self):
        from controlfreak.stages import drop_unlinked  # noqa: PLC0415

        claims = [{"claim_id": "C1", "kind": "empirical", "rests_on": [], "text": "e1"},
                  {"claim_id": "C2", "kind": "generalised", "rests_on": [], "text": "only cited work"},
                  {"claim_id": "C3", "kind": "empirical", "rests_on": [], "text": "e2"},
                  {"claim_id": "C4", "kind": "generalised", "rests_on": ["C1", "C3"], "rests_on_roles": {"C1": "central", "C3": "minor"}, "text": "g"}]
        kept, dropped = drop_unlinked(claims)
        self.assertEqual([c["text"] for c in dropped], ["only cited work"])
        self.assertEqual([(c["claim_id"], c["rests_on"]) for c in kept], [("C1", []), ("C2", []), ("C3", ["C1", "C2"])])
        self.assertEqual(kept[2]["rests_on_roles"], {"C1": "central", "C2": "minor"})


class PromptLimitTests(unittest.TestCase):
    def test_paper_is_cut_to_keep_prompts_below_the_limit(self):
        from controlfreak.paper import CUT_NOTE  # noqa: PLC0415
        from controlfreak.stages import ENGLISH_CHARS_PER_TOKEN, PROMPT_TOKEN_LIMIT, fit_paper  # noqa: PLC0415

        paper = "x" * 300_000
        self.assertEqual(fit_paper("short", 1000, 2.0), "short")
        cut = fit_paper(paper, 20_000, 2.0)
        self.assertTrue(cut.endswith(CUT_NOTE))
        self.assertLessEqual(len(cut) / 2.0 + 20_000 / ENGLISH_CHARS_PER_TOKEN, PROMPT_TOKEN_LIMIT)
        self.assertGreater(len(fit_paper(paper, 20_000, 3.0)), len(cut))  # a measured, higher ratio leaves more text


class PriorityTests(unittest.TestCase):
    def test_priority_table(self):
        from controlfreak.aggregate import priority_of  # noqa: PLC0415

        def prio(severity, role, importance):
            claims = [{"claim_id": "C1", "kind": "empirical", "importance": "minor"},
                      {"claim_id": "C2", "kind": "generalised", "importance": importance, "rests_on": ["C1"], "rests_on_roles": {"C1": role}}]
            return priority_of(severity, claims[0], claims)["priority"]

        self.assertEqual([prio("high", "central", "headline"), prio("high", "central", "supporting"),
                          prio("high", "supporting", "headline"), prio("high", "supporting", "supporting"),
                          prio("high", "minor", "headline"), prio("high", "central", "minor")],
                         ["high", "medium", "medium", "low", "low", "low"])
        self.assertEqual([prio("medium", "central", "headline"), prio("medium", "supporting", "headline"), prio("low", "central", "headline")],
                         ["medium", "low", "low"])

    def test_highest_priority_over_generalised_claims_and_own_importance(self):
        from controlfreak.aggregate import priority_of  # noqa: PLC0415

        e = {"claim_id": "C1", "kind": "empirical", "importance": "headline"}
        claims = [e, {"claim_id": "C2", "kind": "generalised", "importance": "minor", "rests_on": ["C1"], "rests_on_roles": {"C1": "central"}},
                  {"claim_id": "C3", "kind": "generalised", "importance": "headline", "rests_on": ["C1"], "rests_on_roles": {"C1": "central"}}]
        got = priority_of("high", e, claims)
        self.assertEqual((got["priority"], got["priority_basis"]["via"]), ("high", "C3"))
        self.assertEqual(priority_of("high", e, [e])["priority"], "high")  # no generalised claim: its own importance stands in


class JudgePostprocessTests(unittest.TestCase):
    def test_choices_are_checked_in_code_not_by_the_schema(self):
        from controlfreak.schemas import consolidate_schema, judge_schema  # noqa: PLC0415
        from controlfreak.stages import Run, postprocess_judgement  # noqa: PLC0415

        for schema in (judge_schema(["a"], ["s.F1"]), consolidate_schema(["C1-a"]),
                       LIB and __import__("controlfreak.schemas", fromlist=["x"]).claims_schema(LIB.claim_types, LIB.method_families)):
            self.assertNotIn('"enum"', json.dumps(schema))  # a mistyped value never makes the CLI reject a whole answer
        pack = {"risks": [{"risk_id": r, "findings": [{"finding_id": "s.F1"}], "general_controls": ["Do V."]} for r in "abc"]}
        result = {"claim_verdict": "Partially supported", "verdict_rationale": "v", "risk_assessments": {
            "a": {"status": "Partially Addressed", "severity": "HIGH", "rationale": "r", "evidence_in_paper": "",
                  "finding_ids": "s.F1", "recommended_test": "t", "test_basis": ["s.F1"]},
            "b": {"status": "mostly fine", "severity": "big", "rationale": "r", "evidence_in_paper": "", "finding_ids": [],
                  "recommended_test": "t", "test_basis": []},
            "c": "see above", "a_placeholder": {}}}
        run = Run(target=Path("."), out=Path("."))
        j = {a["risk_id"]: a for a in postprocess_judgement(run, {"claim_id": "C1"}, pack, result)["assessments"]}
        self.assertEqual((j["a"]["status"], j["a"]["severity"], j["a"]["finding_ids"]), ("partially_addressed", "high", []))
        self.assertEqual((j["b"]["status"], j["b"]["severity"]), ("unclear", "low"))  # unknown values: stated defaults
        self.assertTrue(j["c"]["filled_by_pipeline"])  # not an assessment: the risk is marked unclear, not a crash
        self.assertEqual(postprocess_judgement(run, {"claim_id": "C1"}, pack, result)["claim_verdict"], "partially_supported")
        self.assertTrue(any("'mostly fine' is not one of" in w for w in run.warnings))

    def test_general_controls_fill_open_risks_without_an_adapted_finding(self):
        from controlfreak.stages import Run, postprocess_judgement  # noqa: PLC0415

        pack = {"risks": [
            {"risk_id": "a", "findings": [{"finding_id": "s.F1"}], "general_controls": ["Do V."]},
            {"risk_id": "e", "findings": [{"finding_id": "s.F2"}], "general_controls": ["Do U."]},
            {"risk_id": "b", "findings": [], "general_controls": ["Do X.", "Do Y."]},
            {"risk_id": "c", "findings": [], "general_controls": ["Do Z."]},
            {"risk_id": "d", "findings": [], "general_controls": ["Do W."]},
        ]}
        base = {"severity": "medium", "rationale": "r", "evidence_in_paper": "", "finding_ids": []}
        result = {"claim_verdict": "fragile", "verdict_rationale": "v", "unmapped_issues": [], "assessments": [
            {**base, "risk_id": "a", "status": "unaddressed", "recommended_test": "adapted", "test_basis": ["s.F1"]},
            {**base, "risk_id": "b", "status": "unaddressed", "recommended_test": "own test", "test_basis": []},
            {**base, "risk_id": "c", "status": "partially_addressed", "recommended_test": "from a", "test_basis": ["s.F1"]},
            {**base, "risk_id": "d", "status": "addressed", "recommended_test": "", "test_basis": []},
            {**base, "risk_id": "e", "status": "unclear", "recommended_test": "own test", "test_basis": []},
        ]}
        run = Run(target=Path("."), out=Path("."))
        claim = {"claim_id": "C1", "text": "t", "claim_types": ["cause"], "method_families": ["probing"], "kind": "empirical"}
        j = {a["risk_id"]: a for a in postprocess_judgement(run, claim, pack, result)["assessments"]}
        self.assertEqual((j["a"]["recommended_test"], j["a"]["control_source"]), ("adapted", "finding"))
        self.assertEqual((j["b"]["recommended_test"], j["b"]["control_source"]), ("own test", "general"))  # adapted general controls
        self.assertEqual((j["c"]["recommended_test"], j["c"]["control_source"]), ("from a", "finding"))  # another risk's finding
        self.assertEqual((j["d"]["recommended_test"], j["d"]["control_source"]), ("", ""))  # addressed: nothing to run
        self.assertEqual((j["e"]["recommended_test"], j["e"]["control_source"]), ("own test", "general"))
        result["assessments"][-1]["recommended_test"] = ""  # no test for an open risk: the general controls, marked as not adapted
        j = {a["risk_id"]: a for a in postprocess_judgement(run, claim, pack, result)["assessments"]}
        self.assertEqual((j["e"]["recommended_test"], j["e"]["control_source"]), ("Do U.", "general_unadapted"))


BODY_SENTENCE = ("We train linear probes on the residual stream of TinyLM and report accuracy per layer with confidence "
                 "intervals over five seeds, comparing against a randomly initialised network of the same size. ")
REF_ENTRY = "Ada Author and Bo Builder. 2021. A study of probes. In Proceedings of ACL, pages 1-10."


def make_pdf(path, pages):
    """pages: lists of (text, font, size); helv is regular, hebo is Helvetica-Bold."""
    import pymupdf as fitz  # noqa: PLC0415

    doc = fitz.open()
    for items in pages:
        page = doc.new_page()
        y = 60
        for text, font, size in items:
            for line in text.split("\n"):
                page.insert_text((50, y), line, fontname=font, fontsize=size)
                y += size + 4
    doc.save(path)
    return path


def body_page(n_lines=30, title=None):
    items = [(title, "hebo", 9)] if title else []
    return items + [("\n".join(BODY_SENTENCE[:95] for _ in range(n_lines)), "helv", 10)]


def ref_page(n=22, title=None):
    items = [(title, "hebo", 9)] if title else []
    return items + [("\n".join(REF_ENTRY for _ in range(n)), "helv", 10)]


class PaperTests(unittest.TestCase):
    def load(self, pages):
        with tempfile.TemporaryDirectory() as tmp:
            return load_paper(make_pdf(Path(tmp) / "p.pdf", pages))

    def test_bibliography_dropped_up_to_any_bold_heading(self):
        # an appendix heading no list of names would know, right after the references (as in the corpus)
        paper = self.load([body_page(), body_page(), [("References", "hebo", 12)] + ref_page(),
                           [("Extra experiment comparing with ours", "hebo", 12), ("A probe on a randomly initialized TinyLM "
                            "reaches 61% accuracy.\n" * 10, "helv", 10)]])
        self.assertTrue(paper.bibliography["found"])
        self.assertNotIn("A study of probes", paper.text)
        self.assertIn("Extra experiment comparing with ours", paper.text)
        self.assertIn("randomly initialized TinyLM", paper.text)
        self.assertIn("[APPENDIX]", paper.text)

    def test_iclr_style_regular_headings_at_the_reference_heading_size(self):
        paper = self.load([body_page(), body_page(), [("REFERENCES", "helv", 12)] + ref_page(),
                           [("A", "helv", 12), ("DATASETS", "helv", 10), ("We describe the data in detail.\n" * 20, "helv", 10)]])
        self.assertTrue(paper.bibliography["found"])
        self.assertNotIn("A study of probes", paper.text)
        self.assertIn("DATASETS", paper.text)

    def test_running_header_is_not_a_heading(self):
        title = "Probing Truth in a Small Model"  # bold on every page, like an ICML running header
        paper = self.load([body_page(title=title), body_page(title=title), [("References", "hebo", 12)] + ref_page(title=title),
                           ref_page(title=title), [("A Appendix", "hebo", 12), ("More results.\n" * 20, "helv", 10)]])
        self.assertNotIn("A study of probes", paper.text)  # both pages of references, past the header on page 4
        self.assertIn("More results.", paper.text)

    def test_text_that_is_not_references_is_never_dropped(self):
        prose = "\n".join(BODY_SENTENCE[:95] for _ in range(40))
        paper = self.load([body_page(), body_page(), [("References", "hebo", 12), ("\n".join([REF_ENTRY] * 4), "helv", 10),
                                                      (prose, "helv", 10)], [(prose, "helv", 10)]])
        self.assertFalse(paper.bibliography["found"])  # no heading ends it, and what follows is not references
        self.assertIn("We train linear probes", paper.text.split("References")[-1])
        self.assertTrue(any("bibliography kept" in w for w in paper.warnings))

    def test_unusable_papers_raise_pipeline_errors(self):
        import pymupdf as fitz  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmp:
            broken = Path(tmp) / "broken.pdf"
            broken.write_bytes(b"%PDF-1.7 not really a pdf")
            with self.assertRaises(PipelineError):
                load_paper(broken)
            doc = fitz.open()
            for _ in range(5):
                doc.new_page()  # pages without a text layer, like a scanned paper
            doc.save(Path(tmp) / "scan.pdf")
            with self.assertRaises(PipelineError):
                load_paper(Path(tmp) / "scan.pdf")
            card = Path(tmp) / "card"
            card.mkdir()
            (card / "paper.md").write_text("# T\n\n## Abstract\n\nShort.\n")
            with self.assertRaises(PipelineError):
                load_paper(card)

    def test_saved_extraction_is_used_while_the_pdf_is_unchanged(self):
        from controlfreak import paper as paper_mod  # noqa: PLC0415

        pages = [body_page(), body_page(), [("References", "hebo", 12)] + ref_page(),
                 [("A Appendix", "hebo", 12), ("More results.\n" * 20, "helv", 10)]]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "paper"
            folder.mkdir()
            make_pdf(folder / "paper.pdf", pages)
            row = check_paper(str(folder), save=True)
            self.assertTrue(row["usable"])
            saved = folder / paper_mod.TEXT_FILE
            self.assertTrue(saved.exists())
            fresh = load_paper(folder)
            # the run reads the saved file, not the PDF: an edit to it shows up in the text
            data = json.loads(saved.read_text())
            data["body"] += "\nMARKER FROM THE SAVED FILE"
            saved.write_text(json.dumps(data))
            self.assertIn("MARKER FROM THE SAVED FILE", load_paper(folder).text)
            self.assertEqual(fresh.text, load_paper(folder).text.replace("\nMARKER FROM THE SAVED FILE", ""))
            # another extractor version, or a changed PDF: extracted again from the PDF
            data["extractor"] = "old"
            saved.write_text(json.dumps(data))
            self.assertNotIn("MARKER FROM THE SAVED FILE", load_paper(folder).text)
            check_paper(str(folder), save=True)
            make_pdf(folder / "paper.pdf", pages[:2] + pages[3:])
            self.assertNotIn("MARKER", load_paper(folder).text)
            self.assertFalse(load_paper(folder).bibliography["found"])
            # without the PDF, the saved file is the paper
            check_paper(str(folder), save=True)
            text = load_paper(folder).text
            (folder / "paper.pdf").unlink()
            self.assertEqual(load_paper(folder).text, text)

    def test_control_characters_never_reach_a_prompt(self):
        from controlfreak.paper import clean_text  # noqa: PLC0415

        # PyMuPDF writes unmapped glyphs (maths symbols) as NUL: kept visible; a NUL cannot be passed to a process
        self.assertEqual(clean_text("x \x00 y\x07z\x0cw"), "x \ufffd yz\nw")

    def test_text_input_keeps_everything(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "paper.txt"
            path.write_text(PAPER)
            paper = load_paper(path)
        self.assertIn("Some paper", paper.text)  # no typography: nothing is dropped
        self.assertFalse(paper.bibliography["found"])

    def test_budget(self):
        text, warnings = fit_budget("body " * 100, "appendix " * 100, 10_000)
        self.assertIn("[APPENDIX]", text)
        self.assertEqual(warnings, [])
        text, warnings = fit_budget("body " * 100, "appendix " * 100, 100)
        self.assertTrue(warnings)


class QuoteTests(unittest.TestCase):
    def test_quotes_split_by_figures_ligatures_and_line_numbers(self):
        from controlfreak.stages import compact_for_quotes, quote_in_text  # noqa: PLC0415

        text = ("we observe that short-circuiting attention in many\n10665\n0.3\n0.4\nAccuracy\nExact Match\nOriginal Model\n"
                "Figure 1: Memorization vs. Downstream Performance.\nblocks (particularly, the last quartile blocks) leads to a "
                "significant drop in memorization.\nthe convergence rate \ufb01rst decreases and then increases.\n"
                "For instance, while the\n4710\nmodel achieved a high Trait Alignment of 0.975 for neuroticism.\n"
                "Markov (ours)\n0.915\n0.960\n0.830\n")
        found = lambda q: any(quote_in_text(q, t) for t in compact_for_quotes(text))  # noqa: E731
        self.assertTrue(found("short-circuiting attention in many blocks (particularly, the last quartile blocks) leads to a significant drop"))
        self.assertTrue(found("the convergence rate first decreases and then increases."))
        self.assertTrue(found("while the model achieved a high Trait Alignment of 0.975 for neuroticism"))
        self.assertTrue(found("Markov (ours) 0.915 0.960 0.830"))
        self.assertFalse(found("ablating the truth direction flips the model's answers on every benchmark"))
        self.assertFalse(found("Results on Other Language Models"))


class RobustnessTests(unittest.TestCase):
    """What a 2,000-paper run meets: limits, outages, logins, bad answers, bad papers."""

    def test_cli_errors_are_classified(self):
        from controlfreak.claude_cli import classify  # noqa: PLC0415

        e = classify("Claude AI usage limit reached|1763050000")
        self.assertEqual((e.kind, e.reset_at), ("usage_limit", 1763050000.0))
        self.assertEqual(classify("You've hit your limit · resets 3pm (Europe/Paris)").kind, "usage_limit")
        self.assertIsNotNone(classify("You've hit your limit · resets 3pm").reset_at)
        self.assertEqual(classify('API Error: 529 {"type":"overloaded_error"}').kind, "transient")
        self.assertEqual(classify("Invalid API key · Please run /login").kind, "auth")
        self.assertEqual(classify("", "error_max_structured_output_retries").kind, "output")
        refusal = ("API Error: Haiku 5.5 can't help with this. Start a new session to continue.\n\n"
                   "Learn more: https://www.anthropic.com/legal/aup\n\nDetails: `[bio]`")
        self.assertEqual(classify(refusal).kind, "refusal")

    def test_the_cli_schema_allows_extra_fields(self):
        from controlfreak.claude_cli import open_schema  # noqa: PLC0415
        from controlfreak.schemas import claims_schema  # noqa: PLC0415

        schema = open_schema(claims_schema(["exist"], ["probing"]))
        self.assertTrue(schema["additionalProperties"])
        claim = schema["properties"]["claims"]["items"]
        self.assertTrue(claim["additionalProperties"])
        self.assertTrue(claim["properties"]["rests_on"]["items"]["additionalProperties"])
        self.assertIn("claim_id", claim["required"])                       # structure is still required
        self.assertFalse(claims_schema(["exist"], ["probing"])["additionalProperties"])  # the API's schema is unchanged

    def test_a_refusal_is_final_and_not_asked_again(self):
        from controlfreak.claude_cli import CLIError  # noqa: PLC0415

        class Refuses:
            def __init__(self):
                self.made = []
            def complete_json(self, request):  # noqa: E306
                self.made.append(request.custom_id)
                if request.custom_id == "t1":
                    raise CLIError("claude: the model declined this request: [bio]", "refusal")
                return {"ok": True}, {}

        with tempfile.TemporaryDirectory() as tmp:
            first = Refuses()
            runner, _ = self.runner(first)
            out = runner.run(self.tasks(tmp, 3))
            self.assertTrue(out["t1"][1].startswith("refusal:"))
            self.assertTrue((Path(tmp) / "t1.refused.json").exists())
            again = Refuses()
            runner, _ = self.runner(again)
            out = runner.run(self.tasks(tmp, 3))
            self.assertEqual(again.made, [])                                  # nothing asked again
            self.assertTrue(out["t1"][1].startswith("refusal:"))

    def runner(self, client):
        from controlfreak import llm_runner  # noqa: PLC0415

        runner = LLMRunner(RunnerConfig(provider="claude-code", workers=1))
        runner._client = client
        return runner, llm_runner

    def tasks(self, root, n):
        from controlfreak.common import JsonRequest  # noqa: PLC0415
        from controlfreak.llm_runner import LLMTask  # noqa: PLC0415

        schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
        return [LLMTask(f"t{i}", JsonRequest(f"t{i}", "s", "u", schema), Path(root) / f"t{i}") for i in range(n)]

    def test_a_papers_judges_wait_for_its_first_call(self):
        """The first judge call of a paper writes the prompt cache; its other calls start only after it returns."""
        import threading  # noqa: PLC0415

        from controlfreak.common import JsonRequest  # noqa: PLC0415
        from controlfreak.llm_runner import LLMTask  # noqa: PLC0415

        events, lock = [], threading.Lock()

        class Recorder:
            def complete_json(self, request):
                with lock:
                    events.append(("start", request.custom_id))
                threading.Event().wait(0.02)
                with lock:
                    events.append(("end", request.custom_id))
                return {"ok": True}, {}

        runner = LLMRunner(RunnerConfig(provider="claude-code", workers=4))
        runner._client = Recorder()
        schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
        with tempfile.TemporaryDirectory() as tmp:
            tasks = [LLMTask(f"{p}:judge:C{c}", JsonRequest(f"{p}:judge:C{c}", "s", "u", schema), Path(tmp) / f"{p}C{c}")
                     for p in ("paperA", "paperB") for c in range(1, 5)]
            results = runner.run(tasks)
        self.assertEqual(len(results), 8)
        for paper in ("paperA", "paperB"):
            first_end = events.index(("end", f"{paper}:judge:C1"))
            for c in range(2, 5):
                self.assertGreater(events.index(("start", f"{paper}:judge:C{c}")), first_end)

    def test_transient_failures_wait_and_call_again(self):
        from controlfreak.claude_cli import CLIError  # noqa: PLC0415

        class Flaky:
            calls = 0
            def complete_json(self, request):  # noqa: E306
                Flaky.calls += 1
                if Flaky.calls == 1:
                    raise CLIError("API Error: 529 overloaded", "transient")
                return {"ok": True}, {}

        runner, mod = self.runner(Flaky())
        with tempfile.TemporaryDirectory() as tmp, unittest.mock.patch.object(mod, "TRANSIENT_WAITS", (0, 0, 0)):
            out = runner.run(self.tasks(tmp, 1))
        self.assertEqual(out["t0"], ({"ok": True}, None))
        self.assertEqual(Flaky.calls, 2)

    def test_usage_limit_stops_cleanly_and_the_rerun_continues(self):
        from controlfreak.claude_cli import CLIError  # noqa: PLC0415
        from controlfreak.llm_runner import CallsStopped  # noqa: PLC0415

        class Limited:
            def __init__(self, limit_after):
                self.limit_after, self.made = limit_after, []
            def complete_json(self, request):  # noqa: E306
                if self.limit_after is not None and len(self.made) >= self.limit_after:
                    raise CLIError("Claude AI usage limit reached|1763050000", "usage_limit", 1763050000.0)
                self.made.append(request.custom_id)
                return {"ok": True}, {}

        with tempfile.TemporaryDirectory() as tmp:
            first = Limited(limit_after=2)
            runner, _ = self.runner(first)
            with self.assertRaises(CallsStopped) as ctx:
                runner.run(self.tasks(tmp, 5))
            self.assertEqual((ctx.exception.kind, ctx.exception.pending), ("usage_limit", 3))
            self.assertIn("run the same command again", str(ctx.exception))
            again = Limited(limit_after=None)
            runner, _ = self.runner(again)
            out = runner.run(self.tasks(tmp, 5))
            self.assertEqual(len(again.made), 3)  # only the calls not made before
            self.assertTrue(all(v == ({"ok": True}, None) for v in out.values()))

    def test_login_problem_stops_before_any_work(self):
        from controlfreak.claude_cli import CLIError  # noqa: PLC0415
        from controlfreak.llm_runner import CallsStopped  # noqa: PLC0415

        class LoggedOut:
            def preflight(self):
                raise CLIError("Invalid API key · Please run /login", "auth")

        runner, _ = self.runner(LoggedOut())
        with self.assertRaises(CallsStopped) as ctx:
            runner.preflight()
        self.assertEqual(ctx.exception.kind, "auth")

    def test_failed_judge_call_leaves_a_report_and_is_retried(self):
        class OneJudgeFails(FakeRunner):
            fail = True
            def run(self, tasks):  # noqa: E306
                out = super().run(tasks)
                for t in tasks:
                    if ":judge:" in t.custom_id and self.fail:
                        out[t.custom_id] = (None, "output: claude: the answer never matched the schema")
                return out

        with tempfile.TemporaryDirectory() as tmp:
            target = make_paper(Path(tmp))
            runner = OneJudgeFails()
            [run] = run_pipeline([target], LIB, runner, StageOptions())
            self.assertIsNone(run.failed)
            self.assertEqual(run.incomplete, ["C1"])
            report = json.loads((run.out / "report.json").read_text())
            self.assertEqual(report["summary"]["not_judged"], ["C1"])
            self.assertIn("Not judged", (run.out / "report.md").read_text())
            runner.fail = False
            runner.calls.clear()
            [run] = run_pipeline([target], LIB, runner, StageOptions())
            self.assertIn("p1:judge:C1", runner.calls)  # judged again, and only that claim
            self.assertEqual(run.incomplete, [])

    def test_a_resumed_run_keeps_the_extraction_warnings(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = make_paper(Path(tmp))
            runner = FakeRunner()
            [run] = run_pipeline([target], LIB, runner, StageOptions(), stop_after="judge")
            first = [w for w in run.warnings if "quote not found" in w]
            self.assertTrue(first)                                                   # C3's quote is not in the paper
            state = json.loads((run.out / "run_state.json").read_text())
            runner.calls.clear()
            [again] = run_pipeline([target], LIB, runner, StageOptions(), stop_after="judge")
            self.assertNotIn("p1:extract", runner.calls)                             # claims.jsonl reused
            self.assertEqual(json.loads((run.out / "run_state.json").read_text())["warnings"], state["warnings"])
            # a run folder from before the warnings were kept: they are found again from the model's saved answer
            (run.out / "extract_warnings.json").unlink()
            task = extract_task(again, LIB, StageOptions())
            task.response_path.parent.mkdir(parents=True, exist_ok=True)
            task.response_path.write_text(json.dumps(FakeRunner().run([task])[task.custom_id][0]))
            [third] = run_pipeline([target], LIB, runner, StageOptions(), stop_after="judge")
            self.assertEqual(json.loads((run.out / "run_state.json").read_text())["warnings"], state["warnings"])
            self.assertTrue((run.out / "extract_warnings.json").exists())

    def test_extra_fields_are_dropped_and_recorded(self):
        class ExtraField(FakeRunner):
            def run(self, tasks):  # noqa: E306
                out = super().run(tasks)
                for t in tasks:
                    if t.custom_id.endswith(":extract"):
                        out[t.custom_id][0]["claims"][0]["method_findings_note"] = "a note"
                    if ":judge:" in t.custom_id:
                        for a in out[t.custom_id][0]["risk_assessments"].values():
                            a["confidence"] = "high"
                return out

        with tempfile.TemporaryDirectory() as tmp:
            target = make_paper(Path(tmp))
            [run] = run_pipeline([target], LIB, ExtraField(), StageOptions(), stop_after="judge")
            self.assertIsNone(run.failed)
            claims = list(read_jsonl(run.out / "claims.jsonl"))
            self.assertFalse(any("method_findings_note" in c for c in claims))
            self.assertTrue(any("'method_findings_note'" in w and "dropped" in w for w in run.warnings))
            judged = [a for j in read_jsonl(run.out / "judgements.jsonl") for a in j["assessments"]]
            self.assertTrue(judged and not any("confidence" in a for a in judged))
            self.assertTrue(any("'confidence'" in w for w in run.warnings))

    def test_a_refused_paper_is_reported_not_failed(self):
        from controlfreak.cli import report_runs  # noqa: PLC0415

        class Refuses(FakeRunner):
            def run(self, tasks):  # noqa: E306
                out = super().run(tasks)
                for t in tasks:
                    if t.custom_id.endswith(":extract"):
                        out[t.custom_id] = (None, "refusal: claude: the model declined this request: [bio]")
                return out

        with tempfile.TemporaryDirectory() as tmp:
            target = make_paper(Path(tmp))
            [run] = run_pipeline([target], LIB, Refuses(), StageOptions(), stop_after="judge")
            self.assertTrue(run.refused)
            self.assertTrue(json.loads((run.out / "run_state.json").read_text())["refused"])
            with contextlib.redirect_stdout(io.StringIO()) as printed:
                self.assertEqual(report_runs([run], "analysis"), 0)                       # a share with it can complete
            self.assertIn("REFUSED", printed.getvalue())

    def test_one_broken_paper_does_not_stop_the_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = make_paper(Path(tmp))
            bad = Path(tmp) / "bad"
            bad.mkdir()
            (bad / "paper.pdf").write_bytes(b"not a pdf")
            runs = run_pipeline([bad, good], LIB, FakeRunner(), StageOptions())
            self.assertIn("cannot open the PDF", runs[0].failed)
            self.assertIsNone(runs[1].failed)
            self.assertTrue((runs[1].out / "report.html").exists())


class PipelineTests(unittest.TestCase):
    def test_end_to_end_with_fake_llm(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = make_paper(Path(tmp))
            runner = FakeRunner()
            [run] = run_pipeline([target], LIB, runner, StageOptions())
            self.assertIsNone(run.failed)
            out = run.out
            for name in ("claims.jsonl", "routes.jsonl", "judgements.jsonl", "issues.jsonl", "suggestions.jsonl", "consolidation.json",
                         "gaps.jsonl", "report.json", "report.md", "report.html", "run_summary.json",
                         "provenance_log.md"):
                self.assertTrue((out / name).exists(), name)
            claims = list(read_jsonl(out / "claims.jsonl"))
            self.assertEqual([c["claim_id"] for c in claims], ["C1", "C2", "C3"])
            self.assertTrue(claims[0]["quote_found"])
            self.assertFalse(claims[2]["quote_found"])
            self.assertEqual(claims[1]["rests_on"], [])  # only generalised claims link
            self.assertEqual(claims[2]["rests_on"], ["C1", "C2"])  # to empirical claims and theoretical results
            self.assertEqual(claims[2]["rests_on_roles"], {"C1": "central", "C2": "minor"})
            issues_ = list(read_jsonl(out / "issues.jsonl"))  # C1 is central to C3, a supporting claim: high threat -> medium
            self.assertTrue(issues_ and all(i["priority_basis"]["via"] == "C3" for i in issues_))
            self.assertEqual({i["priority"] for i in issues_ if i["severity"] == "high"}, {"medium"})
            self.assertEqual(claims[0]["claim_types"], ["exist", "label"])
            routes = {r["claim_id"]: r for r in read_jsonl(out / "routes.jsonl")}
            self.assertEqual(routes["C2"]["candidates"], [])  # theoretical results are not routed
            self.assertEqual(routes["C3"]["candidates"], [])  # nor are generalised claims
            self.assertEqual(runner.calls, ["p1:extract", "p1:judge:C1", "p1:consolidate"])  # one judge call (the empirical claim), one consolidation
            self.assertNotIn("Paper text", runner.consolidate_users[0])  # the consolidation sees the issues, not the paper
            system, user = runner.systems["p1:judge:C1"], runner.users["p1:judge:C1"]
            self.assertIn("Paper text:", system)     # the paper is in the system prompt, cached across the paper's judges
            self.assertNotIn("Paper text:", user)    # the user message is the claim and its candidate risks
            self.assertTrue(user.startswith("## Claim"))
            self.assertEqual([c["risk_id"] for c in routes["C1"]["candidates"]],
                             [r for r, x in LIB.risks.items() if risk_matches(x, ["exist", "label"])[0]])
            pack = json.loads((out / "context" / "C1.json").read_text())
            self.assertTrue(all(len(r["findings"]) <= 5 for r in pack["risks"]))
            judgements = {j["claim_id"]: j for j in read_jsonl(out / "judgements.jsonl")}
            self.assertEqual(judgements["C2"]["assessments"], [])
            self.assertEqual(judgements["C3"]["assessments"], [])
            self.assertNotIn("suggested_claim", judgements["C3"])
            j = judgements["C1"]
            assessed = [a["risk_id"] for a in j["assessments"]]
            self.assertEqual(assessed, [c["risk_id"] for c in routes["C1"]["candidates"]])  # complete, no duplicates
            self.assertFalse(any(a["filled_by_pipeline"] for a in j["assessments"]))  # the schema requires every risk
            self.assertTrue(all(f in LIB.findings for a in j["assessments"] for f in a["finding_ids"]))
            for a in j["assessments"]:  # a test cites the finding it adapts, or is the risk's general controls
                self.assertEqual(len(a["test_basis"]), 1 if a["control_source"] == "finding" else 0)
                self.assertEqual(bool(a["recommended_test"]), a["control_source"] in ("finding", "general", "general_unadapted"))
            self.assertEqual(j["assessments"][-1]["recommended_test"],
                             "\n".join(" ".join(c.split()) for c in LIB.risks[j["assessments"][-1]["risk_id"]]["recommended_controls"]))
            html = (out / "report.html").read_text()
            self.assertIn("<details", html)  # supports open as drop-downs under the generalised claim
            self.assertNotIn("Suggested claim", html + (out / "report.md").read_text())
            report = json.loads((out / "report.json").read_text())
            self.assertEqual(report["schema_version"], "controlfreak-report-1")
            summary = report["summary"]
            self.assertEqual((summary["generalised_claims"], summary["empirical_claims"], summary["theoretical_results"]), (1, 1, 1))
            self.assertEqual(sum(summary["verdicts"].values()), 1)  # verdicts are for empirical claims only
            gap_types = {g["type"] for g in read_jsonl(out / "gaps.jsonl")}
            self.assertIn("unverified_claim", gap_types)
            self.assertIn("unmapped_issue", gap_types)
            payload = json.loads(re.search(r'id="payload">(.*?)</script>', html, re.S).group(1))
            self.assertEqual([u["name"] for u in payload["papers"][0]["unmapped"]], ["Unmapped thing"])  # its own block
            issues = list(read_jsonl(out / "issues.jsonl"))
            self.assertTrue(any(i["severity"] == "high" for i in issues))
            sugg = list(read_jsonl(out / "suggestions.jsonl"))
            self.assertEqual(sorted(x for t in sugg for x in t["issue_ids"]), sorted(i["issue_id"] for i in issues))  # each once
            self.assertEqual([t["class"] for t in sugg], ["key"] + ["unsorted"] * (len(issues) - 1))  # left-out issues: unsorted
            self.assertEqual(sugg[0]["title"], "Random-weight baseline everywhere")
            self.assertNotIn("description", sugg[0])  # a group carries no text of its own about the issues
            first = next(i for i in issues if i["issue_id"] == sugg[0]["issue_ids"][0])
            self.assertEqual((sugg[0]["severity"], sugg[0]["priority"]), (first["severity"], first["priority"]))
            self.assertFalse(any("suggestion_id" in i for i in issues))  # issues are left exactly as judged
            self.assertEqual(report["summary"]["suggestions_by_class"]["key"], 1)
            self.assertTrue(any("more than one suggestion" in w for w in run.warnings))
            self.assertIn("### Key suggestions", (out / "report.md").read_text())
            self.assertEqual(payload["papers"][0]["suggestion_of"][sugg[0]["issue_ids"][0].replace("-", "|", 1)], "S1")

            # A rerun reuses everything; editing one claim re-judges only that claim.
            runner.calls.clear()
            run_pipeline([target], LIB, runner, StageOptions())
            self.assertEqual(runner.calls, [])
            claims[0]["claim_types"] = ["cause"]
            write_jsonl(out / "claims.jsonl", claims)
            run_pipeline([target], LIB, runner, StageOptions())
            self.assertEqual(runner.calls, ["p1:judge:C1"])  # the same open issues, so the consolidation is reused
            runner.calls.clear()
            claims[2]["text"] = "TinyLM relies on the truth direction to answer."
            write_jsonl(out / "claims.jsonl", claims)
            run_pipeline([target], LIB, runner, StageOptions())
            self.assertEqual(runner.calls, ["p1:consolidate"])  # no judge call for a generalised claim; the consolidation sees the claims

if __name__ == "__main__":
    unittest.main()


class FakeStream:
    def __init__(self, message):
        self.message = message

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_final_message(self):
        return self.message


class FakeMessages:
    def __init__(self, message):
        self.message, self.bodies = message, []

    def stream(self, **body):
        self.bodies.append(body)
        return FakeStream(self.message)


class FakeAnthropic:
    def __init__(self, message):
        from types import SimpleNamespace  # noqa: PLC0415

        self.messages = FakeMessages(message)
        self.beta = SimpleNamespace(messages=self.messages)


def fake_message(text, stop_reason="end_turn"):
    from types import SimpleNamespace  # noqa: PLC0415

    return SimpleNamespace(
        content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)],
        stop_reason=stop_reason, stop_details=None,
        usage=SimpleNamespace(input_tokens=100, output_tokens=20, cache_read_input_tokens=80, cache_creation_input_tokens=0),
    )


class ClaudeClientTests(unittest.TestCase):
    def test_request_body_and_parsing(self):
        from controlfreak.common import PipelineError  # noqa: PLC0415
        from controlfreak.common import JsonRequest  # noqa: PLC0415
        from controlfreak.anthropic_client import ClaudeClient  # noqa: PLC0415

        schema = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"], "additionalProperties": False}
        request = JsonRequest("p:judge:C1", "SYSTEM", "Paper text:\n<<<\nPAPER\n>>>\n\n## Claim\nX", schema)
        fake = FakeAnthropic(fake_message('{"a": "ok"}'))
        client = ClaudeClient(client=fake)
        result, usage = client.complete_json(request)
        self.assertEqual(result, {"a": "ok"})
        self.assertEqual(usage["cached_input_tokens"], 80)
        body = fake.messages.bodies[0]
        self.assertEqual(body["model"], "claude-haiku-5-5")   # the same model as through Claude Code
        self.assertEqual(body["output_config"]["effort"], "medium")
        self.assertEqual(body["thinking"], {"type": "adaptive"})
        self.assertEqual(body["output_config"]["format"]["schema"], schema)
        paper_block, tail_block = body["messages"][0]["content"]
        self.assertIn("PAPER", paper_block["text"])
        self.assertIn("cache_control", paper_block)
        self.assertNotIn("cache_control", tail_block)
        self.assertIn("## Claim", tail_block["text"])

        refusing = ClaudeClient(client=FakeAnthropic(fake_message("", stop_reason="refusal")))
        with self.assertRaises(PipelineError):
            refusing.complete_json(request)

        self.assertNotIn("fallbacks", body)  # Haiku has no server-side fallback
        opus = FakeAnthropic(fake_message('{"a": "ok"}'))
        ClaudeClient(model="claude-opus-5-5", client=opus).complete_json(request)
        self.assertEqual(opus.messages.bodies[0]["fallbacks"], "default")

    def test_api_failures_have_the_cli_kinds(self):

        from controlfreak.anthropic_client import ClaudeClient, classify_api_error  # noqa: PLC0415
        from controlfreak.common import JsonRequest  # noqa: PLC0415

        def err(status, text="x"):
            e = Exception(text)
            e.status_code = status
            return e

        self.assertEqual(classify_api_error(err(401)).kind, "auth")
        self.assertEqual(classify_api_error(err(400, "Your credit balance is too low")).kind, "auth")
        for status in (429, 500, 529, None):
            self.assertEqual(classify_api_error(err(status)).kind, "transient")
        self.assertEqual(classify_api_error(err(400)).kind, "other")
        request = JsonRequest("p:extract", "S", "U", {"type": "object"})
        with self.assertRaises(PipelineError) as ctx:
            ClaudeClient(client=FakeAnthropic(fake_message("", stop_reason="refusal"))).complete_json(request)
        self.assertEqual(ctx.exception.kind, "refusal")   # recorded as final, as with Claude Code

    def test_missing_api_key_stops_the_run(self):
        from controlfreak.anthropic_client import ClaudeClient  # noqa: PLC0415
        from controlfreak.claude_cli import CLIError  # noqa: PLC0415

        client = ClaudeClient(client=FakeAnthropic(fake_message("ok")))
        client.own_client = True   # as if the SDK client were built from an environment without ANTHROPIC_API_KEY
        with self.assertRaises(CLIError) as ctx:
            client.preflight()
        self.assertEqual(ctx.exception.kind, "auth")   # exit status 75, like a bad key


class CommandTests(unittest.TestCase):
    """The command line: the two modes, the skill, and the instructions shipped in prompts/full/."""

    def run_cli(self, argv, runner):
        from unittest import mock  # noqa: PLC0415

        from controlfreak import cli  # noqa: PLC0415

        with mock.patch.object(cli, "LLMRunner", lambda config: runner), contextlib.redirect_stdout(io.StringIO()) as out:
            status = cli.main(argv)
        return status, out.getvalue()

    def test_analysis_stops_after_the_judges_and_report_adds_steps_5_and_6(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = make_paper(Path(tmp))
            runner = FakeRunner()
            runner.preflight = lambda: None
            status, printed = self.run_cli(["--analysis", str(target)], runner)   # `run` is implied
            self.assertEqual(status, 0, printed)
            out = target / "controlfreak"
            self.assertTrue((out / "judgements.jsonl").exists())
            self.assertFalse((out / "consolidation.json").exists() or (out / "report.html").exists())
            self.assertTrue(all(":extract" in c or ":judge:" in c for c in runner.calls))
            self.assertEqual(json.loads((out / "run_state.json").read_text())["stopped_after"], "judge")

            runner.calls.clear()
            status, printed = self.run_cli(["run", "--report", str(target)], runner)
            self.assertEqual(status, 0, printed)
            self.assertEqual(runner.calls, ["p1:consolidate"])               # steps 1-4 are reused
            for name in ("report.html", "report.md", "issues.jsonl", "suggestions.jsonl", "gaps.jsonl"):
                self.assertTrue((out / name).exists(), name)
            self.assertIn("report.html", printed)

    def test_a_mode_is_required_and_a_paper_file_gets_its_own_folder(self):
        from controlfreak.stages import default_out_dir  # noqa: PLC0415

        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.run_cli(["paper.pdf"], FakeRunner())
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "paper.pdf"
            pdf.write_bytes(b"x")
            self.assertEqual(default_out_dir(pdf), Path(tmp) / "paper_controlfreak")
            self.assertEqual(default_out_dir(Path(tmp)), Path(tmp) / "controlfreak")

    def test_install_and_uninstall_the_skill(self):
        from unittest import mock  # noqa: PLC0415

        from controlfreak import cli  # noqa: PLC0415

        self.assertIn("name: controlfreak", cli.skill_source().read_text())
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(Path, "home", return_value=Path(tmp)), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["install"]), 0)
            skill = Path(tmp) / ".claude/skills/controlfreak/SKILL.md"
            self.assertTrue(skill.is_file())
            self.assertEqual(cli.main(["uninstall"]), 0)
            self.assertFalse(skill.exists())

    def test_prompts_full_is_what_the_model_receives(self):
        from controlfreak.common import PROMPTS_DIR  # noqa: PLC0415
        from controlfreak.stages import STAGE_INSTRUCTIONS, system_instructions  # noqa: PLC0415

        for stage, name in STAGE_INSTRUCTIONS.items():
            shipped = (PROMPTS_DIR / "full" / f"{name}.md").read_text(encoding="utf-8")
            self.assertEqual(shipped.rstrip("\n"), system_instructions(stage, LIB).rstrip("\n"),
                             f"prompts/full/{name}.md is out of date: run `controlfreak instructions --write prompts/full`")
            self.assertNotIn("{{", shipped)
            self.assertIn((PROMPTS_DIR / "claim_definition.md").read_text(encoding="utf-8").strip(), shipped)


class ClaudeCodeTests(unittest.TestCase):
    def test_claude_cli_provider_makes_one_headless_call_per_request(self):
        import os  # noqa: PLC0415
        import stat  # noqa: PLC0415
        from unittest import mock  # noqa: PLC0415

        from controlfreak.common import JsonRequest  # noqa: PLC0415
        from controlfreak.llm_runner import LLMTask  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "claude"
            fake.write_text("#!/bin/sh\n" f"printf '%s\\n' \"$@\" > {tmp}/args\ncat > {tmp}/stdin\ncat system_prompt.txt > {tmp}/system\n"
                            "echo '{\"subtype\": \"success\", \"is_error\": false, \"structured_output\": {\"ok\": 1}, "
                            "\"usage\": {\"input_tokens\": 10, \"output_tokens\": 5}, \"total_cost_usd\": 0.002}'\n")
            fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
            runner = LLMRunner(RunnerConfig())  # the default provider
            task = LLMTask("p1:judge:C1", JsonRequest("p1:judge:C1", "INSTRUCTIONS", "PAPER AND CLAIM", {"type": "object"}),
                           Path(tmp) / "judge_C1_x")
            with mock.patch.dict(os.environ, {"CLAUDE_BIN": str(fake)}):
                results = runner.run([task])
            self.assertEqual(results["p1:judge:C1"], ({"ok": 1}, None))
            args = (Path(tmp) / "args").read_text().split("\n")
            for flag, value in (("--model", "claude-haiku-5-5"), ("--effort", "medium"), ("--system-prompt-file", "system_prompt.txt"),
                                ("--tools", "")):
                self.assertEqual(args[args.index(flag) + 1], value)
            self.assertEqual((Path(tmp) / "system").read_text(), "INSTRUCTIONS")   # through a file, not an argument
            self.assertEqual((Path(tmp) / "stdin").read_text(), "PAPER AND CLAIM")
            self.assertTrue(task.response_path.exists())  # kept, so a rerun does not call again
            self.assertEqual(runner.usage["cost_usd"], 0.002)

class ReportRunsTests(unittest.TestCase):
    def test_a_run_stopped_after_the_judges_with_unjudged_claims_is_incomplete(self):
        import contextlib  # noqa: PLC0415
        import io  # noqa: PLC0415

        from controlfreak.cli import report_runs  # noqa: PLC0415
        from controlfreak.stages import Run  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmp:
            done = Run(target=Path(tmp) / "a", out=Path(tmp) / "a_out", claims=[{"claim_id": "C1"}], judgements=[{"claim_id": "C1"}])
            failed_call = Run(target=Path(tmp) / "b", out=Path(tmp) / "b_out", claims=[{"claim_id": "C1"}], incomplete=["C1"])
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(report_runs([done], "analysis"), 0)
                self.assertEqual(report_runs([done, failed_call], "analysis"), 1)   # a share is not "complete" with a claim not judged
            self.assertIn("not judged: C1", out.getvalue())


