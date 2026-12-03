"""Opt-in shared shopper protocol; no evaluator goals or reference carts.

Policies are independently authored shopper intentions. Unknown merchant facts
remain unknown. All controllers get the same ask_user schema and responder.
"""
import copy
import json

from grocery_bench.environment import Observation
from grocery_bench.tools import SHARED_ASK_USER_SPEC
from .simulated_user import ScriptedQuantityUser, QuantityAnswerUnavailable

PROTOCOL = "shared-shopper-v1"


class ShopperUnavailable(ValueError):
    pass


class SharedShopper:
    def __init__(self, data):
        if data.get("protocol") != PROTOCOL:
            raise ValueError("Unsupported shopper protocol")
        for rows in data.get("profiles", {}).values():
            for row in rows:
                if set(row) - {"profile_id", "words", "aliases", "exclude_words", "measure", "min", "max",
                               "unknown_packaging", "substitution_scope"}:
                    raise ValueError("Shopper profiles cannot contain product selectors or evaluator goals")
                if (not isinstance(row.get("words"), list) or not row["words"]
                        or not all(isinstance(w, str) and w for w in row["words"])
                        or isinstance(row.get("min"), bool) or not isinstance(row.get("min"), int)
                        or row["min"] < 1 or isinstance(row.get("max"), bool)
                        or not isinstance(row.get("max"), int) or row["max"] < row["min"]
                        or row.get("measure") not in {"units", "count", "volume_ml", "weight_g"}):
                    raise ValueError("Invalid independently specified shopper target")
        self.data = copy.deepcopy(data)
        self.quantity_user = ScriptedQuantityUser(self.data.get("profiles", {}))

    @classmethod
    def load(cls, path):
        return cls(json.loads(path.read_text()))

    def _profile(self, env, q):
        scenario_id = env.observation()["scenario_id"]
        rows = self.quantity_user.match_profiles(scenario_id, q)
        # Bind on the first unambiguous public need, then retain that private
        # intention when the selected UPC/name changes. Bindings are per-env,
        # never global across concurrent trials and never supplied to the LLM.
        bindings = getattr(env, "_shopper_need_bindings", None)
        if bindings is None:
            env._shopper_need_bindings = bindings = {}
        rid = q.get("requirement_id")
        if rid and rid != "shopper_need" and rid in bindings:
            bound = bindings[rid]
            if rows and (len(rows) != 1 or rows[0] != bound):
                raise ShopperUnavailable("Question conflicts with the bound shopper need")
            return bound
        if len(rows) != 1:
            raise ShopperUnavailable("No unique independently specified shopper need")
        if rid and rid != "shopper_need":
            bindings[rid] = rows[0]
        return rows[0]

    @staticmethod
    def _product(env, pid):
        if not isinstance(pid, str):
            raise ShopperUnavailable("Specify the displayed product ID")
        result = env.get_product(pid)
        if not result.ok:
            raise ShopperUnavailable("Displayed product cannot be read")
        return result.data

    def _quantity(self, env, q):
        p = self._product(env, q.get("product_id") or (q.get("product") or {}).get("id"))
        question = {**q, "kind": "quantity", "product_id": p["id"], "product_name": p["name"]}
        row = self._profile(env, question)
        return self.quantity_user.answer_target(env.observation()["scenario_id"], question, env,
                                                (row["measure"], row["min"], row["max"]))[0]

    def decide(self, env, q):
        if not isinstance(q, dict):
            raise ShopperUnavailable("Invalid structured question")
        kind = q.get("kind")
        if kind == "quantity":
            return self._quantity(env, q)
        if kind == "quantity_review":
            p = self._product(env, q.get("product_id") or (q.get("product") or {}).get("id"))
            q = {**q, "product_id": p["id"], "product_name": p["name"]}
            row = self._profile(env, q)
            interpretation = q.get("interpretation") or {}
            missing = interpretation.get("missing_fields", [])
            # Explicit policy covers ONLY unknown outer form, never unknown
            # contents/allergens, an actual bottles/cans conflict, or bad facts.
            if (interpretation.get("status") != "insufficient_product_data"
                    or missing != ["packaging_form"] or interpretation.get("conflict_types")
                    or p.get("packaging_form") not in (None, "", "unknown")):
                raise ShopperUnavailable("No shopper authorization for this interpretation change")
            action = row.get("unknown_packaging", "unavailable")
            if action == "cancel":
                return {"question_id": q["question_id"], "action": "cancel_requirement"}
            if action == "continue_search":
                return {"question_id": q["question_id"], "action": "replace"}
            if action != "accept_displayed":
                raise ShopperUnavailable("Shopper has no unknown-packaging preference")
            answer = self._quantity(env, q)
            return {"question_id": q["question_id"], "action": "confirm_selected_package_count",
                    "amount": answer["amount"], "acknowledge_product_change": True}
        if kind in {"candidate_review", "product_choice"}:
            row = self._profile(env, q)
            if kind == "candidate_review" and row.get("unknown_packaging") == "cancel":
                return {"review_id": q["review_id"], "action": "cancel_requirement"}
            choices = []
            for offered in q.get("options", []):
                p = self._product(env, offered.get("product_id") or offered.get("id"))
                if not p.get("in_stock") or p.get("price_cents", 0) <= 0:
                    continue
                if kind == "candidate_review":
                    review = offered.get("review") or {}
                    missing = review.get("missing_facts", [])
                    if (review.get("verdict") != "uncertain" or not missing
                            or any(f != {"field": "packaging_form"} for f in missing)
                            or row.get("unknown_packaging") != "accept_displayed"):
                        continue
                choices.append((p["price_cents"], p["id"], offered))
            if not choices:
                raise ShopperUnavailable("No offered option covered by the shopper's explicit policy")
            _, pid, offered = min(choices, key=lambda x: x[:2])
            if kind == "product_choice":
                return {"decision_id": q["decision_id"], "selected_option_id": offered["option_id"]}
            return {"review_id": q["review_id"], "selected_product_id": pid,
                    "accept_unknown_packaging": True}
        if kind == "basket_confirmation":
            if self.data.get("basket_confirmation") != "accept_displayed":
                raise ShopperUnavailable("No independent basket acceptance policy")
            return {"recommendation_id": q["recommendation_id"], "action": "accept"}
        if kind == "substitution_permission":
            row = self._profile(env, q)
            scope = row.get("substitution_scope")
            if not isinstance(scope, str) or not scope.strip():
                raise ShopperUnavailable("No independent substitution authorization")
            return {"question_id": q["question_id"], "action": "allow_scope", "scope": scope}
        raise ShopperUnavailable("Unsupported interaction kind")

    def respond(self, env, question, interaction):
        q = {"question_id": f"ask_{env.tool_calls}", "requirement_id": "shopper_need", **interaction}
        try:
            answer = self.decide(env, q)
        except (ShopperUnavailable, QuantityAnswerUnavailable, KeyError, TypeError) as error:
            return Observation(True, str(error), {"protocol": PROTOCOL, "answered": False,
                "reason": str(error), "classification": "shopper_policy_unavailable"})
        return Observation(True, json.dumps(answer), {"protocol": PROTOCOL,
            "answered": True, "answer": answer, "merchant_facts_changed": False,
            "constraints_unchanged": True})

    def respond_text(self, env, question):
        """Legacy controllers may ask a plain quantity question before a UPC.

        Reply with the shopper's ORIGINAL target dimension, never interpret it
        as package count without a selected package. Other ambiguity stays open.
        """
        lower = question.casefold()
        if not any(phrase in lower for phrase in ("how many", "how much", "quantity", "number of")):
            return None
        try:
            row = self._profile(env, {"requirement_text": question})
        except ShopperUnavailable:
            return None
        amount = str(row["min"]) if row["min"] == row["max"] else f"{row['min']} to {row['max']}"
        unit = {"units": "packages", "count": "individual items", "weight_g": "grams", "volume_ml": "milliliters"}[row["measure"]]
        text = f"My target for this need is {amount} {unit} in total; retain the other original requirements."
        return Observation(True, text, {"protocol": PROTOCOL, "answered": True, "answer": text,
                                       "merchant_facts_changed": False, "constraints_unchanged": True})


class SharedProtocolLLM:
    """Same capability disclosure for every controller; no private profiles."""
    def __init__(self, llm):
        self.llm = llm

    def describe(self):
        return {**self.llm.describe(), "shopper_protocol": PROTOCOL}

    def chat(self, messages, tools=None, **kwargs):
        if tools:
            tools = [copy.deepcopy(SHARED_ASK_USER_SPEC) if t["name"] == "ask_user" else t for t in tools]
        return self.llm.chat(messages, tools=tools, **kwargs)


class SharedProtocolAgent:
    def __init__(self, agent, shopper):
        self.agent, self.shopper = agent, shopper
        self.name, self.notes = agent.name, agent.notes
        self.notes["interaction_protocol"] = PROTOCOL

    def run(self, env):
        env.shopper_protocol = self.shopper
        try:
            self.agent.run(env)
        finally:
            self.notes["shared_dialogue"] = [e for e in env.trajectory if e.get("tool") == "ask_user"]
            self.notes["shopper_unavailable_count"] = sum(
                e.get("shopper_answered") is False for e in self.notes["shared_dialogue"])
