# Запускает ВАСЯ (Учебный агент ВШЭ) в фоне на http://127.0.0.1:8000 без окна терминала.
# Кеш Вики ФКН и Telegram хранится в .local_data/ и обновляется автоматически каждые 10 минут.
param(
    [int]$Port = 8000
)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$DataDir = Join-Path $Root ".local_data"
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null

$HealthUrl = "http://127.0.0.1:$Port/api/v1/health"
try {
    $resp = Invoke-WebRequest -Uri $HealthUrl -TimeoutSec 2 -UseBasicParsing
    if ($resp.StatusCode -eq 200) {
        Write-Output "VASYA already running at http://127.0.0.1:$Port"
        exit 0
    }
} catch {}

$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) {
    throw "Не найден $Python. Сначала создайте .venv и установите requirements.txt."
}

$PidFile = Join-Path $DataDir "server.pid"
$OutLog = Join-Path $DataDir "server.out.log"
$ErrLog = Join-Path $DataDir "server.err.log"

$proc = Start-Process -FilePath $Python `
    -ArgumentList "-m", "app.serve", "--port", "$Port", "--owner" `
    -WorkingDirectory $Root `
    -WindowStyle Hidden `
    -RedirectStandardOutput $OutLog `
    -RedirectStandardError $ErrLog `
    -PassThru

Set-Content -Path $PidFile -Value $proc.Id -Encoding ASCII

for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Milliseconds 500
    try {
        $resp = Invoke-WebRequest -Uri $HealthUrl -TimeoutSec 2 -UseBasicParsing
        if ($resp.StatusCode -eq 200) {
            Write-Output "VASYA started in background (PID $($proc.Id)) at http://127.0.0.1:$Port"
            exit 0
        }
    } catch {}
    if ($proc.HasExited) {
        throw "Сервер завершился при запуске. Проверьте лог: $ErrLog"
    }
}

throw "Сервер не ответил на $HealthUrl за 15 секунд. Проверьте лог: $ErrLog"
