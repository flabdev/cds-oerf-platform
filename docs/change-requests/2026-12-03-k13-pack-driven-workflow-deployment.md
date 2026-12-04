# K13 — Pack-driven workflow deployment: change request to the data-stack owner

Date: 2026-12-03
From: Vivek (K13, `feature/domain-pack-workflows`)
To: Data-stack owner (`infra/stacks/data_stack.py`, per `docs/interfaces.md` §12)
Tracker: K13 "Domain-pack workflow deployment" (ADR-044 §3).
Purpose: replace three hardcoded `domains/cold_chain_excursion/...` path literals in
`infra/stacks/data_stack.py` with the pack's own workflow manifest, so a second domain
pack deploys without editing the data stack. No resource, name, output, or export changes.

---

## 1. What changes

`infra/stacks/data_stack.py` builds the cold-chain machine and the reusable engagement
machine. Three path literals name the pack directory directly:

- the workflow-stub `Code.from_asset` root (the pack's `steps/` directory),
- the parent ASL path (`statemachine.asl.json`), and
- the nested engagement ASL path (`engage_party.asl.json`).

This change request asks the data-stack owner to take the two ASL paths from the new
read-only pack registry instead of the literal:

```python
asl_path = workflow_for(COLD_CHAIN_DOMAIN).asl_path()
definition = asl_path.read_text(encoding="utf-8")
...
engagement_asl_path = workflow_for(COLD_CHAIN_DOMAIN).engage_asl_path()
engagement_definition = engagement_asl_path.read_text(encoding="utf-8").replace(...)
```

`workflow_for` and `COLD_CHAIN_DOMAIN` live in `infra/step_functions.py`, which already
holds the fixed step-function names the data stack imports. They read
`domains/cold_chain_excursion/workflow.json` through
`oerf/platform/workflow/registry.py`.

## 2. Why

ADR-044 §3: one state machine and step-handler map per domain pack. The pack manifest now
names its slugs, ASL file, handler map, and metadata. Reading the ASL path from the manifest
removes the last domain literal from the data stack's state-machine block, so K20's second
pack deploys by adding a directory, not by editing the data stack.

## 3. Cold-chain parity (the acceptance bar)

The synthesized main template is **byte-for-byte unchanged** for the cold-chain machine:

- Construct ids stay `ColdChainWorkflowStub`, `OerfColdChainStateMachineRole`,
  `EngagePartyStateMachineRole`, `EngagePartyStateMachine`, `ColdChainStateMachineLogGroup`,
  `OerfColdChainStateMachine`.
- Physical names stay `oerf-cold-chain` / `oerf-engage-party` (and `oerf-dev-*` on dev).
- Outputs stay `ColdChainStateMachineArn` / `EngagePartyStateMachineArn`.
- The same ASL bytes are read (the manifest names the same file); substitutions are unchanged.

Proof: `tests/unit/test_data_stack.py` and `tests/unit/test_statemachine_definition.py` are
unchanged and green; `tests/unit/test_stages.py` (main/dev synth) is unchanged and green.

## 4. Requests to the data-stack owner

1. Confirm the literal-to-registry swap above is acceptable under §12.
2. Confirm the dependency direction is preserved (data stack still references compute Lambda
   ARNs by name; it does not import `compute_stack`).
3. No new cross-stack export is added.

## 5. Not in this change

- No `web/**` change and no incident-read wire change. Desk stage/status/action metadata is
  K18 "Generic desk".
- No `oerf/platform/agent/runtime.py`, cadence-schema, or engagement-message change. Those
  remain K28.
