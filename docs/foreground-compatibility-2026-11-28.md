# Foreground Hermes compatibility verification — 2026-11-28

Foreground `ask_hermes` is restored on the unpatched Hermes target
`c925e8bbc4db34232dd8ecbe2dd31b70af6b33c0` (`v0.23.4`). Gemini passes the
instruction to Hermes and receives its result while the physical call remains
active. Each request uses a fresh native session and immutable admission;
permissions are checked against native lineage, admission status and the live
physical-call binding before LLM/tool use. Background, reusable-session and
classic execution still require COMPAT-02.

Implementation commits:

- `212e523` restores foreground delegation and ownership/cleanup checks.
- `0c26ffd` adds configuration-preserving matched daemon/plugin updates.

The full Python suite passed with **1,623 passed and 2 expected skips**; the
existing Starlette test-client deprecation warning remains. Focused reset/native
lifecycle checks also passed after the final native-contract correction.

The model-free managed Hermes checker passed real Runs admission, canonical
execution scopes and actual LLM/tool hook dispatch. It covered idempotent replay,
second-request refusal, compression/delegate ancestry, queued/terminal work,
late workers, physical-parent revocation and native cancellation. The separate
native reset checker verified unobserved branch/delegate children, active-work
refusal, read-only discovery and cleanup preserving unrelated records. Neither
checker contacted providers, placed calls or delivered messages. Exact admitted
run accessor verification remains an explicit skip for COMPAT-02.

The local installation was updated with:

```bash
hfp-mcp update --check --no-pull --keep-config
hfp-mcp update --no-pull --keep-config
```

The updater reran native compatibility checks successfully. Installed code is
from `0c26ffd44ceac44adea43b3cecc3ac941dc089d3`; all **61 Python modules** match
the source across daemon, portable plugin and Hermes PM workspace. The daemon
wheel SHA-256 is
`473deda3c929fa2c30bee212b5ab7a88abc523490f2edf539dbf29cb418d3259`.
Automatic metadata records the existing ignored consumed documentation as dirty
content; the tracked worktree was clean at installation. No release tag or
distribution publication was created; only the local installation was built.

Authenticated live API/bridge checks advertise foreground requests and native
conversation sessions, with parallel/background execution and automatic agent
follow-ups disabled. Both services are active, management admission is open,
the phone controller is enabled/idle, `/healthz` succeeds and MCP exposes 43 tools.
Doctor reports foreground availability correctly.

Environment/routing files and the control credential retained identical bytes,
permissions and modification times. The unchanged baseline also includes shared
Hermes configuration, 40 unrelated native sessions and 2,856 messages across
five profiles, three paired devices, the Hermes checkout and its existing stash.

This verifies software compatibility and local deployment. Handset selection,
caller routes and Gemini credentials remain unconfigured; `/readyz` correctly
returns 503. No real-call or live-provider acceptance is claimed.
