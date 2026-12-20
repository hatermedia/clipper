Clipper __VERSION__ | Windows x64 portable preview
====================================================

This is an unsigned early release of the Rust desktop app and CLI.
For the signed update channel, use the separate 0.9 edition:
https://github.com/hatermedia/clipper/releases/tag/v0.9.13

1. Extract the whole ZIP to a new folder. Leave your 0.9 installation alone.
2. Run clipper-desktop.exe. Open Help (F1) for controls and profile location.
3. If prompted, choose Set up FFmpeg (about 119 MB). You can also use a
   trusted FFmpeg and ffprobe pair on PATH or in CLIPPER_FFMPEG_DIR.
4. Open a recording, choose Quick scan, then review the suggestions.
   Up/Down selects a clip, Space plays it, K toggles Keep, and T trims it.
   Ctrl+E opens export settings. Check the folder, clip count and audio.
   All tracks may include chat or your microphone. Muting playback affects
   only the preview. Check any separate subtitle file before sharing it.
5. Choose H.264 or HEVC for precise timing. Lossless cut uses stream copy
   and can include footage from an earlier keyframe. Review both ends.
   When sound starts before the picture, precise cuts show black until
   the first frame. Include at least one video frame in the selection.

Hardware > Test hardware checks the available encoders. AMD AMF, NVIDIA
NVENC and Intel Quick Sync are checked separately for H.264 and HEVC.
Encoding can fall back to CPU. For local AI on Radeon, choose Vulkan
and use a current driver. Radeon hardware has not been tested by the author.

No model is required for Quick scan. Review the license and download size
before setting up AI director, speech or reaction checks. A Windows runtime
used by an optional component may require the Microsoft Visual C++ x64
Redistributable: https://aka.ms/vc14/vc_redist.x64.exe

Managed analysis runs locally. Setup contacts the component distributors.
Local server mode sends sampled frames and focus text to your chosen
loopback server. That software may forward data. Check its configuration.

Portable refers to the executables. Preferences, scans, queue and downloads
are saved under %LOCALAPPDATA%\Clipper\Native unless CLIPPER_NATIVE_HOME
specifies another absolute path. That profile may contain private paths,
notes and transcripts. Back it up before trying another preview. An existing
0.9 installation can supply compatible tools and models read-only. Import
copies 0.9 reviews; the two editions do not synchronize changes.

From PowerShell in the extracted folder:
  .\clipper.exe --help
  .\clipper.exe models
  .\clipper.exe doctor
  .\clipper.exe scan "D:\Recordings\round.mkv"

Documentation and reports:
  https://github.com/hatermedia/clipper/tree/native-__VERSION__/native
  https://github.com/hatermedia/clipper/issues
Remove identifying paths, transcripts and personal footage from reports.
