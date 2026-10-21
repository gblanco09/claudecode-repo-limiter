<#
TEST ONLY: plays the MDM on this machine so the policyHelper can be tried for real. In
production the MDM installs the endpoint folder (developer/README.md); nothing here is used.
Run from an elevated (Administrator) PowerShell:

    powershell -ExecutionPolicy Bypass -File .\install-test.ps1 [-Mode Registry|File]

Builds .\dist\repo-settings with make_package.py if missing (from admin\policy), copies it to
C:\Program Files\ClaudeCode\repo-settings and writes managed settings that contain only the
policyHelper entry:
-Mode Registry       HKLM\SOFTWARE\Policies\ClaudeCode, value "Settings" (what the ADMX / Intune writes)
-Mode File           C:\Program Files\ClaudeCode\managed-settings.json

On a fresh clone it first downloads the embeddable Python (checksum-verified) into .\python.
Building needs git access to the repos in admin\policy\critical-repos.txt and repo-profiles.txt.
Also sets git's fetch.writeCommitGraph machine-wide, so repo identification stays fast.
Undo everything with uninstall-test.ps1.
#>
param(
    [ValidateSet("Registry", "File")]
    [string]$Mode = "Registry",
    [int]$RefreshMinutes = 15
)
$ErrorActionPreference = "Stop"

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
New-Item -ItemType Directory -Force (Join-Path $here "logs") | Out-Null
Start-Transcript -Path (Join-Path $here "logs\install.log") -Force | Out-Null
try {
    $principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw "Run this from an elevated (Administrator) PowerShell."
    }
    $base = "C:\Program Files\ClaudeCode"
    $regKey = "HKLM:\SOFTWARE\Policies\ClaudeCode"
    $python = "$here\python\python.exe"
    $makePackage = "$here\make_package.py"

    # Bundled Python: an MDM package would contain it; on a fresh clone, fetch it.
    if (-not (Test-Path $python)) {
        $url = "https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip"
        $zip = Join-Path $env:TEMP "python-3.12.10-embed-amd64.zip"
        Write-Host "Downloading the embeddable Python from python.org..."
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest $url -OutFile $zip -UseBasicParsing
        # MD5 published on https://www.python.org/downloads/release/python-31210/
        $md5 = (Get-FileHash $zip -Algorithm MD5).Hash.ToLower()
        if ($md5 -ne "fe8ef205f2e9c3ba44d0cf9954e1abd3") { Remove-Item $zip; throw "Python download checksum mismatch ($md5)" }
        Expand-Archive $zip "$here\python" -Force
        Remove-Item $zip
        Write-Host "Embeddable Python ready in $here\python"
    }

    New-Item -ItemType Directory -Force $base | Out-Null
    $src = "$here\dist\repo-settings"
    if (-not (Test-Path "$src\crg-policy-helper.exe")) {
        Write-Host "Building the endpoint folder (clones each listed repo's history)..."
        & $python -I $makePackage
        if ($LASTEXITCODE -ne 0) { throw "make_package.py failed (see above)" }
    }
    $dest = "$base\repo-settings"
    # Left over from older versions of this kit, which could also install the guard alone.
    Remove-Item "$base\critical-repo-guard" -Recurse -Force -ErrorAction SilentlyContinue
    if (Test-Path $dest) { Remove-Item $dest -Recurse -Force }
    Copy-Item $src $dest -Recurse -Force
    $settings = @{ policyHelper = @{ path = "$dest\crg-policy-helper.exe"; timeoutMs = 15000
                                     refreshIntervalMs = $RefreshMinutes * 60000 } } | ConvertTo-Json -Depth 5
    Write-Host "Installed repo-settings in $dest"

    # Managed settings. Invalid managed JSON makes Claude Code refuse to start, so validate first.
    $null = $settings | ConvertFrom-Json
    if ($Mode -eq "Registry") {
        Remove-Item "$base\managed-settings.json" -Force -ErrorAction SilentlyContinue
        New-Item -Path $regKey -Force | Out-Null
        Set-ItemProperty -Path $regKey -Name "Settings" -Value $settings -Type String
        Write-Host "Wrote managed settings to HKLM\SOFTWARE\Policies\ClaudeCode\Settings"
    } else {
        if (Test-Path $regKey) { Remove-ItemProperty -Path $regKey -Name "Settings" -ErrorAction SilentlyContinue }
        [IO.File]::WriteAllText("$base\managed-settings.json", $settings, (New-Object Text.UTF8Encoding($false)))
        Write-Host "Wrote $base\managed-settings.json"
    }

    # Every clone and fetch writes a commit-graph: the root-commit lookup gets ~10x faster.
    git config --system fetch.writeCommitGraph true
    if ($LASTEXITCODE -ne 0) { Write-Warning "Could not set git's fetch.writeCommitGraph (is git on PATH?)" }

    # Self-check: outside Claude Code the helper can't find a session, so it must answer with the
    # strictest profile.
    $out = & "$dest\crg-policy-helper.exe"
    if ($LASTEXITCODE -ne 0) { throw "Installed helper self-check failed (exit $LASTEXITCODE)" }
    $profile = ($out | ConvertFrom-Json).managedSettings.env.CRG_SESSION_PROFILE
    Write-Host "Self-check passed: outside Claude Code the helper answers with profile '$profile'."
    Write-Host "Start a NEW Claude Code session and run /status."
} finally {
    Stop-Transcript | Out-Null
}
