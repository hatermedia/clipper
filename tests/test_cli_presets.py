from __future__ import annotations

import json
from pathlib import Path

import pytest

from clipper import cli
from clipper.cli import _build_batch_parser
from clipper.config import ai_confidence_for_sensitivity
from clipper.models import AnalysisSummary, ClipWindow, FileAnalysis, MediaInfo
from clipper.presets import DEFAULT_TEMPLATE


@pytest.fixture()
def fake_pipeline(monkeypatch):
    """Replace FFmpeg probing and the analysis pass with cheap fakes."""

    captured: dict[str, object] = {}

    monkeypatch.setattr(cli, "find_ffmpeg", lambda: object())
    monkeypatch.setattr(cli, "ffmpeg_version", lambda bins=None: "fake-ffmpeg")
    monkeypatch.setattr(cli, "nvenc_available", lambda bins=None: True)
    monkeypatch.setattr(cli, "has_encoder", lambda name, bins=None: True)

    def fake_analyze(input_path, settings, **kwargs):
        captured["settings"] = settings
        captured["kwargs"] = kwargs
        return AnalysisSummary(
            files=[
                FileAnalysis(
                    path=str(input_path),
                    name="clip.mp4",
                    info=MediaInfo(path=str(input_path), duration=30.0),
                    clips=[
                        ClipWindow(start=1.0, end=5.0, peak=2.0, score=0.8, reason="test"),
                    ],
                    previews=[""],
                )
            ],
            input_path=str(input_path),
        )

    monkeypatch.setattr(cli, "analyze_target", fake_analyze)
    return captured


def _run(argv: list[str], tmp_path: Path, capsys):
    args = _build_batch_parser().parse_args([*argv, "--output", str(tmp_path / "out")])
    code = cli._run_batch(args)
    out, err = capsys.readouterr()
    return code, out, err


def test_cli_accepts_creator_preset_and_reframe() -> None:
    args = _build_batch_parser().parse_args(
        [
            "--input",
            "footage",
            "--export-preset",
            "shorts",
            "--reframe",
            "facecam",
            "--name-template",
            "{game}_{index:02d}",
        ]
    )
    assert args.export_preset == "shorts"
    assert args.reframe == "facecam"
    assert args.name_template == "{game}_{index:02d}"


def test_cli_format_alias_and_defaults() -> None:
    args = _build_batch_parser().parse_args(
        ["--input", "footage", "--format", "square"]
    )
    assert args.export_preset == "square"
    assert args.reframe == "auto"
    assert args.name_template == DEFAULT_TEMPLATE


def test_sensitivity_maps_to_ai_confidence_by_default(fake_pipeline, tmp_path, capsys):
    code, out, err = _run(["--input", "footage", "--dry-run", "--json"], tmp_path, capsys)

    assert code == 0
    settings = fake_pipeline["settings"]
    assert settings.ai_min_confidence == pytest.approx(ai_confidence_for_sensitivity(0.5))
    assert settings.ai_min_confidence == pytest.approx(0.55)
    assert err == ""
    assert json.loads(out)["tool"] == "clipper"


def test_sensitivity_follows_slider(fake_pipeline, tmp_path, capsys):
    _run(["--input", "footage", "--dry-run", "--json", "--sensitivity", "0.9"], tmp_path, capsys)

    settings = fake_pipeline["settings"]
    assert settings.sensitivity == pytest.approx(0.9)
    assert settings.ai_min_confidence == pytest.approx(ai_confidence_for_sensitivity(0.9))
    assert settings.ai_min_confidence < 0.55


def test_explicit_confidence_wins_even_when_equal_to_default(fake_pipeline, tmp_path, capsys):
    _run(
        [
            "--input",
            "footage",
            "--dry-run",
            "--json",
            "--sensitivity",
            "0.9",
            "--ai-min-confidence",
            "0.55",
        ],
        tmp_path,
        capsys,
    )

    assert fake_pipeline["settings"].ai_min_confidence == pytest.approx(0.55)


def test_explicit_confidence_override_is_preserved(fake_pipeline, tmp_path, capsys):
    _run(
        ["--input", "footage", "--dry-run", "--json", "--ai-min-confidence", "0.72"],
        tmp_path,
        capsys,
    )

    assert fake_pipeline["settings"].ai_min_confidence == pytest.approx(0.72)


def test_director_limits_reach_settings(fake_pipeline, tmp_path, capsys):
    _run(
        [
            "--input",
            "footage",
            "--dry-run",
            "--json",
            "--ai-max-candidates",
            "12",
            "--merge-gap",
            "2.5",
        ],
        tmp_path,
        capsys,
    )

    settings = fake_pipeline["settings"]
    assert settings.ai_max_candidates == 12
    assert settings.merge_gap == pytest.approx(2.5)


def test_legacy_padding_and_weights_stay_silent_by_default(fake_pipeline, tmp_path, capsys):
    _run(["--input", "footage", "--dry-run", "--json"], tmp_path, capsys)

    settings = fake_pipeline["settings"]
    assert settings.pre == pytest.approx(8.0)
    assert settings.post == pytest.approx(5.0)
    assert settings.audio_weight == pytest.approx(0.6)
    assert settings.visual_weight == pytest.approx(0.4)


def test_explicit_legacy_flags_warn_on_stderr_and_keep_json_clean(fake_pipeline, tmp_path, capsys):
    code, out, err = _run(
        [
            "--input",
            "footage",
            "--dry-run",
            "--json",
            "--pre",
            "3",
            "--post",
            "2",
            "--audio-weight",
            "0.8",
            "--visual-weight",
            "0.2",
        ],
        tmp_path,
        capsys,
    )

    assert code == 0
    assert json.loads(out)["dry_run"] is True
    assert "--pre is ignored" in err
    assert "--post is ignored" in err
    assert "--audio-weight is ignored" in err
    assert "--visual-weight is ignored" in err
    settings = fake_pipeline["settings"]
    # Compatibility syntax must not change the director's own settings.
    assert settings.pre == pytest.approx(8.0)
    assert settings.audio_weight == pytest.approx(0.6)


def test_json_stdout_is_one_object_with_fallback_warnings(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "find_ffmpeg", lambda: object())
    monkeypatch.setattr(cli, "ffmpeg_version", lambda bins=None: "fake-ffmpeg")
    monkeypatch.setattr(cli, "nvenc_available", lambda bins=None: False)

    def fake_analyze(input_path, settings, **kwargs):
        return AnalysisSummary(
            files=[
                FileAnalysis(
                    path=str(input_path),
                    name="a.mp4",
                    info=MediaInfo(path="a.mp4", duration=10.0),
                )
            ],
            input_path=str(input_path),
        )

    monkeypatch.setattr(cli, "analyze_target", fake_analyze)

    args = _build_batch_parser().parse_args(
        ["--input", "footage", "--dry-run", "--json", "--gpu", "--output", str(tmp_path / "out")]
    )
    code = cli._run_batch(args)
    out, err = capsys.readouterr()

    assert code == 0
    payload = json.loads(out)  # exactly one JSON document, nothing else
    assert payload["summary"]["files"][0]["name"] == "a.mp4"
    assert "NVENC is not usable" in err


def test_file_error_returns_nonzero_and_keeps_json_clean(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "find_ffmpeg", lambda: object())
    monkeypatch.setattr(cli, "ffmpeg_version", lambda bins=None: "fake-ffmpeg")
    monkeypatch.setattr(cli, "nvenc_available", lambda bins=None: True)

    def fake_analyze(input_path, settings, **kwargs):
        return AnalysisSummary(
            files=[
                FileAnalysis(
                    path=str(input_path),
                    name="broken.mp4",
                    info=MediaInfo(path="broken.mp4", duration=10.0),
                    error="AI director failed: model unavailable",
                )
            ],
            input_path=str(input_path),
        )

    monkeypatch.setattr(cli, "analyze_target", fake_analyze)

    args = _build_batch_parser().parse_args(
        ["--input", "footage", "--dry-run", "--json", "--output", str(tmp_path / "out")]
    )
    code = cli._run_batch(args)
    out, err = capsys.readouterr()

    assert code == 4
    payload = json.loads(out)
    assert payload["summary"]["files"][0]["error"].startswith("AI director failed")
    assert payload["summary"]["files"][0]["previews"] == []


def test_summary_skips_empty_preview_placeholder(fake_pipeline, tmp_path, capsys):
    code, out, err = _run(["--input", "footage", "--dry-run"], tmp_path, capsys)

    assert code == 0
    assert "preview:" not in out
    assert "No highlights" not in out


def test_no_highlights_does_not_recommend_pre_post(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "find_ffmpeg", lambda: object())
    monkeypatch.setattr(cli, "ffmpeg_version", lambda bins=None: "fake-ffmpeg")
    monkeypatch.setattr(cli, "nvenc_available", lambda bins=None: True)

    def fake_analyze(input_path, settings, **kwargs):
        return AnalysisSummary(
            files=[
                FileAnalysis(
                    path=str(input_path),
                    name="quiet.mp4",
                    info=MediaInfo(path="quiet.mp4", duration=10.0),
                )
            ],
            input_path=str(input_path),
        )

    monkeypatch.setattr(cli, "analyze_target", fake_analyze)

    code, out, err = _run(["--input", "footage", "--dry-run"], tmp_path, capsys)

    assert code == 0
    assert "No highlights detected" in out
    assert "--pre" not in out and "--post" not in out
