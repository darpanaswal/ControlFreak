"""Run batches of JSON-schema LLM requests, through one of four providers (PROVIDERS):

- claude-code: the default. Each request is one headless Claude Code call (`claude -p`, claude_cli) on the user's own
               Claude Code login (a Claude subscription, or whatever Claude Code is logged in with). No API key needed.
- codex:       OpenAI models, one headless Codex call per request (`codex exec`, codex_cli) on the user's Codex login.
- antigravity: one headless Antigravity call per request (`agy`, antigravity_cli) on the user's Antigravity login.
- api:         Claude via the Anthropic API (anthropic_client), with ANTHROPIC_API_KEY.

Any model of the provider can be used at any of its effort levels; the defaults are in PROVIDERS and DEFAULT_EFFORT. All
providers make several calls in parallel, and fail, stop and resume the same way (claude_cli.CLIError kinds).

Every request and parsed response is kept next to the run, so each LLM step
can be audited or replaced by a human-annotated answer.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .claude_cli import DEFAULT, CLIError
from .common import PipelineError, log, write_json
from .common import JsonRequest
from .common import parse_and_validate, validate


@dataclass(frozen=True)
class Provider:
    service: str  # what its messages call it
    check: str  # what to check when it cannot be used
    default_model: Callable[[], str]  # the model when --model is not given


def _codex_model() -> str:
    from .codex_cli import default_model  # noqa: PLC0415

    return default_model()


def _antigravity_model() -> str:
    from .antigravity_cli import default_model  # noqa: PLC0415

    return default_model()


DEFAULT_MODEL, DEFAULT_EFFORT = "claude-haiku-5-5", "medium"  # Claude's default model; every provider's default effort
PROVIDERS = {
    "claude-code": Provider("Claude", "`claude` is logged in (run `claude` once) and can use the model", lambda: DEFAULT_MODEL),
    "codex": Provider("Codex", "`codex` is installed and logged in (`codex login`) and can use the model", _codex_model),
    "antigravity": Provider("Antigravity", "`agy` is installed and logged in (run `agy` once) and can use the model", _antigravity_model),
    "api": Provider("Claude", "ANTHROPIC_API_KEY is set to a key with credit that can use the model", lambda: DEFAULT_MODEL),
}


class CallsStopped(PipelineError):
    """The run stopped before all calls were made: the provider's usage limit was reached (usage_limit), the login
    cannot be used (auth), or there is no such model or effort level (config). Every finished call is saved; running
    the same command again (for config, with another model or effort) continues where it stopped."""

    def __init__(self, reason: str, kind: str, pending: int, reset_at: Optional[float] = None, provider: str = "claude-code"):
        self.kind, self.pending, self.reset_at = kind, pending, reset_at
        service, check = PROVIDERS[provider].service, PROVIDERS[provider].check
        when = f" (it resets around {time.strftime('%Y-%m-%d %H:%M', time.localtime(reset_at))})" if reset_at else ""
        if kind == "usage_limit":
            hint = (f"The {service} usage limit was reached{when}. {pending} call(s) not made yet. Every finished call is saved: "
                    "run the same command again after the reset to continue (add --wait-on-limit to wait automatically).")
        elif kind == "config":
            hint = (f"{service} cannot run this model at this effort level: {reason}. Choose another --model or --effort "
                    f"(--effort {DEFAULT} sends none, for a model without effort levels). {pending} call(s) not made yet.")
        else:
            hint = f"{service} cannot be used: {reason}. Check {check}, then run the same command again. {pending} call(s) not made yet."
        super().__init__(hint)


# Waits before calling again after a transient failure (overload, server error, network, crash, timeout). The CLI has
# already retried quickly inside the call; these longer waits ride out an outage. After the last, the call has failed.
TRANSIENT_WAITS = (30, 120, 600)
# Failures (CLIError kinds) that every further call would hit too, so the run stops.
STOPPING = ("usage_limit", "auth", "config")


def cache_group(task: "LLMTask") -> str:
    """Requests that share a long prompt prefix: a paper's judge calls (the paper is in their system prompt)."""
    return task.custom_id.split(":judge:")[0] if ":judge:" in task.custom_id else task.custom_id


@dataclass
class LLMTask:
    custom_id: str
    request: JsonRequest
    prefix: Path  # <prefix>.request.json / <prefix>.response.json

    @property
    def request_path(self) -> Path:
        return self.prefix.with_name(self.prefix.name + ".request.json")

    @property
    def response_path(self) -> Path:
        return self.prefix.with_name(self.prefix.name + ".response.json")


@dataclass
class RunnerConfig:
    provider: str = "claude-code"
    model: Optional[str] = None  # the provider's default when None
    effort: Optional[str] = None  # DEFAULT_EFFORT when None; claude_cli.DEFAULT sends no effort
    fallbacks: bool = True
    max_tokens: Optional[int] = None  # api only; by effort when None (anthropic_client)
    workers: int = 8
    save_requests: bool = True
    wait_on_limit: bool = False  # at the usage limit, wait for the reset and continue instead of stopping

    def __post_init__(self) -> None:
        if self.provider == "antigravity" and self.model:  # `agy models` lists <model>-<effort> names
            from .antigravity_cli import split_model  # noqa: PLC0415

            model, effort = split_model(self.model)
            if effort and self.effort in (None, effort):
                self.model, self.effort = model, effort

    @property
    def label(self) -> str:
        return f"{self.provider}:{self.resolved_model}"

    @property
    def resolved_model(self) -> str:
        if self.model is None:  # looked up once: it can take a call to the CLI
            self.model = PROVIDERS[self.provider].default_model()
        return self.model

    @property
    def spec(self) -> Dict[str, str]:
        """What answers the calls, as recorded next to a paper's results."""
        return {"provider": self.provider, "model": self.resolved_model, "effort": self.resolved_effort}

    @property
    def resolved_effort(self) -> str:
        return self.effort or DEFAULT_EFFORT


class LLMRunner:
    def __init__(self, config: RunnerConfig) -> None:
        self.config = config
        self._client = None
        self.usage = {"input_tokens": 0, "output_tokens": 0, "cached_input_tokens": 0, "cache_creation_input_tokens": 0,
                      "calls": 0, "cost_usd": 0.0, "max_prompt_tokens": 0}
        self.task_usage: Dict[str, Dict[str, Any]] = {}  # custom_id -> usage of the call made in this process

    @property
    def client(self):
        if self._client is None:
            cfg = self.config
            if cfg.provider == "api":
                from .anthropic_client import ClaudeClient  # noqa: PLC0415

                self._client = ClaudeClient(model=cfg.resolved_model, effort=cfg.resolved_effort,
                                            max_tokens=cfg.max_tokens, fallbacks=cfg.fallbacks)
            elif cfg.provider == "claude-code":
                from .claude_cli import ClaudeCLIClient  # noqa: PLC0415

                self._client = ClaudeCLIClient(model=cfg.resolved_model, effort=cfg.resolved_effort)
            elif cfg.provider == "codex":
                from .codex_cli import CodexClient  # noqa: PLC0415

                self._client = CodexClient(model=cfg.resolved_model, effort=cfg.resolved_effort)
            elif cfg.provider == "antigravity":
                from .antigravity_cli import AntigravityClient  # noqa: PLC0415

                self._client = AntigravityClient(model=cfg.resolved_model, effort=cfg.resolved_effort)
            else:
                raise PipelineError(f"provider {cfg.provider!r} has no client")
        return self._client

    def run(self, tasks: List[LLMTask]) -> Dict[str, Tuple[Optional[Dict[str, Any]], Optional[str]]]:
        """Returns {custom_id: (result, error)}. Results already on disk are reused. Raises CallsStopped at the usage
        limit (unless wait_on_limit) or when the login or model cannot be used: never a partial result."""
        results: Dict[str, Tuple[Optional[Dict[str, Any]], Optional[str]]] = {}
        todo: List[LLMTask] = []
        for task in tasks:
            if self.config.save_requests:
                write_request(task)
            refused = read_refusal(task, self.config.label)
            if refused is not None:  # final: this model declined this request before, and would again
                results[task.custom_id] = (None, refused)
                continue
            cached = read_response(task)
            if cached is not None and cached[0] is None:
                # A saved answer that no longer fits the request's schema (the schema changed): set it aside and call again.
                task.response_path.rename(task.response_path.with_suffix(".stale.json"))
                log(f"llm: {task.custom_id}: saved answer does not fit the current schema; set aside, calling again")
                cached = None
            if cached is not None:
                results[task.custom_id] = cached
            else:
                todo.append(task)
        if not todo:
            return results
        while todo:
            stopped = self._run_calls(todo, results)
            todo = [t for t in todo if t.custom_id not in results]
            if stopped is None:
                break
            if stopped.kind == "usage_limit" and self.config.wait_on_limit:
                until = stopped.reset_at or time.time() + 1800
                log(f"llm: usage limit reached; waiting until {time.strftime('%H:%M', time.localtime(until))} "
                    f"to continue ({len(todo)} call(s) left)")
                time.sleep(max(60.0, until - time.time() + 60))
                continue
            raise CallsStopped(str(stopped), stopped.kind, len(todo), stopped.reset_at, self.config.provider)
        return results

    def _run_calls(self, todo: List[LLMTask], results: Dict[str, Tuple[Optional[Dict[str, Any]], Optional[str]]]):
        """Make the calls; returns the CLIError that stopped them (STOPPING), or None."""
        log(f"llm: {len(todo)} request(s) to {self.config.label} (effort {self.config.resolved_effort})")
        stop = threading.Event()
        stopped: List[Any] = []

        def call(task: LLMTask):
            for attempt in range(len(TRANSIENT_WAITS) + 1):
                if stop.is_set():
                    return task, None, None, {}, False
                try:
                    result, usage = self.client.complete_json(task.request)
                    return task, result, None, usage, True
                except CLIError as exc:
                    if exc.kind in STOPPING:
                        stop.set()
                        stopped.append(exc)
                        return task, None, None, {}, False
                    if exc.kind == "transient" and attempt < len(TRANSIENT_WAITS):
                        log(f"llm: {task.custom_id}: {exc}; calling again in {TRANSIENT_WAITS[attempt]}s")
                        stop.wait(TRANSIENT_WAITS[attempt])
                        continue
                    return task, None, f"{exc.kind}: {exc}", {}, True
                except PipelineError as exc:
                    return task, None, str(exc), {}, True
                except Exception as exc:  # noqa: BLE001 - a bug in one call must not take the run down
                    return task, None, f"internal error: {exc!r}", {}, True
            return task, None, "failed", {}, True

        def record(task, result, error, usage, done):
            if not done:  # stopped before or while calling: nothing to store, the call is made on the next run
                return
            self._store(task, result, error)
            results[task.custom_id] = (result, error)
            self.usage["calls"] += 1
            for key in ("input_tokens", "output_tokens", "cached_input_tokens", "cache_creation_input_tokens", "cost_usd"):
                self.usage[key] += usage.get(key, 0)
            if usage:
                # The whole prompt, however it was billed (fresh, written to the cache, or read from it). A client whose
                # CLI adds its own text to the prompt reports the size without it.
                usage = {**usage, "prompt_tokens": usage.get("prompt_tokens") or sum(
                             usage.get(k, 0) or 0 for k in ("input_tokens", "cached_input_tokens", "cache_creation_input_tokens")),
                         "prompt_chars": len(task.request.system) + len(task.request.user)}
                self.task_usage[task.custom_id] = usage
                self.usage["max_prompt_tokens"] = max(self.usage["max_prompt_tokens"], usage["prompt_tokens"])
                write_json(task.prefix.with_name(task.prefix.name + ".usage.json"), usage)

        # Requests of one cache group (a paper's judge calls share the paper in their system prompt) go one first, so it
        # writes the prompt cache; the moment it returns, the group's other requests go to the front of the queue and
        # read the cache while it is fresh. Groups start in order, so at any time only a few papers are in flight.
        groups: Dict[str, List[LLMTask]] = {}
        for task in todo:
            groups.setdefault(cache_group(task), []).append(task)
        firsts = deque(tasks[0] for tasks in groups.values())
        waiting = {cache_group(tasks[0]): tasks[1:] for tasks in groups.values() if len(tasks) > 1}
        hot: deque = deque()
        lock = threading.Condition()
        running = [0]

        def next_task() -> Optional[LLMTask]:
            with lock:
                while True:
                    if stop.is_set():
                        return None
                    if hot:
                        task = hot.popleft()
                    elif firsts:
                        task = firsts.popleft()
                    elif running[0]:
                        lock.wait(timeout=1.0)   # a first call still running may release its group
                        continue
                    else:
                        return None
                    running[0] += 1
                    return task

        def worker() -> None:
            while True:
                task = next_task()
                if task is None:
                    return
                outcome = call(task)
                with lock:
                    record(*outcome)
                    hot.extend(waiting.pop(cache_group(task), []))
                    running[0] -= 1
                    lock.notify_all()

        threads = [threading.Thread(target=worker, daemon=True) for _ in range(max(1, self.config.workers))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return stopped[0] if stopped else None

    def preflight(self) -> None:
        """Check the provider can be called at all (login, model, effort) before any work. Raises CallsStopped."""
        if os.environ.get("CODEX_SANDBOX_NETWORK_DISABLED"):
            raise PipelineError("this command is running inside Codex's sandbox, which has no network access, so no model can be "
                                "called: run it outside the sandbox (in Codex, with escalated permissions)")
        check = getattr(self.client, "preflight", None)
        if check is None:
            return
        try:
            try:
                check()
            except CLIError as exc:
                if exc.kind != "config" or self.config.effort is not None:
                    raise
                # The user named no effort, and the model may have no levels, or not the default one.
                self.client.effort = DEFAULT
                check()
                self.config.effort = DEFAULT
                log(f"llm: {self.config.label} has no effort level {DEFAULT_EFFORT!r}; using the model's own default")
        except CLIError as exc:
            if exc.kind in STOPPING:
                raise CallsStopped(str(exc), exc.kind, 0, exc.reset_at, self.config.provider) from exc
            log(f"llm: preflight call failed ({exc}); continuing")

    def _store(self, task: LLMTask, result: Optional[Dict[str, Any]], error: Optional[str]) -> None:
        if result is not None:
            write_json(task.response_path, result)
        elif str(error).startswith(REFUSAL):
            write_json(refusal_path(task), {"error": error, "model": self.config.label})
        else:
            write_json(task.prefix.with_name(task.prefix.name + ".error.json"), {"error": error, "model": self.config.label})


# A call the model's safety filter declined (claude_cli.CLIError kind "refusal"): its error starts with this, and it is
# kept in <name>.refused.json so later runs with the same model do not ask again.
REFUSAL = "refusal:"


def refusal_path(task: LLMTask) -> Path:
    return task.prefix.with_name(task.prefix.name + ".refused.json")


def read_refusal(task: LLMTask, model: str) -> Optional[str]:
    path = refusal_path(task)
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return data.get("error") if data.get("model") == model else None


def write_request(task: LLMTask) -> None:
    if task.request_path.exists():
        return
    write_json(task.request_path, {
        "custom_id": task.custom_id,
        "system": task.request.system,
        "user": task.request.user,
        "schema": task.request.schema,
    })


def read_response(task: LLMTask) -> Optional[Tuple[Optional[Dict[str, Any]], Optional[str]]]:
    """Load and schema-check a saved answer if one exists."""
    if not task.response_path.exists():
        return None
    text = task.response_path.read_text(encoding="utf-8")
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        value, error = parse_and_validate(text, task.request.schema)
        return (value, error)
    errors = validate(value, task.request.schema)
    if errors:
        return (None, f"{task.response_path.name}: schema violation: " + "; ".join(errors[:5]))
    return (value, None)
