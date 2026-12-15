# Validation and compatibility

`main` is the install source. CI runs tests and
[upgrade checks](../CONTRIBUTING.md#upgrade-compatibility) on pull requests,
pushes to `main` and `development`, and manual runs. It does not publish
packages or create a release.

## Automated checks

Create the development environment as described in [Contributing](../CONTRIBUTING.md).
The optional test constraints reproduce the ASGI transport combination used for
local validation without constraining an existing Hermes environment:

```bash
.venv/bin/python -m pip install -e '.[daemon,dev,gemini-live]' -c setup/test-constraints.txt
python3 -B scripts/check_upgrades.py --base HEAD
.venv/bin/python -m pytest -q
bash -n setup/install.sh
.venv/bin/python -m build
.venv/bin/python -m twine check dist/*
.venv/bin/python scripts/check_artifacts.py --source . dist/*
python3 scripts/smoke_packages.py dist/*
```

The CI packaging job builds distributions on pull requests to `main` and on
manual runs. Its artifacts are checks for that commit, not published releases.
CI runs the full daemon suite on Python 3.13. On pull requests and manual runs,
the native environment/import checks cover Python 3.11–3.13 through Debian
Bookworm, Ubuntu 24.04 and Debian Trixie on x86-64 and ARM64. These smoke checks
do not run the full suite on every supported interpreter. Portable-package
checks use Python 3.13 and 3.14.

The installation tests exercise the
[clean-install boundary](maintenance.md#clean-install-boundary): older daemon
and plugin records are refused before updating, retained HFP data blocks fresh
setup, and guarded reset/purge clears owned data while preserving unrelated
records. The supported configuration-only reuse flow checks a completed
current-generation cleanup and matching installation scope; it cannot bypass
the breaking upgrade.

## Hermes compatibility checks

Use a disposable checkout and profiles. Run the base compatibility
check with the interpreter containing the Hermes installation.

```bash
<hermes-python> scripts/check_hermes.py --hermes-root /path/to/hermes-agent
```

This isolated check covers plugin registration, typed session persistence,
compression lineage/deletion, native phone workflow APIs, isolated foreground
Runs execution, and refusal of background/reusable-session execution when exact
identity is missing. The foreground probe uses real canonical admission,
execution scopes and LLM/tool hook dispatch with a deterministic runner body;
it checks descendant lineage, idempotent replay, terminal/late workers, physical
hangup, revocation and native cancellation. Canonical exact-run accessor
identity verification is explicitly reported as `SKIP` when the compatible
accessor is unavailable. That skip leaves the separately verified foreground
path available.

For an opted-in installation, identity is mandatory. The following command
repeats the check against a prepared checkout using its managed launcher.

```bash
python3 scripts/check_hermes.py --hermes /path/to/hermes --require-run-identity
```

Add `--require-classic` when a participating local route uses classic voice
as its primary backend or fallback. This checks ffmpeg and Hermes's local
STT/TTS adapters. Install and update require these checks whether the
identity API came from Hermes or the bundled repair. The checker verifies
the selected source without applying a patch. A successful `update --check`
only establishes that verification can proceed.

The task and follow-up probes use native admissions and hooks with
deterministic runner bodies. The checker blocks external connections and
places no calls or messages. Provider access, model quality and delivery
behavior require separate tests.

When changing the [managed repair](compatibility.md#optional-exact-identity-repair),
exercise a new commit with changes outside the patch context, a compatible
native API, and refusals for incompatible context or overlapping local edits.
Verify that a failed trial leaves the checkout unchanged and a failed
post-install check restores only unmodified patch files. Check that removal
restores only HFP-owned changes. Record tested commits as evidence without
making them a condition for future updates.

## Reset and lifecycle checks

The reset helper also has an offline integration check against the managed
Hermes launcher:

```bash
python3 scripts/check_reset.py --hermes hermes
```

It creates a disposable home, removes owned paused jobs, generated scripts and
native sessions through the real APIs, and verifies unrelated records and shared
settings survive repeated cleanup. External connections are blocked. The reset
unit tests separately cover host paths, service guards and destructive cleanup.

The lifecycle checker exercises real native cron pause/resume fences and retained
data retirement in disposable storage:

```bash
python3 scripts/check_lifecycle.py --hermes hermes
```

It verifies that enabling commits the admission state before releasing firing
fences and that reinstall cannot revive retired work. It preserves fixture native
chats, notes and unrelated jobs, blocks external connections, and places no calls
or messages. CLI/host fixtures cover ownership refusals, audio restoration,
preview behavior, private state paths and update failure recovery. The bounded
management status is separate from the future shared owner readiness API
(`OPS-01`).

## Hardware and provider checks

Automated checks do not certify Bluetooth adapters, phones, providers, or call
quality. Before unattended use, perform the [hardware acceptance checks](phone-routing.md#hardware-acceptance)
and record the phone model and OS, controller, host OS, Hermes commit, voice
backend, and observed call behavior. Do not include caller IDs, Bluetooth
addresses, transcripts, or credentials in public reports.

The [compatibility table](compatibility.md) lists the supported software targets
and known limits. Dated local evidence is preserved in
[the unified CLI/lifecycle report](cli-lifecycle-2026-11-27.md),
[the reliability and fresh-install report](reliability-installation-2026-11-27.md),
[the managed identity-patch report](managed-hermes-patch-2026-11-28.md),
[native workflow verification](hermes-owner-flow-verification-2026-10-08.md) and
[the demo readiness report](demo-readiness-2026-10-07.md); it describes those
specific checkouts and does not guarantee current `main` or hosted CI results.
Commands in those historical reports do not override the current clean-install
requirement.
