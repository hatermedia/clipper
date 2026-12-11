"""Synthetic, offline contracts for the one-command local release driver.

Everything here is built in memory: fake `gh` JSON, fake workflow runs and
artifacts, a fake signer that writes the local outbox, and a fake clock. No test
contacts GitHub, dispatches a workflow, reads a real key, runs the bridge, or
executes downloaded content. The signing config's credential path is never
opened; the fake config only declares it.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
START = ROOT / ".github" / "release" / "start_release.py"
SIGNER_DIR = ROOT / ".github" / "release" / "offline-signer"
if str(SIGNER_DIR) not in sys.path:
    sys.path.insert(0, str(SIGNER_DIR))

import signer_contract as broker_contract  # noqa: E402

_spec = importlib.util.spec_from_file_location("clipper_start_release", START)
assert _spec is not None and _spec.loader is not None
driver = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = driver
_spec.loader.exec_module(driver)

REPO = "hatermedia/clipper"
COMMIT = "a" * 40
OTHER_COMMIT = "d" * 40
VERSION = "9.9.9"
KEY = "b" * 64
NONCE = "0123456789abcdef0123456789abcdef"
PRODUCER = ".github/workflows/release-future.yml"
RESPONSE = ".github/workflows/release-sign-response.yml"
SUMS_NAME = f"SHA256SUMS-{VERSION}.txt"
SUMS = (
    f"{'1' * 64}  ClipperSetup-{VERSION}.exe\n"
    f"{'2' * 64}  ClipperManifest-{VERSION}.json\n"
    f"{'3' * 64}  clipper-{VERSION}-windows-x64-native.zip\n"
).encode("ascii")
BUNDLE = b'{"mediaType":"application/vnd.dev.sigstore.bundle+json;version=0.3"}\n'


def _proc(returncode: int = 0, stdout: bytes = b"", stderr: bytes = b"") -> SimpleNamespace:
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


def _json(value: object) -> SimpleNamespace:
    return _proc(0, json.dumps(value).encode("utf-8"))


def _not_found() -> SimpleNamespace:
    return _proc(1, b"", b"gh: Not Found (HTTP 404)")


def _request_body(mode: str = "full-only") -> bytes:
    value = {
        "schema": 1,
        "kind": "clipper-sign-request",
        "repository": REPO,
        "source_commit": COMMIT,
        "workflow_path": PRODUCER,
        "run_id": 7000,
        "run_attempt": 1,
        "version": VERSION,
        "mode": mode,
        "release_tag": f"v{VERSION}",
        "public_key": KEY,
        "plan_sha256": "4" * 64,
        "build_report_sha256": "5" * 64,
        "unsigned_artifact_id": 4242,
        "unsigned_artifact_digest": "6" * 64,
        "checksums_name": SUMS_NAME,
        "checksums_size": len(SUMS),
        "checksums_sha256": driver.sha256_hex(SUMS),
    }
    return (json.dumps(value, indent=2) + "\n").encode("utf-8")


def _zip_with_request(request_bytes: bytes) -> bytes:
    import io
    import zipfile

    # Fixed timestamps keep the synthetic archive byte-for-byte deterministic.
    # Passing a plain name to `writestr` stamps the wall clock with 2-second DOS
    # resolution, so the world's artifact digest and the fake signer's re-hash
    # could disagree whenever the two builds straddled a tick.
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, payload in (
            ("request.json", request_bytes),
            (SUMS_NAME, SUMS),
            ("request.attestation.jsonl", BUNDLE),
        ):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, payload)
    return buffer.getvalue()


def _zip_bytes(mode: str = "full-only") -> bytes:
    return _zip_with_request(_request_body(mode))


def _run(
    run_id: int,
    title: str,
    workflow: str,
    *,
    status: str = "completed",
    conclusion: str | None = "success",
    attempt: int = 1,
    previous: str | None = None,
    head_sha: str = COMMIT,
    display_title: str | None = None,
    actor: str = "octocat",
    triggering_actor: str | None = None,
) -> dict:
    return {
        "id": run_id,
        "display_title": title if display_title is None else display_title,
        "event": "workflow_dispatch",
        "path": workflow,
        "head_branch": "main",
        "head_sha": head_sha,
        "status": status,
        "conclusion": conclusion,
        "run_attempt": attempt,
        "previous_attempt_url": previous,
        "actor": {"login": actor},
        "triggering_actor": {"login": actor if triggering_actor is None else triggering_actor},
        "repository": {"full_name": REPO},
    }


def _artifact(artifact_id: int, name: str, payload: bytes, run_id: int, *, head_sha: str = COMMIT) -> dict:
    return {
        "id": artifact_id,
        "name": name,
        "expired": False,
        "size_in_bytes": len(payload),
        "digest": f"sha256:{driver.sha256_hex(payload)}",
        "workflow_run": {"id": run_id, "head_sha": head_sha},
    }


class World:
    """A tiny fake GitHub plus fake clock state for the driver."""

    def __init__(self) -> None:
        self.actor = "octocat"
        self.maintainer = "octocat"
        self.permissions = {"admin": True, "maintain": True, "push": True, "pull": True}
        self.variables = {"CLIPPER_RELEASE_MAINTAINER": "octocat"}
        self.main_sha = COMMIT
        self.latest_tag = "v9.9.8"
        self.tag: dict | None = None
        self.release: dict | None = None
        self.blobs: dict[str, bytes] = {}
        self.runs: dict[str, list[dict]] = {}
        self.artifacts: dict[int, list[dict]] = {}
        self.zips: dict[int, bytes] = {}
        self.commands: list[list[str]] = []
        self.dispatches: list[dict] = []
        self.dispatch_hook = None
        self.next_run_id = 7000
        self.next_artifact_id = 8000
        self.now = 0.0
        self.sleeps: list[float] = []
        self.mode = "full-only"
        self.zip_bytes = _zip_bytes(self.mode)
        self.request_id = driver.sha256_hex(_request_body(self.mode))

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self.zip_bytes = _zip_bytes(mode)
        self.request_id = driver.sha256_hex(_request_body(mode))

    # -- fake clock -------------------------------------------------------
    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def deps(self) -> object:
        return driver.Deps(clock=self.clock, sleep=self.sleep, poll_interval=10.0, now_utc=self.now_utc)

    def now_utc(self):
        from datetime import datetime, timezone

        return datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)

    # -- fake gh ----------------------------------------------------------
    def runner(self, argv: list[str]) -> SimpleNamespace:
        self.commands.append(list(argv))
        if argv[:3] == ["gh", "workflow", "run"]:
            workflow = argv[3]
            ref = argv[5]
            inputs: dict[str, str] = {}
            rest = argv[6:]
            for index in range(0, len(rest), 2):
                assert rest[index] == "-f"
                key, value = rest[index + 1].split("=", 1)
                inputs[key] = value
            self.dispatches.append({"workflow": workflow, "ref": ref, "inputs": inputs})
            if self.dispatch_hook is not None:
                self.dispatch_hook(workflow, inputs, self)
            return _proc(0)
        assert argv[:2] == ["gh", "api"], argv
        return self._api(argv[-1])

    def _api(self, path: str) -> SimpleNamespace:
        if path == "/user":
            return _json({"login": self.actor})
        if path == f"/repos/{REPO}":
            return _json({"full_name": REPO, "permissions": self.permissions})
        if path == f"/repos/{REPO}/commits/main":
            return _json({"sha": self.main_sha})
        if path.startswith(f"/repos/{REPO}/actions/variables/"):
            name = path.rsplit("/", 1)[1]
            if name in self.variables:
                return _json({"name": name, "value": self.variables[name]})
            return _not_found()
        if path == f"/repos/{REPO}/releases/latest":
            return _json({"tag_name": self.latest_tag}) if self.latest_tag else _not_found()
        if path.startswith(f"/repos/{REPO}/contents/"):
            name = path.split("/contents/", 1)[1].split("?", 1)[0]
            blob = self.blobs.get(name)
            return _proc(0, blob, b"") if blob is not None else _not_found()
        if path.startswith(f"/repos/{REPO}/git/ref/tags/"):
            return _json(self.tag) if self.tag else _not_found()
        if path.startswith(f"/repos/{REPO}/releases/tags/"):
            return _json(self.release) if self.release else _not_found()
        if path.startswith(f"/repos/{REPO}/actions/workflows/"):
            name = path.split("/actions/workflows/", 1)[1].split("/runs", 1)[0]
            runs = self.runs.get(name, [])
            return _json({"total_count": len(runs), "workflow_runs": list(runs)})
        if "/actions/runs/" in path and path.endswith("/artifacts?per_page=100"):
            run_id = int(path.split("/actions/runs/", 1)[1].split("/", 1)[0])
            artifacts = self.artifacts.get(run_id, [])
            return _json({"total_count": len(artifacts), "artifacts": list(artifacts)})
        if "/actions/runs/" in path:
            run_id = int(path.rsplit("/", 1)[1])
            detail = self.artifacts.get(run_id)
            del detail
            for runs in self.runs.values():
                for run in runs:
                    if run["id"] == run_id:
                        return _json(run)
            return _not_found()
        if "/actions/artifacts/" in path and path.endswith("/zip"):
            artifact_id = int(path.split("/actions/artifacts/", 1)[1].split("/", 1)[0])
            payload = self.zips.get(artifact_id)
            return _proc(0, payload, b"") if payload is not None else _not_found()
        raise AssertionError(f"unrouted fake API path: {path}")

    # -- synthetic run factories -----------------------------------------
    def add_build_run(
        self,
        *,
        nonce: str = NONCE,
        status: str = "completed",
        conclusion: str | None = "success",
        attempt: int = 1,
        actor: str = "octocat",
        triggering_actor: str | None = None,
    ) -> int:
        run_id = self.next_run_id
        self.next_run_id += 1
        run = _run(
            run_id,
            f"Clipper release request {nonce}",
            PRODUCER,
            status=status,
            conclusion=conclusion,
            attempt=attempt,
            actor=actor,
            triggering_actor=triggering_actor,
        )
        self.runs.setdefault("release-future.yml", []).insert(0, run)
        artifact_id = self.next_artifact_id
        self.next_artifact_id += 1
        self.artifacts[run_id] = [_artifact(artifact_id, f"clipper-sign-request-{run_id}-1", self.zip_bytes, run_id)]
        self.zips[artifact_id] = self.zip_bytes
        return run_id

    def add_response_run(self, inputs: dict[str, str]) -> int:
        run_id = self.next_run_id
        self.next_run_id += 1
        title = f"Clipper release response {inputs['build_run_id']} {inputs['request_sha256']}"
        run = _run(run_id, title, RESPONSE)
        self.runs.setdefault("release-sign-response.yml", []).insert(0, run)
        build_run_id = int(inputs["build_run_id"])
        self.artifacts[run_id] = [
            _artifact(self._next_artifact(), name, b"payload", run_id)
            for name in (
                f"clipper-{VERSION}-{self.mode}-signed",
                f"clipper-{VERSION}-{self.mode}-qa",
                f"clipper-{VERSION}-{self.mode}-qa-packaged",
                f"clipper-sign-response-{build_run_id}-1",
            )
        ]
        return run_id

    def _next_artifact(self) -> int:
        artifact_id = self.next_artifact_id
        self.next_artifact_id += 1
        return artifact_id

    def producer_dispatched(self) -> bool:
        return any(item["workflow"] == PRODUCER for item in self.dispatches)


PRODUCER_BLOB = b"name: release-future\non:\n  workflow_dispatch:\n    inputs:\n      dispatch_nonce:\n        required: true\nrun-name: Clipper release request ${{ inputs.dispatch_nonce }}\n"
RESPONSE_BLOB = b"name: release-sign-response\non:\n  workflow_dispatch:\n    inputs:\n      build_run_id:\n        required: true\nrun-name: Clipper release response ${{ inputs.build_run_id }} ${{ inputs.request_sha256 }}\n"


def make_world(tmp_path: Path) -> World:
    world = World()
    world.blobs = {
        PRODUCER: PRODUCER_BLOB,
        RESPONSE: RESPONSE_BLOB,
        "src/clipper/__init__.py": f'__version__ = "{VERSION}"\n'.encode(),
        "pyproject.toml": f'[project]\nversion = "{VERSION}"\n'.encode(),
        "src/clipper/update.py": f'UPDATE_PUBLIC_KEYS = (\n    "{KEY}",\n)\n'.encode(),
        f"docs/RELEASE_NOTES_v{VERSION}.md": b"# notes\n",
    }
    return world


def make_signer_config(tmp_path: Path) -> tuple[Path, dict]:
    root = tmp_path / "signer"
    root.mkdir()
    for name in ("temp", "journal", "outbox"):
        (root / name).mkdir()
    config = {
        "schema": 1,
        "kind": "clipper-offline-signer-config",
        "runtime": {"python": "C:/runtime/python.exe", "python_sha256": "7" * 64, "git": "C:/runtime/git.exe", "git_sha256": "8" * 64},
        "bridge": {"path": "C:/bridge/bridge.py", "sha256": "9" * 64, "dpapi_path": "C:/bridge/dpapi.py", "dpapi_sha256": "a" * 64},
        "credential": {"path": "C:/keys/credential.dpapi"},
        "checkout": {"path": "C:/checkout", "commit": "c" * 40, "public_key": KEY},
        "temp_root": str((root / "temp").resolve()),
        "journal_dir": str((root / "journal").resolve()),
        "outbox_dir": str((root / "outbox").resolve()),
    }
    path = tmp_path / "signer-config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path, config


def make_args(
    tmp_path: Path,
    *,
    check: bool = False,
    config: Path | None = None,
    nonce: str = NONCE,
    extra: list[str] | None = None,
) -> object:
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    argv = [
        "--commit", COMMIT,
        "--version", VERSION,
        "--mode", "full-only",
        "--public-key", KEY,
        "--maintainer", "octocat",
        "--producer-workflow-sha256", driver.sha256_hex(PRODUCER_BLOB),
        "--response-workflow-sha256", driver.sha256_hex(RESPONSE_BLOB),
        "--work-dir", str(work),
        "--repo-root", str(repo),
        "--dispatch-nonce", nonce,
        "--poll-interval", "10",
        "--discovery-timeout", "60",
        "--run-timeout", "120",
    ]
    if config is not None:
        argv.extend(["--signer-config", str(config)])
    if check:
        argv.append("--check")
    if extra:
        argv.extend(extra)
    return driver.parse_args(argv)


def fake_signer(
    *,
    signs: bool = True,
    bad_signature: bool = False,
    result_overrides: dict | None = None,
    error: str | None = None,
    mode: str = "full-only",
    zip_bytes: bytes | None = None,
):
    calls: list[list[str]] = []
    archive = zip_bytes if zip_bytes is not None else _zip_bytes()

    def runner(argv: list[str], *, cwd: Path) -> SimpleNamespace:
        calls.append(list(argv))
        if error is not None:
            return _proc(2, json.dumps({"ok": False, "error": error}).encode(), b"")
        assert signs
        config = json.loads(Path(argv[argv.index("--config") + 1]).read_text(encoding="utf-8"))
        outbox = Path(config["outbox_dir"])
        request_id = argv[argv.index("--request-id") + 1]
        version = argv[argv.index("--version") + 1]
        approval_sha = driver.sha256_hex(Path(argv[argv.index("--approval") + 1]).read_bytes())
        signature = (b"z" * 128 + b"\n") if bad_signature else (b"c" * 128 + b"\n")
        result = {
            "schema": 1,
            "kind": "clipper-offline-sign-result",
            "status": "signed-local",
            "repository": REPO,
            "version": version,
            "mode": mode,
            "release_tag": f"v{version}",
            "source_commit": COMMIT,
            "run_id": 7000,
            "run_attempt": 1,
            "request_id": request_id,
            "approval_sha256": approval_sha,
            "request_artifact": {"size": len(archive), "sha256": driver.sha256_hex(archive)},
            "checksums": {"name": SUMS_NAME, "size": len(SUMS), "sha256": driver.sha256_hex(SUMS)},
            "signature": {
                "name": f"{SUMS_NAME}.sig",
                "size": 129,
                "sha256": driver.sha256_hex(signature),
                "hex_chars": 128,
            },
            "public_key": KEY,
        }
        if result_overrides:
            result.update(result_overrides)
        (outbox / SUMS_NAME).write_bytes(SUMS)
        (outbox / f"{SUMS_NAME}.sig").write_bytes(signature)
        (outbox / f"{version}-{request_id}.sign-result.json").write_text(json.dumps(result), encoding="utf-8")
        return _proc(
            0,
            json.dumps(
                {
                    "ok": True,
                    "status": "signed-local",
                    "version": version,
                    "request_id": request_id,
                    "signature_sha256": driver.sha256_hex(signature),
                    "outbox": "published",
                }
            ).encode(),
            b"",
        )

    return runner, calls


def standard_hooks(world: World) -> None:
    def hook(workflow: str, inputs: dict[str, str], current: World) -> None:
        if workflow == PRODUCER:
            current.add_build_run(nonce=inputs["dispatch_nonce"])
        elif workflow == RESPONSE:
            current.add_response_run(inputs)

    world.dispatch_hook = hook


def approve_and_run(tmp_path: Path, world: World, *, signer=None, **kwargs):
    config, _ = make_signer_config(tmp_path)
    args = make_args(tmp_path, config=config, **kwargs)
    runner, calls = signer if signer is not None else fake_signer()
    result = driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=runner)
    return result, calls, config


@pytest.fixture(autouse=True)
def _isolated_localappdata(monkeypatch, tmp_path):
    """Never load a real provisioned profile from the host during tests."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))


def make_profile(
    tmp_path: Path,
    *,
    signer_config: Path,
    run_parent: Path,
    runtime: dict | None = None,
    overrides: dict | None = None,
    name: str = "profile/release-profile.json",
) -> tuple[Path, dict]:
    value = {
        "schema": 1,
        "kind": "clipper-release-profile",
        "public_key": KEY,
        "maintainer": "octocat",
        "producer_workflow_sha256": driver.sha256_hex(PRODUCER_BLOB),
        "response_workflow_sha256": driver.sha256_hex(RESPONSE_BLOB),
        "signer_config": str(signer_config),
        "run_parent": str(run_parent),
    }
    if runtime is not None:
        value["runtime"] = runtime
    if overrides:
        value.update(overrides)
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    return path, value


def make_profile_args(
    tmp_path: Path,
    *,
    profile: Path | None = None,
    check: bool = False,
    extra: list[str] | None = None,
) -> object:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    argv = [
        "--commit", COMMIT,
        "--version", VERSION,
        "--mode", "full-only",
        "--repo-root", str(repo),
        "--dispatch-nonce", NONCE,
        "--poll-interval", "10",
        "--discovery-timeout", "60",
        "--run-timeout", "120",
    ]
    if profile is not None:
        argv.extend(["--profile", str(profile)])
    if check:
        argv.append("--check")
    if extra:
        argv.extend(extra)
    return driver.parse_args(argv)


# ---------------------------------------------------------------------------
# local profile defaults
# ---------------------------------------------------------------------------


def _profile_run(tmp_path: Path, world: World, profile: Path):
    runner, calls = fake_signer()
    args = make_profile_args(tmp_path, profile=profile)
    result = driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=runner)
    return result, calls


def test_profile_supplies_established_defaults_and_simplifies_command(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    standard_hooks(world)
    config, _ = make_signer_config(tmp_path)
    run_parent = tmp_path / "work"
    run_parent.mkdir()
    profile, value = make_profile(tmp_path, signer_config=config, run_parent=run_parent)

    result, calls = _profile_run(tmp_path, world, profile)

    assert result["status"] == "signed-hosted-qa-success"
    assert result["profile"]["path"] == str(profile)
    assert result["profile"]["sha256"] == driver.sha256_hex(profile.read_bytes())
    assert [item["workflow"] for item in world.dispatches] == [PRODUCER, RESPONSE]
    assert len(calls) == 1
    build = world.dispatches[0]["inputs"]
    assert build["source_commit"] == COMMIT and build["dispatch_nonce"] == NONCE

    run_dirs = list(run_parent.iterdir())
    assert len(run_dirs) == 1
    assert run_dirs[0].name == f"release-{VERSION}-full-only-{NONCE}"
    approval = json.loads((run_dirs[0] / "approval.json").read_text(encoding="utf-8"))
    assert approval["maintainer_login"] == value["maintainer"]
    assert approval["public_key"] == value["public_key"]
    assert approval["workflow_sha256"] == value["producer_workflow_sha256"]


def test_default_profile_path_is_used_when_present(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    standard_hooks(world)
    config, _ = make_signer_config(tmp_path)
    run_parent = tmp_path / "work"
    run_parent.mkdir()

    default = driver.default_profile_path()
    assert default is not None
    relative = default.relative_to(tmp_path)
    make_profile(tmp_path, signer_config=config, run_parent=run_parent, name=str(relative))
    assert default.is_file()

    runner, _ = fake_signer()
    args = make_profile_args(tmp_path)
    result = driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=runner)
    assert result["profile"]["path"] == str(default)
    assert [item["workflow"] for item in world.dispatches] == [PRODUCER, RESPONSE]


def test_no_profile_flag_ignores_a_present_default(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    config, _ = make_signer_config(tmp_path)
    run_parent = tmp_path / "work"
    run_parent.mkdir()
    default = driver.default_profile_path()
    assert default is not None
    make_profile(tmp_path, signer_config=config, run_parent=run_parent, name=str(default.relative_to(tmp_path)))

    args = make_profile_args(tmp_path, extra=["--no-profile"])
    _expect_refusal("missing_public_key", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=fake_signer()[0]))
    assert world.commands == []


def test_profile_and_cli_conflict_is_refused(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    config, _ = make_signer_config(tmp_path)
    run_parent = tmp_path / "work"
    run_parent.mkdir()
    profile, _ = make_profile(tmp_path, signer_config=config, run_parent=run_parent)

    args = make_profile_args(tmp_path, profile=profile, extra=["--public-key", KEY])
    _expect_refusal("profile_cli_conflict", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=fake_signer()[0]))
    assert world.commands == []

    args = make_profile_args(tmp_path, profile=profile, extra=["--work-dir", str(tmp_path / "other")])
    _expect_refusal("profile_cli_conflict", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=fake_signer()[0]))


def test_missing_or_repository_local_profile_is_refused(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    args = make_profile_args(tmp_path, profile=tmp_path / "nowhere.json")
    _expect_refusal("profile_missing", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=fake_signer()[0]))

    inside = tmp_path / "repo" / "profile.json"
    inside.parent.mkdir(exist_ok=True)
    inside.write_text("{}", encoding="utf-8")
    args = make_profile_args(tmp_path, profile=inside)
    _expect_refusal("profile_inside_repository", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=fake_signer()[0]))


def test_profile_schema_is_strict(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    config, _ = make_signer_config(tmp_path)
    run_parent = tmp_path / "work"
    run_parent.mkdir()

    profile, _ = make_profile(tmp_path, signer_config=config, run_parent=run_parent, overrides={"version": VERSION})
    args = make_profile_args(tmp_path, profile=profile)
    _expect_refusal("profile_keys", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=fake_signer()[0]))

    profile, _ = make_profile(
        tmp_path,
        signer_config=config,
        run_parent=run_parent,
        overrides={"run_parent": "relative-work"},
        name="profile/relative.json",
    )
    args = make_profile_args(tmp_path, profile=profile)
    _expect_refusal("profile_run_parent_relative", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=fake_signer()[0]))

    duplicate = tmp_path / "profile" / "duplicate.json"
    duplicate.write_text('{"schema": 1, "schema": 1}\n', encoding="utf-8")
    args = make_profile_args(tmp_path, profile=duplicate)
    _expect_refusal("profile_json", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=fake_signer()[0]))


def test_profile_cannot_authorize_compact_without_explicit_base_pins(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    config, _ = make_signer_config(tmp_path)
    run_parent = tmp_path / "work"
    run_parent.mkdir()
    profile, _ = make_profile(tmp_path, signer_config=config, run_parent=run_parent)

    args = make_profile_args(tmp_path, profile=profile, extra=["--mode", "compact"])
    _expect_refusal("pin_bad_base_version", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=fake_signer()[0]))
    assert world.commands == []


def test_profile_public_key_must_match_the_pinned_source(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    config, _ = make_signer_config(tmp_path)
    run_parent = tmp_path / "work"
    run_parent.mkdir()
    profile, _ = make_profile(tmp_path, signer_config=config, run_parent=run_parent, overrides={"public_key": "e" * 64})

    args = make_profile_args(tmp_path, profile=profile, check=True)
    _expect_refusal("source_public_key_mismatch", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=fake_signer()[0]))
    assert world.dispatches == []


def test_profile_runtime_pin_is_verified_and_used(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    standard_hooks(world)
    config, _ = make_signer_config(tmp_path)
    run_parent = tmp_path / "work"
    run_parent.mkdir()
    interpreter = tmp_path / "python.exe"
    interpreter.write_bytes(b"fake-interpreter")
    runtime = {"python": str(interpreter), "python_sha256": driver.sha256_hex(interpreter.read_bytes())}

    bad_runtime = {"python": str(interpreter), "python_sha256": "0" * 64}
    bad_profile, _ = make_profile(
        tmp_path, signer_config=config, run_parent=run_parent, runtime=bad_runtime, name="profile/bad.json"
    )
    args = make_profile_args(tmp_path, profile=bad_profile, check=True)
    _expect_refusal(
        "signer_runtime_digest_mismatch",
        lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=fake_signer()[0]),
    )
    assert world.dispatches == []

    profile, _ = make_profile(tmp_path, signer_config=config, run_parent=run_parent, runtime=runtime, name="profile/good.json")
    result, calls = _profile_run(tmp_path, world, profile)
    assert result["status"] == "signed-hosted-qa-success"
    assert calls[0][0] == str(interpreter)


def test_profile_check_is_read_only_and_skips_policy_reads(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    config, _ = make_signer_config(tmp_path)
    run_parent = tmp_path / "work"
    run_parent.mkdir()
    profile, _ = make_profile(tmp_path, signer_config=config, run_parent=run_parent)
    runner, calls = fake_signer(error="must_not_run")

    args = make_profile_args(tmp_path, profile=profile, check=True)
    result = driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=runner)

    assert result["check"] is True and result["dispatch_performed"] is False
    assert result["planned"]["maintainer"] == "octocat"
    assert result["profile"]["sha256"] == driver.sha256_hex(profile.read_bytes())
    assert calls == []
    assert list(run_parent.iterdir()) == []
    assert all("/environments/" not in command[-1] for command in world.commands)
    assert not any(command[:3] == ["gh", "workflow", "run"] for command in world.commands)


# ---------------------------------------------------------------------------
# happy paths
# ---------------------------------------------------------------------------


def test_check_is_read_only_and_dispatches_nothing(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    config, _ = make_signer_config(tmp_path)
    args = make_args(tmp_path, check=True, config=config)
    runner, calls = fake_signer(error="must_not_run")

    result = driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=runner)

    assert result["ok"] is True and result["check"] is True
    assert result["dispatch_performed"] is False
    assert result["signer_invoked"] is False
    assert world.dispatches == []
    assert calls == []
    assert result["planned"]["build_inputs"]["dispatch_nonce"] == NONCE
    assert not any(command[:3] == ["gh", "workflow", "run"] for command in world.commands)
    assert list((tmp_path / "work").iterdir()) == []


def test_happy_path_dispatches_only_build_then_response(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    standard_hooks(world)
    result, calls, _ = approve_and_run(tmp_path, world)

    assert result["status"] == "signed-hosted-qa-success"
    assert result["publish_dispatched"] is False
    assert len(calls) == 1

    assert [item["workflow"] for item in world.dispatches] == [PRODUCER, RESPONSE]
    assert all(item["ref"] == "main" for item in world.dispatches)
    build = world.dispatches[0]["inputs"]
    assert build["source_commit"] == COMMIT
    assert build["version"] == VERSION
    assert build["mode"] == "full-only"
    assert build["release_tag"] == f"v{VERSION}"
    assert build["dispatch_nonce"] == NONCE
    assert all(build[key] == "" for key in build if key.startswith("base_"))

    response = world.dispatches[1]["inputs"]
    assert set(response) == {"build_run_id", "request_sha256", "signature_hex"}
    assert response["build_run_id"] == "7000"
    assert response["request_sha256"] == world.request_id
    assert response["signature_hex"] == "c" * 128

    flat = " ".join(" ".join(command) for command in world.commands)
    for forbidden in ("release-publish.yml", "gh secret", "gh release", "git push", "--method POST", "--method PATCH", "--method PUT"):
        assert forbidden not in flat

    assert result["artifacts"][0]["name"].endswith("-signed")
    run_dirs = list((tmp_path / "work").iterdir())
    assert len(run_dirs) == 1
    produced = {path.name for path in run_dirs[0].iterdir()}
    assert {"approval.json", "request.zip", "dispatch-build.json", "dispatch-response.json", "release-run.json"} <= produced
    assert not any(name.endswith(".sig") for name in produced)
    assert not any("credential" in name.lower() or "dpapi" in name.lower() for name in produced)


def test_approval_record_is_exact_bounded_and_outside_repo(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    standard_hooks(world)
    approve_and_run(tmp_path, world)

    work = tmp_path / "work"
    run_dirs = list(work.iterdir())
    assert len(run_dirs) == 1
    approval_path = run_dirs[0] / "approval.json"
    assert approval_path.is_file()
    assert not driver._is_within(approval_path, tmp_path / "repo")

    approval = json.loads(approval_path.read_text(encoding="utf-8"))
    assert set(approval) == set(driver.APPROVAL_KEYS)
    assert len(approval) == len(driver.APPROVAL_KEYS)
    assert "reviewer_logins" not in approval
    assert approval["kind"] == "clipper-sign-request-approval"
    assert approval["decision"] == "approve"
    assert approval["maintainer_login"] == "octocat"
    assert approval["approved_by"] == "octocat"
    assert approval["dispatch_nonce"] == NONCE
    assert approval["request_id"] == world.request_id
    assert approval["workflow_sha256"] == driver.sha256_hex(PRODUCER_BLOB)
    assert approval["run_id"] == 7000 and approval["run_attempt"] == 1
    assert approval["environment_name"] == "clipper-release-sign-request"
    assert approval["approved_at_utc"] == "2026-01-02T03:04:05Z"

    record = json.loads((run_dirs[0] / "release-run.json").read_text(encoding="utf-8"))
    assert record["approval_sha256"] == driver.sha256_hex(approval_path.read_bytes())


def test_approval_matches_the_local_signer_contract(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    standard_hooks(world)
    approve_and_run(tmp_path, world)

    run_dir = next((tmp_path / "work").iterdir())
    approval = json.loads((run_dir / "approval.json").read_text(encoding="utf-8"))
    assert set(driver.APPROVAL_KEYS) == set(broker_contract.APPROVAL_KEYS)
    validated = broker_contract.validate_approval(approval)
    assert set(validated) == set(approval)
    assert validated["maintainer_login"] == "octocat"
    assert validated["dispatch_nonce"] == NONCE


def test_compact_pins_flow_into_exact_build_inputs(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    world.set_mode("compact")
    standard_hooks(world)
    config, _ = make_signer_config(tmp_path)
    args = make_args(
        tmp_path,
        config=config,
        extra=[
            "--mode", "compact",
            "--base-version", "9.9.8",
            "--base-release-tag", "v9.9.8",
            "--base-manifest-sha256", "1" * 64,
            "--base-checksums-sha256", "2" * 64,
            "--base-signature-sha256", "3" * 64,
            "--base-portable-sha256", "4" * 64,
        ],
    )
    runner, _ = fake_signer(mode="compact", zip_bytes=world.zip_bytes)
    driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=runner)

    inputs = world.dispatches[0]["inputs"]
    assert inputs["mode"] == "compact"
    assert inputs["base_version"] == "9.9.8"
    assert inputs["base_release_tag"] == "v9.9.8"
    assert inputs["base_manifest_sha256"] == "1" * 64


# ---------------------------------------------------------------------------
# preflight refusals
# ---------------------------------------------------------------------------


def _expect_refusal(code: str, func) -> None:
    with pytest.raises(driver.Refusal) as caught:
        func()
    assert caught.value.code == code, (caught.value.code, caught.value.detail)


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("commit", "A" * 40, "pin_bad_commit"),
        ("version", "9.9", "pin_bad_version"),
        ("public_key", "b" * 63, "pin_bad_public_key"),
        ("maintainer", "bad login", "pin_bad_maintainer"),
        ("producer_workflow_sha256", "e" * 63, "pin_bad_producer_workflow_sha256"),
        ("response_workflow_sha256", "e" * 63, "pin_bad_response_workflow_sha256"),
    ],
)
def test_pin_shapes_are_strict(tmp_path: Path, field: str, value: str, code: str) -> None:
    world = make_world(tmp_path)
    args = make_args(tmp_path, check=True)
    setattr(args, field, value)
    _expect_refusal(code, lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=fake_signer()[0]))
    assert world.commands == []


def test_full_only_rejects_compact_base_pins(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    args = make_args(tmp_path, check=True)
    args.base_version = "9.9.8"
    _expect_refusal("pin_base_set_for_full_only", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=fake_signer()[0]))


def test_actor_must_be_the_reviewed_maintainer(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    world.actor = "someone-else"
    args = make_args(tmp_path, check=True)
    _expect_refusal("actor_not_maintainer", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=fake_signer()[0]))


def test_actor_needs_maintainer_permission(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    world.permissions = {"admin": False, "maintain": False, "push": True, "pull": True}
    args = make_args(tmp_path, check=True)
    _expect_refusal("actor_not_repository_maintainer", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=fake_signer()[0]))


def test_workflow_maintainer_variable_must_match(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    args = make_args(tmp_path, check=True)
    world.variables = {"CLIPPER_RELEASE_MAINTAINER": "someone-else"}
    _expect_refusal("workflow_maintainer_variable_mismatch", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=fake_signer()[0]))

    world.variables = {}
    _expect_refusal("workflow_maintainer_variable_missing", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=fake_signer()[0]))


def test_source_must_be_current_main_tip(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    world.main_sha = OTHER_COMMIT
    args = make_args(tmp_path, check=True)
    _expect_refusal("source_not_main_tip", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=fake_signer()[0]))


def test_workflow_blob_pin_must_match_reviewed_hash(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    world.blobs[PRODUCER] = PRODUCER_BLOB + b"# drift\n"
    args = make_args(tmp_path, check=True)
    _expect_refusal("producer_workflow_digest_mismatch", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=fake_signer()[0]))


def test_old_or_existing_version_is_refused(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    args = make_args(tmp_path, check=True)
    world.latest_tag = f"v{VERSION}"
    _expect_refusal("version_not_newer", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=fake_signer()[0]))

    world.latest_tag = "v9.9.8"
    world.tag = {"ref": f"refs/tags/v{VERSION}"}
    _expect_refusal("tag_exists", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=fake_signer()[0]))


def test_nonce_reuse_is_refused_before_dispatch(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    world.add_build_run(nonce=NONCE)
    args = make_args(tmp_path, check=True)
    _expect_refusal("nonce_already_dispatched", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=fake_signer()[0]))


def test_work_dir_and_signer_config_must_be_outside_repository(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    config, _ = make_signer_config(tmp_path)
    args = make_args(tmp_path, check=True, config=config)
    args.work_dir = str(tmp_path / "repo" / "work")
    _expect_refusal("work_dir_inside_repository", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=fake_signer()[0]))

    args = make_args(tmp_path, check=True, config=tmp_path / "repo" / "config.json")
    (tmp_path / "repo" / "config.json").write_text("{}", encoding="utf-8")
    _expect_refusal("signer_config_inside_repository", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=fake_signer()[0]))


def test_existing_run_directory_is_refused(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    config, _ = make_signer_config(tmp_path)
    args = make_args(tmp_path, config=config)
    (tmp_path / "work" / driver._run_dir_name(driver.build_pins(args), NONCE)).mkdir()
    _expect_refusal("run_dir_exists", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=fake_signer()[0]))
    assert world.dispatches == []


def test_already_signed_version_is_refused_before_key_use(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    config_path, cfg = make_signer_config(tmp_path)
    (Path(cfg["journal_dir"]) / f"version-{VERSION}.reserve").write_text("{}", encoding="utf-8")
    args = make_args(tmp_path, config=config_path)
    runner, calls = fake_signer()
    _expect_refusal("already_consumed", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=runner))
    assert calls == []
    assert world.dispatches == []


# ---------------------------------------------------------------------------
# run discovery and binding refusals
# ---------------------------------------------------------------------------


def test_ambiguous_build_run_is_refused(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    config, _ = make_signer_config(tmp_path)
    args = make_args(tmp_path, config=config)

    def hook(workflow: str, inputs: dict[str, str], current: World) -> None:
        current.add_build_run(nonce=inputs["dispatch_nonce"])
        current.add_build_run(nonce=inputs["dispatch_nonce"])

    world.dispatch_hook = hook
    runner, _ = fake_signer()
    _expect_refusal("ambiguous_run", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=runner))
    assert [item["workflow"] for item in world.dispatches] == [PRODUCER]


def test_rerun_attempt_is_refused(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    config, _ = make_signer_config(tmp_path)
    args = make_args(tmp_path, config=config)
    world.dispatch_hook = lambda workflow, inputs, current: current.add_build_run(nonce=inputs["dispatch_nonce"], attempt=2)
    runner, _ = fake_signer()
    _expect_refusal("run_rerun_detected", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=runner))


def test_build_run_must_be_dispatched_by_the_maintainer(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    config, _ = make_signer_config(tmp_path)
    args = make_args(tmp_path, config=config)
    world.dispatch_hook = lambda workflow, inputs, current: current.add_build_run(
        nonce=inputs["dispatch_nonce"], actor="intruder"
    )
    runner, _ = fake_signer()
    _expect_refusal("run_actor_mismatch", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=runner))

    (tmp_path / "trigger").mkdir()
    world = make_world(tmp_path / "trigger")
    config, _ = make_signer_config(tmp_path / "trigger")
    args = make_args(tmp_path / "trigger", config=config)
    world.dispatch_hook = lambda workflow, inputs, current: current.add_build_run(
        nonce=inputs["dispatch_nonce"], actor="octocat", triggering_actor="intruder"
    )
    runner, _ = fake_signer()
    _expect_refusal(
        "run_triggering_actor_mismatch",
        lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=runner),
    )


def test_failed_build_is_refused(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    config, _ = make_signer_config(tmp_path)
    args = make_args(tmp_path, config=config)
    world.dispatch_hook = lambda workflow, inputs, current: current.add_build_run(
        nonce=inputs["dispatch_nonce"], status="completed", conclusion="failure"
    )
    runner, _ = fake_signer()
    _expect_refusal("build_not_success", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=runner))


def test_duplicate_request_keys_are_refused(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    duplicate = _request_body().replace(b'"schema": 1,', b'"schema": 1, "schema": 1,', 1)
    assert duplicate != _request_body()
    world.zip_bytes = _zip_with_request(duplicate)
    world.request_id = driver.sha256_hex(duplicate)
    world.dispatch_hook = lambda workflow, inputs, current: current.add_build_run(nonce=inputs["dispatch_nonce"])
    config, _ = make_signer_config(tmp_path)
    args = make_args(tmp_path, config=config)
    runner, calls = fake_signer()
    _expect_refusal("request_json", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=runner))
    assert calls == []


def test_request_zip_digest_mismatch_is_refused(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    config, _ = make_signer_config(tmp_path)
    args = make_args(tmp_path, config=config)

    def hook(workflow: str, inputs: dict[str, str], current: World) -> None:
        run_id = current.add_build_run(nonce=inputs["dispatch_nonce"])
        artifact_id = current.artifacts[run_id][0]["id"]
        current.zips[artifact_id] = b"\x00" * len(current.zip_bytes)

    world.dispatch_hook = hook
    runner, calls = fake_signer()
    _expect_refusal("request_zip_digest_mismatch", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=runner))
    assert calls == []


def test_fake_request_zip_bytes_are_byte_deterministic(monkeypatch) -> None:
    """The synthetic archive must not depend on the wall clock.

    A regression to `writestr(<name>, ...)` asks `time.localtime` for every
    member, so advancing that clock between two builds would change the bytes.
    This proves determinism without any real sleep, and the later drift checks
    still exercise a genuinely changed archive.
    """
    import time as time_module

    tick = {"seconds": 0}

    def advancing_localtime(*args, **kwargs):
        tick["seconds"] += 3
        return time_module.struct_time((2026, 12, 12, 0, 0, tick["seconds"], 0, 0, -1))

    monkeypatch.setattr(time_module, "localtime", advancing_localtime)
    first = _zip_bytes()
    second = _zip_bytes()
    assert first == second
    assert sorted(_zip_members_for_test(first)) == sorted(
        ["request.json", SUMS_NAME, "request.attestation.jsonl"]
    )


def _zip_members_for_test(raw: bytes) -> list[str]:
    import io
    import zipfile

    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        return [info.filename for info in archive.infolist()]


def test_main_advance_after_build_blocks_signing_and_response(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    config, _ = make_signer_config(tmp_path)
    args = make_args(tmp_path, config=config)

    def hook(workflow: str, inputs: dict[str, str], current: World) -> None:
        run_id = current.add_build_run(nonce=inputs["dispatch_nonce"])
        assert run_id
        current.main_sha = OTHER_COMMIT

    world.dispatch_hook = hook
    runner, calls = fake_signer()
    _expect_refusal("source_not_main_tip", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=runner))
    assert calls == []
    assert [item["workflow"] for item in world.dispatches] == [PRODUCER]


def test_transient_dispatch_failure_records_partial_state(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    config, _ = make_signer_config(tmp_path)
    args = make_args(tmp_path, config=config)
    real_runner = world.runner

    def failing(argv: list[str]) -> SimpleNamespace:
        if argv[:3] == ["gh", "workflow", "run"]:
            world.commands.append(list(argv))
            return _proc(1, b"", b"HTTP 502 bad gateway")
        return real_runner(argv)

    runner, calls = fake_signer()
    _expect_refusal("gh_dispatch_failed", lambda: driver.run(args, gh=driver.Gh(failing), deps=world.deps(), signer_runner=runner))
    assert calls == []
    run_dir = next((tmp_path / "work").iterdir())
    failure = json.loads((run_dir / "failure.json").read_text(encoding="utf-8"))
    assert failure["status"] == "refused"
    assert failure["error"] == "gh_dispatch_failed"


# ---------------------------------------------------------------------------
# signer and signature refusals
# ---------------------------------------------------------------------------


def test_signer_refusal_stops_before_response_dispatch(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    standard_hooks(world)
    signer, calls = fake_signer(error="verification_rejected")
    _expect_refusal("signer_refused", lambda: approve_and_run(tmp_path, world, signer=(signer, calls)))
    assert len(calls) == 1
    assert [item["workflow"] for item in world.dispatches] == [PRODUCER]


def test_non_canonical_signature_bytes_are_refused(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    standard_hooks(world)
    signer, calls = fake_signer(bad_signature=True)
    _expect_refusal("signature_format", lambda: approve_and_run(tmp_path, world, signer=(signer, calls)))
    assert [item["workflow"] for item in world.dispatches] == [PRODUCER]


def test_signer_result_must_bind_the_exact_request(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    standard_hooks(world)
    signer, calls = fake_signer(result_overrides={"request_id": "0" * 64})
    _expect_refusal("sign_result_request_id", lambda: approve_and_run(tmp_path, world, signer=(signer, calls)))


def test_response_artifact_set_is_required(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    config, _ = make_signer_config(tmp_path)

    def hook(workflow: str, inputs: dict[str, str], current: World) -> None:
        if workflow == PRODUCER:
            current.add_build_run(nonce=inputs["dispatch_nonce"])
            return
        run_id = current.add_response_run(inputs)
        current.artifacts[run_id] = current.artifacts[run_id][:2]

    world.dispatch_hook = hook
    args = make_args(tmp_path, config=config)
    args.run_timeout = 45.0
    args.discovery_timeout = 45.0
    runner, _ = fake_signer()
    _expect_refusal("response_artifact_timeout", lambda: driver.run(args, gh=driver.Gh(world.runner), deps=world.deps(), signer_runner=runner))


def test_publish_is_never_dispatched_even_in_source_text() -> None:
    source = START.read_text(encoding="utf-8")
    assert "workflow run release-publish" not in source
    assert "release-publish.yml\"" not in source
