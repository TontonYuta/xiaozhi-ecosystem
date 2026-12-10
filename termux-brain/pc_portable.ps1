# Xiaozhi Zero-Install Portable Windows Agent (Pure PowerShell - NO Python needed!)
# Run with 1 line: irm "http://<MI10S_IP>:8888/pc_portable.ps1?token=<TOKEN>" | iex
$HubUrl = "__HUB_URL__"
$Token  = "__TOKEN__"
$Port   = 8765
$PcName = $env:COMPUTERNAME

Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public class XiaozhiKeys {
    [DllImport("user32.dll")] public static extern void keybd_event(byte bVk, byte bScan, uint dwFlags, UIntPtr dwExtraInfo);
    public static void Tap(byte vk) { keybd_event(vk, 0, 0, UIntPtr.Zero); keybd_event(vk, 0, 2, UIntPtr.Zero); }
}
"@ -ErrorAction SilentlyContinue

function Get-LanIp {
    try {
        $u = [System.Uri]$HubUrl
        $s = New-Object System.Net.Sockets.UdpClient
        $s.Connect($u.Host, 80)
        $ip = $s.Client.LocalEndPoint.Address.IPAddressToString
        $s.Close()
        return $ip
    } catch { return "127.0.0.1" }
}

$LanIp = Get-LanIp

function Send-Heartbeat {
    try {
        $body = @{ name = $PcName; os = "Windows"; ip = $LanIp; port = $Port } | ConvertTo-Json -Compress
        Invoke-RestMethod -Uri "$HubUrl/api/pc_register" -Method Post -ContentType "application/json" -Headers @{ Authorization = "Bearer $Token" } -Body $body -TimeoutSec 4 | Out-Null
    } catch {}
}

function Invoke-PcAction($b) {
    $act = "$($b.action)".ToLower().Trim()
    $tgt = "$($b.target)".Trim()
    $val = "$($b.value)".Trim()
    switch ($act) {
        "status" {
            $os = Get-CimInstance Win32_OperatingSystem
            $freeGB = [math]::Round($os.FreePhysicalMemory / 1MB, 1)
            $totGB  = [math]::Round($os.TotalVisibleMemorySize / 1MB, 1)
            $bat = Get-CimInstance Win32_Battery -ErrorAction SilentlyContinue | Select-Object -First 1
            $batStr = if ($bat) { ", Pin $($bat.EstimatedChargeRemaining)%" } else { "" }
            return @{ ok = $true; message = "Máy Windows $PcName`: RAM trống $freeGB/$totGB GB$batStr." }
        }
        "volume" {
            $v = ($val + $tgt).ToLower()
            if ($v -match "mute") { [XiaozhiKeys]::Tap(0xAD) }
            elseif ($v -match "up|\+") { 1..5 | ForEach-Object { [XiaozhiKeys]::Tap(0xAF) } }
            elseif ($v -match "down|-") { 1..5 | ForEach-Object { [XiaozhiKeys]::Tap(0xAE) } }
            return @{ ok = $true; message = "Đã chỉnh âm lượng Windows $PcName ($v)." }
        }
        "media" {
            $v = ($val + $tgt).ToLower()
            if ($v -eq "next") { [XiaozhiKeys]::Tap(0xB0) }
            elseif ($v -match "prev") { [XiaozhiKeys]::Tap(0xB1) }
            else { [XiaozhiKeys]::Tap(0xB3) }
            return @{ ok = $true; message = "Đã gửi lệnh media ($v) trên $PcName." }
        }
        "brightness" {
            $v = ($val + $tgt).ToLower()
            try {
                $cur = (Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness).CurrentBrightness
                $newB = if ($v -match "up|\+") { [math]::Min(100, $cur + 15) } elseif ($v -match "down|-") { [math]::Max(10, $cur - 15) } else { [math]::Max(10, [math]::Min(100, [int]$v)) }
                (Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods).WmiSetBrightness(1, $newB)
                return @{ ok = $true; message = "Đã đặt độ sáng $PcName thành $newB%." }
            } catch { return @{ ok = $false; message = "Màn hình không hỗ trợ chỉnh độ sáng WMI." } }
        }
        "open" {
            $t = $tgt.ToLower()
            $map = @{ chrome="chrome"; vscode="code"; code="code"; terminal="wt"; files="explorer"; youtube="https://www.youtube.com"; gmail="https://mail.google.com"; github="https://github.com"; gemini="https://gemini.google.com" }
            $cmd = if ($map.ContainsKey($t)) { $map[$t] } else { $tgt }
            Start-Process $cmd
            return @{ ok = $true; message = "Đã mở $tgt trên $PcName." }
        }
        "play_youtube" {
            $q = [System.Uri]::EscapeDataString($(if ($tgt) { $tgt } else { $val }))
            Start-Process "https://www.youtube.com/results?search_query=$q"
            return @{ ok = $true; message = "Đã mở YouTube tìm '$tgt' trên $PcName." }
        }
        "web_search" {
            $q = [System.Uri]::EscapeDataString($(if ($tgt) { $tgt } else { $val }))
            Start-Process "https://www.google.com/search?q=$q"
            return @{ ok = $true; message = "Đã tìm Google '$tgt' trên $PcName." }
        }
        "read_clipboard" {
            $c = (Get-Clipboard -Raw -ErrorAction SilentlyContinue)
            if (-not $c) { return @{ ok = $true; message = "Clipboard trên $PcName đang trống." } }
            return @{ ok = $true; message = "Clipboard $PcName`: $($c.Substring(0, [math]::Min(350, $c.Length)))" }
        }
        "clipboard" {
            Set-Clipboard -Value $(if ($tgt) { $tgt } else { $val })
            return @{ ok = $true; message = "Đã copy vào clipboard $PcName." }
        }
        "power" {
            $p = ($tgt + $val).ToLower()
            if ($p -match "lock") { rundll32.exe user32.dll,LockWorkStation; return @{ ok = $true; message = "Đã khóa màn hình $PcName." } }
            if ($p -match "sleep|suspend") { Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.Application]::SetSuspendState('Suspend',$false,$false); return @{ ok = $true; message = "Đã đưa $PcName vào chế độ ngủ." } }
        }
        "notify" {
            Write-Host "[Xiaozhi Notify] $tgt $val" -ForegroundColor Cyan
            return @{ ok = $true; message = "Đã gửi thông báo tới $PcName." }
        }
    }
    return @{ ok = $false; error = "Hành động '$act' chưa hỗ trợ." }
}

$listener = New-Object System.Net.HttpListener
$listener.Prefixes.Add("http://${LanIp}:${Port}/")
try { $listener.Start() } catch {
    $listener = New-Object System.Net.HttpListener
    $listener.Prefixes.Add("http://localhost:${Port}/")
    $listener.Start()
}

Send-Heartbeat
Write-Host "[Xiaozhi Portable Windows] $PcName ($LanIp`:$Port) -> Hub $HubUrl (Đóng cửa sổ này để ngắt kết nối)" -ForegroundColor Green

$lastHb = Get-Date
while ($listener.IsListening) {
    if (((Get-Date) - $lastHb).TotalSeconds -ge 15) { Send-Heartbeat; $lastHb = Get-Date }
    $task = $listener.GetContextAsync()
    if ($task.Wait(1000)) {
        $ctx = $task.Result
        $req = $ctx.Request; $res = $ctx.Response
        $path = $req.Url.AbsolutePath
        $code = 200; $outObj = @{ ok = $true }
        if ($path -eq "/health") {
            $outObj = @{ ok = $true; service = "xiaozhi-pc-portable-ps1"; os = "Windows"; name = $PcName }
        } elseif ($req.HttpMethod -eq "POST") {
            if ($req.Headers["Authorization"] -ne "Bearer $Token") { $code = 401; $outObj = @{ ok = $false; error = "Unauthorized" } }
            else {
                $reader = New-Object System.IO.StreamReader($req.InputStream, [System.Text.Encoding]::UTF8)
                $raw = $reader.ReadToEnd()
                try { $outObj = Invoke-PcAction ($raw | ConvertFrom-Json) } catch { $code = 500; $outObj = @{ ok = $false; error = "$_" } }
            }
        } else { $code = 404; $outObj = @{ ok = $false; error = "Not found" } }
        $bytes = [System.Text.Encoding]::UTF8.GetBytes(($outObj | ConvertTo-Json -Compress))
        $res.StatusCode = $code; $res.ContentType = "application/json; charset=utf-8"; $res.ContentLength64 = $bytes.Length
        $res.OutputStream.Write($bytes, 0, $bytes.Length); $res.OutputStream.Close()
    }
}
