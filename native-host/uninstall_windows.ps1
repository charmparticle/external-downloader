$ErrorActionPreference = 'SilentlyContinue'
Remove-Item -Path 'HKCU:\Software\Mozilla\NativeMessagingHosts\external_downloader' -Recurse -Force
Remove-Item -Path (Join-Path $env:LOCALAPPDATA 'external-downloader') -Recurse -Force
Write-Host 'Removed External Downloader native host.'
