# Opens Chrome with the InboxWatch profile so you can sign in to your accounts. Close Chrome when done.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$target = Join-Path $HOME 'InboxWatch'
$python = Join-Path $target '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { throw 'InboxWatch is not installed. Run install.ps1 first.' }
Push-Location $target
Write-Host 'One Chrome window opens for each account. In any window that asks, sign in to the account it belongs to.'
Write-Host 'Do not add a second account to a window. Close all the windows when done.'
Write-Host 'A check runs right after, which can take several minutes.'
try { & $python -m inboxwatch.run --sign-in } finally { Pop-Location }
exit $LASTEXITCODE