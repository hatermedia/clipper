from __future__ import annotations

import json
from pathlib import Path

import pytest

from clipper.library import ClipLibrary, LibraryError
from clipper.models import AnalysisSummary, ClipWindow, FileAnalysis, MediaInfo


def make_summary(
    source: Path,
    *,
    start: float = 1.0,
    end: float = 7.0,
    note: str = "post this",
    tags: tuple[str, ...] = ("clutch",),
    keep: bool = True,
) -> AnalysisSummary:
    clip = ClipWindow(
        start=start,
        end=end,
        peak=(start + end) / 2,
        score=0.81,
        reason="AI round (HUD): VICTORY",
        evidence={
            "model": "lfm3-omni",
            "kind": "round",
            "confidence": 0.81,
            "transcript": [{"start": 2.0, "end": 3.0, "text": "let's go"}],
        },
        tags=list(tags),
        note=note,
        keep=keep,
    )
    return AnalysisSummary(
        files=[
            FileAnalysis(
                path=str(source),
                name=source.name,
                info=MediaInfo(path=str(source), duration=20.0, width=1920, height=1080),
                clips=[clip],
                previews=[str(source.with_suffix(".jpg"))],
            )
        ],
        input_path=str(source.parent),
        setting_summary={"ai_game": "Valorant"},
    )


def make_scan(
    specs: list[tuple[Path, list[tuple[float, float]]]],
    *,
    note: str = "",
    tags: tuple[str, ...] = (),
    keep: bool = True,
) -> AnalysisSummary:
    files = [
        FileAnalysis(
            path=str(source),
            name=source.name,
            info=MediaInfo(path=str(source), duration=60.0, width=1920, height=1080),
            clips=[
                ClipWindow(
                    start=start,
                    end=end,
                    peak=(start + end) / 2,
                    score=0.81,
                    reason="AI round (HUD): VICTORY",
                    tags=list(tags),
                    note=note,
                    keep=keep,
                )
                for start, end in windows
            ],
        )
        for source, windows in specs
    ]
    return AnalysisSummary(files=files, input_path=str(specs[0][0].parent))


def test_rescan_keeps_decisions_from_separately_reviewed_files(tmp_path: Path) -> None:
    a = tmp_path / "a.mp4"
    b = tmp_path / "b.mp4"
    a.write_bytes(b"a")
    b.write_bytes(b"b")
    library = ClipLibrary(tmp_path / "library.json")

    first = library.save(make_scan([(a, [(1.0, 7.0)])]))
    a_clip_id = first.files[0].clips[0].id
    library.set_clip(
        first.scan_id, a_clip_id, keep=False, note="A rejected", tags=["a-tag"]
    )
    library.record_exports(
        first.scan_id,
        [
            {
                "clip_id": a_clip_id,
                "path": str(tmp_path / "a-short.mp4"),
                "preset": "shorts",
                "at": "2026-12-01T10:00:00+00:00",
            }
        ],
    )

    second = library.save(make_scan([(b, [(10.0, 16.0)])]))
    b_clip_id = second.files[0].clips[0].id
    library.set_clip(
        second.scan_id, b_clip_id, keep=True, note="B keep", tags=["b-tag"]
    )
    library.record_exports(
        second.scan_id,
        [
            {
                "clip_id": b_clip_id,
                "path": str(tmp_path / "b-short.mp4"),
                "preset": "reels",
                "at": "2026-12-01T11:00:00+00:00",
            }
        ],
    )

    combined = library.save(
        make_scan(
            [(a, [(1.0, 7.0)]), (b, [(10.0, 16.0)])],
            note="fresh",
            tags=("fresh",),
        )
    )

    clips = {item.path: item.clips[0] for item in combined.files}
    clip_a = clips[str(a)]
    clip_b = clips[str(b)]
    assert clip_a.id == a_clip_id
    assert clip_a.keep is False
    assert clip_a.note == "A rejected"
    assert clip_a.tags == ["a-tag"]
    assert [item["preset"] for item in clip_a.exports] == ["shorts"]
    assert clip_b.id == b_clip_id
    assert clip_b.keep is True
    assert clip_b.note == "B keep"
    assert clip_b.tags == ["b-tag"]
    assert [item["preset"] for item in clip_b.exports] == ["reels"]

    loaded_first = library.load(first.scan_id)
    loaded_second = library.load(second.scan_id)
    assert loaded_first is not None
    assert loaded_second is not None
    assert loaded_first.files[0].clips[0].note == "A rejected"
    assert loaded_second.files[0].clips[0].note == "B keep"
    assert len(library.scans()) == 3

    # Rescanning again inherits the same history without duplicating exports.
    again = library.save(make_scan([(a, [(1.0, 7.0)]), (b, [(10.0, 16.0)])]))
    again_a = {item.path: item.clips[0] for item in again.files}[str(a)]
    assert [item["preset"] for item in again_a.exports] == ["shorts"]
    assert len(again_a.exports) == 1


def test_rescan_uses_newest_record_for_each_clip(tmp_path: Path) -> None:
    source = tmp_path / "match.mp4"
    source.write_bytes(b"video")
    library = ClipLibrary(tmp_path / "library.json")

    older = library.save(make_scan([(source, [(1.0, 7.0), (20.0, 26.0)])]))
    primary_id = older.files[0].clips[0].id
    extra_id = older.files[0].clips[1].id
    library.set_clip(
        older.scan_id, primary_id, keep=False, note="older primary", tags=["old"]
    )
    library.set_clip(
        older.scan_id, extra_id, keep=False, note="older extra", tags=["old-extra"]
    )
    library.record_exports(
        older.scan_id,
        [
            {
                "clip_id": primary_id,
                "path": str(tmp_path / "old-primary.mp4"),
                "preset": "old",
                "at": "2026-12-01T09:00:00+00:00",
            },
            {
                "clip_id": extra_id,
                "path": str(tmp_path / "old-extra.mp4"),
                "preset": "extra",
                "at": "2026-12-01T09:05:00+00:00",
            },
        ],
    )

    middle = library.save(make_scan([(source, [(1.0, 7.0)])]))
    library.set_clip(middle.scan_id, primary_id, keep=True, note="", tags=[])
    library.record_exports(
        middle.scan_id,
        [
            {
                "clip_id": primary_id,
                "path": str(tmp_path / "new-primary.mp4"),
                "preset": "new",
                "at": "2026-12-01T10:00:00+00:00",
            }
        ],
    )

    latest = library.save(
        make_scan(
            [(source, [(1.0, 7.0), (20.0, 26.0)])],
            note="fresh",
            tags=("fresh",),
        )
    )
    primary = latest.files[0].clips[0]
    extra = latest.files[0].clips[1]

    # The newer record cleared the note/tags and un-rejected this clip, so an
    # older note or rejection must not come back.
    assert primary.keep is True
    assert primary.note == ""
    assert primary.tags == []
    assert [item["preset"] for item in primary.exports] == ["old", "new"]

    # This clip only exists in the older record, so its newest matching record
    # is still the older one even though a newer scan exists for the source.
    assert extra.keep is False
    assert extra.note == "older extra"
    assert extra.tags == ["old-extra"]
    assert [item["preset"] for item in extra.exports] == ["extra"]

    loaded_older = library.load(older.scan_id)
    assert loaded_older is not None
    assert loaded_older.files[0].clips[0].note == "older primary"
    assert loaded_older.files[0].clips[1].keep is False


def test_rescan_does_not_borrow_decisions_from_another_path(tmp_path: Path) -> None:
    a = tmp_path / "a.mp4"
    other = tmp_path / "other.mp4"
    a.write_bytes(b"a")
    other.write_bytes(b"o")
    library = ClipLibrary(tmp_path / "library.json")

    first = library.save(make_scan([(a, [(1.0, 7.0)])]))
    library.set_clip(
        first.scan_id, first.files[0].clips[0].id, note="A note", tags=["a"]
    )
    second = library.save(make_scan([(other, [(1.0, 7.0)])]))
    library.set_clip(
        second.scan_id,
        second.files[0].clips[0].id,
        keep=False,
        note="other note",
        tags=["other"],
    )

    rescan = library.save(
        make_scan([(a, [(1.0, 7.0)])], note="fresh", tags=("fresh",))
    )
    clip = rescan.files[0].clips[0]
    assert clip.keep is True
    assert clip.note == "A note"
    assert clip.tags == ["a"]


def test_rescan_uses_newest_older_stored_record_without_clip_ids(
    tmp_path: Path,
) -> None:
    source = tmp_path / "match.mp4"
    source.write_bytes(b"video")
    path = tmp_path / "library.json"
    older = make_summary(source, note="old note", tags=("old",), keep=True)
    newer = make_summary(source, note="", tags=(), keep=False)
    records = []
    stale = older.to_dict(include_previews=False)
    fresh = newer.to_dict(include_previews=False)
    for raw, scan_id, stamp in (
        (stale, "scan_older", "2026-01-01T00:00:00+00:00"),
        (fresh, "scan_newer", "2026-02-01T00:00:00+00:00"),
    ):
        raw["scan_id"] = scan_id
        raw["created_at"] = stamp
        raw["updated_at"] = stamp
        for file in raw["files"]:
            for clip in file["clips"]:
                clip.pop("id", None)
        records.append(raw)
    # Older libraries may be stored out of order and without clip ids.
    path.write_text(json.dumps({"schema": 1, "scans": records}), encoding="utf-8")

    library = ClipLibrary(path)
    rescan = library.save(make_summary(source, note="fresh", tags=("fresh",)))
    clip = rescan.files[0].clips[0]
    assert clip.keep is False
    assert clip.note == ""
    assert clip.tags == []
    assert clip.id

def test_save_load_roundtrip(tmp_path: Path) -> None:
    source = tmp_path / "match.mp4"
    source.write_bytes(b"video")
    library = ClipLibrary(tmp_path / "library.json")
    summary = library.save(make_summary(source))

    assert summary.scan_id.startswith("scan_")
    assert summary.files[0].clips[0].id
    loaded = library.load(summary.scan_id)
    assert loaded is not None
    clip = loaded.files[0].clips[0]
    assert clip.reason == "AI round (HUD): VICTORY"
    assert clip.evidence["kind"] == "round"
    assert clip.tags == ["clutch"]
    assert clip.note == "post this"
    assert loaded.setting_summary["ai_game"] == "Valorant"
    assert loaded.files[0].previews == [str(source.with_suffix(".jpg"))]

    scans = library.scans()
    assert len(scans) == 1
    assert scans[0].clips == 1
    assert scans[0].kept == 1


def test_rescan_preserves_decisions_by_clip_id(tmp_path: Path) -> None:
    source = tmp_path / "match.mp4"
    source.write_bytes(b"video")
    library = ClipLibrary(tmp_path / "library.json")
    first = library.save(make_summary(source))
    clip_id = first.files[0].clips[0].id
    library.set_clip(
        first.scan_id,
        clip_id,
        keep=False,
        note="too long",
        tags=["boring"],
    )

    second = library.save(make_summary(source))
    assert second.scan_id != first.scan_id
    clip = second.files[0].clips[0]
    assert clip.keep is False
    assert clip.note == "too long"
    assert clip.tags == ["boring"]


def test_saving_the_same_scan_updates_in_place(tmp_path: Path) -> None:
    source = tmp_path / "match.mp4"
    source.write_bytes(b"video")
    library = ClipLibrary(tmp_path / "library.json")
    first = library.save(make_summary(source))
    created = first.created_at
    first.files[0].clips[0].note = "updated"
    library.save(first)
    scans = library.scans()
    assert len(scans) == 1
    assert scans[0].created_at == created
    loaded = library.load(first.scan_id)
    assert loaded.files[0].clips[0].note == "updated"


def test_changed_clip_boundaries_get_a_new_decision_key(tmp_path: Path) -> None:
    source = tmp_path / "match.mp4"
    source.write_bytes(b"video")
    library = ClipLibrary(tmp_path / "library.json")
    first = library.save(make_summary(source, start=1.0, end=7.0))
    library.set_clip(first.scan_id, first.files[0].clips[0].id, note="old")
    second = library.save(make_summary(source, start=2.0, end=8.0))
    clip = second.files[0].clips[0]
    assert clip.note != "old"
    assert clip.keep is True


def test_set_all_keep_and_record_exports(tmp_path: Path) -> None:
    source = tmp_path / "match.mp4"
    source.write_bytes(b"video")
    library = ClipLibrary(tmp_path / "library.json")
    summary = library.save(make_summary(source))
    clip_id = summary.files[0].clips[0].id

    assert library.set_all_keep(summary.scan_id, False) == 1
    loaded = library.load(summary.scan_id)
    assert loaded is not None
    assert loaded.files[0].clips[0].keep is False

    recorded = library.record_exports(
        summary.scan_id,
        [
            {
                "clip_id": clip_id,
                "path": str(tmp_path / "out.mp4"),
                "preset": "shorts",
                "at": "2026-11-28T12:00:00+00:00",
            }
        ],
    )
    assert recorded == 1
    loaded = library.load(summary.scan_id)
    assert loaded is not None
    assert loaded.files[0].clips[0].exports[0]["preset"] == "shorts"


def test_delete_and_prune(tmp_path: Path) -> None:
    source = tmp_path / "match.mp4"
    source.write_bytes(b"video")
    library = ClipLibrary(tmp_path / "library.json", max_scans=2)
    first = library.save(make_summary(source, start=1.0, end=2.0))
    second = library.save(make_summary(source, start=3.0, end=4.0))
    third = library.save(make_summary(source, start=5.0, end=6.0))
    assert len(library.scans()) == 2
    assert library.load(first.scan_id) is None
    assert library.load(third.scan_id) is not None
    assert library.delete(second.scan_id) is True
    assert library.delete(second.scan_id) is False
    assert len(library.scans()) == 1


def test_corrupt_library_is_backed_up(tmp_path: Path) -> None:
    path = tmp_path / "library.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(LibraryError):
        ClipLibrary(path)
    assert list(tmp_path.glob("library.json.corrupt-*"))


def test_library_file_has_no_footage_payload(tmp_path: Path) -> None:
    source = tmp_path / "match.mp4"
    source.write_bytes(b"video")
    library = ClipLibrary(tmp_path / "library.json")
    summary = library.save(make_summary(source))
    payload = json.loads((tmp_path / "library.json").read_text(encoding="utf-8"))
    assert payload["schema"] == 1
    assert payload["scans"][0]["scan_id"] == summary.scan_id
    assert "video" not in json.dumps(payload["scans"][0]["files"][0]["clips"])
