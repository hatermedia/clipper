# Clipper v0.9.15

Unpublished full-installer acceptance candidate. Not a public release.

These notes describe the original December 12 candidate. Later
[Python source changes](../CHANGELOG.md) on `main` still carry the 0.9.15
version number. They are outside this candidate.

0.9.15 is prepared to exercise the full-installer release and install path end
to end after the 0.9.14 signing response reached the hosted packaged QA stage.
The runtime, desktop UI, detection, presets, stored data and compact-capable
update client are unchanged; the application payload is the 0.9.13 tree apart
from version resources. Only release automation and its tests differ from the
unpublished 0.9.14 candidate.

## Scope

- Full-installer mode only. No compact payload, envelope or base manifest is
  produced, and no install is offered a compact update from this candidate.
- Release-request identity binding uses the canonical workflow registry
  identity instead of the mutable run title, and the packaged QA step validates
  the authenticated manifest before the uninstall proof.
- No functional changes, UI changes, assets or dependency changes are included.
- No public download links, website changes or release announcement are part of
  this candidate.

## Verification target

- The full hosted build, no-key signing request, offline signing response and
  packaged QA must bind to the same exact source commit and the existing pinned
  release key.
- The signed response must install, smoke-test, match the signed manifest, and
  uninstall without leaving payload-managed files, while preserving unrelated
  user data.
- The repository's existing unprivileged CI is the only automated check
  triggered by the source push. The release workflow is not dispatched as part
  of source preparation.

## Upgrade notes

- Not applicable: this candidate is not published, so no install is offered an
  update from it.
- 0.9.13 remains the current public release.
