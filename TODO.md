# TODO

Reconciled 2026-11-27 against implementation and scoped behavior checks.
This queue names remaining gaps. Details and dependencies are in the
[active backlog](docs/implementation-backlog.yaml) and
[specification](docs/implementation-spec.md). Verified work is in the
[completion archive](docs/implementation-completed.yaml).

## Remaining fixes

- [ ] [QOL-01](docs/implementation-spec.md#qol-01) — Reject unknown owned keys,
  invalid empty-route regions and explicitly missing configuration files with
  actionable field errors.
- [ ] [TASK-01](docs/implementation-spec.md#task-01) — Stop advertising a missing
  primary native job as a verified scheduled call.
- [ ] [TASK-02](docs/implementation-spec.md#task-02) — Retain callback identity and
  requested/effective times in failed rescheduling tool/task receipts.
- [ ] [TASK-03](docs/implementation-spec.md#task-03) — Update persisted/public
  task labels and acknowledgement data when the caller corrects a task.

## Remaining feature integration

- [ ] [QOL-02](docs/implementation-spec.md#qol-02) — Add concise operational CLI
  errors, human status output, stable exit codes and five-second status reads.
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
- [ ] [VOICE-01](docs/implementation-spec.md#voice-01) — Supply missing effective
  model/transcription/retention facts and a number-versus-human identity explanation.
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
- [ ] **INSTALL-01** — Migrate the existing host's legacy environment layout and
  install a matched daemon/plugin pair with backups and loaded-code checks.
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

## Deferred run identity

- [ ] **COMPAT-02** — Revisit exact admitted-run identity after the remaining
  installation work. Keep dependent execution unavailable until native-path
  authority and revocation checks pass. Never substitute provider request IDs,
  conversation routes, latest-run lookup or session prefixes as authority.

## Constraints

Reuse existing stores, scheduling, permissions, note reconciliation, transcript
paging and metrics. Preserve caller/profile isolation, approvals, opt-ins,
retention, revisions and single Bluetooth/audio ownership. Do not replay uncertain
external writes or create recurring briefings without an owner request.
See [security](SECURITY.md), [routing](docs/phone-routing.md),
[maintenance](docs/maintenance.md) and the
[implementation handoff](docs/implementation-spec.md#goal-prompt-for-another-session).
