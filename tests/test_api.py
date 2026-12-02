from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from clipper import __version__
from clipper.config import ClipperError
from clipper.models import AnalysisSummary, FileAnalysis, MediaInfo
from clipper.pipeline import ExportCancelled, ExportResult
from clipper.web import app as web_app
from clipper.web.app import app

client = TestClient(app, base_url="http://127.0.0.1:8765")


def _wait_for(predicate, timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def _job(job_id: str) -> dict:
    response = client.get(f"/api/jobs/{job_id}")
    assert response.status_code == 200
    return response.json()


def _summary(files: list[FileAnalysis]) -> AnalysisSummary:
    return AnalysisSummary(files=files, input_path="x")


def _ok_file(path: Path) -> FileAnalysis:
    return FileAnalysis(
        path=str(path), name=path.name, info=MediaInfo(path=str(path), duration=1.0)
    )


def _bad_file(path: Path, message: str = "boom") -> FileAnalysis:
    return FileAnalysis(
        path=str(path),
        name=path.name,
        info=MediaInfo(path=str(path), duration=0.0),
        error=message,
    )


def _link_or_skip(link: Path, target: Path, *, is_dir: bool = False) -> None:
    """Create a link, or skip when the OS/account refuses it.

    Windows without Developer Mode refuses symlinks for standard users, but
    directory junctions need no privilege, so the recursive-folder case is
    still covered there.
    """

    try:
        link.symlink_to(target, target_is_directory=is_dir)
        return
    except (OSError, NotImplementedError) as exc:
        reason = str(exc)
    if is_dir and os.name == "nt":
        import subprocess

        created = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
        )
        if created.returncode == 0:
            return
    pytest.skip(f"links unavailable here: {reason}")



def test_health() -> None:
    response = client.get("/api/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["version"] == __version__
    assert "ok" in payload


def test_index_serves_ui() -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert "CLIPPER" in response.text


def test_browse_roots() -> None:
    response = client.get("/api/browse")
    assert response.status_code == 200
    payload = response.json()
    assert isinstance(payload["roots"], list)
    assert payload["roots"]


def test_scan_folder(tmp_path: Path) -> None:
    (tmp_path / "a.mp4").write_bytes(b"not a real video")
    (tmp_path / "ignore.txt").write_text("nope")
    response = client.post("/api/scan", json={"input": str(tmp_path)})
    assert response.status_code == 200
    payload = response.json()
    assert payload["count"] == 1
    assert payload["files"][0]["name"] == "a.mp4"


def test_analyze_empty_folder_is_rejected(tmp_path: Path) -> None:
    response = client.post(
        "/api/analyze",
        json={"input": str(tmp_path), "recursive": False, "sensitivity": 0.5},
    )
    assert response.status_code == 400


def test_thumbnail_missing_file_is_404() -> None:
    response = client.get("/api/thumb", params={"file": "C:/nope/missing.mp4", "t": 1.0})
    assert response.status_code == 404


def test_export_unknown_analysis_is_404() -> None:
    response = client.post(
        "/api/export",
        json={"analysis_id": "does-not-exist", "output": "trimmed"},
    )
    assert response.status_code == 404


def test_foreign_host_header_is_refused() -> None:
    # DNS rebinding: a hostile domain pointed at 127.0.0.1 keeps its own Host.
    response = client.get("/api/browse", headers={"Host": "evil.example:8765"})
    assert response.status_code == 421
    assert client.get("/", headers={"Host": "attacker.test"}).status_code == 421


def test_localhost_hosts_are_allowed() -> None:
    for host in ("localhost:8765", "127.0.0.1", "[::1]:8765"):
        assert client.get("/api/health", headers={"Host": host}).status_code == 200


def test_extra_allowed_host_from_env(monkeypatch) -> None:
    monkeypatch.setenv("CLIPPER_ALLOWED_HOSTS", "nas.lan, clipper.home")
    assert client.get("/api/health", headers={"Host": "nas.lan:8765"}).status_code == 200


def test_cross_site_and_foreign_origin_api_calls_are_refused(tmp_path: Path) -> None:
    blocked = client.post(
        "/api/scan",
        json={"input": str(tmp_path)},
        headers={"Origin": "https://evil.example"},
    )
    assert blocked.status_code == 403
    sneaky = client.get(
        "/api/thumb",
        params={"file": "C:/x.mp4", "t": 0},
        headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert sneaky.status_code == 403
    same = client.post(
        "/api/scan",
        json={"input": str(tmp_path)},
        headers={"Origin": "http://127.0.0.1:8765", "Sec-Fetch-Site": "same-origin"},
    )
    assert same.status_code == 200


def test_security_headers_and_no_path_leak() -> None:
    response = client.get("/api/health")
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"
    payload = response.json()
    assert "cwd" not in payload and "ffmpeg_path" not in payload


def test_index_loads_no_third_party_assets() -> None:
    html = client.get("/").text
    assert "cdn.tailwindcss.com" not in html
    assert "cdn.jsdelivr.net" not in html
    assert "/static/vendor/alpine.min.js" in html
    assert client.get("/static/vendor/alpine.min.js").status_code == 200
    assert client.get("/static/vendor/tailwind.css").status_code == 200


def test_roots_confine_every_path_endpoint(tmp_path: Path, monkeypatch) -> None:
    allowed = tmp_path / "footage"
    allowed.mkdir()
    (allowed / "a.mp4").write_bytes(b"x")
    outside = tmp_path / "private"
    outside.mkdir()
    (outside / "b.mp4").write_bytes(b"x")
    monkeypatch.setenv("CLIPPER_ROOTS", str(allowed))

    roots = client.get("/api/browse").json()["roots"]
    assert roots == [str(allowed.resolve())]
    assert client.get("/api/browse", params={"path": str(allowed)}).status_code == 200
    assert client.get("/api/browse", params={"path": str(outside)}).status_code == 403
    assert client.post("/api/scan", json={"input": str(allowed)}).status_code == 200
    assert client.post("/api/scan", json={"input": str(outside)}).status_code == 403
    assert client.post("/api/analyze", json={"input": str(outside)}).status_code == 403
    thumb = client.get("/api/thumb", params={"file": str(outside / "b.mp4"), "t": 0})
    assert thumb.status_code == 403


def test_analyze_request_uses_the_ai_director() -> None:
    from clipper.web.app import AnalyzeRequest

    settings = AnalyzeRequest(input="x").settings()
    assert settings.ai is True and settings.ai_mode == "director"
    server = AnalyzeRequest(
        input="x", ai_model="llava", ai_server_url="http://127.0.0.1:1234/v1/"
    ).settings()
    assert server.ai_model == "server:llava"
    assert server.ai_server_url == "http://127.0.0.1:1234"


def test_analyze_rejects_bad_server_url(tmp_path: Path) -> None:
    (tmp_path / "a.mp4").write_bytes(b"x")
    response = client.post(
        "/api/analyze",
        json={"input": str(tmp_path), "ai_server_url": "file:///C:/Windows/win.ini"},
    )
    assert response.status_code == 400


def test_export_rejects_unknown_x264_preset() -> None:
    from clipper.web.app import manager
    from clipper.models import AnalysisSummary

    analysis_id = manager.store_analysis(AnalysisSummary(files=[], input_path="x"))
    response = client.post(
        "/api/export",
        json={"analysis_id": analysis_id, "output": "trimmed", "preset": "-y"},
    )
    assert response.status_code == 400


def test_scan_omits_links_that_escape_roots(tmp_path: Path, monkeypatch) -> None:
    """Omit semantics: outside link targets never appear, with no path leak."""

    root = tmp_path / "root"
    root.mkdir()
    (root / "ok.mp4").write_bytes(b"x")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.mp4").write_bytes(b"secret")
    _link_or_skip(root / "leak.mp4", outside / "secret.mp4")
    monkeypatch.setenv("CLIPPER_ROOTS", str(root))

    payload = client.post("/api/scan", json={"input": str(root)}).json()
    names = [item["name"] for item in payload["files"]]
    assert names == ["ok.mp4"]
    assert payload["count"] == 1
    assert payload["omitted"] == 1
    assert "secret" not in str(payload)


def test_scan_recursive_omits_escaping_subfolder_link(tmp_path: Path, monkeypatch) -> None:
    """A directory link out of the roots can never disclose what it points at.

    Traversal differs by host: ``Path.rglob`` does not follow directory
    symlinks (3.10-3.13 on Linux), so the escaping folder contributes no
    candidate and ``omitted`` is 0, while Windows junctions and opt-in
    traversal do enumerate its files and the gate rejects them (``omitted``
    is 1). Both outcomes are safe, so assert the invariant -- the approved
    input stays, nothing outside the roots is listed or named, and the counter
    matches what the host actually enumerated -- instead of pinning
    ``omitted`` to one traversal policy.
    """

    root = tmp_path / "root"
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "ok.mp4").write_bytes(b"x")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "hidden.mp4").write_bytes(b"x")
    link = root / "escape"
    _link_or_skip(link, outside, is_dir=True)
    monkeypatch.setenv("CLIPPER_ROOTS", str(root))

    payload = client.post(
        "/api/scan", json={"input": str(root), "recursive": True}
    ).json()
    names = sorted(item["name"] for item in payload["files"])
    assert names == ["ok.mp4"]
    # 0 means the host never descended the link; 1 means it did and the
    # confinement gate dropped the escaping file. Any other value is drift.
    assert payload["omitted"] in {0, 1}
    assert "hidden" not in str(payload)
    assert str(outside) not in str(payload)
    confined_root = root.resolve()
    for item in payload["files"]:
        assert Path(item["path"]).resolve().is_relative_to(confined_root)

    # The link itself is a canonical path outside the roots and is refused.
    refused = client.post("/api/scan", json={"input": str(link)})
    assert refused.status_code == 403
    assert "hidden" not in refused.text
    assert str(outside) not in refused.text


@pytest.mark.parametrize("descends", [False, True], ids=["not-traversed", "traversed"])
def test_scan_confinement_holds_for_either_traversal_policy(
    tmp_path: Path, monkeypatch, descends: bool
) -> None:
    """Stub both host behaviors so both branches run on every platform.

    ``descends=False`` mirrors Linux ``Path.rglob`` (directory symlinks are not
    followed), ``descends=True`` mirrors Windows junctions and opt-in
    traversal. The API must expose the approved file either way and never name
    or list the outside file; only the omitted counter follows the policy.
    """

    root = tmp_path / "root"
    root.mkdir()
    good = root / "ok.mp4"
    good.write_bytes(b"x")
    outside = tmp_path / "outside"
    outside.mkdir()
    hidden = outside / "hidden.mp4"
    hidden.write_bytes(b"secret")
    monkeypatch.setenv("CLIPPER_ROOTS", str(root))
    candidates = [good, hidden] if descends else [good]
    monkeypatch.setattr(
        web_app, "scan_inputs", lambda target, recursive=False: list(candidates)
    )

    payload = client.post(
        "/api/scan", json={"input": str(root), "recursive": True}
    ).json()
    assert [item["name"] for item in payload["files"]] == ["ok.mp4"]
    assert payload["omitted"] == (1 if descends else 0)
    assert "hidden" not in str(payload)
    assert "secret" not in str(payload)
    assert str(outside) not in str(payload)


def test_analyze_rejects_when_every_discovered_target_escapes(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.mp4").write_bytes(b"x")
    _link_or_skip(root / "leak.mp4", outside / "secret.mp4")
    monkeypatch.setenv("CLIPPER_ROOTS", str(root))

    response = client.post("/api/analyze", json={"input": str(root)})
    assert response.status_code == 403
    assert "secret" not in response.text


def test_scan_and_analyze_filter_stubbed_escaping_enumeration(
    tmp_path: Path, monkeypatch
) -> None:
    """Controlled stub for hosts where file symlinks are not permitted.

    This exercises the same code path as an escaped link: the enumeration
    returns a path outside CLIPPER_ROOTS, and both scan and analyze must omit
    it without exposing its location.
    """

    root = tmp_path / "root"
    root.mkdir()
    good = root / "ok.mp4"
    good.write_bytes(b"x")
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "secret.mp4"
    secret.write_bytes(b"secret")
    monkeypatch.setenv("CLIPPER_ROOTS", str(root))
    monkeypatch.setattr(
        web_app, "scan_inputs", lambda target, recursive=False: [good, secret]
    )

    payload = client.post("/api/scan", json={"input": str(root)}).json()
    assert [item["name"] for item in payload["files"]] == ["ok.mp4"]
    assert payload["omitted"] == 1
    assert "secret" not in str(payload)

    seen: dict = {}

    def fake_analyze(input_path, settings, **kwargs):
        seen["accepted"] = kwargs["validate_input"](good)
        with pytest.raises(ClipperError):
            kwargs["validate_input"](secret)
        return AnalysisSummary(files=[_ok_file(good)], input_path=str(root))

    monkeypatch.setattr(web_app, "analyze_target", fake_analyze)
    accepted = client.post("/api/analyze", json={"input": str(root)})
    assert accepted.status_code == 200
    job = _wait_for_status(accepted.json()["job_id"], {"done", "error"})
    assert job["status"] == "done"
    assert seen["accepted"] == good.resolve()
    assert "secret" not in str(job)

    # When every enumerated target escapes, the job is never authorized (403).
    monkeypatch.setattr(
        web_app, "scan_inputs", lambda target, recursive=False: [secret]
    )
    refused = client.post("/api/analyze", json={"input": str(root)})
    assert refused.status_code == 403
    assert "secret" not in refused.text


def test_worker_revalidates_and_never_leaks_rejected_target(
    tmp_path: Path, monkeypatch
) -> None:
    """The per-file gate canonicalizes, and filtered results expose no path."""

    root = tmp_path / "root"
    root.mkdir()
    good = root / "good.mp4"
    good.write_bytes(b"x")
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "very-secret.mp4"
    secret.write_bytes(b"x")
    monkeypatch.setenv("CLIPPER_ROOTS", str(root))

    def fake_analyze(input_path, settings, **kwargs):
        validator = kwargs["validate_input"]
        checked = []
        rejected = None
        for path in (good, secret):
            try:
                checked.append(validator(Path(path)))
            except ClipperError as exc:
                rejected = str(exc)
        # A rejected path must never be echoed back with its location.
        assert checked == [good.resolve()]
        assert rejected is not None and "very-secret" not in rejected
        # Simulate the pipeline dropping a swapped entry mid-batch.
        return AnalysisSummary(
            files=[_ok_file(good), _bad_file(secret, rejected)], input_path="x"
        )

    monkeypatch.setattr(web_app, "analyze_target", fake_analyze)
    response = client.post("/api/analyze", json={"input": str(root)})
    assert response.status_code == 200
    job = _wait_for_status(response.json()["job_id"], {"done", "error"})
    result = job["result"]["summary"]
    paths = " ".join(item["path"] for item in result["files"])
    assert "very-secret" not in paths
    assert "very-secret" not in (job.get("error") or "")
    assert [item["name"] for item in result["files"]] == ["good.mp4"]
    assert job["status"] == "done"


def _wait_for_status(job_id: str, statuses: set[str]) -> dict:
    deadline = time.time() + 5.0
    while time.time() < deadline:
        payload = _job(job_id)
        if payload["status"] in statuses:
            return payload
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} stayed {_job(job_id)['status']}")


def test_analysis_worker_rejects_a_swapped_root_in_background(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    monkeypatch.setenv("CLIPPER_ROOTS", str(root))
    called: list[int] = []
    monkeypatch.setattr(web_app, "analyze_target", lambda *a, **k: called.append(1))

    job = web_app.manager.create("analyze")
    request = web_app.AnalyzeRequest(input=str(tmp_path / "outside"))
    web_app._run_analysis_job(job, request)
    assert job.status == "error"
    assert "outside" in (job.error or "").lower()
    assert str(tmp_path) not in (job.error or "")
    assert called == []
    assert not web_app.ANALYSIS_LOCK.locked()


def test_analysis_jobs_are_serialized_and_queued_job_is_cancellable(
    tmp_path: Path, monkeypatch
) -> None:
    """Different model URLs sharing a model ID must never run concurrently."""

    root = tmp_path / "root"
    root.mkdir()
    (root / "a.mp4").write_bytes(b"x")
    monkeypatch.delenv("CLIPPER_ROOTS", raising=False)

    entered = threading.Event()
    release_first = threading.Event()
    running: list[int] = []
    overlap = {"max": 0}
    seen_servers: list[str] = []
    guard = threading.Lock()

    def fake_analyze(input_path, settings, **kwargs):
        with guard:
            running.append(1)
            overlap["max"] = max(overlap["max"], len(running))
            seen_servers.append(settings.ai_server_url)
        if len(seen_servers) == 1:
            entered.set()
            release_first.wait(5)
        with guard:
            running.pop()
        summary = AnalysisSummary(files=[_ok_file(root / "a.mp4")], input_path=str(root))
        return summary

    monkeypatch.setattr(web_app, "analyze_target", fake_analyze)

    first = client.post(
        "/api/analyze",
        json={"input": str(root), "ai_model": "llava", "ai_server_url": "http://127.0.0.1:1"},
    )
    assert first.status_code == 200
    assert entered.wait(5)
    second = client.post(
        "/api/analyze",
        json={"input": str(root), "ai_model": "llava", "ai_server_url": "http://127.0.0.1:2"},
    )
    assert second.status_code == 200
    second_id = second.json()["job_id"]

    # The worker sets a meaningful message while it waits for the lock.
    assert _wait_for(lambda: "wait" in _job(second_id)["message"].lower())
    assert _job(second_id)["status"] == "queued"
    # A queued job can be cancelled without waiting for the running analysis.
    assert client.post(f"/api/jobs/{second_id}/cancel").status_code == 200
    assert _wait_for(lambda: _job(second_id)["status"] == "cancelled")
    release_first.set()

    assert _wait_for(lambda: _job(second_id)["status"] == "cancelled")
    first_id = first.json()["job_id"]
    assert _wait_for(lambda: _job(first_id)["status"] == "done")
    assert overlap["max"] == 1
    assert seen_servers == ["http://127.0.0.1:1"]


def test_second_analysis_waits_then_uses_its_own_server(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.mp4").write_bytes(b"x")
    monkeypatch.delenv("CLIPPER_ROOTS", raising=False)

    release = threading.Event()
    order: list[str] = []
    guard = threading.Lock()

    def fake_analyze(input_path, settings, **kwargs):
        with guard:
            order.append(settings.ai_server_url)
            position = len(order)
        if position == 1:
            release.wait(5)
        return AnalysisSummary(files=[_ok_file(root / "a.mp4")], input_path=str(root))

    monkeypatch.setattr(web_app, "analyze_target", fake_analyze)

    first = client.post(
        "/api/analyze",
        json={"input": str(root), "ai_model": "m", "ai_server_url": "http://127.0.0.1:11"},
    ).json()["job_id"]
    assert _wait_for(lambda: order == ["http://127.0.0.1:11"])
    second = client.post(
        "/api/analyze",
        json={"input": str(root), "ai_model": "m", "ai_server_url": "http://127.0.0.1:22"},
    ).json()["job_id"]
    assert _wait_for(lambda: "wait" in _job(second)["message"].lower())
    release.set()
    assert _wait_for(lambda: _job(first)["status"] == "done")
    assert _wait_for(lambda: _job(second)["status"] == "done")
    assert order == ["http://127.0.0.1:11", "http://127.0.0.1:22"]


def test_analysis_lock_released_when_analysis_raises(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.mp4").write_bytes(b"x")
    monkeypatch.delenv("CLIPPER_ROOTS", raising=False)

    calls: list[int] = []

    def fake_analyze(input_path, settings, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("model exploded")
        return AnalysisSummary(files=[_ok_file(root / "a.mp4")], input_path=str(root))

    monkeypatch.setattr(web_app, "analyze_target", fake_analyze)

    first = client.post("/api/analyze", json={"input": str(root)}).json()["job_id"]
    job = _wait_for_status(first, {"done", "error"})
    assert job["status"] == "error"

    second = client.post("/api/analyze", json={"input": str(root)}).json()["job_id"]
    assert _wait_for_status(second, {"done", "error"})["status"] == "done"


def test_all_file_errors_make_the_job_error(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "root"
    root.mkdir()
    a = root / "a.mp4"
    b = root / "b.mp4"
    a.write_bytes(b"x")
    b.write_bytes(b"x")
    monkeypatch.delenv("CLIPPER_ROOTS", raising=False)

    def fake_analyze(input_path, settings, **kwargs):
        return AnalysisSummary(
            files=[_bad_file(a, "bad"), _bad_file(b, "worse")], input_path=str(root)
        )

    monkeypatch.setattr(web_app, "analyze_target", fake_analyze)
    job_id = client.post("/api/analyze", json={"input": str(root)}).json()["job_id"]
    job = _wait_for_status(job_id, {"done", "error"})
    assert job["status"] == "error"
    assert job["error"]
    assert job["result"]["summary"]["summary"]["files"] == 2


def test_partial_file_errors_stay_visible_and_done(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "root"
    root.mkdir()
    good = root / "good.mp4"
    bad = root / "bad.mp4"
    good.write_bytes(b"x")
    bad.write_bytes(b"x")
    monkeypatch.delenv("CLIPPER_ROOTS", raising=False)

    def fake_analyze(input_path, settings, **kwargs):
        return AnalysisSummary(
            files=[_ok_file(good), _bad_file(bad, "broken")], input_path=str(root)
        )

    monkeypatch.setattr(web_app, "analyze_target", fake_analyze)
    job_id = client.post("/api/analyze", json={"input": str(root)}).json()["job_id"]
    job = _wait_for_status(job_id, {"done", "error"})
    assert job["status"] == "done"
    assert "1 failed" in job["message"]
    files = job["result"]["summary"]["files"]
    assert any(item["error"] == "broken" for item in files)
    assert any(not item["error"] for item in files)
    assert job["result"]["analysis_id"]


def test_genuine_no_highlights_is_a_steady_done(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "root"
    root.mkdir()
    video = root / "quiet.mp4"
    video.write_bytes(b"x")
    monkeypatch.delenv("CLIPPER_ROOTS", raising=False)

    monkeypatch.setattr(
        web_app,
        "analyze_target",
        lambda *a, **k: AnalysisSummary(files=[_ok_file(video)], input_path=str(root)),
    )
    job_id = client.post("/api/analyze", json={"input": str(root)}).json()["job_id"]
    job = _wait_for_status(job_id, {"done", "error"})
    assert job["status"] == "done"
    assert job["result"]["summary"]["summary"]["clips"] == 0


def test_export_passes_cancel_callback_and_keeps_partial_outputs(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    video = root / "a.mp4"
    video.write_bytes(b"x")
    out = root / "out"
    out.mkdir()
    monkeypatch.delenv("CLIPPER_ROOTS", raising=False)

    seen: dict = {}
    done = out / "clip.mp4"

    def fake_export(summary, output_dir, **kwargs):
        seen["cancel"] = kwargs.get("cancel")
        assert callable(seen["cancel"])
        done.write_bytes(b"x")
        result = ExportResult(outputs=[done], clips_total=2, cancelled=True)
        raise ExportCancelled("cancelled", result)

    monkeypatch.setattr(web_app, "export_analysis", fake_export)
    analysis_id = web_app.manager.store_analysis(_summary([_ok_file(video)]))
    job_id = client.post(
        "/api/export", json={"analysis_id": analysis_id, "output": str(out)}
    ).json()["job_id"]
    job = _wait_for_status(job_id, {"done", "error", "cancelled"})
    assert job["status"] == "cancelled"
    assert job["result"]["export"]["outputs"] == [str(done)]
    assert job["result"]["export"]["cancelled"] is True
    assert job["result"]["output"] == str(out.resolve())
    assert "1 clip" in job["message"]


def test_export_all_failures_make_the_job_error(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    video = root / "a.mp4"
    video.write_bytes(b"x")
    out = root / "out"
    out.mkdir()
    monkeypatch.delenv("CLIPPER_ROOTS", raising=False)

    monkeypatch.setattr(
        web_app,
        "export_analysis",
        lambda *a, **k: ExportResult(
            errors=["a clip 1: boom"], clips_total=1, cancelled=False
        ),
    )
    analysis_id = web_app.manager.store_analysis(_summary([_ok_file(video)]))
    job_id = client.post(
        "/api/export", json={"analysis_id": analysis_id, "output": str(out)}
    ).json()["job_id"]
    job = _wait_for_status(job_id, {"done", "error"})
    assert job["status"] == "error"
    assert job["error"] == "a clip 1: boom"


def test_export_keeps_valid_results_when_some_clips_fail(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    video = root / "a.mp4"
    video.write_bytes(b"x")
    out = root / "out"
    out.mkdir()
    monkeypatch.delenv("CLIPPER_ROOTS", raising=False)
    done = out / "clip.mp4"
    done.write_bytes(b"x")

    monkeypatch.setattr(
        web_app,
        "export_analysis",
        lambda *a, **k: ExportResult(
            outputs=[done], errors=["a clip 2: boom"], clips_total=2
        ),
    )
    analysis_id = web_app.manager.store_analysis(_summary([_ok_file(video)]))
    job_id = client.post(
        "/api/export", json={"analysis_id": analysis_id, "output": str(out)}
    ).json()["job_id"]
    job = _wait_for_status(job_id, {"done", "error"})
    assert job["status"] == "done"
    assert job["result"]["export"]["outputs"] == [str(done)]
    assert "1 failed" in job["message"]


def test_export_drops_sources_outside_roots_before_use(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    inside = root / "in.mp4"
    inside.write_bytes(b"x")
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "secret.mp4"
    secret.write_bytes(b"x")
    out = root / "out"
    out.mkdir()
    monkeypatch.setenv("CLIPPER_ROOTS", str(root))

    captured: dict = {}

    def fake_export(summary, output_dir, **kwargs):
        captured["sources"] = [item.path for item in summary.files]
        return ExportResult(clips_total=0)

    monkeypatch.setattr(web_app, "export_analysis", fake_export)
    analysis_id = web_app.manager.store_analysis(
        _summary([_ok_file(inside), _ok_file(secret)])
    )
    job_id = client.post(
        "/api/export", json={"analysis_id": analysis_id, "output": str(out)}
    ).json()["job_id"]
    job = _wait_for_status(job_id, {"done", "error"})
    assert job["status"] == "done"
    assert captured["sources"] == [str(inside.resolve())]
    assert "omitted" in job["message"]


def test_export_rechecks_destination_when_roots_reject_it(
    tmp_path: Path, monkeypatch
) -> None:
    """An authorized request is still refused when roots later exclude it."""

    root = tmp_path / "root"
    root.mkdir()
    video = root / "a.mp4"
    video.write_bytes(b"x")
    out = tmp_path / "outside-out"
    out.mkdir()
    monkeypatch.delenv("CLIPPER_ROOTS", raising=False)
    called: list[int] = []
    in_worker = threading.Event()
    proceed = threading.Event()

    def fake_export(*a, **k):
        called.append(1)
        return ExportResult()

    monkeypatch.setattr(web_app, "export_analysis", fake_export)
    analysis_id = web_app.manager.store_analysis(_summary([_ok_file(video)]))
    real_run = web_app._run_export_job

    def slow_run(job, request, summary):
        in_worker.set()
        proceed.wait(5)
        real_run(job, request, summary)

    monkeypatch.setattr(web_app, "_run_export_job", slow_run)
    job_id = client.post(
        "/api/export", json={"analysis_id": analysis_id, "output": str(out)}
    ).json()["job_id"]
    assert in_worker.wait(5)
    monkeypatch.setenv("CLIPPER_ROOTS", str(root))
    proceed.set()
    job = _wait_for_status(job_id, {"done", "error"})
    assert job["status"] == "error"
    assert "outside" in (job["error"] or "").lower()
    assert called == []


def test_export_worker_rechecks_destination_after_roots_change(
    tmp_path: Path, monkeypatch
) -> None:
    """The same re-check runs when the worker (not the request) sees the path.

    Block the worker until CLIPPER_ROOTS is set; it must refuse the now-outside
    destination rather than write there.
    """

    root = tmp_path / "root"
    root.mkdir()
    video = root / "a.mp4"
    video.write_bytes(b"x")
    out = tmp_path / "outside-out"
    out.mkdir()
    monkeypatch.delenv("CLIPPER_ROOTS", raising=False)
    called: list[int] = []
    in_worker = threading.Event()
    proceed = threading.Event()

    def fake_export(*a, **k):
        called.append(1)
        return ExportResult()

    monkeypatch.setattr(web_app, "export_analysis", fake_export)
    analysis_id = web_app.manager.store_analysis(_summary([_ok_file(video)]))
    real_run = web_app._run_export_job

    def slow_run(job, request, summary):
        in_worker.set()
        proceed.wait(5)
        real_run(job, request, summary)

    monkeypatch.setattr(web_app, "_run_export_job", slow_run)
    job_id = client.post(
        "/api/export", json={"analysis_id": analysis_id, "output": str(out)}
    ).json()["job_id"]
    assert in_worker.wait(5)
    monkeypatch.setenv("CLIPPER_ROOTS", str(root))
    proceed.set()
    job = _wait_for_status(job_id, {"done", "error"})
    assert job["status"] == "error"
    assert "outside" in (job["error"] or "").lower()
    assert called == []


def test_export_default_output_uses_configured_dir(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    video = root / "a.mp4"
    video.write_bytes(b"x")
    out = root / "out"
    out.mkdir()
    monkeypatch.setenv("CLIPPER_ROOTS", str(root))
    monkeypatch.setenv("CLIPPER_OUTPUT_DIR", str(out))

    captured: dict = {}

    def fake_export(summary, output_dir, **kwargs):
        captured["output"] = output_dir
        return ExportResult(clips_total=0)

    monkeypatch.setattr(web_app, "export_analysis", fake_export)
    analysis_id = web_app.manager.store_analysis(_summary([_ok_file(video)]))
    job_id = client.post("/api/export", json={"analysis_id": analysis_id}).json()["job_id"]
    job = _wait_for_status(job_id, {"done", "error"})
    assert job["status"] == "done"
    assert Path(captured["output"]) == out.resolve()
    assert job["result"]["output"] == str(out.resolve())

    health = client.get("/api/health").json()
    assert health["output_dir"] == str(out.resolve())
    scan = client.post("/api/scan", json={"input": str(root)}).json()
    assert scan["output_dir"] == str(out.resolve())


def test_health_hides_incompatible_output_dir(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setenv("CLIPPER_ROOTS", str(root))
    monkeypatch.setenv("CLIPPER_OUTPUT_DIR", str(outside))

    health = client.get("/api/health").json()
    assert "output_dir" not in health

    analysis_id = web_app.manager.store_analysis(AnalysisSummary(files=[], input_path="x"))
    response = client.post("/api/export", json={"analysis_id": analysis_id})
    assert response.status_code == 400


def test_no_configured_output_dir_keeps_local_default(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("CLIPPER_ROOTS", raising=False)
    monkeypatch.delenv("CLIPPER_OUTPUT_DIR", raising=False)
    assert "output_dir" not in client.get("/api/health").json()

    video = tmp_path / "a.mp4"
    video.write_bytes(b"x")
    captured: dict = {}

    def fake_export(summary, output_dir, **kwargs):
        captured["output"] = output_dir
        return ExportResult(clips_total=0)

    monkeypatch.setattr(web_app, "export_analysis", fake_export)
    analysis_id = web_app.manager.store_analysis(_summary([_ok_file(video)]))
    job_id = client.post("/api/export", json={"analysis_id": analysis_id}).json()["job_id"]
    _wait_for_status(job_id, {"done", "error"})
    assert Path(captured["output"]) == Path("trimmed").resolve()


def test_dockerfile_sets_a_writable_output_default() -> None:
    text = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text(
        encoding="utf-8"
    )
    assert "CLIPPER_ROOTS=" in text and "/out" in text
    assert "CLIPPER_OUTPUT_DIR=" in text and "/out" in text
    # Comments must not sit inside a continued ENV value; Docker would include
    # them in the value instead of treating them as comments.
    assert "\\\n    #" not in text


def test_index_uses_server_output_default_without_overriding_typing() -> None:
    html = client.get("/").text
    assert "outputDirty" in html
    assert "health?.output_dir" in html
    assert "output_dir" in html
