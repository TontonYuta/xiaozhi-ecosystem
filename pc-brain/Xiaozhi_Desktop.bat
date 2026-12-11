@echo off
title Xiaozhi Desktop Control Center
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0launch_desktop_app.ps1"
