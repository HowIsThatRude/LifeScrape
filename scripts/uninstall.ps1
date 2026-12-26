# Removes the scheduled tasks and restores power settings. Your files stay. Safe to run again.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Get-PowerValue([string]$Scheme, [string]$Group, [string]$Setting) {
    # The output is translated, but its last two hex numbers are always plugged in, then battery.
    $hex = [regex]::Matches(((powercfg /qh $Scheme $Group $Setting) -join "`n"), '0x[0-9a-fA-F]{8}')
    if ($LASTEXITCODE -ne 0 -or $hex.Count -lt 2) { throw "Could not read power setting $Setting." }
    foreach ($i in 2, 1) { [Convert]::ToInt32($hex[$hex.Count - $i].Value, 16) }
}

function Set-PowerValue([string]$Scheme, [string]$Group, [string]$Setting, [int]$Plugged, [int]$Battery) {
    powercfg /setacvalueindex $Scheme $Group $Setting $Plugged
    powercfg /setdcvalueindex $Scheme $Group $Setting $Battery
    $now = @(Get-PowerValue $Scheme $Group $Setting)
    if ($now[0] -ne $Plugged -or $now[1] -ne $Battery) {
        throw "Power setting $Setting did not change: wanted $Plugged/$Battery (plugged in/battery), found $($now -join '/')."
    }
}

function Restore-Power([string]$Target) {
    foreach ($file in Get-ChildItem $Target -Filter 'power-backup-*.json' -ErrorAction SilentlyContinue) {
        try {
            $saved = Get-Content $file.FullName -Raw | ConvertFrom-Json
            Set-PowerValue $saved.scheme SUB_BUTTONS LIDACTION $saved.lidPlugged $saved.lidBattery
            Set-PowerValue $saved.scheme SUB_SLEEP RTCWAKE $saved.wakePlugged $saved.wakeBattery
            powercfg /setactive SCHEME_CURRENT   # apply now
            if ($LASTEXITCODE -ne 0) { throw 'Could not apply the power plan.' }
            Remove-Item $file.FullName
            Write-Host "Restored power settings (plugged in/battery): lid $($saved.lidPlugged)/$($saved.lidBattery), wake timers $($saved.wakePlugged)/$($saved.wakeBattery)"
        } catch {
            Write-Warning "Power settings were not fully restored: $_ The old values are in $($file.FullName)"
        }
    }
}

function Stop-RecapPage([string]$Target) {
    $python = Join-Path $Target '.venv\Scripts\python.exe'
    if (-not (Test-Path (Join-Path $Target 'data\page.json')) -or -not (Test-Path $python)) { return }
    Push-Location $Target
    try { & $python -m inboxwatch.digest --stop } finally { Pop-Location }
}

function Restore-Wallpaper([string]$Target) {
    $python = Join-Path $Target '.venv\Scripts\python.exe'
    if (-not (Test-Path (Join-Path $Target 'data\wallpaper-before.json')) -or -not (Test-Path $python)) { return }
    Push-Location $Target
    try { & $python -m inboxwatch.wallpaper --restore } finally { Pop-Location }
}

$target = Join-Path $HOME 'InboxWatch'
Stop-RecapPage $target
Restore-Wallpaper $target
foreach ($name in 'InboxWatch hourly', 'InboxWatch digest') {
    if (Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $name -TaskPath '\' -Confirm:$false
        Write-Host "Removed task: $name"
    }
}
Restore-Power $target
if (Test-Path $target) {
    Write-Host "Your program folder, settings and data are still in $target"
    Write-Host 'The data includes a signed-in Chrome profile. Delete the folder if you no longer want it.'
}