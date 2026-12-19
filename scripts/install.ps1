# JARVIS installer for Windows 10/11 (x64). No administrator rights needed.
# Run:  irm https://github.com/OWNER/REPO/releases/latest/download/install.ps1 | iex
$ErrorActionPreference = "Stop"
$Repo = "OWNER/REPO"
if ($Repo -like "OWNER/*") { throw "This script was not stamped with a repository name. Download install.ps1 from the GitHub release page instead." }
if (-not [Environment]::Is64BitOperatingSystem) { throw "JARVIS needs 64-bit Windows." }

$base = "https://github.com/$Repo/releases/latest/download"
$dest = Join-Path $env:LOCALAPPDATA "JARVIS"
$tmp  = Join-Path $env:TEMP ("jarvis_" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force $tmp | Out-Null

Write-Host "Downloading JARVIS from $Repo ..."
Invoke-WebRequest "$base/JARVIS-windows-x64.zip" -OutFile "$tmp\JARVIS.zip" -UseBasicParsing
Invoke-WebRequest "$base/SHA256SUMS.txt" -OutFile "$tmp\SHA256SUMS.txt" -UseBasicParsing

$line = Get-Content "$tmp\SHA256SUMS.txt" | Where-Object { $_ -match "JARVIS-windows-x64.zip" } | Select-Object -First 1
$expected = ($line -split "\s+")[0].ToLower()
$actual = (Get-FileHash "$tmp\JARVIS.zip" -Algorithm SHA256).Hash.ToLower()
if ($expected -ne $actual) { throw "Checksum mismatch. The download is corrupt or was tampered with. Nothing was installed." }
Write-Host "Checksum OK."

Get-Process JARVIS -ErrorAction SilentlyContinue | Stop-Process -Force
if (Test-Path $dest) { Remove-Item $dest -Recurse -Force }
Expand-Archive "$tmp\JARVIS.zip" -DestinationPath $dest -Force
Remove-Item $tmp -Recurse -Force

$exe = Join-Path $dest "JARVIS.exe"
$shell = New-Object -ComObject WScript.Shell
foreach ($folder in @([Environment]::GetFolderPath("Desktop"), (Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs"))) {
    $lnk = $shell.CreateShortcut((Join-Path $folder "JARVIS.lnk"))
    $lnk.TargetPath = $exe
    $lnk.WorkingDirectory = $dest
    $lnk.Description = "J.A.R.V.I.S. AI assistant"
    $lnk.Save()
}
Write-Host "Installed to $dest. A JARVIS shortcut is on your Desktop and in the Start menu."
Write-Host "Your settings and memory live in %APPDATA%\JarvisAI and are kept if you reinstall."
Start-Process $exe
