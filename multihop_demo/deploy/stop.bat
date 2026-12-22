@echo off
REM Portable LightRAG -- stop the server.
setlocal
cd /d "%~dp0"

echo Stopping the LightRAG container...
docker compose down
echo.
echo Done. The index under data\rag_storage is untouched.
echo.
pause
