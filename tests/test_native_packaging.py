"""Portable preview checks with inert fixtures. No Rust build, download or EXE launch."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("build_native", ROOT / "packaging/build_native.py")
assert SPEC and SPEC.loader
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)
COMMIT = "1" * 40


def binary(name: str) -> bytes:
    """Just the header fields that identify a Windows x64 GUI or console image."""
    data = bytearray(180)
    data[:2] = b"MZ"
    data[60] = 64
    data[64:70] = b"PE\0\0\x64\x86"
    data[88:90] = b"\x0b\x02"
    data[156] = 2 if name == "clipper-desktop.exe" else 3
    return bytes(data) + b"kernel32.dll\0"


@pytest.mark.parametrize("name", [
    "../app.txt", "C:/app.txt", "/app.txt", "dir//app.txt", r"dir\item.txt",
    "a./b.txt", "CON.txt", "x/lpt9.txt", "info.txt:stream", "info.txt ",
    "qa.pdb", "ffmpeg.exe", "bin/clipper.exe", "licenses/crates/lib/LICENSE.cmd",
])
def test_rejects_unsafe_or_unexpected_zip_members(name: str) -> None:
    with pytest.raises(ValueError):
        builder.check_member(name)


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16le"])
@pytest.mark.parametrize("spelling", [r"C:\Users\Example", r"D:\\Users\\Example", "e:/UsErS/Example"])
def test_rejects_embedded_local_paths(encoding: str, spelling: str) -> None:
    with pytest.raises(ValueError, match="Local path"):
        builder.check_privacy("details.txt", b"!" + spelling.encode(encoding))


def test_executable_checks_cover_architecture_subsystem_and_capture() -> None:
    for name in builder.BINARIES:
        data = binary(name)
        builder.check_privacy(name, data)
        for bad in [data[:100], data.replace(b"\x64\x86", b"\x4c\x01"),
                    data + b"--capture-dir", data + b"capture-error.txt",
                    data + b"VCRUNTIME140.DLL"]:
            with pytest.raises(ValueError):
                builder.check_privacy(name, bad)
    with pytest.raises(ValueError):
        builder.check_privacy("clipper.exe", binary("clipper-desktop.exe"))


def test_checks_the_actual_dumpbin_import_report() -> None:
    report = "Image has the following dependencies:\r\n    KERNEL32.dll\r\n   ole32.DLL\r\n"
    assert builder.check_imports(report) == ["kernel32.dll", "ole32.dll"]
    for bad in ["", "No imports", report + "  VCRUNTIME140_1.dll", report + "  other library.dll"]:
        with pytest.raises(ValueError):
            builder.check_imports(bad)


def test_cargo_inventory_filters_only_the_main_crate_and_rejects_capture() -> None:
    def event(pkg: str, exe: str | None = None) -> dict:
        return {"reason": "compiler-artifact", "package_id": pkg, "executable": exe,
                "features": ["default", "desktop"] if pkg == "own" else []}

    metadata = {"packages": [{"id": "own"}, {"id": "lib"}, {"id": "unused"}]}
    events = [event("lib"), event("lib"), event("own"), event("own", "clipper.exe"),
              event("own", "clipper-desktop.exe"), {"reason": "build-finished", "success": True}]

    def collect(items: list[dict]):
        return builder.build_inventory(metadata, "own", "\n".join(map(json.dumps, items)))

    exes, packages = collect(events)
    assert set(exes) == builder.BINARIES
    assert packages == [{"id": "lib"}]
    for incomplete in [events[:-1], events[:-2] + events[-1:], [event("unlisted"), *events]]:
        with pytest.raises(ValueError, match="Incomplete"):
            collect(incomplete)
    events[2]["features"].append("capture")
    with pytest.raises(ValueError, match="features"):
        collect(events)
    with pytest.raises(ValueError, match="licenses"):
        builder.check_packages(["unreviewed@1.0.0"])


def test_pins_refuse_wrong_or_absent_local_bytes(tmp_path: Path) -> None:
    source = tmp_path / "input"
    digest = builder.sha(b"good")
    with pytest.raises(ValueError, match="missing"):
        builder.pinned(source, "https://example.invalid", digest, True)
    source.write_bytes(b"good")
    assert builder.pinned(source, "https://example.invalid", digest, True) == b"good"
    source.write_bytes(b"oops")
    with pytest.raises(ValueError, match="mismatch"):
        builder.pinned(source, "https://example.invalid", digest, False)
    assert source.read_bytes() == b"oops"
    assert [name.partition("-")[0] for name, _, _ in builder.media_pins()] == ["ffmpeg", "x264", "x265"]
    assert len(builder.crate_pins()) >= 240


def test_archive_rejects_case_collisions_and_extra_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive = tmp_path / "duplicate.zip"
    builder.write_zip(archive, {"A.txt": b"one", "a.txt": b"two"})
    with pytest.raises(ValueError, match="duplicate"):
        builder.read_zip(archive)
    archive = tmp_path / "comment.zip"
    builder.write_zip(archive, {"A.txt": b"one"})
    with builder.zipfile.ZipFile(archive, "a") as z:
        z.comment = b"unexpected"
    with pytest.raises(ValueError, match="Invalid"):
        builder.read_zip(archive)
    monkeypatch.setattr(builder, "MAX_ARCHIVE", archive.stat().st_size - 1)
    with pytest.raises(ValueError, match="Oversize ZIP"):
        builder.read_zip(archive)


@pytest.fixture
def candidate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    pin = "example@1.0"
    digest = builder.sha(b"archive")
    path = "licenses/crates/example-1.0/LICENSE"
    inventory = [{"name": "example", "version": "1.0", "sha256": digest, "license": "MIT",
                  "notices": [path]}]
    crates = {"DEPENDENCIES.json": json.dumps(inventory).encode(), path: b"public notice"}
    rust = {"licenses/rust/licenses/MIT.txt": b"Rust license"}
    monkeypatch.setattr(builder, "REVIEWED", builder.sha(f"{pin}\n".encode()))
    monkeypatch.setattr(builder, "CRATE_NOTICES", builder.notice_digest(crates))
    monkeypatch.setattr(builder, "RUST_NOTICES", builder.notice_digest(rust))
    monkeypatch.setattr(builder, "crate_pins", lambda: {pin: digest})
    monkeypatch.setattr(builder, "media_pins", lambda: [("ffmpeg-test.tar.gz", "https://example.invalid", digest)])
    app = {**builder.app_texts(), **crates, **rust, **{n: binary(n) for n in builder.BINARIES}}
    app["BUILD_INFO.txt"] = builder.build_info(COMMIT, app, {n: ["kernel32.dll"] for n in builder.BINARIES})
    media = {**builder.media_notices(), "ffmpeg-test.tar.gz": b"archive"}

    def write():
        app_name, media_name, sums = builder.filenames()
        builder.write_zip(tmp_path / app_name, app)
        builder.write_zip(tmp_path / media_name, media)
        (tmp_path / sums).write_bytes(builder.checksums(tmp_path))
        return tmp_path

    return app, media, write


def test_verification_binds_release_to_commit_and_checksums(candidate) -> None:
    _, _, write = candidate
    folder = write()
    builder.verify(folder, COMMIT)
    with pytest.raises(ValueError, match="checkout"):
        builder.verify(folder, "2" * 40)
    sums = folder / builder.filenames()[2]
    sums.write_bytes(sums.read_bytes()[:-1])
    with pytest.raises(ValueError, match="checksum"):
        builder.verify(folder, COMMIT)
    (folder / "log.txt").write_bytes(b"not a release asset")
    with pytest.raises(ValueError, match="Unexpected release files"):
        builder.verify(folder, COMMIT)


@pytest.mark.parametrize(("collection", "key", "reason"), [
    (0, "clipper.exe", "digests"),
    (0, "BUILD_INFO.txt", "checkout"),
    (0, "LICENSE.txt", "changed"),
    (0, "Cargo.lock", "changed"),
    (0, "licenses/crates/example-1.0/LICENSE", "crate notices"),
    (0, "licenses/rust/licenses/MIT.txt", "Rust notices"),
    (0, "DEPENDENCIES.json", "crate notices"),
    (0, "qa-record.json", "extra application"),
    (1, "ffmpeg-test.tar.gz", "source mismatch"),
    (1, "README.txt", "media notice"),
    (1, "COPYING.GPLv3.txt", "media notice"),
    (1, "asset.json", "extra media"),
])
def test_recomputed_archive_sums_do_not_hide_unreviewed_contents(
    candidate, collection: int, key: str, reason: str,
) -> None:
    data = candidate[collection]
    data[key] = data.get(key, b"") + b"unexpected"
    folder = candidate[2]()
    with pytest.raises(ValueError, match=reason):
        builder.verify(folder, COMMIT)


def test_preview_build_has_no_publishing_or_stable_channel_privileges() -> None:
    workflow = (ROOT / ".github/workflows/native-preview.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch:" in workflow and "contents: read" in workflow
    for prohibited in ["contents: write", "push:", "tags:", "secrets.", "gh release",
                       "build_installer", "build_desktop", "upload-artifact"]:
        assert prohibited not in workflow
    actions = [line.split("uses: ")[1].split()[0] for line in workflow.splitlines() if "uses: " in line]
    assert actions and all(len(action.split("@")[1]) == 40 for action in actions)
    assert "build_native.py --verify" in workflow
    assert f"RUSTUP_TOOLCHAIN: \"{builder.RUST}\"" in workflow
    assert "'v*'" in (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
