---
name: controlfreak
description: Diagnose an interpretability paper, draft or claim, claim by claim, against a curated library of methodological risks and the controls that address them, by running ControlFreak. Use when asked to critique or diagnose an interpretability paper or claim, or to find which known methodological risks apply to it and which controls are missing.
---

# ControlFreak: diagnose an interpretability paper

Diagnose the paper with the `controlfreak` command (installed with the `controlfreak` package; in a
checkout of its repository without the package installed, run `python3 -m controlfreak` with `src` on
`PYTHONPATH`). If the command is missing, ask the user to install the package
(`pip install git+https://github.com/darpanaswal/ControlFreak.git`, then `controlfreak install`).

ControlFreak makes every model call itself: claim extraction, one judgement per empirical claim and
one consolidation call per paper, with Claude Haiku 5.5 at medium reasoning effort. Routing claims to
candidate risks, retrieving findings from the library and writing the report are deterministic code.
Do not answer its requests yourself, and do not edit its request or response files.

## Choose how it calls Claude

- Default (`--provider claude-code`): each call is a headless `claude -p` on the user's own Claude Code
  login, e.g. a Claude subscription. No API key is needed.
- `--provider api`: the Anthropic API, billed to `ANTHROPIC_API_KEY`. Use it only when the user asks
  for the API, or when `claude` cannot be used and `ANTHROPIC_API_KEY` is set. It needs
  `pip install anthropic`.

## Choose the mode

- `--report` (the default choice): steps 1-6, the full diagnosis with the report.
- `--analysis`: steps 1-4 only: claims, candidate risks and one judgement per empirical claim, without
  the consolidated report. Use it when the user asks only for the raw assessments, or for many papers
  whose numbers will be analysed together. Running `--report` later on the same paper reuses them and
  only adds steps 5 and 6.

## Run

1. Run `controlfreak --report <paper.pdf | paper.txt | paper folder>`. It takes a few minutes: give the
   command a 10-minute timeout, or run it in the background and wait for it to finish. Its output goes
   to `<stem>_controlfreak/` next to a paper file, or `<folder>/controlfreak/` for a folder.
2. Read how it ended. Finished calls are always kept, and running the same command again makes only
   the missing ones:
   - exit status 0: done.
   - exit status 75, `STOPPED`: the Claude usage limit was reached, or Claude cannot be used (not logged
     in, no API credit, or the model is unavailable). Tell the user the message (it gives the reset
     time). Do not loop: run the same command again only after the reset, or once the user has fixed
     the login or key.
   - exit status 1, `incomplete`: the claims it lists as "not judged" had a failed call. Run the same
     command once more to judge them.
   - `FAILED` for a paper: its text cannot be used (no PDF, no text layer, abstract only) or it hit an
     error; tell the user the reason. Other papers of the run are not affected.

If the user wants to check the claims before they are judged, or names one claim to focus on, run with
`--stop-after extract`, let them edit `claims.jsonl` (for a focus claim, keep it and the claims it rests
on), then rerun: changed claims are re-routed and re-judged.

## Results

- After `--analysis`: `claims.jsonl` (each claim with its kind, claim types, method families, quote,
  importance and the claims it rests on), `routes.jsonl` (the candidate risks of each empirical claim),
  `context/` (the findings retrieved for each) and `judgements.jsonl` (per claim and candidate risk: a
  status, a severity, a rationale, the quote behind it and, for open risks, a control adapted to the
  paper; a verdict per claim).
- After `--report`, also: `report.html` (open it in a browser) and `report.md` for people,
  `issues.jsonl` (every open risk with its priority), `suggestions.jsonl` (the open risks grouped into
  checks classed key, routine, secondary or minor) and `gaps.jsonl` (problems the library does not
  cover).

Give the user the path of `report.html` and summarise it with the report's own verdicts, statuses and
key suggestions. Report a diagnosis only once `controlfreak` has written it. If you stop before that,
say that the diagnosis is not finished and why; never present your own reading of the paper as its
result.
