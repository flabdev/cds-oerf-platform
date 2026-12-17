# Fire roll-call: security button replies are dropped — change request

Date: 2026-12-17
From: Vivek (review follow-up on PR #143)
Tracker: new row — "Fire roll-call: record security button replies"
(raise in the external tracker workbook; recorded here for the repo).
Related: K20 "Second domain: building fire alert", PR #141/#143.

## Problem

The `account_confirm` cadence sends `security_rollcall` / `security_reminder`
to the `security` role. The approved template carries two quick-reply buttons,
"Area clear" and "Need help", but no code records a security reply:

- The durable roll-call aggregate (`ROLLCALL#`) tracks resident recipients only.
  `_record_roll_call_reply` records a reply only for the pack-declared
  `answer_role` (resident); a security sender is `ignored`.
- So a guard who taps **"Need help"** reaches no one — nothing routes it to the
  desk or supervisor, and nothing is written to the incident timeline.

## Requested fix

1. Correlate security replies to the incident (a separate security-response
   path, or extend the roll-call correlation to the notify role). Verbose
   detail: record the tap on the incident timeline at minimum.
2. Route a security **"Need help"** to the desk and/or the supervisor escalation
   target (`callback_roles.security`), with an audit entry.
3. Record the security **"Area clear"** ack on the incident timeline so the
   guard has proof it was received.
4. Add an inbound/registry test: a security contact's quoted reply is recorded
   and, for help, raises an escalation.

## Why not fixed in #143

`#143` deliberately removed the temporary core `area clear` safe-word and the
unused pack `safe_words` field rather than let a security reply be mistaken for
resident accountability. The correct fix is a dedicated security-response
correlation, which is larger than the review follow-up scope.

## Status

Implemented in `feature/fire-rollcall-followups` (K29, PR pending review):

- The fire ASL sends a security roll call (`SendSecurityRollCall`,
  `EngagementBroadcast`, `broadcast_id` `security-roll-call`) to the pack's
  `closure.security_role`, carrying a `reply.kind = security` correlation block.
- Inbound records a security `Area clear` on the incident timeline and escalates
  a `Need help` to `closure.security_help_role` (facility manager) with a
  timeline note. A security reply is never written to the resident roll-call
  aggregate, so it cannot satisfy resident accountability.
- `security_intent` is a separate vocabulary ("Area clear"/"Need help"), so the
  core resident safe-word list is untouched.

Remaining: Meta approval of `oerf_security_rollcall` (already approved) and a
live dev fire walk.
