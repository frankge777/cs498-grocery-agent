#!/usr/bin/env python3
"""Latest-only report: never turn a partial conditional rate into a full score."""
import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def summarize(folder):
    manifest = json.loads((folder / "manifest.json").read_text())
    meta = manifest["agent"]
    path = Path(manifest["scenarios_path"])
    if not path.is_absolute():
        path = ROOT / path
    scenarios = {s["id"]: s for s in json.loads(path.read_text())["scenarios"]}
    trials = [json.loads(s) for s in (folder / "trials.jsonl").read_text().splitlines()]
    logs = {(t["scenario_id"], t["variant"], t["run"]): t for t in
            map(json.loads, (folder / "trajectories.jsonl").read_text().splitlines())}
    expected = len(meta["scenarios"]) * len(meta["variants"]) * meta["runs"]
    scored = [t for t in trials if not t["infra_failure"]]
    outcomes = []
    for t in trials:
        notes = logs[(t["scenario_id"], t["variant"], t["run"])].get("agent_notes") or {}
        outcomes.append({"scenario_id": t["scenario_id"], "variant": t["variant"],
            "category": t["category"], "request": scenarios[t["scenario_id"]]["variants"][t["variant"]],
            "outcome": "unscored_infrastructure" if t["infra_failure"] else "success" if t["success"] else "unfinished",
            "stop_reason": notes.get("stop_reason") or t["termination_reason"],
            "detail": notes.get("shopper_error") or notes.get("quantity_error") or notes.get("error"),
            "final_cart": t["final_cart"], "model_calls": t["model_calls"],
            "questions": sum(e.get("tool") == "ask_user" for e in logs[(t["scenario_id"], t["variant"], t["run"])]["trajectory"]),
            "failed_predicates": [p for p in t["predicates"] if not p["passed"]],
            "infrastructure_error": (t.get("infra_error") or "").splitlines()[-1:]})
    complete = len(scored) == expected and meta.get("run_state") != "aborted_provider_circuit"
    return {"scope": "latest v2 only; no Direct FC, ReAct or v1 executed in this run",
        "model": meta["llm"], "interaction_protocol": meta.get("interaction_protocol"),
        "source_directory": str(folder.resolve()), "expected_trials": expected,
        "attempted_trials": len(trials), "scored_trials": len(scored),
        "unscored_infrastructure": sum(t["infra_failure"] for t in trials),
        "not_attempted": expected-len(trials), "successes": sum(t["success"] for t in scored),
        "unfinished": sum(not t["success"] for t in scored),
        "full_run_complete": complete,
        "full_goal_success_rate": sum(t["success"] for t in scored)/expected if complete else None,
        "final_hard_violation_episodes": sum(t["hard_satisfaction"] < 1 for t in scored),
        "original_goals_unchanged": True, "development_set": True,
        "question_necessity_assessed": False,
        "legacy_unnecessary_clarification_metric_valid_for_shared_questions": False,
        "note": "One run per instance, changed interaction protocol. Not a controlled before/after improvement or held-out result. Unanswered questions remain unfinished; unknown merchant facts remain unknown.",
        "trials": outcomes}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = summarize(args.run_dir)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n")
    print(json.dumps({k:v for k,v in result.items() if k!="trials"},ensure_ascii=False,indent=2))


if __name__ == "__main__":
    main()
