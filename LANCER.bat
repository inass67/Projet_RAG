@echo off
title MaintiDoc
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run.ps1" tout
echo.
echo MaintiDoc est arrete. Si une erreur est affichee, envoyez une capture de cette fenetre.
pause
