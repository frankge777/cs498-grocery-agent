"""Bound outstanding provider requests; stop an unhealthy run without ranking it."""
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED

from grocery_bench.data import iter_instances
from grocery_bench.runner import _run_episode


def run_bounded_trials(factory, scenarios, variants, runs, catalog, limits,
                       workers, infrastructure_cap, progress=None):
    if infrastructure_cap < 1 or workers < 1:
        raise ValueError("Positive infrastructure cap and workers required")
    jobs = [(i, r) for i in iter_instances(scenarios, tuple(variants)) for r in range(1, runs + 1)]
    next_index, failures, results = 0, 0, {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = {}

        def fill():
            nonlocal next_index
            while len(pending) < workers and next_index < len(jobs) and failures < infrastructure_cap:
                index = next_index
                instance, run = jobs[index]
                pending[pool.submit(_run_episode, factory, catalog, instance, run, limits)] = index
                next_index += 1

        fill()
        while pending:
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                index = pending.pop(future)
                result = future.result()
                results[index] = result
                failures += bool(result["infra_failure"])
                if progress:
                    progress(len(results), len(jobs))
            fill()
    return [results[i] for i in sorted(results)], failures >= infrastructure_cap and next_index < len(jobs)
