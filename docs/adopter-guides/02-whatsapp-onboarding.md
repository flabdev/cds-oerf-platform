# WhatsApp onboarding and template submission

OERF sends WhatsApp through AWS End User Messaging Social. A live send uses an
approved Meta template named `oerf_<logical_name>` with the body parameters in
template order. This guide covers the naming convention, the operator tool that
submits and tracks templates, and the two URL-button copies dev uses.

The channel readiness and secret reference is
[provider-onboarding.md](../provider-onboarding.md). The demo commands are in
[run-the-demo.md](../run-the-demo.md).

## What is real today

- The template catalog is `scripts/whatsapp/templates.json`. It is the wording
  to approve: 29 Utility templates, category `UTILITY`, language `en` (20 were
  approved first; later fire/security and no-number variants were added).
- **Approved templates are live; the newest fire templates may still be
  pending.** The operator tool lints, submits and reports status
  (`python -m scripts.whatsapp.templates status`). A template that Meta has not
  yet approved cannot be sent live; check the status command before promising a
  live send. Session messages (the `audience_join_*`, `judge_welcome`, and
  `sandbox_full` acknowledgements) are not templates at all.
- Sender identity is the End User Messaging Social **phone number id**, not an
  E.164. The router and the inbound handler read the SSM parameter
  `/oerf/whatsapp/phone-number-id` (`/oerf/dev/whatsapp/phone-number-id` on
  dev). `WHATSAPP_PHONE_NUMBER_ID` is used only when that parameter name is
  unset.
- The inbound webhook is the compute stack's standard SNS topic. It is not
  encrypted with a customer-managed KMS key, so no key policy is granted to
  End User Messaging Social. Deploy with `whatsapp:wabaId` set to the
  `waba-…` id to add the topic statement and the WABA event destination. Dev
  must not pass `whatsapp:wabaId`; dev subscribes its queue to main's inbound
  topic instead ([ADR-038](../adr/ADR-038-shared-whatsapp-inbound.md)).

## The `oerf_<logical_name>` convention

A message catalog entry has a **logical name**. A live WhatsApp send turns it
into a template name by prefixing `oerf_`:

| Logical name (catalog) | Live WhatsApp template |
| --- | --- |
| `driver_checkin` | `oerf_driver_checkin` |
| `driver_ack` | `oerf_driver_ack` |
| `driver_reroute` | `oerf_driver_reroute` |
| `status_update` | `oerf_status_update` |

The logical names live in the pack's `messages.json`
(`domains/cold_chain_excursion/messages.json` for the cold-chain pack). A
template id with no body on the channel fails that channel with `no_template`
and the router tries the next channel.

The tool enforces the prefix: `lint` rejects a name that does not start with
`oerf_` and any name that is not lowercase letters, digits, and underscores.

## Template rules the tool checks

`lint` in `scripts/whatsapp/templates.py` returns the problems that are likely
to make Meta reject a template. The checks:

- Name matches `^[a-z0-9_]{1,512}$` and starts with `oerf_`.
- Category is `UTILITY`.
- Header is at most 60 characters and contains no variables.
- Body is at most 1024 characters, does not start with a variable, does not
  end with a variable, and uses `{{1}}`, `{{2}}`, … in order, each once.
- The number of sample values equals the number of body variables, and there
  are enough fixed words for the number of variables.
- Footer is at most 60 characters. Buttons are at most 20 characters, at most
  10 quick replies and 2 URL buttons, with unique labels. A URL button's path
  must end with `{{1}}`.
- Body text contains no phone number; use a variable instead.

## Operator tool: lint, plan, submit, status

The tool is `scripts/whatsapp/templates.py`. It never runs in Lambda or CI.
The default action is a dry run. `--stage` (or `STAGE`) is required; `main`
also needs `ALLOW_MAIN=1`.

```bash
# Lint every template in the catalog.
python -m scripts.whatsapp.templates lint --stage main

# Print the Meta JSON that would be forwarded. URL-button templates need
# --dashboard-base-url, because Meta fixes the link domain at approval time.
python -m scripts.whatsapp.templates plan --stage main \
  --dashboard-base-url https://<your-desk>/

# Submit (dry run first, then --yes). --only limits to named templates.
python -m scripts.whatsapp.templates submit --stage main --profile <aws-profile>
python -m scripts.whatsapp.templates submit --stage main --profile <aws-profile> --yes

# List current status and quality per template. Read-only.
python -m scripts.whatsapp.templates status --stage main --profile <aws-profile>
```

- `lint` prints one `FAIL` line per problem and a total. It exits non-zero when
  anything fails.
- `plan` prints the `definition()` JSON per template, or `# SKIP` when a
  URL-button template has no base URL.
- `submit` lints first, reads the existing templates on the WABA, prints
  `EXISTS` for names already there, and submits the rest. Without `--yes` it
  prints the names and stops. The WABA id comes from `--waba-id` or the stage
  SSM path (`/oerf/whatsapp/waba-id` on main, `/oerf/dev/whatsapp/waba-id` on
  dev) and must start with `waba-`.
- `status` prints a table of `template`, `status`, and `quality`. A name not on
  the WABA prints `NOT SUBMITTED`.

## The two URL-button templates and their dev copies

Two templates carry a desk URL button:

| Main template | Dev copy |
| --- | --- |
| `oerf_ops_escalation_options` | `oerf_dev_ops_escalation_options` |
| `oerf_qa_report_ready` | `oerf_dev_qa_report_ready` |

Meta fixes a URL button's link **domain** at approval time. One WABA serves
both stages, and the two main names were approved with main's desk, so a dev
send of those names would open main's desk. Dev therefore uses two copies
whose button base is the dev desk.

Dev submission is restricted on purpose:

- `submit --stage dev` creates **only** the two `oerf_dev_*` copies. It never
  creates or changes a main template. `--only` accepts only those two names.
- The button host is `--dashboard-base-url`, or the `DashboardUrl` output of
  `OerfApiStack-dev` when the flag is unset. Dev submission needs one of the
  two; it stops otherwise.
- `status --stage dev` lists the copies and the shared names.

Submit them only after `OerfApiStack-dev` has a `DashboardUrl`:

```bash
python -m scripts.whatsapp.templates submit --stage dev --profile <aws-profile>
python -m scripts.whatsapp.templates status --stage dev --profile <aws-profile>
make dev-provider-check PROFILE=<aws-profile>
```

Add `--yes` to `submit` to create the copies; without it the command prints the
names and stops.

### Enabling the dev copies

The router picks the dev copies only when the environment variable
`WHATSAPP_STAGE_URL_TEMPLATES` is `true`. That is set only for `stage=dev` and
context `whatsapp:stageUrlTemplates=true`, which the dev workflow passes from
the GitHub **dev** environment variable `STAGE_URL_TEMPLATES` (default false).

Leave `STAGE_URL_TEMPLATES` false, or unset, until **both** dev copies are
`APPROVED`. Then set it to `true` and deploy dev. Until then the router keeps
sending today's main names. `make dev-provider-check` is the read-only check;
it prints a warning when the flag is already true while either copy is not
`APPROVED`.

## What the live send carries

- Body parameters are sent in template order.
- The two URL-button templates also send a `button` component after the body
  parameters: `sub_type` `url`, one `text` parameter. The `index` is `"1"` for
  `ops_escalation_options` (a quick reply, then the dashboard URL) and `"3"`
  for `qa_report_ready` (three quick replies, then the report URL). The text is
  the incident id or `facts.report_id`, and must match `^[A-Za-z0-9_-]+$`.
- When `WHATSAPP_STAGE_URL_TEMPLATES` is true, a missing or unsafe button value
  fails that WhatsApp attempt with reason `invalid_button_data` and the router
  tries the next channel. With the flag off, a missing or unsafe value still
  raises and the message is not sent.

The send log records `template` and `stage` (`dev` or `default`); it does not
record the number or the body.

## Still open before live WhatsApp

Per [provider-onboarding.md](../provider-onboarding.md): WhatsApp Business
registration, Meta approval of the two dev copies and of the names above, and
the inbound webhook. Set repository variables `WA_PHONE_NUMBER_ID` and
`WABA_ID` before ticking `channels_live` on **Deploy CDK Infrastructure**. Rate
limits are whatever the approved account allows and are not recorded.
