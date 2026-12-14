"""Offline tests for the providers, models and effort levels (no network, no model calls): fake `codex` and `agy`
binaries, error texts as each CLI prints them, and the guard against mixing two models' answers in one run folder.

Run: python3 -m unittest discover -s tests
"""

import contextlib
import io
import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from controlfreak.claude_cli import CLIError, classify, parse_reset, strict_schema  # noqa: E402
from controlfreak.common import JsonRequest, PipelineError  # noqa: E402
from controlfreak.llm_runner import CallsStopped, LLMRunner, LLMTask, RunnerConfig  # noqa: E402
from controlfreak.stages import StageOptions, run_pipeline  # noqa: E402
from test_controlfreak import LIB, FakeRunner, make_paper  # noqa: E402

SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}, "extra": {"type": "object", "properties": {"a": {"type": "string"}},
                                                                                  "additionalProperties": True}},
          "required": ["ok"]}


def fake_binary(folder: Path, name: str, script: str) -> Path:
    path = folder / name
    path.write_text("#!/bin/sh\n" + script)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def task(tmp: str, cid: str = "p1:judge:C1") -> LLMTask:
    return LLMTask(cid, JsonRequest(cid, "INSTRUCTIONS", "PAPER AND CLAIM", SCHEMA), Path(tmp) / cid.replace(":", "_"))


class ErrorTextTests(unittest.TestCase):
    def test_codex_and_antigravity_errors_have_the_same_kinds(self):
        cases = {
            "You’ve hit your usage limit. Upgrade to Pro to continue, or try again at 3:45 PM.": "usage_limit",
            "Your workspace is out of credits. Add credits to continue.": "usage_limit",
            "RESOURCE_EXHAUSTED: quota exceeded for this model": "usage_limit",
            "Selected model is at capacity. Please try a different model.": "transient",
            "We’re currently experiencing high demand, which may cause temporary errors.": "transient",
            "Rate limit reached for gpt-6 on tokens per min. Please try again in 1.2s.": "transient",
            "The 'nonsense' model is not supported when using Codex with a ChatGPT account.": "config",
            "[ReasoningEffortParam] [reasoning.effort] [invalid_enum_value] Invalid value: 'banana'.": "config",
            'model gemini-4-hydrogen has no "max" effort (available: low, medium, high, xhigh)': "config",
            "invalid model selection: model foo is not recognized": "config",
            "There's an issue with the selected model (claude-nope). It may not exist or you may not have access to it.": "config",
            "stream disconnected before completion: Incomplete response returned, reason: content_filter": "refusal",
            "authentication required: run agy and sign in": "auth",
            "stream disconnected before completion: error sending request": "transient",
        }
        for text, kind in cases.items():
            self.assertEqual(classify(text, who="codex").kind, kind, text)

    def test_reset_times_in_each_providers_words(self):
        now = time.time()
        at = parse_reset("You’ve hit your usage limit. Try again at 3:45 PM.")
        self.assertTrue(now < at <= now + 86400)
        self.assertEqual(time.localtime(at)[3:5], (15, 45))
        dated = parse_reset("You’ve hit your usage limit, or try again at Dec 20th, 2030 3:45 PM.")
        self.assertEqual(time.localtime(dated)[:5], (2030, 12, 20, 15, 45))
        self.assertAlmostEqual(parse_reset("Quota exceeded. Resets in 4h32m.") - now, 4 * 3600 + 32 * 60, delta=5)

    def test_strict_schema_requires_every_property_and_allows_no_other(self):
        strict = strict_schema(SCHEMA)
        self.assertEqual(strict["required"], ["ok", "extra"])
        self.assertFalse(strict["additionalProperties"])
        self.assertEqual((strict["properties"]["extra"]["required"], strict["properties"]["extra"]["additionalProperties"]), (["a"], False))
        self.assertEqual(SCHEMA["required"], ["ok"])  # the request's own schema is unchanged


class CodexTests(unittest.TestCase):
    SUCCESS = ('{"type":"thread.started","thread_id":"t"}\n{"type":"item.completed","item":{"type":"agent_message","text":"{\\"ok\\": true}"}}\n'
               '{"type":"turn.completed","usage":{"input_tokens":5000,"cached_input_tokens":3000,"output_tokens":7}}\n')

    def fake(self, tmp, out):
        script = ("printf '%s\\n' \"$@\" > {tmp}/args\ncat > {tmp}/stdin\nprev=\n"
                  "for a in \"$@\"; do\n"
                  "  case $a in model_instructions_file=*) f=${{a#*=\\\"}}; cp \"${{f%\\\"}}\" {tmp}/system;; esac\n"
                  "  [ \"$prev\" = --output-schema ] && cp \"$a\" {tmp}/schema\n"
                  "  prev=$a\ndone\n"
                  "cat <<'EOF'\n{out}EOF\n").format(tmp=tmp, out=out)
        return fake_binary(Path(tmp), "codex", script)

    def test_one_headless_call_per_request(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"CODEX_BIN": str(self.fake(tmp, self.SUCCESS))}):
            runner = LLMRunner(RunnerConfig(provider="codex", model="gpt-test", effort="xhigh"))
            runner.client.overhead = 1000  # measured by the preflight call
            results = runner.run([task(tmp)])
            self.assertEqual(results["p1:judge:C1"], ({"ok": True}, None))
            args = (Path(tmp) / "args").read_text().split("\n")
            self.assertEqual(args[:2], ["exec", "--json"])
            self.assertEqual(args[args.index("--model") + 1], "gpt-test")
            self.assertIn('model_reasoning_effort="xhigh"', args)
            for flag in ("--ephemeral", "--ignore-user-config", "--skip-git-repo-check", "features.shell_tool=false"):
                self.assertIn(flag, args)
            self.assertEqual(args[args.index("--sandbox") + 1], "read-only")
            self.assertEqual((Path(tmp) / "system").read_text(), "INSTRUCTIONS")
            self.assertEqual((Path(tmp) / "stdin").read_text(), "PAPER AND CLAIM")
            self.assertEqual(json.loads((Path(tmp) / "schema").read_text()), strict_schema(SCHEMA))
            usage = json.loads(Path(tmp, "p1_judge_C1.usage.json").read_text())
            self.assertEqual((usage["input_tokens"], usage["cached_input_tokens"], usage["prompt_tokens"]), (2000, 3000, 4000))

    def test_a_failed_turn_is_an_error_although_codex_exits_0(self):
        failed = ('{"type":"error","message":"{\\"type\\":\\"error\\",\\"status\\":400,\\"error\\":{\\"message\\":\\"The \'x\' model is not '
                  'supported when using Codex with a ChatGPT account.\\"}}"}\n{"type":"turn.failed","error":{"message":"same"}}\n')
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"CODEX_BIN": str(self.fake(tmp, failed))}):
            runner = LLMRunner(RunnerConfig(provider="codex", model="x"))
            with self.assertRaises(CallsStopped) as ctx:
                runner.run([task(tmp)])
            self.assertEqual(ctx.exception.kind, "config")
            self.assertIn("Choose another --model", str(ctx.exception))
            self.assertIn("not supported", str(ctx.exception))

    def test_default_model_is_the_one_codex_is_set_to(self):
        from controlfreak.codex_cli import default_model  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"CODEX_HOME": tmp}):
            self.assertEqual(default_model(), "default")
            Path(tmp, "config.toml").write_text('model = "gpt-mine"\nmodel_reasoning_effort = "low"\n[profiles.x]\nmodel = "other"\n')
            self.assertEqual(default_model(), "gpt-mine")
            self.assertEqual(RunnerConfig(provider="codex").label, "codex:gpt-mine")
            self.assertEqual(RunnerConfig(provider="codex").resolved_effort, "medium")  # not the one Codex is set to


class AntigravityTests(unittest.TestCase):
    def fake(self, tmp, result, exit_code=0):
        events = ('{"event":"init","conversation_id":"conv-1","model":"m"}\n'
                  '{"event":"step_update","conversation_id":"conv-1","step_update":{"usage":{"input_tokens":4000,"cache_read_tokens":500}}}\n'
                  f'{{"event":"result","conversation_id":"conv-1","result":{json.dumps(result)}}}\n')
        return fake_binary(Path(tmp), "agy", f"if [ \"$1\" = conversations ]; then echo \"$@\" >> {tmp}/cleaned; exit 0; fi\n"
                                              f"printf '%s\\n' \"$@\" > {tmp}/args\ncat > {tmp}/stdin\n"
                                              f"cp .agents/agents/controlfreak/agent.md {tmp}/agent\ncp schema.json {tmp}/schema\n"
                                              f"cat <<'EOF'\n{events}EOF\nexit {exit_code}\n")

    def test_one_call_as_a_custom_agent_and_its_conversation_is_deleted(self):
        ok = {"status": "SUCCESS", "structured_output": {"ok": True}, "num_turns": 1,
              "usage": {"input_tokens": 4000, "output_tokens": 9, "cache_read_tokens": 500}}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"AGY_BIN": str(self.fake(tmp, ok))}):
            runner = LLMRunner(RunnerConfig(provider="antigravity", model="gemini-test-high"))
            self.assertEqual((runner.config.model, runner.config.effort), ("gemini-test", "high"))  # `agy models` names
            runner.client.overhead = 500
            self.assertEqual(runner.run([task(tmp)])["p1:judge:C1"], ({"ok": True}, None))
            args = (Path(tmp) / "args").read_text().split("\n")
            for flag, value in (("--agent", "controlfreak"), ("--model", "gemini-test"), ("--effort", "high"),
                                ("--input-format", "stream-json"), ("--json-schema", "schema.json")):
                self.assertEqual(args[args.index(flag) + 1], value)
            agent = (Path(tmp) / "agent").read_text()
            self.assertIn("tools: [finish]", agent)
            self.assertIn("\nINSTRUCTIONS\n\nGive your whole answer in one call of the finish tool", agent)
            self.assertEqual(json.loads((Path(tmp) / "stdin").read_text())["message"]["content"], "PAPER AND CLAIM")
            self.assertIn("clean --yes conv-1", (Path(tmp) / "cleaned").read_text())
            usage = json.loads(Path(tmp, "p1_judge_C1.usage.json").read_text())
            self.assertEqual(usage["prompt_tokens"], 4000)  # the first turn's prompt, without Antigravity's own 500 tokens

    def test_an_effort_the_model_lacks_stops_the_run(self):
        bad = {"status": "ERROR", "error": 'model "gemini-test" has no "max" effort (available: low, medium, high, xhigh)'}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"AGY_BIN": str(self.fake(tmp, bad, 1))}):
            runner = LLMRunner(RunnerConfig(provider="antigravity", model="gemini-test", effort="max"))
            with self.assertRaises(CallsStopped) as ctx:
                runner.preflight()
            self.assertEqual(ctx.exception.kind, "config")
            self.assertIn("Antigravity cannot run this model", str(ctx.exception))


class EffortTests(unittest.TestCase):
    def test_claude_code_rejects_an_effort_it_would_silently_ignore(self):
        runner = LLMRunner(RunnerConfig(effort="banana"))
        with self.assertRaises(CallsStopped) as ctx:
            runner.preflight()
        self.assertEqual(ctx.exception.kind, "config")

    def test_without_an_effort_a_model_without_levels_runs_at_its_own_default(self):
        class NoLevels:
            effort = "medium"
            def preflight(self):  # noqa: E301
                if self.effort != "default":
                    raise CLIError("claude-old has no effort level 'medium' (available: none)", "config")

        runner = LLMRunner(RunnerConfig(provider="api", model="claude-old"))
        runner._client = NoLevels()
        with contextlib.redirect_stderr(io.StringIO()):
            runner.preflight()
        self.assertEqual((runner.client.effort, runner.config.resolved_effort), ("default", "default"))
        named = LLMRunner(RunnerConfig(provider="api", model="claude-old", effort="medium"))  # named by the user: an error
        named._client = NoLevels()
        with self.assertRaises(CallsStopped):
            named.preflight()

    def test_api_request_fits_the_model(self):
        from controlfreak.anthropic_client import ClaudeClient  # noqa: PLC0415

        class Info:
            max_tokens = 64000
            capabilities = {"structured_outputs": {"supported": True},
                            "thinking": {"types": {"adaptive": {"supported": False}}}, "effort": {"supported": False}}

        request = JsonRequest("t", "S", "U", SCHEMA)
        old = ClaudeClient(model="claude-old", effort="default", client=object())
        old.check_capabilities(Info())
        body = old.request_body(request)
        self.assertNotIn("thinking", body)
        self.assertNotIn("effort", body["output_config"])
        self.assertEqual(body["output_config"]["format"]["schema"], strict_schema(SCHEMA))  # the API takes strict schemas only
        with self.assertRaises(CLIError) as ctx:
            ClaudeClient(model="claude-old", effort="high", client=object()).check_capabilities(Info())
        self.assertEqual(ctx.exception.kind, "config")
        self.assertEqual(ClaudeClient(model="claude-opus-5-5", effort="max", client=object()).request_body(request)["max_tokens"], 128000)
        capped = ClaudeClient(model="claude-old", effort="default", max_tokens=100000, client=object())
        capped.model_max_tokens = 64000
        self.assertEqual(capped.output_limit(), 64000)
        for model, fallback in (("claude-sonnet-5-5", True), ("claude-sonnet-5", False), ("claude-fable-5-2", True), ("claude-haiku-5-5", False)):
            self.assertEqual("fallbacks" in ClaudeClient(model=model, client=object()).request_body(request), fallback, model)


class PromptSizeTests(unittest.TestCase):
    def test_a_rejected_answer_does_not_count_the_paper_twice(self):
        from controlfreak.claude_cli import prompt_size  # noqa: PLC0415

        def usage(new, cached, **more):
            return {"input_tokens": 2, "cache_read_input_tokens": cached, "cache_creation_input_tokens": new, **more}

        once = {"num_turns": 2, "usage": usage(1000, 0, iterations=[usage(1000, 0)])}
        twice = {"num_turns": 3, "usage": usage(1300, 1000, input_tokens=4, iterations=[usage(300, 1000)])}  # as the CLI reports it
        self.assertEqual((prompt_size(once), prompt_size(twice)), (1002, 1002))
        self.assertEqual(prompt_size({"num_turns": 3, "usage": usage(2000, 0)}), 1001)  # a CLI without `iterations`


class ModelMixingTests(unittest.TestCase):
    """Saved answers are reused, so a rerun with another model must not report the old model's answers as its own."""

    def runner(self, model, effort=None):
        runner = FakeRunner()
        runner.config = RunnerConfig(provider="api", model=model, effort=effort)
        return runner

    def test_another_model_needs_from_stage_or_another_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = make_paper(Path(tmp))
            out = target / "controlfreak"
            with contextlib.redirect_stderr(io.StringIO()):
                run_pipeline([target], LIB, self.runner("model-a"), StageOptions(), stop_after="judge")
                self.assertEqual(json.loads((out / "models.json").read_text())["judge"],
                                 {"provider": "api", "model": "model-a", "effort": "medium"})
                for runner in (self.runner("model-b"), self.runner("model-a", "high")):
                    with self.assertRaises(PipelineError) as ctx:
                        run_pipeline([target], LIB, runner, StageOptions())
                    self.assertIn("--from-stage", str(ctx.exception))
                    self.assertEqual(runner.calls, [])
                same = self.runner("model-a", "medium")
                run_pipeline([target], LIB, same, StageOptions())
                self.assertEqual(same.calls, ["p1:consolidate"])
                b = self.runner("model-b")
                run_pipeline([target], LIB, b, StageOptions(from_stage="judge"))  # model B from the judges on
                self.assertNotIn("p1:extract", b.calls)
            report = json.loads((out / "report.json").read_text())["run"]
            self.assertEqual((report["models"]["extract"]["model"], report["models"]["judge"]["model"]), ("model-a", "model-b"))
            self.assertIn("extract: api:model-a, medium effort", report["model"])
            self.assertIn("judge: api:model-b", (out / "provenance_log.md").read_text())

    def test_a_folder_from_version_1_0_records_its_model_in_run_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = make_paper(Path(tmp))
            with contextlib.redirect_stderr(io.StringIO()):
                run_pipeline([target], LIB, self.runner("model-a"), StageOptions(), stop_after="judge")
                out = target / "controlfreak"
                (out / "models.json").unlink()
                state = json.loads((out / "run_state.json").read_text())
                (out / "run_state.json").write_text(json.dumps({**state, "model": "claude-code:model-a"}))
                run_pipeline([target], LIB, self.runner("model-a", "low"), StageOptions())  # effort unknown: accepted
                with self.assertRaises(PipelineError):
                    run_pipeline([target], LIB, self.runner("model-b"), StageOptions())


class InstallTests(unittest.TestCase):
    def test_install_for_each_agent(self):
        from controlfreak import cli  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(Path, "home", return_value=Path(tmp)), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["install", "codex", "antigravity"]), 0)
            codex, agy = Path(tmp, ".agents/skills/controlfreak/SKILL.md"), Path(tmp, ".gemini/config/skills/controlfreak/SKILL.md")
            self.assertTrue(codex.is_file() and agy.is_file())
            self.assertFalse(Path(tmp, ".claude/skills/controlfreak").exists())
            self.assertEqual(cli.main(["uninstall"]), 0)
            self.assertFalse(codex.exists() or agy.exists())
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main(["install", "cursor"]), 2)


if __name__ == "__main__":
    unittest.main()
