# Clipper v0.9.9

Windows x64 signed-trust bootstrap release.

This is a deliberately small release. It does not add compact updates, does not
provision the experimental stable launcher, and makes no compact-readiness claim.
Its purpose is to ship a build that can verify signed release metadata from this
point forward.

## Update trust

- The Windows build pins the offline Ed25519 release public key. From 0.9.9 on,
  an update is accepted only when its checksum file is signed by that key.
- The release publishes `SHA256SUMS-0.9.9.txt.sig` next to the checksums. The
  installer executable itself is not Authenticode-signed by this release; the
  signature covers the release checksums, which is what the updater verifies.
- A future full release signed with the same key can be offered to 0.9.9. A
  compact release cannot, because 0.9.9 does not enable or provision the compact
  path.

## Exact payload manifest

- `ClipperManifest-0.9.9.json` is generated from the exact tree NSIS packages in
  the same build and is listed in the signed checksums. It is published for audit
  and future work; it does not change the installer.

## Installer

- Installer, portable zip, shortcuts, registry layout, and uninstall behavior are
  the existing 0.9.8 implementation. The only functional source change is the
  pinned trust anchor and the version bump.
- Install, launch, first-run, and uninstall verification on a clean Windows
  profile or disposable VM is still required before publication. This release
  does not claim that verification has already been performed.

## Verification

```powershell
python packaging\verify_release.py --release-dir packaging\release `
  --version 0.9.9 --require-portable --require-manifest
```

The gate refuses an unsigned release, a signature from an unpinned key,
mismatched checksum files, or a missing or tampered artifact.
