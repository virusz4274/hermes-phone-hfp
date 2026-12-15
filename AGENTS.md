# Maintaining Hermes Phone

Each commit can reach users through `hfp-mcp update`. Keep the project on
rolling builds. Git and the packaging hooks supply the code identity. No
release tag, version bump or migration entry is needed for ordinary fixes.

## Review upgrade impact

Read [the upgrade guide](docs/upgrades.md) when a change touches saved data,
configuration, installation, scheduled work or Hermes integration. Classify
the impact in your change summary. Include all categories that apply.

| Change | What to deliver |
| --- | --- |
| Compatible | Preserve existing values and access rules. Demonstrate that existing installations still work. |
| Automatic migration | Append a step in `src/hfp_mcp/upgrades.json` and add a resumable handler under `setup/migrations/`. Test old data, retries and skipped commits. |
| Manual intervention | Include a read-only check, a precise remedy and a way to verify that it worked before continuing. |
| Reset required | Explain why migration is unsafe, which data is lost and whether configuration can be retained. Advance the installation epoch only for a full clean-install boundary. |
| Hermes compatibility | Check the native API or exact patch context. Keep commit IDs as test evidence. Verify identity and configured classic prerequisites in isolation. |

Treat published steps and handlers as immutable. Put new conversions of
existing data in the guarded updater. Startup, diagnostics and plugin
publication must respect pending migrations. Never infer the data layout from
the checkout commit or a commit message.

## Protect installed systems

- Use synthetic data and temporary checkouts for installer, lifecycle and
  migration tests. Keep editable dependencies out of the live daemon venv
  and use Hermes PM for managed plugin dependencies.
- Preserve caller isolation, approval checks, execution receipts and the
  existing pause/resume guards. An interrupted update must never replay a
  call, reminder or report.
- Preserve Hermes patch consent and ownership. Never overwrite local edits
  or silently drop enabled features. Apply repairs only during an explicit
  HFP install or update.
- Report the backup instructions and wait for the operator to confirm that
  they made the requested backup. Never assume confirmation, run a reset
  automatically, or use a purge to work around a failed check.
- Keep credentials, call records, transcripts, user profiles and operator
  backups out of Git, logs, test fixtures and reports.

## Validate

Run `python3 -B scripts/check_upgrades.py --base HEAD` before committing.
Use the actual pre-change revision for already committed work. Follow
[Contributing](CONTRIBUTING.md) for the isolated test environment and
[validation guide](docs/validation.md) for native checks. Run the affected
tests, the full pytest suite when available, and `bash -n setup/install.sh`
after installer edits. Report what was verified and any remaining hardware,
provider or managed-runtime checks.
