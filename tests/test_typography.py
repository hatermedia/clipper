from __future__ import annotations

import os
from pathlib import Path

EM_DASH = chr(0x2014)
PATTERNS = (
    EM_DASH,
    "&" + "mdash;",
    "&" + "MDASH;",
    "&#" + "8212;",
    "&#" + "x2014;",
    "&#" + "X2014;",
    "\\" + "u2014",
    "\\" + "U00002014",
    "\\" + "N{EM DASH}",
)

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {
    ".git",
    ".venv",
    ".pytest_cache",
    "__pycache__",
    "node_modules",
    "dist",
    "target",
    ".qa",
}
SKIP_PARTS = {
    ("packaging", "build"),
    ("packaging", "desktop-build"),
    ("packaging", "desktop-dist"),
    ("packaging", "dist"),
}
BINARY_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".ico",
    ".onnx",
    ".dll",
    ".exe",
    ".zip",
    ".whl",
    ".gguf",
    ".mp4",
    ".pyc",
}


def _source_files():
    # Prune build and dependency trees before walking them. A Rust build can
    # create tens of thousands of files in target on its own.
    for directory, folders, files in os.walk(ROOT):
        base = Path(directory)
        rel = base.relative_to(ROOT)
        folders[:] = [
            name for name in folders
            if name not in SKIP_DIRS and (rel / name).parts not in SKIP_PARTS
        ]
        for name in files:
            yield base / name


def test_first_party_sources_contain_no_em_dash() -> None:
    offenders: list[str] = []
    for path in _source_files():
        rel = path.relative_to(ROOT)
        if path.suffix.lower() in BINARY_SUFFIXES or path.suffix.lower() == ".log":
            continue
        try:
            text = path.read_bytes().decode("utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for pattern in PATTERNS:
            if pattern in text:
                offenders.append(f"{rel} ({pattern!r})")
                break
    assert not offenders, "Remove em dash representations from:\n" + "\n".join(
        offenders
    )
