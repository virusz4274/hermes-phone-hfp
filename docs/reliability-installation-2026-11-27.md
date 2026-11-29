# Reliability fixes and fresh installation — 2026-11-27

The four reliability fixes and the clean-install flow are installed locally as
`hfp-mcp 0.1.1rc2`. Software installation, daemon liveness and authenticated
Hermes bridge checks passed. Calling is not configured or live-tested on this
fresh installation.

## Tested and installed build

| Component | Verified identity |
| --- | --- |
| Reliability fixes | `cb99806` |
| Reset tooling, documentation and rc2 version | `1e7a72b` |
| Clean-install dependency ordering fix | `22f2e404260929c7cb00bd35b010f058066dd107` |
| Hermes | `c925e8bbc4db34232dd8ecbe2dd31b70af6b33c0`, source checkout clean |
| Daemon | Python 3.13.5, non-editable wheel, `daemon` and `gemini-live` extras |
| Portable plugin | Python 3.14.9 in Hermes's managed environment, version `0.1.1rc2` |
| Daemon environment | `.venv` selects `.venv-olglhkyw`; valid `hfp-install.json`, clean source revision `22f2e40` |
| Installed wheel SHA-256 | `647ab361e919f4bfc12ec3a68624c4ac45069ace3aba01ad9c1cbc9f0d6863b8` |

All 56 Python modules in both installed packages and the published plugin payload
match the tested source byte-for-byte. The installed daemon wheel also matches
the independently built and smoke-tested wheel. Final rollout evidence and queue
updates are documentation changes after that installation freeze.

## Validation

- Full source regression run: **1,134 passed**, with one existing Starlette test
  client deprecation warning. This includes the four fixes and 40 reset cases.
- Four additional installer regression cases passed after the clean-install
  ordering fix. They execute the real shell cutover segment with disposable
  dependencies/services; a missing or failed compatibility check prevents
  gateway/daemon startup.
- Managed `scripts/check_hermes.py` passed, including during fresh installation
  after portable dependency publication. Exact admitted-run propagation is
  explicitly `SKIP`; missing authority refuses dependent execution.
- Managed `scripts/check_reset.py` passed against real cron and typed persistence
  APIs in a disposable home, with external connections blocked. Owned jobs,
  sessions and scripts were removed; unrelated records and settings survived;
  repeated cleanup was safe.
- Wheel and source distributions passed content/credential scans, metadata
  validation and fresh portable installation/import/dependency checks. The final
  source artifact includes the installer-order regression and this evidence.
- `python3 setup/update.py --check` accepts the installed layout, Python, native
  bindings, dependency closure and routing/bridge credential configuration.
- Both user services are active. Daemon `/healthz` and authenticated native Runs
  capabilities plus `/v1/hfp/capabilities` checks passed. These checks use reads,
  without placing calls or admitting model runs.

The first fresh-install attempt exposed a check that ran before Hermes PM had
published portable HFP dependencies. The check therefore failed on missing
`phonenumbers` after a complete reset. The installer now publishes through PM
before checking compatibility and before starting services. Its unused prepared
environment was removed through the reset helper before the successful retry.

## Reset and preservation results

The operator explicitly authorized discarding old HFP configuration, credentials,
caller data and recorded phone work. The preview and reset used native activity,
firing and session-deletion guards. A second preview found no remaining HFP
records or plugin; cleanup also safely removed the failed attempt's environment.

- Five recorded HFP session roots were removed; all 24 unrelated native sessions
  remained. No linked native phone jobs were scheduled on this host at reset.
- Old HFP configuration, databases, credentials, plugin/backups, legacy skill,
  service registration and daemon environment were removed without migration.
- Shared Hermes configuration and non-HFP provider environment content matched
  their pre-reset hashes. Paired-device inventory remained unchanged. Shared
  native databases/history, unrelated profiles/jobs/plugins and host packages
  were retained. No system packages were upgraded or removed by host setup.
- Fresh caller notes, bindings, managed sessions, tasks, workflows, operations,
  call summaries, transcripts and conversations all contain zero rows. No caller
  routes or default caller grant were restored.
- Daemon control and phone binding secrets are newly generated. The existing
  shared Hermes API key was reused without modifying it or other clients.
- Hermes's existing Git stash remains unchanged; no core patch was applied.

## Remaining configuration and limits

Select the paired phone with `HFP_PHONE_ADDRESS` or follow the normal enrollment
instructions. Set the paired handset's own number for the self-call guard, add
the Gemini API key and configure caller routes. Restart the affected services and
perform the [hardware acceptance checks](phone-routing.md#hardware-acceptance).
The daemon is live but phone readiness is incomplete until this setup is done.

The authenticated bridge reports native conversation sessions available, and
`parallel_phone_tasks`, `in_call_delegation` and
`automatic_followup_decisions` unavailable. `COMPAT-02` remains deferred.
INSTALL-01's software installation acceptance does not complete VERIFY-01,
DEPLOY-01 or any live call/provider gate.
