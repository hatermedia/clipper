# Clipper v0.9.12

Windows x64 full-installer bridge release.

0.9.12 is a normal **full installer** for every install. No compact payload
archive or envelope is published for 0.9.12, so every update to 0.9.12 uses the
full installer. The build still carries the compact client, the provisioned
stable launcher, opt-in recovery and the same-build base manifest that the next
compact successor needs, and it adds the Setup side of the signed
automatic-update claim protocol.

## Automatic Setup handoff

- Setup now participates in the updater's transaction instead of running beside
  it. Before it checks or writes anything, Setup takes the same exclusive
  transaction lock and, when the helper launched it automatically, validates
  the signed claim (`clipper-setup-claim/1`) written under that lock.
- The claim binds the attempt to this version, the install root and the
  transaction root. A missing, stale or mismatched claim is refused before any
  write; the user can always run Setup manually.
- The automatic route is used only when the signed update metadata declares
  `setup_interlock_protocol: 1`. Without that proof the existing manual
  full-installer flow is unchanged and no claim is sent.
- Results are distinct: exit 6 when the lock could not be taken, exit 7 when the
  claim or another precondition was refused (nothing written), and exit 8 when
  the install completed but a stale record could not be quarantined.
- After a verified complete install, Setup quarantines an orphan marker, journal
  or claim rather than deleting it. The helper leaves the marker to Setup after
  handoff, so a very fast successful Setup is never re-marked.

## Updater card

- The updater now shows a native Windows progress card: one changing phase, one
  bar, measured byte progress only for phases that can be measured, and an
  indeterminate block where no measurement exists. There is no synthetic
  percentage.
- The card exposes the phase and status text to Narrator, throttles progress
  announcements to phase changes and quarter steps, and keeps the swap window
  non-cancellable.
- Explicit **Restart and install** consent is still required. The two safe
  outcomes are no longer conflated: an install that changed nothing is reported
  as unchanged, a verified restore is reported as the previous version
  restored, and an unresolved state names the Start-menu repair route.
- The durable outcome is attempt-correlated, so a successful update is never
  reported as a restart failure and another attempt's record is never touched.

## Packaging and integrity

- The installer is compiled with the Setup interlock, and the build refuses to
  finish if the produced installer does not carry the compile-time protocol
  marker.
- `ClipperManifest-0.9.12.json` is emitted from the exact tree NSIS packages.
  That manifest is the base for the next compact successor. 0.9.12 itself
  publishes no compact payload archive or envelope.
- `BUILD_INFO.txt` records the full source commit, and the build refuses a dirty
  tree, a mismatched version resource, or a payload that does not match the
  manifest.
- Release checksums remain signed with the pinned Ed25519 key. Unsigned
  metadata, or metadata signed by another key, is refused by the shipped app.

## Upgrade notes

- 0.9.11 and earlier, portable and wheel installs, and installs without the
  launcher update to 0.9.12 with the full installer.
- Keep the provisioned stable launcher and the recovery switch to be eligible
  for the next compact successor, which targets the exact 0.9.12 tree.
