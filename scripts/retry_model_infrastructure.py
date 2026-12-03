#!/usr/bin/env python3
"""Retry only excluded infrastructure failures, preserving every prior attempt.

This never retries a scored shopping/model failure and never selects a best
score. Intended for the single-run CLI experiment; prompts and settings stay
the same, while lower concurrency avoids transport contention.
"""
import argparse
import hashlib
import json
import shutil
import sys
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))
from scripts.run_llm_experiments import CheckedOutputAgent, factories  # noqa: E402
from grocery_agent.llm import create_llm  # noqa: E402
from grocery_agent.shopper_protocol import SharedShopper, SharedProtocolAgent, SharedProtocolLLM  # noqa: E402
from grocery_agent.simulated_user import ScriptedQuantityUser, ScriptedBasketUser  # noqa: E402
from grocery_bench import load_catalog, load_scenarios  # noqa: E402
from grocery_bench.data import iter_instances  # noqa: E402
from grocery_bench.evaluator import evaluate  # noqa: E402
from grocery_bench.runner import _run_episode, write_outputs  # noqa: E402


def lines(path):
    return [json.loads(s) for s in path.read_text().splitlines() if s.strip()]


def key(trial):
    return trial["scenario_id"], trial["variant"], trial["run"]


def resolve(path):
    path = Path(path)
    return path if path.is_absolute() else ROOT / path


def decode_completed_reconnections(parse, result, env=None):
    """The installed CLI may reconnect and still complete successfully.

    Ignore ONLY the observed retry notification, and only after a successful
    completed turn. All other fatal events, external actions and invalid JSON
    continue through the original strict decoder.
    """
    try:
        events = [json.loads(s) for s in result.stdout.splitlines() if s.strip()]
    except (ValueError, TypeError):
        return parse(result, env)
    if not result.returncode and sum(e.get("type") == "turn.completed" for e in events) == 1:
        retry_events = [e for e in events if e.get("type") == "error"
                        and isinstance(e.get("message"), str) and e["message"].startswith("Reconnecting... ")]
        if retry_events:
            if isinstance(getattr(env, "trajectory", None), list):
                env.trajectory.append({"step": len(env.trajectory), "tool": None,
                                       "event": "cli_reconnect_then_completed", "count": len(retry_events)})
            result = SimpleNamespace(stdout="\n".join(json.dumps(e) for e in events if e not in retry_events),
                                     stderr=result.stderr, returncode=result.returncode)
    return parse(result, env)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--attempts", type=int, default=2)
    parser.add_argument("--agents", nargs="+", choices=["direct_fc", "react", "ours", "recommended"],
                        default=["direct_fc", "react", "ours", "recommended"])
    parser.add_argument("--parser-repair", type=Path,
                        help="Audited before/after SHA256 for a transport-decoder-only fix")
    args = parser.parse_args()
    repair = json.loads(args.parser_repair.read_text()) if args.parser_repair else None
    labels = args.agents
    ledger = []
    for name in labels:
        folder = args.run_dir / name
        # Later systems may still be running; never touch their output until
        # their manifest exists. Completed earlier systems can be recovered now.
        if not (folder / "manifest.json").is_file():
            raise ValueError(f"Original system has not completed yet: {name}")
        archive = folder / "initial_attempt"
        if archive.exists():
            raise ValueError(f"Prior retry archive already exists: {archive}")
        archive.mkdir()
        for filename in ("manifest.json", "summary.json", "trials.jsonl", "trajectories.jsonl"):
            shutil.copy2(folder / filename, archive / filename)
        manifest = json.loads((folder / "manifest.json").read_text())
        meta = manifest["agent"]
        if meta["runs"] != 1:
            raise ValueError("This retry runner supports exactly one run per instance")
        for source, digest in meta["code_sha256"].items():
            actual = hashlib.sha256((ROOT / source).read_bytes()).hexdigest()
            repaired = (repair and source == "src/grocery_agent/codex_llm.py" == repair["file"]
                        and digest == repair["before_sha256"] and actual == repair["after_sha256"])
            if actual != digest and not repaired:
                raise ValueError(f"Experiment source changed: {source}")
        if repair:
            meta["transport_parser_repair"] = repair
        catalog_path, scenario_path = resolve(manifest["catalog_path"]), resolve(manifest["scenarios_path"])
        for source, field in ((catalog_path, "catalog_sha256"), (scenario_path, "scenarios_sha256")):
            if hashlib.sha256(source.read_bytes()).hexdigest() != manifest[field]:
                raise ValueError(f"Frozen data changed: {source}")
        catalog = load_catalog(catalog_path)
        scenarios = load_scenarios(scenario_path)
        by_scenario = {s.id: s for s in scenarios}
        instances = {(i.scenario.id, i.variant): i for i in iter_instances(scenarios)}
        llm = create_llm("codex-json", model=meta["llm"]["model"], reasoning_effort=meta["llm"]["reasoning_effort"],
                         codex_http=meta["llm"].get("response_transport") == "websockets_disabled_by_cli_config")
        shared_shopper = None
        if meta.get("shared_shopper_path"):
            profile_path = resolve(meta["shared_shopper_path"])
            if hashlib.sha256(profile_path.read_bytes()).hexdigest() != meta["shared_shopper_sha256"]:
                raise ValueError("Shared shopper policy changed")
            shared_shopper = SharedShopper.load(profile_path)
            llm = SharedProtocolLLM(llm)
        if llm.describe() != meta["llm"]:
            raise ValueError("Model transport settings changed")
        transport = llm.llm if shared_shopper else llm
        original_parse = transport._parse
        transport._parse = lambda result, env=None, parse=original_parse: decode_completed_reconnections(parse, result, env)
        meta["transport_reconnection_handling"] = {
            "require": "exit=0, exactly one completed turn, valid JSON, no external actions",
            "ignore_only": "Reconnecting... retry notices before the successful completion",
            "other_fatal_errors": "still rejected"}
        quantity = ScriptedQuantityUser.load(resolve(meta["user_profiles_path"])) if meta.get("user_profiles_path") else None
        basket = ScriptedBasketUser.load(resolve(meta["basket_profiles_path"])) if meta.get("basket_profiles_path") else ScriptedBasketUser()
        make = factories(llm, quantity_user=quantity, basket_user=basket)[name]
        factory = lambda make=make: CheckedOutputAgent(SharedProtocolAgent(make(), shared_shopper) if shared_shopper else make())
        trajectories = {key(t): t for t in lines(folder / "trajectories.jsonl")}
        trials = [{**t, "trajectory": trajectories[key(t)]["trajectory"],
                   "agent_notes": trajectories[key(t)].get("agent_notes")} for t in lines(folder / "trials.jsonl")]
        for t in trials:
            ledger.append({"system": name, "attempt": 0, **t})
        for attempt in range(1, args.attempts + 1):
            pending = [(idx, t) for idx, t in enumerate(trials) if t["infra_failure"]]
            if not pending:
                break
            print(f"{name}: retry attempt {attempt}, {len(pending)} infrastructure-only cases", flush=True)

            def one(entry):
                idx, old = entry
                return idx, _run_episode(factory, catalog, instances[(old["scenario_id"], old["variant"])], old["run"],
                                         meta.get("environment_limits"))

            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                jobs = [pool.submit(one, item) for item in pending]
                for future in as_completed(jobs):
                    idx, trial = future.result()
                    if name == "recommended":
                        draft = (trial.get("agent_notes") or {}).get("first_recommendation")
                        trial["initial_recommendation_goal_success"] = (
                            evaluate(replace(by_scenario[trial["scenario_id"]], interactions=[]), trial["variant"],
                                     draft["cart"], catalog, unavailable=set(draft["unavailable"])).success if draft else None)
                    trial["infrastructure_attempts"] = attempt + 1
                    ledger.append({"system": name, "attempt": attempt, **trial})
                    trials[idx] = trial
                    print(json.dumps({"system": name, "scenario": trial["scenario_id"], "variant": trial["variant"],
                                      "success": trial["success"], "infra_failure": trial["infra_failure"]}), flush=True)
            # Save after each complete retry wave; never overwrite the original archive.
            meta["infrastructure_retry_policy"] = {"workers": args.workers, "max_retries": args.attempts,
                "only": "infra_failure=true; scored model/task failures never retried",
                "selection": "first non-infrastructure result, never best-of",
                "original_archive": str(archive), "ledger": str(args.run_dir / "attempts.jsonl")}
            write_outputs(trials, folder, agent_meta=meta, catalog_path=catalog_path, scenarios_path=scenario_path)
            with (args.run_dir / "attempts.jsonl").open("w") as handle:
                for item in ledger:
                    handle.write(json.dumps(item) + "\n")
        print(json.dumps({"system": name, "remaining_infra_failures": sum(t["infra_failure"] for t in trials)}), flush=True)
        meta["retry_runner_sha256"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        write_outputs(trials, folder, agent_meta=meta, catalog_path=catalog_path, scenarios_path=scenario_path)
    with (args.run_dir / "attempts.jsonl").open("w") as handle:
        for item in ledger:
            handle.write(json.dumps(item) + "\n")


if __name__ == "__main__":
    main()
