# C17 — "On my way" acknowledgement: inbound/router coordination request

Date: 2026-12-08
From: Vivek (C17, `feature/c17-on-my-way-ack`)
To: Mudita (`oerf/platform/inbound/handler.py`, `channels/router.py`), Ananda
(`infra/stacks/compute_stack.py`), per `docs/interfaces.md` §12.
Tracker: C17 "Acknowledge the driver's 'On my way'" (depends on C13, done).

## Why a change is needed

Cold-chain `NotifyDivert` sends `driver_reroute` as a one-way message. By design it
creates no `ENG#`, task token, or `OUTMSG#` engagement correlation. The
`"On my way"` quick reply therefore arrives after the driver diagnosis
engagement is complete and inbound cannot match it to an incident. It is
currently dropped; no acknowledgement is sent.

Changing the reroute to wait would violate the existing one-way notice contract
and alter workflow timing. C17 keeps the reroute one-way.

## Proposed contract

1. **On successful `driver_reroute` send**, one-way writes a 7-day routing row
   keyed by provider message id: `PK=REROUTEMSG#{provider_msg_id}`, `SK=META`;
   attributes are `tenant_id`, `incident_id`, `contact_id`, `shipment_id`,
   `created_at`, `expires_at`. No body, number, or task token is stored. If the
   send succeeds but writing this row fails, the OUTBOX row retains its provider
   message id and a retry can backfill the correlation without resending.
2. **On a quoted inbound reply**, inbound looks up `REROUTEMSG#{context_msg_id}`
   before ordinary engagement correlation. It accepts only an exact/normalized
   `On my way` reply from the same tenant/contact with role `driver`. Another
   contact's reply is ignored. Other replies continue through the normal path.
3. **Acknowledgement:** inbound invokes `oerf-channel-router` with
   `step_name=EngagementSendOneWay`, `message=driver_ack`, `role=driver`,
   `facts={answer, shipment_id, contact_id}`, and a stable per-incident/contact
   `dedupe_key`. No `task_token`; inbound remains the only `SendTaskSuccess`
   caller.
4. **IAM:** inbound gets `lambda:InvokeFunction` only on the
   `oerf[-dev]-channel-router` function ARN (and its qualifier ARN), no wildcard.

## Scope

No route change, no task-token change, no new wait, and no phone number or
message body added to correlation rows. The normal `NotifyDivert` state remains
one-way. Tests must cover success, replay/dedupe, tenant/contact mismatch, and
an unrelated reply falling through unchanged.
