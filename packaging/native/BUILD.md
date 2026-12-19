# Building a Windows preview

This procedure is for a separate **unsigned Rust prerelease**. Keep release
tags in the form `native-1.0.0-preview.1`. The `v*` tags, installer, signed
update checksums, launcher and compact update jobs belong to the 0.9 edition.

## Local build

Use a trusted, clean checkout on Windows x64, Visual Studio C++ build tools
(including MSVC, Windows SDK, `dumpbin` and `vswhere`), Git, Python 3.10+
and Rust 1.94.1 for `x86_64-pc-windows-msvc` with `rust-docs`. The builder
uses only the Python standard library. From the repository root:

```powershell
$env:RUSTUP_TOOLCHAIN = '1.94.1'
cargo fetch --locked --target x86_64-pc-windows-msvc
python packaging/build_native.py
python packaging/build_native.py --verify
```

Choose a new `--output` folder for every build. The default is
`target/native-preview`. The build uses locked offline Cargo dependencies.
It can fetch pinned license texts and three media source archives into
`target/native-inputs`. To reuse an already populated cache without network
access, add `--cache <directory> --offline` to the build. The manual
**Check native Windows package** workflow runs an independent build of `main`
and checks the extracted CLI. It has read-only access and publishes nothing.

The output folder must contain exactly:

- `clipper-<version>-windows-x64.zip`: both executables with the default
  desktop features, build metadata, license texts, inventory and lockfile.
- `clipper-<version>-media-sources.zip`: unmodified FFmpeg, x264 and x265
  reference archives. These omit other libraries and the vendor build
  environment. See [MEDIA_SOURCES.txt](MEDIA_SOURCES.txt) for the limits.
- `SHA256SUMS-native-<version>.txt`: SHA-256 of the two ZIPs.

The build remaps compiler paths, links the MSVC runtime statically, checks
actual `dumpbin /dependents` output and excludes the `capture` feature.
`--verify` reads ZIPs without extracting or launching binaries. It checks
the checkout commit, contents, PE header, build report, hashes, source
pins, notices and common embedded local paths. Check the downloaded ZIP
hashes against a trusted record separately. An unsigned checksum list
beside a binary cannot authenticate the publisher. Binary hashes may
differ across independent builds.

## Updating notices

Audit the exact registry packages in Cargo's `compiler-artifact` messages,
including build dependencies. Check their `.crate` archives against
`Cargo.lock`, compare the included texts with the archived files, and look
for additional nested notices and embedded fonts. For missing workspace
licenses, use the crate's `.cargo_vcs_info.json` revision and pin the
upstream files in [license-sources.json](license-sources.json).

`REVIEWED` hashes the ordinal-sorted `name@version` lines encoded as UTF-8
with a final LF. `CRATE_NOTICES` covers the inventory and all included
crate notices. `RUST_NOTICES` covers the pinned toolchain's library
copyright file and license texts. Both use `notice_digest()` in the
builder. A change to any digest requires a fresh review.

## Publication checklist

1. Confirm the commit passed CI and the builder verified both archives.
   Recheck each executable's imports, version and path scan. Extract the
   complete app ZIP to a new folder with a disposable `CLIPPER_NATIVE_HOME`.
   Test `clipper-desktop.exe --smoke-test`, setup, CLI probe, scan, review,
   export and an unavailable encoder. Record the actual hardware.
2. Review the release notes, screenshots and support links. Use generated
   recordings for public media. Keep profiles, logs, raw scan JSON, model
   weights, vendor binaries and local paths out of the release.
3. Confirm explicit approval to publish, check that the target tag and
   release are unused, then push the preview tag at the exact verified
   `BUILD_INFO.txt` commit. Check the remote tag resolves to that commit.
4. Create a GitHub **prerelease** with the three files above and the
   reviewed notes. Use `--verify-tag --prerelease --latest=false` when
   using the GitHub CLI. Never replace existing files or run `v*` workflows.
5. Fetch all files anonymously. Compare the hashes with the original
   trusted copies and run `--verify` from a checkout of the tag. Confirm
   `/releases/latest` still points at the signed 0.9 channel before linking
   the preview from the website.
