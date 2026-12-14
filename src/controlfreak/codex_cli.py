"""OpenAI models through the Codex CLI (`codex exec`), on the user's own Codex login (`--provider codex`).

Each request is one headless call in an empty temporary folder: the request's own instructions replace Codex's
(`model_instructions_file`), the answer schema is enforced (`--output-schema`), the sandbox is read-only, the user's
Codex settings, rules and plugins are not loaded, the tools that can be switched off are, and nothing is saved in the
user's Codex history (`--ephemeral`). Same interface and failure kinds as claude_cli.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

from .claude_cli import DEFAULT, PING, CLIError, call_timeout, classify, find_binary, parse_json, strict_schema, version
from .common import JsonRequest, PipelineError

# Codex features a request has no use for; each adds tools or text to the prompt. Set with `-c`, which ignores a name
# that a Codex version does not know.
FEATURES_OFF = ("shell_tool", "multi_agent", "apps", "plugins", "goals", "image_generation", "view_image")
SETTINGS = ('web_search="disabled"', "project_doc_max_bytes=0", "include_permissions_instructions=false",
            "include_apps_instructions=false", "include_environment_context=false")
# Set by Codex in the shells it starts; a call made from one must be a session of its own.
SESSION_ENV = ("CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_TOOL_CALL_ID", "CODEX_CI", "CODEX_SANDBOX", "CODEX_SANDBOX_NETWORK_DISABLED")


def codex_bin() -> str:
    return find_binary("codex", "CODEX_BIN", [".local/bin/codex", ".vscode/extensions/openai.chatgpt-*/bin/*/codex",
                                              ".cursor/extensions/openai.chatgpt-*/bin/*/codex",
                                              "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"])


def default_model() -> str:
    """The model the user's Codex is set to (`model` in its config.toml), else DEFAULT: the CLI's own choice."""
    path = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml"
    try:
        top = re.split(r"^\s*\[", path.read_text(encoding="utf-8"), maxsplit=1, flags=re.M)[0]
    except OSError:
        return DEFAULT
    m = re.search(r"""^\s*model\s*=\s*["']([^"']+)["']""", top, re.M)
    return m.group(1) if m else DEFAULT


def error_text(event: Dict[str, Any]) -> str:
    """The message of an `error` or `turn.failed` event; an API error arrives as JSON inside it."""
    text = str(event.get("message") or (event.get("error") or {}).get("message") or "")
    try:
        inner = json.loads(text)
        return str(inner["error"]["message"])
    except (ValueError, KeyError, TypeError):
        return text


def codex_json(model: str, system: str, user: str, schema: Dict[str, Any], effort: str = DEFAULT,
               timeout: int = 1800) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """One structured call. Returns (result, the turn's token usage). Codex exits with status 0 even when the turn
    failed, so the outcome is read from its events."""
    env = {k: v for k, v in os.environ.items() if k not in SESSION_ENV}
    with tempfile.TemporaryDirectory(prefix="codex-cli-") as tmp:
        instructions, schema_file = Path(tmp, "instructions.md"), Path(tmp, "schema.json")
        instructions.write_text(system.replace("\x00", "�"), encoding="utf-8")
        schema_file.write_text(json.dumps(strict_schema(schema)), encoding="utf-8")
        work = Path(tmp, "empty")
        work.mkdir()
        cmd = [codex_bin(), "exec", "--json", "--ephemeral", "--ignore-user-config", "--ignore-rules", "--skip-git-repo-check",
               "--sandbox", "read-only", "--output-schema", str(schema_file)]
        settings: List[str] = [f"model_instructions_file={json.dumps(str(instructions))}", *SETTINGS,
                               *(f"features.{name}=false" for name in FEATURES_OFF)]
        if model != DEFAULT:
            cmd += ["--model", model]
        if effort != DEFAULT:
            settings.append(f"model_reasoning_effort={json.dumps(effort)}")
        for setting in settings:
            cmd += ["-c", setting]
        try:
            proc = subprocess.run(cmd + ["-"], input=user, capture_output=True, text=True, encoding="utf-8", cwd=work,
                                  timeout=timeout, env=env)
        except subprocess.TimeoutExpired as exc:
            raise CLIError(f"codex timed out after {timeout}s", "transient") from exc
        except OSError as exc:
            raise CLIError(f"codex could not be started: {exc}", "auth") from exc
    answer, usage, errors = None, None, []
    for line in proc.stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind, item = event.get("type"), event.get("item") or {}
        if kind == "item.completed" and item.get("type") == "agent_message":
            answer = item.get("text")
        elif kind == "turn.completed":
            usage = event.get("usage") or {}
        elif kind in ("turn.failed", "error"):
            text = error_text(event)
            if text and text not in errors:
                errors.append(text)
    if usage is None:  # the turn did not complete
        if errors:
            err = classify(" ".join(errors), who="codex")
            if err.kind == "config":
                number = ".".join(str(n) for n in version(cmd[0]))
                raise CLIError(f"{err} (asked through {cmd[0]}, version {number}; a newer model can need a newer Codex: update it, "
                               "or set CODEX_BIN to another copy)", "config")
            raise err
        text = f"{proc.stderr or ''} {proc.stdout or ''}".strip()
        err = classify(text, who="codex")
        raise err if err.kind != "other" else CLIError(f"codex exited {proc.returncode} without a result: {text[-500:]}", "transient")
    try:
        result = parse_json(answer or "")
    except PipelineError as exc:
        raise CLIError(f"codex: no structured answer: {exc}", "output") from exc
    if not isinstance(result, dict):
        raise CLIError(f"codex: the answer is not a JSON object: {str(result)[:200]}", "output")
    return result, usage


class CodexClient:
    """The client for `--provider codex`: same interface as ClaudeCLIClient."""

    def __init__(self, model: str, effort: str) -> None:
        self.model, self.effort = model, effort
        self.overhead = 0  # tokens Codex adds to every prompt, measured by the preflight call

    def preflight(self) -> None:
        _, usage = codex_json(self.model, *PING, effort=self.effort, timeout=300)
        self.overhead = usage.get("input_tokens", 0) or 0

    def complete_json(self, request: JsonRequest) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        result, usage = codex_json(self.model, request.system, request.user, request.schema, effort=self.effort,
                                   timeout=call_timeout(self.effort))
        prompt, cached = usage.get("input_tokens", 0) or 0, usage.get("cached_input_tokens", 0) or 0  # cached is part of input
        return result, {
            "input_tokens": max(0, prompt - cached),
            "output_tokens": usage.get("output_tokens", 0) or 0,
            "cached_input_tokens": cached,
            "cache_creation_input_tokens": 0,
            "prompt_tokens": max(0, prompt - self.overhead),
        }
