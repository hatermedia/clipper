# Clipper v0.9.14

Unpublished full-installer acceptance candidate. Not a public release.

0.9.14 is prepared to exercise the full-installer release and install path end
to end. It is the v0.9.13 source with only the version metadata changed, so the
runtime, desktop UI, detection, presets, stored data and compact-capable update
client are unchanged.

## Scope

- Full-installer mode only. No compact payload, envelope or base manifest is
  produced, and no install is offered a compact update from this candidate.
- No functional changes, UI changes, assets, dependency changes or PowerShell
  fixes are included. Apart from version resources, the application payload is
  the same tree as 0.9.13.
- No public download links, website changes or release announcement are part of
  this candidate.

## Verification target

- The full hosted build, no-key signing request, offline signing response and
  publication plan must bind to the same exact source commit and the existing
  pinned release key.
- The repository's existing unprivileged CI is the only automated check
  triggered by the source push. The release workflow is not dispatched as part
  of source preparation.

## Upgrade notes

- Not applicable: this candidate is not published, so no install is offered an
  update from it.
- 0.9.13 remains the current public release.
