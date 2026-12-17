# Public release (K25) runbook

**Tracker:** K25 "Public release". **Owner:** Vivek. **Decision:** history
rewrite on this repository (not a clean new repository).

K25 acceptance: decide clean new repository vs history rewrite; a repository
admin sets protection; tag `v1.0`; write release notes.

The repository is already public (`flabdev/cds-oerf-platform`, MIT). The
release is a tag on the current repository after its history is scrubbed. This
runbook separates the steps a maintainer can do from the steps that need a
repository admin.

> **Irreversible.** A history rewrite changes every commit id and requires a
> force-push. Do it once, with a fresh mirror backup, and coordinate a freeze
> window. Do not tag `v1.0` before the rewrite; the tag must point at the
> rewritten commit.

## 1. Pre-flight (maintainer)

- [ ] K21 (test matrix, PR #123), K23 (adopter guides, PR #125) and K24
      (hygiene, PR #130) are merged to `develop`.
- [ ] The feedback PR is merged and CI is green on `develop`.
- [ ] `docs/security/findings.md` lists the artifacts to purge:
      `HANDOFF_OERF_MULTI_TENANT.md`, `task_exports/`,
      `DELETE-ME/`, `boundary-check.txt`, `handler-check.txt`, and early
      commits carrying the internal AWS account id.
- [ ] The hackathon judge login is disabled or rotated (V2). gitleaks does not
      reliably catch a password written in plain prose, so confirm it by hand:
      the Cognito user is disabled (or its password rotated and the old value
      invalidated) on every deployed stage before the tag. Record the
      confirmation in `docs/security/findings.md`.
- [ ] The real-looking test number replaced by #143 is purged from reachable
      Git history (M3). Its exact value is in the repository administrator's
      external purge list, not in this repository. Confirm no other real number
      remains using the external list during the history audit.
- [ ] The fire-security templates `oerf_security_help`,
      `oerf_security_escalation`, `oerf_all_clear_security`, and the
      no-number resident templates are `APPROVED` on the target WABA. Verify with
      `python -m scripts.whatsapp.templates status --stage dev --profile <profile>`
      before a dev fire walk; repeat on main before enabling live channels.
- [ ] No open PR targets `develop` that is not yet merged.

## 2. Backup (repository admin)

```bash
git clone --mirror git@github.com:flabdev/cds-oerf-platform.git oerf-mirror-backup.git
tar czf oerf-mirror-backup-$(date +%Y%m%d).tgz oerf-mirror-backup.git
```

Keep the backup off the workstation. The rewrite is only as safe as this copy.

## 3. History rewrite (repository admin)

Use `git filter-repo` on a fresh clone. Purge the paths and the account id.

```bash
git clone git@github.com:flabdev/cds-oerf-platform.git oerf-rewrite
cd oerf-rewrite

# Remove the internal artifacts from every commit.
git filter-repo --force \
  --path HANDOFF_OERF_MULTI_TENANT.md \
  --path task_exports/ \
  --path DELETE-ME/ \
  --path boundary-check.txt \
  --path handler-check.txt \
  --invert-paths

# Replace the internal AWS account id everywhere it still appears in history.
# Put the real 12-digit account id in a local rules file (one "search==>replace"
# per line). Do not commit that file; it contains the id you are purging.
printf '%s==>[account-id]\n' '<the 12-digit account id>' > /tmp/oerf-account-rules.txt
git filter-repo --force --replace-text /tmp/oerf-account-rules.txt
rm -f /tmp/oerf-account-rules.txt
```

`--replace-text` rewrites blob contents; run it after the path purge. Re-check
that no `arn:aws:...:<account-id>` remains in reachable history.

## 4. Verify before pushing (repository admin)

```bash
# No forbidden path in any reachable commit.
git log --all --oneline -- HANDOFF_OERF_MULTI_TENANT.md task_exports/ DELETE-ME/ \
  boundary-check.txt handler-check.txt

# No internal account id in any reachable blob.
git grep -I '<account-id>' $(git rev-list --all) -- | head

# The secret scan is still clean on the rewritten history.
gitleaks detect --source . --config .gitleaks.toml --log-opts="--all" --redact
```

All three must be empty / zero.

## 5. Force-push and re-protect (repository admin)

```bash
git push --force --all
git push --force --tags
```

Then:

- [ ] Re-enable branch protection on `main` and `develop` (PR required, status
      checks required). Protection is dropped or must be re-applied after a
      rewrite.
- [ ] Ask every collaborator to re-clone or hard-reset; old clones must not be
      pushed.
- [ ] Rotate nothing: K24 found no live credential, so no secret needs rotation.
      If a credential is ever found, follow `SECURITY.md`.

## 6. Tag and release (maintainer, after step 5)

```bash
git fetch origin
git tag -a v1.0 -m "OERF v1.0" origin/develop
git push origin v1.0
```

Create the GitHub release from the tag using
[`docs/release-notes-v1.0.md`](release-notes-v1.0.md).

## 7. Post-release

- [ ] Update the tracker: K25 → Done.
- [ ] Confirm `develop` deploys dev after the rewrite (`.github/workflows/deploy.yml`).
- [ ] File the deferred items as their own tracker rows: OIDC-trust
      parameterization (Ananda), internal demo contact ids (K28).

## What this repository cannot do itself

The rewrite, force-push and protection changes need repository **admin** rights.
The maintainer account has push/triage only. Steps 2–5 are for a repository
admin; steps 1, 6 and 7 are for the maintainer.
