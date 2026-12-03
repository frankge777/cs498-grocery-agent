# Shared shopper protocol v1

This is an opt-in **development** evaluation protocol, not held-out evidence.
The original Kroger catalog, 60 task instances, scoring predicates, original
quantity profiles and prior results remain unchanged. New explicit shopper
preferences live in `benchmark/shopper_protocol_v1_kroger.json`. They must not
contain evaluator selectors, allowed UPCs or reference carts.

## Common capabilities and fairness

Run all controllers with `--interaction-protocol shared-v1`. A common LLM
wrapper offers the same extended `ask_user` schema to every controller. The
environment uses the same responder for typed quantity questions, quantity
interpretation decisions, uncertain candidate review, product choices, basket
confirmation and substitution permission. Plain quantity questions are also
answered with the original target dimension, without guessing package counts.
Old unstructured tools and the `--interaction-protocol legacy` entry point are
retained. No baseline is forced through the v2 recommendation state machine.

Private intentions are matched to the public need text and bound per episode
to its requirement ID after the first unique match. A changed UPC/name does not
erase that intention. Explicit profile aliases provide a bounded compatibility
fallback; this scripted shopper is not a universal language model. Ambiguous,
unmatched and unsupported intentions remain unanswered. Profiles are never
attached to model prompts; only answers to actual questions are returned.

All methods share environment model/tool/time caps. Internal controller turn
limits remain part of their designs, including Direct FC's two model turns.
Merchant reads performed by the shopper for package arithmetic are currently
included in environment tool counts. This is not a controlled latency benchmark.

## Acceptance is a shopping decision, not a merchant fact

The new development shopper explicitly accepts an unknown OUTER packaging form
for a displayed product only when `missing_fields=["packaging_form"]`, no actual
conflict is reported, and the independent quantity intention can be satisfied.
This preference is exposed through the same tool to all methods. It changes the
interaction protocol; it is not an assertion that a product is bagged/canned.
Unknown labels, allergens, contents, incompatible units, semantic conflicts and
absent preferences never receive automatic consent. Dietary/budget constraints
are not waived by accepting an item or draft.

The interpreter returns structured `missing_fields` / `conflict_types`.
Candidate reviewers return `missing_facts`, e.g. a missing field or a specific
tag. The program rejects absence claims contradicted by supplied fields and
allows one bounded repair. Unstructured prose is not independently proven by
this check; it does not guarantee arbitrary semantic correctness.

The v2 benchmark driver now resumes candidate and quantity review through the
common environment responder. Unsupported shopper policy is explicitly logged
as `shopper_policy_unavailable`; the unfinished trial stays in the completion
denominator. Format errors and tool/model/time caps also remain scored failures.
Only provider/transport failures qualify for infrastructure retries, with the
first scored result retained and every attempt archived.

## Cancellation contract

`/api/agent/interactive/resume` accepts exactly one answer kind. Cancellation:

```json
{"session_token":"<latest>","cancellation_answer":{
  "requirement_ids":["r1"],"selection_revisions":{"r1":2}
}}
```

A pending quantity review or candidate review can also answer
`action=cancel_requirement` with its current question/review ID. Cancellation
records a user revision, marks only those needs `cancelled`, invalidates the
old basket approval, filters their pending questions and survives checkpoint
restore. It does not mark the original need fulfilled. Existing cart items
follow the original keep/remove policy; cancellation alone is not removal
consent. Cart reductions happen only after accepting the new target basket.
Cancelled needs cannot be reopened by ordinary reconsider/replacement actions;
a new explicit shopping request is required.

A completed cancelled session reports `completion_scope=revised_user_target`
and a cancellation history. The frozen evaluator still scores the ORIGINAL
needs, so cancellation is not a shortcut to a higher original completion rate.
`revised_target_verified` in agent notes checks the revised local target only;
it is not a baseline-comparable or independent preference-satisfaction score.
Signed stateless tokens still do not provide database-backed cross-token replay
protection. No frontend cancellation controls or real account cart transaction
changes are included.

## Controlled cases and model experiment

`benchmark/interaction_contracts_v1.json` adds synthetic, explicitly labeled
fixtures: accept unknown outer form, continue searching, cancel one need,
reject a genuine bottles/cans conflict, reject unknown dietary facts and
convert twelve eggs into two six-count packs. They are protocol regression
tests, not real Kroger products or model accuracy results.

```bash
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -q
.venv/bin/python scripts/run_llm_experiments.py \
  --provider codex-json --model gpt-5.6-luna --reasoning-effort low \
  --dataset kroger --agents direct_fc react ours recommended \
  --interaction-protocol shared-v1 --runs 1 --workers 4 \
  --output-root results/shared_new_run
```

Outputs are separated under `shared-shopper-v1/`; manifests include shopper
policy hashes, source hashes and common environment caps. Preserve old 53/60
results. Run all methods, not only repaired failures. Report original-goal
completion, final constraint violations, unanswered decisions/cap stops, model
calls and questions separately. Acceptance preferences and this development
catalog are not evidence of unseen-category generalization or real user
satisfaction. A separately authored and frozen unseen-task set is still needed
for that claim.

The legacy `unnecessary_clarifications` field classifies unrecognized topic IDs;
it is not a validated necessity metric for the new typed decisions. Do not use
it to claim all packaging/quantity questions were unnecessary. Report counts of
actual ask_user requests, unanswered decisions and stop reasons instead.

The current user-requested run excludes all baselines:

```bash
.venv/bin/python scripts/run_llm_experiments.py \
  --provider codex-json --codex-http --model gpt-5.6-luna --reasoning-effort low \
  --dataset kroger --agents recommended --interaction-protocol shared-v1 \
  --runs 1 --workers 2 --progress-every 1 --infra-failure-cap 4 \
  --output-root results/luna_shared_20261203/latest_only
```

## Transport diagnostic

The initial full CLI run was aborted after Direct FC received only 14 scored
results and 46 provider timeouts. Its conditional 100% is not a full benchmark
score. `results/luna_shared_20261203/main/ABORTED.json` records the stop; pilot
and timeout probes are separate and must not be merged with formal results.

An opt-in `--codex-http` flag adds the official CLI override
`model_providers.openai.supports_websockets=false` for that subprocess only.
It keeps normal CLI authentication, the same model and isolated inference
instructions, without editing global settings. Its metadata is separately
versioned as `codex-json-actions-v4-http`. A short probe succeeding does not
establish sustained connectivity or repair task failures.

Configuration source: [official provider configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference).
