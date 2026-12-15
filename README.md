# Hermes Phone HFP — Incoming & Outgoing AI Phone Calls Using Your Own Phone and SIM

Hermes Phone HFP gives Hermes Agent two-way AI cellular calling: call your agent
from a regular phone, or ask your agent to make outgoing calls on your behalf.
It is an open-source phone plugin and self-hosted Linux gateway that connects a
physical mobile phone to Hermes Agent over Bluetooth Hands-Free Profile (HFP).
Your paired phone and SIM provide the phone number and cellular service; callers
use a different phone number.

- **Incoming calls:** Call the paired phone's number to talk to Hermes through an authorized route.
- **Outgoing calls:** Ask Hermes to call another number for a specific purpose.
- **Callbacks and reminders:** Schedule a call back, including configurable retries for missed calls.
- **Your phone and SIM:** Make and receive cellular calls without a cloud telephony provider.

Talk with Gemini Live, ask Hermes to use authorized tools, schedule calls and
callbacks, and configure caller-specific notes and permissions. No Twilio, SIP
trunk or virtual phone number is required. Gemini Live uses a cloud API and
requires its own credentials; carrier service and compatible Bluetooth hardware
are also needed.

See [compatibility](docs/compatibility.md) and
[validation guidance](docs/validation.md) for tested versions and hardware limitations.

Incoming WhatsApp voice calls have also been verified over HFP on a Samsung Galaxy
S26 Ultra. See [call-type verification](docs/compatibility.md#call-type-verification)
for the tested setup and scope.

With a compatible Hermes installation you can use Gemini conversation, notes,
native scheduling and foreground `ask_hermes` actions while you stay on the call.
Background tasks, classic voice, and agent follow-up decisions require exact
run identity. The [optional patch](docs/maintenance.md#optional-hermes-run-identity-patch)
uses a compatible Hermes API when available or adds the missing capability
when the source matches. Both paths require isolated execution checks.
See [current feature availability](docs/compatibility.md#deferred-run-identity).

## Frequently asked questions

### Can I call my Hermes Agent from my mobile phone?

Yes. Pair a separate mobile phone with the Linux host and configure an incoming
route for your number. Call the paired phone's SIM number to speak with Hermes;
unknown callers are declined unless you configure a guest route. See
[installation](docs/install.md) and [caller routes](docs/phone-routing.md).

### Can Hermes Agent make calls on my behalf or call me back using my existing SIM?

Yes. Hermes can place outgoing cellular calls through the paired phone and its
SIM, including owner-requested calls for a specific purpose and scheduled
callbacks. The destination must differ from the paired handset's own SIM number. See
[outgoing calls](docs/phone-routing.md#outgoing-calls-with-a-purpose).

### Can Hermes receive incoming cellular calls?

Yes. Incoming callers with an admitted route can be answered and connected to
the configured voice backend. Auto-answer and caller access are configurable.
See [caller routing](docs/phone-routing.md).

### Can I use an old smartphone as an AI telephone gateway?

A compatible smartphone with working cellular service can serve as the paired
phone. It must support the Bluetooth HFP Audio Gateway role, and the Linux
Bluetooth controller must support SCO audio over HCI. Compatibility varies by
phone and adapter; see [hardware limitations](docs/compatibility.md).

### Can I make AI phone calls without Twilio, SIP or a virtual number?

Yes. The paired mobile phone handles cellular calling using its own SIM and
number, so those telephony services are not required. The voice provider and
Hermes integrations still have their own configuration and service requirements.

### Can I run an AI phone assistant on a Raspberry Pi?

Raspberry Pi OS Bookworm and Trixie are installer targets. You also need a
compatible Bluetooth controller and phone, and should complete the documented
hardware checks on your setup. See [compatibility](docs/compatibility.md) and
[installation](docs/install.md).

### Can I schedule AI phone calls and retry missed callbacks?

Yes. Hermes can schedule calls and callbacks, and configurable retry delays can
make further attempts when a call is missed. Agent-based follow-up decisions
require exact run identity. Deterministic retries work without it. See
[call workflows](docs/hermes-call-workflows.md) and
[feature availability](docs/compatibility.md#deferred-run-identity).

### Can different callers have different permissions and memory?

Yes. Routes select caller profiles and permissions, while caller notes and retained
dialogue follow the configured memory and retention policies. Tool access is
limited by the route and normal approval rules. See
[caller configuration](docs/phone-routing.md).

## Install and manage Hermes Phone

**Already installed?** Run `hfp-mcp update --check`. When it reports that the
update is ready, run `hfp-mcp update`. You can skip commits. The updater works
out which steps are needed, preserves ordinary settings and stops if you need
to make a backup or intervene. It never resets an installation automatically.
See [Updating Hermes Phone](docs/upgrades.md) for backup, recovery and agent
instructions.

Existing generation-1 installations can adopt migration tracking without
resetting or converting data. Only installations predating that generation
need [the legacy clean-install procedure](docs/maintenance.md#clean-install-boundary).

**New installation?** HFP configuration lives in `~/.config/hfp-mcp/`.
`.env` holds credentials and runtime settings. `routing.yaml` holds caller
routes and permissions.

From a checkout of the newest version, run initial setup as your normal user:

```bash
python3 setup/cli.py install --with-gemini --hermes-home "$HOME/.hermes" --hermes "$(command -v hermes)"
```

For an installation created after this boundary without the global command,
bootstrap it with `python3 setup/cli.py update`. Installation/update creates
`~/.local/bin/hfp-mcp`; add `~/.local/bin` to `PATH` if your shell does not already
include it. Afterwards commands work from any directory without activating a
virtual environment. Run the CLI without sudo; it requests administrator access
only for host changes. Finish [phone, credential and caller-route setup](docs/install.md)
after a fresh installation.

To opt in to the bundled Hermes identity patch on an installation created after
the clean-install boundary:

```bash
hfp-mcp update --patch-hermes --check
hfp-mcp update --patch-hermes
```

For fresh combined setup, add `--patch-hermes` to the install command above.
With no previous opt-in, omitting it leaves Hermes core unchanged. HFP updates
remember the choice. A new Hermes commit needs no entry in a version list.

**After a separate Hermes update**, run `hfp-mcp update --check`, then
`hfp-mcp update` when ready. Only the second command can reapply a remembered
patch and verify it. If the checks fail, follow the reported instructions.
Keep your data and patch selection. See
[patch maintenance](docs/maintenance.md#optional-hermes-run-identity-patch)
for configuration-preserving updates, local changes and removal.

| Command | Purpose |
| --- | --- |
| `hfp-mcp --version` | Show the selected installation's recorded commit |
| `hfp-mcp status` | Readable installation, mode, audio, phone and work observations, with next actions; `--json` for automation |
| `hfp-mcp doctor` | Detailed prerequisite checks; supports `--offline`, `--json` and `--hermes-home` |
| `hfp-mcp enroll` | Open phone enrollment, then save the selected phone |
| `hfp-mcp unenroll` | Remove the selected handset's Bluetooth bond and clear its HFP selection |
| `hfp-mcp disable` | Stop HFP, pause owned phone work, restore normal Bluetooth audio and keep saved data |
| `hfp-mcp enable` | Reclaim HFP and resume only unchanged, authorized future work paused by this CLI |
| `hfp-mcp restart` | Restart an enabled daemon after configuration changes |
| `hfp-mcp update --check [--json]` | Preview the tracked update, required migrations and next action |
| `hfp-mcp update [--json]` | Update the matched daemon and plugin, applying eligible migrations |
| `hfp-mcp reset --check` / `--apply` | Preview/apply destructive cleanup for a fresh installation |
| `hfp-mcp uninstall --check` / `--apply` | Remove integration and owned host overrides; retain saved configuration/history |
| `hfp-mcp uninstall --apply --purge` | Also delete saved HFP credentials, configuration and history |

Updates follow the tracked source branch. Package metadata is generated
automatically; there are no manual RC bumps or required release tags. Version
and status output identify installed code even after the checkout moves forward.
See [source and installation identity](docs/maintenance.md#branches-and-package-versions).

Disable, enable, restart, install and update also support `--check`. Reset and
uninstall preview by default; deletion requires `--apply`. Missed times are never
run as catch-up calls. Changed, expired or uncertain work stays held for explicit
review. Uninstall cancels future phone work permanently, even when history is
retained; reinstalling does not revive it. Retained history and runtime/plugin
stores must be cleared before fresh installation, including within the new
installation generation.

Updates follow the current branch's upstream, whether `main`, `development` or
another tracked branch. Dirty, detached, untracked or diverged checkouts refuse
source synchronization; nothing is force-reset or automatically stashed. Use
`hfp-mcp update --no-pull` to install the selected checkout for local development,
offline repair or source-archive installations. `update --check` may fetch into a
temporary Git repository to inspect the target. It leaves your checkout,
installed services and data unchanged. Use `--check --no-pull` for local checks.

<a id="upgrading-an-old-installation-reset-and-reinstall"></a>

### Reset for a fresh installation

**For installations that require a full reset only.** First
[back up the data you need](docs/maintenance.md#backups). From the updated
source checkout, preview the deletion. The source dispatcher works even when
the old global command is missing.

```bash
python3 setup/cli.py reset --check
```

If you accept the loss of HFP data, apply the reset and install again. A
generation change requires clearing the configuration too.

```bash
python3 setup/cli.py reset --apply
python3 setup/cli.py install --with-gemini --hermes-home "$HOME/.hermes" --hermes "$(command -v hermes)" --check
python3 setup/cli.py install --with-gemini --hermes-home "$HOME/.hermes" --hermes "$(command -v hermes)"
```

Reset permanently deletes HFP credentials, routes, notes, call/transcript history,
recorded phone sessions and scheduled work. It restores normal Bluetooth audio
and keeps the recovery launcher so `hfp-mcp install` remains available after the
daemon environment is removed. Unrelated Hermes data, provider settings, jobs,
Bluetooth pairing and shared system packages remain. Unknown ownership, active
or unresolved work and unsupported custom storage paths refuse cleanup.
`hfp-mcp uninstall --apply --purge` is the alternative full-removal path. A default
uninstall retains data and does not satisfy this clean-install requirement.

After reset/install, configure the phone, Gemini key, binding credentials and
caller routes again. With no caller route, incoming calls are not admitted.
A reset clears the optional Hermes patch opt-in; add `--patch-hermes` to the
fresh install commands if you want it. Operator backups are separate and are
never restored automatically. Later updates from the new installation preserve
configuration and data normally.
A live service is not proof that calling or provider access works. See
[maintenance](docs/maintenance.md) for recovery and ownership limits.

### What you can do
- **Personal assistant:** Call Hermes to manage tasks and use your configured tools with normal approval safeguards. Calendar lookup and booking require an installed, authorized Hermes integration.
- **Receptionist routes:** Admit known or guest callers with isolated memory and explicitly permitted tools. Message delivery and appointment booking require caller-aware integrations; a built-in message-taking tool and owner inbox remain planned.
- **Voice and continuity:** Gemini Live supports conversation and interruption. Caller notes follow the route memory policy; retained dialogue requires continuity or transcript configuration. Authorized background work can continue after hangup and report through configured Telegram delivery.

**Start with [Installation](docs/install.md).** It covers Bluetooth pairing, the Hermes plugin, credentials, your first caller route and startup checks.

Use [Configuration and operations](docs/phone-routing.md) for caller profiles, voice and approvals, and [Maintenance](docs/maintenance.md) for updates, backups and guarded removal.

Use the single [routing example](setup/phone.example.yaml) for admin access and optional known-caller/guest routes. The [environment example](setup/hfp-mcp.env.example) keeps optional settings commented out with short explanations; enable only those you need.

For rehearsal and video demonstrations, use the [manual feature checklist](docs/manual-feature-checklist.md) or its [browser version](docs/manual-feature-checklist.html) to record results and follow the suggested demo sequence.

## What gets installed

There are two running components and one plugin source folder:

| Component | Location in this repository | Responsibility |
| --- | --- | --- |
| HFP daemon | `src/hfp_mcp/` | Owns Bluetooth, call routing, audio and the Gemini Live/classic voice backends |
| Hermes phone plugin | `hermes_phone_plugin/` | Integrates phone execution, evidence and caller permissions with native Hermes scheduling, decisions and delivery |
| Installers and examples | `setup/` | Installs the daemon and plugin into their respective Python environments |

`hermes_phone_plugin/` is the **only Hermes plugin to install**. The installer copies it to `<Hermes home>/plugins/hfp-phone/`; its implementation is in the installed `hfp_mcp.hermes_bridge` module. No separate Hermes phone platform or awareness plugin is needed.

```mermaid
flowchart LR
    phone[Paired mobile phone] <--> daemon[HFP daemon: routing and voice]
    daemon <--> gateway[Existing Hermes gateway: selected profile]
    gateway --- plugin[Phone plugin: authorized call execution and evidence]
    gateway --- native[Native Hermes: schedules, follow-up decisions and delivery]
```

## Calls and profiles

- Map your number to your personal profile with admin permissions and normal Hermes approvals.
- Map known callers to profiles with explicitly allowed caller-aware tools.
- Configure a guest default if you want unknown callers answered; otherwise they are declined.
- Automatically save dated caller facts, decisions, and commitments after hangup, with duplicate protection and a visible save result. Keep enabled transcripts for detailed recall.
- Choose `gemini_live` for native voice or `classic` for the profile's STT/TTS providers. Classic can also be an explicit Gemini startup fallback.

Profiles are optional: one personal profile is enough to start. The installer does not create profiles. Routing, permissions, auto-answer and voice selection live in one `phone` YAML section. See [Configuration and operations](docs/phone-routing.md) for additional profiles, caller memory, approvals and integration development.

## Toolsets and capabilities

Hermes Phone cleanly separates concerns across four layers:

### 1. Owner Phone Controls (`hfp_phone` toolset)
Available in your Hermes owner chat channels (e.g. Telegram, Discord, CLI) to control telephone operations:
- `hfp_phone_start_call`: With a purpose, create an immediate native Hermes phone workflow. Acceptance confirms scheduling, not completed conversation. Purpose-free use remains raw manual call control.
- `hfp_phone_caller_read` / `hfp_phone_caller_update`: Read or replace a number's saved notes from owner chat, using the same routed memory as phone calls. Read notes first and supply the returned revision as `expected_revision` when replacing them. For remembered facts and call summaries, use notes first; consult transcripts when notes are insufficient or exact dialogue is requested.
- `hfp_phone_status`: Inspect live call/routing state and profile-scoped requests, attempts, schedules, and decisions.
- `hfp_phone_schedule_call` / `hfp_phone_reschedule_callback`: Create or move a native Hermes call job using the callback ID, revision and stable change request ID. Hermes owns bounded follow-up; status retains decisions and schedules, with gateway notices for exhaustion, expiry or outcomes requiring guidance. See [the workflow guide](docs/hermes-call-workflows.md).
- `hfp_phone_schedule_reminder`: Deliver reminders requested during calls by gateway notification, callback, or both. Set `phone.reminders.default_delivery` in the existing YAML; Hermes selects its configured default gateway destination automatically. Explicit delivery requests override the default. Set `phone.callbacks.retry_delays_minutes: [10, 30, 60]` for four total missed-call attempts; `[]` disables retries. Callbacks preserve the current purpose, support recipient-requested times, and keep receipts in diagnostics. See [reminder configuration](docs/phone-routing.md).
- `hfp_phone_cancel_callback`: Cancel future attempts of a request; ending an already admitted call requires a separate hangup.
- `hfp_phone_owner_lookup`: Read permitted notes, call metadata or retained transcript excerpts with filters and continuation cursors. Admin callers can also use Gemini's `owner_call_lookup`.
- `hfp_phone_transcripts`: List past phone calls or read detailed transcripts when full transcript retention is enabled.
- `hfp_phone_approval`: Explicitly approve (`once`) or deny (`deny`) pending tool execution requests prompted by in-call tasks.

New outgoing destinations do not need a number route. With one configured Hermes
endpoint they receive Gemini conversation and per-number notes automatically;
incoming access and private tool permissions still require their own configured
route. Existing number routes retain their permissions. See
[outgoing calls](docs/phone-routing.md#outgoing-calls-with-a-purpose) for details.
Purpose-bearing calls require the recipient's resolved profile to match the
originating Hermes gateway's profile; lookup grants do not authorize calls across
profiles.

### 2. Caller Context & Memory Tools (`hfp_caller` toolset)
Provided to Hermes during a call to interact with caller-specific data without leaking cross-caller information:
- `hfp_caller_read`: Read persistent notes and facts saved specifically for this caller's phone number.
- `hfp_caller_update`: Save or update persistent notes for this caller (e.g. preferences, agreed details).
- `hfp_caller_recall`: Search and retrieve retained spoken dialogue from earlier calls with this caller.

### 3. Real-Time Spoken Conversation (Gemini Live)
During an active call, Gemini Live streams audio bidirectionally over the 8 kHz SCO Bluetooth link and coordinates with Hermes:
- **Delegated Action (`ask_hermes`):** Real-world actions (calendar lookups, meeting bookings, smart home triggers, reminders) are delegated to Hermes through its native Runs API. Gemini never executes arbitrary tools directly or approves its own actions.
- **Task Coordination (`hermes_task`):** Informs the caller of task progress and allows steering or cancellation. For substantial tasks, Gemini can designate the task to continue after hangup (`continue_after_call: true`), delivering completion results directly to the owner via native Telegram.
- **Conversation Continuity (`phone_session` & `phone_recall`):** Resumes dialogue across calls, provides confirmed voice-reset and history-deletion controls, and preserves conversational context.

### 4. Administrative CLI (`hfp-mcp`)
Run on the Linux host to manage routing, health, and phone enrollment:
- `hfp-mcp doctor`: Verify BlueZ health, credentials, profile connectivity, and voice backends.
- `hfp-mcp route validate` / `explain <number>`: Test phone number normalization and rule matching.
- `hfp-mcp caller inspect` / `forget`: Review or clear stored notes for a given caller.
- `hfp-mcp transcript list` / `show`: View or export retained call transcripts.
- `hfp-mcp enroll`: Pair a handset on the Pi through the daemon's Bluetooth agent, save its MAC, and restart the daemon. See [pairing and replacing a phone](docs/install.md#pair-a-phone) for the phone-side steps.
- `hfp-mcp unenroll`: Remove the selected handset's Bluetooth pairing and clear its HFP selection when no call is active.
- `hfp-mcp-server --transport stdio`: Stdio proxy to the running daemon for local MCP clients.

Calendar, booking, and custom business workflows are supplied by standard Hermes skills and integrations. Restricted callers only have access to tools that enforce caller ownership; see the [registration contract](docs/phone-routing.md#integrations).

## Development

See [TODO](TODO.md) and the [implementation backlog](docs/implementation-backlog.yaml)
for remaining reliability/office features and separate automated, deployment,
and live acceptance work. Completed items and passed checks are kept in the
[completion archive](docs/implementation-completed.yaml).

The [classic voice expansion design](docs/classic-voice-expansion.md) analyzes
reusing Hermes voice-model routing and streaming speech for headless phone calls.
It describes proposed work, not capabilities already enabled by configuration.
The [classic voice integration plan](docs/classic-voice-integration-plan.md)
defines implementation milestones and acceptance checks.

See [Contributing](CONTRIBUTING.md) for environment creation without changing
Bluetooth services. Once the environment exists:

```bash
.venv/bin/python -m pip install -e '.[daemon,dev,gemini-live]' -c setup/test-constraints.txt
.venv/bin/python -m pytest -q
```

The suite covers Bluetooth transport, routing, caller isolation, Gemini integration, cancellation, permissions and installation. Telephone audio and provider quality require the [hardware checks](docs/phone-routing.md#hardware-acceptance).

## Security and license

Caller ID selects permissions but does not authenticate a person. Keep normal
Hermes approvals enabled for admin callers. Voice is processed by your configured
providers; transcript storage and conversation continuity are separate settings.
Read [Security and data handling](SECURITY.md) before configuring callers.

### License, reuse and credit

Hermes Phone is open source under the [MIT license](LICENSE). You can use, modify,
fork and include it in your own projects, including commercial products. Keep the
copyright and permission notice from `LICENSE` with copies or substantial portions
of this software. Dependencies retain their own licenses.

If you build something with Hermes Phone, a mention in your README, acknowledgements
or list of open-source dependencies would be appreciated. For example:

> Uses [Hermes Phone](https://github.com/virusz4274/hermes-phone-hfp)
> by virusz4274 and contributors, licensed under MIT.

This acknowledgement is optional and does not replace the required license notice.

Bug fixes, new integrations, documentation improvements and compatibility reports
are welcome. Please consider contributing improvements back so everyone can benefit;
see [Contributing](CONTRIBUTING.md) to get started. MIT permits private modifications
and does not require publishing changes or submitting pull requests.
