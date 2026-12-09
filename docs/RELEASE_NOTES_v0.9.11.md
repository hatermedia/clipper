# Clipper v0.9.11

Windows x64 compact-update release.

0.9.11 is the first **compact target** for the 0.9.10 base. Installs of exactly
0.9.10 that run the provisioned stable launcher can take the smaller download;
every other install keeps using the full installer. Nothing is installed without
an explicit **Restart and install**. The pinned release key and the compact
eligibility rules are unchanged from 0.9.10.

## Compact updates

- An eligible 0.9.10 install is offered the compact payload with the smaller
  download size stated up front. The app verifies the payload against the signed
  checksums and the embedded target manifest before staging anything.
- The base tree must match `ClipperManifest-0.9.10.json` exactly. A modified
  0.9.10 install, a portable or wheel install, or an install without the
  launcher is never offered a compact update.
- Staging happens without touching the install directory. Only **Restart and
  install** hands off to the launcher, which re-verifies the staged tree, swaps
  it in, and can restore the signed backup if the swap is interrupted.
- A failed or interrupted compact path falls back to the ordinary full
  installer; the smaller download is never the only route.

## Installer and updater

- **Restart and install** now shows Setup's own progress window instead of
  installing silently. Setup closes that window when it finishes and reopens
  Clipper. Silent `/S` installs are unchanged for scripted callers, and older
  installers ignore the extra switch.
- If Setup refuses a launcher folder it did not create (the folder holds other
  files, or it is a link), it names that folder, writes nothing there, and asks
  for it to be renamed as a backup before retrying.
- After an install that stopped, the update bar reports that the update did not
  install instead of showing it as ready, and the status line explains that Setup
  continues in its own window.

## Integrity

- Release checksums are signed with the Ed25519 release key pinned in the shipped
  build. Unsigned metadata, or metadata signed by another key, is refused.
- The compact archive is byte-deterministic for a given target tree, so its
  published digest can be reproduced from the manifest and the staged files.
- The full installer and portable zip are published alongside the compact set
  and remain the update path for every ineligible install.

## Upgrade notes

- 0.9.9 and earlier: install 0.9.11 with the full installer. The 0.9.9 trust
  chain is unchanged.
- 0.9.10: the compact offer appears when the install is the exact 0.9.10 tree
  and the launcher is provisioned; otherwise the full installer is offered.

## Verification

```powershell
python packaging\verify_release.py --release-dir packaging\release `
  --version 0.9.11 --require-portable --require-manifest

python packaging\prepare_compact_release.py publish-check `
  --release-dir packaging\release --version 0.9.11 `
  --public-key 6af383ab1bd307ff601f9572498a5e3ef93de929e59de1c5c921e8ffa306717b

python packaging\prepare_compact_release.py verify-staged `
  --release-dir packaging\release --version 0.9.11 --base-version 0.9.10 `
  --public-key 6af383ab1bd307ff601f9572498a5e3ef93de929e59de1c5c921e8ffa306717b
```

The gates refuse an unsigned or foreign-signed checksum set, a partial compact
set, a stale base manifest, a target manifest that does not describe the packaged
tree, or a compact set that is not smaller than the installer.

Install, compact update, interruption and recovery, fallback, and uninstall
acceptance still have to pass on a disposable Windows x64 fixture before this
release is announced. These notes do not claim that verification has already
been performed, and they quote no artifact sizes or digests.
