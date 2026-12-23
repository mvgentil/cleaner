@echo off
rem Cria o Cleaner.exe e o atalho na area de trabalho.
title Instalar o Cleaner
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\gerar_exe.ps1" -Atalho
set erro=%errorlevel%
echo.
pause
exit /b %erro%
