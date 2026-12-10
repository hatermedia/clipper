# Gate for the QA build: hosted runner, no credentials, exact frozen candidate,
# unchanged trust pins, clean tree, and a QA wrapper limited to the harness.
# Read-only. Fails closed. Writes identity.json for evidence.

$ErrorActionPreference = 'Stop'

function Fail([string]$Message) {
    Write-Host "::error::$Message"
    exit 1
}

$repoRoot = $env:GITHUB_WORKSPACE
$commit = $env:CANDIDATE_SHA
$qaHead = $env:GITHUB_SHA
$version = $env:EXPECT_VERSION

# 1. Hosted runner only: a self-hosted or mislabelled runner is refused.
if ($env:RUNNER_ENVIRONMENT -cne 'github-hosted') {
    Fail "RUNNER_ENVIRONMENT is '$($env:RUNNER_ENVIRONMENT)', not github-hosted."
}
if ($env:GITHUB_REPOSITORY -cne 'hatermedia/clipper') { Fail "Unexpected repository '$env:GITHUB_REPOSITORY'." }
if ($env:GITHUB_REF -cne 'refs/heads/qa/build-0.9.12-r2') { Fail "Unexpected ref '$env:GITHUB_REF'." }
if ($commit -cnotmatch '^[0-9a-f]{40}\z') { Fail "CANDIDATE_SHA is not a full commit." }
if ($qaHead -cnotmatch '^[0-9a-f]{40}\z') { Fail "GITHUB_SHA is not a full commit." }

# 2. No credentials may be present while the build runs.
foreach ($name in @('GH_TOKEN', 'GITHUB_TOKEN', 'CLIPPER_SIGNING_KEY')) {
    if (Test-Path "Env:\$name") { Fail "Credential variable $name is set in the build job." }
}

Push-Location $repoRoot
try {
    $head = (& git rev-parse HEAD | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or $head -cnotmatch '^[0-9a-f]{40}$') { Fail "Cannot read HEAD ($LASTEXITCODE)." }
    if ($head -cne $commit) { Fail "HEAD $head is not the frozen candidate $commit." }

    $dirty = @(& git status --porcelain)
    if ($LASTEXITCODE -ne 0) { Fail "git status failed ($LASTEXITCODE)." }
    if ($dirty.Count -gt 0) { Fail ("Working tree is not clean: " + ($dirty -join '; ')) }

    $remote = (& git remote get-url origin | Out-String).Trim()
    $normalized = $remote.ToLowerInvariant() -replace '\.git$', '' -replace '^git@github\.com:', 'https://github.com/'
    if ($normalized -cne 'https://github.com/hatermedia/clipper') { Fail "origin is not the pinned repository: $remote" }
    if ($remote -match '@') { Fail "origin URL carries credentials." }
    $extraheader = (& git config --get-all 'http.https://github.com/.extraheader' | Out-String).Trim()
    if ($extraheader) { Fail "A persisted http extraheader credential is present." }

    # 3. The QA wrapper is a carrier only, directly atop the candidate.
    & git cat-file -e "$qaHead^{commit}" 2>$null
    if ($LASTEXITCODE -ne 0) { Fail "The pushed QA commit $qaHead is not available locally." }
    $parents = @((& git rev-list --parents -n 1 $qaHead | Out-String).Trim() -split '\s+')
    if ($parents.Count -ne 2 -or $parents[1] -cne $commit) {
        Fail "QA head is not directly atop the frozen candidate."
    }
    $changed = @(& git diff --name-only $commit $qaHead)
    if ($LASTEXITCODE -ne 0) { Fail "Could not diff the QA wrapper." }
    $allowed = @('.github/workflows/qa-build-0.9.12-r2.yml', '.github/qa/assert-identity.ps1', '.github/qa/collect-build-evidence.ps1')
    $unexpected = @($changed | Where-Object { $allowed -notcontains $_ })
    if ($unexpected.Count -gt 0) { Fail "QA wrapper changes files outside the harness: $($unexpected -join ', ')" }

    # 4. Version and trust anchors must be exactly the frozen release inputs.
    $initText = Get-Content -LiteralPath (Join-Path $repoRoot 'src\clipper\__init__.py') -Raw
    if ($initText -notmatch '__version__ = "([^"]+)"') { Fail "Cannot read __version__." }
    $initVersion = $Matches[1]
    $pyproject = Get-Content -LiteralPath (Join-Path $repoRoot 'pyproject.toml') -Raw
    if ($pyproject -notmatch '(?m)^version = "([^"]+)"') { Fail "Cannot read pyproject version." }
    $pyprojectVersion = $Matches[1]
    if ($initVersion -cne $version -or $pyprojectVersion -cne $version) {
        Fail "Version mismatch: expected $version, __init__.py=$initVersion, pyproject=$pyprojectVersion."
    }

    $update = Get-Content -LiteralPath (Join-Path $repoRoot 'src\clipper\update.py') -Raw
    $keys = @([regex]::Matches($update, '"([0-9a-f]{64})"') | ForEach-Object { $_.Groups[1].Value.ToLowerInvariant() })
    $pinned = @('6af383ab1bd307ff601f9572498a5e3ef93de929e59de1c5c921e8ffa306717b')
    if ($keys.Count -ne 1 -or $keys[0] -cne $pinned[0]) {
        Fail "UPDATE_PUBLIC_KEYS changed: found [$($keys -join ', ')]."
    }
    if ($update -notmatch '(?m)^COMPACT_UPDATES = True\s*$') { Fail "COMPACT_UPDATES is not enabled." }

    $notes = Join-Path $repoRoot "docs\RELEASE_NOTES_v$version.md"
    if (-not (Test-Path -LiteralPath $notes -PathType Leaf)) { Fail "Release notes are missing: $notes" }

    if (Test-Path -LiteralPath (Join-Path $repoRoot 'packaging\release') -PathType Container) {
        $stale = @(Get-ChildItem -LiteralPath (Join-Path $repoRoot 'packaging\release') -File -Filter '*.sig')
        if ($stale.Count -gt 0) { Fail "A signature file is already present in packaging\release." }
    }

    $evidenceDir = $env:QA_EVIDENCE
    New-Item -ItemType Directory -Force $evidenceDir | Out-Null
    $identity = [ordered]@{
        repository = 'hatermedia/clipper'
        runner_environment = $env:RUNNER_ENVIRONMENT
        runner_os = $env:RUNNER_OS
        candidate_commit = $head
        qa_wrapper_commit = $qaHead
        qa_wrapper_files = $changed
        version = $version
        pinned_keys = $keys
        ref = $env:GITHUB_REF
        run_id = $env:GITHUB_RUN_ID
        run_attempt = $env:GITHUB_RUN_ATTEMPT
        checked_at_utc = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
    }
    $identity | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $evidenceDir 'identity.json') -Encoding utf8
    Write-Host "Identity verified: hosted runner, candidate $head, wrapper $qaHead, version $version"
    exit 0
}
finally {
    Pop-Location
}
