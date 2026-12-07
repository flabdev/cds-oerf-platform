# K20 — Inbound roll-call reply correlation: change request to the channel/inbound owner

Date: 2026-12-07
From: Vivek (K20, `feature/domain-building-fire-alert`)
To: Mudita (owner of `oerf/platform/channels/router.py` and inbound/channel paths, per `docs/interfaces.md` §12)
Tracker: K20 "Second domain: building fire alert" (ADR-044 §3, §5).
Purpose: connect one-way broadcast replies to the durable roll-call aggregate so
`detector → broadcast → roll-call → closed` can be verified with real inbound
replies. The current router fan-out sends messages, but inbound only correlates
replies to `ENG#` engagements; one-way broadcasts intentionally create no task
token or `OUTMSG#` engagement row.

## Proposed contract

- The `EngagementBroadcast` router branch, when it sends each recipient,
  records a short-lived correlation row keyed by the provider message id and
  containing only `{tenant_id, incident_id, broadcast_id, recipient_id}` (no
  phone number, message body, or task token). Row is stage/tenant scoped and
  expires with the existing outbound-correlation TTL.
- On a quoted inbound reply, inbound checks this correlation before regular
  engagement matching. If it is a roll-call message, it records a normalized,
  closed-vocabulary response (`im_safe`, `need_help`, `unclear`) into the
  incident-table `ROLLCALL#{broadcast_id}` row; it does **not** call
  `SendTaskSuccess` because no Step Functions task token was created.
- Unquoted replies retain the existing behavior: require exactly one active
  engagement, otherwise ignore. No sender may address another tenant's roll
  call; both correlation tenant and registry ownership must match.
- `FireVerify` reads the durable aggregate. All accounted → proceed to close;
  any help/unanswered residents → security/fire-brigade escalation and remain
  open until disposition.

## Requested owner confirmation

Please confirm the private correlation row shape, TTL, and that K20 may extend
router/inbound code paths. No current K16 broadcast contract changes; this is a
new correlation record specifically for reply-enabled roll calls.
