"""Claude through the Claude Code CLI (`claude -p`), on the user's own Claude login: no API key.

Each request is one headless call with the request's own instructions as the system prompt, no tools,
no settings, and the answer schema enforced by `--json-schema`, so the model sees exactly what an API
call would send. Used for `--provider claude-code` (the default).
"""

from __future__ import annotations

import functools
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


@functools.lru_cache(maxsize=None)
def version(binary: str) -> Tuple[int, ...]:
    """A CLI's version number, from `--version`; () if it does not say."""
    try:
        text = subprocess.run([binary, "--version"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ()
    m = re.search(r"\d+(?:\.\d+)+", text or "")
    return tuple(int(n) for n in m.group().split(".")) if m else ()


def find_binary(binary: str, env: str, patterns) -> str:
    """The newest copy of a CLI, from the one on PATH and those in the usual places (`patterns`, under the home folder
    or absolute: installers, the desktop app, editor extensions); `env` overrides them. The newest, because an old copy
    can be refused the newer models (as Codex's are)."""
    if os.environ.get(env):
        return os.environ[env]
    found = [shutil.which(binary)] + [hit for pattern in patterns for hit in glob.glob(str(Path.home() / pattern))]
    found = list(dict.fromkeys(f for f in found if f and os.access(f, os.X_OK)))
    if found:
        return max(found, key=version)  # on a tie, the first: the one on PATH
    raise PipelineError(f"{binary} CLI not found: install it, or set {env} to its path")


def claude_bin() -> str:
    # the native installer puts it in ~/.local/bin, which is often not on PATH yet
    return find_binary("claude", "CLAUDE_BIN", [".local/bin/claude", ".claude/local/claude",
                                                ".vscode/extensions/anthropic.claude-code-*/resources/native-binary/claude",
                                                ".cursor/extensions/anthropic.claude-code-*/resources/native-binary/claude"])


DEFAULT = "default"  # as --effort (or a resolved model): send none, so the model's (or the CLI's) own default applies
EFFORTS = ("low", "medium", "high", "xhigh", "max")  # Claude's levels
# The preflight call of every provider: (system, user, schema).
PING = ("Answer with ok = true.", "Are you there?",
        {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"], "additionalProperties": False})


class CLIError(PipelineError):
    """A failed model call, with any provider, and what kind of failure it is, so the runner can respond to each kind:
    - usage_limit: the plan's usage (or rate) limit; stop calling, resume after `reset_at`
    - auth:        not logged in, or no credit; nothing will work until it is fixed
    - config:      the model or the effort level does not exist or cannot be used; the command has to change
    - transient:   the API was overloaded or erred, the network dropped, the CLI crashed or timed out; call again later
    - output:      the model's answer never matched the schema, or was cut off
    - refusal:     the model's safety filter declined the request (papers that quote harmful prompts, e.g. jailbreak
                   studies); asking again gives the same answer, so the runner records it as final
    - other:       anything else"""

    def __init__(self, message: str, kind: str, reset_at: Optional[float] = None) -> None:
        super().__init__(message)
        self.kind, self.reset_at = kind, reset_at


USAGE_LIMIT = re.compile(r"usage limit|hit your (?:usage )?limit|limit reached|limit will reset|out of extra usage|"
                         r"out of credits|spend cap|rate[ _-]?limit|\b429\b|too many requests|quota|resource_exhausted", re.I)
# A per-minute rate limit or a busy model, not the plan's limit: worth calling again shortly.
BUSY = re.compile(r"try again in [\d.]+ ?m?s\b|at capacity|capacity_exhausted|no capacity|high demand|high traffic", re.I)
REFUSAL = re.compile(r"can.t help with this|anthropic\.com/legal/aup|content_(?:filter|policy)|cyber_policy|bio_policy|"
                     r"violat\w+ (?:our|the) [\w ]*polic|flagged (?:as|for)", re.I)
CONFIG = re.compile(r"issue with the selected model|invalid model|model selection|model \S+ is not|model.*not (?:found|available|supported|recognized)|"
                    r"requires a newer version|reasoning[._ ]?effort|invalid .{0,12}effort|has no \S+ effort", re.I)
AUTH = re.compile(r"/login|not logged in|please log ?in|log ?in again|sign(?:ed)? ?in|authenticat|invalid api key|oauth|\b401\b|"
                  r"unauthori[sz]ed|refresh token|credit balance|permission|not have access|with your ChatGPT plan", re.I)
TRANSIENT = re.compile(r"overloaded|\b529\b|\b50[0234]\b|internal server error|server error|connection|econn|etimedout|"
                       r"socket|network|fetch failed|timed? ?out|temporarily|unavailable|disconnected|try again", re.I)
MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()


def parse_reset(text: str) -> Optional[float]:
    """When a usage limit resets, as a Unix time, from how each provider says it (local times): "...|1763050000",
    "resets 3pm", "try again at 3:30 PM", "try again at Dec 20th, 2026 3:30 PM", "resets in 4h32m"."""
    m = re.search(r"\|(\d{10})\b", text)
    if m:
        return float(m.group(1))
    now = datetime.now()
    m = re.search(r"(?:resets?|try again)(?: at)? (?:([a-z]{3}) (\d{1,2})\w{2}, (\d{4}) )?(\d{1,2})(?::(\d\d))? ?([ap]m)", text, re.I)
    if m:
        month, day, year, hour, minute, half = m.groups()
        clock = {"hour": int(hour) % 12 + (12 if half.lower() == "pm" else 0), "minute": int(minute or 0), "second": 0, "microsecond": 0}
        if month and month.lower() in MONTHS:
            return now.replace(year=int(year), month=MONTHS.index(month.lower()) + 1, day=int(day), **clock).timestamp()
        at = now.replace(**clock)
        return (at + timedelta(days=1) if at <= now else at).timestamp()
    m = re.search(r"(?:resets?|try again) (?:in|after) ((?:\d+(?:\.\d+)? ?[dhms]\w* ?)+)", text, re.I)
    if m:
        seconds = {"d": 86400, "h": 3600, "m": 60, "s": 1}
        return now.timestamp() + sum(float(n) * seconds[u.lower()] for n, u in re.findall(r"([\d.]+) ?([dhms])", m.group(1), re.I))
    return None


def classify(text: str, subtype: Optional[str] = None, who: str = "claude") -> CLIError:
    """The CLIError for a provider's error text; `who` names the provider in its message."""
    if subtype == "error_max_structured_output_retries":
        return CLIError(f"{who}: the answer never matched the schema ({subtype})", "output")
    if REFUSAL.search(text):
        return CLIError(f"{who}: the model declined this request: {' '.join(text.split())[:300]}", "refusal")
    if BUSY.search(text):
        return CLIError(f"{who}: {text[:300]}", "transient")
    if USAGE_LIMIT.search(text):
        return CLIError(f"{who}: usage limit: {text[:300]}", "usage_limit", parse_reset(text))
    if CONFIG.search(text):
        return CLIError(f"{who}: {' '.join(text.split())[:400]}", "config")
    if AUTH.search(text):
        return CLIError(f"{who}: login or model access: {text[:300]}", "auth")
    if TRANSIENT.search(text):
        return CLIError(f"{who}: {text[:300]}", "transient")
    return CLIError(f"{who}: {subtype or 'error'}: {text[:300]}", "other")


def check_claude_effort(effort: str) -> None:
    """`claude -p` only warns about an effort it does not know, and runs at its default instead."""
    if effort not in EFFORTS + (DEFAULT,):
        raise CLIError(f"claude: no effort level {effort!r} (available: {', '.join(EFFORTS)}, or {DEFAULT})", "config")


def call_timeout(effort: str) -> int:
    """Seconds one call may take: the high levels can think for a long time."""
    return 3600 if effort in ("high", "xhigh", "max", "ultra") else 1800


def strict_schema(schema: Any) -> Any:
    """The schema as the APIs' structured outputs take it (OpenAI's, and Anthropic's called directly): every property
    required, no others allowed. An answer that fits it also fits the original schema."""
    if isinstance(schema, list):
        return [strict_schema(v) for v in schema]
    if not isinstance(schema, dict):
        return schema
    out = {k: strict_schema(v) for k, v in schema.items()}
    if schema.get("type") == "object":
        out["required"] = list(out.get("properties", {}))
        out["additionalProperties"] = False
    return out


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
    if effort and effort != DEFAULT:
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


def prompt_size(out: Dict[str, Any]) -> int:
    """Tokens of the prompt as first sent. When an answer does not match the schema, the CLI calls the model again with
    the conversation so far, and `usage` sums these calls, while its `iterations` holds the last one alone."""
    def size(usage: Dict[str, Any]) -> int:
        return sum(usage.get(k, 0) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))

    usage = out.get("usage") or {}
    calls = (out.get("num_turns") or 2) - 1  # the last turn is the accepted answer's
    if calls < 2:
        return size(usage)
    last = [size(u) for u in (usage.get("iterations") or [])[-1:]]
    return (size(usage) - last[0]) // (calls - 1) if last else size(usage) // calls


class ClaudeCLIClient:
    """The client for `--provider claude-code`: same interface as ClaudeClient."""

    def __init__(self, model: str, effort: str) -> None:
        self.model, self.effort = model, effort

    def preflight(self) -> None:
        """One tiny call before a run, so a missing login or an unusable model or effort stops the run at once, before
        any work, instead of failing every call of every paper."""
        check_claude_effort(self.effort)
        claude_json(self.model, *PING, effort=self.effort, timeout=300)

    def complete_json(self, request: JsonRequest) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        result, out = claude_json(self.model, request.system, request.user, request.schema, effort=self.effort,
                                  timeout=call_timeout(self.effort))
        usage = out.get("usage") or {}
        return result, {
            "input_tokens": usage.get("input_tokens", 0) or 0,
            "output_tokens": usage.get("output_tokens", 0) or 0,
            "cached_input_tokens": usage.get("cache_read_input_tokens", 0) or 0,
            "cache_creation_input_tokens": usage.get("cache_creation_input_tokens", 0) or 0,
            "prompt_tokens": prompt_size(out),
            "cost_usd": out.get("total_cost_usd") or 0.0,
            # For diagnosing an odd answer afterwards (saved in <prefix>.usage.json; not summed).
            "cli": {k: out.get(k) for k in ("num_turns", "duration_ms", "stop_reason", "session_id") if k in out},
        }
