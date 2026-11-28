# Clipper v0.9.1

Windows x64 release. Published 2026-11-29.

This maintenance release hardens the app after a full code audit and fixes a
batch-scanning regression in the Standard AI director.

## Batch scanning

- The AI Director now reuses a model server that is already resident instead of
  treating its VRAM as unavailable and rejecting every later file in a folder.
- The serial VRAM plan counts only models that still need to be loaded.
- Files that finish with warnings but no clips now appear in the highlight list,
  so an AI or media failure is not shown as an unexplained empty scan.

## Security and consistency

- The updater supports optional Ed25519 signatures over release checksums,
  refuses broken or untrusted Authenticode signatures, and never installs a
  pending update automatically on launch.
- The updater and installer stop only `Clipper.exe` processes running from the
  install folder instead of every process with that name.
- The legacy web UI rejects foreign `Host` headers, cross-site and foreign-origin
  API calls, and adds CSP and related headers.
- `CLIPPER_ROOTS` can confine web UI browse, scan, thumbnail, and export paths;
  the Docker image uses this for `/footage` and `/out`.
- The web UI vendors Alpine.js and Tailwind locally and uses the AI Director
  instead of the old heuristic peak picker.
- Custom local-server URLs must be HTTP(S); the desktop warns before sending
  footage outside the local network or over plain HTTP.
- Bundled llama.cpp servers require a random per-launch API key.
- Transcript, OCR, and earlier model text are fenced as untrusted prompt data.
- Only one desktop instance can run at a time, preventing library and queue
  write races.
- Model licences are shown before the first download.
- Frozen builds prefer bundled FFmpeg over a binary found on `PATH`.
- Export filenames preserve Unicode letters and digits and reject oversized
  format widths.
- CI now runs tests and a desktop smoke test on Windows and builds/probes the
  Docker image.

## Verification

- Full test suite: **288 passed, 1 skipped**.
- The installer and portable zip are built from a clean tree and include
  `BUILD_INFO.txt`, 0.9.1 Windows version resources, clean package metadata, and
  no local build paths.
- Final package and installation results are recorded in
  [`VALIDATION_0.9.1.md`](VALIDATION_0.9.1.md).

## Notes

- The installer remains unsigned. Ed25519 checksum-signature support is present
  but is not enforced until release public keys are configured.
- AMD and Intel AI acceleration is not validated; the bundled AI runtime remains
  NVIDIA/CUDA-focused.
