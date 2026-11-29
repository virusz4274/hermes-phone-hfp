# TODO

Reconciled 2026-11-28 against implementation and scoped behavior checks.
This queue names remaining gaps. Details and dependencies are in the
[active backlog](docs/implementation-backlog.yaml) and
[specification](docs/implementation-spec.md). Verified work is in the
[completion archive](docs/implementation-completed.yaml).

The completed configuration, native-job verification, failed-reschedule receipt
and corrected-task-label fixes are archived with source-test evidence. Installation
and live acceptance remain separate.

The authorized HFP reset and fresh software installation are also verified in the
[installation report](docs/reliability-installation-2026-11-27.md). Phone, Gemini
and caller routes were unconfigured at that acceptance; check configuration on
the selected deployment rather than inferring its current state from the report.
Live acceptance remains outstanding.

QOL-02 CLI errors, output modes and bounded status reads are complete in the
verified source; their automated evidence is in the completion archive. The
[rc3 command/lifecycle rollout](docs/cli-lifecycle-2026-11-27.md) is also verified.
The shared owner readiness API remains pending under OPS-01.

## Remaining feature integration

- [ ] [OPS-01](docs/implementation-spec.md#ops-01) — Compose a unified owner
  readiness view with component states, timestamps, reasons and next actions.
- [ ] [OPS-02](docs/implementation-spec.md#ops-02) — Expose the daemon/plugin
  revisions actually loaded and detect source drift requiring restart.
- [ ] [OPS-03](docs/implementation-spec.md#ops-03) — Add the call-diagnostic
  report command and redacted support export over existing metrics.
- [ ] [OWNER-01](docs/implementation-spec.md#owner-01) — Integrate future MSG-01
  inbox records into scoped owner lookup.
- [ ] [OWNER-02](docs/implementation-spec.md#owner-02) — Add the explicit owner
  voice workflow for selected note edits and target-confirmed clearing.
- [ ] [MSG-01](docs/implementation-spec.md#msg-01) — Add permitted message-taking
  and an owner inbox with delivery/state/retention handling.
- [ ] [REPORT-01](docs/implementation-spec.md#report-01) — Add automatic authorized
  finalized-transcript handoff and richer owner reports.
- [ ] [VOICE-01](docs/implementation-spec.md#voice-01) — Complete effective
  model/transcription facts and a number-versus-human identity explanation alongside
  the existing note, retention and continuity settings.
- [ ] [OFFICE-01](docs/implementation-spec.md#office-01) — Combine dated history,
  inbox records, commitments and unresolved operations into an owner overview.
- [ ] [OFFICE-02](docs/implementation-spec.md#office-02) — Add contact/preferences
  integration and connect captured commitments to task/completion receipts.
- [ ] [OFFICE-03](docs/implementation-spec.md#office-03) — Add concrete receptionist,
  meeting and escalation integration through authorized services.

## Remaining verification and rollout

- [ ] [WORKFLOW-01](docs/implementation-spec.md#workflow-01) — Complete other
  missing-capability, in-flight model-timeout and report-only dead-worker checks.
- [ ] [VERIFY-01](docs/implementation-spec.md#verify-01) — Run final integrated
  office, isolation, migration, package and documentation acceptance after its
  unfinished dependencies are ready.
- [ ] [DEPLOY-01](docs/implementation-spec.md#deploy-01) — Verify final implementation
  rollout after VERIFY-01; historical deployments do not verify current changes.
- [ ] [LIVE-01](docs/implementation-spec.md#live-01),
  [LIVE-02](docs/implementation-spec.md#live-02),
  [LIVE-03](docs/implementation-spec.md#live-03),
  [LIVE-04](docs/implementation-spec.md#live-04) — Complete the remaining owner,
  memory/isolation, scheduled-call and office rehearsals on the matching deployment.
- [ ] [INVEST-01](docs/implementation-spec.md#invest-01),
  [INVEST-02](docs/implementation-spec.md#invest-02) — Compare current-build latency
  and investigate static only with repeatable call-specific evidence.

## Additional future voice work

The separate [classic voice plan](docs/classic-voice-integration-plan.md) retains
CV-00–CV-08 for voice-turn routing, streaming and their acceptance. These are
future extensions; current feature availability is in
[compatibility](docs/compatibility.md#deferred-run-identity).

<a id="deferred-run-identity"></a>

## Upstream run-identity adoption

- [ ] **COMPAT-02** — Adopt the upstream exact admitted-run accessor when it is
  available and retire the bundled compatibility repair after native verification.
  The optional `--patch-hermes` path now supplies and verifies the accessor on
  the supported revision. Unpatched foreground `ask_hermes` remains independent.
  Track [Hermes PR #158333](https://github.com/NousResearch/hermes-agent/pull/158333)
  and keep the verified repair until HFP integrates and qualifies the upstream
  API; a merge alone does not switch the plugin. See
  [upstream status](docs/compatibility.md#upstream-identity-api-status).
  Never substitute provider request IDs, conversation routes, latest-run lookup
  or session prefixes as authority.

## Constraints

Reuse existing stores, scheduling, permissions, note reconciliation, transcript
paging and metrics. Preserve caller/profile isolation, approvals, opt-ins,
retention, revisions and single Bluetooth/audio ownership. Do not replay uncertain
external writes or create recurring briefings without an owner request.
See [security](SECURITY.md), [routing](docs/phone-routing.md),
[maintenance](docs/maintenance.md) and the
[implementation handoff](docs/implementation-spec.md#goal-prompt-for-another-session).
