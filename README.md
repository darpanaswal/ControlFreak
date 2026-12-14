# ControlFreak

ControlFreak checks the claims of an interpretability paper against a library of
methodological risks, and the controls published work recommends for them. It
extracts the paper's claims, finds the risks that could undermine each empirical
claim, judges whether the paper rules each one out, and reports the missing
controls by priority.

Paper: [Is AI Interpretability Out of Control? Mapping and Auditing Methodological
Risks](https://arxiv.org/abs/2612.10031) · Project page:
[darpanaswal.github.io/projects/controlfreak](https://darpanaswal.github.io/projects/controlfreak/)

It runs on the login of the coding agent you already use: Claude Code, Codex or
Antigravity (no API key needed), or on the Anthropic API. Any model of the
provider can be used, at any of its reasoning effort levels.

## Install

```bash
pip install git+https://github.com/darpanaswal/ControlFreak.git   # or: pip install .  in a clone of this repository
pip install anthropic                                             # only for --provider api
controlfreak install                                              # the skill, for each agent found (optional)
```

The default provider calls `claude -p`, so [Claude Code](https://claude.com/claude-code)
must be installed and logged in (run `claude` once). The others need their own
command-line tool installed and logged in: `codex` for `--provider codex`, `agy`
for `--provider antigravity`. When several copies are installed (the desktop app
and editor extensions bring their own), the newest is used; set `CLAUDE_BIN`,
`CODEX_BIN` or `AGY_BIN` to choose one.

## Use

From Claude Code, Codex or Antigravity, with the skill installed, in the folder
that holds the paper:

> Diagnose the paper paper.pdf

From the command line:

```bash
controlfreak --report paper.pdf      # steps 1-6: the full diagnosis and its report
controlfreak --analysis paper.pdf    # steps 1-4: claims and judgements only
```

| Mode | Steps | Model calls | Output |
|---|---|---|---|
| `--analysis` | 1. claim extraction, 2. routing to risks, 3. finding retrieval, 4. judging | one per paper, plus one per empirical claim | `claims.jsonl`, `routes.jsonl`, `context/`, `judgements.jsonl` |
| `--report` | the above, then 5. consolidation and 6. aggregation | plus one per paper | also `report.html`, `report.md`, `issues.jsonl`, `suggestions.jsonl`, `gaps.jsonl` |

A paper is a PDF, a text file, or a folder holding one. Several papers can be
given at once. Output goes to `<stem>_controlfreak/` next to a paper file
(`--out` or `--out-root` to change it). Finished work is kept: running the same
command again only makes the missing calls, so `--report` after `--analysis`
only adds steps 5 and 6.

### Providers, models and effort

| `--provider` | Calls the model through | Needs | Default model |
|---|---|---|---|
| `claude-code` (default) | `claude -p`, one headless call per request | a logged-in Claude Code | Claude Haiku 5.5 |
| `codex` | `codex exec`, one headless call per request | a logged-in Codex CLI | the model Codex is set to |
| `antigravity` | `agy`, one headless call per request | a logged-in Antigravity CLI | the model Antigravity is set to |
| `api` | the Anthropic API | `ANTHROPIC_API_KEY`, `pip install anthropic` | Claude Haiku 5.5 |

`--model` takes any model of the provider, named as its own tool names it
(`claude-opus-5-5`, `gpt-6-luna`, `gemini-4-hydrogen`, ...). `--effort` takes
any reasoning effort level of that model (`low`, `medium`, `high`, `xhigh`,
`max`, ...; default `medium`), or `default` to send none. A model or effort
level the provider does not have stops the run before any work, with exit
status 2 and the levels that exist when the provider lists them. The results in
the paper were made with Claude Haiku 5.5 at medium effort; other models have
not been evaluated with ControlFreak.

Every provider makes up to 8 calls in parallel (`--workers`). A paper's text
comes first in each of its judge prompts, so a provider that caches prompt
prefixes can reuse it; how much it caches depends on the provider and its
version (Codex, for one, caches only calls with the same answer format, which
judge calls do not share). At a usage limit, or when the login or key cannot be used, the run stops with exit
status 75. Run the same command again to continue, or add `--wait-on-limit` to
wait for the reset.

Each run folder records in `models.json` which provider, model and effort
answered each step, and the report names them. Finished work is reused, so a
folder made with one model is not silently continued with another: the run
stops and asks for the same `--model` and `--effort`, another `--out`, or
`--from-stage` to redo the work from that step with the new model.

To check the claims by hand before they are judged, run with
`--stop-after extract`, edit `claims.jsonl`, then run again: edited claims are
routed and judged again.

## What is in this repository

| Folder | Contents |
|---|---|
| [`prompts/`](prompts/) | The system instructions of the three LLM steps, and [`full/`](prompts/full/) with what the model receives. See [`prompts/README.md`](prompts/README.md). |
| [`library/`](library/) | The findings library: [`taxonomy.yaml`](library/taxonomy.yaml) (method families, claim types, risks with their general controls) and [`sources/`](library/sources/) (one file per source paper, with its findings). |
| [`src/controlfreak/`](src/controlfreak/) | The code. |
| [`skill/`](skill/) | The skill, for Claude Code, Codex and Antigravity (`controlfreak install [claude-code] [codex] [antigravity]`). |
| [`corpus/`](corpus/) | Not part of the agent: the instructions that selected the 1,993 papers of the paper's corpus. |
| [`tests/`](tests/) | Offline tests (no model calls): `python3 -m unittest discover -s tests`. |

## The findings library

Each risk is routed by claim type alone. Method-specific knowledge lives in the
findings: each source file lists what a paper showed, the method families it
was shown for, the risks it is evidence for, and the control it recommends.
For each candidate risk of a claim, the judge sees up to five findings: those
for the claim's own method family, then for other families in the same group,
then those that apply to any method. When no finding fits, it adapts the
risk's general controls instead.

To add a source, write `library/sources/<source_id>.yaml` following an existing
file, then validate the library and rebuild its index:

```bash
controlfreak library                             # validate, write library/index.json
controlfreak library --page library.html         # also a browsable page of the library
controlfreak instructions --write prompts/full   # after changing the taxonomy or a prompt
```

## Citation

If you use ControlFreak, its taxonomy or its library, please cite:

```bibtex
@misc{aswal2026controlfreak,
  title         = {Is {AI} Interpretability Out of Control? Mapping and Auditing Methodological Risks},
  author        = {Aswal, Darpan and M{\'e}loux, Maxime and Helmers, Flora and Zhou, Yongxin
                   and Zhang, Xinhao and Dirupo, Giada and Portet, Fran{\c{c}}ois
                   and Li, Chuyuan and Peyrard, Maxime},
  year          = {2026},
  eprint        = {2612.10031},
  archivePrefix = {arXiv},
  primaryClass  = {cs.CL},
  url           = {https://arxiv.org/abs/2612.10031}
}
```

## License

[MIT](LICENSE).
