# Добавляет ВАСЯ в автозапуск Windows текущего пользователя (без окна консоли и без прав админа).
$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PythonW = Join-Path $Root ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $PythonW)) {
    throw "Не найден $PythonW. Сначала создайте .venv и установите requirements.txt."
}
$StartupDir = [Environment]::GetFolderPath("Startup")
$ShortcutPath = Join-Path $StartupDir "VASYA-HSE.lnk"

$Shell = New-Object -ComObject WScript.Shell
$Shortcut = $Shell.CreateShortcut($ShortcutPath)
$Shortcut.TargetPath = $PythonW
$Shortcut.Arguments = "-m app.serve --owner"
$Shortcut.WorkingDirectory = $Root
$Shortcut.Description = "ВАСЯ — учебный агент ФКН ВШЭ (http://127.0.0.1:8000)"
$Shortcut.Save()

Write-Output "Autostart installed: $ShortcutPath"
