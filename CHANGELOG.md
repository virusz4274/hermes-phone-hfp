# Changelog

## Unreleased

- Explain admin caller-history lookup with practical examples, and distinguish
  concise caller notes from retained conversation text. Supply current-call
  note permissions, automatic-save status and storage settings to voice context.
  Tighten automatic-note guidance to preserve substantive call reasons while
  excluding capability Q&A and condensing repeated requests.
- Keep call-summary reads free of workflow cleanup, avoiding a failure when
  workflow execution records exist; explicit pruning still owns retention.
- **Breaking:** require a full HFP reset/purge and clean installation for older
  installations. The updater rejects old installation records, including with
  `--keep-config`, and fresh setup refuses retained HFP configuration/state.
  New defaults are `~/.config/hfp-mcp/.env` and `routing.yaml`; no file migration
  or runtime legacy fallback is provided. Later updates preserve data normally.
  Guarded cleanup recognizes the former owned paths only to remove them safely.
- Add opt-in `install/update --patch-hermes` with remembered maintenance on
  later HFP updates. Pin the bundled repair to tested Hermes bytes, preserve
  unrelated edits/stashes, verify exact identity through canonical execution
  and real plugin hooks, and reverse only owned patch bytes on reset/uninstall.
- Refuse missing, malformed or failed exact identity accessors and return an
  explicit hook block when native caller classification cannot be verified.
- Restore foreground `ask_hermes` on the current Hermes runtime without a core
  patch. Keep each request in a single-use native session tied to the active
  call, check native admission and descendant lineage before LLM/tool use, and
  revoke on completion, cancellation, hangup or session reset. Background and
  reusable-session execution require a verified exact-identity accessor, supplied
  on the supported target by the optional bundled patch.
- Include foreground native sessions in reset ownership and refuse lifecycle
  changes while their admissions remain active or unresolved.
- Add `update --keep-config` to replace the matched daemon/plugin pair without
  rewriting existing environment or routing files. Validate selections before
  changes and retain the preservation choice across update recovery.
- Keep the public install command's lock across privileged environment
  preparation without reacquiring a competing lock. Preserve exclusion until
  the last installer process exits, including interrupted parent commands.
- Resolve setup helpers when environment preparation runs directly from a
  script, including outside the checkout and without a caller-supplied path.
- Add `reset --keep-config` and `install --keep-config` for a clean reinstall
  that preserves existing environment files, routing and credentials while
  clearing HFP history, jobs, runtime state and installed components. Refuse
  missing or inconsistent preserved configuration before installation changes.
  This maintenance option is limited to the current clean-install generation;
  it cannot carry older data across the breaking boundary.
- Reuse already installed host dependencies instead of upgrading them during
  a reinstall; install only missing system packages.
- Recheck call identity before queued dial, answer and hangup commands reach
  RFCOMM. Keep outbound waits tied to their original call and preserve unrelated
  calls when a queued dial is rejected before sending.
- Release audio client slots after failed or cancelled WebSocket handshakes and
  disconnects so abandoned connections cannot block reconnects or media cleanup.
- Resume Hermes event streams from their last sequence without repeating events,
  tolerate transient status-read outages, and recognize interrupted runs as
  terminal. Isolate missing profile credentials in status and approval requests.
- Delete caller-owned summaries and dialogue even when full transcripts or
  conversation continuity were disabled. Cancel and join dial tasks when their
  workflow observer stops while retaining uncertain receipts against replay.
- Normalize daemon URLs ending in `/mcp/` across control, status and update
  probes. Support verified HTTPS loopback URLs in lifecycle checks.
- Verify consumed source bytes and executable bits against Git, including ignored
  or hidden edits. Match the backend's private/cache exclusions and verify staged
  copies before publication so frozen identity cannot describe different code.
- Keep version inspection safe for damaged source trees, and reject mismatched
  purge retries or malformed operation journals before lifecycle changes.
- Restore the phone controller's status when management admission reopens,
  preserving newer errors/status updates. Render disabled and declined states
  accurately in human phone status output.
- Use rolling source updates without manual release-candidate bumps or release
  tags. Generate Python package metadata automatically from the commit and
  source content when installation or packaging is explicitly requested.
- Show the selected installation's recorded commit in CLI version/status output.
  Freeze package identity for Gitless installations and keep API/schema versions
  unchanged. Source changes do not claim that installed code has changed.

## 0.1.1rc3 — unified command and lifecycle management

- Install a standalone `hfp-mcp` launcher that works outside the checkout and
  retains management/recovery when the daemon environment is broken or reset.
- Add status, enable/disable, guarded restart, combined install/update, reset and
  uninstall controls. Preserve existing runtime commands and JSON consumers;
  expose complete command help and bounded, safe operational errors.
- Track HFP host ownership, restore normal Bluetooth audio on disable/reset,
  and remove only owned overrides on uninstall. Keep saved data by default;
  `--purge` is explicit.
- Pause owned phone work while disabled, resume only unchanged future authorized
  jobs, and retire uninstalled work so retained history cannot recreate actions.
- Pull the current tracked Git branch before updates with fast-forward-only
  synchronization, fresh-code re-execution and dependency checks after PM
  publication. `--no-pull` retains local/offline repair workflows.

## 0.1.1rc2 — reliability and clean installation

- Reject invalid HFP configuration with field-specific, secret-safe errors,
  including unknown owned keys, unsupported regions and explicit missing paths.
- Verify public schedules against live native jobs without recreating deleted
  jobs. Retain callback identity and requested/observed times in failed
  reschedule receipts, including task acknowledgements.
- Persist explicitly corrected task labels only after accepted native steering,
  preserving omitted labels and refusing stale acknowledgements.
- Add dry-run-first `setup/reset.py`. Explicit `--apply` discards the old HFP
  installation and data through native guards while retaining unrelated Hermes
  state and Bluetooth pairing. Document clean reinstallation; no legacy-data
  migration is provided.
- Publish the plugin's portable dependencies before running managed Hermes
  compatibility checks, so combined installation also works after a full reset.

- Target Hermes `c925e8bbc4`: replace deprecated session storage with typed
  persistence APIs, use shared manual compression and guarded deletion, and
  scope native jobs through the public cron store context. Keep Gemini
  conversation/history available independently of delegated tasks. Report and
  refuse unavailable identity-dependent agent execution; route agent follow-up
  decisions to owner review. Track exact run identity separately as `COMPAT-02`.

- Keep automatic Bluetooth reconnect attempts separate from call handling so
  slow connection replies cannot delay answering or voice startup. Wait for
  the initial caller lookup before routing recovered calls, and close only the
  timed-out RFCOMM connection so cleanup cannot disconnect its replacement.
- Prevent queued HFP commands, including `ATA`, from being lost when the event
  loop delays completion beyond the RFCOMM writer's polling timeout. Retain the
  pending queue read until delivery or shutdown, with a deterministic regression
  test for the command-loss race.
- Document phone-side pairing, handset replacement, MAC/SIM settings, and
  restarting both routing consumers after caller-route changes. Enrollment and
  installer environment migration remove the unused `HFP_PHONE_DEFAULT_ADDRESS`
  setting and retain the canonical `HFP_PHONE_ADDRESS`.
- Record verified incoming WhatsApp voice calling on a Samsung Galaxy S26 Ultra,
  including automatic answering, Gemini Live conversation, and two-way SCO audio.

- Breaking fresh-install layout: the daemon uses a non-editable wheel in a
  versioned `.venv-<id>`, selected through `.venv`. Add optional combined Hermes
  setup and `setup/update.py` with read-only checks, explicit host-Python changes,
  retained Gemini selection, idle cutover, and previous-environment retention.
  Routine updates do not run privileged host setup or upgrade Hermes. Legacy
  real-directory venvs require the explicit reset/fresh-install procedure above.

- Breaking installer change: use `--hermes` with managed Hermes instead of
  `--python`. Bundle the portable supporting package as a buildable plugin so
  Hermes PM retains it across dependency environment rebuilds. Add portable
  Python 3.14 support; the daemon remains on Python 3.11–3.13. Existing scheduled
  scripts keep their imports and require no rewriting.

- Clarify Gemini's existing hangup instruction: only a current-caller request or
  goodbye ends the conversation; completing a task does not. No additional model
  checks, tool arguments, or confirmation steps are introduced.

- Reconcile caller notes through the existing after-call merge using a generic
  instruction. Support targeted revisions with brief history and retained source
  dates, preserve unrelated text, and prevent delayed saves from revising newer
  information without adding agent sessions or scheduled maintenance.

- Fix outgoing purpose delivery after the recipient's hello, including retained
  history and reconnects. Separate incoming and outgoing opening instructions.
- Save configurable missed-call retry delays per request, use deterministic
  decisions for busy/unanswered and reminder calls, and add scoped conversational
  callbacks that preserve the same objective and automatic retry budget.
- Keep normal cron wrappers while rendering concise reminder bodies and verified
  scheduling confirmations. Suppress routine attempt reports; retain structured
  receipts and errors in diagnostics. Repair restricted evaluator tool discovery.

- Configure phone reminder delivery as gateway, call, or both. Use Hermes's native
  default gateway destination, support call-only operation without Telegram, and
  manage linked reminder/callback schedules together with durable recovery.

- Native Hermes scheduling and bounded outcome-driven phone follow-up replace the daemon callback timer and companion call-instruction reminder.
- Durable profile-scoped requests, attempt evidence, restricted Hermes decisions, cancellation and restart safeguards distinguish connection from objective completion.
- Reconcile planning, capability claims, data retention and coordinated upgrade
  documentation with native scheduling. Full workflow live acceptance remains
  pending; dated evidence is linked from [validation guidance](docs/validation.md).

## 0.1.1rc1 — public preview

The entries below describe the earlier preview preparation. The Unreleased
native-workflow changes supersede its daemon timer and companion-reminder design;
see [current lifecycle](docs/hermes-call-workflows.md).

- Carry the owner's purpose and relevant context into outgoing calls. Allow calls
  to unconfigured numbers with restricted conversation and per-number memory,
  while preserving configured routes, permissions, and blocked-number rules.
- Add owner controls to read and replace a number's saved notes, with notes-first
  recall and phone-control permission checks inside tool handlers.
- Persist one-shot phone callbacks with restart recovery, cancellation, and visible
  failure outcomes. Reject callbacks more than five minutes overdue and do not
  automatically redial failed or uncertain attempts.
- Use native Hermes cron jobs for Telegram reminders, with an explicit delivery
  destination and linked cancellation for callback reminders. Scheduling can finish
  after hangup when authorized. Callback and reminder creation are separate operations;
  partial failures are reported, and Telegram delivery can lag behind its due time.
- Ground automatic memory extraction in caller quotes and filter uncertain or
  irrelevant fragments. Stamp explicit caller saves with trusted call metadata,
  preserve unchanged provenance, and avoid duplicate labels and hangup saves.
- Consolidate live voice instructions around natural greetings, relevant memory
  use, and confirmed tool outcomes; remove repeated rules from caller context.
- Preload Gemini dependencies before admitting calls and move call-time SDK
  checks off the event loop. Record bounded startup activity and stage timings
  to distinguish input loss from response delay, without retaining raw audio.
- Automatically checkpoint and save dated caller facts after hangup, with bounded
  recovery, duplicate prevention, and save outcomes in status and call summaries.
- Preserve enabled detailed transcripts alongside notes and retain existing
  transcript settings. Respect caller-note permissions and forgetting.
- Give Gemini direct caller-note access on permitted normal routes and require
  memory lookups before reporting missing notes or earlier conversations.
- Require `expected_revision` on public notes replacement writes to prevent stale
  owner/call updates from overwriting concurrent changes. Upgrade daemon and plugin
  together; existing stored notes are preserved. This preview does not promise
  patch-level API compatibility.

Included changes: [#3](https://github.com/virusz4274/hermes-phone-hfp/pull/3),
[#4](https://github.com/virusz4274/hermes-phone-hfp/pull/4), and
[#5](https://github.com/virusz4274/hermes-phone-hfp/pull/5).
Calendar integration and automatic calendar monitoring are not included. End-to-end
callback voice delivery and the full live hardware matrix remain unverified.

## 0.1.0rc1 — public preview

- Added MIT license, contributor/security guidance, issue templates, and release metadata.
- Added read-only host preflight and private configuration backups before installation.
- Added endpoint/profile/credential and local voice prerequisite checks to `doctor`,
  including offline mode and custom Hermes homes.
- Added native Hermes compatibility checks and optional compaction readiness reporting.
- Separated the daemon's MCP dependency from the portable Hermes plugin; constrained
  the daemon to the supported MCP major version.
- Extracted HTTP control routes and Gemini audio playback/resampling components.
- Added CI, source/wheel completeness checks, and isolated Hermes integration validation.
- Clarified country selection, continuity opt-in, data retention, and hardware limitations.

This preview includes conversation continuity and native task coordination from the
development checkout. Provider access, call quality, and new hardware combinations
still require the documented live acceptance checks. No live hardware certification
is implied by the automated checks.
