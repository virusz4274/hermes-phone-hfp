# Compatibility

Hermes Phone targets Hermes users on Linux. A tested software interface does not
establish support for every Bluetooth adapter or handset.

| Component | Current target | Evidence / limitation |
| --- | --- | --- |
| Daemon Python | 3.11–3.13 | Host-based venv with matching distro D-Bus/GLib bindings; updates retain the recorded interpreter unless `--python` is explicit |
| Portable plugin Python | 3.11–3.14 | Package checks cover 3.13/3.14; local validation includes fresh Python 3.14 installation |
| Hermes | The checkout selected by the local Hermes launcher | [Foreground requests](#foreground-hermes-requests) and [exact run identity](#optional-exact-identity-repair) have separate requirements |
| MCP SDK | 1.x, >=1.27 | Daemon extra only; MCP 2 renamed FastMCP and is not a daemon target |
| Bluetooth host | Debian-family Linux, systemd; Raspberry Pi OS Bookworm/Trixie | Installer targets; fresh-machine validation is required on each platform |
| Phone / Bluetooth controller | HFP Audio Gateway + SCO over HCI | No universal handset/adapter claim; publish results with model and OS versions |
| Call audio | CVSD, 8 kHz mono PCM | Wideband mSBC is not implemented |
| Gemini Live | Default `gemini-4-live`, google-genai 2.x >=2.16 | `HFP_GEMINI_LIVE_MODEL` may override it; the configured account must have access to the selected model. Local configuration checks and individual rehearsals do not certify every model/audio scenario |
| Classic voice | Hermes STT/TTS, ffmpeg, and exact admitted-run identity | Disabled when exact run identity is unavailable; local speech prerequisites alone do not establish readiness |

The phone plugin's base package does not require the MCP SDK, uvicorn, or native
D-Bus/GLib bindings. This avoids replacing Hermes's own MCP dependency. Install
`hfp-mcp[daemon]` in the Bluetooth daemon's separate environment.

Hermes commits `02b10d6ae4e49dca0e5063824a85240d8abe0c9b` and
`c925e8bbc4db34232dd8ecbe2dd31b70af6b33c0` are reference test points.
HFP checks compatibility on the selected checkout. A new commit needs no
entry in a list, and a previously tested commit still has to pass the checks.

The [2026-11-27 reliability and installation report](reliability-installation-2026-11-27.md)
records a fresh matched `0.1.1rc2` daemon/plugin installation, source hashes and
authenticated bridge checks on the older Hermes revision. At that November 27 acceptance,
phone selection, Gemini credentials and caller routes were unconfigured; the
report does not establish current local configuration or live provider quality.

The fresh installer creates `.venv-<id>` directories and selects one through
`.venv`. Existing installations from before generation 1 require a
[full reset/purge and clean installation](maintenance.md#clean-install-boundary)
even if they already use wheels. Moving files or passing `--keep-config` does
not satisfy that boundary. Within generation 1, the [upgrade guide](upgrades.md)
explains the checks for existing configuration and data. The updater's
`--check` validates the recorded Python and application dependencies without
starting Hermes, building packages, or changing services. Different daemon and
Hermes Python minor versions are supported; native bindings must match the daemon
interpreter, not Hermes's interpreter. There is no automatic Python download.

`hfp-mcp doctor` checks each configured endpoint's authentication, bridge secret,
profile identity and Runs API capabilities. Conversation history requires compatible
native sessions. Foreground requests require compatible native session authority,
typed lineage and admission readers. Parallel/background tasks additionally require
exact admitted-run identity. The doctor reports a warning for unavailable features,
or an error when a configured primary classic voice route cannot run. Compaction
is optional and produces an explicit error
on unsupported runtimes. A passing local prerequisite check is not a live provider
health check.

The plugin uses Hermes's profile-scoped `persistence_assembly` and typed session,
message, and lineage repositories. Session creation/resume, compression lineage,
atomic guarded deletion, and profile isolation use the current contracts. The old
`hermes_state.SessionDB` and `hermes_state_runtime` integration paths are removed.
Manual compaction uses Hermes's shared compression service; a no-op compaction
check does not establish provider summarization quality. Native phone jobs use
`cron.jobs.use_cron_store` and the profile home context, rather than the scheduler's
private profile-scope helper.

### Foreground Hermes requests

Without the optional identity repair, Gemini can use `ask_hermes` to pass an
instruction to Hermes and return its result while the physical call stays active.
Only one foreground request is admitted per call at a time. The voice conversation stays
usable while Hermes works, and actions retain the caller's policy and normal
approvals. Notes-only callers cannot start agent execution.

Each request gets a fresh native session with one immutable idempotent admission.
Before every LLM/tool step, the bridge verifies the original native admission is
still started, the session or delegate/compression descendant belongs to that
root, and both the request lease and physical call binding remain live. It never
rebinds that root to a later request. Missing or ambiguous evidence denies use.
Completion, cancellation, hangup and confirmed conversation reset revoke the
request; native cancellation is cooperative and cannot undo an action already
performed. Retained phone dialogue remains separate from the execution session
and is supplied as untrusted context.

The bridge advertises `foreground_phone_requests` independently of exact run
identity. Old or incompatible bridges that omit this flag keep `ask_hermes`
unavailable. This compatibility path needs no Hermes core patch. It does not
enable independent parallel requests, persistent task controls or continuation
after hangup. With verified exact identity, the bridge can instead use its
reusable-session task path and advertise the additional capabilities below.
Upgrade the daemon and plugin together.

<a id="deferred-run-identity"></a>

### Exact run identity and feature availability

Hermes must identify the exact Runs request admitted for the current
execution. Neither a provider `api_request_id` nor a reusable approval route
can authorize a phone task. The two reference checkouts need the optional
repair below to expose this identity. Other checkouts can provide it directly.

When this identity is unavailable, the following limits apply.

- Gemini conversation, caller notes, retained dialogue/recall, native session
  reset/delete/compaction, and native scheduling remain available subject to
  their ordinary permissions and prerequisites.
- Foreground `ask_hermes` is available when `foreground_phone_requests` is true,
  using the separate authority checks above. Reusable-session delegation,
  parallel/background tasks and agent-based follow-up decisions remain
  unavailable. Persistent task controls are omitted from Gemini's declarations;
  unsupported direct task/run submissions are rejected before native admission.
- Classic voice and Gemini-to-classic fallback are unavailable because classic
  responses require Hermes agent execution. A primary classic route is rejected
  before the phone is answered.
- Native deterministic reminder/retry rules remain available. An outcome that
  requires an agent decision requests owner review without starting a decision
  run or claiming objective completion.

The bridge advertises `conversation_sessions` and `foreground_phone_requests` independently of
`parallel_phone_tasks`, `in_call_delegation`, and `automatic_followup_decisions`.
`readiness.run_identity` reports the missing interface explicitly. A missing or
unknown identity capability never enables the dependent background/classic tools.

### Optional exact identity repair

Add `--patch-hermes` to a fresh combined install with `--hermes-home`, or use
`hfp-mcp update --patch-hermes` on an installation created after the
[clean-install boundary](maintenance.md#clean-install-boundary). HFP remembers
the choice for subsequent updates. Without prior opt-in, default installation
leaves Hermes core unchanged.

The preview inspects the local launcher's Git checkout. There are two paths.

1. **Existing API.** HFP recognizes `gateway.session_api_turn.current_api_request_id()`
   or, if absent, `current_api_run_id()` with an active `api_execution.get()`
   context. HFP leaves the implementation in place. A matching name alone
   cannot establish that the function returns the correct request.
2. **Bundled repair.** Without a recognized API, HFP tries the bundled patch
   against temporary copies of the committed `gateway/session_api_turn.py`
   and `gateway/session_ingress.py`. Both edits require exact surrounding
   context. Changes elsewhere in the committed files can be compatible.
   The patch adds `current_api_request_id()` and obtains its value from the
   canonical API principal's committed admission.

Keep local edits out of both target files, including the Git staging area.
HFP recognizes an exact externally applied patch without taking ownership.
During the actual install or update, HFP takes the Hermes checkout lock
and rechecks the target files while the affected gateways are stopped.
Before writing a repair, it tests temporary copies of the proposed files.
It records the original contents and hashes, writes the files and repeats
verification on the installed checkout. If that final test fails, HFP only
restores files that still match the repair it just wrote.

**Both paths require isolated execution checks before restart.** These use a
disposable home and exercise real Hermes admission, plugin hooks, workers,
delegation, compression, concurrent callers, revocation and cancellation.
They cover parallel/background tasks and scoped agent follow-up decisions.
Missing or incorrect identity fails the check. If a participating local profile
routes calls to classic voice, including as a fallback, verification also
requires ffmpeg and both local Hermes speech adapters. The checks use no
models, phone calls or external delivery.

Successful repair makes the identity-dependent capabilities available, subject
to caller policies, opt-ins and remaining voice/provider prerequisites. It does
not establish speech quality or real-call acceptance. Reset and uninstall
reverse only exact HFP-owned changes. External and upstream implementations,
unrelated edits and stashes remain untouched. See
[maintenance](maintenance.md#optional-hermes-run-identity-patch) for commands and
[the original verification report](managed-hermes-patch-2026-11-28.md) for
the earlier revision.

### After a separate Hermes update

HFP does not intercept `hermes update`. After it completes, run
`hfp-mcp update --check`, then `hfp-mcp update` when ready. The preview
checks source compatibility. Only the actual update can reapply a remembered
repair and verify execution. Use `hfp-mcp doctor` afterward to check the
running gateway's capabilities.

| What you see | Next step |
| --- | --- |
| Changed checkout or verification pending | Run the update when ready. A new commit or changed target file needs fresh verification. |
| Local edits overlap the repair | Preserve your changes and review the two target files. Retry once the conflict is resolved. |
| Patch context no longer matches | Keep your data and patch selection. Use a compatible Hermes checkout or an updated HFP repair. Never force a patch. |
| Identity or speech verification failed | Check the reported interface or local speech prerequisites. Follow [update recovery](maintenance.md#failure-recovery) before restarting services. |

### Reference checks

On 2026-12-15 a disposable Git checkout at `02b10d6ae4` passed the stock
foreground, persistence and scheduling checks. The test used a fresh Hermes
home, a Hermes-generated launcher, a copy of its managed Python dependencies
and synthetic routes. The guarded repair passed exact request identity,
concurrent caller isolation, cancellation, background task and follow-up
checks. Local classic speech checks passed with a configured test route.
Removal restored the original file hashes. Native pause, resume, retirement
and reset checks preserved unrelated records. These tests used no live phone,
speech provider, model or message delivery.

### Upstream identity API status

These are historical observations from **2026-11-29**.

- [Hermes PR #158333](https://github.com/NousResearch/hermes-agent/pull/158333)
  was open and proposed the published accessor
  `hermes_cli.plugin_session.session_submission_id()`, including managed-worker
  propagation and checks against the executing turn.
- [Hermes PR #159657](https://github.com/NousResearch/hermes-agent/pull/159657)
  merged on 2026-11-24. Its session,
  cron, silence and lineage helpers do not include the exact request-ID getter.
  It mentions #158333 because both edit the API registry/documentation; that
  reference does not integrate the other PR.

The proposed `session_submission_id()` has a different contract from the
interfaces recognized above. A PR merge alone does not switch HFP to that
accessor. `COMPAT-02` in [the implementation backlog](implementation-backlog.yaml)
tracks adoption, verification and eventual retirement of the bundled repair.
See [validation](validation.md#hermes-compatibility-checks) for the isolated
checks and perform hardware and provider acceptance checks separately.

Record hardware results with phone model/OS, controller chipset, host OS/kernel,
BlueZ/WirePlumber versions, Hermes commit, voice backend, incoming/outgoing calls,
interruption, hangup/reconnect and restart behavior. Do not include caller IDs,
Bluetooth addresses, transcripts, or credentials in public reports.

## Call-type verification

On 2026-11-14, the operator confirmed ordinary cellular calling in this
installation, and two incoming WhatsApp voice calls were verified on a Samsung
Galaxy S26 Ultra running Android 17 (operator-reported). Captures confirmed
incoming call signaling and caller ID, successful `ATA` answering, active call
state, and Bluetooth SCO traffic in both directions. Gemini Live ran during both
calls, and the operator confirmed successful conversation. These checks used the
RFCOMM command-writer fix that preserves queued commands across polling timeouts.

The Linux host used kernel `6.18.60+rpt-rpi-v8`, BlueZ `5.82-1.1+rpt2`,
WirePlumber `0.5.8-2`, CVSD audio, and Hermes checkout
`2862fb0433a46db1cbb7aae85a28f0816d0e0bb7`. The exact controller chipset,
One UI version, and WhatsApp build were not recorded. This verifies incoming
WhatsApp calls on this setup; outgoing WhatsApp dialing and other handset/app
combinations remain unverified. Caller routing and permissions apply to these
calls just as they do to cellular calls.

Automatic call memory uses Hermes's `agent.auxiliary_client.async_call_llm` under
the routed profile scope, with no action tools. The bridge advertises
`call_memory_closeout` only when that interface exists. Provider availability and
extraction quality still require a live check. The dedicated `auxiliary.phone_memory`
task uses normal Hermes auxiliary routing and can be configured in the profile.

Notes APIs now return `revision` and require `expected_revision` for replacement
writes. Upgrade daemon and plugin together. Old clients that omit the revision
receive a validation error; stale revisions receive a conflict instead of
silently overwriting concurrent updates. Database additions are automatic and
preserve existing notes and transcripts.

## Native phone workflows

Phone objectives require Hermes native one-shot `no_agent` scripts, private profile `scripts/`, durable cron execution identities and firing fences, plus native Runs API sessions and idempotent admission. Missing capabilities leave requests unverified; there is no daemon-timer fallback. The isolated compatibility check exercises native phone job creation, revision-safe moves and cancellation without dialing or delivering messages.

Configurable reminder delivery also uses Hermes's native default home-destination
resolver and configured delivery-target discovery. The compatibility adapter
isolates these internal APIs. The isolated check covers a non-Telegram destination,
linked notification/callback moves and durable notification claims. Call-only
reminders need no gateway; notification jobs retain native delivery receipts and
show failures through phone status. Existing scheduled jobs are not rewritten.

See [the dated workflow evidence](hermes-owner-flow-verification-2026-10-08.md)
for the tested installation and pending real-call scenarios. A package version
alone does not identify a working-tree build; record its artifact digest and the
Hermes revision used for compatibility checks.
