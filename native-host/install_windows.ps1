# Installs the External Downloader native messaging host for Firefox (current user, no admin needed).
# Run:  powershell -ExecutionPolicy Bypass -File .\install_windows.ps1
$ErrorActionPreference = 'Stop'

$HostName   = 'external_downloader'
$ExtId      = 'external-downloader@local'
$SrcDir     = Split-Path -Parent $MyInvocation.MyCommand.Path
$InstallDir = Join-Path $env:LOCALAPPDATA 'external-downloader'

# Find Python (python.exe or the py launcher), skipping the Microsoft Store stub.
$python = Get-Command python.exe -ErrorAction SilentlyContinue |
          Where-Object { $_.Source -notmatch 'WindowsApps' } | Select-Object -First 1
if ($python) { $pyCmd = "`"$($python.Source)`"" }
else {
    $py = Get-Command py.exe -ErrorAction SilentlyContinue
    if (-not $py) { throw 'Python 3 not found. Install it from python.org first.' }
    $pyCmd = "`"$($py.Source)`" -3"
}
foreach ($tool in 'curl.exe', 'wget.exe', 'aria2c.exe') {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
        Write-Host "Note: $tool not found. Install it if you want to use it as the download engine."
    }
}

New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
Copy-Item (Join-Path $SrcDir 'external_download_host.py') $InstallDir -Force

# Firefox launches a .bat wrapper that runs Python unbuffered.
$bat = Join-Path $InstallDir 'external_download_host.bat'
"@echo off`r`n$pyCmd -u `"%~dp0external_download_host.py`" %*`r`n" |
    Set-Content -Path $bat -Encoding ASCII -NoNewline

$manifestPath = Join-Path $InstallDir "$HostName.json"
@{
    name               = $HostName
    description        = 'Runs curl, wget, aria2c or JDownloader for the External Downloader Firefox extension'
    path               = $bat
    type               = 'stdio'
    allowed_extensions = @($ExtId)
} | ConvertTo-Json | Set-Content -Path $manifestPath -Encoding UTF8

$regKey = "HKCU:\Software\Mozilla\NativeMessagingHosts\$HostName"
New-Item -Path $regKey -Force | Out-Null
Set-ItemProperty -Path $regKey -Name '(default)' -Value $manifestPath

Write-Host "Installed host:     $bat"
Write-Host "Installed manifest: $manifestPath"
Write-Host "Registry key:       $regKey"
Write-Host "Restart Firefox, then use 'Test native host' in the extension's settings."
