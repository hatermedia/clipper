"""Offline checks for the public download page, guides and walkthrough media."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import struct
import subprocess
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "docs"
PUBLIC = "https://hatermedia.github.io/clipper/"
REPO = "https://github.com/hatermedia/clipper"
STABLE = f"{REPO}/releases/download/v0.9.13/"
SCENES = ["review", "trim", "framing", "result"]


class Page(HTMLParser):
    def __init__(self, name: str = "index.html") -> None:
        super().__init__()
        self.tags: list[tuple[str, dict]] = []
        self.markup = (SITE / name).read_text(encoding="utf-8")
        self.feed(self.markup)
        self.close()

    def handle_starttag(self, tag: str, attrs: list) -> None:
        self.tags.append((tag, dict(attrs)))

    def all(self, name: str) -> list[dict]:
        return [attrs for tag, attrs in self.tags if name == tag]


def png_size(path: Path) -> tuple[int, int]:
    with path.open("rb") as stream:
        header = stream.read(24)
    assert header.startswith(b"\x89PNG\r\n\x1a\n") and header[12:16] == b"IHDR"
    return struct.unpack(">II", header[16:])


def test_site_refs_resolve_locally_and_privacy_links_survive() -> None:
    home = Page()
    home_ids = {attrs["id"] for _, attrs in home.tags if "id" in attrs}
    assert {"features", "workflow", "ai", "install", "demo", "privacy"} <= home_ids
    assert (SITE / ".nojekyll").exists()
    for name in ("index.html", "404.html", "_og.html"):
        page = Page(name)
        ids = [attrs["id"] for _, attrs in page.tags if "id" in attrs]
        assert len(ids) == len(set(ids))
        assert len(page.all("h1")) == 1
        for tag, attrs in page.tags:
            assert tag not in {"iframe", "embed", "object", "base"}
            if tag == "img":
                assert "alt" in attrs
            for ref in ("aria-labelledby", "aria-describedby", "aria-controls"):
                assert set(attrs.get(ref, "").split()) <= set(ids)
            for key in ("src", "href", "poster"):
                if key not in attrs:
                    continue
                url = urlsplit(attrs[key])
                if url.netloc or url.scheme:
                    if attrs.get("rel") == "canonical":
                        assert attrs[key] == PUBLIC
                    else:
                        assert tag == "a" and attrs[key].startswith(REPO)
                    continue
                if name == "404.html":
                    assert url.path.startswith("/clipper/"), "Deep 404 URLs need the Pages prefix"
                if url.fragment:
                    assert url.fragment in home_ids
                path = (SITE / url.path.removeprefix("/clipper/")).resolve()
                assert path.is_relative_to(SITE) and path.exists(), attrs[key]


def test_site_fonts_match_the_licensed_desktop_files() -> None:
    css = (SITE / "site.css").read_text(encoding="utf-8")
    assert "@import" not in css
    fonts = re.findall(r"""url\(["']?([^'")]+)""", css)
    assert len(set(fonts)) == 3
    for src in [*fonts, "media/fonts/OFL.txt"]:
        assert src.startswith("media/fonts/")
        original = ROOT / "src/clipper/assets/fonts" / Path(src).name
        assert (SITE / src).read_bytes() == original.read_bytes()
    assert "media/fonts/OFL.txt" in {a["href"] for a in Page().all("a")}


def test_only_reviewed_media_and_portable_examples_are_published() -> None:
    # Pages exposes unlinked files too. Never copy a capture workspace or an
    # older demo with recording names and local paths into the public tree.
    reviewed = {
        "icon.png", "stable-0.9.13.png", "checkpoint.mp4", "checkpoint.jpg",
        "checkpoint.vtt", "preview-review.png", "preview-trim.png", "preview-framing.png",
        "fonts/IBMPlexMono-Regular.ttf", "fonts/Inter-Bold.ttf", "fonts/Inter-Regular.ttf",
        "fonts/OFL.txt",
    }
    media = SITE / "media"
    assert {p.relative_to(media).as_posix() for p in media.rglob("*") if p.is_file()} == reviewed
    personal_data = re.compile(
        r"(?i)(?:[a-z]:[\\/]+users[\\/]+[\w.-]|\.dvr\.(?:mp4|mkv)|\b20\d{2}\.\d{2}\.\d{2}\b)"
    )
    for path in [ROOT / "README.md", ROOT / "native/README.md", ROOT / "src/README.md", *SITE.rglob("*")]:
        if path.suffix in {".md", ".html", ".js", ".css", ".vtt"}:
            assert not personal_data.search(path.read_text(encoding="utf-8")), path


def test_editions_privacy_and_hardware_claims_are_distinct() -> None:
    home = Page()
    links = {a["href"] for a in home.all("a")}
    installer = STABLE + "ClipperSetup-0.9.13.exe"
    stable_assets = {
        installer,
        STABLE + "clipper-0.9.13-windows-x64-native.zip",
        STABLE + "SHA256SUMS-0.9.13.txt",
        STABLE + "SHA256SUMS-0.9.13.txt.sig",
    }
    info = json.loads(home.markup.split('type="application/ld+json">')[1].split("</script>")[0])
    assert info["downloadUrl"] == installer and info["softwareVersion"] == "0.9.13"
    assert info["url"] == PUBLIC and info["offers"]["price"] == "0"
    assert stable_assets <= links
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert all(url in readme for url in stable_assets)
    for doc in (home.markup, readme):
        text = " ".join(doc.lower().split())
        for term in (
            "signed release checksums", "unsigned", "no windows publisher signature",
            "local by default", "audio samples", "http is unencrypted", "focus text",
            "physical radeon", "vulkan", "amf", "quick sync", "qwen3.5 4b", "whisper small",
        ):
            assert term in text, term
        assert "footage never" not in text
        assert "releases/latest/download" not in text
    assert 'id="privacy"' in home.markup
    audit = (SITE / "AI_STACK_AUDIT.md").read_text(encoding="utf-8")
    assert "No Radeon GPU was available" in audit
    assert hashlib.sha256((ROOT / "native/fixtures/drive.jpg").read_bytes()).hexdigest() in audit
    assert "msvcp140.dll" in (SITE / "INSTALL_0.9.md").read_text(encoding="utf-8")


def test_preview_downloads_stay_separate_from_the_stable_channel() -> None:
    version = "1.0.0-preview.1"
    tag = f"native-{version}"
    release = f"{REPO}/releases/tag/{tag}"
    base = f"{REPO}/releases/download/{tag}/"
    app = f"{base}clipper-{version}-windows-x64.zip"
    sums = f"{base}SHA256SUMS-{tag}.txt"
    sources = f"{base}clipper-{version}-media-sources.zip"
    home = Page().markup
    stable = home.split('id="stable">')[1].split("</article>")[0]
    preview = home.split('id="preview">')[1].split("</article>")[0]
    assert base not in stable and STABLE not in preview
    assert {url for url in re.findall(r'href="([^"]+)"', preview) if "/download/" in url} == {
        app, sums,
    }
    assert "Unsigned" in preview and "9.8 MB" in preview and "119 MB" in preview
    guide = (ROOT / "native/README.md").read_text(encoding="utf-8")
    for doc in (preview, (ROOT / "README.md").read_text(encoding="utf-8"), guide):
        assert all(url in doc for url in (app, sums, release))
        assert f"{sums}.sig" not in doc
    assert sources in guide and "Get-FileHash -Algorithm SHA256" in guide
    assert "6f87b19f816f59db979b507eea5c9a982c259d98694d52b3b596c325ec9b6504" in guide
    assert "03efdd8a38b1e20b2395f80bcdfec00ccedb69e4" in guide


def test_public_guides_have_working_relative_links_and_headings() -> None:
    for name in (
        "README.md", "native/README.md", "packaging/native/BUILD.md",
        "docs/AI_STACK_AUDIT.md", "docs/AI_MODELS.md", "docs/INSTALL_0.9.md",
        "docs/WORKFLOW_0.9.md", "docs/PUBLISHING.md", "src/README.md",
    ):
        source = ROOT / name
        for ref in re.findall(r"\]\(([^)]+)\)", source.read_text(encoding="utf-8")):
            url = urlsplit(ref)
            if url.netloc:
                assert url.scheme == "https"
                continue
            target = (source.parent / url.path).resolve() if url.path else source
            assert target.is_relative_to(ROOT) and target.exists(), (name, ref)
            if url.fragment:
                titles = re.findall(r"^#+ (.+)$", target.read_text(encoding="utf-8"), re.M)
                assert url.fragment in {
                    re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-") for title in titles
                }, (name, ref)


def test_python_package_and_issue_forms_match_the_supported_editions() -> None:
    # Python distribution metadata can render outside the checkout, where
    # relative images and links to the repository's guides would break.
    project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'readme = "src/README.md"' in project
    text = (ROOT / "src/README.md").read_text(encoding="utf-8")
    assert "clipper ui" in text and "clipper-desktop" in text
    assert "first audio track" in text and "HTTP is unencrypted" in text
    assert all(url.startswith("https://") for url in re.findall(r"\]\(([^)]+)\)", text))
    templates = ROOT / ".github/ISSUE_TEMPLATE"
    assert not (templates / "clip-request.yml").exists()
    for name in ("bug.yml", "feature.yml"):
        form = (templates / name).read_text(encoding="utf-8")
        assert "public" in form and "transcripts" in form and "raw logs" in form
        assert "SERVICE.md" not in form


def test_walkthrough_works_without_scripts_and_uses_new_captures() -> None:
    home = Page()
    figures = home.all("figure")
    assert [item["id"] for item in figures] == SCENES
    assert not any("hidden" in item for item in figures)
    assert len(home.all("figcaption")) == len(SCENES)
    assert [button["aria-controls"] for button in home.all("button")] == SCENES
    assert any("hidden" in d and d.get("class") == "steps" for d in home.all("div"))
    assert [s.get("src") for s in home.all("script") if "src" in s] == ["site.js"]
    for img in home.all("img"):
        if "preview-" in img["src"]:
            assert png_size(SITE / img["src"]) == (int(img["width"]), int(img["height"])) == (1400, 920)
            assert img["alt"] and any(a["href"] == img["src"] for a in home.all("a"))
    assert png_size(SITE / "media/stable-0.9.13.png") == (1300, 900)
    og = {a["property"]: a["content"] for a in home.all("meta") if "property" in a}
    assert og["og:image"] == PUBLIC + "og.png" and og["og:image:alt"]
    assert png_size(SITE / "og.png") == (int(og["og:image:width"]), int(og["og:image:height"])) == (1200, 630)
    video, = home.all("video")
    assert video["preload"] == "none" and "controls" in video and "autoplay" not in video
    assert video["src"] == "media/checkpoint.mp4" and video["poster"] == "media/checkpoint.jpg"
    assert any(link.get("href") == video["src"] for link in home.all("a"))
    track, = home.all("track")
    assert track["kind"] == "captions" and track["srclang"] == "en" and "default" in track
    cues = (SITE / track["src"]).read_text(encoding="utf-8")
    assert cues.startswith("WEBVTT\n") and "00:00:01.250 --> 00:00:03.000" in cues
    assert "chime" in cues and "engine" in cues


def test_exported_walkthrough_has_one_audio_track_and_no_source_metadata() -> None:
    probe = shutil.which("ffprobe")
    if not probe:
        pytest.skip("ffprobe is optional for the site media check")
    raw = subprocess.check_output(
        [probe, "-v", "error", "-show_format", "-show_streams", "-of", "json",
         str(SITE / "media/checkpoint.mp4")], timeout=20
    )
    info = json.loads(raw)
    assert float(info["format"]["duration"]) == 3.0
    video, audio = info["streams"]
    assert (video["codec_name"], video["width"], video["height"]) == ("h264", 1080, 1920)
    assert (audio["codec_name"], audio["channels"]) == ("aac", 1)
    for record in (video, audio, info["format"]):
        assert not {"artist", "author", "title", "comment", "location"} & record.get("tags", {}).keys()
