"""Load a target paper as text: a corpus paper folder, a PDF, or a text/markdown file.

The bibliography is dropped and everything else is kept: the main body in full where possible, then the
appendix until the character budget is used, because appendices often contain the controls a judge needs.

Where the bibliography ends is read from the PDF's typography, not guessed from the text. A section heading
is set in bold or at the large size of the reference heading itself; reference entries are body-size,
regular text. So the bibliography runs from the reference heading to the next such heading line, whatever
that heading says ("A", "A. Appendix", "Contents", "NeurIPS Paper Checklist", ...). Lines repeated on
several pages (running headers) are never headings. The span is dropped only if it reads as a bibliography
(reference-style years and venues throughout); otherwise, and for text or markdown input, where there is
no typography to read, nothing is dropped. The loader never discards text it cannot identify as references.

On 2026-11-19 this was checked on every full-text PDF of the corpus (103): every bibliography was found,
and none of the dropped spans contained appendix text.

Pre-extraction: an earlier run may have written what was read from each paper folder's PDF to
paper_text.json (TEXT_FILE), with the PDF's checksum and EXTRACTOR_VERSION. load_paper reads that file
instead of the PDF while both still match, so a corpus run uses exactly the text that was checked. Change
EXTRACTOR_VERSION whenever read_pdf, find_bibliography or clean_text changes what they produce.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .common import PipelineError

# Paper characters sent to the model: body and appendix of 96% of the 100 full-text corpus papers fit. Prompts are
# also kept below the token limit in stages.fit_paper.
DEFAULT_MAX_CHARS = 150_000

# Shown wherever the text is cut, so the extractor and everyone who checks it know what was left out.
CUT_NOTE = "[The rest of the appendix is not included in this text.]"

# A paper with less text than this is not analysed (a scanned PDF, an abstract page, a broken file).
MIN_TEXT_CHARS = 5_000
TEXT_FILE = "paper_text.json"
EXTRACTOR_VERSION = "2026-11-19b"  # b: NUL kept as U+FFFD, control characters removed
MIN_CHARS_PER_PAGE = 300

REFERENCE_HEADING = re.compile(r"^(?:\d+\.?\s*)?(?:References|REFERENCES|Bibliography|BIBLIOGRAPHY|Works Cited|"
                               r"WORKS CITED|Reference|REFERENCE)$")
# Marks of a reference entry: a year as entries end or give it ("2019." "2020a," "(2021)."), and venue words.
REF_YEAR = re.compile(r"\b(?:19|20)\d\d[a-z]?\)?[.,](?=\s|$)")
REF_MARKER = re.compile(r"arXiv|In Proceedings|Proceedings of|Association for Computational|Conference on|Journal of|"
                        r"\bpages \d|\bpp\. ?\d|Transactions on|Workshop|preprint|OpenReview|Curran Associates|PMLR|"
                        r"URL|https?://|doi")
BOLD_FONT = re.compile(r"Bold|Medi|Semibold|SemiBold|Black|Heavy|\.B$|-B$|BX")
WINDOW = 600
# Share of 600-character windows of the dropped span that must look like reference entries.
MIN_REFERENCE_SHARE = 0.6


@dataclass
class Paper:
    paper_id: str
    title: str
    source_path: str
    text: str
    full_chars: int
    metadata: Dict[str, Any] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    bibliography: Dict[str, Any] = field(default_factory=dict)  # how the bibliography was found (or why not)

    @property
    def text_sha(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()[:16]


# --------------------------------------------------------------------------- PDF text with its typography


@dataclass
class Line:
    page: int
    text: str
    size: float      # size of the line's main span
    max_size: float  # its largest span (a small-caps heading's capital letters)
    bold: bool       # every span bold
    offset: int      # where the line starts in the extracted text


def _fitz():
    try:
        import pymupdf as fitz  # noqa: PLC0415
    except ImportError:
        try:
            import fitz  # older PyMuPDF  # noqa: PLC0415
        except ImportError as exc:
            raise PipelineError("reading PDFs needs PyMuPDF: pip install pymupdf") from exc
    return fitz


def _is_bold(span: Dict[str, Any]) -> bool:
    return bool(span["flags"] & 16) or bool(BOLD_FONT.search(span.get("font", "")))


def read_pdf(pdf_path: Path) -> Tuple[str, List[Line], int]:
    """The PDF's text (pages marked "[page n]", one line per text line) with every line's typography."""
    fitz = _fitz()
    parts: List[str] = []
    lines: List[Line] = []
    pos = 0
    try:
        doc = fitz.open(pdf_path)
    except Exception as exc:  # noqa: BLE001 - any PyMuPDF failure means the file cannot be read
        raise PipelineError(f"{pdf_path}: cannot open the PDF ({exc})") from exc
    with doc:
        n_pages = len(doc)
        for pno, page in enumerate(doc):
            head = f"[page {pno + 1}]\n"
            parts.append(head)
            pos += len(head)
            try:
                blocks = page.get_text("dict")["blocks"]
            except Exception:  # noqa: BLE001 - a broken page loses its text, not the paper
                blocks = []
            for block in blocks:
                for raw in block.get("lines", []):
                    spans = [s for s in raw.get("spans", []) if s.get("text", "").strip()]
                    text = "".join(s.get("text", "") for s in raw.get("spans", [])).strip()
                    if not spans or not text:
                        continue
                    main = max(spans, key=lambda s: len(s["text"].strip()))
                    lines.append(Line(pno, text, round(main["size"], 1), round(max(s["size"] for s in spans), 1),
                                      all(_is_bold(s) for s in spans), pos))
                    parts.append(text + "\n")
                    pos += len(text) + 1
                parts.append("\n")
                pos += 1
    return "".join(parts), lines, n_pages


def _reference_like(chunk: str) -> bool:
    return len(REF_YEAR.findall(chunk)) >= 1 or len(REF_MARKER.findall(chunk)) >= 2


def reference_share(span: str) -> float:
    windows = [span[i:i + WINDOW] for i in range(0, len(span), WINDOW)]
    return sum(_reference_like(w) for w in windows) / max(1, len(windows))


def find_bibliography(text: str, lines: List[Line]) -> Dict[str, Any]:
    """{"start", "end"} offsets of the bibliography in `text`, and how it was found; {"found": False, "why"} if not."""
    if not lines:
        return {"found": False, "why": "no text lines"}
    body = Counter(line.size for line in lines).most_common(1)[0][0]
    pages_of: Dict[str, set] = {}
    for line in lines:
        pages_of.setdefault(line.text, set()).add(line.page)
    running = {t for t, pages in pages_of.items() if len(pages) >= 3}
    for i, ref in enumerate(lines):
        if not REFERENCE_HEADING.match(ref.text):
            continue
        after = text[ref.offset + len(ref.text):]
        if sum(_reference_like(after[k:k + WINDOW]) for k in range(0, 3 * WINDOW, WINDOW)) < 2:
            continue  # a word "References" not followed by reference entries
        large = ref.max_size > body + 0.5

        def is_heading(line: Line) -> bool:
            if line.text in running or len(line.text) > 90 or not re.search(r"[A-Za-z]", line.text):
                return False
            if line.bold and line.size >= body - 0.3:
                return True
            return large and line.max_size >= ref.max_size - 0.3  # same size as the reference heading (ICLR)

        nxt = next((j for j in range(i + 1, len(lines)) if is_heading(lines[j])), None)
        start, end = ref.offset, lines[nxt].offset if nxt is not None else len(text)
        share = reference_share(text[start:end])
        found = {"found": True, "start": start, "end": end, "reference_share": round(share, 2),
                 "next_heading": lines[nxt].text if nxt is not None else None, "page": ref.page + 1}
        if share < MIN_REFERENCE_SHARE:
            return {"found": False, "why": f"the span after the reference heading does not read as references "
                                           f"(share {share:.2f}); nothing dropped", "candidate": found}
        return found
    return {"found": False, "why": "no reference heading followed by reference entries"}


# --------------------------------------------------------------------------- text assembly


# PyMuPDF writes a glyph it cannot map (often a mathematical symbol) as NUL: kept visible as U+FFFD. Other control
# characters carry nothing. Neither may reach a prompt: a NUL cannot be passed to a process at all.
UNMAPPED_GLYPH = "\ufffd"
CONTROL_CHARS = re.compile(r"[\x01-\x08\x0b\x0e-\x1f\x7f]")


def clean_text(text: str) -> str:
    text = CONTROL_CHARS.sub("", text.replace("\x00", UNMAPPED_GLYPH).replace("\x0c", "\n"))
    text = re.sub(r"-\n(?=[a-z])", "", text)            # de-hyphenate line breaks
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def fit_budget(body: str, appendix: str, max_chars: int) -> Tuple[str, List[str]]:
    warnings = []
    body, appendix = body.strip(), appendix.strip()
    if len(body) >= max_chars:
        warnings.append(f"main body truncated from {len(body)} to {max_chars} characters; appendix omitted")
        return body[:max_chars] + f"\n\n{CUT_NOTE.replace('the appendix', 'the paper')}", warnings
    text = body
    if appendix:
        room = max_chars - len(body) - 40
        if room > 500:
            part = appendix[:room]
            text += "\n\n[APPENDIX]\n" + part
            if len(part) < len(appendix):
                text += f"\n\n{CUT_NOTE}"
                warnings.append(f"appendix truncated to {len(part)} of {len(appendix)} characters")
        else:
            text += f"\n\n{CUT_NOTE}"
            warnings.append("appendix omitted (budget used by main body)")
    return text, warnings


def _source(target: Path) -> Path:
    if target.is_dir():
        # The PDF first: only it carries the typography that locates the bibliography. Its saved extraction
        # (TEXT_FILE) is used when the PDF itself is not there.
        candidates = [target / "paper.pdf", *sorted(target.glob("*.pdf")), target / TEXT_FILE, target / "paper.txt", target / "paper.md"]
        source = next((p for p in candidates if p.exists()), None)
        if source is None:
            raise PipelineError(f"{target}: no paper.pdf, {TEXT_FILE}, paper.txt or paper.md")
        return source
    if target.exists():
        return target
    raise PipelineError(f"{target} does not exist")


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def extract_pdf(source: Path) -> Dict[str, Any]:
    """Everything load_paper needs from a PDF, before the character budget: cleaned body and appendix, the
    bibliography found (or why not), warnings. Raises PipelineError if the PDF is not a usable paper."""
    raw, lines, n_pages = read_pdf(source)
    bib = find_bibliography(raw, lines)
    warnings: List[str] = []
    if bib["found"]:
        body, appendix = raw[:bib["start"]], raw[bib["end"]:]
    else:
        body, appendix = raw, ""
        warnings.append(f"bibliography kept: {bib['why']}")
    full = clean_text(raw)
    if n_pages and len(full) / n_pages < MIN_CHARS_PER_PAGE:
        raise PipelineError(f"{source}: {len(full)} characters over {n_pages} pages: no text layer (a scanned PDF?)")
    if len(full) < MIN_TEXT_CHARS:
        raise PipelineError(f"{source}: only {len(full)} characters of text; not a full paper")
    return {"extractor": EXTRACTOR_VERSION, "pdf": source.name, "pdf_sha256": file_sha256(source), "pages": n_pages,
            "body": clean_text(body), "appendix": clean_text(appendix), "full_chars": len(full),
            "title_guess": _guess_title(full), "bibliography": {k: v for k, v in bib.items() if k not in ("start", "end")},
            "warnings": warnings}


def read_saved_text(path: Path) -> Optional[Dict[str, Any]]:
    """A saved extraction, or None if it is missing, unreadable or from another extractor version."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    needed = ("extractor", "pdf_sha256", "body", "appendix", "full_chars", "bibliography", "warnings")
    if not isinstance(data, dict) or any(k not in data for k in needed) or data["extractor"] != EXTRACTOR_VERSION:
        return None
    return data


def pdf_text(source: Path, save: bool = False) -> Dict[str, Any]:
    """The extraction of a PDF: the saved one next to it if it is of this PDF (same checksum) and this
    extractor, else a fresh one (written to TEXT_FILE when `save`)."""
    saved_path = source.parent / TEXT_FILE
    saved = read_saved_text(saved_path) if saved_path.exists() else None
    if saved is not None and saved.get("pdf") == source.name and saved["pdf_sha256"] == file_sha256(source):
        return saved
    data = extract_pdf(source)
    if save:
        tmp = saved_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(saved_path)
    return data


def load_paper(target: Path, max_chars: int = DEFAULT_MAX_CHARS, save_text: bool = False) -> Paper:
    """target: a paper folder (corpus layout), a .pdf, or a .txt/.md file. Raises PipelineError (never anything
    else) when the paper cannot be used, so one bad paper is reported and skipped, not a crash of the batch.
    save_text: write a PDF's extraction to TEXT_FILE next to it (see the module docstring)."""
    target = Path(target)
    metadata: Dict[str, Any] = {}
    meta_path = target / "metadata.json" if target.is_dir() else None
    if meta_path is not None and meta_path.exists():
        try:
            metadata = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise PipelineError(f"{meta_path}: unreadable metadata ({exc})") from exc
    source = _source(target)

    if source.suffix.lower() == ".pdf":
        data = pdf_text(source, save=save_text)
    elif source.name == TEXT_FILE:
        data = read_saved_text(source)
        if data is None:
            raise PipelineError(f"{source}: unreadable, or written by another extractor version than {EXTRACTOR_VERSION}; "
                                f"extract it again from the PDF")
    else:
        try:
            raw = source.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise PipelineError(f"{source}: unreadable ({exc})") from exc
        if source.name == "paper.md" and "## Abstract" in raw and len(raw) < 6000:
            raise PipelineError(f"{source}: only the corpus abstract card is available, not the paper's text")
        full = clean_text(raw)
        if len(full) < MIN_TEXT_CHARS:
            raise PipelineError(f"{source}: only {len(full)} characters of text; not a full paper")
        data = {"body": full, "appendix": "", "full_chars": len(full), "title_guess": _guess_title(full),
                "bibliography": {"found": False, "why": "text input: no typography to locate the bibliography"},
                "warnings": ["bibliography kept: the input is text, not a PDF"]}
    warnings = list(data["warnings"])
    text, budget_warnings = fit_budget(data["body"], data["appendix"], max_chars)
    warnings.extend(budget_warnings)

    title = metadata.get("title") or data.get("title_guess") or source.stem
    paper_id = metadata.get("paper_id") or hashlib.sha1(str(source.resolve()).encode()).hexdigest()[:12]
    keep = {k: metadata[k] for k in ("venue", "year", "authors", "urls", "classification", "corpus_path") if k in metadata}
    return Paper(paper_id=paper_id, title=title, source_path=str(source), text=text, full_chars=data["full_chars"],
                 metadata=keep, warnings=warnings, bibliography=data["bibliography"])


def _guess_title(raw: str) -> Optional[str]:
    for line in raw.splitlines()[:15]:
        line = line.strip().lstrip("#").strip()
        if 15 <= len(line) <= 200 and not line.lower().startswith(("[page", "arxiv", "published", "proceedings")):
            return line
    return None


def check_paper(target: str, max_chars: int = DEFAULT_MAX_CHARS, save: bool = False) -> Dict[str, Any]:
    """One row of a text check: whether the paper can be used, and how its text was read.
    save: also write the PDF's extraction to TEXT_FILE, for later runs to read."""
    try:
        paper = load_paper(Path(target), max_chars, save_text=save)
    except PipelineError as exc:
        return {"target": target, "usable": False, "reason": str(exc)}
    except Exception as exc:  # noqa: BLE001 - reported, never raised: the check covers the whole corpus
        return {"target": target, "usable": False, "reason": f"internal error: {exc!r}"}
    return {"target": target, "usable": True, "source": paper.source_path, "chars_used": len(paper.text),
            "chars_full": paper.full_chars, "bibliography": paper.bibliography, "warnings": paper.warnings}

