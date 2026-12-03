$ErrorActionPreference = 'Stop'

$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$launcherPath = Join-Path $projectRoot 'Launch_Studio.bat'
if (-not (Test-Path $launcherPath)) {
    throw "Launcher not found: $launcherPath"
}

$desktopPath = [Environment]::GetFolderPath('Desktop')
$shortcutPath = Join-Path $desktopPath 'AI Production Pipeline Studio.lnk'

$wshell = New-Object -ComObject WScript.Shell
$shortcut = $wshell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $launcherPath
$shortcut.WorkingDirectory = $projectRoot
$shortcut.Description = 'Launch AI Production Pipeline Studio'
$shortcut.IconLocation = 'C:\Windows\System32\SHELL32.dll, 15'
$shortcut.Save()

Write-Host "Created desktop shortcut: $shortcutPath"
