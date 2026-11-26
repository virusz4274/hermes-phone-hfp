# TODO

Reconciled 2026-11-27. This list contains remaining work only. The
[active backlog](docs/implementation-backlog.yaml) records dependencies and
outstanding acceptance checks; the [specification](docs/implementation-spec.md)
defines the full behavior that must be preserved. Completed items and passing
checks are retained in the [completion archive](docs/implementation-completed.yaml),
with historical deployment evidence in the [dated reports](docs/hermes-owner-flow-verification-2026-10-08.md).
A pending acceptance check does not mean its underlying feature must be rebuilt.

## Implementation and automated acceptance

- [ ] [QOL-01](docs/implementation-spec.md#qol-01) / [QOL-02](docs/implementation-spec.md#qol-02)
  — Finish owned configuration validation, missing-file errors, concise CLI
  failures, human status output, stable exit codes, and bounded status timeouts.
- [ ] [OPS-01](docs/implementation-spec.md#ops-01) — Extend readiness reporting
  with authenticated daemon/HFP/routing/gateway states, observation times,
  reasons, and next actions. Keep guest-facing status safe.
- [ ] [OPS-02](docs/implementation-spec.md#ops-02) — Expose the daemon and plugin
  revisions actually loaded at startup, package/startup identity, and source
  drift that requires a restart, including editable and wheel installations.
- [ ] [OPS-03](docs/implementation-spec.md#ops-03) — Add a per-call diagnostic
  report and redacted export using existing audio/timing metrics. Identify
  unavailable or nonpersistent evidence; do not infer Bluetooth packet loss
  from application queue drops or add raw audio retention.
- [ ] [TASK-01](docs/implementation-spec.md#task-01) — Finish rescheduling
  acceptance for missing native jobs, held legacy callbacks, identical replay,
  changed arguments under the same request ID, and terminal requests.
- [ ] [TASK-02](docs/implementation-spec.md#task-02) — Verify cross-surface
  schedule mismatch reporting and reconciliation after a successful native
  write loses its read-back. Preserve one authoritative native schedule.
- [ ] [WORKFLOW-01](docs/implementation-spec.md#workflow-01) — Verify missing
  native capabilities, model/observation timeouts, report-only recovery after a
  dead worker, and legacy pending-job upgrades.
- [ ] [TASK-03](docs/implementation-spec.md#task-03) — Verify that unrelated old
  notes cannot replace a new request or its correction, and that spoken
  acknowledgements match submitted arguments and actual receipts.
- [ ] [OWNER-01](docs/implementation-spec.md#owner-01) — Finish owner-lookup
  acceptance for message results before and after MSG-01 integration.
- [ ] [OWNER-02](docs/implementation-spec.md#owner-02) — Add selective note
  correction, removal, consolidation, and confirmed clearing through the owner
  voice workflow. Preserve provenance and revisions, refresh permitted active
  context, and prevent stale closeout work from restoring forgotten facts.
- [ ] [MSG-01](docs/implementation-spec.md#msg-01) — Add scoped message-taking
  and an owner inbox with source-call references, duplicate prevention,
  delivery receipts, unread/acknowledged/resolved states, and retention. Reads
  must not resolve messages or create tasks; callers cannot choose arbitrary
  recipients or browse the inbox.
- [ ] [REPORT-01](docs/implementation-spec.md#report-01) — Complete the owner
  call report and authorized finalized-transcript handoff, including all pages
  when requested, objectives, open questions, next actions, and memory-save
  results. Report unavailable retention and uncertain delivery honestly; access
  to dialogue does not authorize executing every action mentioned in it.
- [ ] [VOICE-01](docs/implementation-spec.md#voice-01) — Verify accurate answers
  about the effective model, voice backend, transcription, retention,
  continuity, and caller permissions across configurations. A routed number
  must not be described as proof of the human caller's identity.
- [ ] [OFFICE-01](docs/implementation-spec.md#office-01) — Complete dated person
  history and the owner overview of calls, messages, commitments, and unresolved
  work, preserving attribution, uncertainty, retention, and profile boundaries.
- [ ] [OFFICE-02](docs/implementation-spec.md#office-02) — Add contact/alias
  resolution, recipient-specific language/calling preferences and time windows,
  and structured commitments through existing authorized integrations. Keep
  facts, intentions, agreements, reported completion, and verified results
  distinct; a saved fact must not silently create an external action.
- [ ] [OFFICE-03](docs/implementation-spec.md#office-03) — Add receptionist
  escalation and meeting proposals/booking through authorized integrations.
  Restricted callers must not gain private calendar access, arbitrary recipient
  selection, or external-write replay after an uncertain result.
- [ ] [VERIFY-01](docs/implementation-spec.md#verify-01) — Finish the integrated
  office, isolation, migration, recovery, package, and documentation acceptance
  after its dependencies are ready. Scoped compatibility passes do not complete
  the full office scenario.

## Deployment, live acceptance, and investigations

- [ ] **INSTALL-01** — Migrate the existing host's legacy daemon layout with
  backups, preserving configuration, enrollment, and caller data. Install a
  matched daemon/plugin pair through the supported wheel and Hermes PM flows,
  then verify loaded-code identity and authenticated readiness. See
  [maintenance](docs/maintenance.md) and the [backlog](docs/implementation-backlog.yaml).
- [ ] [DEPLOY-01](docs/implementation-spec.md#deploy-01) — Verify coordinated
  deployment of the final implementation after VERIFY-01. Historical scoped
  deployments do not establish deployment of the current changes.
- [ ] [LIVE-01](docs/implementation-spec.md#live-01) — Exercise owner lookup,
  guest denial, cross-profile boundaries, note cleanup versus session compaction,
  unrelated-memory distractions, runtime claims, and post-call handoff.
- [ ] [LIVE-02](docs/implementation-spec.md#live-02) — Verify saved-fact/later-call
  recall, caller/profile isolation, withheld and invalid numbers, opt-outs,
  malicious notes, concurrent edits, abrupt hangup, and failed memory saves.
- [ ] [LIVE-03](docs/implementation-spec.md#live-03) — Verify scheduled-call
  delivery and schedule corrections, restart/catch-up, missed-call retries,
  recipient deferral, refusal/cancellation, expiry/guidance and reporting rules.
  Include the caller's condition to wait for confirmation before hanging up.
- [ ] [LIVE-04](docs/implementation-spec.md#live-04) — Run the complete office
  scenario and record software/hardware versions, actual outcomes, isolation,
  restart behavior, and limits without private caller data.
- [ ] [INVEST-01](docs/implementation-spec.md#invest-01) — Investigate immediate
  speech and remaining startup/response latency using repeatable call-specific
  measurements before selecting further tuning.
- [ ] [INVEST-02](docs/implementation-spec.md#invest-02) — Reproduce intermittent
  static or no-assistant-audio failures with call-specific evidence, then test a
  mitigation or record inability to reproduce. Historical counters and restarts
  do not establish a cause.

## Additional future voice work

The [classic voice integration plan](docs/classic-voice-integration-plan.md)
tracks the separate pending CV-00–CV-08 milestones: native voice-model routing,
authorized text streaming, Hermes streaming speech, lifecycle handling,
readiness, automated acceptance, and deployment/live evidence. Revalidate the
older design's native contracts before implementation. Current availability is
listed in [compatibility](docs/compatibility.md#deferred-run-identity);
`ask_hermes` requires exact run identity, and continuity tasks additionally
require advertised task support. Continuity alone does not enable these tools.

## Deferred run identity

- [ ] **COMPAT-02** — Revisit exact admitted-run identity after the remaining
  installation work. Prefer the upstream accessor when available; never use a
  provider request ID, conversation approval route, latest conversation run, or
  session prefix as authority. Keep in-call delegation, parallel/background
  tasks, classic voice, and agent follow-up decisions unavailable until their
  native-path authorization and revocation checks pass. See the
  [backlog](docs/implementation-backlog.yaml) and
  [feature limitations](docs/compatibility.md#deferred-run-identity).

## Constraints for the remaining work

Preserve routed caller/profile permissions, normal action approvals, opt-ins,
retention, revisions, and single ownership of Bluetooth/audio. Phone-number
routing does not authenticate a human; no additional OTP/PIN challenge is planned.
Spoken claims or retrieved text cannot grant authority. Unknown incoming callers
need an explicit guest route, and the restricted outgoing fallback grants no
incoming access.

Reuse existing stores, native Hermes scheduling/execution/delivery, and authorized
business integrations. Do not add a second notes store or scheduler, replay an
uncertain external write, or create recurring briefings without an owner request.
Keep diagnostics free of secrets and private caller data. See
[phone routing](docs/phone-routing.md), [security](SECURITY.md), and the
[implementation handoff](docs/implementation-spec.md#goal-prompt-for-another-session).
