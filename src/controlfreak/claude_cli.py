"""Claude through the Claude Code CLI (`claude -p`), on the user's own Claude login: no API key.

Each request is one headless call with the request's own instructions as the system prompt, no tools,
no settings, and the answer schema enforced by `--json-schema`, so the model sees exactly what an API
call would send. Used for `--provider claude-code` (the default).
"""

from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from .common import PipelineError
from .common import JsonRequest


def find_binary(binary: str, env: str, patterns) -> str:
    """A CLI on PATH, or the newest copy bundled with an editor extension; `env` overrides both."""
    if os.environ.get(env):
        return os.environ[env]
    found = shutil.which(binary)
    if found:
        return found
    home = Path.home()
    for pattern in patterns:
        hits = sorted(glob.glob(str(home / pattern)))
        if hits:
            return hits[-1]  # newest extension version
    raise PipelineError(f"{binary} CLI not found: install it, or set {env} to its path")


def claude_bin() -> str:
    # the native installer puts it in ~/.local/bin, which is often not on PATH yet
    return find_binary("claude", "CLAUDE_BIN", [".local/bin/claude", ".claude/local/claude",
                                                ".vscode/extensions/anthropic.claude-code-*/resources/native-binary/claude",
                                                ".cursor/extensions/anthropic.claude-code-*/resources/native-binary/claude"])


class CLIError(PipelineError):
    """A failed `claude -p` call, with what kind of failure it is, so the runner can respond to each kind:
    - usage_limit: the Claude plan's usage (or rate) limit; stop calling, resume after `reset_at`
    - auth:        not logged in, or the login cannot use this model; nothing will work until it is fixed
    - transient:   the API was overloaded or erred, the network dropped, the CLI crashed or timed out; call again later
    - output:      the model's answer never matched the schema, or was cut off
    - refusal:     the model's safety filter declined the request (papers that quote harmful prompts, e.g. jailbreak
                   studies); asking again gives the same answer, so the runner records it as final
    - other:       anything else"""

    def __init__(self, message: str, kind: str, reset_at: Optional[float] = None) -> None:
        super().__init__(message)
        self.kind, self.reset_at = kind, reset_at


USAGE_LIMIT = re.compile(r"usage limit|hit your (?:usage )?limit|limit reached|limit will reset|out of extra usage|"
                         r"rate[ _-]?limit|\b429\b|too many requests|quota", re.I)
REFUSAL = re.compile(r"can.t help with this|anthropic\.com/legal/aup", re.I)
AUTH = re.compile(r"/login|not logged in|please log ?in|authenticat|invalid api key|oauth|\b401\b|unauthori[sz]ed|"
                  r"credit balance|permission|not have access|model.*not (?:found|available)|invalid model", re.I)
TRANSIENT = re.compile(r"overloaded|\b529\b|\b50[0234]\b|internal server error|server error|connection|econn|etimedout|"
                       r"socket|network|fetch failed|timed? ?out|temporarily|unavailable|try again", re.I)


def parse_reset(text: str) -> Optional[float]:
    """When a usage limit resets, as a Unix time: "...|1763050000" or "resets 3pm" / "resets at 3:30 PM" (local)."""
    m = re.search(r"\|(\d{10})\b", text)
    if m:
        return float(m.group(1))
    m = re.search(r"resets?(?: at)? (\d{1,2})(?::(\d\d))? ?([ap]m)", text, re.I)
    if m:
        hour = int(m.group(1)) % 12 + (12 if m.group(3).lower() == "pm" else 0)
        now = datetime.now()
        at = now.replace(hour=hour, minute=int(m.group(2) or 0), second=0, microsecond=0)
        if at <= now:
            at += timedelta(days=1)
        return at.timestamp()
    return None


def classify(text: str, subtype: Optional[str] = None) -> CLIError:
    if subtype == "error_max_structured_output_retries":
        return CLIError(f"claude: the answer never matched the schema ({subtype})", "output")
    if REFUSAL.search(text):
        return CLIError(f"claude: the model declined this request: {' '.join(text.split())[:300]}", "refusal")
    if USAGE_LIMIT.search(text):
        return CLIError(f"claude: usage limit: {text[:300]}", "usage_limit", parse_reset(text))
    if AUTH.search(text):
        return CLIError(f"claude: login or model access: {text[:300]}", "auth")
    if TRANSIENT.search(text):
        return CLIError(f"claude: {text[:300]}", "transient")
    return CLIError(f"claude: {subtype or 'error'}: {text[:300]}", "other")


def open_schema(schema: Any) -> Any:
    """The schema with extra keys allowed in every object. The CLI checks an answer against the schema itself and, for
    any slip, makes the model write the whole answer again, a few times at most: an extra field the model added
    (2026-11-22: `method_findings_note` on 2 of 35 claims) failed a paper's extraction. The pipeline keeps only the
    fields it knows and records the others as warnings (stages.known_fields)."""
    if isinstance(schema, dict):
        out = {k: open_schema(v) for k, v in schema.items()}
        if out.get("type") == "object":
            out["additionalProperties"] = True
        return out
    if isinstance(schema, list):
        return [open_schema(v) for v in schema]
    return schema


def claude_json(model: str, system: str, user: str, schema: Dict[str, Any], effort: Optional[str] = None,
                timeout: int = 1800) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """One structured call. Returns (result, the CLI's JSON output: usage, total_cost_usd, duration_ms)."""
    # The system prompt goes through a file: a judge's holds the whole paper, longer than one command-line argument
    # may be on Linux (128 KB), and the user message goes through stdin.
    cmd = [claude_bin(), "-p", "--model", model, "--output-format", "json", "--json-schema", json.dumps(open_schema(schema)),
           "--system-prompt-file", "system_prompt.txt", "--tools", "", "--no-session-persistence", "--strict-mcp-config",
           "--setting-sources", ""]
    if effort:
        cmd += ["--effort", effort]
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_CHILD_SESSION",
                                                            "CLAUDE_EFFORT")}  # a fresh session, also when run from Claude Code
    with tempfile.TemporaryDirectory(prefix="claude-cli-") as tmp:
        Path(tmp, "system_prompt.txt").write_text(system.replace("\x00", "\ufffd"), encoding="utf-8")
        try:
            proc = subprocess.run(cmd, input=user, capture_output=True, text=True, cwd=tmp, timeout=timeout, env=env)
        except subprocess.TimeoutExpired as exc:
            raise CLIError(f"claude timed out after {timeout}s", "transient") from exc
        except OSError as exc:
            raise CLIError(f"claude could not be started: {exc}", "auth") from exc
    try:
        out = json.loads(proc.stdout)
    except json.JSONDecodeError:
        text = (proc.stderr or "") + " " + (proc.stdout or "")
        err = classify(text)
        if err.kind == "other":  # the CLI died without its JSON result: treat it as a crash
            err = CLIError(f"claude exited {proc.returncode} without a result: {text.strip()[-500:]}", "transient")
        raise err
    if out.get("stop_reason") == "refusal":
        raise CLIError(f"claude: the model declined this request: {' '.join(str(out.get('result')).split())[:300]}", "refusal")
    if out.get("is_error") or out.get("subtype") != "success":
        raise classify(f"{out.get('result')} {out.get('api_error_status') or ''}", out.get("subtype"))
    result = out.get("structured_output")
    if result is None:
        try:
            result = parse_json(out.get("result", ""))
        except PipelineError as exc:
            raise CLIError(f"claude: no structured answer (stop reason {out.get('stop_reason')}): {exc}", "output") from exc
    if not isinstance(result, dict):
        raise CLIError(f"claude: the answer is not a JSON object: {str(result)[:200]}", "output")
    return result, out


def parse_json(text: str) -> Dict[str, Any]:
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`").split("\n", 1)[-1]
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                pass
    raise PipelineError(f"response is not JSON: {text[:300]}")


class ClaudeCLIClient:
    """The risk pipeline's client for `--provider claude-cli`: same interface as ClaudeClient."""

    def __init__(self, model: str, effort: str) -> None:
        self.model, self.effort = model, effort

    def preflight(self) -> None:
        """One tiny call before a run, so a missing login or an unusable model stops the run at once, before any
        work, instead of failing every call of every paper."""
        schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"], "additionalProperties": False}
        claude_json(self.model, "Answer with ok = true.", "Are you there?", schema, effort="low", timeout=300)

    def complete_json(self, request: JsonRequest) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        result, out = claude_json(self.model, request.system, request.user, request.schema, effort=self.effort)
        usage = out.get("usage") or {}
        return result, {
            "input_tokens": usage.get("input_tokens", 0) or 0,
            "output_tokens": usage.get("output_tokens", 0) or 0,
            "cached_input_tokens": usage.get("cache_read_input_tokens", 0) or 0,
            "cache_creation_input_tokens": usage.get("cache_creation_input_tokens", 0) or 0,
            "cost_usd": out.get("total_cost_usd") or 0.0,
            # For diagnosing an odd answer afterwards (saved in <prefix>.usage.json; not summed).
            "cli": {k: out.get(k) for k in ("num_turns", "duration_ms", "stop_reason", "session_id") if k in out},
        }
