"""Regenerate the native DLL inventory from the five pinned upstream ZIPs.

Used only when updating runtime versions. No download, install or execution.
Run from a development checkout: python native/maintenance/runtime_hashes.py DIR
where DIR holds cpu.zip, vulkan.zip, cuda.zip, cudart.zip and whisper.zip.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import zipfile
from pathlib import Path
from typing import BinaryIO

ROOT = Path(__file__).resolve().parents[1]


def digest(f: BinaryIO) -> str:
    hasher = hashlib.sha256()
    for block in iter(lambda: f.read(1024 * 1024), b""):
        hasher.update(block)
    return hasher.hexdigest()


def inventory(folder: Path, archive: str) -> dict[str, str]:
    filename = f"{archive}.zip"
    source = (ROOT / "src" / "assets.rs").read_text(encoding="utf-8")
    pin = re.search(r'file\(\s*"' + re.escape(filename) + r'",[^;]*?"([0-9a-f]{64})"', source)
    if pin is None:
        raise ValueError(f"No pin for {filename} in assets.rs")
    with (folder / filename).open("rb") as stream:
        if digest(stream) != pin.group(1):
            raise ValueError(f"{filename} differs from its pin")
        result = {}
        with zipfile.ZipFile(stream) as zip_file:
            for item in zip_file.infolist():
                name = item.filename.rsplit("/", 1)[-1]
                if name not in ("llama-server.exe", "whisper-cli.exe") and not name.endswith(".dll"):
                    continue
                if not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or name in result:
                    raise ValueError(f"Unexpected archive entry: {name}")
                with zip_file.open(item) as raw:
                    result[name] = digest(raw)
        return result


def generate(folder: Path) -> str:
    llama = {name: inventory(folder, name) for name in ("cpu", "vulkan", "cuda")}
    llama["cuda"].update(inventory(folder, "cudart"))
    shared = set.intersection(*(set(files.items()) for files in llama.values()))
    groups = {"llama": dict(shared)}
    for name, files in llama.items():
        groups[name] = dict(set(files.items()) - shared)
    groups["whisper"] = inventory(folder, "whisper")
    return "".join(f"{group} {key} {value}\n" for group, files in groups.items()
                   for key, value in sorted(files.items()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    manifest = ROOT / "runtime.sha256"
    output = generate(args.folder)
    if args.check:
        if manifest.read_text(encoding="utf-8") != output:
            parser.error("runtime.sha256 differs from the pinned archives")
    else:
        with manifest.open("w", encoding="utf-8", newline="\n") as out:
            out.write(output)
