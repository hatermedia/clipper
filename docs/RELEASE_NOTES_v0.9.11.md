# Clipper v0.9.11

Windows x64 compact-update release.

0.9.11 is the first **compact target** for the 0.9.10 base. Installs of exactly
0.9.10 that run the provisioned stable launcher can take the smaller download;
every other install keeps using the full installer. Nothing is installed without
an explicit **Restart and install**. The pinned release key and the compact
eligibility rules are unchanged from 0.9.10.

## Compact updates

- An eligible 0.9.10 install is offered the compact payload. The app verifies the
  payload against the signed checksums and the embedded target manifest before
  staging anything.
- The base tree must match `ClipperManifest-0.9.10.json` exactly. A modified
  0.9.10 install, a portable or wheel install, or an install without the
  launcher is never offered a compact update.
- Staging does not touch the install directory. Only **Restart and install**
  hands off to the launcher, which re-verifies the staged tree, swaps it in, and
  can restore the signed backup if the swap is interrupted.
- An interrupted activation is resolved by the launcher: it either completes the
  swap or restores the signed backup. If the compact path cannot proceed at all,
  the full installer remains available.

## Installer and updater

- Setup can show its own progress window during an install. This needs both a
  0.9.11 or later running client and a 0.9.11 or later Setup. The 0.9.10 client
  still launches Setup silently, so upgrading from 0.9.10 does not show it.
- Setup closes its progress surface when it finishes, and the Clipper helper
  relaunches the app after a successful install.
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
