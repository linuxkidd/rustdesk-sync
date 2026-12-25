<#
Install (or remove) the rdsync background task on Windows.

  powershell -ExecutionPolicy Bypass -File install-rdsync.ps1
  powershell -ExecutionPolicy Bypass -File install-rdsync.ps1 -Uninstall

Registers a Scheduled Task that runs `rdsync.py run` at logon, hidden (via
pythonw.exe, no console window), and restarts it on failure.

Set log_file in rdsync.toml to capture output (pythonw has no console).
#>
param(
    [switch]$Uninstall,
    [string]$Python  # optional path to pythonw.exe / python.exe
)

$ErrorActionPreference = "Stop"
$TaskName = "rdsync"
$Repo     = Split-Path -Parent $PSScriptRoot
$RdSync   = Join-Path $Repo "rdsync.py"

if ($Uninstall) {
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Host "removed scheduled task '$TaskName'"
    } else {
        Write-Host "task '$TaskName' not found"
    }
    return
}

# Resolve an interpreter: prefer pythonw.exe (no console window).
if (-not $Python) {
    $cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if (-not $cmd) { $cmd = Get-Command python.exe -ErrorAction SilentlyContinue }
    if (-not $cmd) { throw "pythonw.exe/python.exe not found on PATH; pass -Python <path>" }
    $Python = $cmd.Source
}
if (-not (Test-Path $RdSync)) { throw "rdsync.py not found at $RdSync" }

$action   = New-ScheduledTaskAction -Execute $Python `
                -Argument "`"$RdSync`" run" -WorkingDirectory $Repo
$trigger  = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet `
                -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
                -StartWhenAvailable -RestartCount 999 `
                -RestartInterval (New-TimeSpan -Minutes 1) `
                -ExecutionTimeLimit ([TimeSpan]::Zero)
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME `
                -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Settings $settings -Principal $principal `
    -Description "RustDesk peer-login sync (rdsync)" -Force | Out-Null

Start-ScheduledTask -TaskName $TaskName
Write-Host "installed scheduled task '$TaskName'"
Write-Host "python : $Python"
Write-Host "repo   : $Repo"
Write-Host "manage : Task Scheduler > Task Scheduler Library > $TaskName"
Write-Host "tip    : set log_file in rdsync.toml to capture output"
