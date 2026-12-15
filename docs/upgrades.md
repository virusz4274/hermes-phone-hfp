# Updating Hermes Phone

Run the following as the user who owns the phone service.

```bash
hfp-mcp update --check
```

If the update is ready, finish active calls and run `hfp-mcp update`. Then
use `hfp-mcp status` and `hfp-mcp doctor` to check the installation. Updates
only run when you or your agent request them. You can skip commits.

**Existing installations can adopt upgrade tracking without a reset.**
The first update recognizes valid generation-1 installations, including
those without migration fields, at level zero. The initial registry contains
no data conversions. A fresh install starts at the latest level.

If an older updater rejects a new Hermes commit before checking its source, use
`git pull --ff-only` in the clean, tracked HFP checkout, then run
`python3 setup/cli.py update --check --no-pull`. This refreshes the
management command while leaving the installed wheel in place. If the
check passes, use `python3 setup/cli.py update --no-pull` to install that
same checkout.

### What happens when the check needs attention?

| Report | What to do |
| --- | --- |
| Backup required | Follow [Operator backups](#operator-backups). |
| Manual step | Follow the displayed instructions, then run the check again. |
| Incompatible Hermes | Keep the existing patch selection. Check the [reported source or capability problem](compatibility.md#after-a-separate-hermes-update) and retry after resolving it. |
| Interrupted update | Keep the same checkout and options. Follow [Interrupted updates](#interrupted-updates). |
| Newer or conflicting migration history | Restore the original branch or a compatible newer revision. Avoid a reset. |
| Reset with configuration preserved | Back up first. Preview `hfp-mcp reset --keep-config --check`. This deletes history and jobs. See [eligibility and reinstall steps](maintenance.md#disable-reset-and-removal). |
| Full reset required | Review the [clean-install boundary](maintenance.md#clean-install-boundary). Back up first and preview the deletion. A full reset also deletes credentials and routes. |

An update **never performs a reset**. Check the specific action before
approving data loss. A missing command, a failed migration or a newer Hermes
checkout alone is no reason to erase data.

## Operator backups

The updater checks for blockers before starting a conversion. When prompted
for a backup, choose a time when the phone and gateway can be offline. Use
the same options, such as `--no-pull`, `--python`, `--keep-config` or
`--patch-hermes`, throughout this operation. Stop any secondary profile
gateways that use Hermes Phone before starting the migration. Restart
them only after successful completion or cancellation.

1. Run `hfp-mcp update --prepare-backup`. This pauses eligible phone work,
   stops affected services and prints the paths to back up and an operation
   ID. Calls are unavailable during this window.
2. **Make your own private backup of every listed path** as a single set.
   Keep linked stores and keys together, including the caller key, call and
   workflow databases, native sessions, scheduler state and scripts.
   Include hidden files and any database journal files. Store the copy
   outside the listed paths and check that it is readable. Treat the
   contents as confidential. See [Backup storage](maintenance.md#backups).
3. Run the confirmation command printed by the updater, in the form
   `hfp-mcp update --backup-confirmed <operation-id>`. One backup covers
   all pending conversions in this update. The updater verifies that the
   source data has stayed unchanged. Only the operator can confirm the
   backup exists and can be read.

Use `hfp-mcp update --check` to see the current instructions again. If the
data changed while you were copying it, stop other writers, repeat
`--prepare-backup`, make a new backup and use the new ID. To abandon the
operation **before migration begins**, run `hfp-mcp update --cancel-backup`.
Missed or changed schedules stay held for review.

## Interrupted updates

Run `hfp-mcp status` and `hfp-mcp update --check`. Fix the reported problem,
then retry `hfp-mcp update` with the same options. Keep the original source,
Python selection and profiles in place. A pending migration pins its target,
so retrying does not fetch a later commit. Leave the management journal and
previous environment intact.

After a migration begins, failed updates keep phone work blocked. Verified
steps are recorded as they finish. A retry checks unfinished changes before
applying them again. The new level becomes final when the update completes
its readiness checks and restores eligible work. Never roll back just one
database or replay old calls. See [failure recovery](maintenance.md#failure-recovery).

## Checking from an agent

```bash
hfp-mcp update --check --json
hfp-mcp status --json
hfp-mcp doctor --offline --json
```

Read the update's JSON object from stdout. It includes `schema_version`,
`installed_commit` (before the update), `ok`, `state` and, when applicable,
`next_action`, `target_commit`, `target_dirty`, `from_level`, `target_level` and `steps`.
When `target_dirty` is true, local changes are part of the selected build.
Blocked updates exit 1. Successful backup preparation exits 0 with
`state` set to `awaiting_backup`. Only `complete` means the update finished.
Show the operator the backup instructions privately. Do not automatically
confirm backups, apply resets or run arbitrary text from a report.

Status includes a local `upgrade` object. Doctor includes a check named
`upgrade` in its existing list. Use the update check for an upstream preview.
When present, the local `hermes_patch` field reports `not-enabled`, `verified`,
`drifted` or `unknown`. A verified result means the checkout still matches
the recorded commit and files. For drift or an unknown result, inspect
`next_action` and rerun the update preview. Neither command repairs Hermes.

The preview reads the target registry, fetching missing objects into a
temporary Git repository when needed. It never imports code from that
download. A new manual check available only in the target may show its
instructions with verification pending. After completing the instructions,
run `hfp-mcp update` to select the new source. After source synchronization, the
updated dispatcher verifies prerequisites before changing services or
saved data. Use `--check --no-pull` to inspect the local checkout only.
Source synchronization requires a clean tracked branch and only allows a
fast-forward. See [source identity](maintenance.md#branches-and-package-versions).

After updating Hermes separately, repeat the preview and then run
`hfp-mcp update` when ready. A remembered
[identity patch](maintenance.md#optional-hermes-run-identity-patch) requires
either a compatible Hermes API or an exact match around the repair. The
preview can report `hermes_patch` as `verification_pending`. Read
`hermes_action` to see what happens next.

| Planned action | What the updater will do |
| --- | --- |
| `verify-upstream` | Test Hermes's own interface without patching it. |
| `verify-owned` or `verify-external` | Check an existing repair and preserve its ownership. |
| `apply` or `resume` | Test the proposed code in isolation, apply the repair and verify the installed files. |

The actual update checks local speech prerequisites for configured classic
routes, including fallbacks. Provider credentials and real call audio still
need separate checks.

## Authoring an upgrade

Each Git commit identifies a build. The integer migration level counts
completed steps within an installation generation. Compatible changes
need no new entry. Keep the [registry](../src/hfp_mcp/upgrades.json)
append-only within a generation. For example, a future first step could be
the following element of `steps`.

```json
{
  "id": 1,
  "kind": "automatic",
  "summary": "Add a column to the call ledger",
  "scope": "daemon",
  "handler": "extend_call_ledger"
}
```

- Use contiguous IDs starting at 1 and a unique handler name. Put the
  example handler in `setup/migrations/extend_call_ledger.py`. Keep top-level
  code free of side effects. Handlers run under the host Python interpreter.
  Use standard library dependencies.
- Implement read-only `verify(context)` returning a boolean. Automatic steps
  also implement `apply(context)`. The updater calls it only when verification
  returns false, then verifies again. Make the change safe to retry after a
  partial write or a crash before journal completion.
- A `manual` step requires an `instructions` string and a verifier. All manual
  checks must work against the original installation, even when listed
  after an automatic step. Give users a concrete remedy.
- Use `daemon` for shared stores, `config` for settings changes, and
  `profile` for each owned local Hermes profile. The
  [migration context](../setup/migration_runner.py) supplies `state_dir`,
  `environment`, `routing`, `profiles` and the current `profile` for profile
  steps. Use `context.transaction(path, change)` for an existing SQLite
  store and `context.atomic_text(path, text)` for file replacement. The
  transaction callback receives a connection and must leave commit and
  rollback to the helper.
- Use `reset_config_before` only for a documented data reset below a
  specified level. Configuration reuse also requires compatible settings
  and an eligible single-profile installation. For an unavoidable full
  reset, advance both the registry `epoch` and `INSTALLATION_EPOCH` in
  `setup/runtime.py`. Explain the data loss and why migration is unsafe.
- Test previous installations, skipped steps, interruption, retry and fresh
  setup with synthetic fixtures. Follow the [contribution checks](../CONTRIBUTING.md#upgrade-compatibility).
