# Fire roll-call: residents get no reminders — change request

Date: 2026-12-17
From: Vivek (review follow-up on PR #143)
Tracker: new row — "Fire roll-call: send resident reminders until deadline"
(raise in the external tracker workbook; recorded here for the repo).
Related: K20 "Second domain: building fire alert", PR #140/#143.

## Problem

A resident who misses the first fire alert is never asked again. The
`roll_call` cadence declares reminder rungs:

```json
{ "after": "PT60S", "anchor": "engagement_start", "action": "send",
  "channel": "whatsapp", "message": "resident_reminder" },
{ "after": "PT120S", "anchor": "engagement_start", "action": "send",
  "channel": "sms", "message": "resident_reminder" },
```

but the fire state machine sends the alert once via the direct
`SendRollCall` (`EngagementBroadcast`) task, which does not open the
`engage-party` cadence. No code schedules `resident_reminder` for a resident who
has not replied, so the reminder rungs are dead and the roll call waits out the
whole deadline on silence.

## Requested fix

1. Schedule the resident reminder(s) for recipients still pending at the
   reminder rung, until the roll-call deadline. The roll-call aggregate already
   tracks `pending_recipients` and `reminder_batch`; the alert path should feed
   them.
2. When the building's country has no emergency-number entry, select
   `resident_reminder_no_numbers` (the alert already selects
   `resident_alert_no_numbers` on `context.safety.has_numbers`).
3. Escalate/notify security after the existing `resident_reminder` /
   `security_escalation` rung when residents are still pending.
4. Test: a resident who misses the first alert receives a reminder, and once
   they reply no further reminder is sent.

## Why not fixed in #143

The no-number reminder template and message exist, but the fire ASL does not run
reminder scheduling, so switching the message alone would have no effect. Wiring
reminder scheduling is a workflow change owned by the pack/infra owner, tracked
here as a follow-up.

## Status

Implemented in `feature/fire-rollcall-followups` (K30, PR pending review):

- `FireBroadcast` records `reminder_message` (numbered or no-number) and
  `reminder_due_at` from the pack `roll_call` cadence.
- `FireVerify` marks the pending residents owed one reminder.
- The ASL sends it once (`RemindResidents`, `EngagementBroadcast`) before
  waiting again; an accounted roll call or a store error fails closed.

Remaining: a live dev fire walk with a silent resident.
