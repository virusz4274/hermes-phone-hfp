# Installation

**Already installed?** Start with `hfp-mcp update --check` and follow the
[upgrade guide](upgrades.md). A valid generation-1 installation can adopt
migration tracking without a reset. If the updater reports that your
installation predates the [clean-install boundary](maintenance.md#clean-install-boundary),
back up your data before considering a full reset.

This guide installs Hermes Phone from a fresh checkout on one Linux machine. Run commands from the repository root as the user who will own the phone service. The management command requests administrator access for host setup.

```bash
git clone --branch main https://github.com/virusz4274/hermes-phone-hfp.git
cd hermes-phone-hfp
```

`main` is the supported installation branch. Each commit can be installed.
Fresh installations start at the current migration level. Later updates run
only when invoked, follow the current branch's configured upstream and
require a clean fast-forward. Installed daemon code comes from a wheel, so
pulling alone does not change it. See [Maintenance](maintenance.md).

The checkout includes the daemon, plugin, host setup and examples. See
[compatibility](compatibility.md) before installing into Hermes.

The current Hermes integration uses typed persistence APIs. Without prior opt-in,
installation does not apply a core patch. Gemini conversation, notes/history
and scheduling can work without exact run identity. Foreground `ask_hermes`
uses a fresh, single-use native execution session while the call stays active.
Background tasks, classic voice and agent follow-up decisions remain disabled
without exact run identity.
Update the daemon and plugin together so both understand these capability flags.

With `--patch-hermes`, HFP checks the Hermes checkout selected by your launcher.
It verifies an existing compatible identity API or applies the bundled repair
if the source matches exactly around both changes. A new Hermes commit can
qualify without changing HFP. The install or update checks execution in
an isolated Hermes home. Fresh setup examples below show both choices.
Existing installations created after the clean-install boundary can opt in
with `hfp-mcp update --patch-hermes`. See
[patch maintenance](maintenance.md#optional-hermes-run-identity-patch) for
copyable commands, remembered consent, local changes and removal.

## 1. Prerequisites

- Debian-family Linux or Raspberry Pi OS Bookworm/Trixie, systemd and Python 3.11–3.13.
- A Bluetooth controller supporting SCO audio over HCI and a mobile phone supporting HFP.
- Hermes already installed with a working model/provider and at least its default profile configured.
- For Gemini Live: a Gemini API key. For classic voice or its optional fallback: working STT/TTS providers in the selected Hermes profile. `ffmpeg` is needed on the Hermes host as well as the Bluetooth host.

The daemon uses narrowband CVSD audio: 8 kHz, mono, signed 16-bit PCM. mSBC wideband audio is not implemented.

## 2. Install the Bluetooth daemon

For Gemini Live:

```bash
python3 setup/cli.py install --with-gemini --hermes-home ~/.hermes --hermes hermes --check
python3 setup/cli.py install --with-gemini --hermes-home ~/.hermes --hermes hermes
```

To opt in to the bundled Hermes identity patch instead, use this pair:

```bash
python3 setup/cli.py install --with-gemini --hermes-home ~/.hermes --patch-hermes --check
python3 setup/cli.py install --with-gemini --hermes-home ~/.hermes --patch-hermes
```

Choose one pair for fresh setup. With no previous opt-in, the first leaves Hermes
unpatched; the second records consent for later HFP updates. `--check` previews
without applying the patch or saving consent. The first installation across this
boundary starts with empty HFP configuration and data. `--keep-config` is only
for supported maintenance within the new installation generation. Follow the
guarded reset/reinstall flow with the same recorded Hermes home. Configuration
reuse supports a single HFP profile; see
[reset and removal](maintenance.md#disable-reset-and-removal).

For classic STT/TTS only, omit `--with-gemini`. Classic also requires exact run
identity and configured STT/TTS providers. Check readiness with `hfp-mcp doctor`
after configuring routes.

The first installation across this boundary requires a checkout without `.venv`,
an inactive phone daemon and no retained HFP configuration, history or plugin stores. It refuses
leftovers rather than importing or deleting them. It installs OS dependencies,
configures BlueZ/WirePlumber, creates a private
control token, and starts the HFP user service. Bluetooth is restarted during host
setup. With `--hermes-home`, it installs the plugin through Hermes PM and
stops/restarts a previously running user gateway through Hermes's activity guard;
it never forces interruption of active work. Omit `--hermes-home` for daemon-only
setup, or if you will install the plugin separately in step 3.

Installation publishes `~/.local/bin/hfp-mcp`, which works outside the checkout
and survives a missing daemon environment. Add `~/.local/bin` to your shell's
`PATH` if needed. Keep the source checkout at its recorded path.
Use `hfp-mcp disable` to stop phone assistance and restore normal Bluetooth audio;
`hfp-mcp enable` restores it. Neither command deletes your data or Bluetooth bonds.

The service user's host Python (default `/usr/bin/python3`) creates a
`--system-site-packages` venv at its final `.venv-<id>` path. A stable `.venv`
symlink selects it. Package building and non-editable wheel installation run as
that user, not root. Select another already installed, supported interpreter with
`--python /usr/bin/python3.13`; it must have matching D-Bus/GLib bindings. The
installer does not download Python or use Hermes's interpreter for Bluetooth.

`--check` performs preflight only and refuses existing layouts rather than
migrating them. Use `hfp-mcp update --check` for installations created after the
clean-install boundary.
Before changes, the fresh installer prints a private
configuration backup location. See [recovery](maintenance.md#recovering-a-failed-installation).

The daemon is a systemd **user service**. The installer enables it and enables user lingering, so it starts at boot without an interactive login. Manage it with `systemctl --user`; there is no second HFP system service to start.

### Pair a phone

Bluetooth pairing is managed by the Pi's HFP daemon and BlueZ, the Linux Bluetooth
service. Run enrollment on the Pi as the service user. The Hermes plugin uses the
enrolled phone through the daemon; it has no dedicated pairing tool.

If the installer did not adopt an already paired phone, open a pairing window
while no call is active:

```bash
hfp-mcp enroll --timeout 180
```

While that command is running:

1. Open the phone's Bluetooth settings and scan for devices.
2. Select the Pi's Bluetooth name. It usually matches its hostname; `bluetoothctl show` on the Pi displays the name under `Alias`.
3. Confirm the pairing prompt on the phone. The daemon accepts the Pi's side automatically.
4. In the paired device's settings, enable **Calls**, **Phone calls**, or **Call audio**, depending on the phone.

The first device requesting pairing claims the enrollment window. Enrollment
checks that it is a paired HFP phone, marks it trusted, saves its MAC as
`HFP_PHONE_ADDRESS` in `~/.config/hfp-mcp/.env`, and restarts `hfp-mcp.service`.
Discovery and pairing close when enrollment finishes or its timeout expires.
The timeout may be set between 30 and 600 seconds.

After enrollment completes, check the daemon and handset:

```bash
hfp-mcp doctor
```

BlueZ stores the Bluetooth bond and keys. `HFP_PHONE_ADDRESS` selects which
bonded handset the daemon accepts; entering a MAC alone does not pair a phone.
Reconnecting an enrolled handset does not require another enrollment window.

To replace the handset, wait until calls are idle and turn off Bluetooth on the
old phone. To remove its Bluetooth pairing and clear its HFP selection, run
`hfp-mcp unenroll`; it removes only the enrolled handset and preserves other
pairings, caller routes, and history. The phone service must be running so the
command can verify that the call is idle. You can also skip removal and leave its
bond in BlueZ. Then enroll the new phone as above. If the new handset has a
different SIM number, update `HFP_PHONE_SELF_NUMBER` before making outgoing
calls; unenrollment preserves that setting. Restart the daemon after editing its
environment. Unenrollment leaves `HFP_PHONE_ADDRESS=` blank in the daemon
environment so an older address in YAML cannot become selected again; enrollment
replaces the blank value with the new address.

Unenrollment operates on the local service and its Bluetooth adapter. It refuses
ambiguous shell or service overrides and adapter mismatches; resolve those settings
or remove the pairing manually after verifying the intended device.

### Phone address and environment

The installer creates `~/.config/hfp-mcp/.env` from [the current environment example](../setup/hfp-mcp.env.example).
The routing file is `~/.config/hfp-mcp/routing.yaml`, so both HFP configuration
files live in the same private directory. The selected Hermes profile still
keeps its own `.env` for Hermes settings. Older installations must follow
[the full reset and clean install](maintenance.md#clean-install-boundary).
The runtime does not discover or migrate the former default paths.

| Setting | Purpose |
| --- | --- |
| `HFP_PHONE_ADDRESS` | The selected phone's Bluetooth MAC; saved by enrollment. |
| `HFP_ADAPTER_ADDRESS` | The Pi's Bluetooth adapter MAC; set only when multiple adapters are attached. |
| `HFP_PHONE_SELF_NUMBER` | The paired handset's cellular number; prevents accidental calls to itself. |
| `HFP_AT_DIAL_TIMEOUT_SECONDS` | Seconds to wait for an outgoing dial acknowledgement, from 1 to 60; default 15. This is separate from the pairing timeout. |

Enrollment and installer environment migration remove obsolete
`HFP_PHONE_DEFAULT_ADDRESS` entries.
Only `HFP_PHONE_ADDRESS` selects the handset. Caller phone numbers in the routing
YAML select Hermes profiles and permissions separately from the Bluetooth MAC.

`HFP_MCP_DAEMON_URL` is the URL used by MCP clients and Hermes owner tools; they
share `HFP_MCP_BEARER_TOKEN`, so a second phone-plugin control token is unnecessary.

Optional settings stay visible as commented lines (`#HFP_...=...`) with short explanations. They are inactive until you remove the leading `#` and set a suitable value. Edit an existing active assignment instead of adding a duplicate. An absent option remains configurable later; leaving it absent or commented uses its default when one exists. Keep the model-specific guidance, timeout ranges and retention notes alongside the options.

## 3. Install the one Hermes plugin

Skip this installation command if step 2 already used `--hermes-home`.
The combined installer records one Hermes home and launcher for routine updates.
Installing a plugin separately does not add it to the daemon installation record.
This plugin-only command does not accept `--patch-hermes` or modify Hermes core.
Use the combined installer or its recorded update path for the managed patch.
An older plugin, HFP store or retained HFP profile settings are also subject to
the clean-install boundary.
Run the guarded full reset for that Hermes home before installing it again;
the plugin-only installer refuses to publish over an unrecognized installation.
For a new profile, install the plugin before adding HFP settings to its `.env`.

Select the home used by your existing managed Hermes installation. For a typical default installation:

```bash
python3 setup/install_hermes.py \
  --home ~/.hermes \
  --hermes hermes
```

Use `--hermes /absolute/path/to/hermes` if the launcher is not on PATH. The installer uses Hermes's published runtime command to select its current Python and dependencies. Managed Hermes with staged plugin publication support is required; the old `--python` option is no longer supported.

The installer stages `hermes_phone_plugin/` with the supporting `hfp_mcp` source and build metadata. Hermes PM publishes it to `~/.hermes/plugins/hfp-phone/`, installs the portable package into its managed environment, and enables the plugin. Package build inputs remain with Hermes's dependency snapshots, so moving the original checkout does not remove the installed package. The installer backs up replaced files outside plugin discovery, preserves other plugins and the selected profile's model settings, and creates no profile or gateway restart.

Hermes PM resolves the portable package with its own dependencies. The daemon-only MCP SDK, uvicorn, Gemini SDK, and native `dbus-python`/`PyGObject` bindings are excluded. The portable package supports Python 3.11–3.14; the Bluetooth daemon keeps its separate Python 3.11–3.13 environment. After a Hermes environment migration, rerun this installer and restart the gateway when idle; do not pip-install into a guessed Hermes venv.

## 4. Configure your first caller route

The Hermes installer automatically selects the routing YAML and writes its absolute path as `HFP_MCP_CONFIG` in both the daemon environment and the selected Hermes profile's `.env`. It preserves explicit custom selections during supported maintenance. A fresh setup uses `~/.config/hfp-mcp/routing.yaml`. Older installations must complete [the full reset and clean install](maintenance.md#clean-install-boundary); old default paths are not discovered automatically.

If the file is missing, the installer creates a private starter configuration with `numbers: {}` and a commented example. It never grants admin access to the sample number. Open the file printed by the installer:

```bash
nano ~/.config/hfp-mcp/routing.yaml
```

Set `phone.default_region` to your ISO country code (for example, `IN`, `US`, or
`GB`). It takes precedence over `HFP_DEFAULT_REGION`; both default to `IN` for
existing installations. Prefer full international E.164 numbers starting with `+`.

Inside `phone:`, replace `numbers: {}` with your own route, using your real calling number:

```yaml
  numbers:
    "+919876543210":
      endpoint: personal
      policy: admin
      continuity: true
```

Use **the number you will call from**, which is different from the paired handset's own SIM number. Keep the existing `endpoints` and `policies` sections. The [routing example](../setup/phone.example.yaml) shows the complete structure; Gemini Live is the default voice.

For known callers and guests, follow the [profile setup and short routing snippets](phone-routing.md#optional-guest-and-known-caller-profiles). The same example file includes those additions as commented sections. Prepare the restricted profile first and preserve your existing caller numbers.

For a custom location, pass `--phone-config /absolute/path/to/calls.yaml` to `setup/install_hermes.py`. That explicit option updates both path references. If existing daemon and Hermes paths disagree, the installer reports the conflict instead of silently choosing one. Separate hosts need a local copy on each host, as described in [multiple gateways](phone-routing.md#multiple-gateways).

The example selects the existing `default` Hermes profile, admin permissions and Gemini Live. Your normal Hermes approval rules still apply. Number matching is the identity basis for this route; caller ID is not cryptographic authentication.

For reminders requested during calls, optionally set
`phone.reminders.default_delivery` to `gateway`, `call`, or `both` in that YAML.
Omitting it preserves gateway-only reminders. Gateway notifications use Hermes's
configured default home destination, so no platform name is required. `call`
requires no messaging gateway. See [reminder delivery](phone-routing.md) for
overrides and linked callback management. Restart the affected Hermes gateway
and HFP daemon after changing this setting.

The example also sets `continuity: true` on that number route. This saves phone
dialogue in the daemon's existing database, resumes the caller's conversation,
and links a native Hermes task session. Existing routes remain unchanged until
you add this setting. Active dialogue remains until reset; archived dialogue is
retained for 30 days. See [conversation continuity](phone-routing.md#conversation-continuity)
for voice reset/delete controls and the required Gemini transcription settings.

For classic voice, set `voice: classic` and remove `fallback`. For Gemini startup
fallback, add `fallback: classic`. Both require exact run identity and working
STT/TTS in Hermes. Use the optional repair if Hermes lacks this capability.
An active conversation does not switch backends automatically.

There is no guest default in this initial configuration. To answer unknown callers, follow [guest and known-caller profiles](phone-routing.md#optional-guest-and-known-caller-profiles) after your own route works.

## 5. Set credentials

There are three separate credentials:

The YAML fields `token_env` and `bridge_token_env` contain **variable names**, not missing secret values. Keep the names in YAML and put the actual values in the environment files below.

| Credential | Used by | Configuration |
| --- | --- | --- |
| Daemon control token | Owner tools/MCP → HFP daemon | Generated by the Bluetooth installer; `HFP_MCP_BEARER_TOKEN` and private `control.token` |
| Hermes API key | HFP daemon → Hermes Runs API | Same value in daemon `HFP_HERMES_API_KEY` and Hermes `API_SERVER_KEY` |
| Phone binding secret | HFP daemon → phone plugin | Same value in both environments under `HFP_HERMES_BRIDGE_KEY`; different from the API key |

Generate two separate random secrets of at least 32 characters using your password manager. Edit the existing environment files; do not replace their other settings or put real secrets in the repository.

In `~/.config/hfp-mcp/.env`, set or uncomment these keys, editing existing assignments if present:

```dotenv
HFP_HERMES_API_KEY=<your-hermes-api-secret>
HFP_HERMES_BRIDGE_KEY=<your-different-binding-secret>
HFP_GEMINI_API_KEY=<your-gemini-api-key>
```

Omit `HFP_GEMINI_API_KEY` when using only classic voice. Keep the `HFP_MCP_CONFIG` line written by the installer; you do not need to enter that path again.

In the selected Hermes home's `.env` (normally `~/.hermes/.env`), set:

```dotenv
API_SERVER_ENABLED=true
API_SERVER_KEY=<same-value-as-HFP_HERMES_API_KEY>
HFP_HERMES_BRIDGE_KEY=<same-binding-secret-as-the-daemon>
```

```bash
chmod 600 ~/.config/hfp-mcp/.env ~/.hermes/.env
```

The same-user plugin and local CLI read the private HFP environment and control token automatically. For separate hosts/users, explicitly provision the daemon URL and control credential on the Hermes host; see [multiple gateways](phone-routing.md#multiple-gateways).

Hermes serves its API at `http://127.0.0.1:8642` by default. Keep the route's endpoint URL aligned with your gateway. See the upstream [Hermes API setup](https://hermes-agent.nousresearch.com/docs/user-guide/features/api-server).

## 6. Select Hermes tools

The `hfp_phone` toolset provides owner chat controls. Enable it for the chat platforms where you want to start calls or resolve pending approvals. The `hfp_caller` toolset supplies caller-scoped notes and registered caller-aware integrations.

In the selected Hermes home's `config.yaml`, configure `platform_toolsets.api_server` with the tools you want available over phone calls. For personal admin use, copy the toolset selection from your owner chat platform and include `hfp_caller`. Preserve any existing platform entries. Admin routing permits those tools; it does not change Hermes's own tool availability or approval settings.

Public/receptionist profiles need the stricter configuration in [guest and known-caller profiles](phone-routing.md#optional-guest-and-known-caller-profiles). Do not point a guest route at an unrestricted personal profile.

## 7. Validate and start

For full transcripts, set `HFP_FULL_TRANSCRIPTS=true` in `~/.config/hfp-mcp/.env`
before starting/restarting the daemon. This enables private, persistent text
records with the configured retention period; it does not record raw audio.
See [transcript access and exports](phone-routing.md#full-call-transcripts-and-timing).

Validate the configuration without contacting models or placing a call:

```bash
hfp-mcp route validate
hfp-mcp route explain +919876543210
```

Use your configured number in the second command. Check the selected profile, policy and voice backend.

Start the existing Hermes gateway with `hermes gateway` in a separate terminal and leave it running, or use `hermes gateway restart` if you already run its installed gateway service. The HFP installers do not install Hermes itself or create its gateway service. Then reload the daemon configuration:

```bash
hfp-mcp restart
hfp-mcp status
hfp-mcp doctor
```

Phone status should show `enabled: true` and `state: idle` between calls. This confirms that routing is loaded; run `doctor` to check gateway credentials, profile identity, required capabilities, and local voice prerequisites before a call. Provider access and audio quality still require a live test. Keep the Hermes gateway running while using phone assistance.

Call the paired handset from your configured number. Confirm that the right profile responds and two-way audio works. Then test an unknown caller and confirm it is declined, or handled by your explicitly configured guest profile. Complete the [hardware acceptance checks](phone-routing.md#hardware-acceptance) before unattended use.

`doctor --hermes-home /path/to/profile` checks a custom local Hermes home.
`doctor --offline` skips HTTP checks. Provider prerequisites being present does
not prove cloud credentials are accepted or that live audio will work.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Routing disabled | `phone.version: 1` exists in the YAML used by the daemon; restart after editing |
| Caller declined | `route explain` matches the normalized caller number; withheld numbers require a default route |
| Call ends while connecting | Hermes API/key, bridge secret, matching profile, required Runs API capabilities and plugin loading |
| Restricted profile rejected | Shared memory disabled, only caller-aware API tools enabled, no raw MCP servers |
| No owner phone tools | Enable `hfp_phone` in the appropriate Hermes chat platform's toolsets and restart the gateway |
| No audio | Phone call-audio setting, SCO-capable Bluetooth hardware, `doctor`, provider credentials |

```bash
journalctl --user -u hfp-mcp.service -n 80 --no-pager
hermes gateway status
```

If `journalctl --user` reports no journal files, read the service's entries in the system journal:

```bash
sudo journalctl _SYSTEMD_USER_UNIT=hfp-mcp.service -n 80 --no-pager
```

If an older installation failed with a read-only `/run/user/<uid>/hfp-mcp` error,
follow the clean-reinstall procedure for the new service definition; it creates
the private runtime directory before applying filesystem restrictions. Within
the current clean-install generation, recover a deleted daemon environment file
from an appropriate backup before an ordinary repair update. The fresh installer
does not import old data, repair an existing venv layout or recover provider
credentials automatically.

For adding profiles, caller notes, approval commands and extension APIs, continue with [Configuration and operations](phone-routing.md).

For updates, backups or removal, follow [Maintenance](maintenance.md). Routine
updates run only when you invoke `hfp-mcp update`. `hfp-mcp uninstall` previews
removal; add `--apply` to remove the installation while keeping saved HFP data,
or `--apply --purge` to delete that data too. Legacy real-directory `.venv`
installs require a clean reinstall. Fresh setup refuses retained history,
runtime state and plugin stores even within the current installation generation;
complete the appropriate [reset/purge flow](maintenance.md#disable-reset-and-removal)
before reinstalling.

### Updating task coordination

Ordinary task-coordination updates do not require Bluetooth re-enrollment.
Use `hfp-mcp update --check` and finish active calls and tasks before updating.
When a migration requires a backup, follow the [backup instructions](upgrades.md#operator-backups)
to preserve linked call, workflow, session and scheduler records together.
`hfp-mcp update` rebuilds the daemon wheel and publishes the matching
plugin through Hermes PM.

Those later updates preserve conversation/session history. This does not waive
the full reset required for older installations at this boundary. Set
`phone.max_phone_tasks: 2` and `phone.background_task_minutes: 30`, and opt in with
`background_tasks: true` only on the intended admin policy. Configure the
profile's native gateway home destination for external completion notices;
call-only reminders do not require one. No new service, sender plugin or cron job
is installed. See [natural task handling](phone-routing.md#natural-task-handling).

## Scheduled phone requests

Purpose-bearing owner calls and scheduled callbacks require the native Hermes
workflow capabilities listed in [compatibility](compatibility.md#native-phone-workflows).
The plugin does not provide a daemon-timer fallback. Configure a native gateway
home destination before promising phone outcome reports. Start with a read-only
status/doctor check; a saved schedule is not proof of a successful call or message.
Use [the workflow guide](hermes-call-workflows.md) for limits and live rehearsals,
and [maintenance](maintenance.md#native-phone-workflow-upgrade) before upgrading
an existing installation or reviewing held legacy callbacks.
