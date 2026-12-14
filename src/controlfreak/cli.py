"""ControlFreak: claim-level falsification of interpretability papers.

    controlfreak --analysis PAPER...     steps 1-4: claims, candidate risks, findings, one judgement per empirical claim
    controlfreak --report PAPER...       steps 1-6: the above, then the consolidated, prioritised report
    controlfreak instructions STAGE      print the system instructions of an LLM stage (extract, judge, consolidate)
    controlfreak library                 validate the findings library and rebuild library/index.json
    controlfreak install                 install the skill for Claude Code, Codex and Antigravity (ask your agent:
                                         "Diagnose the paper X.pdf")

PAPER is a PDF, a text file, or a folder holding paper.pdf or paper.txt. The model is called through your Claude Code
login (`--provider claude-code`, the default), your Codex login (`codex`), your Antigravity login (`antigravity`), or
the Anthropic API (`api`, with ANTHROPIC_API_KEY); `--model` and `--effort` take any model and effort level of the
provider. Finished work is kept: running the same command again makes only the missing calls, so `--report` after
`--analysis` only adds steps 5 and 6.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional, Sequence

from .claude_cli import DEFAULT, claude_bin
from .codex_cli import codex_bin
from .antigravity_cli import agy_bin
from .common import PACKAGE_DIR, REPO_ROOT, PipelineError, log
from .library import LIBRARY_DIR, library_summary, load_library, write_index
from .llm_runner import DEFAULT_EFFORT, DEFAULT_MODEL, PROVIDERS, CallsStopped, LLMRunner, RunnerConfig
from .paper import DEFAULT_MAX_CHARS
from .stages import STAGE_INSTRUCTIONS, STAGES, StageOptions, run_pipeline, system_instructions

# Exit status when the run stopped early and can be resumed (sysexits EX_TEMPFAIL).
EXIT_STOPPED = 75
SKILL_NAME = "controlfreak"
COMMANDS = ("run", "instructions", "library", "install", "uninstall")


# --------------------------------------------------------------------------- run


def report_runs(runs, mode: str) -> int:
    failed = incomplete = refused = 0
    for run in runs:
        refused += bool(run.refused or run.refused_claims)
        if run.refused:
            print(f"REFUSED     {run.target}: {run.failed}")
            continue
        if run.failed:
            failed += 1
            print(f"FAILED      {run.target}: {run.failed}")
            continue
        status = "ok        "
        if run.incomplete:
            incomplete += 1
            status = "incomplete"
        if mode == "report" and run.path("report.json").exists():
            summary = json.loads(run.path("report.json").read_text())["summary"]
            what = f"{summary.get('issues', '?')} open risks in {summary.get('suggestions', '?')} suggestions -> {run.path('report.html')}"
        else:
            empirical = sum(c.get("kind") == "empirical" for c in run.claims)
            what = f"{len(run.claims)} claims ({empirical} empirical), {len(run.judgements)} judged or not assessed -> {run.out}"
        print(f"{status}  {run.target}: {what}"
              + (f"; not judged: {', '.join(run.incomplete)}" if run.incomplete else "")
              + (f"; declined by the model: {', '.join(run.refused_claims)}" if run.refused_claims else ""))
    if refused:
        print(f"\n{refused} paper(s) with calls the model's safety filter declined (papers quoting harmful prompts): "
              "a final outcome, recorded in the results; they are not asked again.")
    if failed or incomplete:
        print(f"\n{failed} paper(s) failed, {incomplete} incomplete. Run the same command again: finished work is reused "
              "and only the failed calls are made again.")
    return 1 if failed or incomplete else 0


def cmd_run(args: argparse.Namespace) -> int:
    lib = load_library(Path(args.library))
    if lib.errors:
        raise PipelineError("the findings library has errors; run `controlfreak library`")
    targets = [Path(t) for t in args.paper]
    if args.out and len(targets) > 1:
        raise PipelineError("--out works with a single paper; use --out-root for several")
    out_dirs = [Path(args.out)] if args.out else [Path(args.out_root) / t.stem for t in targets] if args.out_root else None
    stop_after = args.stop_after or ("judge" if args.analysis else None)
    runner = LLMRunner(RunnerConfig(
        provider=args.provider, model=args.model, effort=args.effort, max_tokens=args.max_tokens, workers=args.workers,
        fallbacks=not args.no_fallbacks, wait_on_limit=args.wait_on_limit,
    ))
    options = StageOptions(max_chars=args.max_chars, findings_per_risk=args.findings_per_risk, from_stage=args.from_stage)
    try:
        runner.preflight()
        runs = run_pipeline(targets, lib, runner, options, out_dirs=out_dirs, stop_after=stop_after)
    except CallsStopped as exc:
        if exc.kind == "config":  # the same command would stop again
            raise
        print(f"\nSTOPPED: {exc}", file=sys.stderr)
        return EXIT_STOPPED
    return report_runs(runs, "report" if stop_after is None else "analysis")


# --------------------------------------------------------------------------- other commands


def cmd_instructions(args: argparse.Namespace) -> int:
    lib = load_library(Path(args.library))
    if args.write:
        out = Path(args.write)
        for stage, name in STAGE_INSTRUCTIONS.items():
            write_text(out / f"{name}.md", system_instructions(stage, lib))
            print(f"wrote {out / f'{name}.md'}")
        return 0
    if not args.stage:
        raise PipelineError(f"name a stage ({', '.join(STAGE_INSTRUCTIONS)}) or pass --write DIR")
    print(system_instructions(args.stage, lib))
    return 0


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.rstrip("\n") + "\n", encoding="utf-8")


def cmd_library(args: argparse.Namespace) -> int:
    lib = load_library(Path(args.library))
    for w in lib.warnings:
        log(f"warning: {w}")
    if lib.errors:
        for e in lib.errors:
            print(f"error: {e}")
        return 1
    path = write_index(lib)
    print(library_summary(lib))
    print(f"wrote {path}")
    if args.page:
        from .render import render_library  # noqa: PLC0415

        target = Path(args.page)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(render_library(lib), encoding="utf-8")
        print(f"wrote {target}")
    return 0


def skill_source() -> Path:
    """The skill's SKILL.md: inside the installed package, else in the repository checkout."""
    installed = PACKAGE_DIR / "skill" / "SKILL.md"
    return installed if installed.is_file() else REPO_ROOT / "skill" / "SKILL.md"


class Agent(NamedTuple):
    title: str
    skills: str  # its folder of personal skills, under the home folder
    binary: Callable[[], str]  # raises PipelineError when it is not installed


AGENTS: Dict[str, Agent] = {
    "claude-code": Agent("Claude Code", ".claude/skills", claude_bin),
    "codex": Agent("Codex", ".agents/skills", codex_bin),
    "antigravity": Agent("Antigravity", ".gemini/config/skills", agy_bin),
}


def skill_dir(agent: str) -> Path:
    return Path.home() / AGENTS[agent].skills / SKILL_NAME


def chosen_agents(args: argparse.Namespace) -> List[str]:
    unknown = [a for a in args.agent if a not in AGENTS]
    if unknown:
        raise PipelineError(f"unknown agent {', '.join(unknown)} (choose from {', '.join(AGENTS)})")
    return args.agent


def is_installed(agent: str) -> bool:
    try:
        return bool(AGENTS[agent].binary())
    except PipelineError:
        return False


def cmd_install(args: argparse.Namespace) -> int:
    agents = chosen_agents(args) or [a for a in AGENTS if is_installed(a)] or ["claude-code"]
    for agent in agents:
        folder = skill_dir(agent)
        folder.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(skill_source(), folder / "SKILL.md")
        print(f"installed for {AGENTS[agent].title}: {folder / 'SKILL.md'}")
    print(f"\nStart {' or '.join(AGENTS[a].title for a in agents)} in the folder that holds the paper and ask:\n"
          "    Diagnose the paper <file name of the PDF>")
    return 0


def cmd_uninstall(args: argparse.Namespace) -> int:
    for agent in chosen_agents(args) or list(AGENTS):
        folder = skill_dir(agent)
        if (folder / "SKILL.md").exists():
            shutil.rmtree(folder)
            print(f"removed {folder}")
    return 0


# --------------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="controlfreak", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--library", default=str(LIBRARY_DIR), help="Findings library directory (taxonomy.yaml + sources/).")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("run", help="Diagnose papers (the default command: `controlfreak --report paper.pdf`).")
    p.add_argument("paper", nargs="+", help="PDF, text file, or folder holding paper.pdf or paper.txt.")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--analysis", action="store_true",
                      help="Steps 1-4: extract claims, route them to risks, retrieve findings, judge each empirical claim.")
    mode.add_argument("--report", action="store_true",
                      help="Steps 1-6: also consolidate the open risks into suggestions and write the report.")
    p.add_argument("--out", help="Output folder (one paper). Default: <paper>_controlfreak/ next to a file, "
                                 "<folder>/controlfreak/ for a folder.")
    p.add_argument("--out-root", help="Write each paper's output under this folder, in a folder named after the paper.")
    g = p.add_argument_group("model")
    g.add_argument("--provider", choices=list(PROVIDERS), default="claude-code",
                   help="claude-code (default): `claude -p` on your Claude Code login, e.g. a Claude subscription; "
                        "codex: `codex exec` on your Codex login; antigravity: `agy` on your Antigravity login; "
                        "api: the Anthropic API with ANTHROPIC_API_KEY (pip install anthropic).")
    g.add_argument("--model", default=None, help=f"Any model of the provider, by the name its own tool uses (default: {DEFAULT_MODEL}; "
                                                 "for codex and antigravity, the model that tool is set to).")
    g.add_argument("--effort", default=None, help="Any reasoning effort level of the model, e.g. low, medium, high, xhigh, max "
                                                  f"(default: {DEFAULT_EFFORT}); `{DEFAULT}` sends none, so the model's own default applies.")
    g.add_argument("--workers", type=int, default=8, help="Calls in parallel.")
    g.add_argument("--wait-on-limit", action="store_true",
                   help="At the usage limit, wait for the reset and continue (default: stop; rerun to continue).")
    g.add_argument("--max-tokens", type=int, default=None, help="api: max output tokens per call, thinking included (default: 32000, more at effort high and above).")
    g.add_argument("--no-fallbacks", action="store_true", help="api: turn off the server-side refusal fallback.")
    g = p.add_argument_group("stages")
    g.add_argument("--stop-after", choices=STAGES[:-1], help="Stop after this step (e.g. extract, to check the claims by hand "
                                                             "in claims.jsonl before they are judged).")
    g.add_argument("--from-stage", choices=STAGES, help="Recompute this step and the ones after it.")
    g.add_argument("--max-chars", type=int, default=DEFAULT_MAX_CHARS, help="Paper characters sent to the model.")
    g.add_argument("--findings-per-risk", type=int, default=5, help="Findings retrieved per candidate risk.")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("instructions", help="Print the system instructions of an LLM stage, as the model receives them.")
    p.add_argument("stage", nargs="?", choices=list(STAGE_INSTRUCTIONS))
    p.add_argument("--write", metavar="DIR", help="Write all three to DIR instead (as in prompts/full/).")
    p.set_defaults(func=cmd_instructions)

    p = sub.add_parser("library", help="Validate the findings library and rebuild its index.json.")
    p.add_argument("--page", metavar="HTML", help="Also write a browsable page of the library.")
    p.set_defaults(func=cmd_library)

    for name, func, what in (("install", cmd_install, "Install the skill (default: for each of these tools found on this computer)."),
                             ("uninstall", cmd_uninstall, "Remove the skill (default: from all of them).")):
        p = sub.add_parser(name, help=what, description=what)
        p.add_argument("agent", nargs="*", metavar="AGENT", help=f"Only for these: {', '.join(AGENTS)}.")
        p.set_defaults(func=func)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    argv: List[str] = list(sys.argv[1:] if argv is None else argv)
    # `controlfreak --report paper.pdf` is `controlfreak run --report paper.pdf`
    lead = 2 if argv[:1] == ["--library"] else 0
    if argv[lead:] and argv[lead] not in COMMANDS + ("-h", "--help"):
        argv = argv[:lead] + ["run"] + argv[lead:]
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except PipelineError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
