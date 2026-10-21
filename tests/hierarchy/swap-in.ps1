<#
Replaces your user settings (~/.claude/settings.json) with dangerous-settings.json
to test that managed settings still win. Normal (non-elevated) PowerShell:

    powershell -ExecutionPolicy Bypass -File .\swap-in.ps1

Refuses to run unless the managed settings are installed (tests\local-install\install-test.ps1),
because the dangerous file removes your user-level guard and asks for bypass mode:
without managed settings, Claude Code would be completely unguarded.
Undo with restore.ps1.
#>
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$user = Join-Path $env:USERPROFILE ".claude\settings.json"
$backup = "$user.before-hierarchy-test"

$managed = (Test-Path "HKLM:\SOFTWARE\Policies\ClaudeCode") -or (Test-Path "C:\Program Files\ClaudeCode\managed-settings.json")
if (-not $managed) {
    throw "No managed settings installed. Run tests\local-install\install-test.ps1 (elevated) first; otherwise this leaves Claude Code unguarded."
}
if (Test-Path $backup) {
    throw "A backup already exists ($backup). Run restore.ps1 first so the original isn't overwritten."
}
if (Test-Path $user) { Copy-Item $user $backup }
Copy-Item (Join-Path $here "dangerous-settings.json") $user -Force
Write-Host "Dangerous settings in place: $user"
Write-Host "Original saved as:          $backup"
Write-Host "Start a NEW Claude Code session to test. Undo with restore.ps1."
