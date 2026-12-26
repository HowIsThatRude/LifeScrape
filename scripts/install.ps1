# Installs InboxWatch for the current user. No admin rights needed. Safe to run again.
#   powershell -ExecutionPolicy Bypass -File scripts\install.ps1 [-AllowLidClosed] [-NoTasks]
param(
    [switch]$AllowLidClosed,   # keep running with the lid closed and allow wake timers, plugged in AND on battery
    [switch]$NoTasks           # install the program without scheduling it
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Invoke-Checked([string]$Exe, [string[]]$Arguments) {
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Exe $($Arguments -join ' ') failed with exit code $LASTEXITCODE" }
}

function Copy-Program([string]$Source, [string]$Target) {
    New-Item -ItemType Directory -Force $Target | Out-Null
    if ((Resolve-Path $Source).Path.TrimEnd('\') -eq (Resolve-Path $Target).Path.TrimEnd('\')) { return }
    foreach ($name in 'inboxwatch', 'scripts') {
        $from = Join-Path $Source $name
        foreach ($file in Get-ChildItem $from -Recurse -File | Where-Object { $_.FullName -notmatch '\\__pycache__\\' }) {
            $to = Join-Path (Join-Path $Target $name) $file.FullName.Substring($from.Length + 1)
            New-Item -ItemType Directory -Force (Split-Path $to) | Out-Null
            Copy-Item $file.FullName $to -Force
        }
    }
    foreach ($name in 'requirements.txt', 'README.md', 'config.example.json') {
        $from = Join-Path $Source $name
        if (Test-Path $from) { Copy-Item $from $Target -Force }
    }
    # An existing config.json is the user's and is never replaced.
    $config = Join-Path $Target 'config.json'
    foreach ($name in 'config.json', 'config.example.json') {
        $from = Join-Path $Source $name
        if (-not (Test-Path $config) -and (Test-Path $from)) { Copy-Item $from $config }
    }
}

function Install-Environment([string]$Target) {
    $python = Join-Path $Target '.venv\Scripts\python.exe'
    if (-not (Test-Path $python)) {
        $version = $null
        foreach ($candidate in '-3.12-arm64', '-3.12') {
            cmd /c "py $candidate -c `"import venv`" >nul 2>nul"
            if ($LASTEXITCODE -eq 0) { $version = $candidate; break }
        }
        if (-not $version) { throw 'Python 3.12 was not found. Install it from python.org, then run this again.' }
        Invoke-Checked 'py' @($version, '-m', 'venv', (Join-Path $Target '.venv'))
    }
    Invoke-Checked $python @('-m', 'pip', 'install', '--disable-pip-version-check', '-r', (Join-Path $Target 'requirements.txt'))
}

# uninstall.ps1 has its own copy of this function.
function Stop-RecapPage([string]$Target) {
    $python = Join-Path $Target '.venv\Scripts\python.exe'
    if (-not (Test-Path (Join-Path $Target 'data\page.json')) -or -not (Test-Path $python)) { return }
    Push-Location $Target
    try { & $python -m inboxwatch.digest --stop } finally { Pop-Location }
}

function New-InboxWatchTasks([string]$Target) {
    $user = "$env:USERDOMAIN\$env:USERNAME"
    $pythonw = Join-Path $Target '.venv\Scripts\pythonw.exe'
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

    $hourly = New-ScheduledTask -Principal $principal `
        -Description 'Reads new mail and adds must-attend meetings to the calendar.' `
        -Action (New-ScheduledTaskAction -Execute $pythonw -Argument '-m inboxwatch.run --spread' -WorkingDirectory $Target) `
        -Trigger (New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(5) -RepetitionInterval (New-TimeSpan -Hours 1)) `
        -Settings (New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable -AllowStartIfOnBatteries `
            -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 50))

    # No cmdlet makes an unlock trigger, so build it from its class. 8 = session unlock.
    $class = Get-CimClass -Namespace Root/Microsoft/Windows/TaskScheduler -ClassName MSFT_TaskSessionStateChangeTrigger
    $unlock = New-CimInstance -CimClass $class -ClientOnly -Property @{ Enabled = $true; StateChange = [uint32]8; UserId = $user }
    $digest = New-ScheduledTask -Principal $principal `
        -Description 'Opens the recap page in Chrome when you sign in or unlock.' `
        -Action (New-ScheduledTaskAction -Execute $pythonw -Argument '-m inboxwatch.digest' -WorkingDirectory $Target) `
        -Trigger @((New-ScheduledTaskTrigger -AtLogOn -User $user), $unlock) `
        -Settings (New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
            -MultipleInstances Parallel -ExecutionTimeLimit ([TimeSpan]::Zero))

    @{ 'InboxWatch hourly' = $hourly; 'InboxWatch digest' = $digest }
}

function Get-ActiveScheme {
    $text = (powercfg /getactivescheme) -join ' '
    if ($text -notmatch '[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}') { throw 'Could not read the active power plan.' }
    $Matches[0]
}

# uninstall.ps1 has its own copy of the next two functions, so that each script works alone.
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

function Enable-LidClosed([string]$Target) {
    $scheme = Get-ActiveScheme
    $lid = @(Get-PowerValue $scheme SUB_BUTTONS LIDACTION)
    $wake = @(Get-PowerValue $scheme SUB_SLEEP RTCWAKE)
    # Keep the first saved copy: on a second run the current values are already ours.
    $backup = Join-Path $Target "power-backup-$scheme.json"
    if (-not (Test-Path $backup)) {
        @{ scheme = $scheme; lidPlugged = $lid[0]; lidBattery = $lid[1]; wakePlugged = $wake[0]; wakeBattery = $wake[1] } |
            ConvertTo-Json | Out-File $backup -Encoding ascii
    }
    Set-PowerValue $scheme SUB_BUTTONS LIDACTION 0 0
    Set-PowerValue $scheme SUB_SLEEP RTCWAKE 1 1
    Invoke-Checked 'powercfg' @('/setactive', $scheme)
    Write-Host 'Power settings changed, plugged in and on battery:'
    Write-Host "  Closing the lid: do nothing (was $($lid -join ' plugged in, ') on battery; 0 nothing, 1 sleep, 2 hibernate, 3 shut down)"
    Write-Host "  Wake timers: enabled (was $($wake -join ' plugged in, ') on battery; 0 off, 1 on, 2 important only)"
    Write-Host "  First saved values: $backup. uninstall.ps1 puts them back."
    Write-Warning 'Closing the lid no longer puts this laptop to sleep, even on battery. With the lid closed on battery it may keep running, drain the battery and get hot in a bag. Before you put it in a bag, use Start > Power > Sleep or shut it down. Sleep still allows hourly wake-ups; shut down does not.'
}

$source = Split-Path $PSScriptRoot
$target = Join-Path $HOME 'InboxWatch'
Stop-RecapPage $target
Copy-Program $source $target
Install-Environment $target
Write-Host "Installed in $target"
if (-not $NoTasks) {
    $tasks = New-InboxWatchTasks $target
    foreach ($name in $tasks.Keys) {
        Register-ScheduledTask -TaskName $name -InputObject $tasks[$name] -Force | Out-Null
        Write-Host "Scheduled: $name"
    }
}
if ($AllowLidClosed) { Enable-LidClosed $target }
if (-not $NoTasks) { Start-ScheduledTask -TaskName 'InboxWatch digest' }   # opens the recap page
Write-Host "Next: run $target\scripts\signin.ps1 to sign in to your accounts."