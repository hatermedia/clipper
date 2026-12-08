# Publishing Clipper

Clipper ships two ways from the same version:

- Windows installer and portable zip from GitHub Releases
- Python wheel/sdist on PyPI as `clipper-gg`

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
11. Verify every website, README, and release-note media reference points to
    the current workflow demo and current GUI screenshots. Remove retired
    screenshots and recordings instead of leaving stale promotional assets.
12. On NVIDIA hardware, verify live free-VRAM detection with no external
    workload, with a simulated external CUDA allocation, and with telemetry
    unavailable. Confirm that a full model does not start when free memory is
    below the measured allocation plus the 1 GiB reserve.

Do not publish a build whose installer README does not match the staged README
or whose frozen app does not contain the current source.

## Release signing (updater trust)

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

## Bootstrap release: stable launcher plus the exact manifest

The first release that can ever be used as a compact base (call it R1) is a
**full** release. It must still be a normal installer, but it has to carry three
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
   # 1. build the launcher, pinning the same release key into the binary
   $launcher = .\packaging\launcher\build_launcher.ps1 -PublicKeys <hex>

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
   binary, so a writable config can never vouch for a backup. Every switch is
   off by default, so `.\packaging\build_installer.ps1` alone is still the
   byte-identical ordinary build.

   Note: the launcher provisioning path is implemented and source-tested, but
   the uninstall retest for a provisioned launcher has not been run. Treat it as
   opt-in and unverified until that is done.

4. **A signed, pinned release before publishing.** Run the publish gate:

   ```powershell
   python packaging\prepare_compact_release.py publish-check `
     --release-dir packaging\release --version X.Y.Z --public-key <hex>
   ```

   It refuses unless (a) the supplied key is actually in `UPDATE_PUBLIC_KEYS`,
   (b) `SHA256SUMS-X.Y.Z.txt.sig` exists and verifies against that key, and
   (c) the generic and versioned checksum files describe the same artifacts. A
   bootstrap release with no compact assets staged passes this gate, which is
   the intended R1 shape.

### Why this cannot simply ride the tag workflow

`.github/workflows/release.yml` is triggered by a `v*` tag and publishes with
`gh release create` at the end of the run. Its build step passes
`-SigningKey` only when the `CLIPPER_SIGNING_KEY` secret is set, and it never
passes `-EmitCompactManifest` or `-StableLauncherSource`. So a tag push today
produces the ordinary unsigned installer, exactly as before. **No workflow,
secret, or repository setting was changed by this document.**

The guarded alternative, in order of preference:

- **Preferred: publish from artifacts, not from CI.** Build R1 on the trusted
  machine with the command above, run `publish-check`, then create the release
  with `gh release create` from those exact files and upload
  `SHA256SUMS-<version>.txt.sig` next to them. The tag workflow is idempotent:
  it sees the release already exists and stops.
- **If CI must build it:** keep the tag-workflow trigger as-is and set the
  `CLIPPER_SIGNING_KEY` secret, which makes the existing build step sign. That
  is a settings change with a real exposure (a CI-readable seed) and is a
  separate decision, not something this repository enables for you.
- **Build-only CI opt-in:** if a hosted build is needed without publication,
  add a dispatch-only workflow that runs `build_installer.ps1` with the four
  flags above, uploads the artifacts, and contains no `gh release` call. That
  is a small, reviewable addition; it is deliberately **not** included yet so
  the only workflow change in this branch is the read-only asset gate.

## Compact update assets (opt-in, not yet enabled)

Compact updates ship a small payload instead of the full installer, and are only
eligible against an **exact** previous install. They stay dark until
`COMPACT_UPDATES` is enabled in a build that also has `UPDATE_PUBLIC_KEYS` set.

The asset preparation step is `packaging/prepare_compact_release.py`. It never
publishes, never tags, and never downloads anything. It only works on a release
directory you already built:

1. Build with the same-build manifest:

   ```
   packaging\build_installer.ps1 -EmitCompactManifest
   ```

2. Obtain the exact previous release payload and its authenticated metadata
   (installer tree, `ClipperManifest-<base>.json`, `SHA256SUMS-<base>.txt` and
   `.sig`). Nothing is derived from a rebuild of that version.

3. Stage the compact assets. Sign offline at this point, or omit `--signing-key`
   and sign afterwards with `packaging\sign_release.py`:

   ```
   python packaging\prepare_compact_release.py stage `
     --release-dir packaging\release --version 0.9.9 --base-version 0.9.8 `
     --target-dist packaging\desktop-dist\Clipper `
     --target-manifest packaging\release\ClipperManifest-0.9.9.json `
     --base-payload <previous payload tree> `
     --base-manifest <previous release>\ClipperManifest-0.9.8.json `
     --base-checksums <previous release>\SHA256SUMS-0.9.8.txt `
     --base-signature <previous release>\SHA256SUMS-0.9.8.txt.sig `
     --base-public-key <hex> --public-key <hex> `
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

4. Re-verify whenever you like, including in CI, without the payload tree:

   ```
   python packaging\prepare_compact_release.py verify-staged `
     --release-dir packaging\release --version 0.9.9 --base-version 0.9.8 `
     --public-key <hex>
   ```

`.github/workflows/compact-assets-gate.yml` runs exactly that command on an
uploaded artifact, with read-only permissions. It is dispatch-only, is not
triggered by tags, and cannot publish. Enabling compact assets in `release.yml`
itself is a separate, reviewed change and has not been made: the published
unsigned installer path is unchanged.

Do not publish an asset set whose `releasable` flag is `false`, and do not
publish anything from this checkout at all: `UPDATE_PUBLIC_KEYS` is empty, so
`publish-check` refuses every artifact until a key is committed and shipped.

## GitHub release

```powershell
git add -A
git commit -m "vX.Y.Z: ..."
git tag -a vX.Y.Z -m "Clipper vX.Y.Z"
git push origin main
git push origin vX.Y.Z
gh release create vX.Y.Z --title "vX.Y.Z" --notes-file docs\RELEASE_NOTES_vX.Y.Z.md `
  packaging\release\ClipperSetup-X.Y.Z.exe `
  packaging\release\clipper-X.Y.Z-windows-x64-native.zip `
  packaging\release\SHA256SUMS-X.Y.Z.txt `
  packaging\release\SHA256SUMS-X.Y.Z.txt.sig `
  dist\clipper_gg-X.Y.Z-py3-none-any.whl `
  dist\clipper_gg-X.Y.Z.tar.gz `
  packaging\release\ffmpeg-source\*.tar.gz `
  packaging\FFMPEG_SOURCE_MANIFEST.txt
```

## PyPI

```powershell
python -m twine upload --repository pypi dist\clipper_gg-X.Y.Z-py3-none-any.whl dist\clipper_gg-X.Y.Z.tar.gz
```

Do not publish if the clean-profile install test, checksum manifest, or
FFmpeg source assets are missing.
