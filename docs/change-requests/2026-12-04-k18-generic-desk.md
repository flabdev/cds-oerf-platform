# K18 — Generic desk: change request to the interface owner

Date: 2026-12-04
From: Vivek (K18, `feature/generic-desk`)
To: Interface owner (`docs/interfaces.md` §7.1, Ananda / OERF-304)
Tracker: K18 "Generic desk" (audit C-04, HC-051–053/055/088).
Purpose: add one tenant-scoped read, `GET /desk/metadata`, on the OerfApiStack REST API so
the desk renders labels, units, stage names, and the settings form from the active domain
pack instead of bundled cold-chain tables. `docs/interfaces.md` moves to **v1.71** in this
branch.

---

## 1. What changes

A new authenticated route on the REST dashboard handler:

```json
GET /desk/metadata
```

Response (200):

```json
{
  "domain": "cold_chain_excursion",
  "pack": { "id": "cold_chain_excursion", "desk": { "labels": { ... }, "units": { ... } }, "report": { ... } },
  "desk": {
    "labels": { "product": "Shipment", "product_plural": "Shipments", "resource_plural": "Facilities", "temperature": "Temperature", "range": "Safe range", "allowance": "Excursion allowance", "desk": "Excursion desk" },
    "units": { "temperature": "°C", "time": "min" },
    "stages": [ { "id": "detect", "label": "Detect" }, ... ],
    "states": { "OPEN": { "label": "Open", "tone": "neutral", "stage": "detect" }, ... }
  },
  "schema": { "type": "object", "properties": { ... } },
  "settings": { "product_profiles": [ ... ] }
}
```

Errors: `403 tenant_required` (no claim tenant), `404 domain_not_subscribed` (empty
`META.domains`), `503 configuration_invalid` (bad pack/schema/config).

`desk.labels` and `desk.units` come from the pack's `pack.json` `desk` block. `desk.stages`
and `desk.states` come from the K13 workflow registry (`oerf/platform/workflow/registry.py`),
so stage/status label + tone + stage are defined once, in `domains/<pack>/workflow.json`.

## 2. Why

`docs/interfaces.md` §7.1 lists only `GET /incidents` and `GET /incidents/{id}`. The desk
cannot read pack labels/units/status from those, so it bundled cold-chain tables
(`web/src/states.js`) and 2–8 °C copy. This read is the contract that removes them. Adding a
route is a wire-contract change, which is why this is a change request and a version bump,
not a silent edit.

## 3. Cold-chain parity

- `state` and `stage` on incident reads are unchanged. The desk still renders the same
  labels/tones for cold-chain because the pack reproduces the previous tables exactly.
- No existing route, response field, or status code changes.
- Temperature stays Celsius on the wire; only the desk converts for display.

## 4. Request to the interface owner

1. Confirm `GET /desk/metadata` and its response shape are acceptable as v1.71 of §7.1.
2. Confirm `desk.states` (label/tone/stage) is the right place for status metadata, or point
   it at an existing section.
3. Confirm no cross-stack export changes are implied (the route is added inside
   `OerfApiStack`; it reuses the existing query integration and authorizer).

## 5. Not in this change

- No platform-runtime cold-chain literal removal. `oerf/platform/agent/runtime.py`, cadence
  schemas, and engagement messages remain **K28**.
- No change to `POST /incidents/{id}/actions`, the WebSocket contract (§7.2/§7.3), or the
  incident read fields.
