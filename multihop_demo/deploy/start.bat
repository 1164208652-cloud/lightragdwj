@echo off
REM Portable LightRAG -- start the server.
REM
REM ASCII only on purpose: batch text outside the ASCII range depends on the
REM console code page and can break under a different Windows locale. The
REM packaging script converts this file to CRLF.
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo.
echo ============================================================
echo   LightRAG portable -- starting
echo ============================================================
echo.

REM --- 1. Docker present and running -----------------------------------------
where docker >nul 2>&1
if errorlevel 1 (
    echo [ERROR] "docker" was not found on PATH.
    echo.
    echo Install Docker Desktop for Windows, start it once, then run this again:
    echo   https://docs.docker.com/desktop/setup/install/windows-install/
    echo.
    pause
    exit /b 1
)

docker info >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Docker is installed but its engine is not running.
    echo         Start "Docker Desktop" from the Start menu, wait for the whale
    echo         icon to stop animating, then run this again.
    echo.
    pause
    exit /b 1
)

REM --- 2. Which compose? (v2 plugin is normal, v1 binary is the fallback) -----
set "COMPOSE=docker compose"
docker compose version >nul 2>&1
if not errorlevel 1 goto compose_ok
set "COMPOSE=docker-compose"
docker-compose version >nul 2>&1
if not errorlevel 1 goto compose_ok
echo [ERROR] Neither "docker compose" nor "docker-compose" is available.
echo         Update Docker Desktop.
echo.
pause
exit /b 1
:compose_ok

REM --- 3. .env present, and not left with placeholder keys --------------------
if not exist ".env" (
    echo [ERROR] .env is missing.
    echo         Copy env.template to .env and fill in the API keys.
    echo.
    pause
    exit /b 1
)

findstr /B /C:"LLM_BINDING_API_KEY=" .env | findstr /R /C:"=$" >nul 2>&1
if not errorlevel 1 (
    echo [WARN] LLM_BINDING_API_KEY looks empty in .env.
    echo        The server will start, but every question will fail.
    echo.
)
findstr /B /C:"EMBEDDING_BINDING_API_KEY=" .env | findstr /R /C:"=$" >nul 2>&1
if not errorlevel 1 (
    echo [WARN] EMBEDDING_BINDING_API_KEY looks empty in .env.
    echo        Retrieval cannot run without it.
    echo.
)

REM --- 4. Start ---------------------------------------------------------------
echo Starting the container. The first run downloads the image (~1 GB)...
%COMPOSE% up -d
if errorlevel 1 (
    echo.
    echo [ERROR] "up" failed -- see the output above.
    echo         Behind a corporate proxy, ghcr.io is the part to whitelist.
    echo.
    pause
    exit /b 1
)

REM --- 5. Wait for /health ----------------------------------------------------
echo.
echo Waiting for the server to answer /health ...
set "READY=0"
for /l %%i in (1,1,60) do (
    if "!READY!"=="0" (
        curl -s -o nul --max-time 3 http://127.0.0.1:9621/health >nul 2>&1
        if errorlevel 1 (
            timeout /t 2 /nobreak >nul <nul
        ) else (
            set "READY=1"
        )
    )
)

echo.
if "%READY%"=="1" (
    echo ============================================================
    echo   Ready.
    echo.
    echo   WebUI  http://127.0.0.1:9621/webui/
    echo   API    http://127.0.0.1:9621/docs
    echo ============================================================
    echo.
    start "" http://127.0.0.1:9621/webui/
) else (
    echo [WARN] /health did not answer within about two minutes.
    echo        Inspect the log with:  %COMPOSE% logs --tail 80
    echo.
)

echo The server keeps running in the background; close this window freely.
echo Stop it with stop.bat.
echo.
pause
