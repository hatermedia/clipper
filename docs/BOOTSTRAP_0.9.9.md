# 0.9.9 signed-trust bootstrap

This note records the exact, supported route for the first signed Clipper
release. It is a readiness document, not a claim that the release has been built,
validated, tagged, or published.

## Decision

- Base: public `origin/main` at `92bde0d` (0.9.8 source; the v0.9.8 tag itself is
  `fafbf8e`, one docs-only commit behind).
- Shape: full 0.9.9 Windows installer + portable zip + exact payload manifest +
  Ed25519-signed checksums.
- Stable launcher: **not included.** Provisioning and uninstall are not proven on
  a real package. The only evidence so far is a synthetic NSIS compile and a
  registry/Frozen-runtime stub (54/54), which is not evidence about the shipped
  installer. The genuine 0.9.8 installer path is left unchanged.
- Compact updates: **not enabled and not claimed.** 0.9.9 has no compact client
  path, no `COMPACT_UPDATES` switch, and no launcher. It can accept a future full
  release signed by the pinned key; it cannot accept a compact payload.
- Tag/publish: no tag is pushed and no workflow is dispatched in this wave.

## Source changes in this candidate

- `src/clipper/__init__.py` and `pyproject.toml`: version 0.9.9.
- `src/clipper/update.py`: pin the release public key
  `6af383ab1bd307ff601f9572498a5e3ef93de929e59de1c5c921e8ffa306717b`.
  No private material is present.
- `packaging/check_payload_parity.py` and `src/clipper/update_manifest.py`:
  same-build manifest generation and install-parity verification. These are
  packaging tools; the desktop app does not import the manifest module.
- `packaging/build_installer.ps1`: opt-in `-EmitCompactManifest`. It writes the
  manifest before NSIS runs, lists it in both checksum files, and invalidates a
  stale signature. A normal build without the switch is unchanged.
- `packaging/verify_release.py`: fail-closed publish gate.
- `.github/workflows/release.yml`: a key-pinned checkout refuses to build without
  a CI signing key; after the existing install/smoke/uninstall validation it
  requires a signed release and exact manifest parity before `gh release create`.
  If a signed release is built, the payload manifest is published too.
- Release notes and changelog for 0.9.9.

## Exact build and signing pipeline

Run on a clean Windows machine with the pinned toolchain, from a clean tree:

```powershell
.\packaging\build_installer.ps1 -EmitCompactManifest
```

This produces:

- `packaging\release\ClipperSetup-0.9.9.exe`
- `packaging\release\clipper-0.9.9-windows-x64-native.zip`
- `packaging\release\ClipperManifest-0.9.9.json`
- `packaging\release\SHA256SUMS.txt`
- `packaging\release\SHA256SUMS-0.9.9.txt`

The build deliberately does not receive the private key. The release custodian
signs offline, then verifies:

```powershell
python packaging\sign_release.py sign packaging\release\SHA256SUMS-0.9.9.txt `
  --key <offline-path>\clipper-release.key

python packaging\verify_release.py --release-dir packaging\release `
  --version 0.9.9 --require-portable --require-manifest
```

`verify_release.py` trusts only keys pinned in the checkout. It refuses a
missing signature, a signature from an unpinned key, mismatched generic and
versioned checksums, and any missing or tampered artifact.

## Required package validation before publish

The build and the gate are necessary but not sufficient. On a disposable Windows
profile or VM, using the exact artifacts that will be uploaded:

1. Install silently, confirm version/registry/BUILD_INFO, run `--smoke-test`.
2. Verify the installed tree against `ClipperManifest-0.9.9.json` with
   `packaging\check_payload_parity.py verify`.
3. Extract the portable zip, confirm version, run `--smoke-test`, and verify
   parity.
4. Uninstall and confirm the install directory and the Clipper registry keys are
   removed, with a bounded poll. Do not accept a launcher exit code as proof.
5. Re-run `verify_release.py` over the exact uploaded files.

The workflow's existing validation step covers install, smoke, and uninstall for
CI-built releases. A local build must be validated equivalently before publish.

## Supported publish ordering

The tag workflow is not the bootstrap publisher. Creating a release from the
validated artifacts is:

```powershell
gh release create v0.9.9 --target <candidate-commit> `
  --title "Clipper v0.9.9" --notes-file docs\RELEASE_NOTES_v0.9.9.md `
  packaging\release\ClipperSetup-0.9.9.exe `
  packaging\release\clipper-0.9.9-windows-x64-native.zip `
  packaging\release\ClipperManifest-0.9.9.json `
  packaging\release\SHA256SUMS.txt `
  packaging\release\SHA256SUMS-0.9.9.txt `
  packaging\release\SHA256SUMS-0.9.9.txt.sig `
  packaging\release\ffmpeg-source\*.tar.gz `
  packaging\FFMPEG_SOURCE_MANIFEST.txt
```

`--target` creates the tag at the built commit. The tag workflow then either sees
the release already exists and stops, or fails its key-pinned unsigned-build
guard. It cannot publish an unsigned release. Do not push a tag first and race
the workflow; create the release from the exact artifacts.

## Blockers and non-claims

- Stable launcher provisioning/uninstall is unverified on a real package.
  Synthetic NSIS compile and HKCU/frozen stub evidence are not sufficient.
- Compact activation is not equipped by 0.9.9; do not describe it as a compact
  base or as compact-ready.
- Real install/uninstall/parity validation for these exact 0.9.9 artifacts has
  not been run in this wave.
- The private key remains with the manager. Never put it in the tree, CI, logs,
  or this worktree.
- The workflow guard changes need review before the tag is used. No remote
  change, tag, build, or publish was performed here.
