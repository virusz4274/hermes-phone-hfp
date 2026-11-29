# Unified CLI and lifecycle acceptance — 2026-11-27

The unified management commands are installed locally as `hfp-mcp 0.1.1rc3`.
The normal update and an idle disable/enable cycle passed. The host is back in
its original enabled mode, with the daemon, Hermes gateway and WirePlumber active.
Phone/provider setup remains incomplete; no live calls or messages were placed.

## Installed build

| Component | Verified identity |
| --- | --- |
| Implementation | `1b1231c2a0db433f6a64be19388e2c3d90a9f54c`, installed from a clean checkout |
| Daemon | Python 3.13.5, non-editable wheel, `daemon` and `gemini-live` extras |
| Selected environment | `.venv-3rcon7ie`; previous `.venv-olglhkyw` retained |
| Portable plugin | Python 3.14.9 in Hermes's managed environment, version `0.1.1rc3` |
| Hermes | `c925e8bbc4db34232dd8ecbe2dd31b70af6b33c0`, source clean, existing stash unchanged |
| Wheel SHA-256 | `b69339fd9dbc222912ec0442820393696ef1ac10afca475f5531b4e63cb08a6d` |

All 59 Python modules in both installed packages match source byte-for-byte.
The installed daemon wheel matches the independently built and portable-tested
wheel. The global launcher works from `/tmp` and pins the same private admission
state path recorded in the daemon environment, Hermes environment and install
record. Later evidence/documentation commits do not change the installed code.

## Verification

- Final full regression suite using the upgraded daemon interpreter: **1,294
  passed**, one existing Starlette test-client deprecation warning. The focused
  Git, management and update suite also passed **75 tests**.
- The host/lifecycle, CLI, diagnostics and routing subset passed **230 tests**.
  Disposable fixtures cover retention/purge, audio ownership, previews, failure
  recovery, concurrent restart/disable, lost responses and preserved pause IDs.
- Real managed-Hermes `check_hermes.py`, `check_reset.py` and `check_lifecycle.py`
  passed in disposable homes with external connections blocked. Canonical run
  identity remains an explicit `SKIP`. Native lifecycle checks prove future-time,
  authority and firing-fence behavior, and that reinstall cannot revive retired
  actions while notes, native chats and unrelated jobs remain.
- Isolated wheel/source builds, metadata checks and content/credential scans
  passed. Both artifacts passed fresh portable installation, dependency, import
  and CLI checks with pip cache disabled. Installed wheel bytes match the tested
  artifact; all package module bytes match the reviewed source. The final source
  archive adds the subsequent rollout documentation to that verified code.
- Python and shell syntax checks and Git whitespace checks passed.
- The actual update used `python3 setup/cli.py update --no-pull` to install this
  reviewed local commit. Default tracked-branch fetch/fast-forward and fresh
  dispatcher execution were tested in temporary Git repositories. The installed
  `hfp-mcp update --check` passed from outside the checkout; it observed the
  upstream differs without fetching or changing source.
- Installed human/JSON status passed. Authenticated native Runs and phone bridge
  checks passed after restart. Offline doctor correctly exits 1 for the missing
  enrolled phone, while identifying configuration/route/provider prerequisites.

## Local lifecycle and preservation

`hfp-mcp disable --check` previewed one local profile and zero owned future jobs.
The actual disable closed admission, stopped and disabled the daemon, removed its
owned WirePlumber override and restarted normal audio. Disabled status exited 0,
reported the service stopped/audio released, and the admission gate refused work.
The root ownership record was readable without sudo; private host backups stayed
private in their existing separate directory.

`hfp-mcp enable` restored the exact HFP override, enabled/started the daemon,
passed liveness and reopened admission. There were no real future jobs to resume;
the native schedule cases above are fixture acceptance. Service modes and original
host file bytes match the baseline after restoration. Physical HFP readiness and
provider access are separate from these software observations.

Private before/after checks verified preservation of:

- HFP configuration, token and existing environment assignments; only the shared
  management-path assignment was added to daemon/profile environments.
- All 24 unrelated native session identities, all three paired-device records,
  shared Hermes configuration and non-HFP provider environment content.
- Hermes's source revision and existing stash; no core patch was applied.

Real reset/uninstall/purge were not run during this rollout. Their destructive
paths were verified only in disposable fixtures. Saved data retention and
permanent retirement are documented in [Maintenance](maintenance.md).

## Remaining scope

Select the paired phone, configure its self-call guard number, add Gemini
credentials and caller routes, then perform hardware/provider acceptance. The
current empty routes admit no incoming calls. `QOL-02` is archived as complete;
`OPS-01` shared owner readiness, final office integration acceptance and live
checks remain separate. Exact admitted-run identity stays deferred in `COMPAT-02`.
