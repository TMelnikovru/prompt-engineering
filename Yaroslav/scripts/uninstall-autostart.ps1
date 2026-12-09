# Убирает ВАСЯ из автозапуска Windows текущего пользователя.
$ErrorActionPreference = "SilentlyContinue"
$StartupDir = [Environment]::GetFolderPath("Startup")
$ShortcutPath = Join-Path $StartupDir "VASYA-HSE.lnk"

if (Test-Path $ShortcutPath) {
    Remove-Item $ShortcutPath -Force
    Write-Output "Autostart removed: $ShortcutPath"
} else {
    Write-Output "Autostart shortcut was not installed."
}
