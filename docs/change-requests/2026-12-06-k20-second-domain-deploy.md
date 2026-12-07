# K20 — Second domain pack deploy: change request to the data-stack owner

Date: 2026-12-06
From: Vivek (K20, `feature/domain-building-fire-alert`)
To: Data-stack owner (`infra/stacks/data_stack.py`, per `docs/interfaces.md` §12)
Tracker: K20 "Second domain: building fire alert" (ADR-044 §3).
Purpose: deploy a second state machine (and its step functions) from a second
domain pack, so `building_fire_alert` runs beside cold chain. Cold-chain
resources stay byte-for-byte identical.

---

## 1. What changes

`infra/stacks/data_stack.py` currently builds one state machine from
`workflow_for(COLD_CHAIN_DOMAIN)`. K20 asks it to iterate every pack that ships
a workflow manifest and create one state machine per pack:

- Cold chain: construct ids, physical name (`stage.res("cold-chain")`), log
  group, role, outputs (`ColdChainStateMachineArn`, `EngagePartyStateMachineArn`)
  are **unchanged**.
- Building fire alert: a new machine with construct id
  `OerfBuildingFireStateMachine`, physical name `stage.res("building-fire")`, its
  own log group and role, and a new output `BuildingFireStateMachineArn`.
- The reusable `EngagePartyStateMachine` stays shared; the fire machine
  references it the same way cold chain does (via `__ENGAGE_PARTY_ARN__`).
- `OerfComputeStack` sets a new `STATE_MACHINE_ARNS` env var on `oerf-ingest`:
  a JSON object `{domain_id: state_machine_arn}` covering both packs.
  `STATE_MACHINE_ARN` (cold chain) is unchanged and remains the default.

## 2. Why

ADR-044 §3: one state machine per domain pack. K13 made the ASL paths and
handler maps pack-driven; K20 adds the second pack, so the data stack must stop
naming the cold-chain pack directly.

## 3. Cold-chain parity (the acceptance bar)

- Construct ids, physical names, outputs, exports, and the ASL bytes are
  unchanged. `tests/unit/test_data_stack.py` keeps its cold-chain assertions.
- No new flag-dependent cross-stack export (ADR-037 §6).
- The data stack still references compute Lambda ARNs by name; it does not
  import `compute_stack`.

## 4. Requests to the data-stack owner

1. Confirm iterating `registered_domains()` for state machines is acceptable
   under §12.
2. Confirm the cold-chain ids/names/outputs are preserved exactly.
3. Confirm the new `BuildingFireStateMachineArn` output and the `STATE_MACHINE_ARNS`
   ingest env var are acceptable.

## 5. Not in this change

- No `web/**`, `api/action_handler.py`, or `report/` change.
- No removal of remaining cold-chain runtime literals (K28).
- No Amazon Location travel time (K14 left it optional).
