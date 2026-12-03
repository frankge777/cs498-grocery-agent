"""Infrastructure retries must not become best-of sampling of agent scores."""
import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from grocery_bench import load_catalog, load_scenarios
from grocery_bench.data import CATALOG_PATH, SCENARIOS_PATH, iter_instances
from grocery_bench.runner import _run_episode, write_outputs
from scripts import retry_model_infrastructure as retry
from grocery_agent.codex_llm import CodexCLIClient
from grocery_agent.llm import LLMProviderError


class EmptyAgent:
    name = "empty"
    notes = {}

    def run(self, env):
        env.finish("empty")


class InfrastructureRetryTests(unittest.TestCase):
    def test_reconnect_notice_requires_successful_completion_and_keeps_fatal_errors(self):
        def result(extra, complete=True, returncode=0):
            events = [*extra, {"type": "item.completed", "item": {"type": "agent_message", "text": '{"ok":true}'}}]
            if complete:
                events.append({"type": "turn.completed", "usage": {}})
            return SimpleNamespace(stdout="\n".join(json.dumps(e) for e in events), stderr="", returncode=returncode)
        reconnect = {"type": "error", "message": "Reconnecting... 2/5 (403 Forbidden)"}
        self.assertEqual(json.loads(retry.decode_completed_reconnections(CodexCLIClient._parse, result([reconnect])).content), {"ok": True})
        for r in (result([reconnect], complete=False), result([reconnect], returncode=1),
                  result([reconnect, {"type": "turn.failed"}]), result([{"type": "error", "message": "Fatal error"}])):
            with self.assertRaises(LLMProviderError):
                retry.decode_completed_reconnections(CodexCLIClient._parse, r)

    def test_only_outages_retried_and_first_scored_failure_retained(self):
        scenario = load_scenarios()[0]
        catalog = load_catalog()
        original = _run_episode(EmptyAgent, catalog, iter_instances([scenario], ("high",))[0], 1, None)
        outage = copy.deepcopy(original)
        outage.update(variant="medium", infra_failure=True, infra_error="offline")
        scored_failure = copy.deepcopy(outage)
        scored_failure.update(infra_failure=False, infra_error=None, success=0)
        settings = {"model": "dummy", "reasoning_effort": "low"}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("direct_fc", "react", "ours", "recommended"):
                write_outputs([copy.deepcopy(original), copy.deepcopy(outage)], root / name,
                              agent_meta={"runs": 1, "code_sha256": {}, "llm": settings},
                              catalog_path=CATALOG_PATH, scenarios_path=SCENARIOS_PATH)
            argv = ["retry", "--run-dir", str(root), "--attempts", "2", "--workers", "2"]
            with patch("sys.argv", argv), patch.object(retry, "create_llm", return_value=SimpleNamespace(describe=lambda: settings, _parse=lambda r, e: None)), \
                    patch.object(retry, "_run_episode", side_effect=lambda *a: copy.deepcopy(scored_failure)) as run, \
                    redirect_stdout(io.StringIO()):
                retry.main()
            self.assertEqual(run.call_count, 4)
            ledger = [json.loads(x) for x in (root / "attempts.jsonl").read_text().splitlines()]
            self.assertEqual(len(ledger), 12)
            for name in ("direct_fc", "react", "ours", "recommended"):
                rows = retry.lines(root / name / "trials.jsonl")
                self.assertEqual(rows[0]["success"], original["success"])
                self.assertEqual(rows[1]["success"], 0)
                self.assertFalse(any(r["infra_failure"] for r in rows))
                archived = retry.lines(root / name / "initial_attempt" / "trials.jsonl")
                self.assertTrue(archived[1]["infra_failure"])


if __name__ == "__main__":
    unittest.main()
