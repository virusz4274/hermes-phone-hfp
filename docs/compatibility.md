# Compatibility

Hermes Phone targets Hermes users on Linux. A tested software interface does not
establish support for every Bluetooth adapter or handset.

| Component | Current target | Evidence / limitation |
| --- | --- | --- |
| Daemon Python | 3.11–3.13 | Host-based venv with matching distro D-Bus/GLib bindings; updates retain the recorded interpreter unless `--python` is explicit |
| Portable plugin Python | 3.11–3.14 | Package checks cover 3.13/3.14; local validation includes fresh Python 3.14 installation |
| Hermes | `c925e8bbc4db34232dd8ecbe2dd31b70af6b33c0` (`v0.23.4` main) | Stock: persistence, scheduling and isolated foreground execution verified. Optional pinned patch: exact canonical identity and dependent task/follow-up authorization verified without models |
| MCP SDK | 1.x, >=1.27 | Daemon extra only; MCP 2 renamed FastMCP and is not a daemon target |
| Bluetooth host | Debian-family Linux, systemd; Raspberry Pi OS Bookworm/Trixie | Installer targets; fresh-machine validation is required on each platform |
| Phone / Bluetooth controller | HFP Audio Gateway + SCO over HCI | No universal handset/adapter claim; publish results with model and OS versions |
| Call audio | CVSD, 8 kHz mono PCM | Wideband mSBC is not implemented |
| Gemini Live | Default `gemini-3.1-flash-live-preview`, google-genai 2.x >=2.16 | `HFP_GEMINI_LIVE_MODEL` may override it; dated October rehearsals used `gemini-3.8-live`. Local configuration checks and individual rehearsals do not certify every model/audio scenario |
| Classic voice | Hermes STT/TTS, ffmpeg, and exact admitted-run identity | Disabled when exact run identity is unavailable; local speech prerequisites alone do not establish readiness |

The phone plugin's base package does not require the MCP SDK, uvicorn, or native
D-Bus/GLib bindings. This avoids replacing Hermes's own MCP dependency. Install
`hfp-mcp[daemon]` in the Bluetooth daemon's separate environment.

The [2026-11-27 reliability and installation report](reliability-installation-2026-11-27.md)
records a fresh matched `0.1.1rc2` daemon/plugin installation, source hashes and
authenticated bridge checks on this target. At that November 27 acceptance,
phone selection, Gemini credentials and caller routes were unconfigured; the
report does not establish current local configuration or live provider quality.

The fresh installer creates `.venv-<id>` directories and selects one through
`.venv`. This release also requires a
[full reset/purge and clean installation](maintenance.md#clean-install-boundary)
for older installation generations, including earlier wheel layouts. Moving
files or passing `--keep-config` does not satisfy that boundary. Later updates
within the new generation preserve data normally. The updater's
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

The stock Hermes target has no published plugin accessor for the exact admitted
Runs request. It already carries identity in private execution context; a
plugin-only adapter was prototyped against that context but is experimental and
not part of the shipped integration. The managed repair below is the current
supported HFP opt-in path.

The provider `api_request_id` and reusable approval route identify different
things and cannot authorize a phone task. `COMPAT-02` in
[the implementation backlog](implementation-backlog.yaml) now tracks adoption
and qualification of an upstream accessor, then retirement of the bundled repair.

With that accessor unavailable:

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
[clean-install boundary](maintenance.md#clean-install-boundary), to opt in to the
current bundled repair. Without
prior opt-in, default installation remains unpatched. The repair adds our
compatibility accessor `gateway.session_api_turn.current_api_request_id()` and
binds it only from the canonical API principal's committed admission. It is not
a published upstream plugin API. Model metadata and approval routing never
become execution identity. The bundled patch changes only
`gateway/session_api_turn.py` and `gateway/session_ingress.py` on the pinned target.

The installer pins the revision and both target files' full hashes, uses Hermes's
own checkout update lock, and refuses overlapping edits or unsupported targets.
Before restarting services, it requires real canonical admission, plugin hook,
worker/delegate/compression, concurrent caller, revocation and cancellation
checks to pass. The same proof exercises registered parallel/background task
admission and narrowly scoped follow-up decisions. No models or external actions
run in these checks. Missing identity cannot pass as a skip in patched mode.

Successful repair makes the identity-dependent capabilities available, subject
to caller policies, opt-ins and remaining voice/provider prerequisites. It does
not establish speech quality or real-call acceptance. The opt-in is remembered
outside the daemon environment, so subsequent HFP updates validate/maintain it
without another flag. Reset/uninstall reverses only exact HFP-owned bytes;
external/upstream accessors and unrelated edits/stashes remain untouched. See
[maintenance](maintenance.md#optional-hermes-run-identity-patch) for commands and
[the managed-patch verification report](managed-hermes-patch-2026-11-28.md) for
the tested installation and limits.

### Upstream identity API status

Checked on **2026-11-29**:

- [Hermes PR #158333](https://github.com/NousResearch/hermes-agent/pull/158333)
  is open and proposes the published accessor
  `hermes_cli.plugin_session.session_submission_id()`, including managed-worker
  propagation and checks against the executing turn. This is the existing
  proposal to track and qualify rather than submitting a duplicate.
- [Hermes PR #159657](https://github.com/NousResearch/hermes-agent/pull/159657)
  merged on 2026-11-24 and is already included in the target above. Its session,
  cron, silence and lineage helpers do not include the exact request-ID getter.
  It mentions #158333 because both edit the API registry/documentation; that
  reference does not integrate the other PR.

The proposed accessor has a different name and contract from our compatibility
getter. HFP does not currently consume it or automatically switch when a PR
merges. Keep the verified managed repair until HFP adopts the upstream API,
checks canonical Runs execution, hooks, task/follow-up authorization, descendants
and revocation on the supported revision, and safely retires owned patch bytes.

Before changing Hermes revisions, rerun
`python3 scripts/check_hermes.py --hermes /path/to/hermes`. It bootstraps the
selected managed environment before switching to a disposable, credential-free
home. The check exercises actual plugin, persistence, and scheduling APIs without
calls or message delivery. It also verifies foreground canonical admission,
execution scopes, real LLM/tool hooks, descendants, terminal and late workers,
revocation and native cancellation without a model. Missing exact-accessor
verification is reported as `SKIP`, separately from the passing checks. Perform relevant hardware and provider
acceptance checks separately.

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
