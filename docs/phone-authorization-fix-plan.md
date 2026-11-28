# Phone authorization repair — historical report

Completed for the November 13, 2026 installation. This document records that
repair and its verification; it is no longer an active implementation plan.
The current Hermes target has changed since that deployment. Upstream exact
identity adoption is tracked as `COMPAT-02`; see [current compatibility guidance](compatibility.md#deferred-run-identity)
and the [active backlog](implementation-backlog.yaml).

## Completed repair

The November 13 call reached Hermes with an admin binding, but the plugin used
the gateway conversation routing key as a Runs API request ID. Authorization
failed before system tools ran. The earlier October 18 RAM check had succeeded.

The repair carried the exact native admission identity through Hermes's
task-local API execution context and updated the plugin lookup for tool
authorization, caller tools, and follow-up decisions. Caller/profile scope,
request lifetime, revocation, and native approval checks were retained. The
normal reusable conversation route did not become execution authority.

The companion filename `setup/hermes-api-run-identity.patch` now contains the
replacement repair for the current pinned target. Its former upgrade
instructions are superseded by the optional `--patch-hermes` install/update
workflow. Default installation remains unpatched.

## Verification recorded on November 13

- Phone repository: 794 tests passed.
- Native Hermes: 21 tests passed across canonical API projection, admission
  behavior and the new execution-identity regression tests.
- Native code checks: all 13 passed, with no blocking or advisory health findings.
- Isolated integration: real canonical admission, TurnRunner approval scope and
  plugin hooks passed, including sequential requests and late-worker revocation.
- No model requests, calls or messages were used for the isolated checks.

The host rebooted between work sessions at 16:18 IST on November 13, removing the
first temporary validation environment. Bluetooth was running but the phone was
not connected when work resumed. No reconnect or Bluetooth/HFP restart was
attempted; deployment was compared with that boot's service baseline.

## Deployment result

Published and activated on November 13 at approximately 20:58 IST through the
existing managed plugin publication flow. Installed plugin and Hermes modules
were verified against the repaired sources before restarting only
`hermes-gateway.service`. The restarted gateway served authenticated native and
phone capability checks successfully, with sessions, compaction and parallel
phone tasks ready and no missing native interfaces on that repaired revision.

Bluetooth, HFP and WirePlumber retained the same process IDs and start times
throughout deployment. The phone remained disconnected, as observed after the
earlier host reboot. No dialing, reconnection, Bluetooth reset, HFP restart or
host reboot was requested or executed during this repair.

These historical checks do not establish compatibility or deployment of the
current Hermes migration. Live phone audio and spoken RAM/ping requests were
not verified by this repair; remaining live acceptance stays in the active
backlog.

## Retained evidence

Rollback copies were saved privately in the existing Hermes phone backup area
under `authorization-20261113-161240`; validation logs were saved in the repository's
ignored `.local-backups/phone-auth-validation/` directory.
