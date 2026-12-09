#requires -Version 5.1
# Read-only runtime gate for the hosted progress acceptance harness.
#
# Every check here runs before any local write, directory creation, or install.
# It never writes settings, never touches the draft release, and never uses a
# network token: the accept job has no checkout and no credentials.

function Test-QaReparsePoint {
    param([Parameter(Mandatory = $true)][string]$Path)
    try {
        $attributes = [System.IO.File]::GetAttributes($Path)
    } catch {
        return $false
    }
    return [bool]($attributes -band [System.IO.FileAttributes]::ReparsePoint)
}

function Test-QaPathWithin {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Root
    )
    $candidate = [System.IO.Path]::GetFullPath($Path).TrimEnd('\')
    $boundary = [System.IO.Path]::GetFullPath($Root).TrimEnd('\')
    if ($candidate.Equals($boundary, [System.StringComparison]::OrdinalIgnoreCase)) {
        return $true
    }
    return $candidate.StartsWith(
        $boundary + '\', [System.StringComparison]::OrdinalIgnoreCase
    )
}

function Test-QaReparseChain {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$StopAt
    )
    $current = [System.IO.Path]::GetFullPath($Path)
    $stop = [System.IO.Path]::GetFullPath($StopAt)
    while ($true) {
        if (-not (Test-QaPathWithin -Path $current -Root $stop)) {
            return ''
        }
        if (Test-Path -LiteralPath $current) {
            if (Test-QaReparsePoint -Path $current) {
                return $current
            }
        }
        if ($current.Equals($stop, [System.StringComparison]::OrdinalIgnoreCase)) {
            return ''
        }
        $parent = [System.IO.Path]::GetDirectoryName($current)
        if (-not $parent -or $parent -eq $current) {
            return ''
        }
        $current = $parent
    }
}

function Invoke-QaRuntimeGate {
    param(
        [Parameter(Mandatory = $true)][string]$ExpectedRepository,
        [Parameter(Mandatory = $true)][string]$ExpectedRef,
        [Parameter(Mandatory = $true)][string]$ExpectedCandidateCommit,
        [Parameter(Mandatory = $true)][string]$ExpectedDraftReleaseId,
        [Parameter(Mandatory = $true)][string]$ProvenancePath,
        [Parameter(Mandatory = $true)][string]$OutRoot,
        [Parameter(Mandatory = $true)][string]$WorkRoot,
        [Parameter(Mandatory = $true)][string]$TempRoot,
        [Parameter(Mandatory = $true)][string]$SetupName,
        [Parameter(Mandatory = $true)][string]$SetupSha256,
        [Parameter(Mandatory = $true)][string]$InstallDir,
        [Parameter(Mandatory = $true)][string]$LauncherDir,
        [string]$OldSetupName = '',
        [string]$OldSetupSha256 = '',
        [string]$ChecksumsName = '',
        [string]$ChecksumsSha256 = '',
        [string]$SignatureName = '',
        [string]$SignatureSha256 = ''
    )

    $checks = New-Object System.Collections.Generic.List[object]
    function Add-GateCheck([string]$Name, [bool]$Ok, [string]$Detail) {
        $checks.Add([pscustomobject]@{ name = $Name; ok = [bool]$Ok; detail = $Detail })
    }

    # ---------------------------------------------------------------- identity
    Add-GateCheck 'gate_github_actions' ($env:GITHUB_ACTIONS -eq 'true') `
        "GITHUB_ACTIONS=$($env:GITHUB_ACTIONS)"
    Add-GateCheck 'gate_runner_hosted' ($env:RUNNER_ENVIRONMENT -eq 'github-hosted') `
        "RUNNER_ENVIRONMENT=$($env:RUNNER_ENVIRONMENT)"
    Add-GateCheck 'gate_repository' ($env:GITHUB_REPOSITORY -eq $ExpectedRepository) `
        "GITHUB_REPOSITORY=$($env:GITHUB_REPOSITORY), expected=$ExpectedRepository"
    Add-GateCheck 'gate_ref' (
        ($env:GITHUB_REF -ceq $ExpectedRef) -and
        ($env:GITHUB_REF_NAME -eq ($ExpectedRef -replace '^refs/heads/', ''))
    ) "GITHUB_REF=$($env:GITHUB_REF), expected=$ExpectedRef"
    Add-GateCheck 'gate_head_sha' ($env:GITHUB_SHA -cmatch '^[0-9a-f]{40}$') `
        "GITHUB_SHA=$($env:GITHUB_SHA)"
    Add-GateCheck 'gate_run_id' (-not [string]::IsNullOrWhiteSpace($env:GITHUB_RUN_ID)) `
        "GITHUB_RUN_ID=$($env:GITHUB_RUN_ID)"

    # -------------------------------------------------------------- provenance
    $provenance = $null
    if (Test-Path -LiteralPath $ProvenancePath) {
        try {
            $provenance = Get-Content -LiteralPath $ProvenancePath -Raw | ConvertFrom-Json
        } catch {
            $provenance = $null
        }
    }
    Add-GateCheck 'gate_provenance_present' ($null -ne $provenance) `
        $ProvenancePath
    if ($null -ne $provenance) {
        Add-GateCheck 'gate_provenance_schema' ($provenance.schema -eq 1) `
            "schema=$($provenance.schema)"
        Add-GateCheck 'gate_provenance_repo' ($provenance.repo -eq $ExpectedRepository) `
            "repo=$($provenance.repo)"
        Add-GateCheck 'gate_provenance_ref' ($provenance.ref -ceq $ExpectedRef) `
            "ref=$($provenance.ref)"
        Add-GateCheck 'gate_provenance_head' ($provenance.qa_head -ceq $env:GITHUB_SHA) `
            "qa_head=$($provenance.qa_head), GITHUB_SHA=$($env:GITHUB_SHA)"
        Add-GateCheck 'gate_provenance_run' ($provenance.run_id -eq $env:GITHUB_RUN_ID) `
            "run_id=$($provenance.run_id)"
        Add-GateCheck 'gate_candidate_commit' (
            $provenance.candidate_commit -ceq $ExpectedCandidateCommit
        ) "candidate_commit=$($provenance.candidate_commit), expected=$ExpectedCandidateCommit"
        Add-GateCheck 'gate_candidate_ancestry' (
            $provenance.candidate_is_ancestor -eq $true
        ) "candidate_is_ancestor=$($provenance.candidate_is_ancestor)"
        Add-GateCheck 'gate_draft_identity' (
            ($null -ne $provenance.draft) -and
            ([string]$provenance.draft.release_id -eq [string]$ExpectedDraftReleaseId) -and
            ($provenance.draft.draft -eq $true)
        ) "release_id=$($provenance.draft.release_id), draft=$($provenance.draft.draft)"

        $draftAssets = $provenance.draft.assets
        $oldAssets = $provenance.old_release.assets
        Add-GateCheck 'gate_candidate_provenance' (
            ($null -ne $draftAssets) -and
            ($draftAssets.candidate.name -ceq $SetupName) -and
            ($draftAssets.candidate.sha256 -ceq $SetupSha256) -and
            (-not [string]::IsNullOrWhiteSpace([string]$draftAssets.candidate.id))
        ) "candidate=$($draftAssets.candidate.name)/$($draftAssets.candidate.sha256)"
        Add-GateCheck 'gate_sums_provenance' (
            ($null -ne $draftAssets) -and
            ($draftAssets.sums.name -ceq $ChecksumsName) -and
            ($draftAssets.sums.sha256 -ceq $ChecksumsSha256) -and
            ($draftAssets.signature.name -ceq $SignatureName) -and
            ($draftAssets.signature.sha256 -ceq $SignatureSha256)
        ) "sums=$($draftAssets.sums.name)/$($draftAssets.sums.sha256)"
        if ($OldSetupName) {
            Add-GateCheck 'gate_old_provenance' (
                ($null -ne $oldAssets) -and
                ($oldAssets.installer.name -ceq $OldSetupName) -and
                ($oldAssets.installer.sha256 -ceq $OldSetupSha256)
            ) "old=$($oldAssets.installer.name)/$($oldAssets.installer.sha256)"
        }
    }

    # ------------------------------------------------------------------ creds
    $tokenVars = @('GH_TOKEN', 'GITHUB_TOKEN', 'GITHUB_ENTERPRISE_TOKEN')
    $presentTokens = @($tokenVars | Where-Object {
        -not [string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable($_))
    })
    Add-GateCheck 'gate_no_env_tokens' ($presentTokens.Count -eq 0) `
        "present=$($presentTokens -join ',')"
    $workspace = if ($env:GITHUB_WORKSPACE) { $env:GITHUB_WORKSPACE } else { '' }
    $hasCheckout = $false
    if ($workspace) {
        $hasCheckout = Test-Path -LiteralPath (Join-Path $workspace '.git')
    }
    Add-GateCheck 'gate_no_checkout' (-not $hasCheckout) `
        "workspace=$workspace, .git=$hasCheckout"
    $credentialFiles = @()
    foreach ($profileRoot in @($env:USERPROFILE, $env:HOME)) {
        if (-not $profileRoot) { continue }
        foreach ($relative in @('.git-credentials', '.config\gh\hosts.yml')) {
            $candidate = Join-Path $profileRoot $relative
            if (Test-Path -LiteralPath $candidate) {
                $credentialFiles += $candidate
            }
        }
    }
    Add-GateCheck 'gate_no_persisted_creds' ($credentialFiles.Count -eq 0) `
        "files=$($credentialFiles -join ',')"

    # ------------------------------------------------------------------ paths
    $runnerTemp = $env:RUNNER_TEMP
    $runnerTempOk = $false
    if ($runnerTemp -and [System.IO.Path]::IsPathRooted($runnerTemp)) {
        $runnerTempOk = (Test-Path -LiteralPath $runnerTemp -PathType Container) -and
            (-not (Test-QaReparsePoint -Path $runnerTemp))
    }
    Add-GateCheck 'gate_runner_temp' $runnerTempOk `
        "RUNNER_TEMP=$runnerTemp"
    $outFull = [System.IO.Path]::GetFullPath($OutRoot)
    $outWithin = $runnerTempOk -and (Test-QaPathWithin -Path $outFull -Root $runnerTemp) -and
        (-not $outFull.Equals(
            [System.IO.Path]::GetFullPath($runnerTemp).TrimEnd('\'),
            [System.StringComparison]::OrdinalIgnoreCase))
    Add-GateCheck 'gate_out_containment' $outWithin `
        "out=$outFull, RUNNER_TEMP=$runnerTemp"
    Add-GateCheck 'gate_out_fresh' (-not (Test-Path -LiteralPath $outFull)) `
        "existing=$outFull"
    $reparseHit = ''
    if ($runnerTempOk) {
        $reparseHit = Test-QaReparseChain -Path $outFull -StopAt $runnerTemp
    }
    Add-GateCheck 'gate_out_no_reparse' ($reparseHit -eq '') `
        "reparse_at=$reparseHit"
    Add-GateCheck 'gate_work_containment' (
        (Test-QaPathWithin -Path $WorkRoot -Root $outFull) -and
        (Test-QaPathWithin -Path $TempRoot -Root $outFull)
    ) "work=$WorkRoot; temp=$TempRoot"

    # --------------------------------------------------------------- pristine
    $registryPresent = $false
    try {
        $null = Get-ItemProperty -Path 'HKCU:\Software\Clipper' -ErrorAction Stop
        $registryPresent = $true
    } catch {
    }
    Add-GateCheck 'gate_pristine' (
        (-not (Test-Path -LiteralPath $InstallDir)) -and
        (-not (Test-Path -LiteralPath $LauncherDir)) -and
        (-not $registryPresent)
    ) "install=$(Test-Path -LiteralPath $InstallDir); launcher=$(Test-Path -LiteralPath $LauncherDir); registry=$registryPresent"

    [pscustomobject]@{
        checks = $checks.ToArray()
        provenance = $provenance
    }
}
