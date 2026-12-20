# Clipper for Python

Find highlights in local gameplay recordings with a vision model, review
the suggestions and export clips with FFmpeg. This package provides the
Python command line and local web UI. The optional `desktop` extra adds
the Qt app.

For the Windows installer or the separate Rust preview, see the
[edition comparison and downloads](https://hatermedia.github.io/clipper/#install).
Their versions and features can differ from this package.

## Get started

Use a fresh Python 3.10+ environment. Install `ffmpeg` and `ffprobe` on
your `PATH`. From the root of a checkout, run:

```console
python -m pip install .
clipper --version
clipper --help
clipper ui
```

For the desktop app on Windows, install with `python -m pip install ".[desktop]"`
and run `clipper-desktop`. You can download a managed runtime and vision
model in the app. Review [model sizes and licenses](https://github.com/hatermedia/clipper/blob/main/docs/AI_MODELS.md)
first. The package includes YAMNet audio tagging weights. FFmpeg, the
Whisper speech model and the vision runtime and weights are separate.

## Scan and export

The Python CLI defaults to `qwen2.5vl:7b` through Ollama. Set up that
model first or pass an installed Clipper model ID with `--ai-model`.
The web UI also accepts a compatible server. Detection requires vision
setup, including for a dry run.

```console
clipper --input ./recordings --dry-run
clipper --input ./recordings --output ./highlights --export-preset shorts
```

A dry run can write preview images. Exports use the first audio track
when present. Lossless cuts may include footage from an earlier keyframe.
Check both ends and listen for private speech before sharing.

## Privacy

Keep the web UI on loopback. Check the chosen server and
`CLIPPER_OLLAMA_URL` before scanning. A configured server can receive
frames, HUD crops, transcripts and audio samples. HTTP is unencrypted.
Treat logs, previews and saved reviews as private.

[Setup and troubleshooting](https://github.com/hatermedia/clipper/blob/main/docs/INSTALL_0.9.md) ·
[Workflow](https://github.com/hatermedia/clipper/blob/main/docs/WORKFLOW_0.9.md) ·
[Report a problem](https://github.com/hatermedia/clipper/issues)
