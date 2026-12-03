"""Shared protocol integration, independent shopper permissions and cancellation."""
import copy
import json
import unittest
from pathlib import Path
from dataclasses import replace
from unittest.mock import patch

from grocery_agent.shopper_protocol import SharedShopper, SharedProtocolAgent, SharedProtocolLLM, PROTOCOL
from grocery_agent.interactive_benchmark import RecommendedBenchmarkAgent
from grocery_agent.interactive import InteractiveShoppingSession
from grocery_agent.discovery import ModelDiscovery, DiscoveryError
from grocery_agent.quantity_interpretation import ModelQuantityInterpreter
from grocery_agent.recommendation import ModelBasketRecommender
from grocery_agent.llm import ScriptedLLM
from grocery_bench.evaluator import evaluate_env
from grocery_bench.tools import TOOL_SPECS
from grocery_web import interactive_service
from tests.test_shopping_v2 import environment, session, raw_intent, normalized, scripted_model, P1, P2, P4, REQUEST


def shopper(action="accept_displayed", profiles=None):
    return SharedShopper({"protocol": PROTOCOL, "basket_confirmation": "accept_displayed",
        "profiles": profiles or {"v2-development": [{"words": ["beverage"], "measure": "units",
            "min": 1, "max": 1, "unknown_packaging": action}]}})


def missing(body):
    return {"status": "insufficient_product_data", "purchase_packages": None,
        "explanation": "Outer form is not supplied", "question": "Is it a carton?",
        "evidence": [], "missing_fields": ["packaging_form"], "conflict_types": []}


class SharedShopperTests(unittest.TestCase):
    def test_plain_baseline_question_gets_original_target_not_guessed_packages(self):
        env = environment(event=False)
        env.shopper_protocol = shopper(profiles={"v2-development": [{"words": ["eggs"], "measure": "count", "min": 12, "max": 12}]})
        response = env.ask_user("How many eggs do you want?")
        self.assertIn("12 individual items", response.message)
        self.assertEqual(env.trajectory[-1]["shopper_answered"], True)

    def test_versioned_interaction_contract_suite(self):
        path = Path(__file__).resolve().parents[1] / "benchmark/interaction_contracts_v1.json"
        for case in json.loads(path.read_text())["cases"]:
            with self.subTest(case=case["id"]):
                env = environment(event=False)
                env.catalog[P1] = replace(env.catalog[P1], name=case["product"], size=case["size"],
                    unit=case["unit"], raw_size=case["raw_size"], source="contract_fixture")
                env.shopper_protocol = shopper(profiles={"v2-development": [{"words": [case["need"]],
                    "measure": case["target_measure"], "min": case["target"], "max": case["target"],
                    "unknown_packaging": case["unknown_packaging"]}]})
                reply = env.ask_user("Decide on this displayed item", interaction={"kind": case["kind"],
                    "requirement_text": case["need"], "product_id": P1,
                    "interpretation": {"status": "conflict" if case["conflict_types"] else "insufficient_product_data",
                        "missing_fields": case["missing_fields"], "conflict_types": case["conflict_types"]}})
                if case["expected_action"] == "unavailable":
                    self.assertFalse(reply.data["answered"])
                else:
                    answer = reply.data["answer"]
                    if case["expected_action"] != "quantity":
                        self.assertEqual(answer["action"], case["expected_action"])
                    if "expected_amount" in case:
                        self.assertEqual(answer["amount"], case["expected_amount"])

    def test_bound_need_survives_an_unrecognizable_replacement_name(self):
        env = environment(event=False)
        env.shopper_protocol = shopper()
        first = env.ask_user("How many?", interaction={"kind": "quantity", "product_id": P1,
            "requirement_id": "r1", "requirement_text": "beverage"})
        self.assertTrue(first.data["answered"])
        env.catalog[P2] = replace(env.catalog[P2], name="Unfamiliar Brand Name")
        second = env.ask_user("How many?", interaction={"kind": "quantity", "product_id": P2, "requirement_id": "r1"})
        self.assertEqual(second.data["answer"]["amount"], 1)

    def test_requirement_binding_survives_product_name_change(self):
        env = environment(event=False)
        env.catalog[P1] = replace(env.catalog[P1], name="Soymilk")
        user = shopper(profiles={"v2-development": [{"words": ["milk"], "measure": "units", "min": 2, "max": 2}]})
        env.shopper_protocol = user
        reply = env.ask_user("How many?", interaction={"kind": "quantity", "product_id": P1,
                                                      "requirement_text": "my usual milk"})
        self.assertEqual(reply.data["answer"]["amount"], 2)
        self.assertEqual(env.trajectory[-1]["shopper_answered"], True)

    def test_unknown_or_ambiguous_need_is_not_inferred_from_hidden_goal(self):
        env = environment(event=False)
        env.shopper_protocol = shopper()
        reply = env.ask_user("How many?", interaction={"kind": "quantity", "product_id": P4,
                                                     "requirement_text": "crackers"})
        self.assertFalse(reply.data["answered"])
        self.assertEqual(env.cart, {})

    def test_same_schema_is_available_to_all_controllers_without_private_profiles(self):
        class RecordingModel:
            def chat(self, messages, tools=None, **kwargs):
                self.tools, self.messages = tools, messages
                return "response"
            def describe(self):
                return {"model": "fixture"}
        model = RecordingModel()
        for name in ("ours", "react", "direct_fc", "recommended"):
            proxy = SharedProtocolLLM(model)
            proxy.chat([{"role": "user", "content": name}], tools=TOOL_SPECS)
            schema = next(t for t in model.tools if t["name"] == "ask_user")
            self.assertIn("interaction", schema["parameters"]["properties"])
            self.assertNotIn("unknown_packaging", json.dumps(model.messages))
        self.assertNotIn("interaction", next(t for t in TOOL_SPECS if t["name"] == "ask_user")["parameters"]["properties"])

    def test_unknown_packaging_acceptance_never_certifies_a_product_fact(self):
        env = environment(event=False)
        env.shopper_protocol = shopper()
        before = copy.deepcopy(env.catalog)
        q = {"kind": "quantity_review", "product_id": P1, "requirement_text": "beverage", "interpretation": missing({})}
        reply = env.ask_user("Accept this product?", interaction=q)
        self.assertTrue(reply.data["answered"])
        self.assertEqual(reply.data["answer"]["amount"], 1)
        self.assertFalse(reply.data["merchant_facts_changed"])
        self.assertEqual(env.catalog, before)

    def test_conflicts_missing_allergen_facts_and_absent_policy_are_never_auto_accepted(self):
        for user, interpretation in [
            (shopper(), {**missing({}), "status": "conflict", "conflict_types": ["unit"]}),
            (shopper(), {**missing({}), "missing_fields": ["dietary_tags"]}),
            (shopper(action="unavailable"), missing({})),
        ]:
            env = environment(event=False)
            env.shopper_protocol = user
            reply = env.ask_user("Accept?", interaction={"kind": "quantity_review", "product_id": P1,
                "requirement_text": "beverage", "interpretation": interpretation})
            self.assertFalse(reply.data["answered"])

    def test_packaging_review_resumes_to_basket_approval_and_completion(self):
        env = environment(event=False)
        llm = SharedProtocolLLM(scripted_model(raw_intent(), missing))
        agent = SharedProtocolAgent(RecommendedBenchmarkAgent(llm), shopper())
        agent.run(env)
        self.assertEqual(agent.notes["stop_reason"], "complete")
        self.assertEqual(env.cart, {P1: 1})
        kinds = [e["args"].get("interaction", {}).get("kind") for e in env.trajectory if e["tool"] == "ask_user"]
        self.assertIn("quantity_review", kinds)
        self.assertIn("basket_confirmation", kinds)

    def test_candidate_review_branch_resumes_and_preserves_unknown_facts(self):
        env = environment(event=False)
        base = scripted_model(raw_intent())
        def respond(messages, tools, json_mode):
            body = json.loads(messages[-1]["content"])
            if "candidate_semantic_review" in messages[0]["content"]:
                return {"content": json.dumps({"reviews": [{"product_id": p["id"], "verdict": "uncertain",
                    "reason": "Outer form unknown", "evidence": [], "missing_facts": [{"field": "packaging_form"}]}
                    for p in body["products"]]})}
            return base.responder(messages, tools, json_mode)
        # ScriptedLLM keeps the callable as `responder` in its public test API.
        llm = SharedProtocolLLM(ScriptedLLM(respond))
        agent = SharedProtocolAgent(RecommendedBenchmarkAgent(llm), shopper())
        agent.run(env)
        self.assertEqual(agent.notes["stop_reason"], "complete")
        self.assertIn("needs_candidate_review", [e["status"] for e in agent.notes["interaction_events"]])
        self.assertTrue(agent.notes["session"]["intent_revisions"])

    def test_uncovered_policy_stays_in_scored_denominator_and_is_diagnosed(self):
        env = environment(event=False)
        agent = SharedProtocolAgent(RecommendedBenchmarkAgent(SharedProtocolLLM(scripted_model(raw_intent(), missing))), shopper("unavailable"))
        agent.run(env)
        self.assertEqual(agent.notes["stop_reason"], "shopper_policy_unavailable")
        self.assertEqual(agent.notes["shopper_unavailable_count"], 1)
        self.assertEqual(env.cart, {})


class CancellationTests(unittest.TestCase):
    def test_cancel_after_partial_execution_retains_the_other_added_product(self):
        env = environment(event=False)
        env._pending_events[P4] = {"product_id": P4, "trigger": "first_attempt"}
        raw = raw_intent()
        other = copy.deepcopy(raw["requirements"][0])
        other.update(id="r2", constraints=[], fallback=None)
        other["primary"].update(description="Crackers", search_query="Crackers")
        raw["requirements"].append(other)
        s = session(raw, env)
        draft = s.advance()
        s.answer_recommendation({"recommendation_id": draft["recommendation"]["recommendation_id"], "action": "accept"})
        paused = s.advance()
        self.assertEqual(paused["status"], "needs_substitution_permission")
        self.assertEqual(env.cart, {P1: 1})
        s.cancel_requirements({"requirement_ids": ["r2"],
            "selection_revisions": {"r2": s.choices.requirements["r2"].selection_revision}})
        new_draft = s.advance()
        self.assertEqual(new_draft["status"], "awaiting_basket_confirmation")
        self.assertEqual(new_draft["recommendation"]["operations"], [])
        self.assertEqual(env.cart, {P1: 1})
        s.answer_recommendation({"recommendation_id": new_draft["recommendation"]["recommendation_id"], "action": "accept"})
        self.assertEqual(s.advance()["cart"], {P1: 1})

    def test_cancel_pending_need_preserves_original_goal_and_checkpoint(self):
        s = session(env=environment(event=False), quantity=missing)
        s.env.scenario = replace(s.env.scenario, needs=[{"id": "beverage", "select": {"product_ids": [P1]},
            "measure": "units", "min": 1, "max": 1}])
        original = copy.deepcopy(s.original_request)
        q = s.advance()["questions"][0]
        s.answer_quantity_reviews({"answers": [{"question_id": q["question_id"], "action": "cancel_requirement"}]})
        self.assertEqual(s.env.cart, {})
        self.assertEqual(s.original_request, original)
        restored = InteractiveShoppingSession.from_checkpoint(environment(event=False), s.checkpoint(), s.discovery, s.recommender)
        self.assertEqual(restored.choices.requirements["r1"].status, "cancelled")
        draft = s.advance()
        self.assertEqual(draft["recommendation"]["items"], [])
        s.answer_recommendation({"recommendation_id": draft["recommendation"]["recommendation_id"], "action": "accept"})
        result = s.advance()
        self.assertEqual(result["completion_scope"], "revised_user_target")
        self.assertFalse(evaluate_env(s.env).success)

    def test_cancellation_batch_is_atomic_and_stale_answers_rejected(self):
        s = session(env=environment(event=False))
        s.advance()
        before = copy.deepcopy(s.checkpoint())
        for ids, revisions in [(["r1", "unknown"], {"r1": 1, "unknown": 0}), (["r1"], {"r1": -1})]:
            with self.assertRaises(ValueError):
                s.cancel_requirements({"requirement_ids": ids, "selection_revisions": revisions})
            self.assertEqual(s.checkpoint(), before)

    def test_cancellation_keeps_other_need_and_initial_cart_until_new_approval(self):
        env = environment(event=False)
        env.cart[P4] = 2
        raw = raw_intent()
        other = copy.deepcopy(raw["requirements"][0])
        other.update(id="r2", constraints=[], fallback=None)
        other["primary"].update(description="Crackers", search_query="Crackers")
        raw["requirements"].append(other)
        s = session(raw, env)
        draft = s.advance()
        s.cancel_requirements({"requirement_ids": ["r1"], "selection_revisions": {"r1": s.choices.requirements["r1"].selection_revision}})
        self.assertEqual(env.cart, {P4: 2})
        self.assertEqual(s.choices.requirements["r2"].selected_product_id, P4)
        with self.assertRaises(ValueError):
            s.answer_recommendation({"recommendation_id": draft["recommendation"]["recommendation_id"], "action": "accept"})
        revised = s.advance()
        self.assertEqual([a["requirement_id"] for a in revised["recommendation"]["assignments"]], ["r2"])

    def test_http_cancellation_is_exclusive_and_survives_signed_resume(self):
        llm = scripted_model(raw_intent())
        with patch("grocery_web.service.build_env", side_effect=lambda *a, **k: environment(event=False)):
            started = interactive_service.start(REQUEST, source="snapshot", llm=llm, signing_secret="x"*40)
            revision = started["requirement_states"][0]["selection_revision"]
            resumed = interactive_service.resume(started["session_token"], llm=llm, signing_secret="x"*40,
                cancellation_answer={"requirement_ids": ["r1"], "selection_revisions": {"r1": revision}})
            self.assertEqual(resumed["requirement_states"][0]["status"], "cancelled")
            self.assertEqual(resumed["recommendation"]["items"], [])


class ReviewContradictionTests(unittest.TestCase):
    def test_supplied_tag_cannot_be_claimed_missing_even_with_valid_name_evidence(self):
        env = environment(event=False)
        p = env.get_product(P1).data
        row = {"product_id": P1, "verdict": "uncertain", "reason": "nut_free missing",
            "evidence": [{"field": "name", "quote": p["name"]}],
            "missing_facts": [{"field": "dietary_tags", "value": "nut_free"}]}
        with self.assertRaises(DiscoveryError):
            ModelDiscovery._validate_reviews({"reviews": [row]}, [p])

    def test_missing_fact_repair_is_bounded_and_never_guesses_a_tag(self):
        env = environment(event=False)
        p = env.get_product(P1).data
        def reply(messages, tools, json_mode):
            b = json.loads(messages[-1]["content"])
            repaired = "previous_error" in b
            return {"content": json.dumps({"reviews": [{"product_id": P1,
                "verdict": "related" if repaired else "uncertain", "reason": "Observed fields",
                "evidence": [{"field": "name", "quote": p["name"]}],
                "missing_facts": [] if repaired else [{"field": "dietary_tags", "value": "nut_free"}]}]})}
        rows = ModelDiscovery(ScriptedLLM(reply)).review(env, {"required_tags": ["nut_free"]}, [p])
        self.assertEqual(rows[0]["verdict"], "related")
        self.assertEqual(env.model_calls, 2)

    def test_supplied_size_cannot_be_reported_as_missing_by_quantity_model(self):
        s = session(env=environment(event=False))
        r = s.choices.requirements["r1"]
        with self.assertRaises(ValueError):
            ModelQuantityInterpreter.validate({**missing({}), "missing_fields": ["raw_size"]}, r, s.env.get_product(P1).data)


if __name__ == "__main__":
    unittest.main()
