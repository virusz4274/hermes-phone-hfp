# Maintenance

Installations, updates and destructive resets are explicitly invoked.
There is no background auto-update or automatic full uninstall. `main` is the
normal install source; there is no separate release branch or per-fix tagging process.

## Everyday commands

Run `hfp-mcp` as the service user. The launcher lives in `~/.local/bin`, uses the
host Python standard library, and stays available if the daemon venv is broken.
Keep the source checkout at its recorded location. Only fixed host configuration
changes request `sudo` access.

| Command | Effect |
| --- | --- |
| `hfp-mcp status [--json]` | Observe installation, mode, service, audio and phone state within a five-second budget |
| `hfp-mcp doctor [--offline]` | Check configuration, prerequisites, authentication and capabilities |
| `hfp-mcp enroll` | Open a bounded pairing window and select a handset |
| `hfp-mcp unenroll` | Remove the selected handset's bond and clear its HFP selection while idle |
| `hfp-mcp disable [--check]` | Pause owned future work, stop/disable HFP and restore normal Bluetooth audio; keep data |
| `hfp-mcp enable [--check]` | Restore HFP audio ownership and service; resume only eligible jobs paused by this installation |
| `hfp-mcp restart [--check]` | Restart an enabled, idle daemon after configuration changes |
| `hfp-mcp update [--check] [--json] [--no-pull] [--keep-config] [--patch-hermes] [--python …]` | Preview or run a tracked branch update, including any migration steps |
| `hfp-mcp update --prepare-backup` | Pause safely and list what the operator must back up before migration |
| `hfp-mcp update --backup-confirmed <operation-id>` | Continue this update after making and checking the backup |
| `hfp-mcp update --cancel-backup` | Close a pending backup window before migration begins |
| `hfp-mcp reset [--apply]` | Preview by default; apply deletes HFP configuration, credentials, state and installation, restores audio, and keeps the launcher for reinstall |
| `hfp-mcp uninstall [--apply] [--purge]` | Preview by default; apply removes installation and future automation, keeping saved HFP data unless `--purge` is selected |

Advanced commands such as `phone`, `route`, `caller` and `transcript` remain available;
use `hfp-mcp --help` and subcommand help. Existing successful JSON interfaces are
preserved. Usage/validation failures exit 2; operational failures exit 1. Status
reports observations, and `doctor` checks software prerequisites; neither proves
that a provider accepts its credentials or that a live call has working audio.

Fresh setup uses `python3 setup/cli.py install --with-gemini --hermes-home ~/.hermes`.
Installations predating generation 1 must use the [full reset and clean install](#clean-install-boundary).
The absence of a global launcher alone does not imply a reset. From the
recorded checkout use `python3 setup/cli.py update --check`. Source scripts remain available
for advanced use. `setup/update.py`
uses the unified update dispatcher; `setup/install_hermes.py` publishes only the
plugin through Hermes PM and does not restart the gateway.
The public installer holds the management lock throughout host setup. Run the
low-level `setup/install.sh` fallback only when other management commands are
stopped.

Setup creates a routing path/starter YAML, but does not choose caller routes,
create Hermes profiles or provision provider credentials. Follow
[Installation](install.md) to finish these steps. Local profiles beneath the
recorded Hermes home are included when their HFP stores/registrations prove
ownership; remote/custom layouts require separate management.

## Updating an installation

Start with the [upgrade guide](upgrades.md). The first update that records a
migration level adopts valid generation-1 installations at level zero. It
requires no data conversion. Earlier generations still require a
[full reset and fresh setup](#clean-install-boundary). A newer or conflicting
migration history needs the correct source revision. The updater never
resets data automatically.

1. Finish active calls and native phone work. Commit or otherwise preserve local
   source changes. `hfp-mcp update --check` performs read-only source, layout,
   interpreter, native-binding, dependency and configuration checks. It can
   fetch a missing target into a temporary Git repository to read the upgrade
   registry. It leaves local refs and files alone. Use `--check --no-pull`
   for the selected checkout only.
2. Run `hfp-mcp update` as the service user. It requires a clean tracked branch,
   fetches its upstream and permits only a fast-forward. It never switches
   branches, discards commits, stashes edits or upgrades the Hermes revision. The
   optional identity patch below can modify its verified source files. Use
   `--no-pull` to build an explicitly selected local revision, for offline repair
   or development. A preview does not build or execute downloaded code.
   Follow the reported action if an update needs manual intervention or an
   [operator backup](upgrades.md#operator-backups).
3. The updater builds a non-editable replacement wheel in its final
   `.venv-<id>` directory before cutover. It closes admission, snapshots and pauses
   owned jobs and uses Hermes's normal gateway stop guard. Where an automatic
   conversion is required, it waits for backup confirmation and verifies the changes
   before publishing the matching plugin through PM and atomically switching
   the `.venv` symlink.
4. Previously running services are restarted. The original enabled/disabled mode
   is preserved. Liveness is checked before reopening admission. Only unchanged,
   authorized, strictly future jobs paused by this operation can resume; missed,
   edited, revoked, manually paused or uncertain jobs stay held for review.
5. Check `hfp-mcp status`, `hfp-mcp doctor` and the relevant
   [hardware acceptance checks](phone-routing.md#hardware-acceptance).

The venv's `hfp-install.json` records the installation generation, migration
level and history digest, host Python,
selected extras, Hermes home and launcher, management-state location, source
revision and wheel hash. Supported updates
retain configuration and Gemini selection. They do not run apt or restart
Bluetooth, and never pip-mutate Hermes's managed environment. A stopped
installation with its record intact can be repaired even if daemon Python is
missing. Foreground/custom gateways must be stopped manually; automatic handling
uses the standard user services.

For an update that must leave environment and routing files unchanged, use
`hfp-mcp update --keep-config` (add `--no-pull` to use the current checkout).
This first requires existing consistent routing selections and management-file
pins, skips environment synchronization, and preserves those files during plugin
publication. The updater refuses this option if a pending migration must
change configuration. Preview with `--check` and retry an unfinished update
with the same `--keep-config` choice.

### Optional Hermes run-identity patch

Foreground `ask_hermes` works without a core patch. Background tasks, reusable
sessions, classic voice and agent follow-up decisions require exact run
identity. With `--patch-hermes`, HFP verifies that capability and can add it
if Hermes lacks it. Caller permissions, feature opt-ins and provider
prerequisites still apply.

On an installation created after the clean-install boundary, preview and apply
the opt-in as the service user:

```bash
hfp-mcp update --patch-hermes --check
hfp-mcp update --patch-hermes
```

Add `--keep-config` to both commands to preserve environment and routing bytes;
the [existing-file requirements above](#updating-an-installation) still apply.
Add `--no-pull` to use the current HFP checkout. For fresh combined setup:

```bash
python3 setup/cli.py install --with-gemini --hermes-home ~/.hermes --patch-hermes --check
python3 setup/cli.py install --with-gemini --hermes-home ~/.hermes --patch-hermes
```

Use a current HFP checkout whose install/update help lists `--patch-hermes`.
Fresh setup requires `--hermes-home`; add `--hermes /absolute/path/to/hermes` if
the launcher is not on PATH. The plugin-only `setup/install_hermes.py` cannot opt
in or establish the daemon's managed Hermes home.

With no previous opt-in, omitting the flag leaves Hermes core unchanged. After
opting in, normal HFP updates remember the choice and validate/maintain the patch
without repeating the flag. **Omitting the flag does not opt out.** Consent and
ownership are recorded separately from daemon environments, by default under
`~/.local/state/hfp-mcp-management/hermes-patches/` (or beneath the selected
management-state location). `--check` reads the plan but does not patch, build,
restart services, run the native proof or save consent.

HFP checks the actual Hermes checkout. A new commit can qualify without an
HFP code change. If Hermes already supplies a compatible identity API, HFP
tests it in place. Otherwise the bundled patch must match the exact source
context around both edits. HFP stops if the match is unsafe or local edits
overlap the repair. It never stashes user changes or touches existing stashes.
Review the reported files and preserve local work before retrying. See
[how compatibility is verified](compatibility.md#optional-exact-identity-repair).

During the actual install or update, HFP publishes the plugin and checks real
Hermes execution in a disposable home while the affected gateways are stopped.
It tests a proposed repair before changing the checkout and again after
writing it. The installed API must pass the identity checks before restart,
including when Hermes supplies it directly. A local classic route or fallback
also requires ffmpeg and the Hermes speech adapters. A failure stops the
update. Follow the [recovery instructions](#failure-recovery) and retry
with the same effective patch and `--keep-config` choices.

**After running `hermes update` separately**, run `hfp-mcp update --check`,
then `hfp-mcp update` when ready. Hermes may have replaced the patched files.
HFP remembers consent and rechecks the new checkout during the requested
update. A Hermes upgrade, service startup, status check or doctor check never
triggers automatic patching.

Reset/uninstall clears this installation's opt-in and reverses only matching
HFP-owned patch bytes after the gateways stop. An externally applied or upstream
accessor stays intact. If another recorded installation shares the checkout, its
opt-in retains the patch. Disable keeps the accessor while stopping HFP work.
Overlapping edits stop removal and retain the ownership record for review.
There is no separate patch-only opt-out command; reset/uninstall have the data
effects described [below](#disable-reset-and-removal).

The [proposed upstream API](compatibility.md#upstream-identity-api-status)
uses a different interface. A PR merge alone cannot establish compatibility.

### Changing daemon Python

Install a supported interpreter and its matching D-Bus/GLib bindings first, then
run `hfp-mcp update --python /usr/bin/python3.13`. The daemon range is centralized
in `setup/runtime.py`; portable plugin compatibility is separate. Minor-version
changes require an explicit selection. Environments use system site packages for
matching distro bindings; builds/services disable user-site packages.

### Disable, reset and removal

Disable releases HFP's WirePlumber restrictions and stops the daemon's profile.
It leaves Bluetooth pairing and shared packages intact. Native callbacks, report
recovery and task admission also respect the durable disabled gate. Enable does
not replay work that became due while disabled. Held jobs need explicit review.

Reset is a destructive fresh start. It clears HFP credentials, notes/history,
workflow state and owned native jobs/sessions. The management journal and launcher
remain so `hfp-mcp install` can reinstall. Legacy real-directory `.venv` layouts
use this explicit reset/fresh-install path; no old data is migrated automatically.

For a current-generation installation whose recorded Hermes home is its only
HFP profile, clear HFP history and runtime state while reusing configuration with
`hfp-mcp reset --keep-config --check`, then repeat with `--apply`.
This keeps the existing daemon/profile environment files byte-for-byte, the
dedicated HFP configuration directory (routing and credential files), and
`control.token`. It still deletes call/caller/workflow data, old profile backups,
retained-profile snapshots, owned native jobs/sessions, plugins and daemon
environments. Reinstall with `hfp-mcp install --keep-config` and the same Hermes
home/Gemini options. Reset clears patch consent even with `--keep-config`, so
include `--patch-hermes` again when reinstalling if you want the repair.
An unfinished reset must be retried with the same
`--keep-config` choice.
This preservation mode is refused for older installation generations; it cannot
be used for [the breaking upgrade](#clean-install-boundary).
It republishes only the recorded home's plugin. For multiple HFP profiles, use
a full reset and configure each profile again: retained named-profile settings
without a current plugin receipt cannot be republished by the plugin-only
installer.

Uninstall retires future actions and revokes their authority before removing the
plugin. Its default retained data includes HFP configuration, credentials, caller
notes and history. Profile HFP environment assignments are retained privately;
shared Hermes settings/provider credentials remain. Retaining this data does not
qualify any installation for fresh setup: the fresh installer refuses retained
history, workflow/runtime state and plugin stores even within the current
installation generation. Use a full reset or `--purge` to clear them before
fresh setup. If you want configuration-only reuse, choose the supported
`reset --keep-config` flow above while the current-generation installation is
still installed, rather than uninstalling first. This flow provides the completed
cleanup record and cleared stores that `install --keep-config` checks.
Reinstalling cannot revive retired calls or reports. `--purge` also deletes saved
HFP data. Neither form removes the source checkout, unrelated native chats/jobs,
Bluetooth bonds or shared dependencies. Operator backups and root's private host
configuration snapshots follow separate retention; purge does not erase those
copies.
Uninstall removes the global launcher. With `--purge`, successful completion
also removes the management journal and admission lock. Reinstall from the
checkout with `python3 setup/cli.py install ...`; reset keeps the recovery
launcher and journal instead.

Host restoration uses a root-owned ownership journal. Only unchanged owned files
or exact recognized legacy HFP templates may be removed. Edited/unknown files
refuse mutation. Shared BlueZ settings are restored only when their preimage is
proven; legacy settings with unknown provenance remain. Audio restoration occurs
before destructive data cleanup. Previously running Hermes gateways are restarted
without the removed plugin; an already stopped gateway stays stopped.

### Failure recovery

Unfinished operations retain a private journal under `~/.local/state/hfp-mcp-management/`
(or the recorded state location). Preparation leaves the selected environment
intact. After cutover, failures leave admission closed and affected services
stopped. Use `hfp-mcp status` and `hfp-mcp update --check` for the next action.
After migration starts, resolve the blocker and retry `hfp-mcp update` with
the original options. Keep the pinned checkout and profiles unchanged. See
[interrupted updates](upgrades.md#interrupted-updates) for details. Paused-job
snapshots survive retries, including a lost native response. After an unfinished
install/update/enable/restart, `hfp-mcp disable` can also close the installation
safely while retaining the original pause identities. A reset/uninstall preview
can recover an unfinished nondestructive operation through fresh ownership and
idle checks; applying it still requires explicit `--apply`. No automatic
cross-component rollback or catch-up occurs.

Keep the previous/candidate environment paths printed by an update. Do not move
a built venv, replace execution databases with older copies or pip-mutate Hermes.
A plugin backup does not roll back dependencies or external actions. Inspect
`status` and the journal locally; do not publish private configuration or tokens.

## Editing configuration

Keep caller routes and permissions in `~/.config/hfp-mcp/routing.yaml`, and credentials/provider settings in `~/.config/hfp-mcp/.env` and the selected Hermes profile's `.env`. Use the single [routing example](../setup/phone.example.yaml) and [environment example](../setup/hfp-mcp.env.example) as references; merge changes into your existing files.

Both HFP files belong in the private `~/.config/hfp-mcp/` directory. The
`routing.yaml` name describes its main purpose; existing `server`, `bluetooth`
and `privacy` sections remain supported in the same YAML. The filename change
does not require converting its contents or moving those sections into `.env`.

Keep optional environment settings commented out with their explanations so they remain easy to configure later. If a key is already active, edit it in place instead of adding a second assignment. Supported updates after the clean-install boundary preserve existing setting and credential values. Installers do not automatically refresh all comments or add every optional example. Copy missing commented options from the current example as needed. Keep private files at mode `0600` and [back them up](#backups) before editing.

Comment-only edits need no service restart. After changing active values, restart the affected daemon/Hermes gateways when calls and background tasks are idle. Validate routing with `hfp-mcp route validate`, then use `hfp-mcp phone status` and `hfp-mcp doctor` to check readiness.

Caller-route changes require restarting both the HFP daemon and each affected
Hermes gateway: both keep routing configuration in memory. Restarting only the
daemon can leave the gateway rejecting caller bindings with `caller route
mismatch`. Use `hermes gateway restart` for the appropriate Hermes home/profile
and let its activity guard finish or refuse active work before retrying calls.

<a id="configuration-paths-and-migration"></a>

### Clean-install boundary

The standard layout is:

```text
~/.config/hfp-mcp/
  .env          # Private credentials and daemon settings
  routing.yaml  # Caller routes, policies and other supported YAML settings
```

**This legacy procedure is only for a required full reset.** Generation 1
introduced the clean-install marker. The updater refuses an older generation
or a missing marker before changing services or HFP data. There is no
automatic migration across this boundary. Renaming files, copying old
databases and reinstalling just the plugin cannot cross it. A valid
generation-1 record that lacks the newer migration fields is supported.

Run these commands as the service user from the updated source checkout.
Finish calls and native phone work, [back up your data](#backups) and
preview what will be deleted.

```bash
python3 setup/cli.py reset --hermes-home ~/.hermes --check
```

If you accept the data loss, apply the reset and install again.

```bash
python3 setup/cli.py reset --hermes-home ~/.hermes --apply
python3 setup/cli.py install --with-gemini --hermes-home ~/.hermes --check
python3 setup/cli.py install --with-gemini --hermes-home ~/.hermes
```

Use the actual Hermes home and launcher for your installation. Do **not** add
`--keep-config` to this reset or install. `hfp-mcp uninstall --check --purge`, followed by
`hfp-mcp uninstall --apply --purge`, is the alternative full-removal path before fresh
setup. A default uninstall retains saved data and does not clear this boundary.

Full cleanup deletes active HFP configuration, credentials, caller notes,
call/transcript and conversation history, workflow state, owned native phone
jobs/sessions, plugin files and daemon environments. Guarded cleanup recognizes
the former HFP default paths only to remove their owned files safely; ordinary
runtime configuration does not read them. Unknown ownership, active work or
unsupported shared/custom paths require review rather than unguarded deletion.

Unrelated Hermes chats, profiles, provider settings and jobs remain, as do
Bluetooth bonds and shared system packages. Reset keeps the recovery launcher
and management journal; uninstall removes the launcher, and successful purge
also removes the completed journal. The source dispatcher used above remains
available for reinstall. Operator and host backups have separate retention; no
backup settings or history are restored automatically.

After installing, select/enroll the handset as needed, configure Gemini and the
API/binding credentials, and create caller routes again using
[Installation](install.md). Empty starter routes grant no incoming access.
Reset clears patch consent: add `--patch-hermes` to both fresh install commands
if you want the optional verified Hermes identity repair. Classic voice still
needs its speech/provider prerequisites.

New installation records mark this clean baseline. Later updates preserve
configuration and data normally, and the supported `--keep-config` maintenance
flows remain available within that installation generation. They cannot retain
older configuration or history across this boundary. The selected Hermes home's
own `config.yaml` keeps its name; `routing.yaml` is the HFP file.

## Branches and package versions

Use `main` as the source for installs and fixes. The `development` branch may be
used to prepare a group of changes before opening a pull request to `main`; it is
not a separate user-facing release channel. `hfp-mcp update` follows the current
branch's configured upstream, including development checkouts. Pulling alone does
not alter wheel-installed components.

There are no manual RC bumps or required release tags. The existing install/update
process generates a valid Python package version from the commit timestamp and
hash. Dirty source also includes a content digest. An unstamped source copy with
no Git history uses a content identity and reports the commit as unknown.

`hfp-mcp --version` and status report the selected installation's recorded commit,
including when daemon Python is unavailable. Pulling new source does not change
that identity. New packages carry frozen metadata so Gitless installed packages
can report their identity without consulting a checkout. Older installation
records still supply their recorded commit; missing identity stays unknown.
Package versions remain available in JSON/metadata for tools. API, configuration
and database schema versions retain their compatibility role.

The migration level counts completed steps within the installation
generation. A digest of those steps distinguishes histories that reuse
the same numbers for different changes. The private management journal
records progress during an update, including across a change of venv.
See [the migration contract](upgrades.md#authoring-an-upgrade).

The installation record takes identity from the built wheel. Combined installers
and updates require portable plugin staging to match it, and refuse source changes
during preparation. Keep the daemon and Hermes plugin together. No tag creation,
release publication or artifact-generation workflow is added by this policy.

Source identity checks consumed bytes and executable bits against Git even when
Git's normal status hides an edit. Private environment files, backup directories
and backend cache files are excluded; the public `setup/hfp-mcp.env.example`
remains available. Package selection is defined in `pyproject.toml`; alternate
`hatch.toml` overrides are refused to keep selection and identity consistent.
Use a Git checkout for local changes. An edited source snapshot with cached
`PKG-INFO` metadata is refused when its frozen version no longer matches the
consumed source; an unchanged verified source snapshot remains supported.

Public note replacements require `expected_revision` from the preceding read;
stale revisions cause a conflict and omitted revisions fail validation. Existing
notes and transcripts are preserved by the automatic database additions.

Within the current clean-install generation, the Gemini demo updates add callback revisions, durable schedule operations,
reminder-creation claims and trusted call-source attribution through additive
SQLite migrations. Upgrade daemon and participating Hermes environments from the
same tested distribution, then restart both services after calls and continued
tasks settle. For a supported installation, run the updater from that same
revision; it builds the wheel and reapplies the matching plugin through PM.
Hermes PM owns its environment; do not mutate it with pip. Confirm module hashes,
new authenticated capabilities and migrated columns after restart; a matching
package version alone is insufficient. No guest route or owner-access grant is
created automatically.

## Backups

When the updater requests a backup, use the
[operator backup procedure](upgrades.md#operator-backups). You make and
retain that backup. The automatic installation copies below cover only
parts of the system.

The Hermes installer automatically backs up replaced plugin files and `config.yaml` under `<Hermes home>/hfp-phone-backups/<timestamp>/`. That directory is outside plugin discovery. The Bluetooth installer separately backs up its host configuration and daemon environment under `/var/lib/hfp-mcp/backups/`.

Manual backups can be kept in this checkout's `.local-backups/`, which is excluded from Git. Use directory mode `0700` and file mode `0600` for credentials and configuration.

Before removing data, retain the files you need:

- `~/.config/hfp-mcp/.env` and `~/.config/hfp-mcp/routing.yaml` for daemon configuration and credentials.
- `~/.local/state/hfp-mcp/` for the control token, call records and action state.
- The selected Hermes home's `config.yaml`, `.env`, `plugins/hfp-phone/` and `hfp-phone/` directory.
- The adjacent key file with `callers.sqlite3`, so restored caller IDs still match their notes.
- The selected Hermes home's `state.db` for native task sessions linked from the
  daemon's `calls.db`. Preserve these databases together when backing up continuity.
- Its `cron/jobs.json` and all linked native cron execution/claim state for phone jobs, report-only jobs, and ordinary text reminders.
- Each participating profile's `hfp-phone/workflows.sqlite3`, alongside its caller store/key, and generated phone executor/report scripts in its `scripts/` directory. Keep the daemon `calls.db` (including execution receipts), native `state.db`, cron state, and profile stores from one quiescent snapshot.

Copy databases after calls and the services using them have stopped. A plugin/config backup is not a full Hermes backup; preserve other Hermes data through your normal backup process.

Conversation continuity is opt-in per route (`continuity: true`). Later supported updates do
not import old test-call transcripts. To disable it, set the route flag to false
and restart the daemon after the call ends; stored conversations remain available
if it is re-enabled. The additive database changes do not require deleting the
existing ledger. Voice history deletion removes managed live records, not copies
in operator backups; handle those backups separately. Saved caller facts require
their own explicit forget request.

## Paired phone will not reconnect

The daemon enables the adapter's `Connectable` setting at startup where BlueZ
supports it. This permits incoming connections from an already-paired handset;
it does not enable discovery or open a pairing window. A powered adapter can
still have incoming connections disabled. See the
[BlueZ adapter API](https://github.com/bluez/bluez/blob/5.82/doc/org.bluez.Adapter.rst).

Daemon-initiated reconnects request the HFP profile explicitly. A generic BlueZ
device connection can select a different bearer/profile on a dual-mode phone
and time out even though HFP itself works. Existing pairing records need not be
removed to fix this condition.

`phone.auto_reconnect: true` in the routing YAML makes the daemon retry the
configured handset when disconnected. With the default `false`, reconnect from
the phone's Bluetooth settings or use the daemon's `connect_and_wait` MCP tool.
Restart `hfp-mcp.service` after changing the routing YAML. Profile readiness or
an HTTP health response alone does not prove the handset is connected.

## Manual recovery fallback

Prefer the guarded `hfp-mcp uninstall` preview and `--apply` command. Use this
manual procedure only when repairing a layout that the ownership checks refuse.
It removes an installed phone integration. It does not delete the new source checkout or unrelated Hermes profiles.

1. Cancel future phone workflow attempts while the plugin is available, settle active call/decision/report workers, then stop affected Hermes gateways and disable the phone daemon:

   ```bash
   systemctl --user disable --now hfp-mcp.service
   ```

2. Back up the HFP files listed above. Remove the installed `~/.config/systemd/user/hfp-mcp.service` and any HFP-specific drop-ins. If an older setup added `hermes-gateway.service.d/20-hfp-phone.conf`, remove that file so Hermes no longer starts the old daemon or loads its environment.
3. In each participating Hermes profile, remove the plugin through `hermes plugins remove hfp-phone` so Hermes PM can update its dependency selection. Remove obsolete `hfp-call-awareness` plugin entries, HFP MCP registrations, and `hfp_phone`/`hfp_caller` references from `platform_toolsets` and `known_plugin_toolsets`. Remove only phone-related entries. Remove HFP-specific environment variables, stale phone-operation skills, and obsolete disabled or backup plugin copies that remain discoverable. Do not pip-uninstall packages from Hermes's managed environment.
4. Archive or remove the daemon environment, phone YAML/state and the profile's `hfp-phone/` stores according to your retention needs. Remove only identified phone-workflow native cron jobs and generated executor/report scripts after their workers have settled; leave unrelated jobs/scripts alone. Preserve unrelated sections in shared YAML. Historical Hermes chats, native delivery history and external calendar records require separate management in their owning systems.
5. Remove only HFP-specific host overrides if present: `/etc/dbus-1/system.d/hfp-mcp.conf`, WirePlumber's `90-hfp-mcp.conf` or `90-hfp-mcp.lua`, and the obsolete `99-hfp-audio.conf`. Check both `/etc/wireplumber/` and your user WirePlumber configuration directories. Leave shared Bluetooth packages, pairing records and unrelated audio settings intact.
6. Reload the systemd user configuration with `systemctl --user daemon-reload`. If the D-Bus policy changed, run `sudo systemctl reload dbus.service`. If WirePlumber overrides changed, restart the active WirePlumber user service. Start the affected Hermes gateways again.
7. Verify that `systemctl --user show hfp-mcp.service -p LoadState -p ActiveState` reports `not-found` and `inactive`, the Hermes gateways are healthy, and no HFP plugin/toolset registrations remain in their configuration.

Shared dependencies and user lingering may also be used by Hermes or other services; do not remove them as part of phone-only cleanup. The source virtualenv is separate from the installed service registration and can remain for development.

## Recovering a failed installation

The Bluetooth installer validates prerequisites before changing packages or host
configuration. Run `sudo bash setup/install.sh --check` in a fresh checkout to
repeat that validation; for an installation created after the clean-install
boundary, use
`hfp-mcp update --check`.
A real install first prints a snapshot under `/var/lib/hfp-mcp/backups/`. Each
snapshot is private to root and includes `manifest.json` plus numbered file copies.
The manifest records the original path, whether it existed, its owner/group, mode,
and modification time. Backups can contain credentials; keep them private.

1. Finish calls and stop `hfp-mcp.service` before restoring configuration.
2. Inspect the chosen manifest with `sudo cat <snapshot>/manifest.json` locally;
   do not post it or its file copies to an issue.
3. For each entry with `existed: true`, restore its numbered copy to `path`, then
   restore the recorded `uid`, `gid`, `mode`, and modification time. A mode is stored
   as a JSON integer (for example, 384 means octal 0600). Preserve the current file
   separately if it contains later configuration you need.
4. For `existed: false`, remove only the corresponding HFP-specific file created by
   the failed installation. Do not remove parent directories or unrelated settings.
5. Reload D-Bus if its policy changed, restart Bluetooth/WirePlumber if their
   configuration changed, and run `systemctl --user daemon-reload`. Restore a known
   package revision if needed before restarting the phone service.
6. Run `hfp-mcp doctor` and the relevant hardware checks.

A snapshot restores configuration, not OS/Python packages, pairing/trust records,
group membership, user lingering, or service enablement. Those changes may remain
after a failed install. Shared dependencies must not be removed automatically.

Gemini outgoing openings now default to the packaged cached spoken greeting.
Keep `hfp_mcp/audio/assets/outgoing-hello.wav` with the package during upgrades;
release and portable-install checks verify it is present and readable. Set
`HFP_GEMINI_OUTGOING_GREETING=off` to retain recipient-first outgoing behavior or
`chime` for a brief cue. Restart after configuration/package changes when calls
and background tasks have settled. Incoming calls continue to wait for the caller.

## Native phone workflow upgrade

The [clean-install boundary](#clean-install-boundary) takes precedence for older
installations: clear their HFP data rather than carrying the stores below across
it. This section describes linked-store maintenance within a supported
installation generation.

Phone scheduling now belongs to native Hermes cron. See [the lifecycle and upgrade guide](hermes-call-workflows.md) before restarting: preserve linked workflow, call, native session, cron and script stores together. Legacy pending daemon callbacks are held for review, and terminal history is retained.

For rollback, stop both runtimes and native phone workers, then restore compatible
packages and the complete linked snapshot: daemon ledger/execution receipts,
profile caller key/store and workflow database, native sessions/cron state,
generated scripts, configuration, and plugin. Do not combine an older workflow
store with newer execution claims or resume historical uncertain calls. If external
actions occurred after the snapshot, reconcile them before re-enabling jobs; a
filesystem restore cannot undo calls or delivered messages. Never enable the retired
daemon callback timer alongside native scheduling. Review held legacy pending
callbacks and their former reminders explicitly before migration or cancellation.

Workflow requests are pruned at gateway startup after the retention interval
(default 30 days) beyond their deadline when no attempt remains active. Generated
scripts, backups, native cron records and Hermes sessions have separate cleanup
lifecycles. Forgetting caller notes does not clear those records. For exact privacy
boundaries see [Security](../SECURITY.md#phone-workflow-authority-and-records).
