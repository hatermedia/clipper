"""Stage the pinned faster-whisper base.en model for an offline Lite build.

The model is intentionally kept out of the Python wheel (it is larger than the
PyPI artifact limit) and copied into the frozen app by the build scripts.

Every required file is pinned by exact SHA-256 and size, for the exact
MODEL_REVISION, so a Hugging Face cache hit, an already staged payload and a
fresh download are all held to the same byte identity (a size-only check let
older/quantised variants or half-written downloads through).

The pins were derived from public Hugging Face metadata for MODEL_REVISION:
``model.bin`` is stored through Git LFS and its LFS ``oid`` *is* the file
SHA-256; the other three files are plain git blobs, so their upstream blob ids
were reproduced with ``git hash-object`` on copies downloaded from
``https://huggingface.co/Systran/faster-whisper-base.en/resolve/<revision>/``.
All four hashes match the model that is already shipped in
``packaging/models/base.en``. To re-derive a pin after a deliberate revision
bump: download the file at the new revision and run
``python -c "import hashlib,sys;print(hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest())"``
on it, then update MODEL_FILES together with MODEL_REVISION.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sys
from pathlib import Path

MODEL_REPO = "Systran/faster-whisper-base.en"
MODEL_REVISION = "3d3d5dee26484f91867d81cb899cfcf72b96be6c"
MODEL_FILES = {
    "config.json": (
        2227,
        "f3bc3821e9fc76a27bae538e11ae5b677dcdd352b4600429ce7951d398569aeb",
    ),
    "model.bin": (
        145216508,
        "2a166925539a16005f14ff328359f9b9adb9dc4fb631bb3b227526862e93e2ef",
    ),
    "tokenizer.json": (
        2128466,
        "929c5252409436dce1b38a75d1abbcb5e132d170d8e324e4e04ed915fa2d22df",
    ),
    "vocabulary.txt": (
        422309,
        "ff77588746d3a2595d32ab5b69ffd7b95ce2441ac57533cb66fc3eb575a115cf",
    ),
}
REQUIRED_FILES = tuple(MODEL_FILES)
HUB_FOLDER = "models--Systran--faster-whisper-base.en"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify(directory: Path) -> list[str]:
    """Return a problem for every file missing or not matching the pin."""

    problems: list[str] = []
    for name, (size, sha256) in MODEL_FILES.items():
        path = directory / name
        if not path.is_file():
            problems.append(f"{name}: missing")
            continue
        actual_size = path.stat().st_size
        if actual_size != size:
            problems.append(f"{name}: expected {size} bytes, got {actual_size}")
            continue
        actual_sha256 = _sha256(path)
        if actual_sha256 != sha256:
            problems.append(
                f"{name}: expected SHA-256 {sha256}, got {actual_sha256}"
            )
    return problems


def _cached_snapshot(cache_dir: Path) -> Path | None:
    """Find a pinned, hash-verified local snapshot without network access."""

    snapshots = cache_dir / "hub" / HUB_FOLDER / "snapshots"
    if not snapshots.is_dir():
        return None
    candidates = [path for path in snapshots.iterdir() if path.is_dir()]
    # Prefer the pinned revision directory, but the exact file hashes below are
    # what actually authenticate the contents.
    candidates.sort(key=lambda path: path.name != MODEL_REVISION)
    for candidate in candidates:
        problems = verify(candidate)
        if problems:
            if candidate.name == MODEL_REVISION:
                print(
                    f"Ignoring pinned cache snapshot {candidate}: "
                    + "; ".join(problems),
                    file=sys.stderr,
                )
            continue
        if candidate.name != MODEL_REVISION:
            print(
                "Warning: cache snapshot directory "
                f"{candidate.name} is not the pinned revision, but its files "
                "match the pinned SHA-256 set.",
                file=sys.stderr,
            )
        return candidate
    return None


def stage(output: Path) -> None:
    problems = verify(output)
    if not problems:
        print(f"Whisper model already staged and hash-verified: {output}")
        return
    if output.is_dir() and all(
        (output / name).is_file() for name in MODEL_FILES
    ):
        # All files are there but at least one does not match the pin. That is
        # a different model payload, not a half-finished copy, so refuse to
        # overwrite it silently.
        raise SystemExit(
            "Staged Whisper model does not match the pinned "
            f"{MODEL_REPO}@{MODEL_REVISION} files in {output}:\n  "
            + "\n  ".join(problems)
        )

    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".cache")
    cache_dir = base / "Clipper" / "models" / "huggingface"
    snapshot = _cached_snapshot(cache_dir)
    if snapshot is None:
        try:
            from huggingface_hub import snapshot_download
        except ImportError as exc:
            raise SystemExit(
                "huggingface_hub is required to stage the Whisper model."
            ) from exc

        try:
            snapshot = Path(
                snapshot_download(
                    MODEL_REPO,
                    revision=MODEL_REVISION,
                    cache_dir=str(cache_dir),
                    local_files_only=True,
                )
            )
        except Exception:
            try:
                snapshot = Path(
                    snapshot_download(
                        MODEL_REPO,
                        revision=MODEL_REVISION,
                        cache_dir=str(cache_dir),
                    )
                )
            except Exception as exc:
                raise SystemExit(
                    "Could not obtain the pinned Whisper base.en model. "
                    "Connect to Hugging Face once or pre-populate the HF cache."
                ) from exc

        if snapshot.name != MODEL_REVISION:
            print(
                "Warning: huggingface_hub resolved snapshot "
                f"{snapshot} instead of {MODEL_REVISION}; verifying file "
                "hashes instead.",
                file=sys.stderr,
            )

    problems = verify(snapshot)
    if problems:
        raise SystemExit(
            "Whisper model snapshot does not match the pinned "
            f"{MODEL_REPO}@{MODEL_REVISION} files in {snapshot}:\n  "
            + "\n  ".join(problems)
        )

    output.mkdir(parents=True, exist_ok=True)
    for name in MODEL_FILES:
        shutil.copy2(snapshot / name, output / name)

    problems = verify(output)
    if problems:
        raise SystemExit(
            f"Staged Whisper model is not the pinned payload in {output}:\n  "
            + "\n  ".join(problems)
        )
    print(f"Staged Whisper base.en model: {output}")
    for name, (_, sha256) in MODEL_FILES.items():
        print(f"  {name} {sha256}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("output", nargs="?", default="packaging/models/base.en")
    parser.add_argument(
        "--check",
        action="store_true",
        help="only verify an existing staged model against the pinned hashes",
    )
    args = parser.parse_args(argv)
    output = Path(args.output).resolve()
    if args.check:
        problems = verify(output)
        if problems:
            for problem in problems:
                print(problem, file=sys.stderr)
            return 1
        print(f"Whisper model matches the pinned hashes: {output}")
        return 0
    stage(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
