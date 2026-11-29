# Agent rules for this repository

## Do not run the release build during normal development

The full packaging build (`.\packaging\build_installer.ps1`, which invokes
`packaging\build_desktop.ps1`, PyInstaller, model staging, payload sanitizing,
and NSIS) is a release-only step. It takes a long time, stages roughly a
gigabyte of artifacts, and requires a git-clean tree, a prepared toolchain
(pinned FFmpeg, NSIS, Python venv), and post-build validation before anything
it produces may be distributed.

During normal local development and bug fixes, verify changes with:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m clipper.desktop            # app launch check
.\.venv\Scripts\python.exe -m clipper.desktop --smoke-test
```

Run `.\packaging\build_installer.ps1` only when explicitly asked to create a
release build. If a task seems to need the packaged app to reproduce, ask
first instead of building.
