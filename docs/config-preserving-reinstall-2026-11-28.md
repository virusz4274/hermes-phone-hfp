# Configuration-preserving reinstall verification — 2026-11-28

The clean reset and fresh combined installation completed on the Raspberry Pi
using application source `19b42a2980500052f690ff58e2dc277985dfe3ec`.
The daemon and managed Hermes plugin contain the same 60 Python modules as that
source. The daemon uses Python 3.13.5 with `daemon` and `gemini-live` extras;
Hermes retains its managed Python 3.14.9 installation.

## Operations and preservation

The following public commands were exercised against the actual installation:

```bash
hfp-mcp reset --keep-config --check
hfp-mcp reset --keep-config --apply
hfp-mcp install --keep-config --with-gemini --python /usr/bin/python3.13 \
  --hermes-home ~/.hermes --hermes ~/.local/bin/hermes --check
hfp-mcp install --keep-config --with-gemini --python /usr/bin/python3.13 \
  --hermes-home ~/.hermes --hermes ~/.local/bin/hermes
```

The reset removed the old plugin, both previous daemon environments, HFP
caller/workflow stores, call history, runtime files and managed profile backups.
Native cleanup found no owned future jobs or HFP session roots to remove.

Both environment files and the routing YAML retained their exact bytes,
permissions and modification times. The control token retained its value and
private permissions; installation recreated its file from the unchanged env.
No phone was automatically selected and no caller grants or provider settings
were added. Existing system packages were reused without apt changes.

Before/after verification preserved all 40 unrelated native sessions and 2,856
messages across five local Hermes profiles, all three Bluetooth bonds/trust
records, non-HFP shared configuration, and the Hermes checkout and stash.
Operator recovery copies and root's host snapshots retain their separate
retention policy.

## Issues found and fixed

- Configuration preservation was missing from destructive reset and fresh
  installation. Commit `906f615` added the supported `--keep-config` paths.
- The public installer held the update lock while its preparation child tried
  to acquire a competing lock. Commit `b8c5164` passes the same validated locked
  descriptor through sudo/runuser and preserves ownership until the final child
  exits, including parent interruption.
- The standalone runtime preparer could not import `setup.management` after
  building and checking the candidate. Commit `19b42a2` adds the source-path
  bootstrap and isolated-directory regressions. Failed candidates were cleaned
  automatically and protected configuration remained unchanged on each attempt.

## Verification

- All **1,523 tests passed** using the newly installed dependency versions,
  including MCP 1.30.0, Starlette 1.10.0, HTTPX 0.29.0 and google-genai 2.34.0.
  Test-only tools were appended after installed dependencies on the import path.
- Native Hermes compatibility checks passed during installation. The selected
  PM environment, portable plugin snapshot and daemon have matching versions and
  frozen commit identities; all 60 Python module hashes match source.
- The authenticated live MCP connection initialized, listed 43 tools and
  returned the expected installed identity through `get_capabilities`.
- The daemon, Hermes gateway and WirePlumber are active and enabled. Management
  admission is open, no operation is pending, and the controller reports
  `enabled: true`, `state: idle`.
- HTTP health, authenticated control, Hermes API/bridge checks, route validation,
  update preflight and the subsequent configuration-preserving reset preview pass.
- The installed application wheel SHA-256 is
  `013d87bc5da8eb175323a4d20e93bccf853e19c3f1a98d2f8b850bd8bf2e6391`.
  Automatic metadata records the local source digest, including ignored consumed
  inputs; its dirty marker does not imply mismatched installed Python modules.

The initial installer diagnostic ran while the Hermes API was still starting;
the later API/bridge checks passed. The final doctor error is the previously
unconfigured handset. The preserved setup still has no phone address, self-call
guard number, caller routes or Gemini credentials. `/readyz` correctly returns
503, and no real call or provider request was attempted. Run identity remains
deferred under COMPAT-02.

Only local installation packages were built. No release tags, published
artifacts or remote pushes were created. Subsequent documentation commits do not
change the installation's recorded application commit above.
