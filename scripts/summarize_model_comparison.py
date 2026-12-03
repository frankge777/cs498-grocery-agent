#!/usr/bin/env python3
"""Summarize a completed CLI comparison without conflating interaction protocols."""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from statistics import mean

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from grocery_bench.runner import compare_systems  # noqa: E402

LABELS = {"direct_fc": "Direct FC", "react": "ReAct", "ours": "Intent-grounded v1",
          "recommended": "Recommended v2"}


def read_lines(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def summarize_run(directory):
    for ancestor in [directory, *list(directory.parents)[:4]]:
        if (ancestor / "ABORTED.json").exists():
            raise ValueError("This run was aborted; do not turn a partial conditional rate into a comparison")
    agents, all_trials, manifests = [], {}, []
    first_manifest = json.loads((directory / "ours" / "manifest.json").read_text())
    shared = first_manifest.get("agent", {}).get("interaction_protocol") == "shared-shopper-v1"
    scenarios_path = Path(first_manifest["scenarios_path"])
    if not scenarios_path.is_absolute():
        scenarios_path = ROOT / scenarios_path
    scenarios = {s["id"]: s for s in json.loads(scenarios_path.read_text())["scenarios"]}
    for key, label in LABELS.items():
        folder = directory / key
        summary = json.loads((folder / "summary.json").read_text())
        manifest = json.loads((folder / "manifest.json").read_text())
        trials = read_lines(folder / "trials.jsonl")
        logs = {(t["scenario_id"], t["variant"], t["run"]): t
                for t in read_lines(folder / "trajectories.jsonl")}
        scored = [t for t in trials if not t["infra_failure"]]
        failures = []
        dialogue = Counter()
        for trial in trials:
            log = logs[(trial["scenario_id"], trial["variant"], trial["run"])]
            notes = log.get("agent_notes") or {}
            for event in notes.get("interaction_events", []):
                dialogue[event["status"]] += 1
            if not trial["infra_failure"] and not trial["success"]:
                failures.append({
                    "scenario_id": trial["scenario_id"], "variant": trial["variant"],
                    "title": scenarios[trial["scenario_id"]]["title"],
                    "request": scenarios[trial["scenario_id"]]["variants"][trial["variant"]],
                    "context": scenarios[trial["scenario_id"]].get("context", {}),
                    "run": trial["run"], "category": trial["category"],
                    "termination": trial["termination_reason"],
                    "stop_reason": notes.get("stop_reason"),
                    "error": notes.get("error"),
                    "quantity_error": notes.get("quantity_error"),
                    "shopper_error": notes.get("shopper_error"),
                    "quantity_reviews": [
                        {"requirement_id": q.get("requirement_id"),
                         "product_id": q.get("product_id"), "question": q.get("question"),
                         "interpretation": q.get("interpretation")}
                        for q in (notes.get("session") or {}).get("pending_quantity_reviews", [])],
                    "final_cart": trial["final_cart"],
                    "failed_predicates": [p for p in trial["predicates"] if not p["passed"]],
                })
        agents.append({
            "id": key, "label": label,
            "group": "matched_shared" if shared else "separate_interaction" if key == "recommended" else "matched_legacy",
            "successes": sum(t["success"] for t in scored), "n_scored": len(scored),
            "n_trials": len(trials), "n_infra_failures": summary["n_infra_failures"],
            "macro_success": summary["macro_success"], "ci95": summary["macro_success_ci95"],
            "by_variant": summary["success_by_variant"], "by_category": summary["success_by_category"],
            "hard_violation_episodes": sum(t["hard_satisfaction"] < 1 for t in scored),
            "efficiency": summary["efficiency_all"],
            "stop_reasons": dict(Counter(f["stop_reason"] or f["termination"] for f in failures)),
            "dialogue_status_counts": dict(dialogue), "failures": failures,
            "question_count": sum(e.get("tool") == "ask_user" for log in logs.values() for e in log["trajectory"]),
            "unanswered_questions": sum(e.get("shopper_answered") is False for log in logs.values() for e in log["trajectory"]),
            "cancelled_need_count": sum(len((log.get("agent_notes") or {}).get("cancelled_requirements", [])) for log in logs.values()),
            "infrastructure_failures": [{"scenario_id": t["scenario_id"], "variant": t["variant"],
                "error": (t.get("infra_error") or "").splitlines()[-1:]} for t in trials if t["infra_failure"]],
            "summary_path": str(folder / "summary.json"),
            "trajectory_path": str(folder / "trajectories.jsonl"),
        })
        all_trials[key] = scored
        manifests.append(manifest)
    for field in ("catalog_sha256", "scenarios_sha256"):
        values = {m.get(field) for m in manifests}
        if len(values) != 1:
            raise ValueError(f"Dataset provenance differs: {field}")
    model_settings = [m["agent"]["llm"] for m in manifests]
    if any(s != model_settings[0] for s in model_settings[1:]):
        raise ValueError("Model settings differ between systems")
    common_source_hashes = [m["agent"]["code_sha256"] for m in manifests]
    if any(h != common_source_hashes[0] for h in common_source_hashes[1:]):
        raise ValueError("Source hashes differ between systems")
    if shared:
        for field in ("shared_shopper_sha256", "environment_limits", "interaction_protocol"):
            if any(m["agent"].get(field) != manifests[0]["agent"].get(field) for m in manifests):
                raise ValueError(f"Shared protocol settings differ: {field}")
    pairs = []
    comparisons = ([("recommended", b) for b in ("react", "ours", "direct_fc")]
                   if shared else [("ours", b) for b in ("react", "direct_fc")])
    for controller, opponent in comparisons:
        a, b = all_trials[controller], all_trials[opponent]
        keys_a = {(t["scenario_id"], t["variant"], t["run"]) for t in a}
        keys_b = {(t["scenario_id"], t["variant"], t["run"]) for t in b}
        paired_keys = keys_a & keys_b
        a = [t for t in a if (t["scenario_id"], t["variant"], t["run"]) in paired_keys]
        b = [t for t in b if (t["scenario_id"], t["variant"], t["run"]) in paired_keys]
        pairs.append({"a": controller, "b": opponent, "n_paired_instances": len(paired_keys),
                      **compare_systems(a, b)})
    attempts_path = directory / "attempts.jsonl"
    attempts = read_lines(attempts_path) if attempts_path.exists() else []
    return {
        "model": model_settings[0], "dataset": "Kroger frozen main development set",
        "interaction_protocol": first_manifest["agent"].get("interaction_protocol", "legacy-separate"),
        "source_directory": str(directory), "total_trials": sum(a["n_trials"] for a in agents),
        "runs_per_instance": manifests[0]["agent"]["runs"],
        "agents": agents, "matched_comparisons": pairs,
        "attempts_audit": {
            "path": str(attempts_path) if attempts else None,
            "total_attempts": len(attempts) if attempts else sum(a["n_trials"] for a in agents),
            "infrastructure_retries": sum(t.get("attempt", 0) > 0 for t in attempts),
            "retry_policy": "Only provider failures; first scored result retained; never retry scored task/model failures",
            "model_calls_all_attempts": sum(t["model_calls"] for t in attempts) if attempts else None,
        },
        "limitations": [
            "Current development tasks; not a held-out evaluation.",
            ("All methods share shopper capabilities and policies; controllers retain their different phases and internal turn limits."
             if first_manifest["agent"].get("interaction_protocol") == "shared-shopper-v1" else
             "Recommended v2 has extra quantity dialogue and basket confirmation; its raw rate is not a controlled comparison against ReAct."),
            "One run per instance does not measure run-to-run reliability.",
            "CLI JSON action emulation, not native API function calling. API dollar cost is unavailable.",
            "Hard-constraint violations are measured at the final cart, not at every intermediate step.",
            "Wall time includes CLI transport and differing execution concurrency; it is not a controlled latency benchmark.",
            "Confidence intervals resample entire scenarios; paired comparisons exclude infrastructure failures on either side.",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = summarize_run(args.run_dir)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"total_trials": result["total_trials"],
                      "agents": [{k: a[k] for k in ("id", "successes", "n_scored", "n_infra_failures", "stop_reasons")}
                                 for a in result["agents"]],
                      "matched_comparisons": result["matched_comparisons"]}, indent=2))


if __name__ == "__main__":
    main()
