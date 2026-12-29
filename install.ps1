$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$InstallDir = Join-Path $env:LOCALAPPDATA "fcitx5-agy-voice\scripts"
$StartupDir = [Environment]::GetFolderPath("Startup")

Write-Host "Installing dependencies (PyQt6)..."
python -m pip install --user --upgrade PyQt6

New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
foreach ($f in @("i18n.py", "daemon_discovery.py", "audio_capture.py", "voice_engine.py", "platform_win.py", "desktop_app.py")) {
    Copy-Item (Join-Path $Root "scripts\$f") (Join-Path $InstallDir $f) -Force
}

$Launcher = Join-Path $StartupDir "AntigravityVoice.vbs"
$Pyw = (Get-Command pythonw -ErrorAction SilentlyContinue).Source
if (-not $Pyw) { $Pyw = "pythonw.exe" }
$Target = Join-Path $InstallDir "desktop_app.py"
Set-Content -Path $Launcher -Value "CreateObject(`"WScript.Shell`").Run `"`"$Pyw`" `"$Target`"`", 0, False" -Encoding ASCII

Write-Host "Installed Antigravity Voice Input for Windows:"
Write-Host "  Scripts: $InstallDir"
Write-Host "  Startup: $Launcher"
Write-Host "Launch now with: pythonw `"$Target`""
