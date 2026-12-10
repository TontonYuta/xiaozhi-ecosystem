# Xiaozhi PC Brain Host — 1-Command Installer & Launcher for Windows 10/11
$ErrorActionPreference = "Stop"
$Dir = Split-Path -Parent $MyInvocation.MyCommand.Path

if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
    Write-Host "[1/3] Installing Ollama via winget..." -ForegroundColor Cyan
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        winget install -e --id Ollama.Ollama --accept-package-agreements --accept-source-agreements
    } else {
        Write-Host "Downloading OllamaSetup.exe..." -ForegroundColor Yellow
        $tmp = "$env:TEMP\OllamaSetup.exe"
        Invoke-WebRequest -Uri "https://ollama.com/download/OllamaSetup.exe" -OutFile $tmp
        Start-Process $tmp -Wait
    }
}

try {
    Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 2 | Out-Null
} catch {
    Write-Host "[2/3] Starting Ollama service..." -ForegroundColor Cyan
    Start-Process ollama -ArgumentList "serve" -WindowStyle Hidden
    Start-Sleep -Seconds 3
}

$ramGB = [math]::Floor((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB)
$model = $env:PC_BRAIN_MODEL
if (-not $model) {
    if ($ramGB -ge 16) { $model = "qwen2.5:7b" }
    elseif ($ramGB -ge 8) { $model = "qwen2.5:3b" }
    else { $model = "qwen2.5:1.5b" }
}

Write-Host "[3/3] Ensuring quantized model '$model' (Q4_K_M) is pulled (RAM=${ramGB}GB)..." -ForegroundColor Cyan
ollama pull $model

$env:PC_BRAIN_MODEL = $model
Write-Host "Launching Xiaozhi PC Brain Host on http://0.0.0.0:8890 ..." -ForegroundColor Green
python "$Dir\server.py"
