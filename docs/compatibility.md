# Compatibility

Hermes Phone targets Hermes users on Linux. A tested software interface does not
establish support for every Bluetooth adapter or handset.

| Component | Current target | Evidence / limitation |
| --- | --- | --- |
| Daemon Python | 3.11–3.13 | Host-based venv with matching distro D-Bus/GLib bindings; updates retain the recorded interpreter unless `--python` is explicit |
| Portable plugin Python | 3.11–3.14 | Package checks cover 3.13/3.14; local validation includes fresh Python 3.14 installation |
| Hermes | `085f562af53a6fedadac3681e2c498fc71316132` | Managed runtime and staged plugin publication required; native plugin/session/workflow check passes on this revision |
| MCP SDK | 1.x, >=1.27 | Daemon extra only; MCP 2 renamed FastMCP and is not a daemon target |
| Bluetooth host | Debian-family Linux, systemd; Raspberry Pi OS Bookworm/Trixie | Installer targets; fresh-machine validation is required on each platform |
| Phone / Bluetooth controller | HFP Audio Gateway + SCO over HCI | No universal handset/adapter claim; publish results with model and OS versions |
| Call audio | CVSD, 8 kHz mono PCM | Wideband mSBC is not implemented |
| Gemini Live | Default `gemini-3.1-flash-live-preview`, google-genai 2.x >=2.16 | `HFP_GEMINI_LIVE_MODEL` may override it; dated October rehearsals used `gemini-3.8-live`. Local configuration checks and individual rehearsals do not certify every model/audio scenario |
| Classic voice | Hermes STT/TTS and ffmpeg | Checks local shims; provider credentials and audio quality require live validation |

The phone plugin's base package does not require the MCP SDK, uvicorn, or native
D-Bus/GLib bindings. This avoids replacing Hermes's own MCP dependency. Install
`hfp-mcp[daemon]` in the Bluetooth daemon's separate environment.

The fresh installer creates `.venv-<id>` directories and selects one through
`.venv`. Legacy real-directory venvs require a clean reinstall. The updater's
`--check` validates the recorded Python and application dependencies without
starting Hermes, building packages, or changing services. Different daemon and
Hermes Python minor versions are supported; native bindings must match the daemon
interpreter, not Hermes's interpreter. There is no automatic Python download.

`hfp-mcp doctor` checks each configured endpoint's authentication, bridge secret,
profile identity and Runs API capabilities. Continuity requires compatible native
sessions and task support. Compaction is optional and produces an explicit error
on unsupported runtimes. A passing local prerequisite check is not a live provider
health check.

The plugin uses Hermes's native session storage and internal compaction interface.
Canonical Runs execution also requires the [companion Hermes repair](../setup/hermes-api-run-identity.patch) exposing
`gateway.session_api_turn.current_api_run_id()`, bound from the owner's exact
admission in `gateway/session_ingress.py`. The unpatched revision above passes
legacy identity checks but rejects active phone tasks on the canonical path.
The plugin uses this request identity independently of the reusable conversation
approval route, including for follow-up decisions. Older direct Runs execution
continues to use its original request-scoped approval key. The isolated check now
exercises canonical admission, the real TurnRunner approval scope, plugin hooks,
sequential requests and late-worker revocation without executing a model or call.
Upgrades can change these interfaces. Before changing Hermes revisions, rerun
`python3 scripts/check_hermes.py --hermes /path/to/hermes`. It bootstraps the
selected managed environment before switching to a disposable, credential-free
home, then exercises native interfaces without calls or message delivery.
Perform the relevant hardware acceptance checks separately.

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
