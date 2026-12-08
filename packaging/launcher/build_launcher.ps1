# Build the separately stable ClipperLauncher recovery/launch entry point.
#
# DEMONSTRATOR BUILD ONLY. This script is not called by build_installer.ps1 or
# by the release workflow, and the output is not installed, registered, or
# published. It exists so the launcher can be built and exercised locally.
#
# Uses the .NET Framework C# compiler that ships with Windows, so no SDK, no
# NuGet package, and no network access are required. The result is a single
# self-contained PE that depends only on .NET Framework (a system component),
# which keeps its DLL search surface empty.

param(
    [string]$OutputDir = "",
    [switch]$Quiet
)

$ErrorActionPreference = "Stop"
$Here = $PSScriptRoot
$Source = Join-Path $Here "ClipperLauncher.cs"

if (-not $OutputDir) {
    $OutputDir = Join-Path $Here "bin"
}

$Candidates = @(
    (Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"),
    (Join-Path $env:WINDIR "Microsoft.NET\Framework\v4.0.30319\csc.exe")
)
$Csc = $Candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $Csc) {
    throw "The .NET Framework C# compiler (csc.exe v4) was not found."
}
if (-not (Test-Path $Source)) {
    throw "Launcher source not found: $Source"
}

New-Item -ItemType Directory -Force $OutputDir | Out-Null
$Out = Join-Path $OutputDir "ClipperLauncher.exe"

# /target:winexe keeps a console window from flashing for GUI users; the
# launcher writes nothing to stdout in that mode, which is intended.
& $Csc /nologo /target:winexe /optimize+ /platform:anycpu `
    /reference:System.Web.Extensions.dll `
    /out:$Out $Source
if ($LASTEXITCODE -ne 0) {
    throw "Launcher compilation failed with exit code $LASTEXITCODE"
}
if (-not (Test-Path $Out)) {
    throw "Launcher was not produced: $Out"
}

$Info = Get-Item $Out
if (-not $Quiet) {
    Write-Host ("Built {0} ({1:N0} bytes)" -f $Info.FullName, $Info.Length) -ForegroundColor Green
    Write-Host "Not installed, registered, or published. Demonstrator artifact only."
}

[pscustomobject]@{
    Path = $Info.FullName
    Bytes = $Info.Length
    Sha256 = (Get-FileHash $Info.FullName -Algorithm SHA256).Hash.ToLower()
}
