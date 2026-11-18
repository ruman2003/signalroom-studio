# Launch the packaged pilot in its own workspace. Run from a PowerShell terminal.
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$studioPython = Join-Path $PSScriptRoot '.venv/Scripts/python.exe'
if (!(Test-Path -LiteralPath $studioPython)) {
    py -3.12 -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Python 3.12 is required.' }
    & $studioPython -m pip install -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw 'Could not install studio dependencies.' }
}
Get-Command ffmpeg, ffprobe -ErrorAction Stop | Out-Null
$env:STUDIO_DATA = Join-Path $PSScriptRoot 'var/release'
Write-Host 'Signalroom · http://127.0.0.1:8766'
& $studioPython -m studio --port 8766
exit $LASTEXITCODE
