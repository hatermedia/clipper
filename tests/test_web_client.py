"""Exercise the source edition's web client without starting a model or a browser."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


INDEX = Path(__file__).resolve().parents[1] / "src/clipper/web/static/index.html"


def test_web_form_labels_and_source_changes() -> None:
    html = INDEX.read_text(encoding="utf-8")
    # Alpine 3 invokes init on the data object. A second explicit call ran
    # two media-tool checks on every page load.
    assert 'x-init="init()"' not in html
    assert '@input="clearScan()"' in html and '@change="clearScan()"' in html
    for name in (
        "source", "sensitivity", "min-clip", "max-clips", "model", "game", "server",
        "merge-gap", "sample-fps",
    ):
        assert html.count(f'id="{name}"') == 1
        assert f'for="{name}"' in html
    assert 'aria-describedby="server-info"' in html
    assert "CLIPPER_OLLAMA_URL" in html
    assert "footage never leaves" not in html.lower()
    for ignored in ('id="pre"', 'id="post"', 'id="audio-weight"', 'id="motion-weight"',
                    "clip.audio_score", "clip.visual_score", "pre/post padding"):
        assert ignored not in html
    assert "first audio track" in html and "Preview unavailable" in html
    assert "exportResult?.warnings" in html and 'x-text="warning"' in html


def _exercise(body: str) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is optional for browser client tests")
    script = INDEX.read_text(encoding="utf-8").split("<script>", 1)[1].split("</script>", 1)[0]
    program = script + """
    function check(ok, reason) { if (!ok) throw new Error(reason); }
    const app = clipperApp();
    app.notify = () => {};
    (async () => {
    """ + body + """
    })().catch(error => { console.error(error); process.exitCode = 1; });
    """
    result = subprocess.run(
        [node, "-"], input=program, capture_output=True, encoding="utf-8", timeout=10
    )
    assert result.returncode == 0, result.stderr


def test_folder_browser_handles_escaped_names_errors_and_out_of_order_responses() -> None:
    _exercise(
        """
        const pending = new Map();
        app.apiGet = url => new Promise((resolve, reject) => pending.set(url, {resolve, reject}));
        const earlier = app.browse('/old');
        const later = app.browse('/one & two');
        check(app.browseLoading && !app.canChooseFolder, 'folder enabled while loading');
        pending.get('/api/browse?path=%2Fone%20%26%20two').resolve({path: '/one & two'});
        await later;
        pending.get('/api/browse?path=%2Fold').resolve({path: '/old'});
        await earlier;
        check(app.browseData.path === '/one & two' && app.canChooseFolder, 'stale listing won');
        app.browsePath = '/missing';
        check(!app.canChooseFolder, 'typed path did not invalidate the previous choice');
        const failed = app.browse(app.browsePath);
        pending.get('/api/browse?path=%2Fmissing').reject(new Error('Folder not found'));
        await failed;
        check(!app.canChooseFolder && !app.browseLoading, 'failed path still selectable');
        check(app.browseError === 'Folder not found' && !app.browseData.path, 'missing error');
        const roots = app.browse('');
        pending.get('/api/browse?path=').resolve({path:'', roots:['/videos']});
        await roots;
        check(!app.browseError && app.browseData.roots[0] === '/videos', 'root recovery failed');
        """
    )


def test_scans_refresh_automatic_destinations_and_send_only_director_settings() -> None:
    _exercise(
        r"""
        let count = 0;
        let settings;
        app.apiPost = async (url, body) => {
          count++;
          if (url === '/api/analyze') {
            settings = body;
            return {job_id:'job'};
          }
          return {input: body.input, files: [{path: body.input.endsWith('.mp4')
            ? body.input : body.input + '/video.mp4'}]};
        };
        app.watch = () => {};
        app.input = '/first';
        await app.scan();
        check(app.output === '/first/trimmed', 'folder default');
        app.input = 'D:\\Second\\match.mp4';
        await app.scan();
        check(app.output === 'D:\\Second\\trimmed', 'new file kept old destination');
        app.health = {ok:true, output_dir:'/out'};
        await app.scan();
        check(app.output === '/out', 'server default ignored');
        app.output = '/my-output';
        app.outputDirty = true;
        await app.scan();
        check(app.output === '/my-output', 'typed destination lost');
        app.mergeGap = 0;
        app.minClip = 4.5;
        app.maxClips = 12;
        app.sampleFps = 8;
        await app.analyze();
        check(settings.merge_gap === 0 && settings.min_clip === 4.5, 'timing lost');
        check(settings.max_clips === 12 && settings.sample_fps === 8, 'sampling or limit lost');
        for (const key of ['pre', 'post', 'audio_weight', 'visual_weight']) {
          check(!(key in settings), 'ignored detector key sent: ' + key);
        }
        await app.scan();
        await app.analyze();
        check(count === 5 && app.busy, 'another job started during analysis');
        app.analyzing = false;
        app.analysisId = 'old';
        app.clearScan();
        await app.analyze();
        check(!app.files.length && !app.analysisId && count === 5, 'stale source reused');
        """
    )


def test_web_client_only_sends_analysis_when_ready_and_renders_job_failures() -> None:
    _exercise(
        """
        const posted = [];
        app.input = '/games';
        app.files = [{path:'/games/run.mp4'}];
        app.apiPost = async (url, body) => {
          posted.push({url, body});
          return {job_id:'qa-one'};
        };
        await app.analyze();
        app.health = {ok:false, error:'FFmpeg missing'};
        await app.analyze();
        check(posted.length === 0 && !app.busy, 'sent private samples before setup');

        const poll = app.watch.bind(app);
        app.watch = () => {};
        app.health = {ok:true};
        await app.analyze();
        check(app.job.id === 'qa-one' && app.analyzing, 'no cancel handle before first poll');
        check(posted[0].body.merge_gap === 1 && posted[0].body.min_clip === 3, 'timing defaults');
        await Promise.all([app.cancelJob('analyze'), app.cancelJob('analyze')]);
        check(app.cancelPending && posted.length === 2, 'duplicate cancellation');
        check(posted[1].url === '/api/jobs/qa-one/cancel', 'canceled the wrong job');
        app.apiGet = async () => ({status:'cancelled',id:'qa-one'});
        await poll('qa-one','analyze');
        check(!app.busy && !app.analysisId && !app.job, 'cancel left job active');
        app.analyzing = true;
        app.apiGet = async () => ({
          status:'error',error:'Bad input',
          result:{analysis_id:'failed-review',summary:{files:[{error:'Bad input'}]}}
        });
        await poll('qa-two','analyze');
        await app.exportAll();
        check(!app.analysisId && posted.length === 2, 'failed analysis authorized export');
        check(app.failedFiles() === 1 && !app.busy, 'per-file errors lost');
        app.exporting = true;
        app.apiGet = async () => ({
          status:'cancelled',result:{export:{outputs:['/out/first.mp4'],errors:['Bad file']}}
        });
        await poll('qa-three','export');
        check(!app.busy && app.exportResult.outputs[0] === '/out/first.mp4', 'partial export lost');
        app.exporting = true;
        app.apiGet = async () => { throw new Error('offline') };
        await poll('qa-four','export');
        check(!app.busy && app.exportJob.error.includes('still be running'), 'uncertain job state hidden');
        """
    )


def test_web_client_reports_validation_and_clipboard_errors() -> None:
    _exercise(
        """
        const detail = [{loc:['body','max_clips'],msg:'Use at most 200'}];
        for (const [body, message] of [[null,'Invalid server response'],[{detail},'max_clips: Use at most 200']]) {
          let error = '';
          try { await app.responseData({ok:false,json:async()=>body}); }
          catch (problem) { error = problem.message; }
          check(error.includes(message), 'unreadable error: ' + error);
        }
        Object.defineProperty(globalThis,'navigator',{value:{},configurable:true});
        const notices = [];
        app.notify = message => notices.push(message);
        await app.copy('/out/file.mp4');
        check(notices[0].includes('Clipboard unavailable'), 'missing clipboard not explained');
        navigator.clipboard = { writeText: async () => { throw new Error('blocked'); } };
        await app.copy('/out/file.mp4');
        check(notices[1] === notices[0], 'clipboard refusal not explained');
        check(app.thumb('D:/game & demo.mp4', 1.2, 1280).endsWith('game%20%26%20demo.mp4&t=1.200&w=1280'),
          'large preview link');
        """
    )
