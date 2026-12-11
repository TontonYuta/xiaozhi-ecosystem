# Xiaozhi Desktop Control Center Launcher (Windows)
$ErrorActionPreference = "SilentlyContinue"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Url = "http://127.0.0.1:8890/"

try {
    Invoke-RestMethod -Uri "http://127.0.0.1:8890/health" -TimeoutSec 1 | Out-Null
} catch {
    $Py = Join-Path $ScriptDir ".venv\Scripts\pythonw.exe"
    if (-not (Test-Path $Py)) { $Py = "python" }
    Start-Process -FilePath $Py -ArgumentList (Join-Path $ScriptDir "server.py") -WindowStyle Hidden
    Start-Sleep -Seconds 2
}

$Browsers = @(
    "$env:ProgramFiles(x86)\Microsoft\Edge\Application\msedge.exe",
    "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe",
    "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
    "$env:LocalAppData\Google\Chrome\Application\chrome.exe"
)
foreach ($B in $Browsers) {
    if (Test-Path $B) {
        Start-Process -FilePath $B -ArgumentList "--app=$Url", "--window-size=1180,760"
        exit 0
    }
}
Start-Process $Url
