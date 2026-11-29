# Managed Hermes identity repair — 2026-11-28

Opt-in patching is implemented and enabled on this local installation. The
repair exposes `current_api_request_id()` from the canonical API admission;
provider request IDs and reusable approval routes never supply authority.
Foreground `ask_hermes` remains available independently on the unpatched target.

The implementation is committed as `3c81d6a` (hook identity failures) and
`959b662c0778f226e617d6f4a5a567f8a1e95ed4` (managed patch and verification).
The supported Hermes base remains
`c925e8bbc4db34232dd8ecbe2dd31b70af6b33c0`. Its only tracked worktree changes
are the two owned source files, with 17 added lines. The native checkout and
existing stash were not replaced, reset or stashed.

The bundled repair ID is `canonical-api-request-identity-c925e8b-v1`, SHA-256
`d5aab9b6c0c8f51db23dead6b53e9efb672e99f1169fabab0e42d4abc702e465`.
Application requires the exact tested base and target-file hashes. An upstream
committed accessor can instead be verified without claiming patch ownership.
Overlapping edits and unsupported patch targets are refused.

The final full Python suite passed: **1,725 passed, 2 expected skips**, with
the existing Starlette test-client deprecation warning. Native model-free
verification passed actual canonical admission and LLM/tool hook dispatch,
sequential/concurrent callers, thread/delegate/compression contexts, late-worker
revocation, cancellation and spoof refusal. Registered parallel/background task
admission and narrowly scoped agent follow-up decisions passed too. Required
identity mode rejects the stock missing accessor instead of accepting a skip.

A disposable exact-base Git checkout also passed a complete manager cycle:
Hermes's native checkout lock excluded a competing updater; seven managed
children inherited its custody descriptor; failed native verification restored
the original bytes; successful application and repeated verification passed;
re-verification preserved target inode/mtime; removal restored the original
bytes/modes; unrelated staged edits and a stash survived. Reset/uninstall tests
cover multi-profile ordering and refusal before history or plugin removal.

The actual local rollout used:

```bash
hfp-mcp update --no-pull --keep-config --patch-hermes
```

Its mandatory native verification passed before service restart. A subsequent
`update --check --no-pull --keep-config`, without the patch flag, recognized the
remembered opt-in and left both core files and the ownership record unchanged.
The private record reports enabled, owned and verified. Future HFP updates
maintain that choice; a separate Hermes upgrade must be followed by HFP update
to validate/reapply a supported repair. Reset/uninstall reverses only exact owned
bytes and clears the relevant opt-in; upstream/manual accessors remain intact.

All **61 HFP Python modules** match the tested source in the selected daemon,
portable plugin and Hermes PM workspace. Installed code is from `959b662`; the
daemon wheel SHA-256 is
`f4629535d1ec3d36273f1cdd7462439b01745fa90beb6a45a334adae8ae4c4a0`.
Automatic metadata records consumed local documentation as dirty content and
retains its frozen digest. No manual version bump, release tag or distribution
publication was created; only the local installation was built.

Authenticated live checks confirm foreground requests, exact identity,
parallel/background tasks and automatic follow-up capabilities. Both services
are active; management admission is open; the phone controller is enabled/idle;
health succeeds and MCP exposes 43 tools. Environment/routing files and the
control credential retained identical bytes, modes and modification times.
Shared Hermes configuration, 40 unrelated sessions and 2,856 messages across
five profiles, three paired devices and the original stash are preserved.

This is software/native authorization and deployment acceptance. Handset,
caller routes and Gemini credentials remain unconfigured; doctor reports the
missing handset and readiness correctly returns 503. No real call, model
request, external tool action or message delivery was performed. Classic voice
still needs its ordinary speech/provider prerequisites and live acceptance.
