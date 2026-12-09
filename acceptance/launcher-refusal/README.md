# QA: 0.9.8 -> 0.9.10 launcher sibling refusal

Disposable, public-artifact acceptance for the 0.9.10 full-installer refusal
path. Runs only on GitHub-hosted Windows from this QA branch.

## What it proves

1. The exact public **0.9.8** release installs and runs on a pristine runner.
2. With a real, non-empty, unowned sibling
   `%LOCALAPPDATA%\Programs\ClipperLauncher` folder (exe + `launcher.json` +
   `_internal` placeholders, deliberately **no** `ClipperLauncher.build.json`),
   the exact public **0.9.10** installer, launched through the 0.9.8
   restart/install invocation, exits with **4**.
3. The refused run leaves the app tree, the foreign folder, planted user data
   (including a user backup folder), HKCU state and shortcuts unchanged, and
   0.9.8 still passes `--smoke-test`.
4. After renaming **only** the foreign folder inside the runner, the same
   invocation succeeds: 0.9.10 payload (public manifest parity), launcher
   bundle + `ClipperLauncher.build.json` + `launcher.json`, both shortcuts on
   `ClipperLauncher.exe route`, registry fields, user data and the renamed
   foreign folder ("backup") intact.

## Inputs and pins

`pins.json` pins, by name, size and SHA-256:

- `ClipperSetup-0.9.8.exe` + `SHA256SUMS-0.9.8.txt`
- `ClipperSetup-0.9.10.exe` + `ClipperManifest-0.9.10.json` +
  `SHA256SUMS-0.9.10.txt` + `SHA256SUMS-0.9.10.txt.sig`

Every byte is re-verified in the acceptance step. The 0.9.10 checksums carry a
detached Ed25519 signature verified with the checkout's own stdlib verifier and
the pinned key `6af383ab...`. Both installers are pinned as `NotSigned` for
Authenticode because that is how the public artifacts were published.

## Helper fidelity (important limitation)

The public 0.9.8 build is windowed PyInstaller with no non-GUI update entry, so
a headless runner cannot make the installed app emit its helper. The harness
transcribes `src/clipper/update.py::_helper_script` from **tag v0.9.8**
verbatim into `helper098.ps1.in`, fills the same values `launch_installer`
would, writes it as UTF-8 BOM + CRLF and starts Windows PowerShell 5.1 with the
same flags. The 0.9.10 installer process and its exit code are real.

The 0.9.8 `update-state.json` pending record is **not** synthesized; the helper
never reads it. The harness pins and verifies the installer bytes itself, then
places the exact file at the 0.9.8 `_expected_cache_path` the helper consumes.

- Refusal run: `relaunch=true`, exactly like the real helper. Refusal aborts
  before the install/relaunch, so no app starts.
- Success run: `relaunch=false` (documented deviation). A first GUI launch on a
  non-interactive runner is not robust and could legitimately rewrite user
  settings; the installed app is exercised with `--smoke-test`, which is
  diagnostic and does not persist state.

The harness asserts the generated script still contains the critical lines
(`Start-Process ... -ArgumentList '/S'`, `Fail-Update 'installer-failed'`,
`Test-InstallerDigest`).

## Route guards

`accept.ps1` refuses unless all hold: `GITHUB_ACTIONS=true`,
`RUNNER_ENVIRONMENT=github-hosted`, repo `hatermedia/clipper`, ref
`refs/heads/qa/accept-098-0910-launcher-refusal`, work under `RUNNER_TEMP`, no
`GITHUB_TOKEN`/`GH_TOKEN` in the environment, no existing Clipper install /
launcher / data / HKCU keys / shortcuts / process, source tag `v0.9.10` =
`309de5d655b2f286d57aca9c5f71a85a5069f78b`, source version `0.9.10`, and the
v0.9.10 launcher ownership/refusal markers present in `packaging/clipper.nsi`.

The QA checkout head is this QA commit, not `309de5d`; the base is proven from
the public tag commit and source markers.

## Evidence

`accept-summary.json` records every check, both helper outcomes, the parsed
installer exit code and the limitations. `evidence/` holds:

- before/after tree snapshots (path, size, SHA-256, mtime) for app, foreign
  folder, user data, renamed backup
- before/after registry text and shortcut views
- the exact generated helper scripts, `update.log` and `update-result.json`
  from both runs
- installer stdout/stderr for the direct 0.9.8 install and smoke tests
- the fetch handoff with hashes, sizes and Authenticode status

## Deliberately not covered

No uninstall, no compact/test-key update, no GUI relaunch, no consent UI, no
publication, no host execution. Data written by the 0.9.8 helper
(`%LOCALAPPDATA%\Clipper\update.log`, `update-result.json`, `updates\`) is
updater bookkeeping and is excluded from the user-data comparison; everything
else under `%LOCALAPPDATA%\Clipper` must be byte-identical.
