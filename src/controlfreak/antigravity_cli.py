"""Models through the Antigravity CLI (`agy -p`), on the user's own Antigravity login (`--provider antigravity`).

Antigravity has no flag for a system prompt, so each request runs in a temporary folder as a custom agent
(`.agents/agents/controlfreak/agent.md`) that holds the request's own instructions and has one tool, `finish`, through
which the CLI returns the structured answer (`--json-schema`). The message goes through stdin (`--input-format
stream-json`), as it can be longer than a command-line argument may be. Antigravity saves every conversation; each
call deletes its own afterwards. Same interface and failure kinds as claude_cli.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from .claude_cli import DEFAULT, PING, CLIError, call_timeout, classify, find_binary, open_schema, parse_json
from .common import PROMPTS_DIR, JsonRequest, PipelineError

AGENT = "controlfreak"
AGENT_HEADER = f"---\nname: {AGENT}\ndescription: Answers one ControlFreak request.\ntools: [finish]\n---\n"
# Added to every request's instructions: without it the model writes the whole answer as text first, then again
# through the tool.
ANSWER_RULE = PROMPTS_DIR / "antigravity_answer.md"
LEVEL = re.compile(r"-(none|low|medium|high|xhigh|max)$")


def agy_bin() -> str:
    return find_binary("agy", "AGY_BIN", [".gemini/bin/agy", ".local/bin/agy"])


def default_model() -> str:
    """The model the user's Antigravity CLI is set to, without its effort; DEFAULT if it does not say."""
    try:
        proc = subprocess.run([agy_bin(), "-p=/model", "--output-format", "json"], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=120)
        return split_model(json.loads(proc.stdout)["command"]["data"]["id"])[0]
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError):
        return DEFAULT


def split_model(model: str) -> Tuple[str, Optional[str]]:
    """`agy models` lists one name per effort level: gemini-4-hydrogen-high is gemini-4-hydrogen at high."""
    m = LEVEL.search(model)
    return (model[:m.start()], m.group(1)) if m else (model, None)


def forget(conversation_id: str) -> None:
    """Delete the conversation a call left in the user's Antigravity history (this one only)."""
    try:
        subprocess.run([agy_bin(), "conversations", "clean", "--yes", conversation_id], stdin=subprocess.DEVNULL,
                       capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        pass


def agy_json(model: str, system: str, user: str, schema: Dict[str, Any], effort: str = DEFAULT,
             timeout: int = 1800) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """One structured call. Returns (result, the CLI's result event, with `prompt_tokens`: the size of the prompt)."""
    cmd = [agy_bin(), "--agent", AGENT, "--input-format", "stream-json", "--output-format", "stream-json",
           "--json-schema", "schema.json", "--disable-slash-commands", "--print-timeout", f"{timeout}s"]
    if model != DEFAULT:
        cmd += ["--model", model]
    if effort != DEFAULT:
        cmd += ["--effort", effort]
    message = json.dumps({"event": "user", "message": {"content": user.replace("\x00", "�")}}) + "\n"
    with tempfile.TemporaryDirectory(prefix="agy-cli-") as tmp:
        agent = Path(tmp, ".agents", "agents", AGENT, "agent.md")
        agent.parent.mkdir(parents=True)
        agent.write_text(AGENT_HEADER + system.replace("\x00", "�") + "\n\n" + ANSWER_RULE.read_text(encoding="utf-8"),
                         encoding="utf-8")
        Path(tmp, "schema.json").write_text(json.dumps(open_schema(schema)), encoding="utf-8")
        try:
            proc = subprocess.run(cmd, input=message, capture_output=True, text=True, encoding="utf-8", cwd=tmp, timeout=timeout + 60)
        except subprocess.TimeoutExpired as exc:
            raise CLIError(f"antigravity timed out after {timeout}s", "transient") from exc
        except OSError as exc:
            raise CLIError(f"antigravity could not be started: {exc}", "auth") from exc
    out, conversation, prompt_tokens = None, "", 0
    for line in proc.stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        conversation = event.get("conversation_id") or conversation
        usage = (event.get("step_update") or {}).get("usage") or {}
        prompt_tokens = prompt_tokens or (usage.get("input_tokens", 0) or 0) + (usage.get("cache_read_tokens", 0) or 0)  # the first turn
        if event.get("event") == "result":
            out = event.get("result") or {}
    if conversation:
        forget(conversation)
    if out is None:
        text = f"{proc.stderr or ''} {proc.stdout or ''}".strip()
        err = classify(text, who="antigravity")
        raise err if err.kind != "other" else CLIError(f"antigravity exited {proc.returncode} without a result: {text[-500:]}", "transient")
    if out.get("finished_reason") == "print_timeout":
        raise CLIError(f"antigravity timed out after {timeout}s", "transient")
    if out.get("status") != "SUCCESS":
        raise classify(str(out.get("error") or out.get("status")), who="antigravity")
    result = out.get("structured_output")
    if result is None:
        try:
            result = parse_json(out.get("response") or "")
        except PipelineError as exc:
            raise CLIError(f"antigravity: no structured answer: {exc}", "output") from exc
    if not isinstance(result, dict):
        raise CLIError(f"antigravity: the answer is not a JSON object: {str(result)[:200]}", "output")
    return result, {**out, "prompt_tokens": prompt_tokens}


class AntigravityClient:
    """The client for `--provider antigravity`: same interface as ClaudeCLIClient."""

    def __init__(self, model: str, effort: str) -> None:
        self.model, self.effort = model, effort
        self.overhead = 0  # tokens Antigravity adds to every prompt, measured by the preflight call

    def preflight(self) -> None:
        _, out = agy_json(self.model, *PING, effort=self.effort, timeout=300)
        self.overhead = out["prompt_tokens"]

    def complete_json(self, request: JsonRequest) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        result, out = agy_json(self.model, request.system, request.user, request.schema, effort=self.effort,
                               timeout=call_timeout(self.effort))
        usage = out.get("usage") or {}
        return result, {
            "input_tokens": usage.get("input_tokens", 0) or 0,
            "output_tokens": usage.get("output_tokens", 0) or 0,
            "cached_input_tokens": usage.get("cache_read_tokens", 0) or 0,
            "cache_creation_input_tokens": 0,
            "prompt_tokens": max(0, out["prompt_tokens"] - self.overhead),
            "cli": {k: out.get(k) for k in ("num_turns", "duration_seconds") if k in out},
        }
