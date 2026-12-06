# 1-Command Installer for Xiaozhi PC Agent on Windows 10/11
# Usage (PowerShell): .\install_windows.ps1 -Token "YOUR_PC_AGENT_TOKEN" [-Name "Laptop-Win"]

param(
    [Parameter(Mandatory=$true)]
    [string]$Token,
    [string]$Name = $env:COMPUTERNAME,
    [int]$Port = 8765
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PythonExe = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $PythonExe) {
    $PythonExe = (Get-Command py -ErrorAction SilentlyContinue).Source
}
if (-not $PythonExe) {
    Write-Error "Python 3 chưa được cài đặt. Cài từ https://www.python.org/downloads/ rồi chạy lại."
    exit 1
}

# Write .env
$EnvPath = Join-Path $ScriptDir ".env"
@"
PC_AGENT_TOKEN=$Token
PC_AGENT_NAME=$Name
PC_AGENT_PORT=$Port
"@ | Set-Content -Path $EnvPath -Encoding UTF8

# Open Windows Firewall for LAN HTTP (8765) & UDP Discovery (8766) if elevated
try {
    New-NetFirewallRule -DisplayName "Xiaozhi PC Agent HTTP" -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow -ErrorAction SilentlyContinue | Out-Null
    New-NetFirewallRule -DisplayName "Xiaozhi PC Agent UDP" -Direction Inbound -Protocol UDP -LocalPort 8766 -Action Allow -ErrorAction SilentlyContinue | Out-Null
} catch {}

# Register auto-start Scheduled Task on user logon
$TaskName = "XiaozhiPCAgent"
$AgentPy = Join-Path $ScriptDir "pc_agent.py"
$Action = New-ScheduledTaskAction -Execute $PythonExe -Argument "`"$AgentPy`"" -WorkingDirectory $ScriptDir
$Trigger = New-ScheduledTaskTrigger -AtLogOn
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName

Write-Host "OK! Xiaozhi PC Agent ($Name) đã cài đặt và đang chạy nền trên cổng $Port (UDP 8766)." -ForegroundColor Green
