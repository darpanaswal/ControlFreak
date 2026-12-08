"""Claude through the Anthropic API (`--provider api`, Anthropic Python SDK, ANTHROPIC_API_KEY).

Same interface as claude_cli.ClaudeCLIClient: complete_json(JsonRequest) ->
(parsed JSON, usage). Uses structured outputs (output_config.format) so the
reply is guaranteed to match the request's JSON schema, adaptive thinking,
streaming (long inputs and outputs), and prompt caching of the system prompt +
paper text, which every judge call for the same paper shares.

Papers in this field often quote harmful prompts (jailbreak studies), so the
server-side refusal fallback is enabled by default where the model has one; pass
fallbacks=False to turn it off.

Failures are raised as claude_cli.CLIError with the same kinds as the CLI's, so
the runner stops, waits and resumes the same way with either provider.
"""

from __future__ import annotations

import json
from typing import Any, Dict, Tuple

from .claude_cli import CLIError
from .common import JsonRequest, PipelineError

DEFAULT_CLAUDE_MODEL = "claude-haiku-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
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
    """The CLIError kind of an API failure: a bad key or no credit stops the run (auth); overload, rate limits,
    server errors and dropped connections are called again later (transient)."""
    status = getattr(exc, "status_code", None)
    text = f"Claude API error: {exc}"
    if status in (401, 403) or "credit balance" in str(exc).lower():
        return CLIError(text, "auth")
    if status is None or status in (408, 409, 429) or status >= 500:
        return CLIError(text, "transient")
    return CLIError(text, "other")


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
    def __init__(self, model: str = DEFAULT_CLAUDE_MODEL, effort: str = "medium", max_tokens: int = 32000,
                 fallbacks: bool = True, client: Any = None) -> None:
        self.own_client = client is None
        self.client = client or _sdk().Anthropic()
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.fallbacks = fallbacks

    def preflight(self) -> None:
        """One tiny call before a run, so a bad key or an unusable model stops the run before any work."""
        if self.own_client and not (getattr(self.client, "api_key", None) or getattr(self.client, "auth_token", None)):
            raise CLIError("Claude API error: no API key (ANTHROPIC_API_KEY is not set)", "auth")
        try:
            self.client.messages.create(model=self.model, max_tokens=16, messages=[{"role": "user", "content": "Say ok."}])
        except _api_errors() as exc:
            raise classify_api_error(exc) from exc

    def request_body(self, request: JsonRequest) -> Dict[str, Any]:
        body: Dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            # Cached: a judge's system prompt holds the paper, shared by every judge call for that paper.
            "system": [{"type": "text", "text": request.system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": user_content(request.user)}],
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": self.effort, "format": {"type": "json_schema", "schema": request.schema}},
        }
        # Haiku has no server-side fallback: a fallback list is a 400 there.
        if self.fallbacks and not self.model.startswith("claude-haiku"):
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
