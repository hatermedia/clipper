# Windows PowerShell 5.1 preflight for the packaged lane

QA-only. This document covers the bounded preflight added after run
`48712677769` (B3 logged `signed envelope unreadable; refusing automatic Setup`
before Setup). It is not a product change and not a release acceptance claim.

## What was observed

The installed 0.9.12 app launched the generated helper with the absolute in-box
`C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe` (recorded by the
product as `ShellExecute result=42 powershell=...`). That helper inherits the
app/lane environment. On the hosted runner the environment came from `pwsh`, so
the 5.1 child inherited a PowerShell 7 module path. `Get-Command Get-FileHash`
then resolved to the wrong Utility layer and the helper logged:

```
signed envelope unreadable; refusing automatic Setup
the install or signed update changed; refusing to run Setup
```

This is the same pwsh -> Python -> PS 5.1 inheritance the fixture lane proved in
`48618598071` and fixed in `48625812582` / `48627379683`. It is an environment
defect, not a signature or envelope defect: the signed envelope bytes and the
pinned Ed25519 key are unchanged.

## What the preflight does

`lane/tools/ps51_preflight.py` runs the exact absolute in-box 5.1 executable
with the environment a packaged app/helper inherits (pwsh -> Python -> 5.1 in
this lane) and records, in `detail/powershell-preflight.json`:

- PSVersion, PSEdition, `$PSHOME`, and the actual child `process_path`;
- the original `Get-Command Get-FileHash` type, module, version, or the exact
  missing-command error;
- the built-in `Microsoft.PowerShell.Utility` manifest path and presence;
- `Get-FileHash -LiteralPath <path> -Algorithm SHA256` for the frozen asset
  envelope and the actual state-root envelope path, with bytes, digest, and the
  exact error when the cmdlet cannot run.

If the inherited module path contains a PowerShell 7 module root, the same probe
runs again with only the verified in-box Desktop module root. The report records
the original run, the clean run, `pwsh_module_path_detected`, `corrected`, and
the exact clean identity/hash **before** any product process starts.

The lane then scopes that verified module path only around product process
creation (`Start-Process` for installers/launchers and the Python driver that
calls the product helper). The pwsh harness keeps its own module path, so its
own `ConvertFrom-Json`/`Get-FileHash` code is unaffected.

B3 repeats the probe against the **actual staged envelope**
(`<transaction_root>\ClipperPayload-0.9.13.json`) in the product-inherited
environment and records `b3-powershell-preflight.json`. It waits at most 30 s
for the prior app to publish that exact file, and if it is still absent it
records `b3-envelope-evidence.json` (matching `ClipperPayload-*`,
`ClipperManifest-*`, checksums and the `staged/` flag) before returning a hard
FAIL. A known helper refusal during that wait is recorded immediately; a
failure there is not a 25-minute wait.

## Hygiene

- No product file is edited, wrapped, shimmed, copied over, or patched.
- The product continues to use its own absolute in-box `powershell.exe`; no
  PATH entry, wrapper directory, or alternate host is introduced.
- Only `PSModulePath` may be scoped, and only for the product process tree.
- No TLS bypass: the loopback fixture still uses normal certificate
  verification. `CERT_NONE`, `verify=False`, `--insecure`, and
  `NODE_TLS_REJECT_UNAUTHORIZED` remain absent.
- No signature bypass: the product still performs its production Ed25519 check
  with the unchanged pinned public key.
- The frozen assets, pins, draft IDs, and `RUNNER_TEMP\clipper-0912-0913\...`
  runtime paths are unchanged.

## Early terminal state

`Get-HelperTerminalLog` reads only the bytes written after the B2 launcher
start. On an exact product refusal line (`refusing automatic Setup`,
`refusing to run Setup`, `setup marker/claim could not be written`, etc.) B3
stops the wait, captures the exact lines and a bounded tail in
`detail/b3-helper-terminal.json`, stops its watchers, and records FAIL (or
BLOCKED when the release-before-Setup gate itself is unproven). A refusal is
never promoted to a pass and the B3 gate is not loosened.
