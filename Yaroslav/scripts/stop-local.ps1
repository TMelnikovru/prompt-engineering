# Останавливает фоновый локальный сервер ВАСЯ.
$ErrorActionPreference = "SilentlyContinue"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PidFile = Join-Path $Root ".local_data\server.pid"

if (Test-Path $PidFile) {
    $ServerPid = [int](Get-Content $PidFile -Raw).Trim()
    if ($ServerPid -gt 0) {
        Stop-Process -Id $ServerPid -Force -ErrorAction SilentlyContinue
        Write-Output "Stopped VASYA (PID $ServerPid)."
    }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
} else {
    Write-Output "PID file not found; VASYA does not appear to be running via start-local.ps1."
}
