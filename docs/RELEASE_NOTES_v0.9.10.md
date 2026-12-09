# Clipper v0.9.10

Windows x64 compact-capable base release.

0.9.10 is a **full** installer, signed with the key pinned by 0.9.9. It adds the
stable launcher and the compact update client, and it is the first release that a
later version can update compactly. 0.9.9 receives this as an ordinary
full-installer update; nothing about the 0.9.9 trust chain is weakened.

## Compact updates

- A compact offer appears only when **all** of these are true: this build pins a
  release key, the target release carries a complete signed payload set, the
  install is the exact base version that payload was built from, and the stable
  launcher is provisioned.
- The update bar states the smaller download size. Nothing is installed until the
  user chooses **Restart and install**.
- The app downloads and verifies the payload, then hands off to the launcher,
  which waits for the app to exit, re-verifies the staged tree, and swaps it in.
  Every failure falls back to the normal full-installer prompt.
- Any other version, a portable/wheel install, or an install without the launcher
  simply keeps using the full installer.

## Stable launcher

- The installer can provision a small stable launcher beside the install folder,
  with its own runtime and the release key pinned into the binary. The provisioned
  config contains runtime paths and the recovery switch only; it can never add a
  trusted key.
- Shortcuts point at the launcher. The launcher starts the installed app, and
  after an interrupted verified activation it can restore the signed backup.
  Uninstall removes only the launcher's known files and its own bundle folder; the
  install tree and user data are handled by the existing NSIS logic.

## Packaging

- `-EmitCompactManifest` still produces the exact same-build payload manifest and
  lists it in both checksum files. That manifest is a full-release asset, not a
  compact base: the publish gate accepts it for 0.9.10 and requires a distinct
  older base for a successor.
- `packaging/launcher/build_launcher.ps1` defaults to pinning
  `UPDATE_PUBLIC_KEYS` and records every bundle file hash and that key set in
  `ClipperLauncher.build.json`. `build_installer.ps1` verifies it and refuses a
  compact build without the launcher and `-EnableRecovery`.
- Launcher install and uninstall never follow a reparse point, never adopt a
  foreign non-empty sibling folder, and remove only known launcher files plus the
  bundle's own `_internal` tree.
- The tag release workflow refuses to auto-publish a compact-capable checkout: it
  does not build or provision the launcher. Build and publish 0.9.10 from
  validated artifacts with the offline key.

## Before this may be published

The source and packaging gates are necessary but not sufficient. The release is
only publishable after the disposable-fixture acceptance in
[`E2E_0.9.10.md`](E2E_0.9.10.md) passes: 0.9.9 → 0.9.10 full bootstrap,
launcher provisioning, 0.9.10 → successor compact, interruption and recovery,
full-installer fallback, uninstall, and an exact digest comparison of the
uploaded artifacts.

## Verification

```powershell
python packaging\verify_release.py --release-dir packaging\release `
  --version 0.9.10 --require-portable --require-manifest
```

```powershell
python packaging\prepare_compact_release.py publish-check `
  --release-dir packaging\release --version 0.9.10 `
  --public-key 6af383ab1bd307ff601f9572498a5e3ef93de929e59de1c5c921e8ffa306717b
```
