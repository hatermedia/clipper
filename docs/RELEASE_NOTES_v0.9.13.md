# Clipper v0.9.13

Windows x64 compact successor release.

0.9.13 is the compact target for the exact 0.9.12 base. An install of exactly
0.9.12 that runs the provisioned stable launcher can take the smaller signed
download; every other install keeps using the full installer. Nothing is
installed without an explicit **Restart and install**.

## Compact updates

- An eligible 0.9.12 install is offered the compact payload. The app verifies
  the payload against the signed checksums and the embedded target manifest
  before staging anything.
- The compact metadata is staged against the exact
  `ClipperManifest-0.9.12.json` emitted by the 0.9.12 build. A modified 0.9.12
  install, a portable or wheel install, or an install without the launcher is
  never offered a compact update.
- The envelope advertises `setup_interlock_protocol: 1` only when the 0.9.13
  installer carries the compile-time marker and the same signed checksums list
  its real SHA-256.
- Staging does not touch the install directory. Only **Restart and install**
  hands off to the launcher, which re-verifies the staged tree, swaps it in, and
  can restore the signed backup if the swap is interrupted.
- If the compact path cannot proceed at all, the full installer remains
  available.

## Installer and updater

- The full-installer fallback keeps the signed claim handshake introduced in
  0.9.12. Setup takes the updater transaction lock and validates the
  `clipper-setup-claim/1` claim before writing; a missing, stale or mismatched
  claim is refused without writing.
- The native updater card, measured progress, accessible phase and status text,
  and attempt-correlated outcomes are unchanged from 0.9.12.

## Integrity

- Release checksums are signed with the Ed25519 release key pinned in the
  shipped build. Unsigned metadata, or metadata signed by another key, is
  refused.
- The compact archive is byte-deterministic for a given target tree, so its
  published digest can be reproduced from the manifest and the staged files.
- The full installer and portable zip remain the update path for every
  ineligible install.

## Upgrade notes

- 0.9.12: the compact offer appears when the install is the exact 0.9.12 tree
  and the launcher is provisioned; otherwise the full installer is offered.
- 0.9.11 and earlier: install 0.9.13 with the full installer.
