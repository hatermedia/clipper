"""Build the unsigned Windows Rust preview. Independent of the 0.9 release pipeline.

Run on Windows x64 from a clean checkout with the MSVC toolchain and Rust docs:
  cargo fetch --locked --target x86_64-pc-windows-msvc
  python packaging/build_native.py --output target/native-preview
  python packaging/build_native.py --output target/native-preview --verify

Only pinned public notice files and source archives may be downloaded. Set
--offline to require those inputs in --cache as well. Verification reads files
only; it never extracts or launches binaries from a supplied archive.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "packaging/native"
TARGET = "x86_64-pc-windows-msvc"
RUST = "1.94.1"
BINARIES = {"clipper.exe", "clipper-desktop.exe"}
REGISTRY = "registry+https://github.com/rust-lang/crates.io-index"
# Ordinal name@version lines with a final LF. Includes build dependencies and
# proc macros. Re-audit notices against the pinned archives on every change.
REVIEWED = "305657dcdeb28be167258314fc5541892ab86eddf83d28180a3c87fda43fa187"
CRATE_NOTICES = "14f172e17a4f4636f95e2a5582992bfef019bee49129c47c43304a5be9f72693"
RUST_NOTICES = "6fe0b50beeb4370ea9178c14463fc1c49d0d9fe21962a65cbf2de4607bd7867c"
MAX_ARCHIVE = 64 * 1024 * 1024
SYSTEM_DLLS = set("""
    kernel32 shlwapi bcryptprimitives oleaut32 ntdll user32 uiautomationcore
    advapi32 gdi32 api-ms-win-core-synch-l1-2-0 ole32 shell32 psapi pdh powrprof
    crypt32 ws2_32 opengl32 imm32 bcrypt dwmapi uxtheme
""".split())
EXTRA_NOTICES = {
    "epaint_default_fonts": [
        "fonts/emoji-icon-font-mit-license.txt", "fonts/Hack-Regular.txt",
        "fonts/OFL.txt", "fonts/UFL.txt",
    ],
    "ring": [
        "src/polyfill/once_cell/LICENSE-APACHE", "src/polyfill/once_cell/LICENSE-MIT",
        "third_party/fiat/LICENSE",
    ],
    "tracing-core": ["src/spin/LICENSE"],
}
NOTICE = re.compile(r"^(?:licen[cs]e|copying|unlicense|copyright|notices?|legal|authors)\b", re.I)


def require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def notice_digest(files: dict[str, bytes]) -> str:
    return sha("".join(f"{sha(files[n])}  {n}\n" for n in sorted(files)).encode())


def run(*args: str | Path, env: dict | None = None, timeout: int = 120) -> str:
    return subprocess.run(args, cwd=ROOT, env=env, stdout=subprocess.PIPE, check=True,
                          timeout=timeout).stdout.decode("utf-8", "replace").strip()


def clean_commit() -> str:
    require(not run("git", "status", "--porcelain"), "Commit or isolate changes before packaging")
    return run("git", "rev-parse", "--verify", "HEAD")


def version() -> str:
    manifest = (ROOT / "native/Cargo.toml").read_text(encoding="utf-8")
    result = re.search(r'^version = "(\d+\.\d+\.\d+-preview\.\d+)"$', manifest, re.M)
    if not result:
        raise ValueError("Expected a native preview version")
    return result.group(1)


def template(name: str) -> bytes:
    return (DOCS / name).read_text(encoding="utf-8").replace("__VERSION__", version()).encode()


def check_privacy(name: str, data: bytes) -> None:
    # Check both narrow strings and UTF-16LE regardless of alignment.
    lower = data.lower()
    paths = [r":\users", r":\documents and settings", str(ROOT), str(Path.home())]
    for path in paths:
        path = path.lower()
        for spelling in {path, path.replace("\\", "/"), path.replace("\\", "\\\\")}:
            for encoding in ("utf-8", "utf-16le"):
                require(spelling.encode(encoding) not in lower, f"Local path in {name}")
    if name in BINARIES:
        pe = int.from_bytes(data[60:64], "little")
        subsystem = b"\x02\x00" if name == "clipper-desktop.exe" else b"\x03\x00"
        require(data[:2] == b"MZ" and pe >= 64 and data[pe:pe+6] == b"PE\0\0\x64\x86"
                and data[pe+24:pe+26] == b"\x0b\x02" and data[pe+92:pe+94] == subsystem,
                f"Expected a Windows x64 executable with the correct subsystem: {name}")
        for marker in (b"capture-dir", b"capture_dir", b"capture-error.txt"):
            require(marker not in lower, f"QA feature detected in {name}")
        require(b"vcruntime140.dll" not in lower, f"Unexpected dynamic MSVC runtime in {name}")


def check_imports(report: str) -> list[str]:
    modules = {s.strip()[:-4] for s in report.lower().splitlines() if s.strip().endswith(".dll")}
    require("kernel32" in modules, "No DLL import list from dumpbin")
    require(modules <= SYSTEM_DLLS, f"Unexpected imported libraries: {sorted(modules - SYSTEM_DLLS)}")
    return sorted(f"{name}.dll" for name in modules)


def dumpbin() -> Path:
    finder = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft Visual Studio/Installer/vswhere.exe"
    install = run(finder, "-latest", "-products", "*", "-requires",
                  "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationPath")
    candidates = sorted(Path(install).glob("VC/Tools/MSVC/*/bin/Hostx64/x64/dumpbin.exe"))
    require(install and candidates, "MSVC x64 dumpbin is required")
    return candidates[-1]


def pinned(path: Path, url: str, expected: str, offline: bool) -> bytes:
    if not path.exists():
        require(not offline, f"Offline cache is missing {path.name}")
        print(f"Fetching {path.name}", flush=True)
        with urllib.request.urlopen(url, timeout=120) as response:
            data = response.read(32 * 1024 * 1024)
        require(sha(data) == expected, f"Download hash mismatch: {path.name}")
        path.parent.mkdir(exist_ok=True, parents=True)
        with path.open("xb") as out:
            out.write(data)
    data = path.read_bytes()
    require(sha(data) == expected, f"Cached hash mismatch: {path.name}")
    return data


def media_pins() -> list[tuple[str, str, str]]:
    # Reuse the installed edition's three source pins, never its binary staging.
    script = (ROOT / "packaging/fetch_ffmpeg_source.ps1").read_text(encoding="utf-8")
    pattern = (r'Name = "([a-z0-9-]+\.tar\.gz)"\s+Url = "(https://github\.com/[^"]+)"'
               r'\s+Hash = "([0-9a-f]{64})"')
    pins = re.findall(pattern, script)
    require([p[0].split("-")[0] for p in pins] == ["ffmpeg", "x264", "x265"],
            "Review the media source pins")
    return pins


def media_files(cache: Path, offline: bool) -> dict[str, bytes]:
    files = media_notices()
    for name, url, digest in media_pins():
        files[name] = pinned(cache / "ffmpeg-source" / name, url, digest, offline)
    return files


def media_notices() -> dict[str, bytes]:
    note = template("MEDIA_SOURCES.txt")
    for name, url, digest in media_pins():
        note += f"\n{name}\n{url}\n{digest}\n".encode()
    gpl = (ROOT / "src/clipper/assets/COPYING.GPLv3.txt").read_text(encoding="utf-8")
    return {"COPYING.GPLv3.txt": gpl.encode(), "README.txt": note}


def crate_pins() -> dict[str, str]:
    text = (ROOT / "Cargo.lock").read_text(encoding="utf-8")
    pattern = (r'^\[\[package\]\]\nname = "([^"]+)"\nversion = "([^"]+)"\n'
               r'source = "' + re.escape(REGISTRY) + r'"\nchecksum = "([a-f0-9]{64})"$')
    return {f"{n}@{v}": checksum for n, v, checksum in re.findall(pattern, text, re.M)}


def check_packages(keys: list[str]) -> None:
    digest = sha("".join(f"{key}\n" for key in sorted(keys)).encode())
    require(digest == REVIEWED, f"Review licenses for the changed package set: {digest}")


def crate_notices(packages: list[dict], cache: Path, offline: bool) -> dict[str, bytes]:
    """Allowlisted files only. Don't ship cargo metadata, registry paths or the build log."""
    extra = json.loads((DOCS / "license-sources.json").read_text(encoding="utf-8"))
    pins = crate_pins()
    check_packages([f"{p['name']}@{p['version']}" for p in packages])
    files: dict[str, bytes] = {}
    inventory = []
    for package in sorted(packages, key=lambda p: (p["name"], p["version"])):
        name, ver = package["name"], package["version"]
        key = f"{name}@{ver}"
        require(package["source"] == REGISTRY and package["license"] and key in pins,
                f"Missing metadata or registry pin for {key}")
        folder = Path(package["manifest_path"]).parent
        source = folder.parents[2] / "cache" / folder.parent.name / f"{name}-{ver}.crate"
        require(sha(source.read_bytes()) == pins[key], f"Crate checksum mismatch for {key}")
        texts = {f.name: f.read_bytes() for f in folder.iterdir() if f.is_file() and NOTICE.match(f.name)}
        workspace = None
        if not texts:
            revision = json.loads((folder / ".cargo_vcs_info.json").read_bytes())["git"]["sha1"]
            require(revision in extra, f"Missing upstream notices for {key}")
            spec = extra[revision]
            workspace = f"https://github.com/{spec['repo']}/tree/{revision}"
            for file, digest in spec["files"].items():
                url = f"https://raw.githubusercontent.com/{spec['repo']}/{revision}/{file}"
                texts[file] = pinned(cache / "licenses" / revision / file, url, digest, offline)
        for path in EXTRA_NOTICES.get(name, []):
            texts[path] = (folder / path).read_bytes()
        require(texts and all(texts.values()), f"Incomplete license texts for {key}")
        saved = {f"licenses/crates/{name}-{ver}/{file}": text for file, text in texts.items()}
        files.update(saved)
        item = {
            "name": name, "version": ver, "license": package["license"],
            "sha256": pins[key], "source": f"https://crates.io/crates/{name}/{ver}",
            "notices": sorted(saved),
        }
        if workspace:
            item["license_source"] = workspace
        inventory.append(item)
    files["DEPENDENCIES.json"] = (json.dumps(inventory, indent=2) + "\n").encode()
    require(notice_digest(files) == CRATE_NOTICES, "Review changed crate licenses or inventory")
    return files


def compile_binaries() -> tuple[dict[str, Path], list[dict]]:
    require(os.name == "nt" and run("rustc", "--version").startswith(f"rustc {RUST} "),
            f"Use Rust {RUST} on Windows x64")
    env = os.environ.copy()
    cargo = Path(env.get("CARGO_HOME", Path.home() / ".cargo")).resolve()
    env["CARGO_ENCODED_RUSTFLAGS"] = "\x1f".join([
        f"--remap-path-prefix={Path.home()}=/build",
        f"--remap-path-prefix={ROOT}=/src",
        f"--remap-path-prefix={cargo}=/cargo",
        "-Ctarget-feature=+crt-static", "-Clink-arg=/PDBALTPATH:%_PDB%",
    ])
    flags = ["--locked", "--offline"]
    metadata = json.loads(run("cargo", "metadata", *flags, "--format-version", "1",
                              "--filter-platform", TARGET, env=env))
    own = next(p for p in metadata["packages"] if p["name"] == "clipper-native")
    require(own["version"] == version(), "Cargo version mismatch")
    stream = run("cargo", "build", *flags, "--release", "--target", TARGET, "--bins",
                 "--message-format=json-render-diagnostics", env=env, timeout=2400)
    return build_inventory(metadata, own["id"], stream)


def build_inventory(metadata: dict, own_id: str, stream: str) -> tuple[dict[str, Path], list[dict]]:
    compiled: set[str] = set()
    exes: dict[str, Path] = {}
    finished = False
    for line in stream.splitlines():
        event = json.loads(line)
        if event["reason"] == "build-finished":
            finished = event["success"]
        if event["reason"] != "compiler-artifact":
            continue
        if event["package_id"] != own_id:
            compiled.add(event["package_id"])
            continue
        require(set(event["features"]) == {"default", "desktop"}, "Unexpected native features")
        if event["executable"]:
            exe = Path(event["executable"])
            exes[exe.name] = exe
    packages = [p for p in metadata["packages"] if p["id"] in compiled]
    require(finished and set(exes) == BINARIES and len(packages) == len(compiled),
            "Incomplete build inventory")
    return exes, packages


def app_texts() -> dict[str, bytes]:
    files = {name: template(name) for name in ("README.txt", "THIRD_PARTY.txt")}
    for name, source in [("LICENSE.txt", "LICENSE"), ("Cargo.lock", "Cargo.lock"),
                         ("licenses/fonts/OFL.txt", "src/clipper/assets/fonts/OFL.txt")]:
        files[name] = (ROOT / source).read_text(encoding="utf-8").encode()
    return files


def build_info(commit: str, files: dict[str, bytes], imports: dict[str, list[str]]) -> bytes:
    info = [f"Clipper {version()} | unsigned portable preview", f"Commit: {commit}",
            f"Target: {TARGET}", f"Rust: {RUST}", "Features: default, desktop",
            "MSVC runtime: static", "Cargo.lock SHA-256: " + sha(files["Cargo.lock"])]
    for name in sorted(BINARIES):
        info.extend(["", f"{name} SHA-256: {sha(files[name])}", "Imports: " + ", ".join(imports[name])])
    return ("\n".join(info) + "\n").encode()


def application(commit: str, cache: Path, offline: bool) -> dict[str, bytes]:
    exes, packages = compile_binaries()
    files = crate_notices(packages, cache, offline)
    files.update(app_texts())
    rust = Path(run("rustc", "--print", "sysroot")) / "share/doc/rust"
    files["licenses/rust/COPYRIGHT-library.html"] = (rust / "COPYRIGHT-library.html").read_bytes()
    for license_file in (rust / "licenses").glob("*.txt"):
        files["licenses/rust/licenses/" + license_file.name] = license_file.read_bytes()
    imports = {}
    tool = dumpbin()
    for name, path in sorted(exes.items()):
        files[name] = path.read_bytes()
        imports[name] = check_imports(run(tool, "/dependents", path))
    files["BUILD_INFO.txt"] = build_info(commit, files, imports)
    return files


def check_member(name: str) -> None:
    require(all(re.fullmatch(r"[a-zA-Z0-9_+-][a-zA-Z0-9_+.-]*", part)
                and not part.endswith(".")
                and not re.fullmatch(r"con|prn|aux|nul|com[1-9]|lpt[1-9]", part.split(".")[0], re.I)
                for part in name.split("/")), f"Unsafe member: {name}")
    require(name in BINARIES or name.endswith((".txt", ".html", ".json", ".lock", ".tar.gz"))
            or (name.startswith("licenses/crates/") and NOTICE.match(name.split("/")[-1])),
            f"Unexpected payload: {name}")
    require(name in BINARIES or not name.lower().endswith(
                (".exe", ".dll", ".pdb", ".bat", ".ps1", ".cmd", ".lnk", ".vbs", ".com", ".scr")),
            f"Unexpected executable: {name}")


def write_zip(path: Path, files: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, "x") as archive:
        for name, data in sorted(files.items()):
            check_member(name)
            if not name.endswith(".tar.gz"):
                check_privacy(name, data)
            entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = 0o644 << 16
            archive.writestr(entry, data)


def read_zip(path: Path) -> dict[str, bytes]:
    require(path.stat().st_size <= MAX_ARCHIVE, "Oversize ZIP file")
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        require(not archive.comment and 0 < len(names) <= 1500
                and len({s.lower() for s in names}) == len(names),
                "Invalid or duplicate archive entries")
        require(sum(i.file_size for i in archive.infolist()) <= MAX_ARCHIVE, "Oversize payload")
        result = {}
        for entry in archive.infolist():
            check_member(entry.filename)
            require(entry.orig_filename == entry.filename and not entry.flag_bits and not entry.extra
                    and not entry.comment and entry.compress_type == zipfile.ZIP_DEFLATED
                    and entry.external_attr == 0o644 << 16 and entry.file_size > 0,
                    f"Unexpected archive metadata for {entry.filename}")
            data = archive.read(entry)
            if not entry.filename.endswith(".tar.gz"):
                check_privacy(entry.filename, data)
            result[entry.filename] = data
        return result


def filenames() -> tuple[str, str, str]:
    prefix = f"clipper-{version()}"
    return (f"{prefix}-windows-x64.zip", f"{prefix}-media-sources.zip",
            f"SHA256SUMS-native-{version()}.txt")


def checksums(folder: Path) -> bytes:
    return "".join(f"{sha((folder / file).read_bytes())}  {file}\n"
                   for file in filenames()[:2]).encode("ascii")


def verify(folder: Path, commit: str) -> None:
    app, media, sums = filenames()
    require({p.name for p in folder.iterdir()} == {app, media, sums}, "Unexpected release files")
    require(all(p.is_file() and not p.is_symlink() and p.stat().st_size <= MAX_ARCHIVE
                for p in folder.iterdir()), "Expected regular release files within the size limit")
    require((folder / sums).read_bytes() == checksums(folder), "Release checksum mismatch")
    files = read_zip(folder / app)
    texts = app_texts()
    require(BINARIES | {"BUILD_INFO.txt", "DEPENDENCIES.json"} <= set(files),
            "Missing executable or build metadata")
    for name, data in texts.items():
        require(files.get(name) == data, f"Missing or changed {name}")
    info = files["BUILD_INFO.txt"].decode().splitlines()
    reports = [s.removeprefix("Imports: ").split(", ") for s in info if s.startswith("Imports: ")]
    require(len(reports) == len(BINARIES), "Missing import report")
    imports = {}
    for name, modules in zip(sorted(BINARIES), reports):
        imports[name] = check_imports("\n".join(modules))
        binary = files[name].lower()
        require(all(m.encode() + b"\0" in binary for m in imports[name]), f"Import mismatch for {name}")
    require(files["BUILD_INFO.txt"] == build_info(commit, files, imports),
            "Build information does not match this checkout or the executable digests")
    crates = {n: data for n, data in files.items()
              if n == "DEPENDENCIES.json" or n.startswith("licenses/crates/")}
    rust = {n: data for n, data in files.items() if n.startswith("licenses/rust/")}
    require(notice_digest(crates) == CRATE_NOTICES, "Incomplete or changed crate notices")
    require(notice_digest(rust) == RUST_NOTICES, "Incomplete or changed Rust notices")
    inventory = json.loads(files["DEPENDENCIES.json"])
    check_packages([f"{p['name']}@{p['version']}" for p in inventory])
    pins = crate_pins()
    expected = BINARIES | set(texts) | {"BUILD_INFO.txt", "DEPENDENCIES.json"} | set(rust)
    for p in inventory:
        key = f"{p['name']}@{p['version']}"
        require(p["sha256"] == pins[key] and p["license"] and p["notices"], f"Bad notice for {key}")
        for notice in p["notices"]:
            require(notice.startswith(f"licenses/crates/{p['name']}-{p['version']}/"),
                    f"Wrong notice path for {key}")
            expected.add(notice)
    require(set(files) == expected, "Missing or extra application contents")
    sources = read_zip(folder / media)
    notes = media_notices()
    require(set(sources) == set(notes) | {p[0] for p in media_pins()},
            "Missing or extra media source contents")
    require(all(sources[name] == data for name, data in notes.items()), "Wrong media notice")
    for name, _, digest in media_pins():
        require(sha(sources[name]) == digest, f"Media source mismatch for {name}")
    print(f"Verified {commit}, {len(files)} app files, {len(inventory)} external packages.")
    print(checksums(folder).decode("ascii"), end="")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "target/native-preview")
    parser.add_argument("--cache", type=Path, default=ROOT / "target/native-inputs")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--verify", action="store_true", help="Inspect the existing output only")
    args = parser.parse_args()
    folder = args.output.resolve()
    if args.verify:
        verify(folder, run("git", "rev-parse", "--verify", "HEAD"))
        return
    commit = clean_commit()
    require(not folder.exists(), "Choose a new output directory")
    app, media, sums = filenames()
    folder.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder.parent) as tmp:
        stage = Path(tmp) / "preview"
        stage.mkdir()
        write_zip(stage / app, application(commit, args.cache, args.offline))
        write_zip(stage / media, media_files(args.cache, args.offline))
        (stage / sums).write_bytes(checksums(stage))
        verify(stage, commit)
        require(clean_commit() == commit, "Checkout changed while building")
        stage.rename(folder)


if __name__ == "__main__":
    main()
