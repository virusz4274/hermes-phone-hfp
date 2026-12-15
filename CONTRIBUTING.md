# Contributing

Contributions are welcome, including bug reports, documentation, compatibility
reports, tests and new integrations. You do not need to be a Bluetooth expert to help.

For substantial changes, start with an issue describing the user-visible problem
or proposed behavior. Small fixes and documentation improvements can go straight
to a pull request. If you improve a fork or use Hermes Phone in another project,
please consider sharing generally useful changes here so other users can benefit.

For a fix, include a regression test that exercises the failure. Keep changes
focused and preserve caller isolation, exact-request approvals, cancellation,
and single ownership of Bluetooth/audio resources.

## Local development

Use Python 3.11–3.13 on Debian-family Linux in a separate developer checkout.
Do not install editable dependencies into a production checkout's selected `.venv`.
Install the native build dependencies without running the Bluetooth installer or
changing services:

```bash
sudo apt-get install python3-venv python3-dev build-essential pkg-config \
  libdbus-1-dev libglib2.0-dev libcairo2-dev libgirepository-2.0-dev
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[daemon,dev,gemini-live]' -c setup/test-constraints.txt
.venv/bin/python -m pytest -q
```

Bookworm ships older GLib bindings: install `python3-dbus python3-gi`, create the
venv with `--system-site-packages`, and use the distro bindings. The portable
Hermes plugin only needs `pip install -e '.[dev]'`; the full daemon suite needs
the native dependencies above. Tests use fake Bluetooth objects and need no phone.

Run `bash -n setup/install.sh` after installer edits. The supported daemon Python
range lives in `setup/runtime.py`; add native validation before extending it.
The developer `.venv` above is intentionally editable and is not a production
updater layout. Production installs use immutable wheels and `.venv-<id>` targets.
Production installations predating the
[clean-install boundary](docs/maintenance.md#clean-install-boundary) require a
full reset and fresh setup; the editable development environment is not an
upgrade path around that requirement.
Test installer changes using
temporary directories and fake commands; do not run the real installer on CI.
Native CI may exercise environment preparation in temporary directories, without
running privileged host setup or starting services.
See [validation guidance](docs/validation.md) for automated checks and Hermes integration guidance.

Do not bump a release-candidate number for ordinary changes or create release
tags. Rolling package versions are derived automatically from the source commit
and content. Record the installed commit when reporting an issue. Keep API,
configuration and database schema versions for compatibility; those are separate
from package identity. Generate distributions only when explicitly requested.

## Upgrade compatibility

Users can skip commits. Explain the upgrade impact of changes to storage,
configuration, host setup and Hermes integration. See [the upgrade guide](docs/upgrades.md)
for the operator flow and migration contract. A compatible fix needs no new
migration. For a conversion, append a step and add a new handler. Keep
published steps and handlers unchanged within the installation generation.

Run this check before committing to compare your working tree, including new
files, against the current commit.

```bash
python3 -B scripts/check_upgrades.py --base HEAD
```

For committed changes, replace `HEAD` with the pre-change revision, such as
`origin/main` for a branch based on main. CI checks pull requests and pushes
to `main` and `development` against their base. The comparison needs Git
history through that revision.

- For changes to persistence, configuration, packaging, installation or
  Hermes interfaces, add or extend a relevant pytest test or isolated
  Hermes check. Show that existing installations remain usable or stop
  with actionable instructions.
- For a registry change, cover the upgrade in a `test_upgrade*`,
  `test_migration*`, `test_runtime_update*` or `test_clean_install_boundary*`
  suite. Include previous data, retries and fresh installs.
- Document migration, reset and managed Hermes patch changes in the
  operator documentation. State what is preserved, what requires a backup
  and what the operator must do.
- Keep Hermes repair independent of commit lists. Preserve the native API
  when available and require exact source context for patching. Follow the
  [isolated compatibility checks](docs/validation.md#hermes-compatibility-checks)
  for mandatory identity, configured classic voice and ownership tests.

The check catches missing evidence and changes to published migration
history. Reviewers still need to verify that tests cover the affected data
and that any reset is necessary.

## Pull requests

Explain the problem, changed behavior, and validation. Note any hardware checks
not performed. Do not commit real configuration, credentials, caller data, generated
artifacts, or local assistant settings. Public API changes need documentation and
compatibility tests. Contributions are provided under the project's MIT license.
