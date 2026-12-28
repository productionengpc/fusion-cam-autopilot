<#
.SYNOPSIS
    Installs the AutoToolpath add-in into Autodesk Fusion 360's AddIns directory.
.DESCRIPTION
    Creates a clean copy (or -UseJunction directory junction for live development)
    at %APPDATA%\Autodesk\Autodesk Fusion 360\API\AddIns\AutoToolpath.
#>
param(
    [switch]$UseJunction
)

$ErrorActionPreference = "Stop"

$SourceDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$FusionAddInsRoot = Join-Path $env:APPDATA "Autodesk\Autodesk Fusion 360\API\AddIns"
$TargetDir = Join-Path $FusionAddInsRoot "AutoToolpath"

if (-not (Test-Path $FusionAddInsRoot)) {
    New-Item -ItemType Directory -Path $FusionAddInsRoot -Force | Out-Null
}

if (Test-Path $TargetDir) {
    Write-Host "Removing existing installation at: $TargetDir" -ForegroundColor Yellow
    $item = Get-Item $TargetDir -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        cmd /c rmdir "$TargetDir"
    } else {
        Remove-Item -Path $TargetDir -Recurse -Force
    }
}

if ($UseJunction) {
    Write-Host "Creating live dev junction: $TargetDir -> $SourceDir" -ForegroundColor Cyan
    New-Item -ItemType Junction -Path $TargetDir -Target $SourceDir | Out-Null
} else {
    Write-Host "Copying AutoToolpath files to: $TargetDir" -ForegroundColor Cyan
    New-Item -ItemType Directory -Path $TargetDir -Force | Out-Null
    $CopyItems = @("AutoToolpath.manifest", "AutoToolpath.py", "config.json", "atp_core", "atp_ui", "resources")
    foreach ($rel in $CopyItems) {
        $src = Join-Path $SourceDir $rel
        $dst = Join-Path $TargetDir $rel
        Copy-Item -Path $src -Destination $dst -Recurse -Force
    }
}

Write-Host ""
Write-Host "Installed AutoToolpath successfully!" -ForegroundColor Green
Write-Host "Next steps in Autodesk Fusion:" -ForegroundColor White
Write-Host "  1. Open Fusion and switch to the Manufacture workspace."
Write-Host "  2. Press Shift+S (Scripts and Add-Ins) -> Add-Ins tab."
Write-Host "  3. Select 'AutoToolpath' and click Run (check 'Run on Startup' if desired)."
Write-Host "  4. Click the 'Auto Toolpath' button in the Manufacture -> Actions toolbar."
