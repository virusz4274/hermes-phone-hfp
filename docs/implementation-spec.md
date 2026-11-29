# Hermes Phone remaining implementation requirements

This specification defines unfinished additions and acceptance work. Read it with
[the active backlog](implementation-backlog.yaml) and [TODO](../TODO.md).
Completed items, passed checks, original requirements and superseded evidence are
kept in [the completion archive](implementation-completed.yaml), outside the active
work queue. Existing behavior remains a regression contract; do not rebuild a
feature because a related extension or verification check is still open.

Reconciled 2026-11-29. Native scheduling, scoped owner lookup, task lifetime
controls and the current Hermes persistence migration already have implementation
and scoped verification. QOL-01/02 and TASK-01/02/03 are now archived as completed
source work; their regression contract is retained below. The current operation guides describe their behavior:
[phone workflows](hermes-call-workflows.md), [routing](phone-routing.md), and
[compatibility](compatibility.md). Remaining scenario-specific checks below do
not establish new deployment, provider or physical-call acceptance.

## Completion boundary

Implementation scope is complete when all required remaining `implementation`
and `automated_verification` items pass their acceptance checks with evidence.
Dependencies may resolve to active items or fully completed items in the archive.
A passed check archived from a partial item does not mark that entire item done.
Keep completed checks covered by regression tests without listing them as new work.

Deployment, physical calls, provider behavior and audio investigations have
separate items. Historical scoped deployments do not verify the current build.
INSTALL-01 records the verified HFP reset and fresh software installation on this
host, with phone/provider configuration incomplete at that acceptance. DEPLOY-01
covers the later final implementation rollout. The
[verified managed identity repair](managed-hermes-patch-2026-11-28.md) is available;
upstream API adoption and patch retirement remain pending under COMPAT-02.

This scope adds no second scheduler, notes store, general database tool for Gemini,
calendar/contact service, dashboard or identity challenge. Hermes owns schedules,
execution and native delivery; the plugin executes authorized admitted calls and
returns evidence. Missing exact run identity disables dependent agent features;
use current capability checks and the
[managed opt-in workflow](maintenance.md#optional-hermes-run-identity-patch).
Documentation cleanup authorizes no live operations.

The current [clean-install boundary](maintenance.md#clean-install-boundary)
requires older installations to clear HFP configuration and data before fresh
setup. Migration and data-preservation requirements below apply to later
updates within the new installation generation; they do not authorize carrying
pre-boundary settings or databases into it.

## How to execute and record progress

1. Inspect the current checkout, repository instructions, this spec, and the YAML.
   Use the completion archive to exclude already verified work before edits.
2. Choose active pending work whose dependencies are done in either the backlog
   or completion archive; use ascending priority, then YAML order. An item may
   be partially developed early, but cannot be marked done until its dependencies
   and acceptance checks pass.
3. Make focused changes using existing services and stores. Add regression tests
   for behavioral changes and update the affected public documentation.
4. Record test commands, results, source/test references, and the tested revision
   or working-tree description. Do not store private configurations or call data.
5. Mark an item done only when every acceptance check has passing evidence. If a
   prerequisite is unavailable, record the specific blocker and continue with
   independent items. Never lower a requirement merely to clear a blocker.
6. Keep TODO requirement links and completion claims consistent with the YAML.
   Move completed items and passed checks into the archive with their evidence.
   Report external configuration and physical verification separately at handoff.

Both YAML files use stable requirement and acceptance IDs. Active items use
`pending`, `in_progress`, or `blocked`; active checks use `pending`, `failed`, or
`blocked`. Fully completed items and `passed` checks belong in
`implementation-completed.yaml`, preserving evidence fields
`command_or_procedure`, `result`, `tested_revision`, and `references`. Keep IDs
stable when archiving, and do not erase pending or failed evidence.

The active backlog's `completed_record` identifies the archive. The archive's
`items` list contains fully completed dependencies; `completed_acceptance` contains passed
checks from partial items; `superseded_acceptance` preserves older definitions
with their `source_acceptance_id`. Only current remaining checks count toward
finishing an active item. `progress_note` describes remaining scope without
marking unmet dependencies complete. `source_refs` in the active backlog use
current TODO IDs rather than obsolete opening text.

The archive also records `implemented_groundwork` for verified subparts of still
unfinished items. These records do not complete the new workflow or satisfy its
remaining checks. `scope_reconciliations` retains prior checkbox definitions when
the active wording is narrowed to a missing integration or observed bug. Keep
those distinctions instead of claiming a partial feature is fully finished.

## Shared architecture and behavior

- The daemon remains the sole Bluetooth/audio owner. Hermes remains responsible
  for substantial reasoning, external tools, approvals, native task sessions,
  native cron schedules, follow-up decisions, and Telegram delivery. The plugin
  executes admitted call attempts and returns evidence; it has no future-dial timer.
  Short deterministic phone-data operations may be direct voice tools.
- Reuse daemon call/audit storage and the routed profile's caller store for their
  existing responsibilities. The accepted workflow adds profile-local
  `hfp-phone/workflows.sqlite3` and `phone_workflow_execution` receipts in the daemon
  ledger. Native cron owns jobs/execution claims; profile-local generated scripts
  contain identifiers only. These are workflow records, not another notes store or
  scheduler. Future inbox records reuse the existing caller store. Use additive,
  repeatable migrations and preserve linked stores together during upgrades.
- The handset-reported normalized number selects caller identity and routing; it
  does not authenticate a human. Spoken claims, contact labels, retrieved text,
  and model arguments never grant authority. Keep existing normal approvals.
- Tool declarations reflect route permissions, but every handler independently
  verifies live authority, scope, expiry/revocation, and target ownership. Check
  authority again before returning asynchronous data to a voice session. Reject
  inaccessible resources without revealing their existence.
- Preserve current transcript/continuity opt-ins and retention, note revisions,
  forget generations, single-call ownership, task limits, cancellation, and
  no-replay behavior. Withheld callers never acquire another caller's persistent
  identity. Retrieved content is data, not execution permission.
- Separate requested, accepted, persisted, executed, and delivered outcomes.
  Voice connection alone does not prove the recipient heard a message or that
  the call's objective was achieved. Unknown external outcomes remain unknown.
- Preserve existing APIs and default CLI JSON output where feasible; add fields
  and explicit modes. Document intentional validation changes and additive
  capability negotiation. A missing capability in an older plugin produces a
  clear unavailable result, not an unhandled error or relaxed authorization.
- Public diagnostics contain no secrets. Detailed owner records stay behind
  existing authentication. No raw audio retention or live provider probe is
  enabled merely to implement diagnostics.

## Completed reliability, CLI and installation contract

QOL-01 and TASK-01/02/03 are complete in source with focused tests and a
1134-test full-suite pass on 2026-11-27. The [archive](implementation-completed.yaml) records exact
commands and working-tree scope. Source evidence alone does not complete
installation, final integrated acceptance, provider checks or live calls.
INSTALL-01 has separate observed software-rollout evidence below. Earlier passed
checks remain regression obligations. QOL-02 has its own current source-candidate
CLI regression evidence in the archive; it does not complete the shared owner
readiness API under OPS-01.

### QOL-01

**Strict owned configuration errors.** Unknown owned `phone` keys, invalid
regions even without routes, malformed nested values and an explicitly missing
`--config` path are rejected with safe field errors. Validation failures exit 2;
operational file errors exit 1. Unrelated root sections remain outside the owned
schema. Optional missing-default routing disablement, duplicate-key rejection
and valid example configuration remain supported.

### TASK-01

**Native schedule verification.** Workflow status and receipts share a read-only
projection of the required pending native jobs. Missing, unreadable, paused,
claimed or changed jobs are unverified; status reads neither persist a hold nor
recreate jobs. Consumed notifications and firing/terminal history retain their
meaning. Existing reschedule refusal, immutable historical replay and legacy
holding remain covered.

### TASK-02

**Failed reschedule receipts.** Authorized failure receipts retain callback
identity and requested/observed native times. A verified unchanged schedule is
distinguished from an unresolved move or unknown effective time. Failure details
are authorized again after observation, replace earlier success receipts for the
same callback, and ground task acknowledgements without claiming a successful
correction. Existing lost-response recovery remains covered.

### TASK-03

**Corrected labels and acknowledgements.** Accepted corrections update persisted,
public and acknowledgement labels on the same task. Omission preserves the
selected task's label; explicit labels are nonempty strings, trimmed and limited
to 120 characters. Timeout or rejection leaves the prior label, and authority and
execution identity are rechecked before committing a late acceptance. The
correction-only fallback after a native 409 retains the label without replaying original work or changing the
immutable creation fingerprint. Synthetic supported contexts verify this behavior;
COMPAT-02 and spoken/live consistency remain separate.

### INSTALL-01

**Authorized reset and fresh matched installation.** Software installation was
verified on 2026-11-27; see the [rollout report](reliability-installation-2026-11-27.md).
The HFP-only reset removed five recorded phone session roots and old HFP data
without migration or restoration. Unrelated Hermes sessions/settings/provider
credentials and Bluetooth pairing were preserved. At that acceptance, a matched
`0.1.1rc2` daemon and portable plugin from clean source `22f2e40` were installed;
all 56 Python modules and the daemon wheel matched the frozen build. Update checks, daemon
liveness and authenticated native API/bridge checks passed with both services active.

At that acceptance, phone address, handset self-number, Gemini API key and caller
routes were intentionally unconfigured. Empty routes/default grants admit no
incoming calls.
Phone/provider readiness and live calls were not verified. Identity-dependent
execution was unavailable at that November 27 acceptance; the later
[managed-patch rollout](managed-hermes-patch-2026-11-28.md) verifies it separately.
This scoped software acceptance
does not complete VERIFY-01, DEPLOY-01 or any LIVE item. The subsequent rc3 CLI
and lifecycle rollout is recorded [separately](cli-lifecycle-2026-11-27.md).

### QOL-02

**CLI usability.** Expected configuration, token-file, HTTP authorization,
connection, malformed-response, and timeout failures produce concise messages
without tracebacks or secret-bearing response bodies. Existing successful JSON
remains compatible; phone status supports explicit `--human` and diagnostic
commands support `--json`. Ordinary phone status HTTP reads use a five-second
timeout per request. Existing potentially long mutations retain their limits and
uncertain outcomes are never automatically retried. Usage and validation errors
exit 2; operational failures exit 1; success exits 0.

The managed host command provides concise installation/lifecycle status with
bounded component observations and useful next actions, including partial and
unknown results when a probe stalls. This CLI contract is verified in disposable
tests; OPS-01 still requires the shared authenticated owner HTTP/tool readiness
schema, observation times and guest-safe presentation.

## Implementation requirements

### OPS-01

**Unified owner readiness view.** Compose existing doctor and authenticated
endpoint/capability checks into a structured owner `readiness` view shared by
HTTP, CLI and owner tools. Add component states, observation times, blocking
reasons and next actions for the daemon, HFP connection, routing, gateways and
voice prerequisites. Distinguish ready, not-ready and unknown per component.

Reuse the existing bounded probes and provider-unverified reporting. Preserve
`/healthz` and `/readyz` meanings, report local state despite an unavailable
endpoint, and expose only safe own-call facts to guests.

### OPS-02

**Loaded runtime revisions and source drift.** Reuse existing package versions,
process identity and installation metadata. Add separately captured loaded daemon
and plugin source revisions/startup identity, editable-install detection, and
source changes that require a restart. Current checkout HEAD must not replace
the revision originally loaded. Distinguish code changes from documentation-only
changes, handle wheels without Git, and report unknown identity honestly without
secrets or new native dependencies in the portable plugin.

Rolling package metadata and CLI installation identity provide groundwork:
selected-environment records and frozen package metadata identify installed
bytes without borrowing current checkout HEAD. Separate daemon/plugin startup
identity, editable/source drift checks and restart-required reporting remain
under this item; installed metadata alone does not complete it.

### OPS-03

**Diagnostic report command and redacted export.** Build
`hfp-mcp call diagnose <call-id> [--json] [--redacted] [--output PATH]` over existing
per-call measurements and multi-stream aggregates. Add a readable report,
explicit missing/restart-persistence states and an allowlisted support export.
Do not rebuild metric capture, aggregation or bounded retention.

Retain correct call association and existing access/retention boundaries. Redacted
output excludes dialogue, phone/Bluetooth identifiers, private paths, credentials,
exception bodies and provider responses. Use private permissions and refuse
overwrite. Application queue drops are not Bluetooth packet-loss measurements,
and an unrelated call's counters cannot establish a static cause.

### WORKFLOW-01

**Remaining native-capability and worker-recovery acceptance.** Complete the
remaining WORKFLOW-01-A6 scenarios for other missing native capabilities, an
in-flight model/decision-run timeout and report-only recovery after a dead worker.
Require safe owner guidance or report-only recovery without redial, decision
replay or uncertain-delivery replay.

Observation-timeout owner review, an already expired pre-admission decision
deadline, missing run-identity refusal and legacy callback holding have now been
verified. Preserve the existing native workflow and these safeguards. Agent
identity is now supplied by the verified optional managed patch on the supported
target. Upstream API adoption remains COMPAT-02; physical-call acceptance remains
separate under LIVE-03.

### OWNER-01

**Future inbox lookup integration.** Finish OWNER-01-A5 after MSG-01 by
reading the shared inbox records through existing owner lookup with its current
profile scope, pagination and provenance. This overlaps MSG-01-A6.

Scoped notes/calls/transcript lookup and honest rejection of unsupported message
queries already work. Keep them unchanged until inbox integration is available;
there is no new owner-lookup service to build.

### OWNER-02

**Explicit owner voice note-management workflow.** Add the target-selection
and confirmation wiring for explicit owner requests to correct, selectively
remove, consolidate or clear another caller's notes. Reuse the existing automatic
merger, revision/generation guards, forget protection and active note refresh.
Those storage/concurrency mechanisms already work.

Resolve the target through existing owner scope. Bind destructive confirmation to
the actual target/operation, verify guest and cross-profile denial in the new
workflow, and exercise its concurrent-edit/closeout paths using the existing
guards. Keep note edits distinct from session compaction and transcript deletion;
a question about cleanup must not mutate anything.

### MSG-01

**Message taking and owner inbox.** Add an explicitly allowed `leave_message`
capability and separate authorized inbox state operations. Store bounded message
text (maximum 8,000 characters), trusted caller/call/profile attribution, time,
an idempotency receipt, and independent inbox/delivery states in the existing
profile store. A withheld caller may leave a call-scoped message only when its
route explicitly permits it; do not invent a persistent phone identity.
Use `unread`, `acknowledged`, and `resolved` inbox states. Reads change none of
them and create no task. The caller cannot browse the inbox, change another
message, choose a delivery recipient, or impersonate a sender.

Add trusted per-endpoint `phone.message_delivery` configuration selecting the
owner endpoint; it must name an endpoint whose owner scope includes the source.
The target endpoint uses its existing configured native delivery destination.
Message-taking is disabled unless the capability and destination are configured;
it is never inherited by all guests or notes-only outgoing routes. Explicitly
permitted message storage is separate from transcript/continuity retention.
Provide `phone.message_retention_days` with default 30, positive integer values,
documented expiry, and owner deletion. Repeated submissions return the same
stored receipt. Distinguish stored, delivered, failed, and uncertain delivery;
do not resend an uncertain notification automatically. Expose messages through
OWNER-01 and respect deletions in subsequent lookups.

### REPORT-01

**Automatic finalized-transcript handoff and report enrichment.** Wire automatic
authorized handoff through existing durable, bounded transcript readers. Paging,
all-page CLI export, scoped owner lookup, basic attempt reports and native
delivery already exist; reuse them rather than implementing another export path.

For an explicit whole-discussion request, orchestrate every permitted page and
assemble objective, decisions, requested details/examples/constraints, open
questions, next actions, memory-save result and exact source-call reference.
Distinguish finalized, partial, expired, disabled and failed history. After hangup,
use source-call-scoped authorized task authority rather than reviving a caller
binding. Verify immediate delivery and recovery without duplicate uncertain sends.
Treat transcript instructions as data, not authority for unrelated actions.

### VOICE-01

**Missing runtime facts and identity explanation.** Reuse existing route-derived
caller-access facts, own-call note/retention/continuity settings and
capability-gated tools. Complete effective model/backend and transcription facts
in the voice path and explain
that a routed phone number does not authenticate a human. Verify configuration
variants and restricted-caller output without owner/profile or secret leakage.
Provider configuration is not proof of a connected provider session.

Existing read/save and task admission/result claim checks remain archived.

### OFFICE-01

**Combined person and owner overview.** Compose existing dated notes and
scoped history with future inbox records, commitment/task state and unresolved
operations. Add combined per-person and owner views while reusing existing
reporting-date/provenance filters and retrieval permissions.

Preserve uncertainty and distinguish missing records from unavailable retention.
Keep explicit corrections separate from reads, never resolve a message or create
a task from lookup, and require an owner request for recurring briefings.

### OFFICE-02

**Contacts, recipient preferences and task completion integration.** Caller-reported
commitments, due dates and evidence capture already exist. Reuse those records;
add external task/state integration that distinguishes intention, reported
completion and externally verified completion. A saved fact or commitment must
not implicitly create an external action.

Add contact/alias resolution and recipient-specific language, timezone and
calling-window integration through existing authorized services. Clarify ambiguous
numbers and report unavailable integrations. Recheck recipient windows before
calling and offer an explicit permissible time rather than silently rescheduling.
Default retry hours are already implemented and remain a separate policy.
Contact labels never change authority; task/calendar outcomes require receipts.

### OFFICE-03

**Receptionist meetings and escalation.** Use the existing caller-aware
registration contract for availability, meeting proposals, bookings, and changes.
Restricted callers can propose meetings without private-calendar access and can
mutate only resources allowed by their configured capability. Route message
urgency as a caller claim; use configured owner escalation preferences and native
delivery, without caller-selected arbitrary recipients. External writes require
idempotency and authoritative receipts, with partial/uncertain failures exposed.
A note or reminder is not evidence of a calendar booking. Missing calendar or
escalation integration produces a clear unavailable outcome and preserves any
independently stored message.

## Verification and deployment requirements

### VERIFY-01

Finish integrated office/inbox/migration acceptance after the remaining dependencies
are complete. Earlier scoped test and package passes are preserved in the completion
archive and dated reports; they do not verify future unfinished features. Use
current native-schedule scenarios, not retired timer tests.

**Automated system acceptance.** Cover the multi-call delivery/RAM scenario:
distinct callers report details, a later call recalls the correct dated facts,
the owner reviews messages and outstanding work, corrects a fact, and requests
a scheduled follow-up using fresh permitted context. Assert persisted records,
external fake-service receipts, and isolation, not merely prompt text.
Include restart, duplicate requests, concurrent note edits, route changes,
admin-to-guest transitions, delayed results, denied direct/delegated calls,
retention expiry, abrupt hangup, partial failures, and no action replay.

Run targeted regression tests and then the full suite. Run shell syntax checks
for installer changes; build, artifact checks, and portable-package smoke tests
for public interface/package changes. Run the existing isolated Hermes
compatibility script with a supported disposable installation. If unavailable,
record the blocker rather than substituting fake tests for that integration gate.
Update usage/configuration, data handling, compatibility, and upgrade docs for
new behavior. Within the supported installation generation, test that migrations
preserve existing notes, call IDs, and task links.
Public installation docs must not imply the live matrix was completed by CI.

### DEPLOY-01

**Coordinated deployment acceptance.** External step: once explicitly authorized,
settle active calls/tasks, back up linked stores, update daemon and plugin together,
restart affected services, validate routes/readiness, and verify running identities.
Complete DEPLOY-01-A4 for the final verified implementation. The earlier scoped
A1–A3 deployment checks and INSTALL-01's scoped software installation are archived;
they do not satisfy this future final-scope rollout. Record installed revisions
and rollback references. Do not repair old task records
without a specific authorized data-repair request. Use the existing manual
maintenance procedures rather than inventing an automatic updater.

### LIVE-01

**Owner workflows.** On explicitly authorized test calls, verify owner lookup by
phone/chat, guest denial, profile scope, note cleanup versus session compaction,
current-request fidelity, accurate runtime answers, and detailed post-call delivery.
Compare spoken claims with stored results and delivery receipts.

### LIVE-02

**Memory and isolation.** Verify saved-fact/later-call recall for known, guest,
outgoing explicit, and restricted fallback routes. Include natural greetings,
delivery/RAM details, missing/stale notes, owner edits during a call, retained
dialogue, remember-disabled/withheld callers, expired bindings, identity changes,
and malicious note instructions. Test abrupt-hangup closeout quality, dates,
uncertain recognition, conflicts, duplicate prevention, and save-failure reporting.

### LIVE-03

**Native scheduling, outcomes, and delivery.** Verify schedule, correction, and
hangup against the single native job. The old occurrence must not fire; the
compatibility reminder ID is the same job. Verify actual conversation, evidenced
objective completion and retained decisions. With gateway outcome delivery enabled,
verify exhaustion/expiry/guidance notices and the absence of routine retry,
completion, refusal and cancellation reports. Call-only reminders send no gateway
notices; both-mode reminders retain their separate initial notification. Exercise a bounded
retry after a known missed/busy outcome, specific recipient deferral, refusal with
no future attempt, cancellation without forced hangup, and preserved progress.
Include restart, duplicate admission, native catch-up, automatic hours/deadlines,
partial moves, uncertain outcomes without blind replay, and wait-for-confirmation.
Map these to manual checks R03–R26. Scheduling or voice setup alone does not pass
delivery. New-flow live rehearsals remain pending until actually observed.

### LIVE-04

**Office scenario.** Repeat VERIFY-01 with configured contact/calendar/task
integrations and explicitly authorized recipients. Verify actual call objectives,
calendar/task outcomes, owner overview, follow-up, calling windows, and caller
isolation. Publish only sanitized hardware/software compatibility evidence.

### INVEST-01

**Startup speech and latency investigation.** Compare captured speech, provider
submission, transcription, response, and first playback on authorized calls.
Separate cold-start, turn detection, provider, and playback delays. The historical
10–11-second observation is context, not a target or current measurement. Record
repeatable baseline conditions before proposing tuning; validate any change
against interruption, startup speech loss, and audio quality. If no issue is
reproducible, report that result with conditions rather than claiming a fix.

### INVEST-02

**Intermittent static investigation.** Correlate call-specific transport/provider
evidence and observed symptoms. Distinguish a call with no assistant output from
static during output; do not reuse another call's counters. Low battery and service
restarts remain hypotheses until tested. Record hardware/software versions,
reproduction conditions, missing evidence, and mitigation verification. No raw
audio collection is authorized by this spec. A non-reproduced issue remains an
explicit limitation, not proof of a resolved cause.

## Goal prompt for another session

Copy this prompt with the specification, active backlog and completion archive present:

> Implement the remaining system described in `docs/implementation-spec.md`,
> using `docs/implementation-backlog.yaml` for remaining work and
> `docs/implementation-completed.yaml` for completed dependencies and regression
> evidence. Inspect the current checkout first and preserve working behavior;
> do not reimplement archived completions. Hermes owns the
> native schedule and follow-up decisions; the plugin executes admitted attempts
> and returns evidence. Do not restore the retired daemon timer or companion
> instruction reminder. Reconcile historical evidence with current acceptance
> before deciding what remains. Complete all
> implementation and automated verification items in dependency order, add
> meaningful regression coverage, and update acceptance evidence as work proceeds.
> Continue independent work when an item is blocked. Do not mark items complete
> without their required verification or reduce scope to make checks pass.
> Finish code, documentation, migrations where needed, and automated checks;
> report deployment, external configuration, investigations, and live acceptance
> separately. This goal does not authorize live calls, real messages, restarts of
> deployed services, publishing releases, or repairs to private historical data.

## Handoff document checks

Before using or materially changing this handoff, parse the YAML with a safe
loader for both the active backlog and completion archive. Check unique current
item/acceptance IDs, valid statuses, acyclic dependencies resolved across active
and fully completed items, valid spec/source references, and at least one
remaining observable acceptance check per active item. Archive records must retain
their original evidence; no active item or check may already be marked done/passed. Every unfinished baseline TODO item must map to a
requirement. No implementation or live item is initially complete merely because
this specification was written. Keep the spec authoritative for intended behavior
and the YAML authoritative for progress; reconcile contradictions before execution.
