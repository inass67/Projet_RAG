@echo off
title MaintiDoc + Telegram
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run.ps1" telegram
echo.
echo MaintiDoc est arrete. Si une erreur est affichee, envoyez une capture de cette fenetre.
pause
