# Publishing Clipper

For the unsigned Rust preview, follow the separate
[Windows preview build and publication checklist](../packaging/native/BUILD.md).
It uses `native-` tags and has no installer or signed updater.

## Installed 0.9 edition

Use [GitHub Releases](https://github.com/hatermedia/clipper/releases) for
the Windows installer and portable ZIP. Check the tag and actual assets:
0.9.13 has no Python wheel or sdist attached. To install that Python version,
use [the tagged source](INSTALL_0.9.md#build-from-source). The main branch
can contain unpublished changes, and the separate `clipper-gg` listing on
PyPI can lag behind. Publishing the Rust preview leaves both 0.9 channels
unchanged.

## Before publishing

1. Bump the version in `pyproject.toml` and `src/clipper/__init__.py`.
2. Run `pytest -q` and the frozen self-test.
3. Run `packaging\build_installer.ps1`. It creates the installer, portable
   zip, `SHA256SUMS.txt`, and verifies the release payload.
4. Verify the installer README is the current one. The build substitutes
   `__CLIPPER_VERSION__` in `packaging\PORTABLE_DESKTOP_README.txt` and copies
   it to `desktop-dist\Clipper\README.txt`. `build_installer.ps1` rejects a
   README with the wrong version or an unresolved placeholder.
5. Extract `README.txt` from the generated installer and compare it with the
   staged payload. For example:
   `7z e packaging\release\ClipperSetup-X.Y.Z.exe README.txt -o<temp-dir>`.
6. Confirm the installer was built from the current source commit. `BUILD_INFO.txt`
   must record the full commit, and `Clipper.exe` must report the expected file
   and product versions. `build_installer.ps1` refuses a dirty tree and verifies
   both automatically.
7. Confirm neither package contains stale editable metadata. The build removes
   `clipper_gg-*.dist-info` and editable `direct_url.json` files, writes a clean
   versioned package record, and fails if any personal Windows user path is
   present in any payload file. Packaging tests cover these checks.
8. Test the installer on a clean per-user profile or a fresh Windows VM:
   install, launch, first-run AI setup, runtime download, model initialization,
   and one analysis. Verify Ollama is not installed or required.
9. Build wheel/sdist with `python -m build`.
10. Verify notices and license files are present in the payload.
11. Verify every public download and media link against the named edition.
    The walkthrough shows the Rust preview on a generated recording. Use a
    clean profile for 0.9 captures. Check each frame and file for usernames,
    recording names, paths, transcripts and source metadata. Remove obsolete
    media from `docs/` even if no page links to it. Test the walkthrough,
    captions, keyboard navigation and missing-media states after publication.
12. On NVIDIA hardware, verify live free-VRAM detection with no external
    workload, with a simulated external CUDA allocation, and with telemetry
    unavailable. Confirm that a full model does not start when free memory is
    below the measured allocation plus the 1 GiB reserve.

Do not publish a build whose installer README does not match the staged README
or whose frozen app does not contain the current source.

## Release signing (updater trust)

> **0.9.9 bootstrap:** the release public key is already pinned in
> `src/clipper/update.py`. Do not run `keygen` again. The exact build, signing,
> validation, and manual publish order is in
> [`BOOTSTRAP_0.9.9.md`](BOOTSTRAP_0.9.9.md). A key-pinned checkout may not
> auto-publish from a tag without a CI signing secret; the supported bootstrap
> path builds locally and publishes from validated artifacts.

The in-app updater checks the installer's SHA-256 against the release's
`SHA256SUMS-X.Y.Z.txt`. On its own that only detects corruption: anyone who can
publish a GitHub release could also publish matching checksums. A detached
Ed25519 signature made with a key that never touches GitHub closes that gap.

One-time setup:

1. `python packaging\sign_release.py keygen --out <offline path>\clipper-release.key`
   (refuses to write inside the repository). Back the key up offline.
2. Paste the printed public key into `UPDATE_PUBLIC_KEYS` in
   `src\clipper\update.py` and ship that build. From then on, installed apps
   refuse any update whose checksums are unsigned or signed by another key.

Every release:

1. `packaging\build_installer.ps1 -SigningKey <offline path>\clipper-release.key`
   writes `SHA256SUMS-X.Y.Z.txt.sig`.
2. `python packaging\sign_release.py verify packaging\release\SHA256SUMS-X.Y.Z.txt`
3. Upload the `.sig` next to the checksums (see below).

If you also get an Authenticode certificate, sign `ClipperSetup-X.Y.Z.exe`
and set `UPDATE_PUBLISHER` in `update.py` to the certificate subject so the
updater requires that publisher. Any Authenticode signature that Windows
reports as `HashMismatch` or `NotTrusted` is always refused.

Pending updates are never installed silently on launch; the user clicks
**Restart and install**.

## 0.9.10: the compact-capable base release

0.9.9 was the signed-trust bootstrap: installer, manifest, and pinned key, but
no launcher and no compact client. **0.9.10 is the first release that can be used
as a compact base** (R1). It is still a **full** installer, but it carries three
things a plain build does not:

1. **The pinned release key.** `UPDATE_PUBLIC_KEYS` in `src/clipper/update.py`
   must contain the public half of the offline release key. A build that ships
   no key cannot verify the next release, so a signature published later is
   unverifiable. This is the only source change in the bootstrap, and it must be
   committed and tagged like any other.
2. **The same-build manifest.** Build with `-EmitCompactManifest` so
   `packaging\release\ClipperManifest-<version>.json` describes the exact tree
   NSIS packs. That manifest is what R2 will diff against.
3. **The stable launcher, opt-in.** Recovery must survive an interrupted swap,
   so the launcher lives beside the install root. Build and provision it in the
   same release:

   ```powershell
   # 1. build the launcher; it pins UPDATE_PUBLIC_KEYS by default, so the
   #    launcher and the updater always trust the same release key
   $launcher = .\packaging\launcher\build_launcher.ps1

   # 2. build the installer, provisioning that launcher and the exact manifest
   .\packaging\build_installer.ps1 `
     -SigningKey <offline path>\clipper-release.key `
     -EmitCompactManifest `
     -StableLauncherSource $launcher.BundleDir `
     -LauncherSubdir ClipperLauncher `
     -TransactionRoot '$LOCALAPPDATA\Clipper' `
     -EnableRecovery
   ```

   `-StableLauncherSource` is the only build-time input: the installer computes
   the launcher folder from `$INSTDIR` at install time and writes
   `launcher.json` with runtime paths only. Trusted keys live in the built
   binary, so a writable config can never vouch for a backup.

   `build_launcher.ps1` writes `ClipperLauncher.build.json` next to the bundle:
   the full file list with SHA-256 and byte counts plus the keys it pinned. Before
   packaging, `build_installer.ps1` verifies every listed hash, refuses an extra
   unlisted file or a reparse point, and requires the pinned key set to equal
   `UPDATE_PUBLIC_KEYS` exactly. It never executes the bundle. A compact-enabled
   source is refused unless both `-StableLauncherSource` and `-EnableRecovery`
   are supplied, so a compact client can never ship without its runner.

   Note: provisioning is source-tested and compiles, but a real install,
   interruption, and uninstall of the provisioned launcher must be proven on a
   disposable Windows fixture before 0.9.10 is published. The exact gate is
   [`E2E_0.9.10.md`](E2E_0.9.10.md).

4. **A signed, pinned release before publishing.** Run both gates:

   ```powershell
   python packaging\verify_release.py --release-dir packaging\release `
     --version 0.9.10 --require-portable --require-manifest

   python packaging\prepare_compact_release.py publish-check `
     --release-dir packaging\release --version 0.9.10 `
     --public-key 6af383ab1bd307ff601f9572498a5e3ef93de929e59de1c5c921e8ffa306717b
   ```

   `verify_release.py` refuses a missing signature, a signature from an unpinned
   key, mismatched checksum files, or a missing/tampered artifact or manifest.
   `publish-check` refuses unless the supplied key is actually pinned and the
   checksum signature verifies. For the 0.9.10 **base**, its own
   `ClipperManifest-0.9.10.json` is a full-release asset, not a compact trio, and
   the gate passes with that manifest alone. A **successor** passes only when the
   payload archive, the envelope, and a distinct older base manifest are all
   present and listed; a partial set, a target-named "base", or leftover multiple
   base manifests are refused.

### Why this cannot simply ride the tag workflow

`.github/workflows/release.yml` is triggered by a `v*` tag and publishes with
`gh release create` at the end of the run. Its build step never passes
`-StableLauncherSource`, and 0.9.10 ships the compact client. The workflow now
**refuses to build a compact-capable checkout** rather than publish a client with
no provisioned launcher: such a build could never apply a compact update. In
practice the tag workflow cannot publish 0.9.10 or later; it stops before the
build. **No secret, repository setting, or remote change is made by this
document.**

The supported route:

- **Publish from validated artifacts, not from CI.** Build 0.9.10 on the trusted
  machine with the command above, run `verify_release.py` and
  `prepare_compact_release.py publish-check`, then create the release with
  `gh release create` from those exact files and upload
  `SHA256SUMS-<version>.txt.sig` next to them. The tag workflow is idempotent:
  it sees the release already exists and stops.
- **A CI build path** would need a reviewed launcher-build and provisioning step
  before it may publish a compact-capable version. That is deliberately not part
  of this change; the read-only asset gate is the only new workflow. Setting the
  `CLIPPER_SIGNING_KEY` secret does not change this: the compact guard stops the
  run before the signing step, so a tag push still cannot publish these bits.

## Setup interlock capability (optional, build-proven)

Automatic full-installer fallback can hand a signed update to Setup without a
second confirmation, but only when Setup itself participates in the update
transaction lock. That support is a compile-time choice, not a version claim:

```powershell
.\packaging\build_installer.ps1 `
  -SigningKey <offline>\clipper-release.key `
  -StableLauncherSource $launcher.BundleDir `
  -EnableRecovery `
  -SetupInterlock
```

- `-SetupInterlock` adds `/DCLIPPER_SETUP_INTERLOCK` to NSIS. It does **not**
  require `-EmitCompactManifest`, so a full-only bridge release can ship the
  interlock installer with no payload or envelope assets.
- NSIS 3 or newer is required (`FileReadUTF16LE`); the build probes the
  toolchain and refuses an older one.
- The produced installer carries a UTF-16LE version-resource marker. The build
  scans the exact output bytes and fails if the marker is missing, so a define
  that silently did not apply can never be published.
- `prepare_compact_release.py stage` reads that marker from the exact
  `ClipperSetup-<version>.exe` and also requires the versioned checksums to
  list that same file with its real SHA-256. Only then does the signed envelope
  carry `"setup_interlock_protocol": 1`. An unmarked installer, a missing
  checksum entry, or a digest mismatch produces no capability (or refuses an
  inconsistent directory); `verify-staged` and `publish-check` repeat the check
  after signing. There is no filename, version or downloaded-metadata fallback.
- Absence of the field means legacy/manual behaviour: the app must keep using
  the ordinary full-installer flow and must never send an automatic claim.
- The helper's claim file (`<transaction_root>\setup-claim.txt`) is read by a
  Unicode installer. Setup detects the encoding from the first two bytes: a
  UTF-16LE claim without a BOM is preferred and round-trips non-ASCII
  install/state paths; an ASCII claim is accepted only for printable-ASCII
  values (the current helper refuses anything else before writing). A BOM,
  UTF-8 or unknown encoding fails the magic-line check and Setup refuses
  (exit 7); the user can always run Setup manually.

## Compact update assets (0.9.10+)

Compact updates ship a small payload instead of the full installer, and are only
eligible against an **exact** previous install. 0.9.10 enables the client
(`COMPACT_UPDATES = True`), but nothing is offered unless the build also pins a
release key, the target release carries the complete signed trio, the install is
the named base version, and the stable launcher is provisioned. Every other case
falls back to the full installer.

The asset preparation step is `packaging/prepare_compact_release.py`. It never
publishes, never tags, and never downloads anything. It only works on a release
directory you already built:

1. Build with the same-build manifest. The compact-enabled source also requires
   the launcher. Stage the pinned GPL corresponding-source tarballs in
   `packaging\release\ffmpeg-source\` first (the release workflow does this;
   locally copy the pinned archives). The build now discovers them from
   `packaging\FFMPEG_SOURCE_MANIFEST.txt`, verifies their hashes, copies the
   canonical manifest to the release root, and writes both checksum files with
   bare GitHub asset basenames. No manual checksum pre-seed is needed, and
   unknown, stale, duplicate, or path-bearing entries are refused:

   ```powershell
   $launcher = .\packaging\launcher\build_launcher.ps1
   .\packaging\build_installer.ps1 `
     -SigningKey <offline>\clipper-release.key `
     -EmitCompactManifest `
     -StableLauncherSource $launcher.BundleDir `
     -EnableRecovery
   ```

2. Obtain the exact previous release payload and its authenticated metadata
   (installer tree, `ClipperManifest-<base>.json`, `SHA256SUMS-<base>.txt` and
   `.sig`). Nothing is derived from a rebuild of that version.

3. Stage the compact assets. Sign offline at this point, or omit `--signing-key`
   and sign afterwards with `packaging\sign_release.py`:

   ```
   python packaging\prepare_compact_release.py stage `
     --release-dir packaging\release --version 0.9.11 --base-version 0.9.10 `
     --target-dist packaging\desktop-dist\Clipper `
     --target-manifest packaging\release\ClipperManifest-0.9.11.json `
     --base-payload <previous payload tree> `
     --base-manifest <previous release>\ClipperManifest-0.9.10.json `
     --base-checksums <previous release>\SHA256SUMS-0.9.10.txt `
     --base-signature <previous release>\SHA256SUMS-0.9.10.txt.sig `
     --base-public-key 6af383ab1bd307ff601f9572498a5e3ef93de929e59de1c5c921e8ffa306717b `
     --public-key 6af383ab1bd307ff601f9572498a5e3ef93de929e59de1c5c921e8ffa306717b `
     --signing-key <offline path>\clipper-release.key
   ```

   This writes `ClipperPayload-<version>.zip`, `ClipperPayload-<version>.json`
   and `ClipperManifest-<base>.json`, lists all three in both checksum files,
   and removes any stale `.sig`. It refuses unless the previous tree matches its
   manifest exactly, that manifest digest is listed in the previous signed
   checksums, the target manifest was generated from the exact NSIS payload tree,
   the archive matches the plan, and the compact set is smaller than the
   installer. `releasable` is `true` only when both the base and the target
   checksums verified.

   The target's own `ClipperManifest-<version>.json` is retained (it is the base
   for the next release). Any other version-named manifest in the same release
   directory is stale: it is removed together with its checksum lines before the
   files are re-signed. The cleanup only touches regular
   `ClipperManifest-<version>.json` files in that directory and never follows a
   link.

4. Re-verify whenever you like, including in CI, without the payload tree:

   ```
   python packaging\prepare_compact_release.py verify-staged `
     --release-dir packaging\release --version 0.9.11 --base-version 0.9.10 `
     --public-key 6af383ab1bd307ff601f9572498a5e3ef93de929e59de1c5c921e8ffa306717b
   ```

`.github/workflows/compact-assets-gate.yml` runs exactly that command on an
uploaded artifact, with read-only permissions. It is dispatch-only, is not
triggered by tags, and cannot publish. Enabling compact assets in `release.yml`
itself is a separate, reviewed change and has not been made: the published
unsigned installer path is unchanged.

Do not publish an asset set whose `releasable` flag is `false`. This checkout
pins the 0.9.9 release key, so `publish-check` refuses any artifact not signed by
that key and refuses an unsigned or mismatched checksum pair; an empty
`UPDATE_PUBLIC_KEYS` is no longer the failure mode to expect. The exact 0.9.10
acceptance (interruption, fallback, uninstall, downloaded digests) is in
[`E2E_0.9.10.md`](E2E_0.9.10.md).

## Exact manual assets and publish gate

Publish only from validated local artifacts. Never let a tag run publish these
bits (the workflow refuses), never upload an unsigned checksum file, and never
upload before every gate below passes.

**0.9.10 base release** (`packaging\release\` unless noted):

- `ClipperSetup-0.9.10.exe`
- `clipper-0.9.10-windows-x64-native.zip`
- `ClipperManifest-0.9.10.json` (this build's own manifest)
- `SHA256SUMS.txt`, `SHA256SUMS-0.9.10.txt`, `SHA256SUMS-0.9.10.txt.sig`
- `dist\clipper_gg-0.9.10-py3-none-any.whl`, `dist\clipper_gg-0.9.10.tar.gz`
- `ffmpeg-source\*.tar.gz`, `FFMPEG_SOURCE_MANIFEST.txt`

**0.9.11 compact successor** adds the complete trio to that same set:

- `ClipperPayload-0.9.11.zip`
- `ClipperPayload-0.9.11.json`
- `ClipperManifest-0.9.10.json` (the distinct older base manifest)

All of them must be listed in the signed versioned checksums. A target-only
manifest, a payload without an envelope, or two base manifests is not a
publishable compact set.

Gate, in order:

```powershell
python packaging\verify_release.py --release-dir packaging\release `
  --version <version> --require-portable --require-manifest
python packaging\prepare_compact_release.py publish-check `
  --release-dir packaging\release --version <version> --public-key <pinned key>
python packaging\prepare_compact_release.py verify-staged `
  --release-dir packaging\release --version <successor> --base-version <base> `
  --public-key <pinned key>
```

Then hash the exact files you will upload, create the release from those files,
and after upload run `gh release download` plus both gates again over the
downloaded directory. Any mismatch blocks the announcement.

## GitHub release

```powershell
# Gates above must already have passed on these exact files.
gh release create vX.Y.Z --target <candidate-commit> --title "Clipper vX.Y.Z" `
  --notes-file docs\RELEASE_NOTES_vX.Y.Z.md `
  packaging\release\ClipperSetup-X.Y.Z.exe `
  packaging\release\clipper-X.Y.Z-windows-x64-native.zip `
  packaging\release\ClipperManifest-X.Y.Z.json `
  packaging\release\SHA256SUMS.txt `
  packaging\release\SHA256SUMS-X.Y.Z.txt `
  packaging\release\SHA256SUMS-X.Y.Z.txt.sig `
  packaging\release\ClipperPayload-X.Y.Z.zip `
  packaging\release\ClipperPayload-X.Y.Z.json `
  packaging\release\ClipperManifest-<base>.json `
  dist\clipper_gg-X.Y.Z-py3-none-any.whl `
  dist\clipper_gg-X.Y.Z.tar.gz `
  packaging\release\ffmpeg-source\*.tar.gz `
  packaging\FFMPEG_SOURCE_MANIFEST.txt
```

For the 0.9.10 base, omit the three `ClipperPayload-*` / base-manifest lines. Do
not push the tag first; if the tag workflow runs afterwards it sees the release
already exists and stops, or refuses a compact-capable build.

## PyPI

Treat a Python upload as a separate release decision. Check the description
in the built wheel and sdist against [the Python package guide](../src/README.md).
Use absolute public links there. Verify the target version and test both
packages in clean environments before any upload.

```powershell
python -m twine upload --repository pypi dist\clipper_gg-X.Y.Z-py3-none-any.whl dist\clipper_gg-X.Y.Z.tar.gz
```

Do not publish if the clean-profile install test, checksum manifest, or
FFmpeg source assets are missing.
