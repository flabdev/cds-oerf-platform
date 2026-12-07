# K14 — Geo-ranked resources: change request to the interface owner

Date: 2026-12-04
From: Vivek (K14, `feature/geo-ranked-resources`)
To: Interface owner (`docs/interfaces.md` §12, OERF-304 / OERF-306)
Tracker: K14 "Geo-ranked resources" (ADR-044 §5, §7).
Purpose: document the `RESOURCE#{type}#{id}` tenant row and the pack's resource
ranking model, and reconcile the `docs/interfaces.md` version number.

---

## 1. What changes

`docs/interfaces.md` gains one entry:

- **`RESOURCE#{type}#{id}`** on the tenant table (`TENANT#{tid}`) holds `type`,
  `resource_id`, an optional location (`lat`/`lon`), `roles`, and
  `capacity_available`. The legacy `FACILITY#{id}` row is read as a resource of
  type `facility` and keeps every field it had.
- **Pack resource types.** `pack.json` may declare
  `resources: { "ranking": "distance" | "allowance_projection", "types": [ { "id",
  "label", "roles" } ] }`. `Diagnose` loads the first declared type and orders
  candidates by the ranking model. Cold chain declares one `facility` type with
  `allowance_projection`, so its candidates and order are unchanged.
- **`distance` ranking** orders candidates nearest-first from the trigger
  `latitude`/`longitude` (great-circle, kilometres). Amazon Location travel time
  stays optional and is not used yet.

No event, result, or ASL shape changes. No deployed resource, name, output, or
export changes.

## 2. Why

ADR-044 §5 lists `RESOURCE#{type}#{id}` as the resource item and §7 says
resources are ranked by distance by default, with the pack choosing another
model. K14 implements both. Cold chain keeps drive time and the allowance maths
(§7), so its `Diagnose`/`Assess` behaviour is unchanged.

## 3. Cold-chain parity (the acceptance bar)

- `Diagnose` reads the same facility rows, in the same order, with the same
  `facility_id`, `drive_min`, `approved`, `emergency_fee_usd`, and `contact_id`.
- `Assess` still calls `rank_options` with the same projection; the `facility`
  type maps to `allowance_projection`.
- `tests/unit/agent`, `tests/unit/tenancy`, `tests/unit/rules`, and
  `tests/unit/workflow` are green; `pytest -q -m "not aws"` is the merge bar.

## 4. Version-number collision (resolved on rebase)

Three open branches each added a `docs/interfaces.md` entry and bumped the header to **v1.71**:

- PR #117 (`feature/multi-tenant/mudita`) — `decision_model` and `QUESTION#`.
- PR #118 (`feature/generic-desk`) — `GET /desk/metadata` (K18).
- this branch (K14) — `RESOURCE#` and the pack ranking model.

PR #118 (K18) merged first as **v1.71**. This branch rebased onto `develop` and renumbered
its entry to **v1.72**. PR #117 still claims v1.71 and must renumber when it rebases onto
the merged `develop`. The K14 entry is additive and does not depend on the number.

## 5. Requests to the interface owner

1. Confirm the `RESOURCE#{type}#{id}` row shape and the `pack.json` `resources`
   block are acceptable under §12.
2. Assign the K14 entry a version number and resolve the v1.71 collision in §4.

## 6. Not in this change

- No `web/**` change. Desk rendering of resources is not K14.
- No Amazon Location integration; distance is computed locally.
- No removal of the remaining cold-chain runtime literals. That stays K28.
