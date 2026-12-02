"""Sanitize the PyInstaller payload before packaging.

The developer virtual environment may contain editable-install metadata from an
older Clipper version. PyInstaller can copy that metadata into ``_internal``.
This step removes stale Clipper metadata, Python cache directories, and vendor
SBOMs, writes a clean versioned dist-info, adds build provenance, and fails if
local paths or unwanted files remain.
"""

from __future__ import annotations

import argparse
import os
import platform
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

VIDEO_SUFFIXES = {".mp4", ".mkv", ".mov", ".avi"}
TEMP_SUFFIXES = {".log", ".tmp", ".part", ".bak"}
TEXT_SUFFIXES = {
    ".py",
    ".txt",
    ".json",
    ".md",
    ".rst",
    ".html",
    ".css",
    ".js",
    ".ps1",
    ".cfg",
    ".ini",
    ".toml",
    ".yml",
    ".yaml",
}
TEXT_NAMES = {
    "METADATA",
    "WHEEL",
    "INSTALLER",
    "REQUESTED",
    "RECORD",
    "top_level.txt",
    "BUILD_INFO.txt",
}
GENERIC_USER_PATH_TEXT = re.compile(
    r"[A-Za-z]:[\\/]Users[\\/][^\\/\s\"']+", re.IGNORECASE
)
FILE_URL_TEXT = re.compile(r"file:///[A-Za-z]:/", re.IGNORECASE)
BUILD_ROOT = Path(__file__).resolve().parents[1]

# GitHub-hosted Windows runners use a single standardized public profile. The
# upstream wheels they build embed that account in debug/source strings inside
# otherwise unchanged native extensions, so it is not a private machine leak.
HOSTED_RUNNER_ROOT_RE = re.compile(
    r"[A-Za-z]:[\\/]Users[\\/]runneradmin", re.IGNORECASE
)
# Match the profile account itself, so a bare NUL-terminated profile in a binary
# is still detected. The trailing lookahead is an account-name word boundary, not
# a separator requirement: ``...\runneradmin\x00`` must still be found.
HOSTED_RUNNER_PROFILE_RE = re.compile(
    rb"[A-Za-z]:[\\/]Users[\\/]runneradmin(?![A-Za-z0-9_.-])", re.IGNORECASE
)

# Bytes that legitimately terminate an embedded path string in a native binary.
_HOSTED_PATH_TERMINATORS = frozenset(b"\x00\r\n\t")

# Strict, complete shapes for the only hosted-runner strings that are known to
# ship inside verified upstream wheels. Each pattern is anchored at the profile
# root. ``dirs`` may contain ``..`` (crates such as rustls store
# ``src/crypto/aws_lc_rs/../ring/quic.rs``); the directory components are then
# validated so a path cannot be extended or escape its own crate.
_HOSTED_RUNNER_TOKEN_PATTERNS = {
    "cargo-source": re.compile(
        rb"[A-Za-z]:[\\/]Users[\\/]runneradmin"
        rb"[\\/]\.cargo[\\/]registry[\\/]src[\\/]index\.crates\.io-[0-9a-f]{8,32}"
        rb"[\\/][A-Za-z0-9_][A-Za-z0-9_.+-]*-\d+(?:\.\d+)+(?:[-+][A-Za-z0-9.+-]+)?"
        rb"(?P<dirs>(?:[\\/](?:[A-Za-z0-9_+-]+|\.\.))*)[\\/]"
        rb"(?P<file>[A-Za-z0-9_+-]+(?:\.[A-Za-z0-9_+-]+)*\.(?:rs|c|cc|cpp|cxx|h|hpp))"
        rb"(?::\d+(?::\d+)?)?"
        rb"(?:(?![A-Za-z]:[\\/])[A-Za-z0-9_:.])*",
        re.IGNORECASE,
    ),
    "numpy-cython-include": re.compile(
        rb"[A-Za-z]:[\\/]Users[\\/]runneradmin"
        rb"[\\/]AppData[\\/]Local[\\/]Temp[\\/]build-env-[A-Za-z0-9_-]+"
        rb"[\\/]Lib[\\/]site-packages[\\/]numpy[\\/]"
        rb"__init__\.(?:cython-\d+\.)?pxd"
        rb"(?::\d+(?::\d+)?)?",
        re.IGNORECASE,
    ),
}

# Only these verified third-party native vendor namespaces may contain the
# recognized strings above. A path in any other binary or namespace still fails.
HOSTED_RUNNER_VENDOR_PATTERNS = {
    "hf_xet": frozenset({"cargo-source"}),
    "pydantic_core": frozenset({"cargo-source"}),
    "tokenizers": frozenset({"cargo-source"}),
    "watchfiles": frozenset({"cargo-source"}),
    "scipy": frozenset({"numpy-cython-include"}),
    "shapely": frozenset({"numpy-cython-include"}),
}


def _path_variants(values: tuple[str, ...]) -> tuple[str, ...]:
    expanded: set[str] = set()
    for value in values:
        normalized = value.rstrip("\\/")
        if not normalized:
            continue
        expanded.add(normalized)
        expanded.add(normalized.replace("\\", "/"))
        expanded.add(normalized.replace("/", "\\"))
    return tuple(sorted(expanded))


def _profile_values() -> tuple[str, ...]:
    values: list[str] = []
    try:
        values.append(str(Path.home()))
    except RuntimeError:
        pass
    profile = os.environ.get("USERPROFILE")
    if profile:
        values.append(profile)
    return tuple(values)


def _is_hosted_runner_root(value: str) -> bool:
    return HOSTED_RUNNER_ROOT_RE.fullmatch(value.rstrip("\\/")) is not None


def _personal_paths() -> tuple[str, ...]:
    # BUILD_ROOT is always fatal, even if a build ever ran as the hosted
    # account. The standardized hosted profile itself is excluded from the
    # generic profile scan because it is handled by the dedicated vendor check
    # below, which still fails every occurrence that is not a recognized
    # upstream build path.
    values = [str(BUILD_ROOT)]
    for candidate in _profile_values():
        if _is_hosted_runner_root(candidate):
            continue
        values.append(candidate)
    return _path_variants(tuple(values))


def _personal_path_bytes() -> tuple[bytes, ...]:
    return tuple(value.encode("utf-8", errors="ignore") for value in _personal_paths())


def _vendor_namespace(rel: Path) -> str | None:
    parts = rel.parts
    if parts and parts[0] == "_internal":
        parts = parts[1:]
    if len(parts) < 2:
        return None
    return parts[0]


def _cargo_token_is_valid(match: re.Match[bytes]) -> bool:
    """Validate a Cargo source path without allowing extension or escape.

    ``dirs`` may contain single-level ``..`` components (crates such as rustls
    store ``src/crypto/aws_lc_rs/../ring/quic.rs``), but a normalized path may
    never climb above the crate root.
    """
    dirs = match.group("dirs")
    depth = 0
    # Split on both Windows separators: a mixed path such as
    # ``\src/../../private`` must not be miscounted as a single component.
    for part in re.split(rb"[\\/]", dirs):
        if not part or part == b".":
            continue
        if part == b"..":
            depth -= 1
            if depth < 0:
                return False
        else:
            depth += 1
    return True


def _hosted_token_right_boundary_ok(data: bytes, end: int) -> bool:
    """Reject a recognized token that continues as a longer path.

    A genuine upstream source string ends at a string terminator or immediately
    before the next independently validated absolute path. A following ``/`` or
    ``\\`` means the "recognized" prefix is really part of a longer path (for
    example ``...\\src\\lib.rs\\..\\..\\private``), so it must not be excused.
    """
    following = data[end : end + 1]
    if not following or following[0] in _HOSTED_PATH_TERMINATORS:
        return True
    if (
        following[0:1].isalpha()
        and data[end + 1 : end + 2] == b":"
        and data[end + 2 : end + 3] in (b"\\", b"/")
    ):
        return True
    return False


def _hosted_runner_token_is_recognized(
    data: bytes, start: int, kinds: frozenset[str]
) -> bool:
    for kind in kinds:
        match = _HOSTED_RUNNER_TOKEN_PATTERNS[kind].match(data, start)
        if match is None:
            continue
        token = match.group(0).lower()
        # A recognized upstream source path never names this project, so a
        # smuggled project path cannot hide behind one.
        if b"clipper" in token:
            continue
        if kind == "cargo-source" and not _cargo_token_is_valid(match):
            continue
        if not _hosted_token_right_boundary_ok(data, match.end()):
            continue
        return True
    return False


def _hosted_runner_category(path: Path, dist: Path, data: bytes) -> str | None:
    """Return a failure category for hosted-runner paths, or None if excused."""
    rel = path.relative_to(dist)
    vendor = _vendor_namespace(rel)
    kinds = (
        HOSTED_RUNNER_VENDOR_PATTERNS.get(vendor)
        if vendor is not None and path.suffix.lower() == ".pyd"
        else None
    )
    if not kinds:
        if vendor is not None and path.suffix.lower() == ".pyd":
            return "hosted runner profile path in an unverified native module"
        return "hosted runner profile path in a non-vendor file"
    for match in HOSTED_RUNNER_PROFILE_RE.finditer(data):
        if not _hosted_runner_token_is_recognized(data, match.start(), kinds):
            return (
                "extra hosted runner path beyond the recognized upstream "
                "build paths"
            )
    return None


def _tool_versions() -> dict[str, str]:
    versions = {"Python": sys.version.split()[0]}
    try:
        import PyInstaller

        versions["PyInstaller"] = PyInstaller.__version__
    except Exception:
        versions["PyInstaller"] = "unknown"
    try:
        import PySide6

        versions["PySide6"] = PySide6.__version__
    except Exception:
        versions["PySide6"] = "unknown"
    return versions


def _clean_metadata(dist: Path, version: str) -> list[str]:
    removed: list[str] = []
    roots = (dist, dist / "_internal")
    for root in roots:
        if not root.is_dir():
            continue
        for pattern in ("clipper_gg-*.dist-info", "clipper-*.egg-info"):
            for path in root.glob(pattern):
                if path.is_dir():
                    shutil.rmtree(path)
                    removed.append(str(path.relative_to(dist)))
    for path in (dist / "_internal").rglob("direct_url.json"):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if "file:" in text.lower() or re.search(
            r"(?<![A-Za-z])[A-Za-z]:[\\/]", text
        ):
            path.unlink()
            removed.append(str(path.relative_to(dist)))
    for pattern in ("__pycache__", "sboms"):
        for path in sorted((dist / "_internal").rglob(pattern), reverse=True):
            if not path.is_dir():
                continue
            if pattern == "sboms" and not path.parent.name.endswith(".dist-info"):
                continue
            shutil.rmtree(path)
            removed.append(str(path.relative_to(dist)))

    meta = dist / "_internal" / f"clipper_gg-{version}.dist-info"
    meta.mkdir(parents=True, exist_ok=True)
    (meta / "METADATA").write_text(
        "Metadata-Version: 2.1\n"
        "Name: clipper-gg\n"
        f"Version: {version}\n"
        "Summary: Native Windows local-AI gameplay highlight trimmer\n"
        "Author: hatermedia\n"
        "License: MIT\n"
        "Requires-Python: >=3.10\n"
        "Project-URL: Homepage, https://github.com/hatermedia/clipper\n"
        "Project-URL: Repository, https://github.com/hatermedia/clipper\n",
        encoding="utf-8",
    )
    (meta / "WHEEL").write_text(
        "Wheel-Version: 1.0\n"
        "Generator: clipper-build\n"
        "Root-Is-Purelib: true\n"
        "Tag: py3-none-any\n",
        encoding="utf-8",
    )
    (meta / "top_level.txt").write_text("clipper\n", encoding="utf-8")
    (meta / "INSTALLER").write_text("clipper-build\n", encoding="utf-8")
    (meta / "REQUESTED").write_text("", encoding="utf-8")
    (meta / "RECORD").write_text(
        "METADATA,,\nWHEEL,,\ntop_level.txt,,\nINSTALLER,,\nREQUESTED,,\nRECORD,,\n",
        encoding="utf-8",
    )
    return removed


def _build_info(
    version: str,
    commit: str,
    build_date: str,
    build_type: str,
) -> str:
    tools = _tool_versions()
    lines = [
        f"Clipper {version}",
        f"Commit: {commit}",
        f"Build date: {build_date}",
        f"Build platform: {platform.platform()}",
        f"Build type: {build_type}",
        f"Python: {tools['Python']}",
        f"PyInstaller: {tools['PyInstaller']}",
        f"PySide6: {tools['PySide6']}",
    ]
    return "\n".join(lines) + "\n"


def assert_clean(dist: Path, version: str, commit: str = "") -> None:
    errors: list[str] = []
    build_info = dist / "BUILD_INFO.txt"
    if not build_info.is_file():
        errors.append("BUILD_INFO.txt is missing")
    else:
        text = build_info.read_text(encoding="utf-8", errors="replace")
        if f"Clipper {version}" not in text:
            errors.append("BUILD_INFO.txt has the wrong version")
        if commit and f"Commit: {commit}" not in text:
            errors.append("BUILD_INFO.txt has the wrong commit")
    expected_meta = f"clipper_gg-{version}.dist-info"
    personal = _personal_path_bytes()
    for path in dist.rglob("*"):
        if (
            path.is_dir()
            and path.name.startswith("clipper_gg-")
            and path.name != expected_meta
        ):
            errors.append(f"stale Clipper metadata: {path.relative_to(dist)}")
        if path.is_dir() and path.name == "__pycache__":
            errors.append(f"Python cache directory: {path.relative_to(dist)}")
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        if suffix in VIDEO_SUFFIXES:
            errors.append(f"video file: {path.relative_to(dist)}")
        if suffix == ".gguf":
            errors.append(f"LLM model weight: {path.relative_to(dist)}")
        if suffix in TEMP_SUFFIXES:
            errors.append(f"temporary file: {path.relative_to(dist)}")
        try:
            data = path.read_bytes()
        except OSError:
            continue
        lowered = data.lower()
        if any(value.lower() in lowered for value in personal):
            errors.append(f"build machine path in {path.relative_to(dist)}")
            continue
        if HOSTED_RUNNER_PROFILE_RE.search(data):
            category = _hosted_runner_category(path, dist, data)
            if category is not None:
                errors.append(f"{category}: {path.relative_to(dist)}")
                continue
        text: str | None = None
        if suffix in TEXT_SUFFIXES or path.name in TEXT_NAMES:
            text = data.decode("utf-8", errors="replace")
        if text is not None and (
            GENERIC_USER_PATH_TEXT.search(text) or FILE_URL_TEXT.search(text)
        ):
            errors.append(f"local filesystem path in {path.relative_to(dist)}")
        if path.name == "direct_url.json":
            direct = text or data.decode("utf-8", errors="replace")
            if "file:" in direct.lower() or re.search(
                r"(?<![A-Za-z])[A-Za-z]:[\\/]", direct
            ):
                errors.append(f"local direct_url metadata: {path.relative_to(dist)}")
    if errors:
        raise SystemExit("Payload integrity check failed:\n- " + "\n- ".join(errors))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dist", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--build-date", default="")
    parser.add_argument(
        "--build-type",
        default="PyInstaller onedir, Windows x64 native",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify an already-sanitized payload without modifying it.",
    )
    args = parser.parse_args()
    dist = Path(args.dist).resolve()
    if not (dist / "Clipper.exe").is_file():
        raise SystemExit(f"Clipper.exe not found under {dist}")
    if args.check:
        assert_clean(dist, args.version, args.commit)
        print(f"payload verified: {dist}")
        return 0
    removed = _clean_metadata(dist, args.version)
    build_date = args.build_date or datetime.now(timezone.utc).replace(
        microsecond=0
    ).isoformat()
    (dist / "BUILD_INFO.txt").write_text(
        _build_info(args.version, args.commit, build_date, args.build_type),
        encoding="utf-8",
    )
    assert_clean(dist, args.version, args.commit)
    print(f"sanitized {dist}")
    for item in removed:
        print(f"removed {item}")
    print(f"BUILD_INFO commit {args.commit}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
