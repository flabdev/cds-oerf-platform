# Fire roll-call security replies: review follow-ups (K29/K30) — change request

Date: 2026-12-17
From: PR #144 review follow-up
Tracker: new rows — see each item below.
Related: K29 "Fire roll-call: record security button replies", K30 "Fire
roll-call: send resident reminders until deadline", PR #144.

## Context

PR #144 (K29/K30) addressed the three must-fix items from the review (P1–P3)
before merge, and the two gates before the dev fire walk (P5, P8). Three
should-fix items remain; they are recorded here rather than folded into #144,
because each is a behaviour change larger than the reply-correlation fix.

## P4 — a security "Need help" does not raise the incident help flag

- **Problem.** `_record_security_reply` notes the incident timeline and sends a
  one-way notice to `closure.security_help_role`, but it does not feed
  `verification.needs_help`. A resident HELP routes the incident to escalation
  (`ContainmentDecision` -> `Escalate`); a guard HELP does not, so the desk
  shows no help flag and the incident does not escalate.
- **Fix.** Feed a security `need_help` into verification the same way a resident
  HELP is (a separate flag from `accounted_for`, so resident accountability is
  still never satisfied by a guard reply).
- **Owner.** Vivek.

## P6 — the reminder is marked sent before it is delivered (partially addressed)

- **Problem.** `FireVerify` marks the reminder owed and `RemindResidents` sends
  it. If the send fails, the state's `Catch` moves on (`WaitBeforeVerify`) and
  the reminder is never delivered; a retried `FireVerify` also finds the
  reminder already marked, so it is not re-sent.
- **Fix (done in PR #144 follow-up):** a partial/failed security roll-call or
  reminder send is recorded on the incident timeline (`FireNoteSendIssue`), and
  the workflow continues (it does not escalate/end the roll call). The router
  also returns the full broadcast-result shape so ASL `ResultSelector` paths
  are always present.
- **Still open (stricter):** only mark the reminder sent after a successful send.
- **Owner.** Vivek.

## P7 — the reminder delay ignores a tenant's pinned cadence

- **Problem.** `FireBroadcast` reads `reminder_due_at` from the packaged
  `roll_call` cadence (`load_policies(FIRE_DOMAIN)`), not the tenant's pinned
  `CADENCE#` rows. A tenant override or pinned version is ignored.
- **Fix.** Resolve the reminder rung from the tenant's effective cadence (the
  published/pinned `roll_call` policy), like the rest of the fire flow resolves
  messages and channels.
- **Owner.** Vivek.

## Not a follow-up

- **P8 (checked, in #144).** The `account_confirm` cadence, which would send a
  second `security_rollcall`, is never launched: the fire ASL does not start
  `engage-party`, and `FireConfig.cadence_policy` has no caller. No double roll
  call.

## Small thing (cosmetic)

- The guard's name is read from the shared correlation field `resident_label`
  (the security reply block reuses it for the security roll call). Rename to a
  neutral `recipient_label` when the resident and security correlation rows are
  next touched; not worth a standalone change.
