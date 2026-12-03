import unittest
from unittest.mock import patch
from grocery_agent.bounded_trials import run_bounded_trials
from grocery_bench import load_scenarios


class BoundedTrialTests(unittest.TestCase):
    def run_fixture(self, provider_failure):
        with patch("grocery_agent.bounded_trials._run_episode", return_value={"infra_failure": provider_failure, "success": 0}) as call:
            rows, stopped = run_bounded_trials(None, load_scenarios()[:4], ["high"], 1, {}, None, 1, 2)
            return rows, stopped, call.call_count

    def test_provider_failures_stop_new_jobs_and_preserve_attempts(self):
        rows, stopped, calls = self.run_fixture(True)
        self.assertTrue(stopped)
        self.assertEqual((len(rows), calls), (2, 2))

    def test_scored_agent_failures_never_trigger_the_infrastructure_circuit(self):
        rows, stopped, calls = self.run_fixture(False)
        self.assertFalse(stopped)
        self.assertEqual((len(rows), calls), (4, 4))
