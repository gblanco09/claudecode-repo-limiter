<#
Puts back the user settings that swap-in.ps1 replaced. Normal PowerShell:

    powershell -ExecutionPolicy Bypass -File .\restore.ps1
#>
$ErrorActionPreference = "Stop"
$user = Join-Path $env:USERPROFILE ".claude\settings.json"
$backup = "$user.before-hierarchy-test"

if (-not (Test-Path $backup)) { throw "No backup found at $backup; nothing to restore." }
Copy-Item $backup $user -Force
Remove-Item $backup
Write-Host "Restored your original $user"
Write-Host "Start a NEW Claude Code session for it to apply."
