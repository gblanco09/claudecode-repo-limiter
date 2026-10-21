<#
TEST ONLY: removes everything install-test.ps1 put on this machine (and what older versions of
this kit could leave: the critical-repo-guard folder and the policy sync task). Run elevated:

    powershell -ExecutionPolicy Bypass -File .\uninstall-test.ps1
#>
$ErrorActionPreference = "Stop"

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run this from an elevated (Administrator) PowerShell."
}

$base = "C:\Program Files\ClaudeCode"
$regKey = "HKLM:\SOFTWARE\Policies\ClaudeCode"

if (Test-Path $regKey) {
    Remove-ItemProperty -Path $regKey -Name "Settings" -ErrorAction SilentlyContinue
    if (-not (Get-Item $regKey).Property) { Remove-Item $regKey -Force }
    Write-Host "Removed HKLM managed settings"
}
Unregister-ScheduledTask -TaskName "ClaudeCodeGuardPolicySync" -Confirm:$false -ErrorAction SilentlyContinue
Remove-Item "C:\ProgramData\ClaudeCodeGuardSync" -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item "$base\managed-settings.json" -Force -ErrorAction SilentlyContinue
Remove-Item "$base\critical-repo-guard" -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item "$base\repo-settings" -Recurse -Force -ErrorAction SilentlyContinue
if ((Test-Path $base) -and -not (Get-ChildItem $base)) { Remove-Item $base -Force }
git config --system --unset fetch.writeCommitGraph 2>$null  # exit code 5 if already unset; fine
Write-Host "Done. New Claude Code sessions are unmanaged again (a user-level hook in ~/.claude/settings.json applies again)."
