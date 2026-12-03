"""Inference transport/isolation contracts. No login or model request in tests."""

import json
import os
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from grocery_agent.codex_llm import CodexCLIClient, CodexJSONActionClient
from grocery_agent.llm import LLMProviderError, create_llm, is_provider_error


def completed(text='{"ok":true}', extra=(), returncode=0):
    events = [{"type": "thread.started", "thread_id": "fresh"}, *extra,
              {"type": "item.completed", "item": {"type": "agent_message", "text": text}},
              {"type": "turn.completed", "usage": {"input_tokens": 100, "output_tokens": 10,
                                                       "cached_input_tokens": 20}}]
    return SimpleNamespace(stdout="\n".join(json.dumps(e) for e in events), stderr="private diagnostics", returncode=returncode)


class CodexTransportTests(unittest.TestCase):
    def test_calls_fresh_isolated_cli_without_merchant_keys(self):
        seen = []

        def run(args, **kwargs):
            seen.append(kwargs["cwd"])
            self.assertEqual(list(Path(kwargs["cwd"]).iterdir()), [])
            self.assertNotIn("KROGER_CLIENT_SECRET", kwargs["env"])
            self.assertNotIn("DEEPSEEK_API_KEY", kwargs["env"])
            self.assertIn("--ignore-user-config", args)
            self.assertIn("--ephemeral", args)
            self.assertIn("read-only", args)
            self.assertIn("features.shell_tool=false", args)
            self.assertIn("project_doc_max_bytes=0", args)
            self.assertNotIn("--resume", args)
            self.assertFalse(kwargs.get("shell", False))
            self.assertIn('"role": "system"', kwargs["input"])
            return completed()

        client = CodexCLIClient(executable="codex")
        env = Mock()
        with patch.dict(os.environ, {"KROGER_CLIENT_SECRET": "test-merchant-secret", "DEEPSEEK_API_KEY": "test-key"}), patch("grocery_agent.codex_llm.subprocess.run", side_effect=run):
            first = client.chat([{"role": "system", "content": "JSON"}], json_mode=True, env=env)
            client.chat([{"role": "system", "content": "JSON"}], json_mode=True)
        self.assertEqual(json.loads(first.content), {"ok": True})
        env.record_model_call.assert_called_once_with(input_tokens=100, output_tokens=10, cached_input_tokens=20)
        self.assertNotEqual(seen[0], seen[1])
        self.assertTrue(all(not Path(d).exists() for d in seen))

    def test_tool_events_are_rejected(self):
        result = completed(extra=[{"type": "item.started", "item": {"type": "command_execution", "command": "read hidden data"}}])
        with self.assertRaises(LLMProviderError):
            CodexCLIClient._parse(result)

    def test_invalid_model_json_is_reasoning_failure_not_infrastructure(self):
        with self.assertRaises(ValueError) as caught:
            CodexCLIClient._parse(completed("not JSON"))
        self.assertFalse(is_provider_error(caught.exception))

    def test_cli_failure_does_not_leak_stderr(self):
        with self.assertRaises(LLMProviderError) as caught:
            CodexCLIClient._parse(completed(returncode=1))
        self.assertTrue(is_provider_error(caught.exception))
        self.assertNotIn("private diagnostics", str(caught.exception))

    def test_nonfatal_error_items_do_not_discard_completed_model_results(self):
        for message in ("Under-development features enabled: skip_host_skill_discovery.",
                        "Code Mode is unavailable because code-mode host is disabled. Code mode will fail closed."):
            result = completed(extra=[{"type": "item.completed", "item": {"type": "error", "message": message}}])
            self.assertEqual(json.loads(CodexCLIClient._parse(result).content), {"ok": True})
        diagnostic = completed(extra=[{"type": "item.completed", "item": {"type": "error", "message": "New nonfatal diagnostic"}}])
        env = SimpleNamespace(trajectory=[], record_model_call=Mock())
        self.assertEqual(json.loads(CodexCLIClient._parse(diagnostic, env).content), {"ok": True})
        self.assertEqual(env.trajectory[0]["count"], 1)
        fatal = completed(extra=[{"type": "error", "message": "Fatal stream error"}])
        with self.assertRaises(LLMProviderError):
            CodexCLIClient._parse(fatal)

    def test_timeout_classified_as_provider_failure(self):
        client = CodexCLIClient(executable="codex")
        with patch("grocery_agent.codex_llm.subprocess.run", side_effect=subprocess.TimeoutExpired("codex", 1)):
            with self.assertRaises(LLMProviderError):
                client.chat([], json_mode=True)

    def test_successful_reconnection_notices_preserve_result_and_audit(self):
        reconnect = {"type": "error", "message": "Reconnecting... 2/5 (403 Forbidden)"}
        env = SimpleNamespace(trajectory=[], record_model_call=Mock())
        reply = CodexCLIClient._parse(completed(extra=[reconnect]), env)
        self.assertEqual(json.loads(reply.content), {"ok": True})
        self.assertEqual(env.trajectory[0]["event"], "cli_reconnect_then_completed")
        self.assertEqual(env.trajectory[0]["count"], 1)
        self.assertNotIn("Forbidden", str(env.trajectory))

    def test_reconnection_does_not_hide_invalid_or_fatal_responses(self):
        reconnect = {"type": "error", "message": "Reconnecting... 2/5 (403 Forbidden)"}
        for result in (
            completed(extra=[reconnect], returncode=1),
            completed(extra=[reconnect, {"type": "turn.failed"}]),
            completed(extra=[reconnect, {"type": "error", "message": "Fatal error"}]),
            completed(extra=[reconnect, {"type": "item.started", "item": {"type": "command_execution"}}]),
        ):
            with self.assertRaises(LLMProviderError):
                CodexCLIClient._parse(result)
        incomplete = completed(extra=[reconnect])
        incomplete.stdout = "\n".join(s for s in incomplete.stdout.splitlines()
                                     if json.loads(s)["type"] != "turn.completed")
        with self.assertRaises(LLMProviderError):
            CodexCLIClient._parse(incomplete)
        with self.assertRaises(ValueError):
            CodexCLIClient._parse(completed("not JSON", extra=[reconnect]))

    def test_native_function_calling_not_silently_emulated(self):
        with self.assertRaises(ValueError):
            CodexCLIClient(executable="codex").chat([], tools=[{"name": "search_products"}], json_mode=True)

    def test_description_does_not_claim_api_sampling_or_pricing(self):
        description = CodexCLIClient(executable="codex").describe()
        self.assertEqual(description["provider"], "codex-cli")
        self.assertIsNone(description["temperature"])
        self.assertIsNone(description["api_cost_usd"])

    def test_factory_rejects_unknown_provider_and_codex_thinking(self):
        for kwargs in ({"provider": "unknown"}, {"provider": "codex", "thinking": True}):
            with self.assertRaises(ValueError):
                create_llm(**kwargs)


class CodexJSONActionTests(unittest.TestCase):
    def test_http_configuration_is_opt_in_versioned_and_does_not_change_auth(self):
        client = create_llm(provider="codex-json", model="gpt-5.6-luna", codex_http=True)
        self.assertEqual(client.describe()["protocol"], "codex-json-actions-v4-http")
        def run(args, **kwargs):
            self.assertIn("model_providers.openai.supports_websockets=false", args)
            self.assertFalse(any("base_url" in a or "bearer" in a for a in args))
            return completed('{"ok":true}')
        with patch("grocery_agent.codex_llm.subprocess.run", side_effect=run):
            client.chat([], json_mode=True)
        self.assertEqual(CodexJSONActionClient(executable="codex").describe()["protocol"], "codex-json-actions-v3")
    def test_action_roundtrip_preserves_order_arguments_and_observations(self):
        envelope = {"content": "Thought: search both", "tool_calls": [
            {"name": "search_products", "arguments": {"query": "milk"}},
            {"name": "search_products", "arguments": {"query": "eggs"}}]}
        messages = [{"role": "system", "content": "Original policy"},
                    {"role": "tool", "tool_call_id": "previous", "content": '{"ok":false}'}]
        specs = [{"name": "search_products", "parameters": {"type": "object"}}]
        client, env = CodexJSONActionClient(executable="codex"), Mock()
        with patch("grocery_agent.codex_llm.subprocess.run", return_value=completed(json.dumps(envelope))) as run:
            reply = client.chat(messages, tools=specs, env=env)
            second = client.chat(messages, tools=specs)
        payload = json.loads(run.call_args.kwargs["input"].split("\n", 1)[1])
        supplied = json.loads(payload["messages"][1]["content"])
        self.assertEqual(supplied, {"conversation": messages, "offered_tools": specs})
        self.assertEqual([c.arguments for c in reply.tool_calls], [{"query": "milk"}, {"query": "eggs"}])
        self.assertEqual(reply.content, envelope["content"])
        self.assertNotEqual(reply.tool_calls[0].id, second.tool_calls[0].id)
        self.assertEqual(json.loads(reply.message["tool_calls"][0]["function"]["arguments"]), {"query": "milk"})
        env.record_model_call.assert_called_once_with(input_tokens=100, output_tokens=10, cached_input_tokens=20)

    def test_json_stages_are_not_wrapped_as_actions(self):
        client = CodexJSONActionClient(executable="codex")
        with patch("grocery_agent.codex_llm.subprocess.run", return_value=completed('{"requirements":[]}')):
            reply = client.chat([{"role": "user", "content": "extract"}], json_mode=True)
        self.assertEqual(json.loads(reply.content), {"requirements": []})
        self.assertEqual(reply.tool_calls, [])

    def test_invalid_action_payload_is_model_failure(self):
        for payload in ({"content": "", "tool_calls": "not a list"},
                        {"content": "", "tool_calls": [{"name": "search_products", "arguments": "milk"}]},
                        {"content": "", "tool_calls": [], "invented_observation": "success"}):
            with self.subTest(payload=payload), patch("grocery_agent.codex_llm.subprocess.run", return_value=completed(json.dumps(payload))):
                with self.assertRaises(ValueError) as caught:
                    CodexJSONActionClient(executable="codex").chat([], tools=[{"name": "search_products"}])
                self.assertFalse(is_provider_error(caught.exception))

    def test_provider_is_explicit_and_retains_isolation(self):
        client = create_llm(provider="codex-json", model="gpt-5.6-luna")
        self.assertIsInstance(client, CodexJSONActionClient)
        self.assertEqual(client.describe()["protocol"], "codex-json-actions-v3")
        self.assertFalse(client.describe()["native_tool_calls"])
        result = completed('{"content":"","tool_calls":[]}', extra=[
            {"type": "item.started", "item": {"type": "command_execution", "command": "read answer"}}])
        with patch("grocery_agent.codex_llm.subprocess.run", return_value=result):
            with self.assertRaises(ValueError) as caught:
                client.chat([], tools=[{"name": "search_products"}])
            self.assertFalse(is_provider_error(caught.exception))

    def test_inference_base_and_external_capabilities_are_explicit(self):
        def run(args, **kwargs):
            root = Path(kwargs["cwd"])
            self.assertEqual([p.name for p in root.iterdir()], ["inference-instructions.txt"])
            self.assertIn("stateless JSON inference", (root / "inference-instructions.txt").read_text())
            for flag in ("features.apps=false", "features.plugins=false", "features.unified_exec=false",
                         "features.browser_use=false", "features.multi_agent_v2=false"):
                self.assertIn(flag, args)
            self.assertTrue(any(a.startswith("model_instructions_file=") for a in args))
            return completed('{"content":"","tool_calls":[]}')
        with patch("grocery_agent.codex_llm.subprocess.run", side_effect=run):
            CodexJSONActionClient(executable="codex").chat([], tools=[{"name": "search_products"}])

    def test_comparison_wrapper_scores_bad_output_but_preserves_outages(self):
        from scripts.run_llm_experiments import CheckedOutputAgent
        for error, scored in [(ValueError("bad action"), True), (LLMProviderError("offline"), False)]:
            agent = SimpleNamespace(name="react", notes={}, run=Mock(side_effect=error))
            env = SimpleNamespace(done=False, termination_reason=None)
            wrapped = CheckedOutputAgent(agent)
            if scored:
                wrapped.run(env)
                self.assertEqual(env.termination_reason, "invalid_agent_output")
                self.assertIs(wrapped.notes, agent.notes)
            else:
                with self.assertRaises(LLMProviderError):
                    wrapped.run(env)


if __name__ == "__main__":
    unittest.main()
