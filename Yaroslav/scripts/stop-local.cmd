@echo off
setlocal
set "PIDFILE=%~dp0..\.local_data\server.pid"
if exist "%PIDFILE%" (
    set /p SERVERPID=<"%PIDFILE%"
    taskkill /PID %SERVERPID% /F >nul 2>&1
    del "%PIDFILE%" >nul 2>&1
    echo VASYA stopped (PID %SERVERPID%).
) else (
    echo VASYA PID file not found.
)
