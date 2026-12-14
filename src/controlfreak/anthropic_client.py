"""Claude through the Anthropic API (`--provider api`, Anthropic Python SDK, ANTHROPIC_API_KEY).

Same interface as claude_cli.ClaudeCLIClient: complete_json(JsonRequest) ->
(parsed JSON, usage). Uses structured outputs (output_config.format) so the
reply is guaranteed to match the request's JSON schema, adaptive thinking where
the model has it, streaming (long inputs and outputs), and prompt caching of the
system prompt + paper text, which every judge call for the same paper shares.
What a model accepts (adaptive thinking, effort levels, output length) is asked
from the Models API before the run.

Papers in this field often quote harmful prompts (jailbreak studies), so the
server-side refusal fallback is enabled by default where the model has one; pass
fallbacks=False to turn it off.

Failures are raised as claude_cli.CLIError with the same kinds as the CLI's, so
the runner stops, waits and resumes the same way with either provider.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, Optional, Tuple

from .claude_cli import DEFAULT, EFFORTS, PING, CLIError, strict_schema
from .common import JsonRequest, PipelineError

DEFAULT_CLAUDE_MODEL = "claude-haiku-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models with a server-side refusal fallback; on the others (e.g. Haiku) the parameter is a 400.
HAS_FALLBACK = re.compile(r"claude-(?:fable-5|mythos-5|opus-5|sonnet-5-5)")
# Max output tokens per call, thinking included (a high effort level thinks longer), when --max-tokens is not given.
MAX_TOKENS = {"high": 64000, "xhigh": 128000, "max": 128000}
MAX_TOKENS_OTHERWISE = 32000
# The stages end the paper block with this marker; everything before it is identical
# across a paper's judge calls and is cached.
PAPER_END_MARKER = "\n>>>\n\n"


def _sdk():
    try:
        import anthropic  # noqa: PLC0415 - optional dependency
    except ImportError as exc:
        raise PipelineError('--provider api needs the Anthropic SDK: pip install anthropic') from exc
    return anthropic


def _api_errors() -> tuple:
    """SDK error classes to convert into CLIError (empty if the SDK is absent, e.g. with a test double)."""
    try:
        import anthropic  # noqa: PLC0415
    except ImportError:
        return ()
    return (anthropic.APIStatusError, anthropic.APIConnectionError)


def classify_api_error(exc: Exception) -> CLIError:
    """The CLIError kind of an API failure: a bad key or no credit (auth) and a model or effort level that does not
    exist (config) stop the run; overload, rate limits, server errors and dropped connections are called again later
    (transient)."""
    status = getattr(exc, "status_code", None)
    text = f"Claude API error: {exc}"
    if status in (401, 403) or "credit balance" in str(exc).lower():
        return CLIError(text, "auth")
    if status is None or status in (408, 409, 429) or status >= 500:
        return CLIError(text, "transient")
    if status == 404 or re.search(r"\beffort\b|thinking", str(exc)):
        return CLIError(text, "config")
    return CLIError(text, "other")


def _supported(capabilities: Any, *path: str) -> bool:
    """A leaf of the Models API's capability tree; what the tree does not say is left for the API to accept or reject."""
    for key in path:
        capabilities = (capabilities or {}).get(key)
        if capabilities is None:
            return True
    return bool(capabilities.get("supported", True))


def user_content(text: str) -> list:
    """Split the user message into a cached paper block and a per-call tail."""
    cut = text.find(PAPER_END_MARKER)
    if cut < 0:
        return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]
    head, tail = text[: cut + len(PAPER_END_MARKER)], text[cut + len(PAPER_END_MARKER):]
    blocks = [{"type": "text", "text": head, "cache_control": {"type": "ephemeral"}}]
    if tail.strip():
        blocks.append({"type": "text", "text": tail})
    return blocks


class ClaudeClient:
    def __init__(self, model: str = DEFAULT_CLAUDE_MODEL, effort: str = "medium", max_tokens: Optional[int] = None,
                 fallbacks: bool = True, client: Any = None) -> None:
        self.own_client = client is None
        self.client = client or _sdk().Anthropic()
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.fallbacks = fallbacks
        self.adaptive_thinking = True
        self.model_max_tokens: Optional[int] = None  # the model's own limit, once known

    def preflight(self) -> None:
        """One tiny call before a run, so a bad key or an unusable model stops the run before any work."""
        if self.own_client and not (getattr(self.client, "api_key", None) or getattr(self.client, "auth_token", None)):
            raise CLIError("Claude API error: no API key (ANTHROPIC_API_KEY is not set)", "auth")
        if hasattr(self.client, "models"):
            try:
                self.check_capabilities(self.client.models.retrieve(self.model))
            except _api_errors() as exc:
                error = classify_api_error(exc)
                if error.kind in ("auth", "config"):
                    raise error from exc
        system, user, schema = PING
        self.complete_json(JsonRequest("preflight", system, user, schema, "ping"))

    def check_capabilities(self, info: Any) -> None:
        """Fit the requests to what the model accepts (a Models API entry), and reject an effort level it lacks."""
        caps = getattr(info, "capabilities", None) or {}
        caps = caps.to_dict() if hasattr(caps, "to_dict") else caps  # the SDK's typed object, or a plain dict
        self.model_max_tokens = getattr(info, "max_tokens", None)
        self.adaptive_thinking = _supported(caps, "thinking", "types", "adaptive")
        if not _supported(caps, "structured_outputs"):
            raise CLIError(f"{self.model} has no structured outputs, which every call needs", "config")
        if self.effort != DEFAULT:
            levels = [e for e in EFFORTS if _supported(caps, "effort", e)] if _supported(caps, "effort") else []
            if self.effort not in levels:
                raise CLIError(f"{self.model} has no effort level {self.effort!r} (available: {', '.join(levels) or 'none'})", "config")

    def output_limit(self) -> int:
        limit = self.max_tokens or MAX_TOKENS.get(self.effort, MAX_TOKENS_OTHERWISE)
        return min(limit, self.model_max_tokens or limit)

    def request_body(self, request: JsonRequest) -> Dict[str, Any]:
        body: Dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.output_limit(),
            # Cached: a judge's system prompt holds the paper, shared by every judge call for that paper.
            "system": [{"type": "text", "text": request.system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": user_content(request.user)}],
            "output_config": {"format": {"type": "json_schema", "schema": strict_schema(request.schema)}},
        }
        if self.adaptive_thinking:
            body["thinking"] = {"type": "adaptive"}
        if self.effort != DEFAULT:
            body["output_config"]["effort"] = self.effort
        if self.fallbacks and HAS_FALLBACK.match(self.model):
            body["betas"] = [FALLBACK_BETA]
            body["fallbacks"] = "default"
        return body

    def complete_json(self, request: JsonRequest) -> Tuple[Dict[str, Any], Dict[str, int]]:
        body = self.request_body(request)
        api = self.client.beta.messages if "betas" in body else self.client.messages
        try:
            with api.stream(**body) as stream:
                message = stream.get_final_message()
        except _api_errors() as exc:
            raise classify_api_error(exc) from exc
        usage = message.usage
        usage_out = {
            "input_tokens": getattr(usage, "input_tokens", 0) or 0,
            "output_tokens": getattr(usage, "output_tokens", 0) or 0,
            "cached_input_tokens": getattr(usage, "cache_read_input_tokens", 0) or 0,
            "cache_creation_input_tokens": getattr(usage, "cache_creation_input_tokens", 0) or 0,
        }
        if message.stop_reason == "refusal":
            details = getattr(message, "stop_details", None)
            raise CLIError(f"Claude declined the request (refusal, category {getattr(details, 'category', None)})", "refusal")
        if message.stop_reason == "max_tokens":
            raise CLIError("hit max_tokens before the JSON was complete; raise --max-tokens", "output")
        text = "".join(block.text for block in message.content if getattr(block, "type", "") == "text")
        try:
            return json.loads(text), usage_out
        except json.JSONDecodeError as exc:
            raise CLIError(f"Claude returned invalid JSON: {exc}: {text[:200]!r}", "output") from exc
