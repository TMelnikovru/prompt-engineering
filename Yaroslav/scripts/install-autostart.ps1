# Добавляет ВАСЯ в автозапуск Windows текущего пользователя (без прав администратора).
$ErrorActionPreference = "Stop"
$StartScript = (Resolve-Path (Join-Path $PSScriptRoot "start-local.ps1")).Path
$StartupDir = [Environment]::GetFolderPath("Startup")
$ShortcutPath = Join-Path $StartupDir "VASYA-HSE.lnk"

$Shell = New-Object -ComObject WScript.Shell
$Shortcut = $Shell.CreateShortcut($ShortcutPath)
$Shortcut.TargetPath = "powershell.exe"
$Shortcut.Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$StartScript`""
$Shortcut.WorkingDirectory = (Split-Path $StartScript -Parent)
$Shortcut.WindowStyle = 7
$Shortcut.Description = "ВАСЯ — учебный агент ФКН ВШЭ (http://127.0.0.1:8000)"
$Shortcut.Save()

Write-Output "Autostart installed: $ShortcutPath"
